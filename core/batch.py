"""批次執行策略：逐一、多執行緒或多進程"""
import random
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from config.platform_config import (
    BATCH_DELAY_MAX, BATCH_DELAY_MIN, BATCH_SIZE, MAX_DELAY, MIN_DELAY,
)
from core.data_models import BaseResult
from lib.logger import get_logger

logger = get_logger('Batch')


class Task(NamedTuple):
    platform: str
    username: str
    prefetched: Optional[Dict[str, Any]] = None  # 批次開始前已抓取的內容；會傳給子進程


@dataclass(frozen=True)
class Outcome:
    """單一目標的收集摘要（不含貼文內容，可在進程間傳遞）"""
    platform: str
    target: str
    success: bool
    errors: Tuple[str, ...] = ()
    post_count: int = 0
    story_count: int = 0

    @classmethod
    def from_result(cls, result: BaseResult) -> 'Outcome':
        return cls(
            platform=result.platform.value, target=result.target, success=result.success,
            errors=tuple(result.errors), post_count=len(result.posts), story_count=len(result.stories),
        )

    @property
    def is_partial(self) -> bool:
        return self.success and bool(self.errors)


Collect = Callable[[Task], Outcome]


def run_sequential(tasks: List[Task], collect: Collect) -> List[Outcome]:
    outcomes = []
    for index, task in enumerate(tasks):
        if index:
            is_batch_end = index % BATCH_SIZE == 0
            _sleep(random.uniform(MIN_DELAY, MAX_DELAY)
                   + (random.uniform(BATCH_DELAY_MIN, BATCH_DELAY_MAX) if is_batch_end else 0))
        outcomes.append(collect(task))
    return outcomes


def run_threads(tasks: List[Task], collect: Collect, workers: int) -> List[Outcome]:
    def collect_with_delay(task: Task) -> Outcome:
        time.sleep(random.uniform(1, 3))  # 錯開同時啟動的請求
        return collect(task)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return list(pool.map(collect_with_delay, tasks))


def run_processes(
    tasks: List[Task], collect: Collect, workers: Optional[int] = None,
    initializer: Optional[Callable[..., None]] = None, initargs: tuple = (),
) -> List[Outcome]:
    """collect 與 initializer 必須是模組層級的函式，才能傳給子進程"""
    with ProcessPoolExecutor(max_workers=workers, initializer=initializer, initargs=initargs) as pool:
        return list(pool.map(collect, tasks))


def _sleep(seconds: float) -> None:
    logger.info(f"等待 {seconds:.0f} 秒...")
    time.sleep(seconds)
