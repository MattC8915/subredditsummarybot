import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests.import_stubs import importWithSummarybotStubs

gp = importWithSummarybotStubs("roundup.gather_posts")


class IncrementalPollingTest(unittest.TestCase):
    def testInvalidFeedDoesNotDisableOtherCheckpoints(self):
        for unavailable in [False, True]:
            for reverse in [False, True]:
                store = Mock()
                store.getCheckpoint.return_value = 10000
                with patch.object(gp, "createCheckpointStore", side_effect=RuntimeError("offline") if unavailable else None,
                                  return_value=store), \
                        patch.object(gp, "getAllSubs", return_value=["one", "80smusic.", "u_name-", "two"]), \
                        patch.object(gp.ptr, "getRandomRedditObject", create=True), \
                        patch.object(gp, "getSubreddit", side_effect=lambda name, reddit: name), \
                        patch.object(gp, "scanNewListing", return_value=(1, 11000, True)) as scan:
                    gp.getPostsOfType(gp.MatcherType.POST, 1, reverse)
                expected = ["one", "u_name-", "two"]
                self.assertEqual(expected[::-1] if reverse else expected,
                                 [call.args[0] for call in scan.call_args_list])
                self.assertEqual([None if unavailable else 10000] * 3,
                                 [call.args[2] for call in scan.call_args_list])
                self.assertEqual(0 if unavailable else 3, store.advanceCheckpoint.call_count)

    def testRateLimitAfterSavedBatchRestartsListingAndRecordsRecovery(self):
        error = gp.TooManyRequests(Mock(status_code=429, headers={}))
        def broken():
            yield from [self.post(str(i), 11000) for i in range(100)]
            raise error
        sub = Mock()
        sub.new.side_effect = [broken(), iter([self.post("a", 11000), self.post("old", 6399)])]
        with patch.object(gp.time, "sleep"), patch.object(gp.log, "logDbException") as record:
            self.assertEqual((1, 11000, True), gp.scanNewListing(sub, False, 10000))
        self.assertEqual(2, sub.new.call_count)
        self.assertEqual(101, len(self.saved))
        record.assert_called_once_with(type(error), handledRateLimit=True)

    def testParentEnrichmentRateLimitRetriesAndExhaustionNeverAdvances(self):
        for recover in [True, False]:
            store, sub = Mock(), Mock()
            store.getCheckpoint.return_value = None
            sub.comments.side_effect = lambda **kwargs: iter([self.post("a", 11000)])
            error = gp.TooManyRequests(Mock(status_code=429, headers={}))
            with patch.object(gp, "createCheckpointStore", return_value=store), \
                    patch.object(gp, "getAllSubs", return_value=["one"]), \
                    patch.object(gp.ptr, "getRandomRedditObject", create=True), \
                    patch.object(gp, "getSubreddit", return_value=sub), \
                    patch.object(gp, "convertCommentBatch", side_effect=[error, [self.post("a", 11000)] if recover else error]), \
                    patch.object(gp, "recoverFrom429") as recovery:
                if recover:
                    gp.getPostsOfType(gp.MatcherType.COMMENT, 1)
                    store.advanceCheckpoint.assert_called_once_with("one", "comment", 11000)
                else:
                    with self.assertRaises(gp.TooManyRequests):
                        gp.getPostsOfType(gp.MatcherType.COMMENT, 1)
                    store.advanceCheckpoint.assert_not_called()
                recovery.assert_called_once_with(error)
                self.assertEqual(2, sub.comments.call_count)

    def testUnrelatedApiErrorIsNotRetriedAndExhaustedRetryCanComplete(self):
        sub = Mock()
        sub.new.side_effect = gp.APIException("INVALID_OPTION", "bad option", "field")
        with patch.object(gp.time, "sleep") as sleep, patch.object(gp.log, "logDbException") as record:
            with self.assertRaises(gp.APIException):
                gp.scanNewListing(sub, False, 10000)
            sleep.assert_not_called()
            record.assert_not_called()
        sub.new.assert_called_once()
        sub.new.side_effect = [gp.TooManyRequests(Mock(status_code=429, headers={})),
                               iter([self.post("a", 11000)])]
        with patch.object(gp, "recoverFrom429"):
            self.assertEqual((1, 11000, True), gp.scanNewListing(sub, False, 10000))

    def setUp(self):
        self.saved = []
        for target, name, options in [
            (gp.red.Post, "from_reddit_submission", {"side_effect": lambda p: p}),
            (gp.red, "persistRedditObjects", {"side_effect": lambda posts, *a, **k: self.saved.extend(posts)}),
            (gp.metric_stats, "logRedditApiStats", {}),
            (gp.metric_stats, "logGetPosts", {}),
            (gp.log, "logException", {}),
        ]:
            patcher = patch.object(target, name, **options)
            patcher.start()
            self.addCleanup(patcher.stop)

    def post(self, redditId, created):
        return SimpleNamespace(id=redditId, created_utc=created)

    def testBootstrapAndOverlapBoundary(self):
        self.assertEqual(300, gp.POLL_OVERLAP_SECONDS)
        sub = Mock()
        sub.new.return_value = iter([self.post("a", 10000), self.post("b", 9999)])
        self.assertEqual((2, 10000, True), gp.scanNewListing(sub, False, None))
        self.saved.clear()
        sub.new.return_value = iter([self.post("a", 11000), self.post("b", 9700), self.post("c", 9699)])
        self.assertEqual((2, 11000, True), gp.scanNewListing(sub, False, 10000))
        self.assertEqual(["a", "b"], [p.id for p in self.saved])

    def testExhaustionBeforeBoundaryCompletesWithCoverageWarning(self):
        sub = Mock()
        sub.new.return_value = iter([self.post("a", 11000)])
        with patch.object(gp.log, "logMessage") as logMessage:
            self.assertEqual((1, 11000, True), gp.scanNewListing(sub, False, 10000))
        self.assertTrue(any("historical coverage unconfirmed" in call.args[0]
                            for call in logMessage.call_args_list))
        sub.new.return_value = iter([])
        self.assertEqual((0, None, False), gp.scanNewListing(sub, False, None))

    def testExhaustedListingAdvancesButEmptyAndFailedScansDoNot(self):
        def broken():
            yield from [self.post(str(i), 11000) for i in range(100)]
            raise RuntimeError("listing interrupted")
        for listing, advances, fails in [(iter([self.post("a", 11000)]), True, False),
                                          (iter([]), False, False), (broken(), False, True)]:
            store, sub = Mock(), Mock()
            store.getCheckpoint.return_value = 10000
            sub.new.return_value = listing
            with patch.object(gp, "createCheckpointStore", return_value=store), \
                    patch.object(gp, "getAllSubs", return_value=["nfl"]), \
                    patch.object(gp.ptr, "getRandomRedditObject", create=True), \
                    patch.object(gp, "getSubreddit", return_value=sub):
                if fails:
                    with self.assertRaisesRegex(RuntimeError, "listing interrupted"):
                        gp.getPostsOfType(gp.MatcherType.POST, 1)
                else:
                    gp.getPostsOfType(gp.MatcherType.POST, 1)
            if advances:
                store.advanceCheckpoint.assert_called_once_with("nfl", "post", 11000)
            else:
                store.advanceCheckpoint.assert_not_called()

    def testFailedGeneratorCannotBecomeCompletedAfterEarlierSaves(self):
        def broken():
            yield from [self.post(str(i), 11000) for i in range(100)]
            raise RuntimeError("listing broke")
        sub = Mock()
        sub.new.return_value = broken()
        with self.assertRaisesRegex(RuntimeError, "listing broke"):
            gp.scanNewListing(sub, False, 10000)
        self.assertEqual(100, len(self.saved))

    def testFailedPersistenceIsNotCompletion(self):
        sub = Mock()
        sub.new.return_value = iter([self.post("a", 11000)])
        with patch.object(gp.red, "persistRedditObjects", side_effect=RuntimeError("bulk failed")):
            with self.assertRaisesRegex(RuntimeError, "bulk failed"):
                gp.scanNewListing(sub, False, None)

    def testEachSubredditUsesItsOwnCheckpointInEitherOrder(self):
        for reverse in [False, True]:
            store = Mock()
            store.getCheckpoint.side_effect = lambda sub, kind: {"one": 10000, "two": 20000}[sub]
            with patch.object(gp, "createCheckpointStore", return_value=store), \
                    patch.object(gp, "getAllSubs", return_value=["one", "two"]), \
                    patch.object(gp.ptr, "getRandomRedditObject", create=True), \
                    patch.object(gp, "getSubreddit", side_effect=lambda sub, reddit: sub), \
                    patch.object(gp, "scanNewListing", return_value=(2, 30000, True)) as scan:
                gp.getPostsOfType(gp.MatcherType.COMMENT, 1, reverse)
            expected = ["two", "one"] if reverse else ["one", "two"]
            self.assertEqual(expected, [call.args[0] for call in scan.call_args_list])
            self.assertEqual([{"one": 10000, "two": 20000}[s] for s in expected],
                             [call.args[2] for call in scan.call_args_list])
            self.assertEqual(2, store.advanceCheckpoint.call_count)
            store.close.assert_called_once()

    def testRawReplyTrafficCanAdvanceWithoutSavingComments(self):
        sub = Mock()
        sub.comments.return_value = iter([SimpleNamespace(
            id="reply", created_utc=10000, parent_id="t1_parent", link_id="t3_post")])
        with patch.object(gp, "redditInfoEndpoint") as info:
            self.assertEqual((0, 10000, True), gp.scanNewListing(sub, True, None))
        self.assertEqual([], self.saved)
        info.assert_not_called()

    def testInvalidTimestampsDoNotSave(self):
        for created in [None, True, float("inf"), float("nan"), -1, 99999999999]:
            sub = Mock()
            sub.new.return_value = iter([self.post("bad", created)])
            with self.subTest(created=created), self.assertRaises((ValueError, TypeError)):
                gp.scanNewListing(sub, False, None)
        self.assertEqual([], self.saved)

    def testUnavailableCheckpointFallsBackToFullScanAndNeverAdvances(self):
        store = Mock()
        store.getCheckpoint.side_effect = RuntimeError("missing grant")
        with patch.object(gp, "createCheckpointStore", return_value=store), \
                patch.object(gp, "getAllSubs", return_value=["one", "two"]), \
                patch.object(gp.ptr, "getRandomRedditObject", create=True), \
                patch.object(gp, "getSubreddit", side_effect=lambda sub, reddit: sub), \
                patch.object(gp, "scanNewListing", return_value=(1, 10000, True)) as scan:
            gp.getPostsOfType(gp.MatcherType.POST, 1)
        self.assertEqual([None, None], [call.args[2] for call in scan.call_args_list])
        store.getCheckpoint.assert_called_once()
        store.advanceCheckpoint.assert_not_called()
        store.close.assert_called_once()

    def testMultiSubredditScanNeverUsesCheckpoint(self):
        with patch.object(gp, "createCheckpointStore") as createStore, \
                patch.object(gp, "getAllSubs", return_value=["one", "two"]), \
                patch.object(gp.ptr, "getRandomRedditObject", create=True), \
                patch.object(gp, "getSubreddit", return_value="one+two"), \
                patch.object(gp, "scanNewListing", return_value=(1, 10000, True)) as scan:
            gp.getPostsOfType(gp.MatcherType.POST, 2)
        createStore.assert_not_called()
        scan.assert_called_once_with("one+two", False, None)

    def testEmptyOrFailedTraversalNeverAdvances(self):
        for result in [(0, None, False), RuntimeError("listing interrupted")]:
            store = Mock()
            store.getCheckpoint.return_value = 10000
            with self.subTest(result=result), \
                    patch.object(gp, "createCheckpointStore", return_value=store), \
                    patch.object(gp, "getAllSubs", return_value=["one"]), \
                    patch.object(gp.ptr, "getRandomRedditObject", create=True), \
                    patch.object(gp, "getSubreddit"), \
                    patch.object(gp, "scanNewListing", side_effect=[result]):
                if isinstance(result, Exception):
                    with self.assertRaisesRegex(RuntimeError, "listing interrupted"):
                        gp.getPostsOfType(gp.MatcherType.POST, 1)
                else:
                    gp.getPostsOfType(gp.MatcherType.POST, 1)
            store.advanceCheckpoint.assert_not_called()
            store.close.assert_called_once()

    def testCheckpointWriteFailureDisablesProgressForRemainingSubreddits(self):
        store = Mock()
        store.getCheckpoint.return_value = 10000
        store.advanceCheckpoint.side_effect = RuntimeError("db unavailable")
        with patch.object(gp, "createCheckpointStore", return_value=store), \
                patch.object(gp, "getAllSubs", return_value=["one", "two"]), \
                patch.object(gp.ptr, "getRandomRedditObject", create=True), \
                patch.object(gp, "getSubreddit"), \
                patch.object(gp, "scanNewListing", return_value=(1, 11000, True)) as scan:
            gp.getPostsOfType(gp.MatcherType.POST, 1)
        self.assertEqual([10000, None], [call.args[2] for call in scan.call_args_list])
        store.advanceCheckpoint.assert_called_once()
        store.close.assert_called_once()

    def testTopListingNeverUsesIngestionCheckpoint(self):
        sub = Mock()
        with patch.object(gp, "createCheckpointStore") as createStore, \
                patch.object(gp, "getAllSubs", return_value=["one"]), \
                patch.object(gp, "getSubreddit", return_value=sub), \
                patch.object(gp, "convertAndPersistPosts", return_value=[]) as convert:
            gp.getTopPosts("day", None, 1)
        sub.top.assert_called_once_with("day", limit=None)
        convert.assert_called_once_with(sub.top.return_value, False)
        createStore.assert_not_called()


class PollingPersistenceContractTest(unittest.TestCase):
    def testParentIteratorAndBulkRateLimitsRecoverThroughRealConversion(self):
        from tests.test_reddit_entity_conversion import redditClient, submission, comment
        from opensearchpy import TransportError
        reddit = redditClient()
        store, sub, client = Mock(), Mock(), Mock()
        store.getCheckpoint.return_value = 10000
        sub.comments.side_effect = lambda **kwargs: iter([comment(reddit)])
        def brokenParents():
            raise gp.TooManyRequests(Mock(status_code=429, headers={}))
            yield
        client.bulk.side_effect = [TransportError(429, "circuit_breaking_exception"),
                                  {"errors": False, "items": [{"index": {"_id": "def", "status": 201}}]}]
        with patch.object(gp, "createCheckpointStore", return_value=store), \
                patch.object(gp, "getAllSubs", return_value=["test"]), \
                patch.object(gp.ptr, "getRandomRedditObject", create=True), \
                patch.object(gp, "getSubreddit", return_value=sub), \
                patch.object(gp.ptr, "getAllRedditObjects", return_value=[reddit], create=True), \
                patch.object(gp, "reddit_usage_map", {reddit: None}), \
                patch.object(gp, "redditInfo", side_effect=[brokenParents(), iter([submission(reddit)])]), \
                patch.object(gp.red.os, "getClient", return_value=client), \
                patch.object(gp.metric_stats, "logRedditApiStats"), \
                patch.object(gp.metric_stats, "logGetPosts"), \
                patch.object(gp.log, "logDbException") as record, \
                patch.object(gp.time, "sleep"), \
                patch("praw.Reddit.request", side_effect=AssertionError("network forbidden")):
            gp.getPostsOfType(gp.MatcherType.COMMENT, 1)
        self.assertEqual(2, sub.comments.call_count)
        self.assertEqual(2, client.bulk.call_count)
        self.assertEqual(client.bulk.call_args_list[0], client.bulk.call_args_list[1])
        store.advanceCheckpoint.assert_called_once_with("test", "comment", 1700000001)
        record.assert_called_once_with(gp.TooManyRequests, handledRateLimit=True)

    def testOnlyAcknowledgedBulkWritesAdvanceCheckpoint(self):
        from tests.test_reddit_entity_conversion import redditClient, submission
        responses = [
            {"errors": False, "items": [{"index": {"_id": "abc", "status": 201}}]},
            {"errors": True, "items": [{"index": {"_id": "abc", "status": 429, "error": "busy"}}]},
            None, "bad response", {}, {"items": []}, {"items": [{"index": None}]},
            {"items": [{"index": {"_id": "wrong", "status": 201}}]},
            {"items": [{"index": {"_id": "abc", "status": 500}}]},
        ]
        for response in responses:
            store, sub, client = Mock(), Mock(), Mock()
            store.getCheckpoint.return_value = 10000
            sub.new.return_value = iter([submission(redditClient())])
            client.bulk.return_value = response
            with self.subTest(response=response), \
                    patch.object(gp, "createCheckpointStore", return_value=store), \
                    patch.object(gp, "getAllSubs", return_value=["test"]), \
                    patch.object(gp.ptr, "getRandomRedditObject", create=True), \
                    patch.object(gp, "getSubreddit", return_value=sub), \
                    patch.object(gp.red.os, "getClient", return_value=client), \
                    patch.object(gp.metric_stats, "logRedditApiStats"), \
                    patch.object(gp.metric_stats, "logGetPosts"), \
                    patch.object(gp.open_search.time, "sleep"), \
                    patch("praw.Reddit.request", side_effect=AssertionError("network forbidden")):
                if response is responses[0]:
                    gp.getPostsOfType(gp.MatcherType.POST, 1)
                    store.advanceCheckpoint.assert_called_once_with("test", "post", 1700000000)
                else:
                    with self.assertRaises(RuntimeError):
                        gp.getPostsOfType(gp.MatcherType.POST, 1)
                    store.advanceCheckpoint.assert_not_called()
                store.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
