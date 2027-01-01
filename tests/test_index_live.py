"""Частичное обновление не меняет сессию и не забирает flash/формы."""
import json
import re
from datetime import datetime, timedelta

import pytest

from incontrol import incontrol_now


@pytest.fixture
def index_client(app_ctx):
    mod = app_ctx
    user = mod.User(username='live-index', password='unused', full_name='Тест',
                    company='Сетранс', allowed_parks=['14 парк', '1 парк', '18 парк'])
    mod.db.session.add(user)
    for board, park in [('164076', '14 парк'), ('164077', '14 парк'), ('100001', '1 парк')]:
        mod.db.session.add(mod.Task(board_number=board, park=park, status='in_repair',
                                   description=f'Ремонт {board}', tag='waiting', type_ts='Автобус'))
    mod.db.session.commit()
    client = mod.application.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user.id)
        sess['_fresh'] = True
        sess['available_parks'] = ['14 парк', '1 парк', '18 парк']
        sess['selected_park'] = '14 парк'
    assert client.get('/').status_code == 200
    return mod, client, user.id


def refresh(client, query=''):
    return client.get('/' + query, headers={'X-Index-Refresh': '1'})


@pytest.mark.parametrize('enabled, parks, expected', [
    (True, '14 парк', 0),
    (True, '14 парк, Нагатино', 2),
    (False, 'Нагатино', 0),
])
def test_incontrol_badges_follow_park_import_on_page_and_refresh(index_client, monkeypatch, enabled, parks, expected):
    mod, client, user_id = index_client
    monkeypatch.setattr(mod.incontrol_integration, 'enabled', enabled)
    monkeypatch.setenv('INCONTROL_IMPORT_PARKS', parks)
    mod.db.session.get(mod.User, user_id).allowed_parks = ['Нагатино']
    for board in ('160706', '163014'):
        mod.db.session.add(mod.Task(board_number=board, park='Нагатино', status='in_repair',
                                   description='Ремонт', tag='waiting', type_ts='Автобус'))
        mod.db.session.add(mod.incontrol_integration.status_model(
            board_number=board, work_name='Заявка на ремонт', has_open=True, checked_at=incontrol_now()))
    mod.db.session.commit()
    with client.session_transaction() as sess:
        sess['available_parks'] = ['Нагатино']
        sess['selected_park'] = 'Нагатино'
    for html in (client.get('/').text, refresh(client).get_json()['tasks_html']):
        assert '160706' in html and '163014' in html
        assert html.count('class="incontrol-badge"') == expected



def test_in_park_event_can_be_set_and_rendered(index_client):
    mod, client, _ = index_client
    task = mod.Task.query.filter_by(board_number='164076').one()
    assert 'data-event="в парке"' in client.get('/').text

    token = client.get('/index/csrf-token').get_json()['csrf_token']
    response = client.post('/update_event_status', data={'task_id': task.id, 'event_type': 'в парке'},
                           headers={'X-CSRFToken': token})
    assert response.get_json() == {'success': True}
    assert task.event_type == 'в парке'
    assert task.tag == 'waiting'
    assert '<i class="bi bi-toggle-off"></i> В парке' in refresh(client).get_json()['tasks_html']


def test_full_page_has_persistent_forms_and_refresh_containers(index_client):
    _, client, _ = index_client
    html = client.get('/').get_data(as_text=True)
    for element in ['indexLiveView', 'indexCounters', 'taskList', 'commentModal', 'ozchModal']:
        assert f'id="{element}"' in html
    header = html.split('<header class="site-header">', 1)[1].split('</header>', 1)[0]
    assert 'id="repairSearch"' in header and 'id="parkDropdown"' in header
    assert 'id="indexContractCounters"' not in html and 'data-repair-filter=' not in html
    assert 'js/index-live.js' in html
    assert '}, 300000)' not in html


def test_header_displays_only_last_successful_sync_times(index_client):
    mod, client, _ = index_client
    assert refresh(client).get_json()['sync_times'] == {}
    last_success = datetime(2026, 12, 4, 10, 30)
    mod.db.session.add(mod.IntegrationSyncStatus(service='incontrol', successful_at=last_success))
    mod.db.session.commit()

    mod.record_integration_sync('create_tasks_from_incontrol', {'status': 'ok', 'errors': 1})
    mod.record_integration_sync('yandex_mail_sync', {'status': 'error'})
    assert refresh(client).get_json()['sync_times'] == {'incontrol': '10:30'}

    mod.record_integration_sync('yandex_mail_sync', {'created': 0})
    mail_finished = mod.db.session.get(mod.IntegrationSyncStatus, 'mail').successful_at
    mail_time = mail_finished.strftime('%H:%M')
    assert refresh(client).get_json()['sync_times'] == {'incontrol': '10:30', 'mail': mail_time}

    for route in ('/', '/about', '/buses', '/electrobuses', '/reports', '/body-repair', '/dashboard'):
        response = client.get(route)
        assert response.status_code == 200, route
        assert 'data-sync-service="incontrol">10:30</span>' in response.text, route
        assert f'data-sync-service="mail">{mail_time}</span>' in response.text, route
        assert ('js/sync-status.js' in response.text) == (route != '/')

    response = client.get('/integration-sync-times')
    assert response.get_json() == {'incontrol': '10:30', 'mail': mail_time}
    assert response.headers['Cache-Control'] == 'no-store'
    with mod.application.app_context():
        guest = mod.application.test_client()
        login_page = guest.get('/login')
        assert login_page.status_code == 200 and 'indexSyncTimes' not in login_page.text
        assert guest.get('/integration-sync-times').status_code in (302, 401)


def test_description_is_plain_text_with_actions_menu(index_client):
    _, client, _ = index_client
    html = refresh(client).get_json()['tasks_html']
    row = html.split('Ремонт 164076', 1)
    assert row[0].rstrip().endswith('<div class="repair-description">')
    actions = row[1].split('class="comment-text"', 1)[0]
    assert 'data-bs-toggle="dropdown"' in actions
    assert 'bi-chevron-compact-down' in actions
    assert 'data-preserve-repair-scroll' in actions
    assert 'Изменить причину' in actions
    assert 'dropdown-item comment-option' in actions
    assert 'Комментарий' in actions


def test_partial_returns_only_current_park_and_no_forms(index_client):
    _, client, _ = index_client
    response = refresh(client)
    assert response.status_code == 200
    data = response.get_json()
    assert data['park'] == '14 парк'
    assert '164076' in data['tasks_html']
    assert '100001' not in data['tasks_html']
    assert 'aria-label="Всего заявок: 2. Открыть топ работ"' in data['counters_html']
    assert data['counters_html'].count('class="shift-metric shift-metric-pair"') == 2
    assert 'Заявки <small>(без ТО/Готов/Без заявки)</small>' in data['counters_html']
    assert '<form' not in data['tasks_html']
    assert '<script' not in data['tasks_html']
    assert 'commentModal' not in data['tasks_html']
    assert 'no-store' in response.headers['Cache-Control']
    assert 'X-Index-Refresh' in response.headers['Vary']
    assert 'Set-Cookie' not in response.headers


def test_repair_plan_counts_distinct_boards_and_colors_the_threshold(index_client, monkeypatch, tmp_path):
    mod, client, _ = index_client
    path = tmp_path / 'repair-plan.json'
    monkeypatch.setitem(mod.application.config, 'REPAIR_PLAN_CACHE_PATH', path)
    day = incontrol_now().date()
    plans = {'Теплый Стан': 12, 'Коньково': 20, 'Ясенево': 4}
    mod.save_repair_plans(path, day, plans)
    tasks = [
        ('164076', 'in_work'), ('164080', 'to'), ('164081', 'no_request'), ('164082', 'success'),
    ]
    tasks.extend((str(board), 'in_work') for board in range(165000, 165010))
    for board, tag in tasks:
        mod.db.session.add(mod.Task(
            board_number=board, park='14 парк', description='Ремонт', status='in_repair', tag=tag,
        ))
    mod.db.session.commit()

    for html in (client.get('/').text, refresh(client).get_json()['counters_html']):
        assert 'План <strong>12</strong>' in html
        assert 'shift-plan-fact shift-plan-ok">12</strong>' in html

    mod.db.session.add(mod.Task(
        board_number='165010', park='14 парк', description='Ремонт', status='in_repair', tag='in_work',
    ))
    mod.db.session.commit()
    assert 'shift-plan-fact shift-plan-over">13</strong>' in refresh(client).get_json()['counters_html']

    with client.session_transaction() as sess:
        sess['selected_park'] = '1 парк'
    html = refresh(client).get_json()['counters_html']
    assert 'План <strong>20</strong>' in html
    assert 'shift-plan-fact shift-plan-ok">1</strong>' in html

    with client.session_transaction() as sess:
        sess['selected_park'] = '18 парк'
    html = refresh(client).get_json()['counters_html']
    assert 'План <strong>4</strong>' in html
    assert 'shift-plan-fact shift-plan-ok">0</strong>' in html

    mod.save_repair_plans(path, day - timedelta(days=1), plans)
    html = refresh(client).get_json()['counters_html']
    assert 'План <strong>—</strong>' in html
    assert 'Факт <strong>0</strong>' in html
    assert 'shift-plan-fact' not in html


def test_work_top_uses_selected_park_and_current_shift(index_client, monkeypatch):
    mod, client, _ = index_client
    shift_start = mod.tz.localize(datetime(2026, 12, 13, 8))
    shift_end = shift_start + timedelta(days=1)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, timezone=None):
            return shift_end - timedelta(minutes=1)

    monkeypatch.setattr(mod, 'datetime', FrozenDatetime)
    assert mod.repair_shift_bounds(FrozenDatetime.now()) == (shift_start, shift_end)
    assert mod.repair_shift_bounds(shift_end)[0] == shift_end
    mod.Task.query.delete()
    cases = [
        ('in_repair', 'Проверка дверей; Замена лампы ближнего света / не горит ближний свет', shift_start, '14 парк'),
        ('completed', 'Фара ближнего света', shift_start, '14 парк'),
        ('in_repair', 'Проверка дверей; Сбой <узла X>', shift_start - timedelta(seconds=1), '14 парк'),
        ('completed', 'Следующая смена', shift_end, '14 парк'),
        ('in_repair', 'Кондиционер', shift_start, '1 парк'),
        ('in_repair', 'Неисправность ЕБС; Неисправность АБС', shift_start, '14 парк'),
        ('in_repair', 'Ошибка EBS', shift_start, '14 парк'),
        ('in_repair', 'Гофра глушителя', shift_start, '14 парк'),
        ('completed', 'Неисправность ЕБС\nСбой <узла X>', shift_start, '14 парк'),
    ]
    for number, (status, description, created_at, park) in enumerate(cases, start=165000):
        mod.db.session.add(mod.Task(
            board_number=str(165005 if number == 165008 else number),
            status=status, description=description, created_at=created_at, park=park,
        ))
    mod.db.session.commit()

    url = '/index/repair-work-top'
    response = client.get(url, query_string={'park': '14 парк'})
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    current, shift = response.text.split('За текущую смену')
    assert '13.12 08:00 — 14.12 08:00 МСК' in shift
    assert 'Двери и системы безопасности дверей</span><strong aria-label="Заявок: 2">' in current
    assert 'Проверка дверей</span><strong aria-label="Заявок: 1">' in shift
    assert 'Фара ближнего света</span><strong aria-label="Заявок: 1">' in current
    assert 'Освещение и световая сигнализация</span><strong aria-label="Заявок: 2">' in shift
    assert 'Фара ближнего света</span><strong aria-label="Заявок: 2">' in shift
    assert '<details open' not in response.text and '<details class="repair-work-top-group" open' not in response.text
    assert 'Неисправность ЕБС</span><strong aria-label="Заявок: 2">' in current
    assert 'Неисправность АБС</span><strong aria-label="Заявок: 1">' in shift
    assert 'data-board="165005" data-group="Тормозная система" data-fault="Неисправность ЕБС"' in current
    assert 'data-board="165006" data-group="Тормозная система" data-fault="Неисправность ЕБС"' in current
    assert 'data-history-url="/about?search=165005"' in current
    ebs_button = r"""data-board="165005" data-group="Тормозная система" data-fault="Неисправность ЕБС"\s+data-history-url="[^"]+"\s+data-descriptions='([^']+)'"""
    assert json.loads(re.search(ebs_button, current)[1]) == ['Неисправность ЕБС; Неисправность АБС']
    assert json.loads(re.search(ebs_button, shift)[1]) == [
        'Неисправность ЕБС; Неисправность АБС', 'Неисправность ЕБС\nСбой <узла X>',
    ]
    assert r'\u003c' in shift
    assert 'M2 10h4l2-3' in current
    assert 'Неклассифицированные заявки (1)' in current
    assert 'Сбой &lt;узла X&gt;' in current
    assert 'Кондиционер' not in response.text
    assert client.get(url, query_string={'park': '1 парк'}).status_code == 409
    with client.session_transaction() as session:
        session['selected_park'] = '1 парк'
    other_park = client.get(url, query_string={'park': '1 парк'})
    assert 'Кондиционер' in other_park.text and 'Фара ближнего света' not in other_park.text


def test_work_top_classification_remembers_admin_choice(index_client, monkeypatch):
    mod, client, _ = index_client
    url = '/index/repair-work-top'
    save_url = url + '/classification'
    park = {'park': '14 парк'}
    mod.Task.query.delete()
    mod.db.session.add(mod.Task(board_number='100', park='14 парк', status='in_repair',
                                description='Неисправность АБС; Сбой узла X'))
    mod.db.session.commit()
    headers = {'X-CSRFToken': client.get('/index/csrf-token').get_json()['csrf_token']}

    def save(label, group):
        return client.post(save_url, json={'label': label, 'group': group}, headers=headers)

    assert 'repair-work-top-edit' not in client.get(url, query_string=park).text
    assert save('Неисправность АБС', 'Электрооборудование').status_code == 403
    monkeypatch.setattr(mod, 'allowed_usernames', ['live-index'])
    html = client.get(url, query_string=park).text
    assert 'data-label="Неисправность АБС" data-group="Тормозная система"' in html
    assert 'data-label="Сбой узла X" data-group=""' in html
    assert save('Неисправность АБС', 'Электрооборудование').status_code == 200
    assert save('Сбой узла X', 'Двигатель').status_code == 200
    assert save('Сбой узла X', 'Несуществующая группа').status_code == 400

    mod.Task.query.delete()
    mod.db.session.add(mod.Task(board_number='101', park='14 парк', status='in_repair',
                                description='Ошибка ABS; СБОЙ узла X.'))
    mod.db.session.commit()
    html = client.get(url, query_string=park).text
    assert 'data-board="101" data-group="Электрооборудование" data-fault="Неисправность АБС"' in html
    assert 'data-board="101" data-group="Двигатель" data-fault="СБОЙ узла X."' in html
    assert 'Неклассифицированные заявки (' not in html
    assert save('Сбой узла X', 'Кузов и салон').status_code == 200
    assert 'data-board="101" data-group="Кузов и салон"' in client.get(url, query_string=park).text


def test_work_top_groups_related_positions_once_per_request():
    from repair_work_top import GROUPS, top_repair_work

    first = 'Долить ОЖ; течь антифриза; Долив ОЖ. / Электросистема. Блокировка хода при открытых дверях'
    second = 'Утечка охлаждающей жидкости / Тяга КУП'
    top, unclassified = top_repair_work([
        ('1', first),
        ('2', second),
        ('3', 'Замена ремня кондиционера / замок двери водителя / утечка воздуха при торможении'),
        ('4', 'Неизвестное описание; Второе описание; Неизвестное описание'),
    ])
    assert top[0] == ('Система охлаждения', 2, [
        ('Утечка охлаждающей жидкости', 2, {'1': [first], '2': [second]}),
        ('Долив охлаждающей жидкости', 1, {'1': [first]}),
    ])
    assert {group: details[0][0] for group, _, details in top[1:]} == {
        'Двери и системы безопасности дверей': 'Блокировка хода при открытых дверях',
        'Подвеска и регулировка уровня пола': 'Тяга КУП',
        'Ременные передачи': 'Ремень кондиционера',
        'Кузов и салон': 'Замок двери водителя',
        'Пневматическая система': 'Утечка воздуха при торможении',
        'Прочие работы и события': 'Неклассифицированные заявки',
    }
    assert unclassified == [('4', ['Неизвестное описание', 'Второе описание'])]
    rows = [
        (str(i), works[0][0])
        for i, (group, works, _) in enumerate(GROUPS)
        if group != 'Прочие работы и события'
    ]
    top, unclassified = top_repair_work(rows * 2 + [('100', 'Неизвестная операция')])
    assert len(top) == 10
    assert 'Прочие работы и события' not in {group for group, _, _ in top}
    assert unclassified == [('100', ['Неизвестная операция'])]


def test_repair_plan_sync_retries_and_keeps_last_snapshot_on_timeout(app_ctx, monkeypatch, tmp_path):
    mod = app_ctx
    path = tmp_path / 'repair-plan.json'
    monkeypatch.setitem(mod.application.config, 'REPAIR_PLAN_CACHE_PATH', path)
    monkeypatch.setenv('KTG_PLAN_EMAIL', 'test@example.com')
    monkeypatch.setenv('KTG_PLAN_PASSWORD', 'test-password')
    attempts = []

    def fetch(day, email, password, stations):
        attempts.append(day)
        assert 'Ясенево' in stations
        if len(attempts) in (1, 3):
            raise mod.requests.Timeout()
        return {'Ясенево': 0, 'Теплый Стан': None}

    monkeypatch.setattr(mod, 'fetch_repair_plans', fetch)
    assert not mod.sync_repair_plan()
    assert not path.exists()
    assert mod.sync_repair_plan()
    assert not mod.sync_repair_plan()
    assert len(attempts) == 3
    assert mod.read_repair_plans(path, attempts[-1]) == {'Ясенево': 0, 'Теплый Стан': None}



def test_repair_plan_refreshes_existing_day_when_park_is_added(index_client, monkeypatch, tmp_path):
    mod, client, user_id = index_client
    path = tmp_path / 'repair-plan.json'
    monkeypatch.setitem(mod.application.config, 'REPAIR_PLAN_CACHE_PATH', path)
    monkeypatch.setenv('KTG_PLAN_EMAIL', 'test@example.com')
    monkeypatch.setenv('KTG_PLAN_PASSWORD', 'test-password')
    day = incontrol_now().date()
    old_plans = {'Красная Пахра': 10, 'Ясенево': 4, 'Коньково': 20, 'Теплый Стан': 12}
    path.write_text(json.dumps({'date': day.isoformat(), 'plans': old_plans}), encoding='utf-8')
    assert mod.read_repair_plans(path, day) is None
    requests = []

    def fetch(plan_day, email, password, stations):
        requests.append(plan_day)
        assert stations == {*old_plans, 'Нагатино', 'Нагорная'}
        return {**old_plans, 'Нагатино': 7 if len(requests) > 1 else None}

    monkeypatch.setattr(mod, 'fetch_repair_plans', fetch)
    assert mod.sync_repair_plan()
    assert mod.sync_repair_plan()
    assert requests == [day, day]
    user = mod.db.session.get(mod.User, user_id)
    user.allowed_parks = [*user.allowed_parks, 'Нагатино']
    mod.db.session.add(mod.Task(board_number='160607', park='Нагатино', status='in_repair',
                                description='Ремонт', tag='waiting'))
    mod.db.session.commit()
    with client.session_transaction() as sess:
        sess['available_parks'] = [*sess['available_parks'], 'Нагатино']
        sess['selected_park'] = 'Нагатино'
    for html in (client.get('/').text, refresh(client).get_json()['counters_html']):
        assert 'План <strong>7</strong>' in html
        assert 'shift-plan-fact shift-plan-ok">1</strong>' in html


@pytest.mark.parametrize('station_name', ['Нагатино', 'Нагатинская'])
def test_repair_plan_accepts_nagatino_station_alias(monkeypatch, station_name):
    from contextlib import nullcontext
    from unittest.mock import Mock
    import repair_plan

    day = incontrol_now().date()
    session = Mock()
    session.post.return_value.status_code = 200
    session.get.return_value.json.return_value = {
        'date': day.isoformat(), 'filials': [{'ploshadki': [{'name': station_name, 'planToday': 19, 'setransRemont': 7}]}],
    }
    monkeypatch.setattr(repair_plan.requests, 'Session', lambda: nullcontext(session))
    assert repair_plan.fetch_repair_plans(day, 'test@example.com', 'test-password', {'Нагатино'}) == {'Нагатино': 7}

def test_contract_labels_show_digits_in_full_and_live_repair_rows(index_client):
    mod, client, _ = index_client
    contracts = [
        (mod.Car, '216644', 2),
        (mod.Car, '222150', 6),
        (mod.Elcar, 'МГТ0107-21', 7),
        (mod.Car, 'МГТ0105-21', 8),
        (mod.Elcar, 'МГТ234953-23', 9),
        (mod.Elcar, 'МГТ0019-25', 11),
        (mod.Car, 'МГТ0223-25', 12),
        (mod.Elcar, 'МГТ0084-25', 15),
        (mod.Elcar, '1670', 5),
    ]
    for number, (model, contract, _) in enumerate(contracts, start=164100):
        board = str(number)
        mod.db.session.add(model(bort=board, location='14 парк', contract=contract))
        mod.db.session.add(mod.Task(
            board_number=board, park='14 парк', status='in_repair', description='Ремонт', tag='waiting',
        ))
    mod.db.session.commit()

    for html in (client.get('/').text, refresh(client).get_json()['tasks_html']):
        assert html.count('class="repair-contract-label"') == len(contracts)
        for _, contract, label in contracts:
            assert f'title="Контракт {label} · № {contract}">{label}</span>' in html


def test_arrival_dates_follow_the_moscow_calendar_day(index_client):
    mod, client, _ = index_client
    today = incontrol_now().replace(hour=12, minute=15, second=0, microsecond=0)
    yesterday = today - timedelta(days=1)
    earlier = today - timedelta(days=3)
    mod.Task.query.filter_by(board_number='164076').one().created_at = today
    mod.Task.query.filter_by(board_number='164077').one().created_at = yesterday
    mod.db.session.add(mod.Task(
        board_number='164078', park='14 парк', description='Проверка', status='in_repair',
        tag='in_work', created_at=earlier,
    ))
    mod.db.session.commit()

    html = refresh(client).get_json()['tasks_html']
    assert 'Сегодня, 12:15' in html
    assert 'Вчера, 12:15' in html
    assert re.search(r'>\s*' + re.escape(earlier.strftime('%d.%m.%y %H:%M')) + r'\s*</time>', html)


def test_refresh_keeps_flash_and_saved_sort_settings(index_client):
    _, client, _ = index_client
    with client.session_transaction() as sess:
        sess['_flashes'] = [('success', 'Не терять уведомление')]
        sess['sort_by'] = 'created_at'
        sess['order'] = 'desc'
    response = refresh(client, '?sort_by=board_number&order=asc')
    assert response.status_code == 200
    with client.session_transaction() as sess:
        assert sess['_flashes'] == [('success', 'Не терять уведомление')]
        assert (sess['sort_by'], sess['order']) == ('created_at', 'desc')
    data = response.get_json()
    assert (data['sort_by'], data['order']) == ('board_number', 'asc')
    assert 'sort_by=board_number' in data['tasks_html']
    assert 'sort_by=created_at' not in data['tasks_html']


def test_new_and_completed_tasks_update_list_and_counters(index_client):
    mod, client, _ = index_client
    old = mod.Task.query.filter_by(board_number='164076').one()
    old.status = 'completed'
    old.completed_at = incontrol_now()
    mod.db.session.add(mod.Task(board_number='164088', park='14 парк', status='in_repair',
                               description='Новая заявка', tag='in_work'))
    mod.db.session.commit()
    data = refresh(client).get_json()
    assert '164076' not in data['tasks_html']
    assert '164088' in data['tasks_html']
    assert 'aria-label="Всего заявок: 2. Открыть топ работ"' in data['counters_html']
    assert 'Закрытых</span><strong>1</strong>' in data['counters_html']


def test_refresh_respects_explicit_sort(index_client):
    _, client, _ = index_client
    html = refresh(client, '?sort_by=board_number&order=desc').get_json()['tasks_html']
    assert html.index('164077') < html.index('164076')


def test_sort_headings_toggle_visible_status_and_event(index_client):
    mod, client, _ = index_client
    work = mod.Task.query.filter_by(board_number='164076').one()
    waiting = mod.Task.query.filter_by(board_number='164077').one()
    work.tag, work.event_type = 'in_work', 'сход'
    waiting.event_type = 'выезд'
    mod.db.session.commit()

    html = client.get('/').text
    assert 'sortDropdown' not in html
    for column in ('board_number', 'tag', 'event_type', 'created_at'):
        assert f'sort_by={column}&amp;order=asc' in html

    for column in ('tag', 'event_type'):
        asc = client.get(f'/?sort_by={column}&order=asc').text
        assert f'sort_by={column}&amp;order=desc' in asc
        assert asc.index('164077') < asc.index('164076')
        desc = refresh(client, f'?sort_by={column}&order=desc').get_json()['tasks_html']
        assert desc.index('164076') < desc.index('164077')


def test_empty_list_is_a_valid_refresh(index_client):
    mod, client, _ = index_client
    mod.Task.query.filter_by(park='14 парк').update({'status': 'completed'})
    mod.db.session.commit()
    data = refresh(client).get_json()
    assert 'data-task-id=' not in data['tasks_html']
    assert 'aria-label="Всего заявок: 0. Открыть топ работ"' in data['counters_html']


def test_changed_session_park_is_identified_in_response(index_client):
    _, client, _ = index_client
    with client.session_transaction() as sess:
        sess['selected_park'] = '1 парк'
    data = refresh(client).get_json()
    assert data['park'] == '1 парк'
    assert '100001' in data['tasks_html']
    assert '164076' not in data['tasks_html']


def test_other_company_cannot_read_task_fragments(index_client):
    mod, client, user_id = index_client
    mod.db.session.get(mod.User, user_id).company = 'Другая компания'
    mod.db.session.commit()
    response = refresh(client)
    assert response.status_code == 403
    assert 'tasks_html' not in response.get_json()


def test_logged_out_refresh_requires_login(app_ctx):
    response = refresh(app_ctx.application.test_client())
    assert response.status_code == 302
    assert '/login' in response.headers['Location']


def test_task_text_is_escaped_in_partial(index_client):
    mod, client, _ = index_client
    mod.Task.query.filter_by(board_number='164076').one().description = '<script>alert("x")</script>'
    mod.db.session.commit()
    html = refresh(client).get_json()['tasks_html']
    assert '<script>' not in html
    assert '&lt;script&gt;' in html


def test_fresh_csrf_allows_saving_after_old_token_expired(index_client, monkeypatch):
    import time
    from itsdangerous import URLSafeTimedSerializer, TimestampSigner
    mod, client, _ = index_client
    monkeypatch.setitem(mod.application.config, 'WTF_CSRF_ENABLED', True)
    with client.session_transaction() as sess:
        raw_token = sess['csrf_token']
        sess['_flashes'] = [('success', 'Не терять flash')]
    class ExpiredSigner(TimestampSigner):
        def get_timestamp(self):
            return int(time.time()) - 7200
    old_token = URLSafeTimedSerializer(mod.application.secret_key, salt='wtf-csrf-token', signer=ExpiredSigner).dumps(raw_token)
    task_id = mod.Task.query.filter_by(board_number='164076').one().id
    path = f'/add_comment/{task_id}'
    assert client.post(path, data={'comment': 'Просрочен'}, headers={'X-CSRFToken': old_token}).status_code == 400
    response = client.get('/index/csrf-token')
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    assert 'Set-Cookie' not in response.headers
    fresh_token = response.get_json()['csrf_token']
    saved = client.post(path, data={'comment': 'Сохранён'}, headers={
        'X-CSRFToken': fresh_token, 'X-Requested-With': 'XMLHttpRequest'})
    assert saved.status_code == 200
    assert saved.get_json()['comment'] == 'Сохранён'
    with client.session_transaction() as sess:
        assert sess['_flashes'] == [('success', 'Не терять flash')]


def test_manual_electric_contract_1670(index_client):
    mod, client, _ = index_client
    assert '<option value="1670"' in client.get('/add_elcar').text
    response = client.post('/add_elcar', data={
        'csrf_token': client.get('/index/csrf-token').get_json()['csrf_token'],
        'bort': '164076', 'vin': 'A1234567890123456', 'location': '14 парк',
        'year': '2020', 'gos_number': '', 'contract': '1670',
    })
    assert response.status_code == 302
    vehicle = mod.Elcar.query.filter_by(bort='164076').one()
    assert vehicle.contract == '1670'
    assert 'value="1670" selected' in client.get(f'/edit_elcar/{vehicle.id}').text
    counters = refresh(client).get_json()['contract_counters_html']
    assert 'title="Контракт 5 · № 1670">5</span>' in counters
    assert '<strong>1670</strong> - 1 ед.' in counters


@pytest.mark.parametrize('schedule_id', [None, '42'])
def test_change_to_status(index_client, schedule_id):
    mod, client, _ = index_client
    task = mod.Task.query.filter_by(board_number='164076').one()
    task.tag = 'to'
    task.id_to = schedule_id
    mod.db.session.commit()

    assert f'id="tagDropdown{task.id}"' in client.get('/').text
    token = client.get('/index/csrf-token').get_json()['csrf_token']
    response = client.post(f'/update_tag/{task.id}', data={'tag': 'in_work', 'csrf_token': token})
    assert response.status_code == 302
    mod.db.session.refresh(task)
    assert task.tag == 'in_work'
    assert task.id_to == schedule_id


def test_workshop_handoff(index_client):
    mod, client, uid = index_client
    user = mod.db.session.get(mod.User, uid)
    task = mod.Task.query.filter_by(board_number='164076').one()
    url = f'/tasks/{task.id}/repair-note'
    data = {'repair_note': 'Реле заменено',
            'csrf_token': client.get('/index/csrf-token').get_json()['csrf_token']}
    assert client.post(url, data=data).status_code == 403
    user.role = 'Мастер цеха'
    mod.db.session.commit()
    html = client.get('/').text
    assert 'Что устранили?' in html and url in html
    ready_button = re.search(r'<button[^>]*data-tag="success"[^>]*>', html).group()
    assert 'data-bs-target="#repairNoteModal"' in ready_button and 'tag-option' not in ready_button
    direct = client.post(f'/update_tag/{task.id}', data={'tag': 'success', 'csrf_token': data['csrf_token']})
    assert direct.status_code == 400
    mod.db.session.refresh(task)
    assert task.tag == 'waiting'
    assert client.post(url, data=dict(data, repair_note='   ')).status_code == 400
    assert client.post(url, data=data).status_code == 302
    assert task.tag == 'success' and task.status == 'in_repair'
    assert task.repair_note.ready and task.repair_note.author == user.full_name
    assert data['repair_note'] in refresh(client).get_json()['tasks_html']
    assert client.post(url, data=dict(data, repair_note='Готово')).status_code == 302
    assert task.repair_note.source_tag == 'waiting' and task.repair_note.note == 'Готово'
    task.status = 'completed'
    mod.db.session.commit()
    assert client.post(url, data=data).status_code == 409


def test_default_order_newest_request_first(index_client):
    mod, client, _ = index_client
    for day, board in enumerate(['164076', '164077'], 1):
        mod.Task.query.filter_by(board_number=board).one().created_at = datetime(2026, 1, day)
    mod.db.session.commit()
    manual = client.get('/?sort_by=board_number&order=asc').text
    assert manual.index('164076') < manual.index('164077')
    html = client.get('/').text
    assert html.index('164077') < html.index('164076')
    data = refresh(client).get_json()
    assert (data['sort_by'], data['order']) == ('created_at', 'desc')
    assert data['tasks_html'].index('164077') < data['tasks_html'].index('164076')
