"""Offline identity boundaries; never import credential-bearing Const or DB clients."""
import datetime
import types
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import praw

from tests.import_stubs import importWithTemporaryStubs


def forbidden(*args, **kwargs):
    raise AssertionError("network/database/credential boundary forbidden")


def module(name, **attributes):
    result = types.ModuleType(name)
    result.__dict__.update(attributes)
    return result


def offlineStubs():
    return {
        "db.db_execute": module("db.db_execute", executeSqlFetchOne=forbidden),
        "db.alchemy.int_stats_model": module(
            "db.alchemy.int_stats_model", IntStats=object, StatCategoryEnum=object),
        "db.metric_stats": module("db.metric_stats", logGetPosts=forbidden),
        "db.open_search": module("db.open_search"),
        "db.post_cache_db_helper": module(
            "db.post_cache_db_helper", getNumberUsersForSubs=forbidden),
        "db.reddit_poll_checkpoint_db_helper": module(
            "db.reddit_poll_checkpoint_db_helper", createCheckpointStore=forbidden,
            normalizePollingSubreddit=lambda name: name.lower()),
        "model.reddit_entities": module("model.reddit_entities"),
        "reddit.post_to_reddit": module(
            "reddit.post_to_reddit", getSummarybotReddit=forbidden,
            getRandomRedditObject=forbidden),
        "util.Const": module(
            "util.Const", SUMMARY_BOT_USERNAME='', REDDIT_TEST_RECIPIENTS=("example_operator",), isVps=lambda: False, MatcherType=SimpleNamespace(POST="post", COMMENT="comment"),
            OS_POSTS_INDEX="posts", OS_COMMENTS_INDEX="comments",
            REDDIT_SUBMISSION_PREFIX="t3_", REDDIT_COMMENT_PREFIX="t1_"),
        "util.logging.log": module("util.logging.log", logMessage=lambda *a, **k: None),
    }


def importGather():
    return importWithTemporaryStubs("roundup.gather_posts", offlineStubs())


def importRecurring(post=None):
    stubs = offlineStubs()
    stubs.update({
        "config_util.config_util": module("config_util.config_util", isUnofficialConfig=forbidden),
        "db.message_db_helper": module("db.message_db_helper", addToRecurringPostTable=forbidden),
        "db.premade_config_db_helper": module(
            "db.premade_config_db_helper", getAllModeratorConfigsForToday=forbidden,
            getModeratorConfigForSubreddit=forbidden),
        "db.roundup_db_helper": module("db.roundup_db_helper", updateRoundupStatus=forbidden),
        "db.db_get_posts": module("db.db_get_posts", getPostsFromDb=forbidden),
        "roundup.create_and_send_roundup": module("roundup.create_and_send_roundup", **{
            name: forbidden for name in (
                "attachParentsForScorePrefilter", "deduplicatePostsById", "findMatchesAndCreateRoundup",
                "getRandomKeywords", "loadMatcherBundles", "matcherBundleContainsType",
                "selectScoreRefreshCandidates", "sendRoundup", "updatePostScores")}),
        "util.logging.notify": module("util.logging.notify", notifyError=forbidden),
        "util.misc_util": module("util.misc_util", get_last_x_days=forbidden),
    })
    stubs["reddit.post_to_reddit"].sendMessageToRedditor = forbidden
    stubs["reddit.post_to_reddit"].isBannedSub = forbidden
    stubs["reddit.post_to_reddit"].getReadRedditObject = forbidden
    if post is not None:
        stubs["reddit.post_to_reddit"] = post
    stubs["util.Const"].RoundupStatus = object
    return importWithTemporaryStubs("top_level_commands.recurring_posts", stubs)


def importPostToReddit(gather):
    stubs = offlineStubs()
    stubs.pop("reddit.post_to_reddit")
    stubs["roundup.gather_posts"] = gather
    stubs["db.message_db_helper"] = module("db.message_db_helper")
    stubs["db.roundup_db_helper"] = module("db.roundup_db_helper", updateRoundupStatus=forbidden)
    stubs["util.Const"].DUMP_POST_ID = "dump"
    stubs["util.Const"].SUMMARY_BOT_USERNAME = "subredditsummarybot"
    stubs["util.Const"].RoundupStatus = object
    stubs["util.logging.log"].logException = forbidden
    stubs["util.logging.notify"] = module("util.logging.notify", notifyError=forbidden)
    return importWithTemporaryStubs("reddit.post_to_reddit", stubs)


def importMessages():
    stubs = offlineStubs()
    for name in ("config_util.config_util", "db.premade_config_db_helper",
                 "db.user_config_db_helper", "reddit.reply_warnings"):
        stubs[name] = module(name)
    stubs["util.Const"].MailFrequency = object
    stubs["util.Const"].ROUNDUP_SUBJECT = "roundup"
    stubs["util.Const"].ROUNDUP_SUBJECT_SINGULAR = "roundup"
    stubs["util.logging.notify"] = module("util.logging.notify", notifyError=forbidden)
    return importWithTemporaryStubs("reddit.handle_messages", stubs)


class ReadClientIsolationTest(unittest.TestCase):

    def setUp(self):
        blocker = patch.object(praw.Reddit, 'request', side_effect=forbidden)
        blocker.start()
        self.addCleanup(blocker.stop)
        self.gather = importGather()

    def testDefaultSubredditFetchUsesReadClient(self):
        reader = Mock()
        sender = Mock()
        with patch.object(self.gather.ptr, 'getRandomRedditObject', return_value=reader), patch.object(self.gather.ptr, 'getSummarybotReddit', return_value=sender) as senderFactory:
            result = self.gather.getSubreddit('python')
        self.assertIs(reader.subreddit.return_value, result)
        reader.subreddit.assert_called_once_with('python')
        senderFactory.assert_not_called()

    def testRecurringSearchUsesReaderButReplyAndVoteKeepSender(self):
        recurring = importRecurring()
        reader = Mock()
        sender = Mock()
        sender.config = SimpleNamespace(kinds={'submission': 't3'})
        sender.post.return_value = ['reply-result']
        post = SimpleNamespace(id='abc', title='Weekly thread', author=praw.models.Redditor(reader, name='moderator'), created_utc=datetime.datetime.now().timestamp())
        config = SimpleNamespace(subreddit='python', reply_thread_title='weekly', reply_thread_author='moderator', day_to_post='daily')
        with patch.object(recurring, 'getRandomRedditObject', return_value=reader, create=True), patch.object(recurring, 'getSummarybotReddit', return_value=sender), patch.object(recurring, 'Subreddit') as subreddit:
            subreddit.return_value.new.return_value = [post]
            target = recurring.lookForSubmissionToReplyTo(config)
        subreddit.assert_called_once_with(reader, 'python')
        subreddit.return_value.new.assert_called_once_with(limit=1000)
        self.assertIsNotNone(target)
        self.assertIs(sender, target._reddit)
        self.assertEqual('abc', target.id)
        self.assertEqual(post.author.name, target.author.name)
        self.assertIsInstance(target.author.name, str)
        target.upvote()
        self.assertEqual('reply-result', target.reply('roundup'))
        self.assertEqual(['api/vote/', 'api/comment/'], [call.args[0] for call in sender.post.call_args_list])
        reader.post.assert_not_called()


    def testExplicitWriteClientIsPreserved(self):
        sender = Mock()
        with patch.object(self.gather.ptr, 'getRandomRedditObject', side_effect=forbidden):
            self.assertIs(sender.subreddit.return_value, self.gather.getSubreddit('python', sender))
        sender.subreddit.assert_called_once_with('python')

    def testDefaultReadRetryDoesNotFallBackToSender(self):
        reader = Mock()
        error = self.gather.TooManyRequests(Mock(status_code=429, headers={}))
        subreddit = object()
        reader.subreddit.side_effect = [error, subreddit]
        with patch.object(self.gather.ptr, 'getRandomRedditObject', return_value=reader) as factory, patch.object(self.gather, 'recoverFrom429') as recover:
            self.assertIs(subreddit, self.gather.getSubreddit('python'))
        factory.assert_called_once_with()
        recover.assert_called_once_with(error)
        self.assertEqual(2, reader.subreddit.call_count)

    def testTopPostsUsesReadClient(self):
        reader = Mock()
        reader.subreddit.return_value.top.return_value = ['post']
        with patch.object(self.gather.ptr, 'getRandomRedditObject', return_value=reader), patch.object(self.gather, 'getAllSubs', return_value=['python']), patch.object(self.gather, 'convertAndPersistPosts', return_value=['post']) as convert, patch.object(self.gather.metric_stats, 'logGetPosts'):
            self.gather.getTopPosts('week', None, 1)
        reader.subreddit.assert_called_once_with('python')
        reader.subreddit.return_value.top.assert_called_once_with('week', limit=None)
        convert.assert_called_once_with(['post'], False)

    def testBothReadRotationsUseDedicatedReader(self):
        post = importPostToReddit(self.gather)
        reader = object()
        with patch.object(post, "getReaderReddit", return_value=reader), patch.object(post, "getSummarybotReddit", side_effect=forbidden), patch.object(self.gather, "ptr", post):
            self.assertEqual([reader], post.getAllRedditObjects())
            self.assertIs(reader, post.getRandomRedditObject())
            self.gather.reddit_usage_map = None
            try:
                self.assertEqual({reader: None}, self.gather.getRedditUsageMap())
            finally:
                self.gather.reddit_usage_map = None

    def testAccountOwnedInboxKeepsOriginalClient(self):
        messages = importMessages()
        sender = Mock()
        with patch.object(messages.ptr, "getSummarybotReddit", return_value=sender):
            self.assertIs(sender.inbox.unread.return_value, messages.getInboxMessages())
        sender.inbox.unread.assert_called_once_with(limit=None)

    def testRecurringSearchRejectsNonMatchingAndOldPostsWithoutSender(self):
        recurring = importRecurring()
        now = datetime.datetime.now()
        config = SimpleNamespace(subreddit='python', reply_thread_title='weekly', reply_thread_author='moderator', day_to_post='daily')
        candidates = [SimpleNamespace(id='a', title='Other', author=SimpleNamespace(name='moderator'), created_utc=now.timestamp()), SimpleNamespace(id='b', title='Weekly', author=SimpleNamespace(name='other'), created_utc=now.timestamp()), SimpleNamespace(id='c', title='Weekly', author=SimpleNamespace(name='moderator'), created_utc=(now - datetime.timedelta(days=2)).timestamp())]
        with patch.object(recurring, 'getRandomRedditObject', return_value=Mock()), patch.object(recurring, 'getSummarybotReddit', side_effect=forbidden), patch.object(recurring, 'Subreddit') as subreddit:
            subreddit.return_value.new.return_value = candidates
            self.assertIsNone(recurring.lookForSubmissionToReplyTo(config))

    def testRecurringDeletedAuthorDoesNotFetchWithSender(self):
        recurring = importRecurring()
        sender = Mock()
        sender.get.side_effect = forbidden
        config = SimpleNamespace(subreddit='python', reply_thread_title='weekly', reply_thread_author=None, day_to_post='daily')
        candidate = SimpleNamespace(id='abc', title='Weekly', author=None, created_utc=datetime.datetime.now().timestamp())
        with patch.object(recurring, 'getRandomRedditObject', return_value=Mock()), patch.object(recurring, 'getSummarybotReddit', return_value=sender), patch.object(recurring, 'Subreddit') as subreddit:
            subreddit.return_value.new.return_value = [candidate]
            target = recurring.lookForSubmissionToReplyTo(config)
        self.assertIs(sender, target._reddit)
        self.assertIsNone(target.author)
        sender.get.assert_not_called()

    def testSubmissionWritesKeepSummarybot(self):
        post = importPostToReddit(self.gather)
        sender = Mock()
        sender.subreddit.return_value.post_requirements.return_value = {}
        config = SimpleNamespace(subreddit='python', create_thread_flair=None)
        with patch.object(post.Const, 'HIPHOPHEADS_SUBREDDIT_NAME', 'hiphopheads', create=True), patch.object(post, 'getSummarybotReddit', return_value=sender), patch.object(post, 'allowSend', return_value=True):
            result = post.createRoundupSubmission('title', 'body', config)
        self.assertIs(sender.subreddit.return_value.submit.return_value, result)
        sender.subreddit.assert_called_once_with('python')
        sender.subreddit.return_value.submit.assert_called_once_with('title', selftext='body', flair_id=None, spoiler=False)

    def testRepliesKeepTheirOwningClient(self):
        post = importPostToReddit(self.gather)
        owner = Mock()
        owner.config = SimpleNamespace(kinds={'submission': 't3'})
        owner.post.return_value = ['reply']
        target = praw.models.Submission(owner, id='abc')
        target.author = 'moderator'
        with patch.object(post, 'allowSend', return_value=True):
            self.assertEqual('reply', post.replyToRedditObject(target, 'body'))
        owner.post.assert_called_once_with('api/comment/', data={'text': 'body', 'thing_id': 't3_abc'})
        owner.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
