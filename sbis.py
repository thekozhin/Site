"""Local Sbis export. Catalog rows contain name, code, unit/service and annual prices or hours."""
import sqlite3
from contextlib import closing
import gzip
import json
import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import xlrd
from zipfile import ZipFile, ZIP_DEFLATED

from flask import current_app, request, render_template, send_file, abort
from num2words import num2words
from sbis_xls import fill
import saby_api
from flask_login import current_user
from sbis_drafts import draft, draft_key

DATA = Path(__file__).with_name('sbis_data')
TEMPLATES = {'Ремонтный заказ': 'order.xls', 'Акт приема': 'accept.xls', 'Акт сдачи': 'return.xls'}
MONTHS = 'января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()


@lru_cache
def catalog(contract):
    def read(name):
        with gzip.open(DATA / (name + '.gz'), 'rt') as stream:
            return json.load(stream)
    parts = read(contract + 'part')
    rate, = [r for r in parts if r[0] == 'Трудоемкость']
    return dict(contract=contract, rate=rate[3:], part=[r for r in parts if r != rate], work=read('0058work'))


def number(value):
    value = str(value).replace(',', '.')
    if not re.fullmatch(r'\d{1,5}(\.\d{1,4})?', value) or Decimal(value) <= 0:
        raise ValueError('Укажите положительное количество и норму времени.')
    return Decimal(value)


def lines(data, year, entries, hourly_rate=None):
    index = year - 2026
    if not 0 <= index < len(data['rate']):
        raise ValueError('Нет цен на выбранный год.')
    if hourly_rate is None:
        hourly_rate = str(data['rate'][index])
    value = ''.join(hourly_rate.split()).replace(',', '.')
    if not re.fullmatch(r'[0-9]{1,7}(\.[0-9]{1,2})?', value) or Decimal(value) <= 0:
        raise ValueError('Укажите положительную ставку с точностью до копеек.')
    rate = Decimal(value)
    groups = {'work': [], 'part': []}
    if not isinstance(entries, list) or not 1 <= len(entries) <= 300:
        raise ValueError('Добавьте от 1 до 300 позиций.')
    for entry in entries:
        if not isinstance(entry, list) or len(entry) != 5:
            raise ValueError('Некорректная строка заказа.')
        kind, key, qty, hours, code = entry
        qty = number(qty)
        if kind in ('manual', 'saved'):
            if not isinstance(key, str) or not key.strip() or len(key) > 1500:
                raise ValueError('Укажите наименование работы (до 1500 символов).')
            kind, name = 'work', key.strip()
        else:
            if kind not in groups or type(key) != int or not 0 <= key < len(data[kind]):
                raise ValueError('Выберите позицию из каталога.')
            name, _, unit, *values = data[kind][key]
        if not isinstance(code, str) or not code.strip() or len(code) > (200 if kind == 'part' else 100):
            raise ValueError('Проверьте номер по каталогу в каждой строке.')
        code = code.strip()
        if kind == 'work':
            unit = rate
            price = number(hours)
            cost = rate * price
        else:
            if hours is None:
                price = Decimal(str(values[index]))
            else:
                name, unit, price = part_fields(hours)
            cost = price
        total = (qty * cost).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
        rows = groups[kind]
        rows.append([len(rows)+1, code, name, qty, unit, price, total])
    return groups


def words(amount):
    return num2words(int(amount * 100), lang='ru', to='currency', currency='RUB',
                     cents=False).replace(',', '').capitalize() + ' в т.ч. НДС 22%'


def document(title, car, order, contract, start, end, agreed, reason, groups):
    path = DATA / TEMPLATES[title]
    sheet = xlrd.open_workbook(str(path)).sheet_by_index(0)
    values, boxes, repeats = {}, {}, {}

    def put(row, col, value, copy=0):
        values[row, copy, col] = value

    if title != 'Ремонтный заказ':
        day = start if title == 'Акт приема' else end
        stamp = f'«{day.day:02}» {MONTHS[day.month-1]} {day.year} г.'
        if contract == '0142':
            put(5, 1, sheet.cell_value(5, 1).replace('МГТ0058-26 от 16.06.2026', 'МГТ0142-26'))
        put(10, 1, sheet.cell_value(10, 1).replace('«23» декабря 2026 г.', stamp))
        put(16, 1, '')
        for row, value in enumerate((car.models, car.vin, car.bort, car.year, '', reason), 12):
            text = str(value or '')
            put(row, 5, int(text) if row == 14 and re.fullmatch('[1-9][0-9]{0,14}', text) else text)
    else:
        for row in (3, 17, 26):
            text = sheet.cell_value(row, 2).replace('23.12.2026', start.strftime('%d.%m.%Y'))
            put(row, 2, text.replace('ТС00579233', order))
        year = f'01.01.{car.year}' if car.year else ''
        mileage = f'{car.mileage:,}'.replace(',', ' ') if car.mileage is not None else ''
        put(6, 1, f'Автомобиль: {car.models or ""}  гос. номер:  {car.gos_number or ""}   '
                  f'VIN: {car.vin or ""}  гаражный номер: {car.bort}   год вып. {year} пробег {mileage}')
        boxes = {
            'Принят:': start.strftime('%d.%m.%Y '),
            'Срок исполнения:': end.strftime('%d.%m.%Y '),
            'Дата согласования ремонтного заказа заказчиком:': agreed.strftime('%d.%m.%Y '),
            'Причина обращения:': reason,
        }
        total = Decimal(0)
        for kind, row in [('work', 21), ('part', 30)]:
            rows = groups[kind]
            repeats[row] = max(1, len(rows))
            for i, line in enumerate(rows or [['']*7]):
                for col, value in zip((1,2,3,9,10,11,12), line):
                    if col == 1:
                        value = str(value)
                    if kind == 'part' and col == 2 and re.fullmatch('[1-9][0-9]{0,14}', value):
                        value = int(value)
                    if kind == 'part' and col == 10 and value == 'шт.':
                        value = 'шт'
                    if kind == 'part' and col == 11 and value != '':
                        value = f'{value:,.2f}'.replace(',', ' ').replace('.', ',')
                    put(row, col, value, i)
            subtotal = sum(r[-1] for r in rows)
            put(row+1, 9, sum(r[3] for r in rows))
            put(row+1, 12, subtotal)
            put(row+3, 1, words(subtotal))
            total += subtotal
        put(34, 12, total)
        put(37, 1, 'Всего по ремонтному заказу: ' + words(total))
    return fill(path, values, boxes, repeats)


def manual_catalog(contract, entries=(), original=None, source=None):
    """Keep user additions separate from the cached contract price lists."""
    path = Path(current_app.instance_path) / 'sbis_work.sqlite3'
    path.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS manual_work (
            contract TEXT, name_key TEXT, code_key TEXT, name TEXT, code TEXT, hours TEXT,
            PRIMARY KEY(contract, name_key, code_key))""")
        work = catalog(contract)['work']
        if source is not None and (type(source) is not int or not 0 <= source < len(work)):
            raise ValueError('Неизвестная работа.')
        if 'source' not in {r[1] for r in db.execute('PRAGMA table_info(manual_work)')}:
            db.execute('BEGIN IMMEDIATE')
            if 'source' not in {r[1] for r in db.execute('PRAGMA table_info(manual_work)')}:
                db.execute('ALTER TABLE manual_work ADD COLUMN source INTEGER')
                db.execute('CREATE UNIQUE INDEX work_source ON manual_work(contract, source)')
                # Only link unambiguous legacy copies. Bus and electric bus names can coincide.
                names = {}
                for idx, record in enumerate(work):
                    names.setdefault(' '.join(record[0].split()).casefold(), []).append(idx)
                for contract_id, key in db.execute(
                        'SELECT contract, name_key FROM manual_work GROUP BY contract, name_key HAVING COUNT(*)=1').fetchall():
                    if len(names.get(key, [])) == 1:
                        db.execute('UPDATE manual_work SET source=? WHERE contract=? AND name_key=?',
                                   (names[key][0], contract_id, key))
        for kind, name, _, hours, code in entries:
            if kind != 'manual':
                continue
            name = ' '.join(name.split())
            code = code.strip()
            if source is not None:
                try:
                    db.execute("""INSERT INTO manual_work
                        (contract,name_key,code_key,name,code,hours,source) VALUES (?,?,?,?,?,?,?)
                        ON CONFLICT(contract,source) DO UPDATE SET
                        name_key=excluded.name_key, code_key=excluded.code_key, name=excluded.name,
                        code=excluded.code, hours=excluded.hours""",
                        (contract, name.casefold(), code.casefold(), name, code, str(number(hours)), source))
                except sqlite3.IntegrityError:
                    abort(409, description='Такая работа уже есть в каталоге.')
                continue
            if original is not None:
                if not isinstance(original, list) or len(original) != 2 or not all(isinstance(x, str) for x in original):
                    raise ValueError('Неверная ссылка на работу.')
                try:
                    updated = db.execute("""UPDATE manual_work SET name_key=?, code_key=?, name=?, code=?, hours=?
                        WHERE contract=? AND name_key=? AND code_key=?""",
                        (name.casefold(), code.casefold(), name, code, str(number(hours)),
                         contract, original[0].casefold(), original[1].casefold()))
                except sqlite3.IntegrityError:
                    abort(409, description='Работа с таким номером и названием уже существует.')
                if not updated.rowcount:
                    abort(409, description='Работа была изменена. Обновите каталог.')
                continue
            db.execute("""INSERT INTO manual_work (contract,name_key,code_key,name,code,hours) VALUES (?, ?, ?, ?, ?, ?)
                          ON CONFLICT(contract, name_key, code_key)
                          DO UPDATE SET hours=excluded.hours""",
                       (contract, name.casefold(), code.casefold(), name, code, str(number(hours))))
        manual, overrides = [], {}
        for name, code, hours, idx in db.execute(
                'SELECT name, code, hours, source FROM manual_work WHERE contract=? ORDER BY rowid DESC',
                (contract,)):
            if idx is None:
                manual.append([name, code, 'Своя работа', float(hours)])
            else:
                overrides[idx] = [name, code, work[idx][2], float(hours)]
        return {'manual': manual, 'overrides': overrides}


def part_fields(fields):
    if not isinstance(fields, dict):
        raise ValueError('Проверьте реквизиты позиции.')
    name, unit = fields['name'], fields['unit']
    price = str(fields['price']).replace(',', '.')
    if (not isinstance(name, str) or not name.strip() or len(name) > 250
            or not isinstance(unit, str) or len(unit) > 20
            or not re.fullmatch(r'\d{1,9}(\.\d{1,2})?', price)):
        raise ValueError('Проверьте название, единицу измерения и цену.')
    return name.strip(), unit.strip(), Decimal(price)


def parts_view(data, edit=None):
    """Override a catalog row by its original index, with separate annual prices."""
    path = Path(current_app.instance_path) / 'sbis_work.sqlite3'
    path.parent.mkdir(exist_ok=True, parents=True)
    parts = data['part'].copy()
    contract = data['contract']
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS part_edits (
            contract TEXT, source INTEGER, name TEXT, code TEXT, unit TEXT, prices TEXT,
            PRIMARY KEY(contract, source))""")
        if edit is not None:
            idx, year, name, code, unit, price = edit
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT prices FROM part_edits WHERE contract=? AND source=?',
                             (contract, idx)).fetchone()
            prices = json.loads(old[0]) if old else {}
            prices[str(year)] = str(price)
            db.execute('INSERT OR REPLACE INTO part_edits VALUES (?,?,?,?,?,?)',
                       (contract, idx, name, code, unit, json.dumps(prices)))
        for idx, name, code, unit, prices in db.execute(
                'SELECT source,name,code,unit,prices FROM part_edits WHERE contract=?', (contract,)):
            row = [name, code, unit, *parts[idx][3:]]
            for year, amount in json.loads(prices).items():
                row[3 + int(year) - 2026] = float(amount)
            parts[idx] = row
    return parts


def catalog_view(data):
    changes = manual_catalog(data['contract'])
    work = data['work'].copy()
    for idx, item in changes['overrides'].items():
        work[idx] = item
    return dict(data, work=work, part=parts_view(data), **changes)


def filenames_for(repair):
    for title in TEMPLATES:
        key = repair.work_order if title == 'Ремонтный заказ' else repair.bort
        key = re.sub(r'[^\w.-]', '_', key)
        yield title, f'{title}_{key}.xls'


def export(repair, car, station=None):
    match = re.search('0058|0142', repair.note or '')
    contract = match[0] if match else request.args.get('contract')
    if contract not in ('0058','0142'):
        contract = None
    data = catalog(contract) if contract else None
    key = draft_key(current_user.get_id(), repair, contract)
    if request.method == 'GET' and request.args.get('catalog') and data:
        return dict(catalog_view(data), draft=None if repair.sbis else draft(key)), 200, {'Cache-Control': 'no-store'}
    if request.method == 'POST':
        form = request.form
        if form.get('action') == 'save_draft':
            if not data or repair.sbis or form.get('order') != repair.work_order:
                return {'saved': False}, 409
            try:
                draft(key, json.loads(form['state']))
            except (ValueError, TypeError, KeyError):
                return {'saved': False}, 400
            return {'saved': True}
        if form.get('action') == 'saby_resume':
            return saby_api.resume_document(repair, station, dict(filenames_for(repair)).values(), form)
        try:
            if not car or not repair.work_order or not data:
                raise ValueError('Проверьте автомобиль, заказ-наряд и контракт.')
            entries = json.loads(form['entries'])
            if form.get('action') == 'save_part':
                year = date.fromisoformat(form['start']).year
                if (not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], list)
                        or len(entries[0]) != 5 or entries[0][0] != 'part' or not isinstance(entries[0][3], dict)):
                    raise ValueError('Укажите одну позицию.')
                row = lines(data, year, entries)['part'][0]
                idx = entries[0][1]
                parts = parts_view(data, (idx, year, row[2], row[1], row[4], row[5]))
                return {'part': parts[idx]}
            if form.get('action') == 'save_work':
                if not isinstance(entries, list) or len(entries) != 1:
                    raise ValueError('Укажите одну работу.')
                lines(data, 2026, entries)
                if entries[0][0] != 'manual':
                    raise ValueError('Укажите ручную работу.')
                original = json.loads(form.get('original', 'null'))
                source = json.loads(form.get('source', 'null'))
                return manual_catalog(contract, entries, original, source)
            start, end, agreed = [date.fromisoformat(form[k]) for k in ('start','end','agreed')]
            reason = form['reason'].strip()
            if not reason or len(reason)>500 or end < max(start, agreed):
                raise ValueError('Проверьте причину обращения и срок исполнения.')
            groups = lines(dict(data, part=parts_view(data)), start.year, entries, form.get('hourly_rate'))
        except (ValueError, TypeError, KeyError) as exc:
            abort(400, description=str(exc))
        files = {}
        for title, filename in filenames_for(repair):
            files[filename] = document(
                title, car, repair.work_order, contract, start, end, agreed, reason, groups)
        if form.get('action') in ('saby', 'saby_execute') and form.get('order') != repair.work_order:
            return {'message': 'Номер заказа изменился. Обновите страницу.'}, 409
        if any(entry[0] == 'manual' for entry in entries):
            manual_catalog(contract, entries)
        if form.get('action') in ('saby', 'saby_execute'):
            return saby_api.create_draft(repair, station, groups, files, execute=form['action'] == 'saby_execute')
        out = BytesIO()
        with ZipFile(out,'w',ZIP_DEFLATED) as archive:
            for name, content in files.items():
                archive.writestr(name, content)
        out.seek(0)
        return send_file(out, as_attachment=True, download_name=f'СБИС_{repair.id}.zip')
    return render_template('sbis.html', repair=repair, car=car, contract=contract,
                           station=station, saby_enabled=saby_api.enabled(),
                           existing_id=saby_api.existing_document(station, repair.work_order))
