"""Discord Webhook 通知"""
import requests

from lib.logger import get_logger

logger = get_logger('Discord')

MAX_CONTENT_LENGTH = 2000


def notify(webhook_url: str, message: str, timeout: int = 10) -> bool:
    """發送訊息；失敗只記錄日誌，不影響收集流程"""
    if len(message) > MAX_CONTENT_LENGTH:
        message = message[:MAX_CONTENT_LENGTH - 1] + '…'
    try:
        response = requests.post(webhook_url, json={'content': message}, timeout=timeout)
    except requests.RequestException as error:
        # 例外訊息可能包含 webhook 網址，只記錄類型
        logger.error(f"通知發送失敗: {type(error).__name__}")
        return False
    if not response.ok:
        logger.error(f"通知發送失敗: HTTP {response.status_code}")
    return response.ok
