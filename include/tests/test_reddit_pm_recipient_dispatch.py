"""Sticky routing through real dispatcher, transport and PRAW; offline HTTP."""
import json
import unittest
from unittest.mock import patch

from reddit import reddit_pm_transport as transport
from roundup import reddit_pm_queue as queue
from tests.test_reddit_pm_rotation import A, B, AuthSession, realClient, RotationStore


class StickyStore(RotationStore):
    def __init__(self, sender=A, safe=True):
        super().__init__(sender=sender)
        self.safe = safe
        self.rejected = []

    def pinSenderForCompose(self, deliveryId, ownerToken, senderKey, expire=True):
        super().pinSenderForCompose(deliveryId, ownerToken, senderKey, expire)
        prior = self.safe
        self.safe = False
        return {'fallbackSafe': prior}

    def recordNoSend(self, deliveryId, ownerToken, senderKey, fallbackSafe):
        self.safe = fallbackSafe
        return fallbackSafe

    def recordWhitelistRejection(self, deliveryId, ownerToken, senderKey, fallbackSafe):
        self.rejected.append(senderKey)
        self.safe = fallbackSafe
        alternate = B if senderKey == A else A
        final = not fallbackSafe or alternate in self.rejected
        return dict(senderKey=senderKey if final else alternate,
                    state='finalizing' if final else 'claimed',
                    fallbackSafe=fallbackSafe,
                    finalizationOutcome='whitelist' if final else None)


class StickyDispatchTest(unittest.TestCase):
    def dispatch(self, store, sessions):
        def factory(senderKey, **kwargs):
            return realClient(sessions[senderKey], **kwargs)
        with patch.object(transport, 'createRedditPmClientForSender', side_effect=factory), \
                patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': A + ',' + B}), \
                patch('prawcore.sessions.time.sleep'):
            return queue.dispatchOne(storeFactory=lambda: store, productionCheck=lambda: True)

    def testCleanWhitelistSwitchesSamePayloadAfterCommit(self):
        store = StickyStore()
        rejection = json.dumps({'json': {'errors': [
            ['NOT_WHITELISTED_BY_USER_MESSAGE', 'denied', 'to']]}}).encode()
        sessions = {A: AuthSession(composeBody=rejection), B: AuthSession()}
        original = sessions[B].request
        def request(method, url, **kwargs):
            self.assertEqual([A], store.rejected)
            self.assertEqual(B, store.claim['senderKey'])
            if url.endswith('/api/compose'):
                self.assertFalse(store.safe, 'risk must be committed before HTTP')
            return original(method, url, **kwargs)
        sessions[B].request = request
        result = self.dispatch(store, sessions)
        self.assertEqual('accepted', result.kind)
        self.assertEqual(B, store.claim['senderKey'])
        bodies = [next(c[2]['data'] for c in s.calls if c[1].endswith('/api/compose'))
                  for s in sessions.values()]
        self.assertEqual(bodies[0], bodies[1])
        self.assertEqual([A], store.rejected)

    def testAllStructuredErrorsMustProveSameKnownNoSend(self):
        for errors in (
                [['NOT_WHITELISTED_BY_USER_MESSAGE', 'denied', 'to'], ['UNKNOWN', 'unknown', '']],
                [['NOT_WHITELISTED_BY_USER_MESSAGE', 'denied', 'to'], ['RATELIMIT', 'wait', '']],
                ['NOT_WHITELISTED_BY_USER_MESSAGE'],
                [{'error_type': 'NOT_WHITELISTED_BY_USER_MESSAGE'}],
                [['NOT_WHITELISTED_BY_USER_MESSAGE', None, 'to']],
                [['not_whitelisted_by_user_message', 'denied', 'to']]):
            with self.subTest(errors=errors):
                store = StickyStore()
                result = self.dispatch(store, {A: AuthSession(composeBody=json.dumps(
                    {'json': {'errors': errors}}).encode())})
                self.assertEqual('retry_scheduled', result.kind)
                self.assertEqual([], store.rejected)
                self.assertFalse(store.safe)

    def testInternalRetryOnlyPreservesSafetyForCleanNoSend(self):
        rejection = json.dumps({'json': {'errors': [
            ['NOT_WHITELISTED_BY_USER_MESSAGE', 'denied', 'to']]}}).encode()
        for firstStatus, initialSafe, expected in ((401, True, 'accepted'),
                                                  (503, True, 'terminal'),
                                                  (401, False, 'terminal')):
            with self.subTest(status=firstStatus, safe=initialSafe):
                store = StickyStore(safe=initialSafe)
                sessions = {A: AuthSession(composeStatus=[firstStatus, 200], composeBody=rejection),
                            B: AuthSession()}
                result = self.dispatch(store, sessions)
                self.assertEqual(expected, result.kind)
                self.assertEqual([A], store.rejected)
                if expected == 'terminal':
                    self.assertEqual([], sessions[B].calls)
                    self.assertFalse(store.safe)

    def testClean429RestoresPriorSafetyButNeverSwitches(self):
        for safe in (False, True):
            with self.subTest(safe=safe):
                store = StickyStore(safe=safe)
                result = self.dispatch(store, {A: AuthSession(composeStatus=429)})
                self.assertEqual('deferred', result.kind)
                self.assertEqual(safe, store.safe)
                self.assertEqual(A, store.claim['senderKey'])
                self.assertEqual([], store.rejected)

    def testCooldownFinalizesWithoutProviderAndDrainsNextRecipient(self):
        from unittest.mock import Mock
        store = StickyStore()
        store.claim.update(finalizeOnly=True, finalizationOutcome='recipient_cooldown', payload=None)
        result = self.dispatch(store, {})
        self.assertEqual('recipient_cooldown', result.kind)
        self.assertTrue(result.committed)
        self.assertEqual([], store.events)
        store.closed = False
        nextStore = StickyStore(sender=B)
        output = []
        with patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': A + ',' + B}), \
                patch.object(transport, 'createRedditPmClientForSender',
                          side_effect=lambda senderKey, **kwargs: realClient(AuthSession(), **kwargs)):
            code = queue.dispatchCommandMain(storeFactory=Mock(side_effect=[store, nextStore]),
                productionCheck=lambda: True, maxItems=2, output=output.append)
        self.assertEqual(queue.EXIT_ACCEPTED, code)
        self.assertIn('drain_count=2', output[0])
        self.assertEqual([], store.events)

    def testBothWhitelistRejectionsUseCommittedFinalizationIntent(self):
        store = StickyStore()
        rejection = json.dumps({'json': {'errors': [
            ['NOT_WHITELISTED_BY_USER_MESSAGE', 'denied', 'to']]}}).encode()
        result = self.dispatch(store, {A: AuthSession(composeBody=rejection),
                                       B: AuthSession(composeBody=rejection)})
        self.assertEqual('terminal', result.kind)
        self.assertEqual([A, B], store.rejected)
        self.assertFalse(any(call[0] == 'mark_finalizing' for call in store.calls))
        self.assertEqual(('finalize', 31, 'owner-token', 'whitelist', 2), store.calls[-1])

    def testWhitelistCommitFailureStopsBeforeAlternateIo(self):
        from unittest.mock import Mock
        from db.reddit_pm_delivery_db_helper import StaleDeliveryOwner
        rejection = json.dumps({'json': {'errors': [
            ['NOT_WHITELISTED_BY_USER_MESSAGE', 'denied', 'to']]}}).encode()
        for error, kind in ((RuntimeError('unknown commit'), 'error'), (StaleDeliveryOwner('lost'), 'stale')):
            store = StickyStore()
            store.recordWhitelistRejection = Mock(side_effect=error)
            sessions = {A: AuthSession(composeBody=rejection), B: AuthSession()}
            result = self.dispatch(store, sessions)
            self.assertEqual(kind, result.kind)
            self.assertEqual(A, store.claim['senderKey'])
            self.assertEqual([], sessions[B].calls)
            self.assertEqual(['claim'], store.calls)

    def testAlternateTransientKeepsSelectionAndRechecksDeadline(self):
        from unittest.mock import Mock
        rejection = json.dumps({'json': {'errors': [
            ['NOT_WHITELISTED_BY_USER_MESSAGE', 'denied', 'to']]}}).encode()
        for eligible in (False, True):
            store = StickyStore()
            store.prepareAttempt = Mock(side_effect=[True, eligible])
            sessions = {A: AuthSession(composeBody=rejection), B: AuthSession(composeStatus=503)}
            result = self.dispatch(store, sessions)
            self.assertEqual('retry_scheduled' if eligible else 'expired', result.kind)
            self.assertEqual(B, store.claim['senderKey'])
            self.assertEqual([A], store.rejected)
            if not eligible:
                self.assertEqual([], sessions[B].calls)
            self.assertEqual(2, store.prepareAttempt.call_count)

    def testDisabledSenderExpiresWithoutSpendingBudgetsOrProviderIo(self):
        from db import reddit_pm_delivery_db_helper as helper
        from tests.test_reddit_pm_dispatch_sender_store import IdentityMemoryConnection
        for locked, safe, attempts, rejected in ((False, True, 0, [A]), (True, False, 2, []),
                                                 (True, True, 1, [A])):
            with self.subTest(locked=locked, safe=safe, attempts=attempts):
                durable = dict(state='pending', owner=None, live=False, sender=B,
                               selected=B, rejected=rejected, locked=locked, safe=safe,
                               attempts=attempts, rates=4, enqueued='original',
                               associations=(7,), dates=('original',))
                preserved = {k: durable[k] for k in ('sender', 'selected', 'locked', 'safe',
                             'attempts', 'rates', 'enqueued', 'associations', 'dates')}
                output = []
                with patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': A}), \
                        patch.object(transport, 'createRedditPmClientForSender') as factory:
                    code = queue.dispatchCommandMain(
                        storeFactory=lambda: helper.RedditPmDeliveryStore(IdentityMemoryConnection(durable)),
                        productionCheck=lambda: True, maxItems=1, output=output.append)
                factory.assert_not_called()
                self.assertEqual(queue.EXIT_EXPIRED, code)
                self.assertIn('result=expired', output[0])
                self.assertIn('detail=sender_unavailable', output[0])
                self.assertEqual(('expired', None), (durable['state'], durable['owner']))
                self.assertEqual(preserved, {k: durable[k] for k in preserved})

    def testWhitelistNeverSwitchesToDisabledAlternate(self):
        from unittest.mock import Mock
        from db import reddit_pm_delivery_db_helper as helper
        from tests.test_reddit_pm_dispatch_sender_store import IdentityMemoryConnection
        durable = dict(state='pending', owner=None, live=False, sender=A,
                       selected=A, locked=False, safe=True, attempts=1, rates=2)
        def storeFactory():
            store = helper.RedditPmDeliveryStore(IdentityMemoryConnection(durable))
            store.finalizeDelivery = Mock(return_value={'drainDurationSeconds': 1})
            return store
        rejection = json.dumps({'json': {'errors': [
            ['NOT_WHITELISTED_BY_USER_MESSAGE', 'denied', 'to']]}}).encode()
        sessions = {A: AuthSession(composeBody=rejection), B: AuthSession()}
        with patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': A}), \
                patch.object(transport, 'createRedditPmClientForSender',
                    side_effect=lambda senderKey, **kwargs: realClient(sessions[senderKey], **kwargs)):
            result = queue.dispatchOne(storeFactory=storeFactory, productionCheck=lambda: True)
        self.assertEqual('terminal', result.kind)
        self.assertEqual([], sessions[B].calls)
        self.assertEqual(1, sum(c[1].endswith('/api/compose') for c in sessions[A].calls))
        self.assertEqual(('finalizing', A, B, [A]),
                         tuple(durable[k] for k in ('state', 'sender', 'selected', 'rejected')))

    def testDisabledExpiryUnknownCommitStopsWithoutProviderIo(self):
        from db import reddit_pm_delivery_db_helper as helper
        from tests.test_reddit_pm_dispatch_sender_store import IdentityMemoryConnection
        for outcome in ('commit_unknown', 'rollback_unknown'):
            with self.subTest(outcome=outcome):
                durable = dict(state='pending', owner=None, live=False, sender=B,
                               selected=B, locked=True, safe=False, attempts=1, rates=2)
                connection = IdentityMemoryConnection(durable)
                originalCommit = connection.commit
                def commit():
                    if connection.pending['state'] == 'expired':
                        connection.commitOutcome = outcome
                    originalCommit()
                connection.commit = commit
                with patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': A}), \
                        patch.object(transport, 'createRedditPmClientForSender') as factory:
                    result = queue.dispatchOne(storeFactory=lambda: helper.RedditPmDeliveryStore(connection),
                                               productionCheck=lambda: True)
                    self.assertEqual(('error', 'transition_failed'), (result.kind, result.detail))
                    factory.assert_not_called()
                self.assertEqual('expired' if outcome == 'commit_unknown' else 'claimed', durable['state'])
                self.assertEqual((1, 2, B, True, False), tuple(durable[k] for k in
                                 ('attempts', 'rates', 'sender', 'locked', 'safe')))
                if outcome == 'rollback_unknown':
                    durable['live'] = False
                    with patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': A}), \
                            patch.object(transport, 'createRedditPmClientForSender') as factory:
                        result = queue.dispatchOne(storeFactory=lambda: helper.RedditPmDeliveryStore(
                            IdentityMemoryConnection(durable)), productionCheck=lambda: True)
                    self.assertEqual('takeover', result.kind)
                    self.assertEqual(2, durable['attempts'])
                    factory.assert_not_called()

    def testLostOwnerDuringDisabledExpiryIsStaleWithoutProviderIo(self):
        from unittest.mock import Mock
        from db.reddit_pm_delivery_db_helper import StaleDeliveryOwner
        store = StickyStore(sender=B)
        store.expireUnavailableSender = Mock(side_effect=StaleDeliveryOwner('lost'))
        with patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': A}), \
                patch.object(transport, 'createRedditPmClientForSender') as factory:
            result = queue.dispatchOne(storeFactory=lambda: store, productionCheck=lambda: True)
        self.assertEqual('stale', result.kind)
        factory.assert_not_called()
        self.assertEqual(['claim'], store.calls)
        self.assertTrue(store.closed)

    def testDisabledSelectedAccountExpiresWithoutRotating(self):
        store = StickyStore(sender=B)
        with patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': A}), \
                patch.object(transport, 'createRedditPmClientForSender') as factory:
            result = queue.dispatchOne(storeFactory=lambda: store, productionCheck=lambda: True)
        self.assertEqual('expired', result.kind)
        self.assertEqual('sender_unavailable', result.detail)
        self.assertEqual(B, store.claim['senderKey'])
        factory.assert_not_called()

    def testRealStoreWhitelistTransactionAndLateResponseRespectHttpGates(self):
        import datetime
        from db import reddit_pm_delivery_db_helper as helper
        from tests.test_reddit_pm_delivery_db_helper import FakeConnection, FakeCursor
        from tests.test_reddit_pm_http_deadline import BEFORE, AFTER
        day = datetime.date(2026, 10, 4)
        rejection = json.dumps({'json': {'errors': [
            ['NOT_WHITELISTED_BY_USER_MESSAGE', 'denied', 'to']]}}).encode()
        for late, unknownCommit in ((False, False), (True, False), (False, True)):
            with self.subTest(late=late, unknownCommit=unknownCommit):
                cursors = [
                    FakeCursor(fetchoneResponses=[
                        (31, 'reader', 'subject', 'body', 'daily', 'good', 'pending', 0, 0,
                         False, False, 1, 1, False, False, None),
                        ([day], BEFORE), ('reader', A, [], None, False),
                        (31, 'reader', 'subject', 'body', 'daily', 'good', 'claimed', 0, 0,
                         'owner', 'lease', None, A, False, True)]),
                    FakeCursor(fetchoneResponses=[('claimed', 'owner', True, 1), ([day], BEFORE)]),
                    FakeCursor(fetchoneResponses=[('claimed', 'owner', True, 1, A, False, True),
                                                 ([day], BEFORE), (31,)]),
                    FakeCursor(fetchoneResponses=[('claimed', 'owner', True, 'reader', A, True),
                        ('reader', A, [], None, False), (None,), (31,)]),
                    FakeCursor(fetchoneResponses=[('claimed', 'owner', True, 1),
                                                 ([day], AFTER if late else BEFORE), (31,)]),
                    FakeCursor(fetchoneResponses=[('claimed', 'owner', True, 1, B, True, True),
                                                 ([day], BEFORE), (31,)]),
                    FakeCursor(fetchoneResponses=[(31, 'retryable', 1, 0)]),
                ]
                connection = FakeConnection(list(cursors))
                store = helper.RedditPmDeliveryStore(connection)
                if unknownCommit:
                    def commit():
                        if connection.commit.call_count == 4:
                            raise RuntimeError('unknown whitelist commit')
                    connection.commit.side_effect = commit
                sessions = {A: AuthSession(composeBody=rejection), B: AuthSession(composeStatus=403)}
                for sender, session in sessions.items():
                    original = session.request
                    def request(method, url, sender=sender, original=original, **kwargs):
                        if url.endswith('/api/compose'):
                            self.assertEqual(3 if sender == A else 6, connection.commit.call_count)
                            pin = cursors[2 if sender == A else 5]
                            self.assertTrue(any('fallback_safe = FALSE' in q for q, _ in pin.executed))
                        return original(method, url, **kwargs)
                    session.request = request
                result = self.dispatch(store, sessions)
                self.assertEqual('error' if unknownCommit else ('expired' if late else 'retry_scheduled'), result.kind)
                updates = [(q, d) for q, d in cursors[3].executed if q.startswith('UPDATE')]
                self.assertEqual(B, updates[0][1][0])
                self.assertEqual((B, True, 'claimed', None), updates[1][1][:4])
                if late or unknownCommit:
                    self.assertEqual([], sessions[B].calls)
                self.assertFalse(any('sent_messages' in q for c in cursors for q, _ in c.executed))

    def testTimeoutThenWhitelistCannotEraseAmbiguity(self):
        import requests
        store = StickyStore()
        rejection = json.dumps({'json': {'errors': [
            ['NOT_WHITELISTED_BY_USER_MESSAGE', 'denied', 'to']]}}).encode()
        session = AuthSession(composeBody=rejection)
        original = session.request
        starts = []
        def request(method, url, **kwargs):
            if url.endswith('/api/compose'):
                starts.append(url)
                if len(starts) == 1:
                    raise requests.ReadTimeout('uncertain')
            return original(method, url, **kwargs)
        session.request = request
        alternate = AuthSession()
        result = self.dispatch(store, {A: session, B: alternate})
        self.assertEqual('terminal', result.kind)
        self.assertEqual(2, len(starts))
        self.assertEqual([A], store.rejected)
        self.assertFalse(store.safe)
        self.assertEqual([], alternate.calls)

    def testNoSendCommitFailureStopsInternalCleanRetry(self):
        from unittest.mock import Mock
        store = StickyStore()
        store.recordNoSend = Mock(side_effect=RuntimeError('unknown commit'))
        session = AuthSession(composeStatus=[401, 200])
        result = self.dispatch(store, {A: session})
        self.assertEqual('error', result.kind)
        self.assertEqual('compose_pin_failed', result.detail)
        self.assertEqual(1, sum(c[1].endswith('/api/compose') for c in session.calls))
        self.assertEqual(['claim'], store.calls)

    def testAssignedSenderIsNotReboundAndNewGateShapeAllowsHttp(self):
        store = StickyStore(sender=B)
        sessions = {A: AuthSession(), B: AuthSession()}
        result = self.dispatch(store, sessions)
        self.assertEqual('accepted', result.kind)
        self.assertEqual(B, store.claim['senderKey'])
        self.assertEqual([], sessions[A].calls)
        self.assertEqual([('pin', 31, B, True)], store.events)
        self.assertFalse(store.safe)
