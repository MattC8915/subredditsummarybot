"""Run only against an explicitly disposable summarybot_poll_test* database."""
import os
from pathlib import Path
import threading
import unittest

import psycopg2

from db.reddit_poll_checkpoint_db_helper import RedditPollCheckpointStore

TEST_DSN = os.environ.get("SUMMARYBOT_POLL_TEST_DSN")


@unittest.skipUnless(TEST_DSN, "SUMMARYBOT_POLL_TEST_DSN is not configured")
class PollCheckpointPostgresTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin = psycopg2.connect(TEST_DSN)
        cls.admin.autocommit = True
        with cls.admin.cursor() as cursor:
            cursor.execute("SELECT current_database(), to_regclass('public.reddit_poll_checkpoint')")
            database, existing = cursor.fetchone()
            if not database.startswith("summarybot_poll_test") or existing is not None:
                cls.admin.close()
                raise RuntimeError("Use a fresh disposable summarybot_poll_test database")
            for role in ("summarybot_worker",):
                cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
                if not cursor.fetchone():
                    cursor.execute("CREATE ROLE " + role + " LOGIN")
            migration = Path(__file__).resolve().parents[3] / "sql/2026-09-16-reddit-poll-checkpoints.sql"
            cursor.execute(migration.read_text())
            cursor.execute(migration.read_text())

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "admin") and not cls.admin.closed:
            with cls.admin.cursor() as cursor:
                cursor.execute("DROP TABLE public.reddit_poll_checkpoint")
            cls.admin.close()

    def setUp(self):
        with self.admin.cursor() as cursor:
            cursor.execute("TRUNCATE public.reddit_poll_checkpoint")

    def store(self):
        result = RedditPollCheckpointStore(psycopg2.connect(TEST_DSN, user="summarybot_worker"))
        self.addCleanup(result.close)
        return result

    def testRuntimeGrantsAndIndependentNamespaces(self):
        store = self.store()
        self.assertIsNone(store.getCheckpoint("TeSt", "post"))
        store.advanceCheckpoint("TeSt", "post", 10000)
        store.advanceCheckpoint("test", "comment", 20000)
        self.assertEqual(10000, store.getCheckpoint("test", "post"))
        self.assertEqual(20000, store.getCheckpoint("test", "comment"))
        with self.admin.cursor() as cursor:
            for role in ("summarybot_worker",):
                for privilege in ("SELECT", "INSERT", "UPDATE"):
                    cursor.execute("SELECT has_table_privilege(%s, 'public.reddit_poll_checkpoint', %s)",
                                   (role, privilege))
                    self.assertTrue(cursor.fetchone()[0])

    def testOlderCompletionNeverMovesCheckpointBackward(self):
        store = self.store()
        store.advanceCheckpoint("test", "post", 20000)
        store.advanceCheckpoint("test", "post", 10000)
        self.assertEqual(20000, store.getCheckpoint("test", "post"))

    def testConcurrentNormalAndReverseCompletions(self):
        stores = [self.store(), self.store()]
        barrier = threading.Barrier(2)
        errors = []

        def complete(store, timestamp):
            try:
                barrier.wait(timeout=5)
                store.advanceCheckpoint("test", "post", timestamp)
            except Exception as error:
                errors.append(error)

        threads = [threading.Thread(target=complete, args=(store, timestamp))
                   for store, timestamp in zip(stores, (10000, 20000))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        self.assertTrue(all(not t.is_alive() for t in threads))
        self.assertEqual([], errors)
        self.assertEqual(20000, stores[0].getCheckpoint("test", "post"))

    def testFailedStatementRollsBackAndTimeoutSettingsDoNotLeak(self):
        store = self.store()
        with self.assertRaises(psycopg2.Error):
            store._execute("SELECT 1/0", ())
        store.advanceCheckpoint("test", "post", 10000)
        with store.connection.cursor() as cursor:
            cursor.execute("SHOW statement_timeout")
            self.assertEqual("0", cursor.fetchone()[0])
        store.connection.rollback()


if __name__ == "__main__":
    unittest.main()
