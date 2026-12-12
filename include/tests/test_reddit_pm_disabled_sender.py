"""A disabled PM sender must never stop the global FIFO queue.

Production evidence (2026-11-16): recipients keep a sticky sender. When
summarybot-delivery was disabled, every head routed to it was released and
claimed again on each run, so nothing behind it was sent until deadline expiry.
"""
import datetime
import unittest
from unittest.mock import patch

from db import reddit_pm_delivery_db_helper as helper
from reddit_pm_senders import REDDIT_PM_SENDERS
from roundup import reddit_pm_queue as queue
from tests.test_reddit_pm_delivery_db_helper import FakeConnection, FakeCursor
from tests.test_reddit_pm_rotation import AuthSession, ProductionRotationTest, RotationStore

A, B = REDDIT_PM_SENDERS
ELAPSED = datetime.datetime(2026, 10, 1, tzinfo=datetime.timezone.utc)


def claimWithRecipient(recipientRow, enabled, locked=False):
    head = (31, 'reader', 'subject', 'body', 'daily', 'good', 'pending',
            0, 0, False, False, 1, 1, False, False, None)
    claimed = (31, 'reader', 'subject', 'body', 'daily', 'good', 'claimed',
               0, 0, 'owner', 'lease', None, B if locked else A, locked, True)
    cursor = FakeCursor(fetchoneResponses=[head, recipientRow, claimed])
    store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))
    with patch.object(store, '_pastDeadline', return_value=False), \
            patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': enabled}):
        store.claimHead()
    query, data = next((q, d) for q, d in cursor.executed
                       if q.startswith('UPDATE public.reddit_pm_delivery'))
    routingWrites = [q for q, d in cursor.executed
                     if q.startswith('UPDATE public.reddit_pm_recipient SET sender_key')]
    return query, data, routingWrites


class ClaimRoutingTest(unittest.TestCase):
    def testDisabledStickySenderRoutesUnlockedHeadToEnabledSender(self):
        query, data, routingWrites = claimWithRecipient(('reader', B, [], None, False), A)
        self.assertIn('NOT sender_locked', query.split('RETURNING')[0])
        self.assertEqual(A, data[2])
        self.assertEqual([], routingWrites)

    def testEnabledStickySenderIsKept(self):
        _, data, _ = claimWithRecipient(('reader', B, [], None, False), A + ',' + B)
        self.assertEqual(B, data[2])

    def testRecipientThatRejectedEveryEnabledSenderKeepsStickySender(self):
        _, data, _ = claimWithRecipient(('reader', B, [A], None, False), A)
        self.assertEqual(B, data[2])

    def testElapsedCooldownClearsRejectionsBeforeRouting(self):
        _, data, _ = claimWithRecipient(('reader', B, [A, B], ELAPSED, False), A)
        self.assertEqual(A, data[2])

    def testInvalidEnablementKeepsStickySenderForDispatcherToReject(self):
        _, data, _ = claimWithRecipient(('reader', B, [], None, False), 'unknown')
        self.assertEqual(B, data[2])


class WhitelistAlternateTest(unittest.TestCase):
    def reject(self, enabled):
        cursor = FakeCursor(fetchoneResponses=[
            ('claimed', 'owner', True, 'reader', A, True),
            ('reader', A, [], None, False), (None,), (31,),
        ])
        with patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': enabled}):
            result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).recordWhitelistRejection(
                31, 'owner', A, True)
        routing = next(d for q, d in cursor.executed
                       if q.startswith('UPDATE public.reddit_pm_recipient SET sender_key'))
        return result, routing

    def testDisabledAlternateFinalizesAsWhitelistInsteadOfPinningIt(self):
        result, routing = self.reject(A)
        self.assertEqual('finalizing', result['state'])
        self.assertEqual('whitelist', result['finalizationOutcome'])
        self.assertEqual(A, result['senderKey'])
        self.assertEqual((B, [A]), routing[:2])

    def testEnabledAlternateStillSwitches(self):
        result, routing = self.reject(A + ',' + B)
        self.assertEqual('claimed', result['state'])
        self.assertEqual(B, result['senderKey'])
        self.assertEqual((B, [A]), routing[:2])


class ExpireUnavailableSenderStoreTest(unittest.TestCase):
    def testExpiresOnlyTheLiveOwnedClaimAndKeepsAssociations(self):
        cursor = FakeCursor(fetchoneResponses=[(31,)])
        connection = FakeConnection([cursor])
        result = helper.RedditPmDeliveryStore(connection).expireUnavailableSender(31, 'owner')
        self.assertEqual({'id': 31, 'state': 'expired'}, result)
        updates = [(q, d) for q, d in cursor.executed if q.startswith('UPDATE')]
        self.assertEqual(1, len(updates))
        query, data = updates[0]
        self.assertIn("SET state = 'expired'", query)
        self.assertIn("state = 'claimed' AND owner_token = %s::uuid", query)
        self.assertIn('claim_expires_at > clock_timestamp()', query)
        self.assertEqual((31, 'owner'), data)
        self.assertFalse(any(q.startswith('DELETE') for q, _ in cursor.executed))
        self.assertFalse(any('reddit_pm_recipient' in q for q, _ in cursor.executed))
        connection.commit.assert_called_once_with()
        self.assertTrue(cursor.closed)

    def testLostFenceAndUnknownCommitFailClosed(self):
        for missing in (True, False):
            cursor = FakeCursor(fetchoneResponses=[None if missing else (31,)])
            connection = FakeConnection([cursor])
            if not missing:
                connection.commit.side_effect = RuntimeError('unknown commit')
            with self.assertRaises(helper.StaleDeliveryOwner if missing else RuntimeError):
                helper.RedditPmDeliveryStore(connection).expireUnavailableSender(31, 'owner')
            connection.rollback.assert_called_once_with()
            self.assertTrue(cursor.closed)


class DisabledSenderDispatchTest(unittest.TestCase):
    runDispatch = ProductionRotationTest.runDispatch

    def testDisabledSenderExpiresWithoutProviderCall(self):
        for locked in (False, True):
            with self.subTest(locked=locked):
                store = RotationStore(sender=B, locked=locked)
                result, _, _, create = self.runDispatch([store], {}, enabled=A)
                self.assertEqual('expired', result.kind)
                self.assertEqual('sender_unavailable', result.detail)
                self.assertIn(('expire_unavailable', 31, 'owner-token'), store.calls)
                self.assertEqual([], store.events)
                create.assert_not_called()

    def testDisabledHeadNoLongerBlocksTheDeliveriesBehindIt(self):
        events = []
        stuck = RotationStore(deliveryId=31, sender=B, locked=True, events=events)
        behind = RotationStore(deliveryId=32, sender=A, events=events)
        sessions = {A: AuthSession()}
        code, _, output, create = self.runDispatch(
            [stuck, behind], sessions, command=True, enabled=A, maxItems=2)
        self.assertEqual(queue.EXIT_ACCEPTED, code)
        self.assertIn(('expire_unavailable', 31, 'owner-token'), stuck.calls)
        self.assertEqual([('pin', 32, A, True)], events)
        self.assertEqual([A], [call.args[0] for call in create.call_args_list])
        self.assertIn('drain_count=2', output[0])

    def testExpiryTransitionFailureStopsTheWorker(self):
        store = RotationStore(sender=B)
        store.expireError = RuntimeError('unknown commit')
        result, _, _, create = self.runDispatch([store], {}, enabled=A)
        self.assertEqual('error', result.kind)
        self.assertEqual('transition_failed', result.detail)
        create.assert_not_called()

    def testLostOwnershipDuringExpiryIsStale(self):
        store = RotationStore(sender=B)
        store.expireError = helper.StaleDeliveryOwner('lost')
        result, _, _, _ = self.runDispatch([store], {}, enabled=A)
        self.assertEqual('stale', result.kind)


if __name__ == '__main__':
    unittest.main()
