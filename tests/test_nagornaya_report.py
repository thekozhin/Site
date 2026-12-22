from datetime import datetime, timedelta


def test_nagornaya_morning_report(app_ctx):
    m = app_ctx
    park = 'Нагорная'
    user = m.User(username='admin', password='unused', company='Сетранс', allowed_parks=[park])
    now = datetime.now(m.pytz.timezone('Europe/Moscow'))
    end = now.replace(hour=8, minute=0, second=0, microsecond=0) + timedelta(days=int(now.hour >= 8))
    m.db.session.add_all([
        user, m.FleetSize(location='Нагорная электробусы', count=20, zone='["Нагорная"]'),
        m.Date(location='ЕТО Электробусы', park='1 парк', count=10),
    ])
    for hour, tag in [(3, 'ozch'), (7, 'in_work')]:
        m.db.session.add(m.Task(board_number='280001', park=park, status='in_repair',
                                description='Ремонт', tag=tag, created_at=end.replace(hour=hour)))
    m.db.session.commit()
    client = m.application.test_client()
    with client.session_transaction() as session:
        session.update(_user_id=str(user.id), _fresh=True, available_parks=[park], selected_park=park)

    form = client.get('/reports').text
    assert 'ЕТО Автобусы' not in form
    assert all(f'data-location="{name}"' in form for name in m.NAGORNAYA_FIELDS)
    headers = {'X-CSRFToken': client.get('/csrf-token').json['csrf_token']}
    for count in (2, 5):
        data = [dict(location=name, count=count, id=None) for name in m.NAGORNAYA_FIELDS]
        assert client.post('/update_date', json=data, headers=headers).status_code == 200
    assert m.Date.query.filter_by(park='1 парк').one().count == 10
    report = client.get('/itr_7').text
    for line in ['Заявок с 03:00 до 07:00 – 1', 'Заявок за смену пришло – 2',
                 'ТС в ремонте сейчас – 1', 'В работе сейчас – 1', 'В ожидании ЗИП – 1',
                 'ЕТО – 5 (25.0%)', 'ОЖ при ЕТО использовано – 5 л.']:
        assert line in report
    assert 'Нагорная автобусы' not in report
