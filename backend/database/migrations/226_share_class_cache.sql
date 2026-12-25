-- 226_share_class_cache.sql
--
-- Why: the market value on the stock page was 3 to 12% too low for some companies with two classes
-- of stock (2026-12-25). FMP's current market cap is a price times a share count taken from the
-- cover page of the newest filing, and for these companies it keeps only the listed class: UPS was
-- valued on 752M class B shares, without its 100M class A shares. FMP does not do it to every
-- two-class company, and it can change from one filing to the next, so there is no list of
-- companies to keep: app/services/company_shares_service.py compares FMP's count with the newest
-- quarterly statement's, and when FMP's is clearly lower it reads the counts per class from the
-- filing's own cover page on SEC EDGAR (rule: app/utils/share_classes.py). The same comparison finds
-- a company with one class whose count FMP has not brought up to date (LCID: 318M shares for 396M).
--
-- This table is that service's memory: one row per company that was looked at, asked again after 30
-- days or when a newer quarter is out. Without it the service works from memory, but every web
-- restart forgets the verdicts: Home, Tracking and chat then show FMP's lower figure again until
-- somebody opens that company's page, and each of those openings costs two small SEC reads.
--
-- Schema: symbol (PK, FMP's spelling), the filing it was read from (cik, accession, form), reason
-- (the rule's own word for the verdict), listed_shares (what FMP's cap was built on: cap ÷ price),
-- statement_shares and period_end (the newest quarterly statement's average basic count), classes
-- (JSONB list of {shares, matched, symbol}; matched = the class FMP counts, symbol = the class's
-- own ticker when it is not the row's; NULL when FMP's figure stands), known (false: a class is
-- missing but whether it belongs in the value cannot be told, so the app leaves the figure out),
-- rule_version (a row of another version is ignored), checked_at. Counts of shares only, never a
-- price or a market cap. Read whole at boot and by primary key, so no other index.
--
-- Service-role only (database.md): read and written only by the backend.
--
-- Idempotent: CREATE ... IF NOT EXISTS, DROP POLICY IF EXISTS before CREATE POLICY. New table, no
-- data touched. Deploy order: either order works (a missing table is logged as a WARNING and the
-- service keeps its verdicts in memory only); apply it before or with the deploy.
--
-- Verify after applying (read-only):
--   SELECT relname, relrowsecurity FROM pg_class WHERE relname = 'share_class_cache';
--       -- expect one row, true
--   SELECT symbol, reason, known, listed_shares, statement_shares, form, checked_at
--     FROM public.share_class_cache WHERE classes IS NOT NULL ORDER BY checked_at DESC LIMIT 20;
--       -- the companies whose market value the app now corrects (known) or leaves out (not known)
--
-- AFTER APPLYING: re-run scripts/dump_schema.sh and scripts/generate_schema_doc.py.

BEGIN;

CREATE TABLE IF NOT EXISTS public.share_class_cache (
    symbol            TEXT             PRIMARY KEY,
    cik               TEXT,
    accession         TEXT,
    form              TEXT,
    reason            TEXT             NOT NULL,
    listed_shares     DOUBLE PRECISION NOT NULL,
    statement_shares  DOUBLE PRECISION NOT NULL,
    period_end        DATE,
    classes           JSONB,
    known             BOOLEAN          NOT NULL DEFAULT TRUE,
    rule_version      INTEGER          NOT NULL,
    checked_at        TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
    CONSTRAINT share_class_cache_counts_positive CHECK (listed_shares > 0 AND statement_shares > 0),
    CONSTRAINT share_class_cache_classes_is_array
        CHECK (classes IS NULL OR jsonb_typeof(classes) = 'array')
);

ALTER TABLE public.share_class_cache ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "share_class_cache_service_all" ON public.share_class_cache;
CREATE POLICY "share_class_cache_service_all" ON public.share_class_cache
    FOR ALL TO service_role USING (true) WITH CHECK (true);
REVOKE ALL ON public.share_class_cache FROM anon, authenticated;
GRANT  ALL ON public.share_class_cache TO service_role;

COMMENT ON TABLE public.share_class_cache IS
    'Companies whose FMP market cap was checked for a share class left out (migration 226): FMP''s share count, the '
    'newest statement''s, and the count per class from the filing''s cover page on SEC EDGAR; classes NULL when '
    'FMP''s figure stands. Share counts only, never a price or a cap. Written and read only by '
    'app/services/company_shares_service.py; asked again after 30 days or a newer quarter.';

COMMIT;
