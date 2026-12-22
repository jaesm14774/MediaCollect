import logging
import time
from contextlib import contextmanager
from datetime import datetime

import pytest
from sqlalchemy.exc import OperationalError

import batch_time_collector
import main
from config.platform_config import APIFY_ACTORS
from core import run_log
from core.batch import Outcome
from core.errors import CollectError
from core.run_log import DatabaseLogHandler, log_target, track_run
from lib.logger import ROOT_NAME, get_logger

logger = get_logger('Test')


class FakeEngine:
    """記錄執行過的 SQL；down 為 True 時模擬資料庫中斷"""

    def __init__(self, down=False):
        self.down = down
        self.executed = []
        self.lastrowid, self.rowcount = 7, 0

    @contextmanager
    def begin(self):
        if self.down:
            raise OperationalError('SELECT 1', {}, Exception('connection refused'))
        yield self

    def execute(self, statement, row):
        self.executed.append((str(statement), row))
        return self

    def dispose(self):
        pass

    def rows(self, sql):
        return [row for statement, row in self.executed if sql in statement]

    @property
    def logs(self):
        return self.rows('INSERT INTO mediacollect_logs')

    @property
    def finished(self):
        return self.rows('SET status = :status')


@pytest.fixture
def engine(monkeypatch):
    fake = FakeEngine()
    monkeypatch.setattr(run_log, 'LOG_DB_NAME', 'logs')
    monkeypatch.setattr(run_log, '_create_engine', lambda: fake)
    monkeypatch.setattr(run_log, 'FLUSH_SECONDS', 0.01)
    yield fake
    assert not run_log._handlers(), '執行結束後必須移除 handler'


def outcome(success=True, errors=()):
    return Outcome('instagram', 'demo', success, errors, post_count=2, story_count=1)


def test_run_and_its_logs_are_recorded(engine):
    with track_run('main.py', 'single', {'username': 'demo', 'post_limit': None}) as run:
        with log_target('instagram', 'demo'):
            logger.debug('抓取中')
        run.outcomes = [outcome(), outcome(errors=('x',))]
    started = engine.rows('INSERT INTO mediacollect_runs')[0]
    assert started['arguments'] == '{"username": "demo"}'
    row = next(row for row in engine.logs if row['message'] == '抓取中')
    assert (row['run_id'], row['component'], row['platform'], row['target']) == (7, 'Test', 'instagram', 'demo')
    assert isinstance(row['logged_at'], datetime)
    summary = engine.finished[0]
    assert (summary['status'], summary['success_count'], summary['partial_count']) == ('partial', 1, 1)
    assert (summary['post_count'], summary['story_count']) == (4, 2)


@pytest.mark.parametrize('outcomes, status', [
    ([outcome()], 'success'),
    ([outcome(), outcome(success=False, errors=('x',))], 'failed'),
])
def test_status_follows_the_outcomes(engine, outcomes, status):
    with track_run('main.py', 'daily', {}) as run:
        run.outcomes = outcomes
    assert engine.finished[0]['status'] == status


@pytest.mark.parametrize('error, status', [(RuntimeError('boom'), 'crashed'), (KeyboardInterrupt(), 'interrupted')])
def test_unexpected_exit_is_recorded_and_raised(engine, error, status):
    with pytest.raises(type(error)):
        with track_run('main.py', 'daily', {}):
            raise error
    assert engine.finished[0]['status'] == status
    if status == 'crashed':
        row = next(row for row in engine.logs if row['level'] == 'CRITICAL')
        assert 'RuntimeError: boom' in row['traceback']


def test_entry_point_records_crashes_and_handled_errors(engine, make_crawler, monkeypatch, tmp_path):
    def broken():
        raise RuntimeError('boom')
    crawler = make_crawler({})
    monkeypatch.setattr(main, 'SocialMediaCrawler', broken)
    monkeypatch.setattr(main, 'LOCK_FILE', tmp_path / 'test.lock')
    with pytest.raises(RuntimeError):
        main.main(['--mode', 'all'])

    monkeypatch.setattr(main, 'SocialMediaCrawler', lambda: crawler)
    assert main.main(['--mode', 'daily', '--accounts-file', str(tmp_path / 'missing.txt')]) == 1
    assert [row['status'] for row in engine.finished] == ['crashed', 'failed']
    assert '找不到帳號清單' in engine.finished[1]['error_message']


TIME_SPLIT = ['--platform', 'instagram', '--hashtag', 'sun', '--start-time', '2025-01', '--end-time', '2025-03']


def test_time_split_run_is_recorded(engine, make_crawler, monkeypatch):
    post = {'shortCode': 'P1', 'displayUrl': 'https://x/1.jpg', 'timestamp': '2025-01-15T00:00:00Z'}
    crawler = make_crawler({APIFY_ACTORS['instagram']['hashtag']: [post]})
    monkeypatch.setattr(batch_time_collector, 'SocialMediaCrawler', lambda: crawler)
    assert batch_time_collector.main(TIME_SPLIT) == 0
    assert engine.rows('INSERT INTO mediacollect_runs')[0]['mode'] == 'time_split'
    assert (engine.finished[0]['status'], engine.finished[0]['post_count']) == ('success', 1)
    assert 'hashtag_sun' in {row['target'] for row in engine.logs}


def test_time_split_failure_is_recorded(engine, monkeypatch):
    def broken():
        raise CollectError('缺少資料庫設定')
    monkeypatch.setattr(batch_time_collector, 'SocialMediaCrawler', broken)
    assert batch_time_collector.main(TIME_SPLIT) == 1
    assert (engine.finished[0]['status'], engine.finished[0]['error_message']) == ('failed', '缺少資料庫設定')


def test_unavailable_database_does_not_stop_the_run(engine):
    engine.down = True
    with track_run('main.py', 'daily', {}) as run:
        run.outcomes = [outcome()]
    assert run.status == 'success' and engine.executed == []


def test_logs_survive_a_short_outage(engine):
    handler = DatabaseLogHandler(engine, 1)
    logging.getLogger(ROOT_NAME).addHandler(handler)
    try:
        engine.down = True
        logger.info('中斷期間')
        handler.write_queued()
        engine.down = False
    finally:
        logging.getLogger(ROOT_NAME).removeHandler(handler)
        handler.stop()
    assert [row['message'] for row in engine.logs] == ['中斷期間']
    assert handler.lost == 0


def test_heartbeat_continues_while_nothing_is_logged(engine, monkeypatch):
    monkeypatch.setattr(run_log, 'HEARTBEAT_SECONDS', 0.02)
    handler = DatabaseLogHandler(engine, 1)
    deadline = time.monotonic() + 5
    while len(engine.rows('SET last_seen_at')) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    handler.stop()
    assert len(engine.rows('SET last_seen_at')) >= 2


def test_long_or_invalid_text_is_made_safe():
    text = run_log._clean('開頭' + 'x' * 500 + '結尾\ud800', 100)
    assert len(text) <= 100
    assert text.startswith('開頭') and text.endswith('結尾?') and '省略' in text
