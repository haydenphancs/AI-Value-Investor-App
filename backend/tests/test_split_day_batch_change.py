"""A stock split must never read as a crash or a jump on the BATCH price path (2026-12-19).

The batch day change divides the live screener price by `market_close_snapshot`'s close. On the
first session after a split that close can still be pre-split: a 3-for-1 read about -66% on Home,
Tracking, the widgets, the movers and in percent-move alerts. The rule and what FMP was measured
to do are in `app/services/split_day_closes.py`.

Hermetic: FMP and Supabase are stubbed, every clock is pinned.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Dict, List, Optional

import pytest

import app.services.market_movers_service as mm
import app.services.price_service as ps
import app.services.split_day_closes as sd
from app.services import session_pricing
from app.services.market_movers_service import MarketMoversService
from app.services.price_service import PriceService, session_change_percent
from app.utils.market_hours import ET

WED, THU, FRI = "2026-12-16", "2026-12-17", "2026-12-18"
FRI_1100 = datetime(2026, 12, 18, 11, 0, tzinfo=ET)      # the split's first session
FRI_0700 = datetime(2026, 12, 18, 7, 0, tzinfo=ET)       # pre-market of it
SAT_1600 = datetime(2026, 12, 19, 16, 0, tzinfo=ET)      # Friday's close stored


def _snap(close: Any, prev: Any, day: Optional[str] = THU) -> Dict[str, Any]:
    return {"close": close, "previous_close": prev, "trade_date": day}


def _profile(price: Any, change: Any, **over: Any) -> Dict[str, Any]:
    pct = change / (price - change) * 100 if price and change is not None else None
    return {"price": price, "change": change, "changePercentage": pct, "exchange": "NASDAQ",
            "isActivelyTrading": True, **over}


class _FMP:
    def __init__(self, prices: Dict[str, float], profiles: Dict[str, Any]):
        self.prices, self.profiles, self.calls = prices, profiles, []
        self.gate: Optional[asyncio.Event] = None

    async def get_company_screener(self, **kw):
        return [{"symbol": s, "companyName": s, "price": p, "marketCap": 5e9, "volume": 2e6,
                 "avgVolume": 1e6, "exchangeShortName": "NASDAQ", "sector": "Technology",
                 "industry": "Semiconductors", "isEtf": False, "isFund": False}
                for s, p in self.prices.items()]

    async def get_company_profile(self, ticker):
        self.calls.append(ticker)
        if self.gate is not None:
            await self.gate.wait()
        row = self.profiles.get(ticker, {})
        if isinstance(row, Exception):
            raise row
        return {"symbol": ticker, "companyName": ticker, **row} if row else {}


def _reset():
    session_pricing._reset_for_tests()
    sd._reset_for_tests()
    ps._cache.clear()
    mm._cache.clear()


@pytest.fixture(autouse=True)
def _clean():
    _reset()
    yield
    _reset()


@pytest.fixture
def world(monkeypatch):
    real_std, real_phase = ps.session_trading_date, ps.session_phase

    def _set(prices, closes, profiles=None, now=FRI_1100) -> _FMP:
        for mod in (ps, mm):
            monkeypatch.setattr(mod, "session_trading_date", lambda n=None: real_std(n or now))
        monkeypatch.setattr(ps, "session_phase", lambda n=None: real_phase(n or now))
        fake = _FMP(prices, profiles or {})
        monkeypatch.setattr(ps, "get_fmp_client", lambda: fake)
        monkeypatch.setattr(PriceService, "_select_closes", staticmethod(
            lambda symbols: [{"symbol": s, **closes[s]} for s in symbols if s in closes]))
        monkeypatch.setattr(MarketMoversService, "_select_all_closes", staticmethod(lambda: closes))
        return fake

    return _set


async def _both(symbol: str) -> List[Dict[str, Any]]:
    """The symbol's row from the two batch readers."""
    return [(await PriceService().get_quotes([symbol]))[symbol],
            (await MarketMoversService().get_universe())[symbol]]


# ── the split day, on both batch readers ──────────────────────────────────────

# (why, live price, stored close, profile change, the close it must be measured from)
SPLITS = [
    ("3-for-1", 101.0, 300.0, 1.0, 100.0),
    ("10-for-1, down on the day", 94.0, 1000.0, -6.0, 100.0),
    ("2-for-1", 51.5, 100.0, 1.5, 50.0),
    ("3-for-2", 66.0, 100.0, -0.666667, 66.666667),
    ("5-for-4", 81.0, 100.0, 1.0, 80.0),
    ("1-for-10 reverse", 10.1, 1.0, 0.1, 10.0),
    ("1-for-2 reverse, down on the day", 18.0, 10.0, -2.0, 20.0),
    ("1-for-12 reverse (ZYN, measured)", 2.54, 0.215, -0.04, 2.58),
    ("1-for-84.9 reverse (RUBI)", 1.9, 1.95 / 84.9, -0.05, 1.95),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("why, price, stored, change, true_prev", SPLITS, ids=[s[0] for s in SPLITS])
async def test_a_split_shows_the_split_adjusted_change(world, why, price, stored, change, true_prev):
    world({"SPLT": price}, {"SPLT": _snap(stored, stored)}, {"SPLT": _profile(price, change)})
    expected = (price / true_prev - 1) * 100
    for row in await _both("SPLT"):
        assert row["price"] == price
        assert row["changePercentage"] == pytest.approx(expected, abs=1e-3), why
        assert row["changesPercentage"] == row["changePercentage"]
        assert row["changeSession"] == FRI
    batch = (await PriceService().get_quotes(["SPLT"]))["SPLT"]
    single = await PriceService().get_quote("SPLT")
    assert batch["previousClose"] == pytest.approx(single["previousClose"])
    assert batch["change"] == pytest.approx(single["change"])


@pytest.mark.asyncio
@pytest.mark.parametrize("now, price, snap, change", [
    # Pre-market: the price has switched, the stored pair has not.
    (FRI_0700, 100.0, _snap(300.0, 297.0), 1.0),
    # Pre-market: FMP restated the closes first, the price is still pre-split.
    (FRI_0700, 300.0, _snap(100.0, 99.0), 3.0),
    # After the split's own close was stored beside an unrestated prior one.
    (SAT_1600, 101.0, _snap(101.0, 300.0, FRI), 1.0),
])
async def test_every_order_of_the_switch_is_covered(world, now, price, snap, change):
    world({"SPLT": price}, {"SPLT": snap}, {"SPLT": _profile(price, change)}, now)
    for row in await _both("SPLT"):
        assert row["changePercentage"] == pytest.approx(change / (price - change) * 100)


@pytest.mark.asyncio
async def test_once_the_close_is_restated_nothing_is_asked(world):
    fake = world({"SPLT": 101.0}, {"SPLT": _snap(100.0, 99.0)})
    for row in await _both("SPLT"):
        assert row["changePercentage"] == pytest.approx(1.0)
    assert fake.calls == []


# ── a genuine move still shows ────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("price, stored", [(50.0, 100.0), (6.0, 100.0), (300.0, 100.0),
                                           (80.0, 100.0), (141.0, 100.0)])
async def test_a_genuine_large_move_is_confirmed_and_shown(world, price, stored):
    world({"MOVE": price}, {"MOVE": _snap(stored, 98.0)}, {"MOVE": _profile(price, price - stored)})
    for row in await _both("MOVE"):
        assert row["changePercentage"] == pytest.approx((price / stored - 1) * 100)


@pytest.mark.asyncio
async def test_a_genuine_move_on_an_ex_dividend_day_keeps_the_plain_close(world):
    """FMP measures from the dividend-adjusted 97; the one definition is the plain 100."""
    world({"MOVE": 80.0}, {"MOVE": _snap(100.0, 98.0)}, {"MOVE": _profile(80.0, -17.0)})
    for row in await _both("MOVE"):
        assert row["changePercentage"] == pytest.approx(-20.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("price", [85.1, 100.0, 139.9])
async def test_an_ordinary_move_costs_no_call(world, price):
    fake = world({"MOVE": price}, {"MOVE": _snap(100.0, 98.0)})
    for row in await _both("MOVE"):
        assert row["changePercentage"] is not None
    assert fake.calls == []


# ── unknown, never fabricated ─────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("why, profile", [
    ("profile down", RuntimeError("503")),
    ("no profile", {}),
    ("no price", _profile(0, None)),
    ("no change", _profile(101.0, None)),
    ("NaN change", _profile(101.0, float("nan"))),
    ("blank change", _profile(101.0, 0.0)),
    ("profile price still pre-split", _profile(303.0, 3.0)),
    ("inactive listing", _profile(101.0, 1.0, isActivelyTrading=False)),
])
async def test_an_unsettled_check_reads_unknown_and_keeps_the_price(world, why, profile):
    world({"SPLT": 101.0}, {"SPLT": _snap(300.0, 297.0)}, {"SPLT": profile})
    for row in await _both("SPLT"):
        assert row["price"] == 101.0
        assert row["changePercentage"] is None, why
        assert row.get("changeSession") is None
    quote = (await PriceService().get_quotes(["SPLT"]))["SPLT"]
    assert quote["change"] is None and quote["previousClose"] is None
    assert session_change_percent(quote, FRI_1100) is None, "a percent alert must hold"


@pytest.mark.asyncio
async def test_a_slow_profile_is_bounded_then_used(world, monkeypatch):
    fake = world({"SPLT": 101.0, "AAPL": 102.0},
                 {"SPLT": _snap(300.0, 297.0), "AAPL": _snap(100.0, 99.0)},
                 {"SPLT": _profile(101.0, 1.0)})
    fake.gate = asyncio.Event()
    monkeypatch.setattr(sd, "_WAIT_SECONDS", 0.02)
    first = await asyncio.wait_for(PriceService().get_quotes(["SPLT", "AAPL"]), 2)
    waits: List[float] = []
    real_wait = asyncio.wait

    async def _spy(tasks, timeout=None):
        waits.append(timeout)
        return await real_wait(tasks, timeout=timeout)
    monkeypatch.setattr(sd.asyncio, "wait", _spy)
    assert first["SPLT"]["changePercentage"] is None
    assert first["AAPL"]["changePercentage"] == pytest.approx(2.0), "one slow check, one symbol"
    again = await PriceService().get_quotes(["SPLT"])
    assert again["SPLT"]["changePercentage"] is None
    assert fake.calls == ["SPLT"], "a running check is joined, not repeated"
    assert waits == [0.0], "a hung check costs one wait, not one per read"
    fake.gate.set()
    await asyncio.sleep(0.02)
    assert (await PriceService().get_quotes(["SPLT"]))["SPLT"]["changePercentage"] == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_a_cancelled_reader_does_not_kill_the_check(world):
    fake = world({"SPLT": 101.0}, {"SPLT": _snap(300.0, 297.0)}, {"SPLT": _profile(101.0, 1.0)})
    fake.gate = asyncio.Event()
    reader = asyncio.create_task(PriceService().get_quotes(["SPLT"]))
    while not fake.calls:
        await asyncio.sleep(0)
    reader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reader
    fake.gate.set()
    assert (await PriceService().get_quotes(["SPLT"]))["SPLT"]["changePercentage"] == pytest.approx(1.0)
    assert fake.calls == ["SPLT"]


# ── the memo: cost, repeats, keys ─────────────────────────────────────────────

class _Reader:
    def __init__(self, quote):
        self.quote, self.calls = quote, 0

    async def __call__(self, symbol):
        self.calls += 1
        if isinstance(self.quote, Exception):
            raise self.quote
        return self.quote


@pytest.fixture
def clock(monkeypatch):
    class _Clock:
        t = 1000.0

        def monotonic(self):
            return self.t
    c = _Clock()
    monkeypatch.setattr(sd, "time", c)
    return c


async def _ask(reader, price=101.0, stored=300.0, day=THU):
    return await sd.settled_previous_closes({"SPLT": (price, stored, day)}, reader)


@pytest.mark.asyncio
async def test_answers_are_reused_and_rechecked_less_and_less_often(clock):
    reader = _Reader({"price": 101.0, "previousClose": 100.0})
    asked_at = []
    for minute in range(0, 24 * 60):
        clock.t = 1000.0 + minute * 60
        before = reader.calls
        assert (await _ask(reader))["SPLT"] == 100.0
        await asyncio.sleep(0)                  # let a background repeat run
        await asyncio.sleep(0)
        if reader.calls != before:
            asked_at.append(minute)
    assert asked_at[:4] == [0, 10, 30, 70]
    assert len(asked_at) <= 11, "one symbol, one whole day"


@pytest.mark.asyncio
async def test_a_check_made_before_fmp_restated_its_own_figures_is_corrected(clock):
    reader = _Reader({"price": 101.0, "previousClose": 300.0})
    assert (await _ask(reader))["SPLT"] == 300.0
    reader.quote = {"price": 101.0, "previousClose": 100.0}
    clock.t += 601
    await _ask(reader)
    await asyncio.sleep(0.01)
    assert (await _ask(reader))["SPLT"] == 100.0


@pytest.mark.asyncio
async def test_a_failed_repeat_keeps_the_answer(clock):
    reader = _Reader({"price": 101.0, "previousClose": 100.0})
    await _ask(reader)
    reader.quote = RuntimeError("429")
    clock.t += 601
    await _ask(reader)
    await asyncio.sleep(0.01)
    assert reader.calls == 2
    assert (await _ask(reader))["SPLT"] == 100.0


@pytest.mark.asyncio
async def test_a_failure_is_retried_soon_not_on_every_read(clock):
    reader = _Reader(RuntimeError("503"))
    for _ in range(5):
        assert (await _ask(reader))["SPLT"] is None
    assert reader.calls == 1
    reader.quote = {"price": 101.0, "previousClose": 100.0}
    clock.t += 61
    assert (await _ask(reader))["SPLT"] == 100.0


@pytest.mark.asyncio
async def test_a_restated_or_newer_close_is_a_new_question(clock):
    reader = _Reader({"price": 101.0, "previousClose": 100.0})
    await _ask(reader)
    assert await _ask(reader, stored=100.0) == {}, "restated: the stored close is used again"
    assert await _ask(reader, price=102.0, stored=101.0, day=FRI) == {}
    await _ask(reader, day=WED)
    assert reader.calls == 2


@pytest.mark.asyncio
async def test_a_settled_split_holds_when_the_raw_change_shrinks(clock):
    """1-for-2 reverse, true previous close 20: at 18 the raw change is +80%, at 13 only +30%."""
    reader = _Reader({"price": 18.0, "previousClose": 20.0})
    assert (await _ask(reader, price=18.0, stored=10.0))["SPLT"] == 20.0
    assert (await _ask(reader, price=13.0, stored=10.0))["SPLT"] == 20.0


@pytest.mark.asyncio
async def test_a_split_after_a_confirmed_real_move_is_asked_again(clock):
    reader = _Reader({"price": 250.0, "previousClose": 300.0})
    assert (await _ask(reader, price=250.0))["SPLT"] == 300.0        # a real -17%
    assert (await _ask(reader, price=240.0))["SPLT"] == 300.0 and reader.calls == 1
    reader.quote = RuntimeError("503")
    for _ in range(3):                                               # the 3-for-1 price arrives
        assert (await _ask(reader, price=83.0))["SPLT"] is None
    assert reader.calls == 2, "a failure is still backed off"
    reader.quote = {"price": 83.0, "previousClose": 100.0}
    clock.t += 61
    assert (await _ask(reader, price=83.0))["SPLT"] == 100.0


@pytest.mark.asyncio
async def test_a_crash_day_is_capped_and_the_largest_moves_go_first(clock, monkeypatch):
    monkeypatch.setattr(sd, "_MAX_NEW_CHECKS", 3)
    asked: List[str] = []

    async def _read(symbol):
        asked.append(symbol)
        return {"price": rows[symbol][0], "previousClose": 100.0}
    rows = {f"S{i}": (84.0 - i, 100.0, THU) for i in range(8)}
    out = await sd.settled_previous_closes(rows, _read)
    assert sorted(asked) == ["S5", "S6", "S7"]
    assert {s for s, v in out.items() if v is None} == {f"S{i}" for i in range(5)}
    for _ in range(2):
        out = await sd.settled_previous_closes(rows, _read)
    assert set(out.values()) == {100.0} and len(asked) == 8


@pytest.mark.asyncio
@pytest.mark.parametrize("price, stored", [(0.0, 10.0), (10.0, 0.0), (-1.0, 10.0),
                                           (float("nan"), 10.0), (10.0, float("nan"))])
async def test_junk_prices_are_skipped(price, stored):
    reader = _Reader({"price": 1.0, "previousClose": 1.0})
    assert await _ask(reader, price=price, stored=stored) == {}
    assert reader.calls == 0


@pytest.mark.asyncio
async def test_the_memo_is_bounded(clock, monkeypatch):
    monkeypatch.setattr(sd, "_MAX_VERDICTS", 4)
    reader = _Reader({"price": 101.0, "previousClose": 100.0})
    for i in range(10):
        await sd.settled_previous_closes({f"S{i}": (101.0, 300.0, THU)}, reader)
    assert list(sd._verdicts) == ["S6", "S7", "S8", "S9"]
    assert sd._checks == {}


# ── the readers that act on it ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_split_never_heads_the_movers(world):
    prices = {"SPLT": 101.0, "REV": 10.1, "CRASH": 60.0, **{f"N{i}": 101.0 for i in range(6)}}
    closes = {"SPLT": _snap(300.0, 297.0), "REV": _snap(1.0, 1.0), "CRASH": _snap(100.0, 99.0),
              **{f"N{i}": _snap(100.0, 99.0) for i in range(6)}}
    world(prices, closes, {"SPLT": _profile(101.0, 1.0), "REV": _profile(10.1, 0.1),
                           "CRASH": _profile(60.0, -40.0)})
    _rows, change = await MarketMoversService().get_scanner_inputs()
    assert min(change, key=change.get) == "CRASH" and change["CRASH"] == pytest.approx(-40.0)
    assert max(change.values()) == pytest.approx(1.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("profile, fires", [
    (_profile(101.0, 1.0), False),              # a split: +1%
    (RuntimeError("503"), False),               # unknown: hold
    (_profile(101.0, -199.0), True),            # a real -66%
])
async def test_the_percent_move_alert(world, profile, fires):
    from app.services.price_alert_engine import KIND_PERCENT, evaluate_alert

    world({"SPLT": 101.0}, {"SPLT": _snap(300.0, 297.0)}, {"SPLT": profile})
    quote = (await PriceService().get_quotes(["SPLT"]))["SPLT"]
    reading = session_change_percent(quote, FRI_1100)
    decision = evaluate_alert(
        kind=KIND_PERCENT, threshold=5.0, repeat_mode="once", armed=True, last_price=300.0,
        price=quote["price"], change_percent=reading, rearm_pct=1.0)
    assert decision.fire is fires
