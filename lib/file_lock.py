"""跨平台檔案鎖，防止排程重複執行"""
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Union

if os.name == 'nt':
    import msvcrt

    def _lock(handle) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(handle) -> None:
        # 解鎖的位置必須與上鎖時相同，否則會得到 Permission denied
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(handle) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(handle) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class AlreadyRunningError(RuntimeError):
    """另一個實例持有鎖"""


@contextmanager
def file_lock(path: Union[str, Path]) -> Iterator[None]:
    """取得獨佔鎖；已被占用時丟出 AlreadyRunningError"""
    # 用 ab+ 開啟，避免在取得鎖之前就清空持有者寫入的資訊
    with open(path, 'ab+') as handle:
        try:
            _lock(handle)
        except OSError as error:
            raise AlreadyRunningError(f"另一個 MediaCollect 實例正在執行（鎖檔: {path}）") from error
        try:
            handle.truncate(0)
            started = time.strftime('%Y-%m-%d %H:%M:%S')
            handle.write(f"PID: {os.getpid()}\nStarted: {started}\n".encode())
            handle.flush()
            yield
        finally:
            _unlock(handle)
