-- Empty, minimal PostgreSQL schema excerpt for local development only.
-- This defines only the polling checkpoint contract, not an app bootstrap.
-- No roles, grants, accounts, credentials, seed records, or production settings.
BEGIN;

CREATE TABLE public.reddit_poll_checkpoint (
    subreddit TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    newest_created_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT reddit_poll_checkpoint_subreddit_check
        CHECK (subreddit <> '' AND subreddit = lower(btrim(subreddit))),
    CONSTRAINT reddit_poll_checkpoint_entity_type_check
        CHECK (entity_type IN ('post', 'comment')),
    CONSTRAINT reddit_poll_checkpoint_pkey
        PRIMARY KEY (subreddit, entity_type)
);

COMMIT;
