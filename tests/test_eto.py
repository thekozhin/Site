from datetime import date, datetime, timedelta
from threading import Event
from io import BytesIO
from unittest.mock import Mock

import pytest
from openpyxl import Workbook

import eto

DAY = date(2026, 12, 22)
PARK = 'Нагорная'


def task(ident=22548606, phase=2):
    return dict(id=ident, type_work=dict(id=19579, work_name=eto.WORK_NAME),
                organization_performer=dict(id=1065), stage='in_work', phase=dict(id=phase),
                creation_date=1797948001, additional_fields=[dict(id=363, field_name=eto.ODOMETER, value=None)],
                serviced_object=dict(object_name='УХ84677', additional_fields=[
                    dict(field_name='Бортовой номер', value='461325'), dict(field_name='VIN', value='TESTVIN')]))


def workbook(*rows):
    book = Workbook()
    book.active.append(['Борт', 'Пробег, км'])
    for row in rows:
        book.active.append(row)
    data = BytesIO()
    book.save(data)
    data.seek(0)
    return data


def test_excel():
    assert eto.read_excel(workbook([461325, '123 456'], ['001', 0], [1, None])) == {'461325': 123456, '001': 0}
    for rows in [([1, 100], [1, 101]), ([1, -1],), ([1, 1.5],), ([1, '=1+2'],)]:
        with pytest.raises(eto.EtoError):
            eto.read_excel(workbook(*rows))


@pytest.fixture
def page(app_ctx, monkeypatch):
    m = app_ctx
    monkeypatch.setitem(m.application.config, 'WTF_CSRF_ENABLED', False)
    user = m.User(username='eto', password='test', company='Сетранс', allowed_parks=[PARK])
    m.db.session.add(user)
    m.db.session.commit()
    client = m.application.test_client()
    with client.session_transaction() as s:
        s.update(_user_id=str(user.id), _fresh=True, selected_park=PARK, available_parks=[PARK])
    api = Mock()
    monkeypatch.setattr(m, 'incontrol_integration', api)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(m, 'eto_pool', pool)
        yield client, api


def submit(client, items):
    return client.post('/eto/complete?date=2026-12-22', json=dict(park=PARK, items=items))


def wait_for_job(m):
    m.eto_pool.submit(lambda: None).result(timeout=5)
    m.db.session.expire_all()


def status_url(response):
    return f"/eto/jobs/{response.json['id']}?date=2026-12-22"


def test_list_and_import(page):
    client, api = page
    remote = api._make_incontrol_client.return_value
    remote._get.side_effect = [
        dict(results=[task(1, 4), dict(task(2), creation_date=1797800000)], next=True),
        dict(results=[task(), task()], next=None)]
    html = client.get('/eto?date=2026-12-22').get_data(as_text=True)
    assert html.count('data-board="461325"') == 1
    assert 'TESTVIN' in html and 'УХ84677' in html and 'ID22548606' in html
    assert remote._get.call_args.args[1]['page'] == 2
    response = client.post('/eto/import', data={'file': (workbook([461325, 10]), 'file.xlsx')})
    assert response.json == {'values': {'461325': 10}}


@pytest.mark.parametrize('km', ['', '0', '123456'])
def test_finish(page, app_ctx, monkeypatch, km):
    client, api = page
    monkeypatch.setattr(app_ctx, 'ensure_session', Mock())
    monkeypatch.setitem(app_ctx.application.extensions['incontrol_accounts'], 'remember_auth', Mock())
    flow = Mock(org=1065)
    monkeypatch.setattr(app_ctx, 'RejectionFlow', Mock(return_value=flow))
    checked = task(phase=4)
    checked['additional_fields'][0]['value'] = km or None
    flow.task.side_effect = [task(), checked]
    flow.phase_ids.return_value = {'выполнено': 4}
    response = submit(client, [dict(id=22548606, board='461325', km=km)])
    assert response.status_code == 202
    wait_for_job(app_ctx)
    result = client.get(status_url(response)).json
    assert not result['active'] and result['processed'] == 1 and not result['errors']
    patch = {'phase_id': 4}
    if km:
        patch['additional_fields'] = [dict(id=363, value=int(km))]
    flow.request.assert_called_once_with('PATCH', '/tasks/22548606/', patch)


def test_refuse_changed_park(page):
    client, api = page
    assert client.post('/eto/complete?date=2026-12-22', json=dict(park='1 парк')).status_code == 409
    api.personal_client.assert_not_called()


def test_refuse_changed_tasks():
    flow = Mock(org=1065)
    for changed in [task(phase=4), dict(task(), parent_task=1), dict(task(), creation_date=1797800000),
                    dict(task(), type_work={'id': 42}), dict(task(), organization_performer={'id': 42}),
                    dict(task(), additional_fields=[])]:
        flow.task.return_value = changed
        with pytest.raises(eto.RejectionError):
            eto.complete(flow, 22548606, DAY, 10, '')
    flow.request.assert_not_called()


def test_background_progress_and_duplicate(page, app_ctx, monkeypatch):
    client, api = page
    start, resume = Event(), Event()
    monkeypatch.setattr(app_ctx, 'ensure_session', Mock())
    monkeypatch.setitem(app_ctx.application.extensions['incontrol_accounts'], 'remember_auth', Mock())
    monkeypatch.setattr(app_ctx, 'RejectionFlow', Mock())
    calls = []

    def close(flow, ident, day, km, original):
        calls.append((ident, km))
        if ident == 1:
            start.set()
            assert resume.wait(5)
        else:
            raise eto.RejectionError('Ошибка этапа')

    monkeypatch.setattr(eto, 'complete', close)
    items = [dict(id=1, board='461325', km='42'), dict(id=2, board='461326')]
    try:
        response = submit(client, items)
        assert response.status_code == 202 and start.wait(2)
        assert submit(client, items).status_code == 409
        assert client.get(status_url(response)).json['active']
        api._make_incontrol_client.return_value._get.return_value = dict(results=[])
        assert '"active": true' in client.get('/eto?date=2026-12-22').get_data(as_text=True)
    finally:
        resume.set()
    wait_for_job(app_ctx)
    status = client.get(status_url(response)).json
    assert not status['active'] and status['processed'] == 2
    assert status['errors'] == {'2': 'Ошибка этапа'}
    assert calls == [(1, 42), (2, None)]
    other = app_ctx.User(username='second', password='test', company='Сетранс', allowed_parks=[PARK])
    app_ctx.db.session.add(other)
    app_ctx.db.session.commit()
    with client.session_transaction() as session:
        session['_user_id'] = str(other.id)
    app_ctx.db.session.remove()
    from flask import g
    g.pop('_login_user', None)
    assert client.get(status_url(response)).status_code == 404


def test_stale_job(page, app_ctx):
    client, api = page
    job = app_ctx.EtoJob(user_id=1, park=PARK, day=DAY, items=[], active=True,
                          updated=datetime.utcnow() - timedelta(minutes=10))
    app_ctx.db.session.add(job)
    app_ctx.db.session.commit()
    status = client.get(f'/eto/jobs/{job.id}?date=2026-12-22').json
    assert not status['active'] and 'прервана' in status['message']


def test_invalid_batch(page):
    client, api = page
    item = dict(id=1, board='461325')
    for batch in [[], [item, item], [item, dict(id=2, board='1', km='-1')]]:
        assert submit(client, batch).status_code == 400
    api.personal_client.assert_not_called()
