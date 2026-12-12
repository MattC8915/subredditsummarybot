"""Dispatch identity contracts through the real store and offline SQL boundary."""
import datetime
import unittest
from unittest.mock import Mock, patch

from db import reddit_pm_delivery_db_helper as helper
from tests.test_reddit_pm_delivery_db_helper import FakeConnection, FakeCursor

ORIGINAL = "subredditsummarybot"
SECOND = "summarybot-delivery"
DAY = datetime.date(2026, 10, 8)
NOW = datetime.datetime(2026, 10, 8, tzinfo=datetime.timezone.utc)


class IdentityMemoryConnection:
    """One-row transaction model, NOT a PostgreSQL or migration emulator.

    Every operation still goes through RedditPmDeliveryStore. The shared durable
    dict survives connection replacement; failed commits can persist or roll back.
    """
    def __init__(self, durable):
        durable.setdefault("safe", not durable["locked"])
        durable.setdefault("selected", durable["sender"])
        self.durable = durable
        self.pending = dict(durable)
        self.commitOutcome = "confirmed"
        self.executed = []
        self.autocommit = None

    def cursor(self):
        return IdentityMemoryCursor(self)

    def commit(self):
        if self.commitOutcome != "rollback_unknown":
            self.durable.update(self.pending)
        if self.commitOutcome != "confirmed":
            raise RuntimeError("unknown commit outcome")

    def rollback(self):
        self.pending = dict(self.durable)

    def close(self):
        pass


class IdentityMemoryCursor:
    def __init__(self, connection):
        self.connection = connection
        self.response = None

    def execute(self, query, data=None):
        self.connection.executed.append((query, data))
        row = self.connection.pending
        self.response = None
        if query.startswith("BEGIN"):
            self.connection.pending = dict(self.connection.durable)
        elif query.startswith("SELECT set_config"):
            pass
        elif "array_agg(roundup.date)" in query:
            self.response = ([DAY], NOW)
        elif query.startswith("SELECT state, owner_token::text") and 'recipient, sender_key' in query:
            self.response = (row['state'], row['owner'], row['live'], 'reader',
                             row['sender'], row['locked'])
        elif query.startswith("SELECT state, owner_token::text"):
            self.response = (row["state"], row["owner"], row["live"], 1,
                             row["sender"], row["locked"], row["safe"])
        elif query.startswith("SELECT recipient_key"):
            self.response = ("reader", row["selected"], row.get("rejected", []), None, False)
        elif query.startswith("SELECT state, owner_token, claim_expires_at"):
            self.response = (row["state"], row["owner"], "expiry" if row["owner"] else None)
        elif query.startswith("SELECT delivery.id"):
            self.response = (31, "reader", "subject", "body", "daily", "good", row["state"],
                             row["attempts"], row.get("rates", 0), row["live"], False, 1, 1,
                             row["state"] == "claimed" and not row["live"], False, None)
        elif query.startswith('UPDATE public.reddit_pm_recipient SET sender_key'):
            row.update(selected=data[0], rejected=data[1])
            self.response = (None,)
        elif 'SET sender_key = %s, fallback_safe = %s' in query:
            self._requireFence(query)
            if self._owned(data[-2]) and row['sender'] == data[-1]:
                row.update(sender=data[0], safe=data[1], state=data[2])
                self.response = (31,)
        elif "SET sender_locked = TRUE" in query:
            self._requireFence(query)
            assert "sender_key = %s" in query and "clock_timestamp() < %s" in query
            deliveryId, owner, sender, deadline = data
            if self._owned(owner) and row["sender"] == sender and NOW < deadline:
                row["locked"] = True
                row["safe"] = False
                self.response = (31,)
        elif "state = CASE WHEN state = 'finalizing'" in query:
            assert "sender_key, sender_locked" in query.split("RETURNING")[1]
            row.update(state="claimed", owner=data[3], live=True)
            if not row["locked"]:
                row["sender"] = data[2]
            self.response = (31, "reader", "subject", "body", "daily", "good", "claimed",
                             row["attempts"], row.get("rates", 0), row["owner"], "expiry", None,
                             row["sender"], row["locked"], row["safe"])
        elif "SET state = 'retryable', owner_token = NULL" in query:
            self._requireFence(query)
            assert query.split(' SET ', 1)[1].split(' WHERE ', 1)[0] == (
                "state = 'retryable', owner_token = NULL, claim_expires_at = NULL")
            if self._owned(data[-1]):
                row.update(state="retryable", owner=None, live=False)
                self.response = (31, "retryable", row["attempts"], row.get("rates", 0))
        elif "SET state = 'expired'" in query:
            if "owner_token = %s::uuid" not in query or self._owned(data[-1]):
                row.update(state="expired", owner=None, live=False)
                self.response = (31,)
        elif "SET state = 'pending'" in query:
            assert "sender_" not in query
            row.update(state="pending", owner=None, live=False, attempts=0)
            self.response = (31, "pending", 0)
        elif "attempt_count = attempt_count + 1" in query:
            self._requireFence(query)
            assert "sender_" not in query
            if self._owned(data[-1]):
                row["attempts"] += 1
                row.update(state="quarantined" if row["attempts"] >= 3 else "retryable",
                           owner=None, live=False)
                self.response = (31, row["state"], row["attempts"], row.get("rates", 0))
        elif "rate_limit_count = rate_limit_count + 1" in query:
            self._requireFence(query)
            assert "sender_" not in query
            if self._owned(data[-1]):
                row.update(state="retryable", owner=None, live=False)
                self.response = (31, "retryable", row["attempts"], 1)
        else:
            raise AssertionError("Unsupported SQL in identity transaction model: " + query)

    def _owned(self, owner):
        row = self.connection.pending
        return row["state"] == "claimed" and row["owner"] == owner and row["live"]

    @staticmethod
    def _requireFence(query):
        assert "state = 'claimed'" in query
        assert "owner_token = %s::uuid" in query
        assert "claim_expires_at > clock_timestamp()" in query

    def fetchone(self):
        return self.response

    def close(self):
        pass


@patch.dict("os.environ", {"REDDIT_PM_ENABLED_SENDERS": ORIGINAL + "," + SECOND})
class IdentityRecoveryTest(unittest.TestCase):
    """Both senders are enabled: saved routing is honored exactly."""
    @staticmethod
    def newRow():
        return dict(state="claimed", owner="owner", live=True, sender=ORIGINAL,
                    locked=False, safe=True, selected=SECOND, attempts=0)

    def testUnknownPinCommitSendsNothingAndRestartHonorsBothDurableOutcomes(self):
        for outcome, locked in (("commit_unknown", True), ("rollback_unknown", False)):
            with self.subTest(outcome=outcome):
                durable = dict(self.newRow(), sender=SECOND)
                connection = IdentityMemoryConnection(durable)
                store = helper.RedditPmDeliveryStore(connection)
                self.assertEqual((SECOND, False), (durable["sender"], durable["locked"]))
                connection.commitOutcome = outcome
                requests = []
                with self.assertRaises(RuntimeError):
                    if store.pinSenderForCompose(31, "owner", SECOND):
                        requests.append("request-io")
                self.assertEqual([], requests)
                self.assertEqual((SECOND, locked), (durable["sender"], durable["locked"]))
                store.close()
                durable["live"] = False  # Simulate elapsed lease, not another worker.
                restart = helper.RedditPmDeliveryStore(IdentityMemoryConnection(durable))
                claim = restart.claimHead()
                self.assertEqual(SECOND, claim["senderKey"])
                self.assertIs(locked, claim["senderLocked"])
                self.assertTrue(claim["tookOverExpiredClaim"])
                with self.assertRaises(helper.StaleDeliveryOwner):
                    restart.pinSenderForCompose(31, claim["ownerToken"], ORIGINAL)
                self.assertEqual((SECOND, locked), (durable["sender"], durable["locked"]))
                self.assertEqual({"fallbackSafe": not locked},
                                 restart.pinSenderForCompose(31, claim["ownerToken"], SECOND))

    def testPinBeforeHttpCrashKeepsIdentityAcrossRetryQuarantineAndRequeue(self):
        durable = dict(self.newRow(), sender=SECOND)
        store = helper.RedditPmDeliveryStore(IdentityMemoryConnection(durable))
        self.assertTrue(store.pinSenderForCompose(31, "owner", SECOND))
        store.close()
        durable["live"] = False
        restart = helper.RedditPmDeliveryStore(IdentityMemoryConnection(durable))
        claim = restart.claimHead()
        self.assertTrue(claim["senderLocked"])
        for expected in ("retryable", "retryable", "quarantined"):
            result = restart.recordFailure(31, claim["ownerToken"], "indeterminate")
            self.assertEqual(expected, result["state"])
            self.assertEqual((SECOND, True), (durable["sender"], durable["locked"]))
            if expected != "quarantined":
                claim = restart.claimHead()
        self.assertEqual("pending", restart.requeueDelivery(31)["state"])
        self.assertEqual(0, durable["attempts"])
        claim = restart.claimHead()
        self.assertTrue(claim["senderLocked"])
        self.assertFalse(claim["fallbackSafe"])
        self.assertEqual(SECOND, claim["senderKey"])
        with self.assertRaises(helper.StaleDeliveryOwner):
            restart.pinSenderForCompose(31, claim["ownerToken"], ORIGINAL)
        self.assertEqual((SECOND, True, False),
                         (durable["sender"], durable["locked"], durable["safe"]))

    def testClaimBeforePinCrashRetainsSavedRecipientIdentity(self):
        durable = dict(self.newRow(), state="pending", owner=None, live=False)
        store = helper.RedditPmDeliveryStore(IdentityMemoryConnection(durable))
        firstClaim = store.claimHead()
        self.assertEqual((SECOND, False), (durable["sender"], durable["locked"]))
        store.close()
        durable["live"] = False
        restart = helper.RedditPmDeliveryStore(IdentityMemoryConnection(durable))
        claim = restart.claimHead()
        self.assertFalse(claim["senderLocked"])
        self.assertTrue(claim["fallbackSafe"])
        self.assertEqual(SECOND, claim["senderKey"])
        self.assertTrue(claim["tookOverExpiredClaim"])
        self.assertNotEqual(firstClaim["ownerToken"], claim["ownerToken"])

    def testRateLimitKeepsPinAndDoesNotConsumeAttempt(self):
        durable = self.newRow()
        store = helper.RedditPmDeliveryStore(IdentityMemoryConnection(durable))
        self.assertTrue(store.pinSenderForCompose(31, "owner", ORIGINAL))
        store.deferRateLimit(31, "owner", 60, "http_429")
        self.assertEqual((ORIGINAL, True, 0),
                         (durable["sender"], durable["locked"], durable["attempts"]))

    def testWrongAccountCannotPassComposeGate(self):
        for locked in (False, True):
            durable = dict(self.newRow(), locked=locked)
            store = helper.RedditPmDeliveryStore(IdentityMemoryConnection(durable))
            with self.assertRaises(helper.StaleDeliveryOwner):
                store.pinSenderForCompose(31, "owner", SECOND)
            self.assertEqual((ORIGINAL, locked), (durable["sender"], durable["locked"]))


class ComposePinHttpSeamTest(unittest.TestCase):
    def testRealPrawGatePinsAfterAuthAndCommitFailureStartsNoCompose(self):
        from reddit import reddit_pm_transport as transport
        from tests.test_reddit_pm_attempt import RecordingSession
        for outcome in ("confirmed", "commit_unknown", "rollback_unknown"):
            with self.subTest(outcome=outcome):
                durable = IdentityRecoveryTest.newRow()
                connection = IdentityMemoryConnection(durable)
                connection.commitOutcome = outcome
                store = helper.RedditPmDeliveryStore(connection)
                events = []
                commit = connection.commit
                def recordCommit():
                    commit()
                    events.append("pin-confirmed")
                connection.commit = recordCommit
                test = self
                class Session(RecordingSession):
                    def request(self, method, url, **kwargs):
                        if url.endswith("/api/v1/access_token"):
                            test.assertFalse(durable["locked"])
                            events.append("auth")
                        elif url.endswith("/api/compose"):
                            test.assertTrue(durable["locked"])
                            events.append("compose")
                        return super().request(method, url, **kwargs)
                session = Session()
                client = transport.createRedditPmClient(
                    clientId="offline-client", clientSecret="offline-secret", username=ORIGINAL,
                    password="offline-password", userAgent="offline pin contract", session=session,
                    beforeCompose=lambda mayHaveSent: store.pinSenderForCompose(
                        31, "owner", ORIGINAL, expire=not mayHaveSent))
                payload = transport.RedditPmPayload("reader", "subject", "body")
                if outcome == "confirmed":
                    self.assertEqual("accepted", transport.attemptRedditPm(payload, client).outcome)
                    self.assertEqual(["auth", "pin-confirmed", "compose"], events)
                else:
                    with self.assertLogs(transport.logger, level="ERROR"), self.assertRaises(RuntimeError):
                        transport.attemptRedditPm(payload, client)
                    self.assertEqual(["auth"], events)
                self.assertIs(outcome != "rollback_unknown", durable["locked"])


class DispatchSenderStoreTest(unittest.TestCase):
    def testPreAdapterEligibilityDoesNotPin(self):
        cursor = FakeCursor(fetchoneResponses=[("claimed", "owner", True, 1), ([DAY], NOW)])
        self.assertIs(True, helper.RedditPmDeliveryStore(FakeConnection([cursor])).prepareAttempt(31, "owner"))
        self.assertFalse(any(q.startswith("UPDATE") for q, d in cursor.executed))

    def testPinningRejectsStaleMissingOrNonClaimedOwners(self):
        rows = [None, ("claimed", "other", True, 1, ORIGINAL, False),
                ("claimed", "owner", False, 1, ORIGINAL, False),
                ("finalizing", "owner", True, 1, ORIGINAL, True),
                ("pending", "owner", True, 1, ORIGINAL, False)]
        for row in rows:
            with self.subTest(row=row):
                cursor = FakeCursor(fetchoneResponses=[row])
                connection = FakeConnection([cursor])
                with self.assertRaises(helper.StaleDeliveryOwner):
                    helper.RedditPmDeliveryStore(connection).pinSenderForCompose(31, "owner", ORIGINAL)
                connection.commit.assert_not_called()
                connection.rollback.assert_called_once_with()
                self.assertFalse(any(q.startswith("UPDATE") for q, d in cursor.executed))

    def testLostUpdateFenceNeverGrantsComposePermission(self):
        cursor = FakeCursor(fetchoneResponses=[
            ("claimed", "owner", True, 1, ORIGINAL, False), ([DAY], NOW), None,
        ])
        connection = FakeConnection([cursor])
        with self.assertRaises(helper.StaleDeliveryOwner):
            helper.RedditPmDeliveryStore(connection).pinSenderForCompose(31, "owner", ORIGINAL)
        connection.commit.assert_not_called()
        connection.rollback.assert_called_once_with()

    def testExactDeadlineExpiresWithoutChangingSenderIdentity(self):
        cursor = FakeCursor(fetchoneResponses=[
            ("claimed", "owner", True, 1, ORIGINAL, False),
            ([DAY], helper.roundupSendDeadline(DAY)), (31,),
        ])
        connection = FakeConnection([cursor])
        result = helper.RedditPmDeliveryStore(connection).pinSenderForCompose(31, "owner", ORIGINAL)
        self.assertIs(False, result)
        updates = [q for q, d in cursor.executed if q.startswith("UPDATE")]
        self.assertEqual(1, len(updates))
        self.assertIn("SET state = 'expired'", updates[0])
        self.assertNotIn("sender_", updates[0])
        connection.commit.assert_called_once_with()

    def testComposeRetryAtDeadlineDoesNotEraseUncertainSend(self):
        cursor = FakeCursor(fetchoneResponses=[
            ("claimed", "owner", True, 1, SECOND, True),
            ([DAY], helper.roundupSendDeadline(DAY)),
        ])
        connection = FakeConnection([cursor])
        self.assertIs(False, helper.RedditPmDeliveryStore(connection).pinSenderForCompose(
            31, "owner", SECOND, expire=False))
        self.assertFalse(any(q.startswith("UPDATE") for q, d in cursor.executed))
        connection.commit.assert_called_once_with()

    def testAlreadyPinnedSameAccountMayPassAnotherComposeGate(self):
        cursor = FakeCursor(fetchoneResponses=[
            ("claimed", "owner", True, 1, SECOND, True, False), ([DAY], NOW), (31,),
        ])
        connection = FakeConnection([cursor])
        expected = {"fallbackSafe": False}
        self.assertEqual(expected, helper.RedditPmDeliveryStore(connection).pinSenderForCompose(31, "owner", SECOND))
        connection.commit.assert_called_once_with()

    def testMissingOriginalDatesFailClosedBeforePin(self):
        for dates in (None, [], [None], [DAY, DAY]):
            cursor = FakeCursor(fetchoneResponses=[
                ("claimed", "owner", True, 1, ORIGINAL, False), (dates, NOW),
            ])
            connection = FakeConnection([cursor])
            with self.subTest(dates=dates), self.assertRaises(helper.DeliveryCardinalityError):
                helper.RedditPmDeliveryStore(connection).pinSenderForCompose(31, "owner", ORIGINAL)
            connection.commit.assert_not_called()
            self.assertFalse(any(q.startswith("UPDATE") for q, d in cursor.executed))

    def testCommitExceptionPreventsDownstreamRequest(self):
        cursor = FakeCursor(fetchoneResponses=[
            ("claimed", "owner", True, 1, ORIGINAL, False), ([DAY], NOW), (31,),
        ])
        connection = FakeConnection([cursor])
        connection.commit.side_effect = RuntimeError("unknown commit")
        request = Mock()
        with self.assertRaises(RuntimeError):
            if helper.RedditPmDeliveryStore(connection).pinSenderForCompose(31, "owner", ORIGINAL):
                request()
        request.assert_not_called()
        connection.rollback.assert_called_once_with()
        self.assertTrue(cursor.closed)

    def testUnknownAccountCannotPinEvenBeforeDatabaseConstraint(self):
        cursor = FakeCursor(fetchoneResponses=[
            ("claimed", "owner", True, 1, ORIGINAL, False), ([DAY], NOW), (31,),
        ])
        connection = FakeConnection([cursor])
        with self.assertRaises(ValueError):
            helper.RedditPmDeliveryStore(connection).pinSenderForCompose(31, "owner", "unknown")
        self.assertEqual([], cursor.executed)

    def testComposeGateCommitsPinBeforeReturningPermission(self):
        self.assertTrue(callable(getattr(helper.RedditPmDeliveryStore, "pinSenderForCompose", None)),
                        "actual HTTP boundary requires a separate durable pin gate")
        cursor = FakeCursor(fetchoneResponses=[
            ("claimed", "owner", True, 1, SECOND, False, True), ([DAY], NOW), (31,),
        ])
        connection = FakeConnection([cursor])
        events = []
        connection.commit.side_effect = lambda: events.append("commit")
        store = helper.RedditPmDeliveryStore(connection)
        if store.pinSenderForCompose(31, "owner", SECOND):
            events.append("request-io")
        self.assertEqual(["commit", "request-io"], events)
        query, data = next((q, d) for q, d in cursor.executed if q.startswith("UPDATE"))
        self.assertIn("SET sender_locked = TRUE", query)
        self.assertIn("state = 'claimed'", query)
        self.assertIn("owner_token = %s::uuid", query)
        self.assertIn("sender_key = %s", query)
        self.assertIn("claim_expires_at > clock_timestamp()", query)
        self.assertIn("clock_timestamp() < %s", query)
        self.assertNotIn("SET sender_key", query)
        self.assertEqual((31, "owner", SECOND, helper.roundupSendDeadline(DAY)), data)
        connection.rollback.assert_not_called()
        self.assertTrue(cursor.closed)
