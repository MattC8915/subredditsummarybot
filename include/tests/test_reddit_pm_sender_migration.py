"""Static migration checks; PostgreSQL execution requires separate authorization."""
import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "sql/2026-10-05-reddit-pm-sender.sql"


class DispatchSenderMigrationContractTest(unittest.TestCase):
    def testConservativeDefaultAndIrreversiblePinReplaceImmutableGuard(self):
        migration = ROOT / "sql/2026-10-08-reddit-pm-dispatch-sender.sql"
        self.assertTrue(migration.exists(), "dispatch sender migration is required")
        sql = migration.read_text()
        for contract in (
                "BEGIN;", "COMMIT;", "SET LOCAL lock_timeout", "SET LOCAL statement_timeout",
                "ADD COLUMN IF NOT EXISTS sender_locked BOOLEAN NOT NULL DEFAULT TRUE",
                "atttypid = 'boolean'::regtype", "ALTER COLUMN sender_locked SET DEFAULT TRUE",
                "ALTER COLUMN sender_locked SET NOT NULL",
                "CHECK (sender_key IN ('subredditsummarybot', 'summarybot-delivery'))",
                "CREATE OR REPLACE FUNCTION public.reddit_pm_delivery_immutable_sender()",
                "OLD.sender_locked AND NEW.sender_key IS DISTINCT FROM OLD.sender_key",
                "OLD.sender_locked AND NOT NEW.sender_locked",
                "DROP TRIGGER IF EXISTS reddit_pm_delivery_immutable_sender",
                "BEFORE UPDATE ON public.reddit_pm_delivery", "RAISE EXCEPTION", "RETURN NEW"):
            self.assertIn(contract, sql)
        self.assertNotIn("UPDATE public.reddit_pm_delivery", sql)
        self.assertNotIn("DELETE FROM", sql)
        self.assertNotIn("CREATE INDEX", sql)
        self.assertNotIn("SKIP LOCKED", sql)

    @unittest.skipUnless((ROOT / "db_schema.txt").exists(), "Full schema snapshot is supplied by the parent export")
    def testSchemaSnapshotDocumentsCurrentSenderFence(self):
        schema = (ROOT / "db_schema.txt").read_text()
        self.assertIn("sender_locked BOOLEAN NOT NULL DEFAULT TRUE", schema)
        self.assertIn("2026-10-08-reddit-pm-dispatch-sender.sql", schema)



class SenderMigrationContractTest(unittest.TestCase):
    def testIntegrationFixtureUsesCurrentDatesAndOrderedMigrations(self):
        source = (ROOT / "include/tests/integration/test_reddit_pm_delivery_postgres.py").read_text()
        self.assertIn("2026-10-04-reddit-pm-send-deadline.sql", source)
        self.assertIn("2026-10-05-reddit-pm-sender.sql", source)
        self.assertIn("2026-10-08-reddit-pm-dispatch-sender.sql", source)
        tree = ast.parse(source)
        fixture = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                       and node.name == "RedditPmDeliveryPostgresTest")
        setUp = next(node for node in fixture.body if isinstance(node, ast.FunctionDef)
                     and node.name == "setUp")
        migrationCalls = []
        for node in sorted(ast.walk(setUp), key=lambda node: getattr(node, "lineno", 0)):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "cursor" and node.func.attr == "execute"
                    and len(node.args) == 1 and isinstance(node.args[0], ast.Attribute)
                    and isinstance(node.args[0].value, ast.Name)
                    and node.args[0].value.id == "self"):
                migrationCalls.append(node.args[0].attr)
        self.assertEqual([
            "migrationSql", "deadlineMigrationSql", "senderMigrationSql",
            "senderMigrationSql", "dispatchSenderMigrationSql", "dispatchSenderMigrationSql",
            "recipientMigrationSql", "recipientMigrationSql",
        ], migrationCalls)
        self.assertIn("INSERT INTO public.roundup(date, status)", source)
        self.assertIn("self.deliveryDate", source)
        self.assertNotIn("datetime.date(2026, 9, 23)", source)
        self.assertIn('self._testMethodName.startswith("testMigration")', source)

    def testMigrationIsAdditiveIdempotentAndEnforcesImmutableAllowlist(self):
        self.assertTrue(MIGRATION.exists(), "sender migration is required")
        sql = MIGRATION.read_text()
        for contract in (
                "BEGIN;", "COMMIT;", "SET LOCAL lock_timeout", "SET LOCAL statement_timeout",
                "ADD COLUMN IF NOT EXISTS sender_key TEXT NOT NULL DEFAULT 'subredditsummarybot'",
                "CHECK (sender_key IN ('subredditsummarybot', 'summarybot-delivery'))",
                "CREATE OR REPLACE FUNCTION", "DROP TRIGGER IF EXISTS",
                "BEFORE UPDATE ON public.reddit_pm_delivery",
                "NEW.sender_key IS DISTINCT FROM OLD.sender_key", "RAISE EXCEPTION", "RETURN NEW"):
            self.assertIn(contract, sql)
        self.assertNotIn("UPDATE public.reddit_pm_delivery SET sender_key", sql)
        self.assertNotIn("CREATE INDEX", sql)
        self.assertNotIn("SKIP LOCKED", sql)
