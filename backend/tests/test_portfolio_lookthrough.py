"""ETF look-through for Portfolio Insights (owner 2026-12-10: "Yes, look through").

Covers `app/services/portfolio_lookthrough.py` (parse / split / renormalise / overlap /
tail / rollup / the budgeted reader), `ETFService.get_fund_composition` (never raises; FMP
call counts warm = 0 and cold = 4; the 7-day row never reaches the shared key; the
shared `_fundamentals_inflight`; the both-legs-empty bundle never persisted; at most two
cold builds at once) and the v2 wiring in `portfolio_insights_service` (partial status,
the per-answer fund cap, a single looked-through fund is scored, the switch off reads no
fund and answers v1 byte for byte, the ETF asset-type heal). Hermetic: every FMP /
Supabase leg is a fake.
"""

import asyncio
import json
import logging
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import app.services.etf_service as es
import app.services.portfolio_insights_service as pis
from app.config import settings
from app.schemas.tracking import PortfolioHoldingResponse, PortfolioInsightsResponse
from app.services import portfolio_breadth as b
from app.services import portfolio_lookthrough as lt

T, F, E, H = "Technology", "Financial Services", "Energy", "Healthcare"

# ── Fixtures and builders ────────────────────────────────────────────────────────────────

VOO_HOLDERS = [
    ("AAPL", "Apple Inc.", 7.0), ("MSFT", "Microsoft Corp", 6.5), ("NVDA", "NVIDIA Corp", 6.0),
    ("AMZN", "Amazon.com Inc", 3.8), ("META", "Meta Platforms", 2.5), ("GOOGL", "Alphabet A", 2.0),
    ("BRK.B", "Berkshire Hathaway B", 1.7), ("GOOG", "Alphabet C", 1.7), ("AVGO", "Broadcom", 1.6),
    ("TSLA", "Tesla", 1.5), ("JPM", "JPMorgan", 1.2), ("LLY", "Eli Lilly", 1.2),
    ("UNH", "UnitedHealth", 1.1), ("XOM", "Exxon", 1.1), ("V", "Visa", 1.0),
    ("MA", "Mastercard", 0.9), ("PG", "Procter & Gamble", 0.9), ("COST", "Costco", 0.9),
    ("JNJ", "Johnson & Johnson", 0.8), ("HD", "Home Depot", 0.8),
]
VOO_SECTORS = [
    ("Technology", 31.0), ("Financial Services", 13.0), ("Healthcare", 11.0),
    ("Consumer Cyclical", 10.5), ("Communication Services", 9.0), ("Industrials", 8.5),
    ("Consumer Defensive", 6.0), ("Energy", 3.5), ("Utilities", 2.4), ("Real Estate", 2.3),
    ("Basic Materials", 2.0), ("Cash & Others", 0.3),
]


def _holders(rows):
    return [{"asset": a, "name": n, "weightPercentage": w} for a, n, w in rows]


def _sectors(rows):
    return [{"industry": s, "exposure": w} for s, w in rows]


def comp(symbol="VOO", *, name="Vanguard S&P 500 ETF", asset_class="Equity",
         sectors=VOO_SECTORS, weights=None, holders=VOO_HOLDERS, complete=None,
         etf_info=True, as_of="2026-12-09", available=True):
    hs = _holders(holders) if holders is not None else []
    return {
        "symbol": symbol, "available": available, "name": name, "asset_class": asset_class,
        "sectors_list": _sectors(sectors) if sectors else [],
        "sector_weights": weights or [],
        "holders": hs,
        "holders_complete": (0 < len(hs) < 20) if complete is None else complete,
        "etf_info_present": etf_info, "as_of": as_of,
    }


def _h(ticker, value, sector=None, *, asset_type="Stock", market_cap=3e11, industry=None):
    return PortfolioHoldingResponse(
        id=f"p:{ticker}", ticker=ticker, company_name=ticker, market_value=value,
        shares=None, sector=sector, asset_type=asset_type, country="US",
        market_cap=market_cap, industry=industry, beta=None,
    )


@pytest.fixture
def v2(monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_SCORING_V2_ENABLED", True)
    monkeypatch.setattr(settings, "PORTFOLIO_LOOKTHROUGH_MAX_FUNDS", 8)
    monkeypatch.setattr(settings, "PORTFOLIO_LOOKTHROUGH_MAX_AGE_DAYS", 7)
    monkeypatch.setattr(lt, "_READS", {})
    monkeypatch.setattr(lt, "_ORPHANS", set())


# ── parse_fund: sectors ──────────────────────────────────────────────────────────────────


def test_split_renormalises_an_absorbed_residual():
    fv = lt.parse_fund("VOO", comp())
    assert fv.sectors_status == lt.SECTORS_SPLIT and fv.bucket is None and fv.reason is None
    shares = dict(fv.sectors)
    assert "Cash & Others" not in shares and fv.residual == 0.0    # 0.3 % absorbed
    assert math.isclose(b.sorted_sum(shares.values()), 1.0, rel_tol=1e-12)
    # Mapped rows add to 99.2 %; the 0.8 % left (cash 0.3 + unreported) is absorbed.
    assert shares[T] == pytest.approx(31.0 / 99.2)
    assert fv.sector_coverage == 99.2 and fv.as_of == "2026-12-09"


def test_an_uncovered_share_over_two_percent_goes_to_other():
    fv = lt.parse_fund("X", comp(sectors=[(T, 60.0), (F, 30.0), ("Cash & Others", 10.0)]))
    assert dict(fv.sectors) == {T: pytest.approx(0.6), F: pytest.approx(0.3)}
    assert fv.residual == pytest.approx(0.1)
    book = lt.build_book([lt.DirectHolding("X", 1.0, "fund")], {"X": fv})
    assert book.display[lt.OTHER_LABEL] == pytest.approx(0.1)
    assert book.exposures.unknown == pytest.approx(0.1)


def test_gics_and_case_variants_join_the_canonical_names():
    fv = lt.parse_fund("X", comp(sectors=[("Information Technology", 50.0),
                                          ("health care", 30.0), ("Financials", 20.0)]))
    assert dict(fv.sectors) == {T: pytest.approx(0.5), H: pytest.approx(0.3),
                                F: pytest.approx(0.2)}


def test_rows_over_a_hundred_are_scaled_and_over_150_refused():
    fv = lt.parse_fund("X", comp(sectors=[(T, 70.0), (F, 50.0)]))       # 120 → scaled
    assert dict(fv.sectors) == {T: pytest.approx(70 / 120), F: pytest.approx(50 / 120)}
    fv = lt.parse_fund("X", comp(sectors=[(T, 90.0), (F, 70.0)], holders=[]))   # 160
    assert fv.sectors_status == lt.WHOLE and fv.bucket == lt.FUND_BUCKET


def test_fractions_instead_of_percents_are_refused():
    fv = lt.parse_fund("X", comp(sectors=[(T, 0.6), (F, 0.3)], holders=[]))
    assert fv.sectors_status == lt.WHOLE
    assert fv.reason == lt.REASON_NO_BREAKDOWN


def test_low_coverage_is_not_split():
    fv = lt.parse_fund("X", comp(sectors=[(T, 30.0), ("Cash & Others", 70.0)]))
    assert fv.sectors_status == lt.WHOLE and fv.bucket == lt.FUND_BUCKET
    assert fv.holdings_status == lt.HOLDINGS_LOOKED_THROUGH and fv.reason is None


def test_bad_weights_are_skipped_and_strings_parsed():
    rows = [{"industry": T, "exposure": "45.5%"}, {"industry": F, "exposure": "1,0"},
            {"industry": E, "exposure": float("nan")}, {"industry": H, "exposure": -3},
            {"industry": "Utilities", "exposure": True}, {"industry": "", "exposure": 5},
            {"industry": "Industrials", "exposure": float("inf")}, "garbage", None,
            {"industry": "Real Estate", "exposure": "44.5"}]
    fv = lt.parse_fund("X", {**comp(sectors=None), "sectors_list": rows})
    assert set(dict(fv.sectors)) == {T, F, "Real Estate"}
    assert lt.parse_weight("13.5%") == 13.5 and lt.parse_weight("") is None
    assert lt.parse_weight(False) is None and lt.parse_weight(101) is None
    assert lt.parse_weight(0) is None and lt.parse_weight("abc") is None


def test_sector_weightings_are_the_fallback_when_sectors_list_is_empty():
    weights = [{"sector": T, "weightPercentage": "60%"}, {"sector": E, "weightPercentage": 40}]
    fv = lt.parse_fund("X", comp(sectors=None, weights=weights))
    assert dict(fv.sectors) == {T: pytest.approx(0.6), E: pytest.approx(0.4)}


def test_no_sector_rows_at_all_keeps_sectors_whole():
    fv = lt.parse_fund("X", comp(sectors=None, weights=None))
    assert fv.sectors_status == lt.WHOLE and fv.bucket == lt.FUND_BUCKET
    assert fv.holdings_looked_through


# ── parse_fund: holdings ─────────────────────────────────────────────────────────────────


def test_holdings_tail_and_key_normalisation():
    fv = lt.parse_fund("VOO", comp())
    shares = dict(fv.holdings)
    assert "BRK-B" in shares and "BRK.B" not in shares
    listed = b.sorted_sum(w for _, w, *_ in [(a, w) for a, _, w in VOO_HOLDERS]) / 100.0
    assert fv.tail == pytest.approx(1.0 - listed)
    assert fv.holdings_listed == 20 and fv.holdings_listed_pct == round(listed * 100, 1)
    assert fv.holdings_complete is False          # 20 rows: the list may be cut


def test_holdings_skip_self_cash_and_derivative_rows_and_dedupe():
    rows = [("VOO", "Vanguard S&P 500 ETF", 1.0), ("USD", "US Dollar", 2.0),
            ("ESZ6", "S&P 500 E-mini Future Dec26", 1.0), ("CASHX", "Cash Collateral", 0.5),
            ("AAPL", "Apple Inc.", 7.0), ("AAPL", "Apple Inc.", 7.0),   # exact duplicate
            ("MSFT", "Microsoft", 3.0), ("MSFT", "Microsoft (other line)", 1.0),
            ("", "blank", 1.0), ("SOME THING", "spaces", 1.0), ("GOOG", "Alphabet", "x")]
    fv = lt.parse_fund("VOO", comp(holders=rows))
    assert dict(fv.holdings) == {"AAPL": pytest.approx(0.07), "MSFT": pytest.approx(0.04)}
    assert fv.holdings_complete is True


def test_fractional_holding_weights_are_not_looked_through():
    rows = [(f"S{i}", f"Stock {i}", 0.1) for i in range(6)]          # Σ 0.6 % over 6 rows
    fv = lt.parse_fund("X", comp(holders=rows))
    assert fv.holdings_status == lt.WHOLE
    assert fv.sectors_split


def test_holdings_over_a_hundred_are_scaled():
    fv = lt.parse_fund("X", comp(holders=[("A", "a", 80.0), ("B", "b", 40.0)]))
    assert dict(fv.holdings) == {"A": pytest.approx(80 / 120), "B": pytest.approx(40 / 120)}
    assert fv.tail == pytest.approx(0.0)


def test_empty_holdings_keep_positions_whole():
    fv = lt.parse_fund("X", comp(holders=[]))
    assert fv.holdings_status == lt.WHOLE and fv.sectors_split


def test_no_breakdown_at_all_is_named():
    fv = lt.parse_fund("X", comp(sectors=None, holders=[]))
    assert (fv.sectors_status, fv.holdings_status) == (lt.WHOLE, lt.WHOLE)
    assert fv.reason == lt.REASON_NO_BREAKDOWN and fv.bucket == lt.FUND_BUCKET


# ── parse_fund: classification order ────────────────────────────────────────────────────


@pytest.mark.parametrize("asset_class,bucket", [
    ("Fixed Income", lt.BONDS_BUCKET), ("Bond", lt.BONDS_BUCKET),
    ("Money Market", lt.BONDS_BUCKET), ("Treasury", lt.BONDS_BUCKET),
    ("Commodity", lt.COMMODITIES_BUCKET), ("Precious Metals", lt.COMMODITIES_BUCKET),
    ("Gold", lt.COMMODITIES_BUCKET), ("Currency", lt.CURRENCIES_BUCKET),
    ("Crypto", b.CRYPTO_GROUP), ("Digital Assets", b.CRYPTO_GROUP),
    ("Bitcoin", b.CRYPTO_GROUP),
])
def test_non_equity_funds_are_whole_named_slices(asset_class, bucket):
    fv = lt.parse_fund("X", comp(asset_class=asset_class))
    assert (fv.sectors_status, fv.holdings_status) == (lt.WHOLE, lt.WHOLE)
    assert fv.bucket == bucket and fv.reason == lt.REASON_NON_EQUITY


@pytest.mark.parametrize("asset_class", ["Equity", "", None, "Equity Income", "Alternatives"])
def test_equity_and_unknown_classes_are_looked_into(asset_class):
    fv = lt.parse_fund("X", comp(asset_class=asset_class))
    assert fv.sectors_split and fv.holdings_looked_through


@pytest.mark.parametrize("name", [
    "ProShares UltraPro QQQ", "ProShares Ultra S&P500", "ProShares UltraShort QQQ",
    "Direxion Daily Semiconductor Bull 3X Shares", "ProShares Short S&P500",
    "Direxion Daily S&P 500 Bear 1X Shares", "MicroSectors FANG+ Index 3X Leveraged ETN",
    "AXS 1.25x NVDA Bull Daily ETF", "Invesco Inverse VIX Fund",
    "ProShares UltraShort 20+ Year Treasury", "ProShares Short 20+ Year Treasury",
])
def test_leveraged_or_inverse_names_are_shown_whole_never_labelled(name):
    fv = lt.parse_fund("X", comp(name=name))
    assert (fv.sectors_status, fv.holdings_status) == (lt.WHOLE, lt.WHOLE)
    assert fv.bucket == lt.FUND_BUCKET and fv.reason == lt.REASON_SHOWN_WHOLE
    assert "lever" not in fv.reason and "inverse" not in fv.reason


@pytest.mark.parametrize("symbol,name", [
    ("SHV", "iShares Short Treasury Bond ETF"),
    ("JPST", "JPMorgan Ultra-Short Income ETF"),
    ("VUSB", "Vanguard Ultra-Short Bond ETF"),
    ("ICSH", "iShares Ultra Short-Term Bond ETF"),
    ("ULST", "SPDR SSgA Ultra Short Term Bond ETF"),
    ("GSY", "Invesco Ultra Short Duration ETF"),
    ("GSST", "Goldman Sachs Access Ultra Short Bond ETF"),
    ("SCHO", "Schwab Short-Term U.S. Treasury ETF"),
    ("VCSH", "Vanguard Short-Term Corporate Bond ETF"),
    ("SPSB", "SPDR Portfolio Short Term Corporate Bond ETF"),
    ("BSCQ", "Invesco BulletShares 2026 Corporate Bond ETF"),
    ("VOO", "Vanguard S&P 500 ETF"),
])
def test_cash_like_and_short_term_funds_never_match_the_name_rule(symbol, name):
    assert lt.name_says_not_plain(name) is False, name
    # Even classified by NAME alone (assetClass absent) they are looked into.
    fv = lt.parse_fund(symbol, comp(symbol, name=name, asset_class=None))
    assert fv.reason != lt.REASON_SHOWN_WHOLE


def test_asset_class_wins_over_the_name_rule():
    fv = lt.parse_fund("SHV", comp("SHV", name="iShares Short Treasury Bond ETF",
                                   asset_class="Fixed Income"))
    assert fv.bucket == lt.BONDS_BUCKET and fv.reason == lt.REASON_NON_EQUITY
    fv = lt.parse_fund("TBF", comp("TBF", name="ProShares Short 20+ Year Treasury",
                                   asset_class="Fixed Income"))
    assert fv.reason == lt.REASON_NON_EQUITY


@pytest.mark.parametrize("composition", [
    None, "x", [], {}, {"symbol": "X", "available": False},
    {"symbol": "X", "available": "yes", "etf_info_present": True},
    # No fund info and the reader does not say the leg answered (absent / not exactly
    # False): the PASSING reason, never a guessed "FMP has nothing".
    comp(etf_info=False), {**comp(etf_info=False), "etf_info_failed": True},
    {**comp(etf_info=False), "etf_info_failed": None},
    {**comp(etf_info=False), "etf_info_failed": 0},
    {**comp(etf_info=False), "etf_info_failed": "false"},
    {**comp(available=False), "etf_info_failed": False}, comp(available=False),
])
def test_unreadable_compositions_are_unavailable(composition):
    fv = lt.parse_fund("x", composition)
    assert fv.symbol == "X"
    assert (fv.sectors_status, fv.holdings_status) == (lt.UNAVAILABLE, lt.UNAVAILABLE)
    assert fv.reason == lt.REASON_UNAVAILABLE and fv.bucket == lt.FUND_BUCKET
    assert lt.is_transient_reason(fv.reason)


@pytest.mark.parametrize("holders,sectors,available", [
    (VOO_HOLDERS, VOO_SECTORS, True),   # rows FMP does have: still never split without info
    ([], None, True),                   # nothing at all but a profile
    (VOO_HOLDERS, None, True),
    # The REAL reader's shape when every leg answered empty (a mutual / closed-end fund
    # stored as "etf", a new listing): `available` is False, yet nothing raised.
    ([], None, False),
])
def test_read_without_fund_info_is_a_lasting_no_breakdown(holders, sectors, available):
    """etf/info answered EMPTY (the read succeeded): FMP has no fund info for it. Kept
    whole (the assetClass check needs it, so its rows are never split), labelled
    `no_breakdown` — lasting, the answer stays `complete` — never "right now"."""
    c = {**comp("ODD", holders=holders, sectors=sectors, etf_info=False, available=available),
         "etf_info_failed": False}
    fv = lt.parse_fund("odd", c)
    assert (fv.sectors_status, fv.holdings_status) == (lt.WHOLE, lt.WHOLE)
    assert fv.reason == lt.REASON_NO_BREAKDOWN and fv.bucket == lt.FUND_BUCKET
    assert not fv.sectors and not fv.holdings and fv.as_of == "2026-12-09"
    assert not lt.is_transient_reason(fv.reason)
    direct = [lt.DirectHolding("ODD", 0.5, "fund"), lt.DirectHolding("AAPL", 0.5, "stock", T)]
    views = {"ODD": fv}
    resp = lt.look_through_response(direct, views, lt.build_book(direct, views))
    assert resp.status == lt.STATUS_COMPLETE
    assert resp.funds[0].reason == "no_breakdown" and resp.funds[0].bucket == lt.FUND_BUCKET


@pytest.mark.parametrize("composition,reason", [
    # The etf/info leg answered and nothing raised: lasting, whatever `available` says.
    ({"symbol": "X", "available": False, "etf_info_present": False,
      "etf_info_failed": False}, lt.REASON_NO_BREAKDOWN),
    ({"symbol": "X", "available": None, "etf_info_present": False,
      "etf_info_failed": False}, lt.REASON_NO_BREAKDOWN),
    ({"symbol": "X", "etf_info_failed": False}, lt.REASON_NO_BREAKDOWN),     # no flags at all
    ({"symbol": "X", "available": False, "etf_info_present": False, "etf_info_failed": False,
      "holders": "junk", "sectors_list": 7, "as_of": "not a day"}, lt.REASON_NO_BREAKDOWN),
    # A raised, unreported or non-bool marker stays the PASSING reason.
    ({"symbol": "X", "available": False, "etf_info_present": False,
      "etf_info_failed": True}, lt.REASON_UNAVAILABLE),
    ({"symbol": "X", "available": False, "etf_info_present": False}, lt.REASON_UNAVAILABLE),
    ({"symbol": "X", "available": False, "etf_info_present": False,
      "etf_info_failed": 0}, lt.REASON_UNAVAILABLE),
    ({"symbol": "X", "available": False, "etf_info_present": False,
      "etf_info_failed": None}, lt.REASON_UNAVAILABLE),
    # Info said present but nothing readable: contradictory, never a guessed "lasting".
    ({"symbol": "X", "available": False, "etf_info_present": True,
      "etf_info_failed": False}, lt.REASON_UNAVAILABLE),
])
def test_a_clean_empty_info_read_is_lasting_before_available_is_read(composition, reason):
    """`parse_fund` reads the etf/info signal BEFORE `available`: the real reader reports a
    fund whose every leg answered EMPTY as ``available: False`` — a clean read of a fund
    FMP has nothing for, which must never become an endless "Retry"."""
    fv = lt.parse_fund("x", composition)
    assert fv.reason == reason
    assert lt.is_transient_reason(fv.reason) is (reason == lt.REASON_UNAVAILABLE)
    if reason == lt.REASON_NO_BREAKDOWN:
        assert (fv.sectors_status, fv.holdings_status, fv.bucket) == (
            lt.WHOLE, lt.WHOLE, lt.FUND_BUCKET)
        assert fv.as_of is None and not fv.sectors and not fv.holdings


def test_transient_reasons_are_exactly_pending_and_unavailable():
    """The digest imports this split: pending / unavailable may change on a retry; every
    other reason is lasting for the same inputs."""
    assert lt.TRANSIENT_REASONS == frozenset({"pending", "unavailable"})
    assert lt.TRANSIENT_REASONS < lt.UNREAD_REASONS
    for reason in (lt.REASON_PENDING, lt.REASON_UNAVAILABLE):
        assert lt.is_transient_reason(reason)
    for reason in (lt.REASON_NOT_CHECKED, lt.REASON_NO_BREAKDOWN, lt.REASON_NON_EQUITY,
                   lt.REASON_SHOWN_WHOLE, None, "", "PENDING", 1, ["pending"],
                   frozenset({"pending"})):
        assert not lt.is_transient_reason(reason), reason
    assert lt.is_transient_reason(lt.not_read("X", lt.REASON_PENDING).reason)
    assert not lt.is_transient_reason(lt.not_read("X", lt.REASON_NOT_CHECKED).reason)
    assert not lt.is_transient_reason(lt.opaque("X").reason)


def test_parse_never_mutates_its_input():
    c = comp()
    before = json.dumps(c, sort_keys=True)
    lt.parse_fund("VOO", c)
    assert json.dumps(c, sort_keys=True) == before


def test_bad_as_of_is_dropped():
    assert lt.parse_fund("X", comp(as_of="2026-13-45")).as_of is None
    assert lt.parse_fund("X", comp(as_of=None)).as_of is None
    assert lt.parse_fund("X", comp(as_of="2026-12-01 05:00:00")).as_of == "2026-12-01"


# ── build_book: split, tail, overlap, equivalence ────────────────────────────────────────


def test_direct_only_book_equals_the_offline_reference():
    rows = [("AAPL", 0.4, "stock", T), ("JPM", 0.3, "stock", F), ("X", 0.1, "stock", None),
            ("BTCUSD", 0.2, "crypto", None)]
    book = lt.build_book([lt.DirectHolding(t, w, k, g) for t, w, k, g in rows], {})
    ref = b.exposures_from_rows([
        b.BreadthRow("AAPL", 0.4, T), b.BreadthRow("JPM", 0.3, F), b.BreadthRow("X", 0.1),
        b.BreadthRow("BTCUSD", 0.2, b.CRYPTO_GROUP)]).exposures
    assert b.score_breadth(book.exposures) == b.score_breadth(ref)
    assert book.direct_effective_holdings == pytest.approx(b.effective_count([0.4, 0.3, 0.1, 0.2]))


def test_unread_fund_is_one_position_and_one_funds_slice():
    book = lt.build_book([lt.DirectHolding("VOO", 0.6, "fund"),
                          lt.DirectHolding("AAPL", 0.4, "stock", T)],
                         {"VOO": lt.not_read("VOO", lt.REASON_PENDING)})
    assert book.exposures.positions == {"VOO": 0.6, "AAPL": 0.4}
    assert book.display == {T: 0.4, lt.FUND_BUCKET: 0.6}
    assert book.exposures.unknown == 0.6 and not book.sectors_split


def test_split_fund_sector_and_position_math():
    fv = lt.parse_fund("VOO", comp())
    book = lt.build_book([lt.DirectHolding("VOO", 0.6, "fund"),
                          lt.DirectHolding("AAPL", 0.4, "stock", T)], {"VOO": fv})
    e = book.exposures
    # Sector: the fund's weight spread over its sectors, joined with the direct stock.
    assert e.known_groups[T] == pytest.approx(0.4 + 0.6 * 31.0 / 99.2)
    assert math.isclose(b.sorted_sum(book.display.values()), 1.0, rel_tol=1e-12)
    assert book.via_funds[T] == pytest.approx(0.6 * 31.0 / 99.2)
    # Positions: AAPL direct + through VOO; the unseen tail is ONE position under "VOO".
    assert e.positions["AAPL"] == pytest.approx(0.4 + 0.6 * 0.07)
    assert e.positions["VOO"] == pytest.approx(0.6 * fv.tail)
    assert math.isclose(b.sorted_sum(e.positions.values()), 1.0, rel_tol=1e-12)
    n = b.effective_count(e.positions.values())
    hhi = b.sorted_sum(v * v for v in e.positions.values())
    assert n == pytest.approx(1.0 / hhi)


def test_overlap_lowers_breadth_versus_distinct_holdings():
    fv = lt.parse_fund("VOO", comp())
    overlap = lt.build_book([lt.DirectHolding("VOO", 0.6, "fund"),
                             lt.DirectHolding("AAPL", 0.4, "stock", T)], {"VOO": fv})
    distinct = lt.build_book([lt.DirectHolding("VOO", 0.6, "fund"),
                              lt.DirectHolding("ZZZZ", 0.4, "stock", T)], {"VOO": fv})
    assert (b.effective_count(overlap.exposures.positions.values())
            < b.effective_count(distinct.exposures.positions.values()))


def test_look_through_never_reads_below_the_opaque_book_without_overlap():
    fv = lt.parse_fund("VOO", comp())
    looked = lt.build_book([lt.DirectHolding("VOO", 0.6, "fund"),
                            lt.DirectHolding("ZZZZ", 0.4, "stock", T)], {"VOO": fv})
    opaque = lt.build_book([lt.DirectHolding("VOO", 0.6, "fund"),
                            lt.DirectHolding("ZZZZ", 0.4, "stock", T)], {})
    assert (b.effective_count(looked.exposures.positions.values())
            >= b.effective_count(opaque.exposures.positions.values()))


def test_bond_and_crypto_funds_land_in_their_groups():
    book = lt.build_book(
        [lt.DirectHolding("BND", 0.3, "fund"), lt.DirectHolding("IBIT", 0.2, "fund"),
         lt.DirectHolding("GLD", 0.1, "fund"), lt.DirectHolding("AAPL", 0.4, "stock", T)],
        {"BND": lt.parse_fund("BND", comp("BND", asset_class="Fixed Income")),
         "IBIT": lt.parse_fund("IBIT", comp("IBIT", asset_class="Digital Assets")),
         "GLD": lt.parse_fund("GLD", comp("GLD", asset_class="Commodity"))})
    e = book.exposures
    assert e.excluded == {lt.BONDS_BUCKET: 0.3, lt.COMMODITIES_BUCKET: 0.1}
    assert e.known_groups == {b.CRYPTO_GROUP: 0.2, T: 0.4} and e.unknown == 0.0
    assert set(e.positions) == {"BND", "IBIT", "GLD", "AAPL"}


def test_garbage_weights_never_enter_the_book():
    book = lt.build_book([lt.DirectHolding("A", float("nan"), "stock", T),
                          lt.DirectHolding("B", -1.0, "stock", T),
                          lt.DirectHolding("C", True, "stock", T),       # type: ignore[arg-type]
                          lt.DirectHolding("D", 0.5, "stock", T),
                          lt.DirectHolding("E", 0.5, "stock", None)], {})
    assert book.exposures.positions == {"D": 0.5, "E": 0.5}


def test_merge_direct_matches_the_offline_merge_rule():
    merged = lt.merge_direct([lt.DirectHolding("BRK.B", 0.3, "stock", F),
                              lt.DirectHolding("brk-b", 0.2, "stock", None),
                              lt.DirectHolding("AAPL", 0.5, "stock", T)])
    assert [(m.ticker, m.weight, m.group) for m in merged] == [
        ("AAPL", 0.5, T), ("BRK.B", 0.5, F)]


# ── The answer's look_through block ──────────────────────────────────────────────────────


def test_overlap_rows_and_lower_bound():
    voo = lt.parse_fund("VOO", comp())
    direct = [lt.DirectHolding("VOO", 0.5, "fund"), lt.DirectHolding("AAPL", 0.3, "stock", T),
              lt.DirectHolding("QQQ", 0.2, "fund")]
    views = {"VOO": voo, "QQQ": lt.not_read("QQQ", lt.REASON_PENDING)}
    book = lt.build_book(direct, views)
    out = lt.look_through_response(direct, views, book)
    assert out.status == lt.STATUS_PARTIAL and out.holdings_looked_through and out.sectors_split
    assert [f.symbol for f in out.funds] == ["VOO", "QQQ"]
    assert out.funds[1].reason == lt.REASON_PENDING and out.funds[1].bucket == lt.FUND_BUCKET
    [row] = out.overlap
    assert row.ticker == "AAPL" and row.direct_pct == 30.0 and row.via_funds_pct == 3.5
    assert row.total_pct == 33.5 and row.lower_bound is True        # QQQ was not read
    assert [(f.name, f.percentage) for f in row.funds] == [("VOO", 3.5)]
    assert out.direct_effective_holdings == round(1 / (0.25 + 0.09 + 0.04), 1)
    assert out.sector_via_funds[0].name == T


def test_complete_status_when_every_fund_was_read():
    direct = [lt.DirectHolding("VOO", 0.5, "fund"), lt.DirectHolding("BND", 0.5, "fund")]
    views = {"VOO": lt.parse_fund("VOO", comp()),
             "BND": lt.parse_fund("BND", comp("BND", asset_class="Fixed Income"))}
    out = lt.look_through_response(direct, views, lt.build_book(direct, views))
    assert out.status == lt.STATUS_COMPLETE
    assert lt.look_through_response([lt.DirectHolding("A", 1.0, "stock", T)], {},
                                    lt.build_book([lt.DirectHolding("A", 1.0, "stock", T)], {})) is None


def test_overlap_is_a_lower_bound_when_a_cut_list_misses_the_ticker():
    voo = lt.parse_fund("VOO", comp())                     # 20 rows: may be cut
    spy = lt.parse_fund("SPY", comp("SPY", holders=[(a, n, w) for a, n, w in VOO_HOLDERS
                                                    if a != "AAPL"]))
    direct = [lt.DirectHolding("VOO", 0.4, "fund"), lt.DirectHolding("SPY", 0.4, "fund"),
              lt.DirectHolding("AAPL", 0.2, "stock", T)]
    views = {"VOO": voo, "SPY": spy}
    out = lt.look_through_response(direct, views, lt.build_book(direct, views))
    assert out.overlap[0].ticker == "AAPL"
    assert out.overlap[0].lower_bound is False   # SPY's 19-row list is complete


def test_overlap_rows_are_capped_and_tiny_ones_dropped():
    big = [(f"S{i}", f"s{i}", 4.0) for i in range(19)]
    fv = lt.parse_fund("F", comp("F", holders=big + [("TINY", "t", 0.01)]))
    direct = [lt.DirectHolding("F", 0.3, "fund"), lt.DirectHolding("TINY", 0.01, "stock", T)]
    direct += [lt.DirectHolding(f"S{i}", 0.69 / 19, "stock", T) for i in range(19)]
    out = lt.look_through_response(direct, {"F": fv}, lt.build_book(direct, {"F": fv}))
    assert len(out.overlap) == lt.OVERLAP_MAX_ROWS
    assert "TINY" not in [r.ticker for r in out.overlap]


def test_rollup_folds_small_sectors_never_other_or_funds():
    display = {T: 0.30, lt.FUND_BUCKET: 0.20, F: 0.15, H: 0.10, lt.OTHER_LABEL: 0.08,
               "Industrials": 0.07, E: 0.05, "Utilities": 0.03, "Real Estate": 0.02}
    slices, rolled = lt.rollup(display)
    names = [s.name for s in slices]
    assert lt.SMALLER_SECTORS in names and lt.OTHER_LABEL in names and lt.FUND_BUCKET in names
    assert [r.name for r in rolled] == [E, "Utilities", "Real Estate"]
    smaller = next(s for s in slices if s.name == lt.SMALLER_SECTORS)
    assert smaller.percentage == 10.0
    assert sum(s.percentage for s in slices) == pytest.approx(100.0)


def test_rollup_needs_two_members_and_never_rolls_named_buckets():
    slices, rolled = lt.rollup({T: 0.5, F: 0.48, E: 0.02})
    assert rolled is None and [s.name for s in slices] == [T, F, E]
    slices, rolled = lt.rollup({T: 0.9, lt.BONDS_BUCKET: 0.02, b.CRYPTO_GROUP: 0.02,
                                lt.OTHER_LABEL: 0.02, lt.FUND_BUCKET: 0.02, F: 0.02})
    assert rolled is None


# ── read_funds: the budgeted, shared reader ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_read_funds_marks_slow_reads_pending_and_keeps_them_running(v2):
    done = asyncio.Event()

    async def source(sym):
        if sym == "SLOW":
            await asyncio.sleep(0.3)
            done.set()
        return comp(sym)

    views = await lt.read_funds(["VOO", "SLOW"], source, budget_seconds=0.05)
    assert views["VOO"].sectors_split
    assert views["SLOW"].reason == lt.REASON_PENDING
    assert views["SLOW"].sectors_status == lt.UNAVAILABLE
    assert len(lt._ORPHANS) == 1
    await asyncio.wait_for(done.wait(), 2)
    await asyncio.sleep(0)
    assert not lt._ORPHANS and not lt._READS


@pytest.mark.asyncio
async def test_read_funds_dedups_one_read_per_symbol(v2):
    calls = []
    gate = asyncio.Event()

    async def source(sym):
        calls.append(sym)
        await gate.wait()
        return comp(sym)

    t1 = asyncio.create_task(lt.read_funds(["voo", "VOO "], source, budget_seconds=2))
    t2 = asyncio.create_task(lt.read_funds(["VOO"], source, budget_seconds=2))
    await asyncio.sleep(0.01)
    gate.set()
    v1, v2_ = await asyncio.gather(t1, t2)
    assert calls == ["VOO"]
    assert v1["VOO"].sectors_split and v2_["VOO"].sectors_split


@pytest.mark.asyncio
async def test_read_funds_failures_are_unavailable_never_raised(v2, caplog):
    async def source(sym):
        if sym == "BOOM":
            raise RuntimeError("upstream exploded")
        if sym == "ODD":
            return ["not", "a", "dict"]
        return {"symbol": sym, "available": False}

    views = await lt.read_funds(["BOOM", "ODD", "GONE"], source, budget_seconds=1)
    assert {s: v.reason for s, v in views.items()} == {
        "BOOM": lt.REASON_UNAVAILABLE, "ODD": lt.REASON_UNAVAILABLE, "GONE": lt.REASON_UNAVAILABLE}
    assert "symbol=BOOM" in caplog.text and "RuntimeError" in caplog.text
    assert await lt.read_funds([], source, budget_seconds=1) == {}


@pytest.mark.asyncio
async def test_read_funds_caller_cancellation_orphans_the_reads(v2):
    finished = asyncio.Event()

    async def source(sym):
        await asyncio.sleep(0.1)
        finished.set()
        return comp(sym)

    task = asyncio.create_task(lt.read_funds(["VOO"], source, budget_seconds=5))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(lt._ORPHANS) == 1
    await asyncio.wait_for(finished.wait(), 2)
    await asyncio.sleep(0)
    assert not lt._ORPHANS


@pytest.mark.asyncio
async def test_read_funds_takes_a_warm_fund_from_the_peek_without_a_read(v2):
    calls = []

    async def source(sym):
        calls.append(sym)
        return comp(sym)

    def peek(sym):
        return comp(sym) if sym == "VOO" else None

    views = await lt.read_funds(["VOO", "QQQ"], source, budget_seconds=1, peek=peek)
    assert calls == ["QQQ"] and list(views) == ["VOO", "QQQ"]
    assert views["VOO"].sectors_split and views["QQQ"].sectors_split


@pytest.mark.asyncio
async def test_read_funds_a_broken_peek_falls_back_to_the_read(v2, caplog):
    async def source(sym):
        return comp(sym)

    def peek(sym):
        raise RuntimeError("peek bug")

    views = await lt.read_funds(["VOO"], source, budget_seconds=1, peek=peek)
    assert views["VOO"].sectors_split
    assert "fund peek raised — symbol=VOO" in caplog.text


@pytest.mark.asyncio
async def test_read_funds_starts_no_new_read_past_the_orphan_cap(v2, monkeypatch, caplog):
    monkeypatch.setattr(lt, "LOOKTHROUGH_MAX_ORPHAN_READS", 2)
    stall = asyncio.Event()

    async def stalled():
        await stall.wait()
        return {}

    orphans = [asyncio.create_task(stalled()) for _ in range(2)]
    lt._ORPHANS.update(orphans)
    calls = []
    joined = asyncio.Event()

    async def source(sym):
        calls.append(sym)
        if sym == "RUN":
            await joined.wait()
        return comp(sym)

    running = lt._shared_read(source, "RUN")         # a read already running is joined
    await asyncio.sleep(0)
    assert calls == ["RUN"]
    calls.clear()

    def peek(sym):
        return comp(sym) if sym == "WARM" else None

    reader = asyncio.create_task(lt.read_funds(["COLD", "WARM", "RUN"], source,
                                               budget_seconds=1, peek=peek))
    await asyncio.sleep(0.01)
    joined.set()
    views = await reader
    assert calls == [] and running.done()
    assert views["COLD"].reason == lt.REASON_PENDING           # never started
    assert views["WARM"].sectors_split and views["RUN"].sectors_split
    assert "not started" in caplog.text and "COLD" in caplog.text
    stall.set()
    await asyncio.gather(*orphans)
    lt._ORPHANS.difference_update(orphans)
    # Under the cap again: the cold fund is read.
    views = await lt.read_funds(["COLD"], source, budget_seconds=1)
    assert calls == ["COLD"] and views["COLD"].sectors_split


@pytest.mark.asyncio
async def test_shutdown_cancels_orphaned_and_running_fund_reads(v2):
    async def source(sym):
        await asyncio.sleep(30)
        return comp(sym)

    views = await lt.read_funds(["VOO"], source, budget_seconds=0.01)
    assert views["VOO"].reason == lt.REASON_PENDING and len(lt._ORPHANS) == 1
    other = lt._shared_read(source, "QQQ")
    await lt.shutdown_fund_reads(timeout=1.0)
    assert other.cancelled() and not lt._ORPHANS and not lt._READS
    await lt.shutdown_fund_reads(timeout=1.0)                 # nothing left: a no-op


# ── ETFService.get_fund_composition (fake FMP; FMP call counts) ──────────────────────────


class _FakeETFFMP:
    def __init__(self, funds=None, *, delay=0.0, raise_all=False, fail_once=()):
        self.funds = funds if funds is not None else {}
        self.calls = []
        self.delay = delay
        self.raise_all = raise_all
        self.fail_once = set(fail_once)      # legs that raise on their FIRST call only
        self.active = 0
        self.max_active = 0

    async def _leg(self, name, symbol):
        self.calls.append((name, symbol))
        if self.raise_all:
            raise RuntimeError(f"{name} down")
        if name in self.fail_once:
            self.fail_once.discard(name)
            raise RuntimeError(f"{name} 429")
        if self.delay:
            await asyncio.sleep(self.delay)

    async def get_company_profile(self, symbol):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await self._leg("profile", symbol)
        finally:
            self.active -= 1
        return {"companyName": f"{symbol} Fund", "price": 500.0, "marketCap": 5e11}

    async def get_etf_info(self, symbol):
        await self._leg("info", symbol)
        f = self.funds.get(symbol, {})
        if "info" in f:
            return f["info"]
        return {"name": f"{symbol} ETF", "assetClass": "Equity", "updatedAt": "2026-12-08 05:01:09",
                "sectorsList": _sectors(VOO_SECTORS)}

    async def get_etf_holders(self, symbol, limit=20):
        await self._leg("holders", symbol)
        f = self.funds.get(symbol, {})
        return list(f["holders"]) if "holders" in f else _holders(VOO_HOLDERS)[:limit]

    async def get_etf_sector_weightings(self, symbol):
        await self._leg("sectors", symbol)
        f = self.funds.get(symbol, {})
        return list(f["sectors"]) if "sectors" in f else [
            {"sector": s, "weightPercentage": w} for s, w in VOO_SECTORS]


@pytest.fixture
def etf_store(monkeypatch):
    monkeypatch.setattr(es, "_cache", {})
    monkeypatch.setattr(es, "_fundamentals_inflight", {})
    monkeypatch.setattr(es, "_cold_fund_gate", None)
    monkeypatch.setattr(settings, "PORTFOLIO_LOOKTHROUGH_MAX_AGE_DAYS", 7)
    store = {"tier2": {}, "aged": {}, "puts": [], "aged_reads": 0}

    def aged(sym, cat, max_age_hours):
        store["aged_reads"] += 1
        got = store["aged"].get((sym, cat))
        if got is None:
            return None
        payload, cached_at = got
        if datetime.now(timezone.utc) - cached_at > timedelta(hours=max_age_hours):
            return None
        return payload, cached_at

    monkeypatch.setattr(es.ETFService, "_tier2_get",
                        staticmethod(lambda sym, cat: store["tier2"].get((sym, cat))))
    monkeypatch.setattr(es.ETFService, "_tier2_get_aged", staticmethod(aged))
    monkeypatch.setattr(es.ETFService, "_tier2_put",
                        staticmethod(lambda sym, cat, payload: store["puts"].append((sym, cat))))
    return store


def _svc(fmp):
    svc = es.ETFService.__new__(es.ETFService)
    svc.fmp = fmp
    return svc


def _bundle(symbol="VOO", *, holders=True, sectors=True, info=True):
    return {
        "profile": {"companyName": f"{symbol} Fund"},
        "etf_info": ({"name": f"{symbol} ETF", "assetClass": "Equity",
                      "updatedAt": "2026-12-01 05:00:00",
                      "sectorsList": _sectors(VOO_SECTORS) if sectors else []} if info else {}),
        "holders": _holders(VOO_HOLDERS) if holders else [],
        "sector_weights": ([{"sector": s, "weightPercentage": w} for s, w in VOO_SECTORS]
                           if sectors else []),
        "dividends": [],
    }


@pytest.mark.asyncio
async def test_cold_read_is_four_fmp_calls_and_warm_is_zero(etf_store):
    fmp = _FakeETFFMP()
    svc = _svc(fmp)
    first = await svc.get_fund_composition(" voo ")
    assert sorted(n for n, _ in fmp.calls) == ["holders", "info", "profile", "sectors"]
    assert first["available"] is True and first["symbol"] == "VOO"
    assert first["as_of"] == "2026-12-08" and first["holders_complete"] is False
    assert etf_store["puts"] == [("VOO", "fundamentals")]
    fmp.calls.clear()
    second = await svc.get_fund_composition("VOO")
    assert fmp.calls == [] and second == first
    assert lt.parse_fund("VOO", second).sectors_split


@pytest.mark.asyncio
async def test_fresh_tier2_row_is_zero_fmp_calls(etf_store):
    etf_store["tier2"][("VOO", "fundamentals")] = _bundle()
    fmp = _FakeETFFMP()
    etf_store["aged"].clear()
    out = await _svc(fmp).get_fund_composition("VOO")
    assert fmp.calls == [] and out["available"] is True
    assert "etf:fund:VOO" in es._cache


@pytest.mark.asyncio
async def test_a_week_old_row_is_used_but_never_reaches_the_shared_key(etf_store):
    etf_store["aged"][("VOO", "fundamentals")] = (
        _bundle(), datetime.now(timezone.utc) - timedelta(days=3))
    fmp = _FakeETFFMP()
    out = await _svc(fmp).get_fund_composition("VOO")
    assert fmp.calls == [] and out["available"] is True
    assert out["as_of"] == "2026-12-01"
    assert "etf:fund:VOO" not in es._cache and "etf:fund_lt:VOO" in es._cache
    # The lookthrough-only entry expires with the allowance, never past 12 h.
    ttl = es._cache["etf:fund_lt:VOO"][2]
    assert 0 < ttl <= es._FUNDAMENTALS_TTL
    # The ETF screen's own read still builds fresh.
    await _svc(fmp)._get_fundamentals("VOO")
    assert len(fmp.calls) == 4


@pytest.mark.asyncio
async def test_rows_past_the_allowance_or_without_etf_info_trigger_a_cold_build(etf_store):
    etf_store["aged"][("OLD", "fundamentals")] = (
        _bundle("OLD"), datetime.now(timezone.utc) - timedelta(days=8))
    etf_store["aged"][("NOINFO", "fundamentals")] = (
        _bundle("NOINFO", info=False), datetime.now(timezone.utc) - timedelta(days=1))
    etf_store["aged"][("THIN", "fundamentals")] = (
        _bundle("THIN", holders=False, sectors=False), datetime.now(timezone.utc) - timedelta(days=1))
    etf_store["aged"][("BADINFO", "fundamentals")] = (
        {**_bundle("BADINFO"), "etf_info": ["not", "a", "dict"]},
        datetime.now(timezone.utc) - timedelta(days=1))
    etf_store["aged"][("LIST", "fundamentals")] = (
        ["not a bundle"], datetime.now(timezone.utc) - timedelta(days=1))
    fmp = _FakeETFFMP()
    for sym in ("OLD", "NOINFO", "THIN", "BADINFO", "LIST"):
        out = await _svc(fmp).get_fund_composition(sym)
        assert out["available"] is True, sym
        assert f"etf:fund_lt:{sym}" not in es._cache
    assert len(fmp.calls) == 20


@pytest.mark.asyncio
async def test_max_age_zero_never_reads_an_aged_row(etf_store, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_LOOKTHROUGH_MAX_AGE_DAYS", 0)
    etf_store["aged"][("VOO", "fundamentals")] = (
        _bundle(), datetime.now(timezone.utc) - timedelta(days=1))
    fmp = _FakeETFFMP()
    await _svc(fmp).get_fund_composition("VOO")
    assert etf_store["aged_reads"] == 0 and len(fmp.calls) == 4


@pytest.mark.asyncio
async def test_thin_bundle_is_kept_briefly_in_memory_and_never_persisted(etf_store, caplog):
    fmp = _FakeETFFMP({"GLD": {"holders": [], "sectors": [],
                               "info": {"name": "SPDR Gold", "assetClass": "Commodity"}}})
    out = await _svc(fmp).get_fund_composition("GLD")
    assert etf_store["puts"] == []
    assert es._cache["etf:fund:GLD"][2] == es._FUNDAMENTALS_THIN_TTL
    assert "NO holdings and NO sector weightings" in caplog.text
    assert lt.parse_fund("GLD", out).bucket == lt.COMMODITIES_BUCKET


def _expire(key):
    ts, value, ttl = es._cache[key]
    es._cache[key] = (ts - ttl - 1, value, ttl)


@pytest.mark.asyncio
async def test_every_leg_failing_is_unavailable_and_not_cached(etf_store):
    fmp = _FakeETFFMP(raise_all=True)
    out = await _svc(fmp).get_fund_composition("VOO")
    assert out["available"] is False
    assert "etf:fund:VOO" not in es._cache and etf_store["puts"] == []
    assert lt.parse_fund("VOO", out).reason == lt.REASON_UNAVAILABLE
    # Backed off, not cached as data: the next loads within the memo ask FMP nothing ...
    assert es._cache["etf:fund_na:VOO"][2] == es._FUND_UNAVAILABLE_MEMO_TTL
    fmp.calls.clear()
    again = await _svc(fmp).get_fund_composition("VOO")
    assert fmp.calls == [] and again == {"symbol": "VOO", "available": False}
    assert _svc(fmp).peek_fund_composition("VOO") == {"symbol": "VOO", "available": False}
    # ... and once it lapses, the fund is read again (and recovers).
    _expire("etf:fund_na:VOO")
    fmp.raise_all = False
    healed = await _svc(fmp).get_fund_composition("VOO")
    assert len(fmp.calls) == 4 and lt.parse_fund("VOO", healed).sectors_split
    assert "etf:fund_na:VOO" not in es._cache


@pytest.mark.asyncio
async def test_a_failed_etf_info_leg_is_kept_briefly_and_never_persisted(etf_store, caplog):
    fmp = _FakeETFFMP(fail_once={"info"})
    svc = _svc(fmp)
    first = await svc.get_fund_composition("VOO")
    # Holders and sectors came back, but etf/info RAISED (a 429): never persisted, kept
    # only `_FUNDAMENTALS_FAILED_LEG_TTL` in memory, and the fund reads "unavailable".
    assert etf_store["puts"] == []
    assert es._cache["etf:fund:VOO"][2] == es._FUNDAMENTALS_FAILED_LEG_TTL
    assert "the etf_info leg(s) FAILED" in caplog.text
    # The twin of the "no info" case above: here the leg RAISED, so it stays the PASSING
    # "unavailable" (`etf_info_failed`), never the lasting "no_breakdown".
    assert first["etf_info_failed"] is True
    assert es._cache["etf:fund:VOO"][1]["failed_legs"] == ["etf_info"]
    assert lt.parse_fund("VOO", first).reason == lt.REASON_UNAVAILABLE
    assert lt.is_transient_reason(lt.parse_fund("VOO", first).reason)
    # The next load inside the window asks nothing (no FMP, no Tier-2 read).
    fmp.calls.clear()
    reads = etf_store["aged_reads"]
    second = await svc.get_fund_composition("VOO")
    assert fmp.calls == [] and etf_store["aged_reads"] == reads
    assert second["etf_info_failed"] is True                      # the memo's fallback
    assert lt.parse_fund("VOO", second).reason == lt.REASON_UNAVAILABLE
    # After the window: one rebuild, which succeeds, is split and IS persisted.
    _expire("etf:fund:VOO")
    _expire("etf:fund_na:VOO")
    third = await svc.get_fund_composition("VOO")
    assert len(fmp.calls) == 4 and etf_store["puts"] == [("VOO", "fundamentals")]
    assert lt.parse_fund("VOO", third).sectors_split
    assert es._cache["etf:fund:VOO"][2] == es._FUNDAMENTALS_TTL
    # A clean (persisted) bundle never carries the failed-leg marker.
    assert "failed_legs" not in es._cache["etf:fund:VOO"][1]
    assert third["etf_info_failed"] is False


@pytest.mark.asyncio
async def test_a_failed_info_leg_past_the_gate_is_still_passing(etf_store):
    """etf/info AND the profile raised, holdings empty, sector weights present: the
    every-call-failed gate returns the bundle uncached — it must still say the info leg
    FAILED (marked before the gate), never read as "FMP has no info" (lasting)."""
    fmp = _FakeETFFMP({"VOO": {"holders": []}}, fail_once={"info", "profile"})
    out = await _svc(fmp).get_fund_composition("VOO")
    assert etf_store["puts"] == [] and "etf:fund:VOO" not in es._cache
    assert out["available"] is True and out["etf_info_present"] is False
    assert out["etf_info_failed"] is True
    assert lt.parse_fund("VOO", out).reason == lt.REASON_UNAVAILABLE


@pytest.mark.asyncio
async def test_a_failed_profile_leg_alone_is_not_an_info_failure(etf_store):
    """A RAISED leg other than etf/info (the profile here) never marks the info as
    failed: with info present the fund is read as usual."""
    fmp = _FakeETFFMP(fail_once={"profile"})
    out = await _svc(fmp).get_fund_composition("VOO")
    assert es._cache["etf:fund:VOO"][1]["failed_legs"] == ["profile"]
    assert out["etf_info_failed"] is False and out["etf_info_present"] is True
    assert lt.parse_fund("VOO", out).reason is None


@pytest.mark.parametrize("bundle,failed", [
    ({"etf_info": {}, "holders": [{"asset": "AAPL", "weightPercentage": 5}]}, False),
    ({"etf_info": {}, "failed_legs": ["etf_info"]}, True),
    ({"etf_info": {}, "failed_legs": ["profile", "etf_info"]}, True),
    ({"etf_info": {}, "failed_legs": ["profile"]}, False),
    ({"etf_info": {}, "failed_legs": "etf_info"}, False),       # not a list: not a marker
    ({"etf_info": {}, "failed_legs": None}, False),
    ({"etf_info": {}, "failed_legs": [None, 7]}, False),
])
def test_composition_reads_the_failed_leg_marker_strictly(bundle, failed):
    comp_ = es._composition_from_bundle("X", bundle, fetched_at=None)
    assert comp_["etf_info_failed"] is failed


@pytest.mark.asyncio
async def test_a_cancelled_leg_is_a_failed_leg_never_a_value(etf_store):
    class _CancelledInfo(_FakeETFFMP):
        async def get_etf_info(self, symbol):
            await self._leg("info", symbol)
            raise asyncio.CancelledError()      # e.g. the client closing its in-flight leader

    svc = _svc(_CancelledInfo())
    bundle = await svc._get_fundamentals("VOO")
    assert bundle["etf_info"] == {} and etf_store["puts"] == []
    assert es._cache["etf:fund:VOO"][2] == es._FUNDAMENTALS_FAILED_LEG_TTL


@pytest.mark.asyncio
async def test_a_failed_profile_leg_is_not_persisted_but_still_looks_through(etf_store):
    fmp = _FakeETFFMP(fail_once={"profile"})
    out = await _svc(fmp).get_fund_composition("VOO")
    assert etf_store["puts"] == []
    assert es._cache["etf:fund:VOO"][2] == es._FUNDAMENTALS_FAILED_LEG_TTL
    assert lt.parse_fund("VOO", out).sectors_split      # etf/info itself was read


@pytest.mark.asyncio
async def test_a_failed_etf_info_leg_falls_back_to_the_last_good_row(etf_store):
    # The ETF screen built while etf/info was failing: its shared entry has no info.
    etf_store["aged"][("VOO", "fundamentals")] = (
        _bundle(), datetime.now(timezone.utc) - timedelta(days=2))
    fmp = _FakeETFFMP(fail_once={"info"})
    svc = _svc(fmp)
    screen = await svc._get_fundamentals("VOO")
    assert screen["etf_info"] == {} and etf_store["puts"] == []
    fmp.calls.clear()
    out = await svc.get_fund_composition("VOO")
    # Look-through reads the last good row (2 days old, kept only under its own key) ...
    assert fmp.calls == [] and lt.parse_fund("VOO", out).sectors_split
    assert out["as_of"] == "2026-12-01" and "etf:fund_lt:VOO" in es._cache
    # ... and the shared entry the screen reads is untouched by it.
    assert es._cache["etf:fund:VOO"][1]["etf_info"] == {}
    assert "etf:fund_na:VOO" not in es._cache


@pytest.mark.asyncio
async def test_no_info_and_no_older_row_backs_off_instead_of_rereading(etf_store):
    fmp = _FakeETFFMP({"ODD": {"info": {}}})        # etf/info answers {} (a 404): persisted
    svc = _svc(fmp)
    first = await svc.get_fund_composition("ODD")
    # Read FINE, FMP simply has no fund info: a LASTING "no breakdown" (shown whole, the
    # answer `complete`), never the passing "could not be broken down right now".
    assert first["etf_info_present"] is False and first["etf_info_failed"] is False
    fv = lt.parse_fund("ODD", first)
    assert fv.reason == lt.REASON_NO_BREAKDOWN and not lt.is_transient_reason(fv.reason)
    assert (fv.sectors_status, fv.holdings_status, fv.bucket) == (lt.WHOLE, lt.WHOLE,
                                                                   lt.FUND_BUCKET)
    assert etf_store["puts"] == [("ODD", "fundamentals")]
    assert "etf:fund_na:ODD" in es._cache
    fmp.calls.clear()
    reads = etf_store["aged_reads"]
    for _ in range(3):
        again = await svc.get_fund_composition("ODD")
        assert lt.parse_fund("ODD", again).reason == lt.REASON_NO_BREAKDOWN
    assert fmp.calls == [] and etf_store["aged_reads"] == reads


# Every ETF leg answers EMPTY and none raises: what FMP's ETF package says for a symbol it
# does not cover (a mutual or closed-end fund stored as "etf", a brand-new listing).
_EMPTY_FUND = {"CEF": {"info": {}, "holders": [], "sectors": []}}


def _empty_profile(fmp, monkeypatch):
    async def profile(symbol):
        await fmp._leg("profile", symbol)
        return {}

    monkeypatch.setattr(fmp, "get_company_profile", profile)


@pytest.mark.parametrize("profile_empty", [False, True])
@pytest.mark.asyncio
async def test_a_fund_fmp_has_nothing_for_is_lasting_on_every_load(etf_store, monkeypatch,
                                                                    profile_empty):
    """The REAL reader on an every-leg-empty fund reports ``available: False`` — still a
    clean read, so `no_breakdown` (lasting) on the first load AND on every load the memo
    answers, never the passing "unavailable". With the profile empty too the degradation
    gate caches no bundle at all, so the memo itself must carry the verdict."""
    fmp = _FakeETFFMP(_EMPTY_FUND)
    if profile_empty:
        _empty_profile(fmp, monkeypatch)
    svc = _svc(fmp)
    for _ in range(3):
        out = await svc.get_fund_composition("CEF")
        assert out["available"] is False and out["etf_info_failed"] is False
        fv = lt.parse_fund("CEF", out)
        assert fv.reason == lt.REASON_NO_BREAKDOWN and not lt.is_transient_reason(fv.reason)
        assert (fv.sectors_status, fv.holdings_status, fv.bucket) == (
            lt.WHOLE, lt.WHOLE, lt.FUND_BUCKET)
    # One build (4 FMP calls), never persisted; the next loads ask FMP nothing.
    assert len(fmp.calls) == 4 and etf_store["puts"] == []
    assert ("etf:fund:CEF" in es._cache) is (not profile_empty)
    memo = es._cache["etf:fund_na:CEF"][1]
    assert isinstance(memo, dict) and memo["etf_info_failed"] is False
    assert lt.parse_fund("CEF", svc.peek_fund_composition("CEF")).reason == lt.REASON_NO_BREAKDOWN
    # An answer is a copy: a caller mutating it never changes the memo.
    out["holders"].append({"asset": "AAPL", "weightPercentage": 50.0})
    out["etf_info_failed"] = True
    assert es._cache["etf:fund_na:CEF"][1]["holders"] == []
    assert es._cache["etf:fund_na:CEF"][1]["etf_info_failed"] is False
    # After the window: the cached thin bundle (profile present) answers with no FMP call;
    # with nothing cached, one rebuild — and the same lasting verdict either way.
    fmp.calls.clear()
    _expire("etf:fund_na:CEF")
    again = await svc.get_fund_composition("CEF")
    assert lt.parse_fund("CEF", again).reason == lt.REASON_NO_BREAKDOWN
    assert len(fmp.calls) == (4 if profile_empty else 0)
    assert isinstance(es._cache["etf:fund_na:CEF"][1], dict)


@pytest.mark.asyncio
async def test_a_failed_info_read_keeps_the_bare_memo_then_heals_to_lasting(etf_store,
                                                                            monkeypatch):
    """The memo carries a verdict ONLY for a clean read: an etf/info leg that RAISED (with
    nothing else to cache) leaves the bare marker, which answers the passing
    ``{symbol, available: False}`` — and the clean rebuild after it is lasting."""
    fmp = _FakeETFFMP(_EMPTY_FUND, fail_once={"info"})
    _empty_profile(fmp, monkeypatch)
    svc = _svc(fmp)
    first = await svc.get_fund_composition("CEF")
    assert first["etf_info_failed"] is True
    assert lt.parse_fund("CEF", first).reason == lt.REASON_UNAVAILABLE
    assert es._cache["etf:fund_na:CEF"][1] is True and "etf:fund:CEF" not in es._cache
    fmp.calls.clear()
    second = await svc.get_fund_composition("CEF")
    assert fmp.calls == [] and second == {"symbol": "CEF", "available": False}
    assert lt.is_transient_reason(lt.parse_fund("CEF", second).reason)
    _expire("etf:fund_na:CEF")
    third = await svc.get_fund_composition("CEF")
    assert len(fmp.calls) == 4 and third["etf_info_failed"] is False
    assert lt.parse_fund("CEF", third).reason == lt.REASON_NO_BREAKDOWN
    assert isinstance(es._cache["etf:fund_na:CEF"][1], dict)


@pytest.mark.parametrize("comp_,stored", [
    ({"symbol": "X", "available": False, "etf_info_present": False,
      "etf_info_failed": False}, "dict"),
    ({"symbol": "X", "available": True, "etf_info_present": False, "etf_info_failed": False,
      "holders": [{"asset": "AAPL", "weightPercentage": 5.0}]}, "dict"),
    ({"symbol": "X", "available": False, "etf_info_present": False,
      "etf_info_failed": True}, True),
    ({"symbol": "X", "available": False}, True),                 # markerless: a failure
    ({"symbol": "X", "available": False, "etf_info_present": False,
      "etf_info_failed": 0}, True),
    ({"symbol": "X", "available": True, "etf_info_present": True,
      "etf_info_failed": False}, True),                           # not a no-info read
    (None, True), ("junk", True), ([], True),
])
def test_the_memo_keeps_only_a_clean_no_info_read(etf_store, comp_, stored):
    es._remember_unavailable("X", "test", comp_)
    memo = es._cache["etf:fund_na:X"][1]
    if stored == "dict":
        assert isinstance(memo, dict) and memo == es._copy_composition(comp_)
        assert memo is not comp_
        answer, _ = es._composition_memory("X")
        assert lt.parse_fund("X", answer).reason == lt.REASON_NO_BREAKDOWN
    else:
        assert memo is True
        answer, _ = es._composition_memory("X")
        assert answer == {"symbol": "X", "available": False}
        assert lt.parse_fund("X", answer).reason == lt.REASON_UNAVAILABLE


@pytest.mark.asyncio
async def test_peek_answers_from_memory_only(etf_store):
    fmp = _FakeETFFMP()
    svc = _svc(fmp)
    assert svc.peek_fund_composition("VOO") is None          # cold: only I/O can answer
    assert fmp.calls == [] and etf_store["aged_reads"] == 0
    warm = await svc.get_fund_composition("VOO")
    assert svc.peek_fund_composition(" voo ") == warm
    for bad in (None, "", 7):
        assert svc.peek_fund_composition(bad) is None


def test_peek_never_raises(monkeypatch, caplog):
    def boom(*a, **k):
        raise RuntimeError("cache exploded")

    monkeypatch.setattr(es, "_composition_memory", boom)
    assert _svc(_FakeETFFMP()).peek_fund_composition("VOO") is None
    assert "ETF fund composition peek failed for VOO" in caplog.text


@pytest.mark.asyncio
async def test_a_build_that_raises_is_logged_with_its_stack(etf_store, monkeypatch, caplog):
    def boom(sym, cat):
        raise RuntimeError("supabase down")

    monkeypatch.setattr(es.ETFService, "_tier2_get", staticmethod(boom))
    await _svc(_FakeETFFMP()).get_fund_composition("VOO")
    rec = next(r for r in caplog.records
               if r.getMessage().startswith("ETF fundamentals build failed for VOO"))
    assert rec.exc_info is not None and rec.exc_info[0] is RuntimeError


@pytest.mark.asyncio
async def test_shutdown_cancels_running_fundamentals_builds(etf_store):
    fmp = _FakeETFFMP(delay=5.0)
    svc = _svc(fmp)
    reader = asyncio.create_task(svc._get_fundamentals("VOO"))
    await asyncio.sleep(0.01)
    build = es._fundamentals_inflight["VOO"]
    await es.shutdown_fundamentals_builds(timeout=1.0)
    assert build.cancelled() and not es._fundamentals_inflight
    with pytest.raises(asyncio.CancelledError):
        await reader
    assert etf_store["puts"] == []
    await es.shutdown_fundamentals_builds(timeout=1.0)       # nothing left: a no-op


@pytest.mark.asyncio
async def test_get_fund_composition_never_raises(etf_store, monkeypatch, caplog):
    def boom(sym, cat):
        raise RuntimeError("supabase down")

    monkeypatch.setattr(es.ETFService, "_tier2_get", staticmethod(boom))
    out = await _svc(_FakeETFFMP()).get_fund_composition("VOO")
    assert out == {"symbol": "VOO", "available": False}
    assert "ETF fund composition failed for VOO" in caplog.text
    assert await _svc(_FakeETFFMP()).get_fund_composition("") == {"symbol": "", "available": False}
    assert await _svc(_FakeETFFMP()).get_fund_composition(None) == {"symbol": "", "available": False}


@pytest.mark.asyncio
async def test_concurrent_readers_share_one_fundamentals_build(etf_store):
    fmp = _FakeETFFMP(delay=0.05)
    svc = _svc(fmp)
    results = await asyncio.gather(svc.get_fund_composition("VOO"),
                                   svc.get_fund_composition("VOO"),
                                   svc._get_fundamentals("VOO"))
    assert len(fmp.calls) == 4
    assert results[0] == results[1]
    assert not es._fundamentals_inflight


@pytest.mark.asyncio
async def test_a_cancelled_reader_never_fails_the_shared_build(etf_store):
    fmp = _FakeETFFMP(delay=0.05)
    svc = _svc(fmp)
    first = asyncio.create_task(svc._get_fundamentals("VOO"))
    second = asyncio.create_task(svc._get_fundamentals("VOO"))
    await asyncio.sleep(0.01)
    first.cancel()
    bundle = await second
    assert bundle["holders"] and len(fmp.calls) == 4
    with pytest.raises(asyncio.CancelledError):
        await first


@pytest.mark.asyncio
async def test_at_most_two_cold_fund_builds_at_once(etf_store):
    fmp = _FakeETFFMP(delay=0.03)
    svc = _svc(fmp)
    outs = await asyncio.gather(*(svc.get_fund_composition(s)
                                  for s in ("A", "B", "C", "D", "E")))
    assert all(o["available"] for o in outs)
    assert fmp.max_active == es._FUND_COMPOSITION_COLD_BUILDS == 2
    assert len(fmp.calls) == 20


def test_degradation_gate_text_stays_in_get_fundamentals():
    import inspect

    src = inspect.getsource(es.ETFService._get_fundamentals)
    src = "\n".join(re.sub(r"#.*$", "", line) for line in src.splitlines())
    assert "_profile_has_data" in src and "_FUNDAMENTALS_THIN_TTL" in src
    assert src.index("_FUNDAMENTALS_THIN_TTL") < src.index("self._tier2_put")
    assert src.index("_FUNDAMENTALS_FAILED_LEG_TTL") < src.index("self._tier2_put")


def test_tier2_get_aged_reads_by_age(monkeypatch):
    rows = {"ok": None}

    class _Q:
        def __init__(self, data):
            self.data = data

        def table(self, *_):
            return self

        def select(self, *_):
            return self

        def eq(self, *_):
            return self

        def limit(self, *_):
            return self

        def execute(self):
            if isinstance(self.data, Exception):
                raise self.data
            return type("R", (), {"data": self.data})()

    import app.database as db

    now = datetime.now(timezone.utc)
    monkeypatch.setattr(db, "get_supabase", lambda: _Q(
        [{"response_json": {"x": 1}, "cached_at": (now - timedelta(days=3)).isoformat()}]))
    got = es.ETFService._tier2_get_aged("VOO", "fundamentals", 168.0)
    assert got is not None and got[0] == {"x": 1}
    assert es.ETFService._tier2_get_aged("VOO", "fundamentals", 24.0) is None
    monkeypatch.setattr(db, "get_supabase", lambda: _Q(
        [{"response_json": {}, "cached_at": "not a date"}]))
    assert es.ETFService._tier2_get_aged("VOO", "fundamentals", 168.0) is None
    monkeypatch.setattr(db, "get_supabase", lambda: _Q(RuntimeError("down")))
    assert es.ETFService._tier2_get_aged("VOO", "fundamentals", 168.0) is None
    monkeypatch.setattr(db, "get_supabase", lambda: _Q([]))
    assert es.ETFService._tier2_get_aged("VOO", "fundamentals", 168.0) is None
    del rows


# ── Service wiring (v2): score_holdings with funds, the route path, the switch ──────────


def test_v2_single_looked_through_fund_is_scored(v2):
    views = {"VOO": lt.parse_fund("VOO", comp())}
    r = pis.score_holdings([_h("VOO", 10_000.0, asset_type="etf")], funds=views)
    assert r is not None and r.scoring_version == 2 and r.holdings_count == 1
    assert [s.key for s in r.sub_scores] == ["position", "sector"]
    assert r.sub_scores[0].label == "Holdings Spread" and r.sub_scores[0].max_points == 60
    assert r.sub_scores[0].detail.endswith(", counting fund holdings")
    assert r.sub_scores[0].detail.startswith("Largest: VOO 100% · weighted like ")
    assert r.sector_count == 11
    assert r.look_through.status == lt.STATUS_COMPLETE
    assert r.marketcap_allocations[0].name == lt.FUND_BUCKET
    assert lt.SMALLER_SECTORS in [s.name for s in r.sector_allocations]
    assert r.sector_rollup and all(x.name not in (lt.OTHER_LABEL, lt.FUND_BUCKET)
                                   for x in r.sector_rollup)
    assert r.effective_holdings == round(
        b.effective_count(lt.build_book([lt.DirectHolding("VOO", 1.0, "fund")],
                                        views).exposures.positions.values()), 1)


def test_v2_single_unread_fund_is_not_scored(v2):
    views = {"VOO": lt.not_read("VOO", lt.REASON_PENDING)}
    assert pis.score_holdings([_h("VOO", 10_000.0, asset_type="etf")], funds=views) is None
    assert pis.score_holdings([_h("AAPL", 1.0, T)]) is None


def test_v2_without_look_through_has_no_block_and_funds_are_unknown(v2):
    r = pis.score_holdings([_h("VOO", 9000.0, asset_type="etf"), _h("AAPL", 1000.0, T)])
    assert r.look_through is None and r.score == 4
    assert {a.name for a in r.sector_allocations} == {lt.FUND_BUCKET, T}
    assert r.sub_scores[1].detail == "Technology holds 10% of value · sector unknown for 90%"


def test_v2_bond_only_book_is_holdings_only(v2):
    views = {s: lt.parse_fund(s, comp(s, asset_class="Fixed Income")) for s in ("BND", "AGG")}
    r = pis.score_holdings([_h("BND", 5000.0, asset_type="etf"), _h("AGG", 5000.0, asset_type="etf")],
                           funds=views)
    assert [s.key for s in r.sub_scores] == ["position"] and r.sub_scores[0].max_points == 100
    assert r.sector_count == 0 and r.score == 23
    assert [a.name for a in r.sector_allocations] == [lt.BONDS_BUCKET]
    assert r.concentration.top_sector == lt.BONDS_BUCKET
    assert r.concentration.top_sector_industries == []


def test_v2_index_and_commodity_symbols_are_unknown_not_sectors(v2):
    r = pis.score_holdings([_h("^GSPC", 1.0, "Technology", asset_type="index"),
                            _h("GCUSD", 1.0, None, asset_type="commodity"),
                            _h("AAPL", 1.0, T)])
    assert r.score == 22 and r.sector_count == 1
    assert {a.name: a.percentage for a in r.sector_allocations} == {T: 33.3, lt.OTHER_LABEL: 66.7}


def test_v2_market_cap_never_changes_the_score(v2):
    """P5: size is display-only."""
    base = [_h("AAPL", 3.0, T, market_cap=3e12), _h("JPM", 2.0, F, market_cap=6e11),
            _h("XOM", 1.0, E, market_cap=4e11)]
    alt = [_h("AAPL", 3.0, T, market_cap=1e9), _h("JPM", 2.0, F, market_cap=None),
           _h("XOM", 1.0, E, market_cap=float("nan"))]
    a, c = pis.score_holdings(base), pis.score_holdings(alt)
    assert (a.score, a.sub_scores) == (c.score, c.sub_scores)
    assert {m.name for m in c.marketcap_allocations} == {"Small Cap", pis.UNKNOWN_CAP}


def test_v2_reserved_labels_never_become_sectors(v2):
    r = pis.score_holdings([_h("A", 1.0, "Funds"), _h("B", 1.0, "Smaller sectors"),
                            _h("C", 1.0, "Bonds"), _h("D", 1.0, T)])
    assert r.sector_count == 1
    assert {a.name for a in r.sector_allocations} == {T, lt.OTHER_LABEL}


def test_v2_garbage_values_are_left_out(v2):
    r = pis.score_holdings([_h("A", float("nan"), T), _h("B", float("inf"), F),
                            _h("C", -5.0, E), _h("D", 0.0, E), _h("E", 1.0, T), _h("F", 1.0, F)])
    assert r.holdings_count == 2 and r.total_value == 2.0 and r.score == 29


def test_v2_response_round_trips_and_omits_only_absent_new_fields(v2):
    r = pis.score_holdings([_h("AAPL", 1.0, T), _h("JPM", 1.0, F)])
    data = json.loads(r.model_dump_json())
    assert data["scoring_version"] == 2
    assert "look_through" not in data and "sector_rollup" not in data
    assert PortfolioInsightsResponse.model_validate(data).score == r.score


# ── The per-portfolio route: reads, cap, partial, the switch ─────────────────────────────


def _read(holdings):
    return pis._PortfolioRead(holdings=holdings,
                              statuses={h.ticker: pis.STATUS_SCORED for h in holdings})


def _service(holdings, source):
    svc = pis.PortfolioInsightsService.__new__(pis.PortfolioInsightsService)

    async def _read_portfolio(user_id, portfolio_id, *, enrich=True):
        return _read(holdings)

    svc._read_portfolio = _read_portfolio
    svc._fund_composition_source = lambda: source
    return svc


class _Source:
    def __init__(self, table):
        self.table = table
        self.calls = []

    async def __call__(self, sym):
        self.calls.append(sym)
        got = self.table.get(sym)
        if isinstance(got, Exception):
            raise got
        return got if got is not None else {"symbol": sym, "available": False}


@pytest.mark.asyncio
async def test_route_partial_when_a_fund_fails(v2, caplog):
    src = _Source({"VOO": comp("VOO")})
    svc = _service([_h("VOO", 6000.0, asset_type="etf"), _h("SCHD", 2000.0, asset_type="etf"),
                    _h("AAPL", 2000.0, T)], src)
    r = await svc.compute_insights_for_portfolio("u1", "p1")
    assert sorted(src.calls) == ["SCHD", "VOO"]
    assert r.look_through.status == lt.STATUS_PARTIAL
    schd = next(f for f in r.look_through.funds if f.symbol == "SCHD")
    assert schd.reason == lt.REASON_UNAVAILABLE and schd.bucket == lt.FUND_BUCKET
    assert any(a.name == lt.FUND_BUCKET for a in r.sector_allocations)
    rows = {h.ticker: h for h in r.holdings}
    assert rows["SCHD"].sector == lt.FUND_BUCKET and rows["SCHD"].size == lt.FUND_BUCKET
    assert rows["VOO"].sector == lt.FUND_BUCKET and rows["AAPL"].sector == T
    assert "portfolio=p1" in caplog.text and "SCHD" in caplog.text


@pytest.mark.asyncio
async def test_route_caps_the_funds_read_largest_first(v2, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_LOOKTHROUGH_MAX_FUNDS", 1)
    src = _Source({"VOO": comp("VOO"), "QQQ": comp("QQQ")})
    svc = _service([_h("QQQ", 3000.0, asset_type="etf"), _h("VOO", 5000.0, asset_type="etf"),
                    _h("AAPL", 2000.0, T)], src)
    r = await svc.compute_insights_for_portfolio("u1", "p1")
    assert src.calls == ["VOO"]
    qqq = next(f for f in r.look_through.funds if f.symbol == "QQQ")
    assert qqq.reason == lt.REASON_NOT_CHECKED and qqq.sectors_status == lt.WHOLE
    assert r.look_through.status == lt.STATUS_PARTIAL


@pytest.mark.asyncio
async def test_route_with_no_fund_reads_nothing(v2):
    src = _Source({})
    svc = _service([_h("AAPL", 1.0, T), _h("JPM", 1.0, F), _h("BTCUSD", 1.0, None,
                                                               asset_type="crypto")], src)
    r = await svc.compute_insights_for_portfolio("u1", "p1")
    assert src.calls == [] and r.look_through is None and r.scoring_version == 2


@pytest.mark.asyncio
async def test_route_survives_a_reader_bug(v2, monkeypatch, caplog):
    async def broken(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(lt, "read_funds", broken)
    svc = _service([_h("VOO", 6000.0, asset_type="etf"), _h("AAPL", 4000.0, T)], _Source({}))
    r = await svc.compute_insights_for_portfolio("u1", "p1")
    assert r.look_through.status == lt.STATUS_PARTIAL
    assert "look-through failed" in caplog.text


# ── A book short of the minimum only because a fund was not read: "try again", never null ─


class _SlowSource(_Source):
    """A fund read that outlives the answer's budget (cold FMP)."""

    async def __call__(self, sym):
        self.calls.append(sym)
        await asyncio.sleep(5.0)
        return comp(sym)


def _no_info(sym, *, failed):
    return {**comp(sym), "etf_info_present": False, "etf_info_failed": failed}


async def _raises_retry(svc):
    with pytest.raises(pis.PortfolioLookThroughUnavailableError) as exc:
        await svc.compute_insights_for_portfolio("u1", "p1")
    return exc.value


@pytest.mark.asyncio
async def test_single_fund_still_loading_answers_retry_never_null(v2, monkeypatch, caplog):
    """Only VOO, its read past the budget: not `200 null` (the app's "add another
    ticker") but the typed outage the app shows as "Couldn't load · Retry"."""
    monkeypatch.setattr(lt, "LOOKTHROUGH_BUDGET_SECONDS", 0.01)
    src = _SlowSource({})
    err = await _raises_retry(_service([_h("VOO", 10_000.0, asset_type="etf")], src))
    assert err.funds == {"VOO": lt.REASON_PENDING} and err.portfolio_id == "p1"
    # A subclass of the quote outage: every catch site of that one (the insights route,
    # the portfolio chat, the digest) answers "try again" for it too.
    assert isinstance(err, pis.PortfolioPricingUnavailableError) and err.unpriced == []
    from app.api.error_response import ErrorCode, classify_exception
    assert classify_exception(err) == (ErrorCode.FMP_UNAVAILABLE, 502)
    assert "VOO: pending" in str(err)
    assert "portfolio=p1" in caplog.text and "never null" in caplog.text
    await lt.shutdown_fund_reads(timeout=1.0)


@pytest.mark.parametrize("answer", [
    {"symbol": "VOO", "available": False},                 # a failed read, or its bare memo
    RuntimeError("reader bug"),                            # a read that raised
    "__failed_info__",                                     # the etf/info leg RAISED (429)
])
@pytest.mark.asyncio
async def test_single_fund_whose_read_failed_answers_retry(v2, answer):
    table = {"VOO": _no_info("VOO", failed=True) if answer == "__failed_info__" else answer}
    err = await _raises_retry(_service([_h("VOO", 10_000.0, asset_type="etf")], _Source(table)))
    assert err.funds == {"VOO": lt.REASON_UNAVAILABLE}


@pytest.mark.asyncio
async def test_a_failed_lookthrough_bug_on_a_single_fund_answers_retry(v2, monkeypatch):
    async def broken(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(lt, "read_funds", broken)
    err = await _raises_retry(_service([_h("VOO", 1.0, asset_type="etf")], _Source({})))
    assert err.funds == {"VOO": lt.REASON_UNAVAILABLE}


@pytest.mark.parametrize("composition", [
    _no_info("ODD", failed=False),                          # read fine, FMP has no fund info
    comp("ODD", sectors=None, holders=[]),                  # read fine, no breakdown at all
    comp("ODD", asset_class="Fixed Income"),                # a bond fund: one whole slice
    comp("ODD", name="ProShares UltraPro QQQ"),             # shown whole on its name
    comp("ODD", holders=[]),                                # split by sector, holdings whole
])
@pytest.mark.asyncio
async def test_single_fund_short_for_a_lasting_reason_keeps_null(v2, composition):
    """Read, and still one position: the book genuinely needs a second holding — today's
    `null` (iOS "add another ticker"), never an endless "Retry"."""
    src = _Source({"ODD": composition})
    r = await _service([_h("ODD", 10_000.0, asset_type="etf")], src).compute_insights_for_portfolio(
        "u1", "p1")
    assert r is None and src.calls == ["ODD"]


@pytest.mark.parametrize("profile_empty", [False, True])
@pytest.mark.asyncio
async def test_a_fund_fmp_has_nothing_for_keeps_null_through_the_real_reader(
        v2, etf_store, monkeypatch, profile_empty):
    """End to end with the REAL `ETFService` reader (its peek included): a book holding
    only a fund whose every ETF leg answers empty is short for a LASTING reason — `null`
    ("add another ticker") on every load, never an endless 502 "Retry". Beside a stock it
    is scored, shown whole as `no_breakdown`, and the answer is `complete`."""
    fmp = _FakeETFFMP(_EMPTY_FUND)
    if profile_empty:
        _empty_profile(fmp, monkeypatch)
    reader = _svc(fmp).get_fund_composition
    for _ in range(3):
        r = await _service([_h("CEF", 10_000.0, asset_type="etf")],
                           reader).compute_insights_for_portfolio("u1", "p1")
        assert r is None
    assert len(fmp.calls) == 4                              # one build, then memory only
    r = await _service([_h("CEF", 6_000.0, asset_type="etf"), _h("AAPL", 4_000.0, T)],
                       reader).compute_insights_for_portfolio("u1", "p1")
    assert r is not None and r.look_through.status == lt.STATUS_COMPLETE
    (cef,) = [f for f in r.look_through.funds if f.symbol == "CEF"]
    assert cef.reason == lt.REASON_NO_BREAKDOWN and cef.bucket == lt.FUND_BUCKET
    assert len(fmp.calls) == 4
    await lt.shutdown_fund_reads(timeout=1.0)


@pytest.mark.asyncio
async def test_single_fund_past_the_cap_keeps_null(v2, monkeypatch):
    """`not_checked` is configuration, not an outage: a retry would read nothing more."""
    monkeypatch.setattr(settings, "PORTFOLIO_LOOKTHROUGH_MAX_FUNDS", 0)
    src = _Source({"VOO": comp("VOO")})
    r = await _service([_h("VOO", 1.0, asset_type="etf")], src).compute_insights_for_portfolio(
        "u1", "p1")
    assert r is None and src.calls == []


@pytest.mark.asyncio
async def test_single_stock_and_empty_books_keep_null(v2):
    src = _Source({"VOO": {"symbol": "VOO", "available": False}})
    for book in ([_h("AAPL", 1.0, T)], [], [_h("AAPL", 0.0, T)],
                 # The failed fund has no value: the one VALUED position is a stock.
                 [_h("VOO", 0.0, asset_type="etf"), _h("AAPL", 5.0, T)]):
        assert await _service(book, src).compute_insights_for_portfolio("u1", "p1") is None
    assert src.calls == []


@pytest.mark.asyncio
async def test_an_unread_fund_beside_a_valued_holding_is_scored_partial_not_refused(v2):
    """Two positions with the fund unread: a (partial) score, never the outage."""
    src = _Source({})
    r = await _service([_h("VOO", 9_000.0, asset_type="etf"), _h("AAPL", 1_000.0, T)],
                       src).compute_insights_for_portfolio("u1", "p1")
    assert r is not None and r.look_through.status == lt.STATUS_PARTIAL
    two_unread = await _service([_h("VOO", 1.0, asset_type="etf"),
                                 _h("QQQ", 1.0, asset_type="etf")],
                                src).compute_insights_for_portfolio("u1", "p1")
    assert two_unread is not None and two_unread.holdings_count == 2


@pytest.mark.asyncio
async def test_one_failed_fund_entered_twice_or_beside_a_zero_row_answers_retry(v2):
    """Merged rows of one fund, or a fund beside a holding with no value, are still ONE
    valued position: the unread fund is all there is."""
    src = _Source({})
    for book in ([_h("VOO", 1.0, asset_type="etf"), _h("VOO", 2.0, asset_type="etf")],
                 [_h("VOO", 1.0, asset_type="etf"), _h("AAPL", 0.0, T)],
                 [_h("VOO", 1.0, asset_type="etf"), _h("AAPL", float("nan"), T)]):
        err = await _raises_retry(_service(book, src))
        assert err.funds == {"VOO": lt.REASON_UNAVAILABLE}


@pytest.mark.asyncio
async def test_switch_off_single_fund_reads_nothing_and_keeps_v1_null(monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_SCORING_V2_ENABLED", False)
    src = _Source({"VOO": {"symbol": "VOO", "available": False}})
    r = await _service([_h("VOO", 1.0, asset_type="etf")], src).compute_insights_for_portfolio(
        "u1", "p1")
    assert r is None and src.calls == []


def test_unread_funds_short_of_minimum_is_pure_and_narrow(v2):
    one = [_h("VOO", 1.0, asset_type="etf")]
    pending = {"VOO": lt.not_read("VOO", lt.REASON_PENDING)}
    assert pis._unread_funds_short_of_minimum(one, pending) == {"VOO": "pending"}
    assert pis._unread_funds_short_of_minimum(one, None) == {}
    assert pis._unread_funds_short_of_minimum(one, {}) == {}
    # Read and looked through (several positions): not short at all.
    assert pis._unread_funds_short_of_minimum(one, {"VOO": lt.parse_fund("VOO", comp())}) == {}
    # Unread, but beside a valued stock: two positions, the book is NOT short.
    assert pis._unread_funds_short_of_minimum(one + [_h("AAPL", 1.0, T)], pending) == {}
    for reason in (lt.REASON_NOT_CHECKED,):
        assert pis._unread_funds_short_of_minimum(one, {"VOO": lt.not_read("VOO", reason)}) == {}
    # Inf / overflowing values never reach a "try again".
    assert pis._unread_funds_short_of_minimum([_h("VOO", float("inf"), asset_type="etf")],
                                              pending) == {}
    assert pis._unread_funds_short_of_minimum([_h("VOO", 1e308, asset_type="etf"),
                                               _h("VOO", 1e308, asset_type="etf")],
                                              pending) == {}


@pytest.mark.asyncio
async def test_the_insights_route_answers_fmp_unavailable_for_an_unread_single_fund(v2, monkeypatch):
    """The ROUTE's contract, end to end: the route only catches the quote outage by name,
    so the subclass must reach that `except` and come out as the iOS error body — 502
    FMP_UNAVAILABLE — never a bare 500 and never `200 null`."""
    from app.api.v1.endpoints import portfolios as ep

    monkeypatch.setattr(ep, "_get_portfolio_or_404", lambda sb, uid, pid: {"id": pid})

    class _Svc:
        async def compute_insights_for_portfolio(self, user_id, portfolio_id):
            raise pis.PortfolioLookThroughUnavailableError(portfolio_id, {"VOO": "pending"})

    monkeypatch.setattr(ep, "PortfolioInsightsService", _Svc)
    resp = await ep.get_portfolio_insights("p1", user={"id": "u1"}, supabase=object())
    assert resp.status_code == 502
    body = json.loads(resp.body)
    assert body["error_code"] == "FMP_UNAVAILABLE"
    assert {"error_code", "message", "user_message"} <= set(body)


# The v1 answer for this book, produced by the PRE-v2 code (2026-12-10) — pinned byte for
# byte: the switch off must reproduce it exactly, with no new key.
_V1_PIN = (
    '{"score":65,"zone":"yellow","effective_holdings":3.8,"message":"Moderately diversified",'
    '"sector_count":4,"sub_scores":[{"key":"position","label":"Position Balance","points":35,'
    '"max_points":40,"zone":"green","detail":"Largest: AAPL 40% · weighted like 3.8 equal-size '
    'holdings"},{"key":"sector","label":"Sector Spread","points":28,"max_points":40,"zone":'
    '"green","detail":"Technology holds 65% of value · 4 groups"},{"key":"marketcap","label":'
    '"Market-Cap Mix","points":2,"max_points":20,"zone":"red","detail":"Mega Cap 92% · Crypto '
    '6% · Mid Cap 2%"}],"sector_allocations":[{"name":"Technology","percentage":65.0},{"name":'
    '"Financial Services","percentage":15.0},{"name":"Other","percentage":14.0},{"name":'
    '"Crypto","percentage":6.0}],"marketcap_allocations":[{"name":"Mega Cap","percentage":92.0},'
    '{"name":"Crypto","percentage":6.0},{"name":"Mid Cap","percentage":2.0}],"holdings_count":6,'
    '"total_value":10000.0,"computed_at":null,"holdings":null,"concentration":{"largest_ticker":'
    '"AAPL","largest_pct":40.0,"top3_pct":80.0,"top5_pct":98.0,"top_sector":"Technology",'
    '"top_sector_pct":65.0,"top_sector_industries":[{"name":"Consumer Electronics","percentage":'
    '40.0},{"name":"Software - Infrastructure","percentage":25.0}]}}'
)


def _pin_book():
    return [_h("AAPL", 4000.0, T, market_cap=3e12, industry="Consumer Electronics"),
            _h("MSFT", 2500.0, T, market_cap=3e12, industry="Software - Infrastructure"),
            _h("JPM", 1500.0, F, market_cap=6e11, industry="Banks - Diversified"),
            _h("SPY", 1200.0, None, asset_type="etf", market_cap=5e11),
            _h("BTCUSD", 600.0, None, asset_type="crypto", market_cap=None),
            _h("XYZ", 200.0, "N/A", market_cap=4e9),
            _h("TINY", 0.0, E, market_cap=1e9)]


def test_switch_off_is_v1_byte_for_byte(monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_SCORING_V2_ENABLED", False)
    assert pis.score_holdings(_pin_book()).model_dump_json() == _V1_PIN
    # Even when a caller passes fund views, v1 ignores them.
    views = {"SPY": lt.parse_fund("SPY", comp("SPY"))}
    assert pis.score_holdings(_pin_book(), funds=views).model_dump_json() == _V1_PIN


@pytest.mark.asyncio
async def test_switch_off_route_reads_no_fund_and_matches_v1(monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_SCORING_V2_ENABLED", False)
    src = _Source({"SPY": comp("SPY")})
    svc = _service(_pin_book(), src)
    r = await svc.compute_insights_for_portfolio("u1", "p1")
    assert src.calls == []
    expected = pis.PortfolioInsightsService._with_statuses(
        pis._score_holdings_v1(_pin_book()), _read(_pin_book()))
    got, want = json.loads(r.model_dump_json()), json.loads(expected.model_dump_json())
    got.pop("computed_at"), want.pop("computed_at")
    assert got == want
    assert not {"scoring_version", "look_through", "sector_rollup"} & set(got)
    spy = next(h for h in r.holdings if h.ticker == "SPY")
    assert spy.sector == pis.OTHER_SECTOR and spy.size == "Mega Cap"   # v1 buckets


# ── The ETF asset-type heal (v2 only) ────────────────────────────────────────────────────


class _HealFMP:
    def __init__(self, profiles):
        self.profiles = profiles
        self.asked = []

    async def get_company_profiles_batch(self, symbols):
        self.asked.append(list(symbols))
        return [p for p in self.profiles if p["symbol"] in symbols]


class _HealSB:
    def __init__(self):
        self.updates = []

    def table(self, name):
        sb = self

        class _Q:
            def update(self, payload):
                sb.updates.append(payload)
                return self

            def eq(self, *a):
                return self

            def execute(self):
                return type("R", (), {"data": []})()

        return _Q()


@pytest.mark.asyncio
async def test_enrich_heals_a_fund_stored_as_stock_under_v2(v2, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=pis.__name__)
    fmp = _HealFMP([{"symbol": "VOO", "isEtf": True, "sector": "", "marketCap": 5e11},
                    {"symbol": "THIN", "isEtf": False, "sector": "", "marketCap": 0}])
    sb = _HealSB()
    monkeypatch.setattr(pis, "get_fmp_client", lambda: fmp)
    monkeypatch.setattr(pis, "get_supabase", lambda: sb)
    monkeypatch.setattr(pis, "_profile_checked", {})
    svc = pis.PortfolioInsightsService.__new__(pis.PortfolioInsightsService)
    rows = [{"ticker": "VOO", "asset_type": "Stock", "sector": None, "market_cap": None},
            {"ticker": "THIN", "asset_type": None, "sector": None, "market_cap": None}]
    await svc._enrich_missing("u1", rows)
    assert rows[0]["asset_type"] == "etf" and rows[1]["asset_type"] is None
    assert {"asset_type": "etf", "market_cap": 5e11} in sb.updates
    assert "healing asset_type of VOO" in caplog.text
    # THIN: not a fund and nothing else to give — not asked again for a day.
    fmp.asked.clear()
    await svc._enrich_missing("u1", [{"ticker": "THIN", "asset_type": None, "sector": None,
                                      "market_cap": None}])
    assert fmp.asked == []


@pytest.mark.asyncio
async def test_enrich_does_not_heal_with_the_switch_off(monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_SCORING_V2_ENABLED", False)
    fmp = _HealFMP([{"symbol": "VOO", "isEtf": True, "sector": "", "marketCap": 5e11}])
    sb = _HealSB()
    monkeypatch.setattr(pis, "get_fmp_client", lambda: fmp)
    monkeypatch.setattr(pis, "get_supabase", lambda: sb)
    monkeypatch.setattr(pis, "_profile_checked", {})
    svc = pis.PortfolioInsightsService.__new__(pis.PortfolioInsightsService)
    rows = [{"ticker": "VOO", "asset_type": "Stock", "sector": None, "market_cap": None}]
    await svc._enrich_missing("u1", rows)
    assert rows[0]["asset_type"] == "Stock"
    assert all("asset_type" not in u for u in sb.updates)
    assert not any(k.endswith("|fund") for k in pis._profile_checked)


class _CacheSeam:
    """Stands in for `PortfolioInsightsService._cached_etf_tickers` (the zero-FMP sources).
    ``profiled`` = the tickers with a cached profile (None: every ticker asked has one)."""

    def __init__(self, etfs=(), fail=False, profiled=None, complete=True):
        self.etfs = set(etfs)
        self.fail = fail
        self.profiled = None if profiled is None else set(profiled)
        self.complete = complete
        self.asked = []

    async def __call__(self, tickers):
        self.asked.append(list(tickers))
        if self.fail:
            raise RuntimeError("supabase down")
        etfs = {t for t in tickers if t in self.etfs}
        profiled = set(tickers) if self.profiled is None else set(tickers) & self.profiled
        return pis._FundEvidence(etfs=frozenset(etfs), not_etfs=frozenset(profiled - etfs),
                                 complete=self.complete)


def _heal_service(monkeypatch, *, profiles=(), cache=None):
    fmp = _HealFMP(list(profiles))
    sb = _HealSB()
    seam = cache if cache is not None else _CacheSeam()
    monkeypatch.setattr(pis, "get_fmp_client", lambda: fmp)
    monkeypatch.setattr(pis, "get_supabase", lambda: sb)
    monkeypatch.setattr(pis, "_profile_checked", {})
    monkeypatch.setattr(pis.PortfolioInsightsService, "_cached_etf_tickers", staticmethod(seam))
    svc = pis.PortfolioInsightsService.__new__(pis.PortfolioInsightsService)
    return svc, fmp, sb, seam


@pytest.mark.asyncio
async def test_enrich_asks_for_a_sectorless_stock_row_only_once_a_day(v2, monkeypatch):
    svc, fmp, _sb, seam = _heal_service(monkeypatch, profiles=[
        {"symbol": "AAPL", "isEtf": False, "sector": "Technology", "marketCap": 3e12}])
    # A company row with sector + cap needs no FMP profile: never asked (the shared profile
    # cache is asked once whether it is an ETF; see below).
    await svc._enrich_missing("u1", [{"ticker": "MSFT", "asset_type": "Stock",
                                      "sector": "Technology", "market_cap": 3e12}])
    assert fmp.asked == [] and seam.asked == [["MSFT"]]


@pytest.mark.asyncio
async def test_enrich_heals_a_fund_whose_profile_carries_a_sector(v2, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=pis.__name__)
    svc, fmp, sb, _seam = _heal_service(monkeypatch, profiles=[
        {"symbol": "QQQ", "isEtf": True, "sector": "Financial Services",
         "industry": "Asset Management", "marketCap": 3e11}])
    rows = [{"ticker": "QQQ", "asset_type": "Stock", "sector": None, "market_cap": None}]
    await svc._enrich_missing("u1", rows)
    # Decided before the column fill wrote the issuer's sector into the row.
    assert rows[0]["asset_type"] == "etf"
    assert any(u.get("asset_type") == "etf" for u in sb.updates)
    assert "healing asset_type of QQQ" in caplog.text
    h = _h("QQQ", 1.0, rows[0]["sector"], asset_type=rows[0]["asset_type"])
    assert pis._v2_kind(h) == "fund"


@pytest.mark.asyncio
async def test_enrich_heals_a_sectored_stock_default_fund_from_the_profile_cache(v2, monkeypatch,
                                                                                 caplog):
    caplog.set_level(logging.INFO, logger=pis.__name__)
    seam = _CacheSeam(etfs={"VOO"})
    svc, fmp, sb, _ = _heal_service(monkeypatch, cache=seam)
    rows = [{"ticker": "VOO", "asset_type": "Stock", "sector": "Financial Services",
             "market_cap": 5e11},
            {"ticker": "AAPL", "asset_type": None, "sector": "Technology", "market_cap": 3e12},
            {"ticker": "BTCUSD", "asset_type": "Stock", "sector": "Crypto", "market_cap": 1e12},
            {"ticker": "MSFT", "asset_type": "stock", "sector": "Technology", "market_cap": 3e12}]
    await svc._enrich_missing("u1", rows)
    # One batched cache read (no FMP call): the coin and the DECLARED lower-case "stock"
    # row are never candidates.
    assert seam.asked == [["AAPL", "VOO"]] and fmp.asked == []
    assert rows[0]["asset_type"] == "etf" and sb.updates == [{"asset_type": "etf"}]
    assert rows[1]["asset_type"] is None and rows[3]["asset_type"] == "stock"
    assert "the cached FMP profile or the ETF screen's data says fund" in caplog.text
    # AAPL is not an ETF by the cache: not asked again for a day.
    await svc._enrich_missing("u1", [dict(rows[1])])
    assert seam.asked == [["AAPL", "VOO"]]


@pytest.mark.asyncio
async def test_a_failed_profile_cache_read_memoises_nothing(v2, monkeypatch, caplog):
    seam = _CacheSeam(fail=True)
    svc, _fmp, sb, _ = _heal_service(monkeypatch, cache=seam)
    row = {"ticker": "VOO", "asset_type": "Stock", "sector": "Financial Services",
           "market_cap": 5e11}
    await svc._enrich_missing("u1", [dict(row)])
    assert "fund check against the profile cache failed" in caplog.text and "user=u1" in caplog.text
    assert sb.updates == []
    seam.fail = False
    seam.etfs = {"VOO"}
    healed = dict(row)
    await svc._enrich_missing("u1", [healed])
    assert len(seam.asked) == 2 and healed["asset_type"] == "etf"


@pytest.mark.asyncio
async def test_a_declared_lowercase_stock_row_is_never_healed(v2, monkeypatch):
    svc, fmp, sb, seam = _heal_service(monkeypatch, profiles=[
        {"symbol": "SPY", "isEtf": True, "sector": "", "marketCap": 5e11}])
    rows = [{"ticker": "SPY", "asset_type": "stock", "sector": None, "market_cap": None}]
    await svc._enrich_missing("u1", rows)
    assert rows[0]["asset_type"] == "stock"
    assert all("asset_type" not in u for u in sb.updates)
    assert seam.asked == []


@pytest.mark.asyncio
async def test_the_profile_cache_heal_is_off_with_the_switch_off(monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_SCORING_V2_ENABLED", False)
    seam = _CacheSeam(etfs={"VOO"})
    svc, _fmp, sb, _ = _heal_service(monkeypatch, cache=seam)
    rows = [{"ticker": "VOO", "asset_type": "Stock", "sector": "Financial Services",
             "market_cap": 5e11}]
    await svc._enrich_missing("u1", rows)
    assert seam.asked == [] and rows[0]["asset_type"] == "Stock" and sb.updates == []


class _TwoTableSB:
    """`company_profile_cache` + `etf_snapshot_cache` reads (each its data or an error)."""

    def __init__(self, profiles, snapshots=()):
        self.data = {"company_profile_cache": profiles, "etf_snapshot_cache": list(snapshots)}
        self.asked = []

    def table(self, name):
        assert name in self.data, name
        sb = self

        class _Q:
            def __init__(self):
                self.filters = []

            def select(self, *_):
                return self

            def eq(self, col, value):
                self.filters.append(("eq", col, value))
                return self

            def in_(self, col, values):
                self.filters.append(("in", col, list(values)))
                return self

            def execute(self):
                sb.asked.append((name, self.filters))
                got = sb.data[name]
                if isinstance(got, Exception):
                    raise got
                return type("R", (), {"data": got})()

        return _Q()


def _snap(sym, info):
    return {"symbol": sym, "response_json": {**_bundle(sym), "etf_info": info}}


@pytest.fixture
def no_etf_memory(monkeypatch):
    monkeypatch.setattr(es, "_cache", {})


@pytest.mark.asyncio
async def test_cached_etf_tickers_reads_only_a_true_isetf_and_raises_on_failure(monkeypatch,
                                                                                 no_etf_memory):
    sb = _TwoTableSB([{"ticker": "voo ", "profile_json": {"isEtf": True}},
                      {"ticker": "SPY", "profile_json": {"isEtf": "true"}},
                      {"ticker": "VFIAX", "profile_json": {"isFund": True}},
                      {"ticker": "AAPL", "profile_json": {"isEtf": False}},
                      {"ticker": "BAD", "profile_json": "not a dict"},
                      {"ticker": None, "profile_json": {"isEtf": True}}, "junk"])
    monkeypatch.setattr(pis, "get_supabase", lambda: sb)
    got = await pis.PortfolioInsightsService._cached_etf_tickers(
        ["VOO", "SPY", "AAPL", "BAD", "NEW"])
    assert got.etfs == {"VOO"} and got.complete
    # A usable cached profile that is not an ETF is "not an ETF"; no row (NEW) or an
    # unusable one (BAD) is neither — never memoised for a day.
    assert got.not_etfs == {"SPY", "AAPL"}
    asked = dict(sb.asked)
    assert asked["company_profile_cache"] == [("in", "ticker", ["AAPL", "BAD", "NEW", "SPY", "VOO"])]
    assert asked["etf_snapshot_cache"] == [("eq", "category", "fundamentals"),
                                           ("in", "symbol", ["AAPL", "BAD", "NEW", "SPY", "VOO"])]
    monkeypatch.setattr(pis, "get_supabase", lambda: _TwoTableSB(RuntimeError("down")))
    with pytest.raises(RuntimeError):
        await pis.PortfolioInsightsService._cached_etf_tickers(["VOO"])


@pytest.mark.asyncio
async def test_cached_etf_tickers_takes_fund_info_from_the_etf_screens_data(monkeypatch,
                                                                            no_etf_memory):
    """No cached profile, but the ETF screen's `fundamentals` (any age) has fund info →
    a fund. A row whose etf/info answered empty (a stock opened on the ETF screen) is not
    evidence. 0 FMP calls (no FMP client is reachable here at all)."""
    monkeypatch.setattr(pis, "get_fmp_client", lambda: pytest.fail("FMP must not be asked"))
    sb = _TwoTableSB(
        [{"ticker": "MSFT", "profile_json": {"isEtf": False}}],
        [_snap("voo", {"name": "Vanguard S&P 500", "assetClass": "Equity"}),
         _snap("AAPL", {}), _snap("BADINFO", ["x"]), {"symbol": "LIST", "response_json": [1]},
         {"symbol": None, "response_json": _bundle("X")}, "junk",
         # A profile says "not an ETF", the ETF data names a fund (a mutual fund FMP's ETF
         # package does cover): the fund wins.
         _snap("MSFT", {"name": "odd"})])
    monkeypatch.setattr(pis, "get_supabase", lambda: sb)
    got = await pis.PortfolioInsightsService._cached_etf_tickers(
        ["VOO", "AAPL", "BADINFO", "LIST", "MSFT"])
    assert got.etfs == {"VOO", "MSFT"} and got.not_etfs == set() and got.complete


@pytest.mark.asyncio
async def test_cached_etf_tickers_takes_fund_info_from_memory_without_a_snapshot_read(
        monkeypatch, no_etf_memory):
    es._cache_set("etf:fund:GLD", {**_bundle("GLD"), "etf_info": {"assetClass": "Commodity"}})
    es._cache_set("etf:fund:QQQ", {**_bundle("QQQ"), "etf_info": {}})         # no fund info
    es._cache_set("etf:fund_lt:SCHD", {"symbol": "SCHD", "etf_info_present": True})
    sb = _TwoTableSB([], [])
    monkeypatch.setattr(pis, "get_supabase", lambda: sb)
    got = await pis.PortfolioInsightsService._cached_etf_tickers(["GLD", "SCHD"])
    assert got.etfs == {"GLD", "SCHD"}
    assert [n for n, _ in sb.asked] == ["company_profile_cache"]   # no snapshot read needed
    got = await pis.PortfolioInsightsService._cached_etf_tickers(["QQQ"])
    assert got.etfs == set() and "etf_snapshot_cache" in [n for n, _ in sb.asked]


@pytest.mark.asyncio
async def test_a_failed_snapshot_read_still_heals_from_profiles_but_is_incomplete(
        monkeypatch, no_etf_memory, caplog):
    sb = _TwoTableSB([{"ticker": "VOO", "profile_json": {"isEtf": True}},
                      {"ticker": "AAPL", "profile_json": {"isEtf": False}}])
    sb.data["etf_snapshot_cache"] = RuntimeError("snapshot table down")
    monkeypatch.setattr(pis, "get_supabase", lambda: sb)
    got = await pis.PortfolioInsightsService._cached_etf_tickers(["VOO", "AAPL"])
    assert got.etfs == {"VOO"} and got.complete is False
    assert "fund check against the ETF snapshot cache failed" in caplog.text


def test_etf_memory_evidence_never_raises_and_skips_junk(monkeypatch, no_etf_memory):
    es._cache_set("etf:fund:VOO", {"etf_info": {"name": "x"}})
    es._cache_set("etf:fund:BAD", ["not", "a", "bundle"])
    es._cache_set("etf:fund_lt:LT", {"etf_info_present": "yes"})        # not exactly True
    assert es.fund_symbols_in_memory([" voo", "BAD", "LT", "", None, 7, "NONE"]) == {"VOO"}

    def boom(key, ttl=None):
        raise RuntimeError("cache exploded")

    monkeypatch.setattr(es, "_cache_get", boom)
    assert es.fund_symbols_in_memory(["VOO"]) == set()
    assert es.fund_symbols_from_snapshot_rows(None) == set()
    assert es.fund_symbols_from_snapshot_rows("rows") == set()


@pytest.mark.asyncio
async def test_a_row_no_source_knows_is_not_memoised_as_not_an_etf(v2, monkeypatch, caplog):
    """No cached profile and no ETF data yet: NOT "not an ETF" for a day — only a short
    backoff, after which a source filled in the meantime heals it. 0 FMP calls."""
    caplog.set_level(logging.INFO, logger=pis.__name__)
    seam = _CacheSeam(profiled=set())
    svc, fmp, sb, _ = _heal_service(monkeypatch, cache=seam)
    row = {"ticker": "VOO", "asset_type": "Stock", "sector": "Financial Services",
           "market_cap": 5e11}
    await svc._enrich_missing("u1", [dict(row)])
    assert seam.asked == [["VOO"]] and sb.updates == [] and fmp.asked == []
    assert not pis._recently_checked("VOO", pis._FUND_CACHE_MEMO_FIELD)
    assert pis._recently_checked("VOO", pis._FUND_CACHE_MISS_MEMO_FIELD,
                                 ttl=pis._FUND_CACHE_MISS_TTL_SECONDS)
    assert "no cached profile or ETF data yet" in caplog.text
    # Inside the backoff: not asked again.
    await svc._enrich_missing("u1", [dict(row)])
    assert len(seam.asked) == 1
    # The backoff lapses (well inside the old 24 h): the ETF screen has since cached VOO.
    key = pis._memo_key("VOO", pis._FUND_CACHE_MISS_MEMO_FIELD)
    pis._profile_checked[key] -= pis._FUND_CACHE_MISS_TTL_SECONDS + 1
    assert pis._FUND_CACHE_MISS_TTL_SECONDS < pis._PROFILE_CHECKED_TTL_SECONDS
    seam.etfs = {"VOO"}
    healed = dict(row)
    await svc._enrich_missing("u1", [healed])
    assert len(seam.asked) == 2 and healed["asset_type"] == "etf"
    assert sb.updates == [{"asset_type": "etf"}] and fmp.asked == []


@pytest.mark.asyncio
async def test_a_profiled_non_etf_is_memoised_for_a_day_and_an_incomplete_read_for_nothing(
        v2, monkeypatch):
    seam = _CacheSeam(profiled={"AAPL"})
    svc, fmp, _sb, _ = _heal_service(monkeypatch, cache=seam)
    row = {"ticker": "AAPL", "asset_type": "Stock", "sector": "Technology", "market_cap": 3e12}
    await svc._enrich_missing("u1", [dict(row)])
    assert pis._recently_checked("AAPL", pis._FUND_CACHE_MEMO_FIELD)
    assert fmp.asked == []
    # An incomplete answer (the snapshot read failed) memoises nothing at all.
    seam2 = _CacheSeam(profiled={"MSFT"}, complete=False)
    svc2, _f, _s, _ = _heal_service(monkeypatch, cache=seam2)
    msft = {"ticker": "MSFT", "asset_type": "Stock", "sector": "Technology", "market_cap": 3e12}
    await svc2._enrich_missing("u1", [dict(msft)])
    await svc2._enrich_missing("u1", [dict(msft)])
    assert seam2.asked == [["MSFT"], ["MSFT"]]
    assert not pis._recently_checked("MSFT", pis._FUND_CACHE_MEMO_FIELD)
    assert not pis._recently_checked("MSFT", pis._FUND_CACHE_MISS_MEMO_FIELD,
                                     ttl=pis._FUND_CACHE_MISS_TTL_SECONDS)


@pytest.mark.asyncio
async def test_the_real_heal_reads_two_tables_and_no_fmp(v2, monkeypatch, no_etf_memory):
    """End to end through the REAL `_cached_etf_tickers`: a legacy VOO row with the issuer's
    sector, no cached profile, an ETF-screen row with fund info → healed; 0 FMP calls."""
    fmp = _HealFMP([])
    sb = _TwoTableSB([], [_snap("VOO", {"name": "Vanguard S&P 500", "assetClass": "Equity"})])
    writes = _HealSB()
    real_table = sb.table

    def table(name):
        return writes.table(name) if name == "watchlist_items" else real_table(name)

    sb.table = table
    monkeypatch.setattr(pis, "get_fmp_client", lambda: fmp)
    monkeypatch.setattr(pis, "get_supabase", lambda: sb)
    monkeypatch.setattr(pis, "_profile_checked", {})
    svc = pis.PortfolioInsightsService.__new__(pis.PortfolioInsightsService)
    rows = [{"ticker": "VOO", "asset_type": "Stock", "sector": "Financial Services",
             "market_cap": 5e11}]
    await svc._enrich_missing("u1", rows)
    assert rows[0]["asset_type"] == "etf" and writes.updates == [{"asset_type": "etf"}]
    assert fmp.asked == []
    h = _h("VOO", 1.0, rows[0]["sector"], asset_type=rows[0]["asset_type"])
    assert pis._v2_kind(h) == "fund"


def test_the_peek_is_taken_from_the_bound_reader_only():
    class _Reader:
        async def get_fund_composition(self, sym):
            return {}

        def peek_fund_composition(self, sym):
            return None

    r = _Reader()
    peek = pis.PortfolioInsightsService._fund_composition_peek(r.get_fund_composition)
    assert peek is not None and peek.__self__ is r
    # A stubbed source (a function, a callable object) never reaches a real cache.
    assert pis.PortfolioInsightsService._fund_composition_peek(_Source({})) is None
    assert pis.PortfolioInsightsService._fund_composition_peek(lambda s: None) is None


# ── Budget vs the app's request timeout (source scan, no Swift build) ────────────────────


def _app_insights_timeout() -> int:
    src = (Path(__file__).resolve().parents[2]
           / "frontend/ios/ios/Core/Services/APIEndpoint.swift").read_text()
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"//[^\n]*", "", src)
    head = src.index("nonisolated var timeout: TimeInterval {")
    depth, i = 0, src.index("{", head)
    block = ""
    for j in range(i, len(src)):
        depth += {"{": 1, "}": -1}.get(src[j], 0)
        if depth == 0:
            block = src[i:j]
            break
    m = re.search(r"\.getPortfolioInsightsForPortfolio\b[^:]*:\s*return (\d+)\b", block)
    if m:
        return int(m.group(1))
    assert ".getPortfolioInsightsForPortfolio" not in block, "unparsed insights timeout arm"
    d = re.search(r"default:\s*return (\d+)\b", block)
    assert d, "no default timeout arm"
    return int(d.group(1))


def test_look_through_budget_fits_inside_the_app_timeout():
    timeout = _app_insights_timeout()
    # 15 s of headroom for the portfolio read, the profile backfill and the price read.
    assert lt.LOOKTHROUGH_BUDGET_SECONDS + 15 <= timeout
    assert lt.LOOKTHROUGH_BUDGET_SECONDS * 4 <= timeout
