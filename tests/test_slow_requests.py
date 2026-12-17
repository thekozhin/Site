from unittest.mock import Mock

import pytest
from flask import Flask, render_template_string
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

import slow_requests


@pytest.mark.parametrize('duration', [0.499, 0.500, 0.501])
def test_threshold_and_privacy(monkeypatch, duration):
    app = Flask(__name__)
    app.add_url_rule('/item/<name>', 'item', lambda name: '')
    logger = Mock()
    monkeypatch.setattr(slow_requests, 'perf_counter', iter([0, duration]).__next__)
    with app.test_request_context('/item/private?token=secret'):
        slow_requests.start()
        slow_requests.finish(logger, 503)
        slow_requests.finish(logger, 503)
    if duration <= 0.5:
        logger.warning.assert_not_called()
    else:
        logger.warning.assert_called_once()
        fmt, *args = logger.warning.call_args.args
        line = fmt % tuple(args)
        assert 'route=/item/<name> endpoint=item status=503 duration_ms=501.0' in line
        assert 'private' not in line and 'secret' not in line


def test_timings_and_isolation(monkeypatch):
    app = Flask(__name__)
    engine = create_engine('sqlite://')
    slow_requests.install(app, engine)
    logger = Mock()
    times = [0, .1, .2, .3, .5, .6, .9, 1, 2, 3]
    monkeypatch.setattr(slow_requests, 'perf_counter', iter(times).__next__)
    with engine.connect() as conn:
        conn.execute(text('select 1'))
        with app.test_request_context('/missing'):
            slow_requests.start()
            conn.execute(text("select 'private'"))
            with pytest.raises(OperationalError):
                conn.execute(text('select * from nonexistent'))
            render_template_string('ok')
            slow_requests.finish(logger, 404)
    with app.test_request_context('/other'):
        slow_requests.start()
        slow_requests.finish(logger, 200)
    first, second = [args[0] % args[1:] for args, _ in logger.warning.call_args_list]
    assert 'route=unmatched' in first and 'private' not in first
    assert 'sql_count=2 sql_ms=300.0 max_sql_ms=200.0 render_ms=300.0' in first
    assert 'sql_count=0 sql_ms=0.0 max_sql_ms=0.0 render_ms=0.0' in second


def test_flask_hooks(app_ctx, monkeypatch):
    logger = Mock()
    monkeypatch.setattr(app_ctx.application.logger, 'warning', logger.warning)
    monkeypatch.setattr(slow_requests, 'SLOW_SECONDS', 0)
    response = app_ctx.application.test_client().get('/login?token=private')
    assert response.status_code == 200
    lines = [args[0] % args[1:] for args, _ in logger.warning.call_args_list
             if args[0].startswith('HTTP_SLOW')]
    assert len(lines) == 1
    assert 'route=/login ' in lines[0] and 'private' not in lines[0]
