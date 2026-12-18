"""
Home dashboard — schema-parity + transform tests.

Two guard rails:

1. Schema parity (backend ↔ iOS): the snake_case keys the iOS DTOs decode
   (`HomeDashboardResponseDTO` / `MarketPulseItemDTO` in
   `Models/HomeDashboardModels.swift`) must stay pinned to the Pydantic
   response shape. A drift here = a decode crash in the app.

2. The pure `_extract_sparkline` / `_market_status` transforms must behave
   correctly on the messy / outlier inputs FMP actually returns — never a
   wrong number, never a synthetic series.

No network, no Supabase — pure inputs constructed inline.
"""

import asyncio
from datetime import datetime

import pytest

from app.schemas.home_dashboard import (
    HomeDashboardResponse,
    MarketPulseItemResponse,
    ScannerGroupsResponse,
    SignalGroupResponse,
    SignalRowResponse,
    SignalsGroupResponse,
    ThemesGroupResponse,
)
from app.services.home_dashboard_service import (
    HomeDashboardService,
    _EXPECTED_PULSE_TILES,
    _PULSE_SYMBOLS,
    _SCANNER_CACHE_KEY,
    _THEMES_CACHE_KEY,
    _downsample,
    _intraday_sparkline,
    _market_status,
)
from app.services.signals_service import (
    SignalsService,
    _SIGNALS_CACHE_KEY,
    redact_signals,
)
from app.services import home_dashboard_service as hds
from app.schemas.trillion_club import TrillionClubGroupResponse
from app.services.trillion_club_service import (
    TrillionClubService,
    _GROUP_KEY as _TRILLION_CLUB_GROUP_KEY,
)
import time as _time
from _price_fakes import PriceFromFMPFake


# ── 1. Schema parity ──────────────────────────────────────────────────

# The exact snake_case keys the iOS `MarketPulseItemDTO.CodingKeys` expects.
_ITEM_KEYS = {
    "symbol", "name", "type", "price", "change_percent", "previous_close", "spark",
    # Was `change_percent` MEASURED? It is a shipped non-Optional float, so an unknown
    # move still travels as 0.0 — which the strip painted as a green "+0.00%". This is
    # the companion that tells the client to render "—" in the neutral colour instead
    # (2026-09-12; `MarketPulseItemDTO.changeKnown` is `Bool?` and defaults to true).
    "change_known",
    # The sparkline's time axis — where `spark` sits inside this asset's own
    # session, as fractions of the tile width. Without these iOS spread N points
    # edge-to-edge and a 10:15 tile was pixel-identical to a closed day.
    "spark_from", "spark_to",
    # The pre-market / after-hours chip and its gray tail (2026-12-10) — the Assets rows'
    # own six fields (`tracking_service.extended_fields`). All Optional on iOS: the saved
    # Home snapshot and an older backend omit them.
    "extended_price", "extended_change_percent", "extended_session",
    "extended_sparkline", "extended_regular_share", "extended_span_to",
    # The night session's print (2026-12-18, `tracking_service.overnight_fields`); Optional.
    "overnight_price", "overnight_change_percent",
    # The "Delisted" label (2026-11-13, `app/schemas/listing_status.py`): four Optional keys,
    # all null unless a Your Watchlist tile's delisting is confirmed. `MarketPulseItemDTO`
    # MUST decode them as Optional — a required key here blanks the whole dashboard.
    "listing_status", "delisted_date", "delisted_exchange", "last_trade_date",
}
# The exact snake_case keys the iOS `HomeDashboardResponseDTO.CodingKeys` expects.
_RESPONSE_KEYS = {
    "market_status_text", "market_is_open", "pulse", "scanners", "signals",
    "themes",
    # The one USER-SCOPED section (migration 108 / Phase 4). Every key above is
    # identical for every caller; this one is not.
    "watchlist",
    # The heading that section renders under — the user's ACTIVE GROUP name
    # (migration 126). Server-supplied because the group name is server state; it
    # used to be a hardcoded Swift literal, which is exactly why Home could say
    # "Your Watchlist" while Tracking said "Holdings" over a different set of tickers.
    "watchlist_title",
    # Distinguishes an EMPTY GROUP from a user with no tickers — both are an empty
    # `watchlist`, and iOS hides the section for the second. Without it, creating a new
    # list made the whole Home strip vanish with nothing to explain it.
    "watchlist_is_group",
    # Trillion-Dollar Club Bets (2026-09-24). Defaulted to an EMPTY group, which iOS hides —
    # the flag-off, unreadable and stale-membership cases all land here.
    "trillion_club",
}


def test_market_pulse_item_keys_match_ios_dto():
    item = MarketPulseItemResponse(
        symbol="^GSPC",
        name="S&P 500",
        type="index",
        price=6952.40,
        change_percent=0.62,
        spark=[1.0, 2.0, 3.0],
    )
    assert set(item.model_dump().keys()) == _ITEM_KEYS


def test_dashboard_response_keys_match_ios_dto():
    resp = HomeDashboardResponse(
        market_status_text="Markets Open",
        market_is_open=True,
        pulse=[],
    )
    dumped = resp.model_dump()
    assert set(dumped.keys()) == _RESPONSE_KEYS
    assert dumped["pulse"] == []  # empty strip is valid → iOS hides the section
    # Additive + defaulted: a response built without signals ships all-null groups
    # (iOS omits the whole section) rather than a decode-breaking absent key.
    assert dumped["signals"] == {"congress": None, "whale": None, "earnings": None, "ceo": None}
    # Themes likewise defaults to an empty list → iOS hides the Emerging Frontiers section.
    assert dumped["themes"] == {"themes": []}
    # Trillion-Dollar Club Bets: both lists present and empty (never an absent key) → hidden.
    assert dumped["trillion_club"] == {"companies": [], "also_in_club": []}


def test_trillion_club_group_validates_end_to_end_inside_the_dashboard():
    """The worst-case card iOS must decode: a 13F card with every optional field absent, a
    whale-link card, and a member listed without a card."""
    resp = HomeDashboardResponse.model_validate({
        "market_status_text": "Markets Closed",
        "market_is_open": False,
        "pulse": [],
        "trillion_club": {
            "companies": [
                {"slug": "nvidia", "name": "NVIDIA", "card_kind": "thirteen_f"},
                {"slug": "berkshire", "name": "Berkshire Hathaway", "card_kind": "whale_link",
                 "whale_id": "w-1", "stakes": [{
                     "investee_name": "Mitsubishi Corp", "kind": "non_us_listed",
                     "as_of": "2025-12-31", "source_title": "Berkshire 2025 letter",
                     "source_url": "https://www.berkshirehathaway.com/letters/2025ltr.pdf",
                     "verified_on": "2026-09-01"}]},
            ],
            "also_in_club": [{"slug": "broadcom", "name": "Broadcom"}],
        },
    })
    dumped = resp.model_dump()
    card = dumped["trillion_club"]["companies"][0]
    assert card["top_holdings"] == [] and card["stakes"] == [] and card["period"] is None
    assert card["cap_is_manual"] is False
    assert dumped["trillion_club"]["also_in_club"] == [{"slug": "broadcom", "name": "Broadcom"}]


def test_locked_signals_payload_validates_end_to_end():
    """A redacted payload has to survive the SAME response model the unlocked one does —
    this is the guard against the gate shipping a shape iOS crashes on."""
    groups = SignalsGroupResponse(
        congress=SignalGroupResponse(
            kind="congress",
            entries=[SignalRowResponse(rank=1, symbol="HONA", name="Hona", value=3.0)],
            as_of_date="2026-08-07",
        )
    )
    redacted = redact_signals(groups, "pro")

    resp = HomeDashboardResponse(
        market_status_text="Markets Closed",
        market_is_open=False,
        pulse=[],
        signals=redacted,
    )
    dumped = resp.model_dump()
    assert dumped["signals"]["congress"]["is_locked"] is True
    assert dumped["signals"]["congress"]["tier_required"] == "pro"
    # The headline entry is still present — iOS derives the card from entries[0], so an
    # empty list here would make the whole card disappear instead of locking it.
    assert len(dumped["signals"]["congress"]["entries"]) == 1
    assert dumped["signals"]["congress"]["entries"][0]["value"] == 3.0
    assert "HONA" not in resp.model_dump_json()


def test_dashboard_response_validates_worst_case_inputs():
    """Empty spark, zero/negative prices, all market states still validate."""
    for status_text, is_open in [
        ("Markets Open", True),
        ("Markets Closed", False),
        ("Pre-Market", False),
        ("After Hours", False),
    ]:
        resp = HomeDashboardResponse.model_validate(
            {
                "market_status_text": status_text,
                "market_is_open": is_open,
                "pulse": [
                    {
                        "symbol": "BTCUSD",
                        "name": "Bitcoin",
                        "type": "crypto",
                        "price": 0.0,            # degenerate but must not crash
                        "change_percent": -1.85,
                        "spark": [],             # empty series is allowed
                    }
                ],
            }
        )
        assert resp.market_is_open is is_open
        assert resp.pulse[0].spark == []


# ── 2. Intraday sparkline transform ───────────────────────────────────


def _series(bars, **kw):
    """Just the closes. `_intraday_sparkline` returns (closes, span_from, span_to);
    the span has its own dedicated tests in test_intraday_span.py."""
    return _intraday_sparkline(bars, **kw)[0]


def test_intraday_sparkline_empty_and_bad_shapes_return_empty():
    # Every degenerate shape yields an empty series AT FULL SPAN. Full span is the
    # pre-span behaviour, so a series the transform cannot place still renders
    # exactly as it always did rather than collapsing to zero width.
    for bad in (None, [], [{"date": "2026-01-01 10:00:00", "close": 5.0}],
                "garbage", ["not-a-dict", "also-not"]):
        assert _intraday_sparkline(bad) == ([], 0.0, 1.0)


def test_intraday_sparkline_keeps_only_most_recent_day():
    # chart_helper returns oldest-first; bars span two sessions.
    bars = [
        {"date": "2026-06-25 10:00:00", "close": 90.0},   # prior day → dropped
        {"date": "2026-06-25 11:00:00", "close": 91.0},   # prior day → dropped
        {"date": "2026-06-26 10:00:00", "close": 100.0},
        {"date": "2026-06-26 11:00:00", "close": 101.0},
        {"date": "2026-06-26 12:00:00", "close": 102.0},
    ]
    assert _series(bars) == [100.0, 101.0, 102.0]


def test_intraday_sparkline_skips_none_zero_negative_and_nonnumeric_closes():
    bars = [
        {"date": "2026-06-26 10:00:00", "close": 100.0},
        {"date": "2026-06-26 10:05:00", "close": None},    # skipped
        {"date": "2026-06-26 10:10:00", "close": 0.0},     # skipped (non-positive)
        {"date": "2026-06-26 10:15:00", "close": -3.0},    # skipped (negative)
        {"date": "2026-06-26 10:20:00", "close": "oops"},  # skipped (non-numeric)
        {"date": "2026-06-26 10:25:00", "close": 101.0},
    ]
    assert _series(bars) == [100.0, 101.0]


def test_intraday_sparkline_downsamples_keeping_first_and_last():
    # 78 five-min bars in one session, ascending (all > 0) → downsample to 30.
    bars = [
        {"date": f"2026-06-26 {9 + i // 12:02d}:{(i % 12) * 5:02d}:00", "close": float(i + 1)}
        for i in range(78)
    ]
    out = _series(bars, points=30)
    assert 2 <= len(out) <= 30
    assert out[0] == 1.0       # first survives
    assert out[-1] == 78.0     # last survives


def test_intraday_sparkline_requires_two_usable_closes():
    # Latest day has only one valid close → honest empty.
    bars = [
        {"date": "2026-06-25 10:00:00", "close": 90.0},
        {"date": "2026-06-26 10:00:00", "close": 100.0},  # only one on the last day
    ]
    assert _intraday_sparkline(bars) == ([], 0.0, 1.0)


def test_downsample_returns_input_when_within_target():
    vals = [1.0, 2.0, 3.0]
    assert _downsample(vals, 30) == vals


def test_downsample_caps_and_preserves_endpoints():
    vals = [float(i) for i in range(100)]
    out = _downsample(vals, 10)
    assert len(out) <= 10
    assert out[0] == 0.0 and out[-1] == 99.0


# ── 3. Market status ──────────────────────────────────────────────────


def test_market_status_weekend_is_closed():
    saturday = datetime(2026, 6, 27, 12, 0)  # a Saturday, midday
    assert _market_status(saturday) == ("Markets Closed", False)


def test_market_status_session_boundaries_on_a_weekday():
    # Monday 2026-06-29.
    cases = {
        (3, 0): ("Markets Closed", False),   # 3:00 AM — before pre-market
        (8, 0): ("Pre-Market", False),       # 8:00 AM
        (9, 29): ("Pre-Market", False),      # 9:29 AM — still pre
        (9, 30): ("Markets Open", True),     # 9:30 AM — open
        (12, 0): ("Markets Open", True),     # midday
        (15, 59): ("Markets Open", True),    # 3:59 PM
        (16, 0): ("After Hours", False),     # 4:00 PM
        (19, 59): ("After Hours", False),    # 7:59 PM
        (20, 0): ("Markets Closed", False),  # 8:00 PM
        (23, 30): ("Markets Closed", False), # late night
    }
    for (hour, minute), expected in cases.items():
        now = datetime(2026, 6, 29, hour, minute)
        assert _market_status(now) == expected, f"{hour:02d}:{minute:02d}"


# ── 4. Service build / dedup / cache (fake FMP, no network) ────────────


class _FakeFMP:
    """Stub FMP client: canned quote + 1D intraday bars, counting calls.

    The sparkline path runs through the shared chart_helper, which calls
    ``get_intraday_prices`` and filters to regular US market hours — so the
    canned bars use ET timestamps inside 09:30–16:00 on one session.
    """

    def __init__(self):
        self.quote_calls = 0
        self.intraday_calls = 0
        self.intraday_extended_hours: dict[str, bool | None] = {}

    async def get_stock_price_quote(self, ticker: str):
        self.quote_calls += 1
        await asyncio.sleep(0)  # force a real await so dedup has a window
        return {"price": 101.0, "changesPercentage": 1.23, "previousClose": 100.0}

    async def get_intraday_prices(self, ticker, interval="5min", from_date=None, to_date=None, extended=False):
        self.intraday_calls += 1
        self.intraday_extended_hours[ticker] = None  # set by fetch_chart_data caller
        await asyncio.sleep(0)
        # NOTE: the 02:00 and 20:00 ET bars are load-bearing. This fake used to
        # emit ONLY 10:00/11:00/12:00 — all inside 09:30–16:00 — so every test
        # passed identically whether or not the regular-hours filter ran. That
        # blind spot is exactly why the Bitcoin tile shipped clipped to the equity
        # session. Off-hours bars make the two windows distinguishable.
        return [
            {"date": "2026-06-26 02:00:00", "open": 98.0, "high": 98.5, "low": 97.5, "close": 98.0, "volume": 5},
            {"date": "2026-06-26 10:00:00", "open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0, "volume": 10},
            {"date": "2026-06-26 11:00:00", "open": 100.0, "high": 101.2, "low": 100.0, "close": 101.0, "volume": 12},
            {"date": "2026-06-26 12:00:00", "open": 101.0, "high": 102.4, "low": 100.8, "close": 102.0, "volume": 14},
            {"date": "2026-06-26 20:00:00", "open": 102.0, "high": 103.5, "low": 101.8, "close": 103.0, "volume": 8},
        ]


def _fresh_service() -> tuple[HomeDashboardService, _FakeFMP]:
    HomeDashboardService._cache.clear()
    HomeDashboardService._inflight.clear()
    HomeDashboardService._scanner_inflight.clear()
    HomeDashboardService._float_cache.clear()
    # Prime an empty scanner cache so get_dashboard's scanner path is satisfied
    # from cache — these are PULSE tests; the scanner path (and its real FMP/FINRA
    # network calls) is exercised in test_home_dashboard_scanners.py.
    HomeDashboardService._scanner_cache.clear()
    HomeDashboardService._scanner_cache[_SCANNER_CACHE_KEY] = (
        _time.time(), ScannerGroupsResponse()
    )
    # Prime an empty signals cache too — get_dashboard() now fans out a 3rd branch
    # (App-Exclusive Signals). These are PULSE tests; the signals aggregation (and
    # its real FMP/Supabase calls) is exercised in test_signals_service.py.
    SignalsService._cache.clear()
    SignalsService._inflight.clear()
    SignalsService._cache[_SIGNALS_CACHE_KEY] = (_time.time(), SignalsGroupResponse())
    # Prime an empty themes cache too — get_dashboard() fans out a 4th branch
    # (Emerging Frontiers). These are PULSE tests; the themes build (Supabase + FMP)
    # is exercised in test_home_dashboard_themes.py.
    HomeDashboardService._themes_inflight.clear()
    HomeDashboardService._themes_cache.clear()
    HomeDashboardService._themes_cache[_THEMES_CACHE_KEY] = (_time.time(), ThemesGroupResponse())
    # And the 6th branch (Trillion-Dollar Club Bets). The flag defaults off, which already
    # means no reads; priming an empty group keeps these PULSE tests network-free even when
    # the environment turns the flag on. Exercised in test_trillion_club_service.py.
    TrillionClubService._inflight.clear()
    TrillionClubService._detail_cache.clear()
    TrillionClubService._group_cache.clear()
    TrillionClubService._invalidated_at = 0.0
    TrillionClubService._group_cache[_TRILLION_CLUB_GROUP_KEY] = (
        _time.time(), TrillionClubGroupResponse()
    )
    svc = HomeDashboardService()
    fake = _FakeFMP()
    svc.fmp = fake  # type: ignore[assignment]
    svc.price = PriceFromFMPFake(svc.fmp)

    # These PULSE tests pin call counts. Outside 09:30-16:00 ET the extended-hours leg reads
    # this same fake's intraday bars, so the counts would depend on the wall clock. The leg
    # is exercised clock-pinned in test_home_pulse_extended_hours.py.
    async def _no_extended_prints() -> dict:
        return {}

    svc._pulse_extended_map = _no_extended_prints  # type: ignore[method-assign]
    return svc, fake


@pytest.mark.asyncio
async def test_build_returns_all_symbols_mapped_and_validated():
    svc, fake = _fresh_service()
    resp = await svc.get_dashboard()

    assert isinstance(resp, HomeDashboardResponse)
    assert len(resp.pulse) == _EXPECTED_PULSE_TILES
    # Order + identity preserved from the configured universe.
    assert [p.symbol for p in resp.pulse] == [c["symbol"] for c in _PULSE_SYMBOLS] + ["BTCUSD"]
    first = resp.pulse[0]
    assert first.name == "S&P 500 ETF" and first.type == "etf"
    assert first.spark == [100.0, 101.0, 102.0]     # latest-session intraday, oldest-first
    assert first.previous_close == 100.0            # → dashed reference line on iOS
    assert first.change_percent == 1.23
    # One quote + one intraday call per symbol.
    assert fake.quote_calls == _EXPECTED_PULSE_TILES
    assert fake.intraday_calls == len(_PULSE_SYMBOLS)  # crypto sparkline is not FMP


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_dashboard_carries_the_trillion_club_branch(monkeypatch, enabled):
    """The 6th gather branch reaches the response — and the flag, not the cache, decides:
    a group cached while the feature was on must not outlive switching it off."""
    from app.config import settings
    from app.schemas.trillion_club import ClubMemberBriefResponse

    svc, _fake = _fresh_service()
    group = TrillionClubGroupResponse(
        also_in_club=[ClubMemberBriefResponse(slug="broadcom", name="Broadcom")]
    )
    TrillionClubService._group_cache[_TRILLION_CLUB_GROUP_KEY] = (_time.time(), group)
    monkeypatch.setattr(settings, "TRILLION_CLUB_ENABLED", enabled)
    resp = await svc.get_dashboard()
    assert resp.trillion_club == (group if enabled else TrillionClubGroupResponse())


@pytest.mark.asyncio
async def test_concurrent_loads_dedup_to_single_fanout():
    svc, fake = _fresh_service()
    # Two simultaneous Home opens after a cold cache → ONE pulse FMP fan-out.
    # The dedup signal is the call count (the responses are fresh objects and
    # Pydantic copies the pulse list on construction, so identity can't be used).
    a, b = await asyncio.gather(svc.get_dashboard(), svc.get_dashboard())
    assert fake.quote_calls == _EXPECTED_PULSE_TILES   # not doubled → deduped
    assert [p.symbol for p in a.pulse] == [p.symbol for p in b.pulse]


@pytest.mark.asyncio
async def test_second_call_hits_in_memory_cache():
    svc, fake = _fresh_service()
    await svc.get_dashboard()
    calls_after_first = fake.quote_calls
    await svc.get_dashboard()  # within TTL → served from cache
    assert fake.quote_calls == calls_after_first  # no new upstream calls


@pytest.mark.asyncio
async def test_symbol_failure_drops_only_that_tile():
    svc, fake = _fresh_service()

    async def flaky_quote(ticker: str):
        if ticker == "GLD":
            raise RuntimeError("FMP boom")
        return {"price": 42.0, "changesPercentage": 0.5}

    svc.fmp.get_stock_price_quote = flaky_quote  # type: ignore[assignment]
    resp = await svc.get_dashboard()

    symbols = {p.symbol for p in resp.pulse}
    assert "GLD" not in symbols    # the one failure dropped
    assert len(resp.pulse) == _EXPECTED_PULSE_TILES - 1    # everyone else survives


@pytest.mark.asyncio
async def test_pulse_non_finite_price_drops_tile_and_never_serializes_nan():
    """Regression (adversarial review): a NaN/Inf quote price must drop the tile
    (via _finite_float), never reaching the REQUIRED MarketPulseItemResponse.price
    as a non-standard JSON `NaN`/`Infinity` token — which would 500 the WHOLE
    dashboard for the cache window and defeat the per-tile degradation."""
    import json
    import math as _m

    svc, _fake = _fresh_service()

    async def nan_quote(ticker: str):
        if ticker == "SPY":
            return {"price": float("nan"), "changesPercentage": 0.5, "previousClose": 100.0}
        # A non-finite CHANGE (not price) must degrade to 0.0, not drop the tile.
        return {"price": 42.0, "changesPercentage": float("inf"), "previousClose": 41.0}

    svc.fmp.get_stock_price_quote = nan_quote  # type: ignore[assignment]
    resp = await svc.get_dashboard()

    symbols = {p.symbol for p in resp.pulse}
    assert "SPY" not in symbols  # NaN-price tile dropped
    assert len(resp.pulse) == _EXPECTED_PULSE_TILES - 1
    for p in resp.pulse:
        assert _m.isfinite(p.price) and p.price > 0
        assert _m.isfinite(p.change_percent)         # Inf change → 0.0
        assert p.previous_close is None or _m.isfinite(p.previous_close)
    # The whole response serializes with NO non-standard tokens.
    json.dumps(resp.model_dump(), allow_nan=False)


# ── 5. Session window per asset class (24/7 tiles) ────────────────────
# Regression: _fetch_sparkline called fetch_chart_data(..., "1D") with the
# DEFAULT extended_hours=False for every tile, so chart_helper._filter_regular_hours
# (a pure time-of-day test) stripped ~70% of Bitcoin's and gold/crude's bars, and
# _intraday_sparkline then pinned "latest day" to the last SURVIVING bar. The tile
# drew an equity-session slice next to a 24/7 live price — and contradicted the
# crypto/commodity DETAIL charts, which both pass extended_hours=True.


@pytest.mark.asyncio
async def test_pulse_sparkline_window_follows_the_asset_class(monkeypatch):
    svc, _fake = _fresh_service()
    seen: dict[str, bool] = {}

    real_fetch = hds.fetch_chart_data

    async def spy_fetch(fmp, symbol, range_code, interval=None, extended_hours=False):
        seen[symbol] = extended_hours
        return await real_fetch(
            fmp, symbol, range_code, interval=interval, extended_hours=extended_hours
        )

    monkeypatch.setattr(hds, "fetch_chart_data", spy_fetch)
    await svc.get_dashboard()

    by_symbol = {c["symbol"]: c["type"] for c in hds._PULSE_SYMBOLS}
    for symbol, kind in by_symbol.items():
        expected = kind in ("crypto", "commodity")
        assert seen[symbol] is expected, f"{symbol} ({kind}) window mismatch"


#: A MIXED strip, injected only by the two asset-class tests below.
#:
#: The shipped `_PULSE_SYMBOLS` is entitled ETFs only — Phase 4 dropped the `^`/futures
#: tiles and Bitcoin waits for Phase 5's CoinGecko move — so the real strip can no longer
#: exercise the crypto/commodity branch. That BRANCH still exists and Phase 5 will put
#: Bitcoin back through it, so these two keep driving it explicitly rather than being
#: deleted along with the symbols that used to reach it.
_MIXED_PULSE = [
    {"symbol": "SPY", "name": "S&P 500 ETF", "type": "etf"},
    {"symbol": "BTCUSD", "name": "Bitcoin", "type": "crypto"},
    {"symbol": "GCUSD", "name": "Gold", "type": "commodity"},
]


def _stub_crypto_chart(monkeypatch):
    """Serve the crypto tile the SAME bars the FMP fake serves everything else.

    ⚠️ Required since crypto moved to CoinGecko. `fetch_chart_data` now routes a crypto
    PAIR away from FMP entirely (FMP 402s every one), so `_FakeFMP.get_intraday_prices`
    is never reached for BTCUSD — the tile would otherwise degrade to an empty series and
    these assertions would fail for a reason that has nothing to do with what they test.

    The bars are returned UNCLIPPED, which is the real contract: a CoinGecko series is
    24/7 by construction, so there is no regular-hours filter to apply to it. That keeps
    the intent intact — crypto keeps its off-hours bars, equities are clipped — while
    GCUSD still exercises the FMP+extended_hours path for a continuously-quoted future.
    """
    async def _fake_crypto_chart(symbol, range_code, resolved_interval):
        return [
            {"date": "2026-06-26 02:00:00", "open": 98.0, "high": 98.5, "low": 97.5, "close": 98.0, "volume": 5},
            {"date": "2026-06-26 10:00:00", "open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0, "volume": 10},
            {"date": "2026-06-26 11:00:00", "open": 100.0, "high": 101.2, "low": 100.0, "close": 101.0, "volume": 12},
            {"date": "2026-06-26 12:00:00", "open": 101.0, "high": 102.4, "low": 101.0, "close": 102.0, "volume": 14},
            {"date": "2026-06-26 20:00:00", "open": 102.0, "high": 103.5, "low": 102.0, "close": 103.0, "volume": 8},
        ]

    monkeypatch.setattr(
        "app.services.chart_helper._fetch_crypto_chart_data", _fake_crypto_chart
    )


@pytest.fixture(autouse=True)
def _always_stub_the_crypto_chart(monkeypatch):
    """AUTOUSE, because the shipped strip now carries a Bitcoin tile.

    `_CRYPTO_PULSE_SYMBOL` (BTCUSD) is fetched on every `_build_pulse`, and its sparkline
    routes to CoinGecko — which `conftest.py`'s hermeticity guard blocks. Left unstubbed the
    call still *degrades* correctly (empty series, logged), but the blocked attempt makes
    every build slower and leaves a pending task at teardown, which is what broke
    `test_slow_pulse_build_does_not_block_the_dashboard`: it waits a fixed 0.5s for the
    shielded build to warm the cache.

    Stub the service, never exempt the host — `.claude/rules/testing.md`.
    """
    _stub_crypto_chart(monkeypatch)


@pytest.mark.asyncio
async def test_off_hours_bars_survive_for_crypto_and_are_clipped_for_indices(monkeypatch):
    """The behavioural half of the test above: same upstream bars, different series."""
    monkeypatch.setattr(hds, "_PULSE_SYMBOLS", _MIXED_PULSE)
    _stub_crypto_chart(monkeypatch)
    svc, _fake = _fresh_service()
    resp = await svc.get_dashboard()
    tiles = {p.symbol: p for p in resp.pulse}

    # SPY (equity/ETF hours) → only the 09:30–16:00 ET bars.
    assert tiles["SPY"].spark == [100.0, 101.0, 102.0]
    # BTCUSD (crypto) → the 02:00 and 20:00 ET bars survive too.
    assert tiles["BTCUSD"].spark == [98.0, 100.0, 101.0, 102.0, 103.0]
    # A commodity tile is an equity-hours ETF (GLD) since Phase 4: clipped like SPY.
    # (It used to share crypto's window when GCUSD was a continuously-quoted future.)
    assert tiles["GCUSD"].spark == [100.0, 101.0, 102.0]


@pytest.mark.asyncio
async def test_pulse_span_window_follows_the_asset_class_too(monkeypatch):
    """The SPAN must use the same window the bars were fetched with.

    `extended_hours` has to reach BOTH halves of `_fetch_sparkline`: the fetch
    (which decides which bars survive) and `intraday_span` (which decides where
    they sit). Passing it to only the fetch is silent — the series looks right and
    the position is wrong, so a Bitcoin tile measured against the 09:30–16:00
    bell reads as nearly finished at lunchtime while its own detail chart shows
    half a day left.
    """
    monkeypatch.setattr(hds, "_PULSE_SYMBOLS", _MIXED_PULSE)
    _stub_crypto_chart(monkeypatch)
    svc, _fake = _fresh_service()
    resp = await svc.get_dashboard()
    tiles = {p.symbol: p for p in resp.pulse}

    # The fake feed's last bar is 20:00 ET for the 24/7 tiles and 12:00 for the
    # equity-hours one (later bars are clipped by the regular-hours filter).
    index = tiles["SPY"]
    crypto = tiles["BTCUSD"]

    # Index: 12:00 bar + 5min interval, on a 390-minute session.
    assert index.spark_to == pytest.approx((12 * 60 + 5 - 570) / 390, abs=1e-3)
    # Crypto: 20:00 bar + 5min, on the full 1440-minute day. A DIFFERENT fraction
    # for the same feed — which is exactly what the window choice buys.
    assert crypto.spark_to == pytest.approx((20 * 60 + 5) / 1440, abs=1e-3)
    assert crypto.spark_to != index.spark_to


@pytest.mark.asyncio
async def test_every_pulse_tile_ships_an_ordered_span_in_range():
    svc, _fake = _fresh_service()
    resp = await svc.get_dashboard()
    for tile in resp.pulse:
        assert 0.0 <= tile.spark_from < tile.spark_to <= 1.0, tile.symbol


# ── 6. Signed zero ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_barely_negative_pulse_change_never_serializes_signed_zero():
    """round(-0.001, 2) is -0.0. iOS reads `changePercent >= 0` as TRUE for -0.0
    (tile paints green) while "%+.2f" prints "-0.00%" — a red number in green."""
    import math as _m

    svc, _fake = _fresh_service()

    async def tiny_negative_quote(ticker: str):
        return {"price": 42.0, "changesPercentage": -0.001, "previousClose": 42.0}

    svc.fmp.get_stock_price_quote = tiny_negative_quote  # type: ignore[assignment]
    resp = await svc.get_dashboard()

    assert resp.pulse, "expected tiles"
    for p in resp.pulse:
        assert p.change_percent == 0.0
        assert _m.copysign(1.0, p.change_percent) == 1.0, "signed zero on the wire"


# ── 7. Market status: holidays + half-days ────────────────────────────
# _market_status knew only weekday + time-of-day, so on ~10 holidays and 2
# half-days a year the strip read "Markets Open" over stale closes — and the same
# helper gates main.py's FMP pre-warmer and chat_service's "current numbers" line.


def test_market_status_closed_on_a_weekday_holiday():
    # Thanksgiving 2026 falls on Thursday 26 Nov — a weekday, mid-session.
    assert _market_status(datetime(2026, 11, 26, 11, 0)) == ("Markets Closed", False)
    # Christmas 2026 is a Friday.
    assert _market_status(datetime(2026, 12, 25, 11, 0)) == ("Markets Closed", False)
    # Good Friday 2026.
    assert _market_status(datetime(2026, 4, 3, 11, 0)) == ("Markets Closed", False)


def test_market_status_half_day_closes_at_1pm():
    # Day after Thanksgiving 2026 — trades to 13:00 ET, then shut (no after-hours).
    half_day = (2026, 11, 27)
    assert _market_status(datetime(*half_day, 11, 0)) == ("Markets Open", True)
    assert _market_status(datetime(*half_day, 12, 59)) == ("Markets Open", True)
    assert _market_status(datetime(*half_day, 13, 0)) == ("Markets Closed", False)
    assert _market_status(datetime(*half_day, 17, 0)) == ("Markets Closed", False)


def test_market_status_naive_datetime_is_read_as_eastern():
    """Guard rail for the delegation: utils.market_hours.session_phase stamps a
    naive datetime as UTC, but every case in this file means ET. _market_status
    must localize before delegating, or every boundary shifts 4-5 hours."""
    # 09:30 ET is 13:30 UTC. If the naive value were read as UTC it would land in
    # pre-market (04:00-09:30 ET), not the open.
    assert _market_status(datetime(2026, 6, 29, 9, 30)) == ("Markets Open", True)
    # 20:00 ET is midnight UTC — read as UTC it would be "closed" for the wrong
    # reason on the wrong day.
    assert _market_status(datetime(2026, 6, 29, 19, 59)) == ("After Hours", False)


# ── 8. Degraded pulse: TTL + timeout guard ────────────────────────────


@pytest.mark.asyncio
async def test_partial_pulse_is_not_pinned_for_the_full_ttl():
    """_build_pulse swallows per-tile failures and can never raise, so "didn't
    raise" was not "succeeded": one 2s FMP blip pinned a partial strip in a
    CLASS-level cache for the full 5 minutes, for every user."""
    svc, _fake = _fresh_service()

    async def flaky_quote(ticker: str):
        if ticker == "GLD":
            raise RuntimeError("FMP boom")
        return {"price": 42.0, "changesPercentage": 0.5, "previousClose": 41.0}

    svc.fmp.get_stock_price_quote = flaky_quote  # type: ignore[assignment]
    resp = await svc.get_dashboard()
    assert len(resp.pulse) == _EXPECTED_PULSE_TILES - 1

    ts, cached = HomeDashboardService._cache[hds._CACHE_KEY]
    assert len(cached) < _EXPECTED_PULSE_TILES
    # Age it past the DEGRADED ttl but well inside the healthy one.
    HomeDashboardService._cache[hds._CACHE_KEY] = (
        ts - (hds._CACHE_DEGRADED_TTL_SECONDS + 1), cached
    )
    svc.fmp.get_stock_price_quote = _FakeFMP().get_stock_price_quote  # type: ignore[assignment]
    again = await svc.get_dashboard()
    assert len(again.pulse) == _EXPECTED_PULSE_TILES, "degraded strip was pinned"


@pytest.mark.asyncio
async def test_healthy_pulse_is_cached_for_the_full_ttl():
    svc, fake = _fresh_service()
    await svc.get_dashboard()
    ts, cached = HomeDashboardService._cache[hds._CACHE_KEY]
    assert len(cached) == _EXPECTED_PULSE_TILES

    # Just past the degraded TTL — a COMPLETE strip must still be served.
    HomeDashboardService._cache[hds._CACHE_KEY] = (
        ts - (hds._CACHE_DEGRADED_TTL_SECONDS + 1), cached
    )
    calls_before = fake.quote_calls
    await svc.get_dashboard()
    assert fake.quote_calls == calls_before, "healthy strip re-fetched too early"


@pytest.mark.asyncio
async def test_slow_pulse_build_does_not_block_the_dashboard(monkeypatch):
    """Scanners/signals/themes each had an 8s ceiling; pulse was a bare await in
    the same gather, so one hung FMP call (30s httpx timeout + retries) blew past
    the iOS 30s URLSession ceiling and turned all of Home into an error banner."""
    svc, _fake = _fresh_service()
    monkeypatch.setattr(hds, "_PULSE_BUILD_TIMEOUT_SECONDS", 0.05)

    async def slow_quote(ticker: str):
        await asyncio.sleep(0.3)      # slower than the ceiling, fast enough to finish
        return {"price": 1.0, "changesPercentage": 0.0, "previousClose": 1.0}

    svc.fmp.get_stock_price_quote = slow_quote  # type: ignore[assignment]

    resp = await asyncio.wait_for(svc.get_dashboard(), timeout=2.0)
    # Cold cache → ships without the strip rather than stalling the whole screen.
    assert resp.pulse == []
    assert isinstance(resp, HomeDashboardResponse)

    # The `shield` is the load-bearing half: the timeout must NOT cancel the
    # shared build (CancelledError is a BaseException and would poison every
    # awaiter parked on `_inflight`). It keeps running and warms the cache, so
    # the NEXT request is served instantly.
    # Wait for the CONDITION, not a fixed interval. A fixed `sleep(0.5)` encoded an
    # assumption about total build time that the strip's composition can change — adding
    # the Bitcoin tile pushed the cold build past it, and the test failed for a reason
    # unrelated to what it asserts (that the shield keeps the build alive).
    for _ in range(40):                       # up to ~2s
        if hds._CACHE_KEY in HomeDashboardService._cache:
            break
        await asyncio.sleep(0.05)
    assert hds._CACHE_KEY in HomeDashboardService._cache
    assert len(HomeDashboardService._cache[hds._CACHE_KEY][1]) == _EXPECTED_PULSE_TILES
    assert HomeDashboardService._inflight == {}, "in-flight future leaked"


@pytest.mark.asyncio
async def test_pulse_timeout_serves_the_last_good_strip(monkeypatch):
    svc, _fake = _fresh_service()
    await svc.get_dashboard()                       # warm the cache
    good = list(HomeDashboardService._cache[hds._CACHE_KEY][1])
    assert len(good) == _EXPECTED_PULSE_TILES

    # Age it just past the normal TTL — expired, but still inside the
    # stale-serve ceiling, which is what "serve the last good strip" means.
    # (An epoch-0 timestamp would be older than the ceiling and correctly
    # yield the honest empty strip — see the ceiling test below.)
    HomeDashboardService._cache[hds._CACHE_KEY] = (
        _time.time() - (hds._CACHE_TTL_SECONDS + 5), good
    )
    monkeypatch.setattr(hds, "_PULSE_BUILD_TIMEOUT_SECONDS", 0.05)

    async def slow_quote(ticker: str):
        await asyncio.sleep(0.3)
        return {"price": 7.0, "changesPercentage": 0.0, "previousClose": 7.0}

    svc.fmp.get_stock_price_quote = slow_quote  # type: ignore[assignment]

    resp = await asyncio.wait_for(svc.get_dashboard(), timeout=2.0)
    # Stale beats blank.
    assert [p.symbol for p in resp.pulse] == [p.symbol for p in good]

    # …and the shielded rebuild still lands, replacing the stale strip.
    await asyncio.sleep(0.5)
    assert HomeDashboardService._cache[hds._CACHE_KEY][1][0].price == 7.0
    assert HomeDashboardService._inflight == {}


@pytest.mark.asyncio
async def test_stale_pulse_is_not_served_past_the_ceiling(monkeypatch):
    """Stale beats blank — but only up to a point. These prices render under a
    market status recomputed fresh on every request, so an unbounded stale serve
    shows a green "Markets Open" dot over quotes frozen half an hour ago. An
    EMPTY build is deliberately never cached, so during a total FMP outage the
    same entry would otherwise be re-served forever, ageing without bound."""
    svc, _fake = _fresh_service()
    await svc.get_dashboard()
    good = list(HomeDashboardService._cache[hds._CACHE_KEY][1])

    monkeypatch.setattr(hds, "_PULSE_BUILD_TIMEOUT_SECONDS", 0.05)

    async def dead_quote(ticker: str):
        await asyncio.sleep(0.3)
        return {}                      # every tile drops → _build_pulse returns []

    svc.fmp.get_stock_price_quote = dead_quote  # type: ignore[assignment]

    # Just inside the ceiling → the stale strip is still served.
    HomeDashboardService._cache[hds._CACHE_KEY] = (
        _time.time() - (hds._STALE_SERVE_CEILING_SECONDS - 5), good
    )
    resp = await asyncio.wait_for(svc.get_dashboard(), timeout=2.0)
    assert [p.symbol for p in resp.pulse] == [p.symbol for p in good]
    await asyncio.sleep(0.4)           # let the shielded empty build finish
    # An empty build must NOT overwrite the cache (nothing to serve next time).
    assert HomeDashboardService._cache[hds._CACHE_KEY][1] == good

    # Past the ceiling → honest empty, so iOS shows "Market data unavailable"
    # instead of half-hour-old prices under a live market header.
    HomeDashboardService._cache[hds._CACHE_KEY] = (
        _time.time() - (hds._STALE_SERVE_CEILING_SECONDS + 1), good
    )
    HomeDashboardService._inflight.clear()
    resp = await asyncio.wait_for(svc.get_dashboard(), timeout=2.0)
    assert resp.pulse == []
    # The status header is still computed fresh and still correct.
    assert resp.market_status_text
    await asyncio.sleep(0.4)


# ── The Bitcoin tile lives outside the strip's cache, deliberately ───────────

@pytest.mark.asyncio
async def test_a_failing_crypto_tile_does_not_shorten_the_strips_ttl(monkeypatch):
    """🔴 The reason the tile is NOT in `_PULSE_SYMBOLS`.

    The degraded-TTL gate is `equity tiles < len(_PULSE_SYMBOLS)`. Had Bitcoin been added to
    that list, a CoinGecko failure would drop the WHOLE strip to
    `_CACHE_DEGRADED_TTL_SECONDS` (45s) — so an upstream outage would make the strip refetch
    MORE often, not less, spending more quota exactly when the provider is unhealthy.
    """
    svc, _fake = _fresh_service()

    async def _no_crypto():
        return None

    monkeypatch.setattr(svc, "_get_crypto_pulse_tile", _no_crypto, raising=True)
    resp = await svc.get_dashboard()

    assert len(resp.pulse) == len(_PULSE_SYMBOLS), "the ETF tiles must be unaffected"
    assert "BTCUSD" not in {p.symbol for p in resp.pulse}
    # The strip is still COMPLETE as far as the TTL gate is concerned.
    cached = HomeDashboardService._cache[hds._CACHE_KEY][1]
    assert hds._equity_tile_count(cached) == len(_PULSE_SYMBOLS)


@pytest.mark.asyncio
async def test_a_healthy_six_tile_strip_is_not_treated_as_degraded():
    """The mirror-image bug: counting the full list against `len(_PULSE_SYMBOLS)` makes a
    perfectly healthy 6-tile strip compare unequal to 5 and get pinned at the 45s TTL."""
    svc, _fake = _fresh_service()
    resp = await svc.get_dashboard()
    assert len(resp.pulse) == _EXPECTED_PULSE_TILES
    cached = HomeDashboardService._cache[hds._CACHE_KEY][1]
    assert hds._equity_tile_count(cached) == len(_PULSE_SYMBOLS), (
        "the crypto tile is being counted against the entitled-ETF completeness gate"
    )


def test_the_crypto_tile_is_not_in_the_fmp_symbol_list():
    """Its presence in `_PULSE_SYMBOLS` would also put it in the FMP batch request, which
    402s every `…USD` pair — and would trip `test_asset_proxy_integrity`'s exit criterion."""
    from app.integrations.fmp_entitlements import is_blocked_symbol

    assert hds._CRYPTO_PULSE_SYMBOL["symbol"] not in {c["symbol"] for c in _PULSE_SYMBOLS}
    assert hds._CRYPTO_PULSE_SYMBOL["type"] == "crypto", (
        "the type drives the 24/7 sparkline window"
    )
    # Every symbol that DOES reach the FMP batch must be entitled.
    for cfg in _PULSE_SYMBOLS:
        assert not is_blocked_symbol(cfg["symbol"]), cfg["symbol"]


def test_the_crypto_tile_ttl_is_sized_for_the_monthly_quota():
    """CoinGecko Basic is 100,000 calls/MONTH = 2.3/min sustained. The strip rebuilds on a
    60s TTL forever, so the tile's own TTL is what keeps it affordable:
      60s  -> ~86,400/mo (~86% of the entire quota, for one tile)
      600s -> ~8,640/mo  (~8.6%)
    """
    assert hds._CRYPTO_PULSE_TTL_SECONDS >= 600, (
        "a shorter crypto tile TTL puts the Home strip on track to exhaust the monthly "
        "CoinGecko quota by itself"
    )
    monthly = (30 * 24 * 60 * 60) / hds._CRYPTO_PULSE_TTL_SECONDS
    assert monthly < 0.15 * 100_000, f"{monthly:,.0f} calls/month is too much of the cap"


@pytest.mark.asyncio
async def test_the_degradation_warning_still_fires_when_an_equity_tile_is_missing(caplog):
    """The operator-facing half of the completeness gate.

    With a Bitcoin tile in the list, a naive `len(pulse) < len(_PULSE_SYMBOLS)` is 5 < 5 —
    FALSE — when one ETF tile has failed and crypto has succeeded. The strip is genuinely
    degraded and the warning that says so would never fire again. That log is the signal
    this strip's health is judged by, so it has to count the entitled tiles specifically.
    """
    import logging

    svc, fake = _fresh_service()
    original = svc.fmp.get_stock_price_quote

    async def one_bad(ticker: str):
        if ticker == "GLD":
            raise RuntimeError("upstream down")
        return await original(ticker)

    svc.fmp.get_stock_price_quote = one_bad  # type: ignore[assignment]

    with caplog.at_level(logging.WARNING, logger="app.services.home_dashboard_service"):
        resp = await svc.get_dashboard()

    symbols = {p.symbol for p in resp.pulse}
    assert "GLD" not in symbols
    assert "BTCUSD" in symbols, "the crypto tile should still be there"
    assert len(resp.pulse) == len(_PULSE_SYMBOLS)   # 4 ETFs + 1 crypto == 5 == the naive count
    assert any("degraded" in r.message.lower() for r in caplog.records), (
        "the strip is degraded (4 of 5 entitled tiles) but nothing said so"
    )
