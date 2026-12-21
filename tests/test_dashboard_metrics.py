from datetime import datetime, timedelta
import pytest
from dashboard_metrics import build_dashboard_metrics


@pytest.fixture
def dashboard_page(app_ctx):
    mod = app_ctx
    user = mod.User(username='dashboard-test', password='unused', company='Сетранс', allowed_parks=['14 парк'])
    mod.db.session.add(user)
    for park, timestamp, ktg, count in [
        ('14 парк', datetime(2026, 11, 12, 9), 90, 10),
        ('14 парк', datetime(2026, 11, 12, 10), 94, 6),
        ('14 парк', datetime(2026, 11, 11, 10), None, 12),
        ('14 парк', datetime(2026, 10, 31, 23), 80, 20),
        ('14 парк', datetime(2026, 12, 1), 98, 2),
        ('1 парк', datetime(2026, 11, 12, 9), 0, 999),
    ]:
        mod.db.session.add(mod.KtgSnapshot(park=park, recorded_at=timestamp, ktg_park=ktg, in_repair=count))
    mod.db.session.commit()
    client = mod.application.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user.id)
        sess['_fresh'] = True
        sess['available_parks'] = ['14 парк']
        sess['selected_park'] = '14 парк'
    return mod, client


def metrics(mod, period, now):
    return build_dashboard_metrics(mod.KtgSnapshot, mod.Task, mod.db.session, '14 парк',
                                   period, now, mod.repair_shift_bounds(now)[0])


@pytest.mark.parametrize('period,count,hours', [('day', 24, 1), ('week', 42, 4), ('month', 60, 12)])
def test_rolling_periods(dashboard_page, period, count, hours):
    mod, _ = dashboard_page
    now = datetime(2026, 11, 12, 12)
    start = now - timedelta(hours=count * hours)
    for stamp in [start - timedelta(seconds=1), start, start + timedelta(hours=hours),
                  now, now + timedelta(seconds=1)]:
        mod.db.session.add(mod.Task(park='14 парк', board_number='123', description='test',
                                    created_at=start, completed_at=stamp, status='completed'))
    data = metrics(mod, period, now)
    chart = data['chart']
    assert len(chart['labels']) == len(chart['repair']) == len(chart['closed']) == count
    assert chart['closed'][:2] == [1, 1]
    assert data['closed'] == 3
    assert chart['repair'][-1] == (None if period == 'day' else 6)
    if period == 'day':
        assert chart['repair'][-3:-1] == [10, 6]
    assert data['latest']['value'] == 6
    assert len(data['shifts']) == 30


def test_shift_cycle_and_separate_event_times(dashboard_page):
    mod, _ = dashboard_page
    now = datetime(2026, 12, 24, 8)
    before = now - timedelta(seconds=1)
    for park, status in [('14 парк', 'completed'), ('14 парк', 'in_repair'), ('1 парк', 'completed')]:
        mod.db.session.add(mod.Task(park=park, board_number='123', description='test',
                                    created_at=before, completed_at=now, status=status))
    assert metrics(mod, 'day', before)['shifts'][0]['date'] == '23.12.2026'
    data = metrics(mod, 'week', now)
    rows = data['shifts']
    assert [row['number'] for row in rows[:6]] == [3, 1, 4, 2, 3, 1]
    assert rows[0]['closed'] == data['closed_total'] == 1
    assert rows[1]['opened'] == data['opened_total'] == 2
    assert rows[0]['opened'] == rows[1]['closed'] == 0
    assert data['latest'] is None
    assert metrics(mod, 'month', now)['shifts'] == rows


def test_dashboard_renders_real_data_and_validates_inputs(dashboard_page):
    _, client = dashboard_page
    response = client.get('/dashboard?date=2026-11-12&period=day')
    assert response.status_code == 200
    assert 'dashboardChartData' in response.text
    assert '14 парк' in response.text
    import json, re
    chart = json.loads(re.search(r'<script id="dashboardChartData" type="application/json">(.*?)</script>', response.text)[1])
    assert 'dashboardDate' in response.text and 'Данные графика' not in response.text
    assert 'Заявки по сменам' in response.text and len(chart['closed']) == 24
    assert 999 not in chart['repair']
    for date_arg in ['invalid', '9999-12-31']:
        assert client.get(f'/dashboard?period=bad&date={date_arg}').status_code == 200
    with client.session_transaction() as sess:
        sess['selected_park'] = '1 парк'
    assert client.get('/dashboard').status_code == 403


def test_dashboard_requires_login(dashboard_page):
    mod, _ = dashboard_page
    assert mod.application.test_client().get('/dashboard').status_code == 302


@pytest.mark.parametrize('hour,minute,end', [
    (9, 57, '20.12 10:00'), (10, 29, '20.12 10:00'),
    (10, 30, '20.12 11:00'), (23, 57, '21.12 00:00'),
])
def test_rounded_axis_keeps_real_events(dashboard_page, hour, minute, end):
    mod, _ = dashboard_page
    now = datetime(2026, 12, 20, hour, minute)
    for stamp in [now, now + timedelta(seconds=1)]:
        mod.db.session.add(mod.Task(park='14 парк', board_number='123', description='test',
                                    created_at=stamp, completed_at=stamp, status='completed'))
    for period in ('day', 'week', 'month'):
        result = metrics(mod, period, now)
        chart = result['chart']
        assert result['updated'] == now.strftime('%H:%M')
        assert result['range'].endswith(end)
        assert len(chart['ticks']) == len(chart['labels']) + 1
        assert chart['ticks'][-1] == end and chart['labels'][-1].endswith(end)
        assert all(t.endswith(':00') for t in chart['ticks'])
        assert chart['closed'][-1] == result['closed'] == 1
        assert result['shifts'][0]['date'] == '20.12.2026'


def test_dashboard_navigation(dashboard_page):
    _, client = dashboard_page
    html = client.get('/dashboard').text
    menu = html.split('aria-labelledby="infoDropdown"')[1].split('</main>')[0].split('<main')[0]
    assert menu.count('href="/dashboard"') == 1
    assert '<h1>14 парк</h1>' in html
    assert html.count('id="dashReadout"') == 1


def test_shift_day_counts_creations_independently_of_closures(dashboard_page):
    mod, client = dashboard_page
    start = datetime(2025, 5, 1, 8)
    end = start + timedelta(days=1)
    for park, created, completed in [
        ('14 парк', start - timedelta(seconds=1), start),
        ('14 парк', start, None),
        ('14 парк', start + timedelta(minutes=1), end),
        ('14 парк', end - timedelta(seconds=1), None),
        ('14 парк', end, None),
        ('1 парк', start, None),
    ]:
        mod.db.session.add(mod.Task(park=park, board_number='123', description='test',
                                    created_at=created, completed_at=completed,
                                    status='completed' if completed else 'in_repair'))
    mod.db.session.commit()
    html = client.get('/dashboard?date=2025-05-01').text
    import json, re
    chart = json.loads(re.search(r'<script id="dashboardChartData" type="application/json">(.*?)</script>', html)[1])
    assert chart['opened'] == [2] + [0] * 22 + [1]
    assert chart['closed'] == [1] + [0] * 23
    assert '<strong>3</strong> за сутки' in html
    assert 'value="2025-05-01"' in html


def test_today_excludes_future_hours_and_preserves_shifts(dashboard_page):
    mod, _ = dashboard_page
    now = datetime(2026, 12, 20, 9, 57)
    for stamp in [now - timedelta(hours=10), now, now + timedelta(seconds=1)]:
        mod.db.session.add(mod.Task(park='14 парк', board_number='123', description='test',
                                    created_at=stamp, status='in_repair'))
    data = build_dashboard_metrics(mod.KtgSnapshot, mod.Task, mod.db.session, '14 парк', 'day',
                                   now, mod.repair_shift_bounds(now)[0], now.date())
    assert data['chart']['opened'] == [0, 1]
    assert data['opened'] == 1
    assert data['opened_total'] == 2
    for period in ('day', 'week', 'month'):
        rolling = metrics(mod, period, now)
        assert rolling['opened'] == sum(rolling['chart']['opened']) == 2
        assert rolling['shifts'] == data['shifts']


def test_peak_highlights_first_busiest_hour_and_handles_empty_days(dashboard_page):
    mod, client = dashboard_page
    now = datetime(2026, 12, 20, 15)
    assert metrics(mod, 'day', now)['chart']['peak'] is None
    assert 'За период заявок не поступало' in client.get('/dashboard?date=2025-05-01').text
    for hour in (2, 8, 8, 11, 11):
        mod.db.session.add(mod.Task(park='14 парк', board_number='123', description='test',
                                    created_at=datetime(2025, 5, 1, hour), status='in_repair'))
    mod.db.session.commit()
    html = client.get('/dashboard?date=2025-05-01').text
    assert 'Пик 01.05 08:00 – 01.05 09:00 МСК · поступило 2' in html
    assert 'Только заявки' in html and 'Все показатели' in html


def test_shift_arrows_cross_year_and_stop_at_current_shift(dashboard_page, monkeypatch):
    mod, client = dashboard_page

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 2, 7, 59)

    monkeypatch.setattr(mod, 'datetime', Clock)
    for path in ['/dashboard', '/dashboard?date=2026-01-02']:
        html = client.get(path).text
        assert 'value="2026-01-01"' in html
        assert '01.01 08:00 — 02.01 08:00 МСК' in html
        assert 'href="/dashboard?date=2025-12-31"' in html
        assert 'disabled aria-label="Следующая смена"' in html
    html = client.get('/dashboard?date=2025-12-31').text
    assert 'href="/dashboard?date=2025-12-30"' in html
    assert 'href="/dashboard?date=2026-01-01"' in html
    assert '31.12 08:00 — 01.01 08:00 МСК' in html


def test_shift_after_midnight_matches_table(dashboard_page):
    mod, _ = dashboard_page
    now = datetime(2026, 12, 21, 7, 59)
    start, _ = mod.repair_shift_bounds(now)
    for stamp in [start - timedelta(seconds=1), start, now.replace(hour=0), now]:
        mod.db.session.add(mod.Task(park='14 парк', board_number='123', description='test',
                                    created_at=stamp, status='in_repair'))
    data = build_dashboard_metrics(mod.KtgSnapshot, mod.Task, mod.db.session, '14 парк', 'day',
                                   now, start, start.date())
    assert data['opened'] == data['shifts'][0]['opened'] == 3
    assert len(data['chart']['opened']) == 24
    assert data['chart']['opened'][16] == 1
    assert data['chart']['labels'][-1] == '21.12 07:00 – 07:59'
