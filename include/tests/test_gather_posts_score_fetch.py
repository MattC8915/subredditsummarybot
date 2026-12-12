import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests.import_stubs import importWithSummarybotStubs
from tests.test_reddit_entity_conversion import redditClient, submission, comment
from praw.models import Submission

gather_posts = importWithSummarybotStubs("roundup.gather_posts")


class GatherPostsScoreFetchTest(unittest.TestCase):
    def setUp(self):
        blocker = patch("praw.Reddit.request", side_effect=AssertionError("test network forbidden"))
        blocker.start()
        self.addCleanup(blocker.stop)

    def testReadRotationExcludesUnavailableAccounts(self):
        reader = object()
        with patch.object(gather_posts.ptr, "getAllRedditObjects", return_value=[reader]):
            gather_posts.reddit_usage_map = None
            try:
                self.assertEqual({reader: None}, gather_posts.getRedditUsageMap())
            finally:
                gather_posts.reddit_usage_map = None

    def testCommentParentsAreBatchedWithoutPersistence(self):
        reddit = redditClient()
        comments = [comment(reddit, str(index)) for index in range(100)]
        parent = submission(reddit)
        with patch.object(gather_posts, "redditInfoEndpoint", return_value=[parent]) as info, \
                patch.object(gather_posts.red, "persistRedditObjects") as persist, \
                patch.object(gather_posts.metric_stats, "logRedditApiStats"), \
                patch.object(Submission, "_fetch", side_effect=AssertionError("unexpected fetch")) as fetch:
            result = gather_posts.convertAndPersistPosts(comments, True, persist=False)
            self.assertEqual(100, len(result))
            self.assertTrue(all(c.parent_score == 12 and c.parent_flair == "Music" for c in result))
            info.assert_called_once()
            self.assertEqual(["abc"], info.call_args.args[0])
            self.assertFalse(info.call_args.kwargs["persist"])
            persist.assert_not_called()
            fetch.assert_not_called()

    def testRepliesAreSkippedBeforeConversion(self):
        with patch.object(gather_posts.red.Comment, "from_reddit_submission") as convert, \
                patch.object(gather_posts.metric_stats, "logRedditApiStats"):
            result = gather_posts.convertAndPersistPosts(
                [comment(redditClient(), topLevel=False)], True, persist=False)
            self.assertEqual([], result)
            convert.assert_not_called()

    def testParentMetadataKeepsRedditScoreForNonCrosspostableParent(self):
        reddit = redditClient()
        parent = submission(reddit)
        parent.is_crosspostable = False
        with patch.object(gather_posts, "redditInfoEndpoint", return_value=[parent]), \
                patch.object(gather_posts.metric_stats, "logRedditApiStats"):
            result = gather_posts.convertAndPersistPosts([comment(reddit)], True, persist=False)
        self.assertEqual(parent.score, result[0].parent_score)

    def testBatchesStayBoundedAndDeduplicateCommentIds(self):
        reddit = redditClient()
        raw = [comment(reddit, str(i), parentId=str(i)) for i in range(101)]
        raw.insert(1, raw[0])
        with patch.object(gather_posts, "redditInfoEndpoint",
                          side_effect=lambda ids, *a, **k: [submission(reddit, i) for i in ids]) as info, \
                patch.object(gather_posts.metric_stats, "logRedditApiStats"):
            result = gather_posts.convertAndPersistPosts(raw, True, persist=False)
        self.assertEqual(101, len(result))
        self.assertEqual([99, 2], [len(c.args[0]) for c in info.call_args_list])

    def testParentRequestFailurePropagatesWithoutWriting(self):
        with patch.object(gather_posts, "redditInfoEndpoint", side_effect=RuntimeError("parent unavailable")), \
                patch.object(gather_posts.red, "persistRedditObjects") as persist:
            with self.assertRaisesRegex(RuntimeError, "parent unavailable"):
                gather_posts.convertAndPersistPosts([comment(redditClient())], True)
            persist.assert_not_called()

    def testLazyParentReferenceUsesBatchInfo(self):
        reddit = redditClient()
        raw = comment(reddit)
        raw._submission = Submission(reddit, id="abc")
        with patch.object(gather_posts, "redditInfoEndpoint", return_value=[submission(reddit)]) as info, \
                patch.object(gather_posts.metric_stats, "logRedditApiStats"), \
                patch.object(Submission, "_fetch", side_effect=AssertionError("unexpected fetch")):
            self.assertEqual(12, gather_posts.convertAndPersistPosts([raw], True, persist=False)[0].parent_score)
            info.assert_called_once()

    def testMissingParentDoesNotTriggerPersistenceFallback(self):
        with patch.object(gather_posts, "redditInfoEndpoint", return_value=[]) as info, \
                patch.object(gather_posts.red.os, "attachParentPostsForComments") as fallback, \
                patch.object(gather_posts.red.os, "savePosts") as save, \
                patch.object(gather_posts.metric_stats, "logRedditApiStats"):
            result = gather_posts.convertAndPersistPosts([comment(redditClient())], True)
            self.assertEqual(1, len(result))
            self.assertIsNone(result[0].parent_score)
            self.assertEqual(1, info.call_count)
            fallback.assert_not_called()
            save.assert_called_once()

    @patch.object(gather_posts.metric_stats, "logRedditApiStats")
    @patch.object(gather_posts.red, "persistRedditObjects")
    @patch.object(gather_posts.red.Post, "from_reddit_submission")
    def testConvertWithoutPersistenceStillConvertsAndLogs(self, fromReddit, persist, logStats):
        fromReddit.side_effect = lambda submission: SimpleNamespace(id=submission.id)

        result = gather_posts.convertAndPersistPosts(
            [SimpleNamespace(id="one"), SimpleNamespace(id="two")],
            is_comment=False,
            persist=False,
        )

        self.assertEqual(["one", "two"], [post.id for post in result])
        persist.assert_not_called()
        logStats.assert_called_once_with(result, False)

    @patch.object(gather_posts.metric_stats, "logRedditApiStats")
    @patch.object(gather_posts.red, "persistRedditObjects")
    @patch.object(gather_posts.red.Post, "from_reddit_submission")
    def testLegacyConvertStillPersistsOnce(self, fromReddit, persist, logStats):
        fromReddit.side_effect = lambda submission: SimpleNamespace(id=submission.id)

        result = gather_posts.convertAndPersistPosts(
            [SimpleNamespace(id="one")], is_comment=False
        )

        persist.assert_called_once_with(result, False)
        logStats.assert_called_once_with(result, False)

    @patch.object(gather_posts, "recoverFrom429")
    @patch.object(gather_posts.metric_stats, "logRedditApiStats")
    @patch.object(gather_posts.red, "persistRedditObjects")
    @patch.object(gather_posts.red.Post, "from_reddit_submission")
    def testPartialGeneratorRetryDoesNotPersistWhenDisabled(
            self, fromReddit, persist, logStats, recover):
        first = SimpleNamespace(id="first")

        def brokenGenerator():
            yield first
            raise gather_posts.APIException("RATELIMIT", "retry later", "field")

        fromReddit.side_effect = lambda submission: SimpleNamespace(id=submission.id)
        recover.return_value = [SimpleNamespace(id="retry")]

        result = gather_posts.convertAndPersistPosts(
            brokenGenerator(), is_comment=False, persist=False
        )

        self.assertEqual(["first", "retry"], [post.id for post in result])
        persist.assert_not_called()
        recover.assert_called_once()
        self.assertFalse(recover.call_args.args[-1])
        self.assertEqual(2, logStats.call_count)

    def testRedditInfoRetriesLazyRateLimitDuringIteration(self):
        oauth = Mock()
        item = SimpleNamespace(id="one")

        class LazyInfo:
            def __iter__(self):
                response = Mock(status_code=429, headers={})
                raise gather_posts.TooManyRequests(response)

        oauth.info.return_value = LazyInfo()
        with patch.object(gather_posts, "recoverFrom429", return_value=[item]) as recover:
            result = gather_posts.redditInfo(oauth, ["t3_one"])

        self.assertEqual([item], result)
        recover.assert_called_once()
        error, is_retry, function, retry_oauth, fullnames, retry_flag = recover.call_args.args
        self.assertIsInstance(error, gather_posts.TooManyRequests)
        self.assertIn("429", str(error))
        self.assertFalse(is_retry)
        self.assertIs(gather_posts.redditInfo, function)
        self.assertIs(oauth, retry_oauth)
        self.assertEqual(["t3_one"], fullnames)
        self.assertTrue(retry_flag)

    @patch.object(gather_posts, "progressbar")
    @patch.object(gather_posts.ptr, "getAllRedditObjects", create=True)
    @patch.object(gather_posts, "redditInfo")
    @patch.object(gather_posts, "convertAndPersistPosts")
    def testRedditInfoEndpointForwardsNonPersistingMode(
            self, convert, redditInfo, getOauthObjects, progressbar):
        oauth = Mock()
        getOauthObjects.return_value = [oauth]
        redditInfo.return_value = iter([SimpleNamespace(id="one")])
        convert.return_value = [SimpleNamespace(id="one")]
        progressbar.ProgressBar.return_value = Mock()

        with patch.object(gather_posts, "getOauthLastUsed", return_value=0), \
                patch.object(gather_posts, "updateRedditUsageMap"):
            result = gather_posts.redditInfoEndpoint(
                ["one"], persist=False, skip_logging=True
            )

        self.assertEqual(["one"], [post.id for post in result])
        convert.assert_called_once_with(
            redditInfo.return_value,
            is_comment=False,
            persist=False,
        )


if __name__ == "__main__":
    unittest.main()
