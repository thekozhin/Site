from datetime import datetime, timedelta
from io import BytesIO
from unittest.mock import Mock

from openpyxl import Workbook

from incontrol import IncontrolClient, MOSCOW_TZ
from summary_reconciliation import non_tire_defects, read_summary, without_washing
from task_import_matching import covers_repair_defects


CUTOFF = datetime(2025, 11, 29, 6, 29, 15)


def workbook():
    book = Workbook()
    sheet = book.active
    sheet['B4'] = '29.11.2025 6:29:15'
    sheet['A10'], sheet['D10'] = 162600, 'Кузов: Сиденье водителя - замена'
    sheet['A11'], sheet['D11'] = 162604, 'Автошины: Спустило колесо'
    sheet['A12'], sheet['D12'] = 162613, 'Рулевое управление: Стук рулевого механизма'
    sheet['B10'], sheet['B11'], sheet['B12'] = 'НЕФАЗ 5299', 'автобус Нефаз 5299', 'НЕФАЗ 5299'
    sheet['A13'], sheet['B13'], sheet['D13'] = 162611, 'ЛиАЗ 621365', 'Автошины: Спустило колесо'
    sheet['A14'], sheet['B14'], sheet['D14'] = 162849, 'НЕФАЗ 5299', 'Мойка: Углубленная мойка'
    sheet['A15'], sheet['B15'], sheet['D15'] = 162842, 'НЕФАЗ 5299', 'Кузов: Сиденье водителя - Регулировка'
    output = BytesIO()
    book.save(output)
    output.seek(0)
    return output


def test_parse_summary_and_require_all_non_tire_defects():
    cutoff, rows = read_summary(workbook())
    assert cutoff == CUTOFF
    assert rows[0] == ('162600', 'Кузов: Сиденье водителя - замена')
    assert {board for board, _ in rows} == {'162600', '162604', '162613', '162849', '162842'}
    assert non_tire_defects(rows[1][1]) == ''
    assert without_washing(rows[-2][1]) == ''
    assert without_washing('Кузов: Сиденье; Мойка: Углубленная мойка') == 'Кузов: Сиденье'
    assert non_tire_defects('Автошины: Износ; Кузов: Сиденье водителя') == 'Кузов: Сиденье водителя'
    assert covers_repair_defects('Сиденье водителя, замена', rows[0][1])
    assert not covers_repair_defects('Сиденье водителя, замена', rows[0][1] + '; Течь топлива')


def test_incontrol_phase_uses_latest_transition_before_cutoff():
    client = IncontrolClient('user', 'password')
    def event(offset, phase):
        when = CUTOFF + timedelta(seconds=offset)
        return {'timestamp': MOSCOW_TZ.localize(when).timestamp(),
                'changes': {'phase': {'new': {'value': phase}}}}
    client._get = Mock(return_value={'next': None, 'results': [
        event(5, 'Выполнено.'), event(-20, 'Принято.'), event(-200, 'Выполнено.'),
    ]})
    try:
        assert client.phase_at(101, 1069, CUTOFF) == ('принято', CUTOFF - timedelta(seconds=20))
        assert client._get.call_args.kwargs['api_base'].endswith('/v2')
    finally:
        client.session.close()


def test_summary_upload_scopes_rows_to_selected_park(app_ctx, monkeypatch):
    mod = app_ctx
    monkeypatch.setitem(mod.application.config, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(mod.yandex_requests, 'enabled', lambda: True)
    user = mod.User(username='summary-review', password='unused', full_name='Тест', allowed_parks=['14 парк'])
    mod.db.session.add_all([
        user,
        mod.Car(bort='162600', location='14 парк'),
        mod.Car(bort='162604', location='14 парк'),
        mod.Car(bort='162613', location='1 парк'),
        mod.Car(bort='162611', location='14 парк'),
        mod.Car(bort='162849', location='14 парк'),
        mod.Car(bort='162842', location='14 парк'),
        mod.Task(board_number='162842', park='14 парк', status='in_repair',
                 description='Сиденье водителя, Регулировка', created_at=CUTOFF - timedelta(hours=1)),
    ])
    mod.db.session.commit()
    mail = Mock(return_value=({('162600', 'Кузов: Сиденье водителя - замена'):
                              'отписан в почте 28.11.2026 в 05-11'}, None, None, set()))
    monkeypatch.setattr('summary_reconciliation.reconcile_mail', mail)
    monkeypatch.setattr('summary_reconciliation.reconcile_incontrol', Mock(return_value=({}, None, set())))
    client = mod.application.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(user.id)
        session['available_parks'] = ['14 парк']
        session['selected_park'] = '14 парк'
    response = client.post('/summary-reconciliation', data={'summary': (workbook(), 'summary.xlsx')})
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert '162600 - отписан в почте 28.11.2026 в 05-11' in html
    assert '162604 - шины' in html
    assert '162613' not in html
    assert '162611' not in html
    assert '162849 - мойка' in html
    assert '162842' not in html
    assert 'НЕФАЗ - 4 · На корректировку - 3' in html
    assert mail.call_args.args[3] == [('162600', 'Кузов: Сиденье водителя - замена')]

    row = ('162600', 'Кузов: Сиденье водителя - замена')
    mail.return_value = ({}, None, None, {row})
    response = client.post('/summary-reconciliation', data={'summary': (workbook(), 'summary.xlsx')})
    assert '162600 - заявки нет' in response.get_data(as_text=True)
    monkeypatch.setattr('summary_reconciliation.reconcile_incontrol', Mock(return_value=({}, None, {row})))
    response = client.post('/summary-reconciliation', data={'summary': (workbook(), 'summary.xlsx')})
    assert '162600 - заявки нет' not in response.get_data(as_text=True)



def test_mail_index_resumes_and_summary_uses_only_confirmed_replies(app_ctx, monkeypatch):
    from collections import defaultdict
    from email.message import EmailMessage
    from types import SimpleNamespace

    import pytest

    from summary_reconciliation import reconcile_mail
    from yandex_mail import MOSCOW, ImapConnectionError

    integration = app_ctx.yandex_requests
    monkeypatch.setenv('YANDEX_MAIL_ENABLED', '1')
    monkeypatch.setenv('YANDEX_MAIL_ADDRESS', 'sender@example.org')
    index = integration.summary_index
    address = integration.address()
    cutoff = datetime.now(MOSCOW).replace(tzinfo=None, microsecond=0) - timedelta(minutes=5)
    received = cutoff - timedelta(hours=1)
    sent = cutoff - timedelta(minutes=15)

    def headers(message_id, *, parent=None):
        message = EmailMessage()
        message['Subject'] = '162600'
        message['Message-ID'] = message_id
        message['From'] = address if parent else 'office@example.org'
        if parent:
            message['In-Reply-To'] = parent
        return message

    mail = Mock(selected_uid_validity=71)
    raw = {3: (3, received.replace(tzinfo=MOSCOW), 100, headers('<request@example.org>')),
           4: (4, sent.replace(tzinfo=MOSCOW), 100, headers('<reply@example.org>', parent='<request@example.org>')),
           5: (5, cutoff.replace(tzinfo=MOSCOW), 100, headers('<other@example.org>'))}
    mail.reconciliation_uids.side_effect = [[3, 4, 5], [5]]
    mail.reconciliation_headers.side_effect = lambda uids: [raw[uid] for uid in uids]
    mail.download.side_effect = [b'original', ImapConnectionError('BYE'), b'other']
    monkeypatch.setattr('yandex_mail.read_repair_message', lambda raw, _:
                        SimpleNamespace(ticket_number='123456',
                                        description='Сиденье водителя, замена' if raw == b'original' else 'Течь масла'))

    scope = index.key(address, 'incoming', 'INBOX')
    parent_key = index.key(address, '<request@example.org>')
    app_ctx.db.session.add(index.Original(
        key=index.key(scope, '<request@example.org>'), scope=scope, parent_key=parent_key,
        board_number='162600', ticket_number='??123456', description='??????? ????????', received_at=received,
    ))
    app_ctx.db.session.commit()

    with pytest.raises(ImapConnectionError):
        index.sync_folder(mail, address, 'INBOX', cutoff)
    for model in (index.Cursor, index.Original, index.Reply):
        assert model.__table__.dialect_options['mysql']['charset'] == 'utf8mb4'
    assert index.Original.query.one().description == 'Сиденье водителя, замена'
    cursor = app_ctx.db.session.get(index.Cursor, scope)
    assert cursor.last_uid == 4
    assert cursor.covered_until is None
    assert index.Reply.query.count() == 1
    assert index.Original.query.count() == 1

    now = cutoff + timedelta(minutes=6)
    assert index.sync_folder(mail, address, 'INBOX', now)
    assert mail.reconciliation_uids.call_args.args[-1] == 4
    index._checkpoint(index.sent_scope(address), 72, cutoff - timedelta(days=3), 1, now)
    assert index.Original.query.count() == 2

    monkeypatch.setattr(integration, '_mailbox', Mock(side_effect=AssertionError('Сводка не читает IMAP')))
    row = ('162600', 'Кузов: Сиденье водителя - замена')
    answers, synced_until, warning, unrelated = reconcile_mail(integration, '14 парк', cutoff, [row], defaultdict(list))
    assert not unrelated
    assert synced_until == now
    assert warning is None
    assert answers == {row: f"отписан в почте {sent:%d.%m.%Y в %H-%M}"}
    gto = ('162600', 'ГТО: Не прошла ГТО')
    answers, _, _, unrelated = reconcile_mail(integration, '14 парк', cutoff, [gto], defaultdict(list))
    assert not answers
    assert unrelated == {gto}

    answers, _, _, _ = reconcile_mail(integration, '14 парк', sent - timedelta(seconds=1), [row], defaultdict(list))
    assert not answers


def test_incontrol_search_reads_beyond_four_pages(app_ctx):
    from collections import defaultdict
    from summary_reconciliation import reconcile_incontrol
    from yandex_mail import MOSCOW

    row = ('162600', 'Кузов: Сиденье водителя - замена')
    created = (CUTOFF - timedelta(days=5)).replace(tzinfo=MOSCOW).timestamp()
    task = {
        'id': 162601,
        'creation_date': created,
        'organization_performer': {'id': 1069},
        'serviced_object': {'additional_fields': [{'field_name': 'Бортовой номер', 'value': row[0]}]},
        'type_work': {'work_name': 'Заявка на ремонт'},
        'task_description': 'Сиденье водителя, замена',
    }
    client = Mock()
    client._get.side_effect = [
        {'next': True, 'results': [{**task, 'serviced_object': {}}]} for _ in range(4)
    ] + [{'next': False, 'results': [task]}]
    when = CUTOFF - timedelta(days=1)
    client.phase_at.return_value = ('выполнено', when)
    integration = Mock(enabled=True)
    integration._make_incontrol_client.return_value = client
    answers, warning, matches = reconcile_incontrol(integration, '14 парк', CUTOFF, [row], defaultdict(list))
    assert warning is None
    assert matches == {row}
    assert answers[row] == f'InControl №162601 выполнено {when:%d.%m.%Y в %H-%M}'
    client.phase_at.assert_called_once_with(162601, 1069, CUTOFF)



def test_covers_defects_when_summary_category_contains_a_comma():
    source = 'Гидрозамедлитель\nЕБС горит контрольная лампа, жел\nГабариты'
    expected = (
        'Тормозная система: ЕБС горит контрольная лампа - жел; '
        'АКПП, карданная передача: Гидрозамедлитель; Освещение и световая сигнализация: Габариты'
    )
    assert covers_repair_defects(source, expected)
    assert not covers_repair_defects(source, expected + '; Кузов: Замок технологического люка')


def test_incontrol_summary_matches_specific_lamp_using_completed_work(app_ctx):
    from summary_reconciliation import database_evidence

    mod = app_ctx
    mod.db.session.add(mod.Task(
        board_number='164066', park='14 парк', status='completed',
        created_at=CUTOFF - timedelta(hours=2), completed_at=CUTOFF - timedelta(hours=1),
        incontrol_task_id=101, description='Освещение и световая сигнализация. Габариты',
        completed_work='замена заднего правого выносного габарита, готов',
    ))
    mod.db.session.commit()
    _, _, candidates = database_evidence(
        mod.db, mod.Task, mod.yandex_requests.model, mod.incontrol_integration.rejections.model,
        '14 парк', {'164066'}, CUTOFF,
    )
    source, remote_id, _ = candidates['164066'][0]
    expected = 'Освещение и световая сигнализация: Габариты - замена выностного габарита по правому борту'
    assert remote_id == 101
    assert covers_repair_defects(source, expected)
    assert not covers_repair_defects(source, expected.replace('правому', 'левому'))
    assert not covers_repair_defects(source, 'ГТО: Не прошла ГТО')
