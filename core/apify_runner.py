"""
Apify Actor 執行層

- TokenPool：挑選剩餘額度最多的 Token，額度用完時換下一個
- ApifyRunner：執行 Actor，並區分「有資料」、「正常無資料」與「失敗」
"""
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Callable, Dict, List, Optional, Tuple

from apify_client import ApifyClient

from config.platform_config import load_apify_tokens
from core.errors import CollectError, FetchError, QuotaExhaustedError
from lib.logger import get_logger

logger = get_logger('Apify')

# Apify 以錯誤訊息表示額度不足；同一情況有多種說法
_QUOTA_MESSAGES = (
    'monthly usage',
    'remaining usage',
    'usage hard limit',
)

# Actor 以「錯誤項目」表示查無資料，屬於正常情況（例如近期沒有新貼文）
_EMPTY_CODES = {'no_items'}


def is_quota_error(error: Exception) -> bool:
    message = str(error).lower()
    return any(text in message for text in _QUOTA_MESSAGES)


@dataclass
class ActorResult:
    """
    Actor 執行結果；error 不為 None 時，items 可能只是部分資料

    error 包含全部錯誤。一次抓取多個帳號時，可改用 user_errors（只影響該帳號）
    與 shared_error（無法歸給特定帳號，例如執行逾時）。
    """
    items: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None
    user_errors: Dict[str, str] = field(default_factory=dict)  # {小寫帳號名稱: 錯誤}
    shared_error: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.user_errors:
            self.shared_error = self.error


class TokenPool:
    """依剩餘額度分配 Token（可跨執行緒共用）"""

    def __init__(self, tokens: List[str], client_factory: Callable[[str], Any] = ApifyClient):
        if not tokens:
            raise CollectError("未設定 Apify Token，請在 .env 填入 APIFY_TOKEN_1")
        self._clients = [client_factory(token) for token in tokens]
        self._order: Optional[List[int]] = None
        self._lock = threading.Lock()

    def acquire(self) -> int:
        """回傳目前可用 Token 的索引"""
        with self._lock:
            if self._order is None:
                self._order = self._rank()
            if not self._order:
                raise QuotaExhaustedError(f"全部 {len(self._clients)} 個 Apify Token 的額度都已用完")
            return self._order[0]

    def client(self, index: int) -> Any:
        return self._clients[index]

    def mark_exhausted(self, index: int, reason: str) -> None:
        with self._lock:
            if self._order and index in self._order:
                self._order.remove(index)
                logger.warning(
                    f"Token #{index + 1} 額度不足，剩餘 {len(self._order)} 個可用（{reason}）"
                )

    def _rank(self) -> List[int]:
        """剩餘額度由多到少排序；已用完的排除，查詢失敗的排在最後"""
        remaining = {index: self._remaining_usd(index) for index in range(len(self._clients))}
        usable = [index for index, value in remaining.items() if value is None or value > 0]
        usable.sort(key=lambda index: -1 if remaining[index] is None else remaining[index], reverse=True)
        logger.info(f"可用的 Apify Token: {len(usable)}/{len(self._clients)}")
        return usable

    def _remaining_usd(self, index: int) -> Optional[float]:
        try:
            limits = self._clients[index].user().limits()
            return limits['limits']['maxMonthlyUsageUsd'] - limits['current']['monthlyUsageUsd']
        except Exception as error:
            logger.warning(f"無法查詢 Token #{index + 1} 的額度: {error}")
            return None


class ApifyRunner:
    """執行 Actor 並回傳資料集內容"""

    def __init__(self, pool: TokenPool):
        self.pool = pool

    def run(self, actor_id: str, run_input: Dict[str, Any], timeout: int = 300) -> ActorResult:
        """
        執行 Actor

        額度不足時自動換 Token；其他呼叫錯誤丟出 FetchError，
        避免呼叫端把失敗誤認為「沒有資料」。
        """
        while True:
            index = self.pool.acquire()
            client = self.pool.client(index)
            logger.info(f"呼叫 Actor: {actor_id}（Token #{index + 1}）")
            logger.debug(f"輸入參數: {run_input}")
            started = time.monotonic()
            try:
                run = client.actor(actor_id).call(run_input=run_input, timeout_secs=timeout)
                if run is None:
                    raise FetchError(f"{actor_id} 沒有回傳執行結果")
                items = list(client.dataset(run['defaultDatasetId']).iterate_items())
            except FetchError:
                raise
            except Exception as error:
                if is_quota_error(error):
                    self.pool.mark_exhausted(index, str(error)[:80])
                    continue
                raise FetchError(f"{actor_id} 呼叫失敗: {error}") from error

            result = classify(actor_id, run.get('status'), items)
            # 執行編號可用來在 Apify Console 查看該次執行的細節
            detail = f"耗時 {time.monotonic() - started:.0f} 秒，Apify 執行編號 {run.get('id')}"
            if result.error:
                logger.warning(f"{result.error}（取得 {len(result.items)} 筆，{detail}）")
            else:
                logger.info(f"{actor_id} 取得 {len(result.items)} 筆資料（{detail}）")
            return result


def classify(actor_id: str, status: Optional[str], raw_items: List[Any]) -> ActorResult:
    """將資料集內容分為有效資料、可忽略的狀態訊息與錯誤"""
    items: List[Dict[str, Any]] = []
    errors: List[Tuple[str, str]] = []  # (小寫帳號名稱, 訊息)；沒有指明帳號時名稱為空字串
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        code = item.get('error') or item.get('errorCode')
        if code or item.get('type') == 'error':
            if code not in _EMPTY_CODES:
                detail = item.get('errorDescription') or item.get('errorMessage') or item.get('message')
                message = ': '.join(str(part) for part in (code or 'error', detail) if part)
                errors.append((str(item.get('username') or '').lower(), message))
        elif item.get('type') not in ('status', 'notice'):
            items.append(item)

    if status != 'SUCCEEDED':
        errors.insert(0, ('', f"執行狀態 {status}"))

    def describe(messages: List[str]) -> Optional[str]:
        return f"{actor_id} 回報錯誤: {'; '.join(dict.fromkeys(messages))}" if messages else None

    return ActorResult(
        items=items,
        error=describe([message for _, message in errors]),
        user_errors={
            user: describe([message for name, message in errors if name == user])
            for user in dict.fromkeys(name for name, _ in errors if name)
        },
        shared_error=describe([message for name, message in errors if not name]),
    )


@lru_cache(maxsize=1)
def get_default_runner() -> ApifyRunner:
    """同一進程共用一個 runner，Token 額度只需查詢一次"""
    return ApifyRunner(TokenPool(load_apify_tokens()))
