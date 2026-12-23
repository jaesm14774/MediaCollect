from datetime import datetime

import pytest

from config.platform_config import APIFY_ACTORS
from core.data_models import ContentType, MediaType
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


def test_twitter_picks_best_video():
    tweet = twitter_collector.parse_tweet({
        'id': 1, 'author': {'screen_name': 'demo'}, 'entities': {'hashtags': [{'text': 'a'}]},
        'extended_entities': {'media': [{'type': 'video', 'video_info': {'variants': [
            {'content_type': 'application/x-mpegURL', 'url': 'm3u8'},
            {'content_type': 'video/mp4', 'bitrate': 1, 'url': 'low'},
            {'content_type': 'video/mp4', 'bitrate': 9, 'url': 'high'}]}}]},
    })
    assert tweet.media_items[0].url == 'high'
    assert tweet.hashtags == ['a'] and tweet.author_username == 'demo'


def test_twitter_search_term_includes_time_range():
    runner = FakeRunner({})
    collector = create_collector('twitter', 'demo', runner=runner)
    collector.fetch_posts(CollectOptions(posts_newer_than='2024-01-01', posts_older_than='2024-02-01'))
    assert runner.calls[0][1]['searchTerms'] == ['from:demo since:2024-01-01 until:2024-02-01']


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
