"""Threads 收集器"""
from typing import Any, Dict, List, Optional

from config.platform_config import APIFY_ACTORS, get_platform_setting
from core.base_collector import CollectStep, HashtagCollector, UserCollector
from core.data_models import (
    ContentType, HashtagPost, MediaItem, MediaType, PlatformType, PlatformUser, SocialPost,
)
from core.errors import FetchError
from core.options import CollectOptions
from core.parsing import dump_raw, first, parse_date, parse_datetime
from lib.logger import get_logger

logger = get_logger('Threads')

ACTORS = APIFY_ACTORS['threads']

# 帳號有貼文，但都不在時間範圍內時的說明；其他「沒有貼文」的說明可能是帳號不公開或被阻擋
_OUT_OF_RANGE = 'your filters removed all'


class ThreadsCollector(UserCollector):
    """收集使用者資料與串文"""

    platform = PlatformType.THREADS

    def fetch_profile(self) -> Optional[PlatformUser]:
        return self.fetch_one(ACTORS['profile'], {'usernames': [self.username]}, parse_user)

    def steps(self, options: CollectOptions) -> List[CollectStep]:
        if not options.post_limit:
            return []
        return [CollectStep('串文', lambda: self.fetch_posts(options))]

    def fetch_posts(self, options: CollectOptions) -> List[SocialPost]:
        run_input = {
            'mode': 'posts',
            'usernames': [self.username],
            'maxPosts': options.post_limit,
            'includeRunSummary': False,
        }
        if options.posts_newer_than:
            run_input['postedAfter'] = f'{parse_date(options.posts_newer_than):%Y-%m-%d}'
        if options.posts_older_than:
            run_input['postedBefore'] = f'{parse_date(options.posts_older_than):%Y-%m-%d}'
        try:
            posts = self.fetch_items(ACTORS['post'], run_input, parse_post)
        except FetchError as error:
            if _OUT_OF_RANGE in str(error) and '執行狀態' not in str(error):
                return []
            raise
        if len(posts) >= options.post_limit:
            logger.warning(f"{self.username} 的串文達到上限 {options.post_limit} 篇，範圍內可能還有未收集的內容")
        return posts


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
    if not raw.get('code'):
        return None
    return SocialPost(
        platform=PlatformType.THREADS,
        post_id=raw['code'],
        content_type=ContentType.THREAD,
        author_id=first(raw, 'userId', 'username', default=''),
        author_username=raw.get('username', ''),
        author_display_name=raw.get('fullName'),
        text=raw.get('text') or '',
        language=raw.get('language'),
        media_items=_parse_media(raw),
        like_count=raw.get('likeCount'),
        comment_count=raw.get('replyCount'),
        share_count=raw.get('shareCount'),  # 轉發數（repostCount）只保存在 raw_data
        view_count=raw.get('viewCount'),
        is_pinned=bool(raw.get('isPinned')),
        hashtags=raw.get('hashtags') or [],
        mentions=raw.get('mentions') or [],
        created_at=parse_datetime(first(raw, 'createdAt', 'timestamp')),
        post_url=raw.get('url'),
        raw_data=dump_raw(raw),
    )


def _parse_media(raw: Dict[str, Any]) -> List[MediaItem]:
    """Actor 將圖片與影片分開列出，因此輪播中圖片一律排在影片之前"""
    def size(item: Dict[str, Any]) -> Dict[str, Any]:
        return {'width': item.get('width'), 'height': item.get('height')}

    images = [
        MediaItem(MediaType.IMAGE, item['url'], **size(item))
        for item in raw.get('images') or [] if item.get('url')
    ]
    videos = [
        MediaItem(MediaType.VIDEO, item['url'], thumbnail_url=item.get('thumbnail'),
                  has_audio=item.get('hasAudio'), **size(item))
        for item in raw.get('videos') or [] if item.get('url')
    ]
    return images + videos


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
