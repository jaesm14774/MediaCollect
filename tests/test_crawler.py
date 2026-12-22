import os
from datetime import datetime

import pytest

import main
from config.platform_config import APIFY_ACTORS
from core import batch
from core.apify_runner import ActorResult
from core.batch import Outcome
from core.errors import FetchError, UnsupportedPlatformError
from lib.media_downloader import DownloadStatus

IG = APIFY_ACTORS['instagram']
USER = {'id': '1', 'username': 'demo'}
POST = {'shortCode': 'P1', 'displayUrl': 'https://x/1.jpg', 'timestamp': '2025-01-15T00:00:00Z'}
STORY = {'storyId': 'S1', 'imageUrl': 'https://x/2.jpg', 'takenAt': 1760467224}
HEALTHY = {IG['profile']: [USER], IG['post']: [POST], IG['story']: [STORY]}


def test_successful_collection(make_crawler):
    crawler = make_crawler(HEALTHY)
    result = crawler.collect_user('instagram', 'demo')
    assert result.success and not result.errors
    assert (len(result.posts), len(result.stories)) == (1, 1)
    assert crawler.db.history == [('demo', True, None)]
    assert crawler.report([Outcome.from_result(result)]) is True
    assert crawler.messages == []


def test_media_paths_are_stable(make_crawler, tmp_path):
    result = make_crawler(HEALTHY).collect_user('instagram', 'demo')
    assert result.posts[0].media_items[0].local_path == os.path.join(str(tmp_path), 'demo', 'P1_0.jpg')


def test_failed_step_is_partial_and_keeps_other_data(make_crawler):
    crawler = make_crawler({**HEALTHY, IG['story']: FetchError('Access denied')})
    result = crawler.collect_user('instagram', 'demo')
    assert result.success and result.is_partial
    assert len(result.posts) == 1
    assert 'Access denied' in crawler.db.history[0][2]
    assert crawler.report([Outcome.from_result(result)]) is True
    assert '部分失敗 1' in crawler.messages[0]


@pytest.mark.parametrize('profile', [FetchError('boom'), [], ActorResult(error='denied')])
def test_missing_profile_is_a_failure(make_crawler, profile):
    crawler = make_crawler({**HEALTHY, IG['profile']: profile})
    result = crawler.collect_user('instagram', 'demo')
    assert not result.success and result.errors
    assert crawler.db.saved == []
    assert crawler.db.history[0][1] is False
    assert crawler.report([Outcome.from_result(result)]) is False
    assert len(crawler.messages) == 1


def test_database_failure_is_reported_but_media_is_kept(make_crawler):
    crawler = make_crawler(HEALTHY, fail_db=True)
    result = crawler.collect_user('instagram', 'demo')
    assert not result.success
    assert result.posts[0].media_items[0].local_path
    assert crawler.db.history[0][1] is False


def test_download_failure_is_partial(make_crawler):
    result = make_crawler(HEALTHY, download=DownloadStatus.FAILED).collect_user('instagram', 'demo')
    assert result.is_partial and '2/2' in result.error_message


def test_unrecognised_format_is_reported(make_crawler):
    result = make_crawler({**HEALTHY, IG['post']: [{'renamed_id': 1}]}).collect_user('instagram', 'demo')
    assert result.is_partial and '格式無法辨識' in result.error_message


def test_hashtag_range_is_filtered_when_actor_cannot(make_crawler):
    late = {**POST, 'shortCode': 'P2', 'timestamp': '2025-03-01T00:00:00Z'}
    crawler = make_crawler({IG['hashtag']: [POST, late]})
    result = crawler.collect_hashtag(
        'instagram', 'sun', start=datetime(2025, 1, 1), end=datetime(2025, 2, 1))
    assert [post.post_id for post in result.posts] == ['P1']
    assert crawler.db.history[0][0] == 'hashtag_sun_20250101_20250201'


@pytest.mark.parametrize('threads', [0, 2])
def test_batch_continues_after_a_crash(make_crawler, monkeypatch, threads):
    monkeypatch.setattr(batch.time, 'sleep', lambda seconds: None)
    crawler = make_crawler(HEALTHY)
    collect_user = crawler.collect_user

    def flaky(platform, username):
        if username == 'bad':
            raise RuntimeError('crash')
        return collect_user(platform, username)

    monkeypatch.setattr(crawler, 'collect_user', flaky)
    outcomes = crawler.collect_batch({'instagram': ['good', 'bad']}, threads=threads)
    assert sorted((item.target, item.success) for item in outcomes) == [('bad', False), ('good', True)]


def test_unsupported_platform(make_crawler):
    with pytest.raises(UnsupportedPlatformError):
        make_crawler({}).collect_hashtag('facebook', 'sun')


@pytest.mark.parametrize('argv, mode', [
    (['--platform', 'instagram', '--username', 'demo'], 'single'),
    (['--platform', 'instagram', '--hashtag', 'sun'], 'hashtag'),
    (['--mode', 'daily'], 'daily'),
    ([], 'interactive'),
])
def test_mode_inference(argv, mode):
    assert main.infer_mode(main.build_parser().parse_args(argv)) == mode


@pytest.mark.parametrize('success, code', [(True, 0), (False, 1)])
def test_daily_exit_code(make_crawler, monkeypatch, tmp_path, success, code):
    accounts = tmp_path / 'accounts.txt'
    accounts.write_text('[instagram]\n@demo\ndemo\n# note\n[unknown]\nx\n', encoding='utf-8-sig')
    responses = HEALTHY if success else {IG['profile']: FetchError('boom')}
    monkeypatch.setattr(main, 'SocialMediaCrawler', lambda: make_crawler(responses))
    monkeypatch.setattr(main, 'LOCK_FILE', tmp_path / 'test.lock')
    assert main.main(['--mode', 'daily', '--accounts-file', str(accounts)]) == code
