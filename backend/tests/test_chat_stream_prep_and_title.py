"""
Two parts of the chat doors that run around the answer itself.

* The stream door's PREP (retrieval, the specialist router, the warm-answer lookup) runs before the
  first token. It had no keepalive and no deadline, so an overloaded flash-lite helper held the
  connection silent past iOS's 120 s idle limit while the answer model was healthy.
* The first answer also TITLES the chat. The write used the title read before generation, so a
  rename made while the answer was being written was undone.
"""

import asyncio
import json
from typing import Any, Dict, List

import pytest

import app.api.v1.endpoints.chat as chat_mod
from app.config import settings
from app.database import get_supabase
from app.main import app
from app.services.agents import chat_router
from tests.test_chat_stream_endpoint import (  # noqa: F401 — `harness` is a fixture
    _SESSION,
    _FakeChatService,
    _FakeDB,
    _parse_sse,
    _post,
    _Query,
    harness,
)

_ANSWER = {"content": "A fine answer. " * 5, "tokens_used": 30}


def _before_first_token(raw: str) -> str:
    return raw.split("event: token", 1)[0]


# ── prep ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("multi_agent", [True, False])
def test_a_slow_prep_keeps_the_stream_alive(harness, monkeypatch, multi_agent):
    client, db, quota, _ = harness
    monkeypatch.setattr(settings, "CHAT_STREAM_KEEPALIVE_SECONDS", 0.02)
    monkeypatch.setattr(settings, "CHAT_MULTI_AGENT_ENABLED", multi_agent)
    original = _FakeChatService.prepare_stream_generation

    async def slow(self, **kw):
        await asyncio.sleep(0.2)
        return await original(self, **kw)

    monkeypatch.setattr(_FakeChatService, "prepare_stream_generation", slow)
    r = _post(client)
    assert r.status_code == 200, r.text
    assert _before_first_token(r.text).count(": keepalive") >= 2
    assert [f[0] for f in _parse_sse(r.text)][0] == "meta"
    assert quota.delivered == 1 and quota.refunds == []


def test_a_prompt_prep_sends_no_keepalive(harness, monkeypatch):
    client, *_ = harness
    monkeypatch.setattr(settings, "CHAT_STREAM_KEEPALIVE_SECONDS", 5.0)
    assert ": keepalive" not in _before_first_token(_post(client).text)


def test_a_prep_past_the_turn_budget_hands_over_to_the_fallback(harness, monkeypatch):
    """The deadline ends the wait, cancels the prep, and the normal fallback arm answers."""
    import time
    client, db, quota, _ = harness
    monkeypatch.setattr(settings, "CHAT_STREAM_KEEPALIVE_SECONDS", 0.02)
    real, skew = time.monotonic, {"v": 0.0}
    monkeypatch.setattr(time, "monotonic", lambda: real() + skew["v"])
    budget = chat_mod._stream_budget_seconds()
    order: List[str] = []

    async def hung(self, **kw):
        skew["v"] = budget + 1.0
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            order.append("prep cancelled")
            raise

    async def fallback(self, **kw):
        await asyncio.sleep(0.05)   # room for the cancellation to reach the prep
        order.append("fallback answered")
        return dict(_ANSWER)

    monkeypatch.setattr(_FakeChatService, "prepare_stream_generation", hung)
    monkeypatch.setattr(_FakeChatService, "generate_response", fallback)
    r = _post(client)
    assert r.status_code == 200, r.text
    assert order == ["prep cancelled", "fallback answered"], "an abandoned prep must not run on"
    assert "A fine answer" in r.text and quota.delivered == 1


def test_a_client_leaving_during_prep_stops_the_prep_and_is_refunded(harness, monkeypatch):
    client, db, quota, _ = harness
    monkeypatch.setattr(settings, "CHAT_STREAM_KEEPALIVE_SECONDS", 0.02)
    cancelled: List[bool] = []

    async def hung(self, **kw):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    monkeypatch.setattr(_FakeChatService, "prepare_stream_generation", hung)
    path = f"/api/v1/chat/sessions/{_SESSION}/messages/stream"
    body = json.dumps({"message": "How is Apple doing?"}).encode()
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "server": ("testserver", 80), "client": ("127.0.0.1", 1),
        "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode())],
    }
    state = {"body": False}

    async def receive():
        if not state["body"]:
            state["body"] = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.sleep(0.15)
        return {"type": "http.disconnect"}

    async def send(_message):
        pass

    async def drive():
        await asyncio.wait_for(app(scope, receive, send), 5)
        await asyncio.sleep(0.05)
        return list(cancelled)   # read before the loop closes, which would cancel anything left

    assert asyncio.run(drive()) == [True]
    assert quota.delivered == 0 and len(quota.refunds) == 1 and db.inserted_messages == []


@pytest.mark.asyncio
async def test_a_hung_router_answers_with_the_general_lens(monkeypatch):
    class _Hung:
        async def generate_json(self, *a, **k):
            await asyncio.sleep(30)

    monkeypatch.setattr(chat_router, "_ROUTER_TIMEOUT_SECONDS", 0.05)
    route = await asyncio.wait_for(chat_router.route_question(_Hung(), "Is AAPL cheap?"), 2)
    assert route["specialists"] == ["general"] and route["degraded"] is True


# ── the first question becomes the title ─────────────────────────────────────

class _TitleQuery(_Query):
    """Applies the filters of a `chat_sessions` update to the stored row, like PostgREST."""

    def __init__(self, db, table):
        super().__init__(db, table)
        self.filters: List[tuple] = []

    def eq(self, column, value):
        assert value is not None, "PostgREST renders eq(None) as the TEXT None; use is_"
        self.filters.append((column, value))
        return self

    def is_(self, column, value):
        if "widget" in str(column):
            return super().is_(column, value)
        assert value == "null"
        self.filters.append((column, None))
        return self

    def execute(self):
        result = super().execute()
        if self.table == "chat_sessions" and self.op == "update":
            row = self.db.stored
            if all(row.get(c, v) == v for c, v in self.filters if c != "id"):
                row.update(self.payload)
        return result


class _TitleDB(_FakeDB):
    def __init__(self, session_row: Dict[str, Any], stored_title):
        super().__init__(session_row)
        self.stored = {**session_row, "title": stored_title}

    def table(self, name):
        return _TitleQuery(self, name)


def _ask(client, door):
    if door == "stream":
        return _post(client)
    return client.post(f"/api/v1/chat/sessions/{_SESSION}/messages",
                       json={"message": "How is Apple doing?"})


@pytest.mark.parametrize("door", ["stream", "send"])
@pytest.mark.parametrize("read,stored,count,renamed", [
    ("New Chat", "New Chat", 0, True),
    (None, None, 0, True),
    ("Chat about AAPL", "Chat about AAPL", 0, True),
    ("New Chat", "My AAPL notes", 0, False),   # renamed while the answer was being written
    (None, "My AAPL notes", 0, False),
    ("My AAPL notes", "My AAPL notes", 0, False),
    ("New Chat", "New Chat", 2, False),        # not the first exchange
])
def test_the_auto_title_never_overwrites_a_rename(harness, door, read, stored, count, renamed):
    client, base, quota, _ = harness
    _FakeChatService.fallback_result = dict(_ANSWER)
    db = _TitleDB({**base.session_row, "title": read, "message_count": count}, stored)
    app.dependency_overrides[get_supabase] = lambda: db
    r = _ask(client, door)
    assert r.status_code == 200, r.text
    assert (db.stored["title"] == stored) is not renamed
    assert db.stored["preview_message"], "the preview is written whatever the title did"
    assert quota.delivered == 1


@pytest.mark.parametrize("door", ["stream", "send"])
def test_a_failed_title_write_costs_only_the_title(harness, monkeypatch, door):
    client, base, quota, _ = harness
    _FakeChatService.fallback_result = dict(_ANSWER)
    snapshots: List[bool] = []
    monkeypatch.setattr(chat_mod, "_persist_context_snapshot", lambda *a, **k: snapshots.append(True))

    class _Broken(_TitleQuery):
        def execute(self):
            if self.op == "update" and "title" in self.payload:
                raise RuntimeError("write failed")
            return super().execute()

    class _DB(_TitleDB):
        def table(self, name):
            return _Broken(self, name)

    db = _DB({**base.session_row, "title": None, "message_count": 0}, None)
    app.dependency_overrides[get_supabase] = lambda: db
    r = _ask(client, door)
    assert r.status_code == 200, r.text
    assert snapshots == [True] and quota.delivered == 1 and quota.refunds == []
