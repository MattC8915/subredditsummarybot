import datetime
import hashlib
import hmac
import json
import os
import tempfile
import time


MODE_ENV = "SUMMARYBOT_REMOVEOLD_MODE"
INACTIVE_MODE = "inactive"
DRY_RUN_MODE = "dry-run"
DELETE_MODE = "delete"
ALLOWED_MODES = {DRY_RUN_MODE, DELETE_MODE}
INDEX_CONFIGS = (
    ("posts2", "post_id"),
    ("comments2", "comment_id"),
)
PROTECTED_POST_SUBREDDITS = frozenset({"hiphopheads", "indieheads", "popheads"})
RETENTION_DAYS = 30
DEFAULT_BATCH_SIZE = 200
DEFAULT_MAX_CANDIDATES = 5000
DEFAULT_MAX_SECONDS = 600
MAX_BATCH_SIZE = 1000
MAX_CANDIDATES = 250000
MAX_SECONDS = 3600
DEFAULT_REQUEST_TIMEOUT = 20
DEFAULT_MAX_RETRIES = 2
REFERENCE_EVIDENCE_QUERY_LIMIT = 100
REFERENCE_EVIDENCE_SAMPLE_LIMIT = 10
TRANSIENT_STATUS_CODES = {429, 502, 503, 504}
TRUSTED_TARGET_PATH = "/etc/summarybot/removeold-target.json"
PROJECT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
CURSOR_PATH = os.path.join(PROJECT_DIR, "logs", "removeold.cursor.json")


def getMode(env):
    value = env.get(MODE_ENV)
    if value is None or not str(value).strip():
        return INACTIVE_MODE
    mode = str(value).strip()
    if mode not in ALLOWED_MODES:
        raise ValueError("Invalid removeold mode")
    return mode


def getBoundedInt(env, name, defaultValue, minimum, maximum):
    rawValue = env.get(name)
    value = defaultValue if rawValue is None or not str(rawValue).strip() else int(rawValue)
    if value < minimum or value > maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def getSettings(env):
    return {
        "batchSize": getBoundedInt(
            env, "SUMMARYBOT_REMOVEOLD_BATCH_SIZE", DEFAULT_BATCH_SIZE, 1, MAX_BATCH_SIZE
        ),
        "maxCandidates": getBoundedInt(
            env, "SUMMARYBOT_REMOVEOLD_MAX_CANDIDATES", DEFAULT_MAX_CANDIDATES, 1, MAX_CANDIDATES
        ),
        "maxSeconds": getBoundedInt(
            env, "SUMMARYBOT_REMOVEOLD_MAX_SECONDS", DEFAULT_MAX_SECONDS, 1, MAX_SECONDS
        ),
    }


def newIndexSummary():
    return {
        "oldCandidates": 0,
        "protected": 0,
        "roundupProtected": 0,
        "subredditProtected": 0,
        "protectionOverlap": 0,
        "eligible": 0,
        "unclassified": 0,
        "dryRunEligible": 0,
        "attempted": 0,
        "deleted": 0,
        "alreadyMissing": 0,
        "changedDeferred": 0,
        "failed": 0,
        "deleteUnclassified": 0,
        "batches": 0,
        "moreWorkMayRemain": False,
        "protectedSamples": [],
    }


def addProtectedSamples(indexSummary, candidates, protectedIds, runId, sampleHashKey, maxSamples=10):
    existing = {sample["idHash"] for sample in indexSummary["protectedSamples"]}
    samples = []
    for candidate in candidates:
        redditId = candidate["_id"]
        if redditId not in protectedIds:
            continue
        idHash = hmac.new(
            sampleHashKey,
            f"{runId}:{redditId}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:16]
        if idHash in existing:
            continue
        samples.append({"idHash": idHash, "sort": candidate.get("sort", [])[:1]})
    samples.sort(key=lambda sample: sample["idHash"])
    indexSummary["protectedSamples"] = sorted(
        indexSummary["protectedSamples"] + samples,
        key=lambda sample: sample["idHash"],
    )[:maxSamples]


def getAgeStrata(cutoff, runStartedAt):
    oldestBoundary = cutoff - datetime.timedelta(days=180)
    middleBoundary = cutoff - datetime.timedelta(days=30)
    return (
        {
            "name": "oldest",
            "documentRange": {"lte": oldestBoundary.isoformat()},
            "roundupLower": None,
            "roundupUpper": oldestBoundary.date(),
        },
        {
            "name": "middle",
            "documentRange": {
                "gt": oldestBoundary.isoformat(),
                "lte": middleBoundary.isoformat(),
            },
            "roundupLower": oldestBoundary.date(),
            "roundupUpper": middleBoundary.date(),
        },
        {
            "name": "recentEligible",
            "documentRange": {
                "gt": middleBoundary.isoformat(),
                "lte": cutoff.isoformat(),
            },
            "roundupLower": middleBoundary.date(),
            "roundupUpper": cutoff.date(),
        },
    )


def collectProtectedEvidence(summary, openSearchGateway, protectionStore, cutoff,
                             runStartedAt, runId, sampleHashKey, deadline):
    summary["protectedEvidence"] = {}
    missingIndices = []
    unavailableStrata = []
    for index, idColumn in INDEX_CONFIGS:
        indexEvidence = {"strata": {}}
        summary["protectedEvidence"][index] = indexEvidence
        for stratum in getAgeStrata(cutoff, runStartedAt):
            remainingSeconds = deadline - time.monotonic()
            if remainingSeconds <= 0:
                raise RuntimeError("Cleanup runtime limit reached during protected evidence")
            referenceIds = protectionStore.getReferenceSampleIds(
                idColumn,
                stratum["roundupLower"],
                stratum["roundupUpper"],
                REFERENCE_EVIDENCE_QUERY_LIMIT,
                timeoutMs=max(1, int(remainingSeconds * 1000)),
            )
            remainingSeconds = deadline - time.monotonic()
            if remainingSeconds <= 0:
                raise RuntimeError("Cleanup runtime limit reached during protected evidence")
            candidates = openSearchGateway.findReferenceEvidence(
                index,
                referenceIds,
                stratum["documentRange"],
                REFERENCE_EVIDENCE_SAMPLE_LIMIT,
                timeoutSeconds=max(0.001, remainingSeconds),
            )
            evidence = {
                "referenceIdsConsidered": len(referenceIds),
                "oldDocumentsFound": len(candidates),
                "protected": 0,
                "eligible": 0,
                "attempted": 0,
                "samples": [],
                "status": "pending",
            }

            def classifyEvidence(protectedIds):
                protectedIds = set(protectedIds)
                candidateIds = {candidate["_id"] for candidate in candidates}
                if protectedIds != candidateIds:
                    evidence["eligible"] = len(candidateIds - protectedIds)
                    raise RuntimeError("Referenced evidence ID was not protected at recheck")
                evidence["protected"] = len(protectedIds)
                evidence["status"] = "available" if protectedIds \
                    else "noReferencedDocumentFound"
                evidence["samples"] = [{
                    "idHash": hmac.new(
                        sampleHashKey,
                        f"{runId}:{candidate['_id']}".encode("utf-8"),
                        hashlib.sha256,
                    ).hexdigest()[:16],
                    "createdDate": candidate["sort"][0],
                } for candidate in candidates]

            remainingSeconds = deadline - time.monotonic()
            if remainingSeconds <= 0:
                raise RuntimeError("Cleanup runtime limit reached during protected evidence")
            protectionStore.runProtectedBatch(
                idColumn,
                [candidate["_id"] for candidate in candidates],
                classifyEvidence,
                timeoutMs=max(1, int(remainingSeconds * 1000)),
            )
            indexEvidence["strata"][stratum["name"]] = evidence
            if evidence["protected"] == 0:
                unavailableStrata.append(f"{index}:{stratum['name']}")
        if not any(
                stratumEvidence["protected"]
                for stratumEvidence in indexEvidence["strata"].values()):
            missingIndices.append(index)
    summary["protectedEvidence"]["unavailableStrata"] = unavailableStrata
    if missingIndices:
        raise RuntimeError(
            "Protected dry-run evidence was unavailable for " + ",".join(missingIndices)
        )


def classifyDeleteResults(indexSummary, results):
    validOutcomes = {"deleted", "alreadyMissing", "changedDeferred", "failed"}
    if any(result.get("outcome") not in validOutcomes for result in results):
        raise RuntimeError("Unknown OpenSearch delete outcome")
    for result in results:
        outcome = result.get("outcome")
        indexSummary[outcome] += 1
        if outcome == "changedDeferred":
            indexSummary["moreWorkMayRemain"] = True


def updateStatus(summary):
    if any(indexSummary["failed"] for indexSummary in summary["indices"].values()):
        summary["status"] = "failed"
    elif any(indexSummary["moreWorkMayRemain"] for indexSummary in summary["indices"].values()):
        summary["status"] = "partialProgress"
    else:
        summary["status"] = "success"


def runCleanup(mode, openSearchGateway, protectionStore, now=None,
               batchSize=DEFAULT_BATCH_SIZE,
               maxCandidates=DEFAULT_MAX_CANDIDATES,
               maxSeconds=DEFAULT_MAX_SECONDS,
               sampleHashKey=None,
               cursorStore=None,
               revision="test"):
    if mode not in ALLOWED_MODES:
        raise ValueError("Cleanup runner requires dry-run or delete mode")
    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    if now.tzinfo is None:
        raise ValueError("Cleanup cutoff time must be timezone-aware")
    if not isinstance(sampleHashKey, bytes) or len(sampleHashKey) < 32:
        raise ValueError("Cleanup sample hash key must contain at least 32 bytes")

    cutoff = now - datetime.timedelta(days=RETENTION_DAYS)
    runId = now.strftime("%Y%m%dT%H%M%SZ")
    startedAt = time.monotonic()
    deadline = startedAt + maxSeconds
    summary = {
        "mode": mode,
        "status": "running",
        "runId": runId,
        "revision": revision,
        "cutoff": cutoff,
        "limits": {
            "batchSize": batchSize,
            "maxCandidatesPerIndex": maxCandidates,
            "maxSeconds": maxSeconds,
        },
        "indices": {index: newIndexSummary() for index, idColumn in INDEX_CONFIGS},
    }

    try:
        if not protectionStore.acquireRunLock():
            summary["status"] = "overlapSkipped"
            return summary

        summary["preflight"] = openSearchGateway.preflight(mode, cutoff)
        if mode == DRY_RUN_MODE:
            collectProtectedEvidence(
                summary, openSearchGateway, protectionStore, cutoff, now, runId,
                sampleHashKey, deadline
            )
        for index, idColumn in INDEX_CONFIGS:
            indexSummary = summary["indices"][index]
            isStratifiedDryRun = mode == DRY_RUN_MODE
            startAfter = cursorStore.get(index) \
                if cursorStore is not None and not isStratifiedDryRun else None
            for candidates in openSearchGateway.iterateCandidateBatches(
                    index, cutoff, batchSize, maxCandidates, deadline,
                    startAfter=startAfter, stratified=isStratifiedDryRun):
                if time.monotonic() >= deadline:
                    indexSummary["moreWorkMayRemain"] = True
                    break
                if not candidates:
                    continue
                indexSummary["batches"] += 1
                indexSummary["oldCandidates"] += len(candidates)
                ids = [candidate["_id"] for candidate in candidates]

                def processBatch(protectedIds):
                    roundupProtectedIds = set(protectedIds)
                    subredditProtectedIds = {
                        candidate["_id"] for candidate in candidates
                        if index == "posts2"
                        and candidate.get("subreddit") in PROTECTED_POST_SUBREDDITS
                    }
                    protectedIds = roundupProtectedIds.union(subredditProtectedIds)
                    eligibleCandidates = [
                        candidate for candidate in candidates
                        if candidate["_id"] not in protectedIds
                    ]
                    indexSummary["protected"] += len(protectedIds)
                    indexSummary["roundupProtected"] += len(roundupProtectedIds)
                    indexSummary["subredditProtected"] += len(subredditProtectedIds)
                    indexSummary["protectionOverlap"] += len(
                        roundupProtectedIds.intersection(subredditProtectedIds)
                    )
                    indexSummary["eligible"] += len(eligibleCandidates)
                    addProtectedSamples(
                        indexSummary, candidates, protectedIds, runId, sampleHashKey
                    )
                    if mode == DRY_RUN_MODE:
                        indexSummary["dryRunEligible"] += len(eligibleCandidates)
                        return None
                    indexSummary["attempted"] += len(eligibleCandidates)
                    try:
                        results = openSearchGateway.deleteCandidates(
                            index, eligibleCandidates, deadline=deadline
                        )
                        if len(results) != len(eligibleCandidates):
                            raise RuntimeError(
                                "OpenSearch bulk result count did not match attempted deletes"
                            )
                        classifyDeleteResults(indexSummary, results)
                    except Exception:
                        indexSummary["deleteUnclassified"] += len(eligibleCandidates)
                        raise
                    return None

                classifiedBefore = indexSummary["protected"] + indexSummary["eligible"]
                try:
                    remainingMs = max(1, int((deadline - time.monotonic()) * 1000))
                    protectionStore.runProtectedBatch(
                        idColumn, ids, processBatch, timeoutMs=remainingMs
                    )
                except Exception:
                    classifiedAfter = indexSummary["protected"] + indexSummary["eligible"]
                    indexSummary["unclassified"] += max(
                        0, len(candidates) - (classifiedAfter - classifiedBefore)
                    )
                    raise
                if cursorStore is not None and not isStratifiedDryRun:
                    if indexSummary["failed"] or indexSummary["changedDeferred"]:
                        indexSummary["moreWorkMayRemain"] = True
                        break
                    cursorStore.save(index, candidates[-1]["sort"][:1])

            if openSearchGateway.moreWorkMayRemain.get(index):
                indexSummary["moreWorkMayRemain"] = True
            elif (cursorStore is not None and not isStratifiedDryRun
                  and not indexSummary["moreWorkMayRemain"]):
                cursorStore.clear(index)
            if time.monotonic() >= deadline:
                indexSummary["moreWorkMayRemain"] = True
                break

        updateStatus(summary)
        return summary
    except Exception as error:
        summary["status"] = "failed"
        summary["error"] = str(error)
        return summary
    finally:
        summary["durationSeconds"] = round(time.monotonic() - startedAt, 3)
        closeErrors = []
        try:
            openSearchGateway.close()
        except Exception as error:
            closeErrors.append(error)
        try:
            protectionStore.close()
        except Exception as error:
            closeErrors.append(error)
        if closeErrors:
            summary["status"] = "failed"
            summary["error"] = str(closeErrors[0])


def requireEnvironment(env, name):
    value = env.get(name)
    if value is None or not str(value).strip():
        raise ValueError(f"Missing required cleanup environment variable: {name}")
    return str(value).strip()


def loadTrustedTarget(mode=None, env=None, path=TRUSTED_TARGET_PATH):
    if env is None:
        env = os.environ
    if not os.path.exists(path) and mode == DRY_RUN_MODE:
        return {
            "environment": "production-existing-env",
            "postgres": {
                "host": requireEnvironment(env, "RRDB_HOST"),
                "port": int(requireEnvironment(env, "RRDB_PORT")),
                "database": requireEnvironment(env, "RRDB_NAME"),
            },
            "opensearch": {
                "host": requireEnvironment(env, "OS_HOST"),
                "port": int(env.get("OS_PORT") or 25060),
                "clusterUuid": None,
            },
        }
    try:
        with open(path, "r") as targetFile:
            target = json.load(targetFile)
    except Exception as error:
        raise ValueError("Trusted cleanup target configuration is unavailable") from error
    if target.get("environment") != "production":
        raise ValueError("Trusted cleanup target is not production")
    postgresTarget = target.get("postgres")
    openSearchTarget = target.get("opensearch")
    if not isinstance(postgresTarget, dict) or not isinstance(openSearchTarget, dict):
        raise ValueError("Trusted cleanup target is malformed")
    requiredPostgres = {"host", "port", "database"}
    requiredOpenSearch = {"host", "port", "clusterUuid"}
    if not requiredPostgres.issubset(postgresTarget) or not requiredOpenSearch.issubset(openSearchTarget):
        raise ValueError("Trusted cleanup target is incomplete")
    return target


class CleanupCursorStore:
    def __init__(self, path=CURSOR_PATH):
        self.path = path
        self.values = self._load()

    def _load(self):
        if not os.path.exists(self.path):
            return {}
        try:
            with open(self.path, "r") as cursorFile:
                values = json.load(cursorFile)
        except Exception as error:
            raise ValueError("Cleanup cursor is unreadable") from error
        if not isinstance(values, dict):
            raise ValueError("Cleanup cursor is malformed")
        for index, value in values.items():
            if index not in {config[0] for config in INDEX_CONFIGS} or not isinstance(value, list) or len(value) not in {1, 2}:
                raise ValueError("Cleanup cursor is malformed")
        return {index: value for index, value in values.items() if len(value) == 1}

    def get(self, index):
        return self.values.get(index)

    def save(self, index, sortValues):
        if index not in {config[0] for config in INDEX_CONFIGS}:
            raise ValueError("Unsupported cleanup cursor index")
        if not isinstance(sortValues, list) or len(sortValues) != 1:
            raise ValueError("Cleanup cursor sort values are malformed")
        self.values[index] = sortValues
        self._write()

    def clear(self, index):
        if index in self.values:
            del self.values[index]
            self._write()

    def _write(self):
        directory = os.path.dirname(self.path)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        temporaryPath = None
        try:
            with tempfile.NamedTemporaryFile(
                    mode="w", dir=directory, prefix="removeold-cursor-", delete=False) as cursorFile:
                temporaryPath = cursorFile.name
                json.dump(self.values, cursorFile, sort_keys=True)
                cursorFile.write("\n")
            os.chmod(temporaryPath, 0o600)
            os.replace(temporaryPath, self.path)
        finally:
            if temporaryPath is not None and os.path.exists(temporaryPath):
                os.unlink(temporaryPath)


class OpenSearchCleanupGateway:
    def __init__(self, client, requestTimeout=DEFAULT_REQUEST_TIMEOUT,
                 maxRetries=DEFAULT_MAX_RETRIES, sleep=time.sleep, expectedClusterUuid=None):
        self.client = client
        self.requestTimeout = requestTimeout
        self.maxRetries = maxRetries
        self.sleep = sleep
        self.moreWorkMayRemain = {}
        self.openPitIds = set()
        self.expectedClusterUuid = expectedClusterUuid
        self.sortFields = {}

    def preflight(self, mode, cutoff):
        results = {"clusterUuid": None, "indices": {}}
        clusterInfo = self.client.info()
        if self.expectedClusterUuid and clusterInfo.get("cluster_uuid") != self.expectedClusterUuid:
            raise RuntimeError("OpenSearch cluster identity did not match trusted target")

        results["clusterUuid"] = clusterInfo["cluster_uuid"]
        runStartedAt = cutoff + datetime.timedelta(days=RETENTION_DAYS)
        recentCutoff = runStartedAt - datetime.timedelta(days=1)
        for index, idColumn in INDEX_CONFIGS:
            if not self.client.indices.exists(index=index):
                raise RuntimeError(f"Required OpenSearch index does not exist: {index}")
            resolved = self.client.indices.get(index=index)
            if set(resolved.keys()) != {index}:
                raise RuntimeError(f"OpenSearch target did not resolve to exact index: {index}")
            mapping = self.client.indices.get_mapping(index=index)
            properties = mapping.get(index, {}).get("mappings", {}).get("properties", {})
            if properties.get("created_date", {}).get("type") != "date":
                raise RuntimeError(f"Unexpected created_date mapping for {index}")
            if (index == "posts2"
                    and properties.get("subreddit", {}).get("type") != "keyword"):
                raise RuntimeError(f"Unexpected subreddit mapping for {index}")
            self.sortFields[index] = "created_date"
            settings = self.client.indices.get_settings(
                index=index, include_defaults=True, flat_settings=True
            )
            indexSettings = settings.get(index, {})
            effectiveSettings = dict(indexSettings.get("defaults", {}))
            effectiveSettings.update(indexSettings.get("settings", {}))
            writeBlock = str(effectiveSettings.get("index.blocks.write", "")).lower()
            readOnlyBlock = str(effectiveSettings.get("index.blocks.read_only", "")).lower()
            allowDeleteBlock = str(
                effectiveSettings.get("index.blocks.read_only_allow_delete", "")
            ).lower()
            if any(value not in {"true", "false"}
                   for value in (writeBlock, readOnlyBlock, allowDeleteBlock)):
                raise RuntimeError(f"OpenSearch index block state is incomplete: {index}")
            if (writeBlock == "true" or readOnlyBlock == "true"
                    or (mode == DELETE_MODE and allowDeleteBlock == "true")):
                raise RuntimeError(f"OpenSearch index is write blocked: {index}")
            health = self.client.cluster.health(index=index)
            if health.get("status") not in {"green", "yellow"}:
                raise RuntimeError(f"OpenSearch index health is not usable: {index}")
            oldDocumentCount = self.client.count(
                index=index,
                body={"query": {"range": {"created_date": {"lte": cutoff.isoformat()}}}},
            ).get("count")
            protectedSubredditOldCount = 0
            if index == "posts2":
                protectedSubredditOldCount = self.client.count(
                    index=index,
                    body={"query": {"bool": {
                        "filter": [
                            {"range": {"created_date": {"lte": cutoff.isoformat()}}},
                            {"terms": {"subreddit": sorted(PROTECTED_POST_SUBREDDITS)}},
                        ],
                    }}},
                ).get("count")
            oldCandidateCount = oldDocumentCount - protectedSubredditOldCount \
                if isinstance(oldDocumentCount, int) \
                and isinstance(protectedSubredditOldCount, int) else None
            recentCount = self.client.count(
                index=index,
                body={"query": {"range": {"created_date": {"gte": recentCutoff.isoformat()}}}},
            ).get("count")
            stats = self.client.indices.stats(index=index, metric="docs,store")
            indexStats = stats.get("indices", {}).get(index, {}).get("total", {})
            documentCount = indexStats.get("docs", {}).get("count")
            storeBytes = indexStats.get("store", {}).get("size_in_bytes")
            if any(not isinstance(value, int) or value < 0
                   for value in (
                       oldDocumentCount, oldCandidateCount, protectedSubredditOldCount,
                       recentCount, documentCount, storeBytes,
                   )):
                raise RuntimeError(f"OpenSearch preflight metrics are incomplete: {index}")
            mappingSummary = {
                "created_date": "date",
                "pagination": "timestamp-only-best-effort",
                "persistentCursorSupported": True,
            }
            if index == "posts2":
                mappingSummary["subreddit"] = "keyword"
            results["indices"][index] = {
                "oldDocumentCount": oldDocumentCount,
                "oldCandidateCount": oldCandidateCount,
                "protectedSubredditOldCount": protectedSubredditOldCount,
                "recentIngestionCount": recentCount,
                "documentCount": documentCount,
                "storeBytes": storeBytes,
                "health": health.get("status"),
                "mapping": mappingSummary,
                "blocks": {
                    "write": writeBlock == "true",
                    "readOnly": readOnlyBlock == "true",
                    "readOnlyAllowDelete": allowDeleteBlock == "true",
                },
            }
        return results

    def findReferenceEvidence(self, index, referenceIds, documentRange, limit,
                              timeoutSeconds=None):
        if index not in self.sortFields:
            raise RuntimeError("OpenSearch preflight did not establish a stable sort field")
        if not referenceIds:
            return []
        response = self.client.search(
            index=index,
            body={
                "size": len(referenceIds),
                "_source": False,
                "fields": ["created_date"],
                "query": {"bool": {"filter": [
                    {"ids": {"values": referenceIds}},
                    {"range": {"created_date": documentRange}},
                ]}},
                "sort": [{"created_date": {"order": "asc"}}],
            },
            request_timeout=min(self.requestTimeout, timeoutSeconds)
            if timeoutSeconds is not None else self.requestTimeout,
        )
        hits = response.get("hits", {}).get("hits", [])
        referenceIdSet = set(referenceIds)
        candidates = []
        for hit in hits:
            if hit.get("_id") not in referenceIdSet:
                raise RuntimeError("OpenSearch returned an unexpected reference evidence ID")
            if not hit.get("sort"):
                raise RuntimeError("OpenSearch evidence candidate lacked created date sort value")
            candidates.append({"_id": hit["_id"], "sort": [hit["sort"][0], hit["_id"]]})
        return sorted(candidates, key=lambda candidate: candidate["sort"])[:limit]

    def openPit(self, index):
        response = self.client.transport.perform_request(
            method="POST",
            url=f"/{index}/_search/point_in_time",
            params={"keep_alive": "2m"},
        )
        pitId = response.get("pit_id")
        if not pitId:
            raise RuntimeError(f"OpenSearch did not return PIT id for {index}")
        self.openPitIds.add(pitId)
        return pitId

    def closePit(self, pitId):
        response = self.client.transport.perform_request(
            method="DELETE",
            url="/_search/point_in_time",
            body={"pit_id": [pitId]},
        )
        self.openPitIds.discard(pitId)
        pitResults = response.get("pits")
        if pitResults is not None and not all(result.get("successful") for result in pitResults):
            raise RuntimeError("OpenSearch did not close every PIT")
        if pitResults is None and response.get("succeeded") is False:
            raise RuntimeError("OpenSearch PIT close failed")

    def iterateCandidateBatches(self, index, cutoff, batchSize, maxCandidates, deadline,
                                startAfter=None, stratified=False):
        if index not in self.sortFields:
            raise RuntimeError("OpenSearch preflight did not establish a stable sort field")
        pitId = self.openPit(index)
        yielded = 0
        try:
            if stratified:
                quotas = [maxCandidates // 3] * 3
                for offset in range(maxCandidates % 3):
                    quotas[offset] += 1
                strata = getAgeStrata(
                    cutoff, cutoff + datetime.timedelta(days=RETENTION_DAYS)
                )
                windows = tuple(
                    (stratum["documentRange"], quota, None)
                    for stratum, quota in zip(strata, quotas)
                )
            else:
                windows = (({"lte": cutoff.isoformat()}, maxCandidates, startAfter),)

            for rangeFilter, windowLimit, windowStartAfter in windows:
                if windowLimit <= 0 or time.monotonic() >= deadline:
                    continue
                windowYielded = 0
                searchAfter = windowStartAfter
                windowExhausted = False
                while windowYielded < windowLimit and time.monotonic() < deadline:
                    remaining = windowLimit - windowYielded
                    pageSize = min(batchSize, remaining)
                    requestSize = pageSize + 1 if remaining <= batchSize else pageSize
                    pageRange = dict(rangeFilter)
                    if searchAfter is not None:
                        pageRange["gt"] = searchAfter[0]
                    candidateQuery = {"range": {"created_date": pageRange}}
                    if index == "posts2":
                        candidateQuery = {"bool": {
                            "filter": [{"range": {"created_date": pageRange}}],
                            "must_not": [{"terms": {
                                "subreddit": sorted(PROTECTED_POST_SUBREDDITS),
                            }}],
                        }}
                    body = {
                        "size": requestSize,
                        "_source": False,
                        "seq_no_primary_term": True,
                        "pit": {"id": pitId, "keep_alive": "2m"},
                        "query": candidateQuery,
                        "sort": [
                            {"created_date": {"order": "asc"}},
                        ],
                    }
                    if index == "posts2":
                        body["fields"] = ["subreddit"]

                    response = self.client.search(
                        body=body,
                        request_timeout=min(
                            self.requestTimeout,
                            max(0.001, deadline - time.monotonic()),
                        ),
                    )
                    rawHits = response.get("hits", {}).get("hits", [])
                    if not rawHits:
                        windowExhausted = True
                        break
                    hasExtraHit = len(rawHits) > pageSize
                    hits = rawHits[:pageSize]
                    candidates = []
                    for hit in hits:
                        if (hit.get("_id") is None or hit.get("_seq_no") is None
                                or hit.get("_primary_term") is None):
                            raise RuntimeError(
                                "OpenSearch candidate lacked optimistic-concurrency metadata"
                            )
                        if not hit.get("sort") or len(hit["sort"]) != 1:
                            raise RuntimeError(
                                "OpenSearch candidate lacked pagination sort values"
                            )
                        candidate = {
                            "_id": hit["_id"],
                            "_seq_no": hit["_seq_no"],
                            "_primary_term": hit["_primary_term"],
                            "sort": hit["sort"],
                        }
                        if index == "posts2":
                            subredditValues = hit.get("fields", {}).get("subreddit")
                            if (not isinstance(subredditValues, list)
                                    or len(subredditValues) != 1
                                    or not isinstance(subredditValues[0], str)
                                    or not subredditValues[0].strip()):
                                raise RuntimeError(
                                    "OpenSearch candidate lacked a single subreddit value"
                                )
                            candidate["subreddit"] = subredditValues[0].strip().lower()
                        candidates.append(candidate)
                    yielded += len(candidates)
                    windowYielded += len(candidates)
                    searchAfter = hits[-1]["sort"]
                    yield candidates
                    if hasExtraHit:
                        self.moreWorkMayRemain[index] = True
                        break
                    if len(rawHits) < requestSize:
                        windowExhausted = True
                        break
                if windowYielded >= windowLimit and not windowExhausted:
                    self.moreWorkMayRemain[index] = True
            if time.monotonic() >= deadline:
                self.moreWorkMayRemain[index] = True
        finally:
            self.closePit(pitId)

    def deleteCandidates(self, index, candidates, deadline=None):
        if not candidates:
            return []
        pending = list(candidates)
        completed = []
        attempt = 0
        while pending:
            if deadline is not None and time.monotonic() >= deadline:
                completed.extend({
                    "outcome": "failed", "id": candidate["_id"],
                    "status": "runtimeLimit",
                } for candidate in pending)
                return completed
            actions = []
            for candidate in pending:
                actions.append({"delete": {
                    "_index": index,
                    "_id": candidate["_id"],
                    "if_seq_no": candidate["_seq_no"],
                    "if_primary_term": candidate["_primary_term"],
                }})
            try:
                response = self.client.bulk(
                    body=actions,
                    refresh=False,
                    request_timeout=min(
                        self.requestTimeout,
                        max(0.001, deadline - time.monotonic()),
                    ) if deadline is not None else self.requestTimeout,
                )
            except Exception as error:
                if (attempt >= self.maxRetries
                        or (deadline is not None and time.monotonic() >= deadline)):
                    completed.extend({
                        "outcome": "failed", "id": candidate["_id"],
                        "status": "requestError", "error": type(error).__name__,
                    } for candidate in pending)
                    return completed
                attempt += 1
                sleepSeconds = min(2 ** attempt, 5)
                if deadline is not None:
                    sleepSeconds = min(
                        sleepSeconds, max(0, deadline - time.monotonic())
                    )
                if sleepSeconds > 0:
                    self.sleep(sleepSeconds)
                continue

            items = response.get("items", [])
            if len(items) != len(pending):
                completed.extend({
                    "outcome": "failed", "id": candidate["_id"],
                    "status": "malformedResponse",
                } for candidate in pending)
                return completed
            retry = []
            for candidate, item in zip(pending, items):
                result = item.get("delete", {})
                status = result.get("status")
                if status is not None and 200 <= status < 300:
                    completed.append({"outcome": "deleted", "id": candidate["_id"]})
                elif status == 404 and result.get("result") == "not_found" and not result.get("error"):
                    completed.append({"outcome": "alreadyMissing", "id": candidate["_id"]})
                elif status == 409:
                    completed.append({"outcome": "changedDeferred", "id": candidate["_id"]})
                elif status in TRANSIENT_STATUS_CODES and attempt < self.maxRetries:
                    retry.append(candidate)
                else:
                    completed.append({"outcome": "failed", "id": candidate["_id"], "status": status})
            pending = retry
            if pending:
                attempt += 1
                sleepSeconds = min(2 ** attempt, 5)
                if deadline is not None:
                    sleepSeconds = min(
                        sleepSeconds, max(0, deadline - time.monotonic())
                    )
                if sleepSeconds > 0:
                    self.sleep(sleepSeconds)
        return completed

    def close(self):
        closeErrors = []
        for pitId in list(self.openPitIds):
            try:
                self.closePit(pitId)
            except Exception as error:
                closeErrors.append(error)
        try:
            self.client.close()
        finally:
            if closeErrors:
                raise RuntimeError("Failed to close OpenSearch PIT") from closeErrors[0]


def createOpenSearchGateway(mode, env=None, trustedTarget=None):
    if env is None:
        env = os.environ
    from opensearchpy import OpenSearch

    host = str(env.get("SUMMARYBOT_CLEANUP_OS_HOST") or requireEnvironment(env, "OS_HOST"))
    port = int(env.get("SUMMARYBOT_CLEANUP_OS_PORT") or env.get("OS_PORT") or 25060)
    caCert = str(env.get("SUMMARYBOT_CLEANUP_OS_CA_CERT")
                 or os.path.expanduser("~/env/os-ca-certificate.crt"))
    credentialKind = "READ" if mode == DRY_RUN_MODE else "DELETE"
    user = str(env.get(f"SUMMARYBOT_CLEANUP_OS_{credentialKind}_USER")
               or requireEnvironment(env, "OS_USER"))
    password = str(env.get(f"SUMMARYBOT_CLEANUP_OS_{credentialKind}_PASSWORD")
                   or requireEnvironment(env, "OS_PASSWORD"))

    if not os.path.isfile(caCert):
        raise ValueError("Cleanup OpenSearch trust root does not exist")

    client = OpenSearch(
        hosts=[{"host": host, "port": port}],
        http_compress=True,
        http_auth=(user, password),
        use_ssl=True,
        verify_certs=True,
        ssl_assert_hostname=host,
        ssl_show_warn=True,
        ca_certs=caCert,
        timeout=DEFAULT_REQUEST_TIMEOUT,
        max_retries=0,
        retry_on_timeout=False,
    )
    return OpenSearchCleanupGateway(
        client,
        expectedClusterUuid=str(trustedTarget.get("clusterUuid"))
        if trustedTarget and trustedTarget.get("clusterUuid") else None,
    )


def jsonDefault(value):
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    raise TypeError(f"Cannot serialize {type(value).__name__}")


def getExitCode(summary):
    return 0 if summary.get("status") in {"inactive", "success", "partialProgress"} else 1


def main(env=None, output=print):
    if env is None:
        env = os.environ
    try:
        mode = getMode(env)
    except Exception as error:
        output(json.dumps({"mode": "invalid", "status": "invalidMode", "error": str(error)}))
        return 2

    if mode == INACTIVE_MODE:
        output(json.dumps({"mode": INACTIVE_MODE, "status": "inactive"}))
        return 0

    openSearchGateway = None
    protectionStore = None
    startedAt = time.monotonic()
    runStartedAt = datetime.datetime.now(datetime.timezone.utc)
    try:
        settings = getSettings(env)

        revision = requireEnvironment(env, "GIT_COMMIT")
        if len(revision) != 40 or any(character not in "0123456789abcdefABCDEF" for character in revision):
            raise ValueError("GIT_COMMIT must be a full immutable revision")
        configuredSampleKey = env.get("SUMMARYBOT_CLEANUP_SAMPLE_HASH_KEY")
        if configuredSampleKey:
            sampleHashKey = str(configuredSampleKey).encode("utf-8")
        elif mode == DRY_RUN_MODE:
            sampleHashKey = hashlib.sha256(
                (requireEnvironment(env, "OS_PASSWORD") + ":" +
                 requireEnvironment(env, "RRDB_PASSWORD")).encode("utf-8")
            ).digest()
        else:
            raise ValueError("Missing required cleanup sample hash key")
        if len(sampleHashKey) < 32:
            raise ValueError("Cleanup sample hash key must contain at least 32 bytes")
        cursorStore = CleanupCursorStore()
        openSearchGateway = createOpenSearchGateway(mode, env)
        from db.roundup_cleanup_db_helper import createProtectionStore
        protectionStore = createProtectionStore(
            env
        )
        summary = runCleanup(
            mode,
            openSearchGateway,
            protectionStore,
            now=runStartedAt,
            batchSize=settings["batchSize"],
            maxCandidates=settings["maxCandidates"],
            maxSeconds=settings["maxSeconds"],
            sampleHashKey=sampleHashKey,
            cursorStore=cursorStore,
            revision=revision.lower(),
        )
        summary["targetEnvironment"] = "configured-environment"
        output(json.dumps(summary, default=jsonDefault, sort_keys=True))
        return getExitCode(summary)
    except Exception as error:
        if openSearchGateway is not None and protectionStore is None:
            try:
                openSearchGateway.close()
            except Exception:
                pass
        output(json.dumps({
            "mode": mode,
            "status": "failed",
            "cutoff": (runStartedAt - datetime.timedelta(days=RETENTION_DAYS)).isoformat(),
            "durationSeconds": round(time.monotonic() - startedAt, 3),
            "error": str(error),
        }, sort_keys=True))
        return 1
