"""Invalid scheduled recipients: pure policy, real store, mocked SQL only."""
import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from db import reddit_pm_delivery_db_helper as helper
from roundup import reddit_pm_delivery as delivery
from roundup.producer_observability import ProducerReport
from tests.test_reddit_pm_delivery_db_helper import FakeConnection, FakeCursor
from util import Const

DAY = datetime.date(2026, 10, 12)


def configFor(recipient, configId=17):
    return SimpleNamespace(config_id=configId, username=recipient, subreddit='python',
        frequency=Const.MailFrequency.DAILY, delivery_method=Const.DeliveryMethod.REDDIT)


class InvalidRecipientTest(unittest.TestCase):

    def persist(self, cursor, recipient, **kwargs):
        store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))
        body = Mock(side_effect=AssertionError('must not render'))
        result = store.persistScheduledRoundup(configFor(recipient), {}, {}, recipient, 'subject', body, 'daily', 'good', deliveryDate=DAY)
        body.assert_not_called()
        return (result, store)

    def testInvalidTerminalIsDurableWithoutDeliveryOrSuccess(self):
        for recipient, reason in (('', 'invalid_recipient'), ('[deleted]', 'invalid_recipient'), ('reader@example.invalid', 'routing_mismatch')):
            cursor = FakeCursor(fetchoneResponses=[(42, True), None, (None,)], fetchallResponses=[[(42,)]])
            result, store = self.persist(cursor, recipient)
            self.assertEqual('invalid_user', result['kind'])
            self.assertEqual(reason, result['reason'])
            self.assertEqual(('invalid_user', [42]), next((d for q, d in cursor.executed if 'SET status' in q)))
            self.assertEqual(DAY, next((d[0] for q, d in cursor.executed if 'INSERT INTO roundup ' in q)))
            self.assertFalse(any(('sent_messages' in q or 'reddit_pm_recipient' in q or 'INSERT INTO public.reddit_pm_delivery' in q for q, d in cursor.executed)))
            store.connection.commit.assert_called_once_with()

    def testExistingAssociationAndTerminalAlwaysWin(self):
        for state in ('pending', 'expired', 'finalizing'):
            cursor = FakeCursor(fetchoneResponses=[(42, False), (91, state, 'subredditsummarybot')])
            result, _ = self.persist(cursor, '[deleted]')
            self.assertEqual(91, result['deliveryId'])
            self.assertFalse(any(('SET status' in q for q, d in cursor.executed)))
        cursor = FakeCursor(fetchoneResponses=[(42, False), None, ('invalid_user',)])
        result, _ = self.persist(cursor, '[deleted]')
        self.assertEqual('already_finalized', result['kind'])
        self.assertFalse(any(('SET status' in q for q, d in cursor.executed)))

    def testFailedStatusWriteRollsBackAndPropagates(self):
        cursor = FakeCursor(fetchoneResponses=[(42, True), None, (None,)], fetchallResponses=[[]])
        connection = FakeConnection([cursor])
        with self.assertRaises(helper.DeliveryConflict):
            helper.RedditPmDeliveryStore(connection).persistScheduledRoundup(configFor(''), {}, {}, '', 'subject', Mock(), 'daily', 'good', deliveryDate=DAY)
        connection.rollback.assert_called_once_with()
        connection.commit.assert_not_called()

    def testSqlAndCommitFailuresRollbackWithoutTerminalResult(self):
        for stage in ('execute', 'commit'):
            cursor = FakeCursor(fetchoneResponses=[(42, True), None, (None,)], fetchallResponses=[[(42,)]])
            connection = FakeConnection([cursor])
            error = RuntimeError('DB failure')
            if stage == 'execute':
                cursor.execute = Mock(side_effect=error)
            else:
                connection.commit.side_effect = error
            with self.assertRaises(RuntimeError) as caught:
                helper.RedditPmDeliveryStore(connection).persistScheduledRoundup(configFor(''), {}, {}, '', '', Mock(), 'daily', 'good', deliveryDate=DAY)
            self.assertIs(error, caught.exception)
            connection.rollback.assert_called_once_with()
            self.assertTrue(cursor.closed)

    def testPreflightMixedBatchKeepsValidAndEmailRoutes(self):
        configs = [configFor(''), configFor('[deleted]', 18), configFor('a@example.invalid', 19), configFor('Reader-1', 20)]
        email = configFor('verified@example.invalid', 21)
        email.delivery_method = Const.DeliveryMethod.EMAIL
        configs.append(email)
        report = ProducerReport('daily', DAY, lambda _: None)
        report.establish(configs[:-1])
        with patch.object(delivery, 'handoffScheduledRoundup', return_value=dict(kind='invalid_user', reason='invalid_recipient')) as handoff:
            remaining = delivery.preflightScheduledRecipients(configs, Const.MailFrequency.DAILY, DAY, [], report)
        self.assertEqual(configs[3:], remaining)
        self.assertEqual(3, handoff.call_count)
        self.assertEqual(['invalid_user'] * 3, list(report.terminals.values()))
        self.assertFalse(report.integrityFailure)
        report.loadedConfigs(1)
        report.committed(configs[3], dict(kind='empty'))
        report.recordSweep(dict(created=0, existing=0, skipped=0, failed=0))
        self.assertEqual('complete', report.status())

    def testRealProducerPreflightPrecedesMatcherAndGeneration(self):
        import ast
        import contextlib
        from pathlib import Path
        source = Path(__file__).resolve().parents[1] / 'roundup/create_and_send_roundup.py'
        names = {'createRoundups', 'RoundupProducerFailure', 'alreadySentMailForUserAndSub', 'matcherBundleContainsType'}
        tree = ast.parse(source.read_text())
        bad, good = (configFor('[deleted]'), configFor('reader', 18))
        frequency = SimpleNamespace(value='daily', getNumDays=lambda: 1)
        const = SimpleNamespace(REDDIT_PM_PRODUCER_MODE_LEGACY='legacy', REDDIT_PM_PRODUCER_MODE_ENQUEUE='enqueue', MailFrequency=object, DeliveryMethod=Const.DeliveryMethod, MatcherType=SimpleNamespace(POST='post', COMMENT='comment'))
        matcher = Mock(side_effect=lambda configs, *a, **k: [(c, ([], [])) for c in configs])
        build = Mock(return_value=({}, {}, {}))
        report = ProducerReport('daily', DAY, lambda _: None)
        namespace = dict(Const=const, reddit_pm_delivery=delivery, ProducerReport=ProducerReport, logging=SimpleNamespace(ERROR=40), log=Mock(), message_db_helper=SimpleNamespace(getUsersThatHaveBeenMessagedToday=lambda *a, **k: {}), premade_config_db_helper=SimpleNamespace(getAllPremadeConfigIds=lambda: []), getAllVerifiedEmails=lambda: [], loadMatcherBundles=matcher, gp=SimpleNamespace(sortSubreddits=lambda subs, configs: subs), get_last_x_days=lambda n: [DAY], observeScoreRefresh=lambda r: contextlib.nullcontext(), selectScoreRefreshCandidates=lambda posts, *a, **k: posts, updatePostScores=lambda posts, *a, **k: posts, renderRoundupSubject=lambda *a: 'subject', buildRoundupForDelivery=build)
        exec(compile(ast.Module(body=[n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in names], type_ignores=[]), str(source), 'exec'), namespace)
        for fail in (False, True):
            matcher.reset_mock()
            build.reset_mock()

            def handoff(config, *args, **kwargs):
                if config is bad:
                    matcher.assert_not_called()
                    build.assert_not_called()
                    if fail:
                        raise RuntimeError('DB unavailable')
                    return dict(kind='invalid_user', reason='invalid_recipient')
                return dict(kind='empty')
            with patch.object(delivery, 'handoffScheduledRoundup', side_effect=handoff):
                call = lambda: namespace['createRoundups']([bad, good], frequency, deliveryDate=DAY, deliveryMode='enqueue', producerReport=ProducerReport('daily', DAY, lambda _: None))
                if fail:
                    with self.assertRaises(namespace['RoundupProducerFailure']):
                        call()
                else:
                    call()
            self.assertEqual([good], matcher.call_args.args[0])
            self.assertIs(good, build.call_args.args[0])
            self.assertEqual(1, build.call_count)

    def testHourlySelectionExcludesPersistedInvalidConfigForSameDate(self):
        import ast
        from pathlib import Path
        source = Path(__file__).resolve().parents[1] / 'db/user_config_db_helper.py'
        fields = SimpleNamespace(MAIL_FREQUENCY_COLUMN='frequency', MAIL_TIME_COLUMN='mail_time', USERNAME_COLUMN='username', ENABLED_COLUMN='enabled', DAY_TO_POST_COLUMN='day_to_post')
        db = Mock()
        bad, good = (configFor('[deleted]'), configFor('reader', 18))
        db.executeSqlFetchAll.side_effect = [[(17,)], [bad, good], [(17,)], [bad, good]]
        namespace = dict(MailFrequency=object, DayToPost=object, ConfigTable=fields, RoundupTable=Const.RoundupTable, SELECT_FIELDS_FOR_USER_CONFIG='SELECT configs ', FIND_PREMADE_IGNORECASE='premade', FIND_REDDIT_ROUNDUP_USERNAME_IGNORECASE='special', dbe=db, datetime=datetime, logMessage=lambda _: None, config_models=SimpleNamespace(UserConfig=SimpleNamespace(from_db=lambda row: row)))
        tree = ast.parse(source.read_text())
        exec(compile(ast.Module(body=[n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'getAllUserConfigs'], type_ignores=[]), str(source), 'exec'), namespace)
        for hour in (12, 13):
            self.assertEqual([good], namespace['getAllUserConfigs'](hour, Const.MailFrequency.DAILY, deliveryDate=DAY))
        sql, data = db.executeSqlFetchAll.call_args_list[0].args
        self.assertIn('delivery_config_id IS NULL', sql)
        self.assertEqual((DAY,), data)

    def testPreflightUnexpectedFailureRemainsFailureAndValidContinues(self):
        bad, good = (configFor(''), configFor('reader', 18))
        error = RuntimeError('database unavailable')
        failures = []
        with patch.object(delivery, 'handoffScheduledRoundup', side_effect=error):
            self.assertEqual([good], delivery.preflightScheduledRecipients([bad, good], Const.MailFrequency.DAILY, DAY, failures))
        self.assertEqual([error], failures)
