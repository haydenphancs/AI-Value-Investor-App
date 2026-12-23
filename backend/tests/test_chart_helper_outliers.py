"""
Outlier / adversarial tests for the SHARED chart pipeline (chart_helper.py) and
the stock overview chart extractor.

These pin the hardening added after an adversarial review of the TickerDetail
data flow. The chart dicts feed `chart_data: List[Dict[str, Any]]` (stock/etf)
and `close: float` (commodity/index) with NO Pydantic guard, so a bad row here
becomes either a backend 500 or an iOS decode crash of the WHOLE response.

Regressions guarded:
  * a row with date=None (explicit null) crashed `_filter_regular_hours`
    (`len(None)`) and violated required `date: str` schemas.
  * a non-finite close/open/high/low (NaN/Inf) serialized as an invalid JSON
    `NaN`/`Infinity` token and crashed the iOS JSONDecoder.
  * a non-numeric close raised inside the loop and 500'd the endpoint.
"""

import math

from app.services import chart_helper
from app.services.stock_overview_service import _extract_chart_data


# ── _finite_or_none ──────────────────────────────────────────────

def test_finite_or_none_rejects_non_finite_and_garbage():
    f = chart_helper._finite_or_none
    assert f(None) is None
    assert f(float("nan")) is None
    assert f(float("inf")) is None
    assert f(float("-inf")) is None
    assert f("abc") is None
    assert f("1.5") == 1.5          # numeric strings still coerce
    assert f(2) == 2.0
    assert f(0) == 0.0              # zero is finite (caller decides positivity)


# ── _normalize_prices ────────────────────────────────────────────

def test_normalize_prices_drops_none_and_blank_dates():
    rows = [
        {"date": None, "close": 100.0},          # explicit null date
        {"close": 101.0},                        # missing date key
        {"date": "", "close": 102.0},            # blank date
        {"date": "2026-01-05", "close": 103.0},  # good
    ]
    out = chart_helper._normalize_prices(rows)
    assert len(out) == 1
    assert out[0]["date"] == "2026-01-05"
    # Regression: output must NEVER carry a None date (crashed _filter_regular_hours).
    assert all(p["date"] for p in out)


def test_normalize_prices_drops_non_finite_and_nonpositive_close():
    rows = [
        {"date": "2026-01-01", "close": float("nan")},
        {"date": "2026-01-02", "close": float("inf")},
        {"date": "2026-01-03", "close": 0},        # non-positive
        {"date": "2026-01-04", "close": -5},       # negative
        {"date": "2026-01-05", "close": "N/A"},    # non-numeric
        {"date": "2026-01-06", "close": 50.0},     # good
    ]
    out = chart_helper._normalize_prices(rows)
    assert len(out) == 1
    assert out[0]["close"] == 50.0


def test_normalize_prices_sanitizes_ohlcv_to_finite_or_none():
    rows = [{
        "date": "2026-01-05",
        "open": float("nan"),
        "high": float("inf"),
        "low": "bad",
        "close": 10.0,
        "volume": float("nan"),
    }]
    out = chart_helper._normalize_prices(rows)
    assert len(out) == 1
    p = out[0]
    # No non-finite value survives into the payload (would be an invalid JSON token).
    for k in ("open", "high", "low", "volume"):
        assert p[k] is None or math.isfinite(p[k])
    assert p["close"] == 10.0


def test_normalize_falls_back_to_adjclose():
    rows = [{"date": "2026-01-05", "close": 0, "adjClose": 42.0}]
    out = chart_helper._normalize_prices(rows)
    assert len(out) == 1
    assert out[0]["close"] == 42.0


# ── the exact original crash: null-date intraday row -> filter ────

def test_null_date_row_does_not_crash_filter_regular_hours():
    """The reproduction of the confirmed crash: an intraday FMP row lacking a
    date used to reach _filter_regular_hours and blow up on len(None)."""
    raw = [
        {"close": 100.0, "open": 99.0},                       # no date
        {"date": "2026-01-05 10:30:00", "close": 101.0},      # inside RTH
        {"date": "2026-01-05 20:00:00", "close": 102.0},      # outside RTH
    ]
    prices = chart_helper._normalize_prices(raw)          # drops the date-less row
    filtered = chart_helper._filter_regular_hours(prices)  # must not raise
    assert all(p["date"] for p in filtered)
    # 10:30 kept, 20:00 dropped (outside 09:30–16:00 ET)
    assert [p["date"] for p in filtered] == ["2026-01-05 10:30:00"]


# ── _aggregate_prices ────────────────────────────────────────────

def test_aggregate_prices_empty_returns_empty():
    assert chart_helper._aggregate_prices([], "weekly") == []


def test_aggregate_prices_ignores_non_finite_close():
    daily = [
        {"date": "2026-01-05", "close": float("nan"), "high": 1, "low": 1, "open": 1},
        {"date": "2026-01-06", "close": 10.0, "high": 11, "low": 9, "open": 10},
        {"date": "2026-01-07", "close": 12.0, "high": 13, "low": 11, "open": 12},
    ]
    out = chart_helper._aggregate_prices(daily, "weekly")
    assert len(out) == 1
    bar = out[0]
    assert math.isfinite(bar["close"])
    assert bar["close"] == 12.0  # last finite close in the week


def test_aggregate_prices_quarterly_sorts_across_years():
    daily = [
        {"date": "2025-11-15", "close": 1.0, "open": 1, "high": 1, "low": 1},  # 2025-Q4
        {"date": "2026-02-15", "close": 2.0, "open": 2, "high": 2, "low": 2},  # 2026-Q1
        {"date": "2025-02-15", "close": 3.0, "open": 3, "high": 3, "low": 3},  # 2025-Q1
    ]
    out = chart_helper._aggregate_prices(daily, "quarterly")
    dates = [b["date"] for b in out]
    # Chronological: 2025-Q1 (Feb'25) < 2025-Q4 (Nov'25) < 2026-Q1 (Feb'26)
    assert dates == ["2025-02-15", "2025-11-15", "2026-02-15"]


# ── stock_overview_service._extract_chart_data ───────────────────

def test_stock_extract_chart_data_drops_bad_rows():
    prices = [
        {"date": None, "close": 100.0},               # null date
        {"date": "2026-01-02", "close": float("nan")},  # non-finite
        {"date": "2026-01-03", "close": 0},           # non-positive
        {"date": "2026-01-04", "open": float("inf"), "close": 25.0},  # good, bad open
    ]
    out = _extract_chart_data(prices, "3M")
    assert len(out) == 1
    p = out[0]
    assert p["date"] == "2026-01-04"
    assert p["close"] == 25.0
    assert p["open"] is None  # inf open sanitized away, not fabricated


def test_stock_extract_chart_data_empty():
    assert _extract_chart_data([], "1Y") == []


# ── _filter_regular_hours: what it does and does NOT do ──────────
# Documented deliberately, because two separate reviewers mis-stated it. It is a
# pure TIME-OF-DAY test with no calendar awareness at all — which is exactly why
# the fix for the 24/7 tiles belongs at the CALL SITE (pass extended_hours=True
# for crypto/commodities), not inside this filter.


def test_filter_regular_hours_is_time_of_day_only_not_calendar_aware():
    rows = [
        {"date": "2026-06-27 10:00:00", "close": 1.0},  # SATURDAY, inside 09:30-16:00
        {"date": "2026-06-29 02:00:00", "close": 2.0},  # weekday, overnight
        {"date": "2026-06-29 09:29:00", "close": 3.0},  # one minute before the bell
        {"date": "2026-06-29 09:30:00", "close": 4.0},  # the bell
        {"date": "2026-06-29 15:59:00", "close": 5.0},  # last regular minute
        {"date": "2026-06-29 16:00:00", "close": 6.0},  # the close — excluded
        {"date": "2026-06-29 20:00:00", "close": 7.0},  # after hours
    ]
    kept = [r["close"] for r in chart_helper._filter_regular_hours(rows)]
    # The Saturday bar SURVIVES (no weekday check) while the weekday overnight and
    # after-hours bars are dropped. A 24/7 asset therefore loses most of its day.
    assert kept == [1.0, 4.0, 5.0]


def test_filter_regular_hours_keeps_daily_and_unparseable_rows():
    rows = [
        {"date": "2026-06-29", "close": 1.0},            # daily bar (len <= 10)
        {"date": "29/06/2026 10:00", "close": 2.0},      # unparseable timestamp
    ]
    kept = [r["close"] for r in chart_helper._filter_regular_hours(rows)]
    assert kept == [1.0, 2.0]  # kept, not silently dropped


# ── sparkline_precision ──────────────────────────────────────────
# Shared by BOTH mini-chart builders (tracking_service holdings cards and
# home_dashboard_service pulse tiles). A flat round(c, 2) collapsed any sub-dollar
# series into a couple of levels, so the card drew a dead-flat line beside a live
# non-zero % change.


def test_sparkline_precision_scales_to_magnitude():
    p = chart_helper.sparkline_precision
    assert p([144.27, 145.01]) == 2          # normal equity — no noise digits
    assert p([12.5, 12.9]) == 2
    assert p([4.10, 4.22]) == 3              # low single digits
    assert p([0.2015, 0.2049]) == 5          # penny stock keeps its shape
    assert p([0.00001234, 0.00001301]) == 8  # sub-cent coin, capped at 8dp


def test_sparkline_precision_ignores_zeros_and_empty():
    p = chart_helper.sparkline_precision
    assert p([]) == 8                        # nothing to measure → most precise
    assert p([0.0, 0.0]) == 8                # all-zero: `min` default path
    assert p([0.0, 250.0]) == 2              # a zero must not force max precision


def test_sub_dollar_series_survives_rounding_at_its_own_precision():
    closes = [0.2015, 0.2021, 0.2033, 0.2028, 0.2044]
    digits = chart_helper.sparkline_precision(closes)
    rounded = [round(c, digits) for c in closes]
    assert min(rounded) != max(rounded)
    assert len(set(rounded)) == len(set(closes))   # no collapsing
    # The old behaviour, pinned so the regression is unmistakable.
    assert len({round(c, 2) for c in closes}) == 1


# ── Extended hours reach the FMP call (TestFlight E1, build 1.0 (8)) ────────
#
# `/stable/historical-chart/{interval}` serves the REGULAR session only unless
# `extended=true` is sent (probed 2026-09-16: 78 bars 09:30–15:55 without it,
# 192 bars 04:00–19:55 with it). The Extended Hours toggle used to skip the
# regular-hours filter over data that never contained pre/after-hours bars, so
# it was inert. These drive the REAL `fetch_chart_data`, not the leaf, because a
# mutation that stops forwarding the flag stays green under a leaf-only test.

import pytest


class _RecordingFMP:
    """Records the kwargs `fetch_chart_data` passes and serves a fixed session."""

    def __init__(self):
        self.calls = []

    async def get_intraday_prices(self, ticker, **kwargs):
        self.calls.append((ticker, dict(kwargs)))
        return [
            {"date": "2026-09-11 19:55:00", "open": 1, "high": 1, "low": 1, "close": 5.0, "volume": 1},
            {"date": "2026-09-11 16:00:00", "open": 1, "high": 1, "low": 1, "close": 4.0, "volume": 1},
            {"date": "2026-09-11 15:55:00", "open": 1, "high": 1, "low": 1, "close": 3.0, "volume": 1},
            {"date": "2026-09-11 09:30:00", "open": 1, "high": 1, "low": 1, "close": 2.0, "volume": 1},
            {"date": "2026-09-11 04:00:00", "open": 1, "high": 1, "low": 1, "close": 1.0, "volume": 1},
        ]

    async def get_historical_prices(self, *a, **kw):
        raise AssertionError("an intraday range reached the EOD endpoint")


@pytest.mark.asyncio
async def test_extended_hours_true_requests_extended_bars_from_fmp():
    fake = _RecordingFMP()
    prices = await chart_helper.fetch_chart_data(fake, "NVDA", "1D", None, extended_hours=True)

    assert len(fake.calls) == 1
    ticker, kwargs = fake.calls[0]
    assert ticker == "NVDA"
    assert kwargs.get("extended") is True, "the flag must reach FMP, not just the filter"
    assert kwargs.get("interval") == "5min"
    # Every bar survives, oldest first — the 04:00 and 19:55 prints are the point.
    assert [p["date"][11:16] for p in prices] == ["04:00", "09:30", "15:55", "16:00", "19:55"]


@pytest.mark.asyncio
async def test_extended_hours_false_does_not_ask_fmp_and_keeps_the_bell_only():
    fake = _RecordingFMP()
    prices = await chart_helper.fetch_chart_data(fake, "NVDA", "1D", None, extended_hours=False)

    _, kwargs = fake.calls[0]
    assert not kwargs.get("extended"), "a regular-session chart must not request extended bars"
    # The belt-and-braces filter still drops anything outside 09:30 <= t < 16:00.
    assert [p["date"][11:16] for p in prices] == ["09:30", "15:55"]


def test_fmp_client_sends_extended_true_only_when_asked():
    """The integration adds `extended=true` to the query iff the flag is set."""
    import asyncio
    from app.integrations.fmp import FMPClient

    seen = []

    async def fake_request(self, endpoint, params=None, **kw):
        seen.append((endpoint, dict(params or {})))
        return []

    client = FMPClient.__new__(FMPClient)
    original = FMPClient._make_request
    FMPClient._make_request = fake_request
    try:
        asyncio.run(client.get_intraday_prices("AAPL", "5min", "2026-09-16", "2026-09-16", extended=True))
        asyncio.run(client.get_intraday_prices("AAPL", "5min", "2026-09-16", "2026-09-16"))
    finally:
        FMPClient._make_request = original

    assert seen[0][0] == "historical-chart/5min"
    assert seen[0][1].get("extended") == "true"
    assert "extended" not in seen[1][1]


# ── the two production callers forward the flag (testing the wiring, not the leaf) ──

@pytest.mark.asyncio
async def test_the_overview_volatile_fetch_forwards_extended_hours_to_fmp():
    from app.services.stock_overview_service import StockOverviewService
    from tests._price_fakes import PriceFromFMPFake

    fake = _RecordingFMP()
    svc = StockOverviewService.__new__(StockOverviewService)
    svc.fmp = fake
    svc.price = PriceFromFMPFake(fake)
    await svc._get_volatile("NVDA", "1D", None, True)
    assert fake.calls and fake.calls[0][1].get("extended") is True
    fake.calls.clear()
    await svc._get_volatile("NVDA", "1D", None, False)
    assert fake.calls and not fake.calls[0][1].get("extended")


def test_the_chart_route_forwards_extended_hours_to_fmp(monkeypatch):
    import logging
    from fastapi.testclient import TestClient
    from app.api.v1.endpoints import stocks
    from app.dependencies import get_current_user_id
    from app.main import app

    fake = _RecordingFMP()
    monkeypatch.setattr(stocks, "get_fmp_client", lambda: fake)
    app.dependency_overrides[get_current_user_id] = lambda: "u-1"
    logging.disable(logging.CRITICAL)
    try:
        client = TestClient(app)
        r = client.get("/api/v1/stocks/NVDA/chart?range=1D&extended_hours=true")
        assert r.status_code == 200, r.text
        assert fake.calls[-1][1].get("extended") is True
        r = client.get("/api/v1/stocks/NVDA/chart?range=1D")
        assert r.status_code == 200, r.text
        assert not fake.calls[-1][1].get("extended")
    finally:
        logging.disable(logging.NOTSET)
        app.dependency_overrides.pop(get_current_user_id, None)


# ── 2026-12-21 chart deep check: bucket rules (BE-6) and malformed rows (BE-5) ──────────


def test_a_weekly_bucket_never_borrows_a_later_days_open():
    """Monday's open is a missing print (0): the week's open is UNKNOWN, not Tuesday's."""
    daily = [
        {"date": "2026-12-14", "open": 0, "high": 10.4, "low": 9.6, "close": 10.0},
        {"date": "2026-12-15", "open": 11.0, "high": 11.2, "low": 10.8, "close": 11.0},
    ]
    (bar,) = chart_helper._aggregate_prices(daily, "weekly")
    assert bar["open"] is None
    assert bar["close"] == 11.0


def test_a_close_above_every_known_high_widens_the_bucket():
    """A day whose high/low is missing can still close outside the other days' range: the
    bucket's high/low must hold it, or the readout prints H < C and %K exceeds 100."""
    daily = [
        {"date": "2026-12-14", "open": 10.0, "high": 10.2, "low": 9.8, "close": 10.0},
        {"date": "2026-12-15", "open": 0, "high": 0, "low": 0, "close": 12.0},   # missing range
        {"date": "2026-12-16", "open": 11.9, "high": 11.9, "low": 11.7, "close": 11.8},
        {"date": "2026-12-17", "open": 9.5, "high": None, "low": None, "close": 9.1},
    ]
    (bar,) = chart_helper._aggregate_prices(daily, "weekly")
    assert bar["high"] == 12.0
    assert bar["low"] == 9.1
    assert bar["low"] <= min(bar["open"], bar["close"]) <= max(bar["open"], bar["close"]) <= bar["high"]


def test_a_close_only_bucket_keeps_no_range():
    """FRED spot rows carry closes only: a range built from closes alone is not a range."""
    daily = [{"date": "2026-12-14", "close": 70.0}, {"date": "2026-12-15", "close": 72.0}]
    (bar,) = chart_helper._aggregate_prices(daily, "monthly")
    assert bar["high"] is None and bar["low"] is None and bar["open"] is None
    assert bar["close"] == 72.0


def test_a_bucket_reads_its_days_in_date_order_whatever_the_input_order():
    daily = [
        {"date": "2026-12-16", "open": 12.0, "high": 12.5, "low": 11.5, "close": 12.2},
        {"date": "2026-12-14", "open": 10.0, "high": 10.5, "low": 9.5, "close": 10.1},
    ]
    (bar,) = chart_helper._aggregate_prices(daily, "weekly")
    assert bar["open"] == 10.0 and bar["close"] == 12.2 and bar["date"] == "2026-12-16"


def test_aggregate_skips_a_non_string_date_instead_of_raising():
    daily = [{"date": 20261214, "close": 5.0}, {"date": "2026-12-15", "close": 6.0, "high": 6, "low": 6}]
    (bar,) = chart_helper._aggregate_prices(daily, "weekly")
    assert bar["close"] == 6.0


def test_one_malformed_eod_row_never_fails_the_whole_chart():
    good = {"date": "2026-12-15", "open": 10, "high": 11, "low": 9, "close": 10.5, "volume": 100}
    older = {"date": "2026-12-14", "open": 9, "high": 10, "low": 8, "close": 9.5, "volume": 90}
    for raw in ([good, None, older], [good, "garbage", older], [good, {"date": 20261213, "close": 1}, older],
                {"historical": [good, None, older]}):
        rows = chart_helper._parse_historical(raw)
        assert [r["date"] for r in rows] == ["2026-12-14", "2026-12-15"]
    assert chart_helper._parse_historical({"historical": None}) == []
    assert chart_helper._parse_historical(None) == []
    assert chart_helper._parse_historical("Error Message") == []


import pytest  # noqa: E402  (appended section)


class _OneShotIntradayFMP:
    def __init__(self, answer):
        self.answer = answer

    async def get_intraday_prices(self, symbol, **kwargs):
        return self.answer


@pytest.mark.asyncio
async def test_one_malformed_intraday_row_never_fails_the_whole_chart():
    rows = [
        {"date": "2026-12-15 10:35:00", "open": 2, "high": 2, "low": 2, "close": 2, "volume": 1},
        None,
        "garbage",
        {"date": None, "close": 3},
        {"date": "2026-12-15 10:30:00", "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1},
    ]
    out = await chart_helper._fetch_intraday_bars(
        _OneShotIntradayFMP(rows), "KG", "5min", "2026-12-15", "2026-12-15", False,
    )
    assert [r["date"] for r in out] == ["2026-12-15 10:30:00", "2026-12-15 10:35:00"]


@pytest.mark.asyncio
async def test_the_extended_hours_read_is_strict():
    """BE-4: a non-strict read turned an FMP error body into [] and both callers cached it
    as 'nothing traded after the bell'. The kwargs must ask FMP to raise instead."""
    seen = {}

    class _Recorder:
        async def get_intraday_prices(self, symbol, **kwargs):
            seen.update(kwargs)
            return []

    await chart_helper.fetch_extended_bars(_Recorder(), "KG")
    assert seen.get("strict") is True and seen.get("extended") is True
