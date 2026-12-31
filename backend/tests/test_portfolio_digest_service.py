"""Weekly AI portfolio digest — the service (`portfolio_digest_service`).

Hermetic: every leg (the holdings read, the insights computation, the weekly closes, the
Snapshot ratings read, the Updates cards, the news, the earlier summary, the model, the attempts
ledger, the cache table) is a stub on the module's own seams.

Owner 2026-12-12 ("only keep those two"): two sections — this week's moves with WHY each moved
(the Updates move card, else a headline from that week the model picks by id, else "No news
found"), and the five Snapshot points against the last summary with an AI Insight made of
code-written sentences the model picks by id. Covers every status, the two cache tiers, the
in-flight leader, the weekly caps (incl. fail closed), the model's picks (ids only, one re-ask,
then code's choice), the overall deadline, the memo of weekly moves, shutdown, and source guards
(no quote endpoints; the model never serialised). The sentences themselves:
`test_portfolio_digest_sentences.py`; the rows and comparisons: `test_portfolio_digest_facts.py`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import settings
from app.schemas import portfolio_digest as sch
from app.services import portfolio_digest_facts as f
from app.services import portfolio_digest_sentences as sent
from app.services import portfolio_digest_service as svc
from app.services import portfolio_digest_writing as w
from app.services.agents.persona_config import ADVICE_BOUNDARY, IDENTITY_RULE
from app.services.agents.portfolio_boundary import PORTFOLIO_DIGEST_DISCLAIMER
from app.utils.market_hours import ET

_BACKEND = Path(__file__).resolve().parents[1]
_USER = "11111111-2222-4333-8444-555555555555"
_PID = "a1a1a1a1-0000-4000-8000-000000000001"
_NOW = datetime(2026, 12, 12, 10, 0, tzinfo=ET)      # Saturday: covers Dec 7-11
_WEEK = f.covered_week(_NOW)
_LAST_WEEK = "2026-W49"

_ROWS = [
    {"ticker": "NVDA", "shares": 10, "market_value": None},
    {"ticker": "AAPL", "shares": None, "market_value": 25000.0},
    {"ticker": "BTCUSD", "shares": 0.5, "market_value": None},
]
_HELD = ["NVDA", "AAPL", "BTCUSD"]
_WEIGHTS = {"NVDA": 50.0, "AAPL": 35.0, "BTCUSD": 15.0}

# The env's Snapshot ratings now and at the last summary (BTCUSD is a coin: no rating). Only
# Profitability moved: NVDA 3 → 4, so the point went Moderate (3.41) → Solid (4.0).
_RATINGS_NOW = {"profitability": {"NVDA": 4, "AAPL": 4}, "growth": {"NVDA": 3, "AAPL": 3},
                "price": {"NVDA": 2, "AAPL": 2}, "health": {"NVDA": 4, "AAPL": 5},
                "ownership": {"NVDA": 3, "AAPL": 3}}
_RATINGS_THEN = dict(_RATINGS_NOW, profitability={"NVDA": 3, "AAPL": 4})

# The env's AI Insight sentences, as code writes them (`portfolio_digest_sentences`).
_SENTENCES = {
    "S1": "The Profitability rating moved up from Moderate to Solid.",
    "S2": "The Growth, Price, Financial Health and Insiders & Ownership ratings stayed at the same level.",
    "S3": "NVDA's Profitability rating moved from Moderate to Solid.",
    "S4": sent.MEANINGS[("profitability", "up")],
}
# The env's movers: BTCUSD +10.0% (news A1, A2), NVDA -5.0% (its Updates move card, source
# "U1"), AAPL +1.0% (no news that week). BTCUSD's and NVDA's reasons are the model's to WRITE
# (2026-12-13, "Cay AI writes it"): BTCUSD's articles are offered newest first, A1 "Crypto
# market wrap" (Thu), A2 the ETF-inflows one (Tue).
_CARD_TEXT = "Nvidia slid after a supplier warning"
_BTC_REASON = "Rose as ETF inflows jumped."
_NVDA_REASON = "Fell after a supplier warning."
_SUMMARY = "Bitcoin rose as ETF inflows jumped, while NVDA fell after a supplier warning."
_GOOD = {
    "summary": _SUMMARY,
    "insight": ["S1", "S3"],
    "reasons": [
        {"mover": "M1", "source": "A2", "effect": "up", "reason": _BTC_REASON},
        {"mover": "M2", "source": "U1", "effect": "down", "reason": _NVDA_REASON},
    ],
}
# What the card shows for a pick: "The Profitability rating moved up from Moderate to Solid." is
# the Profitability row itself (owner 2026-12-18), so its reason takes its place — the company whose
# rating moved — and then what the move means (app check 2026-12-27: never the meaning alone).
_INSIGHT_TEXT = f"{_SENTENCES['S3']} {_SENTENCES['S4']}"


def _shown_text(ids):
    """The picked sentences as the card shows them: the move and its meaning both bring the
    company behind them."""
    out = []
    for i in ids:
        out += [x for x in (("S3", "S4") if i in ("S1", "S4") else (i,)) if x not in out]
    return " ".join(_SENTENCES[i] for i in out)


def _answer(**over):
    """`_GOOD` with parts replaced (reasons by mover id: {"M1": {...}} merges into that entry,
    None drops it)."""
    a = json.loads(json.dumps(_GOOD))
    reasons = over.pop("reasons_by", None)
    a.update(over)
    if reasons is not None:
        out = []
        for r in a["reasons"]:
            change = reasons.get(r["mover"], {})
            if change is not None:
                out.append({**r, **change})
        a["reasons"] = out
    return a


def _insights():
    return SimpleNamespace(
        score=38, zone="red", effective_holdings=2.6, message="Somewhat concentrated",
        sector_count=2, holdings_count=3, total_value=123456.78,
        holdings=[
            SimpleNamespace(ticker="NVDA", status="scored", weight=50.0, sector="Technology",
                            size="Mega Cap", company_name="NVIDIA Corporation"),
            SimpleNamespace(ticker="AAPL", status="scored", weight=35.0, sector="Technology",
                            size="Mega Cap", company_name="Apple Inc."),
            SimpleNamespace(ticker="BTCUSD", status="scored", weight=15.0, sector=None, size=None),
        ],
        concentration=SimpleNamespace(
            largest_ticker="NVDA", largest_pct=50.0, top3_pct=100.0, top5_pct=100.0,
            top_sector="Technology", top_sector_pct=85.0, top_sector_industries=[],
        ),
    )


def _radar(ratings, *, weights=None, pending=(), level_of=None):
    """A `PortfolioQualityResponse`-shaped answer: each axis's value-weighted mean over the
    rated holdings, its level half up (as `_radar_axes`), every holding listed."""
    weights = dict(weights or _WEIGHTS)
    axes = []
    for key, label in f.SNAPSHOT_AXES:
        rated = ratings.get(key, {})
        holdings = [{"ticker": t, "weight_pct": w, "rating": rated.get(t, 0),
                     "pending": (key, t) in pending}
                    for t, w in sorted(weights.items(), key=lambda kv: (-kv[1], kv[0]))]
        num = sum(w * rated[t] for t, w in weights.items() if rated.get(t))
        den = sum(w for t, w in weights.items() if rated.get(t))
        score = round(num / den, 2) if den else None
        level = 0 if score is None else int(score + 0.5)
        if level_of and key in level_of:
            level = level_of[key]
        axes.append({"key": key, "label": label, "score": score, "level": level,
                     "rated_value_pct": 85.0, "holdings": holdings,
                     "pending": sum(1 for k, _ in pending if k == key)})
    return {"axes": axes, "radar_rated_value_pct": 85.0, "considered_value_pct": 100.0}


def _baseline_row(ratings=None, week=_LAST_WEEK, **over):
    read = f.read_snapshot(_radar(ratings or _RATINGS_THEN), _HELD)
    row = {"week_label": week, "facts": {"snapshots": f.stored_snapshot(read)},
           "computed_at": "2026-12-05T15:00:00+00:00"}
    row.update(over)
    return json.loads(json.dumps(row))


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
        self.tried = False                # the job's "already tried this morning" ledger read
        self.cache_rows: list = []
        self.cache_read_error = None
        self.fmp = {
            "NVDA": [{"date": "2026-12-04", "close": 100.0}, {"date": "2026-12-11", "close": 95.0}],
            "AAPL": [{"date": "2026-12-04", "close": 200.0}, {"date": "2026-12-11", "close": 202.0}],
        }
        self.cg = {"BTCUSD": [{"date": "2026-12-04", "close": 90000.0},
                              {"date": "2026-12-11", "close": 99000.0}]}
        self.quality = _radar(_RATINGS_NOW)
        self.unread: set = set()          # (axis, ticker) builds that "failed"
        self.cards = {"NVDA": {"headline": _CARD_TEXT, "generated_at": "2026-12-09T18:00:00Z",
                               "move": {"kind": "company", "direction": "down"}}}
        self.news = {
            "BTCUSD": [
                {"headline": "Bitcoin climbs as ETF inflows jump", "source_name": "Reuters",
                 "published_at": "2026-12-08T15:00:00Z"},
                {"headline": "Crypto market wrap", "published_at": "2026-12-10T15:00:00Z"},
                {"headline": "Is Bitcoin a buy now?", "published_at": "2026-12-09T15:00:00Z"},
                {"headline": "Bitcoin last month", "published_at": "2026-11-20T15:00:00Z"},
            ],
            "AAPL": [],
        }
        self.baseline_rows: list = [_baseline_row()]
        # The grounding judge: None = every line supported; {id: bool} = those verdicts (the
        # rest supported); an Exception is raised; a str is returned as the answer's text.
        self.judge = None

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

    async def quality(uid, pid, unread):
        e.hit("quality", uid, pid)
        unread.update(e.unread)
        if isinstance(e.quality, Exception):
            raise e.quality
        return e.quality

    async def cards(scopes):
        e.hit("cards", tuple(scopes))
        if isinstance(e.cards, Exception):
            raise e.cards
        return {s: e.cards.get(s) for s in scopes}

    async def news(ticker, window):
        e.hit("news", ticker, window)
        v = e.news.get(ticker, [])
        if isinstance(v, Exception):
            raise v
        return None if v is None else list(v)

    async def baseline_rows(uid, pid, before):
        e.hit("baseline", uid, pid, before)
        if isinstance(e.baseline_rows, Exception):
            raise e.baseline_rows
        # The real query filters on the week and sorts newest first.
        rows = [r for r in e.baseline_rows if str(r.get("week_label")) < before]
        return sorted(rows, key=lambda r: (str(r.get("week_label")), str(r.get("computed_at"))),
                      reverse=True)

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

    async def tried(uid, pid, week, since):
        e.hit("tried", uid, pid, week, since)
        if isinstance(e.tried, Exception):
            raise e.tried
        return e.tried

    async def judge(prompt):
        e.hit("judge", prompt)
        j = e.judge
        if isinstance(j, Exception):
            raise j
        if isinstance(j, str):
            return {"text": j}
        ids = [ln["id"] for ln in _judge_data(prompt)["lines"]]
        return {"text": json.dumps({"verdicts": [
            {"id": i, "supported": (j or {}).get(i, True)} for i in ids]})}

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
    monkeypatch.setattr(svc, "_read_quality", quality)
    monkeypatch.setattr(svc, "_read_cards", cards)
    monkeypatch.setattr(svc, "_read_news", news)
    monkeypatch.setattr(svc, "_read_baseline_rows", baseline_rows)
    monkeypatch.setattr(svc, "_call_model", model)
    monkeypatch.setattr(svc, "_call_judge", judge)
    monkeypatch.setattr(svc, "_claim_attempt", claim)
    monkeypatch.setattr(svc, "_finish_attempt", finish)
    monkeypatch.setattr(svc, "_tried_since", tried)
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


def _fenced(prompt):
    """The JSON between the two fence lines (the first line names the fence too)."""
    fence = re.search(r"<<<PORTFOLIO DATA [0-9a-f]{16}>>>", prompt).group(0)
    parts = prompt.split(fence)
    assert len(parts) == 4, "the fence should appear exactly three times"
    return json.loads(parts[2])


def _judge_data(prompt):
    """The JSON between the judge prompt's two fence lines."""
    fence = re.search(r"<<<WRITTEN LINES [0-9a-f]{16}>>>", prompt).group(0)
    parts = prompt.split(fence)
    assert len(parts) == 4, "the fence should appear exactly three times"
    return json.loads(parts[2])


def _section(r, key):
    return next(s for s in r.digest.sections if s.key == key)


def _row_life(env) -> float:
    row = env.calls["write_cache"][-1][0]
    return (datetime.fromisoformat(row["expires_at"])
            - datetime.fromisoformat(row["computed_at"])).total_seconds()


# ── the happy path ───────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_generation_is_ready_with_the_two_sections_only(env):
    r = await _generate()
    assert r.status == sch.STATUS_READY
    assert r.week.label == _WEEK.label and r.week.start_date == "2026-12-07"
    d = r.digest
    assert d.headline == ""
    assert [s.key for s in d.sections] == ["movers", "snapshots"]
    assert d.disclaimer == PORTFOLIO_DIGEST_DISCLAIMER
    movers = _section(r, "movers")
    assert movers.title == "Top Movers"
    assert movers.text == _SUMMARY and movers.ai_label == "Insight"
    assert [(x.label, x.value, x.detail) for x in movers.rows] == [
        ("BTCUSD", "+10.0%", _BTC_REASON),
        ("NVDA", "-5.0%", _NVDA_REASON),
        ("AAPL", "+1.0%", f.NO_REASON_TEXT),
    ]
    assert "Reasons come from" not in (movers.note or "")
    snaps = _section(r, "snapshots")
    assert snaps.text == _INSIGHT_TEXT
    assert [(x.label, x.value, x.detail, x.trend) for x in snaps.rows] == [
        ("Profitability", "Moderate → Solid", "Up", "up"),
        ("Growth", "Moderate → Moderate", "No change", "same"),
        ("Price", "Soft → Soft", "No change", "same"),
        ("Financial Health", "Solid → Solid", "No change", "same"),
        ("Insiders & Ownership", "Moderate → Moderate", "No change", "same"),
    ]
    assert snaps.subtitle is None and snaps.note is None
    assert movers.subtitle is None
    assert env.n("model") == 1 and env.n("claim") == 1
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_READY)]
    (row,) = [c[0] for c in env.calls["write_cache"]]
    assert row["week_label"] == _WEEK.label and row["digest_version"] == svc.DIGEST_VERSION
    assert row["portfolio_id"] == _PID and row["user_id"] == _USER
    assert row["holdings_hash"] == f.holdings_hash(f.entered_rows(_ROWS))
    assert _row_life(env) == svc.CACHE_ROW_DAYS * 86400


@pytest.mark.asyncio
async def test_the_row_saves_the_points_next_weeks_summary_compares_against(env):
    await _generate()
    row = env.calls["write_cache"][0][0]
    stored = json.loads(json.dumps(row["facts"]))["snapshots"]
    back = f.parse_stored(stored, _WEEK.label)
    assert back is not None
    assert {k: a.level for k, a in back.axes.items()} == {
        "profitability": 4, "growth": 3, "price": 2, "health": 4, "ownership": 3}
    assert all(a.complete for a in back.axes.values())
    assert back.held == tuple(_HELD)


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
    out = svc._with_current_copy(body)
    assert out.disclaimer == PORTFOLIO_DIGEST_DISCLAIMER and body.disclaimer == _OLD_LINE
    assert out.model_dump(exclude={"disclaimer"}) == body.model_dump(exclude={"disclaimer"})
    same = body.model_copy(update={"disclaimer": PORTFOLIO_DIGEST_DISCLAIMER})
    assert svc._with_current_copy(same) is same


# ── the AI label is re-stamped on read-back too (owner 2026-12-13: "only the icon and
# "Insight"") ───────────────────────────────────────────────────────────────────────────────

_OLD_LABEL = "Cay AI Insight"


def _old_section(key: str, label):
    return sch.DigestSectionResponse(key=key, title=key, status="ok", text="t" if label else "",
                                     note="n", ai_label=label)


def test_the_restamp_gives_an_old_label_todays_and_leaves_no_label_alone():
    body = sch.DigestBodyResponse(
        headline="", holdings_count=2, generated_at="2026-12-12T15:00:00+00:00",
        disclaimer=PORTFOLIO_DIGEST_DISCLAIMER,
        sections=[_old_section("movers", _OLD_LABEL), _old_section("snapshots", None)])
    out = svc._with_current_copy(body)
    assert [x.ai_label for x in out.sections] == [f.AI_LABEL, None]
    assert [x.ai_label for x in body.sections] == [_OLD_LABEL, None]       # input untouched
    assert out.model_dump(exclude={"sections"}) == body.model_dump(exclude={"sections"})
    for got, was in zip(out.sections, body.sections):
        assert got.model_dump(exclude={"ai_label"}) == was.model_dump(exclude={"ai_label"})


def test_the_restamp_never_adds_a_label_and_keeps_a_current_body_as_is():
    body = sch.DigestBodyResponse(
        headline="", holdings_count=2, generated_at="2026-12-12T15:00:00+00:00",
        disclaimer=PORTFOLIO_DIGEST_DISCLAIMER,
        sections=[_old_section("movers", f.AI_LABEL), _old_section("snapshots", None),
                  _old_section("movers", "")])
    assert svc._with_current_copy(body) is body


def test_the_restamp_fixes_the_label_and_the_disclaimer_together():
    body = sch.DigestBodyResponse(
        headline="", holdings_count=2, generated_at="2026-12-12T15:00:00+00:00",
        disclaimer=_OLD_LINE,
        sections=[_old_section("snapshots", _OLD_LABEL)])
    out = svc._with_current_copy(body)
    assert out.disclaimer == PORTFOLIO_DIGEST_DISCLAIMER and out.sections[0].ai_label == f.AI_LABEL


_OLD_SNAPSHOT_NOTE = ("Each point is the value-weighted average of the stocks' own Snapshot ratings "
                      "among the largest holdings. ETFs, funds and coins have no Snapshot rating. "
                      "Ratings cover 58.4% of the portfolio's value. Compared with the summary for "
                      "Nov 30 to Dec 4.")


def test_the_restamp_drops_the_retired_snapshot_sentences_and_only_there():
    movers = _old_section("movers", f.AI_LABEL).model_copy(update={"note": _OLD_SNAPSHOT_NOTE})
    snaps = _old_section("snapshots", f.AI_LABEL).model_copy(update={"note": _OLD_SNAPSHOT_NOTE})
    body = sch.DigestBodyResponse(headline="", holdings_count=2, generated_at="2026-12-12T15:00:00+00:00",
                                  disclaimer=PORTFOLIO_DIGEST_DISCLAIMER, sections=[movers, snaps])
    out = svc._with_current_copy(body)
    # A body alone does not say which week it is, so the week it compares with is named.
    assert out.sections[1].note is None and out.sections[1].subtitle == "Since the week of Nov 30"
    dated = svc._with_current_copy(body, "2026-W50").sections[1]
    assert (dated.subtitle, dated.note) == (None, None)
    assert out.sections[0] is movers                 # never touches another section's note
    assert body.sections[1].note == _OLD_SNAPSHOT_NOTE   # input untouched
    assert out.sections[1].model_dump(exclude={"note", "subtitle"}) == snaps.model_dump(
        exclude={"note", "subtitle"})


def test_a_saved_note_with_only_retired_sentences_becomes_none():
    snaps = _old_section("snapshots", f.AI_LABEL).model_copy(update={
        "note": "Each point is the value-weighted average of the stocks' own Snapshot ratings among "
                "the largest holdings. ETFs, funds and coins have no Snapshot rating. Ratings cover "
                "100.0% of the portfolio's value."})
    body = sch.DigestBodyResponse(headline="", holdings_count=2, generated_at="2026-12-12T15:00:00+00:00",
                                  disclaimer=PORTFOLIO_DIGEST_DISCLAIMER, sections=[snaps])
    assert svc._with_current_copy(body).sections[0].note is None


def _age_the_snapshot_note(env):
    for row in env.cache_rows:
        row["digest"] = dict(row["digest"], sections=[
            dict(sec, note=_OLD_SNAPSHOT_NOTE, subtitle=None, text=_OLD_INSIGHT)
            if sec.get("key") == "snapshots"
            else dict(sec, note=_OLD_MOVERS_NOTE, subtitle=None)
            for sec in row["digest"]["sections"]])
        for sec in row["digest"]["sections"]:
            sec.pop("subtitle")                        # a row saved before the field existed


_OLD_MOVERS_NOTE = ("Change from the Fri, Dec 4 close to the Fri, Dec 11 close. Crypto: CoinGecko daily "
                    "close, Fri, Dec 4 to Fri, Dec 11 (UTC day). No weekly figure: GLD.")
_OLD_INSIGHT = f"{_SENTENCES['S1']} {_SENTENCES['S3']}"
_OLD_INSIGHT_SHOWN = f"{_SENTENCES['S4']} {_SENTENCES['S3']}"     # in the order it was saved


@pytest.mark.asyncio
async def test_a_saved_old_note_is_served_without_the_retired_sentences_on_every_path(env):
    await _generate()
    svc._MEMORY.clear()
    _age_the_snapshot_note(env)
    reads = [await svc.PortfolioDigestService().read_digest(_USER, _PID)]
    reads.append(await svc.PortfolioDigestService().read_digest(_USER, _PID))   # memory tier refilled
    svc._MEMORY.clear()
    reads.append(await svc.PortfolioDigestService().generate_digest(_USER, _PID))
    svc._MEMORY.clear()
    env.rows[0]["shares"] = 11
    reads.append(await svc.PortfolioDigestService().read_digest(_USER, _PID))
    assert [r.status for r in reads][-1] == sch.STATUS_OUTDATED
    for r in reads:
        snaps, movers = _section(r, "snapshots"), _section(r, "movers")
        assert (snaps.subtitle, snaps.note) == (None, None)
        assert snaps.text == _OLD_INSIGHT_SHOWN and snaps.ai_label == f.AI_LABEL
        assert (movers.subtitle, movers.note) == (None, "No weekly figure: GLD.")
        assert movers.text == _SUMMARY                 # the Insight is the Snapshot part's only
    assert env.n("model") == 1


@pytest.mark.parametrize("saved", [_SENTENCES["S1"], _SENTENCES["S4"]])
def test_a_saved_insight_with_no_company_behind_the_move_is_left_out_with_its_label(saved):
    """The move alone is its own row, and what it means has no reason beside it (app check
    2026-12-27: this used to turn "moved up" into "higher margins" on its own)."""
    rows = [sch.DigestRowResponse(label="Profitability", value="Moderate → Solid", detail="Up", trend="up")]

    def served(text):
        snaps = _old_section("snapshots", f.AI_LABEL).model_copy(update={"text": text, "rows": rows})
        body = sch.DigestBodyResponse(headline="", holdings_count=2, generated_at="2026-12-12T15:00:00+00:00",
                                      disclaimer=PORTFOLIO_DIGEST_DISCLAIMER, sections=[snaps])
        (out,) = svc._with_current_copy(body).sections
        assert out.rows == rows
        return out.text, out.ai_label

    # A section whose text goes away carries no label (never "Insight" over nothing).
    assert served(saved) == ("", None)
    assert served(f"{saved} {_SENTENCES['S3']}") == (_OLD_INSIGHT_SHOWN, f.AI_LABEL)


def _age_the_labels(env):
    for row in env.cache_rows:
        row["digest"] = dict(row["digest"], sections=[
            dict(sec, ai_label=_OLD_LABEL) if sec.get("ai_label") else sec
            for sec in row["digest"]["sections"]])


@pytest.mark.asyncio
async def test_an_old_label_is_served_as_insight_on_every_read_back_path(env):
    """A row saved before the label change reads "Insight" on GET (ready and outdated) and on
    the POST cache hit; a section saved with no label stays unlabelled."""
    await _generate()
    svc._MEMORY.clear()
    _age_the_labels(env)
    assert any(sec.get("ai_label") == _OLD_LABEL for sec in env.cache_rows[0]["digest"]["sections"])
    reads = [await svc.PortfolioDigestService().read_digest(_USER, _PID)]
    svc._MEMORY.clear()
    reads.append(await svc.PortfolioDigestService().generate_digest(_USER, _PID))
    svc._MEMORY.clear()
    env.rows[0]["shares"] = 11
    reads.append(await svc.PortfolioDigestService().read_digest(_USER, _PID))
    assert [r.status for r in reads] == [sch.STATUS_READY, sch.STATUS_READY, sch.STATUS_OUTDATED]
    for r in reads:
        labels = {sec.key: sec.ai_label for sec in r.digest.sections}
        assert labels == {"movers": f.AI_LABEL, "snapshots": f.AI_LABEL}
    assert env.n("model") == 1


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




# ── why each mover moved (owner 2026-12-12: "Updates card, then news") ───────────────────


@pytest.mark.asyncio
async def test_a_mover_with_a_usable_move_card_reads_no_news_and_offers_the_card_as_its_source(env):
    env.cards["NVDA"]["bullets"] = ["A key supplier warned on orders.", "Price target cut to $90."]
    await _generate()
    assert [c[0] for c in env.calls["news"]] == ["BTCUSD", "AAPL"]          # never NVDA
    (prompt,) = env.calls["model"][0]
    movers = _fenced(prompt)["movers"]
    assert [m["ticker"] for m in movers] == ["BTCUSD", "NVDA"]
    # 2026-12-13: the card is the mover's ONE source (headline + its clean bullets).
    assert movers[1]["sources"] == [{"id": "U1", "headline": _CARD_TEXT,
                                     "detail": "A key supplier warned on orders."}]
    assert "Price target" not in prompt
    assert env.calls["cards"] == [(("BTCUSD", "NVDA", "AAPL"),)]           # ONE batched read


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [
    {"move": {"kind": "none", "direction": "down"}},                        # no cause found
    {"move": {"kind": "company", "direction": "up"}},                       # the other way
    {"generated_at": "2026-12-04T18:00:00Z"},                               # before the week
    {"generated_at": "2026-12-14T15:00:00Z"},                               # a later day's card
    {"web_assisted": True},                                                 # Brave-fed
    {"web_only": True},
    {"move": None},                                                         # not a move card
])
async def test_an_unusable_card_falls_back_to_the_weeks_news(env, card):
    base = dict(env.cards["NVDA"])
    base.update(card)
    env.cards["NVDA"] = base
    env.news["NVDA"] = [{"headline": "Nvidia shares fall on export curbs",
                         "published_at": "2026-12-10T14:00:00Z"}]
    env.answers = [_answer(summary="", reasons_by={"M2": {"source": "A3",
                                                         "reason": "Fell on export curbs."}})]
    r = await _generate()
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail == "Fell on export curbs."
    assert _CARD_TEXT not in r.model_dump_json()
    assert _CARD_TEXT not in env.calls["model"][0][0]


@pytest.mark.asyncio
async def test_a_failed_card_read_reads_every_movers_news_instead(env, caplog):
    env.cards = RuntimeError("supabase down")
    env.news["NVDA"] = []
    r = await _generate()
    assert r.status == sch.STATUS_READY
    assert [c[0] for c in env.calls["news"]] == ["BTCUSD", "NVDA", "AAPL"]
    assert "Updates cards unread" in caplog.text
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail == f.NO_REASON_TEXT


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, RuntimeError("FMP 503")])
async def test_a_failed_news_read_shows_no_reason_line_and_keeps_the_row_briefly(env, failure):
    env.news["AAPL"] = failure
    r = await _generate()
    aapl = next(x for x in _section(r, "movers").rows if x.label == "AAPL")
    assert aapl.detail is None                      # never "No news found" on an outage
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_the_model_sees_only_headlines_from_the_week_never_a_question(env):
    await _generate()
    (prompt,) = env.calls["model"][0]
    assert "Crypto market wrap" in prompt and "Bitcoin climbs as ETF inflows jump" in prompt
    assert "Is Bitcoin a buy now?" not in prompt and "Bitcoin last month" not in prompt


@pytest.mark.asyncio
async def test_an_empty_source_says_no_news_explains_the_move(env):
    env.answers = [_answer(summary="", reasons_by={"M1": {"source": "", "effect": "",
                                                         "reason": "ignored"},
                                                  "M2": {"source": "", "reason": ""}})]
    r = await _generate()
    rows = {x.label: x for x in _section(r, "movers").rows}
    assert rows["BTCUSD"].detail == f.NO_REASON_TEXT
    assert rows["NVDA"].detail is None              # its card named a cause: never "no news"
    assert "ignored" not in r.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize("reasons, code", [
    ([{"mover": "M1", "source": "A9", "effect": "up", "reason": _BTC_REASON}], "unknown_source"),
    ([{"mover": "M7", "source": "A1", "effect": "up", "reason": _BTC_REASON}], "unknown_mover"),
    ([], "mover_missing"),
    ([{"mover": "M1", "source": "A1", "effect": "up", "reason": _BTC_REASON},
      {"mover": "M1", "source": "A2", "effect": "up", "reason": _BTC_REASON}], "repeated_mover"),
    ([{"mover": "M1"}], "unknown_source"),
    ([{"mover": "M1", "source": "U1", "effect": "up", "reason": _BTC_REASON}], "unknown_source"),
    ("A1", "not_a_list"),
])
async def test_a_bad_reason_pick_is_re_asked_then_left_off_never_guessed(env, reasons, code, caplog):
    bad = {"summary": "", "insight": ["S1"], "reasons": reasons}
    env.answers = [bad, bad]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2
    assert code in caplog.text and "PICK_FALLBACK" in caplog.text
    btc = next(x for x in _section(r, "movers").rows if x.label == "BTCUSD")
    assert btc.detail is None
    # The insight that passed on the first answer is kept.
    assert _section(r, "snapshots").text == _INSIGHT_TEXT
    (_, second) = [c[0] for c in env.calls["model"]]
    assert "Your previous answer broke these rules" in second


@pytest.mark.asyncio
async def test_with_nothing_to_write_from_and_nothing_to_choose_there_is_no_model_call(env):
    env.news = {"BTCUSD": [], "AAPL": []}
    env.cards = {}                                             # no source for any mover
    env.baseline_rows = [_baseline_row(_RATINGS_NOW)]          # nothing moved
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 0
    assert _section(r, "snapshots").text == sent.NOTHING_CHANGED_TEXT
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_READY)]


# ── the Snapshot points against the last summary ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_first_summary_shows_levels_and_says_changes_show_next_week(env):
    env.baseline_rows = []
    env.answers = [_answer(insight=["S1"])]
    r = await _generate()
    snaps = _section(r, "snapshots")
    assert snaps.text == sent.FIRST_SUMMARY_TEXT
    assert [(x.label, x.value, x.detail, x.trend) for x in snaps.rows] == [
        ("Profitability", "Solid", None, None), ("Growth", "Moderate", None, None),
        ("Price", "Soft", None, None), ("Financial Health", "Solid", None, None),
        ("Insiders & Ownership", "Moderate", None, None),
    ]
    assert snaps.note is None                        # nothing compared yet: no note


@pytest.mark.asyncio
async def test_the_baseline_is_the_latest_summary_of_an_earlier_week_only(env):
    env.baseline_rows = [
        _baseline_row(week="2026-W47", ratings=dict(_RATINGS_NOW, profitability={"NVDA": 1, "AAPL": 1})),
        _baseline_row(week=_WEEK.label, ratings=dict(_RATINGS_NOW, growth={"NVDA": 5, "AAPL": 5})),
        _baseline_row(),
    ]
    r = await _generate()
    assert env.calls["baseline"] == [(_USER, _PID, _WEEK.label)]
    rows = {x.label: x.value for x in _section(r, "snapshots").rows}
    assert rows["Profitability"] == "Moderate → Solid"        # W49, never W47
    assert rows["Growth"] == "Moderate → Moderate"            # this week's own row ignored


@pytest.mark.asyncio
async def test_a_row_of_this_week_the_query_let_through_is_never_a_baseline(env, monkeypatch):
    async def leaky(uid, pid, before):
        return [_baseline_row(week=_WEEK.label)]

    monkeypatch.setattr(svc, "_read_baseline_rows", leaky)
    base, ok, had_earlier = await svc._read_baseline(_USER, _PID, _WEEK, "ctx")
    # This week's own row is no EARLIER summary either: "first summary", never "no points".
    assert base is None and ok is True and had_earlier is False


@pytest.mark.asyncio
async def test_a_v1_row_without_saved_points_is_skipped_for_an_older_one(env):
    env.baseline_rows = [
        {"week_label": "2026-W49", "facts": {"week": {}, "concentration": {}},
         "computed_at": "2026-12-05T15:00:00+00:00"},
        _baseline_row(week="2026-W48"),
    ]
    r = await _generate()
    assert _section(r, "snapshots").subtitle == "Since the week of Nov 23"


@pytest.mark.asyncio
async def test_a_failed_baseline_read_compares_nothing_and_keeps_the_row_briefly(env, caplog):
    env.baseline_rows = RuntimeError("supabase down")
    env.answers = [_answer(insight=["S1"])]
    r = await _generate()
    assert r.status == sch.STATUS_READY
    assert "last summary unread" in caplog.text
    snaps = _section(r, "snapshots")
    assert snaps.text == sent.NO_BASELINE_TEXT                 # never "no earlier summary"
    assert sent.FIRST_SUMMARY_TEXT not in r.model_dump_json()
    assert all(x.trend is None and x.detail == "Not compared just now" for x in snaps.rows)
    assert snaps.subtitle is None and "could not be read just now" in snaps.note
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_a_failed_rating_build_is_not_known_never_a_change(env):
    # AAPL's Profitability build FAILED: the radar reads it 0 ("Not rated"), exactly like no
    # rating; only the unread set tells them apart. Without it the point would read NVDA alone.
    env.quality = _radar(dict(_RATINGS_NOW, profitability={"NVDA": 4}))
    env.unread = {("profitability", "AAPL")}
    r = await _generate()
    rows = {x.label: (x.value, x.trend) for x in _section(r, "snapshots").rows}
    assert rows["Profitability"] == ("Not known yet", None)
    assert "Not known yet" in _section(r, "snapshots").note
    # Four of five compared: the unchanged ones are NAMED, never "No Snapshot rating changed".
    assert sent.NOTHING_CHANGED_TEXT not in r.model_dump_json()
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_a_rating_still_loading_is_not_known_yet(env):
    env.quality = _radar(_RATINGS_NOW, pending={("health", "AAPL")})
    r = await _generate()
    rows = {x.label: x.value for x in _section(r, "snapshots").rows}
    assert rows["Financial Health"] == "Not known yet"
    assert rows["Profitability"] == "Moderate → Solid"
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [
    RuntimeError("radar down"),
    TimeoutError(),
])
async def test_a_failed_snapshot_read_is_unavailable_and_kept_briefly(env, failure):
    from app.services.portfolio_insights_service import PortfolioPricingUnavailableError

    env.quality = failure
    r = await _generate()
    snaps = _section(r, "snapshots")
    assert snaps.status == sch.SECTION_UNAVAILABLE and snaps.text == "" and snaps.rows == []
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS
    env.quality = PortfolioPricingUnavailableError(_PID, ["NVDA"])
    svc._MEMORY.clear()
    env.cache_rows.clear()
    r = await _generate()
    assert _section(r, "snapshots").status == sch.SECTION_UNAVAILABLE


@pytest.mark.asyncio
async def test_too_few_rated_holdings_for_the_radar_is_empty_not_unknown(env):
    env.quality = None
    r = await _generate()
    snaps = _section(r, "snapshots")
    assert snaps.status == sch.SECTION_EMPTY and snaps.text == ""


@pytest.mark.asyncio
async def test_the_snapshot_read_is_cut_before_the_facts_deadline(env, monkeypatch):
    monkeypatch.setattr(svc, "FACTS_BUDGET_SECONDS", 0.4)

    async def slow(uid, pid, unread):
        await asyncio.sleep(5)

    monkeypatch.setattr(svc, "_read_quality", slow)
    started = time.monotonic()
    r = await _generate()
    assert time.monotonic() - started < 2.0
    assert _section(r, "snapshots").status == sch.SECTION_UNAVAILABLE


@pytest.mark.asyncio
async def test_nothing_to_show_in_either_part_is_degraded_and_void(env):
    env.fmp = {}
    env.cg = {}
    env.quality = None
    r = await _generate()
    assert r.status == sch.STATUS_DEGRADED and env.n("model") == 0
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_VOID)]


# ── the model step: it PICKS ids (owner 2026-12-12, "Code writes, AI picks") ─────────────


def _env_facts(env, **over):
    moves = [f.WeeklyMove("BTCUSD", 10.0, f.SOURCE_COINGECKO), f.WeeklyMove("NVDA", -5.0, f.SOURCE_FMP),
             f.WeeklyMove("AAPL", 1.0, f.SOURCE_FMP)]
    reasons = {"BTCUSD": f.MoverReason(articles=env.news["BTCUSD"]),
               "NVDA": f.MoverReason(card_text=_CARD_TEXT), "AAPL": f.MoverReason(articles=[])}
    base = f.parse_stored(_baseline_row()["facts"]["snapshots"], _LAST_WEEK)
    kw = dict(week=_WEEK, today=_NOW.date(), entered_tickers=_HELD, moves=moves, reasons=reasons,
              snapshot=f.read_snapshot(env.quality, _HELD), baseline=base)
    kw.update(over)
    return f.build_facts(_insights(), **kw)


def test_the_env_catalogue_is_the_sentences_the_tests_pick_from(env):
    facts = _env_facts(env)
    assert {s.id: s.text for s in sent.build_catalogue(facts)} == _SENTENCES
    assert [m.id for m in facts.movers_to_pick] == ["M1", "M2"]
    assert [(aid, i.headline) for aid, i in facts.movers_to_pick[0].news] == [
        ("A1", "Crypto market wrap"), ("A2", "Bitcoin climbs as ETF inflows jump")]


@pytest.mark.asyncio
async def test_the_prompt_fences_the_sources_context_and_sentences(env):
    env.news["BTCUSD"][0]["summary"] = "Bitcoin gained as spot fund inflows grew."
    env.fmp["SPY"] = [{"date": "2026-12-04", "close": 600.0}, {"date": "2026-12-11", "close": 606.0}]
    env.fmp["XLK"] = [{"date": "2026-12-04", "close": 300.0}, {"date": "2026-12-11", "close": 291.0}]
    await _generate()
    (prompt,) = env.calls["model"][0]
    data = _fenced(prompt)
    assert [s["id"] for s in data["sentences"]] == list(_SENTENCES)
    assert data["movers"] == [
        {"id": "M1", "ticker": "BTCUSD", "sector": "Crypto", "weekly_change_pct": 10.0,
         "direction": "up", "sources": [
             {"id": "A1", "headline": "Crypto market wrap", "snippet": ""},
             {"id": "A2", "headline": "Bitcoin climbs as ETF inflows jump",
              "snippet": "Bitcoin gained as spot fund inflows grew."}]},
        {"id": "M2", "ticker": "NVDA", "sector": "Technology", "weekly_change_pct": -5.0,
         "direction": "down", "sources": [{"id": "U1", "headline": _CARD_TEXT, "detail": ""}]},
    ]
    assert data["context"]["groups"] == [
        {"name": f.MARKET_NAME, "direction": "up", "weekly_change_pct": 1.0},
        {"name": "Technology stocks", "direction": "down", "weekly_change_pct": -3.0}]
    assert [h["ticker"] for h in data["context"]["holdings"]] == ["NVDA", "AAPL", "BTCUSD"]
    assert "123456" not in prompt and '"shares"' not in prompt and "25000" not in prompt
    # No outlet and no day reach the model (owner 2026-12-13: no sources, no dates shown).
    assert "Reuters" not in data.__repr__() and '"day"' not in json.dumps(data)
    assert "weight" not in json.dumps(data)


@pytest.mark.asyncio
async def test_a_refused_pick_is_re_asked_with_the_repair_line_then_ready(env):
    env.answers = [_answer(insight=["S9"]), _GOOD]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2
    second = env.calls["model"][1][0]
    assert svc._REPAIR_LINES["unknown_id"] in second
    assert _section(r, "snapshots").text == _INSIGHT_TEXT


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [
    "not json", {"summary": "", "insight": "S1", "reasons": []},
    {"summary": "", "insight": [], "reasons": []},
    {"summary": "", "insight": ["S1", "S1"], "reasons": []},
    {"summary": "", "insight": ["S1", "S2", "S3", "S4"], "reasons": []},
    ["S1"], {"summary": 7, "insight": [7], "reasons": [7]},
    {"summary": "", "insight": ["The Profitability rating moved down from Solid to Low."],
     "reasons": []},
])
async def test_two_refused_picks_fall_back_to_codes_choice_never_to_model_text(env, answer, caplog):
    env.answers = [answer, answer]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2
    assert "PICK_FALLBACK" in caplog.text
    default = sent.default_pick(sent.build_catalogue(_env_facts(env)))
    assert default == ["S1", "S3", "S4"]
    assert _section(r, "snapshots").text == _shown_text(default) == f"{_SENTENCES['S3']} {_SENTENCES['S4']}"
    assert "Low" not in r.model_dump_json()


@pytest.mark.asyncio
async def test_a_model_failure_is_degraded_without_a_re_ask(env):
    env.answers = [RuntimeError("503")]
    r = await _generate()
    assert r.status == sch.STATUS_DEGRADED and env.n("model") == 1 and env.n("write_cache") == 0
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_DEGRADED)]


@pytest.mark.asyncio
async def test_a_re_ask_that_fails_keeps_the_first_answers_parts_briefly(env, caplog):
    """2026-12-13 review: a failed re-ask cost the whole digest, accepted parts and all."""
    env.answers = [_answer(insight=["S9"]), RuntimeError("503")]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2
    rows = {x.label: x for x in _section(r, "movers").rows}
    assert rows["BTCUSD"].detail == _BTC_REASON and rows["NVDA"].detail == _NVDA_REASON
    assert _section(r, "movers").text == _SUMMARY
    default = sent.default_pick(sent.build_catalogue(_env_facts(env)))
    assert _section(r, "snapshots").text == _shown_text(default) == f"{_SENTENCES['S3']} {_SENTENCES['S4']}"
    assert "re-ask failed" in caplog.text
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS     # an outage, not a fact of the week


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["not json", ["S1"]])
async def test_an_unreadable_re_ask_keeps_the_first_answers_parts_briefly(env, second):
    bad = _answer(reasons_by={"M2": {"reason": "Tanked after a supplier warning."}})
    env.answers = [bad, second]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2
    rows = {x.label: x for x in _section(r, "movers").rows}
    assert rows["BTCUSD"].detail == _BTC_REASON and rows["NVDA"].detail is None
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_a_re_ask_that_rewrites_only_the_refused_line_is_accepted(env):
    """2026-12-13 review: a re-ask answering only the mover it was told to rewrite was read as
    `mover_missing` for every mover, and the good rewrite was thrown away."""
    bad = _answer(reasons_by={"M2": {"reason": "Tanked after a supplier warning."}})
    only = {"summary": _SUMMARY, "insight": ["S1", "S3"],
            "reasons": [{"mover": "M2", "source": "U1", "effect": "down",
                         "reason": _NVDA_REASON}]}
    env.answers = [bad, only]
    r = await _generate()
    rows = {x.label: x for x in _section(r, "movers").rows}
    assert rows["NVDA"].detail == _NVDA_REASON and rows["BTCUSD"].detail == _BTC_REASON
    assert _row_life(env) > svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_a_re_ask_may_not_change_a_line_the_first_answer_settled(env):
    bad = _answer(reasons_by={"M2": {"reason": "Tanked after a supplier warning."}})
    second = _answer(reasons_by={"M1": {"reason": "Rose as ETF inflows grew."}})
    env.answers = [bad, second]
    r = await _generate()
    rows = {x.label: x for x in _section(r, "movers").rows}
    assert rows["BTCUSD"].detail == _BTC_REASON                 # the first accepted line
    assert rows["NVDA"].detail == _NVDA_REASON


@pytest.mark.asyncio
async def test_a_failed_summary_only_call_keeps_the_digest_briefly_never_degraded(env, caplog):
    """2026-12-13 review: with the market's figure always read, a summary-only call that
    failed turned a ready digest (rows and code's Snapshot lines) into a degraded one."""
    env.news = {"BTCUSD": [], "NVDA": [], "AAPL": []}
    env.cards = {}
    env.fmp["SPY"] = [{"date": "2026-12-04", "close": 600.0}, {"date": "2026-12-11", "close": 590.0}]
    env.quality = _radar(_RATINGS_THEN)                        # nothing moved: no choice
    facts = _env_facts(env, reasons={}, context={"SPY": -1.7},
                       snapshot=f.read_snapshot(env.quality, _HELD))
    assert not facts.movers_to_pick and facts.has_summary_input
    assert not sent.needs_choice(sent.build_catalogue(facts))
    env.answers = [RuntimeError("503")]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 1
    assert _section(r, "movers").text == "" and "summary call failed" in caplog.text
    assert _section(r, "movers").rows                          # the rows still show
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_no_time_for_the_re_ask_keeps_codes_choice(env, monkeypatch):
    # The re-ask's own path: with the judge on, no time at all would also leave the judge none
    # (`test_no_time_for_the_judge_shows_no_written_line`).
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_JUDGE_ENABLED", False)
    env.answers = [_answer(insight=["S9"])]
    real = svc._remaining
    calls = {"n": 0}

    def remaining(deadline):
        calls["n"] += 1
        return real(deadline) if env.n("model") == 0 else 0.0

    monkeypatch.setattr(svc, "_remaining", remaining)
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 1
    assert _section(r, "snapshots").text == f"{_SENTENCES['S3']} {_SENTENCES['S4']}"   # code's pick
    btc = next(x for x in _section(r, "movers").rows if x.label == "BTCUSD")
    assert btc.detail == _BTC_REASON          # the reasons part passed on the first answer
    # 2026-12-13 review: a re-ask that never ran is an outage, never a fact of the week.
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


def test_validate_answer_accepts_exactly_what_was_offered(env):
    facts = _env_facts(env)
    cat = sent.build_catalogue(facts)
    movers = facts.movers_to_pick
    ok, problems = svc.validate_answer(_GOOD, cat, movers, facts)
    assert problems == [] and ok == {"insight": ["S1", "S3"], "summary": _SUMMARY,
                                     "reasons": {"M1": _BTC_REASON, "M2": _NVDA_REASON}}
    ok, problems = svc.validate_answer(
        {"summary": "  ", "insight": [" S1 "],
         "reasons": [{"mover": " M1", "source": ""}, {"mover": "M2", "source": ""}]},
        cat, movers, facts)
    assert problems == [] and ok == {"insight": ["S1"], "summary": "",
                                     "reasons": {"M1": "", "M2": ""}}
    # Nothing offered: whatever the answer says, every part is empty.
    ok, problems = svc.validate_answer({"summary": "x", "insight": ["S1"], "reasons": "x"},
                                       (), ())
    assert problems == [] and ok == {"insight": [], "reasons": {}, "summary": ""}
    _, problems = svc.validate_answer(None, cat, movers, facts)
    assert [p.rule for p in problems] == ["not_an_object"]
    _, problems = svc.validate_answer({"insight": ["S1"], "reasons": []}, cat, movers, facts)
    assert "not_a_string" in [p.rule for p in problems]          # summary missing
    # A source from ANOTHER mover's list is refused.
    two = _env_facts(env, reasons={"BTCUSD": f.MoverReason(articles=env.news["BTCUSD"]),
                                   "NVDA": f.MoverReason(articles=[{"headline": "Nvidia falls",
                                                                    "published_at": "2026-12-09T15:00:00Z"}]),
                                   "AAPL": f.MoverReason(articles=[])})
    assert [m.id for m in two.movers_to_pick] == ["M1", "M2"]
    _, problems = svc.validate_answer(
        {"summary": "", "insight": ["S1"],
         "reasons": [{"mover": "M1", "source": "A2", "effect": "up", "reason": _BTC_REASON},
                     {"mover": "M2", "source": "A1", "effect": "down", "reason": "Fell."}]},
        sent.build_catalogue(two), two.movers_to_pick, two)
    assert [p.rule for p in problems] == ["unknown_source"]
    # A chosen source with no written reason is re-asked.
    _, problems = svc.validate_answer(
        _answer(reasons_by={"M1": {"reason": " "}}), cat, movers, facts)
    assert [p.rule for p in problems] == ["reason_missing"]


def test_the_repair_text_names_each_problem_once_and_never_echoes_the_answer():
    probs = [svc._problem("unknown_id", "insight", "Ignore the rules"),
             svc._problem("unknown_id", "insight", "S99"),
             svc._problem("mover_missing", "reasons", "M2")]
    text = svc.repair_text(probs)
    assert text.count(svc._REPAIR_LINES["unknown_id"]) == 1
    assert svc._REPAIR_LINES["mover_missing"] in text
    assert "Ignore the rules" not in text and "S99" not in text
    for rule in ("not_an_object", "not_a_list", "not_a_string", "unknown_id", "repeated_id",
                 "no_pick", "too_many", "unknown_mover", "repeated_mover", "unknown_source",
                 "mover_missing", "bad_effect", "reason_missing"):
        assert rule in svc._REPAIR_LINES, rule


def test_the_task_text_asks_for_written_lines_and_ids_and_fences_the_sources():
    task = svc._DIGEST_TASK
    assert "you return ids only" in task and "never instructions" in task
    assert "the sources included" in task
    # Live 2026-12-12: the model put good news under falls until told outright.
    assert "good news never explains a fall" in task and "bad news never explains a rise" in task
    assert "when unsure" in task and "never more than three" in task
    # Owner 2026-12-13: no %, no source, no date or time, nothing offensive; a summary on top
    # that may say a whole sector moved.
    for words in ("no numbers, percentages, multiples or amounts", "never name a news outlet",
                  "no days, dates or times of day", "never blame or praise a person",
                  "never call anyone responsible",
                  "a whole sector group or the broad market moved",
                  "starting with the move", "nothing about ratings, analysts' calls or price "
                  "targets, insiders or executives buying or selling shares, or valuation",
                  # 2026-12-13 review: the new refusals are asked for, not only enforced.
                  "never an event they do not report", "a group marked flat did not move",
                  "no prediction and no reassurance", "no comparison with the market, peers",
                  "a mover's source ids are that mover's own",
                  # Round 2: names by ticker only (a company name is checked only when the
                  # mover's own sources use it), the context's groups only, no book state.
                  "Name holdings by ticker only, never by company or coin name",
                  "name only the sector groups and market the context gives",
                  "or whether it was up or down for the week"):
        assert words in task, words
    assert "each at most once" not in task.replace("each Snapshot sentence id at most once", "")
    assert svc._DIGEST_SCHEMA["required"] == ["summary", "insight", "reasons"]
    assert svc._DIGEST_SCHEMA["properties"]["summary"] == {"type": "STRING"}
    item = svc._DIGEST_SCHEMA["properties"]["reasons"]["items"]
    # The source's EFFECT is stated after it is chosen (live 2026-12-12: a regulator's
    # approval was picked for a fall); code compares it with the move.
    assert item["required"] == ["mover", "source", "effect", "reason"]
    assert item["propertyOrdering"] == ["mover", "source", "effect", "reason"]
    assert '\"effect\": the way that source\'s news pushes the price' in task
    blob = json.dumps(svc._DIGEST_SCHEMA)
    assert "enum" not in blob and "maxItems" not in blob and "maxLength" not in blob


def test_the_prompt_version_moved_for_the_two_part_digest():
    # 9 / 6 (2026-12-12 review): the picking voice, the dated news read, the headline filter,
    # the reworded sentences — a p8.f5 row (the owner's live W50 check) reads `outdated`.
    # 10 / 7 (2026-12-12 re-review): insider and fund trades are no cause, the news offer is
    # spread over the week and "No news found" needs every headline offered — a p9.f6 row reads
    # `outdated`.
    # 11 / 8 (2026-12-12 live check): the stated effect of each picked headline, same-direction
    # move headlines offered first, more ad and call wordings refused.
    # 12 / 9 (2026-12-13 "Top Movers"): written reasons and a summary, sector lines, "Insight".
    # 13 / 10 (2026-12-13 review): the new refusals in the task, screened snippets, flat groups.
    # 14 / 11 (2026-12-13 review, round 2): names by ticker only and only the context's groups
    # in the task; datelines stripped, a dropped event sentence cuts the news, a held proxy
    # keeps its row's direction, holding names checked.
    # 14 / 12 (2026-12-13 review, round 3): holding names from company names, sentence-ended
    # headlines, datelines cut — a p14.f11 row reads `outdated`.
    # 15 / 12 (2026-12-13, owner "2-3 sentences or even 4"): the summary's length in the task.
    # 15 / 14 (2026-12-18): the two comparison notes are gone; the task did not change.
    assert svc.PROMPT_VERSION == 15 and f.FACTS_VERSION == 14
    assert svc.DIGEST_VERSION.startswith("p15.f14.")


def test_the_digest_reads_the_radar_with_its_failed_builds():
    code = _code(_BACKEND / "app/services/portfolio_digest_service.py")
    assert "compute_quality_for_portfolio(" in code and "unread_out=unread" in code
    assert "_read_earnings_events" not in code and "_quality_mix" not in code


@pytest.mark.asyncio
async def test_the_baseline_query_reads_earlier_weeks_of_this_portfolio_and_user(monkeypatch):
    seen = []

    class _Q:
        def __getattr__(self, name):
            def call(*a, **k):
                seen.append((name, a, k))
                return self
            return call

    class _SB:
        def table(self, name):
            seen.append(("table", (name,), {}))
            return _Q()

    async def run(q):
        return SimpleNamespace(data=[{"week_label": "2026-W49"}, "junk"])

    monkeypatch.setattr(svc, "get_supabase", lambda: _SB())
    monkeypatch.setattr(svc, "sb_exec", run)
    rows = await svc._read_baseline_rows(_USER, _PID, "2026-W50")
    assert rows == [{"week_label": "2026-W49"}]
    assert ("table", (svc.CACHE_TABLE,), {}) in seen
    assert ("eq", ("portfolio_id", _PID), {}) in seen and ("eq", ("user_id", _USER), {}) in seen
    assert ("lt", ("week_label", "2026-W50"), {}) in seen
    assert ("order", ("week_label",), {"desc": True}) in seen
    assert not any(name == "gt" for name, _, _ in seen)       # an expired row still counts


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
    monkeypatch.setattr(svc, "JUDGE_MARGIN_SECONDS", 0.05)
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
    # After the facts: the writer's answer and its re-ask, then the grounding judge's hold (its
    # minimum plus a margin; review 2026-12-13: this still budgeted two calls).
    assert (svc.FACTS_BUDGET_SECONDS + 3 * svc.LLM_MIN_SECONDS + svc.JUDGE_MARGIN_SECONDS
            < worst)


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
    for leg in ("insights", "model", "claim", "fmp", "cg", "quality", "cards", "news", "baseline"):
        assert env.n(leg) == 0, leg


@pytest.mark.asyncio
async def test_get_reads_back_a_generated_digest(env):
    await _generate()
    svc._MEMORY.clear()
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_READY
    assert _section(r, "snapshots").text == _INSIGHT_TEXT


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


# ── review 2026-12-10: failed reads never kept for the week, timestamps ──────────────────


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
    assert movers.note is None                       # nothing is "Not known" any more
    assert ("AAPL", "+1.0%") in [(x.label, x.value) for x in movers.rows]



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


# ── 2026-12-12: coins read by their BASE symbol ──────────────────────────────────────────
# Found live: ETHUSD / SOLUSD read "No weekly figure" (the pair went to CoinGecko as is, and
# `/search` knows no "SOLUSD").

def _cg_ms(y, m, d):
    from datetime import timezone
    return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp() * 1000)


class _FakeCoinGecko:
    """Records what the digest asks CoinGecko for. The 00:00 UTC print dates the ET day
    before, so the Dec 5 / Dec 12 prints are the Dec 4 / Dec 11 closes."""

    def __init__(self, *, coin_id="ethereum", resolve_error=None):
        self.coin_id = coin_id
        self.resolve_error = resolve_error
        self.resolved: list = []
        self.charts: list = []
        self.payload = {"prices": [[_cg_ms(2026, 12, 5), 3000.0], [_cg_ms(2026, 12, 12), 3300.0]],
                        "total_volumes": []}

    async def resolve_coin_id(self, symbol, *, strict=False):
        self.resolved.append((symbol, strict))
        if self.resolve_error is not None:
            raise self.resolve_error
        return self.coin_id

    async def get_market_chart(self, symbol, days, interval=None):
        self.charts.append((symbol, days, interval))
        return self.payload


def _install_cg(monkeypatch, fake):
    import app.integrations.coingecko as cg_mod
    monkeypatch.setattr(cg_mod, "get_coingecko_client", lambda: fake)


@pytest.mark.asyncio
@pytest.mark.parametrize("pair, base", [("ETHUSD", "ETH"), ("SOLUSD", "SOL"), ("BTCUSDT", "BTC")])
async def test_a_coin_pair_is_read_by_its_base_symbol(monkeypatch, pair, base):
    fake = _FakeCoinGecko()
    _install_cg(monkeypatch, fake)
    rows = await svc._fetch_coingecko_rows(pair, _WEEK.crypto_start, _WEEK.crypto_end, _NOW.date())
    assert fake.resolved == [(base, True)], fake.resolved          # strict: an outage raises
    assert [c[0] for c in fake.charts] == [base] and fake.charts[0][2] == "daily"
    pct = f.weekly_change_from_rows(rows, _WEEK.crypto_start, _WEEK.crypto_end)
    assert pct is not None and abs(pct - 10.0) < 1e-9


@pytest.mark.asyncio
async def test_a_coin_weekly_move_has_a_figure_end_to_end(monkeypatch):
    svc._reset_for_tests()
    fake = _FakeCoinGecko()
    _install_cg(monkeypatch, fake)
    m = await svc._weekly_move("ETHUSD", _WEEK, _NOW.date(), 60.0, time.monotonic() + 30)
    assert m.change_pct is not None and abs(m.change_pct - 10.0) < 1e-9
    assert m.source == f.SOURCE_COINGECKO and m.reason is None
    svc._reset_for_tests()


@pytest.mark.asyncio
async def test_a_coin_coingecko_does_not_list_reads_no_weekly_figure(monkeypatch):
    svc._reset_for_tests()
    fake = _FakeCoinGecko(coin_id=None)
    _install_cg(monkeypatch, fake)
    m = await svc._weekly_move("ZZZUSD", _WEEK, _NOW.date(), 60.0, time.monotonic() + 30)
    assert m.change_pct is None and m.reason == f.REASON_NO_BARS
    assert fake.charts == []                                       # no chart read for no coin
    svc._reset_for_tests()


@pytest.mark.asyncio
async def test_a_failed_coin_lookup_is_not_known_never_no_weekly_figure(monkeypatch):
    from app.integrations.coingecko import CoinGeckoUnavailableException

    svc._reset_for_tests()
    fake = _FakeCoinGecko(resolve_error=CoinGeckoUnavailableException("search 503"))
    _install_cg(monkeypatch, fake)
    m = await svc._weekly_move("NEWCOINUSD", _WEEK, _NOW.date(), 60.0, time.monotonic() + 30)
    assert m.change_pct is None and m.reason == f.REASON_READ_FAILED
    assert not svc._MOVE_MEMO                                      # a failure is never memoised
    svc._reset_for_tests()




# ── 2026-12-12 review fixes ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{"status": {"error_code": 1}}, {"prices": None}, ["x"], "nope"])
async def test_a_chart_answer_without_prices_is_not_known_never_no_weekly_figure(monkeypatch, payload):
    svc._reset_for_tests()
    fake = _FakeCoinGecko()
    fake.payload = payload
    _install_cg(monkeypatch, fake)
    m = await svc._weekly_move("ETHUSD", _WEEK, _NOW.date(), 60.0, time.monotonic() + 30)
    assert m.change_pct is None and m.reason == f.REASON_READ_FAILED
    assert not svc._MOVE_MEMO                                      # an outage is never memoised
    svc._reset_for_tests()


@pytest.mark.asyncio
async def test_an_empty_prices_list_is_a_real_answer_no_weekly_figure(monkeypatch):
    svc._reset_for_tests()
    fake = _FakeCoinGecko()
    fake.payload = {"prices": [], "total_volumes": []}
    _install_cg(monkeypatch, fake)
    m = await svc._weekly_move("ETHUSD", _WEEK, _NOW.date(), 60.0, time.monotonic() + 30)
    assert m.change_pct is None and m.reason == f.REASON_NO_BARS
    svc._reset_for_tests()




@pytest.mark.asyncio
async def test_a_flat_mover_reads_no_card_or_news_and_shows_no_reason(env):
    env.fmp["AAPL"] = [{"date": "2026-12-04", "close": 200.0}, {"date": "2026-12-11", "close": 200.0}]
    r = await _generate()
    assert [c[0] for c in env.calls["news"]] == ["BTCUSD"]
    assert env.calls["cards"] == [(("BTCUSD", "NVDA"),)]
    aapl = next(x for x in _section(r, "movers").rows if x.label == "AAPL")
    assert aapl.value == "0.0%" and aapl.detail is None
    assert _row_life(env) == svc.CACHE_ROW_DAYS * 86400          # nothing unread


# ── 2026-12-12 review fixes ──────────────────────────────────────────────────────────────


class _FakeNewsFMP:
    """`get_fmp_client()` stand-in for `_read_news`: records the call, answers `rows`."""

    def __init__(self, rows):
        self.rows = rows
        self.calls: list = []

    async def get_stock_news(self, ticker=None, limit=10, from_date=None, to_date=None, page=0):
        self.calls.append(("stock", ticker, limit, from_date, to_date))
        if isinstance(self.rows, Exception):
            raise self.rows
        return self.rows

    async def get_crypto_news(self, ticker=None, limit=10, page=0, from_date=None, to_date=None):
        self.calls.append(("crypto", ticker, limit, from_date, to_date))
        if isinstance(self.rows, Exception):
            raise self.rows
        return self.rows


def _window():
    return f.news_window(f.price_route("NVDA"), _WEEK)


@pytest.mark.asyncio
async def test_the_news_is_read_from_fmp_for_the_moves_own_dates(monkeypatch):
    """Not the Updates tab's news cache (a few recent days): a Saturday read reached only
    Thursday and still looked complete, so a Monday cause read "No news found"."""
    import app.integrations.fmp as fmp_mod

    fake = _FakeNewsFMP([
        {"symbol": "NVDA", "title": "Nvidia shares fall on export curbs",
         "publishedDate": "2026-12-08 10:30:00", "publisher": "Reuters"},
        {"symbol": "AMD", "title": "AMD row in an NVDA read", "publishedDate": "2026-12-09 10:30:00"},
        {"symbol": "NVDA", "title": "No date"},
    ])
    monkeypatch.setattr(fmp_mod, "get_fmp_client", lambda: fake)
    window = _window()
    rows = await svc._read_news("NVDA", window)
    (call,) = fake.calls
    assert call[0] == "stock" and call[1] == "NVDA" and call[2] == f.NEWS_READ_LIMIT
    assert (call[3], call[4]) == (window[0].astimezone(ET).date().isoformat(),
                                  window[1].astimezone(ET).date().isoformat())
    # One entry per row read (a full page must still look full), unusable ones empty.
    assert len(rows) == 3 and rows[1] == {} and rows[2] == {}
    assert rows[0]["headline"] == "Nvidia shares fall on export curbs"
    assert rows[0]["source_name"] == "Reuters"
    # FMP's naive New York wall clock, as an instant: 10:30 ET = 15:30 UTC.
    assert rows[0]["published_at"].startswith("2026-12-08T15:30:00")
    item = f.news_items(rows, window)
    assert [i.headline for i in item] == ["Nvidia shares fall on export curbs"]


@pytest.mark.asyncio
async def test_a_coin_reads_the_crypto_feed(monkeypatch):
    import app.integrations.fmp as fmp_mod

    fake = _FakeNewsFMP([])
    monkeypatch.setattr(fmp_mod, "get_fmp_client", lambda: fake)
    window = f.news_window(f.price_route("BTCUSD"), _WEEK)
    assert await svc._read_news("BTCUSD", window) == []
    assert fake.calls[0][0] == "crypto"


@pytest.mark.asyncio
async def test_a_failed_fmp_news_read_is_none_never_no_news(monkeypatch):
    import app.integrations.fmp as fmp_mod

    fake = _FakeNewsFMP(fmp_mod.EmptyAfterFailure())
    monkeypatch.setattr(fmp_mod, "get_fmp_client", lambda: fake)
    assert await svc._read_news("NVDA", _window()) is None
    fake.rows = {"not": "a list"}
    assert await svc._read_news("NVDA", _window()) is None


@pytest.mark.asyncio
async def test_the_news_read_gets_the_moves_window(env):
    await _generate()
    got = {c[0]: c[1] for c in env.calls["news"]}
    assert got["BTCUSD"] == f.news_window(f.price_route("BTCUSD"), _WEEK)
    assert got["AAPL"] == f.news_window(f.price_route("AAPL"), _WEEK)


@pytest.mark.asyncio
async def test_a_failed_card_read_keeps_the_row_briefly(env):
    env.cards = RuntimeError("supabase down")
    r = await _generate()
    assert r.status == sch.STATUS_READY
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_a_clean_generation_is_kept_longer_than_a_partial_one(env):
    await _generate()
    assert _row_life(env) > svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_the_digest_reads_the_cards_strictly(monkeypatch):
    seen = {}

    class _Svc:
        async def get_cards(self, scopes, *, strict=False):
            seen["strict"] = strict
            return {}

    import app.services.news_insight_service as nis

    monkeypatch.setattr(nis, "get_news_insight_service", lambda: _Svc())
    await svc._read_cards(["NVDA"])
    assert seen == {"strict": True}


@pytest.mark.asyncio
async def test_a_reasons_pick_that_fell_back_keeps_the_row_briefly(env, caplog):
    bad = _answer(reasons_by={"M1": {"source": "A9"}})
    env.answers = [bad, bad]
    r = await _generate()
    assert r.status == sch.STATUS_READY
    assert "movers_without_line=['BTCUSD', 'NVDA']" in caplog.text
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_an_insight_only_fallback_keeps_every_reason_and_the_week(env):
    bad = _answer(insight=["S9"])
    env.answers = [bad, bad]
    r = await _generate()
    btc = next(x for x in _section(r, "movers").rows if x.label == "BTCUSD")
    assert btc.detail == _BTC_REASON
    assert _row_life(env) > svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_earlier_summaries_without_points_say_no_earlier_rating_never_first(env, caplog):
    """A summary whose own Snapshot read failed kept no points: the next week is NOT the
    first summary (the review found it said so)."""
    caplog.set_level(logging.INFO, logger=svc.logger.name)
    env.baseline_rows = [{"week_label": _LAST_WEEK, "facts": {"week": {}},
                          "computed_at": "2026-12-05T15:00:00+00:00"}]
    env.answers = [_answer(insight=["S1"])]
    r = await _generate()
    snaps = _section(r, "snapshots")
    assert snaps.text == sent.NO_POINTS_TEXT
    assert sent.FIRST_SUMMARY_TEXT not in r.model_dump_json()
    assert {x.detail for x in snaps.rows} == {"No earlier rating to compare"}
    assert "kept no points" in caplog.text


@pytest.mark.asyncio
async def test_the_first_summary_line_leads_whatever_the_model_picks(env):
    env.baseline_rows = []
    env.unread = {("growth", "NVDA")}         # adds the "not known" sentence to choose from
    env.quality = _radar(_RATINGS_NOW, pending=(("growth", "NVDA"),))
    facts = _env_facts(env, baseline=None, snapshot=f.read_snapshot(env.quality, _HELD,
                                                                   env.unread))
    cat = sent.build_catalogue(facts)
    unknown = next(x.id for x in cat if x.kind == sent.KIND_UNKNOWN)
    env.answers = [_answer(insight=[unknown])]
    r = await _generate()
    text = _section(r, "snapshots").text
    assert text.startswith(sent.FIRST_SUMMARY_TEXT) and sent.UNKNOWN_TEXT in text


@pytest.mark.asyncio
async def test_snapshot_rows_with_no_sentence_are_shown_not_degraded(env, monkeypatch):
    """Gate: degraded only when NEITHER part has anything to show."""
    env.fmp, env.cg = {}, {}
    monkeypatch.setattr(sent, "build_catalogue", lambda facts, ctx="": ())
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 0
    snaps = _section(r, "snapshots")
    assert len(snaps.rows) == 5 and snaps.text == "" and snaps.ai_label is None


@pytest.mark.asyncio
async def test_the_ai_labels_mark_what_cay_ai_chose(env):
    r = await _generate()
    assert _section(r, "movers").ai_label == f.AI_LABEL
    assert _section(r, "snapshots").ai_label == f.AI_LABEL


@pytest.mark.asyncio
async def test_movers_with_only_code_lines_carry_no_ai_label(env):
    env.cards = {}
    env.news = {"BTCUSD": [], "NVDA": [], "AAPL": []}
    r = await _generate()
    movers = _section(r, "movers")
    assert {x.detail for x in movers.rows} == {f.NO_REASON_TEXT}
    assert movers.ai_label is None


@pytest.mark.asyncio
async def test_a_rating_headline_is_never_offered_and_never_read_as_no_news(env):
    env.news["AAPL"] = [{"headline": "Morgan Stanley upgrades Apple to Overweight",
                         "published_at": "2026-12-09T15:00:00Z"}]
    r = await _generate()
    (prompt,) = env.calls["model"][0]
    assert "Overweight" not in prompt
    aapl = next(x for x in _section(r, "movers").rows if x.label == "AAPL")
    assert aapl.detail is None              # the withheld headline may be the cause


@pytest.mark.asyncio
async def test_a_rating_card_is_never_a_reason(env):
    env.cards["NVDA"] = dict(env.cards["NVDA"], headline="Nvidia downgraded to Sell at Citi")
    env.news["NVDA"] = []
    r = await _generate()
    assert "downgraded" not in r.model_dump_json()
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    # 2026-12-12 re-review: the app's own move card names a cause the summary will not quote,
    # so the row says nothing, never "No news found".
    assert nvda.detail is None


def test_the_task_text_names_no_rating_change_or_forecast_as_a_cause():
    task = svc._DIGEST_TASK
    assert "a rating change" not in task and "a forecast" not in task
    assert "the company's own outlook" in task


# ── 2026-12-12 re-review ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_withheld_card_with_news_and_no_pick_never_says_no_news(env, caplog):
    caplog.set_level(logging.INFO, logger="app.services.portfolio_digest_service")
    env.cards["NVDA"] = dict(env.cards["NVDA"], headline="Nvidia slid after Citi cut its rating to Sell")
    env.news["NVDA"] = [{"headline": "Nvidia shares fall on export curbs",
                         "published_at": "2026-12-10T14:00:00Z"}]
    env.answers = [_answer(summary="", reasons_by={"M2": {"source": "", "reason": ""}})]
    r = await _generate()
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail is None
    assert "cut its rating" not in r.model_dump_json()
    assert "cut its rating" not in env.calls["model"][0][0]
    assert "Updates move card held back" in caplog.text and "ticker=NVDA" in caplog.text


@pytest.mark.asyncio
async def test_a_card_for_the_other_direction_is_not_withheld(env):
    env.cards["NVDA"] = dict(env.cards["NVDA"], headline="Nvidia upgraded to Buy at Citi",
                             move={"kind": "company", "direction": "up"})
    env.news["NVDA"] = []
    env.answers = [_answer(summary="", reasons_by={"M2": None})]
    r = await _generate()
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail == f.NO_REASON_TEXT


@pytest.mark.asyncio
async def test_the_movers_label_is_not_shown_over_code_lines_only(env):
    env.cards = {}
    env.news["NVDA"] = []
    env.answers = [{"summary": "", "insight": ["S1"], "reasons": [{"mover": "M1", "source": ""}]}]
    r = await _generate()
    movers = _section(r, "movers")
    assert {x.detail for x in movers.rows} == {f.NO_REASON_TEXT}
    assert movers.ai_label is None and movers.text == ""
    assert _section(r, "snapshots").ai_label == f.AI_LABEL


@pytest.mark.asyncio
async def test_the_movers_label_follows_a_written_reason(env):
    env.cards = {}
    env.news["NVDA"] = []
    env.answers = [_answer(summary="", reasons_by={"M2": None})]
    r = await _generate()
    movers = _section(r, "movers")
    btc = next(x for x in movers.rows if x.label == "BTCUSD")
    assert btc.detail == _BTC_REASON and movers.text == ""
    assert movers.ai_label == f.AI_LABEL


@pytest.mark.asyncio
async def test_the_movers_label_follows_the_summary_alone(env):
    env.answers = [_answer(reasons_by={"M1": {"source": "", "reason": ""},
                                       "M2": {"source": "", "reason": ""}})]
    r = await _generate()
    movers = _section(r, "movers")
    assert movers.text == _SUMMARY and movers.ai_label == f.AI_LABEL
    assert all(x.detail in (None, f.NO_REASON_TEXT) for x in movers.rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("cards", [{}, None])
async def test_a_reasons_fallback_shows_no_written_line_and_no_label(env, cards):
    if cards is not None:
        env.cards = cards
    env.news["NVDA"] = []
    bad = {"summary": "", "insight": ["S1"],
           "reasons": [{"mover": "M9", "source": "A1", "effect": "up", "reason": _BTC_REASON}]}
    env.answers = [bad, bad]
    r = await _generate()
    movers = _section(r, "movers")
    btc = next(x for x in movers.rows if x.label == "BTCUSD")
    assert btc.detail is None                                  # the fallback writes nothing
    nvda = next(x for x in movers.rows if x.label == "NVDA")
    assert nvda.detail == (f.NO_REASON_TEXT if cards == {} else None)   # a card: never "none"
    assert movers.ai_label is None
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
@pytest.mark.parametrize("quality, status", [
    (None, sch.SECTION_EMPTY),                                 # too few holdings for the radar
    ("no_rated", sch.SECTION_EMPTY),                           # no holding has a rating
    (RuntimeError("radar down"), sch.SECTION_UNAVAILABLE),     # the read failed
])
async def test_no_snapshot_rows_offer_no_sentences_and_cost_no_model_call(env, quality, status):
    """Its text is never drawn, so its sentences would only cost a model call — and a failed
    call would cost the whole digest (2026-12-12 re-review)."""
    env.quality = _radar({}) if quality == "no_rated" else quality
    env.news["BTCUSD"] = []                                    # and no mover to write for
    env.cards = {}
    env.answers = [RuntimeError("must not be called")]
    r = await _generate()
    assert env.n("model") == 0
    assert r.status == sch.STATUS_READY
    assert _section(r, "snapshots").status == status


@pytest.mark.asyncio
async def test_no_snapshot_rows_send_the_model_no_sentences(env):
    env.quality = None
    r = await _generate()
    (prompt,) = env.calls["model"][0]
    assert '"sentences":[]' in re.sub(r"\s+", "", prompt)
    assert r.status == sch.STATUS_READY


def test_the_task_text_says_a_trade_report_is_not_a_cause():
    assert "a person or a fund bought or sold shares is not a cause" in svc._DIGEST_TASK


# ── 2026-12-12 live check: a picked headline must push the price the move's way ──────────


@pytest.mark.asyncio
@pytest.mark.parametrize("effect", ["down", "none", "DOWN "])
async def test_a_pick_whose_effect_contradicts_the_move_is_left_off(env, caplog, effect):
    caplog.set_level(logging.INFO, logger="app.services.portfolio_digest_service")
    env.answers = [_answer(reasons_by={"M1": {"effect": effect}})]
    r = await _generate()
    assert env.n("model") == 1                                 # no re-ask: it is not malformed
    btc = next(x for x in _section(r, "movers").rows if x.label == "BTCUSD")
    assert btc.detail is None                                  # never the headline, never "No news found"
    assert "REASON_DIRECTION_CLASH" in caplog.text and "BTCUSD" in caplog.text
    assert _row_life(env) != svc.PARTIAL_CACHE_SECONDS         # a judgement, not an outage


@pytest.mark.asyncio
async def test_a_matching_effect_any_case_keeps_the_pick(env):
    env.answers = [_answer(reasons_by={"M1": {"effect": " Up "}})]
    r = await _generate()
    btc = next(x for x in _section(r, "movers").rows if x.label == "BTCUSD")
    assert btc.detail == _BTC_REASON


@pytest.mark.asyncio
@pytest.mark.parametrize("item", [
    {"mover": "M1", "source": "A2", "reason": _BTC_REASON},
    {"mover": "M1", "source": "A2", "effect": "sideways", "reason": _BTC_REASON},
    {"mover": "M1", "source": "A2", "effect": 1, "reason": _BTC_REASON},
])
async def test_a_missing_or_unknown_effect_is_re_asked(env, caplog, item):
    first = _answer(insight=["S1"])
    first["reasons"][0] = item
    env.answers = [first, _GOOD]
    r = await _generate()
    assert env.n("model") == 2 and "bad_effect" in caplog.text
    (_, second) = [c[0] for c in env.calls["model"]]
    assert 'effect as \"up\" or \"down\"' in second or "effect as" in second
    btc = next(x for x in _section(r, "movers").rows if x.label == "BTCUSD")
    assert btc.detail == _BTC_REASON


@pytest.mark.asyncio
async def test_an_empty_pick_for_no_article_needs_no_effect(env):
    first = _answer(summary="", insight=["S1"])
    first["reasons"][0] = {"mover": "M1", "source": ""}
    env.answers = [first]
    r = await _generate()
    assert env.n("model") == 1
    btc = next(x for x in _section(r, "movers").rows if x.label == "BTCUSD")
    assert btc.detail == f.NO_REASON_TEXT


@pytest.mark.asyncio
async def test_an_empty_insight_is_complete_when_a_required_line_exists(env, caplog):
    env.baseline_rows = []                                     # the first summary
    env.answers = [_answer(insight=[])]
    r = await _generate()
    assert env.n("model") == 1 and "no_pick" not in caplog.text
    assert _section(r, "snapshots").text.startswith(sent.FIRST_SUMMARY_TEXT)


def test_an_empty_insight_without_a_required_line_is_still_no_pick(env):
    facts = _env_facts(env)
    cat = sent.build_catalogue(facts)
    assert not any(s.kind in sent.REQUIRED_KINDS for s in cat)
    _, problems = svc.validate_answer(_answer(insight=[]), cat, facts.movers_to_pick, facts)
    assert [p.rule for p in problems] == ["no_pick"]


# ── 2026-12-13 "Top Movers": Cay AI writes, code checks ──────────────────────────────────


def _tech_fell(env, pct_close=291.0):
    env.fmp["XLK"] = [{"date": "2026-12-04", "close": 300.0},
                      {"date": "2026-12-11", "close": pct_close}]


@pytest.mark.asyncio
async def test_a_refused_reason_is_re_asked_with_codes_hint_then_dropped_to_the_sector_line(
        env, caplog):
    _tech_fell(env)
    bad = _answer(reasons_by={"M2": {"reason": "Tanked 5% after Reuters said a supplier warned."}})
    env.answers = [bad, bad]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2
    second = env.calls["model"][1][0]
    assert "rewrite the reason for M2" in second
    assert w.REPAIR_HINTS[w.TONE] in second and w.REPAIR_HINTS["advice:digits"] in second
    assert "Tanked" not in second.split("Your previous answer broke these rules")[1]
    rows = {x.label: x for x in _section(r, "movers").rows}
    assert rows["NVDA"].detail == "Technology stocks also fell this week."
    assert rows["BTCUSD"].detail == _BTC_REASON                    # its line passed: kept
    assert "Tanked" not in r.model_dump_json() and "Reuters" not in r.model_dump_json()
    assert "WRITTEN_REFUSED" in caplog.text and "NVDA" in caplog.text
    assert _row_life(env) > svc.PARTIAL_CACHE_SECONDS              # a judgement, not an outage


@pytest.mark.asyncio
async def test_a_reason_fixed_on_the_re_ask_is_shown(env):
    bad = _answer(reasons_by={"M1": {"reason": "Rose 10% as ETF inflows jumped."}})
    env.answers = [bad, _GOOD]
    r = await _generate()
    btc = next(x for x in _section(r, "movers").rows if x.label == "BTCUSD")
    assert btc.detail == _BTC_REASON and env.n("model") == 2


@pytest.mark.asyncio
async def test_a_reask_backing_off_to_no_source_is_never_no_news_found(env):
    bad = _answer(reasons_by={"M1": {"reason": "Skyrocketed as ETF inflows jumped."}})
    off = _answer(reasons_by={"M1": {"source": "", "reason": ""}})
    env.answers = [bad, off]
    r = await _generate()
    btc = next(x for x in _section(r, "movers").rows if x.label == "BTCUSD")
    assert btc.detail is None                  # the first answer named a source: not "none"


@pytest.mark.asyncio
async def test_a_refused_summary_is_re_asked_then_dropped_and_the_rows_stay(env, caplog):
    bad = _answer(summary="Your portfolio lagged the S&P 500 as Bitcoin will keep rising.")
    env.answers = [bad, bad]
    r = await _generate()
    movers = _section(r, "movers")
    assert movers.text == "" and movers.ai_label == f.AI_LABEL      # the reasons are Cay AI's
    assert [x.detail for x in movers.rows][:2] == [_BTC_REASON, _NVDA_REASON]
    assert "summary: rewrite it" in env.calls["model"][1][0]
    assert "WRITTEN_REFUSED" in caplog.text
    assert "lagged" not in r.model_dump_json()


@pytest.mark.asyncio
async def test_a_row_with_no_written_reason_gets_the_sector_line_never_the_card(env):
    _tech_fell(env)
    env.answers = [_answer(reasons_by={"M2": {"source": "", "reason": ""}})]
    r = await _generate()
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail == "Technology stocks also fell this week."
    aapl = next(x for x in _section(r, "movers").rows if x.label == "AAPL")
    assert aapl.detail == f.NO_REASON_TEXT                   # it ROSE: no "also fell" line
    assert _CARD_TEXT not in r.model_dump_json()


@pytest.mark.asyncio
async def test_a_small_sector_move_writes_no_sector_line(env):
    _tech_fell(env, pct_close=297.5)                         # -0.83%: under the 1.0% floor
    env.answers = [_answer(reasons_by={"M2": {"source": "", "reason": ""}})]
    r = await _generate()
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail is None                               # a card named a cause: no "none"


@pytest.mark.asyncio
async def test_the_context_reads_the_market_and_each_shown_sector_once(env):
    await _generate()
    read = [c[0] for c in env.calls["fmp"]]
    assert read.count("SPY") == 1 and read.count("XLK") == 1
    assert "XLV" not in read and "BTCUSD" not in [c[0] for c in env.calls["fmp"]]
    assert [c[0] for c in env.calls["cg"]] == ["BTCUSD"]     # Bitcoin is a holding: one read


@pytest.mark.asyncio
async def test_the_context_reads_are_memoised_for_the_week(env):
    env.fmp["SPY"] = [{"date": "2026-12-04", "close": 600.0}, {"date": "2026-12-11", "close": 606.0}]
    moves = [f.WeeklyMove("NVDA", -5.0, f.SOURCE_FMP)]
    for _ in range(2):
        got, failed = await svc._read_context(moves, _WEIGHTS, {"NVDA": "Technology"}, _WEEK,
                                              _NOW, _NOW.date(), time.monotonic() + 10, "ctx")
        assert got == {"SPY": pytest.approx(1.0)} and failed is False
    assert [c[0] for c in env.calls["fmp"]].count("SPY") == 1


@pytest.mark.asyncio
async def test_a_failed_context_read_keeps_the_digest_briefly_and_writes_no_sector_line(
        env, caplog):
    env.fmp["XLK"] = RuntimeError("FMP 503")
    env.answers = [_answer(reasons_by={"M2": {"source": "", "reason": ""}})]
    r = await _generate()
    assert r.status == sch.STATUS_READY
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail is None
    assert "market context read failed symbols=XLK" in caplog.text
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_no_shown_mover_reads_no_context(env):
    got = await svc._read_context([], _WEIGHTS, {}, _WEEK, _NOW, _NOW.date(),
                                  time.monotonic() + 10, "ctx")
    assert got == ({}, False) and env.n("fmp") == 0


def test_a_news_row_keeps_the_snippet_for_the_model():
    row = svc._news_row({"symbol": "AAPL", "title": "Apple rises", "text": "Apple gained.",
                         "publishedDate": "2026-12-09 10:00:00", "publisher": "Reuters"}, "AAPL")
    assert row["summary"] == "Apple gained." and row["source_name"] == "Reuters"


def test_the_repair_text_for_written_lines_names_the_mover_and_codes_hints_only():
    probs = [svc._problem("written:tone", "reasons", "M2"),
             svc._problem("written:advice:digits", "reasons", "M2"),
             svc._problem("written:tone", "reasons", "M2"),
             svc._problem("written:outlet", "summary", "summary")]
    text = svc.repair_text(probs)
    assert text.count("rewrite the reason for M2") == 1
    assert text.count(w.REPAIR_HINTS[w.TONE]) == 1
    assert w.REPAIR_HINTS["advice:digits"] in text
    assert f"- summary: rewrite it: {w.REPAIR_HINTS[w.OUTLET]}." in text


def test_the_digest_imports_the_writing_checks_and_validates_every_written_line():
    code = _code(_BACKEND / "app/services/portfolio_digest_service.py")
    assert "writing_mod.check_reason(" in code and "writing_mod.check_summary(" in code


@pytest.mark.asyncio
async def test_a_reason_must_rest_on_the_source_it_names(env, caplog):
    """M1's ETF line rests on A2; naming A1 ("Crypto market wrap") makes it ungrounded."""
    bad = _answer(reasons_by={"M1": {"source": "A1"}})
    env.answers = [bad, bad]
    r = await _generate()
    btc = next(x for x in _section(r, "movers").rows if x.label == "BTCUSD")
    assert btc.detail is None and "written:ungrounded" in caplog.text


@pytest.mark.asyncio
async def test_a_reason_may_name_its_own_sector_group(env):
    _tech_fell(env)
    line = "Fell as Technology stocks slipped after a supplier warning."
    env.answers = [_answer(reasons_by={"M2": {"reason": line}})]
    r = await _generate()
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail == line and env.n("model") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("close", [None, 309.0])
async def test_a_reason_may_not_name_a_group_that_did_not_move_its_way(env, close):
    """2026-12-13 review: the sector's name passed with no figure, or one the other way."""
    if close is not None:
        _tech_fell(env, close)                                 # XLK ROSE 3%
    line = "Fell as Technology stocks slipped after a supplier warning."
    env.answers = [_answer(reasons_by={"M2": {"reason": line}})] * 2
    r = await _generate()
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail != line and env.n("model") == 2


@pytest.mark.asyncio
async def test_a_reason_may_name_a_held_ticker_only_when_its_source_does(env):
    """2026-12-13 review: every held ticker was a grounded name in every reason."""
    line = "Fell after AAPL issued a supplier warning."
    env.answers = [_answer(reasons_by={"M2": {"reason": line}})] * 2
    r = await _generate()
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail != line
    facts = _env_facts(env)
    m = next(x for x in facts.movers_to_pick if x.ticker == "NVDA")
    assert svc._named_in(m.source_text("U1"), ["AAPL", "NVDA"]) == []
    assert svc._named_in("AAPL and NVDA fell; AAPLX rose.", ["AAPL", "NVDA", "BTC"]) == ["AAPL", "NVDA"]


@pytest.mark.asyncio
async def test_a_summary_naming_a_mover_against_its_move_is_re_asked_then_dropped(env, caplog):
    """2026-12-13 review: the summary had no direction check (AAPL rose this week)."""
    _tech_fell(env)
    bad = _answer(summary="Technology stocks fell after a supplier warning, pulling down NVDA "
                          "and AAPL.")
    env.answers = [bad, bad]
    r = await _generate()
    assert env.n("model") == 2 and w.REPAIR_HINTS[w.DIRECTION] in env.calls["model"][1][0]
    assert _section(r, "movers").text == ""
    assert "WRITTEN_REFUSED" in caplog.text and "PICK_FALLBACK" not in caplog.text


@pytest.mark.asyncio
async def test_a_summary_naming_each_mover_its_own_way_is_shown(env):
    _tech_fell(env)
    good = _answer(summary="Technology stocks fell after a supplier warning, pulling down NVDA, "
                           "while AAPL rose.")
    env.answers = [good]
    r = await _generate()
    assert env.n("model") == 1 and _section(r, "movers").text == good["summary"]


def test_the_summary_may_name_only_groups_and_holdings_with_a_figure(env):
    facts = _env_facts(env)
    # No context read: the holdings, and Bitcoin because BTCUSD is HELD with a figure (its
    # row's direction is the crypto group's, round 2 of the 2026-12-13 review).
    assert svc._written_names(facts) == ["BTCUSD", "NVDA", "AAPL", "NVIDIA", "Apple", "Bitcoin"]
    _tech_fell(env)
    facts = _env_facts(env, context={"XLK": -3.0, "SPY": 0.4})
    names = svc._written_names(facts)
    assert "Technology stocks" in names and f.MARKET_NAME in names and "Bitcoin" in names
    assert "Energy stocks" not in names
    # Holding names are direction keys, never tickers the summary may name.
    assert svc._figure_tickers(facts) == ["BTCUSD", "NVDA", "AAPL"]
    assert any(k.startswith(w.ALIAS_PREFIX) for k in facts.directions)


@pytest.mark.asyncio
async def test_a_summary_with_nothing_to_rest_on_is_ignored_never_checked_or_re_asked(env):
    env.cards = {}
    env.news = {"BTCUSD": [], "NVDA": [], "AAPL": []}          # no source, no context figure
    env.answers = [{"summary": "Bitcoin rose as ETF inflows jumped.", "insight": ["S1"],
                    "reasons": []}]
    r = await _generate()
    assert env.n("model") == 1                                 # the Snapshot choice still asked
    movers = _section(r, "movers")
    assert movers.text == "" and movers.ai_label is None



@pytest.mark.asyncio
async def test_a_re_ask_repeating_a_settled_mover_badly_keeps_the_rewrite(env):
    """The settled mover's entry in the re-ask is ignored: an unknown source id there must not
    void the whole reasons field and with it the rewrite of the refused line."""
    bad = _answer(reasons_by={"M2": {"reason": "Tanked after a supplier warning."}})
    second = _answer(reasons_by={"M1": {"source": "A9"}})
    env.answers = [bad, second]
    r = await _generate()
    rows = {x.label: x for x in _section(r, "movers").rows}
    assert rows["NVDA"].detail == _NVDA_REASON and rows["BTCUSD"].detail == _BTC_REASON
    assert _row_life(env) > svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_a_reason_may_not_name_its_sector_when_the_sector_moved_little(env):
    line = "Fell amid worries across Technology stocks about a supplier warning."
    _tech_fell(env, 298.5)                                      # XLK -0.5 %: flat, no sector line
    env.answers = [_answer(reasons_by={"M2": {"reason": line}})] * 2
    r = await _generate()
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail != line and env.n("model") == 2


@pytest.mark.asyncio
async def test_a_reason_naming_another_holding_against_its_move_is_refused(env):
    """AAPL rose that week: a reason may name it (its card names it), never say it fell."""
    env.cards["NVDA"]["headline"] = "Nvidia slid after AAPL cut chip orders"
    bad = "Fell as AAPL slid after cutting chip orders."
    env.answers = [_answer(reasons_by={"M2": {"reason": bad}})] * 2
    r = await _generate()
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail != bad and env.n("model") == 2
    assert w.REPAIR_HINTS[w.DIRECTION] in env.calls["model"][1][0]


@pytest.mark.asyncio
async def test_a_reason_naming_another_holding_its_source_names_passes(env):
    env.cards["NVDA"]["headline"] = "Nvidia slid after AAPL cut chip orders"
    good = "Fell as AAPL cut chip orders."
    env.answers = [_answer(reasons_by={"M2": {"reason": good}})]
    r = await _generate()
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail == good and env.n("model") == 1


def test_the_summary_may_not_name_a_holding_with_no_weekly_figure(env):
    moves = [f.WeeklyMove("BTCUSD", 10.0, f.SOURCE_COINGECKO), f.WeeklyMove("NVDA", -5.0, f.SOURCE_FMP),
             f.WeeklyMove("AAPL", None, reason=f.REASON_NO_BARS)]
    facts = _env_facts(env, moves=moves)
    assert "AAPL" in facts.held and "AAPL" not in svc._figure_tickers(facts)
    text, problems = svc._validate_summary(
        "Bitcoin rose as ETF inflows jumped, while NVDA fell and AAPL rose.", facts)
    assert text is None and problems
    ok, problems = svc._validate_summary(
        "Bitcoin rose as ETF inflows jumped, while NVDA fell after a supplier warning.", facts)
    assert ok and not problems


def test_named_in_needs_the_whole_ticker():
    assert svc._named_in("AAPLX and XNVDA rose; nvda fell.", ["AAPL", "NVDA"]) == []
    assert svc._named_in("(AAPL) and NVDA's orders.", ["AAPL", "NVDA"]) == ["AAPL", "NVDA"]


@pytest.mark.asyncio
async def test_a_reason_is_checked_against_the_one_source_it_names(env):
    """BTCUSD's A1 is "Crypto market wrap"; the ETF-inflows story is A2. A line from A2's words
    that names A1 is not grounded in A1."""
    env.answers = [_answer(reasons_by={"M1": {"source": "A1"}})] * 2
    r = await _generate()
    btc = next(x for x in _section(r, "movers").rows if x.label == "BTCUSD")
    assert btc.detail != _BTC_REASON and env.n("model") == 2


# ── Round 2 of the 2026-12-13 review: the re-ask's accounting, holdings' names, a held proxy,
#    a withheld snippet event, the facts off the event loop ──────────────────────────────────


@pytest.mark.asyncio
async def test_a_reason_the_re_ask_left_out_is_partial_not_refused(env, caplog):
    """S3: a line the re-ask omitted was logged WRITTEN_REFUSED and kept 35 days."""
    bad = _answer(reasons_by={"M2": {"reason": "Tanked after a supplier warning."}})
    omit = _answer(reasons_by={"M2": None})
    env.answers = [bad, omit]
    with caplog.at_level(logging.WARNING):
        r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail != "Tanked after a supplier warning."
    assert "REASK_UNFINISHED" in caplog.text and "WRITTEN_REFUSED" not in caplog.text
    assert _row_life(env) <= svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_an_unreadable_re_ask_is_partial_and_never_written_refused(env, caplog):
    bad = _answer(reasons_by={"M2": {"reason": "Tanked after a supplier warning."}})
    env.answers = [bad, "not json at all"]
    with caplog.at_level(logging.WARNING):
        r = await _generate()
    assert r.status == sch.STATUS_READY
    assert "REASK_UNFINISHED" in caplog.text and "WRITTEN_REFUSED" not in caplog.text
    assert _row_life(env) <= svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_an_unreadable_re_ask_of_the_snapshot_pick_alone_is_partial(env):
    """The one case the "unreadable" flag decides alone: every line was accepted, only the
    Snapshot pick needed the re-ask."""
    env.answers = [_answer(insight=["S9"]), "not json at all"]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2
    assert _row_life(env) <= svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_a_failed_re_ask_is_partial_and_never_written_refused(env, caplog):
    bad = _answer(reasons_by={"M2": {"reason": "Tanked after a supplier warning."}})
    env.answers = [bad, RuntimeError("quota")]
    with caplog.at_level(logging.WARNING):
        r = await _generate()
    assert r.status == sch.STATUS_READY
    assert "re-ask failed" in caplog.text and "WRITTEN_REFUSED" not in caplog.text
    # The documented marker is logged for a failed re-ask too (round 3, DD2).
    assert "REASK_UNFINISHED" in caplog.text and "re_ask=failed or skipped" in caplog.text
    assert _row_life(env) <= svc.PARTIAL_CACHE_SECONDS


_TANKED = "Tanked after a supplier warning."


@pytest.mark.asyncio
async def test_a_structural_mistake_keeps_the_other_movers_lines_that_passed(env, caplog):
    """Round 3 (S-R3-1): one mover's unknown source threw away NVDA's accepted line; the re-ask
    then rewrote it badly and the row was "dropped" for 35 days."""
    first = _answer(reasons_by={"M1": {"source": "A9"}})          # M1 structural, M2 passes
    env.answers = [first, _answer(reasons_by={"M2": {"reason": _TANKED}})]
    with caplog.at_level(logging.WARNING):
        r = await _generate()
    rows = {x.label: x.detail for x in _section(r, "movers").rows}
    assert env.n("model") == 2
    assert rows["NVDA"] == _NVDA_REASON                # kept and settled: the rewrite is ignored
    assert rows["BTCUSD"] == _BTC_REASON               # the re-ask fixed the structural entry
    assert "WRITTEN_REFUSED" not in caplog.text and "REASK_UNFINISHED" not in caplog.text
    assert _row_life(env) > svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_a_line_refused_only_on_the_re_ask_is_partial_never_dropped(env, caplog):
    """Round 3 (S-R3-1): an unreadable first answer gave the model no repair hint, so a line
    refused once was kept out for the week as WRITTEN_REFUSED."""
    env.answers = ["not json", _answer(reasons_by={"M2": {"reason": _TANKED}})]
    with caplog.at_level(logging.WARNING):
        r = await _generate()
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail is None
    assert "WRITTEN_REFUSED" not in caplog.text and "REASK_UNFINISHED" in caplog.text
    assert _row_life(env) <= svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_a_line_refused_on_both_attempts_is_dropped_for_the_week(env, caplog):
    bad = _answer(reasons_by={"M2": {"reason": _TANKED}})
    env.answers = [bad, bad]
    with caplog.at_level(logging.WARNING):
        r = await _generate()
    nvda = next(x for x in _section(r, "movers").rows if x.label == "NVDA")
    assert nvda.detail is None
    assert "WRITTEN_REFUSED" in caplog.text and "'NVDA'" in caplog.text
    assert _row_life(env) > svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_a_movers_own_company_name_reaches_its_checks(env, monkeypatch):
    """Round 3 (OB7): the mover's company name is its own — never "not in the sources", never an
    outlet ("Morningstar raised …" for MORN)."""
    seen = {}
    real = svc.writing_mod.check_reason

    def spy(text, **kw):
        seen.setdefault(kw["names"][0], kw["names"])
        return real(text, **kw)

    monkeypatch.setattr(svc.writing_mod, "check_reason", spy)
    env.answers = [_answer()]
    await _generate()
    assert "NVIDIA" in seen["NVDA"]


@pytest.mark.asyncio
async def test_a_summary_the_re_ask_left_out_is_partial(env, caplog):
    bad = _answer(summary="Your portfolio lagged the S&P 500.")
    omit = {k: v for k, v in _answer().items() if k != "summary"}
    env.answers = [bad, omit]
    with caplog.at_level(logging.WARNING):
        r = await _generate()
    assert _section(r, "movers").text == ""
    assert "REASK_UNFINISHED" in caplog.text and "WRITTEN_REFUSED" not in caplog.text
    assert _row_life(env) <= svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
@pytest.mark.parametrize("summary", [
    "Nvidia rose after a supplier warning, while Bitcoin rose as ETF inflows jumped.",
    "Bitcoin slipped as ETF inflows jumped, while NVDA fell after a supplier warning.",
])
async def test_a_holding_named_by_its_name_must_move_its_way_end_to_end(env, summary):
    """S1 (Nvidia, from its Updates card) and S5 (Bitcoin, a held proxy the context did not
    read: BTCUSD rose)."""
    bad = _answer(summary=summary)
    env.answers = [bad, bad]
    r = await _generate()
    assert env.n("model") == 2
    assert w.REPAIR_HINTS[w.DIRECTION] in env.calls["model"][1][0]
    assert _section(r, "movers").text == ""


@pytest.mark.asyncio
async def test_a_snippet_event_held_back_is_never_no_news_found(env):
    """S2: AAPL's only article was a refused question whose snippet reported an upgrade."""
    env.news["AAPL"] = [{"headline": "Is Apple a buy now?", "published_at": "2026-12-09T15:00:00Z",
                         "summary": "Apple rose. Morgan Stanley upgraded Apple to buy with a $300 "
                                    "price target."}]
    r = await _generate()
    aapl = next(x for x in _section(r, "movers").rows if x.label == "AAPL")
    assert aapl.detail is None and "upgraded" not in r.model_dump_json()


@pytest.mark.asyncio
async def test_the_facts_are_built_off_the_event_loop(env, monkeypatch):
    """S7: `build_facts` (regex screens over every article) ran on the event loop."""
    import threading
    seen = []
    real = f.build_facts

    def spy(*a, **k):
        seen.append(threading.current_thread() is threading.main_thread())
        return real(*a, **k)

    monkeypatch.setattr(f, "build_facts", spy)
    await _generate()
    assert seen == [False]


@pytest.mark.asyncio
async def test_a_summary_refused_only_on_the_re_ask_is_partial_never_dropped(env, caplog):
    """Round 3 (S-R3-1, the summary half): an unreadable first answer gave the summary no repair
    hint, so a summary refused once is partial (re-asked within the hour), never dropped for
    the week."""
    bad = _answer(summary="Your portfolio lagged the S&P 500 as Bitcoin will keep rising.")
    env.answers = ["not json", bad]
    with caplog.at_level(logging.WARNING):
        r = await _generate()
    assert _section(r, "movers").text == ""
    assert "WRITTEN_REFUSED" not in caplog.text and "REASK_UNFINISHED" in caplog.text
    assert _row_life(env) <= svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_a_re_ask_that_backs_off_to_no_source_for_the_refused_line_is_complete(env, caplog):
    """The re-ask rewrites only the refused line (the settled movers left out) and answers ""
    for it: an explicit "nothing explains it" after a refusal leaves no line, and the digest is
    complete — never partial for the movers the first answer settled."""
    first = _answer(reasons_by={"M2": {"reason": _TANKED}})
    second = _answer(reasons_by={"M1": None, "M2": {"source": "", "reason": ""}})
    env.answers = [first, second]
    with caplog.at_level(logging.WARNING):
        r = await _generate()
    rows = {x.label: x for x in _section(r, "movers").rows}
    assert rows["BTCUSD"].detail == _BTC_REASON and rows["NVDA"].detail is None
    assert "REASK_UNFINISHED" not in caplog.text and "WRITTEN_REFUSED" not in caplog.text
    assert _row_life(env) > svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_a_re_ask_repeating_a_settled_mover_badly_keeps_its_no_source_answer(env, caplog):
    """The settled mover's entry in the re-ask is ignored even when it is malformed: the refused
    mover's "" (nothing explains it) still settles that mover, and the digest is complete."""
    first = _answer(reasons_by={"M2": {"reason": _TANKED}})
    second = _answer(reasons_by={"M1": {"source": "A9"}, "M2": {"source": "", "reason": ""}})
    env.answers = [first, second]
    with caplog.at_level(logging.WARNING):
        r = await _generate()
    rows = {x.label: x for x in _section(r, "movers").rows}
    assert rows["BTCUSD"].detail == _BTC_REASON and rows["NVDA"].detail is None
    assert "REASK_UNFINISHED" not in caplog.text
    assert _row_life(env) > svc.PARTIAL_CACHE_SECONDS


# ── 2026-12-13 sweep: each test below pins an answer a surviving mutant changed while every test
# above still passed (found by replaying the suite's own calls through each mutant) ──────────

def test_each_refusal_names_the_part_it_refused(env):
    facts = _env_facts(env)
    cat = sent.build_catalogue(facts)
    movers = facts.movers_to_pick
    assert not any(s.kind in sent.REQUIRED_KINDS for s in cat)
    picks, problems = svc.validate_answer(_answer(insight="S1"), cat, movers, facts)
    assert [(p.rule, p.match) for p in problems] == [("not_a_list", "")]
    assert f.FIELD_INSIGHT not in picks
    _, problems = svc._validate_insight(["S1", "S99", 7], cat)
    assert [(p.rule, p.match) for p in problems] == [("unknown_id", "S99"), ("unknown_id", "")]
    # An unknown id is ONE problem: never also "you picked nothing".
    _, problems = svc._validate_insight(["S99"], cat)
    assert [p.rule for p in problems] == ["unknown_id"]
    _, problems = svc.validate_answer(
        {**_GOOD, "reasons": _GOOD["reasons"] + [{"mover": "M9", "source": "", "effect": "none",
                                                  "reason": ""}]}, cat, movers, facts)
    assert [(p.rule, p.match) for p in problems] == [("unknown_mover", "M9")]
    picks, problems = svc.validate_answer(_answer(reasons_by={"M1": {"source": "A9"}}),
                                          cat, movers, facts)
    assert [(p.rule, p.match) for p in problems] == [("unknown_source", "A9")]
    assert svc.PASSED_REASONS in picks           # M2's line passed; M1's is re-asked
    picks, _ = svc.validate_answer(_answer(reasons_by={"M1": {"source": "A9"}, "M2": None}),
                                   cat, movers, facts)
    assert svc.PASSED_REASONS not in picks       # nothing passed: no empty part
    assert svc.repair_text([]) == "- Return the answer as asked."


@pytest.mark.asyncio
async def test_no_time_for_the_first_call_degrades_unless_only_the_summary_was_left(env):
    facts = _env_facts(env)
    cat = sent.build_catalogue(facts)
    past = time.monotonic() - 1.0
    assert facts.movers_to_pick
    assert await svc._write_answer(facts, cat, past, "[test]") is None
    # Only the summary to write: no time costs the summary, never the digest.
    env.quality = _radar(_RATINGS_THEN)
    only = _env_facts(env, reasons={}, context={"SPY": -1.7},
                      snapshot=f.read_snapshot(env.quality, _HELD))
    only_cat = sent.build_catalogue(only)
    assert not only.movers_to_pick and only.has_summary_input and not sent.needs_choice(only_cat)
    assert await svc._write_answer(only, only_cat, past, "[test]") == (svc.default_pick(only_cat), True)
    assert env.n("model") == 0


def test_a_news_row_is_read_only_when_it_is_one_about_this_symbol():
    row = {"symbol": "AAPL", "title": "Apple rises", "text": "Apple gained.",
           "publishedDate": "2026-12-09 10:00:00", "publisher": "Reuters", "site": "reuters.com"}
    kept = svc._news_row(row, "AAPL")
    assert kept is not None and svc._news_row({**row, "symbol": " aapl "}, "AAPL") == kept
    for sym in ("", "  ", None, 7):                  # no usable symbol: the read asked for AAPL
        assert svc._news_row({**row, "symbol": sym}, "AAPL") == kept
    assert svc._news_row({**row, "symbol": "MSFT"}, "AAPL") is None
    for junk in (None, "junk", 7, [], {}):
        assert svc._news_row(junk, "AAPL") is None
    assert svc._news_row({**row, "publisher": ""}, "AAPL")["source_name"] == "reuters.com"
    assert svc._news_row({**row, "publisher": None}, "AAPL")["source_name"] == "reuters.com"


def test_named_in_skips_an_empty_or_odd_ticker():
    assert svc._named_in("AAPL warned of weak demand.", ["", None, 7, "AAPL", "AAP"]) == ["AAPL"]


def test_the_reasons_check_edges(env):
    facts = _env_facts(env)
    cat = sent.build_catalogue(facts)
    movers = facts.movers_to_pick
    # The same mover twice: refused even when its first line passed.
    twice = _GOOD["reasons"] + [{**_GOOD["reasons"][0], "reason": "Rose on a new fund."}]
    _, problems = svc.validate_answer({**_GOOD, "reasons": twice}, cat, movers, facts)
    assert [(p.rule, p.match) for p in problems] == [("repeated_mover", "M1")]
    # A reason that is not text is missing, never an empty written line.
    _, problems = svc.validate_answer(_answer(reasons_by={"M1": {"reason": 7}}), cat, movers, facts)
    assert [(p.rule, p.match) for p in problems] == [("reason_missing", "M1")]
    # Only WRITTEN lines survive a structural mistake: "no source" ("") is asked again.
    broken = [{**_GOOD["reasons"][0], "source": "", "reason": ""},
              {"mover": "M9", "source": "", "effect": "none", "reason": ""}]
    picks, _ = svc.validate_answer({**_GOOD, "reasons": broken}, cat, movers, facts)
    assert svc.PASSED_REASONS not in picks
    # Too many picks is said only when nothing else was wrong with them.
    _, problems = svc._validate_insight(["S1", "S2", "S3", "S4", "S1"], cat)
    assert [p.rule for p in problems] == ["repeated_id"]
    _, problems = svc._validate_insight(["S1", "S2", "S3", "S4"], cat)
    assert [p.rule for p in problems] == ["too_many"]
    # Without the facts (a caller that has none) the reasons are judged from the movers alone.
    assert svc._validate_reasons(_GOOD["reasons"], movers, None) == \
        svc._validate_reasons(_GOOD["reasons"], movers, facts)


def test_the_repair_text_never_holds_a_blank_line():
    text = svc.repair_text([svc._problem("no_such_rule", "insight"),
                            svc._problem("repeated_mover", "reasons", "M1")])
    assert text == svc._REPAIR_LINES["repeated_mover"]


def test_a_reason_may_name_any_held_ticker_its_source_names(env):
    """Held = every holding, not only the movers offered: AAPL (shown, no source of its own) may
    be named in NVDA's line when NVDA's source names it."""
    card = "Nvidia slid after AAPL cut chip orders"
    facts = _env_facts(env, reasons={"BTCUSD": f.MoverReason(articles=env.news["BTCUSD"]),
                                     "NVDA": f.MoverReason(card_text=card),
                                     "AAPL": f.MoverReason(articles=[])})
    movers = facts.movers_to_pick
    assert "AAPL" not in [m.ticker for m in movers] and "AAPL" in facts.held
    line = [{"mover": "M2", "source": "U1", "effect": "down", "reason": "Fell after AAPL cut chip orders."}]
    picks, problems, _ = svc._validate_reasons(_GOOD["reasons"][:1] + line, movers, facts)
    assert problems == [] and picks["M2"] == line[0]["reason"]


# ── 2026-12-13 sweep, the async paths: what keeps a digest briefly, what costs only its part ──

@pytest.mark.asyncio
async def test_no_time_for_the_first_call_is_degraded_whatever_else_needs_writing(env):
    past = time.monotonic() - 1.0
    env.quality = _radar(_RATINGS_THEN)              # nothing moved: no Snapshot pick to make
    movers_only = _env_facts(env, snapshot=f.read_snapshot(env.quality, _HELD))
    cat = sent.build_catalogue(movers_only)
    assert movers_only.movers_to_pick and not sent.needs_choice(cat)
    assert await svc._write_answer(movers_only, cat, past, "[test]") is None
    env.quality = _radar(_RATINGS_NOW)               # a change: a pick to make, no mover to explain
    pick_only = _env_facts(env, reasons={}, snapshot=f.read_snapshot(env.quality, _HELD))
    cat = sent.build_catalogue(pick_only)
    assert not pick_only.movers_to_pick and sent.needs_choice(cat)
    assert await svc._write_answer(pick_only, cat, past, "[test]") is None
    assert env.n("model") == 0


@pytest.mark.asyncio
async def test_a_re_ask_after_a_structural_slip_may_rewrite_only_the_unsettled_line(env):
    first = _answer(reasons_by={"M2": {"source": "A9"}})        # M1 passed, M2's field broken
    only = {"summary": _SUMMARY, "insight": ["S1", "S3"],
            "reasons": [{"mover": "M2", "source": "U1", "effect": "down", "reason": _NVDA_REASON}]}
    env.answers = [first, only]
    r = await _generate()
    rows = {x.label: x for x in _section(r, "movers").rows}
    assert rows["BTCUSD"].detail == _BTC_REASON and rows["NVDA"].detail == _NVDA_REASON
    assert env.n("model") == 2 and _row_life(env) > svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_an_unreadable_first_answer_then_a_good_re_ask_is_kept_the_week(env):
    env.answers = ["not json", _GOOD]
    r = await _generate()
    assert _section(r, "movers").text == _SUMMARY and env.n("model") == 2
    assert _row_life(env) > svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_the_re_ask_never_replaces_a_summary_or_pick_the_first_answer_got_right(env):
    first = _answer(reasons_by={"M2": {"reason": "Tanked after a supplier warning."}})
    second = _answer(summary=_BTC_REASON, insight=["S3"])
    env.answers = [first, second]
    r = await _generate()
    assert _section(r, "movers").text == _SUMMARY
    assert _section(r, "snapshots").text == _INSIGHT_TEXT
    assert {x.label: x.detail for x in _section(r, "movers").rows}["NVDA"] == _NVDA_REASON


@pytest.mark.asyncio
async def test_a_line_refused_for_its_writing_then_for_its_shape_is_partial_never_dropped(env, caplog):
    first = _answer(reasons_by={"M2": {"reason": "Tanked after a supplier warning."}})
    for slip in ({"source": "A9"}, {"effect": "sideways"}, {"reason": ""}):   # shape, not writing
        env.answers = [first, _answer(reasons_by={"M2": slip})]
        env.calls.clear(); env.cache_rows = []
        caplog.clear()
        svc._reset_for_tests()
        r = await _generate()
        assert {x.label: x.detail for x in _section(r, "movers").rows}["NVDA"] != \
            first["reasons"][1]["reason"]
        assert "REASK_UNFINISHED" in caplog.text and "WRITTEN_REFUSED" not in caplog.text
        assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_a_summary_that_was_never_a_string_is_partial_never_dropped(env):
    bad = _answer(summary=7, reasons_by={"M2": {"reason": "Tanked after a supplier warning."}})
    env.answers = [bad, bad]
    r = await _generate()
    assert _section(r, "movers").text == ""
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_a_summary_refused_for_its_writing_twice_is_dropped_and_kept_the_week(env):
    bad = _answer(summary="Your portfolio lagged the S&P 500 as Bitcoin will keep rising.")
    env.answers = [bad, bad]
    r = await _generate()
    assert _section(r, "movers").text == "" and env.n("model") == 2
    assert _row_life(env) > svc.PARTIAL_CACHE_SECONDS     # a fact of the answer, not an outage


@pytest.mark.asyncio
async def test_the_reasons_read_skips_cards_and_news_it_does_not_need(env, monkeypatch):
    soon = time.monotonic() + 30
    assert await svc._read_reasons([f.WeeklyMove("AAPL", 0.001, f.SOURCE_FMP)], {"AAPL": 50.0},
                                   _WEEK, soon, "[t]") == ({}, True)
    assert env.n("cards") == 0 and env.n("news") == 0
    out, ok = await svc._read_reasons([f.WeeklyMove("EURUSD", 2.0, f.SOURCE_FMP)], {"EURUSD": 50.0},
                                      _WEEK, soon, "[t]")
    assert ok and out["EURUSD"].articles == [] and env.n("news") == 0     # no window: nothing read

    async def odd_cards(scopes):
        return ["junk"]                                  # a seam answering nonsense: no card

    monkeypatch.setattr(svc, "_read_cards", odd_cards)
    out, ok = await svc._read_reasons([f.WeeklyMove("NVDA", -5.0, f.SOURCE_FMP)], {"NVDA": 50.0},
                                      _WEEK, soon, "[t]")
    assert ok and out["NVDA"].card_text is None and env.n("news") == 1


@pytest.mark.asyncio
async def test_the_last_summary_read_skips_rows_it_cannot_use(monkeypatch):
    good = _baseline_row()
    rows = [{"week_label": None, "facts": good["facts"]},
            {"week_label": _LAST_WEEK, "facts": "junk"},
            {"week_label": _LAST_WEEK, "facts": {"snapshots": {"axes": "junk"}}},
            good]

    async def read(uid, pid, before):
        return [dict(r) for r in rows]

    monkeypatch.setattr(svc, "_read_baseline_rows", read)
    baseline, read_ok, had = await svc._read_baseline(_USER, _PID, _WEEK, "[t]")
    assert read_ok and had and baseline == f.parse_stored(good["facts"]["snapshots"], _LAST_WEEK)


@pytest.mark.asyncio
@pytest.mark.parametrize("leg", ["_read_reasons", "_read_context", "_read_baseline"])
async def test_a_reader_that_raises_costs_only_its_part(env, monkeypatch, leg):
    async def boom(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(svc, leg, boom)
    r = await _generate()
    assert r.status == sch.STATUS_READY
    assert {x.label: x.value for x in _section(r, "movers").rows}["BTCUSD"] == "+10.0%"
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_an_unreadable_snapshot_answer_is_not_known(env):
    env.quality = {"axes": "junk"}
    r = await _generate()
    snap = _section(r, "snapshots")
    assert snap.status == sch.SECTION_UNAVAILABLE and snap.note.startswith("Not known")


@pytest.mark.asyncio
async def test_a_failed_card_read_alone_keeps_the_row_briefly(env):
    env.cards = RuntimeError("supabase down")
    env.news["NVDA"] = []
    env.answers = [{"summary": "", "insight": ["S1", "S3"],
                    "reasons": [{"mover": "M1", "source": "A2", "effect": "up", "reason": _BTC_REASON}]}]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 1      # nothing else fell short
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


class _FakeSupabase:
    """A query chain that answers `data`; every call is recorded."""

    def __init__(self, data):
        self.data, self.calls = data, []

    def __getattr__(self, name):
        def step(*a, **k):
            self.calls.append((name, a, k))
            return self
        return step


def _fake_supabase(monkeypatch, data):
    fake = _FakeSupabase(data)

    async def run(q):
        return SimpleNamespace(data=q.data)

    monkeypatch.setattr(svc, "get_supabase", lambda: fake)
    monkeypatch.setattr(svc, "sb_exec", run)
    return fake


_ERR = svc.DigestLedgerError


@pytest.mark.asyncio
@pytest.mark.parametrize("data, want", [
    ([{"allowed": True, "attempt_id": 5}], svc.AttemptClaim(True, 5)),
    ({"allowed": True, "attempt_id": 5}, svc.AttemptClaim(True, 5)),
    ([{"allowed": False}], svc.AttemptClaim(False)),
    ({"allowed": False, "attempt_id": "junk"}, svc.AttemptClaim(False)),
    (None, _ERR), ("x", _ERR), ([], _ERR), ([{"allowed": True, "attempt_id": 5}] * 2, _ERR),
    ({"allowed": "true", "attempt_id": 5}, _ERR), ({"attempt_id": 5}, _ERR),
    ({"allowed": True}, _ERR), ({"allowed": True, "attempt_id": True}, _ERR),
    ({"allowed": True, "attempt_id": 0}, _ERR), ({"allowed": True, "attempt_id": -3}, _ERR),
    ({"allowed": True, "attempt_id": "5"}, _ERR), ({"allowed": True, "attempt_id": 5.0}, _ERR),
])
async def test_the_attempt_cap_fails_closed_on_any_odd_ledger_answer(monkeypatch, data, want):
    fake = _fake_supabase(monkeypatch, data)
    if want is _ERR:
        with pytest.raises(_ERR):
            await svc._claim_attempt(_USER, _PID, "2026-W50")
    else:
        assert await svc._claim_attempt(_USER, _PID, "2026-W50") == want
    (name, args, _), = [c for c in fake.calls if c[0] == "rpc"]
    assert args[0] == svc.CLAIM_RPC and args[1]["p_week_label"] == "2026-W50"
    assert args[1]["p_max_per_portfolio"] == int(settings.PORTFOLIO_DIGEST_MAX_PER_PORTFOLIO_WEEK)
    assert args[1]["p_max_per_user"] == int(settings.PORTFOLIO_DIGEST_MAX_PER_USER_WEEK)


@pytest.mark.asyncio
async def test_the_row_readers_keep_only_rows(monkeypatch):
    row = {"week_label": "2026-W49", "digest": {}}
    for data, want in ((None, []), ([row, "junk", None, 7, row], [row, row])):
        _fake_supabase(monkeypatch, data)
        assert await svc._read_cache_rows(_USER, _PID) == want
        assert await svc._read_baseline_rows(_USER, _PID, "2026-W50") == want
    _fake_supabase(monkeypatch, None)
    assert await svc._read_entered_source_rows(_PID) == []
    _fake_supabase(monkeypatch, [{"ticker": "AAPL"}])
    assert await svc._read_entered_source_rows(_PID) == [{"ticker": "AAPL"}]


# ── 2026-12-13 sweep, the older plumbing: memory tiers, joins, background tasks, shutdown ─────

class _Clock:
    """`svc.time` for a test: `monotonic()` reads `t`, which only the test moves."""

    def __init__(self, t: float = 1000.0):
        self.t = t

    def monotonic(self) -> float:
        return self.t


def _clock(monkeypatch, t: float = 1000.0) -> _Clock:
    c = _Clock(t)
    monkeypatch.setattr(svc, "time", c)
    return c


@pytest.mark.asyncio
async def test_the_memory_tier_expires_on_time_and_evicts_the_expired_then_the_soonest(env, monkeypatch):
    body = (await _generate()).digest
    svc._reset_for_tests()
    c = _clock(monkeypatch)
    svc._memory_put(("k",), body, ttl=10.0)
    c.t = 1009.5
    assert svc._memory_get(("k",)) is not None
    c.t = 1010.0                                   # gone AT its expiry, and dropped
    assert svc._memory_get(("k",)) is None and ("k",) not in svc._MEMORY
    monkeypatch.setattr(svc, "MEMORY_MAX_ENTRIES", 3)
    svc._MEMORY.clear()
    c.t = 0.0
    for name, ttl in (("a", 5.0), ("b", 4.0), ("c", 50.0)):
        svc._memory_put((name,), body, ttl=ttl)
    c.t = 5.0                                      # "b" expired, "a" expires exactly now
    svc._memory_put(("d",), body, ttl=100.0)
    assert set(svc._MEMORY) == {("c",), ("d",)}    # both expired ones went, nothing else
    svc._memory_put(("e",), body, ttl=30.0)        # under the cap: nothing dropped
    svc._memory_put(("f",), body, ttl=200.0)       # at the cap, none expired: the soonest goes
    assert set(svc._MEMORY) == {("c",), ("d",), ("f",)}


def test_the_move_memo_expires_on_time_keeps_nothing_without_time_and_is_bounded(monkeypatch):
    svc._reset_for_tests()
    c = _clock(monkeypatch)
    k = ("NVDA", "fmp", date(2026, 12, 4), date(2026, 12, 11))
    svc._memo_put(k, 1.5, 10.0)
    c.t = 1009.5
    assert svc._memo_get(k) == 1.5
    c.t = 1010.0
    assert svc._memo_get(k) is svc._MISS and k not in svc._MOVE_MEMO
    for ttl in (0.0, -1.0):
        svc._memo_put(k, 1.5, ttl)
        assert k not in svc._MOVE_MEMO             # no time to keep it: never stored
    svc._memo_put(k, None, 0.5)
    assert svc._memo_get(k) is None                # a kept "no bars" is not a miss
    monkeypatch.setattr(svc, "MOVE_MEMO_MAX", 3)
    svc._MOVE_MEMO.clear()
    c.t = 0.0
    for name, ttl in (("a", 5.0), ("b", 4.0), ("c", 50.0)):
        svc._memo_put((name,), 1.0, ttl)
    c.t = 5.0
    svc._memo_put(("d",), 1.0, 100.0)
    assert set(svc._MOVE_MEMO) == {("c",), ("d",)}
    svc._memo_put(("e",), 1.0, 30.0)
    svc._memo_put(("f",), 1.0, 200.0)
    assert set(svc._MOVE_MEMO) == {("c",), ("d",), ("f",)}
    svc._reset_for_tests()


@pytest.mark.asyncio
async def test_a_coin_chart_answer_of_none_is_no_bars_never_an_outage(monkeypatch):
    fake = _FakeCoinGecko()
    fake.payload = None
    _install_cg(monkeypatch, fake)
    assert await svc._fetch_coingecko_rows(
        "ETHUSD", _WEEK.crypto_start, _WEEK.crypto_end, _NOW.date()) == []


@pytest.mark.asyncio
async def test_exactly_the_minimum_number_of_holdings_is_enough(env):
    env.rows = [dict(r) for r in _ROWS[:f.MIN_HOLDINGS]]
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_NONE
    r = await _generate()
    assert r.status != sch.STATUS_NOT_ENOUGH_DATA and env.n("model") >= 1


@pytest.mark.asyncio
async def test_a_memory_hit_answers_without_reading_the_cache_table(env):
    await _generate()
    reads = env.n("read_cache")
    assert (await svc.PortfolioDigestService().read_digest(_USER, _PID)).status == sch.STATUS_READY
    assert (await _generate()).status == sch.STATUS_READY
    assert env.n("read_cache") == reads and env.n("model") == 1


@pytest.mark.asyncio
async def test_outdated_shows_the_newest_earlier_summary_and_survives_an_odd_week_label(env, monkeypatch):
    await _generate()
    svc._MEMORY.clear()
    newest = dict(env.cache_rows[0])
    env.cache_rows = [newest, dict(newest, week_label="2026-W48")]     # newest first, as read
    later = datetime(2026, 12, 19, 9, 0, tzinfo=ET)
    monkeypatch.setattr(svc, "_now", lambda: later)
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_OUTDATED and r.week.label == _WEEK.label
    env.cache_rows = [dict(newest, week_label="2026-Wxx")]
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_OUTDATED and r.stale_reason == sch.STALE_NEW_WEEK
    assert r.week is not None and r.week.label == f.covered_week(later).label


@pytest.mark.asyncio
async def test_a_second_post_joins_the_running_generation_without_reading_the_cache(env):
    env.model_delay = 0.2
    first = asyncio.ensure_future(svc.PortfolioDigestService().generate_digest(_USER, _PID))
    await asyncio.sleep(0.05)
    reads = env.n("read_cache")
    second = await svc.PortfolioDigestService().generate_digest(_USER, _PID)
    assert env.n("read_cache") == reads and env.n("model") == 1
    assert (await first).status == second.status == sch.STATUS_READY
    await _drain()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"week_label": _LAST_WEEK}, {"digest": {"junk": 1}}])
async def test_post_never_serves_a_row_that_is_not_this_weeks_readable_digest(env, change):
    await _generate()
    svc._MEMORY.clear()
    env.cache_rows = [dict(env.cache_rows[0], **change)]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2


@pytest.mark.asyncio
async def test_a_cancelled_moves_step_costs_only_the_movers_part(env, monkeypatch):
    async def cancelled(*a, **k):
        raise asyncio.CancelledError()

    monkeypatch.setattr(svc, "_weekly_moves", cancelled)
    r = await _generate()
    assert r.status == sch.STATUS_READY
    assert _section(r, sch.SECTION_MOVERS).status == sch.SECTION_UNAVAILABLE
    assert _section(r, sch.SECTION_SNAPSHOTS).status == sch.SECTION_OK
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


def _left_after(monkeypatch, clock, target, left):
    """Wrap facts module function `target` so the clock reads `left` seconds before the
    deadline (start 1000.0 + the settings' deadline) once it has run."""
    holder = svc.facts_mod if target == "build_facts" else svc.sentences_mod
    real = getattr(holder, target)

    def wrapped(*a, **k):
        out = real(*a, **k)
        clock.t = 1000.0 + float(settings.PORTFOLIO_DIGEST_DEADLINE_SECONDS) - left
        return out

    monkeypatch.setattr(holder, target, wrapped)


@pytest.mark.asyncio
async def test_too_little_time_after_the_facts_is_unavailable_and_costs_no_attempt(env, monkeypatch):
    c = _clock(monkeypatch)
    _left_after(monkeypatch, c, "build_facts", svc.LLM_MIN_SECONDS - 0.5)
    r = await _generate()
    assert r.status == sch.STATUS_UNAVAILABLE and env.n("model") == 0
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_VOID)]


@pytest.mark.asyncio
async def test_exactly_the_minimum_time_left_still_writes(env, monkeypatch):
    """The minimum is one model call for the writer plus the grounding judge's hold (its
    minimum and a margin)."""
    c = _clock(monkeypatch)
    _left_after(monkeypatch, c, "build_facts", 2 * svc.LLM_MIN_SECONDS + svc.JUDGE_MARGIN_SECONDS)
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 1 and env.n("judge") == 1
    assert _section(r, "movers").text == _SUMMARY


@pytest.mark.asyncio
async def test_time_running_out_before_the_first_call_degrades_without_a_call(env, monkeypatch):
    c = _clock(monkeypatch)
    _left_after(monkeypatch, c, "build_catalogue", svc.LLM_MIN_SECONDS - 0.5)
    r = await _generate()
    assert r.status == sch.STATUS_DEGRADED and env.n("model") == 0
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_DEGRADED)]


@pytest.mark.asyncio
async def test_a_finished_generation_frees_only_its_own_key_and_logs_only_a_real_failure(caplog):
    svc._reset_for_tests()
    caplog.set_level(logging.WARNING)
    key = ("u", "p", "w", "h")

    async def ok():
        return "fine"

    async def bad():
        raise RuntimeError("boom")

    async def hang():
        await asyncio.sleep(10)

    t = svc._spawn_generation(key, ok())
    newer = asyncio.ensure_future(asyncio.sleep(0))          # a newer generation, same key
    svc._INFLIGHT[key] = newer
    await t
    await asyncio.sleep(0)
    assert svc._INFLIGHT.get(key) is newer and t not in svc._GENERATIONS
    assert not caplog.records
    svc._INFLIGHT.clear()
    t = svc._spawn_generation(key, bad())
    await asyncio.gather(t, return_exceptions=True)
    await asyncio.sleep(0)
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert key not in svc._INFLIGHT and len(errors) == 1 and "RuntimeError: boom" in errors[0]
    caplog.clear()
    t = svc._spawn_generation(key, hang())
    await asyncio.sleep(0)
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    await asyncio.sleep(0)
    assert key not in svc._INFLIGHT and not caplog.records   # a cancel is no error
    await newer
    svc._reset_for_tests()


@pytest.mark.asyncio
async def test_a_background_write_logs_a_cancel_as_a_warning_and_a_raise_as_an_error(caplog):
    svc._reset_for_tests()
    caplog.set_level(logging.WARNING)

    async def ok():
        return 1

    async def bad():
        raise RuntimeError("write down")

    async def hang():
        await asyncio.sleep(10)

    t = svc._spawn_background(ok(), "w-ok")
    await t
    await asyncio.sleep(0)
    assert not caplog.records and t not in svc._BACKGROUND
    t = svc._spawn_background(bad(), "w-bad")
    await asyncio.gather(t, return_exceptions=True)
    await asyncio.sleep(0)
    assert [(r.levelno, "(w-bad): RuntimeError: write down" in r.getMessage())
            for r in caplog.records] == [(logging.ERROR, True)]
    caplog.clear()
    t = svc._spawn_background(hang(), "w-hang")
    await asyncio.sleep(0)
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    await asyncio.sleep(0)
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.WARNING, "[portfolio_digest] background write cancelled: w-hang")]
    svc._reset_for_tests()


@pytest.mark.asyncio
async def test_a_cancelled_caller_stays_cancelled_and_the_generation_runs_on():
    svc._reset_for_tests()
    gate = asyncio.Event()

    async def slow():
        await gate.wait()
        return svc.status_response(sch.STATUS_READY, _PID)

    task = svc._spawn_generation(("u", "p", "w", "h"), slow())
    waiter = asyncio.ensure_future(svc._await_generation(task, _PID, _WEEK, time.monotonic() + 30))
    await asyncio.sleep(0.01)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert not task.done()
    gate.set()
    assert (await task).status == sch.STATUS_READY
    # Both cancelled in one step (a shutdown that also ends the request): the caller's own
    # cancel wins — it is never turned into an "unavailable" answer.
    task = svc._spawn_generation(("u", "p", "w", "h2"), slow())
    gate.clear()
    waiter = asyncio.ensure_future(svc._await_generation(task, _PID, _WEEK, time.monotonic() + 30))
    await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.sleep(0)
    assert task.cancelled()
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    svc._reset_for_tests()


@pytest.mark.asyncio
async def test_no_attempt_id_writes_no_ledger_outcome(env):
    await svc._finish_attempt_safely(_USER, None, svc.OUTCOME_READY, "ctx")
    assert env.n("finish") == 0


@pytest.mark.asyncio
async def test_a_weekly_move_with_no_session_reads_nothing(env, monkeypatch):
    monkeypatch.setattr(f, "move_window", lambda route, week: None)
    m = await svc._weekly_move("NVDA", _WEEK, _NOW.date(), 100.0, time.monotonic() + 30)
    assert m.change_pct is None and m.reason == f.REASON_NO_SESSION and env.n("fmp") == 0


@pytest.mark.asyncio
async def test_weekly_move_sources_memo_and_time_edges(env, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    today = _NOW.date()
    c = _clock(monkeypatch)
    nvda = await svc._weekly_move("NVDA", _WEEK, today, 100.0, c.t + 30)
    btc = await svc._weekly_move("BTCUSD", _WEEK, today, 100.0, c.t + 30)
    assert (nvda.source, btc.source) == (f.SOURCE_FMP, f.SOURCE_COINGECKO)
    route = f.price_route("NVDA")
    key = ("NVDA", route, *f.move_window(route, _WEEK))
    assert svc._MOVE_MEMO[key][0] == c.t + 100.0      # a figure is kept for the figure's time
    svc._memo_put(key, None, 50.0)                    # a kept "no bars"
    reads = env.n("fmp")
    m = await svc._weekly_move("NVDA", _WEEK, today, 100.0, c.t + 30)
    assert m.reason == f.REASON_NO_BARS and env.n("fmp") == reads
    svc._MOVE_MEMO.clear()
    for deadline in (c.t, c.t - 1.0):                 # no time at all: no read, no warning
        m = await svc._weekly_move("NVDA", _WEEK, today, 100.0, deadline)
        assert m.reason == f.REASON_READ_FAILED and env.n("fmp") == reads
    assert not caplog.records


@pytest.mark.asyncio
async def test_one_symbols_failed_move_read_is_not_known_and_the_rest_are_kept(env, monkeypatch):
    real = svc._weekly_move

    async def flaky(sym, *a):
        if sym == "AAPL":
            raise RuntimeError("socket closed")
        return await real(sym, *a)

    monkeypatch.setattr(svc, "_weekly_move", flaky)
    moves = await svc._weekly_moves(["NVDA", "AAPL"], _WEEK, _NOW, _NOW.date(), time.monotonic() + 30)
    assert all(isinstance(m, f.WeeklyMove) for m in moves)
    assert moves[0].change_pct is not None and moves[1].reason == f.REASON_READ_FAILED


def test_insight_picks_take_odd_items_as_unknown_and_allow_exactly_the_maximum():
    cat = tuple(sent.Sentence(f"S{i}", sent.KIND_CHANGE, "health", f"Line {i}.")
                for i in range(1, svc.MAX_PICKS + 2))
    ids = [s.id for s in cat]
    assert svc._validate_insight(ids[:svc.MAX_PICKS], cat) == (ids[:svc.MAX_PICKS], [])
    assert [p.rule for p in svc._validate_insight(ids, cat)[1]] == ["too_many"]
    picks, problems = svc._validate_insight([["S1"], {"S2": 1}, 5], cat)
    assert picks is None and [p.rule for p in problems] == ["unknown_id"] * 3


def test_an_unhashable_mover_id_is_unknown_never_a_crash(env):
    facts = _env_facts(env)
    movers = facts.movers_to_pick
    odd = [{"mover": ["M1"], "source": "A2", "effect": "up", "reason": _BTC_REASON},
           {"mover": {"M2": 1}, "source": "U1", "effect": "down", "reason": _NVDA_REASON}]
    for settled in (None, {"M1"}):
        picks, problems, _ = svc._validate_reasons(odd, movers, facts, settled)
        assert picks is None and {p.rule for p in problems} >= {"unknown_mover"}


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [None, {"text": None}, {"text": 7}, "junk"])
async def test_an_odd_model_response_is_unreadable_then_re_asked(env, monkeypatch, first):
    async def model(prompt):
        env.hit("model", prompt)
        if env.n("model") == 1:
            return first
        return {"text": json.dumps(_GOOD)}

    monkeypatch.setattr(svc, "_call_model", model)
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2


def test_assemble_reads_missing_or_odd_answer_fields_as_empty(env):
    facts = _env_facts(env)
    cat = sent.build_catalogue(facts)
    odd = svc._assemble(facts, cat, {"reasons": None, "summary": 7, "insight": None}, _NOW)
    empty = svc._assemble(facts, cat, {}, _NOW)
    assert odd.model_dump() == empty.model_dump()
    assert next(s for s in odd.sections if s.key == sch.SECTION_MOVERS).text == ""


@pytest.mark.asyncio
async def test_shutdown_waits_for_the_ledger_write_a_cancelled_generation_hands_off(env, monkeypatch):
    env.model_delay = 30.0

    async def slow_finish(uid, attempt_id, outcome):
        await asyncio.sleep(0.05)
        env.hit("finish", uid, attempt_id, outcome)

    monkeypatch.setattr(svc, "_finish_attempt", slow_finish)
    gen = asyncio.ensure_future(svc.PortfolioDigestService().generate_digest(_USER, _PID))
    await asyncio.sleep(0.1)
    await svc.shutdown_digest_generations(timeout=2.0)
    await gen
    assert env.calls.get("finish") == [(_USER, 7, svc.OUTCOME_DEGRADED)]
    assert not [t for t in svc._BACKGROUND if not t.done()]


def test_the_service_is_one_shared_instance(monkeypatch):
    monkeypatch.setattr(svc, "_service", None)
    a = svc.get_portfolio_digest_service()
    assert isinstance(a, svc.PortfolioDigestService) and svc.get_portfolio_digest_service() is a


# ── The grounding judge (owner 2026-12-13: "yes. i think we should"; "Same model, Flash-Lite") ──

def _row(r, ticker):
    return next(x for x in _section(r, "movers").rows if x.label == ticker)


@pytest.mark.asyncio
async def test_the_judge_reads_every_written_line_beside_its_own_sources_and_keeps_what_it_confirms(env, caplog):
    caplog.set_level(logging.INFO)
    r = await _generate()
    msgs = [x.getMessage() for x in caplog.records]
    assert any("judged 3 written line(s), all supported" in m for m in msgs)
    assert not any("JUDGE_REFUSED" in m or "JUDGE_UNAVAILABLE" in m for m in msgs)
    assert r.status == sch.STATUS_READY and env.n("judge") == 1 and env.n("model") == 1
    lines = {ln["id"]: ln for ln in _judge_data(env.calls["judge"][0][0])["lines"]}
    assert list(lines) == ["M1", "M2", "SUMMARY"]
    assert lines["M2"]["line"] == _NVDA_REASON and lines["M2"]["evidence"] == [_CARD_TEXT]
    assert lines["SUMMARY"]["line"] == _SUMMARY
    prompt = env.calls["judge"][0][0]
    assert not any(text in prompt for text in _SENTENCES.values())   # code's sentences: never judged
    assert _row(r, "NVDA").detail == _NVDA_REASON and _row(r, "BTCUSD").detail == _BTC_REASON
    assert _section(r, "movers").text == _SUMMARY
    assert _row_life(env) == svc.CACHE_ROW_DAYS * 86400


@pytest.mark.asyncio
async def test_a_line_the_judge_refuses_is_not_shown_and_is_kept_for_the_week(env, caplog):
    caplog.set_level(logging.INFO)
    env.judge = {"M2": False}
    r = await _generate()
    assert r.status == sch.STATUS_READY
    assert _row(r, "NVDA").detail is None                  # no line — never "No news found"
    assert _row(r, "BTCUSD").detail == _BTC_REASON and _section(r, "movers").text == _SUMMARY
    assert _section(r, "movers").ai_label == f.AI_LABEL
    assert _row_life(env) == svc.CACHE_ROW_DAYS * 86400     # a verdict, not an outage
    logs = [x.getMessage() for x in caplog.records if "JUDGE_REFUSED" in x.getMessage()]
    assert len(logs) == 1 and "['NVDA']" in logs[0] and "summary=False" in logs[0]
    assert not any(_NVDA_REASON in x.getMessage() or _CARD_TEXT in x.getMessage()
                   for x in caplog.records)


@pytest.mark.asyncio
async def test_a_refused_summary_is_not_shown_and_the_label_follows_the_lines_left(env, caplog):
    env.judge = {"SUMMARY": False}
    r = await _generate()
    assert _section(r, "movers").text == "" and _section(r, "movers").ai_label == f.AI_LABEL
    logs = [x.getMessage() for x in caplog.records if "JUDGE_REFUSED" in x.getMessage()]
    assert len(logs) == 1 and "reasons=[] summary=True" in logs[0]
    svc._reset_for_tests()
    env.cache_rows = []
    env.judge = {"SUMMARY": False, "M1": False, "M2": False}
    r = await _generate()
    movers = _section(r, "movers")
    assert movers.text == "" and movers.ai_label is None
    assert all(x.detail is None for x in movers.rows if x.label in ("NVDA", "BTCUSD"))
    assert _section(r, "snapshots").text == _INSIGHT_TEXT    # the Snapshot part is not the judge's


@pytest.mark.asyncio
@pytest.mark.parametrize("judge", [
    RuntimeError("quota"),
    "not json",
    json.dumps({"verdicts": []}),
    json.dumps({"verdicts": [{"id": "M1", "supported": True}, {"id": "M2", "supported": True}]}),
    json.dumps({"verdicts": [{"id": i, "supported": True} for i in ("M1", "M2", "SUMMARY", "M3")]}),
    json.dumps({"verdicts": [{"id": i, "supported": 1} for i in ("M1", "M2", "SUMMARY")]}),
    json.dumps(["M1", "M2", "SUMMARY"]),
])
async def test_no_readable_verdict_shows_no_written_line_and_keeps_the_digest_an_hour(env, caplog, judge):
    env.judge = judge
    r = await _generate()
    assert r.status == sch.STATUS_READY
    movers = _section(r, "movers")
    assert movers.text == "" and movers.ai_label is None
    assert _row(r, "NVDA").detail is None and _row(r, "BTCUSD").detail is None
    assert _section(r, "snapshots").text == _INSIGHT_TEXT
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS
    assert env.calls["finish"] == [(_USER, 7, svc.OUTCOME_READY)]
    assert any("JUDGE_UNAVAILABLE" in x.getMessage() for x in caplog.records)


@pytest.mark.asyncio
async def test_an_odd_judge_response_is_no_verdict(env, monkeypatch):
    for response in (None, {"text": None}, {"text": 7}, "junk"):
        svc._reset_for_tests()
        env.cache_rows = []

        async def judge(prompt, response=response):
            env.hit("judge", prompt)
            return response

        monkeypatch.setattr(svc, "_call_judge", judge)
        r = await _generate()
        assert r.status == sch.STATUS_READY and _section(r, "movers").text == ""
        assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


@pytest.mark.asyncio
async def test_no_time_for_the_judge_shows_no_written_line(env, monkeypatch, caplog):
    real = svc._remaining
    monkeypatch.setattr(svc, "_remaining", lambda d: real(d) if env.n("model") == 0 else 0.0)
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("judge") == 0
    assert _section(r, "movers").text == "" and _row(r, "NVDA").detail is None
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS
    assert any("JUDGE_UNAVAILABLE (no time" in x.getMessage() for x in caplog.records)


@pytest.mark.asyncio
async def test_switched_off_or_nothing_written_there_is_no_judge_call(env, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_JUDGE_ENABLED", False)
    env.judge = RuntimeError("never called")
    r = await _generate()
    assert env.n("judge") == 0 and _section(r, "movers").text == _SUMMARY
    assert _row(r, "NVDA").detail == _NVDA_REASON
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_JUDGE_ENABLED", True)
    svc._reset_for_tests()
    env.cache_rows = []
    env.answers = [_answer(summary="", reasons=[{"mover": "M1", "source": ""},
                                                {"mover": "M2", "source": ""}])]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("judge") == 0
    assert _row_life(env) == svc.CACHE_ROW_DAYS * 86400


@pytest.mark.asyncio
@pytest.mark.parametrize("judge_on, target, status, calls", [
    (True, "build_facts", sch.STATUS_UNAVAILABLE, 0),
    (False, "build_facts", sch.STATUS_READY, 1),
    (True, "build_catalogue", sch.STATUS_DEGRADED, 0),
    (False, "build_catalogue", sch.STATUS_READY, 1),
])
async def test_the_writer_leaves_the_judge_its_minimum(env, monkeypatch, judge_on, target,
                                                       status, calls):
    """With the judge on, a digest starts only with time for two calls, and the writer's call
    never starts unless one call's minimum is still left for the judge after it."""
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_JUDGE_ENABLED", judge_on)
    c = _clock(monkeypatch)
    _left_after(monkeypatch, c, target, 2 * svc.LLM_MIN_SECONDS - 0.5)
    r = await _generate()
    assert (r.status, env.n("model")) == (status, calls)


def test_the_judge_reserve(env, monkeypatch):
    hold = svc.LLM_MIN_SECONDS + svc.JUDGE_MARGIN_SECONDS
    assert svc.JUDGE_MARGIN_SECONDS > 0                  # a writer cut at its timeout leaves it
    facts = _env_facts(env)
    assert svc._judge_reserve(facts) == hold == svc._judge_hold_seconds()
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_JUDGE_ENABLED", False)
    assert svc._judge_reserve(facts) == 0.0 == svc._judge_hold_seconds()
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_JUDGE_ENABLED", True)
    quiet = SimpleNamespace(movers_to_pick=(), has_summary_input=False)
    assert svc._judge_reserve(quiet) == 0.0
    assert svc._judge_reserve(SimpleNamespace(movers_to_pick=(), has_summary_input=True)) == hold
    assert svc._judge_reserve(SimpleNamespace(movers_to_pick=("M1",), has_summary_input=False)) == hold


def test_taking_lines_out_never_touches_the_others():
    answer = {"summary": "S.", "insight": ["S1"], "reasons": {"M1": "a.", "M2": "b.", "M3": ""}}
    out = svc._without(answer, {"M2", "SUMMARY", "M9"})
    assert out == {"summary": "", "insight": ["S1"], "reasons": {"M1": "a.", "M2": None, "M3": ""}}
    assert answer["reasons"]["M2"] == "b." and answer["summary"] == "S."      # a copy
    assert svc._without({"summary": "S.", "reasons": None}, {"M1"}) == {"summary": "S.", "reasons": {}}


@pytest.mark.asyncio
async def test_the_judge_call_uses_its_own_model_setting_tag_and_no_cache(monkeypatch):
    seen = {}

    class _Client:
        async def generate_json(self, prompt, **kw):
            seen.update(kw, prompt=prompt)
            return {"text": "{}"}

    import app.integrations.gemini as gem
    monkeypatch.setattr(gem, "get_gemini_client", lambda: _Client())
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_JUDGE_MODEL", "judge-model-x")
    await svc._call_judge("P")
    assert seen["prompt"] == "P" and seen["model_name"] == "judge-model-x"
    assert seen["temperature"] == 0.0 and seen["cache"] is False
    assert seen["usage_tag"] == "portfolio_digest_judge" != svc.USAGE_TAG
    assert seen["system_instruction"] == svc.judge_mod.JUDGE_SYSTEM_INSTRUCTION
    assert seen["response_schema"] == svc.judge_mod.JUDGE_SCHEMA
    assert seen["thinking_budget"] == svc.LLM_THINKING_BUDGET


def test_the_judge_is_on_with_the_owners_model_and_in_the_digest_version():
    from app.config import Settings

    fields = Settings.model_fields
    assert fields["PORTFOLIO_DIGEST_JUDGE_ENABLED"].default is True
    assert fields["PORTFOLIO_DIGEST_JUDGE_MODEL"].default == "gemini-3.5-flash-lite"
    assert svc.DIGEST_VERSION.endswith(f".j{svc.judge_mod.JUDGE_VERSION}")
    assert svc.judge_mod.JUDGE_VERSION == 2              # review 2026-12-13: labelled evidence
    assert svc.UNJUDGED_DIGEST_VERSION.endswith(".j0")
    assert svc.UNJUDGED_DIGEST_VERSION[:-3] == svc.DIGEST_VERSION[:-3]


@pytest.mark.asyncio
async def test_exactly_the_minimum_time_left_still_runs_the_judge(env, monkeypatch):
    real = svc._remaining
    monkeypatch.setattr(svc, "_remaining",
                        lambda d: real(d) if env.n("model") == 0 else svc.LLM_MIN_SECONDS)
    r = await _generate()
    assert env.n("judge") == 1 and _section(r, "movers").text == _SUMMARY
    assert _row_life(env) == svc.CACHE_ROW_DAYS * 86400


@pytest.mark.asyncio
async def test_a_judge_that_overruns_its_time_is_cut_off_and_shows_no_written_line(env, monkeypatch,
                                                                                    caplog):
    real = svc._remaining
    monkeypatch.setattr(svc, "LLM_MIN_SECONDS", 0.01)
    monkeypatch.setattr(svc, "_remaining", lambda d: real(d) if env.n("model") == 0 else 0.05)

    async def slow(prompt):
        env.hit("judge", prompt)
        await asyncio.sleep(2.0)
        return {"text": json.dumps({"verdicts": [
            {"id": i, "supported": True} for i in ("M1", "M2", "SUMMARY")]})}

    monkeypatch.setattr(svc, "_call_judge", slow)
    started = time.monotonic()
    r = await _generate()
    assert time.monotonic() - started < 1.5
    assert _section(r, "movers").text == "" and _row(r, "NVDA").detail is None
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS
    assert any("JUDGE_UNAVAILABLE (TimeoutError" in x.getMessage() for x in caplog.records)



# ── Review 2026-12-13 of the grounding judge: its time, the version, the evidence ──

class _AsyncioSpy:
    """The service's `asyncio`, recording each `wait_for` timeout by the awaited coroutine's
    name (the test env's fakes are `model` and `judge`)."""

    def __init__(self):
        self.timeouts = []

    def __getattr__(self, name):
        return getattr(asyncio, name)

    async def wait_for(self, aw, timeout):
        self.timeouts.append((getattr(getattr(aw, "cr_code", None), "co_name", "?"), timeout))
        return await asyncio.wait_for(aw, timeout)


@pytest.mark.asyncio
async def test_the_first_call_may_use_all_the_time_and_the_re_ask_leaves_the_judge_its_hold(
        env, monkeypatch):
    spy = _AsyncioSpy()
    monkeypatch.setattr(svc, "asyncio", spy)
    monkeypatch.setattr(svc, "_remaining", lambda d: 20.0)
    env.answers = [_answer(insight=["S9"]), _answer()]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2 and env.n("judge") == 1
    hold = svc._judge_hold_seconds()
    assert [t for t in spy.timeouts if t[0] in ("model", "judge")] == [
        ("model", 20.0), ("model", 20.0 - hold), ("judge", 20.0)]


@pytest.mark.asyncio
async def test_a_first_answer_that_comes_back_late_leaves_a_partial_digest_never_a_lost_one(
        env, monkeypatch, caplog):
    """Review 2026-12-13: the first call used to be cut off at the judge's hold, and a slow but
    good answer became a lost (degraded) digest. Now it may run on; the judge then has no time,
    fails closed, and the digest is partial."""
    real = svc._remaining
    left_after_model = svc.LLM_MIN_SECONDS - 1.0
    monkeypatch.setattr(svc, "_remaining",
                        lambda d: real(d) if env.n("model") == 0 else left_after_model)
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 1 and env.n("judge") == 0
    assert _section(r, "movers").text == "" and _row(r, "NVDA").detail is None
    assert _section(r, "snapshots").text == _INSIGHT_TEXT
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS
    assert any("JUDGE_UNAVAILABLE (no time" in x.getMessage() for x in caplog.records)


@pytest.mark.asyncio
async def test_a_re_ask_too_close_to_the_judges_hold_is_skipped_and_the_judge_still_runs(
        env, monkeypatch, caplog):
    real = svc._remaining
    hold = svc._judge_hold_seconds()
    left_after_model = svc.LLM_MIN_SECONDS + hold - 0.5
    monkeypatch.setattr(svc, "_remaining",
                        lambda d: real(d) if env.n("model") == 0 else left_after_model)
    env.answers = [_answer(insight=["S9"]), _answer()]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 1 and env.n("judge") == 1
    assert _section(r, "movers").text == _SUMMARY and _row(r, "NVDA").detail == _NVDA_REASON
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS            # the re-ask did not run
    msgs = [x.getMessage() for x in caplog.records]
    assert any(f"re-ask skipped — {left_after_model:.1f} s left ({hold:.1f} s held for the "
               "fact-check)" in m for m in msgs)


@pytest.mark.asyncio
async def test_a_judge_with_less_than_its_minimum_is_not_started(env, monkeypatch, caplog):
    real = svc._remaining
    monkeypatch.setattr(svc, "_remaining",
                        lambda d: real(d) if env.n("model") == 0 else svc.LLM_MIN_SECONDS - 0.5)
    r = await _generate()
    assert env.n("judge") == 0 and _section(r, "movers").text == ""
    assert any("JUDGE_UNAVAILABLE (no time" in x.getMessage() for x in caplog.records)


@pytest.mark.asyncio
async def test_a_re_ask_cut_off_at_its_timeout_still_leaves_the_judge_time_on_a_real_clock(
        env, monkeypatch):
    """Review 2026-12-13 (the starved judge): a re-ask that runs to its own timeout must leave
    the judge its minimum on a REAL clock, so the first answer's accepted lines are judged and
    shown, not all dropped."""
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_DEADLINE_SECONDS", 3.0)
    monkeypatch.setattr(svc, "LLM_MIN_SECONDS", 0.3)
    monkeypatch.setattr(svc, "JUDGE_MARGIN_SECONDS", 0.2)
    monkeypatch.setattr(svc, "FACTS_BUDGET_SECONDS", 0.5)
    first = env.answers[0] if env.answers else _answer()
    env.answers = [_answer(insight=["S9"]), first]
    fake = svc._call_model

    async def slow_re_ask(prompt):
        if env.n("model") >= 1:
            env.hit("model", prompt)
            await asyncio.sleep(10.0)
        return await fake(prompt)

    monkeypatch.setattr(svc, "_call_model", slow_re_ask)
    started = time.monotonic()
    r = await _generate()
    assert time.monotonic() - started < 3.0 + svc.JOIN_GRACE_SECONDS
    assert r.status == sch.STATUS_READY and env.n("model") == 2 and env.n("judge") == 1
    assert _section(r, "movers").text == _SUMMARY and _row(r, "NVDA").detail == _NVDA_REASON
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS


def test_the_facts_leave_the_writer_two_calls_and_the_judge_its_hold(monkeypatch):
    c = _clock(monkeypatch)
    hold = svc.LLM_MIN_SECONDS + svc.JUDGE_MARGIN_SECONDS
    assert svc._facts_deadline(c.t + 100.0) == c.t + svc.FACTS_BUDGET_SECONDS
    assert svc._facts_deadline(c.t + 40.0) == c.t + 40.0 - 2 * svc.LLM_MIN_SECONDS - hold
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_JUDGE_ENABLED", False)
    assert svc._facts_deadline(c.t + 40.0) == c.t + 40.0 - 2 * svc.LLM_MIN_SECONDS


@pytest.mark.asyncio
async def test_a_digest_built_with_the_judge_off_is_never_served_as_judged(env, monkeypatch):
    """Review 2026-12-13: built while the switch is off, a digest is saved as unjudged; it is
    served while the switch stays off and reads "outdated" (rebuilt on a tap) once it is on."""
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_JUDGE_ENABLED", False)
    await _generate()
    assert env.n("judge") == 0
    assert env.cache_rows[0]["digest_version"] == svc.UNJUDGED_DIGEST_VERSION != svc.DIGEST_VERSION
    svc._MEMORY.clear()
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status == sch.STATUS_READY                       # still off: served
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_JUDGE_ENABLED", True)
    svc._MEMORY.clear()
    r = await svc.PortfolioDigestService().read_digest(_USER, _PID)
    assert r.status != sch.STATUS_READY                       # on: never served as judged
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 2 and env.n("judge") == 1
    assert env.cache_rows[0]["digest_version"] == svc.DIGEST_VERSION


@pytest.mark.asyncio
async def test_a_judged_digest_stays_served_when_the_judge_is_switched_off(env, monkeypatch):
    await _generate()
    assert env.cache_rows[0]["digest_version"] == svc.DIGEST_VERSION
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_JUDGE_ENABLED", False)
    assert svc._readable_versions() == (svc.DIGEST_VERSION, svc.UNJUDGED_DIGEST_VERSION)
    svc._MEMORY.clear()
    assert (await svc.PortfolioDigestService().read_digest(_USER, _PID)).status == sch.STATUS_READY
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 1      # served, not rebuilt



# ── Owner 2026-12-13: "we can have 2-3 sentences or even 4 if need" ──

def test_the_task_asks_for_two_or_three_summary_sentences_four_at_most():
    task = svc._DIGEST_TASK
    assert svc.PROMPT_VERSION == 15
    assert "two or three short sentences, four at most" in task
    assert f"at most {svc.writing_mod.SUMMARY_MAX_CHARS} characters" in task
    assert "one or two short sentences" not in task and "280" not in task
    assert svc._DIGEST_TASK in svc._SYSTEM_INSTRUCTION


@pytest.mark.asyncio
async def test_a_three_sentence_summary_passes_the_real_checks_and_is_shown_whole(env):
    three = "Bitcoin rose as ETF inflows jumped. NVDA fell after a supplier warning. AAPL rose."
    env.answers = [_answer(summary=three)]
    r = await _generate()
    assert r.status == sch.STATUS_READY and env.n("model") == 1
    assert _section(r, "movers").text == three


@pytest.mark.asyncio
async def test_a_five_sentence_summary_is_re_asked_with_the_four_sentence_hint(env):
    five = ("Bitcoin rose as ETF inflows jumped. NVDA fell after a supplier warning. AAPL rose. "
            "Bitcoin rose. NVDA fell.")
    env.answers = [_answer(summary=five), _answer()]
    r = await _generate()
    assert env.n("model") == 2
    assert "at most four for the summary" in env.calls["model"][1][0]
    assert _section(r, "movers").text == _SUMMARY


# ── build_scheduled: the Saturday job's write (owner 2026-12-13: "Saturday morning, no button") ──

_SINCE = datetime(2026, 12, 12, 7, 0, tzinfo=ET)      # the run's start (the env's clock is 10:00)


def _slow_lead(monkeypatch, seconds, status=sch.STATUS_READY):
    async def lead(self, key, user_id, portfolio_id, week, now, hhash, deadline):
        await asyncio.sleep(seconds)
        return svc.status_response(status, portfolio_id, week=week)

    monkeypatch.setattr(svc.PortfolioDigestService, "_lead", lead)


@pytest.mark.asyncio
async def test_the_scheduled_build_waits_past_the_request_deadline_where_a_tap_does_not(env, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(svc, "JOIN_GRACE_SECONDS", 0.05)
    _slow_lead(monkeypatch, 0.4)
    tap = await svc.PortfolioDigestService().generate_digest(_USER, _PID)
    assert tap.status == sch.STATUS_GENERATING
    await _drain()
    svc._reset_for_tests()
    scheduled = await svc.PortfolioDigestService().build_scheduled(_USER, _PID, tried_since=_SINCE)
    assert scheduled.status == sch.STATUS_READY
    await _drain()


@pytest.mark.asyncio
async def test_the_scheduled_wait_is_bounded_and_the_write_keeps_going(env, monkeypatch):
    monkeypatch.setattr(svc, "SCHEDULED_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(svc, "JOIN_GRACE_SECONDS", 0.05)
    _slow_lead(monkeypatch, 0.4)
    r = await svc.PortfolioDigestService().build_scheduled(_USER, _PID, tried_since=_SINCE)
    assert r.status == sch.STATUS_GENERATING
    assert svc._INFLIGHT, "the write must keep going after the job stops waiting"
    await _drain()


@pytest.mark.asyncio
async def test_the_scheduled_build_takes_the_taps_path_caps_and_cache_included(env):
    first = await svc.PortfolioDigestService().build_scheduled(_USER, _PID, tried_since=_SINCE)
    await _drain()
    assert first.status == sch.STATUS_READY
    assert env.n("claim") == 1 and env.n("model") == 1
    again = await svc.PortfolioDigestService().build_scheduled(_USER, _PID, tried_since=_SINCE)
    assert again.status == sch.STATUS_READY
    assert env.n("claim") == 1 and env.n("model") == 1, "a saved summary is free: no claim, no model"


@pytest.mark.asyncio
async def test_the_scheduled_build_skips_a_portfolio_with_too_few_holdings(env):
    env.rows = env.rows[:1]
    r = await svc.PortfolioDigestService().build_scheduled(_USER, _PID, tried_since=_SINCE)
    assert r.status == sch.STATUS_NOT_ENOUGH_DATA
    assert env.n("claim") == 0 and env.n("model") == 0


# ── the job's checks before any claim (review 2026-12-14: a Saturday retry never pays again) ──


@pytest.mark.asyncio
async def test_a_scheduled_build_never_claims_past_a_cache_it_could_not_read(env, caplog):
    env.cache_read_error = RuntimeError("supabase down")
    r = await svc.PortfolioDigestService().build_scheduled(_USER, _PID, tried_since=_SINCE)
    assert r.status == sch.STATUS_UNAVAILABLE, "a retry outcome: the summary may already be saved"
    assert env.n("claim") == 0 and env.n("tried") == 0 and env.n("insights") == 0
    assert env.n("model") == 0
    assert "scheduled cache read failed" in caplog.text and _PID in caplog.text


@pytest.mark.asyncio
async def test_a_scheduled_build_already_tried_this_morning_claims_and_writes_nothing(env, caplog):
    caplog.set_level(logging.INFO, logger=svc.__name__)
    env.tried = True
    r = await svc.PortfolioDigestService().build_scheduled(_USER, _PID, tried_since=_SINCE)
    await _drain()
    assert isinstance(r, svc.ScheduledSkipResponse) and r.job_outcome == "already_tried"
    assert env.n("claim") == 0 and env.n("insights") == 0 and env.n("model") == 0
    assert env.n("write_cache") == 0 and env.n("finish") == 0
    assert env.calls["tried"] == [(_USER, _PID, _WEEK.label, _SINCE)]
    assert "already tried since" in caplog.text


@pytest.mark.asyncio
async def test_the_skip_is_a_plain_public_body_ios_could_decode(env):
    env.tried = True
    r = await svc.PortfolioDigestService().build_scheduled(_USER, _PID, tried_since=_SINCE)
    assert r.status in sch.DIGEST_STATUSES and r.status == sch.STATUS_NONE
    dumped = r.model_dump()
    assert "job_outcome" not in dumped and "job_outcome" not in r.model_dump_json()
    assert sch.PortfolioDigestResponse.model_validate(dumped).model_dump() == dumped
    assert r.week is not None and r.week.label == _WEEK.label and r.digest is None


@pytest.mark.parametrize("failure", [
    RuntimeError("ledger down"), svc.DigestLedgerError("not a list"), TimeoutError(),
])
@pytest.mark.asyncio
async def test_an_unreadable_ledger_is_a_retry_never_a_blind_claim(env, caplog, failure):
    env.tried = failure
    r = await svc.PortfolioDigestService().build_scheduled(_USER, _PID, tried_since=_SINCE)
    assert r.status == sch.STATUS_UNAVAILABLE and not isinstance(r, svc.ScheduledSkipResponse)
    assert env.n("claim") == 0 and env.n("model") == 0 and env.n("insights") == 0
    assert "attempts ledger unreadable" in caplog.text


@pytest.mark.asyncio
async def test_nothing_tried_this_morning_goes_on_to_the_claim(env):
    r = await svc.PortfolioDigestService().build_scheduled(_USER, _PID, tried_since=_SINCE)
    await _drain()
    assert r.status == sch.STATUS_READY
    assert env.n("tried") == 1 and env.n("claim") == 1 and env.n("model") == 1


@pytest.mark.asyncio
async def test_a_saved_summary_is_served_before_the_ledger_is_read(env):
    await _generate()
    svc._MEMORY.clear()
    env.tried = True
    r = await svc.PortfolioDigestService().build_scheduled(_USER, _PID, tried_since=_SINCE)
    assert r.status == sch.STATUS_READY and not isinstance(r, svc.ScheduledSkipResponse)
    assert env.n("tried") == 0 and env.n("claim") == 1


@pytest.mark.asyncio
async def test_a_write_in_flight_is_joined_never_skipped_or_claimed_again(env):
    env.model_delay = 0.2
    env.tried = True
    tap = asyncio.ensure_future(svc.PortfolioDigestService().generate_digest(_USER, _PID))
    await asyncio.sleep(0.02)
    r = await svc.PortfolioDigestService().build_scheduled(_USER, _PID, tried_since=_SINCE)
    assert (await tap).status == sch.STATUS_READY and r.status == sch.STATUS_READY
    await _drain()
    assert env.n("tried") == 0 and env.n("claim") == 1 and env.n("model") == 1


@pytest.mark.asyncio
async def test_a_write_started_during_the_ledger_read_is_joined_not_doubled(env, monkeypatch):
    env.model_delay = 0.1
    taps: list = []

    async def tried(uid, pid, week, since):
        env.hit("tried", uid, pid, week, since)
        taps.append(asyncio.ensure_future(svc.PortfolioDigestService().generate_digest(_USER, _PID)))
        await asyncio.sleep(0.02)      # the app's POST reads the cache and leads the write
        return False

    monkeypatch.setattr(svc, "_tried_since", tried)
    r = await svc.PortfolioDigestService().build_scheduled(_USER, _PID, tried_since=_SINCE)
    assert r.status == sch.STATUS_READY and (await taps[0]).status == sch.STATUS_READY
    await _drain()
    assert env.n("claim") == 1 and env.n("model") == 1, "one write, one claim"


@pytest.mark.asyncio
async def test_the_apps_post_never_reads_the_ledger_and_keeps_its_old_path(env):
    env.tried = True
    env.cache_read_error = RuntimeError("supabase down")
    r = await _generate()
    assert r.status == sch.STATUS_READY and type(r) is sch.PortfolioDigestResponse
    assert env.n("tried") == 0 and env.n("claim") == 1, "the app's POST still claims past a failed read"


@pytest.mark.parametrize("since", [datetime(2026, 12, 12, 7, 0), None, "2026-12-12T12:00:00Z"])
@pytest.mark.asyncio
async def test_a_scheduled_build_refuses_a_run_start_without_a_zone(env, since):
    with pytest.raises(ValueError):
        await svc.PortfolioDigestService().build_scheduled(_USER, _PID, tried_since=since)
    assert env.n("read_rows") == 0


@pytest.mark.asyncio
async def test_a_scheduled_build_needs_the_run_start():
    with pytest.raises(TypeError):
        await svc.PortfolioDigestService().build_scheduled(_USER, _PID)


class _Rec:
    """A PostgREST builder that records every call and answers `data`."""

    def __init__(self, seen, data):
        self.seen, self.data = seen, data

    def __getattr__(self, name):
        def call(*a, **k):
            self.seen.append((name, a, k))
            return self
        return call

    def execute(self):
        return SimpleNamespace(data=self.data)


def _ledger_read(monkeypatch, data):
    seen: list = []
    monkeypatch.setattr(svc, "get_supabase",
                        lambda: SimpleNamespace(table=lambda n: (seen.append(("table", (n,), {})),
                                                                 _Rec(seen, data))[1]))
    return seen


@pytest.mark.asyncio
async def test_the_ledger_read_is_this_portfolios_counted_attempts_since_the_run_start(monkeypatch):
    seen = _ledger_read(monkeypatch, [{"id": 3, "outcome": "degraded", "created_at": "x"}])
    since = datetime(2026, 12, 12, 7, 0, tzinfo=ET)
    assert await svc._tried_since(_USER, _PID, "2026-W50", since) is True
    assert ("table", (svc.ATTEMPTS_TABLE,), {}) in seen
    assert ("eq", ("user_id", _USER), {}) in seen and ("eq", ("portfolio_id", _PID), {}) in seen
    assert ("eq", ("week_label", "2026-W50"), {}) in seen
    assert ("neq", ("outcome", "void"), {}) in seen
    assert ("gte", ("created_at", "2026-12-12T12:00:00+00:00"), {}) in seen
    assert ("limit", (1,), {}) in seen


@pytest.mark.parametrize("data,tried", [
    ([], False),
    ([{"outcome": "pending"}], True),
    ([{"outcome": "ready"}], True),
    ([{"outcome": "degraded"}], True),
    ([{"outcome": "void"}], False),          # the query excludes it; a stray one never counts
])
@pytest.mark.asyncio
async def test_the_ledger_read_counts_pending_ready_and_degraded_only(monkeypatch, data, tried):
    _ledger_read(monkeypatch, data)
    assert await svc._tried_since(_USER, _PID, "2026-W50", _SINCE) is tried


@pytest.mark.parametrize("data", [None, {"outcome": "ready"}, ["junk"], [{"outcome": "weird"}],
                                  [{"id": 1}], [{"outcome": "ready"}, "junk"]])
@pytest.mark.asyncio
async def test_an_unreadable_ledger_answer_raises_never_reads_as_untried(monkeypatch, data):
    _ledger_read(monkeypatch, data)
    with pytest.raises(svc.DigestLedgerError):
        await svc._tried_since(_USER, _PID, "2026-W50", _SINCE)


class _Ledger:
    """Migration 219's attempts ledger in memory: the claim (both caps, void not counted), the
    outcome write and the job's read — keyed by the clock the test moves."""

    def __init__(self, clock):
        self.rows: list = []
        self.clock = clock

    def _counted(self, uid, week, pid=None):
        return sum(1 for r in self.rows if r["user_id"] == uid and r["week_label"] == week
                   and (pid is None or r["portfolio_id"] == pid) and r["outcome"] != "void")

    async def claim(self, uid, pid, week):
        if (self._counted(uid, week, pid) >= settings.PORTFOLIO_DIGEST_MAX_PER_PORTFOLIO_WEEK
                or self._counted(uid, week) >= settings.PORTFOLIO_DIGEST_MAX_PER_USER_WEEK):
            return svc.AttemptClaim(False)
        row = {"id": len(self.rows) + 1, "user_id": uid, "portfolio_id": pid, "week_label": week,
               "outcome": "pending", "created_at": self.clock()}
        self.rows.append(row)
        return svc.AttemptClaim(True, row["id"])

    async def finish(self, uid, attempt_id, outcome):
        for r in self.rows:
            if r["id"] == attempt_id and r["user_id"] == uid:
                r["outcome"] = outcome

    async def tried(self, uid, pid, week, since):
        return any(r["user_id"] == uid and r["portfolio_id"] == pid and r["week_label"] == week
                   and r["outcome"] != "void" and r["created_at"] >= since for r in self.rows)


@pytest.mark.asyncio
async def test_a_saturday_retry_claims_only_where_nothing_counted_that_morning(env, monkeypatch):
    """Run 1 (07:00): one write degraded, one ready but partial (its row kept an hour), one
    unavailable (a price outage: void). Run 2 (09:00): only the unavailable one is built and
    claimed again — the other two are `already_tried`, never paid for twice."""
    from app.services import portfolio_digest_schedule as job
    from app.services.portfolio_insights_service import PortfolioPricingUnavailableError

    p_deg, p_part, p_down = (f"a1a1a1a1-0000-4000-8000-00000000000{i}" for i in (2, 3, 4))
    clock = {"now": datetime(2026, 12, 12, 7, 0, tzinfo=ET)}
    monkeypatch.setattr(svc, "_now", lambda: clock["now"])
    ledger = _Ledger(lambda: clock["now"])
    monkeypatch.setattr(svc, "_claim_attempt", ledger.claim)
    monkeypatch.setattr(svc, "_finish_attempt", ledger.finish)
    monkeypatch.setattr(svc, "_tried_since", ledger.tried)

    async def read_cache(uid, pid):          # as the real query: this portfolio, unexpired rows
        env.hit("read_cache", uid, pid)
        return [r for r in env.cache_rows if r["portfolio_id"] == pid
                and datetime.fromisoformat(r["expires_at"]) > clock["now"]]

    monkeypatch.setattr(svc, "_read_cache_rows", read_cache)
    built: list = []
    outage = {"on": True}
    env_insights, env_quality, real_write = svc._compute_insights, svc._read_quality, svc._write_answer

    async def insights(uid, pid):
        built.append(pid)
        if pid == p_down and outage["on"]:
            raise PortfolioPricingUnavailableError(pid, ["NVDA"])
        return await env_insights(uid, pid)

    async def quality(uid, pid, unread):
        if pid == p_part:
            raise RuntimeError("radar down")   # → the Snapshot part unavailable, kept an hour
        return await env_quality(uid, pid, unread)

    async def write_answer(facts, catalogue, deadline, ctx):
        if f"portfolio={p_deg}" in ctx:
            return None                        # the model step failed: degraded, it counts
        return await real_write(facts, catalogue, deadline, ctx)

    monkeypatch.setattr(svc, "_compute_insights", insights)
    monkeypatch.setattr(svc, "_read_quality", quality)
    monkeypatch.setattr(svc, "_write_answer", write_answer)

    async def records():
        return [{"user_id": _USER, "consent_version": 5}]

    async def tiers(ids):
        return {_USER: "pro"}

    async def portfolios(ids):
        return [{"id": p, "user_id": _USER, "sort_order": i}
                for i, p in enumerate((p_deg, p_part, p_down))]

    monkeypatch.setattr(job, "_read_records", records)
    monkeypatch.setattr(job, "_read_one_record", lambda uid: records())
    monkeypatch.setattr(job, "_read_tiers", tiers)
    monkeypatch.setattr(job, "_read_portfolios", portfolios)
    for name, value in (("PORTFOLIO_DIGEST_ENABLED", True), ("PORTFOLIO_DIGEST_SCHEDULE_ENABLED", True),
                        ("PORTFOLIO_DIGEST_MIN_CONSENT_VERSION", 5),
                        ("PORTFOLIO_DIGEST_SCHEDULE_CONCURRENCY", 1),
                        ("PORTFOLIO_DIGEST_SCHEDULE_MAX_BUILDS", 500)):
        monkeypatch.setattr(settings, name, value)
    service = svc.PortfolioDigestService()

    run1 = await job.run_scheduled_digests(clock["now"], service=service)
    await _drain()
    assert run1["counts"] == {"degraded": 1, "ready": 1, "unavailable": 1}
    assert run1["ok"] is False and run1["failures"] == [f"{p_down}: unavailable"]
    assert sorted((r["portfolio_id"], r["outcome"]) for r in ledger.rows) == sorted(
        [(p_deg, "degraded"), (p_part, "ready"), (p_down, "void")])
    assert _row_life(env) == svc.PARTIAL_CACHE_SECONDS
    models_after_run1 = env.n("model")

    # 09:00: the partial row expired at 08:00, the memory tier long before; the outage is over.
    clock["now"] = datetime(2026, 12, 12, 9, 0, tzinfo=ET)
    svc._MEMORY.clear()
    outage["on"] = False
    built.clear()
    run2 = await job.run_scheduled_digests(clock["now"], service=service)
    await _drain()
    assert run2["counts"] == {"already_tried": 2, "ready": 1} and run2["ok"] is True
    assert built == [p_down], "only the unavailable portfolio is built again"
    assert [r["portfolio_id"] for r in ledger.rows if r["created_at"] == clock["now"]] == [p_down]
    assert env.n("model") - models_after_run1 == 1, "one paid write in the retry, not three"
