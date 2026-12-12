import datetime
import importlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock
from tests.test_remove_old import FakeClient, FakeCursorStore, FakeOpenSearchGateway, FakeProtectionStore, candidate


class TimestampPaginationTest(unittest.TestCase):
    def setUp(self):
        self.module = importlib.import_module('top_level_commands.remove_old')
        self.now = datetime.datetime(2026, 10, 9, tzinfo=datetime.timezone.utc)
        self.cutoff = self.now - datetime.timedelta(days=30)

    def testDeletePreflightNeedsNoSortableId(self):
        client = FakeClient()
        client.indices.get_mapping = lambda index: {index: {'mappings': {'properties': {
            'created_date': {'type': 'date'}, 'subreddit': {'type': 'keyword'}}}}}
        result = self.module.OpenSearchCleanupGateway(client).preflight('delete', self.cutoff)
        self.assertEqual('timestamp-only-best-effort', result['indices']['posts2']['mapping']['pagination'])

    def testStrictTimestampAcrossBatchesAndFreshPit(self):
        def hit(name, timestamp):
            return {'_id': name, '_seq_no': 1, '_primary_term': 1, 'sort': [timestamp]}
        client = FakeClient(
            transportResponses=[{'pit_id': 'fresh'}, {'pits': [{'successful': True}]}],
            searchResponses=[{'hits': {'hits': [hit('a', 200), hit('b', 200)]}},
                             {'hits': {'hits': [hit('c', 300)]}}])
        gateway = self.module.OpenSearchCleanupGateway(client)
        gateway.sortFields['comments2'] = 'created_date'
        batches = list(gateway.iterateCandidateBatches(
            'comments2', self.cutoff, 2, 10, time.monotonic() + 30, startAfter=[100]))
        self.assertEqual([['a', 'b'], ['c']], [[c['_id'] for c in b] for b in batches])
        self.assertEqual([100, 200], [b['query']['range']['created_date']['gt'] for b in client.searchBodies])
        for body in client.searchBodies:
            self.assertNotIn('search_after', body)
            self.assertEqual([{'created_date': {'order': 'asc'}}], body['sort'])
            self.assertEqual(self.cutoff.isoformat(), body['query']['range']['created_date']['lte'])

    def testTimestampCursorRoundTripsAndLegacyCursorResets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cursor.json'
            store = self.module.CleanupCursorStore(str(path))
            store.save('posts2', [123])
            self.assertEqual([123], self.module.CleanupCursorStore(str(path)).get('posts2'))
            path.write_text(json.dumps({'posts2': [123, 'legacy-id']}))
            self.assertIsNone(self.module.CleanupCursorStore(str(path)).get('posts2'))

    def testSuccessfulBoundedBatchSavesOnlyTimestamp(self):
        gateway = FakeOpenSearchGateway({'posts2': [candidate('a'), candidate('b')]})
        cursor = FakeCursorStore()
        summary = self.module.runCleanup('delete', gateway, FakeProtectionStore(), now=self.now,
            batchSize=1, maxCandidates=1, maxSeconds=30, sampleHashKey=b'k'*32, cursorStore=cursor)
        self.assertEqual('partialProgress', summary['status'])
        self.assertEqual([('posts2', ['2026-07-01T00:00:00'])], cursor.saved)

    def testFailedOrChangedBatchDoesNotAdvance(self):
        for outcome in ('failed', 'changedDeferred'):
            gateway = FakeOpenSearchGateway({'posts2': [candidate('a')]}, {'posts2': [{'outcome': outcome}]})
            cursor = FakeCursorStore({'posts2': [100]})
            self.module.runCleanup('delete', gateway, FakeProtectionStore(), now=self.now,
                sampleHashKey=b'k'*32, cursorStore=cursor)
            self.assertEqual([], cursor.saved)
            self.assertEqual([100], cursor.get('posts2'))

    def testExhaustedScanResetsCursor(self):
        cursor = FakeCursorStore({'posts2': [100]})
        self.module.runCleanup('delete', FakeOpenSearchGateway(), FakeProtectionStore(), now=self.now,
            sampleHashKey=b'k'*32, cursorStore=cursor)
        self.assertIsNone(cursor.get('posts2'))
