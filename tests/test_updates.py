import re
from datetime import date


def test_updates_requires_login(app_ctx):
    client = app_ctx.application.test_client()
    assert client.get('/updates').status_code in (302, 401)


def test_updates_dates(app_ctx):
    client = app_ctx.application.test_client()
    user = app_ctx.User(username='reader', password='unused', company='Сетранс', allowed_parks=['14 парк'])
    app_ctx.db.session.add(user)
    app_ctx.db.session.commit()
    with client.session_transaction() as session:
        session['_user_id'] = str(user.id)
        session['available_parks'] = ['14 парк']
        session['selected_park'] = '14 парк'

    response = client.get('/updates')
    assert response.status_code == 200
    assert 'href="/updates" aria-current="page"' in response.text
    dates = [date.fromisoformat(value) for value in re.findall(r'<time datetime="([^"]+)"', response.text)]
    assert dates and dates == sorted(dates, reverse=True)
