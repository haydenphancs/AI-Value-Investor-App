-- 218_terms_acceptances.sql
--
-- Why: users accept the Terms of Use through the sign-in-wrap line under the Sign In button
-- ("By tapping Sign In or Create Account, or continuing with Apple or Google, you agree to the
-- Terms of Use..."). Courts enforce in-app terms on conspicuous notice plus an affirmative act
-- (Berman v. Freedom Financial, 9th Cir. 2022; Meyer v. Uber, 2d Cir. 2017), and the party
-- relying on the terms has to PROVE which version a user saw and when. Nothing recorded that:
-- no version, no timestamp. Owner decision 2026-12-08: "Text + record acceptance (Recommended)",
-- with no forced re-accept screen.
--
-- One row per explicit acceptance act: the app posts POST /users/me/terms-acceptance right after
-- a sign-in, sign-up, Apple or Google sign-in the user tapped (never on a silent session
-- restore). Rows are append-only history; a user who signs in ten times has ten rows, which is
-- the evidence. `terms_version` is the Terms' "Last updated" date as YYYY-MM-DD
-- (app/legal_versions.py TERMS_VERSION; the route refuses any other value).
--
-- Account-only, so user_id is FK-bound to public.users with ON DELETE CASCADE: deleting the
-- account deletes its acceptance history with it (privacy policy: deletion is immediate).
--
-- Idempotent: CREATE TABLE / INDEX IF NOT EXISTS, DROP POLICY IF EXISTS before CREATE,
-- declarative REVOKE / GRANT, re-runnable COMMENTs. One transaction.
--
-- DEPLOY ORDER: apply this BEFORE the backend deploy that adds the route. Applied late, the
-- route answers 503 TERMS_ACCEPTANCE_UNAVAILABLE and the app keeps the acceptance queued and
-- retries it; sign-in itself never depends on it.
--
-- AFTER APPLYING: re-run scripts/dump_schema.sh and scripts/generate_schema_doc.py (the Database
-- Atlas) in one change.

BEGIN;

CREATE TABLE IF NOT EXISTS public.terms_acceptances (
    id            BIGSERIAL PRIMARY KEY,
    user_id       UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    terms_version TEXT NOT NULL CHECK (terms_version ~ '^\d{4}-\d{2}-\d{2}$'),
    surface       TEXT NOT NULL CHECK (surface IN ('sign_in', 'sign_up', 'apple', 'google')),
    app_version   TEXT CHECK (app_version IS NULL OR char_length(app_version) BETWEEN 1 AND 32),
    platform      TEXT CHECK (platform IS NULL OR char_length(platform) BETWEEN 1 AND 16),
    accepted_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_terms_acceptances_user
    ON public.terms_acceptances (user_id, accepted_at DESC);

COMMENT ON TABLE public.terms_acceptances IS
    'Evidence that a user accepted a version of the Terms of Use: one append-only row per '
    'explicit sign-in / sign-up / Apple / Google tap, posted by the app to '
    'POST /users/me/terms-acceptance. Account-only; cascades with the account. Service-role-only.';
COMMENT ON COLUMN public.terms_acceptances.terms_version IS
    'The Terms'' "Last updated" date as YYYY-MM-DD (app/legal_versions.py TERMS_VERSION).';
COMMENT ON COLUMN public.terms_acceptances.surface IS
    'Which acceptance act: sign_in, sign_up, apple or google (the sign-in-wrap line covers all four).';
COMMENT ON COLUMN public.terms_acceptances.accepted_at IS
    'Server time the acceptance was recorded (not the client''s clock).';

-- ── RLS + grants: service_role only ──────────────────────────────────────────────────────
ALTER TABLE public.terms_acceptances ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "terms_acceptances_service_all" ON public.terms_acceptances;
CREATE POLICY "terms_acceptances_service_all" ON public.terms_acceptances
    FOR ALL TO service_role USING (true) WITH CHECK (true);

REVOKE ALL ON public.terms_acceptances FROM anon, authenticated;

-- A table with no GRANT is owner-only, not open (169's lesson): grant service_role explicitly.
GRANT ALL ON public.terms_acceptances TO service_role;
GRANT USAGE, SELECT ON SEQUENCE public.terms_acceptances_id_seq TO service_role;

COMMIT;

-- VERIFY (read-only) right after applying → one row: t | t | f
-- SELECT
--   to_regclass('public.terms_acceptances') IS NOT NULL,
--   (SELECT relrowsecurity FROM pg_class WHERE oid = 'public.terms_acceptances'::regclass),
--   has_table_privilege('authenticated', 'public.terms_acceptances', 'SELECT');
