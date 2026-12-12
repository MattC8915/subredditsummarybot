import datetime
import importlib
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from tests.test_remove_old import FakeClient, FakeCursorStore, FakeOpenSearchGateway, FakeProtectionStore
from tests.test_roundup_cleanup_db_helper import FakeConnection, FakeCursor


class SimplifiedActivationTest(unittest.TestCase):
    def setUp(self):
        self.cleanup = importlib.import_module('top_level_commands.remove_old')
        self.db = importlib.import_module('db.roundup_cleanup_db_helper')

    def test_delete_main_uses_existing_environment_without_attestation_or_target_file(self):
        gateway = FakeOpenSearchGateway()
        protection = FakeProtectionStore()
        output = []
        env = {'SUMMARYBOT_REMOVEOLD_MODE': 'delete', 'GIT_COMMIT': 'a' * 40,
               'SUMMARYBOT_CLEANUP_SAMPLE_HASH_KEY': 'k' * 32}
        with patch.object(self.cleanup, 'createOpenSearchGateway', return_value=gateway), \
                patch.object(self.db, 'createProtectionStore', return_value=protection), \
                patch.object(self.cleanup, 'CleanupCursorStore', return_value=FakeCursorStore()), \
                patch('builtins.open', side_effect=AssertionError('No target file may be opened')):
            status = self.cleanup.main(env=env, output=output.append)
        self.assertEqual(0, status, output)
        self.assertNotIn('writerRevision', json.loads(output[-1]))

    def test_delete_factory_uses_existing_os_credentials_and_verified_tls(self):
        with tempfile.NamedTemporaryFile() as cert:
            env = {'OS_HOST': 'search.example.com', 'OS_PORT': '443', 'OS_USER': 'summarybot_worker',
                   'OS_PASSWORD': 'test-only', 'SUMMARYBOT_CLEANUP_OS_CA_CERT': cert.name}
            with patch('opensearchpy.OpenSearch') as constructor:
                self.cleanup.createOpenSearchGateway('delete', env)
            args = constructor.call_args.kwargs
            self.assertEqual(('summarybot_worker', 'test-only'), args['http_auth'])
            self.assertTrue(args['verify_certs'])
            self.assertEqual('search.example.com', args['ssl_assert_hostname'])

    def test_delete_preflight_needs_no_pinned_cluster_uuid(self):
        gateway = self.cleanup.OpenSearchCleanupGateway(FakeClient())
        result = gateway.preflight('delete', datetime.datetime.now(datetime.timezone.utc))
        self.assertEqual('cluster-uuid', result['clusterUuid'])

    def test_pg_factory_accepts_existing_admin_credentials_with_verified_tls(self):
        with tempfile.NamedTemporaryFile() as cert:
            env = {'RRDB_HOST': 'postgres.example.com', 'RRDB_PORT': '5432',
                   'RRDB_NAME': 'defaultPool', 'RRDB_USER': 'admin', 'RRDB_PASSWORD': 'test-only',
                   'SUMMARYBOT_CLEANUP_PG_SSLROOTCERT': cert.name}
            with patch('psycopg2.connect') as connect:
                self.db.createPostgresConnection(env)
            self.assertEqual('verify-full', connect.call_args.kwargs['sslmode'])
            self.assertEqual('admin', connect.call_args.kwargs['user'])

    def test_protection_store_factory_does_not_require_restricted_role(self):
        with patch.object(self.db, 'createPostgresConnection', return_value=Mock()):
            store = self.db.createProtectionStore({})
        self.assertFalse(store.requireRestrictedRole)
        self.assertIsNone(store.expectedDatabase)

    def test_existing_superuser_still_uses_single_run_lock_and_read_only_transaction(self):
        cursor = FakeCursor(fetchOnes=[(True, True, True, True, True, 'defaultdb'), (True,)])
        store = self.db.RoundupProtectionStore(FakeConnection([cursor]), Mock(),
                                               requireRestrictedRole=False)
        self.assertTrue(store.acquireRunLock())
        self.assertTrue(any('pg_try_advisory_xact_lock' in query for query, _ in cursor.executed))

    def test_reference_check_does_not_coordinate_with_writers(self):
        cursor = FakeCursor(fetchAll=[('protected',)])
        store = self.db.RoundupProtectionStore(Mock(), FakeConnection([cursor]))
        seen = []
        store.runProtectedBatch('post_id', ['protected', 'eligible'], seen.append)
        self.assertEqual([{'protected'}], seen)
        self.assertFalse(any('pg_advisory_xact_lock(' in query for query, _ in cursor.executed))
        self.assertTrue(any('READ ONLY' in query for query, _ in cursor.executed))


if __name__ == '__main__':
    unittest.main()
