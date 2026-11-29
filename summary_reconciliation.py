"""Сверка открытых ремонтов из сводки Мосгортранса."""

import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO
from time import monotonic
from zipfile import BadZipFile, ZipFile

from flask import abort, render_template, request, session
from flask_login import login_required
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from incontrol import (
    ALLOWED_WORK_NAMES, IncontrolError, board_of, format_child_description, linked_task_ids, park_to_org,
)
from task_import_matching import covers_repair_defects
from yandex_mail import MOSCOW, InvalidRequest, MailError, ReplyPassExpired, read_repair_message


MAX_UPLOAD = 4 * 1024 * 1024
MAX_UNPACKED = 24 * 1024 * 1024
MAX_ROWS = 3000
HISTORY_DAYS = 7


def read_summary(upload):
    """Прочитать время B4, борт A и перечень неисправностей D."""
    payload = upload.read(MAX_UPLOAD + 1)
    if len(payload) > MAX_UPLOAD:
        raise ValueError('Размер файла превышает 4 МБ.')
    try:
        with ZipFile(BytesIO(payload)) as archive:
            if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED:
                raise ValueError('Сводка слишком большая для проверки.')
        workbook = load_workbook(BytesIO(payload), read_only=True, data_only=True, keep_links=False)
        try:
            sheet = workbook['TDSheet'] if 'TDSheet' in workbook.sheetnames else workbook.active
            cutoff = sheet['B4'].value
            if isinstance(cutoff, str):
                for pattern in ('%d.%m.%Y %H:%M:%S', '%d.%m.%Y %H:%M'):
                    try:
                        cutoff = datetime.strptime(cutoff.strip(), pattern)
                        break
                    except ValueError:
                        continue
            if not isinstance(cutoff, datetime):
                raise ValueError('В ячейке B4 должна быть дата и время сводки.')
            if cutoff > datetime.now(MOSCOW).replace(tzinfo=None):
                raise ValueError('Дата сводки в B4 ещё не наступила.')
            if (sheet.max_row or 0) > MAX_ROWS:
                raise ValueError('Сводка содержит больше 3000 строк.')
            rows = []
            for values in sheet.iter_rows(min_row=5, max_col=4, max_row=sheet.max_row or MAX_ROWS,
                                          values_only=True):
                board = str(values[0] or '').strip().removesuffix('.0')
                description = str(values[3] or '').strip()
                if re.fullmatch(r'[0-9]{6}', board) and description:
                    rows.append((board, description))
        finally:
            workbook.close()
    except (BadZipFile, InvalidFileException, KeyError, OSError, SyntaxError) as exc:
        raise ValueError('Не удалось прочитать книгу Excel. Загрузите файл .xlsx.') from exc
    if not rows:
        raise ValueError('В колонках A и D нет бортов с описаниями неисправностей.')
    return cutoff, list(dict.fromkeys(rows))


def non_tire_defects(description):
    """Оставить неисправности, за которые отвечает ремонтная служба."""
    parts = (part.strip() for part in re.split(r'[;\r\n]+', description))
    return '; '.join(part for part in parts if part and not re.match(r'автошины\s*:', part, re.IGNORECASE))


def stamp(value):
    """Показать московское время отписки в формате отчёта."""
    return value.strftime('%d.%m.%Y в %H-%M')


def database_evidence(db, task_model, mail_model, run_model, park, boards, cutoff):
    """Загрузить известные заявки и подтверждённые закрытия одним запросом на источник."""
    tasks = task_model
    def relevant(query):
        return query.filter(tasks.park == park, tasks.board_number.in_(boards), tasks.created_at <= cutoff)

    history = defaultdict(list)
    locally_completed = defaultdict(list)
    for board, description, completed_at, status in relevant(
        db.session.query(tasks.board_number, tasks.description, tasks.completed_at, tasks.status)
    ):
        if status != 'completed' or not completed_at or completed_at > cutoff:
            history[board].append(description)
        else:
            locally_completed[board].append((description, completed_at))

    mail = defaultdict(list)
    cutoff_utc = cutoff.replace(tzinfo=MOSCOW).astimezone(timezone.utc).replace(tzinfo=None)
    for board, description, received, revised, sent in relevant(db.session.query(
        tasks.board_number, tasks.description, mail_model.received_at, mail_model.revision_received_at,
        mail_model.reply_sent_at,
    ).join(mail_model, mail_model.task_id == tasks.id)).filter(
        mail_model.park == park, mail_model.board_number == tasks.board_number,
        mail_model.reply_state.in_(('sent', 'answered', 'sent_copy', 'sent_mark')),
        mail_model.reply_sent_at <= cutoff_utc,
    ):
        received = revised or received
        sent = sent.replace(tzinfo=timezone.utc).astimezone(MOSCOW).replace(tzinfo=None)
        if received <= sent:
            mail[board].append((received, description, sent))

    remote = defaultdict(list)
    for board, description, created_at, remote_id, run_id in relevant(db.session.query(
        tasks.board_number, tasks.description, tasks.created_at, tasks.incontrol_task_id, run_model.remote_id,
    ).outerjoin(run_model, (run_model.task_id == tasks.id) & (run_model.state == 'consumed'))).filter(
        tasks.incontrol_task_id.is_not(None) | run_model.remote_id.is_not(None),
    ):
        remote[board].append((description, remote_id or run_id, created_at))
    db.session.remove()
    return history, mail, remote, locally_completed


def reconcile_mail(integration, park, cutoff, pending, indexed, locally_completed):
    """Сверить письма с новейшей подходящей заявкой и датой ответа."""
    folder = integration.folders().get(park)
    if not folder or not integration.enabled():
        return {}, 'Почта для выбранного парка отключена.'
    evidence = {}
    for board, defects in pending:
        matches = [(received, sent) for received, description, sent in indexed[board]
                   if covers_repair_defects(description, defects)]
        if matches:
            evidence[board, defects] = max(matches)
    warning = None
    try:
        address, auth = integration._auth_settings()
        with integration._mailbox(address, auth) as mail:
            mail.reply_deadline = monotonic() + 40
            recent = cutoff - timedelta(days=2)
            priority = list(dict.fromkeys(
                row[0] for row in pending if any(
                    completed_at >= recent and covers_repair_defects(description, row[1])
                    for description, completed_at in locally_completed[row[0]]
                )
            ))[:3]
            passes = [(recent, cutoff, {board}) for board in priority]
            passes.extend(((recent, cutoff, None), (cutoff - timedelta(days=HISTORY_DAYS), recent, None)))
            for start, end, targeted in passes:
                boards = {board for board, _ in pending}
                if not boards:
                    break
                if targeted is not None:
                    boards &= targeted
                    if not boards:
                        continue
                originals = defaultdict(list)
                replies = {}
                for message, parents in mail.reconciliation_incoming(folder, start, end, boards, by_subject=targeted is not None):
                    received = message.received_at.replace(tzinfo=None)
                    if parents:
                        for parent in parents:
                            replies[parent] = max(received, replies.get(parent, received))
                    else:
                        originals[message.board_number].append(message)
                matched = {}
                parsed = {}
                for row in pending:
                    board, defects = row
                    for message in sorted(originals[board], key=lambda item: item.received_at, reverse=True):
                        received = message.received_at.replace(tzinfo=None)
                        if row in evidence and received <= evidence[row][0]:
                            break
                        if message.uid not in parsed:
                            try:
                                parsed[message.uid] = read_repair_message(mail.download(folder, message), message).description
                            except InvalidRequest:
                                parsed[message.uid] = ''
                        if covers_repair_defects(parsed[message.uid], defects):
                            matched[row] = message
                            sent = replies.get(message.message_id)
                            if sent and sent >= received:
                                evidence[row] = received, sent
                            else:
                                evidence.pop(row, None)
                            break
                needs_sent = {row: message for row, message in matched.items() if row not in evidence}
                if needs_sent:
                    sent_replies, _ = mail.reconciliation_sent(
                        start, cutoff, {row[0] for row in needs_sent}, by_subject=targeted is not None,
                    )
                    for row, message in needs_sent.items():
                        received = message.received_at.replace(tzinfo=None)
                        sent = sent_replies.get(message.message_id)
                        if sent and sent >= received:
                            evidence[row] = received, sent
                pending = [row for row in pending if row not in matched]
    except (MailError, ReplyPassExpired, OSError) as exc:
        integration.app.logger.info('summary-reconciliation mail: %s', str(exc) if isinstance(exc, MailError) else type(exc).__name__)
        warning = 'Яндекс Почта проверена частично. В результате только подтверждённые ответы.'
    return {row: f'отписан в почте {stamp(sent)}' for row, (_, sent) in evidence.items()}, warning


def reconcile_incontrol(integration, park, cutoff, pending, candidates):
    """Найти заявки и сверить этап по истории на момент B4."""
    if not pending:
        return {}, None
    org = park_to_org(park)
    if not org or not integration.enabled:
        return {}, 'Проверка InControl для выбранного парка недоступна.'
    boards = {row[0] for row in pending}
    matches = {row: {remote_id: created_at for description, remote_id, created_at in candidates[row[0]]
                     if covers_repair_defects(description, row[1])} for row in pending}
    client = integration._make_incontrol_client(timeout=7, interactive=True)
    answers = {}
    incomplete = False
    try:
        client.authenticate()
        checked = {}
        def check_phase(row, remote_id):
            if remote_id not in checked:
                checked[remote_id] = client.phase_at(remote_id, org, cutoff)
            phase, when = checked[remote_id]
            if phase in ('выполнено', 'отклонено'):
                answers[row] = f'InControl №{remote_id} {phase} {stamp(when)}'

        for row, known in matches.items():
            if known:
                check_phase(row, max(known, key=known.get))

        start_epoch = (cutoff - timedelta(days=HISTORY_DAYS)).replace(tzinfo=MOSCOW).timestamp()
        cutoff_epoch = cutoff.replace(tzinfo=MOSCOW).timestamp()
        recent = {}
        for page in range(1, 5):
            data = client._get('/tasks/', [('ordering', '-creation_date'), ('per_page', 100), ('page', page)], org)
            rows = data['results']
            recent.update((str(item['id']), item) for item in rows if board_of(item) in boards)
            if not data.get('next') or (rows and rows[-1].get('creation_date', 0) < start_epoch):
                break
        else:
            incomplete = True
        for key, item in recent.items():
            board = board_of(item)
            if ((item.get('type_work') or {}).get('work_name') not in ALLOWED_WORK_NAMES
                    or (item.get('organization_performer') or {}).get('id') != org
                    or not start_epoch <= item['creation_date'] <= cutoff_epoch):
                continue
            children = [recent[child] for child in linked_task_ids(item) if child in recent]
            description = ' / '.join(format_child_description(child) for child in children)
            description = description or item.get('task_description') or ''
            if not description:
                continue
            for row in pending:
                if row[0] == board and covers_repair_defects(description, row[1]):
                    matches[row][int(key)] = datetime.fromtimestamp(item['creation_date'], MOSCOW).replace(tzinfo=None)
        for row, known in matches.items():
            if known:
                answers.pop(row, None)
                check_phase(row, max(known, key=known.get))
    except (IncontrolError, ValueError, KeyError, TypeError):
        incomplete = True
    finally:
        client.session.close()
    warning = 'InControl проверен частично. В результате только подтверждённые этапы.' if incomplete else None
    return answers, warning


def register_summary_reconciliation(app, db, task_model, fleet_models, mail, incontrol):
    """Добавить страницу сверки для выбранного парка."""
    @app.route('/summary-reconciliation', methods=['GET', 'POST'])
    @login_required
    def summary_reconciliation():
        """Принять книгу, проверить источники и вывести редактируемый текст."""
        park = session.get('selected_park')
        if not park or park not in session.get('available_parks', ()):
            abort(403)
        if request.method == 'GET':
            return render_template('summary_reconciliation.html', park=park)
        upload = request.files.get('summary')
        if not upload or not upload.filename.lower().endswith('.xlsx'):
            return render_template('summary_reconciliation.html', park=park, error='Выберите файл .xlsx.'), 400
        try:
            cutoff, rows = read_summary(upload)
        except ValueError as exc:
            return render_template('summary_reconciliation.html', park=park, error=str(exc)), 400

        boards = {board for board, _ in rows}
        allowed = set()
        for model in fleet_models:
            allowed.update(board for board, in db.session.query(model.bort).filter(
                model.location == park, model.bort.in_(boards),
            ))
        scoped = [(board, non_tire_defects(description)) for board, description in rows if board in allowed]
        history, indexed, candidates, locally_completed = database_evidence(
            db, task_model, mail.model, incontrol.rejections.model, park, allowed, cutoff,
        )
        pending = list(dict.fromkeys(row for row in scoped if row[1] and not any(
            covers_repair_defects(description, row[1]) for description in history[row[0]]
        )))
        repair_rows = list(dict.fromkeys(row for row in scoped if row[1]))
        with ThreadPoolExecutor(max_workers=2) as pool:
            remote_result = pool.submit(reconcile_incontrol, incontrol, park, cutoff, repair_rows, candidates)
            mail_result = pool.submit(reconcile_mail, mail, park, cutoff, pending, indexed, locally_completed) if pending else None
            mail_answers, mail_warning = mail_result.result() if mail_result else ({}, None)
            remote_answers, remote_warning = remote_result.result()
        output = []
        for row in scoped:
            board, defects = row
            reasons = [reply for reply in (mail_answers.get(row), remote_answers.get(row)) if reply]
            if not defects:
                reasons = ['шины']
            if reasons:
                output.append(f'{board} - ' + '; '.join(reasons))
        output = list(dict.fromkeys(output))
        return render_template(
            'summary_reconciliation.html', park=park, cutoff=cutoff.strftime('%d.%m.%Y %H:%M:%S'),
            result='\n'.join(output), warnings=[warning for warning in (mail_warning, remote_warning) if warning],
            total=len(scoped), found=len(output),
        )
