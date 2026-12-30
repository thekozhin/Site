"""Сохранение согласования и счётчик заявок текущего парка."""
from datetime import date
import re

import pytest


@pytest.fixture
def body_page(app_ctx, monkeypatch):
    import body_repair_sync as body
    mod = app_ctx
    monkeypatch.setattr(body, '_body_repair_schema_ready', False)
    monkeypatch.setitem(mod.application.config, 'WTF_CSRF_ENABLED', True)
    user = mod.User(username='body-approval', password='unused', full_name='Тест',
                    company='Сетранс', allowed_parks=['14 парк'])
    mod.db.session.add(user)
    records = [
        body.BodyRepair(park='14 парк', bort='164001', reason='Ремонт', started_at=date.today()),
        body.BodyRepair(park='14 парк', bort='164001', reason='Вторая запись того же борта'),
        body.BodyRepair(park='14 парк', bort='164002', reason='Другой борт'),
        body.BodyRepair(park='14 парк', bort='164003', reason='Готовый', is_completed=True, is_approved=True),
        body.BodyRepair(park='1 парк', bort='100001', reason='Другой парк'),
    ]
    mod.db.session.add_all(records)
    mod.db.session.commit()
    record_ids = [record.id for record in records]
    client = mod.application.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user.id)
        sess['_fresh'] = True
        sess['available_parks'] = ['14 парк']
        sess['selected_park'] = '14 парк'
    response = client.get('/body-repair')
    assert response.status_code == 200
    token = re.search(r'name="csrf_token" value="([^"]+)"', response.get_data(as_text=True))[1]
    return mod, body, client, record_ids, token


def post_approval(page, record_id, values=None):
    _, _, client, _, token = page
    return client.post(f'/body-repair/{record_id}/approval', data=values or {}, headers={'X-CSRFToken': token})


def test_approval_is_unchecked_by_default_and_round_trips(body_page):
    mod, body, client, ids, _ = body_page
    assert mod.db.session.get(body.BodyRepair, ids[0]).is_approved is False
    for _ in range(2):
        response = post_approval(body_page, ids[0], {'is_approved': '1', 'tab': 'in_work', 'scroll_y': '601'})
        assert response.status_code == 302
        assert 'scroll_y=601' in response.headers['Location']
        mod.db.session.expire_all()
        record = mod.db.session.get(body.BodyRepair, ids[0])
        assert record.is_approved is True
        assert record.is_completed is False
        assert record.reason == 'Ремонт'
    assert post_approval(body_page, ids[0]).status_code == 302
    mod.db.session.expire_all()
    assert mod.db.session.get(body.BodyRepair, ids[0]).is_approved is False


def test_counter_counts_all_active_requests_in_current_park_on_both_tabs(body_page):
    _, _, client, _, _ = body_page
    for tab in ['in_work', 'ready']:
        html = client.get(f'/body-repair?tab={tab}').get_data(as_text=True)
        assert 'id="bodyRepairCount">3</strong>' in html
        assert html.index('>Готовые</a>') < html.index('id="bodyRepairCount"')


def test_checked_flag_is_rendered_and_preserved_on_completion(body_page):
    mod, body, client, ids, token = body_page
    post_approval(body_page, ids[0], {'is_approved': '1'})
    response = client.post(f'/body-repair/{ids[0]}/complete', data={'amount': '123,45'}, headers={'X-CSRFToken': token})
    assert response.status_code == 302
    html = client.get('/body-repair?tab=ready').get_data(as_text=True)
    checkbox = re.search(r'<input[^>]*aria-label="СБИС по борту 164001"[^>]*>', html)[0]
    assert 'checked' not in checkbox
    assert 'disabled' not in checkbox
    assert 'tab=in_work' in response.location
    assert '123,45' in html
    assert 'Дата завершения' in html
    header = html.split('<thead>')[1].split('</thead>')[0]
    assert 'СГЛ' not in header and 'Дата начала' not in header and 'Статус' not in header
    assert f'/body-repair/{ids[0]}/approval' not in html
    # Вторая активная запись 164001 остаётся — счётчик бортов не уменьшается.
    assert 'id="bodyRepairCount">2</strong>' in html
    mod.db.session.expire_all()
    assert mod.db.session.get(body.BodyRepair, ids[0]).is_approved is True


def test_other_park_and_completed_records_cannot_be_changed(body_page):
    mod, body, _, ids, _ = body_page
    assert post_approval(body_page, ids[4], {'is_approved': '1'}).status_code == 404
    assert post_approval(body_page, ids[3], {'is_approved': '0'}).status_code == 400
    mod.db.session.expire_all()
    assert mod.db.session.get(body.BodyRepair, ids[4]).is_approved is False
    assert mod.db.session.get(body.BodyRepair, ids[3]).is_approved is True


def test_approval_requires_csrf_and_valid_value(body_page):
    mod, body, client, ids, _ = body_page
    assert client.post(f'/body-repair/{ids[0]}/approval', data={'is_approved': '1'}).status_code == 400
    assert post_approval(body_page, ids[0], {'is_approved': 'unexpected'}).status_code == 400
    mod.db.session.expire_all()
    assert mod.db.session.get(body.BodyRepair, ids[0]).is_approved is False


def test_unavailable_selected_park_is_forbidden(body_page):
    _, _, client, ids, _ = body_page
    with client.session_transaction() as sess:
        sess['selected_park'] = '1 парк'
    assert post_approval(body_page, ids[0], {'is_approved': '1'}).status_code == 403


def test_empty_park_count_is_zero(body_page):
    _, _, client, _, _ = body_page
    with client.session_transaction() as sess:
        sess['selected_park'] = None
    html = client.get('/body-repair').get_data(as_text=True)
    assert 'id="bodyRepairCount">0</strong>' in html
    assert 'colspan="11"' in html


def test_google_sync_preserves_local_approval(body_page, monkeypatch):
    mod, body, _, ids, _ = body_page
    record = mod.db.session.get(body.BodyRepair, ids[0])
    record.is_approved = True
    record.source_link = 'https://example.test/repair/1'
    record.repair_status = 'in_work'
    mod.db.session.commit()
    row = [''] * 14
    row[5], row[7], row[8], row[13] = '164001', 'Теплый Стан', date.today().strftime('%d.%m.%Y'), 'В работе'
    class Worksheet:
        def get_all_values(self):
            return [[''] * 14, row]
        def batch_update(self, *args, **kwargs):
            pass
    monkeypatch.setattr(body, '_get_links_by_row', lambda *args: {2: 'https://example.test/repair/1'})
    result = body._sync_one_sheet(object(), body.SHEET_CONFIGS[0], Worksheet())
    assert result['updated'] == 1
    mod.db.session.expire_all()
    assert mod.db.session.get(body.BodyRepair, ids[0]).is_approved is True


def post_reopen(page, record_id):
    _, _, client, _, token = page
    return client.post(f'/body-repair/{record_id}/reopen', headers={'X-CSRFToken': token})


def test_reopen_preserves_approval_and_details_and_updates_counter(body_page):
    mod, body, client, ids, _ = body_page
    record = mod.db.session.get(body.BodyRepair, ids[3])
    record.work_order, record.note, record.repair_type = '12345', 'Сохранить', 'warranty'
    record.started_at = date(2026, 11, 1)
    mod.db.session.commit()
    response = post_reopen(body_page, ids[3])
    assert response.status_code == 302
    assert 'tab=in_work' in response.headers['Location']
    mod.db.session.expire_all()
    record = mod.db.session.get(body.BodyRepair, ids[3])
    assert record.is_completed is False
    assert record.completed_at is None
    assert record.repair_status == 'in_work'
    assert record.is_approved is True
    assert (record.work_order, record.note, record.repair_type, record.started_at) == ('12345', 'Сохранить', 'warranty', date(2026, 11, 1))
    assert record.reopen_pending is False
    html = client.get('/body-repair').get_data(as_text=True)
    assert 'id="bodyRepairCount">4</strong>' in html
    assert '164003' in html


def test_repeated_reopen_does_not_duplicate_or_reset_active_status(body_page):
    mod, body, _, ids, _ = body_page
    post_reopen(body_page, ids[3])
    record = mod.db.session.get(body.BodyRepair, ids[3])
    record.repair_status = 'waiting_parts'
    mod.db.session.commit()
    assert post_reopen(body_page, ids[3]).status_code == 302
    mod.db.session.expire_all()
    assert mod.db.session.get(body.BodyRepair, ids[3]).repair_status == 'waiting_parts'
    assert body.BodyRepair.query.count() == 5


def test_reopen_requires_csrf_and_park_access(body_page):
    mod, body, client, ids, _ = body_page
    assert client.post(f'/body-repair/{ids[3]}/reopen').status_code == 400
    assert post_reopen(body_page, ids[4]).status_code == 404
    with client.session_transaction() as sess:
        sess['selected_park'] = '1 парк'
    assert post_reopen(body_page, ids[3]).status_code == 403
    mod.db.session.expire_all()
    assert mod.db.session.get(body.BodyRepair, ids[3]).is_completed is True


def test_reopen_is_post_only(body_page):
    _, _, client, ids, _ = body_page
    assert client.get(f'/body-repair/{ids[3]}/reopen').status_code == 405


def test_reopen_button_is_per_ready_row_only(body_page):
    _, _, client, ids, _ = body_page
    ready = client.get('/body-repair?tab=ready').get_data(as_text=True)
    assert f'/body-repair/{ids[3]}/reopen' in ready
    assert '<span>Возврат</span>' not in ready
    assert 'bi-arrow-counterclockwise' in ready
    assert 'aria-label="Вернуть борт 164003 в работу"' in ready
    active = client.get('/body-repair?tab=in_work').get_data(as_text=True)
    assert '/reopen' not in active


def prepare_reopened_google_record(page, monkeypatch, fail=False):
    mod, body, _, ids, _ = page
    record = mod.db.session.get(body.BodyRepair, ids[3])
    record.source_link = 'https://example.test/repair/reopen'
    mod.db.session.commit()
    post_reopen(page, ids[3])
    row = [''] * 14
    row[5], row[7], row[13] = '164003', 'Теплый Стан', 'Готово'
    class Worksheet:
        def __init__(self):
            self.updates = []
        def get_all_values(self):
            return [[''] * 14, row]
        def batch_update(self, updates, **kwargs):
            if fail:
                raise RuntimeError('Google unavailable')
            self.updates.extend(updates)
            for update in updates:
                if update['range'] == 'N2':
                    row[13] = update['values'][0][0]
    monkeypatch.setattr(body, '_get_links_by_row', lambda *args: {2: record.source_link})
    return Worksheet(), row


def test_reopen_is_sent_to_google_before_accepting_old_ready_status(body_page, monkeypatch):
    mod, body, _, ids, _ = body_page
    worksheet, row = prepare_reopened_google_record(body_page, monkeypatch)
    body._sync_one_sheet(object(), body.SHEET_CONFIGS[0], worksheet)
    mod.db.session.expire_all()
    record = mod.db.session.get(body.BodyRepair, ids[3])
    assert record.is_completed is False
    assert record.reopen_pending is False
    assert record.is_approved is True
    assert {'range': 'N2', 'values': [['В работе']]} in worksheet.updates
    # После успешной отправки новое завершение заказчиком снова принимается.
    row[13] = 'Готово'
    body._sync_one_sheet(object(), body.SHEET_CONFIGS[0], worksheet)
    mod.db.session.expire_all()
    assert mod.db.session.get(body.BodyRepair, ids[3]).is_completed is True
    assert row[13] == 'Готов'
    assert {'range': 'N2', 'values': [['Готов']]} in worksheet.updates


def test_failed_google_write_keeps_reopened_record_in_work(body_page, monkeypatch):
    mod, body, _, ids, _ = body_page
    worksheet, _ = prepare_reopened_google_record(body_page, monkeypatch, fail=True)
    with pytest.raises(RuntimeError, match='Google unavailable'):
        body._sync_one_sheet(object(), body.SHEET_CONFIGS[0], worksheet)
    mod.db.session.remove()
    record = mod.db.session.get(body.BodyRepair, ids[3])
    assert record.is_completed is False
    assert record.reopen_pending is True


def test_completing_again_cancels_pending_reopen(body_page, monkeypatch):
    mod, body, client, ids, token = body_page
    prepare_reopened_google_record(body_page, monkeypatch)
    response = client.post(f'/body-repair/{ids[3]}/complete', data={'amount': '123,45'}, headers={'X-CSRFToken': token})
    assert response.status_code == 302
    mod.db.session.expire_all()
    record = mod.db.session.get(body.BodyRepair, ids[3])
    assert record.is_completed is True
    assert record.reopen_pending is False


@pytest.mark.parametrize('config_index,target_cell', [(0, 'P2'), (1, 'P2')])
@pytest.mark.parametrize('ready', [False, True])
def test_google_sync_exports_reason_to_matching_sheet_column(body_page, monkeypatch, config_index, target_cell, ready):
    mod, body, _, ids, _ = body_page
    config = body.SHEET_CONFIGS[config_index]
    record = mod.db.session.get(body.BodyRepair, ids[0])
    record.source_link = 'https://example.test/repair/reason'
    record.reason = 'Замена повреждённой панели'
    record.is_completed = ready
    mod.db.session.commit()
    row = [''] * 16
    row[5], row[7] = '164001', 'Теплый Стан'
    row[config['status_col']] = 'Готово' if ready else 'В работе'
    row[config['reason_col']] = 'Прежняя причина'

    class Worksheet:
        def __init__(self):
            self.updates = []

        def get_all_values(self):
            return [[''] * 16, row]

        def batch_update(self, updates, **kwargs):
            self.updates.extend(updates)

    worksheet = Worksheet()
    monkeypatch.setattr(body, '_get_links_by_row', lambda *args: {2: record.source_link})
    body._sync_one_sheet(object(), config, worksheet)
    assert {'range': target_cell, 'values': [['Замена повреждённой панели']]} in worksheet.updates
    assert record.reason == 'Замена повреждённой панели'

    # Совпадающее значение и пустая причина на сайте не перезаписывают Google.
    row[config['reason_col']] = record.reason
    worksheet.updates.clear()
    body._sync_one_sheet(object(), config, worksheet)
    assert not any(update['range'] == target_cell for update in worksheet.updates)
    record.reason = ''
    mod.db.session.commit()
    row[config['reason_col']] = 'Причина в Google'
    worksheet.updates.clear()
    body._sync_one_sheet(object(), config, worksheet)
    assert not any(update['range'] == target_cell for update in worksheet.updates)


@pytest.mark.parametrize('park,source', [('1 парк', 'Коньково'), ('Красная Пахра', 'Красная Пахра')])
def test_google_sync_new_parks_only_import_matching_rows(body_page, monkeypatch, park, source):
    mod, body, _, _, _ = body_page
    rows = [[''] * 16]
    links = {}
    for number, name in enumerate(['Теплый Стан', 'Коньково', 'Красная Пахра', 'Другой парк'], start=2):
        row = [''] * 16
        row[5], row[7], row[13] = str(200000 + number), name, 'В работе'
        rows.append(row)
        links[number] = f'https://example.test/repair/park/{number}'

    class Worksheet:
        def get_all_values(self):
            return rows

        def batch_update(self, updates, **kwargs):
            pass

    monkeypatch.setattr(body, '_get_links_by_row', lambda *args: links)
    body._sync_one_sheet(object(), body.SHEET_CONFIGS[0], Worksheet(), park=park)
    records = body.BodyRepair.query.filter(body.BodyRepair.source_link.isnot(None)).all()
    assert len(records) == 1
    record = records[0]
    assert record.park == park
    source_row = next(number for number, row in enumerate(rows) if row[7] == source)
    assert record.bort == rows[source_row][5]
    assert record.source_link == links[source_row + 1]


@pytest.mark.parametrize('park', ['1 парк', 'Красная Пахра'])
def test_new_park_sync_only_opens_first_sheet(body_page, monkeypatch, park):
    _, body, client, _, token = body_page
    opened, synced = [], []
    monkeypatch.setattr(body.ServiceAccountCredentials, 'from_json_keyfile_name', lambda *args: object())

    class GoogleClient:
        def open_by_key(self, key):
            return object()

    monkeypatch.setattr(body.gspread, 'authorize', lambda *args: GoogleClient())
    monkeypatch.setattr(body, '_get_sheet', lambda sheet, gid: opened.append(gid) or object())
    def sync(sheet, config, worksheet, park):
        synced.append((config['gid'], park))
        return {'imported': 0, 'written': 0}
    monkeypatch.setattr(body, '_sync_one_sheet', sync)
    with client.session_transaction() as sess:
        sess['selected_park'] = park
        sess['available_parks'] = [park]
    assert 'Синхронизировать с Google' in client.get('/body-repair').get_data(as_text=True)
    response = client.post('/body-repair/sync', headers={'X-CSRFToken': token})
    assert response.status_code == 302
    assert opened == [870612608]
    assert synced == [(870612608, park)]


@pytest.mark.parametrize('status',['Готов','Готово',' ГОТОВ\u00a0'])
def test_ready_rows_on_shifted_second_sheet_are_never_imported(body_page,monkeypatch,status):
    mod,body,_,_,_=body_page
    config={**body.SHEET_CONFIGS[1],'status_col':11,'reason_col':13,'work_order_col':9}
    headers=['']*16
    headers[10],headers[11],headers[13],headers[15]='Заказ-наряд','Дата готовности ТС','Статус','Комментарий СЭТранс'
    row=['']*16;row[5]='164076';row[7]='Теплый Стан';row[11]='15.11.2026';row[13]=status
    class Worksheet:
        def get_all_values(self):return [headers,row]
        def batch_update(self,*args,**kwargs):raise AssertionError('Готовая новая строка не должна записываться')
    monkeypatch.setattr(body,'_get_links_by_row',lambda *a:{2:'https://example.test/ready-164076'})
    result=body._sync_one_sheet(object(),config,Worksheet())
    assert result['imported']==0
    assert body.BodyRepair.query.filter_by(bort='164076').count()==0


def test_shifted_headers_mark_existing_ready_and_do_not_overwrite_status_with_reason(body_page,monkeypatch):
    mod,body,_,ids,_=body_page
    record=mod.db.session.get(body.BodyRepair,ids[0]);record.source_link='https://example.test/ready-existing'
    record.reason='Ремонт панели';record.work_order='ТС123';mod.db.session.commit()
    config={**body.SHEET_CONFIGS[1],'status_col':11,'reason_col':13,'work_order_col':9}
    headers=['']*16
    headers[10],headers[13],headers[15]='Заказ-наряд','Статус','Комментарий СЭТранс'
    row=['']*16;row[5]='164001';row[7]='Теплый Стан';row[13]='Готов'
    class Worksheet:
        def __init__(self):self.updates=[]
        def get_all_values(self):return [headers,row]
        def batch_update(self,updates,**kwargs):self.updates.extend(updates)
    worksheet=Worksheet();monkeypatch.setattr(body,'_get_links_by_row',lambda *a:{2:record.source_link})
    body._sync_one_sheet(object(),config,worksheet)
    assert record.is_completed
    assert {'range':'P2','values':[['Ремонт панели']]} in worksheet.updates
    assert {'range':'K2','values':[['ТС123']]} in worksheet.updates
    assert all(update['values']!=[['Ремонт панели']] for update in worksheet.updates if update['range']=='N2')


def test_missing_status_header_stops_sync_before_import(body_page,monkeypatch):
    _,body,_,_,_=body_page
    class Worksheet:
        def get_all_values(self):return [['Бортовой номер','Неизвестная структура']]
    monkeypatch.setattr(body,'_get_links_by_row',lambda *a:{})
    with pytest.raises(ValueError,match='Статус'):body._sync_one_sheet(object(),body.SHEET_CONFIGS[0],Worksheet())


@pytest.mark.parametrize('amount', ['', '-1', '1.999', 'NaN', '1000000000000'])
def test_invalid_amount_keeps_repair_open(body_page, amount):
    mod, body, client, ids, token = body_page
    client.post(f'/body-repair/{ids[0]}/complete', data={'amount': amount, 'csrf_token': token})
    mod.db.session.expire_all()
    assert not mod.db.session.get(body.BodyRepair, ids[0]).is_completed


def test_sbis_and_ready_export(body_page):
    from io import BytesIO
    from openpyxl import load_workbook

    mod, body, client, ids, token = body_page
    record = mod.db.session.get(body.BodyRepair, ids[0])
    record.work_order, record.vin = 'ZN-1', 'TESTVIN'
    mod.db.session.commit()
    data = {'csrf_token': token, 'sbis': '1'}
    url = f'/body-repair/{record.id}'
    assert client.post(url + '/sbis', data=data).status_code == 400
    client.post(url + '/complete', data={'amount': '1245.67', 'csrf_token': token})
    assert 'tab=ready' in client.post(url + '/sbis', data=data).location
    mod.db.session.expire_all()
    assert record.sbis and not record.is_approved
    book = load_workbook(BytesIO(client.get('/body-repair/export.xlsx').data))
    rows = list(book['Готовые'].values)
    assert rows[0][:5] == ('СБИС', 'Заказ-наряд', 'Гаражный номер', 'ВИН номер', 'Сумма')
    assert rows[1][:6] == ('✓', 'ZN-1', '164001', 'TESTVIN', 1245.67, 'Ремонт')
    assert book['В работе']['A1'].value == 'Бортовой'
    assert rows[2][0] is None
    assert book['Готовые']['E2'].number_format == '#,##0.00'
    client.post(url + '/sbis', data={'csrf_token': token})
    mod.db.session.expire_all()
    assert not record.sbis


@pytest.mark.parametrize('index,col', [(0, 8), (1, 9)])
def test_request_date_is_read_only_on_both_sheets(body_page, monkeypatch, index, col):
    mod, body, _, ids, _ = body_page
    record = mod.db.session.get(body.BodyRepair, ids[0])
    record.source_link = 'https://example.test/repair/date'
    mod.db.session.commit()
    headers, row = [''] * 16, [''] * 16
    headers[col], headers[13] = 'Дата подачи заявки\nв СЭТранс', 'Статус'
    row[5], row[7], row[col], row[13] = '164001', 'Теплый Стан', '01.02.2026', 'В работе'

    class Worksheet:
        def get_all_values(self):
            return [headers, row]

        def batch_update(self, updates, **kwargs):
            assert all(update['range'] != body.rowcol_to_a1(2, col + 1) for update in updates)

    monkeypatch.setattr(body, '_get_links_by_row', lambda *args: {2: record.source_link})
    body._sync_one_sheet(object(), body.SHEET_CONFIGS[index], Worksheet())
    assert record.request_date == date(2026, 2, 1)
    row[col], row[13] = '2026-03-10', 'Готов'
    body._sync_one_sheet(object(), body.SHEET_CONFIGS[index], Worksheet())
    assert record.request_date == date(2026, 3, 10)


@pytest.mark.parametrize('index,col,cell', [(0, 12, 'M2'), (1, 11, 'L2'), (1, 8, 'I2')])
def test_ready_date_sent_with_status(body_page, monkeypatch, index, col, cell):
    from datetime import datetime

    mod, body, _, ids, _ = body_page
    record = mod.db.session.get(body.BodyRepair, ids[0])
    record.source_link = 'https://example.test/repair/complete'
    record.is_completed = True
    record.completed_at = datetime(2026, 12, 17, 14, 35)
    mod.db.session.commit()
    headers, row = [''] * 16, [''] * 16
    headers[13] = 'Статус'
    headers[col] = 'Дата готовности ТС\n(заполняется со статусом "Готов")'
    row[5], row[7], row[13] = '164001', 'Теплый Стан', 'В работе'
    updates = []

    class Worksheet:
        def get_all_values(self):
            return [headers, row]

        def batch_update(self, batch, **kwargs):
            updates.extend(batch)

    monkeypatch.setattr(body, '_get_links_by_row', lambda *args: {2: record.source_link})

    def sync():
        updates.clear()
        body._sync_one_sheet(object(), body.SHEET_CONFIGS[index], Worksheet())
        return [item['values'] for item in updates if item['range'] == cell]

    assert sync() == [[['17.12.2026']]]
    assert {'range': 'N2', 'values': [['Готов']]} in updates
    row[13] = 'Готов'
    assert sync() == [[['17.12.2026']]]
    row[col] = '17.12.2026'
    assert sync() == []
    row[col] = '15.12.2026'
    assert sync() == []
    row[13] = 'В работе'
    assert sync() == [[['17.12.2026']]]
    record.is_completed = False
    record.completed_at = None
    mod.db.session.commit()
    row[col] = ''
    assert sync() == []


def test_edit_ready_amount(body_page):
    mod, body, client, ids, token = body_page
    url = f'/body-repair/{ids[3]}/amount'
    data = {'amount': '123,45', 'csrf_token': token}
    response = client.post(url, data=data)
    assert 'tab=ready' in response.location
    html = client.get(response.location).get_data(as_text=True)
    assert f'action="{url}"' in html and 'value="123,45"' in html
    client.post(url, data={**data, 'amount': '-1'})
    mod.db.session.expire_all()
    record = mod.db.session.get(body.BodyRepair, ids[3])
    assert str(record.amount) == '123.45'
    assert record.is_completed and record.completed_at is None
    assert client.post(f'/body-repair/{ids[0]}/amount', data=data).status_code == 400
    assert client.post(f'/body-repair/{ids[4]}/amount', data=data).status_code == 404


@pytest.mark.parametrize('park', ['1 парк', '14 парк', 'Красная Пахра'])
def test_station_repair_type(body_page, park):
    mod, body, client, _, token = body_page
    with client.session_transaction() as sess:
        sess['available_parks'] = [park]
        sess['selected_park'] = park
    selectable = park == 'Красная Пахра'
    for tab in ('in_work', 'ready'):
        html = client.get(f'/body-repair?tab={tab}').get_data(as_text=True)
        assert ('<th>Вид ремонта</th>' in html) == selectable
        assert ('name="repair_type"' in html) == selectable
    data = dict(bort='777111', reason='Ремонт', started_at='2026-01-01', csrf_token=token)
    if selectable:
        data['repair_type'] = 'warranty'
    client.post('/body-repair/add', data=data)
    record = body.BodyRepair.query.filter_by(park=park, bort='777111').one()
    assert record.repair_type == ('warranty' if selectable else 'commercial')


@pytest.mark.parametrize('contract,rate', [('0058',2951.25), ('0142',3710.18)])
def test_sbis_export(body_page, contract, rate):
    from io import BytesIO
    import json
    from zipfile import ZipFile
    import xlrd

    mod, body, client, ids, token = body_page
    repair = mod.db.session.get(body.BodyRepair, ids[3])
    repair.work_order = 'ТС123'
    repair.note = 'МГТ' + contract
    mod.db.session.add(mod.Car(bort=repair.bort, location=repair.park, vin='TESTVIN'))
    mod.db.session.commit()
    url = f'/body-repair/{repair.id}/sbis/documents'
    assert client.get(f'/body-repair/{ids[0]}/sbis/documents').status_code == 404
    assert url in client.get('/body-repair?tab=ready').get_data(as_text=True)
    assert 'sb-form' in client.get(url).get_data(as_text=True)
    data = client.get(url+'?catalog=1').get_json()
    assert data['rate'][0] == rate
    work = next(i for i,r in enumerate(data['work']) if r[0]=='Снять и установить молоток')
    part = next(i for i,r in enumerate(data['part']) if r[1]=='45104393200390') if contract=='0058' else 0
    form = dict(start='2026-12-23',end='2026-12-24',agreed='2026-12-23',reason='Замена',
                csrf_token=token,entries=json.dumps([['work',work,1,0.18,'П39-001'],['part',part,1,None,'001234']]))
    response = client.post(url,data=form)
    assert response.status_code == 200
    with ZipFile(BytesIO(response.data)) as archive:
        assert len(archive.namelist()) == 3
        for name in archive.namelist():
            assert name.endswith('.xls')
            sheet = xlrd.open_workbook(file_contents=archive.read(name)).sheet_by_index(0)
            values = str([sheet.row_values(i) for i in range(sheet.nrows)])
            assert 'TESTVIN' in values
            assert ('ТС123' if name.startswith('Ремонтный заказ') else contract) in values
            if name.startswith('Ремонтный заказ'):
                assert sheet.cell_value(21, 2) == 'П39-001'
                assert sheet.cell_value(30, 2) == '001234'
            else:
                assert 'Цвет:' not in values and 'Синий' not in values
            if name.startswith('Ремонтный заказ') and contract=='0058':
                assert '6018.56' in values
    entries = json.loads(form['entries'])
    for row in entries:
        code = row[4]
        for invalid in ('', '   '):
            row[4] = invalid
            assert client.post(url, data=dict(form, entries=json.dumps(entries))).status_code == 400
        row[4] = code
    entries[0][3] = '0.5'
    response = client.post(url, data=dict(form, entries=json.dumps(entries)))
    with ZipFile(BytesIO(response.data)) as archive:
        sheet = xlrd.open_workbook(file_contents=archive.read('Ремонтный заказ_ТС123.xls')).sheet_by_index(0)
        assert sheet.cell_value(21, 11) == 0.5
        assert sheet.cell_value(21, 12) == (1475.63 if contract == '0058' else 1855.09)
    override = dict(form, entries=json.dumps(entries), hourly_rate='3 200,50')
    response = client.post(url, data=override)
    with ZipFile(BytesIO(response.data)) as archive:
        sheet = xlrd.open_workbook(file_contents=archive.read('Ремонтный заказ_ТС123.xls')).sheet_by_index(0)
        assert sheet.cell_value(21, 10) == 3200.50
        assert sheet.cell_value(21, 12) == 1600.25
    for invalid in ('', '0', '-2', '12.345'):
        assert client.post(url, data=dict(form, hourly_rate=invalid)).status_code == 400
    form['start']='2025-01-01'
    assert client.post(url,data=form).status_code == 400


def test_sbis_xls_layout_and_extra_lines():
    from types import SimpleNamespace
    import xlrd
    from sbis import DATA, TEMPLATES, catalog, lines, document

    car = SimpleNamespace(models='Тест', vin='VIN123', bort='012345', year=2020,
                          gos_number='А123', mileage=1000)
    groups = lines(catalog('0058'), 2027, [['work', 0, 2, 0.25, 'A1']]*40 + [['part', 0, 1, None, 'B1']]*3)
    for title, filename in TEMPLATES.items():
        result = document(title, car, 'Т-12', '0058', date(2027,1,2), date(2027,1,5),
                          date(2027,1,3), 'Проверка', groups)
        original = xlrd.open_workbook(str(DATA / filename), formatting_info=True).sheet_by_index(0)
        sheet = xlrd.open_workbook(file_contents=result, formatting_info=True).sheet_by_index(0)
        assert [c.width for c in sheet.colinfo_map.values()] == [c.width for c in original.colinfo_map.values()]
        if filename == 'order.xls':
            for text in ('02.01.2027', '05.01.2027', '03.01.2027', 'Проверка', 'Выполнен'):
                assert text.encode('utf-16le') in result
            assert '23.12.2026'.encode('utf-16le') not in result
            assert sheet.cell_value(61, 9) == 80
            assert sheet.cell_value(72, 9) == 3
            assert sheet.cell_xf_index(60, 3) == original.cell_xf_index(21, 3)
            assert (60,61,3,9) in sheet.merged_cells
            assert sheet.cell_value(75, 12) == float(sum(r[-1] for rows in groups.values() for r in rows))
        else:
            assert sheet.merged_cells == original.merged_cells
            assert sheet.cell_value(14, 5) == '012345'


def test_saby_draft(body_page, monkeypatch, tmp_path):
    import json
    from base64 import b64decode
    from unittest.mock import Mock
    import xlrd
    import saby_api

    mod, body, client, ids, token = body_page
    repair = mod.db.session.get(body.BodyRepair, ids[3])
    repair.work_order = 'ТС00580540'
    repair.note = 'МГТ0058'
    mod.db.session.add(mod.Car(bort=repair.bort, location=repair.park, vin='TESTVIN'))
    mod.db.session.commit()
    monkeypatch.setattr(mod.application, 'instance_path', str(tmp_path))
    monkeypatch.delenv('SABY_ACCESS_TOKEN', raising=False)
    post = Mock()
    monkeypatch.setattr(saby_api.requests, 'post', post)
    url = f'/body-repair/{repair.id}/sbis/documents'
    form = dict(action='saby', order=repair.work_order, csrf_token=token,
                start='2026-12-23', agreed='2026-12-23', end='2026-12-24',
                reason='Ремонт', hourly_rate='2134,02',
                entries=json.dumps([['work', 0, 2, 0.5, 'A']]))
    assert client.post(url, data=form).status_code == 503
    post.assert_not_called()
    monkeypatch.setenv('SABY_ACCESS_TOKEN', 'test-only')
    post.return_value.status_code = 200
    post.return_value.json.return_value = {'result': {'Идентификатор': 'test-id'}}
    assert client.post(url, data=form).status_code == 201
    assert client.post(url, data=form).status_code == 409
    post.assert_called_once()
    payload = post.call_args.kwargs['json']
    assert payload['method'] == 'СБИС.ЗаписатьДокумент'
    doc = payload['params']['Документ']
    assert doc['Регламент']['Название'] == 'Реализация Мосгортранс (Теплый Стан)'
    assert doc['Примечание'] == 'Ремонтный заказ-наряд ТС00580540 (2134,02 руб.) + акт приема-передачи ТС'
    assert doc['Контрагент']['СвЮЛ']['ИНН'] == '7705002602'
    assert len(doc['Вложение']) == 3
    for attachment in doc['Вложение']:
        file = attachment['Файл']
        assert file['Имя'].endswith('.xls')
        sheet = xlrd.open_workbook(file_contents=b64decode(file['ДвоичныеДанные'])).sheet_by_index(0)
        if file['Имя'].startswith('Ремонтный заказ'):
            assert sheet.cell_value(34, 12) == 2134.02


def test_saby_personal_session(body_page, monkeypatch, tmp_path):
    import json
    from unittest.mock import Mock
    import saby_api

    mod, body, client, ids, token = body_page
    monkeypatch.setattr(mod.application, 'instance_path', str(tmp_path))
    monkeypatch.delenv('SABY_ACCESS_TOKEN', raising=False)
    post = Mock()
    monkeypatch.setattr(saby_api.requests, 'post', post)
    post.return_value.status_code = 200
    post.return_value.json.return_value = {'result': 'private-session'}
    url = '/settings/saby'
    assert client.get(url).status_code == 200
    form = dict(csrf_token=token, saby_login='employee', saby_password='test-password', account='123')
    assert client.post(url, data=form).status_code == 302
    assert post.call_args.kwargs['json']['params']['Параметр']['НомерАккаунта'] == '123'
    assert post.call_args.kwargs['json']['method'] == 'СБИС.Аутентифицировать'
    page = client.get(url).get_data(as_text=True)
    assert 'Личный сеанс сохранён' in page
    for secret in ('test-password', 'private-session'):
        assert secret not in page
        assert secret.encode() not in (tmp_path / 'saby_sessions.sqlite3').read_bytes()
    repair = mod.db.session.get(body.BodyRepair, ids[3])
    repair.work_order = 'ТС123'
    repair.note = 'МГТ0058'
    mod.db.session.add(mod.Car(bort=repair.bort, location=repair.park, vin='TESTVIN'))
    mod.db.session.commit()
    draft = dict(action='saby', order=repair.work_order, csrf_token=token,
                 start='2026-12-23', agreed='2026-12-23', end='2026-12-24',
                 reason='Ремонт', entries=json.dumps([['work', 0, 1, 1, 'A']]))
    post.return_value.status_code = 401
    assert client.post(f'/body-repair/{repair.id}/sbis/documents', data=draft).status_code == 401
    assert post.call_args.kwargs['headers'] == {'X-SBISSessionID': 'private-session'}
    assert 'Личный сеанс сохранён' not in client.get(url).get_data(as_text=True)
    post.return_value.status_code = 200
    post.return_value.json.return_value = {'error': {'message': 'invalid'}}
    assert client.post(url, data=form).status_code == 302
    assert 'Личный сеанс сохранён' not in client.get(url).get_data(as_text=True)


def test_manual_work_in_repair_order():
    from types import SimpleNamespace
    import xlrd
    from sbis import catalog, lines, document

    data = catalog('0058')
    manual = ['manual', 'Ремонт кронштейна', 2, '0,75', '001-К']
    groups = lines(data, 2026, [['work', 0, 1, 1, 'A'], manual], '3000')
    car = SimpleNamespace(models='Тест', vin='VIN', bort='123', year=2020, gos_number='', mileage=0)
    day = date(2026, 12, 29)
    content = document('Ремонтный заказ', car, 'ТС123', '0058', day, day, day, 'Ремонт', groups)
    sheet = xlrd.open_workbook(file_contents=content).sheet_by_index(0)
    assert sheet.row_values(22)[2:4] == ['001-К', 'Ремонт кронштейна']
    assert sheet.row_values(22)[9:13] == [2, 3000, 0.75, 4500]
    assert sheet.cell_value(35, 12) == 7500
    for index, invalid in [(1, '  '), (3, 0), (4, '')]:
        row = manual.copy()
        row[index] = invalid
        with pytest.raises(ValueError):
            lines(data, 2026, [row])


def test_manual_catalog_roundtrip(body_page, monkeypatch, tmp_path):
    import json
    mod, body, client, ids, token = body_page
    monkeypatch.setattr(mod.application, 'instance_path', str(tmp_path))
    repair = mod.db.session.get(body.BodyRepair, ids[3])
    repair.work_order = 'ТС123'
    repair.note = ''
    mod.db.session.add(mod.Car(bort=repair.bort, location=repair.park, vin='TESTVIN'))
    mod.db.session.commit()
    url = f'/body-repair/{repair.id}/sbis/documents?contract=0058'
    item = ['manual', 'Ремонт кронштейна', 1, '0,75', '001-К']
    form = dict(csrf_token=token, entries=json.dumps([item]), action='save_work')
    saved = client.post(url, data=form).get_json()['manual']
    assert saved == [['Ремонт кронштейна', '001-К', 'Своя работа', 0.75]]
    assert client.get(url+'&catalog=1').get_json()['manual'] == saved
    assert client.get(url.replace('0058','0142')+'&catalog=1').get_json()['manual'] == []
    item[1] = 'ремонт  КРОНШТЕЙНА'
    item[3] = '1.25'
    form.update(action='download', entries=json.dumps([item, ['manual','Правка панели',1,2,'002']]),
                start='2026-12-23', end='2026-12-24', agreed='2026-12-23', reason='Ремонт')
    assert client.post(url, data=form).status_code == 200
    assert client.post(url, data=form).status_code == 200
    assert client.get(url+'&catalog=1').get_json()['manual'] == [
        ['Правка панели','002','Своя работа',2], ['Ремонт кронштейна','001-К','Своя работа',1.25]]
    edited = ['manual', 'Ремонт крепления', 1, '1.50', '003-А']
    form.update(action='save_work', original=json.dumps(saved[0][:2]), entries=json.dumps([edited]))
    response = client.post(url, data=form)
    assert response.get_json()['manual'] == [
        ['Правка панели','002','Своя работа',2], ['Ремонт крепления','003-А','Своя работа',1.5]]
    assert client.post(url, data=form).status_code == 409
    form.update(original=json.dumps(['Правка панели','002']))
    assert client.post(url, data=form).status_code == 409
    assert client.get(url+'&catalog=1').get_json()['manual'] == response.get_json()['manual']


def test_catalog_work_replaces_legacy_copy(app_ctx, tmp_path, monkeypatch):
    import sqlite3
    from sbis import catalog, catalog_view, manual_catalog

    monkeypatch.setattr(app_ctx.application, 'instance_path', str(tmp_path))
    name = 'Снять и установить откидной лоток перегородки'
    data = catalog('0058')
    idx = next(i for i, row in enumerate(data['work']) if row[0] == name)
    with sqlite3.connect(tmp_path / 'sbis_work.sqlite3') as db:
        db.execute('CREATE TABLE manual_work(contract,name_key,code_key,name,code,hours,PRIMARY KEY(contract,name_key,code_key))')
        db.execute('INSERT INTO manual_work VALUES (?,?,?,?,?,?)',
                   ('0058', name.casefold(), 'п78-007', name, 'П78-007', '0.03'))
    view = catalog_view(data)
    assert not view['manual']
    assert view['work'][idx][1] == 'П78-007'
    for code in ('П78-008', 'П78-009'):
        manual_catalog('0058', [['manual', 'Новое название', 1, '0.5', code]], source=idx)
    view = catalog_view(data)
    assert not view['manual'] and len(view['overrides']) == 1
    assert view['work'][idx] == ['Новое название', 'П78-009', data['work'][idx][2], 0.5]
    assert catalog_view(catalog('0142'))['work'][idx][0] == name


@pytest.mark.parametrize('signature,action,expected', [
    ('Нет', 'На выполнение', 201),
    ('Да', 'На выполнение', 502),
    ('Нет', 'Подписать и отправить', 502),
])
def test_saby_execute(body_page, monkeypatch, tmp_path, signature, action, expected):
    import json
    from unittest.mock import Mock
    import saby_api

    mod, body, client, ids, token = body_page
    repair = mod.db.session.get(body.BodyRepair, ids[3])
    repair.work_order = 'ТС00579235'
    repair.note = 'МГТ0058'
    mod.db.session.add(mod.Car(bort=repair.bort, location=repair.park, vin='TESTVIN'))
    mod.db.session.commit()
    monkeypatch.setattr(mod.application, 'instance_path', str(tmp_path))
    monkeypatch.setenv('SABY_ACCESS_TOKEN', 'test-only')
    doc = {'Идентификатор': 'doc-id', 'Номер': '123'}
    stage = {'Идентификатор': 'stage-id', 'Действие': [
        {'Название': action, 'ТребуетПодписания': signature}]}

    def respond(url, json, **kwargs):
        result = dict(doc)
        if json['method'] == 'СБИС.ЗаписатьДокумент':
            doc.update(json['params']['Документ'])
        elif json['method'] == 'СБИС.ПрочитатьДокумент':
            result['Этап'] = [stage]
        response = Mock(status_code=200)
        response.json.return_value = {'result': result}
        return response

    post = Mock(side_effect=respond)
    monkeypatch.setattr(saby_api.requests, 'post', post)
    url = f'/body-repair/{repair.id}/sbis/documents'
    html = client.get(url).get_data(as_text=True)
    assert 'Отправить в СБИС' in html and 'comment-preview' not in html
    form = dict(action='saby_execute', order=repair.work_order, csrf_token=token,
                start='2026-12-23', agreed='2026-12-23', end='2026-12-24',
                reason='Ремонт', entries=json.dumps([['work', 0, 1, 1, 'A']]))
    response = client.post(url, data=form)
    assert response.status_code == expected
    mod.db.session.expire_all()
    assert mod.db.session.get(body.BodyRepair, ids[3]).sbis is (expected == 201)
    if expected == 201:
        target = response.get_json()['redirect_url']
        assert target == '/body-repair?tab=ready'
        ready = client.get(target).get_data(as_text=True)
        assert re.search(r'name="sbis" value="1"\s+checked\s+aria-label="СБИС по борту 164003"', ready)
    else:
        assert 'redirect_url' not in response.get_json()
    assert client.post(url, data=form).status_code == 409
    calls = [call.kwargs['json'] for call in post.call_args_list]
    assert [c['method'] for c in calls[:2]] == ['СБИС.ЗаписатьДокумент','СБИС.ПрочитатьДокумент']
    if expected == 201:
        assert len(calls) == 3 and calls[2]['method'] == 'СБИС.ВыполнитьДействие'
        assert calls[2]['params']['Документ'] == {'Идентификатор':'doc-id',
            'Этап':{'Идентификатор':'stage-id', 'Действие':[{'Название':'На выполнение'}]}}
    else:
        assert len(calls) == 2


def test_part_edit_roundtrip(body_page, monkeypatch, tmp_path):
    import json
    import xlrd
    from io import BytesIO
    from zipfile import ZipFile
    mod, body, client, ids, token = body_page
    monkeypatch.setattr(mod.application, 'instance_path', str(tmp_path))
    repair = mod.db.session.get(body.BodyRepair, ids[3])
    repair.work_order = 'ТС123'
    repair.note = ''
    mod.db.session.add(mod.Car(bort=repair.bort, location=repair.park, vin='TESTVIN'))
    mod.db.session.commit()
    url = f'/body-repair/{repair.id}/sbis/documents?contract=0058'
    original = client.get(url+'&catalog=1').get_json()['part']
    other = client.get(url.replace('0058','0142')+'&catalog=1').get_json()['part'][0]
    form = dict(csrf_token=token, action='save_part', start='2026-12-23')
    for price in ('12,50','15.25'):
        details = dict(name='Тестовая деталь', unit='кг', price=price)
        form['entries'] = json.dumps([['part',0,2,details,'001-А']])
        assert client.post(url, data=form).status_code == 200
    updated = client.get(url+'&catalog=1').get_json()['part']
    assert len(updated) == len(original)
    assert updated[0] == ['Тестовая деталь','001-А','кг',15.25,*original[0][4:]]
    assert updated[1:] == original[1:]
    assert client.get(url.replace('0058','0142')+'&catalog=1').get_json()['part'][0] == other
    form.update(action='download', reason='Замена', end='2026-12-24', agreed='2026-12-23')
    with ZipFile(BytesIO(client.post(url, data=form).data)) as archive:
        sheet = xlrd.open_workbook(file_contents=archive.read('Ремонтный заказ_ТС123.xls')).sheet_by_index(0)
        assert sheet.row_values(30)[2:4] == ['001-А','Тестовая деталь']
        assert sheet.row_values(30)[9:13] == [2,'кг','15,25',30.50]


def test_resume_existing_saby_document(body_page, monkeypatch, tmp_path):
    import sqlite3
    from unittest.mock import Mock
    import saby_api

    mod, body, client, ids, token = body_page
    repair = mod.db.session.get(body.BodyRepair, ids[3])
    repair.work_order = 'ТС00579235'
    repair.note = 'МГТ0058'
    mod.db.session.add(mod.Car(bort=repair.bort, location=repair.park, vin='TESTVIN'))
    mod.db.session.commit()
    monkeypatch.setattr(mod.application, 'instance_path', str(tmp_path))
    monkeypatch.setenv('SABY_ACCESS_TOKEN', 'test-only')
    with sqlite3.connect(tmp_path/'saby_drafts.sqlite3') as db:
        db.execute('CREATE TABLE drafts(station,work_order,document_id)')
        db.execute('INSERT INTO drafts VALUES(?,?,?)', ('Теплый Стан',repair.work_order,'doc-id'))
    doc = {'Идентификатор':'doc-id','Номер':'1236981',
           'Состояние':{'Название':'Документ редактируется'},
           'Примечание':'Ремонтный заказ-наряд ТС00579235 (2457,32 руб.) + акт приема-передачи ТС',
           'Регламент':{'Название':'Реализация Мосгортранс (Теплый Стан)'},
           'Контрагент':{'СвЮЛ':{'ИНН':'7705002602'}},
           'Вложение':[{'Файл':{'Имя':name}} for name in
                       ['Акт приема_164003.xls','Акт сдачи_164003.xls','Ремонтный заказ_ТС00579235.xls']],
           'Этап':[{'Идентификатор':'stage-id','Название':'Отправка',
                    'Действие':[{'Название':'Согласован','ТребуетПодписания':'Нет'}]}]}
    post = Mock()
    post.return_value.json.return_value = {'result':doc}
    monkeypatch.setattr(saby_api.requests,'post',post)
    url = f'/body-repair/{repair.id}/sbis/documents'
    assert 'doc-id' in client.get(url).get_data(as_text=True)
    import json
    state = {'reason':'Незаконченный ремонт','rows':[{'kind':'work','name':'Замена','code':''}]}
    save = dict(action='save_draft',order=repair.work_order,csrf_token=token,state=json.dumps(state))
    assert client.post(url,data=save).get_json() == {'saved':True}
    assert client.get(url+'?catalog=1').get_json()['draft'] == state
    assert client.post(url,data=dict(save,order='other')).status_code == 409
    form = dict(action='saby_resume',order=repair.work_order,document_id='doc-id',csrf_token=token)
    preview = client.post(url,data=form).get_json()
    assert preview['transition']=='Согласован'
    assert post.call_count==1 and not repair.sbis
    form.update({k:preview[k] for k in ('stage','transition','comment')})
    assert client.post(url,data=dict(form,stage='outdated')).status_code==502
    assert client.get(url+'?catalog=1').get_json()['draft'] == state
    assert client.post(url,data=form).status_code==201
    mod.db.session.expire_all()
    assert repair.sbis
    assert client.get(url+'?catalog=1').get_json()['draft'] is None
    assert client.post(url,data=save).status_code == 409
    with sqlite3.connect(tmp_path/'sbis_forms.sqlite3') as db:
        assert db.execute('SELECT count(*) FROM forms').fetchone()[0] == 0
    assert client.post(url,data=form).status_code==409
    assert [c.kwargs['json']['method'] for c in post.call_args_list]==[
        'СБИС.ПрочитатьДокумент']*3+['СБИС.ВыполнитьДействие']


def test_work_sorted_by_request_date_before_start_date(body_page):
    mod, body, client, ids, _ = body_page
    for i, day in enumerate([2, 1, None]):
        row = mod.db.session.get(body.BodyRepair, ids[i])
        row.request_date = date(2026, 1, day) if day else None
        row.started_at = date(2026, 2, i + 1)
    mod.db.session.commit()
    html = client.get('/body-repair?tab=in_work').text
    assert html.index('>Ремонт</td>') < html.index('>Вторая запись того же борта</td>') < html.index('>Другой борт</td>')
