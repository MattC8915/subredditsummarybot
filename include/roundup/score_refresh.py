import time
import uuid

import psycopg2

from db import open_search
from db.score_refresh_claim_db_helper import createScoreRefreshClaimStore
from util import Const


MAX_BATCH_SIZE = 100
DEFAULT_CONTENTION_SECONDS = 5 * 60
DEFAULT_POLL_INTERVAL_SECONDS = 1
DEFAULT_REALTIME_TIMEOUT_SECONDS = 20


class ScoreRefreshPersistenceError(RuntimeError):
    pass


class CoordinationInfrastructureError(RuntimeError):
    pass


class ScoreRefreshSession:
    def __init__(self, claimStore=None, claimStoreFactory=createScoreRefreshClaimStore,
                 coordinationEnabled=None, redditFetcher=None,
                 realtimeLoader=open_search.getOsPostsByIdRealtime,
                 conditionalSaver=open_search.savePostsConditionally,
                 monotonic=time.monotonic, sleep=time.sleep, tokenFactory=uuid.uuid4,
                 contentionSeconds=DEFAULT_CONTENTION_SECONDS,
                 pollIntervalSeconds=DEFAULT_POLL_INTERVAL_SECONDS,
                 realtimeTimeoutSeconds=DEFAULT_REALTIME_TIMEOUT_SECONDS):
        if redditFetcher is None:
            from roundup.gather_posts import redditInfoEndpoint
            redditFetcher = redditInfoEndpoint
        self.redditFetcher = redditFetcher
        self.realtimeLoader = realtimeLoader
        self.conditionalSaver = conditionalSaver
        self.monotonic = monotonic
        self.sleep = sleep
        self.tokenFactory = tokenFactory
        self.contentionSeconds = contentionSeconds
        self.pollIntervalSeconds = pollIntervalSeconds
        self.realtimeTimeoutSeconds = realtimeTimeoutSeconds
        self.contentionDeadline = None
        self.contentionExpired = False
        self.closed = False

        if coordinationEnabled is None:
            coordinationEnabled = Const.SCORE_REFRESH_COORDINATION_ENABLED
        self.coordinationEnabled = bool(coordinationEnabled)
        self.claimStore = claimStore
        if self.coordinationEnabled and self.claimStore is None:
            try:
                self.claimStore = claimStoreFactory()
            except Exception as error:
                self.coordinationEnabled = False
                self._logCoordinationFailure(error)

    def refresh(self, postList, theseAreComments, forceUpdate=False):
        posts = list(postList or [])
        if not posts:
            return []
        if forceUpdate or not self.coordinationEnabled or self.contentionExpired:
            return self._directRefresh(posts, theseAreComments, forceUpdate=forceUpdate)

        finalById = {}
        staleById = {}
        staleOrder = []
        for post in posts:
            if post.shouldUpdateScore():
                if post.id not in staleById:
                    staleById[post.id] = post
                    staleOrder.append(post.id)
            else:
                finalById[post.id] = post
        if not staleOrder:
            return posts

        fetchedMemory = {}
        terminalIds = set()
        try:
            self._coordinate(
                staleOrder, staleById, finalById, fetchedMemory, terminalIds,
                theseAreComments,
            )
        except CoordinationInfrastructureError as error:
            self.coordinationEnabled = False
            self._logCoordinationFailure(error)
            for redditId, fetchedPost in fetchedMemory.items():
                if redditId not in terminalIds:
                    finalById[redditId] = fetchedPost
            unresolved = [
                staleById[redditId] for redditId in staleOrder
                if (redditId not in finalById
                    and redditId not in fetchedMemory
                    and redditId not in terminalIds)
            ]
            for post in self._directRefresh(unresolved, theseAreComments):
                finalById[post.id] = post

        return [finalById[post.id] for post in posts if post.id in finalById]

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.claimStore is not None:
            self.claimStore.close()

    def _coordinate(self, staleOrder, staleById, finalById, fetchedMemory,
                    terminalIds, theseAreComments):
        untouched = list(staleOrder)
        pendingContention = []

        while untouched or pendingContention:
            if self._deadlineReached():
                unresolved = self._terminalReload(
                    self._deduplicate(untouched + pendingContention),
                    staleById, finalById, theseAreComments,
                )
                self._finishAfterDeadline(
                    unresolved, staleById, finalById, fetchedMemory,
                    terminalIds, theseAreComments,
                )
                return

            productive = False
            nextContention = list(pendingContention)
            pendingContention = []
            while untouched:
                if self._deadlineReached():
                    nextContention.extend(untouched)
                    untouched = []
                    break
                batch = untouched[:MAX_BATCH_SIZE]
                untouched = untouched[MAX_BATCH_SIZE:]
                claimTokens = {redditId: str(self.tokenFactory()) for redditId in batch}
                claimTimeout = self._remainingContentionSeconds()
                try:
                    claimResult = self.claimStore.acquireClaims(
                        self._entityType(theseAreComments), claimTokens,
                        timeoutSeconds=claimTimeout,
                    )
                except Exception as error:
                    raise CoordinationInfrastructureError("Score-refresh claim acquisition failed") from error

                contended = list(claimResult.get("contended", []))
                unattempted = list(claimResult.get("unattempted", []))
                if contended or unattempted:
                    self._beginContention()

                acquiredTokens = {
                    redditId: claim["ownerToken"]
                    for redditId, claim in claimResult.get("acquired", {}).items()
                }
                if acquiredTokens:
                    productive = True
                    contendedDuringFinalization = self._processAcquired(
                        acquiredTokens, staleById, finalById, fetchedMemory,
                        terminalIds, theseAreComments,
                    )
                    nextContention.extend(contendedDuringFinalization)

                if contended or unattempted:
                    nextContention.extend(contended)
                    nextContention.extend(unattempted)

            nextContention = [
                redditId for redditId in self._deduplicate(nextContention)
                if redditId not in finalById and redditId not in terminalIds
            ]
            if not nextContention:
                return

            self._beginContention()
            if self._deadlineReached():
                unresolved = self._terminalReload(
                    nextContention, staleById, finalById, theseAreComments
                )
                self._finishAfterDeadline(
                    unresolved, staleById, finalById, fetchedMemory,
                    terminalIds, theseAreComments,
                )
                return

            unresolved = self._reloadUnresolved(
                nextContention, finalById, theseAreComments
            )
            if not unresolved:
                return
            if self._deadlineReached():
                unresolved = self._terminalReload(
                    unresolved, staleById, finalById, theseAreComments
                )
                self._finishAfterDeadline(
                    unresolved, staleById, finalById, fetchedMemory,
                    terminalIds, theseAreComments,
                )
                return
            if not productive:
                remaining = self.contentionDeadline - self.monotonic()
                sleepSeconds = min(self.pollIntervalSeconds, max(0, remaining))
                if sleepSeconds > 0:
                    self.sleep(sleepSeconds)
            untouched = unresolved

    def _processAcquired(self, claimTokens, staleById, finalById, fetchedMemory,
                         terminalIds, theseAreComments):
        acquiredIds = list(claimTokens)
        if self._deadlineReached():
            self._bestEffortRelease(claimTokens, theseAreComments)
            return acquiredIds
        try:
            loaded = self._loadRealtime(acquiredIds, theseAreComments)
        except CoordinationInfrastructureError:
            self._bestEffortRelease(claimTokens, theseAreComments)
            raise

        freshIds = []
        baselines = {}
        fetchIds = []
        documents = loaded["documents"]
        missingIds = set(loaded["missingIds"])
        for redditId in acquiredIds:
            document = documents.get(redditId)
            if document is not None and not document["object"].shouldUpdateScore():
                finalById[redditId] = document["object"]
                freshIds.append(redditId)
            else:
                if document is not None:
                    baselines[redditId] = {
                        "_seq_no": document["_seq_no"],
                        "_primary_term": document["_primary_term"],
                    }
                elif redditId in missingIds:
                    baselines[redditId] = None
                else:
                    self._bestEffortRelease(claimTokens, theseAreComments)
                    raise CoordinationInfrastructureError(
                        "Real-time score reload omitted an acquired Reddit ID"
                    )
                fetchIds.append(redditId)

        if freshIds:
            self._releaseOrFail(
                {redditId: claimTokens[redditId] for redditId in freshIds},
                theseAreComments,
            )
        if not fetchIds:
            return []
        if self._deadlineReached():
            self._releaseOrFail(
                {redditId: claimTokens[redditId] for redditId in fetchIds},
                theseAreComments,
            )
            return fetchIds

        fetchTokens = {redditId: claimTokens[redditId] for redditId in fetchIds}
        fetchedById = {
            redditId: fetchedMemory[redditId]
            for redditId in fetchIds if redditId in fetchedMemory
        }
        idsToFetch = [redditId for redditId in fetchIds if redditId not in fetchedById]
        try:
            if idsToFetch:
                fetched = self.redditFetcher(
                    [self._fullname(redditId, theseAreComments) for redditId in idsToFetch],
                    these_are_comments=theseAreComments,
                    persist=False,
                )
                for post in fetched:
                    if post.id not in fetchTokens or post.id in fetchedById:
                        raise ScoreRefreshPersistenceError(
                            f"Reddit returned an unexpected score-refresh ID: {post.id}"
                        )
                    fetchedById[post.id] = post
                    fetchedMemory[post.id] = post
        except Exception:
            self._bestEffortRelease(fetchTokens, theseAreComments)
            raise

        omittedIds = [redditId for redditId in fetchIds if redditId not in fetchedById]
        if omittedIds:
            self._releaseOrFail(
                {redditId: fetchTokens[redditId] for redditId in omittedIds},
                theseAreComments,
            )
            terminalIds.update(omittedIds)

        returnedTokens = {
            redditId: fetchTokens[redditId]
            for redditId in fetchIds if redditId in fetchedById
        }
        if not returnedTokens:
            return []
        if self._deadlineReached():
            self._releaseOrFail(returnedTokens, theseAreComments)
            for redditId in returnedTokens:
                finalById[redditId] = fetchedById[redditId]
            self.contentionExpired = True
            return []

        def persist(activeClaims, requestTimeout):
            activeIds = list(activeClaims)
            try:
                return self.conditionalSaver(
                    [fetchedById[redditId] for redditId in activeIds],
                    self._index(theseAreComments),
                    {redditId: baselines[redditId] for redditId in activeIds},
                    requestTimeout,
                )
            except Exception as error:
                raise ScoreRefreshPersistenceError(
                    "Conditional OpenSearch score persistence failed"
                ) from error

        try:
            fenced = self.claimStore.runFencedPersistence(
                self._entityType(theseAreComments), returnedTokens, persist,
                timeoutSeconds=self._remainingTimeout(),
            )
        except psycopg2.errors.LockNotAvailable:
            self._beginContention()
            return list(returnedTokens)
        except ScoreRefreshPersistenceError:
            raise
        except Exception as error:
            raise CoordinationInfrastructureError("Score-refresh finalization failed") from error

        if not isinstance(fenced, dict):
            raise CoordinationInfrastructureError(
                "Score-refresh finalization returned a malformed result"
            )
        expiredIds = set(fenced.get("expired", []))
        finalizedIds = set(fenced.get("finalized", []))
        requestedIds = set(returnedTokens)
        if (expiredIds & finalizedIds) or (expiredIds | finalizedIds) != requestedIds:
            raise CoordinationInfrastructureError(
                "Score-refresh finalization returned an invalid finalized/expired partition"
            )
        for redditId in expiredIds:
            finalById[redditId] = fetchedById[redditId]
        outcomes = fenced.get("result") or []
        outcomeById = {outcome.get("id"): outcome for outcome in outcomes}
        activeIds = [redditId for redditId in returnedTokens if redditId in finalizedIds]
        if len(outcomes) != len(finalizedIds) or set(outcomeById) != finalizedIds:
            raise ScoreRefreshPersistenceError(
                "Conditional OpenSearch persistence returned incomplete per-ID outcomes"
            )

        reloadIds = []
        for redditId in activeIds:
            outcome = outcomeById[redditId].get("outcome")
            if outcome == "persisted":
                finalById[redditId] = fetchedById[redditId]
            elif outcome in {"versionConflict", "uncertain"}:
                reloadIds.append(redditId)
            else:
                raise ScoreRefreshPersistenceError(
                    f"Conditional OpenSearch persistence failed for {redditId}: {outcome}"
                )

        if reloadIds:
            if self._deadlineReached():
                return reloadIds
            loadedAfterConflict = self._loadRealtime(reloadIds, theseAreComments)
            unresolved = self._useFreshDocuments(
                reloadIds, loadedAfterConflict, finalById
            )
            if unresolved:
                raise ScoreRefreshPersistenceError(
                    "Conditional OpenSearch persistence outcome remained unresolved after reload: "
                    + ", ".join(unresolved)
                )
        return []

    def _reloadUnresolved(self, redditIds, finalById, theseAreComments):
        unresolved = []
        for index in range(0, len(redditIds), MAX_BATCH_SIZE):
            batch = redditIds[index:index + MAX_BATCH_SIZE]
            if self._deadlineReached():
                unresolved.extend(redditIds[index:])
                break
            loaded = self._loadRealtime(batch, theseAreComments)
            unresolved.extend(self._useFreshDocuments(batch, loaded, finalById))
        return unresolved

    def _terminalReload(self, redditIds, staleById, finalById, theseAreComments):
        self.contentionExpired = True
        if not redditIds:
            return []
        terminalDeadline = self.monotonic() + self.realtimeTimeoutSeconds
        unresolved = []
        for index in range(0, len(redditIds), MAX_BATCH_SIZE):
            batch = redditIds[index:index + MAX_BATCH_SIZE]
            remainingSeconds = terminalDeadline - self.monotonic()
            if remainingSeconds <= 0:
                unresolved.extend(redditIds[index:])
                break
            try:
                loaded = self.realtimeLoader(
                    batch,
                    self._index(theseAreComments),
                    min(self.realtimeTimeoutSeconds, remainingSeconds),
                )
            except Exception as error:
                raise CoordinationInfrastructureError("Terminal real-time score reload failed") from error
            unresolved.extend(self._useFreshDocuments(batch, loaded, finalById))
        return unresolved

    def _finishAfterDeadline(self, redditIds, staleById, finalById, fetchedMemory,
                             terminalIds, theseAreComments):
        directPosts = []
        for redditId in redditIds:
            if redditId in fetchedMemory:
                finalById[redditId] = fetchedMemory[redditId]
            elif redditId not in terminalIds:
                directPosts.append(staleById[redditId])
        for post in self._directRefresh(directPosts, theseAreComments):
            finalById[post.id] = post

    def _loadRealtime(self, redditIds, theseAreComments):
        try:
            return self.realtimeLoader(
                redditIds,
                self._index(theseAreComments),
                self._remainingTimeout(),
            )
        except Exception as error:
            raise CoordinationInfrastructureError("Real-time score reload failed") from error

    @staticmethod
    def _useFreshDocuments(redditIds, loaded, finalById):
        documents = loaded.get("documents", {})
        missingIds = set(loaded.get("missingIds", []))
        unresolved = []
        for redditId in redditIds:
            document = documents.get(redditId)
            if document is not None and not document["object"].shouldUpdateScore():
                finalById[redditId] = document["object"]
            elif document is not None or redditId in missingIds:
                unresolved.append(redditId)
            else:
                raise CoordinationInfrastructureError(
                    "Real-time score reload omitted a requested Reddit ID"
                )
        return unresolved

    def _directRefresh(self, posts, theseAreComments, forceUpdate=False):
        finalPosts = []
        fullnames = []
        for post in posts:
            if forceUpdate or post.shouldUpdateScore():
                fullnames.append(self._fullname(post.id, theseAreComments))
            else:
                finalPosts.append(post)
        if fullnames:
            finalPosts.extend(self.redditFetcher(
                fullnames,
                these_are_comments=theseAreComments,
                persist=True,
            ))
        return finalPosts

    def _releaseOrFail(self, claimTokens, theseAreComments):
        if not claimTokens:
            return
        try:
            self.claimStore.releaseClaims(
                self._entityType(theseAreComments), claimTokens
            )
        except Exception as error:
            raise CoordinationInfrastructureError("Score-refresh claim release failed") from error

    def _bestEffortRelease(self, claimTokens, theseAreComments):
        if not claimTokens:
            return
        try:
            self.claimStore.releaseClaims(
                self._entityType(theseAreComments), claimTokens
            )
        except Exception as error:
            self.coordinationEnabled = False
            self._logCoordinationFailure(error)

    def _beginContention(self):
        if self.contentionDeadline is None:
            self.contentionDeadline = self.monotonic() + self.contentionSeconds

    def _deadlineReached(self):
        return self.contentionDeadline is not None \
            and self.monotonic() >= self.contentionDeadline

    def _remainingTimeout(self):
        if self.contentionDeadline is None:
            return self.realtimeTimeoutSeconds
        return max(0.001, min(
            self.realtimeTimeoutSeconds,
            self.contentionDeadline - self.monotonic(),
        ))

    def _remainingContentionSeconds(self):
        if self.contentionDeadline is None:
            return None
        return max(0, self.contentionDeadline - self.monotonic())

    @staticmethod
    def _entityType(theseAreComments):
        return "comment" if theseAreComments else "post"

    @staticmethod
    def _index(theseAreComments):
        return Const.OS_COMMENTS_INDEX if theseAreComments else Const.OS_POSTS_INDEX

    @staticmethod
    def _fullname(redditId, theseAreComments):
        prefix = Const.REDDIT_COMMENT_PREFIX if theseAreComments else Const.REDDIT_SUBMISSION_PREFIX
        return redditId if redditId.startswith(prefix) else prefix + redditId

    @staticmethod
    def _deduplicate(redditIds):
        return list(dict.fromkeys(redditIds))

    @staticmethod
    def _logCoordinationFailure(error):
        from roundup.producer_observability import reportScoreRefreshRecovery
        reportScoreRefreshRecovery(error)
        open_search.logMessage(
            f"Score-refresh coordination disabled for this invocation: "
            f"{type(error).__name__}: {error}"
        )


def createScoreRefreshSession(**options):
    return ScoreRefreshSession(**options)


def refreshPostScores(postList, theseAreComments, session=None, forceUpdate=False):
    if session is not None:
        return session.refresh(postList, theseAreComments, forceUpdate=forceUpdate)
    ownedSession = createScoreRefreshSession()
    try:
        return ownedSession.refresh(postList, theseAreComments, forceUpdate=forceUpdate)
    finally:
        ownedSession.close()
