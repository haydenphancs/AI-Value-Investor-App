"""Regression tests for the 2026-08 whole-flow deep check of the five asset-detail screens.

Each test pins ONE defect that was live in production, named in its docstring. Grouped by
the failure mode rather than by file, because the same mode kept recurring across sibling
services — a fix applied to the stock screen and never propagated to its four siblings, or
to the second copy of a shared helper.

No network, no Supabase: pure helpers and `__init__`-bypassed instances.
"""

from __future__ import annotations

import asyncio
import json
import math
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.encoders import jsonable_encoder

from app.schemas.common import (
    normalize_fmp_list,
    normalize_fmp_response,
    sanitize_non_finite,
)


def _renders(payload) -> bool:
    """True iff the payload survives Starlette's `allow_nan=False` renderer."""
    json.dumps(jsonable_encoder(payload), allow_nan=False)
    return True


# ── 1. Untyped pass-through endpoints must not carry a non-finite ────────────
#
# GET /stocks/{ticker}, /quote, /fundamentals and /financials-full return RAW FMP dicts.
# FMP emits bare NaN / Infinity tokens, `json.loads` parses them, and a NaN is truthy so
# it survives `x or 0` and every `x <= 0` guard. It then reaches JSONResponse, which
# renders with allow_nan=False — a hard 500 raised INSIDE the renderer, i.e. after the
# endpoint's try/except has already returned. Every Pydantic-modelled sibling had been
# hardened with a per-service `_safe_float`; these had no schema policing them at all.

@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_normalize_fmp_response_strips_non_finite(bad):
    out = normalize_fmp_response({"marketCap": bad, "companyName": "X"})
    assert out["market_cap"] is None
    assert out["company_name"] == "X"
    assert _renders(out)


def test_sanitize_recurses_through_nested_dicts_and_lists():
    out = sanitize_non_finite(
        {"a": [1.0, float("nan"), {"b": float("inf")}], "c": {"d": [float("-inf")]}}
    )
    assert out == {"a": [1.0, None, {"b": None}], "c": {"d": [None]}}
    assert _renders(out)


def test_normalize_fmp_list_strips_non_finite_per_row():
    rows = normalize_fmp_list([{"grossProfit": float("nan")}, {"grossProfit": 5.0}])
    assert rows[0]["gross_profit"] is None
    assert rows[1]["gross_profit"] == 5.0
    assert _renders(rows)


def test_sanitize_leaves_ordinary_values_alone():
    """A guard that also mangles good data is not a guard."""
    payload = {"i": 3, "f": 1.5, "s": "x", "b": True, "n": None, "l": [1, 2]}
    assert sanitize_non_finite(payload) == payload


# ── 2. The iOS StockDetail contract ──────────────────────────────────────────
#
# Verified live against FMP /stable/profile for AAPL: it returns `change`,
# `changePercentage`, `lastDividend`, `averageVolume` and `range`, and sends
# `fullTimeEmployees` as the STRING "166000". The iOS decoder keys on the /api/v3
# spellings and declares `fullTimeEmployees: Int?` — and a Swift optional THROWS on a
# type mismatch rather than yielding nil, so one string field failed the whole
# `StockDetail` decode on every ticker.

def test_range_band_parses_the_52_week_string():
    from app.api.v1.endpoints.stocks import _parse_range_band

    assert _parse_range_band("223.78-344.57") == (223.78, 344.57)
    # inverted input is normalised rather than trusted
    assert _parse_range_band("344.57-223.78") == (223.78, 344.57)


@pytest.mark.parametrize("raw", [None, "", "abc", "1-2-3", "nan-5", "inf-2", 42, ["1-2"]])
def test_range_band_refuses_anything_unparseable(raw):
    """A missing band must leave the 52-week fields ABSENT, never invent a number."""
    from app.api.v1.endpoints.stocks import _parse_range_band

    assert _parse_range_band(raw) == (None, None)


# ── 3. Cache keys must include every parameter that shapes the response ──────
#
# `etf_detail_cache` was keyed on symbol ALONE while `chart_data` is built from
# range+interval, so the first range fetched won and every later range pill silently
# returned it — for 5 minutes in-process and 24 hours from Supabase, for every user.
# The index cache key had `chart_range` but not `interval`, with the same effect on the
# interval picker.

def test_etf_cache_key_separates_every_chart_shape():
    from app.services.etf_service import ETFService

    k = ETFService._cache_key
    assert k("SPY", "3M", None) != k("SPY", "1Y", None)
    assert k("SPY", "1D", "5min") != k("SPY", "1D", "1hour")
    assert k("SPY", "3M", None) != k("QQQ", "3M", None)
    # and is stable / case-insensitive on the symbol
    assert k("spy", "3M", "daily") == k("SPY", "3M", "daily")


def test_index_cache_key_separates_every_chart_shape():
    from app.services.index_service import IndexService

    k = IndexService._cache_key
    assert k("^GSPC", "1D", "5min") != k("^GSPC", "1D", "1hour")
    assert k("^GSPC", "3M", None) != k("^GSPC", "1Y", None)


def test_commodity_detail_dedups_and_caches_per_chart_shape():
    """Commodity had NO caching of any kind: every open ran the full FMP fan-out, and N
    concurrent viewers of gold ran N of them. The key must carry the chart shape for the
    same reason the ETF one must."""
    from app.services import commodity_service as M

    M._cache.clear()
    M._inflight.clear()
    svc = M.CommodityService.__new__(M.CommodityService)
    builds = []

    async def fake_build(symbol, chart_range="3M", interval=None):
        builds.append((symbol, chart_range, interval))
        await asyncio.sleep(0.01)
        return f"{symbol}|{chart_range}|{interval}"

    svc._build_commodity_detail = fake_build

    async def scenario():
        # two concurrent callers, same shape -> ONE build (in-flight dedup)
        a, b = await asyncio.gather(
            svc.get_commodity_detail("GC", "3M", None),
            svc.get_commodity_detail("GC", "3M", None),
        )
        assert a == b
        # a repeat is served from the memory tier -> still one build
        await svc.get_commodity_detail("GC", "3M", None)
        # a DIFFERENT range must not be served the cached one
        other = await svc.get_commodity_detail("GC", "1Y", None)
        return other

    other = asyncio.run(scenario())
    assert builds == [("GC", "3M", None), ("GC", "1Y", None)], builds
    assert other.endswith("|1Y|None")


def test_commodity_inflight_leader_failure_does_not_strand_joiners():
    """`except Exception` does not catch CancelledError, and an unresolved future hangs
    every joiner for the life of the process."""
    from app.services import commodity_service as M

    M._cache.clear()
    M._inflight.clear()
    svc = M.CommodityService.__new__(M.CommodityService)

    async def boom(symbol, chart_range="3M", interval=None):
        await asyncio.sleep(0.01)
        raise RuntimeError("upstream down")

    svc._build_commodity_detail = boom

    async def scenario():
        results = await asyncio.gather(
            svc.get_commodity_detail("CL", "3M", None),
            svc.get_commodity_detail("CL", "3M", None),
            return_exceptions=True,
        )
        return results

    results = asyncio.run(scenario())
    assert all(isinstance(r, Exception) for r in results), results
    # and the map is clean, so the next caller is not blocked by a dead entry
    assert not M._inflight


# ── 4. FMP /stable key renames ───────────────────────────────────────────────

def test_index_reads_the_stable_change_percentage_spelling():
    """`changesPercentage` (plural) is the dead /api/v3 spelling. index_service read ONLY
    that, so `price_change_percent` was 0.0 on every index response — the S&P 500 badge
    read "+0.00%" all day. Every sibling reads the singular first."""
    src = (
        __import__("pathlib").Path(__file__).resolve().parents[1]
        / "app/services/index_service.py"
    ).read_text()
    # strip comments so prose about the old key cannot satisfy the assertion
    code = "\n".join(
        line for line in src.splitlines() if not line.strip().startswith("#")
    )
    singular = code.index('quote.get("changePercentage")')
    plural = code.index('quote.get("changesPercentage")')
    assert singular < plural, "the /stable singular spelling must be read FIRST"


# ── 5. Null dates: `.get("date", "")` is None for a present-but-null key ─────

def test_sector_benchmark_extract_year_survives_a_null_date():
    """`len(None)` is a TypeError, and most callers are not inside a try — so one null
    date aborted a whole sector's benchmark recompute, which is what makes
    "vs Industry Avg" quietly disappear from the detail screens."""
    from app.services.sector_benchmark_service import _extract_year

    assert _extract_year({"date": None}) == ""
    assert _extract_year({}) == ""
    assert _extract_year({"date": 20260331}) == ""
    assert _extract_year({"date": "2026-03-31"}) == "2026"
    assert _extract_year({"calendarYear": 2025, "date": None}) == "2025"


def test_holders_price_extractors_survive_null_dates_and_junk_rows():
    """`rec.get("date", "")[:10]` -> `None[:10]` TypeError, in two extractors that are
    not inside a try — a 502 for the whole Holders tab."""
    from app.services.holders_service import HoldersService

    rows = [
        {"date": None, "close": 10.0},          # present-but-null date
        {"close": 11.0},                        # missing date
        "not-a-dict",                           # FMP error payload element
        {"date": "2026-03-31", "close": 12.5},  # the only usable row
    ]
    monthly = HoldersService._extract_monthly_prices(rows)
    daily = HoldersService._extract_daily_prices(rows)
    assert monthly == {"03/2026": 12.5}
    assert [p.date for p in daily] == ["2026-03-31"]


def test_sector_aggregates_survives_a_null_date():
    """`row.get("date", "")[:4]` -> `None[:4]`, swallowed by the outer `except Exception`
    so the ticker silently vanished from the sector aggregate."""
    src = (
        __import__("pathlib").Path(__file__).resolve().parents[1]
        / "app/services/sector_aggregates_service.py"
    ).read_text()
    code = "\n".join(
        line for line in src.splitlines() if not line.strip().startswith("#")
    )
    assert 'row.get("date", "")[:4]' not in code
    assert '(row.get("date") or "")[:4]' in code


# ── 6. Non-finite reaching a REQUIRED response float ─────────────────────────

def test_crypto_related_builder_omits_a_row_it_cannot_price():
    """`x or 0` does not guard a NaN (it is truthy), so it reached the REQUIRED
    RelatedCryptoResponse floats and 500'd the whole crypto detail screen.

    ⚠️ The contract CHANGED with the CoinGecko move, and it got stricter. This used to
    assert the row survived with `price == 0` — the NaN was neutralised but the row still
    rendered, so when FMP began refusing crypto pairs all six related coins shipped
    "$0.00 +0.00%": six confident, wrong prices. `RelatedCryptoDTO.price` is a
    non-Optional Double on iOS, so a null is not available and OMITTING the row is the
    only honest signal. The strip already renders a shorter list correctly."""
    from app.services.crypto_service import CryptoService

    svc = CryptoService.__new__(CryptoService)
    out = svc._build_related_cryptos(
        [{"symbol": "ETHUSD", "price": float("nan"), "changePercentage": float("inf")}],
        ["ETH"],
    )
    assert out == [], "an unpriceable related coin must be omitted, not zeroed"

    # ...and a priced row still comes through, so the omission is not a blanket drop.
    ok = svc._build_related_cryptos(
        [{"symbol": "ETHUSD", "price": 2500.0, "changePercentage": 1.5}], ["ETH"],
    )
    assert len(ok) == 1 and ok[0].price == 2500.0
    assert _renders(ok)


@pytest.mark.parametrize("bad_price", [None, 0, -1.0, float("nan"), float("inf")])
def test_no_related_row_ever_renders_a_zero_price(bad_price):
    from app.services.crypto_service import CryptoService

    svc = CryptoService.__new__(CryptoService)
    out = svc._build_related_cryptos(
        [{"symbol": "ETHUSD", "price": bad_price, "changePercentage": 1.0}], ["ETH"],
    )
    assert all(r.price > 0 for r in out)


def test_crypto_related_builder_prefers_the_stable_spelling():
    from app.services.crypto_service import CryptoService

    svc = CryptoService.__new__(CryptoService)
    out = svc._build_related_cryptos(
        [{"symbol": "ETHUSD", "price": 2.0,
          "changePercentage": 1.5, "changesPercentage": 99.0}],
        ["ETH"],
    )
    assert out[0].change_percent == 1.5


# ── 7. The second writer of ticker_news_cache ────────────────────────────────
#
# Two whole-batch aborts, both swallowed by `except Exception: logger.warning(...)`, so
# the shared cache silently lost every row from that fetch.

def test_news_timestamp_validator_rejects_only_batch_aborting_shapes():
    from app.services.sentiment_service import _looks_like_timestamp

    assert _looks_like_timestamp("2026-01-15 09:30:00")
    assert _looks_like_timestamp("2026-01-15T09:30:00Z")
    for bad in ("", "   ", None, 123, "bogus", ["2026"]):
        assert not _looks_like_timestamp(bad), bad


def test_sentiment_persist_dedups_urls_and_drops_unusable_dates():
    """FMP returns the same URL twice in one batch; `on_conflict="ticker,external_id"`
    then raises Postgres 21000 ("cannot affect row a second time") and aborts the ENTIRE
    upsert. An empty publishedDate raises 22007 on the timestamptz column, same effect."""
    from app.services.sentiment_service import SentimentService

    svc = SentimentService.__new__(SentimentService)
    captured = {}

    class _Table:
        def upsert(self, rows, on_conflict=None):
            captured["rows"] = rows
            captured["on_conflict"] = on_conflict
            return self

        def execute(self):
            return None

    class _SB:
        def table(self, _name):
            return _Table()

    svc.supabase = _SB()
    svc._persist_articles(
        "AAPL",
        [
            {"url": "u1", "title": "a", "publishedDate": "2026-01-15 09:30:00"},
            {"url": "u1", "title": "a duplicate of the same article"},   # dup key
            {"url": "u2", "title": "b", "publishedDate": ""},            # bad date
            {"url": "", "title": "no url"},                              # skipped
        ],
    )
    rows = captured["rows"]
    ids = [r["external_id"] for r in rows]
    assert ids == ["u1", "u2"], ids
    assert len(set(ids)) == len(ids), "duplicate conflict keys abort the whole upsert"
    assert rows[1]["published_at"] is None, "an empty date must be NULL, not ''"


# ── 8. Insider sentiment: one verdict unit across three screens ──────────────
#
# The Holders badge judged on SHARES while TickerReportView's `_build_insider_sections`
# judged on DOLLARS, so the two screens could state opposite conclusions for one ticker.
# Product decision: the VERDICT (badge value, sign, colour, `is_positive`, and the
# Overview ownership rating) is dollar-denominated; the chart BARS stay share-denominated
# because Form 4 reports exact share counts and a price-less row would vanish from a
# dollar chart.

def _flow(buy_m: float, sell_m: float):
    from app.schemas.holders import SmartMoneyFlowDataPointSchema

    return [SmartMoneyFlowDataPointSchema(
        month="01/2026", buy_volume=buy_m, sell_volume=sell_m, has_activity=True
    )]


def test_insider_verdict_follows_dollars_while_bars_stay_shares():
    """The canonical contradiction: buy 1M shares at $1, sell 100K at $50. Shares say
    net BUY (+0.9M); dollars say net SELL (-$4M). The bars must keep the share figure
    and the verdict must be bearish."""
    from app.services.holders_service import HoldersService

    summary = HoldersService._build_summary(
        _flow(1.0, 0.1), usd_buy_millions=1.0, usd_sell_millions=5.0
    )
    assert summary.total_net_flow == 0.9, "bars stay share-denominated"
    assert summary.net_flow_usd_millions == -4.0
    assert summary.is_positive is False, "the verdict follows the dollars"


def test_share_and_dollar_verdicts_agree_when_they_should():
    from app.services.holders_service import HoldersService

    s = HoldersService._build_summary(
        _flow(2.0, 0.5), usd_buy_millions=30.0, usd_sell_millions=4.0
    )
    assert s.total_net_flow == 1.5 and s.net_flow_usd_millions == 26.0
    assert s.is_positive is True


def test_summary_without_dollar_totals_keeps_the_share_verdict():
    """Institutions and Congress send no dollar totals; they must be unaffected."""
    from app.services.holders_service import HoldersService

    s = HoldersService._build_summary(_flow(0.2, 1.2))
    assert s.net_flow_usd_millions is None
    assert s.total_net_flow == -1.0 and s.is_positive is False


def test_a_flat_series_is_neutral_not_bullish():
    """`is_positive` is `>= 0`, so an exactly-flat series used to paint bullish green."""
    from app.services.holders_service import HoldersService

    s = HoldersService._build_summary(
        _flow(1.0, 1.0), usd_buy_millions=3.0, usd_sell_millions=3.0
    )
    assert s.net_flow_usd_millions == 0.0
    assert s.is_positive is True  # >= 0 by contract; iOS renders 0 as its own state


def test_overview_insider_rating_scores_on_the_same_unit_as_its_direction():
    """The 40%-weight factor took its DIRECTION from `is_positive` (now dollar-derived)
    and its MAGNITUDE from a share count. Mixing units scores a company by one unit's
    direction and another's size."""
    from app.services.ownership_snapshot_service import OwnershipSnapshotService

    svc = OwnershipSnapshotService.__new__(OwnershipSnapshotService)
    heavy_sell = svc._compute_rating(
        5.0, 60.0, 0.9, False, 1.0, True, insider_usd_millions=-40.0
    )
    modest_buy = svc._compute_rating(
        5.0, 60.0, 0.9, True, 1.0, True, insider_usd_millions=5.0
    )
    assert heavy_sell < modest_buy, (heavy_sell, modest_buy)


def test_overview_insider_row_prints_the_unit_it_judged_on():
    from app.services.ownership_snapshot_service import _fmt_usd_flow, _fmt_share_flow

    assert _fmt_usd_flow(-4.0, False) == "Net Sell $4.00M"
    assert _fmt_usd_flow(0.0, True) == "Neutral"
    assert _fmt_usd_flow(float("nan"), True) == "—"
    assert _fmt_usd_flow(0.008, True) == "Net Buy $8K"
    # the share formatter is untouched — it still serves the Institutions row
    assert "shares" in _fmt_share_flow(2.5, True)


# ── 9. RETIRED: the 24-hour-old price on a cache hit ─────────────────────────
#
# `etf_detail_cache` / `index_detail_cache` rows carried the REQUIRED price fields and
# lived for 24h, and both cache-hit paths returned them verbatim; the index screen has no
# live-price WebSocket to correct it afterwards. `_refresh_volatile` re-quoted the volatile
# fields on every hit — first four of them, then (after the stale-key-statistics fix) the
# quote-derived key statistics too.
#
# Both it and the whole-payload Supabase rows are GONE. The per-section decomposition
# persists only sections that cannot contain a price, so a Tier-2 hit renders a quote
# fetched seconds ago and there is nothing to re-quote. The tests that lived here are
# superseded by a STRONGER invariant that would have caught the stale-key-statistics bug
# before it shipped, rather than asserting the patch for it:
#
#     test_etf_tier2_never_persists_a_price     (section 24)
#     test_index_tier2_never_persists_a_price   (section 25)
#
# Those drive a full 7-range build and assert that NO persisted payload contains a
# live-quote field. Do not restore a re-quote helper without first deleting them.


def test_etf_market_status_follows_the_real_new_york_clock():
    """A hardcoded UTC-5 put every session boundary an hour late from March to November
    — about eight months a year — and stamped "EST" in August."""
    from app.services.etf_service import _get_market_status

    st = _get_market_status()
    if st.status == "closed":
        assert st.timezone in ("EST", "EDT")
        assert st.date and ("-04:00" in st.date or "-05:00" in st.date)
        # the label and the offset must agree with each other
        assert (st.timezone == "EDT") == ("-04:00" in st.date)


# ── 10. A stock split is not a purchase ──────────────────────────────────────
#
# FMP's 13F deltas (`changeInSharesNumber`, `numberOf13FsharesChange`) are a raw
# `current - last`, and `last` is the PRE-split count. `_compute_quarter_flow` (the
# quarterly chart) already restated across a split and suppressed an implausible
# magnitude; Recent Activities did neither, so on the same tab the chart drew no bar
# while the card announced tens of billions of buying.

_KLAC_BLACKROCK = {
    "investorName": "BLACKROCK INC",
    "sharesNumber": 126_198_653,          # post 10:1
    "lastSharesNumber": 12_596_207,       # pre-split
    "changeInSharesNumber": 113_602_446,  # raw, i.e. mostly the multiplication
    "changeInSharesNumberPercentage": 901.8782,
    "marketValue": 38_075_395_547,
    "filingDate": "2026-08-14",
}


def test_a_split_quarter_is_not_reported_as_a_34_billion_dollar_purchase():
    """KLAC did 10:1 on 2026-06-12, inside the quarter `latest_filed_13f_quarter()`
    selects. Live analytics for that quarter made BlackRock's row read
    `+$34,275.0M / +901.88%`; the true move was +236,583 shares (~+$71M)."""
    from app.services.holders_service import HoldersService

    svc = HoldersService.__new__(HoldersService)

    # 1. Told the ratio — which is what the production path now passes — the row is
    #    restated onto the post-split basis and reads correctly.
    restated = svc._build_institutional_activities([_KLAC_BLACKROCK], split_ratio=10.0)[0]
    assert restated.change_in_millions == pytest.approx(71.4, abs=1.0)
    assert restated.change_percent == pytest.approx(0.19, abs=0.05)

    # 2. No ratio, but the window carries an adjustment the classifier could not NAME
    #    (a spin-off, or a reverse split outside its range) — suppress rather than render.
    assert svc._build_institutional_activities(
        [_KLAC_BLACKROCK], split_ratio=1.0, unclassified_action=True
    ) == [], "an unnameable corporate action must suppress, not render a $34B row"

    # 3. ⚠️ No ratio and NO corporate action — the row RENDERS.
    #    This arm used to assert the opposite, and that was a 10.1% regression: measured
    #    over 1,000 real 13F rows, suppressing on magnitude alone drops Citadel +212% in
    #    XOM, UBS -62% and Barclays -34% in KO. A 90% move with no corporate action is an
    #    ordinary conviction trade and is exactly what this section exists to show.
    ungated = svc._build_institutional_activities(
        [_KLAC_BLACKROCK], split_ratio=1.0, unclassified_action=False
    )
    assert len(ungated) == 1, (
        "a large move with no corporate action must not be suppressed — the magnitude "
        "threshold is calibrated for an AGGREGATE across holders, not for one position"
    )


def test_the_derived_split_ratio_actually_reaches_the_renderer():
    """🔴 It did not. `inst_split_ratio` was computed and then DISCARDED.

    `holders_service` resolves the quarter's split ratio, and the production call to
    `_build_recent_activities` simply did not pass it — so the parameter fell back to its
    `split_ratio: float = 1.0` default and every Recent Activities row was built unrestated.
    KLAC's 10:1 therefore still rendered BlackRock at +$34,275.0M / +901.88% in production,
    for months, while `test_a_split_quarter_is_not_reported_as_a_34_billion_dollar_purchase`
    stayed green — because that test calls `_build_institutional_activities` DIRECTLY with a
    ratio and never exercised the wiring in between.

    That is the whole lesson: a unit test on the leaf proves nothing about the path to it.
    Comment-stripped and bounded to the call itself.
    """
    import re
    from pathlib import Path as _P

    src = (_P(__file__).resolve().parents[1] / "app/services/holders_service.py").read_text()
    code = "\n".join(
        "" if l.strip().startswith("#") else re.sub(r"\s#.*$", "", l)
        for l in src.splitlines()
    )
    start = code.index("recent = self._build_recent_activities(")
    call = code[start: code.index(")", code.index("house_trades", start))]

    assert "split_ratio=" in call, (
        "the production Recent Activities call does not pass a split ratio, so every row "
        "is built unrestated and a split reads as a purchase"
    )
    assert "inst_split_ratio" in call, (
        "a split ratio is passed but not the one resolved for this quarter"
    )
    assert "unclassified_action=" in call, (
        "the magnitude backstop is left ungated, which drops ~10% of real holder rows"
    )


def test_no_split_leaves_the_reported_numbers_untouched():
    """The restatement must be inert in the ordinary case, or it becomes its own bug."""
    from app.services.holders_service import HoldersService

    svc = HoldersService.__new__(HoldersService)
    ordinary = {
        "investorName": "VANGUARD GROUP INC",
        "sharesNumber": 10_500_000,
        "lastSharesNumber": 10_000_000,
        "changeInSharesNumber": 500_000,
        "changeInSharesNumberPercentage": 5.0,
        "marketValue": 1_050_000_000,
        "filingDate": "2026-08-14",
    }
    row = svc._build_institutional_activities([ordinary], split_ratio=1.0)[0]
    assert row.change_percent == pytest.approx(5.0, abs=0.01)
    assert row.change_in_millions == pytest.approx(50.0, abs=0.5)


def test_an_implausible_aggregate_delta_is_suppressed_not_rendered():
    """`|change| >= half the total position` is a restatement artefact, not a quarter's
    trading. The chart already suppressed it; the flow summary rendered it as
    '+$343.1B in'."""
    from app.services.holders_service import HoldersService
    from app.schemas.holders import DailyPricePointSchema

    svc = HoldersService.__new__(HoldersService)
    agg = {
        "numberOf13Fshares": 1_201_868_820,
        "lastNumberOf13Fshares": 115_612_040,
        "numberOf13FsharesChange": 1_086_256_780,
        "newPositions": 50, "increasedPositions": 500,
        "closedPositions": 20, "reducedPositions": 300,
    }
    prices = [DailyPricePointSchema(date="2026-06-30", price=301.71)]
    out = svc._build_institutional_flow_summary(
        [], aggregate_data=agg, daily_prices=prices, split_ratio=1.0
    )
    # with no per-holder activities to fall back on, the honest answer is zero flow —
    # never the $343B the raw delta implies
    assert out.in_flow_in_billions < 1.0 and out.out_flow_in_billions < 1.0


# ── 11. Round-2 confirmations ────────────────────────────────────────────────


def test_sentiment_is_crypto_is_a_parameter_not_singleton_state():
    """`get_sentiment_service()` returns a PROCESS-WIDE singleton, and the per-request
    crypto flag was stored on it. There are real awaits between the write and the read
    (`_get_articles` does `await asyncio.to_thread(self._load_from_db, …)`), so a
    concurrent request flipped it: an AAPL request that read the flipped True called
    `/news/crypto?symbols=AAPL`, which returns ZERO articles — and the news-less
    sentiment was then pinned in the 15-minute cache for every viewer of that ticker."""
    import inspect

    from app.services.sentiment_service import SentimentService

    for fn in (SentimentService._get_articles, SentimentService._fetch_news):
        assert "is_crypto" in inspect.signature(fn).parameters, fn.__name__

    src = (
        __import__("pathlib").Path(__file__).resolve().parents[1]
        / "app/services/sentiment_service.py"
    ).read_text()
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "_is_crypto" not in code, "request state is back on the singleton"


def test_a_partial_ttm_is_omitted_rather_than_published_as_twelve_months():
    from app.services.health_check_service import _sum_ttm_income, _compute_z_score

    two = [
        {"date": "2026-06-30", "operatingIncome": 56_689_000, "revenue": 1_490_286_000,
         "interestExpense": 0, "netIncome": 1, "ebitda": 1},
        {"date": "2026-03-31", "operatingIncome": 222_510_000, "revenue": 1_457_576_000,
         "interestExpense": 0, "netIncome": 1, "ebitda": 1},
    ]
    assert _sum_ttm_income(two) == {}
    four = two + [dict(two[0], date="2025-12-31"), dict(two[1], date="2025-09-30")]
    assert _sum_ttm_income(four)  # a full year does produce totals

    bs = {"totalAssets": 7_429_258_000, "totalLiabilities": 6_639_995_000,
          "totalCurrentAssets": 1, "totalCurrentLiabilities": 1, "retainedEarnings": 1}
    assert _compute_z_score(bs, _sum_ttm_income(two), 1e9) is None


def test_zero_shares_is_unknown_not_a_measurement():
    """FMP returns `weightedAverageShsOut: 0` on real rows (verified live on CD). Treated
    as a measurement it produced a flat -100% share-count change — a spectacular fake
    buyback — and plunged the shares line to the axis."""
    from app.schemas.signal_of_confidence import SignalOfConfidenceDataPointSchema

    import inspect
    from app.services import signal_of_confidence_service as M

    src = inspect.getsource(M)
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "shares_raw is not None and shares_raw > 0" in code
    field = SignalOfConfidenceDataPointSchema.model_fields["shares_outstanding"]
    assert field.default is None, "0.0 is not a share count any listed company has"


def test_sub_cent_prices_survive_the_technical_detail_rounding():
    """SHIB trades near $0.00000495. Every level was `round(x, 2)`, so the pivots,
    fibonacci levels, support/resistance bands and current price all serialised as 0.0 —
    a full sheet of actionable price levels, all zero."""
    from app.services.technical_analysis_service import _round_price

    assert _round_price(0.00000495) == pytest.approx(0.00000495, rel=1e-6)
    assert _round_price(0.0001234) == pytest.approx(0.000123, rel=1e-3)
    assert _round_price(212.5) == 212.5          # equities keep 2dp
    assert _round_price(1.239) == 1.24
    for bad in (None, float("nan"), float("inf"), "x"):
        assert _round_price(bad) == 0.0


def test_a_chat_launched_from_the_etf_screen_is_not_treated_as_a_stock():
    """`detect_asset_class` has no ETF branch, so every ETF chat classified as STOCK and
    attached equity-fundamental snapshot ratings — profit margins and a moat verdict —
    computed as though the fund were an operating company."""
    from app.services.chat_service import ChatService

    assert ChatService._detect_asset_type("SPY") == "STOCK"          # symbol alone
    assert ChatService._detect_asset_type("SPY", "ETF") == "ETF"     # screen wins
    assert ChatService._detect_asset_type("AAPL", "STOCK") == "STOCK"
    assert ChatService._detect_asset_type("BTCUSD") == "CRYPTO"
    # an unknown declaration must not override the heuristic
    assert ChatService._detect_asset_type("AAPL", "NORMAL") == "STOCK"


def test_no_analyst_coverage_is_stated_not_rendered_as_a_hold():
    """FMP returns `[]` for both /grades and /price-target-consensus on real listings
    (AACT). The zero-defaults rendered as a confident HOLD at a $0.00 target."""
    from app.schemas.analyst import AnalystAnalysisResponse

    assert AnalystAnalysisResponse.model_fields["has_coverage"].default is True
    src = (
        __import__("pathlib").Path(__file__).resolve().parents[1]
        / "app/services/analyst_service.py"
    ).read_text()
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "has_coverage = bool(total_analysts > 0 or target_consensus_price > 0)" in code
    # and the distribution is windowed rather than counting a decade of dead coverage
    assert "dist_cutoff" in code and "timedelta(days=730)" in code


def test_an_unlicensed_analyst_source_hides_the_card_instead_of_denying_coverage():
    """"No analyst covers Apple" is a FALSE claim, and the app was making it on every ticker.

    `grades` and `price-target-consensus` are outside the signed FMP licence, so `fmp.py`
    raises `FMPNotEntitledException` before the request. Both were swallowed by
    `asyncio.gather(return_exceptions=True)` to `[]`/`{}`, and `has_coverage` is derived from
    emptiness — so EVERY ticker came back `has_coverage=False` and the iOS card rendered
    "no analyst covers this". An honest empty state is right when FMP HAS no data; it is
    misinformation when we stopped paying for it.

    The two states must stay distinct: `section_available` = we cannot ask,
    `has_coverage` = we asked and nobody covers it.
    """
    from app.integrations.fmp_entitlements import entitlement_error
    from app.schemas.analyst import AnalystAnalysisResponse

    # Additive + defaulted, so an older iOS build is unaffected.
    assert AnalystAnalysisResponse.model_fields["section_available"].default is True

    # The premise: both paths really are unlicensed today.
    assert entitlement_error("grades") is not None
    assert entitlement_error("price-target-consensus") is not None

    from app.services._analyst_common import analyst_section_available

    # Derived from the manifest, NOT hardcoded — so the card returns by itself if the package
    # is ever repurchased, instead of staying dark until someone remembers. Asserted through
    # the helper's BEHAVIOUR rather than by grepping for `entitlement_error(...)`, because the
    # derivation now lives in `_analyst_common` where the chat tool and the report collector can
    # share it, and a string match in one file would have to be rewritten every time it moves.
    assert analyst_section_available() is False, (
        "the helper does not reflect the manifest — every consumer keys off this one call"
    )

    src = (
        __import__("pathlib").Path(__file__).resolve().parents[1]
        / "app/services/analyst_service.py"
    ).read_text()
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))

    assert "section_available = analyst_section_available()" in code, (
        "analyst_service derives the flag itself again — a second copy of the entitlement "
        "check is exactly how the chat tool and the report drifted from the card"
    )
    assert "section_available=section_available" in code, (
        "the flag is computed but never returned — the response would still say has_coverage"
    )
    # And the two guaranteed-to-fail calls are not made.
    assert "if section_available:" in code, (
        "the blocked FMP calls are still issued unconditionally: two exceptions per ticker"
    )


def test_ios_hides_the_analyst_section_before_it_checks_coverage():
    """Order matters: an unlicensed source always LOOKS like zero coverage.

    If `hasCoverage` is tested first, the no-coverage card wins and the user is told nobody
    covers Apple — the exact bug. Brace-bounded to the view's `body` and comment-stripped,
    because the prose around both branches names both symbols (testing.md §3).
    """
    import re

    view = (
        __import__("pathlib").Path(__file__).resolve().parents[2]
        / "frontend/ios/ios/Views/Organisms/TickerAnalysisContent.swift"
    ).read_text()
    code = "\n".join(
        "" if l.strip().startswith("//") else re.sub(r"\s//.*$", "", l)
        for l in view.splitlines()
    )
    start = code.index("var body: some View")
    depth, body = 0, None
    for i in range(code.index("{", start), len(code)):
        if code[i] == "{":
            depth += 1
        elif code[i] == "}":
            depth -= 1
            if depth == 0:
                body = code[code.index("{", start):i + 1]
                break
    assert body, "could not bound TickerAnalysisContent.body"

    avail = body.find("!ratingsData.sectionAvailable")
    cover = body.find("!ratingsData.hasCoverage")
    meter = body.find("ValuationMeterSection(")
    assert avail != -1, "the view no longer hides the section for an unlicensed source"
    assert cover != -1, "the genuine no-coverage state was removed — it is still correct when FMP has no data"

    # The Valuation Meter (multiples vs sector + FMP's DCF, both entitled) holds the slot
    # the Street Estimates card had until 2026-09-17; that card is now gone from every tab
    # (see test_analyst_estimates.py). It must render FIRST: the two
    # branches below are about the unlicensed ratings pair, and falling into either of
    # them would hide a valuation we actually have.
    assert meter != -1, "the Valuation Meter is gone from the Analysis tab"
    assert meter < avail, (
        "sectionAvailable is checked before the Valuation Meter, so an unlicensed RATINGS "
        "source hides the licensed valuation card with it"
    )
    # And the meter must never be wired to `sectionAvailable`: that flag guards the
    # zero-default consensus/target, and reusing it would re-render a HOLD at $0.00.
    meter_branch = body[meter - 200:avail]
    assert "sectionAvailable" not in meter_branch, (
        "the Valuation Meter branch reads sectionAvailable — that flag belongs to the "
        "ratings half"
    )
    assert "ratingsData.estimatesAvailable" not in body, (
        "Street Estimates is back on the Analysis tab — the card was removed on 2026-09-17"
    )
    assert avail < cover, (
        "hasCoverage is checked BEFORE sectionAvailable, so an unlicensed source falls into "
        "the no-coverage card and tells the user nobody covers Apple"
    )


def test_a_degraded_fundamentals_bundle_is_not_pinned_for_24h():
    """The poison gate checked ONLY the profile, while the heaviest slice —
    `get_historical_prices(…, "1900-01-01", …)` — is the one FMP 429s first. A good
    profile plus no history was cached for a day, silently emptying the Overview tab's
    performance periods and benchmark comparison."""
    import inspect
    from app.services import stock_overview_service as M

    code = "\n".join(
        l for l in inspect.getsource(M).splitlines() if not l.strip().startswith("#")
    )
    assert '"stock_historical": bool(data.get("stock_historical"))' in code
    # key_metrics stays essential; the only waiver (2026-10-01) is a fund whose profile in
    # THIS bundle says fund AND whose key-metrics leg answered a raw list.
    assert 'key_metrics_ok = bool(data.get("key_metrics"))' in code
    assert '"key_metrics": key_metrics_ok or fund_waived,' in code
    assert 'and "key_metrics" in answered_lists' in code
    assert 'and profile_is_fund(data.get("profile"))' in code


def test_the_stream_meta_frame_carries_the_normalized_user_message():
    """iOS reconciles a failed stream by matching its RAW typed string against history,
    but the server persists `normalize_text(raw)` (NFKC + invisible/bidi/control
    stripping). Anything normalisation touched — a smart quote from the iOS keyboard, an
    emoji variation selector, a full-width character — never matched, so the reconcile
    concluded the turn had not persisted and RE-SENT it: a duplicated Q+A in history and
    a second credit charged for one message."""
    from app.services.chat_security import normalize_text

    src = (
        __import__("pathlib").Path(__file__).resolve().parents[1]
        / "app/api/v1/endpoints/chat.py"
    ).read_text()
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert '"user_message": user_message,' in code, (
        "the meta frame must carry the server's own normalized copy"
    )

    # and normalisation really does change text an iOS keyboard produces
    smart = "What’s the outlook？"          # curly apostrophe + full-width ?
    assert normalize_text(smart) != smart, (
        "if this ever stops being true the reconcile mismatch cannot occur"
    )


def test_sub_penny_closes_survive_the_crypto_chart_rounding():
    """The DEFAULT crypto chart path (`range=3M` → daily → `_extract_chart_data`) emitted
    `round(close, 2)`, so SHIB/PEPE/BONK drew a flat line on the axis."""
    from app.services.crypto_service import _round_close

    assert _round_close(0.00000495) == pytest.approx(0.00000495, rel=1e-6)
    assert _round_close(0.0001234) == pytest.approx(0.000123, rel=1e-3)
    assert _round_close(212.567) == 212.57


def test_a_zero_price_is_omitted_from_the_chat_grounding_not_asserted():
    """`_price(0.0)` returned the TRUTHY string "0.00", and the caller's `if px and …`
    then wrote "Price $0.00" into the grounding lead — telling Cay AI the asset is
    worthless. The degraded gates elsewhere all treat `price <= 0` as absent."""
    from app.services.chat_context_resolver import _price

    assert _price(0.0) is None
    assert _price(-5.0) is None
    assert _price(float("nan")) is None
    assert _price(212.5) == "212.50"
    assert _price(0.00000495) == "0.00000495"   # meme coins keep significant figures


def test_a_price_free_holders_build_is_treated_as_degraded():
    """Every dollar figure on the Holders tab derives from these closes, but the fetch
    was not marked `critical`, so a build with NO price data at all was pinned in the 24h
    cache. Its five neighbours were already critical."""
    import inspect
    from app.services import holders_service as M

    code = "\n".join(
        l for l in inspect.getsource(M).splitlines() if not l.strip().startswith("#")
    )
    assert 'historical_prices, "Historical prices", [], critical=True' in code


# ── 15. An index is not its own benchmark ────────────────────────────
#
# `avg_annual_return` and `sp_benchmark` both read the SAME per-index constant, so
# the Nasdaq screen rendered "S&P 500 Benchmark 12.2%" — the Nasdaq's own long-run
# return wearing the S&P's label (the real S&P constant is 10.5). It also disabled
# the Outperforming/Underperforming badge on EVERY index, because the UI's
# `abs(avg - benchmark) > threshold` test can never be true when both sides are the
# same number. `_build_performance_periods` had already made the opposite (correct)
# call for `vs_market_percent` on the same screen.

def test_index_does_not_benchmark_itself():
    import inspect
    from app.services import index_service

    src = inspect.getsource(index_service.IndexService._build_response) \
        if hasattr(index_service.IndexService, "_build_response") else \
        inspect.getsource(index_service)
    # The two-fields-one-constant construction must be gone.
    assert 'sp_benchmark=profile_meta.get("avg_annual_return"' not in src, (
        "index benchmark_summary is echoing the index's own return as the S&P's"
    )


def test_the_constant_that_could_be_echoed_no_longer_exists():
    """Stronger successor to the anti-vacuity control that used to sit here.

    That control proved the per-index `avg_annual_return` constants genuinely DIFFERED,
    so echoing one under the S&P's label was a real bug rather than a harmless no-op.
    The field has since been deleted outright — it was defined on all three profiles and
    read by nothing — so the bug is now unreachable by construction, which is a better
    guarantee than "the constants differ". Assert the absence instead, or a future
    re-add would silently restore the footgun with no test standing against it."""
    from app.services.index_service import _INDEX_PROFILES

    assert _INDEX_PROFILES, "anti-vacuity: the profile table itself went missing"
    offenders = [s for s, p in _INDEX_PROFILES.items() if "avg_annual_return" in p]
    assert not offenders, (
        f"`avg_annual_return` is back on {offenders} — it is the constant that used to "
        "be rendered as the S&P benchmark on every index screen"
    )
    # And the benchmark row is still deliberately absent rather than self-referential.
    import inspect
    from app.services import index_service

    src = "\n".join(
        l for l in inspect.getsource(index_service).splitlines()
        if not l.strip().startswith("#")
    )
    assert 'sp_benchmark=profile_meta.get("avg_annual_return"' not in src


# ── 16. Market status knows the market calendar ──────────────────────
#
# Three services derived the session from weekday + hour only, so all three reported
# "open" at 11:00 ET on Thanksgiving and kept reporting "open" until 16:00 on the
# half-days that shut at 13:00. `app/utils/market_hours` already knew both facts and
# `home_dashboard_service` already delegated to it.

_ET = ZoneInfo("America/New_York")


@pytest.mark.parametrize("service_name", ["stock_overview_service", "etf_service", "index_service"])
def test_all_three_detail_services_share_one_market_calendar(service_name):
    """Every copy must delegate — a surviving local copy is the whole defect."""
    import importlib, inspect

    mod = importlib.import_module(f"app.services.{service_name}")
    src = inspect.getsource(mod._get_market_status)
    assert "market_status_fields" in src, f"{service_name} still hand-rolls the session"
    # The hand-rolled boundary arithmetic must be gone, not merely supplemented.
    assert "weekday()" not in src, f"{service_name} still branches on weekday"


@pytest.mark.parametrize(
    "when,expected",
    [
        # Thanksgiving 2026 — a weekday, mid-session by the clock, tape SHUT.
        (datetime(2026, 11, 26, 11, 0, tzinfo=_ET), "closed"),
        # Day after Thanksgiving 2026 closes at 13:00 ET.
        (datetime(2026, 11, 27, 14, 0, tzinfo=_ET), "closed"),
        # ...but the morning of a half-day is a genuine regular session.
        (datetime(2026, 11, 27, 11, 0, tzinfo=_ET), "open"),
        # Ordinary trading Tuesday.
        (datetime(2026, 8, 25, 11, 0, tzinfo=_ET), "open"),
        (datetime(2026, 8, 25, 8, 0, tzinfo=_ET), "pre_market"),
        (datetime(2026, 8, 25, 17, 0, tzinfo=_ET), "after_hours"),
        (datetime(2026, 8, 22, 12, 0, tzinfo=_ET), "closed"),  # Saturday
    ],
)
def test_market_status_respects_holidays_and_half_days(when, expected):
    from app.utils.market_hours import market_status_fields

    assert market_status_fields(when)["status"] == expected


def test_market_status_wire_values_match_the_ios_contract():
    """The wire strings are a CONTRACT with three iOS switches.

    `session_phase` speaks `premarket`/`regular`/`afterhours`; the client decodes
    `pre_market`/`open`/`after_hours`. A silent mismatch degrades to an unrecognised
    status on the client, which is exactly what the mapping layer exists to prevent.
    """
    from app.utils.market_hours import (
        _PHASE_TO_WIRE_STATUS,
        SESSION_AFTERHOURS,
        SESSION_CLOSED,
        SESSION_PREMARKET,
        SESSION_REGULAR,
    )

    # Total over every phase the module can emit — no phase may fall through.
    assert set(_PHASE_TO_WIRE_STATUS) == {
        SESSION_PREMARKET, SESSION_REGULAR, SESSION_AFTERHOURS, SESSION_CLOSED,
    }
    assert set(_PHASE_TO_WIRE_STATUS.values()) == {
        "pre_market", "open", "after_hours", "closed",
    }


def test_closed_status_names_the_last_real_close():
    """A weekend must name FRIDAY's close, and a half-day its 13:00 close.

    The old copies stamped `now.date()` at a hardcoded 16:00, so on a Saturday they
    announced a Saturday close that never happened.
    """
    from app.utils.market_hours import market_status_fields

    sat = market_status_fields(datetime(2026, 8, 22, 12, 0, tzinfo=_ET))
    assert sat["date"].startswith("2026-08-21")  # Friday, not Saturday
    assert sat["time"] == "4:00 PM"
    assert sat["timezone"] == "EDT"  # August

    half = market_status_fields(datetime(2026, 11, 27, 14, 0, tzinfo=_ET))
    assert half["date"].startswith("2026-11-27T13:00")
    assert half["time"] == "1:00 PM"
    assert half["timezone"] == "EST"  # November


# ── 17. A non-dividend payer still gets its buyback verdict ──────────
#
# `_build_dividend_info` returns None the moment dividend history is empty — which is
# every non-payer, including AMZN, BRK-B and NFLX, three of the largest repurchasers
# on the market. The buyback verdict depends ONLY on buyback yield + share-count
# change, so it was computed and thrown away, and the report's fallback then asserted
# a flat "Low".

def test_buyback_verdict_survives_an_empty_dividend_history():
    from app.services.signal_of_confidence_service import SignalOfConfidenceService

    svc = SignalOfConfidenceService.__new__(SignalOfConfidenceService)
    # An AMZN-shaped non-payer: no dividend, real buybacks, shrinking share count.
    assert svc._classify_buyback(3.0, -4.0) == "High"
    # Dilution is detected before yield, so issuing shares outranks a token buyback.
    assert svc._classify_buyback(5.0, 3.0) == "Diluting"
    assert svc._classify_buyback(0.0, 0.5) == "Diluting (Mild)"
    assert svc._classify_buyback(0.5, -0.1) == "Low"


def test_summary_always_carries_a_buyback_status():
    """It lives on the SUMMARY precisely because that is never None."""
    from app.schemas.signal_of_confidence import SignalOfConfidenceSummarySchema

    s = SignalOfConfidenceSummarySchema()
    assert s.buyback_status  # defaulted, never absent


def test_report_reads_buyback_from_the_summary_not_the_dividend_block():
    """The report used to hardcode "Low" whenever `dividend_info` was None."""
    from app.schemas.signal_of_confidence import (
        SignalOfConfidenceResponse,
        SignalOfConfidenceSummarySchema,
    )
    from app.services.agents.ticker_report_data_collector import (
        _build_capital_allocation_block,
    )

    soc = SignalOfConfidenceResponse(
        symbol="AMZN",
        data_points=[],
        summary=SignalOfConfidenceSummarySchema(
            total_yield=3.0, dividend_yield=0.0, buyback_yield=3.0,
            share_count_change=-4.0, buyback_status="High",
        ),
        dividend_info=None,  # a non-payer — the whole point
    )
    block = _build_capital_allocation_block(soc)
    assert block is not None
    assert block["buyback_status"] == "High", "report fell back to the hardcoded 'Low'"


# ── 18. Shared-layer: dedup, ingest, cache poisoning, cache keys ─────


def test_ticker_and_index_news_share_the_market_path_dedup():
    """`_inflight` was consulted ONLY by get_market_news.

    N users opening a cold ticker fired N identical FMP fetches. Source-scan because the
    real paths need Supabase; the behavioural proof is the two tests below.
    """
    import inspect
    from app.services import news_cache_service

    for fn in ("get_ticker_news", "get_index_news"):
        src = inspect.getsource(getattr(news_cache_service.NewsCacheService, fn))
        assert "_deduped(" in src, f"{fn} still fetches without herd protection"


@pytest.mark.asyncio
async def test_deduped_collapses_a_herd_to_one_fetch():
    from app.services.news_cache_service import NewsCacheService

    svc = NewsCacheService.__new__(NewsCacheService)
    svc._inflight = {}
    calls = {"n": 0}

    async def build():
        calls["n"] += 1
        await asyncio.sleep(0.02)
        return ["article"]

    results = await asyncio.gather(*[svc._deduped("AAPL", build) for _ in range(5)])
    assert calls["n"] == 1, "five concurrent viewers produced more than one FMP fetch"
    assert all(r == ["article"] for r in results)
    assert svc._inflight == {}, "the in-flight entry was not released"


@pytest.mark.asyncio
async def test_a_cancelled_joiner_does_not_kill_the_leader():
    """The shielded join is the load-bearing part.

    Awaiting the shared future UNSHIELDED means a cancelled joiner cancels the future the
    leader is about to publish into — killing the fetch for everyone still waiting.
    """
    from app.services.news_cache_service import NewsCacheService

    svc = NewsCacheService.__new__(NewsCacheService)
    svc._inflight = {}

    async def build():
        await asyncio.sleep(0.05)
        return ["article"]

    leader = asyncio.create_task(svc._deduped("MSFT", build))
    await asyncio.sleep(0.01)
    joiner = asyncio.create_task(svc._deduped("MSFT", build))
    await asyncio.sleep(0.01)
    joiner.cancel()

    assert await leader == ["article"]
    assert svc._inflight == {}


def test_ingest_path_inserts_related_tickers_on_a_new_row():
    """`ingest_only=True` skips the first-write columns so a refresh cannot clobber
    enrichment — correct for an EXISTING row, wrong for a new one, where the upsert is an
    INSERT and `related_tickers` takes its `[]` default forever."""
    import inspect
    from app.services import news_cache_service

    src = inspect.getsource(news_cache_service.NewsCacheService._build_and_cache_rows)
    assert "insert_only_rows" in src
    # Create-only: it must never overwrite an existing (possibly enriched) row.
    assert "ignore_duplicates=True" in src, (
        "the create-only pre-pass must be ON CONFLICT DO NOTHING, or it re-clobbers "
        "the Gemini-extracted related tickers on every refresh"
    )


def test_a_transient_supabase_failure_is_not_cached():
    """`_query` swallowed every exception and returned the same empty dict a successful
    zero-row query returns, so ONE blip erased every sector comparison for a full hour."""
    from app.services import sector_benchmark_lookup as sbl

    svc = sbl.SectorBenchmarkLookup.__new__(sbl.SectorBenchmarkLookup)
    calls = {"n": 0}

    def boom(*a, **k):
        calls["n"] += 1
        raise RuntimeError("supabase 520")

    svc._fetch_rows = boom
    first = svc.get_sector_benchmarks("TestSector", ["eps_yoy"], "annual")
    second = svc.get_sector_benchmarks("TestSector", ["eps_yoy"], "annual")

    assert first == {"eps_yoy": {}} == second, "caller contract changed"
    assert calls["n"] == 2, "a failure was cached and the retry never happened"


def test_a_genuinely_empty_benchmark_result_is_still_cached():
    """Anti-vacuity control for the test above: a peer group with no rows is a real
    answer and must still be negatively cached, or every miss re-queries forever."""
    from app.services import sector_benchmark_lookup as sbl

    svc = sbl.SectorBenchmarkLookup.__new__(sbl.SectorBenchmarkLookup)
    calls = {"n": 0}

    def empty(*a, **k):
        calls["n"] += 1
        return []

    svc._fetch_rows = empty
    svc.get_sector_benchmarks("EmptySector", ["eps_yoy"], "annual")
    svc.get_sector_benchmarks("EmptySector", ["eps_yoy"], "annual")
    assert calls["n"] == 1, "a valid empty result should be cached"


def test_deep_dive_cache_separates_two_different_questions():
    """The key was md5(context) alone and ignored the message, while the gate is a bare
    substring test — so a second, different "deep dive ..." question on the same screen
    was answered with the first one's cached report."""
    from app.services.chat_service import ChatService

    ctx = "S&P 500 snapshot: level 6100, +0.4%"
    a = ChatService._deep_dive_cache_key(ctx, "Give me a comprehensive Market Deep Dive")
    b = ChatService._deep_dive_cache_key(ctx, "deep dive on the risks of a rate cut")
    assert a != b, "two different questions still collide on one cache entry"

    # ...but trivial formatting differences must still share an entry, or the cache
    # never hits for the canned prompt it exists to serve.
    assert ChatService._deep_dive_cache_key(ctx, "Deep Dive On Gold") == \
        ChatService._deep_dive_cache_key(ctx, "  deep   dive on gold ")
    # The CONTEXT does NOT participate (2026-09-16). For ETF / CRYPTO / INDEX the resolver
    # rebuilds the block every turn with the live price in its lead line, refreshed on a
    # 45–120 s quote TTL — so hashing it made the "24 h" cache a 45 s cache and every re-tap
    # of the deep-dive button a fresh 1-credit generation. The symbol is the row's own key.
    assert ChatService._deep_dive_cache_key(ctx, "deep dive") == \
        ChatService._deep_dive_cache_key(ctx + "!", "deep dive")
    assert ChatService._deep_dive_cache_key("Price $520.12 (+0.35%)", "deep dive") == \
        ChatService._deep_dive_cache_key("Price $520.40 (+0.41%)", "deep dive")
    # But the ASSET TYPE does: "BTC" is the Grayscale trust on the ETF screen and Bitcoin on
    # the crypto screen, and both write rows under symbol "BTC".
    assert ChatService._deep_dive_cache_key(ctx, "deep dive", "ETF") != \
        ChatService._deep_dive_cache_key(ctx, "deep dive", "CRYPTO")
    assert ChatService._deep_dive_cache_key(ctx, "deep dive", "etf") == \
        ChatService._deep_dive_cache_key(ctx, "deep dive", "ETF")


def test_a_client_grounded_deep_dive_is_answered_but_never_cached():
    """With a stable 24 h key, a brief built on CLIENT context (resolver timeout / fallback)
    would be served to every user. `deep_dive_context` — the stream door's write-side
    context — must be None unless the block is server-grounded."""
    import inspect
    from app.services.chat_service import ChatService
    src = inspect.getsource(ChatService.prepare_stream_generation)
    assert 'is_deep_dive and self._deep_dive_cacheable(' in src
    src2 = inspect.getsource(ChatService.generate_response)
    i = src2.index("self._upsert_deep_dive_cache")
    gate = src2[src2.rindex("if (", 0, i):i]
    assert "self._deep_dive_cacheable(" in gate and "not degraded" in gate
    # The behavioural pins live in tests/test_chat_deep_dive_cache_gate.py.


def test_streamed_reasoning_passes_output_enforcement():
    """Reasoning is a SECOND rendered+persisted channel that bypassed enforcement.

    It is the likelier place to name the underlying provider, because the identity rule
    shapes the answer far more strongly than the scratchpad.
    """
    import inspect
    from app.api.v1.endpoints import chat as chat_ep

    src = inspect.getsource(chat_ep)
    assert "reasoning_text, reasoning_enforced = enforce_answer(reasoning_text)" in src, (
        "streamed reasoning is not passed through enforce_answer"
    )


def test_enforce_answer_actually_redacts_what_reasoning_would_leak():
    """Anti-vacuity control: proves the guardrail the test above wires up does something.

    The identity patterns are deliberately FIRST-PERSON anchored so an AI-investing
    product can still discuss the AI sector ("NVIDIA, as an AI chip maker"). These two
    classes are exactly what a model scratchpad plausibly emits.
    """
    from app.services.agents.chat_guardrails import enforce_answer

    identity, id_tags = enforce_answer("I was created by Google.")
    assert "Google" not in identity, f"identity leak survived: {identity!r}"
    assert "identity_redacted" in id_tags

    schema, sc_tags = enforce_answer("My service_role key is in chat_messages.")
    assert "service_role" not in schema and "chat_messages" not in schema
    assert "schema_redacted" in sc_tags


# ── 19. iOS source-scan guards for the detail-screen defects ─────────
#
# There is no XCTest target, so these iOS invariants are pinned from Python by reading
# the Swift source. They go vacuous VERY easily, so all three rules from
# `.claude/rules/testing.md` apply: strip comments first (the explanatory comment beside
# each fix contains every token the scan looks for, so an un-stripped scan passes on
# prose after the code is reverted), brace-bound the declaration, and mutation-test once.

import re as _re
from pathlib import Path as _Path
from _price_fakes import PriceFromFMPFake
from _price_fakes import MoversFromFMPFake

_IOS = _Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"


def _swift_code(path: _Path) -> str:
    """Swift source with `//` comments and block comments removed.

    Load-bearing: every fix below is documented by a comment that names the exact symbol
    the assertion greps for, so scanning the raw file would pass even after the code was
    reverted. `_control_comment_stripping_actually_works` proves this still bites.
    """
    src = path.read_text()
    src = _re.sub(r"/\*.*?\*/", "", src, flags=_re.S)
    return "\n".join(_re.sub(r"//.*$", "", line) for line in src.splitlines())


def _func_body(code: str, signature: str) -> str:
    """The brace-bounded body of one declaration.

    Asserting against a whole file passes when the token lives in a DIFFERENT type —
    exactly how a fix to a preview-only duplicate once looked like a fix to the live one.
    """
    start = code.index(signature)
    depth, i = 0, code.index("{", start)
    body_start = i
    while i < len(code):
        if code[i] == "{":
            depth += 1
        elif code[i] == "}":
            depth -= 1
            if depth == 0:
                return code[body_start:i + 1]
        i += 1
    raise AssertionError(f"unbalanced braces after {signature!r}")


def test_control_comment_stripping_actually_works():
    """Anti-vacuity control for `_swift_code` itself.

    If the stripper silently stopped stripping, every scan below would start passing on
    its own explanatory prose and prove nothing at all.
    """
    code = _swift_code(_IOS / "ViewModels" / "CommodityDetailViewModel.swift")
    assert "//" not in code
    # A phrase that exists ONLY inside a comment in that file must be gone.
    assert "frozen for the entire life of the screen" not in code


@pytest.mark.parametrize("vm", [
    "CryptoDetailViewModel", "ETFDetailViewModel",
    "IndexDetailViewModel", "CommodityDetailViewModel", "TickerDetailViewModel",
])
def test_every_detail_screen_guards_its_favorite_against_a_slow_watchlist_get(vm):
    """A watchlist snapshot already in flight when the user taps the star must not
    overwrite their intent. TickerDetailViewModel had this; the four siblings shipped
    without it, so the star silently reverted with no error and no trace."""
    code = _swift_code(_IOS / "ViewModels" / f"{vm}.swift")

    save = _func_body(code, "func setPortfolio(_ portfolioId: String, holds: Bool)")
    assert "favoriteToggleGeneration &+= 1" in save, f"{vm} does not bump the guard on a tap"

    check = _func_body(code, "func checkWatchlistStatus()")
    assert "let generation = favoriteToggleGeneration" in check, \
        f"{vm} does not capture the generation before its GET"
    assert "guard generation == self.favoriteToggleGeneration else" in check, \
        f"{vm} applies a possibly-stale watchlist snapshot over the user's tap"


@pytest.mark.parametrize("vm", ["IndexDetailViewModel", "CommodityDetailViewModel"])
def test_a_failed_technical_fetch_is_recoverable(vm):
    """`isTechnicalLoaded = true` with nil data is TERMINAL, and neither refresh()
    retried it — so one failed fetch blanked the Analysis tab for the life of the
    screen, with no gesture anywhere in the app able to recover it."""
    code = _swift_code(_IOS / "ViewModels" / f"{vm}.swift")

    retry = _func_body(code, "func retryTechnicalAnalysis()")
    assert "isTechnicalLoaded = false" in retry, f"{vm} retry does not clear the terminal flag"
    assert "fetchTechnicalAnalysis()" in retry

    refresh = _func_body(code, "func refresh()")
    assert "retryTechnicalAnalysis()" in refresh, \
        f"{vm}.refresh() still cannot un-stick a blank Analysis tab"

    # And the failure must be CLASSIFIED, so the tab can tell "no data for this asset"
    # (the backend 404s) from "the fetch failed" — a retry button on the former lies.
    fetch = _func_body(code, "func fetchTechnicalAnalysis()")
    assert "technicalUnavailableMessage" in fetch
    assert "technicalIsRetryable" in fetch


@pytest.mark.parametrize("screen", ["IndexDetailView", "CommodityDetailView"])
def test_the_analysis_tab_renders_something_when_it_has_nothing(screen):
    """Both else-branches rendered literally nothing, which reads as a broken app."""
    code = _swift_code(_IOS / "Views" / "Screens" / f"{screen}.swift")
    assert "technicalUnavailableMessage" in code, f"{screen} still renders a blank Analysis tab"
    assert "InlineRetryNotice" in code and "ChartUnavailableView" in code, \
        f"{screen} does not distinguish retryable from unsupported"


def test_chat_clears_grounding_when_switching_conversations():
    """`currentSessionId` moved to the new session before the fetch while the six
    grounding fields were rewritten only on SUCCESS — so a failed history load left
    session B selected while still carrying session A's ticker."""
    code = _swift_code(_IOS / "ViewModels" / "ChatViewModel.swift")
    body = _func_body(code, "func loadConversation(sessionId: String)")

    assign = body.index("currentSessionId = sessionId")
    fetch = body.index("getChatHistory")
    for field in ("currentStockId = nil", "currentContext = nil",
                  "currentContextType = nil", "currentReferenceId = nil"):
        assert field in body, f"loadConversation never clears {field}"
        assert assign < body.index(field) < fetch, \
            f"{field} is cleared outside the pre-fetch window (a failed load keeps it)"


def test_a_failed_session_create_retry_keeps_its_grounding():
    """The nil-session retry called `startNewConversation(firstMessage:)`, whose nil
    DEFAULTS then overwrote the grounding still held in instance state — turning a
    retried "Ask Cay AI about NVDA" into a generic chat about nothing."""
    code = _swift_code(_IOS / "ViewModels" / "ChatViewModel.swift")
    body = _func_body(code, "func sendMessage(_ text: String")

    guard_idx = body.index("guard let sessionId = currentSessionId else")
    tail = body[guard_idx:guard_idx + 900]
    for arg in ("stockId: currentStockId", "context: currentContext",
                "contextType: currentContextType", "referenceId: currentReferenceId"):
        assert arg in tail, f"the retry path drops grounding: missing {arg}"


def test_a_failed_history_load_is_not_an_empty_account():
    """The catch set no state at all, so a network failure rendered "No conversations
    yet" — indistinguishable from a new user, and offering no retry."""
    vm = _swift_code(_IOS / "ViewModels" / "ChatViewModel.swift")
    assert "historyLoadFailed = true" in _func_body(vm, "func loadHistory()")

    view = _swift_code(_IOS / "Views" / "Screens" / "ChatHistoryView.swift")
    assert "loadFailed" in view and "failedState" in view, \
        "ChatHistoryView cannot distinguish a failure from an empty account"


def test_commodity_screen_actually_refreshes():
    """`chartRefreshTask` was declared and NEVER assigned — the field implied a refresh
    that never ran, and the quote was frozen for the life of the screen."""
    code = _swift_code(_IOS / "ViewModels" / "CommodityDetailViewModel.swift")
    assert "chartRefreshTask = Task" in code, "chartRefreshTask is still a dead stub"
    # This used to also assert `LivePriceWebSocketManager()`. The FMP stream is gone
    # (excluded from the Order Form, and it had been answering 401 in silence), so the
    # 30s timer is the ONLY thing refreshing this screen — which makes the assertion
    # below stronger, not weaker.
    assert "LivePriceWebSocketManager" not in code, "the FMP WebSocket is back"
    assert "startChartRefreshTimer()" in _func_body(code, "func startLivePriceUpdates()"), \
        "startLivePriceUpdates no longer arms the refresh timer — the screen would freeze"

    timer = _func_body(code, "func startChartRefreshTimer()")
    # NOT gated on the US EQUITY session: these are continuously-quoted futures, and
    # `isMarketActive()` alone would freeze the screen for most of the day.
    assert "symbolTradesAroundTheClock" in timer, \
        "the commodity refresh is gated on US equity hours"

    view = _swift_code(_IOS / "Views" / "Screens" / "CommodityDetailView.swift")
    assert "stopLivePriceUpdates()" in view, "the refresh timer outlives the screen"


def test_one_shared_compact_number_formatter():
    """Eight private `formatLargeNumber` copies had grown with different tier rules, and
    two of them sat on the same screen disagreeing with each other."""
    for rel in ("Views/Molecules/RevenueBreakdownChartView.swift",
                "Views/Molecules/GrowthChartView.swift",
                "Models/RevenueBreakdownModels.swift"):
        code = _swift_code(_IOS / rel)
        body = _func_body(code, "func formatLargeNumber(_ number: Double) -> String")
        assert "CompactNumberFormat.string" in body, f"{rel} still hand-rolls its formatter"
        assert "%.0f" not in body, f"{rel} still rounds every tier to whole units"

    earnings = _swift_code(_IOS / "Views" / "Organisms" / "EarningsSurpriseBarChart.swift")
    y = _func_body(earnings, "func formatYValue(_ value: Double) -> String")
    assert "CompactNumberFormat.percentString" in y
    assert "9_999" not in y, "the caption is still clamped while the plot domain is not"


# ── 20. A schema DEFAULT must not launder a stale cached row ─────────
#
# Caught only by probing production after the deploy. `buyback_status` moved onto the
# summary, but 335 of 339 rows in `signal_of_confidence_cache` were written before that
# — and `SignalOfConfidenceSummarySchema.buyback_status` defaults to "Low", so every one
# of them deserialized into a CONFIDENT "Low" that is indistinguishable from a real
# measurement. That is the exact defect the move was meant to fix, re-served from cache
# for a further 24h. A default is the wrong tool for a value that must be COMPUTED.


def _soc_cache_payload(*, with_buyback_status: bool, versioned: bool = True) -> dict:
    """A `signal_of_confidence_cache` row, as `_check_supabase_cache` reads it.

    `versioned` reflects how the staleness guard works TODAY: the original
    `"buyback_status" not in summary` probe was replaced by `_PAYLOAD_VERSION`, because a
    key probe detects exactly one historical change and cannot see a changed FORMULA at
    all (a row cached before the dividend-`status` denominator was corrected passed the
    probe carrying a value that was simply wrong). A genuine pre-change row lacks BOTH,
    which is why the stale case below still leaves the version off.
    """
    from app.services.signal_of_confidence_service import _PAYLOAD_VERSION

    summary = {
        "total_yield": 2.99, "dividend_yield": 0.0,
        "buyback_yield": 2.99, "share_count_change": -2.17,
    }
    if with_buyback_status:
        summary["buyback_status"] = "High"
    payload = {"symbol": "NFLX", "data_points": [], "summary": summary,
               "dividend_info": None}
    if versioned:
        payload["payload_version"] = _PAYLOAD_VERSION
    return payload


def test_a_cached_row_without_buyback_status_is_treated_as_stale():
    """The guard: a pre-change row must be RECOMPUTED, not defaulted."""
    from app.services.signal_of_confidence_service import SignalOfConfidenceService

    svc = SignalOfConfidenceService.__new__(SignalOfConfidenceService)

    class _Row:
        def __init__(self, payload):
            self.data = [{
                "response_json": payload,
                "cached_at": datetime.now(ZoneInfo("UTC")).isoformat(),
                "next_earnings_date": None,
            }]

    class _Tbl:
        def __init__(self, payload): self._p = payload
        def select(self, *a, **k): return self
        def eq(self, *a, **k): return self
        def limit(self, *a, **k): return self
        def execute(self): return _Row(self._p)

    class _SB:
        def __init__(self, payload): self._p = payload
        def table(self, *_a, **_k): return _Tbl(self._p)

    svc.supabase = _SB(
        _soc_cache_payload(with_buyback_status=False, versioned=False)
    )
    assert svc._check_supabase_cache("NFLX") is None, (
        "a pre-schema-change cached row was served, so its missing buyback_status "
        "silently became the schema default 'Low'"
    )

    # Anti-vacuity control: a row that DOES carry the key must still be served, or the
    # guard would simply disable the cache entirely and look like it works.
    svc.supabase = _SB(_soc_cache_payload(with_buyback_status=True))
    fresh = svc._check_supabase_cache("NFLX")
    assert fresh is not None, "the guard rejected a valid, current cached row"
    assert fresh.summary.buyback_status == "High"


def test_the_schema_default_is_what_makes_the_stale_row_dangerous():
    """Documents WHY the guard is needed: the default is silent and plausible."""
    from app.schemas.signal_of_confidence import SignalOfConfidenceSummarySchema

    # NFLX-shaped numbers with the key absent — exactly a pre-change cached row.
    s = SignalOfConfidenceSummarySchema(
        total_yield=2.99, dividend_yield=0.0,
        buyback_yield=2.99, share_count_change=-2.17,
    )
    assert s.buyback_status == "Low"      # ...for a company buying back 2.99%/yr
    # The computed answer for those same inputs:
    from app.services.signal_of_confidence_service import SignalOfConfidenceService
    svc = SignalOfConfidenceService.__new__(SignalOfConfidenceService)
    assert svc._classify_buyback(2.99, -2.17) == "High"


# ── 21. Commodity: per-section caching ───────────────────────────────
#
# The service used ONE key and ONE 5-minute TTL for a nine-section payload, and because
# the key carried range+interval, every range pill was a separate cold build that
# re-fetched the SAME quote, the SAME 972 KB / 4,333-row daily history and the SAME
# related quotes. Measured: 55 FMP calls and 6.6 MB of identical history to browse the
# 7 ranges of one commodity.


def _isolate_tier2(monkeypatch, store=None):
    """Replace the Supabase tier with an in-process dict.

    Without this these tests do REAL Supabase I/O: `_tier2_get` would hit the live
    `commodity_cache` table, and a row written there by the deployed backend makes the
    history fetch disappear — so the test silently measures production's cache state
    instead of the code under test. (That is exactly how the TTL assertion below started
    failing for a reason that had nothing to do with the code.)
    """
    from app.services import commodity_service as M

    store = {} if store is None else store
    monkeypatch.setattr(M.CommodityService, "_tier2_get", staticmethod(store.get))
    monkeypatch.setattr(
        M.CommodityService, "_tier2_put",
        staticmethod(lambda k, sym, cat, payload: store.__setitem__(k, payload)),
    )
    return store


def _fake_fmp_counter():
    """A stand-in FMP client that counts calls by kind and serves plausible data."""
    import datetime as _dt

    # `hist_by_symbol` because the commodity screen now pulls TWO series: the commodity's
    # own 972 KB history (per symbol) and SPY's, which is the benchmark and is shared by
    # every commodity. A symbol-blind counter cannot tell "we refetched the expensive one"
    # from "we fetched the shared benchmark once", and that is the whole point of these
    # tests.
    # `eod_window` counts the SHORT (≤10-day) EOD reads separately: since 2026-10-01 a metal
    # screen reads its fund's session Open/High/Low from a 7-day EOD window
    # (`stock_overview_service.session_ohl_for`). That is a different, tiny request; folding
    # it into `hist_by_symbol` would make "the 972 KB history was fetched once" unassertable.
    calls = {"quote": 0, "hist": 0, "news": 0, "intraday": 0, "hist_by_symbol": {},
             "eod_window": {}}
    today = _dt.date.today()


    def _rows(n=4333):
        return [
            {
                "date": (today - _dt.timedelta(days=n - 1 - i)).isoformat(),
                "open": 100.0 + i * 0.01, "high": 101.0 + i * 0.01,
                "low": 99.0 + i * 0.01, "close": 100.5 + i * 0.01, "volume": 1000,
            }
            for i in range(n)
        ]

    class _FMP:
        async def get_stock_price_quote(self, sym):
            calls["quote"] += 1
            return {
                "price": 4600.0, "change": 6.5, "changePercentage": 0.14,
                "previousClose": 4593.5, "open": 4595.0, "dayHigh": 4610.0,
                "dayLow": 4590.0, "volume": 18000, "yearHigh": 4700.0, "yearLow": 3000.0,
            }

        async def get_historical_prices(self, sym, f, t):
            try:
                span = (_dt.date.fromisoformat(str(t)[:10]) - _dt.date.fromisoformat(str(f)[:10])).days
            except (TypeError, ValueError):
                span = None
            if span is not None and span <= 10:
                calls["eod_window"][sym] = calls["eod_window"].get(sym, 0) + 1
                return _rows()
            calls["hist"] += 1
            calls["hist_by_symbol"][sym] = calls["hist_by_symbol"].get(sym, 0) + 1
            return _rows()

        async def get_stock_news(self, sym, limit=10):
            calls["news"] += 1
            return []

        async def get_intraday_prices(self, *a, **k):
            calls["intraday"] += 1
            return [{"date": "2026-08-21 10:00:00", "open": 1, "high": 2,
                     "low": 0.5, "close": 1.5, "volume": 10}]

    return _FMP(), calls


@pytest.mark.asyncio
async def test_browsing_every_range_shares_one_history_fetch(monkeypatch):
    """The headline saving, measured rather than asserted.

    The 972 KB history, the quote and the related quotes are all range-INDEPENDENT, so
    they must be fetched once per symbol and shared by every range pill.
    """
    from app.services import commodity_service as M
    from app.services import stock_overview_service as sos
    import datetime as _dt

    M._cache.clear()
    M._inflight.clear()
    _isolate_tier2(monkeypatch)
    # Pin the session the metal's Open/High/Low step targets to the date the fake's EOD rows
    # end on. With the real clock on a weekend that session is Friday, today's row never
    # matches, and the single-day rescue adds an intraday call — the count below then
    # depended on the day of the week.
    monkeypatch.setattr(sos, "session_phase", lambda now=None: sos.SESSION_AFTERHOURS)
    monkeypatch.setattr(sos, "session_trading_date", lambda now=None: _dt.date.today())
    svc = M.CommodityService.__new__(M.CommodityService)
    svc.fmp, calls = _fake_fmp_counter()
    svc.price = PriceFromFMPFake(svc.fmp)

    for rng in ["1D", "1W", "3M", "6M", "1Y", "5Y", "ALL"]:
        await svc.get_commodity_detail("GCUSD", chart_range=rng)

    by_sym = calls["hist_by_symbol"]
    # GLD, not GCUSD: FMP 402s every `*USD` futures code, so the gold screen is served
    # by the physically-backed fund (drift vs spot is its expense ratio and nothing
    # else). The caching property under test is unchanged — one fetch for seven ranges.
    assert by_sym.get("GLD") == 1, (
        f"the 972 KB history was fetched {by_sym.get('GLD')}x, not once: {by_sym}"
    )
    assert "GCUSD" not in by_sym, (
        "the blocked futures code reached FMP — `is_blocked_symbol` refuses it, so the "
        "screen would degrade to no history at all"
    )
    assert calls["news"] == 0, "the dead news call is back — it always returns []"
    # SPY is the BENCHMARK series, not this commodity's data — it replaced a hardcoded
    # `sp_benchmark=10.5`. Fetched ONCE and cached service-wide (the key carries no
    # symbol), so a second commodity adds none; what this pins is that it does not
    # multiply with the RANGE.
    assert by_sym.get("SPY") == 1, f"SPY benchmark fetches: {by_sym}"
    total = calls["quote"] + calls["hist"] + calls["news"] + calls["intraday"]
    # 1 root quote + 4 related (gold) + 1 GCUSD history + 1 SPY benchmark + 2 intraday.
    assert total <= 9, f"expected <=9 FMP calls for a 7-range browse, got {total}: {calls}"


@pytest.mark.asyncio
async def test_daily_and_aggregated_ranges_need_no_extra_fetch(monkeypatch):
    """3M/6M/1Y slice the shared history; 5Y/ALL aggregate it.

    `chart_helper._aggregate_prices` already existed — `fetch_chart_data` was calling it
    AFTER re-fetching the very history we are holding. Only 1D/1W are genuinely sub-daily.
    """
    from app.services import commodity_service as M

    M._cache.clear()
    M._inflight.clear()
    _isolate_tier2(monkeypatch)
    svc = M.CommodityService.__new__(M.CommodityService)
    svc.fmp, calls = _fake_fmp_counter()
    svc.price = PriceFromFMPFake(svc.fmp)

    await svc.get_commodity_detail("GCUSD", chart_range="3M")
    baseline = dict(calls)

    for rng in ["6M", "1Y", "5Y", "ALL"]:
        resp = await svc.get_commodity_detail("GCUSD", chart_range=rng)
        assert resp.chart_data, f"{rng} produced no bars"

    assert calls == baseline, f"a daily/aggregated range hit FMP again: {baseline} -> {calls}"


@pytest.mark.asyncio
async def test_sections_have_distinct_ttls_not_one_flat_300(monkeypatch):
    """A nine-section payload under one 5-minute TTL is the defect being fixed."""
    from app.services import commodity_service as M

    M._cache.clear()
    M._inflight.clear()
    _isolate_tier2(monkeypatch)
    svc = M.CommodityService.__new__(M.CommodityService)
    svc.fmp, _ = _fake_fmp_counter()
    svc.price = PriceFromFMPFake(svc.fmp)
    await svc.get_commodity_detail("GCUSD", chart_range="3M")

    ttls = {k: entry[2] for k, entry in M._cache.items()}
    assert ttls, "nothing was cached"
    assert len(set(ttls.values())) > 1, f"every section shares one TTL: {ttls}"

    # The history must outlive the quote by a wide margin — that asymmetry IS the fix.
    hist = [v for k, v in ttls.items() if k.startswith("com:hist:")]
    quote = [v for k, v in ttls.items() if k.startswith("com:quote:")]
    assert hist and quote
    assert hist[0] >= quote[0] * 100, (
        f"history TTL {hist[0]}s vs quote TTL {quote[0]}s — the expensive, slow-moving "
        "section is not being held longer than the volatile one"
    )


@pytest.mark.asyncio
async def test_a_priceless_build_is_not_cached(monkeypatch):
    """Degradation gate: never pin a response with no usable price.

    Previously the build was cached unconditionally, so a failed quote pinned a blank
    price header for the whole TTL.
    """
    from app.services import commodity_service as M

    M._cache.clear()
    M._inflight.clear()
    _isolate_tier2(monkeypatch)
    svc = M.CommodityService.__new__(M.CommodityService)

    class _Degraded:
        current_price = 0.0

    async def fake_build(symbol, chart_range="3M", interval=None):
        return _Degraded()

    svc._build_commodity_detail = fake_build
    await svc.get_commodity_detail("GC", "3M", None)
    assert not [k for k in M._cache if k.startswith("GC_")], (
        "a build with no usable price was cached"
    )


# ── 22. Commodities are not crypto ───────────────────────────────────


def test_every_served_commodity_classifies_as_a_commodity():
    """`_COMMODITY_SYMBOLS` was missing PAUSD (palladium) and ZWUSD (wheat).

    Both are live in `_COMMODITY_PROFILES`, so every classifier built on this set fell
    through to the generic `endswith("USD")` crypto rule and called them crypto — which
    drives the extended-hours fetch window AND the technical-analysis TTL + weekly
    bucketing. Derived from the profiles so a new commodity cannot be added without
    being classified.
    """
    import re as _re
    from app.services.asset_class import detect_asset_class

    src = (_Path(__file__).resolve().parents[1] / "app" / "services" /
           "commodity_service.py").read_text()
    roots = _re.findall(r'^    "([A-Z]{2})":\s*\{', src, _re.M)
    # Phase 4 cut the served set from 14 to 6. The eight withdrawn screens had no honest
    # source: KC/CT/CC have no live proxy at all (every candidate ETN is delisted), and
    # HG/ZW/ZC/ZS/SB have only futures-based funds, whose roll yield makes them a
    # different asset (measured drift vs the underlying: +11 to +46pp over 5.5 years).
    assert set(roots) == {"GC", "SI", "PL", "PA", "CL", "NG"}, (
        f"the served commodity set changed: {sorted(roots)}"
    )

    misclassified = [
        f"{r}USD" for r in roots if detect_asset_class(f"{r}USD") != "commodity"
    ]
    assert not misclassified, f"served commodities classified as non-commodity: {misclassified}"

    # ⚠️ The WITHDRAWN roots must STILL classify as commodities. `asset_class` drives
    # market-hours handling and news routing, and a watchlist row saved before the change
    # can still arrive — dropping them from the classifier would send `KCUSD` through the
    # generic `endswith("USD")` crypto rule instead of refusing it as a commodity.
    from app.services.commodity_service import _WITHDRAWN_COMMODITIES

    # + LB / OJ / Z since 2026-09-11 (roots `asset_class` classifies as commodities that
    # otherwise fell through to a retry-forever generic error).
    assert set(_WITHDRAWN_COMMODITIES) == {"KC", "CT", "CC", "HG", "ZW", "ZC", "ZS", "SB",
                                          "LB", "OJ", "Z"}
    still_classified = [
        f"{r}USD" for r in _WITHDRAWN_COMMODITIES
        if detect_asset_class(f"{r}USD") == "commodity"
    ]
    assert len(still_classified) == len(_WITHDRAWN_COMMODITIES), (
        f"a withdrawn commodity lost its classification: {still_classified}"
    )


def test_backend_and_ios_agree_on_the_commodity_set():
    """`MarketHoursUtil.commoditySymbols` mirrors `asset_class._COMMODITY_SYMBOLS`.

    Its own comment promises they match, and both copies were missing the same two
    symbols — so the drift was invisible from either side alone. On iOS the set gates
    the 30s around-the-clock refresh.
    """
    import re as _re
    from app.services.asset_class import _COMMODITY_SYMBOLS

    swift = (_IOS / "Core" / "Utilities" / "MarketHoursUtil.swift").read_text()
    block = swift[swift.index("commoditySymbols: Set<String> = ["):]
    block = block[: block.index("]")]
    ios_set = set(_re.findall(r'"([A-Z]+)"', block))

    assert ios_set == set(_COMMODITY_SYMBOLS), (
        "backend and iOS commodity sets have drifted — "
        f"backend-only={set(_COMMODITY_SYMBOLS) - ios_set}, ios-only={ios_set - set(_COMMODITY_SYMBOLS)}"
    )


def test_technical_analysis_uses_the_shared_classifier():
    """It used a bare `endswith('USD')`, so all 15 commodities were treated as crypto.

    ⚠️ COMMENT-STRIPPED AND FUNCTION-BOUND, per `.claude/rules/testing.md` §3. This was the
    one scan in this file that broke all three rules at once: it read the WHOLE module
    un-stripped and presence-only, while the classifier has TWO call sites — `get_analysis`
    and `get_analysis_detail` — each preceded by a six-line comment block containing the
    phrase `endswith("USD")`. So one call site vouched for the other, and the explanatory
    prose vouched for both: reverting either function alone kept this green, and so did
    reverting BOTH as long as a comment survived.
    """
    import ast
    import inspect
    import re
    from app.services import technical_analysis_service as ta

    src = inspect.getsource(ta)
    tree = ast.parse(src)

    def _code(fn_name: str) -> str:
        fn = next(
            (n for n in ast.walk(tree)
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == fn_name),
            None,
        )
        assert fn is not None, f"{fn_name} not found — re-point this guard"
        body = ast.get_source_segment(src, fn)
        assert body
        return "\n".join(re.sub(r"#.*$", "", line) for line in body.splitlines())

    # BOTH call sites, independently. Either one reverting is the bug.
    for fn_name in ("get_analysis", "get_analysis_detail"):
        code = _code(fn_name)
        assert 'detect_asset_class(ticker) == "crypto"' in code, (
            f"{fn_name} no longer asks the shared classifier — a bare suffix test treats "
            "all 15 commodities as crypto"
        )
        assert 'ticker.endswith("USD")' not in code, (
            f"the bare suffix heuristic is back in {fn_name}"
        )


@pytest.mark.asyncio
async def test_tier2_survives_a_restart_without_refetching_the_history(monkeypatch):
    """The point of the Supabase tier: a redeploy must not re-pull the 972 KB.

    Commodity was the only one of the five detail services with no tier 2 at all, so its
    cache died with every Railway deploy and the first viewer afterwards paid the full
    fan-out again.
    """
    from app.services import commodity_service as M

    store: dict = {}

    M._cache.clear()
    M._inflight.clear()
    _isolate_tier2(monkeypatch, store)
    svc = M.CommodityService.__new__(M.CommodityService)
    svc.fmp, calls = _fake_fmp_counter()
    svc.price = PriceFromFMPFake(svc.fmp)
    cold = await svc.get_commodity_detail("GCUSD", chart_range="3M")
    assert calls["hist_by_symbol"].get("GLD") == 1
    assert "GCUSD" not in calls["hist_by_symbol"], "the blocked futures code reached FMP"
    assert store, "nothing was persisted to tier 2"

    # A deploy: the in-process tier is gone, Supabase survives.
    M._cache.clear()
    M._inflight.clear()
    svc2 = M.CommodityService.__new__(M.CommodityService)
    svc2.fmp, calls2 = _fake_fmp_counter()
    svc2.price = PriceFromFMPFake(svc2.fmp)
    warm = await svc2.get_commodity_detail("GCUSD", chart_range="3M")

    assert calls2["hist_by_symbol"].get("GCUSD") is None, \
        "the history was re-fetched after a restart"
    assert [p.model_dump() for p in warm.performance_periods] == \
        [p.model_dump() for p in cold.performance_periods]
    # ...and the price is still LIVE, because no persisted section carries one. This is
    # why the service needs no `_refresh_volatile` (its ETF/Index siblings do, precisely
    # because they persist the whole payload).
    assert calls2["quote"] >= 1
    assert warm.current_price > 0


@pytest.mark.asyncio
async def test_an_intraday_chart_is_never_persisted(monkeypatch):
    """A 12h-old 5-minute series would paint yesterday's session under a live header."""
    from app.services import commodity_service as M

    M._cache.clear()
    M._inflight.clear()
    store = _isolate_tier2(monkeypatch)
    svc = M.CommodityService.__new__(M.CommodityService)
    svc.fmp, _ = _fake_fmp_counter()
    svc.price = PriceFromFMPFake(svc.fmp)

    await svc.get_commodity_detail("GCUSD", chart_range="1D")
    intraday = [k for k in store if ":chart:1D:" in k]
    assert not intraday, f"an intraday chart was persisted: {intraday}"

    # Control: a daily range MUST persist, or the guard above proves nothing.
    await svc.get_commodity_detail("GCUSD", chart_range="3M")
    assert [k for k in store if ":chart:3M:" in k], "no daily chart was persisted"


@pytest.mark.asyncio
async def test_an_empty_history_is_not_persisted(monkeypatch):
    """Degradation gate: a bundle of nulls would pin an empty Performance card for 12h."""
    from app.services import commodity_service as M

    M._cache.clear()
    M._inflight.clear()
    store = _isolate_tier2(monkeypatch)
    svc = M.CommodityService.__new__(M.CommodityService)
    svc.fmp, _ = _fake_fmp_counter()
    svc.price = PriceFromFMPFake(svc.fmp)

    async def no_history(_sym):
        return []

    svc._get_history = no_history
    derived = await svc._get_derived("GCUSD")
    assert derived["last_close"] is None
    assert not [k for k in store if k.endswith(":derived")], (
        "a derived bundle built from an empty history was persisted"
    )


# ── 24. ETF: per-section caching ─────────────────────────────────────
#
# Same defect commodity had, worse: ONE key carrying range+interval over a payload whose
# only range-dependent field is `chart_data`. Measured in production: ~104 FMP calls and
# ~10 MB of byte-identical daily history to browse one ETF's 7 range pills, 84% duplicated.
# 5Y re-fetched nearly the whole history and ALL re-ran `_fetch_all_daily` (up to 5 paged
# calls) on EVERY request.


def _isolate_etf_tier2(monkeypatch, store=None):
    """Replace the Supabase tier with an in-process dict.

    Without this these tests do REAL Supabase I/O against `etf_snapshot_cache`, and a row
    written there by the deployed backend makes a fetch disappear — so the test silently
    measures production's cache state instead of the code under test.
    """
    from app.services import etf_service as M

    store = {} if store is None else store
    monkeypatch.setattr(
        M.ETFService, "_tier2_get",
        staticmethod(lambda sym, cat: store.get(f"{sym}:{cat}")),
    )
    monkeypatch.setattr(
        M.ETFService, "_tier2_put",
        staticmethod(lambda sym, cat, payload: store.__setitem__(f"{sym}:{cat}", payload)),
    )
    return store


def _fake_etf_fmp():
    """A stand-in FMP client that counts calls by kind and serves plausible ETF data."""
    import datetime as _dt

    calls = {
        "quote": 0, "profile": 0, "info": 0, "holders": 0, "sectors": 0,
        "dividends": 0, "hist": 0, "intraday": 0, "news": 0, "peers": 0, "bulk": 0,
    }
    today = _dt.date.today()

    def _rows(n=3000):
        return [
            {
                "date": (today - _dt.timedelta(days=n - 1 - i)).isoformat(),
                "open": 400.0 + i * 0.01, "high": 401.0 + i * 0.01,
                "low": 399.0 + i * 0.01, "close": 400.5 + i * 0.01, "volume": 1000,
            }
            for i in range(n)
        ]

    class _FMP:
        # Every method yields once. Without a real suspension point the first coroutine in
        # an `asyncio.gather` runs to COMPLETION before the second starts, so a "5
        # concurrent viewers" test measures 5 sequential ones and passes with the dedup
        # deleted. Verified by mutation: removing `_inflight` left that test green until
        # this landed.
        async def _yield(self):
            await asyncio.sleep(0)

        async def get_stock_price_quote(self, sym):
            await self._yield()
            calls["quote"] += 1
            return {
                "price": 512.0, "change": 2.5, "changePercentage": 0.49,
                "previousClose": 509.5, "yearHigh": 540.0, "yearLow": 410.0,
                "priceAvg50": 500.0, "marketCap": 5.2e11, "volume": 70_000_000,
                "avgVolume": 65_000_000,
            }

        async def get_company_profile(self, sym):
            await self._yield()
            calls["profile"] += 1
            # NOTE: a real profile carries `price`/`changes`. The section must not persist
            # them — `test_etf_tier2_never_persists_a_price` proves it does not.
            return {
                "companyName": "SPDR S&P 500 ETF Trust", "beta": 1.0,
                "averageVolume": 65_000_000, "lastDividend": 6.7,
                "website": "https://spdrs.com", "description": "Tracks the S&P 500.",
                "ipoDate": "1993-01-22", "marketCap": 5.2e11,
                "price": 512.0, "changes": 2.5,
            }

        async def get_etf_info(self, sym):
            await self._yield()
            calls["info"] += 1
            return {
                "expenseRatio": 0.0945, "nav": 511.9, "aum": 5.2e11,
                "holdingsCount": 503, "etfCompany": "State Street",
                "assetClass": "Equity", "inceptionDate": "1993-01-22",
                "domicile": "US", "indexTracked": "S&P 500",
                "sectorsList": [{"industry": "Technology", "exposure": 30.0}],
            }

        async def get_etf_holders(self, sym, limit=20):
            await self._yield()
            calls["holders"] += 1
            return [{"asset": "AAPL", "name": "Apple", "weightPercentage": 7.1}]

        async def get_etf_sector_weightings(self, sym):
            await self._yield()
            calls["sectors"] += 1
            return [{"sector": "Technology", "weightPercentage": 30.0}]

        async def get_dividend_history(self, sym, limit=20):
            await self._yield()
            calls["dividends"] += 1
            # 100 rows so the truncation guard below has something to measure.
            return [
                {"date": f"20{20 + i // 12:02d}-{i % 12 + 1:02d}-01",
                 "dividend": 1.5, "paymentDate": "2026-01-05", "frequency": "Quarterly"}
                for i in range(100)
            ]

        async def get_historical_prices(self, sym, f, t):
            await self._yield()
            calls["hist"] += 1
            return _rows()

        async def get_intraday_prices(self, *a, **k):
            await self._yield()
            calls["intraday"] += 1
            return [{"date": "2026-08-21 10:00:00", "open": 511, "high": 513,
                     "low": 510, "close": 512, "volume": 10}]

        async def get_stock_news(self, sym, limit=10):
            await self._yield()
            calls["news"] += 1
            return []

        async def get_stock_peers(self, sym):
            await self._yield()
            calls["peers"] += 1
            return []

        async def get_batch_quotes_bulk(self, syms):
            await self._yield()
            calls["bulk"] += 1
            return [{"symbol": s, "price": 100.0, "change": 1.0,
                     "changePercentage": 1.0} for s in syms]

    return _FMP(), calls


class _FakeCorporateActions:
    """The `svc.corporate_actions` seam (`corporate_actions_source`), serving a quarterly
    ex-dividend cadence.

    `/dividends` is outside the FMP licence, so the pay frequency is derived from ex-dates,
    and without this seam `corporate_actions_source(self)` falls through to the real
    singleton — two live FMP history calls per build (`dividend-adjusted` + `/full`), and a
    blocked build that silently read "—". Counted apart from the FMP fake's `calls`:
    production reaches it through its own service and cache, not `svc.fmp`.
    """

    def __init__(self):
        import datetime as _dt
        today = _dt.date.today()
        self.ex_dates = [(today - _dt.timedelta(days=30 + 91 * i)).isoformat()
                         for i in range(8)]
        self.calls = 0

    async def get_ex_dividend_dates(self, symbol, from_date=None, to_date=None):
        await asyncio.sleep(0)
        self.calls += 1
        return list(self.ex_dates)

    async def get_dividend_events(self, symbol, from_date=None, to_date=None):
        """The ETF screens read events (date + estimate); same counter, same dates."""
        from app.services.corporate_actions_service import AdjustmentEvent

        await asyncio.sleep(0)
        self.calls += 1
        # Four quarterly payments of $1.675 on $100 = the profile's lastDividend 6.7, so
        # the build takes FMP's figure (the normal path); the override has its own suite.
        return [AdjustmentEvent(d, 1 - 1.675 / 100.0, prev_close=100.0) for d in self.ex_dates]


def _etf_svc(monkeypatch):
    """An ETFService with no __init__ (no FMP/Supabase) and no Gemini."""
    from app.services import etf_service as M

    M._cache.clear()
    M._inflight.clear()
    svc = M.ETFService.__new__(M.ETFService)
    svc.fmp, calls = _fake_etf_fmp()
    svc.price = PriceFromFMPFake(svc.fmp)
    svc.corporate_actions = _FakeCorporateActions()

    async def _hook(self, **kw):
        return kw.get("fallback") or "A low-cost way to own the whole S&P 500."

    monkeypatch.setattr(M.ETFService, "_generate_hook_text", _hook)
    return svc, calls


@pytest.mark.asyncio
async def test_etf_browsing_every_range_shares_one_history_fetch(monkeypatch):
    """The headline saving, measured rather than asserted."""
    svc, calls = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch)

    for rng in ["1D", "1W", "3M", "6M", "1Y", "5Y", "ALL"]:
        await svc.get_etf_detail("QQQ", chart_range=rng)

    # The ETF's own history and the shared S&P series: one paged fetch each, not 7.
    # `_fetch_all_daily` stops after one page here because the fake returns < 5000 rows.
    assert calls["hist"] == 2, f"history fetched {calls['hist']}x, expected 2 (own + SPY)"
    assert calls["news"] == 0, "the dead news call is back — iOS never reads that field"
    for kind in ("profile", "info", "holders", "sectors"):
        assert calls[kind] == 1, f"{kind} fetched {calls[kind]}x, not once"
    # `/dividends` is outside the FMP licence: the fan-out stopped calling it on 2026-09-11
    # (it was refused by the entitlement pre-flight and logged a WARNING per cold build).
    assert calls["dividends"] == 0, "the unlicensed dividend feed is being called again"
    assert calls["quote"] == 1, f"quote fetched {calls['quote']}x, not once"
    assert calls["intraday"] == 2, "only 1D and 1W are genuinely sub-daily"

    total = sum(calls.values())
    assert total <= 14, f"expected <=14 FMP calls for a 7-range browse, got {total}: {calls}"


@pytest.mark.asyncio
async def test_etf_daily_and_aggregated_ranges_need_no_extra_fetch(monkeypatch):
    """3M/6M/1Y slice the shared history; 5Y/ALL aggregate it.

    Pre-fix, 5Y re-fetched ~9 years of bars and ALL re-ran the paged `_fetch_all_daily`.
    """
    svc, calls = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch)

    await svc.get_etf_detail("QQQ", chart_range="3M")
    baseline = dict(calls)

    for rng in ["6M", "1Y", "5Y", "ALL"]:
        resp = await svc.get_etf_detail("QQQ", chart_range=rng)
        assert resp.chart_data, f"{rng} produced no bars"

    assert calls == baseline, f"a daily/aggregated range hit FMP again: {baseline} -> {calls}"


@pytest.mark.asyncio
async def test_etf_range_pills_still_return_DIFFERENT_charts(monkeypatch):
    """The invariant migration 148 exists for, re-proved at the section level.

    Sharing sections across ranges must not resurrect the bug where the first range
    fetched won and every later pill silently returned it.
    """
    svc, _ = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch)

    three_m = await svc.get_etf_detail("SPY", chart_range="3M")
    one_y = await svc.get_etf_detail("SPY", chart_range="1Y")
    five_y = await svc.get_etf_detail("SPY", chart_range="5Y")

    assert len(three_m.chart_data) < len(one_y.chart_data), "3M and 1Y returned the same chart"
    # 5Y is weekly-aggregated, so it has FEWER bars than 1Y daily but spans further back.
    assert five_y.chart_data[0]["date"] < one_y.chart_data[0]["date"], (
        "5Y does not reach further back than 1Y"
    )


@pytest.mark.asyncio
async def test_etf_tier2_survives_a_restart_without_refetching_the_history(monkeypatch):
    """A redeploy must not re-pull the 1.1 MB — and must still serve a LIVE price."""
    from app.services import etf_service as M

    store: dict = {}
    svc, calls = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch, store)
    cold = await svc.get_etf_detail("QQQ", chart_range="3M")
    assert calls["hist"] == 2
    assert store, "nothing was persisted to tier 2"

    # A deploy: the in-process tier is gone, Supabase survives.
    M._cache.clear()
    M._inflight.clear()
    svc2, calls2 = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch, store)
    warm = await svc2.get_etf_detail("QQQ", chart_range="3M")

    assert calls2["hist"] == 0, "the history was re-fetched after a restart"
    assert calls2["info"] == 0, "the fundamentals were re-fetched after a restart"
    assert [p.model_dump() for p in warm.performance_periods] == \
        [p.model_dump() for p in cold.performance_periods]
    # ...and the price is still LIVE, because no persisted section carries one. This is
    # what makes `_refresh_volatile` unnecessary rather than merely fixed.
    assert calls2["quote"] >= 1
    assert warm.current_price > 0


@pytest.mark.asyncio
async def test_etf_intraday_chart_is_never_persisted(monkeypatch):
    """A 12h-old 5-minute series would paint yesterday's session under a live header."""
    svc, _ = _etf_svc(monkeypatch)
    store = _isolate_etf_tier2(monkeypatch)

    await svc.get_etf_detail("SPY", chart_range="1D")
    assert not [k for k in store if ":chart:1D:" in k], "an intraday chart was persisted"

    # Control: a daily range MUST persist, or the guard above proves nothing.
    await svc.get_etf_detail("SPY", chart_range="3M")
    assert [k for k in store if ":chart:3M:" in k], "no daily chart was persisted"


@pytest.mark.asyncio
async def test_etf_tier2_never_persists_a_price(monkeypatch):
    """The structural invariant that makes the whole design safe.

    `get_company_profile` returns `price` and `changes`; the fundamentals section stores a
    PROJECTION precisely so a 12-hour row cannot carry them. This is the guard that would
    have caught the stale-key-statistics bug before it shipped.
    """
    svc, _ = _etf_svc(monkeypatch)
    store = _isolate_etf_tier2(monkeypatch)

    for rng in ["1D", "3M", "5Y", "ALL"]:
        await svc.get_etf_detail("SPY", chart_range=rng)

    banned = {"price", "changes", "change", "changePercentage", "previousClose",
              "yearHigh", "yearLow", "priceAvg50", "dayHigh", "dayLow"}

    def _walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                assert k not in banned, f"tier-2 row {path} persists live-quote field {k!r}"
                _walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            # Chart bars legitimately hold OHLC under their own key names; only the
            # top-level chart payload is a list, and its rows are dated bars.
            for item in node[:5]:
                if isinstance(item, dict) and "date" in item:
                    continue
                _walk(item, f"{path}[]")

    for key, payload in store.items():
        if ":chart:" in key:
            continue   # dated OHLC bars, not a live quote
        _walk(payload, key)


@pytest.mark.asyncio
async def test_etf_a_priceless_build_recovers_the_last_close_and_never_ships_zero(monkeypatch):
    """A failed quote must not ship "$0.00" with HTTP 200 (and the 30-s slice then merged
    that zero over a live price). The build now recovers the last settled close from the
    history it already holds — the same fallback index/commodity/`get_etf_core` use — with
    the day's move computed from the two newest closes, or refuses with the typed upstream
    error when there is no history at all. Until 2026-09-17 this test PINNED the zero."""
    from app.services import etf_service as M

    svc, calls = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch)

    async def dead_quote(_sym):
        raise RuntimeError("FMP 429")

    svc.fmp.get_stock_price_quote = dead_quote
    resp = await svc.get_etf_detail("SPY", chart_range="3M")
    rows = [r for r in await svc.fmp.get_historical_prices("SPY", None, None) if r.get("close")]
    last, prev = rows[-1]["close"], rows[-2]["close"]
    assert resp.current_price == pytest.approx(last) and resp.current_price > 0
    assert resp.change_known is True
    assert resp.price_change == pytest.approx(round(last - prev, 6))
    # A recovered close is a real price, so the (30 s) detail slice may cache it; the
    # sections it DID get are cached too, so the retry is cheap.
    assert f"etf:fund:SPY" in M._cache


@pytest.mark.asyncio
async def test_etf_no_quote_and_no_history_is_a_typed_upstream_error_not_a_zero(monkeypatch):
    from app.integrations.fmp import FMPUnavailableException

    svc, calls = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch)

    async def dead_quote(_sym):
        raise RuntimeError("FMP 429")

    async def no_history(*a, **k):
        return []

    svc.fmp.get_stock_price_quote = dead_quote
    svc.fmp.get_historical_prices = no_history
    with pytest.raises(FMPUnavailableException):
        await svc.get_etf_detail("SPY", chart_range="3M")


@pytest.mark.asyncio
async def test_etf_a_single_close_is_a_price_but_not_a_days_move(monkeypatch):
    svc, calls = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch)

    async def dead_quote(_sym):
        raise RuntimeError("FMP 429")

    async def one_row(*a, **k):
        return [{"date": "2026-09-16", "close": 430.49, "open": 430, "high": 431,
                 "low": 429, "volume": 10}]

    svc.fmp.get_stock_price_quote = dead_quote
    svc.fmp.get_historical_prices = one_row
    resp = await svc.get_etf_detail("SPY", chart_range="3M")
    assert resp.current_price == pytest.approx(430.49)
    assert resp.change_known is False, "one close is not a day's move — iOS must render —"


@pytest.mark.asyncio
async def test_etf_concurrent_viewers_share_one_build(monkeypatch):
    """This service had no `_inflight` at all: N viewers of a cold SPY ran N fan-outs."""
    svc, calls = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch)

    await asyncio.gather(*[svc.get_etf_detail("QQQ", chart_range="3M") for _ in range(5)])
    assert calls["hist"] == 2, f"five concurrent viewers produced {calls['hist']} history fetches"
    assert calls["quote"] == 1


@pytest.mark.asyncio
async def test_etf_side_endpoints_reuse_the_detail_fundamentals(monkeypatch):
    """Opening the ETF screen and then its dividends/profile/holdings endpoints must cost
    ZERO extra FMP calls — they issue the identical requests the fan-out just made."""
    svc, calls = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch)
    # These three also keep their own finished-response caches, which read `self.supabase`.
    monkeypatch.setattr(type(svc), "_check_snapshot_cache", lambda self, s, c: None)
    monkeypatch.setattr(type(svc), "_upsert_snapshot_cache", lambda self, s, c, d: None)

    detail = await svc.get_etf_detail("SPY", chart_range="3M")
    baseline = dict(calls)

    divs = await svc.get_dividend_history("SPY")
    await svc.get_profile("SPY")
    await svc.get_holdings_risk("SPY")

    assert calls == baseline, f"a side endpoint re-fetched: {baseline} -> {calls}"
    # The per-payment feed is outside the FMP licence, so the shared section carries an
    # empty list and the endpoint derives ex-dividend DATES from the entitled history —
    # never by calling `get_dividend_history` (2026-09-11).
    assert calls["dividends"] == 0
    assert divs.symbol == "SPY"
    # ...and that derivation really ran, on BOTH screens, and they agree (the detail card
    # once said "Pays Quarterly" while this endpoint said "—").
    assert svc.corporate_actions.calls == 2
    assert detail.net_yield.pay_frequency == divs.pay_frequency == "Quarterly"
    # The derived trailing total agrees with the profile, so FMP's figure stands (the
    # override path lives in test_etf_derived_dividend_history.py).
    from app.services.etf_service import dividend_yield_from_profile
    assert detail.net_yield.dividend_yield == dividend_yield_from_profile(
        {"lastDividend": 6.7}, detail.current_price
    )[0]


@pytest.mark.asyncio
async def test_spy_is_its_own_benchmark_and_fetches_one_history(monkeypatch):
    """SPY's own history and the S&P benchmark series are the SAME series.

    `_get_history(symbol)` and `_get_spy_history()` write one cache key, so gathering them
    concurrently for SPY meant two simultaneous misses fetching identical data. Only
    visible on an intraday range, where `_get_chart` does not warm the key first.
    """
    svc, calls = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch)

    await svc.get_etf_detail("SPY", chart_range="1D")
    assert calls["hist"] == 1, (
        f"SPY fetched its own history {calls['hist']}x — the benchmark is the same series"
    )

    # Control: a normal ETF genuinely needs two distinct histories.
    svc2, calls2 = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch)
    await svc2.get_etf_detail("QQQ", chart_range="1D")
    assert calls2["hist"] == 2, "QQQ must fetch its own history AND the S&P benchmark"


@pytest.mark.asyncio
async def test_etf_inflight_leader_failure_does_not_strand_joiners():
    """`except Exception` does not catch CancelledError, and an unresolved future hangs
    every joiner for the life of the process. Same shape as the commodity guard."""
    from app.services import etf_service as M

    M._cache.clear()
    M._inflight.clear()
    svc = M.ETFService.__new__(M.ETFService)

    async def boom(symbol, chart_range="3M", interval=None):
        await asyncio.sleep(0.01)
        raise RuntimeError("upstream down")

    svc._build_etf_detail = boom

    results = await asyncio.gather(
        svc.get_etf_detail("SPY", "3M", None),
        svc.get_etf_detail("SPY", "3M", None),
        return_exceptions=True,
    )
    assert all(isinstance(r, Exception) for r in results), results
    # ...and the map is clean, so the next caller is not blocked by a dead entry.
    assert not M._inflight


@pytest.mark.asyncio
async def test_etf_quote_slice_costs_nothing_and_agrees_with_the_detail(monkeypatch):
    """The light slice is a PROJECTION of the cached build, not a second assembly path.

    Two consequences it has to prove: a poll costs zero extra FMP calls, and the two paths
    can never disagree about a number — which a parallel builder eventually would.
    """
    svc, calls = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch)

    full = await svc.get_etf_detail("QQQ", chart_range="3M")
    baseline = dict(calls)

    light = await svc.get_etf_quote("QQQ")
    assert calls == baseline, f"the quote slice hit FMP: {baseline} -> {calls}"

    assert light.symbol == full.symbol
    assert light.current_price == full.current_price
    assert light.price_change == full.price_change
    assert light.price_change_percent == full.price_change_percent
    assert light.market_status == full.market_status
    assert [g.model_dump() for g in light.key_statistics_groups] == \
        [g.model_dump() for g in full.key_statistics_groups]


@pytest.mark.asyncio
async def test_etf_quote_omits_bars_unless_a_range_was_asked_for(monkeypatch):
    """On a daily chart a 30-second refresh cannot move a bar, so the loop omits `range`
    and the response must not carry the chart at all."""
    svc, _ = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch)

    assert await svc.get_etf_quote("QQQ") == await svc.get_etf_quote("QQQ")
    assert (await svc.get_etf_quote("QQQ")).chart_data == []
    # ...but an intraday caller that asks for one gets it.
    assert (await svc.get_etf_quote("QQQ", chart_range="1D")).chart_data


def test_etf_quote_response_is_a_strict_subset_of_the_detail_shape():
    """Schema parity: the client decodes these with the DTOs it already has, so every
    shared field must keep the same name AND the same annotation. A rename here is a
    decode crash in production, not a test failure."""
    from app.schemas.etf import ETFDetailResponse, ETFQuoteResponse

    detail = ETFDetailResponse.model_fields
    for name, field in ETFQuoteResponse.model_fields.items():
        assert name in detail, f"{name} exists only on the quote slice"
        assert field.annotation == detail[name].annotation, (
            f"{name}: quote={field.annotation} but detail={detail[name].annotation}"
        )


# ── 25. Index: per-section caching ───────────────────────────────────
#
# Worst of the three by structure: the Supabase key carried range+interval over a payload
# whose only range-dependent field is `chart_data`, AND there was no in-memory tier for the
# assembled response at all — every request went to Supabase and then re-quoted FMP before
# it could answer. `get_index_constituents` returned a 503-row list, per range pill, for a
# single `len()`. Measured: ~32-36 FMP calls, ~10.5 MB of history, worst cold range 14.8 s.


def _isolate_index_tier2(monkeypatch, store=None):
    """Replace the Supabase tier with an in-process dict. See `_isolate_tier2`."""
    from app.services import index_service as M

    store = {} if store is None else store
    monkeypatch.setattr(
        M.IndexService, "_tier2_get",
        staticmethod(lambda sym, cat: store.get(f"{sym}:{cat}")),
    )
    monkeypatch.setattr(
        M.IndexService, "_tier2_put",
        staticmethod(lambda sym, cat, payload: store.__setitem__(f"{sym}:{cat}", payload)),
    )
    return store


def _fake_index_fmp():
    """A stand-in FMP client that counts calls by kind and serves plausible index data."""
    import datetime as _dt

    # `eod_window` counts the SHORT (<=10-day) EOD reads apart from the full history: since
    # 2026-12-21 the index screen reads its proxy fund's session Open / High / Low from a
    # 7-day EOD window (`stock_overview_service.session_ohl_for`, index-overview-01) — the
    # same split the commodity fake above made for the metal funds.
    calls = {"quote": 0, "hist": 0, "sectors": 0, "constituents": 0, "intraday": 0,
             "eod_window": 0}
    today = _dt.date.today()

    def _rows(n=4000):
        return [
            {
                "date": (today - _dt.timedelta(days=n - 1 - i)).isoformat(),
                "open": 4500.0 + i * 0.1, "high": 4510.0 + i * 0.1,
                "low": 4490.0 + i * 0.1, "close": 4500.0 + i * 0.1, "volume": 1_000_000,
            }
            for i in range(n)
        ]

    class _FMP:
        # See the ETF fake: without a real suspension point an `asyncio.gather` runs each
        # coroutine to completion in turn, and a concurrency test measures nothing.
        async def _yield(self):
            await asyncio.sleep(0)

        async def get_stock_price_quote(self, sym):
            await self._yield()
            calls["quote"] += 1
            return {
                "price": 6100.0, "change": 25.0, "changePercentage": 0.41,
                "previousClose": 6075.0, "open": 6080.0, "dayHigh": 6110.0,
                "dayLow": 6070.0, "volume": 2_500_000_000,
                "yearHigh": 6200.0, "yearLow": 4800.0,
            }

        async def get_historical_prices(self, sym, f, t):
            await self._yield()
            try:
                span = (_dt.date.fromisoformat(str(t)[:10])
                        - _dt.date.fromisoformat(str(f)[:10])).days
            except (TypeError, ValueError):
                span = None
            if span is not None and span <= 10:
                calls["eod_window"] += 1
                return _rows()
            calls["hist"] += 1
            return _rows()

        async def get_sector_performance(self):
            await self._yield()
            calls["sectors"] += 1
            return [{"sector": "Technology", "changesPercentage": 1.2}]

        async def get_index_constituents(self, sym):
            await self._yield()
            calls["constituents"] += 1
            return [{"symbol": f"T{i}"} for i in range(503)]

        async def get_intraday_prices(self, *a, **k):
            await self._yield()
            calls["intraday"] += 1
            return [{"date": "2026-08-21 10:00:00", "open": 6090, "high": 6100,
                     "low": 6085, "close": 6095, "volume": 1000}]

    return _FMP(), calls


def _index_svc(monkeypatch):
    """An IndexService with no __init__ (no FMP/Supabase) and no Gemini."""
    from app.services import index_service as M

    M._cache.clear()
    M._inflight.clear()
    svc = M.IndexService.__new__(M.IndexService)
    svc.fmp, calls = _fake_index_fmp()
    svc.price = PriceFromFMPFake(svc.fmp)
    # Sector performance moved off FMP — `sector-performance-snapshot` is 402 (Market
    # Performance is unpurchased) and it is now derived from the entitled screener. Route
    # it back at the same fake so this file's call-counting assertions still hold.
    monkeypatch.setattr(M, "get_market_movers_service",
                        lambda: MoversFromFMPFake(svc.fmp))

    # `_compute_index_pe_from_sectors` reads the shared `sector_benchmarks` table — real
    # Supabase I/O on the cold path, so the test would measure production's data.
    monkeypatch.setattr(M, "_compute_index_pe_from_sectors", lambda: 21.0)
    # Same table, same reason: the composite's sector count and its own 10-year average.
    monkeypatch.setattr(M, "_compute_index_pe_basis",
                        lambda: {"sectors": 11, "history": {"avg": 22.1, "years": 10,
                                                            "first_year": 2016,
                                                            "last_year": 2025}})
    # The constituents endpoints are outside the FMP licence, so `_get_constituent_count`
    # now consults the manifest and never calls them (2026-09-11). This file's
    # call-counting assertions describe the ENTITLED pipeline — caching, sharing, the
    # count-not-list store — so pretend the package is bought here;
    # tests/test_index_constituents_entitlement_quiet.py covers the unlicensed branch.
    monkeypatch.setattr(M, "is_entitled", lambda path: True)

    async def _stories(self, **kw):
        return ("sector story", "macro story", [])

    monkeypatch.setattr(M.IndexService, "_generate_ai_stories", _stories)
    # Pin the session clock where `session_ohl_for` reads it (and where the index builds its
    # OHL cache key): today, regular hours, so the fake's EOD row (dated today) IS the
    # session's row and no extra 5-minute read depends on the wall clock.
    import datetime as _dt
    from app.services import stock_overview_service as _sos

    monkeypatch.setattr(_sos, "session_trading_date", lambda now=None: _dt.date.today())
    monkeypatch.setattr(_sos, "session_phase", lambda now=None: _sos.SESSION_REGULAR)
    return svc, calls


@pytest.mark.asyncio
async def test_index_browsing_every_range_shares_one_history_fetch(monkeypatch):
    """The headline saving, measured rather than asserted."""
    svc, calls = _index_svc(monkeypatch)
    _isolate_index_tier2(monkeypatch)

    for rng in ["1D", "1W", "3M", "6M", "1Y", "5Y", "ALL"]:
        await svc.get_index_detail("^GSPC", chart_range=rng)

    assert calls["hist"] == 1, f"history fetched {calls['hist']}x, not once"
    assert calls["quote"] == 1, f"quote fetched {calls['quote']}x, not once"
    assert calls["sectors"] == 1, "the GLOBAL sector list was re-fetched per range"
    assert calls["constituents"] == 1, "the 503-row constituent list was re-fetched per range"
    assert calls["intraday"] == 2, "only 1D and 1W are genuinely sub-daily"

    total = sum(calls.values())
    assert total <= 7, f"expected <=7 FMP calls for a 7-range browse, got {total}: {calls}"


@pytest.mark.asyncio
async def test_index_daily_and_aggregated_ranges_need_no_extra_fetch(monkeypatch):
    """3M/6M/1Y slice the shared history; 5Y/ALL aggregate it."""
    svc, calls = _index_svc(monkeypatch)
    _isolate_index_tier2(monkeypatch)

    await svc.get_index_detail("^GSPC", chart_range="3M")
    baseline = dict(calls)

    for rng in ["6M", "1Y", "5Y", "ALL"]:
        resp = await svc.get_index_detail("^GSPC", chart_range=rng)
        assert resp.chart_data, f"{rng} produced no bars"

    assert calls == baseline, f"a daily/aggregated range hit FMP again: {baseline} -> {calls}"


@pytest.mark.asyncio
async def test_index_range_pills_still_return_DIFFERENT_charts(monkeypatch):
    """Sharing sections across ranges must not resurrect the bug where the first range
    fetched won and every later pill silently returned it."""
    svc, _ = _index_svc(monkeypatch)
    _isolate_index_tier2(monkeypatch)

    three_m = await svc.get_index_detail("^GSPC", chart_range="3M")
    one_y = await svc.get_index_detail("^GSPC", chart_range="1Y")
    five_y = await svc.get_index_detail("^GSPC", chart_range="5Y")

    assert len(three_m.chart_data) < len(one_y.chart_data), "3M and 1Y returned the same chart"
    assert five_y.chart_data[0].date < one_y.chart_data[0].date, "5Y does not reach further back"


@pytest.mark.asyncio
async def test_index_tier2_survives_a_restart_without_refetching_the_history(monkeypatch):
    """A redeploy must not re-pull the history — and must still serve a LIVE level."""
    from app.services import index_service as M

    store: dict = {}
    svc, calls = _index_svc(monkeypatch)
    _isolate_index_tier2(monkeypatch, store)
    cold = await svc.get_index_detail("^GSPC", chart_range="3M")
    assert calls["hist"] == 1
    assert store, "nothing was persisted to tier 2"

    M._cache.clear()
    M._inflight.clear()
    svc2, calls2 = _index_svc(monkeypatch)
    _isolate_index_tier2(monkeypatch, store)
    warm = await svc2.get_index_detail("^GSPC", chart_range="3M")

    assert calls2["hist"] == 0, "the history was re-fetched after a restart"
    assert calls2["constituents"] == 0, "the constituent list was re-fetched after a restart"
    assert [p.model_dump() for p in warm.performance_periods] == \
        [p.model_dump() for p in cold.performance_periods]
    assert calls2["quote"] >= 1
    assert warm.current_price > 0


@pytest.mark.asyncio
async def test_index_intraday_chart_is_never_persisted(monkeypatch):
    """A 12h-old 5-minute series would paint yesterday's session under a live header."""
    svc, _ = _index_svc(monkeypatch)
    store = _isolate_index_tier2(monkeypatch)

    await svc.get_index_detail("^GSPC", chart_range="1D")
    assert not [k for k in store if ":chart:1D:" in k], "an intraday chart was persisted"

    await svc.get_index_detail("^GSPC", chart_range="3M")
    assert [k for k in store if ":chart:3M:" in k], "no daily chart was persisted"


@pytest.mark.asyncio
async def test_index_tier2_never_persists_a_price(monkeypatch):
    """The structural invariant. Open / Previous Close / Day High / Day Low / 52-Week
    High-Low / Volume are quote-derived — exactly the rows `_refresh_volatile` had to
    re-quote — and none of them may reach a 12-hour row."""
    svc, _ = _index_svc(monkeypatch)
    store = _isolate_index_tier2(monkeypatch)

    for rng in ["1D", "3M", "5Y", "ALL"]:
        await svc.get_index_detail("^GSPC", chart_range=rng)

    banned = {"price", "change", "changePercentage", "previousClose", "open",
              "dayHigh", "dayLow", "yearHigh", "yearLow"}

    def _walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                assert k not in banned, f"tier-2 row {path} persists live-quote field {k!r}"
                _walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for item in node[:5]:
                if isinstance(item, dict) and "date" in item:
                    continue
                _walk(item, f"{path}[]")

    for key, payload in store.items():
        if ":chart:" in key:
            continue   # dated OHLC bars, not a live quote
        _walk(payload, key)


@pytest.mark.asyncio
async def test_index_constituent_count_is_stored_not_the_list(monkeypatch):
    """503 rows are fetched for a single `len()`. Tier 2 must hold the integer."""
    svc, _ = _index_svc(monkeypatch)
    store = _isolate_index_tier2(monkeypatch)

    resp = await svc.get_index_detail("^GSPC", chart_range="3M")
    assert resp.index_profile.number_of_constituents == 503

    row = store.get("^GSPC:constituents")
    assert row == {"count": 503}, f"the whole membership list was persisted: {str(row)[:120]}"


@pytest.mark.asyncio
async def test_index_empty_constituents_falls_back_without_pinning_zero(monkeypatch):
    """A failed constituents call must not pin "0 constituents" on the profile for 12h."""
    svc, _ = _index_svc(monkeypatch)
    store = _isolate_index_tier2(monkeypatch)

    async def none_at_all(_sym):
        return []

    svc.fmp.get_index_constituents = none_at_all
    count = await svc._get_constituent_count("^GSPC", fallback=500)
    assert count == 500, "the static profile fallback was not used"
    assert "^GSPC:constituents" not in store, "a zero count was persisted"


@pytest.mark.asyncio
async def test_index_concurrent_viewers_share_one_build(monkeypatch):
    """This service had no `_inflight` at all: N viewers of a cold ^GSPC ran N fan-outs."""
    svc, calls = _index_svc(monkeypatch)
    _isolate_index_tier2(monkeypatch)

    await asyncio.gather(*[svc.get_index_detail("^GSPC", chart_range="3M") for _ in range(5)])
    assert calls["hist"] == 1, f"five concurrent viewers produced {calls['hist']} history fetches"
    assert calls["constituents"] == 1


@pytest.mark.asyncio
async def test_index_a_dead_quote_recovers_the_settled_close_instead_of_zero(monkeypatch):
    """This used to assert `current_price == 0` and merely refuse to CACHE it — i.e. the
    $0.00 was still RETURNED, just freshly recomputed each time. `_build_index_detail`
    now recovers the last settled close from the history it already holds, matching
    `commodity_service`, so there is no zero to decline to cache."""
    from app.services import index_service as M

    svc, _ = _index_svc(monkeypatch)
    _isolate_index_tier2(monkeypatch)

    async def dead_quote(_sym):
        raise RuntimeError("FMP 429")

    svc.fmp.get_stock_price_quote = dead_quote
    resp = await svc.get_index_detail("^GSPC", chart_range="3M")

    # The fake's history is 4000 rows ending at 4500.0 + 3999*0.1.
    assert resp.current_price == pytest.approx(4899.9), (
        "a dead quote should surface the last settled close, not a zero and not the "
        "start of the history"
    )
    assert resp.current_price > 0
    # A real settled close is legitimately cacheable — the gate only rejects a zero.
    assert "idx:derived:^GSPC" in M._cache


@pytest.mark.asyncio
async def test_index_with_neither_quote_nor_history_raises_and_caches_nothing(monkeypatch):
    """The residual of the case above: nothing to recover FROM. It must fail loudly with
    the typed upstream error rather than paint $0.00 under a live "market open" badge —
    and it must leave no assembled build behind for the next caller to be served."""
    from app.services import index_service as M
    from app.integrations.fmp import FMPUnavailableException

    svc, _ = _index_svc(monkeypatch)
    _isolate_index_tier2(monkeypatch)

    async def dead_quote(_sym):
        raise RuntimeError("FMP 429")

    async def dead_hist(_sym, _f, _t):
        raise RuntimeError("FMP 402 Restricted Endpoint")

    svc.fmp.get_stock_price_quote = dead_quote
    svc.fmp.get_historical_prices = dead_hist

    with pytest.raises(FMPUnavailableException):
        await svc.get_index_detail("^GSPC", chart_range="3M")

    assert not [k for k in M._cache if k.startswith("^GSPC_3M")], (
        "a build that could not be priced was cached"
    )
    assert not M._inflight, "the in-flight entry was stranded by the raise"


@pytest.mark.asyncio
async def test_index_sector_performance_is_shared_across_indices(monkeypatch):
    """`get_sector_performance()` takes no symbol — the same global list serves all three
    indices, so it must be keyed on NOTHING, not on the symbol.

    Worth more than one call: when FMP's dedicated endpoint is unavailable the client falls
    back to `_sector_perf_from_etfs`, which is one batch quote plus eleven historical calls.
    """
    svc, calls = _index_svc(monkeypatch)
    _isolate_index_tier2(monkeypatch)

    for sym in ["^GSPC", "^IXIC", "^DJI"]:
        await svc.get_index_detail(sym, chart_range="3M")

    assert calls["sectors"] == 1, (
        f"three indices produced {calls['sectors']} sector-performance fetches — "
        f"the key is symbol-scoped again"
    )
    # Control: the per-symbol sections genuinely are per-symbol.
    assert calls["hist"] == 3
    assert calls["constituents"] == 3


@pytest.mark.asyncio
async def test_index_quote_slice_costs_nothing_and_agrees_with_the_detail(monkeypatch):
    """The light slice is a PROJECTION of the cached build, not a second assembly path."""
    svc, calls = _index_svc(monkeypatch)
    _isolate_index_tier2(monkeypatch)

    full = await svc.get_index_detail("^GSPC", chart_range="3M")
    baseline = dict(calls)

    light = await svc.get_index_quote("^GSPC")
    assert calls == baseline, f"the quote slice hit FMP: {baseline} -> {calls}"

    assert light.symbol == full.symbol
    assert light.current_price == full.current_price
    assert light.price_change == full.price_change
    assert light.price_change_percent == full.price_change_percent
    assert light.market_status == full.market_status
    assert [g.model_dump() for g in light.key_statistics_groups] == \
        [g.model_dump() for g in full.key_statistics_groups]
    # ...and no bars unless a range was asked for.
    assert light.chart_data == []
    assert (await svc.get_index_quote("^GSPC", chart_range="1D")).chart_data


def test_index_quote_response_is_a_strict_subset_of_the_detail_shape():
    """Schema parity: the client decodes these with DTOs it already has, so every shared
    field must keep the same name AND annotation. A rename is a production decode crash."""
    from app.schemas.index import IndexDetailResponse, IndexQuoteResponse

    detail = IndexDetailResponse.model_fields
    for name, field in IndexQuoteResponse.model_fields.items():
        assert name in detail, f"{name} exists only on the quote slice"
        assert field.annotation == detail[name].annotation, (
            f"{name}: quote={field.annotation} but detail={detail[name].annotation}"
        )


# ── 26. Tier-2 rows written by a PREVIOUS schema ─────────────────────
#
# A persisted section is JSON the last deploy wrote. It can be missing a field this deploy
# requires, and `Model(**row)` would then raise out of the middle of the build and 500 the
# whole screen — for up to 12 hours, for every viewer of that symbol, with no self-heal
# short of the TTL expiring. Degrade loudly instead.


@pytest.mark.asyncio
async def test_etf_a_stale_derived_row_degrades_instead_of_500ing(monkeypatch):
    svc, _ = _etf_svc(monkeypatch)
    store = _isolate_etf_tier2(monkeypatch)

    # A row from an older schema: `performance_periods` entries missing required fields,
    # and a benchmark summary that lost one too.
    store["QQQ:derived"] = {
        "performance_periods": [
            {"label": "1Y"},                       # missing change_percent
            "not-a-dict",                          # not even a row
        ],
        "benchmark_summary": {"benchmark_name": "S&P 500"},   # missing the numbers
        # `sma_50` is the section's payload version: WITHOUT it the row is a miss and gets
        # rebuilt (tests/test_etf_sma50_from_history.py); WITH it, this test still
        # exercises the re-validation path it was written for. Since 2026-12-22 the ET
        # year its YTD was computed for is a second version key (a missing or other year
        # is a miss too: tests/test_overview_final_2026_12_22_etf.py).
        "sma_50": 123.0,
        "ytd_et_year": datetime.now(ZoneInfo("America/New_York")).year,
    }

    resp = await svc.get_etf_detail("QQQ", chart_range="3M")
    # The screen still renders, with the unusable sections dropped rather than fabricated.
    assert resp.current_price > 0
    assert resp.performance_periods == []
    assert resp.benchmark_summary is None


@pytest.mark.asyncio
async def test_etf_a_valid_derived_row_is_still_used(monkeypatch):
    """Anti-vacuity control for the test above: a well-formed row must survive."""
    svc, _ = _etf_svc(monkeypatch)
    store = _isolate_etf_tier2(monkeypatch)

    cold = await svc.get_etf_detail("QQQ", chart_range="3M")
    assert cold.performance_periods, "the control has nothing to prove"

    from app.services import etf_service as M
    M._cache.clear()
    M._inflight.clear()
    svc2, _ = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch, store)
    warm = await svc2.get_etf_detail("QQQ", chart_range="3M")
    assert [p.model_dump() for p in warm.performance_periods] == \
        [p.model_dump() for p in cold.performance_periods]


@pytest.mark.asyncio
async def test_etf_a_tier2_chart_row_without_a_usable_close_is_rebuilt(monkeypatch):
    """iOS declares `close` non-optional on every chart point, so ONE bad row fails the
    whole screen's decode. Filter on the way out, not only on the way in."""
    svc, calls = _etf_svc(monkeypatch)
    store = _isolate_etf_tier2(monkeypatch)

    store["QQQ:chart:3M:daily"] = [
        {"date": "2026-01-01", "close": None},
        {"date": "2026-01-02"},
        {"date": "2026-01-03", "close": float("nan")},
        {"date": "2026-01-04", "close": 0},
    ]
    resp = await svc.get_etf_detail("QQQ", chart_range="3M")
    assert resp.chart_data, "the poisoned row was served instead of rebuilding"
    for bar in resp.chart_data:
        assert isinstance(bar["close"], (int, float)) and bar["close"] > 0

    # Control: a well-formed persisted chart IS served, without touching FMP.
    from app.services import etf_service as M
    M._cache.clear()
    M._inflight.clear()
    svc2, calls2 = _etf_svc(monkeypatch)
    _isolate_etf_tier2(monkeypatch, store)
    warm = await svc2.get_etf_detail("QQQ", chart_range="3M")
    assert warm.chart_data
    assert calls2["hist"] == 0, "a valid persisted chart still triggered a history fetch"


@pytest.mark.asyncio
async def test_index_a_stale_derived_row_degrades_instead_of_500ing(monkeypatch):
    """Index reads its derived bundle with `.get()`, so a missing key must become a
    missing value, never an exception."""
    svc, _ = _index_svc(monkeypatch)
    store = _isolate_index_tier2(monkeypatch)

    # Every other key absent. The bundle names the ET year its YTD was computed for
    # (2026-12-22, backend-assets-2): without `ytd_et_year` a row is a MISS and is
    # rebuilt, so the partial row must carry this year to reach the `.get()` reads.
    from datetime import datetime as _datetime

    from app.utils.market_hours import ET as _ET

    store["^GSPC:derived"] = {"avg_50": 6000.0, "ytd_et_year": _datetime.now(_ET).year}

    resp = await svc.get_index_detail("^GSPC", chart_range="3M")
    assert resp.current_price > 0
    # The performance card degrades to empty rather than fabricating zeros.
    assert all(p.change_percent is None for p in resp.performance_periods) or \
        resp.performance_periods == []


@pytest.mark.asyncio
async def test_index_a_stale_constituents_row_does_not_break_the_profile(monkeypatch):
    """A row from before the count-only change could hold anything."""
    svc, _ = _index_svc(monkeypatch)
    store = _isolate_index_tier2(monkeypatch)

    store["^GSPC:constituents"] = {"rows": [{"symbol": "AAPL"}]}   # no `count`
    resp = await svc.get_index_detail("^GSPC", chart_range="3M")
    # Falls through to a live fetch rather than rendering "0 constituents".
    assert resp.index_profile.number_of_constituents == 503


# ── 21. "How X Makes Money": the composition must be REPORTED, not derived ─────
#
# A tester asked why LMT's Op. Expense was negative and showed "0%". The negative was
# genuine FMP data, but checking it exposed the real defect: iOS derived Net Profit as
# `totalRevenue - (costOfSales + operatingExpense + tax)`, which omits interest expense
# and every non-operating item. Across 12 large caps sampled live, 9 were off by >10% and
# two INVERTED the sign of profitability — Ford rendered +$6.2bn in a year it lost $8.2bn.
#
# These are brace-bounded and scan STRIPPED source, because the fix is documented by
# comments that quote the very expressions being forbidden.

_REV_MODELS = "Models/RevenueBreakdownModels.swift"


def test_net_profit_comes_from_the_backend_not_a_residual():
    """`revenue - costs` is operating profit after tax wearing a "Net Profit" label."""
    code = _swift_code(_IOS / _REV_MODELS)
    body = _func_body(code, "var netProfit: Double")
    assert "reportedNetIncome" in body, \
        "netProfit no longer reads the reported bottom line — the residual is back"
    # The residual may survive ONLY as the nil fallback, never as the sole expression.
    assert "if let reportedNetIncome" in body, \
        "the reported value must take precedence, not be a fallback"


def test_percentages_divide_by_reported_revenue():
    """The segment sum is not revenue (LMT: 74.4B of segments vs 75.06B reported), so
    dividing by it ran every percentage on the card high."""
    code = _swift_code(_IOS / _REV_MODELS)
    basis = _func_body(code, "var revenueBasis: Double")
    assert "reportedRevenue" in basis
    legend = _swift_code(_IOS / "Views" / "Molecules" / "RevenueBreakdownLegendView.swift")
    assert "of: data.revenueBasis" in legend, "the legend divides by the segment sum again"
    assert "of: data.totalRevenue" not in legend


def test_cost_percentage_keeps_its_sign_and_does_not_floor_to_zero():
    """`abs()` reported a credit as a positive share of revenue, and `%.0f` printed "0%"
    beside a non-zero amount — which is literally what was reported."""
    code = _swift_code(_IOS / _REV_MODELS)
    # ⚠️ Scope to CostItem FIRST. `RevenueSource` declares an identically-signed
    # `percentage(of:)`, and it is the earlier one in the file — bounding straight to the
    # signature silently asserted against the wrong type, which a mutation caught.
    cost_item = _func_body(code, "struct CostItem: Identifiable")
    pct = _func_body(cost_item, "func percentage(of total: Double) -> Double")
    assert "abs(" not in pct, "the sign is being stripped again"

    share = _func_body(_func_body(code, "enum PercentShare"),
                       "static func string(_ pct: Double) -> String")
    assert "0.05" in share and "<0.1%" in share, \
        "the sub-0.1% floor is gone; small shares will claim 0% again"


def test_a_negative_cost_is_relabelled_as_a_credit():
    """FMP reports LMT's operatingExpenses as -112M and Ford's tax as -3.67B. A negative
    cost is income; the legend, the percentage and the bar must agree about that."""
    code = _swift_code(_IOS / _REV_MODELS)
    body = _func_body(code, "private func costLine(")
    assert "isCredit: true" in body and "value < 0" in body
    for label in ("Other Operating Income", "Tax Benefit"):
        assert label in code, f"credit label {label!r} is gone"


def test_cost_bar_is_driven_by_the_same_items_as_the_legend():
    """The bar used three hardcoded lines with `max(h, 0)`, so a credit vanished from the
    chart while the legend still printed it — one number, three readings."""
    chart = _swift_code(_IOS / "Views" / "Molecules" / "RevenueBreakdownChartView.swift")
    body = _func_body(chart, "private func costWaterfallBar(")
    # `waterfallItems` since 2026-09-17: the legend's `costItems` plus, for a gross segment
    # stack, the intersegment-eliminations bridge step in front of them. Same items as the
    # legend, in the same order — pinned by tests/test_ios_revenue_reconciliation.py.
    assert "data.waterfallItems" in body, "the bar hardcodes its segments again"
    assert "!$0.isCredit" in body, "a credit is being drawn as a cost"
    models = _swift_code(_IOS / _REV_MODELS)
    assert "+ costItems" in _func_body(models, "var waterfallItems: [CostItem]")


def test_legend_column_header_flips_to_loss_with_the_row_beneath_it():
    """PLUG (TestFlight, build 1.0 (8)): the right column was headed "Costs & Profit" over
    a "Net Loss -1.6B" row. The heading now derives from the same sign as that row."""
    code = _swift_code(_IOS / _REV_MODELS)
    body = _func_body(code, "var costsColumnTitle: String")
    import re as _re
    assert _re.search(r'isProfit\s*\?\s*"Costs & Profit"\s*:\s*"Costs & Loss"', body), body
    assert "costsExceedRevenue" not in body, "the residual can disagree in sign with the row"
    legend = _swift_code(_IOS / "Views" / "Molecules" / "RevenueBreakdownLegendView.swift")
    assert 'Text("Costs & Profit")' not in legend, "the literal is back"
    assert "Text(data.costsColumnTitle)" in legend


def test_revenue_composition_scan_is_not_vacuous():
    """Mutation-tested by hand on 2026-08-25: each asserted token was removed from its
    declaration, the matching test was watched to FAIL, and the file restored."""
    code = _swift_code(_IOS / _REV_MODELS)
    assert len(_func_body(code, "var costsColumnTitle: String")) < len(code) / 4
    # Comment stripping is load-bearing here — the file explains the old expression.
    raw = (_IOS / _REV_MODELS).read_text()
    assert "netRevenue - totalCosts" in raw, \
        "the fallback residual expression is gone from the file; this control is moot"
    # ...and the brace-bounding must really bound.
    assert len(_func_body(code, "var netProfit: Double")) < len(code) / 4
    # A body that genuinely lacks a token must not report it.
    assert "reportedNetIncome" not in _func_body(code, "var isProfit: Bool")


# ── 26. A 52-week label must describe a 52-week window ───────────────────────
#
# `crypto_service` fell back to CoinGecko's ALL-TIME ath/atl when the daily history
# was empty. FMP has 402'd every `…USD` pair since 2026-09-03, so "empty" became the
# only state, and BTC's detail screen shipped "52-Week Low $67.81" — Bitcoin's 2013
# all-time low — with "From 52W Low +115,804.73%" beside it. Fabricated financial
# data, invisible to the suite because both branches return a well-formed float.

def _btc_stats(**kw):
    from app.services.crypto_service import CryptoService

    base = dict(
        price=78_595.0, market_cap=1.5e12, volume=3e10, avg_volume=3e10,
        day_high=79_000.0, day_low=77_000.0,
        year_high=None, year_low=None,
        circulating_supply=1.98e7, total_supply=1.98e7, max_supply=2.1e7,
        fdv=1.6e12, symbol="BTC",
        # Required (no default): a default of True is fail-OPEN and would let a dropped
        # thread silently restore the fabricated "No Cap" — see
        # `test_crypto_max_supply_tristate.py`.
        max_supply_known=True,
    )
    base.update(kw)
    return CryptoService.__new__(CryptoService)._build_key_statistics(**base)[2].statistics


def test_an_underivable_52_week_window_renders_em_dashes_not_a_number():
    rows = {s.label: s.value for s in _btc_stats()}
    # Anti-vacuity: prove we are looking at the 52-week column at all.
    assert "52-Week High" in rows and "From 52W Low" in rows, "scan drifted off column 3"
    for label, value in rows.items():
        assert value == "—", f"{label} fabricated {value!r} from a window we never measured"


def test_the_all_time_fallback_is_gone_from_the_source():
    """The values above can only be honest if nothing re-supplies ath/atl upstream."""
    import inspect
    from app.services import crypto_service

    src = inspect.getsource(crypto_service)
    code = "\n".join(
        line for line in src.splitlines() if not line.strip().startswith("#")
    )
    assert '_usd("ath")' not in code, "the all-time-high fallback is back"
    assert '_usd("atl")' not in code, "the all-time-low fallback is back — this is the BTC $67.81 bug"


def test_a_real_52_week_window_still_computes():
    """The guard must not have flattened the healthy path to em-dashes."""
    rows = {s.label: s.value for s in _btc_stats(year_high=100_000.0, year_low=50_000.0)}
    assert rows["52-Week High"] == "$100,000.00"
    assert rows["52-Week Low"] == "$50,000.00"
    assert rows["52-Week % Range"] == "100.00%"
    assert rows["From 52W High"].startswith("-") and rows["From 52W Low"].startswith("+")


@pytest.mark.parametrize("hi,lo", [(None, 50_000.0), (100_000.0, None), (0.0, 0.0), (100_000.0, 0.0)])
def test_a_half_known_or_zero_band_never_divides(hi, lo):
    """`None > 0` raises and `x / 0` raises — either would 500 the whole screen."""
    rows = {s.label: s.value for s in _btc_stats(year_high=hi, year_low=lo)}
    assert rows["52-Week % Range"] == "—"
    if not lo:
        assert rows["From 52W Low"] == "—"
    if not hi:
        assert rows["From 52W High"] == "—"


# ── 27. An index with no data must fail loudly, not paint $0.00 ──────────────
#
# `get_index_core` refused a zero price and `get_index_detail` refused to CACHE a
# priceless build, but nothing stopped `_build_index_detail` RETURNING one: all 12
# quote reads default to 0, so every `^` symbol shipped a 200 carrying
# `current_price=0.0 / +0.00%` beside a `market_status` of "open". Runtime-verified
# as the steady state, not a rare failure. `commodity_service` already had the
# recover-or-raise; this is index catching up.

def _index_svc_stubbed(quote, history):
    """A real IndexService with only its fan-out stubbed — the code under test is live."""
    from app.services import index_service as M

    M._cache.clear()
    M._inflight.clear()
    svc = M.IndexService.__new__(M.IndexService)

    async def _quote(symbol): return quote
    async def _hist(symbol): return history
    async def _chart(symbol, chart_range, interval): return []
    async def _sector(): return []
    async def _const(symbol, fallback=0): return fallback
    async def _derived(symbol): return {}
    async def _pe(): return 0
    async def _pe_basis(): return {}

    # Step 7's AI stories are a fan-out leg too, and the only one that survived: it reads
    # the `index_cache` tier-2 row and the macro cache from SUPABASE, then spawns a
    # background Gemini refresh. Every test below that got past the price recovery made a
    # live Supabase call (blocked by the hermeticity guard, swallowed by `_tier2_get`), and
    # left `^GSPC` stuck in the module-global `_ai_refresh_inflight`. Stubbing the narrowest
    # thing that touches the network keeps `_build_snapshots`' own logic live.
    async def _stories(**_kw): return ("", "", [])

    svc._get_quote, svc._get_history, svc._get_chart = _quote, _hist, _chart
    svc._get_sector_performance, svc._get_constituent_count = _sector, _const
    svc._get_derived, svc._get_pe, svc._get_pe_basis = _derived, _pe, _pe_basis
    svc._generate_ai_stories = _stories
    return svc


def _build_index_stub(quote, history, symbol="^GSPC"):
    return asyncio.run(
        _index_svc_stubbed(quote, history)._build_index_detail(symbol, chart_range="3M", interval=None)
    )


def test_a_blocked_index_raises_instead_of_shipping_zero():
    from app.integrations.fmp import FMPUnavailableException

    with pytest.raises(FMPUnavailableException) as ei:
        _build_index_stub({}, [])            # what price_service returns for every `^` symbol
    assert "^GSPC" in str(ei.value)


def test_a_dead_quote_recovers_the_last_settled_close():
    """`_fetch_all_daily` is OLDEST-first, so the newest close is the LAST row. Reading
    from the wrong end would silently serve a price from the start of the history."""
    r = _build_index_stub({}, [
        {"date": "2026-09-02", "close": 6500.0},
        {"date": "2026-09-03", "close": 6600.0},
        {"date": "2026-09-04", "close": 6650.0},   # <- newest
    ])
    assert r.current_price == 6650.0, "picked the wrong end of an oldest-first history"
    assert r.price_change == pytest.approx(50.0)


def test_a_healthy_quote_is_untouched_by_the_recovery_path():
    r = _build_index_stub({"price": 6650.0, "change": 50.0, "changePercentage": 0.76},
               [{"date": "2026-09-04", "close": 1.0}])
    assert r.current_price == 6650.0 and r.price_change == pytest.approx(50.0)
    assert r.price_change_percent == pytest.approx(0.76)


@pytest.mark.parametrize("rows", [
    [],                                                  # nothing at all
    [{"date": "2026-09-04", "close": 0.0}],              # a zero close is not a price
    [{"date": "2026-09-04", "close": float("nan")}],     # NaN is truthy — `or 0` misses it
    [{"date": "2026-09-04", "close": float("inf")}],
    [{"date": "2026-09-04", "close": -12.0}],            # negative close
    ["not-a-dict", None],                                # malformed upstream rows
])
def test_unusable_history_raises_rather_than_recovering_junk(rows):
    from app.integrations.fmp import FMPUnavailableException

    with pytest.raises(FMPUnavailableException):
        _build_index_stub({}, rows)


def test_a_single_usable_close_recovers_without_a_change():
    """One row means a level but no delta — the delta must stay 0, not be invented."""
    r = _build_index_stub({}, [{"date": "2026-09-04", "close": 6650.0}])
    assert r.current_price == 6650.0
    assert r.price_change == 0 and r.price_change_percent == 0


def test_index_core_raises_the_typed_upstream_error_not_a_bare_value_error():
    """A bare ValueError classified as REPORT_GENERATION_FAILED — a 500-class code
    meaning "we broke", for a case that is really "the upstream has nothing"."""
    from app.api.error_response import classify_exception
    from app.integrations.fmp import FMPUnavailableException

    code, _ = classify_exception(FMPUnavailableException("index core has no usable price"))
    assert code.value == "FMP_UNAVAILABLE"
    assert classify_exception(ValueError("x"))[0].value == "REPORT_GENERATION_FAILED"

    import inspect
    from app.services import index_service

    src = "\n".join(
        l for l in inspect.getsource(index_service.IndexService.get_index_core).splitlines()
        if not l.strip().startswith("#")
    )
    assert "FMPUnavailableException(" in src, "index core no longer raises the typed error"
    assert "raise ValueError(" not in src, "the bare ValueError is back"
