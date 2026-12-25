"""A PARTIAL Financial Health build is served UNRATED (2026-12-24).

The Overview's Financial Health card, Cay AI's one-line snapshot summary and the portfolio's
Financial Health band rated a Health Check build that had lost an FMP leg as if it were
whole, on every app build. A failed balance-sheet or income leg drops the Altman Z, a missing
Z votes the blend's neutral 3 (`_zscore_rating(None)`), and a company whose whole build read
Z 1.00 and 3/5 read 4/5: the partial card was rated HIGHER than the whole one. Now:

  * `health_snapshot_service.rating_withheld_reasons` names the reasons in a build status
    that withhold the rating. It fails closed: only "health_check" (the local fallback stood
    in), the two "benchmarks" reasons (every row still there) and the two no-values reasons
    (nothing measured, rated 0 already) keep it;
  * `_compute_with_status` serves such a card with rating 0 and no `weighted_score`, its rows
    unchanged (every iOS build draws it "--" with grey stars);
  * Cay AI's snapshot line reads the build status and says the rating could not be checked:
    never "too few comparable metrics" (a bank's standing answer) and never a rating.

Builds run through the REAL Health Check builder and the REAL snapshot builder over fake FMP
answers (no network). Every "unrated" assertion has a rated twin, so none can pass by
unrating everything.
"""

from __future__ import annotations

import ast
import copy
import inspect
import logging
import textwrap
from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Optional
from unittest.mock import AsyncMock

import pytest

from app.integrations.fmp import FMPNotEntitledException, FMPRateLimitException
from app.schemas.health_check import HealthCheckResponse
from app.schemas.stock_overview import SnapshotItemResponse, SnapshotMetricResponse
from app.services import health_check_service as hc
from app.services import health_snapshot_service as hs
from app.services.health_snapshot_service import rating_withheld_reasons
from app.services.sector_benchmark_lookup import BenchmarkLookupFailed


# ── shared inputs ─────────────────────────────────────────────────────────────

_PROFILE = {"symbol": "TEST", "sector": "Technology", "industry": "Software - Infrastructure",
            "mktCap": 200.0, "currency": "USD"}
_BANK = {"symbol": "TEST", "sector": "Financial Services", "industry": "Banks - Regional",
         "mktCap": 200.0, "currency": "USD"}
_FUND = {"symbol": "TEST", "sector": "", "industry": "", "isEtf": True, "mktCap": 200.0,
         "currency": "USD"}
# Every peer-compared row beats its median: D/E lower, the rest higher.
_RATIOS = {"debtToEquityRatioTTM": 0.5, "priceToEarningsRatioTTM": 25.0,
           "currentRatioTTM": 1.5, "interestCoverageRatioTTM": 20.0, "quickRatioTTM": 1.2}
_KEY_METRICS = {"returnOnEquityTTM": 0.30, "marketCap": 200.0}
_BENCH = {"debt_to_equity": 0.6, "pe_ratio": 28.0, "roe": 0.15, "current_ratio": 1.4,
          "interest_coverage": 15.0, "quick_ratio": 1.0}
# Altman Z 1.00 (distress): thin working capital, no retained earnings, thin EBIT.
_BS = {"totalAssets": 1000.0, "totalLiabilities": 900.0, "totalCurrentAssets": 100.0,
       "totalCurrentLiabilities": 100.0, "retainedEarnings": 0.0, "totalDebt": 50.0,
       "totalStockholdersEquity": 100.0, "cashAndCashEquivalents": 30.0,
       "netReceivables": 20.0, "reportedCurrency": "USD", "date": "2026-06-30"}
_QUARTER = {"operatingIncome": 7.5, "interestExpense": 0.3, "revenue": 192.5,
            "netIncome": 5.0, "ebitda": 9.0}

# The Health Check's legs and the FMP call each one makes.
_LEG_CALL = {
    "profile": "get_company_profile",
    "ratios": "get_ratios_ttm",
    "key_metrics": "get_key_metrics_ttm",
    "balance_sheet": "get_balance_sheet",
    "income": "get_income_statement",
}
_FALLBACK_LEGS = ("balance_sheet", "income", "profile")
_WITHHELD_LOG = "[health-rating-withheld]"


def _income(currency: str = "USD") -> List[Dict[str, Any]]:
    return [dict(_QUARTER, reportedCurrency=currency, date=day, period=period)
            for day, period in (("2026-06-30", "Q2"), ("2026-03-31", "Q1"),
                                ("2025-12-31", "Q4"), ("2025-09-30", "Q3"))]


def _statements(currency: str = "USD") -> Dict[str, Any]:
    return {"get_balance_sheet": [dict(_BS, reportedCurrency=currency)],
            "get_income_statement": _income(currency)}


def _hc_answers(profile: Dict[str, Any] = _PROFILE, *, fail: Iterable[str] = (),
                currency: str = "USD", empty: bool = False) -> Dict[str, Any]:
    """The Health Check's FMP answers: every leg answering, ``fail`` legs raising a 429.
    ``currency`` is the statements' (the profile stays USD: a two-currency filer).
    ``empty`` answers every statement leg with [] (a fund)."""
    answers: Dict[str, Any] = {
        "get_company_profile": dict(profile),
        "get_ratios_ttm": [] if empty else [dict(_RATIOS)],
        "get_key_metrics_ttm": [] if empty else [dict(_KEY_METRICS)],
        "get_earning_calendar_full": [],
    }
    answers.update({"get_balance_sheet": [], "get_income_statement": []} if empty
                   else _statements(currency))
    for leg in fail:
        answers[_LEG_CALL[leg]] = FMPRateLimitException("429 from the test")
    return answers


def _fallback_answers(*, fail: Iterable[str] = (), currency: str = "USD",
                      not_entitled: Iterable[str] = ()) -> Dict[str, Any]:
    """The snapshot's own fallback legs (read only once the Health Check has raised)."""
    answers: Dict[str, Any] = dict(_statements(currency),
                                   get_company_profile=dict(_PROFILE),
                                   get_key_metrics_ttm=[dict(_KEY_METRICS)])
    for leg in fail:
        answers[_LEG_CALL[leg]] = FMPRateLimitException("429 from the test")
    for leg in not_entitled:
        answers[_LEG_CALL[leg]] = FMPNotEntitledException("402 from the test")
    return answers


class _FakeFMP:
    """Per-method answers (a fresh copy each call); an exception is RAISED, like a failed
    leg. Any other method answers []."""

    def __init__(self, answers: Dict[str, Any]) -> None:
        self._answers = answers

    def __getattr__(self, name: str):
        async def _call(*args, **kwargs):
            answer = self._answers.get(name, [])
            if isinstance(answer, BaseException):
                raise answer
            return copy.deepcopy(answer)

        return _call


class _PeerLookup:
    """Peer medians for every compared metric (a successful lookup)."""

    def get_current_benchmarks(self, industry, sector, metrics):
        return {m: ({"value": _BENCH[m], "level": "industry", "peer_group_name": "Peers",
                     "n": 50} if m in _BENCH else None) for m in metrics}

    def get_current_benchmark_values(self, industry, sector, metrics):
        return {m: _BENCH.get(m) for m in metrics}


class _RaisingLookup:
    def get_current_benchmarks(self, industry, sector, metrics):
        raise RuntimeError("supabase down")

    def get_current_benchmark_values(self, industry, sector, metrics):
        raise RuntimeError("supabase down")


class _FailedLookup:
    """The shape `sector_benchmark_lookup` answers when its DB read failed."""

    def get_current_benchmarks(self, industry, sector, metrics):
        return BenchmarkLookupFailed({m: None for m in metrics})

    def get_current_benchmark_values(self, industry, sector, metrics):
        return BenchmarkLookupFailed({m: None for m in metrics})


async def _health_check_build(monkeypatch, answers: Dict[str, Any],
                              lookup: Any = None) -> HealthCheckResponse:
    """The REAL Health Check build over ``answers`` (no cache tier involved)."""
    monkeypatch.setattr(hc, "get_sector_benchmark_lookup", lambda: lookup or _PeerLookup())
    service = hc.HealthCheckService.__new__(hc.HealthCheckService)
    service.supabase = None
    service.fmp = _FakeFMP(answers)
    return (await service._build_health_check_full("TEST")).response


def _snapshot_service(monkeypatch, health: Any, fallback: Optional[Dict[str, Any]] = None,
                      lookup: Any = None):
    """The REAL HealthSnapshotService over a stub Health Check that answers ``health`` (or
    raises it). Fresh module memos, a Supabase-tier miss, the 24h write a no-op."""
    calls: List[str] = []

    class _HealthCheck:
        async def get_health_check(self, ticker):
            calls.append(ticker)
            if isinstance(health, BaseException):
                raise health
            return health

        def next_earnings_for(self, ticker, *, served):
            return None     # no pending report: the plain 24h row

    monkeypatch.setattr(hc, "get_health_check_service", lambda: _HealthCheck())
    monkeypatch.setattr(hs, "get_sector_benchmark_lookup", lambda: lookup or _PeerLookup())
    for memo in ("_cache", "_inflight", "_degraded_by_key", "_build_stamp_by_key"):
        monkeypatch.setattr(hs, memo, {})
    service = hs.HealthSnapshotService.__new__(hs.HealthSnapshotService)
    service.supabase = None
    service.fmp = _FakeFMP(fallback or {})
    monkeypatch.setattr(service, "_check_supabase_cache",
                        lambda ticker, raise_errors=False: None)
    monkeypatch.setattr(service, "_upsert_supabase_cache", lambda ticker, *rest: None)
    return service, calls


async def _card(monkeypatch, health: Any, fallback: Optional[Dict[str, Any]] = None,
                lookup: Any = None):
    service, _ = _snapshot_service(monkeypatch, health, fallback, lookup)
    return await service.get_health_snapshot_with_status("TEST")


def _rows(card: SnapshotItemResponse):
    return [(m.metric_key, m.name, m.value, m.score) for m in card.metrics]


def _assert_rated(card: SnapshotItemResponse) -> None:
    assert card.rating >= 1 and card.weighted_score is not None, (card.rating,
                                                                  card.weighted_score)


def _assert_unrated(card: SnapshotItemResponse) -> None:
    assert card.rating == 0 and card.weighted_score is None, (card.rating, card.weighted_score)


def _withheld_logs(caplog) -> List[str]:
    return [r.getMessage() for r in caplog.records if _WITHHELD_LOG in r.getMessage()]


# ── 1. the reason list ────────────────────────────────────────────────────────

_WHOLE = ["health_check", "benchmarks", "health_check:benchmarks",
          "health_check:no_metrics", "no_values"]


def test_a_clean_status_keeps_the_rating():
    assert rating_withheld_reasons([]) == []
    assert rating_withheld_reasons(()) == []


@pytest.mark.parametrize("reason", _WHOLE)
def test_each_whole_reason_keeps_the_rating(reason):
    assert rating_withheld_reasons([reason]) == []


def test_whole_reasons_together_keep_the_rating():
    assert rating_withheld_reasons(list(_WHOLE)) == []
    assert rating_withheld_reasons(("health_check:no_metrics", "no_values")) == []  # a fund


@pytest.mark.parametrize("leg", sorted(_LEG_CALL))
def test_a_failed_health_check_leg_withholds_it(leg):
    reason = f"health_check:{leg}"
    assert rating_withheld_reasons([reason]) == [reason]
    # Beside whole reasons too, and only the failed leg is named.
    assert rating_withheld_reasons(
        ["health_check:benchmarks", reason, "health_check:no_metrics", "no_values"],
    ) == [reason]


@pytest.mark.parametrize("leg", [*_FALLBACK_LEGS, "key_metrics"])
def test_a_failed_fallback_leg_withholds_it(leg):
    assert rating_withheld_reasons(["health_check", leg]) == [leg]
    assert rating_withheld_reasons(["health_check", leg, "benchmarks"]) == [leg]


def test_every_failed_leg_is_named_in_order():
    status = ["health_check:income", "health_check:benchmarks", "health_check:ratios"]
    assert rating_withheld_reasons(status) == ["health_check:income", "health_check:ratios"]


@pytest.mark.parametrize("reason", [
    "status_unknown",           # the memo lost the served object
    "health_check:calendar",    # a reason added later
    "something_new",
    "Benchmarks",               # exact names only
    " benchmarks",
    "health_check:",
    "health_check:health_check",
    "",
])
def test_any_other_reason_withholds_it(reason):
    assert rating_withheld_reasons([reason]) == [reason]


@pytest.mark.parametrize("status", [
    None, "", "benchmarks", "health_check", {"benchmarks"}, {"benchmarks": True}, 0, 1.5,
    iter(["benchmarks"]), object(),
], ids=lambda s: type(s).__name__ + (f"={s!r}" if isinstance(s, str) else ""))
def test_a_status_that_is_not_a_list_fails_closed(status):
    # A bare string is the trap: iterating "" would read as a clean status.
    assert rating_withheld_reasons(status) == ["status_unknown"]


class _PrintsAsBenchmarks:
    """Not a string, though it prints as a whole reason."""

    def __str__(self) -> str:
        return "benchmarks"


@pytest.mark.parametrize("entry", [None, 1, b"benchmarks", ["benchmarks"], ("benchmarks",),
                                   _PrintsAsBenchmarks()],
                         ids=lambda e: type(e).__name__)
def test_an_entry_that_is_not_a_string_fails_closed(entry):
    assert rating_withheld_reasons(["benchmarks", entry]) == [str(entry)]


def test_the_whole_set_is_exactly_the_reviewed_one():
    """Widening it re-opens the bug for that reason: decide it, then change this pin."""
    assert hs._RATING_WHOLE_REASONS == frozenset(_WHOLE)


# ── 2. the Health Check path, end to end ───────────────────────────────────────


@pytest.mark.asyncio
async def test_the_whole_build_is_rated_and_logs_no_withholding(monkeypatch, caplog):
    health = await _health_check_build(monkeypatch, _hc_answers())
    assert health.degraded == []
    with caplog.at_level(logging.INFO, logger=hs.__name__):
        card, status = await _card(monkeypatch, health)
    assert status == []
    _assert_rated(card)
    assert card.rating == 3, "the reported case: Z 1.00, every peer row favourable, 3/5"
    assert _withheld_logs(caplog) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("leg", ["balance_sheet", "income"])
async def test_a_build_that_lost_its_z_is_unrated_and_keeps_every_other_row(
    monkeypatch, caplog, leg,
):
    """The reported bug: this build used to read 4/5 beside the whole build's 3/5."""
    whole, _ = await _card(monkeypatch, await _health_check_build(monkeypatch, _hc_answers()))
    health = await _health_check_build(monkeypatch, _hc_answers(fail=[leg]))
    assert health.degraded == [leg]
    with caplog.at_level(logging.INFO, logger=hs.__name__):
        card, status = await _card(monkeypatch, health)
    assert status == [f"health_check:{leg}"]
    _assert_unrated(card)
    assert _rows(card) == [row for row in _rows(whole) if row[0] != "altman_z"]
    logs = _withheld_logs(caplog)
    assert len(logs) == 1, logs
    # The log names what the blend would have shown: one star above the whole build.
    assert "rating=4" in logs[0] and f"reasons=health_check:{leg}" in logs[0]


@pytest.mark.asyncio
async def test_a_same_currency_filer_missing_its_key_metrics_is_unrated_rows_unchanged(
    monkeypatch,
):
    """Fail closed: this leg moves nothing on this card (its ROE row is hidden), and the
    card is still withheld for the 5 minutes the build is served."""
    whole, _ = await _card(monkeypatch, await _health_check_build(monkeypatch, _hc_answers()))
    card, status = await _card(
        monkeypatch, await _health_check_build(monkeypatch, _hc_answers(fail=["key_metrics"])))
    assert status == ["health_check:key_metrics"]
    _assert_unrated(card)
    assert _rows(card) == _rows(whole)


@pytest.mark.asyncio
async def test_a_two_currency_filer_missing_its_key_metrics_loses_its_z_and_is_unrated(
    monkeypatch, caplog,
):
    """Statements in EUR, profile in USD: only key metrics give the cap in the statements'
    currency, so the leg failing drops the Z exactly as a failed balance sheet does."""
    whole, whole_status = await _card(
        monkeypatch, await _health_check_build(monkeypatch, _hc_answers(currency="EUR")))
    assert whole_status == []
    _assert_rated(whole)
    assert "altman_z" in [row[0] for row in _rows(whole)]
    health = await _health_check_build(
        monkeypatch, _hc_answers(fail=["key_metrics"], currency="EUR"))
    with caplog.at_level(logging.INFO, logger=hs.__name__):
        card, status = await _card(monkeypatch, health)
    assert status == ["health_check:key_metrics"]
    _assert_unrated(card)
    assert "altman_z" not in [row[0] for row in _rows(card)]
    assert any(f"rating={whole.rating + 1}" in line for line in _withheld_logs(caplog))


@pytest.mark.asyncio
@pytest.mark.parametrize("leg", ["ratios", "profile"])
async def test_a_build_left_with_one_scored_row_is_unrated_with_its_values(monkeypatch, leg):
    """Rated 0 before this fix as well (too few scored rows); the status still says why."""
    whole, _ = await _card(monkeypatch, await _health_check_build(monkeypatch, _hc_answers()))
    card, status = await _card(
        monkeypatch, await _health_check_build(monkeypatch, _hc_answers(fail=[leg])))
    assert status == [f"health_check:{leg}"]
    _assert_unrated(card)
    whole_values = {row[0]: row[2] for row in _rows(whole)}
    shown = [row for row in _rows(card) if row[0]]
    assert shown, "the rows of the legs that answered are still served"
    for key, _name, value, _score in shown:
        assert value == whole_values[key], (key, value)


@pytest.mark.asyncio
@pytest.mark.parametrize("lookup", [_RaisingLookup(), _FailedLookup()],
                         ids=["lookup_raises", "lookup_failed_shape"])
async def test_a_failed_peer_lookup_keeps_the_rating(monkeypatch, caplog, lookup):
    """Every row is still there and scored, on the Health Check's absolute bands."""
    health = await _health_check_build(monkeypatch, _hc_answers(), lookup=lookup)
    assert health.degraded == ["benchmarks"]
    with caplog.at_level(logging.INFO, logger=hs.__name__):
        card, status = await _card(monkeypatch, health)
    assert status == ["health_check:benchmarks"]
    _assert_rated(card)
    assert len(card.metrics) == 5 and all(m.score is not None for m in card.metrics)
    assert _withheld_logs(caplog) == []


@pytest.mark.asyncio
async def test_a_failed_peer_lookup_beside_a_failed_leg_is_unrated(monkeypatch):
    health = await _health_check_build(monkeypatch, _hc_answers(fail=["income"]),
                                       lookup=_RaisingLookup())
    card, status = await _card(monkeypatch, health)
    assert status == ["health_check:income", "health_check:benchmarks"]
    _assert_unrated(card)


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [(), ("profile",)], ids=["fund", "fund_profile_failed"])
async def test_a_funds_empty_build_stays_the_placeholder_and_logs_nothing(
    monkeypatch, caplog, fail,
):
    health = await _health_check_build(monkeypatch, _hc_answers(_FUND, fail=fail, empty=True))
    assert health.degraded == [*fail, "no_metrics"]
    with caplog.at_level(logging.INFO, logger=hs.__name__):
        card, status = await _card(monkeypatch, health)
    assert status == [*(f"health_check:{leg}" for leg in fail), "health_check:no_metrics",
                      "no_values"]
    _assert_unrated(card)
    assert [(m.name, m.value) for m in card.metrics] == [("Financial Health", "—")]
    # Rated 0 already (nothing measured): the guard changes nothing, so it says nothing.
    assert _withheld_logs(caplog) == []
    assert rating_withheld_reasons(status) == [f"health_check:{leg}" for leg in fail]


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [(), ("income",)], ids=["bank", "bank_income_failed"])
async def test_a_banks_card_is_unrated_either_way_with_its_one_row(monkeypatch, caplog, fail):
    """A bank's card is unrated on its own (only D/E is comparable): a failed leg changes
    only the reason, never the row."""
    health = await _health_check_build(monkeypatch, _hc_answers(_BANK, fail=fail))
    with caplog.at_level(logging.INFO, logger=hs.__name__):
        card, status = await _card(monkeypatch, health)
    assert status == [f"health_check:{leg}" for leg in fail]
    _assert_unrated(card)
    assert [(row[0], row[2]) for row in _rows(card)] == [("debt_to_equity", "0.50")]
    assert _withheld_logs(caplog) == []


# ── 3. the local fallback (the Health Check raised) ────────────────────────────


@pytest.mark.asyncio
async def test_the_fallback_standing_in_for_a_raised_health_check_is_rated(monkeypatch):
    card, status = await _card(monkeypatch, RuntimeError("health check down"),
                               _fallback_answers())
    assert status == ["health_check"]
    _assert_rated(card)


@pytest.mark.asyncio
@pytest.mark.parametrize("leg", _FALLBACK_LEGS)
async def test_a_fallback_missing_a_leg_is_unrated(monkeypatch, leg):
    """A failed income leg used to rate this card one star ABOVE the whole fallback (no
    interest coverage, no Z: the neutral 3); the other two were unrated already."""
    card, status = await _card(monkeypatch, RuntimeError("health check down"),
                               _fallback_answers(fail=[leg]))
    assert status == ["health_check", leg]
    _assert_unrated(card)
    assert any(m.value not in ("—", None) for m in card.metrics), "rows still served"


@pytest.mark.asyncio
async def test_a_two_currency_fallback_missing_its_key_metrics_is_unrated(monkeypatch):
    whole, whole_status = await _card(monkeypatch, RuntimeError("health check down"),
                                      _fallback_answers(currency="EUR"))
    assert whole_status == ["health_check"]
    _assert_rated(whole)
    card, status = await _card(monkeypatch, RuntimeError("health check down"),
                               _fallback_answers(fail=["key_metrics"], currency="EUR"))
    assert status == ["health_check", "key_metrics"]
    _assert_unrated(card)


@pytest.mark.asyncio
async def test_a_fallback_whose_peer_lookup_failed_keeps_the_reason_whole(monkeypatch):
    """"benchmarks" never withholds; this card is unrated by the scored-row floor instead
    (its compared rows have no median to score against), exactly as before."""
    card, status = await _card(monkeypatch, RuntimeError("health check down"),
                               _fallback_answers(), lookup=_RaisingLookup())
    assert status == ["health_check", "benchmarks"]
    assert rating_withheld_reasons(status) == []
    _assert_unrated(card)


@pytest.mark.asyncio
@pytest.mark.parametrize("not_entitled", [(), ("income",)], ids=["hc_only", "hc_and_income"])
async def test_a_permanent_licence_gap_is_the_answer_and_stays_rated(monkeypatch,
                                                                     not_entitled):
    """A not-entitled slice never comes back on retry, so the build without it is whole."""
    card, status = await _card(monkeypatch, FMPNotEntitledException("402 from the test"),
                               _fallback_answers(not_entitled=not_entitled))
    assert status == []
    _assert_rated(card)


# ── 4. every reader of the card ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_every_tier_serves_the_same_unrated_card(monkeypatch, caplog):
    health = await _health_check_build(monkeypatch, _hc_answers(fail=["income"]))
    service, calls = _snapshot_service(monkeypatch, health)
    with caplog.at_level(logging.INFO, logger=hs.__name__):
        first, status = await service.get_health_snapshot_with_status("TEST")
        again, again_status = await service.get_health_snapshot_with_status("TEST")
    assert calls == ["TEST"], "the second read is the snapshot's own Tier-1 hit"
    assert again is first and again_status == status == ["health_check:income"]
    _assert_unrated(again)
    assert len(_withheld_logs(caplog)) == 1, "logged at the build, not on every hit"
    assert await service.get_health_snapshot("TEST") is first
    peeked = await service.peek_health_snapshot_with_status("TEST")
    assert peeked is not None and peeked[0] is first and peeked[1] == ["health_check:income"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fail, rated", [((), True), (("balance_sheet",), False)],
                         ids=["whole", "balance_sheet_failed"])
async def test_the_overview_shows_the_partial_card_unrated_and_incomplete(monkeypatch, fail,
                                                                          rated):
    from app.services import stock_overview_service as overview

    health = await _health_check_build(monkeypatch, _hc_answers(fail=fail))
    service, _ = _snapshot_service(monkeypatch, health)
    leg = await overview._snapshot_with_status(service, "get_health_snapshot", "TEST")
    incomplete: List[str] = []
    card = overview._settle_snapshot_leg("TEST", "health", leg, incomplete)
    body = card.model_dump()
    if rated:
        assert incomplete == [] and body["rating"] >= 1 and body["weighted_score"] is not None
    else:
        assert incomplete == ["health"]
        assert body["rating"] == 0 and body["weighted_score"] is None
        assert [m["value"] for m in body["metrics"]] == ["0.50", "1.50", "20.00", "1.20"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fail, rated", [((), True), (("income",), False)],
                         ids=["whole", "income_failed"])
async def test_the_portfolio_band_reads_the_partial_card_as_not_rated(monkeypatch, fail,
                                                                      rated):
    from app.services import portfolio_insights_service as pis

    health = await _health_check_build(monkeypatch, _hc_answers(fail=fail))
    service, _ = _snapshot_service(monkeypatch, health)
    monkeypatch.setattr(hs, "get_health_snapshot_service", lambda: service)
    read = await pis.PortfolioInsightsService._quality_raters()["health"]("TEST")
    peeked = await pis.PortfolioInsightsService._quality_peekers()["health"]("TEST")
    if rated:
        assert not isinstance(read, pis._DegradedRead) and read.rating == 3
        assert not isinstance(peeked, pis._DegradedRead) and peeked.rating == 3
    else:
        # Still unread for the digest (a degraded read), and now Not rated, not 4/5.
        assert isinstance(read, pis._DegradedRead) and read.rating == 0
        assert isinstance(peeked, pis._DegradedRead) and peeked.rating == 0


# ── 5. Cay AI's snapshot line ─────────────────────────────────────────────────


def _health_card(rating: int, weighted: Optional[float]) -> SnapshotItemResponse:
    return SnapshotItemResponse(
        category="Financial Health", rating=rating, weighted_score=weighted,
        computed_at="2026-12-24T15:00:00Z",
        metrics=[SnapshotMetricResponse(name="Debt-to-Equity", value="0.95",
                                        metric_key="debt_to_equity", score=4)],
    )


def _patch_chat_snapshots(monkeypatch, health_answer: Any) -> None:
    """The four other cards missing (None); Financial Health's status read answers
    ``health_answer`` (or raises it)."""
    from app.services import growth_snapshot_service as gs
    from app.services import ownership_snapshot_service as os_
    from app.services import profitability_snapshot_service as ps
    from app.services import valuation_snapshot_service as vs

    for module, key in ((ps, "profitability"), (gs, "growth"), (vs, "valuation"),
                        (os_, "ownership")):
        monkeypatch.setattr(module, f"get_{key}_snapshot_service", lambda key=key:
                            SimpleNamespace(**{f"get_{key}_snapshot": AsyncMock(return_value=None)}))

    async def _with_status(_ticker):
        if isinstance(health_answer, BaseException):
            raise health_answer
        return health_answer

    monkeypatch.setattr(hs, "get_health_snapshot_service",
                        lambda: SimpleNamespace(get_health_snapshot_with_status=_with_status))


async def _summary(monkeypatch, health_answer: Any) -> Optional[str]:
    from app.services.chat_service import ChatService

    _patch_chat_snapshots(monkeypatch, health_answer)
    return await ChatService.__new__(ChatService)._get_snapshot_summary("TEST")


# Every card is missing in these cases (the four others answer None).
_MISSING_TAIL = "Financial Health, Insiders & Ownership snapshots unavailable right now"


def _partial_line() -> str:
    from app.services import chat_service as cs

    return f"Financial Health{cs._UNRATED_SNAPSHOT_MARK}{cs._UNRATED_PARTIAL_BUILD_REASON})."


@pytest.mark.asyncio
async def test_chat_says_a_partial_cards_rating_could_not_be_checked(monkeypatch):
    from app.services.chat_service import ChatService

    health = await _health_check_build(monkeypatch, _hc_answers(fail=["balance_sheet"]))
    service, _ = _snapshot_service(monkeypatch, health)
    summary = await _summary(monkeypatch, await service.get_health_snapshot_with_status("TEST"))
    assert _partial_line() in summary
    assert "its rating could not be checked" in summary and "not a low rating" in summary
    assert "too few comparable metrics" not in summary
    assert "Financial Health: Solid" not in summary and "/5)" not in summary
    # The figures of the legs that answered are still given, and the line counts as data.
    assert "0.50" in summary and "20.00" in summary
    assert ChatService._snapshot_summary_has_data(summary)


@pytest.mark.asyncio
async def test_chat_gives_the_whole_builds_rating(monkeypatch):
    health = await _health_check_build(monkeypatch, _hc_answers())
    service, _ = _snapshot_service(monkeypatch, health)
    summary = await _summary(monkeypatch, await service.get_health_snapshot_with_status("TEST"))
    assert "Financial Health: Moderate (3/5)." in summary
    assert "its rating could not be checked" not in summary


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [
    ["health_check:balance_sheet"], ["health_check", "income"], ["status_unknown"], None,
    "benchmarks",
], ids=["failed_leg", "fallback_leg", "status_unknown", "none", "bare_string"])
async def test_chat_never_repeats_a_rating_its_status_withholds(monkeypatch, status):
    """Belt and braces: a RATED card beside a status that withholds it (a regression in the
    build, or an unreadable status) is still never given a rating."""
    summary = await _summary(monkeypatch, (_health_card(4, 3.6), status))
    assert _partial_line() in summary
    assert "(4/5)" not in summary and "Solid" not in summary
    assert "Debt-to-Equity: 0.95" in summary


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [[], ["health_check"], ["benchmarks"],
                                    ["health_check:benchmarks"]],
                         ids=["clean", "fallback", "benchmarks", "hc_benchmarks"])
async def test_chat_gives_a_rating_its_status_keeps(monkeypatch, status):
    summary = await _summary(monkeypatch, (_health_card(4, 3.6), status))
    assert "Financial Health: Solid (4/5). Debt-to-Equity: 0.95" in summary
    assert "its rating could not be checked" not in summary


@pytest.mark.asyncio
@pytest.mark.parametrize("status, partial", [([], False), (["health_check:income"], True)],
                         ids=["bank", "bank_income_failed"])
async def test_chat_tells_a_banks_standing_answer_from_a_partial_build(monkeypatch, status,
                                                                      partial):
    summary = await _summary(monkeypatch, (_health_card(0, None), status))
    if partial:
        assert _partial_line() in summary and "too few comparable metrics" not in summary
    else:
        assert "Financial Health: not rated (too few comparable metrics)." in summary
        assert "its rating could not be checked" not in summary


@pytest.mark.asyncio
async def test_chat_names_a_health_card_that_could_not_be_read(monkeypatch):
    summary = await _summary(monkeypatch, RuntimeError("upstream 503"))
    assert _MISSING_TAIL in summary
    assert _partial_line() not in summary


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [_health_card(4, 3.6), (_health_card(4, 3.6),),
                                    (_health_card(4, 3.6), [], "extra"), None],
                         ids=["bare_card", "one_tuple", "three_tuple", "none"])
async def test_chat_treats_a_status_read_of_the_wrong_shape_as_unavailable(monkeypatch,
                                                                          caplog, answer):
    from app.services import chat_service as cs

    with caplog.at_level(logging.WARNING, logger=cs.__name__):
        summary = await _summary(monkeypatch, answer)
    assert "(4/5)" not in summary and _partial_line() not in summary
    assert _MISSING_TAIL in summary
    assert any("not (card, status)" in r.getMessage() for r in caplog.records)


# ── 6. one rule with the old-app gate, and every reason classified ────────────


def _function_tree(fn) -> ast.AST:
    """``fn``'s source as a tree: comments are gone, so prose cannot satisfy a scan."""
    return ast.parse(textwrap.dedent(inspect.getsource(fn)))


def _appended_literals(tree: ast.AST) -> set:
    """Every string literal passed to ``degraded.append(...)``."""
    return {
        node.args[0].value for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "append" and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "degraded" and len(node.args) == 1
        and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
    }


def _health_check_leg_names() -> set:
    """The names in the Health Check's ``for leg_name, leg in (("profile", profile), ...)``."""
    tree = _function_tree(hc.HealthCheckService._build_health_check_full)
    names: set = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.For) and isinstance(node.target, ast.Tuple)
                and [getattr(t, "id", None) for t in node.target.elts] == ["leg_name", "leg"]
                and isinstance(node.iter, ast.Tuple)):
            names |= {pair.elts[0].value for pair in node.iter.elts}
    return names


def _fallback_loop_legs() -> set:
    """The names in the fallback's ``zip(("balance_sheet", "income", "profile"), legs)``."""
    tree = _function_tree(hs.HealthSnapshotService._compute_with_status)
    names: set = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "zip" and len(node.args) == 2
                and isinstance(node.args[0], ast.Tuple)
                and getattr(node.args[1], "id", None) == "legs"):
            names |= {elt.value for elt in node.args[0].elts}
    return names


def test_the_card_and_the_old_app_gate_agree_on_every_health_check_reason():
    """The Overview card (every app) and the Health Check route's old-app gate (1.01-1.05)
    make the same call on every reason the Health Check names: the rating stands on both
    screens, or on neither."""
    from app.api.v1.endpoints import stocks

    appended = _appended_literals(_function_tree(hc.HealthCheckService._build_health_check_full))
    legs = _health_check_leg_names()
    assert appended == {"benchmarks", "no_metrics"}, appended
    assert legs == set(_LEG_CALL), legs
    for reason in sorted(appended | legs):
        card_keeps = rating_withheld_reasons([f"health_check:{reason}"]) == []
        gate_keeps = reason in stocks._HC_WHOLE_RATING_REASONS
        assert card_keeps == gate_keeps, reason


def test_every_reason_the_fallback_names_is_classified():
    """A reason added to the card's own fallback later withholds the rating by default; one
    that leaves the rating standing goes into `_RATING_WHOLE_REASONS` on purpose, here too."""
    tree = _function_tree(hs.HealthSnapshotService._compute_with_status)
    appended = _appended_literals(tree)
    loop_legs = _fallback_loop_legs()
    assert appended == {"health_check", "key_metrics", "benchmarks", "no_values"}, appended
    assert loop_legs == set(_FALLBACK_LEGS), loop_legs
    kept = {reason for reason in appended | loop_legs if rating_withheld_reasons([reason]) == []}
    assert kept == {"health_check", "benchmarks", "no_values"}, kept
