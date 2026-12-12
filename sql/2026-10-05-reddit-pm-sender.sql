-- Apply AFTER the queue and send-deadline migrations, BEFORE sender-aware workers.
-- Pause old dispatchers before enabling a second sender: old code ignores identity.
-- The original strict base migration must not be rerun against this newer schema.
-- ADD COLUMN's default assigns EVERY legacy state to the original account, without
-- hashing/rebalancing existing rows. The default also supports legacy producers.
BEGIN;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '30s';
SET LOCAL idle_in_transaction_session_timeout = '30s';
SET LOCAL search_path = public, pg_catalog;

ALTER TABLE public.reddit_pm_delivery
    ADD COLUMN IF NOT EXISTS sender_key TEXT NOT NULL DEFAULT 'subredditsummarybot';

DO $validation$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid = 'public.reddit_pm_delivery'::regclass
          AND attname = 'sender_key' AND NOT attisdropped
          AND atttypid = 'text'::regtype AND atttypmod = -1
    ) THEN
        RAISE EXCEPTION 'reddit_pm_delivery.sender_key must be text';
    END IF;
END;
$validation$;

ALTER TABLE public.reddit_pm_delivery
    ALTER COLUMN sender_key SET DEFAULT 'subredditsummarybot',
    ALTER COLUMN sender_key SET NOT NULL;
ALTER TABLE public.reddit_pm_delivery
    DROP CONSTRAINT IF EXISTS reddit_pm_delivery_sender_key_check;
ALTER TABLE public.reddit_pm_delivery
    ADD CONSTRAINT reddit_pm_delivery_sender_key_check
    CHECK (sender_key IN ('subredditsummarybot', 'summarybot-delivery'));

CREATE OR REPLACE FUNCTION public.reddit_pm_delivery_immutable_sender()
RETURNS trigger LANGUAGE plpgsql SET search_path = public, pg_catalog AS $function$
BEGIN
    IF NEW.sender_key IS DISTINCT FROM OLD.sender_key THEN
        RAISE EXCEPTION 'Reddit PM delivery sender identity is immutable';
    END IF;
    RETURN NEW;
END;
$function$;

DROP TRIGGER IF EXISTS reddit_pm_delivery_immutable_sender ON public.reddit_pm_delivery;
CREATE TRIGGER reddit_pm_delivery_immutable_sender
    BEFORE UPDATE ON public.reddit_pm_delivery
    FOR EACH ROW EXECUTE PROCEDURE public.reddit_pm_delivery_immutable_sender();

COMMENT ON COLUMN public.reddit_pm_delivery.sender_key IS
    'Immutable account selected once at enqueue; enablement changes never rebalance existing work';
COMMIT;
