"""Twitter(X) 收集器"""
from typing import Any, Dict, List, Optional, Tuple

from config.platform_config import APIFY_ACTORS, get_platform_setting
from core.base_collector import CollectStep, HashtagCollector, UserCollector
from core.data_models import (
    ContentType, HashtagPost, MediaItem, MediaType, PlatformType, PlatformUser, SocialPost,
)
from core.options import CollectOptions
from core.parsing import dump_raw, first, parse_date, parse_datetime

ACTORS = APIFY_ACTORS['twitter']


# 免費方案每次固定最多取得 20 篇，設定更大的值也沒有作用
TIMELINE_LIMIT = 20


class TwitterCollector(UserCollector):
    """收集使用者資料與推文"""

    platform = PlatformType.TWITTER
    detect_image_extension = True

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._timeline: Optional[List[SocialPost]] = None

    def fetch_profile(self) -> Optional[PlatformUser]:
        """Actor 不單獨提供使用者資料，因此取自最新推文的作者；推文留給下一步使用，不重複付費"""
        self._timeline, users = self._fetch_timeline()
        name = self.username.lower()
        return next((user for user in users if user and user.username.lower() == name), None)

    def _fetch_timeline(self) -> Tuple[List[SocialPost], List[Optional[PlatformUser]]]:
        users = []

        def parse(raw: Dict[str, Any]) -> Optional[SocialPost]:
            users.append(parse_author(raw))
            return parse_timeline_tweet(raw)

        tweets = self.fetch_items(
            ACTORS['post'], {'username': self.username, 'max_posts': TIMELINE_LIMIT}, parse)
        return tweets, users

    def steps(self, options: CollectOptions) -> List[CollectStep]:
        if not options.post_limit:
            return []
        return [CollectStep('推文', lambda: self.fetch_posts(options))]

    def fetch_posts(self, options: CollectOptions) -> List[SocialPost]:
        if not options.posts_newer_than and not options.posts_older_than:
            if self._timeline is None:
                self._timeline, _ = self._fetch_timeline()
            return self._timeline[:options.post_limit]
        term = build_search_term(
            f'from:{self.username}', options.posts_newer_than, options.posts_older_than)
        found = self.fetch_items(ACTORS['post'], {
            'query': term,
            'search_type': 'Latest',
            'max_posts': options.post_limit,
        }, parse_timeline_tweet)
        # 搜尋結果沒有觀看數，部分推文也沒有讚數；時間軸已有的推文以時間軸為準
        complete = {tweet.post_id: tweet for tweet in self._timeline or []}
        return [complete.get(tweet.post_id, tweet) for tweet in found]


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

def parse_author(raw: Dict[str, Any]) -> Optional[PlatformUser]:
    """推文作者；來源沒有簡介與追蹤中數"""
    author = raw.get('author') or {}
    if not author.get('screen_name'):
        return None
    return PlatformUser(
        platform=PlatformType.TWITTER,
        user_id=str(author.get('rest_id') or author['screen_name']),
        username=author['screen_name'],
        display_name=author.get('name'),
        is_verified=bool(author.get('blue_verified')),
        profile_image_url=author.get('avatar'),
        follower_count=author.get('followers_count') or 0,
        raw_data=dump_raw(author),
    )


def parse_timeline_tweet(raw: Dict[str, Any]) -> Optional[SocialPost]:
    """使用者推文；hashtag 搜尋使用不同的 Actor，見 parse_tweet"""
    if not raw.get('tweet_id'):
        return None
    author = raw.get('author') or raw.get('user_info') or {}  # 時間軸與搜尋的欄位名稱不同
    entities = raw.get('entities') or {}  # 沒有內容時為空列表
    username, text = author.get('screen_name') or '', raw.get('text') or ''
    return SocialPost(
        platform=PlatformType.TWITTER,
        post_id=str(raw['tweet_id']),
        content_type=ContentType.RETWEET if text.startswith('RT @') else ContentType.TWEET,
        author_id=str(author.get('rest_id') or ''),
        author_username=username,
        author_display_name=author.get('name'),
        text=text,
        language=raw.get('lang'),
        media_items=_parse_timeline_media(raw.get('media') or {}),
        like_count=raw.get('favorites'),
        comment_count=raw.get('replies'),
        share_count=raw.get('retweets'),
        view_count=int(raw['views']) if raw.get('views') else None,
        bookmark_count=raw.get('bookmarks'),
        hashtags=_entity_values(entities.get('hashtags'), 'text'),
        mentions=_entity_values(entities.get('user_mentions'), 'screen_name'),
        created_at=parse_datetime(raw.get('created_at')),
        post_url=f"https://x.com/{username}/status/{raw['tweet_id']}",
        raw_data=dump_raw(raw),
    )


def _parse_timeline_media(media: Dict[str, List[Dict[str, Any]]]) -> List[MediaItem]:
    """格式為 {'photo': [...], 'video': [...]}"""
    items = []
    for kind, entries in media.items():
        for entry in entries:
            if kind == 'photo' and entry.get('media_url_https'):
                size = entry.get('sizes') or {}
                items.append(MediaItem(
                    MediaType.IMAGE, f"{entry['media_url_https']}?name=orig",  # 預設網址是縮小過的版本
                    width=size.get('w'), height=size.get('h')))
            elif entry.get('variants'):
                item = _parse_media_entity({
                    **entry, 'type': 'video',
                    'video_info': {'variants': entry['variants'], 'duration_millis': entry.get('duration')},
                })
                items += [item] if item else []
    return items


def parse_tweet(raw: Dict[str, Any]) -> Optional[SocialPost]:
    """hashtag 搜尋結果"""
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
