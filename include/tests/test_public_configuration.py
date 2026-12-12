"""Offline regressions for the public snapshot's configurable boundaries."""
import datetime
import os
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from util import Const, chromedriver_downloader, url_util
from util.logging import log


class PublicUtilityTest(unittest.TestCase):
    def testCleanupRequiresExplicitSearchUsername(self):
        from top_level_commands.remove_old import createOpenSearchGateway
        with patch('opensearchpy.OpenSearch') as client:
            with self.assertRaisesRegex(ValueError, 'OS_USER'):
                createOpenSearchGateway('dry-run', {
                    'OS_HOST': 'search.example.invalid', 'OS_PASSWORD': 'test-only'})
        client.assert_not_called()

    def testRepeatedQueryParameterReturnsAllValues(self):
        with patch.object(log, 'my_logger', Mock()):
            self.assertEqual(['one', 'two'], url_util.getQueryParameter(
                'https://example.invalid/?tag=one&tag=two', 'tag'))

    def testDriverNotificationUsesConfiguredOperator(self):
        sender = Mock()
        fake = SimpleNamespace(sendMessageToRedditor=sender)
        with patch.object(Const, 'OPERATOR_REDDIT_USERNAME', 'example_operator'), \
                patch.dict(sys.modules, {'reddit.post_to_reddit': fake}):
            chromedriver_downloader.notifyChromedriverDownloaded('1', '1', 'linux64', '/example/driver')
        sender.assert_called_once()
        self.assertEqual('example_operator', sender.call_args.args[0])

    def testDriverNotificationWithoutOperatorDoesNotSend(self):
        sender = Mock()
        fake = SimpleNamespace(sendMessageToRedditor=sender)
        with patch.object(Const, 'OPERATOR_REDDIT_USERNAME', ''), \
                patch.dict(sys.modules, {'reddit.post_to_reddit': fake}):
            chromedriver_downloader.notifyChromedriverDownloaded('1', '1', 'linux64', '/example/driver')
        sender.assert_not_called()

    def testTraceHighlightsConfiguredCheckoutNotExternalDependencies(self):
        frames = ['  File "/example/checkout/include/task.py", line 1\n',
                  '  File "/example/checkout/.venv/lib/dependency.py", line 2\n']
        with patch.object(Const, 'BASE_PATH', '/example/checkout/'), \
                patch.object(log.traceback, 'format_exception', return_value=frames):
            text = log.getExceptionStackTrace(ValueError, ValueError(), None)
        self.assertIn('**' + frames[0].strip() + '**', text)
        self.assertNotIn('**' + frames[1].strip(), text)


class PublicLinksTest(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {
            'SUMMARYBOT_BASE_URL': 'https://roundups.example.invalid/service/',
            'SUMMARYBOT_SUPPORT_SUBREDDIT': 'fork_support'})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def testRoundupBodyAndLinkListUseConfiguredSite(self):
        from roundup import roundup_message_renderer as renderer

        class Matcher:
            priority = 1
            def getRoundupText(self):
                return 'heading'
        body = renderer.renderRoundupBody({Matcher(): 'body'},
            SimpleNamespace(subreddit='python'), Const.MailFrequency.DAILY,
            [datetime.date(2026, 9, 21)], roundupId=42)
        self.assertIn('https://roundups.example.invalid/service/roundups/42', body)
        message = renderer.renderRoundupLinksMessage([
            SimpleNamespace(subreddit='python', frequency='daily', roundup_id=42)])
        self.assertIn('https://roundups.example.invalid/service/roundups/42', message)
        self.assertIn('/r/fork_support', message)

    def testUnconfiguredSupportIsOmitted(self):
        from roundup import roundup_message_renderer as renderer
        with patch.dict(os.environ, {'SUMMARYBOT_SUPPORT_SUBREDDIT': ''}):
            message = renderer.renderRoundupLinksMessage([])
        self.assertNotIn('Make a post', message)
        self.assertIn('reply with `delete subredditName`', message)

    def testSupportMustBeBareSubredditName(self):
        for value in ('/r/fork_support', 'name\nmalicious', 'https://example.invalid', 'x](/other)'):
            with self.subTest(value=value), patch.dict(os.environ, {'SUMMARYBOT_SUPPORT_SUBREDDIT': value}):
                self.assertEqual('', Const.getSupportMessage())

    def testUnsupportedCommandReplyUsesConfiguredLinks(self):
        from reddit import post_to_reddit
        with patch.object(post_to_reddit, 'replyToRedditObject') as reply:
            post_to_reddit.noLongerSupportedMessage(object())
        text = reply.call_args.args[1]
        self.assertIn('https://roundups.example.invalid/service', text)
        self.assertIn('/r/fork_support', text)

    def testVerificationEmailUsesConfiguredSite(self):
        # Initialize the legacy config/email import cycle from its config side.
        from config_util import config_util
        from emails import verify_email
        with patch('account_util.getRedditRoundupDisplayName', return_value='reader'), \
                patch.object(verify_email, 'persistConfirmationCode'), \
                patch.object(verify_email, 'createRandomCode', return_value='example-code'), \
                patch.object(verify_email, 'sendEmail') as send:
            verify_email.sendVerificationEmail('reader@example.invalid', 1)
        text = send.call_args.args[2]
        self.assertIn('contact email on https://roundups.example.invalid/service.', text)
        self.assertIn('https://roundups.example.invalid/service/confirm/example-code', text)


class PublicSenderSchemaTest(unittest.TestCase):
    def testCredentialsCannotRenameHistoricalDurableKeys(self):
        env = dict(os.environ, SUMMARYBOT_USERNAME='fork_sender',
                   SUMMARYBOT_DELIVERY_USERNAME='fork_delivery')
        code = '''
from reddit_pm_senders import REDDIT_PM_SENDERS, getEnabledRedditPmSenders
assert REDDIT_PM_SENDERS == ('subredditsummarybot', 'summarybot-delivery')
try:
    getEnabledRedditPmSenders({'REDDIT_PM_ENABLED_SENDERS': 'fork_sender'})
except ValueError:
    pass
else:
    raise AssertionError('unmigrated sender accepted')
'''
        result = subprocess.run([sys.executable, '-c', code], env=env,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(0, result.returncode, result.stderr)

    def testDefaultDatabaseMatchesTemplates(self):
        env = dict(os.environ)
        env.pop('RRDB_NAME', None)
        result = subprocess.run([sys.executable, '-c',
                                 'from util.Const import summarybot_dbname; print(summarybot_dbname)'],
                                env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual('subredditsummarybot', result.stdout.strip())
