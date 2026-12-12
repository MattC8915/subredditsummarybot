-- Apply AFTER 2026-09-22-reddit-pm-delivery-queue.sql, before new workers.
-- Pause old dispatchers for the rollout: they do not understand expired rows.
-- No roundup_status enum change and no deadline backfill: roundup.date is canonical.
BEGIN;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '30s';
SET LOCAL idle_in_transaction_session_timeout = '30s';
SET LOCAL search_path = public, pg_catalog;

ALTER TABLE public.reddit_pm_delivery
    DROP CONSTRAINT reddit_pm_delivery_state_check;
ALTER TABLE public.reddit_pm_delivery
    ADD CONSTRAINT reddit_pm_delivery_state_check
    CHECK (state IN ('pending', 'claimed', 'finalizing', 'retryable', 'quarantined', 'expired'));

-- Retained expired associations prevent a duplicate producer/synchronous send.
-- Keep tombstones out of the hot FIFO index as well as the query.
DROP INDEX public.reddit_pm_delivery_fifo_idx;
CREATE INDEX reddit_pm_delivery_fifo_idx
    ON public.reddit_pm_delivery (enqueued_at, id)
    WHERE state <> 'quarantined' AND state <> 'expired';

COMMENT ON TABLE public.reddit_pm_delivery IS
    'Reddit PM delivery queue plus expired unsent tombstones; never requeue expired rows';
COMMENT ON TABLE public.reddit_pm_delivery_roundup IS
    'Exclusive delivery ownership, including expired tombstones preventing repeat sends';
COMMIT;
