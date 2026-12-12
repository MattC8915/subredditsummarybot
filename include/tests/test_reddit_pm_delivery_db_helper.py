import datetime
import unittest
from unittest.mock import Mock

from db import reddit_pm_delivery_db_helper as helper


class FakeCursor:
    def __init__(self, fetchallResponses=None, fetchoneResponses=None):
        self.fetchallResponses = list(fetchallResponses or [])
        self.fetchoneResponses = list(fetchoneResponses or [])
        self.executed = []
        self.closed = False

    def execute(self, query, data=None):
        self.executed.append((query, data))

    def fetchall(self):
        return self.fetchallResponses.pop(0) if self.fetchallResponses else []

    def fetchone(self):
        return self.fetchoneResponses.pop(0) if self.fetchoneResponses else None

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursors=None):
        self.cursors = list(cursors or [])
        self.autocommit = None
        self.commit = Mock()
        self.rollback = Mock()
        self.close = Mock()

    def cursor(self):
        return self.cursors.pop(0)


class RedditPmDeliveryStoreTest(unittest.TestCase):
    def testStoreOwnsNonAutocommitConnectionAndClosesDeterministically(self):
        connection = FakeConnection()

        store = helper.RedditPmDeliveryStore(connection)
        store.close()

        self.assertFalse(connection.autocommit)
        connection.rollback.assert_called_once_with()
        connection.close.assert_called_once_with()
        cursor = FakeCursor()
        store = helper.RedditPmDeliveryStore(
            FakeConnection(), lockTimeoutMs=2100, statementTimeoutMs=31000,
            idleTransactionTimeoutMs=32000,
        )

        store._begin(cursor)

        self.assertEqual("BEGIN ISOLATION LEVEL READ COMMITTED", cursor.executed[0][0])
        settings = {
            data[0]: (query, data)
            for query, data in cursor.executed[1:]
        }
        self.assertIn("SELECT set_config('search_path', %s, true)",
                      [query for query, data in cursor.executed])
        self.assertEqual("public,pg_catalog", next(
            data[0] for query, data in cursor.executed if "'search_path'" in query
        ))
        self.assertEqual({"2100ms", "31000ms", "32000ms", "public,pg_catalog"},
                         set(settings))
        self.assertTrue(all("true" in query for query, data in cursor.executed[1:]))

    def testCloseAggregatesRollbackAndCloseFailuresWithoutLeakingDetails(self):
        cases = (
            (RuntimeError("rollback-secret"), None),
            (None, RuntimeError("close-secret")),
            (RuntimeError("rollback-secret"), RuntimeError("close-secret")),
        )
        for rollbackError, closeError in cases:
            with self.subTest(rollback=rollbackError is not None, close=closeError is not None):
                connection = FakeConnection()
                connection.rollback.side_effect = rollbackError
                connection.close.side_effect = closeError
                store = helper.RedditPmDeliveryStore(connection)

                with self.assertRaises(RuntimeError) as raised:
                    store.close()

                self.assertEqual(
                    "Failed to close Reddit PM delivery connection", str(raised.exception)
                )
                self.assertIsNone(raised.exception.__cause__)
                connection.rollback.assert_called_once_with()
                connection.close.assert_called_once_with()

    def testLongRoundupDiscoveryCensusAndExpectedCountApplyTransactionSafetyFirst(self):
        discovery = FakeCursor(fetchallResponses=[[]])
        discoveryStore = helper.RedditPmDeliveryStore(FakeConnection([discovery]))

        self.assertEqual(
            {"created": 0, "existing": 0, "skipped": 0, "failed": 0, "recipient_cooldown": 0},
            discoveryStore.enqueueReadyLongRoundupBatches(Mock()),
        )
        self.assertEqual("BEGIN ISOLATION LEVEL READ COMMITTED", discovery.executed[0][0])

        deliveryDate = Mock()
        deliveryDate.strftime.return_value = "wednesday"
        censusRow = (
            7, "reader", "python", "daily", None, None, None,
            17, "reader", "python", "daily", 12, "daily", True, False, False,
        )
        census = FakeCursor(fetchallResponses=[[censusRow]])
        expectedCount = FakeCursor(fetchoneResponses=[(1, False)])
        reconciliationStore = helper.RedditPmDeliveryStore(
            FakeConnection([census, expectedCount])
        )

        result = reconciliationStore.reconcileLongRoundupCutover(
            "preview", deliveryDate, "daily", 1, [], 12
        )

        self.assertEqual(1, result["created_candidates"])
        self.assertEqual("BEGIN ISOLATION LEVEL READ COMMITTED", census.executed[0][0])
        self.assertEqual("BEGIN ISOLATION LEVEL READ COMMITTED", expectedCount.executed[0][0])

    def testLongRoundupCandidateQueriesExcludeDeliveryConfigProvenanceBeforeAndAfterLock(self):
        cursor = FakeCursor(fetchallResponses=[[(17,)], [], []])
        store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))
        deliveryDate = Mock()
        deliveryDate.strftime.return_value = "wednesday"

        self.assertEqual("skipped", store._enqueueReadyLongRoundupBatch(
            "reader", deliveryDate
        ))

        candidateQueries = [
            query for query, data in cursor.executed
            if "SELECT roundup.id, roundup.subreddit" in query
        ]
        self.assertEqual(2, len(candidateQueries))
        self.assertTrue(all(
            "roundup.delivery_config_id IS NULL" in query
            for query in candidateQueries
        ))

    def testEnqueueLocksRoundupsInOrderAndCommitsCompleteBatch(self):
        cursor = FakeCursor(
            fetchallResponses=[[(7, None), (9, None)], []],
            fetchoneResponses=[("reader", "subredditsummarybot", [], None, False), (31, "pending")],
        )
        connection = FakeConnection([cursor])
        store = helper.RedditPmDeliveryStore(connection)

        delivery = store.enqueueDelivery(
            recipient="reader",
            subject="subject",
            body="body",
            cadence="mixed",
            successRoundupStatus="super_good",
            roundupIds=[9, 7],
        )

        self.assertEqual(31, delivery["id"])
        self.assertEqual("pending", delivery["state"])
        connection.commit.assert_called_once_with()
        lockIndex, (lockQuery, lockData) = next(
            (index, (query, data)) for index, (query, data) in enumerate(cursor.executed)
            if "FROM public.roundup" in query and "FOR UPDATE" in query
        )
        self.assertIn("ORDER BY roundup.id", lockQuery)
        self.assertNotIn("JOIN", lockQuery)
        self.assertEqual(([7, 9],), lockData)
        associationIndex, (activeQuery, activeData) = next(
            (index, (query, data)) for index, (query, data) in enumerate(cursor.executed)
            if "SELECT roundup_id, delivery_id" in query
        )
        self.assertLess(lockIndex, associationIndex)
        self.assertEqual(([7, 9],), activeData)
        associationQuery, associationData = next(
            (query, data) for query, data in cursor.executed
            if "INSERT INTO public.reddit_pm_delivery_roundup" in query
        )
        self.assertIn("unnest", associationQuery)
        self.assertEqual((31, [7, 9]), associationData)

    def testScheduledRoundupPersistsRoundupPostsAndDeliveryInOneCommit(self):
        post = Mock()
        post.getPostId.return_value = "post-1"
        post.getCommentId.return_value = None
        matcher = Mock(matcher_id=23)
        cursor = FakeCursor(
            fetchallResponses=[[(42, None)], []],
            fetchoneResponses=[(42,), None, (None,),
                               ("reader", "subredditsummarybot", [], None, False),
                               ("reader", "subredditsummarybot", [], None, False), (91, "pending")],
        )
        connection = FakeConnection([cursor])
        store = helper.RedditPmDeliveryStore(connection)

        result = store.persistScheduledRoundup(
            config=Mock(config_id=17, username="reader", subreddit="python",
                        frequency=Mock(value="daily")),
            matchingPosts={matcher: [post]},
            matchingComments={},
            recipient="reader",
            subject="subject",
            bodyFactory=lambda roundupId: "body-" + str(roundupId),
            cadence="daily",
            successRoundupStatus="good",
        )

        self.assertEqual({"roundupId": 42, "deliveryId": 91, "state": "pending",
                          "existing": False, "kind": "enqueued",
                          "senderKey": "subredditsummarybot"}, result)
        connection.commit.assert_called_once_with()
        connection.rollback.assert_not_called()
        queries = [query for query, data in cursor.executed]
        self.assertTrue(any("INSERT INTO roundup " in query for query in queries))
        self.assertTrue(any("INSERT INTO roundup_posts" in query for query in queries))
        self.assertTrue(any("INSERT INTO public.reddit_pm_delivery " in query for query in queries))
        self.assertTrue(any("INSERT INTO public.reddit_pm_delivery_roundup" in query
                            for query in queries))
        rerunCursor = FakeCursor(
            fetchoneResponses=[(42, False), (91, "pending", "subredditsummarybot")],
        )
        rerunConnection = FakeConnection([rerunCursor])
        rerunStore = helper.RedditPmDeliveryStore(rerunConnection)

        rerunResult = rerunStore.persistScheduledRoundup(
            config=Mock(config_id=17, username="reader", subreddit="python",
                        frequency=Mock(value="daily")),
            matchingPosts={},
            matchingComments={},
            recipient="reader",
            subject="subject",
            bodyFactory=lambda roundupId: None,
            cadence="daily",
            successRoundupStatus="good",
            deliveryDate=Mock(),
        )

        self.assertEqual({"roundupId": 42, "deliveryId": 91, "state": "pending",
                          "existing": True, "kind": "enqueued",
                          "senderKey": "subredditsummarybot"}, rerunResult)
        self.assertFalse(any("SET status" in query for query, data in rerunCursor.executed))
        rerunConnection.commit.assert_called_once_with()

    def testExactRerunResolvesExistingCompleteLogicalBatch(self):
        cursor = FakeCursor(
            fetchallResponses=[
                [(7, None), (9, None)],
                [(7, 31), (9, 31)],
                [(7,), (9,)],
            ],
            fetchoneResponses=[
                (31, "reader", "subject", "body", "mixed", "super_good", 2, "pending",
                 "subredditsummarybot"),
            ],
        )
        connection = FakeConnection([cursor])
        store = helper.RedditPmDeliveryStore(connection)

        delivery = store.enqueueDelivery(
            "reader", "subject", "body", "mixed", "super_good", [9, 7]
        )

        self.assertEqual({"id": 31, "state": "pending", "existing": True,
                          "senderKey": "subredditsummarybot"}, delivery)
        self.assertFalse(any(
            "INSERT INTO public.reddit_pm_delivery " in query
            for query, data in cursor.executed
        ))
        connection.commit.assert_called_once_with()

    def testClaimSelectsAbsoluteHeadBeforeEligibilityAndUsesFreshFence(self):
        cursor = FakeCursor(
            fetchoneResponses=[
                (31, "reader", "subject", "body", "mixed", "super_good",
                 "retryable", 1, 4, False, False, 2, 2, False),
                ([datetime.date(2026, 10, 4)] * 2,
                 datetime.datetime(2026, 10, 4, tzinfo=datetime.timezone.utc)),
                ("reader", "subredditsummarybot", [], None, False),
                (31, "reader", "subject", "body", "mixed", "super_good",
                 "claimed", 1, 4, "token", "expiry", None, "subredditsummarybot", True, False),
            ]
        )
        connection = FakeConnection([cursor])
        store = helper.RedditPmDeliveryStore(connection)

        delivery = store.claimHead()

        self.assertEqual(31, delivery["id"])
        self.assertEqual("token", delivery["ownerToken"])
        self.assertEqual(2, delivery["expectedAssociationCount"])
        self.assertFalse(delivery["tookOverExpiredClaim"])
        self.assertEqual("reader", delivery["payload"].recipient)
        with self.assertRaises(AttributeError):
            delivery["payload"].recipient = "changed"
        headQuery = next(query for query, data in cursor.executed if "LIMIT 1" in query)
        self.assertIn("state <> 'quarantined'", headQuery)
        self.assertNotIn("next_attempt_at <=", headQuery)
        self.assertNotIn("SKIP LOCKED", headQuery)
        self.assertIn("FOR UPDATE", headQuery)
        connection.commit.assert_called_once_with()

    def testExpiredClaimReportsTakeoverAndAssociationCount(self):
        cursor = FakeCursor(
            fetchoneResponses=[
                (31, "reader", "subject", "body", "daily", "good",
                 "claimed", 0, 0, False, False, 1, 1, True),
                ([datetime.date(2026, 10, 4)],
                 datetime.datetime(2026, 10, 4, tzinfo=datetime.timezone.utc)),
                ("reader", "subredditsummarybot", [], None, False),
                (31, "reader", "subject", "body", "daily", "good",
                 "claimed", 0, 0, "new-token", "new-expiry", None, "subredditsummarybot", True, False),
            ]
        )
        store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))

        delivery = store.claimHead()

        self.assertTrue(delivery["tookOverExpiredClaim"])
        self.assertEqual(1, delivery["expectedAssociationCount"])
        self.assertEqual("new-token", delivery["ownerToken"])

    def testExpiredFinalizingHeadIsClaimedForFinalizationOnlyWithoutPayload(self):
        cursor = FakeCursor(
            fetchoneResponses=[
                (31, "reader", "subject", "body", "daily", "good",
                 "finalizing", 2, 4, False, False, 1, 1, False, True,
                 "accepted"),
                (31, "reader", "subject", "body", "daily", "good",
                 "finalizing", 2, 4, "new-token", "new-expiry", "accepted", "subredditsummarybot", True, False),
            ]
        )
        store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))

        delivery = store.claimHead()

        self.assertTrue(delivery["finalizeOnly"])
        self.assertEqual("accepted", delivery["finalizationOutcome"])
        self.assertIsNone(delivery["payload"])
        self.assertFalse(delivery["tookOverExpiredClaim"])
        self.assertEqual(2, delivery["attemptCount"])
        updateQuery = next(query for query, data in cursor.executed
                           if "UPDATE public.reddit_pm_delivery" in query)
        self.assertIn("state = CASE WHEN state = 'finalizing'", updateQuery)
        self.assertNotIn("attempt_count = attempt_count + 1", updateQuery)

    def testClaimRejectsAssociationCountCorruptionBeforeReturningPayload(self):
        cursor = FakeCursor(fetchoneResponses=[
            (31, "reader", "subject", "body", "mixed", "super_good",
             "pending", 0, 0, False, False, 2, 1, False),
        ])
        connection = FakeConnection([cursor])
        store = helper.RedditPmDeliveryStore(connection)

        with self.assertRaises(helper.DeliveryCardinalityError):
            store.claimHead()

        self.assertFalse(any(
            "SET state = 'claimed'" in query for query, data in cursor.executed
        ))
        connection.rollback.assert_called_once_with()

    def testQueueStatusIsPayloadFreeAndExplainsBlockedHead(self):
        cursor = FakeCursor(
            fetchoneResponses=[
                (2, 1, 87, 0),
                (31, "retryable", 2, 5, "next", None, "server_error", False, True),
            ]
        )
        store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))

        status = store.getQueueStatus()

        self.assertEqual(2, status["activeCount"])
        self.assertEqual(1, status["quarantinedCount"])
        self.assertEqual(87, status["oldestActiveAgeSeconds"])
        self.assertEqual("deferred", status["head"]["condition"])
        self.assertNotIn("recipient", status["head"])
        self.assertNotIn("subject", status["head"])
        self.assertNotIn("body", status["head"])

    def testQueueStatusAllowListsFinalizingConditionsWithoutOutcome(self):
        cases = (
            (True, "finalizing"),
            (False, "finalize_recoverable"),
        )
        for leaseLive, expectedCondition in cases:
            with self.subTest(leaseLive=leaseLive):
                cursor = FakeCursor(
                    fetchoneResponses=[
                        (1, 0, 12, 0),
                        (31, "finalizing", 2, 4, "next", "expiry", None,
                         leaseLive, False),
                    ]
                )
                store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))

                status = store.getQueueStatus()

                self.assertEqual(expectedCondition, status["head"]["condition"])
                self.assertNotIn("finalizationOutcome", status["head"])

    def testFinalizationRejectsPersistedOutcomeMismatchBeforeWritingMarker(self):
        cursor = FakeCursor(
            fetchallResponses=[[(7,)], [(7, None)]],
            fetchoneResponses=[
                (31, "reader", "subject", "good", 1, "finalizing", "owner", True,
                 "noexist"),
            ],
        )
        connection = FakeConnection([cursor])
        store = helper.RedditPmDeliveryStore(connection)

        with self.assertRaises(helper.InvalidDeliveryState):
            store.finalizeDelivery(31, "owner", "accepted", 1)

        self.assertFalse(any(
            "INSERT INTO public.sent_messages" in query or
            "UPDATE public.roundup SET status" in query or
            "DELETE FROM public.reddit_pm_delivery" in query
            for query, data in cursor.executed
        ))
        connection.rollback.assert_called_once_with()

    def testAcceptedFinalizationReturnsDatabaseClockDrainDurationWithoutPayloadFields(self):
        cursor = FakeCursor(
            fetchallResponses=[[(7,)], [(7, None)], [(7,)], [(7,)]],
            fetchoneResponses=[
                (31, "reader", "subject", "good", 1, "finalizing", "owner", True,
                 "accepted"),
                (31, 17),
            ],
        )
        connection = FakeConnection([cursor])
        store = helper.RedditPmDeliveryStore(connection)

        result = store.finalizeDelivery(31, "owner", "accepted", 1)

        self.assertEqual(17, result["drainDurationSeconds"])
        deleteQuery = next(query for query, data in cursor.executed
                           if "DELETE FROM public.reddit_pm_delivery" in query)
        self.assertIn("clock_timestamp()", deleteQuery)
        self.assertIn("enqueued_at", deleteQuery)
        self.assertIn("GREATEST", deleteQuery)
        durationExpression = deleteQuery[deleteQuery.index("RETURNING"):].lower()
        for payloadField in ("recipient", "subject", "body"):
            self.assertNotIn(payloadField, durationExpression)
        connection.commit.assert_called_once_with()

    def testRecoveryLocksRoundupsBeforeClassifyingMissingDeliveryAsCommitted(self):
        cursor = FakeCursor(
            fetchallResponses=[[(7,)], [(7, "good")]],
            fetchoneResponses=[None],
        )
        connection = FakeConnection([cursor])
        store = helper.RedditPmDeliveryStore(connection)

        result = store.recoverFinalization(31, "owner", "accepted", 1)

        self.assertEqual({
            "deliveryId": 31,
            "roundupCount": 1,
            "drainDurationSeconds": None,
            "committed": True,
        }, result)
        roundupLockIndex = next(
            index for index, (query, data) in enumerate(cursor.executed)
            if "FROM public.roundup" in query and "FOR UPDATE" in query
        )
        deliveryLockIndex = next(
            index for index, (query, data) in enumerate(cursor.executed)
            if "FROM public.reddit_pm_delivery" in query and "FOR UPDATE" in query
        )
        self.assertLess(roundupLockIndex, deliveryLockIndex)
        self.assertFalse(any(
            "INSERT INTO public.sent_messages" in query or
            "UPDATE public.roundup SET status" in query or
            "DELETE FROM public.reddit_pm_delivery" in query
            for query, data in cursor.executed
        ))
        connection.commit.assert_called_once_with()

    def testRecoveryRequiresSameOwnerAndUnexpiredLease(self):
        cases = (
            ("other-owner", True),
            ("owner", False),
        )
        for actualOwner, leaseLive in cases:
            with self.subTest(actualOwner=actualOwner, leaseLive=leaseLive):
                cursor = FakeCursor(
                    fetchallResponses=[[(7,)], [(7, None)]],
                    fetchoneResponses=[(
                        31, "reader", "subject", "good", 1,
                        "claimed", actualOwner, leaseLive,
                    )],
                )
                connection = FakeConnection([cursor])
                store = helper.RedditPmDeliveryStore(connection)

                with self.assertRaises(helper.StaleDeliveryOwner):
                    store.recoverFinalization(31, "owner", "accepted", 1)

                connection.rollback.assert_called_once_with()
                connection.commit.assert_not_called()
                self.assertFalse(any(
                    "INSERT INTO public.sent_messages" in query or
                    "UPDATE public.roundup SET status" in query or
                    "DELETE FROM public.reddit_pm_delivery" in query
                    for query, data in cursor.executed
                ))

    def testRecoverFinalizingMarkerAtomicallyPersistsWhileFenceIsLive(self):
        cursor = FakeCursor(fetchoneResponses=[
            ("claimed", "owner", True, None, "expiry", 1, 0),
            (31, "finalizing", "accepted", "expiry", 1, 0),
        ])
        connection = FakeConnection([cursor])
        store = helper.RedditPmDeliveryStore(connection)

        result = store.recoverFinalizingMarker(31, "owner", "accepted")

        self.assertEqual("accepted", result["finalizationOutcome"])
        queries = [query for query, data in cursor.executed]
        selectIndex = next(index for index, query in enumerate(queries)
                           if "FOR UPDATE" in query)
        updateIndex = next(index for index, query in enumerate(queries)
                           if "SET state = 'finalizing'" in query)
        self.assertLess(selectIndex, updateIndex)
        connection.commit.assert_called_once_with()

    def testRecoverFinalizingMarkerRecognizesCommittedMarkerAfterLeaseExpiry(self):
        cursor = FakeCursor(fetchoneResponses=[
            ("finalizing", "other-owner", False, "accepted", "expired", 1, 0),
        ])
        connection = FakeConnection([cursor])
        store = helper.RedditPmDeliveryStore(connection)

        result = store.recoverFinalizingMarker(31, "owner", "accepted")

        self.assertEqual("accepted", result["finalizationOutcome"])
        self.assertEqual("other-owner", result["ownerToken"])
        self.assertFalse(any("UPDATE public.reddit_pm_delivery" in query
                             for query, data in cursor.executed))
        connection.commit.assert_called_once_with()

    def testMarkFinalizingPersistsCanonicalOutcomeWithoutExtendingLease(self):
        cursor = FakeCursor(fetchoneResponses=[
            (31, "finalizing", "accepted", "expiry", 2, 5),
        ])
        connection = FakeConnection([cursor])
        store = helper.RedditPmDeliveryStore(connection)

        result = store.markFinalizing(31, "owner", "accepted")

        self.assertEqual({
            "id": 31,
            "state": "finalizing",
            "finalizationOutcome": "accepted",
            "claimExpiresAt": "expiry",
            "attemptCount": 2,
            "rateLimitCount": 5,
        }, result)
        updateQuery, updateData = next(
            (query, data) for query, data in cursor.executed
            if "SET state = 'finalizing'" in query
        )
        self.assertIn("state = 'claimed'", updateQuery)
        self.assertIn("owner_token = %s::uuid", updateQuery)
        self.assertIn("claim_expires_at > clock_timestamp()", updateQuery)
        self.assertNotIn("claim_expires_at =", updateQuery)
        self.assertEqual(("accepted", 31, "owner"), updateData)
        connection.commit.assert_called_once_with()

    def testRateDeferIsFencedAndDoesNotConsumeAttemptBudget(self):
        cursor = FakeCursor(fetchoneResponses=[(31, "retryable", 2, 5)])
        connection = FakeConnection([cursor])
        store = helper.RedditPmDeliveryStore(connection)

        result = store.deferRateLimit(31, "owner", 5, "http_429")

        self.assertEqual({"id": 31, "state": "retryable", "attemptCount": 2,
                          "rateLimitCount": 5}, result)
        updateQuery, updateData = next(
            (query, data) for query, data in cursor.executed
            if "rate_limit_count = rate_limit_count + 1" in query
        )
        self.assertIn("owner_token = %s::uuid", updateQuery)
        self.assertIn("claim_expires_at > clock_timestamp()", updateQuery)
        self.assertNotIn("attempt_count = attempt_count + 1", updateQuery)
        self.assertEqual(5, updateData[0])

    def testThirdNonRateFailureQuarantinesAndClearsFence(self):
        cursor = FakeCursor(fetchoneResponses=[(31, "quarantined", 3, 5)])
        connection = FakeConnection([cursor])
        store = helper.RedditPmDeliveryStore(connection)

        result = store.recordFailure(31, "owner", "indeterminate")

        self.assertEqual("quarantined", result["state"])
        self.assertEqual(3, result["attemptCount"])
        query = next(query for query, data in cursor.executed
                     if "attempt_count = attempt_count + 1" in query)
        self.assertIn("CASE WHEN attempt_count + 1 >= 3", query)
        self.assertIn("owner_token = NULL", query)
        self.assertIn("quarantined_at", query)

    def testEmptyPayloadFieldsAreRejectedBeforeQueueWorkStarts(self):
        for fieldIndex in range(3):
            payload = ["reader", "subject", "body"]
            payload[fieldIndex] = ""
            connection = FakeConnection()
            store = helper.RedditPmDeliveryStore(connection)

            with self.subTest(fieldIndex=fieldIndex):
                with self.assertRaises(ValueError):
                    store.enqueueDelivery(
                        payload[0], payload[1], payload[2], "daily", "good", [7]
                    )
                connection.commit.assert_not_called()
                connection.rollback.assert_not_called()

    def testNullPayloadInvalidCadenceStatusAndIdsAreRejectedBeforeDatabaseUse(self):
        invalidCalls = [
            (None, "subject", "body", "daily", "good", [7]),
            ("reader", None, "body", "daily", "good", [7]),
            ("reader", "subject", None, "daily", "good", [7]),
            ("reader", "subject", "body", "hourly", "good", [7]),
            ("reader", "subject", "body", "daily", "posted", [7]),
            ("reader", "subject", "body", "daily", "good", []),
            ("reader", "subject", "body", "daily", "good", None),
            ("reader", "subject", "body", "daily", "good", [0]),
            ("reader", "subject", "body", "daily", "good", [-1]),
            ("reader", "subject", "body", "daily", "good", ["not-an-id"]),
        ]
        for arguments in invalidCalls:
            connection = FakeConnection()
            store = helper.RedditPmDeliveryStore(connection)
            with self.subTest(arguments=arguments):
                with self.assertRaises(ValueError):
                    store.enqueueDelivery(*arguments)
                connection.commit.assert_not_called()
                connection.rollback.assert_not_called()

    def testGoodDeliveryRejectsMoreThanOneDistinctRoundup(self):
        connection = FakeConnection()
        store = helper.RedditPmDeliveryStore(connection)

        with self.assertRaises(helper.DeliveryCardinalityError):
            store.enqueueDelivery(
                "reader", "subject", "body", "daily", "good", [7, 9]
            )

    def testDuplicateRoundupIdsAreDeliberatelyNormalizedToOneAssociation(self):
        cursor = FakeCursor(
            fetchallResponses=[[(7, None)], []],
            fetchoneResponses=[("reader", "subredditsummarybot", [], None, False), (31, "pending")],
        )
        connection = FakeConnection([cursor])
        store = helper.RedditPmDeliveryStore(connection)

        delivery = store.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [7, 7]
        )

        self.assertEqual(31, delivery["id"])
        associationQuery, associationData = next(
            (query, data) for query, data in cursor.executed
            if "INSERT INTO public.reddit_pm_delivery_roundup" in query
        )
        self.assertIn("unnest", associationQuery)
        self.assertEqual((31, [7]), associationData)


if __name__ == "__main__":
    unittest.main()
