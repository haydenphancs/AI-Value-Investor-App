"""Weekly AI portfolio digest — the service (`portfolio_digest_service`).

Hermetic: every leg (the holdings read, the insights computation, the weekly closes, the
earnings calendar, the quality peeks, the model, the attempts ledger, the cache table) is a
stub on the module's own seams. The insights computation is STUBBED on purpose: its real
module is being rewritten in parallel (batch 2), and the digest relies only on fields that
exist today.

Covers every status, the two cache tiers, the in-flight leader, the weekly caps (incl. fail
closed), the one re-ask, the overall deadline, the validator integration, the memo of weekly
moves, shutdown, and source guards (no quote endpoints; the model never serialised).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import settings
from app.schemas import portfolio_digest as sch
from app.services import portfolio_digest_facts as f
from app.services import portfolio_digest_service as svc
from app.services.agents.persona_config import ADVICE_BOUNDARY, IDENTITY_RULE
from app.services.agents.portfolio_boundary import PORTFOLIO_DIGEST_DISCLAIMER
from app.utils.market_hours import ET

_BACKEND = Path(__file__).resolve().parents[1]
_USER = "11111111-2222-4333-8444-555555555555"
_PID = "a1a1a1a1-0000-4000-8000-000000000001"
_NOW = datetime(2026, 12, 12, 10, 0, tzinfo=ET)      # Saturday: covers Dec 7-11
_WEEK = f.covered_week(_NOW)

_ROWS = [
    {"ticker": "NVDA", "shares": 10, "market_value": None},
    {"ticker": "AAPL", "shares": None, "market_value": 25000.0},
    {"ticker": "BTCUSD", "shares": 0.5, "market_value": None},
]

# Honest text for the env's facts (NVDA -5.0%, BTCUSD +10.0%, AAPL +1.0%; AAPL reports Thu
# after the close; Financial Health 2 Solid or High + 1 Not rated). It must pass BOTH the
# advice rules and the claim checks.
_GOOD = {
    "headline": "Technology carries the largest share of this portfolio's value this week.",
    "concentration": "Technology is the largest sector, led by NVDA, and the Caydex label reads "
                     "Somewhat concentrated.",
    "movers": "BTCUSD rose over the week while NVDA fell.",
    "events": "AAPL has an earnings date listed for Thursday, after the close.",
    "quality": "Financial Health ratings include Solid or High and Not rated.",
}


def _insights():
    return SimpleNamespace(
        score=38, zone="red", effective_holdings=2.6, message="Somewhat concentrated",
        sector_count=2, holdings_count=3, total_value=123456.78,
        holdings=[
            SimpleNamespace(ticker="NVDA", status="scored", weight=50.0, sector="Technology",
                            size="Mega Cap"),
            SimpleNamespace(ticker="AAPL", status="scored", weight=35.0, sector="Technology",
                            size="Mega Cap"),
            SimpleNamespace(ticker="BTCUSD", status="scored", weight=15.0, sector=None, size=None),
        ],
        concentration=SimpleNamespace(
            largest_ticker="NVDA", largest_pct=50.0, top3_pct=100.0, top5_pct=100.0,
            top_sector="Technology", top_sector_pct=85.0, top_sector_industries=[],
        ),
    )


class _Env:
    """Records every call to every leg; each leg's behaviour is a field a test can swap."""

    def __init__(self):
        self.calls: dict[str, list] = {}
        self.rows = [dict(r) for r in _ROWS]
        self.rows_after = None            # rows the re-read sees (None = same)
        self.insights = _insights()
        self.answers: list = [_GOOD]      # one per model call; an Exception is raised
        self.model_delay = 0.0
        self.claim = {"allowed": True, "attempt_id": 7}
        self.cache_rows: list = []
        self.cache_read_error = None
        self.fmp = {
            "NVDA": [{"date": "2026-12-04", "close": 100.0}, {"date": "2026-12-11", "close": 95.0}],
            "AAPL": [{"date": "2026-12-04", "close": 200.0}, {"date": "2026-12-11", "close": 202.0}],
        }
        self.cg = {"BTCUSD": [{"date": "2026-12-04", "close": 90000.0},
                              {"date": "2026-12-11", "close": 99000.0}]}
        self.events = [f.EarningsEvent("AAPL", date(2026, 12, 17), f.TIMING_AFTER_CLOSE)]
        self.quality = f.QualityMix(
            considered=3,
            dimensions=(("Financial Health", (("Solid or High", 2), ("Moderate", 0),
                                              ("Soft or Low", 0), ("Not rated", 1))),),
            band_labels=("Solid or High", "Moderate", "Soft or Low", "Not rated"),
        )

    def hit(self, name, *args):
        self.calls.setdefault(name, []).append(args)

    def n(self, name):
        return len(self.calls.get(name, []))


@pytest.fixture
def env(monkeypatch):
    svc._reset_for_tests()
    e = _Env()
    monkeypatch.setattr(svc, "_now", lambda: _NOW)

    async def read_rows(pid):
        e.hit("read_rows", pid)
        if e.n("read_rows") > 1 and e.rows_after is not None:
            return [dict(r) for r in e.rows_after]
        if isinstance(e.rows, Exception):
            raise e.rows
        return [dict(r) for r in e.rows]

    async def insights(uid, pid):
        e.hit("insights", uid, pid)
        if isinstance(e.insights, Exception):
            raise e.insights
        return e.insights

    async def fmp(symbol, start, end):
        e.hit("fmp", symbol, start, end)
        v = e.fmp.get(symbol, [])
        if isinstance(v, Exception):
            raise v
        return v

    async def cg(symbol, start, end, today):
        e.hit("cg", symbol, start, end)
        v = e.cg.get(symbol, [])
        if isinstance(v, Exception):
            raise v
        return v

    async def events(held, today):
        e.hit("events", tuple(held), today)
        if isinstance(e.events, Exception):
            raise e.events
        return e.events

    async def quality(tickers):
        e.hit("quality", tuple(tickers))
        if isinstance(e.quality, Exception):
            raise e.quality
        return e.quality

    async def model(prompt):
        e.hit("model", prompt)
        if e.model_delay:
            await asyncio.sleep(e.model_delay)
        idx = min(e.n("model"), len(e.answers)) - 1
        a = e.answers[idx]
        if isinstance(a, Exception):
            raise a
        return {"text": a if isinstance(a, str) else json.dumps(a), "model": "x",
                "tokens_used": 1, "finish_reason": "STOP"}

    async def claim(uid, pid, week):
        e.hit("claim", uid, pid, week)
        if isinstance(e.claim, Exception):
            raise e.claim
        c = e.claim
        if c.get("allowed") is True and not isinstance(c.get("attempt_id"), int):
            raise svc.DigestLedgerError("no attempt id")
        return svc.AttemptClaim(c["allowed"], c.get("attempt_id"))

    async def finish(uid, attempt_id, outcome):
        e.hit("finish", uid, attempt_id, outcome)

    async def read_cache(uid, pid):
        e.hit("read_cache", uid, pid)
        if e.cache_read_error is not None:
            raise e.cache_read_error
        return list(e.cache_rows)

    async def write_cache(row):
        e.hit("write_cache", row)
        e.cache_rows.insert(0, row)

    monkeypatch.setattr(svc, "_read_entered_source_rows", read_rows)
    monkeypatch.setattr(svc, "_compute_insights", insights)
    monkeypatch.setattr(svc, "_fetch_fmp_rows", fmp)
    monkeypatch.setattr(svc, "_fetch_coingecko_rows", cg)
    monkeypatch.setattr(svc, "_read_earnings_events", events)
    monkeypatch.setattr(svc, "_quality_mix", quality)
    monkeypatch.setattr(svc, "_call_model", model)
    monkeypatch.setattr(svc, "_claim_attempt", claim)
    monkeypatch.setattr(svc, "_finish_attempt", finish)
    monkeypatch.setattr(svc, "_read_cache_rows", read_cache)
    monkeypatch.setattr(svc, "_write_cache_row", write_cache)
    yield e
    svc._reset_for_tests()


async def _drain():
    """Let the background writes (cache row, ledger outcome) finish."""
    for _ in range(5):
        pending = [t for t in list(svc._BACKGROUND) if not t.done()]
        if not pending:
            return
        await asyncio.gather(*pending, return_exceptions=True)


async def _generate():
    r = await svc.PortfolioDigestService().generate_digest(_USER, _PID)
    await _drain()
    return r


# ── the happy path ───────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_generation_is_ready_with_code_rendered_numbers(env):
    r = await _generate()
    assert r.status == sch.STATUS_READY
    assert r.week.label == _WEEK.label and r.week.start_date == "2026-12-07"
    d = r.digest
    assert d.headline == _GOOD["headline"]
    assert d.disclaimer == PORTFOLIO_DIGEST_DISCLAIMER
    movers = next(s for s in d.sections if s.key == "movers")
    assert [(x.label, x.value) for x in movers.rows] == [
        ("BTCUSD", "+10.0%"), ("NVDA", "-5.0%"), ("AAPL", "+1.0%")]
    assert movers.text == _GOOD["movers"]
    assert env.n("model") == 1 and env.n("claim") == 1
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_READY)]
    (row,) = [c[0] for c in env.calls["write_cache"]]
    assert row["week_label"] == _WEEK.label and row["digest_version"] == svc.DIGEST_VERSION
    assert row["portfolio_id"] == _PID and row["user_id"] == _USER
    assert row["holdings_hash"] == f.holdings_hash(f.entered_rows(_ROWS))


@pytest.mark.asyncio
async def test_the_model_is_never_serialised_into_the_response(env):
    r = await _generate()
    blob = r.model_dump_json()
    assert settings.PORTFOLIO_DIGEST_MODEL not in blob
    assert "gemini" not in blob.lower() and '"model"' not in blob


@pytest.mark.asyncio
async def test_the_prompt_carries_no_dollars_shares_or_name_and_is_fenced(env):
    await _generate()
    (prompt,) = env.calls["model"][0]
    assert "123456" not in prompt and "25000" not in prompt and "total_value" not in prompt
    assert '"shares"' not in prompt
    fences = re.findall(r"<<<PORTFOLIO DATA [0-9a-f]{16}>>>", prompt)
    assert len(fences) >= 3 and len(set(fences)) == 1   # the same nonce, named + 2 fence lines


@pytest.mark.asyncio
async def test_the_week_anchors_reach_the_price_reads(env):
    await _generate()
    fmp_calls = {c[0]: (c[1], c[2]) for c in env.calls["fmp"]}
    assert fmp_calls["NVDA"] == (date(2026, 12, 4), date(2026, 12, 11))
    assert env.calls["cg"][0][1:] == (date(2026, 12, 4), date(2026, 12, 11))
    assert "BTCUSD" not in fmp_calls


# ── the two tiers ────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_memory_hit_is_free(env):
    await _generate()
    r = await _generate()
    assert r.status == sch.STATUS_READY
    assert env.n("claim") == 1 and env.n("model") == 1 and env.n("read_cache") == 1


@pytest.mark.asyncio
async def test_a_stored_hit_is_free_and_warms_memory(env):
    await _generate()
    svc._MEMORY.clear()
    r = await _generate()
    assert r.status == sch.STATUS_READY
    assert env.n("claim") == 1 and env.n("model") == 1
    assert len(svc._MEMORY) == 1


@pytest.mark.asyncio
async def test_a_stored_digest_of_another_version_is_regenerated(env):
    await _generate()
    svc._MEMORY.clear()
    env.cache_rows[0]["digest_version"] = "p0.f0.r0"
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2


@pytest.mark.asyncio
async def test_a_price_change_does_not_miss_the_cache_but_an_amount_change_does(env):
    await _generate()
    env.fmp["NVDA"] = [{"date": "2026-12-04", "close": 1.0}, {"date": "2026-12-11", "close": 2.0}]
    await _generate()
    assert env.n("model") == 1
    env.rows[1]["market_value"] = 25000.01
    await _generate()
    assert env.n("model") == 2


@pytest.mark.asyncio
async def test_a_failed_cache_read_falls_through_to_the_claim(env):
    env.cache_read_error = RuntimeError("supabase down")
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("claim") == 1


@pytest.mark.asyncio
async def test_a_failed_cache_write_still_answers_ready_from_memory(env, monkeypatch, caplog):
    async def broken(row):
        raise RuntimeError("write refused")

    monkeypatch.setattr(svc, "_write_cache_row", broken)
    r = await _generate()
    assert r.status == sch.STATUS_READY and len(svc._MEMORY) == 1
    assert "cache write failed" in caplog.text


@pytest.mark.asyncio
async def test_a_digest_with_an_unread_section_is_kept_one_hour_only(env):
    env.events = RuntimeError("calendar down")
    r = await _generate()
    ev = next(s for s in r.digest.sections if s.key == "events")
    assert ev.status == sch.SECTION_UNAVAILABLE and ev.text == ""
    row = env.calls["write_cache"][0][0]
    life = datetime.fromisoformat(row["expires_at"]) - datetime.fromisoformat(row["computed_at"])
    assert life.total_seconds() == svc.PARTIAL_CACHE_SECONDS


# ── 2026-12-10 review (#4): a fund read still running or FAILED is never kept for the week ─


def _with_fund(env, reason, *, status=None):
    """The env's book plus VOO (10 %), whose look-through read ended with `reason` (None =
    split). NVDA stays the largest holding, so the env's honest answer still passes."""
    from app.schemas.tracking import LookThroughFundResponse, LookThroughResponse
    from app.services import portfolio_lookthrough as lt

    env.rows = [dict(r) for r in _ROWS] + [{"ticker": "VOO", "shares": 2, "market_value": None}]
    ins = _insights()
    ins.holdings = [
        SimpleNamespace(ticker="NVDA", status="scored", weight=45.0, sector="Technology",
                        size="Mega Cap"),
        SimpleNamespace(ticker="AAPL", status="scored", weight=30.0, sector="Technology",
                        size="Mega Cap"),
        SimpleNamespace(ticker="BTCUSD", status="scored", weight=15.0, sector=None, size=None),
        SimpleNamespace(ticker="VOO", status="scored", weight=10.0, sector=None, size=None),
    ]
    ins.holdings_count = 4
    ins.concentration.largest_pct = 45.0
    fund = LookThroughFundResponse(
        symbol="VOO", weight=10.0,
        sectors_status="split" if reason is None else "whole",
        holdings_status="looked_through" if reason is None else "whole",
        bucket=None if reason is None else "Funds", reason=reason,
    )
    if status is None:
        status = lt.STATUS_PARTIAL if reason in lt.UNREAD_REASONS else lt.STATUS_COMPLETE
    ins.look_through = LookThroughResponse(status=status, funds=[fund])
    env.insights = ins


def _row_life(env) -> float:
    """The life of the LATEST cache row written."""
    row = env.calls["write_cache"][-1][0]
    return (datetime.fromisoformat(row["expires_at"])
            - datetime.fromisoformat(row["computed_at"])).total_seconds()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["pending", "unavailable"])
async def test_a_digest_built_on_a_pending_or_failed_fund_read_is_kept_one_hour_only(env, reason,
                                                                                    caplog):
    _with_fund(env, reason)
    with caplog.at_level("INFO", logger=svc.logger.name):
        r = await _generate()
    assert r.status == sch.STATUS_READY
    # every section read fine: the fund read alone shortens the row's life
    assert all(s.status != sch.SECTION_UNAVAILABLE for s in r.digest.sections)
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS
    assert "fund read(s) pending or failed" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", [None, "no_breakdown", "non_equity", "shown_whole",
                                    "not_checked"])
async def test_a_lasting_fund_reason_or_the_fund_cap_keeps_the_row_for_the_week(env, reason):
    _with_fund(env, reason)
    r = await _generate()
    assert r.status == sch.STATUS_READY
    assert _row_life(env) == svc.CACHE_ROW_DAYS * 86400


@pytest.mark.asyncio
async def test_a_short_lived_fund_row_is_re_read_on_the_next_tap_after_it_expires(env, monkeypatch):
    """The point of the short life: once the fund build lands, the next tap writes the split."""
    _with_fund(env, "pending")
    await _generate()
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS
    svc._MEMORY.clear()
    env.cache_rows = []                       # the row expired (the real read filters it out)
    _with_fund(env, None)                     # the fund's composition is now read and split
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2
    assert env.n("write_cache") == 2
    assert _row_life(env) == svc.CACHE_ROW_DAYS * 86400


@pytest.mark.asyncio
async def test_a_lookthrough_outage_is_logged_as_market_data_unavailable(env, caplog):
    """`PortfolioLookThroughUnavailableError` subclasses the pricing error: isinstance, not the
    class name, so it gets the short warning, not a stack trace (package A's contract)."""
    from app.services.portfolio_insights_service import PortfolioLookThroughUnavailableError

    env.insights = PortfolioLookThroughUnavailableError(_PID, {"VOO": "pending"})
    with caplog.at_level("WARNING", logger=svc.logger.name):
        r = await _generate()
    assert r.status == sch.STATUS_UNAVAILABLE
    assert "market data unavailable (PortfolioLookThroughUnavailableError)" in caplog.text
    assert "insights failed" not in caplog.text
    assert env.n("model") == 0
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_VOID)]


# ── 2026-12-10 review (#7): every cached body is served with TODAY's disclaimer ─────────

_OLD_LINE = "An older disclaimer line that counsel has since replaced."


def _age_the_disclaimer(env):
    for row in env.cache_rows:
        row["digest"] = dict(row["digest"], disclaimer=_OLD_LINE)


@pytest.mark.asyncio
async def test_get_ready_from_a_stored_row_carries_the_current_disclaimer(env):
    await _generate()
    svc._MEMORY.clear()
    _age_the_disclaimer(env)
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_READY and r.digest.disclaimer == PORTFOLIO_DIGEST_DISCLAIMER
    # and the memory tier it refilled answers the same
    r2 = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r2.digest.disclaimer == PORTFOLIO_DIGEST_DISCLAIMER


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", ["holdings", "week", "format"])
async def test_get_outdated_carries_the_current_disclaimer(env, monkeypatch, stale):
    await _generate()
    svc._MEMORY.clear()
    _age_the_disclaimer(env)
    if stale == "holdings":
        env.rows[0]["shares"] = 11
    elif stale == "week":
        monkeypatch.setattr(svc, "_now", lambda: datetime(2026, 12, 19, 9, 0, tzinfo=ET))
    else:
        env.cache_rows[0]["digest_version"] = "p0"
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_OUTDATED
    assert r.digest.disclaimer == PORTFOLIO_DIGEST_DISCLAIMER


@pytest.mark.asyncio
async def test_post_cache_hit_carries_the_current_disclaimer(env):
    await _generate()
    svc._MEMORY.clear()
    _age_the_disclaimer(env)
    r = await svc.PortfolioDigestService().generate_digest(_USER, _PID)
    assert r.status == sch.STATUS_READY and r.digest.disclaimer == PORTFOLIO_DIGEST_DISCLAIMER
    assert env.n("model") == 1                       # a cache hit: no second generation


@pytest.mark.asyncio
async def test_a_changed_disclaimer_reaches_every_read_back_path(env, monkeypatch):
    """The constant is read at serve time: a wording change reaches rows written before it,
    on the memory tier, a stored row (GET + POST) and an outdated row."""
    await _generate()
    new = "Educational only. A new line counsel approved."
    monkeypatch.setattr(svc, "PORTFOLIO_DIGEST_DISCLAIMER", new)
    assert (await svc.PortfolioDigestService().read_digest(_USER, _PID)).digest.disclaimer == new
    assert (await svc.PortfolioDigestService().generate_digest(_USER, _PID)).digest.disclaimer == new
    svc._MEMORY.clear()
    assert (await svc.PortfolioDigestService().read_digest(_USER, _PID)).digest.disclaimer == new
    svc._MEMORY.clear()
    assert (await svc.PortfolioDigestService().generate_digest(_USER, _PID)).digest.disclaimer == new
    svc._MEMORY.clear()
    env.rows[0]["shares"] = 11
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_OUTDATED and r.digest.disclaimer == new
    assert env.n("model") == 1


def test_the_disclaimer_restamp_keeps_everything_else_and_never_mutates_the_input():
    body = sch.DigestBodyResponse(headline="h", sections=[], holdings_count=2,
                                  generated_at="2026-12-12T15:00:00+00:00", disclaimer=_OLD_LINE)
    out = svc._with_current_disclaimer(body)
    assert out.disclaimer == PORTFOLIO_DIGEST_DISCLAIMER and body.disclaimer == _OLD_LINE
    assert out.model_dump(exclude={"disclaimer"}) == body.model_dump(exclude={"disclaimer"})
    same = body.model_copy(update={"disclaimer": PORTFOLIO_DIGEST_DISCLAIMER})
    assert svc._with_current_disclaimer(same) is same


# ── statuses before the model ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_fewer_than_two_entered_holdings_is_not_enough_data_and_claims_nothing(env):
    env.rows = [{"ticker": "NVDA", "shares": 1, "market_value": None},
                {"ticker": "AAPL", "shares": None, "market_value": None}]
    r = await _generate()
    assert r.status == sch.STATUS_NOT_ENOUGH_DATA and env.n("claim") == 0


@pytest.mark.asyncio
async def test_a_failed_holdings_read_is_unavailable_never_none(env):
    env.rows = RuntimeError("supabase down")
    r = await _generate()
    assert r.status == sch.STATUS_UNAVAILABLE and env.n("claim") == 0


@pytest.mark.asyncio
async def test_a_used_up_cap_is_capped_before_any_read(env):
    env.claim = {"allowed": False}
    r = await _generate()
    assert r.status == sch.STATUS_CAPPED
    assert r.week.flips_at == _WEEK.flips_at.isoformat()
    assert env.n("insights") == 0 and env.n("model") == 0 and env.n("finish") == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", [
    RuntimeError("connection refused"),
    {"allowed": True},                     # allowed without an attempt id
])
async def test_the_cap_fails_closed_when_the_ledger_cannot_answer(env, claim):
    env.claim = claim
    r = await _generate()
    assert r.status == sch.STATUS_UNAVAILABLE
    assert env.n("insights") == 0 and env.n("model") == 0


@pytest.mark.asyncio
async def test_too_few_priced_holdings_is_not_enough_data_and_voids_the_attempt(env):
    env.insights = None
    r = await _generate()
    assert r.status == sch.STATUS_NOT_ENOUGH_DATA
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_VOID)] and env.n("model") == 0


@pytest.mark.asyncio
async def test_a_price_outage_is_unavailable_and_voids_the_attempt(env):
    from app.services.portfolio_insights_service import PortfolioPricingUnavailableError

    env.insights = PortfolioPricingUnavailableError(_PID, ["NVDA"])
    r = await _generate()
    assert r.status == sch.STATUS_UNAVAILABLE
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_VOID)] and env.n("model") == 0


@pytest.mark.asyncio
async def test_holdings_changed_during_generation_are_not_described(env):
    env.rows_after = _ROWS + [{"ticker": "MSFT", "shares": 3, "market_value": None}]
    r = await _generate()
    assert r.status == sch.STATUS_UNAVAILABLE and "changed" in r.message
    assert env.n("model") == 0 and env.n("write_cache") == 0
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_VOID)]


# ── the model step ───────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_one_re_ask_carries_the_repair_hint_then_ready(env):
    bad = dict(_GOOD, movers="NVDA fell 5% this week.")
    env.answers = [bad, _GOOD]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2
    second_prompt = env.calls["model"][1][0]
    assert "Write no digits" in second_prompt
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_READY)]


@pytest.mark.asyncio
async def test_two_refused_answers_are_degraded_not_cached_and_counted(env):
    bad = dict(_GOOD, headline="You should buy more NVDA.")
    env.answers = [bad, bad]
    r = await _generate()
    assert r.status == sch.STATUS_DEGRADED and r.digest is None
    assert env.n("model") == 2 and env.n("write_cache") == 0 and not svc._MEMORY
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_DEGRADED)]


@pytest.mark.asyncio
async def test_a_model_failure_is_degraded_without_a_re_ask(env):
    env.answers = [RuntimeError("503 from upstream")]
    r = await _generate()
    assert r.status == sch.STATUS_DEGRADED and env.n("model") == 1
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_DEGRADED)]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["not json", "[]", json.dumps({"headline": 3})])
async def test_an_unusable_answer_shape_is_re_asked_then_degraded(env, answer):
    env.answers = [answer, answer]
    r = await _generate()
    assert r.status == sch.STATUS_DEGRADED and env.n("model") == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("field,text,code", [
    ("movers", "TSLA rose over the week.", "not_held"),
    ("concentration", "Your portfolio leans on Technology.", "second_person"),
    ("movers", "NVDA fell after weak guidance.", "move_cause"),
    ("headline", "Both NVDA and AAPL lead the portfolio.", "number_word"),
    ("quality", "The holdings look healthy and safe.", "verdict"),
])
async def test_the_validator_refuses_what_the_digest_may_not_say(env, field, text, code):
    facts = f.build_facts(_insights(), week=_WEEK, today=_NOW.date(),
                          entered_tickers=[r["ticker"] for r in _ROWS],
                          moves=[f.WeeklyMove("NVDA", -5.0, f.SOURCE_FMP)], events=env.events,
                          quality=env.quality)
    _, problems = svc.validate_answer(dict(_GOOD, **{field: text}), facts)
    codes = {p.code for p in problems}
    assert codes, f"{text!r} passed"
    if code in {"not_held", "second_person", "move_cause", "number_word"}:
        assert code in codes, codes


def test_a_clean_answer_passes_with_facts_spans():
    facts = f.build_facts(_insights(), week=_WEEK, today=_NOW.date(),
                          entered_tickers=[r["ticker"] for r in _ROWS],
                          moves=[f.WeeklyMove("NVDA", -5.0, f.SOURCE_FMP),
                                 f.WeeklyMove("BTCUSD", 10.0, f.SOURCE_COINGECKO)],
                          events=[f.EarningsEvent("AAPL", date(2026, 12, 17), f.TIMING_AFTER_CLOSE)],
                          quality=_Env().quality)
    cleaned, problems = svc.validate_answer(_GOOD, facts)
    assert problems == [], [(p.code, p.rule, p.field) for p in problems]


def test_too_long_and_empty_headline_are_refused():
    facts = f.build_facts(_insights(), week=_WEEK, today=_NOW.date(), entered_tickers=["NVDA"],
                          moves=[], events=[], quality=None)
    _, problems = svc.validate_answer(dict(_GOOD, headline=""), facts)
    assert any(p.rule == "empty_headline" for p in problems)
    long = " ".join(["word"] * (svc.WORD_CAPS["concentration"] + 1))
    _, problems = svc.validate_answer(dict(_GOOD, concentration=long), facts)
    assert any(p.code == "too_long" and p.field == "concentration" for p in problems)


@pytest.mark.asyncio
async def test_text_for_a_section_without_data_is_dropped_whatever_it_says(env):
    env.events = []          # read fine, nothing listed → no text allowed
    env.answers = [dict(_GOOD, events="You should buy 100 shares before the report.")]
    r = await _generate()
    assert r.status == sch.STATUS_READY
    ev = next(s for s in r.digest.sections if s.key == "events")
    assert ev.status == sch.SECTION_EMPTY and ev.text == ""


# ── in-flight, deadline, shutdown ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_concurrent_taps_share_one_generation(env):
    env.model_delay = 0.2
    a, b = await asyncio.gather(
        svc.PortfolioDigestService().generate_digest(_USER, _PID),
        svc.PortfolioDigestService().generate_digest(_USER, _PID),
    )
    await _drain()
    assert a.status == b.status == sch.STATUS_READY
    assert env.n("claim") == 1 and env.n("model") == 1
    assert not svc._INFLIGHT and not svc._GENERATIONS


@pytest.mark.asyncio
async def test_get_while_generating_says_generating_and_never_generates(env):
    env.model_delay = 0.3
    gen = asyncio.ensure_future(svc.PortfolioDigestService().generate_digest(_USER, _PID))
    await asyncio.sleep(0.1)
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_GENERATING
    assert (await gen).status == sch.STATUS_READY
    await _drain()


@pytest.mark.asyncio
async def test_the_overall_deadline_bounds_a_slow_model(env, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_DEADLINE_SECONDS", 1.0)
    monkeypatch.setattr(svc, "LLM_MIN_SECONDS", 0.05)
    monkeypatch.setattr(svc, "FACTS_BUDGET_SECONDS", 0.3)
    env.model_delay = 30.0
    started = time.monotonic()
    r = await _generate()
    assert time.monotonic() - started < 1.0 + svc.JOIN_GRACE_SECONDS + 0.5
    assert r.status in (sch.STATUS_DEGRADED, sch.STATUS_GENERATING)
    assert env.calls["finish"][0][2] == svc.OUTCOME_DEGRADED


@pytest.mark.asyncio
async def test_a_caller_out_of_time_answers_generating_and_leaves_the_task_running():
    svc._reset_for_tests()
    blocker = asyncio.Event()

    async def slow():
        await blocker.wait()
        return svc.status_response(sch.STATUS_READY, _PID)

    task = svc._spawn_generation(("u", "p", "w", "h"), slow())
    r = await svc._await_generation(task, _PID, _WEEK, time.monotonic() - svc.JOIN_GRACE_SECONDS)
    assert r.status == sch.STATUS_GENERATING and not task.cancelled()
    blocker.set()
    await task
    svc._reset_for_tests()


@pytest.mark.asyncio
async def test_shutdown_cancels_running_generations(env):
    env.model_delay = 30.0
    gen = asyncio.ensure_future(svc.PortfolioDigestService().generate_digest(_USER, _PID))
    await asyncio.sleep(0.1)
    assert svc._GENERATIONS
    await svc.shutdown_digest_generations(timeout=2.0)
    r = await gen
    assert r.status == sch.STATUS_UNAVAILABLE
    assert not svc._INFLIGHT
    assert all(t.done() for t in svc._GENERATIONS)
    # The cut-off attempt's ledger write still landed: the model call had started → degraded.
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_DEGRADED)]


@pytest.mark.asyncio
async def test_shutdown_before_the_model_records_void(env, monkeypatch):
    gate = asyncio.Event()

    async def slow_insights(uid, pid):
        await gate.wait()

    monkeypatch.setattr(svc, "_compute_insights", slow_insights)
    gen = asyncio.ensure_future(svc.PortfolioDigestService().generate_digest(_USER, _PID))
    await asyncio.sleep(0.1)
    await svc.shutdown_digest_generations(timeout=2.0)
    await gen
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_VOID)] and env.n("model") == 0


def test_the_server_deadline_fits_inside_the_app_timeout():
    """The app must not give up before the server answers (`generating` at worst)."""
    from app.config import Settings

    worst = float(settings.PORTFOLIO_DIGEST_DEADLINE_SECONDS)
    meta = Settings.model_fields["PORTFOLIO_DIGEST_DEADLINE_SECONDS"].metadata
    ceiling = next(float(m.le) for m in meta if getattr(m, "le", None) is not None)
    for deadline in (worst, ceiling):
        assert deadline + svc.JOIN_GRACE_SECONDS + svc.NETWORK_MARGIN_SECONDS <= svc.IOS_GENERATE_TIMEOUT_SECONDS
    assert svc.FACTS_BUDGET_SECONDS + 2 * svc.LLM_MIN_SECONDS < worst


def test_the_ios_generate_arm_matches_once_it_exists():
    """The iOS generate case (`generatePortfolioDigest`, added in the iOS phase 2026-12-10):
    its timeout arm must be at least IOS_GENERATE_TIMEOUT_SECONDS. Un-skipped: a renamed or
    removed case now fails here instead of skipping."""
    src = (_BACKEND.parent / "frontend/ios/ios/Core/Services/APIEndpoint.swift").read_text()
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"//[^\n]*", "", src)
    assert "case generatePortfolioDigest(" in src, (
        "APIEndpoint has no generatePortfolioDigest case: the digest's POST has no route on iOS"
    )
    m = re.search(r"\.generatePortfolioDigest[^:]*:\s*return (\d+)\b", src)
    assert m, "generatePortfolioDigest has no timeout arm: the app cuts it at the 30 s default"
    assert int(m.group(1)) >= svc.IOS_GENERATE_TIMEOUT_SECONDS


# ── GET ──────────────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_with_nothing_stored_is_none_and_never_generates(env):
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_NONE
    for leg in ("insights", "model", "claim", "fmp", "cg", "events", "quality"):
        assert env.n(leg) == 0, leg


@pytest.mark.asyncio
async def test_get_reads_back_a_generated_digest(env):
    await _generate()
    svc._MEMORY.clear()
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_READY and r.digest.headline == _GOOD["headline"]


@pytest.mark.asyncio
async def test_get_after_an_edit_is_outdated_holdings_changed(env):
    await _generate()
    svc._MEMORY.clear()
    env.rows[0]["shares"] = 11
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_OUTDATED and r.stale_reason == sch.STALE_HOLDINGS_CHANGED
    assert r.digest is not None


@pytest.mark.asyncio
async def test_get_in_a_new_week_is_outdated_new_week_with_that_weeks_dates(env, monkeypatch):
    await _generate()
    svc._MEMORY.clear()
    monkeypatch.setattr(svc, "_now", lambda: datetime(2026, 12, 19, 9, 0, tzinfo=ET))
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_OUTDATED and r.stale_reason == sch.STALE_NEW_WEEK
    assert r.week.label == _WEEK.label and r.week.end_date == "2026-12-11"
    assert r.week.flips_at == _WEEK.flips_at.isoformat()


@pytest.mark.asyncio
async def test_get_with_an_old_format_is_outdated_format_changed(env):
    await _generate()
    svc._MEMORY.clear()
    env.cache_rows[0]["digest_version"] = "p0"
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_OUTDATED and r.stale_reason == sch.STALE_FORMAT_CHANGED


@pytest.mark.asyncio
async def test_get_skips_an_unreadable_stored_row(env):
    env.cache_rows = [{"week_label": _WEEK.label, "holdings_hash": "x", "digest_version": "v",
                       "digest": {"nonsense": True}}]
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_NONE


@pytest.mark.asyncio
async def test_get_with_a_failed_cache_read_is_unavailable_never_none(env):
    env.cache_read_error = RuntimeError("supabase down")
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_UNAVAILABLE


@pytest.mark.asyncio
async def test_get_with_a_failed_holdings_read_is_unavailable(env):
    env.rows = RuntimeError("supabase down")
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_UNAVAILABLE


@pytest.mark.asyncio
async def test_get_with_one_holding_is_not_enough_data(env):
    env.rows = [{"ticker": "NVDA", "shares": 1, "market_value": None}]
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_NOT_ENOUGH_DATA


# ── weekly moves: the memo ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_weekly_figure_is_memoised_on_its_anchors(env):
    await svc._weekly_moves(["NVDA"], _WEEK, _NOW, _NOW.date(), time.monotonic() + 5)
    await svc._weekly_moves(["NVDA"], _WEEK, _NOW, _NOW.date(), time.monotonic() + 5)
    assert env.n("fmp") == 1
    other = f.covered_week(datetime(2026, 12, 19, 9, tzinfo=ET))
    await svc._weekly_moves(["NVDA"], other, _NOW, _NOW.date(), time.monotonic() + 5)
    assert env.n("fmp") == 2   # new anchors → a new read


@pytest.mark.asyncio
async def test_a_failed_read_is_never_memoised(env):
    env.fmp["NVDA"] = RuntimeError("502")
    (m,) = await svc._weekly_moves(["NVDA"], _WEEK, _NOW, _NOW.date(), time.monotonic() + 5)
    assert m.reason == f.REASON_READ_FAILED
    env.fmp["NVDA"] = [{"date": "2026-12-04", "close": 100.0}, {"date": "2026-12-11", "close": 95.0}]
    (m,) = await svc._weekly_moves(["NVDA"], _WEEK, _NOW, _NOW.date(), time.monotonic() + 5)
    assert m.change_pct == pytest.approx(-5.0) and env.n("fmp") == 2


@pytest.mark.asyncio
async def test_a_missing_bar_is_memoised_briefly_only(env, monkeypatch):
    env.fmp["NVDA"] = [{"date": "2026-12-04", "close": 100.0}]     # Friday's bar not out yet
    (m,) = await svc._weekly_moves(["NVDA"], _WEEK, _NOW, _NOW.date(), time.monotonic() + 5)
    assert m.reason == f.REASON_NO_BARS
    key = ("NVDA", f.ROUTE_FMP, date(2026, 12, 4), date(2026, 12, 11))
    expires, value = svc._MOVE_MEMO[key]
    assert value is None and expires - time.monotonic() <= svc.MOVE_MEMO_MISS_TTL_SECONDS + 1


@pytest.mark.asyncio
async def test_unlicensed_and_unchecked_holdings_are_never_read(env):
    order = ["GCUSD"] + [f"T{i:02d}" for i in range(f.MOVES_MAX_SYMBOLS + 2)]
    moves = await svc._weekly_moves(order, _WEEK, _NOW, _NOW.date(), time.monotonic() + 5)
    by = {m.ticker: m for m in moves}
    assert by["GCUSD"].reason == f.REASON_UNLICENSED
    assert sum(1 for m in moves if m.reason == f.REASON_NOT_CHECKED) == len(order) - f.MOVES_MAX_SYMBOLS
    assert "GCUSD" not in {c[0] for c in env.calls.get("fmp", [])}
    assert env.n("fmp") == f.MOVES_MAX_SYMBOLS - 1


def test_the_memo_is_bounded(monkeypatch):
    svc._reset_for_tests()
    monkeypatch.setattr(svc, "MOVE_MEMO_MAX", 3)
    for i in range(10):
        svc._memo_put((f"T{i}", "fmp", date(2026, 1, 1), date(2026, 1, 2)), 1.0, 100.0 + i)
    assert len(svc._MOVE_MEMO) <= 3
    svc._reset_for_tests()


# ── the model call itself + source guards ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_model_call_uses_the_digest_model_no_cache_and_its_own_tag(monkeypatch):
    seen = {}

    class _Client:
        async def generate_json(self, prompt, **kw):
            seen.update(kw, prompt=prompt)
            return {"text": "{}"}

    import app.integrations.gemini as gem

    monkeypatch.setattr(gem, "get_gemini_client", lambda: _Client())
    await svc._call_model("P")
    assert seen["model_name"] == settings.PORTFOLIO_DIGEST_MODEL
    assert seen["cache"] is False and seen["usage_tag"] == "portfolio_digest"
    assert seen["system_instruction"].startswith(IDENTITY_RULE)
    assert seen["system_instruction"].endswith(ADVICE_BOUNDARY)
    assert seen["response_schema"]["required"] == list(f.ANSWER_FIELDS)


@pytest.mark.asyncio
async def test_every_kwarg_binds_to_the_real_generate_json(monkeypatch):
    """The fake above accepts anything; this binds the same call to the real signature."""
    import inspect as _inspect

    import app.integrations.gemini as gem

    sig = _inspect.signature(gem.GeminiClient.generate_json)
    bound = {}

    class _Binder:
        async def generate_json(self, prompt, **kw):
            sig.bind(None, prompt, **kw)          # raises TypeError on a drifted keyword
            bound.update(kw)
            return {"text": "{}"}

    monkeypatch.setattr(gem, "get_gemini_client", lambda: _Binder())
    await svc._call_model("P")
    assert bound["cache"] is False


def test_the_task_text_names_no_model_or_maker():
    low = svc._DIGEST_TASK.lower()
    for word in ("gemini", "google", "openai", "language model", "anthropic"):
        assert word not in low


def _code(path: Path) -> str:
    src = path.read_text()
    src = re.sub(r'"""[\s\S]*?"""', "", src)
    return re.sub(r"#[^\n]*", "", src)


@pytest.mark.parametrize("module", ["portfolio_digest_service.py", "portfolio_digest_facts.py"])
def test_the_digest_never_calls_an_unlicensed_quote_endpoint(module):
    code = _code(_BACKEND / "app/services" / module)
    for banned in ("get_stock_price_quote", "get_batch_quotes", "get_stock_price_change",
                   "stock-price-change", "batch-quote", '"quote"', "price_service",
                   "brave_search", "chat_web_search"):
        assert banned not in code, f"{module} references {banned}"
    # And the guard is not vacuous: the licensed EOD read is there.
    if module == "portfolio_digest_service.py":
        assert "get_historical_prices(" in code


def test_the_source_guard_strips_prose_but_still_sees_code(tmp_path):
    """Mutation check for the guard above: prose is stripped, a real call is still seen."""
    prose = tmp_path / "prose.py"
    prose.write_text('"""get_stock_price_quote"""\n# batch-quote\nx = 1\n')
    assert "get_stock_price_quote" not in _code(prose) and "batch-quote" not in _code(prose)
    code = tmp_path / "code.py"
    code.write_text("async def f(fmp):\n    return await fmp.get_stock_price_quote('A')\n")
    assert "get_stock_price_quote" in _code(code)


# ── review 2026-12-10: claim checks, failed reads never kept for the week, timestamps ──────


@pytest.mark.asyncio
async def test_a_swapped_direction_is_re_asked_with_the_claim_hint_then_ready(env):
    from app.services.portfolio_digest_claims import CLAIM_REPAIR_HINTS, CLAIM_DIRECTION

    bad = dict(_GOOD, movers="BTCUSD fell over the week while NVDA rose.")
    env.answers = [bad, _GOOD]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2
    movers = next(s for s in r.digest.sections if s.key == "movers")
    assert movers.text == _GOOD["movers"]
    assert CLAIM_REPAIR_HINTS[CLAIM_DIRECTION] in env.calls["model"][1][0]


@pytest.mark.asyncio
@pytest.mark.parametrize("field,text", [
    ("movers", "BTCUSD fell over the week while NVDA rose."),
    ("headline", "Every holding in this portfolio fell this week."),
    ("quality", "Caydex rates the largest holdings Solid or High for Growth."),
    ("events", "AAPL reports on Monday, before the open."),
    ("concentration", "AAPL is the largest holding in this portfolio."),
])
async def test_a_false_claim_twice_is_degraded_never_shipped(env, field, text):
    bad = dict(_GOOD, **{field: text})
    env.answers = [bad, bad]
    r = await _generate()
    assert r.status == sch.STATUS_DEGRADED and r.digest is None
    assert env.n("write_cache") == 0 and not svc._MEMORY


@pytest.mark.asyncio
async def test_one_failed_close_among_good_ones_is_not_known_and_kept_one_hour_only(env):
    env.fmp["AAPL"] = RuntimeError("FMP 503")
    r = await _generate()
    assert r.status == sch.STATUS_READY
    movers = next(s for s in r.digest.sections if s.key == "movers")
    assert movers.status == sch.SECTION_OK                     # NVDA and BTCUSD still read
    assert "Not known (could not be read just now): AAPL." in movers.note
    assert "No weekly figure" not in movers.note
    row = env.calls["write_cache"][0][0]
    life = datetime.fromisoformat(row["expires_at"]) - datetime.fromisoformat(row["computed_at"])
    assert life.total_seconds() == svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_after_the_outage_the_next_tap_re_reads_instead_of_serving_the_gap(env, monkeypatch):
    clock = {"now": _NOW}
    monkeypatch.setattr(svc, "_now", lambda: clock["now"])

    async def read_cache(uid, pid):            # the real read filters on expires_at
        env.hit("read_cache", uid, pid)
        return [r for r in env.cache_rows
                if datetime.fromisoformat(r["expires_at"]) > clock["now"]]

    monkeypatch.setattr(svc, "_read_cache_rows", read_cache)
    env.fmp["AAPL"] = RuntimeError("FMP 503")
    await _generate()
    env.fmp["AAPL"] = [{"date": "2026-12-04", "close": 200.0}, {"date": "2026-12-11", "close": 202.0}]
    clock["now"] = _NOW + (datetime.fromisoformat("2026-01-01T02:00:00")
                           - datetime.fromisoformat("2026-01-01T00:00:00"))   # two hours later
    svc._MEMORY.clear()
    r = await _generate()
    assert env.n("claim") == 2 and env.n("model") == 2
    movers = next(s for s in r.digest.sections if s.key == "movers")
    assert "Not known" not in movers.note
    assert ("AAPL", "+1.0%") in [(x.label, x.value) for x in movers.rows]


@pytest.mark.asyncio
async def test_a_failed_rating_peek_is_not_known_never_not_rated_and_kept_briefly(env, monkeypatch):
    from app.services import portfolio_insights_service as pis

    async def rated(t):
        return SimpleNamespace(rating=5)

    async def missed(t):
        return None                      # a cache miss: "Not rated" (not computed yet)

    async def boom(t):
        raise RuntimeError("supabase read failed")

    monkeypatch.setattr(pis.PortfolioInsightsService, "_quality_peekers",
                        staticmethod(lambda: {"health": rated, "growth": boom,
                                              "profitability": missed}))
    monkeypatch.setattr(svc, "_quality_mix", _REAL_QUALITY_MIX)
    env.answers = [dict(_GOOD, quality="Financial Health ratings include Solid or High.")]
    r = await _generate()
    assert r.status == sch.STATUS_READY, r.status
    q = next(s for s in r.digest.sections if s.key == "quality")
    rows = {x.label: x.value for x in q.rows}
    assert rows["Growth"] == "3 Not known"
    assert rows["Profitability"] == "3 Not rated"
    assert "Not known: a rating that could not be read just now." in q.note
    row = env.calls["write_cache"][0][0]
    life = datetime.fromisoformat(row["expires_at"]) - datetime.fromisoformat(row["computed_at"])
    assert life.total_seconds() == svc.PARTIAL_CACHE_SECONDS


_REAL_QUALITY_MIX = svc._quality_mix


@pytest.mark.asyncio
async def test_generated_at_has_whole_seconds_for_the_ios_iso8601_decoder(env, monkeypatch):
    monkeypatch.setattr(svc, "_now", lambda: datetime(2026, 12, 12, 15, 0, 7, 123456, tzinfo=ET))
    r = await _generate()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", r.digest.generated_at), \
        r.digest.generated_at
    assert r.digest.generated_at == "2026-12-12T20:00:07+00:00"


def test_a_stored_digest_that_is_not_json_is_skipped_loudly(caplog):
    assert svc._body_of({"digest": "{not json", "week_label": "2026-W50"}) is None
    assert "not JSON" in caplog.text


def test_an_unreadable_week_label_is_logged(caplog):
    assert svc._week_of_label("garbage", _WEEK) is None
    assert "unreadable week label" in caplog.text


def test_the_repair_text_carries_advice_and_claim_hints():
    from app.services.portfolio_ai_compliance import DIGITS, PortfolioAdviceViolation
    from app.services.portfolio_digest_claims import CLAIM_RANK, CLAIM_REPAIR_HINTS

    text = svc.repair_text([PortfolioAdviceViolation(DIGITS, "digit", (0, 1), "5"),
                            PortfolioAdviceViolation(CLAIM_RANK, "not_first", (0, 1), "x")])
    assert "Write no digits" in text and CLAIM_REPAIR_HINTS[CLAIM_RANK] in text
    assert svc.repair_text([]) == "- Return every field as text."


def test_the_task_text_asks_for_no_unchecked_claims():
    task = svc._DIGEST_TASK.lower()
    assert "moved the most" not in task and "in which direction" not in task
    for rule in ("counting or amount words", "lists it first", "how any single holding is rated",
                 "today, tomorrow, next week"):
        assert rule in task, rule
