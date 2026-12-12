import datetime
import unittest
from unittest.mock import patch

from db import metric_stats


class MetricStatsTest(unittest.TestCase):
    @patch("db.open_search.saveJsonStatsDocuments")
    def testLogGetPostsWritesJsonStatsToOpenSearch(self, saveJsonStats):
        metric_stats.logGetPosts("topPosts_day", ["askreddit"], 4)

        self.assertEqual(1, saveJsonStats.call_count)
        stats = saveJsonStats.call_args[0][0]
        self.assertEqual(1, len(stats))
        self.assertIsInstance(stats[0]["date"], datetime.datetime)
        self.assertEqual("sub_requests", stats[0]["stat_category"])
        self.assertEqual("topPosts_day", stats[0]["value"]["type"])
        self.assertEqual(4, stats[0]["value"]["count"])
        self.assertNotIn("stat", stats[0]["value"])
        self.assertEqual("askreddit", stats[0]["identifier"])

    @patch("db.open_search.saveJsonStatsDocuments")
    def testLogGetPostsKeepsMultiSubredditMetadata(self, saveJsonStats):
        metric_stats.logGetPosts("post", ["askreddit", "worldnews"], 9)

        self.assertEqual(1, saveJsonStats.call_count)
        stats = saveJsonStats.call_args[0][0]
        self.assertEqual(2, len(stats))
        firstPayload = stats[0]["value"]
        secondPayload = stats[1]["value"]
        self.assertIsNot(firstPayload, secondPayload)
        self.assertEqual(["askreddit", "worldnews"], firstPayload["multi"])
        self.assertEqual(firstPayload["request_id"], secondPayload["request_id"])
        self.assertNotIn("dedupe", firstPayload)
        self.assertEqual("askreddit", stats[0]["identifier"])
        self.assertEqual("worldnews", stats[1]["identifier"])

    @patch("db.metric_stats.logMessage")
    @patch("db.open_search.saveJsonStatsDocuments")
    def testLogGetPostsReraisesOpenSearchFailures(self, saveJsonStats, logMessage):
        saveJsonStats.side_effect = RuntimeError("bulk failed")

        with self.assertRaises(RuntimeError):
            metric_stats.logGetPosts("post", ["askreddit"], 9)

        self.assertEqual(1, logMessage.call_count)


if __name__ == "__main__":
    unittest.main()
