"""Ticker report deep check 2026-12-20: congress pill, competitors, macro, evidence lines.

Every case is a confirmed finding from that review, plus the outlier inputs around it."""

from __future__ import annotations

import copy
import logging
import math
from datetime import date, timedelta
from types import SimpleNamespace

import httpx
import pytest

import app.integrations.fred as fred
from app.integrations.fmp import FMPNotEntitledException, FMPUnavailableException
from app.schemas.holders import (
    CongressActivitiesDataSchema, CongressActivitySummarySchema, HoldersResponse,
    RecentActivitiesSchema,
)
from app.schemas.ticker_report import HiddenMarketSignalsResponse, TickerReportResponse
from app.services.agents import ticker_report_data_collector as C
from tests import test_ticker_report_schema_parity as parity

LOGGER = C.logger.name
# Autouse here too: `_assemble` must not look up live peer benchmarks.
_no_live_benchmark_lookup = parity._no_live_benchmark_lookup


# ── Congress ──────────────────────────────────────────────────────────


def _holders(buyers=0, sellers=0, bought=0.0, sold=0.0):
    summary = SimpleNamespace(
        num_buyers=buyers, num_sellers=sellers, total_buys_in_millions=bought,
        total_sells_in_millions=sold, period_description="Last 12 Months",
    )
    return SimpleNamespace(recent_activities=SimpleNamespace(
        congress_activities=SimpleNamespace(summary=summary, activities=[])))


SHORT = {"shares_short": 5_000_000.0, "days_to_cover": 1.2, "settlement_date": "2026-11-28"}


@pytest.mark.parametrize("buyers,sellers,bought,sold,expected", [
    (4, 6, 4.17, 0.12, "balanced"),   # dollars say buy, members say sell
    (4, 3, 0.04, 0.06, "balanced"),   # the mirror image
    (6, 4, 4.17, 0.12, "buy"),
    (3, 4, 0.04, 0.06, "sell"),
    (7, 7, 17.66, 0.5, "balanced"),
    (5, 2, 1.0, 1.0, "balanced"),
    (5, 2, None, None, "balanced"),   # blank totals are no direction
])
def test_net_direction_needs_the_members_and_the_dollars(buyers, sellers, bought, sold, expected):
    hms = C._build_hidden_market_signals(_holders(buyers, sellers, bought, sold), None, None)
    assert hms["congress"]["net_direction"] == expected


def test_a_failed_congress_feed_is_marked_and_a_clean_one_is_not():
    lost = C._build_hidden_market_signals(None, SHORT, 1e8)
    assert lost["congress"] is None and lost["congress_unavailable"] is True
    quiet = C._build_hidden_market_signals(_holders(), SHORT, 1e8)
    assert quiet["congress"] is None and quiet["congress_unavailable"] is None
    partial = C._build_hidden_market_signals(
        _holders(3, 1, 1.0, 0.1), None, None, congress_unavailable=True)
    assert partial["congress"]["num_buyers"] == 3 and partial["congress_unavailable"] is True
    assert C._build_hidden_market_signals(None, None, None) is None, "still hidden"


def test_a_malformed_holders_object_is_logged_and_marked(caplog):
    broken = SimpleNamespace(recent_activities=None)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        hms = C._build_hidden_market_signals(broken, SHORT, 1e8, ticker="ZZZ")
    assert hms["congress_unavailable"] is True
    assert "ticker=ZZZ step=congress failed: AttributeError" in caplog.text


@pytest.mark.parametrize("holders,degraded,expected", [
    (None, [], True),                                                 # refused symbol
    (None, ["holders_response:TimeoutError"], True),
    (object(), ["holders_response:Senate latest+House disclosure"], True),
    (object(), ["holders_response:Historical prices+House latest"], True),
    (object(), ["holders_response:Historical prices"], False),
    (object(), ["insider_trades:Senate latest"], False),              # another section
    (object(), [], False),
    (object(), None, False),
    (object(), [None, 7, "holders_response"], False),                 # malformed entries
])
def test_the_congress_feed_verdict(holders, degraded, expected):
    out = SimpleNamespace(holders_response=holders, degraded_sections=degraded)
    assert C._congress_feed_lost(out) is expected


def _assemble(mutate=None):
    out = parity._make_collected_data()
    if mutate:
        mutate(out)
    coll = C.TickerReportDataCollector()
    coll._build_sections(out)
    return coll.assemble_report(out, parity.stage_a_fallback())


def test_the_flag_reaches_the_wire_and_old_rows_still_decode():
    def lose(out):
        out.holders_response = None
        out.short_interest = dict(SHORT)
        out.shares_float = {"floatShares": 1e8}

    hidden = _assemble(lose)["hidden_market_signals"]
    assert hidden["congress_unavailable"] is True
    assert HiddenMarketSignalsResponse.model_validate(hidden).congress_unavailable is True
    old = {k: v for k, v in hidden.items() if k != "congress_unavailable"}
    assert HiddenMarketSignalsResponse.model_validate(old).congress_unavailable is None


def test_one_lost_chamber_reaches_the_wire_with_the_trades_that_did_arrive():
    def mutate(degraded):
        def apply(out):
            out.holders_response = HoldersResponse(
                symbol="AAPL", recent_activities=RecentActivitiesSchema(
                    congress_activities=CongressActivitiesDataSchema(
                        summary=CongressActivitySummarySchema(
                            num_buyers=3, num_sellers=1, total_buys_in_millions=1.0))))
            out.degraded_sections = degraded
        return apply

    lost = _assemble(mutate(["holders_response:House disclosure"]))["hidden_market_signals"]
    assert lost["congress"]["num_buyers"] == 3 and lost["congress_unavailable"] is True
    read = _assemble(mutate([]))["hidden_market_signals"]
    assert read["congress"]["num_buyers"] == 3 and read["congress_unavailable"] is None


# ── Competitors ───────────────────────────────────────────────────────


def _peer(symbol, cap, currency=None, name=None, cik=None):
    row = {"symbol": symbol, "mktCap": cap, "companyName": name or f"{symbol} Co",
           "sector": "Technology", "industry": "Internet Content & Information"}
    if currency is not None:
        row["currency"] = currency
    if cik is not None:
        row["cik"] = cik
    return row


def _rivals(profile, peers, ticker="GOOGL"):
    ratios = {str(p.get("symbol")).strip().upper(): {"returnOnCapitalEmployed": 0.2}
              for p in peers if isinstance(p, dict)}
    rows = C._build_competitors(
        ticker, profile, [], 10.0, peers, ratios,
        peer_ranks={s: i + 1 for i, s in enumerate(ratios)}, n_total_peers=len(ratios),
        focal_roic_ttm=0.25,
    )
    return {r["ticker"] for r in rows}


GOOGL = {"symbol": "GOOGL", "mktCap": 4.18e12, "companyName": "Alphabet Inc.",
         "currency": "USD", "cik": "0001652044"}


def test_a_won_cap_never_outranks_a_dollar_one():
    """The served GOOGL list: NAVER and Kakao in won pushed Meta off."""
    peers = [
        _peer("035420.KS", 33e12, "KRW"), _peer("035720.KS", 17e12, "KRW"),
        _peer("MSFT", 3.8e12, "USD"), _peer("AMZN", 2.4e12, "USD"),
        _peer("META", 1.6e12, "USD"), _peer("ORCL", 6e11),
    ]
    assert _rivals(GOOGL, peers) == {"MSFT", "AMZN", "META", "ORCL"}


def test_a_large_foreign_rival_still_makes_the_list():
    focal = {"symbol": "MU", "mktCap": 2.5e11, "currency": "USD"}
    peers = [
        _peer("285A.T", 9e12, "JPY"),        # about $60B
        _peer("2454.TW", 2.2e12, " twd "),   # about $69B
        _peer("SMALL.T", 6e11, "JPY"),       # about $4B, under the $5B floor
        _peer("WDC", 4e10, "USD"),
    ]
    assert _rivals(focal, peers, "MU") == {"285A.T", "2454.TW", "WDC"}


def test_an_unknown_currency_is_skipped_and_named(caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        rows = _rivals({"symbol": "X", "mktCap": 1e10}, [
            _peer("TEVA.TA", 9e12, "ILA"), _peer("ODD", 9e12, "???"), _peer("OK", 2e10, "USD"),
        ], "X")
    assert rows == {"OK"}
    assert "TEVA.TA trades in 'ILA'" in caplog.text and "ODD trades in '???'" in caplog.text


def test_the_focal_floor_is_in_dollars_too():
    """A yen filer's own cap set a 5% floor no dollar rival could reach."""
    toyota = {"symbol": "7203.T", "mktCap": 45e12, "currency": "JPY"}   # about $300B
    assert _rivals(toyota, [_peer("GM", 6e10, "USD")], "7203.T") == {"GM"}


@pytest.mark.parametrize("cap,currency,expected", [
    (1e9, None, 1e9), (1e9, "", 1e9), (1e9, "  ", 1e9), (1e9, "usd", 1e9),
    (1.4e12, "KRW", 1e9), (None, "KRW", 0.0), (float("nan"), None, 0.0),
    (float("inf"), "USD", 0.0), (-5.0, "USD", 0.0), (True, "USD", 0.0), ("bad", "USD", 0.0),
    (1e9, "US$", None), (1e9, 840, None),
])
def test_cap_usd_outliers(cap, currency, expected):
    got = C._cap_usd({"symbol": "P", "mktCap": cap, "currency": currency})
    assert got == (pytest.approx(expected) if expected is not None else None)


def test_cap_usd_of_no_profile_is_zero():
    assert C._cap_usd(None) == 0.0 and C._cap_usd([1]) == 0.0 and C._cap_usd({}) == 0.0


def test_a_company_is_never_its_own_competitor():
    twin = _peer("GOOG", 4.17e12, "USD", "Alphabet Inc. Class C", "1652044")
    no_cik = _peer("GOOGL.MX", 7e13, "MXN", "Alphabet Inc.")
    assert _rivals(GOOGL, [twin, no_cik, _peer("META", 1.6e12, "USD", cik="1326801")]) == {"META"}


def test_one_row_per_rival_and_the_larger_listing_wins():
    peers = [
        _peer("BRK-A", 9e11, "USD", "Berkshire Hathaway Inc.", "1067983"),
        _peer("BRK-B", 1e12, "USD", "Berkshire Hathaway Inc.", "1067983"),
        _peer("TSM", 1.2e12, "USD", "Taiwan Semiconductor Manufacturing Co", "1046179"),
        _peer("2330.TW", 3.5e13, "TWD", "Taiwan Semiconductor Manufacturing Co."),
    ]
    assert _rivals({"symbol": "X", "mktCap": 1e11}, peers, "X") == {"BRK-B", "TSM"}


def test_the_freed_slot_goes_to_the_next_rival():
    twins = [_peer(f"T{i}", 9e11 - i, name="Twin Corp", cik="55") for i in range(4)]
    others = [_peer(f"O{i}", 5e11 - i * 1e10) for i in range(4)]
    assert _rivals({"symbol": "X", "mktCap": 1e11}, twins + others, "X") == {
        "T0", "O0", "O1", "O2", "O3"}


@pytest.mark.parametrize("a,b,same", [
    ({"cik": "0000000012", "companyName": "A"}, {"cik": 12, "companyName": "B"}, True),
    ({"cik": "12", "companyName": "Same Inc"}, {"cik": "13", "companyName": "Same Inc"}, False),
    ({"companyName": "Same Inc. Class A"}, {"cik": "13", "companyName": "same inc"}, True),
    ({"companyName": ""}, {"companyName": ""}, False),
    ({}, {}, False), ({"cik": None}, {"cik": None}, False), (None, {"cik": "1"}, False),
    ({"companyName": 42}, {"companyName": 42}, False),
    ({"cik": "0", "companyName": "A"}, {"cik": "0", "companyName": "B"}, False),
])
def test_same_issuer(a, b, same):
    assert C._same_issuer(a, b) is same


def test_bad_peer_rows_do_not_stop_the_list():
    peers = [None, "x", {}, {"symbol": None, "mktCap": 1e12},
             _peer("NAN", float("nan"), "USD"), _peer("OK", 2e12, "USD")]
    ratios = {"OK": {"returnOnCapitalEmployed": 0.2}}
    rows = C._build_competitors("X", None, [], None, peers, ratios, focal_roic_ttm=0.2)
    assert [r["ticker"] for r in rows] == ["OK"]


@pytest.mark.parametrize("industry,expected", [
    ("Regulated Gas", "utility"), ("Regulated Electric", "utility"),
    ("Regulated Water", "utility"), ("Utilities - Renewable", "utility"),
    ("Oil & Gas Midstream", "energy"), ("Oil & Gas E&P", "energy"),
    ("Banks - Regional", "bank"), ("", None),
])
def test_a_gas_utility_is_a_utility(industry, expected):
    classify = next(
        f for n, f in vars(C).items()
        if callable(f) and "_MOAT_ARCHETYPE_KEYWORDS" in getattr(
            getattr(f, "__code__", None), "co_names", ())
    )
    assert classify(industry) == expected


# ── Macro ─────────────────────────────────────────────────────────────


def _ind(symbol, three=None, level=None, one=None):
    return {"symbol": symbol, "label": symbol, "level": level,
            "change_3m_pct": three, "change_1m_pct": one}


def _fred(series, latest=None, yoy=None, six=None):
    return {"series_id": series, "latest": latest, "as_of": "2026-12-01",
            "yoy_pct": yoy, "change_6mo_pct": six}


def _score(indicators=(), fred_rows=(), sector="Technology"):
    f = C._build_macro_risk_factors_from_fred(list(fred_rows))
    m = C._build_macro_risk_factors_from_indicators(list(indicators), sector)
    return C._merge_macro_risk_factors(f, m), *C._compute_macro_threat(f + m, sector)


@pytest.mark.parametrize("sector", ["Technology", "Real Estate", "Industrials", None, "Nowhere"])
def test_tailwinds_alone_are_never_a_threat(sector):
    """A falling dollar with falling yields read CRITICAL 4.95 for Technology."""
    cards, tier, composite = _score([_ind("USD", -6.5), _ind("UST10Y", -26.0)], sector=sector)
    assert (tier, composite) == ("low", 1.0)
    assert {c["title"] for c in cards} == {"USD Weakness", "Sharp Rate Move"}
    assert {c["severity"] for c in cards} == {"elevated"}
    assert all(c["impact"] == 0.4 for c in cards)


def test_fed_easing_is_not_a_threat_and_tightening_is():
    _, tier, _ = _score(fred_rows=[_fred("FEDFUNDS", 1.5, six=-2.5)], sector="Real Estate")
    assert tier == "low"
    cards, tier, _ = _score(fred_rows=[_fred("FEDFUNDS", 1.5, six=2.5)], sector="Real Estate")
    assert tier == "high" and cards[0]["trend"] == "worsening" and cards[0]["severity"] == "severe"


def test_adverse_moves_keep_their_size():
    cards, tier, _ = _score([_ind("USD", 6.5), _ind("UST10Y", 26.0)])
    assert tier in ("severe", "critical")
    assert {c["severity"] for c in cards} == {"severe"}


def test_a_crude_collapse_still_counts():
    _, tier, composite = _score([_ind("WTI", -25.0)], sector="Energy")
    assert tier == "high" and composite > 1.0


def test_a_tailwind_never_leads_the_headline():
    cards, tier, _ = _score([_ind("UST10Y", -26.0), _ind("USD", 2.0)])
    assert [c["title"] for c in cards] == ["USD Strength", "Sharp Rate Move"]
    only, tier, _ = _score([_ind("USD", -6.5)])
    stripped = [C._strip_risk_group(c) for c in only]
    for text in (C._fallback_macro_headline(tier, stripped, measured=True),
                 C._fallback_macro_brief(tier, stripped, measured=True)):
        assert "tailwind" in text and "led by" not in text and "chiefly" not in text


@pytest.mark.parametrize("sector,change,shown", [
    ("Energy", 37.9, False), ("Energy", -24.0, True), ("Technology", 37.9, True),
    (None, 37.9, True), ("Energy", float("nan"), False),
])
def test_rising_oil_is_no_risk_for_an_energy_company(sector, change, shown):
    out = C._build_macro_risk_factors_from_indicators([_ind("WTI", change)], sector)
    assert bool(out) is shown


def test_the_report_passes_the_sector_to_the_oil_gate():
    def energy(sector):
        def mutate(out):
            out.profile["sector"] = sector
            out.macro_indicators = [_ind("WTI", 37.9)]
            out.fred_indicators = [_fred("CPIAUCSL", 300.0, yoy=1.0)]
        return {f["title"] for f in _assemble(mutate)["macro_data"]["risk_factors"]}

    assert energy("Energy") == set()
    assert energy("Technology") == {"Oil Price Pressure"}


def test_a_level_never_claims_a_direction():
    rows = [
        _fred("CPIAUCSL", 320.0, yoy=6.0), _fred("PCEPILFE", 130.0, yoy=5.0),
        _fred("T5YIE", 3.7), _fred("DGS10", 12.0), _fred("T10Y2Y", -1.2),
        _fred("ICSA", 450_000.0), _fred("BAMLH0A0HYM2", 9.0), _fred("FEDFUNDS", 6.0),
    ]
    out = C._build_macro_risk_factors_from_fred(rows)
    assert len(out) == 9
    assert {f["title"]: f["trend"] for f in out if f["trend"] != "stable"} == {}
    moves = C._build_macro_risk_factors_from_fred(
        [_fred("UNRATE", 4.6, six=0.5), _fred("FEDFUNDS", 1.0, six=1.2)])
    assert [f["trend"] for f in moves] == ["worsening", "worsening"]


@pytest.mark.parametrize("spread,title", [
    (-0.5, "Inverted Yield Curve"), (0.0, "Flat Yield Curve"), (0.19, "Flat Yield Curve"),
    (0.3, "Flat Yield Curve"), (0.31, "Narrow Yield Spread"), (1.0, "Narrow Yield Spread"),
    (1.01, None),
])
def test_the_curve_card_names_the_level(spread, title):
    out = C._build_macro_risk_factors_from_fred([_fred("T10Y2Y", spread)])
    assert [f["title"] for f in out] == ([title] if title else [])
    for f in out:
        assert "flattening" not in f["description"].lower()
        assert f["description"].startswith(f"10Y-2Y spread at {spread:+.2f}% — ")
        assert C._infer_risk_group(f["category"], f["title"]) == "yield_curve"


@pytest.mark.parametrize("value,title", [
    (2.11, "Inflation Expectations Above Target"),
    (3.49, "Inflation Expectations Above Target"),
    (3.5, "Unanchored Inflation Expectations"), (9.0, "Unanchored Inflation Expectations"),
])
def test_unanchored_needs_an_unanchored_reading(value, title):
    (card,) = C._build_macro_risk_factors_from_fred([_fred("T5YIE", value)])
    assert card["title"] == title
    assert C._infer_risk_group("inflation", title) == "inflation_exp"


@pytest.mark.parametrize("move,severity", [
    (1, "elevated"), (3, "high"), (5, "severe"), (7, "critical")])
def test_the_printed_unemployment_move_decides_its_band(move, severity):
    """4.0 → 4.3 and 4.1 → 4.4 both print +0.30pp and were graded differently."""
    for tenths in range(33, 80):
        start, end = tenths / 10, (tenths + move) / 10
        (card,) = C._build_macro_risk_factors_from_fred([_fred("UNRATE", end, six=end - start)])
        assert card["severity"] == severity, (start, end)


def test_nan_and_missing_macro_values_make_no_card():
    nan = float("nan")
    rows = [_fred(s, nan, yoy=nan, six=nan) for s in (
        "CPIAUCSL", "PCEPILFE", "T5YIE", "DGS10", "T10Y2Y", "ICSA", "FEDFUNDS", "UNRATE")]
    assert C._build_macro_risk_factors_from_fred(rows) == []
    assert C._build_macro_risk_factors_from_fred([_fred("UNRATE")]) == []
    assert C._build_macro_risk_factors_from_indicators([], "Energy") == []
    assert C._compute_macro_threat([], None) == ("low", 1.0)


def test_unmeasured_is_marked_only_when_nothing_was_read():
    def macro(fred_rows, indicators):
        def mutate(out):
            out.fred_indicators, out.macro_indicators = fred_rows, indicators
        return _assemble(mutate)["macro_data"]

    calm_fred = [_fred("CPIAUCSL", 300.0, yoy=1.0)]
    calm = [_ind("VOL", level=7.0)]
    assert macro([], [])["_unmeasured"] is True
    assert macro([], calm)["_unmeasured"] is True, "one calm tier does not vouch for the other"
    assert "unknown" in macro([], calm)["intelligence_brief"]
    assert macro(calm_fred, calm)["_unmeasured"] is False
    assert macro([], [_ind("VOL", level=30.0)])["_unmeasured"] is False, "a factor was read"


# ── Macro: an outage is not frozen ────────────────────────────────────


def _closes():
    today = date.today()
    return [{"date": (today - timedelta(days=i)).isoformat(),
             "close": 100.0 + math.sin(i)} for i in range(1, 300)]


class _FMP:
    def __init__(self, error=None, rows=None):
        self.error, self.rows, self.calls = error, rows, 0

    async def get_historical_prices(self, symbol, *_a):
        self.calls += 1
        if self.error:
            raise self.error
        return _closes() if self.rows is None else self.rows


class _Fred:
    def __init__(self, down=(), configured=True):
        self.down, self.is_configured = set(down), configured

    async def get_observations(self, series_id, *, limit=13):
        if series_id in self.down:
            fred._mark_failed((series_id, f"obs:{limit}"))
            return []
        return [fred.FREDObservation(date=r["date"], value=r["close"]) for r in _closes()]

    async def get_snapshot(self, series_id):
        if series_id in self.down:
            fred._mark_failed((series_id, "obs:14"))
            return None
        return fred.FREDSeriesSnapshot(series_id=series_id, latest=1.0, as_of="2026-12-01")


@pytest.fixture
def clean(monkeypatch):
    def wipe():
        for store in (C._macro_snapshot_cache, C._macro_snapshot_inflight, C._market_series_cache,
                      fred._FAILED_AT, fred._CACHE, fred._REFUSED):
            store.clear()

    wipe()
    yield lambda client: monkeypatch.setattr(fred, "get_fred_client", lambda: client)
    wipe()


def _age_snapshot(seconds):
    for key, (stamp, rows) in list(C._macro_snapshot_cache.items()):
        C._macro_snapshot_cache[key] = (stamp - seconds, rows)


@pytest.mark.asyncio
async def test_a_partial_snapshot_is_refetched_after_two_minutes(clean):
    client, fmp = _Fred(down=("DCOILWTICO", "DGS10", "DTWEXBGS")), _FMP()
    clean(client)
    coll = C.TickerReportDataCollector(fmp=fmp)
    first = await coll._fetch_macro_indicators()
    assert {r["symbol"] for r in first} == {"GOLD", "VOL"}
    assert first.transient_missing == ("USD", "UST10Y", "WTI")
    client.down.clear()
    _age_snapshot(100)
    assert len(await coll._fetch_macro_indicators()) == 2, "held for the failure window"
    _age_snapshot(30)
    healed = await coll._fetch_macro_indicators()
    assert len(healed) == 5 and healed.transient_missing == ()


@pytest.mark.asyncio
async def test_a_full_snapshot_is_kept_for_the_hour(clean):
    clean(_Fred())
    fmp = _FMP()
    coll = C.TickerReportDataCollector(fmp=fmp)
    assert len(await coll._fetch_macro_indicators()) == 5
    _age_snapshot(3000)
    await coll._fetch_macro_indicators()
    assert fmp.calls == 2
    _age_snapshot(700)
    await coll._fetch_macro_indicators()
    assert fmp.calls == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("client,fmp,lost", [
    (_Fred(configured=False), _FMP(), ()),                          # unset key repeats
    (_Fred(), _FMP(error=FMPNotEntitledException("no licence")), ()),
    (_Fred(), _FMP(error=httpx.ReadTimeout("slow")), ("GOLD", "VOL")),
    (_Fred(), _FMP(error=FMPUnavailableException("503")), ("GOLD", "VOL")),
    (_Fred(), _FMP(rows=[]), ("GOLD", "VOL")),
    (_Fred(), _FMP(rows=_closes()[:5]), ("VOL",)),                   # too short for a volatility
])
async def test_only_an_outage_counts_as_lost(clean, client, fmp, lost):
    clean(client)
    rows = await C.TickerReportDataCollector(fmp=fmp)._fetch_macro_indicators()
    assert rows.transient_missing == lost


@pytest.mark.asyncio
async def test_a_lost_fred_series_marks_the_collection(clean, caplog):
    clean(_Fred(down=("CPIAUCSL",)))
    coll = C.TickerReportDataCollector(fmp=_FMP())
    out = SimpleNamespace(
        fred_indicators=await coll._fetch_fred_indicators(),
        macro_indicators=await coll._fetch_macro_indicators(), degraded_sections=[],
    )
    assert "CPIAUCSL" not in {r["series_id"] for r in out.fred_indicators}
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        C._note_partial_macro(out, "AAPL")
    assert out.degraded_sections == ["macro:partial"]
    assert "AAPL: the macro backdrop is missing CPIAUCSL" in caplog.text


@pytest.mark.asyncio
async def test_a_healthy_or_unconfigured_read_marks_nothing(clean):
    for client in (_Fred(), _Fred(configured=False)):
        clean(client)
        C._macro_snapshot_cache.clear()
        coll = C.TickerReportDataCollector(fmp=_FMP())
        out = SimpleNamespace(
            fred_indicators=await coll._fetch_fred_indicators(),
            macro_indicators=await coll._fetch_macro_indicators(), degraded_sections=[])
        C._note_partial_macro(out, "AAPL")
        assert out.degraded_sections == []
    plain = SimpleNamespace(fred_indicators=[], macro_indicators=None, degraded_sections=[])
    C._note_partial_macro(plain, "AAPL")
    assert plain.degraded_sections == [], "a plain empty list carries no verdict"


def test_the_collector_notes_it_after_pass_one():
    """The pass-1 method calls the note (a comment does not count)."""
    callers = [
        name for name, fn in vars(C.TickerReportDataCollector).items()
        if "_note_partial_macro" in getattr(getattr(fn, "__code__", None), "co_names", ())
    ]
    assert len(callers) == 1


def test_the_marker_survives_a_copy_of_the_collection():
    rows = C._MacroRows([{"symbol": "GOLD"}])
    rows.transient_missing = ("WTI",)
    assert copy.deepcopy(rows).transient_missing == ("WTI",)
    assert rows == [{"symbol": "GOLD"}] and C._MacroRows().transient_missing == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("status,transient", [(503, True), (429, True), (408, True),
                                              (400, False), (404, False), (None, True)])
async def test_a_refused_series_is_not_an_outage(clean, monkeypatch, status, transient):
    class _Client:
        def __init__(self, **_kw): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *_a): return False
        async def get(self, url, params=None):
            if status is None:
                raise httpx.ConnectTimeout("down")
            return httpx.Response(status, request=httpx.Request("GET", "https://fred.test"))

    monkeypatch.setattr(fred.httpx, "AsyncClient", _Client)
    client = fred.FREDClient(api_key="k")
    assert await client.get_observations("GONE", limit=14) == []
    assert fred.read_failed_transiently("GONE") is transient
    assert fred.read_failed_transiently("OTHER") is False
    fred._cache_set(("GONE", "obs:14"), [])
    assert fred.read_failed_transiently("GONE") is False and not fred._REFUSED


# ── Evidence lines ────────────────────────────────────────────────────


def _collected(**over):
    out = C.CollectedTickerData(ticker="ACME", persona_key="warren_buffett")
    out.profile = {"companyName": "Acme", "symbol": "ACME", "sector": "Technology",
                   "industry": "Software - Infrastructure", "mktCap": 1e11}
    out.quote = {"price": 70.0}
    out.income = [{"date": "2025-12-31", "fiscalYear": "2025", "revenue": 8e10,
                   "netIncome": 1.2e10, "reportedCurrency": "USD"}]
    for key, value in over.items():
        setattr(out, key, value)
    return out


def _context(out):
    coll = C.TickerReportDataCollector.__new__(C.TickerReportDataCollector)
    coll._compute_metrics(out)
    return C.build_financial_context(out)


def _est(year, revenue, eps):
    return {"date": f"{year}-12-31", "revenueAvg": revenue, "epsAvg": eps, "symbol": "ACME"}


def test_the_evidence_shows_the_next_two_years_not_the_last_two():
    rows = [_est(2030, 2e11, 9.0), _est(2029, 1.8e11, 8.0), _est(2028, 1.5e11, 7.0),
            _est(2027, 1.2e11, 0), _est(2026, 1e11, -2.0), _est(2025, 7e10, 1.0)]
    ctx = _context(_collected(estimates=rows))
    block = ctx.split("Analyst Estimates:\n")[1].splitlines()[:2]
    assert block == ["  FY2026 (ends 2026-12-31): Rev $100B, EPS -$2.00",
                     "  FY2027 (ends 2027-12-31): Rev $120B, EPS N/A"]
    assert "FY2028" not in ctx and "EPS $0.00" not in ctx


@pytest.mark.parametrize("estimates", [
    [], None, [_est(2025, 7e10, 1.0), _est(2024, 6e10, 1.0)],
])
def test_no_forecast_year_prints_no_heading(estimates):
    assert "Analyst Estimates:" not in _context(_collected(estimates=estimates))


def test_without_statements_a_past_year_is_not_a_forecast():
    out = _collected(income=[], estimates=[_est(2021, 1e10, 1.0), _est(2099, 9e11, 3.0)])
    ctx = _context(out)
    assert "FY2099" in ctx and "FY2021" not in ctx


def test_a_bad_estimate_row_costs_only_itself():
    rows = [None, "x", {"date": None}, {"date": "2027-12-31"}, _est(2026, None, float("nan"))]
    # The evidence renderer alone: the scored CAGR in `_compute_metrics` is another reader.
    ctx = C.build_financial_context(_collected(estimates=rows))
    assert "FY2026 (ends 2026-12-31): Rev N/A, EPS N/A" in ctx


@pytest.mark.parametrize("flow,text", [
    (-12.2, "net selling of 12.2M shares"), (12.2, "net buying of 12.2M shares"),
    (-43100.0, "net selling of 43,100.0M shares"), (0.0, "no net change in shares"),
    (-0.04, "no net change in shares"), (None, "net share change not available"),
    (float("nan"), "net share change not available"), (True, "net share change not available"),
])
def test_the_institution_line_has_no_sign(flow, text):
    assert C._institutions_flow_text(flow) == text
    hedge = SimpleNamespace(
        summary=SimpleNamespace(is_positive=True, total_net_flow=flow,
                                period_description="Last quarter"),
        flow_data=[],
    )
    ctx = _context(_collected(holders_response=SimpleNamespace(hedge_funds_data=hedge)))
    assert f"Institutions (13F, Last quarter): {text}" in ctx
    assert "informative flow" not in ctx


@pytest.mark.parametrize("estimate", [
    None, SimpleNamespace(status="refused", refusal_reason="Free cash flow was negative.",
                          model_dump=lambda: {"status": "refused"}),
])
def test_a_missing_estimate_is_never_evidence(monkeypatch, estimate):
    monkeypatch.setattr(C.settings, "DCF_ENABLED", True)
    ctx = _context(_collected(caydex_dcf=estimate))
    word = "not published" if estimate else "unavailable"
    assert f"Caydex Fair Value Estimate: {word}.\n{C._NO_ESTIMATE_RULE}" in ctx
    assert "Free cash flow was negative" not in ctx
    monkeypatch.setattr(C.settings, "DCF_ENABLED", False)
    assert "Caydex" not in _context(_collected(caydex_dcf=estimate))


def test_a_margin_says_ttm_only_when_it_is():
    ttm = [{"grossProfitMarginTTM": 0.5, "netProfitMarginTTM": 0.2, "revenuePerShareTTM": 9.0}]
    annual = [{"operatingProfitMargin": 0.3, "netProfitMargin": 0.1, "revenuePerShare": 8.0}]
    ctx = _context(_collected(ratios_ttm=ttm, ratios=annual))
    assert "Gross Margin (TTM): 50.0%" in ctx and "Net Margin (TTM): 20.0%" in ctx
    assert "Operating Margin: 30.0%" in ctx, "the annual figure is not tagged"
    ctx = _context(_collected(ratios_ttm=[], ratios=annual))
    assert "(TTM)" not in ctx and "Net Margin: 10.0%" in ctx
    for junk in (None, [None], "x", {}, [[]]):
        assert C._margin_period_tag(SimpleNamespace(ratios_ttm=junk), "netProfitMargin") == ""


def _metric(name, value, key=None, score=None, label=None):
    return SimpleNamespace(name=name, value=value, metric_key=key, score=score,
                           period_label=label, peer_level=None)


def test_each_card_states_the_period_its_rows_cover():
    out = SimpleNamespace(
        ticker="ACME", non_lender_member=False, profile={"industry": "Software"},
        snap_growth=SimpleNamespace(rating=2, metrics=[_metric("EPS Growth", "+1%")]),
        snap_profitability=SimpleNamespace(rating=4, metrics=[
            _metric("Gross Margin", "50.0%", "gross_margin", 4),
            _metric("Net Margin", "9.0%", "net_margin"),        # fiscal-year fallback
            _metric("Operating Margin", "—", "operating_margin"),
            _metric("ROE", "N/M", "roe"),
        ]),
        snap_valuation=SimpleNamespace(rating=3, metrics=[
            _metric("P/E", "20.0", "pe", 3), _metric("P/FCF", "31.0", "pfcf", 2, "FY2026"),
        ]),
        snap_health=SimpleNamespace(rating=0, metrics=[
            _metric("Current Ratio", "1.2", "current_ratio", 3),
            _metric("Interest Coverage", "8.0x", "interest_coverage", 4),
        ]),
    )
    text = C._format_snapshot_card_values(out)
    assert "\nProfitability (4/5): [trailing twelve months]  Gross Margin: 50.0%  Net Margin: " \
           "9.0% (latest full fiscal year figure, not trailing twelve months)" in text
    assert "Operating Margin: —  " in text and text.count("latest full fiscal year figure") == 1
    assert "\nValuation (3/5): [trailing twelve months]  P/E: 20.0  P/FCF: 31.0 (FY2026 " in text
    assert "\nGrowth (2/5, latest full fiscal year):  EPS Growth" in text
    assert "\nFinancial Health (unrated): [latest balance sheet unless a row says otherwise]" in text
    assert "Interest Coverage: 8.0x (trailing twelve months)" in text
    out.snap_health.metrics.pop()
    assert "nterest" not in C._format_snapshot_card_values(out).split("Financial Health")[1]


# ── Placeholder segments ──────────────────────────────────────────────


@pytest.mark.parametrize("name,placeholder", [
    ("Reportable Segment", True), ("  other   SEGMENTS ", True), ("All Other", True),
    ("Segment", True), ("Other", True), ("Unallocated", True),
    ("Other Products", False), ("Segment Solutions", False), ("iPhone", False),
    ("", False), (None, False), (42, False),
])
def test_placeholder_names(name, placeholder):
    assert C._is_placeholder_segment(name) is placeholder


def test_other_segments_is_still_a_raw_key():
    """`_segment_rows` rebuilds "Other" from the raw keys with the narrower test."""
    assert C._is_synthetic_segment("Other Segments") is False


def test_a_split_of_placeholders_is_no_split(caplog):
    def build(sources):
        return C._engine_inputs_from_sources(sources, "2025", 100.0, None, [], "ACME")

    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert build([("Reportable Segment", 90.0), ("Other", 10.0)]) == C._empty_engine_inputs()
    assert "segments are placeholders only (Reportable Segment, Other)" in caplog.text
    kept = build([("Reportable Segment", 60.0), ("Cloud", 40.0)])
    assert [s["name"] for s in kept["segments"]] == ["Reportable Segment", "Cloud"]
    assert C._top_named_segment(kept["segments"])["name"] == "Cloud"
    assert C._top_named_segment([{"name": "Segment"}, {"name": None}, {}]) in ({"name": None}, {})
    assert build([]) == C._empty_engine_inputs()


# ── The whole report ──────────────────────────────────────────────────


def test_the_report_still_validates():
    report = _assemble()
    assert "_unmeasured" in report["macro_data"]
    TickerReportResponse.model_validate(report)
