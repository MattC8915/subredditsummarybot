"""Offline deadline proofs using application stores and fake SQL cursors."""
import datetime
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock

from db import reddit_pm_delivery_db_helper as helper
from roundup import reddit_pm_queue as queue
from tests.test_reddit_pm_delivery_db_helper import FakeConnection, FakeCursor

UTC = datetime.timezone.utc


class DeadlineLegacyImportTest(unittest.TestCase):
    def testImportAndDeadlineRulesWithoutStdlibZoneinfo(self):
        script = '''
import datetime
import sys
import unittest
sys.modules["zoneinfo"] = None
from db import reddit_pm_delivery_db_helper as helper
from tests.test_reddit_pm_deadline import DeadlineCalendarTest, DeadlineClaimTest
zone = helper.roundupSendDeadline(datetime.date(2026, 3, 7)).tzinfo
assert type(zone).__module__.startswith("dateutil.tz"), type(zone)
suite = unittest.TestSuite([
    unittest.defaultTestLoader.loadTestsFromTestCase(DeadlineCalendarTest),
    unittest.defaultTestLoader.loadTestsFromTestCase(DeadlineClaimTest),
])
result = unittest.TextTestRunner(verbosity=2).run(suite)
raise SystemExit(not result.wasSuccessful())
'''
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(
            [str(Path(__file__).resolve().parents[1])] + sys.path)
        result = subprocess.run([sys.executable, "-B", "-c", script],
                                env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)


class DeadlineCalendarTest(unittest.TestCase):
    def testNextCalendarDayAtFiveEasternAcrossRolloverAndDst(self):
        self.assertTrue(callable(getattr(helper, "roundupSendDeadline", None)),
                        "roundup send deadline is not implemented")
        cases = (
            ("2026-10-04", "2026-10-05T09:00:00+00:00"),
            ("2026-12-31", "2027-01-01T10:00:00+00:00"),
            ("2026-03-07", "2026-03-08T09:00:00+00:00"),
            ("2026-10-31", "2026-11-01T10:00:00+00:00"),
            ("2028-02-28", "2028-02-29T10:00:00+00:00"),
        )
        for day, expected in cases:
            with self.subTest(day=day):
                self.assertEqual(datetime.datetime.fromisoformat(expected),
                                 helper.roundupSendDeadline(datetime.date.fromisoformat(day)))


class DeadlineCursor(FakeCursor):
    """Route deadline SQL separately so baseline still reaches its normal claim."""
    def __init__(self, state="retryable", live=False, future=True, dates=None,
                 now="2026-10-05T09:00:00+00:00", cadence="daily"):
        count = len(dates) if dates is not None else 1
        super().__init__(fetchoneResponses=[
            (31, "reader", "subject", "body", cadence, "good", state, 1, 2,
             live, future, count, count, state == "claimed" and not live,
             state == "finalizing" and not live,
             "accepted" if state == "finalizing" else None),
            (31, "reader", "subject", "body", cadence, "good",
             "finalizing" if state == "finalizing" else "claimed", 1, 2,
             "owner", "expiry", "accepted" if state == "finalizing" else None,
             "subredditsummarybot", True, False),
        ])
        self.dates = dates if dates is not None else [datetime.date(2026, 10, 4)]
        self.now = datetime.datetime.fromisoformat(now)
        self.routed = None

    def execute(self, query, data=None):
        super().execute(query, data)
        self.routed = None
        if "array_agg(roundup.date)" in query:
            self.routed = (self.dates, self.now)
        elif query.startswith("SELECT recipient_key"):
            self.routed = ("reader", "subredditsummarybot", [], None, False)
        elif "SET state = 'expired'" in query:
            self.routed = (31,)

    def fetchone(self):
        if self.routed is not None:
            return self.routed
        return super().fetchone()


class DeadlineClaimTest(unittest.TestCase):
    def testPastDueDeferredDailyAndWeeklyHeadExpiresBeforeRetryEligibility(self):
        for cadence in ("daily", "weekly", "mixed"):
            with self.subTest(cadence=cadence):
                cursor = DeadlineCursor(cadence=cadence)
                connection = FakeConnection([cursor])
                result = helper.RedditPmDeliveryStore(connection).claimHead()
                self.assertIsNotNone(result, "past-due deferred head must not block FIFO")
                self.assertEqual("expired", result["state"])
                self.assertNotIn("payload", result)
                queries = [q for q, d in cursor.executed]
                self.assertTrue(any("SET state = 'expired'" in q for q in queries))
                self.assertFalse(any("sent_messages" in q or "SET status" in q or
                                     "DELETE FROM" in q for q in queries))
                connection.commit.assert_called_once_with()

    def testOneSecondBeforeDeadlineCanSendButExactFiveExpires(self):
        for now, expected in (("2026-10-05T08:59:59+00:00", "claimed"),
                              ("2026-10-05T09:00:00+00:00", "expired")):
            with self.subTest(now=now):
                cursor = DeadlineCursor(future=False, now=now)
                result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).claimHead()
                self.assertEqual(expected, result["state"])

    def testMixedDatesUseEarliestRoundupNotEnqueueOrRetryDate(self):
        cursor = DeadlineCursor(future=False, dates=[datetime.date(2026, 10, 4),
                                                    datetime.date(2026, 10, 5)])
        result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).claimHead()
        self.assertEqual("expired", result["state"])
        deadlineQuery = next(q for q, d in cursor.executed if "array_agg" in q)
        self.assertIn("roundup.date", deadlineQuery)
        self.assertNotIn("enqueued_at", deadlineQuery)
        self.assertNotIn("next_attempt_at", deadlineQuery)

    def testLiveClaimNeverExpiresBehindOwner(self):
        cursor = DeadlineCursor(state="claimed", live=True)
        self.assertIsNone(helper.RedditPmDeliveryStore(FakeConnection([cursor])).claimHead())
        self.assertFalse(any(q.startswith("UPDATE") for q, d in cursor.executed))

    def testExpiredLeaseOnPastDueMessageExpiresInsteadOfTakeoverRetry(self):
        cursor = DeadlineCursor(state="claimed", future=False)
        result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).claimHead()
        self.assertEqual("expired", result["state"])
        query = next(q for q, d in cursor.executed if "SET state = 'expired'" in q)
        self.assertIn("claim_expires_at <= clock_timestamp()", query)
        self.assertIn("owner_token = NULL", query)

    def testAlreadyAcceptedFinalizingIsNotSubjectToSendDeadline(self):
        cursor = DeadlineCursor(state="finalizing", future=False)
        result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).claimHead()
        self.assertTrue(result["finalizeOnly"])
        self.assertEqual("accepted", result["finalizationOutcome"])
        self.assertFalse(any("SET state = 'expired'" in q for q, d in cursor.executed))

    def testMissingOriginalDateFailsClosed(self):
        cursor = DeadlineCursor(future=False, dates=[None])
        connection = FakeConnection([cursor])
        with self.assertRaises(helper.DeliveryCardinalityError):
            helper.RedditPmDeliveryStore(connection).claimHead()
        connection.rollback.assert_called_once_with()


class DeadlineDispatchTest(unittest.TestCase):
    def testPreSendGateRunsAfterClientSetupAndDoesNotSendExpiredPayload(self):
        from tests.test_reddit_pm_dispatcher import FakeStore, makeClaim
        from reddit.reddit_pm_transport import RedditPmAttemptResult, accepted
        store = FakeStore(makeClaim())
        store.prepareAttempt = Mock(return_value=False)
        adapter = Mock(return_value=RedditPmAttemptResult(accepted, "accepted"))
        def factory():
            store.prepareAttempt.assert_not_called()
            return adapter
        result = queue.dispatchOne(storeFactory=lambda: store,
                                   attemptAdapterFactory=factory, productionCheck=lambda: True)
        self.assertEqual("expired", result.kind)
        self.assertTrue(result.committed)
        adapter.assert_not_called()
        store.prepareAttempt.assert_called_once_with(31, "owner-token")
        self.assertEqual(["claim"], store.calls)

    def testStalePreSendOwnerCannotCallReddit(self):
        from tests.test_reddit_pm_dispatcher import FakeStore, makeClaim
        from reddit.reddit_pm_transport import RedditPmAttemptResult, accepted
        store = FakeStore(makeClaim())
        store.prepareAttempt = Mock(side_effect=helper.StaleDeliveryOwner())
        adapter = Mock(return_value=RedditPmAttemptResult(accepted, "accepted"))
        result = queue.dispatchOne(storeFactory=lambda: store, attemptAdapter=adapter)
        self.assertEqual("stale", result.kind)
        adapter.assert_not_called()

    def testExpiredHeadIsReportedWithoutProviderAndDrainContinuesBoundedly(self):
        from tests.test_reddit_pm_dispatcher import FakeStore, makeClaim
        from reddit.reddit_pm_transport import RedditPmAttemptResult, accepted
        expired = FakeStore(dict(makeClaim(), state="expired"))
        current = FakeStore(makeClaim(deliveryId=32))
        current.prepareAttempt = Mock(return_value=True)
        stores = iter([expired, current])
        adapter = Mock(return_value=RedditPmAttemptResult(accepted, "accepted"))
        output = []
        code = queue.dispatchCommandMain(storeFactory=lambda: next(stores),
                                        attemptAdapter=adapter, maxItems=2, output=output.append)
        self.assertEqual(0, code)
        self.assertEqual(["claim"], expired.calls)
        adapter.assert_called_once_with(current.claim["payload"])
        self.assertIn("drain_count=2", output[0])

    def testExpiredEventIsNotAcceptedTerminalOrQuarantine(self):
        from roundup import reddit_pm_metrics as metrics
        result = queue.DispatchResult("expired", 31, committed=True)
        self.assertIn("expired", metrics.EVENT_IDENTIFIERS)
        self.assertEqual(("expired",), metrics.eventsForDispatchResult(result))


class DeadlinePreSendStoreTest(unittest.TestCase):
    def testGateUsesDatabaseTimeAndFencedExpiry(self):
        self.assertTrue(callable(getattr(helper.RedditPmDeliveryStore, "prepareAttempt", None)))
        for now, allowed in (("2026-10-05T08:59:59+00:00", True),
                             ("2026-10-05T09:00:00+00:00", False)):
            with self.subTest(now=now):
                cursor = DeadlineCursor(now=now)
                cursor.fetchoneResponses = [("claimed", "owner", True, 1)]
                connection = FakeConnection([cursor])
                self.assertEqual(allowed, helper.RedditPmDeliveryStore(connection).prepareAttempt(31, "owner"))
                if not allowed:
                    query, data = next((q, d) for q, d in cursor.executed if "SET state = 'expired'" in q)
                    self.assertIn("owner_token = %s::uuid", query)
                    self.assertIn("claim_expires_at > clock_timestamp()", query)
                    self.assertEqual((31, "owner"), data)
                connection.commit.assert_called_once_with()

    def testGateRejectsWrongOwnerExpiredLeaseOrFinalizing(self):
        self.assertTrue(callable(getattr(helper.RedditPmDeliveryStore, "prepareAttempt", None)))
        for row in (("claimed", "other", True, 1), ("claimed", "owner", False, 1),
                    ("finalizing", "owner", True, 1), None):
            with self.subTest(row=row):
                cursor = FakeCursor(fetchoneResponses=[row])
                connection = FakeConnection([cursor])
                with self.assertRaises(helper.StaleDeliveryOwner):
                    helper.RedditPmDeliveryStore(connection).prepareAttempt(31, "owner")
                self.assertFalse(any(q.startswith("UPDATE") for q, d in cursor.executed))
                connection.rollback.assert_called_once_with()


class DeadlinePersistenceTest(unittest.TestCase):
    def testExpiredTombstonesAreExcludedFromFifoAndActiveMetrics(self):
        cursor = FakeCursor(fetchoneResponses=[None])
        helper.RedditPmDeliveryStore(FakeConnection([cursor])).claimHead()
        query = next(q for q, d in cursor.executed if "LIMIT 1" in q)
        self.assertIn("'expired'", query)
        cursor = FakeCursor(fetchoneResponses=[(0, 0, 0, 1), None])
        result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).getQueueStatus()
        self.assertEqual(1, result.get("expiredCount"))
        for query, data in cursor.executed:
            if "LIMIT 1" in query or "count(*) FILTER" in query:
                self.assertIn("'expired'", query)

    def testExpiredProducerReplayIsNotReportedAsActiveOrSent(self):
        from roundup import reddit_pm_metrics as metrics
        cursor = FakeCursor(
            fetchallResponses=[[(7, None)], [(7, 31)], [(7,)]],
            fetchoneResponses=[(31, "reader", "subject", "body", "daily", "good", 1, "expired",
                                "subredditsummarybot")],
        )
        result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [7])
        self.assertEqual({"id": 31, "state": "expired", "existing": True,
                          "senderKey": "subredditsummarybot"}, result)
        self.assertFalse(any(q.startswith("INSERT") for q, d in cursor.executed))
        self.assertEqual("enqueue-already-expired", metrics.eventForProducerResult(dict(result, kind="enqueued")))

    def testProducerSummaryClassifiesTombstoneAsExpiredNotActive(self):
        from roundup.producer_observability import ProducerReport
        from types import SimpleNamespace
        config = SimpleNamespace(config_id=7)
        report = ProducerReport("weekly", datetime.date(2026, 10, 4), logger=lambda event: None)
        report.establish([config])
        report.committed(config, {"kind": "enqueued", "existing": True, "state": "expired"})
        self.assertEqual({0: "expired"}, report.terminals)
        self.assertFalse(report.integrityFailure)

    def testExpiredTombstoneCannotBeOperatorRequeued(self):
        cursor = FakeCursor(fetchoneResponses=[("expired", None, None)])
        connection = FakeConnection([cursor])
        with self.assertRaises(helper.InvalidDeliveryState):
            helper.RedditPmDeliveryStore(connection).requeueDelivery(31)
        self.assertFalse(any(q.startswith("UPDATE") for q, d in cursor.executed))
        connection.rollback.assert_called_once_with()


    def testMigrationAllowsDistinctExpiredStateWithoutChangingRoundupEnum(self):
        from pathlib import Path
        path = Path(__file__).resolve().parents[2] / "sql/2026-10-04-reddit-pm-send-deadline.sql"
        self.assertTrue(path.exists(), "expired queue state requires a migration")
        sql = path.read_text()
        self.assertIn("'expired'", sql)
        self.assertIn("reddit_pm_delivery_state_check", sql)
        self.assertNotIn("ALTER TYPE", sql)
        self.assertIn("BEGIN;", sql)
        self.assertIn("COMMIT;", sql)


class DeadlineStoreDispatchSeamTest(unittest.TestCase):
    def testRealStoreExpirySkipsProviderAndExpiredOnlyDrainIsBounded(self):
        cursors = []
        def factory():
            cursor = DeadlineCursor()
            cursors.append(cursor)
            return helper.RedditPmDeliveryStore(FakeConnection([cursor]))
        adapterFactory = Mock()
        output = []
        code = queue.dispatchCommandMain(storeFactory=factory, productionCheck=lambda: True,
                                        attemptAdapterFactory=adapterFactory, maxItems=2,
                                        output=output.append)
        self.assertEqual(queue.EXIT_EXPIRED, code)
        adapterFactory.assert_not_called()
        self.assertEqual(2, len(cursors))
        self.assertIn("drain_count=2", output[0])
        self.assertIn("drain_last_result=expired", output[0])

    def testRealStoreGateCanExpireAfterClaimBeforeProvider(self):
        claimCursor = DeadlineCursor(future=False, now="2026-10-05T08:59:59+00:00")
        gateCursor = DeadlineCursor()
        gateCursor.fetchoneResponses = [("claimed", "owner", True, 1)]
        connection = FakeConnection([claimCursor, gateCursor])
        store = helper.RedditPmDeliveryStore(connection)
        adapter = Mock()
        result = queue.dispatchOne(storeFactory=lambda: store, attemptAdapter=adapter)
        self.assertEqual("expired", result.kind)
        adapter.assert_not_called()
        self.assertEqual(2, connection.commit.call_count)
        self.assertFalse(any("sent_messages" in q for q, d in gateCursor.executed))

    def testFencedExpiryFailureRollsBackAndDoesNotSend(self):
        class LostFenceCursor(DeadlineCursor):
            def execute(self, query, data=None):
                super().execute(query, data)
                if "SET state = 'expired'" in query:
                    self.routed = None
                    self.fetchoneResponses = [None]
        claimCursor = DeadlineCursor(future=False, now="2026-10-05T08:59:59+00:00")
        gateCursor = LostFenceCursor()
        gateCursor.fetchoneResponses = [("claimed", "owner", True, 1)]
        connection = FakeConnection([claimCursor, gateCursor])
        adapter = Mock()
        result = queue.dispatchOne(
            storeFactory=lambda: helper.RedditPmDeliveryStore(connection), attemptAdapter=adapter)
        self.assertEqual("stale", result.kind)
        adapter.assert_not_called()
        self.assertEqual(1, connection.commit.call_count)
        self.assertGreaterEqual(connection.rollback.call_count, 1)

    def testExpiryCommitFailureIsErrorNotAcceptedAndNeverSends(self):
        connection = FakeConnection([DeadlineCursor()])
        connection.commit.side_effect = RuntimeError("commit failed")
        adapter = Mock()
        with self.assertLogs(queue.logger, level="ERROR"):
            result = queue.dispatchOne(
                storeFactory=lambda: helper.RedditPmDeliveryStore(connection), attemptAdapter=adapter)
        self.assertEqual("error", result.kind)
        self.assertFalse(result.committed)
        adapter.assert_not_called()


class DeadlineMigrationConstraintTest(unittest.TestCase):
    def testMigrationStateAndExistingFenceChecksAcceptOnlyUnownedExpiredTombstone(self):
        from pathlib import Path
        import re
        import sqlite3
        root = Path(__file__).resolve().parents[2]
        old = (root / "sql/2026-09-22-reddit-pm-delivery-queue.sql").read_text()
        new = (root / "sql/2026-10-04-reddit-pm-send-deadline.sql").read_text()
        stateCheck = re.search(r"CHECK \(state IN \([^;]+", new).group(0).strip()
        checks = [stateCheck]
        for name, following in (("claim", "finalization"), ("finalization", "failure")):
            expression = old.split("CONSTRAINT reddit_pm_delivery_" + name + "_check ", 1)[1]
            checks.append(expression.split("CONSTRAINT reddit_pm_delivery_" + following + "_check", 1)[0].rstrip().rstrip(","))
        expression = old.split("CONSTRAINT reddit_pm_delivery_quarantine_check ", 1)[1]
        checks.append(expression.split("\n        );", 1)[0].strip())
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE queue (state TEXT NOT NULL, owner_token TEXT, claim_expires_at TEXT, "
                   "finalization_outcome TEXT, attempt_count INTEGER, quarantined_at TEXT, " +
                   ", ".join(checks) + ")")
        db.execute("INSERT INTO queue VALUES ('expired', NULL, NULL, NULL, 1, NULL)")
        for values in (("expired", "owner", "expiry", None, 1, None),
                       ("expired", None, None, "accepted", 1, None),
                       ("expired", None, None, None, 3, "quarantined"),
                       ("invalid_state", None, None, None, 1, None)):
            with self.subTest(values=values), self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO queue VALUES (?, ?, ?, ?, ?, ?)", values)


if __name__ == "__main__":
    unittest.main()
