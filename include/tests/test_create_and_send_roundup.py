import unittest
import datetime
from unittest.mock import Mock, patch

from roundup.create_and_send_roundup import sendLongRoundup, sendRoundup
from model import config_models
from util import Const
from util.Const import RoundupStatus


class SendRoundupTest(unittest.TestCase):

    class RedditConfig:
        username = 'reader'
        subreddit = 'python'
        delivery_method = Const.DeliveryMethod.REDDIT
        is_special = False

    class Matcher:
        priority = 1

        def getRoundupText(self):
            return '### Top posts\n\n'

    def testDailyRedditRoundupBodyIsStable(self):
        roundup = {self.Matcher(): '* [A post](https://example.test)'}
        with patch('roundup.create_and_send_roundup.dbe.executeSqlFetchOne', return_value=None), patch('roundup.create_and_send_roundup.get_last_x_days', return_value=[datetime.date(2026, 9, 21)]), patch('roundup.create_and_send_roundup.shouldMailUser', return_value=True), patch('roundup.create_and_send_roundup.post_to_reddit.sendMessageToRedditor') as sendMessage:
            sendRoundup('Your Daily /r/python Roundup for Monday, September 21 2026', roundup, self.RedditConfig.username, self.RedditConfig, Const.MailFrequency.DAILY, roundup_id=42)
        expectedBody = f'You can also view this roundup on my site: {Const.getBaseUrl()}/roundups/42\n\n**Monday, September 21 2026**\n\n### Top posts\n\n* [A post](https://example.test)\n\n&nbsp;\n\n[Reply to this message with `weekly` to get weekly recaps instead]\n\n[Reply to this message with `delete` to stop getting all roundups]\n\n[Reply to this message with `delete python` to stop getting this roundup]'
        sendMessage.assert_called_once_with(self.RedditConfig.username, 'Your Daily /r/python Roundup for Monday, September 21 2026', expectedBody, roundup_id=42)

    def testWeeklyRedditRoundupBodyAndExplicitPostfixAreStable(self):
        roundup = {self.Matcher(): 'weekly body'}
        days = [datetime.date(2026, 9, 15) + datetime.timedelta(days=offset) for offset in range(7)]
        with patch('roundup.create_and_send_roundup.dbe.executeSqlFetchOne', return_value=None), patch('roundup.create_and_send_roundup.get_last_x_days', return_value=days), patch('roundup.create_and_send_roundup.shouldMailUser', return_value=True), patch('roundup.create_and_send_roundup.post_to_reddit.sendMessageToRedditor') as sendMessage:
            sendRoundup('Your Weekly /r/python Roundup for September 15 - September 21, 2026', roundup, self.RedditConfig.username, self.RedditConfig, Const.MailFrequency.WEEKLY, postfix='custom postfix', roundup_id=43)
        expectedBody = f'You can also view this roundup on my site: {Const.getBaseUrl()}/roundups/43\n\n**Tuesday, September 15 - Monday, September 21, 2026**\n\n### Top posts\n\nweekly body\n\n&nbsp;\n\ncustom postfix'
        sendMessage.assert_called_once_with(self.RedditConfig.username, 'Your Weekly /r/python Roundup for September 15 - September 21, 2026', expectedBody, roundup_id=43)

    def testLongRoundupLinkBodyIsStable(self):
        with patch('roundup.create_and_send_roundup.createLongRoundupComments', return_value='/r/example_dump/comments/abc/roundup/'), patch('roundup.create_and_send_roundup.post_to_reddit.sendMessageToRedditor') as sendMessage, patch('roundup.create_and_send_roundup.updateRoundupStatus') as updateStatus:
            result = sendLongRoundup({}, 'Long roundup', self.RedditConfig.username, postfix='custom postfix', roundup_id=44)
        expectedBody = f'####Customize this roundup or create roundups for any subreddit at {Const.getBaseUrl()}.\n\n\n\nI tried sending you a roundup, but it was too long for a single message. So I posted it here:\n\nhttps://reddit.com/r/example_dump/comments/abc/roundup/\n\ncustom postfix'
        self.assertEqual('/r/example_dump/comments/abc/roundup/', result)
        sendMessage.assert_called_once_with(self.RedditConfig.username, 'Long roundup', expectedBody, log_this=True, roundup_id=None)
        updateStatus.assert_called_once_with(44, RoundupStatus.GOOD)

    def testPremadeSubmissionKeepsDefaultReplyComment(self):
        config = object.__new__(config_models.ModeratorConfig)
        config.username = 'premade'
        config.subreddit = 'python'
        config.delivery_method = Const.DeliveryMethod.REDDIT
        config.is_special = False
        config.post_type = Const.RecurringPostType.SUBMISSION
        config.create_thread_title = 'Weekly Python'
        roundup = {self.Matcher(): 'weekly body'}
        with patch('roundup.create_and_send_roundup.dbe.executeSqlFetchOne', return_value=None), patch('roundup.create_and_send_roundup.get_last_x_days', return_value=[datetime.date(2026, 9, 21)]), patch('roundup.create_and_send_roundup.post_to_reddit.createRoundupSubmission', return_value='created') as createSubmission:
            result = sendRoundup('Your Weekly /r/python Roundup', roundup, config.username, config, Const.MailFrequency.WEEKLY, roundup_id=45)
        self.assertEqual('created', result)
        createSubmission.assert_called_once()
        self.assertEqual('[Reply to this message with `daily` to get daily recaps instead]\n\n[Reply to this message with `delete` to stop getting all roundups]\n\n[Reply to this message with `delete python` to stop getting this roundup]', createSubmission.call_args.kwargs['reply_comment'])

    def testLongRoundupThresholdUsesSynchronousDeliverySeam(self):
        roundup = {self.Matcher(): 'x' * 10001}
        with patch('roundup.create_and_send_roundup.dbe.executeSqlFetchOne', return_value=None), patch('roundup.create_and_send_roundup.get_last_x_days', return_value=[datetime.date(2026, 9, 21)]), patch('roundup.create_and_send_roundup.shouldMailUser', return_value=True), patch('roundup.create_and_send_roundup.reddit_pm_delivery.sendRoundupLinksToUserSynchronously') as sendLongRoundupLinks, patch('roundup.create_and_send_roundup.post_to_reddit.sendMessageToRedditor') as sendMessage:
            sendRoundup('Your Daily /r/python Roundup for Monday, September 21 2026', roundup, self.RedditConfig.username, self.RedditConfig, Const.MailFrequency.DAILY, roundup_id=46)
        sendLongRoundupLinks.assert_called_once_with(self.RedditConfig.username)
        sendMessage.assert_not_called()

    def testSynchronousDeliverySeamOwnsPreservedLongRoundupBehavior(self):
        from roundup import reddit_pm_delivery
        with patch.object(reddit_pm_delivery.dbe, 'executeSqlFetchAll', side_effect=[[(1,), (2,)], [(51, 'python', 'daily', None), (52, 'ruby', 'weekly', 'good')]]), patch.object(reddit_pm_delivery, 'renderRoundupLinksMessage', return_value='rendered body') as renderBody, patch.object(reddit_pm_delivery, 'renderRoundupLinksSubject', return_value='rendered subject') as renderSubject, patch.object(reddit_pm_delivery.post_to_reddit, 'sendMessageToRedditor') as sendMessage, patch.object(reddit_pm_delivery, 'updateRoundupStatus') as updateStatus, patch.object(reddit_pm_delivery, 'logMessage'):
            reddit_pm_delivery.sendRoundupLinksToUserSynchronously('reader')
        renderBody.assert_called_once()
        renderSubject.assert_called_once()
        sendMessage.assert_called_once_with('reader', 'rendered subject', 'rendered body')
        updateStatus.assert_called_once_with(51, RoundupStatus.SUPER_GOOD)

    def testEmailEmptyRoundupMarksStatusEmpty(self):

        class Config:
            username = 'reader@example.com'
            subreddit = 'emptysub'
            delivery_method = Const.DeliveryMethod.EMAIL
        with patch('roundup.create_and_send_roundup.dbe.executeSqlFetchOne', return_value=('EMAIL',)), patch('roundup.create_and_send_roundup.message_db_helper.logSentMessage') as logSentMessage, patch('roundup.create_and_send_roundup.updateRoundupStatus') as updateRoundupStatus, patch('roundup.create_and_send_roundup.post_to_reddit.sendMessageToRedditor') as sendMessage:
            sendRoundup('Your Weekly /r/emptysub Roundup', {}, Config.username, Config, Const.MailFrequency.WEEKLY, roundup_id=123)
        logSentMessage.assert_called_once_with(Config.username, 'empty Your Weekly /r/emptysub Roundup')
        updateRoundupStatus.assert_called_once_with(123, RoundupStatus.EMPTY)
        sendMessage.assert_not_called()

    def testEmailNonEmptyRoundupDoesNotSendRedditMessage(self):

        class Config:
            username = 'reader@example.com'
            subreddit = 'activesub'
            delivery_method = Const.DeliveryMethod.EMAIL
        matcher = Mock()
        with patch('roundup.create_and_send_roundup.dbe.executeSqlFetchOne', return_value=('EMAIL',)), patch('roundup.create_and_send_roundup.message_db_helper.logSentMessage') as logSentMessage, patch('roundup.create_and_send_roundup.updateRoundupStatus') as updateRoundupStatus, patch('roundup.create_and_send_roundup.post_to_reddit.sendMessageToRedditor') as sendMessage:
            sendRoundup('Your Weekly /r/activesub Roundup', {matcher: 'roundup body'}, Config.username, Config, Const.MailFrequency.WEEKLY, roundup_id=124)
        logSentMessage.assert_not_called()
        updateRoundupStatus.assert_not_called()
        matcher.getRoundupTextForEmail.assert_not_called()
        sendMessage.assert_not_called()


if __name__ == "__main__":
    unittest.main()
