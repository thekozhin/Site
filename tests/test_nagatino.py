from datetime import datetime

import pytest


@pytest.mark.parametrize('station', ['Нагатино', 'Нагорная'])
def test_selected_station_filters_vehicle_tabs_and_archive(app_ctx, station):
    mod = app_ctx
    parks = [station, '14 парк']
    user = mod.User(username='admin', password='unused', company='Сетранс', allowed_parks=parks)
    mod.db.session.add_all([
        user,
        mod.Car(bort='210001', location=parks[0]),
        mod.Car(bort='250001', location=parks[1]),
        mod.Elcar(bort='220001', location=parks[0]),
        mod.Elcar(bort='250002', location=parks[1]),
        mod.Task(board_number='210001', park=parks[0], status='completed',
                 description='Проверка', completed_at=datetime(2026, 12, 17)),
        mod.Task(board_number='250001', park=parks[1], status='completed',
                 description='Проверка', completed_at=datetime(2026, 12, 17)),
    ])
    mod.db.session.commit()

    client = mod.application.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(user.id)
        session['_fresh'] = True
        session['available_parks'] = parks
        session['selected_park'] = parks[0]

    for route, own, other in [
        ('/buses', '210001', '250001'),
        ('/buses?park=all', '210001', '250001'),
        ('/electrobuses?park=all', '220001', '250002'),
        ('/about?search=Проверка', '210001', '250001'),
    ]:
        response = client.get(route)
        assert response.status_code == 200
        assert own in response.text
        assert other not in response.text

    response = client.get('/get_vehicles?park=14+парк')
    assert {vehicle['bort'] for vehicle in response.json['vehicles']} == {'210001', '220001'}
    assert mod.detect_to_park(f'Площадка {station}') == station


@pytest.mark.parametrize('source, expected', [
    ('222150', '222150'),
    ('0173200001419001670   от 30.01.2020', '1670'),
    ('МГТ 0173200001419001670 от 30.01.2020', '1670'),
    ('1670', '1670'),
])
def test_nagornaya_vehicle_import(source, expected, app_ctx):
    from io import BytesIO

    from openpyxl import Workbook
    from vehicle_excel_sync import read_vehicle_rows

    book = Workbook()
    book.active.append(['Гос. номер', 'Гаражный номер', 'Год выпуска', 'VIN', 'Площадка',
                        'Дата и номер договора СО', 'Общий пробег', 'Модель'])
    vin = 'A1234567890123456'
    book.active.append(['', '280001', 2025, vin, 'Площадка 28 Нагорная (Электролитный пр-д, д.4)',
                        source, 100, 'ЛиАЗ'])
    stream = BytesIO()
    book.save(stream)
    stream.seek(0)
    vehicle = read_vehicle_rows(stream, {'Нагорная'})[vin]
    assert vehicle['location'] == 'Нагорная'
    assert vehicle['contract'] == expected
    if expected == '1670':
        assert expected in app_ctx.ELECTRIC_CONTRACTS
