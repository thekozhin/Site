"""Показатели парка по московскому времени, как в полях DATETIME базы."""
from datetime import date, timedelta

PERIODS = {
    'day': (24, 1, 'Последние 24 часа · по часам'),
    'week': (42, 4, 'Последние 7 дней · каждые 4 часа'),
    'month': (60, 12, 'Последние 30 дней · каждые 12 часов'),
}
SHIFT_CYCLE = (3, 2, 4, 1)
SHIFT_ANCHOR = date(2026, 12, 20)


def nearest_hour(timestamp):
    return (timestamp + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)


def build_dashboard_metrics(snapshot, task, session, park, period, now, shift_start):
    count, hours, caption = PERIODS[period]
    step = timedelta(hours=hours)
    start = now - count * step
    month_start = shift_start - timedelta(days=29)
    shifts = []
    for offset in range(30):
        day = month_start.date() + timedelta(days=offset)
        number = SHIFT_CYCLE[(day - SHIFT_ANCHOR).days % len(SHIFT_CYCLE)]
        shifts.append(dict(date=day.strftime('%d.%m.%Y'), number=number, opened=0, closed=0))

    # Период графика скользящий, а строки таблицы всегда начинаются в 08:00.
    closed = [0] * count
    openings = session.query(task.created_at).filter(
        task.park == park, task.created_at >= month_start, task.created_at <= now)
    for (timestamp,) in openings:
        shifts[(timestamp - month_start).days]['opened'] += 1

    completions = session.query(task.completed_at).filter(
        task.park == park, task.status == 'completed',
        task.completed_at >= min(start, month_start), task.completed_at <= now)

    def bucket(timestamp):
        # Событие ровно в момент запроса относится к последнему интервалу.
        return min((timestamp - start) // step, count - 1)

    for (timestamp,) in completions:
        if timestamp >= month_start:
            shifts[(timestamp - month_start).days]['closed'] += 1
        if timestamp >= start:
            closed[bucket(timestamp)] += 1

    repair = [None] * count
    latest = None
    snapshots = session.query(snapshot.recorded_at, snapshot.in_repair).filter(
        snapshot.park == park, snapshot.recorded_at >= start,
        snapshot.recorded_at <= now).order_by(snapshot.recorded_at, snapshot.id)
    for timestamp, value in snapshots:
        repair[bucket(timestamp)] = value
        latest = dict(value=value, time=nearest_hour(timestamp).strftime('%d.%m %H:%M'),
                      recorded=timestamp.strftime('%d.%m %H:%M'))

    # Округление подписей не меняет фактическое окно выборки и границы смен.
    boundaries = [nearest_hour(start) + i * step for i in range(count + 1)]
    return {
        'chart': {
            'labels': [f'{a:%d.%m %H:%M} – {b:%d.%m %H:%M}'
                       for a, b in zip(boundaries, boundaries[1:])],
            'ticks': [t.strftime('%d.%m %H:%M') for t in boundaries],
            'period': period,
            'closed': closed, 'repair': repair,
        },
        'range': f'{boundaries[0]:%d.%m %H:%M} — {boundaries[-1]:%d.%m %H:%M}',
        'updated': now.strftime('%H:%M'),
        'caption': caption, 'latest': latest, 'closed': sum(closed),
        'shifts': shifts[::-1],
        'opened_total': sum(row['opened'] for row in shifts),
        'closed_total': sum(row['closed'] for row in shifts),
    }
