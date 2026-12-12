-- Apply AFTER 2026-10-05-reddit-pm-sender.sql with dispatchers paused and
-- producer invocations quiesced. Do not rerun the strict original migration.
-- Legacy rows and old producers stay pinned. Never infer no-send from counters.
-- Reruns preserve all existing pins (and explicit unpinned rows).
-- Rollback stops execution and preserves this schema; do not restart old workers
-- against unpinned work or downgrade/requeue historical rows automatically.
BEGIN;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '30s';
SET LOCAL idle_in_transaction_session_timeout = '30s';
SET LOCAL search_path = public, pg_catalog;

ALTER TABLE public.reddit_pm_delivery
    ADD COLUMN IF NOT EXISTS sender_locked BOOLEAN NOT NULL DEFAULT TRUE;

DO $validation$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid = 'public.reddit_pm_delivery'::regclass
          AND attname = 'sender_locked' AND NOT attisdropped
          AND atttypid = 'boolean'::regtype AND atttypmod = -1
    ) THEN
        RAISE EXCEPTION 'reddit_pm_delivery.sender_locked must be boolean';
    END IF;
END;
$validation$;

ALTER TABLE public.reddit_pm_delivery
    ALTER COLUMN sender_locked SET DEFAULT TRUE,
    ALTER COLUMN sender_locked SET NOT NULL,
    ALTER COLUMN sender_key SET NOT NULL;
ALTER TABLE public.reddit_pm_delivery
    DROP CONSTRAINT IF EXISTS reddit_pm_delivery_sender_key_check;
ALTER TABLE public.reddit_pm_delivery
    ADD CONSTRAINT reddit_pm_delivery_sender_key_check
    CHECK (sender_key IN ('subredditsummarybot', 'summarybot-delivery'));

CREATE OR REPLACE FUNCTION public.reddit_pm_delivery_immutable_sender()
RETURNS trigger LANGUAGE plpgsql SET search_path = public, pg_catalog AS $function$
BEGIN
    IF OLD.sender_locked AND NEW.sender_key IS DISTINCT FROM OLD.sender_key THEN
        RAISE EXCEPTION 'Pinned Reddit PM delivery sender identity is immutable';
    END IF;
    IF OLD.sender_locked AND NOT NEW.sender_locked THEN
        RAISE EXCEPTION 'Reddit PM delivery sender pin is irreversible';
    END IF;
    RETURN NEW;
END;
$function$;

DROP TRIGGER IF EXISTS reddit_pm_delivery_immutable_sender ON public.reddit_pm_delivery;
CREATE TRIGGER reddit_pm_delivery_immutable_sender
    BEFORE UPDATE ON public.reddit_pm_delivery
    FOR EACH ROW EXECUTE PROCEDURE public.reddit_pm_delivery_immutable_sender();

COMMENT ON COLUMN public.reddit_pm_delivery.sender_key IS
    'Public account key; provisional while unpinned, immutable after compose gate pin';
COMMENT ON COLUMN public.reddit_pm_delivery.sender_locked IS
    'Irreversible durable send-identity pin; legacy/default TRUE, new producers explicitly FALSE';
COMMIT;
