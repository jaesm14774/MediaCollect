"""將時間範圍切分為多個區間"""
from datetime import datetime
from typing import List, Tuple

from dateutil.relativedelta import relativedelta

STRATEGIES = ('days', 'months', 'years')


def split_range(
    start: datetime, end: datetime, strategy: str = 'months', size: int = 2
) -> List[Tuple[datetime, datetime]]:
    """切分為連續的 [開始, 結束) 區間；最後一段以 end 為止"""
    if strategy not in STRATEGIES:
        raise ValueError(f"不支援的切分策略: {strategy}")
    if size < 1:
        raise ValueError("區間大小必須大於 0")
    if start >= end:
        raise ValueError(f"起始時間必須早於結束時間: {start:%Y-%m-%d} >= {end:%Y-%m-%d}")

    bounds, index = [start], 1
    while bounds[-1] < end:
        # 由起點累加，避免月底日期（如 1/31）逐次相加後偏移
        bounds.append(min(start + relativedelta(**{strategy: size * index}), end))
        index += 1
    return list(zip(bounds, bounds[1:]))
