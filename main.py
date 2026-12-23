"""通用社群媒體資料收集系統 - 命令列入口"""
import argparse
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional

from config.accounts_loader import load_accounts
from config.platform_config import PLATFORM_SETTINGS, PROJECT_ROOT, get_platform_setting
from core.batch import Outcome
from core.crawler import SocialMediaCrawler
from core.errors import CollectError
from core.factory import supported_hashtag_platforms, supported_platforms
from core.options import CollectOptions
from core.run_log import Run, track_run
from lib.file_lock import AlreadyRunningError, file_lock
from lib.logger import get_logger

logger = get_logger()

LOCK_FILE = PROJECT_ROOT / 'media_collect.lock'
BATCH_MODES = ('daily', 'batch', 'all', 'extras')

EPILOG = """
使用範例:
  python main.py --mode daily                                   # 收集 accounts.txt 的帳號
  python main.py --mode daily --multiprocess --num-processes 4  # 多進程
  python main.py --mode daily --async --concurrent-limit 5      # 多執行緒
  python main.py --mode single --platform instagram --username nasa
  python main.py --mode single --platform facebook --username nasa --posts-newer-than "1 month"
  python main.py --mode hashtag --platform instagram --hashtag "travel,food" --results-type reels
  python main.py --mode batch --platform twitter                # 收集資料庫中的既有使用者
  python main.py --mode all                                     # 同上，所有啟用的平台
  python main.py --mode extras                                  # 立即補抓精選與被標記的貼文
  python main.py                                                # 互動式
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='通用社群媒體資料收集系統',
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=EPILOG,
    )
    parser.add_argument('--mode', choices=['daily', 'batch', 'single', 'hashtag', 'interactive', 'all', 'extras'],
                        help='執行模式（省略時依其他參數判斷，預設為互動式）')
    parser.add_argument('--platform', type=str.lower, choices=supported_platforms(), help='平台名稱')

    single = parser.add_argument_group('單一使用者')
    single.add_argument('--username', help='使用者名稱')
    single.add_argument('--post-limit', type=int, help='貼文數量')
    single.add_argument('--reel-limit', type=int, help='Reels 數量（Instagram）')
    single.add_argument('--story-limit', type=int, help='限時動態數量（Instagram）')
    single.add_argument('--photo-limit', type=int, help='照片數量（Facebook）')
    single.add_argument('--posts-newer-than', help='只抓此日期之後的貼文，例: 2024-01-01、"2 months"')
    single.add_argument('--posts-older-than', help='只抓此日期之前的貼文')
    single.add_argument('--caption-text', action='store_true', default=None, help='提取影片字幕（Facebook）')

    hashtag = parser.add_argument_group('Hashtag')
    hashtag.add_argument('--hashtag', help='可含或不含 #，多個以逗號分隔')
    hashtag.add_argument('--results-type', default='posts', choices=['posts', 'reels'],
                         help='結果類型（Instagram，預設: posts）')
    hashtag.add_argument('--results-limit', type=int, default=50, help='結果數量（預設: 50）')

    batch = parser.add_argument_group('批次')
    batch.add_argument('--accounts-file', default='accounts.txt', help='帳號清單（預設: accounts.txt）')
    batch.add_argument('--full-highlights', action='store_true',
                       help='搭配 extras：補抓全部舊精選，按則收費，一個帳號可能超過 $4')
    batch.add_argument('--async', dest='use_threads', action='store_true', help='以多執行緒並行')
    batch.add_argument('--concurrent-limit', type=int, default=3, help='執行緒數量（預設: 3）')
    batch.add_argument('--multiprocess', action='store_true', help='以多進程並行')
    batch.add_argument('--num-processes', type=int, help='進程數量（預設: CPU 核心數）')
    return parser


def infer_mode(args: argparse.Namespace) -> str:
    if args.mode:
        return args.mode
    if args.platform and args.username:
        return 'single'
    if args.platform and args.hashtag:
        return 'hashtag'
    return 'interactive'


def is_enabled(platform: str) -> bool:
    return get_platform_setting(platform, 'enabled', False)


def batch_targets(args: argparse.Namespace, crawler: SocialMediaCrawler) -> Dict[str, List[str]]:
    """依模式決定要收集的帳號"""
    if args.mode == 'batch':
        return {args.platform: crawler.db.get_active_usernames(args.platform)}
    if args.mode == 'all':
        return {name: crawler.db.get_active_usernames(name) for name in PLATFORM_SETTINGS if is_enabled(name)}

    path = Path(args.accounts_file)
    try:
        accounts = load_accounts(path if path.is_absolute() else PROJECT_ROOT / path)
    except FileNotFoundError as error:
        raise CollectError(f"找不到帳號清單: {error.filename}（可複製 accounts.example.txt）") from error
    for name in accounts:
        if not is_enabled(name):
            logger.info(f"[{name}] 平台未啟用，略過")
    return {name: usernames for name, usernames in accounts.items() if is_enabled(name)}


def run_batch(args: argparse.Namespace, crawler: SocialMediaCrawler) -> List[Outcome]:
    processes = (args.num_processes or os.cpu_count() or 1) if args.multiprocess else 0
    threads = args.concurrent_limit if args.use_threads else 0
    targets = batch_targets(args, crawler)
    outcomes = crawler.collect_batch(targets, threads=threads, processes=processes)
    if args.mode == 'daily':
        # 放在最後，額度不足或失敗時不影響每天必抓的內容
        outcomes += crawler.collect_extras(targets)
    return outcomes


def run_extras(args: argparse.Namespace, crawler: SocialMediaCrawler) -> List[Outcome]:
    targets = {args.platform or 'instagram': [args.username]} if args.username else batch_targets(args, crawler)
    return crawler.collect_extras(targets, force=True, full=args.full_highlights)


def run_single(args: argparse.Namespace, crawler: SocialMediaCrawler) -> List[Outcome]:
    options = CollectOptions.for_platform(
        args.platform,
        post_limit=args.post_limit,
        reel_limit=args.reel_limit,
        story_limit=args.story_limit,
        photo_limit=args.photo_limit,
        posts_newer_than=args.posts_newer_than,
        posts_older_than=args.posts_older_than,
        caption_text=args.caption_text,
    )
    return [Outcome.from_result(crawler.collect_user(args.platform, args.username, options))]


def run_hashtag(args: argparse.Namespace, crawler: SocialMediaCrawler) -> List[Outcome]:
    return [Outcome.from_result(crawler.collect_hashtag(
        args.platform, args.hashtag, args.results_type, args.results_limit))]


def choose(title: str, options: List[str]) -> str:
    """顯示編號選單，直到輸入有效的選項"""
    print(f"\n{title}")
    for index, option in enumerate(options, 1):
        print(f"  {index}. {option}")
    while True:
        answer = input('>>> ').strip()
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return options[int(answer) - 1]
        print(f"請輸入 1 ~ {len(options)}")


def ask(title: str, default: Optional[str] = None) -> str:
    while True:
        answer = input(f"\n{title}\n>>> ").strip() or default
        if answer:
            return answer


def prompt_for_args(args: argparse.Namespace) -> None:
    """互動式補齊參數，並將模式改為 single 或 hashtag"""
    if choose('請選擇收集模式', ['使用者', 'Hashtag']) == '使用者':
        args.mode = 'single'
        args.platform = choose('請選擇平台', supported_platforms())
        args.username = ask('請輸入使用者名稱')
        return
    args.mode = 'hashtag'
    args.platform = choose('請選擇平台', supported_hashtag_platforms())
    args.hashtag = ask('請輸入 hashtag（多個以逗號分隔）')
    if args.platform == 'instagram':
        args.results_type = choose('請選擇結果類型', ['posts', 'reels'])
    limit = ask('請輸入結果數量（預設: 50）', '50')
    args.results_limit = int(limit) if limit.isdigit() else 50


def collect(args: argparse.Namespace, run: Run) -> bool:
    """執行收集；沒有任何目標失敗時回傳 True"""
    handler = {'single': run_single, 'hashtag': run_hashtag, 'extras': run_extras}.get(args.mode, run_batch)
    with SocialMediaCrawler() as crawler:
        run.outcomes = handler(args, crawler)
        if not run.outcomes:
            run.fail("沒有可收集的目標")
            return False
        return crawler.report(run.outcomes)


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.mode = infer_mode(args)

    if args.mode == 'interactive':
        prompt_for_args(args)
    if args.mode in ('single', 'hashtag', 'batch') and not args.platform:
        parser.error(f'{args.mode} 模式需要指定 --platform')
    if args.mode == 'single' and not args.username:
        parser.error('single 模式需要指定 --username')
    if args.mode == 'hashtag' and not args.hashtag:
        parser.error('hashtag 模式需要指定 --hashtag')

    with track_run('main.py', args.mode, vars(args)) as run:
        try:
            if args.mode in BATCH_MODES:
                with file_lock(LOCK_FILE):
                    return 0 if collect(args, run) else 1
            return 0 if collect(args, run) else 1
        except (CollectError, AlreadyRunningError) as error:
            run.fail(error)
        return 1


if __name__ == '__main__':
    sys.exit(main())
