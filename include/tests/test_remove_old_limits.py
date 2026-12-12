"""Offline regression coverage for explicitly bounded production cleanup limits."""
import unittest

from top_level_commands import remove_old


class CleanupLimitsTest(unittest.TestCase):
    def test_exact_production_settings_are_accepted(self):
        self.assertEqual(remove_old.getSettings({
            'SUMMARYBOT_REMOVEOLD_BATCH_SIZE': '500',
            'SUMMARYBOT_REMOVEOLD_MAX_CANDIDATES': '250000',
            'SUMMARYBOT_REMOVEOLD_MAX_SECONDS': '3600',
        }), {'batchSize': 500, 'maxCandidates': 250000, 'maxSeconds': 3600})

    def test_explicit_upper_bounds_are_inclusive_and_enforced(self):
        for name, key, maximum in (
            ('SUMMARYBOT_REMOVEOLD_BATCH_SIZE', 'batchSize', 1000),
            ('SUMMARYBOT_REMOVEOLD_MAX_CANDIDATES', 'maxCandidates', 250000),
            ('SUMMARYBOT_REMOVEOLD_MAX_SECONDS', 'maxSeconds', 3600),
        ):
            with self.subTest(name=name):
                self.assertEqual(remove_old.getSettings({name: str(maximum)})[key], maximum)
                for rejected in (maximum + 1, 0, -1):
                    with self.subTest(rejected=rejected):
                        with self.assertRaisesRegex(ValueError, f'{name} must be between 1 and {maximum}$'):
                            remove_old.getSettings({name: str(rejected)})

    def test_defaults_remain_conservative(self):
        self.assertEqual(remove_old.getSettings({}), {
            'batchSize': 200, 'maxCandidates': 5000, 'maxSeconds': 600,
        })
