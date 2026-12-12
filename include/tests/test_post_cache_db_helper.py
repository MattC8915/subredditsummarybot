import unittest
from unittest.mock import patch

from tests.import_stubs import importWithSummarybotStubs

post_cache_db_helper = importWithSummarybotStubs("db.post_cache_db_helper")


class PostCacheDbHelperTest(unittest.TestCase):
    def setUp(self):
        post_cache_db_helper.clearNumberUsersForSubsCache()

    def tearDown(self):
        post_cache_db_helper.clearNumberUsersForSubsCache()

    @patch.object(post_cache_db_helper.db_execute, "executeSqlFetchAll")
    def testGetNumberUsersForSubsCachesDbResult(self, executeSqlFetchAll):
        executeSqlFetchAll.return_value = [("ASKREDDIT", 2), ("WORLDNEWS", 3)]

        first = post_cache_db_helper.getNumberUsersForSubs()
        second = post_cache_db_helper.getNumberUsersForSubs()

        self.assertEqual({"askreddit": 2, "worldnews": 3}, first)
        self.assertEqual({"askreddit": 2, "worldnews": 3}, second)
        self.assertEqual(1, executeSqlFetchAll.call_count)

    @patch.object(post_cache_db_helper.db_execute, "executeSqlFetchAll")
    def testGetNumberUsersForSubsReturnsCopies(self, executeSqlFetchAll):
        executeSqlFetchAll.return_value = [("ASKREDDIT", 2)]

        first = post_cache_db_helper.getNumberUsersForSubs()
        first["askreddit"] = 99
        second = post_cache_db_helper.getNumberUsersForSubs()

        self.assertEqual({"askreddit": 2}, second)


if __name__ == "__main__":
    unittest.main()
