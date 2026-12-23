"""精選限時動態與被標記的貼文"""
from datetime import datetime, timedelta

import pytest
from sqlalchemy.exc import ProgrammingError

import main
from config.platform_config import APIFY_ACTORS, PLATFORM_SETTINGS
from core.apify_runner import ActorResult
from core.data_models import ExtraResult, PlatformType
from core.database_manager import DatabaseManager
from core.errors import FetchError, StorageError
from core.factory import create_extra_collector
from platforms import instagram_collector
from tests.conftest import FakeRunner
from tests.test_crawler import HEALTHY
from tests.test_storage_and_lib import FakeEngine

IG = APIFY_ACTORS['instagram']
TARGETS = {'instagram': ['demo']}


def highlight(number, *story_ids):
    return {
        'highlightId': f'highlight:{number}', 'title': f'T{number}',
        'items': [{'id': f'{story_id}_99', 'imageUrl': 'https://x/i.jpg', 'takenAt': 1614001425}
                  for story_id in story_ids],
    }


def tagged_post(code, owner):
    return {'shortCode': code, 'ownerUsername': owner, 'displayUrl': 'https://x/1.jpg'}


class HighlightRunner(FakeRunner):
    """列出時不含內容；展開時只有前 N 個有內容，但仍列出全部"""

    def __init__(self, *highlights):
        super().__init__({})
        self.highlights = highlights

    def run(self, actor_id, run_input, timeout=300):
        self.calls.append((actor_id, run_input))
        expanded = run_input.get('maxHighlightsPerUser', 0)
        return ActorResult(items=[
            {'username': 'demo', 'isAccessible': True, 'highlights': [
                item if index < expanded else {**item, 'items': None}
                for index, item in enumerate(self.highlights)]},
            {'recordType': 'runSummary'},
        ])


def collect_highlights(runner, known=frozenset(), full=False):
    return create_extra_collector(
        'instagram', 'highlights', 'demo', runner=runner, known_ids=known, full=full).collect()


def test_only_new_highlights_are_paid_for():
    runner = HighlightRunner(highlight(1, 'A', 'B'), highlight(2, 'C'), highlight(3, 'D'))
    result = collect_highlights(runner, known={'2', '3'})
    assert result.success and not result.errors
    assert [(story.highlight_id, story.post_id) for story in result.stories] == [('1', 'A'), ('1', 'B')]
    assert [call['expandHighlightItems'] for _, call in runner.calls] == [False, True]
    assert runner.calls[1][1]['maxHighlightsPerUser'] == 1


def test_known_highlights_are_only_listed():
    runner = HighlightRunner(highlight(1, 'A'))
    result = collect_highlights(runner, known={'1'})
    assert result.success and result.stories == []
    assert len(runner.calls) == 1


def test_old_highlights_are_only_fetched_on_request(monkeypatch):
    monkeypatch.setitem(PLATFORM_SETTINGS['instagram'], 'highlight_limit', 2)
    items = [highlight(1, 'A'), highlight(2, 'B'), highlight(3, 'C')]
    limited, full = HighlightRunner(*items), HighlightRunner(*items)
    assert [story.post_id for story in collect_highlights(limited).stories] == ['A', 'B']
    assert limited.calls[1][1]['maxHighlightsPerUser'] == 2
    assert [story.post_id for story in collect_highlights(full, full=True).stories] == ['A', 'B', 'C']
    assert full.calls[1][1]['maxHighlightsPerUser'] == 3


def test_unread_highlight_is_reported_and_tried_again():
    # 沒有內容的精選不可存入資料庫，否則會被當成已收集
    result = collect_highlights(HighlightRunner(highlight(1), highlight(2, 'A')))
    assert result.is_partial and 'T1' in result.error_message
    assert [(story.highlight_id, story.post_id) for story in result.stories] == [('2', 'A')]


def test_unreadable_items_keep_the_others():
    broken = highlight(1, 'A')
    broken['items'] += [None, {'id': '2'}]
    result = collect_highlights(HighlightRunner(broken))
    assert [story.post_id for story in result.stories] == ['A']
    assert '2 則無法辨識' in result.error_message


@pytest.mark.parametrize('response', [
    [],
    [{'username': 'demo', 'isAccessible': False, 'status': 'private'}],
    [{'username': 'demo', 'highlightsFetchFailed': True, 'highlights': []}],
    [{'username': 'demo', 'status': 'ok'}],
    ActorResult(error='denied'),
    FetchError('boom'),
])
def test_unavailable_highlights_are_a_failure(response):
    result = collect_highlights(FakeRunner({IG['highlight']: response}))
    assert not result.success and result.errors


def test_highlight_story_fields():
    raw = {'highlightId': 'highlight:7', 'title': 'Trip', 'items': [{
        'id': '55', 'videoUrl': 'v', 'imageUrl': 'i', 'takenAt': 1614001425, 'hasAudio': True}]}
    story, = instagram_collector.parse_highlight(raw, 'demo')
    assert (story.media_items[0].url, story.media_items[0].thumbnail_url) == ('v', 'i')
    assert story.media_items[0].has_audio is True
    assert story.created_at == datetime(2021, 2, 22, 13, 43, 45)
    assert story.expires_at is None


def test_tagged_posts_skip_the_users_own(make_crawler):
    crawler = make_crawler({IG['tagged']: [tagged_post('P1', 'friend'), tagged_post('P2', 'Demo')]})
    result = crawler.collect_extra('instagram', 'tagged', 'demo')
    assert result.success and not result.errors
    assert [post.post_id for post in result.posts] == ['P1']
    assert 'tagged_demo' in result.posts[0].media_items[0].local_path


@pytest.mark.parametrize('days, runs', [(None, True), (7, True), (6, False)])
def test_extras_run_only_when_due(make_crawler, days, runs):
    crawler = make_crawler({IG['highlight']: [{'username': 'demo', 'highlights': []}]})
    if days is not None:
        last = datetime.now() - timedelta(days=days)
        crawler.db.attempts = {'highlights_demo': last, 'tagged_demo': last}
    outcomes = crawler.collect_extras(TARGETS)
    assert len(outcomes) == (2 if runs else 0)
    assert bool(crawler.runner.calls) is runs
    crawler.collect_extras(TARGETS, force=True)
    assert crawler.runner.calls


def test_extras_mode_for_one_user(make_crawler, monkeypatch, tmp_path):
    crawler = make_crawler({IG['highlight']: [{'username': 'demo', 'highlights': []}]})
    monkeypatch.setattr(main, 'SocialMediaCrawler', lambda: crawler)
    monkeypatch.setattr(main, 'LOCK_FILE', tmp_path / 'test.lock')
    assert main.main(['--mode', 'extras', '--username', 'demo']) == 0
    assert [item[0] for item in crawler.db.history] == ['highlights_demo', 'tagged_demo']


def test_platform_without_extras_is_skipped(make_crawler):
    assert make_crawler({}).collect_extras({'facebook': ['demo']}) == []


def test_missing_table_stops_before_paying(make_crawler):
    crawler = make_crawler({})

    def broken(*args):
        raise StorageError('no table')
    crawler.db.get_known_extra_ids = broken
    outcomes = crawler.collect_extras(TARGETS)
    assert len(outcomes) == 2 and not any(outcome.success for outcome in outcomes)
    assert crawler.runner.calls == []


def test_failed_extras_do_not_affect_the_daily_data(make_crawler, monkeypatch, tmp_path):
    accounts = tmp_path / 'accounts.txt'
    accounts.write_text('[instagram]\ndemo\n', encoding='utf-8')
    story = {**HEALTHY[IG['story']][0], 'username': 'demo'}
    crawler = make_crawler({
        **HEALTHY, IG['story']: [story], IG['highlight']: FetchError('boom'), IG['tagged']: FetchError('boom')})
    monkeypatch.setattr(main, 'SocialMediaCrawler', lambda: crawler)
    monkeypatch.setattr(main, 'LOCK_FILE', tmp_path / 'test.lock')
    main.main(['--mode', 'daily', '--accounts-file', str(accounts)])
    assert len(crawler.db.saved) == 1 and len(crawler.db.saved[0].stories) == 1
    assert [item[:2] for item in crawler.db.history] == [
        ('demo', True), ('highlights_demo', False), ('tagged_demo', False)]


def save(kind, username, posts=(), stories=()):
    engine = FakeEngine()
    DatabaseManager(engine).save_result(ExtraResult(
        platform=PlatformType.INSTAGRAM, success=True, kind=kind, username=username,
        posts=list(posts), stories=list(stories)))
    return engine.executed


def test_one_story_in_two_highlights_gives_two_rows():
    stories = [story for number in (1, 2)
               for story in instagram_collector.parse_highlight(highlight(number, 'A'), 'demo')]
    executed = save('highlights', 'demo', stories=stories)
    assert [(row['highlight_id'], row['post_id']) for _, row in executed] == [('1', 'A'), ('2', 'A')]
    assert all('INTO social_highlight_stories ' in sql for sql, _ in executed)


def test_tagged_posts_keep_the_tagged_account():
    post = instagram_collector.parse_post(tagged_post('P1', 'friend'))
    executed = save('tagged', 'one', [post]) + save('tagged', 'two', [post])
    assert [(row['username'], row['author_username']) for _, row in executed] == [
        ('one', 'friend'), ('two', 'friend')]
    assert all('INTO social_tagged_posts ' in sql for sql, _ in executed)


def test_unreadable_table_names_the_setup_script():
    class Engine:
        def connect(self):
            raise ProgrammingError('SELECT', {}, Exception("doesn't exist"))
    with pytest.raises(StorageError, match='init_instagram_extras.sql'):
        DatabaseManager(Engine()).get_known_extra_ids('instagram', 'highlights', 'demo')
