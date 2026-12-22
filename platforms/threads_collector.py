"""Threads 收集器"""
from typing import Any, Dict, List, Optional

from config.platform_config import APIFY_ACTORS, get_platform_setting
from core.base_collector import CollectStep, HashtagCollector, UserCollector
from core.data_models import (
    ContentType, HashtagPost, MediaItem, MediaType, PlatformType, PlatformUser, SocialPost,
)
from core.options import CollectOptions
from core.parsing import dump_raw, first, parse_datetime

ACTORS = APIFY_ACTORS['threads']

# 貼文 Actor 接受的筆數範圍
MIN_POSTS, MAX_POSTS = 20, 100


class ThreadsCollector(UserCollector):
    """收集使用者資料與串文"""

    platform = PlatformType.THREADS
    supports_time_range = False

    def fetch_profile(self) -> Optional[PlatformUser]:
        return self.fetch_one(ACTORS['profile'], {'usernames': [self.username]}, parse_user)

    def steps(self, options: CollectOptions) -> List[CollectStep]:
        if not options.post_limit:
            return []
        return [CollectStep('串文', lambda: self.fetch_posts(options.post_limit))]

    def fetch_posts(self, limit: int) -> List[SocialPost]:
        return self.fetch_items(ACTORS['post'], {
            'mode': 'user',
            'username': self.username,
            'max_posts': min(max(limit, MIN_POSTS), MAX_POSTS),
        }, parse_post)


class ThreadsHashtagCollector(HashtagCollector):
    """收集 hashtag 串文（results_limit 為每個 hashtag 的上限）"""

    platform = PlatformType.THREADS

    def fetch_hashtag_posts(self, start_date=None, end_date=None) -> List[HashtagPost]:
        return self.fetch_items(ACTORS['hashtag'], {
            'keywords': [f'#{tag}' for tag in self.hashtags],
            'maxItemsPerKeyword': self.results_limit,
            'sortByRecent': get_platform_setting('threads', 'hashtag_sort_by_recent', True),
            'outputFormat': 'json',
        }, self._parse)

    def _parse(self, raw: Dict[str, Any]) -> Optional[HashtagPost]:
        post = parse_hashtag_post(raw)
        if post:
            post.hashtag = post.hashtags[0] if post.hashtags else self.hashtags[0]
        return post


# ============================================================================
# 解析
# ============================================================================

def parse_user(raw: Dict[str, Any]) -> Optional[PlatformUser]:
    if not raw.get('username'):
        return None
    fragments = ((raw.get('text_app_biography') or {}).get('text_fragments') or {}).get('fragments')
    pictures = raw.get('hd_profile_pic_versions') or [{}]
    return PlatformUser(
        platform=PlatformType.THREADS,
        user_id=first(raw, 'pk', 'id', default=''),
        username=raw['username'],
        display_name=raw.get('full_name', ''),
        is_verified=raw.get('is_verified', False),
        is_private=raw.get('is_private', False),
        description=(
            ''.join(item.get('plaintext', '') for item in fragments)
            if fragments else raw.get('biography', '')
        ),
        profile_image_url=pictures[-1].get('url') or raw.get('profile_pic_url', ''),
        follower_count=raw.get('follower_count', 0),
        external_url=raw.get('url'),
        raw_data=dump_raw(raw),
    )


def parse_post(raw: Dict[str, Any]) -> Optional[SocialPost]:
    if not raw.get('post_code'):
        return None
    return SocialPost(
        platform=PlatformType.THREADS,
        post_id=raw['post_code'],
        content_type=ContentType.THREAD,
        author_id=raw.get('username', ''),  # Actor 不提供數字 ID
        author_username=raw.get('username', ''),
        author_display_name=raw.get('display_name'),
        text=raw.get('text_content', ''),
        media_items=[item for item in map(_parse_media_item, raw.get('media_items') or []) if item],
        like_count=raw.get('like_count', 0),
        comment_count=raw.get('comment_count', 0),
        share_count=raw.get('share_count', 0),
        view_count=raw.get('repost_count', 0),  # Actor 不提供觀看數，此欄存放轉發數
        hashtags=raw.get('hashtags') or [],
        mentions=raw.get('mentions') or [],
        created_at=(
            parse_datetime(raw.get('created_at')) or parse_datetime(raw.get('created_at_timestamp'))
        ),
        post_url=raw.get('post_url'),
        raw_data=dump_raw(raw),
    )


def _parse_media_item(media: Dict[str, Any]) -> Optional[MediaItem]:
    media_type = {'image': MediaType.IMAGE, 'video': MediaType.VIDEO}.get(media.get('media_type'))
    if not media_type or not media.get('media_url'):
        return None
    return MediaItem(media_type, media['media_url'], thumbnail_url=media.get('thumbnail_url'))


def parse_hashtag_post(raw: Dict[str, Any]) -> Optional[HashtagPost]:
    if not raw.get('id'):
        return None
    return HashtagPost(
        platform=PlatformType.THREADS,
        post_id=raw['id'],
        content_type=ContentType.THREAD,
        author_id=raw.get('author_id', ''),
        author_username=raw.get('author', ''),
        author_display_name=raw.get('author_name', ''),
        text=raw.get('text', ''),
        media_items=[item for item in map(_parse_hashtag_media, raw.get('media') or []) if item],
        like_count=raw.get('like_count', 0),
        comment_count=raw.get('reply_count', 0),
        share_count=raw.get('repost_count', 0),
        view_count=raw.get('view_count', 0),
        hashtags=raw.get('hashtags') or [],
        mentions=raw.get('mentions') or [],
        created_at=parse_datetime(raw.get('created_at')),
        post_url=raw.get('url', ''),
        raw_data=dump_raw(raw),
    )


def _parse_hashtag_media(media: Dict[str, Any]) -> Optional[MediaItem]:
    image_url, video_url = media.get('url'), media.get('video_url')
    size = {'width': media.get('width'), 'height': media.get('height')}
    if video_url:
        return MediaItem(
            MediaType.VIDEO, video_url, thumbnail_url=image_url,
            has_audio=media.get('has_audio'), **size,
        )
    return MediaItem(MediaType.IMAGE, image_url, **size) if image_url else None
