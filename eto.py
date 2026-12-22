"""Ежедневное техническое обслуживание в InControl."""
import re
from datetime import datetime, time, timedelta
from io import BytesIO
from zoneinfo import ZoneInfo
from zipfile import ZipFile

from openpyxl import load_workbook

from incontrol import (MAX_PAGES, OPEN_PHASES, PARK_TO_ORG, RejectionError,
                       RejectionFlow, board_of, linked_task_ids, main_work_name)

MOSCOW = ZoneInfo('Europe/Moscow')
WORK_ID = 19579
WORK_NAME = 'Заявка на ежедневное техническое обслуживание'
ODOMETER = 'Показания одометра'


class EtoError(Exception):
    pass


def mileage(value):
    text = ''.join(str(value).split())
    if not text:
        return None
    if not re.fullmatch('[0-9]{1,9}', text):
        raise EtoError('Введите целый неотрицательный пробег до 9 цифр.')
    return int(text)


def read_excel(stream):
    data = stream.read(5_000_001)
    if len(data) > 5_000_000:
        raise EtoError('Размер файла превышает 5 МБ.')
    source = BytesIO(data)
    with ZipFile(source) as archive:
        if sum(item.file_size for item in archive.infolist()) > 40_000_000:
            raise EtoError('Слишком большая книга Excel.')
    book = load_workbook(source, read_only=True, keep_links=False)
    try:
        rows = book.worksheets[0].iter_rows(values_only=True, max_col=2)
        header = [str(x).strip().lower() for x in next(rows, ())]
        if (len(header) != 2 or header[0] not in ('борт', 'бортовой номер', 'бортовой №')
                or header[1] not in ('пробег', 'пробег, км', 'пробег (км)')):
            raise EtoError('На первом листе нужны колонки A «Борт» и B «Пробег, км».')
        values = {}
        for number, (board, km) in enumerate(rows, 2):
            if number > 10001:
                raise EtoError('Допустимо до 10 000 строк.')
            if km is None:
                continue
            key = str(board or '').strip()
            if not key or key.startswith('='):
                raise EtoError(f'Строка {number} — проверьте борт.')
            try:
                value = mileage(km)
            except EtoError:
                raise EtoError(f'Строка {number} — проверьте пробег.') from None
            if value is None:
                continue
            if key in values and values[key] != value:
                raise EtoError(f'Для борта {key} указаны разные пробеги.')
            values[key] = value
        if not values:
            raise EtoError('Не найдено строк с пробегом.')
        return values
    finally:
        book.close()


def eligible(task, org, day):
    return (task['type_work']['id'] == WORK_ID and main_work_name(task) == WORK_NAME
            and task['organization_performer']['id'] == org
            and task['phase']['id'] in OPEN_PHASES
            and task['stage'] not in ('completed', 'denied')
            and not task.get('parent_task') and not linked_task_ids(task)
            and board_of(task)
            and datetime.fromtimestamp(task['creation_date'], MOSCOW).date() == day)


def odometer(task):
    return [f for f in task.get('additional_fields') or [] if f.get('field_name') == ODOMETER]


def fetch_tasks(client, park, day):
    org = PARK_TO_ORG[park]
    start = datetime.combine(day, time.min, MOSCOW)
    params = dict(type_work=WORK_ID, phase=OPEN_PHASES, per_page=200,
                  creation_date_min=int(start.timestamp()),
                  creation_date_max=int((start + timedelta(days=1)).timestamp()) - 1)
    rows = {}
    for page in range(1, MAX_PAGES + 1):
        data = client._get('/tasks/', dict(params, page=page), org)
        for task in data['results']:
            if not eligible(task, org, day):
                continue
            obj = task['serviced_object']
            vin = next((f.get('value') for f in obj['additional_fields'] if f['field_name'] == 'VIN'), None)
            fields = odometer(task)
            km = fields[0].get('value') if len(fields) == 1 else None
            rows[task['id']] = dict(id=task['id'], board=board_of(task), vin=vin or '—',
                                    plate=obj.get('object_name') or '—', km=km if km is not None else '')
        if not data.get('next'):
            return sorted(rows.values(), key=lambda row: (row['board'], row['id']))
    raise EtoError('Слишком много заявок. Список не загружен полностью.')


def complete(flow: RejectionFlow, task_id, day, km, original):
    task = flow.task(task_id)
    if not eligible(task, flow.org, day):
        raise RejectionError('Заявка изменилась или уже закрыта. Обновите список.')
    patch = {}
    if km is not None:
        fields = odometer(task)
        if len(fields) != 1 or fields[0].get('is_disabled'):
            raise RejectionError('Недоступно поле показаний одометра.')
        current = fields[0].get('value')
        if str(current if current is not None else '') != original:
            raise RejectionError('Пробег уже изменён. Обновите список.')
        patch['additional_fields'] = [{'id': fields[0]['id'], 'value': km}]
    target = flow.phase_ids(task, ['выполнено'])['выполнено']
    patch['phase_id'] = target
    flow.request('PATCH', f'/tasks/{task_id}/', patch)
    checked = flow.task(task_id)
    if checked['phase']['id'] != target:
        raise RejectionError('InControl не подтвердил завершение. Проверьте заявку.')
    if km is not None and not any(str(f.get('value')) == str(km) for f in odometer(checked)):
        raise RejectionError('Заявка закрыта, но пробег не подтверждён. Проверьте InControl.')


def batch_items(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 5000:
        raise EtoError('Выберите от 1 до 5000 заявок.')
    items = []
    seen = set()
    for row in raw:
        if not isinstance(row, dict):
            raise EtoError('Неверный формат строки.')
        ident = row.get('id')
        board = row.get('board')
        original = row.get('original', '')
        if (type(ident) is not int or not 0 < ident < 2**53 or ident in seen
                or not isinstance(board, str) or not 1 <= len(board.strip()) <= 50
                or not isinstance(original, str) or len(original) > 20):
            raise EtoError('Проверьте номера заявок и бортов. Повторы недопустимы.')
        seen.add(ident)
        items.append(dict(id=ident, board=board, km=mileage(row.get('km', '')), original=original))
    return items
