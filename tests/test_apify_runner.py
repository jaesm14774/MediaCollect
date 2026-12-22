import pytest

from core.apify_runner import ApifyRunner, TokenPool, classify
from core.errors import FetchError, QuotaExhaustedError

QUOTA_MESSAGES = [
    "You've used the $5.00 of monthly usage included in the Free plan",
    "Your remaining usage of $0.026512 this billing cycle isn't enough for this run.",
    'Monthly usage hard limit exceeded',
]


class FakeClient:
    def __init__(self, remaining=5.0, error=None, items=()):
        self.remaining, self.error, self.items = remaining, error, list(items)
        self.runs = 0

    def user(self):
        return self

    def limits(self):
        if self.remaining is None:
            raise ConnectionError('offline')
        return {'limits': {'maxMonthlyUsageUsd': 5.0}, 'current': {'monthlyUsageUsd': 5.0 - self.remaining}}

    def actor(self, actor_id):
        return self

    def call(self, run_input, timeout_secs):
        self.runs += 1
        if self.error:
            raise RuntimeError(self.error)
        return {'status': 'SUCCEEDED', 'defaultDatasetId': 'd'}

    def dataset(self, dataset_id):
        return self

    def iterate_items(self):
        return iter(self.items)


def make_runner(**clients):
    return ApifyRunner(TokenPool(list(clients), client_factory=clients.__getitem__))


def test_uses_token_with_most_remaining_quota():
    a, b, c = FakeClient(1.0), FakeClient(4.0, items=[{'id': 1}]), FakeClient(-0.1)
    assert make_runner(a=a, b=b, c=c).run('x', {}).items == [{'id': 1}]
    assert (a.runs, b.runs, c.runs) == (0, 1, 0)


@pytest.mark.parametrize('message', QUOTA_MESSAGES)
def test_switches_token_when_quota_runs_out(message):
    a, b = FakeClient(4.0, error=message), FakeClient(1.0, items=[{'id': 1}])
    runner = make_runner(a=a, b=b)
    assert runner.run('x', {}).items == [{'id': 1}]
    runner.run('x', {})
    assert (a.runs, b.runs) == (1, 2)


def test_raises_when_every_token_is_exhausted():
    runner = make_runner(a=FakeClient(4.0, error=QUOTA_MESSAGES[0]), b=FakeClient(0))
    with pytest.raises(QuotaExhaustedError):
        runner.run('x', {})


def test_other_errors_do_not_burn_tokens():
    a, b = FakeClient(4.0, error='Actor was not found'), FakeClient(1.0)
    with pytest.raises(FetchError, match='not found'):
        make_runner(a=a, b=b).run('x', {})
    assert b.runs == 0


def test_token_is_still_used_when_limits_cannot_be_read():
    assert make_runner(a=FakeClient(None, items=[{'id': 1}])).run('x', {}).items


@pytest.mark.parametrize('item', [
    {'error': 'no_items', 'errorDescription': 'Empty or private data for provided input'},
    {'type': 'status', 'message': 'no stories'},
])
def test_no_data_is_not_an_error(item):
    result = classify('x', 'SUCCEEDED', [item])
    assert result.items == [] and result.error is None


def test_error_items_are_reported_and_removed():
    result = classify('x', 'SUCCEEDED', [{'id': 1}, {'error': 'Access denied'}])
    assert result.items == [{'id': 1}]
    assert 'Access denied' in result.error


def test_abnormal_status_keeps_partial_items():
    result = classify('x', 'TIMED-OUT', [{'id': 1}])
    assert result.items == [{'id': 1}] and 'TIMED-OUT' in result.error
