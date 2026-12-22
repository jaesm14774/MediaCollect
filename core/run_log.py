"""
執行紀錄：將每次執行與過程中的日誌寫入 MySQL 的 logs 資料庫

- mediacollect_runs   每次執行一列；開始時就寫入，程式被強制結束也留有紀錄
- mediacollect_logs   每行日誌一列，標明當時正在處理的平台與目標

日誌由背景執行緒批次寫入。資料庫無法使用時只提出警告，收集照常進行，
檔案日誌（lib/logger.py）則不受影響。
"""
import json
import logging
import os
import socket
import threading
import time
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta
from typing import Any, Deque, Dict, Iterator, List, Optional, Tuple

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import InterfaceError, OperationalError

from config.platform_config import LOG_DB_KEEP_DAYS, LOG_DB_LEVEL, LOG_DB_NAME
from core.batch import Outcome
from core.database_manager import create_mysql_engine
from lib.logger import ROOT_NAME, get_logger

logger = get_logger('RunLog')

FLUSH_SECONDS = 2
HEARTBEAT_SECONDS = 30
STOP_SECONDS = 30                    # 結束時最多等待多久寫完剩餘的日誌
LOST_AFTER = timedelta(minutes=10)   # 心跳停止多久後視為被強制結束
MAX_QUEUE = 20_000                   # 資料庫中斷時最多暫存的筆數
BATCH_ROWS = 500
MAX_MESSAGE = 10_000
MAX_TRACEBACK = 50_000

# 這些是日誌模組自己的訊息，不寫入資料庫，避免寫入失敗時無限循環
_FILE_ONLY = {'skip_db': True}

_target: ContextVar[Tuple[Optional[str], Optional[str]]] = ContextVar('log_target', default=(None, None))

_INSERT_RUN = text("""
    INSERT INTO mediacollect_runs (entrypoint, mode, arguments, status, host, pid, started_at, last_seen_at)
    VALUES (:entrypoint, :mode, :arguments, 'running', :host, :pid, :now, :now)
""")
_FINISH_RUN = text("""
    UPDATE mediacollect_runs
    SET status = :status, error_message = :error_message,
        success_count = :success_count, partial_count = :partial_count, failed_count = :failed_count,
        post_count = :post_count, story_count = :story_count,
        last_seen_at = :now, finished_at = :now
    WHERE id = :run_id
""")
# 電腦睡眠或資料庫中斷過久時會被其他執行標為 lost，恢復後改回 running
_HEARTBEAT = text("""
    UPDATE mediacollect_runs SET last_seen_at = :now, status = 'running'
    WHERE id = :run_id AND finished_at IS NULL
""")
_MARK_LOST = text("""
    UPDATE mediacollect_runs SET status = 'lost'
    WHERE status = 'running' AND host = :host AND last_seen_at < :cutoff
""")
_DELETE_OLD_LOGS = text("DELETE FROM mediacollect_logs WHERE logged_at < :cutoff LIMIT 5000")
_INSERT_LOG = text("""
    INSERT INTO mediacollect_logs
        (run_id, logged_at, level, component, platform, target, message, traceback, source, process_id, thread_name)
    VALUES
        (:run_id, :logged_at, :level, :component, :platform, :target, :message, :traceback, :source,
         :process_id, :thread_name)
""")


@contextmanager
def log_target(platform: str, target: str) -> Iterator[None]:
    """區塊內的日誌都標上平台與目標；各執行緒互不影響"""
    token = _target.set((platform, target))
    try:
        yield
    finally:
        _target.reset(token)


def _clean(value: Optional[str], limit: int) -> Optional[str]:
    """移除無法寫入的字元；過長時保留頭尾，例外類型與原因通常在這兩處"""
    if value is None:
        return None
    value = value.encode('utf-8', 'replace').decode('utf-8')
    if len(value) <= limit:
        return value
    marker = f'\n... 省略 {len(value) - limit} 字 ...\n'
    if limit <= len(marker) * 2:
        return value[:limit]
    half = (limit - len(marker)) // 2
    return value[:half] + marker + value[-half:]


class DatabaseLogHandler(logging.Handler):
    """將日誌放進佇列，由背景執行緒寫入 mediacollect_logs"""

    def __init__(self, engine: Engine, run_id: int, is_main: bool = True):
        super().__init__(LOG_DB_LEVEL)
        self.engine = engine
        self.run_id = run_id
        self.is_main = is_main           # 心跳與清理只由主進程負責
        self.lost = 0
        self._queue: Deque[Dict[str, Any]] = deque()
        self._pending: List[Dict[str, Any]] = []
        self._write_lock = threading.Lock()
        self._stopping = threading.Event()
        self._is_down = False
        self._formatter = logging.Formatter()
        self._thread = threading.Thread(target=self._work, name='RunLog', daemon=True)
        self._thread.start()

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, 'skip_db', False):
            return
        try:
            platform, target = _target.get()
            exc_info = record.exc_info
            if len(self._queue) >= MAX_QUEUE:
                self.lost += 1
                return
            self._queue.append({
                'run_id': self.run_id,
                'logged_at': datetime.fromtimestamp(record.created),
                'level': record.levelname[:10],
                'component': record.name.removeprefix(f'{ROOT_NAME}.')[:50],
                'platform': _clean(platform, 20),
                'target': _clean(target, 200),
                'message': _clean(record.getMessage(), MAX_MESSAGE),
                'traceback': _clean(self._formatter.formatException(exc_info), MAX_TRACEBACK)
                if exc_info and exc_info[0] else None,
                'source': f'{record.filename}:{record.lineno} {record.funcName}'[:150],
                'process_id': record.process,
                'thread_name': (record.threadName or '')[:50],
            })
        except Exception:
            self.handleError(record)

    def write_queued(self) -> None:
        """寫入目前累積的日誌；連線中斷時保留到下次，不會丟出例外"""
        with self._write_lock:
            while self._pending or self._queue:
                while self._queue and len(self._pending) < BATCH_ROWS:
                    self._pending.append(self._queue.popleft())
                try:
                    with self.engine.begin() as connection:
                        for row in self._pending:
                            connection.execute(_INSERT_LOG, row)
                except (OperationalError, InterfaceError) as error:
                    self._warn_down(error)
                    return
                except Exception as error:
                    # 重試也不會成功，捨棄這批以免堵住後面的日誌
                    self.lost += len(self._pending)
                    self._warn_down(error)
                else:
                    self._is_down = False
                self._pending = []

    def stop(self) -> None:
        """寫完剩餘的日誌並停止背景執行緒"""
        self._stopping.set()
        self._thread.join(timeout=STOP_SECONDS)
        lost = self.lost + len(self._pending) + len(self._queue)
        if lost:
            logger.warning(f"有 {lost} 筆日誌未能寫入資料庫，請查看檔案日誌", extra=_FILE_ONLY)

    def _work(self) -> None:
        cleaning = self.is_main
        next_heartbeat = time.monotonic() + HEARTBEAT_SECONDS
        while not self._stopping.wait(FLUSH_SECONDS):
            self.write_queued()
            if self.is_main and time.monotonic() >= next_heartbeat:
                self._heartbeat()
                next_heartbeat = time.monotonic() + HEARTBEAT_SECONDS
            if cleaning:
                cleaning = self._delete_old_logs()
        self.write_queued()

    def _heartbeat(self) -> None:
        try:
            with self.engine.begin() as connection:
                connection.execute(_HEARTBEAT, {'now': datetime.now(), 'run_id': self.run_id})
        except Exception as error:
            self._warn_down(error)

    def _delete_old_logs(self) -> bool:
        """刪除一批過期日誌，還有剩餘時回傳 True；分批進行才不會耽誤寫入"""
        cutoff = datetime.now() - timedelta(days=LOG_DB_KEEP_DAYS)
        try:
            with self.engine.begin() as connection:
                return connection.execute(_DELETE_OLD_LOGS, {'cutoff': cutoff}).rowcount > 0
        except Exception as error:
            self._warn_down(error)
            return False

    def _warn_down(self, error: Exception) -> None:
        """同一次中斷只警告一次"""
        if not self._is_down:
            self._is_down = True
            logger.warning(f"日誌寫入資料庫失敗: {_reason(error)}", extra=_FILE_ONLY)


def _reason(error: Exception) -> str:
    # str(error) 會附上 SQL 與整筆參數，只保留資料庫回傳的原因
    return str(getattr(error, 'orig', None) or error)


class Run:
    """一次執行的結果；由入口程式填入，結束時寫入 mediacollect_runs"""

    def __init__(self) -> None:
        self.outcomes: List[Outcome] = []
        self.error: Optional[str] = None
        self.aborted: Optional[str] = None   # crashed 或 interrupted

    def fail(self, error: object) -> None:
        """記錄讓整次執行無法完成的原因"""
        self.error = str(error)
        logger.error(self.error)

    @property
    def status(self) -> str:
        if self.aborted:
            return self.aborted
        if self.error or any(not item.success for item in self.outcomes):
            return 'failed'
        return 'partial' if any(item.is_partial for item in self.outcomes) else 'success'

    def summary(self) -> Dict[str, Any]:
        failed = sum(not item.success for item in self.outcomes)
        partial = sum(item.is_partial for item in self.outcomes)
        return {
            'status': self.status,
            'error_message': _clean(self.error, MAX_MESSAGE),
            'success_count': len(self.outcomes) - failed - partial,
            'partial_count': partial,
            'failed_count': failed,
            'post_count': sum(item.post_count for item in self.outcomes),
            'story_count': sum(item.story_count for item in self.outcomes),
        }


@contextmanager
def track_run(entrypoint: str, mode: str, arguments: Dict[str, Any]) -> Iterator[Run]:
    """
    記錄一次執行

    未預期的例外會連同堆疊寫入日誌後再往外丟；排程執行時主控台視窗會直接關閉，
    這是唯一能看到原因的地方。
    """
    run = Run()
    handler = _start(entrypoint, mode, arguments)
    try:
        yield run
    except KeyboardInterrupt:
        run.aborted, run.error = 'interrupted', '使用者中斷執行'
        logger.warning(run.error)
        raise
    except BaseException as error:
        run.aborted, run.error = 'crashed', f'{type(error).__name__}: {_reason(error)}'
        logger.critical("程式因未預期的錯誤中止", exc_info=True)
        raise
    finally:
        if handler:
            _finish(handler, run)


def _start(entrypoint: str, mode: str, arguments: Dict[str, Any]) -> Optional[DatabaseLogHandler]:
    if not LOG_DB_NAME:
        return None
    now, host = datetime.now(), socket.gethostname()[:100]
    given = {key: value for key, value in arguments.items() if value is not None and value is not False}
    try:
        engine = _create_engine()
        with engine.begin() as connection:
            connection.execute(_MARK_LOST, {'host': host, 'cutoff': now - LOST_AFTER})
            run_id = connection.execute(_INSERT_RUN, {
                'entrypoint': entrypoint, 'mode': mode, 'host': host, 'pid': os.getpid(), 'now': now,
                'arguments': json.dumps(given, ensure_ascii=False, default=str),
            }).lastrowid
    except Exception as error:
        logger.warning(
            f"無法使用日誌資料庫 {LOG_DB_NAME}，本次只寫入檔案: {_reason(error)}"
            "（尚未建立資料表時，請執行 init_logs_database.sql）")
        return None
    handler = _attach(engine, run_id)
    logger.info(f"開始執行 #{run_id}: {entrypoint} {mode}")
    return handler


def _finish(handler: DatabaseLogHandler, run: Run) -> None:
    summary = run.summary()
    logger.info(f"結束執行 #{handler.run_id}: {summary['status']}")
    logging.getLogger(ROOT_NAME).removeHandler(handler)
    handler.stop()
    try:
        with handler.engine.begin() as connection:
            connection.execute(_FINISH_RUN, {**summary, 'now': datetime.now(), 'run_id': handler.run_id})
    except Exception as error:
        logger.warning(f"無法更新執行紀錄 #{handler.run_id}: {_reason(error)}")
    handler.engine.dispose()


def _create_engine() -> Engine:
    return create_mysql_engine(LOG_DB_NAME, connect_timeout=5, read_timeout=30, write_timeout=30)


def _attach(engine: Engine, run_id: int, is_main: bool = True) -> DatabaseLogHandler:
    root = logging.getLogger(ROOT_NAME)
    for handler in _handlers():
        root.removeHandler(handler)
    handler = DatabaseLogHandler(engine, run_id, is_main)
    root.addHandler(handler)
    return handler


def _handlers() -> List[DatabaseLogHandler]:
    return [item for item in logging.getLogger(ROOT_NAME).handlers if isinstance(item, DatabaseLogHandler)]


# ----------------------------------------------------------------------
# 多進程：子進程不會繼承 handler，需要另外接上同一次執行
# ----------------------------------------------------------------------

def current_run_id() -> Optional[int]:
    """目前的執行編號；未寫入資料庫時為 None"""
    handlers = _handlers()
    return handlers[0].run_id if handlers else None


def join_run(run_id: Optional[int]) -> None:
    """讓子進程的日誌寫入同一次執行；作為 ProcessPoolExecutor 的 initializer"""
    if run_id is None:
        return
    try:
        _attach(_create_engine(), run_id, is_main=False)
    except Exception as error:
        logger.warning(f"子進程無法使用日誌資料庫: {_reason(error)}")


def flush() -> None:
    """立即寫入累積的日誌；子進程結束時不會等待背景執行緒"""
    for handler in _handlers():
        handler.write_queued()
