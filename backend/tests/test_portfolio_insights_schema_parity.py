"""
Schema-parity test for Portfolio Insights.

Pins the `PortfolioInsightsResponse` shape against the iOS Swift Codable
decoder (frontend/ios/ios/Models/TrackingModels.swift). A renamed/dropped key
crashes the diversification card on decode, so this fails before the app does.

Scoring math + edge cases live in test_portfolio_insights_scoring.py.
No network / Supabase — `score_holdings` is pure and holdings are built inline.
"""

from __future__ import annotations

import pytest

from app.schemas.tracking import PortfolioHoldingResponse
from app.services.portfolio_insights_service import score_holdings


def _h(ticker, value, sector="Technology", country="US", market_cap=300e9):
    return PortfolioHoldingResponse(
        id=ticker, ticker=ticker, company_name=ticker, market_value=value,
        shares=None, sector=sector, asset_type="Stock", country=country,
        market_cap=market_cap,
    )


# Mirror the CodingKeys in TrackingModels.swift — keep in lockstep.
# REQUIRED: every shipped build decodes these as non-optional; never rename or drop one.
EXPECTED_REQUIRED_TOP_LEVEL = {
    "score",
    "zone",
    "effective_holdings",
    "message",
    "sector_count",
    "sub_scores",
    "sector_allocations",
    "marketcap_allocations",
    "holdings_count",
    "total_value",
}
# OPTIONAL (2026-12): decoded with `decodeIfPresent` / lossily on iOS, so a build that
# predates them, or a null, can never fail the decode.
EXPECTED_OPTIONAL_TOP_LEVEL = {"computed_at", "holdings", "concentration"}
EXPECTED_TOP_LEVEL = EXPECTED_REQUIRED_TOP_LEVEL | EXPECTED_OPTIONAL_TOP_LEVEL
# OPTIONAL (2026-12-10, batch 2: v2 breadth + ETF look-through) and OMITTED from the JSON
# when None, so the switch-off answer is byte-for-byte v1. iOS must decode every one
# leniently (the iOS phase adds them).
EXPECTED_V2_TOP_LEVEL = {"scoring_version", "look_through", "sector_rollup", "ask_cay_ai"}
EXPECTED_ALL_TOP_LEVEL = EXPECTED_TOP_LEVEL | EXPECTED_V2_TOP_LEVEL
EXPECTED_LOOK_THROUGH_KEYS = {
    "status", "basis", "sectors_split", "holdings_looked_through", "funds",
    "sector_via_funds", "overlap", "direct_effective_holdings",
}
EXPECTED_LOOK_THROUGH_FUND_KEYS = {
    "symbol", "weight", "sectors_status", "holdings_status", "bucket", "reason",
    "sector_coverage", "holdings_listed", "holdings_listed_pct", "as_of",
}
EXPECTED_OVERLAP_KEYS = {
    "ticker", "direct_pct", "via_funds_pct", "total_pct", "lower_bound", "funds",
}
KNOWN_LOOK_THROUGH_STATUSES = {"complete", "partial"}
KNOWN_SECTORS_STATUSES = {"split", "whole", "unavailable"}
KNOWN_HOLDINGS_STATUSES = {"looked_through", "whole", "unavailable"}
KNOWN_FUND_REASONS = {None, "non_equity", "shown_whole", "unavailable", "pending",
                      "not_checked", "no_breakdown"}
KNOWN_SUBSCORE_KEYS = {"position", "sector", "marketcap"}
EXPECTED_SUBSCORE_KEYS = {"key", "label", "points", "max_points", "zone", "detail"}
EXPECTED_ALLOCATION_KEYS = {"name", "percentage"}
EXPECTED_HOLDING_STATUS_KEYS = {"ticker", "status", "weight", "sector", "size",
                                # 2026-12-18: a dollar amount that follows the price.
                                "entered_amount", "value_now"}
EXPECTED_CONCENTRATION_KEYS = {
    "largest_ticker", "largest_pct", "top3_pct", "top5_pct", "top_sector",
    "top_sector_pct", "top_sector_industries",
}
KNOWN_HOLDING_STATUSES = {"scored", "unpriced", "zero", "not_entered"}


def test_portfolio_insights_schema_parity():
    res = score_holdings([
        _h("ORCL", 12_000, sector="Technology", market_cap=400e9),
        _h("JNJ", 3_000, sector="Healthcare", country="US", market_cap=380e9),
        _h("NESN", 2_000, sector="Consumer Defensive", country="US", market_cap=2e9),
    ])
    assert res is not None
    payload = res.model_dump()

    # v2 (default): the v1 key set plus `scoring_version`; the look-through block and
    # the rollup are omitted when absent.
    assert set(payload.keys()) == EXPECTED_TOP_LEVEL | {"scoring_version"}
    assert payload["scoring_version"] == 2

    assert payload["sub_scores"], "expected at least one sub-score"
    for sub in payload["sub_scores"]:
        assert set(sub.keys()) == EXPECTED_SUBSCORE_KEYS

    for field in ("sector_allocations", "marketcap_allocations"):
        assert payload[field], f"expected non-empty {field}"
        for alloc in payload[field]:
            assert set(alloc.keys()) == EXPECTED_ALLOCATION_KEYS

    # Types the Swift decoder is strict about.
    assert isinstance(payload["score"], int)
    assert isinstance(payload["zone"], str)
    assert isinstance(payload["effective_holdings"], float)
    assert isinstance(payload["total_value"], float)
    # Bars add up to the overall score.
    assert sum(s["points"] for s in payload["sub_scores"]) == payload["score"]


def test_allocation_labels_are_never_placeholders_and_a_coin_is_a_named_slice():
    """A label is the only thing iOS renders from an allocation; "N/A" reached the legend
    once. `holdings_count` stays on the wire (older builds decode it as a required Int)."""
    from app.services._classification_common import is_placeholder_text
    from app.services.portfolio_insights_service import CRYPTO_BUCKET

    res = score_holdings([
        _h("ORCL", 12_000, sector="Technology", market_cap=400e9),
        _h("SPY", 3_000, sector="N/A", market_cap=500e9),
        PortfolioHoldingResponse(
            id="DOGEUSD", ticker="DOGEUSD", company_name="Dogecoin", market_value=2_000,
            shares=None, sector=None, asset_type="crypto", country="US", market_cap=None,
        ),
    ])
    payload = res.model_dump()
    assert EXPECTED_REQUIRED_TOP_LEVEL <= set(payload.keys()) <= EXPECTED_ALL_TOP_LEVEL
    for field in ("sector_allocations", "marketcap_allocations"):
        names = [a["name"] for a in payload[field]]
        assert all(isinstance(n, str) and n for n in names)
        assert not any(is_placeholder_text(n) for n in names), names
        assert CRYPTO_BUCKET in names, names
    assert payload["holdings_count"] == 3



def test_optional_fields_shape_and_types():
    """The 2026-12 fields: shape pinned, and every one may be absent (a pure
    `score_holdings` answer carries no `holdings` / `computed_at`)."""
    res = score_holdings([
        _h("ORCL", 12_000, sector="Technology", market_cap=400e9),
        _h("JNJ", 3_000, sector="Healthcare", market_cap=380e9),
    ])
    payload = res.model_dump()
    assert payload["computed_at"] is None and payload["holdings"] is None
    conc = payload["concentration"]
    assert set(conc.keys()) == EXPECTED_CONCENTRATION_KEYS
    assert isinstance(conc["largest_ticker"], str) and conc["largest_ticker"] == "ORCL"
    for key in ("largest_pct", "top3_pct", "top5_pct", "top_sector_pct"):
        assert isinstance(conc[key], float)
    for sub in payload["sub_scores"]:
        assert sub["detail"] is None or isinstance(sub["detail"], str)

    # The JSON a build that predates the fields receives is still decodable: every
    # required key present with its strict type.
    assert EXPECTED_REQUIRED_TOP_LEVEL <= set(payload.keys())


def test_holding_status_rows_shape():
    from app.schemas.tracking import PortfolioHoldingStatusResponse

    row = PortfolioHoldingStatusResponse(ticker="AAPL", status="scored", weight=40.0,
                                         sector="Technology", size="Mega Cap")
    assert set(row.model_dump().keys()) == EXPECTED_HOLDING_STATUS_KEYS
    bare = PortfolioHoldingStatusResponse(ticker="SPX", status="unpriced").model_dump()
    assert bare["weight"] is None and bare["sector"] is None and bare["size"] is None
    assert bare["entered_amount"] is None and bare["value_now"] is None


def test_quality_response_shape():
    from app.schemas.tracking import (
        PortfolioQualityResponse, QualityBucketResponse, QualityDimensionResponse,
    )
    q = PortfolioQualityResponse(
        computed_at="2026-12-10T00:00:00+00:00", considered=2, scored=3,
        considered_value_pct=90.0,
        dimensions=[QualityDimensionResponse(key="health", label="Financial Health", buckets=[
            QualityBucketResponse(key="strong", label="Solid or High", count=1,
                                  weight_pct=60.0, tickers=["AAPL"]),
        ])],
    ).model_dump()
    assert set(q.keys()) == {"computed_at", "considered", "scored", "considered_value_pct",
                             "dimensions", "axes", "radar_rated_value_pct"}
    # The radar fields are additive and Optional: an answer built without them still
    # validates, and says so with nulls.
    assert q["axes"] is None and q["radar_rated_value_pct"] is None
    assert set(q["dimensions"][0].keys()) == {"key", "label", "buckets", "pending"}
    # Review round 3: ratings not read in time. Defaults to 0 (an older server's answer
    # decodes the same), and iOS decodes it as OPTIONAL (an older server omits it).
    assert q["dimensions"][0]["pending"] == 0
    assert set(q["dimensions"][0]["buckets"][0].keys()) == {
        "key", "label", "count", "weight_pct", "tickers"}


_AXIS_KEYS = {"key", "label", "score", "level", "rated_value_pct", "pending", "holdings"}
_AXIS_HOLDING_KEYS = {"ticker", "weight_pct", "rating", "pending"}


def test_quality_axes_shape():
    """The portfolio Snapshots radar (2026-12-11): five axes, each with the server's level
    and every considered holding's own rating. Pins the key sets the app decodes."""
    from app.schemas.tracking import (
        PortfolioQualityResponse, QualityAxisHoldingResponse, QualityAxisResponse,
    )
    from app.services.portfolio_insights_service import RADAR_AXES

    axis = QualityAxisResponse(
        key="price", label="Price", score=3.46, level=3, rated_value_pct=58.2, pending=1,
        holdings=[QualityAxisHoldingResponse(ticker="INTC", weight_pct=22.0, rating=2,
                                             pending=False),
                  QualityAxisHoldingResponse(ticker="AAPL", weight_pct=20.0, rating=0,
                                             pending=True)],
    )
    q = PortfolioQualityResponse(
        computed_at="2026-12-11T00:00:00+00:00", considered=2, scored=2,
        considered_value_pct=100.0, dimensions=[], axes=[axis], radar_rated_value_pct=22.0,
    ).model_dump()
    assert set(q["axes"][0].keys()) == _AXIS_KEYS
    assert set(q["axes"][0]["holdings"][0].keys()) == _AXIS_HOLDING_KEYS
    assert isinstance(q["axes"][0]["level"], int) and isinstance(q["axes"][0]["score"], float)
    assert isinstance(q["axes"][0]["holdings"][1]["pending"], bool)
    assert [k for k, _ in RADAR_AXES] == ["profitability", "growth", "price", "health",
                                          "ownership"]

    # Nothing rated: `score` is null, the key still present (the app decodes it Optional).
    empty = QualityAxisResponse(key="growth", label="Growth", score=None, level=0,
                                rated_value_pct=0.0, holdings=[]).model_dump()
    assert set(empty.keys()) == _AXIS_KEYS
    assert empty["score"] is None and empty["level"] == 0 and empty["pending"] == 0


def test_an_answer_without_the_radar_still_validates():
    """The JSON a server from before the radar sends (no `axes`) — and one sending them as
    null — still validates; the radar fields read None."""
    from app.schemas.tracking import PortfolioQualityResponse

    old = {"computed_at": "2026-12-10T00:00:00+00:00", "considered": 2, "scored": 3,
           "considered_value_pct": 90.0, "dimensions": []}
    parsed = PortfolioQualityResponse.model_validate(old)
    assert parsed.axes is None and parsed.radar_rated_value_pct is None
    nulls = PortfolioQualityResponse.model_validate(
        {**old, "axes": None, "radar_rated_value_pct": None})
    assert nulls.axes is None
    with_axes = PortfolioQualityResponse.model_validate({**old, "axes": [
        {"key": "health", "label": "Financial Health", "score": None, "level": 0,
         "rated_value_pct": 0.0, "holdings": []}], "radar_rated_value_pct": 0.0})
    assert with_axes.axes[0].pending == 0


def test_ios_decodes_quality_pending_as_optional():
    """A required `pending` would fail every decode against a server that predates it."""
    import re
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2]
           / "frontend/ios/ios/Models/TrackingModels.swift").read_text()
    code = re.sub(r"//[^\n]*", "", src)
    start = code.index("struct QualityDimensionDTO")
    body = code[start:code.index("\n}", start)]
    assert re.search(r"\blet pending: Int\?", body), "pending must be an Optional Int"


# ── v2 (2026-12-10): fixed-scale breadth + ETF look-through ─────────────────────────────


def _fund(ticker, value):
    return PortfolioHoldingResponse(
        id=ticker, ticker=ticker, company_name=ticker, market_value=value, shares=None,
        sector=None, asset_type="etf", country="US", market_cap=500e9,
    )


def _composition(symbol, *, asset_class="Equity", holders=True, sectors=True):
    return {
        "symbol": symbol, "available": True, "name": f"{symbol} ETF",
        "asset_class": asset_class,
        "sectors_list": ([{"industry": "Technology", "exposure": 40.0},
                          {"industry": "Healthcare", "exposure": 30.0},
                          {"industry": "Energy", "exposure": 30.0}] if sectors else []),
        "sector_weights": [],
        "holders": ([{"asset": "AAPL", "name": "Apple", "weightPercentage": 8.0},
                     {"asset": "XOM", "name": "Exxon", "weightPercentage": 5.0}]
                    if holders else []),
        "holders_complete": False, "etf_info_present": True, "as_of": None,
    }


def _assert_v2_shape(payload):
    from app.schemas.tracking import PortfolioInsightsResponse

    assert EXPECTED_REQUIRED_TOP_LEVEL <= set(payload) <= EXPECTED_ALL_TOP_LEVEL
    assert payload["scoring_version"] == 2
    assert {s["key"] for s in payload["sub_scores"]} <= KNOWN_SUBSCORE_KEYS
    assert sum(s["max_points"] for s in payload["sub_scores"]) == 100
    assert sum(s["points"] for s in payload["sub_scores"]) == payload["score"]
    for sub in payload["sub_scores"]:
        assert set(sub) == EXPECTED_SUBSCORE_KEYS
    lt_block = payload.get("look_through")
    if lt_block is not None:
        assert set(lt_block) == EXPECTED_LOOK_THROUGH_KEYS
        assert lt_block["status"] in KNOWN_LOOK_THROUGH_STATUSES
        assert lt_block["basis"] == "top_holdings"
        assert isinstance(lt_block["sectors_split"], bool)
        assert isinstance(lt_block["holdings_looked_through"], bool)
        for f in lt_block["funds"]:
            assert set(f) == EXPECTED_LOOK_THROUGH_FUND_KEYS
            assert f["sectors_status"] in KNOWN_SECTORS_STATUSES
            assert f["holdings_status"] in KNOWN_HOLDINGS_STATUSES
            assert f["reason"] in KNOWN_FUND_REASONS
            assert isinstance(f["weight"], float)
        for row in lt_block["overlap"]:
            assert set(row) == EXPECTED_OVERLAP_KEYS
            assert isinstance(row["lower_bound"], bool)
            for leg in row["funds"]:
                assert set(leg) == EXPECTED_ALLOCATION_KEYS
        for a in lt_block["sector_via_funds"]:
            assert set(a) == EXPECTED_ALLOCATION_KEYS
    for a in payload.get("sector_rollup") or []:
        assert set(a) == EXPECTED_ALLOCATION_KEYS
    # What iOS receives: JSON that round-trips through the response model.
    from app.schemas.tracking import PortfolioInsightsResponse as R
    assert R.model_validate(payload).score == payload["score"]


def test_v2_look_through_shape_full():
    from app.services import portfolio_lookthrough as lt

    funds = {"VOO": lt.parse_fund("VOO", _composition("VOO")),
             "BND": lt.parse_fund("BND", _composition("BND", asset_class="Fixed Income"))}
    res = score_holdings([_fund("VOO", 6_000), _fund("BND", 2_000),
                          _h("AAPL", 2_000, sector="Technology")], funds=funds)
    payload = res.model_dump()
    _assert_v2_shape(payload)
    assert payload["look_through"]["status"] == "complete"
    assert payload["look_through"]["overlap"][0]["ticker"] == "AAPL"


def test_v2_look_through_worst_cases_still_decode():
    """Every fund unread, a fund with no breakdown, no as_of anywhere, a bond-only book
    with no Sector Spread bar: each still a valid answer with the pinned keys."""
    from app.services import portfolio_lookthrough as lt

    cases = [
        ([_fund("VOO", 1_000), _fund("QQQ", 1_000)],
         {"VOO": lt.not_read("VOO", lt.REASON_PENDING),
          "QQQ": lt.not_read("QQQ", lt.REASON_NOT_CHECKED)}),
        ([_fund("X", 1_000), _h("AAPL", 1_000)],
         {"X": lt.parse_fund("X", _composition("X", holders=False, sectors=False))}),
        ([_fund("BND", 1_000), _fund("AGG", 1_000)],
         {s: lt.parse_fund(s, _composition(s, asset_class="Bond")) for s in ("BND", "AGG")}),
        ([_fund("VOO", 1_000)], {"VOO": lt.parse_fund("VOO", _composition("VOO"))}),
    ]
    for holdings, funds in cases:
        res = score_holdings(holdings, funds=funds)
        assert res is not None
        _assert_v2_shape(res.model_dump())
    bonds = score_holdings(cases[2][0], funds=cases[2][1]).model_dump()
    assert [s["key"] for s in bonds["sub_scores"]] == ["position"]


def test_v2_fund_read_without_fund_info_is_a_known_lasting_reason():
    """A fund whose read succeeded but FMP has no fund info for (etf/info answered empty):
    the wire reason is the EXISTING `no_breakdown` (iOS: "Shown whole · no breakdown
    available"), statuses `whole`, and the answer stays `complete` — no new wire value."""
    from app.services import portfolio_lookthrough as lt

    no_info = {**_composition("ODD"), "etf_info_present": False, "etf_info_failed": False}
    failed = {**_composition("FLK"), "etf_info_present": False, "etf_info_failed": True}
    res = score_holdings([_fund("ODD", 1_000), _fund("FLK", 1_000), _h("AAPL", 1_000)],
                         funds={"ODD": lt.parse_fund("ODD", no_info),
                                "FLK": lt.parse_fund("FLK", failed)})
    payload = res.model_dump()
    _assert_v2_shape(payload)
    by_symbol = {f["symbol"]: f for f in payload["look_through"]["funds"]}
    assert (by_symbol["ODD"]["reason"], by_symbol["ODD"]["sectors_status"],
            by_symbol["ODD"]["holdings_status"]) == ("no_breakdown", "whole", "whole")
    assert (by_symbol["FLK"]["reason"], by_symbol["FLK"]["sectors_status"]) == (
        "unavailable", "unavailable")
    assert payload["look_through"]["status"] == "partial"           # FLK alone makes it so
    only_lasting = score_holdings([_fund("ODD", 1_000), _h("AAPL", 1_000)],
                                  funds={"ODD": lt.parse_fund("ODD", no_info)}).model_dump()
    assert only_lasting["look_through"]["status"] == "complete"
    # The real reader's shape when EVERY leg answered empty (`available: False`, nothing
    # raised): the same known lasting value on the wire, the answer still `complete`.
    all_empty = {"symbol": "CEF", "available": False, "etf_info_present": False,
                 "etf_info_failed": False, "sectors_list": [], "sector_weights": [],
                 "holders": [], "holders_complete": False, "as_of": "2026-12-09"}
    empty_res = score_holdings([_fund("CEF", 1_000), _h("AAPL", 1_000)],
                               funds={"CEF": lt.parse_fund("CEF", all_empty)}).model_dump()
    _assert_v2_shape(empty_res)
    (cef,) = empty_res["look_through"]["funds"]
    assert (cef["reason"], cef["sectors_status"], cef["holdings_status"]) == (
        "no_breakdown", "whole", "whole")
    assert cef["reason"] in KNOWN_FUND_REASONS
    assert empty_res["look_through"]["status"] == "complete"


def test_switch_off_answer_has_exactly_the_v1_keys(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "PORTFOLIO_SCORING_V2_ENABLED", False)
    res = score_holdings([
        _h("ORCL", 12_000, sector="Technology", market_cap=400e9),
        _h("JNJ", 3_000, sector="Healthcare", market_cap=380e9),
    ])
    payload = res.model_dump()
    assert set(payload.keys()) == EXPECTED_TOP_LEVEL
    text = res.model_dump_json()
    assert not any(f'"{key}"' in text for key in EXPECTED_V2_TOP_LEVEL), text


def test_http_answer_omits_absent_v2_keys_and_openapi_keeps_every_field(monkeypatch):
    """What FastAPI actually sends (`response_model=Optional[PortfolioInsightsResponse]`,
    as on both insights routes): the switch-off answer carries exactly the v1 keys, the v2
    answer adds `scoring_version`, and the OpenAPI schema still lists every field (the
    omit-None serializer must not blank it)."""
    from typing import Optional

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.config import settings
    from app.schemas.tracking import PortfolioInsightsResponse

    book = [_h("ORCL", 12_000, sector="Technology", market_cap=400e9),
            _h("JNJ", 3_000, sector="Healthcare", market_cap=380e9)]
    app = FastAPI()

    @app.get("/insights", response_model=Optional[PortfolioInsightsResponse])
    async def insights():
        return score_holdings(book)

    client = TestClient(app)
    monkeypatch.setattr(settings, "PORTFOLIO_SCORING_V2_ENABLED", False)
    v1 = client.get("/insights")
    assert set(v1.json()) == EXPECTED_TOP_LEVEL
    assert not any(f'"{k}"' in v1.text for k in EXPECTED_V2_TOP_LEVEL)
    monkeypatch.setattr(settings, "PORTFOLIO_SCORING_V2_ENABLED", True)
    v2 = client.get("/insights").json()
    assert set(v2) == EXPECTED_TOP_LEVEL | {"scoring_version"} and v2["scoring_version"] == 2
    schema = app.openapi()["components"]["schemas"]["PortfolioInsightsResponse"]
    assert EXPECTED_ALL_TOP_LEVEL <= set(schema["properties"])
    assert set(schema["required"]) == EXPECTED_REQUIRED_TOP_LEVEL


# ── ask_cay_ai (2026-12-10): the app's only cue to offer the portfolio chat ─────────────

def test_ask_cay_ai_is_optional_omitted_when_none_and_decodes_every_way():
    from app.schemas.tracking import PortfolioInsightsResponse as R

    res = score_holdings([_h("ORCL", 12_000), _h("JNJ", 3_000, sector="Healthcare")])
    assert res.ask_cay_ai is None
    assert '"ask_cay_ai"' not in res.model_dump_json()  # omitted, like the other v2 keys
    payload = res.model_dump()
    for value in (True, False, None):
        body = dict(payload, ask_cay_ai=value)
        assert R.model_validate(body).ask_cay_ai is value
    body = {k: v for k, v in payload.items() if k != "ask_cay_ai"}
    assert R.model_validate(body).ask_cay_ai is None
    on = res.model_copy(update={"ask_cay_ai": True}).model_dump_json()
    assert '"ask_cay_ai":true' in on


@pytest.mark.asyncio
async def test_the_route_sets_ask_cay_ai_per_response_and_never_on_the_service_object(monkeypatch):
    """The per-portfolio route stamps `ask_cay_ai` from `portfolio_chat_available()` at call
    time on a COPY: the object the service returned (which a cache may hold) is never
    changed, a switch flip shows on the very next response, and a `null` answer stays null."""
    from app.api.v1.endpoints import portfolios as route

    stored = score_holdings([_h("ORCL", 12_000), _h("JNJ", 3_000, sector="Healthcare")])
    answers = {"value": stored}

    class _Svc:
        async def compute_insights_for_portfolio(self, user_id, portfolio_id):
            return answers["value"]

    monkeypatch.setattr(route, "_get_portfolio_or_404", lambda *a, **k: {"id": "p1"})
    monkeypatch.setattr(route, "PortfolioInsightsService", _Svc)

    monkeypatch.setattr(route, "portfolio_chat_available", lambda: False)
    off = await route.get_portfolio_insights("p1", user={"id": "u1"}, supabase=object())
    assert off.ask_cay_ai is False

    monkeypatch.setattr(route, "portfolio_chat_available", lambda: True)
    on = await route.get_portfolio_insights("p1", user={"id": "u1"}, supabase=object())
    assert on.ask_cay_ai is True
    assert stored.ask_cay_ai is None, "the service's (cacheable) object was mutated"
    assert on is not stored

    answers["value"] = None
    assert await route.get_portfolio_insights("p1", user={"id": "u1"}, supabase=object()) is None


def test_ask_cay_ai_is_false_while_the_switch_is_off(monkeypatch):
    from app.config import settings
    from app.services import portfolio_chat_context as pcc

    monkeypatch.setattr(settings, "PORTFOLIO_CHAT_ENABLED", False)
    assert pcc.portfolio_chat_available() is False
