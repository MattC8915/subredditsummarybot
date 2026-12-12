"""Durable claim identity selects a cached client, never current enablement."""
import unittest
from unittest.mock import Mock, patch

from reddit import reddit_pm_transport as transport
from roundup import reddit_pm_queue as queue
from tests.test_reddit_pm_attempt import RecordingSession
from tests.test_reddit_pm_dispatcher import FakeStore, makeClaim

ORIGINAL = "subredditsummarybot"
SECOND = "summarybot-delivery"


class SenderQueueTest(unittest.TestCase):
    def testDrainCachesPerSenderAndRebindsEachClaimGate(self):
        stores = []
        for index, sender in enumerate((SECOND, ORIGINAL, SECOND)):
            claim = dict(makeClaim(deliveryId=index + 1), senderKey=sender,
                         ownerToken="owner-" + str(index))
            store = FakeStore(claim)
            def gate(deliveryId, ownerToken, senderKey, expire=True, store=store):
                self.assertFalse(store.closed)
                self.assertEqual(store.claim["id"], deliveryId)
                self.assertEqual(store.claim["ownerToken"], ownerToken)
                self.assertEqual(store.claim["senderKey"], senderKey)
                return {'fallbackSafe': False}
            store.prepareAttempt = Mock(return_value=True)
            store.pinSenderForCompose = Mock(side_effect=gate)
            stores.append(store)
        clients = {}
        realFactory = transport.createRedditPmClient
        def factory(senderKey, **kwargs):
            client = realFactory(
                clientId="fake-shared-app", clientSecret="fake-secret", username=senderKey,
                password="fake-password", userAgent="offline senders test",
                session=RecordingSession(), **kwargs)
            clients[senderKey] = client
            return client
        with patch.object(transport, "createRedditPmClientForSender", side_effect=factory) as create, \
                patch.object(transport, "createRedditPmClient", side_effect=AssertionError("legacy fallback")), \
                patch.dict("os.environ", {"REDDIT_PM_ENABLED_SENDERS": ORIGINAL + "," + SECOND}), \
                patch("socket.socket.connect", side_effect=AssertionError("offline only")):
            code = queue.dispatchCommandMain(storeFactory=Mock(side_effect=stores),
                                             productionCheck=lambda: True, maxItems=3,
                                             output=lambda _: None)
        self.assertEqual(queue.EXIT_ACCEPTED, code)
        self.assertEqual([SECOND, ORIGINAL], [call.args[0] for call in create.call_args_list])
        for store in stores:
            self.assertEqual(1, store.prepareAttempt.call_count)
            self.assertEqual(1, store.pinSenderForCompose.call_count)
            self.assertTrue(store.closed)
        self.assertEqual({ORIGINAL, SECOND}, set(clients))

    def testMissingOrUnknownClaimSenderNeverFallsBack(self):
        for sender in (None, "unknown"):
            claim = dict(makeClaim(), senderKey=sender)
            store = FakeStore(claim)
            with patch.object(transport, "createRedditPmClient") as oldFactory:
                result = queue.dispatchOne(storeFactory=lambda: store, productionCheck=lambda: True)
            self.assertEqual(queue.RESULT_ERROR, result.kind)
            self.assertEqual("adapter_construction_failed", result.detail)
            oldFactory.assert_not_called()

    def testSecondMissingCredentialsNeverUsesOriginalOrAnotherSender(self):
        claim = dict(makeClaim(), senderKey=SECOND)
        store = FakeStore(claim)
        with patch.dict("os.environ", {"REDDIT_PM_ENABLED_SENDERS": SECOND}, clear=True), \
                patch.object(transport, "createRedditPmClient", side_effect=AssertionError("fallback")) as factory:
            result = queue.dispatchOne(storeFactory=lambda: store, productionCheck=lambda: True)
        self.assertEqual(queue.RESULT_ERROR, result.kind)
        self.assertEqual("adapter_construction_failed", result.detail)
        self.assertEqual(SECOND, store.claim["senderKey"])
        factory.assert_not_called()

    def testFinalizeOnlyNeverNeedsSenderConfigCredentialsOrClient(self):
        claim = dict(makeClaim(finalizeOnly=True, finalizationOutcome="accepted"), senderKey=SECOND)
        store = FakeStore(claim)
        with patch.object(transport, "createRedditPmClientForSender", side_effect=AssertionError) as factory, \
                patch("reddit_pm_senders.getRedditPmSenderCredentials", side_effect=AssertionError) as resolver, \
                patch.dict("os.environ", {"REDDIT_PM_ENABLED_SENDERS": "invalid"}):
            result = queue.dispatchOne(storeFactory=lambda: store, productionCheck=lambda: True)
        self.assertEqual(queue.RESULT_ACCEPTED, result.kind)
        factory.assert_not_called()
        resolver.assert_not_called()
