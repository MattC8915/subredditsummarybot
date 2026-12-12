"""Roundup-owned orchestration for preserved synchronous Reddit PM delivery."""

import argparse
import datetime
import logging

from db.reddit_pm_delivery_db_helper import createRedditPmDeliveryStore, LongRoundupBatchFailure
from db.roundup_db_helper import updateRoundupStatus
from roundup import reddit_pm_metrics
from roundup.roundup_message_renderer import renderRoundupBody, renderRoundupLinksMessage, \
    renderRoundupLinksSubject
from util import Const
from util.Const import ConfigTable, DayToPost, RoundupStatus, RoundupTable
from util.logging.log import logMessage


loggerName = __name__
logger = logging.getLogger(loggerName)


def _closeStoreSafely(store, operation):
    try:
        store.close()
    except Exception:
        logger.error("Reddit PM store cleanup failed operation=%s", operation)


class _LazyDbExecute:
    def __getattr__(self, name):
        from db import db_execute
        return getattr(db_execute, name)


dbe = _LazyDbExecute()


class _LazyPostToReddit:
    def __getattr__(self, name):
        from reddit import post_to_reddit as module
        return getattr(module, name)


post_to_reddit = _LazyPostToReddit()


class SentRoundup:
    roundup_id = None
    subreddit = None
    status = None
    frequency = None

    def __init__(self, dbrow):
        roundupId, subreddit, frequency, status = dbrow
        self.roundup_id = roundupId
        self.subreddit = subreddit
        self.status = status
        self.frequency = frequency


def preflightScheduledRecipients(configs, frequency, deliveryDate, failures, producerReport=None):
    """Persist invalid Reddit destinations before matcher loading or generation.

    Email routing is authoritative and untouched; an email-shaped Reddit target
    is a routing mismatch, not permission to send email or report acceptance.
    """
    from reddit_pm_senders import invalidRedditPmRecipientReason
    eligible = []
    for config in configs:
        if config.delivery_method != Const.DeliveryMethod.REDDIT or \
                invalidRedditPmRecipientReason(config.username) is None:
            eligible.append(config)
            continue
        if producerReport is not None:
            producerReport.preflighted += 1
        try:
            result = handoffScheduledRoundup(config, frequency, "", {}, {}, {}, False, [],
                                            deliveryDate=deliveryDate)
            if producerReport is not None:
                producerReport.committed(config, result)
                producerReport.emit("recipient_validation", result["kind"], config.config_id,
                                    reason=result.get("reason"))
        except Exception as error:
            failures.append(error)
            if producerReport is not None:
                producerReport.terminal(config, "recipient_validation_failure", "recipient_validation",
                                        error, [config.username, config.subreddit])
    return eligible


def handoffScheduledRoundup(config, frequency, subject, roundup, matchingPosts, matchingComments, days, storeFactory=None, metricsRecorder=None, metricsClock=None, deliveryDate=None, handoffObservation=None):
    factory = storeFactory or createRedditPmDeliveryStore
    shouldRecord = metricsRecorder is not None or storeFactory is None
    store = None
    try:
        store = factory()

        def bodyFactory(roundupId):
            if handoffObservation is not None:
                handoffObservation['stage'] = 'rendering'
            body = renderRoundupBody(roundup, config, frequency, sorted(days), roundupId=roundupId, subject=subject)
            if handoffObservation is not None:
                handoffObservation['stage'] = 'queue_handoff'
                handoffObservation['excluded'].append(body)
            return body
        result = store.persistScheduledRoundup(config=config, matchingPosts=matchingPosts, matchingComments=matchingComments, recipient=config.username, subject=subject, bodyFactory=bodyFactory, cadence=frequency.value, successRoundupStatus=RoundupStatus.GOOD.value, deliveryDate=deliveryDate)
    except Exception:
        if shouldRecord:
            _recordProducerEvent('producer-handoff-failure', metricsRecorder, metricsClock)
        raise
    finally:
        if store is not None:
            _closeStoreSafely(store, 'producer_handoff')
    if shouldRecord:
        try:
            _recordProducerEvent(reddit_pm_metrics.eventForProducerResult(result), metricsRecorder, metricsClock)
        except Exception:
            logger.error('Reddit PM metrics write failed operation=producer')
    return result


def _recordProducerEvent(identifier, metricsRecorder, metricsClock, value=1):
    try:
        metrics = reddit_pm_metrics.createQueueMetrics(
            recorder=metricsRecorder, clock=metricsClock
        )
        metrics.recordEvent(identifier, value=value)
    except Exception:
        logger.error("Reddit PM metrics write failed operation=producer")


def enqueueLongRoundupLinks(deliveryDate, storeFactory=None, metricsRecorder=None,
                            metricsClock=None):
    factory = storeFactory or createRedditPmDeliveryStore
    shouldRecord = metricsRecorder is not None or storeFactory is None
    store = None
    try:
        store = factory()
        result = store.enqueueReadyLongRoundupBatches(deliveryDate)
    except LongRoundupBatchFailure as error:
        if shouldRecord:
            _recordProducerCounts(error.result, metricsRecorder, metricsClock)
        raise
    except Exception:
        if shouldRecord:
            _recordProducerEvent(
                "producer-handoff-failure", metricsRecorder, metricsClock
            )
        raise
    finally:
        if store is not None:
            _closeStoreSafely(store, "long_roundup_enqueue")
    if shouldRecord:
        _recordProducerCounts(result, metricsRecorder, metricsClock)
    return result


def _recordProducerCounts(result, metricsRecorder, metricsClock):
    try:
        metrics = reddit_pm_metrics.createQueueMetrics(
            recorder=metricsRecorder, clock=metricsClock
        )
        metrics.recordEventCounts({
            "enqueue-created": int(result.get("created", 0)),
            "enqueue-already-active": int(result.get("existing", 0)),
            "producer-sweep-skipped": int(result.get("skipped", 0)),
            "recipient-cooldown": int(result.get("recipient_cooldown", 0)),
            "producer-handoff-failure": int(result.get("failed", 0)),
        })
    except Exception:
        logger.error("Reddit PM metrics write failed operation=producer")


def reconcileLongRoundupCutover(action, deliveryDate, cadence, cutoverId,
                                preCutoverRoundupIds, mailTime=None, storeFactory=None):
    action, deliveryDate, cadence, cutoverId, preCutoverRoundupIds, mailTime = \
        _validateCutoverArguments(
            action, deliveryDate, cadence, cutoverId, preCutoverRoundupIds, mailTime
        )
    factory = storeFactory or createRedditPmDeliveryStore
    store = factory()
    try:
        return store.reconcileLongRoundupCutover(
            action, deliveryDate, cadence, cutoverId, preCutoverRoundupIds, mailTime
        )
    finally:
        _closeStoreSafely(store, "cutover_reconciliation")


def _validateCutoverArguments(action, deliveryDate, cadence, cutoverId,
                              preCutoverRoundupIds, mailTime):
    if action not in {"preview", "execute"}:
        raise ValueError("Cutover action must be preview or execute")
    if isinstance(deliveryDate, str):
        try:
            deliveryDate = datetime.datetime.strptime(deliveryDate, "%Y-%m-%d").date()
        except ValueError as error:
            raise ValueError("Cutover delivery date must use YYYY-MM-DD") from error
    if not isinstance(deliveryDate, datetime.date):
        raise ValueError("Cutover delivery date must use YYYY-MM-DD")
    if cadence not in {"daily", "weekly"}:
        raise ValueError("Cutover cadence must be daily or weekly")
    if isinstance(cutoverId, bool) or not isinstance(cutoverId, int) or cutoverId <= 0:
        raise ValueError("Cutover boundary must be a positive roundup ID")
    if isinstance(mailTime, bool) or not isinstance(mailTime, int) or not 0 <= mailTime <= 25:
        raise ValueError("Cutover mail time must be an integer from 0 through 25")
    if not isinstance(preCutoverRoundupIds, (list, tuple, set)):
        raise ValueError("Pre-cutover allowlist must be a bounded list of roundup IDs")
    if len(preCutoverRoundupIds) > 10000:
        raise ValueError("Pre-cutover allowlist cannot contain more than 10000 IDs")
    ids = []
    for roundupId in preCutoverRoundupIds:
        if isinstance(roundupId, bool) or not isinstance(roundupId, int) or roundupId <= 0:
            raise ValueError("Pre-cutover allowlist IDs must be positive integers")
        if roundupId > cutoverId:
            raise ValueError("Pre-cutover allowlist IDs cannot exceed the cutover boundary")
        ids.append(roundupId)
    return action, deliveryDate, cadence, cutoverId, sorted(set(ids)), mailTime


def cutoverReconciliationMain(arguments=None, output=print):
    parser = argparse.ArgumentParser(prog="reddit-pm-cutover-reconcile")
    parser.add_argument("--action", choices=("preview", "execute"), default="preview")
    parser.add_argument("--delivery-date", required=True)
    parser.add_argument("--cadence", choices=("daily", "weekly"), required=True)
    parser.add_argument("--cutover-id", required=True, type=int)
    parser.add_argument("--mail-time", required=True, type=int)
    parser.add_argument("--pre-cutover-roundup-ids", default="")
    parsed = parser.parse_args(arguments)
    rawIds = parsed.pre_cutover_roundup_ids.strip()
    if rawIds:
        tokens = rawIds.split(",")
        if len(tokens) > 10000:
            parser.error("pre-cutover allowlist is too large")
        try:
            allowlist = [int(token) for token in tokens]
        except ValueError:
            parser.error("pre-cutover allowlist must contain comma-separated numeric IDs")
    else:
        allowlist = []
    try:
        result = reconcileLongRoundupCutover(
            parsed.action, parsed.delivery_date, parsed.cadence, parsed.cutover_id, allowlist,
            parsed.mail_time,
        )
    except Exception:
        logger.error("Reddit PM cutover reconciliation failed")
        output("result=error detail=cutover_reconciliation_failed")
        return 70
    orderedKeys = (
        "created_candidates", "created", "already_active", "finalized",
        "excluded", "ambiguous", "failed", "recipient_cooldown",
    )
    output(" ".join(f"{key}={int(result.get(key, 0))}" for key in orderedKeys))
    return 1 if result.get("failed", 0) else 0


def sendRoundupLinksToUserSynchronously(user):
    logMessage(f"sendRoundupLinksToUser: {user}")
    selectConfigs = (f"select {Const.ConfigTable.ID_COLUMN} "
                     f"from {Const.CONFIG_TABLE} "
                     f"WHERE {ConfigTable.USERNAME_COLUMN} = %s "
                     f"AND ({ConfigTable.DAY_TO_POST_COLUMN} = %s "
                     f"    OR {ConfigTable.DAY_TO_POST_COLUMN} = %s) "
                     f"AND {ConfigTable.ENABLED_COLUMN} =  %s ")
    configData = (user, DayToPost.get_today().value, DayToPost.DAILY.value, True)
    ids = dbe.executeSqlFetchAll(selectConfigs, configData)
    ids = [item[0] for item in ids]
    numConfigs = len(ids)
    if numConfigs == 0:
        logMessage("\tNo configs found")
        return

    selectRoundups = (f"SELECT roundup.{RoundupTable.ID_COLUMN}, "
                      f"roundup.{RoundupTable.SUBREDDIT_COLUMN}, "
                      f"roundup.{RoundupTable.FREQUENCY_COLUMN}, "
                      f"roundup.{RoundupTable.STATUS_COLUMN} "
                      f"FROM {RoundupTable.TABLE_NAME} AS roundup "
                      f"LEFT JOIN {Const.REDDIT_PM_DELIVERY_ROUNDUP_TABLE} AS association "
                      f"ON association.roundup_id = roundup.{RoundupTable.ID_COLUMN} "
                      f"WHERE roundup.{RoundupTable.CONFIG_ID_COLUMN} in %s "
                      f"AND roundup.{RoundupTable.DATE_COLUMN} = %s "
                      f"AND association.roundup_id IS NULL")
    roundupData = (tuple(ids), datetime.date.today())
    roundupsCreated = dbe.executeSqlFetchAll(selectRoundups, roundupData)
    willSend = []
    for row in roundupsCreated:
        readyRoundup = SentRoundup(row)
        if readyRoundup.status is None:
            logMessage(f"\tShould send message for {readyRoundup.subreddit}")
            willSend.append(readyRoundup)

    if len(roundupsCreated) == numConfigs or len(willSend) >= 5:
        logMessage("\tWill send roundup message")
        if willSend:
            message = renderRoundupLinksMessage(willSend)
            subject = renderRoundupLinksSubject(
                len(willSend), datetime.datetime.today()
            )
            post_to_reddit.sendMessageToRedditor(user, subject, message)
            for sent in willSend:
                updateRoundupStatus(sent.roundup_id, RoundupStatus.SUPER_GOOD)
        else:
            logMessage("\tNothing to send for this user")
    else:
        logMessage(
            f"\tSkipping {user}. Num ready: {len(willSend)}, num total: {numConfigs}"
        )
