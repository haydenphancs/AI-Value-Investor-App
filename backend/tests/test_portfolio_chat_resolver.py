"""The PORTFOLIO branch of `ChatContextResolver` (batch 2, 2026-12-10).

PORTFOLIO is a CONTROL context: the block is built by the server from the caller's own rows,
or the turn is ungrounded — the client's string never passes through (not on a miss, a
timeout or an error), because it could carry the name, share counts or dollar amounts the
privacy copy promises never reach the AI. Hermetic: the portfolio builder's reads are stubbed.
"""

import asyncio
from types import SimpleNamespace
from typing import Any, Dict

import pytest

import app.services.chat_context_resolver as resolver_mod
from app.config import settings
from app.core import ai_consent
from app.schemas.chat import ChatContextType
from app.services import portfolio_chat_context as pcc
from app.services.chat_context_resolver import _CONTROL_CONTEXT, ChatContextResolver

UID = "11111111-2222-3333-4444-555555555555"
PID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
CLIENT_TEXT = "Portfolio 'Retirement' worth $512,345.67 — 731 shares of NVDA"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    pcc._clear_memo_for_tests()
    grant_tok = pcc._TURN_GRANT.set(None)
    consent_tok = ai_consent._client_ai_consent.set(None)
    monkeypatch.setattr(settings, "PORTFOLIO_CHAT_ENABLED", True)
    yield
    pcc._TURN_GRANT.reset(grant_tok)
    ai_consent._client_ai_consent.reset(consent_tok)
    pcc._clear_memo_for_tests()


@pytest.fixture
def stubs(monkeypatch):
    calls = {"insights": 0}

    class _Q:
        def __init__(self, table):
            self.table, self.filters = table, []

        def select(self, _cols):
            return self

        def eq(self, k, v):
            self.filters.append((k, v))
            return self

        def limit(self, _n):
            return self

    async def _exec(q):
        if q.table == "portfolios":
            f = dict(q.filters)
            return SimpleNamespace(data=[{"id": PID}] if f.get("user_id") == UID else [])
        return SimpleNamespace(data=[{"ticker": "NVDA", "shares": 731, "market_value": None},
                                     {"ticker": "XOM", "shares": None, "market_value": 512345.67}])

    async def _insights(user_id, portfolio_id):
        calls["insights"] += 1
        await asyncio.sleep(calls.get("delay", 0.0))
        return {
            "score": 30, "effective_holdings": 1.9, "holdings_count": 2, "total_value": 512345.67,
            "holdings": [{"ticker": "NVDA", "status": "scored", "weight": 60.0},
                         {"ticker": "XOM", "status": "scored", "weight": 40.0}],
            "sub_scores": [], "sector_allocations": [], "marketcap_allocations": [],
        }

    monkeypatch.setattr(pcc, "_supabase", lambda: SimpleNamespace(table=_Q))
    monkeypatch.setattr(pcc, "_exec", _exec)
    monkeypatch.setattr(pcc, "_compute_insights", _insights)
    monkeypatch.setattr(pcc, "_quality_tools", lambda: None)
    monkeypatch.setattr(pcc, "_read_earnings_window", lambda tickers: ([], 0))
    return calls


def _hooks() -> None:
    ai_consent.set_client_ai_consent_version("4")
    d = pcc.authorize_portfolio_turn({"context_type": "PORTFOLIO", "reference_id": PID},
                                     None, None, user_id=UID, session_id="s")
    assert d.refusal is None
    pcc.portfolio_turn_policy("PORTFOLIO", PID, UID)


def test_portfolio_is_a_declared_owner_scoped_control_context():
    assert ChatContextType.PORTFOLIO.value == "PORTFOLIO"
    assert "PORTFOLIO" in _CONTROL_CONTEXT
    assert ChatContextResolver._dispatch()["PORTFOLIO"] == ChatContextResolver._resolve_portfolio


@pytest.mark.asyncio
async def test_without_the_hooks_the_client_text_never_passes_through(stubs):
    meta: Dict[str, Any] = {}
    out = await ChatContextResolver().resolve("PORTFOLIO", PID, client_context=CLIENT_TEXT,
                                              user_id=UID, meta=meta)
    assert out is None and meta == {} and stubs["insights"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("ctype", ["PORTFOLIO", "portfolio", "  Portfolio "])
async def test_with_the_hooks_the_server_block_replaces_the_client_text(stubs, ctype):
    _hooks()
    meta: Dict[str, Any] = {}
    out = await ChatContextResolver().resolve(ctype, PID, client_context=CLIENT_TEXT,
                                              user_id=UID, meta=meta)
    assert out.startswith("PORTFOLIO DATA (") and "- NVDA 60%" in out
    for leak in ("Retirement", "$", "512", "731"):
        assert leak not in out, leak
    assert meta["portfolio_grounded"] is True and meta["portfolio_id"] == PID


@pytest.mark.asyncio
async def test_a_timeout_is_ungrounded_and_the_build_still_fills_the_memo(stubs, monkeypatch):
    _hooks()
    stubs["delay"] = 0.2
    monkeypatch.setattr(resolver_mod, "_RESOLVE_TIMEOUT_SECONDS", 0.05)
    meta: Dict[str, Any] = {}
    out = await ChatContextResolver().resolve("PORTFOLIO", PID, client_context=CLIENT_TEXT,
                                              user_id=UID, meta=meta)
    assert out is None and meta == {}
    await asyncio.sleep(0.3)
    out = await ChatContextResolver().resolve("PORTFOLIO", PID, client_context=CLIENT_TEXT,
                                              user_id=UID, meta=meta)
    assert out and stubs["insights"] == 1


@pytest.mark.asyncio
async def test_a_handler_error_is_ungrounded(stubs, monkeypatch):
    _hooks()

    async def boom(*_a, **_k):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(pcc, "resolve_portfolio_grounding", boom)
    out = await ChatContextResolver().resolve("PORTFOLIO", PID, client_context=CLIENT_TEXT,
                                              user_id=UID)
    assert out is None


@pytest.mark.asyncio
async def test_the_generic_dispatch_shape_without_an_identity_grounds_nothing(stubs):
    _hooks()
    assert await ChatContextResolver()._resolve_portfolio(PID, CLIENT_TEXT) is None
    out = await ChatContextResolver().resolve("PORTFOLIO", PID, client_context=CLIENT_TEXT)
    assert out is None and stubs["insights"] == 0


@pytest.mark.asyncio
async def test_another_users_portfolio_is_ungrounded(stubs):
    other = "99999999-2222-3333-4444-555555555555"
    ai_consent.set_client_ai_consent_version("4")
    pcc.authorize_portfolio_turn({"context_type": "PORTFOLIO", "reference_id": PID},
                                 None, None, user_id=other, session_id="s")
    pcc.portfolio_turn_policy("PORTFOLIO", PID, other)
    out = await ChatContextResolver().resolve("PORTFOLIO", PID, client_context=CLIENT_TEXT,
                                              user_id=other)
    assert out is None and stubs["insights"] == 0
