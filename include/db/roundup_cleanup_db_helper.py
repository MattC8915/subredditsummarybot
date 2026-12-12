import os


ROUNDUP_LIFECYCLE_LOCK_KEY = 724193381102
ROUNDUP_CLEANUP_RUN_LOCK_KEY = 724193381103
ALLOWED_ID_COLUMNS = {"post_id", "comment_id"}
DEFAULT_LOCK_TIMEOUT_MS = 5000
DEFAULT_STATEMENT_TIMEOUT_MS = 20000
MAX_REFERENCE_SAMPLE_IDS = 300
REFERENCE_ROUNDUP_SAMPLE_LIMIT = 20


class RoundupProtectionStore:
    def __init__(self, runConnection, batchConnection,
                 lockTimeoutMs=DEFAULT_LOCK_TIMEOUT_MS,
                 statementTimeoutMs=DEFAULT_STATEMENT_TIMEOUT_MS,
                 expectedDatabase=None,
                 requireRestrictedRole=True):
        self.runConnection = runConnection
        self.batchConnection = batchConnection
        self.lockTimeoutMs = lockTimeoutMs
        self.statementTimeoutMs = statementTimeoutMs
        self.runCursor = None
        self.expectedDatabase = expectedDatabase
        self.requireRestrictedRole = requireRestrictedRole

    def acquireRunLock(self):
        self.runConnection.autocommit = False
        self.runCursor = self.runConnection.cursor()
        self.runCursor.execute("BEGIN ISOLATION LEVEL READ COMMITTED READ ONLY")
        self.runCursor.execute(
            "SELECT set_config('statement_timeout', %s, true)",
            (f"{self.statementTimeoutMs}ms",),
        )
        self.runCursor.execute(
            "SELECT roles.rolsuper, "
            "has_table_privilege(current_user, 'public.roundup_posts', 'SELECT'), "
            "has_table_privilege(current_user, 'public.roundup', 'SELECT'), "
            "(has_table_privilege(current_user, 'public.roundup_posts', 'INSERT') OR "
            "has_table_privilege(current_user, 'public.roundup_posts', 'UPDATE') OR "
            "has_table_privilege(current_user, 'public.roundup_posts', 'DELETE') OR "
            "has_table_privilege(current_user, 'public.roundup_posts', 'TRUNCATE') OR "
            "has_table_privilege(current_user, 'public.roundup', 'INSERT') OR "
            "has_table_privilege(current_user, 'public.roundup', 'UPDATE') OR "
            "has_table_privilege(current_user, 'public.roundup', 'DELETE') OR "
            "has_table_privilege(current_user, 'public.roundup', 'TRUNCATE')), "
            "(has_any_column_privilege(current_user, 'public.roundup_posts', "
            "'INSERT,UPDATE') OR "
            "has_any_column_privilege(current_user, 'public.roundup', 'INSERT,UPDATE')), "
            "current_database() "
            "FROM pg_roles roles WHERE roles.rolname = current_user"
        )
        roleAccess = self.runCursor.fetchone()
        if (not roleAccess or not roleAccess[1] or not roleAccess[2]
                or (self.requireRestrictedRole and (roleAccess[0] or roleAccess[3] or roleAccess[4]))
                or (self.expectedDatabase and roleAccess[5] != self.expectedDatabase)):
            raise RuntimeError("Cleanup PostgreSQL role is not read-only for roundup evidence")
        self.runCursor.execute(
            "SELECT pg_try_advisory_xact_lock(%s)",
            (ROUNDUP_CLEANUP_RUN_LOCK_KEY,),
        )
        result = self.runCursor.fetchone()
        return bool(result and result[0])

    def runProtectedBatch(self, idColumn, ids, callback, timeoutMs=None):
        if idColumn not in ALLOWED_ID_COLUMNS:
            raise ValueError("Unsupported roundup protection column")
        if not ids:
            return callback(set())

        self.batchConnection.autocommit = False
        batchCursor = self.batchConnection.cursor()
        try:
            effectiveTimeoutMs = min(self.statementTimeoutMs, timeoutMs) \
                if timeoutMs is not None else self.statementTimeoutMs
            effectiveLockTimeoutMs = min(self.lockTimeoutMs, effectiveTimeoutMs)
            batchCursor.execute("BEGIN ISOLATION LEVEL READ COMMITTED READ ONLY")
            batchCursor.execute(
                "SELECT set_config('lock_timeout', %s, true)",
                (f"{effectiveLockTimeoutMs}ms",),
            )
            batchCursor.execute(
                "SELECT set_config('statement_timeout', %s, true)",
                (f"{effectiveTimeoutMs}ms",),
            )

            select = (f"SELECT DISTINCT {idColumn} FROM roundup_posts "
                      f"WHERE {idColumn} = ANY(%s) AND {idColumn} IS NOT NULL")
            batchCursor.execute(select, (list(ids),))
            protected = {row[0] for row in batchCursor.fetchall() if row and row[0] is not None}
            return callback(protected)
        finally:
            try:
                self.batchConnection.rollback()
            finally:
                batchCursor.close()

    def getReferenceSampleIds(self, idColumn, lowerRoundupDate, upperRoundupDate,
                              limit, timeoutMs=None):
        if idColumn not in ALLOWED_ID_COLUMNS:
            raise ValueError("Unsupported roundup protection column")
        if not isinstance(limit, int) or limit < 1 or limit > MAX_REFERENCE_SAMPLE_IDS:
            raise ValueError("Reference sample limit is out of range")
        if upperRoundupDate is None:
            raise ValueError("Reference sample upper date is required")
        effectiveTimeoutMs = min(self.statementTimeoutMs, timeoutMs) \
            if timeoutMs is not None else self.statementTimeoutMs
        self.runCursor.execute(
            "SELECT set_config('statement_timeout', %s, true)",
            (f"{effectiveTimeoutMs}ms",),
        )

        query = (
            f"SELECT rp.{idColumn} FROM ("
            "SELECT r.id, r.date FROM roundup r WHERE r.date <= %s "
            "AND EXISTS (SELECT 1 FROM roundup_posts refs "
            f"WHERE refs.roundup_id = r.id AND refs.{idColumn} IS NOT NULL) "
            "ORDER BY r.date DESC, r.id DESC LIMIT %s"
            ") sampled JOIN roundup_posts rp ON rp.roundup_id = sampled.id "
            f"WHERE rp.{idColumn} IS NOT NULL GROUP BY rp.{idColumn} "
            f"ORDER BY max(sampled.date) DESC, rp.{idColumn} LIMIT %s"
        )
        self.runCursor.execute(query, (upperRoundupDate, REFERENCE_ROUNDUP_SAMPLE_LIMIT, limit))
        sampleIds = []
        seenIds = set()
        for row in self.runCursor.fetchall():
            if not row or row[0] is None or row[0] in seenIds:
                continue
            seenIds.add(row[0])
            sampleIds.append(row[0])
        return sampleIds

    def close(self):
        connections = [self.runConnection, self.batchConnection]
        errors = []
        for connection in connections:
            if connection is None:
                continue
            try:
                connection.rollback()
            except Exception as error:
                errors.append(error)
            try:
                connection.close()
            except Exception as error:
                errors.append(error)
        if errors:
            raise RuntimeError("Failed to close cleanup PostgreSQL connections") from errors[0]


def requireEnvironment(env, name):
    value = env.get(name)
    if value is None or not str(value).strip():
        raise ValueError(f"Missing required cleanup environment variable: {name}")
    return str(value).strip()


def createPostgresConnection(env=None, trustedTarget=None, allowExistingEnv=True):
    if env is None:
        env = os.environ
    import psycopg2

    if allowExistingEnv:
        host = str(env.get("SUMMARYBOT_CLEANUP_PG_HOST") or requireEnvironment(env, "RRDB_HOST"))
        port = int(env.get("SUMMARYBOT_CLEANUP_PG_PORT") or requireEnvironment(env, "RRDB_PORT"))
        dbname = str(env.get("SUMMARYBOT_CLEANUP_PG_DATABASE") or requireEnvironment(env, "RRDB_NAME"))
        user = str(env.get("SUMMARYBOT_CLEANUP_PG_USER") or requireEnvironment(env, "RRDB_USER"))
        password = str(env.get("SUMMARYBOT_CLEANUP_PG_PASSWORD") or requireEnvironment(env, "RRDB_PASSWORD"))
        sslRootCert = str(env.get("SUMMARYBOT_CLEANUP_PG_SSLROOTCERT")
                              or os.path.expanduser("~/env/os-ca-certificate.crt"))
    else:
        host = requireEnvironment(env, "SUMMARYBOT_CLEANUP_PG_HOST")
        port = int(requireEnvironment(env, "SUMMARYBOT_CLEANUP_PG_PORT"))
        dbname = requireEnvironment(env, "SUMMARYBOT_CLEANUP_PG_DATABASE")
        user = requireEnvironment(env, "SUMMARYBOT_CLEANUP_PG_USER")
        password = requireEnvironment(env, "SUMMARYBOT_CLEANUP_PG_PASSWORD")
        sslRootCert = requireEnvironment(env, "SUMMARYBOT_CLEANUP_PG_SSLROOTCERT")


    if not os.path.isfile(sslRootCert):
        raise ValueError("Cleanup PostgreSQL trust root does not exist")

    return psycopg2.connect(
        host=host,
        port=port,
        dbname=dbname,
        user=user,
        password=password,
        sslmode="verify-full",
        sslrootcert=sslRootCert,
        connect_timeout=10,
        application_name="summarybot_removeold",
    )


def createProtectionStore(env=None, trustedTarget=None, allowExistingEnv=True):
    runConnection = createPostgresConnection(env, trustedTarget, allowExistingEnv)
    try:
        batchConnection = createPostgresConnection(env, trustedTarget, allowExistingEnv)
    except Exception:
        runConnection.close()
        raise
    return RoundupProtectionStore(
        runConnection,
        batchConnection,
        expectedDatabase=None,
        requireRestrictedRole=False,
    )
