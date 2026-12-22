"""單次收集的參數"""
from dataclasses import dataclass, fields
from typing import Any, Optional

from config.platform_config import get_platform_setting


@dataclass(frozen=True)
class CollectOptions:
    """
    收集參數；各平台只取用自己支援的欄位

    limit 設為 0 表示略過該類內容。
    """
    post_limit: int = 50
    reel_limit: int = 3                       # Instagram
    story_limit: Optional[int] = None         # Instagram；None 表示全部
    photo_limit: int = 0                      # Facebook
    posts_newer_than: Optional[str] = None
    posts_older_than: Optional[str] = None
    caption_text: bool = False                # Facebook 影片字幕

    @classmethod
    def for_platform(cls, platform: str, **overrides: Any) -> 'CollectOptions':
        """以平台設定為底，套用非 None 的覆寫值"""
        values = {}
        for item in fields(cls):
            value = overrides.pop(item.name, None)
            if value is None:
                value = get_platform_setting(platform, item.name)
            if value is not None:
                values[item.name] = value
        if overrides:
            raise TypeError(f"未知的收集參數: {', '.join(sorted(overrides))}")
        return cls(**values)
