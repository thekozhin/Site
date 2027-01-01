from datetime import datetime, timedelta
from io import BytesIO
from unittest.mock import Mock

import pytest
from flask import g
from openpyxl import load_workbook

from incontrol import utcnow
from incontrol import IncontrolError
from test_completion_checks import complete, completion, run_check, saved_task
from test_incontrol_rejection_jobs import rejection_page
from test_yandex_mail import ADDRESS, FOLDER, ORIGINAL_ID, PARK, WORK, fake_mail, mail_message
from yandex_mail import MOSCOW, ImapConnectionError


def test_outage_close_records_snapshot_and_exports_once(completion, monkeypatch):
    mod, client, task_id = completion
    task = saved_task(completion)
    task.incontrol_task_id = 21500123
    mod.db.session.commit()
    job, status = run_check(completion, monkeypatch, error=IncontrolError('Сервис недоступен', status_code=503))
    assert status['state'] == 'unavailable'
    fields = {'offline_check_id': job['check_id'], 'completed_work': '=1+1'}
    assert complete(completion, **fields).status_code == 200
    task = saved_task(completion)
    entry = mod.incontrol_outbox.model.query.one()
    assert task.status == 'completed' and task.completed_at == entry.completed_at
    assert (entry.task_id, entry.remote_id, entry.description, entry.completed_work) == (task_id, 21500123, 'Ремонт', '=1+1')
    assert complete(completion, **fields).status_code == 302
    assert mod.incontrol_outbox.model.query.count() == 1
    assert client.get('/incontrol/pending/count').json == {'count': 1}
    assert 'Скачать Excel' in client.get('/incontrol/pending').text
    response = client.get('/incontrol/pending/export')
    sheet = load_workbook(BytesIO(response.data)).active
    assert sheet['E2'].value == entry.completed_at.replace(microsecond=0)
    assert sheet['G2'].value == f'=1+1 {entry.completed_at:%d.%m.%Y %H:%M}' and sheet['G2'].data_type == 's'
    assert client.post(f'/incontrol/pending/{entry.id}/reported').status_code == 302
    assert client.get('/incontrol/pending/count').json == {'count': 0}
    assert entry.reported_by == 'Тест'


@pytest.mark.parametrize('case', ['forbidden', 'open', 'expired', 'unknown_user'])
def test_only_recent_outage_for_this_user_allows_offline_close(completion, monkeypatch, case):
    mod, client, _ = completion
    if case == 'open':
        job, status = run_check(completion, monkeypatch, result='Заявка на ремонт')
        assert status['state'] == 'blocked'
    else:
        error = IncontrolError('Нет доступа', status_code=403) if case == 'forbidden' else TimeoutError()
        job, status = run_check(completion, monkeypatch, error=error)
        record = mod.db.session.get(mod.completion_checks.model, job['check_id'])
        if case == 'expired':
            record.finished_at = utcnow() - timedelta(minutes=16)
        if case == 'unknown_user':
            record.user_id += 1
        mod.db.session.commit()
    response = complete(completion, offline_check_id=job['check_id'])
    assert 'Недоступность InControl не подтверждена' in response.text
    assert saved_task(completion).status == 'in_repair'
    assert mod.incontrol_outbox.model.query.count() == 0


def test_missing_outbox_rolls_back_task_and_proof(completion, monkeypatch):
    mod, _, _ = completion
    job, _ = run_check(completion, monkeypatch, error=TimeoutError())
    mod.incontrol_outbox.model.__table__.drop(mod.db.engine)
    assert complete(completion, offline_check_id=job['check_id']).status_code == 503
    assert saved_task(completion).status == 'in_repair'
    assert mod.db.session.get(mod.completion_checks.model, job['check_id']).state == 'unavailable'


def test_session_pause_skips_incontrol_without_outage_proof(completion, monkeypatch):
    mod, client, task_id = completion
    submit_check = Mock()
    monkeypatch.setattr(mod.completion_checks, '_submit', submit_check)

    # Параметры формы закрытия сами по себе не выключают проверки.
    complete(completion, incontrol='0')
    assert saved_task(completion).status == 'in_repair'
    assert mod.incontrol_outbox.model.query.count() == 0

    settings = '/settings/incontrol'
    assert client.post(settings, data={'action': 'closure_checks', 'yandex_mail': '1'}).status_code == 302
    page = client.get(f'/complete_task/{task_id}')
    assert 'будет заявка для InControl' in page.text
    assert 'required: false' in page.text
    assert client.post(f'/complete_task/{task_id}/incontrol-check').json == {'state': 'ready', 'check_id': ''}
    submit_check.assert_not_called()

    assert complete(completion).status_code == 200
    entry = mod.incontrol_outbox.model.query.one()
    assert entry.task_id == task_id and entry.service == 'incontrol'
    assert saved_task(completion).status == 'completed'

    assert client.get('/logout').status_code == 302
    with client.session_transaction() as settings_session:
        assert 'closure_pauses' not in settings_session


def test_pausing_incontrol_stops_requests_from_an_already_open_form(rejection_page, monkeypatch):
    mod, client, task, _, csrf = rejection_page
    headers = {'X-CSRFToken': csrf, 'Accept': 'application/json'}
    personal_client = Mock()
    monkeypatch.setattr(mod.incontrol_integration.rejections, 'personal_client', personal_client)
    path = f'/complete_task/{task.id}'
    assert client.post('/settings/incontrol', headers=headers,
                       data={'action': 'closure_checks', 'yandex_mail': '1'}).status_code == 302

    plan = client.post(f'{path}/incontrol-plan', headers=headers, data={'main_outcome': 'complete'})
    assert plan.status_code == 409
    personal_client.assert_not_called()
    assert 'new (CompletionCheckController)' in client.get(path).text


@pytest.mark.parametrize('pause_incontrol', [False, True])
def test_paused_mail_uses_same_outbox_and_is_marked_independently(completion, monkeypatch, pause_incontrol):
    mod, client, _ = completion
    requests = mod.yandex_requests
    saved_task(completion).status = 'completed'
    mod.db.session.commit()
    submit_reply = Mock()
    monkeypatch.setattr(requests, 'submit_reply', submit_reply)
    original = fake_mail(datetime.now(MOSCOW) - timedelta(hours=3), {
        ORIGINAL_ID: mail_message(ORIGINAL_ID, 'УА160222071'),
    })
    assert requests.import_requests(original, ADDRESS, {PARK: FOLDER}, None, apply=True)['created'] == 1
    task_id = requests.model.query.one().task_id
    task_case = mod, client, task_id

    settings = {'action': 'closure_checks'}
    if not pause_incontrol:
        settings['incontrol'] = '1'
    assert client.post('/settings/incontrol', data=settings).status_code == 302
    check_id = None
    if not pause_incontrol:
        complete(task_case, completed_work=WORK)
        assert saved_task(task_case).status == 'in_repair'
        job, _ = run_check(task_case, monkeypatch)
        check_id = job['check_id']
    response = complete(task_case, check_id, completed_work=WORK)
    assert response.status_code == 200
    assert 'Письмо сохранено в «К отписке» для ручного ответа' in response.text
    assert 'в очереди на ответ' not in response.text
    submit_reply.assert_not_called()
    assert saved_task(task_case).status == 'completed'

    queue = mod.incontrol_outbox.model
    mail_entry = queue.query.filter_by(service='yandex_mail').one()
    assert (mail_entry.task_id, mail_entry.mail_ticket_number, mail_entry.completed_work) == (task_id, 'УА160222071', WORK)
    assert queue.query.filter_by(service='incontrol').count() == int(pause_incontrol)
    assert client.get('/incontrol/pending/count').json == {'count': 1}
    page = client.get('/incontrol/pending').text
    assert 'УА160222071' in page
    assert page.count('<strong>164076</strong>') == 1
    assert f'/incontrol/pending/{mail_entry.id}/reported' in page
    sheet = load_workbook(BytesIO(client.get('/incontrol/pending/export').data)).active
    assert sheet.max_row == 2
    assert sheet['A2'].value == '164076'
    assert sheet['L2'].value == 'УА160222071'
    services = {'Яндекс Почта', 'InControl'} if pause_incontrol else {'Яндекс Почта'}
    assert set(sheet['K2'].value.splitlines()) == services
    if pause_incontrol:
        incontrol_entry = queue.query.filter_by(service='incontrol').one()
        assert f'/incontrol/pending/{incontrol_entry.id}/reported' in page

    assert requests.model.query.filter_by(task_id=task_id).one_or_none().reply_state == 'deferred'
    assert client.post('/settings/incontrol', data={'action': 'closure_checks', 'incontrol': '1', 'yandex_mail': '1'}).status_code == 302
    assert requests.deliver_replies(original, ADDRESS) == 0
    original.send_reply.assert_not_called()
    assert client.post(f'/incontrol/pending/{mail_entry.id}/reported').status_code == 302
    assert client.get('/incontrol/pending/count').json == {'count': int(pause_incontrol)}
    assert requests.model.query.filter_by(task_id=task_id).one().reply_state == 'answered_mark'
    original.mark_answered.side_effect = [ImapConnectionError('IMAP UID STORE'), None]
    requests.deliver_replies(original, ADDRESS)
    link = requests.model.query.filter_by(task_id=task_id).one()
    assert link.reply_state == 'answered_mark' and link.reply_next_at
    link.reply_next_at = utcnow() - timedelta(seconds=1)
    mod.db.session.commit()
    requests.deliver_replies(original, ADDRESS)
    assert requests.model.query.filter_by(task_id=task_id).one().reply_state == 'answered'
    assert original.mark_answered.call_count == 2
    original.send_reply.assert_not_called()


def test_paused_mail_clears_previous_lookup_for_unlinked_task(completion, monkeypatch):
    mod, client, task_id = completion
    requests = mod.yandex_requests
    monkeypatch.setenv('YANDEX_MAIL_ENABLED', '1')
    submit_reply = Mock()
    monkeypatch.setattr(requests, 'submit_reply', submit_reply)
    task = saved_task(completion)
    task.author_open = 'Приёмщик'
    task.yandex_reply_lookup = True
    mod.db.session.commit()
    assert client.post('/settings/incontrol', data={'action': 'closure_checks'}).status_code == 302

    assert complete(completion, completed_work=WORK).status_code == 200
    assert saved_task(completion).status == 'completed'
    assert not saved_task(completion).yandex_reply_lookup
    assert requests.model.query.filter_by(task_id=task_id).count() == 0
    submit_reply.assert_not_called()


def test_personal_planning_outage_can_close_with_locally_entered_work(rejection_page, monkeypatch):
    import incontrol as jobs
    mod, client, task, _, csrf = rejection_page
    headers = {'X-CSRFToken': csrf, 'Accept': 'application/json'}
    monkeypatch.setattr(jobs, 'ensure_session', Mock(side_effect=TimeoutError('InControl не ответил')))
    response = client.post(f'/complete_task/{task.id}/incontrol-plan', data={'main_outcome': 'reject', 'action': 'reject'}, headers=headers)
    run_id = response.json['run_id']
    mod.incontrol_integration.rejections.slots.acquire()
    mod.incontrol_integration.rejections.worker(run_id, 'inspect', None)
    status = client.get(response.json['status_url']).json
    assert status['state'] == 'unavailable' and status['planning']
    response = client.post(f'/complete_task/{task.id}', data={'action': 'reject', 'main_outcome': 'reject',
                           'completed_work': 'Отклонено после осмотра', 'offline_run_id': run_id}, headers=headers)
    assert response.status_code == 302
    mod.db.session.expire_all()
    assert task.status == 'completed'
    entry = mod.incontrol_outbox.model.query.one()
    assert entry.is_reject and entry.remote_id == 10 and entry.completed_work == 'Отклонено после осмотра'
    assert mod.db.session.get(mod.incontrol_integration.rejections.model, run_id).state == 'consumed'


def test_each_selected_park_has_its_own_list_export_and_acknowledgements(completion, monkeypatch):
    mod, client, _ = completion
    job, _ = run_check(completion, monkeypatch, error=TimeoutError())
    complete(completion, offline_check_id=job['check_id'])
    entry = mod.incontrol_outbox.model.query.one()
    other = mod.incontrol_outbox.model(task_id=99, park='1 парк', board_number='164099',
               description='Другая заявка', completed_work='Осмотр', is_reject=False,
               completed_at=entry.completed_at, closed_by='Тест')
    mod.db.session.add(other)
    mod.db.session.commit()
    with client.session_transaction() as sess:
        sess['available_parks'] = ['14 парк', '1 парк']
        sess['selected_park'] = '1 парк'
    assert client.get('/incontrol/pending/count').json == {'count': 1}
    page = client.get('/incontrol/pending').text
    assert '164099' in page and entry.board_number not in page
    sheet = load_workbook(BytesIO(client.get('/incontrol/pending/export').data)).active
    assert sheet.max_row == 2 and sheet['A2'].value == '164099'
    assert client.post(f'/incontrol/pending/{entry.id}/reported').status_code == 404
    assert entry.reported_at is None
    assert client.post(f'/incontrol/pending/{other.id}/reported').status_code == 302
    assert client.get('/incontrol/pending/count').json == {'count': 0}
    with client.session_transaction() as sess:
        sess['selected_park'] = '14 парк'
    assert client.get('/incontrol/pending/count').json == {'count': 1}
    assert entry.board_number in client.get('/incontrol/pending').text
    with client.session_transaction() as sess:
        sess['selected_park'] = None
    assert client.get('/incontrol/pending/count').json == {'count': 0}


def test_after_personal_outage_only_the_submitted_result_can_be_recorded(rejection_page, monkeypatch):
    import incontrol as jobs
    mod, client, task, _, csrf = rejection_page
    headers = {'X-CSRFToken': csrf, 'Accept': 'application/json'}
    monkeypatch.setattr(jobs, 'ensure_session', Mock(side_effect=TimeoutError('InControl не ответил')))
    fields = {'action': 'reject', 'main_outcome': 'reject', 'completed_work': 'Борт на линии'}
    path = f'/complete_task/{task.id}'
    response = client.post(path, data=fields, headers=headers)
    assert response.status_code == 202
    run_id = response.json['run_id']
    mod.incontrol_integration.rejections.slots.acquire()
    mod.incontrol_integration.rejections.worker(run_id, 'prepare', None)
    assert client.get(response.json['status_url']).json['state'] == 'unavailable'
    wrong = {**fields, 'offline_run_id': run_id, 'completed_work': 'Другие данные'}
    assert 'Данные отличаются' in client.post(path, data=wrong, headers=headers).text
    assert task.status == 'in_repair'
    assert client.post(path, data={**fields, 'offline_run_id': run_id}, headers=headers).status_code == 302
    mod.db.session.expire_all()
    assert task.status == 'completed'
    assert mod.incontrol_outbox.model.query.one().completed_work == 'Борт на линии'


@pytest.mark.parametrize('automatic,answered', [(True, False), (False, False), (True, True)])
def test_pending_delivery_mail(completion, monkeypatch, automatic, answered):
    mod, client, _ = completion
    mail = mod.yandex_requests
    outbox = mod.incontrol_outbox
    monkeypatch.setenv('YANDEX_MAIL_ENABLED', '1')
    monkeypatch.setenv('YANDEX_MAIL_ADDRESS', ADDRESS)
    monkeypatch.setattr(mail, 'submit_reply', Mock())
    saved_task(completion).status = 'completed'
    mod.db.session.commit()
    original = fake_mail(datetime.now(MOSCOW) - timedelta(hours=3), {
        ORIGINAL_ID: mail_message(ORIGINAL_ID, 'УА160222071'),
    })
    mail.import_requests(original, ADDRESS, {PARK: FOLDER}, None, apply=True)
    task_id = mail.model.query.one().task_id
    assert 'value="1" checked' in client.get('/settings/incontrol').text
    client.post('/settings/incontrol', data={'action': 'closure_checks'})
    complete((mod, client, task_id), completed_work=WORK)
    page = client.get('/incontrol/pending').text
    assert 'Ожидает отправки' not in page
    assert 'Отправить · Яндекс Почта' not in page
    assert 'Уже ответили' in page
    assert page.count('>Отправить</button>') == 1
    assert 'Отправить все' not in page
    assert 'bi-clock' in page
    outbox.automatic('yandex_mail')
    assert mail.model.query.one().reply_state == 'deferred'
    client.post('/settings/incontrol', data={'action': 'closure_checks', 'yandex_mail': '1',
                                             'automatic': str(int(automatic))})
    outbox.automatic('yandex_mail')
    if not automatic:
        assert mail.model.query.one().reply_state == 'deferred'
        executor = Mock()
        monkeypatch.setattr(outbox, 'executor', executor)
        monkeypatch.setattr(outbox, 'slots', Mock())
        remote_id = outbox.model.query.filter_by(service='incontrol').one().id
        response = client.post('/incontrol/pending/send', data={'park': PARK, 'closure_id': remote_id})
        assert executor.submit.call_args.args[1] == [remote_id]
        assert response.status_code == 302
        mod.db.session.expire_all()
        mail.submit_reply.assert_called_once()
    stamp = outbox.model.query.filter_by(service='yandex_mail').one().completed_at.strftime('%d.%m.%Y %H:%M')
    assert mail.model.query.one().reply_state == 'pending'
    assert mail.model.query.one().reply_text == f'{WORK} {stamp}'
    assert outbox.model.query.filter_by(reported_at=None).count() == 2
    original.original_answered.return_value = answered
    mail.deliver_replies(original, ADDRESS)
    outbox.automatic('yandex_mail')
    mail.deliver_replies(original, ADDRESS)
    assert original.send_reply.call_count == int(not answered)
    original.mark_answered.assert_called_once()
    if not answered:
        assert original.send_reply.call_args.args[0].get_content().rstrip().endswith(stamp)
    assert outbox.model.query.filter_by(reported_at=None).one().service == 'incontrol'


@pytest.mark.parametrize('otp', [False, True])
def test_pending_incontrol_resumes_signature_and_does_not_send_twice(completion, monkeypatch, otp):
    import incontrol
    from test_incontrol_fulfillment import CompletedRemote

    mod, client, _ = completion
    outbox = mod.incontrol_outbox
    remote = CompletedRemote()
    remote.otp = otp
    remote.tasks[10]['type_work']['work_name'] = incontrol.REPAIR_WORK_NAME
    for item in remote.tasks.values():
        item['serviced_object']['additional_fields'][0]['value'] = '164076'
    monkeypatch.setenv('INCONTROL_REJECTION_ENABLED', '1')
    monkeypatch.setattr(outbox.rejections, 'personal_client', lambda user_id: remote.client)
    monkeypatch.setattr(incontrol, 'ensure_session', Mock())
    monkeypatch.setattr(outbox.executor, 'submit', lambda fn, *args: fn(*args))
    saved_task(completion).incontrol_task_id = 10
    mod.User.query.one().full_name = 'Кожин О.Н.'
    mod.db.session.commit()
    client.post('/settings/incontrol', data={'action': 'closure_checks'})
    complete(completion)
    outbox.automatic('incontrol')
    assert not remote.calls
    client.post('/settings/incontrol', data={'action': 'closure_checks', 'incontrol': '1'})
    outbox.automatic('incontrol')
    if otp:
        for doc_id in (100, 101):
            mod.db.session.expire_all()
            entry = outbox.model.query.one()
            assert entry.delivery == 'code', entry.delivery_note
            assert 'Подписать' in client.get('/incontrol/pending').text
            assert client.post('/incontrol/pending/send', data={
                'park': PARK, 'entry_id': entry.id, 'code': '1234', 'document_id': doc_id,
            }).status_code == 302
    mod.db.session.expire_all()
    entry = outbox.model.query.one()
    assert entry.reported_at and not entry.payload_encrypted, entry.delivery_note
    expected = f'Заменён узел {entry.completed_at:%d.%m.%Y %H:%M}'
    assert remote.tasks[11]['additional_fields'][0]['value'] == expected
    assert remote.tasks[10]['additional_fields'][-1]['value'].count(entry.ready_stamp) == 1
    assert remote.tasks[10]['phase']['id'] == 4
    calls = len(remote.calls)
    outbox.automatic('incontrol')
    assert len(remote.calls) == calls


def test_pending_retry_and_confirm_unbound_rejection(completion, monkeypatch):
    import incontrol
    from test_incontrol_rejection import Remote

    mod, client, _ = completion
    outbox = mod.incontrol_outbox
    remote = Remote()
    remote.tasks[10]['type_work']['work_name'] = incontrol.REPAIR_WORK_NAME
    for item in remote.tasks.values():
        item['serviced_object']['additional_fields'][0]['value'] = '164076'
    monkeypatch.setenv('INCONTROL_REJECTION_ENABLED', '1')
    monkeypatch.setattr(outbox.rejections, 'personal_client', lambda user_id: remote.client)
    monkeypatch.setattr(incontrol, 'ensure_session', Mock(side_effect=[TimeoutError(), None, None]))
    monkeypatch.setattr(incontrol, 'find_matching_main_tasks', lambda *args: [remote.tasks[10]])
    monkeypatch.setattr(outbox.executor, 'submit', lambda fn, *args: fn(*args))
    mod.User.query.one().full_name = 'Кожин О.Н.'
    mod.db.session.commit()
    client.post('/settings/incontrol', data={'action': 'closure_checks'})
    complete(completion, action='reject', main_outcome='reject', completed_work='Борт на линии')
    client.post('/settings/incontrol', data={'action': 'closure_checks', 'incontrol': '1'})
    outbox.automatic('incontrol')
    assert outbox.model.query.one().delivery == 'waiting'
    outbox.automatic('incontrol')
    entry = outbox.model.query.one()
    assert entry.delivery == 'choose'
    assert 'Выберите заявку' in client.get('/incontrol/pending').text
    assert not remote.calls
    url = '/incontrol/pending/send'
    assert client.post(url, data={'park': '1 парк', 'entry_id': entry.id}).status_code == 409
    assert client.post(url, data={'park': PARK, 'entry_id': entry.id, 'remote_id': '10'}).status_code == 302
    mod.db.session.expire_all()
    assert entry.reported_at and entry.remote_id == 10, entry.delivery_note
    assert remote.tasks[10]['phase']['id'] == 8


def test_pending_reply_uses_ready_note_once(completion):
    mod, client, task_id = completion
    task = saved_task(completion)
    task.board_number = '162721'
    task.status = 'completed'
    task.completed_at = datetime(2027, 1, 1, 8, 10)
    task.completed_work = 'Перезагрузка пжд, стеклоомыватель работает исправно, готов'
    task.repair_note = mod.TaskRepairNote(ready=True, saved_at=datetime(2027, 1, 1, 7, 40),
                                         author='Мастер', note='Готов')
    entry = mod.incontrol_outbox.model(task_id=task_id, park=task.park, board_number=task.board_number,
                                      completed_at=task.completed_at, completed_work=task.completed_work,
                                      is_reject=False, description=task.description, closed_by='Тест')
    mod.db.session.add(entry)
    mod.db.session.commit()
    expected = task.completed_work + ' 01.01.2027 07:40'
    assert expected in client.get('/incontrol/pending').text
    assert entry.reply_text == expected
    entry.completed_work = expected
    assert entry.reply_text == expected
    entry.completed_work = 'Отказ'
    entry.is_reject = True
    assert entry.reply_text == 'Отказ'


def test_send_only_remaining_service_for_selected_closure(completion, monkeypatch):
    mod, client, task_id = completion
    outbox = mod.incontrol_outbox
    executor = Mock()
    monkeypatch.setattr(outbox, 'executor', executor)
    monkeypatch.setattr(outbox, 'slots', Mock())
    monkeypatch.setattr(outbox, 'process', Mock())
    now = utcnow()
    fields = dict(park=PARK, board_number='164076', completed_at=now, closed_by='Тест',
                  description='Ремонт', completed_work='Готов', is_reject=False)
    sent = outbox.model(task_id=task_id, service='yandex_mail', reported_at=now, **fields)
    remote = outbox.model(task_id=task_id, service='incontrol', **fields)
    other = outbox.model(task_id=task_id + 1, service='yandex_mail', delivery='mail',
                         delivery_note='Отправка не подтверждена. Почтовая служба повторит проверку.', **fields)
    mod.db.session.add_all([sent, remote, other])
    mod.db.session.commit()
    page = client.get('/incontrol/pending').text
    assert page.count('>Отправить</button>') == 2
    assert 'Отправить все' in page
    assert f'data-bs-target="#delivery-{other.id}"' in page
    assert 'Отправка не подтверждена. Почтовая служба повторит проверку.' in page
    assert client.post('/incontrol/pending/send', data={'park': PARK, 'closure_id': sent.id}).status_code == 302
    assert executor.submit.call_args.args[1] == [remote.id]
    outbox.process.assert_not_called()
    assert client.post('/incontrol/pending/send', data={'park': PARK, 'closure_id': other.id}).status_code == 302
    outbox.process.assert_not_called()
    executor.submit.assert_called_once()


def test_live_delivery_keeps_row_until_both_services_confirm(completion, monkeypatch):
    mod, client, task_id = completion
    outbox = mod.incontrol_outbox
    monkeypatch.setattr(outbox, 'executor', Mock())
    monkeypatch.setattr(outbox, 'slots', Mock())
    monkeypatch.setattr(outbox, 'process', Mock())
    fields = dict(park=PARK, task_id=task_id, board_number='164076', completed_at=utcnow(),
                  closed_by='Тест', description='Ремонт', completed_work='Готов', is_reject=False)
    mail = outbox.model(service='yandex_mail', **fields)
    remote = outbox.model(service='incontrol', **fields)
    mod.db.session.add_all([mail, remote])
    mod.db.session.commit()
    url = '/incontrol/pending'
    params = dict(live=1, user=str(mod.User.query.one().id), park=PARK)
    assert client.get(url, query_string={**params, 'park': '1 парк'}).status_code == 409
    assert client.get(url, query_string={**params, 'user': '999'}).status_code == 409
    initial = client.get(url, query_string=params).json
    assert initial['count'] == 1 and not initial['active']
    assert 'pending-delivery.js' in client.get(url).text
    result = client.post(url + '/send', data={'park': PARK, 'closure_id': remote.id},
                         headers={'Accept': 'application/json'})
    assert result.status_code == 202 and result.json == {'warning': None}
    params['version'] = initial['version']
    mail.delivery, mail.delivery_note = 'mail', 'В очереди Яндекс Почты'
    remote.reported_at = utcnow()
    mod.db.session.commit()
    partial = client.get(url, query_string=params).json
    assert partial['count'] == 1 and partial['active']
    assert 'В очереди Яндекс Почты' in partial['html'] and 'InControl' not in partial['html']
    params['version'] = partial['version']
    assert 'html' not in client.get(url, query_string=params).json
    mail.reported_at = utcnow()
    mod.db.session.commit()
    final = client.get(url, query_string=params).json
    assert final['count'] == 0 and not final['active']
    assert 'заявок на отписку нет' in final['html'] and '164076' not in final['html']


def park_operator(mod, parks):
    user = mod.User(username='park-operator', password='unused', full_name='Кожин О.Н.',
                    allowed_parks=parks, company='Сетранс')
    mod.db.session.add(user)
    mod.db.session.commit()
    client = mod.application.test_client()
    with client.session_transaction() as sess:
        sess.update(_user_id=str(user.id), _fresh=True, available_parks=parks, selected_park=parks[0])
    g.pop("_login_user", None)
    return client, user.id


def test_other_operator_enables_mail_for_selected_park_only(completion, monkeypatch):
    mod, author, _ = completion
    mail, outbox = mod.yandex_requests, mod.incontrol_outbox
    monkeypatch.setenv('YANDEX_MAIL_ENABLED', '1')
    monkeypatch.setenv('YANDEX_MAIL_ADDRESS', ADDRESS)
    saved_task(completion).status = 'completed'
    mod.db.session.commit()
    original = fake_mail(datetime.now(MOSCOW) - timedelta(hours=3), {
        ORIGINAL_ID: mail_message(ORIGINAL_ID, 'УА160222071'),
    })
    mail.import_requests(original, ADDRESS, {PARK: FOLDER}, None, apply=True)
    task_id = mail.model.query.one().task_id
    settings = '/settings/incontrol'
    author.post(settings, data={'action': 'closure_checks', 'automatic': '0'})
    complete((mod, author, task_id), completed_work=WORK)
    operator, operator_id = park_operator(mod, [PARK, '1 парк'])
    row = outbox.model.query.filter_by(service='yandex_mail').one()
    assert row.owner_id != operator_id
    other = outbox.model(task_id=999, service='yandex_mail', park='1 парк', board_number='164099',
                         description='Другая заявка', completed_work='Осмотр', is_reject=False,
                         completed_at=row.completed_at, closed_by='Тест', owner_id=row.owner_id)
    mod.db.session.add(other)
    mod.db.session.commit()
    other_id = other.id
    data = {'action': 'closure_checks', 'park': PARK, 'yandex_mail': '1'}
    with operator.session_transaction() as sess:
        sess['selected_park'] = '1 парк'
    assert operator.post(settings, data={'action': 'closure_checks', 'park': '1 парк'}).status_code == 302
    with operator.session_transaction() as sess:
        sess['selected_park'] = PARK
    assert operator.post(settings, data={**data, 'park': '1 парк'}).status_code == 409
    assert operator.post(settings, data={**data, 'automatic': '0'}).status_code == 302
    outbox.automatic('yandex_mail')
    assert mail.model.query.one().reply_state == 'deferred'
    assert operator.post(settings, data=data).status_code == 302
    outbox.automatic('incontrol')
    assert outbox.model.query.filter_by(service='incontrol').one().attempted_at is None
    outbox.automatic('yandex_mail')
    assert mail.model.query.one().reply_state == 'pending'
    assert mod.db.session.get(outbox.model, other_id).delivery == 'waiting'
    assert mod.db.session.get(outbox.model, other_id).attempted_at is None
    mail.deliver_replies(original, ADDRESS)
    original.send_reply.assert_called_once()
    assert outbox.model.query.filter_by(task_id=task_id, service='yandex_mail').one().reported_at


@pytest.mark.parametrize('legacy', [False, True])
def test_park_incontrol_uses_enabling_operator_for_unstarted_closures(completion, monkeypatch, legacy):
    import incontrol
    from test_incontrol_fulfillment import CompletedRemote

    mod, author, _ = completion
    outbox = mod.incontrol_outbox
    remote = CompletedRemote()
    remote.tasks[10]['type_work']['work_name'] = incontrol.REPAIR_WORK_NAME
    for item in remote.tasks.values():
        item['serviced_object']['additional_fields'][0]['value'] = '164076'
    monkeypatch.setenv('INCONTROL_REJECTION_ENABLED', '1')
    personal = Mock(return_value=remote.client)
    monkeypatch.setattr(outbox.rejections, 'personal_client', personal)
    monkeypatch.setattr(incontrol, 'ensure_session', Mock())
    saved_task(completion).incontrol_task_id = 10
    mod.db.session.commit()
    author.post('/settings/incontrol', data={'action': 'closure_checks', 'automatic': '0'})
    complete(completion)
    if legacy:
        outbox.model.query.one().owner_id = None
        mod.db.session.commit()
    operator, operator_id = park_operator(mod, [PARK])
    assert operator.post('/settings/incontrol', data={
        'action': 'closure_checks', 'park': PARK, 'automatic': '1', 'incontrol': '1',
    }).status_code == 302
    outbox.automatic('incontrol')
    personal.assert_called_once_with(operator_id)
    entry = outbox.model.query.one()
    assert entry.reported_at and entry.reported_by == 'Кожин О.Н.'
    assert entry.closed_by == 'Тест'


@pytest.mark.parametrize('search', ['mail_first', 'incontrol_first', 'unavailable', 'found', 'not_mail'])
def test_mail_only_closure_requires_successful_empty_search_and_all_replies(completion, monkeypatch, search):
    import incontrol
    from yandex_mail import MAIL_TASK_AUTHOR

    mod, client, task_id = completion
    mail, outbox = mod.yandex_requests, mod.incontrol_outbox
    monkeypatch.setenv('INCONTROL_REJECTION_ENABLED', '1')
    monkeypatch.setenv('YANDEX_MAIL_ENABLED', '1')
    monkeypatch.setenv('YANDEX_MAIL_ADDRESS', ADDRESS)
    monkeypatch.setattr(incontrol, 'ensure_session', Mock())
    monkeypatch.setattr(outbox.rejections, 'personal_client', Mock())
    lookup = Mock(return_value=[{'id': 42}] if search == 'found' else [])
    if search == 'unavailable':
        lookup.side_effect = TimeoutError()
    monkeypatch.setattr(incontrol, 'find_matching_main_tasks', lookup)
    task = saved_task(completion)
    task.author_open = 'Приёмщик' if search == 'not_mail' else MAIL_TASK_AUTHOR
    for i in range(2):
        mod.db.session.add(mail.model(
            task_id=task_id, mailbox=ADDRESS, park=PARK, board_number=task.board_number,
            ticket_number='УА160222071', folder=FOLDER, message_key=str(i),
            message_id=f'<request-{i}@example.org>', recipient='repair@example.org',
            subject='Ремонт', received_at=utcnow(),
        ))
    mod.db.session.commit()
    client.post('/settings/incontrol', data={'action': 'closure_checks'})
    complete(completion, completed_work=WORK)
    client.post('/settings/incontrol', data={'action': 'closure_checks', 'incontrol': '1', 'yandex_mail': '1'})
    outbox.automatic('yandex_mail')
    if search != 'mail_first':
        outbox.automatic('incontrol')
    mail._set_reply_state('0', 'sent_mark', expected_states=('pending',))
    mail._set_reply_state('0', 'sent', expected_states=('sent_mark',))
    assert outbox.model.query.filter_by(reported_at=None).count() == 2
    mail._set_reply_state('1', 'answered', expected_states=('pending',))
    if search == 'mail_first':
        assert outbox.model.query.filter_by(reported_at=None).one().service == 'incontrol'
        outbox.automatic('incontrol')
    lookup.assert_called_once()
    entry = outbox.model.query.filter_by(service='incontrol').one()
    if search in ('mail_first', 'incontrol_first'):
        assert entry.reported_at and entry.delivery == 'done'
        assert client.get('/incontrol/pending/count').json == {'count': 0}
        outbox.automatic('incontrol')
        lookup.assert_called_once()
    else:
        assert entry.reported_at is None
        assert entry.delivery == ('choose' if search == 'found' else 'waiting')
    assert {item.reply_state for item in mail.model.query.all()} == {'sent', 'answered'}
