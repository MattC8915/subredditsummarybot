"""Offline SQL boundary contracts for persisted sender identities."""
import datetime
import unittest
from unittest.mock import patch

from db import reddit_pm_delivery_db_helper as helper
from tests.test_reddit_pm_delivery_db_helper import FakeConnection, FakeCursor

ORIGINAL = "subredditsummarybot"
SECOND = "summarybot-delivery"


class SenderStoreTest(unittest.TestCase):
    def testClaimProjectsDurablePinWithoutChangingGlobalFifo(self):
        for locked in (False, True):
            for final in (False, True):
                head = (31, "reader", "subject", "body", "daily", "good",
                        "finalizing" if final else "pending", 0, 0, False, False,
                        1, 1, False, final, "accepted" if final else None)
                claimed = (31, "reader", "subject", "body", "daily", "good",
                           "finalizing" if final else "claimed", 0, 0, "owner", "expiry",
                           "accepted" if final else None, SECOND, locked, False)
                responses = [head]
                if not final:
                    responses.append(([datetime.date(2026, 10, 5)],
                                      datetime.datetime(2026, 10, 5, tzinfo=datetime.timezone.utc)))
                    responses.append(("reader", SECOND, [], None, False))
                cursor = FakeCursor(fetchoneResponses=responses + [claimed])
                result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).claimHead()
                self.assertIs(locked, result.get("senderLocked"))
                self.assertEqual(final, result["finalizeOnly"])
                if final:
                    self.assertIsNone(result["payload"])
                query = next(q for q, d in cursor.executed if q.startswith("UPDATE"))
                self.assertIn("sender_key, sender_locked", query.split("RETURNING")[1])
                headQuery = next(q for q, d in cursor.executed if "LIMIT 1" in q)
                self.assertIn("ORDER BY delivery.enqueued_at, delivery.id LIMIT 1 FOR UPDATE", headQuery)
                self.assertNotIn("sender_", headQuery)
                self.assertNotIn("SKIP LOCKED", headQuery)

    def testClaimAndFinalizingTakeoverReturnPersistedSender(self):
        for state in ("pending", "retryable", "claimed", "finalizing"):
            final = state == "finalizing"
            head = (31, "reader", "subject", "body", "daily", "good", state, 1, 0,
                    False, False, 1, 1, state == "claimed", final, "accepted" if final else None)
            claimed = (31, "reader", "subject", "body", "daily", "good",
                       "finalizing" if final else "claimed", 1, 0, "token", "expiry",
                       "accepted" if final else None, SECOND, True, False)
            responses = [head]
            if not final:
                responses.append(([datetime.date(2026, 10, 5)],
                                  datetime.datetime(2026, 10, 5, tzinfo=datetime.timezone.utc)))
                responses.append(("reader", SECOND, [], None, False))
            responses.append(claimed)
            cursor = FakeCursor(fetchoneResponses=responses)
            result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).claimHead()
            self.assertEqual(SECOND, result.get("senderKey"))
            self.assertEqual(final, result["finalizeOnly"])
            if final:
                self.assertIsNone(result["payload"])
            query = next(q for q, d in cursor.executed if q.startswith("UPDATE"))
            self.assertIn("sender_key", query.split("RETURNING")[1])
            self.assertIn("NOT sender_locked", query.split("RETURNING")[0])

    def testScheduledReplayWithEmptyBodyReturnsPersistedSender(self):
        cursor = FakeCursor(fetchoneResponses=[(42, False), (31, "pending", SECOND)])
        store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))
        from unittest.mock import Mock
        result = store.persistScheduledRoundup(
            config=Mock(config_id=17, username="reader", subreddit="python",
                        frequency=Mock(value="daily")), matchingPosts={}, matchingComments={},
            recipient="reader", subject="subject", bodyFactory=lambda _: None,
            cadence="daily", successRoundupStatus="good")
        self.assertEqual(SECOND, result.get("senderKey"))
        self.assertTrue(any("delivery.sender_key" in q for q, d in cursor.executed))

    def testNewEnqueueExplicitlyLeavesProvisionalSenderUnpinned(self):
        cursor = FakeCursor(fetchallResponses=[[(7, None)], []],
                            fetchoneResponses=[("reader", SECOND, [], None, False), (31, "pending")])
        store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))
        store.enqueueDelivery("reader", "subject", "body", "daily", "good", [7])
        query = next(q for q, d in cursor.executed
                     if q.startswith("INSERT INTO public.reddit_pm_delivery "))
        self.assertIn("sender_key, sender_locked, fallback_safe)", query)
        self.assertIn("%s, FALSE, TRUE)", query)

    def testNewEnqueuePersistsSelectedSender(self):
        cursor = FakeCursor(fetchallResponses=[[(7, None)], []],
                            fetchoneResponses=[("reader", SECOND, [], None, False), (31, "pending")])
        store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))
        with patch.dict("os.environ", {"REDDIT_PM_ENABLED_SENDERS": SECOND}):
            result = store.enqueueDelivery("reader", "subject", "body", "daily", "good", [7])
        self.assertEqual(SECOND, result.get("senderKey"))
        query, data = next((q, d) for q, d in cursor.executed
                           if q.startswith("INSERT INTO public.reddit_pm_delivery "))
        self.assertIn("sender_key", query)
        self.assertEqual(SECOND, data[-1])

    def testDuplicateEnqueueNeverMutatesEitherDurablePinState(self):
        for locked in (False, True):
            cursor = FakeCursor(fetchallResponses=[[(7, None)], [(7, 31)], [(7,)]],
                                fetchoneResponses=[(31, "reader", "subject", "body", "daily",
                                                    "good", 1, "retryable", SECOND, locked)])
            connection = FakeConnection([cursor])
            with patch.object(helper, "getEnabledRedditPmSenders", side_effect=AssertionError("must reuse")):
                result = helper.RedditPmDeliveryStore(connection).enqueueDelivery(
                    "reader", "subject", "body", "daily", "good", [7])
            self.assertEqual(SECOND, result["senderKey"])
            self.assertTrue(result["existing"])
            self.assertFalse(any(q.startswith(("INSERT", "UPDATE", "DELETE"))
                                 for q, d in cursor.executed))
            connection.commit.assert_called_once_with()

    def testReplayNeverConsultsEnablementAndReturnsPersistedIdentity(self):
        for state in ("pending", "retryable", "quarantined", "claimed", "finalizing"):
            cursor = FakeCursor(fetchallResponses=[[(7, None)], [(7, 31)], [(7,)]],
                                fetchoneResponses=[(31, "reader", "subject", "body", "daily",
                                                    "good", 1, state, SECOND)])
            store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))
            with patch.dict("os.environ", {"REDDIT_PM_ENABLED_SENDERS": "invalid"}):
                result = store.enqueueDelivery("reader", "subject", "body", "daily", "good", [7])
            self.assertEqual(SECOND, result.get("senderKey"))
            self.assertTrue(result["existing"])
            self.assertTrue(any("state, sender_key" in q for q, d in cursor.executed))
            self.assertFalse(any(q.startswith("INSERT") for q, d in cursor.executed))
