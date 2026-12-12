import datetime
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import Mock, patch

from roundup import reddit_pm_delivery
from roundup import reddit_pm_queue
from roundup import create_and_send_roundup as roundup_producer
from top_level_commands import commands
from util import Const
from db import message_db_helper


class ScheduledRoundupHandoffTest(unittest.TestCase):

    class Config:
        config_id = 17
        username = 'reader'
        subreddit = 'python'
        frequency = Const.MailFrequency.DAILY
        delivery_method = Const.DeliveryMethod.REDDIT
        is_special = False

    class Matcher:
        matcher_id = 23
        matcher_type = Const.MatcherType.POST
        category = None
        priority = 1

        def getRoundupText(self):
            return '### Top posts\n\n'

    def testDailyShortRoundupPersistsAndEnqueuesWithoutRedditOrSleep(self):
        matcher = self.Matcher()
        roundup = {matcher: '* [A post](https://example.test)'}
        matchingPosts = {matcher: [Mock()]}
        matchingComments = {}
        store = Mock()
        store.persistScheduledRoundup.return_value = {'roundupId': 42, 'deliveryId': 91, 'state': 'pending', 'existing': False, 'kind': 'enqueued'}
        with patch.object(reddit_pm_delivery, 'createRedditPmDeliveryStore', return_value=store), patch.object(reddit_pm_delivery.post_to_reddit, 'sendMessageToRedditor') as sendMessage, patch.object(reddit_pm_delivery, '_recordProducerEvent') as recordMetric, patch.object(reddit_pm_delivery, 'time', create=True) as timeModule:
            result = reddit_pm_delivery.handoffScheduledRoundup(self.Config(), Const.MailFrequency.DAILY, 'Your Daily /r/python Roundup for Wednesday, September 23 2026', roundup, matchingPosts, matchingComments, [datetime.date(2026, 9, 23)], deliveryDate=datetime.date(2026, 9, 24))
        self.assertEqual('enqueued', result['kind'])
        store.persistScheduledRoundup.assert_called_once()
        arguments = store.persistScheduledRoundup.call_args.kwargs
        self.assertEqual('reader', arguments['recipient'])
        self.assertEqual('daily', arguments['cadence'])
        self.assertEqual('good', arguments['successRoundupStatus'])
        self.assertEqual(datetime.date(2026, 9, 24), arguments['deliveryDate'])
        self.assertEqual('Your Daily /r/python Roundup for Wednesday, September 23 2026', arguments['subject'])
        self.assertIn(f'{Const.getBaseUrl()}/roundups/42', arguments['bodyFactory'](42))
        sendMessage.assert_not_called()
        timeModule.sleep.assert_not_called()
        recordMetric.assert_called_once_with('enqueue-created', None, None)
        store.close.assert_called_once_with()

    def testCommittedOrdinaryHandoffSurvivesSanitizedCloseFailure(self):
        store = Mock()
        store.persistScheduledRoundup.return_value = {'roundupId': 42, 'deliveryId': 91, 'state': 'pending', 'existing': False, 'kind': 'enqueued'}
        store.close.side_effect = RuntimeError('recipient-secret body-secret')
        with self.assertLogs(reddit_pm_delivery.loggerName, level='ERROR') as captured:
            result = reddit_pm_delivery.handoffScheduledRoundup(self.Config(), Const.MailFrequency.DAILY, 'subject', {}, {}, {}, [datetime.date(2026, 9, 23)], storeFactory=lambda: store)
        self.assertEqual('enqueued', result['kind'])
        self.assertIn('cleanup failed', ' '.join(captured.output).lower())
        self.assertNotIn('recipient-secret', ' '.join(captured.output))

    def testPrimaryOrdinaryHandoffFailureSurvivesSanitizedCloseFailure(self):
        primary = RuntimeError('primary-secret')
        store = Mock()
        store.persistScheduledRoundup.side_effect = primary
        store.close.side_effect = RuntimeError('cleanup-secret')
        with self.assertLogs(reddit_pm_delivery.loggerName, level='ERROR') as captured:
            with self.assertRaises(RuntimeError) as raised:
                reddit_pm_delivery.handoffScheduledRoundup(self.Config(), Const.MailFrequency.DAILY, 'subject', {}, {}, {}, [datetime.date(2026, 9, 23)], storeFactory=lambda: store)
        self.assertIs(primary, raised.exception)
        rendered = ' '.join(captured.output)
        self.assertIn('cleanup failed', rendered.lower())
        self.assertNotIn('cleanup-secret', rendered)

    def testScheduledDailyAndWeeklyUseHandoffInsteadOfSynchronousSender(self):
        for frequency in (Const.MailFrequency.DAILY, Const.MailFrequency.WEEKLY):
            config = self.Config()
            config.frequency = frequency
            matcherBundle = ([self.Matcher()], [])
            renderedRoundup = {matcherBundle[0][0]: 'body'}
            with self.subTest(frequency=frequency.value), patch.object(roundup_producer.message_db_helper, 'getUsersThatHaveBeenMessagedToday', return_value={}), patch.object(roundup_producer.premade_config_db_helper, 'getAllPremadeConfigIds', return_value=[]), patch.object(roundup_producer, 'getAllVerifiedEmails', return_value=set()), patch.object(roundup_producer, 'loadMatcherBundles', return_value=[(config, matcherBundle)]), patch.object(roundup_producer.gp, 'sortSubreddits', return_value=['python']), patch.object(roundup_producer.db.db_get_posts, 'getPostsFromDb', return_value=[]), patch.object(roundup_producer, 'updatePostScores', return_value=[]), patch.object(roundup_producer, 'renderRoundupSubject', return_value='subject'), patch.object(roundup_producer, 'buildRoundupForDelivery', return_value=(renderedRoundup, {}, {}), create=True), patch.object(roundup_producer.reddit_pm_delivery, 'handoffScheduledRoundup', return_value={'kind': 'enqueued', 'deliveryId': 91, 'roundupId': 42, 'state': 'pending', 'existing': False}) as handoff, patch.object(roundup_producer, 'sendRoundup') as sendRoundup, patch.object(roundup_producer.log, 'logMessage'):
                roundup_producer.createRoundups([config], frequency, deliveryMode='enqueue', deliveryDate=datetime.date(2026, 9, 23))
            handoff.assert_called_once()
            sendRoundup.assert_not_called()

    def testScheduledLongRoundupStaysWaitingWithoutSynchronousSweep(self):
        config = self.Config()
        matcher = self.Matcher()
        matcherBundle = ([matcher], [])
        with patch.object(roundup_producer.message_db_helper, 'getUsersThatHaveBeenMessagedToday', return_value={}), patch.object(roundup_producer.premade_config_db_helper, 'getAllPremadeConfigIds', return_value=[]), patch.object(roundup_producer, 'getAllVerifiedEmails', return_value=set()), patch.object(roundup_producer, 'loadMatcherBundles', return_value=[(config, matcherBundle)]), patch.object(roundup_producer.gp, 'sortSubreddits', return_value=['python']), patch.object(roundup_producer.db.db_get_posts, 'getPostsFromDb', return_value=[]), patch.object(roundup_producer, 'updatePostScores', return_value=[]), patch.object(roundup_producer, 'renderRoundupSubject', return_value='subject'), patch.object(roundup_producer, 'buildRoundupForDelivery', return_value=({matcher: 'body'}, {}, {})), patch.object(roundup_producer.reddit_pm_delivery, 'handoffScheduledRoundup', return_value={'kind': 'long_waiting', 'deliveryId': None, 'roundupId': 42, 'state': None}), patch.object(roundup_producer.reddit_pm_delivery, 'sendRoundupLinksToUserSynchronously') as sweep, patch.object(roundup_producer.post_to_reddit, 'sendMessageToRedditor') as sendMessage, patch.object(roundup_producer.log, 'logMessage'):
            roundup_producer.createRoundups([config], Const.MailFrequency.DAILY, deliveryMode='enqueue', deliveryDate=datetime.date(2026, 9, 23))
        sweep.assert_not_called()
        sendMessage.assert_not_called()

    def testPerConfigFailuresAggregateAfterIndependentHandoffsAndLogsStayPayloadFree(self):
        firstConfig = self.Config()
        firstConfig.config_id = 17
        firstConfig.username = 'recipient-secret-one'
        secondConfig = self.Config()
        secondConfig.config_id = 18
        secondConfig.username = 'recipient-secret-two'
        matcher = self.Matcher()
        matcherBundle = ([matcher], [])
        renderedRoundup = {matcher: 'body-secret'}
        with patch.object(roundup_producer.message_db_helper, 'getUsersThatHaveBeenMessagedToday', return_value={}), patch.object(roundup_producer.premade_config_db_helper, 'getAllPremadeConfigIds', return_value=[]), patch.object(roundup_producer, 'getAllVerifiedEmails', return_value=set()), patch.object(roundup_producer, 'loadMatcherBundles', return_value=[(firstConfig, matcherBundle), (secondConfig, matcherBundle)]), patch.object(roundup_producer.gp, 'sortSubreddits', return_value=['python']), patch.object(roundup_producer.db.db_get_posts, 'getPostsFromDb', return_value=[]), patch.object(roundup_producer, 'updatePostScores', return_value=[]), patch.object(roundup_producer, 'renderRoundupSubject', return_value='subject-secret'), patch.object(roundup_producer, 'buildRoundupForDelivery', return_value=(renderedRoundup, {}, {})), patch.object(roundup_producer.reddit_pm_delivery, 'handoffScheduledRoundup', side_effect=[RuntimeError('body-secret recipient-secret-one'), {'kind': 'enqueued', 'deliveryId': 92, 'roundupId': 43, 'state': 'pending', 'existing': False}]) as handoff, patch.object(roundup_producer.log, 'logMessage') as logMessage, patch.object(roundup_producer.log, 'logException') as logException:
            with self.assertRaises(roundup_producer.RoundupProducerFailure) as raised:
                roundup_producer.createRoundups([firstConfig, secondConfig], Const.MailFrequency.DAILY, deliveryMode='enqueue', deliveryDate=datetime.date(2026, 9, 23))
        self.assertEqual(2, handoff.call_count)
        self.assertEqual(1, len(raised.exception.failures))
        logException.assert_not_called()
        logged = ' '.join((str(call.args[0]) for call in logMessage.call_args_list))
        for secret in ('recipient-secret-one', 'recipient-secret-two', 'subject-secret', 'body-secret', 'python'):
            self.assertNotIn(secret, logged)

    def testSubjectRenderingFailureDoesNotPreventLaterConfigHandoff(self):
        firstConfig = self.Config()
        firstConfig.config_id = 17
        secondConfig = self.Config()
        secondConfig.config_id = 18
        matcher = self.Matcher()
        matcherBundle = ([matcher], [])
        with patch.object(roundup_producer.message_db_helper, 'getUsersThatHaveBeenMessagedToday', return_value={}), patch.object(roundup_producer.premade_config_db_helper, 'getAllPremadeConfigIds', return_value=[]), patch.object(roundup_producer, 'getAllVerifiedEmails', return_value=set()), patch.object(roundup_producer, 'loadMatcherBundles', return_value=[(firstConfig, matcherBundle), (secondConfig, matcherBundle)]), patch.object(roundup_producer.gp, 'sortSubreddits', return_value=['python']), patch.object(roundup_producer.db.db_get_posts, 'getPostsFromDb', return_value=[]), patch.object(roundup_producer, 'updatePostScores', return_value=[]), patch.object(roundup_producer, 'renderRoundupSubject', side_effect=[RuntimeError('subject failure'), 'subject']), patch.object(roundup_producer, 'buildRoundupForDelivery', return_value=({matcher: 'body'}, {}, {})), patch.object(roundup_producer.reddit_pm_delivery, 'handoffScheduledRoundup', return_value={'kind': 'enqueued', 'deliveryId': 92, 'roundupId': 43, 'state': 'pending', 'existing': False}) as handoff, patch.object(roundup_producer.log, 'logMessage'):
            with self.assertRaises(roundup_producer.RoundupProducerFailure) as raised:
                roundup_producer.createRoundups([firstConfig, secondConfig], Const.MailFrequency.DAILY, deliveryMode='enqueue', deliveryDate=datetime.date(2026, 9, 23))
        self.assertEqual(1, handoff.call_count)
        self.assertEqual(1, len(raised.exception.failures))

    def testMatcherLoadFailureIsAggregatedAfterLaterConfigHandoff(self):
        firstConfig = self.Config()
        firstConfig.config_id = 17
        secondConfig = self.Config()
        secondConfig.config_id = 18
        matcher = self.Matcher()
        with patch.object(roundup_producer.message_db_helper, 'getUsersThatHaveBeenMessagedToday', return_value={}), patch.object(roundup_producer.premade_config_db_helper, 'getAllPremadeConfigIds', return_value=[]), patch.object(roundup_producer, 'getAllVerifiedEmails', return_value=set()), patch.object(roundup_producer.mdbh, 'getMatchersAndCategoriesForSubreddit', side_effect=[RuntimeError('matcher-secret'), ([matcher], [])]), patch.object(roundup_producer.gp, 'sortSubreddits', return_value=['python']), patch.object(roundup_producer.db.db_get_posts, 'getPostsFromDb', return_value=[]), patch.object(roundup_producer, 'updatePostScores', return_value=[]), patch.object(roundup_producer, 'renderRoundupSubject', return_value='subject'), patch.object(roundup_producer, 'buildRoundupForDelivery', return_value=({matcher: 'body'}, {}, {})), patch.object(roundup_producer.reddit_pm_delivery, 'handoffScheduledRoundup', return_value={'kind': 'enqueued', 'deliveryId': 92, 'roundupId': 43, 'state': 'pending', 'existing': False}) as handoff, patch.object(roundup_producer.log, 'logMessage') as logMessage:
            with self.assertRaises(roundup_producer.RoundupProducerFailure) as raised:
                roundup_producer.createRoundups([firstConfig, secondConfig], Const.MailFrequency.DAILY, deliveryMode='enqueue', deliveryDate=datetime.date(2026, 9, 23))
        self.assertEqual(1, handoff.call_count)
        self.assertEqual(1, len(raised.exception.failures))
        logged = ' '.join((str(call.args[0]) for call in logMessage.call_args_list))
        self.assertIn('matcher-secret', logged)

    def testLegacyInvalidForceSendAndEmailPathsCreateNoQueueWork(self):
        cases = [(None, False, Const.DeliveryMethod.REDDIT), ('invalid', False, Const.DeliveryMethod.REDDIT), ('legacy_queue_aware', False, Const.DeliveryMethod.REDDIT), ('enqueue', True, Const.DeliveryMethod.REDDIT), ('enqueue', False, Const.DeliveryMethod.EMAIL)]
        for deliveryMode, forceSend, deliveryMethod in cases:
            config = self.Config()
            config.delivery_method = deliveryMethod
            matcher = self.Matcher()
            matcherBundle = ([matcher], [])
            kwargs = {'force_send': forceSend, 'deliveryDate': datetime.date(2026, 9, 23)}
            if deliveryMode is not None:
                kwargs['deliveryMode'] = deliveryMode
            with self.subTest(deliveryMode=deliveryMode, forceSend=forceSend, deliveryMethod=deliveryMethod), patch.object(roundup_producer.message_db_helper, 'getUsersThatHaveBeenMessagedToday', return_value={}), patch.object(roundup_producer.premade_config_db_helper, 'getAllPremadeConfigIds', return_value=[]), patch.object(roundup_producer, 'getAllVerifiedEmails', return_value={config.username.lower()}), patch.object(roundup_producer, 'loadMatcherBundles', return_value=[(config, matcherBundle)]), patch.object(roundup_producer.gp, 'sortSubreddits', return_value=['python']), patch.object(roundup_producer.db.db_get_posts, 'getPostsFromDb', return_value=[]), patch.object(roundup_producer, 'updatePostScores', return_value=[]), patch.object(roundup_producer, 'renderRoundupSubject', return_value='subject'), patch.object(roundup_producer, 'findMatchesAndCreateRoundup', return_value=({matcher: 'body'}, 42)), patch.object(roundup_producer, 'sendRoundup') as sendRoundup, patch.object(roundup_producer, 'markRoundupCompleted') as markCompleted, patch.object(roundup_producer.reddit_pm_delivery, 'handoffScheduledRoundup') as handoff, patch.object(roundup_producer.log, 'logMessage'):
                roundup_producer.createRoundups([config], Const.MailFrequency.DAILY, **kwargs)
            handoff.assert_not_called()
            sendRoundup.assert_called_once()
            if deliveryMethod == Const.DeliveryMethod.EMAIL:
                markCompleted.assert_called_once_with(42)
            else:
                markCompleted.assert_not_called()

    def testEmailFailureInEnqueueModeKeepsLegacyPerConfigHandling(self):
        config = self.Config()
        config.delivery_method = Const.DeliveryMethod.EMAIL
        matcher = self.Matcher()
        matcherBundle = ([matcher], [])
        with patch.object(roundup_producer.message_db_helper, 'getUsersThatHaveBeenMessagedToday', return_value={}), patch.object(roundup_producer.premade_config_db_helper, 'getAllPremadeConfigIds', return_value=[]), patch.object(roundup_producer, 'getAllVerifiedEmails', return_value={config.username.lower()}), patch.object(roundup_producer, 'loadMatcherBundles', return_value=[(config, matcherBundle)]), patch.object(roundup_producer.gp, 'sortSubreddits', return_value=['python']), patch.object(roundup_producer.db.db_get_posts, 'getPostsFromDb', return_value=[]), patch.object(roundup_producer, 'updatePostScores', return_value=[]), patch.object(roundup_producer, 'renderRoundupSubject', return_value='subject'), patch.object(roundup_producer, 'findMatchesAndCreateRoundup', side_effect=RuntimeError('email failure')), patch.object(roundup_producer.log, 'logMessage'), patch.object(roundup_producer.log, 'logException') as logException:
            roundup_producer.createRoundups([config], Const.MailFrequency.DAILY, deliveryMode='enqueue', deliveryDate=datetime.date(2026, 9, 23))
        logException.assert_called_once()


class ProducerModeTest(unittest.TestCase):
    def testMissingAndInvalidModesFailClosedToLegacyQueueAware(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual("legacy_queue_aware", Const.getRedditPmProducerMode())
        with patch.dict(os.environ, {"REDDIT_PM_PRODUCER_MODE": "invalid"}, clear=True):
            self.assertEqual("legacy_queue_aware", Const.getRedditPmProducerMode())

    def testOnlyExplicitEnqueueEnablesDurableHandoff(self):
        with patch.dict(os.environ, {"REDDIT_PM_PRODUCER_MODE": "enqueue"}, clear=True):
            self.assertEqual("enqueue", Const.getRedditPmProducerMode())
        with patch.dict(os.environ,
                        {"REDDIT_PM_PRODUCER_MODE": "legacy_queue_aware"}, clear=True):
            self.assertEqual("legacy_queue_aware", Const.getRedditPmProducerMode())

    def testScheduledDailyAndWeeklyPassModeAndFailuresExitAfterCleanup(self):
        with patch.dict(os.environ, {"REDDIT_PM_PRODUCER_MODE": "enqueue"}, clear=True), \
                patch.object(commands.ucdbh, "getAllUserConfigs", return_value=[]), \
                patch.object(commands, "createRoundups") as createRoundups, \
                patch.object(commands.reddit_pm_delivery, "enqueueLongRoundupLinks"):
            commands.sendDailyMail(12, deliveryDate=datetime.date(2026, 9, 23))
            commands.sendWeeklyMail(12, deliveryDate=datetime.date(2026, 9, 23))

        self.assertEqual("enqueue", createRoundups.call_args_list[0].kwargs["deliveryMode"])
        self.assertEqual("enqueue", createRoundups.call_args_list[1].kwargs["deliveryMode"])
        code = textwrap.dedent("""
            import os
            from pathlib import Path
            import sys
            from unittest.mock import patch

            import types
            mirror = types.ModuleType("gather.mirrorbot.MirrorBot")
            def forbidden(*args, **kwargs):
                raise AssertionError("unrelated mirror service invoked")
            mirror.runMirrorbot = mirror.testMirrorbot = mirror.runLastChance = forbidden
            sys.modules[mirror.__name__] = mirror
            import freshBot
            from roundup.create_and_send_roundup import RoundupProducerFailure
            from util import Const

            command = sys.argv[1]
            marker = Path(os.environ["SUMMARYBOT_PRODUCER_CLEANUP_MARKER"])

            class Session:
                def close(self):
                    marker.write_text("closed")

            failure = RoundupProducerFailure(
                Const.MailFrequency.DAILY if command == "dailymail"
                else Const.MailFrequency.WEEKLY,
                [RuntimeError("producer-secret")],
            )
            target = "sendDailyMail" if command == "dailymail" else "sendWeeklyMail"
            with patch.object(freshBot, "setupCustomLogger"), \
                    patch.object(freshBot, "setupDbConnection"), \
                    patch.object(freshBot, "setCurrentMode"), \
                    patch.object(freshBot, "logMessage"), \
                    patch.object(freshBot, "logException"), \
                    patch.object(freshBot, "createScoreRefreshSession", return_value=Session()), \
                    patch.object(freshBot, target, side_effect=failure):
                sys.argv = ["freshBot.py", command]
                freshBot.main()
        """)
        for command in ("dailymail", "weeklymail"):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as tempDir:
                marker = Path(tempDir) / "closed"
                env = dict(os.environ)
                env["PYTHONPATH"] = os.pathsep.join(("include", "flask-api"))
                env["SUMMARYBOT_PRODUCER_CLEANUP_MARKER"] = str(marker)
                result = subprocess.run(
                    [sys.executable, "-c", code, command],
                    cwd=Path(__file__).resolve().parents[2], env=env,
                    capture_output=True, text=True, timeout=15,
                )
                self.assertNotEqual(0, result.returncode)
                self.assertTrue(marker.exists(), result.stdout + result.stderr)
                self.assertEqual("closed", marker.read_text())
                self.assertNotIn("producer-secret", result.stdout + result.stderr)

    def testInboundForceSendAlwaysUsesLegacyQueueAwareMode(self):
        with patch.dict(os.environ, {"REDDIT_PM_PRODUCER_MODE": "enqueue"}, clear=True), \
                patch.object(commands.ucdbh, "getConfigsForUser", return_value=[]), \
                patch.object(commands, "createRoundups") as createRoundups:
            commands.sendDailyMail(
                24, user="reader", force_send=True,
                deliveryDate=datetime.date(2026, 9, 23),
            )
            commands.sendWeeklyMail(
                24, user="reader", force_send=True,
                deliveryDate=datetime.date(2026, 9, 23),
            )

        self.assertEqual(
            "legacy_queue_aware", createRoundups.call_args_list[0].kwargs["deliveryMode"]
        )
        self.assertEqual(
            "legacy_queue_aware", createRoundups.call_args_list[1].kwargs["deliveryMode"]
        )

    def testScheduledEnqueueRunsLongSweepAfterOrdinaryHandoffs(self):
        deliveryDate = datetime.date(2026, 9, 23)
        events = []
        with patch.dict(os.environ, {"REDDIT_PM_PRODUCER_MODE": "enqueue"}, clear=True), \
                patch.object(commands.ucdbh, "getAllUserConfigs", return_value=[]), \
                patch.object(commands, "createRoundups",
                             side_effect=lambda *args, **kwargs: events.append("ordinary")), \
                patch.object(commands.reddit_pm_delivery, "enqueueLongRoundupLinks",
                             side_effect=lambda *args, **kwargs: events.append("long")) as sweep:
            commands.sendDailyMail(12, deliveryDate=deliveryDate)

        self.assertEqual(["ordinary", "long"], events)
        sweep.assert_called_once_with(deliveryDate)

    def testLongSweepFailureJoinsExistingProducerFailure(self):
        ordinaryFailure = roundup_producer.RoundupProducerFailure(
            Const.MailFrequency.WEEKLY, [RuntimeError("ordinary-secret")]
        )
        with patch.dict(os.environ, {"REDDIT_PM_PRODUCER_MODE": "enqueue"}, clear=True), \
                patch.object(commands.ucdbh, "getAllUserConfigs", return_value=[]), \
                patch.object(commands, "createRoundups", side_effect=ordinaryFailure), \
                patch.object(commands.reddit_pm_delivery, "enqueueLongRoundupLinks",
                             side_effect=RuntimeError("long-secret")):
            with self.assertRaises(roundup_producer.RoundupProducerFailure) as raised:
                commands.sendWeeklyMail(
                    12, deliveryDate=datetime.date(2026, 9, 23)
                )

        self.assertEqual(2, len(raised.exception.failures))

class CutoverReconciliationValidationTest(unittest.TestCase):
    def testCommittedLongBatchAndReconciliationResultsSurviveCloseFailure(self):
        longResult = {"created": 1, "existing": 0, "skipped": 0, "failed": 0}
        reconciliationResult = {
            "created_candidates": 1, "created": 1, "already_active": 0,
            "finalized": 0, "excluded": 0, "ambiguous": 0, "failed": 0,
        }
        longStore = Mock()
        longStore.enqueueReadyLongRoundupBatches.return_value = longResult
        longStore.close.side_effect = RuntimeError("long-cleanup-secret")
        reconciliationStore = Mock()
        reconciliationStore.reconcileLongRoundupCutover.return_value = reconciliationResult
        reconciliationStore.close.side_effect = RuntimeError("reconcile-cleanup-secret")

        with self.assertLogs(reddit_pm_delivery.loggerName, level="ERROR") as captured:
            self.assertIs(
                longResult,
                reddit_pm_delivery.enqueueLongRoundupLinks(
                    datetime.date(2026, 9, 23), storeFactory=lambda: longStore
                ),
            )
            self.assertIs(
                reconciliationResult,
                reddit_pm_delivery.reconcileLongRoundupCutover(
                    "execute", datetime.date(2026, 9, 23), "daily", 42, [], 12,
                    storeFactory=lambda: reconciliationStore,
                ),
            )

        rendered = " ".join(captured.output)
        self.assertEqual(2, rendered.lower().count("cleanup failed"))
        self.assertNotIn("long-cleanup-secret", rendered)
        self.assertNotIn("reconcile-cleanup-secret", rendered)

    def testInvalidInputsFailBeforeOpeningDatabase(self):
        invalidCases = [
            {"action": "apply", "deliveryDate": "2026-09-23", "cadence": "daily",
             "cutoverId": 1, "preCutoverRoundupIds": [], "mailTime": 12},
            {"action": "preview", "deliveryDate": "09/23/2026", "cadence": "daily",
             "cutoverId": 1, "preCutoverRoundupIds": [], "mailTime": 12},
            {"action": "preview", "deliveryDate": "2026-09-23", "cadence": "monthly",
             "cutoverId": 1, "preCutoverRoundupIds": [], "mailTime": 12},
            {"action": "preview", "deliveryDate": "2026-09-23", "cadence": "daily",
             "cutoverId": 0, "preCutoverRoundupIds": [], "mailTime": 12},
            {"action": "preview", "deliveryDate": "2026-09-23", "cadence": "daily",
             "cutoverId": 1, "preCutoverRoundupIds": [2, "bad"], "mailTime": 12},
            {"action": "preview", "deliveryDate": "2026-09-23", "cadence": "daily",
             "cutoverId": 1, "preCutoverRoundupIds": [], "mailTime": 26},
            {"action": "preview", "deliveryDate": "2026-09-23", "cadence": "daily",
             "cutoverId": 20000, "preCutoverRoundupIds": list(range(1, 10002)),
             "mailTime": 12},
        ]
        for arguments in invalidCases:
            storeFactory = Mock()
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                reddit_pm_delivery.reconcileLongRoundupCutover(
                    storeFactory=storeFactory, **arguments
                )
            storeFactory.assert_not_called()

    def testCliDefaultsToPreviewAndPrintsOnlySanitizedCounts(self):
        output = []
        result = {
            "created_candidates": 1,
            "created": 0,
            "already_active": 2,
            "finalized": 3,
            "excluded": 4,
            "ambiguous": 5,
            "failed": 0,
        }
        with patch.object(
                reddit_pm_delivery, "reconcileLongRoundupCutover", return_value=result
        ) as reconcile:
            exitCode = reddit_pm_delivery.cutoverReconciliationMain(
                ["--delivery-date", "2026-09-23", "--cadence", "daily",
                 "--cutover-id", "42", "--mail-time", "12"],
                output=output.append,
            )

        self.assertEqual(0, exitCode)
        self.assertEqual("preview", reconcile.call_args.args[0])
        rendered = " ".join(output)
        for key, value in result.items():
            self.assertIn(f"{key}={value}", rendered)
        for secret in ("reader-secret", "subreddit-secret", "subject-secret", "body-secret"):
            self.assertNotIn(secret, rendered)

    def testCliReturnsNonzeroWhenAnyReconciliationGroupFails(self):
        result = {
            "created_candidates": 2,
            "created": 1,
            "already_active": 0,
            "finalized": 0,
            "excluded": 0,
            "ambiguous": 0,
            "failed": 1,
        }
        with patch.object(
                reddit_pm_delivery, "reconcileLongRoundupCutover", return_value=result
        ):
            exitCode = reddit_pm_delivery.cutoverReconciliationMain(
                ["--action", "execute", "--delivery-date", "2026-09-23",
                 "--cadence", "daily", "--cutover-id", "42", "--mail-time", "12"],
                output=lambda value: None,
            )

        self.assertEqual(1, exitCode)

    def testCliSanitizesConstructionQueryAndCleanupFailures(self):
        arguments = [
            "--delivery-date", "2026-09-23", "--cadence", "daily",
            "--cutover-id", "42", "--mail-time", "12",
        ]
        failures = (
            RuntimeError("construction-secret"),
            RuntimeError("query-secret"),
            RuntimeError("cleanup-secret"),
        )
        for failure in failures:
            output = []
            with patch.object(
                    reddit_pm_delivery, "reconcileLongRoundupCutover", side_effect=failure
            ):
                exitCode = reddit_pm_delivery.cutoverReconciliationMain(
                    arguments, output=output.append
                )

            self.assertEqual(70, exitCode)
            self.assertEqual(
                ["result=error detail=cutover_reconciliation_failed"], output
            )
            rendered = " ".join(output)
            for secret in ("construction-secret", "query-secret", "cleanup-secret"):
                self.assertNotIn(secret, rendered)

    def testCliSubprocessFailureHasNoTracebackOrExceptionText(self):
        code = textwrap.dedent("""
            from unittest.mock import patch
            from roundup import reddit_pm_delivery

            with patch.object(
                    reddit_pm_delivery, "reconcileLongRoundupCutover",
                    side_effect=RuntimeError("subprocess-secret")):
                raise SystemExit(reddit_pm_delivery.cutoverReconciliationMain([
                    "--delivery-date", "2026-09-23", "--cadence", "daily",
                    "--cutover-id", "42", "--mail-time", "12",
                ]))
        """)
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(("include", "flask-api"))
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[2],
            env=env, capture_output=True, text=True, timeout=15,
        )

        self.assertEqual(70, result.returncode)
        self.assertEqual(
            "result=error detail=cutover_reconciliation_failed", result.stdout.strip()
        )
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("subprocess-secret", result.stdout + result.stderr)


class QueueModuleSurfaceTest(unittest.TestCase):
    def testRoundupDeliveryDoesNotReexportQueueOperatorSurface(self):
        for name in ("dispatchOne", "queueStatus", "requeueQuarantined"):
            self.assertFalse(hasattr(reddit_pm_delivery, name), name)


class QueueAwareSelectionTest(unittest.TestCase):
    def testLegacyLongRoundupSweepExcludesActivelyAssociatedNullStatusRows(self):
        with patch.object(message_db_helper.dbe, "executeSqlFetchAll",
                          return_value=[("finalized", "python"), ("active", "ruby")]) as fetch:
            handled = message_db_helper.getUsersThatHaveBeenMessagedToday(
                Const.MailFrequency.DAILY, deliveryDate=datetime.date(2026, 9, 24)
            )
        query = fetch.call_args.args[0]
        self.assertIn("roundup.status IS NOT NULL", query)
        self.assertIn("reddit_pm_delivery_roundup", query)
        self.assertIn("association.roundup_id IS NOT NULL", query)
        self.assertEqual((datetime.date(2026, 9, 24), "daily"), fetch.call_args.args[1])
        self.assertEqual({"finalized": ["python"], "active": ["ruby"]}, handled)

        with patch.object(
                reddit_pm_delivery.dbe,
                "executeSqlFetchAll",
                side_effect=[[(17,)], []],
        ) as fetch, patch.object(reddit_pm_delivery, "logMessage"):
            reddit_pm_delivery.sendRoundupLinksToUserSynchronously("reader")

        query = fetch.call_args_list[1].args[0]
        self.assertIn("reddit_pm_delivery_roundup", query)
        self.assertIn("association.roundup_id IS NULL", query)


if __name__ == "__main__":
    unittest.main()


class ProducerDiagnosticIntegrationTest(unittest.TestCase):

    def setUp(self):
        import contextlib
        import json
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.events = []
        self.configs = []
        self.stack.enter_context(patch.dict(os.environ, {'REDDIT_PM_PRODUCER_MODE': 'enqueue'}))

        def capture(line, *args):
            if line.startswith('roundup_producer '):
                self.events.append(json.loads(line.split(' ', 1)[1]))
        self.mock(roundup_producer.log, 'logMessage', side_effect=capture)
        self.mock(roundup_producer.log, 'logException')
        self.mock(commands.ucdbh, 'getAllUserConfigs', side_effect=lambda *a, **k: self.configs)
        self.mock(roundup_producer.message_db_helper, 'getUsersThatHaveBeenMessagedToday', return_value={})
        self.mock(roundup_producer.premade_config_db_helper, 'getAllPremadeConfigIds', return_value=[])
        self.mock(roundup_producer, 'getAllVerifiedEmails', return_value={'email-reader'})
        self.matcherLoad = self.mock(roundup_producer.mdbh, 'getMatchersAndCategoriesForSubreddit', return_value=([ScheduledRoundupHandoffTest.Matcher()], []))
        self.mock(roundup_producer.gp, 'sortSubreddits', side_effect=lambda subs, configs: sorted(subs))
        self.fetch = self.mock(roundup_producer.db.db_get_posts, 'getPostsFromDb', return_value=[])
        self.refresh = self.mock(roundup_producer, 'updatePostScores', return_value=[])
        self.subject = self.mock(roundup_producer, 'renderRoundupSubject', return_value='private subject')
        self.generate = self.mock(roundup_producer, 'buildRoundupForDelivery', return_value=({}, {}, {}))
        self.store = Mock()
        self.store.persistScheduledRoundup.side_effect = self.persist
        self.mock(reddit_pm_delivery, 'createRedditPmDeliveryStore', return_value=self.store)
        self.mock(reddit_pm_delivery, '_recordProducerEvent')
        self.body = self.mock(reddit_pm_delivery, 'renderRoundupBody', return_value='private body')
        self.sweep = self.mock(reddit_pm_delivery, 'enqueueLongRoundupLinks', return_value=dict(created=0, existing=0, skipped=0, failed=0))

    def mock(self, target, name, **kwargs):
        return self.stack.enter_context(patch.object(target, name, **kwargs))

    def persist(self, **kwargs):
        kwargs['bodyFactory'](42)
        return dict(kind='enqueued', existing=False, roundupId=42, deliveryId=91, state='pending')

    def config(self, configId=17, subreddit='python', email=False):
        config = ScheduledRoundupHandoffTest.Config()
        config.config_id = configId
        config.subreddit = subreddit
        if email:
            config.delivery_method = Const.DeliveryMethod.EMAIL
            config.username = 'email-reader'
        self.configs.append(config)
        return config

    def runCommand(self, weekly=False):
        command = commands.sendWeeklyMail if weekly else commands.sendDailyMail
        command(12, deliveryDate=datetime.date(2026, 10, 3))

    def summary(self):
        summaries = [e for e in self.events if e['stage'] == 'summary']
        self.assertEqual(1, len(summaries))
        summary = summaries[0]
        if summary['candidate_configs'] is not None:
            self.assertEqual(summary['candidate_configs'], sum(summary['terminal_counts'].values()))
        self.assertEqual(1, len({e['invocation_id'] for e in self.events}))
        return summary

    def testBothCadencesFinalizeOnceAfterSweep(self):
        self.config()
        for weekly in (False, True):
            with self.subTest(weekly=weekly):
                self.events.clear()
                self.runCommand(weekly)
                summary = self.summary()
                self.assertEqual('complete', summary['status'])
                self.assertEqual('weekly' if weekly else 'daily', summary['cadence'])
                self.assertEqual(1, summary['terminal_counts']['newly_queued'])
                self.assertEqual('long_sweep', self.events[-2]['stage'])

    def testCommittedKindsAreClassifiedBeforeExistingFlag(self):
        self.config()
        for kind, existing, terminal in [('empty', True, 'empty'), ('long_waiting', True, 'long_roundup'), ('enqueued', True, 'already_active'), ('enqueued', False, 'newly_queued')]:
            with self.subTest(kind=kind, existing=existing):
                self.events.clear()

                def persist(**kwargs):
                    self.assertFalse(any((e.get('terminal_count') for e in self.events)))
                    return dict(kind=kind, existing=existing)
                self.store.persistScheduledRoundup.side_effect = persist
                self.runCommand()
                self.assertEqual(1, self.summary()['terminal_counts'][terminal])

    def testFailureStagesKeepOriginalErrorsAndStillSweep(self):
        self.config()
        cases = [(self.subject, 'rendering', 'generation_failure'), (self.generate, 'generation', 'generation_failure'), (self.body, 'rendering', 'generation_failure'), (self.store.persistScheduledRoundup, 'queue_handoff', 'handoff_failure')]
        for failingMock, stage, terminal in cases:
            with self.subTest(stage=stage, target=failingMock):
                self.events.clear()
                previous = failingMock.side_effect
                error = ValueError('specific failure')
                failingMock.side_effect = error
                try:
                    with self.assertRaises(roundup_producer.RoundupProducerFailure) as raised:
                        self.runCommand()
                finally:
                    failingMock.side_effect = previous
                self.assertIs(error, raised.exception.failures[0])
                event = next((e for e in self.events if e.get('terminal_count')))
                self.assertEqual(stage, event['stage'])
                self.assertEqual('specific failure', event['exception_message'])
                self.assertEqual(1, self.summary()['terminal_counts'][terminal])
                self.assertEqual('partial', self.summary()['status'])
        self.assertEqual(4, self.sweep.call_count)

    def testPartialAndTotalMatcherFailuresDoNotBecomeEmptyBundles(self):
        self.config()
        self.config(18)
        error = ValueError('invalid matcher')
        self.matcherLoad.side_effect = [error, ([ScheduledRoundupHandoffTest.Matcher()], [])]
        with self.assertRaises(roundup_producer.RoundupProducerFailure):
            self.runCommand()
        self.assertEqual(1, self.summary()['loaded_configs'])
        self.assertEqual(1, self.store.persistScheduledRoundup.call_count)
        self.events.clear()
        self.fetch.reset_mock()
        self.refresh.reset_mock()
        self.matcherLoad.side_effect = error
        with self.assertRaises(roundup_producer.RoundupProducerFailure):
            self.runCommand()
        self.fetch.assert_not_called()
        self.refresh.assert_not_called()
        self.assertEqual(2, self.summary()['terminal_counts']['matcher_load_failure'])

    def testLaterSharedAbortPreservesEarlierHandoffAndSkipsSweep(self):
        self.config(subreddit='aaa')
        self.config(18, 'zzz')
        error = RuntimeError('fetch disconnected')
        self.fetch.side_effect = [[], error]
        with self.assertRaises(RuntimeError) as raised:
            self.runCommand()
        self.assertIs(error, raised.exception)
        summary = self.summary()
        self.assertEqual('aborted', summary['status'])
        self.assertEqual(1, summary['terminal_counts']['newly_queued'])
        self.assertEqual(1, summary['terminal_counts']['shared_abort_unprocessed'])
        self.sweep.assert_not_called()

    def testPreCensusSelectionFailureIsNotZeroSuccess(self):
        error = RuntimeError('selection failed')
        self.mock(commands.ucdbh, 'getAllUserConfigs', side_effect=error)
        with self.assertRaises(RuntimeError) as raised:
            self.runCommand()
        self.assertIs(error, raised.exception)
        self.assertIsNone(self.summary()['candidate_configs'])
        self.sweep.assert_not_called()

    def testEmailMatcherFailurePreservesAggregateButNotRedditFailure(self):
        self.config(email=True)
        self.config(18)
        error = ValueError('email matcher failure')
        self.matcherLoad.side_effect = [error, ([ScheduledRoundupHandoffTest.Matcher()], [])]
        with self.assertRaises(roundup_producer.RoundupProducerFailure) as raised:
            self.runCommand()
        self.assertIs(error, raised.exception.failures[0])
        summary = self.summary()
        self.assertEqual(1, summary['candidate_configs'])
        self.assertEqual('complete', summary['status'])
        self.assertEqual(0, summary['failure_events'])
        self.assertFalse(any((e.get('exception_message') == str(error) for e in self.events)))

    def testEmailStillExecutesExistingPathAndIsNotCounted(self):
        self.config(email=True)
        self.config(18)
        legacy = self.mock(roundup_producer, 'findMatchesAndCreateRoundup', return_value=({}, 44))
        send = self.mock(roundup_producer, 'sendRoundup')
        completed = self.mock(roundup_producer, 'markRoundupCompleted')
        self.runCommand()
        legacy.assert_called_once()
        send.assert_called_once()
        completed.assert_called_once_with(44)
        self.assertEqual(1, self.summary()['candidate_configs'])

    def testSweepPartialAndUnknownFailure(self):
        self.config()
        error = reddit_pm_delivery.LongRoundupBatchFailure(dict(created=2, existing=1, skipped=0, failed=1), [ValueError('group failure')])
        for failure, status in [(error, 'partial'), (ValueError('connection lost'), 'aborted')]:
            with self.subTest(status=status):
                self.events.clear()
                self.sweep.side_effect = failure
                with self.assertRaises(roundup_producer.RoundupProducerFailure) as raised:
                    self.runCommand()
                self.assertIs(failure, raised.exception.failures[0])
                summary = self.summary()
                self.assertEqual(status, summary['status'])
                self.assertEqual(1, summary['failure_events'])
                self.assertEqual(2 if status == 'partial' else None, summary['sweep']['created'])

    def testKnownBodyInPersistenceExceptionIsOmitted(self):
        self.config()

        def persist(**kwargs):
            body = kwargs['bodyFactory'](42)
            raise ValueError('store rejected ' + body + ' password=topsecret')
        self.store.persistScheduledRoundup.side_effect = persist
        with self.assertRaises(roundup_producer.RoundupProducerFailure):
            self.runCommand()
        event = next((e for e in self.events if e.get('terminal_count')))
        self.assertEqual('store rejected [omitted] password=[omitted]', event['exception_message'])

    def testDiagnosticSinkFailureCannotChangeCommittedHandoff(self):
        self.config()

        def log(line, *args):
            if line.startswith('roundup_producer '):
                raise RuntimeError('sink failed')
        self.mock(roundup_producer.log, 'logMessage', side_effect=log)
        self.runCommand()
        self.store.persistScheduledRoundup.assert_called_once()
        self.sweep.assert_called_once()

    def testRecoveredCoordinationFailureIsPartialAndObserverDoesNotLeak(self):
        from roundup.score_refresh import ScoreRefreshSession
        self.config()
        calls = []

        def refresh(*args, **kwargs):
            if not calls:
                calls.append(True)
                ScoreRefreshSession._logCoordinationFailure(RuntimeError('claim store unavailable'))
            return []
        self.refresh.side_effect = refresh
        self.runCommand()
        self.assertEqual('partial', self.summary()['status'])
        self.assertEqual(1, self.summary()['failure_events'])
        count = len(self.events)
        ScoreRefreshSession._logCoordinationFailure(RuntimeError('outside producer'))
        self.assertEqual(count, len(self.events))

    def testEmailOnlyRecoveryDoesNotCreateRedditFailure(self):
        from roundup.score_refresh import ScoreRefreshSession
        self.config(email=True)
        self.mock(roundup_producer, 'findMatchesAndCreateRoundup', return_value=({}, 44))
        self.mock(roundup_producer, 'sendRoundup')
        self.mock(roundup_producer, 'markRoundupCompleted')

        def refresh(*args, **kwargs):
            ScoreRefreshSession._logCoordinationFailure(RuntimeError('email-only recovery'))
            return []
        self.refresh.side_effect = refresh
        self.runCommand()
        self.assertEqual('complete', self.summary()['status'])
        self.assertEqual(0, self.summary()['candidate_configs'])
        self.assertEqual(0, self.summary()['failure_events'])

    def testParentAttachmentFallbackIsPartialWithoutChangingTerminal(self):
        from types import SimpleNamespace
        self.config()
        matcher = ScheduledRoundupHandoffTest.Matcher()
        matcher.matcher_type = Const.MatcherType.COMMENT
        self.matcherLoad.return_value = ([matcher], [])
        self.fetch.return_value = [SimpleNamespace(id='comment-id')]
        self.mock(roundup_producer.Const, 'SCORE_REFRESH_PREFILTER_ENABLED', new=True)
        self.mock(roundup_producer, 'attachPersistedParentPostsForComments', side_effect=ValueError('parent unavailable'))
        self.runCommand()
        summary = self.summary()
        self.assertEqual('partial', summary['status'])
        self.assertEqual(1, summary['terminal_counts']['newly_queued'])
        recovery = next((e for e in self.events if e['outcome'] == 'recovered'))
        self.assertEqual('parent_attachment', recovery['component'])
        self.assertEqual('shared_fetch', recovery['stage'])

    def testPrefilterFallbackIsPartialWithoutChangingTerminal(self):
        from types import SimpleNamespace
        self.config()
        matcher = ScheduledRoundupHandoffTest.Matcher()
        matcher.category = object()
        self.matcherLoad.return_value = ([matcher], [])
        self.fetch.return_value = [SimpleNamespace(id='post-id')]
        self.mock(roundup_producer.Const, 'SCORE_REFRESH_PREFILTER_ENABLED', new=True)
        self.mock(roundup_producer, 'matcherMatchesPostCategory', side_effect=ValueError('prefilter unavailable'))
        self.runCommand()
        summary = self.summary()
        self.assertEqual('partial', summary['status'])
        self.assertEqual(1, summary['terminal_counts']['newly_queued'])
        recovery = next((e for e in self.events if e['outcome'] == 'recovered'))
        self.assertEqual('prefilter', recovery['component'])
        self.assertEqual('score_refresh', recovery['stage'])
