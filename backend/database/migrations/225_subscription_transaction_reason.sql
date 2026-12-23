-- 225_subscription_transaction_reason.sql
--
-- Why: billing deep check 2026-12-21, the downgrade early-renewal gap (owner: "Fix it now").
-- A Max subscriber who downgrades to Pro keeps Max until the Max period ends; the downgrade
-- takes effect at the renewal. But Apple charges a renewal up to 24 h BEFORE the period ends,
-- and its DID_RENEW moves the lineage's subscriptions row to the Pro renewal at once (one row
-- per Apple lineage since migration 198). `reconcile_user_tier` then mirrored users.tier = pro
-- straight away: the account that paid for Max got Pro limits and the PRO badge for its last
-- day, while its credits correctly stayed on the Max period (196: a lower tier never cuts a
-- running paid period short).
--
-- The fix keeps the Max TIER until the Max paid period ends (`IAPService._downgrade_hold`):
-- while the paid credit period in force (user_credits.paid_period_id) is a higher tier, ends
-- within 48 h, is not revoked and has no refund in the transaction register, and a
-- lower-tier row of the SAME lineage that Apple charged as a RENEWAL already describes the
-- next period, users.tier keeps the period's tier. At the period's end the hourly expiry sweep
-- brings it down with no Apple delivery (`IAPService._reconcile_ended_holds`).
--
-- "Charged as a RENEWAL" is Apple's `transactionReason` (PURCHASE | RENEWAL), which no column
-- kept: the stored row cannot tell an early downgrade renewal from a Pro PURCHASE, and a
-- PURCHASE must never hold the higher tier. This migration adds that column.
--
-- Schema: one nullable text column. Every subscriptions write from the code that knows the
-- column sets it to the written transaction's own reason, NULL when Apple's payload carries
-- none (or carries a value other than PURCHASE / RENEWAL). NULL never holds a tier, so every
-- existing row, and every row written before this is applied, keeps today's behaviour.
-- No CHECK constraint: a reason Apple adds later must never fail a purchase write.
--
-- Idempotent: ADD COLUMN IF NOT EXISTS and COMMENT are re-runnable. No data change.
--
-- No index. The column is read only with the account's own rows (by user_id, already
-- indexed), never filtered on. The sweep step that ends a hold selects
-- subscription_credit_periods by period_end over the last 7 days, hourly: one row per paid
-- period, so the table stays small (about 12 rows per subscriber-year), and that read has
-- no index of its own on purpose (add one on period_end if it ever shows up as slow).
--
-- Grants and RLS: unchanged. public.subscriptions is service-role-only plus the
-- SELECT-own-rows policy defended in tests/test_table_grants_service_role_only.py
-- (_CLIENT_ACCESS_BY_DESIGN); the column only says how Apple billed the user's own
-- transaction. No new table, so no schema_curation entry.
--
-- Deploy order: EITHER order is safe.
--   * Code first: the backend probes for the column (`IAPService._reason_column`, re-probed
--     every 5 minutes while it is missing) and neither writes nor reads it, so nothing
--     changes until this is applied: no reason stored, no hold.
--   * Migration first: the old code never names the column; every row keeps NULL, which
--     holds nothing.
-- A downgrade renewal written before both are live keeps NULL, so that one renewal keeps
-- today's behaviour (users.tier drops to the lower tier when it lands).
--
-- Verify after applying:
--   SELECT column_name, data_type, is_nullable
--     FROM information_schema.columns
--    WHERE table_schema = 'public' AND table_name = 'subscriptions'
--      AND column_name = 'transaction_reason';
--   -- expect: transaction_reason | text | YES

ALTER TABLE public.subscriptions
    ADD COLUMN IF NOT EXISTS transaction_reason text;

COMMENT ON COLUMN public.subscriptions.transaction_reason IS
    'Apple transactionReason of the transaction this row describes: PURCHASE or RENEWAL; NULL '
    'when the payload carried none (or another value) or the row predates migration 225. Read '
    'by iap_service._downgrade_hold: a lower-tier RENEWAL charged early keeps the higher tier '
    'of the paid period in force until that period ends. Never holds anything when NULL. '
    'Migration 225.';
