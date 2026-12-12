import unittest
from unittest.mock import patch

import praw
from praw.models import Submission, Comment

from tests.import_stubs import importWithSummarybotStubs

entities = importWithSummarybotStubs("model.reddit_entities")


def redditClient():
    return praw.Reddit(client_id="offline", client_secret="offline",
                       user_agent="offline conversion test", check_for_updates=False)


def submission(reddit, redditId="abc", **changes):
    data = dict(id=redditId, title="Title", permalink="/r/test/comments/abc/title/",
                url="https://example.com/track", created_utc=1700000000, score=12,
                subreddit="test", link_flair_text="Music", num_comments=2,
                selftext="", author="tester", is_crosspostable=True,
                media_embed={}, upvote_ratio=0.9)
    data.update(changes)
    return Submission(reddit, _data=data)


def comment(reddit, redditId="def", parentId="abc", topLevel=True, **changes):
    data = dict(id=redditId, score=5, body="hello", link_id="t3_" + parentId,
                parent_id="t3_" + parentId if topLevel else "t1_reply",
                permalink="/r/test/comments/abc/title/" + redditId,
                created_utc=1700000001, author="tester", subreddit="test")
    data.update(changes)
    return Comment(reddit, _data=data)


class RedditEntityConversionTest(unittest.TestCase):
    def setUp(self):
        self.reddit = redditClient()

    def testLoadedSubmissionsNeverFetchForMissingOptionalFields(self):
        with patch.object(Submission, "_fetch", side_effect=AssertionError("unexpected fetch")) as fetch:
            for index in range(100):
                result = entities.Post.from_reddit_submission(submission(self.reddit, str(index)))
                self.assertEqual(12, result.score)
                self.assertEqual("Music", result.link_flair_text)
                self.assertEqual([], result.awards)
            self.assertEqual(0, fetch.call_count)

    def testAvailableMediaAndAwardsSurvive(self):
        raw = submission(self.reddit, thumbnail="https://example.com/image", thumbnail_height=400,
                         thumbnail_width=500, all_awardings=[{"count": 2}],
                         media_embed={"content": "embed"})
        with patch.object(Submission, "_fetch", side_effect=AssertionError("unexpected fetch")) as fetch:
            result = entities.Post.from_reddit_submission(raw)
            self.assertEqual("https://example.com/image", result.media_embed["t_url"])
            self.assertEqual(2, result.num_awards)
            self.assertNotIn("content", result.media_embed)
            fetch.assert_not_called()

    def testRemovalRulesDoNotFetch(self):
        values = [submission(self.reddit, selftext="[deleted]"),
                  submission(self.reddit, is_crosspostable=False),
                  comment(self.reddit, body="[removed]"), comment(self.reddit, body="[deleted]")]
        with patch.object(Submission, "_fetch", side_effect=AssertionError("unexpected fetch")) as fetch:
            for value in values:
                self.assertTrue(entities.is_post_deleted_or_removed(value))
            fetch.assert_not_called()

    def testLazySubmissionLoadsOnceIntentionally(self):
        raw = Submission(self.reddit, id="abc")

        def load(instance):
            instance.__dict__.update(submission(self.reddit).__dict__)
            instance._fetched = True

        with patch.object(Submission, "_fetch", autospec=True, side_effect=load) as fetch:
            self.assertEqual(12, entities.Post.from_reddit_submission(raw).score)
            self.assertEqual(1, fetch.call_count)

    def testCommentReusesLoadedBoundParent(self):
        raw = comment(self.reddit)
        raw._submission = submission(self.reddit)
        with patch.object(Submission, "_fetch", side_effect=AssertionError("unexpected fetch")) as fetch:
            result = entities.Comment.from_reddit_submission(raw)
            self.assertEqual("Music", result.parent_flair)
            self.assertEqual(12, result.parent_score)
            fetch.assert_not_called()

    def testMissingRequiredFieldFailsWithoutHiddenFetch(self):
        raw = submission(self.reddit)
        del raw.title
        with patch.object(Submission, "_fetch", side_effect=AssertionError("unexpected fetch")) as fetch:
            with self.assertRaises(KeyError):
                entities.Post.from_reddit_submission(raw)
            fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
