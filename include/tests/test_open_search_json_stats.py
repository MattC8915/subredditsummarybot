import datetime
import unittest
from unittest.mock import Mock, patch

from opensearchpy import TransportError

from db import open_search


class OpenSearchJsonStatsTest(unittest.TestCase):
    def testSavePostsRetriesTransientFailuresButNotPermanentOnes(self):
        post = Mock(id="abc")
        post.to_json.return_value = {"id": "abc"}
        success = {"errors": False, "items": [{"index": {"_id": "abc", "status": 201}}]}
        for failure in [TransportError(429, "circuit_breaking_exception"),
                        {"errors": True, "items": [{"index": {"_id": "abc", "status": 429, "error": "busy"}}]}]:
            client = Mock()
            client.bulk.side_effect = [failure, success]
            with patch.object(open_search, "getClient", return_value=client), patch.object(open_search.time, "sleep"):
                self.assertEqual(success, open_search.savePosts([post], "posts2"))
            self.assertEqual(2, client.bulk.call_count)
            self.assertEqual(client.bulk.call_args_list[0], client.bulk.call_args_list[1])
        for status in [429, 400]:
            client = Mock()
            client.bulk.side_effect = TransportError(status, "failed")
            with patch.object(open_search, "getClient", return_value=client), patch.object(open_search.time, "sleep"):
                with self.assertRaises(TransportError):
                    open_search.savePosts([post], "posts2")
            self.assertEqual(3 if status == 429 else 1, client.bulk.call_count)

    def testFormatJsonStatsDocumentFlattensPayloadFields(self):
        date = datetime.datetime(2026, 6, 16, 9, 30, 1)
        value = {"type": "topPosts_day", "count": 12}

        document = open_search.formatJsonStatsDocument(
            date, "sub_requests", value, "askreddit")

        self.assertEqual("2026-06-16T09:30:01", document["date"])
        self.assertEqual("askreddit", document["identifier"])
        self.assertEqual("topPosts_day", document["type"])
        self.assertEqual(12, document["count"])
        self.assertEqual("sub_requests", document["stat"])
        self.assertNotIn("stat_category", document)
        self.assertNotIn("value", document)

    def testFormatJsonStatsDocumentDoesNotLetPayloadOverwriteReservedFields(self):
        value = {
            "identifier": "wrong",
            "stat_category": "wrong",
            "date": "wrong",
            "value": "wrong",
            "stat": "wrong",
            "type": "post"
        }

        document = open_search.formatJsonStatsDocument(
            datetime.datetime(2026, 6, 16), "sub_requests", value, "askreddit")

        self.assertEqual("2026-06-16T00:00:00", document["date"])
        self.assertEqual("askreddit", document["identifier"])
        self.assertEqual("sub_requests", document["stat"])
        self.assertEqual("post", document["type"])
        self.assertNotIn("stat_category", document)
        self.assertNotIn("value", document)

    def testFormatJsonStatsDocumentRenamesLegacyDedupeField(self):
        value = {
            "type": "post",
            "count": 9,
            "dedupe": "legacy-id",
            "multi": ["askreddit", "worldnews"]
        }

        document = open_search.formatJsonStatsDocument(
            datetime.datetime(2026, 6, 16), "sub_requests", value, "askreddit")

        self.assertEqual("legacy-id", document["request_id"])
        self.assertNotIn("dedupe", document)

    def testFormatJsonStatsDocumentKeepsExplicitRequestIdOverLegacyDedupe(self):
        value = {
            "request_id": "new-id",
            "dedupe": "legacy-id"
        }

        document = open_search.formatJsonStatsDocument(
            datetime.datetime(2026, 6, 16), "sub_requests", value, "askreddit")

        self.assertEqual("new-id", document["request_id"])
        self.assertNotIn("dedupe", document)

    def testFormatJsonStatsDocumentKeepsScalarPayloadAsValue(self):
        document = open_search.formatJsonStatsDocument(
            datetime.datetime(2026, 6, 16), "sub_requests", 3, "askreddit")

        self.assertEqual("2026-06-16T00:00:00", document["date"])
        self.assertEqual("askreddit", document["identifier"])
        self.assertEqual("sub_requests", document["stat"])
        self.assertEqual(3, document["value"])

    def testJsonStatsDocumentIdIsDeterministic(self):
        date = datetime.datetime(2026, 6, 16, 9, 30, 1)

        first = open_search.getJsonStatsDocumentId(date, "sub_requests", "askreddit")
        second = open_search.getJsonStatsDocumentId(date, "sub_requests", "askreddit")
        different = open_search.getJsonStatsDocumentId(date, "sub_requests", "worldnews")

        self.assertEqual(first, second)
        self.assertNotEqual(first, different)

    def testJsonStatsDocumentIdDistinguishesNullAndEmptyIdentifier(self):
        date = datetime.datetime(2026, 6, 16, 9, 30, 1)

        nullIdentifier = open_search.getJsonStatsDocumentId(date, "sub_requests", None)
        emptyIdentifier = open_search.getJsonStatsDocumentId(date, "sub_requests", "")

        self.assertNotEqual(nullIdentifier, emptyIdentifier)

    def testBuildJsonStatsBulkBodyUsesIndexOperationWithDeterministicId(self):
        date = datetime.datetime(2026, 6, 16, 9, 30, 1)
        stats = [{
            "date": date,
            "stat_category": "sub_requests",
            "value": {"type": "post", "count": 1},
            "identifier": "askreddit"
        }]

        firstBody = open_search.buildJsonStatsBulkBody(stats)
        secondBody = open_search.buildJsonStatsBulkBody(stats)

        self.assertEqual(firstBody[0]["index"]["_id"], secondBody[0]["index"]["_id"])
        self.assertEqual("json", firstBody[0]["index"]["_index"])

    @patch("db.open_search.getClient")
    def testSaveJsonStatsDocumentsRaisesOnBulkItemErrors(self, getClient):
        client = Mock()
        client.bulk.return_value = {
            "errors": True,
            "items": [
                {"index": {"_id": "1", "error": {"type": "mapper_parsing_exception"}}}
            ]
        }
        getClient.return_value = client

        stats = [{
            "date": datetime.datetime(2026, 6, 16),
            "stat_category": "sub_requests",
            "value": {"type": "post", "count": 1},
            "identifier": "askreddit"
        }]

        with self.assertRaises(RuntimeError):
            open_search.saveJsonStatsDocuments(stats)

    @patch("db.open_search.getClient")
    def testSaveJsonStatsDocumentsRetriesTransientBulkErrors(self, getClient):
        client = Mock()
        client.bulk.side_effect = [
            {
                "errors": True,
                "items": [
                    {"index": {"_id": "1", "status": 429, "error": {"type": "rejected_execution_exception"}}}
                ]
            },
            {"errors": False, "items": [{"index": {"_id": "1", "status": 201}}]}
        ]
        getClient.return_value = client

        stats = [{
            "date": datetime.datetime(2026, 6, 16),
            "stat_category": "sub_requests",
            "value": {"type": "post", "count": 1},
            "identifier": "askreddit"
        }]

        with patch("db.open_search.time.sleep"):
            open_search.saveJsonStatsDocuments(stats, maxRetries=1)

        self.assertEqual(2, client.bulk.call_count)

    @patch("db.open_search.getClient")
    def testSaveJsonStatsDocumentsRaisesAfterTransientBulkRetriesExhausted(self, getClient):
        client = Mock()
        client.bulk.return_value = {
            "errors": True,
            "items": [
                {"index": {"_id": "1", "status": 429, "error": {"type": "rejected_execution_exception"}}}
            ]
        }
        getClient.return_value = client

        stats = [{
            "date": datetime.datetime(2026, 6, 16),
            "stat_category": "sub_requests",
            "value": {"type": "post", "count": 1},
            "identifier": "askreddit"
        }]

        with patch("db.open_search.time.sleep"):
            with self.assertRaises(RuntimeError):
                open_search.saveJsonStatsDocuments(stats, maxRetries=1)

        self.assertEqual(2, client.bulk.call_count)

    @patch("db.open_search.getClient")
    def testSaveJsonStatsDocumentsDoesNotRetryMixedPermanentBulkErrors(self, getClient):
        client = Mock()
        client.bulk.return_value = {
            "errors": True,
            "items": [
                {"index": {"_id": "1", "status": 400, "error": {"type": "mapper_parsing_exception"}}},
                {"index": {"_id": "2", "status": 429, "error": {"type": "rejected_execution_exception"}}}
            ]
        }
        getClient.return_value = client

        stats = [{
            "date": datetime.datetime(2026, 6, 16),
            "stat_category": "sub_requests",
            "value": {"type": "post", "count": 1},
            "identifier": "askreddit"
        }]

        with self.assertRaises(RuntimeError):
            open_search.saveJsonStatsDocuments(stats, maxRetries=1)

        self.assertEqual(1, client.bulk.call_count)

    @patch("db.open_search.getClient")
    def testSaveJsonStatsDocumentsRetriesTransientTransportErrors(self, getClient):
        client = Mock()
        client.bulk.side_effect = [
            TransportError(503, "service_unavailable", "busy"),
            {"errors": False, "items": [{"index": {"_id": "1", "status": 201}}]}
        ]
        getClient.return_value = client

        stats = [{
            "date": datetime.datetime(2026, 6, 16),
            "stat_category": "sub_requests",
            "value": {"type": "post", "count": 1},
            "identifier": "askreddit"
        }]

        with patch("db.open_search.time.sleep"):
            open_search.saveJsonStatsDocuments(stats, maxRetries=1)

        self.assertEqual(2, client.bulk.call_count)

    @patch("db.open_search.getClient")
    def testSaveJsonStatsDocumentsDoesNotRetryNonTransientTransportErrors(self, getClient):
        client = Mock()
        client.bulk.side_effect = TransportError(400, "mapper_parsing_exception", "bad data")
        getClient.return_value = client

        stats = [{
            "date": datetime.datetime(2026, 6, 16),
            "stat_category": "sub_requests",
            "value": {"type": "post", "count": 1},
            "identifier": "askreddit"
        }]

        with self.assertRaises(TransportError):
            open_search.saveJsonStatsDocuments(stats)

        self.assertEqual(1, client.bulk.call_count)


if __name__ == "__main__":
    unittest.main()
