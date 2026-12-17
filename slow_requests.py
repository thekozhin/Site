"""Request timings without URLs, parameter values or SQL text."""
import os
from dataclasses import dataclass
from time import perf_counter

from flask import before_render_template, has_request_context, request, template_rendered
from sqlalchemy import event

SLOW_SECONDS = 0.5
_KEY = 'setrans.request_timings'


@dataclass
class Timings:
    started: float
    sql_count: int = 0
    sql_seconds: float = 0
    longest_sql: float = 0
    render_start: float | None = None
    render_seconds: float = 0


def start():
    request.environ[_KEY] = Timings(perf_counter())


def _current():
    if has_request_context():
        return request.environ.get(_KEY)


def _before_sql(conn, cursor, statement, parameters, context, executemany):
    if _current() is not None:
        context._setrans_start = perf_counter()


def _finish_sql(context):
    started = getattr(context, '_setrans_start', None)
    if started is None:
        return
    context._setrans_start = None
    timings = _current()
    if timings is not None:
        elapsed = perf_counter() - started
        timings.sql_count += 1
        timings.sql_seconds += elapsed
        timings.longest_sql = max(timings.longest_sql, elapsed)


def _after_sql(conn, cursor, statement, parameters, context, executemany):
    _finish_sql(context)


def _sql_error(exception_context):
    _finish_sql(exception_context.execution_context)


def _before_render(sender, **kwargs):
    timings = _current()
    if timings is not None:
        timings.render_start = perf_counter()


def _after_render(sender, **kwargs):
    timings = _current()
    if timings is not None and timings.render_start is not None:
        timings.render_seconds += perf_counter() - timings.render_start
        timings.render_start = None


def install(app, engine):
    event.listen(engine, 'before_cursor_execute', _before_sql)
    event.listen(engine, 'after_cursor_execute', _after_sql)
    event.listen(engine, 'handle_error', _sql_error)
    before_render_template.connect(_before_render, app)
    template_rendered.connect(_after_render, app)


def finish(logger, status):
    timings = request.environ.pop(_KEY, None)
    if timings is None:
        return
    elapsed = perf_counter() - timings.started
    if elapsed <= SLOW_SECONDS:
        return
    # Rendering can include lazy SQL loads, so these durations may overlap.
    logger.warning(
        'HTTP_SLOW method=%s route=%s endpoint=%s status=%s duration_ms=%.1f '
        'sql_count=%d sql_ms=%.1f max_sql_ms=%.1f render_ms=%.1f pid=%d',
        request.method, request.url_rule.rule if request.url_rule else 'unmatched',
        request.endpoint or '-', status, elapsed * 1000, timings.sql_count,
        timings.sql_seconds * 1000, timings.longest_sql * 1000,
        timings.render_seconds * 1000, os.getpid(),
    )
