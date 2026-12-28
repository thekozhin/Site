"""Сеть без ORM-транзакции, сохранность кеша и защита фоновых заданий."""
from datetime import datetime, timedelta

from incontrol import ALL_ORGS, IncontrolClient, MOSCOW_TZ, incontrol_now
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event


@pytest.fixture
def sync(app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.incontrol_integration, 'enabled', True)
    return app_ctx


def add_task(mod, board='164076', park='14 парк', description='Ремонт', **values):
    task = mod.Task(board_number=board, park=park, description=description,
                    status='in_repair', tag='waiting', **values)
    mod.db.session.add(task)
    mod.db.session.commit()
    return task.id


def add_badge(mod, board='164076', work='Заявка на ремонт'):
    mod.db.session.add(mod.incontrol_integration.status_model(board_number=board, work_name=work,
        has_open=True, phase_name='Назначено.', checked_at=incontrol_now() - timedelta(minutes=5)))
    mod.db.session.commit()


def cached(mod):
    return {(row.board_number, row.work_name) for row in mod.incontrol_integration.status_model.query.all()}


class FakeClient:
    def __init__(self, mod, *, badges=None, applications=None, failed_orgs=(), auth_error=False):
        self.mod = mod
        self.badges = badges or {}
        self.applications = applications or {}
        self.failed_orgs = set(failed_orgs)
        self.auth_error = auth_error
        self.session = SimpleNamespace(close=Mock())
        self.details = []
        self.before_details = None
        self.before_fetch = None

    def no_orm_transaction(self):
        assert not self.mod.db.session.registry.has(), 'ORM-соединение удерживается во время сети'

    def authenticate(self):
        self.no_orm_transaction()
        if self.auth_error:
            raise RuntimeError('auth unavailable')

    def fetch_open_boards(self, org):
        self.no_orm_transaction()
        if self.before_fetch:
            self.before_fetch(org)
        if org in self.failed_orgs:
            raise RuntimeError('org unavailable')
        return self.badges.get(org, {})

    def fetch_park(self, org, auth_lock):
        with self.mod.application.app_context():
            return self.fetch_open_applications(org)

    def fetch_open_applications(self, org):
        self.no_orm_transaction()
        if org in self.failed_orgs:
            raise RuntimeError('org unavailable')
        return self.applications.get(org, [])

    def get_task_by_id(self, task_id, org):
        self.no_orm_transaction()
        self.details.append(task_id)
        if self.before_details:
            self.before_details(task_id)
        return {'phase': {'id': 2}, 'type_work': {'work_name': 'Заявка на ремонт'}}

    def build_description_from_linked(self, linked, org):
        self.no_orm_transaction()
        return 'Подтверждённое описание'


def use_client(mod, monkeypatch, **kwargs):
    client = FakeClient(mod, **kwargs)
    monkeypatch.setattr(mod.incontrol_integration, '_make_incontrol_client', lambda: client)
    return client


def incoming(task_id=123, board='164076', **values):
    return dict(task_id=task_id, board=board, org_id=1069,
                work_name='Заявка на ремонт', linked_ids=[], **values)


def add_car(mod, board='164076'):
    mod.db.session.add(mod.Car(bort=board, location='14 парк', contract='216644', vin='test-vin'))
    mod.db.session.commit()


def test_cache_is_unchanged_until_network_finishes(sync, monkeypatch):
    mod = sync
    add_task(mod)
    add_badge(mod)
    client = use_client(mod, monkeypatch, badges={1069: {'164076': [
        {'work_name': 'Заявка на ремонт с линии', 'phase_name': 'Принято.'}]}})
    def inspect_cache(org):
        with mod.application.app_context():
            assert cached(mod) == {('164076', 'Заявка на ремонт')}
    client.before_fetch = inspect_cache
    result = mod.incontrol_integration.refresh_incontrol_statuses()
    assert result['ошибок'] == 0
    assert cached(mod) == {('164076', 'Заявка на ремонт с линии')}
    client.session.close.assert_called_once()


def test_partial_outage_preserves_failed_park_and_updates_other(sync, monkeypatch):
    mod = sync
    add_task(mod)
    add_badge(mod)
    add_task(mod, board='460653', park='Красная Пахра')
    add_badge(mod, board='460653')
    use_client(mod, monkeypatch, failed_orgs=[1069])
    result = mod.incontrol_integration.refresh_incontrol_statuses()
    assert result['проверено'] == 1
    assert result['пропущено'] == 1
    assert result['ошибок'] == 1
    assert cached(mod) == {('164076', 'Заявка на ремонт')}


def test_auth_failure_preserves_cache(sync, monkeypatch):
    add_task(sync)
    add_badge(sync)
    client = use_client(sync, monkeypatch, auth_error=True)
    assert sync.incontrol_integration.refresh_incontrol_statuses()['status'] == 'error'
    assert cached(sync) == {('164076', 'Заявка на ремонт')}
    client.session.close.assert_called_once()


def test_unknown_park_requires_complete_org_response(sync, monkeypatch):
    add_task(sync, park=None)
    add_badge(sync)
    use_client(sync, monkeypatch, failed_orgs=[1060])
    assert sync.incontrol_integration.refresh_incontrol_statuses()['пропущено'] == 1
    assert cached(sync) == {('164076', 'Заявка на ремонт')}


def test_empty_task_list_clears_old_cache_without_network(sync, monkeypatch):
    add_badge(sync)
    factory = Mock(side_effect=AssertionError('network not needed'))
    monkeypatch.setattr(sync.incontrol_integration, '_make_incontrol_client', factory)
    assert sync.incontrol_integration.refresh_incontrol_statuses()['проверено'] == 0
    assert cached(sync) == set()
    factory.assert_not_called()


def test_cache_uses_current_tasks_after_network(sync, monkeypatch):
    mod = sync
    task_id = add_task(mod)
    add_badge(mod)
    client = use_client(mod, monkeypatch, badges={1069: {'164076': [
        {'work_name': 'Заявка на ремонт', 'phase_name': 'Принято.'}]}})
    changed = []
    def close_during_network(org):
        if not changed:
            with mod.application.app_context():
                mod.db.session.get(mod.Task, task_id).status = 'completed'
                mod.db.session.commit()
            changed.append(True)
    client.before_fetch = close_during_network
    assert mod.incontrol_integration.refresh_incontrol_statuses()['проверено'] == 0
    assert cached(mod) == set()


def test_cache_write_failure_rolls_back_deletion(sync, monkeypatch):
    add_task(sync)
    add_badge(sync)
    use_client(sync, monkeypatch)
    original_commit = sync.db.session.commit
    def fail_commit():
        sync.db.session.flush()
        raise RuntimeError('write failed')
    monkeypatch.setattr(sync.db.session, 'commit', fail_commit)
    assert sync.incontrol_integration.refresh_incontrol_statuses()['status'] == 'error'
    monkeypatch.setattr(sync.db.session, 'commit', original_commit)
    assert cached(sync) == {('164076', 'Заявка на ремонт')}


def test_import_network_never_holds_orm_connection_and_is_idempotent(sync, monkeypatch):
    mod = sync
    add_car(mod)
    client = use_client(mod, monkeypatch, applications={1069: [incoming()]})
    first = mod.incontrol_integration.create_tasks_from_incontrol()
    assert first['created'] == 1
    task = mod.Task.query.one()
    assert task.description == 'Подтверждённое описание'
    assert task.author_open == 'InControl'
    assert task.incontrol_task_id == 123
    assert task.contract == '216644'
    second = mod.incontrol_integration.create_tasks_from_incontrol()
    assert second['created'] == 0
    assert client.details == [123]
    assert mod.Task.query.count() == 1
    assert client.session.close.call_count == 2


def test_return_comment_uses_latest_nonempty_parent_message_after_closure(monkeypatch):
    client = IncontrolClient('test', 'test')
    closed = datetime(2026, 12, 24, 12)
    cutoff = int(MOSCOW_TZ.localize(closed).timestamp())
    old = {'id': 1, 'task': 10, 'timestamp': cutoff - 1, 'comment': 'Предыдущий ремонт'}
    get = Mock(side_effect=[
        {'results': [old, dict(old, id=2, timestamp=cutoff, comment='Первое')], 'next': True},
        {'results': [
            dict(old, id=3, task={'id': 10}, timestamp=cutoff + 1, comment='  Проверить дверь  '),
            dict(old, id=4, timestamp=cutoff + 2, comment='  '),
            dict(old, id=5, timestamp=cutoff + 3, task=11),
        ], 'next': None},
        {'results': [old], 'next': None},
    ])
    monkeypatch.setattr(client, '_get', get)
    assert client.latest_return_comment(10, 1069, closed) == 'Проверить дверь'
    get.assert_called_with('/tasks/10/comments/', {'per_page': 100, 'page': 2}, 1069)
    assert client.latest_return_comment(10, 1069, closed) is None


@pytest.mark.parametrize('reason', ['stk', 'unresolved'])
@pytest.mark.parametrize('link_source', ['task', 'previous_run', 'both', 'unlinked'])
@pytest.mark.parametrize('fresh_phase', ['Новое.', 'Назначено.', 'Принято.', 'Выполнено.'])
@pytest.mark.parametrize('locally_rejected', [False, True])
def test_incontrol_return_reopens_the_same_finished_repair(
    sync, monkeypatch, reason, link_source, fresh_phase, locally_rejected,
):
    mod = sync
    monkeypatch.setenv('INCONTROL_RETURNS_ENABLED', '1')
    monkeypatch.setenv('INCONTROL_RETURN_PARKS', '14 парк')
    previous_works = 'Заменили ремень генератора'
    now = incontrol_now()
    task_id = add_task(mod, board='162850', incontrol_task_id=21774480 if link_source in ('task', 'both') else None)
    task = mod.db.session.get(mod.Task, task_id)
    task.status, task.tag = 'completed', 'success'
    task.reject = locally_rejected
    message = 'Повторно проверить механизм открывания двери'
    entry = f'СТК:{message}'
    original = {'task': None, 'previous_run': 'Местная запись', 'both': entry}.get(link_source)
    task.comment = original
    task.completed_at, task.completed_work, task.author_closed = now, previous_works, 'Мастер'
    user = mod.User(username='stk-test', password='unused', full_name='Тест')
    mod.db.session.add(user)
    mod.db.session.flush()
    run_model = mod.incontrol_integration.rejections.model
    if link_source in ('previous_run', 'both'):
        mod.db.session.add(run_model(
            id='prior-run', task_id=task_id, remote_id=21774480, user_id=user.id,
            state='consumed', updated_at=now, payload_encrypted='unused-by-import',
        ))
    mod.db.session.commit()

    label = 'Не принято СТК' if fresh_phase == 'Новое.' else 'Не пройдено СТК'
    if reason == 'unresolved':
        label = 'Неисправности не устранены'
    remote = {
        'id': 21774480, 'stage': 'in_work', 'phase': {'phase_name': 'Принято.' if fresh_phase == 'Выполнено.' else fresh_phase},
        'label': {'label_name': label},
        'type_work': {'work_name': 'Заявка на ремонт'},
        'serviced_object': {'additional_fields': [{'field_name': 'Бортовой номер', 'value': '162850'}]},
    }
    client = use_client(mod, monkeypatch)
    fetch = IncontrolClient('test', 'test')
    search_results = [
        remote,
        dict(remote, id=21774481, type_work={'work_name': 'Заявка на ремонт с линии'}),
        dict(remote, id=21774482, phase={'phase_name': 'Выполнено.'}),
    ]
    monkeypatch.setattr(fetch, '_get', Mock(return_value={'results': search_results, 'next': None}))
    applications = fetch.fetch_open_applications(1069)
    assert len(applications) == 1 and applications[0]['return_reason'] == reason
    client.applications[1069] = applications

    def fresh(remote_id, org):
        client.no_orm_transaction()
        assert (remote_id, org) == (21774480, 1069)
        return dict(remote, phase={'phase_name': fresh_phase})
    monkeypatch.setattr(client, 'get_task_by_id', fresh)

    def comment(remote_id, org, completed_at):
        client.no_orm_transaction()
        assert (remote_id, org, completed_at) == (21774480, 1069, now)
        if fresh_phase == 'Назначено.':
            raise RuntimeError('comments unavailable')
        return message if fresh_phase == 'Новое.' else None

    client.latest_return_comment = Mock(side_effect=comment)

    result = mod.incontrol_integration.create_tasks_from_incontrol()
    should_reopen = link_source != 'unlinked' and fresh_phase != 'Выполнено.'
    assert result['reopened'] == int(should_reopen)
    assert result['created'] == 0
    task = mod.db.session.get(mod.Task, task_id)
    assert mod.Task.query.count() == 1
    assert task.completed_work == previous_works
    expected = original
    if should_reopen and fresh_phase == 'Новое.' and original != entry:
        expected = f'{original}\n{entry}' if original else entry
    assert task.comment == expected
    if should_reopen:
        assert (task.status, task.tag, task.incontrol_task_id) == ('in_repair', 'in_work', 21774480)
        assert task.completed_at is None and task.author_closed is None
        assert not task.reject
        assert task.stk_returned == (reason == 'stk')
        assert task.unresolved_returned == (reason == 'unresolved')
        assert mod.db.session.get(run_model, 'prior-run') is None
        assert mod.incontrol_integration.create_tasks_from_incontrol()['reopened'] == 0
        client.latest_return_comment.assert_called_once_with(21774480, 1069, now)
    else:
        client.latest_return_comment.assert_not_called()
        assert task.status == 'completed' and not task.stk_returned and not task.unresolved_returned


@pytest.mark.parametrize(('enabled', 'parks'), [('0', '14 парк'), ('1', '1 парк'), ('1', '')])
def test_return_settings_skip_both_reasons_without_creating_duplicates(sync, monkeypatch, enabled, parks):
    monkeypatch.setenv('INCONTROL_RETURNS_ENABLED', enabled)
    monkeypatch.setenv('INCONTROL_RETURN_PARKS', parks)
    add_car(sync)
    add_car(sync, '164077')
    add_task(sync, incontrol_task_id=123)
    add_task(sync, board='164077', incontrol_task_id=124)
    for task in sync.Task.query:
        task.status = 'completed'
    sync.db.session.commit()
    client = use_client(sync, monkeypatch, applications={1069: [
        incoming(return_reason='stk'),
        incoming(124, '164077', return_reason='unresolved'),
    ]})
    result = sync.incontrol_integration.create_tasks_from_incontrol()
    assert result['created'] == result['reopened'] == 0
    assert client.details == []
    assert {task.status for task in sync.Task.query} == {'completed'}


def test_manual_task_during_fetch_blocks_duplicate_incontrol_row(sync, monkeypatch):
    mod = sync
    add_car(mod)
    client = use_client(mod, monkeypatch, applications={1069: [incoming()]})
    def create_manually(task_id):
        with mod.application.app_context():
            add_task(mod)
    client.before_details = create_manually
    assert mod.incontrol_integration.create_tasks_from_incontrol()['created'] == 0
    assert mod.Task.query.count() == 1
    assert mod.Task.query.one().incontrol_task_id is None


@pytest.mark.parametrize(('manual', 'imported', 'extra'), [
    ('Подрулевой переключатель (Электросистема), переключател паваротника тугой адометр неправильно показывает',
     'Электросистема. Подрулевой переключатель / Электросистема. Контрольные приборы',
     '\nЭлектросистема. Контрольные приборы'),
    ('Не идет зарядка (токоприемник)', 'АКБ тяговые. Не идёт зарядка', ''),
    ('Отопители кабины и салона',
     'Отопление и климатконтроль. Отопитель (печь) кабины / Отопление и климатконтроль. Отопитель (печь) салона', ''),
    ('КУП', 'Подвеска. Кран уровня пола', ''),
    ('Ошибка Limit', 'Тяговый привод. Ошибка Limit', ''),
])
def test_import_links_existing_manual_repair_and_waits_on_second_external_id(sync, monkeypatch, manual, imported, extra):
    add_car(sync)
    task_id = add_task(sync, description=manual, author_open='Приёмщик')
    created_at = sync.db.session.get(sync.Task, task_id).created_at
    client = use_client(sync, monkeypatch, applications={1069: [incoming(123), incoming(124)]})
    monkeypatch.setattr(client, 'build_description_from_linked', lambda *_: imported)

    result = sync.incontrol_integration.create_tasks_from_incontrol()
    assert (result['created'], result['linked']) == (0, 1)
    task = sync.db.session.get(sync.Task, task_id)
    assert task.incontrol_task_id == 123
    assert task.description == manual + extra
    assert (task.author_open, task.created_at) == ('Приёмщик', created_at)
    assert sync.Task.query.filter_by(incontrol_task_id=124).count() == 0
    assert sync.incontrol_integration.create_tasks_from_incontrol()['linked'] == 0


@pytest.mark.parametrize(('manual_descriptions', 'imported'), [
    (['Не работает'], 'Электросистема. Не работает'),
    (['Фара ближнего света — левая'], 'Фара ближнего света — правая'),
    (['Ошибка по АКПП'], 'АКПП, карданная передача. Стук, вибрация карданного вала, тс дергается и стучит'),
    (['Отопитель кабины'], 'Отопление и климатконтроль. Отопитель (печь) салона'),
    (['Датчик износа тормозных колодок, задняя левая'], 'Датчик износа тормозных колодок, передняя левая'),
    (['АКБ тяговые. Не идёт зарядка'], 'Идёт зарядка'),
    (['Долив охлаждающей жидкости', 'Долив охлаждающей жидкости (ДВС)'], 'Долив охлаждающей жидкости'),
])
def test_import_leaves_unclear_manual_matches_untouched(sync, monkeypatch, manual_descriptions, imported):
    add_car(sync)
    for description in manual_descriptions:
        add_task(sync, description=description, author_open='Приёмщик')
    client = use_client(sync, monkeypatch, applications={1069: [incoming()]})
    monkeypatch.setattr(client, 'build_description_from_linked', lambda *_: imported)

    result = sync.incontrol_integration.create_tasks_from_incontrol()
    assert (result['created'], result['linked']) == (0, 0)
    assert sync.Task.query.count() == len(manual_descriptions)
    assert sync.Task.query.filter_by(incontrol_task_id=123).count() == 0


def test_known_applications_are_filtered_in_batches(sync, monkeypatch):
    mod = sync
    for i in range(80):
        mod.db.session.add(mod.Task(board_number=str(100000 + i), description='Старая',
            status='completed', park='14 парк', incontrol_task_id=1000 + i))
    mod.db.session.commit()
    client = use_client(mod, monkeypatch, applications={1069: [incoming(1000+i, str(100000+i)) for i in range(80)]})
    queries = []
    def capture(conn, cursor, sql, *args):
        queries.append(sql)
    event.listen(mod.db.engine, 'before_cursor_execute', capture)
    try:
        result = mod.incontrol_integration.create_tasks_from_incontrol()
    finally:
        event.remove(mod.db.engine, 'before_cursor_execute', capture)
    assert result['created'] == 0
    assert result['skipped'] == 80
    assert len(queries) == 1  # Один пакет известных ID.
    assert client.details == []


@pytest.mark.parametrize('reply', [None, {'stage': 'completed'}, {'phase': {'id': 4}},
    {'label': {'label_name': 'Не пройдено СТК'}},
    {'type_work': {'work_name': 'Заявка на сервисное обслуживание'}}])
def test_import_rechecks_closed_or_excluded_application(sync, monkeypatch, reply):
    add_car(sync)
    client = use_client(sync, monkeypatch, applications={1069: [incoming()]})
    def get(*args):
        client.no_orm_transaction()
        return reply
    monkeypatch.setattr(client, 'get_task_by_id', get)
    assert sync.incontrol_integration.create_tasks_from_incontrol()['created'] == 0
    assert sync.Task.query.count() == 0


def test_network_failure_cannot_create_task(sync, monkeypatch):
    add_car(sync)
    client = use_client(sync, monkeypatch, applications={1069: [incoming()]})
    def fail(*args):
        client.no_orm_transaction()
        raise RuntimeError('unavailable')
    monkeypatch.setattr(client, 'get_task_by_id', fail)
    result = sync.incontrol_integration.create_tasks_from_incontrol()
    assert result['created'] == 0
    assert result['errors'] == 1
    assert sync.Task.query.count() == 0
    client.session.close.assert_called_once()


def test_second_new_task_also_fetches_without_connection(sync, monkeypatch):
    add_car(sync)
    add_car(sync, '164077')
    use_client(sync, monkeypatch, applications={1069: [incoming(), incoming(124, '164077')]})
    assert sync.incontrol_integration.create_tasks_from_incontrol()['created'] == 2
    assert sync.Task.query.count() == 2


def test_active_board_with_legacy_number_blocks_duplicate_incontrol_row(sync, monkeypatch):
    add_car(sync)
    add_task(sync, board='164076.0')
    use_client(sync, monkeypatch, applications={1069: [incoming()]})
    assert sync.incontrol_integration.create_tasks_from_incontrol()['created'] == 0
    assert sync.Task.query.count() == 1


def test_service_without_children_is_skipped(sync, monkeypatch):
    add_car(sync)
    info = incoming()
    info['work_name'] = 'Заявка на сервисное обслуживание'
    client = use_client(sync, monkeypatch, applications={1069: [info]})
    assert sync.incontrol_integration.create_tasks_from_incontrol()['created'] == 0
    assert client.details == []


def test_import_preserves_external_creation_time_and_electric_vehicle(sync, monkeypatch):
    from datetime import datetime
    mod = sync
    mod.db.session.add(mod.Elcar(bort='164076', location='14 парк', contract='МГТ0019-25', vin='electric-vin'))
    mod.db.session.commit()
    timestamp = 1794301200
    use_client(mod, monkeypatch, applications={1069: [incoming(creation_date=timestamp)]})
    assert mod.incontrol_integration.create_tasks_from_incontrol()['created'] == 1
    task = mod.Task.query.one()
    assert task.type_ts == 'Электробус'
    assert task.vin == 'electric-vin'
    assert task.created_at == datetime.fromtimestamp(timestamp, mod.tz).replace(tzinfo=None)


def test_org_failure_does_not_prevent_other_org_import(sync, monkeypatch):
    add_car(sync)
    use_client(sync, monkeypatch, failed_orgs=[1060], applications={1069: [incoming()]})
    result = sync.incontrol_integration.create_tasks_from_incontrol()
    assert result['created'] == 1
    assert result['errors'] == 1


class FakeLockConnection:
    def __init__(self, acquired=1, release_error=False, commit_error=False):
        self.acquired = acquired
        self.release_error = release_error
        self.commit_error = commit_error
        self.calls = []
        self.commits = 0
        self.invalidated = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.calls.append(('close', None))

    def execute(self, sql, parameters):
        sql = str(sql)
        self.calls.append((sql, parameters['lock_name']))
        if 'RELEASE_LOCK' in sql and self.release_error:
            raise RuntimeError('release failed')
        return SimpleNamespace(scalar=lambda: self.acquired if 'GET_LOCK' in sql else 1)

    def commit(self):
        self.commits += 1
        if self.commit_error and self.commits == 1:
            raise RuntimeError('commit failed after get_lock')

    def invalidate(self):
        self.invalidated = True


def install_lock(mod, monkeypatch, connection):
    engine = mod.db.engine
    original = engine.connect
    served = []
    def connect(*args, **kwargs):
        if not served:
            served.append(True)
            return connection
        return original(*args, **kwargs)
    monkeypatch.setattr(engine, 'connect', connect)


def test_scheduler_releases_on_same_connection_after_orm_remove(sync, monkeypatch):
    connection = FakeLockConnection()
    install_lock(sync, monkeypatch, connection)
    def job():
        sync.db.session.remove()
        add_task(sync)
        sync.db.session.remove()
        return {'status': 'ok'}
    assert sync.incontrol_integration.run_job_once('import', job) == {'status': 'ok'}
    assert connection.calls == [
        ('SELECT GET_LOCK(:lock_name, 0)', 'site_scheduler:incontrol_sync'),
        ('SELECT RELEASE_LOCK(:lock_name)', 'site_scheduler:incontrol_sync'), ('close', None)]
    assert connection.commits == 2
    assert not connection.invalidated


def test_busy_scheduler_skips_without_waiting(sync, monkeypatch):
    connection = FakeLockConnection(acquired=0)
    install_lock(sync, monkeypatch, connection)
    job = Mock(side_effect=AssertionError('must not run'))
    assert sync.incontrol_integration.run_job_once('cache', job) == {'status': 'skipped', 'reason': 'locked'}
    job.assert_not_called()
    assert len(connection.calls) == 2


def test_failed_job_releases_lock_and_does_not_commit_partial_write(sync, monkeypatch):
    connection = FakeLockConnection()
    install_lock(sync, monkeypatch, connection)
    def job():
        sync.db.session.add(sync.Task(board_number='164076', description='Не сохранять', status='in_repair'))
        sync.db.session.flush()
        raise RuntimeError('job failed')
    assert sync.incontrol_integration.run_job_once('import', job)['status'] == 'error'
    assert sync.Task.query.count() == 0
    assert 'RELEASE_LOCK' in connection.calls[1][0]


def test_release_failure_discards_connection(sync, monkeypatch):
    connection = FakeLockConnection(release_error=True)
    install_lock(sync, monkeypatch, connection)
    sync.incontrol_integration.run_job_once('cache', lambda: None)
    assert connection.invalidated


def test_acquired_lock_is_released_even_if_first_commit_fails(sync, monkeypatch):
    connection = FakeLockConnection(commit_error=True)
    install_lock(sync, monkeypatch, connection)
    assert sync.incontrol_integration.run_job_once('cache', lambda: None)['status'] == 'error'
    assert 'RELEASE_LOCK' in connection.calls[1][0]


def sync_run_times(trigger):
    current = MOSCOW_TZ.localize(datetime(2026, 12, 4, 10))
    previous = None
    times = []
    for _ in range(5):
        previous = trigger.get_next_fire_time(previous, current)
        times.append(previous.strftime('%H:%M:%S'))
        current = previous + timedelta(seconds=1)
    return times


def test_incontrol_sync_exact_times_and_common_mutex(sync, monkeypatch):
    jobs = {}
    monkeypatch.setattr(sync, 'add_scheduler_job', lambda name, fn, trigger, **options: jobs.update({name: (fn, trigger, options)}))
    monkeypatch.setattr(sync.scheduler, 'start', lambda: None)
    monkeypatch.setattr(sync, 'run_startup_report_catchups', lambda: None)
    calls = []

    def locked(name, fn, scope):
        assert (name, scope) == ('create_tasks_from_incontrol', 'incontrol_sync')
        return fn()

    integration = sync.incontrol_integration
    monkeypatch.setattr(sync, 'record_integration_sync', lambda name, result: calls.append('record'))
    monkeypatch.setattr(integration, 'run_locked_job', locked)
    monkeypatch.setattr(integration, 'create_tasks_from_incontrol', lambda **kw: calls.append('import'))
    monkeypatch.setattr(integration, 'refresh_incontrol_statuses', lambda **kw: calls.append('cache'))
    sync.start_scheduler()

    assert 'refresh_incontrol_statuses' not in jobs
    job, trigger, options = jobs['create_tasks_from_incontrol']
    assert options == {'misfire_grace_time': 1}
    assert sync_run_times(trigger) == ['10:00:00', '10:10:00', '10:20:00', '10:30:00', '10:40:00']
    for _ in range(6):
        job()
    assert calls == ['import', 'record', 'cache'] * 6


def test_shared_snapshot_imports_and_preserves_unavailable_badges(sync, monkeypatch):
    add_car(sync)
    add_task(sync, '123456', 'Красная Пахра')
    add_badge(sync, '123456')
    client = use_client(sync, monkeypatch, applications={1069: [incoming(phase_name='Новое.')]},
                        failed_orgs={1060})
    client.fetch_open_applications = Mock(wraps=client.fetch_open_applications)
    client.fetch_open_boards = Mock()
    result = sync.incontrol_integration._run_scheduled_sync(Mock())
    assert result['created'] == 1
    assert result['errors'] == 1
    assert sorted(c.args[0] for c in client.fetch_open_applications.call_args_list) == sorted(ALL_ORGS)
    client.fetch_open_boards.assert_not_called()
    client.session.close.assert_called_once()
    assert cached(sync) == {('164076', 'Заявка на ремонт'), ('123456', 'Заявка на ремонт')}


def test_badges_without_import_or_returns(sync, monkeypatch):
    monkeypatch.setenv('INCONTROL_IMPORT_PARKS', '')
    monkeypatch.setenv('INCONTROL_RETURNS_ENABLED', '0')
    add_task(sync)
    add_car(sync, '164077')
    use_client(sync, monkeypatch, applications={1069: [incoming(), incoming(124, '164077')]})
    result = sync.incontrol_integration._run_scheduled_sync(Mock())
    assert result['created'] == 0
    assert cached(sync) == {('164076', 'Заявка на ремонт')}


def test_mail_scheduler_processes_replies_import_and_index_under_one_lock(sync, monkeypatch):
    jobs = {}
    monkeypatch.setenv('YANDEX_MAIL_ENABLED', '1')
    monkeypatch.setattr(sync, 'add_scheduler_job', lambda name, fn, trigger, **options: jobs.update({name: (fn, trigger, options)}))
    monkeypatch.setattr(sync.scheduler, 'start', lambda: None)
    monkeypatch.setattr(sync, 'run_startup_report_catchups', lambda: None)
    calls = []

    def run(**options):
        calls.append(options)
        return {'created': 1} if options.get('import_only') else {'status': 'error'}

    def locked(name, fn, scope):
        assert (name, scope) == ('yandex_mail_sync', 'yandex_mail')
        return fn()

    monkeypatch.setattr(sync.yandex_requests, 'run', run)
    monkeypatch.setattr(sync, 'record_integration_sync', lambda name, result: calls.append((name, result)))
    monkeypatch.setattr(sync.yandex_requests.summary_index, 'run', lambda: calls.append('index'))
    monkeypatch.setattr(sync, 'run_locked_sync_job', locked)
    sync.start_scheduler()

    assert 'summary_mail_index' not in jobs
    job, trigger, options = jobs['yandex_mail_sync']
    assert options == {'misfire_grace_time': 1}
    assert sync_run_times(trigger) == ['10:05:00', '10:20:00', '10:35:00', '10:55:00', '11:05:00']
    assert job() == {'created': 1}
    assert calls == [{'replies_only': True}, {'import_only': True}, ('yandex_mail_sync', {'created': 1}), 'index']


def test_two_incontrol_ids_for_same_board_are_imported_after_each_other(sync, monkeypatch):
    add_car(sync)
    use_client(sync, monkeypatch, applications={1069: [incoming(123), incoming(124)]})
    assert sync.incontrol_integration.create_tasks_from_incontrol()['created'] == 1
    assert sync.incontrol_integration.create_tasks_from_incontrol()['created'] == 0
    sync.Task.query.one().status = 'completed'
    sync.db.session.commit()
    assert sync.incontrol_integration.create_tasks_from_incontrol()['created'] == 1
    assert {t.incontrol_task_id for t in sync.Task.query.all()} == {123, 124}
    assert sync.Task.query.filter_by(status='in_repair').one().incontrol_task_id == 124


def test_external_incontrol_command_and_scheduler_switch(sync, monkeypatch):
    jobs = {}
    monkeypatch.setenv('INCONTROL_SYNC_EXTERNAL', '1')
    monkeypatch.setenv('YANDEX_MAIL_ENABLED', '1')
    monkeypatch.setattr(sync, 'add_scheduler_job', lambda name, fn, trigger, **options: jobs.update({name: fn}))
    monkeypatch.setattr(sync.scheduler, 'start', lambda: None)
    monkeypatch.setattr(sync, 'run_startup_report_catchups', lambda: None)
    sync.start_scheduler()

    assert 'create_tasks_from_incontrol' not in jobs
    assert 'yandex_mail_sync' in jobs

    cycle = Mock(side_effect=[{'status': 'ok', 'errors': 0},
                              {'status': 'skipped', 'reason': 'locked'}])
    monkeypatch.setattr(sync.incontrol_integration, 'run_scheduled_sync', cycle)
    runner = sync.application.test_cli_runner()
    assert runner.invoke(args=['sync-incontrol']).exit_code == 0
    cycle.assert_called_once_with(sync.record_integration_sync)
    blocked = runner.invoke(args=['sync-incontrol'])
    assert blocked.exit_code == 1
    assert 'locked' in blocked.output


@pytest.mark.parametrize('park, org', [('Нагатино', 1064), ('Нагорная', 1065)])
def test_station_import_and_closure(sync, monkeypatch, park, org):
    from incontrol import IncontrolRejections, park_to_org

    monkeypatch.setenv('INCONTROL_IMPORT_PARKS', f'14 парк, {park}')

    sync.db.session.add(sync.Car(bort='164076', location=park, contract='216644', vin='test-vin'))
    sync.db.session.commit()
    use_client(sync, monkeypatch, applications={org: [dict(incoming(), org_id=org)]})
    sync.incontrol_integration.create_tasks_from_incontrol()
    assert sync.Task.query.one().park == park
    assert park_to_org(park) == org
    monkeypatch.setenv('INCONTROL_CLOSURE_PARKS', '14 парк,Нагорная')
    assert IncontrolRejections.park_enabled(park) == (park == 'Нагорная')


def test_import_skips_new_tasks_for_return_only_park(sync, monkeypatch):
    monkeypatch.setenv('INCONTROL_IMPORT_PARKS', 'Нагорная')
    monkeypatch.setenv('INCONTROL_RETURNS_ENABLED', '1')
    monkeypatch.setenv('INCONTROL_RETURN_PARKS', '14 парк')
    add_car(sync)
    client = use_client(sync, monkeypatch, applications={1069: [incoming()]})
    client.fetch_open_applications = Mock(wraps=client.fetch_open_applications)
    result = sync.incontrol_integration.create_tasks_from_incontrol()
    assert result['status'] == 'ok'
    assert sorted(call.args[0] for call in client.fetch_open_applications.call_args_list) == [1065, 1069]
    assert sync.Task.query.count() == 0


def test_empty_import_and_returns_skip_network(sync, monkeypatch):
    monkeypatch.setenv('INCONTROL_IMPORT_PARKS', '')
    monkeypatch.setenv('INCONTROL_RETURN_PARKS', '')
    client = use_client(sync, monkeypatch)
    client.authenticate = Mock()
    assert sync.incontrol_integration.create_tasks_from_incontrol()['created'] == 0
    client.authenticate.assert_not_called()


@pytest.mark.parametrize('kind,scheduled', [('ТО-1', False), ('ТО-2', False), ('ТО-2', True), (None, False)])
def test_service_import(sync, monkeypatch, kind, scheduled):
    add_car(sync)
    info = incoming()
    info.update(work_name='Заявка на сервисное обслуживание', linked_ids=['1', '2', '3'])
    client = use_client(sync, monkeypatch, applications={1069: [info]})
    names = {123: info['work_name'], '1': 'ДОП', '2': f'{kind} Камаз6282' if kind else 'ДОП'}
    names['3'] = 'Кузовные работы'
    details = {'1': 'Проверить двери при ТО-1', '3': 'Передний бампер'}
    client.get_task_by_id = lambda key, org: {
        'type_work': {'work_name': names[key]}, 'task_description': details.get(key),
    }
    if scheduled:
        sync.db.session.add(sync.TOSchedule(date=incontrol_now().date(), day_of_week='Пн',
                                            bort=info['board'], park='14 парк', to_type=kind))
        sync.db.session.commit()
    result = sync.incontrol_integration.create_tasks_from_incontrol()
    assert result['errors'] == 0
    assert result['created'] == int(bool(kind) and not scheduled)
    if result['created']:
        task = sync.Task.query.one()
        assert (task.tag, task.incontrol_task_id) == ('to', 123)
        assert task.description.splitlines() == [
            kind, 'ДОП, Проверить двери при ТО-1', 'Кузовные работы, Передний бампер',
        ]
        assert sync.incontrol_integration.create_tasks_from_incontrol()['created'] == 0


def test_two_parallel_parks_share_one_token_renewal(sync, monkeypatch):
    import threading

    client = IncontrolClient('test', 'test')
    client._apply_tokens({'access': 'old'})
    client.authenticate = Mock()
    client._renew = Mock(side_effect=lambda: client._apply_tokens({'access': 'new'}))
    monkeypatch.setattr(sync.incontrol_integration, '_make_incontrol_client', lambda: client)
    barrier = threading.Barrier(2, timeout=3)
    lock = threading.Lock()
    sessions = []
    active = peak = 0

    def fetch(worker, org):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(active, peak)
            sessions.append(worker.session)
            first_pair = len(sessions) <= 2
            worker.session.close = Mock(wraps=worker.session.close)
        try:
            if first_pair:
                assert worker.session.headers['Authorization'] == 'JWT old'
                barrier.wait()
                worker._renew()
            assert worker.session.headers['Authorization'] == 'JWT new'
            return []
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(IncontrolClient, 'fetch_open_applications', fetch)
    result = sync.incontrol_integration._run_scheduled_sync(Mock())
    assert result['errors'] == 0
    assert peak == 2
    assert len(set(sessions)) == len(ALL_ORGS)
    client._renew.assert_called_once()
    for session in sessions:
        session.close.assert_called_once()
