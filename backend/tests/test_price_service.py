"""`price_service` — the quote-family replacement.

Covers the two invariants that matter more than the happy path:

  1. An unknown day change is ``None``, never ``0.0``. This repo has shipped the
     fabricated-zero bug more than once (the ETF "Well Diversified" badge on no data;
     `index_service` painting ``$0.00`` under a live market-status badge), and here the
     trigger is ordinary — migration 157 not yet applied, or a symbol with no stored
     close. A 0.00% day change on a user's own holdings is a wrong number, not a blank.
  2. Unlicensed symbols never reach FMP, and never reach the close snapshot. `batch-eod`
     serves ^GSPC / GCUSD / BTCUSD / EURUSD even though the per-symbol endpoint 402s them,
     so the filter is the only thing standing between us and ingesting data we did not buy.

Hermetic: FMP and Supabase are both stubbed.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Any, Dict, List

import pytest
from postgrest.exceptions import APIError, generate_default_error_message

import app.services.price_service as ps_module
from app.services.price_service import PriceService, _cache, _finite
from app.utils import supabase_errors
from tests._price_fakes import FakeCoinGecko


@pytest.fixture(autouse=True)
def _clear_cache():
    _cache.clear()
    yield
    _cache.clear()


@pytest.fixture(autouse=True)
def _forget_learned_closures():
    """The ingest's bellwether probe REGISTERS a weekday it sees no session for in the
    process-wide `market_hours._OBSERVED_CLOSURES` — so a fake empty session here used to
    leak "the market was closed on 2026-09-0x" into every later test in the process:
    `test_theme_insights_service` then computed its `as_of` a week early, but only when it
    ran after this file."""
    from app.utils import market_hours
    saved = set(market_hours._OBSERVED_CLOSURES)
    yield
    market_hours._OBSERVED_CLOSURES.clear()
    market_hours._OBSERVED_CLOSURES.update(saved)


@pytest.fixture(autouse=True)
def _fresh_failure_streak(monkeypatch):
    """The ingest's failed-cycle streak is process-wide, and its count decides WARNING vs
    ERROR — a failing test left behind would turn a later test's first failure into an
    ERROR."""
    monkeypatch.setattr(ps_module, "_eod_failed_cycles", 0)


def _screener_row(symbol: str, price: float, **over: Any) -> Dict[str, Any]:
    row = {"symbol": symbol, "companyName": f"{symbol} Inc.", "price": price,
           "volume": 1_000_000, "avgVolume": 2_000_000, "marketCap": 5_000_000_000,
           "exchangeShortName": "NASDAQ", "isEtf": False, "isFund": False}
    row.update(over)
    return row


class _FakeFMP:
    def __init__(self, screener=None, profiles=None, eod=None):
        self.screener_rows = screener or []
        self.profiles = profiles or {}
        self.eod_rows = eod or []
        self.profile_calls: List[str] = []

    async def get_company_screener(self, **kw):
        return self.screener_rows if kw.get("page", 0) == 0 else []

    async def get_company_profile(self, ticker):
        self.profile_calls.append(ticker)
        return self.profiles.get(ticker.upper(), {})

    async def get_batch_eod(self, trade_date):
        return self.eod_rows


def _install(monkeypatch, fake: _FakeFMP):
    monkeypatch.setattr(ps_module, "get_fmp_client", lambda: fake)
    return fake


# ── shaping ────────────────────────────────────────────────────────────────────────

def test_output_is_quote_shaped_with_both_percentage_spellings():
    """39 call sites read these keys directly; 32 use one spelling and 25 the other."""
    row = PriceService._shape(
        symbol="AAPL", name="Apple Inc.", price=100.0, previous_close=95.0,
        change=5.0, change_pct=5.263, volume=1.0, avg_volume=2.0,
        market_cap=3.0, exchange="NASDAQ",
    )
    for key in ("symbol", "name", "price", "change", "changePercentage",
                "changesPercentage", "previousClose", "volume", "avgVolume",
                "marketCap", "exchange"):
        assert key in row, f"consumers read {key!r}"
    assert row["changePercentage"] == row["changesPercentage"]


@pytest.mark.parametrize("value,expected", [
    (1.5, 1.5), ("2.5", 2.5), (0, 0.0), (-3, -3.0),
    (None, None), ("", None), ("abc", None), ([], None), ({}, None),
    (float("nan"), None), (float("inf"), None), (float("-inf"), None),
    (True, None), (False, None),
])
def test_finite_rejects_every_non_number(value, expected):
    """NaN defeats both `<= 0` guards and `except (TypeError, ValueError)`."""
    assert _finite(value) == expected


# ── single symbol ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_single_quote_carries_change_and_derives_previous_close(monkeypatch):
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    _install(monkeypatch, _FakeFMP(profiles={"AAPL": {
        "symbol": "AAPL", "companyName": "Apple Inc.", "price": 319.97,
        "change": -8.24, "changePercentage": -2.51059, "volume": 39_606_884,
        "averageVolume": 52_997_011, "marketCap": 4_699_513_299_320, "exchange": "NASDAQ",
    }}))
    q = await PriceService().get_quote("aapl")
    assert q["symbol"] == "AAPL" and q["price"] == 319.97
    assert q["changePercentage"] == -2.51059
    # profile has no previousClose field; price - change reconstructs it. Verified
    # against the real batch-eod close for the prior session: 328.21.
    assert q["previousClose"] == pytest.approx(328.21, abs=0.01)


@pytest.mark.asyncio
@pytest.mark.parametrize("symbol", ["^GSPC", "GCUSD", "EURUSD"])
async def test_blocked_symbols_return_none_without_calling_fmp(monkeypatch, symbol):
    """Index / commodity / FX have NO licensed source, so they stay empty.

    ⚠️ BTCUSD was a member of this list and has deliberately moved to the test below.
    Crypto is blocked on FMP but licensed on CoinGecko, so `{}` is no longer the right
    answer for it — see `test_crypto_is_routed_to_coingecko_not_refused`.
    """
    fake = _install(monkeypatch, _FakeFMP())
    assert await PriceService().get_quote(symbol) == {}
    assert fake.profile_calls == [], "an unlicensed symbol must not reach FMP at all"


@pytest.mark.asyncio
async def test_crypto_is_routed_to_coingecko_not_refused(monkeypatch):
    """A crypto pair must come back with a REAL price, and must not touch FMP.

    Returning `{}` here is what made crypto price alerts silently never fire, Tracking
    rows render $0.00, and a BTC alert get created with a NULL baseline.

    ⚠️ This test MUST stub CoinGecko. Without a stub the hermetic guard raises
    `NetworkCallInTests`, `_crypto_quotes` swallows it (deliberately — an outage must
    not break the equity half of a mixed batch), and the old `== {}` assertion passed
    for entirely the wrong reason. That false pass was real and is why `FakeCoinGecko`
    exists.
    """
    _cache.clear()
    fmp = _install(monkeypatch, _FakeFMP())
    cg = FakeCoinGecko({"BTC": 78_813.0})
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)

    quote = await PriceService().get_quote("BTCUSD")

    assert quote["symbol"] == "BTCUSD"
    assert quote["price"] == 78_813.0
    # Both spellings, or roughly half the consumers read a blank field.
    assert quote["changePercentage"] == quote["changesPercentage"] == 1.0
    # previousClose is DERIVED from the 24h change, never defaulted to the price
    # itself (which would put the dashed reference line exactly on the last tick).
    assert quote["previousClose"] == pytest.approx(78_813.0 - 788.13)
    assert fmp.profile_calls == [], "crypto must not reach FMP even now that it resolves"


@pytest.mark.asyncio
async def test_a_coingecko_outage_degrades_crypto_without_breaking_equities(monkeypatch):
    """A mixed batch must still serve its equity half when CoinGecko is down."""
    _cache.clear()
    _install(monkeypatch, _FakeFMP(screener=[_screener_row("AAPL", 319.97)]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    monkeypatch.setattr(
        "app.integrations.coingecko.get_coingecko_client",
        lambda: FakeCoinGecko({"BTC": 1.0}, fail=True),
    )

    rows = await PriceService().get_quotes(["AAPL", "BTCUSD"])

    assert "BTCUSD" not in rows, "an unknown price must be ABSENT, never a fabricated 0.0"
    assert rows["AAPL"]["price"] == 319.97, "the equity half must survive the outage"


@pytest.mark.asyncio
async def test_a_crypto_batch_costs_exactly_one_upstream_call(monkeypatch):
    """The binding constraint is 100k calls/MONTH, so batching is a budget invariant."""
    _cache.clear()
    _install(monkeypatch, _FakeFMP())
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    cg = FakeCoinGecko({"BTC": 1.0, "ETH": 2.0, "SOL": 3.0})
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)

    rows = await PriceService().get_quotes(["BTCUSD", "ETHUSD", "SOLUSD"])

    assert set(rows) == {"BTCUSD", "ETHUSD", "SOLUSD"}
    assert len(cg.markets_calls) == 1, f"fanned out into {len(cg.markets_calls)} calls"


@pytest.mark.asyncio
async def test_previous_close_is_omitted_when_the_24h_change_is_unknown(monkeypatch):
    """`price - 0` would put the dashed reference line exactly on the last tick.

    That reads as "flat since yesterday" — plausible, confident, and fabricated.
    An unknown reference must be None (invariant #1), which every consumer already
    guards for.
    """
    _cache.clear()
    _install(monkeypatch, _FakeFMP())
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client",
                        lambda: FakeCoinGecko({"BTC": 78_813.0}, omit_change=True))

    quote = (await PriceService().get_quotes(["BTCUSD"]))["BTCUSD"]

    assert quote["price"] == 78_813.0
    assert quote["previousClose"] is None, "an unknown reference must not equal the price"
    assert quote["change"] is None


@pytest.mark.asyncio
async def test_a_row_with_no_price_is_omitted_never_rendered_as_zero(monkeypatch):
    """CoinGecko lists coins it cannot currently price; `$0.00` is the shipped bug."""
    _cache.clear()
    _install(monkeypatch, _FakeFMP())
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client",
                        lambda: FakeCoinGecko({"BTC": 78_813.0}, null_price=True))

    rows = await PriceService().get_quotes(["BTCUSD"])

    assert rows == {}, f"an unpriceable coin must be ABSENT, got {rows}"


@pytest.mark.asyncio
async def test_rows_are_keyed_by_coin_id_not_response_order(monkeypatch):
    """`/coins/markets` sorts by market cap, so a positional zip misattributes prices.

    `FakeCoinGecko` returns its rows REVERSED against the request for exactly this
    reason — a zip-based implementation would hand BTC's price to SOL.
    """
    _cache.clear()
    _install(monkeypatch, _FakeFMP())
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    cg = FakeCoinGecko({"BTC": 78_813.0, "SOL": 103.63})
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)

    rows = await PriceService().get_quotes(["BTCUSD", "SOLUSD"])

    assert rows["BTCUSD"]["price"] == 78_813.0
    assert rows["SOLUSD"]["price"] == 103.63


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{}, [], None])
async def test_empty_profile_yields_an_empty_dict_not_a_zero_quote(monkeypatch, payload):
    fake = _FakeFMP()
    fake.profiles = {"AAPL": payload}
    _install(monkeypatch, fake)
    assert await PriceService().get_quote("AAPL") == {}


@pytest.mark.asyncio
async def test_upstream_failure_degrades_to_an_empty_quote(monkeypatch):
    class _Boom(_FakeFMP):
        async def get_company_profile(self, ticker):
            raise RuntimeError("upstream down")
    _install(monkeypatch, _Boom())
    assert await PriceService().get_quote("AAPL") == {}


@pytest.mark.asyncio
async def test_blank_symbol_is_not_a_request(monkeypatch):
    fake = _install(monkeypatch, _FakeFMP())
    for bad in ["", "   ", None]:
        assert await PriceService().get_quote(bad) == {}
    assert fake.profile_calls == []


# ── batch ──────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_batch_without_stored_closes_reports_unknown_change_not_zero(monkeypatch):
    """THE INVARIANT. Before migration 157 lands, every batch row hits this path."""
    _install(monkeypatch, _FakeFMP(screener=[_screener_row("AAPL", 319.97)]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))

    out = await PriceService().get_quotes(["AAPL"])
    q = out["AAPL"]
    assert q["price"] == 319.97, "the price is known and must still be served"
    assert q["change"] is None, "0.0 here would be a fabricated day change"
    assert q["changePercentage"] is None
    assert q["changesPercentage"] is None
    assert q["previousClose"] is None


@pytest.mark.asyncio
async def test_batch_computes_change_against_the_stored_close(monkeypatch):
    _install(monkeypatch, _FakeFMP(screener=[_screener_row("AAPL", 110.0)]))
    monkeypatch.setattr(PriceService, "_select_closes",
                        staticmethod(lambda syms: [{"symbol": "AAPL", "close": 100.0}]))
    q = (await PriceService().get_quotes(["AAPL"]))["AAPL"]
    assert q["previousClose"] == 100.0
    assert q["change"] == pytest.approx(10.0)
    assert q["changePercentage"] == pytest.approx(10.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_close", [0, -5, float("nan"), float("inf"), None, "x"])
async def test_a_bad_previous_close_never_produces_a_division_or_a_zero(monkeypatch, bad_close):
    """A zero close would be a ZeroDivisionError; a NaN would poison the percentage."""
    _install(monkeypatch, _FakeFMP(screener=[_screener_row("AAPL", 110.0)]))
    monkeypatch.setattr(PriceService, "_select_closes",
                        staticmethod(lambda syms: [{"symbol": "AAPL", "close": bad_close}]))
    q = (await PriceService().get_quotes(["AAPL"]))["AAPL"]
    assert q["price"] == 110.0
    assert q["change"] is None and q["changePercentage"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_price", [float("nan"), float("inf"), None, "x"])
async def test_a_row_with_no_real_price_is_dropped_entirely(monkeypatch, bad_price):
    """Better absent than present-at-zero — the caller drops the tile."""
    _install(monkeypatch, _FakeFMP(screener=[_screener_row("AAPL", bad_price)]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    assert "AAPL" not in await PriceService().get_quotes(["AAPL"])


@pytest.mark.asyncio
async def test_batch_excludes_unlicensed_symbols(monkeypatch):
    """Index / commodity stay excluded. BTCUSD no longer belongs in that list.

    ⚠️ This test kept BTCUSD in its input and asserted it was excluded, which stayed
    green after crypto started routing to CoinGecko — but only because the hermetic
    guard blocked the socket and `_crypto_quotes` swallowed the error. Stub CoinGecko
    so the assertion means what it says, and assert crypto is now PRESENT.
    """
    _cache.clear()
    _install(monkeypatch, _FakeFMP(screener=[_screener_row("AAPL", 100.0)]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client",
                        lambda: FakeCoinGecko({"BTC": 78_813.0}))
    out = await PriceService().get_quotes(["AAPL", "^GSPC", "BTCUSD", "GCUSD"])
    assert set(out) == {"AAPL", "BTCUSD"}, "crypto is licensed on CoinGecko now"


@pytest.mark.asyncio
async def test_symbol_missing_from_the_universe_falls_back_to_the_single_path(monkeypatch):
    """The screener covers actively-traded US listings above the cap — not everything."""
    fake = _install(monkeypatch, _FakeFMP(
        screener=[_screener_row("AAPL", 100.0)],
        profiles={"SHOP.TO": {"symbol": "SHOP.TO", "companyName": "Shopify",
                              "price": 180.0, "change": 1.0, "changePercentage": 0.56,
                              "exchange": "TSX"}},
    ))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    out = await PriceService().get_quotes(["AAPL", "SHOP.TO"])
    assert set(out) == {"AAPL", "SHOP.TO"}
    assert fake.profile_calls == ["SHOP.TO"], "only the miss falls through"


@pytest.mark.asyncio
async def test_empty_input_makes_no_upstream_call(monkeypatch):
    fake = _install(monkeypatch, _FakeFMP())
    assert await PriceService().get_quotes([]) == {}
    assert await PriceService().get_quotes(["", "  ", None]) == {}
    assert fake.profile_calls == []


@pytest.mark.asyncio
async def test_supabase_outage_still_serves_prices(monkeypatch):
    """A missing table (pre-migration) or a DB blip must not blank the whole screen."""
    _install(monkeypatch, _FakeFMP(screener=[_screener_row("AAPL", 100.0)]))
    def _boom(symbols): raise RuntimeError("PGRST205 relation missing")
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(_boom))
    q = (await PriceService().get_quotes(["AAPL"]))["AAPL"]
    assert q["price"] == 100.0 and q["changePercentage"] is None


# ── daily ingest ───────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_ingest_drops_every_unlicensed_symbol(monkeypatch):
    """🔴 The compliance filter. batch-eod serves these; no purchased package covers them."""
    captured: List[Dict[str, Any]] = []
    _install(monkeypatch, _FakeFMP(eod=[
        # A real US session (bellwethers present) that also carries the unlicensed
        # symbols batch-eod ships even though the per-symbol endpoint 402s them.
        {"symbol": "AAPL", "date": "2026-09-04", "close": 319.97, "volume": 1},
        {"symbol": "MSFT", "date": "2026-09-04", "close": 499.70, "volume": 1},
        {"symbol": "^GSPC", "date": "2026-09-04", "close": 7718.6, "volume": 1},
        {"symbol": "GCUSD", "date": "2026-09-04", "close": 4476.6, "volume": 1},
        {"symbol": "BTCUSD", "date": "2026-09-04", "close": 79675.12, "volume": 1},
        {"symbol": "EURUSD", "date": "2026-09-04", "close": 1.1, "volume": 1},
    ]))
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: captured.extend(p) or len(p)))
    written = await PriceService().refresh_close_snapshot("2026-09-04")
    assert written == 2
    assert [r["symbol"] for r in captured] == ["AAPL", "MSFT"], (
        "an unlicensed close must never be persisted — this filter is the only thing "
        "preventing ingest through FMP's own enforcement gap"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("close", [0, -1, float("nan"), float("inf"), None, "junk"])
async def test_ingest_rejects_unusable_closes(monkeypatch, close):
    """A row with an unusable close is DROPPED while the rest of the session is written.

    ⚠️ This used to feed a lone `{"symbol": "AAPL", "close": <bad>}` row, which fails the
    bellwether quorum — so the ingest bailed at the "no session" branch and the
    `close is None or close <= 0` filter this test names was never reached. All six
    parametrised values were equivalent no-ops asserting the same unrelated early return.
    """
    captured: List[Dict[str, Any]] = []
    bad = {"symbol": "BADX", "date": "2026-09-04", "close": close, "volume": 1000}
    _install(monkeypatch, _SessionFMP({
        "2026-09-04": _session("2026-09-04", bad),
        "2026-09-03": _session("2026-09-03", {**bad, "date": "2026-09-03"}),
    }))
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: captured.extend(p) or len(p)))
    written = await PriceService().refresh_close_snapshot("2026-09-04")

    symbols = [r["symbol"] for r in captured]
    assert "BADX" not in symbols, f"a close of {close!r} was persisted"
    # ...and the good rows still land, which is what proves the filter is per-row rather
    # than an early return that happens to write nothing.
    assert symbols == ["AAPL", "MSFT"] and written == 2


@pytest.mark.asyncio
async def test_ingest_survives_an_upstream_failure(monkeypatch):
    class _Boom(_FakeFMP):
        async def get_batch_eod(self, trade_date):
            raise RuntimeError("upstream down")
    _install(monkeypatch, _Boom())
    assert await PriceService().refresh_close_snapshot("2026-09-04") == 0


@pytest.mark.asyncio
async def test_ingest_of_an_empty_session_writes_nothing(monkeypatch):
    """A market holiday returns no rows; the previous snapshot must survive untouched."""
    _install(monkeypatch, _FakeFMP(eod=[]))
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: pytest.fail("must not write")))
    assert await PriceService().refresh_close_snapshot("2026-09-07") == 0


@pytest.mark.parametrize("today,expected", [
    (date(2026, 9, 8), "2026-09-07"),   # Tue -> Mon
    (date(2026, 9, 7), "2026-09-04"),   # Mon -> Fri (skips the weekend)
    (date(2026, 9, 6), "2026-09-04"),   # Sun -> Fri
    (date(2026, 9, 5), "2026-09-04"),   # Sat -> Fri
])
def test_last_trading_day_skips_weekends(today, expected):
    assert PriceService._last_trading_day(today) == expected


# ── the denominator bug (migration 158) ────────────────────────────────────────────
#
# Found by cross-checking the batch path against `profile`: the batch path called AAPL
# flat (+0.00%) at the same instant `profile` reported -2.51%. Both were reading correct
# data — the batch path was just dividing by the wrong session.

@pytest.mark.parametrize("price,close,prev,expected,why", [
    # Market OPEN: the live price has moved off the stored close, so that close is the
    # session boundary and the right denominator.
    (110.0, 100.0, 90.0, 100.0, "open market uses the latest close"),
    # Market CLOSED: the live price IS the latest close. Using it would give exactly
    # 0.00% — the bug. The session before it is the right denominator.
    (100.0, 100.0, 90.0, 90.0, "closed market must step back one session"),
    # Float round-tripping through JSON and Postgres NUMERIC must not read as "moved".
    (100.0000000001, 100.0, 90.0, 90.0, "epsilon tolerance, still 'equal'"),
    # Degraded rows: an unknown denominator is None, never a silent substitute.
    (100.0, 100.0, None, None, "no prior session -> unknown, not 0%"),
    (110.0, None, 90.0, 90.0, "no latest close -> fall back to the prior one"),
    (None, 100.0, 90.0, None, "no price -> nothing to compare"),
    (100.0, None, None, None, "nothing stored at all"),
])
def test_denominator_picks_the_session_before_the_price(price, close, prev, expected, why):
    snap = {"close": close, "previous_close": prev}
    assert PriceService._pick_denominator(price, snap) == expected, why


def test_denominator_with_no_snapshot_row_is_unknown():
    assert PriceService._pick_denominator(100.0, None) is None


@pytest.mark.asyncio
async def test_closed_market_reports_the_last_sessions_move_not_zero(monkeypatch):
    """THE REGRESSION. Overnight, at weekends and on holidays, price == close.

    Before 158 this produced +0.00% on every tile — a fabricated flat market, and the
    exact failure class `price_service` exists to prevent.
    """
    _install(monkeypatch, _FakeFMP(screener=[_screener_row("AAPL", 319.97)]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: [
        {"symbol": "AAPL", "close": 319.97, "previous_close": 328.21},
    ]))
    q = (await PriceService().get_quotes(["AAPL"]))["AAPL"]
    assert q["change"] == pytest.approx(-8.24, abs=0.01)
    assert q["changePercentage"] == pytest.approx(-2.51, abs=0.01), (
        "must match what FMP profile reports for the same instant"
    )


@pytest.mark.asyncio
async def test_open_market_measures_from_the_previous_close(monkeypatch):
    _install(monkeypatch, _FakeFMP(screener=[_screener_row("AAPL", 330.0)]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: [
        {"symbol": "AAPL", "close": 319.97, "previous_close": 328.21},
    ]))
    q = (await PriceService().get_quotes(["AAPL"]))["AAPL"]
    assert q["previousClose"] == 319.97, "an in-progress session measures from yesterday"
    assert q["changePercentage"] == pytest.approx((330.0 / 319.97 - 1) * 100, abs=0.01)


# ── two-session ingest ─────────────────────────────────────────────────────────────

def _eod(symbol: str, d: str, close: float):
    return {"symbol": symbol, "date": d, "close": close, "volume": 1000}


def _session(d: str, *extra: dict) -> list:
    """One US trading session's rows.

    Always carries the bellwethers `_is_us_session` probes for. `batch-eod` is a GLOBAL
    feed, so "there are rows" does not mean the US traded — on Labor Day 2026-09-07 it
    returned 40,159 international rows with AAPL absent. A fixture without them is not a
    US session and the ingest is right to reject it.
    """
    return [_eod("AAPL", d, 100.0), _eod("MSFT", d, 200.0), *extra]


class _SessionFMP(_FakeFMP):
    """batch-eod keyed by date, so holiday gaps can be simulated."""

    def __init__(self, sessions):
        super().__init__()
        self.sessions = sessions
        self.requested: List[str] = []

    async def get_batch_eod(self, trade_date):
        self.requested.append(trade_date)
        return self.sessions.get(trade_date, [])


@pytest.mark.asyncio
async def test_ingest_pairs_the_two_most_recent_sessions(monkeypatch):
    captured: List[Dict[str, Any]] = []
    _install(monkeypatch, _SessionFMP({
        "2026-09-04": _session("2026-09-04", _eod("ZZZ", "2026-09-04", 319.97)),
        "2026-09-03": _session("2026-09-03", _eod("ZZZ", "2026-09-03", 328.21)),
    }))
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: captured.extend(p) or len(p)))
    assert await PriceService().refresh_close_snapshot("2026-09-04") == 3
    row = next(r for r in captured if r["symbol"] == "ZZZ")
    assert row["close"] == 319.97
    assert row["previous_close"] == 328.21
    assert row["previous_trade_date"] == "2026-09-03"


@pytest.mark.asyncio
async def test_ingest_walks_back_over_a_market_holiday(monkeypatch):
    """A holiday is a weekday with no session — Labor Day is how this was found."""
    fake = _install(monkeypatch, _SessionFMP({
        "2026-09-04": _session("2026-09-04"),
        "2026-09-03": _session("2026-09-03"),
        # Labor Day: a WEEKDAY with rows — international exchanges traded — but no US
        # session, so no bellwethers. This is the exact shape that fooled the old check.
        "2026-09-07": [_eod("SHOP.TO", "2026-09-07", 90.0),
                       _eod("2205.HK", "2026-09-07", 3.0)],
    }))
    captured: List[Dict[str, Any]] = []
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: captured.extend(p) or len(p)))
    await PriceService().refresh_close_snapshot("2026-09-07")

    assert "2026-09-07" in fake.requested, "it must try the holiday first"
    assert "2026-09-04" in fake.requested, "then step back to the real session"

    # ⚠️ Assert on SYMBOLS, not the row count. Mutation-testing caught this: with the
    # broken "any rows means a session" check the job accepts Labor Day and writes the two
    # international rows instead — also a count of 2, so a count assertion passed happily
    # while the entire US universe was being skipped.
    written = {r["symbol"] for r in captured}
    assert "AAPL" in written and "MSFT" in written, (
        f"must ingest the US session, got {sorted(written)}"
    )
    assert "SHOP.TO" not in written, (
        "the Labor Day international rows must not be mistaken for a US session"
    )
    assert all(r["trade_date"] == "2026-09-04" for r in captured)


@pytest.mark.asyncio
async def test_ingest_without_a_prior_session_writes_nothing(monkeypatch):
    """⚠️ THIS TEST'S EXPECTATION WAS INVERTED on 2026-09-07, by evidence.

    It used to assert the opposite — "half the data is better than none: price still
    renders, change % reads unknown" — and that reasoning was simply wrong. The upsert
    replaces the whole row, so writing a close with no prior session sets
    `previous_close = NULL` on EVERY symbol, destroying a denominator that was still
    perfectly good.

    Observed in production hours later: the hourly loop hit FMP's burst limiter on the
    second batch-eod call and nulled `previous_close` across all 63,394 rows, turning the
    day change into "unknown" app-wide long after a successful ingest had populated it.

    Skipping is strictly safer. The stored (close, previous_close) pair stays internally
    consistent, yesterday's close is still yesterday's close, and the loop retries within
    the hour. A first-ever ingest into an empty table needs both calls to succeed, which
    the rate-limit backoff makes the normal case.
    """
    _install(monkeypatch, _SessionFMP({"2026-09-04": _session("2026-09-04")}))
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: pytest.fail(
                            "must not write — this is the destructive partial write"
                        )))
    assert await PriceService().refresh_close_snapshot("2026-09-04") == 0


@pytest.mark.asyncio
async def test_session_lookback_is_bounded(monkeypatch):
    """An upstream returning nothing forever must terminate, not spin."""
    fake = _install(monkeypatch, _SessionFMP({}))
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: pytest.fail("must not write")))
    assert await PriceService().refresh_close_snapshot("2026-09-04") == 0
    assert len(fake.requested) <= 12, f"unbounded lookback: {len(fake.requested)} calls"


@pytest.mark.parametrize("start,expected", [
    ("2026-09-07", "2026-09-04"),   # Mon -> Fri
    ("2026-09-04", "2026-09-03"),   # Fri -> Thu
    ("2026-09-08", "2026-09-07"),   # Tue -> Mon (holiday handled by the data, not here)
])
def test_step_back_skips_weekends(start, expected):
    assert PriceService._step_back(start) == expected


# ── rate-limit backoff on the bulk ingest ──────────────────────────────────────────
#
# Found in production: a full ingest makes TWO ~12 MB batch-eod calls back to back, and
# FMP's burst limiter rejected the second almost every time. The failure was silent in the
# worst way — 62,893 closes written correctly, every `previous_close` NULL, and the day
# change therefore unknown across the whole app.

@pytest.mark.asyncio
async def test_a_rate_limited_batch_eod_is_retried(monkeypatch):
    from app.integrations.fmp import FMPRateLimitException

    attempts = {"n": 0}

    class _Limited(_SessionFMP):
        async def get_batch_eod(self, trade_date):
            self.requested.append(trade_date)
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise FMPRateLimitException("burst limit")
            return self.sessions.get(trade_date, [])

    _install(monkeypatch, _Limited({
        "2026-09-04": _session("2026-09-04"),
        "2026-09-03": _session("2026-09-03"),
    }))
    monkeypatch.setattr(ps_module, "_RATE_LIMIT_BACKOFF_SECONDS", 0)
    captured: List[Dict[str, Any]] = []
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: captured.extend(p) or len(p)))

    assert await PriceService().refresh_close_snapshot("2026-09-04") == 2
    assert attempts["n"] >= 2, "the rate-limited call must be retried, not abandoned"
    assert next(r for r in captured if r["symbol"] == "AAPL")["previous_close"] == 100.0, (
        "the whole point of the retry: without it the prior session is lost and every "
        "day change silently reads as unknown"
    )


@pytest.mark.asyncio
async def test_a_persistent_rate_limit_gives_up_rather_than_spinning(monkeypatch):
    from app.integrations.fmp import FMPRateLimitException

    calls = {"n": 0}

    class _AlwaysLimited(_SessionFMP):
        async def get_batch_eod(self, trade_date):
            calls["n"] += 1
            raise FMPRateLimitException("still limited")

    _install(monkeypatch, _AlwaysLimited({}))
    monkeypatch.setattr(ps_module, "_RATE_LIMIT_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: pytest.fail("must not write")))
    assert await PriceService().refresh_close_snapshot("2026-09-04") == 0
    assert calls["n"] <= 8, f"unbounded retry: {calls['n']} calls"


@pytest.mark.asyncio
async def test_a_non_rate_limit_error_is_not_retried(monkeypatch, caplog):
    """Backoff is for a transient burst limit; a real error must fail fast."""
    calls = {"n": 0}

    class _Broken(_SessionFMP):
        async def get_batch_eod(self, trade_date):
            calls["n"] += 1
            raise RuntimeError("upstream down")

    _install(monkeypatch, _Broken({}))
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: pytest.fail("must not write")))
    with caplog.at_level(logging.INFO, logger=ps_module.logger.name):
        assert await PriceService().refresh_close_snapshot("2026-09-04") == 0
    assert calls["n"] == 1, "a hard error must not be retried"
    # An UNEXPECTED error stays loud on its first occurrence, with its stack — only the
    # known-transient upstream failures are demoted to WARNING.
    errors = [r for r in caplog.records
              if r.levelno == logging.ERROR and "batch-eod failed" in r.getMessage()]
    assert len(errors) == 1 and errors[0].exc_info, "an unexpected error must log ERROR + stack"


# ── a transient upstream failure is a WARNING until it is sustained ────────────────
#
# Found in production 2026-09-30: FMP sent nothing for 30 s on every attempt of three
# hourly cycles (`ReadTimeout` → `FMPUnavailableException`), then answered normally at the
# next hour. Each cycle was a redundant refresh of a session already stored, nothing was
# written, and the loop healed itself — but the failure logged at ERROR and paged. A
# sustained run must still escalate before day changes go stale at 04:00 ET.

def _records(caplog, level, needle):
    return [r for r in caplog.records if r.levelno == level and needle in r.getMessage()]


class _UnavailableOn(_SessionFMP):
    """batch-eod raising `FMPUnavailableException` for the dates in `down`."""

    def __init__(self, sessions, down):
        super().__init__(sessions)
        self.down = set(down)

    async def get_batch_eod(self, trade_date):
        from app.integrations.fmp import FMPUnavailableException

        self.requested.append(trade_date)
        if trade_date in self.down:
            raise FMPUnavailableException(
                "FMP request to batch-eod failed after 3 attempts: ReadTimeout"
            )
        return self.sessions.get(trade_date, [])


def _two_sessions():
    return {
        "2026-09-04": _session("2026-09-04"),
        "2026-09-03": _session("2026-09-03"),
    }


@pytest.mark.asyncio
async def test_a_transient_latest_failure_is_a_warning_and_writes_nothing(monkeypatch, caplog):
    fake = _install(monkeypatch, _UnavailableOn(_two_sessions(), down={"2026-09-04"}))
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: pytest.fail("must not write")))
    with caplog.at_level(logging.INFO, logger=ps_module.logger.name):
        assert await PriceService().refresh_close_snapshot("2026-09-04") == 0

    assert fake.requested == ["2026-09-04"], (
        "no in-process retry and no lookback past a FAILED fetch — the client already "
        f"made its attempts; got {fake.requested}"
    )
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR], (
        "one transient failure that the hourly loop retries must not page"
    )
    assert _records(caplog, logging.WARNING, "NOT refreshed: latest batch-eod fetch for 2026-09-04")
    assert not _records(caplog, logging.WARNING, "no batch-eod session found"), (
        "a failed fetch is not an absent session — the old line said it was"
    )


@pytest.mark.asyncio
async def test_a_sustained_latest_failure_escalates_to_error(monkeypatch, caplog):
    _install(monkeypatch, _UnavailableOn(_two_sessions(), down={"2026-09-04"}))
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: pytest.fail("must not write")))
    svc = PriceService()
    levels = []
    for _ in range(4):
        caplog.clear()
        with caplog.at_level(logging.INFO, logger=ps_module.logger.name):
            assert await svc.refresh_close_snapshot("2026-09-04") == 0
        line = [r for r in caplog.records if "NOT refreshed" in r.getMessage()]
        assert len(line) == 1
        levels.append(line[0].levelno)
    assert levels == [logging.WARNING, logging.WARNING, logging.ERROR, logging.ERROR], (
        "WARNING for the first two cycles, then ERROR from the third ON — `>=`, not `==`"
    )


@pytest.mark.parametrize("prior_error", ["unavailable", "rate_limit_exhausted"])
@pytest.mark.asyncio
async def test_a_sustained_prior_session_failure_escalates_to_error(
    monkeypatch, caplog, prior_error,
):
    """🔴 The case a PER-CALL count never escalates: the latest fetch succeeds every cycle
    and only the prior one fails. A streak reset by any successful call went 0 → 1 every
    hour forever, so a prior-session outage — the exact shape of the 2026-09-07 incident —
    would have logged WARNING until day changes went stale. Counted per CYCLE instead."""
    from app.integrations.fmp import FMPRateLimitException, FMPUnavailableException

    class _PriorDown(_SessionFMP):
        async def get_batch_eod(self, trade_date):
            self.requested.append(trade_date)
            if trade_date == "2026-09-03":
                if prior_error == "unavailable":
                    raise FMPUnavailableException("FMP request to batch-eod failed: ReadTimeout")
                raise FMPRateLimitException("burst limit")
            return self.sessions.get(trade_date, [])

    _install(monkeypatch, _PriorDown(_two_sessions()))
    monkeypatch.setattr(ps_module, "_RATE_LIMIT_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: pytest.fail(
                            "must not write — this would null previous_close on every row"
                        )))
    svc = PriceService()
    levels = []
    for _ in range(3):
        caplog.clear()
        with caplog.at_level(logging.INFO, logger=ps_module.logger.name):
            assert await svc.refresh_close_snapshot("2026-09-04") == 0
        line = [r for r in caplog.records if "NOT refreshed: prior" in r.getMessage()]
        assert len(line) == 1, [r.getMessage() for r in caplog.records]
        levels.append(line[0].levelno)
        # The cycle line is the ONLY thing that may log ERROR: not the transient give-up
        # (mutation-tested — a narrower match let the generic arm's ERROR through), and
        # not the empty-prior-session abort, which a FAILED prior fetch must not reach.
        other_errors = [r.getMessage() for r in caplog.records
                        if r.levelno >= logging.ERROR and "NOT refreshed" not in r.getMessage()]
        assert not other_errors, other_errors
    assert levels == [logging.WARNING, logging.WARNING, logging.ERROR]


@pytest.mark.asyncio
async def test_a_successful_write_resets_the_failure_streak(monkeypatch, caplog):
    fake = _install(monkeypatch, _UnavailableOn(_two_sessions(), down={"2026-09-04"}))
    captured: List[Dict[str, Any]] = []
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: captured.extend(p) or len(p)))
    svc = PriceService()
    for _ in range(2):
        assert await svc.refresh_close_snapshot("2026-09-04") == 0
    assert ps_module._eod_failed_cycles == 2

    fake.down.clear()                                   # FMP recovers
    assert await svc.refresh_close_snapshot("2026-09-04") == 2
    assert ps_module._eod_failed_cycles == 0

    fake.down.add("2026-09-04")                         # and fails again
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=ps_module.logger.name):
        assert await svc.refresh_close_snapshot("2026-09-04") == 0
    line = [r for r in caplog.records if "NOT refreshed" in r.getMessage()]
    assert len(line) == 1 and line[0].levelno == logging.WARNING, (
        "a new streak starts at 1 — without the reset this third failure would page"
    )


@pytest.mark.asyncio
async def test_a_non_write_abort_does_not_reset_the_streak(monkeypatch):
    """Only a successful WRITE ends a streak. A cycle that aborts for another reason (here:
    no US session inside the lookback) neither proves FMP healthy for the ingest nor
    refreshes the snapshot, so it must not hide a run of failed fetches."""
    monkeypatch.setattr(ps_module, "_eod_failed_cycles", 2)
    _install(monkeypatch, _SessionFMP({}))
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: pytest.fail("must not write")))
    assert await PriceService().refresh_close_snapshot("2026-09-04") == 0
    assert ps_module._eod_failed_cycles == 2


@pytest.mark.asyncio
async def test_a_missing_prior_session_never_nulls_a_good_previous_close(monkeypatch):
    """🔴 Observed in production 2026-09-07 — a destructive partial write.

    The upsert replaces the whole row, so writing a batch with no prior-session data sets
    `previous_close = NULL` on every symbol. The hourly loop did exactly that: the second
    batch-eod call was rate-limited, and the job nulled the denominator across all 63,394
    rows hours after a successful ingest had populated it, turning the day change into
    "unknown" app-wide.

    Skipping is always safe — the stored (close, previous_close) pair stays internally
    consistent and the loop retries within the hour.
    """
    # ⚠️ THE FIXTURE MUST CARRY THE BELLWETHERS. It used to be a lone AAPL row, which
    # fails `_is_us_session` (needs 2 of AAPL/MSFT/SPY) — so `refresh_close_snapshot`
    # returned 0 from the "no session" branch and NEVER REACHED the `prev_by_symbol`
    # guard this test is named for. It passed for the wrong reason, and the guard
    # protecting a real production incident was untested. Verified:
    #   _is_us_session([AAPL only])   -> False
    #   _is_us_session([AAPL + MSFT]) -> True
    _install(monkeypatch, _SessionFMP({
        "2026-09-04": _session("2026-09-04"),
        # nothing for any earlier session — so the PRIOR fetch comes back empty and the
        # abort guard is what has to stop the write.
    }))
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: pytest.fail(
                            "must not write — this would null previous_close on every row"
                        )))
    assert await PriceService().refresh_close_snapshot("2026-09-04") == 0


@pytest.mark.asyncio
async def test_a_truncated_prior_session_never_nulls_previous_close(monkeypatch):
    """The abort must key on COVERAGE, not merely on emptiness.

    The original guard fired only when the prior session was completely empty. A truncated
    response — FMP returning a few hundred of ~65,000 rows — sailed past it, and every
    symbol missing from that short list was written with `previous_close = NULL`. Same
    destructive partial write as the 2026-09-07 incident, just quieter: it degrades a
    fraction of the market instead of all of it, so nothing looks obviously broken.

    Here the latest session has four symbols and the prior one covers a single symbol.
    """
    latest = _session(
        "2026-09-04",
        *[_eod(sym, "2026-09-04", 300.0) for sym in ("NVDA", "TSLA", "AMD", "GOOG")],
    )                                                   # 6 symbols
    # ⚠️ The truncated session must still carry the BELLWETHERS. A fixture without them
    # fails `_is_us_session`, so `_fetch_latest_session` returns nothing and the ORIGINAL
    # `if not prev_by_symbol` guard fires — the test would then pass without ever
    # exercising the coverage floor it is named for. Caught by mutation-testing.
    truncated = _session("2026-09-03")                  # 2 of 6 -> 33% coverage
    _install(monkeypatch, _SessionFMP({
        "2026-09-04": latest,
        "2026-09-03": truncated,
    }))
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: pytest.fail(
                            "wrote a truncated prior session — this nulls previous_close "
                            "on every symbol it omits"
                        )))
    assert await PriceService().refresh_close_snapshot("2026-09-04") == 0


@pytest.mark.asyncio
async def test_a_healthy_prior_session_still_writes(monkeypatch):
    """Anti-over-correction: the coverage floor must not block an ordinary ingest.

    Real sessions differ a little at the edges (a halt, a new listing), so the floor is set
    well below parity rather than at it.
    """
    captured: List[Dict[str, Any]] = []
    _install(monkeypatch, _SessionFMP({
        "2026-09-04": _session("2026-09-04", _eod("NVDA", "2026-09-04", 300.0)),
        "2026-09-03": _session("2026-09-03"),          # 2 of 3 — a normal edge difference
    }))
    monkeypatch.setattr(PriceService, "_upsert_closes",
                        staticmethod(lambda p: captured.extend(p) or len(p)))
    assert await PriceService().refresh_close_snapshot("2026-09-04") == 3
    with_prev = [r for r in captured if r["previous_close"] is not None]
    assert {r["symbol"] for r in with_prev} == {"AAPL", "MSFT"}


# ── the close write survives one edge blip (PYTHON-FASTAPI-54) ─────────────────────

def _edge_502() -> APIError:
    """The real shape: a Cloudflare HTML page postgrest could not parse (an int `.code`)."""
    response = type("R", (), {"status_code": 502, "content": b"<html>502 Bad Gateway</html>"})()
    return APIError(generate_default_error_message(response))


class _CloseTable:
    """`market_close_snapshot`, failing the POSTs numbered in `fail_on` (1-based)."""

    def __init__(self, fail_on=(), error=None):
        self.fail_on, self.error = set(fail_on), error
        self.posts = 0
        self.stored: Dict[str, Dict[str, Any]] = {}
        self._chunk: List[Dict[str, Any]] = []

    def table(self, name):
        assert name == "market_close_snapshot"
        return self

    def upsert(self, chunk, on_conflict=None, returning=None):
        assert on_conflict == "symbol", "the retry is only safe because the write is keyed"
        self._chunk = chunk
        return self

    def execute(self):
        self.posts += 1
        if self.posts in self.fail_on:
            raise self.error
        self.stored.update({r["symbol"]: r for r in self._chunk})
        return type("R", (), {"data": []})()


def _close_payload(n: int) -> List[Dict[str, Any]]:
    return [{"symbol": f"S{i:05d}", "close": 1.0} for i in range(n)]


def test_one_edge_502_does_not_drop_the_rest_of_the_market(monkeypatch):
    """On 2026-10-26 one 502 on one chunk abandoned every later chunk until the next hour."""
    table = _CloseTable(fail_on={2}, error=_edge_502())
    monkeypatch.setattr(ps_module, "get_supabase", lambda: table)
    monkeypatch.setattr(supabase_errors.time, "sleep", lambda _s: None)

    written = PriceService._upsert_closes(_close_payload(2500))

    assert written == 2500
    assert len(table.stored) == 2500, "the chunks after the blip landed too"
    assert table.posts == 4, "3 chunks + the one replay"


def test_a_chunk_that_keeps_failing_stops_the_write_and_raises(monkeypatch):
    table = _CloseTable(fail_on={2, 3, 4}, error=_edge_502())
    monkeypatch.setattr(ps_module, "get_supabase", lambda: table)
    monkeypatch.setattr(supabase_errors.time, "sleep", lambda _s: None)

    with pytest.raises(APIError):
        PriceService._upsert_closes(_close_payload(2500))

    assert table.posts == 4, "1 good chunk + 3 attempts at the failing one"
    assert len(table.stored) == 1000, "the chunk before it stands; nothing after it is tried"


def test_a_real_write_error_is_never_replayed(monkeypatch):
    error = APIError({"message": "boom", "code": "23514", "hint": None, "details": None})
    table = _CloseTable(fail_on={1}, error=error)
    monkeypatch.setattr(ps_module, "get_supabase", lambda: table)
    monkeypatch.setattr(supabase_errors.time, "sleep", lambda _s: pytest.fail("no retry"))

    with pytest.raises(APIError):
        PriceService._upsert_closes(_close_payload(10))

    assert table.posts == 1


_ONE_SESSION = [
    {"symbol": "AAPL", "date": "2026-09-04", "close": 319.97, "volume": 1},
    {"symbol": "MSFT", "date": "2026-09-04", "close": 499.70, "volume": 1},
]


def _failing_upsert(error):
    def boom(_payload):
        raise error
    return staticmethod(boom)


@pytest.mark.asyncio
async def test_an_edge_outage_on_the_write_warns_then_errors_once_sustained(monkeypatch, caplog):
    """The hourly loop is the retry, so one bad cycle is not a page, but a stuck one is."""
    _install(monkeypatch, _FakeFMP(eod=_ONE_SESSION))
    monkeypatch.setattr(PriceService, "_upsert_closes", _failing_upsert(_edge_502()))

    with caplog.at_level(logging.WARNING, logger=ps_module.logger.name):
        for cycle in range(1, ps_module._EOD_FAILED_CYCLES_ESCALATE_AT):
            assert await PriceService().refresh_close_snapshot("2026-09-04") == 0
            assert ps_module._eod_failed_cycles == cycle
        assert not _records(caplog, logging.ERROR, "close upsert")
        assert _records(caplog, logging.WARNING, "close upsert for 2026-09-04 stopped")

        assert await PriceService().refresh_close_snapshot("2026-09-04") == 0
    assert _records(caplog, logging.ERROR, "close upsert for 2026-09-04 stopped")


@pytest.mark.asyncio
async def test_a_real_write_error_is_an_error_at_once_and_not_a_blip(monkeypatch, caplog):
    error = APIError({"message": "boom", "code": "23514", "hint": None, "details": None})
    _install(monkeypatch, _FakeFMP(eod=_ONE_SESSION))
    monkeypatch.setattr(PriceService, "_upsert_closes", _failing_upsert(error))

    with caplog.at_level(logging.WARNING, logger=ps_module.logger.name):
        assert await PriceService().refresh_close_snapshot("2026-09-04") == 0

    assert _records(caplog, logging.ERROR, "close upsert failed for 2026-09-04")
    assert ps_module._eod_failed_cycles == 0, "the streak counts blips, not bugs"


@pytest.mark.asyncio
async def test_a_landed_write_ends_a_blip_streak(monkeypatch):
    _install(monkeypatch, _FakeFMP(eod=_ONE_SESSION))
    monkeypatch.setattr(ps_module, "_eod_failed_cycles", 2)
    monkeypatch.setattr(PriceService, "_upsert_closes", staticmethod(lambda p: len(p)))

    assert await PriceService().refresh_close_snapshot("2026-09-04") == 2
    assert ps_module._eod_failed_cycles == 0


# ── get_quotes_checked: an outage is REPORTED, not only absorbed (2026-12-10) ─────────
#
# `get_quotes` folds every failed leg into "absent" (its contract: 18 callers rely on
# it). The portfolio score must tell "the feed was down" from "this symbol has no quote",
# or a screener outage reads as "you entered nothing" / a score over a different book.
# These drive the REAL folding, never a fake that raises.


class _DownScreenerFMP(_FakeFMP):
    async def get_company_screener(self, **kw):
        raise ps_module.FMPUnavailableException("screener 503 (simulated outage)")


@pytest.mark.asyncio
async def test_quotes_checked_reports_a_dead_universe_that_get_quotes_absorbs(monkeypatch):
    fmp = _install(monkeypatch, _DownScreenerFMP())
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    svc = PriceService()

    assert await svc.get_quotes(["AAPL", "MSFT"]) == {}, "get_quotes' contract is unchanged"
    # The second read meets the degraded memo, not the screener: still an outage.
    quotes, failed = await svc.get_quotes_checked(["AAPL", " msft "])
    assert quotes == {}
    assert failed == frozenset({"AAPL", "MSFT"})
    assert fmp.profile_calls == [], "the outage must still not fan out per symbol"


@pytest.mark.asyncio
async def test_quotes_checked_never_calls_a_missing_symbol_an_outage(monkeypatch):
    """A blocked index and an off-universe ticker are 'no quote', not a failed feed."""
    fmp = _install(monkeypatch, _FakeFMP(screener=[_screener_row("AAPL", 319.97)]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))

    quotes, failed = await PriceService().get_quotes_checked(["AAPL", "^GSPC", "ZZZZ"])

    assert set(quotes) == {"AAPL"}
    assert failed == frozenset()
    assert fmp.profile_calls == ["ZZZZ"], "the off-universe fallback still runs"


@pytest.mark.asyncio
async def test_quotes_checked_reports_a_coingecko_outage_and_forgets_it_on_recovery(monkeypatch):
    _install(monkeypatch, _FakeFMP(screener=[_screener_row("AAPL", 319.97)]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    cg = FakeCoinGecko({"BTC": 78_813.0}, fail=True)
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)
    svc = PriceService()

    quotes, failed = await svc.get_quotes_checked(["AAPL", "BTCUSD"])
    assert set(quotes) == {"AAPL"}, "the equity half survives"
    assert failed == frozenset({"BTCUSD"})
    assert await svc.get_quotes(["BTCUSD"]) == {}, "get_quotes' contract is unchanged"

    cg.fail = False
    quotes, failed = await svc.get_quotes_checked(["BTCUSD"])
    assert set(quotes) == {"BTCUSD"}
    assert failed == frozenset(), "a success clears the failure mark"
    assert ps_module._crypto_failed_key(["BTCUSD"]) not in ps_module._cache


@pytest.mark.asyncio
async def test_a_joiner_of_a_failed_crypto_fetch_also_reports_the_outage(monkeypatch):
    """The second caller joins the leader's fetch and gets `{}` back — it must still see
    that the `{}` was an outage."""
    _install(monkeypatch, _FakeFMP(screener=[_screener_row("AAPL", 1.0)]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    gate = asyncio.Event()

    class _SlowDownCoinGecko(FakeCoinGecko):
        async def get_markets(self, symbols, *, sparkline=False, strict=False):
            self.markets_calls.append(list(symbols))
            await gate.wait()
            raise RuntimeError("coingecko down")

    cg = _SlowDownCoinGecko({"BTC": 1.0})
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)
    svc = PriceService()
    key = ps_module._crypto_batch_key(["BTCUSD"])

    leader = asyncio.create_task(svc.get_quotes_checked(["BTCUSD"]))
    for _ in range(100):
        if key in ps_module._inflight:
            break
        await asyncio.sleep(0)
    assert key in ps_module._inflight, "the leader never registered its fetch"
    joiner = asyncio.create_task(svc.get_quotes_checked(["BTCUSD"]))
    for _ in range(20):
        await asyncio.sleep(0)
    gate.set()
    (q1, f1), (q2, f2) = await asyncio.gather(leader, joiner)

    assert len(cg.markets_calls) == 1, "the joiner must share the leader's fetch"
    assert q1 == q2 == {}
    assert f1 == f2 == frozenset({"BTCUSD"})


@pytest.mark.asyncio
async def test_a_dead_universe_is_not_charged_to_a_crypto_only_request(monkeypatch):
    _install(monkeypatch, _DownScreenerFMP())
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client",
                        lambda: FakeCoinGecko({"BTC": 78_813.0}))

    quotes, failed = await PriceService().get_quotes_checked(["BTCUSD"])

    assert set(quotes) == {"BTCUSD"}
    assert failed == frozenset()


# ── Review round 2 (2026-12-10): an off-universe profile that RAISES; the crypto mark race ──

class _ProfileDownFMP(_FakeFMP):
    async def get_company_profile(self, ticker):
        self.profile_calls.append(ticker)
        raise ps_module.FMPRateLimitException("profile 429 (simulated)")


@pytest.mark.asyncio
async def test_quotes_checked_reports_an_off_universe_profile_that_raised(monkeypatch):
    """The universe is cached and up, the profile endpoint answers 429: FXAIX (a mutual
    fund, never in the screener universe) is missing to an OUTAGE, not "no quote"."""
    fmp = _install(monkeypatch, _ProfileDownFMP(screener=[_screener_row("ORCL", 100.0)]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    svc = PriceService()

    quotes, failed = await svc.get_quotes_checked(["ORCL", "FXAIX"])

    assert set(quotes) == {"ORCL"}
    assert failed == frozenset({"FXAIX"})
    assert fmp.profile_calls == ["FXAIX"]
    # The unchecked contract is unchanged: absent, never raised.
    assert set(await svc.get_quotes(["ORCL", "FXAIX"])) == {"ORCL"}


@pytest.mark.asyncio
async def test_quotes_checked_keeps_the_profile_cache_and_key(monkeypatch):
    """The checked fallback reads and fills the SAME `price:quote:{sym}` entry as
    `get_quote`: a warm quote costs no profile call on either path."""
    fmp = _install(monkeypatch, _FakeFMP(
        screener=[_screener_row("ORCL", 100.0)],
        profiles={"TCEHY": {"symbol": "TCEHY", "price": 60.0, "companyName": "Tencent ADR"}},
    ))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    svc = PriceService()

    quotes, failed = await svc.get_quotes_checked(["ORCL", "TCEHY"])
    assert set(quotes) == {"ORCL", "TCEHY"} and failed == frozenset()
    assert "price:quote:TCEHY" in ps_module._cache
    await svc.get_quote("TCEHY")
    await svc.get_quotes_checked(["TCEHY"])
    assert fmp.profile_calls == ["TCEHY"], "the warm quote was re-read"


@pytest.mark.asyncio
async def test_a_crypto_failure_is_reported_even_if_a_later_fetch_clears_the_mark(monkeypatch):
    """Review round 2: the mark used to be read after the WHOLE gather. A slow equity leg
    gave another caller time to re-fetch the coin successfully and clear the mark, so this
    call's `{}` for BTCUSD read as "no price" and the score left the coin out."""
    gate = asyncio.Event()

    class _SlowScreenerFMP(_FakeFMP):
        async def get_company_screener(self, **kw):
            await gate.wait()
            return await super().get_company_screener(**kw)

    _install(monkeypatch, _SlowScreenerFMP(screener=[_screener_row("AAPL", 1.0)]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    cg = FakeCoinGecko({"BTC": 78_813.0}, fail=True)
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)
    svc = PriceService()

    checked = asyncio.create_task(svc.get_quotes_checked(["AAPL", "BTCUSD"]))
    failed_key = ps_module._crypto_failed_key(["BTCUSD"])
    for _ in range(200):
        if failed_key in ps_module._cache:
            break
        await asyncio.sleep(0)
    assert failed_key in ps_module._cache, "the crypto leg never failed"
    # CoinGecko recovers; another surface (the Home Bitcoin tile) re-fetches the coin.
    cg.fail = False
    assert set(await svc._crypto_quotes(["BTCUSD"])) == {"BTCUSD"}
    assert failed_key not in ps_module._cache, "the recovery cleared the mark"
    gate.set()

    quotes, failed = await checked
    assert set(quotes) == {"AAPL"}
    assert failed == frozenset({"BTCUSD"}), "this call's crypto read failed"


# ── Review round 3: a PERMANENT profile refusal is "no quote", never an outage ──────────

def _http_status_error(status):
    import httpx as _httpx
    request = _httpx.Request("GET", "https://example.invalid/stable/profile")
    return _httpx.HTTPStatusError(
        f"{status}", request=request, response=_httpx.Response(status, request=request),
    )


@pytest.mark.parametrize("exc_factory", [
    lambda: ps_module.FMPNotEntitledException("402 Restricted Endpoint (simulated)"),
    lambda: _http_status_error(400),
    lambda: _http_status_error(403),
    lambda: _http_status_error(404),
], ids=["402-not-entitled", "400", "403", "404"])
@pytest.mark.asyncio
async def test_quotes_checked_never_calls_a_permanent_profile_refusal_an_outage(monkeypatch, exc_factory):
    """Retry can never succeed against FMP's definite "no": counting it as an outage made
    Portfolio Insights answer "Couldn't load · Retry" on EVERY load for that portfolio."""
    class _Refusing(_FakeFMP):
        async def get_company_profile(self, ticker):
            self.profile_calls.append(ticker)
            raise exc_factory()

    _install(monkeypatch, _Refusing(screener=[_screener_row("ORCL", 100.0)]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))

    quotes, failed = await PriceService().get_quotes_checked(["ORCL", "XYZ.F"])

    assert set(quotes) == {"ORCL"}
    assert failed == frozenset()


@pytest.mark.parametrize("exc_factory", [
    lambda: ps_module.FMPRateLimitException("429 (simulated)"),
    lambda: ps_module.FMPUnavailableException("503 x3 (simulated)"),
    lambda: _http_status_error(408),
    lambda: _http_status_error(429),
    lambda: _http_status_error(501),
    lambda: RuntimeError("unexpected"),
], ids=["rate-limit", "unavailable", "408", "429", "501", "unexpected"])
@pytest.mark.asyncio
async def test_quotes_checked_counts_a_passing_profile_failure_as_an_outage(monkeypatch, exc_factory):
    class _Failing(_FakeFMP):
        async def get_company_profile(self, ticker):
            self.profile_calls.append(ticker)
            raise exc_factory()

    _install(monkeypatch, _Failing(screener=[_screener_row("ORCL", 100.0)]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))

    quotes, failed = await PriceService().get_quotes_checked(["ORCL", "FXAIX"])

    assert set(quotes) == {"ORCL"}
    assert failed == frozenset({"FXAIX"})


# ── Review round 3: a failed coin-id LOOKUP is an outage, never "no such coin" ──────────

@pytest.mark.asyncio
async def test_a_failed_coin_lookup_is_reported_and_never_cached_as_no_price(monkeypatch):
    """XYZ is outside the shipped id map and its `/search` fails (429). The old path
    folded that into "no such coin", cached `{}` for 60 s, cleared the mark — and the
    portfolio score left the coin out instead of refusing over an outage."""
    _install(monkeypatch, _FakeFMP(screener=[_screener_row("AAPL", 1.0)]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    cg = FakeCoinGecko({"XYZ": 2.0}, lookup_fail={"XYZ"})
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)
    svc = PriceService()

    quotes, failed = await svc.get_quotes_checked(["AAPL", "XYZUSD"])
    assert set(quotes) == {"AAPL"}
    assert failed == frozenset({"XYZUSD"})
    assert ps_module._crypto_batch_key(["XYZUSD"]) not in ps_module._cache, (
        "an outage was cached as 'this coin has no price'"
    )
    assert await svc.get_quotes(["XYZUSD"]) == {}, "get_quotes' contract is unchanged"

    cg.lookup_fail.clear()
    quotes, failed = await svc.get_quotes_checked(["XYZUSD"])
    assert set(quotes) == {"XYZUSD"} and failed == frozenset(), "recovery clears it"


@pytest.mark.asyncio
async def test_a_failed_lookup_beside_a_priced_coin_marks_only_the_missing_one(monkeypatch):
    _install(monkeypatch, _FakeFMP(screener=[]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    cg = FakeCoinGecko({"BTC": 78_813.0, "XYZ": 2.0}, lookup_fail={"XYZ"})
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)
    svc = PriceService()

    quotes, failed = await svc.get_quotes_checked(["BTCUSD", "XYZUSD"])
    assert set(quotes) == {"BTCUSD"}, "the coin that resolved is still priced"
    assert failed == frozenset({"XYZUSD"})
    # A cache hit on the partial answer still reports the outage.
    quotes, failed = await svc.get_quotes_checked(["BTCUSD", "XYZUSD"])
    assert len(cg.markets_calls) == 1, "the partial answer is served from the cache"
    assert set(quotes) == {"BTCUSD"} and failed == frozenset({"XYZUSD"})


@pytest.mark.asyncio
async def test_an_unknown_coin_is_still_no_price_not_an_outage(monkeypatch):
    _install(monkeypatch, _FakeFMP(screener=[]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    cg = FakeCoinGecko({"BTC": 78_813.0})
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)

    quotes, failed = await PriceService().get_quotes_checked(["BTCUSD", "NOPEUSD"])
    assert set(quotes) == {"BTCUSD"}
    assert failed == frozenset()


@pytest.mark.asyncio
async def test_resolve_coin_id_strict_raises_only_a_failed_search(monkeypatch):
    from app.integrations import coingecko as cg_mod

    client = cg_mod.CoinGeckoClient.__new__(cg_mod.CoinGeckoClient)
    client._dynamic_id_cache = {}
    monkeypatch.setattr(client, "_check_coin_id_db", lambda symbol: None, raising=True)

    async def _search_down(path, params=None):
        raise cg_mod.CoinGeckoRateLimitException("429 (simulated)")

    monkeypatch.setattr(client, "_make_request", _search_down)
    assert await client.resolve_coin_id("ZZZQ") is None, "the default stays None"
    with pytest.raises(cg_mod.CoinGeckoException):
        await client.resolve_coin_id("ZZZQ", strict=True)
    assert await client.resolve_coin_id("BTC", strict=True) == "bitcoin", "the map needs no search"


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"status": {"error_code": 429}}, [{"symbol": "btc", "current_price": 1.0}]],
                         ids=["not-a-list", "rows-without-ids"])
async def test_a_malformed_markets_answer_is_an_outage_and_never_cached(monkeypatch, body):
    """Review round 4: a 200 that is not a list (folded to `[]` by the client) or whose rows
    name no coin used to read as "these coins have no price": cached for 60 s, the outage
    mark cleared, and the portfolio scored without the coin instead of refusing."""
    _install(monkeypatch, _FakeFMP(screener=[_screener_row("AAPL", 1.0)]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    cg = FakeCoinGecko({"BTC": 78_813.0}, markets_body=body)
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)
    svc = PriceService()

    quotes, failed = await svc.get_quotes_checked(["AAPL", "BTCUSD"])
    assert set(quotes) == {"AAPL"}
    assert failed == frozenset({"BTCUSD"}), "a malformed answer read as 'no price'"
    assert ps_module._crypto_batch_key(["BTCUSD"]) not in ps_module._cache, (
        "a malformed answer was cached as 'this coin has no price'"
    )

    cg.markets_body = None
    quotes, failed = await svc.get_quotes_checked(["BTCUSD"])
    assert set(quotes) == {"BTCUSD"} and failed == frozenset(), "recovery is not seen at once"


@pytest.mark.asyncio
async def test_an_empty_markets_list_is_still_no_price(monkeypatch):
    """`[]` is CoinGecko's real answer for an id it no longer knows (a renamed coin): no
    price, cached like any other answer — never an outage, or a stale id would read
    "Couldn't load" forever."""
    _install(monkeypatch, _FakeFMP(screener=[]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    cg = FakeCoinGecko({"BTC": 78_813.0}, markets_body=[])
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)

    quotes, failed = await PriceService().get_quotes_checked(["BTCUSD"])
    assert quotes == {} and failed == frozenset()
    assert ps_module._cache_get(ps_module._crypto_batch_key(["BTCUSD"]), 60) == {}


@pytest.mark.asyncio
async def test_get_markets_strict_raises_only_a_body_that_is_not_a_list(monkeypatch):
    from app.integrations import coingecko as cg_mod

    client = cg_mod.CoinGeckoClient.__new__(cg_mod.CoinGeckoClient)
    client._dynamic_id_cache = {}
    monkeypatch.setattr(client, "_check_coin_id_db", lambda symbol: None, raising=True)
    answer = {"body": {"status": {"error_code": 429}}}

    async def _markets(path, params=None):
        return answer["body"]

    monkeypatch.setattr(client, "_make_request", _markets)
    assert await client.get_markets(["BTC"]) == [], "the default still folds it to []"
    with pytest.raises(cg_mod.CoinGeckoUnavailableException):
        await client.get_markets(["BTC"], strict=True)
    answer["body"] = []
    assert await client.get_markets(["BTC"], strict=True) == [], "an empty list is an answer"



def _coin_names(n):
    # Four letters: a three-letter base can be a currency ("ZARUSD" is an FX pair).
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    return [f"ZZ{a}{b}" for a in letters for b in letters][:n]


@pytest.mark.asyncio
async def test_a_set_past_one_markets_page_is_asked_in_pages(monkeypatch):
    """Fix check (round 4): `/coins/markets` answers 100 rows by default even when `ids`
    names more, so coins 101+ read as "no price" — cached, the outage mark cleared."""
    _install(monkeypatch, _FakeFMP(screener=[]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    names = _coin_names(150)
    cg = FakeCoinGecko({n: 1.0 + i for i, n in enumerate(names)}, page_cut=100)
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)

    quotes, failed = await PriceService().get_quotes_checked([f"{n}USD" for n in names])
    assert len(quotes) == 150 and failed == frozenset(), f"{len(quotes)} priced, {len(failed)} failed"
    assert [len(c) for c in cg.markets_calls] == [150], "one full page, not 100-coin pages"


@pytest.mark.asyncio
async def test_a_set_past_the_largest_page_is_asked_in_full_pages(monkeypatch):
    _install(monkeypatch, _FakeFMP(screener=[]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    names = _coin_names(300)
    cg = FakeCoinGecko({n: 1.0 for n in names}, page_cut=100)
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)

    quotes, failed = await PriceService().get_quotes_checked([f"{n}USD" for n in names])
    assert len(quotes) == 300 and failed == frozenset()
    assert sorted(len(c) for c in cg.markets_calls) == [50, 250]


@pytest.mark.asyncio
async def test_a_set_within_one_page_keeps_its_single_request(monkeypatch):
    _install(monkeypatch, _FakeFMP(screener=[]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    names = _coin_names(100)
    cg = FakeCoinGecko({n: 2.0 for n in names}, page_cut=100)
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)

    quotes, failed = await PriceService().get_quotes_checked([f"{n}USD" for n in names])
    assert len(quotes) == 100 and failed == frozenset()
    assert [len(c) for c in cg.markets_calls] == [100]


@pytest.mark.asyncio
async def test_one_failed_markets_page_is_an_outage_for_its_coins_only(monkeypatch):
    _install(monkeypatch, _FakeFMP(screener=[]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    names = _coin_names(300)
    cg = FakeCoinGecko({n: 3.0 for n in names}, page_cut=100, fail_pages_with={names[120]})
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)
    svc = PriceService()

    quotes, failed = await svc.get_quotes_checked([f"{n}USD" for n in names])
    assert sorted(len(c) for c in cg.markets_calls) == [50, 250]
    bad_page = next(c for c in cg.markets_calls if names[120] in c)
    good_page = next(c for c in cg.markets_calls if names[120] not in c)
    assert set(quotes) == {f"{n}USD" for n in good_page}
    assert failed == frozenset(f"{n}USD" for n in bad_page), "a failed page read as 'no price'"
    # Served again from the cache within its TTL: the mark is still read.
    quotes, failed = await svc.get_quotes_checked([f"{n}USD" for n in names])
    assert failed == frozenset(f"{n}USD" for n in bad_page) and len(cg.markets_calls) == 2

    cg.fail_pages_with.clear()
    ps_module._cache.clear()
    quotes, failed = await svc.get_quotes_checked([f"{n}USD" for n in names])
    assert len(quotes) == 300 and failed == frozenset()


@pytest.mark.asyncio
async def test_every_markets_page_failing_is_the_outage_arm(monkeypatch):
    _install(monkeypatch, _FakeFMP(screener=[]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    names = _coin_names(300)
    cg = FakeCoinGecko({n: 3.0 for n in names}, page_cut=100, fail_pages_with=set(names))
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)

    quotes, failed = await PriceService().get_quotes_checked([f"{n}USD" for n in names])
    assert quotes == {} and len(failed) == 300
    assert ps_module._crypto_batch_key([f"{n}USD" for n in names]) not in ps_module._cache


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [None, {}, {"status": {"error_code": 429}}, {"coins": "x"}],
                         ids=["null", "empty", "error-object", "coins-not-a-list"])
async def test_resolve_coin_id_strict_raises_a_search_answer_with_no_coins_list(monkeypatch, body):
    """Fix check (round 4): such a 200 was "no such coin" — and memoised for an hour."""
    from app.integrations import coingecko as cg_mod

    client = cg_mod.CoinGeckoClient.__new__(cg_mod.CoinGeckoClient)
    client._dynamic_id_cache = {}
    monkeypatch.setattr(client, "_check_coin_id_db", lambda symbol: None, raising=True)

    async def _search(path, params=None):
        return body

    monkeypatch.setattr(client, "_make_request", _search)
    with pytest.raises(cg_mod.CoinGeckoUnavailableException):
        await client.resolve_coin_id("ZZZQ", strict=True)
    assert "ZZZQ" not in client.__dict__.get("_unresolved_until", {}), "an outage was memoised"
    assert await client.resolve_coin_id("ZZZQ") is None, "the default stays None"
    assert "ZZZQ" not in client.__dict__.get("_unresolved_until", {}), "no answer was memoised"


@pytest.mark.asyncio
async def test_resolve_coin_id_strict_still_reads_no_results_as_no_such_coin(monkeypatch):
    from app.integrations import coingecko as cg_mod

    client = cg_mod.CoinGeckoClient.__new__(cg_mod.CoinGeckoClient)
    client._dynamic_id_cache = {}
    monkeypatch.setattr(client, "_check_coin_id_db", lambda symbol: None, raising=True)

    async def _search(path, params=None):
        return {"coins": []}

    monkeypatch.setattr(client, "_make_request", _search)
    assert await client.resolve_coin_id("ZZZQ", strict=True) is None
    assert "ZZZQ" in client.__dict__.get("_unresolved_until", {})



def test_the_quote_page_is_the_largest_markets_page():
    from app.integrations.coingecko import MARKETS_MAX_PER_PAGE
    assert ps_module._CRYPTO_QUOTE_PAGE == MARKETS_MAX_PER_PAGE
    assert ps_module._CRYPTO_QUOTE_DEFAULT_PAGE == 100


@pytest.mark.asyncio
async def test_a_page_of_rows_naming_no_coin_is_an_outage_for_its_coins(monkeypatch):
    """Final check: a page answering rows without coin ids beside good pages read as "no
    price" — the batch-level malformed check sees the good pages' ids."""
    _install(monkeypatch, _FakeFMP(screener=[]))
    monkeypatch.setattr(PriceService, "_select_closes", staticmethod(lambda syms: []))
    names = _coin_names(300)

    class _OnePageIdless(FakeCoinGecko):
        async def get_markets(self, symbols, *, sparkline=False, strict=False, per_page=None):
            rows = await super().get_markets(symbols, sparkline=sparkline, strict=strict, per_page=per_page)
            if names[120] in symbols:
                return [{k: v for k, v in r.items() if k != "id"} for r in rows]
            return rows

    cg = _OnePageIdless({n: 3.0 for n in names}, page_cut=100)
    monkeypatch.setattr("app.integrations.coingecko.get_coingecko_client", lambda: cg)
    quotes, failed = await PriceService().get_quotes_checked([f"{n}USD" for n in names])
    bad_page = next(c for c in cg.markets_calls if names[120] in c)
    assert failed == frozenset(f"{n}USD" for n in bad_page), "an id-less page read as 'no price'"
    assert len(quotes) == 300 - len(bad_page)
