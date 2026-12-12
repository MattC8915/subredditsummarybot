"""Disposable-DSN claim behavior tests.

These tests prove the role configured by SUMMARYBOT_SCORE_REFRESH_TEST_DSN can
run the lifecycle. The actual migration grantee is verified during rollout
preflight against the deployed RRDB_USER.
"""

import os
import threading
import unittest
import uuid
from unittest.mock import Mock

import psycopg2

from db.score_refresh_claim_db_helper import ScoreRefreshClaimStore


TEST_DSN = os.environ.get("SUMMARYBOT_SCORE_REFRESH_TEST_DSN")


@unittest.skipUnless(TEST_DSN, "SUMMARYBOT_SCORE_REFRESH_TEST_DSN is not configured")
class ScoreRefreshClaimPostgresIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.adminConnection = psycopg2.connect(TEST_DSN)
        cls.adminConnection.autocommit = True
        cursor = cls.adminConnection.cursor()
        cursor.execute("SELECT current_database(), to_regclass('public.score_refresh_claim')")
        databaseName, existingTable = cursor.fetchone()
        if "test" not in databaseName.lower():
            cursor.close()
            cls.adminConnection.close()
            raise unittest.SkipTest("Integration DSN must target a disposable test database")
        if existingTable is not None:
            cursor.close()
            cls.adminConnection.close()
            raise RuntimeError("Disposable test database already contains score_refresh_claim")
        cursor.execute(
            "CREATE TABLE public.score_refresh_claim ("
            "entity_type TEXT NOT NULL CHECK (entity_type IN ('post', 'comment')), "
            "reddit_id TEXT NOT NULL, "
            "owner_token UUID NOT NULL, "
            "expires_at TIMESTAMPTZ NOT NULL, "
            "PRIMARY KEY (entity_type, reddit_id)"
            ")"
        )
        cursor.close()

    @classmethod
    def tearDownClass(cls):
        if not hasattr(cls, "adminConnection") or cls.adminConnection.closed:
            return
        cursor = cls.adminConnection.cursor()
        cursor.execute("DROP TABLE public.score_refresh_claim")
        cursor.close()
        cls.adminConnection.close()

    def setUp(self):
        cursor = self.adminConnection.cursor()
        cursor.execute("TRUNCATE TABLE public.score_refresh_claim")
        cursor.close()

    def createStore(self, **options):
        return ScoreRefreshClaimStore(psycopg2.connect(TEST_DSN), **options)

    def token(self):
        return str(uuid.uuid4())

    def testAcquireRefuseTakeoverAndTokenMatchedRelease(self):
        firstToken = self.token()
        successorToken = self.token()
        store = self.createStore()
        try:
            first = store.acquireClaims("post", {"same": firstToken})
            self.assertEqual({"same"}, set(first["acquired"].keys()))
            cursor = self.adminConnection.cursor()
            cursor.execute(
                "SELECT EXTRACT(EPOCH FROM (expires_at - clock_timestamp())) "
                "FROM public.score_refresh_claim "
                "WHERE entity_type = 'post' AND reddit_id = 'same'"
            )
            leaseRemaining = float(cursor.fetchone()[0])
            cursor.close()
            self.assertGreater(leaseRemaining, 295)
            self.assertLessEqual(leaseRemaining, 300)

            refused = store.acquireClaims("post", {"same": successorToken})
            self.assertEqual(["same"], refused["contended"])

            cursor = self.adminConnection.cursor()
            cursor.execute(
                "UPDATE public.score_refresh_claim "
                "SET expires_at = clock_timestamp() - INTERVAL '1 second' "
                "WHERE entity_type = 'post' AND reddit_id = 'same'"
            )
            cursor.close()

            takeover = store.acquireClaims("post", {"same": successorToken})
            self.assertEqual(successorToken, takeover["acquired"]["same"]["ownerToken"])
            self.assertEqual([], store.releaseClaims("post", {"same": firstToken}))
            self.assertEqual(["same"], store.releaseClaims("post", {"same": successorToken}))
        finally:
            store.close()

    def testPostAndCommentNamespacesAreIndependent(self):
        store = self.createStore()
        try:
            post = store.acquireClaims("post", {"same": self.token()})
            comment = store.acquireClaims("comment", {"same": self.token()})
            self.assertEqual({"same"}, set(post["acquired"].keys()))
            self.assertEqual({"same"}, set(comment["acquired"].keys()))
        finally:
            store.close()

    def testBarrierControlledOverlappingAndDisjointAcquisition(self):
        def acquire(store, redditId, token, barrier, results, key):
            barrier.wait()
            results[key] = store.acquireClaims("post", {redditId: token})

        overlapStores = [self.createStore(), self.createStore()]
        overlapBarrier = threading.Barrier(2)
        overlapResults = {}
        overlapThreads = [
            threading.Thread(
                target=acquire,
                args=(overlapStores[index], "overlap", self.token(), overlapBarrier,
                      overlapResults, index),
            )
            for index in range(2)
        ]
        try:
            for thread in overlapThreads:
                thread.start()
            for thread in overlapThreads:
                thread.join(2)
            acquiredCounts = [len(result["acquired"]) for result in overlapResults.values()]
            contendedCounts = [len(result["contended"]) for result in overlapResults.values()]
            self.assertEqual([0, 1], sorted(acquiredCounts))
            self.assertEqual([0, 1], sorted(contendedCounts))
        finally:
            for store in overlapStores:
                store.close()

        cursor = self.adminConnection.cursor()
        cursor.execute("TRUNCATE TABLE public.score_refresh_claim")
        cursor.close()
        disjointStores = [self.createStore(), self.createStore()]
        disjointBarrier = threading.Barrier(2)
        disjointResults = {}
        disjointThreads = [
            threading.Thread(
                target=acquire,
                args=(disjointStores[index], f"disjoint-{index}", self.token(),
                      disjointBarrier, disjointResults, index),
            )
            for index in range(2)
        ]
        try:
            for thread in disjointThreads:
                thread.start()
            for thread in disjointThreads:
                thread.join(2)
            self.assertEqual([1, 1], sorted(
                len(result["acquired"]) for result in disjointResults.values()
            ))
        finally:
            for store in disjointStores:
                store.close()

    def testFencedPersistenceBlocksTakeoverAndValidAtEntryCanFinish(self):
        ownerToken = self.token()
        successorToken = self.token()
        owner = self.createStore(leaseSeconds=0.2, persistenceTimeoutSeconds=1)
        waiter = self.createStore(lockTimeoutMs=20, fallbackSweepSeconds=1)
        owner.acquireClaims("post", {"same": ownerToken})
        callbackStarted = threading.Event()
        allowCallbackToFinish = threading.Event()
        threadResult = {}

        def persist(activeClaims, requestTimeout):
            callbackStarted.set()
            self.assertTrue(allowCallbackToFinish.wait(2))
            return "persisted"

        def finishOwner():
            try:
                threadResult["result"] = owner.runFencedPersistence(
                    "post", {"same": ownerToken}, persist
                )
            except Exception as error:
                threadResult["error"] = error

        thread = threading.Thread(target=finishOwner)
        thread.start()
        self.assertTrue(callbackStarted.wait(2))
        try:
            freeToken = self.token()
            contended = waiter.acquireClaims(
                "post", {"same": successorToken, "free": freeToken}
            )
            self.assertEqual(["same"], contended["contended"])
            self.assertEqual({"free"}, set(contended["acquired"].keys()))
        finally:
            allowCallbackToFinish.set()
            thread.join(2)
            owner.close()
            waiter.close()

        self.assertNotIn("error", threadResult)
        self.assertEqual(["same"], threadResult["result"]["finalized"])

    def testExpiredOwnerCannotEnterFinalization(self):
        ownerToken = self.token()
        store = self.createStore()
        store.acquireClaims("comment", {"expired": ownerToken})
        cursor = self.adminConnection.cursor()
        cursor.execute(
            "UPDATE public.score_refresh_claim "
            "SET expires_at = clock_timestamp() - INTERVAL '1 second' "
            "WHERE entity_type = 'comment' AND reddit_id = 'expired'"
        )
        cursor.close()
        callback = Mock()
        try:
            result = store.runFencedPersistence(
                "comment", {"expired": ownerToken}, callback
            )
            callback.assert_not_called()
            self.assertEqual(["expired"], result["expired"])
        finally:
            store.close()

    def testConfiguredDsnRoleCanUseFullClaimLifecycle(self):
        cursor = self.adminConnection.cursor()
        cursor.execute(
            "SELECT has_table_privilege(current_user, 'public.score_refresh_claim', "
            "'SELECT,INSERT,UPDATE,DELETE')"
        )
        self.assertTrue(cursor.fetchone()[0])
        cursor.close()

        token = self.token()
        store = self.createStore()
        try:
            store.acquireClaims("post", {"lifecycle": token})
            result = store.runFencedPersistence(
                "post", {"lifecycle": token},
                lambda activeClaims, requestTimeout: "ok",
            )
            self.assertEqual(["lifecycle"], result["finalized"])
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
