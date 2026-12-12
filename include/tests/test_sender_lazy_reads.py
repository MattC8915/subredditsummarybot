"""Real PRAW objectification with explicit offline request fixtures, never live I/O."""
import datetime
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

import praw

from tests.test_read_client_isolation import (
    forbidden, importGather, importPostToReddit, importRecurring, module, offlineStubs,
)
from tests.import_stubs import importWithTemporaryStubs


def importRoundup(post):
    stubs = offlineStubs()
    for name in ("db.matcher_db_helper", "db.message_db_helper", "db.premade_config_db_helper",
                 "db.user_config_db_helper", "db.db_get_posts", "roundup.reddit_pm_delivery"):
        stubs[name] = module(name)
    stubs.update({
        "reddit.post_to_reddit": post,
        "roundup.gather_posts": module("roundup.gather_posts"),
        "config_util.config_util": module("config_util.config_util", sort_matchers=lambda values: values),
        "db.roundup_db_helper": module("db.roundup_db_helper", markRoundupCompleted=forbidden,
                                      persistRoundupPosts=forbidden, updateRoundupStatus=forbidden),
        "emails.email_util": module("emails.email_util", sendEmail=forbidden, getAllVerifiedEmails=forbidden),
        "model.config_models": module("model.config_models", ModeratorConfig=type("ModeratorConfig", (), {})),
        "roundup.music_mirrors": module("roundup.music_mirrors", getMirrorsForPosts=forbidden, sort_mirrors=forbidden),
        "roundup.score_refresh": module("roundup.score_refresh", refreshPostScores=forbidden),
        "util.logging": module("util.logging", log=SimpleNamespace(logMessage=lambda *a, **k: None)),
        "util.misc_util": module("util.misc_util", get_last_x_days=forbidden),
        "roundup.roundup_message_renderer": module("roundup.roundup_message_renderer", **{
            name: forbidden for name in ("addWebsiteLink", "getDayHeader", "getDayRangeHeader",
                "getDayRangeHeaderForTitle", "renderDefaultPostfix", "renderLongRoundupLinkBody",
                "renderRoundupBody", "renderRoundupSubject")}),
    })
    stubs["util.Const"].RoundupStatus = SimpleNamespace(GOOD="good")
    stubs["util.Const"].DayToPost = object
    stubs["util.Const"].MailFrequency = object
    stubs["util.Const"].getBaseUrl = forbidden
    stubs["util.Const"].REDDIT_PM_PRODUCER_MODE_LEGACY = "legacy"
    return importWithTemporaryStubs("roundup.create_and_send_roundup", stubs)


class SenderLazyReadsTest(unittest.TestCase):

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(praw.Reddit, 'request', side_effect=forbidden))
        self.post = importPostToReddit(importGather())
        self.recurring = importRecurring(self.post)
        self.writer = self.client('subredditsummarybot')
        self.reader = self.client('offline-reader')
        self.requests = []
        self.stack.enter_context(patch.object(self.writer, 'request', side_effect=self.writerRequest))
        self.stack.enter_context(patch.object(self.reader, 'request', side_effect=self.readerRequest))
        self.stack.enter_context(patch.object(self.post, 'getSummarybotReddit', return_value=self.writer))
        self.stack.enter_context(patch.object(self.post, 'getRandomRedditObject', return_value=self.reader))
        self.stack.enter_context(patch.object(self.post, 'isVps', return_value=True))
        self.post.Const.HIPHOPHEADS_SUBREDDIT_NAME = 'hiphopheads'
        self.post.Const.SUMMARY_BOT_USERNAME = 'subredditsummarybot'
        self.submitted = None
        self.comments = []
        self.replyMetadata = {}
        self.metadata = {'t3_abc': dict(id='abc', author='subredditsummarybot', subreddit='python', created_utc=1700000000.75, permalink='/r/python/comments/abc/reader_title/')}

    def client(self, username):
        client = praw.Reddit(client_id='offline-id', client_secret='offline-secret', username=username, password='offline-password', user_agent='offline-lazy-read-tests', check_for_updates=False)
        return client

    def writerRequest(self, method, path, **kwargs):
        self.requests.append(('writer', method, path, kwargs))
        if method == 'GET' and 'post_requirements' in path:
            return {}
        if method != 'POST':
            raise AssertionError('writer-side post/comment read: ' + path)
        if path == 'api/submit/':
            return {'json': {'errors': [], 'data': {'id': 'abc', 'name': 't3_abc', 'url': 'https://reddit.com/r/python/comments/abc/title/'}}}
        if path == 'r/python/api/flairselector/':
            return {'choices': [{'flair_template_id': 'flair-id', 'flair_text': 'Recap', 'flair_text_editable': True}]}
        if path == 'r/python/api/selectflair/':
            return {}
        if path == 'api/vote/':
            return {}
        if path == 'api/comment/':
            comment_id = 'c' + str(len(self.comments) + 1)
            self.comments.append(comment_id)
            return {'json': {'errors': [], 'data': {'things': [{'kind': 't1', 'data': {'id': comment_id, 'name': 't1_' + comment_id, **self.replyMetadata}}]}}}
        raise AssertionError('unexpected writer request: ' + path)

    def readerRequest(self, method, path, **kwargs):
        self.requests.append(('reader', method, path, kwargs))
        self.assertEqual('GET', method, 'reader must never write')
        self.assertEqual('api/info/', path, 'metadata must not load a comments tree')
        names = kwargs['params']['id'].split(',')
        return {'kind': 'Listing', 'data': {'after': None, 'before': None, 'children': [{'kind': name.split('_', 1)[0], 'data': dict(self.metadata[name])} for name in names]}}

    def runRecurring(self, submission=None):
        recurring = self.recurring
        recurring.Const.RecurringPostType = SimpleNamespace(SUBMISSION='submission', COMMENT='comment')
        recurring.Const.DayToPost = SimpleNamespace(DAILY=SimpleNamespace(value='daily'))
        recurring.RoundupStatus = SimpleNamespace(POSTED='posted')
        config = SimpleNamespace(subreddit='python', config_id=1, premade_name='python', is_special=False, post_type='submission' if submission is None else 'comment', create_thread_time=0, day_to_post='daily', frequency='daily', create_thread_flair='Recap', use_flair_template=True)
        producer = importRoundup(self.post)
        producer.Const.DeliveryMethod = SimpleNamespace(EMAIL='email')
        producer.Const.RecurringPostType = recurring.Const.RecurringPostType
        moderator_config = producer.config_models.ModeratorConfig()
        vars(moderator_config).update(vars(config), delivery_method='reddit', create_thread_title='title')
        config = moderator_config
        config.frequency = SimpleNamespace(getNumDays=lambda: 1)

        def send(*args, **kwargs):
            with patch.object(producer.dbe, 'executeSqlFetchOne', return_value=None), patch.object(producer, 'get_last_x_days', return_value=[datetime.date(2026, 1, 1)]), patch.object(producer, 'getDayRangeHeaderForTitle', return_value=None), patch.object(producer, 'renderRoundupBody', return_value='body'):
                result = producer.sendRoundup(*args, **kwargs)
            self.submitted = result
            return result
        replacements = {'getModeratorConfigForSubreddit': Mock(return_value=config), 'isBannedSub': Mock(return_value=False), 'isUnofficialConfig': Mock(return_value=False), 'alreadyMadeRecurringPost': Mock(return_value=False), 'alreadyRepliedToPost': Mock(return_value=False), 'lookForSubmissionToReplyTo': Mock(return_value=submission), 'get_last_x_days': Mock(return_value=[datetime.date(2026, 1, 1)]), 'loadMatcherBundles': Mock(return_value=[(config, ([], []))]), 'matcherBundleContainsType': Mock(return_value=False), 'selectScoreRefreshCandidates': Mock(return_value=[]), 'updatePostScores': Mock(return_value=[]), 'findMatchesAndCreateRoundup': Mock(return_value=({'roundup': 'body'}, 99)), 'sendRoundup': Mock(side_effect=send), 'addToRecurringPostTable': Mock(), 'updateRoundupStatus': Mock()}
        replacements['getRandomRedditObject'] = Mock(return_value=self.reader)
        with patch.multiple(recurring, **replacements):
            recurring.makeRecurringPosts('python')
        return (config, replacements)

    def testFreshSubmitFlairReplyAndPersistenceNeverReadWithWriter(self):
        config, calls = self.runRecurring()
        self.assertIsNotNone(self.submitted, self.requests)
        self.assertIs(self.writer, self.submitted._reddit)
        self.assertEqual('subredditsummarybot', str(self.submitted.author))
        self.assertEqual('python', str(self.submitted.subreddit))
        calls['addToRecurringPostTable'].assert_called_once_with(config, 1700000000, 'https://reddit.com/r/python/comments/abc/reader_title/', 'abc')
        calls['updateRoundupStatus'].assert_called_once_with(99, 'posted')
        writes = [path for owner, method, path, _ in self.requests if owner == 'writer' and method == 'POST']
        self.assertEqual(['api/submit/', 'r/python/api/flairselector/', 'r/python/api/selectflair/', 'api/comment/'], writes)
        self.assertEqual(['api/info/'], [path for owner, _, path, _ in self.requests if owner == 'reader'])

    def testProductionLazyRepliesSkipAuthorReadsForBothSenderAccounts(self):
        for username in ('subredditsummarybot', 'summarybot-delivery'):
            writer = self.client(username)
            with patch.object(writer, 'request', side_effect=self.writerRequest):
                for model in (praw.models.Submission, praw.models.Comment):
                    with self.subTest(username=username, model=model.__name__):
                        target = model(writer, id='abc')
                        result = self.post.replyToRedditObject(target, 'body')
                        self.assertIs(writer, result._reddit)
        self.assertTrue(all((owner == 'writer' and method == 'POST' for owner, method, _, _ in self.requests)))

    def testNonProductionLazyAuthorizationUsesReaderForBothSenderAccounts(self):
        with patch.object(self.post, 'isVps', return_value=False):
            for username in ('subredditsummarybot', 'summarybot-delivery'):
                writer = self.client(username)
                with patch.object(writer, 'request', side_effect=self.writerRequest):
                    for model, prefix in ((praw.models.Submission, 't3'), (praw.models.Comment, 't1')):
                        for author in ('example_operator', 'not-allowed', None):
                            with self.subTest(username=username, model=model.__name__, author=author):
                                self.metadata[prefix + '_abc'] = dict(id='abc', author=author or '[deleted]', subreddit='python')
                                target = model(writer, id='abc')
                                result = self.post.replyToRedditObject(target, 'body')
                                if author == 'example_operator':
                                    self.assertIs(writer, result._reddit)
                                else:
                                    self.assertIsNone(result)
                                self.assertEqual(author, str(target.author) if target.author else None)
        self.assertFalse(any((owner == 'writer' and method == 'GET' for owner, method, _, _ in self.requests)))

    def testLongRoundupDumpRepliesAndPermalinkNeverReadWithWriter(self):
        roundup = importRoundup(self.post)
        matcher = Mock()
        matcher.getRoundupText.return_value = 'Header\n'
        self.metadata['t1_c1'] = dict(id='c1', author='subredditsummarybot', subreddit='python', permalink='/r/python/comments/abc/title/c1/')
        with patch.object(self.post, 'getDumpPostId', return_value='abc'), patch.object(self.post, 'sendMessageToRedditor') as send, patch.object(roundup, 'updateRoundupStatus') as status, patch.object(roundup, 'renderLongRoundupLinkBody', side_effect=lambda link, **k: 'link ' + link):
            result = roundup.sendLongRoundup({matcher: 'Body'}, 'Subject', 'recipient', roundup_id=99)
        self.assertEqual('/r/python/comments/abc/title/c1/', result)
        send.assert_called_once_with('recipient', 'Subject', 'link ' + result, log_this=True, roundup_id=None)
        status.assert_called_once_with(99, 'good')
        writes = [kw['data'] for owner, method, _, kw in self.requests if owner == 'writer' and method == 'POST']
        self.assertEqual([dict(text='Subject', thing_id='t3_abc'), dict(text='Header\nBody\n\n', thing_id='t1_c1')], writes)

    def testRecurringDiscoveryPreservesKnownSubredditOnWriter(self):
        data = dict(self.metadata['t3_abc'], title='Weekly', created_utc=datetime.datetime.now().timestamp())
        candidate = praw.models.Submission(self.reader, _data=data)
        config = SimpleNamespace(subreddit='python', reply_thread_title='weekly', reply_thread_author=None, day_to_post='daily')
        with patch.object(self.recurring, 'getRandomRedditObject', return_value=self.reader), patch.object(self.recurring, 'getSummarybotReddit', return_value=self.writer), patch.object(praw.models.Subreddit, 'new', return_value=[candidate]):
            target = self.recurring.lookForSubmissionToReplyTo(config)
        self.assertIs(self.writer, target._reddit)
        self.assertEqual('subredditsummarybot', str(target.author))
        self.assertEqual('python', str(target.subreddit))
        self.assertEqual([], self.requests)

    def testRecurringCommentPersistsReaderMetadataButOriginalSubmissionId(self):
        target = praw.models.Submission(self.writer, id='abc')
        self.replyMetadata = dict(created_utc=1, permalink='/writer-response/')
        self.metadata['t1_c1'] = dict(id='c1', author='subredditsummarybot', subreddit='python', created_utc=1700000001.75, permalink='/reader-comment/')
        config, calls = self.runRecurring(submission=target)
        self.assertIs(self.writer, self.submitted._reddit)
        calls['addToRecurringPostTable'].assert_called_once_with(config, 1700000001, 'https://reddit.com/reader-comment/', 'abc')
        calls['updateRoundupStatus'].assert_called_once_with(99, 'posted')
        self.assertEqual(['api/vote/', 'api/comment/'], [path for owner, method, path, _ in self.requests if owner == 'writer'])

    def testMissingReaderMetadataNeverFallsBackToWriter(self):
        target = praw.models.Submission(self.writer, id='abc')
        with patch.object(self.reader, 'request', return_value={'kind': 'Listing', 'data': {'children': [], 'after': None, 'before': None}}), patch.object(self.post, 'isVps', return_value=False):
            with self.assertRaisesRegex(LookupError, 't3_abc'):
                self.post.replyToRedditObject(target, 'body')
        self.assertEqual([], self.requests)

    def testKnownAuthorAuthorizationNeverRefetches(self):
        with patch.object(self.post, 'isVps', return_value=False):
            for author in ('example_operator', 'not-allowed', '[deleted]'):
                target = praw.models.Submission(self.writer, id='abc')
                target.author = author
                result = self.post.replyToRedditObject(target, 'body')
                self.assertEqual(author == 'example_operator', result is not None)
        self.assertEqual(['api/comment/'], [path for _, _, path, _ in self.requests])

    def testFailedPostRepliesNeverFetchWhileTryingToMarkRead(self):
        from prawcore import ServerError
        requests = []

        def fail(method, path, **kwargs):
            requests.append((method, path))
            if method == 'POST' and path == 'api/comment/':
                raise ServerError(Mock(status_code=500))
            if method == 'POST' and path == 'api/read_message/':
                return {}
            raise AssertionError('writer-side read on reply failure: ' + path)
        with patch.object(self.post.time, 'sleep'):
            for username in ('subredditsummarybot', 'summarybot-delivery'):
                writer = self.client(username)
                with patch.object(writer, 'request', side_effect=fail):
                    for model in (praw.models.Submission, praw.models.Comment):
                        with self.subTest(username=username, model=model.__name__):
                            requests.clear()
                            self.assertIsNone(self.post.replyToRedditObject(model(writer, id='abc'), 'body'))
                            expected = [('POST', 'api/comment/')] * 2
                            if model is praw.models.Comment:
                                expected.append(('POST', 'api/read_message/'))
                            self.assertEqual(expected, requests)


if __name__ == "__main__":
    unittest.main()
