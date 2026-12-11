"""SYSTEM_DESIGN_GUIDELINES.md's portfolio batch-2 claims (2026-12-10) — doc ⇄ code parity.

Three sentences in the design doc were once wrong in a way no other test caught, so each is
pinned here from BOTH sides: the doc must say it, and the code must do it. If a code change
turns one of these red, update the named doc section in the same change.

1. §9c.1c — the digest POST's 6-per-10-minutes limit is a ROUTE DEPENDENCY, so it is counted
   before the switch: a 7th tap inside the window answers 429 even while the switch is off.
2. §7.1 — `PORTFOLIO_SCORING_V2_ENABLED=false` restores the v1 score, but the per-portfolio
   insights route still sends `ask_cay_ai` (False while the chat switch is off); only the
   legacy `GET /tracking/portfolio-insights` is the v1 body byte for byte (it never sets it).
3. Appendix B — the owner's look-through answer is quoted verbatim, "(Recommended)" included.

Hermetic: the routes run through `TestClient(app)` (no lifespan) over a fake Supabase client
and a stub insights service.
"""

from __future__ import annotations

import ast
import re
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.v1.endpoints import portfolios as ep
from app.config import settings
from app.database import get_supabase
from app.dependencies import get_current_user_id, get_watchlist_identity
from app.main import app
from app.schemas import portfolio_digest as digest_schema
from app.schemas.tracking import PortfolioInsightsResponse

_BACKEND = Path(__file__).resolve().parents[1]
_SDG = _BACKEND.parent / "documents" / "System Design" / "SYSTEM_DESIGN_GUIDELINES.md"
_TRACKING = _BACKEND / "app" / "api" / "v1" / "endpoints" / "tracking.py"

_OWNED = "d4d4d4d4-0000-4000-8000-000000000004"
_V2_KEYS = ("scoring_version", "look_through", "sector_rollup")


# ── doc helpers (pure: each takes the text, so a mutated copy can be checked in memory) ────


def _flat(text: str) -> str:
    """Collapse every run of whitespace (the doc wraps at ~100 columns)."""
    return re.sub(r"\s+", " ", text)


def _section(doc: str, heading: str) -> str:
    """The body under one `### ` heading, up to the next `##`/`###` heading."""
    start = doc.index(heading)
    nxt = re.search(r"^#{2,3} ", doc[start + len(heading):], flags=re.MULTILINE)
    end = start + len(heading) + nxt.start() if nxt else len(doc)
    return doc[start:end]


def _digest_limit_problem(doc: str) -> str | None:
    """§9c.1c must say the limit is a route dependency counted BEFORE the switch, and must
    state it before it lists the switch → ownership → plan order."""
    body = _flat(_section(doc, "### 9c.1c The weekly portfolio digest"))
    claim = "(`PortfolioDigestRateLimit`, a route dependency, so it is counted FIRST, before the switch"
    if claim not in body:
        return "§9c.1c no longer says the digest limit is counted before the switch"
    order = "the switch (`PORTFOLIO_DIGEST_ENABLED`; off → `disabled`), ownership (404)"
    if order not in body:
        return "§9c.1c no longer lists the switch → ownership → plan order"
    if body.index(claim) > body.index(order):
        return "§9c.1c describes the limit AFTER the gate order it precedes"
    if "6 taps per 10 minutes" not in body:
        return "§9c.1c no longer states the 6-per-10-minutes figure"
    return None


def _ask_cay_ai_problem(doc: str) -> str | None:
    """§7.1 must not claim the per-portfolio route is v1 byte for byte with the switch off."""
    para_start = doc.index("`PORTFOLIO_SCORING_V2_ENABLED=false` restores the v1 evenness score")
    para = _flat(doc[para_start:doc.index("\n\n", para_start)])
    if "the per-portfolio route still sends `ask_cay_ai`" not in para:
        return "§7.1 no longer says the per-portfolio route still sends ask_cay_ai"
    if "The legacy `GET /tracking/portfolio-insights` is then the v1 body byte for byte" not in para:
        return "§7.1 no longer limits 'byte for byte' to the legacy route"
    if "restores the v1 evenness score byte for byte" in para:
        return "§7.1 claims the whole v1 answer is restored byte for byte"
    return None


def _decision_row_problem(doc: str) -> str | None:
    rows = [ln for ln in doc.splitlines() if ln.startswith("| 2026-12-10 | Portfolio batch 2.")]
    if len(rows) != 1:
        return f"expected exactly one 'Portfolio batch 2' decision row, found {len(rows)}"
    row = rows[0]
    if '"Yes, look through (Recommended)"' not in row:
        return "the owner's look-through answer is not quoted verbatim"
    if "restores v1 byte for byte" in row:
        return "the decision row claims v1 is restored byte for byte on every route"
    return None


def _code_sets_ask_cay_ai(source: str) -> bool:
    """True when CODE (not a comment or docstring prose) names `ask_cay_ai`: a keyword
    argument, an attribute, or an exact string constant (a dict key such as the
    `model_copy(update={"ask_cay_ai": ...})` the per-portfolio route uses)."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.keyword) and node.arg == "ask_cay_ai":
            return True
        if isinstance(node, ast.Attribute) and node.attr == "ask_cay_ai":
            return True
        if isinstance(node, ast.Constant) and node.value == "ask_cay_ai":
            return True
    return False


# ── the doc says it ──────────────────────────────────────────────────────────────────────


def test_doc_says_the_digest_limit_is_counted_before_the_switch():
    assert _digest_limit_problem(_SDG.read_text(encoding="utf-8")) is None


def test_doc_says_the_per_portfolio_route_still_sends_ask_cay_ai():
    assert _ask_cay_ai_problem(_SDG.read_text(encoding="utf-8")) is None


def test_decision_row_quotes_the_owner_verbatim_and_scopes_byte_for_byte():
    assert _decision_row_problem(_SDG.read_text(encoding="utf-8")) is None


# ── the code does it ─────────────────────────────────────────────────────────────────────


class _Query:
    def __init__(self, db, name):
        self.db, self.name, self.filters = db, name, {}

    def select(self, *_a, **_k):
        return self

    def eq(self, col, val):
        self.filters[col] = val
        return self

    def limit(self, _n):
        return self

    def execute(self):
        self.db.reads.append((self.name, dict(self.filters)))
        owned = (self.name == "portfolios" and self.filters.get("id") == _OWNED
                 and self.filters.get("user_id") == self.db.owner)
        rows = [{"id": _OWNED, "user_id": self.db.owner}] if owned else []
        return type("R", (), {"data": rows})()


class _FakeSupabase:
    def __init__(self, owner):
        self.owner = owner
        self.reads: list = []

    def table(self, name):
        return _Query(self, name)


def _v1_answer() -> PortfolioInsightsResponse:
    """What the v1 scorer returns: none of the batch-2 keys set."""
    return PortfolioInsightsResponse(
        score=70, zone="green", effective_holdings=4.0, message="Spread across sectors",
        sector_count=3, sub_scores=[], sector_allocations=[], marketcap_allocations=[],
        holdings_count=4, total_value=1000.0,
    )


class _StubInsightsService:
    calls: list = []

    async def compute_insights_for_portfolio(self, user_id, portfolio_id):
        type(self).calls.append((user_id, portfolio_id))
        return _v1_answer()


@pytest.fixture
def world(monkeypatch):
    user_id = str(uuid.uuid4())     # a fresh rate-limit bucket per test
    db = _FakeSupabase(owner=user_id)
    app.dependency_overrides[get_watchlist_identity] = lambda: {
        "id": user_id, "tier": "pro", "is_guest": False}
    app.dependency_overrides[get_current_user_id] = lambda: user_id
    app.dependency_overrides[get_supabase] = lambda: db
    _StubInsightsService.calls = []
    monkeypatch.setattr(ep, "PortfolioInsightsService", _StubInsightsService)
    yield type("W", (), {"user_id": user_id, "db": db, "client": TestClient(app)})
    for dep in (get_watchlist_identity, get_current_user_id, get_supabase):
        app.dependency_overrides.pop(dep, None)


def test_the_digest_limit_is_the_documented_six_per_ten_minutes():
    checker = ep.PortfolioDigestRateLimit.dependency
    assert (checker.max_requests, checker.window_seconds) == (6, 600), (
        "the digest POST limit changed: update SYSTEM_DESIGN_GUIDELINES.md §9c.1c")


def test_a_seventh_tap_is_429_even_while_the_switch_is_off(world, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_ENABLED", False)
    url = f"/api/v1/portfolios/{_OWNED}/digest"
    answers = [world.client.post(url, headers={"X-AI-Consent-Version": "4"}) for _ in range(7)]
    assert [r.status_code for r in answers] == [200] * 6 + [429], (
        "the digest limit no longer runs before the switch: update SYSTEM_DESIGN_GUIDELINES.md "
        "§9c.1c, which says a 7th tap answers 429 even while the switch is off")
    assert all(r.json()["status"] == digest_schema.STATUS_DISABLED for r in answers[:6])
    assert world.db.reads == []     # the switch still answers before any read


@pytest.mark.parametrize("chat_on", [False, True])
def test_the_per_portfolio_route_sends_ask_cay_ai_with_v2_off(world, monkeypatch, chat_on):
    monkeypatch.setattr(settings, "PORTFOLIO_SCORING_V2_ENABLED", False)
    monkeypatch.setattr(ep, "portfolio_chat_available", lambda: chat_on)
    r = world.client.get(f"/api/v1/portfolios/{_OWNED}/insights")
    assert r.status_code == 200
    body = r.json()
    assert body["ask_cay_ai"] is chat_on, (
        "the per-portfolio insights route stopped sending ask_cay_ai: update "
        "SYSTEM_DESIGN_GUIDELINES.md §7.1 (and its Appendix B row)")
    assert not set(_V2_KEYS) & set(body)        # the v2 keys stay omitted, never null
    assert _StubInsightsService.calls == [(world.user_id, _OWNED)]


def test_the_chat_switch_off_reads_false_on_the_per_portfolio_route(world, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_SCORING_V2_ENABLED", False)
    monkeypatch.setattr(settings, "PORTFOLIO_CHAT_ENABLED", False)
    body = world.client.get(f"/api/v1/portfolios/{_OWNED}/insights").json()
    assert body["ask_cay_ai"] is False


def test_the_legacy_insights_route_never_sets_ask_cay_ai():
    assert not _code_sets_ask_cay_ai(_TRACKING.read_text(encoding="utf-8")), (
        "tracking.py now sets ask_cay_ai: the legacy route is no longer v1 byte for byte with "
        "the switch off — update SYSTEM_DESIGN_GUIDELINES.md §7.1")


# ── the guards are not vacuous (in-memory mutations; no file is edited) ────────────────


def test_the_doc_guards_turn_red_on_the_old_wording():
    doc = _SDG.read_text(encoding="utf-8")
    old_limit = doc.replace(
        "(`PortfolioDigestRateLimit`, a route dependency, so it is counted FIRST, before the",
        "(`PortfolioDigestRateLimit`, a route dependency, so it is counted LAST, after the",
    )
    assert _digest_limit_problem(old_limit) is not None
    old_row = doc.replace('"Yes, look through (Recommended)"', '"Yes, look through"')
    assert _decision_row_problem(old_row) is not None
    para_start = doc.index("`PORTFOLIO_SCORING_V2_ENABLED=false` restores the v1 evenness score")
    para_end = doc.index("\n\n", para_start)
    old_para = doc[:para_start] + (
        "`PORTFOLIO_SCORING_V2_ENABLED=false` restores the v1 evenness score byte for byte "
        "(the new keys are omitted, never null).") + doc[para_end:]
    assert _ask_cay_ai_problem(old_para) is not None


def test_the_code_scan_sees_code_and_ignores_prose():
    prose = '"""Docstring naming ask_cay_ai."""\n# a comment naming ask_cay_ai\nx = 1\n'
    assert not _code_sets_ask_cay_ai(prose)
    assert _code_sets_ask_cay_ai('r = r.model_copy(update={"ask_cay_ai": True})\n')
    assert _code_sets_ask_cay_ai("r = R(ask_cay_ai=True)\n")
    assert _code_sets_ask_cay_ai("r.ask_cay_ai = True\n")
