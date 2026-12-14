"""`scripts/portfolio_digest_demo_last_week.py` — the owner's one-account demo of the weekly
summary's "from → to" (2026-12-12: "Test changes, then remove", "Script writes it").

The script writes to the live summary table, so what it must never do is pinned here, offline:
the test ratings move exactly the two chosen points one level (and nothing else), the saved
points read back as a baseline that compares Up / Down / No change, a dry run never writes, the
patches never outlive a build, and the attempts ledger is never touched. Nothing here runs the
script or reaches a database.
"""

import ast
import asyncio
import copy
import io
import re
import sys
import tokenize
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import portfolio_digest_demo_last_week as demo  # noqa: E402

from app.schemas.tracking import PortfolioQualityResponse  # noqa: E402
from app.services import portfolio_digest_facts as f  # noqa: E402
from app.services import portfolio_insights_service as ins  # noqa: E402

KEYS = [k for k, _ in ins.RADAR_AXES]


def _quality(holdings, ratings):
    """A radar answer built by the server's own `_radar_axes` (holdings = (ticker, share))."""
    axes, rated = ins._radar_axes(holdings, ratings)
    return PortfolioQualityResponse(
        computed_at="2026-12-12T00:00:00Z", considered=len(holdings), scored=len(holdings),
        considered_value_pct=100.0, dimensions=[], axes=axes, radar_rated_value_pct=rated,
    )


# The owner's live shape (2026-12-12, read once): nine holdings entered by value, the two coins
# unrated, and each stock's real 1-5 rating per point.
_VALUES = [("INTC", 3800), ("ETHUSD", 3700), ("SOLUSD", 3500), ("ORCL", 1900), ("CRWV", 1200),
           ("CRM", 1000), ("JOBY", 1000), ("ACHR", 1000), ("PLUG", 205)]
_HOLD = [(t, v / sum(x for _, x in _VALUES)) for t, v in _VALUES]
_RATED = ["INTC", "ORCL", "CRWV", "CRM", "JOBY", "ACHR", "PLUG"]
_NOW = {"profitability": [1, 5, 1, 5, 1, 1, 1], "growth": [4, 4, 2, 4, 3, 3, 4],
        "price": [3, 4, 3, 5, 3, 3, 4], "health": [2, 2, 1, 2, 3, 4, 1],
        "ownership": [5, 3, 3, 3, 3, 4, 4]}


def _ratings(table=_NOW):
    return {(k, t): r for k, rs in table.items() for t, r in zip(_RATED, rs)}


def _levels(q):
    return {a.key: a.level for a in q.axes}


def test_the_two_chosen_points_move_one_level_and_nothing_else_moves():
    now = _quality(_HOLD, _ratings())
    last, changed = demo.shift_quality(now, "growth", "health")
    before, after = _levels(now), _levels(last)
    assert after["growth"] == before["growth"] - 1
    assert after["health"] == before["health"] + 1
    for key in ("profitability", "price", "ownership"):
        assert last.axes[KEYS.index(key)] == now.axes[KEYS.index(key)]   # exactly as read
    assert changed and {c["axis"] for c in changed} == {"growth", "health"}
    for c in changed:
        assert c["ticker"] in _RATED                       # never a coin or an unrated holding
        assert 1 <= c["last_week"] <= 5 and 1 <= c["this_week"] <= 5
        step = c["last_week"] - c["this_week"]
        assert step == (-1 if c["axis"] == "growth" else 1)     # ONE step, the right way
    # Live: INTC alone (the largest holding) moves, one step on each point.
    assert sorted((c["axis"], c["ticker"], c["last_week"]) for c in changed) == [
        ("growth", "INTC", 3), ("health", "INTC", 3)]
    assert now.axes[1].holdings[0].rating == 4               # the input is not mutated


def test_the_saved_test_points_compare_up_down_and_no_change():
    now = _quality(_HOLD, _ratings())
    last, _ = demo.shift_quality(now, "growth", "health")
    held = [t for t, _ in _HOLD]
    stored = f.stored_snapshot(f.read_snapshot(last, held))
    baseline = f.parse_stored(stored, "2026-W49")
    assert baseline is not None and set(baseline.axes) == set(KEYS)
    changes = {c.key: c.state for c in f.snapshot_changes(f.read_snapshot(now, held), baseline)}
    assert changes == {"growth": f.TREND_UP, "health": f.TREND_DOWN,
                       "profitability": f.TREND_SAME, "price": f.TREND_SAME,
                       "ownership": f.TREND_SAME}


@pytest.mark.parametrize("up, down", [("growth", "price"), ("price", "health"),
                                      ("health", "profitability"), ("ownership", "growth")])
def test_any_pair_of_points_reads_up_and_down(up, down):
    now = _quality(_HOLD, _ratings())
    last, _ = demo.shift_quality(now, up, down)
    held = [t for t, _ in _HOLD]
    baseline = f.parse_stored(f.stored_snapshot(f.read_snapshot(last, held)), "2026-W49")
    states = {c.key: c.state for c in f.snapshot_changes(f.read_snapshot(now, held), baseline)}
    assert states[up] == f.TREND_UP and states[down] == f.TREND_DOWN
    assert [k for k, s in states.items() if s == f.TREND_SAME] == [k for k in KEYS if k not in (up, down)]


def test_a_single_large_holding_moves_its_point_one_level():
    q = _quality([("AAPL", 0.9), ("BTCUSD", 0.1)],
                 {(k, "AAPL"): 3 for k in KEYS})
    last, changed = demo.shift_quality(q, "growth", "price")
    assert _levels(last)["growth"] == 2 and _levels(last)["price"] == 4
    assert {(c["axis"], c["last_week"]) for c in changed} == {("growth", 2), ("price", 4)}


def test_the_points_not_chosen_are_never_recomputed():
    # The answer carries weights to 1 dp only: recomputed from them, Insiders' exact 4.498
    # (level 4) would become 4.5 (level 5) and read "Down" this week though nothing changed.
    q = _quality([("A", 0.12549), ("B", 0.87451)],
                 {**{(k, t): 3 for k in ("profitability", "health") for t in "AB"},
                  ("ownership", "A"): 1, ("ownership", "B"): 5})
    assert _levels(q)["ownership"] == 4
    assert _levels(_quality([("A", 0.125), ("B", 0.875)],
                            {("ownership", "A"): 1, ("ownership", "B"): 5}))["ownership"] == 5
    last, _ = demo.shift_quality(q, "profitability", "health")
    assert last.axes[KEYS.index("ownership")] == q.axes[KEYS.index("ownership")]


def test_an_unrated_holding_is_never_given_a_rating():
    # The largest holding is a coin (no rating): only the rated stocks move.
    q = _quality([("BTCUSD", 0.5), ("AAPL", 0.3), ("MSFT", 0.2)],
                 {(k, t): 3 for k in KEYS for t in ("AAPL", "MSFT")})
    last, changed = demo.shift_quality(q, "growth", "health")
    assert {c["ticker"] for c in changed} <= {"AAPL", "MSFT"}
    for a in last.axes:
        assert next(h.rating for h in a.holdings if h.ticker == "BTCUSD") == 0


@pytest.mark.parametrize("up, down", [("profitability", "health"), ("growth", "ownership")])
def test_a_point_needing_more_than_one_step_per_rating_is_refused(up, down):
    # Live: Profitability is ORCL and CRM at 5 among 1s — one step each cannot move it a level.
    with pytest.raises(demo.DemoError, match="one-step test ratings"):
        demo.shift_quality(_quality(_HOLD, _ratings()), up, down)


@pytest.mark.parametrize("up, down, table, why", [
    ("profitability", "health", {k: [1] * 7 for k in KEYS}, "cannot read"),      # level 1: no Up
    ("profitability", "health", {k: [5] * 7 for k in KEYS}, "cannot read"),      # level 5: no Down
    ("growth", "growth", _NOW, "must be different"),
    ("health", "growth", {k: [1] * 7 for k in KEYS}, "cannot read"),
])
def test_an_impossible_shift_stops_with_a_reason(up, down, table, why):
    with pytest.raises(demo.DemoError, match=why):
        demo.shift_quality(_quality(_HOLD, _ratings(table)), up, down)


def test_a_point_still_loading_or_not_rated_is_refused():
    pending = _ratings()
    pending[("health", "INTC")] = ins._QUALITY_PENDING
    with pytest.raises(demo.DemoError, match="still loading"):
        demo.shift_quality(_quality(_HOLD, pending), "growth", "health")
    unrated = {k: v for k, v in _ratings().items() if k[0] != "growth"}
    with pytest.raises(demo.DemoError, match="not rated"):
        demo.shift_quality(_quality(_HOLD, unrated), "growth", "health")


# ── The flags ───────────────────────────────────────────────────────────────────────────


_IDS = ["--user-id", "u", "--portfolio-id", "p"]


@pytest.mark.parametrize("argv", [
    _IDS + ["--write"], _IDS + ["--cleanup"], _IDS + ["--yes"], _IDS + ["--dry-run", "--yes"],
    _IDS + ["--write", "--cleanup", "--yes"], _IDS + ["--wrte"], ["--write", "--yes"],
    _IDS + ["--up-axis", "momentum"], _IDS + ["--up-axis", "health"],
    _IDS + ["--up-axis", "price", "--down-axis", "price"],
])
def test_a_change_needs_its_mode_and_yes_and_unknown_flags_are_refused(argv):
    with pytest.raises(SystemExit):
        demo.parse_args(argv)


def test_the_default_is_the_dry_run():
    args = demo.parse_args(_IDS)
    assert not args.write and not args.cleanup and not args.yes
    assert (args.up_axis, args.down_axis) == ("growth", "health")


# ── The checks ──────────────────────────────────────────────────────────────────────────


_HELD = [t for t, _ in _HOLD]


def test_every_point_must_be_read_in_full_before_anything_runs():
    q = _quality(_HOLD, _ratings())
    demo.check_quality(q, set())
    with pytest.raises(demo.DemoError, match="not read just now: ORCL \\(growth\\)"):
        demo.check_quality(q, {("growth", "ORCL")})
    loading = _ratings()
    loading[("price", "CRM")] = ins._QUALITY_PENDING
    with pytest.raises(demo.DemoError, match="still loading: price"):
        demo.check_quality(_quality(_HOLD, loading), set())
    with pytest.raises(demo.DemoError, match="could not be read"):
        demo.check_quality(None, set())


def test_a_last_week_row_must_keep_all_five_points_fully_rated():
    last, _ = demo.shift_quality(_quality(_HOLD, _ratings()), "growth", "health")
    full = {"facts": {"snapshots": f.stored_snapshot(f.read_snapshot(last, _HELD))}}
    assert demo.points_problem(full) is None
    part = {"facts": {"snapshots": f.stored_snapshot(
        f.read_snapshot(last, _HELD, {("growth", "ORCL")}))}}
    assert "growth" in demo.points_problem(part)
    assert "kept no Snapshot points" in demo.points_problem({"facts": {"snapshots": None}})
    assert "kept no Snapshot points" in demo.points_problem({"facts": None})


def _response(now_q, last_q):
    """A this-week response whose Snapshot rows the real code renders."""
    baseline = f.parse_stored(f.stored_snapshot(f.read_snapshot(last_q, _HELD)), "2026-W49") \
        if last_q is not None else None
    rows = [f._snapshot_row(c) for c in f.snapshot_changes(f.read_snapshot(now_q, _HELD), baseline)]
    section = types.SimpleNamespace(key="snapshots", title="Snapshot ratings", status="ok",
                                    text="", rows=rows, note=None, ai_label=None)
    return types.SimpleNamespace(status="ready", week=None,
                                 digest=types.SimpleNamespace(sections=[section]))


def test_the_comparison_must_read_up_down_and_no_change_exactly():
    now = _quality(_HOLD, _ratings())
    last, _ = demo.shift_quality(now, "growth", "health")
    assert demo.comparison_problems(_response(now, last), "growth", "health") == []
    swapped = demo.comparison_problems(_response(now, last), "health", "growth")
    assert len(swapped) == 2 and all("expected" in p for p in swapped)
    first = demo.comparison_problems(_response(now, None), "growth", "health")
    assert len(first) == 5                                   # a first summary compares nothing
    none = types.SimpleNamespace(digest=types.SimpleNamespace(sections=[]))
    assert demo.comparison_problems(none, "growth", "price") == ["the summary has no Snapshot section"]


_REAL_W50 = {"id": 7, "user_id": "x", "portfolio_id": "y", "week_label": "2026-W50",
             "holdings_hash": "h", "digest_version": "p10.f7.r3", "digest": {"old": True},
             "facts": {"old": 1}, "model": "m0", "computed_at": "2026-12-13T01:23:00+00:00",
             "expires_at": "2027-01-17T01:23:00+00:00"}


def test_the_stash_keeps_the_real_summary_and_never_a_test_row():
    stash = demo.stash_of(_REAL_W50)
    assert stash == {k: _REAL_W50[k] for k in demo.STASH_FIELDS} and demo.valid_stash(stash)
    with pytest.raises(demo.DemoError):
        demo.stash_of(demo.with_mark(_REAL_W50, {"kind": demo.KIND_THIS, "replaced_row": stash}))
    assert demo.stash_of(None) is None
    assert not demo.valid_stash(None)
    assert not demo.valid_stash({**stash, "digest": None})
    assert not demo.valid_stash({k: v for k, v in stash.items() if k != "expires_at"})


def test_partial_reads_the_row_life():
    assert demo.is_partial({"computed_at": "2026-12-13T01:00:00.12345+00:00",
                            "expires_at": "2026-12-13T02:00:00Z"})
    assert not demo.is_partial(_REAL_W50)


# ── One build: never writes, patches undone ─────────────────────────────────────────────


def _fake_service(raise_in_build=False):
    calls = {"coins": [], "baseline": [], "quality": [], "closed": 0}

    async def write_cache_row(row):
        raise AssertionError("a build must never write")

    async def read_quality(user, portfolio, unread):
        raise AssertionError("a build must read the answer it is given")

    async def coins(symbol, start, end, today):
        calls["coins"].append(today)
        return []

    async def baseline_rows(user, portfolio, before):
        calls["baseline"].append("database")
        return []

    def spawn(coro, what):
        raise AssertionError("the real background spawner must never run in the script")

    svc = types.SimpleNamespace(
        settings=types.SimpleNamespace(PORTFOLIO_DIGEST_DEADLINE_SECONDS=30),
        _write_cache_row=write_cache_row, _read_quality=read_quality,
        _fetch_coingecko_rows=coins, _read_baseline_rows=baseline_rows,
        _spawn_background=spawn, _Progress=object,
    )

    class Service:
        async def _generate_claimed(self, key, user, portfolio, week, now, hhash, deadline, ctx,
                                    progress):
            calls["quality"].append(await svc._read_quality(user, portfolio, set()))
            await svc._fetch_coingecko_rows("ETHUSD", None, None, "fake-today")
            calls["baseline"].append(await svc._read_baseline_rows(user, portfolio, "2026-W50"))

            async def persist():
                await svc._write_cache_row({"week_label": week.label, "facts": {"x": 1},
                                            "computed_at": "t"})

            async def other():
                calls["closed"] -= 1   # never awaited: the script closes it

            svc._spawn_background(persist(), f"cache write {ctx}")
            svc._spawn_background(other(), f"ledger outcome {ctx}")
            if raise_in_build:
                raise RuntimeError("boom")
            return types.SimpleNamespace(status="ready")

    svc.PortfolioDigestService = Service
    return svc, calls


_WEEK = types.SimpleNamespace(label="2026-W49")


def _build(svc, **kw):
    return asyncio.run(demo.build(svc, "u", "p", _WEEK, None, "h", real_today="real-today",
                                  quality_answer="POINTS", **kw))


def test_a_build_catches_its_row_and_writes_nothing():
    svc, calls = _fake_service()
    original = svc._write_cache_row
    out = _build(svc)
    assert out.rows == [{"week_label": "2026-W49", "facts": {"x": 1}, "computed_at": "t"}]
    assert calls["quality"] == ["POINTS"]                   # the answer it was given
    assert calls["coins"] == ["real-today"]                 # last week counts from the real today
    assert calls["baseline"] == ["database", []]            # the REAL earlier-rows read
    assert calls["closed"] == 0                             # the non-write coroutine was closed
    assert svc._write_cache_row is original                 # patches undone


def test_the_dry_run_baseline_is_injected_and_only_earlier_weeks_pass():
    svc, calls = _fake_service()
    rows = [{"week_label": "2026-W49", "facts": {}, "computed_at": "t"},
            {"week_label": "2026-W50", "facts": {}, "computed_at": "t"}]
    _build(svc, baseline_rows=rows)
    assert calls["baseline"] == [[rows[0]]]                 # never the database, never W50


def test_the_patches_are_undone_and_nothing_left_running_when_the_build_raises():
    svc, calls = _fake_service(raise_in_build=True)
    originals = (svc._write_cache_row, svc._read_quality, svc._fetch_coingecko_rows,
                 svc._read_baseline_rows, svc._spawn_background)
    with pytest.raises(RuntimeError):
        _build(svc, baseline_rows=[])
    assert (svc._write_cache_row, svc._read_quality, svc._fetch_coingecko_rows,
            svc._read_baseline_rows, svc._spawn_background) == originals
    assert calls["closed"] == 0


# ── The whole run, against an in-memory table ───────────────────────────────────────────


U = "e0000000-0000-4000-8000-000000000001"
P = "f0000000-0000-4000-8000-000000000002"
_NOW_UTC = datetime(2026, 12, 13, 2, 0, tzinfo=timezone.utc)        # Sat Dec 12, 21:00 ET


class _Table:
    def __init__(self, rows=()):
        self.rows = [copy.deepcopy(r) for r in rows]
        self.log = []
        self.next_id = 100
        self.fail_save = None
        self.lose_writes = False
        self.on_save = None

    async def read_rows(self, svc, user, portfolio):
        assert (user, portfolio) == (U, P)
        return copy.deepcopy(self.rows)

    async def save_row(self, svc, row):
        assert (row["user_id"], row["portfolio_id"]) == (U, P)
        self.log.append(("save", row["week_label"]))
        if self.fail_save == row["week_label"]:
            raise RuntimeError("write failed")
        if self.lose_writes:
            return                       # answered OK, changed nothing
        if self.on_save:
            self.on_save(row)
        old = demo.find(self.rows, row["week_label"], row["holdings_hash"])
        new = copy.deepcopy(row)
        if old is not None:
            new["id"] = old["id"]
            self.rows.remove(old)
        else:
            new["id"] = self.next_id
            self.next_id += 1
        self.rows.append(new)

    async def delete_row(self, svc, user, portfolio, row_id):
        assert (user, portfolio) == (U, P)
        self.log.append(("delete", row_id))
        if self.lose_writes:
            return
        self.rows = [r for r in self.rows if r["id"] != row_id]


def _setup(monkeypatch, table, *, ratings=None, unread=(), last_points_ok=True,
           last_status="ready", this_status="ready", this_partial=False, baseline_week=None,
           during_this_build=None):
    builds = []
    clock = {"t": _NOW_UTC}
    now_q = _quality(_HOLD, _ratings(ratings) if ratings else _ratings())

    async def read_quality(user, portfolio, unread_out):
        unread_out.update(unread)
        return now_q

    async def read_baseline(user, portfolio, week, ctx):
        assert (user, portfolio) == (U, P)
        earlier = sorted((r for r in table.rows if r["week_label"] < week.label),
                         key=lambda r: (r["week_label"], r["computed_at"]), reverse=True)
        for r in earlier:
            base = f.parse_stored((r.get("facts") or {}).get("snapshots"),
                                  baseline_week or r["week_label"])
            if base is not None:
                return base, True, True
        return None, True, bool(earlier)

    svc = types.SimpleNamespace(_now=lambda: clock["t"], clock=clock, _read_quality=read_quality,
                                _read_baseline=read_baseline,
                                DIGEST_VERSION="p11.f8.r3", STATUS_READY="ready",
                                _readable_versions=lambda: ("p11.f8.r3",))

    async def fake_build(svc_, user, portfolio, week, now, hhash, *, real_today, quality_answer,
                         baseline_rows=None):
        builds.append({"week": week.label, "points": quality_answer, "baseline": baseline_rows,
                       "saved_before": [r["week_label"] for r in table.rows if demo.demo_kind(r)]})
        if during_this_build and week.label == "2026-W50":
            during_this_build(table, clock)
        read = f.read_snapshot(quality_answer, _HELD,
                               () if last_points_ok or week.label != "2026-W49"
                               else {("growth", "ORCL")})
        earlier = baseline_rows if baseline_rows is not None else \
            [r for r in table.rows if r["week_label"] < week.label]
        base = f.parse_stored(earlier[0]["facts"]["snapshots"], earlier[0]["week_label"]) \
            if earlier else None
        rows = [f._snapshot_row(c) for c in f.snapshot_changes(read, base)]
        section = types.SimpleNamespace(key="snapshots", title="Snapshot ratings", status="ok",
                                        text="", rows=rows, note=None, ai_label=None)
        out = demo.Build()
        status = last_status if week.label == "2026-W49" else this_status
        out.response = types.SimpleNamespace(status=status, week=None, message=None,
                                             digest=types.SimpleNamespace(sections=[section]))
        out.rows = [{"user_id": user, "portfolio_id": portfolio, "week_label": week.label,
                     "holdings_hash": hhash, "digest_version": "p11.f8.r3", "digest": {"w": week.label},
                     "facts": {"snapshots": f.stored_snapshot(read)}, "model": "m",
                     "computed_at": "2026-12-13T02:00:00+00:00",
                     "expires_at": "2026-12-13T03:00:00+00:00"
                     if this_partial and week.label == "2026-W50" else "2027-01-17T02:00:00+00:00"}]
        return out

    async def owns(svc_, user, portfolio):
        return (user, portfolio) == (U, P)

    async def holdings(svc_, portfolio):
        return 9, "h"

    monkeypatch.setattr(demo, "build", fake_build)
    monkeypatch.setattr(demo, "owns", owns)
    monkeypatch.setattr(demo, "current_holdings", holdings)
    monkeypatch.setattr(demo, "read_rows", table.read_rows)
    monkeypatch.setattr(demo, "save_row", table.save_row)
    monkeypatch.setattr(demo, "delete_row", table.delete_row)
    return svc, builds, now_q


def _run(svc, *extra):
    return asyncio.run(demo.run(demo.parse_args(["--user-id", U, "--portfolio-id", P, *extra]), svc))


def _real_w50():
    return dict(_REAL_W50, user_id=U, portfolio_id=P)


def test_a_dry_run_builds_and_checks_both_weeks_and_writes_nothing(monkeypatch, capsys):
    table = _Table([_real_w50()])
    svc, builds, now_q = _setup(monkeypatch, table)
    assert _run(svc) == 0
    assert table.log == [] and table.rows == [_real_w50()]
    assert [b["week"] for b in builds] == ["2026-W49", "2026-W50"]
    assert builds[0]["points"] is not now_q and builds[1]["points"] is now_q
    assert builds[1]["baseline"][0]["facts"][demo.DEMO_KEY]["kind"] == demo.KIND_LAST
    out = capsys.readouterr().out
    assert "no summary row and no weekly-limit attempt was written" in out
    assert "keep the summary already saved for this week" in out


def test_a_write_checks_both_weeks_before_saving_either_and_keeps_the_real_one(monkeypatch, capsys):
    table = _Table([_real_w50()])
    svc, builds, _ = _setup(monkeypatch, table)
    assert _run(svc, "--write", "--yes") == 0
    assert table.log == [("save", "2026-W49"), ("save", "2026-W50")]
    assert [b["saved_before"] for b in builds] == [[], []]  # both built before any write
    assert builds[1]["baseline"][0]["facts"][demo.DEMO_KEY]["kind"] == demo.KIND_LAST
    w49 = demo.find(table.rows, "2026-W49", "h")
    w50 = demo.find(table.rows, "2026-W50", "h")
    real = {k: _REAL_W50[k] for k in demo.STASH_FIELDS}
    assert demo.demo_kind(w49) == demo.KIND_LAST and demo.demo_mark(w49)["changed"]
    assert demo.demo_mark(w49)["this_week"] == {"week_label": "2026-W50", "holdings_hash": "h",
                                                "replaced_row": real}
    assert demo.demo_kind(w50) == demo.KIND_THIS and w50["id"] == 7
    assert demo.demo_mark(w50)["replaced_row"] == real
    assert "Saved both." in capsys.readouterr().out


def test_after_saving_the_servers_own_last_summary_read_must_find_the_test_week(monkeypatch, capsys):
    table = _Table()
    svc, _, _ = _setup(monkeypatch, table, baseline_week="2026-W48")
    with pytest.raises(demo.DemoError, match="does not find the test week"):
        _run(svc, "--write", "--yes")
    assert demo.CLEANUP_HINT in capsys.readouterr().err


def test_write_then_cleanup_puts_back_exactly_what_was_there(monkeypatch, capsys):
    table = _Table([_real_w50()])
    svc, _, _ = _setup(monkeypatch, table)
    assert _run(svc, "--write", "--yes") == 0
    with pytest.raises(demo.DemoError, match="run --cleanup --yes first"):
        _run(svc, "--write", "--yes")                       # never over its own test rows
    assert _run(svc, "--cleanup", "--yes") == 0
    assert table.rows == [_real_w50()]
    assert ("delete", 7) not in table.log                   # the real row's id was never deleted
    assert _run(svc, "--cleanup", "--yes") == 0             # nothing left: nothing done
    assert "nothing to clean" in capsys.readouterr().out
    assert _run(svc, "--write", "--yes") == 0               # and it can run again
    assert _run(svc, "--cleanup", "--yes") == 0
    assert table.rows == [_real_w50()]


def test_a_later_week_write_is_refused_while_test_rows_are_saved(monkeypatch):
    table = _Table([_real_w50()])
    svc, _, _ = _setup(monkeypatch, table)
    assert _run(svc, "--write", "--yes") == 0
    before = copy.deepcopy(table.rows)
    svc._now = lambda: datetime(2026, 12, 20, 2, 0, tzinfo=timezone.utc)   # a week on
    with pytest.raises(demo.DemoError, match="run --cleanup --yes first"):
        _run(svc, "--write", "--yes")
    assert table.rows == before
    assert _run(svc, "--cleanup", "--yes") == 0             # cleanup works in any week
    assert table.rows == [_real_w50()]


def _app_made(week_label="2026-W50", hhash="h", row_id=55):
    return {"id": row_id, "user_id": U, "portfolio_id": P, "week_label": week_label,
            "holdings_hash": hhash, "digest_version": "p11.f8.r3", "digest": {"app": True},
            "facts": {"snapshots": None}, "model": "m", "computed_at": "2026-12-13T05:00:00+00:00",
            "expires_at": "2027-01-17T05:00:00+00:00"}


def test_cleanup_puts_back_the_real_summary_even_after_the_app_overwrote_the_test_row(monkeypatch):
    table = _Table([_real_w50()])
    svc, _, _ = _setup(monkeypatch, table)
    assert _run(svc, "--write", "--yes") == 0
    w50 = demo.find(table.rows, "2026-W50", "h")
    table.rows.remove(w50)
    table.rows.append(dict(_app_made(), id=w50["id"]))     # Generate upserted the same key
    assert _run(svc, "--cleanup", "--yes") == 0
    assert table.rows == [_real_w50()]


def test_a_summary_the_app_made_during_the_test_with_nothing_to_put_back_is_reported(
        monkeypatch, capsys):
    table = _Table()
    svc, _, _ = _setup(monkeypatch, table)
    assert _run(svc, "--write", "--yes") == 0
    w50 = demo.find(table.rows, "2026-W50", "h")
    table.rows.remove(w50)
    table.rows.append(dict(_app_made(), id=w50["id"]))
    table.rows.append(_app_made(hhash="h2", row_id=56))    # and one under other holdings
    assert _run(svc, "--cleanup", "--yes") == 1
    assert sorted(r["id"] for r in table.rows) == sorted([w50["id"], 56])   # reported, kept
    err = capsys.readouterr().err
    assert err.count("left for you to decide") == 2


def test_a_summary_made_before_the_test_is_never_touched(monkeypatch):
    older = dict(_app_made(hhash="h2", row_id=56), computed_at="2026-12-12T05:00:00+00:00")
    table = _Table([_real_w50(), older])
    svc, _, _ = _setup(monkeypatch, table)
    assert _run(svc, "--write", "--yes") == 0
    assert _run(svc, "--cleanup", "--yes") == 0
    assert sorted(r["id"] for r in table.rows) == [7, 56]


def test_cleanup_without_a_kept_summary_deletes_both_and_never_reads_the_holdings(monkeypatch):
    table = _Table()
    svc, _, _ = _setup(monkeypatch, table)
    assert _run(svc, "--write", "--yes") == 0

    async def no_holdings(svc_, portfolio):
        raise AssertionError("cleanup must not need the holdings")

    monkeypatch.setattr(demo, "current_holdings", no_holdings)
    assert _run(svc, "--cleanup", "--yes") == 0
    assert table.rows == []


def test_cleanup_never_deletes_the_only_copy_of_a_summary_it_cannot_put_back(monkeypatch, capsys):
    bad_copy = {"digest": None}
    w50 = demo.with_mark(dict(_real_w50(), digest_version="p11"),
                         {"kind": demo.KIND_THIS, "replaced_row": bad_copy})
    w49 = demo.with_mark(dict(_real_w50(), id=8, week_label="2026-W49"),
                         {"kind": demo.KIND_LAST, "this_week": {
                             "week_label": "2026-W50", "holdings_hash": "h",
                             "replaced_row": bad_copy}})
    other = demo.with_mark(dict(_real_w50(), id=9, week_label="2026-W48"),
                           {"kind": demo.KIND_LAST})
    table = _Table([w50, w49, other])
    svc, _, _ = _setup(monkeypatch, table)
    assert _run(svc, "--cleanup", "--yes") == 1
    assert sorted(r["id"] for r in table.rows) == [7, 8]    # both carriers kept, the rest gone
    out = capsys.readouterr()
    assert "kept the test rows that carry it (7, 8)" in out.err
    assert "Test rows kept on purpose" in out.out


def test_a_summary_that_could_not_be_put_back_stops_the_write_before_anything(monkeypatch):
    table = _Table([dict(_real_w50(), facts=None)])
    svc, builds, _ = _setup(monkeypatch, table)
    with pytest.raises(demo.DemoError, match="could not be put back"):
        _run(svc, "--write", "--yes")
    assert builds == [] and table.log == []


def test_a_summary_the_app_makes_while_building_stops_the_write(monkeypatch):
    table = _Table()

    def app_generates(t, clock):
        t.rows.append(_app_made(row_id=55))

    svc, _, _ = _setup(monkeypatch, table, during_this_build=app_generates)
    with pytest.raises(demo.DemoError, match="changed while building"):
        _run(svc, "--write", "--yes")
    assert table.log == [] and [r["id"] for r in table.rows] == [55]


def test_a_second_run_saving_test_rows_meanwhile_stops_the_write(monkeypatch):
    table = _Table()

    def other_run(t, clock):
        t.rows.append(demo.with_mark(_app_made(week_label="2026-W48", row_id=57),
                                     {"kind": demo.KIND_LAST}))

    svc, _, _ = _setup(monkeypatch, table, during_this_build=other_run)
    with pytest.raises(demo.DemoError, match="changed while building"):
        _run(svc, "--write", "--yes")
    assert table.log == []


def test_a_week_change_while_building_stops_the_write(monkeypatch):
    table = _Table()

    def flip(t, clock):
        clock["t"] = datetime(2026, 12, 19, 5, 1, tzinfo=timezone.utc)   # Sat 00:01 ET

    svc, _, _ = _setup(monkeypatch, table, during_this_build=flip)
    with pytest.raises(demo.DemoError, match="week changed while building"):
        _run(svc, "--write", "--yes")
    assert table.log == []


def test_a_week_change_while_saving_says_so_and_to_clean_up(monkeypatch, capsys):
    table = _Table()
    svc, _, _ = _setup(monkeypatch, table)

    def flip_on_this_week(row):
        if row["week_label"] == "2026-W50":
            svc.clock["t"] = datetime(2026, 12, 19, 5, 1, tzinfo=timezone.utc)

    table.on_save = flip_on_this_week
    with pytest.raises(demo.DemoError, match="week changed while saving"):
        _run(svc, "--write", "--yes")
    assert demo.CLEANUP_HINT in capsys.readouterr().err


def test_the_test_starts_when_it_is_saved_not_when_the_run_began(monkeypatch):
    table = _Table()
    saved_at = datetime(2026, 12, 13, 2, 5, tzinfo=timezone.utc)

    def app_meanwhile(t, clock):
        # Under other holdings, before any test row exists: it cannot compare with the test.
        t.rows.append(dict(_app_made(hhash="h2", row_id=56), computed_at="2026-12-13T02:01:00+00:00"))
        clock["t"] = saved_at

    svc, _, _ = _setup(monkeypatch, table, during_this_build=app_meanwhile)
    assert _run(svc, "--write", "--yes") == 0
    for week in ("2026-W49", "2026-W50"):
        assert demo.demo_mark(demo.find(table.rows, week, "h"))["written_at"] == saved_at.isoformat()
    assert _run(svc, "--cleanup", "--yes") == 0             # not reported as made during the test
    assert [r["id"] for r in table.rows] == [56]


@pytest.mark.parametrize("setup, why", [
    ({"ratings": {k: [5] * 7 for k in KEYS}}, "cannot read"),
    ({"unread": {("health", "INTC")}}, "not read just now"),
    ({"ratings": {**_NOW, "ownership": [0] * 7}}, "all five points rated; not rated now: ownership"),
])
def test_a_refusal_stops_before_any_build_or_write(monkeypatch, setup, why):
    table = _Table([_real_w50()])
    svc, builds, _ = _setup(monkeypatch, table, **setup)
    with pytest.raises(demo.DemoError, match=why):
        _run(svc, "--write", "--yes")
    assert builds == [] and table.log == []


def test_a_real_last_week_summary_is_never_overwritten(monkeypatch):
    table = _Table([dict(_real_w50(), id=3, week_label="2026-W49")])
    svc, builds, _ = _setup(monkeypatch, table)
    with pytest.raises(demo.DemoError, match="will not overwrite"):
        _run(svc, "--write", "--yes")
    assert builds == [] and table.log == []


def test_a_last_week_without_all_five_points_is_never_saved(monkeypatch):
    table = _Table()
    svc, builds, _ = _setup(monkeypatch, table, last_points_ok=False)
    with pytest.raises(demo.DemoError, match="not fully rated: growth"):
        _run(svc, "--write", "--yes")
    assert len(builds) == 1 and table.log == []


def test_a_last_week_not_built_saves_nothing(monkeypatch):
    table = _Table()
    svc, builds, _ = _setup(monkeypatch, table, last_status="degraded")
    with pytest.raises(demo.DemoError, match="not built \\(degraded\\) — nothing saved"):
        _run(svc, "--write", "--yes")
    assert len(builds) == 1 and table.log == []


@pytest.mark.parametrize("mode", [[], ["--write", "--yes"]])
def test_a_this_week_not_built_saves_nothing(monkeypatch, mode):
    table = _Table()
    svc, builds, _ = _setup(monkeypatch, table, this_status="unavailable")
    with pytest.raises(demo.DemoError, match="this week's summary was not built \\(unavailable\\)"):
        _run(svc, *mode)
    assert len(builds) == 2 and table.log == []


def test_cleanup_checks_the_table_after_its_writes(monkeypatch, capsys):
    table = _Table([_real_w50()])
    svc, _, _ = _setup(monkeypatch, table)
    assert _run(svc, "--write", "--yes") == 0
    table.lose_writes = True
    with pytest.raises(demo.DemoError, match="test row\\(s\\) still there"):
        _run(svc, "--cleanup", "--yes")
    assert "the put-back summary is not there" in capsys.readouterr().err


def test_cleanup_says_when_the_put_back_summary_is_missing(monkeypatch, capsys):
    table = _Table([_real_w50()])
    svc, _, _ = _setup(monkeypatch, table)
    assert _run(svc, "--write", "--yes") == 0
    w50 = demo.find(table.rows, "2026-W50", "h")
    table.rows.remove(w50)
    table.rows.append(dict(w50, holdings_hash="h2"))         # holdings edited since --write

    async def save_elsewhere(svc_, row):                    # the put-back lands under a new id
        table.log.append(("save", row["week_label"]))

    monkeypatch.setattr(demo, "save_row", save_elsewhere)
    with pytest.raises(demo.DemoError, match="still there"):
        _run(svc, "--cleanup", "--yes")
    assert "the put-back summary is not there" in capsys.readouterr().err


@pytest.mark.parametrize("mode", [[], ["--write", "--yes"]])
def test_a_wrong_comparison_saves_nothing(monkeypatch, capsys, mode):
    table = _Table()
    svc, _, _ = _setup(monkeypatch, table)
    monkeypatch.setattr(demo, "comparison_problems", lambda r, u, d: ["Price: expected same"])
    with pytest.raises(demo.DemoError, match="nothing saved: Price"):
        _run(svc, *mode)
    assert table.log == [] and demo.CLEANUP_HINT not in capsys.readouterr().err


@pytest.mark.parametrize("mode", [[], ["--write", "--yes"]])
def test_a_partial_this_week_saves_nothing(monkeypatch, mode):
    table = _Table()
    svc, _, _ = _setup(monkeypatch, table, this_partial=True)
    with pytest.raises(demo.DemoError, match="partial"):
        _run(svc, *mode)
    assert table.log == []


def test_a_failed_last_week_write_still_says_to_clean_up(monkeypatch, capsys):
    table = _Table()
    table.fail_save = "2026-W49"
    svc, builds, _ = _setup(monkeypatch, table)
    with pytest.raises(RuntimeError):
        _run(svc, "--write", "--yes")
    assert len(builds) == 2 and demo.CLEANUP_HINT in capsys.readouterr().err


def test_another_users_portfolio_is_refused_before_anything(monkeypatch):
    table = _Table()
    svc, builds, _ = _setup(monkeypatch, table)
    args = demo.parse_args(["--user-id", "e0000000-0000-4000-8000-00000000000f",
                            "--portfolio-id", P, "--cleanup", "--yes"])
    with pytest.raises(demo.DemoError, match="does not belong"):
        asyncio.run(demo.run(args, svc))
    assert table.log == []


def _code_only(path: Path) -> str:
    out = []
    for tok in tokenize.generate_tokens(io.StringIO(path.read_text()).readline):
        if tok.type not in (tokenize.COMMENT, tokenize.STRING):
            out.append(tok.string)
    return " ".join(out)


def test_the_script_never_touches_the_attempts_ledger_and_every_delete_names_both_ids():
    code = _code_only(SCRIPTS / "portfolio_digest_demo_last_week.py")
    for name in ("_claim_attempt", "_finish_attempt", "ATTEMPTS_TABLE", "CLAIM_RPC", "rpc"):
        assert name not in code, name
    src = (SCRIPTS / "portfolio_digest_demo_last_week.py").read_text()
    tree = ast.parse(src)
    deletes = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == "delete"]
    assert len(deletes) == 1
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)
              and n.name == "delete_row")
    body = ast.unparse(fn)
    assert all(re.search(rf'\.eq\(["\']{c}["\']', body) for c in ("id", "user_id", "portfolio_id"))
