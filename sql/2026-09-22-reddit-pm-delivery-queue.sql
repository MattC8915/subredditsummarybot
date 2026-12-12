BEGIN;

SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '30s';
SET LOCAL idle_in_transaction_session_timeout = '30s';
SET LOCAL search_path = public, pg_catalog;

DO $migration$
BEGIN
    IF to_regclass('public.reddit_pm_delivery') IS NULL THEN
        CREATE TABLE public.reddit_pm_delivery (
            id BIGSERIAL,
            recipient TEXT NOT NULL,
            subject TEXT NOT NULL,
            body TEXT NOT NULL,
            cadence TEXT NOT NULL,
            success_roundup_status public.roundup_status NOT NULL,
            expected_roundup_count INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending',
            enqueued_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            attempt_count INTEGER NOT NULL DEFAULT 0,
            rate_limit_count INTEGER NOT NULL DEFAULT 0,
            owner_token UUID,
            claim_expires_at TIMESTAMPTZ,
            finalization_outcome TEXT,
            last_failure_kind TEXT,
            last_failure_at TIMESTAMPTZ,
            quarantined_at TIMESTAMPTZ,
            CONSTRAINT reddit_pm_delivery_pkey PRIMARY KEY (id),
            CONSTRAINT reddit_pm_delivery_cadence_check
                CHECK (cadence IN ('daily', 'weekly', 'mixed')),
            CONSTRAINT reddit_pm_delivery_success_status_check
                CHECK (success_roundup_status IN ('good', 'super_good')),
            CONSTRAINT reddit_pm_delivery_expected_roundup_count_check
                CHECK (expected_roundup_count > 0),
            CONSTRAINT reddit_pm_delivery_state_check
                CHECK (state IN ('pending', 'claimed', 'finalizing', 'retryable', 'quarantined')),
            CONSTRAINT reddit_pm_delivery_attempt_count_check
                CHECK (attempt_count BETWEEN 0 AND 3),
            CONSTRAINT reddit_pm_delivery_rate_limit_count_check
                CHECK (rate_limit_count >= 0),
            CONSTRAINT reddit_pm_delivery_claim_check CHECK (
                ((state = 'claimed' OR state = 'finalizing')
                    AND owner_token IS NOT NULL AND claim_expires_at IS NOT NULL)
                OR ((state <> 'claimed' AND state <> 'finalizing')
                    AND owner_token IS NULL AND claim_expires_at IS NULL)
            ),
            CONSTRAINT reddit_pm_delivery_finalization_check CHECK (
                (state = 'finalizing' AND finalization_outcome IN (
                    'accepted', 'noexist', 'whitelist', 'invalid_user', 'empty'
                ))
                OR (state <> 'finalizing' AND finalization_outcome IS NULL)
            ),
            CONSTRAINT reddit_pm_delivery_failure_check CHECK (
                (last_failure_kind IS NULL AND last_failure_at IS NULL)
                OR (
                    last_failure_kind IS NOT NULL
                    AND last_failure_kind IN (
                        'rate_limit', 'http_429', 'reddit_ratelimit', 'transient',
                        'indeterminate', 'server_error', 'transport_failure',
                        'reddit_api_error', 'reddit_http_error', 'reddit_client_error',
                        'takeover'
                    )
                    AND last_failure_at IS NOT NULL
                )
            ),
            CONSTRAINT reddit_pm_delivery_quarantine_check CHECK (
                (state = 'quarantined' AND attempt_count = 3 AND quarantined_at IS NOT NULL)
                OR (state <> 'quarantined' AND quarantined_at IS NULL)
            )
        );
    ELSE
        IF EXISTS (
            WITH expected(name, type_name, not_null) AS (VALUES
                ('id','bigint',true), ('recipient','text',true), ('subject','text',true),
                ('body','text',true), ('cadence','text',true),
                ('success_roundup_status','roundup_status',true), ('state','text',true),
                ('expected_roundup_count','integer',true),
                ('enqueued_at','timestamp with time zone',true),
                ('next_attempt_at','timestamp with time zone',true),
                ('attempt_count','integer',true), ('rate_limit_count','integer',true),
                ('owner_token','uuid',false),
                ('claim_expires_at','timestamp with time zone',false),
                ('finalization_outcome','text',false),
                ('last_failure_kind','text',false),
                ('last_failure_at','timestamp with time zone',false),
                ('quarantined_at','timestamp with time zone',false)
            ), actual AS (
                SELECT a.attname::text AS name,
                       format_type(a.atttypid, a.atttypmod)::text AS type_name,
                       a.attnotnull AS not_null
                FROM pg_attribute a
                WHERE a.attrelid = 'public.reddit_pm_delivery'::regclass
                  AND a.attnum > 0 AND NOT a.attisdropped
            )
            (SELECT * FROM expected EXCEPT SELECT * FROM actual)
            UNION ALL
            (SELECT * FROM actual EXCEPT SELECT * FROM expected)
        ) THEN
            RAISE EXCEPTION 'public.reddit_pm_delivery has a different column definition';
        END IF;
        IF EXISTS (
            WITH expected(name, definition) AS (VALUES
                ('id', 'nextval(''reddit_pm_delivery_id_seq''::regclass)'),
                ('recipient', NULL), ('subject', NULL), ('body', NULL), ('cadence', NULL),
                ('success_roundup_status', NULL), ('state', '''pending''::text'),
                ('expected_roundup_count', NULL),
                ('enqueued_at', 'clock_timestamp()'),
                ('next_attempt_at', 'clock_timestamp()'),
                ('attempt_count', '0'), ('rate_limit_count', '0'),
                ('owner_token', NULL), ('claim_expires_at', NULL),
                ('finalization_outcome', NULL),
                ('last_failure_kind', NULL), ('last_failure_at', NULL),
                ('quarantined_at', NULL)
            ), actual AS (
                SELECT a.attname::text AS name,
                       regexp_replace(lower(pg_get_expr(d.adbin, d.adrelid)),
                                      '[[:space:]]+', ' ', 'g') AS definition
                FROM pg_attribute a
                LEFT JOIN pg_attrdef d
                  ON d.adrelid = a.attrelid AND d.adnum = a.attnum
                WHERE a.attrelid = 'public.reddit_pm_delivery'::regclass
                  AND a.attnum > 0 AND NOT a.attisdropped
            )
            (SELECT * FROM expected EXCEPT SELECT * FROM actual)
            UNION ALL
            (SELECT * FROM actual EXCEPT SELECT * FROM expected)
        ) THEN
            RAISE EXCEPTION 'public.reddit_pm_delivery has a different column default';
        END IF;
    END IF;

    IF to_regclass('public.reddit_pm_delivery_roundup') IS NULL THEN
        CREATE TABLE public.reddit_pm_delivery_roundup (
            delivery_id BIGINT NOT NULL,
            roundup_id BIGINT NOT NULL,
            CONSTRAINT reddit_pm_delivery_roundup_pkey
                PRIMARY KEY (delivery_id, roundup_id),
            CONSTRAINT reddit_pm_delivery_roundup_roundup_key UNIQUE (roundup_id),
            CONSTRAINT reddit_pm_delivery_roundup_delivery_fkey
                FOREIGN KEY (delivery_id) REFERENCES public.reddit_pm_delivery(id)
                ON DELETE CASCADE,
            CONSTRAINT reddit_pm_delivery_roundup_roundup_fkey
                FOREIGN KEY (roundup_id) REFERENCES public.roundup(id)
                ON DELETE NO ACTION
        );
    ELSE
        IF EXISTS (
            WITH expected(name, type_name, not_null) AS (VALUES
                ('delivery_id','bigint',true), ('roundup_id','bigint',true)
            ), actual AS (
                SELECT a.attname::text AS name,
                       format_type(a.atttypid, a.atttypmod)::text AS type_name,
                       a.attnotnull AS not_null
                FROM pg_attribute a
                WHERE a.attrelid = 'public.reddit_pm_delivery_roundup'::regclass
                  AND a.attnum > 0 AND NOT a.attisdropped
            )
            (SELECT * FROM expected EXCEPT SELECT * FROM actual)
            UNION ALL
            (SELECT * FROM actual EXCEPT SELECT * FROM expected)
        ) THEN
            RAISE EXCEPTION 'public.reddit_pm_delivery_roundup has a different column definition';
        END IF;
    END IF;
END
$migration$;

DO $validation$
DECLARE
    mismatch RECORD;
BEGIN
    FOR mismatch IN
        WITH expected(table_name, constraint_name, definition) AS (VALUES
            ('public.reddit_pm_delivery'::regclass,
             'reddit_pm_delivery_pkey',
             'primary key (id)'),
            ('public.reddit_pm_delivery'::regclass,
             'reddit_pm_delivery_cadence_check',
             'check (cadence = any (array[''daily''::text, ''weekly''::text, ''mixed''::text]))'),
            ('public.reddit_pm_delivery'::regclass,
             'reddit_pm_delivery_success_status_check',
             'check (success_roundup_status = any (array[''good''::roundup_status, ''super_good''::roundup_status]))'),
            ('public.reddit_pm_delivery'::regclass,
             'reddit_pm_delivery_expected_roundup_count_check',
             'check (expected_roundup_count > 0)'),
            ('public.reddit_pm_delivery'::regclass,
             'reddit_pm_delivery_state_check',
             'check (state = any (array[''pending''::text, ''claimed''::text, ''finalizing''::text, ''retryable''::text, ''quarantined''::text]))'),
            ('public.reddit_pm_delivery'::regclass,
             'reddit_pm_delivery_attempt_count_check',
             'check (attempt_count >= 0 and attempt_count <= 3)'),
            ('public.reddit_pm_delivery'::regclass,
             'reddit_pm_delivery_rate_limit_count_check',
             'check (rate_limit_count >= 0)'),
            ('public.reddit_pm_delivery'::regclass,
             'reddit_pm_delivery_claim_check',
             'check ((state = ''claimed''::text or state = ''finalizing''::text) and owner_token is not null and claim_expires_at is not null or state <> ''claimed''::text and state <> ''finalizing''::text and owner_token is null and claim_expires_at is null)'),
            ('public.reddit_pm_delivery'::regclass,
             'reddit_pm_delivery_finalization_check',
             'check (state = ''finalizing''::text and (finalization_outcome = any (array[''accepted''::text, ''noexist''::text, ''whitelist''::text, ''invalid_user''::text, ''empty''::text])) or state <> ''finalizing''::text and finalization_outcome is null)'),
            ('public.reddit_pm_delivery'::regclass,
             'reddit_pm_delivery_failure_check',
             'check (last_failure_kind is null and last_failure_at is null or last_failure_kind is not null and (last_failure_kind = any (array[''rate_limit''::text, ''http_429''::text, ''reddit_ratelimit''::text, ''transient''::text, ''indeterminate''::text, ''server_error''::text, ''transport_failure''::text, ''reddit_api_error''::text, ''reddit_http_error''::text, ''reddit_client_error''::text, ''takeover''::text])) and last_failure_at is not null)'),
            ('public.reddit_pm_delivery'::regclass,
             'reddit_pm_delivery_quarantine_check',
             'check (state = ''quarantined''::text and attempt_count = 3 and quarantined_at is not null or state <> ''quarantined''::text and quarantined_at is null)'),
            ('public.reddit_pm_delivery_roundup'::regclass,
             'reddit_pm_delivery_roundup_pkey',
             'primary key (delivery_id, roundup_id)'),
            ('public.reddit_pm_delivery_roundup'::regclass,
             'reddit_pm_delivery_roundup_roundup_key',
             'unique (roundup_id)'),
            ('public.reddit_pm_delivery_roundup'::regclass,
             'reddit_pm_delivery_roundup_delivery_fkey',
             'foreign key (delivery_id) references reddit_pm_delivery(id) on delete cascade'),
            ('public.reddit_pm_delivery_roundup'::regclass,
             'reddit_pm_delivery_roundup_roundup_fkey',
             'foreign key (roundup_id) references roundup(id)')
        ), actual AS (
            SELECT conrelid AS table_name,
                   conname::text AS constraint_name,
                   regexp_replace(
                       lower(pg_get_constraintdef(oid, true)),
                       '[[:space:]]+', ' ', 'g'
                   ) AS definition
            FROM pg_constraint
            WHERE conrelid IN (
                'public.reddit_pm_delivery'::regclass,
                'public.reddit_pm_delivery_roundup'::regclass
            )
        )
        SELECT COALESCE(expected.table_name, actual.table_name)::regclass::text AS table_name,
               COALESCE(expected.constraint_name, actual.constraint_name) AS constraint_name,
               expected.definition AS expected_definition,
               actual.definition AS actual_definition
        FROM expected
        FULL OUTER JOIN actual USING (table_name, constraint_name)
        WHERE actual.definition IS DISTINCT FROM expected.definition
    LOOP
        RAISE EXCEPTION '% constraint % has a different definition: expected %, found %',
            mismatch.table_name, mismatch.constraint_name,
            mismatch.expected_definition, mismatch.actual_definition;
    END LOOP;
END
$validation$;

CREATE INDEX IF NOT EXISTS reddit_pm_delivery_fifo_idx
    ON public.reddit_pm_delivery (enqueued_at, id)
    WHERE state <> 'quarantined';

DO $index_validation$
DECLARE
    definition TEXT;
    expected_definition CONSTANT TEXT :=
        'create index reddit_pm_delivery_fifo_idx on reddit_pm_delivery using btree '
        '(enqueued_at, id) where state <> ''quarantined''::text';
BEGIN
    SELECT regexp_replace(
               lower(pg_get_indexdef(indexrelid, 0, true)),
               '[[:space:]]+', ' ', 'g'
           ) INTO definition
    FROM pg_index WHERE indexrelid = to_regclass('public.reddit_pm_delivery_fifo_idx');
    IF definition IS DISTINCT FROM expected_definition THEN
        RAISE EXCEPTION 'reddit_pm_delivery_fifo_idx has a different definition: expected %, found %',
            expected_definition, definition;
    END IF;
END
$index_validation$;

REVOKE ALL ON TABLE public.reddit_pm_delivery FROM PUBLIC;
REVOKE ALL ON TABLE public.reddit_pm_delivery_roundup FROM PUBLIC;
REVOKE ALL ON SEQUENCE public.reddit_pm_delivery_id_seq FROM PUBLIC;

GRANT SELECT, INSERT, UPDATE, DELETE
    ON TABLE public.reddit_pm_delivery, public.reddit_pm_delivery_roundup
    TO summarybot_worker;
GRANT USAGE, SELECT, UPDATE
    ON SEQUENCE public.reddit_pm_delivery_id_seq
    TO summarybot_worker;

COMMENT ON TABLE public.reddit_pm_delivery IS
    'Active-only application-intended immutable Reddit PM payloads plus mutable fenced delivery state';
COMMENT ON TABLE public.reddit_pm_delivery_roundup IS
    'Exclusive active delivery ownership for roundups; deleted with the delivery';

COMMIT;
