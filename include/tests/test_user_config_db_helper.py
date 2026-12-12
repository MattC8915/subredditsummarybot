import unittest
from unittest.mock import patch

from tests.import_stubs import importWithSummarybotStubs

user_config_db_helper = importWithSummarybotStubs("db.user_config_db_helper")


class UserConfigDbHelperTest(unittest.TestCase):
    @patch.object(user_config_db_helper.dbe, "executeSqlFetchOne")
    def testGetConfigIdsForUsernameUsesLowerEqualityForSingleResult(self, executeSqlFetchOne):
        executeSqlFetchOne.return_value = (123,)

        result = user_config_db_helper.getConfigIdsForUsername("Some_User%")

        self.assertEqual(123, result)
        query = executeSqlFetchOne.call_args[0][0]
        data = executeSqlFetchOne.call_args[0][1]
        self.assertIn("LOWER(username) = LOWER(%s)", query)
        self.assertNotIn("ilike", query.lower())
        self.assertEqual(("Some_User%",), data)

    @patch.object(user_config_db_helper.dbe, "executeSqlFetchAll")
    def testGetConfigIdsForUsernameUsesLowerEqualityForMultipleResults(self, executeSqlFetchAll):
        executeSqlFetchAll.return_value = [(123,), (456,)]

        result = user_config_db_helper.getConfigIdsForUsername("SomeUser", get_multiple=True)

        self.assertEqual([123, 456], result)
        query = executeSqlFetchAll.call_args[0][0]
        data = executeSqlFetchAll.call_args[0][1]
        self.assertIn("LOWER(username) = LOWER(%s)", query)
        self.assertNotIn("ilike", query.lower())
        self.assertEqual(("SomeUser",), data)

    @patch.object(user_config_db_helper, "logMessage")
    @patch.object(user_config_db_helper.dbe, "executeSqlFetchOne")
    def testGetConfigIdsForUsernameReturnsNoneWhenNoRows(self, executeSqlFetchOne, logMessage):
        executeSqlFetchOne.return_value = None

        result = user_config_db_helper.getConfigIdsForUsername("missing")

        self.assertIsNone(result)
        self.assertEqual(1, logMessage.call_count)


if __name__ == "__main__":
    unittest.main()
