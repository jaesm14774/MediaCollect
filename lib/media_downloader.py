"""媒體檔案下載"""
import os
import random
import time
from enum import Enum

import requests

from config.platform_config import DOWNLOAD_TIMEOUT, RETRY_COUNT
from lib.logger import get_logger

logger = get_logger('Downloader')

_CHUNK_SIZE = 1024 * 256


class DownloadStatus(Enum):
    DOWNLOADED = 'downloaded'
    EXISTS = 'exists'
    FAILED = 'failed'


class MediaDownloader:
    """下載單一檔案，含重試與隨機延遲"""

    def __init__(
        self,
        retry_count: int = RETRY_COUNT,
        timeout: int = DOWNLOAD_TIMEOUT,
        delay_range: tuple = (0.5, 2.0),
        retry_delay_range: tuple = (2.0, 5.0),
    ):
        self.retry_count = retry_count
        self.timeout = timeout
        self.delay_range = delay_range
        self.retry_delay_range = retry_delay_range

    def download(self, url: str, file_path: str) -> DownloadStatus:
        """下載到 file_path；已有非空檔案時略過"""
        name = os.path.basename(file_path)
        if not url or url == 'None':
            logger.warning(f"下載失敗，沒有媒體網址: {name}")
            return DownloadStatus.FAILED
        if os.path.isfile(file_path) and os.path.getsize(file_path) > 0:
            logger.debug(f"檔案已存在，略過: {name}")
            return DownloadStatus.EXISTS

        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        for attempt in range(1, self.retry_count + 1):
            try:
                size = self._fetch(url, file_path)
                logger.info(f"下載成功: {name} ({size / 1024:.1f} KB)")
                time.sleep(random.uniform(*self.delay_range))
                return DownloadStatus.DOWNLOADED
            except (requests.RequestException, OSError) as error:
                logger.warning(f"下載失敗 ({attempt}/{self.retry_count}) {name}: {error}")
                if not self._is_retryable(error):
                    break
                if attempt < self.retry_count:
                    time.sleep(random.uniform(*self.retry_delay_range))
        return DownloadStatus.FAILED

    def _fetch(self, url: str, file_path: str) -> int:
        """先寫入暫存檔，完整下載後才改名，避免留下會被當成已完成的殘檔"""
        temp_path = f'{file_path}.part'
        try:
            with requests.get(url, timeout=self.timeout, stream=True) as response:
                response.raise_for_status()
                with open(temp_path, 'wb') as handle:
                    for chunk in response.iter_content(_CHUNK_SIZE):
                        handle.write(chunk)
            size = os.path.getsize(temp_path)
            if size == 0:
                raise OSError("伺服器回傳空檔案")
            os.replace(temp_path, file_path)
            return size
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)

    @staticmethod
    def _is_retryable(error: Exception) -> bool:
        """4xx（429 除外）代表網址失效或過期，重試沒有意義"""
        response = getattr(error, 'response', None)
        if response is None:
            return True
        return response.status_code == 429 or response.status_code >= 500
