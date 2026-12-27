#!/usr/bin/env python3
"""
generate_schema_doc.py — build the Caydex Database Atlas.

Reads   backend/database/schema_snapshot.sql   (the live pg_dump)
      + backend/scripts/schema_curation.py     (domains, purposes, key columns)
      + backend/app/**, backend/scripts/**     (which code touches which table)
Writes  documents/System Design/caydex-database-schema.html

Run it after every `dump_schema.sh`. The output is deterministic — same input,
byte-identical file — so the git diff shows what actually changed in the schema.

    ./venv/bin/python scripts/generate_schema_doc.py
    ./venv/bin/python scripts/generate_schema_doc.py --check

Exit codes:
    0  wrote the page (or --check passed)
    1  a table in the dump has no entry in schema_curation.py
    2  --check found a structural count that moved
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import schema_doc_data as data  # noqa: E402
import schema_doc_svg as svgmod  # noqa: E402
import schema_doc_template as tpl  # noqa: E402
from schema_parser import parse_dump  # noqa: E402

BACKEND = SCRIPT_DIR.parent
REPO = BACKEND.parent
DEFAULT_SOURCE = BACKEND / "database" / "schema_snapshot.sql"
DEFAULT_OUT = REPO / "documents" / "System Design" / "caydex-database-schema.html"

TITLE = "Caydex · Database Atlas"

MAINTENANCE = """  Caydex — Database Atlas (standalone, offline, no external assets).
  Every table in the Supabase database, grouped by what it is for, with its keys,
  indexes, RLS policies, relationships and the backend code that touches it.

  DO NOT HAND-EDIT THIS FILE. It is generated:

      cd backend && ./venv/bin/python scripts/generate_schema_doc.py

  Structure comes from backend/database/schema_snapshot.sql (refresh it with
  backend/scripts/dump_schema.sh). Descriptions come from COMMENT ON TABLE in the
  migrations first, then backend/scripts/schema_curation.py — edit one of those.

  Sibling docs: SYSTEM_DESIGN_GUIDELINES.md · caydex-system-design.html ·
  caydex-system-design-structure.html · caydex-ask-cay-ai-system-design.html"""

# Structural truths of the current snapshot. --check re-asserts them so a schema
# change that moves one of these is announced rather than silently reshaping the
# page. Update deliberately, in the same change as the migration.
EXPECTED: dict[str, int] = {
    # Refreshed 2026-08-21 after re-dumping a snapshot that was three migrations stale.
    # Every delta is accounted for, which is the point of asserting these at all:
    #   +2 tables / +2 policies / +2 rls  -> commodity_cache (149), index_cache (150)
    #   +2 functions / +2 secdef          -> claim_scheduled_job + finish_scheduled_job,
    #                                        from migration 147 — applied to Supabase before
    #                                        the previous dump but never captured in it.
    # Then 151 took policies 197 -> 195: it DROPped etf_snapshot_cache_public_read and
    # etf_detail_cache_public_read, so those two caches are service_role-only like 149/150.
    #
    # Refreshed 2026-08-22 for migration 154 (chat free follow-up). The ONLY delta:
    #   +2 functions / +2 secdef -> claim_free_followup, grant_free_followup.
    # No new table (it hangs a column off chat_sessions), so nothing to curate; and no
    # new policy, because chat_sessions is already service-role-only.
    # Refreshed 2026-09-08 after re-dumping a snapshot that was three migrations stale.
    # Every delta is accounted for — the snapshot diff itself contained ONLY
    # corporate_action_cache, so the rest was drift that predated this change:
    #   +1 table / +1 policy / +1 rls / +1 public -> market_close_snapshot (157), applied
    #                                                before the previous dump but captured
    #                                                in it without EXPECTED being moved
    #   +1 table / +1 policy / +1 rls / +1 public -> corporate_action_cache (159), verified
    #                                                live in Supabase (12 rows) on 2026-09-08
    #   +1 function                               -> account_auth_methods (156)
    # `secdef` did not move: 156's function is the one addition and it is not SECURITY
    # DEFINER-counted here.
    # Refreshed 2026-09-11 after re-dumping for 161/162. Every delta is accounted for:
    #   +1 table / +1 policy / +1 rls / +1 public -> chat_starters (161)
    #   +1 table / +1 policy / +1 rls / +1 public -> chat_starter_answers (162)
    # No new function, FK, enum or view. Migrations 163-168 are written but NOT yet applied;
    # when they are, expect: policies -3 (163) -43 (164) -20 (165), tables -8 / public -8 /
    # rls -8 / policies -(their remaining service policies) (168), functions -1 (168 drops
    # cleanup_expired_news_articles). Move these numbers in the same change as the re-dump.
    # Refreshed 2026-09-11 (evening) after applying 163-168 and re-dumping WITH grants:
    #   -8 tables / -8 public / -8 rls  -> 168 dropped portfolio_holdings, user_lesson_progress,
    #                                      user_study_schedules, user_bookmarks, asset_snapshots,
    #                                      etf_detail_cache, index_detail_cache, news_articles
    #   -5 fk                           -> the users/lessons FKs those tables carried
    #   -1 function                     -> cleanup_expired_news_articles (168)
    #   policies 199 -> 109             -> 163 (-3 users_*_own, -1 credits_select_own),
    #                                      164 (-43 public-read / *_select_all, +2 service),
    #                                      165 (-24 per-user), 168 (-22 on the dropped tables)
    # The dump now carries GRANT/REVOKE (576 statements); the parser ignores them.
    # Refreshed 2026-09-18 after applying 170 + 171 and re-dumping. Every delta accounted for:
    #   +4 tables / +4 public / +4 rls / +4 policies / +3 fk -> 170: marketing_runs,
    #                          marketing_assets, marketing_posts, podcast_episodes (each with
    #                          one service_role policy; assets/posts/episodes carry a FK)
    #   +4 tables (non-public) -> Supabase platform upgrade in the same window (realtime /
    #                          storage internals; not ours, not curated)
    #   -1 function            -> 171 dropped add_credit_transaction (the dead ledger door)
    # Refreshed 2026-09-27 after applying 173-181 and re-dumping. Every delta accounted for:
    #   +14 tables / +14 public / +14 rls -> marketing_scripts, marketing_link_hits (173);
    #                          theme_rotation_runs, theme_rotation_decisions,
    #                          theme_relevance_cache, theme_daily_insights (174);
    #                          trillion_club_companies, _stakes, _filings (175);
    #                          dcf_fair_value_cache, dcf_fair_value_history (178);
    #                          search_pick_daily (179); news_sentiment_log (180);
    #                          news_sentiment_backfill (181)
    #   +13 policies           -> one service_role policy on each of the 14, minus
    #                          trending_themes_select_all (174 revoked the public read)
    #   +3 fk                  -> marketing_scripts.run_id, theme_rotation_decisions.run_id,
    #                          trillion_club_stakes.company_slug
    #   +11 functions          -> increment_marketing_link_hits (173), publish_theme_rotation
    #                          (174), get_search_trending / get_most_added_tickers /
    #                          increment_search_pick (179), news_sentiment_daily (180),
    #                          claim / renew / finish / enqueue / discover_sentiment_backfill (181)
    # Refreshed 2026-10-13 after applying 191-196 and re-dumping. Every delta accounted for:
    #   +1 table / +1 public / +1 rls / +1 policy -> subscription_credit_periods (196), with its
    #                          one service_role policy
    #   +2 fk                  -> subscription_credit_periods.user_id, user_credits.paid_period_id
    #                          (196)
    #   functions / secdef unchanged: 194 and 196 REPLACED ensure_credit_period (196 last, which
    #   keeps 194's monthly_expired row), 196 replaced grant_tier_upgrade / revoke_tier_credits,
    #   191 replaced news_sentiment_daily. 195 only adds research_reports.refund_outcome and an
    #   index. The Supabase platform narrowed anon/authenticated on storage.* from ALL to
    #   SELECT/INSERT/UPDATE/DELETE in the same window (grants are not counted here).
    # Refreshed 2026-10-22 after the owner applied 203 and re-dumping (the snapshot was 197-202
    # stale). Every delta accounted for:
    #   +2 tables / +2 public / +2 rls / +2 policies -> subscription_transactions (198) and
    #                          sec_concept_cache (202), each with one service_role policy
    #   +2 fk                  -> subscription_transactions.user_id and
    #                          subscription_credit_periods.carried_from_period_id (198)
    #   +6 functions           -> record_subscription_transaction, subscriptions_keep_max_period_end,
    #                          reinstate_paid_carry, revoke_paid_period (198); grant_feedback_reward
    #                          (199); purge_ownerless_subscription_transactions (201 — applied to
    #                          Supabase, its file is on origin/main)
    #   203 adds only columns (industry_dossier.cagr_start_year, .concentration_basis): no
    #   counted delta.
    # Refreshed 2026-10-23 after the owner applied 204 and re-dumping. The snapshot diff held
    # ONLY 204's objects (no drift). Every delta accounted for:
    #   +2 tables / +2 public / +2 rls -> learn_weekly_pieces, learn_narration_jobs
    #   +1 fk                          -> learn_narration_jobs.piece_id → learn_weekly_pieces
    #   +1 policies (net)              -> +2 new service_role policies, −1 for the dropped
    #                                     money_moves_select_all (money_moves_service_all was
    #                                     recreated as TO service_role: no count change)
    #   functions / enums / views unchanged (204 adds none).
    # Refreshed 2026-10-29 after the owner applied 205 and re-dumping. Every delta accounted for:
    #   +1 tables / +1 public / +1 rls / +1 policies -> trillion_club_stake_findings, with one
    #                          service_role policy
    #   +2 fk                  -> trillion_club_stake_findings.company_slug → trillion_club_companies
    #                          and .stake_id → trillion_club_stakes
    #   205's five new trillion_club_stakes columns and their CHECKs are no counted delta. The
    #   Supabase platform added storage.enforce_versioning_status_transition (with its trigger on
    #   storage.buckets) and dropped buckets_versioning_dark_check in the same window: storage.*,
    #   not counted here.
    # Refreshed 2026-11-05 for migration 207 (catalog narration jobs): no new public table.
    #   +2 tables -> storage.bucket_lifecycle_states + storage.lifecycle_abandoned_artifacts, both added
    #                by the Supabase platform (public/fk/policies/rls/functions unchanged).
    # Refreshed 2026-11-05 after the owner applied 208 and re-dumping. The snapshot diff held ONLY
    # 208's objects (no drift). Every delta accounted for:
    #   -2 tables / -2 public / -2 rls / -2 policies -> daily_briefings, market_insights, each with
    #                          one service_role policy (fk/functions/enums/views unchanged).
    # Refreshed 2026-11-13 after the owner applied 209 and re-dumping. Every delta accounted for:
    #   +1 tables / +1 public / +1 rls / +1 policies -> earnings_filing_cache, with one
    #                          service_role policy (no fk, function, enum or view).
    #   The Supabase platform changed realtime.* (filters_hash, two realtime indexes) and the
    #   storage lifecycle grants in the same window: not counted here.
    # Refreshed 2026-11-27 after the owner applied 211-214 and re-dumping. The snapshot diff held
    # ONLY their objects (pg_dump also moved analytics_events' sequence; no drift). Every delta
    # accounted for:
    #   +4 tables / +4 public / +4 rls / +4 policies -> deleted_account_fingerprints (211),
    #                          apple_sign_in_grants (213), auth_refresh_families and
    #                          auth_refresh_tokens (214), each with one service_role policy
    #   +4 fk                  -> apple_sign_in_grants.user_id, auth_refresh_families.user_id,
    #                          auth_refresh_tokens.user_id (each → users) and
    #                          auth_refresh_tokens.family_id → auth_refresh_families (214)
    #   +13 functions          -> canonical_account_email, _account_fingerprint,
    #                          _account_fingerprints, record_deleted_account,
    #                          withhold_returning_welcome_credits (211); sync_public_user_email
    #                          (212); _lock_refresh_sessions, _prune_refresh_sessions,
    #                          start_refresh_family, rotate_refresh_token, revoke_refresh_family,
    #                          revoke_all_refresh_sessions, account_has_identity (214)
    #   211's and 212's triggers sit on auth.users; 214's users.sessions_revoked_at is a column:
    #   no counted delta.
    # Refreshed 2026-11-27 (later) after the owner applied 215 and 216 and the snapshot was
    # re-dumped. Every delta is accounted for:
    #   +1 table / +1 public / +1 rls / +1 policy -> widget_holdings_grants (216), one
    #                          service_role policy
    #   +2 fk                  -> widget_holdings_grants.user_id → users (216);
    #                          marketing_runs.replaces_run_id → marketing_runs (215)
    #   +11 functions          -> widget_holdings_grant_is_live, mint_widget_holdings_grant,
    #                          check_widget_holdings_grant, revoke_widget_holdings_grant,
    #                          note_widget_holdings_head, widget_push_register,
    #                          widget_push_targets, widget_push_settle,
    #                          _revoke_widget_grants_for_session (216);
    #                          marketing_request_replacement, marketing_restore_replaced (215)
    #   216's trigger sits on auth_refresh_families, and 215's marketing_runs changes are
    #   columns plus a UNIQUE key: no counted delta.
    # Refreshed 2026-12-08 after the owner applied 218 and the snapshot was re-dumped:
    #   +1 table / +1 public / +1 rls / +1 policy / +1 fk -> terms_acceptances (218), one
    #                          service_role policy, user_id → users ON DELETE CASCADE.
    #   The same dump caught up earnings_filing_cache's guidance columns and a function
    #   body edit: no counted delta.
    # Refreshed 2026-12-18 after the owner applied 219 and 220 and the snapshot was re-dumped:
    #   +3 tables / +3 public / +3 rls / +3 policies -> portfolio_digest_cache and
    #                          portfolio_digest_attempts (219), portfolio_digest_schedule (220),
    #                          one service_role policy each
    #   +4 fk                  -> portfolio_digest_attempts.user_id → users; portfolio_digest_cache
    #                          user_id → users and portfolio_id → portfolios (219);
    #                          portfolio_digest_schedule.user_id → users (220)
    #   +1 function            -> claim_portfolio_digest_attempt (219)
    #   The Supabase platform rewrote some storage.* / realtime.* function bodies in the same
    #   window: no counted delta.
    # Refreshed 2026-12-18 (evening) after the owner applied 221. The diff held ONLY its table:
    #   +1 table / +1 public / +1 rls / +1 policy / +1 fk -> portfolio_amount_basis, one
    #                          service_role policy, portfolio_id → portfolios ON DELETE CASCADE.
    # Refreshed 2026-12-22 after the owner applied 224 and 225 and re-dumped (222 and 223 were
    # applied earlier but not yet in a dump). Every delta accounted for:
    #   +3 tables / +3 public / +3 rls / +3 policies -> marketing_studio_items and
    #                          marketing_studio_state (222), competitor_map_cache (223), one
    #                          service_role policy each
    #   +1 fk                  -> marketing_studio_items.run_id → marketing_runs ON DELETE RESTRICT
    #                          (222)
    #   +1 function            -> add_sandbox_pack_credits (224)
    #   222 also widened marketing_runs_lane_valid (studio_a, studio_b) and reworded the lane
    #   comment; 225 adds only subscriptions.transaction_reason: no counted delta.
    # Refreshed 2026-12-26 after the owner applied 226. The diff held ONLY its table:
    #   +1 table / +1 public / +1 rls / +1 policy -> share_class_cache, one service_role policy.
    "tables": 171,
    "public": 130,
    "fk": 49,
    "policies": 137,
    "rls": 130,
    "functions": 84,
    "enums": 14,
    "views": 1,
}


def build(source: Path, *, allow_uncurated: bool, date: str | None) -> tuple[str, dict, list[str]]:
    sql = source.read_text(encoding="utf-8")
    schema = parse_dump(sql)

    table_names = {t.name for t in schema.tables.values() if t.schema == "public"}
    usage = data.scan_code(
        [BACKEND / "app", BACKEND / "scripts"], REPO, table_names
    )

    if date is None:
        # The snapshot's own mtime, not "now" — the page describes the dump, and
        # keying off the clock would make the output non-deterministic.
        #
        # LOCAL time, not UTC: an evening dump on this machine is 6-7 hours
        # behind UTC, so utcfromtimestamp() printed TOMORROW's date for a file
        # the user had just created today. It also emits a DeprecationWarning
        # on 3.12+.
        date = dt.datetime.fromtimestamp(source.stat().st_mtime).strftime("%Y-%m-%d")

    rel_source = source.relative_to(REPO).as_posix() if source.is_relative_to(REPO) else str(source)
    payload, uncurated = data.build_payload(
        schema, usage, generated=date, source=rel_source, allow_uncurated=allow_uncurated
    )
    if uncurated:
        return "", payload, uncurated

    hard, soft = data.build_edges(schema)
    payload["svg"] = svgmod.build_svg(payload["tables"], hard, soft)

    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    # Never let payload text terminate the <script> element or open a comment.
    blob = blob.replace("</", "<\\/").replace("<!--", "<\\!--")

    counts = payload["meta"]["counts"]
    subtitle = (
        f"{counts['tables']} tables · {counts['public']} in public · "
        f"Supabase Postgres {schema.pg_version}"
    )
    body = (
        tpl.BODY.replace("{{SUBTITLE}}", subtitle)
        .replace("{{SOURCE}}", rel_source)
        .replace("{{PGV}}", schema.pg_version)
        .replace("{{DUMPV}}", schema.dump_version)
        .replace("{{DATE}}", f"snapshot dated {date}")
    )
    html = tpl.page(tpl.CSS, body, tpl.JS, blob, TITLE, MAINTENANCE)
    return html, payload, []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build the Caydex Database Atlas.")
    ap.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--allow-uncurated", action="store_true",
                    help="emit anyway when a table has no curation entry")
    ap.add_argument("--check", action="store_true",
                    help="parse and assert the expected structural counts; write nothing")
    ap.add_argument("--date", default=None, help="override the snapshot date (tests)")
    args = ap.parse_args(argv)

    if not args.source.exists():
        print(f"ERROR: no such dump: {args.source}", file=sys.stderr)
        return 2

    html, payload, uncurated = build(
        args.source, allow_uncurated=args.allow_uncurated or args.check, date=args.date
    )

    if uncurated:
        print(
            "ERROR: these tables are in the dump but have no entry in "
            "backend/scripts/schema_curation.py:\n",
            file=sys.stderr,
        )
        for q in uncurated:
            print(f"    {q}", file=sys.stderr)
        print(
            "\nAdd them (domain + purpose + key columns) in the same change as the "
            "migration, or re-run with --allow-uncurated.",
            file=sys.stderr,
        )
        return 1

    counts = payload["meta"]["counts"]
    if args.check:
        drift = {k: (v, counts.get(k)) for k, v in EXPECTED.items() if counts.get(k) != v}
        for k, v in sorted(counts.items()):
            flag = "  <-- moved" if k in drift else ""
            print(f"  {k:>12}: {v}{flag}")
        if drift:
            print("\nStructural counts moved since EXPECTED was last set:", file=sys.stderr)
            for k, (want, got) in sorted(drift.items()):
                print(f"    {k}: expected {want}, got {got}", file=sys.stderr)
            print(
                "\nIf the schema really changed, update EXPECTED in this file in the same "
                "change as the migration.",
                file=sys.stderr,
            )
            return 2
        print("\nOK — all expected structural counts hold.")
        return 0

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(html, encoding="utf-8")
    print(
        f"wrote {args.out.relative_to(REPO) if args.out.is_relative_to(REPO) else args.out} "
        f"({len(html) / 1024:.0f} KB) — {counts['tables']} tables, {counts['fk']} FKs, "
        f"{counts['soft']} unenforced joins"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
