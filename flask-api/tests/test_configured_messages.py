"""Account-connection messages use this fork's public configuration."""
import os
import unittest
from unittest.mock import patch

from flask_app import app


class ConfiguredMessageTest(unittest.TestCase):
    def testConfiguredSiteAndOptionalSupport(self):
        for support in ('fork_support', ''):
            with self.subTest(support=support), patch.dict(os.environ, {
                    'SUMMARYBOT_BASE_URL': 'https://roundups.example.invalid/fork/',
                    'SUMMARYBOT_SUPPORT_SUBREDDIT': support}), \
                    patch('flask_app.sendMessageToRedditor') as send, \
                    patch('flask_app.logMessage'):
                response = app.test_client().put('/testReddit/example_reader')
                self.assertEqual(200, response.status_code)
                text = send.call_args.args[2]
                self.assertIn('https://roundups.example.invalid/fork', text)
                if support:
                    self.assertIn('/r/fork_support', text)
                else:
                    self.assertNotIn('Make a post', text)
