"""Overview final review, 2026-12-22 — holders cluster (finding backend-snapshots-1).

A stock listed AFTER the newest settled 13F quarter (an IPO, spin-off or de-SPAC) has fewer
than two bars in the split window, so `get_split_rows` answers None ("could not look") on
every build. Since the 2026-12-21 round that None marked the Holders build degraded
(`INST_FLOW_SPLITS_FAILED`) EVERY time: the build was never stored in `holders_cache`, the
Overview ownership card printed "—" and was never cached, and the overview stayed
`incomplete` — for up to ~4.5 months, until the next 13F quarter settled past the listing.

The fix: when this build's own non-empty price series proves the stock first traded after
the window's last day, there is no split to restate and no 13F quarter to read — the
quarters render as no-activity, no FMP quarter read is spent, and the build is NOT degraded.
Every other None keeps failing closed: an empty or unreadable series, a bar on or inside the
window, an unsorted series that hides an in-window bar.

Hermetic: fake FMP / corporate-actions / Supabase, no network.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

import test_chat_ownership_tool as cot_t
from app.schemas.holders import DailyPricePointSchema
from app.services import holders_service as hs


# ── helpers ─────────────────────────────────────────────────────────────────────────────


def _window_end() -> date:
    """The last day of the split window a build with nothing stored asks about (all eight
    target quarters are missing, so the window ends on the newest target quarter's end)."""
    win = hs.window_for_quarters(hs.HoldersService._generate_quarter_keys(8))
    assert win is not None
    return date.fromisoformat(win[1])


def _bars(start: date, n: int = 20, price: float = 25.0) -> List[DailyPricePointSchema]:
    return [
        DailyPricePointSchema(date=(start + timedelta(days=i)).isoformat(), price=price + i)
        for i in range(n)
    ]


def _quarter_row(y: int, q: int) -> Dict[str, Any]:
    return {"date": f"{y}-{q * 3:02d}-30", "numberOf13Fshares": 1_000_000,
            "numberOf13FsharesChange": 100_000, "investorsHolding": 10,
            "numberOfNewInvestors": 5, "numberOfInvestorsSold": 1}


class _QuarterFMP:
    def __init__(self) -> None:
        self.reads: List[tuple] = []

    async def get_institutional_ownership_for_quarter(self, ticker, y, q, strict=False):
        self.reads.append((y, q, strict))
        return _quarter_row(y, q)


def _service(monkeypatch, *, splits: Any = None, existing: Optional[dict] = None):
    svc = hs.HoldersService.__new__(hs.HoldersService)
    fmp = _QuarterFMP()
    saved: List[Any] = []
    asked: List[tuple] = []

    class _Actions:
        async def get_split_rows(self, ticker, from_date, to_date):
            asked.append((ticker, from_date, to_date))
            return None if splits is None else list(splits)

    svc.fmp = fmp
    monkeypatch.setattr(hs, "_background_tasks", set())
    monkeypatch.setattr(hs, "corporate_actions_source", lambda owner=None: _Actions())
    monkeypatch.setattr(svc, "_load_existing_quarters",
                        lambda ticker, pairs: dict(existing or {}))
    monkeypatch.setattr(svc, "_save_quarters", lambda ticker, rows: saved.append(rows))
    monkeypatch.setattr(svc, "_build_quarterly_price_data", lambda daily, pairs: [])
    return svc, fmp, saved, asked


# ══════════════════════════════════════════════════════════════════════════════════════
# 1. A new listing is not a failed lookup
# ══════════════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
@pytest.mark.parametrize("days_after", [1, 3, 30])
async def test_a_stock_listed_after_the_window_is_not_degraded(monkeypatch, caplog, days_after):
    """Mutation: the 2026-12-21 code appended INST_FLOW_SPLITS_FAILED here on every build."""
    svc, fmp, saved, asked = _service(monkeypatch, splits=None)
    first = _window_end() + timedelta(days=days_after)
    degraded: List[str] = []
    with caplog.at_level(logging.INFO, logger=hs.logger.name):
        out = await svc._build_hedge_fund_smart_money(
            "NEWCO", daily_prices=_bars(first), degraded=degraded)
    await asyncio.sleep(0.05)
    assert degraded == [], "a new listing must not degrade the Holders build"
    assert asked, "the split lookup itself still runs (FMP cost unchanged on this path)"
    # Every missing quarter ended before the listing: nothing to read, nothing to store.
    assert fmp.reads == [], "no 13F quarter read may be spent on pre-listing quarters"
    assert saved == []
    assert len(out.flow_data) == 8
    assert all(not p.has_activity for p in out.flow_data)
    assert out.summary.total_net_flow == 0.0
    msgs = [r.getMessage() for r in caplog.records
            if r.levelno == logging.INFO and "[new_listing]" in r.getMessage()]
    assert msgs and "NEWCO" in msgs[0] and first.isoformat() in msgs[0]
    assert not [r for r in caplog.records
                if r.levelno >= logging.WARNING and "split lookup FAILED" in r.getMessage()]


@pytest.mark.asyncio
async def test_a_new_listing_with_no_degraded_list_is_safe(monkeypatch):
    svc, _, _, _ = _service(monkeypatch, splits=None)
    out = await svc._build_hedge_fund_smart_money(
        "NEWCO", daily_prices=_bars(_window_end() + timedelta(days=5)))
    assert len(out.flow_data) == 8


@pytest.mark.asyncio
async def test_a_new_listing_keeps_another_reason_already_on_the_list(monkeypatch):
    svc, _, _, _ = _service(monkeypatch, splits=None)
    degraded = ["Quote"]
    await svc._build_hedge_fund_smart_money(
        "NEWCO", daily_prices=_bars(_window_end() + timedelta(days=5)), degraded=degraded)
    assert degraded == ["Quote"]


# ══════════════════════════════════════════════════════════════════════════════════════
# 2. Every other None still fails closed
# ══════════════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
@pytest.mark.parametrize("daily", [None, []], ids=["none", "empty"])
async def test_no_price_series_still_degrades(monkeypatch, daily):
    svc, fmp, saved, _ = _service(monkeypatch, splits=None)
    degraded: List[str] = []
    await svc._build_hedge_fund_smart_money("NEWCO", daily_prices=daily, degraded=degraded)
    await asyncio.sleep(0.05)
    assert degraded == [hs.INST_FLOW_SPLITS_FAILED]
    assert fmp.reads == [] and saved == []


@pytest.mark.asyncio
async def test_a_stock_that_traded_inside_the_window_still_degrades(monkeypatch):
    """The real failure the 2026-12-21 degrade exists for: a 429 on a price leg for a stock
    with two years of bars. Its withheld quarters read as zero in the 2-year net."""
    svc, fmp, saved, _ = _service(monkeypatch, splits=None)
    start = _window_end() - timedelta(days=700)
    degraded: List[str] = []
    await svc._build_hedge_fund_smart_money(
        "NVDA", daily_prices=_bars(start, n=760), degraded=degraded)
    await asyncio.sleep(0.05)
    assert degraded == [hs.INST_FLOW_SPLITS_FAILED]
    assert fmp.reads == [] and saved == []


@pytest.mark.asyncio
async def test_a_stock_listed_on_the_windows_last_day_is_read_like_any_other(monkeypatch):
    """A split needs a day before it, and one bar never answers the look-up: until 2026-12-31 a stock
    listed on a quarter's last session (Palantir, 2020-09-30) counted as failed for three months."""
    svc, fmp, saved, _ = _service(monkeypatch, splits=None)
    degraded: List[str] = []
    out = await svc._build_hedge_fund_smart_money(
        "NEWCO", daily_prices=_bars(_window_end()), degraded=degraded)
    await asyncio.sleep(0.05)
    assert degraded == [] and len(fmp.reads) == 8 and len(saved[0]) == 8
    assert [p.has_activity for p in out.flow_data] == [False] * 7 + [True], "its first quarter"


@pytest.mark.asyncio
async def test_two_days_of_trading_in_the_window_still_degrade(monkeypatch):
    svc, fmp, saved, _ = _service(monkeypatch, splits=None)
    degraded: List[str] = []
    await svc._build_hedge_fund_smart_money(
        "NEWCO", daily_prices=_bars(_window_end() - timedelta(days=1)), degraded=degraded)
    assert degraded == [hs.INST_FLOW_SPLITS_FAILED] and fmp.reads == [] and saved == []


@pytest.mark.parametrize("days,nothing_missed", [
    (["2026-10-01"], True), (["2026-09-30", "2026-10-01"], True), (["2026-09-29", "2026-10-01"], True),
    (["2026-09-29", "2026-09-30", "2026-10-01"], False), (["2026-09-30"], False), ([], False), (None, False),
    (["2026-10-01", "2026-09-30"], False),                    # not in order: not proven
    (["2026-10-01", "junk"], False), (["junk", "2026-10-01"], True),   # at most one can be inside
])
def test_a_split_needs_a_day_before_it(days, nothing_missed):
    bars = None if days is None else [_p(day) for day in days]
    assert hs.HoldersService._no_split_to_miss(bars, "2026-09-30") is nothing_missed


@pytest.mark.asyncio
async def test_an_unsorted_series_hiding_an_in_window_bar_still_degrades(monkeypatch):
    """`daily_prices[0]` is never trusted to be the earliest bar."""
    svc, _, _, _ = _service(monkeypatch, splits=None)
    late = _bars(_window_end() + timedelta(days=10), n=5)
    inside = DailyPricePointSchema(
        date=(_window_end() - timedelta(days=40)).isoformat(), price=9.0)
    degraded: List[str] = []
    await svc._build_hedge_fund_smart_money(
        "NEWCO", daily_prices=late + [inside], degraded=degraded)
    assert degraded == [hs.INST_FLOW_SPLITS_FAILED]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["", "garbage", "2026-13-45", "N/A"])
async def test_an_unreadable_bar_date_keeps_fail_closed(monkeypatch, bad):
    """One unreadable bar could be the one inside the window: it is never skipped."""
    svc, _, _, _ = _service(monkeypatch, splits=None)
    bars = _bars(_window_end() + timedelta(days=10), n=5)
    bars.insert(2, DailyPricePointSchema(date=bad, price=10.0))
    degraded: List[str] = []
    await svc._build_hedge_fund_smart_money("NEWCO", daily_prices=bars, degraded=degraded)
    assert degraded == [hs.INST_FLOW_SPLITS_FAILED]


@pytest.mark.asyncio
async def test_a_clean_lookup_for_a_new_listing_is_unchanged(monkeypatch):
    """Control: a lookup that answered ([] = looked, no split) never takes the new branch —
    the quarters are read (strictly) and stored as before."""
    svc, fmp, saved, _ = _service(monkeypatch, splits=[])
    degraded: List[str] = []
    out = await svc._build_hedge_fund_smart_money(
        "NEWCO", daily_prices=_bars(_window_end() + timedelta(days=5)), degraded=degraded)
    await asyncio.sleep(0.05)
    assert degraded == []
    assert len(fmp.reads) == 8 and all(strict for _, _, strict in fmp.reads)
    assert saved and len(saved[0]) == 8
    # Since 2026-12-31 not drawn: a quarter from before the listing is about another stock.
    assert not any(p.has_activity for p in out.flow_data)


# ══════════════════════════════════════════════════════════════════════════════════════
# 3. `_first_bar_after` — outliers
# ══════════════════════════════════════════════════════════════════════════════════════


def _p(d: Any) -> Any:
    return SimpleNamespace(date=d, price=1.0)


@pytest.mark.parametrize("daily,day,expected", [
    (None, "2026-09-30", None),
    ([], "2026-09-30", None),
    ([_p("2026-10-01")], "2026-09-30", "2026-10-01"),
    ([_p("2026-09-30")], "2026-09-30", None),                       # on the day = inside
    ([_p("2026-11-02"), _p("2026-10-05")], "2026-09-30", "2026-10-05"),  # unsorted
    ([_p("2026-11-02"), _p("2026-09-01")], "2026-09-30", None),
    ([_p("2026-10-01T00:00:00")], "2026-09-30", "2026-10-01"),      # time suffix
    ([_p("2026-10-01"), _p(None)], "2026-09-30", None),              # wrong type
    ([_p("2026-10-01"), _p(20261001)], "2026-09-30", None),
    ([_p("2026-10-01"), _p("")], "2026-09-30", None),
    ([SimpleNamespace(price=1.0)], "2026-09-30", None),             # no date at all
    ([_p("2026-10-01")], None, None),                               # unparseable cutoff
    ([_p("2026-10-01")], "", None),
    ([_p("2026-10-01")], "not-a-date", None),
])
def test_first_bar_after(daily, day, expected):
    assert hs.HoldersService._first_bar_after(daily, day) == expected


# ══════════════════════════════════════════════════════════════════════════════════════
# 4. End to end: the build is stored for a new listing, and still is not for a failure
# ══════════════════════════════════════════════════════════════════════════════════════


class _NoSplitsCA(cot_t._CA):
    """Both split lookups (the main gather's and the quarters') answer "could not look" —
    exactly what `_price_legs` gives a stock with fewer than two bars in the window."""

    async def get_split_rows(self, *a, **k):
        return None

    async def get_running_split_rows(self, *a, **k):
        return []


class _PricedFMP(cot_t._FMP):
    def __init__(self, *a, first_bar: date, n: int = 40, **k):
        super().__init__(*a, **k)
        self.first_bar, self.n = first_bar, n
        self.quarter_reads: List[tuple] = []

    async def get_historical_prices(self, t, from_date=None, to_date=None):
        rows = [{"date": (self.first_bar + timedelta(days=i)).isoformat(), "close": 20.0 + i}
                for i in range(self.n)]
        return list(reversed(rows))                 # FMP answers newest-first

    async def get_institutional_ownership_for_quarter(self, t, y, q, strict=False):
        self.quarter_reads.append((y, q, strict))
        return None


@pytest.fixture
def _fresh_tiers(monkeypatch):
    monkeypatch.setattr(hs, "_cache", {})
    monkeypatch.setattr(hs, "_inflight", {})
    monkeypatch.setattr(hs, "_background_tasks", set())


def _wired_new_listing(first_bar: date, n: int = 40):
    # A plausible aggregate, so the prior-quarter rescue read (strict) does not fire and
    # every strict read left would be a 2-year-flow quarter read.
    fmp = _PricedFMP(cot_t._venturo_rows(),
                     summary={"cik": cot_t.CRWV_CIK, "ownershipPercent": 40.0},
                     first_bar=first_bar, n=n)
    supabase = cot_t._Supabase()
    svc = cot_t._wired(fmp, supabase)
    svc.corporate_actions = _NoSplitsCA()
    return svc, fmp, supabase


@pytest.mark.asyncio
async def test_a_new_listings_holders_build_is_stored(_fresh_tiers, monkeypatch):
    # The insiders' four quarters end with the chart's two years, as on most days of the year.
    monkeypatch.setattr(hs, "recent_quarters",
                        lambda count: hs.HoldersService._generate_quarter_keys(8)[-count:])
    svc, fmp, supabase = _wired_new_listing(_window_end() + timedelta(days=7))
    resp, degraded = await svc.get_holders_with_status("CRWV")
    await cot_t._drain()
    assert hs.INST_FLOW_SPLITS_FAILED not in degraded
    assert degraded == [], f"a new listing's build must be storable, got {degraded}"
    assert [u for u in supabase.upserts if "response_json" in u], \
        "the clean build is written to the 24 h tier"
    # The main gather's aggregate read is the only quarter read (non-strict): no 2-year
    # flow quarter is read for quarters that ended before the listing.
    assert fmp.quarter_reads and all(not strict for _, _, strict in fmp.quarter_reads)
    flow = resp.hedge_funds_data.flow_data
    assert len(flow) == 8 and all(not p.has_activity for p in flow)
    assert resp.hedge_funds_data.daily_prices, "the listing's own bars still reach the chart"
    assert not resp.degraded


@pytest.mark.asyncio
async def test_a_stock_with_bars_in_the_window_still_is_not_stored(_fresh_tiers):
    """Control: the same failed lookup for a stock that traded in the window."""
    svc, _, supabase = _wired_new_listing(_window_end() - timedelta(days=300), n=400)
    _resp, degraded = await svc.get_holders_with_status("CRWV")
    await cot_t._drain()
    assert hs.INST_FLOW_SPLITS_FAILED in degraded
    assert not [u for u in supabase.upserts if "response_json" in u], "pinned for 24 h"
