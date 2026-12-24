from unittest.mock import Mock
import pytest
from incontrol import find_open_main_tasks, IncontrolError, RejectionError


def item(tid=10,board='164466',work='Заявка на ремонт',phase='Принято.',org=1059):
    return {'id':tid,'stage':'in_work','phase':{'phase_name':phase},'type_work':{'work_name':work},'organization_performer':{'id':org},
            'serviced_object':{'additional_fields':[{'field_name':'Бортовой номер','value':board}]}}


def test_lookup_checks_all_pages_exact_board_and_main_work_type():
    client=Mock()
    client._get.side_effect=[{'results':[item(1,'1644660'),item(2,work='Тормоза')],'next':'page=2'}, {'results':[item(3),item(3)],'next':None}]
    result=find_open_main_tasks(client,'164466','1 парк')
    assert [r['id'] for r in result]==[3]
    assert client._get.call_count==2
    assert client._get.call_args.args[2]==1059
    assert ('page',2) in client._get.call_args.args[1]


def test_no_open_requests_requires_complete_successful_search():
    client=Mock()
    client._get.return_value={'results':[item(phase='Выполнено.')],'next':None}
    assert find_open_main_tasks(client,'164466','1 парк')==[]
    client._get.side_effect=TimeoutError()
    with pytest.raises(TimeoutError):find_open_main_tasks(client,'164466','1 парк')


@pytest.mark.parametrize('bad',[{}, {'results':None}, {'results':[None]}, {'results':[item(org=1069)]}])
def test_bad_responses_do_not_mean_no_request(bad):
    client=Mock();client._get.return_value=bad
    with pytest.raises(RejectionError):find_open_main_tasks(client,'164466','1 парк')


def test_lookup_includes_service_and_repair_regardless_of_old_service_hint():
    client=Mock();client._get.return_value={'results':[item(),item(11,work='Заявка на сервисное обслуживание')],'next':None}
    for hint in (True, False, None):
        assert [x['id'] for x in find_open_main_tasks(client,'164466','1 парк',hint)]==[10,11]


def test_maintenance_lookup_excludes_previous_service_period():
    from datetime import datetime
    from types import SimpleNamespace
    from incontrol import SERVICE_WORK_NAME, find_matching_main_tasks, maintenance_not_before, MOSCOW_TZ

    task = SimpleNamespace(created_at=datetime(2026, 12, 21, 8))
    not_before = maintenance_not_before(task)
    old = item(20794977, work=SERVICE_WORK_NAME)
    old['creation_date'] = MOSCOW_TZ.localize(datetime(2026, 10, 17)).timestamp()
    recent = item(20, work=SERVICE_WORK_NAME)
    recent['creation_date'] = MOSCOW_TZ.localize(datetime(2026, 12, 20)).timestamp()
    client = Mock()
    client._get.return_value = {'results': [old], 'next': None}
    assert find_matching_main_tasks(client, '164466', '1 парк', SERVICE_WORK_NAME, not_before) == []
    client._get.return_value = {'results': [old, recent], 'next': None}
    assert find_matching_main_tasks(client, '164466', '1 парк', SERVICE_WORK_NAME, not_before) == [recent]


def test_lookup_restarts_after_phantom_page_and_discards_partial_results():
    client = Mock()
    client._get.side_effect = [
        {'results': [item(1)] * 100, 'next': 'page=2'},
        {'results': [item(2)] * 100, 'next': 'page=3'},
        IncontrolError('Not found', 404),
        {'results': [item(2)] * 99, 'next': 'page=2'},
        {'results': [item(2)] * 99, 'next': 'page=3'},
        {'results': [item(2), item(3)], 'next': None},
    ]
    result = find_open_main_tasks(client, '164466', '1 парк')
    assert [r['id'] for r in result] == [2, 3]
    params = [dict(call.args[1]) for call in client._get.call_args_list]
    assert [(p['per_page'], p['page']) for p in params] == [
        (100, 1), (100, 2), (100, 3), (99, 1), (99, 2), (99, 3),
    ]


@pytest.mark.parametrize('statuses', [[404], [200, 403], [200, 404, 200, 404]])
def test_lookup_propagates_first_page_errors_other_failures_and_repeated_404(statuses):
    client = Mock()
    client._get.side_effect = [
        {'results': [item()], 'next': 'page=2'} if status == 200 else IncontrolError('error', status)
        for status in statuses
    ]
    with pytest.raises(IncontrolError) as error:
        find_open_main_tasks(client, '164466', '1 парк')
    assert error.value.status_code == statuses[-1]
    assert client._get.call_count == len(statuses)
