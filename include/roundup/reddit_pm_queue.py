"""Queue orchestration and isolated CLI for the Reddit PM queue."""

from collections import namedtuple
import getpass
import logging
import os
import re
import time

from db.reddit_pm_delivery_db_helper import (
    DeliveryPayload as RedditPmPayload,
    InvalidDeliveryState,
    StaleDeliveryOwner,
)
from roundup import reddit_pm_metrics
from reddit_pm_vocabulary import (
    ATTEMPT_PRE_COMPOSE_AUTH_REJECTED,
    ATTEMPT_PAYLOAD_REJECTED,
    DISPATCH_ACCEPTED as RESULT_ACCEPTED,
    DISPATCH_RECIPIENT_COOLDOWN as RESULT_RECIPIENT_COOLDOWN,
    DISPATCH_DEFERRED as RESULT_DEFERRED,
    DISPATCH_ERROR as RESULT_ERROR,
    DISPATCH_EXPIRED as RESULT_EXPIRED,
    DISPATCH_NO_WORK as RESULT_NO_WORK,
    DISPATCH_QUARANTINED as RESULT_QUARANTINED,
    DISPATCH_RETRY_SCHEDULED as RESULT_RETRY_SCHEDULED,
    DISPATCH_STALE as RESULT_STALE,
    DISPATCH_TAKEOVER as RESULT_TAKEOVER,
    DISPATCH_TERMINAL as RESULT_TERMINAL,
    DISPATCH_VALIDATION_FAILURE as RESULT_VALIDATION_FAILURE,
)


loggerName = __name__
logger = logging.getLogger(loggerName)
auditLoggerName = __name__ + ".audit"
auditLogger = logging.getLogger(auditLoggerName)

EXIT_ACCEPTED = 0
EXIT_TERMINAL = 10
EXIT_DEFERRED = 11
EXIT_RETRY_SCHEDULED = 12
EXIT_TAKEOVER = 13
EXIT_NO_WORK = 14
EXIT_QUARANTINED = 15
EXIT_STALE = 16
EXIT_EXPIRED = 17
EXIT_VALIDATION_FAILURE = 64
EXIT_ERROR = 70
DEFAULT_DISPATCH_MAX_ITEMS = 500
DEFAULT_DISPATCH_MAX_SECONDS = 10 * 60
RATE_LIMIT_DETAILS = frozenset({"http_429", "reddit_ratelimit"})

RESULT_EXIT_CODES = {
    RESULT_ACCEPTED: EXIT_ACCEPTED,
    RESULT_TERMINAL: EXIT_TERMINAL,
    RESULT_RECIPIENT_COOLDOWN: EXIT_TERMINAL,
    RESULT_DEFERRED: EXIT_DEFERRED,
    RESULT_RETRY_SCHEDULED: EXIT_RETRY_SCHEDULED,
    RESULT_TAKEOVER: EXIT_TAKEOVER,
    RESULT_NO_WORK: EXIT_NO_WORK,
    RESULT_QUARANTINED: EXIT_QUARANTINED,
    RESULT_STALE: EXIT_STALE,
    RESULT_VALIDATION_FAILURE: EXIT_VALIDATION_FAILURE,
    RESULT_ERROR: EXIT_ERROR,
    RESULT_EXPIRED: EXIT_EXPIRED,
}


def _log(level, message, *arguments):
    """Diagnostic failures must never change a durable delivery outcome."""
    try:
        getattr(logger, level)(message, *arguments)
    except Exception:
        try:
            logger.error("Reddit PM diagnostic logging failed")
        except Exception:
            return


def _closeStoreSafely(store, operation):
    try:
        store.close()
    except Exception:
        _log("error", "Reddit PM store cleanup failed operation=%s", operation)


class DispatchResult(namedtuple(
        "DispatchResultFields",
        "kind deliveryId attemptCount rateLimitCount delaySeconds drainDurationSeconds "
        "committed detail drainCount drainLastKind excludedSenders quarantinedCount firstQuarantinedId")):
    __slots__ = ()


DispatchResult.__new__.__defaults__ = (
    None, None, None, None, False, None, None, None, (), 0, None
)


def _defaultStoreFactory():
    from db.reddit_pm_delivery_db_helper import createRedditPmDeliveryStore
    return createRedditPmDeliveryStore()


def _defaultProductionCheck():
    from util import Const
    return Const.isVps()


def _defaultAttemptAdapterFactory(senderKey, beforeCompose=None, clientCache=None):
    from reddit_pm_senders import REDDIT_PM_SENDERS
    if senderKey not in REDDIT_PM_SENDERS:
        raise ValueError("Unsupported Reddit PM sender")
    from reddit.reddit_pm_transport import (
        RedditPmPayload as TransportPayload,
        attemptRedditPm,
        createRedditPmClientForSender,
    )
    if clientCache is not None and senderKey in clientCache:
        client = clientCache[senderKey]
        client.composeGate.beforeCompose = beforeCompose
    else:
        client = createRedditPmClientForSender(senderKey, beforeCompose=beforeCompose)
        if clientCache is not None:
            clientCache[senderKey] = client

    def attempt(payload):
        return attemptRedditPm(
            TransportPayload(payload.recipient, payload.subject, payload.body),
            client=client,
        )

    return attempt


def _delaySeconds(value):
    from reddit_pm_retry import redditPmRetryDelay
    return redditPmRetryDelay(value, safetyBuffer=1)


def _transitionResult(kind, deliveryId, transition, delaySeconds=None, detail=None):
    return DispatchResult(
        kind,
        deliveryId,
        attemptCount=transition.get("attemptCount"),
        rateLimitCount=transition.get("rateLimitCount"),
        delaySeconds=delaySeconds,
        detail=detail,
    )


def _recordFailure(store, claim, failureKind, kindOverride=None, metricDetail=None):
    try:
        transition = store.recordFailure(
            claim["id"], claim["ownerToken"], failureKind
        )
    except StaleDeliveryOwner:
        return DispatchResult(RESULT_STALE, claim["id"])
    except Exception:
        _log("error", "Reddit PM failure transition failed deliveryId=%s", claim["id"])
        return DispatchResult(
            RESULT_ERROR, claim["id"], detail="transition_failed"
        )
    if transition["state"] == "quarantined":
        kind = RESULT_QUARANTINED
    elif kindOverride is not None:
        kind = kindOverride
    else:
        kind = RESULT_RETRY_SCHEDULED
    return _transitionResult(kind, claim["id"], transition, detail=metricDetail)


class _ComposePinFailed(Exception):
    """The durable HTTP permission is unknown; do not mutate or retry the claim."""


def _dispatchOne(storeFactory=None, attemptAdapter=None, attemptAdapterFactory=None,
                 productionCheck=None, _clientCache=None):
    liveAttempt = attemptAdapter is None
    if liveAttempt:
        posture = productionCheck or _defaultProductionCheck
        if not posture():
            return DispatchResult(
                RESULT_VALIDATION_FAILURE, None, detail="production_posture_required"
            )
    factory = storeFactory or _defaultStoreFactory
    try:
        store = factory()
    except Exception:
        _log("error", "Reddit PM store construction failed")
        return DispatchResult(
            RESULT_ERROR, None, detail="store_construction_failed"
        )
    try:
        try:
            claim = store.claimHead()
        except Exception:
            _log("error", "Reddit PM dispatch claim failed")
            return DispatchResult(RESULT_ERROR, None, detail="claim_failed")
        if claim is None:
            _log("info", "Reddit PM dispatch found no work")
            return DispatchResult(RESULT_NO_WORK, None)
        _log("info",
            "Reddit PM claim deliveryId=%s state=%s attemptCount=%s "
            "rateLimitCount=%s tookOverExpiredClaim=%s finalizeOnly=%s "
            "expectedAssociationCount=%s",
            claim["id"], claim.get("state"), claim.get("attemptCount"),
            claim.get("rateLimitCount"), claim.get("tookOverExpiredClaim"),
            claim.get("finalizeOnly"), claim.get("expectedAssociationCount"),
        )
        if claim.get("state") == "expired":
            return DispatchResult(RESULT_EXPIRED, claim["id"], committed=True)
        if claim.get("finalizeOnly"):
            finalOutcome = claim.get("finalizationOutcome")
            if finalOutcome == RESULT_ACCEPTED:
                resultKind = RESULT_ACCEPTED
            elif finalOutcome == RESULT_RECIPIENT_COOLDOWN:
                resultKind = RESULT_RECIPIENT_COOLDOWN
            elif finalOutcome:
                resultKind = RESULT_TERMINAL
            else:
                _log("error", "Invalid Reddit PM finalize-only claim deliveryId=%s", claim["id"])
                return DispatchResult(
                    RESULT_ERROR, claim["id"], detail="invalid_finalization_outcome"
                )
            try:
                finalized = store.finalizeDelivery(
                    claim["id"], claim["ownerToken"], finalOutcome,
                    claim["expectedAssociationCount"],
                )
            except StaleDeliveryOwner:
                return DispatchResult(RESULT_STALE, claim["id"])
            except Exception:
                _closeStoreSafely(store, "failed_finalize_only")
                store = None
                recoveryStore = None
                try:
                    recoveryStore = factory()
                    recovered = recoveryStore.recoverFinalization(
                        claim["id"], claim["ownerToken"], finalOutcome,
                        claim["expectedAssociationCount"],
                    )
                except StaleDeliveryOwner:
                    return DispatchResult(RESULT_STALE, claim["id"])
                except Exception:
                    _log("error",
                        "Reddit PM finalize-only recovery failed deliveryId=%s",
                        claim["id"],
                    )
                    return DispatchResult(
                        RESULT_ERROR, claim["id"], detail="finalization_recovery_failed"
                    )
                finally:
                    if recoveryStore is not None:
                        _closeStoreSafely(recoveryStore, "finalize_only_recovery")
                return DispatchResult(
                    resultKind, claim["id"],
                    drainDurationSeconds=recovered.get("drainDurationSeconds"),
                    committed=True,
                )
            _log("info",
                "Reddit PM finalization committed deliveryId=%s outcome=%s "
                "drainDurationSeconds=%s",
                claim["id"], resultKind, finalized.get("drainDurationSeconds"),
            )
            return DispatchResult(
                resultKind, claim["id"],
                drainDurationSeconds=finalized["drainDurationSeconds"],
                committed=True,
            )
        if claim["tookOverExpiredClaim"]:
            result = _recordFailure(
                store, claim, "takeover", kindOverride=RESULT_TAKEOVER,
                metricDetail="takeover",
            )
            if result.kind == RESULT_TAKEOVER and result.attemptCount == 3:
                result = result._replace(kind=RESULT_QUARANTINED)
            return result

        priorSafety = False
        finalizationMarked = False

        def pinCompose(mayHaveSent, previousNoSend=False):
            nonlocal priorSafety
            try:
                if mayHaveSent and previousNoSend:
                    store.recordNoSend(claim["id"], claim["ownerToken"],
                                       claim["senderKey"], priorSafety)
                pinned = store.pinSenderForCompose(
                    claim["id"], claim["ownerToken"], claim["senderKey"],
                    expire=not mayHaveSent,
                )
                if pinned is not False and (not isinstance(pinned, dict) or
                        type(pinned.get("fallbackSafe")) is not bool):
                    raise _ComposePinFailed()
            except StaleDeliveryOwner:
                raise
            except Exception:
                raise _ComposePinFailed() from None
            if pinned:
                priorSafety = pinned["fallbackSafe"]
                claim["senderLocked"] = True
            return pinned is not False

        while True:
            _log("info", "Reddit PM sender selected deliveryId=%s senderKey=%s",
                 claim["id"], claim.get("senderKey"))
            if liveAttempt:
                from reddit_pm_senders import getEnabledRedditPmSenders, REDDIT_PM_SENDERS
                if claim.get("senderKey") not in REDDIT_PM_SENDERS:
                    return DispatchResult(RESULT_ERROR, claim["id"], detail="adapter_construction_failed")
                try:
                    enabled = getEnabledRedditPmSenders()
                except ValueError:
                    return DispatchResult(RESULT_VALIDATION_FAILURE, claim["id"],
                                          detail="invalid_sender_configuration")
                if claim.get("senderKey") not in enabled:
                    try:
                        store.expireUnavailableSender(claim["id"], claim["ownerToken"])
                    except StaleDeliveryOwner:
                        return DispatchResult(RESULT_STALE, claim["id"])
                    except Exception:
                        _log("error", "Reddit PM unavailable sender expiry failed deliveryId=%s", claim["id"])
                        return DispatchResult(RESULT_ERROR, claim["id"], detail="transition_failed")
                    _log("warning",
                         "Reddit PM delivery expired: sender not enabled deliveryId=%s "
                         "senderKey=%s senderLocked=%s",
                         claim["id"], claim.get("senderKey"), claim.get("senderLocked"))
                    return DispatchResult(RESULT_EXPIRED, claim["id"], committed=True,
                                          detail="sender_unavailable")
                try:
                    if attemptAdapterFactory is not None:
                        attemptAdapter = attemptAdapterFactory()
                    else:
                        attemptAdapter = _defaultAttemptAdapterFactory(
                            senderKey=claim["senderKey"], beforeCompose=pinCompose,
                            clientCache=_clientCache,
                        )
                except Exception:
                    _log("error", "Reddit PM live adapter construction failed deliveryId=%s", claim["id"])
                    return _recordFailure(
                        store, claim, "reddit_client_error", kindOverride=RESULT_ERROR
                    )._replace(detail="adapter_construction_failed")

            try:
                if not store.prepareAttempt(claim["id"], claim["ownerToken"]):
                    return DispatchResult(RESULT_EXPIRED, claim["id"], committed=True)
            except StaleDeliveryOwner:
                return DispatchResult(RESULT_STALE, claim["id"])
            except Exception:
                _log("error", "Reddit PM pre-send gate failed deliveryId=%s", claim["id"])
                return DispatchResult(RESULT_ERROR, claim["id"], detail="send_gate_failed")

            try:
                attemptResult = attemptAdapter(claim["payload"])
            except _ComposePinFailed:
                _log("error", "Reddit PM compose pin failed deliveryId=%s", claim["id"])
                return DispatchResult(RESULT_ERROR, claim["id"], detail="compose_pin_failed")
            except StaleDeliveryOwner:
                return DispatchResult(RESULT_STALE, claim["id"])
            except Exception:
                _log("error", "Unexpected Reddit PM adapter failure deliveryId=%s", claim["id"])
                failure = _recordFailure(
                    store, claim, "reddit_client_error", kindOverride=RESULT_ERROR
                )
                return failure._replace(detail="adapter_error")

            if getattr(attemptResult, "outcome", None) == ATTEMPT_PRE_COMPOSE_AUTH_REJECTED:
                return _recordFailure(store, claim, "reddit_client_error",
                                      metricDetail=ATTEMPT_PRE_COMPOSE_AUTH_REJECTED)
            if (getattr(attemptResult, "outcome", None) == RESULT_TERMINAL and
                    getattr(attemptResult, "terminalStatus", None) == "whitelist"):
                try:
                    transition = store.recordWhitelistRejection(
                        claim["id"], claim["ownerToken"], claim["senderKey"],
                        priorSafety and getattr(attemptResult, "noSend", False))
                    if transition["state"] == "claimed":
                        claim["senderKey"] = transition["senderKey"]
                        continue
                    if (transition["state"] != "finalizing" or
                            transition["finalizationOutcome"] != "whitelist"):
                        raise ValueError("Invalid whitelist transition")
                    finalizationMarked = True
                except StaleDeliveryOwner:
                    return DispatchResult(RESULT_STALE, claim["id"])
                except Exception:
                    return DispatchResult(RESULT_ERROR, claim["id"], detail="whitelist_transition_failed")
            break

        outcome = getattr(attemptResult, "outcome", None)
        reason = getattr(attemptResult, "reason", None)
        terminalStatus = getattr(attemptResult, "terminalStatus", None)
        retryAfterSeconds = getattr(attemptResult, "retryAfterSeconds", None)
        _log("info",
            "Reddit PM attempt deliveryId=%s outcome=%s reason=%s "
            "terminalStatus=%s retryAfterSeconds=%s",
            claim["id"], outcome, reason, terminalStatus, retryAfterSeconds,
        )

        if outcome == RESULT_EXPIRED:
            return DispatchResult(RESULT_EXPIRED, claim["id"], committed=True)

        if (outcome == ATTEMPT_PAYLOAD_REJECTED and reason == "text_validation" and
                getattr(attemptResult, "noSend", False)):
            try:
                transition = store.quarantinePayloadRejection(claim["id"], claim["ownerToken"])
            except StaleDeliveryOwner:
                return DispatchResult(RESULT_STALE, claim["id"])
            except Exception:
                _log("error", "Reddit PM payload quarantine failed deliveryId=%s", claim["id"])
                return DispatchResult(RESULT_ERROR, claim["id"], detail="transition_failed")
            _log("error", "Reddit PM payload quarantined deliveryId=%s senderKey=%s "
                 "reason=text_validation priorAttemptCount=%s retryBudgetExhausted=True",
                 claim["id"], claim.get("senderKey"), claim.get("attemptCount"))
            return _transitionResult(RESULT_QUARANTINED, claim["id"], transition, detail=reason)

        if outcome == "rate_limited":
            if getattr(attemptResult, "noSend", False):
                try:
                    store.recordNoSend(claim["id"], claim["ownerToken"],
                                       claim["senderKey"], priorSafety)
                except StaleDeliveryOwner:
                    return DispatchResult(RESULT_STALE, claim["id"])
                except Exception:
                    return DispatchResult(RESULT_ERROR, claim["id"], detail="no_send_transition_failed")
            delay = _delaySeconds(retryAfterSeconds)
            try:
                transition = store.deferRateLimit(
                    claim["id"], claim["ownerToken"], delay, reason
                )
            except StaleDeliveryOwner:
                return DispatchResult(RESULT_STALE, claim["id"])
            except Exception:
                _log("error", "Reddit PM rate transition failed deliveryId=%s", claim["id"])
                return DispatchResult(RESULT_ERROR, claim["id"], detail="transition_failed")
            _log("info",
                "Reddit PM rate limit deferred deliveryId=%s reason=%s "
                "requestedRetryAfterSeconds=%s appliedDelaySeconds=%s "
                "attemptCount=%s rateLimitCount=%s",
                claim["id"], reason, retryAfterSeconds, delay,
                transition.get("attemptCount"), transition.get("rateLimitCount"),
            )
            return _transitionResult(
                RESULT_DEFERRED, claim["id"], transition, delay, detail=reason
            )

        if outcome in {"transient", "indeterminate"}:
            return _recordFailure(store, claim, reason, metricDetail=outcome)

        if outcome == RESULT_ACCEPTED:
            finalOutcome = RESULT_ACCEPTED
            resultKind = RESULT_ACCEPTED
        elif outcome == RESULT_TERMINAL and terminalStatus:
            finalOutcome = terminalStatus
            resultKind = RESULT_TERMINAL
        else:
            _log("error", "Invalid Reddit PM adapter result deliveryId=%s", claim["id"])
            return _recordFailure(
                store, claim, "reddit_client_error", kindOverride=RESULT_ERROR
            )._replace(detail="invalid_adapter_result")

        try:
            if not finalizationMarked:
                store.markFinalizing(
                    claim["id"], claim["ownerToken"], finalOutcome
                )
        except StaleDeliveryOwner:
            return DispatchResult(RESULT_STALE, claim["id"])
        except Exception:
            _closeStoreSafely(store, "failed_finalizing_marker")
            store = None
            try:
                store = factory()
                store.recoverFinalizingMarker(
                    claim["id"], claim["ownerToken"], finalOutcome
                )
            except StaleDeliveryOwner:
                return DispatchResult(RESULT_STALE, claim["id"])
            except Exception:
                _log("error",
                    "Reddit PM finalizing marker recovery failed deliveryId=%s",
                    claim["id"],
                )
                return DispatchResult(
                    RESULT_ERROR, claim["id"], detail="finalizing_marker_recovery_failed"
                )

        try:
            finalized = store.finalizeDelivery(
                claim["id"],
                claim["ownerToken"],
                finalOutcome,
                claim["expectedAssociationCount"],
            )
        except StaleDeliveryOwner:
            return DispatchResult(RESULT_STALE, claim["id"])
        except Exception:
            _closeStoreSafely(store, "failed_finalization")
            store = None
            recoveryStore = None
            try:
                recoveryStore = factory()
                recovered = recoveryStore.recoverFinalization(
                    claim["id"],
                    claim["ownerToken"],
                    finalOutcome,
                    claim["expectedAssociationCount"],
                )
            except StaleDeliveryOwner:
                return DispatchResult(RESULT_STALE, claim["id"])
            except Exception:
                _log("error", "Reddit PM finalization recovery failed deliveryId=%s", claim["id"])
                return DispatchResult(
                    RESULT_ERROR, claim["id"], detail="finalization_recovery_failed"
                )
            finally:
                if recoveryStore is not None:
                    _closeStoreSafely(recoveryStore, "finalization_recovery")
            _log("info",
                "Reddit PM finalization recovered deliveryId=%s outcome=%s "
                "drainDurationSeconds=%s",
                claim["id"], resultKind, recovered.get("drainDurationSeconds"),
            )
            return DispatchResult(
                resultKind,
                claim["id"],
                drainDurationSeconds=recovered.get("drainDurationSeconds"),
                committed=True,
            )
        _log("info",
            "Reddit PM finalization committed deliveryId=%s outcome=%s "
            "drainDurationSeconds=%s",
            claim["id"], resultKind, finalized.get("drainDurationSeconds"),
        )
        return DispatchResult(
            resultKind,
            claim["id"],
            drainDurationSeconds=finalized["drainDurationSeconds"],
            committed=True,
        )
    finally:
        if store is not None:
            _closeStoreSafely(store, "dispatch")


def dispatchOne(storeFactory=None, attemptAdapter=None, attemptAdapterFactory=None,
                productionCheck=None, metricsRecorder=None, metricsClock=None,
                statusStoreFactory=None, recordMetrics=True, _clientCache=None):
    result = _dispatchOne(
        storeFactory=storeFactory,
        attemptAdapter=attemptAdapter,
        attemptAdapterFactory=attemptAdapterFactory,
        productionCheck=productionCheck,
        _clientCache=_clientCache,
    )
    shouldRecord = recordMetrics and (
        metricsRecorder is not None or storeFactory is None
    )
    if shouldRecord:
        try:
            status = queueStatus(storeFactory=statusStoreFactory)
            metrics = reddit_pm_metrics.createQueueMetrics(
                recorder=metricsRecorder, clock=metricsClock
            )
            metrics.recordDispatch(result, status)
        except Exception:
            _log("error", "Reddit PM metrics write failed operation=dispatch")
    return result


def queueStatus(storeFactory=None):
    factory = storeFactory or _defaultStoreFactory
    store = factory()
    try:
        return store.getQueueStatus()
    finally:
        _closeStoreSafely(store, "status")


def renderStatus(status):
    head = status.get("head")
    fields = [
        f"active={int(status.get('activeCount', 0))}",
        f"quarantined={int(status.get('quarantinedCount', 0))}",
        f"expired={int(status.get('expiredCount', 0))}",
        f"oldest_active_age_seconds={int(status.get('oldestActiveAgeSeconds', 0))}",
    ]
    if head is None:
        fields.append("head=none")
    else:
        fields.extend([
            f"head_id={int(head['id'])}",
            f"head_state={head['state']}",
            f"head_condition={head['condition']}",
            f"attempts={int(head['attemptCount'])}",
            f"rate_limits={int(head['rateLimitCount'])}",
            f"next_attempt_at={head['nextAttemptAt']}",
            f"claim_expires_at={head['claimExpiresAt']}",
            f"last_failure={head['lastFailureKind']}",
        ])
    return " ".join(fields)


def _executionActor():
    raw = next((os.environ.get(name) for name in (
        "BUILD_TAG", "BUILD_ID", "JOB_NAME", "USER", "LOGNAME"
    ) if os.environ.get(name)), None)
    if raw is None:
        try:
            raw = getpass.getuser()
        except Exception:
            raw = "unknown"
    value = re.sub(r"[^A-Za-z0-9_.:@/-]+", "_", str(raw).strip())[:64]
    return value or "unknown"


def _requeueQuarantined(deliveryId, storeFactory=None, actorFactory=None):
    if isinstance(deliveryId, bool) or not isinstance(deliveryId, int) or deliveryId <= 0:
        return DispatchResult(
            RESULT_VALIDATION_FAILURE, None, detail="positive_delivery_id_required"
        )
    actor = (actorFactory or _executionActor)()
    factory = storeFactory or _defaultStoreFactory
    store = None
    outcome = "error"
    try:
        try:
            store = factory()
            store.requeueDelivery(deliveryId)
            outcome = RESULT_ACCEPTED
            return DispatchResult(RESULT_ACCEPTED, deliveryId, committed=True)
        except InvalidDeliveryState:
            outcome = "refused"
            return DispatchResult(
                RESULT_VALIDATION_FAILURE, deliveryId, detail="requeue_refused"
            )
        except Exception:
            outcome = RESULT_ERROR
            return DispatchResult(RESULT_ERROR, deliveryId, detail="requeue_failed")
    finally:
        if store is not None:
            _closeStoreSafely(store, "requeue")
        auditLogger.info(
            "actor=%s deliveryId=%s action=requeue outcome=%s",
            actor, deliveryId, outcome,
        )


def requeueQuarantined(deliveryId, storeFactory=None, actorFactory=None,
                       metricsRecorder=None, metricsClock=None):
    result = _requeueQuarantined(
        deliveryId, storeFactory=storeFactory, actorFactory=actorFactory
    )
    shouldRecord = metricsRecorder is not None or storeFactory is None
    if shouldRecord:
        try:
            metrics = reddit_pm_metrics.createQueueMetrics(
                recorder=metricsRecorder, clock=metricsClock
            )
            metrics.recordEvent(reddit_pm_metrics.eventForRequeueResult(result))
        except Exception:
            _log("error", "Reddit PM metrics write failed operation=requeue")
    return result


def renderResult(result):
    fields = [f"result={result.kind}"]
    if result.deliveryId is not None:
        fields.append(f"delivery_id={int(result.deliveryId)}")
    if result.attemptCount is not None:
        fields.append(f"attempt_count={int(result.attemptCount)}")
    if result.rateLimitCount is not None:
        fields.append(f"rate_limit_count={int(result.rateLimitCount)}")
    if result.delaySeconds is not None:
        fields.append(f"delay_seconds={int(result.delaySeconds)}")
    if result.detail is not None:
        fields.append(f"detail={result.detail}")
    if result.drainCount:
        fields.append(f"drain_count={int(result.drainCount)}")
    if result.drainLastKind is not None:
        fields.append(f"drain_last_result={result.drainLastKind}")
    if result.excludedSenders:
        fields.append("excluded_senders=" + ",".join(result.excludedSenders))
    if result.quarantinedCount:
        fields.append(f"quarantined_count={int(result.quarantinedCount)}")
        fields.append(f"first_quarantined_id={int(result.firstQuarantinedId)}")
    return " ".join(fields)


def dispatchCommandMain(arguments=None, output=print, **dispatchOptions):
    arguments = list(arguments or [])
    if arguments:
        result = DispatchResult(
            RESULT_VALIDATION_FAILURE, None, detail="dispatch_accepts_no_arguments"
        )
    else:
        metricsRecorder = dispatchOptions.pop("metricsRecorder", None)
        metricsClock = dispatchOptions.pop("metricsClock", None)
        statusStoreFactory = dispatchOptions.pop("statusStoreFactory", None)
        shouldRecordMetrics = (
            metricsRecorder is not None or dispatchOptions.get("storeFactory") is None
        )
        maxItems = dispatchOptions.pop(
            "maxItems", DEFAULT_DISPATCH_MAX_ITEMS
        )
        if isinstance(maxItems, bool) or not isinstance(maxItems, int) or maxItems <= 0:
            result = DispatchResult(
                RESULT_VALIDATION_FAILURE, None,
                detail="positive_max_items_required",
            )
        else:
            metricClock = metricsClock or reddit_pm_metrics.utcNow
            metricClockFailed = False
            if shouldRecordMetrics:
                dispatchOptions["recordMetrics"] = False

            def safeMetricClock():
                nonlocal metricClockFailed
                if metricClockFailed:
                    return reddit_pm_metrics.utcNow()
                try:
                    return metricClock()
                except Exception:
                    metricClockFailed = True
                    _log("error", "Reddit PM metrics clock failed operation=dispatch")
                    return reddit_pm_metrics.utcNow()

            def recordMetricResult(metricResult):
                if not shouldRecordMetrics:
                    return
                try:
                    resultDate = safeMetricClock()
                    metrics = reddit_pm_metrics.createQueueMetrics(
                        recorder=metricsRecorder, clock=safeMetricClock
                    )
                    metrics.recordDispatchEvents([metricResult], resultDates=[resultDate])
                except Exception:
                    _log("error", "Reddit PM metrics write failed operation=dispatch")

            if dispatchOptions.get("attemptAdapter") is None:
                adapterFactory = dispatchOptions.get("attemptAdapterFactory")
                if adapterFactory is None:
                    dispatchOptions["_clientCache"] = {}
                else:
                    adapterCache = {}

                    def cachedAdapterFactory():
                        if "adapter" not in adapterCache:
                            adapterCache["adapter"] = adapterFactory()
                        return adapterCache["adapter"]

                    dispatchOptions["attemptAdapterFactory"] = cachedAdapterFactory

            drainCount = 0
            lastDrainKind = None
            quarantinedCount = 0
            firstQuarantinedId = None
            drainDeadline = time.monotonic() + DEFAULT_DISPATCH_MAX_SECONDS
            result = dispatchOne(**dispatchOptions)
            recordMetricResult(result)
            while True:
                payloadQuarantined = result.kind == RESULT_QUARANTINED and result.detail == "text_validation"
                if payloadQuarantined:
                    quarantinedCount += 1
                    if firstQuarantinedId is None:
                        firstQuarantinedId = result.deliveryId
                if payloadQuarantined or result.kind in {RESULT_ACCEPTED, RESULT_TERMINAL, RESULT_EXPIRED, RESULT_RECIPIENT_COOLDOWN}:
                    drainCount += 1
                    lastDrainKind = result.kind
                    timeLimitReached = time.monotonic() >= drainDeadline
                    if drainCount >= maxItems or timeLimitReached:
                        result = result._replace(
                            detail=result.detail or (
                                "drain_time_limit_reached" if timeLimitReached else "drain_limit_reached"),
                            drainCount=drainCount,
                            drainLastKind=lastDrainKind,
                        )
                        break
                    result = dispatchOne(**dispatchOptions)
                    recordMetricResult(result)
                    continue

                if result.kind == RESULT_DEFERRED and result.detail in RATE_LIMIT_DETAILS:
                    from reddit_pm_retry import redditPmRetryDelay
                    delay = redditPmRetryDelay(result.delaySeconds)
                    if delay >= drainDeadline - time.monotonic():
                        _log("info", "Reddit PM drain stopped reason=drain_time_limit_reached "
                                    "deliveryId=%s", result.deliveryId)
                        result = result._replace(drainCount=drainCount, drainLastKind=lastDrainKind)
                        break
                    _log("info",
                        "Reddit PM dispatch waiting delaySeconds=%s after rate limit "
                        "deliveryId=%s reason=%s",
                        delay, result.deliveryId, result.detail,
                    )
                    time.sleep(delay)
                    if time.monotonic() >= drainDeadline:
                        result = result._replace(drainCount=drainCount, drainLastKind=lastDrainKind)
                        break
                    result = dispatchOne(**dispatchOptions)
                    recordMetricResult(result)
                    continue

                result = result._replace(
                    drainCount=drainCount,
                    drainLastKind=lastDrainKind,
                )
                break

            result = result._replace(quarantinedCount=quarantinedCount,
                                     firstQuarantinedId=firstQuarantinedId)
            if shouldRecordMetrics:
                try:
                    status = queueStatus(storeFactory=statusStoreFactory)
                    metrics = reddit_pm_metrics.createQueueMetrics(
                        recorder=metricsRecorder, clock=safeMetricClock
                    )
                    metrics.recordSnapshot(status)
                except Exception:
                    _log("error", "Reddit PM metrics write failed operation=dispatch")
    exitCode = RESULT_EXIT_CODES[result.kind]
    if result.quarantinedCount and exitCode in {
            EXIT_ACCEPTED, EXIT_TERMINAL, EXIT_NO_WORK, EXIT_DEFERRED, EXIT_EXPIRED}:
        exitCode = EXIT_QUARANTINED
    _log("info",
        "Reddit PM dispatch finished result=%s deliveryId=%s exitCode=%s "
        "drainCount=%s drainLastResult=%s detail=%s excludedSenders=%s "
        "quarantinedCount=%s firstQuarantinedId=%s",
        result.kind, result.deliveryId, exitCode, result.drainCount,
        result.drainLastKind, result.detail, ",".join(result.excludedSenders),
        result.quarantinedCount, result.firstQuarantinedId,
    )
    output(renderResult(result))
    return exitCode


def statusCommandMain(arguments=None, output=print, storeFactory=None):
    arguments = list(arguments or [])
    if arguments:
        output(renderResult(DispatchResult(
            RESULT_VALIDATION_FAILURE, None, detail="status_accepts_no_arguments"
        )))
        return EXIT_VALIDATION_FAILURE
    try:
        status = queueStatus(storeFactory=storeFactory)
    except Exception:
        output(renderResult(DispatchResult(
            RESULT_ERROR, None, detail="status_failed"
        )))
        return EXIT_ERROR
    output(renderStatus(status))
    return EXIT_ACCEPTED


def requeueCommandMain(arguments=None, output=print, storeFactory=None,
                       actorFactory=None):
    arguments = list(arguments or [])
    if len(arguments) != 1 or not arguments[0].isdigit() or int(arguments[0]) <= 0:
        output(renderResult(DispatchResult(
            RESULT_VALIDATION_FAILURE, None, detail="positive_delivery_id_required"
        )))
        return EXIT_VALIDATION_FAILURE
    result = requeueQuarantined(
        int(arguments[0]), storeFactory=storeFactory, actorFactory=actorFactory
    )
    output(renderResult(result))
    return RESULT_EXIT_CODES[result.kind]


def queueCommandMain(command, arguments=None, output=print):
    if command == "reddit-pm-dispatch":
        return dispatchCommandMain(arguments, output=output)
    if command == "reddit-pm-status":
        return statusCommandMain(arguments, output=output)
    if command == "reddit-pm-requeue":
        return requeueCommandMain(arguments, output=output)
    output(renderResult(DispatchResult(
        RESULT_VALIDATION_FAILURE, None, detail="unknown_queue_command"
    )))
    return EXIT_VALIDATION_FAILURE
