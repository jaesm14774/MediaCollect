"""Instagram 收集器"""
from datetime import timedelta
from typing import Any, Dict, List, Optional, Type, TypeVar

from config.platform_config import APIFY_ACTORS
from core.apify_runner import ActorResult, ApifyRunner
from core.base_collector import CollectStep, HashtagCollector, Prefetched, UserCollector
from core.data_models import (
    ContentType, HashtagPost, MediaItem, MediaType, PlatformType, PlatformUser, SocialPost,
)
from core.errors import CollectError
from core.options import CollectOptions
from core.parsing import dump_raw, extract_hashtags, first, parse_datetime
from lib.logger import get_logger

ACTORS = APIFY_ACTORS['instagram']
DEFAULT_NEWER_THAN = '7 day'
STORY_USERS_PER_RUN = 50  # 限時動態 Actor 單次可接受的帳號數

logger = get_logger('Instagram')

P = TypeVar('P', bound=SocialPost)


class InstagramCollector(UserCollector):
    """收集使用者資料、貼文、Reels 與限時動態"""

    platform = PlatformType.INSTAGRAM

    def fetch_profile(self) -> Optional[PlatformUser]:
        return self.fetch_one(ACTORS['profile'], {
            'usernames': [f'https://www.instagram.com/{self.username}/'],
            'resultsLimit': 1,
        }, parse_user)

    def steps(self, options: CollectOptions) -> List[CollectStep]:
        steps = []
        if options.post_limit:
            steps.append(CollectStep('貼文', lambda: self.fetch_posts(options)))
        if options.reel_limit:
            steps.append(CollectStep('Reels', lambda: self.fetch_reels(options)))
        if options.story_limit != 0:
            steps.append(CollectStep(
                '限時動態', lambda: self.fetch_stories(options.story_limit), is_story=True))
        return steps

    def fetch_posts(self, options: CollectOptions) -> List[SocialPost]:
        run_input = {
            'username': [self.username],
            'resultsLimit': options.post_limit,
            'addParentData': True,
            'skipPinnedPosts': True,
        }
        newer_than = _newer_than(options)
        if newer_than:
            run_input['onlyPostsNewerThan'] = newer_than
        if options.posts_older_than:
            run_input['onlyPostsOlderThan'] = options.posts_older_than
        return self.fetch_items(ACTORS['post'], run_input, parse_post)

    def fetch_reels(self, options: CollectOptions) -> List[SocialPost]:
        run_input = {
            'username': [self.username],
            'resultsLimit': options.reel_limit,
            'skipPinnedPosts': True,
            'includeSharesCount': True,
        }
        newer_than = _newer_than(options)
        if newer_than:
            run_input['onlyPostsNewerThan'] = newer_than
        return self.fetch_items(ACTORS['reel'], run_input, parse_reel)

    def fetch_stories(self, limit: Optional[int] = None) -> List[SocialPost]:
        stories = self.fetch_items(ACTORS['story'], {'usernames': [self.username]}, parse_story)
        return stories[:limit]

    @classmethod
    def prefetch(
        cls, usernames: List[str], options: CollectOptions, runner: ApifyRunner
    ) -> Dict[str, Prefetched]:
        """限時動態 Actor 每次啟動都收費，因此一次抓完所有帳號"""
        if options.story_limit == 0:
            return {}
        names = list(dict.fromkeys(usernames))
        results: Dict[str, Prefetched] = {}
        for start in range(0, len(names), STORY_USERS_PER_RUN):
            chunk = names[start:start + STORY_USERS_PER_RUN]
            for name, result in _fetch_stories_of(chunk, runner).items():
                results[name] = {ACTORS['story']: result}
        return results


class InstagramHashtagCollector(HashtagCollector):
    """收集 hashtag 貼文或 Reels（results_type: "posts" 或 "reels"）"""

    platform = PlatformType.INSTAGRAM

    def fetch_hashtag_posts(self, start_date=None, end_date=None) -> List[HashtagPost]:
        return self.fetch_items(ACTORS['hashtag'], {
            'hashtags': self.hashtags,
            'resultsType': self.results_type,
            'resultsLimit': self.results_limit,
        }, self._parse)

    def _parse(self, raw: Dict[str, Any]) -> Optional[HashtagPost]:
        post = parse_hashtag_post(raw)
        if post:
            post.hashtag = first(raw, 'hashtag', 'queryHashtag', default=self.hashtags[0])
        return post


def _newer_than(options: CollectOptions) -> Optional[str]:
    """貼文與 Reels 的起始時間；兩端都未指定時只抓近期內容，避免重複付費抓取舊內容"""
    if options.posts_newer_than or options.posts_older_than:
        return options.posts_newer_than
    return DEFAULT_NEWER_THAN


def _fetch_stories_of(usernames: List[str], runner: ApifyRunner) -> Dict[str, ActorResult]:
    """
    以一次執行抓取多位使用者的限時動態，再依帳號分開

    無法判斷錯誤屬於哪個帳號，因此記在每一位使用者上。失敗時不改為逐一抓取，否則啟動費會乘上帳號數。
    """
    try:
        run = runner.run(ACTORS['story'], {'usernames': usernames})
    except CollectError as error:
        run = ActorResult(error=str(error))
    except Exception as error:
        logger.exception("批次抓取限時動態時發生未預期的錯誤")
        run = ActorResult(error=f"{type(error).__name__}: {error}")

    items: Dict[str, List[Dict[str, Any]]] = {name.lower(): [] for name in usernames}
    unmatched = 0
    for raw in run.items:
        owner = str(raw.get('username') or '').lower()
        if owner in items:
            items[owner].append(raw)
        else:
            unmatched += 1

    errors = [run.error] if run.error else []
    if unmatched:
        errors.append(f"{ACTORS['story']} 有 {unmatched} 筆無法對應到帳號")
    error = '; '.join(errors) or None
    logger.info(f"批次抓取 {len(usernames)} 個帳號的限時動態: {len(run.items)} 筆")
    return {name: ActorResult(items=items[name.lower()], error=error) for name in usernames}


# ============================================================================
# 解析
# ============================================================================

def parse_user(raw: Dict[str, Any]) -> Optional[PlatformUser]:
    if not raw.get('username'):
        return None
    return PlatformUser(
        platform=PlatformType.INSTAGRAM,
        user_id=raw.get('id', ''),
        username=raw['username'],
        display_name=raw.get('fullName', ''),
        is_verified=raw.get('verified', False),
        is_private=raw.get('private', False),
        is_business=raw.get('isBusinessAccount', False),
        description=raw.get('biography', ''),
        profile_image_url=first(raw, 'profilePicUrlHD', 'profilePicUrl'),
        category=raw.get('businessCategoryName'),
        follower_count=raw.get('followersCount', 0),
        following_count=raw.get('followsCount', 0),
        post_count=raw.get('postsCount', 0),
        external_url=raw.get('externalUrl'),
        raw_data=dump_raw(raw),
    )


def parse_post(raw: Dict[str, Any]) -> Optional[SocialPost]:
    product_type = (raw.get('productType') or '').lower()
    is_reel = 'reel' in product_type or 'clips' in product_type
    return _build_post(SocialPost, raw, ContentType.REEL if is_reel else ContentType.POST)


def parse_reel(raw: Dict[str, Any]) -> Optional[SocialPost]:
    return _build_post(SocialPost, raw, ContentType.REEL)


def parse_hashtag_post(raw: Dict[str, Any]) -> Optional[HashtagPost]:
    kind = f"{raw.get('productType') or ''} {raw.get('type') or ''}".lower()
    is_reel = any(word in kind for word in ('reel', 'clips', 'video'))
    return _build_post(HashtagPost, raw, ContentType.REEL if is_reel else ContentType.POST)


def _build_post(cls: Type[P], raw: Dict[str, Any], content_type: ContentType) -> Optional[P]:
    post_id = first(raw, 'shortCode', 'code')
    if not post_id:
        return None
    text = first(raw, 'caption', 'captionsText')
    location = first(raw, 'locationName', 'location')
    hashtags = raw.get('hashtags')
    return cls(
        platform=PlatformType.INSTAGRAM,
        post_id=post_id,
        content_type=content_type,
        author_id=raw.get('ownerId') or '',
        author_username=raw.get('ownerUsername') or '',
        author_display_name=raw.get('ownerFullName'),
        text=text,
        title=raw.get('title'),
        media_items=parse_media(raw),
        like_count=raw.get('likesCount', 0),
        comment_count=raw.get('commentsCount', 0),
        share_count=raw.get('reshareCount') or 0,
        view_count=first(raw, 'videoViewCount', 'videoPlayCount', 'igPlayCount', 'playCount', default=0),
        is_pinned=raw.get('isPinned') or False,
        is_promoted=raw.get('isSponsored') or False,
        comments_disabled=first(raw, 'commentsDisabled', 'isCommentsDisabled', default=False),
        location_name=location.get('name') if isinstance(location, dict) else location,
        hashtags=hashtags if isinstance(hashtags, list) else extract_hashtags(text),
        mentions=raw.get('mentions') or [],
        created_at=parse_datetime(raw.get('timestamp')),
        post_url=raw.get('url') or f'https://www.instagram.com/p/{post_id}/',
        raw_data=dump_raw(raw),
    )


def parse_media(raw: Dict[str, Any]) -> List[MediaItem]:
    """輪播貼文回傳全部子項目，其餘回傳單一影片或圖片"""
    if raw.get('type') == 'Sidecar':
        children = raw.get('childPosts') or raw.get('sidecarChildren') or []
        items = [_parse_media_item(child) for child in children]
        return [item for item in items if item]
    item = _parse_media_item(raw)
    if item is None and raw.get('images'):
        item = MediaItem(media_type=MediaType.IMAGE, url=raw['images'][0])
    return [item] if item else []


def _parse_media_item(raw: Dict[str, Any]) -> Optional[MediaItem]:
    image_url = first(raw, 'displayUrl', 'imageUrl')
    size = {'width': raw.get('dimensionsWidth'), 'height': raw.get('dimensionsHeight')}
    if raw.get('videoUrl'):
        return MediaItem(
            media_type=MediaType.VIDEO, url=raw['videoUrl'], thumbnail_url=image_url,
            duration=raw.get('videoDuration'), **size,
        )
    # 影片沒有提供影片網址時，保留封面圖
    return MediaItem(media_type=MediaType.IMAGE, url=image_url, **size) if image_url else None


def parse_story(raw: Dict[str, Any]) -> Optional[SocialPost]:
    story_id = raw.get('storyId')
    url = first(raw, 'videoUrl', 'imageUrl')
    if not story_id or not url:
        return None
    is_video = bool(raw.get('videoUrl'))
    created_at = parse_datetime(first(raw, 'takenAtISO', 'takenAt'))
    return SocialPost(
        platform=PlatformType.INSTAGRAM,
        post_id=str(story_id),
        content_type=ContentType.STORY,
        author_id=str(raw.get('userId') or ''),
        author_username=raw.get('username') or '',
        media_items=[MediaItem(
            media_type=MediaType.VIDEO if is_video else MediaType.IMAGE,
            url=url,
            width=raw.get('originalWidth'),
            height=raw.get('originalHeight'),
            has_audio=(raw.get('hasAudio') or False) if is_video else None,
        )],
        created_at=created_at,
        expires_at=created_at + timedelta(days=1) if created_at else None,
        raw_data=dump_raw(raw),
    )
