from datetime import datetime, timedelta
from io import BytesIO
from unittest.mock import Mock

from openpyxl import Workbook

from incontrol import IncontrolClient, MOSCOW_TZ
from summary_reconciliation import non_tire_defects, read_summary
from task_import_matching import covers_repair_defects


CUTOFF = datetime(2025, 11, 29, 6, 29, 15)


def workbook():
    book = Workbook()
    sheet = book.active
    sheet['B4'] = '29.11.2025 6:29:15'
    sheet['A10'], sheet['D10'] = 162600, 'Кузов: Сиденье водителя - замена'
    sheet['A11'], sheet['D11'] = 162604, 'Автошины: Спустило колесо'
    sheet['A12'], sheet['D12'] = 162613, 'Рулевое управление: Стук рулевого механизма'
    output = BytesIO()
    book.save(output)
    output.seek(0)
    return output


def test_parse_summary_and_require_all_non_tire_defects():
    cutoff, rows = read_summary(workbook())
    assert cutoff == CUTOFF
    assert rows[0] == ('162600', 'Кузов: Сиденье водителя - замена')
    assert non_tire_defects(rows[1][1]) == ''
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
    ])
    mod.db.session.commit()
    mail = Mock(return_value=({('162600', 'Кузов: Сиденье водителя - замена'):
                              'отписан в почте 28.11.2026 в 05-11'}, None))
    monkeypatch.setattr('summary_reconciliation.reconcile_mail', mail)
    monkeypatch.setattr('summary_reconciliation.reconcile_incontrol', Mock(return_value=({}, None)))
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
    assert mail.call_args.args[3] == [('162600', 'Кузов: Сиденье водителя - замена')]


def test_mail_reconciliation_counts_own_reply_in_inbox(monkeypatch):
    from collections import defaultdict
    from types import SimpleNamespace
    from summary_reconciliation import reconcile_mail
    from yandex_mail import MOSCOW, OriginalMail

    original_time = (CUTOFF - timedelta(hours=15)).replace(tzinfo=MOSCOW)
    reply_time = original_time + timedelta(hours=2)
    original = OriginalMail(b'3', '<request@example.org>', original_time, '162600')
    reply = OriginalMail(b'4', '<reply@example.org>', reply_time, '162600')
    mailbox = Mock()
    mailbox.reconciliation_incoming.return_value = [(original, set()), (reply, {original.message_id})]
    integration = Mock()
    integration.folders.return_value = {'14 парк': 'INBOX'}
    integration._auth_settings.return_value = ('sender@example.org', 'mock')
    from contextlib import nullcontext
    integration._mailbox.return_value = nullcontext(mailbox)
    monkeypatch.setattr('summary_reconciliation.read_repair_message',
                        lambda *args: SimpleNamespace(description='Сиденье водителя, замена'))
    row = ('162600', 'Кузов: Сиденье водителя - замена')
    answers, warning = reconcile_mail(integration, '14 парк', CUTOFF, [row], defaultdict(list), defaultdict(list))
    assert warning is None
    assert answers == {row: 'отписан в почте 28.11.2025 в 17-29'}
    mailbox.reconciliation_sent.assert_not_called()
