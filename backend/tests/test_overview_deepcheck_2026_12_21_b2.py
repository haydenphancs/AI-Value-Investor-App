"""Overview tab deep check, 2026-12-21 — cluster B2 (the five snapshot cards, Holders, peers).

1. Stars round a half UP (`app.utils.snapshot_rating.star_rating`), equal to the portfolio
   radar's `_axis_level`: Python's half-to-even `round` gave two Growth cards with the same
   stored weighted_score 2.5 opposite verdicts (3★ / 2★) depending on float noise.
2. A Growth card with no measured metric is UNRATED (0), never a neutral 3★ "Moderate".
3. A TRANSIENT shares-float failure (429 / 5xx) is told apart from "no row": the Holders
   build is degraded (never pinned 24 h) and the breakdown says `insiders_unknown`; the
   Overview ownership card prints "—" and scores it neutral, never "0% insiders".
4. The ownership card gives no verdict over fewer than two measured factors.
5. A 13F quarter lost to a 429 (no stored row to fall back on), or withheld by a failed
   split lookup, degrades the Holders build — it read as a zero quarter in the 2-year net and
   was pinned for 24 h; the ownership card's Institutional Activity then prints "—".
6. `FMPClient.get_stock_peers` reads each row on its own: one malformed row no longer blanks
   the whole "People Also Check" rail.

(Negative-equity D/E → "Neg. equity": tests/test_health_snapshot_parity_2026_11_14.py §5.)

Hermetic: fake FMP clients and Supabase tables, no network.
"""

from __future__ import annotations

import asyncio
import io
import math
import tokenize
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock

import pytest

import test_chat_ownership_tool as cot_t
import test_growth_deepcheck_backend as gdb
from app.integrations.fmp import (
    FMPClient,
    FMPRateLimitException,
    FMPUnavailableException,
)
from app.schemas.holders import (
    HoldersResponse,
    ShareholderBreakdownSchema,
    SmartMoneyDataSchema,
    SmartMoneyFlowSummarySchema,
)
from app.services import holders_service as hs
from app.services import ownership_snapshot_service as oss
from app.services.portfolio_insights_service import _axis_level
from app.utils.snapshot_rating import STAR_HALF_EPSILON, star_rating

_BACKEND = Path(__file__).resolve().parents[1]


# ══════════════════════════════════════════════════════════════════════════════════════
# 1. star_rating
# ══════════════════════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize("weighted,stars", [
    (2.5, 3),                     # round(2.5) == 2 (half to even)
    (2.5000000000000004, 3),
    (2.4999999999999996, 3),      # float noise just under the half it stands for
    (3.5, 4),
    (4.5, 5),                     # round(4.5) == 4: "High" was unreachable from a half
    (1.5, 2),
    (1.4, 1),
    (2.49, 2),
    (4.4999, 4),
    (1.0, 1),
    (5.0, 5),
    (0.2, 1),                     # clamped into 1-5
    (0.0, 1),
    (-3.0, 1),
    (7.9, 5),
    (3, 3),                       # an int mean
])
def test_star_rating_rounds_a_half_up_and_clamps(weighted, stars):
    assert star_rating(weighted) == stars


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), float("-inf"), True, False,
                                 "3.5", [3], {}])
def test_star_rating_of_a_non_number_is_unavailable_never_a_verdict(bad):
    assert star_rating(bad) == 0


def test_star_rating_equals_the_portfolio_radars_axis_level():
    """One rounding rule for every 1-5 level the app derives from a weighted mean. The grid
    walks every half and its float-noise neighbours. Mutation: `round(w)` in star_rating
    breaks the 2.5 / 4.5 points."""
    assert STAR_HALF_EPSILON == 1e-9
    points = [i / 1000 for i in range(1000, 5001)]
    points += [h + d for h in (1.5, 2.5, 3.5, 4.5) for d in (-4e-16, -1e-12, 0.0, 1e-16, 4e-16)]
    for w in points:
        assert star_rating(w) == _axis_level(w), w


def _code_only(path: Path) -> str:
    """The module's source without comments or string literals (docstrings included)."""
    src = path.read_text()
    out = []
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type in (tokenize.COMMENT, tokenize.STRING):
            continue
        out.append(tok.string)
    return " ".join(out)


_STAR_SERVICES = {
    "growth_snapshot_service.py": 1,
    "profitability_snapshot_service.py": 1,
    "valuation_snapshot_service.py": 2,
    "health_snapshot_service.py": 2,       # the card + the fallback's pass mean
    "ownership_snapshot_service.py": 1,
}


@pytest.mark.parametrize("name,sites", sorted(_STAR_SERVICES.items()))
def test_every_snapshot_card_rounds_its_stars_through_star_rating(name, sites):
    """Comments and docstrings are stripped (they name `round(weighted)` in prose).
    Mutation: restoring `max(1, min(5, round(weighted)))` at any site fails this."""
    code = _code_only(_BACKEND / "app/services" / name).replace(" ", "")
    assert "round(weighted)" not in code, f"{name} still rounds half-to-even"
    assert "round(sum(_fb)" not in code
    assert code.count("star_rating(") == sites, f"{name}: expected {sites} star_rating call(s)"


# ── through the real Growth card ──────────────────────────────────────────────────────

# Growth scores with no sector median: > 20 → 5, (10, 20] → 4, (0, 10] → 3, (−10, 0] → 2,
# ≤ −10 → 1. Weights rev 0.3, EPS 0.3, FCF 0.2, op 0.2.
_SCORE_VALUE = {5: 25.0, 4: 15.0, 3: 5.0, 2: -5.0, 1: -20.0}


def _growth_for(rev: int, eps: int, fcf: int, op: int):
    pt = lambda s: [gdb._pt("2025", _SCORE_VALUE[s])]  # noqa: E731
    return gdb._growth(pt(rev), pt(eps), pt(fcf), pt(op))


@pytest.mark.asyncio
@pytest.mark.parametrize("scores", [(2, 5, 1, 1), (1, 2, 3, 5)])
async def test_two_growth_cards_with_the_same_half_get_the_same_stars(monkeypatch, scores):
    """(2,5,1,1) sums to 2.5000000000000004 and (1,2,3,5) to exactly 2.5: half-to-even gave
    3★ and 2★ for one stored weighted_score. Both are 3★ now."""
    snap, degraded = await gdb._snapshot(monkeypatch, _growth_for(*scores))
    assert [m.score for m in snap.metrics] == list(scores)
    assert snap.weighted_score == 2.5
    assert snap.rating == 3
    assert "no_values" not in degraded


@pytest.mark.asyncio
async def test_a_growth_card_at_four_and_a_half_reaches_five_stars(monkeypatch):
    # (5,4,5,4): 1.5 + 1.2 + 1.0 + 0.8 = 4.5 → round() gave 4.
    snap, _ = await gdb._snapshot(monkeypatch, _growth_for(5, 4, 5, 4))
    assert snap.weighted_score == 4.5
    assert snap.rating == 5


@pytest.mark.asyncio
async def test_a_growth_card_with_nothing_measured_is_unrated(monkeypatch):
    """Mutation: the old neutral 3.0 fallback rates it 3★ "Moderate" over four "—" rows."""
    snap, degraded = await gdb._snapshot(monkeypatch, gdb._growth([], [], [], []))
    assert (snap.rating, snap.weighted_score) == (0, None)
    assert "no_values" in degraded
    assert all(m.value == "—" and m.score is None for m in snap.metrics)


@pytest.mark.asyncio
async def test_one_measured_growth_metric_still_rates(monkeypatch):
    """Anti-vacuity: a single measured metric keeps its verdict (re-normalised weight)."""
    resp = gdb._growth([gdb._pt("2025", 25.0)], [], [], [])
    snap, degraded = await gdb._snapshot(monkeypatch, resp)
    assert snap.rating == 5 and snap.weighted_score == 5.0
    assert "no_values" not in degraded


# ══════════════════════════════════════════════════════════════════════════════════════
# 3. The shares-float read: a transient failure is not "no row"
# ══════════════════════════════════════════════════════════════════════════════════════


def _fmp_client(**make_request) -> FMPClient:
    client = FMPClient.__new__(FMPClient)
    client._make_request = AsyncMock(**make_request)
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("exc", [FMPRateLimitException("429 too many"),
                                 FMPUnavailableException("503 from upstream")])
async def test_a_transient_shares_float_failure_is_an_empty_row_marked_failed(exc):
    row = await _fmp_client(side_effect=exc).get_shares_float("JOBY")
    assert row == {} and isinstance(row, dict)
    assert getattr(row, "fetch_failed", False) is True
    assert type(exc).__name__ in row.reason


@pytest.mark.asyncio
async def test_a_failed_float_reason_never_carries_the_api_key():
    exc = FMPUnavailableException(
        "GET https://financialmodelingprep.com/stable/shares-float?symbol=JOBY&apikey=SECRETKEY123"
    )
    row = await _fmp_client(side_effect=exc).get_shares_float("JOBY")
    assert "SECRETKEY123" not in row.reason


@pytest.mark.asyncio
@pytest.mark.parametrize("answer,expected", [
    (RuntimeError("bad json"), {}),                     # not transient: a plain "no row"
    ([], {}),
    (None, {}),
    (["junk"], {}),                                     # a non-object first row
    ([{"freeFloat": 60.0}], {"freeFloat": 60.0}),
    ({"freeFloat": 70.0}, {"freeFloat": 70.0}),
])
async def test_every_other_shares_float_answer_is_a_plain_row(answer, expected):
    if isinstance(answer, BaseException):
        client = _fmp_client(side_effect=answer)
    else:
        client = _fmp_client(return_value=answer)
    row = await client.get_shares_float("JOBY")
    assert row == expected
    assert getattr(row, "fetch_failed", False) is False


@pytest.mark.parametrize("profile,unknown", [
    ({}, True),                                          # empty / failed row
    (FMPClient.SharesFloatAfterFailure("FMPRateLimitException: 429"), True),
    (None, True),
    ({"freeFloat": 0.0}, True),
    ({"freeFloat": 101.0}, True),                        # clamps to "0%": not a reading
    ({"freeFloat": "n/a"}, True),
    ({"freeFloat": 100.0}, False),                       # a real "no insider stake"
    ({"freeFloat": 60.0}, False),
    ({"freeFloat": 0.5}, False),                         # 99.5% insiders: real
    ({"insidersPercentage": 12.0}, False),
    ({"insidersPercentage": 0.12}, False),               # a fraction, scaled to 12%
    ({"insidersPercentage": 0.0}, True),
    ({"insidersPercentage": 140.0}, True),
    ({"insidersPercentage": -3.0}, True),
])
def test_insiders_pct_unknown(profile, unknown):
    assert hs._insiders_pct_unknown(profile) is unknown


def _breakdown(profile) -> ShareholderBreakdownSchema:
    svc = hs.HoldersService.__new__(hs.HoldersService)
    return svc._build_shareholder_breakdown(
        profile, [], [], 10.0, inst_summary={"ownershipPercent": 40.0}, ticker="JOBY",
    )


def test_the_breakdown_flags_an_unknown_insider_stake_and_keeps_the_wire_floats():
    """The flag is additive: `insiders_percent` / `public_other_percent` keep today's values
    for the shipped Holders tab, which does not decode the flag."""
    unknown = _breakdown(FMPClient.SharesFloatAfterFailure("FMPRateLimitException: 429"))
    assert unknown.insiders_unknown is True
    assert unknown.insiders_percent == 0.0
    known = _breakdown({"freeFloat": 80.0, "outstandingShares": 1e8})
    assert known.insiders_unknown is False
    assert known.insiders_percent == 20.0


class _FloatFailsFMP(cot_t._FMP):
    async def get_shares_float(self, t):
        return FMPClient.SharesFloatAfterFailure("FMPRateLimitException: 429")


@pytest.mark.asyncio
async def test_a_transient_float_failure_degrades_the_holders_build_and_is_never_pinned(
    monkeypatch,
):
    """Mutation: dropping the `fetch_failed` check stores a "0% insiders" build for 24 h."""
    monkeypatch.setattr(hs, "_cache", {})
    monkeypatch.setattr(hs, "_inflight", {})
    monkeypatch.setattr(hs, "_background_tasks", set())
    supabase = cot_t._Supabase()
    fmp = _FloatFailsFMP(cot_t._venturo_rows(), summary={"cik": cot_t.CRWV_CIK})
    svc = cot_t._wired(fmp, supabase)
    resp, degraded = await svc.get_holders_with_status("CRWV")
    await cot_t._drain()
    assert "Shares float" in degraded
    assert resp.shareholder_breakdown.insiders_unknown is True
    assert supabase.upserts == [], "a degraded holders build was pinned"


@pytest.mark.asyncio
async def test_a_clean_float_row_keeps_the_build_clean(monkeypatch):
    """Anti-vacuity control for the test above."""
    monkeypatch.setattr(hs, "_cache", {})
    monkeypatch.setattr(hs, "_inflight", {})
    monkeypatch.setattr(hs, "_background_tasks", set())
    supabase = cot_t._Supabase()
    fmp = cot_t._FMP(cot_t._venturo_rows(), summary={"cik": cot_t.CRWV_CIK})
    resp, degraded = await cot_t._wired(fmp, supabase).get_holders_with_status("CRWV")
    await cot_t._drain()
    assert degraded == []
    assert resp.shareholder_breakdown.insiders_unknown is False
    assert resp.shareholder_breakdown.insiders_percent == 40.0
    assert supabase.upserts, "a clean build is persisted"


# ══════════════════════════════════════════════════════════════════════════════════════
# 4. The ownership card
# ══════════════════════════════════════════════════════════════════════════════════════


def _holders(*, insiders=5.0, inst=40.0, insiders_unknown=False, institutions_unknown=False,
             insider_usd: Optional[float] = -0.5, insider_unavailable=None,
             inst_flow=2.0) -> HoldersResponse:
    public = max(0.0, 100.0 - insiders - inst)
    return HoldersResponse(
        symbol="JOBY",
        shareholder_breakdown=ShareholderBreakdownSchema(
            insiders_percent=insiders, institutions_percent=inst, public_other_percent=public,
            insiders_unknown=insiders_unknown, institutions_unknown=institutions_unknown,
        ),
        insider_data=SmartMoneyDataSchema(
            tab="Insider", unavailable=insider_unavailable,
            summary=SmartMoneyFlowSummarySchema(
                total_net_flow=-0.01, is_positive=(insider_usd or 0) > 0,
                net_flow_usd_millions=insider_usd,
            ),
        ),
        hedge_funds_data=SmartMoneyDataSchema(
            tab="Institutions",
            summary=SmartMoneyFlowSummarySchema(
                total_net_flow=inst_flow, is_positive=inst_flow >= 0,
                period_description="2-Year",
            ),
        ),
    )


def _card(holders, **kw):
    svc = oss.OwnershipSnapshotService.__new__(oss.OwnershipSnapshotService)
    return svc._compute_from_holders(holders, **kw)


def _rows(card) -> Dict[str, str]:
    return {m.name: m.value for m in card.metrics}


def test_an_unknown_insider_stake_is_a_dash_scored_neutral_not_zero_percent():
    """insider own unknown → 3 (was 0% → 1); inst 40% → 5; −$0.5M → 3; +2.0M shares → 4:
    0.75 + 0.75 + 1.2 + 0.8 = 3.5 → 4★. As "0% insiders" it was 3.0 → 3★."""
    card = _card(_holders(insiders=0.0, insiders_unknown=True))
    rows = _rows(card)
    assert rows["Insider Ownership"] == "—"
    assert rows["Public & Other"] == "—", "the insiders' stake was counted as public"
    assert rows["Institutional Ownership"] == "40.0%"
    assert card.rating == 4


def test_a_known_zero_insider_stake_still_scores_as_zero():
    """Anti-vacuity: the same build WITHOUT the flag keeps the old reading (3★)."""
    card = _card(_holders(insiders=0.0, insiders_unknown=False))
    assert _rows(card)["Public & Other"] == "60.0%"
    assert card.rating == 3


@pytest.mark.parametrize("kw,measured", [
    # nothing measured: both percents unknown, the insider fetch failed, a lost quarter
    (dict(insiders=0.0, insiders_unknown=True, inst=0.0, institutions_unknown=True,
          insider_unavailable=True, inst_flow_unknown=True), 0),
    # only the 2-year institutional flow
    (dict(insiders=0.0, insiders_unknown=True, inst=0.0, institutions_unknown=True,
          insider_unavailable=True), 1),
    # only the insider activity
    (dict(insiders=0.0, insiders_unknown=True, inst=0.0, institutions_unknown=True,
          inst_flow_unknown=True), 1),
    # only an ownership percent
    (dict(insiders=0.0, insiders_unknown=True, inst=55.0, insider_unavailable=True,
          inst_flow_unknown=True), 1),
])
def test_fewer_than_two_measured_factors_give_no_verdict(kw, measured):
    """Mutation: dropping the measured gate rates the all-unknown card 2-3★ ("Soft")."""
    # A COPY: popping from the parametrize dict itself mutated it, so the case lost its
    # `inst_flow_unknown` whenever the file was collected twice in one run.
    kw = dict(kw)
    inst_flow_unknown = kw.pop("inst_flow_unknown", False)
    card = _card(_holders(**kw), inst_flow_unknown=inst_flow_unknown)
    assert card.rating == 0, f"{measured} measured factor(s) got a verdict"


def test_two_measured_factors_are_rated():
    card = _card(_holders(insiders=0.0, insiders_unknown=True, inst=55.0,
                          insider_unavailable=True))       # inst % + inst flow
    assert 1 <= card.rating <= 5


def test_a_lost_13f_quarter_prints_a_dash_and_votes_neutral():
    card = _card(_holders(inst_flow=-40.0), inst_flow_unknown=True)
    assert _rows(card)["Institutional Activity (2Y)"] == "—"
    # The −40M "heavy selling" (1) is not measured: neutral 3 →
    # 0.25·5 + 0.15·5 + 0.4·3 + 0.2·3 = 3.8 → 4★ (with it, 3.4 → 3★).
    assert card.rating == 4
    assert _card(_holders(inst_flow=-40.0)).rating == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("reason,dash", [
    (hs.INST_FLOW_QUARTER_FAILED, True),
    (hs.INST_FLOW_SPLITS_FAILED, True),
    ("Quote", False),
])
async def test_the_cards_status_path_reads_the_holders_degraded_reasons(monkeypatch, reason, dash):
    class _Holders:
        async def get_holders_with_status(self, ticker, allow_stale=False):
            return _holders(), [reason]

    # Function-local import inside `_compute_with_status`: patch the SOURCE module.
    monkeypatch.setattr(hs, "get_holders_service", lambda: _Holders())
    svc = oss.OwnershipSnapshotService.__new__(oss.OwnershipSnapshotService)
    card, degraded = await svc._compute_with_status("JOBY")
    assert degraded == [reason]
    assert (_rows(card)["Institutional Activity (2Y)"] == "—") is dash


# ══════════════════════════════════════════════════════════════════════════════════════
# 5. A lost 13F quarter degrades the Holders build
# ══════════════════════════════════════════════════════════════════════════════════════


def _quarter_row(y: int, q: int) -> Dict[str, Any]:
    return {"date": f"{y}-{q * 3:02d}-30", "numberOf13Fshares": 1_000_000,
            "numberOf13FsharesChange": 100_000, "investorsHolding": 10,
            "numberOfNewInvestors": 5, "numberOfInvestorsSold": 1}


def _smart_money_service(monkeypatch, fmp, *, existing=None, splits: Any = ()):
    svc = hs.HoldersService.__new__(hs.HoldersService)
    saved: List[Any] = []

    class _Actions:
        async def get_split_rows(self, ticker, from_date, to_date):
            return None if splits is None else list(splits)

    svc.fmp = fmp
    monkeypatch.setattr(hs, "_background_tasks", set())
    monkeypatch.setattr(hs, "corporate_actions_source", lambda owner=None: _Actions())
    monkeypatch.setattr(svc, "_load_existing_quarters",
                        lambda ticker, pairs: dict(existing or {}))
    monkeypatch.setattr(svc, "_save_quarters", lambda ticker, rows: saved.append(rows))
    monkeypatch.setattr(svc, "_build_quarterly_price_data", lambda daily, pairs: [])
    return svc, saved


class _QuarterFMP:
    """Answers every quarter; `fail` quarters raise (a strict read) — `none` answer None."""

    def __init__(self, fail=(), none=(), exc: BaseException = FMPRateLimitException("429")):
        self.fail, self.none, self.exc = set(fail), set(none), exc
        self.stricts: List[bool] = []

    async def get_institutional_ownership_for_quarter(self, ticker, y, q, strict=False):
        self.stricts.append(strict)
        if (y, q) in self.fail:
            if strict:
                raise self.exc
            return None
        if (y, q) in self.none:
            return None
        return _quarter_row(y, q)


@pytest.mark.asyncio
async def test_a_quarter_lost_to_a_429_degrades_the_build(monkeypatch):
    """Mutation: the old non-strict read folded the 429 into None (a zero quarter, a clean
    build, pinned 24 h)."""
    pairs = hs.HoldersService._generate_quarter_keys(8)
    fmp = _QuarterFMP(fail={pairs[3]})
    svc, saved = _smart_money_service(monkeypatch, fmp)
    degraded: List[str] = []
    out = await svc._build_hedge_fund_smart_money("JOBY", daily_prices=[], degraded=degraded)
    await asyncio.sleep(0.05)
    assert fmp.stricts and all(fmp.stricts), "the quarter reads must be strict"
    assert degraded == [hs.INST_FLOW_QUARTER_FAILED]
    assert sum(p.has_activity for p in out.flow_data) == 7
    assert saved and len(saved[0]) == 7, "the good quarters are still stored"


@pytest.mark.asyncio
async def test_two_lost_quarters_add_the_reason_once(monkeypatch):
    pairs = hs.HoldersService._generate_quarter_keys(8)
    svc, _ = _smart_money_service(monkeypatch,
                                  _QuarterFMP(fail={pairs[0], pairs[7]},
                                              exc=FMPUnavailableException("503")))
    degraded: List[str] = ["Quote"]
    await svc._build_hedge_fund_smart_money("JOBY", daily_prices=[], degraded=degraded)
    assert degraded == ["Quote", hs.INST_FLOW_QUARTER_FAILED]


@pytest.mark.asyncio
async def test_a_lost_volatile_quarter_with_a_stored_row_reuses_it_and_stays_clean(monkeypatch):
    pairs = hs.HoldersService._generate_quarter_keys(8)
    latest = pairs[-1]
    stored = {"ticker": "JOBY", "year": latest[0], "quarter": latest[1], "buy_volume": 3.0,
              "sell_volume": 1.0, "net_flow": 2.0, "buyers_count": 9, "sellers_count": 2,
              "computed_at": "2026-12-01T00:00:00Z"}
    svc, _ = _smart_money_service(monkeypatch, _QuarterFMP(fail={latest}),
                                  existing={latest: stored})
    degraded: List[str] = []
    out = await svc._build_hedge_fund_smart_money("JOBY", daily_prices=[], degraded=degraded)
    assert degraded == []
    assert out.flow_data[-1].has_activity


@pytest.mark.asyncio
async def test_fmp_having_no_row_for_a_quarter_is_an_answer_not_a_failure(monkeypatch):
    """A quarter before the IPO: None, as today — no degraded reason."""
    pairs = hs.HoldersService._generate_quarter_keys(8)
    svc, _ = _smart_money_service(monkeypatch, _QuarterFMP(none=set(pairs[:3])))
    degraded: List[str] = []
    out = await svc._build_hedge_fund_smart_money("JOBY", daily_prices=[], degraded=degraded)
    assert degraded == []
    assert sum(p.has_activity for p in out.flow_data) == 5


@pytest.mark.asyncio
async def test_a_failed_split_lookup_degrades_the_build(monkeypatch):
    fmp = _QuarterFMP()
    svc, saved = _smart_money_service(monkeypatch, fmp, splits=None)
    degraded: List[str] = []
    await svc._build_hedge_fund_smart_money("JOBY", daily_prices=[], degraded=degraded)
    await asyncio.sleep(0.05)
    assert degraded == [hs.INST_FLOW_SPLITS_FAILED]
    assert fmp.stricts == [] and saved == []


@pytest.mark.asyncio
async def test_a_cancelled_quarter_read_is_re_raised_not_folded(monkeypatch):
    pairs = hs.HoldersService._generate_quarter_keys(8)
    svc, saved = _smart_money_service(
        monkeypatch, _QuarterFMP(fail={pairs[2]}, exc=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        await svc._build_hedge_fund_smart_money("JOBY", daily_prices=[], degraded=[])
    assert saved == []


@pytest.mark.asyncio
async def test_no_degraded_list_is_still_safe(monkeypatch):
    """A caller that passes no list (the signature's default) never raises on a failure."""
    pairs = hs.HoldersService._generate_quarter_keys(8)
    svc, _ = _smart_money_service(monkeypatch, _QuarterFMP(fail={pairs[1]}))
    out = await svc._build_hedge_fund_smart_money("JOBY", daily_prices=[])
    assert len(out.flow_data) == 8


@pytest.mark.asyncio
async def test_the_full_holders_build_carries_a_lost_quarter_into_degraded(monkeypatch):
    """End to end through `get_holders_with_status`: the reason reaches the build's list,
    so the 24 h write is skipped. Only STRICT reads fail (the aggregate read is not)."""
    monkeypatch.setattr(hs, "_cache", {})
    monkeypatch.setattr(hs, "_inflight", {})
    monkeypatch.setattr(hs, "_background_tasks", set())
    lost = hs.HoldersService._generate_quarter_keys(8)[4]

    class _LostQuarterFMP(cot_t._FMP):
        async def get_institutional_ownership_for_quarter(self, t, y, q, strict=False):
            if strict and (y, q) == lost:
                raise FMPRateLimitException("429")
            return None

    supabase = cot_t._Supabase()
    svc = cot_t._wired(_LostQuarterFMP(cot_t._venturo_rows(), summary={"cik": cot_t.CRWV_CIK}),
                       supabase)
    _resp, degraded = await svc.get_holders_with_status("CRWV")
    await cot_t._drain()
    assert hs.INST_FLOW_QUARTER_FAILED in degraded
    assert not [u for u in supabase.upserts if "response_json" in u], "pinned for 24 h"


# ══════════════════════════════════════════════════════════════════════════════════════
# 6. get_stock_peers: one bad row never blanks the rail
# ══════════════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
@pytest.mark.parametrize("rows,expected", [
    ([{"symbol": "LUV"}, {"symbol": None}, {}, "junk", {"symbol": " ltm "}, {"symbol": "JOBY"},
      {"symbol": "LUV"}, {"symbol": 42}, {"symbol": "   "}], ["LUV", "LTM"]),
    # the malformed row FIRST (only data[0] used to be checked)
    ([{"symbol": None}, {"symbol": "ACHR"}, {"symbol": "EH"}], ["ACHR", "EH"]),
    (["junk", {"symbol": "ACHR"}], ["ACHR"]),
    # legacy shape, with and without its own symbol
    ([{"symbol": "JOBY", "peersList": ["ACHR", None, "joby", "EH"]}], ["ACHR", "EH"]),
    ([{"peersList": ["ACHR", "EH"]}], ["ACHR", "EH"]),
    ([{"symbol": "ACHR"}, {"symbol": "EH"}], ["ACHR", "EH"]),     # control: clean rows
    ([], []),
    (None, []),
    ({"symbol": "ACHR"}, []),                                      # not a list
    ([None, "x", 3], []),
])
async def test_each_peer_row_is_read_on_its_own(rows, expected):
    peers = await _fmp_client(return_value=rows).get_stock_peers("joby")
    assert peers == expected


@pytest.mark.asyncio
async def test_a_failed_peers_request_is_an_empty_rail():
    client = _fmp_client(side_effect=FMPUnavailableException("503"))
    assert await client.get_stock_peers("JOBY") == []
