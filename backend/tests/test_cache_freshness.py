"""Tests for close-aligned cache freshness + last-close price selection.

Reports pin to the LAST COMPLETED market close, so caches must refresh on the
trading-close cycle (a weekday 6pm ET boundary) rather than a rolling TTL — the
first viewer after a new close regenerates, instead of being served "the last
close as of first generation." These tests pin that boundary logic and the
historical-close picker. Pure / offline.

Times are chosen to land on the same side of the boundary under BOTH EDT
(UTC-4, summer) and the EST (UTC-5) fallback, so they don't depend on whether
tzdata is installed in the test environment.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from app.services.ticker_report_cache import (
    CACHE_SCHEMA_FLOOR,
    current_close_cycle_start,
    is_cache_fresh,
)
from app.services.agents.ticker_report_data_collector import _latest_completed_close

# Every instant below must sit AFTER CACHE_SCHEMA_FLOOR, or the floor — not the close
# cycle — is what marks a row stale and these tests stop testing what they name.
#
# DERIVED from the floor rather than hardcoded. They were hardcoded, and the header here
# used to read "shifted forward when the floor was bumped (same dance as the prior
# bumps)" — i.e. every floor bump silently broke five tests until someone hand-edited six
# datetimes. Anchoring to the floor makes the next bump a no-op.
def _first_monday_after_floor() -> datetime:
    """The first Monday strictly after the schema floor, at 00:00 UTC."""
    d = (CACHE_SCHEMA_FLOOR + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    while d.weekday() != 0:                     # 0 = Monday
        d += timedelta(days=1)
    return d


_MON = _first_monday_after_floor()
# UTC offsets chosen to hold in BOTH EST and EDT, so the derived week can land in any
# season: the close boundary is 6pm ET, i.e. 22:00 UTC (EDT) or 23:00 UTC (EST).
_MON_PRE_CLOSE = _MON + timedelta(hours=19, minutes=30)   # 2:30–3:30pm ET Mon, pre-close
_MON_POST_CLOSE = _MON + timedelta(days=1, minutes=30)    # 7:30–8:30pm ET Mon, post-close
_MON_AFTERNOON = _MON + timedelta(hours=18)               # 1–2pm ET Mon


def test_cycle_start_is_at_or_before_now_and_a_weekday():
    cycle = current_close_cycle_start(_MON_POST_CLOSE)
    assert cycle <= _MON_POST_CLOSE
    assert cycle.weekday() < 5  # never a Sat/Sun boundary


def test_is_cache_fresh_boundary_invariants():
    # Built off the function's OWN boundary → independent of EDT vs EST offset.
    now = _MON_POST_CLOSE
    cycle = current_close_cycle_start(now)
    assert not is_cache_fresh(cycle - timedelta(seconds=1), now=now)
    assert is_cache_fresh(cycle + timedelta(seconds=1), now=now)


def test_user_scenario_pre_close_report_goes_stale_after_new_close():
    # The exact case the user raised: a report cached Monday afternoon (before
    # Monday's close) is fresh while viewed pre-close, but stale once a viewer
    # comes after Monday's close settles — so they regenerate with Monday's close.
    assert is_cache_fresh(_MON_AFTERNOON, now=_MON_PRE_CLOSE)
    assert not is_cache_fresh(_MON_AFTERNOON, now=_MON_POST_CLOSE)


def test_weekend_holds_fridays_close():
    # Saturday: the boundary is Friday's close (no Sat/Sun boundary), so a
    # Friday-evening report stays fresh through the weekend. Dates must sit
    # AFTER CACHE_SCHEMA_FLOOR (else the floor, not the cycle, marks it stale).
    sat = _MON + timedelta(days=5, hours=18)  # 1–2pm ET Sat
    cycle = current_close_cycle_start(sat)
    assert cycle.weekday() == 4  # Friday
    # 23:30 UTC, not 23:00: in EST that is 6:30pm ET, still clear of the 6pm
    # boundary. At 23:00 it would land exactly ON it in winter.
    fri_eve = _MON + timedelta(days=4, hours=23, minutes=30)  # 6:30–7:30pm ET Fri
    assert is_cache_fresh(fri_eve, now=sat)


def test_pre_schema_floor_is_stale():
    # Older than CACHE_SCHEMA_FLOOR → always stale regardless of the cycle.
    old = CACHE_SCHEMA_FLOOR - timedelta(days=1)
    assert not is_cache_fresh(old, now=_MON_POST_CLOSE)


def test_schema_floor_not_in_future():
    # A FUTURE-dated floor makes is_cache_fresh reject even rows written *now*, so the
    # report cache goes cold (every view re-collects → FMP/Gemini cost spike) until
    # wall-clock passes it. The floor literal must always be <= real now at deploy.
    assert CACHE_SCHEMA_FLOOR <= datetime.now(timezone.utc)


def test_row_written_now_is_fresh():
    # The load-bearing invariant the future-dated-floor bug violated: a row written at
    # a post-floor instant, within the current close cycle, must be considered fresh.
    now = _MON + timedelta(days=3, hours=14)  # Thursday, after the floor
    assert now >= CACHE_SCHEMA_FLOOR
    assert is_cache_fresh(now, now) is True


def test_regen_after_boundary_is_fresh_no_loop():
    # After a boundary passes, a freshly-written row (cached_at = now) is fresh —
    # so a holiday/late-FMP regen re-caches and does NOT loop on every request.
    now = _MON_POST_CLOSE
    assert is_cache_fresh(now, now=now)


# ── Last-completed-close picker ─────────────────────────────────────


def test_latest_completed_close_picks_newest_bar():
    hist = [  # FMP returns newest-first
        {"date": "2026-06-16", "close": 192.64},
        {"date": "2026-06-15", "close": 190.10},
    ]
    d, px = _latest_completed_close(hist)
    assert d == date(2026, 6, 16)
    assert px == 192.64


def test_latest_completed_close_dict_shape_and_empty():
    # FMP can return {"historical": [...]} on some plan tiers.
    d, px = _latest_completed_close({"historical": [{"date": "2026-06-16", "close": 5.0}]})
    assert d == date(2026, 6, 16) and px == 5.0
    assert _latest_completed_close([]) == (None, None)
    assert _latest_completed_close({"historical": []}) == (None, None)


def test_latest_completed_close_skips_malformed_bars():
    hist = [
        {"date": "bad-date", "close": 1.0},
        {"date": "2026-06-15", "close": None},
        {"date": "2026-06-12", "close": 188.0},
    ]
    d, px = _latest_completed_close(hist)
    assert d == date(2026, 6, 12) and px == 188.0


# ── The legacy back-compat cache must respect the close cycle too ────────────
#
# `_check_legacy_report_cache` is FREE PATH 1 on `GET /stocks/{ticker}/report` — it
# runs BEFORE the close-aligned `get_cached_report`. Its cutoff was a rolling 24h TTL,
# so a report completed at 09:45 ET Monday (whose prices are pinned to FRIDAY's close)
# was served to every viewer until 09:45 TUESDAY — a full day past the Monday 18:00 ET
# boundary at which the dedicated cache regenerates. Being checked first, it shadowed
# the freshness rule the whole report design rests on.


def test_legacy_report_cache_cutoff_honours_the_close_cycle():
    import inspect

    from app.api.v1.endpoints import ticker_report as tr

    src = inspect.getsource(tr._check_legacy_report_cache)
    assert "current_close_cycle_start()" in src, (
        "FREE PATH 1 must not out-live the close boundary — it is consulted before the "
        "close-aligned cache and would otherwise serve a previous-cycle report for 24h"
    )
    # All three floors, so neither the schema floor nor the TTL is dropped.
    assert "CACHE_SCHEMA_FLOOR" in src and "ttl_cutoff" in src


def test_legacy_cached_report_is_schema_validated_before_serving():
    """This was the one return on the endpoint that skipped `_validate_report`. The
    row comes from another user's `research_reports.ticker_report_data`, which the deep
    pipeline writes WITHOUT ever checking it against TickerReportResponse — so it could
    hand iOS a payload nothing had type-checked, and Swift's decode is all-or-nothing."""
    import inspect

    from app.api.v1.endpoints import ticker_report as tr

    # Both report routes (the paid door and its cached read) serve the free paths through ONE
    # implementation, `_free_report` (2026-12-21).
    src = inspect.getsource(tr._free_report)
    head = src[: src.index("FREE PATH 2")]
    assert "_validate_report(" in head, (
        "the legacy cache hit must be validated like every other return on this endpoint"
    )
    for route in (tr.get_ticker_report, tr.get_cached_ticker_report):
        assert "await _free_report(ticker, persona)" in inspect.getsource(route), route.__name__


def test_latest_completed_close_skips_the_in_progress_session():
    """FMP's EOD history carries TODAY's partial bar during the session (live: a ^GSPC row
    with 6M shares against 32-46M on every prior bar). The report's close anchor must be
    the last SETTLED bar — the current close cycle's date (weekday 18:00 ET) — so a report
    generated at 11:00 ET does not anchor to a still-moving number."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    et = ZoneInfo("America/New_York")
    mid_session = datetime(2026, 9, 16, 11, 0, tzinfo=et).astimezone(timezone.utc)   # Wed
    hist = [
        {"date": "2026-09-16", "close": 759.07},   # today's partial bar
        {"date": "2026-09-15", "close": 754.05},   # last settled close
    ]
    assert _latest_completed_close(hist, now=mid_session) == (date(2026, 9, 15), 754.05)
    # After the cycle turns (18:00 ET) today's bar is settled and IS the anchor.
    settled = datetime(2026, 9, 16, 19, 0, tzinfo=et).astimezone(timezone.utc)
    assert _latest_completed_close(hist, now=settled) == (date(2026, 9, 16), 759.07)
    # Saturday: Friday's bar is settled; a stray future-dated row is skipped.
    saturday = datetime(2026, 9, 19, 12, 0, tzinfo=et).astimezone(timezone.utc)
    hist = [{"date": "2026-09-21", "close": 1.0}, {"date": "2026-09-18", "close": 760.0}]
    assert _latest_completed_close(hist, now=saturday) == (date(2026, 9, 18), 760.0)
