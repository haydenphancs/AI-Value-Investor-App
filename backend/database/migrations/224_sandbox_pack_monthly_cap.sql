-- 224_sandbox_pack_monthly_cap.sql
--
-- Why: billing deep check 2026-12-21, finding SEC-5. On the PRODUCTION backend a credit pack
-- bought in Apple's SANDBOX (every TestFlight build, every App Review purchase) verifies
-- through the Sandbox sibling verifier, and was then granted by add_purchased_credits
-- (migration 117) as real, never-expiring PURCHASED credits, with no limit. The sibling has to
-- stay: App Review tests the Production build in Sandbox, and refusing it fails review with
-- "in-app purchase doesn't work" (app_store._sibling_environments). But Apple never charges a
-- Sandbox purchase, so any TestFlight tester could mint free purchased credits on a real
-- account, one tap at a time.
--
-- Owner decision 2026-12-21: "Cap 1 per account/month", refined to "1 of each pack/month
-- (Recommended)". Each credit-pack PRODUCT is granted at most ONCE per account per
-- America/New_York calendar month when the purchase is Sandbox and the server is configured
-- for Production. App Review can still buy each pack once and see it work.
--
-- What this adds: ONE function, add_sandbox_pack_credits(...), with exactly
-- add_purchased_credits' parameters and defaults. No table, no column, no data change, so no
-- schema_curation entry.
--
--   * Anything that is not a valid Sandbox grant (guest or NULL user, missing transaction id,
--     missing product, non-positive credits, an environment other than 'Sandbox') is handed
--     to add_purchased_credits UNCHANGED, so each of its answers stays exactly as it is.
--   * Under a transaction advisory lock per (account, product), a transaction already
--     recorded as ('Sandbox', transaction_id) is handed over too: a replay still answers
--     'replay' with nothing granted, and a transaction recorded against another account still
--     answers 'conflict'. A replay is never refused as over the limit.
--   * Otherwise, when this account already has a 'Sandbox' credit_purchases row for this
--     product created since the start of the current ET month, it answers
--     {"outcome": "sandbox_limit", "product_id", "resets_at"} and WRITES NOTHING. If not, it
--     hands over to add_purchased_credits: the same dedup key (environment, transaction_id),
--     the same purchased pool, the same 'pack_purchase' ledger line, so the webhook's REFUND
--     (revoke_purchased_credits, keyed the same way) still claws a Sandbox pack back.
--
-- Why the month is America/New_York: it is the credit calendar. ensure_credit_period resets
-- every account's monthly credits at ET midnight on the 1st, so "once a month" here is the
-- same month the user's own balance card shows. "resets_at" is ET midnight on the next 1st.
--
-- Why per PRODUCT and not per account: App Review tests each pack. A cap of one per account
-- would refuse the second pack a reviewer buys, and an "in-app purchase doesn't work"
-- rejection costs a release. The bound is one of each pack per account per month.
--
-- Which rows count: every 'Sandbox' row of this account and product created this ET month,
-- REVOKED ones (a Sandbox refund) and refund tombstones included. A refund cannot take back
-- credits already spent (migration 139's floor), so if a refunded row freed its slot, buy →
-- spend → refund → buy again would mint a pack each cycle.
--
-- Why the lock: StoreKit can deliver two different Sandbox purchases of one pack at once
-- (the purchase call and Transaction.updates). Without it both could read "none this month"
-- and both be granted. pg_advisory_xact_lock is held to the end of the transaction, and every
-- later statement here takes a fresh READ COMMITTED snapshot, so the second caller sees the
-- first caller's committed row. The count rides idx_credit_purchases_user (user_id,
-- created_at DESC); an account holds a handful of rows, so no new index.
--
-- The backend calls this ONLY for a credit pack whose VERIFIED payload says
-- environment = 'Sandbox' on a server whose IAP_ENVIRONMENT is Production
-- (iap_service.apply_consumable_transaction → credit_service.grant_purchased). A Production
-- purchase, a payload without the field, and a Sandbox-configured server still call
-- add_purchased_credits directly, unchanged.
--
-- DEPLOY ORDER: either.
--   * Backend first: on PGRST202 / 42883 (function missing) the backend logs a WARNING naming
--     this file and grants through add_purchased_credits, uncapped, exactly as before.
--   * Migration first: nothing calls the function until the backend ships.
--   The NOTIFY after COMMIT (as in 199 / 200 / 216) makes PostgREST see the new function at
--   once; until its schema cache reloads, calls answer PGRST202 and fall back as above.
--
-- ROLLBACK: DROP FUNCTION IF EXISTS public.add_sandbox_pack_credits(TEXT, UUID, TEXT, INTEGER,
-- TEXT, TEXT, INTEGER, UUID, TIMESTAMPTZ); the backend then falls back (WARNING) to today's
-- uncapped grant.
--
-- Idempotent: CREATE OR REPLACE FUNCTION, declarative REVOKE / GRANT, a re-runnable COMMENT.
-- One transaction.
--
-- AFTER APPLYING: re-run scripts/dump_schema.sh and scripts/generate_schema_doc.py (the
-- Database Atlas) as usual. No table was added, so no _PENDING_MIGRATION_TABLES entry.

BEGIN;

CREATE OR REPLACE FUNCTION public.add_sandbox_pack_credits(
    p_transaction_id          TEXT,
    p_user_id                 UUID,
    p_product_id              TEXT,
    p_credits                 INTEGER,
    p_environment             TEXT DEFAULT 'Production',
    p_original_transaction_id TEXT DEFAULT NULL,
    p_price_cents             INTEGER DEFAULT NULL,
    p_app_account_token       UUID DEFAULT NULL,
    p_purchased_at            TIMESTAMPTZ DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
SET row_security = off
AS $$
DECLARE
    _GUEST        CONSTANT UUID := '00000000-0000-4000-8000-00000000dead';
    -- add_purchased_credits' own normalisation of the dedup key's environment.
    v_env         TEXT := COALESCE(NULLIF(p_environment, ''), 'Production');
    v_now_et      TIMESTAMP;
    v_month_start TIMESTAMPTZ;
    v_next_reset  TIMESTAMPTZ;
    v_used        INTEGER;
BEGIN
    -- Not a valid Sandbox grant: add_purchased_credits decides, unchanged. Its guards (guest,
    -- missing transaction id, non-positive credits) and its NOT NULL product column answer
    -- exactly as they do for a direct call.
    IF v_env <> 'Sandbox'
       OR p_user_id IS NULL OR p_user_id = _GUEST
       OR p_transaction_id IS NULL OR p_transaction_id = ''
       OR p_product_id IS NULL
       OR p_credits IS NULL OR p_credits <= 0 THEN
        RETURN public.add_purchased_credits(
            p_transaction_id, p_user_id, p_product_id, p_credits, p_environment,
            p_original_transaction_id, p_price_cents, p_app_account_token, p_purchased_at
        );
    END IF;

    -- One Sandbox grant of this pack for this account at a time, held to commit.
    PERFORM pg_advisory_xact_lock(
        hashtextextended('sandbox_pack_cap:' || p_user_id::text || ':' || p_product_id, 0)
    );

    -- A transaction already recorded keeps add_purchased_credits' answer: 'replay' for its
    -- owner (nothing granted, success, so the client finishes it), 'conflict' for anyone else.
    IF EXISTS (
        SELECT 1
          FROM public.credit_purchases
         WHERE environment = 'Sandbox'
           AND transaction_id = p_transaction_id
    ) THEN
        RETURN public.add_purchased_credits(
            p_transaction_id, p_user_id, p_product_id, p_credits, p_environment,
            p_original_transaction_id, p_price_cents, p_app_account_token, p_purchased_at
        );
    END IF;

    -- The current ET calendar month, the same idiom as ensure_credit_period.
    v_now_et      := (now() AT TIME ZONE 'America/New_York');
    v_month_start := date_trunc('month', v_now_et) AT TIME ZONE 'America/New_York';
    v_next_reset  := (date_trunc('month', v_now_et) + INTERVAL '1 month')
                         AT TIME ZONE 'America/New_York';

    -- Revoked rows and refund tombstones count: see the header.
    SELECT count(*) INTO v_used
      FROM public.credit_purchases
     WHERE user_id = p_user_id
       AND environment = 'Sandbox'
       AND product_id = p_product_id
       AND created_at >= v_month_start;

    IF v_used >= 1 THEN
        -- Refused, and nothing is written: no credit_purchases row, no balance change, no
        -- ledger line. Terminal for this transaction (the backend answers 409
        -- SANDBOX_PURCHASE_LIMIT and the client finishes it).
        RETURN jsonb_build_object(
            'outcome',    'sandbox_limit',
            'product_id', p_product_id,
            'resets_at',  v_next_reset
        );
    END IF;

    RETURN public.add_purchased_credits(
        p_transaction_id, p_user_id, p_product_id, p_credits, p_environment,
        p_original_transaction_id, p_price_cents, p_app_account_token, p_purchased_at
    );
END;
$$;

COMMENT ON FUNCTION public.add_sandbox_pack_credits(TEXT, UUID, TEXT, INTEGER, TEXT, TEXT, INTEGER, UUID, TIMESTAMPTZ) IS
    'Sandbox credit packs on a Production server (TestFlight / App Review, never charged by '
    'Apple): each pack product is granted at most once per account per America/New_York '
    'calendar month. Same parameters as add_purchased_credits, which it delegates to for every '
    'grant, replay, conflict and invalid input; over the limit it answers outcome '
    '''sandbox_limit'' and writes nothing. Revoked rows count. Service-role-only (migration 224).';

REVOKE ALL ON FUNCTION public.add_sandbox_pack_credits(TEXT, UUID, TEXT, INTEGER, TEXT, TEXT, INTEGER, UUID, TIMESTAMPTZ) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.add_sandbox_pack_credits(TEXT, UUID, TEXT, INTEGER, TEXT, TEXT, INTEGER, UUID, TIMESTAMPTZ) FROM anon;
REVOKE ALL ON FUNCTION public.add_sandbox_pack_credits(TEXT, UUID, TEXT, INTEGER, TEXT, TEXT, INTEGER, UUID, TIMESTAMPTZ) FROM authenticated;
GRANT EXECUTE ON FUNCTION public.add_sandbox_pack_credits(TEXT, UUID, TEXT, INTEGER, TEXT, TEXT, INTEGER, UUID, TIMESTAMPTZ) TO service_role;

COMMIT;

NOTIFY pgrst, 'reload schema';

-- VERIFY (read-only) right after applying → one row: t | t | f | f | f
-- SELECT
--   to_regprocedure('public.add_sandbox_pack_credits(text, uuid, text, integer, text, text, integer, uuid, timestamptz)') IS NOT NULL,
--   has_function_privilege('service_role',
--       'public.add_sandbox_pack_credits(text, uuid, text, integer, text, text, integer, uuid, timestamptz)', 'EXECUTE'),
--   has_function_privilege('authenticated',
--       'public.add_sandbox_pack_credits(text, uuid, text, integer, text, text, integer, uuid, timestamptz)', 'EXECUTE'),
--   has_function_privilege('anon',
--       'public.add_sandbox_pack_credits(text, uuid, text, integer, text, text, integer, uuid, timestamptz)', 'EXECUTE'),
--   (SELECT prosecdef IS NOT TRUE FROM pg_proc
--     WHERE oid = 'public.add_sandbox_pack_credits(text, uuid, text, integer, text, text, integer, uuid, timestamptz)'::regprocedure);
--
-- Sandbox pack grants this ET month, per account and pack (read-only; more than one row per
-- pair can only predate this migration):
-- SELECT user_id, product_id, count(*) AS grants
--   FROM public.credit_purchases
--  WHERE environment = 'Sandbox'
--    AND created_at >= date_trunc('month', now() AT TIME ZONE 'America/New_York')
--                          AT TIME ZONE 'America/New_York'
--  GROUP BY 1, 2
--  ORDER BY 3 DESC;
