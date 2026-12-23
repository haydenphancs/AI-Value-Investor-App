"""Stock detail Overview deep check, 2026-12-21 — cluster B1 (backend, stock only).

Every test drives the real code with inline data (the suite is hermetic) and asserts the
DEGRADED answer where the input is bad: None / "—" / no key, never a wrong number.

 1. The "5-year" average annual return starts on the "5 Years" tile's own row (never the
    server clock), so the two "5-year" figures on one card reconcile (JOBY).
 2. The S&P beside each Performance tile is measured over the STOCK's dates (a halt, a gap,
    a delisting no longer compares two windows); YTD ends on the stock's last session.
 3. A failed SPY leg is an essential slice: the bundle is served, never cached.
 4. No IEEE -0.0 reaches the wire ("+-0.00%").
 5. A half-day's 13:00-16:55 after-hours prints are not its Day High / Day Low.
 6. The Open / Day High / Day Low cache is keyed on the session it describes.
 7. P/E (FWD) reads the NEAREST fiscal year (limit 10, a duplicated year deduped).
 8. GET /stocks/{t}: no forward P/E across two currencies (TSM 0.84).
 9. Free Float fallback: no double ×100, an absent insider % is unknown.
10. The Growth fallback card carries no verdict; a no-values card is shown unrated.
11. The Health fallback card: /stable's `interestCoverageRatio`, 0.0x shown, Z at 2 dp.
12. "People Also Check" keeps six after dropping unpriced peers (at most eight priced).
13. A failed chart keeps the overview (incomplete "chart", never cached).
14. GET /stocks/{t}: a price of 0 / NaN sends price and change as null.
"""
from __future__ import annotations

import ast
import json
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

import app.services.stock_overview_service as sos
from app.schemas.stock_overview import SnapshotItemResponse, SnapshotMetricResponse
from app.services.benchmark_math import cagr_between, format_since
from app.services.chart_helper import ytd_return
from app.services.stock_overview_service import StockOverviewService

_APP = Path(__file__).resolve().parents[1] / "app"
_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "key_stats_pe" / "fmp_2026_10_09.json"


def _svc() -> StockOverviewService:
    return StockOverviewService.__new__(StockOverviewService)


#: Ten fixed (month, day) market holidays a year: with weekends that leaves ~252 sessions,
#: NYSE's count, so 1,260 rows span five calendar years as they do on real data.
_HOLIDAYS = {(1, 1), (1, 19), (2, 16), (4, 3), (5, 25), (6, 19), (7, 3), (9, 7), (11, 26),
             (12, 25)}


def _weekdays(end: date, n: int) -> list:
    """`n` session ISO dates ending on/before `end`, oldest first (an NYSE-like calendar)."""
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5 and (d.month, d.day) not in _HOLIDAYS:
            out.append(d)
        d -= timedelta(days=1)
    return [x.isoformat() for x in reversed(out)]


def _rows(dates, prices):
    return [{"date": d, "close": p} for d, p in zip(dates, prices)]


def _neg_zero(x) -> bool:
    return isinstance(x, float) and x == 0.0 and math.copysign(1.0, x) < 0


# ── 1. the 5-year window comes from the series ────────────────────────────────

_END = date(2026, 6, 30)


def _joby_like():
    """1,500 settled sessions ending 2026-06-30. Flat at 20 through the "5 Years" tile's
    start row, a −30% drop the very next session, then a slide to 8. A window that starts
    even a week off that row misses the drop, so a mismatch cannot hide."""
    dates = _weekdays(_END, 1500)
    start = len(dates) - 1261
    prices = []
    for i in range(len(dates)):
        if i <= start:
            prices.append(20.0)
        else:
            k = i - (start + 1)
            span = len(dates) - 1 - (start + 1)
            prices.append(14.0 * (8.0 / 14.0) ** (k / span))
    spy = [300.0 * (2.0 ** (i / (len(dates) - 1))) for i in range(len(dates))]
    return _rows(dates, prices), _rows(dates, spy)


def test_the_five_year_cutoff_is_the_tiles_own_start_row():
    stock, _spy = _joby_like()
    assert sos._five_year_cutoff(stock) == stock[-1261]["date"]


def test_the_five_year_average_reconciles_with_the_five_year_tile():
    stock, spy = _joby_like()
    svc = _svc()
    out = svc._build_benchmark_summary(stock, spy, ticker="JOBY")
    tile = {p.label: p for p in svc._build_performance_periods(stock, spy)}["5 Years"]

    start, end = stock[-1261], stock[-1]
    assert out.window_label == "5-year"
    assert out.since_date == format_since(start["date"])
    assert out.avg_annual_return == cagr_between(start["close"], end["close"],
                                                 start["date"], end["date"])
    # The two "5-year" figures on one card describe ONE window: compounding the average
    # over its span gives the tile's total (to the average's 1 dp).
    years = (date.fromisoformat(end["date"]) - date.fromisoformat(start["date"])).days / 365.25
    implied = ((1 + out.avg_annual_return / 100) ** years - 1) * 100
    assert tile.change_percent == pytest.approx(-60.0)
    assert implied == pytest.approx(tile.change_percent, abs=0.6)
    assert out.benchmark_available is True


def test_a_sparse_series_falls_back_to_five_calendar_years_from_its_last_bar():
    """1,300 rows three days apart span ~10.7 years: the tile's row is nowhere near five
    years back, so the calendar cutoff applies — measured from the LAST BAR, never today."""
    dates = [(_END - timedelta(days=3 * i)).isoformat() for i in range(1300)][::-1]
    stock = _rows(dates, [10.0 + i * 0.01 for i in range(1300)])
    assert sos._five_year_cutoff(stock) == (_END - timedelta(days=365 * 5)).isoformat()


def test_the_cutoff_ignores_the_clock_and_row_order():
    dates = _weekdays(_END, 400)
    stock = _rows(dates, [10.0] * 400)
    expected = (_END - timedelta(days=365 * 5)).isoformat()
    assert sos._five_year_cutoff(stock) == expected
    assert sos._five_year_cutoff(list(reversed(stock))) == expected


@pytest.mark.parametrize("rows", [[], None, "x", [{"date": None}, {"date": "garbage"}, 7]])
def test_the_cutoff_of_an_undated_series_is_none(rows):
    assert sos._five_year_cutoff(rows) is None


# ── 2. the S&P is measured over the stock's own dates ────────────────────────

def test_a_delisted_stock_is_compared_with_the_sp_over_its_own_window():
    """The stock's rows end 2026-06-30; SPY's run on to December. SPY's last 22 rows (the
    old rule) are a November-December window the stock never traded in."""
    stock_dates = _weekdays(_END, 300)
    spy_dates = _weekdays(date(2026, 12, 18), 420)
    spy_px = {d: 400.0 + i * 0.7 for i, d in enumerate(spy_dates)}
    stock = _rows(stock_dates, [50.0 + i * 0.1 for i in range(300)])
    spy = _rows(spy_dates, [spy_px[d] for d in spy_dates])

    tile = {p.label: p for p in _svc()._build_performance_periods(stock, spy)}["1 Month"]
    want = (spy_px[stock[-1]["date"]] / spy_px[stock[-22]["date"]] - 1) * 100
    assert tile.sp_return_percent == round(want, 2)
    assert tile.vs_market_percent == round(tile.change_percent - want, 2)


def test_a_halted_stock_that_tracks_the_index_shows_no_gap_to_it():
    """Eight sessions halted inside the month: the stock's 21-row window reaches further
    back than SPY's. Priced on the stock's own dates, an index tracker is level with it."""
    spy_dates = _weekdays(_END, 300)
    px = {d: 100.0 * (1.003 ** i) * (1.0 + 0.02 * math.sin(i)) for i, d in enumerate(spy_dates)}
    halted = set(spy_dates[-15:-7])
    stock_dates = [d for d in spy_dates if d not in halted]
    stock = _rows(stock_dates, [px[d] for d in stock_dates])
    spy = _rows(spy_dates, [px[d] for d in spy_dates])

    tile = {p.label: p for p in _svc()._build_performance_periods(stock, spy)}["1 Month"]
    assert tile.sp_return_percent == tile.change_percent
    assert tile.vs_market_percent == 0.0 and not _neg_zero(tile.vs_market_percent)


def test_a_spy_hole_at_the_window_start_gives_no_sp_figure_not_another_windows():
    dates = _weekdays(_END, 300)
    stock = _rows(dates, [50.0 + i for i in range(300)])
    start = date.fromisoformat(dates[-22])
    # SPY has no row within 10 days before the stock's start day.
    spy = [r for r in _rows(dates, [400.0 + i for i in range(300)])
           if not (start - timedelta(days=10) <= date.fromisoformat(r["date"]) <= start)]
    tile = {p.label: p for p in _svc()._build_performance_periods(stock, spy)}["1 Month"]
    assert tile.change_percent is not None
    assert tile.sp_return_percent is None and tile.vs_market_percent is None


def test_no_spy_history_leaves_every_tile_without_an_sp_line():
    dates = _weekdays(_END, 300)
    periods = _svc()._build_performance_periods(_rows(dates, [10.0 + i for i in range(300)]), [])
    assert periods and all(p.sp_return_percent is None and p.vs_market_percent is None
                           for p in periods)


def _fixed_ytd(monkeypatch, now=datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc)):
    monkeypatch.setattr(sos, "_compute_ytd_return", lambda prices, _now=None: ytd_return(prices, now))


def test_ytd_ends_the_sp_on_the_stocks_last_session(monkeypatch):
    _fixed_ytd(monkeypatch)
    stock_dates = _weekdays(_END, 150)
    spy_dates = _weekdays(date(2026, 12, 18), 280)
    spy_px = {d: 500.0 + i * 1.3 for i, d in enumerate(spy_dates)}
    stock = _rows(stock_dates, [20.0 + i * 0.05 for i in range(150)])
    spy = _rows(spy_dates, [spy_px[d] for d in spy_dates])

    ytd = {p.label: p for p in _svc()._build_performance_periods(stock, spy)}["YTD"]
    want = (spy_px["2026-06-30"] / spy_px["2025-12-31"] - 1) * 100
    assert ytd.sp_return_percent == round(want, 2)


def test_ytd_sp_that_stops_well_before_the_stock_is_withheld(monkeypatch):
    _fixed_ytd(monkeypatch)
    stock = _rows(_weekdays(_END, 150), [20.0] * 150)
    spy = _rows(_weekdays(date(2026, 6, 15), 140), [500.0] * 140)
    ytd = {p.label: p for p in _svc()._build_performance_periods(stock, spy)}["YTD"]
    assert ytd.sp_return_percent is None and ytd.vs_market_percent is None


@pytest.mark.parametrize("start, end", [(None, date(2026, 6, 30)), (date(2026, 6, 30), None),
                                        (date(2026, 6, 30), date(2026, 6, 30)),
                                        (date(2026, 6, 30), date(2026, 6, 1))])
def test_spy_return_over_an_empty_or_unknown_window_is_none(start, end):
    spy = _rows(_weekdays(_END, 60), [400.0] * 60)
    assert sos._spy_return_over(spy, start, end) is None


def test_a_duplicated_spy_date_prices_off_the_last_row():
    """`benchmark_math._observation_before`'s rule: of two rows for one date, the one
    appearing last wins (it reproduces `rows[-1]` on an oldest-first list)."""
    dates = _weekdays(_END, 30)
    spy = _rows(dates, [400.0] * 30) + [{"date": dates[-1], "close": 410.0}]
    assert sos._spy_return_over(spy, date.fromisoformat(dates[0]), _END) == pytest.approx(2.5)


def test_spy_return_over_skips_bad_closes():
    dates = _weekdays(_END, 30)
    spy = _rows(dates, [float("nan"), 0.0, -5.0] + [400.0 + i for i in range(27)])
    assert sos._spy_return_over(spy, date.fromisoformat(dates[1]), _END) is None
    assert sos._spy_return_over(spy, date.fromisoformat(dates[3]), _END) == pytest.approx(
        (426.0 / 400.0 - 1) * 100)


# ── 3. a failed SPY leg is never cached ──────────────────────────────────────

@pytest.mark.asyncio
async def test_a_bundle_without_spy_history_is_served_but_never_kept(monkeypatch):
    from test_stock_overview_event_loop import _service

    svc = _service()
    sos._cache.clear()
    writes = []
    monkeypatch.setattr(svc, "_check_fundamentals_db", lambda t: None)
    monkeypatch.setattr(svc, "_upsert_fundamentals_db", lambda t, d: writes.append(t))
    with_spy = {"on": False}

    async def _fetch(ticker):
        b = {
            "profile": {"companyName": "Joby", "country": "US", "currency": "USD"},
            "stock_historical": [{"date": "2026-12-18", "close": 8.0}],
            "key_metrics": [{"date": "2025-12-31"}],
            "ratios_ttm": [],
            sos._ANSWERED_LISTS_KEY: {"key_metrics", "ratios_ttm"},
        }
        if with_spy["on"]:
            b["spy_historical"] = [{"date": "2026-12-18", "close": 600.0}]
        return b

    monkeypatch.setattr(svc, "_fetch_fundamentals", _fetch)
    bad = await svc._get_fundamentals("JOBY")
    assert bad[sos._FUNDAMENTALS_MISSING_KEY] == ["spy_historical"]
    # Tier 1 is `fundamentals:<T>` (the old `stock_fund…` prefix matched nothing: vacuous).
    assert "fundamentals:JOBY" not in sos._cache, sos._cache.keys()

    sos._cache.clear()
    with_spy["on"] = True
    before = set(sos._fundamentals_write_tasks)
    good = await svc._get_fundamentals("JOBY")
    assert sos._FUNDAMENTALS_MISSING_KEY not in good
    assert "fundamentals:JOBY" in sos._cache, "control: a complete bundle IS kept under that key"
    import asyncio
    # Wait for THIS call's spawned Tier-2 write (a fixed sleep raced the worker thread; the
    # module-level set can hold an earlier test's task on a closed loop).
    await asyncio.gather(*list(sos._fundamentals_write_tasks - before), return_exceptions=True)
    assert writes == ["JOBY"], "only the bundle WITH SPY history reaches Tier 2"
    sos._cache.clear()


# ── 4. no signed zero on the wire ────────────────────────────────────────────

def test_ttm_eps_of_cancelling_quarters_is_a_positive_zero():
    rows = [{"date": d, "epsDiluted": e, "reportedCurrency": "USD"}
            for d, e in (("2026-09-30", -0.03), ("2026-06-30", -0.02),
                         ("2026-03-31", 0.02), ("2025-12-31", 0.03))]
    v = sos._ttm_eps(rows)
    assert v == 0.0 and not _neg_zero(v)


def test_cagr_of_a_hair_below_flat_is_a_positive_zero():
    v = cagr_between(100.0, 99.98, "2021-01-04", "2026-01-05")
    assert v == 0.0 and not _neg_zero(v)
    # A real loss keeps its sign.
    assert cagr_between(100.0, 90.0, "2021-01-04", "2026-01-05") < 0


def test_performance_tiles_never_carry_negative_zero():
    dates = _weekdays(_END, 30)
    stock = _rows(dates, [100.0] * 29 + [99.999])        # −0.001 %
    spy = _rows(dates, [600.0] * 29 + [599.997])         # −0.0005 %
    tile = {p.label: p for p in _svc()._build_performance_periods(stock, spy)}["1 Month"]
    for v in (tile.change_percent, tile.sp_return_percent, tile.vs_market_percent):
        assert v == 0.0 and not _neg_zero(v), tile
    # ...and the JSON the app decodes says 0.0, never -0.0.
    assert "-0.0" not in json.dumps(tile.model_dump())


# ── 5. a half-day ends at 13:00 ──────────────────────────────────────────────

def _bar(day, t, o, h, l):
    return {"date": f"{day} {t}:00", "open": o, "high": h, "low": l, "close": o, "volume": 1}


def _half_day_bars(day):
    return [
        _bar(day, "09:30", 10.0, 10.6, 9.9),
        _bar(day, "12:55", 10.2, 10.5, 10.0),
        _bar(day, "13:00", 10.3, 50.0, 1.0),   # after the 13:00 bell on a half-day
        _bar(day, "16:55", 10.3, 60.0, 0.5),
    ]


def test_a_half_days_after_hours_prints_are_not_its_day_range():
    assert sos._session_ohl_from_bars(_half_day_bars("2026-12-24"), "2026-12-24") == {
        "open": 10.0, "dayHigh": 10.6, "dayLow": 9.9,
    }


def test_a_normal_days_afternoon_still_counts():
    """The twin: on a full day 13:00 is mid-session (16:55 is still after hours)."""
    assert sos._session_ohl_from_bars(_half_day_bars("2026-12-23"), "2026-12-23") == {
        "open": 10.0, "dayHigh": 50.0, "dayLow": 1.0,
    }


def test_a_bar_with_a_malformed_stamp_is_not_a_session_bar():
    bars = [{"date": "2026-12-23 10:00", "open": 99.0, "high": 99.0, "low": 99.0},
            _bar("2026-12-23", "10:00", 10.0, 10.5, 9.5)]
    assert sos._session_ohl_from_bars(bars, "2026-12-23") == {
        "open": 10.0, "dayHigh": 10.5, "dayLow": 9.5,
    }


# ── 6. the OHL cache is keyed on the session it describes ────────────────────

class _OhlFMP:
    def __init__(self, eod=None, bars=None):
        self.eod, self.bars = eod or [], bars or []
        self.eod_calls, self.bar_calls = 0, 0

    async def get_historical_prices(self, symbol, from_date, to_date):
        self.eod_calls += 1
        return self.eod

    async def get_intraday_prices(self, symbol, interval="5min", from_date=None, to_date=None,
                                  extended=False):
        self.bar_calls += 1
        return self.bars


def _clock(monkeypatch, state):
    monkeypatch.setattr(sos, "session_phase", lambda now=None: state["phase"])
    monkeypatch.setattr(sos, "session_trading_date", lambda now=None: state["session"])


@pytest.mark.parametrize("phase, session, want", [
    ("premarket", date(2026, 9, 16), date(2026, 9, 15)),
    ("regular", date(2026, 9, 16), date(2026, 9, 16)),
    ("afterhours", date(2026, 9, 16), date(2026, 9, 16)),
    ("premarket", date(2026, 9, 21), date(2026, 9, 18)),     # Monday → Friday
])
def test_ohl_target_session(monkeypatch, phase, session, want):
    phases = {"premarket": sos.SESSION_PREMARKET, "regular": sos.SESSION_REGULAR,
              "afterhours": sos.SESSION_AFTERHOURS}
    _clock(monkeypatch, {"phase": phases[phase], "session": session})
    assert sos.ohl_target_session() == want


@pytest.mark.asyncio
async def test_a_premarket_range_is_never_served_after_the_open(monkeypatch):
    """Cached at 09:29 (yesterday's range, in pre-market), it used to be served under
    today's labels until its 120 s ran out after the bell."""
    state = {"phase": sos.SESSION_PREMARKET, "session": date(2026, 9, 16)}
    _clock(monkeypatch, state)
    sos._cache.clear()
    fmp = _OhlFMP(
        eod=[{"date": "2026-09-15", "open": 300.0, "high": 301.0, "low": 299.0, "close": 300.5}],
        bars=[_bar("2026-09-16", "09:30", 10.0, 12.0, 9.5)],
    )
    svc = _svc()
    svc.fmp = fmp
    pre = await svc._get_session_ohl("AAPL")
    assert pre == {"open": 300.0, "dayHigh": 301.0, "dayLow": 299.0}
    assert "stock_ohl:AAPL:2026-09-15" in sos._cache

    state["phase"] = sos.SESSION_REGULAR
    live = await svc._get_session_ohl("AAPL", chart_data=[])
    assert live == {"open": 10.0, "dayHigh": 12.0, "dayLow": 9.5}
    assert "stock_ohl:AAPL:2026-09-16" in sos._cache
    sos._cache.clear()


@pytest.mark.asyncio
async def test_a_range_read_across_the_bell_is_served_but_not_cached(monkeypatch):
    state = {"phase": sos.SESSION_PREMARKET, "session": date(2026, 9, 16)}
    _clock(monkeypatch, state)
    sos._cache.clear()

    async def _flips(fmp, ticker, *, bars=None):
        state["phase"] = sos.SESSION_REGULAR      # the bell rings mid-read
        return {"open": 1.0, "dayHigh": 2.0, "dayLow": 0.5}

    monkeypatch.setattr(sos, "session_ohl_for", _flips)
    svc = _svc()
    svc.fmp = _OhlFMP()
    assert await svc._get_session_ohl("AAPL") == {"open": 1.0, "dayHigh": 2.0, "dayLow": 0.5}
    assert not any(str(k).startswith("stock_ohl:AAPL") for k in sos._cache)


# ── 7. the nearest fiscal year, deduped ──────────────────────────────────────

def _est(d, eps, n=None):
    row = {"date": d, "epsAvg": eps}
    if n is not None:
        row["numAnalystsEps"] = n
    return row


def test_the_nearest_year_is_used_when_it_is_in_the_answer():
    rows = [_est("2031-03-31", 333.8), _est("2031-03-31", 328.6), _est("2030-03-31", 293.1),
            _est("2029-03-31", 245.2), _est("2028-03-31", 231.2), _est("2027-03-31", 210.4)]
    assert sos._nearest_forward_eps(rows, "2026-12-21") == 210.4


def test_a_duplicated_nearest_year_takes_the_row_with_more_analysts():
    rows = [_est("2027-03-31", 100.0, n=3), _est("2027-03-31 00:00:00", 120.0, n=9),
            _est("2028-03-31", 150.0, n=20)]
    assert sos._nearest_forward_eps(rows, "2026-12-21") == 120.0


def test_tied_twins_keep_fmps_order_and_an_absent_twin_falls_through():
    tied = [_est("2027-03-31", 100.0, n=5), _est("2027-03-31", 120.0, n=5)]
    assert sos._nearest_forward_eps(tied, "2026-12-21") == 100.0
    absent = [_est("2027-03-31", 0, n=30), _est("2027-03-31", 120.0, n=2)]
    assert sos._nearest_forward_eps(absent, "2026-12-21") == 120.0


@pytest.mark.parametrize("n", [True, "many", float("nan"), None])
def test_a_junk_analyst_count_ranks_last(n):
    rows = [_est("2027-03-31", 100.0, n=n), _est("2027-03-31", 120.0, n=1)]
    assert sos._nearest_forward_eps(rows, "2026-12-21") == 120.0


def test_a_negative_nearest_estimate_is_kept_and_no_estimate_is_none():
    assert sos._nearest_forward_eps([_est("2027-12-31", -4.9)], "2026-12-21") == -4.9
    assert sos._nearest_forward_eps([_est("2027-12-31", 0)], "2026-12-21") is None
    assert sos._nearest_forward_eps([{"date": None, "epsAvg": 5.0}], "2026-12-21") is None
    assert sos._nearest_forward_eps(None, "2026-12-21") is None


def _limit_args(path: Path, func: str) -> list:
    """The `limit=` of every `get_analyst_estimates(...)` call inside `func` (AST, so no
    comment or string can satisfy it)."""
    tree = ast.parse(path.read_text())
    target = next(n for n in ast.walk(tree)
                  if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func)
    out = []
    for node in ast.walk(target):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get_analyst_estimates"):
            out.append(next((k.value for k in node.keywords if k.arg == "limit"), None))
    return out


@pytest.mark.parametrize("path, func", [
    (_APP / "services" / "stock_overview_service.py", "_fetch_fundamentals"),
    (_APP / "api" / "v1" / "endpoints" / "stocks.py", "get_stock_details"),
])
def test_both_forward_pe_readers_ask_for_enough_years(path, func):
    limits = _limit_args(path, func)
    assert limits, f"no get_analyst_estimates call found in {func}"
    for lim in limits:
        if isinstance(lim, ast.Name):
            assert lim.id == "ANALYST_ESTIMATE_ROWS", ast.unparse(lim)
        else:
            assert isinstance(lim, ast.Constant) and lim.value >= 8, ast.unparse(lim)
    assert sos.ANALYST_ESTIMATE_ROWS >= 8


# ── 8 + 14. GET /stocks/{t}: forward P/E currency and an unusable price ──────

class _RouteFMP:
    def __init__(self, profile, est=(), income_q=(), income_raises=None, honour_limit=False):
        self.profile, self.est, self.income_q = profile, list(est), list(income_q)
        self.income_raises, self.honour_limit = income_raises, honour_limit
        self.est_limits = []

    async def get_company_profile(self, ticker):
        return dict(self.profile)

    async def get_shares_float(self, ticker):
        return {}

    async def get_analyst_estimates(self, ticker, period="annual", limit=5):
        self.est_limits.append(limit)
        rows = sorted(self.est, key=lambda r: r["date"], reverse=True)   # FMP: newest first
        return rows[:limit] if self.honour_limit else rows

    async def get_institutional_ownership_summary(self, ticker):
        return []

    async def get_income_statement(self, ticker, period="annual", limit=4):
        if self.income_raises:
            raise self.income_raises
        return list(self.income_q)


class _PlainChange:
    async def with_plain_change(self, row):
        return row


def _route(monkeypatch, fmp):
    from app.api.v1.endpoints import stocks

    async def _no_short(ticker):
        return {}

    async def _no_listing(*a, **k):
        return None

    monkeypatch.setattr(stocks, "get_fmp_client", lambda: fmp)
    monkeypatch.setattr(stocks, "get_short_interest", _no_short)
    monkeypatch.setattr(stocks, "get_price_service", lambda: _PlainChange())
    monkeypatch.setattr(stocks, "get_delisted", _no_listing)
    monkeypatch.setattr(sos, "_utc_today_iso", lambda: "2026-12-21")
    return stocks


def _recorded(sym):
    rec = json.loads(_FIXTURE.read_text())[sym]
    return rec["profile"], rec["analyst_est"], rec["income_quarterly"]


@pytest.mark.asyncio
async def test_an_adr_gets_no_forward_pe_across_two_currencies(monkeypatch):
    """TSM: a USD ADR price over a TWD estimate read 0.84 (the Overview shows ~24)."""
    profile, est, inc = _recorded("TSM")
    stocks = _route(monkeypatch, _RouteFMP(profile, est, inc))
    resp = await stocks.get_stock_details("TSM")
    assert "pe_forward" not in resp
    assert resp["price"] == profile["price"]


@pytest.mark.asyncio
async def test_a_domestic_filer_keeps_its_forward_pe(monkeypatch):
    profile, est, inc = _recorded("AAPL")
    fmp = _RouteFMP(profile, est, inc)
    stocks = _route(monkeypatch, fmp)
    resp = await stocks.get_stock_details("AAPL")
    assert resp["pe_forward"] == round(333.2 / 9.60811, 2) == 34.68
    assert fmp.est_limits == [sos.ANALYST_ESTIMATE_ROWS]


@pytest.mark.asyncio
@pytest.mark.parametrize("income_q, raises", [
    ((), RuntimeError("429")),                 # the statements read failed
    ("garbage", None),                         # not a list
])
async def test_an_unreadable_statement_currency_omits_the_forward_pe(monkeypatch, income_q, raises):
    profile, est, _inc = _recorded("AAPL")
    fmp = _RouteFMP(profile, est, (), income_raises=raises)
    if income_q == "garbage":
        async def _garbage(*a, **k):
            return "garbage"
        fmp.get_income_statement = _garbage
    stocks = _route(monkeypatch, fmp)
    resp = await stocks.get_stock_details("AAPL")
    assert "pe_forward" not in resp
    assert resp["price"] == 333.2, "the profile itself is never failed by this leg"


@pytest.mark.asyncio
async def test_an_unknown_trading_currency_omits_the_forward_pe(monkeypatch):
    profile, est, inc = _recorded("TSM")
    profile = {k: v for k, v in profile.items() if k != "currency"}
    stocks = _route(monkeypatch, _RouteFMP(profile, est, inc))
    assert "pe_forward" not in await stocks.get_stock_details("TSM")


@pytest.mark.asyncio
async def test_the_route_reads_the_nearest_year_past_five_rows(monkeypatch):
    """A filer covered six fiscal years out: FMP's newest-first limit=5 cut the nearest."""
    est = [_est(f"{y}-12-31", eps) for y, eps in
           ((2026, 5.0), (2027, 6.0), (2028, 7.0), (2029, 8.0), (2030, 9.0), (2031, 10.0))]
    profile = {"symbol": "ZZZ", "currency": "USD", "price": 120.0, "exchange": "NASDAQ"}
    inc = [{"date": "2026-09-30", "reportedCurrency": "USD"}]
    stocks = _route(monkeypatch, _RouteFMP(profile, est, inc, honour_limit=True))
    resp = await stocks.get_stock_details("ZZZ")
    assert resp["pe_forward"] == 24.0          # 120 / 5.0 (FY 2026), not 120 / 6.0


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_price", [0, 0.0, -1.0, float("nan"), float("inf"), "abc", None])
async def test_an_unusable_profile_price_is_sent_as_null_with_its_change(monkeypatch, bad_price):
    profile = {"symbol": "HALT", "currency": "USD", "price": bad_price, "change": 0.0,
               "changePercentage": 0.0, "exchange": "NASDAQ", "companyName": "Halted Co"}
    stocks = _route(monkeypatch, _RouteFMP(profile))
    resp = await stocks.get_stock_details("HALT")
    for key in ("price", "change", "changes", "change_percentage", "change_percent"):
        assert resp.get(key) is None, (key, resp.get(key))
    assert "pe_forward" not in resp
    assert resp["company_name"] == "Halted Co"


@pytest.mark.asyncio
async def test_a_real_price_and_change_pass_through(monkeypatch):
    profile = {"symbol": "OKAY", "currency": "USD", "price": 12.5, "change": -0.25,
               "changePercentage": -1.96, "exchange": "NASDAQ"}
    stocks = _route(monkeypatch, _RouteFMP(profile))
    resp = await stocks.get_stock_details("OKAY")
    assert (resp["price"], resp["changes"], resp["change_percent"]) == (12.5, -0.25, -1.96)


# ── 9. Free Float fallback ───────────────────────────────────────────────────

def _free_float(shares_float=None, km=None, quote=None):
    quote = quote or {"price": 10.0, "sharesOutstanding": 1_000_000_000}
    _flat, groups = _svc()._build_key_statistics(
        quote, {}, [km] if km is not None else [], [], 10.0,
        shares_float_data=shares_float, income_quarterly=[],
    )
    return {i.label: i.value for g in groups for i in g.statistics}["Free Float"]


def test_a_near_total_free_float_is_not_rescaled():
    """freeFloat 99.83 → 0.17% insiders → 998.30M floating. The old `< 1 → × 100` read
    0.17 as 17% and printed 830.00M."""
    assert _free_float({"freeFloat": 99.83}) == "998.30M"


@pytest.mark.parametrize("km", [{}, {"insidersPercentage": None}, {"insidersPercentage": 0},
                                {"insidersPercentage": 100}, {"insidersPercentage": True},
                                {"insidersPercentage": float("nan")},
                                {"insidersPercentage": -3}, {"insidersPercentage": "x"}])
def test_an_unknown_insider_share_derives_no_float(km):
    assert _free_float({}, km) == "—"


def test_a_key_metrics_insider_share_is_read_as_a_percent():
    assert _free_float({}, {"insidersPercentage": 2.5}) == "975.00M"


def test_a_reported_float_wins_over_the_derivation():
    assert _free_float({"floatShares": 500_000_000, "freeFloat": 99.83}) == "500.00M"


# ── 10. the Growth fallback carries no verdict ──────────────────────────────

def _growth(inc0=None, inc1=None, cf0=None, cf1=None):
    """The fallback over two fiscal years, newest first as FMP lists them (OVFIN-2: the card
    now reads the annual LISTS, through the Growth chart's own series)."""
    def _rows(new, old):
        return [{"date": "2025-12-31", "fiscalYear": "2025", **(new or {})},
                {"date": "2024-12-31", "fiscalYear": "2024", **(old or {})}]
    return _svc()._build_growth_snapshot(_rows(inc0, inc1), _rows(cf0, cf1))


def test_an_empty_growth_fallback_is_unrated_not_soft():
    card = _growth()
    assert card.rating == 0 and card.weighted_score is None
    assert [m.value for m in card.metrics] == ["—"] * 4


def test_a_tiny_base_does_not_buy_five_stars():
    card = _growth(inc0={"revenue": 367.64, "operatingIncome": 5.0},
                   inc1={"revenue": 1.0, "operatingIncome": 10.0},
                   cf0={"freeCashFlow": 50.0}, cf1={"freeCashFlow": 100.0})
    assert card.metrics[0].value == "+36664.0%"
    assert card.rating == 0 and card.weighted_score is None


@pytest.mark.parametrize("curr, prev", [(None, 100.0), (100.0, None), (100.0, 0),
                                        (float("nan"), 100.0), (True, 100.0), ("x", 5.0)])
def test_a_missing_side_or_zero_base_is_no_growth_not_minus_100(curr, prev):
    card = _growth(inc0={"revenue": curr}, inc1={"revenue": prev})
    assert card.metrics[0].value == "—"


def test_a_revenue_of_exactly_zero_reads_as_the_growth_chart_reads_it():
    """OVFIN-2 (2026-12-22): the fallback prints the Growth chart's own figure, and the chart
    reads a revenue of 0 as a figure (-100%). Only free cash flow treats FMP's exact 0 as its
    zero-fill (`free_cash_flow_reading`)."""
    assert _growth(inc0={"revenue": 0}, inc1={"revenue": 100.0}).metrics[0].value == "-100.0%"
    assert _growth(cf0={"freeCashFlow": 0}, cf1={"freeCashFlow": 100.0}).metrics[2].value == "—"


def test_a_hair_below_flat_prints_plus_zero():
    card = _growth(inc0={"revenue": 99.96}, inc1={"revenue": 100.0})
    assert card.metrics[0].value == "+0.0%"
    assert _growth(inc0={"revenue": 90.0}, inc1={"revenue": 100.0}).metrics[0].value == "-10.0%"


def _card(rating, weighted=None):
    return SnapshotItemResponse(category="Growth", rating=rating, weighted_score=weighted,
                                metrics=[SnapshotMetricResponse(name="Revenue Growth", value="—")])


def test_a_no_values_card_is_shown_unrated_whatever_its_service_sent():
    incomplete = []
    out = sos._settle_snapshot_leg("JOBY", "growth", (_card(2, 2.4), ["no_values"]), incomplete)
    assert out.rating == 0 and out.weighted_score is None
    assert incomplete == [], "no_values is a card's permanent answer, not an outage"


def test_a_rated_card_without_no_values_is_untouched():
    card = _card(4, 3.8)
    assert sos._settle_snapshot_leg("AAPL", "growth", (card, []), []) is card
    unrated = _card(0)
    assert sos._settle_snapshot_leg("AAPL", "growth", (unrated, ["no_values"]), []) is unrated
    incomplete = []
    assert sos._settle_snapshot_leg("AAPL", "growth", (card, ["stale_row"]), incomplete) is card
    assert incomplete == ["growth"]


# ── 11. the Health fallback card ─────────────────────────────────────────────

def _health(fr=None, km=None, **kw):
    item = _svc()._build_health_snapshot({}, {}, {}, fr or {}, km or {}, 0.0,
                                         industry="Software - Infrastructure", ticker="MSFT",
                                         income_quarterly=[], **kw)
    return {m.name: m.value for m in item.metrics}, item


@pytest.mark.parametrize("fr, km, shown", [
    ({"interestCoverageRatio": 12.34}, {}, "12.3x"),       # the /stable name
    ({"interestCoverage": 7.0}, {}, "7.0x"),               # the legacy name, still read
    ({}, {"interestCoverageRatio": 3.21}, "3.2x"),
    ({"interestCoverageRatio": 0.0}, {}, "0.0x"),          # measured zero, not "no data"
    ({"interestCoverageRatio": -0.04}, {}, "0.0x"),        # never "-0.0x"
    ({"interestCoverageRatio": -2.5}, {}, "-2.5x"),
    ({"interestCoverageRatio": float("nan")}, {"interestCoverageRatio": 4.0}, "4.0x"),
    ({"interestCoverageRatio": True}, {}, "—"),
    ({}, {}, "—"),
])
def test_interest_coverage_reads_the_stable_name_and_shows_a_measured_zero(fr, km, shown):
    rows, _ = _health(fr, km)
    assert rows["Interest Coverage"] == shown


@pytest.mark.parametrize("z, shown, rating", [
    (1.84, "1.84", 3), (1.8, "1.80", 2), (3.0, "3.00", 4), (3.01, "3.01", 5),
    (0.0, "0.00", 1), (-1.234, "-1.23", 1),
])
def test_altman_z_is_printed_and_zoned_at_two_decimals(monkeypatch, z, shown, rating):
    from app.services import health_check_service as hcs
    from app.services.health_snapshot_service import _zscore_rating

    seen = {}

    def _fake_z(bs, inc, mcap, *, ndigits=1, sector="", industry=""):
        seen["ndigits"] = ndigits
        return z

    monkeypatch.setattr(hcs, "_compute_z_score", _fake_z)
    rows, item = _health()
    assert seen["ndigits"] == 2
    assert rows["Altman Z-Score"] == shown
    assert item.rating == rating == _zscore_rating(z)


def test_no_z_score_leaves_the_card_unrated(monkeypatch):
    from app.services import health_check_service as hcs

    monkeypatch.setattr(hcs, "_compute_z_score", lambda *a, **k: None)
    rows, item = _health()
    assert rows["Altman Z-Score"] == "—" and item.rating == 0


# ── 12. "People Also Check" stays six long ───────────────────────────────────

class _Peers:
    def __init__(self, peers):
        self.peers = peers

    async def get_stock_peers(self, ticker):
        return self.peers


class _Quotes:
    def __init__(self, rows):
        self.rows, self.asked = rows, []

    async def get_quotes_list(self, symbols):
        self.asked.append(list(symbols))
        return [self.rows[s] for s in symbols if s in self.rows]


def _q(sym, price=10.0, chg=1.0):
    return {"symbol": sym, "name": sym, "price": price, "changePercentage": chg}


@pytest.mark.asyncio
async def test_unpriced_peers_are_replaced_from_the_spares():
    peers = ["msft", "MSFT", "AAPL", "GOOGL", "META", "AMZN", "NVDA", "ORCL", "CRM", "ADBE",
             "IBM", "INTC", None, 7, ""]
    rows = {s: _q(s) for s in ("MSFT", "AMZN", "NVDA", "ORCL", "CRM", "ADBE", "IBM", "INTC")}
    rows["GOOGL"] = _q("GOOGL", price=None)          # no usable price
    rows["META"] = _q("META", chg=None)              # no day change
    svc = _svc()
    svc.fmp, svc.price = _Peers(peers), _Quotes(rows)
    out = await svc._build_related_tickers("AAPL")
    assert [r.symbol for r in out] == ["MSFT", "AMZN", "NVDA", "ORCL", "CRM", "ADBE"]
    asked = svc.price.asked[0]
    assert len(asked) <= 8 and len(set(asked)) == len(asked) and "AAPL" not in asked


@pytest.mark.asyncio
@pytest.mark.parametrize("peers", [[], None, "MSFT", ["AAPL", "aapl"]])
async def test_no_usable_peers_asks_for_no_prices(peers):
    svc = _svc()
    svc.fmp, svc.price = _Peers(peers), _Quotes({})
    assert await svc._build_related_tickers("AAPL") == []
    assert svc.price.asked == []


@pytest.mark.asyncio
async def test_a_short_peer_list_is_not_padded():
    svc = _svc()
    svc.fmp, svc.price = _Peers(["MSFT", "ORCL"]), _Quotes({"MSFT": _q("MSFT"), "ORCL": _q("ORCL")})
    assert [r.symbol for r in await svc._build_related_tickers("AAPL")] == ["MSFT", "ORCL"]


# ── 13. a failed chart keeps the overview ────────────────────────────────────

def _overview_key() -> str:
    # The key carries the Open / Day High / Day Low session since the final review of
    # 2026-12-22 (`overview_cache_key`); read at assert time, never at import.
    return sos.overview_cache_key("ORCL", "1D", "5min", False)


@pytest.mark.asyncio
async def test_a_failed_chart_serves_the_overview_marked_incomplete(monkeypatch):
    from test_stock_overview_cold_path import _priced
    from test_stock_overview_event_loop import _service

    svc = _service()
    _priced(monkeypatch, svc)

    async def _vol(ticker, chart_range, interval, extended_hours, **kwargs):
        return {"quote": {"price": 300.0}, "chart_data": [], "chart_failed": True}

    monkeypatch.setattr(svc, "_get_volatile", _vol)
    resp = await svc.get_overview("ORCL", "1D", "5min", False)
    assert resp.incomplete_sections == ["chart"]
    assert resp.chart_data == []
    assert sos._cache_get(_overview_key(), ttl=sos._VOLATILE_TTL) is None
    sos._cache.clear()


@pytest.mark.asyncio
async def test_the_volatile_leg_degrades_only_the_chart_and_says_so(monkeypatch, caplog):
    from test_stock_overview_event_loop import _service

    svc = _service()

    class _Quote:
        async def get_quote(self, ticker):
            return {"price": 42.0}

    async def _bad_chart(fmp, ticker, chart_range, interval, extended_hours=False):
        raise RuntimeError("429 on historical-chart/5min")

    monkeypatch.setattr(sos, "price_source", lambda *a, **k: _Quote())
    monkeypatch.setattr("app.services.chart_helper.fetch_chart_data", _bad_chart)
    with caplog.at_level("WARNING"):
        out = await svc._get_volatile("ORCL", "1D", None, False)
    assert out == {"quote": {"price": 42.0}, "chart_data": [], "chart_failed": True}
    assert any("[overview-chart-unavailable] ORCL" in r.getMessage() for r in caplog.records)

    async def _good_chart(fmp, ticker, chart_range, interval, extended_hours=False):
        return [{"date": "2026-12-21 09:30:00", "close": 42.0}]

    monkeypatch.setattr("app.services.chart_helper.fetch_chart_data", _good_chart)
    ok = await svc._get_volatile("ORCL", "1D", None, False)
    assert "chart_failed" not in ok and ok["chart_data"]


class _Abort(BaseException):
    """A non-`Exception` BaseException, as KeyboardInterrupt and SystemExit are."""


@pytest.mark.asyncio
@pytest.mark.parametrize("make_exc, fast_only", [
    (lambda: RuntimeError("429 on historical-chart/5min"), True),  # the core path folds the leg
    (lambda: __import__("asyncio").CancelledError(), False),       # a cancellation stays one
    (_Abort, False),                                               # never "degraded" to no bars
])
async def test_the_full_path_degrades_only_an_ordinary_chart_failure(monkeypatch, make_exc, fast_only):
    from test_stock_overview_event_loop import _service

    svc = _service()
    exc = make_exc()

    class _Quote:
        async def get_quote(self, ticker):
            return {"price": 42.0}

    async def _chart(fmp, ticker, chart_range, interval, extended_hours=False):
        raise exc

    monkeypatch.setattr(sos, "price_source", lambda *a, **k: _Quote())
    monkeypatch.setattr("app.services.chart_helper.fetch_chart_data", _chart)
    with pytest.raises(type(exc)):
        await svc._get_volatile("ORCL", "1D", None, False, fast_only=fast_only)
