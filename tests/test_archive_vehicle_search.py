from datetime import datetime

from io import BytesIO

import pytest
from openpyxl import load_workbook
from flask import session as csrf_session
from flask_wtf.csrf import generate_csrf


@pytest.mark.parametrize(('username', 'task_park', 'expected'), [
    ('admin', '14 парк', 302), ('archive-viewer', '14 парк', 403), ('admin', '1 парк', 403),
])
def test_archive_return_requires_username_and_park_access(app_ctx, username, task_park, expected):
    mod = app_ctx
    user = mod.User(username=username, password='unused', company='Сетранс', allowed_parks=['14 парк'])
    task = mod.Task(board_number='164477', park=task_park, description='Проверка', status='completed',
                    completed_work='Диагностика', completed_at=datetime(2026, 12, 7, 9), tag='success',
                    incontrol_task_id=22091046, author_closed='Приёмщик')
    mod.db.session.add_all([user, task])
    mod.db.session.commit()
    client = mod.application.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(user.id)
        session['_fresh'] = True
        session['available_parks'] = ['14 парк']
        session['selected_park'] = '14 парк'
    with mod.application.test_request_context():
        token = generate_csrf()
        csrf_value = csrf_session['csrf_token']
    with client.session_transaction() as session:
        session['csrf_token'] = csrf_value

    action = f'/about/{task.id}/return-to-repair'
    assert (action in client.get('/about').text) == (expected == 302)
    assert client.post(action, data={'csrf_token': token}).status_code == expected
    if expected == 302:
        assert (task.status, task.tag, task.completed_at, task.author_closed) == ('in_repair', 'in_work', None, None)
        assert task.incontrol_task_id == 22091046 and task.completed_work == 'Диагностика'
        assert action not in client.get('/about').text
    else:
        assert task.status == 'completed'


@pytest.mark.parametrize(
    ('model_name', 'edit_route'),
    [('Car', 'edit_car'), ('Elcar', 'edit_elcar')],
)
def test_archive_follows_vehicle_across_parks_and_board_changes(app_ctx, model_name, edit_route, monkeypatch):
    mod = app_ctx
    parks = ['1 парк', '14 парк']
    vin = 'ARCHIVE-VEHICLE-VIN'
    closed_at = datetime(2026, 11, 25, 10)
    user = mod.User(username='archive-test', password='unused', company='Сетранс', allowed_parks=parks)
    vehicle = getattr(mod, model_name)(bort='164477', vin=vin, location=parks[0])
    archived = mod.Task(
        board_number='164477', description='Архив без VIN', park=parks[0],
        status='completed', completed_at=closed_at, work_in=closed_at,
        comment='Проверить крепёж',
    )
    mod.db.session.add_all([
        user, vehicle, archived,
        mod.Task(
            board_number='164400', vin=vin, description='Архив с прежним номером', park=parks[0],
            status='completed', completed_at=closed_at,
        ),
        mod.Task(
            board_number='164477', vin='DIFFERENT-VIN', description='Другой автобус', park=parks[0],
            status='completed', completed_at=closed_at,
        ),
        mod.Task(
            board_number='164477', vin=vin, description='Недоступный парк', park='18 парк',
            status='completed', completed_at=closed_at,
        ),
        mod.Task(
            board_number='164477', vin=vin, description='Незакрытые работы', park=parks[0],
            status='in_repair',
        ),
    ])
    mod.db.session.commit()

    client = mod.application.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(user.id)
        session['_fresh'] = True
        session['available_parks'] = parks
        session['selected_park'] = parks[1]

    with mod.application.test_request_context():
        csrf_token = generate_csrf()
        csrf_value = csrf_session['csrf_token']
    with client.session_transaction() as session:
        session['csrf_token'] = csrf_value

    response = client.post(f'/{edit_route}/{vehicle.id}', data={
        'bort': '162999', 'vin': vin, 'location': parks[1], 'year': 2024,
        'gos_number': 'А001АА777', 'contract': '', 'models': '', 'comments': '',
        'csrf_token': csrf_token,
    })
    assert response.status_code == 302
    assert (archived.board_number, archived.vin, archived.park) == ('164477', vin, parks[0])
    assert 'Архив без VIN' not in client.get('/about').get_data(as_text=True)

    for search in ('162999', '2999', '6299', 'А001АА777', vin):
        response = client.get('/about', query_string={'search': search})
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'Архив без VIN' in html, search
        assert 'Архив с прежним номером' in html
        assert 'Другой автобус' not in html
        assert 'Недоступный парк' not in html
        assert 'Незакрытые работы' not in html

    assert 'Архив без VIN' in client.get('/about?search=164477').get_data(as_text=True)
    html = client.get('/about?search=162999').text
    assert 'download=history' in html
    export = client.get('/about?search=162999&download=history')
    sheet = load_workbook(BytesIO(export.data)).active
    assert '162999' in sheet['A1'].value
    assert sorted(cell.value for cell in sheet['G'][3:]) == ['Архив без VIN', 'Архив с прежним номером']
    assert 'data-bs-target="#archiveExportModal"' in client.get('/about').text
    short_html = client.get('/about?search=2999').text
    assert 'search=162999&amp;download=history' in short_html
    assert 'Архив с прежним номером' in client.get('/about?search=4400').text
    mod.db.session.add(mod.Task(
        board_number='172999', vin='SECOND-VIN', description='Второй борт',
        park=parks[1], status='completed', completed_at=closed_at,
    ))
    mod.db.session.commit()
    multiple = client.get('/about?search=2999').text
    assert 'Второй борт' in multiple and 'Архив с прежним номером' in multiple
    assert 'download=history' not in multiple
    modal_id = f'editTaskModal-{archived.id}'
    assert f'data-bs-target="#{modal_id}"\n' in html
    assert 'data-archive-comment title="Открыть комментарий"' in html
    modal = html.split(f'id="{modal_id}"', 1)[1]
    assert 'data-archive-comment-focus>Комментарий к заявке' in modal
    assert 'Проверить крепёж' in modal
    response = client.get('/about?search=162999&date_from=2026-11-26')
    assert 'Архив без VIN' not in response.get_data(as_text=True)

    order = {}

    class TestDocument:
        def __init__(self, _):
            pass

        def render(self, context):
            order.update(context)

        def save(self, stream):
            stream.write(b'order')

    monkeypatch.setattr(mod, 'DocxTemplate', TestDocument)
    assert client.get(f'/print_completed_task/{archived.id}').data == b'order'
    assert order['park_name'] == mod.PARK_NAME.get(parks[0], parks[0])
    assert order['vehicle']['bort'] == '164477'
    assert order['vehicle']['vin'] == vin
