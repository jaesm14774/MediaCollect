"""
收集流程：抓取 → 儲存 → 下載媒體 → 記錄歷史 → 彙整通知

所有執行方式（逐一、多執行緒、多進程、hashtag 時間切分）都經過這裡。
"""
import logging
import random
from datetime import datetime
from functools import lru_cache, partial
from typing import Callable, Dict, List, Optional, Union

from config.platform_config import DISCORD_WEBHOOK_URL, MEDIA_FOLDER_PATH, get_platform_setting
from core import batch, run_log
from core.apify_runner import ApifyRunner, get_default_runner
from core.base_collector import BaseCollector, Prefetched
from core.batch import Outcome, Task
from core.data_models import (
    BaseResult, CollectionResult, ExtraResult, HashtagCollectionResult, PlatformType,
)
from core.database_manager import DatabaseManager
from core.errors import StorageError
from core.factory import (
    create_collector, create_extra_collector, create_hashtag_collector, get_collector_class,
)
from core.options import CollectOptions
from lib.discord_notify import notify
from lib.logger import get_logger

logger = get_logger('Crawler')


class SocialMediaCrawler:
    """社群媒體收集器的對外入口"""

    def __init__(
        self,
        db: Optional[DatabaseManager] = None,
        runner: Optional[ApifyRunner] = None,
        media_folder: str = MEDIA_FOLDER_PATH,
        notifier: Optional[Callable[[str], object]] = None,
    ):
        self.runner = runner or get_default_runner()
        self.db = db or DatabaseManager.from_env()
        self.media_folder = media_folder
        if notifier is None and DISCORD_WEBHOOK_URL:
            notifier = partial(notify, DISCORD_WEBHOOK_URL)
        self.notifier = notifier

    def __enter__(self) -> 'SocialMediaCrawler':
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def close(self) -> None:
        self.db.close()

    # ------------------------------------------------------------------
    # 單一目標
    # ------------------------------------------------------------------

    def collect_user(
        self, platform: str, username: str, options: Optional[CollectOptions] = None,
        prefetched: Optional[Prefetched] = None,
    ) -> CollectionResult:
        """收集單一使用者；options 省略時使用平台設定，prefetched 為批次已先抓取的內容"""
        with run_log.log_target(platform, username):
            logger.info(f"[{platform}] 開始收集使用者: {username}")
            collector = create_collector(
                platform, username, runner=self.runner, prefetched=prefetched,
                skip_profile=self._has_recent_profile(platform, username))
            result = collector.collect_all(options or CollectOptions.for_platform(platform))
            self._persist(result, collector, get_platform_setting(platform, 'download_media', True))
            return result

    def _has_recent_profile(self, platform: str, username: str) -> bool:
        """平台設定 profile_interval_days 時，間隔天數內不重複抓取使用者資料"""
        interval_days = get_platform_setting(platform, 'profile_interval_days')
        if not interval_days:
            return False
        last = self.db.get_last_profile_time(platform, username)
        return last is not None and (datetime.now().date() - last.date()).days < interval_days

    def collect_hashtag(
        self,
        platform: str,
        hashtag: Union[str, List[str]],
        results_type: str = 'posts',
        results_limit: int = 50,
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
    ) -> HashtagCollectionResult:
        """收集 hashtag；指定 start 與 end 時只保留 [start, end) 之間的貼文"""
        name = hashtag if isinstance(hashtag, str) else ','.join(hashtag)
        with run_log.log_target(platform, f'hashtag_{name}'):
            return self._collect_hashtag(platform, hashtag, results_type, results_limit, start, end)

    def _collect_hashtag(
        self, platform: str, hashtag: Union[str, List[str]], results_type: str, results_limit: int,
        start: Optional[datetime], end: Optional[datetime],
    ) -> HashtagCollectionResult:
        logger.info(f"[{platform}] 開始收集 hashtag: {hashtag}")
        collector = create_hashtag_collector(
            platform, hashtag, runner=self.runner,
            results_type=results_type, results_limit=results_limit,
        )
        if start is None or end is None:
            result = collector.collect_hashtag()
            self._persist(result, collector)
            return result

        if collector.supports_time_range:
            result = collector.collect_hashtag(f'{start:%Y-%m-%d}', f'{end:%Y-%m-%d}')
        else:
            result = collector.collect_hashtag()
            fetched = len(result.posts)
            result.posts = [
                post for post in result.posts if post.created_at and start <= post.created_at < end
            ]
            logger.info(f"時間過濾: {fetched} -> {len(result.posts)} 篇")
        self._persist(result, collector, history_target=f'{result.target}_{start:%Y%m%d}_{end:%Y%m%d}')
        return result

    def _persist(
        self,
        result: BaseResult,
        collector: BaseCollector,
        download_media: bool = True,
        history_target: Optional[str] = None,
    ) -> None:
        """儲存、下載並記錄歷史；過程中的失敗都會反映在 result"""
        if result.success:
            try:
                self.db.save_result(result)
            except StorageError as error:
                result.success = False
                result.errors.append(str(error))
            # 媒體網址會過期，資料庫寫入失敗時仍然先下載
            if download_media:
                summary = collector.download_media([*result.posts, *result.stories], self.media_folder)
                logger.info(
                    f"媒體: 新下載 {summary.downloaded}、已存在 {summary.existing}、失敗 {len(summary.failed)}")
                if summary.failed:
                    result.errors.append(
                        f"媒體下載失敗 {len(summary.failed)}/{summary.total}: {', '.join(summary.failed[:3])}")
        try:
            self.db.save_history(result, history_target)
        except StorageError as error:
            result.errors.append(str(error))
        logger.log(logging.WARNING if result.errors else logging.INFO, str(result))

    # ------------------------------------------------------------------
    # 批次
    # ------------------------------------------------------------------

    def collect_batch(
        self, targets: Dict[str, List[str]], threads: int = 0, processes: int = 0
    ) -> List[Outcome]:
        """
        收集多個平台的使用者，單一使用者失敗不影響其他人

        參數:
            targets: {平台: [使用者名稱, ...]}
            threads: 大於 0 時以多執行緒執行
            processes: 大於 0 時以多進程執行（優先於 threads）
        """
        outcomes = []
        for platform, usernames in targets.items():
            if not usernames:
                logger.warning(f"[{platform}] 沒有要處理的使用者")
                continue
            logger.info(f"[{platform}] 批次收集 {len(usernames)} 個使用者")
            prefetched = get_collector_class(platform).prefetch(
                usernames, CollectOptions.for_platform(platform), self.runner)
            tasks = [
                Task(platform, name, prefetched.get(name))
                for name in random.sample(usernames, len(usernames))
            ]
            if processes:
                outcomes += batch.run_processes(
                    tasks, _collect_in_process, processes,
                    initializer=run_log.join_run, initargs=(run_log.current_run_id(),))
            elif threads:
                outcomes += batch.run_threads(tasks, self._collect_task, threads)
            else:
                outcomes += batch.run_sequential(tasks, self._collect_task)
        return outcomes

    def _collect_task(self, task: Task) -> Outcome:
        platform, username, prefetched = task
        try:
            result = self.collect_user(platform, username, prefetched=prefetched)
        except Exception as error:
            with run_log.log_target(platform, username):
                logger.exception(f"[{platform}] 處理 {username} 時發生未預期的錯誤")
            result = CollectionResult(
                platform=PlatformType(platform), success=False, username=username,
                errors=[f"{type(error).__name__}: {error}"],
            )
        return Outcome.from_result(result)

    # ------------------------------------------------------------------
    # 補充內容
    # ------------------------------------------------------------------

    def collect_extras(
        self, targets: Dict[str, List[str]], force: bool = False, full: bool = False
    ) -> List[Outcome]:
        """
        收集不必每天抓取的內容（例如精選），種類與間隔天數見 PLATFORM_SETTINGS 的 extras

        距離上次嘗試未滿間隔天數時略過，失敗也算一次，避免每天重複付費；force 為 True 時一律執行。
        full 為 True 時不限數量，補抓全部舊內容，費用可能很高。
        """
        outcomes = []
        for platform, usernames in targets.items():
            for kind, interval_days in get_platform_setting(platform, 'extras', {}).items():
                for username in usernames:
                    outcome = self._collect_extra_task(
                        platform, kind, username, None if force else interval_days, full)
                    if outcome:
                        outcomes.append(outcome)
        return outcomes

    def _collect_extra_task(
        self, platform: str, kind: str, username: str, interval_days: Optional[int], full: bool
    ) -> Optional[Outcome]:
        failed = ExtraResult(
            platform=PlatformType(platform), success=False, kind=kind, username=username)
        with run_log.log_target(platform, failed.target):
            try:
                if interval_days is not None and not self._is_due(platform, failed.target, interval_days):
                    return None
                return Outcome.from_result(self.collect_extra(platform, kind, username, full))
            except Exception as error:
                logger.exception(f"[{platform}] 收集 {failed.target} 時發生未預期的錯誤")
                failed.errors.append(f"{type(error).__name__}: {error}")
                return Outcome.from_result(failed)

    def _is_due(self, platform: str, target: str, interval_days: int) -> bool:
        last = self.db.get_last_attempt(platform, target)
        return last is None or (datetime.now().date() - last.date()).days >= interval_days

    def collect_extra(
        self, platform: str, kind: str, username: str, full: bool = False
    ) -> ExtraResult:
        logger.info(f"[{platform}] 開始收集 {kind}: {username}")
        known_ids = self.db.get_known_extra_ids(platform, kind, username)
        collector = create_extra_collector(
            platform, kind, username, runner=self.runner, known_ids=known_ids, full=full)
        result = collector.collect()
        self._persist(result, collector, get_platform_setting(platform, 'download_media', True))
        return result

    # ------------------------------------------------------------------
    # 彙整
    # ------------------------------------------------------------------

    def report(self, outcomes: List[Outcome]) -> bool:
        """記錄彙整結果，有失敗時發送一則通知；沒有任何目標整體失敗時回傳 True"""
        failed = [item for item in outcomes if not item.success]
        partial_ = [item for item in outcomes if item.is_partial]
        summary = (
            f"收集完成: 成功 {len(outcomes) - len(failed) - len(partial_)}、"
            f"部分失敗 {len(partial_)}、失敗 {len(failed)}，"
            f"貼文 {sum(item.post_count for item in outcomes)}、"
            f"限時動態 {sum(item.story_count for item in outcomes)}"
        )
        lines = [summary] + [
            f"- [{item.platform}] {item.target} {'部分失敗' if item.success else '失敗'}: "
            f"{'; '.join(item.errors)[:200]}"
            for item in failed + partial_
        ]
        message = '\n'.join(lines)
        if failed or partial_:
            logger.warning(message)
            if self.notifier:
                self.notifier(f"[MediaCollect] {message}")
        else:
            logger.info(message)
        return not failed


@lru_cache(maxsize=1)
def _process_crawler() -> SocialMediaCrawler:
    """每個子進程共用一個 crawler，避免重複建立連線與查詢 Token 額度"""
    return SocialMediaCrawler()


def _collect_in_process(task: Task) -> Outcome:
    try:
        return _process_crawler()._collect_task(task)
    finally:
        run_log.flush()
