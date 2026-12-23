from datetime import datetime

import pytest

from config.platform_config import APIFY_ACTORS
from core.apify_runner import classify
from core.data_models import ContentType, MediaType
from core.errors import CollectError
from core.factory import create_collector, create_hashtag_collector
from core.options import CollectOptions
from platforms import instagram_collector, threads_collector, twitter_collector
from tests.conftest import FakeRunner


def test_instagram_carousel():
    post = instagram_collector.parse_post({
        'shortCode': 'ABC', 'type': 'Sidecar', 'caption': 'hi #sun', 'ownerUsername': 'demo',
        'timestamp': '2025-10-14T18:40:24.000Z',
        'childPosts': [{'type': 'Image', 'displayUrl': 'i'}, {'type': 'Video', 'videoUrl': 'v', 'displayUrl': 't'}],
    })
    assert [item.media_type for item in post.media_items] == [MediaType.IMAGE, MediaType.VIDEO]
    assert post.hashtags == ['sun']
    assert post.created_at == datetime(2025, 10, 14, 18, 40, 24)


def test_instagram_story_expires_after_one_day():
    story = instagram_collector.parse_story(
        {'storyId': 1, 'videoUrl': 'v', 'imageUrl': 'i', 'takenAt': 1760467224})
    assert story.content_type is ContentType.STORY
    assert story.media_items[0].url == 'v'
    assert (story.expires_at - story.created_at).days == 1


@pytest.mark.parametrize('newer, older, expected', [
    (None, None, '7 day'),
    ('2 months', None, '2 months'),
    (None, '2024-01-01', None),
])
def test_instagram_posts_and_reels_share_the_time_range(newer, older, expected):
    runner = FakeRunner({})
    collector = create_collector('instagram', 'demo', runner=runner)
    options = CollectOptions(post_limit=5, reel_limit=4, posts_newer_than=newer, posts_older_than=older)
    collector.fetch_posts(options)
    collector.fetch_reels(options)
    assert [run_input.get('onlyPostsNewerThan') for _, run_input in runner.calls] == [expected, expected]
    assert runner.calls[1][1]['resultsLimit'] == 4


def test_facebook_timestamp_in_seconds():
    collector = create_collector('facebook', 'demo', runner=FakeRunner({}))
    post = collector._parse_post({'postId': '1', 'timestamp': 1760467224, 'media': [
        {'__typename': 'Photo', 'photo_image': {'uri': 'p'}}]})
    assert post.created_at == datetime(2025, 10, 14, 18, 40, 24)
    assert post.media_items[0].url == 'p'


def make_tweet(tweet_id, **overrides):
    return {
        'tweet_id': tweet_id, 'created_at': 'Tue Dec 22 14:51:01 +0000 2026', 'text': 'hi @bob',
        'favorites': 11, 'replies': 2, 'retweets': 3, 'views': '189', 'bookmarks': 4,
        'entities': {'user_mentions': [{'screen_name': 'bob'}]}, 'media': [],
        'author': {'rest_id': '7', 'name': 'Demo', 'screen_name': 'DEMO', 'followers_count': 25},
        **overrides,
    }


def test_twitter_timeline_tweet():
    tweet = twitter_collector.parse_timeline_tweet(make_tweet('1', media={
        'photo': [{'media_url_https': 'https://x/a.jpg', 'sizes': {'w': 6, 'h': 4}}],
        'video': [{'media_url_https': 'thumb', 'duration': 9923, 'variants': [
            {'content_type': 'application/x-mpegURL', 'url': 'm3u8'},
            {'content_type': 'video/mp4', 'bitrate': 1, 'url': 'low'},
            {'content_type': 'video/mp4', 'bitrate': 9, 'url': 'high'}]}],
    }))
    photo, video = tweet.media_items
    assert (photo.url, photo.width) == ('https://x/a.jpg?name=orig', 6)
    assert (video.media_type, video.url, video.duration) == (MediaType.VIDEO, 'high', 9.923)
    assert (tweet.like_count, tweet.comment_count, tweet.share_count) == (11, 2, 3)
    assert (tweet.view_count, tweet.bookmark_count) == (189, 4)
    assert tweet.created_at == datetime(2026, 12, 22, 14, 51, 1)
    assert tweet.mentions == ['bob'] and tweet.post_url == 'https://x.com/DEMO/status/1'


def test_twitter_timeline_video_without_mp4():
    tweet = twitter_collector.parse_timeline_tweet(make_tweet('1', media={'video': [
        {'variants': [{'content_type': 'video/mp4'}]},
        {'variants': [{'content_type': 'video/mp4'}, {'content_type': 'application/x-mpegURL', 'url': 'm3u8'}]}]}))
    assert [item.url for item in tweet.media_items] == ['m3u8']


def test_twitter_profile_and_tweets_share_one_run():
    runner = FakeRunner({APIFY_ACTORS['twitter']['post']: [make_tweet('1'), make_tweet('2', entities=[])]})
    result = create_collector('twitter', 'demo', runner=runner).collect_all(CollectOptions(post_limit=1))
    assert result.success and not result.errors
    assert (result.user.username, result.user.follower_count) == ('DEMO', 25)
    assert [post.post_id for post in result.posts] == ['1']
    assert len(runner.calls) == 1


def test_twitter_without_profile_still_fetches_tweets():
    runner = FakeRunner({APIFY_ACTORS['twitter']['post']: [make_tweet('1')]})
    result = create_collector('twitter', 'demo', runner=runner, skip_profile=True).collect_all()
    assert result.success and len(result.posts) == 1 and result.user is None


def test_twitter_empty_timeline_is_a_failure():
    result = create_collector('twitter', 'demo', runner=FakeRunner({})).collect_all()
    assert not result.success and result.errors


def test_twitter_time_range_searches_and_keeps_timeline_counts():
    searched = [
        make_tweet(i, views=None, favorites=None, author=None, user_info={'screen_name': 'DEMO'})
        for i in ('1', '9')]

    class Runner(FakeRunner):
        def run(self, actor_id, run_input, timeout=300):
            self.responses = {actor_id: searched if 'query' in run_input else [make_tweet('1')]}
            return super().run(actor_id, run_input)

    runner = Runner({})
    result = create_collector('twitter', 'demo', runner=runner).collect_all(
        CollectOptions(posts_newer_than='2024-01-01', posts_older_than='2024-02-01'))
    assert runner.calls[1][1]['query'] == 'from:demo since:2024-01-01 until:2024-02-01'
    assert [(post.post_id, post.view_count, post.author_username) for post in result.posts] == [
        ('1', 189, 'DEMO'), ('9', None, 'DEMO')]


def test_threads_post():
    post = threads_collector.parse_post({
        'code': 'ABC', 'userId': '5', 'username': 'demo', 'text': 'hi', 'createdAt': '2026-12-12T15:57:29.000Z',
        'likeCount': 74, 'replyCount': 4, 'repostCount': 9, 'shareCount': 6, 'viewCount': 1836,
        'imageUrl': 'thumb', 'images': [{'url': 'i', 'width': 3, 'height': 4}],
        'videos': [{'url': 'v', 'thumbnail': 'thumb', 'hasAudio': True}],
    })
    assert [(item.media_type, item.url) for item in post.media_items] == [
        (MediaType.IMAGE, 'i'), (MediaType.VIDEO, 'v')]
    assert post.media_items[1].has_audio and post.media_items[0].width == 3
    assert (post.like_count, post.comment_count, post.share_count, post.view_count) == (74, 4, 6, 1836)
    assert post.author_id == '5' and post.created_at == datetime(2026, 12, 12, 15, 57, 29)


@pytest.mark.parametrize('notice, success', [
    ('0 rows, nothing charged. Threads returned 4 post(s), but your filters removed all of them', True),
    ('0 rows, nothing charged. Threads showed no posts for demo to a logged-out visitor', False),
])
def test_threads_without_recent_posts(notice, success):
    actors = APIFY_ACTORS['threads']
    raw = [{'type': 'notice', 'kind': 'no-results', 'notice': notice, 'error': notice},
           {'type': 'notice', 'notice': 'Run summary: 0 row(s) delivered'}]
    runner = FakeRunner({actors['post']: classify(actors['post'], 'SUCCEEDED', raw)})
    result = create_collector('threads', 'demo', runner=runner, skip_profile=True).collect_all(
        CollectOptions(posts_newer_than='2026-12-20'))
    assert result.success is success and bool(result.errors) is not success
    assert runner.calls[0][1]['postedAfter'] == '2026-12-20'
    assert len(runner.calls) == 1


def make_found_tweet(tweet_id, **overrides):
    return {
        'type': 'post', 'id': tweet_id, 'url': f'https://x.com/DEMO/status/{tweet_id}', 'text': 'hi #a',
        'createdAt': '2026-12-06T15:48:09Z', 'likeCount': 11, 'replyCount': 2, 'repostCount': 3,
        'viewCount': 189, 'authorId': '7', 'username': 'DEMO', 'author': {'name': 'Demo'},
        'hashtags': ['a'], 'mentions': [{'username': 'bob', 'id': '8'}], **overrides,
    }


def test_twitter_hashtag_post():
    post = twitter_collector.parse_hashtag_post(make_found_tweet('1', media=[
        {'type': 'photo', 'url': 'https://x/a.jpg', 'width': 6, 'height': 4},
        {'type': 'video', 'url': 'thumb', 'videoUrl': 'v', 'durationMs': 177000}]))
    photo, video = post.media_items
    assert (photo.media_type, photo.url, photo.width) == (MediaType.IMAGE, 'https://x/a.jpg?name=orig', 6)
    assert (video.media_type, video.url, video.thumbnail_url, video.duration) == (
        MediaType.VIDEO, 'v', 'thumb', 177)
    assert (post.like_count, post.comment_count, post.share_count, post.view_count) == (11, 2, 3, 189)
    assert post.bookmark_count is None  # 來源省略的欄位
    assert (post.author_username, post.author_display_name, post.mentions) == ('DEMO', 'Demo', ['bob'])
    assert post.created_at == datetime(2026, 12, 6, 15, 48, 9)


def test_twitter_hashtag_search_uses_exact_utc_range():
    queries = ['#a since_time:1796083200 until_time:1796256000', '#b since_time:1796083200 until_time:1796256000']
    actor = APIFY_ACTORS['twitter']['hashtag']
    runner = FakeRunner({actor: [make_found_tweet('1'), {'type': 'user', 'id': '2'}]})
    result = create_hashtag_collector('twitter', 'a,b', runner=runner, results_limit=30).collect_hashtag(
        '2026-12-01', '2026-12-03')
    assert runner.calls == [(actor, {
        'scrapeType': 'search', 'targets': queries, 'maxItems': 30, 'searchType': 'top'})]
    assert [post.post_id for post in result.posts] == ['1']


def test_threads_hashtag_video():
    post = threads_collector.parse_hashtag_post(
        {'id': '1', 'created_at': 1760467224, 'media': [{'url': 'thumb', 'video_url': 'v'}]})
    assert post.media_items[0].media_type is MediaType.VIDEO
    assert post.created_at == datetime(2025, 10, 14, 18, 40, 24)


def test_hashtag_collectors_accept_comma_separated_tags():
    for platform in ('instagram', 'twitter', 'threads'):
        runner = FakeRunner({})
        result = create_hashtag_collector(platform, '#a, b', runner=runner).collect_hashtag()
        assert result.success and result.hashtag == 'a,b'
        assert runner.calls[0][0] == APIFY_ACTORS[platform]['hashtag']


def test_hashtag_limit_must_be_positive():
    with pytest.raises(CollectError):
        create_hashtag_collector('twitter', 'a', runner=FakeRunner({}), results_limit=0)
