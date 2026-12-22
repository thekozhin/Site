from datetime import datetime, timedelta
from unittest.mock import Mock
import re
import pytest
from flask import g
from incontrol import form_values, incontrol_now, utcnow


@pytest.fixture
def rejection_page(app_ctx,monkeypatch):
    m=app_ctx
    monkeypatch.setitem(m.application.config,'WTF_CSRF_ENABLED',True)
    user=m.User(username='reject-personal',password='unused',full_name='Кожин О.Н.',company='Сетранс',allowed_parks=['14 парк'])
    task=m.Task(board_number='162758',description='Проверка',park='14 парк',status='in_repair',tag='in_work',created_at=datetime(2026,11,1),incontrol_task_id=10)
    m.db.session.add_all([user,task]);m.db.session.commit()
    monkeypatch.setattr(m.incontrol_integration.rejections,'enabled',lambda:True)
    monkeypatch.setitem(m.application.extensions['incontrol_accounts'],'has_credentials',lambda uid:True)
    monkeypatch.setattr(m.incontrol_integration.rejections,'personal_client',lambda uid:Mock())
    def submit(row,action,code=None):
        row.state='running';m.db.session.commit()
    monkeypatch.setattr(m.incontrol_integration.rejections,'submit',submit)
    client=m.application.test_client()
    with client.session_transaction() as sess:
        sess['_user_id']=str(user.id);sess['_fresh']=True
        sess['available_parks']=['14 парк'];sess['selected_park']='14 парк'
    html=client.get(f'/complete_task/{task.id}').text
    token=re.search(r'name="csrf_token" value="([^"]+)"',html)[1]
    return m,client,task,user,token


def start(page):
    m,c,t,u,token=page
    response=c.post(f'/complete_task/{t.id}',data={'action':'reject','completed_work':'Борт на линии'},headers={'X-CSRFToken':token})
    assert response.status_code==302
    row=m.incontrol_integration.rejections.model.query.filter_by(task_id=t.id).one()
    return row


def test_reject_waits_for_remote_confirmation(rejection_page):
    m,c,t,u,token=rejection_page
    row=start(rejection_page)
    assert t.status=='in_repair'
    assert t.completed_work is None
    assert row.state=='running'
    assert 'Борт на линии' not in row.payload_encrypted
    assert c.get(f'/incontrol/rejections/{row.id}').status_code==302
    assert c.get(f'/incontrol/rejections/{row.id}/status').json['state']=='running'
    assert start(rejection_page).id==row.id
    assert m.incontrol_integration.rejections.model.query.count()==1


def test_other_park_keeps_local_form_and_blocks_remote_plan(rejection_page, monkeypatch):
    mod, client, task, _, csrf = rejection_page
    plan = Mock()
    monkeypatch.setattr(mod.incontrol_integration.rejections, 'personal_client', plan)
    monkeypatch.setenv('INCONTROL_CLOSURE_PARKS', '14 парк')
    task.park = '1 парк'
    mod.db.session.commit()
    with client.session_transaction() as sess:
        sess['available_parks'] = ['1 парк']
        sess['selected_park'] = '1 парк'
    path = f'/complete_task/{task.id}'
    assert 'new (CompletionCheckController)' in client.get(path).text
    assert client.post(path + '/incontrol-plan', headers={'X-CSRFToken': csrf}).status_code == 409
    plan.assert_not_called()


def test_only_done_matching_job_allows_local_rejection(rejection_page):
    m,c,t,u,token=rejection_page
    row=start(rejection_page)
    data={'action':'reject','completed_work':'Борт на линии','incontrol_rejection_run':row.id}
    c.post(f'/complete_task/{t.id}',data=data,headers={'X-CSRFToken':token})
    assert t.status=='in_repair'
    row.state='done';m.db.session.commit()
    bad={**data,'completed_work':'Другая причина'}
    c.post(f'/complete_task/{t.id}',data=bad,headers={'X-CSRFToken':token})
    assert t.status=='in_repair'
    c.post(f'/complete_task/{t.id}',data=data,headers={'X-CSRFToken':token})
    assert t.status=='completed' and t.reject is True
    assert t.completed_work=='Борт на линии'
    assert row.state=='consumed'


@pytest.mark.parametrize('changed_field', [None, 'incontrol_task_id', 'id_to', 'status'])
def test_started_closure_resumes_after_ready_tag_for_same_request(rejection_page, monkeypatch, changed_field):
    import incontrol

    mod, client, task, _, csrf = rejection_page
    integration = mod.incontrol_integration.rejections
    work = {
        'completed_work': 'Диагностика выполнена',
        'mileage': '100',
        'work_in': (incontrol_now() - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M'),
    }
    task_id = task.id
    path = f'/complete_task/{task_id}'
    headers = {'X-CSRFToken': csrf}
    assert client.post(path, data=work, headers=headers).status_code == 302
    run = integration.model.query.filter_by(task_id=task_id).one()
    run_id = run.id
    payload = integration.unpack(run)
    payload.update(started=True, remote_id=10, remote_work_name='Заявка на ремонт', step='bid', needs_code=True)
    run.remote_id = 10
    run.payload_encrypted = integration.pack(payload)
    task.tag = 'success'
    if changed_field:
        setattr(task, changed_field, {'incontrol_task_id': 11, 'id_to': '99', 'status': 'completed'}[changed_field])
    mod.db.session.commit()

    personal = Mock(_refresh_token=None)
    personal.session.headers = {'Authorization': 'JWT test-access'}
    monkeypatch.setattr(integration, 'personal_client', lambda _: personal)
    drive = Mock(return_value='done')
    monkeypatch.setattr(incontrol, 'drive_flow', drive)
    integration.slots.acquire()
    integration.worker(run_id, 'prepare', None)
    mod.db.session.expire_all()
    run = mod.db.session.get(integration.model, run_id)
    if changed_field:
        assert run.state == 'error'
        drive.assert_not_called()
        return

    assert run.state == 'done'
    drive.assert_called_once()
    response = client.post(path, data={**work, 'incontrol_rejection_run': run_id}, headers=headers)
    assert response.status_code == 200
    assert mod.db.session.get(mod.Task, task_id).status == 'completed'
    assert run.state == 'consumed'


def test_signature_action_binds_current_document_and_csrf(rejection_page):
    m,c,t,u,token=rejection_page
    row=start(rejection_page)
    p=m.incontrol_integration.rejections.unpack(row);p.update(step='bid',document={'id':123})
    row.payload_encrypted=m.incontrol_integration.rejections.pack(p);row.state='confirm';m.db.session.commit()
    url=f'/incontrol/rejections/{row.id}/action'
    assert c.post(url,data={'action':'sign'}).status_code==400
    assert c.post(url,data={'action':'sign','step':'act','document_id':'123'},headers={'X-CSRFToken':token}).status_code==409
    assert c.post(url,data={'action':'sign','step':'bid','document_id':'999'},headers={'X-CSRFToken':token}).status_code==409


def test_other_user_cannot_access_run(rejection_page):
    m,c,t,u,token=rejection_page
    row=start(rejection_page)
    other=m.User(username='other-reject',password='unused',allowed_parks=['14 парк'])
    m.db.session.add(other);m.db.session.commit()
    with c.session_transaction() as sess:sess['_user_id']=str(other.id)
    g.pop('_login_user',None)
    assert c.get(f'/incontrol/rejections/{row.id}').status_code==404
    assert c.get(f'/incontrol/rejections/{row.id}/status').status_code==404


def test_two_users_prepare_separately_and_only_first_closes(rejection_page):
    mod, first, task, winner, first_token = rejection_page
    other = mod.User(
        username='other-closure', password='unused', full_name='Второй приёмщик',
        company='Сетранс', allowed_parks=['14 парк'],
    )
    mod.db.session.add(other)
    mod.db.session.commit()
    second = mod.application.test_client()
    with second.session_transaction() as session:
        session.update(_user_id=str(other.id), _fresh=True, available_parks=['14 парк'], selected_park='14 парк')

    path = f'/complete_task/{task.id}'
    g.pop('_login_user', None)
    g.pop('csrf_token', None)
    second_token = re.search(r'name="csrf_token" value="([^"]+)"', second.get(path).text)[1]
    headers = {'Accept': 'application/json'}
    first_headers = {**headers, 'X-CSRFToken': first_token}
    second_headers = {**headers, 'X-CSRFToken': second_token}
    first_work = {'action': 'reject', 'main_outcome': 'reject', 'completed_work': 'Борт на линии'}
    second_work = {**first_work, 'completed_work': 'Борт не предоставлен'}

    g.pop('_login_user', None)
    first_plan = first.post(path + '/incontrol-plan', headers=first_headers, data=first_work)
    g.pop('_login_user', None)
    second_plan = second.post(path + '/incontrol-plan', headers=second_headers, data=second_work)
    assert first_plan.status_code == second_plan.status_code == 202
    assert first_plan.json['run_id'] != second_plan.json['run_id']
    runs = mod.incontrol_integration.rejections.model
    first_run = mod.db.session.get(runs, first_plan.json['run_id'])
    second_run = mod.db.session.get(runs, second_plan.json['run_id'])
    first_run.state = second_run.state = 'plan'
    mod.db.session.commit()

    g.pop('_login_user', None)
    started = first.post(path, headers=first_headers, data=first_work)
    assert started.json['run_id'] == first_run.id
    g.pop('_login_user', None)
    waiting = second.post(path, headers=second_headers, data=second_work)
    assert waiting.status_code == 202
    assert second.get(waiting.json['wait_url'], headers=headers).json == {'waiting': True}
    assert second_run.state == 'plan'

    first_run.state = 'done'
    mod.db.session.commit()
    g.pop('_login_user', None)
    assert first.post(path, headers=first_headers, data={
        **first_work, 'incontrol_rejection_run': first_run.id,
    }).status_code == 302
    g.pop('_login_user', None)
    closed = second.get(waiting.json['wait_url'], headers=headers)
    assert closed.json['redirect_url'] == '/'
    with second.session_transaction() as session:
        assert ('info', 'Заявка уже закрыта.') in session['_flashes']

    assert task.completed_work == first_work['completed_work']
    assert task.author_closed == winner.full_name
    assert second_run.state == 'plan'


def test_stale_worker_can_be_resumed(rejection_page):
    m,c,t,u,token=rejection_page
    row=start(rejection_page);row.updated_at=datetime.utcnow()-timedelta(minutes=5);m.db.session.commit()
    assert c.get(f'/incontrol/rejections/{row.id}/status').json['state']=='error'
    assert c.get(f'/incontrol/rejections/{row.id}').status_code==302
    assert row.state=='error'


def test_disabled_integration_blocks_local_completion(rejection_page,monkeypatch):
    m,c,t,u,token=rejection_page
    monkeypatch.setattr(m.incontrol_integration.rejections,'enabled',lambda:False)
    monkeypatch.setattr(m.completion_checks,'consume',lambda *args:'Нужна обычная проверка')
    response=c.post(f'/complete_task/{t.id}',data={'completed_work':'Ремонт'},headers={'X-CSRFToken':token})
    assert 'Проверку пропустить нельзя' in response.text
    assert m.incontrol_integration.rejections.model.query.count()==0
    assert t.status=='in_repair'


def test_cannot_switch_started_rejection_to_completed(rejection_page,monkeypatch):
    m,c,t,u,token=rejection_page
    row=start(rejection_page)
    monkeypatch.setattr(m.completion_checks,'consume',lambda *args:None)
    response=c.post(f'/complete_task/{t.id}',data={'completed_work':'Ремонт'},headers={'X-CSRFToken':token})
    assert t.status=='in_repair'
    assert m.incontrol_integration.rejections.unpack(row).get('mode','reject')=='reject'


def test_remote_id_is_reserved_uniquely_when_discovered(rejection_page):
    from sqlalchemy.exc import IntegrityError
    m,c,t,u,token=rejection_page
    row=start(rejection_page)
    row.remote_id=10;m.db.session.commit()
    another=m.Task(board_number='164466',description='Другой экземпляр',park='14 парк',status='in_repair',tag='in_work',created_at=datetime(2026,11,1))
    m.db.session.add(another);m.db.session.commit()
    second=m.incontrol_integration.rejections.model(id='second-job',task_id=another.id,user_id=u.id,remote_id=10,state='running',payload_encrypted='test',updated_at=datetime.utcnow())
    m.db.session.add(second)
    with pytest.raises(IntegrityError):m.db.session.commit()
    m.db.session.rollback()
    assert m.incontrol_integration.rejections.model.query.count()==1


def test_reject_without_bound_id_still_starts_lookup(rejection_page):
    m,c,t,u,token=rejection_page
    t.incontrol_task_id=None;m.db.session.commit()
    row=start(rejection_page)
    assert row.remote_id is None
    assert m.incontrol_integration.rejections.unpack(row)['hint_id'] is None
    assert t.status=='in_repair'


def test_absence_result_must_be_fresh_and_bound_to_form(rejection_page):
    m,c,t,u,token=rejection_page
    row=start(rejection_page)
    payload=m.incontrol_integration.rejections.unpack(row)
    payload.update(no_remote=True,checked_at=utcnow().timestamp()-100)
    row.payload_encrypted=m.incontrol_integration.rejections.pack(payload);row.state='no_remote';m.db.session.commit()
    data={'action':'reject','completed_work':'Борт на линии','incontrol_rejection_run':row.id}
    c.post(f'/complete_task/{t.id}',data=data,headers={'X-CSRFToken':token})
    assert t.status=='in_repair'
    payload['checked_at']=utcnow().timestamp()
    row.payload_encrypted=m.incontrol_integration.rejections.pack(payload);m.db.session.commit()
    c.post(f'/complete_task/{t.id}',data=data,headers={'X-CSRFToken':token})
    assert t.status=='completed' and t.reject


@pytest.mark.parametrize('failure',[False,True])
def test_worker_distinguishes_absence_from_search_error(rejection_page,monkeypatch,failure):
    import incontrol as jobs
    m,c,t,u,token=rejection_page
    t.incontrol_task_id=None;m.db.session.commit()
    row=start(rejection_page)
    client=Mock();client._refresh_token=None
    client.session.headers={'Authorization':'JWT test-access'}
    monkeypatch.setattr(m.incontrol_integration.rejections,'personal_client',lambda uid:client)
    search=Mock(side_effect=TimeoutError() if failure else None,return_value=[])
    monkeypatch.setattr(jobs,'find_open_main_tasks',search)
    flow=Mock();monkeypatch.setattr(jobs,'RejectionFlow',flow)
    m.incontrol_integration.rejections.slots.acquire()
    m.incontrol_integration.rejections.worker(row.id,'prepare',None)
    m.db.session.expire_all()
    current=m.db.session.get(m.incontrol_integration.rejections.model,row.id)
    assert current.state==('unavailable' if failure else 'no_remote')
    flow.assert_not_called()
    assert t.status=='in_repair'


def test_park_switch_refreshes_stale_permissions_from_user(rejection_page):
    m,c,t,u,token=rejection_page
    u.allowed_parks=['14 парк','1 парк'];m.db.session.commit()
    response=c.post('/set_park',json={'park':'1 парк'},headers={'X-CSRFToken':token})
    assert response.json['success']
    with c.session_transaction() as sess:
        assert sess['selected_park']=='1 парк'
        assert sess['available_parks']==['14 парк','1 парк']
    assert c.post('/set_park',json={'park':'18 парк'},headers={'X-CSRFToken':token}).status_code==403


def test_completion_mode_requires_done_and_closes_without_reject(rejection_page):
    m,c,t,u,token=rejection_page
    data={'completed_work':'Долив ОЖ','action':''}
    response=c.post(f'/complete_task/{t.id}',data=data,headers={'X-CSRFToken':token})
    assert response.status_code==302
    row=m.incontrol_integration.rejections.model.query.filter_by(task_id=t.id).one()
    assert m.incontrol_integration.rejections.unpack(row)['mode']=='complete'
    assert t.status=='in_repair'
    row.state='done';m.db.session.commit()
    data['incontrol_rejection_run']=row.id
    c.post(f'/complete_task/{t.id}',data=data,headers={'X-CSRFToken':token})
    assert t.status=='completed' and t.reject is False
    assert t.completed_work=='Долив ОЖ'


def test_inline_start_returns_links_and_waits_for_proof(rejection_page):
    m,c,t,u,token=rejection_page
    response=c.post(f'/complete_task/{t.id}',data={'action':'reject','completed_work':'Борт на линии'},headers={'X-CSRFToken':token,'Accept':'application/json'})
    assert response.status_code==202
    row=m.incontrol_integration.rejections.model.query.one()
    assert response.json['run_id']==row.id
    assert response.json['status_url'].endswith('/status')
    assert t.status=='in_repair'
    data=m.incontrol_integration.rejections.unpack(row)
    data.update(step='bid',document={'id':123,'file':'private.pdf'},auth={'access':'secret'})
    row.payload_encrypted=m.incontrol_integration.rejections.pack(data);row.state='code';m.db.session.commit()
    status=c.get(response.json['status_url'])
    assert {key:status.json[key] for key in ('state','message','step','document_id','signature_requested_at')}=={'state':'code','message':None,'step':'bid','document_id':123,'signature_requested_at':None}
    assert 'no-store' in status.headers['Cache-Control']
    invalid=c.post(response.json['action_url'],data={'action':'sign','step':'bid','document_id':'123','code':'12'},headers={'X-CSRFToken':token,'Accept':'application/json'})
    assert invalid.status_code==400
    assert row.state=='code'
    resume=c.get(f'/complete_task/{t.id}?rejection_run={row.id}').text
    assert 'InlineIncontrolController' in resume
    assert 'Борт на линии' in resume
    assert 'id="hidden_action" value="reject"' in resume


def test_auto_flow_signs_both_documents_with_cached_confirmation():
    from incontrol import drive_flow
    from test_incontrol_fulfillment import CompletedRemote
    r=CompletedRemote()
    assert drive_flow(r.flow())=='done'
    assert r.tasks[10]['phase']['id']==4
    assert len([c for c in r.calls if c[:2]==('POST','/reports/sign/')])==2


def test_auto_flow_waits_for_email_code_without_resending_it():
    from incontrol import drive_flow
    from test_incontrol_rejection import Remote
    r=Remote(otp=True)
    assert drive_flow(r.flow())=='code'
    assert not [c for c in r.calls if c[:2]==('POST','/reports/sign/')]
    assert drive_flow(r.flow(),'sign','4321')=='done'
    assert len([c for c in r.calls if c[:2]==('POST','/auth/signature/')])==1


def test_auto_flow_recovers_lost_signature_response_without_resigning():
    from incontrol import drive_flow
    from test_incontrol_rejection import Remote
    r=Remote();r.timeout_after_signature=True
    with pytest.raises(TimeoutError):drive_flow(r.flow())
    assert drive_flow(r.flow())=='done'
    assert len([c for c in r.calls if c[:2]==('POST','/reports/sign/')])==1


def test_resend_requires_current_document_csrf_and_cooldown(rejection_page):
    import time
    m,c,t,u,token=rejection_page
    row=start(rejection_page)
    data=m.incontrol_integration.rejections.unpack(row)
    data.update(step='bid',document={'id':123},signature_request={'at':time.time()})
    row.payload_encrypted=m.incontrol_integration.rejections.pack(data);row.state='code';m.db.session.commit()
    url=f'/incontrol/rejections/{row.id}/action'
    form={'action':'resend','step':'bid','document_id':'123'}
    headers={'Accept':'application/json','X-CSRFToken':token}
    assert c.post(url,data=form).status_code==400
    assert c.post(url,data={**form,'document_id':'124'},headers=headers).status_code==409
    assert c.post(url,data=form,headers=headers).status_code==429
    data['signature_request']['at']=time.time()-11
    row.payload_encrypted=m.incontrol_integration.rejections.pack(data);m.db.session.commit()
    assert c.post(url,data=form,headers=headers).status_code==202
    assert row.state=='running'


@pytest.mark.parametrize('tag',['success','waiting','otm','in_work'])
def test_closure_discards_proof_from_previous_lookup_rules(rejection_page,tag):
    m,c,t,u,token=rejection_page
    t.id_to='5084';t.tag=tag;m.db.session.commit()
    row=start(rejection_page)
    assert m.incontrol_integration.rejections.unpack(row)['lookup_scope']=='work-type-date-v3'
    assert m.incontrol_integration.rejections.unpack(row)['closure_work_name']=='Заявка на ремонт'
    assert t.status=='in_repair'
    p=m.incontrol_integration.rejections.unpack(row);p['lookup_scope']='work-type-v1';p['checked_at']=__import__('time').time()
    row.payload_encrypted=m.incontrol_integration.rejections.pack(p);row.state='no_remote';m.db.session.commit()
    response=c.post(f'/complete_task/{t.id}',data={'action':'reject','completed_work':'Борт на линии','incontrol_rejection_run':row.id},headers={'X-CSRFToken':token})
    assert 'Прежняя проверка использовала другие правила' in response.text
    assert t.status=='in_repair'
    replacement=start(rejection_page)
    assert replacement.id==row.id
    assert m.incontrol_integration.rejections.unpack(replacement)['lookup_scope']=='work-type-date-v3'
    assert replacement.state=='running'


@pytest.mark.parametrize(('repair_count', 'line_repair'), [(0, False), (0, True), (1, False), (2, True)])
def test_repair_closure_offers_both_repair_types(rejection_page, monkeypatch, repair_count, line_repair):
    import incontrol as jobs
    m,c,t,u,token=rejection_page
    t.incontrol_task_id=None;t.id_to=None;t.tag='success';m.db.session.commit()
    row=start(rejection_page)
    client=Mock();client._refresh_token=None;client.session.headers={'Authorization':'JWT test-access'}
    monkeypatch.setattr(m.incontrol_integration.rejections,'personal_client',lambda uid:client)
    repair_ids = list(range(11, 11 + repair_count))
    line_requests = [{'id': 13, 'type_work': {'work_name': 'Заявка на ремонт с линии'}}] if line_repair else []
    search = Mock(return_value=[
        {'id': 10, 'type_work': {'work_name': 'Заявка на сервисное обслуживание'}},
        *[{'id': remote_id, 'type_work': {'work_name': 'Заявка на ремонт'}} for remote_id in repair_ids],
        *line_requests,
    ])
    monkeypatch.setattr(jobs,'find_open_main_tasks',search)
    flow=Mock();monkeypatch.setattr(jobs,'RejectionFlow',flow)
    monkeypatch.setattr(jobs,'read_children',lambda probe: ({'id':11},[{'id':21,'title':'Сервисная задача','phase':'Назначено.'}]))
    m.incontrol_integration.rejections.slots.acquire();m.incontrol_integration.rejections.worker(row.id,'prepare',None)
    m.db.session.expire_all();current=m.db.session.get(m.incontrol_integration.rejections.model,row.id)
    search.assert_called_once_with(client,t.board_number,t.park)
    assert t.status=='in_repair'
    expected_ids = repair_ids + ([13] if line_repair else [])
    assert current.state == ('choose' if expected_ids else 'no_remote')
    assert current.remote_id is None
    assert [x['id'] for x in m.incontrol_integration.rejections.unpack(current)['candidates']] == expected_ids
    flow.assert_not_called()


@pytest.mark.parametrize(('extra_type', 'expected'), [
    (None, 'plan'), ('Заявка на ремонт', 'plan'), ('Заявка на ремонт с линии', 'plan'),
    ('Заявка на сервисное обслуживание', 'choose'), ('old-service', 'plan'),
])
def test_planned_service_opens_unique_service_request_without_selection(rejection_page, monkeypatch, extra_type, expected):
    import incontrol as jobs
    mod, _, task, _, _ = rejection_page
    task.incontrol_task_id = None
    task.id_to = '5228'
    task.description = 'ТО1 75000'
    mod.db.session.commit()
    row = start(rejection_page)
    client = Mock(_refresh_token=None)
    client.session.headers = {'Authorization': 'JWT test-access'}
    monkeypatch.setattr(mod.incontrol_integration.rejections, 'personal_client', lambda _: client)
    from incontrol import MOSCOW_TZ
    created = MOSCOW_TZ.localize(task.created_at).timestamp()
    found = [{'id': 21711653, 'type_work': {'work_name': 'Заявка на сервисное обслуживание'}, 'creation_date': created}]
    if extra_type == 'old-service':
        found.append({'id': 20794977, 'type_work': {'work_name': 'Заявка на сервисное обслуживание'},
                      'creation_date': created - 60 * 86400})
    elif extra_type:
        found.append({'id': 21711654, 'type_work': {'work_name': extra_type}, 'creation_date': created})
    monkeypatch.setattr(jobs, 'find_open_main_tasks', lambda *_: found)
    flow = Mock()
    monkeypatch.setattr(jobs, 'RejectionFlow', flow)
    children = [{'id': 21, 'title': 'ТО-1 НЕФАЗ 5299', 'phase': 'Принято.'}]
    read_children = Mock(return_value=(found[0], children))
    monkeypatch.setattr(jobs, 'read_children', read_children)
    run_id = row.id
    mod.incontrol_integration.rejections.slots.acquire()
    mod.incontrol_integration.rejections.worker(run_id, 'inspect', None)
    mod.db.session.expire_all()
    saved = mod.db.session.get(mod.incontrol_integration.rejections.model, run_id)
    assert saved.state == expected
    assert saved.remote_id is None and task.incontrol_task_id is None
    flow.return_value.advance.assert_not_called()
    if expected == 'plan':
        payload = mod.incontrol_integration.rejections.unpack(saved)
        assert payload['remote_id'] == 21711653 and payload['child_plan'] == children
        read_children.assert_called_once()
    else:
        read_children.assert_not_called()


@pytest.mark.parametrize('has_current',[False,True])
def test_worker_keeps_latest_personal_session_and_uses_job_only_as_fallback(rejection_page,monkeypatch,has_current):
    import time
    import incontrol as jobs
    from incontrol import IncontrolClient
    from test_incontrol_session import token
    m,c,t,u,csrf=rejection_page
    t.incontrol_task_id=None;m.db.session.commit()
    row=start(rejection_page)
    old={'access':token(time.time()+600),'refresh':'old-refresh','cookies':[]}
    current={'access':token(time.time()+900),'refresh':'current-refresh','cookies':[]}
    p=m.incontrol_integration.rejections.unpack(row);p['auth']=old
    row.payload_encrypted=m.incontrol_integration.rejections.pack(p);m.db.session.commit()
    client=IncontrolClient('isolated-user','isolated-password',interactive=True)
    if has_current:client._apply_tokens(current)
    monkeypatch.setattr(m.incontrol_integration.rejections,'personal_client',lambda uid:client)
    monkeypatch.setattr(jobs,'find_open_main_tasks',Mock(return_value=[]))
    m.incontrol_integration.rejections.slots.acquire();m.incontrol_integration.rejections.worker(row.id,'prepare',None)
    m.db.session.expire_all();saved=m.db.session.get(m.incontrol_integration.rejections.model,row.id)
    assert saved.state=='no_remote'
    auth=m.incontrol_integration.rejections.unpack(saved)['auth']
    expected=current if has_current else old
    assert auth['access']==expected['access'] and auth['refresh']==expected['refresh']

@pytest.mark.parametrize('phase,stage,found,expected',[
    ('Принято.','in_work',[{'id':11}],'plan'),
    ('Принято.','denied',[{'id':11}],'plan'),
    ('Выполнено.','completed',[{'id':11}],'plan'),
    ('Отклонено.','denied',[],'plan'),
])
@pytest.mark.parametrize('work_name', ['Заявка на ремонт', 'Заявка на ремонт с линии'])
def test_missing_bound_request_is_checked_directly_before_replacement(rejection_page,monkeypatch,phase,stage,found,expected,work_name):
    import incontrol as jobs
    m,c,t,u,token=rejection_page
    row=start(rejection_page)
    client=Mock();client._refresh_token=None;client.session.headers={'Authorization':'JWT test-access'}
    monkeypatch.setattr(m.incontrol_integration.rejections,'personal_client',lambda uid:client)
    monkeypatch.setattr(jobs,'find_open_main_tasks',lambda *args:list(found))
    flow=Mock();flow.return_value.task.return_value={'id':10,'phase':{'phase_name':phase},'stage':stage,'type_work':{'work_name':work_name}}
    monkeypatch.setattr(jobs,'RejectionFlow',flow)
    monkeypatch.setattr(jobs,'read_children',lambda probe: ({'id':10},[{'id':21,'title':'Проверка','phase':'Назначено.'}]))
    m.incontrol_integration.rejections.slots.acquire();m.incontrol_integration.rejections.worker(row.id,'inspect',None)
    m.db.session.expire_all();current=m.db.session.get(m.incontrol_integration.rejections.model,row.id)
    assert current.state==expected
    flow.return_value.task.assert_called_once_with(10)
    payload=m.incontrol_integration.rejections.unpack(current)
    assert 'ignored_hint_id' not in payload
    if stage in ('denied','completed'):
        assert payload['no_remote'] and payload['remote_closed']==10
        assert payload['child_plan']==[]
        assert payload.get('remote_id') is None
    else:
        assert not payload.get('no_remote')
        assert payload['remote_id']==10
    assert m.db.session.get(m.Task,t.id).status=='in_repair'


def test_already_closed_bound_request_can_be_closed_locally_without_touching_new_request(rejection_page,monkeypatch):
    import incontrol as jobs
    m,c,t,u,token=rejection_page
    row=start(rejection_page)
    client=Mock();client._refresh_token=None;client.session.headers={'Authorization':'JWT test-access'}
    monkeypatch.setattr(m.incontrol_integration.rejections,'personal_client',lambda uid:client)
    monkeypatch.setattr(jobs,'find_open_main_tasks',lambda *args:[{'id':11}])
    flow=Mock();flow.return_value.task.return_value={'id':10,'phase':{'phase_name':'Принято.'},'stage':'denied','type_work':{'work_name':'Заявка на ремонт'}}
    monkeypatch.setattr(jobs,'RejectionFlow',flow)
    m.incontrol_integration.rejections.slots.acquire();m.incontrol_integration.rejections.worker(row.id,'prepare',None)
    m.db.session.expire_all()
    row=m.db.session.get(m.incontrol_integration.rejections.model,row.id)
    assert row.state=='no_remote'
    flow.return_value.advance.assert_not_called()
    response=c.post(f'/complete_task/{t.id}',data={'action':'reject','completed_work':'Борт на линии','incontrol_rejection_run':row.id},headers={'X-CSRFToken':token})
    assert response.status_code==302
    m.db.session.expire_all();task=m.db.session.get(m.Task,t.id)
    assert task.status=='completed' and task.incontrol_task_id==10
    assert task.completed_work=='Борт на линии'


@pytest.mark.parametrize('remote_open', [False, True])
@pytest.mark.parametrize('wrong_type', [False, True])
@pytest.mark.parametrize('previous_state', ['error', 'done'])
def test_closed_remote_plan_releases_failed_process_from_another_user(
    rejection_page, monkeypatch, remote_open, wrong_type, previous_state,
):
    import incontrol as jobs

    mod, client, task, user, csrf = rejection_page
    integration = mod.incontrol_integration.rejections
    old_user = mod.User(username='earlier-receiver', password='unused', allowed_parks=['14 парк'])
    mod.db.session.add(old_user)
    mod.db.session.flush()
    fingerprint = integration.checks.fingerprint(task)
    failed = integration.model(
        id='failed-other-user', task_id=task.id, user_id=old_user.id,
        remote_id=10, state=previous_state, updated_at=utcnow(),
        payload_encrypted=integration.pack({'started': True, 'remote_id': 10, 'fingerprint': fingerprint}),
    )
    draft = integration.model(
        id='current-user-draft', task_id=task.id, user_id=user.id,
        state='plan', updated_at=utcnow(),
        payload_encrypted=integration.pack({
            'planning': True, 'remote_closed': 10, 'no_remote': True,
            'child_plan': [], 'fingerprint': fingerprint,
        }),
    )
    mod.db.session.add_all([failed, draft])
    mod.db.session.commit()

    path = f'/complete_task/{task.id}'
    work = {'action': 'reject', 'main_outcome': 'reject', 'completed_work': 'Борт на линии'}
    headers = {'Accept': 'application/json', 'X-CSRFToken': csrf}
    response = client.post(path, data=work, headers=headers)
    assert response.json['run_id'] == draft.id
    assert failed.state == 'superseded' and failed.remote_id is None

    personal = Mock()
    personal._refresh_token = None
    personal.session.headers = {'Authorization': 'JWT test-access'}
    monkeypatch.setattr(integration, 'personal_client', lambda _: personal)
    search = Mock(return_value=[])
    monkeypatch.setattr(jobs, 'find_open_main_tasks', search)
    flow = Mock()
    flow.return_value.task.return_value = {
        'id': 10, 'phase': {'phase_name': 'Принято.' if remote_open else 'Выполнено.'},
        'stage': 'assigned' if remote_open else 'completed',
        'type_work': {'work_name': 'Заявка на сервисное обслуживание' if wrong_type else 'Заявка на ремонт'},
    }
    monkeypatch.setattr(jobs, 'RejectionFlow', flow)
    drive = Mock()
    monkeypatch.setattr(jobs, 'drive_flow', drive)
    integration.slots.acquire()
    integration.worker(draft.id, 'prepare', None)
    mod.db.session.expire_all()

    if wrong_type:
        search.assert_called_once_with(personal, task.board_number, task.park)
    else:
        search.assert_not_called()
    flow.return_value.task.assert_called_once_with(10)
    drive.assert_not_called()
    if remote_open and not wrong_type:
        assert draft.state == 'error'
        assert task.status == 'in_repair'
    else:
        assert draft.state == 'no_remote'
        final = client.post(path, data={**work, 'incontrol_rejection_run': draft.id}, headers=headers)
        assert final.status_code == 302
        assert task.status == 'completed'
        assert task.incontrol_task_id == (None if wrong_type else 10)


@pytest.mark.parametrize(('minutes_ago', 'planned_id', 'can_continue'), [
    (4, 10, False), (20, 11, False), (20, 10, True),
])
def test_stale_signature_allows_another_user_with_matching_plan(
    rejection_page, minutes_ago, planned_id, can_continue,
):
    from incontrol import CLOSURE_LOOKUP_SCOPE

    mod, client, task, user, csrf = rejection_page
    integration = mod.incontrol_integration.rejections
    previous_user = mod.User(username='earlier-receiver', password='unused', allowed_parks=['14 парк'])
    mod.db.session.add(previous_user)
    mod.db.session.flush()
    waiting = integration.model(
        id='waiting-for-code', task_id=task.id, user_id=previous_user.id, remote_id=10, state='code',
        updated_at=utcnow() - timedelta(minutes=minutes_ago),
        payload_encrypted=integration.pack({'started': True, 'remote_id': 10, 'auth': {'access': 'previous-session'}}),
    )
    draft = integration.model(
        id='own-plan', task_id=task.id, user_id=user.id, state='plan', updated_at=utcnow(),
        payload_encrypted=integration.pack({
            'planning': True, 'remote_id': planned_id, 'lookup_scope': CLOSURE_LOOKUP_SCOPE,
            'fingerprint': integration.checks.fingerprint(task),
        }),
    )
    mod.db.session.add_all([waiting, draft])
    mod.db.session.commit()

    path = f'/complete_task/{task.id}'
    work = {
        'completed_work': 'Диагностика выполнена',
        'mileage': '100',
        'work_in': (incontrol_now() - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M'),
    }
    assert client.get(path + '/closure-state').json['waiting'] is not can_continue
    response = client.post(path, data=work, headers={'Accept': 'application/json', 'X-CSRFToken': csrf})
    assert response.status_code == 202
    assert task.status == 'in_repair' and task.incontrol_task_id == 10
    if can_continue:
        assert response.json['run_id'] == draft.id
        assert waiting.state == 'superseded' and waiting.remote_id is None
        payload = integration.unpack(draft)
        assert payload['takeover_remote_id'] == 10
        assert 'auth' not in payload and not payload.get('started')
    else:
        assert response.json['wait_url'] == path + '/closure-state'
        assert waiting.state == 'code' and waiting.remote_id == 10


@pytest.mark.parametrize('outcome',['ready','blocked','unavailable'])
@pytest.mark.parametrize('action',['','reject'])
def test_no_personal_credentials_uses_shared_readonly_check(rejection_page,monkeypatch,outcome,action):
    from datetime import timedelta
    m,c,t,u,csrf=rejection_page
    monkeypatch.setitem(m.application.extensions['incontrol_accounts'],'has_credentials',lambda uid:False)
    monkeypatch.setattr(m.completion_checks,'enabled',lambda:True)
    monkeypatch.setattr(m.completion_checks,'_submit',lambda check_id:True)
    shared=Mock(return_value='Заявка на ремонт' if outcome=='blocked' else None)
    if outcome=='unavailable':shared.side_effect=TimeoutError()
    monkeypatch.setattr(m.completion_checks,'check_board',shared)
    personal=Mock(side_effect=AssertionError('Personal API must not be used'))
    monkeypatch.setattr(m.incontrol_integration.rejections,'personal_client',personal)
    html=c.get(f'/complete_task/{t.id}').text
    assert 'new (CompletionCheckController)' in html
    data={'completed_work':'Диагностика выполнена','action':action,'mileage':'100',
          'work_in':(incontrol_now()-timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M')}
    c.post(f'/complete_task/{t.id}',data=data,headers={'X-CSRFToken':csrf})
    assert t.status=='in_repair'
    response=c.post(f'/complete_task/{t.id}/incontrol-check',headers={'X-CSRFToken':csrf})
    assert response.status_code==202
    check_id=response.json['check_id']
    m.completion_checks._run(check_id)
    m.db.session.expire_all()
    check=m.db.session.get(m.completion_checks.model,check_id)
    assert check.state==outcome
    if outcome=='blocked':assert 'в InControl ещё открыта' in check.message
    c.post(f'/complete_task/{t.id}',data={**data,'completion_check_id':check_id},headers={'X-CSRFToken':csrf})
    m.db.session.expire_all()
    assert m.db.session.get(m.Task,t.id).status==('completed' if outcome=='ready' else 'in_repair')
    personal.assert_not_called()
    assert m.incontrol_integration.rejections.model.query.count()==0
