import os
import pickle
from datetime import datetime, timedelta

import pytest

import main
from config.platform_config import APIFY_ACTORS, PLATFORM_SETTINGS
from core import batch
from core.apify_runner import ActorResult, classify
from core.batch import Outcome
from core.errors import FetchError, UnsupportedPlatformError
from lib.media_downloader import DownloadStatus

IG = APIFY_ACTORS['instagram']
USER = {'id': '1', 'username': 'demo'}
POST = {'shortCode': 'P1', 'displayUrl': 'https://x/1.jpg', 'timestamp': '2025-01-15T00:00:00Z'}
STORY = {'storyId': 'S1', 'imageUrl': 'https://x/2.jpg', 'takenAt': 1760467224}
HEALTHY = {IG['profile']: [USER], IG['post']: [POST], IG['story']: [STORY]}
NO_EXTRAS = {IG['highlight']: [{'username': 'demo', 'highlights': []}]}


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


@pytest.mark.parametrize('days_ago, fetched', [(None, True), (6, False), (7, True)])
def test_profile_interval(make_crawler, days_ago, fetched):
    actors = APIFY_ACTORS['threads']
    crawler = make_crawler({
        actors['profile']: [{'username': 'demo', 'pk': '5'}], actors['post']: [{'code': 'A'}]})
    if days_ago is not None:
        crawler.db.profiles['demo'] = datetime.now() - timedelta(days=days_ago)
    result = crawler.collect_user('threads', 'demo')
    assert result.success and not result.errors and len(result.posts) == 1
    assert (result.user is not None) is fetched
    assert (actors['profile'] in [actor for actor, _ in crawler.runner.calls]) is fetched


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

    def flaky(platform, username, **kwargs):
        if username == 'bad':
            raise RuntimeError('crash')
        return collect_user(platform, username, **kwargs)

    monkeypatch.setattr(crawler, 'collect_user', flaky)
    outcomes = crawler.collect_batch({'instagram': ['good', 'bad']}, threads=threads)
    assert sorted((item.target, item.success) for item in outcomes) == [('bad', False), ('good', True)]


class PerUserRunner:
    """依輸入的帳號回傳各自的資料，並記錄每次呼叫"""

    def __init__(self, stories):
        self.stories = stories
        self.calls = []

    def run(self, actor_id, run_input, timeout=300):
        self.calls.append((actor_id, run_input))
        if actor_id == IG['profile']:
            name = run_input['usernames'][0].rstrip('/').split('/')[-1]
            return ActorResult(items=[{'id': name, 'username': name}])
        if actor_id == IG['story']:
            if isinstance(self.stories, Exception):
                raise self.stories
            return self.stories
        if actor_id == IG['post']:
            return ActorResult(items=[{**POST, 'shortCode': f"P_{run_input['username'][0]}"}])
        return ActorResult()

    def inputs(self, actor_id):
        return [run_input for actor, run_input in self.calls if actor == actor_id]


def collect_instagram_batch(make_crawler, monkeypatch, stories, usernames, **kwargs):
    monkeypatch.setattr(batch.time, 'sleep', lambda seconds: None)
    crawler = make_crawler({})
    crawler.runner = PerUserRunner(stories)
    outcomes = crawler.collect_batch({'instagram': usernames}, **kwargs)
    return crawler, {item.target: item for item in outcomes}


def story(story_id, username):
    return {**STORY, 'storyId': story_id, 'username': username}


@pytest.mark.parametrize('threads', [0, 2])
def test_batch_fetches_all_stories_in_one_run(make_crawler, monkeypatch, threads):
    stories = ActorResult(items=[story('S1', 'Ann'), story('S2', 'bob'), story('S3', 'Ann')])
    crawler, outcomes = collect_instagram_batch(
        make_crawler, monkeypatch, stories, ['ann', 'bob', 'cat'], threads=threads)
    assert crawler.runner.inputs(IG['story']) == [{'usernames': ['ann', 'bob', 'cat']}]
    saved = {result.username: sorted(post.post_id for post in result.stories) for result in crawler.db.saved}
    assert saved == {'ann': ['S1', 'S3'], 'bob': ['S2'], 'cat': []}
    assert not any(item.errors for item in outcomes.values())


@pytest.mark.parametrize('stories', [FetchError('boom'), RuntimeError('boom'), ActorResult(error='boom')])
def test_failed_story_run_is_partial_for_everyone(make_crawler, monkeypatch, stories):
    crawler, outcomes = collect_instagram_batch(make_crawler, monkeypatch, stories, ['ann', 'bob'])
    assert len(crawler.runner.inputs(IG['story'])) == 1
    for item in outcomes.values():
        assert item.is_partial and 'boom' in item.errors[0]
        assert item.post_count == 1


def test_partial_story_run_keeps_items_and_reports_the_error(make_crawler, monkeypatch):
    stories = ActorResult(items=[story('S1', 'ann')], error='timed out')
    _, outcomes = collect_instagram_batch(make_crawler, monkeypatch, stories, ['ann', 'bob'])
    assert outcomes['ann'].story_count == 1
    assert all('timed out' in item.errors[0] for item in outcomes.values())


def story_error(**fields):
    """限時動態 Actor 對單一帳號抓取失敗時回傳的項目"""
    return {'mediaType': 'error', 'storiesCount': 0, 'error': 'Server error', 'success': False, **fields}


def test_story_error_of_one_account_does_not_affect_others(make_crawler, monkeypatch):
    stories = classify(IG['story'], 'SUCCEEDED', [story('S1', 'ann'), story_error(username='Bob')])
    crawler, outcomes = collect_instagram_batch(make_crawler, monkeypatch, stories, ['ann', 'bob', 'cat'])
    assert outcomes['ann'].story_count == 1
    assert not outcomes['ann'].errors and not outcomes['cat'].errors
    assert outcomes['bob'].is_partial and 'Server error' in outcomes['bob'].errors[0]


def test_aborted_story_run_is_reported_for_everyone(make_crawler, monkeypatch):
    stories = classify(IG['story'], 'TIMED-OUT', [story('S1', 'ann'), story_error(username='bob')])
    _, outcomes = collect_instagram_batch(make_crawler, monkeypatch, stories, ['ann', 'bob', 'cat'])
    assert all('TIMED-OUT' in outcomes[name].errors[0] for name in ('ann', 'bob', 'cat'))
    assert [name for name in outcomes if 'Server error' in outcomes[name].errors[0]] == ['bob']


@pytest.mark.parametrize('fields', [{}, {'username': 'renamed'}])
def test_story_error_without_a_known_account_is_reported_for_everyone(make_crawler, monkeypatch, fields):
    stories = classify(IG['story'], 'SUCCEEDED', [story_error(**fields)])
    _, outcomes = collect_instagram_batch(make_crawler, monkeypatch, stories, ['ann', 'bob'])
    assert all('Server error' in outcomes[name].errors[0] for name in ('ann', 'bob'))


def test_stories_of_unknown_accounts_are_reported(make_crawler, monkeypatch):
    stories = ActorResult(items=[story('S1', 'ann'), story('S2', 'renamed'), {'storyId': 'S3'}])
    _, outcomes = collect_instagram_batch(make_crawler, monkeypatch, stories, ['ann'])
    assert outcomes['ann'].story_count == 1
    assert '2 筆無法對應到帳號' in outcomes['ann'].errors[0]


def test_story_runs_are_split_by_the_actor_limit(make_crawler, monkeypatch):
    names = [f'user{index}' for index in range(51)]
    crawler, _ = collect_instagram_batch(make_crawler, monkeypatch, ActorResult(), names)
    assert [len(item['usernames']) for item in crawler.runner.inputs(IG['story'])] == [50, 1]


def test_disabled_stories_are_not_fetched(make_crawler, monkeypatch):
    monkeypatch.setitem(PLATFORM_SETTINGS['instagram'], 'story_limit', 0)
    crawler, _ = collect_instagram_batch(make_crawler, monkeypatch, ActorResult(), ['ann'])
    assert crawler.runner.inputs(IG['story']) == []


def test_child_processes_receive_the_fetched_stories(make_crawler, monkeypatch):
    received = []
    monkeypatch.setattr(
        batch, 'run_processes',
        lambda tasks, *args, **kwargs: received.extend(pickle.loads(pickle.dumps(tasks))) or [])
    collect_instagram_batch(
        make_crawler, monkeypatch, ActorResult(items=[story('S1', 'ann')]), ['ann'], processes=2)
    assert received[0].prefetched[IG['story']].items[0]['storyId'] == 'S1'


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
    responses = {**HEALTHY, **NO_EXTRAS} if success else {IG['profile']: FetchError('boom')}
    monkeypatch.setattr(main, 'SocialMediaCrawler', lambda: make_crawler(responses))
    monkeypatch.setattr(main, 'LOCK_FILE', tmp_path / 'test.lock')
    assert main.main(['--mode', 'daily', '--accounts-file', str(accounts)]) == code
