"""Real PRAW and production dispatcher; only HTTP/persistence are fake."""
import json
import unittest
from unittest.mock import Mock, patch

import requests
from prawcore import OAuthException

from db import reddit_pm_delivery_db_helper as helper
from reddit import reddit_pm_transport as transport
from roundup import reddit_pm_queue as queue
from reddit_pm_senders import REDDIT_PM_SENDERS
from tests.test_reddit_pm_attempt import RecordingSession
from tests.test_reddit_pm_dispatcher import FakeStore, makeClaim

A, B = REDDIT_PM_SENDERS


class AuthSession(RecordingSession):
    def __init__(self, authCodes=(), **kwargs):
        super().__init__(**kwargs)
        self.authCodes = list(authCodes)

    def request(self, method, url, **kwargs):
        response = super().request(method, url, **kwargs)
        if url.endswith('/api/v1/access_token') and self.authCodes:
            code = self.authCodes.pop(0)
            if code is not None:
                response._content = json.dumps({
                    'error': code, 'error_description': 'PRIVATE AUTH BODY',
                }).encode()
        return response


def realClient(session, **kwargs):
    return transport.createRedditPmClient(
        clientId='fake-client', clientSecret='fake-secret', username='fake-user',
        password='fake-password', userAgent='offline rotation integration',
        session=session, **kwargs)


class AuthClassificationTest(unittest.TestCase):
    def testExplicitTokenRejectionBeforeComposeIsTypedAndSafe(self):
        for code in ('invalid_grant', 'invalid_client', 'unauthorized_client'):
            with self.subTest(code=code):
                session = AuthSession([code])
                gate = Mock(return_value=True)
                client = realClient(session, beforeCompose=gate)
                with self.assertLogs(transport.loggerName, level='INFO') as logs:
                    result = transport.attemptRedditPm(
                        transport.RedditPmPayload('reader', 'subject', 'body'), client)
                self.assertEqual('pre_compose_auth_rejected', result.outcome)
                self.assertEqual('reddit_client_error', result.reason)
                gate.assert_not_called()
                self.assertEqual(1, len(session.calls))
                self.assertIn('OAuthException', ' '.join(logs.output))
                self.assertIn('oauthCode=' + code, ' '.join(logs.output))
                self.assertNotIn('PRIVATE AUTH BODY', ' '.join(logs.output))

    def testCompose401RefreshRejectionCannotAuthorizeFallback(self):
        session = AuthSession([None, 'invalid_grant'], composeStatus=401)
        gate = Mock(return_value=True)
        client = realClient(session, beforeCompose=gate)
        with patch('prawcore.sessions.time.sleep'):
            result = transport.attemptRedditPm(
                transport.RedditPmPayload('reader', 'subject', 'body'), client)
        self.assertEqual('transient', result.outcome)
        self.assertEqual(1, client.composeGate.composeStarts)

    def testEveryHttpStartIsTrackedEvenWithoutResponseError(self):
        session = AuthSession(composeStatus=[401, 200])
        gate = Mock(return_value=True)
        client = realClient(session, beforeCompose=gate)
        with patch('prawcore.sessions.time.sleep'):
            result = transport.attemptRedditPm(
                transport.RedditPmPayload('reader', 'subject', 'body'), client)
        self.assertEqual('accepted', result.outcome)
        self.assertEqual([False, True], [call.kwargs['mayHaveSent'] for call in gate.call_args_list])
        self.assertEqual(2, client.composeGate.composeStarts)

    def testAuthRejectionAfterTimeoutKeepsPriorIndeterminateResult(self):
        session = AuthSession([None, 'invalid_grant'])
        client = realClient(session, beforeCompose=Mock(return_value=True))
        original = session.request
        def request(method, url, **kwargs):
            if url.endswith('/api/compose'):
                client.reddit._core._authorizer._clear_access_token()
                raise requests.ReadTimeout('PRIVATE TIMEOUT')
            return original(method, url, **kwargs)
        session.request = request
        with patch('prawcore.sessions.time.sleep'):
            result = transport.attemptRedditPm(
                transport.RedditPmPayload('reader', 'subject', 'body'), client)
        self.assertEqual('indeterminate', result.outcome)
        self.assertEqual('transport_failure', result.reason)
        self.assertEqual(1, client.composeGate.composeStarts)

    def testAuthDiagnosticFailureCannotChangeTypedRejection(self):
        client = realClient(AuthSession(['invalid_grant']), beforeCompose=Mock(return_value=True))
        with patch.object(transport.logger, 'error', side_effect=RuntimeError('logging failed')), \
                patch.object(transport.logger, 'log', side_effect=RuntimeError('logging failed')):
            result = transport.attemptRedditPm(
                transport.RedditPmPayload('reader', 'subject', 'body'), client)
        self.assertEqual('pre_compose_auth_rejected', result.outcome)

    def testUnknownOAuthCodeOrAbsentTrackingNeverProvesNoCompose(self):
        for code in ('unknown PRIVATE AUTH CODE', 'temporarily_unavailable'):
            with self.subTest(code=code):
                client = realClient(AuthSession([code]), beforeCompose=Mock(return_value=True))
                with self.assertLogs(transport.loggerName, level='INFO') as logs:
                    result = transport.attemptRedditPm(
                        transport.RedditPmPayload('reader', 'subject', 'body'), client)
                self.assertEqual('transient', result.outcome)
                self.assertNotIn(code, ' '.join(logs.output))
        from tests.test_reddit_pm_attempt import FakeClient
        result = transport.attemptRedditPm(
            transport.RedditPmPayload('reader', 'subject', 'body'),
            FakeClient(error=OAuthException(requests.Response(), 'invalid_grant', 'PRIVATE')))
        self.assertEqual('transient', result.outcome)


class RotationStore(FakeStore):
    def __init__(self, deliveryId=31, sender=A, locked=False, events=None):
        super().__init__(dict(makeClaim(deliveryId=deliveryId), senderKey=sender,
                              senderLocked=locked))
        self.events = events if events is not None else []
        self.pinError = None
        self.expireError = None

    def prepareAttempt(self, deliveryId, ownerToken, expire=True):
        return True

    def pinSenderForCompose(self, deliveryId, ownerToken, senderKey, expire=True):
        assert not self.closed
        assert (deliveryId, ownerToken) == (self.claim['id'], self.claim['ownerToken'])
        self.events.append(('pin', deliveryId, senderKey, expire))
        if self.pinError:
            raise self.pinError
        return {'fallbackSafe': False}

    def expireUnavailableSender(self, deliveryId, ownerToken):
        assert (deliveryId, ownerToken) == (self.claim['id'], self.claim['ownerToken'])
        self.calls.append(('expire_unavailable', deliveryId, ownerToken))
        if self.expireError:
            raise self.expireError
        return dict(id=deliveryId, state='expired')

    def recordNoSend(self, deliveryId, ownerToken, senderKey, fallbackSafe):
        return fallbackSafe


class ProductionRotationTest(unittest.TestCase):
    def runDispatch(self, stores, sessions, command=False, enabled=None, **options):
        clients = {}
        def factory(senderKey, **kwargs):
            client = realClient(sessions[senderKey], **kwargs)
            clients[senderKey] = client
            sessions[senderKey].client = client
            return client
        output = []
        with patch.object(transport, 'createRedditPmClientForSender', side_effect=factory) as create, \
                patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': A + ',' + B if enabled is None else enabled}), \
                patch('prawcore.sessions.time.sleep'):
            dispatch = queue.dispatchCommandMain if command else queue.dispatchOne
            if command:
                options['output'] = output.append
            result = dispatch(storeFactory=Mock(side_effect=stores),
                              productionCheck=lambda: True, **options)
        return result, clients, output, create

    def testAssignedHeadsRemainStickyBeforeEveryProviderCall(self):
        events = []
        stores = [RotationStore(deliveryId=i, sender=B, events=events) for i in (31, 32, 33)]
        sessions = {A: AuthSession(), B: AuthSession()}
        code, clients, output, create = self.runDispatch(stores, sessions, command=True, maxItems=3)
        self.assertEqual(queue.EXIT_ACCEPTED, code)
        self.assertEqual([('pin', i, B, True) for i in (31, 32, 33)], events)
        self.assertEqual([], sessions[A].calls)
        self.assertEqual([B], [call.args[0] for call in create.call_args_list])
        self.assertIn('drain_count=3', output[0])

    def testProductionGatePinsEveryComposeAfterAuthAndBeforeIo(self):
        store = RotationStore(locked=True)
        session = AuthSession(composeStatus=[401, 200])
        original = session.request
        def request(method, url, **kwargs):
            if url.endswith('/api/compose'):
                self.assertTrue(store.claim['senderLocked'])
                self.assertEqual('pin', store.events[-1][0])
                store.events.append(('http', store.claim['id']))
            return original(method, url, **kwargs)
        session.request = request
        result, _, _, _ = self.runDispatch([store], {A: session})
        self.assertEqual('accepted', result.kind)
        self.assertEqual([('pin', 31, A, True), ('http', 31),
                          ('pin', 31, A, False), ('http', 31)], store.events)

    def testAuthRejectionRetainsSameAssignmentAcrossRuns(self):
        for run in range(2):
            store = RotationStore()
            sessions = {A: AuthSession(['invalid_grant']), B: AuthSession()}
            result, _, _, create = self.runDispatch([store], sessions)
            self.assertEqual('retry_scheduled', result.kind)
            self.assertEqual(A, store.claim['senderKey'])
            self.assertEqual([], sessions[B].calls)
            self.assertEqual((), result.excludedSenders)
            self.assertEqual([], store.events)
            create.assert_called_once()

    def testBothAuthFailuresConsumeOneLogicalFailureAndStop(self):
        store = RotationStore()
        result, _, _, create = self.runDispatch(
            [store], {A: AuthSession(['invalid_grant']), B: AuthSession(['invalid_client'])})
        self.assertEqual('retry_scheduled', result.kind)
        self.assertEqual(1, result.attemptCount)
        self.assertEqual(['claim', ('failure', 31, 'owner-token', 'reddit_client_error')], store.calls)
        self.assertEqual((), result.excludedSenders)
        self.assertEqual([], store.events)

    def testPinExceptionStopsWithoutSendFailureTransitionOrFallback(self):
        store = RotationStore(locked=True)
        store.pinError = RuntimeError('PRIVATE UNKNOWN COMMIT')
        session = AuthSession()
        result, _, _, create = self.runDispatch([store], {A: session})
        self.assertEqual('error', result.kind)
        self.assertEqual('compose_pin_failed', result.detail)
        self.assertEqual(1, len(session.calls))
        self.assertEqual(['claim'], store.calls)
        create.assert_called_once()

    def testPinnedAndLegacyAuthFailuresNeverSwitchIdentity(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                store = RotationStore(sender=B, locked=True)
                if legacy:
                    del store.claim['senderLocked']
                session = AuthSession(['invalid_grant'])
                result, _, _, create = self.runDispatch([store], {B: session}, enabled=A + ',' + B)
                self.assertEqual('retry_scheduled', result.kind)
                self.assertEqual((), result.excludedSenders)
                self.assertEqual(B, create.call_args.args[0])
                create.assert_called_once()
                self.assertEqual([], store.events)

    def testAuthFailureStopsHeadWithoutTouchingLaterWork(self):
        stores = [RotationStore(), RotationStore(deliveryId=32, locked=True)]
        code, _, output, _ = self.runDispatch(
            stores, {A: AuthSession(['invalid_grant']), B: AuthSession()}, command=True)
        self.assertEqual(queue.EXIT_RETRY_SCHEDULED, code)
        self.assertIn('detail=pre_compose_auth_rejected', output[0])
        self.assertEqual([], stores[1].calls)
        self.assertEqual([], stores[1].events)

    def testPostComposeAuthTimeoutServerAndUnknownErrorsNeverSwitch(self):
        cases = [
            (AuthSession([None, 'invalid_grant'], composeStatus=401), 'retry_scheduled', 'reddit_client_error'),
            (AuthSession(composeError=requests.ReadTimeout('PRIVATE')), 'retry_scheduled', 'transport_failure'),
            (AuthSession(composeStatus=503), 'retry_scheduled', 'server_error'),
            (AuthSession(composeError=RuntimeError('PRIVATE')), 'error', 'reddit_client_error'),
        ]
        for session, kind, reason in cases:
            with self.subTest(kind=kind, reason=reason):
                store = RotationStore()
                result, _, _, create = self.runDispatch([store], {A: session})
                self.assertEqual(kind, result.kind)
                self.assertTrue(store.claim['senderLocked'])
                self.assertEqual(A, store.claim['senderKey'])
                self.assertEqual((), result.excludedSenders)
                self.assertEqual(('failure', 31, 'owner-token', reason), store.calls[-1])
                create.assert_called_once()

    def testGenericTokenHttpAndTransportFailuresDoNotAuthorizeFallback(self):
        for failure in (401, 503, requests.ReadTimeout('PRIVATE'), RuntimeError('PRIVATE')):
            with self.subTest(kind=type(failure).__name__, status=failure if isinstance(failure, int) else None):
                store = RotationStore()
                session = AuthSession()
                original = session.request
                def request(method, url, **kwargs):
                    self.assertTrue(url.endswith('/api/v1/access_token'))
                    if isinstance(failure, Exception):
                        raise failure
                    response = original(method, url, **kwargs)
                    response.status_code = failure
                    return response
                session.request = request
                result, _, _, create = self.runDispatch([store], {A: session})
                self.assertEqual('error' if type(failure) is RuntimeError else 'retry_scheduled', result.kind)
                self.assertEqual((), result.excludedSenders)
                self.assertEqual([], store.events)
                self.assertFalse(store.claim['senderLocked'])
                create.assert_called_once()

    def testRetryPinCommitFailureCannotBecomeProviderRetryOrFailover(self):
        store = RotationStore()
        session = AuthSession(composeStatus=[503, 200])
        original = session.request
        def request(method, url, **kwargs):
            response = original(method, url, **kwargs)
            if url.endswith('/api/compose'):
                store.pinError = RuntimeError('PRIVATE COMMIT')
            return response
        session.request = request
        result, clients, _, create = self.runDispatch([store], {A: session})
        self.assertEqual('error', result.kind)
        self.assertEqual('compose_pin_failed', result.detail)
        self.assertEqual(1, clients[A].composeGate.composeStarts)
        self.assertTrue(store.claim['senderLocked'])
        self.assertEqual(['claim'], store.calls)
        self.assertEqual([('pin', 31, A, True), ('pin', 31, A, False)], store.events)
        create.assert_called_once()

    def testSingleAccountAuthFailureStopsAndBothFailuresCanQuarantine(self):
        for enabled, state, expected in ((A, 'retryable', 'retry_scheduled'),
                                         (A + ',' + B, 'quarantined', 'quarantined')):
            with self.subTest(enabled=enabled):
                store = RotationStore()
                store.failureState = state
                result, _, _, create = self.runDispatch(
                    [store], {A: AuthSession(['invalid_grant']), B: AuthSession(['invalid_grant'])},
                    enabled=enabled)
                self.assertEqual(expected, result.kind)
                self.assertEqual(1, create.call_count)
                self.assertEqual(1, sum(call[0] == 'failure' for call in store.calls))

    def testTerminalRecipientDoesNotExcludeHealthySender(self):
        stores = [RotationStore(deliveryId=i) for i in (31, 32, 33)]
        sessions = {A: AuthSession(composeBody=b'{"json":{"errors":[["INVALID_USER","missing","to"]]}}'),
                    B: AuthSession()}
        code, _, output, _ = self.runDispatch(stores, sessions, command=True, maxItems=3)
        self.assertEqual(queue.EXIT_TERMINAL, code)
        self.assertEqual([A, A, A], [store.claim['senderKey'] for store in stores])
        self.assertNotIn('excluded_senders', output[0])

    def testRateLimitRetainsPinnedAccountAndSharedBackoff(self):
        now = [0]
        events = []
        first = RotationStore(events=events)
        second = RotationStore(locked=True, events=events)
        session = AuthSession(composeStatus=[429, 200], composeHeaders={'Retry-After': '60'})
        original = session.request
        def request(method, url, **kwargs):
            if url.endswith('/api/compose'):
                now[0] += 600  # return durable deferral rather than waiting in this invocation
            return original(method, url, **kwargs)
        session.request = request
        with patch.object(queue.time, 'monotonic', side_effect=lambda: now[0]):
            code, _, output, create = self.runDispatch([first], {A: session}, command=True)
        self.assertEqual(queue.EXIT_DEFERRED, code)
        self.assertTrue(first.claim['senderLocked'])
        self.assertNotIn('excluded_senders', output[0])
        self.assertEqual(('defer', 31, 'owner-token', 61, 'http_429'), first.calls[-1])
        result, _, _, _ = self.runDispatch([second], {A: session}, enabled=A + ',' + B)
        self.assertEqual('accepted', result.kind)
        self.assertEqual(A, second.claim['senderKey'])

    def testDisabledAssignmentExpiresInsteadOfRotatingOrBlocking(self):
        for locked in (False, True):
            store = RotationStore(sender=A, locked=locked)
            result, _, _, create = self.runDispatch([store], {}, enabled=B)
            self.assertEqual('expired', result.kind)
            self.assertEqual('sender_unavailable', result.detail)
            self.assertEqual(A, store.claim['senderKey'])
            create.assert_not_called()

    def testInvalidEnablementFailsBeforeProviderWithoutRebinding(self):
        for enabled in ('', 'unknown', A + ',' + A):
            store = RotationStore()
            result, _, _, create = self.runDispatch([store], {}, enabled=enabled)
            self.assertEqual('validation_failure', result.kind)
            self.assertEqual(A, store.claim['senderKey'])
            self.assertEqual([], store.events)
            create.assert_not_called()

    def testNoWorkAndFinalizeOnlyDoNotResolveConfigOrConstructClients(self):
        final = RotationStore(sender=B, locked=True)
        final.claim.update(finalizeOnly=True, finalizationOutcome='accepted', payload=None)
        for store, expected in ((FakeStore(None), 'no_work'), (final, 'accepted')):
            with self.subTest(expected=expected):
                result, _, _, create = self.runDispatch([store], {}, enabled='invalid')
                self.assertEqual(expected, result.kind)
                create.assert_not_called()

    def testUnpinnedWorkUsesAssignedSenderAndComposeGate(self):
        store = RotationStore(sender=B)
        result, _, _, create = self.runDispatch([store], {B: AuthSession()})
        self.assertEqual('accepted', result.kind)
        self.assertEqual(B, store.claim['senderKey'])
        self.assertEqual([('pin', 31, B, True)], store.events)
        create.assert_called_once()

    def testUnknownPinResultAndStaleFenceStopWithoutMutationOrSend(self):
        for value in (None, helper.StaleDeliveryOwner('PRIVATE')):
            with self.subTest(kind=type(value).__name__):
                store = RotationStore()
                store.pinSenderForCompose = Mock(side_effect=value) if value else Mock(return_value=value)
                session = AuthSession()
                result, _, _, create = self.runDispatch([store], {A: session})
                self.assertEqual('stale' if value else 'error', result.kind)
                self.assertFalse(store.claim['senderLocked'])
                self.assertEqual(1, len(session.calls))
                self.assertEqual(['claim'], store.calls)
                create.assert_called_once()

    def testEligibilityRechecksDeadlineAndOwnerWithoutExtendingClaim(self):
        for refusal, expected in ((False, 'expired'), (helper.StaleDeliveryOwner('lost'), 'stale')):
            store = RotationStore()
            store.prepareAttempt = Mock(side_effect=refusal) if isinstance(refusal, Exception) else Mock(return_value=refusal)
            session = AuthSession()
            result, _, _, _ = self.runDispatch([store], {A: session})
            self.assertEqual(expected, result.kind)
            store.prepareAttempt.assert_called_once_with(31, 'owner-token')
            self.assertEqual([], session.calls)

    def testCachedClientComposeHistoryResetsBeforeLaterAuthFailure(self):
        stores = [RotationStore(deliveryId=i) for i in (31, 32)]
        session = AuthSession([None, 'invalid_grant'])
        original = session.request
        def request(method, url, **kwargs):
            response = original(method, url, **kwargs)
            if url.endswith('/api/compose'):
                session.client.reddit._core._authorizer._clear_access_token()
            return response
        session.request = request
        code, clients, output, create = self.runDispatch(
            stores, {A: session, B: AuthSession()}, command=True, maxItems=2)
        self.assertEqual(queue.EXIT_RETRY_SCHEDULED, code)
        self.assertEqual([A, A], [store.claim['senderKey'] for store in stores])
        self.assertEqual(0, clients[A].composeGate.composeStarts)
        self.assertEqual([A], [call.args[0] for call in create.call_args_list])
        self.assertNotIn('excluded_senders', output[0])


class DrainBudgetTest(unittest.TestCase):
    def testSustainedArrivalsStopBetweenLogicalAttemptsAtTenMinutes(self):
        now = [0]
        stores = []
        def storeFactory():
            store = FakeStore(makeClaim(deliveryId=len(stores) + 1))
            stores.append(store)
            return store
        def attempt(payload):
            now[0] += 200
            return transport.RedditPmAttemptResult('accepted', 'accepted')
        output = []
        with patch.object(queue.time, 'monotonic', side_effect=lambda: now[0]):
            code = queue.dispatchCommandMain(storeFactory=storeFactory, attemptAdapter=attempt,
                                             output=output.append)
        self.assertEqual(queue.EXIT_ACCEPTED, code)
        self.assertEqual(3, len(stores))
        self.assertIn('drain_count=3', output[0])
        self.assertIn('detail=drain_time_limit_reached', output[0])

    def testProviderWaitBeyondRemainingBudgetReturnsDurableDeferralWithoutSleep(self):
        store = FakeStore(makeClaim())
        factory = Mock(side_effect=[store])
        with patch.object(queue.time, 'sleep') as sleep:
            code = queue.dispatchCommandMain(
                storeFactory=factory, attemptAdapter=lambda _: transport.RedditPmAttemptResult(
                    'rate_limited', 'http_429', retryAfterSeconds=601), output=lambda _: None)
        self.assertEqual(queue.EXIT_DEFERRED, code)
        sleep.assert_not_called()
        factory.assert_called_once()
        self.assertEqual(('defer', 31, 'owner-token', 602, 'http_429'), store.calls[-1])

    def testRepeatedRateDeferralsCannotDrainForeverOrSleepPastBudget(self):
        now = [0]
        factory = Mock(side_effect=[FakeStore(makeClaim()) for _ in range(4)])
        output = []
        def sleep(seconds):
            now[0] += seconds
        with patch.object(queue.time, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(queue.time, 'sleep', side_effect=sleep) as sleeper:
            code = queue.dispatchCommandMain(
                storeFactory=factory, attemptAdapter=lambda _: transport.RedditPmAttemptResult(
                    'rate_limited', 'http_429', retryAfterSeconds=240), output=output.append)
        self.assertEqual(queue.EXIT_DEFERRED, code)
        self.assertEqual(3, factory.call_count)
        self.assertEqual(2, sleeper.call_count)
        self.assertEqual(482, now[0])
        self.assertIn('detail=http_429', output[0])


class RealStorePinIntegrationTest(unittest.TestCase):
    """Application store + dispatcher + SDK, fake SQL transaction/HTTP only."""
    def testProductionFactoriesUseOnlyPersistedCredentialsOnAuthFailure(self):
        store = RotationStore(sender=B)
        session = AuthSession(['invalid_grant'])
        def credentials(senderKey):
            return dict(clientId='fake-client', clientSecret='fake-secret', username=senderKey,
                        password='fake-password', userAgent='offline full production factory')
        with patch('reddit_pm_senders.getRedditPmSenderCredentials', side_effect=credentials) as resolver,                 patch('prawcore.requestor.requests.Session', return_value=session) as sessions,                 patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': A + ',' + B}):
            result = queue.dispatchOne(storeFactory=lambda: store, productionCheck=lambda: True)
        self.assertEqual('retry_scheduled', result.kind)
        resolver.assert_called_once_with(B)
        sessions.assert_called_once()
        self.assertEqual([], store.events)
        self.assertEqual(1, len(session.calls))
        self.assertEqual(B, dict(session.calls[0][2]['data'])['username'])

    def testUnknownCommitForbidsHttpAndRestartHonorsBothDurableOutcomes(self):
        from tests.test_reddit_pm_dispatch_sender_store import IdentityMemoryConnection
        for outcome, expectedLocked in (('commit_unknown', True), ('rollback_unknown', False)):
            with self.subTest(outcome=outcome):
                durable = dict(state='pending', owner=None, live=False, sender=B,
                               locked=False, attempts=0)
                connection = IdentityMemoryConnection(durable)
                store = helper.RedditPmDeliveryStore(connection)
                session = AuthSession()
                original = session.request
                def request(method, url, **kwargs):
                    self.assertEqual(B, durable['sender'], 'claim must preserve persisted recipient selection')
                    response = original(method, url, **kwargs)
                    if url.endswith('/api/v1/access_token'):
                        connection.commitOutcome = outcome
                    return response
                session.request = request
                def factory(senderKey, **kwargs):
                    return realClient(session, **kwargs)
                with patch.object(transport, 'createRedditPmClientForSender', side_effect=factory), \
                        patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': B}):
                    result = queue.dispatchOne(storeFactory=lambda: store, productionCheck=lambda: True)
                self.assertEqual('error', result.kind)
                self.assertEqual('compose_pin_failed', result.detail)
                self.assertEqual(1, len(session.calls), 'unknown pin commit must prohibit compose')
                self.assertEqual((B, expectedLocked, 0),
                                 (durable['sender'], durable['locked'], durable['attempts']))
                self.assertFalse(any('attempt_count = attempt_count + 1' in q for q, _ in connection.executed))

                durable['live'] = False
                def nextStore():
                    return helper.RedditPmDeliveryStore(IdentityMemoryConnection(durable))
                with patch.object(transport, 'createRedditPmClientForSender') as create:
                    takeover = queue.dispatchOne(storeFactory=nextStore, productionCheck=lambda: True)
                self.assertEqual('takeover', takeover.kind)
                create.assert_not_called()

                authSession = AuthSession(['invalid_grant'])
                def authFactory(senderKey, **kwargs):
                    return realClient(authSession, **kwargs)
                with patch.object(transport, 'createRedditPmClientForSender', side_effect=authFactory) as create, \
                        patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': A + ',' + B}):
                    retry = queue.dispatchOne(storeFactory=nextStore, productionCheck=lambda: True)
                self.assertEqual('retry_scheduled', retry.kind)
                self.assertEqual(B, create.call_args.args[0])
                self.assertEqual(expectedLocked, durable['locked'])
                self.assertEqual(2, durable['attempts'])

    def testUnpinnedCrashRecoveryUsesSavedRecipientSelection(self):
        from tests.test_reddit_pm_dispatch_sender_store import IdentityMemoryConnection
        durable = dict(state='claimed', owner='old-owner', live=True, sender=B,
                       selected=A, locked=False, attempts=0)
        durable['live'] = False  # crash before auth/pin
        def nextStore():
            return helper.RedditPmDeliveryStore(IdentityMemoryConnection(durable))
        with patch.object(transport, 'createRedditPmClientForSender') as create:
            result = queue.dispatchOne(storeFactory=nextStore, productionCheck=lambda: True)
        self.assertEqual('takeover', result.kind)
        create.assert_not_called()
        with patch.object(transport, 'createRedditPmClientForSender',
                          side_effect=lambda senderKey, **kwargs: realClient(AuthSession(['invalid_grant']), **kwargs)), \
                patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': A}):
            result = queue.dispatchOne(storeFactory=nextStore, productionCheck=lambda: True)
        self.assertEqual('retry_scheduled', result.kind)
        self.assertEqual((A, False), (durable['sender'], durable['locked']))
