"""
系統設定

機敏資訊與路徑來自專案根目錄的 .env；平台行為在此檔調整。
"""
import os
from pathlib import Path
from typing import Any, Dict, List

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / '.env')

# ============================================================================
# 環境變數
# ============================================================================
MAX_APIFY_TOKENS = 20


def load_apify_tokens() -> List[str]:
    """讀取 APIFY_TOKEN_1 ~ APIFY_TOKEN_20"""
    tokens = (os.getenv(f'APIFY_TOKEN_{i}') for i in range(1, MAX_APIFY_TOKENS + 1))
    return [token.strip() for token in tokens if token and token.strip()]


# 相對路徑以專案根目錄為準，不受執行時的工作目錄影響
MEDIA_FOLDER_PATH = str(PROJECT_ROOT / os.getenv('MEDIA_FOLDER_PATH', 'media'))
DISCORD_WEBHOOK_URL = os.getenv('DISCORD_WEBHOOK_URL')
# 執行紀錄所在的資料庫，連線資訊與 DB_* 相同；設為空字串表示只寫入檔案
LOG_DB_NAME = os.getenv('LOG_DB_NAME', 'logs').strip()

# ============================================================================
# 執行紀錄（core/run_log.py）
# ============================================================================
LOG_DB_LEVEL = 'DEBUG'       # 寫入資料庫的最低等級；DEBUG 包含 Actor 的輸入參數
LOG_DB_KEEP_DAYS = 90        # mediacollect_logs 保留天數；mediacollect_runs 永久保留

# ============================================================================
# 各平台收集參數
# limit 設為 0 表示略過該類內容；欄位名稱對應 core/options.py 的 CollectOptions
# ============================================================================
PLATFORM_SETTINGS: Dict[str, Dict[str, Any]] = {
    'instagram': {
        'enabled': True,
        'post_limit': 5,
        'reel_limit': 5,
        'story_limit': None,        # None 表示全部
        'download_media': True,
        # daily 完成後補抓的內容與間隔天數；移除項目即停用（core/crawler.py 的 collect_extras）
        'extras': {'highlights': 7, 'tagged': 7},
        'highlight_limit': 2,       # 只檢查最前面幾個精選；按則收費，每個精選最多 100 則（約 $0.35）
        'tagged_limit': 5,          # 每次抓取的被標記貼文數；Actor 無法篩選日期，舊貼文會重複計費
    },
    'facebook': {
        'enabled': False,
        'post_limit': 10,
        'photo_limit': 0,
        'download_media': True,
        # 時間範圍: "2024-01-01"、"2 months" 或 ISO 時間戳；None 表示不限制
        'posts_newer_than': None,
        'posts_older_than': None,
        'caption_text': False,      # 是否提取影片字幕
    },
    'twitter': {
        'enabled': True,
        'post_limit': 20,           # 免費方案每次最多 20 篇
        'download_media': True,
        'hashtag_sort': 'top',      # Hashtag 搜尋排序: "latest" 或 "top"
    },
    'threads': {
        'enabled': True,
        'post_limit': 50,               # 只對實際取得的篇數收費
        'posts_newer_than': '3 days',   # 按篇收費；重複抓最近幾天，可更新讚數與觀看數
        'profile_interval_days': 7,     # 使用者資料的間隔天數；省略時每次都抓
        'download_media': True,
        'hashtag_sort_by_recent': True,
    },
}

# ============================================================================
# 下載與延遲設定（秒）
# ============================================================================
RETRY_COUNT = 3              # 媒體下載重試次數
DOWNLOAD_TIMEOUT = 30        # 媒體下載超時

MIN_DELAY = 5                # 每個使用者之間
MAX_DELAY = 10
BATCH_SIZE = 3               # 每處理多少個使用者後加長延遲
BATCH_DELAY_MIN = 5
BATCH_DELAY_MAX = 60

# ============================================================================
# Apify Actor ID
# ============================================================================
APIFY_ACTORS: Dict[str, Dict[str, str]] = {
    'instagram': {
        'profile': 'apify/instagram-profile-scraper',
        'post': 'apify/instagram-post-scraper',
        'reel': 'apify/instagram-reel-scraper',
        'story': 'igview-owner/instagram-story-viewer',
        'hashtag': 'apify/instagram-hashtag-scraper',
        'highlight': 'goat255/instagram-stories-highlights-scraper',
        'tagged': 'apify/instagram-tagged-scraper',
    },
    'facebook': {
        'profile': 'apify/facebook-pages-scraper',
        'post': 'apify/facebook-posts-scraper',
        'photo': 'apify/facebook-photos-scraper',
    },
    'twitter': {
        'post': 'danek/twitter-scraper',
        'hashtag': 'pro100chok/x-twitter-all-in-one-scraper',
    },
    'threads': {
        'profile': 'apify/threads-profile-api-scraper',
        'post': 'lergassy/threads-scraper',
        'hashtag': 'watcher.data/search-threads-by-keywords',
    },
}

# ============================================================================
# 欄位值轉換器：資料寫入資料庫前，依欄位名稱轉換值
# ============================================================================
MEDIA_TYPE_NAMES = {1: 'IMAGE', 2: 'VIDEO', 8: 'CAROUSEL', 9: 'ALBUM', 10: 'LIVE', 11: 'STORY'}


def transform_media_type(value):
    """將媒體類型代碼轉為名稱"""
    if value is None:
        return None
    return MEDIA_TYPE_NAMES.get(value, f'UNKNOWN_{value}')


FIELD_TRANSFORMERS = {
    'primary_media_type': transform_media_type,
}


def apply_field_transformers(data: Dict[str, Any]) -> Dict[str, Any]:
    """將字串 "None"/"null" 轉為 None，並套用 FIELD_TRANSFORMERS"""
    result = {
        key: None if isinstance(value, str) and value in ('None', 'null', 'NULL') else value
        for key, value in data.items()
    }
    for name, transform in FIELD_TRANSFORMERS.items():
        if name in result:
            result[name] = transform(result[name])
    return result


def get_platform_setting(platform: str, key: str, default: Any = None) -> Any:
    """取得指定平台的設定值"""
    return PLATFORM_SETTINGS.get(platform, {}).get(key, default)
