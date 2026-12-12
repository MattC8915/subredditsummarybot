import os
import unittest
from unittest.mock import Mock, patch

from tests.import_stubs import importWithSummarybotStubs

gather = importWithSummarybotStubs("roundup.gather_posts")
handler = importWithSummarybotStubs("util.logging.exception_handler")


class ExceptionStatsTest(unittest.TestCase):
    def testJobAndHandledEventAreRecorded(self):
        session = Mock()
        with patch.dict(os.environ, {"JOB_NAME": "summarybot/weeklymail"}), \
                patch.object(handler, "getAlchemySession", return_value=session), \
                patch.object(handler, "getStatsForCategory", return_value=None):
            handler.logDbException(KeyError, handledRateLimit=True)
        row = session.merge.call_args.args[0]
        self.assertEqual("<class 'KeyError'> | job=summarybot/weeklymail | event=handled_rate_limit",
                         row.identifier)
        self.assertEqual(1, row.value)
        session.commit.assert_called_once()

    def testStatsConnectionFailureDoesNotEscape(self):
        with patch.object(handler, "getAlchemySession", side_effect=RuntimeError("offline")):
            handler.logDbException(KeyError)

    def testOrdinaryExceptionUsesModeWithoutHandledMarker(self):
        session = Mock()
        with patch.dict(os.environ, {"JOB_NAME": ""}), \
                patch.object(handler, "getCurrentMode", return_value="weeklymail"), \
                patch.object(handler, "getAlchemySession", return_value=session), \
                patch.object(handler, "getStatsForCategory", return_value=None):
            handler.logDbException(KeyError)
        self.assertEqual("<class 'KeyError'> | job=weeklymail",
                         session.merge.call_args.args[0].identifier)

    def testRetryRecordsOnceAndPreservesSleep(self):
        with patch.object(gather.log, "logDbException") as record, \
                patch.object(gather.time, "sleep") as sleep:
            gather.recoverFrom429(Exception("RATELIMIT: Take a break for 12 seconds"))
        record.assert_called_once_with(Exception, handledRateLimit=True)
        sleep.assert_called_once_with(24)

    def testNonRateLimitIsNotRecordedAsHandled(self):
        with patch.object(gather.log, "logDbException") as record:
            with self.assertRaises(ValueError):
                gather.recoverFrom429(ValueError("invalid"))
        record.assert_not_called()


if __name__ == "__main__":
    unittest.main()
