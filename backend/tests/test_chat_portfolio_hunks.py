"""PORTFOLIO chat (batch 2, 2026-12-10) — the held-file hunks in
`scratchpad/portfolio_chat_held_hunks.patch` (chat_service.py, endpoints/chat.py,
chat_web_search_service.py, error_response.py).

DRAFT for `backend/tests/test_chat_portfolio_hunks.py`: it runs against the patched files (in the
scratchpad through the `held_overlay` plugin; in the repo once the patch is applied). It pins:
- both doors refuse a portfolio turn BEFORE the charge: the switch off → 403
  `PORTFOLIO_CHAT_UNAVAILABLE` (and no new portfolio session), an old / absent consent → 403
  `AI_CONSENT_REQUIRED`, a per-message override into / out of / between portfolios → 422;
- a consented turn uses the SESSION's portfolio and nothing from the phone, streams with no
  tools and no specialist lens on the flagship model, and ends with LEGAL_DISCLAIMER whatever
  the intent classifier says (history replay keeps it too);
- the builder: the descriptive boundary before the fence, ANSWER FIRST off, every other build
  byte-identical; the closed follow-up chips; no web search, asked or not; the chip pill.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import AsyncMock

import pytest

import app.api.v1.endpoints.chat as chat_mod
from app.api.error_response import _DEFAULT_STATUS, _USER_MESSAGES, ErrorCode
from app.config import settings
from app.core import ai_consent
from app.services import chat_web_search_service as cws
from app.services import portfolio_chat_context as pcc
from app.services.agents.persona_config import IDENTITY_RULE
from app.services.agents.portfolio_boundary import PORTFOLIO_DESCRIPTIVE_BOUNDARY
from app.services.chat_service import ChatService, context_grounding_verdict
from test_chat_stream_endpoint import (  # noqa: F401 — `harness` is a fixture
    _SESSION,
    _USER,
    _FakeChatService,
    _parse_sse,
    _Result,
    harness,
)

PID = "3f2a8c1e-5b7d-4e9a-8c6b-1d2e3f4a5b6c"
OTHER_PID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
_CONSENT = {"X-AI-Consent-Version": "4"}


def _ws(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


@pytest.fixture(autouse=True)
def _switch_on(monkeypatch):
    """Every test here describes the switched-ON feature unless it turns it off itself."""
    monkeypatch.setattr(settings, "PORTFOLIO_CHAT_ENABLED", True)


def _portfolio_session(db) -> None:
    db.session_row.update(context_type="PORTFOLIO", reference_id=PID, session_type="PORTFOLIO")


def _count_claims(monkeypatch, quota) -> List[int]:
    calls: List[int] = []

    def _claim(*a, **k):
        calls.append(1)
        return quota, None

    monkeypatch.setattr(chat_mod, "_claim_chat_quota", _claim)
    return calls


def _send(client, path: str, message: str, headers: Dict[str, str], **body):
    return client.post(
        f"/api/v1/chat/sessions/{_SESSION}/{path}",
        json={"message": message, **body},
        headers={"Authorization": "Bearer test", **headers},
    )


# ── refused BEFORE the charge, on both doors ───────────────────────────────────────────

@pytest.mark.parametrize("path", ["messages", "messages/stream"])
@pytest.mark.parametrize("headers", [{}, {"X-AI-Consent-Version": "3"},
                                     {"X-AI-Consent-Version": "v4"}],
                         ids=["absent", "below", "unreadable"])
def test_an_old_consent_is_refused_before_the_charge(harness, monkeypatch, path, headers):
    client, db, quota, _ = harness
    _portfolio_session(db)
    claims = _count_claims(monkeypatch, quota)
    r = _send(client, path, "How is this portfolio spread across sectors?", headers)
    assert r.status_code == 403, r.text
    body = r.json()
    assert body["error_code"] == "AI_CONSENT_REQUIRED"
    assert body["user_message"] == pcc.CONSENT_USER_MESSAGE
    assert claims == [] and _FakeChatService.instances == []
    assert not [c for c in db.calls if c[0] == "chat_messages" and c[1] == "insert"]


@pytest.mark.parametrize("path", ["messages", "messages/stream"])
@pytest.mark.parametrize("body", [{"context_type": "STOCK"}, {"reference_id": OTHER_PID},
                                  {"context_type": "PORTFOLIO", "reference_id": "garbage"}],
                         ids=["out-of", "between", "garbage-ref"])
def test_a_per_message_override_is_422_before_the_charge(harness, monkeypatch, path, body):
    client, db, quota, _ = harness
    _portfolio_session(db)
    claims = _count_claims(monkeypatch, quota)
    r = _send(client, path, "What about Apple?", _CONSENT, **body)
    assert r.status_code == 422, r.text
    assert r.json()["error_code"] == "INVALID_INPUT"
    assert r.json()["user_message"] == pcc.OVERRIDE_USER_MESSAGE
    assert claims == [] and _FakeChatService.instances == []


@pytest.mark.parametrize("path", ["messages", "messages/stream"])
def test_another_chat_cannot_become_a_portfolio_chat_for_one_message(harness, monkeypatch, path):
    client, db, quota, _ = harness
    claims = _count_claims(monkeypatch, quota)  # the harness session is a NORMAL chat
    r = _send(client, path, "Describe it", _CONSENT, context_type="PORTFOLIO", reference_id=PID)
    assert r.status_code == 422 and claims == []


@pytest.mark.parametrize("path", ["messages", "messages/stream"])
@pytest.mark.parametrize("headers", [_CONSENT, {}], ids=["consented", "no-consent"])
def test_switched_off_a_portfolio_turn_is_refused_before_the_charge(harness, monkeypatch, path,
                                                                    headers):
    """Off means off: no paid answer that cannot see the portfolio, and no turn of a portfolio
    chat (whose history may quote holdings) reaches the model."""
    client, db, quota, _ = harness
    monkeypatch.setattr(settings, "PORTFOLIO_CHAT_ENABLED", False)
    _portfolio_session(db)
    claims = _count_claims(monkeypatch, quota)
    r = _send(client, path, "How is this portfolio spread across sectors?", headers)
    assert r.status_code == 403, r.text
    body = r.json()
    assert body["error_code"] == "PORTFOLIO_CHAT_UNAVAILABLE"
    assert body["user_message"] == pcc.DISABLED_USER_MESSAGE
    assert claims == [] and _FakeChatService.instances == []
    assert not [c for c in db.calls if c[0] == "chat_messages" and c[1] == "insert"]


@pytest.mark.parametrize("path", ["messages", "messages/stream"])
def test_switched_off_other_chats_are_untouched(harness, monkeypatch, path):
    client, db, quota, _ = harness
    monkeypatch.setattr(settings, "PORTFOLIO_CHAT_ENABLED", False)
    _FakeChatService.fallback_result = {"content": "A P/E ratio compares price with earnings.",
                                        "tokens_used": 5}
    claims = _count_claims(monkeypatch, quota)
    r = _send(client, path, "What does a P/E ratio mean?", {})
    assert r.status_code == 200, r.text
    assert claims == [1]


# ── a consented turn ───────────────────────────────────────────────────────────────────

def test_a_portfolio_turn_streams_with_no_tools_no_lens_and_nothing_from_the_phone(harness,
                                                                                   monkeypatch):
    client, db, quota, _ = harness
    _portfolio_session(db)
    claims = _count_claims(monkeypatch, quota)
    _FakeChatService.prep_overrides = {"portfolio": True}
    r = _send(client, "messages/stream", "How is this portfolio spread across sectors?", _CONSENT,
              context="HOLDINGS FROM THE PHONE: 120 shares, $9,999", reference_id=PID.upper())
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    names = [f[0] for f in frames]
    assert "routing" not in names, "no specialist lens on a portfolio turn"
    prep = _FakeChatService.instances[-1].prep_calls[0]
    assert (prep["context_type"], prep["reference_id"]) == ("PORTFOLIO", PID)
    assert prep["context"] is None and prep["context_is_replayed"] is False
    call = _FakeChatService.instances[-1].gemini.stream_calls[0]
    assert call["tools"] == [] and call["tool_handlers"] == {}
    assert "lens" not in call["system_instruction"].lower()
    assert call["model_name"] == settings.GEMINI_MODEL, "a forced route never takes the cheap model"
    done = frames[-1][1]["message"]
    assert _ws(done["content"]).endswith(_ws(settings.LEGAL_DISCLAIMER))
    assert claims == [1] and quota.delivered == 1


def test_a_portfolio_send_turn_carries_the_legal_line_and_the_session_context(harness, monkeypatch):
    client, db, quota, _ = harness
    _portfolio_session(db)
    _FakeChatService.fallback_result = {"content": "This portfolio holds 12 companies.",
                                        "tokens_used": 5}
    r = _send(client, "messages", "What does this portfolio hold?", _CONSENT,
              context="phone text")
    assert r.status_code == 200, r.text
    kw = _FakeChatService.instances[-1].fallback_kwargs
    assert (kw["context_type"], kw["reference_id"], kw["context"]) == ("PORTFOLIO", PID, None)
    assert _ws(r.json()["content"]).endswith(_ws(settings.LEGAL_DISCLAIMER))


def test_other_chats_keep_the_intent_gated_line(harness, monkeypatch):
    client, db, quota, _ = harness
    r = _send(client, "messages/stream", "How is Apple doing?", _CONSENT)
    done = _parse_sse(r.text)[-1][1]["message"]
    assert _ws(settings.LEGAL_DISCLAIMER) not in _ws(done["content"])
    assert "routing" in [f[0] for f in _parse_sse(r.text)]


def test_history_keeps_the_legal_line_on_every_portfolio_answer(harness):
    client, db, quota, _ = harness
    _portfolio_session(db)
    db.session_row.update(created_at="2026-12-10T09:59:00+00:00", title="New Chat")
    answer = "This portfolio holds 12 companies.\n\n" + settings.LEGAL_DISCLAIMER
    rows = [  # newest first, as the route's query orders them
        {"id": "m2", "session_id": _SESSION, "role": "assistant", "content": answer,
         "created_at": "2026-12-10T10:00:01+00:00", "rich_content": None},
        {"id": "m1", "session_id": _SESSION, "role": "user", "content": "What does it hold?",
         "created_at": "2026-12-10T10:00:00+00:00", "rich_content": None},
    ]
    base_table = db.table

    def _table(name):
        q = base_table(name)
        if name == "chat_messages":
            plain = q.execute

            def _execute():
                if q.op == "select" and "web_searched" not in q.columns:
                    return _Result([dict(r) for r in rows])
                return plain()
            q.execute = _execute
        return q

    db.table = _table
    r = client.get(f"/api/v1/chat/sessions/{_SESSION}", headers={"Authorization": "Bearer test"})
    assert r.status_code == 200, r.text
    replayed = [m for m in r.json()["messages"] if m["role"] == "assistant"]
    assert replayed and _ws(replayed[0]["content"]).endswith(_ws(settings.LEGAL_DISCLAIMER))
    # The same row in a plain chat loses it (the intent-gated replay strip, unchanged).
    db.session_row.update(context_type=None, reference_id=None, session_type="NORMAL")
    r = client.get(f"/api/v1/chat/sessions/{_SESSION}", headers={"Authorization": "Bearer test"})
    replayed = [m for m in r.json()["messages"] if m["role"] == "assistant"]
    assert _ws(settings.LEGAL_DISCLAIMER) not in _ws(replayed[0]["content"])


# ── session creation ───────────────────────────────────────────────────────────────────

def test_session_type_and_creation_values(harness):
    client, db, quota, _ = harness
    assert chat_mod._CONTEXT_TO_SESSION_TYPE["PORTFOLIO"] == "PORTFOLIO"
    assert chat_mod._session_type_for(" portfolio ", None) == "PORTFOLIO"
    r = client.post("/api/v1/chat/sessions", headers={"Authorization": "Bearer test"},
                    json={"context_type": "PORTFOLIO", "reference_id": "not-a-uuid"})
    assert r.status_code == 422 and r.json()["error_code"] == "INVALID_INPUT"
    assert r.json()["user_message"] == pcc.INVALID_REFERENCE_USER_MESSAGE
    assert not [c for c in db.calls if c[0] == "chat_sessions" and c[1] == "insert"]
    client.post("/api/v1/chat/sessions", headers={"Authorization": "Bearer test"},
                json={"context_type": "portfolio", "reference_id": PID.upper(), "stock_id": "AAPL"})
    ins = [c for c in db.calls if c[0] == "chat_sessions" and c[1] == "insert"]
    assert ins, db.calls
    row = ins[-1][2]
    assert (row["context_type"], row["reference_id"], row["session_type"], row["stock_id"]) == (
        "PORTFOLIO", PID, "PORTFOLIO", None)


# ── the service: no tools, no web, no ANSWER FIRST, the boundary, the chips ─────────────

def _svc_builder() -> ChatService:
    return ChatService.__new__(ChatService)


def _build(**kw) -> str:
    return _svc_builder()._build_system_instruction(
        "PORTFOLIO", None, asset_type="NORMAL", include_today_line=False, **kw)


def test_the_boundary_precedes_the_fence_and_answer_first_is_off(monkeypatch):
    monkeypatch.setattr(settings, "CHAT_ANSWER_FIRST_ENABLED", True)
    block = "PORTFOLIO DATA (built by Caydex ...)\n- AAPL 18%"
    s = _build(tools_granted=False, client_context=block, portfolio_boundary=True)
    assert s.startswith(IDENTITY_RULE)
    assert PORTFOLIO_DESCRIPTIVE_BOUNDARY in s
    assert s.index(PORTFOLIO_DESCRIPTIVE_BOUNDARY) < s.index("<<<CLIENT_CONTEXT>>>")
    assert "ANSWER FIRST:" not in s and not s.endswith(ChatService._ANSWER_FIRST_RECAP)
    # Without the flag the build is byte-identical to the pre-change call.
    assert _build(tools_granted=False, client_context=block, portfolio_boundary=False) == \
        _build(tools_granted=False, client_context=block)


def test_the_boundary_renders_even_with_no_block():
    s = _build(tools_granted=False, portfolio_boundary=True)
    assert PORTFOLIO_DESCRIPTIVE_BOUNDARY in s and "<<<CLIENT_CONTEXT>>>" not in s


@pytest.mark.asyncio
async def test_portfolio_chips_are_the_closed_list_and_never_call_the_model():
    svc = _svc_builder()  # no `gemini` attribute: a model call would fall to []
    q = "Where is this portfolio most concentrated?"
    chips = await svc.generate_followup_suggestions(q, "answer", context_type=" Portfolio",
                                                    reference_id=PID)
    assert chips == pcc.portfolio_followup_chips(q) and len(chips) == 2
    assert q not in chips


@pytest.mark.parametrize("message", ["search the web for news on AAPL",
                                     "what's the latest news on my holdings?", "Describe it"])
def test_no_web_search_in_a_portfolio_chat_even_with_every_switch_on(monkeypatch, message):
    monkeypatch.setattr(cws, "_master_on", lambda: True)
    monkeypatch.setattr(cws, "_all_chats_on", lambda: True)
    monkeypatch.setattr(cws, "_consent_ok", lambda: True)
    d = cws.decide_web_search("PORTFOLIO", "PORTFOLIO", message, _USER["id"])
    assert d.tier is None and d.none_line is True and d.reason == "portfolio"
    assert d.context == "PORTFOLIO" and not d.granted


@pytest.mark.asyncio
async def test_the_router_capture_feeds_both_consent_readers():
    try:
        await cws.capture_client_ai_consent_version("4")
        assert ai_consent.client_ai_consent_version() == 4
        assert cws.client_ai_consent_version() == 4
        await cws.capture_client_ai_consent_version(None)
        assert ai_consent.client_ai_consent_version() is None
    finally:
        ai_consent.set_client_ai_consent_version(None)
        cws.set_client_ai_consent_version(None)


def test_the_pill_and_the_verdict():
    assert ChatService._build_sources("PORTFOLIO", PID, None, grounded=True) == [
        {"label": "Your portfolio", "detail": None}]
    assert ChatService._build_sources("PORTFOLIO", PID, None, grounded=False) == []
    assert context_grounding_verdict(" portfolio ", True) is True
    assert context_grounding_verdict("PORTFOLIO", False) is False
    assert "PORTFOLIO" in cws._LOG_CONTEXTS


def test_switched_off_no_portfolio_session_is_created(harness, monkeypatch):
    client, db, quota, _ = harness
    monkeypatch.setattr(settings, "PORTFOLIO_CHAT_ENABLED", False)
    r = client.post("/api/v1/chat/sessions", headers={"Authorization": "Bearer test"},
                    json={"context_type": "PORTFOLIO", "reference_id": PID})
    assert r.status_code == 403 and r.json()["error_code"] == "PORTFOLIO_CHAT_UNAVAILABLE"
    assert not [c for c in db.calls if c[0] == "chat_sessions" and c[1] == "insert"]


def test_the_error_code_copy_matches_the_gate():
    code = ErrorCode.AI_CONSENT_REQUIRED
    assert _DEFAULT_STATUS[code] == 403 and not code.value.startswith("AUTH_")
    assert _USER_MESSAGES[code] == pcc.CONSENT_USER_MESSAGE
    off = ErrorCode.PORTFOLIO_CHAT_UNAVAILABLE
    assert _DEFAULT_STATUS[off] == 403 and not off.value.startswith("AUTH_")
    assert _USER_MESSAGES[off] == pcc.DISABLED_USER_MESSAGE
    # The module's code names are real members (the door maps them with `ErrorCode(...)`).
    for name in (pcc.ERROR_CODE_CONSENT, pcc.ERROR_CODE_DISABLED, pcc.ERROR_CODE_INVALID):
        assert ErrorCode(name).value == name
    # With the patch applied, the app may offer the chat exactly when the switch is on.
    assert pcc.portfolio_chat_available() is True


# ── generate_response / prepare_stream_generation (the service doors) ───────────────────

def _stub(svc: ChatService, monkeypatch) -> None:
    import app.services.chat_context_resolver as res
    monkeypatch.setattr(res, "get_chat_context_resolver",
                        lambda: SimpleNamespace(resolve=AsyncMock(return_value=None)))
    svc.supabase = object()
    svc.fmp = object()
    svc._get_recent_messages = lambda *a, **k: []
    svc._retrieve_context = AsyncMock(return_value=([], []))
    svc._condense_history = AsyncMock(return_value="")
    svc._is_deep_dive_request = lambda *a, **k: False
    svc._deterministic_widget = AsyncMock(return_value=None)


class _SendGemini:
    def __init__(self, tools_fail: bool):
        self.tools_fail = tools_fail
        self.with_tools: List[Dict[str, Any]] = []
        self.text: List[Dict[str, Any]] = []

    async def generate_with_tools(self, **kw):
        self.with_tools.append(kw)
        if self.tools_fail:
            raise RuntimeError("function calling exploded")
        return {"text": "This portfolio holds 12 companies.", "tokens_used": 4, "tool_results": []}

    async def generate_text(self, **kw):
        self.text.append(kw)
        return {"text": "plain answer", "tokens_used": 2}


@pytest.mark.asyncio
@pytest.mark.parametrize("tools_fail", [False, True], ids=["call", "fallback"])
async def test_generate_response_declares_no_tools_on_a_portfolio_turn(monkeypatch, tools_fail):
    monkeypatch.setattr(settings, "CHAT_ANSWER_FIRST_ENABLED", True)
    svc = ChatService.__new__(ChatService)
    svc.gemini = _SendGemini(tools_fail)
    _stub(svc, monkeypatch)
    out = await svc.generate_response("sess", "What does this portfolio hold?",
                                      context_type="PORTFOLIO", reference_id=PID,
                                      user_id=_USER["id"])
    g = svc.gemini
    assert len(g.with_tools) == 1
    assert g.with_tools[0]["tools"] == [] and g.with_tools[0]["tool_handlers"] == {}
    sys_i = g.with_tools[0]["system_instruction"]
    assert PORTFOLIO_DESCRIPTIVE_BOUNDARY in sys_i and "ANSWER FIRST:" not in sys_i
    assert out["context_grounded"] is False  # the stubbed resolver built no block
    assert out.get("degraded") is None, "a tool-less turn loses nothing on the fallback"


@pytest.mark.asyncio
async def test_prepare_stream_generation_marks_the_portfolio_turn(monkeypatch):
    monkeypatch.setattr(settings, "CHAT_ANSWER_FIRST_ENABLED", True)
    svc = ChatService.__new__(ChatService)
    _stub(svc, monkeypatch)
    monkeypatch.setattr(svc, "_check_deep_dive_cache", lambda *a, **k: None, raising=True)
    prep = await svc.prepare_stream_generation(
        session_id="s1", user_message="search the web for news on AAPL", context=None,
        context_type="PORTFOLIO", reference_id=PID, user_id=_USER["id"],
    )
    assert prep["portfolio"] is True and prep["web_turn"] is None
    for key in ("system_instruction", "system_instruction_no_tools"):
        assert PORTFOLIO_DESCRIPTIVE_BOUNDARY in prep[key] and "ANSWER FIRST:" not in prep[key]
    other = await svc.prepare_stream_generation(
        session_id="s1", user_message="hi", context=None, context_type=None, reference_id=None,
        user_id=_USER["id"],
    )
    assert other["portfolio"] is False
    assert PORTFOLIO_DESCRIPTIVE_BOUNDARY not in other["system_instruction"]


# ── end to end through the REAL resolver: the hooks open the gate, and only they do ─────

import test_portfolio_chat_context as _pctx  # noqa: E402 — fixtures + fakes of the owned suite
from test_portfolio_chat_context import earnings, insights, no_quality, sb  # noqa: E402,F401


# The block's own header (the boundary text names "PORTFOLIO DATA" too).
_BLOCK_HEAD = "PORTFOLIO DATA (built by Caydex from the holdings the user entered"


def _real_resolver_svc(monkeypatch) -> ChatService:
    svc = ChatService.__new__(ChatService)
    svc.gemini = _SendGemini(tools_fail=False)
    svc.supabase = object()
    svc.fmp = object()
    svc._get_recent_messages = lambda *a, **k: []
    svc._retrieve_context = AsyncMock(return_value=([], []))
    svc._condense_history = AsyncMock(return_value="")
    svc._is_deep_dive_request = lambda *a, **k: False
    svc._deterministic_widget = AsyncMock(return_value=None)
    return svc


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint_hook", [True, False], ids=["hooked", "no-endpoint-hook"])
async def test_the_hooks_ground_a_turn_end_to_end(monkeypatch, sb, insights, no_quality, earnings,
                                                  endpoint_hook):
    import asyncio

    pcc._clear_memo_for_tests()
    grant_tok = pcc._TURN_GRANT.set(None)
    monkeypatch.setattr(settings, "PORTFOLIO_CHAT_ENABLED", True)
    ai_consent.set_client_ai_consent_version("4")
    try:
        if endpoint_hook:
            d = pcc.authorize_portfolio_turn(
                {"context_type": "PORTFOLIO", "reference_id": _pctx.PID}, None, None,
                user_id=_pctx.UID, session_id="sess-e2e",
            )
            assert d.refusal is None
        svc = _real_resolver_svc(monkeypatch)
        # Through a task, exactly like the send door's `asyncio.wait_for(...)`.
        out = await asyncio.wait_for(svc.generate_response(
            "sess-e2e", "How is this portfolio spread across sectors?",
            context_type="PORTFOLIO", reference_id=_pctx.PID, user_id=_pctx.UID,
        ), timeout=10)
        sys_i = svc.gemini.with_tools[0]["system_instruction"]
        if endpoint_hook:
            assert _BLOCK_HEAD in sys_i and out["context_grounded"] is True
            assert "98765" not in sys_i and "731.2468" not in sys_i  # never an entered amount
            assert out["sources"] == [{"label": "Your portfolio", "detail": None}]
        else:
            assert _BLOCK_HEAD not in sys_i and out["context_grounded"] is False
        assert PORTFOLIO_DESCRIPTIVE_BOUNDARY in sys_i
    finally:
        pcc._TURN_GRANT.reset(grant_tok)
        ai_consent.set_client_ai_consent_version(None)
        pcc._clear_memo_for_tests()
