"""Create Saby documents and optionally start the unsigned «На выполнение» transition."""
import os
import sqlite3
from base64 import b64encode
from contextlib import closing
from pathlib import Path

import requests
from flask import abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user
from cryptography.fernet import InvalidToken
from incontrol import credential_cipher


def personal_session():
    path = Path(current_app.instance_path) / 'saby_sessions.sqlite3'
    if not path.exists():
        return None
    with closing(sqlite3.connect(path)) as db:
        row = db.execute('SELECT encrypted FROM sessions WHERE user_id=?',
                         (current_user.get_id(),)).fetchone()
    if row:
        try:
            return credential_cipher().decrypt(row[0]).decode()
        except InvalidToken:
            return None


def save_session(identifier):
    path = Path(current_app.instance_path) / 'saby_sessions.sqlite3'
    path.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS sessions (user_id TEXT PRIMARY KEY, encrypted BLOB NOT NULL)')
        if identifier:
            encrypted = credential_cipher().encrypt(identifier.encode())
            db.execute('INSERT OR REPLACE INTO sessions VALUES (?, ?)', (current_user.get_id(), encrypted))
        else:
            db.execute('DELETE FROM sessions WHERE user_id=?', (current_user.get_id(),))


def settings():
    if request.method == 'POST':
        if request.form.get('action') == 'disconnect':
            save_session(None)
            flash('Личный сеанс удалён с этого компьютера.', 'success')
            return redirect(url_for('saby_settings'))
        login = request.form.get('saby_login', '').strip()
        password = request.form.get('saby_password', '')
        account = request.form.get('account', '').strip()
        if not login or not password or len(login)>254 or len(password)>4096 or len(account)>64:
            abort(400)
        params = {'Логин': login, 'Пароль': password}
        if account:
            params['НомерАккаунта'] = account
        try:
            response = requests.post('https://online.sbis.ru/auth/service/',
                json={'jsonrpc': '2.0', 'id': 1, 'method': 'СБИС.Аутентифицировать',
                      'params': {'Параметр': params}},
                timeout=(5, 20), allow_redirects=False)
            result = response.json()
            identifier = result.get('result') if isinstance(result, dict) else None
            if response.status_code == 200 and isinstance(identifier, str) and identifier.strip() and not result.get('error'):
                save_session(identifier)
                flash('Вход в СБИС выполнен. Теперь можно создавать черновики.', 'success')
            else:
                flash('СБИС не подтвердил вход. Проверьте логин, пароль, номер аккаунта и доступ по API. '
                      'Вход с дополнительным подтверждением в этой форме не поддерживается.', 'error')
        except (requests.RequestException, ValueError):
            flash('Не удалось получить ответ СБИС. Проверьте соединение.', 'error')
        return redirect(url_for('saby_settings'))
    return render_template('saby_settings.html', connected=bool(personal_session()))


def auth_headers():
    identifier = personal_session()
    if identifier:
        return {'X-SBISSessionID': identifier}
    token = os.getenv('SABY_ACCESS_TOKEN', '').strip()
    return {'X-SBISAccessToken': token} if token else {}


def enabled():
    return bool(auth_headers())


def create_draft(repair, station, groups, files, *, execute=False):
    if not station:
        return {'message': 'Для этого парка не настроен регламент Saby.'}, 400
    headers = auth_headers()
    if not headers:
        return {'message': 'Подключите личный аккаунт СБИС в настройках.'}, 503
    order = repair.work_order.strip()
    amount = sum(row[-1] for rows in groups.values() for row in rows)
    rubles = f'{amount:.2f}'.replace('.', ',')
    comment = f'Ремонтный заказ-наряд {order} ({rubles} руб.) + акт приема-передачи ТС'
    document = {
        'Тип': 'ДокОтгрИсх',
        'Регламент': {'Название': f'Реализация Мосгортранс ({station})'},
        'НашаОрганизация': {'СвЮЛ': {'ИНН': '9709035472', 'КПП': '770801001'}},
        'Контрагент': {'СвЮЛ': {'ИНН': '7705002602', 'КПП': '770501001'}},
        'Примечание': comment,
        'Вложение': [{'Файл': {'Имя': name, 'ДвоичныеДанные': b64encode(content).decode('ascii')}}
                     for name, content in files.items()],
    }
    payload = {'jsonrpc': '2.0', 'id': 1, 'method': 'СБИС.ЗаписатьДокумент',
               'params': {'Документ': document}}
    # Reserve before POST. A lost response must not trigger a second creation.
    path = Path(current_app.instance_path) / 'saby_drafts.sqlite3'
    path.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(path)) as db:
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS drafts (station TEXT, work_order TEXT, '
                       'document_id TEXT, PRIMARY KEY(station, work_order))')
            key = (station, order.upper())
            if not db.execute('INSERT OR IGNORE INTO drafts VALUES (?, ?, NULL)', key).rowcount:
                saved = db.execute('SELECT document_id FROM drafts WHERE station=? AND work_order=?', key).fetchone()[0]
                msg = f'Документ {saved} уже создан. Проверьте его статус в СБИС.' if saved else 'Запрос уже выполнялся. Проверьте Saby перед повтором.'
                return {'message': msg}, 409
        try:
            response = requests.post('https://online.sbis.ru/service/?srv=1', json=payload,
                                     headers=headers,
                                     timeout=(5, 45), allow_redirects=False)
            if response.status_code in (401, 403):
                with db:
                    db.execute('DELETE FROM drafts WHERE station=? AND work_order=?', key)
                if response.status_code == 401 and 'X-SBISSessionID' in headers:
                    if personal_session() == headers['X-SBISSessionID']:
                        save_session(None)
                    return {'message': 'Сеанс СБИС истёк. Войдите снова в настройках.'}, 401
                return {'message': 'Saby отклонил доступ. Проверьте авторизацию и права на реализацию.'}, 403
            response.raise_for_status()
            result = response.json()
            if result.get('error'):
                with db:
                    db.execute('DELETE FROM drafts WHERE station=? AND work_order=?', key)
                return {'message': 'Saby отклонил запрос. Проверьте права, регламент и реквизиты.'}, 502
            identifier = result['result']['Идентификатор']
            if not isinstance(identifier, str) or not identifier:
                raise ValueError
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
            return {'message': 'Нет подтверждения от Saby. Проверьте список реализаций, чтобы избежать дубля.'}, 502
        with db:
            db.execute('UPDATE drafts SET document_id=? WHERE station=? AND work_order=?', (identifier, *key))
    if execute:
        return start_workflow(headers, identifier, document)
    return {'message': f'Создан черновик Saby {identifier}. {comment}'}, 201


def workflow_request(headers, method, document):
    payload = {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': {'Документ': document}}
    response = requests.post('https://online.sbis.ru/service/?srv=1', json=payload,
                             headers=headers, timeout=(5, 45), allow_redirects=False)
    response.raise_for_status()
    body = response.json()
    if body.get('error') or body['result']['Идентификатор'] != document['Идентификатор']:
        raise ValueError
    return body['result']


def existing_document(station, order):
    path = Path(current_app.instance_path) / 'saby_drafts.sqlite3'
    if not station or not order or not path.exists():
        return None
    with closing(sqlite3.connect(path)) as db:
        row = db.execute('SELECT document_id FROM drafts WHERE station=? AND work_order=?',
                         (station, order.strip().upper())).fetchone()
        return row[0] if row else None


def resume_document(repair, station, filenames, form):
    identifier = existing_document(station, repair.work_order)
    if (not identifier or form.get('document_id') != identifier or repair.sbis
            or form.get('order') != repair.work_order):
        return {'message': 'Заявка изменилась или уже отмечена. Обновите страницу.'}, 409
    headers = auth_headers()
    if not headers:
        return {'message': 'Войдите в СБИС.'}, 401
    expected = {
        'Регламент': {'Название': f'Реализация Мосгортранс ({station})'},
        'Контрагент': {'СвЮЛ': {'ИНН': '7705002602'}},
        'Вложение': [{'Файл': {'Имя': name}} for name in filenames],
    }
    return start_workflow(headers, identifier, expected, resume=form)


def start_workflow(headers, identifier, expected, resume=None):
    def stopped(reason):
        return {'document_id': identifier, 'message': f'Документ {identifier} создан. {reason}'}, 502

    reason = 'Не удалось проверить документ. Откройте его в СБИС.'
    try:
        ref = {'Идентификатор': identifier}
        doc = workflow_request(headers, 'СБИС.ПрочитатьДокумент', ref)
        number = doc.get('Номер') or identifier
        if (doc['Регламент']['Название'] != expected['Регламент']['Название']
                or doc['Контрагент']['СвЮЛ']['ИНН'] != expected['Контрагент']['СвЮЛ']['ИНН']
                or sorted(a['Файл']['Имя'] for a in doc['Вложение']) !=
                   sorted(a['Файл']['Имя'] for a in expected['Вложение'])):
            return stopped('Проверьте регламент, покупателя и вложения в СБИС.')
        choices = [(stage, action) for stage in doc.get('Этап', [])
                   for action in stage.get('Действие', [])]
        matches = [(s, a) for s, a in choices if a.get('Название') == 'На выполнение']
        editing = doc.get('Состояние', {}).get('Название') == 'Документ редактируется'
        if resume is not None and not editing:
            return stopped('Документ уже не в режиме редактирования. Проверьте его статус в СБИС.')
        if not matches and editing and len(choices) == 1:
            stage, action = choices[0]
            if stage.get('Название') == 'Отправка' and action.get('Название') == 'Согласован':
                matches = choices
        if len(matches) != 1:
            return stopped('Нет однозначного перехода. Проверьте этап в СБИС.')
        stage, action = matches[0]
        if action.get('ТребуетПодписания') != 'Нет':
            return stopped('Проверьте требование подписи в СБИС.')
        if action.get('ТребуетИсполнителя') == 'Да':
            return stopped('Выберите исполнителя в СБИС.')
        if not stage.get('Идентификатор'):
            return stopped('СБИС не вернул идентификатор этапа.')
        title = action['Название']
        if resume is not None or title != 'На выполнение':
            comment = doc.get('Примечание', '')
            if resume is not None and not comment.startswith('Ремонтный заказ-наряд ' + resume['order'].strip() + ' ('):
                return stopped('Номер заказа в СБИС не совпадает.')
            preview = {'document_id': identifier, 'stage': stage['Идентификатор'],
                       'transition': title, 'comment': comment,
                       'message': f'СБИС № {number}. {comment} Этап «{stage.get("Название", "")}». '
                                  f'Выполнить действие «{title}» с тремя уже загруженными файлами? '
                                  'Изменения в текущей форме не будут загружены.'}
            if resume is None or not resume.get('stage'):
                return preview, 200
            if any(resume.get(k) != preview[k] for k in ('stage', 'transition', 'comment')):
                return stopped('Документ изменился. Проверьте этап ещё раз.')
        transition = {'Название': title}
        if action.get('ТребуетКомментария') == 'Да':
            transition['Комментарий'] = doc.get('Примечание') or expected['Примечание']
        ref = {**ref, 'Этап': {'Идентификатор': stage['Идентификатор'], 'Действие': [transition]}}
        reason = 'СБИС не подтвердил запуск. Проверьте статус документа перед повтором.'
        workflow_request(headers, 'СБИС.ВыполнитьДействие', ref)
        return {'document_id': identifier, 'message': f'Документ № {number} передан на выполнение в СБИС.'}, 201
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        return stopped(reason)
