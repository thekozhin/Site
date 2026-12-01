from datetime import datetime
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize('channel', ['mail', 'incontrol'])
def test_closure_and_archive_keep_the_original_mobile_note(app_ctx, monkeypatch, channel):
    mod = app_ctx
    globals_ = mod.application.jinja_env.globals
    monkeypatch.setitem(globals_, 'yandex_request_for', lambda task: (
        SimpleNamespace(ticket_number=4812) if channel == 'mail' else None
    ))
    rejections = mod.incontrol_integration.rejections
    monkeypatch.setattr(rejections, 'enabled', lambda: channel == 'incontrol')
    monkeypatch.setattr(rejections, 'park_enabled', lambda park: channel == 'incontrol')
    monkeypatch.setattr(rejections, 'has_personal_account', lambda: channel == 'incontrol')
    user = mod.User(username='repair-test', company='Сетранс', allowed_parks=['14 парк'],
                    password='unused', full_name='Приёмщик')
    task = mod.Task(board_number='164478', description='Заменить реле',
                    park='14 парк', status='in_repair', tag='success')
    task.repair_note = mod.TaskRepairNote(
        note='Реле заменено <проверено>', author='Мастер', saved_at=datetime(2026, 12, 1, 10, 42), source_tag='to',
    )
    mod.db.session.add_all([user, task])
    mod.db.session.commit()

    client = mod.application.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(user.id)
        session['_fresh'] = True
        session['available_parks'] = ['14 парк']
        session['selected_park'] = '14 парк'

    response = client.get(f'/complete_task/{task.id}')
    assert response.status_code == 200
    html = response.text
    assert 'Комментарий мастера' in html
    assert 'Реле заменено &lt;проверено&gt;' in html
    assert 'Это заявка на ТО' in html
    assert 'name="completed_work" rows="3"' in html
    assert ('Яндекс Почта · заявка №4812' in html) == (channel == 'mail')
    assert ('new (InlineIncontrolController)' in html) == (channel == 'incontrol')

    task.status = 'completed'
    task.completed_at = datetime(2026, 12, 1, 12)
    task.completed_work = 'Реле заменено. Электрика проверена.'
    mod.db.session.commit()

    html = client.get('/about').text
    assert 'Реле заменено. Электрика проверена.' in html
    assert 'Исходный комментарий мастера' in html
    assert 'Реле заменено &lt;проверено&gt;' in html
