"""Показатели парка по московскому времени, как в полях DATETIME базы."""
from datetime import date, datetime, timedelta

PERIODS = {
    'day': (24, 1, 'Последние 24 часа · по часам'),
    'week': (42, 4, 'Последние 7 дней · каждые 4 часа'),
    'month': (60, 12, 'Последние 30 дней · каждые 12 часов'),
}
SHIFT_CYCLE = (3, 2, 4, 1)
SHIFT_ANCHOR = date(2026, 12, 20)


def nearest_hour(timestamp):
    return (timestamp + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)


def build_dashboard_metrics(snapshot, task, session, park, period, now, shift_start, selected_day=None):
    count, hours, caption = PERIODS[period]
    step = timedelta(hours=hours)
    start = now - count * step
    if selected_day:
        start = datetime.combine(selected_day, shift_start.time())
        caption = 'За смену'
        if selected_day == shift_start.date():
            count = (now - start) // step + 1
            caption = f'Текущая смена · данные на {now:%H:%M}'
    end = start + count * step
    month_start = shift_start - timedelta(days=29)
    shifts = []
    for offset in range(30):
        day = month_start.date() + timedelta(days=offset)
        number = SHIFT_CYCLE[(day - SHIFT_ANCHOR).days % len(SHIFT_CYCLE)]
        shifts.append(dict(date=day.strftime('%d.%m.%Y'), number=number, opened=0, closed=0))

    def bucket(timestamp):
        return min((timestamp - start) // step, count - 1)

    def chart_window(column):
        return (column >= start) & (column < end if selected_day else column <= now)

    def counts(column, field, *filters):
        # Для давней даты выбираем только эти сутки и последние 30 смен.
        values = [0] * count
        events = session.query(column).filter(
            task.park == park, column <= now, *filters,
            (column >= month_start) | chart_window(column))
        for (timestamp,) in events:
            if timestamp >= month_start:
                shifts[(timestamp - month_start).days][field] += 1
            if timestamp >= start and (not selected_day or timestamp < end):
                values[bucket(timestamp)] += 1
        return values

    opened = counts(task.created_at, 'opened')
    closed = counts(task.completed_at, 'closed', task.status == 'completed')
    repair = [None] * count
    latest = None
    snapshots = session.query(snapshot.recorded_at, snapshot.in_repair).filter(
        snapshot.park == park, chart_window(snapshot.recorded_at),
        snapshot.recorded_at <= now).order_by(snapshot.recorded_at, snapshot.id)
    for timestamp, value in snapshots:
        repair[bucket(timestamp)] = value
        latest = dict(value=value, time=nearest_hour(timestamp).strftime('%d.%m %H:%M'),
                      recorded=timestamp.strftime('%d.%m %H:%M'))

    # Округление подписей не меняет фактическое окно выборки и границы смен.
    boundaries = [nearest_hour(start) + i * step for i in range(count + 1)]
    labels = [f'{a:%d.%m %H:%M} – {b:%d.%m %H:%M}' for a, b in zip(boundaries, boundaries[1:])]
    if selected_day == shift_start.date():
        labels[-1] = f'{boundaries[-2]:%d.%m %H:%M} – {now:%H:%M}'
    range_end = start + timedelta(days=1) if selected_day else boundaries[-1]
    peak = max(opened)
    return {
        'chart': {
            'peak': opened.index(peak) if peak else None,
            'labels': labels,
            'ticks': [t.strftime('%d.%m %H:%M') for t in boundaries],
            'period': period,
            'opened': opened, 'closed': closed, 'repair': repair,
        },
        'range': f'{boundaries[0]:%d.%m %H:%M} — {range_end:%d.%m %H:%M}',
        'updated': now.strftime('%H:%M'),
        'caption': caption, 'latest': latest, 'closed': sum(closed), 'opened': sum(opened),
        'shifts': shifts[::-1],
        'opened_total': sum(row['opened'] for row in shifts),
        'closed_total': sum(row['closed'] for row in shifts),
    }
