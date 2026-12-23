"""MySQL 儲存層"""
import os
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Set

from sqlalchemy import column, create_engine, func, table, text
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import SQLAlchemyError

from config.platform_config import apply_field_transformers
from core.data_models import (
    BaseResult, CollectionResult, ExtraResult, HashtagCollectionResult, HighlightStory, PlatformUser,
    SocialPost,
)
from core.errors import StorageError
from lib.logger import get_logger

logger = get_logger('Database')

Row = Dict[str, Any]

# social_stories 只有部分欄位，名稱也與貼文不同：{資料表欄位: to_dict() 欄位}
_STORY_COLUMNS = {
    'platform': 'platform',
    'post_id': 'post_id',
    'author_id': 'author_id',
    'author_username': 'author_username',
    'author_display_name': 'author_display_name',
    'media_type': 'primary_media_type',
    'created_at': 'created_at',
    'expires_at': 'expires_at',
    'raw_data': 'raw_data',
}

# 補充內容的資料表，以及判斷「是否已收集」的欄位
_EXTRA_TABLES = {
    'highlights': ('social_highlight_stories', 'highlight_id'),
    'tagged': ('social_tagged_posts', 'post_id'),
}

_LAST_ATTEMPT_SQL = text("""
    SELECT MAX(started_at) FROM collection_history
    WHERE platform = :platform AND username = :target
""")

_LAST_PROFILE_SQL = text("""
    SELECT MAX(create_time) FROM social_users
    WHERE platform = :platform AND username = :username
""")

_ACTIVE_USERNAMES_SQL = text("""
    SELECT DISTINCT username
    FROM social_users
    WHERE status = 1 AND platform = :platform
    ORDER BY username
""")


def create_mysql_engine(database: str, **connect_args: Any) -> Engine:
    """以 .env 的 DB_HOST、DB_PORT、DB_USER、DB_PASSWORD 連線到指定的資料庫"""
    missing = [key for key in ('DB_HOST', 'DB_USER', 'DB_PASSWORD') if not os.getenv(key)]
    if missing:
        raise StorageError(f"缺少資料庫設定，請在 .env 填入: {', '.join(missing)}")
    url = URL.create(
        'mysql+pymysql',
        username=os.getenv('DB_USER'),
        password=os.getenv('DB_PASSWORD'),
        host=os.getenv('DB_HOST'),
        port=int(os.getenv('DB_PORT') or 3306),
        database=database,
        query={'charset': 'utf8mb4'},
    )
    return create_engine(url, pool_pre_ping=True, connect_args={'connect_timeout': 10, **connect_args})


class DatabaseManager:
    """
    儲存收集結果（可跨執行緒共用）

    貼文與限時動態以唯一鍵更新或新增；每張表各自是一個交易，寫入失敗時既有資料不受影響。
    """

    def __init__(self, engine: Engine):
        self.engine = engine

    @classmethod
    def from_env(cls) -> 'DatabaseManager':
        """以 .env 的 DB_* 建立連線"""
        return cls(create_mysql_engine(os.getenv('DB_NAME') or 'crawler'))

    def close(self) -> None:
        self.engine.dispose()

    # ------------------------------------------------------------------
    # 寫入
    # ------------------------------------------------------------------

    def save_result(self, result: BaseResult) -> None:
        """儲存收集結果；單一資料表失敗時仍會寫入其他資料表，最後丟出 StorageError"""
        if isinstance(result, HashtagCollectionResult):
            jobs = [('social_hashtag_posts', self._hashtag_rows(result), ('platform', 'hashtag', 'post_id'))]
        elif isinstance(result, ExtraResult):
            jobs = [self._extra_job(result)]
        elif isinstance(result, CollectionResult):
            jobs = [
                ('social_users', [self._user_row(result.user)] if result.user else [], None),
                ('social_posts', [self._post_row(post) for post in result.posts], ('platform', 'post_id')),
                ('social_stories', [self._story_row(story) for story in result.stories], ('platform', 'post_id')),
            ]
        else:
            raise TypeError(f"無法儲存 {type(result).__name__}")

        errors = []
        for table_name, rows, unique_key in jobs:
            try:
                self._write(table_name, rows, unique_key)
            except SQLAlchemyError as error:
                logger.exception(f"寫入 {table_name} 失敗")
                # str(error) 會附上整筆資料，只保留資料庫回傳的原因
                errors.append(f"寫入 {table_name} 失敗: {getattr(error, 'orig', None) or type(error).__name__}")
        if errors:
            raise StorageError('; '.join(errors))

    def save_history(self, result: BaseResult, target: Optional[str] = None) -> None:
        """記錄單次收集的執行狀況；部分失敗時 success 為 1，且 error_message 有內容"""
        row = {
            'platform': result.platform.value,
            'username': (target or result.target)[:100],
            'success': int(result.success),
            'post_count': len(result.posts),
            'story_count': len(result.stories),
            'error_message': result.error_message,
            'started_at': result.started_at,
            'finished_at': result.finished_at,
            'duration_seconds': result.duration_seconds,
        }
        try:
            self._write('collection_history', [row])
        except SQLAlchemyError as error:
            logger.exception("寫入 collection_history 失敗")
            raise StorageError(f"寫入 collection_history 失敗: {getattr(error, 'orig', None)}") from error

    def _write(self, table_name: str, rows: List[Row], unique_key: Optional[Sequence[str]] = None) -> None:
        """新增資料；指定 unique_key 時，已存在的資料會以新值覆寫，但沒有提供的互動數據保留原值"""
        if not rows:
            return
        if unique_key:
            # 同一篇貼文可能同時出現在貼文與 Reels，保留最後一筆
            rows = list({tuple(row[key] for key in unique_key): row for row in rows}.values())

        target = table(table_name, *(column(name) for name in rows[0]))
        statement = insert(target)
        if unique_key:
            statement = statement.on_duplicate_key_update(
                {name: func.coalesce(statement.inserted[name], target.c[name])
                 if name.endswith('_count') else statement.inserted[name]
                 for name in rows[0] if name not in unique_key})
        with self.engine.begin() as connection:
            # 逐筆執行：pymysql 的 executemany 以正則解析 SQL，遇到 ON DUPLICATE KEY 與
            # 三十多個欄位時會指數級回溯，看起來像是卡死
            for row in rows:
                connection.execute(statement, row)
        logger.info(f"已寫入 {table_name} {len(rows)} 筆")

    @staticmethod
    def _user_row(user: PlatformUser) -> Row:
        now = datetime.now()
        # social_users 每次收集都新增一筆歷史，created_at 為該筆紀錄的建立時間
        return apply_field_transformers({
            **user.to_dict(), 'create_time': now, 'created_at': now, 'updated_at': now, 'status': 1,
        })

    @staticmethod
    def _post_row(post: SocialPost) -> Row:
        now = datetime.now()
        return apply_field_transformers({**post.to_dict(), 'create_time': now, 'updated_at': now})

    def _hashtag_rows(self, result: HashtagCollectionResult) -> List[Row]:
        return [{**self._post_row(post), 'hashtag': result.hashtag} for post in result.posts]

    def _extra_job(self, result: ExtraResult) -> tuple:
        table_name = _EXTRA_TABLES[result.kind][0]
        if result.kind == 'highlights':
            rows = [self._highlight_row(story, result.username) for story in result.stories]
            return table_name, rows, ('platform', 'highlight_id', 'post_id')
        rows = [{**self._post_row(post), 'username': result.username} for post in result.posts]
        return table_name, rows, ('platform', 'username', 'post_id')

    def _highlight_row(self, story: HighlightStory, username: str) -> Row:
        return {
            **self._story_row(story),
            'username': username,
            'highlight_id': story.highlight_id,
            'highlight_title': story.highlight_title,
        }

    def _story_row(self, story: SocialPost) -> Row:
        data = self._post_row(story)
        videos, images = story.get_videos(), story.get_images()
        thumbnails = [media.thumbnail_url for media in story.media_items if media.thumbnail_url]
        return {
            **{name: data[source] for name, source in _STORY_COLUMNS.items()},
            'video_url': videos[0].url if videos else None,
            'image_url': images[0].url if images else None,
            'thumbnail_url': thumbnails[0] if thumbnails else None,
            'create_time': data['create_time'],
            'updated_at': data['updated_at'],
        }

    # ------------------------------------------------------------------
    # 查詢
    # ------------------------------------------------------------------

    def get_active_usernames(self, platform: str) -> List[str]:
        """取得曾收集過且啟用中的使用者名稱"""
        with self.engine.connect() as connection:
            return list(connection.execute(_ACTIVE_USERNAMES_SQL, {'platform': platform}).scalars())

    def get_known_extra_ids(self, platform: str, kind: str, username: str) -> Set[str]:
        """
        已收集的精選 ID 或被標記貼文 ID

        在呼叫 Actor 之前執行：資料表不存在時丟出 StorageError，避免付費後卻無法儲存。
        """
        table_name, id_column = _EXTRA_TABLES[kind]
        query = text(
            f"SELECT DISTINCT {id_column} FROM {table_name} "
            "WHERE platform = :platform AND username = :username")
        try:
            with self.engine.connect() as connection:
                return set(connection.execute(query, {'platform': platform, 'username': username}).scalars())
        except SQLAlchemyError as error:
            raise StorageError(
                f"無法讀取 {table_name}（是否已執行 init_instagram_extras.sql？）: "
                f"{getattr(error, 'orig', None)}") from error

    def get_last_attempt(self, platform: str, target: str) -> Optional[datetime]:
        """最近一次收集的時間，不論成功與否"""
        with self.engine.connect() as connection:
            return connection.execute(
                _LAST_ATTEMPT_SQL, {'platform': platform, 'target': target}).scalar()

    def get_last_profile_time(self, platform: str, username: str) -> Optional[datetime]:
        """最近一次儲存使用者資料的時間"""
        with self.engine.connect() as connection:
            return connection.execute(
                _LAST_PROFILE_SQL, {'platform': platform, 'username': username}).scalar()
