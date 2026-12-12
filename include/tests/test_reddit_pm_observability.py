import datetime
import json
import logging
import unittest
from unittest.mock import Mock, call

import psycopg2

from reddit.reddit_pm_transport import RedditPmAttemptResult, accepted, rateLimited
from roundup import reddit_pm_delivery
from roundup import reddit_pm_metrics
from roundup import reddit_pm_queue


FIXED_NOW = datetime.datetime(2026, 9, 23, 12, 0, 0)
SECRET_SENTINELS = (
    "recipient-secret",
    "subject-secret",
    "body-secret",
    "username-secret",
    "subreddit-secret",
    "config-secret",
    "credential-secret",
)


class CapturingRecorder:
    def __init__(self, failure=None, on_record=None):
        self.failure = failure
        self.on_record = on_record
        self.batches = []

    def __call__(self, records):
        if self.on_record is not None:
            self.on_record(records)
        if self.failure is not None:
            raise self.failure
        self.batches.append(records)

    @property
    def records(self):
        return [record for batch in self.batches for record in batch]


class IntStatsRecorderTest(unittest.TestCase):
    def testCursorCloseFailureStillClosesConnection(self):
        connection = Mock()
        connection.cursor.return_value.close.side_effect = psycopg2.InterfaceError(
            "cursor close failed"
        )

        with self.assertRaises(psycopg2.InterfaceError):
            reddit_pm_metrics.recordToIntStats([], connectionFactory=lambda: connection)

        connection.commit.assert_called_once_with()
        connection.close.assert_called_once_with()

    def testSqlTimeoutRollsBackClosesAndDoesNotRetry(self):
        for operation, exceptionClass in (
                ("execute", psycopg2.errors.QueryCanceled),
                ("executemany", psycopg2.errors.QueryCanceled),
                ("executemany", psycopg2.errors.LockNotAvailable),
                ("commit", psycopg2.errors.QueryCanceled)):
            with self.subTest(operation=operation, exceptionClass=exceptionClass):
                connection = Mock()
                cursor = connection.cursor.return_value
                factory = Mock(return_value=connection)
                failure = exceptionClass("SQL timeout recipient-secret")
                target = connection if operation == "commit" else cursor
                getattr(target, operation).side_effect = failure

                with self.assertRaises(exceptionClass) as raised:
                    reddit_pm_metrics.recordToIntStats(
                        [{"date": FIXED_NOW, "stat_category": "sub_requests",
                          "value": 1, "identifier": "accepted"}],
                        connectionFactory=factory,
                    )

                self.assertIs(failure, raised.exception)
                factory.assert_called_once_with()
                getattr(target, operation).assert_called_once()
                self.assertEqual([
                    call.rollback(), call.cursor().close(), call.close(),
                ], connection.mock_calls[-3:])
                if operation != "commit":
                    connection.commit.assert_not_called()
                if operation == "execute":
                    cursor.executemany.assert_not_called()

    def testCursorSetupFailureStillRollsBackAndClosesConnection(self):
        connection = Mock()
        failure = psycopg2.OperationalError("cursor setup failed")
        connection.cursor.side_effect = failure

        with self.assertRaises(psycopg2.OperationalError) as raised:
            reddit_pm_metrics.recordToIntStats([], connectionFactory=lambda: connection)

        self.assertIs(failure, raised.exception)
        self.assertEqual([
            call.cursor(), call.rollback(), call.close(),
        ], connection.mock_calls)

    def testTransactionLocalTimeoutsPrecedeInsertAndCommit(self):
        connection = Mock()
        factory = Mock(return_value=connection)
        records = [{
            "date": FIXED_NOW, "stat_category": "sub_requests",
            "value": 1, "identifier": "accepted",
        }]

        reddit_pm_metrics.recordToIntStats(records, connectionFactory=factory)

        factory.assert_called_once_with()
        self.assertEqual([
            call.cursor(),
            call.cursor().execute("SET LOCAL statement_timeout = %s", (1000,)),
            call.cursor().execute("SET LOCAL lock_timeout = %s", (250,)),
            call.cursor().executemany(
                "INSERT INTO public.int_stats (date, stat_category, value, identifier) "
                "VALUES (%s, %s::stat_category, %s, %s)",
                [(FIXED_NOW, "sub_requests", 1, "accepted")],
            ),
            call.commit(),
            call.cursor().close(),
            call.close(),
        ], connection.mock_calls)


class QueueMetricsContractTest(unittest.TestCase):
    def testDefaultMetricClockRecordsAwareUtcInstants(self):
        recorder = CapturingRecorder()
        before = datetime.datetime.now(datetime.timezone.utc)

        reddit_pm_metrics.QueueMetrics(recorder).recordEvent("accepted")

        after = datetime.datetime.now(datetime.timezone.utc)
        recordDate = recorder.records[0]["date"]
        self.assertEqual(datetime.timezone.utc, recordDate.tzinfo)
        self.assertLessEqual(before, recordDate)
        self.assertLessEqual(recordDate, after)

    def buildMetrics(self, recorder=None):
        return reddit_pm_metrics.QueueMetrics(
            recorder=recorder or CapturingRecorder(),
            clock=lambda: FIXED_NOW,
        )

    def testRequiredEventsAndNarrowOperationalEventsAreAllowlisted(self):
        required = {
            "enqueue-created",
            "enqueue-already-active",
            "producer-handoff-failure",
            "accepted",
            "terminal",
            "http-429-deferred",
            "reddit-ratelimit-deferred",
            "retryable",
            "indeterminate",
            "takeover",
            "quarantined",
            "stale-finalization",
            "operator-requeue-success",
            "operator-requeue-refused",
        }
        self.assertTrue(required.issubset(reddit_pm_metrics.EVENT_IDENTIFIERS))
        self.assertTrue({"no-work", "dispatcher-error", "validation-failure"}.issubset(
            reddit_pm_metrics.EVENT_IDENTIFIERS
        ))

    def testDispatchOutcomesMapToExactlyOneAllowlistedEvent(self):
        cases = [
            (reddit_pm_queue.DispatchResult("accepted", 1), "accepted"),
            (reddit_pm_queue.DispatchResult("terminal", 1), "terminal"),
            (reddit_pm_queue.DispatchResult("deferred", 1, detail="http_429"),
             "http-429-deferred"),
            (reddit_pm_queue.DispatchResult("deferred", 1, detail="reddit_ratelimit"),
             "reddit-ratelimit-deferred"),
            (reddit_pm_queue.DispatchResult("retry_scheduled", 1, detail="transient"),
             "retryable"),
            (reddit_pm_queue.DispatchResult("retry_scheduled", 1, detail="indeterminate"),
             "indeterminate"),
            (reddit_pm_queue.DispatchResult("takeover", 1, detail="takeover"), "takeover"),
            (reddit_pm_queue.DispatchResult("quarantined", 1, detail="transient"),
             "quarantined"),
            (reddit_pm_queue.DispatchResult("quarantined", 1, detail="indeterminate"),
             "indeterminate"),
            (reddit_pm_queue.DispatchResult("quarantined", 1, detail="takeover"), "takeover"),
            (reddit_pm_queue.DispatchResult("stale", 1), "stale-finalization"),
            (reddit_pm_queue.DispatchResult("no_work", None), "no-work"),
            (reddit_pm_queue.DispatchResult("validation_failure", None),
             "validation-failure"),
            (reddit_pm_queue.DispatchResult("error", None), "dispatcher-error"),
        ]
        for result, expected in cases:
            with self.subTest(result=result):
                event = reddit_pm_metrics.eventForDispatchResult(result)
                self.assertEqual(expected, event)
                self.assertIn(event, reddit_pm_metrics.EVENT_IDENTIFIERS)

    def testAcceptedAndTerminalRecordOutcomePlusDrainDurationMeasurement(self):
        status = {
            "activeCount": 0,
            "quarantinedCount": 0,
            "oldestActiveAgeSeconds": 0,
            "head": None,
        }
        for kind, duration in (("accepted", 17), ("terminal", 23)):
            recorder = CapturingRecorder()
            metrics = self.buildMetrics(recorder)
            result = reddit_pm_queue.DispatchResult(
                kind, 31, drainDurationSeconds=duration, committed=True
            )

            with self.subTest(kind=kind):
                metrics.recordDispatch(result, status)
                identifiers = [record["identifier"] for record in recorder.records]
                self.assertEqual(1, identifiers.count(kind))
                self.assertEqual(1, identifiers.count("queue-drain-duration-seconds"))
                durationRecord = next(
                    record for record in recorder.records
                    if record["identifier"] == "queue-drain-duration-seconds"
                )
                self.assertEqual(duration, durationRecord["value"])
                serialized = json.dumps(recorder.records, default=str).lower()
                for secret in SECRET_SENTINELS:
                    self.assertNotIn(secret, serialized)

    def testDispatchEventsRecordOutcomesAtOriginalDatesWithoutSnapshot(self):
        recorder = CapturingRecorder()
        metrics = self.buildMetrics(recorder)
        resultDate = FIXED_NOW - datetime.timedelta(hours=1)
        results = [
            reddit_pm_queue.DispatchResult(
                "terminal", 31, drainDurationSeconds=23, committed=True
            ),
            reddit_pm_queue.DispatchResult("quarantined", 32, detail="transient"),
        ]

        metrics.recordDispatchEvents(results, resultDates=[resultDate, FIXED_NOW])

        self.assertEqual(1, len(recorder.batches))
        self.assertEqual([
            ("terminal", 1, resultDate),
            ("queue-drain-duration-seconds", 23, resultDate),
            ("retryable", 1, FIXED_NOW),
            ("quarantined", 1, FIXED_NOW),
        ], [
            (record["identifier"], record["value"], record["date"])
            for record in recorder.records
        ])

    def testDispatchBatchRecordsAllOutcomesWithOneSnapshot(self):
        status = {
            "activeCount": 0,
            "quarantinedCount": 0,
            "oldestActiveAgeSeconds": 0,
            "head": None,
        }
        recorder = CapturingRecorder()
        metrics = self.buildMetrics(recorder)
        results = [
            reddit_pm_queue.DispatchResult(
                "accepted", 31, drainDurationSeconds=17, committed=True
            ),
            reddit_pm_queue.DispatchResult(
                "terminal", 32, drainDurationSeconds=23, committed=True
            ),
            reddit_pm_queue.DispatchResult("no_work", None),
        ]

        metrics.recordDispatchBatch(
            results,
            status,
            resultDates=[FIXED_NOW, FIXED_NOW + datetime.timedelta(days=1), FIXED_NOW],
        )

        identifiers = [record["identifier"] for record in recorder.records]
        self.assertEqual(1, identifiers.count("accepted"))
        self.assertEqual(1, identifiers.count("terminal"))
        self.assertEqual(1, identifiers.count("no-work"))
        self.assertEqual(2, identifiers.count("queue-drain-duration-seconds"))
        self.assertEqual(1, identifiers.count("queue-active-count"))
        self.assertEqual(1, identifiers.count("queue-head-none"))
        durationRecords = [
            record for record in recorder.records
            if record["identifier"] == "queue-drain-duration-seconds"
        ]
        self.assertEqual(FIXED_NOW, durationRecords[0]["date"])
        self.assertEqual(
            FIXED_NOW + datetime.timedelta(days=1), durationRecords[1]["date"]
        )
        acceptedRecord = next(
            record for record in recorder.records if record["identifier"] == "accepted"
        )
        terminalRecord = next(
            record for record in recorder.records if record["identifier"] == "terminal"
        )
        noWorkRecord = next(
            record for record in recorder.records if record["identifier"] == "no-work"
        )
        self.assertEqual(FIXED_NOW, acceptedRecord["date"])
        self.assertEqual(FIXED_NOW + datetime.timedelta(days=1), terminalRecord["date"])
        self.assertEqual(FIXED_NOW, noWorkRecord["date"])

    def testEveryQuarantineTransitionRecordsCauseAndGeneralEvent(self):
        status = {
            "activeCount": 0,
            "quarantinedCount": 1,
            "oldestActiveAgeSeconds": 0,
            "head": None,
        }
        cases = (
            ("indeterminate", "indeterminate"),
            ("takeover", "takeover"),
            ("transient", "retryable"),
            ("adapter_error", "dispatcher-error"),
        )
        for detail, causeEvent in cases:
            recorder = CapturingRecorder()
            metrics = self.buildMetrics(recorder)

            with self.subTest(detail=detail):
                metrics.recordDispatch(
                    reddit_pm_queue.DispatchResult(
                        "quarantined", 31, attemptCount=3, detail=detail
                    ),
                    status,
                )
                identifiers = [record["identifier"] for record in recorder.records]
                self.assertEqual(1, identifiers.count(causeEvent))
                self.assertEqual(1, identifiers.count("quarantined"))

    def testSnapshotShapesCoverAllHeadConditionsAndRemainPayloadFree(self):
        statuses = [
            ({"activeCount": 0, "quarantinedCount": 0,
              "oldestActiveAgeSeconds": 0, "head": None}, "none"),
            ({"activeCount": 2, "quarantinedCount": 0,
              "oldestActiveAgeSeconds": 61,
              "head": {"condition": "pending", "recipient": SECRET_SENTINELS[0]}}, "pending"),
            ({"activeCount": 1, "quarantinedCount": 0,
              "oldestActiveAgeSeconds": 62,
              "head": {"condition": "claimed", "subject": SECRET_SENTINELS[1]}}, "claimed"),
            ({"activeCount": 1, "quarantinedCount": 0,
              "oldestActiveAgeSeconds": 63,
              "head": {"condition": "deferred", "body": SECRET_SENTINELS[2]}}, "deferred"),
            ({"activeCount": 1, "quarantinedCount": 0,
              "oldestActiveAgeSeconds": 64,
              "head": {"condition": "recoverable", "username": SECRET_SENTINELS[3]}},
             "recoverable"),
            ({"activeCount": 1, "quarantinedCount": 0,
              "oldestActiveAgeSeconds": 65,
              "head": {"condition": "finalizing", "body": SECRET_SENTINELS[2]}},
             "finalizing"),
            ({"activeCount": 1, "quarantinedCount": 0,
              "oldestActiveAgeSeconds": 66,
              "head": {"condition": "finalize_recoverable",
                       "subject": SECRET_SENTINELS[1]}},
             "finalize_recoverable"),
            ({"activeCount": 0, "quarantinedCount": 3,
              "oldestActiveAgeSeconds": 0, "head": None,
              "subreddit": SECRET_SENTINELS[4], "config": SECRET_SENTINELS[5]}, "none"),
        ]
        for status, expectedCondition in statuses:
            recorder = CapturingRecorder()
            metrics = self.buildMetrics(recorder)
            with self.subTest(condition=expectedCondition):
                metrics.recordSnapshot(status)
                values = {record["identifier"]: record["value"]
                          for record in recorder.records}
                self.assertEqual(status["activeCount"], values["queue-active-count"])
                self.assertEqual(status["quarantinedCount"],
                                 values["queue-quarantined-count"])
                self.assertEqual(status["oldestActiveAgeSeconds"],
                                 values["queue-oldest-active-age-seconds"])
                headValues = {
                    key: value for key, value in values.items()
                    if key.startswith("queue-head-")
                }
                self.assertEqual(1, sum(headValues.values()))
                self.assertEqual(1, headValues["queue-head-" + expectedCondition])
                serialized = json.dumps(recorder.records, default=str).lower()
                for secret in SECRET_SENTINELS:
                    self.assertNotIn(secret, serialized)
                for forbiddenField in (
                        "recipient", "subject", "body", "username", "subreddit",
                        "config", "credential"):
                    self.assertNotIn(forbiddenField, serialized)

    def testEventRecorderFailurePropagatesToCallerForLogging(self):
        failure = RuntimeError("recorder unavailable")
        metrics = self.buildMetrics(CapturingRecorder(failure=failure))

        with self.assertRaises(RuntimeError) as raised:
            metrics.recordEvent("accepted")

        self.assertIs(failure, raised.exception)

    def testMetricApiRejectsArbitraryIdentifiersValuesAndFields(self):
        metrics = self.buildMetrics()
        with self.assertRaises(ValueError):
            metrics.recordEvent("arbitrary-secret-event")
        with self.assertRaises(ValueError):
            metrics.recordEvent("accepted", value=-1)
        with self.assertRaises(ValueError):
            metrics.recordEvent("accepted", value=True)
        with self.assertRaises(ValueError):
            metrics.recordRecords([{
                "date": FIXED_NOW,
                "stat_category": "sub_requests",
                "identifier": "accepted",
                "value": 1,
                "recipient": "recipient-secret",
            }])


class DispatchMetricsIntegrationTest(unittest.TestCase):
    class Store:
        def __init__(self, attemptResult, status, deliveryId=31):
            self.attemptResult = attemptResult
            self.status = status
            self.deliveryId = deliveryId
            self.calls = []

        def prepareAttempt(self, deliveryId, ownerToken):
            return True

        def claimHead(self):
            self.calls.append("claim")
            return {
                "id": self.deliveryId,
                "senderKey": "subredditsummarybot",
                "payload": reddit_pm_queue.RedditPmPayload(
                    "recipient-secret", "subject-secret", "body-secret"
                ),
                "ownerToken": "owner-token",
                "expectedAssociationCount": 1,
                "tookOverExpiredClaim": False,
                "finalizeOnly": False,
                "finalizationOutcome": None,
            }

        def markFinalizing(self, deliveryId, ownerToken, outcome):
            self.calls.append(("mark_finalizing", outcome))
            return {"id": deliveryId, "state": "finalizing",
                    "finalizationOutcome": outcome}

        def deferRateLimit(self, deliveryId, ownerToken, delaySeconds, failureKind):
            self.calls.append(("defer", failureKind))
            return {"state": "retryable", "attemptCount": 0, "rateLimitCount": 1}

        def finalizeDelivery(self, deliveryId, ownerToken, outcome, expectedRoundupCount):
            self.calls.append(("finalize", outcome))
            return {"deliveryId": deliveryId, "drainDurationSeconds": 17}

        def getQueueStatus(self):
            self.calls.append("status")
            return self.status

        def close(self):
            self.calls.append("close")

    def testStructuredRateReasonsStaySeparateAndGaugesFollowTransition(self):
        for reason, expectedEvent in (
                ("http_429", "http-429-deferred"),
                ("reddit_ratelimit", "reddit-ratelimit-deferred")):
            status = {
                "activeCount": 1,
                "quarantinedCount": 0,
                "oldestActiveAgeSeconds": 120,
                "head": {"condition": "deferred"},
            }
            dispatchStore = self.Store(
                RedditPmAttemptResult(rateLimited, reason, retryAfterSeconds=60), status
            )
            statusStore = self.Store(None, status)
            recorder = CapturingRecorder(
                on_record=lambda records: self.assertIn(("defer", reason), dispatchStore.calls)
            )
            with self.subTest(reason=reason):
                result = reddit_pm_queue.dispatchOne(
                    storeFactory=lambda: dispatchStore,
                    statusStoreFactory=lambda: statusStore,
                    attemptAdapter=lambda payload: dispatchStore.attemptResult,
                    metricsRecorder=recorder,
                    metricsClock=lambda: FIXED_NOW,
                )
                self.assertEqual(reddit_pm_queue.RESULT_DEFERRED, result.kind)
                identifiers = [record["identifier"] for record in recorder.records]
                self.assertEqual(1, identifiers.count(expectedEvent))
                self.assertNotIn(
                    "reddit-ratelimit-deferred" if reason == "http_429"
                    else "http-429-deferred",
                    identifiers,
                )
                self.assertIn("queue-active-count", identifiers)
                self.assertIn("queue-head-deferred", identifiers)

    def testThirdAdapterFailuresRecordQuarantineMetrics(self):
        status = {
            "activeCount": 0,
            "quarantinedCount": 1,
            "oldestActiveAgeSeconds": 0,
            "head": None,
        }

        class QuarantineStore(self.Store):
            def recordFailure(self, deliveryId, ownerToken, failureKind):
                self.calls.append(("failure", failureKind))
                return {"state": "quarantined", "attemptCount": 3,
                        "rateLimitCount": 0}

        cases = (
            {"attemptAdapterFactory": Mock(side_effect=RuntimeError("private")),
             "productionCheck": lambda: True},
            {"attemptAdapter": Mock(side_effect=RuntimeError("private"))},
            {"attemptAdapter": Mock(return_value=None)},
        )
        for options in cases:
            dispatchStore = QuarantineStore(None, status)
            statusStore = self.Store(None, status)
            recorder = CapturingRecorder()
            with self.subTest(options=tuple(options)), \
                    self.assertLogs(reddit_pm_queue.loggerName, logging.ERROR):
                result = reddit_pm_queue.dispatchOne(
                    storeFactory=lambda: dispatchStore,
                    statusStoreFactory=lambda: statusStore,
                    metricsRecorder=recorder,
                    metricsClock=lambda: FIXED_NOW,
                    **options,
                )

            identifiers = [record["identifier"] for record in recorder.records]
            self.assertEqual(reddit_pm_queue.RESULT_QUARANTINED, result.kind)
            self.assertEqual(1, identifiers.count("quarantined"))
            self.assertEqual(1, identifiers.count("dispatcher-error"))
            self.assertIn("queue-quarantined-count", identifiers)

    def testDatabaseQueryCanceledCannotStopDrainOrRepeatDelivery(self):
        status = {
            "activeCount": 0, "quarantinedCount": 0,
            "oldestActiveAgeSeconds": 0, "head": None,
        }
        dispatchStores = [
            self.Store(None, status, deliveryId=31),
            self.Store(None, status, deliveryId=32),
        ]
        storeFactory = Mock(side_effect=dispatchStores)
        statusStore = self.Store(None, status)
        statusFactory = Mock(return_value=statusStore)
        connections = [Mock(), Mock(), Mock()]
        connectionFactory = Mock(side_effect=connections)
        timeline = []

        def cancelInsert(sql, values):
            self.assertIn("INSERT INTO public.int_stats", sql)
            timeline.append("sql-timeout")
            raise psycopg2.errors.QueryCanceled("recipient-secret credential-secret")

        for connection in connections:
            connection.cursor.return_value.executemany.side_effect = cancelInsert
            connection.close.side_effect = lambda: timeline.append("metric-close")

        def attempt(payload):
            timeline.append("send")
            return RedditPmAttemptResult(accepted, "accepted")

        adapter = Mock(side_effect=attempt)
        output = []
        with self.assertLogs(reddit_pm_queue.loggerName, logging.ERROR) as captured:
            exitCode = reddit_pm_queue.dispatchCommandMain(
                output=output.append,
                storeFactory=storeFactory,
                attemptAdapter=adapter,
                statusStoreFactory=statusFactory,
                metricsRecorder=lambda records: reddit_pm_metrics.recordToIntStats(
                    records, connectionFactory=connectionFactory
                ),
                metricsClock=lambda: FIXED_NOW,
                maxItems=2,
            )

        self.assertEqual(reddit_pm_queue.EXIT_ACCEPTED, exitCode)
        self.assertEqual([
            "result=accepted delivery_id=32 detail=drain_limit_reached "
            "drain_count=2 drain_last_result=accepted",
        ], output)
        self.assertEqual(2, adapter.call_count)
        self.assertEqual(2, storeFactory.call_count)
        for store in dispatchStores:
            self.assertEqual([
                "claim", ("mark_finalizing", "accepted"),
                ("finalize", "accepted"), "close",
            ], store.calls)
        statusFactory.assert_called_once_with()
        self.assertEqual(["status", "close"], statusStore.calls)
        self.assertEqual(3, connectionFactory.call_count)
        self.assertEqual([
            "send", "sql-timeout", "metric-close",
            "send", "sql-timeout", "metric-close",
            "sql-timeout", "metric-close",
        ], timeline)
        for connection in connections:
            self.assertEqual([
                call("SET LOCAL statement_timeout = %s", (1000,)),
                call("SET LOCAL lock_timeout = %s", (250,)),
            ], connection.cursor.return_value.execute.call_args_list)
            connection.cursor.return_value.executemany.assert_called_once()
            connection.commit.assert_not_called()
            connection.rollback.assert_called_once_with()
            connection.cursor.return_value.close.assert_called_once_with()
            connection.close.assert_called_once_with()
        self.assertEqual(3, len(captured.output))
        rendered = " ".join(captured.output).lower()
        self.assertIn("metrics write failed", rendered)
        for secret in SECRET_SENTINELS:
            self.assertNotIn(secret, rendered)

    def testMetricsFailureIsSanitizedAndCannotChangeAcceptedOutcome(self):
        status = {
            "activeCount": 0,
            "quarantinedCount": 0,
            "oldestActiveAgeSeconds": 0,
            "head": None,
        }
        dispatchStore = self.Store(RedditPmAttemptResult(accepted, "accepted"), status)
        statusStore = self.Store(None, status)
        recorder = CapturingRecorder(
            failure=RuntimeError("recipient-secret credential-secret body-secret")
        )

        with self.assertLogs(reddit_pm_queue.loggerName, logging.ERROR) as captured:
            result = reddit_pm_queue.dispatchOne(
                storeFactory=lambda: dispatchStore,
                statusStoreFactory=lambda: statusStore,
                attemptAdapter=lambda payload: dispatchStore.attemptResult,
                metricsRecorder=recorder,
                metricsClock=lambda: FIXED_NOW,
            )

        self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, result.kind)
        self.assertTrue(result.committed)
        rendered = " ".join(captured.output).lower()
        self.assertIn("metrics write failed", rendered)
        for secret in SECRET_SENTINELS:
            self.assertNotIn(secret, rendered)


class ProducerAndRequeueMetricsTest(unittest.TestCase):

    class Config:
        username = 'recipient-secret'

    class Frequency:
        value = 'daily'

    def testProducerOutcomesMapToExactlyOneAllowlistedEvent(self):
        cases = [({'kind': 'enqueued', 'existing': False}, 'enqueue-created'), ({'kind': 'enqueued', 'existing': True}, 'enqueue-already-active'), ({'kind': 'long_waiting', 'existing': False}, 'producer-long-waiting'), ({'kind': 'empty', 'existing': False}, 'producer-empty')]
        for result, expected in cases:
            with self.subTest(result=result):
                event = reddit_pm_metrics.eventForProducerResult(result)
                self.assertEqual(expected, event)
                self.assertIn(event, reddit_pm_metrics.EVENT_IDENTIFIERS)

    def testProducerRecordsSuccessOnlyAfterDurableHandoffReturns(self):
        store = Mock()
        store.persistScheduledRoundup.return_value = {'roundupId': 42, 'deliveryId': 91, 'state': 'pending', 'existing': False, 'kind': 'enqueued'}
        recorder = CapturingRecorder(on_record=lambda records: self.assertTrue(store.persistScheduledRoundup.called))
        result = reddit_pm_delivery.handoffScheduledRoundup(self.Config(), self.Frequency(), 'subject-secret', {}, {}, {}, [datetime.date(2026, 9, 23)], storeFactory=lambda: store, metricsRecorder=recorder, metricsClock=lambda: FIXED_NOW)
        self.assertEqual('enqueued', result['kind'])
        self.assertEqual(['enqueue-created'], [record['identifier'] for record in recorder.records])

    def testProducerMetricsFailureCannotRelabelSuccessfulHandoff(self):
        store = Mock()
        expected = {'roundupId': 42, 'deliveryId': 91, 'state': 'pending', 'existing': True, 'kind': 'enqueued'}
        store.persistScheduledRoundup.return_value = expected
        recorder = CapturingRecorder(failure=RuntimeError('credential-secret recipient-secret'))
        with self.assertLogs(reddit_pm_delivery.loggerName, logging.ERROR) as captured:
            result = reddit_pm_delivery.handoffScheduledRoundup(self.Config(), self.Frequency(), 'subject-secret', {}, {}, {}, [datetime.date(2026, 9, 23)], storeFactory=lambda: store, metricsRecorder=recorder, metricsClock=lambda: FIXED_NOW)
        self.assertEqual(expected, result)
        rendered = ' '.join(captured.output).lower()
        self.assertIn('metrics write failed', rendered)
        for secret in SECRET_SENTINELS:
            self.assertNotIn(secret, rendered)

    def testProducerFailureRecordsOneSanitizedEventAndReraisesOriginalFailure(self):
        store = Mock()
        original = RuntimeError('recipient-secret body-secret')
        store.persistScheduledRoundup.side_effect = original
        recorder = CapturingRecorder()
        with self.assertRaises(RuntimeError) as raised:
            reddit_pm_delivery.handoffScheduledRoundup(self.Config(), self.Frequency(), 'subject-secret', {}, {}, {}, [datetime.date(2026, 9, 23)], storeFactory=lambda: store, metricsRecorder=recorder, metricsClock=lambda: FIXED_NOW)
        self.assertIs(original, raised.exception)
        self.assertEqual(['producer-handoff-failure'], [record['identifier'] for record in recorder.records])

    def testLongSweepRecordsEachAggregateOutcomeAfterDurableResults(self):
        store = Mock()
        store.enqueueReadyLongRoundupBatches.return_value = {'created': 2, 'existing': 3, 'skipped': 4, 'failed': 0}
        recorder = CapturingRecorder(on_record=lambda records: self.assertTrue(store.enqueueReadyLongRoundupBatches.called))
        result = reddit_pm_delivery.enqueueLongRoundupLinks(datetime.date(2026, 9, 23), storeFactory=lambda: store, metricsRecorder=recorder, metricsClock=lambda: FIXED_NOW)
        self.assertEqual(2, result['created'])
        self.assertEqual({'enqueue-created': 2, 'enqueue-already-active': 3, 'producer-sweep-skipped': 4}, {record['identifier']: record['value'] for record in recorder.records})

    def testRequeueSuccessAndRefusalMapToOneEventEach(self):
        for error, expectedKind, expectedEvent in ((None, reddit_pm_queue.RESULT_ACCEPTED, 'operator-requeue-success'), (reddit_pm_queue.InvalidDeliveryState('no'), reddit_pm_queue.RESULT_VALIDATION_FAILURE, 'operator-requeue-refused')):
            store = Mock()
            if error is not None:
                store.requeueDelivery.side_effect = error
            recorder = CapturingRecorder()
            with self.subTest(expectedEvent=expectedEvent):
                result = reddit_pm_queue.requeueQuarantined(41, storeFactory=lambda: store, actorFactory=lambda: 'operator', metricsRecorder=recorder, metricsClock=lambda: FIXED_NOW)
                self.assertEqual(expectedKind, result.kind)
                self.assertEqual([expectedEvent], [record['identifier'] for record in recorder.records])


if __name__ == "__main__":
    unittest.main()
