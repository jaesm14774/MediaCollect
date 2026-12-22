"""
Hashtag 時間範圍收集 - 命令列入口

支援時間查詢的平台（Twitter）會切分成多個區間逐一收集；
其他平台的 Actor 無法指定時間，因此只抓取一次，再過濾出範圍內的貼文。
"""
import argparse
import random
import sys
import time
from typing import List, Optional

from core.batch import Outcome
from core.crawler import SocialMediaCrawler
from core.errors import CollectError
from core.factory import get_hashtag_collector_class, supported_hashtag_platforms
from core.parsing import parse_date
from core.run_log import track_run
from core.time_split import STRATEGIES, split_range
from lib.logger import get_logger

logger = get_logger('TimeSplit')

EPILOG = """
使用範例:
  python batch_time_collector.py --platform twitter --hashtag AI \\
    --start-time 2024-01 --end-time 2025-01 --split-strategy months --interval-size 1
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='Hashtag 時間範圍收集',
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=EPILOG,
    )
    parser.add_argument('--platform', type=str.lower, choices=supported_hashtag_platforms(), required=True)
    parser.add_argument('--hashtag', required=True, help='可含或不含 #，多個以逗號分隔')
    parser.add_argument('--start-time', required=True, help='起始時間（含）: YYYY-MM-DD、YYYY-MM 或 YYYY')
    parser.add_argument('--end-time', required=True, help='結束時間（不含），格式同上')
    parser.add_argument('--split-strategy', choices=STRATEGIES, default='months', help='切分單位（預設: months）')
    parser.add_argument('--interval-size', type=int, default=2, help='每個區間的單位數（預設: 2）')
    parser.add_argument('--results-type', choices=['posts', 'reels'], default='posts',
                        help='結果類型（Instagram，預設: posts）')
    parser.add_argument('--results-limit', type=int, default=50, help='每次抓取的結果數量（預設: 50）')
    parser.add_argument('--delay-min', type=int, default=10, help='區間之間的最小延遲秒數（預設: 10）')
    parser.add_argument('--delay-max', type=int, default=30, help='區間之間的最大延遲秒數（預設: 30）')
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        start, end = parse_date(args.start_time), parse_date(args.end_time)
        intervals = split_range(start, end, args.split_strategy, args.interval_size)
    except ValueError as error:
        parser.error(str(error))
    if not get_hashtag_collector_class(args.platform).supports_time_range:
        logger.info(f"{args.platform} 不支援時間查詢，改為抓取一次後過濾")
        intervals = [(start, end)]

    with track_run('batch_time_collector.py', 'time_split', vars(args)) as run:
        try:
            with SocialMediaCrawler() as crawler:
                for index, (lower, upper) in enumerate(intervals, 1):
                    if index > 1:
                        time.sleep(random.uniform(args.delay_min, max(args.delay_min, args.delay_max)))
                    logger.info(f"區間 {index}/{len(intervals)}: {lower:%Y-%m-%d} ~ {upper:%Y-%m-%d}")
                    result = crawler.collect_hashtag(
                        args.platform, args.hashtag, args.results_type, args.results_limit, lower, upper)
                    run.outcomes.append(Outcome.from_result(result))
                return 0 if crawler.report(run.outcomes) else 1
        except CollectError as error:
            run.fail(error)
            return 1


if __name__ == '__main__':
    sys.exit(main())
