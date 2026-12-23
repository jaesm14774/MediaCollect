"""
收集器框架

BaseCollector      取資料、解析、下載媒體的共用功能
UserCollector      使用者收集流程；平台只需實作 fetch_profile() 與 steps()
HashtagCollector   Hashtag 收集流程；平台只需實作 fetch_hashtag_posts()
ExtraCollector     使用者補充內容（例如精選）；平台只需實作 fetch()

平台程式只描述「呼叫哪個 Actor、如何解析」，錯誤處理、部分失敗判定與下載都在此處理。
"""
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import AbstractSet, Any, Callable, ClassVar, Dict, Iterable, List, Optional, TypeVar, Union

from core.apify_runner import ActorResult, ApifyRunner, get_default_runner
from core.data_models import (
    CollectionResult, ExtraResult, HashtagCollectionResult, HashtagPost, MediaItem, MediaType,
    PlatformType, PlatformUser, SocialPost,
)
from core.errors import CollectError, FetchError
from core.options import CollectOptions
from core.parsing import image_extension, normalize_hashtags
from lib.logger import get_logger
from lib.media_downloader import DownloadStatus, MediaDownloader

logger = get_logger('Collector')

T = TypeVar('T')
Parser = Callable[[Dict[str, Any]], Optional[T]]
Prefetched = Dict[str, ActorResult]  # {Actor ID: 該使用者的結果}


@dataclass
class CollectStep:
    """使用者收集流程中的一個步驟"""
    label: str
    fetch: Callable[[], List[SocialPost]]
    is_story: bool = False


@dataclass
class DownloadSummary:
    downloaded: int = 0
    existing: int = 0
    failed: List[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.downloaded + self.existing + len(self.failed)


class BaseCollector(ABC):
    """資料來源、解析與媒體下載的共用功能"""

    platform: ClassVar[PlatformType]
    # 圖片是否依網址決定副檔名；False 時一律存成 jpg
    detect_image_extension: ClassVar[bool] = False

    def __init__(
        self,
        runner: Optional[ApifyRunner] = None,
        downloader: Optional[MediaDownloader] = None,
    ):
        self.runner = runner or get_default_runner()
        self.downloader = downloader or MediaDownloader()
        self._errors: List[str] = []

    @property
    @abstractmethod
    def media_folder(self) -> str:
        """媒體儲存的子資料夾名稱"""

    def run_actor(self, actor_id: str, run_input: Dict[str, Any]) -> ActorResult:
        return self.runner.run(actor_id, run_input)

    def fetch_items(self, actor_id: str, run_input: Dict[str, Any], parser: Parser) -> List[T]:
        """
        執行 Actor 並逐筆解析；parser 回傳 None 表示略過該筆

        完全沒有可用資料且來源回報錯誤時丟出 FetchError；
        取得部分資料時保留資料，並將錯誤記入本次結果。
        """
        result = self.run_actor(actor_id, run_input)
        if result.error and not result.items:
            raise FetchError(result.error)
        if result.error:
            self._errors.append(result.error)

        parsed, failures = [], []
        for raw in result.items:
            try:
                item = parser(raw)
            except Exception as error:
                logger.exception(f"{actor_id} 解析失敗")
                failures.append(f"{type(error).__name__}: {error}")
                continue
            if item is not None:
                parsed.append(item)

        if failures:
            self._errors.append(f"{actor_id} 有 {len(failures)} 筆解析失敗（{failures[0]}）")
        elif result.items and not parsed:
            # 欄位改名時，每一筆都會因為缺少 ID 被略過
            self._errors.append(f"{actor_id} 回傳 {len(result.items)} 筆，但格式無法辨識")
        skipped = len(result.items) - len(parsed) - len(failures)
        if skipped:
            logger.info(f"{actor_id} 略過 {skipped}/{len(result.items)} 筆（缺少 ID 等必要欄位）")
        return parsed

    def download_media(self, posts: Iterable[SocialPost], save_dir: str) -> DownloadSummary:
        """下載貼文媒體至 <save_dir>/<media_folder>/<post_id>_<index>.<ext>"""
        folder = os.path.join(save_dir, self.media_folder)
        summary = DownloadSummary()
        for post in posts:
            for index, media in enumerate(post.media_items):
                name = f"{post.post_id}_{index}.{self._extension(media)}"
                path = os.path.join(folder, name)
                status = self.downloader.download(media.url, path)
                if status is DownloadStatus.FAILED:
                    summary.failed.append(name)
                    continue
                media.local_path = path
                if status is DownloadStatus.DOWNLOADED:
                    summary.downloaded += 1
                else:
                    summary.existing += 1
        return summary

    def _extension(self, media: MediaItem) -> str:
        if media.media_type == MediaType.VIDEO:
            return 'mp4'
        return image_extension(media.url) if self.detect_image_extension else 'jpg'


class UserCollector(BaseCollector):
    """使用者資料收集流程"""

    supports_time_range: ClassVar[bool] = True

    def __init__(
        self, username: str, prefetched: Optional[Prefetched] = None, skip_profile: bool = False,
        **kwargs: Any,
    ):
        super().__init__(**kwargs)
        self.username = username
        self.prefetched = prefetched or {}
        self.skip_profile = skip_profile  # 近期已抓過使用者資料，本次只抓內容

    @classmethod
    def prefetch(
        cls, usernames: List[str], options: CollectOptions, runner: ApifyRunner
    ) -> Dict[str, Prefetched]:
        """
        批次開始前，一次抓取多位使用者的內容；回傳 {使用者名稱: 預先抓取的結果}

        適用於每次啟動都要收費的 Actor。失敗時應回傳帶有 error 的 ActorResult，不要丟出例外。
        """
        return {}

    def run_actor(self, actor_id: str, run_input: Dict[str, Any]) -> ActorResult:
        """已預先抓取的內容直接使用，不再呼叫 Actor"""
        if actor_id in self.prefetched:
            return self.prefetched[actor_id]
        return super().run_actor(actor_id, run_input)

    @property
    def media_folder(self) -> str:
        return self.username

    @abstractmethod
    def fetch_profile(self) -> Optional[PlatformUser]:
        """抓取使用者資料；查無此人時回傳 None"""

    @abstractmethod
    def steps(self, options: CollectOptions) -> List[CollectStep]:
        """依參數列出要抓取的內容"""

    def fetch_one(self, actor_id: str, run_input: Dict[str, Any], parser: Parser) -> Optional[T]:
        items = self.fetch_items(actor_id, run_input, parser)
        return items[0] if items else None

    def collect_all(self, options: Optional[CollectOptions] = None) -> CollectionResult:
        """
        執行完整收集流程

        使用者資料抓取失敗即視為整體失敗；個別步驟失敗只記入 errors，其餘步驟照常執行。
        略過使用者資料時，所有步驟都失敗才視為整體失敗。
        """
        options = options or CollectOptions.for_platform(self.platform.value)
        self._errors = []
        result = CollectionResult(
            platform=self.platform, success=False, username=self.username,
            errors=self._errors, started_at=datetime.now(),
        )
        tag = f"[{self.platform.value}] {self.username}"
        if not self.supports_time_range and (options.posts_newer_than or options.posts_older_than):
            logger.warning(f"{tag} 平台不支援時間篩選，將忽略時間條件")

        if not self.skip_profile:
            try:
                result.user = self.fetch_profile()
                if result.user is None and not self._errors:
                    self._errors.append("查無使用者資料")
            except Exception as error:
                self._record('使用者資料', error)

        if self.skip_profile or result.user is not None:
            steps = self.steps(options)
            failed = 0
            for step in steps:
                try:
                    items = step.fetch()
                except Exception as error:
                    self._record(step.label, error)
                    failed += 1
                    continue
                (result.stories if step.is_story else result.posts).extend(items)
                logger.info(f"{tag} {step.label}: {len(items)} 筆")
            result.success = result.user is not None or not steps or failed < len(steps)

        result.finished_at = datetime.now()
        return result

    def _record(self, label: str, error: Exception) -> None:
        if not isinstance(error, FetchError):
            logger.exception(f"{label}抓取時發生未預期的錯誤")
        self._errors.append(f"{label}: {error}")


class HashtagCollector(BaseCollector):
    """Hashtag 收集流程"""

    # 資料來源能否直接依時間範圍查詢；False 時由呼叫端在取得資料後過濾
    supports_time_range: ClassVar[bool] = False

    def __init__(
        self,
        hashtag: Union[str, List[str]],
        results_type: str = 'posts',
        results_limit: int = 50,
        **kwargs: Any,
    ):
        super().__init__(**kwargs)
        self.hashtags = normalize_hashtags(hashtag)
        if not self.hashtags:
            raise CollectError("Hashtag 不能為空")
        if results_limit < 1:  # 部分 Actor 將 0 視為沒有上限，會產生大量費用
            raise CollectError("結果數量必須大於 0")
        self.results_type = results_type
        self.results_limit = results_limit

    @property
    def media_folder(self) -> str:
        return f"hashtag_{self.hashtags[0]}"

    @abstractmethod
    def fetch_hashtag_posts(
        self, start_date: Optional[str] = None, end_date: Optional[str] = None
    ) -> List[HashtagPost]:
        """抓取 hashtag 貼文；日期（YYYY-MM-DD）僅在 supports_time_range 為 True 時傳入"""

    def collect_hashtag(
        self, start_date: Optional[str] = None, end_date: Optional[str] = None
    ) -> HashtagCollectionResult:
        self._errors = []
        result = HashtagCollectionResult(
            platform=self.platform, success=False, hashtag=','.join(self.hashtags),
            errors=self._errors, started_at=datetime.now(),
        )
        try:
            result.posts = self.fetch_hashtag_posts(start_date, end_date)
            result.success = True
            if not result.posts:
                logger.warning(f"沒有找到 hashtag 貼文: {result.hashtag}")
        except Exception as error:
            if not isinstance(error, FetchError):
                logger.exception("Hashtag 抓取時發生未預期的錯誤")
            self._errors.append(str(error))
        result.finished_at = datetime.now()
        return result


class ExtraCollector(BaseCollector):
    """不必每天抓取的使用者補充內容"""

    kind: ClassVar[str]
    is_story: ClassVar[bool] = False

    def __init__(
        self, username: str, known_ids: AbstractSet[str] = frozenset(), full: bool = False, **kwargs: Any
    ):
        super().__init__(**kwargs)
        self.username = username
        self.known_ids = known_ids  # 資料庫已有的項目，用來避免重複付費
        self.full = full            # 不受數量上限限制，補抓全部舊內容

    @property
    def media_folder(self) -> str:
        return self.username

    @abstractmethod
    def fetch(self) -> List[SocialPost]:
        """抓取尚未收集的內容"""

    def collect(self) -> ExtraResult:
        self._errors = []
        result = ExtraResult(
            platform=self.platform, success=False, kind=self.kind, username=self.username,
            errors=self._errors, started_at=datetime.now(),
        )
        try:
            items = self.fetch()
            (result.stories if self.is_story else result.posts).extend(items)
            result.success = True
        except Exception as error:
            if not isinstance(error, FetchError):
                logger.exception(f"{self.kind} 抓取時發生未預期的錯誤")
            self._errors.append(str(error))
        result.finished_at = datetime.now()
        return result
