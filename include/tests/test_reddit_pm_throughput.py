"""Offline provider-floor and persistence contracts."""
import unittest
from unittest.mock import Mock
from roundup import reddit_pm_queue as queue
from db import reddit_pm_delivery_db_helper as helper
from tests.test_reddit_pm_dispatcher import FakeStore, makeClaim
from reddit.reddit_pm_transport import RedditPmAttemptResult, rateLimited


class RetryDelayTest(unittest.TestCase):
    def testTransportPreservesFractionalProviderDelayBeforePolicy(self):
        from reddit import reddit_pm_transport as transport
        self.assertEqual(90.5, transport._headerRetryAfter({'Retry-After': '90.5'}))
        self.assertEqual(2.5, transport._parseRetryAfter('try again in 2.5 seconds'))
        self.assertEqual(1.5, transport._parseRetryAfter('try again in 1500 milliseconds'))

    def testExplicitDelayPreservesFloorAndAddsOneSecondOnlyOnce(self):
        for raw, expected in ((0, 1), (0.2, 2), ('2.5', 4), (5, 6), (600, 601), (90000, 90001)):
            with self.subTest(raw=raw):
                store = FakeStore(makeClaim())
                persistence = helper.RedditPmDeliveryStore(Mock())
                persistence._fencedTransition = Mock(return_value=dict(state='retryable', attemptCount=2, rateLimitCount=5))
                store.deferRateLimit = persistence.deferRateLimit
                result = queue.dispatchOne(storeFactory=lambda: store, attemptAdapter=lambda _: RedditPmAttemptResult(
                    rateLimited, 'reddit_ratelimit', retryAfterSeconds=raw))
                self.assertEqual(expected, result.delaySeconds)
                self.assertEqual(expected, persistence._fencedTransition.call_args.args[1][0])
                self.assertGreaterEqual(expected, float(raw) + 1)

    def testDrainSleepsPersistedDelayBeforeNextAttempt(self):
        from unittest.mock import patch
        now = [0]
        first, second = FakeStore(makeClaim()), FakeStore(None)
        persistence = helper.RedditPmDeliveryStore(Mock())
        persistence._fencedTransition = Mock(return_value=dict(state='retryable', attemptCount=2, rateLimitCount=5))
        first.deferRateLimit = persistence.deferRateLimit
        def nextStore():
            if persistence._fencedTransition.called:
                self.assertEqual(4, now[0])
                self.assertEqual(4, persistence._fencedTransition.call_args.args[1][0])
                return second
            return first
        def sleep(delay):
            self.assertEqual(4, delay)
            now[0] += delay
        with patch.object(queue.time, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(queue.time, 'sleep', side_effect=sleep) as sleeper:
            code = queue.dispatchCommandMain([], output=lambda _: None, storeFactory=nextStore,
                attemptAdapter=lambda _: RedditPmAttemptResult(rateLimited, 'http_429', retryAfterSeconds=2.5))
        self.assertEqual(queue.EXIT_NO_WORK, code)
        sleeper.assert_called_once_with(4)

    def testInvalidDelayUsesConservativeFallbackAtBothBoundaries(self):
        for raw in (None, 'bad', '', -1, float('nan'), float('inf'), True, False):
            with self.subTest(raw=raw):
                self.assertEqual(60, queue._delaySeconds(raw))
                store = helper.RedditPmDeliveryStore(Mock())
                store._fencedTransition = Mock()
                store.deferRateLimit(1, 'owner', raw, 'reddit_ratelimit')
                self.assertEqual(60, store._fencedTransition.call_args.args[1][0])
