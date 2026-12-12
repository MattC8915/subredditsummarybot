"""Pinned PRAW internals + real queue/store, fake HTTP/SQL only."""
import datetime
import unittest
from unittest.mock import patch
import requests

from db import reddit_pm_delivery_db_helper as helper
from reddit import reddit_pm_transport as transport
from roundup import reddit_pm_queue as queue
from tests.test_reddit_pm_attempt import RecordingSession
from tests.test_reddit_pm_deadline import DeadlineCursor
from tests.test_reddit_pm_delivery_db_helper import FakeConnection

BEFORE = datetime.datetime.fromisoformat("2026-10-05T08:59:59+00:00")
CUTOFF = datetime.datetime.fromisoformat("2026-10-05T09:00:00+00:00")
AFTER = datetime.datetime.fromisoformat("2026-10-05T09:00:01+00:00")


class Clock:
    now = BEFORE
    owner = "owner"
    leaseLive = True

    def advance(self, seconds):
        self.now += datetime.timedelta(seconds=seconds)


class HttpSession(RecordingSession):
    def __init__(self, clock, authDelay=0, responseDelay=0, **kwargs):
        super().__init__(**kwargs)
        self.clock = clock
        self.authDelay = authDelay
        self.responseDelay = responseDelay
        self.starts = []

    def request(self, method, url, **kwargs):
        if url.endswith("/api/compose"):
            self.starts.append(self.clock.now)
            self.clock.advance(self.responseDelay)
        else:
            delay = self.authDelay.pop(0) if isinstance(self.authDelay, list) else self.authDelay
            self.clock.advance(delay)
        return super().request(method, url, **kwargs)


class ClockCursor(DeadlineCursor):
    def __init__(self, clock, claim=False):
        super().__init__(future=False, now=BEFORE.isoformat())
        self.clock = clock
        if not claim:
            self.fetchoneResponses = [("claimed", clock.owner, clock.leaseLive, 1,
                                       "subredditsummarybot", True, False)]

    def execute(self, query, data=None):
        self.now = self.clock.now
        super().execute(query, data)
        if "SET sender_locked = TRUE" in query:
            self.routed = ((31,) if self.clock.owner == data[1] and self.clock.leaseLive
                           and data[2] == "subredditsummarybot" and self.clock.now < data[3]
                           else None)
        elif "SET fallback_safe = %s" in query:
            self.routed = (31,)
        elif "attempt_count = attempt_count + 1" in query:
            self.routed = (31, "retryable", 1, 0)
        elif "rate_limit_count = rate_limit_count + 1" in query:
            self.routed = (31, "retryable", 0, 1)
        elif "SET state = 'finalizing'" in query:
            self.routed = (31, "finalizing", "accepted", "expiry", 0, 0)
        elif "SELECT id, recipient, subject, success_roundup_status" in query:
            self.routed = (31, "reader", "subject", "good", 1,
                           "finalizing", "owner", True, "accepted")
        elif query.startswith("DELETE FROM"):
            self.routed = (31, 5)
        elif query.startswith("SELECT roundup_id FROM"):
            self.fetchallResponses = [[(7,)]]
        elif query.startswith("SELECT id, status::text FROM public.roundup"):
            self.fetchallResponses = [[(7, None)]]
        elif query.startswith("UPDATE roundup "):
            self.fetchallResponses = [[(7,)]]


class HttpDeadlineTest(unittest.TestCase):
    def runDispatch(self, session, configureClient=None, command=False):
        cursors = []
        def cursor():
            value = ClockCursor(session.clock, claim=not cursors)
            cursors.append(value)
            return value
        connection = FakeConnection([])
        connection.cursor = cursor
        store = helper.RedditPmDeliveryStore(connection)
        realFactory = transport.createRedditPmClient
        def factory(senderKey, **kwargs):
            client = realFactory(clientId="client", clientSecret="secret", username="bot",
                               password="password", userAgent="offline cutoff test",
                               session=session, **kwargs)
            if configureClient is not None:
                configureClient(client)
            return client
        with patch.object(transport, "createRedditPmClientForSender", side_effect=factory):
            if command:
                result = queue.dispatchCommandMain(
                    storeFactory=lambda: store, productionCheck=lambda: True,
                    maxItems=1, output=lambda line: None)
            else:
                result = queue.dispatchOne(storeFactory=lambda: store, productionCheck=lambda: True)
        return result, cursors

    def testCommandCannotBypassHttpGateThroughCachedAdapter(self):
        session = HttpSession(Clock(), authDelay=2)
        code, cursors = self.runDispatch(session, command=True)
        self.assertEqual([], session.starts, "command adapter cache must retain HTTP fencing")
        self.assertEqual(queue.EXIT_EXPIRED, code)
        self.assertTrue(any("SET state = 'expired'" in q for c in cursors for q, _ in c.executed))

    def testCommandReusesClientButRebindsEveryClaimFence(self):
        from unittest.mock import Mock
        from tests.test_reddit_pm_dispatcher import FakeStore, makeClaim
        for secondExpired in (False, True):
            with self.subTest(secondExpired=secondExpired):
                session = HttpSession(Clock())
                stores = [FakeStore(makeClaim(deliveryId=31)),
                          FakeStore(makeClaim(deliveryId=32))]
                stores[1].claim['ownerToken'] = 'second-owner'
                for index, store in enumerate(stores):
                    def pin(deliveryId, ownerToken, senderKey, expire=True, store=store, index=index):
                        self.assertFalse(store.closed, 'HTTP gate used a previous closed store')
                        self.assertEqual(store.claim['id'], deliveryId)
                        self.assertEqual(store.claim['ownerToken'], ownerToken)
                        self.assertEqual(store.claim['senderKey'], senderKey)
                        return False if index == 1 and secondExpired else {'fallbackSafe': False}
                    store.prepareAttempt = Mock(return_value=True)
                    store.pinSenderForCompose = Mock(side_effect=pin)
                realFactory = transport.createRedditPmClient
                def factory(senderKey, **kwargs):
                    return realFactory(clientId='client', clientSecret='secret', username='bot',
                                       password='password', userAgent='offline cache test',
                                       session=session, **kwargs)
                with patch.object(transport, 'createRedditPmClientForSender', side_effect=factory) as create:
                    code = queue.dispatchCommandMain(
                        storeFactory=Mock(side_effect=stores), productionCheck=lambda: True,
                        maxItems=2, output=lambda line: None)
                self.assertEqual(queue.EXIT_EXPIRED if secondExpired else queue.EXIT_ACCEPTED, code)
                create.assert_called_once()
                self.assertEqual([BEFORE] * (1 if secondExpired else 2), session.starts)
                for store in stores:
                    store.prepareAttempt.assert_called_once_with(store.claim['id'], store.claim['ownerToken'])
                    store.pinSenderForCompose.assert_called_once_with(
                        store.claim['id'], store.claim['ownerToken'], store.claim['senderKey'], expire=True)
                    self.assertTrue(store.closed)

    def testCommandPreservesPriorUncertainAndAcceptedLateOutcomes(self):
        for kwargs, expectedCode in (
                ({'composeStatus': [503, 200]}, queue.EXIT_RETRY_SCHEDULED),
                ({'composeError': requests.ReadTimeout('uncertain')}, queue.EXIT_RETRY_SCHEDULED),
                ({'responseDelay': 2}, queue.EXIT_ACCEPTED)):
            with self.subTest(expectedCode=expectedCode, kind=tuple(kwargs)):
                clock = Clock()
                session = HttpSession(clock, **kwargs)
                with patch('prawcore.sessions.time.sleep', side_effect=lambda _: clock.advance(2)):
                    code, cursors = self.runDispatch(session, command=True)
                self.assertEqual([BEFORE], session.starts)
                self.assertEqual(expectedCode, code)
                self.assertFalse(any("SET state = 'expired'" in q for c in cursors for q, _ in c.executed))

    def testAuthCompletingAfterCutoffCannotStartCompose(self):
        session = HttpSession(Clock(), authDelay=2)
        result, cursors = self.runDispatch(session)
        self.assertEqual([], session.starts, "authentication must not admit a late compose")
        self.assertEqual("expired", result.kind)
        self.assertTrue(result.committed)
        queries = [q for cursor in cursors for q, _ in cursor.executed]
        self.assertTrue(any("SET state = 'expired'" in q for q in queries))
        self.assertFalse(any("sent_messages" in q or "DELETE FROM" in q for q in queries))

    def testRetryPastCutoffDoesNotSendOrEraseEarlierUncertainOutcome(self):
        for kwargs, detail in (({"composeStatus": [503, 200]}, "transient"),
                               ({"composeError": requests.ReadTimeout("uncertain")}, "indeterminate")):
            with self.subTest(detail=detail):
                clock = Clock()
                session = HttpSession(clock, **kwargs)
                with patch("prawcore.sessions.time.sleep", side_effect=lambda _: clock.advance(2)):
                    result, cursors = self.runDispatch(session)
                self.assertEqual([BEFORE], session.starts)
                self.assertEqual("retry_scheduled", result.kind)
                self.assertEqual(detail, result.detail)
                queries = [q for cursor in cursors for q, _ in cursor.executed]
                self.assertFalse(any("SET state = 'expired'" in q for q in queries),
                                 "a request that may have sent is not a never-sent expiry")
                self.assertFalse(any("sent_messages" in q or "DELETE FROM" in q for q in queries))

    def testExactHttpStartBoundaryIsExpired(self):
        session = HttpSession(Clock(), authDelay=1)
        result, _ = self.runDispatch(session)
        self.assertEqual(CUTOFF, session.clock.now)
        self.assertEqual([], session.starts)
        self.assertEqual("expired", result.kind)

    def testProviderRateLimiterSleepCannotAdmitLateCompose(self):
        clock = Clock()
        session = HttpSession(clock)
        def configure(client):
            client.reddit._core._rate_limiter.next_request_timestamp = clock.now.timestamp() + 2
        with patch("prawcore.rate_limit.time.time", side_effect=lambda: clock.now.timestamp()), \
                patch("prawcore.rate_limit.time.sleep", side_effect=clock.advance) as sleep:
            result, _ = self.runDispatch(session, configure)
        sleep.assert_called_once_with(2)
        self.assertEqual([], session.starts)
        self.assertEqual("expired", result.kind)

    def testUnauthorizedRefreshAfterCutoffCannotStartSecondCompose(self):
        session = HttpSession(Clock(), authDelay=[0, 2], composeStatus=[401, 200])
        with patch("prawcore.sessions.time.sleep"):
            result, cursors = self.runDispatch(session)
        self.assertEqual([BEFORE], session.starts)
        self.assertEqual("retry_scheduled", result.kind)
        self.assertEqual("indeterminate", result.detail)
        self.assertFalse(any("SET state = 'expired'" in q for c in cursors for q, _ in c.executed))

    def testAcceptedResponseMayFinishAfterCutoffAndFinalize(self):
        session = HttpSession(Clock(), responseDelay=2)
        result, cursors = self.runDispatch(session)
        self.assertEqual([BEFORE], session.starts)
        self.assertEqual(AFTER, session.clock.now)
        self.assertEqual("accepted", result.kind)
        self.assertTrue(result.committed)
        queries = [q for cursor in cursors for q, _ in cursor.executed]
        self.assertTrue(any("INSERT INTO sent_messages" in q for q in queries))
        self.assertFalse(any("SET state = 'expired'" in q for q in queries))

    def test429CompletingAfterCutoffKeepsRateLimitOutcome(self):
        session = HttpSession(Clock(), composeStatus=429, responseDelay=2,
                              composeHeaders={"Retry-After": "23"})
        with patch("prawcore.sessions.time.sleep") as sleep:
            result, cursors = self.runDispatch(session)
        sleep.assert_not_called()
        self.assertEqual([BEFORE], session.starts)
        self.assertEqual("deferred", result.kind)
        self.assertEqual("http_429", result.detail)
        self.assertFalse(any("SET state = 'expired'" in q for c in cursors for q, _ in c.executed))

    def testOwnerLostDuringAuthenticationCannotStartCompose(self):
        clock = Clock()
        session = HttpSession(clock)
        original = session.request
        def request(method, url, **kwargs):
            response = original(method, url, **kwargs)
            if url.endswith("/api/v1/access_token"):
                clock.owner = "new-owner"
            return response
        session.request = request
        result, cursors = self.runDispatch(session)
        self.assertEqual([], session.starts)
        self.assertEqual("stale", result.kind)
        self.assertFalse(any("SET state = 'expired'" in q for c in cursors for q, _ in c.executed))

    def testSynchronousTransportHasNoDeadline(self):
        clock = Clock()
        clock.now = AFTER
        session = HttpSession(clock)
        client = transport.createRedditPmClient(
            clientId="client", clientSecret="secret", username="bot", password="password",
            userAgent="offline synchronous compatibility test", session=session)
        result = transport.attemptRedditPm(transport.RedditPmPayload("reader", "subject", "body"), client)
        self.assertEqual("accepted", result.outcome)
        self.assertEqual([AFTER], session.starts)

    def test503RetryBeforeCutoffCanStillBeAccepted(self):
        session = HttpSession(Clock(), composeStatus=[503, 200])
        with patch("prawcore.sessions.time.sleep"):
            result, cursors = self.runDispatch(session)
        self.assertEqual([BEFORE, BEFORE], session.starts)
        self.assertEqual("accepted", result.kind)
        gates = [q for c in cursors for q, _ in c.executed
                 if q.startswith("SELECT state, owner_token::text")]
        self.assertEqual(3, len(gates))
        pins = [q for c in cursors for q, _ in c.executed if "SET sender_locked = TRUE" in q]
        self.assertEqual(2, len(pins))

    def testAmbiguousResponseFinishingLateIsNotExpired(self):
        session = HttpSession(Clock(), responseDelay=2,
                              composeError=requests.ReadTimeout("uncertain"))
        with patch("prawcore.sessions.time.sleep"):
            result, cursors = self.runDispatch(session)
        self.assertEqual([BEFORE], session.starts)
        self.assertEqual("retry_scheduled", result.kind)
        self.assertEqual("indeterminate", result.detail)
        self.assertFalse(any("SET state = 'expired'" in q for c in cursors for q, _ in c.executed))
        lateCursor = DeadlineCursor(now=AFTER.isoformat())
        lateStore = helper.RedditPmDeliveryStore(FakeConnection([lateCursor]))
        with patch.object(transport, "createRedditPmClient") as factory:
            lateResult = queue.dispatchOne(storeFactory=lambda: lateStore, productionCheck=lambda: True)
        self.assertEqual("expired", lateResult.kind)
        factory.assert_not_called()
        self.assertFalse(any("sent_messages" in q or "DELETE FROM" in q for q, _ in lateCursor.executed))


if __name__ == "__main__":
    unittest.main()
