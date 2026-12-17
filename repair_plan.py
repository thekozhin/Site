import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import requests


KTG_BASE_URL = 'https://ktg.proverka-zn.ru'


def fetch_repair_plans(day, email, password, stations):
    """Прочитать планы ремонта площадок на указанную дату из сервиса КТГ."""
    with requests.Session() as session:
        login = session.post(
            KTG_BASE_URL + '/api/auth/login', json={'email': email, 'password': password},
            timeout=(5, 12), allow_redirects=False,
        )
        login.raise_for_status()
        if login.status_code != 200:
            raise ValueError('Неожиданный ответ на вход в КТГ')

        response = session.get(
            KTG_BASE_URL + '/api/day', params={'date': day.isoformat()},
            timeout=(5, 12), allow_redirects=False,
        )
        response.raise_for_status()
        data = response.json()

    if not isinstance(data, dict) or data.get('date') != day.isoformat():
        raise ValueError('КТГ вернул план на другую дату')
    if not isinstance(data.get('filials'), list):
        raise ValueError('КТГ не вернул филиалы')

    plans = {}
    for branch in data['filials']:
        for station in branch['ploshadki']:
            name = station['name']
            if name == 'Нагатинская':
                name = 'Нагатино'
            if name not in stations:
                continue
            value = station['planToday']
            if name in plans or (value is not None and (type(value) is not int or value < 0)):
                raise ValueError('КТГ вернул некорректный план станции')
            plans[name] = value
    return plans


def read_repair_plans(path, day, *, stations=None):
    """Вернуть сохранённый план только для текущей даты."""
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get('date') != day.isoformat():
        return None
    plans = data.get('plans')
    if not isinstance(plans, dict) or any(
        value is not None and (type(value) is not int or value < 0) for value in plans.values()
    ):
        return None
    if stations is not None:
        requested = data.get('stations', list(plans))
        if not isinstance(requested, list) or not all(isinstance(name, str) for name in requested):
            return None
        if not set(stations).issubset(requested):
            return None
    return plans


def save_repair_plans(path, day, plans, *, stations=None):
    """Опубликовать результат атомарно для всех процессов приложения."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as snapshot:
        temporary_path = Path(snapshot.name)
        try:
            json.dump({'date': day.isoformat(), 'plans': plans, 'stations': sorted(stations if stations is not None else plans)},
                      snapshot, ensure_ascii=False)
            snapshot.close()
            temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)
