from datetime import date
from io import BytesIO

import openpyxl
import pytest


def schedule_excel(park_col, empty=False):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    if not empty:
        board_col = park_col + 1
        for row, day, park, board in [
            (2, 19, '1-й а/парк Коньково', 164424),
            (6, 21, 'ЭЛ-СЫ\nКрасная Пахра', 460734),
        ]:
            for offset in (0, 2):
                col = board_col + offset
                sheet.cell(row, col, f'{day + offset // 2}.12 (сб)')
                sheet.merge_cells(start_row=row, start_column=col, end_row=row, end_column=col + 1)
                sheet.cell(row + 1, col, board + offset)
                sheet.cell(row + 1, col + 1, 'ТО1-435')
            sheet.cell(row + 1, park_col, park)
    file = BytesIO()
    workbook.save(file)
    file.seek(0)
    return file


@pytest.mark.parametrize('park_col', [1, 2, 3, 30])
def test_upload_schedule_with_variable_column_offset(app_ctx, monkeypatch, park_col):
    mod = app_ctx
    monkeypatch.setitem(mod.application.config, 'WTF_CSRF_ENABLED', True)
    user = mod.User(username='admin', password='unused', company='Сетранс', allowed_parks=['1 парк', 'Красная Пахра'])
    mod.db.session.add(user)
    mod.db.session.commit()
    client = mod.application.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user.id)
        sess['_fresh'] = True
    token = client.get('/csrf-token').json['csrf_token']

    for _ in range(2):
        response = client.post('/to_schedule/upload_excel', data={
            'excel_file': (schedule_excel(park_col), 'schedule.xlsx'),
            'year': '2026', 'csrf_token': token,
        })
        assert response.status_code == 302
        assert 'month=12&year=2026' in response.location
        assert {(r.date, r.park, r.bort, r.to_type) for r in mod.TOSchedule.query.all()} == {
            (date(2026, 12, 19), '1 парк', '164424', 'ТО1 435000'),
            (date(2026, 12, 20), '1 парк', '164426', 'ТО1 435000'),
            (date(2026, 12, 21), 'Красная Пахра', '460734', 'ТО1 435000'),
            (date(2026, 12, 22), 'Красная Пахра', '460736', 'ТО1 435000'),
        }
        assert mod.TOSchedule.query.count() == 4

    response = client.post('/to_schedule/upload_excel', data={
        'excel_file': (schedule_excel(park_col, empty=True), 'empty.xlsx'),
        'year': '2026', 'csrf_token': token,
    })
    assert response.status_code == 302
    with client.session_transaction() as sess:
        assert sess['_flashes'][-1] == ('error', 'В Excel-файле не найдены записи графика ТО')
    assert mod.TOSchedule.query.count() == 4


def test_mgt_schedule_only(app_ctx):
    mod = app_ctx
    user = mod.User(username='mgt', password='unused', company='МГТ', allowed_parks=['1 парк'])
    mod.db.session.add(user)
    mod.db.session.commit()
    client = mod.application.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user.id)
        sess['selected_park'] = '1 парк'

    assert client.get('/').location == '/to_schedule'
    assert client.get('/export_tasks').status_code == 403
    token = client.get('/csrf-token').json['csrf_token']
    assert client.post('/login', data={'csrf_token': token}).status_code == 403
    page = client.get('/to_schedule')
    assert page.status_code == 200
    assert 'График ТО' in page.text
    assert 'Эвакуация' not in page.text
    assert 'site-search' not in page.text
    assert client.get('/logout').status_code == 302
