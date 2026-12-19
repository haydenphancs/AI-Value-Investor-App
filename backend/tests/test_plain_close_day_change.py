"""One definition of the daily change: price minus the PLAIN previous close (owner, 2026-12-19).

Symptom: for the 2026-12-18 close the Home tile "S&P 500 ETF" read +1.15% and SPY's own page
+1.48%, at the same price. Cause: the batch path divides by the plain close stored in
`market_close_snapshot`, while `/stable/profile`'s `change` is measured from the
dividend-ADJUSTED close on an ex-dividend day. SPY and PCAR matched FMP's
`historical-price-eod/dividend-adjusted` row for 12-17 to the cent.

The rows below are the values read from FMP and the stored snapshot on 2026-12-19.
Hermetic: FMP and Supabase are stubbed, every clock is pinned.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Dict, List

import pytest

import app.services.price_service as ps
from app.services import etf_service, session_pricing
from app.services.price_service import PriceService
from app.utils.market_hours import ET

THU, FRI = "2026-12-17", "2026-12-18"
FRI_1100 = datetime(2026, 12, 18, 11, 0, tzinfo=ET)      # regular session
FRI_1700 = datetime(2026, 12, 18, 17, 0, tzinfo=ET)      # after the bell, Friday not stored yet
SAT_1632 = datetime(2026, 12, 19, 16, 32, tzinfo=ET)     # the reported moment
MON_0700 = datetime(2026, 12, 21, 7, 0, tzinfo=ET)       # pre-market, Friday's close stored

# symbol: (exchange, isEtf, price, profile change, profile %, plain previous close, plain %)
MEASURED = {
    "SPY": ("AMEX", True, 727.39, 10.5865, 1.4769, 719.14, 1.1472),
    "DIA": ("AMEX", True, 495.34, 6.2485, 1.27757, 490.23, 1.0424),
    "PCAR": ("NASDAQ", False, 103.61, 2.15, 2.11906, 103.26, 0.3390),
    "HBAN": ("NASDAQ", False, 13.23, 0.315, 2.43902, 13.07, 1.2242),
    "AAPL": ("NASDAQ", False, 337.76, 9.03, 2.74694, 328.73, 2.7469),   # no dividend: control
}


def _profile(symbol: str, **over: Any) -> Dict[str, Any]:
    exchange, is_etf, price, change, pct, _prev, _plain = MEASURED[symbol]
    return {"symbol": symbol, "companyName": symbol, "exchange": exchange, "price": price,
            "change": change, "changePercentage": pct, "isEtf": is_etf, "isFund": False,
            "isActivelyTrading": True, "range": "1-9999", **over}


def _screener(symbol: str) -> Dict[str, Any]:
    exchange, is_etf, price, *_ = MEASURED[symbol]
    return {"symbol": symbol, "companyName": symbol, "price": price, "marketCap": 5e11,
            "exchangeShortName": exchange, "isEtf": is_etf, "isFund": False}


def _snap(close: Any, prev: Any, trade_date: Any = FRI) -> Dict[str, Any]:
    return {"close": close, "previous_close": prev, "trade_date": trade_date}


class _FakeFMP:
    def __init__(self, profiles: Dict[str, Dict[str, Any]], screener: List[Dict[str, Any]]):
        self.profiles, self.screener = profiles, screener

    async def get_company_screener(self, **kw):
        return [dict(r) for r in self.screener]

    async def get_company_profile(self, ticker):
        return dict(self.profiles.get(ticker.upper(), {}))


@pytest.fixture(autouse=True)
def _clean():
    session_pricing._reset_for_tests()
    ps._cache.clear()
    etf_service._cache.clear()
    yield
    session_pricing._reset_for_tests()
    ps._cache.clear()
    etf_service._cache.clear()


@pytest.fixture
def world(monkeypatch):
    """Pin the clock, FMP and the stored closes; returns the list of close lookups."""
    real_std, real_phase = ps.session_trading_date, ps.session_phase

    def _set(now: datetime = SAT_1632, *, profiles=None, closes=None) -> List[List[str]]:
        monkeypatch.setattr(ps, "session_trading_date", lambda n=None: real_std(n or now))
        monkeypatch.setattr(ps, "session_phase", lambda n=None: real_phase(n or now))
        fake = _FakeFMP(profiles or {s: _profile(s) for s in MEASURED},
                        [_screener(s) for s in MEASURED])
        monkeypatch.setattr(ps, "get_fmp_client", lambda: fake)
        stored = closes if closes is not None else {
            s: _snap(m[2], m[5]) for s, m in MEASURED.items()}
        lookups: List[List[str]] = []

        def _select(symbols):
            lookups.append(list(symbols))
            return [{"symbol": s, **stored[s]} for s in symbols if s in stored]
        monkeypatch.setattr(PriceService, "_select_closes", staticmethod(_select))
        return lookups

    return _set


# ── the reported case: every path, one number ─────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("symbol", list(MEASURED))
async def test_single_strict_and_batch_agree_on_an_ex_dividend_day(world, symbol):
    world()
    svc = PriceService()
    price, prev, plain = MEASURED[symbol][2], MEASURED[symbol][5], MEASURED[symbol][6]
    batch = (await svc.get_quotes([symbol]))[symbol]
    for quote in (await svc.get_quote(symbol), await svc.get_quote_strict(symbol), batch):
        assert quote["price"] == price
        assert quote["previousClose"] == pytest.approx(prev)
        assert quote["change"] == pytest.approx(price - prev)
        assert quote["changePercentage"] == pytest.approx(plain, abs=1e-3)
        assert quote["changesPercentage"] == quote["changePercentage"]


@pytest.mark.asyncio
async def test_the_home_tile_and_the_spy_page_show_the_same_change(world, monkeypatch):
    from app.services.home_dashboard_service import HomeDashboardService

    world()
    home = HomeDashboardService.__new__(HomeDashboardService)
    home.price = PriceService()
    batch = (await home.price.get_quotes_list(["SPY"]))[0]
    tile = await home._fetch_pulse_item(
        {"symbol": "SPY", "name": "S&P 500 ETF", "type": "etf"}, batch, spark=([], 0.0, 1.0))

    etf = etf_service.ETFService.__new__(etf_service.ETFService)
    etf.price = PriceService()

    async def _no_chart(*a, **k):
        return []
    monkeypatch.setattr(etf, "_get_chart", _no_chart, raising=True)
    core = await etf.get_etf_core("SPY")

    assert tile.price == core.current_price == 727.39
    assert tile.change_percent == round(core.price_change_percent, 2) == 1.15
    assert core.price_change == pytest.approx(8.25)
    assert core.change_known is True
    # iOS draws the dashed baseline at price - change; it is the tile's reference line too.
    assert core.current_price - core.price_change == pytest.approx(tile.previous_close)


# ── the same answer in each part of the day ───────────────────────────────────

@pytest.mark.parametrize("now, price, snap, expected_prev", [
    (FRI_1100, 725.00, _snap(719.14, 704.90, THU), 719.14),   # Thursday is the last stored close
    (FRI_1700, 727.39, _snap(719.14, 704.90, THU), 719.14),   # closed, Friday not stored yet
    (SAT_1632, 727.39, _snap(727.39, 719.14, FRI), 719.14),   # Friday stored
    (SAT_1632, 727.41, _snap(727.39, 719.14, FRI), 719.14),   # price a hair off the close
    (MON_0700, 727.39, _snap(727.39, 719.14, FRI), 719.14),   # pre-market: Friday's move still
])
def test_the_previous_close_is_the_plain_one_all_day(now, price, snap, expected_prev):
    row = _profile("SPY", price=price, change=round(price - 716.80, 4))
    out = PriceService._rebase_on_plain_close(row, snap, now)
    assert price - out["change"] == pytest.approx(expected_prev)
    assert out["changePercentage"] == pytest.approx((price / expected_prev - 1) * 100)


# ── where FMP's own change must stay ──────────────────────────────────────────

@pytest.mark.parametrize("why, now, row, snap", [
    ("no stored close", SAT_1632, {}, None),
    ("empty stored row", SAT_1632, {}, _snap(None, None)),
    ("stored close a session behind", SAT_1632, {}, _snap(704.90, 700.0, "2026-12-16")),
    ("prior close missing", SAT_1632, {}, _snap(727.39, None)),
    ("prior close zero", SAT_1632, {}, _snap(727.39, 0)),
    ("prior close negative", SAT_1632, {}, _snap(727.39, -5)),
    ("prior close NaN", SAT_1632, {}, _snap(727.39, float("nan"))),
    ("3-for-1 split, stored close pre-split", FRI_1100,
     {"price": 244.0, "change": 4.0}, _snap(720.0, 715.0, THU)),
    ("5-for-4 split", FRI_1100, {"price": 81.0, "change": 1.0}, _snap(100.0, 99.0, THU)),
    ("1-for-10 reverse split", FRI_1100, {"price": 10.1, "change": 0.1}, _snap(1.0, 1.0, THU)),
    ("live session, price exactly on the stored close", FRI_1100,
     {"price": 719.14, "change": 0.0}, _snap(719.14, 704.90, THU)),
    ("no price", SAT_1632, {"price": 0}, _snap(727.39, 719.14)),
    ("NaN price", SAT_1632, {"price": float("nan")}, _snap(727.39, 719.14)),
    ("unknown change", SAT_1632, {"change": None}, _snap(727.39, 719.14)),
    ("infinite change", SAT_1632, {"change": float("inf")}, _snap(727.39, 719.14)),
])
def test_fmps_change_stays_when_there_is_nothing_sound_to_replace_it(why, now, row, snap):
    row = _profile("SPY", **row)
    assert PriceService._rebase_on_plain_close(row, snap, now) is row, why


def test_a_large_special_dividend_is_still_a_dividend():
    """A 10% special: the plain change is the real fall in price, not FMP's flat day."""
    row = _profile("PCAR", price=90.0, change=0.0, changePercentage=0.0)
    out = PriceService._rebase_on_plain_close(row, _snap(90.0, 100.0), SAT_1632)
    assert out["change"] == pytest.approx(-10.0)
    assert out["changePercentage"] == pytest.approx(-10.0)


def test_the_row_is_copied_and_gains_no_new_keys():
    row = _profile("SPY")
    before = dict(row)
    out = PriceService._rebase_on_plain_close(row, _snap(727.39, 719.14), SAT_1632)
    assert row == before, "the caller's (cached) row was mutated"
    assert set(out) == set(row), "a raw profile must not gain quote-only keys"
    assert PriceService._rebase_on_plain_close(out, _snap(727.39, 719.14), SAT_1632) == out


@pytest.mark.asyncio
@pytest.mark.parametrize("over", [
    {"exchange": "LSE"}, {"exchange": "OTC"}, {"exchange": None}, {"exchange": ""},
    {"isFund": True}, {"change": None}, {"symbol": None},
])
async def test_rows_outside_the_rule_cost_no_lookup(world, over):
    lookups = world()
    row = {**_profile("SPY"), **over}
    assert await PriceService().with_plain_change(row) is row
    assert lookups == []


@pytest.mark.asyncio
@pytest.mark.parametrize("junk", [None, [], "SPY", {}])
async def test_a_row_that_is_not_a_profile_passes_through(world, junk):
    world()
    assert await PriceService().with_plain_change(junk) is junk


@pytest.mark.asyncio
async def test_an_inactive_listing_keeps_its_unknown_change(world):
    world(profiles={"PCAR": _profile("PCAR", isActivelyTrading=False)})
    quote = await PriceService().get_quote("PCAR")
    assert quote["price"] == 103.61
    assert quote["change"] is quote["changePercentage"] is quote["previousClose"] is None


# ── a broken or slow database never costs the price ───────────────────────────

@pytest.mark.asyncio
async def test_a_failed_close_read_keeps_the_quote(world, monkeypatch):
    world()

    def _boom(symbols):
        raise RuntimeError("supabase down")
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(_boom))
    quote = await PriceService().get_quote("SPY")
    assert quote["price"] == 727.39 and quote["change"] == pytest.approx(10.5865)


@pytest.mark.asyncio
async def test_a_slow_close_read_is_bounded_and_logged(world, monkeypatch, caplog):
    world()

    async def _hang(self, symbols):
        await asyncio.sleep(30)
    monkeypatch.setattr(PriceService, "get_close_snapshots", _hang)
    monkeypatch.setattr(ps, "_PLAIN_CLOSE_TIMEOUT", 0.02)
    quote = await asyncio.wait_for(PriceService().get_quote("SPY"), 2)
    assert quote["change"] == pytest.approx(10.5865)
    assert "plain close for SPY unavailable (TimeoutError" in caplog.text


# ── the two readers of the raw profile ────────────────────────────────────────

class _DetailFMP:
    async def get_company_profile(self, ticker):
        return _profile("PCAR")

    async def get_shares_float(self, ticker):
        return {}

    async def get_analyst_estimates(self, ticker, period="annual", limit=5):
        return []

    async def get_institutional_ownership_summary(self, ticker):
        return []


@pytest.mark.asyncio
async def test_the_stock_details_route_uses_the_plain_close(world, monkeypatch):
    from app.api.v1.endpoints import stocks

    world()

    async def _none(*a, **k):
        return None

    async def _short(*a, **k):
        return {}
    monkeypatch.setattr(stocks, "get_fmp_client", lambda: _DetailFMP())
    monkeypatch.setattr(stocks, "get_short_interest", _short)
    monkeypatch.setattr(stocks, "get_delisted", _none)
    resp = await stocks.get_stock_details("PCAR")
    assert resp["change"] == resp["changes"] == pytest.approx(0.35)
    assert resp["change_percent"] == pytest.approx(0.3390, abs=1e-3)


@pytest.mark.asyncio
async def test_the_stock_header_falls_back_to_the_profile_on_the_plain_close(world, monkeypatch):
    from app.services import stock_overview_service as sos

    world()
    sos._cache.clear()
    svc = sos.StockOverviewService()
    svc.fmp = _DetailFMP()  # type: ignore[assignment]

    async def _no_quote(*a, **k):
        return {"quote": {}, "chart_data": []}
    monkeypatch.setattr(svc, "_get_volatile", _no_quote, raising=True)
    resp = await svc.get_overview_core("PCAR", chart_range="3M")
    sos._cache.clear()
    assert resp.current_price == 103.61
    assert resp.price_change == pytest.approx(0.35)
    assert resp.price_change_percent == pytest.approx(0.3390, abs=1e-3)


@pytest.mark.asyncio
async def test_the_overview_reads_no_extra_close_when_the_quote_has_a_change(world):
    from app.services.stock_overview_service import _profile_for_change

    lookups = world()
    profile = _profile("PCAR")
    assert await _profile_for_change({"change": 0.0}, profile) is profile
    assert lookups == []
    rebased = await _profile_for_change({}, profile)
    assert rebased["change"] == pytest.approx(0.35)
