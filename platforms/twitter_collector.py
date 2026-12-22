"""Twitter(X) 收集器"""
from typing import Any, Dict, List, Optional

from config.platform_config import APIFY_ACTORS, get_platform_setting
from core.base_collector import CollectStep, HashtagCollector, UserCollector
from core.data_models import (
    ContentType, HashtagPost, MediaItem, MediaType, PlatformType, PlatformUser, SocialPost,
)
from core.options import CollectOptions
from core.parsing import dump_raw, first, parse_date, parse_datetime

ACTORS = APIFY_ACTORS['twitter']


class TwitterCollector(UserCollector):
    """收集使用者資料與推文"""

    platform = PlatformType.TWITTER
    detect_image_extension = True

    def fetch_profile(self) -> Optional[PlatformUser]:
        return self.fetch_one(ACTORS['profile'], {'usernames': [self.username]}, parse_user)

    def steps(self, options: CollectOptions) -> List[CollectStep]:
        if not options.post_limit:
            return []
        return [CollectStep('推文', lambda: self.fetch_posts(options))]

    def fetch_posts(self, options: CollectOptions) -> List[SocialPost]:
        term = build_search_term(
            f'from:{self.username}', options.posts_newer_than, options.posts_older_than)
        return self.fetch_items(ACTORS['post'], {
            'searchTerms': [term],
            'maxItems': options.post_limit,
            'sort': 'Latest',
        }, parse_tweet)


class TwitterHashtagCollector(HashtagCollector):
    """以關鍵字搜尋推文，支援時間範圍；多個 hashtag 各自搜尋"""

    platform = PlatformType.TWITTER
    detect_image_extension = True
    supports_time_range = True

    def fetch_hashtag_posts(self, start_date=None, end_date=None) -> List[HashtagPost]:
        posts = self.fetch_items(ACTORS['hashtag'], {
            'searchTerms': [build_search_term(tag, start_date, end_date) for tag in self.hashtags],
            'maxItems': self.results_limit,
            'sort': get_platform_setting('twitter', 'hashtag_sort', 'Top'),
            'onlyImage': False,
            'onlyQuote': False,
            'onlyTwitterBlue': False,
            'onlyVerifiedUsers': False,
            'onlyVideo': False,
        }, parse_tweet)
        return [HashtagPost(**vars(post), hashtag=self.hashtags[0]) for post in posts]


def build_search_term(term: str, newer_than: Optional[str], older_than: Optional[str]) -> str:
    """附加時間條件；日期無法解析時丟出 ValueError"""
    if newer_than:
        term += f' since:{parse_date(newer_than):%Y-%m-%d}'
    if older_than:
        term += f' until:{parse_date(older_than):%Y-%m-%d}'
    return term


# ============================================================================
# 解析
# ============================================================================

def parse_user(raw: Dict[str, Any]) -> Optional[PlatformUser]:
    if not raw.get('username'):
        return None
    website = raw.get('website')
    if isinstance(website, dict):
        website = first(website, 'expanded_url', 'display_url')
    return PlatformUser(
        platform=PlatformType.TWITTER,
        user_id=raw.get('user_id') or raw['username'],
        username=raw['username'],
        display_name=raw.get('display_name', ''),
        is_verified=raw.get('verified', False),
        description=raw.get('bio', ''),
        profile_image_url=raw.get('profile_image_url'),
        banner_image_url=raw.get('banner_image_url'),
        follower_count=raw.get('followers_count', 0),
        following_count=raw.get('following_count', 0),
        post_count=first(raw, 'posts_count', 'tweet_count', default=0),
        external_url=website or None,
        location=raw.get('location'),
        created_at=parse_datetime(raw.get('joined_date')),
        raw_data=dump_raw(raw),
    )


def parse_tweet(raw: Dict[str, Any]) -> Optional[SocialPost]:
    post_id = first(raw, 'id', 'tweetId', 'id_str')
    if not post_id:
        return None
    author = raw.get('author') or {}
    entities = raw.get('entities') or {}
    is_retweet = first(raw, 'isRetweet', 'retweeted')
    return SocialPost(
        platform=PlatformType.TWITTER,
        post_id=str(post_id),
        content_type=ContentType.RETWEET if is_retweet else ContentType.TWEET,
        author_id=str(first(raw, 'authorId', 'user_id_str') or author.get('id_str', '')),
        author_username=raw.get('username') or author.get('screen_name', ''),
        author_display_name=raw.get('name') or author.get('name'),
        text=first(raw, 'text', 'full_text', default=''),
        language=raw.get('lang'),
        media_items=parse_media(raw),
        like_count=first(raw, 'likeCount', 'favorite_count', default=0),
        comment_count=first(raw, 'replyCount', 'reply_count', default=0),
        share_count=first(raw, 'retweetCount', 'retweet_count', default=0),
        view_count=raw.get('viewCount', 0),
        bookmark_count=first(raw, 'bookmarkCount', 'bookmark_count', default=0),
        hashtags=raw.get('hashtags') or _entity_values(entities.get('hashtags'), 'text'),
        mentions=raw.get('mentions') or _entity_values(entities.get('user_mentions'), 'screen_name'),
        created_at=parse_datetime(first(raw, 'createdAt', 'created_at')),
        post_url=first(raw, 'url', 'twitterUrl'),
        raw_data=dump_raw(raw),
    )


def _entity_values(entities: Optional[List[Any]], key: str) -> List[Any]:
    return [item.get(key) if isinstance(item, dict) else item for item in entities or []]


def parse_media(raw: Dict[str, Any]) -> List[MediaItem]:
    """優先順序: extended_entities（最完整）> entities > photos/videos 欄位"""
    for source in ('extended_entities', 'entities'):
        media = (raw.get(source) or {}).get('media')
        if media:
            return [item for item in map(_parse_media_entity, media) if item]
    return [
        *_parse_simple_media(raw.get('photos'), MediaType.IMAGE),
        *_parse_simple_media(raw.get('videos'), MediaType.VIDEO),
    ]


def _parse_simple_media(entries: Optional[List[Any]], media_type: MediaType) -> List[MediaItem]:
    items = []
    for entry in entries or []:
        entry = {'url': entry} if isinstance(entry, str) else entry
        if entry.get('url'):
            items.append(MediaItem(
                media_type=media_type,
                url=entry['url'],
                thumbnail_url=entry.get('thumbnail'),
                duration=entry.get('duration'),
                width=entry.get('width'),
                height=entry.get('height'),
            ))
    return items


def _parse_media_entity(media: Dict[str, Any]) -> Optional[MediaItem]:
    kind = media.get('type')
    image_url = media.get('media_url_https')
    original = media.get('original_info') or {}

    if kind == 'photo' and image_url:
        large = (media.get('sizes') or {}).get('large') or {}
        return MediaItem(
            media_type=MediaType.IMAGE,
            url=image_url,
            width=original.get('width') or large.get('w'),
            height=original.get('height') or large.get('h'),
        )

    if kind in ('video', 'animated_gif'):
        video = media.get('video_info') or {}
        variants = video.get('variants') or []
        # 取位元率最高的 mp4；沒有 mp4 時退回第一個可用格式
        mp4 = [item for item in variants if item.get('content_type') == 'video/mp4']
        best = max(mp4, key=lambda item: item.get('bitrate', 0)) if mp4 else next(iter(variants), {})
        if best.get('url'):
            millis = video.get('duration_millis')
            return MediaItem(
                media_type=MediaType.VIDEO,
                url=best['url'],
                thumbnail_url=image_url,
                duration=millis / 1000 if millis else None,
                width=original.get('width'),
                height=original.get('height'),
            )
    return None
