import unittest
import uuid
from unittest.mock import Mock

import psycopg2

from db import score_refresh_claim_db_helper as helper


class FakeCursor:
    def __init__(self, fetchAllResponses=None, executeHook=None):
        self.fetchAllResponses = list(fetchAllResponses or [])
        self.executeHook = executeHook
        self.executed = []
        self.closed = False

    def execute(self, query, data=None):
        self.executed.append((query, data))
        if self.executeHook:
            self.executeHook(query, data)

    def fetchall(self):
        if not self.fetchAllResponses:
            return []
        return self.fetchAllResponses.pop(0)

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursors):
        self.cursors = list(cursors)
        self.autocommit = None
        self.commit = Mock()
        self.rollback = Mock()
        self.close = Mock()

    def cursor(self):
        return self.cursors.pop(0)


class ScoreRefreshClaimStoreTest(unittest.TestCase):
    def token(self):
        return str(uuid.uuid4())

    def testAcquireClaimsUsesOneSetBasedTransaction(self):
        token1 = self.token()
        token2 = self.token()
        expiry = object()
        cursor = FakeCursor(fetchAllResponses=[[
            ("one", token1, expiry),
            ("two", token2, expiry),
        ]])
        connection = FakeConnection([cursor])
        store = helper.ScoreRefreshClaimStore(connection)

        result = store.acquireClaims("post", {"one": token1, "two": token2})

        self.assertEqual({"one", "two"}, set(result["acquired"].keys()))
        self.assertEqual([], result["contended"])
        self.assertEqual([], result["unattempted"])
        connection.commit.assert_called_once_with()
        self.assertFalse(connection.autocommit)
        insertQueries = [query for query, data in cursor.executed if "INSERT INTO" in query]
        self.assertEqual(1, len(insertQueries))
        self.assertIn("ON CONFLICT (entity_type, reddit_id)", insertQueries[0])
        self.assertIn("clock_timestamp()", insertQueries[0])
        self.assertTrue(any("set_config('lock_timeout'" in query
                            for query, data in cursor.executed))

    def testActiveClaimIsReportedAsContended(self):
        cursor = FakeCursor(fetchAllResponses=[[]])
        connection = FakeConnection([cursor])
        store = helper.ScoreRefreshClaimStore(connection)

        result = store.acquireClaims("comment", {"same": self.token()})

        self.assertEqual({}, result["acquired"])
        self.assertEqual(["same"], result["contended"])
        connection.commit.assert_called_once_with()

    def testSetLockTimeoutFallsBackWithoutDiscardingLaterFreeId(self):
        token1 = self.token()
        token2 = self.token()

        def raiseOnInsert(query, data):
            if "INSERT INTO" in query:
                raise psycopg2.errors.LockNotAvailable("locked")

        setCursor = FakeCursor(executeHook=raiseOnInsert)
        contendedCursor = FakeCursor(fetchAllResponses=[[]])
        freeCursor = FakeCursor(fetchAllResponses=[[('free', token2, object())]])
        connection = FakeConnection([setCursor, contendedCursor, freeCursor])
        monotonicValues = iter([0, 0, 0])
        store = helper.ScoreRefreshClaimStore(
            connection,
            monotonic=lambda: next(monotonicValues),
        )

        result = store.acquireClaims("post", [("locked", token1), ("free", token2)])

        self.assertEqual(["locked"], result["contended"])
        self.assertEqual({"free"}, set(result["acquired"].keys()))
        self.assertEqual([], result["unattempted"])
        self.assertEqual(1, connection.rollback.call_count)
        self.assertEqual(2, connection.commit.call_count)

    def testFallbackStopsAtSweepDeadline(self):
        token1 = self.token()
        token2 = self.token()

        def raiseOnInsert(query, data):
            if "INSERT INTO" in query:
                raise psycopg2.errors.LockNotAvailable("locked")

        setCursor = FakeCursor(executeHook=raiseOnInsert)
        connection = FakeConnection([setCursor])
        monotonicValues = iter([0, 11])
        store = helper.ScoreRefreshClaimStore(
            connection,
            fallbackSweepSeconds=10,
            monotonic=lambda: next(monotonicValues),
        )

        result = store.acquireClaims("post", [("one", token1), ("two", token2)])

        self.assertEqual(["one", "two"], result["unattempted"])
        self.assertEqual([], result["contended"])
        self.assertEqual({}, result["acquired"])

    def testZeroRemainingBudgetDoesNotOpenATransaction(self):
        connection = FakeConnection([])
        store = helper.ScoreRefreshClaimStore(connection)

        result = store.acquireClaims(
            "post", {"one": self.token()}, timeoutSeconds=0
        )

        self.assertEqual(["one"], result["unattempted"])
        connection.commit.assert_not_called()
        connection.rollback.assert_not_called()

    def testBulkTimeoutsAreClampedToRemainingBudget(self):
        token = self.token()
        cursor = FakeCursor(fetchAllResponses=[[('one', token, object())]])
        connection = FakeConnection([cursor])
        store = helper.ScoreRefreshClaimStore(connection)

        store.acquireClaims("post", {"one": token}, timeoutSeconds=0.025)

        configured = {query: data[0] for query, data in cursor.executed
                      if "set_config" in query}
        lockTimeout = next(value for query, value in configured.items()
                           if "lock_timeout" in query)
        statementTimeout = next(value for query, value in configured.items()
                                if "statement_timeout" in query)
        self.assertLessEqual(int(lockTimeout.rstrip("ms")), 25)
        self.assertLessEqual(int(statementTimeout.rstrip("ms")), 25)

    def testFallbackSweepCannotOutliveRemainingBudget(self):
        clock = [0]

        def failBulk(query, data):
            if "INSERT INTO" in query:
                clock[0] = 0.9
                raise psycopg2.errors.LockNotAvailable("locked")

        def failFirstFallback(query, data):
            if "INSERT INTO" in query:
                clock[0] = 1.1
                raise psycopg2.errors.LockNotAvailable("locked")

        bulkCursor = FakeCursor(executeHook=failBulk)
        fallbackCursor = FakeCursor(executeHook=failFirstFallback)
        connection = FakeConnection([bulkCursor, fallbackCursor])
        store = helper.ScoreRefreshClaimStore(
            connection, monotonic=lambda: clock[0]
        )

        result = store.acquireClaims(
            "post",
            [("first", self.token()), ("second", self.token())],
            timeoutSeconds=1,
        )

        self.assertEqual(["first"], result["contended"])
        self.assertEqual(["second"], result["unattempted"])
        configured = [data[0] for query, data in fallbackCursor.executed
                      if "set_config('statement_timeout'" in query]
        self.assertEqual(1, len(configured))
        self.assertLessEqual(int(configured[0].rstrip("ms")), 100)

    def testReleaseDeletesOnlyMatchingTokens(self):
        token = self.token()
        cursor = FakeCursor(fetchAllResponses=[[('owned',)]])
        connection = FakeConnection([cursor])
        store = helper.ScoreRefreshClaimStore(connection)

        released = store.releaseClaims("post", {"owned": token, "successor": self.token()})

        self.assertEqual(["owned"], released)
        deleteQuery = [query for query, data in cursor.executed if "DELETE FROM" in query][0]
        self.assertIn("claim.owner_token = requested.owner_token::uuid", deleteQuery)
        connection.commit.assert_called_once_with()

    def testFencedPersistenceLocksValidOwnersThroughCallbackAndRelease(self):
        token = self.token()
        cursor = FakeCursor(fetchAllResponses=[
            [("owned", token, 12.5)],
            [("owned",)],
        ])
        connection = FakeConnection([cursor])
        store = helper.ScoreRefreshClaimStore(connection)
        observed = []

        def persist(activeClaims, requestTimeout):
            observed.append((activeClaims, requestTimeout, connection.commit.call_count))
            return "persisted"

        result = store.runFencedPersistence(
            "post", {"owned": token, "expired": self.token()}, persist
        )

        self.assertEqual("persisted", result["result"])
        self.assertEqual(["owned"], result["finalized"])
        self.assertEqual(["expired"], result["expired"])
        self.assertEqual([({"owned": token}, 12.5, 0)], observed)
        statements = [query for query, data in cursor.executed]
        self.assertTrue(any("FOR UPDATE OF claim" in query for query in statements))
        self.assertTrue(any("idle_in_transaction_session_timeout" in query
                            for query in statements))
        self.assertLess(statements.index(next(query for query in statements
                                             if "FOR UPDATE OF claim" in query)),
                        statements.index(next(query for query in statements
                                             if "DELETE FROM" in query)))
        connection.commit.assert_called_once_with()

    def testFencedPersistenceDoesNotInvokeCallbackWithoutValidOwner(self):
        cursor = FakeCursor(fetchAllResponses=[[]])
        connection = FakeConnection([cursor])
        store = helper.ScoreRefreshClaimStore(connection)
        callback = Mock()

        result = store.runFencedPersistence(
            "comment", {"expired": self.token()}, callback
        )

        callback.assert_not_called()
        self.assertEqual(["expired"], result["expired"])
        connection.commit.assert_called_once_with()

    def testCallbackFailureRollsBackThenBestEffortReleasesOwnedClaims(self):
        token = self.token()
        fenceCursor = FakeCursor(fetchAllResponses=[[("owned", token, 60)]])
        releaseCursor = FakeCursor(fetchAllResponses=[[('owned',)]])
        connection = FakeConnection([fenceCursor, releaseCursor])
        store = helper.ScoreRefreshClaimStore(connection)

        with self.assertRaisesRegex(RuntimeError, "bulk failed"):
            store.runFencedPersistence(
                "post",
                {"owned": token},
                lambda activeClaims, requestTimeout: (_ for _ in ()).throw(
                    RuntimeError("bulk failed")
                ),
            )

        self.assertGreaterEqual(connection.rollback.call_count, 1)
        connection.commit.assert_called_once_with()

    def testValidationRejectsUnsafeOrOversizedClaims(self):
        store = helper.ScoreRefreshClaimStore(FakeConnection([]))
        with self.assertRaises(ValueError):
            store.acquireClaims("subreddit", {"id": self.token()})
        with self.assertRaises(ValueError):
            store.acquireClaims("post", {str(index): self.token() for index in range(101)})
        sharedToken = self.token()
        with self.assertRaises(ValueError):
            store.acquireClaims("post", [("one", sharedToken), ("two", sharedToken)])
        with self.assertRaises(ValueError):
            store.acquireClaims("post", {"id": "not-a-uuid"})

    def testFactoryCreatesDedicatedStoreAndPropagatesFailure(self):
        connection = FakeConnection([])
        store = helper.createScoreRefreshClaimStore(lambda: connection)
        self.assertIs(connection, store.connection)

        def fail():
            raise RuntimeError("database unavailable")

        with self.assertRaisesRegex(RuntimeError, "database unavailable"):
            helper.createScoreRefreshClaimStore(fail)

    def testCloseAlwaysRollsBackBeforeClosing(self):
        connection = FakeConnection([])
        store = helper.ScoreRefreshClaimStore(connection)

        store.close()

        connection.rollback.assert_called_once_with()
        connection.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
