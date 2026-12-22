"""Commodity Overview deep check (2026-12-21, cluster B6) — outliers and degraded paths.

Seven confirmed defects on the Gold / Silver / Platinum / Palladium / WTI / Henry Hub
Overview, each pinned here with the outlier inputs that broke it:

1. Performance windows measured N-1 sessions (``historical[-N]``) where the stock / ETF /
   index screens measure N (``prices[-(N + 1)]``): Gold (GLD's price) and the GLD ETF screen
   disagreed by one session's move on every tile.
2. Labels were "1M"…"10Y" with no S&P line; every sibling says "1 Month"…"10 Years" and the
   stock / ETF / crypto tiles carry "S&P: …". The S&P leg is anchored by DATE, because a FRED
   series (WTI, Henry Hub) ends ~5 business days before SPY.
3. The derived bundle bakes in YTD but was keyed only by close cycle: built Dec 31 after
   18:00 ET, it served last year's whole return under "YTD" until Jan 1 18:00 ET.
4. "Avg. Volume (30D)" printed the profile's `averageVolume` (the field the stock screen
   calls "(3M)"); the measured 30-session mean was only a fallback.
5. A closed metal screen never named its close ("Closed Dec 18, 4:00 PM EST").
6. The session Open/High/Low cache key ignored which session it describes, so a pre-market
   (previous-day) range was served under the live badge after 09:30.
7. A failed SPY read was persisted into the derived bundle (no S&P anywhere until the next
   close cycle), and a return in (−0.005 %, 0) rounded to −0.0 ("+-0.00%" in green).

Hermetic: no FMP, no Supabase — every upstream is a stub on the instance or the module.
"""
from __future__ import annotations

import json
import logging
import math
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.services import commodity_service as M
from app.services import etf_service as E
from app.services import stock_overview_service as sos
from app.services.chart_helper import ytd_return
from app.utils import market_hours as mh

_WINDOWS = [
    ("1 Month", 21), ("3 Months", 63), ("6 Months", 126), ("1 Year", 252),
    ("3 Years", 756), ("5 Years", 1260), ("10 Years", 2520),
]
_ALL_LABELS = {lbl for lbl, _ in _WINDOWS} | {"YTD"}
# Mid-December 2026, ET afternoon: every series below ends on or before Dec 18.
_NOW = datetime(2026, 12, 19, 20, 0, tzinfo=timezone.utc)


# ── helpers ──────────────────────────────────────────────────────────────────


def _bdays(n: int, end: date = date(2026, 12, 18)) -> list:
    """``n`` weekdays ending at ``end``, oldest first (distinct, strictly increasing)."""
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return list(reversed(out))


def _series(days, close) -> list:
    return [{"date": d.isoformat(), "close": float(close(i))} for i, d in enumerate(days)]


def _svc() -> M.CommodityService:
    return M.CommodityService.__new__(M.CommodityService)


def _perf(hist, **kw) -> dict:
    return {p.label: p for p in _svc()._build_performance(hist, **kw)}


def _gold(n=3000):
    days = _bdays(n)
    return days, _series(days, lambda i: 100.0 * 1.001 ** i + (i % 7))


def _spy(days):
    return _series(days, lambda i: 200.0 * 1.0004 ** i + 3.0 * ((i * 7) % 11))


# ── 1. the window measures N sessions, like every sibling screen ─────────────


def test_every_window_measures_n_sessions_like_the_etf_screen():
    _, hist = _gold()
    got = _perf(hist, now=_NOW)
    for label, n in _WINDOWS:
        assert got[label].change_percent == round(E._compute_return(hist, n), 2), label
        # …and that is hist[-(n + 1)], not the old hist[-n] (a different number here).
        old = (hist[-1]["close"] / hist[-n]["close"] - 1) * 100
        assert got[label].change_percent != round(old, 2), f"{label}: still N-1 sessions"


@pytest.mark.parametrize("label, n", _WINDOWS)
def test_a_history_of_exactly_n_rows_has_no_n_session_tile(label, n):
    """With exactly ``n`` rows the window cannot start ``n`` sessions back: the tile is
    OMITTED (the siblings' `len <= days` guard), never a one-session-short figure."""
    _, hist = _gold(n + 1)
    assert label not in _perf(hist[-n:])
    tile = _perf(hist)[label]
    assert tile.change_percent == pytest.approx(
        round((hist[-1]["close"] / hist[0]["close"] - 1) * 100, 2)
    )


def test_an_overflowing_window_is_omitted_never_infinite():
    """A near-zero anchor under a huge last close overflows to inf — skip, never NaN/inf
    into a JSON body (Starlette's allow_nan=False 500s the whole screen)."""
    _, hist = _gold(300)
    hist[-22]["close"] = 1e-300
    hist[-1]["close"] = 1e300
    got = _perf(hist)
    assert "1 Month" not in got
    assert all(math.isfinite(p.change_percent) for p in got.values())


# ── 2. the sibling screens' labels, and a date-anchored S&P line per tile ─────


def test_labels_are_the_sibling_screens_style():
    _, hist = _gold()
    got = _perf(hist, now=_NOW, spy_hist=_spy(_gold()[0]))
    assert set(got) == _ALL_LABELS
    assert not {"1M", "3M", "6M", "1Y", "3Y", "5Y", "10Y"} & set(got), "short labels are back"
    etf_labels = {
        p.label for p in object.__new__(E.ETFService)._build_performance_periods(hist, hist)
    }
    assert etf_labels - {"YTD"} <= set(got), "a label the ETF screen uses is spelled differently"
    # The commodity's two extra windows are kept (dropping them removes data).
    assert {"3 Months", "6 Months"} <= set(got)


def test_same_dates_sp_line_matches_the_etf_screens_comparison():
    """A metal fund trades the same sessions as SPY: the date-anchored S&P leg must equal
    the ETF screen's row-count `_compute_return` on the same SPY series."""
    days, hist = _gold()
    spy = _spy(days)
    got = _perf(hist, now=_NOW, spy_hist=spy)
    for label, n in _WINDOWS:
        sp = E._compute_return(spy, n)
        own = E._compute_return(hist, n)
        assert got[label].sp_return_percent == round(sp, 2), label
        assert got[label].vs_market_percent == round(own - sp, 2), label
        # The stock / ETF tiles' word: "S&P: +x%", never the schema's longer "S&P 500".
        assert got[label].benchmark_label == "S&P"
    assert got["YTD"].sp_return_percent == round(ytd_return(spy, _NOW), 2)


# The stock / ETF tiles' S&P word comes from the iOS `PerformancePeriod` initializer's
# default (the ETF mapper passes no label; the stock mapper falls back to "S&P").
_TICKER_MODELS = (Path(__file__).resolve().parents[2]
                  / "frontend/ios/ios/Models/TickerDetailModels.swift")


def _strip_swift_comments(src: str) -> str:
    """Drop `//` and `/* */` comments, leaving string literals (and their `//`) intact."""
    out, i, n, in_str = [], 0, len(src), False
    while i < n:
        c = src[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            in_str = c != '"'
            i += 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        in_str = c == '"'
        out.append(c)
        i += 1
    return "".join(out)


def _swift_block(src: str, header: str) -> str:
    """The brace-bounded body that follows ``header`` (asserted present, exactly once)."""
    assert src.count(header) == 1, f"{header!r} not found exactly once"
    start = src.index("{", src.index(header))
    depth = 0
    for k in range(start, len(src)):
        depth += {"{": 1, "}": -1}.get(src[k], 0)
        if depth == 0:
            return src[start:k + 1]
    raise AssertionError(f"{header!r}: unbalanced braces")


def _ios_tile_benchmark_default(src: str):
    """The `benchmarkLabel` default of `PerformancePeriod.init`, or None when there is none
    in CODE (a default left only in a comment does not count)."""
    body = _swift_block(_strip_swift_comments(src), "struct PerformancePeriod: Identifiable")
    hit = re.search(r'\binit\([^)]*\bbenchmarkLabel:\s*String\s*=\s*"([^"]*)"', body)
    return hit.group(1) if hit else None


def test_every_tile_names_the_sp_line_like_the_stock_and_etf_tiles():
    """All eight tiles, YTD included, carry the stock / ETF word "S&P" — the iOS sibling
    default — so the line reads "S&P: +x%", never "S&P 500: +x%" (which wraps a three-digit
    return onto two lines in the small phone's three-column tile)."""
    days, hist = _gold()
    got = _perf(hist, now=_NOW, spy_hist=_spy(days))
    assert set(got) == _ALL_LABELS
    assert {p.benchmark_label for p in got.values()} == {"S&P"}
    assert M._PERFORMANCE_BENCHMARK_LABEL == _ios_tile_benchmark_default(
        _TICKER_MODELS.read_text(encoding="utf-8")
    ), "the metal's S&P line no longer reads like the stock / ETF tiles' line"


def test_a_tile_with_no_sp_line_still_says_s_and_p_and_never_prints_one():
    """No SPY at all: the label is still set, but `sp_return_percent` / `vs_market_percent`
    are None, so the client prints no S&P line rather than "S&P: +0.0%"."""
    _, hist = _gold()
    for p in _perf(hist, now=_NOW).values():
        assert p.benchmark_label == "S&P"
        assert p.sp_return_percent is None and p.vs_market_percent is None


@pytest.mark.asyncio
async def test_the_label_survives_the_persisted_bundle_round_trip(monkeypatch):
    """The derived bundle stores `model_dump()` rows; the detail rehydrates them with
    `PerformancePeriodResponse(**row)`. The word must survive that trip (and the wire)."""
    days, hist = _gold(400)
    derived = _svc()._derive_from_history(hist, _spy(days), now=_NOW)
    assert {r["benchmark_label"] for r in derived["performance_periods"]} == {"S&P"}
    _, resp = await _detail(monkeypatch, quote=_QUOTE,
                            derived=json.loads(json.dumps(derived)))
    body = json.loads(resp.model_dump_json())
    assert body["performance_periods"], "the tiles were dropped on rehydration"
    assert {r["benchmark_label"] for r in body["performance_periods"]} == {"S&P"}


@pytest.mark.parametrize("swift, expected", [
    ('struct PerformancePeriod: Identifiable {\n'
     '    init(label: String, benchmarkLabel: String = "S&P") { }\n}', "S&P"),
    # A default that survives only in a comment is no default: the scan must say so.
    ('struct PerformancePeriod: Identifiable {\n'
     '    // init(label: String, benchmarkLabel: String = "S&P") { }\n'
     '    init(label: String, benchmarkLabel: String) { }\n}', None),
    ('struct PerformancePeriod: Identifiable {\n'
     '    /* benchmarkLabel: String = "S&P" */\n'
     '    init(label: String, benchmarkLabel: String = "S&P 500") { }\n}', "S&P 500"),
    # A "//" inside a string literal is not a comment.
    ('struct PerformancePeriod: Identifiable {\n'
     '    let u = "https://x"\n'
     '    init(label: String, benchmarkLabel: String = "S&P") { }\n}', "S&P"),
])
def test_the_ios_default_scan_reads_code_not_comments(swift, expected):
    assert _ios_tile_benchmark_default(swift) == expected


def test_a_fred_series_lagging_spy_compares_its_own_dates():
    """WTI ends ~5 business days before SPY. The S&P leg must run between SPY's closes on the
    commodity's own start and end dates — never `spy[-22]..spy[-1]`, a different month."""
    days = _bdays(3000)
    spy = _spy(days)
    cdays = days[:-5]
    crude = _series(cdays, lambda i: 60.0 + 10.0 * math.sin(i / 40.0) + i * 0.01)
    by_day = {r["date"]: r["close"] for r in spy}
    got = _perf(crude, now=_NOW, spy_hist=spy)
    for label, n in _WINDOWS:
        start, end = cdays[-(n + 1)].isoformat(), cdays[-1].isoformat()
        expected = round(((by_day[end] - by_day[start]) / by_day[start]) * 100, 2)
        assert got[label].sp_return_percent == expected, label
    # Non-vacuous: the row-count anchor would have said something else.
    assert got["1 Month"].sp_return_percent != round(E._compute_return(spy, 21), 2)
    spy_upto = [r for r in spy if r["date"] <= cdays[-1].isoformat()]
    assert got["YTD"].sp_return_percent == round(ytd_return(spy_upto, _NOW), 2)


@pytest.mark.parametrize("spy", [None, []])
def test_no_spy_series_means_no_sp_line_but_every_tile_stays(spy):
    _, hist = _gold()
    plain = _perf(hist, now=_NOW)
    got = _perf(hist, now=_NOW, spy_hist=spy)
    assert set(got) == _ALL_LABELS
    for label, p in got.items():
        assert p.sp_return_percent is None and p.vs_market_percent is None, label
        assert p.change_percent == plain[label].change_percent


def test_spy_shorter_than_the_window_drops_only_that_tiles_sp_line():
    days, hist = _gold()
    spy = _spy(days)[-800:]       # ~3.2 years of SPY under ~11.5 years of gold
    got = _perf(hist, now=_NOW, spy_hist=spy)
    assert got["1 Year"].sp_return_percent is not None
    assert got["3 Years"].sp_return_percent is not None
    for label in ("5 Years", "10 Years"):
        assert got[label].sp_return_percent is None and got[label].vs_market_percent is None
        assert got[label].change_percent is not None, "the commodity's own tile must stay"


def test_a_spy_hole_wider_than_a_week_refuses_the_anchor():
    """SPY missing every close in the 10 days up to the 1 Month start: the nearest earlier
    close is more than `_SP_ANCHOR_MAX_GAP_DAYS` away — a different window, so None."""
    days, hist = _gold()
    start = days[-22]
    spy = [r for r in _spy(days)
           if not (start - timedelta(days=10) < date.fromisoformat(r["date"]) <= start)]
    got = _perf(hist, now=_NOW, spy_hist=spy)
    assert got["1 Month"].sp_return_percent is None
    assert got["1 Month"].vs_market_percent is None
    assert got["1 Year"].sp_return_percent is not None, "only the unanchored tile goes"


def test_a_one_day_spy_hole_uses_the_previous_session():
    """A holiday-sized hole (SPY shut, the commodity printed) is inside the tolerance: the
    previous SPY close is the honest anchor."""
    days, hist = _gold()
    spy = _spy(days)
    start = days[-22].isoformat()
    by_day = {r["date"]: r["close"] for r in spy}
    prev = days[-23].isoformat()
    spy = [r for r in spy if r["date"] != start]
    got = _perf(hist, now=_NOW, spy_hist=spy)
    e, s0 = by_day[days[-1].isoformat()], by_day[prev]
    expected = round(((e - s0) / s0) * 100, 2)
    assert got["1 Month"].sp_return_percent == expected


def test_malformed_and_unsorted_spy_rows_are_skipped_not_counted():
    days, hist = _gold()
    clean = _perf(hist, now=_NOW, spy_hist=_spy(days))
    dirty = _spy(days)
    dirty = dirty[1500:] + dirty[:1500]                 # unsorted
    dirty += [None, "garbage", {"date": None, "close": 5.0}, {"date": "bad", "close": 5.0},
              {"date": "2026-12-18", "close": float("nan")},
              {"date": "2026-12-18", "close": 0.0},
              {"date": "2026-12-18", "close": -4.0}]
    got = _perf(hist, now=_NOW, spy_hist=dirty)
    for label, p in got.items():
        assert p.sp_return_percent == clean[label].sp_return_percent, label
        assert p.sp_return_percent is None or math.isfinite(p.sp_return_percent)


def test_an_undated_commodity_end_row_drops_every_sp_line_not_the_tiles():
    _, hist = _gold()
    hist[-1] = {"close": hist[-1]["close"]}             # date lost upstream
    got = _perf(hist, spy_hist=_spy(_gold()[0]))
    assert got and all(p.sp_return_percent is None for p in got.values())


def test_a_spy_series_that_stops_weeks_early_anchors_no_tile_not_even_ytd():
    """SPY's last close two and a half weeks before the commodity's: every S&P leg would
    end on a different day than the commodity's, YTD included — so none is printed."""
    days, hist = _gold()
    spy = [r for r in _spy(days) if r["date"] <= "2026-12-01"]
    got = _perf(hist, now=_NOW, spy_hist=spy)
    assert set(got) == _ALL_LABELS
    for label, p in got.items():
        assert p.sp_return_percent is None and p.vs_market_percent is None, label


def test_a_window_inside_one_spy_session_is_no_window_not_a_flat_zero():
    """Both ends resolving to the SAME SPY close (sparse or duplicated commodity dates) is
    not a measured 0.00 % — it is no comparison at all."""
    series = M._dated_close_series([{"date": "2026-01-02", "close": 100.0},
                                    {"date": "2026-01-20", "close": 110.0}])
    assert M._sp_window_return(series, date(2026, 1, 3), date(2026, 1, 5)) is None
    assert M._sp_window_return(series, date(2026, 1, 5), date(2026, 1, 5)) is None
    assert M._sp_window_return(series, date(2026, 1, 9), date(2026, 1, 3)) is None
    assert M._sp_window_return(series, None, date(2026, 1, 20)) is None
    assert M._sp_window_return(series, date(2026, 1, 2), date(2026, 1, 20)) == 10.0
    assert M._sp_window_return(([], []), date(2026, 1, 2), date(2026, 1, 20)) is None


# ── 7b. signed zero ──────────────────────────────────────────────────────────


def test_a_sub_half_basis_point_loss_is_plus_zero_not_minus_zero():
    """400.01 → 400.00 is −0.0025 %; `round` gives −0.0, which printed "+-0.00%" in green."""
    days = _bdays(300)
    hist = _series(days, lambda i: 400.0)
    hist[-22]["close"] = 400.01
    spy = _series(days, lambda i: 100.0)               # flat: vs_market = −0.0025 too
    tile = _perf(hist, spy_hist=spy)["1 Month"]
    assert tile.change_percent == 0.0
    assert math.copysign(1.0, tile.change_percent) == 1.0
    assert math.copysign(1.0, tile.vs_market_percent) == 1.0
    assert math.copysign(1.0, tile.sp_return_percent) == 1.0
    assert "-0.0" not in tile.model_dump_json()


def test_a_real_small_loss_keeps_its_sign():
    """Control: the collapse is for −0.0 only — a loss that survives rounding stays negative."""
    days = _bdays(300)
    hist = _series(days, lambda i: 400.0)
    hist[-22]["close"] = 404.0
    assert _perf(hist)["1 Month"].change_percent == round((400 / 404 - 1) * 100, 2) < 0


# ── 3. YTD across New Year: the ET year is part of both derived keys ─────────


class _Clock:
    t = datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc)


def _freeze(monkeypatch, cycle_start: datetime) -> None:
    class _Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return _Clock.t.astimezone(tz) if tz else _Clock.t.replace(tzinfo=None)

    monkeypatch.setattr(M, "datetime", _Now)
    monkeypatch.setattr(M.time, "time", lambda: _Clock.t.timestamp())
    monkeypatch.setattr(M, "current_close_cycle_start", lambda now=None: cycle_start)


def _year_end_rows():
    days = [d for d in _bdays(600, end=date(2026, 12, 31))]
    gold = _series(days, lambda i: 100.0 if days[i].year < 2026 else 130.0)
    spy = _series(days, lambda i: 200.0)
    return gold, spy


@pytest.mark.asyncio
async def test_new_years_day_never_serves_last_years_ytd(monkeypatch):
    """Dec 31 2026 18:30 ET builds the bundle (YTD = all of 2026, +30 %). Jan 1 2027 is a
    Friday, so the close cycle that began Dec 31 18:00 ET runs to Jan 1 18:00 ET; the
    Tier-2 row is "fresh" all morning. The year in the key is what refuses it."""
    M._cache.clear()
    M._inflight.clear()
    store: dict = {}
    reads: list = []

    # A plain dict models `_tier2_get` with `_tier2_is_fresh` True — which it is here: the
    # cycle start is the same instant on both days.
    def _get(key):
        reads.append(key)
        return store.get(key)

    monkeypatch.setattr(M.CommodityService, "_tier2_get", staticmethod(_get))
    monkeypatch.setattr(M.CommodityService, "_tier2_put",
                        staticmethod(lambda k, sym, cat, payload: store.__setitem__(k, payload)))
    gold, spy = _year_end_rows()
    svc = _svc()

    async def _hist(sym):
        return list(gold)

    async def _spy_hist():
        return list(spy)

    monkeypatch.setattr(svc, "_get_history", _hist)
    monkeypatch.setattr(svc, "_get_spy_history", _spy_hist)
    _freeze(monkeypatch, datetime(2026, 12, 31, 23, 0, tzinfo=timezone.utc))

    _Clock.t = datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc)   # Dec 31, 18:30 ET
    dec31 = await svc._get_derived("GCUSD")
    ytd = {r["label"]: r for r in dec31["performance_periods"]}["YTD"]
    assert ytd["change_percent"] == pytest.approx(30.0)
    written = [k for k in store if k.endswith(":derived")]
    assert written and all(":2026:" in k for k in written), written

    reads.clear()
    _Clock.t = datetime(2027, 1, 1, 15, 0, tzinfo=timezone.utc)      # Jan 1, 10:00 ET
    jan1 = await svc._get_derived("GCUSD")
    ytd = {r["label"]: r for r in jan1["performance_periods"]}["YTD"]
    assert ytd["change_percent"] == 0.0, "last year's return was served under YTD"
    assert reads and all(":2027:" in k for k in reads), f"read a 2026 row: {reads}"
    assert any(":2027:" in k for k in store), "the new year's bundle was not persisted"


@pytest.mark.asyncio
async def test_the_in_memory_tier_also_turns_over_at_midnight_et(monkeypatch):
    """Tier 1 alone: viewed at 00:30 ET on Jan 1, the Dec 31 18:30 entry is 6 h old (inside
    its 12 h TTL) and inside the close cycle — only the year in the key refuses it."""
    M._cache.clear()
    M._inflight.clear()
    monkeypatch.setattr(M.CommodityService, "_tier2_get", staticmethod(lambda k: None))
    monkeypatch.setattr(M.CommodityService, "_tier2_put", staticmethod(lambda *a: None))
    gold, spy = _year_end_rows()
    svc = _svc()

    async def _hist(sym):
        return list(gold)

    async def _spy_hist():
        return list(spy)

    monkeypatch.setattr(svc, "_get_history", _hist)
    monkeypatch.setattr(svc, "_get_spy_history", _spy_hist)
    _freeze(monkeypatch, datetime(2026, 12, 31, 23, 0, tzinfo=timezone.utc))

    _Clock.t = datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc)   # Dec 31, 18:30 ET
    await svc._get_derived("GCUSD")
    _Clock.t = datetime(2027, 1, 1, 5, 30, tzinfo=timezone.utc)      # Jan 1, 00:30 ET
    jan1 = await svc._get_derived("GCUSD")
    ytd = {r["label"]: r for r in jan1["performance_periods"]}["YTD"]
    assert ytd["change_percent"] == 0.0, "Tier 1 served last year's YTD after midnight ET"


@pytest.mark.asyncio
async def test_the_year_key_uses_the_et_year_not_utc(monkeypatch):
    """Dec 31 19:30 ET is already Jan 1 in UTC: still the 2026 bundle (YTD of 2026)."""
    M._cache.clear()
    M._inflight.clear()
    reads: list = []
    monkeypatch.setattr(M.CommodityService, "_tier2_get",
                        staticmethod(lambda k: reads.append(k)))
    monkeypatch.setattr(M.CommodityService, "_tier2_put", staticmethod(lambda *a: None))
    gold, spy = _year_end_rows()
    svc = _svc()

    async def _hist(sym):
        return list(gold)

    async def _spy_hist():
        return list(spy)

    monkeypatch.setattr(svc, "_get_history", _hist)
    monkeypatch.setattr(svc, "_get_spy_history", _spy_hist)
    _freeze(monkeypatch, datetime(2026, 12, 31, 23, 0, tzinfo=timezone.utc))
    _Clock.t = datetime(2027, 1, 1, 0, 30, tzinfo=timezone.utc)
    derived = await svc._get_derived("GCUSD")
    assert reads == [f"GCUSD:{M._DERIVED_SHAPE}:2026:derived"]
    ytd = {r["label"]: r for r in derived["performance_periods"]}["YTD"]
    assert ytd["change_percent"] == pytest.approx(30.0)


# ── 7a. a derived bundle without SPY is never pinned ─────────────────────────


def _settled_rows(n=400):
    return _series(_bdays(n, end=date(2026, 12, 10)), lambda i: 100.0 + i * 0.1)


async def _derived_with_spy(monkeypatch, spy_rows):
    M._cache.clear()
    M._inflight.clear()
    puts: list = []
    monkeypatch.setattr(M.CommodityService, "_tier2_get", staticmethod(lambda k: None))
    monkeypatch.setattr(M.CommodityService, "_tier2_put",
                        staticmethod(lambda k, sym, cat, payload: puts.append((k, cat))))
    svc = _svc()
    rows = _settled_rows()

    async def _hist(sym):
        return list(rows)

    async def _spy_hist():
        return list(spy_rows)

    monkeypatch.setattr(svc, "_get_history", _hist)
    monkeypatch.setattr(svc, "_get_spy_history", _spy_hist)
    derived = await svc._get_derived("GCUSD")
    entries = {k: v for k, v in M._cache.items() if k.startswith("com:derived:")}
    return derived, puts, entries


@pytest.mark.asyncio
async def test_a_failed_spy_read_is_kept_briefly_in_memory_and_never_persisted(
    monkeypatch, caplog,
):
    with caplog.at_level(logging.WARNING, logger=M.logger.name):
        derived, puts, entries = await _derived_with_spy(monkeypatch, [])
    assert derived["last_close"] is not None, "the commodity's own figures still render"
    assert puts == [], f"a benchmark-less bundle was persisted: {puts}"
    assert len(entries) == 1
    (_ts, _value, ttl), = entries.values()
    assert ttl == M._DERIVED_NO_BENCHMARK_TTL <= 300
    assert any("GCUSD" in r.getMessage() and "S&P" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_control_a_bundle_with_spy_is_persisted_for_the_close_cycle(monkeypatch):
    derived, puts, entries = await _derived_with_spy(monkeypatch, _settled_rows(600))
    assert [cat for _, cat in puts] == ["derived"]
    (_ts, _value, ttl), = entries.values()
    assert ttl == M._DERIVED_TTL
    assert any(r.get("sp_return_percent") is not None for r in derived["performance_periods"])


# ── 4. the "(30D)" label only over a measured 30-session mean ────────────────


async def _detail(monkeypatch, *, quote: dict, derived: dict, symbol: str = "GC"):
    M._cache.clear()
    M._inflight.clear()
    svc = _svc()

    async def _q(sym):
        return dict(quote)

    async def _d(sym):
        return dict(derived)

    async def _c(sym, rng, interval, *a, **k):
        return []

    async def _r(root, related):
        return []

    async def _o(sym):
        return {}

    monkeypatch.setattr(svc, "_get_quote", _q)
    monkeypatch.setattr(svc, "_get_derived", _d)
    monkeypatch.setattr(svc, "_get_chart", _c)
    monkeypatch.setattr(svc, "_get_related", _r)
    monkeypatch.setattr(svc, "_get_session_ohl", _o)
    return svc, await svc._build_commodity_detail(symbol, chart_range="3M", interval=None)


def _stats(resp) -> dict:
    return {s.label: s.value for g in resp.key_statistics_groups for s in g.statistics}


_QUOTE = {"price": 382.76, "change": 1.92, "changePercentage": 0.5, "previousClose": 380.84}


@pytest.mark.asyncio
async def test_the_measured_mean_wins_over_the_profile_figure(monkeypatch):
    _, resp = await _detail(monkeypatch, quote={**_QUOTE, "avgVolume": 9_000_000},
                            derived={"avg_volume_30d": 5_000_000})
    stats = _stats(resp)
    assert stats["Avg. Volume (30D)"] == "5.0M"
    assert "Avg. Volume" not in stats


@pytest.mark.parametrize("measured", [None, 0, float("nan"), -5.0, "garbage"])
@pytest.mark.asyncio
async def test_the_profile_fallback_never_wears_the_30d_label(monkeypatch, measured):
    _, resp = await _detail(monkeypatch, quote={**_QUOTE, "avgVolume": 9_000_000},
                            derived={"avg_volume_30d": measured})
    stats = _stats(resp)
    assert stats["Avg. Volume"] == "9.0M"
    assert "Avg. Volume (30D)" not in stats


@pytest.mark.parametrize("profile", [None, 0, float("nan"), float("inf"), -3.0])
@pytest.mark.asyncio
async def test_neither_source_is_a_dash_never_zero_or_nan(monkeypatch, profile):
    quote = dict(_QUOTE)
    if profile is not None:
        quote["avgVolume"] = profile
    _, resp = await _detail(monkeypatch, quote=quote, derived={"avg_volume_30d": None})
    stats = _stats(resp)
    assert stats["Avg. Volume"] == "—"
    assert "Avg. Volume (30D)" not in stats


def _vol_rows(volumes):
    days = _bdays(len(volumes))
    return [{"date": d.isoformat(), "close": 100.0, "volume": v} for d, v in zip(days, volumes)]


def test_the_30_session_mean_counts_only_the_last_30_usable_volumes():
    rows = _vol_rows([9e9] * 10 + [1000.0] * 30)          # old spikes are outside the window
    assert _svc()._derive_from_history(rows, [])["avg_volume_30d"] == 1000.0


@pytest.mark.parametrize("bad", [0, None, float("nan"), float("inf"), -500.0])
def test_unusable_volumes_are_skipped_not_averaged_in(bad):
    rows = _vol_rows([bad] * 5 + [2000.0] * 25)
    assert _svc()._derive_from_history(rows, [])["avg_volume_30d"] == 2000.0


def test_too_few_usable_volumes_is_not_a_30_day_figure():
    rows = _vol_rows([None] * 11 + [2000.0] * 19)          # 19 < _AVG_VOLUME_MIN_SESSIONS
    assert _svc()._derive_from_history(rows, [])["avg_volume_30d"] is None
    rows = _vol_rows([None] * 10 + [2000.0] * 20)          # exactly the floor
    assert _svc()._derive_from_history(rows, [])["avg_volume_30d"] == 2000.0
    assert _svc()._derive_from_history(_vol_rows([2000.0] * 29), [])["avg_volume_30d"] is None


def test_a_fred_series_has_no_volume_mean():
    rows = [{"date": d.isoformat(), "close": 70.0} for d in _bdays(60)]
    assert _svc()._derive_from_history(rows, [])["avg_volume_30d"] is None


# ── 5. the last real close on a closed metal screen ─────────────────────────


_SAT = datetime(2026, 12, 19, 20, 0, tzinfo=timezone.utc)      # Saturday 15:00 ET


def test_a_closed_metal_names_the_funds_last_real_close():
    fields = M._commodity_market_closed_fields("GCUSD", "Market Closed", now=_SAT)
    assert fields == {
        "market_closed_date": "2026-12-18T16:00:00-05:00",
        "market_closed_time": "4:00 PM",
        "market_closed_timezone": "EST",
    }
    assert all(isinstance(v, str) for v in fields.values())


@pytest.mark.parametrize("symbol, status", [
    ("CLUSD", "Market Closed"),    # FRED: a dated settlement, no session close
    ("NGUSD", "Market Closed"),
    ("GCUSD", "Market Open"),      # live badge: no close line
    ("GCUSD", "Pre-Market"),
    ("GCUSD", "After-Hours"),
    ("", "Market Closed"),
])
def test_no_close_stamp_where_none_belongs(symbol, status):
    fields = M._commodity_market_closed_fields(symbol, status, now=_SAT)
    assert set(fields) == {"market_closed_date", "market_closed_time", "market_closed_timezone"}
    assert all(v is None for v in fields.values())


def test_a_badge_and_stamp_that_disagree_send_no_stamp(monkeypatch):
    """At a boundary instant the badge may read closed while the helper's own clock says
    pre-market: never a close line under a live state, so nothing is sent — even if a
    future helper ever attached a date to a live status."""
    for live in ("pre_market", "open", "after_hours"):
        monkeypatch.setattr(mh, "market_status_fields",
                            lambda now=None, s=live: {"status": s, "date": _STAMP["date"],
                                                      "time": "4:00 PM", "timezone": "EST"})
        fields = M._commodity_market_closed_fields("GCUSD", "Market Closed")
        assert all(v is None for v in fields.values()), live


def test_a_failing_stamp_degrades_to_none_and_logs(monkeypatch, caplog):
    def _boom(now=None):
        raise KeyError("unknown phase")
    monkeypatch.setattr(mh, "market_status_fields", _boom)
    with caplog.at_level(logging.WARNING, logger=M.logger.name):
        fields = M._commodity_market_closed_fields("GCUSD", "Market Closed")
    assert all(v is None for v in fields.values())
    assert any("GCUSD" in r.getMessage() for r in caplog.records)


_STAMP = {"status": "closed", "date": "2026-12-18T16:00:00-05:00", "time": "4:00 PM",
          "timezone": "EST"}


@pytest.mark.asyncio
async def test_the_detail_and_quote_carry_the_stamp_for_a_metal_only(monkeypatch):
    monkeypatch.setattr(mh, "session_phase", lambda now=None: mh.SESSION_CLOSED)
    monkeypatch.setattr(mh, "market_status_fields", lambda now=None: dict(_STAMP))
    svc, gold = await _detail(monkeypatch, quote=_QUOTE, derived={})
    assert gold.market_status == "Market Closed"
    body = json.loads(gold.model_dump_json())
    assert body["market_closed_date"] == _STAMP["date"]
    assert body["market_closed_time"] == _STAMP["time"]
    assert body["market_closed_timezone"] == _STAMP["timezone"]

    async def _full(*a, **k):
        return gold
    monkeypatch.setattr(svc, "get_commodity_detail", _full)
    quote = await svc.get_commodity_quote("GC")
    assert (quote.market_closed_date, quote.market_closed_time,
            quote.market_closed_timezone) == ("2026-12-18T16:00:00-05:00", "4:00 PM", "EST")

    _, crude = await _detail(monkeypatch, quote=_QUOTE, derived={}, symbol="CL")
    assert crude.market_status == "Market Closed"
    assert crude.market_closed_date is None and crude.market_closed_time is None
    assert crude.market_closed_timezone is None


@pytest.mark.asyncio
async def test_a_live_metal_session_sends_no_stamp(monkeypatch):
    monkeypatch.setattr(mh, "session_phase", lambda now=None: mh.SESSION_REGULAR)
    monkeypatch.setattr(mh, "market_status_fields", lambda now=None: dict(_STAMP))
    _, gold = await _detail(monkeypatch, quote=_QUOTE, derived={})
    assert gold.market_status == "Market Open"
    assert gold.market_closed_date is None


_CLOSE_FIELDS = ("market_closed_date", "market_closed_time", "market_closed_timezone")


async def _core(monkeypatch, symbol: str = "GC", quote: dict = _QUOTE):
    """`get_commodity_core` over a stubbed quote + chart — the two cheap sections only."""
    svc = _svc()

    async def _q(sym):
        return dict(quote)

    async def _c(sym, rng, interval, *a, **k):
        return []

    monkeypatch.setattr(svc, "_get_quote", _q)
    monkeypatch.setattr(svc, "_get_chart", _c)
    return await svc.get_commodity_core(symbol)


@pytest.mark.asyncio
async def test_first_paint_names_the_same_close_as_the_full_build(monkeypatch):
    """The core slice is what paints first (and all that stays if the full build fails):
    it must carry the full build's stamp, so the badge never re-lays out from a bare
    "Market Closed" to "Closed Dec 18, 4:00 PM EST" a moment later."""
    monkeypatch.setattr(mh, "session_phase", lambda now=None: mh.SESSION_CLOSED)
    monkeypatch.setattr(mh, "market_status_fields", lambda now=None: dict(_STAMP))
    core = await _core(monkeypatch)
    _, full = await _detail(monkeypatch, quote=_QUOTE, derived={})
    assert core.market_status == full.market_status == "Market Closed"
    got = {k: getattr(core, k) for k in _CLOSE_FIELDS}
    assert got == {k: getattr(full, k) for k in _CLOSE_FIELDS}
    assert got == {"market_closed_date": _STAMP["date"], "market_closed_time": "4:00 PM",
                   "market_closed_timezone": "EST"}
    body = json.loads(core.model_dump_json())
    assert all(isinstance(body[k], str) for k in _CLOSE_FIELDS)


@pytest.mark.asyncio
async def test_first_paint_on_the_real_clock_pairs_badge_and_stamp(monkeypatch):
    """No stubbed helper: a Saturday is closed for the fund, and the core's stamp is the
    real `market_status_fields` close (Friday's), never a live phase's."""
    monkeypatch.setattr(mh, "session_phase", lambda now=None: mh.SESSION_CLOSED)
    real = mh.market_status_fields
    monkeypatch.setattr(mh, "market_status_fields", lambda now=None: real(_SAT))
    core = await _core(monkeypatch)
    assert core.market_status == "Market Closed"
    assert (core.market_closed_date, core.market_closed_time,
            core.market_closed_timezone) == ("2026-12-18T16:00:00-05:00", "4:00 PM", "EST")


@pytest.mark.parametrize("symbol, phase", [
    ("CL", "closed"),              # FRED: a dated settlement, never a session close
    ("NG", "closed"),
    ("GC", "regular"),             # live fund session: no close line
    ("GC", "premarket"),
    ("GC", "afterhours"),
])
@pytest.mark.asyncio
async def test_first_paint_sends_no_stamp_where_none_belongs(monkeypatch, symbol, phase):
    phases = {"closed": mh.SESSION_CLOSED, "regular": mh.SESSION_REGULAR,
              "premarket": mh.SESSION_PREMARKET, "afterhours": mh.SESSION_AFTERHOURS}
    monkeypatch.setattr(mh, "session_phase", lambda now=None: phases[phase])
    monkeypatch.setattr(mh, "market_status_fields", lambda now=None: dict(_STAMP))
    core = await _core(monkeypatch, symbol=symbol)
    assert all(getattr(core, k) is None for k in _CLOSE_FIELDS), (symbol, phase)
    if symbol == "GC" and phase != "closed":
        assert core.market_status != "Market Closed"


@pytest.mark.asyncio
async def test_a_failing_stamp_never_fails_first_paint(monkeypatch, caplog):
    """The stamp is decoration: a raising helper leaves the badge bare and logs the symbol;
    the core (the screen's first paint) still answers with its price."""
    def _boom(now=None):
        raise KeyError("unknown phase")
    monkeypatch.setattr(mh, "session_phase", lambda now=None: mh.SESSION_CLOSED)
    monkeypatch.setattr(mh, "market_status_fields", _boom)
    with caplog.at_level(logging.WARNING, logger=M.logger.name):
        core = await _core(monkeypatch)
    assert core.current_price == round(_QUOTE["price"], 2)
    assert core.market_status == "Market Closed"
    assert all(getattr(core, k) is None for k in _CLOSE_FIELDS)
    assert any("GCUSD" in r.getMessage() for r in caplog.records)


# ── 6. the session Open/High/Low key names its session ───────────────────────


class _OhlFMP:
    """EOD rows answered BY DATE: the window's end date decides which session's range."""

    def __init__(self):
        self.eod_ends: list = []

    async def get_historical_prices(self, sym, f, t):
        day = str(t)[:10]
        self.eod_ends.append(day)
        base = 300.0 if day == "2026-09-15" else 310.0
        return [{"date": day, "open": base, "high": base + 1, "low": base - 1, "close": base}]

    async def get_intraday_prices(self, *a, **k):
        return []


def _session_clock(monkeypatch, phase, session=date(2026, 9, 16)):
    monkeypatch.setattr(sos, "session_phase", lambda now=None: phase)
    monkeypatch.setattr(sos, "session_trading_date", lambda now=None: session)


@pytest.mark.asyncio
async def test_a_premarket_range_is_not_served_after_the_open(monkeypatch):
    M._cache.clear()
    svc = _svc()
    svc.fmp = _OhlFMP()
    _session_clock(monkeypatch, sos.SESSION_PREMARKET)          # 09:29 Wednesday
    pre = await svc._get_session_ohl("GCUSD")
    assert pre == {"open": 300.0, "dayHigh": 301.0, "dayLow": 299.0}, "Tuesday's range"

    _session_clock(monkeypatch, sos.SESSION_REGULAR)            # 09:31, same day
    live = await svc._get_session_ohl("GCUSD")
    assert live == {"open": 310.0, "dayHigh": 311.0, "dayLow": 309.0}, \
        "the previous session's range was served under the live badge"
    assert svc.fmp.eod_ends == ["2026-09-15", "2026-09-16"]

    # Within one session the cache still works: no third read.
    again = await svc._get_session_ohl("GCUSD")
    assert again == live and len(svc.fmp.eod_ends) == 2


@pytest.mark.asyncio
async def test_a_broken_session_clock_degrades_to_dashes_not_a_500(monkeypatch, caplog):
    M._cache.clear()
    svc = _svc()
    svc.fmp = _OhlFMP()

    def _boom(now=None):
        raise RuntimeError("clock")
    monkeypatch.setattr(sos, "session_trading_date", _boom)
    with caplog.at_level(logging.WARNING, logger=M.logger.name):
        assert await svc._get_session_ohl("GCUSD") == {}
    assert svc.fmp.eod_ends == []
    assert any("ohl-unavailable" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_fred_series_still_makes_no_session_read(monkeypatch):
    M._cache.clear()
    svc = _svc()
    svc.fmp = _OhlFMP()
    _session_clock(monkeypatch, sos.SESSION_REGULAR)
    assert await svc._get_session_ohl("CLUSD") == {}
    assert svc.fmp.eod_ends == []
