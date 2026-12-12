import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from util import Const


class FakePost:
    def __init__(self, redditId, stale=True, score=0):
        self.id = redditId
        self.stale = stale
        self.score = score

    def shouldUpdateScore(self):
        return self.stale


class FakeClock:
    def __init__(self, now=0):
        self.now = now
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class FakeClaimStore:
    def __init__(self, acquireResults=None, fencedResults=None):
        self.acquireResults = list(acquireResults or [])
        self.fencedResults = list(fencedResults or [])
        self.acquireCalls = []
        self.releaseCalls = []
        self.fencedCalls = []
        self.closed = False

    def acquireClaims(self, entityType, claimTokens, timeoutSeconds=None):
        self.acquireCalls.append((entityType, dict(claimTokens), timeoutSeconds))
        if self.acquireResults:
            result = self.acquireResults.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        return {
            "acquired": {
                redditId: {"ownerToken": token}
                for redditId, token in claimTokens.items()
            },
            "contended": [],
            "unattempted": [],
        }

    def releaseClaims(self, entityType, claimTokens):
        self.releaseCalls.append((entityType, dict(claimTokens)))
        return list(claimTokens)

    def runFencedPersistence(self, entityType, claimTokens, callback, timeoutSeconds=None):
        claimTokens = dict(claimTokens)
        self.fencedCalls.append((entityType, claimTokens, timeoutSeconds))
        configured = {}
        if self.fencedResults:
            configured = self.fencedResults.pop(0)
            if isinstance(configured, Exception):
                raise configured
            activeIds = configured.get("activeIds", list(claimTokens))
            expired = configured.get("expired", [])
        else:
            activeIds = list(claimTokens)
            expired = []
        activeClaims = {redditId: claimTokens[redditId] for redditId in activeIds}
        callbackResult = callback(activeClaims, timeoutSeconds or 20) if activeClaims else None
        if configured.get("errorAfterCallback"):
            raise configured["errorAfterCallback"]
        return {
            "result": callbackResult,
            "finalized": activeIds,
            "expired": expired,
        }

    def close(self):
        self.closed = True


def claimResult(acquired=None, contended=None, unattempted=None):
    return {
        "acquired": acquired or {},
        "contended": contended or [],
        "unattempted": unattempted or [],
    }


class ScoreRefreshTest(unittest.TestCase):
    def setUp(self):
        from roundup import score_refresh
        self.scoreRefresh = score_refresh
        self.clock = FakeClock()
        self.tokenCounter = 0

    def nextToken(self):
        self.tokenCounter += 1
        return f"00000000-0000-0000-0000-{self.tokenCounter:012d}"

    @staticmethod
    def realtimeResult(fresh=None, stale=None, missing=None):
        documents = {}
        for post in fresh or []:
            documents[post.id] = {
                "object": post,
                "_seq_no": 10,
                "_primary_term": 2,
            }
        for post in stale or []:
            documents[post.id] = {
                "object": post,
                "_seq_no": 5,
                "_primary_term": 1,
            }
        return {"documents": documents, "missingIds": list(missing or [])}

    def makeSession(self, store=None, redditFetcher=None, realtimeLoader=None,
                    conditionalSaver=None, coordinationEnabled=True,
                    contentionSeconds=300):
        return self.scoreRefresh.ScoreRefreshSession(
            claimStore=store,
            coordinationEnabled=coordinationEnabled,
            redditFetcher=redditFetcher or (lambda *args, **kwargs: []),
            realtimeLoader=realtimeLoader or (
                lambda ids, index, requestTimeout=None:
                self.realtimeResult(missing=ids)
            ),
            conditionalSaver=conditionalSaver or (
                lambda posts, index, baselines, requestTimeout=20: [
                    {"id": post.id, "outcome": "persisted", "status": 200}
                    for post in posts
                ]
            ),
            monotonic=self.clock.monotonic,
            sleep=self.clock.sleep,
            tokenFactory=self.nextToken,
            contentionSeconds=contentionSeconds,
            pollIntervalSeconds=1,
        )

    def testDisabledAndForceRefreshUseLegacyPersistingPath(self):
        fresh = FakePost("fresh", stale=False)
        stale = FakePost("stale")
        redditCalls = []

        def fetch(ids, these_are_comments=False, persist=True):
            redditCalls.append((list(ids), these_are_comments, persist))
            return [FakePost(redditId.replace("t3_", ""), stale=False) for redditId in ids]

        disabled = self.makeSession(
            store=None, redditFetcher=fetch, coordinationEnabled=False
        )
        result = disabled.refresh([fresh, stale], False)
        self.assertEqual(["fresh", "stale"], [post.id for post in result])
        self.assertEqual([(["t3_stale"], False, True)], redditCalls)

        store = FakeClaimStore()
        forced = self.makeSession(store=store, redditFetcher=fetch)
        forced.refresh([fresh, stale], False, forceUpdate=True)
        self.assertEqual(["t3_fresh", "t3_stale"], redditCalls[-1][0])
        self.assertEqual([], store.acquireCalls)

    def testPostClaimRealtimeReloadReusesFreshDocument(self):
        stale = FakePost("same")
        fresh = FakePost("same", stale=False, score=99)
        store = FakeClaimStore()
        loadCalls = []

        def load(ids, index, requestTimeout=None):
            loadCalls.append((list(ids), requestTimeout))
            return self.realtimeResult(fresh=[fresh])

        session = self.makeSession(store=store, realtimeLoader=load)
        result = session.refresh([stale], False)

        self.assertEqual([fresh], result)
        self.assertEqual(1, len(store.acquireCalls))
        self.assertEqual(1, len(store.releaseCalls))
        self.assertEqual([], store.fencedCalls)
        self.assertEqual([(["same"], 20)], loadCalls)

    def testCommentRefreshUsesCommentNamespaceAndIndex(self):
        store = FakeClaimStore()
        fetchCalls = []
        saveCalls = []

        def fetch(ids, these_are_comments=False, persist=True):
            fetchCalls.append((list(ids), these_are_comments, persist))
            return [FakePost("comment", stale=False)]

        def save(posts, index, baselines, requestTimeout=20):
            saveCalls.append((index, dict(baselines)))
            return [{"id": "comment", "outcome": "persisted", "status": 200}]

        session = self.makeSession(
            store=store, redditFetcher=fetch, conditionalSaver=save
        )
        result = session.refresh([FakePost("comment")], True)

        self.assertEqual(["comment"], [post.id for post in result])
        self.assertEqual([(["t1_comment"], True, False)], fetchCalls)
        self.assertEqual(Const.OS_COMMENTS_INDEX, saveCalls[0][0])
        self.assertEqual("comment", store.acquireCalls[0][0])

    def testBatchesNeverExceedOneHundredClaims(self):
        posts = [FakePost(str(index)) for index in range(205)]
        store = FakeClaimStore()

        def fetch(ids, these_are_comments=False, persist=True):
            self.assertFalse(persist)
            return [FakePost(redditId.replace("t3_", ""), stale=False) for redditId in ids]

        session = self.makeSession(store=store, redditFetcher=fetch)
        result = session.refresh(posts, False)

        self.assertEqual(205, len(result))
        self.assertEqual([100, 100, 5], [len(call[1]) for call in store.acquireCalls])
        self.assertEqual([100, 100, 5], [len(call[1]) for call in store.fencedCalls])

    def testContendedWindowDoesNotBlockLaterFreeWindow(self):
        posts = [FakePost(str(index)) for index in range(200)]
        store = FakeClaimStore(acquireResults=[
            claimResult(contended=[str(index) for index in range(100)]),
            claimResult(acquired={
                str(index): {"ownerToken": self.nextToken()}
                for index in range(100, 200)
            }),
        ])
        fetchCalls = []

        def fetch(ids, these_are_comments=False, persist=True):
            fetchCalls.append(list(ids))
            return [FakePost(redditId.replace("t3_", ""), stale=False) for redditId in ids]

        loadCount = 0

        def load(ids, index, requestTimeout=None):
            nonlocal loadCount
            loadCount += 1
            if loadCount == 3:
                return self.realtimeResult(
                    fresh=[FakePost(redditId, stale=False) for redditId in ids]
                )
            return self.realtimeResult(missing=ids)

        session = self.makeSession(store=store, redditFetcher=fetch, realtimeLoader=load)
        result = session.refresh(posts, False)

        self.assertEqual([str(index) for index in range(100, 200)],
                         [redditId.replace("t3_", "") for redditId in fetchCalls[0]])
        self.assertEqual(200, len(result))
        self.assertEqual([], self.clock.sleeps)

    def testFirstContentionCreatesOneSessionWideDeadline(self):
        store = FakeClaimStore(acquireResults=[
            claimResult(contended=["one"]),
            claimResult(contended=["one"]),
        ])
        loadCalls = 0

        def load(ids, index, requestTimeout=None):
            nonlocal loadCalls
            loadCalls += 1
            if loadCalls == 2:
                return self.realtimeResult(fresh=[FakePost("one", stale=False)])
            return self.realtimeResult(missing=ids)

        session = self.makeSession(store=store, realtimeLoader=load)
        session.refresh([FakePost("one")], False)
        firstDeadline = session.contentionDeadline
        self.clock.now += 20

        loadCalls = 0
        session.refresh([FakePost("one")], False)

        self.assertEqual(300, firstDeadline)
        self.assertEqual(firstDeadline, session.contentionDeadline)

    def testMixedClaimStartsDeadlineBeforeAcquiredRedditWork(self):
        store = FakeClaimStore(acquireResults=[claimResult(
            acquired={"free": {"ownerToken": self.nextToken()}},
            contended=["busy"],
        )])
        fetchDeadlines = []

        def fetch(ids, these_are_comments=False, persist=True):
            fetchDeadlines.append(session.contentionDeadline)
            self.clock.now = 100
            return [FakePost("free", stale=False)]

        def load(ids, index, requestTimeout=None):
            if ids == ["busy"]:
                return self.realtimeResult(fresh=[FakePost("busy", stale=False)])
            return self.realtimeResult(missing=ids)

        session = self.makeSession(store=store, redditFetcher=fetch, realtimeLoader=load)
        result = session.refresh([FakePost("free"), FakePost("busy")], False)

        self.assertEqual(300, fetchDeadlines[0])
        self.assertEqual(300, session.contentionDeadline)
        self.assertEqual({"free", "busy"}, {post.id for post in result})

    def testOrdinaryContendedReloadsAreChunkedAtOneHundred(self):
        posts = [FakePost(str(index)) for index in range(205)]
        store = FakeClaimStore(acquireResults=[
            claimResult(contended=[str(index) for index in range(100)]),
            claimResult(contended=[str(index) for index in range(100, 200)]),
            claimResult(contended=[str(index) for index in range(200, 205)]),
        ])
        loadSizes = []

        def load(ids, index, requestTimeout=None):
            loadSizes.append(len(ids))
            return self.realtimeResult(
                fresh=[FakePost(redditId, stale=False) for redditId in ids]
            )

        session = self.makeSession(store=store, realtimeLoader=load)
        result = session.refresh(posts, False)

        self.assertEqual([100, 100, 5], loadSizes)
        self.assertEqual(205, len(result))

    def testTerminalReloadIsOneBoundedChunkedPass(self):
        loadCalls = []

        def load(ids, index, requestTimeout=None):
            loadCalls.append((list(ids), requestTimeout))
            self.clock.now += 2
            return self.realtimeResult(missing=ids)

        session = self.makeSession(store=FakeClaimStore(), realtimeLoader=load)
        ids = [str(index) for index in range(205)]
        unresolved = session._terminalReload(ids, {}, {}, False)

        self.assertEqual(ids, unresolved)
        self.assertEqual([100, 100, 5], [len(call[0]) for call in loadCalls])
        self.assertEqual([20, 18, 16], [call[1] for call in loadCalls])
        self.assertTrue(session.contentionExpired)

    def testTwoSessionsFetchOnceAndWaiterReusesPersistedResult(self):
        class SharedClaimStore:
            def __init__(self):
                self.lock = threading.Lock()
                self.claims = {}

            def acquireClaims(self, entityType, claimTokens, timeoutSeconds=None):
                acquired = {}
                contended = []
                with self.lock:
                    for redditId, token in claimTokens.items():
                        key = (entityType, redditId)
                        if key in self.claims:
                            contended.append(redditId)
                        else:
                            self.claims[key] = token
                            acquired[redditId] = {"ownerToken": token}
                return claimResult(acquired=acquired, contended=contended)

            def releaseClaims(self, entityType, claimTokens):
                released = []
                with self.lock:
                    for redditId, token in claimTokens.items():
                        key = (entityType, redditId)
                        if self.claims.get(key) == token:
                            self.claims.pop(key)
                            released.append(redditId)
                return released

            def runFencedPersistence(self, entityType, claimTokens, callback,
                                     timeoutSeconds=None):
                with self.lock:
                    active = {redditId: token for redditId, token in claimTokens.items()
                              if self.claims.get((entityType, redditId)) == token}
                result = callback(active, timeoutSeconds or 20)
                self.releaseClaims(entityType, active)
                return {"result": result, "finalized": list(active), "expired": []}

            def close(self):
                pass

        store = SharedClaimStore()
        documents = {}
        documentLock = threading.Lock()
        fetchStarted = threading.Event()
        allowOwner = threading.Event()
        ownerFinished = threading.Event()
        redditCalls = []

        def load(ids, index, requestTimeout=None):
            with documentLock:
                fresh = [documents[redditId] for redditId in ids if redditId in documents]
            missing = [redditId for redditId in ids if redditId not in documents]
            return self.realtimeResult(fresh=fresh, missing=missing)

        def save(posts, index, baselines, requestTimeout=20):
            with documentLock:
                for post in posts:
                    documents[post.id] = post
            return [{"id": post.id, "outcome": "persisted", "status": 200}
                    for post in posts]

        def ownerFetch(ids, these_are_comments=False, persist=True):
            redditCalls.append(list(ids))
            fetchStarted.set()
            self.assertTrue(allowOwner.wait(2))
            return [FakePost("same", stale=False, score=77)]

        owner = self.makeSession(
            store=store, redditFetcher=ownerFetch, realtimeLoader=load,
            conditionalSaver=save,
        )

        def waiterSleep(seconds):
            allowOwner.set()
            self.assertTrue(ownerFinished.wait(2))
            self.clock.sleep(seconds)

        waiter = self.scoreRefresh.ScoreRefreshSession(
            claimStore=store,
            coordinationEnabled=True,
            redditFetcher=lambda *args, **kwargs: self.fail("waiter fetched Reddit"),
            realtimeLoader=load,
            conditionalSaver=save,
            monotonic=self.clock.monotonic,
            sleep=waiterSleep,
            tokenFactory=self.nextToken,
        )
        ownerResult = []

        def runOwner():
            try:
                ownerResult.extend(owner.refresh([FakePost("same")], False))
            finally:
                ownerFinished.set()

        ownerThread = threading.Thread(target=runOwner)
        ownerThread.start()
        self.assertTrue(fetchStarted.wait(2))
        waiterResult = waiter.refresh([FakePost("same")], False)
        ownerThread.join(2)

        self.assertFalse(ownerThread.is_alive())
        self.assertEqual(1, len(redditCalls))
        self.assertEqual(77, ownerResult[0].score)
        self.assertEqual(77, waiterResult[0].score)

    def testClaimAndMgetFailuresDisableCoordinationAndFailOpen(self):
        claimStore = FakeClaimStore(acquireResults=[RuntimeError("db down")])
        fetchCalls = []

        def fetch(ids, these_are_comments=False, persist=True):
            fetchCalls.append((list(ids), persist))
            return [FakePost(redditId.replace("t3_", ""), stale=False) for redditId in ids]

        session = self.makeSession(store=claimStore, redditFetcher=fetch)
        result = session.refresh([FakePost("one")], False)
        self.assertEqual(["one"], [post.id for post in result])
        self.assertFalse(session.coordinationEnabled)
        self.assertEqual([(["t3_one"], True)], fetchCalls)

        mgetStore = FakeClaimStore()
        mgetSession = self.makeSession(
            store=mgetStore,
            redditFetcher=fetch,
            realtimeLoader=lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("os down")),
        )
        mgetSession.refresh([FakePost("two")], False)
        self.assertFalse(mgetSession.coordinationEnabled)
        self.assertEqual({"two"}, set(mgetStore.releaseCalls[0][1]))
        self.assertEqual(["t3_two"], fetchCalls[-1][0])
        self.assertTrue(fetchCalls[-1][1])

    def testFinalizationDbFailureReusesFetchedMemoryWithoutSecondRedditRequest(self):
        store = FakeClaimStore(fencedResults=[{
            "errorAfterCallback": RuntimeError("commit failed")
        }])
        fetchCalls = []

        def fetch(ids, these_are_comments=False, persist=True):
            fetchCalls.append((list(ids), persist))
            return [FakePost("one", stale=False, score=31)]

        session = self.makeSession(store=store, redditFetcher=fetch)
        result = session.refresh([FakePost("one")], False)

        self.assertEqual(31, result[0].score)
        self.assertEqual([(["t3_one"], False)], fetchCalls)
        self.assertFalse(session.coordinationEnabled)

    def testRedditFailureReleasesClaimButDoesNotDisableCoordination(self):
        store = FakeClaimStore()

        def failFetch(*args, **kwargs):
            raise ValueError("reddit failed")

        session = self.makeSession(store=store, redditFetcher=failFetch)
        with self.assertRaisesRegex(ValueError, "reddit failed"):
            session.refresh([FakePost("one")], False)

        self.assertTrue(session.coordinationEnabled)
        self.assertEqual({"one"}, set(store.releaseCalls[-1][1]))

    def testPersistenceOutcomesAreHandledPerId(self):
        posts = [FakePost("saved"), FakePost("conflict")]
        store = FakeClaimStore()
        loadCount = 0

        def load(ids, index, requestTimeout=None):
            nonlocal loadCount
            loadCount += 1
            if loadCount == 1:
                return self.realtimeResult(missing=ids)
            return self.realtimeResult(fresh=[FakePost("conflict", stale=False, score=50)])

        def fetch(ids, these_are_comments=False, persist=True):
            return [FakePost(redditId.replace("t3_", ""), stale=False) for redditId in ids]

        def save(postsToSave, index, baselines, requestTimeout=20):
            return [
                {"id": "saved", "outcome": "persisted", "status": 200},
                {"id": "conflict", "outcome": "versionConflict", "status": 409},
            ]

        session = self.makeSession(
            store=store, redditFetcher=fetch, realtimeLoader=load, conditionalSaver=save
        )
        result = session.refresh(posts, False)

        self.assertEqual(["saved", "conflict"], [post.id for post in result])
        self.assertEqual(50, result[1].score)

    def testFailedAndUnresolvedUncertainPersistencePropagate(self):
        def fetch(ids, these_are_comments=False, persist=True):
            return [FakePost(redditId.replace("t3_", ""), stale=False) for redditId in ids]

        for outcome in ("failed", "uncertain"):
            with self.subTest(outcome=outcome):
                store = FakeClaimStore()
                session = self.makeSession(
                    store=store,
                    redditFetcher=fetch,
                    conditionalSaver=lambda posts, index, baselines, requestTimeout=20: [
                        {"id": posts[0].id, "outcome": outcome, "status": 503}
                    ],
                )
                with self.assertRaises(self.scoreRefresh.ScoreRefreshPersistenceError):
                    session.refresh([FakePost("one")], False)
                self.assertTrue(session.coordinationEnabled)

    def testExpiredOwnerKeepsFetchedObjectWithoutPersistence(self):
        store = FakeClaimStore(fencedResults=[{"activeIds": [], "expired": ["one"]}])
        saveCalls = []

        def fetch(ids, these_are_comments=False, persist=True):
            return [FakePost("one", stale=False, score=20)]

        session = self.makeSession(
            store=store,
            redditFetcher=fetch,
            conditionalSaver=lambda *args, **kwargs: saveCalls.append(args),
        )
        result = session.refresh([FakePost("one")], False)

        self.assertEqual(20, result[0].score)
        self.assertEqual([], saveCalls)

    def testRedditOmissionIsTerminalAndClaimIsReleased(self):
        store = FakeClaimStore()
        session = self.makeSession(store=store)

        result = session.refresh([FakePost("omitted")], False)

        self.assertEqual([], result)
        self.assertEqual({"omitted"}, set(store.releaseCalls[-1][1]))

    def testDeadlineUsesOneTerminalReloadThenDirectMode(self):
        store = FakeClaimStore(acquireResults=[
            claimResult(contended=["one"]),
        ])
        loads = []

        def load(ids, index, requestTimeout=None):
            loads.append((list(ids), requestTimeout))
            return self.realtimeResult(missing=ids)

        fetchCalls = []

        def fetch(ids, these_are_comments=False, persist=True):
            fetchCalls.append((list(ids), persist))
            return [FakePost(redditId.replace("t3_", ""), stale=False) for redditId in ids]

        session = self.makeSession(
            store=store,
            redditFetcher=fetch,
            realtimeLoader=load,
            contentionSeconds=1,
        )
        result = session.refresh([FakePost("one")], False)

        self.assertEqual(["one"], [post.id for post in result])
        self.assertTrue(session.contentionExpired)
        self.assertEqual(2, len(loads))
        self.assertEqual([(["t3_one"], True)], fetchCalls)
        acquireCount = len(store.acquireCalls)

        session.refresh([FakePost("two")], False)
        self.assertEqual(acquireCount, len(store.acquireCalls))
        self.assertEqual(["t3_two"], fetchCalls[-1][0])

    def testDeadlineCrossingDuringRedditFetchUsesMemoryWithoutFencedWrite(self):
        store = FakeClaimStore()
        saveCalls = []

        def fetch(ids, these_are_comments=False, persist=True):
            self.clock.now = 2
            return [FakePost("one", stale=False, score=44)]

        session = self.makeSession(
            store=store,
            redditFetcher=fetch,
            conditionalSaver=lambda *args, **kwargs: saveCalls.append(args),
        )
        session.contentionDeadline = 1

        result = session.refresh([FakePost("one")], False)

        self.assertEqual(44, result[0].score)
        self.assertEqual([], saveCalls)
        self.assertEqual({"one"}, set(store.releaseCalls[-1][1]))
        self.assertTrue(session.contentionExpired)

    def testCloseClosesClaimStore(self):
        store = FakeClaimStore()
        session = self.makeSession(store=store)
        session.close()
        self.assertTrue(store.closed)

    def testClaimStoreCreationFailureStartsInDirectMode(self):
        fetchCalls = []

        def fetch(ids, these_are_comments=False, persist=True):
            fetchCalls.append((list(ids), persist))
            return [FakePost("one", stale=False)]

        session = self.scoreRefresh.ScoreRefreshSession(
            claimStoreFactory=lambda: (_ for _ in ()).throw(RuntimeError("db down")),
            coordinationEnabled=True,
            redditFetcher=fetch,
        )
        result = session.refresh([FakePost("one")], False)

        self.assertFalse(session.coordinationEnabled)
        self.assertEqual(["one"], [post.id for post in result])
        self.assertEqual([(["t3_one"], True)], fetchCalls)

    def testFeatureFlagsDefaultEnabledAndAcceptExplicitFalseValues(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertTrue(Const.getBooleanEnvironment("MISSING", True))
        for value in ("0", "false", "NO", "off"):
            with self.subTest(value=value), patch.dict("os.environ", {"FLAG": value}):
                self.assertFalse(Const.getBooleanEnvironment("FLAG", True))


if __name__ == "__main__":
    unittest.main()
