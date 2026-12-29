from unittest.mock import Mock

import pytest

from incontrol import ALL_ORGS, OPEN_PHASES, IncontrolClient, IncontrolError


def task(number):
    return {'id': number, 'type_work': {'work_name': 'Заявка на ремонт'},
            'serviced_object': {'additional_fields': [
                {'field_name': 'Бортовой номер', 'value': '162850'}]}}


def page(start, count, more):
    return {'results': [task(i) for i in range(start, start + count)], 'next': more}


@pytest.mark.parametrize('org', ALL_ORGS)
def test_confirm_404_for_each_park(org):
    client = IncontrolClient('test', 'test')
    client._get = Mock(side_effect=[page(1, 100, 'page=2'), IncontrolError('404', 404),
                                    page(100, 1, None)])
    assert len(client.fetch_open_applications(org)) == 100
    client._get.assert_called_with('/tasks/', [('phase', p) for p in OPEN_PHASES] +
                                   [('per_page', 99), ('page', 2)], org)


@pytest.mark.parametrize('total,probe', [(12500, (127, 99)), (9900, (102, 98))])
def test_full_boundary_with_filtered_last_record(total, probe):
    calls = []

    def fetch(path, params, org):
        n, size = dict(params)['page'], dict(params)['per_page']
        calls.append((n, size))
        start = (n - 1) * size
        if start >= total:
            raise IncontrolError('Not found', 404)
        data = page(start + 1, min(size, total - start), start + size <= total)
        data['page_size'] = len(data['results'])
        if start + size >= total:
            data['results'][-1]['stage'] = 'completed'
        return data

    client = IncontrolClient('test', 'test')
    client._get = fetch
    assert [t['task_id'] for t in client.fetch_open_applications(1069)] == list(range(1, total))
    assert calls[-2:] == [(total // 100 + 1, 100), probe]


@pytest.mark.parametrize('probe', [
    page(101, 1, None), page(100, 1, True), page(100, 0, None), page(100, 2, None),
    dict(page(100, 1, None), page_size=2),
    {'results': [task(100)]}, IncontrolError('404', 404), IncontrolError('timeout', 503),
])
def test_unconfirmed_end_never_returns_partial_list(probe):
    client = IncontrolClient('test', 'test')
    client._get = Mock(side_effect=[page(1, 100, True), IncontrolError('404', 404), probe])
    with pytest.raises(IncontrolError):
        client.fetch_open_applications(1069)


@pytest.mark.parametrize('pages', [[], [page(1, 91, True)]])
def test_first_or_short_page_does_not_trigger_probe(pages):
    client = IncontrolClient('test', 'test')
    client._get = Mock(side_effect=pages + [IncontrolError('404', 404)])
    with pytest.raises(IncontrolError):
        client.fetch_open_applications(1069)
    assert client._get.call_count == len(pages) + 1


def test_page_limit_does_not_publish_incomplete_snapshot(monkeypatch):
    monkeypatch.setattr('incontrol.MAX_PAGES', 1)
    client = IncontrolClient('test', 'test')
    client._get = Mock(return_value=page(1, 100, True))
    with pytest.raises(IncontrolError):
        client.fetch_open_applications(1069)
