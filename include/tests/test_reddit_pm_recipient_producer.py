"""Producer/store result contracts with only the SQL boundary faked."""
import datetime
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from db import reddit_pm_delivery_db_helper as helper
from roundup import reddit_pm_delivery as delivery
from roundup import reddit_pm_metrics as metrics
from roundup.producer_observability import ProducerReport
from tests.test_reddit_pm_delivery_db_helper import FakeConnection, FakeCursor
import reddit_pm_senders as senders

A, B = senders.REDDIT_PM_SENDERS
DAY = datetime.date(2026, 10, 9)


class RecipientProducerTest(unittest.TestCase):

    def testOwnedScheduledReplayCannotSuppressOrOverwriteAnotherDelivery(self):
        for state in ('pending', 'expired', 'finalizing'):
            cursor = FakeCursor(fetchoneResponses=[(42, False), (91, state, A)])
            store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))
            config = SimpleNamespace(config_id=17, username='reader', subreddit='python', frequency=SimpleNamespace(value='daily'))
            records = []
            with patch.object(delivery, 'renderRoundupBody', side_effect=AssertionError('owned body')):
                result = delivery.handoffScheduledRoundup(config, config.frequency, 'new subject', {}, {}, {}, [DAY], storeFactory=lambda: store, metricsRecorder=records.extend, deliveryDate=DAY)
            self.assertEqual(91, result['deliveryId'])
            self.assertEqual(A, result['senderKey'])
            self.assertTrue(result['existing'])
            self.assertEqual('enqueue-already-expired' if state == 'expired' else 'enqueue-already-active', records[0]['identifier'])
            self.assertFalse(any(('reddit_pm_recipient' in q or 'SET status' in q or 'sent_messages' in q for q, d in cursor.executed)))

    def testSharedMixedBatchSuppressesEveryUnownedRoundupWithoutSendableWork(self):
        cursor = FakeCursor(fetchallResponses=[[(7, None), (8, None)], [], [(7,), (8,)]], fetchoneResponses=[('reader', B, [A, B], 'later', True)])
        result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).enqueueDelivery('reader', 'mixed links', 'body', 'mixed', 'super_good', [7, 8])
        self.assertEqual('recipient_cooldown', result['kind'])
        self.assertIsNone(result['id'])
        self.assertEqual(('whitelist', [7, 8]), next((d for q, d in cursor.executed if 'SET status' in q)))
        self.assertFalse(any((q.startswith('INSERT') for q, d in cursor.executed)))

    def testReconciliationUsesRealStoreAndRetainsSuppressedRowCounts(self):
        row = (7, 'reader', 'python', 'daily', None, None, None, 17, 'reader', 'python', 'daily', 12, 'daily', True, False, False)
        census = FakeCursor(fetchallResponses=[[row]])
        counts = FakeCursor(fetchoneResponses=[(2, True)])
        group = FakeCursor(fetchallResponses=[[(7, None)], [], [(7,)]], fetchoneResponses=[('reader', B, [A, B], 'later', True)])
        store = helper.RedditPmDeliveryStore(FakeConnection([census, counts, group]))
        result = delivery.reconcileLongRoundupCutover('execute', DAY, 'daily', 1, [], 12, storeFactory=lambda: store)
        self.assertEqual(1, result['recipient_cooldown'])
        self.assertEqual(0, result['created'])
        self.assertEqual(0, result['finalized'])
        self.assertFalse(any((q.startswith('INSERT') for q, d in group.executed)))

    def testProducerErrorRemainsOriginalWhenMetricsFail(self):
        error = RuntimeError('primary producer failure')
        store = Mock()
        store.persistScheduledRoundup.side_effect = error
        with self.assertRaises(RuntimeError) as raised:
            delivery.handoffScheduledRoundup(SimpleNamespace(username='reader'), SimpleNamespace(value='daily'), 'subject', {}, {}, {}, [DAY], storeFactory=lambda: store, metricsRecorder=Mock(side_effect=RuntimeError('metrics failure')))
        self.assertIs(error, raised.exception)
        store.close.assert_called_once_with()

    def testResultMappingDiagnosticsCannotFailCommittedHandoff(self):
        store = Mock()
        committed = dict(kind='recipient_cooldown', deliveryId=None, roundupId=42)
        store.persistScheduledRoundup.return_value = committed
        config = SimpleNamespace(username='reader')
        with patch.object(metrics, 'eventForProducerResult', side_effect=RuntimeError('diagnostic failed')):
            result = delivery.handoffScheduledRoundup(config, SimpleNamespace(value='daily'), 'subject', {}, {}, {}, [DAY], storeFactory=lambda: store, metricsRecorder=lambda _: None)
        self.assertIs(committed, result)
        store.close.assert_called_once_with()

    def testLongSweepReportsSuppressionBeforeIncompleteCensus(self):
        census = FakeCursor(fetchallResponses=[[('reader',)]])
        group = FakeCursor(fetchallResponses=[[(17,), (18,)], [(7, 'python', 'daily', None)], [(7,)], [(7, 'python', 'daily', None, False)], [(7,)]], fetchoneResponses=[('reader', B, [A, B], 'later', True)])
        store = helper.RedditPmDeliveryStore(FakeConnection([census, group]))
        records = []
        result = delivery.enqueueLongRoundupLinks(DAY, storeFactory=lambda: store, metricsRecorder=records.extend)
        self.assertEqual(1, result['recipient_cooldown'])
        self.assertEqual(0, result['created'])
        self.assertEqual(['recipient-cooldown'], [r['identifier'] for r in records])
        report = ProducerReport('daily', DAY, lambda _: None)
        report.establish([])
        report.recordSweep(result)
        self.assertEqual('complete', report.status())
        self.assertEqual(1, report.sweep['recipient_cooldown'])
        self.assertFalse(any(('sent_messages' in q for q, d in group.executed)))

    def testReconciliationOutputIncludesSkipWithoutAcceptance(self):
        result = dict(created_candidates=1, created=0, already_active=0, finalized=0, excluded=0, ambiguous=0, failed=0, recipient_cooldown=1)
        output = []
        with patch.object(delivery, 'reconcileLongRoundupCutover', return_value=result):
            code = delivery.cutoverReconciliationMain(['--delivery-date', '2026-10-09', '--cadence', 'daily', '--cutover-id', '1', '--mail-time', '12'], output=output.append)
        self.assertEqual(0, code)
        self.assertIn('recipient_cooldown=1', output[0])
        self.assertIn('created=0', output[0])

    def testCooldownDispatchCountsSkipAndCommittedDrainDuration(self):
        from roundup.reddit_pm_queue import DispatchResult
        result = DispatchResult('recipient_cooldown', deliveryId=31, committed=True, drainDurationSeconds=9)
        records = []
        metrics.QueueMetrics(records.extend).recordDispatchEvents([result])
        self.assertEqual(['recipient-cooldown', 'queue-drain-duration-seconds'], [r['identifier'] for r in records])
        self.assertEqual([1, 9], [r['value'] for r in records])
        with self.assertRaises(ValueError):
            metrics.QueueMetrics(records.extend).recordDispatchEvents([DispatchResult('recipient_cooldown', deliveryId=31, committed=False, drainDurationSeconds=9)])

    def testFinalizedReplayIsNotAnAcceptanceOrIntegrityFailure(self):
        for status in ('whitelist', 'good', 'empty'):
            with self.subTest(status=status):
                cursor = FakeCursor(fetchoneResponses=[(42, False), None, (status,)])
                store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))
                config = SimpleNamespace(config_id=17, username='reader', subreddit='python', frequency=SimpleNamespace(value='daily'))
                records = []
                result = delivery.handoffScheduledRoundup(config, config.frequency, 'subject', {}, {}, {}, [DAY], storeFactory=lambda: store, metricsRecorder=records.extend, deliveryDate=DAY)
                self.assertEqual('already_finalized', result['kind'])
                self.assertEqual(['producer-already-finalized'], [r['identifier'] for r in records])
                self.assertFalse(any(('SET status' in q or 'sent_messages' in q for q, d in cursor.executed)))
                report = ProducerReport('daily', DAY, lambda _: None)
                report.establish([config])
                report.loadedConfigs(1)
                report.committed(config, result)
                report.recordSweep(dict(created=0, existing=0, skipped=0, failed=0))
                self.assertEqual('complete', report.status())
                self.assertEqual({0: 'already_finalized'}, report.terminals)

    def testPausedScheduledRoundupKeepsWebsiteDataAndReportsSkip(self):
        for body in (None, 'body', 'x' * 10001):
            with self.subTest(bodyLength=None if body is None else len(body)):
                cursor = FakeCursor(fetchoneResponses=[(42, True), None, (None,), ('reader', B, [A, B], 'later', True)], fetchallResponses=[[(42,)]])
                connection = FakeConnection([cursor])
                store = helper.RedditPmDeliveryStore(connection)
                config = SimpleNamespace(config_id=17, username='reader', subreddit='python', frequency=SimpleNamespace(value='daily'))
                matcher = Mock(matcher_id=23)
                post = Mock(is_comment=False, url='https://example.invalid/post')
                post.getPostId.return_value = 't3_post'
                post.getCommentId.return_value = ''
                records, events = ([], [])
                report = ProducerReport('daily', DAY, lambda line: events.append(json.loads(line.split(' ', 1)[1])))
                report.establish([config])
                report.loadedConfigs(1)
                with patch.object(delivery, 'renderRoundupBody', return_value=body) as render:
                    result = delivery.handoffScheduledRoundup(config, config.frequency, 'subject', {}, {matcher: [post]}, {}, [DAY], storeFactory=lambda: store, metricsRecorder=records.extend, deliveryDate=DAY)
                render.assert_not_called()
                self.assertEqual('recipient_cooldown', result['kind'])
                self.assertIsNone(result['deliveryId'])
                self.assertTrue(any(('INSERT INTO roundup ' in q for q, d in cursor.executed)))
                persisted = next((d for q, d in cursor.executed if 'INSERT INTO roundup_posts ' in q))
                self.assertEqual((42, 't3_post', '', 23, False), persisted)
                inserted = next((d for q, d in cursor.executed if 'INSERT INTO roundup ' in q))
                self.assertEqual(DAY, inserted[0])
                self.assertFalse(any(('sent_messages' in q or 'INSERT INTO public.reddit_pm_delivery ' in q for q, d in cursor.executed)))
                self.assertEqual(['recipient-cooldown'], [r['identifier'] for r in records])
                report.committed(config, result)
                report.recordSweep(dict(created=0, existing=0, skipped=0, failed=0))
                report.finalize()
                self.assertEqual('complete', events[-1]['status'])
                self.assertEqual(1, events[-1]['terminal_counts']['recipient_cooldown'])
                self.assertFalse(report.integrityFailure)
                connection.commit.assert_called_once_with()
