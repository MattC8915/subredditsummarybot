import datetime
import logging
import os
import unittest
from unittest.mock import Mock, patch

from db.reddit_pm_delivery_db_helper import StaleDeliveryOwner
from reddit import reddit_pm_transport
from reddit.reddit_pm_transport import (
    RedditPmAttemptResult,
    accepted,
    indeterminate,
    rateLimited,
    terminal,
    transient,
)
from roundup import reddit_pm_queue


class FakeStore:
    def __init__(self, claim=None, failureState="retryable",
                 finalizeError=None, transitionError=None, finalizeDurationSeconds=17,
                 closeError=None, recoveryResult=None, recoveryError=None,
                 markError=None, markerRecoveryError=None):
        self.claim = claim
        self.failureState = failureState

        self.finalizeError = finalizeError
        self.transitionError = transitionError
        self.finalizeDurationSeconds = finalizeDurationSeconds
        self.closeError = closeError
        self.recoveryResult = recoveryResult or {
            "deliveryId": 31, "roundupCount": 2, "drainDurationSeconds": 19,
        }
        self.recoveryError = recoveryError
        self.markError = markError
        self.markerRecoveryError = markerRecoveryError
        self.calls = []
        self.closed = False
        self.inTransaction = True

    def recordNoSend(self, deliveryId, ownerToken, senderKey, fallbackSafe):
        return fallbackSafe

    def prepareAttempt(self, deliveryId, ownerToken):
        return True

    def claimHead(self):
        self.calls.append("claim")
        self.inTransaction = False
        return self.claim

    def finalizeDelivery(self, deliveryId, ownerToken, outcome, expectedRoundupCount):
        self.calls.append(("finalize", deliveryId, ownerToken, outcome, expectedRoundupCount))
        if self.finalizeError is not None:
            raise self.finalizeError
        return {"deliveryId": deliveryId, "roundupCount": expectedRoundupCount,
                "drainDurationSeconds": self.finalizeDurationSeconds}

    def markFinalizing(self, deliveryId, ownerToken, outcome):
        self.calls.append(("mark_finalizing", deliveryId, ownerToken, outcome))
        if self.markError is not None:
            raise self.markError
        return {"id": deliveryId, "state": "finalizing",
                "finalizationOutcome": outcome}

    def recoverFinalizingMarker(self, deliveryId, ownerToken, outcome):
        self.calls.append(("recover_marker", deliveryId, ownerToken, outcome))
        if self.markerRecoveryError is not None:
            raise self.markerRecoveryError
        return {"id": deliveryId, "state": "finalizing",
                "finalizationOutcome": outcome}

    def recordFailure(self, deliveryId, ownerToken, failureKind):
        self.calls.append(("failure", deliveryId, ownerToken, failureKind))
        if self.transitionError is not None:
            raise self.transitionError
        attemptCount = 3 if self.failureState == "quarantined" else 1
        return {"id": deliveryId, "state": self.failureState,
                "attemptCount": attemptCount, "rateLimitCount": 0}

    def deferRateLimit(self, deliveryId, ownerToken, delaySeconds, failureKind):
        self.calls.append(("defer", deliveryId, ownerToken, delaySeconds, failureKind))
        if self.transitionError is not None:
            raise self.transitionError
        return {"id": deliveryId, "state": "retryable",
                "attemptCount": 2, "rateLimitCount": 5}


    def recoverFinalization(self, deliveryId, ownerToken, outcome, expectedRoundupCount):
        self.calls.append(
            ("recover", deliveryId, ownerToken, outcome, expectedRoundupCount)
        )
        if self.recoveryError is not None:
            raise self.recoveryError
        return self.recoveryResult

    def close(self):
        self.closed = True
        if self.closeError is not None:
            raise self.closeError


def makeClaim(deliveryId=31, takeover=False, expectedCount=2,
              finalizeOnly=False, finalizationOutcome=None):
    return {
        "id": deliveryId,
        "senderKey": "subredditsummarybot",
        "payload": reddit_pm_queue.RedditPmPayload(
            "reader-secret", "subject-secret", "body-secret"
        ),
        "ownerToken": "owner-token",
        "claimExpiresAt": "expiry",
        "expectedAssociationCount": expectedCount,
        "tookOverExpiredClaim": takeover,
        "finalizeOnly": finalizeOnly,
        "finalizationOutcome": finalizationOutcome,
    }


class RedditPmDispatcherTest(unittest.TestCase):
    def testAcceptedAttemptProcessesExactlyOneClaimAndFinalizesIt(self):
        claim = makeClaim()
        store = FakeStore(claim)
        adapter = Mock(return_value=RedditPmAttemptResult(accepted, "accepted"))

        result = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: store,
            attemptAdapter=adapter,
        )

        self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, result.kind)
        self.assertEqual(31, result.deliveryId)
        self.assertEqual(17, result.drainDurationSeconds)
        adapter.assert_called_once_with(claim["payload"])
        self.assertEqual(
            ["claim", ("mark_finalizing", 31, "owner-token", "accepted"),
             ("finalize", 31, "owner-token", "accepted", 2)],
            store.calls,
        )
        self.assertTrue(store.closed)

    def testCanonicalComposeSuccessFinalizesWithoutConsumingRetry(self):
        claim = makeClaim()
        store = FakeStore(claim)
        client = Mock()
        client.sendMessage.return_value = {"json": {"errors": []}}

        def adapter(payload):
            return reddit_pm_transport.attemptRedditPm(
                reddit_pm_transport.RedditPmPayload(*payload), client=client
            )

        result = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: store,
            attemptAdapter=adapter,
        )

        self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, result.kind)
        self.assertEqual(
            ["claim", ("mark_finalizing", 31, "owner-token", "accepted"),
             ("finalize", 31, "owner-token", "accepted", 2)],
            store.calls,
        )
        client.sendMessage.assert_called_once()

    def testTerminalAttemptUsesMappedTerminalStatusAndReportsTerminal(self):
        store = FakeStore(makeClaim(deliveryId=32, expectedCount=1))
        adapter = Mock(return_value=RedditPmAttemptResult(
            terminal, "invalid_user", terminalStatus="invalid_user"
        ))

        result = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: store,
            attemptAdapter=adapter,
        )

        self.assertEqual(reddit_pm_queue.RESULT_TERMINAL, result.kind)
        self.assertEqual(17, result.drainDurationSeconds)
        self.assertEqual(
            ["claim", ("mark_finalizing", 32, "owner-token", "invalid_user"),
             ("finalize", 32, "owner-token", "invalid_user", 1)],
            store.calls,
        )

    def testNoWorkReturnsWithoutConstructingOrCallingAdapter(self):
        store = FakeStore(None)
        adapterFactory = Mock()

        result = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: store,
            attemptAdapterFactory=adapterFactory,
            productionCheck=lambda: True,
        )

        self.assertEqual(reddit_pm_queue.RESULT_NO_WORK, result.kind)
        self.assertEqual(["claim"], store.calls)
        adapterFactory.assert_not_called()

    def testExpiredFinalizingClaimSkipsAdapterConstructionAndFinalizesStoredOutcome(self):
        claim = makeClaim(
            finalizeOnly=True, finalizationOutcome="accepted", expectedCount=2
        )
        store = FakeStore(claim)
        adapterFactory = Mock()

        result = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: store,
            attemptAdapterFactory=adapterFactory,
            productionCheck=lambda: True,
        )

        self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, result.kind)
        self.assertTrue(result.committed)
        self.assertEqual(17, result.drainDurationSeconds)
        self.assertEqual(
            ["claim", ("finalize", 31, "owner-token", "accepted", 2)],
            store.calls,
        )
        adapterFactory.assert_not_called()

    def testFinalizeOnlyAcknowledgementLossUsesFreshRecoveryWithoutAdapter(self):
        claim = makeClaim(finalizeOnly=True, finalizationOutcome="accepted")
        failedStore = FakeStore(
            claim, finalizeError=RuntimeError("acknowledgement lost")
        )
        recoveryStore = FakeStore(None)
        factory = Mock(side_effect=[failedStore, recoveryStore])
        adapterFactory = Mock()

        result = reddit_pm_queue.dispatchOne(
            storeFactory=factory,
            attemptAdapterFactory=adapterFactory,
            productionCheck=lambda: True,
        )

        self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, result.kind)
        self.assertTrue(result.committed)
        self.assertEqual(19, result.drainDurationSeconds)
        adapterFactory.assert_not_called()
        self.assertEqual(
            [("recover", 31, "owner-token", "accepted", 2)],
            recoveryStore.calls,
        )
        self.assertTrue(failedStore.closed)
        self.assertTrue(recoveryStore.closed)

    def testExpiredClaimTakeoverRecordsIndeterminateFailureWithoutSend(self):
        store = FakeStore(makeClaim(takeover=True))
        adapterFactory = Mock()

        result = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: store,
            attemptAdapterFactory=adapterFactory,
            productionCheck=lambda: True,
        )

        self.assertEqual(reddit_pm_queue.RESULT_TAKEOVER, result.kind)
        self.assertEqual(1, result.attemptCount)
        self.assertEqual(
            ["claim", ("failure", 31, "owner-token", "takeover")],
            store.calls,
        )
        adapterFactory.assert_not_called()

    def testExpiredClaimTakeoverReturnsQuarantinedWhenItConsumesThirdFailure(self):
        store = FakeStore(makeClaim(takeover=True), failureState="quarantined")
        adapterFactory = Mock()

        result = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: store,
            attemptAdapterFactory=adapterFactory,
            productionCheck=lambda: True,
        )

        self.assertEqual(reddit_pm_queue.RESULT_QUARANTINED, result.kind)
        self.assertEqual(3, result.attemptCount)
        adapterFactory.assert_not_called()

    def testRateDelayFallbackAndProviderFloorWithoutConsumingAttempts(self):
        cases = [(None, 60), ("bad", 60), (5, 6), (600, 601), (90000, 90001)]
        for rawDelay, expectedDelay in cases:
            with self.subTest(rawDelay=rawDelay):
                store = FakeStore(makeClaim())
                adapter = Mock(return_value=RedditPmAttemptResult(
                    rateLimited, "reddit_ratelimit", retryAfterSeconds=rawDelay
                ))

                result = reddit_pm_queue.dispatchOne(
                    storeFactory=lambda: store,
                    attemptAdapter=adapter,
                )

                self.assertEqual(reddit_pm_queue.RESULT_DEFERRED, result.kind)
                self.assertEqual(expectedDelay, result.delaySeconds)
                self.assertEqual(2, result.attemptCount)
                self.assertEqual(5, result.rateLimitCount)
                self.assertEqual(
                    ("defer", 31, "owner-token", expectedDelay, "reddit_ratelimit"),
                    store.calls[-1],
                )

    def testNonRateFailuresRetryThenQuarantineUsingStoreBudget(self):
        for state, expectedKind in (
                ("retryable", reddit_pm_queue.RESULT_RETRY_SCHEDULED),
                ("quarantined", reddit_pm_queue.RESULT_QUARANTINED)):
            with self.subTest(state=state):
                store = FakeStore(makeClaim(), failureState=state)
                adapter = Mock(return_value=RedditPmAttemptResult(
                    transient, "server_error"
                ))

                result = reddit_pm_queue.dispatchOne(
                    storeFactory=lambda: store,
                    attemptAdapter=adapter,
                )

                self.assertEqual(expectedKind, result.kind)
                self.assertEqual(
                    ("failure", 31, "owner-token", "server_error"),
                    store.calls[-1],
                )

    def testUnexpectedAdapterExceptionRecordsSanitizedFailureAndReturnsError(self):
        store = FakeStore(makeClaim())
        adapter = Mock(side_effect=RuntimeError(
            "reader-secret subject-secret body-secret"
        ))
        with self.assertLogs(reddit_pm_queue.loggerName, logging.ERROR) as captured:
            result = reddit_pm_queue.dispatchOne(
                storeFactory=lambda: store,
                attemptAdapter=adapter,
            )

        self.assertEqual(reddit_pm_queue.RESULT_ERROR, result.kind)
        self.assertEqual(
            ("failure", 31, "owner-token", "reddit_client_error"),
            store.calls[-1],
        )
        rendered = " ".join(captured.output)
        for secret in ("reader-secret", "subject-secret", "body-secret"):
            self.assertNotIn(secret, rendered)

    def testMalformedAdapterResultConsumesSanitizedFailureAndReturnsError(self):
        store = FakeStore(makeClaim())
        with self.assertLogs(reddit_pm_queue.loggerName, logging.ERROR):
            result = reddit_pm_queue.dispatchOne(
                storeFactory=lambda: store,
                attemptAdapter=Mock(return_value=None),
            )

        self.assertEqual(reddit_pm_queue.RESULT_ERROR, result.kind)
        self.assertEqual("invalid_adapter_result", result.detail)
        self.assertEqual(
            ("failure", 31, "owner-token", "reddit_client_error"),
            store.calls[-1],
        )

    def testThirdClientAdapterFailuresExposeQuarantineAndExitFifteen(self):
        cases = (
            (
                "construction",
                {"attemptAdapterFactory": Mock(side_effect=RuntimeError("private")),
                 "productionCheck": lambda: True},
                "adapter_construction_failed",
            ),
            (
                "exception",
                {"attemptAdapter": Mock(side_effect=RuntimeError("private"))},
                "adapter_error",
            ),
            (
                "malformed",
                {"attemptAdapter": Mock(return_value=None)},
                "invalid_adapter_result",
            ),
        )
        for label, options, expectedDetail in cases:
            with self.subTest(label=label):
                store = FakeStore(makeClaim(), failureState="quarantined")
                output = []
                with self.assertLogs(reddit_pm_queue.loggerName, logging.ERROR):
                    exitCode = reddit_pm_queue.dispatchCommandMain(
                        [], output=output.append, storeFactory=lambda: store, **options
                    )

                self.assertEqual(reddit_pm_queue.EXIT_QUARANTINED, exitCode)
                self.assertEqual(
                    "result=quarantined delivery_id=31 attempt_count=3 "
                    "rate_limit_count=0 detail=" + expectedDetail,
                    output[0],
                )

    def testLeaseExpiryRejectsPostIoMutationAsStale(self):
        store = FakeStore(makeClaim(), transitionError=StaleDeliveryOwner("expired"))
        adapter = Mock(return_value=RedditPmAttemptResult(
            indeterminate, "transport_failure"
        ))

        result = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: store,
            attemptAdapter=adapter,
        )

        self.assertEqual(reddit_pm_queue.RESULT_STALE, result.kind)

    def testFailureTransitionInfrastructureErrorReturnsSanitizedError(self):
        store = FakeStore(makeClaim(), transitionError=RuntimeError(
            "reader-secret subject-secret body-secret"
        ))
        with self.assertLogs(reddit_pm_queue.loggerName, logging.ERROR) as captured:
            result = reddit_pm_queue.dispatchOne(
                storeFactory=lambda: store,
                attemptAdapter=Mock(return_value=RedditPmAttemptResult(
                    transient, "server_error"
                )),
            )

        self.assertEqual(reddit_pm_queue.RESULT_ERROR, result.kind)
        self.assertEqual("transition_failed", result.detail)
        rendered = " ".join(captured.output)
        for secret in ("reader-secret", "subject-secret", "body-secret"):
            self.assertNotIn(secret, rendered)

    def testFinalizationLeaseExpiryReturnsStaleWithoutLifecycleInference(self):
        store = FakeStore(
            makeClaim(), finalizeError=StaleDeliveryOwner("expired")
        )
        result = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: store,
            attemptAdapter=Mock(return_value=RedditPmAttemptResult(accepted, "accepted")),
        )

        self.assertEqual(reddit_pm_queue.RESULT_STALE, result.kind)

    def testLostFinalizingMarkerAcknowledgementUsesFreshLockedRecovery(self):
        failedStore = FakeStore(
            makeClaim(), markError=RuntimeError("acknowledgement lost")
        )
        recoveryStore = FakeStore(None)
        factory = Mock(side_effect=[failedStore, recoveryStore])
        adapter = Mock(return_value=RedditPmAttemptResult(accepted, "accepted"))

        result = reddit_pm_queue.dispatchOne(
            storeFactory=factory,
            attemptAdapter=adapter,
        )

        self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, result.kind)
        self.assertTrue(result.committed)
        self.assertEqual(17, result.drainDurationSeconds)
        adapter.assert_called_once()
        self.assertEqual(
            [("recover_marker", 31, "owner-token", "accepted"),
             ("finalize", 31, "owner-token", "accepted", 2)],
            recoveryStore.calls,
        )
        self.assertTrue(failedStore.closed)
        self.assertTrue(recoveryStore.closed)

    def testLostFinalizationAcknowledgementUsesFreshStoreForAtomicRecovery(self):
        failedStore = FakeStore(
            makeClaim(),
            finalizeError=RuntimeError("broken connection after commit"),
        )
        recoveryStore = FakeStore(
            None,
            recoveryResult={
                "deliveryId": 31, "roundupCount": 2,
                "drainDurationSeconds": None, "committed": True,
            },
        )
        factory = Mock(side_effect=[failedStore, recoveryStore])

        result = reddit_pm_queue.dispatchOne(
            storeFactory=factory,
            attemptAdapter=Mock(return_value=RedditPmAttemptResult(accepted, "accepted")),
        )

        self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, result.kind)
        self.assertTrue(result.committed)
        self.assertIsNone(result.drainDurationSeconds)
        self.assertEqual(
            [("recover", 31, "owner-token", "accepted", 2)],
            recoveryStore.calls,
        )
        self.assertTrue(failedStore.closed)
        self.assertTrue(recoveryStore.closed)
        self.assertEqual(2, factory.call_count)

    def testLostFinalizationAcknowledgementFreshStoreFailuresAreSanitized(self):
        cases = (
            ("construction", RuntimeError("dsn-secret"), None),
            ("recovery", None, RuntimeError("recovery-secret")),
        )
        for label, constructionError, recoveryError in cases:
            with self.subTest(label=label):
                failedStore = FakeStore(
                    makeClaim(), finalizeError=RuntimeError("broken connection after commit")
                )
                recoveryStore = FakeStore(None, recoveryError=recoveryError)
                secondResult = constructionError if constructionError is not None else recoveryStore
                factory = Mock(side_effect=[failedStore, secondResult])

                with self.assertLogs(reddit_pm_queue.loggerName, logging.ERROR) as captured:
                    result = reddit_pm_queue.dispatchOne(
                        storeFactory=factory,
                        attemptAdapter=Mock(return_value=RedditPmAttemptResult(
                            accepted, "accepted"
                        )),
                    )

                self.assertEqual(reddit_pm_queue.RESULT_ERROR, result.kind)
                self.assertFalse(result.committed)
                self.assertEqual("finalization_recovery_failed", result.detail)
                self.assertTrue(failedStore.closed)
                if constructionError is None:
                    self.assertTrue(recoveryStore.closed)
                rendered = " ".join(captured.output)
                self.assertNotIn("dsn-secret", rendered)
                self.assertNotIn("recovery-secret", rendered)

    def testLostFinalizationAcknowledgementWithMissingRowReportsCommitted(self):
        store = FakeStore(
            makeClaim(),
            finalizeError=RuntimeError("acknowledgement lost"),
        )
        recoveryStore = FakeStore(
            None,
            recoveryResult={
                "deliveryId": 31, "roundupCount": 2,
                "drainDurationSeconds": None, "committed": True,
            },
        )
        factory = Mock(side_effect=[store, recoveryStore])

        result = reddit_pm_queue.dispatchOne(
            storeFactory=factory,
            attemptAdapter=Mock(return_value=RedditPmAttemptResult(accepted, "accepted")),
        )

        self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, result.kind)
        self.assertTrue(result.committed)
        self.assertIsNone(result.drainDurationSeconds)
        self.assertEqual(
            ("recover", 31, "owner-token", "accepted", 2),
            recoveryStore.calls[-1],
        )

    def testLostFinalizationAcknowledgementWithPresentRowFreshlyFinalizes(self):
        store = FakeStore(
            makeClaim(),
            finalizeError=RuntimeError("acknowledgement lost"),
        )
        verificationStore = FakeStore(None)
        factory = Mock(side_effect=[store, verificationStore])

        result = reddit_pm_queue.dispatchOne(
            storeFactory=factory,
            attemptAdapter=Mock(return_value=RedditPmAttemptResult(accepted, "accepted")),
        )

        self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, result.kind)
        self.assertTrue(result.committed)
        self.assertEqual(19, result.drainDurationSeconds)
        self.assertEqual(
            [("recover", 31, "owner-token", "accepted", 2)],
            verificationStore.calls,
        )

    def testLostTerminalFinalizationAcknowledgementFreshlyFinalizes(self):
        store = FakeStore(
            makeClaim(expectedCount=1),
            finalizeError=RuntimeError("acknowledgement lost"),
        )
        recoveryStore = FakeStore(
            None,
            recoveryResult={
                "deliveryId": 31, "roundupCount": 1,
                "drainDurationSeconds": 23, "committed": True,
            },
        )
        factory = Mock(side_effect=[store, recoveryStore])

        result = reddit_pm_queue.dispatchOne(
            storeFactory=factory,
            attemptAdapter=Mock(return_value=RedditPmAttemptResult(
                terminal, "invalid_user", terminalStatus="invalid_user"
            )),
        )

        self.assertEqual(reddit_pm_queue.RESULT_TERMINAL, result.kind)
        self.assertTrue(result.committed)
        self.assertEqual(23, result.drainDurationSeconds)
        self.assertEqual(
            [("recover", 31, "owner-token", "invalid_user", 1)],
            recoveryStore.calls,
        )

    def testNetworkAdapterObservesClaimTransactionClosed(self):
        store = FakeStore(makeClaim())
        observed = []

        def adapter(payload):
            observed.append(store.inTransaction)
            return RedditPmAttemptResult(accepted, "accepted")

        reddit_pm_queue.dispatchOne(
            storeFactory=lambda: store,
            attemptAdapter=adapter,
        )

        self.assertEqual([False], observed)
        store = FakeStore(
            makeClaim(), closeError=RuntimeError("recipient-secret body-secret")
        )
        with self.assertLogs(reddit_pm_queue.loggerName, logging.ERROR) as captured:
            result = reddit_pm_queue.dispatchOne(
                storeFactory=lambda: store,
                attemptAdapter=Mock(return_value=RedditPmAttemptResult(accepted, "accepted")),
            )

        self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, result.kind)
        self.assertTrue(result.committed)
        rendered = " ".join(captured.output)
        self.assertIn("cleanup failed", rendered.lower())
        self.assertNotIn("recipient-secret", rendered)


class QueueOperationStore:
    def __init__(self, status=None, statusError=None, requeueResult=None,
                 requeueError=None, closeError=None):
        self.status = status or {"activeCount": 0, "quarantinedCount": 0, "head": None}
        self.statusError = statusError
        self.requeueResult = requeueResult or {"id": 41, "state": "pending", "attemptCount": 0}
        self.requeueError = requeueError
        self.closeError = closeError
        self.closed = False
        self.calls = []

    def getQueueStatus(self):
        self.calls.append("status")
        if self.statusError is not None:
            raise self.statusError
        return self.status

    def requeueDelivery(self, deliveryId):
        self.calls.append(("requeue", deliveryId))
        if self.requeueError is not None:
            raise self.requeueError
        return self.requeueResult

    def close(self):
        self.closed = True
        if self.closeError is not None:
            raise self.closeError


class RedditPmQueueOperationsTest(unittest.TestCase):
    def testStatusIsReadOnlyPayloadFreeAndExplainsHead(self):
        store = QueueOperationStore(status={
            "activeCount": 2,
            "quarantinedCount": 1,
            "head": {
                "id": 31,
                "state": "claimed",
                "condition": "claimed",
                "attemptCount": 1,
                "rateLimitCount": 2,
                "nextAttemptAt": "next",
                "claimExpiresAt": "expiry",
                "lastFailureKind": "transient",
            },
        })

        status = reddit_pm_queue.queueStatus(storeFactory=lambda: store)

        self.assertEqual(2, status["activeCount"])
        self.assertEqual("claimed", status["head"]["condition"])
        self.assertEqual(["status"], store.calls)
        self.assertTrue(store.closed)
        rendered = reddit_pm_queue.renderStatus(status)
        for secret in ("recipient-secret", "subject-secret", "body-secret"):
            self.assertNotIn(secret, rendered)
        primary = RuntimeError("primary-status-error")
        store = QueueOperationStore(
            statusError=primary, closeError=RuntimeError("body-secret")
        )

        with self.assertLogs(reddit_pm_queue.loggerName, logging.ERROR) as captured:
            with self.assertRaises(RuntimeError) as raised:
                reddit_pm_queue.queueStatus(storeFactory=lambda: store)

        self.assertIs(primary, raised.exception)
        rendered = " ".join(captured.output)
        self.assertIn("cleanup failed", rendered.lower())
        self.assertNotIn("body-secret", rendered)

    def testRequeueUsesSanitizedExecutionActorAndEmitsOneAuditEvent(self):
        store = QueueOperationStore()
        with patch.dict(os.environ, {"BUILD_TAG": "jenkins secret!tag/42"}, clear=True), \
                self.assertLogs(reddit_pm_queue.auditLoggerName, logging.INFO) as captured:
            result = reddit_pm_queue.requeueQuarantined(
                41, storeFactory=lambda: store
            )

        self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, result.kind)
        self.assertEqual([("requeue", 41)], store.calls)
        self.assertEqual(1, len(captured.output))
        self.assertIn("actor=jenkins_secret_tag/42", captured.output[0])
        self.assertIn("deliveryId=41 action=requeue outcome=accepted", captured.output[0])
        self.assertNotIn("secret!", captured.output[0])
        cleanupStore = QueueOperationStore(closeError=RuntimeError("body-secret"))
        with self.assertLogs(level=logging.INFO) as cleanupCaptured:
            cleanupResult = reddit_pm_queue.requeueQuarantined(
                41, storeFactory=lambda: cleanupStore, actorFactory=lambda: "operator"
            )
        self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, cleanupResult.kind)
        cleanupRendered = " ".join(cleanupCaptured.output)
        self.assertIn("action=requeue outcome=accepted", cleanupRendered)
        self.assertIn("cleanup failed", cleanupRendered.lower())
        self.assertNotIn("body-secret", cleanupRendered)

    def testInvalidRequeueIdFailsBeforeStoreConstruction(self):
        storeFactory = Mock()

        result = reddit_pm_queue.requeueCommandMain(
            ["0"], storeFactory=storeFactory, output=lambda value: None
        )

        self.assertEqual(reddit_pm_queue.EXIT_VALIDATION_FAILURE, result)
        storeFactory.assert_not_called()

    def testRequeueConstructionFailureStillEmitsOneSanitizedAuditEvent(self):
        with self.assertLogs(reddit_pm_queue.auditLoggerName, logging.INFO) as captured:
            result = reddit_pm_queue.requeueQuarantined(
                41,
                storeFactory=Mock(side_effect=RuntimeError("body-secret")),
                actorFactory=lambda: "operator",
            )

        self.assertEqual(reddit_pm_queue.RESULT_ERROR, result.kind)
        self.assertEqual(1, len(captured.output))
        self.assertIn("actor=operator deliveryId=41 action=requeue outcome=error",
                      captured.output[0])
        self.assertNotIn("body-secret", captured.output[0])

    def testDispatchExitCodesAreDistinctAndDeterministic(self):
        expectedKinds = {
            reddit_pm_queue.RESULT_ACCEPTED,
            reddit_pm_queue.RESULT_TERMINAL,
            reddit_pm_queue.RESULT_DEFERRED,
            reddit_pm_queue.RESULT_RETRY_SCHEDULED,
            reddit_pm_queue.RESULT_TAKEOVER,
            reddit_pm_queue.RESULT_NO_WORK,
            reddit_pm_queue.RESULT_QUARANTINED,
            reddit_pm_queue.RESULT_STALE,
            reddit_pm_queue.RESULT_VALIDATION_FAILURE,
            reddit_pm_queue.RESULT_ERROR,
            reddit_pm_queue.RESULT_EXPIRED,
            reddit_pm_queue.RESULT_RECIPIENT_COOLDOWN,
        }
        self.assertEqual(expectedKinds, set(reddit_pm_queue.RESULT_EXIT_CODES))
        self.assertEqual(
            len(expectedKinds) - 1, len(set(reddit_pm_queue.RESULT_EXIT_CODES.values()))
        )

    def testNonVpsLiveDispatchRefusesBeforeStoreOrPrawConstruction(self):
        storeFactory = Mock()
        adapterFactory = Mock()

        result = reddit_pm_queue.dispatchOne(
            storeFactory=storeFactory,
            attemptAdapterFactory=adapterFactory,
            productionCheck=lambda: False,
        )

        self.assertEqual(reddit_pm_queue.RESULT_VALIDATION_FAILURE, result.kind)
        storeFactory.assert_not_called()
        adapterFactory.assert_not_called()

    def testDispatchCommandDrainsAcceptedItemsUntilNoWork(self):
        firstStore = FakeStore(makeClaim(deliveryId=31))
        secondStore = FakeStore(makeClaim(deliveryId=32))
        finalStore = FakeStore(None)
        storeFactory = Mock(side_effect=[firstStore, secondStore, finalStore])
        adapter = Mock(return_value=RedditPmAttemptResult(accepted, "accepted"))
        output = []

        exitCode = reddit_pm_queue.dispatchCommandMain(
            [], output=output.append,
            storeFactory=storeFactory,
            attemptAdapter=adapter,
        )

        self.assertEqual(reddit_pm_queue.EXIT_NO_WORK, exitCode)
        self.assertEqual(3, storeFactory.call_count)
        self.assertEqual(2, adapter.call_count)
        self.assertEqual(
            ["result=no_work drain_count=2 drain_last_result=accepted"], output
        )

    def testDispatchCommandContinuesAfterTerminalItem(self):
        firstStore = FakeStore(makeClaim(deliveryId=31, expectedCount=1))
        finalStore = FakeStore(None)
        storeFactory = Mock(side_effect=[firstStore, finalStore])
        adapter = Mock(return_value=RedditPmAttemptResult(
            terminal, "invalid_user", terminalStatus="invalid_user", retryAfterSeconds=None
        ))
        output = []

        exitCode = reddit_pm_queue.dispatchCommandMain(
            [], output=output.append,
            storeFactory=storeFactory,
            attemptAdapter=adapter,
        )

        self.assertEqual(reddit_pm_queue.EXIT_NO_WORK, exitCode)
        self.assertEqual(2, storeFactory.call_count)
        self.assertEqual(1, adapter.call_count)
        self.assertEqual(
            ["result=no_work drain_count=1 drain_last_result=terminal"], output
        )

    def testDispatchCommandWaitsAfterDeferredRateLimitAndContinues(self):
        firstStore = FakeStore(makeClaim(deliveryId=31))
        secondStore = FakeStore(makeClaim(deliveryId=32))
        finalStore = FakeStore(None)
        storeFactory = Mock(side_effect=[firstStore, secondStore, finalStore])
        adapter = Mock(side_effect=[
            RedditPmAttemptResult(rateLimited, "http_429", retryAfterSeconds=60),
            RedditPmAttemptResult(accepted, "accepted"),
        ])
        statusStore = Mock()
        statusStore.getQueueStatus.return_value = {
            "activeCount": 0,
            "quarantinedCount": 0,
            "oldestActiveAgeSeconds": 0,
            "head": None,
        }
        recorder = Mock()
        output = []

        def observeWait(delay):
            recorder.assert_called_once()
            self.assertEqual(["http-429-deferred"], [
                record["identifier"] for record in recorder.call_args.args[0]
            ])
            statusStore.getQueueStatus.assert_not_called()
            self.assertEqual(1, adapter.call_count)

        with patch("roundup.reddit_pm_queue.time.sleep", side_effect=observeWait) as sleep, \
                self.assertLogs(reddit_pm_queue.loggerName, logging.INFO) as captured:
            exitCode = reddit_pm_queue.dispatchCommandMain(
                [], output=output.append,
                storeFactory=storeFactory,
                attemptAdapter=adapter,
                metricsRecorder=recorder,
                statusStoreFactory=lambda: statusStore,
            )

        self.assertEqual(reddit_pm_queue.EXIT_NO_WORK, exitCode)
        self.assertEqual(3, storeFactory.call_count)
        self.assertEqual(2, adapter.call_count)
        sleep.assert_called_once_with(61)
        self.assertEqual(
            ["result=no_work drain_count=1 drain_last_result=accepted"], output
        )
        self.assertEqual(4, recorder.call_count)
        statusStore.getQueueStatus.assert_called_once()
        metricIdentifiers = [
            record["identifier"] for call in recorder.call_args_list
            for record in call.args[0]
        ]
        self.assertEqual(1, metricIdentifiers.count("http-429-deferred"))
        self.assertEqual(1, metricIdentifiers.count("accepted"))
        self.assertEqual(1, metricIdentifiers.count("no-work"))
        self.assertEqual(1, metricIdentifiers.count("queue-active-count"))
        logs = " ".join(captured.output)
        self.assertIn("waiting delaySeconds=61", logs)
        self.assertNotIn("reader-secret", logs)
        self.assertNotIn("body-secret", logs)

    def testDispatchCommandReusesLiveAdapterAcrossDrainedItems(self):
        firstStore = FakeStore(makeClaim(deliveryId=31))
        secondStore = FakeStore(makeClaim(deliveryId=32))
        finalStore = FakeStore(None)
        storeFactory = Mock(side_effect=[firstStore, secondStore, finalStore])
        adapter = Mock(return_value=RedditPmAttemptResult(
            accepted, "accepted", terminalStatus=None, retryAfterSeconds=None
        ))
        adapterFactory = Mock(return_value=adapter)
        output = []

        exitCode = reddit_pm_queue.dispatchCommandMain(
            [], output=output.append,
            storeFactory=storeFactory,
            attemptAdapterFactory=adapterFactory,
            productionCheck=lambda: True,
        )

        self.assertEqual(reddit_pm_queue.EXIT_NO_WORK, exitCode)
        self.assertEqual(1, adapterFactory.call_count)
        self.assertEqual(2, adapter.call_count)

    def testDispatchCommandDefaultAndFallbackMetricDatesAreAwareUtc(self):
        for clock in (None, Mock(side_effect=RuntimeError("clock-secret"))):
            with self.subTest(clock=clock):
                recorder = Mock()
                statusStore = QueueOperationStore()
                before = datetime.datetime.now(datetime.timezone.utc)
                with patch.object(reddit_pm_queue.logger, "error") as logError:
                    exitCode = reddit_pm_queue.dispatchCommandMain(
                        [], output=lambda value: None,
                        storeFactory=lambda: FakeStore(None),
                        attemptAdapter=Mock(),
                        metricsRecorder=recorder,
                        metricsClock=clock,
                        statusStoreFactory=lambda: statusStore,
                    )
                after = datetime.datetime.now(datetime.timezone.utc)

                self.assertEqual(reddit_pm_queue.EXIT_NO_WORK, exitCode)
                self.assertEqual(2, recorder.call_count)
                for call in recorder.call_args_list:
                    for record in call.args[0]:
                        self.assertEqual(datetime.timezone.utc, record["date"].tzinfo)
                        self.assertLessEqual(before, record["date"])
                        self.assertLessEqual(record["date"], after)
                if clock is not None:
                    clock.assert_called_once()
                    logError.assert_called_once_with(
                        "Reddit PM metrics clock failed operation=dispatch"
                    )
                else:
                    logError.assert_not_called()

    def testDispatchCommandKeepsResultWhenMetricsClockFails(self):
        store = FakeStore(None)
        statusStore = Mock()
        statusStore.getQueueStatus.return_value = {
            "activeCount": 0,
            "quarantinedCount": 0,
            "oldestActiveAgeSeconds": 0,
            "head": None,
        }
        output = []
        recorder = Mock()
        clock = Mock(side_effect=RuntimeError("clock failed"))

        exitCode = reddit_pm_queue.dispatchCommandMain(
            [], output=output.append,
            storeFactory=lambda: store,
            attemptAdapter=Mock(),
            metricsRecorder=recorder,
            metricsClock=clock,
            statusStoreFactory=lambda: statusStore,
        )

        self.assertEqual(reddit_pm_queue.EXIT_NO_WORK, exitCode)
        self.assertEqual(["result=no_work"], output)
        self.assertEqual(2, recorder.call_count)
        clock.assert_called_once()
        metricRecords = [
            record for call in recorder.call_args_list for record in call.args[0]
        ]
        metricIdentifiers = [record["identifier"] for record in metricRecords]
        self.assertIn("no-work", metricIdentifiers)
        self.assertIn("queue-active-count", metricIdentifiers)
        self.assertTrue(all(
            isinstance(record["date"], datetime.datetime)
            for record in metricRecords
        ))

    def testDispatchCommandStreamsMetricsBeforeNextSendAndSnapshotsOnce(self):
        firstStore = FakeStore(makeClaim(deliveryId=31))
        secondStore = FakeStore(makeClaim(deliveryId=32))
        finalStore = FakeStore(None)
        stores = iter([firstStore, secondStore, finalStore])
        observations = []
        adapter = Mock(side_effect=[
            RedditPmAttemptResult(accepted, "accepted"),
            RedditPmAttemptResult(terminal, "invalid_user", terminalStatus="invalid_user"),
        ])
        statusStore = Mock()
        statusStore.getQueueStatus.return_value = {
            "activeCount": 0,
            "quarantinedCount": 0,
            "oldestActiveAgeSeconds": 0,
            "head": None,
        }
        recorder = Mock()
        output = []

        def nextStore():
            observations.append((recorder.call_count, statusStore.getQueueStatus.call_count))
            return next(stores)

        resultDates = [datetime.datetime(2026, 10, 4, hour) for hour in (1, 2, 3)]
        snapshotDate = datetime.datetime(2026, 10, 4, 4)
        clock = Mock(side_effect=resultDates + [snapshotDate] * len(
            reddit_pm_queue.reddit_pm_metrics.GAUGE_IDENTIFIERS))

        exitCode = reddit_pm_queue.dispatchCommandMain(
            [], output=output.append,
            storeFactory=nextStore,
            attemptAdapter=adapter,
            metricsRecorder=recorder,
            metricsClock=clock,
            statusStoreFactory=lambda: statusStore,
        )

        self.assertEqual(reddit_pm_queue.EXIT_NO_WORK, exitCode)
        self.assertEqual([(0, 0), (1, 0), (2, 0)], observations)
        self.assertEqual(2, adapter.call_count)
        self.assertEqual(
            ["result=no_work drain_count=2 drain_last_result=terminal"], output
        )
        self.assertEqual(1, statusStore.getQueueStatus.call_count)
        self.assertEqual(4, recorder.call_count)
        batches = [call.args[0] for call in recorder.call_args_list]
        self.assertEqual([
            ["accepted", "queue-drain-duration-seconds"],
            ["terminal", "queue-drain-duration-seconds"],
            ["no-work"],
        ], [[record["identifier"] for record in batch] for batch in batches[:-1]])
        for batch, resultDate in zip(batches, resultDates):
            self.assertTrue(all(record["date"] == resultDate for record in batch))
        self.assertEqual(
            reddit_pm_queue.reddit_pm_metrics.GAUGE_IDENTIFIERS,
            {record["identifier"] for record in batches[-1]},
        )
        self.assertTrue(all(record["date"] == snapshotDate for record in batches[-1]))

    def testExpiredMetricsStreamInUtcBeforeNextSendWithoutDrainDuration(self):
        expiredStore = FakeStore(dict(makeClaim(deliveryId=31), state='expired'))
        acceptedStore = FakeStore(makeClaim(deliveryId=32))
        stores = iter([expiredStore, acceptedStore, FakeStore(None)])
        recorder = Mock()
        statusStore = Mock()
        statusStore.getQueueStatus.return_value = {
            'activeCount': 0, 'expiredCount': 1, 'quarantinedCount': 0,
            'oldestActiveAgeSeconds': 0, 'head': None,
        }
        def attempt(payload):
            self.assertEqual(1, recorder.call_count)
            self.assertEqual(['expired'], [r['identifier'] for r in recorder.call_args.args[0]])
            statusStore.getQueueStatus.assert_not_called()
            return RedditPmAttemptResult(accepted, 'accepted')
        adapter = Mock(side_effect=attempt)
        dates = [datetime.datetime(2026, 10, 4, hour, tzinfo=datetime.timezone.utc)
                 for hour in (1, 2, 3)]
        snapshotDate = datetime.datetime(2026, 10, 4, 4, tzinfo=datetime.timezone.utc)
        clock = Mock(side_effect=dates + [snapshotDate] * len(
            reddit_pm_queue.reddit_pm_metrics.GAUGE_IDENTIFIERS))
        code = reddit_pm_queue.dispatchCommandMain(
            storeFactory=lambda: next(stores), attemptAdapter=adapter,
            metricsRecorder=recorder, metricsClock=clock,
            statusStoreFactory=lambda: statusStore, output=lambda line: None)
        self.assertEqual(reddit_pm_queue.EXIT_NO_WORK, code)
        adapter.assert_called_once()
        batches = [call.args[0] for call in recorder.call_args_list]
        self.assertEqual([['expired'], ['accepted', 'queue-drain-duration-seconds'], ['no-work']],
                         [[r['identifier'] for r in batch] for batch in batches[:-1]])
        for batch, date in zip(batches[:-1], dates):
            self.assertTrue(all(r['date'] == date for r in batch))
        self.assertTrue(all(r['date'].tzinfo == datetime.timezone.utc for batch in batches for r in batch))
        statusStore.getQueueStatus.assert_called_once()
        self.assertEqual(1, next(r['value'] for r in batches[-1] if r['identifier'] == 'queue-expired-count'))

    def testStreamingMetricFailuresDoNotChangeWaitSendOrFinalSnapshot(self):
        for failingIdentifier in ("http-429-deferred", "accepted", "queue-active-count"):
            with self.subTest(failingIdentifier=failingIdentifier):
                firstStore = FakeStore(makeClaim(deliveryId=31))
                secondStore = FakeStore(makeClaim(deliveryId=31))
                storeFactory = Mock(side_effect=[firstStore, secondStore])
                statusStore = QueueOperationStore()
                adapter = Mock(side_effect=[
                    RedditPmAttemptResult(rateLimited, "http_429", retryAfterSeconds=120),
                    RedditPmAttemptResult(accepted, "accepted"),
                ])
                attemptedBatches = []
                savedRecords = []
                output = []

                def record(records):
                    attemptedBatches.append(records)
                    if records[0]["identifier"] == failingIdentifier:
                        raise RuntimeError("recipient-secret credential-secret")
                    savedRecords.extend(records)

                def observeWait(delay):
                    self.assertEqual(1, len(attemptedBatches))
                    self.assertEqual([], statusStore.calls)
                    self.assertEqual(1, adapter.call_count)

                with patch("roundup.reddit_pm_queue.time.sleep", side_effect=observeWait) as sleep, \
                        self.assertLogs(reddit_pm_queue.loggerName, logging.ERROR) as captured:
                    exitCode = reddit_pm_queue.dispatchCommandMain(
                        [], output=output.append, storeFactory=storeFactory,
                        attemptAdapter=adapter, metricsRecorder=record,
                        statusStoreFactory=lambda: statusStore, maxItems=1,
                    )

                self.assertEqual(reddit_pm_queue.EXIT_ACCEPTED, exitCode)
                self.assertEqual(2, adapter.call_count)
                self.assertEqual(2, storeFactory.call_count)
                sleep.assert_called_once_with(121)
                self.assertEqual(
                    ("defer", 31, "owner-token", 121, "http_429"), firstStore.calls[-1]
                )
                self.assertEqual(
                    ("finalize", 31, "owner-token", "accepted", 2), secondStore.calls[-1]
                )
                self.assertEqual(
                    ["result=accepted delivery_id=31 detail=drain_limit_reached "
                     "drain_count=1 drain_last_result=accepted"], output
                )
                self.assertEqual(["status"], statusStore.calls)
                self.assertTrue(statusStore.closed)
                self.assertEqual(
                    ["http-429-deferred", "accepted", "queue-active-count"],
                    [batch[0]["identifier"] for batch in attemptedBatches],
                )
                self.assertNotIn(failingIdentifier, [
                    record["identifier"] for record in savedRecords
                ])
                self.assertEqual(1, len(captured.output))
                self.assertIn("metrics write failed", captured.output[0])
                self.assertNotIn("recipient-secret", captured.output[0])
                self.assertNotIn("credential-secret", captured.output[0])

    def testSnapshotQueryFailureCannotDiscardAlreadyStreamedOutcome(self):
        recorder = Mock()
        statusStore = QueueOperationStore(statusError=RuntimeError("status-secret"))
        output = []

        with self.assertLogs(reddit_pm_queue.loggerName, logging.ERROR) as captured:
            exitCode = reddit_pm_queue.dispatchCommandMain(
                [], output=output.append, storeFactory=lambda: FakeStore(None),
                attemptAdapter=Mock(), metricsRecorder=recorder,
                statusStoreFactory=lambda: statusStore,
            )

        self.assertEqual(reddit_pm_queue.EXIT_NO_WORK, exitCode)
        self.assertEqual(["result=no_work"], output)
        recorder.assert_called_once()
        self.assertEqual(["no-work"], [
            record["identifier"] for record in recorder.call_args.args[0]
        ])
        self.assertEqual(["status"], statusStore.calls)
        self.assertTrue(statusStore.closed)
        self.assertIn("metrics write failed", captured.output[0])
        self.assertNotIn("status-secret", captured.output[0])

    def testDefaultDispatchLimitIsFiveHundred(self):
        self.assertEqual(500, reddit_pm_queue.DEFAULT_DISPATCH_MAX_ITEMS)

    def testDispatchCommandStopsAtItemLimitAndReportsBound(self):
        firstStore = FakeStore(makeClaim(deliveryId=31))
        secondStore = FakeStore(makeClaim(deliveryId=32))
        thirdStore = FakeStore(makeClaim(deliveryId=33))
        storeFactory = Mock(side_effect=[firstStore, secondStore, thirdStore])
        adapter = Mock(return_value=RedditPmAttemptResult(
            accepted, "accepted", terminalStatus=None, retryAfterSeconds=None
        ))
        output = []

        exitCode = reddit_pm_queue.dispatchCommandMain(
            [], output=output.append,
            storeFactory=storeFactory,
            attemptAdapter=adapter,
            maxItems=2,
        )

        self.assertEqual(reddit_pm_queue.EXIT_ACCEPTED, exitCode)
        self.assertEqual(2, storeFactory.call_count)
        self.assertEqual(2, adapter.call_count)
        self.assertEqual(
            ["result=accepted delivery_id=32 detail=drain_limit_reached "
             "drain_count=2 drain_last_result=accepted"], output
        )

    def testDispatchStoreConstructionFailureReturnsSanitizedError(self):
        with self.assertLogs(reddit_pm_queue.loggerName, logging.ERROR) as captured:
            result = reddit_pm_queue.dispatchOne(
                storeFactory=Mock(side_effect=RuntimeError("body-secret")),
                attemptAdapter=Mock(),
            )

        self.assertEqual(reddit_pm_queue.RESULT_ERROR, result.kind)
        self.assertEqual("store_construction_failed", result.detail)
        self.assertNotIn("body-secret", " ".join(captured.output))

    def testDispatchCliValidationNoWorkAndTakeoverAvoidPrawConstruction(self):
        invalidStoreFactory = Mock()
        invalidAdapterFactory = Mock()
        invalidOutput = []
        invalidExit = reddit_pm_queue.dispatchCommandMain(
            ["unexpected"], output=invalidOutput.append,
            storeFactory=invalidStoreFactory,
            attemptAdapterFactory=invalidAdapterFactory,
            productionCheck=lambda: True,
        )
        self.assertEqual(reddit_pm_queue.EXIT_VALIDATION_FAILURE, invalidExit)
        invalidStoreFactory.assert_not_called()
        invalidAdapterFactory.assert_not_called()

        for claim, expectedExit in (
                (None, reddit_pm_queue.EXIT_NO_WORK),
                (makeClaim(takeover=True), reddit_pm_queue.EXIT_TAKEOVER)):
            with self.subTest(expectedExit=expectedExit):
                store = FakeStore(claim)
                adapterFactory = Mock()
                output = []
                exitCode = reddit_pm_queue.dispatchCommandMain(
                    [], output=output.append,
                    storeFactory=lambda: store,
                    attemptAdapterFactory=adapterFactory,
                    productionCheck=lambda: True,
                )
                self.assertEqual(expectedExit, exitCode)
                adapterFactory.assert_not_called()
                rendered = " ".join(output)
                for secret in ("reader-secret", "subject-secret", "body-secret"):
                    self.assertNotIn(secret, rendered)


if __name__ == "__main__":
    unittest.main()
