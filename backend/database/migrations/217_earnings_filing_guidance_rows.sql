-- 217_earnings_filing_guidance_rows.sql
--
-- Why: the live earnings sheet's Outlook showed ONE verbatim sentence of the company's release
-- (`guidance`, migration 209), which hid most of the guide. On Salesforce's 2026-12-02 report it
-- showed the new Q4 line alone, while the release RAISED its FY27 revenue and EPS guide. Owner
-- decision 2026-12-03: "no. it's too much words. keep it very simple! only use the important
-- numbers", then "Compare with last quarter (Recommended)" and "Revenue + EPS, quarter + year
-- (Recommended)". So the sheet now shows a 4-row table (next-quarter revenue, full-year revenue,
-- next-quarter EPS, full-year EPS), each tagged New / Raised / Lowered / Maintained against the
-- company's PREVIOUS results release.
--
-- `earnings_filing_service` reads those figures out of the release itself: the model only points
-- at verbatim spans (and two closed enums), code checks every span against the release, parses
-- the numbers, and measures them against the quarter's own verified actuals; a row failing any
-- check is dropped alone. The previous release is read ONCE per report, after this report's own
-- figures, with the same checks. These columns keep both on the existing row, so a restart shows
-- the table and its tags again without reading SEC or calling the model a second time.
--
-- Holds ONLY what the company's own releases said, as 209's columns do: never FMP data.
--
-- Each jsonb column holds a list of rows:
--   [{"metric": "revenue" | "eps_adjusted" | "eps_gaap",
--     "period": "next_quarter" | "full_year",
--     "low": <number>, "high": <number>,          -- revenue in dollars, EPS in dollars per share
--     "banded": <bool>}]                           -- measured against the release's own actual
-- The reader is LOSSY (`earnings_live_service.guide_rows_from`): a malformed entry is dropped
-- with a WARNING and costs only itself; NULL is "none".
--
-- DEPLOY ORDER: apply this BEFORE the backend deploy that writes these columns (the same deploy
-- moves FILING_VERIFIER_VERSION to 2). The code is safe either way, but only this order keeps
-- the table: the read selects "*", so a table without these columns still restores every other
-- field; a write carrying them to a table without them is refused (PGRST204) and sent once more
-- without them (WARNING "is migration 217 applied?"), so the figures, the sentence and the link
-- are kept while the rows and the tag live only in the process.
--
-- Idempotent: ADD COLUMN IF NOT EXISTS; COMMENT is re-runnable. No new table, so no RLS, grant,
-- policy or schema_curation change (209's service_role-only posture covers these columns).
--
-- AFTER APPLYING: re-run scripts/dump_schema.sh and scripts/generate_schema_doc.py (the Database
-- Atlas) in one change.
--
-- VERIFY (read-only) right after applying → three rows: guidance_rows | jsonb,
-- prior_accession | text, prior_guidance_rows | jsonb
-- SELECT column_name, data_type FROM information_schema.columns
--  WHERE table_schema = 'public' AND table_name = 'earnings_filing_cache'
--    AND column_name IN ('guidance_rows', 'prior_guidance_rows', 'prior_accession')
--  ORDER BY column_name;

ALTER TABLE public.earnings_filing_cache ADD COLUMN IF NOT EXISTS guidance_rows       JSONB;
ALTER TABLE public.earnings_filing_cache ADD COLUMN IF NOT EXISTS prior_guidance_rows JSONB;
ALTER TABLE public.earnings_filing_cache ADD COLUMN IF NOT EXISTS prior_accession     TEXT;

COMMENT ON COLUMN public.earnings_filing_cache.guidance_rows IS
    'The release''s own guidance figures for revenue and EPS, next quarter and full year: a list '
    'of {metric, period, low, high, banded}, each number read by code from a verbatim span of the '
    'release and measured against the quarter''s own actuals. NULL when none verified.';
COMMENT ON COLUMN public.earnings_filing_cache.prior_guidance_rows IS
    'The same rows from the company''s PREVIOUS results release (45-200 days earlier), read once '
    'for the Raised / Lowered / Maintained tag. An empty list when that release gave none; NULL '
    'while it was never read or the read failed.';
COMMENT ON COLUMN public.earnings_filing_cache.prior_accession IS
    'SEC accession number of that previous release, set once its read settled, so a restart '
    'never reads it again. NULL while it was never read or the read failed.';
