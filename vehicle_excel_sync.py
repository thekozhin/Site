"""Чтение ведомости парка ТС."""

import re
from decimal import Decimal, InvalidOperation

from openpyxl import load_workbook


PARK_BY_SITE = {
    '26': '1 парк', '27': 'Красная Пахра', '25': '14 парк',
    '28': 'Нагорная',
    '21': 'Нагатино', '22': 'Нагатино', '24': '18 парк',
}
BUS_CONTRACTS = ('216644', '222150', 'МГТ0105-21', 'МГТ0223-25')
ELECTRIC_CONTRACTS = ('1670', 'МГТ0107-21', 'МГТ234953-23', 'МГТ0084-25', 'МГТ0019-25')
COLUMNS = {
    'гос.номер': 'gos_number', 'гаражныйномер': 'bort', 'годвыпуска': 'year',
    'vin': 'vin', 'площадка': 'location', 'датаиномердоговорасо': 'contract',
    'общийпробег': 'mileage', 'модель': 'models',
}


def _text(value):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return '' if value is None else str(value).strip()


def _integer(value):
    raw = re.sub(r'\s+', '', _text(value)).replace(',', '.')
    if not raw:
        return None
    try:
        number = Decimal(raw)
        if number.is_finite() and 0 <= number <= 2147483647:
            return int(number)
    except InvalidOperation:
        pass
    raise ValueError('Некорректное число')


def park_from_site(location):
    site = re.search(r'\bплощадка\s+(\d+)\b', _text(location), re.I)
    return PARK_BY_SITE.get(site[1]) if site else None


def normalize_contract(value):
    text = _text(value)
    if re.fullmatch(r'(?:МГТ\s*)?0173200001419001670\s+от\s+30\.01\.2020', text, re.I):
        return '1670'
    return text


def read_vehicle_rows(stream, parks):
    workbook = load_workbook(stream, read_only=True, data_only=True)
    records = {}
    try:
        for sheet in workbook.worksheets:
            rows = sheet.values
            header = next(rows, ())
            columns = {COLUMNS[key]: index for index, value in enumerate(header)
                       if (key := re.sub(r'\s+', '', _text(value).casefold())) in COLUMNS}
            if len(columns) != len(COLUMNS):
                continue
            for line, row in enumerate(rows, 2):
                if not any(row):
                    continue
                try:
                    values = {field: row[index] for field, index in columns.items()}
                    park = park_from_site(values['location'])
                    if park not in parks:
                        continue
                    text = normalize_contract(values['contract']).upper()
                    text = re.sub(r'МГТ\s*-?\s*234953\s*[/\-]\s*23', 'МГТ234953-23', text)
                    contract = next((code for code in (*BUS_CONTRACTS, *ELECTRIC_CONTRACTS)
                                     if re.search(rf'(?<!\w){re.escape(code)}(?!\w)', text)), None)
                    vin = _text(values['vin']).upper()
                    bort = _text(values['bort'])
                    models = _text(values['models'])
                    gos = _text(values['gos_number'])
                    if not contract or not re.fullmatch(r'[A-Z0-9]{17}', vin) or not bort or not models:
                        raise ValueError('Проверьте VIN, гаражный номер, модель и договор')
                    if len(bort) > 20 or len(gos) > 20 or len(models) > 100:
                        raise ValueError('Слишком длинный гаражный номер, госномер или модель')
                    if vin in records:
                        raise ValueError('VIN повторяется в файле')
                    records[vin] = dict(vin=vin, bort=bort, models=models, gos_number=gos,
                                        year=_integer(values['year']), mileage=_integer(values['mileage']),
                                        location=park, contract=contract)
                except (ValueError, IndexError) as error:
                    raise ValueError(f'Лист «{sheet.title}», строка {line}. {error}') from error
    finally:
        workbook.close()
    if not records:
        raise ValueError('В книге нет строк для выбранных парков или отсутствуют нужные заголовки')
    return records
