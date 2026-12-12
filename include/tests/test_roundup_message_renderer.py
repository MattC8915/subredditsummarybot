import datetime
import unittest
from unittest.mock import patch

from roundup import roundup_message_renderer as renderer
from util import Const


class Matcher:

    def __init__(self, priority, title):
        self.priority = priority
        self.title = title

    def getRoundupText(self):
        return self.title + ''


class Config:
    subreddit = "python"


class SentRoundup:
    def __init__(self, roundupId, subreddit, frequency):
        self.roundup_id = roundupId
        self.subreddit = subreddit
        self.frequency = frequency


class RoundupMessageRendererTest(unittest.TestCase):

    def setUp(self):
        support = patch.dict("os.environ", {"SUMMARYBOT_SUPPORT_SUBREDDIT": ""})
        support.start()
        self.addCleanup(support.stop)

    def testNormalDailyBodyMatchesCharacterizedOutput(self):
        firstMatcher = Matcher(2, 'second')
        secondMatcher = Matcher(1, 'first')
        body = renderer.renderRoundupBody({firstMatcher: ' body two', secondMatcher: ' body one'}, Config(), Const.MailFrequency.DAILY, [datetime.date(2026, 9, 21)], roundupId=42)
        self.assertEqual(f'You can also view this roundup on my site: {Const.getBaseUrl()}/roundups/42\n\n**Monday, September 21 2026**\n\nfirst body one\n\n&nbsp;\n\nsecond body two\n\n&nbsp;\n\n[Reply to this message with `weekly` to get weekly recaps instead]\n\n[Reply to this message with `delete` to stop getting all roundups]\n\n[Reply to this message with `delete python` to stop getting this roundup]', body)

    def testWeeklyBodyAndExplicitPostfixMatchCharacterizedOutput(self):
        matcher = Matcher(1, 'heading')
        days = [datetime.date(2026, 9, 15) + datetime.timedelta(days=offset) for offset in range(7)]
        body = renderer.renderRoundupBody({matcher: ' body'}, Config(), Const.MailFrequency.WEEKLY, days, roundupId=43, postfix='custom postfix')
        self.assertEqual(f'You can also view this roundup on my site: {Const.getBaseUrl()}/roundups/43\n\n**Tuesday, September 15 - Monday, September 21, 2026**\n\nheading body\n\n&nbsp;\n\ncustom postfix', body)

    def testNormalSubjectMatchesExistingDailyAndWeeklyFormatting(self):
        self.assertEqual('Your Daily /r/python Roundup for Monday, September 21 2026', renderer.renderRoundupSubject(Const.MailFrequency.DAILY, 'python', datetime.date(2026, 9, 21)))
        self.assertEqual('Your Weekly /r/python Roundup for the week of September 15 - September 21, 2026', renderer.renderRoundupSubject(Const.MailFrequency.WEEKLY, 'python', datetime.date(2026, 9, 15)))

    def testLongLinkBodyMatchesCharacterizedOutput(self):
        self.assertEqual(f'####Customize this roundup or create roundups for any subreddit at {Const.getBaseUrl()}.\n\n\n\nI tried sending you a roundup, but it was too long for a single message. So I posted it here:\n\nhttps://reddit.com/r/test/comments/abc/roundup/\n\ncustom postfix', renderer.renderLongRoundupLinkBody('/r/test/comments/abc/roundup/', postfix='custom postfix'))

    def testRoundupLinksMessagePreservesSortingAndPluralization(self):
        message = renderer.renderRoundupLinksMessage([SentRoundup(2, 'zebra', 'weekly'), SentRoundup(1, 'alpha', 'daily')])
        self.assertEqual(f'Your roundups are ready. You can view them here:\n\n\n\n[alpha daily]({Const.getBaseUrl()}/roundups/1)\n\n\n\n[zebra weekly]({Const.getBaseUrl()}/roundups/2)\n\n\n\nTo stop receiving any of these roundups reply with `delete subredditName`', message)

    def testEmptyRoundupHasNoBody(self):
        self.assertIsNone(renderer.renderRoundupBody({}, Config(), Const.MailFrequency.DAILY, [datetime.date(2026, 9, 21)], roundupId=44))


if __name__ == "__main__":
    unittest.main()
