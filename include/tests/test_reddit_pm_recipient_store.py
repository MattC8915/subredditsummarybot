"""Offline recipient routing contracts; SQL execution has its opt-in fixture."""
import unittest
from unittest.mock import patch

from db import reddit_pm_delivery_db_helper as helper
import reddit_pm_senders as senders
from tests.test_reddit_pm_delivery_db_helper import FakeConnection, FakeCursor

A, B = senders.REDDIT_PM_SENDERS


class RecipientStoreTest(unittest.TestCase):
    def testUnavailableExpiryRejectsMissingExpiredAndWrongOwnerStates(self):
        from tests.test_reddit_pm_dispatch_sender_store import IdentityMemoryConnection
        for state, owner, live in (('claimed', 'other', True), ('claimed', 'owner', False),
                                   ('retryable', None, False), ('finalizing', 'owner', True)):
            durable = dict(state=state, owner=owner, live=live, sender=A,
                           selected=B, locked=True, safe=False, attempts=2, rates=4)
            before = dict(durable)
            store = helper.RedditPmDeliveryStore(IdentityMemoryConnection(durable))
            with self.assertRaises(helper.StaleDeliveryOwner):
                store.expireUnavailableSender(31, 'owner')
            self.assertEqual(before, durable)

    def testRecipientKeyValidatesWithoutRepairAndFoldsCase(self):
        key = getattr(senders, 'redditPmRecipientKey', None)
        self.assertTrue(callable(key), 'Recipient validation must exist')
        self.assertEqual('reader-name_12', key('Reader-Name_12'))
        for value in (' reader', 'reader ', '/u/reader', 'u/reader', 'r/python',
                      'a@b', '', 'ab', 'a' * 21, 'réader', 'reader\n', None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                key(value)

    def testInitialAssignmentUsesRandomEnabledChoice(self):
        choose = getattr(senders, 'chooseRedditPmRecipientSender', None)
        self.assertTrue(callable(choose), 'Random initial assignment must exist')
        with patch.object(senders, 'random') as random:
            random.choice.return_value = B
            self.assertEqual(B, choose((A, B)))
            random.choice.assert_called_once_with((A, B))
        with self.assertRaises(ValueError):
            choose(('unknown',))

    def testRecipientCreationReadsUniquenessWinnerWithoutUpdatingIt(self):
        cursor = FakeCursor(fetchoneResponses=[None, ('reader', B, [], None, False)])
        store = helper.RedditPmDeliveryStore(FakeConnection())
        get = getattr(store, '_recipientWithCursor', None)
        self.assertTrue(callable(get), 'Durable recipient lookup must exist')
        with patch.object(helper, 'chooseRedditPmRecipientSender', return_value=A):
            result = get(cursor, 'Reader')
        self.assertEqual(B, result['senderKey'])
        insert = next((q, d) for q, d in cursor.executed if q.startswith('INSERT'))
        self.assertIn('ON CONFLICT (recipient_key) DO NOTHING', insert[0])
        self.assertEqual(('reader', A), insert[1])
        self.assertFalse(any(q.startswith('UPDATE') for q, d in cursor.executed))
        self.assertIn('FOR UPDATE', cursor.executed[-1][0])

    @patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': A + ',' + B})
    def testWhitelistAtomicallySelectsAlternateAndKeepsLockedDelivery(self):
        store = helper.RedditPmDeliveryStore(FakeConnection())
        transition = getattr(store, 'recordWhitelistRejection', None)
        self.assertTrue(callable(transition), 'Whitelist transaction must exist')
        cursor = FakeCursor(fetchoneResponses=[
            ('claimed', 'owner', True, 'Reader', A, True),
            ('reader', A, [], None, False),
            (None,), (31,),
        ])
        connection = FakeConnection([cursor])
        store = helper.RedditPmDeliveryStore(connection)
        result = store.recordWhitelistRejection(31, 'owner', A, True)
        self.assertEqual({'senderKey': B, 'state': 'claimed', 'fallbackSafe': True,
                          'finalizationOutcome': None, 'cooldownUntil': None}, result)
        updates = [(q, d) for q, d in cursor.executed if q.startswith('UPDATE')]
        self.assertEqual(2, len(updates))
        self.assertIn('public.reddit_pm_recipient', updates[0][0])
        self.assertIn('fallback_safe', updates[1][0])
        self.assertNotIn('sender_locked = FALSE', updates[1][0])
        self.assertFalse(any('roundup' in q for q, d in updates))
        connection.commit.assert_called_once_with()

    def testBothRejectionsSetCooldownOnceAndFinalizeInSameCommit(self):
        transition = getattr(helper.RedditPmDeliveryStore, 'recordWhitelistRejection', None)
        self.assertTrue(callable(transition), 'Whitelist transaction must exist')
        cursor = FakeCursor(fetchoneResponses=[
            ('claimed', 'owner', True, 'reader', B, True),
            ('reader', B, [A], None, False), ('cooldown',), (31,),
        ])
        connection = FakeConnection([cursor])
        result = helper.RedditPmDeliveryStore(connection).recordWhitelistRejection(31, 'owner', B, True)
        self.assertEqual('finalizing', result['state'])
        self.assertEqual('whitelist', result['finalizationOutcome'])
        self.assertEqual(B, result['senderKey'])
        self.assertEqual('cooldown', result['cooldownUntil'])
        query = next(q for q, d in cursor.executed if q.startswith('UPDATE public.reddit_pm_recipient'))
        self.assertIn('COALESCE(cooldown_until', query)
        self.assertIn("INTERVAL '336 hours'", query)
        connection.commit.assert_called_once_with()

    def testPriorUncertaintyStillRecordsRejectionWithoutSameMessageSwitch(self):
        self.assertTrue(callable(getattr(helper.RedditPmDeliveryStore, 'recordWhitelistRejection', None)))
        cursor = FakeCursor(fetchoneResponses=[
            ('claimed', 'owner', True, 'reader', A, True),
            ('reader', A, [], None, False), (None,), (31,),
        ])
        result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).recordWhitelistRejection(31, 'owner', A, False)
        self.assertEqual(A, result['senderKey'])
        self.assertFalse(result['fallbackSafe'])
        self.assertEqual('whitelist', result['finalizationOutcome'])
        data = next(d for q, d in cursor.executed if q.startswith('UPDATE public.reddit_pm_recipient'))
        self.assertEqual(B, data[0])

    def testOldSenderRejectionDoesNotOverwriteCurrentChoice(self):
        self.assertTrue(callable(getattr(helper.RedditPmDeliveryStore, 'recordWhitelistRejection', None)))
        cursor = FakeCursor(fetchoneResponses=[
            ('claimed', 'owner', True, 'reader', A, True),
            ('reader', B, [], None, False), (None,), (31,),
        ])
        helper.RedditPmDeliveryStore(FakeConnection([cursor])).recordWhitelistRejection(31, 'owner', A, True)
        data = next(d for q, d in cursor.executed if q.startswith('UPDATE public.reddit_pm_recipient'))
        self.assertEqual(B, data[0])

    def testStaleWhitelistOwnerCannotRecordRecipientKnowledge(self):
        self.assertTrue(callable(getattr(helper.RedditPmDeliveryStore, 'recordWhitelistRejection', None)))
        for owner, live in [('other', True), ('owner', False)]:
            cursor = FakeCursor(fetchoneResponses=[('claimed', owner, live, 'reader', A, True)])
            connection = FakeConnection([cursor])
            with self.assertRaises(helper.StaleDeliveryOwner):
                helper.RedditPmDeliveryStore(connection).recordWhitelistRejection(31, 'owner', A, True)
            self.assertFalse(any('reddit_pm_recipient' in q for q, d in cursor.executed))
            connection.rollback.assert_called_once_with()

    def testComposeGateCommitsUnsafeAndReturnsPreviousSafety(self):
        import datetime
        cursor = FakeCursor(fetchoneResponses=[
            ('claimed', 'owner', True, 1, A, False, True),
            ([datetime.date(2026, 10, 9)], datetime.datetime(2026, 10, 9, tzinfo=datetime.timezone.utc)),
            (31,),
        ])
        result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).pinSenderForCompose(31, 'owner', A)
        self.assertEqual({'fallbackSafe': True}, result)
        query = next(q for q, d in cursor.executed if q.startswith('UPDATE'))
        self.assertIn('fallback_safe = FALSE', query)

    def testEnqueueUsesStickyChoiceAndExplicitSafeFlag(self):
        cursor = FakeCursor(fetchallResponses=[[(7, None)], []],
                            fetchoneResponses=[('reader', B, [], None, False), (31, 'pending')])
        result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).enqueueDelivery(
            'Reader', 'subject', 'body', 'daily', 'good', [7])
        self.assertEqual(B, result['senderKey'])
        query, data = next((q, d) for q, d in cursor.executed
                           if q.startswith('INSERT INTO public.reddit_pm_delivery '))
        self.assertIn('fallback_safe', query)
        self.assertIn('FALSE, TRUE', query)
        self.assertEqual('Reader', data[0])

    def testEnqueueCooldownSuppressesWithoutQueueOrSentMarker(self):
        cursor = FakeCursor(fetchallResponses=[[(7, None)], [], [(7,)]],
                            fetchoneResponses=[('reader', B, [A, B], 'later', True)])
        result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).enqueueDelivery(
            'reader', 'subject', 'body', 'daily', 'good', [7])
        self.assertEqual('recipient_cooldown', result['kind'])
        self.assertIsNone(result['id'])
        self.assertFalse(any(q.startswith('INSERT') for q, d in cursor.executed))
        self.assertTrue(any('SET status' in q for q, d in cursor.executed))

    def testCooldownHeadBecomesFinalizeOnlyBeforeFutureRetry(self):
        head = (31, 'reader', 'subject', 'body', 'daily', 'good', 'retryable',
                1, 0, False, True, 1, 1, False, False, None)
        claimed = (31, 'reader', 'subject', 'body', 'daily', 'good', 'finalizing',
                   1, 0, 'owner', 'lease', 'recipient_cooldown', A, True, False)
        cursor = FakeCursor(fetchoneResponses=[head, ('reader', B, [A, B], 'later', True), claimed])
        store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))
        with patch.object(store, '_pastDeadline', return_value=False):
            result = store.claimHead()
        self.assertIsNotNone(result)
        self.assertTrue(result['finalizeOnly'])
        self.assertEqual('recipient_cooldown', result['finalizationOutcome'])
        self.assertIsNone(result['payload'])

    def testCooldownExpiryClearsOnceInDispatcherRetainingChoice(self):
        head = (31, 'reader', 'subject', 'body', 'daily', 'good', 'pending',
                0, 0, False, False, 1, 1, False, False, None)
        claimed = (31, 'reader', 'subject', 'body', 'daily', 'good', 'claimed',
                   0, 0, 'owner', 'lease', None, B, False, True)
        for expired in (True, False):
            cursor = FakeCursor(fetchoneResponses=[head,
                ('reader', B, [A, B] if expired else [], 'elapsed' if expired else None, False), claimed])
            store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))
            with patch.object(store, '_pastDeadline', return_value=False):
                result = store.claimHead()
            self.assertEqual(B, result['senderKey'])
            resets = [q for q, d in cursor.executed if q.startswith('UPDATE public.reddit_pm_recipient')]
            self.assertEqual(int(expired), len(resets))
            if expired:
                self.assertIn("rejected_senders = '{}'", resets[0])
                self.assertIn('cooldown_until = NULL', resets[0])
                self.assertNotIn('sender_key =', resets[0])

    def testCooldownFinalizationHasNoSentMarkerAndUsesExistingLocks(self):
        cursor = FakeCursor(fetchallResponses=[[(7,)], [(7, None)], [(7,)], [(7,)]],
            fetchoneResponses=[(31, 'reader', 'subject', 'good', 1, 'finalizing',
                                'owner', True, 'recipient_cooldown'), (31, 10)])
        store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))
        self.assertIn('recipient_cooldown', helper.FINALIZATION_OUTCOMES)
        result = store.finalizeDelivery(31, 'owner', 'recipient_cooldown', 1)
        self.assertEqual('whitelist', result['status'])
        self.assertIsNone(result['markerSubject'])
        self.assertFalse(any('sent_messages' in q for q, d in cursor.executed))
        locks = [q for q, d in cursor.executed if 'FOR UPDATE' in q]
        self.assertIn('FROM public.roundup', locks[0])
        self.assertIn('FROM public.reddit_pm_delivery WHERE', locks[1])

    def testScheduledCooldownPrecedesEmptyAndLongBodyAndKeepsWebsiteRoundup(self):
        from unittest.mock import Mock
        for body in (None, 'x' * 10001, 'body'):
            cursor = FakeCursor(fetchoneResponses=[(42, True), None, (None,),
                        ('reader', B, [A, B], 'later', True)], fetchallResponses=[[(42,)]])
            store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))
            factory = Mock(return_value=body)
            result = store.persistScheduledRoundup(
                Mock(config_id=17, username='reader', subreddit='python', frequency=Mock(value='daily')),
                {}, {}, 'reader', 'subject', factory, 'daily', 'good')
            self.assertEqual('recipient_cooldown', result['kind'])
            self.assertIsNone(result['deliveryId'])
            factory.assert_not_called()
            self.assertFalse(any('sent_messages' in q or q.startswith('INSERT INTO public.reddit_pm_delivery ')
                                 for q, d in cursor.executed))

    def testLongCooldownPrecedesIncompleteCensus(self):
        import datetime
        cursor = FakeCursor(fetchallResponses=[[(17,), (18,)], [(7, 'python', 'daily', None)],
                            [(7,)], [(7, 'python', 'daily', None, False)], [(7,)]],
                            fetchoneResponses=[('reader', B, [A, B], 'later', True)])
        result = helper.RedditPmDeliveryStore(FakeConnection([cursor]))._enqueueReadyLongRoundupBatch(
            'reader', datetime.date(2026, 10, 9))
        self.assertEqual('recipient_cooldown', result)
        self.assertTrue(any('SET status' in q for q, d in cursor.executed))
        self.assertFalse(any('sent_messages' in q for q, d in cursor.executed))

    def testFinalizedScheduledReplayDoesNotRewriteStatuses(self):
        from unittest.mock import Mock
        for status in ('whitelist', 'good'):
            cursor = FakeCursor(fetchoneResponses=[(42, False), None, (status,)])
            result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).persistScheduledRoundup(
                Mock(config_id=17, username='reader', subreddit='python', frequency=Mock(value='daily')),
                {}, {}, 'reader', 'subject', lambda _: None, 'daily', 'good')
            self.assertEqual('already_finalized', result['kind'])
            self.assertEqual(status, result['roundupStatus'])
            self.assertFalse(any('SET status' in q or 'sent_messages' in q for q, d in cursor.executed))

    def testReconciliationCooldownBypassesReadinessButUsesSharedTransaction(self):
        import datetime
        day = datetime.date(2026, 10, 9)
        row = (7, 'reader', 'python', 'daily', None, None, None,
               17, 'reader', 'python', 'daily', 12, 'daily', True, False, False)
        for action in ('preview', 'execute'):
            census = FakeCursor(fetchallResponses=[[row]])
            counts = FakeCursor(fetchoneResponses=[(2, True)])
            group = FakeCursor(fetchallResponses=[[(7, None)], [], [(7,)]],
                fetchoneResponses=[('reader', B, [A, B], 'later', True)])
            connection = FakeConnection([census, counts, group])
            result = helper.RedditPmDeliveryStore(connection).reconcileLongRoundupCutover(
                action, day, 'daily', 1, [], 12)
            self.assertEqual(0, result['ambiguous'])
            self.assertEqual(1, result['created_candidates'])
            if action == 'execute':
                self.assertEqual(1, result['recipient_cooldown'])
                self.assertEqual(0, result['created'])
                self.assertFalse(any(q.startswith('INSERT') for q, d in group.executed))

    def testReconciliationExpiryRaceCannotEnqueueAnIncompleteBatch(self):
        import datetime
        row = (7, 'reader', 'python', 'daily', None, None, None,
               17, 'reader', 'python', 'daily', 12, 'daily', True, False, False)
        census = FakeCursor(fetchallResponses=[[row]])
        counts = FakeCursor(fetchoneResponses=[(2, True)])
        group = FakeCursor(fetchallResponses=[[(7, None)], []],
            fetchoneResponses=[('reader', B, [A, B], 'elapsed', False), (31, 'pending')])
        result = helper.RedditPmDeliveryStore(FakeConnection([census, counts, group])).reconcileLongRoundupCutover(
            'execute', datetime.date(2026, 10, 9), 'daily', 1, [], 12)
        self.assertEqual(0, result['created'])
        self.assertEqual(1, result['failed'])
        self.assertFalse(any(q.startswith('INSERT INTO public.reddit_pm_delivery ') for q, d in group.executed))

    def testExistingAssignmentIgnoresEnablementAndNeverRebalances(self):
        cursor = FakeCursor(fetchoneResponses=[('reader', B, [A], None, False)])
        with patch.object(helper, 'getEnabledRedditPmSenders', side_effect=AssertionError('must reuse')):
            result = helper.RedditPmDeliveryStore(FakeConnection())._recipientWithCursor(cursor, 'READER')
        self.assertEqual(B, result['senderKey'])
        self.assertEqual([A], result['rejectedSenders'])
        self.assertFalse(any(q.startswith(('INSERT', 'UPDATE')) for q, d in cursor.executed))

    def testWhitelistCommitUncertaintyNeverReturnsAnAlternate(self):
        cursor = FakeCursor(fetchoneResponses=[
            ('claimed', 'owner', True, 'reader', A, True),
            ('reader', A, [], None, False), (None,), (31,),
        ])
        connection = FakeConnection([cursor])
        connection.commit.side_effect = RuntimeError('unknown commit')
        with self.assertRaisesRegex(RuntimeError, 'unknown commit'):
            helper.RedditPmDeliveryStore(connection).recordWhitelistRejection(31, 'owner', A, True)
        connection.rollback.assert_called_once_with()
        self.assertTrue(cursor.closed)

    def testLosingWhitelistUpdateFenceRollsBackRecipientChange(self):
        cursor = FakeCursor(fetchoneResponses=[
            ('claimed', 'owner', True, 'reader', A, True),
            ('reader', A, [], None, False), (None,), None,
        ])
        connection = FakeConnection([cursor])
        with self.assertRaises(helper.StaleDeliveryOwner):
            helper.RedditPmDeliveryStore(connection).recordWhitelistRejection(31, 'owner', A, True)
        connection.commit.assert_not_called()
        connection.rollback.assert_called_once_with()

    def testLiveOwnershipAndAcceptedRecoveryPrecedeCooldownLookup(self):
        head = (31, 'reader', 'subject', 'body', 'daily', 'good', 'claimed',
                0, 0, True, False, 1, 1, False, False, None)
        cursor = FakeCursor(fetchoneResponses=[head])
        self.assertIsNone(helper.RedditPmDeliveryStore(FakeConnection([cursor])).claimHead())
        self.assertFalse(any('reddit_pm_recipient' in q for q, d in cursor.executed))
        final = list(head)
        final[6], final[9], final[15] = 'finalizing', False, 'accepted'
        claimed = (31, 'reader', 'subject', 'body', 'daily', 'good', 'finalizing',
                   0, 0, 'owner', 'lease', 'accepted', A, True, False)
        cursor = FakeCursor(fetchoneResponses=[tuple(final), claimed])
        result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).claimHead()
        self.assertEqual('accepted', result['finalizationOutcome'])
        self.assertFalse(any('reddit_pm_recipient' in q for q, d in cursor.executed))

    @patch.dict('os.environ', {'REDDIT_PM_ENABLED_SENDERS': A + ',' + B})
    def testCleanResponseAfterDeadlinePersistsButNextComposeExpires(self):
        import datetime
        response = FakeCursor(fetchoneResponses=[
            ('claimed', 'owner', True, 'reader', A, True),
            ('reader', A, [], None, False), (None,), (31,),
        ])
        day = datetime.date(2026, 10, 9)
        gate = FakeCursor(fetchoneResponses=[('claimed', 'owner', True, 1, B, True, True),
                                             ([day], helper.roundupSendDeadline(day)), (31,)])
        connection = FakeConnection([response, gate])
        store = helper.RedditPmDeliveryStore(connection)
        self.assertEqual(B, store.recordWhitelistRejection(31, 'owner', A, True)['senderKey'])
        self.assertIs(False, store.pinSenderForCompose(31, 'owner', B))
        self.assertFalse(any('array_agg' in q for q, d in response.executed))
        self.assertTrue(any("SET state = 'expired'" in q for q, d in gate.executed))
        self.assertEqual(2, connection.commit.call_count)

    def testTransientAndAcceptedPathsNeverWriteRecipientRouting(self):
        failed = FakeCursor(fetchoneResponses=[(31, 'retryable', 1, 0)])
        helper.RedditPmDeliveryStore(FakeConnection([failed])).recordFailure(31, 'owner', 'transient')
        accepted = FakeCursor(fetchallResponses=[[(7,)], [(7, None)], [(7,)], [(7,)]],
            fetchoneResponses=[(31, 'reader', 'subject', 'good', 1, 'finalizing', 'owner', True, 'accepted'), (31, 1)])
        helper.RedditPmDeliveryStore(FakeConnection([accepted])).finalizeDelivery(31, 'owner', 'accepted', 1)
        for cursor in (failed, accepted):
            self.assertFalse(any('reddit_pm_recipient' in q for q, d in cursor.executed))

    def testMalformedLegacyHeadFinalizesWithoutBlockingFifoOrRepairingDestination(self):
        head = (31, '/u/reader', 'subject', 'body', 'daily', 'good', 'pending',
                0, 0, False, True, 1, 1, False, False, None)
        claimed = (31, '/u/reader', 'subject', 'body', 'daily', 'good', 'finalizing',
                   0, 0, 'owner', 'lease', 'invalid_user', A, True, False)
        cursor = FakeCursor(fetchoneResponses=[head, claimed])
        store = helper.RedditPmDeliveryStore(FakeConnection([cursor]))
        with patch.object(store, '_pastDeadline', return_value=False):
            try:
                result = store.claimHead()
            except ValueError:
                self.fail('Legacy malformed destination must finalize instead of blocking FIFO')
        self.assertTrue(result['finalizeOnly'])
        self.assertEqual('invalid_user', result['finalizationOutcome'])
        self.assertFalse(any('reddit_pm_recipient' in q for q, d in cursor.executed))

    def testConfirmedNoSendCannotErasePriorUncertainty(self):
        method = getattr(helper.RedditPmDeliveryStore, 'recordNoSend', None)
        self.assertTrue(callable(method), 'Clean no-send persistence must exist')
        for safe in (False, True):
            cursor = FakeCursor(fetchoneResponses=[(31,)])
            result = helper.RedditPmDeliveryStore(FakeConnection([cursor])).recordNoSend(31, 'owner', A, safe)
            self.assertEqual(safe, result)
            query, data = next((q, d) for q, d in cursor.executed if q.startswith('UPDATE'))
            self.assertEqual(safe, data[0])
            self.assertIn('claim_expires_at > clock_timestamp()', query)
            self.assertNotIn('deadline', query)
