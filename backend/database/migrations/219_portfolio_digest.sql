-- 219_portfolio_digest.sql
--
-- Why: the weekly AI portfolio digest (owner 2026-12-10: "Chat + weekly AI digest", "Pro/Max
-- only", built switched OFF behind PORTFOLIO_DIGEST_ENABLED until counsel approves). A digest
-- is one model call (plus at most one re-ask) over a portfolio's facts, generated only when the
-- user taps Generate (POST /api/v1/portfolios/{id}/digest); GET only reads what was generated.
-- Two things need storage:
--
--   1. portfolio_digest_cache — the generated digest, keyed by (portfolio_id, covered ISO week,
--      holdings_hash). holdings_hash is a sha256 of the ENTERED rows (ticker, shares,
--      market_value to the cent, and their count) — never price-derived, so a price tick never
--      invalidates it and an edited holding always does. Tier 2 of the usual cache-aside pair
--      (Tier 1 is process memory, 5 min). A row outlives its week (expires_at ~35 days) so GET
--      can still show the last digest as "outdated"; a digest with a section the server could
--      not read is kept one hour only. Both FKs cascade: deleting the portfolio or the account
--      deletes its digests.
--
--   2. portfolio_digest_attempts — the weekly CAP ledger. One row per generation attempt that
--      got past the cache: 'pending' when claimed, then 'ready', 'degraded' (the write-up failed
--      its checks twice, or the model step failed: it still COUNTS) or 'void' (stopped before
--      any model call: too few holdings, a price outage, holdings changed mid-way — it does NOT
--      count). portfolio_id deliberately has NO foreign key, so deleting a portfolio does not
--      delete its attempts: the PER-ACCOUNT cap keeps counting them for the rest of the week.
--      (A re-created portfolio has a new id, so its own per-portfolio count starts at zero;
--      the per-account cap is the bound that survives a delete-and-recreate.)
--      user_id cascades with the account.
--
--   claim_portfolio_digest_attempt(...) counts the non-void attempts of the account and of the
--   portfolio for the week and inserts a 'pending' row only when BOTH are under their caps
--   (PORTFOLIO_DIGEST_MAX_PER_PORTFOLIO_WEEK / _PER_USER_WEEK, passed by the backend), under a
--   per-account transaction advisory lock so two simultaneous taps cannot both read "under the
--   cap". It has no EXCEPTION block: any error reaches the backend, which refuses the digest
--   (the cap FAILS CLOSED; status "unavailable").
--
-- Account-only (the routes take the strict session), so user_id is FK-bound to public.users.
-- Service-role-only: the app has no Supabase client; the backend is the only reader.
--
-- Idempotent: CREATE TABLE / INDEX IF NOT EXISTS, DROP POLICY IF EXISTS before CREATE,
-- CREATE OR REPLACE FUNCTION, declarative REVOKE / GRANT, re-runnable COMMENTs. One transaction.
--
-- DEPLOY ORDER: apply this BEFORE turning PORTFOLIO_DIGEST_ENABLED on. With the switch off
-- (the default) nothing reads either table. Applied late with the switch on, every POST answers
-- status "unavailable" (the claim fails closed) and GET answers "unavailable" — never a digest
-- generated without a cap.
--
-- AFTER APPLYING: re-run scripts/dump_schema.sh and scripts/generate_schema_doc.py (the Database
-- Atlas) in one change, and drop the two tables from _PENDING_MIGRATION_TABLES in
-- tests/test_schema_doc_generator.py.

BEGIN;

-- ── 1. The cache ─────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS public.portfolio_digest_cache (
    id             BIGSERIAL PRIMARY KEY,
    user_id        UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    portfolio_id   UUID NOT NULL REFERENCES public.portfolios(id) ON DELETE CASCADE,
    week_label     TEXT NOT NULL CHECK (week_label ~ '^\d{4}-W\d{2}$'),
    holdings_hash  TEXT NOT NULL CHECK (holdings_hash ~ '^[0-9a-f]{64}$'),
    digest_version TEXT NOT NULL CHECK (char_length(digest_version) BETWEEN 1 AND 64),
    digest         JSONB NOT NULL,
    facts          JSONB,
    model          TEXT CHECK (model IS NULL OR char_length(model) BETWEEN 1 AND 128),
    computed_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at     TIMESTAMPTZ NOT NULL,
    CONSTRAINT portfolio_digest_cache_key UNIQUE (portfolio_id, week_label, holdings_hash)
);

CREATE INDEX IF NOT EXISTS idx_portfolio_digest_cache_lookup
    ON public.portfolio_digest_cache (portfolio_id, user_id, computed_at DESC);
CREATE INDEX IF NOT EXISTS idx_portfolio_digest_cache_user
    ON public.portfolio_digest_cache (user_id);

COMMENT ON TABLE public.portfolio_digest_cache IS
    'Weekly AI portfolio digests (Tier 2 cache), one per (portfolio, covered ISO week, entered-'
    'holdings hash). Written only after a POST /portfolios/{id}/digest generation passed its '
    'checks; read by GET. Cascades with the portfolio and the account. Service-role-only.';
COMMENT ON COLUMN public.portfolio_digest_cache.week_label IS
    'ISO week of the covered Monday (YYYY-Www): the last completed Mon-Fri week in US Eastern time.';
COMMENT ON COLUMN public.portfolio_digest_cache.holdings_hash IS
    'sha256 hex of the sorted entered rows (ticker, shares, market_value to the cent) and their '
    'count. Never price-derived.';
COMMENT ON COLUMN public.portfolio_digest_cache.digest_version IS
    'Prompt / facts / rules version the digest was built under; a different value reads outdated.';
COMMENT ON COLUMN public.portfolio_digest_cache.digest IS
    'The served digest (DigestBodyResponse): code-rendered rows plus validated, number-free AI text.';
COMMENT ON COLUMN public.portfolio_digest_cache.facts IS
    'The exact facts sent to the model (tickers, % weights, labels, dated events). No dollar '
    'amounts, share counts or portfolio name. Server-side audit only; never served.';
COMMENT ON COLUMN public.portfolio_digest_cache.model IS
    'The model that wrote the text. Server-side only; never serialised into a response.';

-- ── 2. The attempts ledger (weekly caps) ─────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS public.portfolio_digest_attempts (
    id           BIGSERIAL PRIMARY KEY,
    user_id      UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    -- Deliberately no FK: a deleted portfolio must not take its attempts with it (the
    -- per-account cap keeps counting them; a new portfolio gets a new id and its own count).
    portfolio_id UUID NOT NULL,
    week_label   TEXT NOT NULL CHECK (week_label ~ '^\d{4}-W\d{2}$'),
    outcome      TEXT NOT NULL DEFAULT 'pending'
                 CHECK (outcome IN ('pending', 'ready', 'degraded', 'void')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at  TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_portfolio_digest_attempts_user_week
    ON public.portfolio_digest_attempts (user_id, week_label);
CREATE INDEX IF NOT EXISTS idx_portfolio_digest_attempts_portfolio_week
    ON public.portfolio_digest_attempts (portfolio_id, week_label);

COMMENT ON TABLE public.portfolio_digest_attempts IS
    'Weekly cap ledger for the AI portfolio digest: one row per generation attempt past the '
    'cache. pending/ready/degraded count toward PORTFOLIO_DIGEST_MAX_PER_PORTFOLIO_WEEK and '
    '_PER_USER_WEEK; void (no model call made) does not. portfolio_id has no FK on purpose. '
    'Written only through claim_portfolio_digest_attempt. Service-role-only.';
COMMENT ON COLUMN public.portfolio_digest_attempts.outcome IS
    'pending (claimed) | ready | degraded (counts) | void (stopped before any model call; does not count).';

-- ── 3. The claim ─────────────────────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION public.claim_portfolio_digest_attempt(
    p_user_id            uuid,
    p_portfolio_id       uuid,
    p_week_label         text,
    p_max_per_portfolio  integer,
    p_max_per_user       integer
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'public', 'pg_temp'
AS $$
DECLARE
    v_user_used      integer;
    v_portfolio_used integer;
    v_id             bigint;
BEGIN
    IF p_user_id IS NULL OR p_portfolio_id IS NULL THEN
        RAISE EXCEPTION 'claim_portfolio_digest_attempt: user and portfolio are required'
            USING ERRCODE = '22023';
    END IF;
    IF p_week_label IS NULL OR p_week_label !~ '^\d{4}-W\d{2}$' THEN
        RAISE EXCEPTION 'claim_portfolio_digest_attempt: week_label must be YYYY-Www'
            USING ERRCODE = '22023';
    END IF;
    IF p_max_per_portfolio IS NULL OR p_max_per_portfolio < 1
       OR p_max_per_user IS NULL OR p_max_per_user < 1 THEN
        RAISE EXCEPTION 'claim_portfolio_digest_attempt: caps must be at least 1'
            USING ERRCODE = '22023';
    END IF;

    -- One claim at a time per account: two taps cannot both read "under the cap".
    PERFORM pg_advisory_xact_lock(hashtextextended('portfolio_digest_attempt:' || p_user_id::text, 0));

    SELECT count(*) INTO v_user_used
      FROM public.portfolio_digest_attempts
     WHERE user_id = p_user_id
       AND week_label = p_week_label
       AND outcome <> 'void';

    SELECT count(*) INTO v_portfolio_used
      FROM public.portfolio_digest_attempts
     WHERE user_id = p_user_id
       AND portfolio_id = p_portfolio_id
       AND week_label = p_week_label
       AND outcome <> 'void';

    IF v_user_used >= p_max_per_user OR v_portfolio_used >= p_max_per_portfolio THEN
        RETURN jsonb_build_object(
            'allowed', false,
            'user_used', v_user_used,
            'portfolio_used', v_portfolio_used
        );
    END IF;

    INSERT INTO public.portfolio_digest_attempts (user_id, portfolio_id, week_label)
    VALUES (p_user_id, p_portfolio_id, p_week_label)
    RETURNING id INTO v_id;

    RETURN jsonb_build_object(
        'allowed', true,
        'attempt_id', v_id,
        'user_used', v_user_used + 1,
        'portfolio_used', v_portfolio_used + 1
    );
END;
$$;

COMMENT ON FUNCTION public.claim_portfolio_digest_attempt(uuid, uuid, text, integer, integer) IS
    'Atomically counts the week''s non-void digest attempts (per account and per portfolio) and '
    'claims one when both are under their caps. No EXCEPTION block: an error reaches the backend, '
    'which fails closed. Service-role-only.';

-- ── RLS + grants: service_role only ──────────────────────────────────────────────────────
ALTER TABLE public.portfolio_digest_cache ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.portfolio_digest_attempts ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "portfolio_digest_cache_service_all" ON public.portfolio_digest_cache;
CREATE POLICY "portfolio_digest_cache_service_all" ON public.portfolio_digest_cache
    FOR ALL TO service_role USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS "portfolio_digest_attempts_service_all" ON public.portfolio_digest_attempts;
CREATE POLICY "portfolio_digest_attempts_service_all" ON public.portfolio_digest_attempts
    FOR ALL TO service_role USING (true) WITH CHECK (true);

REVOKE ALL ON public.portfolio_digest_cache FROM anon, authenticated;
REVOKE ALL ON public.portfolio_digest_attempts FROM anon, authenticated;

-- A table with no GRANT is owner-only, not open (169's lesson): grant service_role explicitly.
GRANT ALL ON public.portfolio_digest_cache TO service_role;
GRANT ALL ON public.portfolio_digest_attempts TO service_role;
GRANT USAGE, SELECT ON SEQUENCE public.portfolio_digest_cache_id_seq TO service_role;
GRANT USAGE, SELECT ON SEQUENCE public.portfolio_digest_attempts_id_seq TO service_role;

REVOKE ALL ON FUNCTION public.claim_portfolio_digest_attempt(uuid, uuid, text, integer, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.claim_portfolio_digest_attempt(uuid, uuid, text, integer, integer) FROM anon;
REVOKE ALL ON FUNCTION public.claim_portfolio_digest_attempt(uuid, uuid, text, integer, integer) FROM authenticated;
GRANT EXECUTE ON FUNCTION public.claim_portfolio_digest_attempt(uuid, uuid, text, integer, integer) TO service_role;

COMMIT;

-- VERIFY (read-only) right after applying → one row: t | t | t | t | f | f | f
-- SELECT
--   to_regclass('public.portfolio_digest_cache') IS NOT NULL,
--   to_regclass('public.portfolio_digest_attempts') IS NOT NULL,
--   (SELECT relrowsecurity FROM pg_class WHERE oid = 'public.portfolio_digest_cache'::regclass),
--   (SELECT relrowsecurity FROM pg_class WHERE oid = 'public.portfolio_digest_attempts'::regclass),
--   has_table_privilege('authenticated', 'public.portfolio_digest_cache', 'SELECT'),
--   has_table_privilege('authenticated', 'public.portfolio_digest_attempts', 'SELECT'),
--   has_function_privilege('authenticated',
--       'public.claim_portfolio_digest_attempt(uuid, uuid, text, integer, integer)', 'EXECUTE');
