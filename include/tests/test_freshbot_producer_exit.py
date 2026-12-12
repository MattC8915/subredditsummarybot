"""Exercise the real CLI and producer wrappers without importing legacy services.

All freshBot dependencies are stubbed before runpy executes its __main__ block.
The real producer functions are compiled from source without their eager imports;
only I/O boundaries are replaced. A fail-closed importer and socket audit guard
prevent accidental database/network access, including if imports change later.
"""
import ast
import datetime
from enum import Enum
import importlib.abc
import json
import logging
import os
from pathlib import Path
import runpy
import subprocess
import sys
from types import ModuleType, SimpleNamespace
import unittest


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def runCliHarness(command, outcome, targeted=False):

    def denyExternalAccess(event, args):
        if event in ('socket.connect', 'socket.getaddrinfo'):
            raise AssertionError('External access forbidden in CLI test')
    sys.addaudithook(denyExternalAccess)

    class DenyLegacyImports(importlib.abc.MetaPathFinder):

        def find_spec(self, fullname, path=None, target=None):
            if fullname.split('.')[0] in {'db', 'config_util', 'gather', 'one_off', 'reddit', 'roundup', 'top_level_commands', 'util', 'psycopg2', 'sqlalchemy', 'praw'}:
                raise AssertionError('Unstubbed legacy import: ' + fullname)
            return None
    sys.meta_path.insert(0, DenyLegacyImports())

    def forbidden(*args, **kwargs):
        raise AssertionError('Unexpected legacy dependency invoked')

    def module(name):
        if name not in sys.modules:
            result = ModuleType(name)
            result.__path__ = []
            sys.modules[name] = result
            if '.' in name:
                parent, child = name.rsplit('.', 1)
                setattr(module(parent), child, result)
        return sys.modules[name]
    freshPath = PROJECT_ROOT / 'freshBot.py'
    for node in ast.parse(freshPath.read_text()).body:
        if isinstance(node, ast.ImportFrom):
            dependency = module(node.module)
            for alias in node.names:
                if not hasattr(dependency, alias.name):
                    setattr(dependency, alias.name, forbidden)

    def definitions(relativePath, names, namespace):
        path = PROJECT_ROOT / relativePath
        tree = ast.parse(path.read_text())
        selected = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names]
        assert {node.name for node in selected} == set(names)
        exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), 'exec'), namespace)

    def logMessage(message, *args, **kwargs):
        print(message, flush=True)
    log = module('util.logging.log')
    log.logMessage = logMessage
    log.logException = lambda error, message: logMessage('EVENT exception ' + type(error).__name__ + ' ' + message)
    log.setupCustomLogger = lambda *args: None
    exceptionHandler = module('util.logging.exception_handler')
    exceptionHandler.defaultExceptionHandler = sys.__excepthook__
    exceptionHandler.setCurrentMode = lambda *args: None
    exceptionHandler.getCurrentMode = lambda: command

    class MailFrequency(Enum):
        DAILY = 'daily'
        WEEKLY = 'weekly'

        def getNumDays(self):
            return 1 if self == self.DAILY else 7
    const = module('util.Const')
    const.MailFrequency = MailFrequency
    const.REDDIT_PM_PRODUCER_MODE_LEGACY = 'legacy_queue_aware'
    const.REDDIT_PM_PRODUCER_MODE_ENQUEUE = 'enqueue'
    const.getRedditPmProducerMode = lambda: 'enqueue' if os.environ.get('REDDIT_PM_PRODUCER_MODE') == 'enqueue' else 'legacy_queue_aware'
    const.getEmailDeliveryDate = lambda: datetime.date(2026, 10, 4)
    const.DeliveryMethod = SimpleNamespace(REDDIT='REDDIT', EMAIL='EMAIL')
    const.MatcherType = SimpleNamespace(POST='post', COMMENT='comment')
    const.SCORE_REFRESH_PREFILTER_ENABLED = True
    config = SimpleNamespace(config_id=17, username='reader', subreddit='python', delivery_method='REDDIT', day_to_post='sunday')
    matcher = SimpleNamespace(matcher_type='post', category=None)
    configStore = module('db.user_config_db_helper')
    configStore.getAllUserConfigs = lambda *args, **kwargs: [config]
    configStore.getConfigsForUser = lambda *args, **kwargs: [config]
    postStore = module('db.db_get_posts')
    postStore.getPostsFromDb = lambda *args: [SimpleNamespace(id='missing-score')]
    db = module('db.db_execute')
    db.setupDbConnection = lambda *args: None
    db.close_db_connection = lambda: logMessage('EVENT db_closed')
    stats = module('db.alchemy.int_stats_model')
    stats.StatCategoryEnum = SimpleNamespace(runtime='runtime')
    stats.IntStats = lambda *args: None
    module('db.alchemy.alchemy_engine').getAlchemySession = lambda: SimpleNamespace(merge=lambda *args: None, commit=lambda: logMessage('EVENT runtime_persisted'))
    session = SimpleNamespace(close=lambda: logMessage('EVENT refresh_closed'))
    module('roundup.score_refresh').createScoreRefreshSession = lambda: session
    reportNamespace = runpy.run_path(str(PROJECT_ROOT / 'include/roundup/producer_observability.py'))
    producer = module('roundup.create_and_send_roundup')
    producer.__dict__.update(Const=const, ProducerReport=reportNamespace['ProducerReport'], observeScoreRefresh=reportNamespace['observeScoreRefresh'], log=log, message_db_helper=SimpleNamespace(getUsersThatHaveBeenMessagedToday=lambda *a, **k: {}), premade_config_db_helper=SimpleNamespace(getAllPremadeConfigIds=lambda: []), getAllVerifiedEmails=lambda: [], loadMatcherBundles=lambda configs, *a, **k: [(c, ([matcher], [])) for c in configs], get_last_x_days=lambda count: [const.getEmailDeliveryDate()], gp=SimpleNamespace(sortSubreddits=lambda subs, configs: subs), db=module('db'), renderRoundupSubject=lambda *a: 'subject')

    def updatePostScores(posts, comments, refreshSession=None):
        assert refreshSession is session
        if outcome == 'score_refresh':
            return {}['missing-score']
        return posts

    def buildRoundup(*args, **kwargs):
        if outcome == 'typed_failure':
            raise RuntimeError('generation failed')
        return ({}, {}, {})
    producer.updatePostScores = updatePostScores
    producer.buildRoundupForDelivery = buildRoundup
    producer.findMatchesAndCreateRoundup = lambda *a, **k: ({}, 42)
    producer.sendRoundup = lambda *a, **k: logMessage('EVENT synchronous_roundup')

    def handoffScheduledRoundup(*args, **kwargs):
        logMessage('EVENT handoff ' + kwargs['deliveryDate'].isoformat())
        if outcome == 'handoff_failure':
            raise RuntimeError('queue handoff failed')
        return {'kind': 'empty'}

    def enqueueReadyLongRoundupBatches(deliveryDate):
        logMessage('EVENT enqueue_long ' + deliveryDate.isoformat())
        if outcome == 'sweep_failure':
            raise RuntimeError('long sweep failed')
        return dict(created=0, existing=0, skipped=0, failed=0)
    delivery = SimpleNamespace(handoffScheduledRoundup=handoffScheduledRoundup, preflightScheduledRecipients=lambda configs, *a: configs, createRedditPmDeliveryStore=lambda: SimpleNamespace(enqueueReadyLongRoundupBatches=enqueueReadyLongRoundupBatches, close=lambda: logMessage('EVENT queue_store_closed')), _recordProducerCounts=lambda *a: None, _recordProducerEvent=lambda *a: None, logger=logging.getLogger('roundup.reddit_pm_delivery'))
    definitions('include/db/reddit_pm_delivery_db_helper.py', ['LongRoundupBatchFailure'], delivery.__dict__)
    definitions('include/roundup/reddit_pm_delivery.py', ['enqueueLongRoundupLinks', '_closeStoreSafely'], delivery.__dict__)
    producer.reddit_pm_delivery = delivery
    definitions('include/roundup/create_and_send_roundup.py', ['RoundupProducerFailure', 'createRoundups', 'alreadySentMailForUserAndSub', 'matcherBundleContainsType', 'deduplicatePostsById', 'selectScoreRefreshCandidates'], producer.__dict__)
    commands = module('top_level_commands.commands')
    commands.__dict__.update(Const=const, MailFrequency=MailFrequency, ProducerReport=reportNamespace['ProducerReport'], ucdbh=configStore, createRoundups=producer.createRoundups, RoundupProducerFailure=producer.RoundupProducerFailure, reddit_pm_delivery=delivery, datetime=datetime, RoundupTable=SimpleNamespace(TABLE_NAME='public.roundup'), dbe=SimpleNamespace(executeSqlFetchAll=lambda *a: [('reader',)]), sendRoundupLinksToUser=lambda *a: logMessage('EVENT synchronous_long'))
    definitions('include/top_level_commands/commands.py', ['sendDailyMail', 'sendWeeklyMail', '_finishScheduledRoundupsAndSweep', 'sendRoundupLinks'], commands.__dict__)
    if command.startswith('reddit-pm-'):
        rootLogger = logging.getLogger()
        unrelatedLogger = logging.getLogger('unrelated')
        originalLogging = [(logger.level, list(logger.handlers), logger.propagate) for logger in (rootLogger, unrelatedLogger)]

        def queueProbe(*args):
            for name in ('roundup.reddit_pm_queue', 'roundup.reddit_pm_delivery', 'reddit.reddit_pm_transport'):
                logging.getLogger(name).info('diagnostic-visible')
            assert originalLogging == [(logger.level, list(logger.handlers), logger.propagate) for logger in (rootLogger, unrelatedLogger)]
            return 0
        module('roundup.reddit_pm_queue').queueCommandMain = queueProbe
        module('roundup.reddit_pm_delivery').cutoverReconciliationMain = queueProbe
    sys.argv = [str(freshPath), command] + (['reader', 'python'] if targeted else [])
    runpy.run_path(str(freshPath), run_name='__main__')


class FreshBotProducerExitTest(unittest.TestCase):
    def testSendmailEnqueuesForProjectDeliveryDateWithoutSynchronousSend(self):
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--cli-harness", "sendmail",
             "success", "scheduled"],
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("EVENT enqueue_long 2026-10-04", result.stdout)
        self.assertIn("EVENT queue_store_closed", result.stdout)
        self.assertNotIn("EVENT synchronous_long", result.stdout)

    def testSendmailQueueFailureExitsNonzeroWithoutSynchronousFallback(self):
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--cli-harness", "sendmail",
             "sweep_failure", "scheduled"],
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=10,
        )
        self.assertNotEqual(0, result.returncode, result.stdout)
        self.assertIn("RuntimeError: long sweep failed", result.stderr)
        self.assertIn("EVENT queue_store_closed", result.stdout)
        self.assertNotIn("EVENT synchronous_long", result.stdout)

    def testQueueFailuresPropagateAfterCleanupWithoutSynchronousFallback(self):
        for command in ("dailymail", "weeklymail"):
            for outcome in ("sweep_failure", "handoff_failure"):
                with self.subTest(command=command, outcome=outcome):
                    result, events, summary = self.runCli(
                        command, outcome, producerMode="legacy_queue_aware")
                    self.assertNotEqual(0, result.returncode, result.stdout)
                    self.assertIn("RoundupProducerFailure:", result.stderr)
                    self.assertIn("EVENT queue_store_closed", result.stdout)
                    self.assertNotIn("EVENT synchronous_roundup", result.stdout)
                    self.assertNotIn("EVENT synchronous_long", result.stdout)
                    self.assertEqual("aborted" if outcome == "sweep_failure" else "partial",
                                     summary["status"])

    def testQueueEntrypointsExposeTransportInfoWithoutChangingOtherLogging(self):
        for command in ("reddit-pm-dispatch", "reddit-pm-status", "reddit-pm-requeue",
                        "reddit-pm-cutover-reconcile"):
            with self.subTest(command=command):
                result = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "--cli-harness", command,
                     "logging", "scheduled"],
                    cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual([
                    "INFO roundup.reddit_pm_queue diagnostic-visible",
                    "INFO roundup.reddit_pm_delivery diagnostic-visible",
                    "INFO reddit.reddit_pm_transport diagnostic-visible",
                ], result.stderr.splitlines())

    def testScheduledCliIgnoresUnsetLegacyAndInvalidProducerModes(self):
        for command in ("dailymail", "weeklymail"):
            for mode in (None, "legacy_queue_aware", "invalid", "enqueue"):
                for targeted in (False, True):
                    with self.subTest(command=command, mode=mode, targeted=targeted):
                        result, events, summary = self.runCli(
                            command, "success", targeted, producerMode=mode)
                        self.assertEqual(0, result.returncode, result.stderr)
                        self.assertIn("EVENT handoff 2026-10-04", result.stdout)
                        self.assertIn("EVENT enqueue_long 2026-10-04", result.stdout)
                        self.assertNotIn("EVENT synchronous_roundup", result.stdout)
                        self.assertEqual("complete", summary["status"])

    def runCli(self, command, outcome, targeted=False, producerMode="enqueue"):
        env = dict(os.environ)
        env.pop("REDDIT_PM_PRODUCER_MODE", None)
        if producerMode is not None:
            env["REDDIT_PM_PRODUCER_MODE"] = producerMode
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--cli-harness", command,
             outcome, "targeted" if targeted else "scheduled"],
            cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, timeout=10,
        )
        self.assertNotIn("Unstubbed legacy import", result.stderr, result.stderr)
        self.assertNotIn("External access forbidden", result.stderr, result.stderr)
        self.assertNotIn("Unexpected legacy dependency", result.stderr, result.stderr)
        lines = result.stdout.splitlines()
        events = [json.loads(line.split(" ", 1)[1]) for line in lines
                  if line.startswith("roundup_producer ")]
        summaries = [event for event in events if event["stage"] == "summary"]
        self.assertEqual(1, len(summaries), result.stdout + result.stderr)
        self.assertEqual(command.replace("mail", ""), summaries[0]["cadence"])
        summaryIndex = next(i for i, line in enumerate(lines) if '"stage": "summary"' in line)
        for marker in ("EVENT refresh_closed", "EVENT runtime_persisted", "EVENT db_closed"):
            self.assertEqual(1, lines.count(marker), result.stdout + result.stderr)
            self.assertLess(summaryIndex, lines.index(marker), result.stdout)
        self.assertLess(lines.index("EVENT refresh_closed"), lines.index("EVENT db_closed"))
        return result, events, summaries[0]

    def testScoreRefreshKeyErrorExitsNonzeroAfterAbortedSummaryAndCleanup(self):
        for command in ("dailymail", "weeklymail"):
            for targeted in (False, True):
                with self.subTest(command=command, targeted=targeted):
                    result, events, summary = self.runCli(command, "score_refresh", targeted)
                    self.assertEqual("aborted", summary["status"])
                    abort = next(event for event in events if event["outcome"] == "aborted"
                                 and event["stage"] == "score_refresh")
                    self.assertEqual("KeyError", abort["exception_type"])
                    self.assertEqual("'missing-score'", abort["exception_message"])
                    self.assertEqual("not_run", summary["sweep"]["status"])
                    self.assertEqual(1, summary["terminal_counts"]["shared_abort_unprocessed"])
                    self.assertNotEqual(0, result.returncode, result.stdout)
                    self.assertIn("KeyError: 'missing-score'", result.stderr)

    def testTypedProducerFailureExitsNonzeroAfterPartialSummaryAndCleanup(self):
        for command in ("dailymail", "weeklymail"):
            with self.subTest(command=command):
                result, events, summary = self.runCli(command, "typed_failure")
                self.assertEqual("partial", summary["status"])
                self.assertEqual("complete", summary["sweep"]["status"])
                self.assertEqual(1, summary["terminal_counts"]["generation_failure"])
                self.assertIn("EVENT exception RoundupProducerFailure", result.stdout)
                self.assertNotEqual(0, result.returncode, result.stdout)
                self.assertIn("RoundupProducerFailure: " + summary["cadence"]
                              + " roundup producer failed for 1 failure(s)", result.stderr)

    def testNormalProducerExitsZeroAfterCompleteSummaryAndCleanup(self):
        for command in ("dailymail", "weeklymail"):
            with self.subTest(command=command):
                result, events, summary = self.runCli(command, "success")
                self.assertEqual("complete", summary["status"])
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertNotIn("EVENT exception", result.stdout)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--cli-harness":
        runCliHarness(sys.argv[2], sys.argv[3], sys.argv[4] == "targeted")
    else:
        unittest.main()
