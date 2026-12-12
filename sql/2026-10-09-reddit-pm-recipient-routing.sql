-- Apply after 2026-10-08-reddit-pm-dispatch-sender.sql while producers and
-- dispatchers are quiesced. Reruns must never erase uncertainty or routing.
-- Rollback means pause and repair with compatible code, not the cycling worker.
BEGIN;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '30s';
SET LOCAL idle_in_transaction_session_timeout = '30s';
SET LOCAL search_path = public, pg_catalog;

CREATE TABLE IF NOT EXISTS public.reddit_pm_recipient (
    recipient_key TEXT NOT NULL,
    sender_key TEXT NOT NULL,
    rejected_senders TEXT[] NOT NULL DEFAULT '{}',
    cooldown_until TIMESTAMPTZ,
    PRIMARY KEY (recipient_key),
    CHECK (recipient_key COLLATE "C" ~ '^[a-z0-9_-]{3,20}$'),
    CHECK (sender_key IN ('subredditsummarybot', 'summarybot-delivery'))
);
-- Explicit finite set rejects duplicate/null/multidimensional entries.
ALTER TABLE public.reddit_pm_recipient
    DROP CONSTRAINT IF EXISTS reddit_pm_recipient_rejected_senders_check;
ALTER TABLE public.reddit_pm_recipient
    ADD CONSTRAINT reddit_pm_recipient_rejected_senders_check CHECK (
        rejected_senders = '{}'::text[] OR
        rejected_senders = ARRAY['subredditsummarybot'] OR
        rejected_senders = ARRAY['summarybot-delivery'] OR
        rejected_senders = ARRAY['subredditsummarybot', 'summarybot-delivery']
    );

DO $migration$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_attribute
                   WHERE attrelid = 'public.reddit_pm_delivery'::regclass
                     AND attname = 'fallback_safe' AND NOT attisdropped) THEN
        ALTER TABLE public.reddit_pm_delivery
            ADD COLUMN fallback_safe BOOLEAN NOT NULL DEFAULT FALSE;
        -- Old explicit unlocked rows prove no compose; counters prove nothing.
        UPDATE public.reddit_pm_delivery SET fallback_safe = TRUE
            WHERE sender_locked = FALSE;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_attribute
                   WHERE attrelid = 'public.reddit_pm_delivery'::regclass
                     AND attname = 'fallback_safe' AND NOT attisdropped
                     AND atttypid = 'boolean'::regtype AND atttypmod = -1) THEN
        RAISE EXCEPTION 'reddit_pm_delivery.fallback_safe must be boolean';
    END IF;
END;
$migration$;
ALTER TABLE public.reddit_pm_delivery
    ALTER COLUMN fallback_safe SET DEFAULT FALSE,
    ALTER COLUMN fallback_safe SET NOT NULL;
ALTER TABLE public.reddit_pm_delivery
    DROP CONSTRAINT IF EXISTS reddit_pm_delivery_finalization_check;
ALTER TABLE public.reddit_pm_delivery
    ADD CONSTRAINT reddit_pm_delivery_finalization_check CHECK (
        (state = 'finalizing' AND finalization_outcome IS NOT NULL AND
         finalization_outcome IN ('accepted', 'noexist', 'whitelist', 'invalid_user',
                                  'empty', 'recipient_cooldown')) OR
        (state <> 'finalizing' AND finalization_outcome IS NULL)
    );
ALTER TABLE public.reddit_pm_delivery
    DROP CONSTRAINT IF EXISTS reddit_pm_delivery_failure_check;
ALTER TABLE public.reddit_pm_delivery
    ADD CONSTRAINT reddit_pm_delivery_failure_check CHECK (
        (last_failure_kind IS NULL AND last_failure_at IS NULL) OR
        (last_failure_kind IS NOT NULL AND last_failure_at IS NOT NULL AND
         last_failure_kind IN ('rate_limit', 'http_429', 'reddit_ratelimit', 'transient',
             'indeterminate', 'server_error', 'transport_failure', 'reddit_api_error',
             'reddit_http_error', 'reddit_client_error', 'takeover', 'whitelist'))
    );

CREATE OR REPLACE FUNCTION public.reddit_pm_delivery_immutable_sender()
RETURNS trigger LANGUAGE plpgsql SET search_path = public, pg_catalog AS $function$
BEGIN
    IF OLD.sender_locked AND NOT NEW.sender_locked THEN
        RAISE EXCEPTION 'Reddit PM delivery sender pin is irreversible';
    END IF;
    IF OLD.sender_locked AND NEW.sender_key IS DISTINCT FROM OLD.sender_key THEN
        IF NOT COALESCE(
            current_setting('summarybot.whitelist_delivery', true) =
                OLD.id::text || ':' || OLD.owner_token::text || ':' || OLD.sender_key
            AND OLD.state = 'claimed' AND NEW.state = 'claimed'
            AND OLD.claim_expires_at > clock_timestamp()
            AND NEW.fallback_safe
            AND NEW.last_failure_kind = 'whitelist'
            AND NEW.last_failure_at IS NOT NULL
            AND NEW.last_failure_at IS DISTINCT FROM OLD.last_failure_at
            AND (NEW.id, NEW.owner_token, NEW.claim_expires_at, NEW.recipient,
                 NEW.subject, NEW.body, NEW.cadence, NEW.success_roundup_status,
                 NEW.expected_roundup_count, NEW.enqueued_at, NEW.next_attempt_at,
                 NEW.attempt_count, NEW.rate_limit_count, NEW.finalization_outcome)
                IS NOT DISTINCT FROM
                (OLD.id, OLD.owner_token, OLD.claim_expires_at, OLD.recipient,
                 OLD.subject, OLD.body, OLD.cadence, OLD.success_roundup_status,
                 OLD.expected_roundup_count, OLD.enqueued_at, OLD.next_attempt_at,
                 OLD.attempt_count, OLD.rate_limit_count, OLD.finalization_outcome)
            AND EXISTS (
                SELECT 1 FROM public.reddit_pm_recipient
                WHERE recipient_key = lower(OLD.recipient)
                  AND sender_key = NEW.sender_key
                  AND OLD.sender_key = ANY(rejected_senders)
                  AND NOT (NEW.sender_key = ANY(rejected_senders))
                  AND (cooldown_until IS NULL OR cooldown_until <= clock_timestamp())
            ), FALSE) THEN
            RAISE EXCEPTION 'Pinned Reddit PM sender requires live-owner safe whitelist switch';
        END IF;
    END IF;
    RETURN NEW;
END;
$function$;
-- Replace the prior guard explicitly so a rerun restores the intended binding.
DROP TRIGGER IF EXISTS reddit_pm_delivery_immutable_sender ON public.reddit_pm_delivery;
CREATE TRIGGER reddit_pm_delivery_immutable_sender
    BEFORE UPDATE ON public.reddit_pm_delivery
    FOR EACH ROW EXECUTE PROCEDURE public.reddit_pm_delivery_immutable_sender();

REVOKE ALL ON public.reddit_pm_recipient FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON public.reddit_pm_recipient TO summarybot_worker;
COMMENT ON COLUMN public.reddit_pm_delivery.fallback_safe IS
    'No unresolved possible acceptance; FALSE committed before every compose HTTP request';
COMMENT ON COLUMN public.reddit_pm_delivery.sender_key IS
    'Stored identity; locked changes require a live-owner resolved whitelist operation';
COMMENT ON TABLE public.reddit_pm_recipient IS
    'Sticky per-bare-username PM routing; acceptance never changes selection';
COMMIT;
