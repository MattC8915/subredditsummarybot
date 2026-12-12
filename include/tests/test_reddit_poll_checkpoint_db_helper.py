import unittest
from unittest.mock import Mock

from db.reddit_poll_checkpoint_db_helper import RedditPollCheckpointStore


class PollCheckpointValidationTest(unittest.TestCase):
    def testProfileFeedWithHyphensIsAValidCheckpointKey(self):
        self.assertEqual(("u_daydreamingprisoner-", "post"),
                         RedditPollCheckpointStore._key("U_daydreamingprisoner-", "post"))

    def testInvalidKeysAndTimestampsNeverReachDatabase(self):
        connection = Mock()
        store = RedditPollCheckpointStore(connection)
        for sub, kind in [("", "post"), ("foo+bar", "post"), (" test ", "comment"),
                          ("test", "top"), (None, "post"), ("80smusic.", "post"),
                          ("not-a-subreddit", "post"), ("u/name", "post")]:
            with self.subTest(sub=sub, kind=kind), self.assertRaises(ValueError):
                store.getCheckpoint(sub, kind)
        for timestamp in [0, -1, float("nan"), float("inf"), True]:
            with self.subTest(timestamp=timestamp), self.assertRaises(ValueError):
                store.advanceCheckpoint("test", "post", timestamp)
        connection.cursor.assert_not_called()


if __name__ == "__main__":
    unittest.main()
