-- 221_portfolio_amount_basis.sql
--
-- Why: a holding is entered as shares OR as a dollar amount (`portfolio_items.shares` /
-- `.market_value`). Shares are multiplied by the live price; a dollar amount was used exactly
-- as typed, forever: $1,000 of INTC still counted as $1,000 after INTC rose 20%. So the
-- Diversification score, the sector split, the Snapshots weights and the weekly summary of an
-- amount-only portfolio never moved with the market. Owner 2026-12-18: "when the value is
-- changed, it should recalculate based on the new value right?", then "Build both parts".
--
--   portfolio_amount_basis — ONE row per holding entered as a dollar amount: how many shares
--   that amount bought at the price of the moment it was typed (`implied_shares`). Its value now
--   is implied_shares x the live price.
--     * entered_amount  the typed amount this row belongs to. A row whose entered_amount is not
--                       the holding's current market_value is ignored and rebuilt, so a write by
--                       a server that does not know this table can never pair a new amount with
--                       an old price.
--     * last_price / last_price_at  the price this row was last checked at, and when. It is
--                       moved forward every few days, so a stock split shows as a jump between
--                       two close dates (and implied_shares is then multiplied by the split),
--                       never as a crash. It is also the fallback value while prices are down.
--   Every row is complete in itself (its shares belong to its price), so the backend writes with a
--   plain upsert and of two writers the last one wins without harm.
--
-- `portfolio_items` itself is unchanged: it stays the record of what the user TYPED (the weekly
-- summary's holdings fingerprint and the app's edit sheet read it), and no hot read of it
-- (GET /portfolios) gains a column that must exist before a deploy.
--
-- EXISTING AMOUNTS start on the first read after the deploy: the price of the day they were typed
-- was never stored, so each is taken as right on that day and moves from there. No backfill.
--
-- FK to portfolios(id) ON DELETE CASCADE: deleting a portfolio (and so an account) deletes its
-- rows. No FK to portfolio_items on purpose: PUT /portfolios/{id}/tickers deletes and re-inserts
-- those rows on every membership edit, which must not reset a holding's price history.
-- Service-role-only: the app has no Supabase client; the backend is the only reader.
--
-- Idempotent: CREATE TABLE IF NOT EXISTS, DROP POLICY IF EXISTS before CREATE, declarative
-- REVOKE / GRANT, re-runnable COMMENTs. One transaction.
--
-- DEPLOY ORDER: either way round is safe. With the table missing the backend logs one warning and
-- keeps using amounts exactly as typed (today's behaviour); it starts by itself once this is
-- applied. Switch: PORTFOLIO_LIVE_AMOUNTS_ENABLED (default on; false = amounts as typed).
--
-- AFTER APPLYING: re-run scripts/dump_schema.sh and scripts/generate_schema_doc.py (the Database
-- Atlas) in one change, and drop the table from _PENDING_MIGRATION_TABLES in
-- tests/test_schema_doc_generator.py.

BEGIN;

CREATE TABLE IF NOT EXISTS public.portfolio_amount_basis (
    portfolio_id   UUID NOT NULL REFERENCES public.portfolios(id) ON DELETE CASCADE,
    ticker         TEXT NOT NULL,
    -- Postgres sorts NaN above every number, so `> 0` alone lets it in.
    entered_amount NUMERIC(20,2) NOT NULL CHECK (entered_amount > 0 AND entered_amount <> 'NaN'),
    implied_shares DOUBLE PRECISION NOT NULL
                   CHECK (implied_shares > 0 AND implied_shares < 'Infinity'::double precision),
    last_price     DOUBLE PRECISION NOT NULL
                   CHECK (last_price > 0 AND last_price < 'Infinity'::double precision),
    last_price_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (portfolio_id, ticker)
);

COMMENT ON TABLE public.portfolio_amount_basis IS
    'One row per holding entered as a DOLLAR AMOUNT: the shares that amount bought at the price of the moment it was typed (implied_shares), so its value follows the live price. Read and written by portfolio_live_amounts.py. A row whose entered_amount differs from portfolio_items.market_value is ignored and rebuilt. Migration 221.';
COMMENT ON COLUMN public.portfolio_amount_basis.implied_shares IS
    'entered_amount / price when typed, multiplied by every stock split since.';
COMMENT ON COLUMN public.portfolio_amount_basis.last_price IS
    'The price the row was last checked at (moved forward every few days): a split shows as a jump from it; also the fallback while prices are unavailable.';

ALTER TABLE public.portfolio_amount_basis ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "portfolio_amount_basis_service_all" ON public.portfolio_amount_basis;
CREATE POLICY "portfolio_amount_basis_service_all" ON public.portfolio_amount_basis
    FOR ALL TO service_role USING (true) WITH CHECK (true);

REVOKE ALL ON public.portfolio_amount_basis FROM anon, authenticated;
-- A table with no GRANT is owner-only, not open (169's lesson): grant service_role explicitly.
GRANT ALL ON public.portfolio_amount_basis TO service_role;

COMMIT;
