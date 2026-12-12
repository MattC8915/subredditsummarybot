import unittest
from unittest.mock import Mock, call, patch

from reddit import post_to_reddit
from util.Const import RoundupStatus


class SynchronousRedditPmCompatibilityTest(unittest.TestCase):
    def testReadRotationExcludesUnavailableAccounts(self):
        reader = object()
        with patch.object(post_to_reddit, "getReaderReddit", return_value=reader), patch.object(post_to_reddit, "getSummarybotReddit", side_effect=AssertionError("sender used for reads")):
            self.assertEqual([reader], post_to_reddit.getAllRedditObjects())

    def testAcceptedSendPreservesStatusAndSentMessageWrites(self):
        redditor = Mock()
        reddit = Mock()
        reddit.redditor.return_value = redditor

        with patch.object(post_to_reddit, "allowSend", return_value=True), \
                patch.object(post_to_reddit, "getSummarybotReddit", return_value=reddit), \
                patch.object(post_to_reddit, "updateRoundupStatus") as updateStatus, \
                patch.object(post_to_reddit.message_db_helper, "logSentMessage") as logSent, \
                patch.object(post_to_reddit, "logMessage"):
            sent = post_to_reddit.sendMessageToRedditor(
                "reader", "subject", "body", roundup_id=91
            )

        self.assertTrue(sent)
        reddit.redditor.assert_called_once_with("reader")
        redditor.message.assert_called_once_with("subject", "body")
        updateStatus.assert_called_once_with(91, RoundupStatus.GOOD)
        logSent.assert_called_once_with("reader", "subject")

    def testTerminalSendPreservesLegacyTerminalAndOrdinaryMarkers(self):
        redditor = Mock()
        redditor.message.side_effect = Exception("USER_DOESNT_EXIST")
        reddit = Mock()
        reddit.redditor.return_value = redditor

        with patch.object(post_to_reddit, "allowSend", return_value=True), \
                patch.object(post_to_reddit, "getSummarybotReddit", return_value=reddit), \
                patch.object(post_to_reddit, "updateRoundupStatus") as updateStatus, \
                patch.object(post_to_reddit.message_db_helper, "logSentMessage") as logSent, \
                patch.object(post_to_reddit, "logMessage"):
            sent = post_to_reddit.sendMessageToRedditor(
                "reader", "subject", "body", roundup_id=92
            )

        self.assertTrue(sent)
        updateStatus.assert_called_once_with(92, RoundupStatus.USER_NO_EXIST)
        self.assertEqual(
            [call("reader", "noexist subject"), call("reader", "subject")],
            logSent.call_args_list,
        )


if __name__ == "__main__":
    unittest.main()
