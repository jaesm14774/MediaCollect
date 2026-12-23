import subprocess
import sys
from contextlib import contextmanager

import pytest
import requests
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import OperationalError

from core.data_models import CollectionResult, ContentType, PlatformType, PlatformUser, SocialPost
from core.database_manager import DatabaseManager
from core.errors import StorageError
from lib import discord_notify, media_downloader
from lib.file_lock import file_lock
from lib.media_downloader import DownloadStatus, MediaDownloader


class FakeEngine:
    def __init__(self, broken_table=None):
        self.broken_table = broken_table
        self.executed = []

    @contextmanager
    def begin(self):
        yield self

    def execute(self, statement, row):
        assert isinstance(row, dict), 'executemany 會讓 pymysql 卡死，必須逐筆執行'
        sql = str(statement.compile(dialect=mysql.dialect()))
        if self.broken_table and f'INTO {self.broken_table} ' in sql:
            raise OperationalError(sql, row, Exception('Data too long'))
        self.executed.append((sql, row))


def make_result():
    def post(text, kind=ContentType.POST):
        return SocialPost(PlatformType.INSTAGRAM, 'P1', kind, '1', 'demo', text=text)
    return CollectionResult(
        platform=PlatformType.INSTAGRAM, success=True, username='demo',
        user=PlatformUser(PlatformType.INSTAGRAM, '1', 'demo'),
        posts=[post('old'), post('new')], stories=[post(None, ContentType.STORY)],
    )


def test_posts_are_upserted_without_deleting():
    engine = FakeEngine()
    DatabaseManager(engine).save_result(make_result())
    sql, row = engine.executed[1]
    assert 'INSERT INTO social_posts' in sql and 'ON DUPLICATE KEY UPDATE' in sql
    assert not any('DELETE' in item[0] for item in engine.executed)
    assert len([item for item, _ in engine.executed if 'INTO social_posts ' in item]) == 1
    assert row['text'] == 'new'
    # 來源沒有提供的互動數據不可清掉既有的值
    assert 'view_count = coalesce(VALUES(view_count), social_posts.view_count)' in sql
    assert 'text = VALUES(text)' in sql


def test_one_broken_table_does_not_block_the_others():
    engine = FakeEngine(broken_table='social_posts')
    with pytest.raises(StorageError, match='Data too long'):
        DatabaseManager(engine).save_result(make_result())
    assert any('INTO social_stories ' in sql for sql, _ in engine.executed)


class FakeResponse:
    def __init__(self, chunks, status=200):
        self.chunks, self.status_code = chunks, status

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        pass

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code), response=self)

    def iter_content(self, size):
        for chunk in self.chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk


@pytest.fixture
def download(monkeypatch, tmp_path):
    calls = []

    def run(*responses):
        queue = list(responses)

        def get(*args, **kwargs):
            calls.append(args)
            return queue.pop(0)

        monkeypatch.setattr(media_downloader.requests, 'get', get)
        downloader = MediaDownloader(retry_count=2, delay_range=(0, 0), retry_delay_range=(0, 0))
        return downloader.download('https://x/a.jpg', str(tmp_path / 'u' / 'a.jpg'))
    run.calls = calls
    run.folder = tmp_path / 'u'
    return run


def test_interrupted_download_leaves_no_file(download):
    broken = FakeResponse([b'half', requests.ConnectionError('reset')])
    assert download(broken, broken) is DownloadStatus.FAILED
    assert list(download.folder.iterdir()) == []


def test_download_retries_then_skips_existing(download):
    assert download(FakeResponse([], 503), FakeResponse([b'ok'])) is DownloadStatus.DOWNLOADED
    assert (download.folder / 'a.jpg').read_bytes() == b'ok'
    assert download() is DownloadStatus.EXISTS


def test_empty_file_is_downloaded_again(download):
    download.folder.mkdir()
    (download.folder / 'a.jpg').touch()
    assert download(FakeResponse([b'ok'])) is DownloadStatus.DOWNLOADED


def test_expired_url_is_not_retried(download):
    assert download(FakeResponse([], 403)) is DownloadStatus.FAILED
    assert len(download.calls) == 1


def test_lock_is_exclusive_and_released(tmp_path):
    path = tmp_path / 'a.lock'
    script = (
        'import sys; from lib.file_lock import *\n'
        'try:\n    with file_lock(sys.argv[1]): pass\n'
        'except AlreadyRunningError: sys.exit(3)'
    )

    def try_lock():
        return subprocess.run([sys.executable, '-c', script, str(path)]).returncode

    with file_lock(path):
        assert try_lock() == 3
    assert try_lock() == 0
    with pytest.raises(RuntimeError):
        with file_lock(path):
            raise RuntimeError
    with file_lock(path):
        pass


def test_notify_never_raises_or_logs_the_webhook(monkeypatch, caplog):
    def fail(url, **kwargs):
        raise requests.ConnectionError(f'cannot reach {url}')
    monkeypatch.setattr(discord_notify.requests, 'post', fail)
    monkeypatch.setattr(discord_notify.logger.parent, 'propagate', True)
    assert discord_notify.notify('https://hook/secret', 'x') is False
    assert 'secret' not in caplog.text
