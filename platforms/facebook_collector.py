"""Facebook 粉絲專頁收集器（限時動態需要登入，不支援）"""
from typing import Any, Dict, List, Optional

from config.platform_config import APIFY_ACTORS
from core.base_collector import CollectStep, UserCollector
from core.data_models import (
    ContentType, MediaItem, MediaType, PlatformType, PlatformUser, SocialPost,
)
from core.options import CollectOptions
from core.parsing import dump_raw, first, parse_datetime

ACTORS = APIFY_ACTORS['facebook']

IMAGE_URL_HINTS = ('.jpg', '.jpeg', '.png', '.gif', '.webp')


class FacebookCollector(UserCollector):
    """收集粉絲專頁資料、貼文與照片"""

    platform = PlatformType.FACEBOOK

    def fetch_profile(self) -> Optional[PlatformUser]:
        return self.fetch_one(ACTORS['profile'], self._page_input(), self._parse_user)

    def steps(self, options: CollectOptions) -> List[CollectStep]:
        steps = []
        if options.post_limit:
            steps.append(CollectStep('貼文', lambda: self.fetch_posts(options)))
        if options.photo_limit:
            steps.append(CollectStep('照片', lambda: self.fetch_photos(options.photo_limit)))
        return steps

    def fetch_posts(self, options: CollectOptions) -> List[SocialPost]:
        run_input = self._page_input(resultsLimit=options.post_limit)
        if options.posts_newer_than:
            run_input['onlyPostsNewerThan'] = options.posts_newer_than
        if options.posts_older_than:
            run_input['onlyPostsOlderThan'] = options.posts_older_than
        if options.caption_text:
            run_input['captionText'] = True
        return self.fetch_items(ACTORS['post'], run_input, self._parse_post)

    def fetch_photos(self, limit: int) -> List[SocialPost]:
        return self.fetch_items(
            ACTORS['photo'], self._page_input(resultsLimit=limit), self._parse_photo)

    def _page_input(self, **extra: Any) -> Dict[str, Any]:
        return {'startUrls': [{'url': f'https://www.facebook.com/{self.username}'}], **extra}

    def _parse_user(self, raw: Dict[str, Any]) -> Optional[PlatformUser]:
        user_id = first(raw, 'pageId', 'facebookId')
        if not user_id:
            return None
        about = raw.get('about_me')
        categories = raw.get('categories') or []
        return PlatformUser(
            platform=PlatformType.FACEBOOK,
            user_id=user_id,
            username=raw.get('pageName') or self.username,
            display_name=raw.get('title', ''),
            is_verified=bool(first(raw, 'verified', 'CONFIRMED_OWNER_LABEL')),
            description=raw.get('intro') or (about.get('text', '') if isinstance(about, dict) else ''),
            profile_image_url=raw.get('profilePictureUrl'),
            banner_image_url=raw.get('coverPhotoUrl'),
            category=', '.join(name for name in categories if name != 'Page'),
            follower_count=first(raw, 'likes', 'followers', default=0),
            following_count=raw.get('followings', 0),
            external_url=raw.get('website'),
            email=raw.get('email'),
            phone=raw.get('phone'),
            location=raw.get('address'),
            raw_data=dump_raw(raw),
        )

    def _parse_post(self, raw: Dict[str, Any]) -> Optional[SocialPost]:
        post_id = first(raw, 'postId', 'postFacebookId')
        if not post_id:
            return None
        return SocialPost(
            platform=PlatformType.FACEBOOK,
            post_id=post_id,
            content_type=ContentType.POST,
            author_id=first(raw, 'pageId', 'facebookId', default=''),
            author_username=self.username,
            author_display_name=raw.get('pageName'),
            text=raw.get('text', ''),
            media_items=parse_media(raw),
            like_count=raw.get('likes', 0),
            comment_count=raw.get('comments', 0),
            share_count=raw.get('shares', 0),
            created_at=parse_datetime(raw.get('timestamp')) or parse_datetime(raw.get('time')),
            post_url=first(raw, 'url', 'topLevelUrl'),
            raw_data=dump_raw(raw),
        )

    def _parse_photo(self, raw: Dict[str, Any]) -> Optional[SocialPost]:
        photo_id = first(raw, 'id', 'url')
        if not photo_id:
            return None
        image_url = raw.get('image')
        return SocialPost(
            platform=PlatformType.FACEBOOK,
            post_id=photo_id,
            content_type=ContentType.POST,
            author_id='',  # 照片 Actor 不提供粉絲專頁 ID
            author_username=self.username,
            text=raw.get('ocrText', ''),
            media_items=[MediaItem(MediaType.IMAGE, image_url)] if image_url else [],
            post_url=raw.get('url', ''),
            raw_data=dump_raw(raw),
        )


def parse_media(raw: Dict[str, Any]) -> List[MediaItem]:
    """優先使用 media 陣列；沒有可用項目時改用貼文層級的欄位"""
    media = raw.get('media') if isinstance(raw.get('media'), list) else []
    items = [_parse_media_object(item) for item in media if isinstance(item, dict)]
    return [item for item in items if item] or _parse_fallback_media(raw)


def _parse_media_object(media: Dict[str, Any]) -> Optional[MediaItem]:
    kind = media.get('__typename', '')
    photo = media.get('photo_image')
    photo_url = photo.get('uri') if isinstance(photo, dict) else None

    if kind == 'Video' or media.get('is_playable'):
        video_url = first(media, 'playable_url', 'video_url')
        if video_url:
            return MediaItem(
                MediaType.VIDEO, video_url, thumbnail_url=media.get('thumbnail') or photo_url)

    if kind != 'Photo' and 'photo_image' not in media and 'image' not in media:
        return None
    image, url = media.get('image'), media.get('url')
    if isinstance(photo, dict):
        image_url = photo_url
    elif isinstance(image, dict):
        image_url = image.get('uri')
    else:
        is_image = isinstance(url, str) and _looks_like_image(url, 'fbcdn.net')
        image_url = url if is_image else None
    if not image_url:
        return None
    return MediaItem(MediaType.IMAGE, image_url, thumbnail_url=media.get('thumbnail') or image_url)


def _parse_fallback_media(raw: Dict[str, Any]) -> List[MediaItem]:
    thumb, link = raw.get('thumb'), raw.get('link')
    urls = [thumb, link if link and _looks_like_image(link) else None, *(raw.get('images') or [])]
    items = [
        MediaItem(MediaType.IMAGE, url, thumbnail_url=thumb if url == thumb else None)
        for url in dict.fromkeys(url for url in urls if url)
    ]
    if raw.get('video'):
        items.append(MediaItem(MediaType.VIDEO, raw['video'], thumbnail_url=thumb))
    return items


def _looks_like_image(url: str, *extra_hints: str) -> bool:
    lowered = url.lower()
    return any(hint in lowered for hint in (*IMAGE_URL_HINTS, *extra_hints))
