"""Disposable PostgreSQL proof for the active Reddit PM queue."""
import datetime
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import Mock, patch

import psycopg2

from db.reddit_pm_delivery_db_helper import (
    DeliveryCardinalityError,
    DeliveryConflict,
    InvalidDeliveryState,
    LongRoundupBatchFailure,
    LongRoundupSelectionConflict,
    RedditPmDeliveryStore,
    StaleDeliveryOwner,
)
from roundup import reddit_pm_queue
from roundup.reddit_pm_delivery import SentRoundup
from roundup.roundup_message_renderer import renderRoundupLinksMessage, renderRoundupLinksSubject
from reddit.reddit_pm_transport import RedditPmAttemptResult, accepted, rateLimited, transient


TEST_DSN = os.environ.get("SUMMARYBOT_PM_QUEUE_TEST_DSN")
PROJECT_ROOT = Path(__file__).resolve().parents[3]
# Identity-persistence tests route to the saved sender only while it is enabled.
BOTH_SENDERS = "subredditsummarybot,summarybot-delivery"
SECRET_SENTINELS = ("recipient-secret", "subject-secret", "body-secret", "env-secret")


class FailingCommitConnection(psycopg2.extensions.connection):
    failCommit = False

    def commit(self):
        if self.failCommit:
            raise RuntimeError("injected commit failure")
        return super().commit()


class FailAcceptedFinalizationCommitConnection(psycopg2.extensions.connection):
    acceptedDeliveryId = None
    failureInjected = False
    failureState = None

    def commit(self):
        if self.acceptedDeliveryId is not None:
            # Armed only by fake provider acceptance, never by commit ordinal.
            with self.cursor() as cursor:
                cursor.execute(
                    "SELECT state, finalization_outcome FROM public.reddit_pm_delivery WHERE id = %s",
                    (self.acceptedDeliveryId,),
                )
                self.failureState = cursor.fetchone()
            self.acceptedDeliveryId = None
            self.failureInjected = True
            raise RuntimeError("injected finalization commit failure")
        return super().commit()


class BlockingCommitConnection(psycopg2.extensions.connection):
    commitEntered = None
    commitRelease = None

    def commit(self):
        self.commitEntered.set()
        if not self.commitRelease.wait(timeout=5):
            raise RuntimeError("timed out waiting to release commit")
        return super().commit()


class RecoveryObservingCursor(psycopg2.extensions.cursor):
    def execute(self, query, data=None):
        normalized = " ".join(str(query).split())
        if (("FROM public.roundup WHERE id = ANY(%s)" in normalized) or
                ("FROM public.reddit_pm_delivery WHERE id = %s" in normalized)) and \
                "FOR UPDATE" in normalized:
            self.connection.lockAttempted.set()
        return super().execute(query, data)


class RecoveryObservingConnection(psycopg2.extensions.connection):
    lockAttempted = None

    def cursor(self, *arguments, **keywords):
        keywords["cursor_factory"] = RecoveryObservingCursor
        return super().cursor(*arguments, **keywords)


class CoordinatingCursor(psycopg2.extensions.cursor):
    def execute(self, query, data=None):
        normalized = " ".join(str(query).split())
        connection = self.connection
        if connection.lockRole == "finalizer" and \
                "FROM public.reddit_pm_delivery WHERE id = %s" in normalized and \
                "FOR UPDATE" in normalized:
            if not connection.producerLocked.wait(timeout=5):
                raise RuntimeError("producer did not acquire roundup lock")
            result = super().execute(query, data)
            connection.finalizerLocked.set()
            return result
        result = super().execute(query, data)
        if connection.lockRole == "producer" and \
                "FROM public.roundup AS roundup" in normalized and \
                "FOR UPDATE" in normalized:
            connection.producerLocked.set()
            connection.finalizerLocked.wait(timeout=0.5)
        return result


class CoordinatingConnection(psycopg2.extensions.connection):
    lockRole = None
    producerLocked = None
    finalizerLocked = None

    def cursor(self, *arguments, **keywords):
        keywords["cursor_factory"] = CoordinatingCursor
        return super().cursor(*arguments, **keywords)


@unittest.skipUnless(TEST_DSN, "SUMMARYBOT_PM_QUEUE_TEST_DSN is not configured")
class RedditPmDeliveryPostgresTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin = psycopg2.connect(TEST_DSN)
        cls.admin.autocommit = True
        with cls.admin.cursor() as cursor:
            cursor.execute("SELECT current_database(), current_user, current_setting('data_directory')")
            database, user, dataDirectory = cursor.fetchone()
            if not database.startswith("summarybot_pm_queue_test"):
                raise RuntimeError("Integration DSN must target a disposable summarybot_pm_queue_test database")
            if "summarybot-pm-queue-pg" not in dataDirectory:
                raise RuntimeError("Integration PostgreSQL data directory is not the owned disposable fixture")
            cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = 'summarybot_worker'")
            if cursor.fetchone() is None:
                cursor.execute("CREATE ROLE summarybot_worker LOGIN")
            cursor.execute(
                "CREATE TYPE public.roundup_status AS ENUM "
                "('good','super_good','empty','posted','noexist','whitelist','invalid_user')"
            )
            cursor.execute(
                "CREATE TABLE public.config ("
                "id BIGINT PRIMARY KEY, username TEXT, mail_frequency TEXT, mailtime INTEGER, "
                "subreddit TEXT, day_to_post TEXT, enabled BOOLEAN NOT NULL DEFAULT TRUE, "
                "last_updated TIMESTAMPTZ)"
            )
            cursor.execute("CREATE TABLE public.rruser (id BIGINT PRIMARY KEY, delivery TEXT)")
            cursor.execute(
                "CREATE TABLE public.rruser_config (rruser_id BIGINT, config_id BIGINT, "
                "UNIQUE (rruser_id, config_id))"
            )
            cursor.execute(
                "CREATE TABLE public.moderator_config (config_id BIGINT, subreddit TEXT)"
            )
            cursor.execute(
                "CREATE TABLE public.roundup ("
                "id BIGSERIAL PRIMARY KEY, date DATE DEFAULT "
                "(clock_timestamp() AT TIME ZONE 'America/New_York')::date, username TEXT, subreddit TEXT, "
                "frequency TEXT, config_id BIGINT, status public.roundup_status NULL, "
                "completed_at TIMESTAMPTZ NULL, delivery_config_id BIGINT NULL, "
                "CONSTRAINT config_id_date UNIQUE (config_id, date))"
            )
            cursor.execute(
                "CREATE TABLE public.roundup_posts ("
                "roundup_id BIGINT NOT NULL REFERENCES public.roundup(id), "
                "post_id TEXT, comment_id TEXT, matcher_id BIGINT NOT NULL, "
                "need_more_info BOOLEAN NOT NULL DEFAULT FALSE, "
                "CONSTRAINT roundup_posts_roundup_id_post_id_comment_id_matcher_id_key "
                "UNIQUE NULLS NOT DISTINCT (roundup_id, post_id, comment_id, matcher_id))"
            )
            cursor.execute(
                "CREATE TABLE public.sent_messages ("
                "id BIGSERIAL PRIMARY KEY, username TEXT, date DATE, "
                "timestamp DOUBLE PRECISION, subject TEXT)"
            )
            cursor.execute(
                "CREATE TYPE public.stat_category AS ENUM ("
                "'r4r_user_count','reddit_user_count','reddit_num_configs',"
                "'r4r_num_configs','sub_requests','exceptions','runtime')"
            )
            cursor.execute(
                "CREATE TABLE public.int_stats ("
                "date TIMESTAMPTZ NOT NULL, stat_category public.stat_category NOT NULL, "
                "value BIGINT NOT NULL, identifier TEXT NULL)"
            )
            migration = Path(__file__).resolve().parents[3] / "sql/2026-09-22-reddit-pm-delivery-queue.sql"
            cls.migrationSql = migration.read_text()
            cursor.execute(cls.migrationSql)
            cursor.execute(cls.migrationSql)
            cls.deadlineMigrationSql = (PROJECT_ROOT / "sql/2026-10-04-reddit-pm-send-deadline.sql").read_text()
            cls.senderMigrationSql = (PROJECT_ROOT / "sql/2026-10-05-reddit-pm-sender.sql").read_text()
            cls.dispatchSenderMigrationSql = (PROJECT_ROOT / "sql/2026-10-08-reddit-pm-dispatch-sender.sql").read_text()
            cls.recipientMigrationSql = (PROJECT_ROOT / "sql/2026-10-09-reddit-pm-recipient-routing.sql").read_text()

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "admin") and not cls.admin.closed:
            cls.admin.close()

    def setUp(self):
        enabled = patch.dict(os.environ, {"REDDIT_PM_ENABLED_SENDERS": "subredditsummarybot"})
        enabled.start()
        self.addCleanup(enabled.stop)
        with self.admin.cursor() as cursor:
            cursor.execute(
                "TRUNCATE public.reddit_pm_delivery_roundup, public.reddit_pm_delivery, "
                "public.int_stats, public.sent_messages, public.roundup_posts, public.roundup, "
                "public.moderator_config, public.rruser_config, public.rruser, public.config "
                "RESTART IDENTITY CASCADE"
            )
            # Test legacy schema validation against the legacy schema, not a
            # false-positive failure caused by intentionally newer migrations.
            cursor.execute("DROP TABLE public.reddit_pm_delivery_roundup, public.reddit_pm_delivery")
            cursor.execute("DROP TABLE IF EXISTS public.reddit_pm_recipient")
            cursor.execute(self.migrationSql)
            if not self._testMethodName.startswith("testMigration"):
                cursor.execute(self.deadlineMigrationSql)
                cursor.execute(self.senderMigrationSql)
                cursor.execute(self.senderMigrationSql)
                cursor.execute(self.dispatchSenderMigrationSql)
                cursor.execute(self.dispatchSenderMigrationSql)
                cursor.execute(self.recipientMigrationSql)
                cursor.execute(self.recipientMigrationSql)
            cursor.execute("SELECT (clock_timestamp() AT TIME ZONE 'America/New_York')::date")
            self.deliveryDate = cursor.fetchone()[0]

    def testMigrationRecipientBackfillsOnlyOnceAndKeepsDefaultUnsafe(self):
        # This name deliberately starts at the old schema in setUp.
        with self.admin.cursor() as cursor:
            cursor.execute(self.deadlineMigrationSql)
            cursor.execute(self.senderMigrationSql)
            cursor.execute(self.dispatchSenderMigrationSql)
            for locked in (True, False):
                cursor.execute(
                    "INSERT INTO public.reddit_pm_delivery "
                    "(recipient, subject, body, cadence, success_roundup_status, "
                    "expected_roundup_count, sender_locked) "
                    "VALUES ('reader', 'subject', 'body', 'daily', 'good', 1, %s)", (locked,))
            cursor.execute(self.recipientMigrationSql)
            cursor.execute("SELECT sender_locked, fallback_safe FROM public.reddit_pm_delivery ORDER BY id")
            self.assertEqual([(True, False), (False, True)], cursor.fetchall())
            cursor.execute("UPDATE public.reddit_pm_delivery SET fallback_safe = FALSE")
            cursor.execute(self.recipientMigrationSql)
            cursor.execute("SELECT fallback_safe FROM public.reddit_pm_delivery ORDER BY id")
            self.assertEqual([(False,), (False,)], cursor.fetchall())
            cursor.execute(
                "INSERT INTO public.reddit_pm_delivery "
                "(recipient, subject, body, cadence, success_roundup_status, expected_roundup_count) "
                "VALUES ('reader', 'legacy', 'body', 'daily', 'good', 1) RETURNING fallback_safe")
            self.assertEqual((False,), cursor.fetchone())

    @patch.dict(os.environ, {"REDDIT_PM_ENABLED_SENDERS": BOTH_SENDERS})
    def testRecipientWhitelistSwitchAndSecondRejectionAreAtomic(self):
        a, b = 'subredditsummarybot', 'summarybot-delivery'
        firstId, nextId = self.addRoundups(2)
        store = self.store()
        first = store.enqueueDelivery('Reader', 'subject', 'body', 'daily', 'good', [firstId])
        queued = store.enqueueDelivery('reader', 'later', 'body', 'daily', 'good', [nextId])
        claim = store.claimHead()
        immutable = self.fetchone(
            "SELECT recipient, subject, body, enqueued_at, owner_token, claim_expires_at, "
            "expected_roundup_count FROM public.reddit_pm_delivery WHERE id = %s", (first['id'],))
        self.assertEqual({'fallbackSafe': True}, store.pinSenderForCompose(first['id'], claim['ownerToken'], a))
        self.assertEqual((False,), self.fetchone(
            "SELECT fallback_safe FROM public.reddit_pm_delivery WHERE id = %s", (first['id'],)))
        switched = store.recordWhitelistRejection(first['id'], claim['ownerToken'], a, True)
        self.assertEqual(b, switched['senderKey'])
        self.assertEqual('claimed', switched['state'])
        self.assertEqual((b, [a], None), self.fetchone(
            "SELECT sender_key, rejected_senders, cooldown_until FROM public.reddit_pm_recipient WHERE recipient_key = 'reader'"))
        self.assertEqual(immutable, self.fetchone(
            "SELECT recipient, subject, body, enqueued_at, owner_token, claim_expires_at, "
            "expected_roundup_count FROM public.reddit_pm_delivery WHERE id = %s", (first['id'],)))
        self.assertEqual((True, True), self.fetchone(
            "SELECT sender_locked, fallback_safe FROM public.reddit_pm_delivery WHERE id = %s", (first['id'],)))
        with self.assertRaises(psycopg2.errors.RaiseException):
            with self.admin.cursor() as cursor:
                cursor.execute("UPDATE public.reddit_pm_delivery SET sender_key = %s WHERE id = %s", (a, first['id']))
        store.pinSenderForCompose(first['id'], claim['ownerToken'], b)
        rejected = store.recordWhitelistRejection(first['id'], claim['ownerToken'], b, True)
        self.assertEqual('finalizing', rejected['state'])
        self.assertEqual('whitelist', rejected['finalizationOutcome'])
        self.assertEqual((b, [a, b], True), self.fetchone(
            "SELECT sender_key, rejected_senders, cooldown_until BETWEEN clock_timestamp() + INTERVAL '335 hours' "
            "AND clock_timestamp() + INTERVAL '336 hours' FROM public.reddit_pm_recipient WHERE recipient_key = 'reader'"))
        store.finalizeDelivery(first['id'], claim['ownerToken'], 'whitelist', 1)
        with self.admin.cursor() as cursor:
            cursor.execute("UPDATE public.reddit_pm_delivery SET next_attempt_at = clock_timestamp() + INTERVAL '1 day' WHERE id = %s", (queued['id'],))
        markerCount = self.fetchone("SELECT count(*) FROM public.sent_messages")
        cooldown = rejected['cooldownUntil']
        skip = store.claimHead()
        self.assertEqual(queued['id'], skip['id'])
        self.assertTrue(skip['finalizeOnly'])
        self.assertIsNone(skip['payload'])
        store.finalizeDelivery(skip['id'], skip['ownerToken'], 'recipient_cooldown', 1)
        self.assertEqual(markerCount, self.fetchone("SELECT count(*) FROM public.sent_messages"))
        self.assertEqual((cooldown,), self.fetchone("SELECT cooldown_until FROM public.reddit_pm_recipient WHERE recipient_key = 'reader'"))
        self.assertEqual(('whitelist',), self.fetchone("SELECT status::text FROM public.roundup WHERE id = %s", (nextId,)))

    def testDisabledStickySenderNeverHoldsTheFifoHead(self):
        # setUp enables only subredditsummarybot, as production does today.
        a, b = 'subredditsummarybot', 'summarybot-delivery'
        blockedRoundup, routedRoundup = self.addRoundups(2)
        with self.admin.cursor() as cursor:
            cursor.execute(
                "INSERT INTO public.reddit_pm_recipient (recipient_key, sender_key, rejected_senders) "
                "VALUES ('blocked', %s, ARRAY[%s]), ('routed', %s, '{}')", (b, a, b))
        store = self.store()
        blocked = store.enqueueDelivery('blocked', 'subject', 'body', 'daily', 'good', [blockedRoundup])
        routed = store.enqueueDelivery('routed', 'subject', 'body', 'daily', 'good', [routedRoundup])

        # The recipient rejected every enabled sender: the claim keeps the disabled one.
        claim = store.claimHead()
        self.assertEqual((blocked['id'], b, False),
                         (claim['id'], claim['senderKey'], claim['senderLocked']))
        self.assertEqual({'id': blocked['id'], 'state': 'expired'},
                         store.expireUnavailableSender(blocked['id'], claim['ownerToken']))
        self.assertEqual(('expired', None, None, b, 0), self.fetchone(
            "SELECT state, owner_token, claim_expires_at, sender_key, attempt_count "
            "FROM public.reddit_pm_delivery WHERE id = %s", (blocked['id'],)))
        # Tombstone associations stay, so the roundup cannot be enqueued again.
        self.assertEqual([(blocked['id'], blockedRoundup)], self.fetchall(
            "SELECT delivery_id, roundup_id FROM public.reddit_pm_delivery_roundup "
            "WHERE delivery_id = %s", (blocked['id'],)))
        self.assertEqual((None,), self.fetchone(
            "SELECT status FROM public.roundup WHERE id = %s", (blockedRoundup,)))
        with self.assertRaises(StaleDeliveryOwner):
            store.expireUnavailableSender(blocked['id'], claim['ownerToken'])

        # The next head is routed to the enabled sender; stored routing is unchanged.
        claim = store.claimHead()
        self.assertEqual((routed['id'], a, False),
                         (claim['id'], claim['senderKey'], claim['senderLocked']))
        self.assertEqual((b, []), self.fetchone(
            "SELECT sender_key, rejected_senders FROM public.reddit_pm_recipient "
            "WHERE recipient_key = 'routed'"))
        self.assertEqual({'fallbackSafe': True},
                         store.pinSenderForCompose(routed['id'], claim['ownerToken'], a))
        self.assertEqual((a, True), self.fetchone(
            "SELECT sender_key, sender_locked FROM public.reddit_pm_delivery WHERE id = %s",
            (routed['id'],)))

    def testWhitelistRejectionNeverPinsADisabledAlternate(self):
        a, b = 'subredditsummarybot', 'summarybot-delivery'
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        delivery = store.enqueueDelivery('reader', 'subject', 'body', 'daily', 'good', [roundupId])
        claim = store.claimHead()
        store.pinSenderForCompose(delivery['id'], claim['ownerToken'], a)
        result = store.recordWhitelistRejection(delivery['id'], claim['ownerToken'], a, True)
        self.assertEqual(('finalizing', 'whitelist', a),
                         (result['state'], result['finalizationOutcome'], result['senderKey']))
        self.assertEqual(('finalizing', a, True), self.fetchone(
            "SELECT state, sender_key, sender_locked FROM public.reddit_pm_delivery WHERE id = %s",
            (delivery['id'],)))
        # The rejection is recorded; b is used once it is enabled again.
        self.assertEqual((b, [a], None), self.fetchone(
            "SELECT sender_key, rejected_senders, cooldown_until FROM public.reddit_pm_recipient "
            "WHERE recipient_key = 'reader'"))
        store.finalizeDelivery(delivery['id'], claim['ownerToken'], 'whitelist', 1)
        self.assertEqual(('whitelist',), self.fetchone(
            "SELECT status::text FROM public.roundup WHERE id = %s", (roundupId,)))

    def testRecipientWhitelistSqlGuardChecksEachPredicateIndependently(self):
        # Opt-in PostgreSQL proof only: the offline suite must not execute SQL.
        a, b = 'subredditsummarybot', 'summarybot-delivery'
        roundupId = self.addRoundups(1)[0]
        store = self.store(leaseSeconds=3600)
        delivery = store.enqueueDelivery('reader', 'subject', 'body', 'daily', 'good', [roundupId])
        claim = store.claimHead()
        store.pinSenderForCompose(delivery['id'], claim['ownerToken'], a)
        deliverySql = 'SELECT to_jsonb(d) FROM public.reddit_pm_delivery d WHERE id = %s'
        recipientSql = "SELECT to_jsonb(r) FROM public.reddit_pm_recipient r WHERE recipient_key = 'reader'"
        associationSql = ('SELECT * FROM public.reddit_pm_delivery_roundup '
                          'WHERE delivery_id = %s ORDER BY roundup_id')
        beforeDelivery = self.fetchone(deliverySql, (delivery['id'],))
        beforeRecipient = self.fetchone(recipientSql)
        beforeAssociations = self.fetchall(associationSql, (delivery['id'],))
        connection = psycopg2.connect(TEST_DSN)
        self.addCleanup(connection.close)

        # Each row changes just one prerequisite of the same valid switch.
        # Owner/lease/FIFO changes belong to the attempted UPDATE, not setup.
        cases = (
            ('valid', None, None, None),
            ('expiredOwner', "claim_expires_at = clock_timestamp() - INTERVAL '1 second'", None, None),
            ('unsafeFallback', None, None, 'fallback_safe = FALSE'),
            ('changedOwner', None, None, "owner_token = '00000000-0000-0000-0000-000000000001'::uuid"),
            ('changedLease', None, None, "claim_expires_at = claim_expires_at + INTERVAL '1 second'"),
            ('changedFifo', None, None, "enqueued_at = enqueued_at + INTERVAL '1 second'"),
            ('changedRetryTime', None, None, "next_attempt_at = next_attempt_at + INTERVAL '1 second'"),
            ('missingRejectingSender', None, "rejected_senders = '{}'::text[]", None),
            ('alreadyRejectedTarget', None,
             "rejected_senders = ARRAY['subredditsummarybot', 'summarybot-delivery']", None),
            ('activeCooldown', None, "cooldown_until = clock_timestamp() + INTERVAL '1 hour'", None),
        )
        for case, deliverySetup, recipientOverride, deliveryOverride in cases:
            with self.subTest(case=case):
                try:
                    with connection.cursor() as cursor:
                        cursor.execute('SELECT id FROM public.reddit_pm_delivery WHERE id = %s FOR UPDATE',
                                       (delivery['id'],))
                        self.assertEqual((delivery['id'],), cursor.fetchone())
                        if deliverySetup:
                            cursor.execute('UPDATE public.reddit_pm_delivery SET ' + deliverySetup +
                                           ' WHERE id = %s', (delivery['id'],))
                        recipientUpdate = {
                            'sender_key': "sender_key = 'summarybot-delivery'",
                            'rejected_senders': "rejected_senders = ARRAY['subredditsummarybot']",
                            'cooldown_until': 'cooldown_until = NULL',
                        }
                        if recipientOverride:
                            recipientUpdate[recipientOverride.split(' = ')[0]] = recipientOverride
                        cursor.execute('UPDATE public.reddit_pm_recipient SET ' +
                                       ', '.join(recipientUpdate.values()) + " WHERE recipient_key = 'reader'")
                        self.assertEqual(1, cursor.rowcount)
                        cursor.execute(
                            "SELECT set_config('summarybot.whitelist_delivery', "
                            "id::text || ':' || owner_token::text || ':' || sender_key, true) "
                            'FROM public.reddit_pm_delivery WHERE id = %s', (delivery['id'],))
                        self.assertEqual((str(delivery['id']) + ':' + claim['ownerToken'] + ':' + a,),
                                         cursor.fetchone())
                        deliveryUpdate = {
                            'sender_key': "sender_key = 'summarybot-delivery'",
                            'fallback_safe': 'fallback_safe = TRUE',
                            'last_failure_kind': "last_failure_kind = 'whitelist'",
                            'last_failure_at': 'last_failure_at = clock_timestamp()',
                        }
                        if deliveryOverride:
                            deliveryUpdate[deliveryOverride.split(' = ')[0]] = deliveryOverride
                        switchSql = ('UPDATE public.reddit_pm_delivery SET ' +
                                     ', '.join(deliveryUpdate.values()) + ' WHERE id = %s RETURNING to_jsonb(reddit_pm_delivery)')
                        if case == 'valid':
                            cursor.execute(switchSql, (delivery['id'],))
                            switched = cursor.fetchone()[0]
                            expected = dict(beforeDelivery[0], sender_key=b, fallback_safe=True,
                                            last_failure_kind='whitelist', last_failure_at=switched['last_failure_at'])
                            self.assertIsNotNone(switched['last_failure_at'])
                            self.assertNotEqual(beforeDelivery[0]['last_failure_at'], switched['last_failure_at'])
                            self.assertEqual(expected, switched)
                            cursor.execute(recipientSql)
                            self.assertEqual((dict(beforeRecipient[0], sender_key=b, rejected_senders=[a]),),
                                             cursor.fetchone())
                        else:
                            # Scope the expectation to the switch itself: setup or
                            # unrelated constraint failures must not satisfy it.
                            with self.assertRaisesRegex(
                                    psycopg2.errors.RaiseException,
                                    'Pinned Reddit PM sender requires live-owner safe whitelist switch'):
                                cursor.execute(switchSql, (delivery['id'],))
                finally:
                    connection.rollback()
                # Independent committed observer: even recipient changes earlier
                # in the failed transaction must be completely rolled back.
                self.assertEqual(beforeDelivery, self.fetchone(deliverySql, (delivery['id'],)))
                self.assertEqual(beforeRecipient, self.fetchone(recipientSql))
                self.assertEqual(beforeAssociations, self.fetchall(associationSql, (delivery['id'],)))

    def testRecipientPriorUncertaintyAndLateResponseNeverAuthorizeCrossAccountIo(self):
        a, b = 'subredditsummarybot', 'summarybot-delivery'
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        delivery = store.enqueueDelivery('reader', 'subject', 'body', 'daily', 'good', [roundupId])
        claim = store.claimHead()
        store.pinSenderForCompose(delivery['id'], claim['ownerToken'], a)
        # An earlier uncertain HTTP leaves FALSE; even a later clean whitelist
        # can record A's rejection but cannot authorize this message through B.
        self.assertEqual({'fallbackSafe': False}, store.pinSenderForCompose(delivery['id'], claim['ownerToken'], a))
        with self.admin.cursor() as cursor:
            cursor.execute("UPDATE public.roundup SET date = date - 2 WHERE id = %s", (roundupId,))
        result = store.recordWhitelistRejection(delivery['id'], claim['ownerToken'], a, False)
        self.assertEqual(('finalizing', a, False), (result['state'], result['senderKey'], result['fallbackSafe']))
        self.assertEqual((b, [a]), self.fetchone("SELECT sender_key, rejected_senders FROM public.reddit_pm_recipient WHERE recipient_key = 'reader'"))
        store.finalizeDelivery(delivery['id'], claim['ownerToken'], 'whitelist', 1)

    def testRecipientLegacyAcceptanceDoesNotRestoreOldSelection(self):
        a, b = 'subredditsummarybot', 'summarybot-delivery'
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        delivery = store.enqueueDelivery('reader', 'subject', 'body', 'daily', 'good', [roundupId])
        claim = store.claimHead()
        store.pinSenderForCompose(delivery['id'], claim['ownerToken'], a)
        with self.admin.cursor() as cursor:
            cursor.execute("UPDATE public.reddit_pm_recipient SET sender_key = %s, rejected_senders = %s WHERE recipient_key = 'reader'", (b, [a]))
        self.markAndFinalize(store, claim, 'accepted', 1)
        self.assertEqual((b, [a]), self.fetchone("SELECT sender_key, rejected_senders FROM public.reddit_pm_recipient WHERE recipient_key = 'reader'"))

    @patch.dict(os.environ, {"REDDIT_PM_ENABLED_SENDERS": BOTH_SENDERS})
    def testRecipientCooldownExpiryRetainsChoiceAndDoesNotReplaySuppressedRoundups(self):
        a, b = 'subredditsummarybot', 'summarybot-delivery'
        skippedId, currentId, oldId = self.addRoundups(3)
        store = self.store()
        with self.admin.cursor() as cursor:
            cursor.execute("INSERT INTO public.reddit_pm_recipient VALUES ('reader', %s, %s, clock_timestamp() + INTERVAL '1 hour')", (b, [a, b]))
        skipped = store.enqueueDelivery('Reader', 'subject', 'body', 'daily', 'good', [skippedId])
        self.assertEqual('recipient_cooldown', skipped['kind'])
        with self.admin.cursor() as cursor:
            cursor.execute("UPDATE public.reddit_pm_recipient SET cooldown_until = clock_timestamp() - INTERVAL '1 second'")
        current = store.enqueueDelivery('reader', 'subject', 'body', 'daily', 'good', [currentId])
        claim = store.claimHead()
        self.assertEqual(current['id'], claim['id'])
        self.assertEqual(b, claim['senderKey'])
        self.assertEqual((b, [], None), self.fetchone("SELECT sender_key, rejected_senders, cooldown_until FROM public.reddit_pm_recipient WHERE recipient_key = 'reader'"))
        self.markAndFinalize(store, claim, 'accepted', 1)
        with self.assertRaises(DeliveryConflict):
            store.enqueueDelivery('reader', 'subject', 'body', 'daily', 'good', [skippedId])
        with self.admin.cursor() as cursor:
            cursor.execute("UPDATE public.roundup SET date = date - 2 WHERE id = %s", (oldId,))
        old = store.enqueueDelivery('reader', 'subject', 'body', 'daily', 'good', [oldId])
        self.assertEqual({'id': old['id'], 'state': 'expired'}, store.claimHead())
        self.assertEqual([(oldId,)], self.fetchall("SELECT roundup_id FROM public.reddit_pm_delivery_roundup WHERE delivery_id = %s", (old['id'],)))

    def testRecipientConcurrentCreationPreservesOneRandomWinnerAcrossSubscriptions(self):
        firstId, secondId = self.addRoundups(2)
        firstStore, secondStore = self.store(), self.store()
        with patch.dict(os.environ, {'REDDIT_PM_ENABLED_SENDERS': 'subredditsummarybot,summarybot-delivery'}):
            results, errors = self.runConcurrent([
                lambda: firstStore.enqueueDelivery('Reader', 'first', 'body', 'daily', 'good', [firstId]),
                lambda: secondStore.enqueueDelivery('reader', 'second', 'body', 'weekly', 'good', [secondId]),
            ])
        self.assertEqual([None, None], errors)
        self.assertEqual(results[0]['senderKey'], results[1]['senderKey'])
        self.assertEqual((1,), self.fetchone("SELECT count(*) FROM public.reddit_pm_recipient WHERE recipient_key = 'reader'"))
        self.assertEqual([(firstId,), (secondId,)], self.fetchall("SELECT roundup_id FROM public.reddit_pm_delivery_roundup ORDER BY roundup_id"))

    def testRecipientConstraintsAndWorkerGrants(self):
        for key in ('Reader', ' reader', '/u/reader', 'réader', 'ab', 'a' * 21):
            with self.subTest(key=key), self.assertRaises(psycopg2.Error):
                with self.admin.cursor() as cursor:
                    cursor.execute("INSERT INTO public.reddit_pm_recipient (recipient_key, sender_key) VALUES (%s, 'subredditsummarybot')", (key,))
        for rejected in ([None], ['unknown'], ['subredditsummarybot', 'subredditsummarybot']):
            with self.subTest(rejected=rejected), self.assertRaises(psycopg2.Error):
                with self.admin.cursor() as cursor:
                    cursor.execute("INSERT INTO public.reddit_pm_recipient (recipient_key, sender_key, rejected_senders) VALUES ('reader', 'subredditsummarybot', %s)", (rejected,))
        self.assertEqual((True, True, True, False), self.fetchone(
            "SELECT has_table_privilege('summarybot_worker', 'public.reddit_pm_recipient', 'SELECT'), "
            "has_table_privilege('summarybot_worker', 'public.reddit_pm_recipient', 'INSERT'), "
            "has_table_privilege('summarybot_worker', 'public.reddit_pm_recipient', 'UPDATE'), "
            "has_table_privilege('summarybot_worker', 'public.reddit_pm_recipient', 'DELETE')"))

    def testMigrationDispatchSenderPreservesPopulatedLegacyRowsAndBothPinStates(self):
        # testMigration* deliberately starts at the original queue schema.
        # Populate after the deadline/sender prerequisites, BEFORE adding pins.
        states = ("pending", "retryable", "claimed", "finalizing", "quarantined", "expired")
        senders = ("subredditsummarybot", "summarybot-delivery")
        roundupIds = iter(self.addRoundups(len(states) * len(senders)))
        with self.admin.cursor() as cursor:
            cursor.execute(self.deadlineMigrationSql)
            cursor.execute(self.senderMigrationSql)
            for sender in senders:
                for state in states:
                    owned = state in ("claimed", "finalizing")
                    cursor.execute(
                        "INSERT INTO public.reddit_pm_delivery "
                        "(recipient, subject, body, cadence, success_roundup_status, expected_roundup_count, "
                        "sender_key, state, owner_token, claim_expires_at, attempt_count, "
                        "rate_limit_count, quarantined_at, finalization_outcome) "
                        "VALUES ('reader', 'legacy subject', 'legacy body', 'daily', 'good', 1, %s, %s, %s, "
                        "CASE WHEN %s THEN clock_timestamp() + INTERVAL '5 minutes' END, %s, 2, "
                        "CASE WHEN %s THEN clock_timestamp() END, %s) RETURNING id",
                        (sender, state, str(uuid.uuid4()) if owned else None, owned,
                         3 if state == "quarantined" else 0, state == "quarantined",
                         "accepted" if state == "finalizing" else None))
                    deliveryId = cursor.fetchone()[0]
                    cursor.execute(
                        "INSERT INTO public.reddit_pm_delivery_roundup (delivery_id, roundup_id) "
                        "VALUES (%s, %s)", (deliveryId, next(roundupIds)))
            cursor.execute("SELECT to_jsonb(delivery) FROM public.reddit_pm_delivery delivery ORDER BY id")
            legacyRows = cursor.fetchall()
            cursor.execute("SELECT * FROM public.reddit_pm_delivery_roundup ORDER BY delivery_id, roundup_id")
            associations = cursor.fetchall()
            cursor.execute(self.dispatchSenderMigrationSql)
            cursor.execute("SELECT to_jsonb(delivery) - 'sender_locked', sender_locked "
                           "FROM public.reddit_pm_delivery delivery ORDER BY id")
            self.assertEqual([(row[0], True) for row in legacyRows], cursor.fetchall())

            # Old inserts omit the new column; new inserts must opt out explicitly.
            cursor.execute(
                "INSERT INTO public.reddit_pm_delivery "
                "(recipient, subject, body, cadence, success_roundup_status, expected_roundup_count) "
                "VALUES ('reader', 'old producer', 'body', 'daily', 'good', 1) "
                "RETURNING sender_locked")
            self.assertEqual((True,), cursor.fetchone())
            cursor.execute(
                "INSERT INTO public.reddit_pm_delivery "
                "(recipient, subject, body, cadence, success_roundup_status, expected_roundup_count, "
                "sender_key, sender_locked) "
                "VALUES ('reader', 'new producer', 'body', 'daily', 'good', 1, 'summarybot-delivery', FALSE) "
                "RETURNING sender_locked")
            self.assertEqual((False,), cursor.fetchone())
            cursor.execute("SELECT to_jsonb(delivery) FROM public.reddit_pm_delivery delivery ORDER BY id")
            beforeRerun = cursor.fetchall()
            cursor.execute(self.dispatchSenderMigrationSql)
            cursor.execute(self.dispatchSenderMigrationSql)
            cursor.execute("SELECT to_jsonb(delivery) FROM public.reddit_pm_delivery delivery ORDER BY id")
            self.assertEqual(beforeRerun, cursor.fetchall())
            cursor.execute("SELECT * FROM public.reddit_pm_delivery_roundup ORDER BY delivery_id, roundup_id")
            self.assertEqual(associations, cursor.fetchall())

    @patch.dict(os.environ, {"REDDIT_PM_ENABLED_SENDERS": BOTH_SENDERS})
    def testDispatchSenderClaimUsesSavedChoiceThenCommitsIrreversiblePin(self):
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        delivery = store.enqueueDelivery("reader", "subject", "body", "daily", "good", [roundupId])
        self.assertEqual(("subredditsummarybot", False), self.fetchone(
            "SELECT sender_key, sender_locked FROM public.reddit_pm_delivery WHERE id = %s", (delivery["id"],)))
        with self.admin.cursor() as cursor:
            cursor.execute("UPDATE public.reddit_pm_recipient SET sender_key = 'summarybot-delivery' "
                           "WHERE recipient_key = 'reader'")
        claim = store.claimHead()
        self.assertFalse(claim["senderLocked"])
        # The independent autocommit observer proves the claim assignment and pin were committed.
        self.assertEqual(("summarybot-delivery", False), self.fetchone(
            "SELECT sender_key, sender_locked FROM public.reddit_pm_delivery WHERE id = %s", (delivery["id"],)))
        self.assertTrue(store.pinSenderForCompose(delivery["id"], claim["ownerToken"], "summarybot-delivery"))
        self.assertEqual(("summarybot-delivery", True), self.fetchone(
            "SELECT sender_key, sender_locked FROM public.reddit_pm_delivery WHERE id = %s", (delivery["id"],)))
        snapshotSql = "SELECT to_jsonb(delivery) FROM public.reddit_pm_delivery delivery WHERE id = %s"
        pinnedRow = self.fetchone(snapshotSql, (delivery["id"],))
        with self.assertRaises(StaleDeliveryOwner):
            store.pinSenderForCompose(delivery["id"], claim["ownerToken"], "subredditsummarybot")
        self.assertEqual(pinnedRow, self.fetchone(snapshotSql, (delivery["id"],)))
        for update in ("sender_key = 'subredditsummarybot'", "sender_locked = FALSE",
                       "sender_key = 'subredditsummarybot', sender_locked = FALSE"):
            with self.subTest(update=update):
                with self.assertRaises(psycopg2.errors.RaiseException):
                    with self.admin.cursor() as cursor:
                        cursor.execute("UPDATE public.reddit_pm_delivery SET " + update + " WHERE id = %s",
                                       (delivery["id"],))
                self.assertEqual(pinnedRow, self.fetchone(snapshotSql, (delivery["id"],)))
        self.assertTrue(store.pinSenderForCompose(delivery["id"], claim["ownerToken"], "summarybot-delivery"))
        replay = store.enqueueDelivery("reader", "subject", "body", "daily", "good", [roundupId])
        self.assertTrue(replay["existing"])
        self.assertEqual(delivery["id"], replay["id"])
        self.assertEqual(pinnedRow, self.fetchone(snapshotSql, (delivery["id"],)))

    def testDispatchSenderStaleOwnerAndExpiredLeaseCannotPin(self):
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        delivery = store.enqueueDelivery("reader", "subject", "body", "daily", "good", [roundupId])
        claim = store.claimHead()
        snapshotSql = "SELECT to_jsonb(delivery) FROM public.reddit_pm_delivery delivery WHERE id = %s"
        for refusal in ("wrong_owner", "expired_lease"):
            with self.subTest(refusal=refusal):
                ownerToken = str(uuid.uuid4()) if refusal == "wrong_owner" else claim["ownerToken"]
                if refusal == "expired_lease":
                    with self.admin.cursor() as cursor:
                        cursor.execute("UPDATE public.reddit_pm_delivery "
                                       "SET claim_expires_at = clock_timestamp() - INTERVAL '1 second' "
                                       "WHERE id = %s", (delivery["id"],))
                before = self.fetchone(snapshotSql, (delivery["id"],))
                with self.assertRaises(StaleDeliveryOwner):
                    store.pinSenderForCompose(delivery["id"], ownerToken, "subredditsummarybot")
                self.assertEqual(before, self.fetchone(snapshotSql, (delivery["id"],)))

    def testDispatchSenderDeadlineRefusesPinWithPersistedExpiry(self):
        store = self.store()
        roundupId = self.addRoundups(1)[0]
        delivery = store.enqueueDelivery("reader", "subject", "body", "daily", "good", [roundupId])
        claim = store.claimHead()
        self.assertEqual(delivery["id"], claim["id"])
        # Cross the send deadline after claiming, without waiting or expiring the lease.
        with self.admin.cursor() as cursor:
            cursor.execute("UPDATE public.roundup SET date = date - 2 WHERE id = %s", (roundupId,))
        allowed = store.pinSenderForCompose(delivery["id"], claim["ownerToken"], "subredditsummarybot")
        self.assertIs(allowed, False)
        self.assertEqual(("expired", "subredditsummarybot", False, None, None, 0, "subject", "body"),
                         self.fetchone("SELECT state, sender_key, sender_locked, owner_token, "
                                       "claim_expires_at, attempt_count, subject, body "
                                       "FROM public.reddit_pm_delivery WHERE id = %s", (delivery["id"],)))
        self.assertEqual([(roundupId,)], self.fetchall(
            "SELECT roundup_id FROM public.reddit_pm_delivery_roundup WHERE delivery_id = %s",
            (delivery["id"],)))
        self.assertEqual((None,), self.fetchone("SELECT status FROM public.roundup WHERE id = %s", (roundupId,)))
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.sent_messages"))

    @patch.dict(os.environ, {"REDDIT_PM_ENABLED_SENDERS": BOTH_SENDERS})
    def testDispatchSenderUncertainDeadlineRefusalPreservesCommittedPin(self):
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        delivery = store.enqueueDelivery("reader", "subject", "body", "daily", "good", [roundupId])
        with self.admin.cursor() as cursor:
            cursor.execute("UPDATE public.reddit_pm_recipient SET sender_key = 'summarybot-delivery' "
                           "WHERE recipient_key = 'reader'")
        claim = store.claimHead()
        self.assertTrue(store.pinSenderForCompose(delivery["id"], claim["ownerToken"], "summarybot-delivery"))
        with self.admin.cursor() as cursor:
            cursor.execute("UPDATE public.roundup SET date = date - 2 WHERE id = %s", (roundupId,))
        snapshotSql = "SELECT to_jsonb(delivery) FROM public.reddit_pm_delivery delivery WHERE id = %s"
        before = self.fetchone(snapshotSql, (delivery["id"],))
        self.assertIs(store.pinSenderForCompose(
            delivery["id"], claim["ownerToken"], "summarybot-delivery", expire=False), False)
        self.assertEqual(before, self.fetchone(snapshotSql, (delivery["id"],)))
        self.assertEqual(("claimed", "summarybot-delivery", True), self.fetchone(
            "SELECT state, sender_key, sender_locked FROM public.reddit_pm_delivery WHERE id = %s", (delivery["id"],)))

    @patch.dict(os.environ, {"REDDIT_PM_ENABLED_SENDERS": BOTH_SENDERS})
    def testDispatchSenderPinSurvivesRetryQuarantineAndRequeue(self):
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        delivery = store.enqueueDelivery("reader", "subject", "body", "daily", "good", [roundupId])
        with self.admin.cursor() as cursor:
            cursor.execute("UPDATE public.reddit_pm_recipient SET sender_key = 'summarybot-delivery' "
                           "WHERE recipient_key = 'reader'")
        claim = store.claimHead()
        self.assertTrue(store.pinSenderForCompose(delivery["id"], claim["ownerToken"], "summarybot-delivery"))
        for attempt in range(1, 4):
            if attempt > 1:
                claim = store.claimHead()
            self.assertEqual(delivery["id"], claim["id"])
            if attempt > 1:
                self.assertTrue(claim["senderLocked"])
                self.assertEqual("summarybot-delivery", claim["senderKey"])
            store.recordFailure(delivery["id"], claim["ownerToken"], "transient")
            state = "quarantined" if attempt == 3 else "retryable"
            self.assertEqual((state, attempt, "summarybot-delivery", True, None, None), self.fetchone(
                "SELECT state, attempt_count, sender_key, sender_locked, owner_token, claim_expires_at "
                "FROM public.reddit_pm_delivery WHERE id = %s", (delivery["id"],)))
            if attempt < 3:
                with self.admin.cursor() as cursor:
                    cursor.execute("UPDATE public.reddit_pm_delivery SET next_attempt_at = clock_timestamp() "
                                   "WHERE id = %s", (delivery["id"],))
        store.requeueDelivery(delivery["id"])
        self.assertEqual(("pending", 0, 0, "summarybot-delivery", True, None, None, None), self.fetchone(
            "SELECT state, attempt_count, rate_limit_count, sender_key, sender_locked, "
            "quarantined_at, last_failure_kind, last_failure_at "
            "FROM public.reddit_pm_delivery WHERE id = %s", (delivery["id"],)))
        claim = store.claimHead()
        self.assertTrue(claim["senderLocked"])
        self.assertEqual("summarybot-delivery", claim["senderKey"])
        with self.assertRaises(StaleDeliveryOwner):
            store.pinSenderForCompose(delivery["id"], claim["ownerToken"], "subredditsummarybot")
        self.assertEqual(("summarybot-delivery", True), self.fetchone(
            "SELECT sender_key, sender_locked FROM public.reddit_pm_delivery WHERE id = %s", (delivery["id"],)))
        self.assertEqual([(roundupId,)], self.fetchall(
            "SELECT roundup_id FROM public.reddit_pm_delivery_roundup WHERE delivery_id = %s", (delivery["id"],)))

    def testSenderMigrationBackfillsEveryLegacyStateAndIsImmutable(self):
        with self.admin.cursor() as cursor:
            cursor.execute("DROP TRIGGER reddit_pm_delivery_immutable_sender ON public.reddit_pm_delivery")
            cursor.execute("ALTER TABLE public.reddit_pm_delivery DROP COLUMN sender_key")
            states = ("pending", "retryable", "claimed", "finalizing", "quarantined", "expired")
            for state in states:
                owned = state in ("claimed", "finalizing")
                cursor.execute(
                    "INSERT INTO public.reddit_pm_delivery "
                    "(recipient, subject, body, cadence, success_roundup_status, expected_roundup_count, "
                    "state, owner_token, claim_expires_at, attempt_count, quarantined_at, finalization_outcome) "
                    "VALUES ('reader', 'subject', 'body', 'daily', 'good', 1, %s, %s, "
                    "CASE WHEN %s THEN clock_timestamp() + INTERVAL '1 minute' END, %s, "
                    "CASE WHEN %s THEN clock_timestamp() END, %s)",
                    (state, str(uuid.uuid4()) if owned else None, owned,
                     3 if state == "quarantined" else 0, state == "quarantined",
                     "accepted" if state == "finalizing" else None))
            cursor.execute(self.senderMigrationSql)
            cursor.execute(self.senderMigrationSql)
            cursor.execute("SELECT sender_key FROM public.reddit_pm_delivery ORDER BY id")
            self.assertEqual([("subredditsummarybot",)] * len(states), cursor.fetchall())
            cursor.execute(
                "INSERT INTO public.reddit_pm_delivery "
                "(recipient, subject, body, cadence, success_roundup_status, expected_roundup_count, sender_key) "
                "VALUES ('reader', 'second', 'body', 'daily', 'good', 1, 'summarybot-delivery') RETURNING id")
            secondId = cursor.fetchone()[0]
            cursor.execute(self.senderMigrationSql)
            cursor.execute("SELECT sender_key FROM public.reddit_pm_delivery WHERE id = %s", (secondId,))
            self.assertEqual(("summarybot-delivery",), cursor.fetchone())
            # Updating mutable state or assigning the same identity remains valid.
            cursor.execute("UPDATE public.reddit_pm_delivery SET sender_key = sender_key, rate_limit_count = 1")
        for sender in ("subredditsummarybot", "unknown", None):
            with self.subTest(sender=sender), self.assertRaises(psycopg2.Error):
                with self.admin.cursor() as cursor:
                    cursor.execute("UPDATE public.reddit_pm_delivery SET sender_key = %s WHERE id = %s",
                                   (sender, secondId))
        for sender in ("unknown", None):
            with self.subTest(insert=sender), self.assertRaises(psycopg2.Error):
                with self.admin.cursor() as cursor:
                    cursor.execute(
                        "INSERT INTO public.reddit_pm_delivery "
                        "(recipient, subject, body, cadence, success_roundup_status, expected_roundup_count, sender_key) "
                        "VALUES ('reader', 'subject', 'body', 'daily', 'good', 1, %s)", (sender,))

    @patch.dict(os.environ, {"REDDIT_PM_ENABLED_SENDERS": BOTH_SENDERS})
    def testSenderSurvivesRetriesQuarantineRequeueAndFinalizingTakeover(self):
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        with patch.dict(os.environ, {"REDDIT_PM_ENABLED_SENDERS": "summarybot-delivery"}):
            delivery = store.enqueueDelivery("reader", "subject", "body", "daily", "good", [roundupId])
        self.assertEqual("summarybot-delivery", delivery["senderKey"])
        for attempt in range(3):
            claim = store.claimHead()
            self.assertEqual("summarybot-delivery", claim["senderKey"])
            store.recordFailure(delivery["id"], claim["ownerToken"], "transient")
            with self.admin.cursor() as cursor:
                cursor.execute("UPDATE public.reddit_pm_delivery SET next_attempt_at = clock_timestamp() WHERE id = %s",
                               (delivery["id"],))
        replay = store.enqueueDelivery("reader", "subject", "body", "daily", "good", [roundupId])
        self.assertEqual("summarybot-delivery", replay["senderKey"])
        store.requeueDelivery(delivery["id"])
        claim = store.claimHead()
        self.assertEqual("summarybot-delivery", claim["senderKey"])
        store.markFinalizing(delivery["id"], claim["ownerToken"], "accepted")
        with self.admin.cursor() as cursor:
            cursor.execute("UPDATE public.reddit_pm_delivery SET claim_expires_at = clock_timestamp() - INTERVAL '1 second' "
                           "WHERE id = %s", (delivery["id"],))
        takeover = store.claimHead()
        self.assertEqual("summarybot-delivery", takeover["senderKey"])
        self.assertTrue(takeover["finalizeOnly"])
        self.assertIsNone(takeover["payload"])
        store.finalizeDelivery(delivery["id"], takeover["ownerToken"], "accepted", 1)

    def store(self, **options):
        store = RedditPmDeliveryStore(psycopg2.connect(TEST_DSN), **options)
        self.addCleanup(store.close)
        return store

    @staticmethod
    def markAndFinalize(store, claim, outcome, count):
        store.markFinalizing(claim["id"], claim["ownerToken"], outcome)
        return store.finalizeDelivery(
            claim["id"], claim["ownerToken"], outcome, count
        )

    def cliEnvironment(self, **overrides):
        parsed = psycopg2.extensions.parse_dsn(TEST_DSN)
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHONPATH": str(PROJECT_ROOT / "include") + os.pathsep +
                          str(PROJECT_ROOT / "flask-api"),
            "ENV": "vps",
            "RRDB_NAME": parsed["dbname"],
            "RRDB_HOST": parsed.get("host", "localhost"),
            "RRDB_PORT": parsed.get("port", "5432"),
            "RRDB_USER": parsed.get("user", "postgres"),
            "SUMMARYBOT_QUEUE_TEST_SENTINEL": "env-secret",
        }
        if parsed.get("password"):
            env["RRDB_PASSWORD"] = parsed["password"]
        env.update(overrides)
        return env

    def runQueueCli(self, *arguments, env=None):
        return subprocess.run(
            [sys.executable, "freshBot.py", *arguments],
            cwd=str(PROJECT_ROOT),
            env=env or self.cliEnvironment(),
            capture_output=True,
            text=True,
            timeout=15,
        )

    def addRoundups(self, count):
        with self.admin.cursor() as cursor:
            cursor.execute(
                "INSERT INTO public.roundup(date, status) "
                "SELECT (clock_timestamp() AT TIME ZONE 'America/New_York')::date, NULL "
                "FROM generate_series(1, %s) RETURNING id",
                (count,),
            )
            return [row[0] for row in cursor.fetchall()]

    def addConfig(self, configId, username, subreddit, cadence, dayToPost="daily",
                  enabled=True, delivery="REDDIT"):
        with self.admin.cursor() as cursor:
            cursor.execute(
                "INSERT INTO public.config "
                "(id, username, mail_frequency, mailtime, subreddit, day_to_post, enabled, last_updated) "
                "VALUES (%s, %s, %s, 12, %s, %s, %s, clock_timestamp())",
                (configId, username, cadence, subreddit, dayToPost, enabled),
            )
            cursor.execute(
                "INSERT INTO public.rruser (id, delivery) VALUES (%s, %s)",
                (configId, delivery),
            )
            cursor.execute(
                "INSERT INTO public.rruser_config (rruser_id, config_id) VALUES (%s, %s)",
                (configId, configId),
            )

    def addWaitingRoundup(self, configId, deliveryDate, username, subreddit, cadence,
                          status=None, deliveryConfigId=None):
        with self.admin.cursor() as cursor:
            cursor.execute(
                "INSERT INTO public.roundup "
                "(date, username, subreddit, frequency, config_id, status, delivery_config_id) "
                "VALUES (%s, %s, %s, %s, %s, %s::roundup_status, %s) RETURNING id",
                (deliveryDate, username, subreddit, cadence, configId, status, deliveryConfigId),
            )
            return cursor.fetchone()[0]

    @staticmethod
    def scheduledConfig(configId=17, username="reader", subreddit="python", cadence="daily"):
        return SimpleNamespace(
            config_id=configId,
            username=username,
            subreddit=subreddit,
            frequency=SimpleNamespace(value=cadence),
        )

    @staticmethod
    def scheduledEntity(postId=None, commentId=None):
        return SimpleNamespace(
            id=postId or commentId,
            is_comment=commentId is not None,
            url=None,
            getPostId=lambda: postId,
            getCommentId=lambda: commentId,
        )

    def runConcurrent(self, operations):
        barrier = threading.Barrier(len(operations))
        results = [None] * len(operations)
        errors = [None] * len(operations)

        def run(index, operation):
            try:
                barrier.wait(timeout=5)
                results[index] = operation()
            except Exception as error:
                errors[index] = error

        threads = [
            threading.Thread(target=run, args=(index, operation))
            for index, operation in enumerate(operations)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive(), "concurrent database operation did not finish")
        return results, errors

    def fetchone(self, query, data=None):
        with self.admin.cursor() as cursor:
            cursor.execute(query, data)
            return cursor.fetchone()

    def fetchall(self, query, data=None):
        with self.admin.cursor() as cursor:
            cursor.execute(query, data)
            return cursor.fetchall()

    def installFailingTrigger(self, tableName, event):
        suffix = uuid.uuid4().hex
        functionName = "fail_" + suffix
        triggerName = "fail_" + suffix
        with self.admin.cursor() as cursor:
            cursor.execute(
                f"CREATE FUNCTION public.{functionName}() RETURNS trigger LANGUAGE plpgsql "
                "AS $$ BEGIN RAISE EXCEPTION 'injected boundary failure'; END $$"
            )
            cursor.execute(
                f"CREATE TRIGGER {triggerName} BEFORE {event} ON public.{tableName} "
                f"FOR EACH ROW EXECUTE FUNCTION public.{functionName}()"
            )

        def cleanup():
            with self.admin.cursor() as cursor:
                cursor.execute(
                    f"DROP TRIGGER IF EXISTS {triggerName} ON public.{tableName}"
                )
                cursor.execute(f"DROP FUNCTION IF EXISTS public.{functionName}()")

        self.addCleanup(cleanup)

    def installFailingCommentAssociationTrigger(self):
        suffix = uuid.uuid4().hex
        functionName = "fail_comment_" + suffix
        triggerName = "fail_comment_" + suffix
        with self.admin.cursor() as cursor:
            cursor.execute(
                f"CREATE FUNCTION public.{functionName}() RETURNS trigger LANGUAGE plpgsql "
                "AS $$ BEGIN IF NEW.comment_id IS NOT NULL THEN "
                "RAISE EXCEPTION 'injected comment boundary failure'; END IF; RETURN NEW; END $$"
            )
            cursor.execute(
                f"CREATE TRIGGER {triggerName} BEFORE INSERT ON public.roundup_posts "
                f"FOR EACH ROW EXECUTE FUNCTION public.{functionName}()"
            )

        def cleanup():
            with self.admin.cursor() as cursor:
                cursor.execute(
                    f"DROP TRIGGER IF EXISTS {triggerName} ON public.roundup_posts"
                )
                cursor.execute(f"DROP FUNCTION IF EXISTS public.{functionName}()")

        self.addCleanup(cleanup)

    def installSuppressRoundupUpdateTrigger(self, roundupId):
        suffix = uuid.uuid4().hex
        functionName = "suppress_" + suffix
        triggerName = "suppress_" + suffix
        with self.admin.cursor() as cursor:
            cursor.execute(
                f"CREATE FUNCTION public.{functionName}() RETURNS trigger LANGUAGE plpgsql "
                "AS $$ BEGIN RETURN NULL; END $$"
            )
            cursor.execute(
                f"CREATE TRIGGER {triggerName} BEFORE UPDATE ON public.roundup "
                f"FOR EACH ROW WHEN (OLD.id = {int(roundupId)}) "
                f"EXECUTE FUNCTION public.{functionName}()"
            )

        def cleanup():
            with self.admin.cursor() as cursor:
                cursor.execute(f"DROP TRIGGER IF EXISTS {triggerName} ON public.roundup")
                cursor.execute(f"DROP FUNCTION IF EXISTS public.{functionName}()")

        self.addCleanup(cleanup)

    def assertMigrationRejectsConstraintReplacement(
            self, tableName, constraintName, wrongDefinition, correctDefinition):
        with self.admin.cursor() as cursor:
            cursor.execute(
                f"ALTER TABLE public.{tableName} DROP CONSTRAINT {constraintName}"
            )
            cursor.execute(
                f"ALTER TABLE public.{tableName} ADD CONSTRAINT {constraintName} "
                f"{wrongDefinition}"
            )
        validationConnection = psycopg2.connect(TEST_DSN)
        validationConnection.autocommit = True
        try:
            with self.assertRaises(psycopg2.Error):
                with validationConnection.cursor() as cursor:
                    cursor.execute(self.migrationSql)
        finally:
            validationConnection.close()
            with self.admin.cursor() as cursor:
                cursor.execute(
                    f"ALTER TABLE public.{tableName} DROP CONSTRAINT {constraintName}"
                )
                cursor.execute(
                    f"ALTER TABLE public.{tableName} ADD CONSTRAINT {constraintName} "
                    f"{correctDefinition}"
                )

    def assertMigrationRejectsIndexReplacement(self, wrongDefinition):
        with self.admin.cursor() as cursor:
            cursor.execute("DROP INDEX public.reddit_pm_delivery_fifo_idx")
            cursor.execute(wrongDefinition)
        validationConnection = psycopg2.connect(TEST_DSN)
        validationConnection.autocommit = True
        try:
            with self.assertRaises(psycopg2.Error):
                with validationConnection.cursor() as cursor:
                    cursor.execute(self.migrationSql)
        finally:
            validationConnection.close()
            with self.admin.cursor() as cursor:
                cursor.execute("DROP INDEX public.reddit_pm_delivery_fifo_idx")
                cursor.execute(
                    "CREATE INDEX reddit_pm_delivery_fifo_idx "
                    "ON public.reddit_pm_delivery (enqueued_at, id) "
                    "WHERE state <> 'quarantined'"
                )

    def assertMigrationRejectsDefaultReplacement(self, columnName, wrongDefinition,
                                                  correctDefinition):
        with self.admin.cursor() as cursor:
            cursor.execute(
                f"ALTER TABLE public.reddit_pm_delivery ALTER COLUMN {columnName} "
                f"{wrongDefinition}"
            )
        validationConnection = psycopg2.connect(TEST_DSN)
        validationConnection.autocommit = True
        try:
            with self.assertRaises(psycopg2.Error):
                with validationConnection.cursor() as cursor:
                    cursor.execute(self.migrationSql)
        finally:
            validationConnection.close()
            with self.admin.cursor() as cursor:
                cursor.execute(
                    f"ALTER TABLE public.reddit_pm_delivery ALTER COLUMN {columnName} "
                    f"{correctDefinition}"
                )

    def testMigrationRejectsSameNameDifferentCheckDefinitions(self):
        cases = [
            (
                "reddit_pm_delivery_cadence_check",
                "CHECK (cadence IN ('daily', 'weekly'))",
                "CHECK (cadence IN ('daily', 'weekly', 'mixed'))",
            ),
            (
                "reddit_pm_delivery_success_status_check",
                "CHECK (success_roundup_status = 'good')",
                "CHECK (success_roundup_status IN ('good', 'super_good'))",
            ),
            (
                "reddit_pm_delivery_state_check",
                "CHECK (state IN ('pending', 'claimed', 'quarantined'))",
                "CHECK (state IN ('pending', 'claimed', 'finalizing', 'retryable', 'quarantined'))",
            ),
            (
                "reddit_pm_delivery_attempt_count_check",
                "CHECK (attempt_count BETWEEN 0 AND 4)",
                "CHECK (attempt_count BETWEEN 0 AND 3)",
            ),
            (
                "reddit_pm_delivery_rate_limit_count_check",
                "CHECK (rate_limit_count > 0)",
                "CHECK (rate_limit_count >= 0)",
            ),
            (
                "reddit_pm_delivery_claim_check",
                "CHECK ((state = 'claimed') = (owner_token IS NOT NULL))",
                "CHECK (((state = 'claimed' OR state = 'finalizing') "
                "AND owner_token IS NOT NULL AND claim_expires_at IS NOT NULL) OR "
                "((state <> 'claimed' AND state <> 'finalizing') "
                "AND owner_token IS NULL AND claim_expires_at IS NULL))",
            ),
            (
                "reddit_pm_delivery_finalization_check",
                "CHECK (finalization_outcome IS NULL)",
                "CHECK ((state = 'finalizing' AND finalization_outcome IN "
                "('accepted', 'noexist', 'whitelist', 'invalid_user', 'empty')) OR "
                "(state <> 'finalizing' AND finalization_outcome IS NULL))",
            ),
            (
                "reddit_pm_delivery_failure_check",
                "CHECK (last_failure_kind IS NULL OR last_failure_at IS NOT NULL)",
                "CHECK ((last_failure_kind IS NULL AND last_failure_at IS NULL) OR "
                "(last_failure_kind IN ('rate_limit', 'http_429', 'reddit_ratelimit', "
                "'transient', 'indeterminate', 'server_error', 'transport_failure', "
                "'reddit_api_error', 'reddit_http_error', 'reddit_client_error', 'takeover') "
                "AND last_failure_at IS NOT NULL))",
            ),
            (
                "reddit_pm_delivery_quarantine_check",
                "CHECK (state <> 'quarantined' OR quarantined_at IS NOT NULL)",
                "CHECK ((state = 'quarantined' AND attempt_count = 3 "
                "AND quarantined_at IS NOT NULL) OR "
                "(state <> 'quarantined' AND quarantined_at IS NULL))",
            ),
        ]
        for constraintName, wrongDefinition, correctDefinition in cases:
            with self.subTest(constraintName=constraintName):
                self.assertMigrationRejectsConstraintReplacement(
                    "reddit_pm_delivery", constraintName, wrongDefinition, correctDefinition
                )

    def testMigrationRejectsSameNameDifferentKeyAndForeignKeyDefinitions(self):
        cases = [
            (
                "reddit_pm_delivery_roundup_pkey",
                "PRIMARY KEY (roundup_id, delivery_id)",
                "PRIMARY KEY (delivery_id, roundup_id)",
            ),
            (
                "reddit_pm_delivery_roundup_roundup_key",
                "UNIQUE (delivery_id, roundup_id)",
                "UNIQUE (roundup_id)",
            ),
            (
                "reddit_pm_delivery_roundup_delivery_fkey",
                "FOREIGN KEY (delivery_id) REFERENCES public.reddit_pm_delivery(id) "
                "ON DELETE NO ACTION",
                "FOREIGN KEY (delivery_id) REFERENCES public.reddit_pm_delivery(id) "
                "ON DELETE CASCADE",
            ),
            (
                "reddit_pm_delivery_roundup_roundup_fkey",
                "FOREIGN KEY (roundup_id) REFERENCES public.roundup(id) ON DELETE CASCADE",
                "FOREIGN KEY (roundup_id) REFERENCES public.roundup(id) ON DELETE NO ACTION",
            ),
        ]
        for constraintName, wrongDefinition, correctDefinition in cases:
            with self.subTest(constraintName=constraintName):
                self.assertMigrationRejectsConstraintReplacement(
                    "reddit_pm_delivery_roundup", constraintName,
                    wrongDefinition, correctDefinition,
                )

    def testMigrationRejectsUnexpectedBehaviorChangingConstraints(self):
        cases = (
            (
                "reddit_pm_delivery",
                "reddit_pm_delivery_unexpected_recipient_check",
                "CHECK (recipient <> '')",
            ),
            (
                "reddit_pm_delivery_roundup",
                "reddit_pm_delivery_roundup_unexpected_order_check",
                "CHECK (delivery_id > 0)",
            ),
        )
        for tableName, constraintName, definition in cases:
            with self.subTest(tableName=tableName):
                with self.admin.cursor() as cursor:
                    cursor.execute(
                        f"ALTER TABLE public.{tableName} ADD CONSTRAINT {constraintName} "
                        f"{definition}"
                    )
                connection = psycopg2.connect(TEST_DSN)
                connection.autocommit = True
                try:
                    with self.assertRaises(psycopg2.Error):
                        with connection.cursor() as cursor:
                            cursor.execute(self.migrationSql)
                finally:
                    connection.close()
                    with self.admin.cursor() as cursor:
                        cursor.execute(
                            f"ALTER TABLE public.{tableName} DROP CONSTRAINT {constraintName}"
                        )

    def testMigrationRejectsSameNameDifferentFifoIndexDefinition(self):
        wrongDefinitions = [
            "CREATE INDEX reddit_pm_delivery_fifo_idx "
            "ON public.reddit_pm_delivery (id, enqueued_at) "
            "WHERE state <> 'quarantined'",
            "CREATE INDEX reddit_pm_delivery_fifo_idx "
            "ON public.reddit_pm_delivery (enqueued_at, id) INCLUDE (state) "
            "WHERE state <> 'quarantined'",
        ]
        for wrongDefinition in wrongDefinitions:
            with self.subTest(wrongDefinition=wrongDefinition):
                self.assertMigrationRejectsIndexReplacement(wrongDefinition)

    def testMigrationDefinitionValidationIsStableAcrossSessionSearchPath(self):
        connection = psycopg2.connect(TEST_DSN)
        connection.autocommit = True
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET search_path = pg_catalog")
                cursor.execute(self.migrationSql)
        finally:
            connection.close()

    def testMigrationRejectsMissingOrChangedBehaviorBearingDefaults(self):
        cases = (
            ("id", "DROP DEFAULT",
             "SET DEFAULT nextval('public.reddit_pm_delivery_id_seq'::regclass)"),
            ("state", "DROP DEFAULT", "SET DEFAULT 'pending'::text"),
            ("enqueued_at", "SET DEFAULT CURRENT_TIMESTAMP",
             "SET DEFAULT clock_timestamp()"),
            ("next_attempt_at", "DROP DEFAULT", "SET DEFAULT clock_timestamp()"),
            ("attempt_count", "SET DEFAULT 1", "SET DEFAULT 0"),
            ("rate_limit_count", "DROP DEFAULT", "SET DEFAULT 0"),
        )
        for columnName, wrongDefinition, correctDefinition in cases:
            with self.subTest(columnName=columnName):
                self.assertMigrationRejectsDefaultReplacement(
                    columnName, wrongDefinition, correctDefinition
                )

    def testFailureConstraintRejectsBothHalfNullPairs(self):
        with self.admin.cursor() as cursor:
            cursor.execute(
                "INSERT INTO public.reddit_pm_delivery "
                "(recipient, subject, body, cadence, success_roundup_status, "
                "expected_roundup_count) "
                "VALUES ('reader', 'subject', 'body', 'daily', 'good', 1) RETURNING id"
            )
            deliveryId = cursor.fetchone()[0]
        invalidUpdates = (
            "last_failure_kind = NULL, last_failure_at = clock_timestamp()",
            "last_failure_kind = 'transient', last_failure_at = NULL",
        )
        for update in invalidUpdates:
            with self.subTest(update=update), self.assertRaises(psycopg2.errors.CheckViolation):
                with self.admin.cursor() as cursor:
                    cursor.execute(
                        f"UPDATE public.reddit_pm_delivery SET {update} WHERE id = %s",
                        (deliveryId,),
                    )

    def testTransactionLocalSettingsResetAndQueueWorksFromPgCatalogSearchPath(self):
        connection = psycopg2.connect(TEST_DSN)
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute("SET search_path = pg_catalog")
        store = RedditPmDeliveryStore(
            connection, lockTimeoutMs=2100, statementTimeoutMs=31000,
            idleTransactionTimeoutMs=32000,
        )
        self.addCleanup(store.close)
        cursor = connection.cursor()
        self.addCleanup(cursor.close)

        store._begin(cursor)
        cursor.execute(
            "SELECT current_setting('search_path'), current_setting('lock_timeout'), "
            "current_setting('statement_timeout'), "
            "current_setting('idle_in_transaction_session_timeout')"
        )
        self.assertEqual(
            ("public,pg_catalog", "2100ms", "31s", "32s"), cursor.fetchone()
        )
        connection.commit()
        cursor.execute(
            "SELECT current_setting('search_path'), current_setting('lock_timeout'), "
            "current_setting('statement_timeout'), "
            "current_setting('idle_in_transaction_session_timeout')"
        )
        self.assertEqual(("pg_catalog", "0", "0", "0"), cursor.fetchone())

        roundupId = self.addRoundups(1)[0]
        delivery = store.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        claim = store.claimHead()
        self.markAndFinalize(store, claim, "accepted", 1)
        cursor.execute("SHOW search_path")
        self.assertEqual(("pg_catalog",), cursor.fetchone())
        self.assertEqual(("good",), self.fetchone(
            "SELECT status::text FROM public.roundup WHERE id = %s", (roundupId,)
        ))

        store._begin(cursor)
        cursor.execute("SHOW search_path")
        self.assertEqual(("public,pg_catalog",), cursor.fetchone())
        connection.rollback()
        cursor.execute(
            "SELECT current_setting('search_path'), current_setting('lock_timeout'), "
            "current_setting('statement_timeout'), "
            "current_setting('idle_in_transaction_session_timeout')"
        )
        self.assertEqual(("pg_catalog", "0", "0", "0"), cursor.fetchone())

    def testLongRoundupTransactionsWorkFromPgCatalogAndResetSettings(self):
        deliveryDate = self.deliveryDate
        self.addConfig(301, "sweep-reader", "python", "daily")
        self.addWaitingRoundup(
            301, deliveryDate, "sweep-reader", "python", "daily"
        )
        self.addConfig(302, "reconcile-reader", "ruby", "daily")
        reconcileId = self.addWaitingRoundup(
            302, deliveryDate, "reconcile-reader", "ruby", "daily"
        )
        connection = psycopg2.connect(TEST_DSN)
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute("SET search_path = pg_catalog")
        store = RedditPmDeliveryStore(connection)
        self.addCleanup(store.close)

        swept = store.enqueueReadyLongRoundupBatches(deliveryDate)
        self.assertEqual(2, swept["created"])
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_setting('search_path'), current_setting('lock_timeout'), "
                "current_setting('statement_timeout'), "
                "current_setting('idle_in_transaction_session_timeout')"
            )
            self.assertEqual(("pg_catalog", "0", "0", "0"), cursor.fetchone())

        with self.admin.cursor() as cursor:
            cursor.execute(
                "DELETE FROM public.reddit_pm_delivery WHERE recipient = 'reconcile-reader'"
            )
        preview = store.reconcileLongRoundupCutover(
            "preview", deliveryDate, "daily", reconcileId - 1, [], 12
        )
        self.assertEqual(1, preview["created_candidates"])
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_setting('search_path'), current_setting('lock_timeout'), "
                "current_setting('statement_timeout'), "
                "current_setting('idle_in_transaction_session_timeout')"
            )
            self.assertEqual(("pg_catalog", "0", "0", "0"), cursor.fetchone())

    def testRuntimeWorkerRoleHasCrudAndSequenceAccessWhilePublicDoesNot(self):
        roundupId = self.addRoundups(1)[0]
        workerConnection = psycopg2.connect(TEST_DSN, user="summarybot_worker")
        try:
            with workerConnection.cursor() as cursor:
                cursor.execute("SELECT nextval('public.reddit_pm_delivery_id_seq')")
                sequenceValue = cursor.fetchone()[0]
                cursor.execute("SELECT last_value FROM public.reddit_pm_delivery_id_seq")
                self.assertEqual(sequenceValue, cursor.fetchone()[0])
                cursor.execute(
                    "SELECT setval('public.reddit_pm_delivery_id_seq', %s, true)",
                    (sequenceValue,),
                )
                cursor.execute(
                    "INSERT INTO public.reddit_pm_delivery "
                    "(recipient, subject, body, cadence, success_roundup_status, "
                    "expected_roundup_count) "
                    "VALUES ('reader', 'subject', 'body', 'daily', 'good', 1) RETURNING id"
                )
                deliveryId = cursor.fetchone()[0]
                cursor.execute(
                    "INSERT INTO public.reddit_pm_delivery_roundup (delivery_id, roundup_id) "
                    "VALUES (%s, %s)",
                    (deliveryId, roundupId),
                )
                cursor.execute(
                    "UPDATE public.reddit_pm_delivery SET rate_limit_count = 1 "
                    "WHERE id = %s RETURNING rate_limit_count",
                    (deliveryId,),
                )
                self.assertEqual(1, cursor.fetchone()[0])
                cursor.execute(
                    "SELECT count(*) FROM public.reddit_pm_delivery_roundup "
                    "WHERE delivery_id = %s",
                    (deliveryId,),
                )
                self.assertEqual(1, cursor.fetchone()[0])
                cursor.execute(
                    "DELETE FROM public.reddit_pm_delivery WHERE id = %s RETURNING id",
                    (deliveryId,),
                )
                self.assertEqual(deliveryId, cursor.fetchone()[0])
            workerConnection.commit()
        finally:
            workerConnection.close()

        self.assertEqual(
            (0,),
            self.fetchone(
                "SELECT count(*) FROM information_schema.table_privileges "
                "WHERE table_schema = 'public' "
                "AND table_name IN ('reddit_pm_delivery', 'reddit_pm_delivery_roundup') "
                "AND grantee = 'PUBLIC'"
            ),
        )
        self.assertEqual(
            (0,),
            self.fetchone(
                "SELECT count(*) FROM information_schema.usage_privileges "
                "WHERE object_schema = 'public' "
                "AND object_name = 'reddit_pm_delivery_id_seq' "
                "AND grantee = 'PUBLIC'"
            ),
        )

        outsider = "queue_outsider_" + uuid.uuid4().hex[:8]
        with self.admin.cursor() as cursor:
            cursor.execute(f"CREATE ROLE {outsider} LOGIN")
        outsiderConnection = psycopg2.connect(TEST_DSN, user=outsider)
        try:
            with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                with outsiderConnection.cursor() as cursor:
                    cursor.execute("SELECT count(*) FROM public.reddit_pm_delivery")
        finally:
            outsiderConnection.rollback()
            outsiderConnection.close()
            with self.admin.cursor() as cursor:
                cursor.execute(f"DROP ROLE {outsider}")

    def testNonexistentRoundupIdsDoNotCreateQueueWork(self):
        store = self.store()

        with self.assertRaises(DeliveryConflict):
            store.enqueueDelivery(
                "reader", "subject", "body", "daily", "good", [999999]
            )

        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
        self.assertEqual(
            (0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery_roundup")
        )

    def testScheduledOrdinaryHandoffPersistsImmutableSnapshotAndAssociationsAtomically(self):
        store = self.store()
        config = self.scheduledConfig()
        postMatcher = type("Matcher", (), {"matcher_id": 23})()
        commentMatcher = type("Matcher", (), {"matcher_id": 29})()

        result = store.persistScheduledRoundup(
            config=config,
            matchingPosts={postMatcher: [self.scheduledEntity(postId="post-1")]},
            matchingComments={commentMatcher: [self.scheduledEntity(commentId="comment-1")]},
            recipient="reader",
            subject="subject snapshot",
            bodyFactory=lambda roundupId: "body snapshot " + str(roundupId),
            cadence="daily",
            successRoundupStatus="good",
        )

        config.username = "changed"
        config.subreddit = "changed"
        config.frequency.value = "weekly"
        config.delivery_method = "email"
        self.assertEqual("enqueued", result["kind"])
        self.assertEqual(
            ("reader", "subject snapshot", "body snapshot " + str(result["roundupId"]),
             "daily", "pending"),
            self.fetchone(
                "SELECT recipient, subject, body, cadence, state "
                "FROM public.reddit_pm_delivery WHERE id = %s",
                (result["deliveryId"],),
            ),
        )
        self.assertEqual(
            (None,),
            self.fetchone(
                "SELECT status::text FROM public.roundup WHERE id = %s",
                (result["roundupId"],),
            ),
        )
        self.assertEqual(
            [("post-1", None), (None, "comment-1")],
            self.fetchall(
                "SELECT post_id, comment_id FROM public.roundup_posts ORDER BY matcher_id"
            ),
        )
        self.assertEqual(
            (result["deliveryId"], result["roundupId"]),
            self.fetchone(
                "SELECT delivery_id, roundup_id FROM public.reddit_pm_delivery_roundup"
            ),
        )

    def testScheduledHandoffPersistsCapturedDeliveryDateAcrossHostDateRollover(self):
        capturedDate = datetime.date.today() + datetime.timedelta(days=1)
        self.assertNotEqual(datetime.date.today(), capturedDate)
        store = self.store()

        result = store.persistScheduledRoundup(
            config=self.scheduledConfig(configId=171),
            matchingPosts={}, matchingComments={}, recipient="reader",
            subject="captured date", bodyFactory=lambda roundupId: "body",
            cadence="daily", successRoundupStatus="good",
            deliveryDate=capturedDate,
        )

        self.assertEqual(
            (capturedDate,),
            self.fetchone(
                "SELECT date FROM public.roundup WHERE id = %s", (result["roundupId"],)
            ),
        )

    def testConcurrentScheduledProducerRerunResolvesOneActiveDelivery(self):
        firstStore = self.store()
        secondStore = self.store()
        config = self.scheduledConfig(configId=18)

        def handoff(store):
            return store.persistScheduledRoundup(
                config=config,
                matchingPosts={},
                matchingComments={},
                recipient="reader",
                subject="subject snapshot",
                bodyFactory=lambda roundupId: "body snapshot " + str(roundupId),
                cadence="daily",
                successRoundupStatus="good",
            )

        results, errors = self.runConcurrent([
            lambda: handoff(firstStore),
            lambda: handoff(secondStore),
        ])

        self.assertEqual([None, None], errors)
        self.assertEqual(results[0]["roundupId"], results[1]["roundupId"])
        self.assertEqual(results[0]["deliveryId"], results[1]["deliveryId"])
        self.assertEqual({False, True}, {results[0]["existing"], results[1]["existing"]})
        self.assertEqual((1,), self.fetchone("SELECT count(*) FROM public.roundup"))
        self.assertEqual((1,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
        self.assertEqual(
            (1,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery_roundup")
        )

    def testConcurrentEmptyRerunsPreserveExistingActiveDelivery(self):
        deliveryDate = datetime.date.today() + datetime.timedelta(days=1)
        config = self.scheduledConfig(configId=181)
        setup = self.store()
        active = setup.persistScheduledRoundup(
            config=config, matchingPosts={}, matchingComments={}, recipient="reader",
            subject="subject snapshot", bodyFactory=lambda roundupId: "body snapshot",
            cadence="daily", successRoundupStatus="good", deliveryDate=deliveryDate,
        )
        firstStore = self.store()
        secondStore = self.store()

        def emptyRerun(store):
            return store.persistScheduledRoundup(
                config=config, matchingPosts={}, matchingComments={}, recipient="reader",
                subject="subject snapshot", bodyFactory=lambda roundupId: None,
                cadence="daily", successRoundupStatus="good", deliveryDate=deliveryDate,
            )

        results, errors = self.runConcurrent([
            lambda: emptyRerun(firstStore), lambda: emptyRerun(secondStore),
        ])

        self.assertEqual([None, None], errors)
        self.assertEqual({active["deliveryId"]}, {result["deliveryId"] for result in results})
        self.assertEqual({"enqueued"}, {result["kind"] for result in results})
        self.assertEqual((None,), self.fetchone(
            "SELECT status::text FROM public.roundup WHERE id = %s", (active["roundupId"],)
        ))
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.sent_messages"))
        self.assertEqual((1,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))

    def testOrphanedNullStatusRoundupIsNotSilentlyRepairedByScheduledProducer(self):
        config = self.scheduledConfig(configId=19)
        with self.admin.cursor() as cursor:
            cursor.execute(
                "INSERT INTO public.roundup "
                "(date, username, subreddit, frequency, config_id, status) "
                "VALUES (CURRENT_DATE, 'reader', 'python', 'daily', %s, NULL) RETURNING id",
                (config.config_id,),
            )
            orphanId = cursor.fetchone()[0]

        store = self.store()
        with self.assertRaises(DeliveryConflict):
            store.persistScheduledRoundup(
                config=config,
                matchingPosts={},
                matchingComments={},
                recipient="reader",
                subject="subject snapshot",
                bodyFactory=lambda roundupId: "body snapshot " + str(roundupId),
                cadence="daily",
                successRoundupStatus="good",
            )

        self.assertEqual((orphanId, None), self.fetchone(
            "SELECT id, status::text FROM public.roundup WHERE id = %s", (orphanId,)
        ))
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))

    def testScheduledEmptyRoundupKeepsTerminalBehaviorWithoutQueueWork(self):
        store = self.store()
        result = store.persistScheduledRoundup(
            config=self.scheduledConfig(configId=20),
            matchingPosts={},
            matchingComments={},
            recipient="reader",
            subject="empty subject",
            bodyFactory=lambda roundupId: None,
            cadence="daily",
            successRoundupStatus="good",
        )

        self.assertEqual("empty", result["kind"])
        self.assertEqual(("empty",), self.fetchone(
            "SELECT status::text FROM public.roundup WHERE id = %s", (result["roundupId"],)
        ))
        self.assertEqual(("reader", "empty empty subject"), self.fetchone(
            "SELECT username, subject FROM public.sent_messages"
        ))
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))

    def testScheduledLongRoundupRemainsWaitingWithoutOrdinaryQueueWork(self):
        store = self.store()
        result = store.persistScheduledRoundup(
            config=self.scheduledConfig(configId=21),
            matchingPosts={},
            matchingComments={},
            recipient="reader",
            subject="long subject",
            bodyFactory=lambda roundupId: "x" * (10000 + 1),
            cadence="weekly",
            successRoundupStatus="good",
        )

        self.assertEqual("long_waiting", result["kind"])
        self.assertEqual((None,), self.fetchone(
            "SELECT status::text FROM public.roundup WHERE id = %s", (result["roundupId"],)
        ))
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
        self.assertEqual(
            (0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery_roundup")
        )

    def testScheduledLongBodiesRemainWaitingThenSweepCreatesOneCompleteBatch(self):
        deliveryDate = datetime.date.today()
        scheduledDay = deliveryDate.strftime("%A").lower()
        self.addConfig(22, "reader", "zeta", "daily")
        self.addConfig(23, "reader", "alpha", "weekly", dayToPost=scheduledDay)
        store = self.store()

        daily = store.persistScheduledRoundup(
            config=self.scheduledConfig(22, "reader", "zeta", "daily"),
            matchingPosts={},
            matchingComments={},
            recipient="reader",
            subject="daily long subject",
            bodyFactory=lambda roundupId: "x" * 10001,
            cadence="daily",
            successRoundupStatus="good",
        )
        weekly = store.persistScheduledRoundup(
            config=self.scheduledConfig(23, "reader", "alpha", "weekly"),
            matchingPosts={},
            matchingComments={},
            recipient="reader",
            subject="weekly long subject",
            bodyFactory=lambda roundupId: "y" * 10001,
            cadence="weekly",
            successRoundupStatus="good",
        )

        self.assertEqual("long_waiting", daily["kind"])
        self.assertEqual("long_waiting", weekly["kind"])
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
        with patch("reddit.post_to_reddit.sendMessageToRedditor") as sendMessage, \
                patch("time.sleep") as sleep:
            swept = store.enqueueReadyLongRoundupBatches(deliveryDate)

        self.assertEqual(1, swept["created"])
        sendMessage.assert_not_called()
        sleep.assert_not_called()
        roundupIds = sorted([daily["roundupId"], weekly["roundupId"]])
        self.assertEqual(
            [(roundupId,) for roundupId in roundupIds],
            self.fetchall(
                "SELECT roundup_id FROM public.reddit_pm_delivery_roundup ORDER BY roundup_id"
            ),
        )
        self.assertEqual(
            [(roundupId, None) for roundupId in roundupIds],
            self.fetchall("SELECT id, status::text FROM public.roundup ORDER BY id"),
        )

    def testLongSweepAllExpectedCreatesOneImmutableMixedLinkBatch(self):
        deliveryDate = self.deliveryDate
        self.addConfig(31, "reader", "zeta", "daily")
        self.addConfig(32, "reader", "alpha", "weekly", dayToPost=deliveryDate.strftime("%A").lower())
        dailyId = self.addWaitingRoundup(31, deliveryDate, "reader", "zeta", "daily")
        weeklyId = self.addWaitingRoundup(32, deliveryDate, "reader", "alpha", "weekly")
        store = self.store()

        result = store.enqueueReadyLongRoundupBatches(deliveryDate)

        self.assertEqual(1, result["created"])
        self.assertEqual(0, result["failed"])
        expectedRoundups = [
            SentRoundup((dailyId, "zeta", "daily", None)),
            SentRoundup((weeklyId, "alpha", "weekly", None)),
        ]
        self.assertEqual(
            ("reader", renderRoundupLinksSubject(2, deliveryDate),
             renderRoundupLinksMessage(expectedRoundups), "mixed", "super_good", "pending"),
            self.fetchone(
                "SELECT recipient, subject, body, cadence, success_roundup_status::text, state "
                "FROM public.reddit_pm_delivery"
            ),
        )
        self.assertEqual(
            [(dailyId,), (weeklyId,)],
            self.fetchall(
                "SELECT roundup_id FROM public.reddit_pm_delivery_roundup ORDER BY roundup_id"
            ),
        )
        self.assertEqual(
            [(dailyId, "daily", None), (weeklyId, "weekly", None)],
            self.fetchall(
                "SELECT id, frequency, status::text FROM public.roundup ORDER BY id"
            ),
        )

    def testLongSweepExcludesNonNullDeliveryConfigProvenanceFromBatchAndFinalization(self):
        deliveryDate = self.deliveryDate
        eligibleIds = []
        for configId in range(330, 335):
            subreddit = "eligible-{0}".format(configId)
            self.addConfig(configId, "reader", subreddit, "daily")
            eligibleIds.append(self.addWaitingRoundup(
                configId, deliveryDate, "reader", subreddit, "daily"
            ))
        self.addConfig(335, "reader", "forced", "daily")
        forcedId = self.addWaitingRoundup(
            335, deliveryDate, "reader", "forced", "daily", deliveryConfigId=999
        )
        store = self.store()

        result = store.enqueueReadyLongRoundupBatches(deliveryDate)

        self.assertEqual(1, result["created"])
        self.assertEqual(
            [(roundupId,) for roundupId in eligibleIds],
            self.fetchall(
                "SELECT roundup_id FROM public.reddit_pm_delivery_roundup ORDER BY roundup_id"
            ),
        )
        claim = store.claimHead()
        self.markAndFinalize(store, claim, "accepted", len(eligibleIds))
        self.assertEqual(
            [(roundupId, "super_good") for roundupId in eligibleIds] + [(forcedId, None)],
            self.fetchall("SELECT id, status::text FROM public.roundup ORDER BY id"),
        )

    def testLongSweepGateAndLaterReadyRowsCreateSeparateCompleteBatches(self):
        deliveryDate = self.deliveryDate
        for configId in range(70, 80):
            self.addConfig(configId, "reader", f"sub-{configId}", "daily")
        firstIds = [
            self.addWaitingRoundup(
                configId, deliveryDate, "reader", f"sub-{configId}", "daily"
            )
            for configId in range(70, 74)
        ]
        store = self.store()

        belowGate = store.enqueueReadyLongRoundupBatches(deliveryDate)
        self.assertEqual(1, belowGate["skipped"])
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))

        firstIds.append(
            self.addWaitingRoundup(74, deliveryDate, "reader", "sub-74", "daily")
        )
        firstBatch = store.enqueueReadyLongRoundupBatches(deliveryDate)
        self.assertEqual(1, firstBatch["created"])

        laterIds = [
            self.addWaitingRoundup(
                configId, deliveryDate, "reader", f"sub-{configId}", "daily"
            )
            for configId in range(75, 80)
        ]
        laterBatch = store.enqueueReadyLongRoundupBatches(deliveryDate)
        self.assertEqual(1, laterBatch["created"])
        self.assertEqual((2,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
        self.assertEqual(
            [(roundupId,) for roundupId in sorted(firstIds + laterIds)],
            self.fetchall(
                "SELECT roundup_id FROM public.reddit_pm_delivery_roundup ORDER BY roundup_id"
            ),
        )

    def testLongSweepCountsEligibleActiveAndFinalizedRoundupsTowardReadiness(self):
        deliveryDate = self.deliveryDate
        store = self.store()
        for state in ("active", "finalized"):
            with self.subTest(state=state):
                with self.admin.cursor() as cursor:
                    cursor.execute(
                        "TRUNCATE public.reddit_pm_delivery_roundup, public.reddit_pm_delivery, "
                        "public.sent_messages, public.roundup, public.rruser_config, "
                        "public.rruser, public.config RESTART IDENTITY CASCADE"
                    )
                self.addConfig(70, "reader", "handled", "daily")
                self.addConfig(71, "reader", "new", "daily")
                handledId = self.addWaitingRoundup(
                    70, deliveryDate, "reader", "handled", "daily",
                    status="good" if state == "finalized" else None,
                )
                newId = self.addWaitingRoundup(
                    71, deliveryDate, "reader", "new", "daily"
                )
                if state == "active":
                    store.enqueueDelivery(
                        "reader", "handled", "handled body", "daily", "good", [handledId]
                    )

                result = store.enqueueReadyLongRoundupBatches(deliveryDate)

                self.assertEqual(1, result["created"])
                self.assertEqual(
                    [(newId,)],
                    self.fetchall(
                        "SELECT association.roundup_id "
                        "FROM public.reddit_pm_delivery_roundup association "
                        "JOIN public.reddit_pm_delivery delivery "
                        "ON delivery.id = association.delivery_id "
                        "WHERE delivery.subject <> 'handled'"
                    ),
                )
                handledStatus = "good" if state == "finalized" else None
                self.assertEqual(
                    (handledStatus,),
                    self.fetchone(
                        "SELECT status::text FROM public.roundup WHERE id = %s", (handledId,)
                    ),
                )

    def testConcurrentLongSweepProducesOneCompleteBatchOrTypedConflict(self):
        deliveryDate = self.deliveryDate
        self.addConfig(81, "reader", "one", "daily")
        self.addConfig(82, "reader", "two", "daily")
        roundupIds = [
            self.addWaitingRoundup(81, deliveryDate, "reader", "one", "daily"),
            self.addWaitingRoundup(82, deliveryDate, "reader", "two", "daily"),
        ]
        firstStore = self.store()
        secondStore = self.store()

        results, errors = self.runConcurrent([
            lambda: firstStore.enqueueReadyLongRoundupBatches(deliveryDate),
            lambda: secondStore.enqueueReadyLongRoundupBatches(deliveryDate),
        ])

        self.assertEqual(1, sum(bool(result and result["created"] == 1) for result in results))
        for error in errors:
            if error is not None:
                self.assertIsInstance(error, LongRoundupBatchFailure)
                self.assertTrue(any(
                    isinstance(failure, LongRoundupSelectionConflict)
                    for failure in error.failures
                ))
        self.assertEqual((1,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
        self.assertEqual(
            [(roundupId,) for roundupId in roundupIds],
            self.fetchall(
                "SELECT roundup_id FROM public.reddit_pm_delivery_roundup ORDER BY roundup_id"
            ),
        )

    def testCutoverPreviewExecuteAllowlistBoundaryAndRerunAreIdempotent(self):
        deliveryDate = self.deliveryDate
        self.addConfig(41, "pre-reader", "pre", "daily")
        preId = self.addWaitingRoundup(41, deliveryDate, "pre-reader", "pre", "daily")
        self.addConfig(42, "post-reader", "post", "daily")
        postId = self.addWaitingRoundup(42, deliveryDate, "post-reader", "post", "daily")
        self.assertEqual(preId + 1, postId)
        store = self.store()

        preview = store.reconcileLongRoundupCutover(
            "preview", deliveryDate, "daily", preId, [], 12
        )

        self.assertEqual(1, preview["created_candidates"])
        self.assertEqual(1, preview["excluded"])
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))

        executed = store.reconcileLongRoundupCutover(
            "execute", deliveryDate, "daily", preId, [], 12
        )
        self.assertEqual(1, executed["created"])
        self.assertEqual(
            [(postId,)],
            self.fetchall("SELECT roundup_id FROM public.reddit_pm_delivery_roundup"),
        )

        rerun = store.reconcileLongRoundupCutover(
            "execute", deliveryDate, "daily", preId, [], 12
        )
        self.assertEqual(0, rerun["created"])
        self.assertEqual(1, rerun["already_active"])

        approved = store.reconcileLongRoundupCutover(
            "execute", deliveryDate, "daily", preId, [preId], 12
        )
        self.assertEqual(1, approved["created"])
        self.assertEqual(
            [(preId,), (postId,)],
            self.fetchall(
                "SELECT roundup_id FROM public.reddit_pm_delivery_roundup ORDER BY roundup_id"
            ),
        )

    def testCutoverPreviewClassifiesExclusionsAndAmbiguityWithoutWrites(self):
        deliveryDate = self.deliveryDate
        self.addConfig(50, "outside", "outside", "daily")
        outsideId = self.addWaitingRoundup(
            50, deliveryDate - datetime.timedelta(days=1), "outside", "outside", "daily"
        )
        self.assertEqual(1, outsideId)

        self.addConfig(51, "active", "active", "daily")
        activeId = self.addWaitingRoundup(51, deliveryDate, "active", "active", "daily")
        store = self.store()
        store.enqueueDelivery("active", "subject", "body", "daily", "good", [activeId])

        self.addConfig(52, "finalized", "finalized", "daily")
        self.addWaitingRoundup(
            52, deliveryDate, "finalized", "finalized", "daily", status="good"
        )
        self.addConfig(53, "email", "email", "daily", delivery="EMAIL")
        self.addWaitingRoundup(53, deliveryDate, "email", "email", "daily")
        premadeUser = "source_PREMADEUSERNAME_DEFINITELYUNIQUE"
        self.addConfig(54, premadeUser, "premade", "daily")
        self.addWaitingRoundup(54, deliveryDate, premadeUser, "premade", "daily")
        with self.admin.cursor() as cursor:
            cursor.execute(
                "INSERT INTO public.moderator_config (config_id, subreddit) VALUES (54, 'premade')"
            )

        self.addConfig(55, "deleted", "deleted", "daily")
        self.addWaitingRoundup(55, deliveryDate, "deleted", "deleted", "daily")
        with self.admin.cursor() as cursor:
            cursor.execute("DELETE FROM public.config WHERE id = 55")

        self.addConfig(56, "edited", "original", "daily")
        self.addWaitingRoundup(56, deliveryDate, "edited", "changed", "daily")
        self.addConfig(57, "force", "force", "daily")
        self.addWaitingRoundup(
            57, deliveryDate, "force", "force", "daily", deliveryConfigId=57
        )
        self.addConfig(58, "ambiguous", "one", "daily")
        self.addConfig(59, "ambiguous", "two", "daily")
        self.addWaitingRoundup(58, deliveryDate, "ambiguous", "one", "daily")

        beforeDeliveries = self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery")
        preview = store.reconcileLongRoundupCutover(
            "preview", deliveryDate, "daily", outsideId, [outsideId], 12
        )

        self.assertEqual(1, preview["already_active"])
        self.assertEqual(1, preview["finalized"])
        self.assertEqual(6, preview["excluded"])
        self.assertEqual(1, preview["ambiguous"])
        self.assertEqual(0, preview["created_candidates"])
        self.assertEqual(beforeDeliveries, self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))

    def testCutoverCensusCountsEligibleHandledRoundupsWithoutReassociation(self):
        deliveryDate = self.deliveryDate
        store = self.store()
        for state in ("active", "finalized"):
            with self.subTest(state=state):
                with self.admin.cursor() as cursor:
                    cursor.execute(
                        "TRUNCATE public.reddit_pm_delivery_roundup, public.reddit_pm_delivery, "
                        "public.sent_messages, public.roundup, public.rruser_config, "
                        "public.rruser, public.config RESTART IDENTITY CASCADE"
                    )
                self.addConfig(60, "reader", "handled", "daily")
                self.addConfig(61, "reader", "new", "daily")
                handledId = self.addWaitingRoundup(
                    60, deliveryDate, "reader", "handled", "daily",
                    status="good" if state == "finalized" else None,
                )
                newId = self.addWaitingRoundup(
                    61, deliveryDate, "reader", "new", "daily"
                )
                if state == "active":
                    store.enqueueDelivery(
                        "reader", "handled", "handled body", "daily", "good", [handledId]
                    )

                preview = store.reconcileLongRoundupCutover(
                    "preview", deliveryDate, "daily", 1, [], 12
                )
                executed = store.reconcileLongRoundupCutover(
                    "execute", deliveryDate, "daily", 1, [], 12
                )

                self.assertEqual(0, preview["ambiguous"])
                self.assertEqual(1, preview["created_candidates"])
                self.assertEqual(1, executed["created"])
                self.assertEqual(
                    [(newId,)],
                    self.fetchall(
                        "SELECT association.roundup_id "
                        "FROM public.reddit_pm_delivery_roundup association "
                        "JOIN public.reddit_pm_delivery delivery "
                        "ON delivery.id = association.delivery_id "
                        "WHERE delivery.subject <> 'handled'"
                    ),
                )

    def testCutoverExecuteRollsBackFailedGroupAndContinuesIndependentGroup(self):
        deliveryDate = self.deliveryDate
        self.addConfig(90, "boundary", "boundary", "daily")
        boundaryId = self.addWaitingRoundup(
            90, deliveryDate - datetime.timedelta(days=1), "boundary", "boundary", "daily"
        )
        self.addConfig(91, "fail-reader", "fail", "daily")
        failedId = self.addWaitingRoundup(
            91, deliveryDate, "fail-reader", "fail", "daily"
        )
        self.addConfig(92, "ok-reader", "ok", "daily")
        successfulId = self.addWaitingRoundup(
            92, deliveryDate, "ok-reader", "ok", "daily"
        )
        store = self.store()
        originalEnqueue = store._enqueueDeliveryWithCursor

        def failAfterInsert(*arguments, **keywords):
            delivery = originalEnqueue(*arguments, **keywords)
            if arguments[1] == "fail-reader":
                raise RuntimeError("injected group failure")
            return delivery

        with patch.object(store, "_enqueueDeliveryWithCursor", side_effect=failAfterInsert):
            result = store.reconcileLongRoundupCutover(
                "execute", deliveryDate, "daily", boundaryId, [], 12
            )

        self.assertEqual(2, result["created_candidates"])
        self.assertEqual(1, result["created"])
        self.assertEqual(1, result["failed"])
        self.assertEqual(
            [(successfulId,)],
            self.fetchall("SELECT roundup_id FROM public.reddit_pm_delivery_roundup"),
        )
        self.assertEqual(
            (0,),
            self.fetchone(
                "SELECT count(*) FROM public.reddit_pm_delivery_roundup WHERE roundup_id = %s",
                (failedId,),
            ),
        )

    def testConcurrentExactEnqueueResolvesOneCompleteDelivery(self):
        roundupIds = self.addRoundups(2)
        firstStore = self.store()
        secondStore = self.store()

        def enqueue(store):
            return store.enqueueDelivery(
                "reader", "subject", "body", "mixed", "super_good", roundupIds
            )

        results, errors = self.runConcurrent([
            lambda: enqueue(firstStore),
            lambda: enqueue(secondStore),
        ])

        self.assertEqual([None, None], errors)
        self.assertEqual(results[0]["id"], results[1]["id"])
        self.assertEqual({False, True}, {results[0]["existing"], results[1]["existing"]})
        self.assertEqual((1,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
        self.assertEqual(
            (2,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery_roundup")
        )

    def testConcurrentPartialOverlapLeavesOnlyWinningCompleteBatch(self):
        firstId, sharedId, lastId = self.addRoundups(3)
        firstStore = self.store()
        secondStore = self.store()

        results, errors = self.runConcurrent([
            lambda: firstStore.enqueueDelivery(
                "one", "first", "body", "mixed", "super_good", [firstId, sharedId]
            ),
            lambda: secondStore.enqueueDelivery(
                "two", "second", "body", "mixed", "super_good", [sharedId, lastId]
            ),
        ])

        self.assertEqual(1, sum(result is not None for result in results))
        self.assertEqual(1, sum(isinstance(error, DeliveryConflict) for error in errors))
        self.assertEqual((1,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
        self.assertEqual(
            (2,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery_roundup")
        )
        self.assertEqual(
            (0,),
            self.fetchone(
                "SELECT count(*) FROM public.reddit_pm_delivery delivery "
                "LEFT JOIN public.reddit_pm_delivery_roundup association "
                "ON association.delivery_id = delivery.id "
                "WHERE association.delivery_id IS NULL"
            ),
        )

    def testConcurrentSplitOwnershipConflictDoesNotCreateParentOrAssociation(self):
        firstId, secondId = self.addRoundups(2)
        firstStore = self.store()
        secondStore = self.store()
        results, errors = self.runConcurrent([
            lambda: firstStore.enqueueDelivery(
                "one", "first", "body", "daily", "good", [firstId]
            ),
            lambda: secondStore.enqueueDelivery(
                "two", "second", "body", "weekly", "good", [secondId]
            ),
        ])
        self.assertEqual([None, None], errors)
        self.assertEqual(2, len([result for result in results if result is not None]))

        combinedStore = self.store()

        with self.assertRaises(DeliveryConflict):
            combinedStore.enqueueDelivery(
                "three", "combined", "body", "mixed", "super_good", [firstId, secondId]
            )

        self.assertEqual((2,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
        self.assertEqual(
            (2,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery_roundup")
        )

    def testConcurrentFinalizationAllowsOneCommitAndFencesLoser(self):
        targetId, unrelatedId = self.addRoundups(2)
        claimStore = self.store()
        target = claimStore.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [targetId]
        )
        unrelated = claimStore.enqueueDelivery(
            "other", "other subject", "other body", "weekly", "good", [unrelatedId]
        )
        claimed = claimStore.claimHead()
        claimStore.markFinalizing(target["id"], claimed["ownerToken"], "accepted")
        firstFinalizer = self.store()
        secondFinalizer = self.store()

        results, errors = self.runConcurrent([
            lambda: firstFinalizer.finalizeDelivery(
                target["id"], claimed["ownerToken"], "accepted", 1
            ),
            lambda: secondFinalizer.finalizeDelivery(
                target["id"], claimed["ownerToken"], "accepted", 1
            ),
        ])

        self.assertEqual(1, sum(result is not None for result in results))
        self.assertEqual(1, sum(isinstance(error, StaleDeliveryOwner) for error in errors))
        self.assertEqual(
            (1,), self.fetchone("SELECT count(*) FROM public.sent_messages WHERE subject = 'subject'")
        )
        self.assertEqual(
            ("good",),
            self.fetchone("SELECT status::text FROM public.roundup WHERE id = %s", (targetId,)),
        )
        self.assertEqual(
            (unrelated["id"],),
            self.fetchone("SELECT id FROM public.reddit_pm_delivery WHERE id = %s", (unrelated["id"],)),
        )

    def testProducerRerunAndAcceptedFinalizerShareOneLockOrder(self):
        roundupId = self.addRoundups(1)[0]
        setup = self.store()
        delivery = setup.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        claim = setup.claimHead()
        producerLocked = threading.Event()
        finalizerLocked = threading.Event()

        def coordinatedStore(role):
            connection = psycopg2.connect(
                TEST_DSN, connection_factory=CoordinatingConnection
            )
            connection.lockRole = role
            connection.producerLocked = producerLocked
            connection.finalizerLocked = finalizerLocked
            store = RedditPmDeliveryStore(
                connection, lockTimeoutMs=3000, statementTimeoutMs=5000
            )
            self.addCleanup(store.close)
            return store

        producer = coordinatedStore("producer")
        finalizer = coordinatedStore("finalizer")
        setup.markFinalizing(delivery["id"], claim["ownerToken"], "accepted")
        results, errors = self.runConcurrent([
            lambda: producer.enqueueDelivery(
                "reader", "subject", "body", "daily", "good", [roundupId]
            ),
            lambda: finalizer.finalizeDelivery(
                delivery["id"], claim["ownerToken"], "accepted", 1
            ),
        ])

        self.assertEqual([None, None], errors)
        self.assertTrue(results[0]["existing"])
        self.assertEqual(delivery["id"], results[0]["id"])
        self.assertEqual("good", results[1]["status"])
        self.assertEqual((0,), self.fetchone(
            "SELECT count(*) FROM public.reddit_pm_delivery"
        ))
        self.assertEqual(("good",), self.fetchone(
            "SELECT status::text FROM public.roundup WHERE id = %s", (roundupId,)
        ))
        self.assertEqual((1,), self.fetchone(
            "SELECT count(*) FROM public.sent_messages WHERE subject = 'subject'"
        ))

    def testExpiredOwnerCannotMutateBeforeOrAfterFreshTakeover(self):
        roundupId = self.addRoundups(1)[0]
        oldStore = self.store()
        delivery = oldStore.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        oldClaim = oldStore.claimHead()
        oldStore.markFinalizing(delivery["id"], oldClaim["ownerToken"], "accepted")
        with self.admin.cursor() as cursor:
            cursor.execute(
                "UPDATE public.reddit_pm_delivery "
                "SET claim_expires_at = clock_timestamp() - INTERVAL '1 microsecond' "
                "WHERE id = %s",
                (delivery["id"],),
            )

        with self.assertRaises(StaleDeliveryOwner):
            oldStore.deferRateLimit(delivery["id"], oldClaim["ownerToken"], 60, "http_429")
        with self.assertRaises(StaleDeliveryOwner):
            oldStore.recordFailure(delivery["id"], oldClaim["ownerToken"], "transient")
        with self.assertRaises(StaleDeliveryOwner):
            oldStore.finalizeDelivery(delivery["id"], oldClaim["ownerToken"], "accepted", 1)

        takeoverStore = self.store()
        freshClaim = takeoverStore.claimHead()
        self.assertTrue(freshClaim["finalizeOnly"])
        self.assertNotEqual(oldClaim["ownerToken"], freshClaim["ownerToken"])
        with self.assertRaises(StaleDeliveryOwner):
            oldStore.deferRateLimit(delivery["id"], oldClaim["ownerToken"], 60, "http_429")
        with self.assertRaises(StaleDeliveryOwner):
            oldStore.recordFailure(delivery["id"], oldClaim["ownerToken"], "indeterminate")
        with self.assertRaises(StaleDeliveryOwner):
            oldStore.finalizeDelivery(delivery["id"], oldClaim["ownerToken"], "accepted", 1)

        takeoverStore.finalizeDelivery(
            delivery["id"], freshClaim["ownerToken"], "accepted", 1
        )
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
        self.assertEqual(
            (1,), self.fetchone("SELECT count(*) FROM public.sent_messages WHERE subject = 'subject'")
        )

    def testLiveClaimAndFutureRetryBlockNewerRows(self):
        firstId, secondId = self.addRoundups(2)
        store = self.store()
        first = store.enqueueDelivery("one", "first", "body", "daily", "good", [firstId])
        store.enqueueDelivery("two", "second", "body", "weekly", "good", [secondId])

        claimed = store.claimHead()
        self.assertEqual(first["id"], claimed["id"])
        self.assertIsNone(store.claimHead())
        store.recordFailure(first["id"], claimed["ownerToken"], "transient")
        self.assertIsNone(store.claimHead())

    def testLiveFinalizingHeadBlocksThenExpiredTakeoverFinalizesWithoutAdapter(self):
        firstId, secondId = self.addRoundups(2)
        setup = self.store(leaseSeconds=30)
        first = setup.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [firstId]
        )
        second = setup.enqueueDelivery(
            "other", "other", "body", "weekly", "good", [secondId]
        )
        claim = setup.claimHead()
        setup.markFinalizing(first["id"], claim["ownerToken"], "accepted")

        self.assertIsNone(setup.claimHead())
        self.assertEqual("finalizing", setup.getQueueStatus()["head"]["condition"])
        with self.admin.cursor() as cursor:
            cursor.execute(
                "UPDATE public.reddit_pm_delivery "
                "SET claim_expires_at = clock_timestamp() - INTERVAL '1 second' "
                "WHERE id = %s",
                (first["id"],),
            )

        claimed = []

        class RecordingStore(RedditPmDeliveryStore):
            def claimHead(innerSelf):
                value = super().claimHead()
                claimed.append(value)
                return value

        adapterFactory = Mock()
        result = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: RecordingStore(psycopg2.connect(TEST_DSN)),
            attemptAdapterFactory=adapterFactory,
            productionCheck=lambda: True,
        )

        self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, result.kind)
        self.assertTrue(result.committed)
        adapterFactory.assert_not_called()
        self.assertEqual(1, len(claimed))
        self.assertTrue(claimed[0]["finalizeOnly"])
        self.assertEqual("accepted", claimed[0]["finalizationOutcome"])
        self.assertEqual(0, claimed[0]["attemptCount"])
        self.assertIsNone(claimed[0]["payload"])
        self.assertEqual((second["id"],), self.fetchone(
            "SELECT id FROM public.reddit_pm_delivery"
        ))
        self.assertEqual(("good",), self.fetchone(
            "SELECT status::text FROM public.roundup WHERE id = %s", (firstId,)
        ))
        self.assertEqual((1,), self.fetchone(
            "SELECT count(*) FROM public.sent_messages WHERE subject = 'subject'"
        ))

    def testExpiredClaimIsTakenOverAndQuarantinedHeadIsSkipped(self):
        expiredId, quarantinedId, activeId = self.addRoundups(3)
        store = self.store()
        expired = store.enqueueDelivery(
            "expired", "expired", "body", "daily", "good", [expiredId]
        )
        quarantined = store.enqueueDelivery(
            "quarantined", "quarantined", "body", "daily", "good", [quarantinedId]
        )
        active = store.enqueueDelivery(
            "active", "active", "body", "weekly", "good", [activeId]
        )
        oldClaim = store.claimHead()
        with self.admin.cursor() as cursor:
            cursor.execute(
                "UPDATE public.reddit_pm_delivery "
                "SET claim_expires_at = clock_timestamp() - INTERVAL '1 second' "
                "WHERE id = %s",
                (expired["id"],),
            )
        freshClaim = store.claimHead()
        self.assertEqual(expired["id"], freshClaim["id"])
        self.assertTrue(freshClaim["tookOverExpiredClaim"])
        self.assertFalse(freshClaim["finalizeOnly"])
        self.assertNotEqual(oldClaim["ownerToken"], freshClaim["ownerToken"])
        store.recordFailure(expired["id"], freshClaim["ownerToken"], "takeover")

        with self.admin.cursor() as cursor:
            cursor.execute(
                "UPDATE public.reddit_pm_delivery SET state = 'quarantined', "
                "attempt_count = 3, quarantined_at = clock_timestamp() "
                "WHERE id = ANY(%s)",
                ([expired["id"], quarantined["id"]],),
            )
        nextClaim = store.claimHead()
        self.assertEqual(active["id"], nextClaim["id"])
        self.assertEqual(
            (quarantined["id"], "quarantined"),
            self.fetchone(
                "SELECT id, state FROM public.reddit_pm_delivery WHERE id = %s",
                (quarantined["id"],),
            ),
        )

    def testFinalizationDrainDurationUsesDatabaseClockForAcceptedAndTerminalBatches(self):
        scenarios = (
            ("accepted", 1, "good"),
            ("accepted", 2, "super_good"),
            ("invalid_user", 1, "good"),
            ("noexist", 2, "super_good"),
        )
        for outcome, count, successStatus in scenarios:
            with self.subTest(outcome=outcome, count=count):
                with self.admin.cursor() as cursor:
                    cursor.execute(
                        "TRUNCATE public.reddit_pm_delivery_roundup, public.reddit_pm_delivery, "
                        "public.sent_messages, public.roundup RESTART IDENTITY CASCADE"
                    )
                roundupIds = self.addRoundups(count)
                store = self.store()
                delivery = store.enqueueDelivery(
                    "recipient-secret", "subject-secret", "body-secret",
                    "daily" if count == 1 else "mixed", successStatus, roundupIds,
                )
                with self.admin.cursor() as cursor:
                    cursor.execute(
                        "UPDATE public.reddit_pm_delivery "
                        "SET enqueued_at = clock_timestamp() - INTERVAL '17.25 seconds' "
                        "WHERE id = %s",
                        (delivery["id"],),
                    )
                claim = store.claimHead()

                finalized = self.markAndFinalize(
                    store, claim, outcome, count
                )

                self.assertEqual(17, finalized["drainDurationSeconds"])
                self.assertEqual((0,), self.fetchone(
                    "SELECT count(*) FROM public.reddit_pm_delivery"
                ))
                self.assertEqual((0,), self.fetchone(
                    "SELECT count(*) FROM public.reddit_pm_delivery_roundup"
                ))
                queueDump = str(self.fetchall(
                    "SELECT id, state FROM public.reddit_pm_delivery"
                ))
                for secret in SECRET_SENTINELS[:3]:
                    self.assertNotIn(secret, queueDump)

    def testFutureEnqueueTimestampCannotProduceNegativeDrainDuration(self):
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        delivery = store.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        with self.admin.cursor() as cursor:
            cursor.execute(
                "UPDATE public.reddit_pm_delivery "
                "SET enqueued_at = clock_timestamp() + INTERVAL '5 minutes' WHERE id = %s",
                (delivery["id"],),
            )
        claim = store.claimHead()

        finalized = self.markAndFinalize(
            store, claim, "accepted", 1
        )

        self.assertEqual(0, finalized["drainDurationSeconds"])

    def testFullAcceptedAndTerminalOutcomeMatrixErasesActivePayload(self):
        scenarios = [
            ("accepted", 1, "good", "good", "subject"),
            ("accepted", 2, "super_good", "super_good", "subject"),
        ]
        for outcome, expectedStatus, prefix in (
            ("noexist", "noexist", "noexist "),
            ("whitelist", "whitelist", "whitelist "),
            ("invalid", "invalid_user", "invalid "),
            ("empty", "empty", "empty "),
        ):
            scenarios.append((outcome, 1, "good", expectedStatus, prefix + "subject"))
            scenarios.append((outcome, 2, "super_good", expectedStatus, prefix + "subject"))

        for outcome, count, successStatus, expectedStatus, expectedMarker in scenarios:
            with self.subTest(outcome=outcome, count=count):
                with self.admin.cursor() as cursor:
                    cursor.execute(
                        "TRUNCATE public.reddit_pm_delivery_roundup, public.reddit_pm_delivery, "
                        "public.sent_messages, public.roundup RESTART IDENTITY CASCADE"
                    )
                roundupIds = self.addRoundups(count)
                store = self.store()
                delivery = store.enqueueDelivery(
                    "reader", "subject", "body", "daily" if count == 1 else "mixed",
                    successStatus, roundupIds,
                )
                claimed = store.claimHead()

                result = self.markAndFinalize(
                    store, claimed, outcome, count
                )

                self.assertEqual(expectedStatus, result["status"])
                self.assertEqual(expectedMarker, result["markerSubject"])
                self.assertEqual(
                    [(expectedStatus,)] * count,
                    self.fetchall("SELECT status::text FROM public.roundup ORDER BY id"),
                )
                self.assertEqual(
                    [("reader", expectedMarker)],
                    self.fetchall("SELECT username, subject FROM public.sent_messages"),
                )
                self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
                self.assertEqual(
                    (0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery_roundup")
                )

    def testZeroAssociationParentIsRejectedBeforeClaimAndPreserved(self):
        store = self.store()
        with self.admin.cursor() as cursor:
            cursor.execute(
                "INSERT INTO public.reddit_pm_delivery "
                "(recipient, subject, body, cadence, success_roundup_status, "
                "expected_roundup_count) "
                "VALUES ('reader', 'subject', 'body', 'daily', 'good', 1) RETURNING id"
            )
            deliveryId = cursor.fetchone()[0]

        with self.assertRaises(DeliveryCardinalityError):
            store.claimHead()

        self.assertEqual(
            (deliveryId, "pending", "reader", "subject", "body", 1),
            self.fetchone(
                "SELECT id, state, recipient, subject, body, expected_roundup_count "
                "FROM public.reddit_pm_delivery WHERE id = %s", (deliveryId,)
            ),
        )
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.sent_messages"))

    def testMissingAssociationIsRejectedBeforeClaimAndPreservesDelivery(self):
        roundupIds = self.addRoundups(2)
        store = self.store()
        delivery = store.enqueueDelivery(
            "reader", "subject", "body", "mixed", "super_good", roundupIds
        )
        with self.admin.cursor() as cursor:
            cursor.execute(
                "DELETE FROM public.reddit_pm_delivery_roundup "
                "WHERE delivery_id = %s AND roundup_id = %s",
                (delivery["id"], roundupIds[-1]),
            )

        with self.assertRaises(DeliveryCardinalityError):
            store.claimHead()

        self.assertEqual(
            (delivery["id"], "pending", "reader", "subject", "body", 2),
            self.fetchone(
                "SELECT id, state, recipient, subject, body, expected_roundup_count "
                "FROM public.reddit_pm_delivery WHERE id = %s", (delivery["id"],)
            ),
        )
        self.assertEqual(
            (1,),
            self.fetchone(
                "SELECT count(*) FROM public.reddit_pm_delivery_roundup WHERE delivery_id = %s",
                (delivery["id"],),
            ),
        )
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.sent_messages"))

    def testCorruptHeadAssociationCountBlocksSendAndNewerQueueWork(self):
        firstRoundups = self.addRoundups(2)
        secondRoundup = self.addRoundups(1)[0]
        setup = self.store()
        first = setup.enqueueDelivery(
            "first", "first", "body", "mixed", "super_good", firstRoundups
        )
        second = setup.enqueueDelivery(
            "second", "second", "body", "daily", "good", [secondRoundup]
        )
        with self.admin.cursor() as cursor:
            cursor.execute(
                "DELETE FROM public.reddit_pm_delivery_roundup "
                "WHERE delivery_id = %s AND roundup_id = %s",
                (first["id"], firstRoundups[-1]),
            )
        adapterCalls = []

        result = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: RedditPmDeliveryStore(psycopg2.connect(TEST_DSN)),
            attemptAdapter=lambda payload: adapterCalls.append(payload),
        )

        self.assertEqual(reddit_pm_queue.RESULT_ERROR, result.kind)
        self.assertEqual("claim_failed", result.detail)
        self.assertEqual([], adapterCalls)
        self.assertEqual(
            [(first["id"], "pending"), (second["id"], "pending")],
            self.fetchall(
                "SELECT id, state FROM public.reddit_pm_delivery ORDER BY enqueued_at, id"
            ),
        )
        with self.assertRaises(DeliveryCardinalityError):
            self.store().claimHead()

    def testPreFinalizedRoundupPreservesDeliveryAndDoesNotWriteMarker(self):
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        delivery = store.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        claimed = store.claimHead()
        store.markFinalizing(delivery["id"], claimed["ownerToken"], "accepted")
        with self.admin.cursor() as cursor:
            cursor.execute(
                "UPDATE public.roundup SET status = 'empty' WHERE id = %s", (roundupId,)
            )

        with self.assertRaises(DeliveryConflict):
            store.finalizeDelivery(delivery["id"], claimed["ownerToken"], "accepted", 1)

        self.assertEqual(
            (delivery["id"],),
            self.fetchone(
                "SELECT id FROM public.reddit_pm_delivery WHERE id = %s", (delivery["id"],)
            ),
        )
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.sent_messages"))

    def testExpectedCountMismatchPreservesDeliveryAndPayload(self):
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        delivery = store.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        claimed = store.claimHead()
        store.markFinalizing(delivery["id"], claimed["ownerToken"], "accepted")

        with self.assertRaises(DeliveryCardinalityError):
            store.finalizeDelivery(delivery["id"], claimed["ownerToken"], "accepted", 2)

        self.assertEqual(
            ("reader", "subject", "body"),
            self.fetchone(
                "SELECT recipient, subject, body FROM public.reddit_pm_delivery WHERE id = %s",
                (delivery["id"],),
            ),
        )
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.sent_messages"))

    def testStatusUpdateCountMismatchRollsBackMarkerAndPreservesPayload(self):
        roundupIds = self.addRoundups(2)
        store = self.store()
        delivery = store.enqueueDelivery(
            "reader", "subject", "body", "mixed", "super_good", roundupIds
        )
        claimed = store.claimHead()
        store.markFinalizing(delivery["id"], claimed["ownerToken"], "accepted")
        self.installSuppressRoundupUpdateTrigger(roundupIds[-1])

        with self.assertRaises(DeliveryCardinalityError):
            store.finalizeDelivery(delivery["id"], claimed["ownerToken"], "accepted", 2)

        self.assertEqual(
            (delivery["id"],),
            self.fetchone(
                "SELECT id FROM public.reddit_pm_delivery WHERE id = %s", (delivery["id"],)
            ),
        )
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.sent_messages"))
        self.assertEqual(
            [(None,), (None,)],
            self.fetchall("SELECT status::text FROM public.roundup ORDER BY id"),
        )

    def testEnqueueFailureAfterParentInsertRollsBackParent(self):
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        self.installFailingTrigger("reddit_pm_delivery_roundup", "INSERT")

        with self.assertRaises(psycopg2.Error):
            store.enqueueDelivery(
                "reader", "subject", "body", "daily", "good", [roundupId]
            )

        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
        self.assertEqual(
            (0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery_roundup")
        )

    def assertScheduledHandoffFailureRollsBackEverything(self, tableName=None, event="INSERT",
                                                         bodyFactory=None):
        if tableName is not None:
            self.installFailingTrigger(tableName, event)
        store = self.store()
        config = self.scheduledConfig(configId=80)
        matcher = type("Matcher", (), {"matcher_id": 23})()
        factory = bodyFactory or (lambda roundupId: "body " + str(roundupId))

        with self.assertRaises(Exception):
            store.persistScheduledRoundup(
                config=config,
                matchingPosts={matcher: [self.scheduledEntity(postId="post-1")]},
                matchingComments={},
                recipient="reader",
                subject="subject",
                bodyFactory=factory,
                cadence="daily",
                successRoundupStatus="good",
            )

        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.roundup"))
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.roundup_posts"))
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
        self.assertEqual(
            (0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery_roundup")
        )

    def testScheduledHandoffFailureAfterRoundupInsertRollsBackEverything(self):
        self.assertScheduledHandoffFailureRollsBackEverything("roundup_posts")

    def testScheduledHandoffFailureAfterPostAssociationRollsBackEverything(self):
        self.assertScheduledHandoffFailureRollsBackEverything("reddit_pm_delivery")

    def testScheduledHandoffFailureAfterPostBeforeCommentRollsBackEverything(self):
        self.installFailingCommentAssociationTrigger()
        store = self.store()
        config = self.scheduledConfig(configId=81)
        postMatcher = type("Matcher", (), {"matcher_id": 23})()
        commentMatcher = type("Matcher", (), {"matcher_id": 29})()

        with self.assertRaises(psycopg2.Error):
            store.persistScheduledRoundup(
                config=config,
                matchingPosts={postMatcher: [self.scheduledEntity(postId="post-1")]},
                matchingComments={commentMatcher: [self.scheduledEntity(commentId="comment-1")]},
                recipient="reader",
                subject="subject",
                bodyFactory=lambda roundupId: "body " + str(roundupId),
                cadence="daily",
                successRoundupStatus="good",
            )

        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.roundup"))
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.roundup_posts"))
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
        self.assertEqual(
            (0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery_roundup")
        )

    def testScheduledHandoffFailureAfterDeliveryInsertRollsBackEverything(self):
        self.assertScheduledHandoffFailureRollsBackEverything("reddit_pm_delivery_roundup")

    def testScheduledHandoffCommitFailureRollsBackEverything(self):
        connection = psycopg2.connect(TEST_DSN, connection_factory=FailingCommitConnection)
        store = RedditPmDeliveryStore(connection)
        self.addCleanup(store.close)
        connection.failCommit = True

        with self.assertRaises(RuntimeError):
            store.persistScheduledRoundup(
                config=self.scheduledConfig(configId=82),
                matchingPosts={},
                matchingComments={},
                recipient="reader",
                subject="subject",
                bodyFactory=lambda roundupId: "body " + str(roundupId),
                cadence="daily",
                successRoundupStatus="good",
            )

        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.roundup"))
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
        self.assertEqual(
            (0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery_roundup")
        )

    def testScheduledHandoffRenderFailureRollsBackRoundupAndPosts(self):
        def failBody(roundupId):
            raise RuntimeError("injected render boundary failure")

        self.assertScheduledHandoffFailureRollsBackEverything(bodyFactory=failBody)

    def testEnqueueCommitFailureAfterAssociationRollsBackWholeBatch(self):
        roundupId = self.addRoundups(1)[0]
        connection = psycopg2.connect(TEST_DSN, connection_factory=FailingCommitConnection)
        store = RedditPmDeliveryStore(connection)
        self.addCleanup(store.close)
        connection.failCommit = True

        with self.assertRaises(RuntimeError):
            store.enqueueDelivery(
                "reader", "subject", "body", "daily", "good", [roundupId]
            )

        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"))
        self.assertEqual(
            (0,), self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery_roundup")
        )

    def testFinalizationFailureAfterMarkerInsertRollsBackMarker(self):
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        delivery = store.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        claimed = store.claimHead()
        store.markFinalizing(delivery["id"], claimed["ownerToken"], "accepted")
        self.installFailingTrigger("roundup", "UPDATE")

        with self.assertRaises(psycopg2.Error):
            store.finalizeDelivery(delivery["id"], claimed["ownerToken"], "accepted", 1)

        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.sent_messages"))
        self.assertEqual((None,), self.fetchone(
            "SELECT status::text FROM public.roundup WHERE id = %s", (roundupId,)
        ))
        self.assertEqual((delivery["id"],), self.fetchone(
            "SELECT id FROM public.reddit_pm_delivery WHERE id = %s", (delivery["id"],)
        ))

    def testFinalizationFailureAfterStatusUpdateRollsBackStatusAndMarker(self):
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        delivery = store.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        claimed = store.claimHead()
        store.markFinalizing(delivery["id"], claimed["ownerToken"], "accepted")
        self.installFailingTrigger("reddit_pm_delivery", "DELETE")

        with self.assertRaises(psycopg2.Error):
            store.finalizeDelivery(delivery["id"], claimed["ownerToken"], "accepted", 1)

        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.sent_messages"))
        self.assertEqual((None,), self.fetchone(
            "SELECT status::text FROM public.roundup WHERE id = %s", (roundupId,)
        ))
        self.assertEqual((delivery["id"],), self.fetchone(
            "SELECT id FROM public.reddit_pm_delivery WHERE id = %s", (delivery["id"],)
        ))

    def testFinalizationCommitFailureAfterDeleteRollsBackWholeTransaction(self):
        roundupId = self.addRoundups(1)[0]
        setupStore = self.store()
        delivery = setupStore.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        claimed = setupStore.claimHead()
        setupStore.markFinalizing(delivery["id"], claimed["ownerToken"], "accepted")
        connection = psycopg2.connect(TEST_DSN, connection_factory=FailingCommitConnection)
        finalizer = RedditPmDeliveryStore(connection)
        self.addCleanup(finalizer.close)
        connection.failCommit = True

        with self.assertRaises(RuntimeError):
            finalizer.finalizeDelivery(
                delivery["id"], claimed["ownerToken"], "accepted", 1
            )

        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.sent_messages"))
        self.assertEqual((None,), self.fetchone(
            "SELECT status::text FROM public.roundup WHERE id = %s", (roundupId,)
        ))
        self.assertEqual((delivery["id"],), self.fetchone(
            "SELECT id FROM public.reddit_pm_delivery WHERE id = %s", (delivery["id"],)
        ))
        self.assertEqual((1,), self.fetchone(
            "SELECT count(*) FROM public.reddit_pm_delivery_roundup WHERE delivery_id = %s",
            (delivery["id"],),
        ))

    def testDurableMarkerSurvivesFinalizationAndRecoveryStoreFailureWithoutResend(self):
        roundupId = self.addRoundups(1)[0]
        setup = self.store()
        delivery = setup.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )

        class FailingFinalizeStore(RedditPmDeliveryStore):
            def finalizeDelivery(innerSelf, deliveryId, ownerToken, outcome,
                                 expectedRoundupCount):
                raise RuntimeError("injected finalization failure")

        firstStore = FailingFinalizeStore(psycopg2.connect(TEST_DSN), leaseSeconds=1)
        factory = Mock(side_effect=[firstStore, RuntimeError("recovery construction failed")])
        adapter = Mock(return_value=RedditPmAttemptResult(accepted, "accepted"))

        with self.assertLogs(reddit_pm_queue.loggerName, logging.ERROR):
            firstResult = reddit_pm_queue.dispatchOne(
                storeFactory=factory,
                attemptAdapter=adapter,
            )

        self.assertEqual(reddit_pm_queue.RESULT_ERROR, firstResult.kind)
        self.assertEqual("finalization_recovery_failed", firstResult.detail)
        adapter.assert_called_once()
        self.assertEqual(
            ("finalizing", "accepted", 0),
            self.fetchone(
                "SELECT state, finalization_outcome, attempt_count "
                "FROM public.reddit_pm_delivery WHERE id = %s",
                (delivery["id"],),
            ),
        )

        threading.Event().wait(1.1)
        adapterFactory = Mock()
        secondResult = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: RedditPmDeliveryStore(psycopg2.connect(TEST_DSN)),
            attemptAdapterFactory=adapterFactory,
            productionCheck=lambda: True,
        )

        self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, secondResult.kind)
        self.assertTrue(secondResult.committed)
        adapterFactory.assert_not_called()
        adapter.assert_called_once()
        self.assertEqual((0,), self.fetchone(
            "SELECT count(*) FROM public.reddit_pm_delivery WHERE id = %s",
            (delivery["id"],),
        ))
        self.assertEqual(("good",), self.fetchone(
            "SELECT status::text FROM public.roundup WHERE id = %s", (roundupId,)
        ))
        self.assertEqual((1,), self.fetchone(
            "SELECT count(*) FROM public.sent_messages WHERE subject = 'subject'"
        ))

    def testDispatcherRecoversRolledBackAcceptedFinalizationWithoutResendAfterLease(self):
        roundupId = self.addRoundups(1)[0]
        setup = self.store()
        delivery = setup.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        storesCreated = []

        def storeFactory():
            if not storesCreated:
                connection = psycopg2.connect(
                    TEST_DSN, connection_factory=FailAcceptedFinalizationCommitConnection
                )
            else:
                connection = psycopg2.connect(TEST_DSN)
            store = RedditPmDeliveryStore(connection, leaseSeconds=1)
            storesCreated.append(store)
            return store

        adapterCalls = []

        def adapter(payload):
            adapterCalls.append(payload.recipient)
            acceptedResult = RedditPmAttemptResult(accepted, "accepted")
            self.assertEqual(1, len(storesCreated))
            connection = storesCreated[0].connection
            self.assertFalse(connection.failureInjected)
            self.assertIsNone(connection.acceptedDeliveryId)
            connection.acceptedDeliveryId = delivery["id"]
            return acceptedResult

        result = reddit_pm_queue.dispatchOne(
            storeFactory=storeFactory,
            attemptAdapter=adapter,
        )

        self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, result.kind)
        self.assertTrue(result.committed)
        self.assertEqual(["reader"], adapterCalls)
        self.assertEqual(2, len(storesCreated))
        failedConnection = storesCreated[0].connection
        self.assertTrue(failedConnection.failureInjected)
        self.assertIsNone(failedConnection.acceptedDeliveryId)
        self.assertEqual(("finalizing", "accepted"), failedConnection.failureState)
        self.assertTrue(failedConnection.closed)
        self.assertIsNot(storesCreated[0], storesCreated[1])
        self.assertIsNot(failedConnection, storesCreated[1].connection)
        self.assertEqual((0,), self.fetchone(
            "SELECT count(*) FROM public.reddit_pm_delivery WHERE id = %s",
            (delivery["id"],),
        ))
        self.assertEqual(("good",), self.fetchone(
            "SELECT status::text FROM public.roundup WHERE id = %s", (roundupId,)
        ))
        self.assertEqual((1,), self.fetchone(
            "SELECT count(*) FROM public.sent_messages WHERE subject = 'subject'"
        ))

        threading.Event().wait(1.1)
        afterLease = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: RedditPmDeliveryStore(psycopg2.connect(TEST_DSN)),
            attemptAdapter=adapter,
        )

        self.assertEqual(reddit_pm_queue.RESULT_NO_WORK, afterLease.kind)
        self.assertEqual(["reader"], adapterCalls)

    def testMarkerRecoveryWaitsForOriginalCommitAndResolvesPersistedOutcome(self):
        roundupId = self.addRoundups(1)[0]
        setup = self.store()
        delivery = setup.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        claim = setup.claimHead()
        commitEntered = threading.Event()
        commitRelease = threading.Event()
        markerConnection = psycopg2.connect(
            TEST_DSN, connection_factory=BlockingCommitConnection
        )
        markerConnection.commitEntered = commitEntered
        markerConnection.commitRelease = commitRelease
        marker = RedditPmDeliveryStore(
            markerConnection, lockTimeoutMs=3000, statementTimeoutMs=5000
        )
        self.addCleanup(marker.close)

        lockAttempted = threading.Event()
        recoveryConnection = psycopg2.connect(
            TEST_DSN, connection_factory=RecoveryObservingConnection
        )
        recoveryConnection.lockAttempted = lockAttempted
        recovery = RedditPmDeliveryStore(
            recoveryConnection, lockTimeoutMs=3000, statementTimeoutMs=5000
        )
        self.addCleanup(recovery.close)
        markerResult = {}
        recoveryResult = {}
        recoveryDone = threading.Event()

        def runMarker():
            try:
                markerResult["value"] = marker.markFinalizing(
                    delivery["id"], claim["ownerToken"], "accepted"
                )
            except Exception as error:
                markerResult["error"] = error

        def runRecovery():
            try:
                recoveryResult["value"] = recovery.recoverFinalizingMarker(
                    delivery["id"], claim["ownerToken"], "accepted"
                )
            except Exception as error:
                recoveryResult["error"] = error
            finally:
                recoveryDone.set()

        markerThread = threading.Thread(target=runMarker)
        recoveryThread = threading.Thread(target=runRecovery)
        markerThread.start()
        self.assertTrue(commitEntered.wait(timeout=5))
        recoveryThread.start()
        try:
            self.assertTrue(lockAttempted.wait(timeout=5))
            self.assertFalse(recoveryDone.wait(timeout=0.2))
        finally:
            commitRelease.set()
        markerThread.join(timeout=5)
        recoveryThread.join(timeout=5)

        self.assertFalse(markerThread.is_alive())
        self.assertFalse(recoveryThread.is_alive())
        self.assertNotIn("error", markerResult)
        self.assertNotIn("error", recoveryResult)
        self.assertEqual("accepted", recoveryResult["value"]["finalizationOutcome"])
        self.assertEqual(
            ("finalizing", "accepted"),
            self.fetchone(
                "SELECT state, finalization_outcome FROM public.reddit_pm_delivery "
                "WHERE id = %s",
                (delivery["id"],),
            ),
        )

    def testRecoveryWaitsForOriginalCommitThenClassifiesCommitted(self):
        roundupId = self.addRoundups(1)[0]
        setup = self.store()
        delivery = setup.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        claim = setup.claimHead()
        setup.markFinalizing(delivery["id"], claim["ownerToken"], "accepted")
        commitEntered = threading.Event()
        commitRelease = threading.Event()
        finalizerConnection = psycopg2.connect(
            TEST_DSN, connection_factory=BlockingCommitConnection
        )
        finalizerConnection.commitEntered = commitEntered
        finalizerConnection.commitRelease = commitRelease
        finalizer = RedditPmDeliveryStore(
            finalizerConnection, lockTimeoutMs=3000, statementTimeoutMs=5000
        )
        self.addCleanup(finalizer.close)

        lockAttempted = threading.Event()
        recoveryConnection = psycopg2.connect(
            TEST_DSN, connection_factory=RecoveryObservingConnection
        )
        recoveryConnection.lockAttempted = lockAttempted
        recovery = RedditPmDeliveryStore(
            recoveryConnection, lockTimeoutMs=3000, statementTimeoutMs=5000
        )
        self.addCleanup(recovery.close)
        finalizerResult = {}
        recoveryResult = {}
        recoveryDone = threading.Event()

        def runFinalizer():
            try:
                finalizerResult["value"] = finalizer.finalizeDelivery(
                    delivery["id"], claim["ownerToken"], "accepted", 1
                )
            except Exception as error:
                finalizerResult["error"] = error

        def runRecovery():
            try:
                recoveryResult["value"] = recovery.recoverFinalization(
                    delivery["id"], claim["ownerToken"], "accepted", 1
                )
            except Exception as error:
                recoveryResult["error"] = error
            finally:
                recoveryDone.set()

        finalizerThread = threading.Thread(target=runFinalizer)
        recoveryThread = threading.Thread(target=runRecovery)
        finalizerThread.start()
        self.assertTrue(commitEntered.wait(timeout=5))
        recoveryThread.start()
        try:
            self.assertTrue(lockAttempted.wait(timeout=5))
            self.assertFalse(recoveryDone.wait(timeout=0.2))
        finally:
            commitRelease.set()
        finalizerThread.join(timeout=5)
        recoveryThread.join(timeout=5)

        self.assertFalse(finalizerThread.is_alive())
        self.assertFalse(recoveryThread.is_alive())
        self.assertNotIn("error", finalizerResult)
        self.assertNotIn("error", recoveryResult)
        self.assertTrue(recoveryResult["value"]["committed"])
        self.assertIsNone(recoveryResult["value"]["drainDurationSeconds"])
        self.assertEqual((0,), self.fetchone(
            "SELECT count(*) FROM public.reddit_pm_delivery WHERE id = %s",
            (delivery["id"],),
        ))
        self.assertEqual((1,), self.fetchone(
            "SELECT count(*) FROM public.sent_messages WHERE subject = 'subject'"
        ))

    def testRecoveryRequiresOriginalOwnerAndLiveLease(self):
        roundupId = self.addRoundups(1)[0]
        setup = self.store()
        delivery = setup.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        claim = setup.claimHead()
        setup.markFinalizing(delivery["id"], claim["ownerToken"], "accepted")
        recovery = self.store()

        with self.assertRaises(StaleDeliveryOwner):
            recovery.recoverFinalization(
                delivery["id"], str(uuid.uuid4()), "accepted", 1
            )
        with self.admin.cursor() as cursor:
            cursor.execute(
                "UPDATE public.reddit_pm_delivery "
                "SET claim_expires_at = clock_timestamp() - INTERVAL '1 microsecond' "
                "WHERE id = %s",
                (delivery["id"],),
            )
        with self.assertRaises(StaleDeliveryOwner):
            recovery.recoverFinalization(
                delivery["id"], claim["ownerToken"], "accepted", 1
            )

        self.assertEqual(
            ("finalizing", "reader", "subject", "body"),
            self.fetchone(
                "SELECT state, recipient, subject, body "
                "FROM public.reddit_pm_delivery WHERE id = %s",
                (delivery["id"],),
            ),
        )
        self.assertEqual((None,), self.fetchone(
            "SELECT status::text FROM public.roundup WHERE id = %s", (roundupId,)
        ))
        self.assertEqual((0,), self.fetchone("SELECT count(*) FROM public.sent_messages"))

    def testAtomicEnqueueClaimAndAcceptedFinalize(self):
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        delivery = store.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        claimed = store.claimHead()
        self.assertEqual(delivery["id"], claimed["id"])

        finalized = self.markAndFinalize(
            store, claimed, "accepted", 1
        )

        self.assertEqual({"deliveryId": delivery["id"], "roundupCount": 1,
                          "status": "good", "markerSubject": "subject"},
                         {key: finalized[key] for key in (
                             "deliveryId", "roundupCount", "status", "markerSubject"
                         )})
        self.assertIsInstance(finalized["drainDurationSeconds"], int)
        self.assertGreaterEqual(finalized["drainDurationSeconds"], 0)
        with self.admin.cursor() as cursor:
            cursor.execute("SELECT status::text FROM public.roundup WHERE id = %s", (roundupId,))
            self.assertEqual("good", cursor.fetchone()[0])
            cursor.execute("SELECT username, subject FROM public.sent_messages")
            self.assertEqual(("reader", "subject"), cursor.fetchone())
            cursor.execute("SELECT count(*) FROM public.reddit_pm_delivery")
            self.assertEqual(0, cursor.fetchone()[0])
            cursor.execute("SELECT count(*) FROM public.reddit_pm_delivery_roundup")
            self.assertEqual(0, cursor.fetchone()[0])

    def testRetryQuarantineRequeueAndStrictHeadBlocking(self):
        firstId, secondId = self.addRoundups(2)
        store = self.store(leaseSeconds=30)
        first = store.enqueueDelivery("one", "first", "body", "daily", "good", [firstId])
        second = store.enqueueDelivery("two", "second", "body", "weekly", "good", [secondId])
        claimed = store.claimHead()
        self.assertEqual(first["id"], claimed["id"])
        self.assertIsNone(store.claimHead())
        firstFailure = store.recordFailure(first["id"], claimed["ownerToken"], "transient")
        self.assertEqual("retryable", firstFailure["state"])
        self.assertIsNone(store.claimHead())
        with self.admin.cursor() as cursor:
            cursor.execute("UPDATE public.reddit_pm_delivery SET next_attempt_at = clock_timestamp() WHERE id = %s", (first["id"],))
        for expectedAttempt in (2, 3):
            claimed = store.claimHead()
            failed = store.recordFailure(first["id"], claimed["ownerToken"], "indeterminate")
            self.assertEqual(expectedAttempt, failed["attemptCount"])
            if expectedAttempt == 2:
                with self.admin.cursor() as cursor:
                    cursor.execute("UPDATE public.reddit_pm_delivery SET next_attempt_at = clock_timestamp() WHERE id = %s", (first["id"],))
        self.assertEqual("quarantined", failed["state"])
        self.assertEqual(second["id"], store.claimHead()["id"])
        requeued = store.requeueDelivery(first["id"])
        self.assertEqual({"id": first["id"], "state": "pending", "attemptCount": 0}, requeued)

    def testDispatcherProcessesExactlyOnePerInvocationInGlobalFifoOrder(self):
        roundupIds = self.addRoundups(3)
        setup = self.store()
        deliveries = [
            setup.enqueueDelivery("daily-one", "s1", "b1", "daily", "good", [roundupIds[0]]),
            setup.enqueueDelivery("weekly-two", "s2", "b2", "weekly", "good", [roundupIds[1]]),
            setup.enqueueDelivery("daily-three", "s3", "b3", "daily", "good", [roundupIds[2]]),
        ]
        observed = []

        def adapter(payload):
            observed.append(payload.recipient)
            return RedditPmAttemptResult(accepted, "accepted")

        for index, delivery in enumerate(deliveries):
            result = reddit_pm_queue.dispatchOne(
                storeFactory=lambda: RedditPmDeliveryStore(psycopg2.connect(TEST_DSN)),
                attemptAdapter=adapter,
            )
            self.assertEqual(reddit_pm_queue.RESULT_ACCEPTED, result.kind)
            self.assertEqual(delivery["id"], result.deliveryId)
            self.assertEqual(2 - index, self.fetchone(
                "SELECT count(*) FROM public.reddit_pm_delivery"
            )[0])

        self.assertEqual(["daily-one", "weekly-two", "daily-three"], observed)

    def testStrictFifoUsesEnqueueTimeThenIdAcrossCadences(self):
        roundupIds = self.addRoundups(3)
        store = self.store()
        first = store.enqueueDelivery(
            "daily", "daily", "body", "daily", "good", [roundupIds[0]]
        )
        second = store.enqueueDelivery(
            "weekly", "weekly", "body", "weekly", "good", [roundupIds[1]]
        )
        third = store.enqueueDelivery(
            "mixed", "mixed", "body", "mixed", "good", [roundupIds[2]]
        )
        tiedTimestamp = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)
        earlierTimestamp = tiedTimestamp - datetime.timedelta(hours=1)
        with self.admin.cursor() as cursor:
            cursor.execute(
                "UPDATE public.reddit_pm_delivery SET enqueued_at = CASE "
                "WHEN id = %s THEN %s WHEN id = %s THEN %s WHEN id = %s THEN %s END "
                "WHERE id = ANY(%s)",
                (first["id"], tiedTimestamp, second["id"], earlierTimestamp,
                 third["id"], tiedTimestamp, [first["id"], second["id"], third["id"]]),
            )

        observed = []
        for expected in (second, first, third):
            claim = store.claimHead()
            observed.append(claim["id"])
            self.markAndFinalize(store, claim, "accepted", 1)
            self.assertEqual(expected["id"], observed[-1])

        self.assertEqual([second["id"], first["id"], third["id"]], observed)

    def testOverlappingDispatchersDoNotBypassLiveHead(self):
        firstId, secondId = self.addRoundups(2)
        setup = self.store()
        first = setup.enqueueDelivery("one", "first", "body", "daily", "good", [firstId])
        setup.enqueueDelivery("two", "second", "body", "weekly", "good", [secondId])
        entered = threading.Event()
        release = threading.Event()
        firstResult = {}

        def blockingAdapter(payload):
            entered.set()
            self.assertTrue(release.wait(timeout=5))
            return RedditPmAttemptResult(accepted, "accepted")

        def runFirst():
            firstResult["result"] = reddit_pm_queue.dispatchOne(
                storeFactory=lambda: RedditPmDeliveryStore(psycopg2.connect(TEST_DSN)),
                attemptAdapter=blockingAdapter,
            )

        worker = threading.Thread(target=runFirst)
        worker.start()
        self.assertTrue(entered.wait(timeout=5))
        secondResult = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: RedditPmDeliveryStore(psycopg2.connect(TEST_DSN)),
            attemptAdapter=lambda payload: self.fail("newer row was attempted"),
        )
        release.set()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())

        self.assertEqual(reddit_pm_queue.RESULT_NO_WORK, secondResult.kind)
        self.assertEqual(first["id"], firstResult["result"].deliveryId)

    def testExpiredClaimTakeoverConsumesFailureBudgetWithoutSending(self):
        roundupId = self.addRoundups(1)[0]
        oldStore = self.store()
        delivery = oldStore.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        oldClaim = oldStore.claimHead()
        with self.admin.cursor() as cursor:
            cursor.execute(
                "UPDATE public.reddit_pm_delivery "
                "SET claim_expires_at = clock_timestamp() - INTERVAL '1 second' WHERE id = %s",
                (delivery["id"],),
            )
        attempts = []

        result = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: RedditPmDeliveryStore(psycopg2.connect(TEST_DSN)),
            attemptAdapter=lambda payload: attempts.append(payload),
        )

        self.assertEqual(reddit_pm_queue.RESULT_TAKEOVER, result.kind)
        self.assertEqual([], attempts)
        self.assertEqual(
            ("retryable", 1, "takeover"),
            self.fetchone(
                "SELECT state, attempt_count, last_failure_kind "
                "FROM public.reddit_pm_delivery WHERE id = %s",
                (delivery["id"],),
            ),
        )
        with self.assertRaises(StaleDeliveryOwner):
            oldStore.recordFailure(delivery["id"], oldClaim["ownerToken"], "transient")

    def testRateThenNonRateBudgetUsesExactDelaysAndLetsNextProceedAfterQuarantine(self):
        firstId, secondId = self.addRoundups(2)
        setup = self.store()
        first = setup.enqueueDelivery("one", "first", "body", "daily", "good", [firstId])
        second = setup.enqueueDelivery("two", "second", "body", "weekly", "good", [secondId])

        deferred = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: RedditPmDeliveryStore(psycopg2.connect(TEST_DSN)),
            attemptAdapter=lambda payload: RedditPmAttemptResult(
                rateLimited, "reddit_ratelimit", retryAfterSeconds=None
            ),
        )
        self.assertEqual(60, deferred.delaySeconds)
        state = self.fetchone(
            "SELECT attempt_count, rate_limit_count, "
            "EXTRACT(EPOCH FROM (next_attempt_at - last_failure_at))::int "
            "FROM public.reddit_pm_delivery WHERE id = %s",
            (first["id"],),
        )
        self.assertEqual((0, 1, 60), state)
        self.assertEqual(
            reddit_pm_queue.RESULT_NO_WORK,
            reddit_pm_queue.dispatchOne(
                storeFactory=lambda: RedditPmDeliveryStore(psycopg2.connect(TEST_DSN)),
                attemptAdapter=lambda payload: self.fail("deferred head was bypassed"),
            ).kind,
        )

        expectedDelays = [60, 300]
        for expectedDelay in expectedDelays:
            with self.admin.cursor() as cursor:
                cursor.execute(
                    "UPDATE public.reddit_pm_delivery SET next_attempt_at = clock_timestamp() "
                    "WHERE id = %s", (first["id"],)
                )
            result = reddit_pm_queue.dispatchOne(
                storeFactory=lambda: RedditPmDeliveryStore(psycopg2.connect(TEST_DSN)),
                attemptAdapter=lambda payload: RedditPmAttemptResult(transient, "server_error"),
            )
            self.assertEqual(reddit_pm_queue.RESULT_RETRY_SCHEDULED, result.kind)
            self.assertEqual(
                expectedDelay,
                self.fetchone(
                    "SELECT EXTRACT(EPOCH FROM (next_attempt_at - last_failure_at))::int "
                    "FROM public.reddit_pm_delivery WHERE id = %s", (first["id"],)
                )[0],
            )

        with self.admin.cursor() as cursor:
            cursor.execute(
                "UPDATE public.reddit_pm_delivery SET next_attempt_at = clock_timestamp() "
                "WHERE id = %s", (first["id"],)
            )
        quarantined = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: RedditPmDeliveryStore(psycopg2.connect(TEST_DSN)),
            attemptAdapter=lambda payload: RedditPmAttemptResult(transient, "server_error"),
        )
        self.assertEqual(reddit_pm_queue.RESULT_QUARANTINED, quarantined.kind)
        nextResult = reddit_pm_queue.dispatchOne(
            storeFactory=lambda: RedditPmDeliveryStore(psycopg2.connect(TEST_DSN)),
            attemptAdapter=lambda payload: RedditPmAttemptResult(accepted, "accepted"),
        )
        self.assertEqual(second["id"], nextResult.deliveryId)

    def testConcurrentRequeueIsExactlyOnceAndPreservesFifoPayloadAndAssociations(self):
        roundupId = self.addRoundups(1)[0]
        setup = self.store()
        delivery = setup.enqueueDelivery(
            "reader-secret", "subject-secret", "body-secret", "daily", "good", [roundupId]
        )
        with self.admin.cursor() as cursor:
            cursor.execute(
                "UPDATE public.reddit_pm_delivery SET state = 'quarantined', attempt_count = 3, "
                "rate_limit_count = 7, next_attempt_at = clock_timestamp() + INTERVAL '1 day', "
                "last_failure_kind = 'server_error', last_failure_at = clock_timestamp(), "
                "quarantined_at = clock_timestamp() WHERE id = %s",
                (delivery["id"],),
            )
        before = self.fetchone(
            "SELECT recipient, subject, body, enqueued_at FROM public.reddit_pm_delivery WHERE id = %s",
            (delivery["id"],),
        )
        firstStore = self.store()
        secondStore = self.store()

        results, errors = self.runConcurrent([
            lambda: firstStore.requeueDelivery(delivery["id"]),
            lambda: secondStore.requeueDelivery(delivery["id"]),
        ])

        self.assertEqual(1, sum(result is not None for result in results))
        self.assertEqual(1, sum(isinstance(error, InvalidDeliveryState) for error in errors))
        after = self.fetchone(
            "SELECT recipient, subject, body, enqueued_at, state, attempt_count, "
            "rate_limit_count, last_failure_kind, quarantined_at "
            "FROM public.reddit_pm_delivery WHERE id = %s", (delivery["id"],)
        )
        self.assertEqual(before, after[:4])
        self.assertEqual(("pending", 0, 0, None, None), after[4:])
        self.assertEqual(
            (roundupId,),
            self.fetchone(
                "SELECT roundup_id FROM public.reddit_pm_delivery_roundup WHERE delivery_id = %s",
                (delivery["id"],),
            ),
        )

    def testDailyReportingSqlReturnsEventRateRuntimeAndDrainResultSets(self):
        with self.admin.cursor() as cursor:
            cursor.execute("SELECT current_date")
            databaseDate = cursor.fetchone()[0]
            cursor.execute(
                "INSERT INTO public.int_stats (date, stat_category, value, identifier) VALUES "
                "(clock_timestamp() - INTERVAL '23 hours 59 minutes', 'sub_requests', 10, "
                "'queue-drain-duration-seconds'), "
                "(clock_timestamp() - INTERVAL '2 hours', 'sub_requests', 20, "
                "'queue-drain-duration-seconds'), "
                "(clock_timestamp() - INTERVAL '24 hours 1 minute', 'sub_requests', 999, "
                "'queue-drain-duration-seconds'), "
                "(clock_timestamp() - INTERVAL '1 hour', 'sub_requests', 2, 'accepted'), "
                "(clock_timestamp() - INTERVAL '25 hours', 'sub_requests', 99, 'accepted'), "
                "(clock_timestamp() - INTERVAL '1 hour', 'sub_requests', 3, "
                "'http-429-deferred'), "
                "(clock_timestamp() - INTERVAL '1 hour', 'sub_requests', 5, "
                "'reddit-ratelimit-deferred'), "
                "(clock_timestamp() - INTERVAL '1 hour', 'exceptions', 4, "
                "'source=reddit event=handled_rate_limit'), "
                "(clock_timestamp() - INTERVAL '25 hours', 'exceptions', 50, "
                "'source=reddit event=handled_rate_limit'), "
                "(current_date - INTERVAL '1 day', 'runtime', 11, 'dailymail'), "
                "(current_date - INTERVAL '2 days', 'runtime', 7, 'weeklymail'), "
                "(current_date - INTERVAL '8 days', 'runtime', 100, 'dailymail'), "
                "(current_date - INTERVAL '1 day', 'runtime', 101, 'unrelated')"
            )
            resultSets = []
            reportingSql = "\n".join(
                line for line in (PROJECT_ROOT / "reporting" / "daily.sql").read_text().splitlines()
                if not line.lstrip().startswith("--")
            )
            statements = [
                statement.strip() for statement in reportingSql.split(";")
                if statement.strip()
            ]
            for statement in statements:
                cursor.execute(statement)
                if cursor.description:
                    resultSets.append(cursor.fetchall())

        self.assertEqual([
            [("accepted", 2), ("http-429-deferred", 3),
             ("reddit-ratelimit-deferred", 5)],
            [(2, 15, 20)],
            [("general_http_429", 4), ("pm_action_deferral", 8)],
            [("dailymail", databaseDate - datetime.timedelta(days=1), 11),
             ("weeklymail", databaseDate - datetime.timedelta(days=2), 7)],
        ], resultSets)
        self.assertEqual(
            (10,),
            self.fetchone(
                "SELECT count(*) FROM public.int_stats WHERE stat_category = 'sub_requests' "
                "AND identifier LIKE 'queue-%' AND identifier <> 'queue-drain-duration-seconds'"
            ),
        )

    def testValidCutoverPreviewCliIsReadOnlyAndPayloadFree(self):
        deliveryDate = self.deliveryDate
        self.addConfig(201, "boundary", "boundary", "daily")
        boundaryId = self.addWaitingRoundup(
            201, deliveryDate - datetime.timedelta(days=1),
            "boundary", "boundary", "daily",
        )
        self.addConfig(202, "recipient-secret", "candidate", "daily")
        candidateId = self.addWaitingRoundup(
            202, deliveryDate, "recipient-secret", "candidate", "daily"
        )
        before = (
            self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"),
            self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery_roundup"),
            self.fetchone(
                "SELECT status::text FROM public.roundup WHERE id = %s", (candidateId,)
            ),
        )

        result = self.runQueueCli(
            "reddit-pm-cutover-reconcile",
            "--action", "preview",
            "--delivery-date", deliveryDate.isoformat(),
            "--cadence", "daily",
            "--cutover-id", str(boundaryId),
            "--mail-time", "12",
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("created_candidates=1", result.stdout)
        self.assertIn("created=0", result.stdout)
        self.assertIn("failed=0", result.stdout)
        self.assertEqual("", result.stderr.strip())
        self.assertEqual(before, (
            self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery"),
            self.fetchone("SELECT count(*) FROM public.reddit_pm_delivery_roundup"),
            self.fetchone(
                "SELECT status::text FROM public.roundup WHERE id = %s", (candidateId,)
            ),
        ))
        combined = result.stdout + result.stderr
        for secret in SECRET_SENTINELS:
            self.assertNotIn(secret, combined)

    def testValidRequeueCliEmitsVisibleSanitizedAuditAndPreservesImmutableState(self):
        roundupId = self.addRoundups(1)[0]
        setup = self.store()
        delivery = setup.enqueueDelivery(
            "recipient-secret", "subject-secret", "body-secret", "daily", "good", [roundupId]
        )
        with self.admin.cursor() as cursor:
            cursor.execute(
                "UPDATE public.reddit_pm_delivery SET state = 'quarantined', attempt_count = 3, "
                "rate_limit_count = 7, next_attempt_at = clock_timestamp() + INTERVAL '1 day', "
                "last_failure_kind = 'server_error', last_failure_at = clock_timestamp(), "
                "quarantined_at = clock_timestamp() WHERE id = %s",
                (delivery["id"],),
            )
        before = self.fetchone(
            "SELECT id, recipient, subject, body, enqueued_at FROM public.reddit_pm_delivery "
            "WHERE id = %s",
            (delivery["id"],),
        )
        associationsBefore = self.fetchall(
            "SELECT roundup_id FROM public.reddit_pm_delivery_roundup "
            "WHERE delivery_id = %s ORDER BY roundup_id",
            (delivery["id"],),
        )

        result = self.runQueueCli(
            "reddit-pm-requeue",
            str(delivery["id"]),
            env=self.cliEnvironment(BUILD_TAG="queue-operator"),
        )

        self.assertEqual(reddit_pm_queue.EXIT_ACCEPTED, result.returncode, result.stderr)
        self.assertEqual(f"result=accepted delivery_id={delivery['id']}", result.stdout.strip())
        self.assertIn(
            f"actor=queue-operator deliveryId={delivery['id']} action=requeue outcome=accepted",
            result.stderr,
        )
        after = self.fetchone(
            "SELECT id, recipient, subject, body, enqueued_at, state, attempt_count, "
            "rate_limit_count, owner_token, claim_expires_at, last_failure_kind, "
            "last_failure_at, quarantined_at FROM public.reddit_pm_delivery WHERE id = %s",
            (delivery["id"],),
        )
        self.assertEqual(before, after[:5])
        self.assertEqual(
            ("pending", 0, 0, None, None, None, None, None),
            after[5:],
        )
        self.assertEqual(associationsBefore, self.fetchall(
            "SELECT roundup_id FROM public.reddit_pm_delivery_roundup "
            "WHERE delivery_id = %s ORDER BY roundup_id",
            (delivery["id"],),
        ))
        self.assertEqual(
            (1,),
            self.fetchone(
                "SELECT count(*) FROM public.int_stats WHERE stat_category = 'sub_requests' "
                "AND identifier = 'operator-requeue-success'"
            ),
        )
        combined = result.stdout + result.stderr
        for secret in SECRET_SENTINELS:
            self.assertNotIn(secret, combined)

    def testValidEmptyDispatchCliUsesProductionPostureWithoutConstructingPraw(self):
        result = self.runQueueCli("reddit-pm-dispatch")

        self.assertEqual(reddit_pm_queue.EXIT_NO_WORK, result.returncode, result.stderr)
        self.assertEqual("result=no_work", result.stdout.strip())
        self.assertNotIn("adapter", (result.stdout + result.stderr).lower())
        self.assertNotIn("praw", (result.stdout + result.stderr).lower())
        self.assertEqual(
            (1,),
            self.fetchone(
                "SELECT count(*) FROM public.int_stats "
                "WHERE stat_category = 'sub_requests' AND identifier = 'no-work'"
            ),
        )
        combined = result.stdout + result.stderr
        for secret in SECRET_SENTINELS:
            self.assertNotIn(secret, combined)

    def testValidStatusCliRunsInIsolatedProcessWithoutPayloadOutput(self):
        result = self.runQueueCli("reddit-pm-status")

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("active=0 quarantined=0", result.stdout)
        self.assertIn("head=none", result.stdout)
        combined = result.stdout + result.stderr
        for secret in SECRET_SENTINELS:
            self.assertNotIn(secret, combined)

    def testQueueStatusReportsCountsAndHeadWithoutPayload(self):
        firstId, secondId = self.addRoundups(2)
        setup = self.store()
        first = setup.enqueueDelivery(
            "reader-secret", "subject-secret", "body-secret", "daily", "good", [firstId]
        )
        setup.enqueueDelivery("two", "second", "body", "weekly", "good", [secondId])
        claim = setup.claimHead()

        status = setup.getQueueStatus()
        rendered = reddit_pm_queue.renderStatus(status)

        self.assertEqual(2, status["activeCount"])
        self.assertEqual(first["id"], status["head"]["id"])
        self.assertEqual("claimed", status["head"]["condition"])
        for secret in ("reader-secret", "subject-secret", "body-secret", claim["ownerToken"]):
            self.assertNotIn(secret, rendered)

    def testRequeueRefusesNonexistentPendingAndLiveClaimedRows(self):
        roundupId = self.addRoundups(1)[0]
        store = self.store()
        delivery = store.enqueueDelivery(
            "reader", "subject", "body", "daily", "good", [roundupId]
        )
        with self.assertRaises(InvalidDeliveryState):
            store.requeueDelivery(999999)
        with self.assertRaises(InvalidDeliveryState):
            store.requeueDelivery(delivery["id"])
        store.claimHead()
        with self.assertRaises(InvalidDeliveryState):
            store.requeueDelivery(delivery["id"])


if __name__ == "__main__":
    unittest.main()
