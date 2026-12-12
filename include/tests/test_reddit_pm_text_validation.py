"""Specific text rejection must not allow retries or starve healthy work."""
import json
import unittest
from unittest.mock import Mock, patch

import requests
from praw.exceptions import APIException

from db import reddit_pm_delivery_db_helper as helper
from reddit import reddit_pm_transport as transport
from roundup import reddit_pm_queue as queue, reddit_pm_metrics as metrics
from tests.test_reddit_pm_attempt import FakeClient, RecordingSession
from tests.test_reddit_pm_dispatcher import FakeStore, makeClaim
from tests.test_reddit_pm_delivery_db_helper import FakeConnection, FakeCursor
from tests.test_reddit_pm_rotation import RotationStore, realClient, A, B

REJECTION = ['VALIDATION_ERRORS', 'The value cannot be accepted', 'text']
PAYLOAD = transport.RedditPmPayload('reader', 'subject', 'body')


class PayloadRejectionStore(RotationStore):
    def quarantinePayloadRejection(self, deliveryId, ownerToken):
        self.calls.append(('payload_rejection', deliveryId, ownerToken))
        if self.transitionError:
            raise self.transitionError
        self.claim = None
        return dict(state='quarantined', attemptCount=3, rateLimitCount=0)


class TextValidationTransportTest(unittest.TestCase):
    def testExactStructuredRawAndExceptionRejectWithoutRetry(self):
        forms = [REJECTION, dict(error_type=REJECTION[0], message=REJECTION[1], field='text'),
                 dict(reason=REJECTION[0], explanation=REJECTION[1], field='text')]
        for form in forms:
            with self.subTest(form=form):
                client = FakeClient(result={'json': {'errors': [form]}})
                result = transport.attemptRedditPm(PAYLOAD, client)
                self.assertEqual(('payload_rejected', 'text_validation'), (result.outcome, result.reason))
                self.assertTrue(result.noSend)
                self.assertIsNone(result.terminalStatus)
                self.assertEqual(1, len(client.calls))
        result = transport.attemptRedditPm(PAYLOAD, FakeClient(error=APIException([REJECTION])))
        self.assertEqual('payload_rejected', result.outcome)

    def testOnlyUniformExactErrorsArePermanent(self):
        others = [['VALIDATION_ERRORS', REJECTION[1], 'subject'],
                  ['VALIDATION_ERRORS', 'different message', 'text'],
                  ['OTHER', REJECTION[1], 'text'], ['RATELIMIT', 'try in 2 minutes', ''],
                  ['NOT_WHITELISTED_BY_USER_MESSAGE', 'blocked', 'to'],
                  ['VALIDATION_ERRORS', REJECTION[1]], None]
        for other in others:
            for errors in ([other], [REJECTION, other], [other, REJECTION]):
                with self.subTest(errors=errors):
                    result = transport.attemptRedditPm(PAYLOAD, FakeClient(result={'json': {'errors': errors}}))
                    self.assertNotEqual('payload_rejected', result.outcome)
        result = transport.attemptRedditPm(PAYLOAD, FakeClient(result={'json': {'errors': [REJECTION, REJECTION]}}))
        self.assertEqual('payload_rejected', result.outcome)

    def testMixedApiExceptionKeepsExistingConservativeHandling(self):
        for other in (['OTHER', 'unknown', 'text'], ['RATELIMIT', 'in 1 minute', '']):
            result = transport.attemptRedditPm(PAYLOAD, FakeClient(error=APIException([REJECTION, other])))
            self.assertEqual('transient', result.outcome)
            self.assertFalse(result.noSend)

    def testRealPrawOneComposeAndProviderEvidence(self):
        session = RecordingSession(composeBody=json.dumps({'json': {'errors': [REJECTION]}}).encode())
        client = realClient(session, beforeCompose=Mock(return_value=True))
        with self.assertLogs(transport.loggerName, level='INFO') as logs:
            result = transport.attemptRedditPm(PAYLOAD, client)
        self.assertEqual('payload_rejected', result.outcome)
        self.assertTrue(result.noSend)
        self.assertEqual(1, client.composeGate.composeStarts)
        self.assertEqual(1, sum(url.endswith('/api/compose') for _, url, _ in session.calls))
        self.assertIn('VALIDATION_ERRORS', ' '.join(logs.output))
        self.assertIn('The value cannot be accepted', ' '.join(logs.output))
        self.assertIn('"field": "text"', ' '.join(logs.output))

    def testEarlierUncertainHttpMustNotBecomeDefinitiveRejection(self):
        for first in ('timeout', 'server'):
            session = RecordingSession(composeBody=json.dumps({'json': {'errors': [REJECTION]}}).encode())
            original = session.request
            starts = []
            def request(method, url, **kwargs):
                if url.endswith('/api/compose'):
                    starts.append(url)
                    if len(starts) == 1:
                        if first == 'timeout':
                            raise requests.ReadTimeout('uncertain')
                        response = requests.Response()
                        response.status_code = 503
                        return response
                return original(method, url, **kwargs)
            session.request = request
            client = realClient(session, beforeCompose=Mock(return_value=True))
            with patch('prawcore.sessions.time.sleep'):
                result = transport.attemptRedditPm(PAYLOAD, client)
            self.assertEqual('indeterminate' if first == 'timeout' else 'transient', result.outcome)
            self.assertFalse(result.noSend)


class TextValidationDispatchTest(unittest.TestCase):
    def testFirstRejectionQuarantinesWithoutAlternateOrLaterRetry(self):
        for sender in (A, B):
            store = PayloadRejectionStore(sender=sender)
            session = RecordingSession(composeBody=json.dumps({'json': {'errors': [REJECTION]}}).encode())
            def factory(senderKey, beforeCompose=None, clientCache=None):
                self.assertEqual(sender, senderKey)
                client = realClient(session, beforeCompose=beforeCompose)
                return lambda payload: transport.attemptRedditPm(transport.RedditPmPayload(*payload), client)
            with patch('reddit_pm_senders.getEnabledRedditPmSenders', return_value=(A, B)), \
                    patch.object(queue, '_defaultAttemptAdapterFactory', side_effect=factory) as adapters:
                result = queue.dispatchOne(storeFactory=lambda: store, productionCheck=lambda: True)
                nextResult = queue.dispatchOne(storeFactory=lambda: store, productionCheck=lambda: True)
            self.assertEqual(('quarantined', 'text_validation'), (result.kind, result.detail))
            self.assertEqual('no_work', nextResult.kind)
            self.assertEqual(1, adapters.call_count)
            self.assertEqual(1, sum(url.endswith('/api/compose') for _, url, _ in session.calls))
            self.assertEqual(1, store.calls.count(('payload_rejection', 31, 'owner-token')))
            self.assertFalse(any(isinstance(c, tuple) and c[0] in ('failure', 'finalize', 'mark_finalizing') for c in store.calls))
            self.assertFalse(result.committed)

    def testTransitionFailureStopsWithoutSuccessOrFallback(self):
        for error, kind in ((helper.StaleDeliveryOwner(), 'stale'), (RuntimeError('unknown commit'), 'error')):
            store = PayloadRejectionStore()
            store.transitionError = error
            adapter = Mock(return_value=transport.RedditPmAttemptResult('payload_rejected', 'text_validation', noSend=True))
            result = queue.dispatchOne(storeFactory=lambda: store, attemptAdapter=adapter)
            self.assertEqual(kind, result.kind)
            adapter.assert_called_once()

    def testUnprovenPayloadRejectionDoesNotUsePermanentTransition(self):
        store = PayloadRejectionStore()
        result = queue.dispatchOne(storeFactory=lambda: store, attemptAdapter=lambda p:
            transport.RedditPmAttemptResult('payload_rejected', 'text_validation', noSend=False))
        self.assertNotEqual('quarantined', result.kind)
        self.assertNotIn(('payload_rejection', 31, 'owner-token'), store.calls)

    def testHealthyDeliveryRunsAfterQuarantineAndFailureRemainsVisible(self):
        rejected = PayloadRejectionStore()
        healthy = FakeStore(makeClaim(deliveryId=32))
        stores = iter([rejected, healthy, FakeStore()])
        responses = iter([{'json': {'errors': [REJECTION]}}, {'json': {'errors': []}}])
        client = FakeClient()
        def adapter(payload):
            client.result = next(responses)
            return transport.attemptRedditPm(transport.RedditPmPayload(*payload), client)
        output = []
        exitCode = queue.dispatchCommandMain(output=output.append, storeFactory=lambda: next(stores), attemptAdapter=adapter)
        self.assertEqual(queue.EXIT_QUARANTINED, exitCode)
        self.assertIn(('finalize', 32, 'owner-token', 'accepted', 2), healthy.calls)
        self.assertEqual(2, len(client.calls))
        self.assertIn('quarantined_count=1', output[0])
        self.assertIn('first_quarantined_id=31', output[0])
        self.assertIn('drain_count=2', output[0])
        self.assertIn('result=no_work', output[0])

    def testQuarantineConsumesItemAndTimeBudgets(self):
        result = queue.DispatchResult('quarantined', 31, detail='text_validation')
        for maxItems, clock in ((1, [0, 0]), (10, [0, 601])):
            with patch.object(queue, 'dispatchOne', return_value=result) as dispatch, \
                    patch.object(queue.time, 'monotonic', side_effect=clock):
                output = []
                code = queue.dispatchCommandMain(output=output.append, storeFactory=Mock(), maxItems=maxItems)
            self.assertEqual(15, code)
            self.assertEqual(1, dispatch.call_count)
            self.assertIn('quarantined_count=1', output[0])
            self.assertIn('drain_count=1', output[0])

    def testSubsequentStopReasonAndFailureAreBothRetained(self):
        for kind, detail, exitCode in (('error', 'transition_failed', 70), ('stale', None, 16),
                ('retry_scheduled', 'transient', 12), ('deferred', 'sender_unavailable', 15)):
            results = [queue.DispatchResult('quarantined', 31, detail='text_validation'),
                       queue.DispatchResult(kind, 32, detail=detail)]
            with patch.object(queue, 'dispatchOne', side_effect=results):
                output = []
                code = queue.dispatchCommandMain(output=output.append, storeFactory=Mock())
            self.assertEqual(exitCode, code)
            self.assertIn('result=' + kind, output[0])
            self.assertIn('quarantined_count=1', output[0])
            self.assertIn('first_quarantined_id=31', output[0])

    def testUnrelatedQuarantineStillStopsDrain(self):
        with patch.object(queue, 'dispatchOne', return_value=queue.DispatchResult('quarantined', 31, detail='indeterminate')) as dispatch:
            self.assertEqual(15, queue.dispatchCommandMain(output=lambda s: None, storeFactory=Mock()))
        dispatch.assert_called_once()

    def testRepeatedRejectionsCountOnceEachAndNeverRunPastItemCap(self):
        results = [queue.DispatchResult('quarantined', i, detail='text_validation') for i in (31, 32, 33)]
        with patch.object(queue, 'dispatchOne', side_effect=results) as dispatch:
            output = []
            code = queue.dispatchCommandMain(output=output.append, storeFactory=Mock(), maxItems=2)
        self.assertEqual(15, code)
        self.assertEqual(2, dispatch.call_count)
        self.assertIn('quarantined_count=2', output[0])
        self.assertIn('first_quarantined_id=31', output[0])
        self.assertIn('drain_count=2', output[0])

    def testProviderWaitAfterQuarantineRetainsBudgetAndFailure(self):
        results = [queue.DispatchResult('quarantined', 31, detail='text_validation'),
                   queue.DispatchResult('deferred', 32, detail='reddit_ratelimit', delaySeconds=60)]
        with patch.object(queue, 'dispatchOne', side_effect=results) as dispatch, \
                patch.object(queue.time, 'monotonic', side_effect=[0, 0, 550]), \
                patch.object(queue.time, 'sleep') as sleep:
            output = []
            code = queue.dispatchCommandMain(output=output.append, storeFactory=Mock())
        self.assertEqual(15, code)
        self.assertEqual(2, dispatch.call_count)
        sleep.assert_not_called()
        self.assertIn('result=deferred', output[0])
        self.assertIn('detail=reddit_ratelimit', output[0])
        self.assertIn('quarantined_count=1', output[0])

    def testMetricsFailureDoesNotStopHealthyWorkOrHideQuarantine(self):
        results = [queue.DispatchResult('quarantined', 31, detail='text_validation'),
                   queue.DispatchResult('accepted', 32, committed=True), queue.DispatchResult('no_work', None)]
        with patch.object(queue, 'dispatchOne', side_effect=results) as dispatch, \
                patch.object(queue, 'queueStatus', return_value={}), \
                patch.object(metrics, 'createQueueMetrics', side_effect=RuntimeError('metrics unavailable')):
            output = []
            code = queue.dispatchCommandMain(output=output.append, storeFactory=Mock(), metricsRecorder=Mock())
        self.assertEqual(15, code)
        self.assertEqual(3, dispatch.call_count)
        self.assertIn('quarantined_count=1', output[0])

    def testRejectionMetricsAreQuarantineNotAcceptedOrRetry(self):
        result = queue.DispatchResult('quarantined', 31, detail='text_validation')
        self.assertEqual(('quarantined',), metrics.eventsForDispatchResult(result))


class TextValidationStoreTest(unittest.TestCase):
    def testSingleFencedUpdateExhaustsBudgetWithoutFinalizationOrPayloadMutation(self):
        cursor = FakeCursor(fetchoneResponses=[(31, 'quarantined', 3, 2)])
        connection = FakeConnection([cursor])
        result = helper.RedditPmDeliveryStore(connection).quarantinePayloadRejection(31, 'owner-token')
        self.assertEqual('quarantined', result['state'])
        updates = [(q, p) for q, p in cursor.executed if q.startswith('UPDATE')]
        self.assertEqual(1, len(updates))
        query, params = updates[0]
        self.assertIn("state = 'quarantined'", query)
        self.assertIn('attempt_count = 3', query)
        self.assertIn("last_failure_kind = 'reddit_api_error'", query)
        self.assertIn("state = 'claimed'", query)
        self.assertIn('owner_token = %s::uuid', query)
        self.assertIn('claim_expires_at > clock_timestamp()', query)
        assignments = query.split(' SET ')[1].split(' WHERE ')[0]
        for column in ('body', 'sender_key', 'sender_locked', 'fallback_safe', 'rate_limit_count', 'send_deadline', 'finalization_outcome'):
            self.assertNotIn(column + ' =', assignments)
        self.assertEqual((31, 'owner-token'), params)
        self.assertFalse(any('sent_messages' in q or 'reddit_pm_recipient' in q or q.startswith('DELETE') for q, _ in cursor.executed))

    def testStaleOwnerCannotQuarantine(self):
        cursor = FakeCursor(fetchoneResponses=[None])
        store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))
        with self.assertRaises(helper.StaleDeliveryOwner):
            store.quarantinePayloadRejection(31, 'old-owner')
