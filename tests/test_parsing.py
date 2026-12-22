from datetime import datetime

import pytest

from core.parsing import image_extension, normalize_hashtags, parse_date, parse_datetime
from core.time_split import split_range

EXPECTED = datetime(2025, 10, 14, 18, 40, 24)


@pytest.mark.parametrize('value', [
    1760467224,
    1760467224000,
    '2025-10-14T18:40:24.000Z',
    '2025-10-15T02:40:24+08:00',
    'Tue Oct 14 18:40:24 +0000 2025',
])
def test_datetimes_become_naive_utc(value):
    assert parse_datetime(value) == EXPECTED


def test_text_dates():
    assert parse_datetime('Joined December 2020') == datetime(2020, 12, 1)
    assert parse_datetime('Tuesday, 14 October 2025 at 18:40') == datetime(2025, 10, 14, 18, 40)


@pytest.mark.parametrize('value', [None, '', 'yesterday', True])
def test_unreadable_datetime_is_none(value):
    assert parse_datetime(value) is None


def test_parse_date():
    assert parse_date('2024-02') == datetime(2024, 2, 1)
    assert 6 < (datetime.now() - parse_date('7 days')).total_seconds() / 86400 < 8
    with pytest.raises(ValueError):
        parse_date('last tuesday')


@pytest.mark.parametrize('value', ['#a, b ,,#a', ['#a', 'b', 'a']])
def test_normalize_hashtags(value):
    assert normalize_hashtags(value) == ['a', 'b']


def test_image_extension():
    assert image_extension('https://x/y.PNG?z=1') == 'png'
    assert image_extension('https://x/y') == 'jpg'


def test_split_range_is_contiguous_and_keeps_month_end():
    parts = split_range(datetime(2024, 1, 31), datetime(2024, 5, 1), 'months', 1)
    assert [start for start, _ in parts][:3] == [
        datetime(2024, 1, 31), datetime(2024, 2, 29), datetime(2024, 3, 31)]
    assert all(left[1] == right[0] for left, right in zip(parts, parts[1:]))
    assert parts[-1][1] == datetime(2024, 5, 1)


@pytest.mark.parametrize('args', [('months', 0), ('weeks', 1)])
def test_split_range_rejects_bad_input(args):
    with pytest.raises(ValueError):
        split_range(datetime(2024, 1, 1), datetime(2024, 2, 1), *args)
