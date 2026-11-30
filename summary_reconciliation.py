"""Сверка открытых ремонтов из сводки Мосгортранса."""

import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from flask import abort, render_template, request, session
from flask_login import login_required
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from incontrol import (
    ALLOWED_WORK_NAMES, IncontrolError, board_of, format_child_description, linked_task_ids, park_to_org,
)
from task_import_matching import covers_repair_defects
from yandex_mail import MOSCOW


MAX_UPLOAD = 4 * 1024 * 1024
MAX_UNPACKED = 24 * 1024 * 1024
MAX_ROWS = 3000
HISTORY_DAYS = 7
INCONTROL_PAGE_LIMIT = 24


def read_summary(upload):
    """Прочитать время B4, борт A, марку B и неисправности D."""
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
                brand = str(values[1] or '').casefold()
                description = str(values[3] or '').strip()
                if 'нефаз' in brand and re.fullmatch(r'[0-9]{6}', board) and description:
                    rows.append((board, description))
        finally:
            workbook.close()
    except (BadZipFile, InvalidFileException, KeyError, OSError, SyntaxError) as exc:
        raise ValueError('Не удалось прочитать книгу Excel. Загрузите файл .xlsx.') from exc
    if not rows:
        raise ValueError('В сводке нет строк с «НЕФАЗ» в колонке B, бортом в A и неисправностью в D.')
    return cutoff, list(dict.fromkeys(rows))


def without_washing(description):
    """Исключить услуги мойки, сохранив неисправности из смешанных строк."""
    parts = (part.strip() for part in re.split(r'[;\r\n]+', description))
    washing = r'(?:заявка на |углубл[её]нная )?мойк[ау](?:\s*:.*)?'
    return '; '.join(part for part in parts if part and not re.fullmatch(washing, part, re.IGNORECASE))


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
    for board, description, completed_at, status in relevant(
        db.session.query(tasks.board_number, tasks.description, tasks.completed_at, tasks.status)
    ):
        if status != 'completed' or not completed_at or completed_at > cutoff:
            history[board].append(description)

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
    for board, description, created_at, remote_id, run_id, status, completed_at, completed_work in relevant(
        db.session.query(
            tasks.board_number, tasks.description, tasks.created_at, tasks.incontrol_task_id, run_model.remote_id,
            tasks.status, tasks.completed_at, tasks.completed_work,
        ).outerjoin(run_model, (run_model.task_id == tasks.id) & (run_model.state == 'consumed'))
    ).filter(
        tasks.incontrol_task_id.is_not(None) | run_model.remote_id.is_not(None),
    ):
        if status == 'completed' and completed_at and completed_at <= cutoff and completed_work:
            description = f'{description}\n{completed_work}'
        remote[board].append((description, remote_id or run_id, created_at))
    db.session.remove()
    return history, mail, remote


def reconcile_mail(integration, park, cutoff, pending, indexed, *, locally_open=()):
    """Сверить заявки и ответы из базы по последнему подходящему письму."""
    rows, synced_until, warning = integration.summary_index.read(park, {row[0] for row in pending}, cutoff)
    originals = defaultdict(list)
    for board, description, received, sent in rows:
        originals[board].append((received, description, sent))

    answers = {}
    unrelated_replies = set()
    for board, defects in pending:
        evidence = (*indexed[board], *originals[board])
        matches = [(received, sent) for received, description, sent in evidence
                   if covers_repair_defects(description, defects)]
        if (board, defects) not in locally_open and not matches and any(sent for _, _, sent in evidence):
            unrelated_replies.add((board, defects))
        newest = max(matches, key=lambda item: (item[0], item[1] is not None), default=None)
        if newest:
            if newest[1] is None and not warning:
                answers[board, defects] = 'письмо без ответа'
            elif newest[1] is not None and (board, defects) not in locally_open:
                answers[board, defects] = f'отписан в почте {stamp(newest[1])}'
    return answers, synced_until, warning, unrelated_replies


def reconcile_incontrol(integration, park, cutoff, pending, candidates):
    """Найти заявки и сверить этап по истории на момент B4."""
    if not pending:
        return {}, None, set()
    org = park_to_org(park)
    if not org or not integration.enabled:
        return {}, 'Проверка InControl для выбранного парка недоступна.', set()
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
        for page in range(1, INCONTROL_PAGE_LIMIT + 1):
            try:
                data = client._get('/tasks/', [('ordering', '-creation_date'), ('per_page', 100), ('page', page)], org)
                rows = data['results']
                recent.update((str(item['id']), item) for item in rows if board_of(item) in boards)
                if not data.get('next') or (rows and rows[-1]['creation_date'] < start_epoch):
                    break
            except (IncontrolError, ValueError, KeyError, TypeError) as exc:
                incomplete = True
                integration.application.logger.warning('summary-incontrol: парк=%s страница=%s ошибка=%s',
                                                       park, page, type(exc).__name__)
                break
        else:
            incomplete = True
            integration.application.logger.info('summary-incontrol: парк=%s достигнут лимит страниц=%s',
                                                park, INCONTROL_PAGE_LIMIT)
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
    except (IncontrolError, ValueError, KeyError, TypeError) as exc:
        incomplete = True
        integration.application.logger.warning('summary-incontrol: парк=%s этапы или вход, ошибка=%s',
                                               park, type(exc).__name__)
    finally:
        client.session.close()
    warning = 'InControl проверен частично. В результате только подтверждённые этапы.' if incomplete else None
    return answers, warning, {row for row, known in matches.items() if known}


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
        scoped = []
        for board, description in rows:
            if board in allowed and (description := without_washing(description)):
                scoped.append((board, non_tire_defects(description)))
        history, indexed, candidates = database_evidence(
            db, task_model, mail.model, incontrol.rejections.model, park, allowed, cutoff,
        )
        repair_rows = list(dict.fromkeys(row for row in scoped if row[1]))
        locally_open = {(board, defects) for board, defects in repair_rows
                        if any(covers_repair_defects(description, defects) for description in history[board])}
        mail_answers, synced_until, mail_warning, unrelated_replies = (
            reconcile_mail(mail, park, cutoff, repair_rows, indexed, locally_open=locally_open)
            if repair_rows else ({}, None, None, set())
        )
        db.session.remove()
        remote_answers, remote_warning, remote_matches = reconcile_incontrol(
            incontrol, park, cutoff, repair_rows, candidates,
        )
        output = []
        for row in scoped:
            board, defects = row
            reasons = [reply for reply in (mail_answers.get(row), remote_answers.get(row)) if reply]
            if not defects:
                reasons = ['шины']
            elif (not reasons and not mail_warning and not remote_warning
                  and row in unrelated_replies and row not in remote_matches):
                reasons = ['заявки нет']
            if reasons:
                output.append(f'{board} - ' + '; '.join(reasons))
        output = list(dict.fromkeys(output))
        return render_template(
            'summary_reconciliation.html', park=park, cutoff=cutoff.strftime('%d.%m.%Y %H:%M:%S'),
            result='\n'.join(output), warnings=[warning for warning in (mail_warning, remote_warning) if warning],
            total=len(scoped), found=len(output), mail_synced_until=stamp(synced_until) if synced_until else None,
        )
