BEGIN;

CREATE TABLE IF NOT EXISTS public.score_refresh_claim (
    entity_type TEXT NOT NULL,
    reddit_id TEXT NOT NULL,
    owner_token UUID NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT score_refresh_claim_entity_type_check
        CHECK (entity_type IN ('post', 'comment')),
    CONSTRAINT score_refresh_claim_pkey
        PRIMARY KEY (entity_type, reddit_id)
);

COMMENT ON TABLE public.score_refresh_claim IS
    'Short-lived per-Reddit-ID ownership for coordinated score refreshes';

GRANT SELECT, INSERT, UPDATE, DELETE
ON TABLE public.score_refresh_claim
TO summarybot_worker;

COMMIT;
