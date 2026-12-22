-- 223_competitor_map_cache.sql
--
-- Why: the report's competitor list was the five LARGEST companies in the same FMP industry, not
-- competitors (2026-12-21). Intel's list was Micron, NVIDIA, TSMC, Broadcom and SK hynix: AMD, its
-- "primary competitor" by Intel's own 10-K, was sixth by market cap and cut, and Intel left memory
-- in 2025. CoreWeave's top threat was Fortinet; Joby's was a door-lock maker. Owner decision
-- 2026-12-21, "10-K first, then AI": app/services/competitor_map_service.py reads the competition
-- passages of the company's latest annual report on SEC EDGAR; Gemini (no web search) lists the
-- rivals they name, adding rivals from its own knowledge when fewer than three check out; code
-- checks every row against the ticker's FMP profile.
--
-- This table is that service's Tier-2 cache: one row per company, rebuilt every 90 days (14 days
-- for a company with no checked rival). Without it the service still works from memory, but the
-- map is rebuilt (one Gemini call and two SEC reads per company) every 6 hours and on every web
-- restart.
--
-- Schema: ticker (PK, the report's ticker), status ('ok' | 'empty'), competitors (JSONB list of
-- {ticker, name, segment, basis}, most direct first; basis 'filing' = named in the annual report,
-- 'knowledge' = the model's own knowledge), the annual report it read (form, accession, filing
-- date; NULL when none was read), the company's name when the map was built (focal_name: a row
-- whose ticker now belongs to another company is rebuilt), the map version (a row of another
-- version is rebuilt), computed_at, expires_at. Read by primary key only, so no other index.
--
-- Service-role only (database.md): AI output and FMP-derived company names, read only by the
-- backend.
--
-- Idempotent: CREATE ... IF NOT EXISTS, DROP POLICY IF EXISTS before CREATE POLICY. New table, no
-- data touched. Deploy order: either order works (the service treats a missing table as a cache
-- miss and logs a WARNING per read); apply it before or with the deploy.
--
-- Verify after applying (read-only):
--   SELECT relname, relrowsecurity FROM pg_class WHERE relname = 'competitor_map_cache';
--       -- expect one row, true
--   SELECT ticker, status, jsonb_array_length(competitors), filing_form, expires_at
--     FROM public.competitor_map_cache ORDER BY computed_at DESC LIMIT 10;
--
-- AFTER APPLYING: re-run scripts/dump_schema.sh and scripts/generate_schema_doc.py.

BEGIN;

CREATE TABLE IF NOT EXISTS public.competitor_map_cache (
    ticker            TEXT        PRIMARY KEY,
    status            TEXT        NOT NULL,
    competitors       JSONB       NOT NULL DEFAULT '[]'::jsonb,
    filing_form       TEXT,
    filing_accession  TEXT,
    filing_date       TEXT,
    focal_name        TEXT,
    model_version     TEXT        NOT NULL,
    computed_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at        TIMESTAMPTZ NOT NULL,
    CONSTRAINT competitor_map_cache_status_valid CHECK (status IN ('ok', 'empty')),
    CONSTRAINT competitor_map_cache_competitors_is_array CHECK (jsonb_typeof(competitors) = 'array')
);

-- For a table created by an earlier draft of this file.
ALTER TABLE public.competitor_map_cache ADD COLUMN IF NOT EXISTS focal_name TEXT;

ALTER TABLE public.competitor_map_cache ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "competitor_map_cache_service_all" ON public.competitor_map_cache;
CREATE POLICY "competitor_map_cache_service_all" ON public.competitor_map_cache
    FOR ALL TO service_role USING (true) WITH CHECK (true);
REVOKE ALL ON public.competitor_map_cache FROM anon, authenticated;
GRANT  ALL ON public.competitor_map_cache TO service_role;

COMMENT ON TABLE public.competitor_map_cache IS
    'Who competes with a company, most direct first, for the report''s competitor list (migration 223): the rivals '
    'its latest annual report names (basis filing), plus rivals from the model''s own knowledge when fewer than three '
    'check out (basis knowledge), each checked against the ticker''s FMP profile. Written and read only by '
    'app/services/competitor_map_service.py; rebuilt every 90 days.';

COMMIT;
