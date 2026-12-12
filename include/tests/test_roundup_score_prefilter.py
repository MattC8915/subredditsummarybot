import types
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from tests.import_stubs import importWithTemporaryStubs


def stubModule(name, **attributes):
    module = types.ModuleType(name)
    for attribute, value in attributes.items():
        setattr(module, attribute, value)
    return module


configUtil = stubModule(
    "config_util.config_util",
    sort_matchers=lambda matchers: sorted(matchers, key=lambda matcher: matcher.priority),
)
matcherDbHelper = stubModule("db.matcher_db_helper")
messageDbHelper = stubModule("db.message_db_helper")
premadeConfigDbHelper = stubModule("db.premade_config_db_helper")
dbExecute = stubModule("db.db_execute")
openSearch = stubModule("db.open_search")
roundupDbHelper = stubModule(
    "db.roundup_db_helper",
    markRoundupCompleted=lambda *args, **kwargs: None,
    persistRoundupPosts=lambda *args, **kwargs: None,
    updateRoundupStatus=lambda *args, **kwargs: None,
)
redditPmDelivery = stubModule("roundup.reddit_pm_delivery")
userConfigDbHelper = stubModule("db.user_config_db_helper")
dbGetPosts = stubModule("db.db_get_posts")
emailUtil = stubModule(
    "emails.email_util",
    sendEmail=lambda *args, **kwargs: None,
    getAllVerifiedEmails=lambda: set(),
)
configModels = stubModule("model.config_models", ModeratorConfig=type("ModeratorConfig", (), {}))
redditEntities = stubModule("model.reddit_entities", Post=type("Post", (), {}))
postToReddit = stubModule("reddit.post_to_reddit")
gatherPosts = stubModule("roundup.gather_posts")
musicMirrors = stubModule(
    "roundup.music_mirrors",
    getMirrorsForPosts=lambda *args, **kwargs: {},
    sort_mirrors=lambda *args, **kwargs: 0,
)
scoreRefresh = stubModule("roundup.score_refresh", refreshPostScores=Mock())
commands = stubModule("top_level_commands.commands")
topLevelCommands = stubModule("top_level_commands", commands=commands)
log = SimpleNamespace(logMessage=lambda *args, **kwargs: None, logException=lambda *args, **kwargs: None)
utilLogging = stubModule("util.logging", log=log)
miscUtil = stubModule("util.misc_util", get_last_x_days=lambda *args, **kwargs: [])

roundup = importWithTemporaryStubs("roundup.create_and_send_roundup", {
    "config_util.config_util": configUtil,
    "db.matcher_db_helper": matcherDbHelper,
    "db.message_db_helper": messageDbHelper,
    "db.premade_config_db_helper": premadeConfigDbHelper,
    "db.db_execute": dbExecute,
    "db.open_search": openSearch,
    "db.roundup_db_helper": roundupDbHelper,
    "roundup.reddit_pm_delivery": redditPmDelivery,
    "db.user_config_db_helper": userConfigDbHelper,
    "db.db_get_posts": dbGetPosts,
    "emails.email_util": emailUtil,
    "model.config_models": configModels,
    "model.reddit_entities": redditEntities,
    "reddit.post_to_reddit": postToReddit,
    "roundup.gather_posts": gatherPosts,
    "roundup.music_mirrors": musicMirrors,
    "roundup.score_refresh": scoreRefresh,
    "top_level_commands": topLevelCommands,
    "top_level_commands.commands": commands,
    "util.logging": utilLogging,
    "util.misc_util": miscUtil,
})

attachPersistedParentPostsForComments = roundup.attachPersistedParentPostsForComments
attachParentsForScorePrefilter = roundup.attachParentsForScorePrefilter
findMatchesAndCreateRoundup = roundup.findMatchesAndCreateRoundup
loadMatcherBundles = roundup.loadMatcherBundles
matcherMatchesPost = roundup.matcherMatchesPost
matcherMatchesPostCategory = roundup.matcherMatchesPostCategory
selectScoreRefreshCandidates = roundup.selectScoreRefreshCandidates
Const = roundup.Const


def makePost(post_id, title, score=1, flair="other"):
    return SimpleNamespace(
        id=post_id,
        is_comment=False,
        score=score,
        url=f"https://example.com/{post_id}",
        title=title,
        link_flair_text=flair,
        selftext="body",
    )


def makeComment(comment_id, body, parent_title="parent", score=1, top_level=True):
    return SimpleNamespace(
        id=comment_id,
        is_comment=True,
        is_top_level_comment=top_level,
        score=score,
        body=body,
        parent_post_id="t3_parent",
        parent_url="https://example.com/parent",
        parent_title=parent_title,
        parent_flair="discussion",
    )


def makeMatcher(matcher_type, keyword_type=None, expected=None, catch_all=False):
    matcher = Mock()
    matcher.priority = 1
    matcher.matcher_type = matcher_type
    matcher.category = None if catch_all else object()
    if catch_all:
        matcher.matches.side_effect = AssertionError("catch-all should not evaluate a category")
    else:
        matcher.matches.side_effect = lambda fields: expected in (fields.get(keyword_type) or "")
    return matcher


class ScoreRefreshCandidateTest(unittest.TestCase):
    def testSelectiveBundlesUnionMatchesAndDeduplicateInInputOrder(self):
        kanyeMatcher = makeMatcher(Const.MatcherType.POST, Const.KeywordType.TITLE, "Kanye")
        newsMatcher = makeMatcher(Const.MatcherType.POST, Const.KeywordType.FLAIR, "news")
        first = makePost("one", "Kanye release")
        second = makePost("two", "Other release", flair="news")
        duplicateSecond = makePost("two", "Duplicate")
        third = makePost("three", "No match")

        candidates = selectScoreRefreshCandidates(
            [first, second, duplicateSecond, third],
            [([kanyeMatcher], []), ([newsMatcher], [])],
            False,
        )

        self.assertEqual(["one", "two"], [post.id for post in candidates])

    def testCatchAllWidensOnlyItsEntityType(self):
        catchAllPost = makeMatcher(Const.MatcherType.POST, catch_all=True)
        selectiveComment = makeMatcher(Const.MatcherType.COMMENT, Const.KeywordType.COMMENT, "match")
        posts = [makePost("one", "first"), makePost("two", "second")]
        comments = [makeComment("c1", "match this"), makeComment("c2", "skip this")]
        bundles = [([catchAllPost, selectiveComment], [])]

        postCandidates = selectScoreRefreshCandidates(posts, bundles, False)
        commentCandidates = selectScoreRefreshCandidates(comments, bundles, True)

        self.assertEqual(["one", "two"], [post.id for post in postCandidates])
        self.assertEqual(["c1"], [comment.id for comment in commentCandidates])

    def testCategoryPredicateIncludesRemovedObjectButFinalMatchExcludesIt(self):
        matcher = makeMatcher(Const.MatcherType.POST, Const.KeywordType.TITLE, "match")
        removed = makePost("removed", "match", Const.REMOVED_SUBMISSION_SCORE)

        self.assertTrue(matcherMatchesPostCategory(removed, matcher))
        self.assertFalse(matcherMatchesPost(removed, matcher))
        self.assertEqual(
            [removed],
            selectScoreRefreshCandidates([removed], [([matcher], [])], False),
        )

    def testCommentPredicateUsesPersistedParentAndBodyFields(self):
        parentMatcher = makeMatcher(Const.MatcherType.COMMENT, Const.KeywordType.TITLE, "parent")
        bodyMatcher = makeMatcher(Const.MatcherType.COMMENT, Const.KeywordType.COMMENT, "needle")
        parentMatch = makeComment("c1", "other", parent_title="parent headline")
        bodyMatch = makeComment("c2", "needle here", parent_title="other")
        nestedMatch = makeComment("c3", "needle here", top_level=False)

        candidates = selectScoreRefreshCandidates(
            [parentMatch, bodyMatch, nestedMatch],
            [([parentMatcher, bodyMatcher], [])],
            True,
        )

        self.assertEqual(["c1", "c2"], [comment.id for comment in candidates])

    def testPrefilterFailureFallsBackToCompleteEntitySet(self):
        matcher = makeMatcher(Const.MatcherType.POST, Const.KeywordType.TITLE, "unused")
        matcher.matches.side_effect = RuntimeError("bad category")
        posts = [makePost("one", "first"), makePost("two", "second")]

        with patch.object(roundup.log, "logException") as logException:
            candidates = selectScoreRefreshCandidates(posts, [([matcher], [])], False)

        self.assertEqual(posts, candidates)
        logException.assert_called_once()

    def testDisabledPrefilterReturnsCompleteEntitySet(self):
        matcher = makeMatcher(Const.MatcherType.POST, Const.KeywordType.TITLE, "first")
        posts = [makePost("one", "first"), makePost("two", "second")]

        with patch.object(Const, "SCORE_REFRESH_PREFILTER_ENABLED", False, create=True):
            candidates = selectScoreRefreshCandidates(posts, [([matcher], [])], False)

        self.assertEqual(posts, candidates)

    def testAllFourFeatureFlagCombinationsRemainIndependent(self):
        from roundup.score_refresh import ScoreRefreshSession

        matcher = makeMatcher(Const.MatcherType.POST, Const.KeywordType.TITLE, "keep")
        posts = [makePost("keep", "keep"), makePost("drop", "other")]
        for post in posts:
            post.shouldUpdateScore = lambda: True

        for prefilterEnabled in (False, True):
            for coordinationEnabled in (False, True):
                with self.subTest(prefilter=prefilterEnabled,
                                  coordination=coordinationEnabled):
                    claimCalls = []
                    fetchCalls = []
                    conditionalSaveCalls = []

                    def acquireClaims(entityType, claimTokens, timeoutSeconds=None):
                        claimCalls.append((entityType, list(claimTokens)))
                        return {
                            "acquired": {
                                redditId: {"ownerToken": token}
                                for redditId, token in claimTokens.items()
                            },
                            "contended": [],
                            "unattempted": [],
                        }

                    def runFencedPersistence(entityType, claimTokens, callback,
                                             timeoutSeconds=None):
                        result = callback(dict(claimTokens), timeoutSeconds or 20)
                        return {
                            "result": result,
                            "finalized": list(claimTokens),
                            "expired": [],
                        }

                    claimStore = SimpleNamespace(
                        acquireClaims=acquireClaims,
                        releaseClaims=lambda entityType, claimTokens: list(claimTokens),
                        runFencedPersistence=runFencedPersistence,
                        close=lambda: None,
                    )

                    def fetch(ids, these_are_comments=False, persist=True):
                        fetchCalls.append((list(ids), these_are_comments, persist))
                        return [SimpleNamespace(
                            id=redditId.replace("t3_", ""),
                            shouldUpdateScore=lambda: False,
                        ) for redditId in ids]

                    def load(ids, index, requestTimeout=None):
                        return {"documents": {}, "missingIds": list(ids)}

                    def save(postList, index, baselines, requestTimeout=20):
                        conditionalSaveCalls.append([post.id for post in postList])
                        return [
                            {"id": post.id, "outcome": "persisted", "status": 200}
                            for post in postList
                        ]

                    session = ScoreRefreshSession(
                        claimStore=claimStore,
                        coordinationEnabled=coordinationEnabled,
                        redditFetcher=fetch,
                        realtimeLoader=load,
                        conditionalSaver=save,
                    )
                    with patch.object(
                        Const, "SCORE_REFRESH_PREFILTER_ENABLED", prefilterEnabled, create=True
                    ):
                        candidates = selectScoreRefreshCandidates(
                            posts, [([matcher], [])], False
                        )
                        result = session.refresh(candidates, False)

                    expectedIds = ["keep"] if prefilterEnabled else ["keep", "drop"]
                    self.assertEqual(expectedIds, [post.id for post in result])
                    self.assertEqual(
                        [f"t3_{redditId}" for redditId in expectedIds],
                        fetchCalls[0][0],
                    )
                    self.assertEqual(not coordinationEnabled, fetchCalls[0][2])
                    if coordinationEnabled:
                        self.assertEqual([expectedIds], [call[1] for call in claimCalls])
                        self.assertEqual([expectedIds], conditionalSaveCalls)
                    else:
                        self.assertEqual([], claimCalls)
                        self.assertEqual([], conditionalSaveCalls)


class MatcherBundleLoadingTest(unittest.TestCase):

    def testLoadsAndSortsEachBundleOnceWhileIsolatingFailure(self):
        first = SimpleNamespace(config_id=1, subreddit='HipHopHeads', username='one')
        broken = SimpleNamespace(config_id=2, subreddit='hiphopheads', username='two')
        lowPriority = SimpleNamespace(priority=2)
        highPriority = SimpleNamespace(priority=1)
        with patch.object(roundup.mdbh, 'getMatchersAndCategoriesForSubreddit', side_effect=[([lowPriority, highPriority], ['category']), RuntimeError('bad bundle')], create=True) as getBundles, patch.object(roundup.log, 'logException') as logException:
            loaded = loadMatcherBundles([first, broken], Const.MailFrequency.WEEKLY)
        self.assertEqual([(first, ([highPriority, lowPriority], ['category']))], loaded)
        self.assertEqual([call('HipHopHeads', 'one', 1), call('hiphopheads', 'two', 2)], getBundles.call_args_list)
        logException.assert_called_once()

    def testSuppliedBundleIsReusedForFinalEvaluation(self):
        config = SimpleNamespace(config_id=1, subreddit='hiphopheads', username='reader', delivery_method=Const.DeliveryMethod.REDDIT)
        suppliedBundle = ([], ['category'])
        with patch.object(roundup.mdbh, 'getMatchersAndCategoriesForSubreddit', create=True) as getBundle, patch.object(roundup, 'persistRoundupPosts', return_value=123):
            result = findMatchesAndCreateRoundup(config, [], [], matcherBundle=suppliedBundle)
        self.assertEqual(({}, 123), result)
        getBundle.assert_not_called()


class CreateRoundupsPrefilterIntegrationTest(unittest.TestCase):

    def testAggregatesLoadedBundlesAndPassesSnapshotsToFinalMatching(self):
        firstConfig = SimpleNamespace(config_id=1, subreddit='HipHopHeads', username='one', delivery_method=Const.DeliveryMethod.REDDIT)
        secondConfig = SimpleNamespace(config_id=2, subreddit='hiphopheads', username='two', delivery_method=Const.DeliveryMethod.REDDIT)
        firstMatcher = makeMatcher(Const.MatcherType.POST, Const.KeywordType.TITLE, 'first')
        secondMatcher = makeMatcher(Const.MatcherType.POST, Const.KeywordType.TITLE, 'second')
        posts = [makePost('one', 'first'), makePost('two', 'second'), makePost('three', 'other')]
        dbGetPosts.getPostsFromDb = Mock(return_value=posts)
        gatherPosts.sortSubreddits = Mock(return_value=['hiphopheads'])
        with patch.object(roundup.message_db_helper, 'getUsersThatHaveBeenMessagedToday', return_value={}, create=True), patch.object(roundup.premade_config_db_helper, 'getAllPremadeConfigIds', return_value=[], create=True), patch.object(roundup, 'getAllVerifiedEmails', return_value=set()), patch.object(roundup.mdbh, 'getMatchersAndCategoriesForSubreddit', side_effect=[([firstMatcher], ['first category']), ([secondMatcher], ['second category'])], create=True) as getBundles, patch.object(roundup.db, 'db_get_posts', dbGetPosts, create=True), patch.object(roundup, 'get_last_x_days', return_value=[SimpleNamespace()]), patch.object(roundup, 'renderRoundupSubject', return_value='subject'), patch.object(roundup, 'updatePostScores', side_effect=lambda candidates, _, **kwargs: candidates) as updateScores, patch.object(roundup, 'findMatchesAndCreateRoundup', return_value=({}, 123)) as createOne, patch.object(roundup, 'sendRoundup'):
            roundup.createRoundups([firstConfig, secondConfig], Const.MailFrequency.WEEKLY)
        self.assertEqual(2, getBundles.call_count)
        self.assertEqual(['one', 'two'], [post.id for post in updateScores.call_args_list[0].args[0]])
        self.assertEqual([], updateScores.call_args_list[1].args[0])
        self.assertEqual(2, createOne.call_count)
        self.assertEqual(([firstMatcher], ['first category']), createOne.call_args_list[0].kwargs['matcherBundle'])
        self.assertEqual(([secondMatcher], ['second category']), createOne.call_args_list[1].kwargs['matcherBundle'])

    def testAllFailedBundlesSkipObjectQueriesAndRefresh(self):
        config = SimpleNamespace(config_id=1, subreddit='hiphopheads', username='one', delivery_method=Const.DeliveryMethod.REDDIT)
        dbGetPosts.getPostsFromDb = Mock()
        gatherPosts.sortSubreddits = Mock(return_value=[])
        with patch.object(roundup.message_db_helper, 'getUsersThatHaveBeenMessagedToday', return_value={}, create=True), patch.object(roundup.premade_config_db_helper, 'getAllPremadeConfigIds', return_value=[], create=True), patch.object(roundup, 'getAllVerifiedEmails', return_value=set()), patch.object(roundup.mdbh, 'getMatchersAndCategoriesForSubreddit', side_effect=RuntimeError('bad bundle'), create=True), patch.object(roundup.log, 'logException'), patch.object(roundup.db, 'db_get_posts', dbGetPosts, create=True), patch.object(roundup, 'get_last_x_days', return_value=[]), patch.object(roundup, 'updatePostScores') as updateScores:
            roundup.createRoundups([config], Const.MailFrequency.WEEKLY)
        dbGetPosts.getPostsFromDb.assert_not_called()
        updateScores.assert_not_called()


class PersistedParentAttachmentTest(unittest.TestCase):
    def testUsesLoadedAndOpenSearchParentsWithoutRedditFallback(self):
        comment = makeComment("c1", "body", parent_title=None)
        loadedParent = makePost("other", "other")
        osParent = makePost("parent", "stored parent")

        with patch.object(
            roundup.open_search, "attachParentPostsForComments",
            create=True,
        ) as attach:
            attachPersistedParentPostsForComments([comment], [loadedParent])

        attach.assert_called_once_with(
            [comment], [loadedParent], 5, allowRedditFallback=False
        )

    def testDisabledPrefilterRestoresLegacyRedditParentFallback(self):
        comment = makeComment("c1", "body", parent_title=None)
        parent = makePost("parent", "parent")

        with patch.object(
            Const, "SCORE_REFRESH_PREFILTER_ENABLED", False, create=True
        ), patch.object(
            roundup.open_search, "attachParentPostsForComments", create=True
        ) as attach:
            result = attachParentsForScorePrefilter([comment], [parent])

        attach.assert_called_once_with([comment], [parent])
        self.assertTrue(result)

    def testDisabledPrefilterPreservesParentLookupException(self):
        comment = makeComment("c1", "body", parent_title=None)

        with patch.object(
            Const, "SCORE_REFRESH_PREFILTER_ENABLED", False, create=True
        ), patch.object(
            roundup.open_search, "attachParentPostsForComments",
            side_effect=RuntimeError("parent lookup failed"), create=True,
        ):
            with self.assertRaisesRegex(RuntimeError, "parent lookup failed"):
                attachParentsForScorePrefilter([comment], [])

    def testEnabledPrefilterUsesPersistedOnlyParentPolicy(self):
        comment = makeComment("c1", "body", parent_title=None)

        with patch.object(
            Const, "SCORE_REFRESH_PREFILTER_ENABLED", True, create=True
        ), patch.object(
            roundup, "attachPersistedParentPostsForComments"
        ) as attach:
            result = attachParentsForScorePrefilter([comment], [])

        attach.assert_called_once_with([comment], [])
        self.assertTrue(result)

    def testEnabledPrefilterFailsOpenOnParentLookupException(self):
        comment = makeComment("c1", "body", parent_title=None)

        with patch.object(
            Const, "SCORE_REFRESH_PREFILTER_ENABLED", True, create=True
        ), patch.object(
            roundup, "attachPersistedParentPostsForComments",
            side_effect=RuntimeError("parent lookup failed"),
        ), patch.object(roundup.log, "logException") as logException:
            result = attachParentsForScorePrefilter([comment], [])

        self.assertFalse(result)
        logException.assert_called_once()


if __name__ == "__main__":
    unittest.main()
