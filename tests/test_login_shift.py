from datetime import datetime
from zoneinfo import ZoneInfo

import pytest


def test_shift_boundary(app_ctx):
    utc = ZoneInfo('UTC')
    shift = app_ctx.login_shift
    assert shift(datetime(2026, 1, 1, 4, 59, 59, tzinfo=utc)) == '2025-12-31'
    assert shift(datetime(2026, 1, 1, 5, tzinfo=utc)) == '2026-01-01'


@pytest.mark.parametrize('username', ['worker', 'admin'])
def test_shift_change(app_ctx, monkeypatch, username):
    mod = app_ctx
    monkeypatch.setitem(mod.application.config, 'WTF_CSRF_ENABLED', False)
    user = mod.User(username=username, password='unused', full_name='Тест',
                    company='Сетранс', allowed_parks=['14 парк'])
    mod.db.session.add(user)
    mod.db.session.commit()
    monkeypatch.setattr(mod, 'verify_and_upgrade_password', lambda *args: True)
    monkeypatch.setattr(mod, 'login_shift', lambda moment: '2026-01-01')
    client = mod.application.test_client()
    client.post('/login', data={'username': username, 'password': 'test'})
    assert client.get('/login').status_code == 302
    with client.session_transaction() as sess:
        assert sess['login_shift'] == '2026-01-01'
    monkeypatch.setattr(mod, 'login_shift', lambda moment: '2026-01-02')
    client.get('/csrf-token')
    with client.session_transaction() as sess:
        assert ('_user_id' in sess) == (username == 'admin')
        assert ('selected_park' in sess) == (username == 'admin')
