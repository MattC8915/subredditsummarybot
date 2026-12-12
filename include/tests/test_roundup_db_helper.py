import datetime
import importlib
import sys
import types
import unittest
from unittest.mock import Mock


class Config:
    config_id = 42
    username = "reader@example.com"
    subreddit = "python"
    frequency = types.SimpleNamespace(value="weekly")
    delivery_method = "EMAIL"


class RoundupDbHelperTest(unittest.TestCase):
    def setUp(self):
        self.dbExecute = types.ModuleType("db.db_execute")
        self.dbExecute.getInsertStatement = Mock(return_value="INSERT ROUNDUP")
        self.dbExecute.executeSqlFetchOne = Mock(side_effect=[None, (901,)])
        self.dbExecute.executeSql = Mock()
        self.dbExecute.doMogrify = Mock(return_value="")

        self.messageDbHelper = types.ModuleType("db.message_db_helper")
        self.postToReddit = types.ModuleType("reddit.post_to_reddit")
        self.notify = types.ModuleType("util.logging.notify")
        self.notify.notifyError = Mock()

        self.originalModules = {}
        replacements = {
            "db.db_execute": self.dbExecute,
            "db.message_db_helper": self.messageDbHelper,
            "reddit.post_to_reddit": self.postToReddit,
            "util.logging.notify": self.notify,
        }
        for name, module in replacements.items():
            self.originalModules[name] = sys.modules.get(name)
            sys.modules[name] = module

        sys.modules.pop("db.roundup_db_helper", None)
        self.helper = importlib.import_module("db.roundup_db_helper")
        self.helper.dbe = self.dbExecute

    def tearDown(self):
        sys.modules.pop("db.roundup_db_helper", None)
        for name, module in self.originalModules.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def testEmailRoundupUsesIntendedDateAndImmutableConfigId(self):
        deliveryDate = datetime.date(2026, 7, 19)

        roundupId = self.helper.persistRoundupPosts({}, Config(), deliveryDate=deliveryDate)

        self.assertEqual(901, roundupId)
        insertColumns = self.dbExecute.getInsertStatement.call_args.args[1]
        self.assertIn("delivery_config_id", insertColumns)
        insertData = self.dbExecute.executeSqlFetchOne.call_args_list[-1].args[1]
        self.assertEqual(deliveryDate, insertData[0])
        self.assertEqual(Config.config_id, insertData[-1])

    def testIncompleteEmailRoundupIsResumed(self):
        self.dbExecute.executeSqlFetchOne.side_effect = [(777, None)]

        roundupId = self.helper.persistRoundupPosts(
            {}, Config(), deliveryDate=datetime.date(2026, 7, 19)
        )

        self.assertEqual(777, roundupId)
        self.dbExecute.getInsertStatement.assert_not_called()

    def testConcurrentEmailRoundupInsertResumesWinningRow(self):
        self.dbExecute.getInsertStatement.return_value = "INSERT ROUNDUP RETURNING id"
        self.dbExecute.executeSqlFetchOne.side_effect = [None, None, (777, None)]

        roundupId = self.helper.persistRoundupPosts(
            {}, Config(), deliveryDate=datetime.date(2026, 7, 19)
        )

        self.assertEqual(777, roundupId)
        insertQuery = self.dbExecute.executeSqlFetchOne.call_args_list[1].args[0]
        self.assertIn("ON CONFLICT DO NOTHING RETURNING id", insertQuery)

    def testCompletedEmailRoundupRemainsImmutable(self):
        completedAt = datetime.datetime(2026, 7, 19, 22, 0, tzinfo=datetime.timezone.utc)
        self.dbExecute.executeSqlFetchOne.side_effect = [(777, completedAt)]

        roundupId = self.helper.persistRoundupPosts(
            {Mock(): [Mock()]}, Config(), deliveryDate=datetime.date(2026, 7, 19)
        )

        self.assertEqual(777, roundupId)
        self.dbExecute.executeSql.assert_not_called()

    def testCompletionMarkerIsWriteOnce(self):
        self.helper.markRoundupCompleted(777)

        query, data = self.dbExecute.executeSql.call_args.args
        self.assertIn("completed_at = CURRENT_TIMESTAMP", query)
        self.assertIn("completed_at IS NULL", query)
        self.assertEqual((777,), data)

    def testEmailPostInsertLocksAndRechecksRoundupIsIncomplete(self):
        matcher = Mock()
        matcher.matcher_id = 12
        post = Mock()
        post.is_comment = False
        post.url = "https://example.com"
        post.getPostId.return_value = "post-1"
        post.getCommentId.return_value = None
        self.dbExecute.executeSqlFetchOne.side_effect = [(777, None)]
        self.dbExecute.doMogrify.return_value = "(777,'post-1',NULL,12,false)"

        self.helper.persistRoundupPosts(
            {matcher: [post]}, Config(), deliveryDate=datetime.date(2026, 7, 19)
        )

        query = self.dbExecute.executeSql.call_args.args[0]
        self.assertIn("completed_at IS NULL FOR UPDATE", query)
        self.assertIn("JOIN open_roundup", query)

    def testRoundupPostInsertTakesSharedCleanupLifecycleLock(self):
        matcher = Mock()
        matcher.matcher_id = 12
        post = Mock()
        post.is_comment = False
        post.url = "https://example.com"
        post.getPostId.return_value = "post-1"
        post.getCommentId.return_value = None
        self.dbExecute.executeSqlFetchOne.side_effect = [(777,)]
        self.dbExecute.doMogrify.return_value = "(777,'post-1',NULL,12,false)"

        self.helper.persistRoundupPosts({matcher: [post]}, Config())

        query = self.dbExecute.executeSql.call_args.args[0]
        self.assertIn("pg_advisory_xact_lock_shared", query)
        self.assertIn("CROSS JOIN cleanup_lock", query)


if __name__ == "__main__":
    unittest.main()
