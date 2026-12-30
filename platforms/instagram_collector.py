"""Instagram 收集器"""
from datetime import timedelta
from typing import Any, Dict, List, Optional, Type, TypeVar

from config.platform_config import APIFY_ACTORS, get_platform_setting
from core.apify_runner import ActorResult, ApifyRunner
from core.base_collector import (
    CollectStep, ExtraCollector, HashtagCollector, Prefetched, UserCollector,
)
from core.data_models import (
    ContentType, HashtagPost, HighlightStory, MediaItem, MediaType, PlatformType, PlatformUser, SocialPost,
)
from core.errors import CollectError, FetchError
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


class InstagramHighlightCollector(ExtraCollector):
    """
    精選限時動態

    列出精選幾乎免費，取得內容則按則收費，因此先列出清單，有新的精選才抓取內容。
    清單大致依最近更新排序，因此新精選通常在最前面；平常只檢查前 highlight_limit 個，
    其餘以 full 補抓。
    """

    platform = PlatformType.INSTAGRAM
    kind = 'highlights'
    is_story = True

    def fetch(self) -> List[SocialPost]:
        listed = self._fetch_highlights()
        limit = None if self.full else get_platform_setting('instagram', 'highlight_limit', 2)
        missing = [index for index, item in enumerate(listed) if _highlight_id(item) not in self.known_ids]
        new = [index for index in missing if limit is None or index < limit]
        logger.info(
            f"{self.username} 有 {len(listed)} 個精選，{len(missing)} 個尚未收集，本次抓取其中 {len(new)} 個")
        if not new:
            return []
        # Actor 只能指定「前 N 個」，因此抓到最後一個新精選為止
        stories: List[SocialPost] = []
        for item in self._fetch_highlights(expand=new[-1] + 1):
            parsed = parse_highlight(item, self.username)
            skipped = len(item.get('items') or []) - len(parsed)
            if skipped or not parsed:
                # 完全沒有內容的精選不會存入資料庫，因此下次會再嘗試
                self._errors.append(f"精選「{item.get('title')}」有 {skipped} 則無法辨識，取得 {len(parsed)} 則")
            stories.extend(parsed)
        return stories

    def _fetch_highlights(self, expand: int = 0) -> List[Dict[str, Any]]:
        """expand 為 0 時只列出精選，否則取得前 expand 個精選的內容"""
        run_input = {
            'usernames': [self.username],
            'includeStories': False,
            'includeHighlights': True,
            'expandHighlightItems': bool(expand),
        }
        if expand:
            run_input['maxHighlightsPerUser'] = expand
        result = self.run_actor(ACTORS['highlight'], run_input)
        account = next((item for item in result.items if item.get('username')), None)
        if account is None:
            raise FetchError(result.error or f"{ACTORS['highlight']} 沒有回傳帳號資料")
        if account.get('highlightsFetchFailed') or not account.get('isAccessible', True):
            reason = account.get('errorMessage') or account.get('status')
            raise FetchError(f"{ACTORS['highlight']} 無法取得精選: {reason}")
        if result.error:
            self._errors.append(result.error)
        # 沒有精選時為空清單；欄位不存在表示格式已改變
        if account.get('highlights') is None:
            raise FetchError(f"{ACTORS['highlight']} 沒有回傳 highlights 欄位")
        highlights = [item for item in account['highlights'] if item.get('highlightId')]
        # 超出範圍的精選即使列出也沒有內容，不可視為抓取失敗
        return highlights[:expand] if expand else highlights


class InstagramTaggedCollector(ExtraCollector):
    """其他帳號標記了這位使用者的貼文"""

    platform = PlatformType.INSTAGRAM
    kind = 'tagged'

    @property
    def media_folder(self) -> str:
        return f"tagged_{self.username}"

    def fetch(self) -> List[SocialPost]:
        limit = get_platform_setting('instagram', 'tagged_limit', 5)
        posts = self.fetch_items(
            ACTORS['tagged'], {'username': [self.username], 'resultsLimit': limit}, parse_post)
        # 本人發布的貼文已由每日收集處理
        return [post for post in posts if post.author_username.lower() != self.username.lower()]


def _newer_than(options: CollectOptions) -> Optional[str]:
    """貼文與 Reels 的起始時間；兩端都未指定時只抓近期內容，避免重複付費抓取舊內容"""
    if options.posts_newer_than or options.posts_older_than:
        return options.posts_newer_than
    return DEFAULT_NEWER_THAN


def _fetch_stories_of(usernames: List[str], runner: ApifyRunner) -> Dict[str, ActorResult]:
    """
    以一次執行抓取多位使用者的限時動態，再依帳號分開

    指明帳號的錯誤只記在該帳號，其餘（例如執行逾時）可能影響任何人，因此記在每一位使用者上。
    失敗時不改為逐一抓取，否則啟動費會乘上帳號數。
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

    shared = [run.shared_error] if run.shared_error else []
    shared += [f"{error}（{user}）" for user, error in run.user_errors.items() if user not in items]
    if unmatched:
        shared.append(f"{ACTORS['story']} 有 {unmatched} 筆無法對應到帳號")

    failed = [name for name in usernames if name.lower() in run.user_errors]
    logger.info(
        f"批次抓取 {len(usernames)} 個帳號的限時動態: {len(run.items)} 筆"
        + (f"，失敗帳號: {', '.join(failed)}" if failed else ''))

    results = {}
    for name in usernames:
        own = run.user_errors.get(name.lower())
        errors = shared + ([own] if own else [])
        results[name] = ActorResult(items=items[name.lower()], error='; '.join(errors) or None)
    return results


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
        share_count=first(raw, 'reshareCount', 'sharesCount', default=0),
        view_count=first(raw, 'videoViewCount', 'videoPlayCount', 'igPlayCount', 'playCount', default=0),
        is_pinned=raw.get('isPinned') or False,
        is_promoted=raw.get('isSponsored') or False,
        comments_disabled=first(raw, 'commentsDisabled', 'isCommentsDisabled', default=False),
        location_name=location.get('name') if isinstance(location, dict) else location,
        location_id=raw.get('locationId'),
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


def _highlight_id(raw: Dict[str, Any]) -> str:
    """去除 "highlight:" 前綴"""
    return str(raw['highlightId']).split(':')[-1]


def parse_highlight(raw: Dict[str, Any], username: str) -> List[HighlightStory]:
    """將一個精選拆成多則限時動態；略過缺少 ID 或媒體的項目"""
    # 各則存成獨立的資料列，因此附上精選本身的資訊
    highlight = {key: value for key, value in raw.items() if key != 'items'}
    stories = []
    for item in raw.get('items') or []:
        if not isinstance(item, dict) or not item.get('id'):
            continue
        url = first(item, 'videoUrl', 'imageUrl')
        if not url:
            continue
        is_video = bool(item.get('videoUrl'))
        stories.append(HighlightStory(
            platform=PlatformType.INSTAGRAM,
            post_id=str(item['id']).split('_')[0],  # 與 social_stories 的 ID 一致
            content_type=ContentType.STORY,
            author_id='',
            author_username=username,
            highlight_id=_highlight_id(raw),
            highlight_title=raw.get('title'),
            media_items=[MediaItem(
                media_type=MediaType.VIDEO if is_video else MediaType.IMAGE,
                url=url,
                thumbnail_url=item.get('imageUrl') if is_video else None,
                width=item.get('originalWidth'),
                height=item.get('originalHeight'),
                has_audio=item.get('hasAudio') if is_video else None,
            )],
            created_at=parse_datetime(item.get('takenAt')),
            raw_data=dump_raw({**item, 'highlight': highlight}),
        ))
    return stories
