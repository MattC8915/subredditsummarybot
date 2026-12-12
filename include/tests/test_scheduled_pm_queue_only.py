"""Offline source-body contracts; no application imports, credentials, or database.

CLI ingress is covered by test_freshbot_producer_exit. These tests characterize
force/email compatibility and the unchanged SQL selection/transaction boundary.
Scripted cursors are not PostgreSQL execution or concurrency evidence.
"""
import ast
import contextlib
import datetime
from enum import Enum
import logging
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call


ROOT = Path(__file__).resolve().parents[2]


def loadDefinitions(relativePath, names, namespace):
    path = ROOT / relativePath
    tree = ast.parse(path.read_text())
    nodes: list[ast.stmt] = [node for node in tree.body
             if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names]
    assert {node.name for node in nodes if isinstance(node, (ast.FunctionDef, ast.ClassDef))} == set(names)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
    return SimpleNamespace(**namespace)


class MailFrequency(Enum):
    DAILY = "daily"
    WEEKLY = "weekly"

    def getNumDays(self):
        return 1 if self == self.DAILY else 7


class ScheduledCompatibilityTest(unittest.TestCase):

    def setUp(self):
        self.deliveryDate = datetime.date(2026, 10, 4)
        self.config = SimpleNamespace(config_id=17, username='reader', subreddit='python', delivery_method='REDDIT', day_to_post='sunday')
        self.const = SimpleNamespace(REDDIT_PM_PRODUCER_MODE_LEGACY='legacy_queue_aware', REDDIT_PM_PRODUCER_MODE_ENQUEUE='enqueue', MailFrequency=MailFrequency, DeliveryMethod=SimpleNamespace(REDDIT='REDDIT', EMAIL='EMAIL'), MatcherType=SimpleNamespace(POST='post', COMMENT='comment'), getEmailDeliveryDate=Mock(return_value=self.deliveryDate), getRedditPmProducerMode=Mock(side_effect=AssertionError('Do not consult legacy mode')))
        self.delivery = SimpleNamespace(handoffScheduledRoundup=Mock(return_value={'kind': 'empty'}), preflightScheduledRecipients=lambda configs, *a: configs, enqueueLongRoundupLinks=Mock(return_value=dict(created=0, existing=0, skipped=0, failed=0)), sendRoundupLinksToUserSynchronously=Mock())
        self.namespace: dict = dict(Const=self.const, MailFrequency=MailFrequency, logging=logging, log=Mock(), logMessage=Mock(), ProducerReport=Mock(), observeScoreRefresh=lambda *a: contextlib.nullcontext(), reddit_pm_delivery=self.delivery, ucdbh=SimpleNamespace(getConfigsForUser=Mock(return_value=[self.config]), getAllUserConfigs=Mock(return_value=[self.config])), message_db_helper=SimpleNamespace(getUsersThatHaveBeenMessagedToday=Mock(return_value={})), premade_config_db_helper=SimpleNamespace(getAllPremadeConfigIds=lambda: []), getAllVerifiedEmails=lambda: [self.config.username], loadMatcherBundles=lambda configs, *a, **k: [(c, ([], [])) for c in configs], gp=SimpleNamespace(sortSubreddits=lambda subs, configs: subs), get_last_x_days=lambda *a: [self.deliveryDate], selectScoreRefreshCandidates=lambda posts, *a, **k: posts, deduplicatePostsById=lambda posts: posts, updatePostScores=lambda posts, *a, **k: posts, renderRoundupSubject=lambda *a: 'subject', buildRoundupForDelivery=Mock(return_value=({}, {}, {})), findMatchesAndCreateRoundup=Mock(return_value=({}, 42)), sendRoundup=Mock(), markRoundupCompleted=Mock())
        loadDefinitions('include/roundup/create_and_send_roundup.py', ['RoundupProducerFailure', 'createRoundups', 'alreadySentMailForUserAndSub', 'matcherBundleContainsType'], self.namespace)
        self.commands = loadDefinitions('include/top_level_commands/commands.py', ['sendDailyMail', 'sendWeeklyMail', 'sendRoundupLinksToUser', 'sendRoundupLinks', '_finishScheduledRoundupsAndSweep'], self.namespace)

    def testExplicitForceBothCadencesKeepsSynchronousPathWithoutQueueOrReport(self):
        for command in (self.commands.sendDailyMail, self.commands.sendWeeklyMail):
            with self.subTest(command=command.__name__):
                command(24, user='reader', force_send=True)
        self.assertEqual(2, self.namespace['sendRoundup'].call_count)
        self.assertEqual(2, self.namespace['findMatchesAndCreateRoundup'].call_count)
        self.delivery.handoffScheduledRoundup.assert_not_called()
        self.delivery.enqueueLongRoundupLinks.assert_not_called()
        self.namespace['ProducerReport'].assert_not_called()
        self.namespace['message_db_helper'].getUsersThatHaveBeenMessagedToday.assert_not_called()
        self.const.getRedditPmProducerMode.assert_not_called()

    def testInboundRoundupCommandsRetainExplicitForceThroughRealRouter(self):
        from tests import test_sender_inbox_replies as inboxHarness
        harness = inboxHarness.SenderInboxTest()
        harness.setUp()
        commands, _ = harness.commands()
        commands.checkMessages.__globals__.update(sendDailyMail=self.commands.sendDailyMail, sendWeeklyMail=self.commands.sendWeeklyMail)
        for subject in ('roundup', 'weekly roundup', 'week roundup', 'roundup weekly'):
            with self.subTest(subject=subject):
                message = harness.message(author=SimpleNamespace(name='reader'), subject=subject, body='please', first_message_name=None, mark_read=Mock())
                harness.delivery.inbox.unread.return_value = [message]
                commands.checkMessages(reddit=harness.delivery, botUsername=inboxHarness.DELIVERY)
                message.mark_read.assert_called_once_with()
        self.assertEqual(4, self.namespace['sendRoundup'].call_count)
        self.delivery.handoffScheduledRoundup.assert_not_called()
        self.delivery.enqueueLongRoundupLinks.assert_not_called()
        self.namespace['ProducerReport'].assert_not_called()

    def testRepliesAndSubredditSubmissionsKeepTheirExistingWritePaths(self):

        class ModeratorConfig:
            is_special = False
            post_type = 'submission'
            create_thread_title = 'moderator title'
            subreddit = 'python'
            username = 'moderator'
            delivery_method = 'REDDIT'
        self.const.RecurringPostType = SimpleNamespace(SUBMISSION='submission')
        self.config.is_special = False
        writes = Mock()
        namespace = dict(self.namespace, post_to_reddit=writes, dbe=SimpleNamespace(executeSqlFetchOne=lambda *a: None), config_models=SimpleNamespace(ModeratorConfig=ModeratorConfig), renderRoundupBody=lambda *a, **k: 'body', renderDefaultPostfix=lambda *a, **k: 'postfix', getDayRangeHeaderForTitle=lambda *a: 'day range')
        producer = loadDefinitions('include/roundup/create_and_send_roundup.py', ['sendRoundup'], namespace)
        reply = object()
        producer.sendRoundup('subject', {}, 'reader', self.config, MailFrequency.DAILY, reply_obj=reply, roundup_id=42)
        writes.replyToRedditObject.assert_called_once_with(reply, 'subject\n\nbody')
        moderator = ModeratorConfig()
        producer.sendRoundup('subject', {}, 'moderator', moderator, MailFrequency.WEEKLY)
        writes.createRoundupSubmission.assert_called_once_with(title='moderator title', body='body', mod_config=moderator, reply_comment='postfix', range_for_title='day range')
        writes.sendMessageToRedditor.assert_not_called()
        self.delivery.handoffScheduledRoundup.assert_not_called()
        self.delivery.enqueueLongRoundupLinks.assert_not_called()

    def testEmailStillUsesExistingGenerationSendAndCompletionNotPmHandoff(self):
        self.config.delivery_method = 'EMAIL'
        for command in (self.commands.sendDailyMail, self.commands.sendWeeklyMail):
            command(12)
        self.assertEqual(2, self.namespace['findMatchesAndCreateRoundup'].call_count)
        self.assertEqual(2, self.namespace['sendRoundup'].call_count)
        self.assertEqual([call(42), call(42)], self.namespace['markRoundupCompleted'].call_args_list)
        self.delivery.handoffScheduledRoundup.assert_not_called()

    def testExplicitPerUserLinksStillUseSynchronousQueueAwareHelper(self):
        self.commands.sendRoundupLinksToUser('reader')
        self.delivery.sendRoundupLinksToUserSynchronously.assert_called_once_with('reader')
        self.delivery.enqueueLongRoundupLinks.assert_not_called()

    def testSuppliedDeliveryDateReachesSelectionGenerationAndSweep(self):
        suppliedDate = datetime.date(2026, 10, 5)
        for command, cadence in ((self.commands.sendDailyMail, MailFrequency.DAILY), (self.commands.sendWeeklyMail, MailFrequency.WEEKLY)):
            command(12, deliveryDate=suppliedDate)
            self.assertEqual(suppliedDate, self.namespace['ucdbh'].getAllUserConfigs.call_args.kwargs['deliveryDate'])
            self.assertEqual(suppliedDate, self.delivery.handoffScheduledRoundup.call_args.kwargs['deliveryDate'])
            self.delivery.enqueueLongRoundupLinks.assert_called_with(suppliedDate)
        self.const.getEmailDeliveryDate.assert_not_called()

    def testScheduledSweepReturnsCountsAndPreservesOriginalFailure(self):
        self.assertIs(self.delivery.enqueueLongRoundupLinks.return_value, self.commands.sendRoundupLinks())
        failure = RuntimeError('store unavailable')
        self.delivery.enqueueLongRoundupLinks.side_effect = failure
        with self.assertRaises(RuntimeError) as raised:
            self.commands.sendRoundupLinks()
        self.assertIs(failure, raised.exception)
        self.delivery.sendRoundupLinksToUserSynchronously.assert_not_called()


class LongSweepSelectionContractTest(unittest.TestCase):
    def setUp(self):
        from reddit_pm_senders import redditPmRecipientKey
        namespace = dict(
            redditPmRecipientKey=redditPmRecipientKey,
            RECIPIENT_TABLE="public.reddit_pm_recipient",
            datetime=datetime, SimpleNamespace=SimpleNamespace, Mock=Mock,
            DEFAULT_LEASE_SECONDS=60, DEFAULT_LOCK_TIMEOUT_MS=1000,
            DEFAULT_STATEMENT_TIMEOUT_MS=1000, DEFAULT_IDLE_TRANSACTION_TIMEOUT_MS=1000,
            ASSOCIATION_TABLE="public.reddit_pm_delivery_roundup",
            DELIVERY_TABLE="public.reddit_pm_delivery",
            renderRoundupLinksSubject=lambda count, day: "links " + day.isoformat(),
            renderRoundupLinksMessage=lambda rows: ",".join(str(row.roundup_id) for row in rows),
        )
        self.helper = loadDefinitions("include/db/reddit_pm_delivery_db_helper.py", [
            "DeliveryConflict", "LongRoundupSelectionConflict", "LongRoundupBatchFailure",
            "RedditPmDeliveryStore",
        ], namespace)
        self.fakes = loadDefinitions("include/tests/test_reddit_pm_delivery_db_helper.py", [
            "FakeCursor", "FakeConnection",
        ], namespace)
        self.deliveryDate = datetime.date(2026, 10, 4)

    def store(self, cursors):
        connection = self.fakes.FakeConnection(cursors)
        return self.helper.RedditPmDeliveryStore(connection)

    def testDiscoveryRestrictsDateAndExcludesEmailPremadeAssociatedAndSentRows(self):
        cursor = self.fakes.FakeCursor(fetchallResponses=[[]])
        store = self.store([cursor])
        self.assertEqual(dict(created=0, existing=0, skipped=0, failed=0, recipient_cooldown=0),
                         store.enqueueReadyLongRoundupBatches(self.deliveryDate))
        query, data = next((q, d) for q, d in cursor.executed if q.startswith("SELECT DISTINCT"))
        for clause in ("roundup.date = %s", "roundup.status IS NULL",
                       "roundup.delivery_config_id IS NULL", "association.roundup_id IS NULL"):
            self.assertIn(clause, query)
        self.assertNotIn(" OR ", query)
        self.assertEqual((self.deliveryDate, "%_PREMADEUSERNAME_DEFINITELYUNIQUE", "%@%"), data)
        self.assertEqual("BEGIN ISOLATION LEVEL READ COMMITTED", cursor.executed[0][0])
        store.connection.commit.assert_called_once_with()
        self.assertTrue(cursor.closed)

    def testRepeatedSweepDoesNotReassociateExpiredActiveOrSentRows(self):
        firstDiscovery = self.fakes.FakeCursor(fetchallResponses=[[("reader",)]])
        firstBatch = self.fakes.FakeCursor(fetchallResponses=[
            [(17,)], [(42, "python", "daily", None)], [(42,)],
            [(42, "python", "daily", None, False)]],
            fetchoneResponses=[("reader", "subredditsummarybot", [], None, False)])
        store = self.store([firstDiscovery, firstBatch])
        store._enqueueDeliveryWithCursor = Mock(return_value={"existing": False})
        self.assertEqual(1, store.enqueueReadyLongRoundupBatches(self.deliveryDate)["created"])
        self.assertEqual([42], store._enqueueDeliveryWithCursor.call_args.args[-1])
        for status, associated in ((None, True), ("good", False), ("super_good", False)):
            discovery = self.fakes.FakeCursor(fetchallResponses=[[("reader",)]])
            batch = self.fakes.FakeCursor(fetchallResponses=[
                [(17,)], [], [(42, "python", "daily", status, associated)]])
            store.connection.cursors.extend([discovery, batch])
            with self.subTest(status=status, associated=associated):
                self.assertEqual(dict(created=0, existing=0, skipped=1, failed=0, recipient_cooldown=0),
                                 store.enqueueReadyLongRoundupBatches(self.deliveryDate))
            candidateQueries = [q for q, d in batch.executed if "SELECT roundup.id," in q]
            self.assertEqual(2, len(candidateQueries))
            self.assertTrue(all("roundup.delivery_config_id IS NULL" in q for q in candidateQueries))
            self.assertIn("association.roundup_id IS NULL", candidateQueries[0])
            self.assertIn("roundup.status IS NULL", candidateQueries[0])
        store._enqueueDeliveryWithCursor.assert_called_once()
        self.assertTrue(firstDiscovery.closed and firstBatch.closed)

    def testCutoverDoesNotAdmitUnreviewedPreBoundaryOrIneligibleRows(self):
        def row(roundupId, **changes):
            values = dict(roundupId=roundupId, username="reader", subreddit="python", frequency="daily",
                          status=None, deliveryConfigId=None, deliveryId=None, configId=17,
                          configUsername="reader", configSubreddit="python", configFrequency="daily",
                          configMailTime=12, configDay="daily", configEnabled=True,
                          moderatorConfig=False, emailDelivery=False)
            values.update(changes)
            return tuple(values.values())

        rows = [row(1), row(2, deliveryId=91), row(3, status="good"),
                row(11, deliveryConfigId=17), row(12, moderatorConfig=True),
                row(13, emailDelivery=True), row(14, configId=None),
                row(15, configSubreddit="changed"), row(16, configMailTime=24)]
        cursor = self.fakes.FakeCursor(fetchallResponses=[rows])
        store = self.store([cursor])
        store._enqueueDeliveryWithCursor = Mock()
        result = store.reconcileLongRoundupCutover(
            "execute", self.deliveryDate, "daily", 10, [], 12)
        self.assertEqual(dict(created_candidates=0, created=0, already_active=1,
                              finalized=1, excluded=7, ambiguous=0, failed=0, recipient_cooldown=0), result)
        store._enqueueDeliveryWithCursor.assert_not_called()
        self.assertTrue(cursor.closed)

    def testChangingOwnershipDuringLockRollsBackWithoutEnqueue(self):
        cursor = self.fakes.FakeCursor(fetchallResponses=[
            [(17,)], [(42, "python", "daily", None)], [(42,)],
            [(42, "python", "daily", None, True)]])
        store = self.store([cursor])
        store._enqueueDeliveryWithCursor = Mock()
        with self.assertRaises(self.helper.LongRoundupSelectionConflict):
            store._enqueueReadyLongRoundupBatch("reader", self.deliveryDate)
        store._enqueueDeliveryWithCursor.assert_not_called()
        store.connection.rollback.assert_called_once_with()
        store.connection.commit.assert_not_called()
        self.assertTrue(cursor.closed)

    def testDiscoveryFailureRollsBackAndPropagatesWithoutPerRecipientFallback(self):
        cursor = self.fakes.FakeCursor()
        failure = RuntimeError("discovery failed")
        cursor.execute = Mock(side_effect=failure)
        store = self.store([cursor])
        store._enqueueReadyLongRoundupBatch = Mock()
        with self.assertRaises(RuntimeError) as raised:
            store.enqueueReadyLongRoundupBatches(self.deliveryDate)
        self.assertIs(failure, raised.exception)
        store._enqueueReadyLongRoundupBatch.assert_not_called()
        store.connection.rollback.assert_called_once_with()
        self.assertTrue(cursor.closed)


if __name__ == "__main__":
    unittest.main()
