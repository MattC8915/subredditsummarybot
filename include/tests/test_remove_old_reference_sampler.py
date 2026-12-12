import datetime
import importlib
import sqlite3
import unittest
from unittest.mock import Mock


class SqliteSampleCursor:
    """Execute the portable SELECT against isolated in-memory fixtures, not PostgreSQL."""
    def __init__(self, connection):
        self.cursor = connection.cursor()
    def execute(self, query, values):
        if 'set_config' not in query:
            self.cursor.execute(query.replace('%s', '?'), values)
    def fetchone(self):
        return self.cursor.fetchone()
    def fetchall(self):
        return self.cursor.fetchall()


class ReferenceSamplerTest(unittest.TestCase):
    def test_samples_latest_unique_ids_at_anchor_not_oldest_duplicate_rows(self):
        helper = importlib.import_module('db.roundup_cleanup_db_helper')
        with sqlite3.connect(':memory:') as db:
            db.executescript('''
                CREATE TABLE roundup(id integer, date text);
                CREATE TABLE roundup_posts(roundup_id integer, comment_id text, post_id text);
                INSERT INTO roundup VALUES (10,'2026-01-01'),(20,'2026-07-01'),
                    (21,'2026-08-01'),(30,'2026-07-02');
                INSERT INTO roundup_posts VALUES
                    (10,'missing-oldest',NULL),(20,'first',NULL),(20,'first',NULL),
                    (20,'first',NULL),(21,'outside-date-range',NULL),(30,'second',NULL);
            ''')
            store = helper.RoundupProtectionStore(Mock(), Mock())
            store.runCursor = SqliteSampleCursor(db)
            result = store.getReferenceSampleIds('comment_id', None, '2026-07-02', 2)
        self.assertEqual(['second', 'first'], result)

    def test_recent_reference_anchor_is_retention_cutoff_not_today(self):
        cleanup = importlib.import_module('top_level_commands.remove_old')
        cutoff = datetime.datetime(2026, 9, 9, tzinfo=datetime.timezone.utc)
        strata = cleanup.getAgeStrata(cutoff, cutoff + datetime.timedelta(days=30))
        self.assertEqual(cutoff.date(), strata[-1]['roundupUpper'])
