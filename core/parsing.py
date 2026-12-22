"""
各平台共用的解析工具

所有時間一律輸出「不帶時區的 UTC datetime」，與資料庫既有的 created_at 一致。
"""
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Union

# 大於此值的數字時間戳視為毫秒（以秒計相當於西元 5138 年）
_MILLISECOND_THRESHOLD = 1e11

_DATETIME_FORMATS = (
    '%a %b %d %H:%M:%S %z %Y',    # Twitter: Wed Feb 05 06:17:13 +0000 2025
    '%A, %d %B %Y at %H:%M',      # Facebook: Tuesday, 14 October 2025 at 18:40
    '%B %Y',                      # Twitter 加入日期: December 2020
)

_DATE_FORMATS = ('%Y-%m-%d', '%Y/%m/%d', '%Y-%m', '%Y/%m', '%Y')

_RELATIVE_DAYS = {'day': 1, 'week': 7, 'month': 30, 'year': 365}
_RELATIVE_PATTERN = re.compile(r'^(\d+)\s+(day|week|month|year)s?$', re.IGNORECASE)


def dump_raw(raw: Dict[str, Any]) -> str:
    """將原始資料轉為 JSON 字串保存"""
    return json.dumps(raw, ensure_ascii=False)


def first(raw: Dict[str, Any], *keys: str, default: Any = None) -> Any:
    """依序回傳第一個有值（truthy）的欄位"""
    for key in keys:
        value = raw.get(key)
        if value:
            return value
    return default


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def parse_datetime(value: Union[None, int, float, str, datetime]) -> Optional[datetime]:
    """將時間戳（秒或毫秒）、ISO 8601 或各平台的文字日期轉為 UTC；無法解析時回傳 None"""
    if value is None or value == '' or isinstance(value, bool):
        return None

    if isinstance(value, (int, float)):
        seconds = value / 1000 if abs(value) > _MILLISECOND_THRESHOLD else value
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            return None

    parsed = value if isinstance(value, datetime) else _parse_datetime_text(str(value).strip())
    if parsed is None:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _parse_datetime_text(text: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        pass
    text = text.replace('Joined ', '')
    for fmt in _DATETIME_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def parse_date(text: str) -> datetime:
    """
    解析使用者輸入的日期

    支援 YYYY-MM-DD、YYYY-MM、YYYY（分隔符號可用 /）、ISO 8601，
    以及 "7 days"、"2 months" 等相對時間（1 個月以 30 天、1 年以 365 天計）。
    無法解析時丟出 ValueError，避免時間條件被默默忽略。
    """
    text = text.strip()
    match = _RELATIVE_PATTERN.match(text)
    if match:
        amount, unit = int(match.group(1)), match.group(2).lower()
        return utc_now() - timedelta(days=amount * _RELATIVE_DAYS[unit])

    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    parsed = parse_datetime(text)
    if parsed is None:
        raise ValueError(f"無法解析日期格式: {text}")
    return parsed


def normalize_hashtags(value: Union[str, Iterable[Any]]) -> List[str]:
    """將單一、逗號分隔或列表形式的 hashtag 統一為不含 # 的列表（去除空值與重複）"""
    parts = value.split(',') if isinstance(value, str) else [str(item) for item in value]
    tags = [part.strip().lstrip('#').strip() for part in parts]
    return list(dict.fromkeys(tag for tag in tags if tag))


def extract_hashtags(text: Optional[str]) -> List[str]:
    """從文字內容中提取 hashtag"""
    return re.findall(r'#(\w+)', text) if text else []


def image_extension(url: str) -> str:
    """由 URL 判斷圖片副檔名，預設 jpg"""
    lowered = url.lower()
    for ext in ('png', 'gif', 'webp'):
        if f'.{ext}' in lowered:
            return ext
    return 'jpg'
