"""
平台註冊表

新增平台時在 REGISTRY 加一筆即可；收集器類別在第一次使用時才載入。
"""
from dataclasses import dataclass, field
from importlib import import_module
from typing import Any, Dict, List, Optional, Type, Union

from core.base_collector import ExtraCollector, HashtagCollector, UserCollector
from core.data_models import PlatformType
from core.errors import UnsupportedPlatformError


@dataclass(frozen=True)
class PlatformSpec:
    module: str
    user: str
    hashtag: Optional[str] = None
    extras: Dict[str, str] = field(default_factory=dict)  # {種類: 類別名稱}


REGISTRY: Dict[PlatformType, PlatformSpec] = {
    PlatformType.INSTAGRAM: PlatformSpec(
        'platforms.instagram_collector', 'InstagramCollector', 'InstagramHashtagCollector',
        extras={'highlights': 'InstagramHighlightCollector', 'tagged': 'InstagramTaggedCollector'}),
    PlatformType.FACEBOOK: PlatformSpec(
        'platforms.facebook_collector', 'FacebookCollector'),
    PlatformType.TWITTER: PlatformSpec(
        'platforms.twitter_collector', 'TwitterCollector', 'TwitterHashtagCollector'),
    PlatformType.THREADS: PlatformSpec(
        'platforms.threads_collector', 'ThreadsCollector', 'ThreadsHashtagCollector'),
}


def supported_platforms() -> List[str]:
    return [platform.value for platform in REGISTRY]


def supported_hashtag_platforms() -> List[str]:
    return [platform.value for platform, spec in REGISTRY.items() if spec.hashtag]


def _find(platform: str) -> PlatformSpec:
    try:
        return REGISTRY[PlatformType(platform.lower())]
    except (ValueError, KeyError):
        raise UnsupportedPlatformError(
            f"不支援的平台: {platform}（支援: {', '.join(supported_platforms())}）"
        ) from None


def get_collector_class(platform: str) -> Type[UserCollector]:
    spec = _find(platform)
    return getattr(import_module(spec.module), spec.user)


def create_collector(platform: str, username: str, **kwargs: Any) -> UserCollector:
    """建立使用者收集器"""
    return get_collector_class(platform)(username, **kwargs)


def get_hashtag_collector_class(platform: str) -> Type[HashtagCollector]:
    spec = _find(platform)
    if not spec.hashtag:
        raise UnsupportedPlatformError(
            f"{platform} 不支援 hashtag 收集（支援: {', '.join(supported_hashtag_platforms())}）"
        )
    return getattr(import_module(spec.module), spec.hashtag)


def create_hashtag_collector(
    platform: str, hashtag: Union[str, List[str]], **kwargs: Any
) -> HashtagCollector:
    """建立 hashtag 收集器；hashtag 可為單一、逗號分隔字串或列表"""
    return get_hashtag_collector_class(platform)(hashtag, **kwargs)


def create_extra_collector(platform: str, kind: str, username: str, **kwargs: Any) -> ExtraCollector:
    """建立補充內容收集器"""
    spec = _find(platform)
    if kind not in spec.extras:
        raise UnsupportedPlatformError(
            f"{platform} 不支援補充內容 {kind}（支援: {', '.join(spec.extras) or '無'}）")
    return getattr(import_module(spec.module), spec.extras[kind])(username, **kwargs)
