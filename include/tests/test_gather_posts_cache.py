import unittest
from unittest.mock import patch

from tests.import_stubs import importWithSummarybotStubs

from util.Const import MatcherType

gather_posts = importWithSummarybotStubs("roundup.gather_posts")


class GatherPostsCacheTest(unittest.TestCase):
    def setUp(self):
        gather_posts.clearAllSubsCache()

    def tearDown(self):
        gather_posts.clearAllSubsCache()

    @patch.object(gather_posts.dbe, "executeSqlFetchAll")
    def testGetAllSubsCachesDbResultPerMatcherType(self, executeSqlFetchAll):
        executeSqlFetchAll.return_value = [("askreddit",), ("worldnews",)]

        first = gather_posts.getAllSubs(MatcherType.POST)
        second = gather_posts.getAllSubs(MatcherType.POST)

        self.assertEqual(["askreddit", "worldnews"], first)
        self.assertEqual(["askreddit", "worldnews"], second)
        self.assertEqual(1, executeSqlFetchAll.call_count)

    @patch.object(gather_posts.dbe, "executeSqlFetchAll")
    def testGetAllSubsUsesSeparateCachePerMatcherType(self, executeSqlFetchAll):
        executeSqlFetchAll.side_effect = [
            [("postsub",)],
            [("commentsub",)],
        ]

        postSubs = gather_posts.getAllSubs(MatcherType.POST)
        commentSubs = gather_posts.getAllSubs(MatcherType.COMMENT)
        cachedPostSubs = gather_posts.getAllSubs(MatcherType.POST)
        cachedCommentSubs = gather_posts.getAllSubs(MatcherType.COMMENT)

        self.assertEqual(["postsub"], postSubs)
        self.assertEqual(["commentsub"], commentSubs)
        self.assertEqual(["postsub"], cachedPostSubs)
        self.assertEqual(["commentsub"], cachedCommentSubs)
        self.assertEqual(2, executeSqlFetchAll.call_count)

    @patch.object(gather_posts, "sortSubreddits")
    @patch.object(gather_posts.dbe, "executeSqlFetchAll")
    def testGetAllSubsSortsFreshCopyOfCachedDbResult(self, executeSqlFetchAll, sortSubreddits):
        executeSqlFetchAll.return_value = [("b",), ("a",)]
        sortSubreddits.side_effect = lambda subs: sorted(subs)

        sortedSubs = gather_posts.getAllSubs(MatcherType.POST, sort_them=True)
        unsortedSubs = gather_posts.getAllSubs(MatcherType.POST)

        self.assertEqual(["a", "b"], sortedSubs)
        self.assertEqual(["b", "a"], unsortedSubs)
        self.assertEqual(1, executeSqlFetchAll.call_count)
        self.assertEqual(1, sortSubreddits.call_count)

    @patch.object(gather_posts.dbe, "executeSqlFetchAll")
    def testGetAllSubsReturnsCopies(self, executeSqlFetchAll):
        executeSqlFetchAll.return_value = [("askreddit",)]

        first = gather_posts.getAllSubs(MatcherType.POST)
        first.append("mutated")
        second = gather_posts.getAllSubs(MatcherType.POST)

        self.assertEqual(["askreddit"], second)


if __name__ == "__main__":
    unittest.main()
