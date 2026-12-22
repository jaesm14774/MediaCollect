"""
統一的日誌模組

所有模組共用同一個每日日誌檔 <專案根目錄>/logs/MediaCollect_YYYY-MM-DD.log，
與執行時的工作目錄無關（工作排程器的工作目錄是 System32）。
"""
import logging
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT_NAME = 'MediaCollect'
LOG_DIR = Path(__file__).resolve().parent.parent / 'logs'
KEEP_DAYS = 30


def _use_utf8_console() -> None:
    """Windows 主控台預設 cp950，遇到無法編碼的字元會讓收集流程中斷"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError):
            pass


def _cleanup_old_logs(log_dir: Path) -> None:
    cutoff = datetime.now() - timedelta(days=KEEP_DAYS)
    for path in log_dir.glob('*_*.log'):
        try:
            if datetime.strptime(path.stem.rsplit('_', 1)[1], '%Y-%m-%d') < cutoff:
                path.unlink()
        except (ValueError, OSError):
            continue


def _configure() -> logging.Logger:
    root = logging.getLogger(ROOT_NAME)
    if root.handlers:
        return root

    _use_utf8_console()
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    _cleanup_old_logs(LOG_DIR)

    formatter = logging.Formatter(
        '%(asctime)s - %(name)s - %(levelname)s - %(message)s', datefmt='%Y-%m-%d %H:%M:%S'
    )
    file_handler = logging.FileHandler(
        LOG_DIR / f'{ROOT_NAME}_{datetime.now():%Y-%m-%d}.log', encoding='utf-8'
    )
    file_handler.setLevel(logging.DEBUG)
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    for handler in (file_handler, console_handler):
        handler.setFormatter(formatter)
        root.addHandler(handler)

    root.setLevel(logging.DEBUG)
    root.propagate = False
    return root


def get_logger(name: str = '') -> logging.Logger:
    """取得 logger；name 會成為 MediaCollect 之下的子名稱"""
    root = _configure()
    return root.getChild(name) if name else root
