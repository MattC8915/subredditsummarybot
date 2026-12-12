import importlib
import sys
import types
import tempfile
import unittest
from unittest.mock import Mock, call, patch


class FakeCursor:
    def __init__(self, fetchOne=None, fetchAll=None, fetchOnes=None):
        self.fetchOne = fetchOne
        self.fetchOnes = list(fetchOnes or [])
        self.fetchAll = fetchAll or []
        self.executed = []
        self.closed = False

    def execute(self, query, data=None):
        self.executed.append((query, data))

    def fetchone(self):
        if self.fetchOnes:
            return self.fetchOnes.pop(0)
        return self.fetchOne

    def fetchall(self):
        return self.fetchAll

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursors):
        self.cursors = list(cursors)
        self.rollback = Mock()
        self.close = Mock()
        self.autocommit = None

    def cursor(self):
        return self.cursors.pop(0)


class RoundupCleanupDbHelperTest(unittest.TestCase):
    def setUp(self):
        sys.modules.pop("db.roundup_cleanup_db_helper", None)
        self.helper = importlib.import_module("db.roundup_cleanup_db_helper")

    def testRunLockUsesTransactionScopedNonBlockingLock(self):
        cursor = FakeCursor(fetchOnes=[
            (False, True, True, False, False, "summarybot"), (True,)
        ])
        connection = FakeConnection([cursor])
        store = self.helper.RoundupProtectionStore(
            connection, Mock(), expectedDatabase="summarybot"
        )

        self.assertTrue(store.acquireRunLock())

        statements = [query for query, data in cursor.executed]
        self.assertTrue(any("READ COMMITTED READ ONLY" in query for query in statements))
        self.assertTrue(any("pg_try_advisory_xact_lock" in query for query in statements))
        self.assertFalse(any("pg_try_advisory_lock(" in query for query in statements))
        self.assertFalse(connection.autocommit)

    def testRunLockRejectsMutatingRuntimeRole(self):
        cursor = FakeCursor(fetchOnes=[
            (False, True, True, True, True, "summarybot")
        ])
        store = self.helper.RoundupProtectionStore(
            FakeConnection([cursor]), Mock(), expectedDatabase="summarybot"
        )

        with self.assertRaises(RuntimeError):
            store.acquireRunLock()

        self.assertFalse(any(
            "pg_try_advisory_xact_lock" in query for query, data in cursor.executed
        ))

    def testRunLockRejectsUnexpectedDatabaseIdentity(self):
        cursor = FakeCursor(fetchOnes=[
            (False, True, True, False, False, "staging")
        ])
        store = self.helper.RoundupProtectionStore(
            FakeConnection([cursor]), Mock(), expectedDatabase="summarybot"
        )

        with self.assertRaises(RuntimeError):
            store.acquireRunLock()

    def testProtectedBatchChecksReferencesWithoutWriterLock(self):
        cursor = FakeCursor(fetchAll=[("protected",)])
        runConnection = FakeConnection([])
        batchConnection = FakeConnection([cursor])
        store = self.helper.RoundupProtectionStore(runConnection, batchConnection)
        observed = []

        def callback(protected):
            observed.append((protected, batchConnection.rollback.call_count))
            return "done"

        result = store.runProtectedBatch("post_id", ["protected", "eligible"], callback)

        self.assertEqual("done", result)
        self.assertEqual([({"protected"}, 0)], observed)
        self.assertEqual(1, batchConnection.rollback.call_count)
        statements = [query for query, data in cursor.executed]
        self.assertTrue(any("READ COMMITTED READ ONLY" in query for query in statements))
        self.assertTrue(any("set_config('lock_timeout'" in query for query in statements))
        self.assertFalse(any("pg_advisory_xact_lock" in query for query in statements))
        self.assertTrue(any("post_id = ANY" in query for query in statements))

    def testProtectedBatchRejectsUnknownColumnBeforeQuery(self):
        cursor = FakeCursor()
        batchConnection = FakeConnection([cursor])
        store = self.helper.RoundupProtectionStore(FakeConnection([]), batchConnection)

        with self.assertRaises(ValueError):
            store.runProtectedBatch("roundup_id", ["1"], Mock())

        self.assertEqual([], cursor.executed)

    def testReferenceSamplesAreBoundedAndUseExactAllowedColumn(self):
        cursor = FakeCursor(fetchOne=(1, 100), fetchAll=[("post-1",), ("post-2",)])
        store = self.helper.RoundupProtectionStore(FakeConnection([]), Mock())
        store.runCursor = cursor

        ids = store.getReferenceSampleIds(
            "post_id", None, "2026-01-01", 10
        )

        self.assertEqual(["post-1", "post-2"], ids)
        query, parameters = cursor.executed[1]
        self.assertIn("rp.post_id", query)
        self.assertIn("r.date <= %s", query)
        self.assertIn("GROUP BY rp.post_id", query)
        self.assertIn("ORDER BY max(sampled.date) DESC, rp.post_id LIMIT", query)
        self.assertEqual(("2026-01-01", 20, 10), parameters)

        with self.assertRaises(ValueError):
            store.getReferenceSampleIds("roundup_id", None, "2026-01-01", 10)

    def testRunLockRejectsColumnLevelMutationPrivileges(self):
        cursor = FakeCursor(fetchOnes=[
            (False, True, True, False, True, "summarybot")
        ])
        store = self.helper.RoundupProtectionStore(
            FakeConnection([cursor]), Mock(), expectedDatabase="summarybot"
        )

        with self.assertRaises(RuntimeError):
            store.acquireRunLock()

    def testExistingDryRunRoleAllowsPoolAliasAndMutationGrantsInReadOnlyTransaction(self):
        cursor = FakeCursor(fetchOnes=[
            (False, True, True, True, True, "summarybot"), (True,)
        ])
        connection = FakeConnection([cursor])
        store = self.helper.RoundupProtectionStore(
            connection, Mock(), expectedDatabase=None, requireRestrictedRole=False
        )

        self.assertTrue(store.acquireRunLock())
        self.assertTrue(any(
            "READ COMMITTED READ ONLY" in query for query, data in cursor.executed
        ))

    def testProtectedBatchRollsBackWhenCallbackFails(self):
        cursor = FakeCursor(fetchAll=[])
        batchConnection = FakeConnection([cursor])
        store = self.helper.RoundupProtectionStore(FakeConnection([]), batchConnection)

        with self.assertRaises(RuntimeError):
            store.runProtectedBatch(
                "comment_id",
                ["comment"],
                lambda protected: (_ for _ in ()).throw(RuntimeError("bulk failed")),
            )

        self.assertEqual(1, batchConnection.rollback.call_count)

    def testCloseRollsBackAndClosesBothConnections(self):
        runConnection = FakeConnection([])
        batchConnection = FakeConnection([])
        store = self.helper.RoundupProtectionStore(runConnection, batchConnection)

        store.close()

        runConnection.rollback.assert_called_once_with()
        batchConnection.rollback.assert_called_once_with()
        runConnection.close.assert_called_once_with()
        batchConnection.close.assert_called_once_with()

    def testCloseAttemptsEveryConnectionAfterRollbackFailure(self):
        runConnection = FakeConnection([])
        batchConnection = FakeConnection([])
        runConnection.rollback.side_effect = RuntimeError("rollback failed")
        store = self.helper.RoundupProtectionStore(runConnection, batchConnection)

        with self.assertRaises(RuntimeError):
            store.close()

        runConnection.close.assert_called_once_with()
        batchConnection.rollback.assert_called_once_with()
        batchConnection.close.assert_called_once_with()

    def testConnectionFactoryRequiresVerifiedTls(self):
        with tempfile.NamedTemporaryFile() as caFile:
            env = {
                "SUMMARYBOT_CLEANUP_PG_HOST": "postgres.example.com",
                "SUMMARYBOT_CLEANUP_PG_PORT": "5432",
                "SUMMARYBOT_CLEANUP_PG_DATABASE": "summarybot",
                "SUMMARYBOT_CLEANUP_PG_USER": "cleanup_reader",
                "SUMMARYBOT_CLEANUP_PG_PASSWORD": "read-secret",
                "SUMMARYBOT_CLEANUP_PG_SSLROOTCERT": caFile.name,
            }
            with patch("psycopg2.connect") as connect:
                self.helper.createPostgresConnection(env, {
                    "host": "postgres.example.com",
                    "port": 5432,
                    "database": "summarybot",
                })

        kwargs = connect.call_args.kwargs
        self.assertEqual("verify-full", kwargs["sslmode"])
        self.assertEqual("cleanup_reader", kwargs["user"])
        self.assertEqual("summarybot_removeold", kwargs["application_name"])

    def testConnectionFactoryAllowsConfiguredAdminRole(self):
        with tempfile.NamedTemporaryFile() as caFile:
            env = {
                "SUMMARYBOT_CLEANUP_PG_HOST": "postgres.example.com",
                "SUMMARYBOT_CLEANUP_PG_PORT": "5432",
                "SUMMARYBOT_CLEANUP_PG_DATABASE": "summarybot",
                "SUMMARYBOT_CLEANUP_PG_USER": "postgres",
                "SUMMARYBOT_CLEANUP_PG_PASSWORD": "secret",
                "SUMMARYBOT_CLEANUP_PG_SSLROOTCERT": caFile.name,
            }

            with patch("psycopg2.connect") as connect:
                self.helper.createPostgresConnection(env, {
                    "host": "postgres.example.com",
                    "port": 5432,
                    "database": "summarybot",
                })
            self.assertEqual("postgres", connect.call_args.kwargs["user"])

    def testDryRunConnectionCanUseExistingDatabaseEnvironment(self):
        with tempfile.NamedTemporaryFile() as caFile:
            env = {
                "RRDB_HOST": "postgres.example.com",
                "RRDB_PORT": "5432",
                "RRDB_NAME": "summarybot",
                "RRDB_USER": "summarybot_worker",
                "RRDB_PASSWORD": "existing-secret",
                "SUMMARYBOT_CLEANUP_PG_SSLROOTCERT": caFile.name,
            }
            with patch("psycopg2.connect") as connect:
                self.helper.createPostgresConnection(env, {
                    "host": "postgres.example.com",
                    "port": 5432,
                    "database": "summarybot",
                }, allowExistingEnv=True)

        self.assertEqual("summarybot_worker", connect.call_args.kwargs["user"])
        self.assertEqual("verify-full", connect.call_args.kwargs["sslmode"])


if __name__ == "__main__":
    unittest.main()
