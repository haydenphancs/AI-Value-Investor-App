-- 220_portfolio_digest_schedule.sql
--
-- Why: the weekly portfolio summary is no longer written on a tap. Owner 2026-12-13: "Saturday
-- morning, no button (Recommended)", for "the users who turn on the portfolio insights", "Every
-- portfolio with 2+ holdings", and "Yes, keep it on the server". A job writes every summary on
-- Saturday at 07:00 ET (retries at 09:00 and 11:00 ET) — but the two things that decide WHO gets
-- one lived only on the phone: the Portfolio Insights switch (UserDefaults) and the Cay AI
-- permission (AIConsentStore, sent per request as X-AI-Consent-Version). A job that runs with
-- nobody tapping has no request to read them from, so the app now reports them here.
--
--   portfolio_digest_schedule — ONE row per account = "Portfolio Insights is on and the Cay AI
--   permission whose screen says the summary is written each Saturday was given". The app
--   writes it through PUT /api/v1/portfolios/digest/schedule:
--     * ON  (Insights turned on, permission granted, or a foreground while both hold) upserts
--           the row with the accepted permission version (it must be at least
--           PORTFOLIO_DIGEST_MIN_CONSENT_VERSION, 5, or the route refuses);
--     * OFF (Insights turned off, or the permission withdrawn) DELETES the row.
--   No row = no Saturday summary. The job also re-checks the version against the CURRENT minimum
--   and the plan (users.tier, Pro/Max) on every run, so a raised minimum or a lapsed plan stops
--   it without touching this table. The row stores no holdings and no text: the user id, the
--   permission version and two timestamps.
--
-- Account-only (the route takes the strict session), so user_id is FK-bound to public.users
-- with ON DELETE CASCADE: deleting the account deletes the record.
-- Service-role-only: the app has no Supabase client; the backend is the only reader.
--
--   notification_job_state row 'portfolio_digest_weekly' — the job's day claim (migration 147
--   RPCs). Its `enabled` column is the no-deploy kill switch:
--     UPDATE public.notification_job_state SET enabled = false WHERE job = 'portfolio_digest_weekly';
--
-- Idempotent: CREATE TABLE / INDEX IF NOT EXISTS, DROP POLICY IF EXISTS before CREATE,
-- declarative REVOKE / GRANT, re-runnable COMMENTs, INSERT ... ON CONFLICT DO NOTHING.
-- One transaction.
--
-- DEPLOY ORDER: apply this BEFORE deploying the backend that has the route. With the table
-- missing the route answers 503 and the job logs and skips the run (no summary is written
-- without a record). Nothing runs while PORTFOLIO_DIGEST_SCHEDULE_ENABLED is off (the default).
--
-- AFTER APPLYING: re-run scripts/dump_schema.sh and scripts/generate_schema_doc.py (the Database
-- Atlas) in one change, and drop the table from _PENDING_MIGRATION_TABLES in
-- tests/test_schema_doc_generator.py.

BEGIN;

CREATE TABLE IF NOT EXISTS public.portfolio_digest_schedule (
    user_id         UUID PRIMARY KEY REFERENCES public.users(id) ON DELETE CASCADE,
    consent_version INTEGER NOT NULL CHECK (consent_version BETWEEN 1 AND 999),
    enabled_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE public.portfolio_digest_schedule IS
    'One row per account whose app reported Portfolio Insights ON with the Cay AI permission that says the weekly summary is written each Saturday (consent_version = the accepted version). The Saturday portfolio-summary job writes summaries only for these accounts (and only on Pro/Max). Turning Insights off or withdrawing the permission deletes the row. Written by PUT /api/v1/portfolios/digest/schedule (portfolio_digest_schedule.py). Migration 220.';
COMMENT ON COLUMN public.portfolio_digest_schedule.consent_version IS
    'The Cay AI permission version the app reported when it turned the schedule on; the job re-checks it against PORTFOLIO_DIGEST_MIN_CONSENT_VERSION on every run.';
COMMENT ON COLUMN public.portfolio_digest_schedule.enabled_at IS
    'When the row was first written (kept across later ON reports).';

ALTER TABLE public.portfolio_digest_schedule ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "portfolio_digest_schedule_service_all" ON public.portfolio_digest_schedule;
CREATE POLICY "portfolio_digest_schedule_service_all" ON public.portfolio_digest_schedule
    FOR ALL TO service_role USING (true) WITH CHECK (true);

REVOKE ALL ON public.portfolio_digest_schedule FROM anon, authenticated;
-- A table with no GRANT is owner-only, not open (169's lesson): grant service_role explicitly.
GRANT ALL ON public.portfolio_digest_schedule TO service_role;

-- The job's day claim (same shape as 205's stake-finder row).
INSERT INTO public.notification_job_state (job, enabled, updated_at)
VALUES ('portfolio_digest_weekly', TRUE, NOW())
ON CONFLICT (job) DO NOTHING;

COMMIT;
