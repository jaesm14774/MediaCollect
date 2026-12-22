"""收集流程共用的例外"""


class CollectError(Exception):
    """所有收集錯誤的基底"""


class FetchError(CollectError):
    """資料來源回報失敗（與「執行成功但沒有資料」不同）"""


class QuotaExhaustedError(FetchError):
    """所有 Apify Token 的額度都已用完"""


class StorageError(CollectError):
    """寫入資料庫失敗"""


class UnsupportedPlatformError(CollectError, ValueError):
    """平台未註冊，或不支援要求的收集方式"""
