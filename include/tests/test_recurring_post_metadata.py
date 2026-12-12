"""Offline regression tests for bookkeeping after recurring publication."""
import datetime
import unittest
import re
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

import praw

from tests.test_read_client_isolation import importRecurring


class RecurringPostMetadataTest(unittest.TestCase):

    def runRecurring(self, post, submission=None, count=1, bot_username='', premade_name='chelseafc'):
        recurring = importRecurring()
        config = SimpleNamespace(subreddit='chelseafc', is_special=False, config_id=212430, post_type='comment' if submission else 'submission', create_thread_time=0, day_to_post='daily', frequency='daily', premade_name=premade_name)
        recurring.Const.RecurringPostType = SimpleNamespace(SUBMISSION='submission', COMMENT='comment')
        recurring.Const.DayToPost = SimpleNamespace(DAILY=SimpleNamespace(value='daily'))
        recurring.RoundupStatus = SimpleNamespace(POSTED='posted')
        replacements = {'getAllModeratorConfigsForToday': Mock(return_value=[config] * count), 'isBannedSub': Mock(return_value=False), 'isUnofficialConfig': Mock(return_value=False), 'alreadyMadeRecurringPost': Mock(return_value=False), 'lookForSubmissionToReplyTo': Mock(return_value=submission), 'alreadyRepliedToPost': Mock(return_value=False), 'get_last_x_days': Mock(return_value=[]), 'loadMatcherBundles': Mock(return_value=[(config, object())]), 'matcherBundleContainsType': Mock(return_value=False), 'selectScoreRefreshCandidates': Mock(return_value=[]), 'updatePostScores': Mock(return_value=[]), 'findMatchesAndCreateRoundup': Mock(return_value=('body', 42)), 'sendRoundup': Mock(return_value=post), 'addToRecurringPostTable': Mock(), 'updateRoundupStatus': Mock(), 'logMessage': Mock()}
        with ExitStack() as stack:
            stack.enter_context(patch.object(recurring.Const, 'SUMMARY_BOT_USERNAME', bot_username, create=True))
            for name, value in replacements.items():
                stack.enter_context(patch.object(recurring, name, value))
            recurring.makeRecurringPosts()
        return (replacements, config)

    def testComposeDestinationsAndSubjectsAreEncoded(self):
        calls, config = self.runRecurring(None, bot_username='fork bot&other', premade_name='science & tech')
        postfix = calls['sendRoundup'].call_args.kwargs['postfix']
        links = re.findall(r'https://www.reddit.com/message/compose\?[^)]+', postfix)
        self.assertEqual(2, len(links))
        self.assertIn('fork+bot%26other', links[0])
        for link, subject in zip(links, ('science & tech', 'science & tech daily')):
            self.assertEqual({'to': ['fork bot&other'], 'subject': [subject], 'message': ['x']},
                             parse_qs(urlparse(link).query))

    def testUnsetBotDoesNotAdvertiseComposeDestination(self):
        calls, config = self.runRecurring(None, bot_username='')
        postfix = calls['sendRoundup'].call_args.kwargs['postfix']
        self.assertNotIn('/message/compose', postfix)
        self.assertNotIn('subredditsummarybot', postfix.lower())

    def testMetadataFailureRecordsPublicationAndContinues(self):
        writer = Mock()
        writer.config = SimpleNamespace(kinds={'submission': 't3'})
        post = praw.models.Submission(writer, id='published')
        before = int(datetime.datetime.now().timestamp())
        with patch.object(post, '_fetch', side_effect=LookupError('metadata unavailable')):
            calls, config = self.runRecurring(post, count=2)
        self.assertEqual(2, calls['sendRoundup'].call_count)
        self.assertEqual(2, calls['addToRecurringPostTable'].call_count)
        self.assertEqual(2, calls['updateRoundupStatus'].call_count)
        args = calls['addToRecurringPostTable'].call_args.args
        self.assertIs(args[0], config)
        self.assertGreaterEqual(args[1], before)
        self.assertLessEqual(args[1], int(datetime.datetime.now().timestamp()))
        self.assertEqual(('https://reddit.com/comments/published', 'published'), args[2:])
        warnings = [call.args[0] for call in calls['logMessage'].call_args_list if 'metadata unavailable' in call.args[0]]
        self.assertEqual(2, len(warnings))
        self.assertIn('published', warnings[0])
        self.assertIn('chelseafc', warnings[0])

    def testCommentMetadataFailurePreservesParentForDeduplication(self):
        writer = Mock()
        writer.config = SimpleNamespace(kinds={'comment': 't1'})
        post = praw.models.Comment(writer, id='reply')
        parent = Mock(id='thread')
        with patch.object(post, '_fetch', side_effect=LookupError('metadata unavailable')):
            calls, config = self.runRecurring(post, submission=parent)
        args = calls['addToRecurringPostTable'].call_args.args
        self.assertEqual(('https://reddit.com/comments/thread/_/reply', 'thread'), args[2:])
        calls['updateRoundupStatus'].assert_called_once_with(42, 'posted')

    def testPublishedSubmissionMetadataUsesItsWriter(self):
        writer = Mock()
        writer.config = SimpleNamespace(kinds={'submission': 't3'})
        post = praw.models.Submission(writer, id='published')
        with patch.object(post, '_fetch') as fetch:

            def populate():
                post.created_utc = 1234567890
                post.permalink = '/r/chelseafc/comments/published/title/'
            fetch.side_effect = populate
            calls, config = self.runRecurring(post)
        fetch.assert_called_once_with()
        self.assertIs(post._reddit, writer)
        calls['addToRecurringPostTable'].assert_called_once_with(config, 1234567890, 'https://reddit.com/r/chelseafc/comments/published/title/', 'published')
        calls['updateRoundupStatus'].assert_called_once_with(42, 'posted')


if __name__ == "__main__":
    unittest.main()
