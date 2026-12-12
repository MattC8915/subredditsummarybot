import time
import uuid

import psycopg2

from util import Const


CLAIM_TABLE = "public.score_refresh_claim"
ALLOWED_ENTITY_TYPES = {"post", "comment"}
MAX_CLAIMS = 100
DEFAULT_LEASE_SECONDS = 5 * 60
DEFAULT_LOCK_TIMEOUT_MS = 50
DEFAULT_STATEMENT_TIMEOUT_MS = 10 * 1000
DEFAULT_FALLBACK_SWEEP_SECONDS = 10
DEFAULT_PERSISTENCE_TIMEOUT_SECONDS = 20
DEFAULT_IDLE_TRANSACTION_TIMEOUT_MS = 30 * 1000


class ScoreRefreshClaimStore:
    def __init__(self, connection, leaseSeconds=DEFAULT_LEASE_SECONDS,
                 lockTimeoutMs=DEFAULT_LOCK_TIMEOUT_MS,
                 statementTimeoutMs=DEFAULT_STATEMENT_TIMEOUT_MS,
                 fallbackSweepSeconds=DEFAULT_FALLBACK_SWEEP_SECONDS,
                 persistenceTimeoutSeconds=DEFAULT_PERSISTENCE_TIMEOUT_SECONDS,
                 idleTransactionTimeoutMs=DEFAULT_IDLE_TRANSACTION_TIMEOUT_MS,
                 monotonic=time.monotonic):
        self.connection = connection
        self.connection.autocommit = False
        self.leaseSeconds = leaseSeconds
        self.lockTimeoutMs = lockTimeoutMs
        self.statementTimeoutMs = statementTimeoutMs
        self.fallbackSweepSeconds = fallbackSweepSeconds
        self.persistenceTimeoutSeconds = persistenceTimeoutSeconds
        self.idleTransactionTimeoutMs = idleTransactionTimeoutMs
        self.monotonic = monotonic

    def acquireClaims(self, entityType, claimTokens, timeoutSeconds=None):
        requests = self._validateClaims(entityType, claimTokens)
        if not requests:
            return self._claimResult()

        acquisitionDeadline = None
        if timeoutSeconds is not None:
            timeoutSeconds = max(0, float(timeoutSeconds))
            if timeoutSeconds <= 0:
                return self._claimResult(
                    unattempted=[redditId for redditId, ownerToken in requests]
                )
            acquisitionDeadline = self.monotonic() + timeoutSeconds

        try:
            remainingSeconds = self._remainingSeconds(acquisitionDeadline)
            if remainingSeconds is not None and remainingSeconds <= 0:
                return self._claimResult(
                    unattempted=[redditId for redditId, ownerToken in requests]
                )
            acquired = self._acquireRequests(
                entityType,
                requests,
                self._clampedLockTimeoutMs(remainingSeconds),
                self._clampedStatementTimeoutMs(remainingSeconds),
            )
            self.connection.commit()
            acquiredIds = set(acquired.keys())
            return self._claimResult(
                acquired=acquired,
                contended=[redditId for redditId, ownerToken in requests
                           if redditId not in acquiredIds],
            )
        except psycopg2.errors.LockNotAvailable:
            self.connection.rollback()

        return self._acquireIndividually(
            entityType, requests, acquisitionDeadline=acquisitionDeadline
        )

    def releaseClaims(self, entityType, claimTokens):
        requests = self._validateClaims(entityType, claimTokens)
        if not requests:
            return []
        cursor = self.connection.cursor()
        try:
            self._begin(cursor, self.lockTimeoutMs)
            cursor.execute(
                "WITH requested AS ("
                "SELECT * FROM unnest(%s::text[], %s::text[]) "
                "AS request(reddit_id, owner_token)"
                ") "
                f"DELETE FROM {CLAIM_TABLE} claim USING requested "
                "WHERE claim.entity_type = %s "
                "AND claim.reddit_id = requested.reddit_id "
                "AND claim.owner_token = requested.owner_token::uuid "
                "RETURNING claim.reddit_id",
                self._requestParameters(requests, entityType),
            )
            released = [row[0] for row in cursor.fetchall()]
            self.connection.commit()
            return released
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def runFencedPersistence(self, entityType, claimTokens, callback, timeoutSeconds=None):
        requests = self._validateClaims(entityType, claimTokens)
        if not requests:
            return {"result": None, "finalized": [], "expired": []}

        cursor = self.connection.cursor()
        try:
            self._begin(cursor, self.lockTimeoutMs,
                        idleTransactionTimeoutMs=self.idleTransactionTimeoutMs)
            cursor.execute(
                "WITH requested AS ("
                "SELECT * FROM unnest(%s::text[], %s::text[]) "
                "AS request(reddit_id, owner_token)"
                ") "
                "SELECT claim.reddit_id, claim.owner_token::text, "
                "EXTRACT(EPOCH FROM (claim.expires_at - clock_timestamp())) "
                f"FROM {CLAIM_TABLE} claim JOIN requested "
                "ON claim.reddit_id = requested.reddit_id "
                "AND claim.owner_token = requested.owner_token::uuid "
                "WHERE claim.entity_type = %s "
                "AND claim.expires_at > clock_timestamp() "
                "ORDER BY claim.reddit_id "
                "FOR UPDATE OF claim",
                self._requestParameters(requests, entityType),
            )
            rows = cursor.fetchall()
            activeClaims = {row[0]: row[1] for row in rows}
            activeIds = set(activeClaims.keys())
            expired = [redditId for redditId, ownerToken in requests if redditId not in activeIds]

            if not activeClaims:
                self.connection.commit()
                return {"result": None, "finalized": [], "expired": expired}

            leaseRemaining = min(max(0.001, float(row[2])) for row in rows)
            requestTimeout = min(self.persistenceTimeoutSeconds, leaseRemaining)
            if timeoutSeconds is not None:
                requestTimeout = min(requestTimeout, max(0.001, float(timeoutSeconds)))
            result = callback(activeClaims, requestTimeout)

            activeRequests = [(redditId, activeClaims[redditId])
                              for redditId in sorted(activeClaims.keys())]
            cursor.execute(
                "WITH requested AS ("
                "SELECT * FROM unnest(%s::text[], %s::text[]) "
                "AS request(reddit_id, owner_token)"
                ") "
                f"DELETE FROM {CLAIM_TABLE} claim USING requested "
                "WHERE claim.entity_type = %s "
                "AND claim.reddit_id = requested.reddit_id "
                "AND claim.owner_token = requested.owner_token::uuid "
                "RETURNING claim.reddit_id",
                self._requestParameters(activeRequests, entityType),
            )
            finalized = [row[0] for row in cursor.fetchall()]
            self.connection.commit()
            return {"result": result, "finalized": finalized, "expired": expired}
        except Exception:
            try:
                self.connection.rollback()
            except Exception:
                pass
            try:
                self.releaseClaims(entityType, dict(requests))
            except Exception:
                pass
            raise
        finally:
            cursor.close()

    def close(self):
        errors = []
        try:
            self.connection.rollback()
        except Exception as error:
            errors.append(error)
        try:
            self.connection.close()
        except Exception as error:
            errors.append(error)
        if errors:
            raise RuntimeError("Failed to close score-refresh claim connection") from errors[0]

    def _acquireIndividually(self, entityType, requests, acquisitionDeadline=None):
        acquired = {}
        contended = []
        unattempted = []
        fallbackDeadline = self.monotonic() + self.fallbackSweepSeconds
        deadline = fallbackDeadline if acquisitionDeadline is None else min(
            fallbackDeadline, acquisitionDeadline
        )
        for index, request in enumerate(requests):
            remainingSeconds = deadline - self.monotonic()
            if remainingSeconds <= 0:
                unattempted.extend(redditId for redditId, ownerToken in requests[index:])
                break
            try:
                nextAcquired = self._acquireRequests(
                    entityType,
                    [request],
                    self._clampedLockTimeoutMs(remainingSeconds),
                    self._clampedStatementTimeoutMs(remainingSeconds),
                )
                self.connection.commit()
                if nextAcquired:
                    acquired.update(nextAcquired)
                else:
                    contended.append(request[0])
            except psycopg2.errors.LockNotAvailable:
                self.connection.rollback()
                contended.append(request[0])
            except Exception:
                self.connection.rollback()
                raise
        return self._claimResult(acquired, contended, unattempted)

    def _acquireRequests(self, entityType, requests, lockTimeoutMs, statementTimeoutMs=None):
        cursor = self.connection.cursor()
        try:
            self._begin(cursor, lockTimeoutMs, statementTimeoutMs=statementTimeoutMs)
            cursor.execute(
                "WITH requested AS ("
                "SELECT * FROM unnest(%s::text[], %s::text[]) "
                "AS request(reddit_id, owner_token)"
                ") "
                f"INSERT INTO {CLAIM_TABLE} (entity_type, reddit_id, owner_token, expires_at) "
                "SELECT %s, request.reddit_id, request.owner_token::uuid, "
                "clock_timestamp() + (%s * INTERVAL '1 second') "
                "FROM requested AS request "
                "ON CONFLICT (entity_type, reddit_id) DO UPDATE SET "
                "owner_token = EXCLUDED.owner_token, "
                "expires_at = EXCLUDED.expires_at "
                f"WHERE {CLAIM_TABLE}.expires_at <= clock_timestamp() "
                "RETURNING reddit_id, owner_token::text, expires_at",
                self._requestParameters(requests, entityType) + (self.leaseSeconds,),
            )
            return {
                row[0]: {"ownerToken": row[1], "expiresAt": row[2]}
                for row in cursor.fetchall()
            }
        finally:
            cursor.close()

    def _begin(self, cursor, lockTimeoutMs, idleTransactionTimeoutMs=None,
               statementTimeoutMs=None):
        if statementTimeoutMs is None:
            statementTimeoutMs = self.statementTimeoutMs
        cursor.execute("BEGIN ISOLATION LEVEL READ COMMITTED")
        cursor.execute(
            "SELECT set_config('lock_timeout', %s, true)",
            (f"{max(1, int(lockTimeoutMs))}ms",),
        )
        cursor.execute(
            "SELECT set_config('statement_timeout', %s, true)",
            (f"{max(1, int(statementTimeoutMs))}ms",),
        )
        if idleTransactionTimeoutMs is not None:
            cursor.execute(
                "SELECT set_config('idle_in_transaction_session_timeout', %s, true)",
                (f"{max(1, int(idleTransactionTimeoutMs))}ms",),
            )

    def _remainingSeconds(self, deadline):
        return None if deadline is None else deadline - self.monotonic()

    def _clampedLockTimeoutMs(self, remainingSeconds):
        if remainingSeconds is None:
            return self.lockTimeoutMs
        return min(self.lockTimeoutMs, max(1, int(remainingSeconds * 1000)))

    def _clampedStatementTimeoutMs(self, remainingSeconds):
        if remainingSeconds is None:
            return self.statementTimeoutMs
        return min(self.statementTimeoutMs, max(1, int(remainingSeconds * 1000)))

    def _validateClaims(self, entityType, claimTokens):
        if entityType not in ALLOWED_ENTITY_TYPES:
            raise ValueError("Unsupported score-refresh entity type")
        if claimTokens is None:
            return []
        requests = list(claimTokens.items()) if hasattr(claimTokens, "items") else list(claimTokens)
        if len(requests) > MAX_CLAIMS:
            raise ValueError("A score-refresh batch cannot exceed 100 claims")

        seenIds = set()
        seenTokens = set()
        validated = []
        for request in requests:
            if not isinstance(request, (tuple, list)) or len(request) != 2:
                raise ValueError("Each score-refresh claim requires an ID and owner token")
            redditId = str(request[0]).strip()
            if not redditId or redditId in seenIds:
                raise ValueError("Score-refresh Reddit IDs must be non-empty and unique")
            try:
                ownerToken = str(uuid.UUID(str(request[1])))
            except (AttributeError, TypeError, ValueError):
                raise ValueError("Score-refresh owner tokens must be UUIDs")
            if ownerToken in seenTokens:
                raise ValueError("Each score-refresh claim requires a unique owner token")
            seenIds.add(redditId)
            seenTokens.add(ownerToken)
            validated.append((redditId, ownerToken))
        return validated

    @staticmethod
    def _requestParameters(requests, entityType):
        return (
            [redditId for redditId, ownerToken in requests],
            [ownerToken for redditId, ownerToken in requests],
            entityType,
        )

    @staticmethod
    def _claimResult(acquired=None, contended=None, unattempted=None):
        return {
            "acquired": acquired or {},
            "contended": contended or [],
            "unattempted": unattempted or [],
        }


def createPostgresConnection():
    return psycopg2.connect(
        dbname=Const.summarybot_dbname,
        host=Const.summarybot_host,
        port=Const.summarybot_port,
        user=Const.summarybot_user,
        password=Const.summarybot_password,
        connect_timeout=10,
        application_name="summarybot_score_refresh",
    )


def createScoreRefreshClaimStore(connectionFactory=None, **options):
    factory = connectionFactory or createPostgresConnection
    connection = factory()
    try:
        return ScoreRefreshClaimStore(connection, **options)
    except Exception:
        try:
            connection.close()
        except Exception:
            pass
        raise
