-- 222_marketing_studio_items.sql
--
-- Why: the owner (2026-12-19) reviews a week of marketing videos and pictures on a laptop at the weekend, approves each
-- one, sets its day and times, and it then posts by itself ("i don't have to approve on telegram anymore"; "Build it,
-- replace daily"). Until now every post was made and approved on its own day, and nothing could wait for a later one:
-- the publisher closes any approved post whose run day is not today or yesterday.
--
-- So an approved item waits HERE, in its own table, and becomes a run, its assets and its posts only when each
-- platform's time comes (app/services/marketing/studio_service.py, a step of the web's publisher loop). The posting
-- ledger never holds a future post, so nothing in it had to learn about schedules.
--
-- (a) marketing_studio_items: one approved story (a video and / or a picture) for one ET day and slot.
--     * lane: 'studio_a' or 'studio_b' (two stories a day at most); the run it becomes carries the same lane.
--     * posts: [{"platform","format","title","caption","at"}], captions exactly as approved, `at` an ISO UTC instant.
--     * media: {"video": {...}, "image": {...}} — storage path, sha256, bytes, size in pixels, the picture's alt text.
--     * released: the platforms already handed to the ledger. Written BEFORE their posts are inserted; a crash between
--       the two is repaired on the next tick (a post's idempotency key is unique, so it can never be made twice).
--     * version: every write is a compare-and-swap on it, so the laptop and the web can never undo each other.
--     * last_error / alerted_at: why the web could not post it yet, and when the owner was told (once per problem).
--     A day and slot hold one item, unless it was cancelled before any of it was released. A rehearsal (dry_run) holds
--     its slot too, though it never stops that day's daily posts.
-- (b) marketing_studio_state: ONE row the web refreshes while the feature is on. The laptop page reads it to say
--     whether production will really post (the laptop cannot see Railway's settings).
-- (c) marketing_runs.lane accepts the two studio lanes. marketing_scripts is unchanged: a studio item has no script.
--
-- Idempotent: CREATE ... IF NOT EXISTS, DROP ... IF EXISTS before each ADD / CREATE POLICY. One transaction.
-- Safe on live tables: the lane CHECK re-validates a few hundred rows. Apply outside 10:00-10:45 and 16:00-16:45 ET.
--
-- Deploy order: apply this BEFORE switching MARKETING_STUDIO_ENABLED on. With the switch off no code reads either
-- table. Never re-run 210 after this migration: its lane CHECK refuses the studio lanes once such a run exists.
--
-- Rollback: switch MARKETING_STUDIO_ENABLED off (nothing more is released; what is scheduled waits here).
--
-- Verify after applying (read-only):
--   SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'marketing_runs_lane_valid';
--       -- expect main, spotlight, studio_a, studio_b
--   SELECT relname, relrowsecurity FROM pg_class WHERE relname IN ('marketing_studio_items', 'marketing_studio_state');
--       -- expect two rows, both true
--
-- AFTER APPLYING: re-run scripts/dump_schema.sh and scripts/generate_schema_doc.py.

BEGIN;

CREATE TABLE IF NOT EXISTS public.marketing_studio_items (
    id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    slug        TEXT        NOT NULL,
    run_date    DATE        NOT NULL,
    lane        TEXT        NOT NULL,
    topic       TEXT        NOT NULL,
    title       TEXT        NOT NULL,
    subjects    TEXT[]      NOT NULL DEFAULT '{}',
    sources     JSONB       NOT NULL DEFAULT '[]'::jsonb,
    posts       JSONB       NOT NULL,
    media       JSONB       NOT NULL,
    status      TEXT        NOT NULL DEFAULT 'scheduled',
    dry_run     BOOLEAN     NOT NULL DEFAULT FALSE,
    version     INTEGER     NOT NULL DEFAULT 1,
    released    TEXT[]      NOT NULL DEFAULT '{}',
    run_id      UUID        REFERENCES public.marketing_runs (id) ON DELETE RESTRICT,
    approved_by TEXT        NOT NULL,
    approved_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_error  TEXT,
    alerted_at  TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE public.marketing_studio_items DROP CONSTRAINT IF EXISTS marketing_studio_items_lane_valid;
ALTER TABLE public.marketing_studio_items
    ADD CONSTRAINT marketing_studio_items_lane_valid CHECK (lane IN ('studio_a', 'studio_b'));

ALTER TABLE public.marketing_studio_items DROP CONSTRAINT IF EXISTS marketing_studio_items_status_valid;
ALTER TABLE public.marketing_studio_items
    ADD CONSTRAINT marketing_studio_items_status_valid CHECK (status IN ('scheduled', 'done', 'cancelled'));

ALTER TABLE public.marketing_studio_items DROP CONSTRAINT IF EXISTS marketing_studio_items_shape_valid;
ALTER TABLE public.marketing_studio_items
    ADD CONSTRAINT marketing_studio_items_shape_valid
    CHECK (jsonb_typeof(posts) = 'array' AND jsonb_typeof(media) = 'object' AND jsonb_typeof(sources) = 'array');

-- One item per (day, slot). A cancelled item frees its slot only while nothing of it was released.
DROP INDEX IF EXISTS public.uq_marketing_studio_items_slot;
CREATE UNIQUE INDEX uq_marketing_studio_items_slot
    ON public.marketing_studio_items (run_date, lane)
    WHERE status <> 'cancelled' OR run_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_marketing_studio_items_due
    ON public.marketing_studio_items (status, run_date);

CREATE TABLE IF NOT EXISTS public.marketing_studio_state (
    id       SMALLINT    PRIMARY KEY DEFAULT 1,
    seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    details  JSONB       NOT NULL DEFAULT '{}'::jsonb
);

ALTER TABLE public.marketing_studio_state DROP CONSTRAINT IF EXISTS marketing_studio_state_one_row;
ALTER TABLE public.marketing_studio_state
    ADD CONSTRAINT marketing_studio_state_one_row CHECK (id = 1);

ALTER TABLE public.marketing_runs DROP CONSTRAINT IF EXISTS marketing_runs_lane_valid;
ALTER TABLE public.marketing_runs
    ADD CONSTRAINT marketing_runs_lane_valid CHECK (lane IN ('main', 'spotlight', 'studio_a', 'studio_b'));

-- Service-role only: captions and media paths of posts that are not public yet.
ALTER TABLE public.marketing_studio_items ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "marketing_studio_items_service_all" ON public.marketing_studio_items;
CREATE POLICY "marketing_studio_items_service_all" ON public.marketing_studio_items
    FOR ALL TO service_role USING (true) WITH CHECK (true);
REVOKE ALL ON public.marketing_studio_items FROM anon, authenticated;
GRANT  ALL ON public.marketing_studio_items TO service_role;

ALTER TABLE public.marketing_studio_state ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "marketing_studio_state_service_all" ON public.marketing_studio_state;
CREATE POLICY "marketing_studio_state_service_all" ON public.marketing_studio_state
    FOR ALL TO service_role USING (true) WITH CHECK (true);
REVOKE ALL ON public.marketing_studio_state FROM anon, authenticated;
GRANT  ALL ON public.marketing_studio_state TO service_role;

COMMENT ON TABLE public.marketing_studio_items IS
    'Marketing stories the owner approved on the laptop review page for one ET day and slot (migration 222). The web '
    'releases each platform''s post into marketing_runs / marketing_assets / marketing_posts at its own time '
    '(app/services/marketing/studio_service.py); until then nothing of it is in the posting ledger. Every write is a '
    'compare-and-swap on version.';
COMMENT ON TABLE public.marketing_studio_state IS
    'One row the web refreshes while MARKETING_STUDIO_ENABLED is on: which platforms it can post to and whether '
    'publishing is live, so the laptop page can say if the schedule will really go out (migration 222).';
COMMENT ON COLUMN public.marketing_runs.lane IS
    'Which run of the day this row is: main or spotlight (claimed by the media worker, migration 210), or studio_a / '
    'studio_b (an approved marketing_studio_items row released by the web, migration 222; no worker claims one).';

COMMIT;
