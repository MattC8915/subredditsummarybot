import datetime
import uuid
from collections import namedtuple
from types import SimpleNamespace

import psycopg2

from db.message_db_helper import logSentMessageWithCursor
from db.roundup_db_helper import insertScheduledRoundupWithCursor, \
    persistRoundupPostAssociationsWithCursor, updateRoundupStatusesWithCursor
from roundup.roundup_message_renderer import renderRoundupLinksMessage, renderRoundupLinksSubject
from reddit_pm_vocabulary import FAILURE_REASONS
from reddit_pm_senders import REDDIT_PM_SENDERS, getEnabledRedditPmSenders, \
    chooseRedditPmRecipientSender, redditPmRecipientKey
from util import Const


DELIVERY_TABLE = Const.REDDIT_PM_DELIVERY_TABLE
ASSOCIATION_TABLE = Const.REDDIT_PM_DELIVERY_ROUNDUP_TABLE
ALLOWED_CADENCES = {"daily", "weekly", "mixed"}
ALLOWED_SUCCESS_STATUSES = {"good", "super_good"}
ALLOWED_FAILURE_KINDS = FAILURE_REASONS
FINALIZATION_OUTCOMES = {
    "accepted", "noexist", "whitelist", "invalid_user", "empty", "recipient_cooldown",
}
DEFAULT_LEASE_SECONDS = Const.REDDIT_PM_DELIVERY_LEASE_SECONDS
DEFAULT_LOCK_TIMEOUT_MS = Const.REDDIT_PM_DELIVERY_LOCK_TIMEOUT_MS
DEFAULT_STATEMENT_TIMEOUT_MS = Const.REDDIT_PM_DELIVERY_STATEMENT_TIMEOUT_MS
DEFAULT_IDLE_TRANSACTION_TIMEOUT_MS = Const.REDDIT_PM_DELIVERY_IDLE_TRANSACTION_TIMEOUT_MS


def roundupSendDeadline(deliveryDate):
    """Calendar arithmetic, not 24 elapsed hours: DST belongs to the next day."""
    return datetime.datetime.combine(
        deliveryDate + datetime.timedelta(days=1), datetime.time(5),
        tzinfo=Const.ZoneInfo("America/New_York"),
    )


class DeliveryPayload(namedtuple("DeliveryPayloadFields", "recipient subject body")):
    __slots__ = ()


class DeliveryConflict(Exception):
    pass


class LongRoundupSelectionConflict(DeliveryConflict):
    pass


class LongRoundupBatchFailure(Exception):
    def __init__(self, result, failures):
        self.result = result
        self.failures = list(failures)
        super().__init__(f"Long-roundup enqueue failed for {len(self.failures)} group(s)")


class StaleDeliveryOwner(Exception):
    pass


class DeliveryCardinalityError(Exception):
    pass


class InvalidDeliveryState(Exception):
    pass


class RedditPmDeliveryStore:
    def __init__(self, connection, leaseSeconds=DEFAULT_LEASE_SECONDS,
                 lockTimeoutMs=DEFAULT_LOCK_TIMEOUT_MS,
                 statementTimeoutMs=DEFAULT_STATEMENT_TIMEOUT_MS,
                 idleTransactionTimeoutMs=DEFAULT_IDLE_TRANSACTION_TIMEOUT_MS):
        self.connection = connection
        self.connection.autocommit = False
        self.leaseSeconds = leaseSeconds
        self.lockTimeoutMs = lockTimeoutMs
        self.statementTimeoutMs = statementTimeoutMs
        self.idleTransactionTimeoutMs = idleTransactionTimeoutMs

    @staticmethod
    def _recipientWithCursor(cursor, recipient):
        key = redditPmRecipientKey(recipient)
        query = ("SELECT recipient_key, sender_key, rejected_senders, cooldown_until, "
                 "COALESCE(cooldown_until > clock_timestamp(), FALSE) "
                 "FROM public.reddit_pm_recipient WHERE recipient_key = %s FOR UPDATE")
        cursor.execute(query, (key,))
        row = cursor.fetchone()
        if row is None:
            sender = chooseRedditPmRecipientSender(getEnabledRedditPmSenders())
            cursor.execute(
                "INSERT INTO public.reddit_pm_recipient (recipient_key, sender_key) "
                "VALUES (%s, %s) ON CONFLICT (recipient_key) DO NOTHING", (key, sender))
            cursor.execute(query, (key,))
            row = cursor.fetchone()
        if row is None:
            raise DeliveryConflict("Recipient assignment disappeared")
        return {"recipientKey": row[0], "senderKey": row[1],
                "rejectedSenders": list(row[2]), "cooldownUntil": row[3],
                "cooldownActive": bool(row[4])}

    @staticmethod
    def _enabledSendersOrNone():
        try:
            return getEnabledRedditPmSenders()
        except ValueError:
            return None

    @classmethod
    def _dispatchRoute(cls, recipientState):
        """Sender for an unlocked claim. Stored routing is never rewritten here.

        A disabled sticky sender must not hold the global FIFO head, so route the
        delivery to an enabled sender the recipient has not rejected. When the
        sender is enabled again, the stored sticky choice applies again.
        """
        sender = recipientState["senderKey"]
        enabled = cls._enabledSendersOrNone()
        if enabled is None or sender in enabled:
            return sender
        rejected = [] if recipientState["cooldownUntil"] is not None else recipientState["rejectedSenders"]
        alternates = [candidate for candidate in enabled if candidate not in rejected]
        return alternates[0] if alternates else sender

    def enqueueDelivery(self, recipient, subject, body, cadence,
                        successRoundupStatus, roundupIds):
        status = self._statusValue(successRoundupStatus)
        ids = self._validateEnqueue(recipient, subject, body, cadence, status, roundupIds)
        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            delivery = self._enqueueDeliveryWithCursor(
                cursor, recipient, subject, body, cadence, status, ids
            )
            self.connection.commit()
            return delivery
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def enqueueReadyLongRoundupBatches(self, deliveryDate):
        discovery = self.connection.cursor()
        try:
            self._begin(discovery)
            discovery.execute(
                "SELECT DISTINCT roundup.username FROM public.roundup AS roundup "
                f"LEFT JOIN {ASSOCIATION_TABLE} AS association "
                "ON association.roundup_id = roundup.id "
                "WHERE roundup.date = %s AND roundup.status IS NULL "
                "AND roundup.delivery_config_id IS NULL "
                "AND association.roundup_id IS NULL "
                "AND roundup.username NOT LIKE %s AND roundup.username NOT LIKE %s "
                "ORDER BY roundup.username",
                (deliveryDate, "%_PREMADEUSERNAME_DEFINITELYUNIQUE", "%@%"),
            )
            recipients = [row[0] for row in discovery.fetchall()]
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        finally:
            discovery.close()

        result = {"created": 0, "existing": 0, "skipped": 0, "failed": 0,
                  "recipient_cooldown": 0}
        failures = []
        for recipient in recipients:
            try:
                outcome = self._enqueueReadyLongRoundupBatch(recipient, deliveryDate)
                result[outcome] += 1
            except Exception as error:
                result["failed"] += 1
                failures.append(error)
        if failures:
            raise LongRoundupBatchFailure(result, failures)
        return result

    def _enqueueReadyLongRoundupBatch(self, recipient, deliveryDate):
        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            scheduledDay = deliveryDate.strftime("%A").lower()
            cursor.execute(
                "SELECT id FROM public.config WHERE username = %s AND enabled = TRUE "
                "AND (day_to_post = %s OR day_to_post = 'daily') ORDER BY id",
                (recipient, scheduledDay),
            )
            configIds = [row[0] for row in cursor.fetchall()]
            if not configIds:
                self.connection.commit()
                return "skipped"

            cursor.execute(
                f"SELECT roundup.id, roundup.subreddit, roundup.frequency, roundup.status "
                "FROM public.roundup AS roundup "
                f"LEFT JOIN {ASSOCIATION_TABLE} AS association "
                "ON association.roundup_id = roundup.id "
                "WHERE roundup.config_id = ANY(%s) AND roundup.date = %s "
                "AND roundup.status IS NULL "
                "AND roundup.delivery_config_id IS NULL "
                "AND association.roundup_id IS NULL ORDER BY roundup.id",
                (configIds, deliveryDate),
            )
            selectedBeforeLock = cursor.fetchall()
            selectedIds = [row[0] for row in selectedBeforeLock]
            if selectedIds:
                cursor.execute(
                    "SELECT id FROM public.roundup WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
                    (selectedIds,),
                )
                if [row[0] for row in cursor.fetchall()] != selectedIds:
                    raise LongRoundupSelectionConflict(
                        "Long-roundup candidates changed before locking"
                    )

            cursor.execute(
                f"SELECT roundup.id, roundup.subreddit, roundup.frequency, roundup.status, "
                "association.roundup_id IS NOT NULL "
                "FROM public.roundup AS roundup "
                f"LEFT JOIN {ASSOCIATION_TABLE} AS association "
                "ON association.roundup_id = roundup.id "
                "WHERE roundup.config_id = ANY(%s) AND roundup.date = %s "
                "AND roundup.delivery_config_id IS NULL ORDER BY roundup.id",
                (configIds, deliveryDate),
            )
            census = cursor.fetchall()
            selectedAfterLock = [
                row[:4] for row in census if row[3] is None and not row[4]
            ]
            if selectedAfterLock != selectedBeforeLock:
                raise LongRoundupSelectionConflict(
                    "Long-roundup selection changed while acquiring ownership"
                )

            ready = [row for row in selectedAfterLock if row[3] is None]
            if ready:
                recipientState = self._recipientWithCursor(cursor, recipient)
                if recipientState["cooldownActive"]:
                    ids = [row[0] for row in ready]
                    if sorted(updateRoundupStatusesWithCursor(cursor, ids, "whitelist")) != ids:
                        raise DeliveryConflict("Cooldown long-roundup status changed")
                    self.connection.commit()
                    return "recipient_cooldown"
            if len(census) != len(configIds) and len(ready) < 5:
                self.connection.commit()
                return "skipped"
            if not ready:
                self.connection.commit()
                return "skipped"

            roundups = [
                SimpleNamespace(
                    roundup_id=row[0], subreddit=row[1], frequency=row[2], status=row[3]
                )
                for row in ready
            ]
            cadenceValues = {row[2] for row in ready}
            cadence = next(iter(cadenceValues)) if len(cadenceValues) == 1 else "mixed"
            subject = renderRoundupLinksSubject(len(roundups), deliveryDate)
            body = renderRoundupLinksMessage(roundups)
            delivery = self._enqueueDeliveryWithCursor(
                cursor, recipient, subject, body, cadence, "super_good",
                [row[0] for row in ready],
            )
            self.connection.commit()
            return delivery.get("kind") or ("existing" if delivery["existing"] else "created")
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def reconcileLongRoundupCutover(self, action, deliveryDate, cadence, cutoverId,
                                    preCutoverRoundupIds, mailTime):
        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            cursor.execute(
                f"SELECT roundup.id, roundup.username, roundup.subreddit, roundup.frequency, "
                "roundup.status::text, roundup.delivery_config_id, association.delivery_id, "
                "config.id, config.username, config.subreddit, config.mail_frequency, "
                "config.mailtime, config.day_to_post, config.enabled, "
                "EXISTS (SELECT 1 FROM public.moderator_config moderator "
                "WHERE moderator.config_id = roundup.config_id), "
                "EXISTS (SELECT 1 FROM public.rruser_config user_config "
                "JOIN public.rruser account ON account.id = user_config.rruser_id "
                "WHERE user_config.config_id = roundup.config_id "
                "AND lower(account.delivery) = 'email') "
                "FROM public.roundup AS roundup "
                f"LEFT JOIN {ASSOCIATION_TABLE} AS association "
                "ON association.roundup_id = roundup.id "
                "LEFT JOIN public.config AS config ON config.id = roundup.config_id "
                "WHERE roundup.date = %s AND roundup.frequency = %s "
                "ORDER BY roundup.id",
                (deliveryDate, cadence),
            )
            rows = cursor.fetchall()
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

        result = {
            "created_candidates": 0,
            "created": 0,
            "recipient_cooldown": 0,
            "already_active": 0,
            "finalized": 0,
            "excluded": 0,
            "ambiguous": 0,
            "failed": 0,
        }
        allowlist = set(preCutoverRoundupIds)
        scopedIds = {row[0] for row in rows}
        result["excluded"] += len(allowlist - scopedIds)
        groups = {}
        censusCounts = {}
        for row in rows:
            roundupId = row[0]
            eligible = self._isReconciliationRowEligible(
                row, deliveryDate, cadence, mailTime
            )
            if row[6] is not None:
                result["already_active"] += 1
                if eligible:
                    censusCounts[row[1]] = censusCounts.get(row[1], 0) + 1
                continue
            if row[4] is not None:
                result["finalized"] += 1
                if eligible:
                    censusCounts[row[1]] = censusCounts.get(row[1], 0) + 1
                continue
            if roundupId <= cutoverId and roundupId not in allowlist:
                result["excluded"] += 1
                continue
            if not eligible:
                result["excluded"] += 1
                continue
            groups.setdefault(row[1], []).append(row)
            censusCounts[row[1]] = censusCounts.get(row[1], 0) + 1

        approvedGroups = []
        for recipient in sorted(groups):
            groupRows = groups[recipient]
            countCursor = self.connection.cursor()
            try:
                self._begin(countCursor)
                countCursor.execute(
                    "SELECT count(*), EXISTS (SELECT 1 FROM public.reddit_pm_recipient "
                    "WHERE recipient_key = %s AND cooldown_until > clock_timestamp()) "
                    "FROM public.config WHERE username = %s "
                    "AND mail_frequency = %s AND mailtime <= %s AND enabled = TRUE "
                    "AND (day_to_post = %s OR day_to_post = 'daily')",
                    (redditPmRecipientKey(recipient), recipient, cadence, mailTime,
                     deliveryDate.strftime("%A").lower()),
                )
                expectedCount, cooldown = countCursor.fetchone()
                self.connection.commit()
            except Exception:
                self.connection.rollback()
                result["failed"] += 1
                continue
            finally:
                countCursor.close()
            incomplete = censusCounts[recipient] != expectedCount and len(groupRows) < 5
            if not cooldown and incomplete:
                result["ambiguous"] += len(groupRows)
                continue
            approvedGroups.append((recipient, groupRows, incomplete))

        result["created_candidates"] = len(approvedGroups)
        if action == "preview":
            return result

        for recipient, groupRows, incomplete in approvedGroups:
            groupCursor = self.connection.cursor()
            try:
                self._begin(groupCursor)
                roundupIds = [row[0] for row in groupRows]
                roundups = [
                    SimpleNamespace(
                        roundup_id=row[0], subreddit=row[2], frequency=row[3], status=row[4]
                    )
                    for row in groupRows
                ]
                cadenceValues = {row[3] for row in groupRows}
                sourceCadence = next(iter(cadenceValues)) if len(cadenceValues) == 1 else "mixed"
                delivery = self._enqueueDeliveryWithCursor(
                    groupCursor,
                    recipient,
                    renderRoundupLinksSubject(len(roundups), deliveryDate),
                    renderRoundupLinksMessage(roundups),
                    sourceCadence,
                    "super_good",
                    roundupIds,
                    cooldownOnly=incomplete,
                )
                self.connection.commit()
                if delivery.get("kind") == "recipient_cooldown":
                    result["recipient_cooldown"] += len(roundupIds)
                elif delivery["existing"]:
                    result["already_active"] += len(roundupIds)
                else:
                    result["created"] += 1
            except Exception:
                self.connection.rollback()
                result["failed"] += 1
            finally:
                groupCursor.close()
        return result

    @staticmethod
    def _isReconciliationRowEligible(row, deliveryDate, cadence, mailTime):
        roundupId, username, subreddit, frequency, status, deliveryConfigId, deliveryId, \
            configId, configUsername, configSubreddit, configFrequency, configMailTime, \
            configDay, configEnabled, moderatorConfig, emailDelivery = row
        if deliveryConfigId is not None or moderatorConfig or emailDelivery:
            return False
        if not username or "@" in username or username.endswith("_PREMADEUSERNAME_DEFINITELYUNIQUE"):
            return False
        if configId is None or not configEnabled or configMailTime > mailTime:
            return False
        if configUsername != username or configSubreddit.lower() != subreddit.lower():
            return False
        if configFrequency != frequency or frequency != cadence:
            return False
        scheduledDay = deliveryDate.strftime("%A").lower()
        return configDay in {"daily", scheduledDay}

    def persistScheduledRoundup(self, config, matchingPosts, matchingComments, recipient,
                                subject, bodyFactory, cadence, successRoundupStatus,
                                deliveryDate=None):
        from reddit_pm_senders import invalidRedditPmRecipientReason
        invalidReason = invalidRedditPmRecipientReason(recipient)
        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            roundupId, inserted = insertScheduledRoundupWithCursor(
                cursor, config, roundupDate=deliveryDate
            )
            if inserted:
                persistRoundupPostAssociationsWithCursor(
                    cursor, matchingPosts if invalidReason is None else {}, roundupId)
                persistRoundupPostAssociationsWithCursor(
                    cursor, matchingComments if invalidReason is None else {}, roundupId)
            activeDelivery = self._activeDeliveryForRoundup(cursor, roundupId)
            if activeDelivery is not None:
                self.connection.commit()
                return {"roundupId": roundupId, "deliveryId": activeDelivery[0],
                        "state": activeDelivery[1], "existing": True,
                        "senderKey": activeDelivery[2], "kind": "enqueued"}
            cursor.execute("SELECT status::text FROM public.roundup WHERE id = %s", (roundupId,))
            roundupStatus = cursor.fetchone()[0]
            if roundupStatus is not None:
                self.connection.commit()
                return {"roundupId": roundupId, "deliveryId": None, "state": None,
                        "existing": True, "kind": "already_finalized", "roundupStatus": roundupStatus}
            if invalidReason is not None:
                if updateRoundupStatusesWithCursor(cursor, [roundupId], "invalid_user") != [roundupId]:
                    raise DeliveryConflict("Invalid recipient roundup status changed")
                self.connection.commit()
                return {"roundupId": roundupId, "deliveryId": None, "state": None,
                        "existing": not inserted, "kind": "invalid_user", "reason": invalidReason}
            recipientState = self._recipientWithCursor(cursor, recipient)
            if recipientState["cooldownActive"]:
                if updateRoundupStatusesWithCursor(cursor, [roundupId], "whitelist") != [roundupId]:
                    raise DeliveryConflict("Cooldown roundup status changed")
                self.connection.commit()
                return {"roundupId": roundupId, "deliveryId": None, "state": None,
                        "existing": not inserted, "kind": "recipient_cooldown",
                        "senderKey": recipientState["senderKey"]}
            body = bodyFactory(roundupId)
            if body is None:
                logSentMessageWithCursor(cursor, recipient, "empty " + subject)
                updatedIds = updateRoundupStatusesWithCursor(cursor, [roundupId], "empty")
                if updatedIds != [roundupId]:
                    raise DeliveryConflict("Empty roundup status changed concurrently")
                self.connection.commit()
                return {"roundupId": roundupId, "deliveryId": None, "state": None,
                        "existing": not inserted, "kind": "empty"}
            if len(body) > Const.REDDIT_CHARACTER_LIMIT:
                if not inserted:
                    self._requireNoActiveAssociation(cursor, roundupId)
                self.connection.commit()
                return {"roundupId": roundupId, "deliveryId": None, "state": None,
                        "existing": not inserted, "kind": "long_waiting"}

            status = self._statusValue(successRoundupStatus)
            ids = self._validateEnqueue(
                recipient, subject, body, cadence, status, [roundupId]
            )
            delivery = self._enqueueDeliveryWithCursor(
                cursor, recipient, subject, body, cadence, status, ids,
                requireExisting=not inserted,
            )
            self.connection.commit()
            return {"roundupId": roundupId, "deliveryId": delivery["id"],
                    "state": delivery["state"], "existing": delivery["existing"],
                    "senderKey": delivery["senderKey"],
                    "kind": delivery.get("kind", "enqueued")}
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def _enqueueDeliveryWithCursor(self, cursor, recipient, subject, body, cadence, status,
                                   ids, requireExisting=False, cooldownOnly=False):
        cursor.execute(
            "SELECT roundup.id, roundup.status "
            "FROM public.roundup AS roundup "
            "WHERE roundup.id = ANY(%s) "
            "ORDER BY roundup.id FOR UPDATE",
            (ids,),
        )
        rows = cursor.fetchall()
        if [row[0] for row in rows] != ids:
            raise DeliveryConflict("Requested roundups do not exist")
        if any(row[1] is not None for row in rows):
            raise DeliveryConflict("Requested roundups are already finalized")
        cursor.execute(
            f"SELECT roundup_id, delivery_id FROM {ASSOCIATION_TABLE} "
            "WHERE roundup_id = ANY(%s) ORDER BY roundup_id",
            (ids,),
        )
        activeAssociations = dict(cursor.fetchall())
        activeDeliveryIds = set(activeAssociations.values())
        if activeDeliveryIds:
            if len(activeDeliveryIds) != 1 or set(activeAssociations) != set(ids):
                raise DeliveryConflict("Requested roundups have partial or split active ownership")
            deliveryId = next(iter(activeDeliveryIds))
            cursor.execute(
                f"SELECT id, recipient, subject, body, cadence, "
                f"success_roundup_status::text, expected_roundup_count, state, sender_key "
                f"FROM {DELIVERY_TABLE} "
                "WHERE id = %s FOR UPDATE",
                (deliveryId,),
            )
            deliveryRow = cursor.fetchone()
            if deliveryRow is None:
                raise DeliveryConflict("Active delivery was finalized concurrently")
            cursor.execute(
                f"SELECT roundup_id FROM {ASSOCIATION_TABLE} "
                "WHERE delivery_id = %s ORDER BY roundup_id FOR UPDATE",
                (deliveryId,),
            )
            associatedIds = [row[0] for row in cursor.fetchall()]
            expectedPayload = (
                deliveryId, recipient, subject, body, cadence, status, len(ids)
            )
            if tuple(deliveryRow[:7]) != expectedPayload or associatedIds != ids:
                raise DeliveryConflict("Active delivery payload or batch does not match")
            return {"id": deliveryId, "state": deliveryRow[7], "existing": True,
                    "senderKey": deliveryRow[8]}
        if requireExisting:
            raise DeliveryConflict("Existing roundup has no active delivery association")

        recipientState = self._recipientWithCursor(cursor, recipient)
        senderKey = recipientState["senderKey"]
        if recipientState["cooldownActive"]:
            updatedIds = updateRoundupStatusesWithCursor(cursor, ids, "whitelist")
            if sorted(updatedIds) != ids:
                raise DeliveryConflict("Cooldown roundup status changed concurrently")
            return {"id": None, "state": None, "existing": False,
                    "senderKey": senderKey, "kind": "recipient_cooldown"}
        if cooldownOnly:
            raise DeliveryConflict("Cooldown elapsed before incomplete batch suppression")
        cursor.execute(
            f"INSERT INTO {DELIVERY_TABLE} "
            "(recipient, subject, body, cadence, success_roundup_status, "
            "expected_roundup_count, sender_key, sender_locked, fallback_safe) "
            "VALUES (%s, %s, %s, %s, %s::roundup_status, %s, %s, FALSE, TRUE) "
            "RETURNING id, state",
            (recipient, subject, body, cadence, status, len(ids), senderKey),
        )
        deliveryId, state = cursor.fetchone()
        cursor.execute(
            f"INSERT INTO {ASSOCIATION_TABLE} (delivery_id, roundup_id) "
            "SELECT %s, requested.roundup_id "
            "FROM unnest(%s::bigint[]) AS requested(roundup_id)",
            (deliveryId, ids),
        )
        return {"id": deliveryId, "state": state, "existing": False,
                "senderKey": senderKey}

    @staticmethod
    def _activeDeliveryForRoundup(cursor, roundupId):
        cursor.execute(
            f"SELECT delivery.id, delivery.state, delivery.sender_key FROM {ASSOCIATION_TABLE} association "
            f"JOIN {DELIVERY_TABLE} delivery ON delivery.id = association.delivery_id "
            "WHERE association.roundup_id = %s FOR UPDATE OF delivery",
            (roundupId,),
        )
        return cursor.fetchone()

    @staticmethod
    def _requireNoActiveAssociation(cursor, roundupId):
        cursor.execute(
            f"SELECT delivery_id FROM {ASSOCIATION_TABLE} WHERE roundup_id = %s",
            (roundupId,),
        )
        if cursor.fetchone() is not None:
            raise DeliveryConflict("Long roundup is already actively associated")

    @staticmethod
    def _deadlineWithCursor(cursor, deliveryId, expectedCount):
        cursor.execute(
            "SELECT array_agg(roundup.date), clock_timestamp() "
            f"FROM {ASSOCIATION_TABLE} association "
            "JOIN public.roundup roundup ON roundup.id = association.roundup_id "
            "WHERE association.delivery_id = %s",
            (deliveryId,),
        )
        dates, now = cursor.fetchone()
        if not dates or len(dates) != int(expectedCount) or any(
                type(day) is not datetime.date for day in dates):
            raise DeliveryCardinalityError("Delivery requires original dates for every roundup")
        return roundupSendDeadline(min(dates)), now

    @staticmethod
    def _pastDeadline(cursor, deliveryId, expectedCount):
        deadline, now = RedditPmDeliveryStore._deadlineWithCursor(cursor, deliveryId, expectedCount)
        return now >= deadline

    @staticmethod
    def _expireWithCursor(cursor, deliveryId, ownerToken=None):
        fence = ("state = 'claimed' AND owner_token = %s::uuid "
                 "AND claim_expires_at > clock_timestamp()") if ownerToken is not None else (
                     "state IN ('pending', 'retryable', 'claimed') "
                     "AND (owner_token IS NULL OR claim_expires_at <= clock_timestamp())")
        data = (deliveryId, ownerToken) if ownerToken is not None else (deliveryId,)
        cursor.execute(
            f"UPDATE {DELIVERY_TABLE} SET state = 'expired', "
            "owner_token = NULL, claim_expires_at = NULL "
            f"WHERE id = %s AND {fence} RETURNING id",
            data,
        )
        if cursor.fetchone() is None:
            raise StaleDeliveryOwner("Delivery expiry fence is stale")

    def recordNoSend(self, deliveryId, ownerToken, senderKey, fallbackSafe):
        """Persist confirmed no-send knowledge, NOT permission for another send.

        fallbackSafe must combine the pre-HTTP gate value with transport proof
        that no intervening request was uncertain. A later clean response alone
        cannot turn an earlier FALSE into TRUE. Deadlines do not discard responses.
        """
        if senderKey not in REDDIT_PM_SENDERS or type(fallbackSafe) is not bool:
            raise ValueError("Invalid no-send result")
        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            cursor.execute(
                f"UPDATE {DELIVERY_TABLE} SET fallback_safe = %s "
                "WHERE id = %s AND state = 'claimed' AND owner_token = %s::uuid "
                "AND claim_expires_at > clock_timestamp() AND sender_key = %s "
                "AND sender_locked = TRUE RETURNING id",
                (fallbackSafe, deliveryId, ownerToken, senderKey),
            )
            if cursor.fetchone() is None:
                raise StaleDeliveryOwner("Delivery no-send fence is stale")
            self.connection.commit()
            return fallbackSafe
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def recordWhitelistRejection(self, deliveryId, ownerToken, senderKey, fallbackSafe):
        """Exact clean whitelist result only. Commit routing and delivery together.

        fallbackSafe has the same transport-proof contract as recordNoSend.
        A committed alternate is NOT send authorization: re-enter the HTTP gate.
        Exceptions, including unknown commit, require stopping all provider I/O.
        """
        if senderKey not in REDDIT_PM_SENDERS or type(fallbackSafe) is not bool:
            raise ValueError("Invalid whitelist result")
        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            cursor.execute(
                "SELECT state, owner_token::text, claim_expires_at > clock_timestamp(), "
                f"recipient, sender_key, sender_locked FROM {DELIVERY_TABLE} "
                "WHERE id = %s FOR UPDATE", (deliveryId,))
            row = cursor.fetchone()
            if row is None or row[0] != "claimed" or row[1] != str(ownerToken) or not row[2]:
                raise StaleDeliveryOwner("Delivery whitelist fence is stale")
            if row[4] != senderKey or not row[5]:
                raise InvalidDeliveryState("Whitelist result does not match composed sender")
            recipient = self._recipientWithCursor(cursor, row[3])
            rejected = set(recipient["rejectedSenders"]) | {senderKey}
            selected = recipient["senderKey"]
            remaining = [sender for sender in REDDIT_PM_SENDERS if sender not in rejected]
            if selected == senderKey and remaining:
                selected = remaining[0]
            cursor.execute(
                "UPDATE public.reddit_pm_recipient SET sender_key = %s, rejected_senders = %s, "
                "cooldown_until = CASE WHEN %s THEN COALESCE(cooldown_until, "
                "clock_timestamp() + INTERVAL '336 hours') ELSE cooldown_until END "
                "WHERE recipient_key = %s RETURNING cooldown_until",
                (selected, [sender for sender in REDDIT_PM_SENDERS if sender in rejected],
                 not remaining, recipient["recipientKey"]),
            )
            cooldownUntil = cursor.fetchone()[0]
            enabled = self._enabledSendersOrNone() or ()
            switch = (fallbackSafe and bool(remaining) and selected != senderKey
                      and selected in enabled and not recipient["cooldownActive"])
            state = "claimed" if switch else "finalizing"
            outcome = None if switch else "whitelist"
            target = selected if switch else senderKey
            cursor.execute("SELECT set_config('summarybot.whitelist_delivery', %s, true)",
                           (f"{deliveryId}:{ownerToken}:{senderKey}",))
            cursor.execute(
                f"UPDATE {DELIVERY_TABLE} SET sender_key = %s, fallback_safe = %s, "
                "state = %s, finalization_outcome = %s, "
                "last_failure_kind = 'whitelist', last_failure_at = clock_timestamp() "
                "WHERE id = %s AND state = 'claimed' AND owner_token = %s::uuid "
                "AND claim_expires_at > clock_timestamp() AND sender_key = %s RETURNING id",
                (target, fallbackSafe, state, outcome, deliveryId, ownerToken, senderKey),
            )
            if cursor.fetchone() is None:
                raise StaleDeliveryOwner("Delivery whitelist fence expired")
            self.connection.commit()
            return {"senderKey": target, "state": state, "fallbackSafe": fallbackSafe,
                    "finalizationOutcome": outcome, "cooldownUntil": cooldownUntil}
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def pinSenderForCompose(self, deliveryId, ownerToken, senderKey, expire=True):
        """HTTP gate: return previous fallbackSafe after committing FALSE and pin.

        Invoke after auth/backoff immediately before EVERY compose request. False
        forbids I/O; expire=False preserves a prior uncertain send at its deadline.
        Any exception (including unknown commit) forbids I/O and stops the worker.
        """
        if senderKey not in REDDIT_PM_SENDERS:
            raise ValueError("Unsupported Reddit PM sender")
        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            cursor.execute(
                "SELECT state, owner_token::text, claim_expires_at > clock_timestamp(), "
                f"expected_roundup_count, sender_key, sender_locked, fallback_safe FROM {DELIVERY_TABLE} "
                "WHERE id = %s FOR UPDATE",
                (deliveryId,),
            )
            row = cursor.fetchone()
            if row is None or row[0] != "claimed" or row[1] != str(ownerToken) or not row[2]:
                raise StaleDeliveryOwner("Delivery owner fence is stale or expired")
            deadline, now = self._deadlineWithCursor(cursor, deliveryId, row[3])
            if now >= deadline:
                if expire:
                    self._expireWithCursor(cursor, deliveryId, ownerToken)
                self.connection.commit()
                return False
            cursor.execute(
                f"UPDATE {DELIVERY_TABLE} SET sender_locked = TRUE, fallback_safe = FALSE "
                "WHERE id = %s AND state = 'claimed' AND owner_token = %s::uuid "
                "AND claim_expires_at > clock_timestamp() AND sender_key = %s "
                "AND clock_timestamp() < %s RETURNING id",
                (deliveryId, ownerToken, senderKey, deadline),
            )
            if cursor.fetchone() is None:
                raise StaleDeliveryOwner("Delivery compose pin fence or deadline is stale")
            self.connection.commit()
            return {"fallbackSafe": bool(row[6])}
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def prepareAttempt(self, deliveryId, ownerToken, expire=True):
        """Pre-adapter eligibility only; no sender pin or permission for HTTP I/O."""
        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            cursor.execute(
                "SELECT state, owner_token::text, claim_expires_at > clock_timestamp(), "
                f"expected_roundup_count FROM {DELIVERY_TABLE} WHERE id = %s FOR UPDATE",
                (deliveryId,),
            )
            row = cursor.fetchone()
            if row is None or row[0] != "claimed" or row[1] != str(ownerToken) or not row[2]:
                raise StaleDeliveryOwner("Delivery owner fence is stale or expired")
            expired = self._pastDeadline(cursor, deliveryId, row[3])
            if expired and expire:
                self._expireWithCursor(cursor, deliveryId, ownerToken)
            self.connection.commit()
            return not expired
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def claimHead(self):
        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            cursor.execute(
                f"SELECT delivery.id, delivery.recipient, delivery.subject, delivery.body, "
                "delivery.cadence, delivery.success_roundup_status::text, delivery.state, "
                "delivery.attempt_count, delivery.rate_limit_count, "
                "(delivery.state IN ('claimed', 'finalizing') "
                "AND delivery.claim_expires_at > clock_timestamp()) AS live_claim, "
                "(delivery.state <> 'finalizing' "
                "AND delivery.next_attempt_at > clock_timestamp()) AS future_attempt, "
                "delivery.expected_roundup_count, "
                f"(SELECT count(*) FROM {ASSOCIATION_TABLE} association "
                "WHERE association.delivery_id = delivery.id) AS association_count, "
                "(delivery.state = 'claimed' "
                "AND delivery.claim_expires_at <= clock_timestamp()) AS expired_claim, "
                "(delivery.state = 'finalizing' "
                "AND delivery.claim_expires_at <= clock_timestamp()) AS expired_finalizing, "
                "delivery.finalization_outcome "
                f"FROM {DELIVERY_TABLE} delivery WHERE delivery.state <> 'quarantined' AND delivery.state <> 'expired' "
                "ORDER BY delivery.enqueued_at, delivery.id LIMIT 1 FOR UPDATE"
            )
            head = cursor.fetchone()
            if head is None or head[9]:
                self.connection.commit()
                return None
            if int(head[11]) != int(head[12]):
                raise DeliveryCardinalityError("Delivery association count changed")
            if head[6] != "finalizing" and self._pastDeadline(cursor, head[0], head[11]):
                self._expireWithCursor(cursor, head[0])
                self.connection.commit()
                return {"id": head[0], "state": "expired"}
            recipientState = None
            terminalOutcome = None
            if head[6] != "finalizing":
                try:
                    redditPmRecipientKey(head[1])
                except ValueError:
                    terminalOutcome = "invalid_user"
                else:
                    recipientState = self._recipientWithCursor(cursor, head[1])
                    if recipientState["cooldownActive"]:
                        terminalOutcome = "recipient_cooldown"
                    elif recipientState["cooldownUntil"] is not None:
                        cursor.execute(
                            "UPDATE public.reddit_pm_recipient SET rejected_senders = '{}', "
                            "cooldown_until = NULL WHERE recipient_key = %s "
                            "AND cooldown_until <= clock_timestamp()",
                            (recipientState["recipientKey"],))
            if head[10] and terminalOutcome is None:
                self.connection.commit()
                return None
            route = recipientState["senderKey"] if recipientState else None
            if recipientState is not None and terminalOutcome is None:
                route = self._dispatchRoute(recipientState)
            ownerToken = str(uuid.uuid4())
            cursor.execute(
                f"UPDATE {DELIVERY_TABLE} SET "
                "state = CASE WHEN state = 'finalizing' OR %s THEN 'finalizing' ELSE 'claimed' END, "
                "finalization_outcome = COALESCE(%s, finalization_outcome), "
                "sender_key = CASE WHEN state <> 'finalizing' AND NOT sender_locked "
                "THEN COALESCE(%s, sender_key) ELSE sender_key END, "
                "owner_token = %s::uuid, "
                "claim_expires_at = clock_timestamp() + (%s * INTERVAL '1 second') "
                "WHERE id = %s RETURNING id, recipient, subject, body, cadence, "
                "success_roundup_status::text, state, attempt_count, rate_limit_count, "
                "owner_token::text, claim_expires_at, finalization_outcome, sender_key, sender_locked, fallback_safe",
                (terminalOutcome is not None, terminalOutcome, route,
                 ownerToken, self.leaseSeconds, head[0]),
            )
            claimed = cursor.fetchone()
            if claimed is None:
                raise DeliveryConflict("Queue head disappeared during claim")
            self.connection.commit()
            return self._claimedDelivery(
                claimed,
                expectedAssociationCount=head[11],
                tookOverExpiredClaim=bool(head[13]),
            )
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def getQueueStatus(self):
        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            cursor.execute(
                f"SELECT count(*) FILTER (WHERE state <> 'quarantined' AND state <> 'expired'), "
                "count(*) FILTER (WHERE state = 'quarantined'), "
                "COALESCE(floor(extract(epoch FROM clock_timestamp() - "
                "min(enqueued_at) FILTER (WHERE state <> 'quarantined' AND state <> 'expired'))), 0)::bigint, "
                "count(*) FILTER (WHERE state = 'expired') "
                f"FROM {DELIVERY_TABLE}"
            )
            activeCount, quarantinedCount, oldestActiveAgeSeconds, expiredCount = cursor.fetchone()
            cursor.execute(
                f"SELECT id, state, attempt_count, rate_limit_count, next_attempt_at, "
                "claim_expires_at, last_failure_kind, "
                "(state IN ('claimed', 'finalizing') "
                "AND claim_expires_at > clock_timestamp()), "
                "(state <> 'finalizing' AND next_attempt_at > clock_timestamp()) "
                f"FROM {DELIVERY_TABLE} WHERE state <> 'quarantined' AND state <> 'expired' "
                "ORDER BY enqueued_at, id LIMIT 1"
            )
            row = cursor.fetchone()
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()
        head = None
        if row is not None:
            if row[1] == "finalizing":
                condition = "finalizing" if row[7] else "finalize_recoverable"
            elif row[7]:
                condition = "claimed"
            elif row[8]:
                condition = "deferred"
            elif row[1] == "claimed":
                condition = "recoverable"
            else:
                condition = "pending"
            head = {
                "id": row[0],
                "state": row[1],
                "attemptCount": row[2],
                "rateLimitCount": row[3],
                "nextAttemptAt": row[4],
                "claimExpiresAt": row[5],
                "lastFailureKind": row[6],
                "condition": condition,
            }
        return {
            "activeCount": int(activeCount),
            "quarantinedCount": int(quarantinedCount),
            "expiredCount": int(expiredCount),
            "oldestActiveAgeSeconds": max(0, int(oldestActiveAgeSeconds)),
            "head": head,
        }

    def requeueDelivery(self, deliveryId):
        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            cursor.execute(
                f"SELECT state, owner_token, claim_expires_at FROM {DELIVERY_TABLE} "
                "WHERE id = %s FOR UPDATE",
                (deliveryId,),
            )
            row = cursor.fetchone()
            if row is None or row[0] != "quarantined" or row[1] is not None or row[2] is not None:
                raise InvalidDeliveryState("Only an unclaimed quarantined delivery can be requeued")
            cursor.execute(
                f"UPDATE {DELIVERY_TABLE} SET state = 'pending', next_attempt_at = clock_timestamp(), "
                "attempt_count = 0, rate_limit_count = 0, "
                "owner_token = NULL, claim_expires_at = NULL, "
                "last_failure_kind = NULL, last_failure_at = NULL, quarantined_at = NULL "
                "WHERE id = %s AND state = 'quarantined' AND owner_token IS NULL "
                "AND claim_expires_at IS NULL RETURNING id, state, attempt_count",
                (deliveryId,),
            )
            updated = cursor.fetchone()
            if updated is None:
                raise InvalidDeliveryState("Quarantined delivery changed during requeue")
            self.connection.commit()
            return {"id": updated[0], "state": updated[1], "attemptCount": updated[2]}
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def finalizeDelivery(self, deliveryId, ownerToken, outcome, expectedRoundupCount):
        return self._finalizeDelivery(
            deliveryId, ownerToken, outcome, expectedRoundupCount,
            missingIsCommitted=False,
        )

    def recoverFinalization(self, deliveryId, ownerToken, outcome, expectedRoundupCount):
        result = self._finalizeDelivery(
            deliveryId, ownerToken, outcome, expectedRoundupCount,
            missingIsCommitted=True,
        )
        result["committed"] = True
        return result

    def markFinalizing(self, deliveryId, ownerToken, outcome):
        outcome = self._finalizationOutcome(outcome)
        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            cursor.execute(
                f"UPDATE {DELIVERY_TABLE} SET state = 'finalizing', "
                "finalization_outcome = %s "
                "WHERE id = %s AND state = 'claimed' "
                "AND owner_token = %s::uuid "
                "AND claim_expires_at > clock_timestamp() "
                "RETURNING id, state, finalization_outcome, claim_expires_at, "
                "attempt_count, rate_limit_count",
                (outcome, deliveryId, ownerToken),
            )
            row = cursor.fetchone()
            if row is None:
                raise StaleDeliveryOwner("Delivery owner fence is stale or expired")
            self.connection.commit()
            return {
                "id": row[0],
                "state": row[1],
                "finalizationOutcome": row[2],
                "claimExpiresAt": row[3],
                "attemptCount": row[4],
                "rateLimitCount": row[5],
            }
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def recoverFinalizingMarker(self, deliveryId, ownerToken, outcome):
        outcome = self._finalizationOutcome(outcome)
        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            cursor.execute(
                f"SELECT state, owner_token::text, "
                "claim_expires_at > clock_timestamp(), finalization_outcome, "
                "claim_expires_at, attempt_count, rate_limit_count "
                f"FROM {DELIVERY_TABLE} WHERE id = %s FOR UPDATE",
                (deliveryId,),
            )
            row = cursor.fetchone()
            if row is None:
                raise StaleDeliveryOwner("Delivery owner fence is stale or expired")
            state, actualOwner, leaseLive, persistedOutcome, claimExpiresAt, \
                attemptCount, rateLimitCount = row
            if state == "finalizing":
                if persistedOutcome != outcome:
                    raise InvalidDeliveryState("Persisted finalization outcome does not match")
                self.connection.commit()
                return {
                    "id": deliveryId,
                    "state": state,
                    "finalizationOutcome": persistedOutcome,
                    "ownerToken": actualOwner,
                    "claimExpiresAt": claimExpiresAt,
                    "attemptCount": attemptCount,
                    "rateLimitCount": rateLimitCount,
                }
            if state != "claimed" or actualOwner != str(ownerToken) or not leaseLive:
                raise StaleDeliveryOwner("Delivery owner fence is stale or expired")
            cursor.execute(
                f"UPDATE {DELIVERY_TABLE} SET state = 'finalizing', "
                "finalization_outcome = %s "
                "WHERE id = %s AND state = 'claimed' "
                "AND owner_token = %s::uuid "
                "AND claim_expires_at > clock_timestamp() "
                "RETURNING id, state, finalization_outcome, claim_expires_at, "
                "attempt_count, rate_limit_count",
                (outcome, deliveryId, ownerToken),
            )
            updated = cursor.fetchone()
            if updated is None:
                raise StaleDeliveryOwner("Delivery owner fence is stale or expired")
            self.connection.commit()
            return {
                "id": updated[0],
                "state": updated[1],
                "finalizationOutcome": updated[2],
                "ownerToken": str(ownerToken),
                "claimExpiresAt": updated[3],
                "attemptCount": updated[4],
                "rateLimitCount": updated[5],
            }
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def _finalizeDelivery(self, deliveryId, ownerToken, outcome, expectedRoundupCount,
                          missingIsCommitted):
        outcome = self._finalizationOutcome(outcome)
        terminal = {
            "noexist": ("noexist", "noexist "),
            "whitelist": ("whitelist", "whitelist "),
            "invalid_user": ("invalid_user", "invalid "),
            "empty": ("empty", "empty "),
        }
        expectedRoundupCount = int(expectedRoundupCount)
        if expectedRoundupCount <= 0:
            raise DeliveryCardinalityError("Finalization requires at least one roundup")

        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            cursor.execute(
                f"SELECT roundup_id FROM {ASSOCIATION_TABLE} "
                "WHERE delivery_id = %s ORDER BY roundup_id",
                (deliveryId,),
            )
            discoveredRoundupIds = [row[0] for row in cursor.fetchall()]

            cursor.execute(
                "SELECT id, status::text FROM public.roundup WHERE id = ANY(%s) "
                "ORDER BY id FOR UPDATE",
                (discoveredRoundupIds,),
            )
            roundupRows = cursor.fetchall()

            cursor.execute(
                f"SELECT id, recipient, subject, success_roundup_status::text, "
                "expected_roundup_count, state, owner_token::text, "
                "claim_expires_at > clock_timestamp(), finalization_outcome "
                f"FROM {DELIVERY_TABLE} WHERE id = %s FOR UPDATE",
                (deliveryId,),
            )
            delivery = cursor.fetchone()
            if delivery is None:
                if not missingIsCommitted:
                    raise StaleDeliveryOwner("Delivery owner fence is stale or expired")
                self.connection.commit()
                return {"deliveryId": deliveryId,
                        "roundupCount": expectedRoundupCount,
                        "drainDurationSeconds": None}
            if delivery[5] != "finalizing" or delivery[6] != str(ownerToken) or not delivery[7]:
                raise StaleDeliveryOwner("Delivery owner fence is stale or expired")
            if delivery[8] != outcome:
                raise InvalidDeliveryState("Persisted finalization outcome does not match")
            if len(discoveredRoundupIds) != expectedRoundupCount:
                raise DeliveryCardinalityError("Delivery association count changed")
            if int(delivery[4]) != expectedRoundupCount:
                raise DeliveryCardinalityError("Delivery expected roundup count changed")

            cursor.execute(
                f"SELECT roundup_id FROM {ASSOCIATION_TABLE} "
                "WHERE delivery_id = %s ORDER BY roundup_id FOR UPDATE",
                (deliveryId,),
            )
            roundupIds = [row[0] for row in cursor.fetchall()]
            if roundupIds != discoveredRoundupIds:
                raise DeliveryCardinalityError("Delivery association count changed")
            if delivery[3] == "good" and len(roundupIds) != 1:
                raise DeliveryCardinalityError("A good delivery must finalize one roundup")
            if delivery[3] == "super_good" and not roundupIds:
                raise DeliveryCardinalityError("A super-good delivery requires roundups")
            if [row[0] for row in roundupRows] != roundupIds or \
                    any(row[1] is not None for row in roundupRows):
                raise DeliveryConflict("Associated roundups are missing or already finalized")

            if outcome == "accepted":
                status = delivery[3]
                markerSubject = delivery[2]
            elif outcome == "recipient_cooldown":
                status, markerSubject = "whitelist", None
            else:
                status, prefix = terminal[outcome]
                markerSubject = prefix + delivery[2]

            if markerSubject is not None:
                logSentMessageWithCursor(cursor, delivery[1], markerSubject)
            updatedIds = updateRoundupStatusesWithCursor(cursor, roundupIds, status)
            if sorted(updatedIds) != roundupIds:
                raise DeliveryCardinalityError("Roundup status update count changed")
            cursor.execute(
                f"DELETE FROM {DELIVERY_TABLE} WHERE id = %s AND state = 'finalizing' "
                "AND owner_token = %s::uuid "
                "AND finalization_outcome = %s "
                "AND claim_expires_at > clock_timestamp() "
                "RETURNING id, GREATEST(0, FLOOR(EXTRACT(EPOCH FROM "
                "(clock_timestamp() - enqueued_at))))::bigint",
                (deliveryId, ownerToken, outcome),
            )
            deleted = cursor.fetchone()
            if deleted is None:
                raise StaleDeliveryOwner("Delivery lease expired during finalization")
            self.connection.commit()
            return {"deliveryId": deliveryId, "roundupCount": len(roundupIds),
                    "status": status, "markerSubject": markerSubject,
                    "drainDurationSeconds": int(deleted[1])}
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def recordFailure(self, deliveryId, ownerToken, failureKind):
        return self._fencedTransition(
            "attempt_count = attempt_count + 1, "
            "state = CASE WHEN attempt_count + 1 >= 3 THEN 'quarantined' "
            "ELSE 'retryable' END, "
            "next_attempt_at = CASE WHEN attempt_count + 1 = 1 "
            "THEN clock_timestamp() + INTERVAL '1 minute' "
            "WHEN attempt_count + 1 = 2 "
            "THEN clock_timestamp() + INTERVAL '5 minutes' "
            "ELSE clock_timestamp() END, "
            "owner_token = NULL, claim_expires_at = NULL, "
            "last_failure_kind = %s, last_failure_at = clock_timestamp(), "
            "quarantined_at = CASE WHEN attempt_count + 1 >= 3 "
            "THEN clock_timestamp() ELSE NULL END",
            (self._sanitizeFailureKind(failureKind),),
            deliveryId,
            ownerToken,
        )

    def quarantinePayloadRejection(self, deliveryId, ownerToken):
        """Exhaust the retry budget after one definitive text rejection.

        The existing CHECK requires attempt_count=3 for quarantine. This is
        budget exhaustion, not evidence of three sends. Retain the payload,
        associations, sender pin and deadline for operator review.
        """
        return self._fencedTransition(
            "state = 'quarantined', attempt_count = 3, "
            "owner_token = NULL, claim_expires_at = NULL, "
            "last_failure_kind = 'reddit_api_error', last_failure_at = clock_timestamp(), "
            "quarantined_at = clock_timestamp()",
            (), deliveryId, ownerToken,
        )

    def expireUnavailableSender(self, deliveryId, ownerToken):
        """Expire a live claim whose sender is disabled, without provider I/O.

        The claim could not be routed to an enabled sender: it is pinned to the
        disabled one, or the recipient rejected every enabled sender. Holding it
        would block the global FIFO head until its deadline. Expiry keeps the
        associations as tombstones, exactly as deadline expiry does.
        """
        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            self._expireWithCursor(cursor, deliveryId, ownerToken)
            self.connection.commit()
            return {"id": deliveryId, "state": "expired"}
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def deferRateLimit(self, deliveryId, ownerToken, delaySeconds, failureKind):
        from reddit_pm_retry import redditPmRetryDelay
        delaySeconds = redditPmRetryDelay(delaySeconds)
        return self._fencedTransition(
            "rate_limit_count = rate_limit_count + 1, state = 'retryable', "
            "next_attempt_at = clock_timestamp() + (%s * INTERVAL '1 second'), "
            "owner_token = NULL, claim_expires_at = NULL, "
            "last_failure_kind = %s, last_failure_at = clock_timestamp(), "
            "quarantined_at = NULL",
            (delaySeconds, self._sanitizeFailureKind(failureKind)),
            deliveryId,
            ownerToken,
        )

    def _fencedTransition(self, assignments, assignmentData, deliveryId, ownerToken):
        cursor = self.connection.cursor()
        try:
            self._begin(cursor)
            cursor.execute(
                f"UPDATE {DELIVERY_TABLE} SET {assignments} "
                "WHERE id = %s AND state = 'claimed' "
                "AND owner_token = %s::uuid "
                "AND claim_expires_at > clock_timestamp() "
                "RETURNING id, state, attempt_count, rate_limit_count",
                tuple(assignmentData) + (deliveryId, ownerToken),
            )
            row = cursor.fetchone()
            if row is None:
                raise StaleDeliveryOwner("Delivery owner fence is stale or expired")
            self.connection.commit()
            return {"id": row[0], "state": row[1], "attemptCount": row[2],
                    "rateLimitCount": row[3]}
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def close(self):
        errors = []
        try:
            self.connection.rollback()
        except Exception as error:
            errors.append(error)
        try:
            self.connection.close()
        except Exception as error:
            errors.append(error)
        if errors:
            raise RuntimeError("Failed to close Reddit PM delivery connection") from None

    def _begin(self, cursor):
        cursor.execute("BEGIN ISOLATION LEVEL READ COMMITTED")
        cursor.execute("SELECT set_config('search_path', %s, true)",
                       ("public,pg_catalog",))
        cursor.execute("SELECT set_config('lock_timeout', %s, true)",
                       (f"{max(1, int(self.lockTimeoutMs))}ms",))
        cursor.execute("SELECT set_config('statement_timeout', %s, true)",
                       (f"{max(1, int(self.statementTimeoutMs))}ms",))
        cursor.execute("SELECT set_config('idle_in_transaction_session_timeout', %s, true)",
                       (f"{max(1, int(self.idleTransactionTimeoutMs))}ms",))

    @staticmethod
    def _claimedDelivery(row, expectedAssociationCount, tookOverExpiredClaim):
        finalizeOnly = row[6] == "finalizing"
        payload = None if finalizeOnly else DeliveryPayload(row[1], row[2], row[3])
        return {
            "id": row[0],
            "payload": payload,
            "senderKey": row[12],
            "senderLocked": row[13],
            "fallbackSafe": row[14],
            "recipient": None if finalizeOnly else payload.recipient,
            "subject": None if finalizeOnly else payload.subject,
            "body": None if finalizeOnly else payload.body,
            "cadence": row[4],
            "successRoundupStatus": row[5],
            "state": row[6],
            "attemptCount": row[7],
            "rateLimitCount": row[8],
            "ownerToken": row[9],
            "claimExpiresAt": row[10],
            "expectedAssociationCount": int(expectedAssociationCount),
            "tookOverExpiredClaim": bool(tookOverExpiredClaim),
            "finalizeOnly": finalizeOnly,
            "finalizationOutcome": row[11] if finalizeOnly and len(row) > 11 else None,
        }

    @staticmethod
    def _sanitizeFailureKind(failureKind):
        value = str(failureKind or "").strip().lower().replace(" ", "_")
        if value not in ALLOWED_FAILURE_KINDS:
            raise ValueError("Unsupported Reddit PM failure kind")
        return value

    @staticmethod
    def _finalizationOutcome(outcome):
        value = str(outcome or "").strip().lower()
        if value == "invalid":
            value = "invalid_user"
        if value not in FINALIZATION_OUTCOMES:
            raise ValueError("Unsupported Reddit PM finalization outcome")
        return value

    @staticmethod
    def _statusValue(status):
        return status.value if hasattr(status, "value") else str(status)

    @staticmethod
    def _validateEnqueue(recipient, subject, body, cadence, status, roundupIds):
        redditPmRecipientKey(recipient)
        if recipient is None or subject is None or body is None:
            raise ValueError("Reddit PM payload fields cannot be null")
        if recipient == "" or subject == "" or body == "":
            raise ValueError("Reddit PM payload fields cannot be empty")
        if cadence not in ALLOWED_CADENCES:
            raise ValueError("Unsupported Reddit PM cadence")
        if status not in ALLOWED_SUCCESS_STATUSES:
            raise ValueError("Unsupported Reddit PM success status")
        try:
            ids = sorted({int(roundupId) for roundupId in roundupIds})
        except (TypeError, ValueError):
            raise ValueError("Roundup IDs must be integers")
        if not ids or any(roundupId <= 0 for roundupId in ids):
            raise ValueError("At least one positive roundup ID is required")
        if status == "good" and len(ids) != 1:
            raise DeliveryCardinalityError("A good delivery requires exactly one roundup")
        return ids


def createPostgresConnection():
    return psycopg2.connect(
        dbname=Const.summarybot_dbname,
        host=Const.summarybot_host,
        port=Const.summarybot_port,
        user=Const.summarybot_user,
        password=Const.summarybot_password,
        connect_timeout=10,
        application_name="summarybot_reddit_pm_delivery",
    )


def createRedditPmDeliveryStore(connectionFactory=None, **options):
    factory = connectionFactory or createPostgresConnection
    connection = factory()
    try:
        return RedditPmDeliveryStore(connection, **options)
    except Exception:
        try:
            connection.close()
        except Exception:
            pass
        raise
