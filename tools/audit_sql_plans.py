"""Read-only MySQL audit. No application import, DDL, ANALYZE or user rows in output."""
import argparse
import json
import os
from datetime import timedelta
from pathlib import Path
from time import perf_counter

import pymysql
from dotenv import dotenv_values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', default=str(Path(__file__).resolve().parents[1] / '.env'))
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    config = {**dotenv_values(args.env_file), **os.environ}
    connection = pymysql.connect(host=config['DB_HOST'], user=config['DB_USER'], password=config['DB_PASSWORD'],
                                 database=config['DB_NAME'], charset='utf8mb4', connect_timeout=5,
                                 read_timeout=8, write_timeout=5, cursorclass=pymysql.cursors.DictCursor)
    report = {'queries': [], 'indexes': {}}
    try:
        with connection.cursor() as cursor:
            cursor.execute('SET SESSION MAX_EXECUTION_TIME=3000')
            cursor.execute('START TRANSACTION READ ONLY')
            cursor.execute('SELECT VERSION() AS version, CURRENT_DATE() AS server_date')
            report['server'] = cursor.fetchone()
            tables = ['task', 'cars', 'elbuses', 'report_7', 'report_830', 'report_17', 'report_19', 'ktg_snapshot']
            for table in tables:
                cursor.execute(f'SHOW INDEX FROM `{table}`')
                report['indexes'][table] = cursor.fetchall()
            cursor.execute('SELECT MAX(completed_at) AS latest FROM task WHERE status=%s', ('completed',))
            latest = cursor.fetchone()['latest']
            start = latest.replace(hour=0, minute=0, second=0, microsecond=0)
            end = start + timedelta(days=1)
            for park in ['14 парк', '1 парк', 'Красная Пахра']:
                base = "FROM task WHERE status='completed' AND park=%s"
                search = " AND (lower(board_number) LIKE lower(%s) OR lower(vin) LIKE lower(%s) OR lower(description) LIKE lower(%s) OR lower(completed_work) LIKE lower(%s))"
                cases = [
                    ('archive_page', 'SELECT * '+base+' ORDER BY completed_at DESC LIMIT 50', (park,)),
                    ('archive_count', 'SELECT COUNT(*) '+base, (park,)),
                    ('archive_search', 'SELECT * '+base+search+' ORDER BY completed_at DESC LIMIT 50', (park,'1627%','%1627%','%1627%','%1627%')),
                    ('archive_search_count', 'SELECT COUNT(*) '+base+search, (park,'1627%','%1627%','%1627%','%1627%')),
                    ('archive_date', 'SELECT * '+base+' AND completed_at >= %s AND completed_at < %s ORDER BY completed_at DESC LIMIT 50', (park,start,end)),
                    ('reports_created_count', 'SELECT COUNT(*) FROM task WHERE park=%s AND created_at >= %s AND created_at < %s', (park,start,end)),
                    ('reports_closed_count', 'SELECT COUNT(*) '+base+' AND completed_at >= %s AND completed_at < %s', (park,start,end)),
                    ('reports_active', "SELECT * FROM task WHERE status='in_repair' AND park=%s AND tag='in_work' ORDER BY board_number", (park,)),
                ]
                for table in ['report_7', 'report_830', 'report_17', 'report_19']:
                    prefix = f'SELECT COUNT(*) FROM cars JOIN {table} r ON cars.bort=r.col1 WHERE cars.contract=%s AND r.park=%s AND r.tag IN (%s,%s) AND '
                    params=('216644',park,'in_work','waiting')
                    cases.extend([
                        (table+'_date_function', prefix+'DATE(r.date)=%s', params+(start.date(),)),
                        (table+'_date_range', prefix+'r.date >= %s AND r.date < %s', params+(start,end)),
                    ])
                for name, sql, params in cases:
                    item = {'name': name, 'park': park, 'sql': sql, 'params': params}
                    cursor.execute('EXPLAIN '+sql, params)
                    item['plan'] = cursor.fetchall()
                    begin = perf_counter()
                    cursor.execute(sql, params)
                    # Discard business values; keep only the number of returned rows.
                    returned = cursor.fetchall()
                    item['returned_rows'] = len(returned)
                    if sql.startswith('SELECT COUNT(*)'):
                        item['count'] = next(iter(returned[0].values()))
                    item['roundtrip_ms'] = round((perf_counter()-begin)*1000, 2)
                    report['queries'].append(item)
            report['date_filter_equivalence'] = []
            for table in ['report_7', 'report_830', 'report_17', 'report_19']:
                cursor.execute(f'SELECT MAX(date) AS latest FROM `{table}`')
                last = cursor.fetchone()['latest']
                if last is None:
                    continue
                first = last.replace(hour=0, minute=0, second=0, microsecond=0)
                cursor.execute(f'SELECT COUNT(*) AS n FROM `{table}` WHERE DATE(date)=%s', (first.date(),))
                old_count = cursor.fetchone()['n']
                cursor.execute(f'SELECT COUNT(*) AS n FROM `{table}` WHERE date >= %s AND date < %s', (first, first+timedelta(days=1)))
                new_count = cursor.fetchone()['n']
                report['date_filter_equivalence'].append({'table': table, 'date': first.date(), 'old_count': old_count, 'new_count': new_count, 'equal': old_count == new_count})
            connection.rollback()
    finally:
        connection.close()
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    for item in report['queries']:
        print(item['park'], item['name'], item['roundtrip_ms'], 'ms',
              [(p['table'], p['type'], p['key'], p['rows'], p['Extra']) for p in item['plan']])


if __name__ == '__main__':
    main()
