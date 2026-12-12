import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from db import open_search
from util.Const import OS_POSTS_INDEX


class FakePost:
    def __init__(self, redditId, score):
        self.id = redditId
        self.score = score

    def to_json(self):
        return {"id": self.id, "score": self.score}


class OpenSearchScoreReloadTest(unittest.TestCase):
    @patch("db.open_search.getClient")
    @patch("db.open_search.convertPostSource")
    def testRealtimeMgetReturnsDocumentsVersionsAndMissingIds(self, convertSource, getClient):
        convertSource.side_effect = lambda source, index: SimpleNamespace(
            id=source["id"], score=source["score"]
        )
        client = Mock()
        client.mget.return_value = {
            "docs": [
                {
                    "_id": "found",
                    "found": True,
                    "_seq_no": 7,
                    "_primary_term": 3,
                    "_source": {"id": "found", "score": 42},
                },
                {"_id": "missing", "found": False},
            ]
        }
        getClient.return_value = client

        result = open_search.getOsPostsByIdRealtime(
            ["t3_found", "t3_missing"], OS_POSTS_INDEX, requestTimeout=4
        )

        self.assertEqual(["found"], list(result["documents"]))
        self.assertEqual(42, result["documents"]["found"]["object"].score)
        self.assertEqual(7, result["documents"]["found"]["_seq_no"])
        self.assertEqual(3, result["documents"]["found"]["_primary_term"])
        self.assertEqual(["missing"], result["missingIds"])
        client.mget.assert_called_once_with(
            index=OS_POSTS_INDEX,
            body={"ids": ["found", "missing"]},
            realtime=True,
            request_timeout=4,
        )

    @patch("db.open_search.getClient")
    def testRealtimeMgetRejectsMissingConcurrencyMetadata(self, getClient):
        client = Mock()
        client.mget.return_value = {
            "docs": [{"_id": "found", "found": True, "_source": {"id": "found"}}]
        }
        getClient.return_value = client

        with self.assertRaisesRegex(RuntimeError, "concurrency metadata"):
            open_search.getOsPostsByIdRealtime(["found"], OS_POSTS_INDEX)

    @patch("db.open_search.getClient")
    def testConditionalPersistenceUsesIndexAndCreateActions(self, getClient):
        client = Mock()
        client.bulk.return_value = {
            "items": [
                {"index": {"_id": "existing", "status": 200}},
                {"create": {"_id": "missing", "status": 409}},
            ]
        }
        getClient.return_value = client
        posts = [FakePost("existing", 10), FakePost("missing", 20)]
        baselines = {
            "existing": {"_seq_no": 5, "_primary_term": 2},
            "missing": None,
        }

        result = open_search.savePostsConditionally(
            posts, OS_POSTS_INDEX, baselines, requestTimeout=7
        )

        self.assertEqual([
            {"id": "existing", "outcome": "persisted", "status": 200},
            {"id": "missing", "outcome": "versionConflict", "status": 409},
        ], result)
        client.bulk.assert_called_once_with(
            body=[
                {"index": {
                    "_index": OS_POSTS_INDEX,
                    "_id": "existing",
                    "if_seq_no": 5,
                    "if_primary_term": 2,
                }},
                {"id": "existing", "score": 10},
                {"create": {"_index": OS_POSTS_INDEX, "_id": "missing"}},
                {"id": "missing", "score": 20},
            ],
            refresh=False,
            request_timeout=7,
        )

    @patch("db.open_search.getClient")
    def testConditionalPersistenceReportsMixedAndUncertainResults(self, getClient):
        client = Mock()
        client.bulk.return_value = {
            "items": [
                {"index": {"_id": "saved", "status": 201}},
                {"index": {"_id": "failed", "status": 503, "error": {"type": "busy"}}},
            ]
        }
        getClient.return_value = client
        posts = [FakePost("saved", 1), FakePost("failed", 2)]
        baselines = {
            "saved": {"_seq_no": 1, "_primary_term": 1},
            "failed": {"_seq_no": 2, "_primary_term": 1},
        }

        result = open_search.savePostsConditionally(posts, OS_POSTS_INDEX, baselines)

        self.assertEqual("persisted", result[0]["outcome"])
        self.assertEqual({"id": "failed", "outcome": "failed", "status": 503,
                          "error": {"type": "busy"}}, result[1])

        client.bulk.side_effect = TimeoutError("unknown write state")
        uncertain = open_search.savePostsConditionally(posts, OS_POSTS_INDEX, baselines)
        self.assertEqual([
            {"id": "saved", "outcome": "uncertain", "error": "TimeoutError"},
            {"id": "failed", "outcome": "uncertain", "error": "TimeoutError"},
        ], uncertain)
        self.assertEqual(2, client.bulk.call_count)

    @patch("db.open_search.getClient")
    def testConditionalPersistenceTreatsMalformedResponseAsUncertain(self, getClient):
        client = Mock()
        client.bulk.return_value = {"items": []}
        getClient.return_value = client

        result = open_search.savePostsConditionally(
            [FakePost("one", 1)],
            OS_POSTS_INDEX,
            {"one": {"_seq_no": 1, "_primary_term": 1}},
        )

        self.assertEqual([
            {"id": "one", "outcome": "uncertain", "error": "malformedResponse"}
        ], result)

    @patch("db.open_search.getClient")
    def testConditionalPersistenceClampsRequestTimeout(self, getClient):
        client = Mock()
        client.bulk.return_value = {
            "items": [{"index": {"_id": "one", "status": 200}}]
        }
        getClient.return_value = client

        open_search.savePostsConditionally(
            [FakePost("one", 1)],
            OS_POSTS_INDEX,
            {"one": {"_seq_no": 1, "_primary_term": 1}},
            requestTimeout=60,
        )

        self.assertEqual(20, client.bulk.call_args.kwargs["request_timeout"])


if __name__ == "__main__":
    unittest.main()
