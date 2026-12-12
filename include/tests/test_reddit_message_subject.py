import unittest

from db import message_db_helper
from reddit import handle_messages
from util.reddit_message_subject import getSubredditFromMessageSubject


class RedditMessageSubjectTest(unittest.TestCase):
    def testRoundupSubjectParsingHasOneNeutralOwner(self):
        cases = [
            ("Your Daily /r/Python Roundup", "python"),
            ("  >'Your Weekly /r/Music'<  ", "music"),
            ("unrelated subject", None),
        ]

        for subject, expected in cases:
            with self.subTest(subject=subject):
                self.assertEqual(expected, getSubredditFromMessageSubject(subject))
                self.assertEqual(expected, message_db_helper.getSubredditFromMessageSubject(subject))
                self.assertEqual(expected, handle_messages.getSubredditFromMessageSubject(subject))


if __name__ == "__main__":
    unittest.main()
