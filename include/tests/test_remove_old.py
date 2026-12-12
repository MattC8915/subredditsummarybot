import datetime
import importlib
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch


class FakeOpenSearchGateway:
    def __init__(self, candidatesByIndex=None, deleteResultsByIndex=None):
        self.candidatesByIndex = candidatesByIndex or {}
        self.deleteResultsByIndex = deleteResultsByIndex or {}
        self.deleted = []
        self.preflightModes = []
        self.closed = False
        self.moreWorkMayRemain = {}
        self.startAfters = []

    def preflight(self, mode, cutoff):
        self.preflightModes.append((mode, cutoff))
        return {}

    def findReferenceEvidence(self, index, referenceIds, documentRange, limit,
                              timeoutSeconds=None):
        if not referenceIds:
            return []
        createdDate = documentRange.get("lte")
        return [{"_id": referenceIds[0], "sort": [createdDate, referenceIds[0]]}]

    def iterateCandidateBatches(self, index, cutoff, batchSize, maxCandidates, deadline,
                                startAfter=None, stratified=False):
        self.startAfters.append((index, startAfter))
        candidates = self.candidatesByIndex.get(index, [])
        for offset in range(0, min(len(candidates), maxCandidates), batchSize):
            yield candidates[offset:offset + batchSize]
        self.moreWorkMayRemain[index] = len(candidates) > maxCandidates

    def deleteCandidates(self, index, candidates, deadline=None):
        self.deleted.append((index, [candidate["_id"] for candidate in candidates]))
        return self.deleteResultsByIndex.get(
            index,
            [{"outcome": "deleted", "id": candidate["_id"]} for candidate in candidates],
        )

    def close(self):
        self.closed = True


class FakeProtectionStore:
    def __init__(self, protectedByColumn=None, runLock=True, failure=None):
        self.protectedByColumn = protectedByColumn or {}
        self.runLock = runLock
        self.failure = failure
        self.closed = False
        self.batchCalls = []
        self.evidenceIds = set()

    def acquireRunLock(self):
        return self.runLock

    def runProtectedBatch(self, idColumn, ids, callback, timeoutMs=None):
        self.batchCalls.append((idColumn, list(ids)))
        if self.failure:
            raise self.failure
        protected = set(ids).intersection(
            self.protectedByColumn.get(idColumn, set()).union(self.evidenceIds)
        )
        return callback(protected)

    def getReferenceSampleIds(self, idColumn, lowerRoundupDate, upperRoundupDate, limit,
                              timeoutMs=None):
        redditId = f"evidence-{idColumn}-{upperRoundupDate.isoformat()}"
        self.evidenceIds.add(redditId)
        return [redditId]

    def close(self):
        self.closed = True


class FakeCursorStore:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.saved = []
        self.cleared = []

    def get(self, index):
        return self.values.get(index)

    def save(self, index, sortValues):
        self.values[index] = sortValues
        self.saved.append((index, sortValues))

    def clear(self, index):
        self.values.pop(index, None)
        self.cleared.append(index)


def candidate(redditId, createdDate="2026-07-01T00:00:00", seqNo=1, primaryTerm=1,
              subreddit="not-protected"):
    return {
        "_id": redditId,
        "_seq_no": seqNo,
        "_primary_term": primaryTerm,
        "subreddit": subreddit,
        "sort": [createdDate],
    }


class RemoveOldTest(unittest.TestCase):
    def setUp(self):
        sys.modules.pop("top_level_commands.remove_old", None)
        self.removeOld = importlib.import_module("top_level_commands.remove_old")
        self.now = datetime.datetime(2026, 8, 27, 16, 0, tzinfo=datetime.timezone.utc)
        self.sampleKey = b"test-sample-hash-key-32-bytes-minimum"

    def testAbsentModeIsInactiveWithoutConstructingClients(self):
        output = []

        status = self.removeOld.main(env={}, output=output.append)

        self.assertEqual(0, status)
        summary = json.loads(output[-1])
        self.assertEqual("inactive", summary["mode"])
        self.assertEqual("inactive", summary["status"])

    def testMalformedModeFailsBeforeConstructingClients(self):
        output = []

        status = self.removeOld.main(
            env={self.removeOld.MODE_ENV: "yes-delete"},
            output=output.append,
        )

        self.assertNotEqual(0, status)
        self.assertEqual("invalidMode", json.loads(output[-1])["status"])

    def testDeleteDoesNotRequireWriterFleetAttestation(self):
        output = []
        revision = "a" * 40
        env = {
            self.removeOld.MODE_ENV: "delete",
            "GIT_COMMIT": revision,
            "SUMMARYBOT_CLEANUP_SAMPLE_HASH_KEY": "k" * 32,
        }
        trustedTarget = {
            "environment": "production",
            "postgres": {"host": "pg", "port": 5432, "database": "summarybot"},
            "opensearch": {"host": "os", "port": 443, "clusterUuid": "uuid"},
        }

        with patch.object(self.removeOld, "loadTrustedTarget", side_effect=AssertionError("Unused target")), \
                patch.object(self.removeOld, "createOpenSearchGateway", return_value=FakeOpenSearchGateway()) as createGateway, \
                patch("db.roundup_cleanup_db_helper.createProtectionStore", return_value=FakeProtectionStore()), \
                patch.object(self.removeOld, "CleanupCursorStore", return_value=FakeCursorStore()):
            status = self.removeOld.main(env=env, output=output.append)

        self.assertEqual(0, status)
        self.assertNotIn("writerRevision", json.loads(output[-1]))
        createGateway.assert_called_once_with("delete", env)

    def testDryRunBuildsTargetFromExistingEnvironmentWhenFileIsAbsent(self):
        target = self.removeOld.loadTrustedTarget(
            "dry-run",
            {
                "RRDB_HOST": "postgres.example.com",
                "RRDB_PORT": "5432",
                "RRDB_NAME": "summarybot",
                "OS_HOST": "search.example.com",
                "OS_PORT": "443",
            },
            path="/definitely/missing/removeold-target.json",
        )

        self.assertEqual("production-existing-env", target["environment"])
        self.assertEqual("summarybot", target["postgres"]["database"])
        self.assertEqual("search.example.com", target["opensearch"]["host"])
        self.assertIsNone(target["opensearch"]["clusterUuid"])

    def testDryRunProtectsExactIdsAndNeverDeletes(self):
        osGateway = FakeOpenSearchGateway({
            "posts2": [candidate("post-protected"), candidate("post-eligible")],
            "comments2": [candidate("comment-protected"), candidate("comment-eligible")],
        })
        protectionStore = FakeProtectionStore({
            "post_id": {"post-protected"},
            "comment_id": {"comment-protected"},
        })

        summary = self.removeOld.runCleanup(
            "dry-run",
            osGateway,
            protectionStore,
            now=self.now,
            batchSize=10,
            maxCandidates=100,
            maxSeconds=60,
            sampleHashKey=self.sampleKey,
        )

        self.assertEqual("success", summary["status"])
        self.assertEqual(self.now - datetime.timedelta(days=30), summary["cutoff"])
        self.assertEqual([], osGateway.deleted)
        self.assertEqual(2, summary["indices"]["posts2"]["oldCandidates"])
        self.assertEqual(1, summary["indices"]["posts2"]["protected"])
        self.assertEqual(1, summary["indices"]["posts2"]["eligible"])
        self.assertEqual(1, summary["indices"]["posts2"]["dryRunEligible"])
        self.assertEqual(0, summary["indices"]["posts2"]["attempted"])
        self.assertEqual(
            1,
            summary["protectedEvidence"]["posts2"]["strata"]["oldest"]["protected"],
        )
        self.assertEqual(
            [("post_id", ["post-protected", "post-eligible"]),
             ("comment_id", ["comment-protected", "comment-eligible"])],
            protectionStore.batchCalls[-2:],
        )

    def testProtectedMusicSubredditsProtectPostsButNotComments(self):
        osGateway = FakeOpenSearchGateway({
            "posts2": [
                candidate("hiphop-post", subreddit="hiphopheads"),
                candidate("pop-post", subreddit="popheads"),
                candidate("indie-post", subreddit="indieheads"),
                candidate("other-post", subreddit="blackmetal"),
            ],
            "comments2": [candidate("hiphop-comment", subreddit="hiphopheads")],
        })

        summary = self.removeOld.runCleanup(
            "dry-run", osGateway, FakeProtectionStore(), now=self.now,
            batchSize=10, maxCandidates=100, maxSeconds=60,
            sampleHashKey=self.sampleKey,
        )

        posts = summary["indices"]["posts2"]
        comments = summary["indices"]["comments2"]
        self.assertEqual(3, posts["protected"])
        self.assertEqual(0, posts["roundupProtected"])
        self.assertEqual(3, posts["subredditProtected"])
        self.assertEqual(1, posts["eligible"])
        self.assertEqual(
            posts["oldCandidates"],
            posts["protected"] + posts["eligible"] + posts["unclassified"],
        )
        self.assertEqual(
            posts["protected"],
            posts["roundupProtected"] + posts["subredditProtected"]
            - posts["protectionOverlap"],
        )
        self.assertEqual(0, comments["protected"])
        self.assertEqual(1, comments["eligible"])
        self.assertEqual(
            comments["oldCandidates"],
            comments["protected"] + comments["eligible"] + comments["unclassified"],
        )

    def testProtectionCountersReportRoundupAndSubredditOverlap(self):
        osGateway = FakeOpenSearchGateway({
            "posts2": [candidate("both", subreddit="hiphopheads")],
        })
        protectionStore = FakeProtectionStore({"post_id": {"both"}})

        summary = self.removeOld.runCleanup(
            "dry-run", osGateway, protectionStore, now=self.now,
            batchSize=10, maxCandidates=100, maxSeconds=60,
            sampleHashKey=self.sampleKey,
        )

        posts = summary["indices"]["posts2"]
        self.assertEqual(1, posts["protected"])
        self.assertEqual(1, posts["roundupProtected"])
        self.assertEqual(1, posts["subredditProtected"])
        self.assertEqual(1, posts["protectionOverlap"])
        self.assertEqual(
            posts["oldCandidates"],
            posts["protected"] + posts["eligible"] + posts["unclassified"],
        )
        self.assertEqual(
            posts["protected"],
            posts["roundupProtected"] + posts["subredditProtected"]
            - posts["protectionOverlap"],
        )

    def testDeleteNeverAttemptsProtectedMusicPosts(self):
        osGateway = FakeOpenSearchGateway({
            "posts2": [
                candidate("hiphop-post", subreddit="hiphopheads"),
                candidate("other-post", subreddit="blackmetal"),
            ],
        })

        summary = self.removeOld.runCleanup(
            "delete", osGateway, FakeProtectionStore(), now=self.now,
            batchSize=10, maxCandidates=100, maxSeconds=60,
            sampleHashKey=self.sampleKey,
        )

        self.assertEqual(1, summary["indices"]["posts2"]["subredditProtected"])
        self.assertEqual(1, summary["indices"]["posts2"]["attempted"])
        self.assertEqual([("posts2", ["other-post"])], osGateway.deleted)

    def testDryRunFailsWhenAnIndexHasNoProtectedEvidence(self):
        class EmptyEvidenceGateway(FakeOpenSearchGateway):
            def findReferenceEvidence(self, *args, **kwargs):
                return []

        summary = self.removeOld.runCleanup(
            "dry-run", EmptyEvidenceGateway(), FakeProtectionStore(), now=self.now,
            batchSize=10, maxCandidates=100, maxSeconds=60,
            sampleHashKey=self.sampleKey,
        )

        self.assertEqual("failed", summary["status"])
        self.assertIn("Protected dry-run evidence was unavailable", summary["error"])
        self.assertEqual(
            0,
            summary["protectedEvidence"]["comments2"]["strata"]["recentEligible"]["protected"],
        )

    def testDeleteClassifiesEveryBulkItem(self):
        osGateway = FakeOpenSearchGateway(
            {"posts2": [candidate("deleted"), candidate("missing"), candidate("changed"), candidate("failed")]},
            {"posts2": [
                {"outcome": "deleted", "id": "deleted"},
                {"outcome": "alreadyMissing", "id": "missing"},
                {"outcome": "changedDeferred", "id": "changed"},
                {"outcome": "failed", "id": "failed", "status": 500},
            ]},
        )
        protectionStore = FakeProtectionStore()

        summary = self.removeOld.runCleanup(
            "delete",
            osGateway,
            protectionStore,
            now=self.now,
            batchSize=10,
            maxCandidates=100,
            maxSeconds=60,
            sampleHashKey=self.sampleKey,
        )

        postSummary = summary["indices"]["posts2"]
        self.assertEqual("failed", summary["status"])
        self.assertEqual(4, postSummary["eligible"])
        self.assertEqual(4, postSummary["attempted"])
        self.assertEqual(1, postSummary["deleted"])
        self.assertEqual(1, postSummary["alreadyMissing"])
        self.assertEqual(1, postSummary["changedDeferred"])
        self.assertEqual(1, postSummary["failed"])
        self.assertTrue(postSummary["moreWorkMayRemain"])
        self.assertIn("durationSeconds", summary)

    def testDatabaseFailureFailsClosedAndClosesResources(self):
        osGateway = FakeOpenSearchGateway({"posts2": [candidate("post-eligible")]})
        protectionStore = FakeProtectionStore(failure=RuntimeError("database unavailable"))

        summary = self.removeOld.runCleanup(
            "delete",
            osGateway,
            protectionStore,
            now=self.now,
            batchSize=10,
            maxCandidates=100,
            maxSeconds=60,
            sampleHashKey=self.sampleKey,
        )

        self.assertEqual("failed", summary["status"])
        self.assertIn("database unavailable", summary["error"])
        self.assertEqual(1, summary["indices"]["posts2"]["unclassified"])
        self.assertEqual([], osGateway.deleted)
        self.assertTrue(osGateway.closed)
        self.assertTrue(protectionStore.closed)

    def testOverlappingRunFailsWithoutOpenSearchWork(self):
        osGateway = FakeOpenSearchGateway({"posts2": [candidate("post-eligible")]})
        protectionStore = FakeProtectionStore(runLock=False)

        summary = self.removeOld.runCleanup(
            "dry-run",
            osGateway,
            protectionStore,
            now=self.now,
            batchSize=10,
            maxCandidates=100,
            maxSeconds=60,
            sampleHashKey=self.sampleKey,
        )

        self.assertEqual("overlapSkipped", summary["status"])
        self.assertNotEqual(0, self.removeOld.getExitCode(summary))
        self.assertEqual([], osGateway.preflightModes)
        self.assertEqual([], osGateway.deleted)

    def testCandidateLimitMarksPartialProgress(self):
        osGateway = FakeOpenSearchGateway({
            "posts2": [candidate("p1"), candidate("p2"), candidate("p3")],
        })
        protectionStore = FakeProtectionStore()

        summary = self.removeOld.runCleanup(
            "dry-run",
            osGateway,
            protectionStore,
            now=self.now,
            batchSize=1,
            maxCandidates=2,
            maxSeconds=60,
            sampleHashKey=self.sampleKey,
        )

        self.assertEqual("partialProgress", summary["status"])
        self.assertTrue(summary["indices"]["posts2"]["moreWorkMayRemain"])

    def testCursorAdvancesAcrossBoundedRunsAndClearsAfterCycle(self):
        cursorStore = FakeCursorStore({"posts2": ["2026-06-01"]})
        osGateway = FakeOpenSearchGateway({"posts2": [candidate("p1"), candidate("p2")]})

        summary = self.removeOld.runCleanup(
            "delete", osGateway, FakeProtectionStore(), now=self.now,
            batchSize=1, maxCandidates=1, maxSeconds=60,
            sampleHashKey=self.sampleKey, cursorStore=cursorStore,
        )

        self.assertEqual("partialProgress", summary["status"])
        self.assertEqual(("posts2", ["2026-06-01"]), osGateway.startAfters[0])
        self.assertEqual(("posts2", candidate("p1")["sort"]), cursorStore.saved[0])
        self.assertNotIn("posts2", cursorStore.cleared)

    def testPartialDeleteCountersRemainAvailableWhenLaterBatchFails(self):
        class FailingGateway(FakeOpenSearchGateway):
            def iterateCandidateBatches(self, *args, **kwargs):
                yield [candidate("deleted")]
                raise RuntimeError("later search failed")

        summary = self.removeOld.runCleanup(
            "delete", FailingGateway(), FakeProtectionStore(), now=self.now,
            batchSize=1, maxCandidates=2, maxSeconds=60,
            sampleHashKey=self.sampleKey,
        )

        self.assertEqual("failed", summary["status"])
        self.assertEqual(1, summary["indices"]["posts2"]["deleted"])
        self.assertIn("later search failed", summary["error"])

    def testUnexpectedDeleteResultIsExplicitlyUnclassified(self):
        osGateway = FakeOpenSearchGateway(
            {"posts2": [candidate("p1")]},
            {"posts2": [{"outcome": "mystery", "id": "p1"}]},
        )

        summary = self.removeOld.runCleanup(
            "delete", osGateway, FakeProtectionStore(), now=self.now,
            batchSize=10, maxCandidates=10, maxSeconds=60,
            sampleHashKey=self.sampleKey,
        )

        self.assertEqual("failed", summary["status"])
        self.assertEqual(1, summary["indices"]["posts2"]["deleteUnclassified"])
        self.assertEqual(0, summary["indices"]["posts2"]["deleted"])

    def testCursorStoreRejectsCorruptionAndWritesPrivateState(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "cursor.json")
            with open(path, "w") as cursorFile:
                cursorFile.write("not-json")
            with self.assertRaises(ValueError):
                self.removeOld.CleanupCursorStore(path)

            os.unlink(path)
            store = self.removeOld.CleanupCursorStore(path)
            store.save("posts2", ["2026-07-01T00:00:00"])

            self.assertEqual(0o600, os.stat(path).st_mode & 0o777)
            self.assertEqual(
                ["2026-07-01T00:00:00"],
                self.removeOld.CleanupCursorStore(path).get("posts2"),
            )


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def perform_request(self, **kwargs):
        self.requests.append(kwargs)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeIndices:
    def exists(self, index):
        return True

    def get(self, index):
        return {index: {}}

    def get_mapping(self, index):
        return {index: {"mappings": {"properties": {
            "created_date": {"type": "date"},
            "id": {"type": "keyword"},
            "subreddit": {"type": "keyword"},
        }}}}

    def get_settings(self, index, include_defaults, flat_settings):
        return {index: {"settings": {
            "index.blocks.write": "false",
            "index.blocks.read_only": "false",
            "index.blocks.read_only_allow_delete": "false",
        }}}

    def stats(self, index, metric):
        return {"indices": {index: {"total": {
            "docs": {"count": 100},
            "store": {"size_in_bytes": 2048},
        }}}}


class FakeCluster:
    def health(self, index):
        return {"status": "green"}


class FakeClient:
    def __init__(self, transportResponses=None, searchResponses=None, bulkResponses=None,
                 countResponses=None):
        self.transport = FakeTransport(transportResponses or [])
        self.indices = FakeIndices()
        self.cluster = FakeCluster()
        self.searchResponses = list(searchResponses or [])
        self.bulkResponses = list(bulkResponses or [])
        self.countResponses = list(countResponses or [])
        self.countRequests = []
        self.searchBodies = []
        self.searchRequests = []
        self.bulkBodies = []
        self.closed = False

    def count(self, index, body):
        self.countRequests.append({"index": index, "body": body})
        if self.countResponses:
            response = self.countResponses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response
        return {"count": 12}

    def info(self):
        return {"cluster_uuid": "cluster-uuid"}

    def search(self, **kwargs):
        self.searchBodies.append(kwargs["body"])
        self.searchRequests.append(kwargs)
        response = self.searchResponses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def bulk(self, **kwargs):
        self.bulkBodies.append(kwargs["body"])
        response = self.bulkResponses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def close(self):
        self.closed = True


class OpenSearchCleanupGatewayTest(unittest.TestCase):
    def setUp(self):
        self.removeOld = importlib.import_module("top_level_commands.remove_old")
        self.cutoff = datetime.datetime(2026, 7, 28, 16, 0, tzinfo=datetime.timezone.utc)

    def testCandidateQueryUsesInclusiveCutoffAndAlwaysClosesPit(self):
        hit = {
            "_id": "old",
            "_seq_no": 4,
            "_primary_term": 2,
            "fields": {"subreddit": ["HipHopHeads"]},
            "sort": ["2026-07-01T00:00:00"],
        }
        client = FakeClient(
            transportResponses=[{"pit_id": "pit-1"}, {"pits": [{"successful": True}]}],
            searchResponses=[{"hits": {"hits": [hit]}}],
        )
        gateway = self.removeOld.OpenSearchCleanupGateway(client)
        gateway.sortFields["posts2"] = "id"

        batches = list(gateway.iterateCandidateBatches(
            "posts2", self.cutoff, 10, 100, time.monotonic() + 30
        ))

        self.assertEqual([[{
            "_id": "old",
            "_seq_no": 4,
            "_primary_term": 2,
            "subreddit": "hiphopheads",
            "sort": ["2026-07-01T00:00:00"],
        }]], batches)
        query = client.searchBodies[0]["query"]["bool"]
        rangeFilter = query["filter"][0]["range"]["created_date"]
        self.assertEqual(self.cutoff.isoformat(), rangeFilter["lte"])
        self.assertEqual(
            [{"terms": {"subreddit": ["hiphopheads", "indieheads", "popheads"]}}],
            query["must_not"],
        )
        self.assertIn("seq_no_primary_term", client.searchBodies[0])
        self.assertEqual(["subreddit"], client.searchBodies[0]["fields"])
        self.assertEqual("DELETE", client.transport.requests[-1]["method"])
        self.assertEqual(set(), gateway.openPitIds)

    def testCandidateWithoutSingleSubredditValueFailsClosedAndClosesPit(self):
        baseHit = {
            "_id": "old",
            "_seq_no": 4,
            "_primary_term": 2,
            "sort": ["2026-07-01T00:00:00"],
        }
        cases = [
            ("missing", {}),
            ("scalar", {"fields": {"subreddit": "hiphopheads"}}),
            ("empty list", {"fields": {"subreddit": []}}),
            ("whitespace-only", {"fields": {"subreddit": ["   "]}}),
            ("multi-valued", {"fields": {"subreddit": ["hiphopheads", "popheads"]}}),
            ("non-string", {"fields": {"subreddit": [42]}}),
        ]

        for caseName, overrides in cases:
            with self.subTest(caseName=caseName):
                hit = dict(baseHit)
                hit.update(overrides)
                client = FakeClient(
                    transportResponses=[
                        {"pit_id": "pit-1"}, {"pits": [{"successful": True}]}
                    ],
                    searchResponses=[{"hits": {"hits": [hit]}}],
                )
                gateway = self.removeOld.OpenSearchCleanupGateway(client)
                gateway.sortFields["posts2"] = "id"

                with self.assertRaisesRegex(RuntimeError, "single subreddit value"):
                    list(gateway.iterateCandidateBatches(
                        "posts2", self.cutoff, 10, 100, time.monotonic() + 30
                    ))

                self.assertEqual("DELETE", client.transport.requests[-1]["method"])
                self.assertEqual(set(), gateway.openPitIds)

    def testDryRunQueriesOldMiddleAndRecentAgeStrata(self):
        client = FakeClient(
            transportResponses=[{"pit_id": "pit-1"}, {"pits": [{"successful": True}]}],
            searchResponses=[
                {"hits": {"hits": []}},
                {"hits": {"hits": []}},
                {"hits": {"hits": []}},
            ],
        )
        gateway = self.removeOld.OpenSearchCleanupGateway(client)
        gateway.sortFields["posts2"] = "id"

        list(gateway.iterateCandidateBatches(
            "posts2", self.cutoff, 10, 30, time.monotonic() + 30,
            stratified=True,
        ))

        ranges = [
            body["query"]["bool"]["filter"][0]["range"]["created_date"]
            for body in client.searchBodies
        ]
        self.assertEqual(3, len(ranges))
        self.assertEqual({"lte"}, set(ranges[0]))
        self.assertEqual({"gt", "lte"}, set(ranges[1]))
        self.assertEqual({"gt", "lte"}, set(ranges[2]))
        self.assertLess(ranges[0]["lte"], ranges[1]["lte"])
        self.assertLess(ranges[1]["lte"], ranges[2]["lte"])

    def testCommentCandidateQueryDoesNotExcludeProtectedPostSubreddits(self):
        client = FakeClient(
            transportResponses=[{"pit_id": "pit-1"}, {"pits": [{"successful": True}]}],
            searchResponses=[{"hits": {"hits": []}}],
        )
        gateway = self.removeOld.OpenSearchCleanupGateway(client)
        gateway.sortFields["comments2"] = "id"

        list(gateway.iterateCandidateBatches(
            "comments2", self.cutoff, 10, 100, time.monotonic() + 30
        ))

        self.assertEqual(
            {"range": {"created_date": {"lte": self.cutoff.isoformat()}}},
            client.searchBodies[0]["query"],
        )

    def testReferenceEvidenceQueryUsesExactIdsRangeLimitAndStableSort(self):
        hit = {
            "_id": "protected-1",
            "sort": ["2025-01-01T00:00:00", "protected-1"],
        }
        client = FakeClient(searchResponses=[{"hits": {"hits": [hit]}}])
        gateway = self.removeOld.OpenSearchCleanupGateway(client)
        gateway.sortFields["posts2"] = "id"
        documentRange = {"gt": "2024-01-01T00:00:00", "lte": "2025-01-01T00:00:00"}

        result = gateway.findReferenceEvidence(
            "posts2", ["protected-1", "protected-2"], documentRange, 10,
            timeoutSeconds=3,
        )

        self.assertEqual([hit], result)
        request = client.searchBodies[0]
        self.assertEqual(2, request["size"])
        self.assertEqual(
            ["protected-1", "protected-2"],
            request["query"]["bool"]["filter"][0]["ids"]["values"],
        )
        self.assertEqual(
            documentRange,
            request["query"]["bool"]["filter"][1]["range"]["created_date"],
        )
        self.assertEqual([{"created_date": {"order": "asc"}}], request["sort"])

    def testReferenceEvidenceRejectsMalformedStableSort(self):
        client = FakeClient(searchResponses=[{"hits": {"hits": [{
            "_id": "protected-1", "sort": [],
        }]}}])
        gateway = self.removeOld.OpenSearchCleanupGateway(client)
        gateway.sortFields["posts2"] = "id"

        with self.assertRaises(RuntimeError):
            gateway.findReferenceEvidence(
                "posts2", ["protected-1"], {"lte": self.cutoff.isoformat()}, 10
            )

    def testSearchFailureStillClosesPit(self):
        client = FakeClient(
            transportResponses=[{"pit_id": "pit-1"}, {"pits": [{"successful": True}]}],
            searchResponses=[RuntimeError("search unavailable")],
        )
        gateway = self.removeOld.OpenSearchCleanupGateway(client)
        gateway.sortFields["comments2"] = "id"

        with self.assertRaises(RuntimeError):
            list(gateway.iterateCandidateBatches(
                "comments2", self.cutoff, 10, 100, time.monotonic() + 30
            ))

        self.assertEqual("DELETE", client.transport.requests[-1]["method"])
        self.assertEqual(set(), gateway.openPitIds)

    def testCandidateSearchClampsRequestTimeoutToRemainingBudget(self):
        client = FakeClient(
            transportResponses=[{"pit_id": "pit-1"}, {"pits": [{"successful": True}]}],
            searchResponses=[{"hits": {"hits": []}}],
        )
        gateway = self.removeOld.OpenSearchCleanupGateway(client, requestTimeout=20)
        gateway.sortFields["posts2"] = "id"

        list(gateway.iterateCandidateBatches(
            "posts2", self.cutoff, 10, 100, time.monotonic() + 1
        ))

        self.assertLessEqual(client.searchRequests[0]["request_timeout"], 1)

    def testBulkRetriesOnlyTransientItemsAndKeepsOrderIndependentResults(self):
        client = FakeClient(bulkResponses=[
            {"items": [
                {"delete": {"status": 200}},
                {"delete": {"status": 429}},
                {"delete": {"status": 409}},
            ]},
            {"items": [{"delete": {"status": 404, "result": "not_found"}}]},
        ])
        gateway = self.removeOld.OpenSearchCleanupGateway(client, maxRetries=2, sleep=lambda seconds: None)
        candidates = [candidate("deleted"), candidate("retry"), candidate("changed")]

        results = gateway.deleteCandidates("posts2", candidates)

        outcomes = {result["id"]: result["outcome"] for result in results}
        self.assertEqual("deleted", outcomes["deleted"])
        self.assertEqual("alreadyMissing", outcomes["retry"])
        self.assertEqual("changedDeferred", outcomes["changed"])
        self.assertEqual(3, len(client.bulkBodies[0]))
        self.assertEqual(1, len(client.bulkBodies[1]))
        self.assertEqual("retry", client.bulkBodies[1][0]["delete"]["_id"])

    def testDryRunFactoryUsesOnlyReadCredentialAndVerifiedTls(self):
        with tempfile.NamedTemporaryFile() as caFile:
            env = {
                "SUMMARYBOT_CLEANUP_OS_HOST": "search.example.com",
                "SUMMARYBOT_CLEANUP_OS_PORT": "443",
                "SUMMARYBOT_CLEANUP_OS_CA_CERT": caFile.name,
                "SUMMARYBOT_CLEANUP_OS_READ_USER": "cleanup_reader",
                "SUMMARYBOT_CLEANUP_OS_READ_PASSWORD": "read-secret",
            }
            with patch("opensearchpy.OpenSearch") as constructor:
                constructor.return_value = Mock()

                self.removeOld.createOpenSearchGateway("dry-run", env, {
                    "host": "search.example.com", "port": 443,
                    "clusterUuid": "cluster-uuid",
                })

        kwargs = constructor.call_args.kwargs
        self.assertEqual(("cleanup_reader", "read-secret"), kwargs["http_auth"])
        self.assertTrue(kwargs["verify_certs"])
        self.assertEqual("search.example.com", kwargs["ssl_assert_hostname"])
        self.assertEqual(0, kwargs["max_retries"])

    def testDryRunFactoryCanUseExistingOpenSearchEnvironment(self):
        with tempfile.NamedTemporaryFile() as caFile:
            env = {
                "OS_HOST": "search.example.com",
                "OS_PORT": "443",
                "OS_USER": "summarybot_worker",
                "OS_PASSWORD": "existing-secret",
                "SUMMARYBOT_CLEANUP_OS_CA_CERT": caFile.name,
            }
            with patch("opensearchpy.OpenSearch") as constructor:
                constructor.return_value = Mock()

                gateway = self.removeOld.createOpenSearchGateway("dry-run", env, {
                    "host": "search.example.com", "port": 443,
                    "clusterUuid": None,
                })

        self.assertEqual(
            ("summarybot_worker", "existing-secret"), constructor.call_args.kwargs["http_auth"]
        )
        self.assertIsNone(gateway.expectedClusterUuid)

    def testDeleteFactoryDoesNotFallBackToReadCredential(self):
        with tempfile.NamedTemporaryFile() as caFile:
            env = {
                "SUMMARYBOT_CLEANUP_OS_HOST": "search.example.com",
                "SUMMARYBOT_CLEANUP_OS_PORT": "443",
                "SUMMARYBOT_CLEANUP_OS_CA_CERT": caFile.name,
                "SUMMARYBOT_CLEANUP_OS_READ_USER": "cleanup_reader",
                "SUMMARYBOT_CLEANUP_OS_READ_PASSWORD": "read-secret",
            }

            with self.assertRaises(ValueError):
                self.removeOld.createOpenSearchGateway("delete", env, {
                    "host": "search.example.com", "port": 443,
                    "clusterUuid": "cluster-uuid",
                })

    def testPreflightRejectsMissingMetricsAndReportsIdentityAndBlocks(self):
        client = FakeClient(countResponses=[
            {"count": 12}, {"count": 3}, {"count": 12},
            {"count": 12}, {"count": 12},
        ])
        gateway = self.removeOld.OpenSearchCleanupGateway(
            client, expectedClusterUuid="cluster-uuid"
        )

        result = gateway.preflight("dry-run", self.cutoff)

        self.assertEqual("cluster-uuid", result["clusterUuid"])
        self.assertEqual("timestamp-only-best-effort", result["indices"]["posts2"]["mapping"]["pagination"])
        self.assertEqual(12, result["indices"]["posts2"]["oldDocumentCount"])
        self.assertEqual(3, result["indices"]["posts2"]["protectedSubredditOldCount"])
        self.assertEqual(9, result["indices"]["posts2"]["oldCandidateCount"])
        self.assertFalse(result["indices"]["comments2"]["blocks"]["write"])

        oldCutoffBody = {
            "query": {"range": {"created_date": {"lte": self.cutoff.isoformat()}}}
        }
        postsCountRequests = [
            request for request in client.countRequests if request["index"] == "posts2"
        ]
        self.assertEqual(3, len(postsCountRequests))
        oldCountRequests = [
            request for request in postsCountRequests if request["body"] == oldCutoffBody
        ]
        self.assertEqual(
            1,
            len(oldCountRequests),
        )
        self.assertEqual(oldCutoffBody, oldCountRequests[0]["body"])
        protectedCountRequests = [
            request for request in postsCountRequests
            if "bool" in request["body"].get("query", {})
        ]
        self.assertEqual(1, len(protectedCountRequests))
        protectedFilter = protectedCountRequests[0]["body"]["query"]["bool"]["filter"]
        self.assertEqual(
            {"range": {"created_date": {"lte": self.cutoff.isoformat()}}},
            protectedFilter[0],
        )
        self.assertEqual(
            {"terms": {"subreddit": ["hiphopheads", "indieheads", "popheads"]}},
            protectedFilter[1],
        )
        commentsCountRequests = [
            request for request in client.countRequests if request["index"] == "comments2"
        ]
        self.assertEqual(2, len(commentsCountRequests))
        self.assertEqual(
            [],
            [request for request in commentsCountRequests
             if "bool" in request["body"].get("query", {})],
        )

        client.count = Mock(return_value={})
        with self.assertRaises(RuntimeError):
            gateway.preflight("dry-run", self.cutoff)

    def testDeletePreflightRejectsReadOnlyAllowDeleteDiskBlock(self):
        client = FakeClient()
        client.indices.get_settings = Mock(return_value={
            "posts2": {"settings": {
                "index.blocks.write": "false",
                "index.blocks.read_only": "false",
                "index.blocks.read_only_allow_delete": "true",
            }}
        })
        gateway = self.removeOld.OpenSearchCleanupGateway(
            client, expectedClusterUuid="cluster-uuid"
        )

        with self.assertRaises(RuntimeError):
            gateway.preflight("delete", self.cutoff)

    def testErrorBearing404IsFailure(self):
        client = FakeClient(bulkResponses=[{"items": [{"delete": {
            "status": 404, "error": {"type": "index_not_found_exception"},
        }}]}])
        gateway = self.removeOld.OpenSearchCleanupGateway(client)

        result = gateway.deleteCandidates("posts2", [candidate("p1")])

        self.assertEqual("failed", result[0]["outcome"])

    def testDeleteBudgetExhaustionFailsPendingWithoutBulkRequest(self):
        client = FakeClient()
        gateway = self.removeOld.OpenSearchCleanupGateway(client)

        result = gateway.deleteCandidates(
            "posts2", [candidate("p1")], deadline=time.monotonic() - 1
        )

        self.assertEqual("failed", result[0]["outcome"])
        self.assertEqual("runtimeLimit", result[0]["status"])
        self.assertEqual([], client.bulkBodies)


if __name__ == "__main__":
    unittest.main()
