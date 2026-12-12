"""Offline CLI/log/metric proofs across real rotation and PRAW boundaries."""
import unittest
from unittest.mock import Mock, patch

from roundup import reddit_pm_queue as queue, reddit_pm_metrics as metrics
from tests import test_reddit_pm_rotation as rotation
from tests.test_reddit_pm_dispatcher import FakeStore

A, B = rotation.A, rotation.B


class RotationDiagnosticsTest(unittest.TestCase):
    def runDrain(self, stores, sessions, **options):
        return rotation.ProductionRotationTest().runDispatch(
            stores, sessions, command=True, **options)

    def testAuthFailureRecordsRetryWithoutAcceptanceAndOneSnapshot(self):
        batches = []
        snapshot = Mock()
        snapshot.getQueueStatus.return_value = dict(activeCount=1, head=None)
        stores = [rotation.RotationStore(31), rotation.RotationStore(32, locked=True)]
        code, _, lines, _ = self.runDrain(
            stores, {A: rotation.AuthSession(['invalid_grant']), B: rotation.AuthSession()},
            metricsRecorder=batches.append, statusStoreFactory=lambda: snapshot)
        self.assertEqual(queue.EXIT_RETRY_SCHEDULED, code)
        self.assertIn('delivery_id=31', lines[0])
        self.assertIn('detail=pre_compose_auth_rejected', lines[0])
        self.assertNotIn('excluded_senders', lines[0])
        events = [r['identifier'] for batch in batches for r in batch]
        self.assertEqual(0, events.count('accepted'))
        self.assertEqual(1, events.count('retryable'))
        self.assertEqual(1, events.count('queue-active-count'))
        self.assertEqual([], stores[1].calls)
        snapshot.getQueueStatus.assert_called_once_with()

    def testAuthQuarantineKeepsRetryCauseRatherThanDispatcherError(self):
        result = queue.DispatchResult('quarantined', 31, detail='pre_compose_auth_rejected')
        self.assertEqual(('retryable', 'quarantined'), metrics.eventsForDispatchResult(result))

    def testAuthFailurePreservesSafeFinalDiagnostics(self):
        batches = []
        snapshot = Mock()
        snapshot.getQueueStatus.return_value = dict(head=None)
        with self.assertLogs(level='INFO') as logs:
            code, _, lines, _ = self.runDrain(
                [rotation.RotationStore(), FakeStore(None)],
                {A: rotation.AuthSession(['invalid_grant']), B: rotation.AuthSession()},
                metricsRecorder=batches.append, statusStoreFactory=lambda: snapshot)
        self.assertEqual(queue.EXIT_RETRY_SCHEDULED, code)
        self.assertIn('result=retry_scheduled', lines[0])
        self.assertNotIn('excluded_senders', lines[0])
        text = '\n'.join(logs.output)
        for marker in ('sender selected deliveryId=31 senderKey=' + A,
                       'OAuthException', 'oauthCode=invalid_grant',
                       'dispatch finished result=retry_scheduled'):
            self.assertIn(marker, text)
        self.assertNotIn('senderKey=' + B, text)
        for secret in ('PRIVATE AUTH BODY', 'fake-password', 'fake-secret', 'access-token',
                       'subject-secret', 'body-secret', 'owner-token'):
            self.assertNotIn(secret, text + lines[0])
        events = [r['identifier'] for batch in batches for r in batch]
        self.assertEqual(0, events.count('accepted'))
        self.assertEqual(1, events.count('retryable'))
        self.assertEqual(1, events.count('queue-active-count'))

    def testLoggingFailureCannotChangeDeliveryClassificationOrRepeatCompose(self):
        session = rotation.AuthSession()
        with patch.object(queue.logger, 'info', side_effect=RuntimeError('PRIVATE LOGGER')):
            code, _, lines, _ = self.runDrain([rotation.RotationStore()], {A: session}, maxItems=1)
        self.assertEqual(queue.EXIT_ACCEPTED, code)
        self.assertIn('result=accepted', lines[0])
        self.assertEqual(1, sum(call[1].endswith('/api/compose') for call in session.calls))

    def testAuthAndPinErrorLoggerFailuresKeepOriginalOutcomes(self):
        for pinFailure in (False, True):
            store = rotation.RotationStore()
            if pinFailure:
                store.pinError = RuntimeError('PRIVATE COMMIT')
            sessions = {A: rotation.AuthSession([] if pinFailure else ['invalid_grant']),
                        B: rotation.AuthSession()}
            with patch.object(queue.logger, 'info', side_effect=RuntimeError('PRIVATE INFO')),                     patch.object(queue.logger, 'warning', side_effect=RuntimeError('PRIVATE WARNING')),                     patch.object(queue.logger, 'error', side_effect=RuntimeError('PRIVATE ERROR')):
                code, _, lines, _ = self.runDrain([store], sessions, maxItems=1)
            self.assertEqual(queue.EXIT_ERROR if pinFailure else queue.EXIT_RETRY_SCHEDULED, code)
            self.assertNotIn('excluded_senders', lines[0])
            self.assertNotIn('PRIVATE', lines[0])
            self.assertEqual(0, sum(call[1].endswith('/api/compose')
                                   for session in sessions.values() for call in session.calls))

    def testDiagnosticFailureIsReportedWithoutRawExceptionText(self):
        with patch.object(queue.logger, 'info', side_effect=RuntimeError('PRIVATE LOGGER')), \
                self.assertLogs(queue.loggerName, level='ERROR') as logs:
            code, _, _, _ = self.runDrain([rotation.RotationStore()], {A: rotation.AuthSession()}, maxItems=1)
        self.assertEqual(queue.EXIT_ACCEPTED, code)
        self.assertTrue(all('Reddit PM diagnostic logging failed' in line for line in logs.output))
        self.assertNotIn('PRIVATE LOGGER', '\n'.join(logs.output))

    def testResultTupleRetainsPositionalPrefixAndEmptyExclusionsDefault(self):
        result = queue.DispatchResult('accepted', 31, 1, 0, None, 12, True, None, 1, 'accepted')
        self.assertEqual(('accepted', 31, 1, 0, None, 12, True, None, 1, 'accepted'), result[:10])
        self.assertEqual((), result.excludedSenders)
        self.assertNotIn('excluded_senders', queue.renderResult(result))

    def testStopResultsKeepExistingExitMappingsAndSafeDetails(self):
        cases = [
            ([rotation.RotationStore()], {A: rotation.AuthSession(['invalid_grant']),
                                         B: rotation.AuthSession(['invalid_client'])}, {}, 12,
             'pre_compose_auth_rejected'),
            ([rotation.RotationStore()], {}, {'enabled': ''}, 64, 'invalid_sender_configuration'),
        ]
        pinStore = rotation.RotationStore()
        pinStore.pinError = RuntimeError('PRIVATE COMMIT')
        cases.append(([pinStore], {A: rotation.AuthSession()}, {}, 70, 'compose_pin_failed'))
        for stores, sessions, options, expected, detail in cases:
            with self.subTest(detail=detail), self.assertLogs(level='INFO') as logs:
                code, _, lines, _ = self.runDrain(stores, sessions, **options)
            self.assertEqual(expected, code)
            self.assertIn('detail=' + detail, lines[0])
            self.assertIn('delivery_id=31', lines[0])
            self.assertIn('dispatch finished result=', '\n'.join(logs.output))
            self.assertNotIn('PRIVATE', lines[0] + '\n'.join(logs.output))

    def testTimeBudgetExitKeepsCommittedEventAndExplicitStopDetail(self):
        with patch.object(queue, 'time', Mock(monotonic=Mock(side_effect=[0, 600]))), \
                self.assertLogs(queue.loggerName, level='INFO') as logs:
            code, _, lines, _ = self.runDrain([rotation.RotationStore()], {A: rotation.AuthSession()})
        self.assertEqual(queue.EXIT_ACCEPTED, code)
        self.assertIn('detail=drain_time_limit_reached', lines[0])
        self.assertIn('drain_count=1', lines[0])
        self.assertIn('detail=drain_time_limit_reached', '\n'.join(logs.output))
