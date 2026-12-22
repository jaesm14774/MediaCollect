"""帳號清單（accounts.txt）載入"""
from pathlib import Path
from typing import Dict, List, Union

from core.data_models import PlatformType
from lib.logger import get_logger

logger = get_logger('Accounts')


def load_accounts(file_path: Union[str, Path]) -> Dict[str, List[str]]:
    """
    讀取帳號清單，只回傳有帳號的平台

    格式為 [platform] 區段，其下每行一個帳號；# 開頭為註解。
    檔案不存在時丟出 FileNotFoundError。
    """
    supported = {platform.value for platform in PlatformType}
    accounts: Dict[str, List[str]] = {}
    platform = None

    # utf-8-sig：容許記事本存檔時加上的 BOM
    for line in Path(file_path).read_text(encoding='utf-8-sig').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('[') and line.endswith(']'):
            platform = line[1:-1].strip().lower()
            if platform not in supported:
                logger.warning(f"帳號清單中有不支援的平台，略過該區段: {platform}")
                platform = None
            continue
        if platform is None:
            continue
        names = accounts.setdefault(platform, [])
        name = line.lstrip('@')
        if name not in names:
            names.append(name)

    for name, usernames in accounts.items():
        logger.info(f"已載入 {name} 帳號 {len(usernames)} 個: {', '.join(usernames)}")
    return accounts
