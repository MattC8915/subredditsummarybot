"""Offline migration text contracts, not a PostgreSQL execution receipt."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / 'sql/2026-10-09-reddit-pm-recipient-routing.sql'


class RecipientMigrationTest(unittest.TestCase):
    def testMigrationHasConservativeOneTimeBackfillAndNarrowSwitch(self):
        self.assertTrue(MIGRATION.exists(), 'Recipient migration must exist')
        sql = MIGRATION.read_text()
        self.assertIn('CREATE TABLE IF NOT EXISTS public.reddit_pm_recipient', sql)
        self.assertIn('PRIMARY KEY (recipient_key)', sql)
        self.assertIn("recipient_key COLLATE \"C\" ~ '^[a-z0-9_-]{3,20}$'", sql)
        self.assertIn('fallback_safe BOOLEAN NOT NULL DEFAULT FALSE', sql)
        self.assertIn("IF NOT EXISTS", sql)
        self.assertIn('WHERE sender_locked = FALSE', sql)
        self.assertIn('summarybot.whitelist_delivery', sql)
        self.assertIn('OLD.claim_expires_at > clock_timestamp()', sql)
        self.assertIn('NEW.fallback_safe', sql)
        self.assertIn('OLD.sender_key = ANY(rejected_senders)', sql)
        self.assertIn('NOT (NEW.sender_key = ANY(rejected_senders))', sql)
        self.assertIn('OLD.sender_locked AND NOT NEW.sender_locked', sql)
        self.assertIn("'recipient_cooldown'", sql)
        self.assertIn('REVOKE ALL ON public.reddit_pm_recipient FROM PUBLIC', sql)
        self.assertIn('GRANT SELECT, INSERT, UPDATE ON public.reddit_pm_recipient TO summarybot_worker', sql)
