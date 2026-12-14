#!/usr/bin/env python3
"""Show the weekly summary's Snapshot "from → to" on ONE account, by saving a TEST last week.

Owner 2026-12-12: "i want you to have a script that save from the last week. then, we can compare
and show out now to see. just for last week on this. just for my account here." He chose "Test
changes, then remove" and "Script writes it".

Why a TEST last week: no past Snapshot ratings are stored anywhere (`snapshot_cache` keeps one
current row per stock and rating), so a last week rebuilt from real data equals this week and every
point would read "No change". So this script:

  1. reads the portfolio's five Snapshot points now (the Snapshots card's own read) and stops unless
     all five are rated and every rating was read. On two points it sets holdings' ratings ONE step
     away FOR LAST WEEK (`--up-axis` lower, so it reads Up now; `--down-axis` higher, so it reads
     Down now), recomputed by the server's own pure `_radar_axes`; the other three stay as read.
  2. builds LAST week's summary with the real code (`_generate_claimed`, clock 7 days back: last
     week's real moves and news) reading those test points.
  3. builds THIS week's summary with the real code, comparing against that last week.
  4. only when both are built, last week keeps all five points, this week reads exactly the two
     chosen points Up and Down and the rest No change, and this week is not partial: saves last
     week (marked `facts.demo.kind = "test_last_week"`), then this week (marked
     `"compared_with_test_last_week"`), then checks that the server's own "your last summary" read
     now finds the test week. A summary already saved for this week is kept inside BOTH marks
     (`replaced_row`; None = there was none) so --cleanup can put it back.

Nothing is written by the builds themselves. It never claims, voids or counts an attempt (the weekly
limit is untouched), never overwrites a real last-week summary, refuses to run while test rows of
an earlier run are still saved, and never reaches another account: the portfolio must belong to
--user-id, and every write and delete names both ids.

Modes (default --dry-run):
  --dry-run          build and check both summaries and print them. No summary row and no attempt is
                     written (the Insights and Snapshot reads may still fill this account's holding
                     details and the shared rating caches, as opening the Insights tab does).
  --write --yes      the steps above.
  --cleanup --yes    put back what was there: each test row is deleted, and this week's summary is
                     put back as it was (or removed, if there was none). A summary the app made
                     while the test week was saved is put back the same way at that key; one under
                     other holdings is reported, never deleted. No build, no model call.

Cost of one build: the summary's own reads (weekly closes, at most 5 FMP news pages, the Updates
cards) and 1-3 model calls (the answer, at most one re-ask, the grounding judge). --dry-run and
--write build twice; --cleanup never builds. The app's
server keeps a summary it has shown for up to 5 minutes, so the app may show the previous one for
up to 5 minutes after --write or --cleanup.

Usage (from backend/):
  ./venv/bin/python scripts/portfolio_digest_demo_last_week.py --user-id U --portfolio-id P
  ./venv/bin/python scripts/portfolio_digest_demo_last_week.py --user-id U --portfolio-id P --write --yes
  ./venv/bin/python scripts/portfolio_digest_demo_last_week.py --user-id U --portfolio-id P --cleanup --yes
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import logging
import sys
import time
import uuid
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from unittest import mock

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from app.log_redaction import SecretRedactingFilter  # noqa: E402

logger = logging.getLogger("portfolio_digest_demo")

DEMO_KEY = "demo"
KIND_LAST = "test_last_week"
KIND_THIS = "compared_with_test_last_week"
DEMO_KINDS = (KIND_LAST, KIND_THIS)
SCRIPT_NAME = "scripts/portfolio_digest_demo_last_week.py"
AXIS_KEYS = ("profitability", "growth", "price", "health", "ownership")
# A test rating is at most ONE step from the real one (what the owner was told: "set one step
# different"); a point that needs more refuses, and another point is chosen.
MAX_STEPS = 1
# The columns of a saved summary that --cleanup puts back (the key columns come from the row).
STASH_FIELDS = ("digest_version", "digest", "facts", "model", "computed_at", "expires_at")
ROW_COLUMNS = "id,week_label,holdings_hash," + ",".join(STASH_FIELDS)
CLEANUP_HINT = ("A TEST last week may be saved for this account: run the same command with "
                "--cleanup --yes to remove it.")
MEMORY_NOTE = ("The app's server keeps a summary it has shown for up to 5 minutes: reopen the "
               "Tracking tab after that.")


class DemoError(RuntimeError):
    """A step that cannot go on: the message says why; nothing after it runs."""


# ── Logging: the summary's own lines only, every secret scrubbed ──────────────────────────


class _OnlyDigestInfo(logging.Filter):
    """INFO from the digest and this script; WARNING and above from everything."""

    def filter(self, record: logging.LogRecord) -> bool:
        return (record.levelno >= logging.WARNING
                or record.name.startswith("app.services.portfolio_digest")
                or record.name == logger.name)


def _configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for handler in logging.getLogger().handlers:
        handler.addFilter(SecretRedactingFilter())
        handler.addFilter(_OnlyDigestInfo())
    for noisy in ("httpx", "httpcore", "urllib3", "google", "google_genai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# ── The test ratings ──────────────────────────────────────────────────────────────────────


def check_quality(quality: Any, unread: Set[Tuple[str, str]]) -> None:
    """Stop unless every one of the five points was read in full just now: a rating not read
    makes that point "Not known yet" in both weeks, and the demo would show no change at all."""
    axes = list(getattr(quality, "axes", None) or [])
    if not axes:
        raise DemoError("the Snapshot points could not be read — run again in a minute")
    if unread:
        names = ", ".join(sorted(f"{t} ({k})" for k, t in unread))
        raise DemoError(f"{len(unread)} Snapshot rating(s) not read just now: {names} — "
                        "run again in a minute")
    loading = [a.key for a in axes if a.pending]
    if loading:
        raise DemoError(f"still loading: {', '.join(loading)} — run again in a minute")
    unrated = [a.key for a in axes if not 1 <= a.level <= 5]
    if unrated or {a.key for a in axes} != set(AXIS_KEYS):
        raise DemoError("the demo needs all five points rated; not rated now: "
                        + (", ".join(unrated) or "a point is missing"))


def shift_quality(quality: Any, up_axis: str, down_axis: str) -> Tuple[Any, List[Dict[str, Any]]]:
    """(the radar answer with LAST week's test ratings, what was changed). Pure.

    `up_axis`: some holdings rated lower last week, until that point's level is one lower (it
    then reads Up this week). `down_axis`: higher last week, one level higher (reads Down). The
    largest holdings move first, each at most MAX_STEPS step from its real rating; a rating stays
    1-5, a pending or unrated holding is never touched. Only the two shifted points are recomputed (by the server's own
    `_radar_axes`); the other three are returned exactly as read."""
    from app.services import portfolio_insights_service as ins

    if up_axis == down_axis:
        raise DemoError("--up-axis and --down-axis must be different points")
    axes = list(getattr(quality, "axes", None) or [])
    by_key = {a.key: a for a in axes}
    for key in (up_axis, down_axis):
        if key not in by_key:
            raise DemoError(f"the Snapshot answer has no {key!r} point")
        if by_key[key].pending:
            raise DemoError(f"the {key!r} point is still loading — run again in a minute")
    holdings = [(h.ticker, h.weight_pct / 100.0) for h in axes[0].holdings]
    ratings: Dict[Tuple[str, str], int] = {}
    for a in axes:
        for h in a.holdings:
            ratings[(a.key, h.ticker)] = ins._QUALITY_PENDING if h.pending else h.rating

    def level_of(key: str) -> int:
        recomputed, _ = ins._radar_axes(holdings, ratings)
        return next(a.level for a in recomputed if a.key == key)

    changed: List[Dict[str, Any]] = []
    for key, step in ((up_axis, -1), (down_axis, +1)):
        now_level = by_key[key].level
        target = now_level + step
        if now_level == 0 or not 1 <= target <= 5:
            raise DemoError(
                f"the {key!r} point is {now_level or 'not rated'} now, so it cannot read "
                f"{'Up' if step < 0 else 'Down'}; choose another with --up-axis / --down-axis"
            )
        rated = [t for t, w in sorted(holdings, key=lambda tw: -tw[1])
                 if 1 <= ratings[(key, t)] <= 5]
        original = {t: ratings[(key, t)] for t in rated}
        reached = False
        for _ in range(MAX_STEPS):
            for t in rated:
                moved = ratings[(key, t)] + step
                if not 1 <= moved <= 5:
                    continue
                ratings[(key, t)] = moved
                if level_of(key) == target:
                    reached = True
                    break
            if reached:
                break
        if not reached:
            raise DemoError(f"the {key!r} point cannot move one level with one-step test ratings; "
                            "choose another with --up-axis / --down-axis")
        changed.extend(
            {"axis": key, "ticker": t, "this_week": original[t], "last_week": ratings[(key, t)]}
            for t in rated if ratings[(key, t)] != original[t]
        )

    recomputed, _ = ins._radar_axes(holdings, ratings)
    fresh = {a.key: a for a in recomputed}
    new_axes = [fresh[a.key] if a.key in (up_axis, down_axis) else a for a in axes]
    return quality.model_copy(update={"axes": new_axes}), changed


# ── Checks on what a build produced (pure) ────────────────────────────────────────────────


def points_problem(row: Dict[str, Any]) -> Optional[str]:
    """Why a last-week row cannot be the comparison (None = it can): it must keep all five
    points, each with a full rating."""
    facts = row.get("facts")
    stored = facts.get("snapshots") if isinstance(facts, dict) else None
    axes = stored.get("axes") if isinstance(stored, dict) else None
    if not isinstance(axes, list):
        return "it kept no Snapshot points (their read failed)"
    keys = {a.get("key") for a in axes if isinstance(a, dict) and a.get("complete") is True}
    missing = [k for k in AXIS_KEYS if k not in keys]
    return f"these points were not fully rated: {', '.join(missing)}" if missing else None


def comparison_problems(response: Any, up_axis: str, down_axis: str) -> List[str]:
    """Empty when this week's Snapshot rows read exactly: the up-axis Up, the down-axis Down, the
    other three No change."""
    from app.services import portfolio_digest_facts as f

    digest = getattr(response, "digest", None)
    section = next((s for s in (digest.sections if digest else []) if s.key == "snapshots"), None)
    if section is None:
        return ["the summary has no Snapshot section"]
    by_label = {r.label: r for r in section.rows}
    out: List[str] = []
    for key in AXIS_KEYS:
        want = f.TREND_UP if key == up_axis else f.TREND_DOWN if key == down_axis else f.TREND_SAME
        row = by_label.get(f.SNAPSHOT_LABELS[key])
        got = getattr(row, "trend", None)
        if got != want:
            shown = f"{row.value} {row.detail or ''}".strip() if row else "no row"
            out.append(f"{f.SNAPSHOT_LABELS[key]}: expected {want}, shows {shown!r}")
    return out


def with_mark(row: Dict[str, Any], mark: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(row)
    out["facts"] = {**(out.get("facts") or {}), DEMO_KEY: copy.deepcopy(mark)}
    return out


def demo_mark(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    facts = row.get("facts")
    mark = facts.get(DEMO_KEY) if isinstance(facts, dict) else None
    return mark if isinstance(mark, dict) and mark.get("kind") in DEMO_KINDS else None


def demo_kind(row: Dict[str, Any]) -> Optional[str]:
    mark = demo_mark(row)
    return mark["kind"] if mark else None


def stash_of(existing: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """What the test rows keep for --cleanup to put back: the real summary this week's test row
    replaces; None when there was none. Never a test row (run() refuses while one is saved)."""
    if existing is None:
        return None
    if demo_mark(existing) is not None:
        raise DemoError("a test row cannot be kept as the real summary")
    return {k: copy.deepcopy(existing.get(k)) for k in STASH_FIELDS}


def valid_stash(stash: Any) -> bool:
    return (isinstance(stash, dict) and all(k in stash for k in STASH_FIELDS)
            and isinstance(stash.get("digest"), dict) and isinstance(stash.get("facts"), dict)
            and all(isinstance(stash.get(k), str) for k in ("digest_version", "computed_at",
                                                          "expires_at")))


def _when(value: Any) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def is_partial(row: Dict[str, Any]) -> bool:
    return _when(row["expires_at"]) - _when(row["computed_at"]) < timedelta(days=1)


# ── One build through the real code (it never writes) ─────────────────────────────────────


class Build:
    """One summary built by `_generate_claimed`; `rows` = the cache row(s) it would have saved,
    caught and NOT written (the caller checks and writes)."""

    def __init__(self) -> None:
        self.response: Any = None
        self.rows: List[Dict[str, Any]] = []


async def build(svc: Any, user_id: str, portfolio_id: str, week: Any, now: datetime,
                hhash: str, *, real_today: Any, quality_answer: Any,
                baseline_rows: Optional[Sequence[Dict[str, Any]]] = None) -> Build:
    """`quality_answer` = the Snapshot answer this build reads (already read and checked);
    `baseline_rows` replaces the database read of earlier summaries (the dry run's last week)."""
    out = Build()
    original_coins = svc._fetch_coingecko_rows
    pending: List[Tuple[Any, str]] = []

    async def catch_row(row: Dict[str, Any]) -> None:
        out.rows.append(copy.deepcopy(row))

    def spawn(coro: Any, what: str) -> None:
        pending.append((coro, what))

    async def quality(user: str, portfolio: str, unread: Any) -> Any:
        return quality_answer

    async def coins(symbol: str, start: Any, end: Any, today: Any) -> Any:
        # The CoinGecko read counts its days back from `today`: last week's build must count from
        # the REAL today, or the window misses last week's opening close.
        return await original_coins(symbol, start, end, real_today)

    async def earlier_rows(user: str, portfolio: str, before_label: str) -> List[Dict[str, Any]]:
        return [dict(r) for r in (baseline_rows or ()) if r["week_label"] < before_label]

    deadline = time.monotonic() + float(svc.settings.PORTFOLIO_DIGEST_DEADLINE_SECONDS)
    key = (user_id, portfolio_id, week.label, hhash)
    ctx = f"portfolio={portfolio_id} week={week.label} DEMO"
    with ExitStack() as stack:
        stack.enter_context(mock.patch.object(svc, "_write_cache_row", catch_row))
        stack.enter_context(mock.patch.object(svc, "_spawn_background", spawn))
        stack.enter_context(mock.patch.object(svc, "_read_quality", quality))
        stack.enter_context(mock.patch.object(svc, "_fetch_coingecko_rows", coins))
        if baseline_rows is not None:
            stack.enter_context(mock.patch.object(svc, "_read_baseline_rows", earlier_rows))
        try:
            out.response = await svc.PortfolioDigestService()._generate_claimed(
                key, user_id, portfolio_id, week, now, hhash, deadline, ctx, svc._Progress(),
            )
            for coro, what in pending:
                if what.startswith("cache write"):
                    await coro      # `_persist_safely` -> `catch_row`: nothing leaves the process
                else:
                    coro.close()
        finally:
            for coro, _ in pending:
                coro.close()        # a no-op on one already awaited; never left un-awaited
    return out


# ── Database reads, writes and deletes (both ids on every one) ────────────────────────────


async def owns(svc: Any, user_id: str, portfolio_id: str) -> bool:
    sb = svc.get_supabase()
    res = await svc.sb_exec(sb.table("portfolios").select("id").eq("id", portfolio_id)
                            .eq("user_id", user_id).limit(1))
    return bool(res.data)


async def current_holdings(svc: Any, portfolio_id: str) -> Tuple[int, str]:
    from app.services import portfolio_digest_facts as f

    entered = f.entered_rows(await svc._read_entered_source_rows(portfolio_id))
    return len(entered), f.holdings_hash(entered)


async def read_rows(svc: Any, user_id: str, portfolio_id: str) -> List[Dict[str, Any]]:
    sb = svc.get_supabase()
    res = await svc.sb_exec(
        sb.table(svc.CACHE_TABLE).select(ROW_COLUMNS)
        .eq("portfolio_id", portfolio_id).eq("user_id", user_id)
        .order("computed_at", desc=True).limit(50)
    )
    return [r for r in (res.data or []) if isinstance(r, dict)]


async def save_row(svc: Any, row: Dict[str, Any]) -> None:
    """The service's own upsert on (portfolio_id, week_label, holdings_hash); raises on failure."""
    await svc._write_cache_row(row)


async def delete_row(svc: Any, user_id: str, portfolio_id: str, row_id: Any) -> None:
    sb = svc.get_supabase()
    await svc.sb_exec(sb.table(svc.CACHE_TABLE).delete().eq("id", row_id)
                      .eq("user_id", user_id).eq("portfolio_id", portfolio_id))


def _identity(row: Optional[Dict[str, Any]]) -> Optional[Tuple[Any, Any]]:
    return None if row is None else (row.get("id"), row.get("computed_at"))


def find(rows: Sequence[Dict[str, Any]], week_label: str, hhash: str) -> Optional[Dict[str, Any]]:
    return next((r for r in rows
                 if r.get("week_label") == week_label and r.get("holdings_hash") == hhash), None)


async def read_back(svc: Any, user_id: str, portfolio_id: str, week_label: str, hhash: str,
                    kind: str) -> Dict[str, Any]:
    """The saved row, checked: this version and this demo mark."""
    row = find(await read_rows(svc, user_id, portfolio_id), week_label, hhash)
    if row is None:
        raise DemoError(f"the {week_label} row was not found after the write")
    if row.get("digest_version") not in svc._readable_versions():
        raise DemoError(f"the {week_label} row has version {row.get('digest_version')!r}, "
                        f"which the server does not serve now ({svc._readable_versions()!r})")
    if demo_kind(row) != kind:
        raise DemoError(f"the {week_label} row is marked {demo_kind(row)!r}, expected {kind!r}")
    return row


# ── Printing ──────────────────────────────────────────────────────────────────────────────


def show(title: str, response: Any, row: Optional[Dict[str, Any]] = None) -> None:
    print(f"\n==== {title} — status: {response.status}")
    if response.week is not None:
        print(f"     week {response.week.label}: {response.week.start_date} to "
              f"{response.week.end_date}")
    if row is not None and is_partial(row):
        print("     PARTIAL: a read failed, so the app keeps this summary 1 hour only")
    if response.digest is None:
        print(f"     no summary: {getattr(response, 'message', None) or '(no message)'}")
        return
    for s in response.digest.sections:
        print(f"\n  [{s.title}]" + (f"  — {s.ai_label}" if s.ai_label else "") + f"  ({s.status})")
        if s.text:
            print(f"    {s.text}")
        for r in s.rows:
            line = f"    {r.label:<22} {r.value or '':>20}"
            if r.detail:
                line += f"   {r.detail}"
            print(line)
        if s.note:
            print(f"    note: {s.note}")


def show_changed(changed: Sequence[Dict[str, Any]]) -> None:
    print("\n  TEST ratings used for last week (this week's are real):")
    for c in changed:
        print(f"    {c['axis']:<14} {c['ticker']:<8} last week {c['last_week']}  →  this week "
              f"{c['this_week']}")


# ── Modes ─────────────────────────────────────────────────────────────────────────────────


async def run(args: argparse.Namespace, svc: Any = None) -> int:
    from app.services import portfolio_digest_facts as facts_mod

    if svc is None:
        from app.services import portfolio_digest_service as svc
    user_id, portfolio_id = args.user_id, args.portfolio_id
    for name, value in (("--user-id", user_id), ("--portfolio-id", portfolio_id)):
        try:
            uuid.UUID(value)
        except ValueError:
            raise DemoError(f"{name} is not a UUID")
    if not await owns(svc, user_id, portfolio_id):
        raise DemoError("that portfolio does not belong to that user — nothing done")
    if args.cleanup:
        return await cleanup(svc, user_id, portfolio_id)

    now = svc._now()
    this_week = facts_mod.covered_week(now)
    then = now - timedelta(days=7)
    last_week = facts_mod.covered_week(then)
    if not (last_week.label < this_week.label
            and (this_week.monday - last_week.monday).days == 7):
        raise DemoError(f"week math looks wrong: {last_week.label} / {this_week.label}")
    count, hhash = await current_holdings(svc, portfolio_id)
    if count < facts_mod.MIN_HOLDINGS:
        raise DemoError(f"the portfolio has {count} holdings; a summary needs "
                        f"{facts_mod.MIN_HOLDINGS}")
    real_today = now.astimezone(facts_mod.ET).date()
    write = bool(args.write)
    print(f"mode={'write' if write else 'dry-run'} version={svc.DIGEST_VERSION} "
          f"last week={last_week.label} this week={this_week.label} holdings={count}")

    # 1. Read the five points once, check them, and set last week's test ratings: a refusal stops
    #    here, before any model call or write.
    unread: Set[Tuple[str, str]] = set()
    real_points = await svc._read_quality(user_id, portfolio_id, unread)
    check_quality(real_points, unread)
    last_points, changed = shift_quality(real_points, args.up_axis, args.down_axis)

    existing = await read_rows(svc, user_id, portfolio_id)
    leftover = [r for r in existing if demo_kind(r)]
    if leftover:
        raise DemoError(f"test rows from an earlier run are still saved "
                        f"({', '.join(str(r['id']) for r in leftover)}): run --cleanup --yes first")
    if find(existing, last_week.label, hhash) is not None:
        raise DemoError(f"a real {last_week.label} summary is saved for these holdings: the script "
                        "will not overwrite it — nothing done")
    stash = stash_of(find(existing, this_week.label, hhash))
    if stash is not None and not valid_stash(stash):
        raise DemoError(f"the {this_week.label} summary saved now could not be put back by "
                        "--cleanup (an unreadable row) — nothing done")
    kept = {"week_label": this_week.label, "holdings_hash": hhash, "replaced_row": stash}

    # 2. Last week: build and check (nothing saved yet).
    last = await build(svc, user_id, portfolio_id, last_week, then, hhash,
                       real_today=real_today, quality_answer=last_points)
    if last.response.status != svc.STATUS_READY or len(last.rows) != 1:
        show(f"LAST WEEK ({last_week.label})", last.response)
        raise DemoError(f"last week's summary was not built ({last.response.status}) — nothing "
                        "saved")
    last_row = with_mark(last.rows[0], {
        "kind": KIND_LAST, "script": SCRIPT_NAME, "written_at": None, "changed": changed,
        "note": "TEST: some last-week Snapshot ratings were set by the demo script",
        "this_week": kept,
    })
    problem = points_problem(last_row)
    if problem:
        raise DemoError(f"last week's summary cannot be the comparison: {problem} — nothing saved")
    show(f"LAST WEEK ({last_week.label}) — TEST ratings, real moves and news", last.response,
         last_row)
    show_changed(changed)

    # 3. This week: build against that last week and check (nothing saved yet).
    this = await build(
        svc, user_id, portfolio_id, this_week, now, hhash, real_today=real_today,
        quality_answer=real_points,
        baseline_rows=[{k: last_row[k] for k in ("week_label", "facts", "computed_at")}],
    )
    if this.response.status != svc.STATUS_READY or len(this.rows) != 1:
        show(f"THIS WEEK ({this_week.label})", this.response)
        raise DemoError(f"this week's summary was not built ({this.response.status}) — nothing "
                        "saved")
    problems = comparison_problems(this.response, args.up_axis, args.down_axis)
    show(f"THIS WEEK ({this_week.label}) — compared with the test last week", this.response,
         this.rows[0])
    if problems:
        raise DemoError("this week's summary does not show the expected change — nothing saved: "
                        + "; ".join(problems))
    if is_partial(this.rows[0]):
        raise DemoError("this week's summary is partial (a read failed just now), and the app would "
                        "drop it after 1 hour — nothing saved; run again in a few minutes")
    this_row = with_mark(this.rows[0], {
        "kind": KIND_THIS, "script": SCRIPT_NAME, "written_at": None,
        "note": "compared with the TEST last week (facts.demo of that row)",
        "replaced_row": stash,
    })
    if not write:
        print("\nDry run: no summary row and no weekly-limit attempt was written.")
        print("--write would " + ("keep the summary already saved for this week, to put back "
                                  "on --cleanup." if stash else
                                  "save this week's (no summary is saved for it now)."))
        return 0

    # 4. Just before saving, the week and this account's summary rows must still be what the
    #    builds were made for: never over a summary the app made meanwhile, never a past week.
    if facts_mod.covered_week(svc._now()).label != this_week.label:
        raise DemoError("the week changed while building — nothing saved; run again")
    again = await read_rows(svc, user_id, portfolio_id)
    if (any(demo_kind(r) for r in again) or find(again, last_week.label, hhash) is not None
            or _identity(find(again, this_week.label, hhash))
            != _identity(find(existing, this_week.label, hhash))):
        raise DemoError("this account's summaries changed while building (the app made one?) — "
                        "nothing saved; run again")
    stamp = svc._now().isoformat()     # "made during the test" = made after this moment
    for row in (last_row, this_row):
        row["facts"][DEMO_KEY]["written_at"] = stamp

    # 5. Save both, read each back, then check the server's own "your last summary" read.
    try:
        await save_row(svc, last_row)
        await read_back(svc, user_id, portfolio_id, last_week.label, hhash, KIND_LAST)
        await save_row(svc, this_row)
        await read_back(svc, user_id, portfolio_id, this_week.label, hhash, KIND_THIS)
        baseline, read_ok, _ = await svc._read_baseline(user_id, portfolio_id, this_week,
                                                        f"portfolio={portfolio_id} DEMO check")
        if not read_ok or baseline is None or baseline.week_label != last_week.label:
            raise DemoError("the server's own last-summary read does not find the test week "
                            f"(found {getattr(baseline, 'week_label', None)!r})")
        if facts_mod.covered_week(svc._now()).label != this_week.label:
            raise DemoError("the week changed while saving: the app now shows a newer week")
    except BaseException:
        print(f"\n{CLEANUP_HINT}", file=sys.stderr)    # from the first write attempt on
        raise
    print("\nSaved both. " + MEMORY_NOTE)
    print("When you have looked: the same command with --cleanup --yes puts back what was there.")
    return 0


def _kept_targets(marked: Sequence[Dict[str, Any]]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """(this week's label, holdings hash) -> {"stash": the real summary or None, "since": when the
    test rows were written, "holders": the ids of the test rows that carry it}, from either test
    row's mark (last week's also keeps it: the app's own Generate can overwrite this week's test
    row, never last week's)."""
    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for r in marked:
        mark = demo_mark(r) or {}
        if demo_kind(r) == KIND_LAST and isinstance(mark.get("this_week"), dict):
            tw = mark["this_week"]
            key = (tw.get("week_label"), tw.get("holdings_hash"))
            stash = tw.get("replaced_row")
        elif demo_kind(r) == KIND_THIS:
            key = (r.get("week_label"), r.get("holdings_hash"))
            stash = mark.get("replaced_row")
        else:
            continue
        if all(isinstance(k, str) for k in key):
            out.setdefault(key, {"stash": stash, "since": mark.get("written_at"), "holders": []})
            out[key]["holders"].append(r["id"])
    return out


def _made_after(row: Dict[str, Any], since: Any) -> bool:
    try:
        return _when(row["computed_at"]) > _when(since)
    except (KeyError, TypeError, ValueError):
        return True          # an unreadable time: treat it as made during the test


async def cleanup(svc: Any, user_id: str, portfolio_id: str) -> int:
    """Put back what was there. Never builds, never calls the model. Exit 1 when anything could
    not be put back or a summary made during the test is left for the owner to decide."""
    rows = await read_rows(svc, user_id, portfolio_id)
    marked = [r for r in rows if demo_kind(r)]
    if not marked:
        print("\nNo test rows for this account — nothing to clean.")
        return 0
    failed = 0
    handled: Set[Any] = set()
    kept_ids: Set[Any] = set()
    restored: List[Tuple[str, str]] = []
    targets = _kept_targets(marked)
    for (week_label, hhash), info in targets.items():
        stash, since = info["stash"], info["since"]
        row = find(rows, week_label, hhash)
        test_row = row is not None and demo_kind(row) == KIND_THIS
        made_during = row is not None and not test_row and demo_kind(row) is None \
            and _made_after(row, since)
        if row is not None and not (test_row or made_during):
            continue                                   # the real summary is already there
        if stash is not None and valid_stash(stash):
            await save_row(svc, {"user_id": user_id, "portfolio_id": portfolio_id,
                                 "week_label": week_label, "holdings_hash": hhash, **stash})
            restored.append((week_label, hhash))
            if row is not None:
                handled.add(row["id"])
            print(f"    put back the {week_label} summary made {stash['computed_at']}"
                  + (" (over one the app made during the test)" if made_during else ""))
            continue
        if stash is not None:
            # Never delete the only copy: the test rows that carry it stay, for a person to fix.
            failed += 1
            kept_ids.update(info["holders"])
            handled.update(info["holders"])
            print(f"    {week_label}: the summary to put back could not be read back — kept the "
                  f"test rows that carry it ({', '.join(map(str, info['holders']))})",
                  file=sys.stderr)
            continue
        if test_row:
            await delete_row(svc, user_id, portfolio_id, row["id"])
            handled.add(row["id"])
            print(f"    deleted id={row['id']} {week_label} ({KIND_THIS})"
                  + ("" if stash is not None else " — no summary was saved before the test"))
        elif made_during:
            failed += 1
            handled.add(row["id"])
            print(f"    id={row['id']} {week_label} was made by the app during the test and may "
                  "compare with the TEST week; left for you to decide", file=sys.stderr)

    for r in marked:
        if r["id"] not in handled:
            await delete_row(svc, user_id, portfolio_id, r["id"])
            print(f"    deleted id={r['id']} {r['week_label']} ({demo_kind(r)})")

    after = await read_rows(svc, user_id, portfolio_id)
    left = [r for r in after if demo_kind(r)]
    for week_label, hhash in restored:
        back = find(after, week_label, hhash)
        if back is None or demo_kind(back) is not None:
            failed += 1
            print(f"    {week_label}: the put-back summary is not there", file=sys.stderr)
    for (week_label, hhash), info in targets.items():
        for r in after:
            if (r.get("week_label") == week_label and r.get("holdings_hash") != hhash
                    and demo_kind(r) is None and _made_after(r, info["since"])):
                failed += 1
                print(f"    id={r['id']} {week_label} (other holdings) was made during the test "
                      "and may compare with the TEST week; left for you to decide",
                      file=sys.stderr)
    stray = [r["id"] for r in left if r["id"] not in kept_ids]
    if stray:
        raise DemoError(f"{len(stray)} test row(s) still there: {stray}")
    print("\n" + (f"Test rows kept on purpose: {sorted(kept_ids, key=str)}. " if kept_ids else
                  "No test rows left for this account. ") + MEMORY_NOTE)
    return 1 if failed else 0


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--user-id", required=True)
    p.add_argument("--portfolio-id", required=True)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="the default: write nothing")
    mode.add_argument("--write", action="store_true", help="save the test last week + this week")
    mode.add_argument("--cleanup", action="store_true", help="put back what was there")
    p.add_argument("--yes", action="store_true", help="required with --write and --cleanup")
    p.add_argument("--up-axis", choices=AXIS_KEYS, default="growth",
                   help="point rated LOWER last week, so it reads Up (default growth)")
    p.add_argument("--down-axis", choices=AXIS_KEYS, default="health",
                   help="point rated HIGHER last week, so it reads Down (default health)")
    args = p.parse_args(argv)
    if (args.write or args.cleanup) and not args.yes:
        p.error("--write and --cleanup change the database: add --yes")
    if args.yes and not (args.write or args.cleanup):
        p.error("--yes only goes with --write or --cleanup")
    if args.up_axis == args.down_axis:
        p.error("--up-axis and --down-axis must be different points")
    return args


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    _configure_logging()
    try:
        return asyncio.run(run(args))
    except DemoError as e:
        print(f"\nSTOPPED: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
