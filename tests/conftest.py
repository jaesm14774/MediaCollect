"""測試不連線外部服務；資料皆為虛構"""
import os
import tempfile
from pathlib import Path

import pytest

from lib import logger as logger_module

# 必須在載入其他模組之前設定，避免測試訊息寫進正式日誌
os.environ['LOG_DB_NAME'] = ''
logger_module.LOG_DIR = Path(tempfile.mkdtemp(prefix='mediacollect-test-'))

from core.apify_runner import ActorResult  # noqa: E402
from core.crawler import SocialMediaCrawler  # noqa: E402
from core.errors import StorageError  # noqa: E402
from lib.media_downloader import DownloadStatus  # noqa: E402


class FakeRunner:
    """依 Actor ID 回傳預先設定的結果；值為例外時丟出"""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def run(self, actor_id, run_input, timeout=300):
        self.calls.append((actor_id, run_input))
        response = self.responses.get(actor_id, [])
        if isinstance(response, Exception):
            raise response
        return response if isinstance(response, ActorResult) else ActorResult(items=response)


class FakeDownloader:
    def __init__(self, status=DownloadStatus.DOWNLOADED):
        self.status = status
        self.paths = []

    def download(self, url, file_path):
        self.paths.append(file_path)
        return self.status


class FakeDatabase:
    def __init__(self, fail=False):
        self.fail = fail
        self.saved = []
        self.history = []
        self.known = {}      # {(種類, 帳號): 已收集的 ID}
        self.attempts = {}   # {目標: 上次嘗試的時間}
        self.profiles = {}   # {帳號: 上次儲存使用者資料的時間}

    def save_result(self, result):
        if self.fail:
            raise StorageError('寫入 social_posts 失敗')
        self.saved.append(result)

    def save_history(self, result, target=None):
        self.history.append((target or result.target, result.success, result.error_message))

    def get_known_extra_ids(self, platform, kind, username):
        return self.known.get((kind, username), set())

    def get_last_attempt(self, platform, target):
        return self.attempts.get(target)

    def get_last_profile_time(self, platform, username):
        return self.profiles.get(username)

    def close(self):
        pass


@pytest.fixture
def make_crawler(monkeypatch, tmp_path):
    def make(responses, fail_db=False, download=DownloadStatus.DOWNLOADED):
        monkeypatch.setattr('core.base_collector.MediaDownloader', lambda: FakeDownloader(download))
        messages = []
        crawler = SocialMediaCrawler(
            db=FakeDatabase(fail_db), runner=FakeRunner(responses),
            media_folder=str(tmp_path), notifier=messages.append,
        )
        crawler.messages = messages
        return crawler
    return make
