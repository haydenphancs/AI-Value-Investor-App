"""ONE real request through `POST /chat/sessions/{id}/messages/stream` (2026-09-11).

WHY THIS FILE EXISTS
--------------------
34 `test_chat_*.py` files and not one of them invoked the 600-line SSE generator: every test
called a private helper or AST-scanned the source. Frame ORDER, the settlement ORDER (persist →
refund decision → credits frame → done) and the replay branches were pinned by structure only.
This drives the handler through FastAPI's TestClient with every collaborator stubbed at its
seam — no Gemini, no Supabase, no FMP — and asserts on the frames the client actually sees.

Stubs (each at the binding the handler resolves, per .claude/rules/testing.md):
  * `get_chat_identity` / `get_supabase` / the `ChatRateLimit` checker → dependency overrides;
  * `chat._claim_chat_quota` → a recording quota (refunds, delivered);
  * `chat.route_question` → a fixed single/general route;
  * `app.services.chat_service.ChatService` (imported INSIDE event_gen) → a fake whose
    `gemini.stream_agentic` yields scripted thought/answer/tool events;
  * `app.services.chat_starter_warm_service.lookup` → miss (or a tripwire);
  * the reader-lens / memory / token-accounting helpers → no-ops;
  * the unanswered-turn refund (2026-10-09): its judge is the fake gemini's `generate_json`
    (answers "answered" unless a test scripts otherwise) and its per-account allowance is
    `_FakeBudget`, patched at `chat_answer_coverage.get_chat_budget_service`.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

import app.api.v1.endpoints.chat as chat_mod
from app.database import get_supabase
from app.dependencies import ChatRateLimit, get_chat_identity
from app.main import app

_USER = {"id": "11111111-1111-1111-1111-111111111111", "is_guest": False, "tier": "pro",
         "email": "t@example.com"}
_SESSION = "22222222-2222-2222-2222-222222222222"


# ── a permissive fluent Supabase fake ────────────────────────────────────────

class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db: "_FakeDB", table: str):
        self.db, self.table, self.op, self.payload = db, table, "select", None
        self.columns = ""
        # Recorded so a follow-up's read of the previous questions can be checked: its filters, order and size.
        self.filters: List[tuple] = []
        self.desc: Optional[bool] = None
        self.row_limit: Optional[int] = None

    def eq(self, column, value):
        self.filters.append((column, value))
        return self

    def order(self, column, desc=False, **k):
        self.desc = bool(desc)
        return self

    def limit(self, n, **k):
        self.row_limit = n
        return self

    def select(self, *cols, **k):
        # Recorded so the unanswered check's history read (the one select naming the
        # `web_searched` JSON path) can be answered from `db.prior_rows`.
        self.columns = str(cols[0]) if cols else ""
        return self

    def __getattr__(self, name):
        # eq / neq / in_ / gte / lte / order / limit / range / single / maybe_single
        def _chain(*a, **k):
            return self
        return _chain

    # The E7 card probe: `.not_.is_("rich_content->widget", "null")` on chat_messages.
    @property
    def not_(self):
        return self

    def is_(self, column, value):
        if "widget" in str(column):
            self.op = "select-card-probe"
        return self

    def insert(self, rows):
        self.op, self.payload = "insert", rows
        return self

    def update(self, patch):
        self.op, self.payload = "update", patch
        return self

    def upsert(self, rows, **k):
        self.op, self.payload = "upsert", rows
        return self

    def execute(self):
        self.db.calls.append((self.table, self.op, self.payload))
        if self.table == "chat_sessions" and self.op == "select":
            return _Result(dict(self.db.session_row))
        if self.table == "chat_messages" and self.op == "select-card-probe":
            # A prior assistant row with a card exists unless a test says otherwise —
            # the common case for a later turn of a grounded session.
            return _Result([{"id": "prior-card"}] if self.db.prior_card else [])
        if self.table == "chat_messages" and self.op == "select" and "web_searched" in self.columns:
            # The unanswered check's history read (`chat._previous_turn_loader`).
            return _Result([dict(r) for r in self.db.prior_rows])
        if self.table == "chat_messages" and self.op == "select" and self.columns == "content":
            # A follow-up's read of the user's previous questions (`chat._follow_up_asks_a_decision`): only this
            # session's user rows, newest first when asked so, as many as asked.
            self.db.question_reads.append(
                {"filters": list(self.filters), "desc": self.desc, "limit": self.row_limit})
            if isinstance(self.db.prior_questions, BaseException):
                raise self.db.prior_questions
            if ("session_id", _SESSION) not in self.filters or ("role", "user") not in self.filters:
                return _Result([])
            rows = [{"content": q} for q in self.db.prior_questions]
            if self.desc is not True:
                rows.reverse()
            return _Result(rows if self.row_limit is None else rows[:self.row_limit])
        if self.table == "chat_messages" and self.op == "insert":
            out = []
            for i, row in enumerate(self.payload if isinstance(self.payload, list) else [self.payload]):
                out.append({**row, "id": f"msg-{len(self.db.calls)}-{i}"})
            self.db.inserted_messages.extend(out)
            return _Result(out)
        return _Result([])


class _FakeDB:
    def __init__(self, session_row: Dict[str, Any]):
        self.session_row = session_row
        self.calls: List[tuple] = []
        self.inserted_messages: List[Dict[str, Any]] = []
        self.prior_card = True   # a later grounded turn already has a card on file
        # The history the unanswered check reads (newest first, as the query orders it).
        self.prior_rows: List[Dict[str, Any]] = []
        # The user's previous questions a follow-up reads (newest first), or an error the read raises; and each
        # such read, as made.
        self.prior_questions: Any = []
        self.question_reads: List[Dict[str, Any]] = []

    def table(self, name: str) -> _Query:
        return _Query(self, name)


# ── the quota + chat service fakes ───────────────────────────────────────────

class _Quota:
    """Mirrors `_ChatQuota`'s ONE-SHOT settlement: the real `refund_once` / `settle_no_cost`
    return after the first call (`_settled`), so a later backstop (the `finally` in
    `_metered_stream`) is a no-op. Without the flag the fake recorded a second entry on
    every error-site path and no exact reason list was assertable — which is how four
    stream-door refund sites went untested (F12-5). `every_call` keeps the raw log."""

    def __init__(self):
        self.refunds: List[str] = []      # `refund_once`: the turn never arrived (first only)
        self.settled: List[str] = []      # `settle_no_cost`: delivered, but cost nothing
        self.every_call: List[str] = []   # every settlement attempt, in order
        self.delivered = 0
        self._settled = False

    def refund_once(self, reason: str) -> None:
        self.every_call.append(f"refund:{reason}")
        if self._settled:
            return
        self._settled = True
        self.refunds.append(reason)

    def settle_no_cost(self, reason: str) -> None:
        self.every_call.append(f"settle:{reason}")
        if self._settled:
            return
        self._settled = True
        self.settled.append(reason)

    def on_delivered(self) -> None:
        self.delivered += 1

    def cost_frame(self) -> Dict[str, Any]:
        gone = self.refunds or self.settled
        return {"outcome": "refunded" if gone else "charged",
                "credits": 0 if gone else 1, "balance": 41}

    def cost_payload(self):
        return None

    @property
    def charged(self) -> bool:
        return not (self.refunds or self.settled)

    # What the unanswered check reads off the real `_ChatQuota` (2026-10-09).
    @property
    def outcome(self) -> str:
        return "refunded" if (self.refunds or self.settled) else "charged"

    @property
    def is_settled(self) -> bool:
        return self._settled

    @property
    def is_refunded(self) -> bool:
        return bool(self.refunds or self.settled)


class _FakeBudget:
    """The unanswered check's per-account allowance (`chat_budget_service`'s two RPCs), in
    memory: `try_claim_turn` answers the new count or -1 at the cap, `refund_turn` floors at 0."""

    current: "Optional[_FakeBudget]" = None

    def __init__(self):
        self.counts: Dict[str, int] = {}
        self.claims: List[tuple] = []
        self.releases: List[str] = []
        self.claim_raises: Optional[BaseException] = None
        self.claim_delay = 0.0   # a slow claim RPC (it runs in the money section's thread)

    def try_claim_turn(self, bucket_key, limit=None):
        self.claims.append((bucket_key, limit))
        if self.claim_delay:
            import time as _t
            _t.sleep(self.claim_delay)
        if self.claim_raises is not None:
            raise self.claim_raises
        n = self.counts.get(bucket_key, 0)
        if limit is not None and n >= limit:
            return -1
        self.counts[bucket_key] = n + 1
        return n + 1

    def refund_turn(self, bucket_key):
        self.releases.append(bucket_key)
        self.counts[bucket_key] = max(0, self.counts.get(bucket_key, 0) - 1)


def _events(*evs):
    async def _gen(*a, **k):
        for e in evs:
            yield e
    return _gen


_ANSWERED = '{"main_question_answered": true, "reason": "answered"}'
_UNANSWERED = '{"main_question_answered": false, "reason": "no_data"}'


class _FakeGemini:
    # The continuation round (`stream_text`) a CUT answer triggers. Class-level knobs,
    # reset by the harness: the events it streams, or whether it raises on first read.
    continue_events: List[Any] = []
    continue_raises: bool = False
    continue_calls: List[Dict[str, Any]] = []
    # The unanswered check's judge (`generate_json`, the only JSON call this harness makes):
    # the verdict text it answers, an exception it raises instead, and every call's kwargs.
    coverage_text: Any = _ANSWERED
    coverage_raises: Optional[BaseException] = None
    coverage_calls: List[Dict[str, Any]] = []

    async def generate_json(self, prompt, **kwargs):
        cls = type(self)
        cls.coverage_calls.append({"prompt": prompt, **kwargs})
        if cls.coverage_raises is not None:
            raise cls.coverage_raises
        return {"text": cls.coverage_text}

    def __init__(self, events):
        self._events = events
        self.stream_calls: List[Dict[str, Any]] = []
        self.model_name = "gemini-2.5-flash"

    def stream_agentic(self, prompt, **kwargs):
        self.stream_calls.append({"prompt": prompt, **kwargs})
        return _events(*self._events)()

    def stream_text(self, prompt, **kwargs):
        cls = type(self)
        cls.continue_calls.append({"prompt": prompt, **kwargs})

        async def _gen():
            if cls.continue_raises:
                raise RuntimeError("continuation exploded")
            for e in cls.continue_events:
                yield e
        return _gen()


class _FakeChatService:
    prep_overrides: Dict[str, Any] = {}
    events: List[Any] = []
    instances: List["_FakeChatService"] = []
    # The stream→non-stream fallback (`generate_response`). None → the fallback raises, as
    # the original fake did; a dict → returned. `synthesis_signal` makes a fake
    # `stream_synthesis` set `signals["degraded"]` before streaming `events`.
    fallback_result: Any = None
    synthesis_signal: Any = None
    synthesis_raises: bool = False

    def __init__(self):
        self.gemini = _FakeGemini(list(type(self).events))
        self.prep_calls: List[Dict[str, Any]] = []
        self.suggestion_calls = 0
        self.fallback_calls = 0
        type(self).instances.append(self)

    async def generate_response(self, **kw):
        self.fallback_calls += 1
        self.fallback_kwargs = dict(kw)
        if type(self).fallback_result is None:
            raise RuntimeError("no fallback configured")
        return dict(type(self).fallback_result)

    def stream_synthesis(self, prep, user_message, route, tools, handlers, signals=None):
        cls = type(self)
        if signals is not None and cls.synthesis_signal:
            signals["degraded"] = cls.synthesis_signal

        async def _gen():
            if cls.synthesis_raises:
                raise RuntimeError("merge exploded")
            for e in cls.events:
                yield e
        return _gen()

    async def prepare_stream_generation(self, **kw):
        self.prep_calls.append(kw)
        prep = {
            "prompt": "PROMPT", "system_instruction": "SYS", "citations": None,
            "widget": None, "sources": None, "asset_type": "NORMAL",
            "is_deep_dive": False, "deep_dive_cached": None, "grounded": False,
            "server_grounded": False,
        }
        prep.update(type(self).prep_overrides)
        return prep

    async def generate_followup_suggestions(self, *a, **k):
        self.suggestion_calls += 1
        return ["What about its margins?", "How does it compare to peers?"]

    def _upsert_deep_dive_cache(self, *a, **k):
        pass

    async def refresh_widget(self, widget):
        # The real one re-fetches a stored card by symbol; tests replace it per case.
        return widget

    @staticmethod
    def _chat_symbol(raw):
        return str(raw or "").upper()


def _parse_sse(text: str) -> List[tuple[str, Dict[str, Any]]]:
    frames = []
    for chunk in text.strip().split("\n\n"):
        ev = data = None
        for line in chunk.splitlines():
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if ev:
            frames.append((ev, data))
    return frames


@pytest.fixture
def harness(monkeypatch):
    """Wire every seam; yield (client, db, quota, warm_calls)."""
    db = _FakeDB({
        "id": _SESSION, "user_id": _USER["id"], "session_type": "NORMAL", "stock_id": None,
        "context_type": None, "reference_id": None, "context_snapshot": None,
        "memory_summary": None, "memory_summary_upto": None, "message_count": 0,
    })
    quota = _Quota()
    warm_calls: List[str] = []

    app.dependency_overrides[get_chat_identity] = lambda: _USER
    app.dependency_overrides[get_supabase] = lambda: db
    app.dependency_overrides[ChatRateLimit.dependency] = lambda: None

    monkeypatch.setattr(chat_mod, "_claim_chat_quota", lambda *a, **k: (quota, None))
    # `route_question` is imported INSIDE event_gen from chat_router, so patch that module.
    import app.services.agents.chat_router as router
    # A REAL specialist, so the `routing` frame is emitted (a general route sends none) and
    # `apply_specialist` appends a lens to the system instruction.
    monkeypatch.setattr(router, "route_question",
                        _async_value({"specialists": ["valuation"], "mode": "single",
                                      "labels": ["Valuation"], "degraded": False}))
    monkeypatch.setattr(chat_mod, "_reader_lens_for_async", _async_value(None))
    monkeypatch.setattr(chat_mod, "_record_memory_facts_async", _async_value(None))
    monkeypatch.setattr(chat_mod, "_record_chat_tokens", lambda *a, **k: None)
    monkeypatch.setattr(chat_mod, "_persist_context_snapshot", lambda *a, **k: None)

    import app.services.chat_service as cs
    import app.services.chat_starter_warm_service as warm
    _FakeChatService.instances = []
    _FakeChatService.prep_overrides = {}
    _FakeChatService.fallback_result = None
    _FakeChatService.synthesis_signal = None
    _FakeChatService.synthesis_raises = False
    _FakeGemini.continue_events = []
    _FakeGemini.continue_raises = False
    _FakeGemini.continue_calls = []
    _FakeGemini.coverage_text = _ANSWERED
    _FakeGemini.coverage_raises = None
    _FakeGemini.coverage_calls = []
    # A real thought summary: a bold step title, then its reasoning. Only the TITLE is ever
    # sent or stored (owner 2026-12-21, `chat_thought_titles`).
    _FakeChatService.events = [("thought", "**Checking Apple's numbers**\n\nLet me check."),
                               ("answer", "Apple is "), ("answer", "doing fine.")]
    monkeypatch.setattr(cs, "ChatService", _FakeChatService)
    # The unanswered check's allowance: never the real budget RPC (hermetic suite).
    import app.services.chat_answer_coverage as coverage_mod
    _FakeBudget.current = _FakeBudget()
    monkeypatch.setattr(coverage_mod, "get_chat_budget_service", lambda: _FakeBudget.current)

    async def _lookup(q):
        warm_calls.append(q)
        return None
    monkeypatch.setattr(warm, "lookup", _lookup)

    client = TestClient(app)  # no context manager: the lifespan must not run
    try:
        yield client, db, quota, warm_calls
    finally:
        app.dependency_overrides.pop(get_chat_identity, None)
        app.dependency_overrides.pop(get_supabase, None)
        app.dependency_overrides.pop(ChatRateLimit.dependency, None)


def _async_value(value):
    async def _f(*a, **k):
        return value
    return _f


def _post(client: TestClient, message: str = "How is Apple doing?", **body):
    return client.post(
        f"/api/v1/chat/sessions/{_SESSION}/messages/stream",
        json={"message": message, **body},
        headers={"Authorization": "Bearer test"},
    )


# ── the frames a real turn produces, in order ────────────────────────────────

def test_a_streamed_turn_emits_the_documented_frame_order_and_persists_once(harness):
    client, db, quota, _ = harness
    r = _post(client)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")

    frames = _parse_sse(r.text)
    names = [f[0] for f in frames]
    assert names[0] == "meta"
    assert names[-1] == "done"
    assert names[-2] == "credits", "the credits frame lands right before done"
    assert "routing" in names and "reasoning" in names and "token" in names
    assert names.index("routing") < names.index("token")
    # The thinking card gets the step title, never the reasoning under it.
    assert [d["delta"] for e, d in frames if e == "reasoning"] == ["**Checking Apple's numbers**\n\n"]
    assert "Let me check." not in r.text
    assert names.index("suggestions") < names.index("credits")

    meta = frames[0][1]
    assert meta["session_id"] == _SESSION and meta["user_message"] == "How is Apple doing?"

    routing = [d for e, d in frames if e == "routing"][0]
    assert routing.get("labels") == ["Valuation"] or "Valuation" in json.dumps(routing)

    done = frames[-1][1]["message"]
    assert done["role"] == "assistant"
    assert done["content"].startswith("Apple is doing fine.")
    # The specialist lens reached the model: apply_specialist appends it to the system prompt.
    sent = _FakeChatService.instances[-1].gemini.stream_calls[0]
    assert "VALUATION lens" in sent["system_instruction"]
    assert done["suggestions"] == ["What about its margins?", "How does it compare to peers?"]

    # Exactly ONE two-row insert, user first.
    inserts = [c for c in db.calls if c[0] == "chat_messages" and c[1] == "insert"]
    assert len(inserts) == 1 and [r["role"] for r in inserts[0][2]] == ["user", "assistant"]
    assert quota.refunds == [] and quota.delivered == 1


def test_a_normal_turn_is_charged_not_refunded(harness):
    client, db, quota, _ = harness
    r = _post(client)
    credits = [d for e, d in _parse_sse(r.text) if e == "credits"][0]
    assert credits["outcome"] == "charged" and credits["credits"] == 1
    assert quota.refunds == []


# ── the settlement branches this file exists to pin ───────────────────────────

def test_a_streamed_deep_dive_cache_hit_is_refunded(harness):
    """The replay branch never set tokens_used, so the `== 0` refund gate was dead on the
    default streaming path while the non-streaming endpoint refunded the same hit."""
    client, db, quota, _ = harness
    db.session_row.update({"stock_id": "SPY", "context_type": "ETF", "reference_id": "SPY"})
    _FakeChatService.prep_overrides = {
        "asset_type": "ETF", "is_deep_dive": True,
        "deep_dive_cached": "CACHED BRIEF " * 30,
    }
    r = _post(client, "Give me a deep dive on SPY", context="SPY $500 +1%")
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    # A DELIVERED no-cost turn settles through `settle_no_cost` (never re-grants a free
    # follow-up), not through the never-arrived `refund_once`.
    assert quota.settled == ["chat_cache_hit"] and quota.refunds == [], (quota.settled, quota.refunds)
    credits = [d for e, d in frames if e == "credits"][0]
    assert credits["outcome"] == "refunded" and credits["credits"] == 0
    # Zero Gemini: the fake's stream_agentic was never called.
    assert _FakeChatService.instances[-1].gemini.stream_calls == []
    assert frames[-1][1]["message"]["content"].startswith("CACHED BRIEF")


def test_a_grounded_session_never_consults_the_warm_starter_cache(harness):
    """Warmed rows are written by the GLOBAL chat with no screen behind them; the same words
    inside a stock session must not replay them and discard the grounding."""
    client, db, quota, warm_calls = harness
    db.session_row.update({"stock_id": "AAPL", "context_type": "STOCK", "reference_id": "AAPL"})
    _FakeChatService.prep_overrides = {"asset_type": "STOCK", "grounded": True}
    r = _post(client, "What's hot today?", context="AAPL $230 +2%")
    assert r.status_code == 200
    assert warm_calls == [], "warm lookup must be skipped for a grounded turn"


def test_an_ungrounded_global_turn_does_consult_the_warm_cache(harness):
    client, db, quota, warm_calls = harness
    r = _post(client, "What's hot today?")
    assert r.status_code == 200
    assert warm_calls == ["What's hot today?"]


@pytest.mark.parametrize("lens_kwargs", [
    {"block": "\n\nUSER PREFERENCES (…):\n- Topics they follow: energy.\n"},
    # A style choice alone (no topics) is still a lens: the chip must be answered live.
    {"answer_depth": "deep"},
])
def test_a_reader_with_a_lens_never_gets_the_shared_starter_answer(harness, monkeypatch, lens_kwargs):
    """Owner decision 2026-11-15 ("Answer live"): a warmed row is ONE answer written for
    everyone, so a reader with personalized explanations on gets their chip answered live —
    with their preferences — not the shared replay. The lens still reaches prep."""
    from app.services.agents.investor_profile_prompt import ReaderLens

    client, db, quota, warm_calls = harness
    lens = ReaderLens(**lens_kwargs)
    monkeypatch.setattr(chat_mod, "_reader_lens_for_async", _async_value(lens))
    r = _post(client, "What's hot today?")
    assert r.status_code == 200
    assert warm_calls == [], "a reader with a lens was served the shared starter answer"
    prep_calls = _FakeChatService.instances[-1].prep_calls
    assert prep_calls and prep_calls[-1]["reader_lens"] == lens


def test_a_bad_session_is_a_json_404_not_an_sse_frame(harness):
    client, db, quota, _ = harness

    class _NoRow(_FakeDB):
        def table(self, name):
            q = super().table(name)
            if name == "chat_sessions":
                q.execute = lambda: _Result(None)
            return q

    app.dependency_overrides[get_supabase] = lambda: _NoRow(db.session_row)
    r = _post(client)
    assert r.status_code == 404
    assert quota.refunds == [] and quota.delivered == 0


# ── F12-12: the pre-flight refusals are JSON at the endpoint, on BOTH doors ──────
#
# `_claim_chat_quota` answers 402 INSUFFICIENT_CREDITS / 409 SYSTEM_BUSY as a JSONResponse
# BEFORE the stream opens (iOS decodes bodies only for 400/402/403/409). Nothing drove
# that at the endpoint: a refactor that deferred the return into the SSE body would have
# turned the friendly 402 into an `error` frame with every unit test green.


@pytest.mark.parametrize("door", ["stream", "send"])
@pytest.mark.parametrize("code, status, kwargs", [
    ("INSUFFICIENT_CREDITS", 402, {}),                 # no explicit status: pins the default
    ("SYSTEM_BUSY", 409, {"status_code": 409}),
])
def test_a_preflight_refusal_is_a_json_status_not_an_sse_frame(harness, monkeypatch, door, code, status, kwargs):
    from app.api.error_response import ErrorCode, make_error_response

    client, db, quota, _ = harness
    refusal = make_error_response(getattr(ErrorCode, code), message="refused", **kwargs)
    monkeypatch.setattr(chat_mod, "_claim_chat_quota", lambda *a, **k: (None, refusal))
    path = f"/api/v1/chat/sessions/{_SESSION}/messages" + ("/stream" if door == "stream" else "")
    r = client.post(path, json={"message": "How is Apple doing?"},
                    headers={"Authorization": "Bearer test"})
    assert r.status_code == status
    assert r.headers["content-type"].startswith("application/json"), r.headers
    assert r.json()["error_code"] == code
    assert db.inserted_messages == [], "nothing persisted for a refused turn"
    assert _FakeChatService.instances == [], "no generation was started"
    assert quota.refunds == [] and quota.delivered == 0, "the harness quota was never touched"


# ── settlement parity between the two doors ───────────────────────────────────

def _route_synthesize(monkeypatch):
    import app.services.agents.chat_router as router
    monkeypatch.setattr(router, "route_question",
                        _async_value({"specialists": ["valuation", "macro"], "mode": "synthesize",
                                      "labels": ["Valuation", "Macro"], "degraded": False}))


def test_a_degraded_fallback_answer_is_settled_no_cost(harness):
    """Stream dies → `generate_response` answers with `degraded="no_tools"` (function calling
    failed, plain text with none of its live data). The non-streaming door refunds exactly
    this result; the stream door used to charge it AND grant a free follow-up."""
    client, db, quota, _ = harness
    _FakeChatService.events = [("answer", "partial…")]
    _FakeChatService.fallback_result = {"content": "Plain answer from memory. " * 3,
                                        "tokens_used": 30, "degraded": "no_tools"}
    # Make the stream raise after one token so the fallback runs.
    async def _boom(*a, **k):
        yield ("answer", "partial…")
        raise RuntimeError("stream died")
    monkeypatch_gemini = _FakeChatService.instances  # (instances are created per request)
    orig = _FakeGemini.stream_agentic
    _FakeGemini.stream_agentic = lambda self, prompt, **kw: _boom()
    try:
        r = _post(client)
    finally:
        _FakeGemini.stream_agentic = orig
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    assert "reset" in [f[0] for f in frames], "the fallback replaces streamed tokens"
    assert quota.settled == ["chat_degraded_no_tools"], (quota.settled, quota.refunds)
    assert quota.refunds == []
    assert frames[-1][1]["message"]["content"].startswith("Plain answer")


def test_a_healthy_fallback_answer_stays_charged(harness):
    """The fallback answered the same prompt at higher cost — not a refund shape."""
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {"content": "Full healthy answer. " * 3, "tokens_used": 80}
    orig = _FakeGemini.stream_agentic
    async def _boom(*a, **k):
        raise RuntimeError("stream died before any token")
        yield  # pragma: no cover
    _FakeGemini.stream_agentic = lambda self, prompt, **kw: _boom()
    try:
        r = _post(client)
    finally:
        _FakeGemini.stream_agentic = orig
    assert r.status_code == 200, r.text
    assert quota.settled == [] and quota.refunds == [] and quota.delivered == 1


def test_a_stale_no_specialists_signal_does_not_refund_a_healthy_fallback(harness, monkeypatch):
    """`stream_synthesis` sets `no_specialists` BEFORE its rescue run; if that rescue then
    raises, the stale marker must not survive into settlement and refund a full fallback."""
    client, db, quota, _ = harness
    _route_synthesize(monkeypatch)
    _FakeChatService.synthesis_signal = "no_specialists"
    _FakeChatService.synthesis_raises = True
    _FakeChatService.fallback_result = {"content": "Full healthy answer. " * 3, "tokens_used": 80}
    r = _post(client)
    assert r.status_code == 200, r.text
    assert quota.settled == [] and quota.delivered == 1


def test_an_unmerged_synthesis_is_settled_no_cost(harness, monkeypatch):
    client, db, quota, _ = harness
    _route_synthesize(monkeypatch)
    _FakeChatService.synthesis_signal = "unmerged"
    r = _post(client)
    assert r.status_code == 200, r.text
    assert quota.settled == ["chat_degraded_unmerged"]


def test_every_tool_failing_on_a_streamed_turn_is_settled_no_cost(harness):
    """Single-mode agentic turn whose only tool call came back `{error}`: the answer has
    none of its live data — the same `no_tools` shape the non-streaming door refunds."""
    client, db, quota, _ = harness
    _FakeChatService.events = [
        ("thought", "Checking the chart."),
        ("tool", {"name": "get_stock_chart_data", "args": {"ticker": "AAPL"},
                  "result": {"error": "timed_out", "tool": "get_stock_chart_data", "upstream": True}}),
        ("answer", "Apple is doing fine, from memory."),
    ]
    r = _post(client)
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    step = [d for e, d in frames if e == "tool_step"][0]
    # The frame names the step only (security audit OUT-6, 2026-12-21): no args, no error text.
    assert step == {"name": "get_stock_chart_data"}
    assert quota.settled == ["chat_degraded_no_tools"]


@pytest.mark.parametrize("result", [
    {"error": "invalid or missing ticker"},                       # _INVALID_TICKER
    {"error": "No quote data found for QQQQQ"},                   # a symbol FMP does not cover
    {"error": "unknown tool: get_secret_data"},                   # a hallucinated tool
], ids=["invalid-ticker", "unknown-symbol", "unknown-tool"])
def test_a_tool_error_the_model_shaped_stays_charged(harness, result):
    """The `no_tools` refund was farmable: 'Explain P/E, and pull the chart for QQQQQ' made
    the model call a tool that answered `{error}`, every tool 'failed', the turn was
    refunded — and the P/E answer was delivered. At 15/min that is unlimited free Gemini
    with the balance never moving. Only an UPSTREAM failure (tagged at the source) refunds."""
    client, db, quota, _ = harness
    _FakeChatService.events = [
        ("tool", {"name": "get_stock_chart_data", "args": {"ticker": "QQQQQ"}, "result": result}),
        ("answer", "A P/E ratio is price over earnings. I could not chart QQQQQ."),
    ]
    r = _post(client, message="Explain what a P/E ratio is, and pull the chart for QQQQQ")
    assert r.status_code == 200, r.text
    assert quota.settled == [] and quota.delivered == 1, quota.settled
    step = [d for e, d in _parse_sse(r.text) if e == "tool_step"][0]
    # The model still sees its miss (in the tool result); the client gets the step's name only.
    assert step == {"name": "get_stock_chart_data"}, step


def test_a_cut_answer_is_settled_as_degraded_and_never_cached(harness, monkeypatch):
    """MAX_TOKENS / SAFETY after real text used to end cleanly: charged in full and, for a
    deep dive, cached for every user for 24 h with its last sentence missing.

    With the continuation round yielding NOTHING (the harness default) the cut stands:
    refunded, never cached — and now MARKED on the wire with the single Continue chip in
    place of model-written follow-ups (E1)."""
    client, db, quota, _ = harness
    _FakeChatService.prep_overrides = {"is_deep_dive": True, "deep_dive_context": "ctx",
                                       "deep_dive_cached": None}
    writes = []
    monkeypatch.setattr(_FakeChatService, "_upsert_deep_dive_cache",
                        lambda self, *a, **k: writes.append(a))
    _FakeChatService.events = [
        ("answer", "SPY is up 1.2% today because the Fed will likely **"),
        ("finish", "MAX_TOKENS"),
    ]
    db.session_row["stock_id"] = "SPY"
    r = _post(client, message="Give me a deep dive on SPY")
    assert r.status_code == 200, r.text
    assert quota.settled == ["chat_degraded_truncated"]
    assert writes == [], "a cut brief must never enter the shared cache"
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done["content"].startswith("SPY is up 1.2%")
    assert done["truncated"] is True
    assert done["suggestions"] == [chat_mod._CONTINUE_CHIP]
    assert _FakeChatService.instances[-1].suggestion_calls == 0, \
        "no model-written chips off a half sentence"
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    assert assistant["rich_content"]["truncated"] is True
    assert assistant["rich_content"]["finish_reason"] == "MAX_TOKENS"
    # The continuation was attempted once, on the tool-less instruction, under the caps.
    assert len(_FakeGemini.continue_calls) == 1
    call = _FakeGemini.continue_calls[0]
    assert "<<<PARTIAL_ANSWER>>>" in call["prompt"] and "SPY is up 1.2%" in call["prompt"]
    assert call["max_output_tokens"] and "thinking_budget" in call
    assert call["usage_tag"].endswith(":continue")


# ── E1: a cut answer is continued in the same turn ───────────────────────────

_CUT_EVENTS = [
    ("thought", "Let me check."),
    ("answer", "A cryptocurrency is deflationary if supply is capped. For Polygon (MATIC), the"),
    ("finish", "MAX_TOKENS"),
]


def test_a_cut_answer_is_completed_by_one_continuation_round(harness, monkeypatch):
    """The TestFlight MATIC turn: cut at "For Polygon (MATIC), the". The continuation
    streams the rest into the SAME turn — complete answer, no refund, normal chips, no
    truncation mark, and a deep dive is cacheable again."""
    client, db, quota, _ = harness
    _FakeChatService.prep_overrides = {"is_deep_dive": True, "deep_dive_context": "ctx",
                                       "deep_dive_cached": None,
                                       "system_instruction_no_tools": "SYS-NO-TOOLS"}
    writes = []
    monkeypatch.setattr(_FakeChatService, "_upsert_deep_dive_cache",
                        lambda self, *a, **k: writes.append(a))
    _FakeChatService.events = list(_CUT_EVENTS)
    _FakeGemini.continue_events = [
        ("thought", "Picking up where I stopped."),   # must NOT reach the client
        ("answer", " supply is uncapped, so it is mildly inflationary."),
    ]
    db.session_row["stock_id"] = "MATIC"
    r = _post(client, message="Is MATIC inflationary?")
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    done = frames[-1][1]["message"]
    assert done["content"].startswith(
        "A cryptocurrency is deflationary if supply is capped. For Polygon (MATIC), the "
        "supply is uncapped, so it is mildly inflationary."
    ), done["content"]
    assert done.get("truncated") is None
    assert quota.settled == [] and quota.delivered == 1, (quota.settled, quota.refunds)
    assert done["suggestions"] == ["What about its margins?", "How does it compare to peers?"]
    assert _FakeChatService.instances[-1].suggestion_calls == 1
    assert len(writes) == 1, "a completed brief is cacheable again"
    # The continuation's text arrived as ordinary token frames, after the cut point…
    tokens = [d["delta"] for e, d in frames if e == "token"]
    assert " supply is uncapped, so it is mildly inflationary." in tokens
    # …and its thought never re-activated the thinking card.
    reasoning = [d["delta"] for e, d in frames if e == "reasoning"]
    assert "Picking up where I stopped." not in reasoning
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    assert "truncated" not in assistant["rich_content"]
    assert "finish_reason" not in assistant["rich_content"]
    call = _FakeGemini.continue_calls[0]
    assert call["system_instruction"] == "SYS-NO-TOOLS", "the data was gathered in round one"


def test_a_continuation_that_is_cut_again_keeps_the_turn_truncated(harness):
    client, db, quota, _ = harness
    _FakeChatService.events = list(_CUT_EVENTS)
    _FakeGemini.continue_events = [("answer", " supply is"), ("finish", "MAX_TOKENS")]
    r = _post(client, message="Is MATIC inflationary?")
    assert r.status_code == 200, r.text
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done["content"].endswith("For Polygon (MATIC), the supply is"), "both fragments kept"
    assert done["truncated"] is True
    assert done["suggestions"] == [chat_mod._CONTINUE_CHIP]
    assert quota.settled == ["chat_degraded_truncated"]
    assert len(_FakeGemini.continue_calls) == 1, "at most one continuation per turn"


def test_a_continuation_that_raises_keeps_the_partial_answer(harness):
    """A failed continuation must never reach the full-regenerate fallback: the partial
    answer the user is reading stands, marked, refunded."""
    client, db, quota, _ = harness
    _FakeChatService.events = list(_CUT_EVENTS)
    _FakeGemini.continue_raises = True
    r = _post(client, message="Is MATIC inflationary?")
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    assert "reset" not in [f[0] for f in frames], "no fallback ran"
    assert _FakeChatService.instances[-1].fallback_calls == 0
    done = frames[-1][1]["message"]
    assert done["content"].endswith("For Polygon (MATIC), the")
    assert done["truncated"] is True and done["suggestions"] == [chat_mod._CONTINUE_CHIP]
    assert quota.settled == ["chat_degraded_truncated"]


def test_a_continuation_with_only_thoughts_is_still_a_cut(harness):
    client, db, quota, _ = harness
    _FakeChatService.events = list(_CUT_EVENTS)
    _FakeGemini.continue_events = [("thought", "Hmm."), ("answer", "   ")]
    r = _post(client, message="Is MATIC inflationary?")
    assert r.status_code == 200, r.text
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done["truncated"] is True
    assert quota.settled == ["chat_degraded_truncated"]


def test_auto_continue_can_be_switched_off(harness, monkeypatch):
    from app.config import settings
    client, db, quota, _ = harness
    monkeypatch.setattr(settings, "CHAT_AUTO_CONTINUE_ENABLED", False)
    _FakeChatService.events = list(_CUT_EVENTS)
    _FakeGemini.continue_events = [("answer", " never used")]
    r = _post(client, message="Is MATIC inflationary?")
    assert r.status_code == 200, r.text
    assert _FakeGemini.continue_calls == []
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done["truncated"] is True and done["suggestions"] == [chat_mod._CONTINUE_CHIP]
    assert quota.settled == ["chat_degraded_truncated"]


def test_a_clean_answer_never_runs_a_continuation_and_carries_no_mark(harness):
    client, db, quota, _ = harness
    _FakeGemini.continue_events = [("answer", " never used")]
    r = _post(client)
    assert r.status_code == 200, r.text
    assert _FakeGemini.continue_calls == []
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done.get("truncated") is None
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    assert "truncated" not in assistant["rich_content"]
    assert "finish_reason" not in assistant["rich_content"]


def test_a_cut_on_an_already_degraded_synthesis_turn_is_still_marked(harness, monkeypatch):
    """`degraded` is first-wins (the ledger keeps `partial_specialists`); the truncation
    mark and the Continue chip key off the finish reason and must not be lost to it."""
    client, db, quota, _ = harness
    _route_synthesize(monkeypatch)
    _FakeChatService.synthesis_signal = "partial_specialists"
    _FakeChatService.events = [("answer", "Merged answer that stops mid"), ("finish", "MAX_TOKENS")]
    r = _post(client)
    assert r.status_code == 200, r.text
    done = _parse_sse(r.text)[-1][1]["message"]
    assert quota.settled == ["chat_degraded_partial_specialists"]
    assert done["truncated"] is True
    assert done["suggestions"] == [chat_mod._CONTINUE_CHIP]
    assert len(_FakeGemini.continue_calls) == 1, "still continued"


def test_a_cut_on_a_degraded_synthesis_turn_completed_by_continuation_keeps_its_ledger_label(harness, monkeypatch):
    client, db, quota, _ = harness
    _route_synthesize(monkeypatch)
    _FakeChatService.synthesis_signal = "partial_specialists"
    _FakeChatService.events = [("answer", "Merged answer that stops mid"), ("finish", "MAX_TOKENS")]
    _FakeGemini.continue_events = [("answer", "-sentence, then finishes.")]
    r = _post(client)
    assert r.status_code == 200, r.text
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done.get("truncated") is None
    assert done["content"].endswith("mid-sentence, then finishes.")
    assert quota.settled == ["chat_degraded_partial_specialists"], "the lens shortfall still refunds"


def test_a_fallback_answer_that_was_cut_is_marked_and_gets_the_continue_chip(harness):
    """The stream died, `generate_response` answered — and ITS answer was cut. The
    non-stream door's verdict (`truncated` + `finish_reason` in the result) is what the
    persisted row reflects; the aborted stream's own cut is discarded with its tokens."""
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {
        "content": "Plain answer that stops mid", "tokens_used": 30,
        "degraded": "truncated", "truncated": True, "finish_reason": "MAX_TOKENS",
    }
    async def _boom(*a, **k):
        yield ("answer", "partial…")
        raise RuntimeError("stream died")
    orig = _FakeGemini.stream_agentic
    _FakeGemini.stream_agentic = lambda self, prompt, **kw: _boom()
    try:
        r = _post(client)
    finally:
        _FakeGemini.stream_agentic = orig
    assert r.status_code == 200, r.text
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done["content"].startswith("Plain answer")
    assert done["truncated"] is True and done["suggestions"] == [chat_mod._CONTINUE_CHIP]
    assert quota.settled == ["chat_degraded_truncated"]
    assert _FakeGemini.continue_calls == [], "a fallback answer is not continued on this door"
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    assert assistant["rich_content"]["finish_reason"] == "MAX_TOKENS"


def test_a_healthy_fallback_after_a_cut_stream_carries_no_mark(harness):
    """The aborted stream was cut, but the fallback answered cleanly: the stream's finish
    reason must be dropped with its tokens, or a complete answer would read as cut."""
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {"content": "Full healthy answer. " * 3, "tokens_used": 80}
    async def _cut_then_die(*a, **k):
        yield ("answer", "partial…")
        yield ("finish", "MAX_TOKENS")
        raise RuntimeError("stream died after the cut")
    orig = _FakeGemini.stream_agentic
    _FakeGemini.stream_agentic = lambda self, prompt, **kw: _cut_then_die()
    try:
        r = _post(client)
    finally:
        _FakeGemini.stream_agentic = orig
    assert r.status_code == 200, r.text
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done.get("truncated") is None
    assert quota.settled == [], quota.settled


def test_the_non_stream_door_marks_a_cut_answer_identically(harness):
    """Same verdict, same row shape, same settlement label as the stream door."""
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {
        "content": "Plain answer that stops mid", "tokens_used": 30,
        "degraded": "truncated", "truncated": True, "finish_reason": "MAX_TOKENS",
    }
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["truncated"] is True
    assert body["suggestions"] == [chat_mod._CONTINUE_CHIP]
    assert quota.settled == ["chat_degraded_truncated"]
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    rich = assistant["rich_content"]
    assert rich["truncated"] is True and rich["finish_reason"] == "MAX_TOKENS"
    assert rich["suggestions"] == [chat_mod._CONTINUE_CHIP]


def test_the_non_stream_door_leaves_a_clean_answer_unmarked(harness):
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {"content": "Plain answer. " * 3, "tokens_used": 30,
                                        "finish_reason": "STOP"}
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code == 200, r.text
    assert r.json().get("truncated") is None
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    assert "truncated" not in assistant["rich_content"]


def test_a_partial_tool_failure_on_a_streamed_turn_stays_charged(harness):
    client, db, quota, _ = harness
    _FakeChatService.events = [
        ("tool", {"name": "get_ticker_news", "args": {"ticker": "AAPL"},
                  "result": {"error": "timed_out"}}),
        ("tool", {"name": "get_stock_chart_data", "args": {"ticker": "AAPL"},
                  "result": {"widget_type": "stock_chart", "ticker": "AAPL"}}),
        ("answer", "Apple is doing fine."),
    ]
    r = _post(client)
    assert r.status_code == 200, r.text
    assert quota.settled == [] and quota.delivered == 1
    done = _parse_sse(r.text)[-1][1]["message"]
    assert (done.get("widgets") or [done.get("widget")])[0]["widget_type"] == "stock_chart"


def test_a_quiet_stream_carries_keepalive_comments(harness, monkeypatch):
    """A synthesis round buffers its specialists and a grounded search may run ~75 s; iOS
    drops the stream after 120 s of silence. Comment frames reset that clock."""
    import asyncio as _aio
    from app.config import settings
    client, db, quota, _ = harness
    monkeypatch.setattr(settings, "CHAT_STREAM_KEEPALIVE_SECONDS", 0.02)

    async def _slow(*a, **k):
        yield ("thought", "thinking…")
        await _aio.sleep(0.12)
        yield ("answer", "Apple is doing fine.")
    orig = _FakeGemini.stream_agentic
    _FakeGemini.stream_agentic = lambda self, prompt, **kw: _slow()
    try:
        r = _post(client)
    finally:
        _FakeGemini.stream_agentic = orig
    assert r.status_code == 200, r.text
    assert r.text.count(": keepalive") >= 2, r.text[:400]
    # Comment lines are invisible to the frame parser: the documented order is intact.
    names = [f[0] for f in _parse_sse(r.text)]
    assert names[0] == "meta" and names[-1] == "done" and "token" in names
    assert quota.settled == [] and quota.delivered == 1


def _keepalives_after_last_token(text: str) -> int:
    """Count `: keepalive` comment lines that sit AFTER the final `event: token` frame and
    BEFORE the `credits` frame — i.e. the ones that cover the post-persist suggestions call."""
    last_token = text.rfind("event: token")
    credits = text.find("event: credits")
    assert last_token >= 0 and credits > last_token, text[:400]
    return text[last_token:credits].count(": keepalive")


def test_the_suggestions_step_after_persist_carries_keepalives(harness, monkeypatch):
    """F01-4. The follow-up-suggestions call runs AFTER the last `token` frame and is one
    awaited Gemini call (2 × 90 s ceilings plus the overload ladder's backoffs). With no
    heartbeat, an overloaded model crossed iOS's 120 s idle timeout in silence: the client
    dropped the socket, removed the bubble the user was reading, and never saw `credits`.
    This exact assertion counted 0 before the fix."""
    import asyncio as _aio
    from app.config import settings
    client, db, quota, _ = harness
    monkeypatch.setattr(settings, "CHAT_STREAM_KEEPALIVE_SECONDS", 0.02)

    async def _slow_suggestions(self, *a, **k):
        self.suggestion_calls += 1
        await _aio.sleep(0.25)
        return ["What about its margins?", "How does it compare to peers?"]
    monkeypatch.setattr(_FakeChatService, "generate_followup_suggestions", _slow_suggestions)

    r = _post(client)
    assert r.status_code == 200, r.text
    assert _keepalives_after_last_token(r.text) >= 2, r.text[-600:]
    frames = _parse_sse(r.text)
    names = [f[0] for f in frames]
    assert names[-2:] == ["credits", "done"]
    # The chips still arrive, live and in `done`, and the turn is still charged once.
    assert "suggestions" in names
    done = frames[-1][1]["message"]
    assert done["rich_content"]["suggestions"] == ["What about its margins?", "How does it compare to peers?"]
    assert quota.settled == [] and quota.delivered == 1
    assert _FakeChatService.instances[-1].suggestion_calls == 1


def test_a_suggestions_call_that_outruns_the_turn_budget_is_cancelled_not_awaited(harness, monkeypatch):
    """Chips are best-effort: a call that outlives the turn deadline is cancelled and the
    turn completes without them — never a hung stream, never a lost `credits`/`done`."""
    import asyncio as _aio
    from app.config import settings
    client, db, quota, _ = harness
    monkeypatch.setattr(settings, "CHAT_STREAM_KEEPALIVE_SECONDS", 0.02)
    # The deadline is max(now+5, min(started+STREAM_BUDGET, now+SEND_BUDGET)) and is
    # computed BEFORE the suggestions task first runs. Rather than waiting 50 s of wall
    # time (or shrinking the budgets, which also starves the answer pump that runs under
    # the same STREAM_BUDGET), the suggestions call jumps the monotonic clock past it.
    import time as _t
    real = _t.monotonic
    skew = {"v": 0.0}
    monkeypatch.setattr(_t, "monotonic", lambda: real() + skew["v"])
    budget = max(5.0, min(settings.CHAT_STREAM_BUDGET_SECONDS, settings.CHAT_SEND_BUDGET_SECONDS))

    cancelled = {"v": False}

    async def _hung(self, *a, **k):
        self.suggestion_calls += 1
        skew["v"] = budget + 10.0         # the whole turn budget is now behind us
        try:
            await _aio.sleep(30)
        except _aio.CancelledError:
            cancelled["v"] = True
            raise
        return ["never"]
    monkeypatch.setattr(_FakeChatService, "generate_followup_suggestions", _hung)

    r = _post(client)
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    names = [f[0] for f in frames]
    assert names[-2:] == ["credits", "done"], names
    assert "token" in names and _FakeChatService.instances[-1].fallback_calls == 0
    assert "suggestions" not in names
    assert frames[-1][1]["message"]["rich_content"].get("suggestions") is None
    assert cancelled["v"] is True, "the orphaned Gemini call was left running"
    assert quota.settled == [] and quota.delivered == 1


def test_a_budget_overrun_is_logged_once_and_never_reads_a_pending_task(harness, monkeypatch, caplog):
    """W2 regress-A-1: after the deadline's `cancel()` the task is still pending, so
    `.result()` raised InvalidStateError into the generic except — the same "no chips"
    outcome, reached through a misleading second warning on every overrun."""
    import asyncio as _aio
    import logging as _logging
    from app.config import settings
    client, db, quota, _ = harness
    monkeypatch.setattr(settings, "CHAT_STREAM_KEEPALIVE_SECONDS", 0.02)
    import time as _t
    real = _t.monotonic
    skew = {"v": 0.0}
    monkeypatch.setattr(_t, "monotonic", lambda: real() + skew["v"])
    budget = max(5.0, min(settings.CHAT_STREAM_BUDGET_SECONDS, settings.CHAT_SEND_BUDGET_SECONDS))

    async def _hung(self, *a, **k):
        self.suggestion_calls += 1
        skew["v"] = budget + 10.0
        await _aio.sleep(30)
        return ["never"]
    monkeypatch.setattr(_FakeChatService, "generate_followup_suggestions", _hung)

    with caplog.at_level(_logging.WARNING, logger="app.api.v1.endpoints.chat"):
        r = _post(client)
    assert r.status_code == 200
    names = [f[0] for f in _parse_sse(r.text)]
    assert names[-2:] == ["credits", "done"] and "suggestions" not in names
    msgs = [rec.getMessage() for rec in caplog.records if rec.name == "app.api.v1.endpoints.chat"]
    assert any("exceeded the turn budget" in m for m in msgs)
    assert not any("InvalidStateError" in m for m in msgs), msgs
    assert not any("suggestions step failed" in m for m in msgs), msgs


def test_a_suggestions_failure_still_delivers_credits_and_done(harness, monkeypatch):
    client, db, quota, _ = harness

    async def _boom(self, *a, **k):
        raise RuntimeError("flash-lite 503")
    monkeypatch.setattr(_FakeChatService, "generate_followup_suggestions", _boom)
    r = _post(client)
    assert r.status_code == 200, r.text
    names = [f[0] for f in _parse_sse(r.text)]
    assert names[-2:] == ["credits", "done"] and "suggestions" not in names
    assert quota.settled == [] and quota.delivered == 1


def test_a_quiet_stream_with_a_fast_suggestions_call_emits_no_stray_keepalive(harness, monkeypatch):
    """Control: a prompt suggestions call yields no comment frames after the last token."""
    from app.config import settings
    client, db, quota, _ = harness
    monkeypatch.setattr(settings, "CHAT_STREAM_KEEPALIVE_SECONDS", 5.0)
    r = _post(client)
    assert r.status_code == 200, r.text
    assert _keepalives_after_last_token(r.text) == 0


def test_the_stream_is_never_gzip_buffered_for_a_gzip_accepting_client(harness):
    """`GZipMiddleware` is registered app-wide (main.py) and Starlette's streaming gzip path
    never flushes zlib between chunks, so for any client that advertises gzip — iOS's
    URLSession does by default — every frame and every keepalive sat in the compressor until
    the generator closed. Measured on prod 2026-09-12: `meta` arrived at the END of a 14 s
    turn; declining gzip made the same turn stream from 0.56 s. The endpoint declares
    `Content-Encoding: identity`, which the middleware passes through untouched.

    TestClient runs the whole app before returning, so this drives the REAL ASGI app (with
    the harness's overrides) and records every `http.response.body` message: the first
    non-empty body must be plain `event: meta` text — not the gzip magic bytes — and the
    frames must arrive as separate messages (one per yield), which is what "streaming"
    means to the client."""
    import asyncio as _aio
    client, db, quota, _ = harness
    body = json.dumps({"message": "How is Apple doing?"}).encode()
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": f"/api/v1/chat/sessions/{_SESSION}/messages/stream",
        "raw_path": f"/api/v1/chat/sessions/{_SESSION}/messages/stream".encode(),
        "query_string": b"", "root_path": "", "server": ("testserver", 80), "client": ("127.0.0.1", 1),
        "headers": [
            (b"host", b"testserver"), (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()), (b"accept", b"text/event-stream"),
            (b"accept-encoding", b"gzip, deflate, br"),
        ],
    }
    sent: List[Dict[str, Any]] = []
    delivered = {"body": False}

    async def receive():
        if delivered["body"]:
            await _aio.sleep(3600)  # no disconnect: the app must finish on its own
        delivered["body"] = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        sent.append(message)

    _aio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 200, start
    headers = {k.decode().lower(): v.decode() for k, v in start["headers"]}
    assert headers.get("content-encoding") == "identity", headers
    bodies = [m.get("body", b"") for m in sent if m["type"] == "http.response.body"]
    non_empty = [b for b in bodies if b]
    assert non_empty[0][:2] != b"\x1f\x8b", "first body chunk is a gzip header"
    assert non_empty[0].startswith(b"event: meta\n"), non_empty[0][:80]
    # One ASGI message per yielded frame — the pump did not collapse into a single flush.
    assert len(non_empty) >= 5, len(non_empty)
    text = b"".join(bodies).decode()
    names = [f[0] for f in _parse_sse(text)]
    assert names[0] == "meta" and names[-1] == "done" and "token" in names
    assert quota.delivered == 1


def test_the_non_streaming_door_settles_a_degraded_answer_no_cost(harness):
    """POST /messages — the client's stream-failure retry — must settle the same
    `no_tools` result the same way, or the two doors price one answer differently."""
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {"content": "Plain answer from memory. " * 3,
                                        "tokens_used": 30, "degraded": "no_tools"}
    r = client.post(
        f"/api/v1/chat/sessions/{_SESSION}/messages",
        json={"message": "How is Apple doing?"},
        headers={"Authorization": "Bearer test"},
    )
    assert r.status_code == 200, r.text
    assert quota.settled == ["chat_degraded_no_tools"] and quota.refunds == []
    assert r.json()["content"].startswith("Plain answer")


def test_a_warm_hit_whose_turn_fell_back_does_not_reuse_the_stored_chips(harness, monkeypatch):
    """The stored chips belong to the stored answer; a fallback answered differently."""
    import app.services.chat_starter_warm_service as warm
    client, db, quota, _ = harness

    async def _hit(q):
        return {"answer": "Warm answer " * 20, "suggestions": ["Warm chip one?", "Warm chip two?"],
                "widget": None}
    monkeypatch.setattr(warm, "lookup", _hit)
    _FakeChatService.fallback_result = {"content": "Live fallback answer. " * 3, "tokens_used": 80}
    # Make the replay itself blow up before it streams, so the fallback runs.
    monkeypatch.setattr(chat_mod, "_replay_cached_answer",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("replay died")))
    r = _post(client, message="What's hot today?")
    assert r.status_code == 200, r.text
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done["content"].startswith("Live fallback")
    assert done["suggestions"] != ["Warm chip one?", "Warm chip two?"]


def _warm_hit(monkeypatch, *, widget, stale):
    import app.services.chat_starter_warm_service as warm

    async def _hit(q):
        return {"answer": "Warm answer " * 20, "suggestions": [], "widget": widget,
                "widget_stale": stale}
    monkeypatch.setattr(warm, "lookup", _hit)


def _done_widgets(r):
    done = _parse_sse(r.text)[-1][1]["message"]
    return done.get("widgets") or ([done["widget"]] if done.get("widget") else [])


_WARM_CARD = {"widget_type": "stock_chart", "ticker": "NVDA", "current_price": 100.0,
              "is_market_open": True}


def test_a_stale_warm_card_is_re_fetched_by_symbol_before_it_is_replayed(harness, monkeypatch):
    """A starter answer warmed at 10:15 carried a 10:15 price under a green Live dot; tapped
    at 15:50 the card must be this minute's, fetched the way a live turn fetches it."""
    client, db, quota, _ = harness
    _warm_hit(monkeypatch, widget=dict(_WARM_CARD), stale=True)
    seen = []

    async def _refresh(self, w):
        seen.append(w)
        return {**w, "current_price": 123.45}
    monkeypatch.setattr(_FakeChatService, "refresh_widget", _refresh)
    r = _post(client, message="What's hot today?")
    assert r.status_code == 200, r.text
    assert seen == [_WARM_CARD]
    assert _done_widgets(r) == [{**_WARM_CARD, "current_price": 123.45}]


def test_a_stale_warm_card_whose_refresh_fails_is_dropped_not_replayed(harness, monkeypatch):
    client, db, quota, _ = harness
    _warm_hit(monkeypatch, widget=dict(_WARM_CARD), stale=True)

    async def _refresh(self, w):
        return None
    monkeypatch.setattr(_FakeChatService, "refresh_widget", _refresh)
    r = _post(client, message="What's hot today?")
    assert r.status_code == 200, r.text
    assert _done_widgets(r) == [], "a stale price must never be replayed as live"
    assert quota.delivered == 1, "the answer itself is still served and charged"


def test_a_fresh_warm_card_is_replayed_without_a_re_fetch(harness, monkeypatch):
    client, db, quota, _ = harness
    _warm_hit(monkeypatch, widget=dict(_WARM_CARD), stale=False)

    async def _refresh(self, w):
        raise AssertionError("a fresh card must not be re-fetched")
    monkeypatch.setattr(_FakeChatService, "refresh_widget", _refresh)
    r = _post(client, message="What's hot today?")
    assert r.status_code == 200, r.text
    assert _done_widgets(r) == [_WARM_CARD]


# ── 2026-09-16: transient-aware session lookup, bounded history, precharge compensation ──

def _raising_db(base, table_name, exc):
    class _Raising(_FakeDB):
        def table(self, name):
            q = super().table(name)
            if name == table_name:
                def _boom():
                    raise exc
                q.execute = _boom
            return q
    return _Raising(base.session_row)


def _gateway_520():
    from tests.test_supabase_transient_classifier import gateway_error
    return gateway_error(520)


def _pgrst(code):
    from tests.test_supabase_transient_classifier import postgrest_error
    return postgrest_error(code)


@pytest.mark.parametrize("door", ["stream", "send"])
def test_a_supabase_edge_error_on_the_session_lookup_is_a_409_not_a_404(harness, door):
    """A Cloudflare 520 on the lookup used to read as "session not found" on both doors and
    on the history GET — iOS's reconcile took that as "not persisted" and re-POSTed a turn
    the server had already saved and charged."""
    client, db, quota, _ = harness
    app.dependency_overrides[get_supabase] = lambda: _raising_db(db, "chat_sessions", _gateway_520())
    if door == "stream":
        r = _post(client)
    else:
        r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code == 409, r.text
    assert r.json()["error_code"] == "SYSTEM_BUSY"
    assert quota.delivered == 0 and quota.refunds == []


@pytest.mark.parametrize("code", ["PGRST116", "22P02"])
def test_a_lookup_that_proves_the_session_is_absent_is_a_404(harness, code):
    client, db, quota, _ = harness
    app.dependency_overrides[get_supabase] = lambda: _raising_db(db, "chat_sessions", _pgrst(code))
    assert _post(client).status_code == 404


@pytest.mark.parametrize("door", ["stream", "send", "history", "patch", "delete"])
@pytest.mark.parametrize("code,level", [
    ("PGRST002", "WARNING"), ("PGRST003", "WARNING"), ("57014", "WARNING"), ("23505", "ERROR"),
    (None, "ERROR"),   # a plain exception: a bug of ours, not an absent row
])
def test_a_lookup_failure_that_proves_nothing_is_never_session_not_found(
        harness, caplog, door, code, level):
    """iOS drops the open conversation on a 404 and re-POSTs a turn it already paid for. A
    PostgREST pool or schema-cache outage arrives as a normal coded error, so only the two codes
    that PROVE absence may become one."""
    client, db, quota, _ = harness
    exc = _pgrst(code) if code else AttributeError("'NoneType' object has no attribute 'get'")
    app.dependency_overrides[get_supabase] = lambda: _raising_db(db, "chat_sessions", exc)
    url = f"/api/v1/chat/sessions/{_SESSION}"
    with caplog.at_level("WARNING", logger=chat_mod.logger.name):
        r = {
            "stream": lambda: _post(client),
            "send": lambda: client.post(f"{url}/messages", json={"message": "hi"}),
            "history": lambda: client.get(url),
            "patch": lambda: client.patch(url, json={"title": "Mine"}),
            "delete": lambda: client.delete(url),
        }[door]()
    assert r.status_code == 409, r.text
    assert r.json()["error_code"] == "SYSTEM_BUSY"
    assert quota.every_call == [] and quota.delivered == 0
    logged = [rec.levelname for rec in caplog.records if "chat_sessions lookup" in rec.getMessage()]
    assert logged == [level]


def test_the_history_oracle_answers_409_on_a_transient_failure_and_reads_the_newest_rows(harness):
    client, db, quota, _ = harness
    app.dependency_overrides[get_supabase] = lambda: _raising_db(db, "chat_sessions", _gateway_520())
    r = client.get(f"/api/v1/chat/sessions/{_SESSION}")
    assert r.status_code == 409 and r.json()["error_code"] == "SYSTEM_BUSY"

    # The messages read is bounded and DESC so the tail is always present.
    class _Recording(_FakeDB):
        def table(self, name):
            q = super().table(name)
            if name == "chat_messages":
                rec = self.calls
                def order(col, desc=False):
                    rec.append(("chat_messages", "order", (col, desc))); return q
                def limit(n):
                    rec.append(("chat_messages", "limit", n)); return q
                q.order = order
                q.limit = limit
                q.execute = lambda: _Result([
                    {"id": "m2", "session_id": _SESSION, "role": "assistant", "content": "newest",
                     "created_at": "2026-09-16T00:00:02+00:00", "rich_content": None,
                     "citations": None, "tokens_used": None},
                    {"id": "m1", "session_id": _SESSION, "role": "user", "content": "q",
                     "created_at": "2026-09-16T00:00:01+00:00", "rich_content": None,
                     "citations": None, "tokens_used": None},
                ])
            return q
    rdb = _Recording({**db.session_row, "id": _SESSION, "created_at": "2026-09-16T00:00:00+00:00",
                      "updated_at": "2026-09-16T00:00:00+00:00", "title": None, "is_saved": False,
                      "message_count": 2})
    app.dependency_overrides[get_supabase] = lambda: rdb
    r = client.get(f"/api/v1/chat/sessions/{_SESSION}")
    assert r.status_code == 200, r.text
    assert ("chat_messages", "order", ("created_at", True)) in rdb.calls
    assert ("chat_messages", "limit", chat_mod.CHAT_HISTORY_PAGE_ROWS) in rdb.calls
    msgs = r.json()["messages"]
    assert [m["content"] for m in msgs] == ["q", "newest"], "rows must come back oldest→newest"


@pytest.mark.parametrize("session_type,context_type,expected", [
    ("REPORT", "TICKER_REPORT", ["What drives the moat?"]),
    ("REPORT", None, ["What drives the moat?"]),
    ("NORMAL", "TICKER_REPORT", ["What drives the moat?"]),
    ("NORMAL", "STOCK", ["Any recent news on AVGO?", "What drives the moat?"]),
    (None, None, ["Any recent news on AVGO?", "What drives the moat?"]),
])
def test_history_replay_drops_stored_web_search_chips_in_a_report_chat(
        harness, session_type, context_type, expected):
    """Review 2026-10-02 LOW: a chip stored before the web-search drop existed must not reopen a
    paid search one tap away when a report chat is reopened."""
    client, db, quota, _ = harness

    class _History(_FakeDB):
        def table(self, name):
            q = super().table(name)
            if name == "chat_messages":
                q.order = lambda col, desc=False: q
                q.limit = lambda n: q
                q.execute = lambda: _Result([
                    {"id": "m2", "session_id": _SESSION, "role": "assistant", "content": "The moat…",
                     "created_at": "2026-10-02T00:00:02+00:00", "citations": None, "tokens_used": None,
                     "rich_content": {"suggestions": ["Any recent news on AVGO?",
                                                      "What drives the moat?"]}},
                    {"id": "m1", "session_id": _SESSION, "role": "user", "content": "What is the moat?",
                     "created_at": "2026-10-02T00:00:01+00:00", "rich_content": None,
                     "citations": None, "tokens_used": None},
                ])
            return q

    hdb = _History({**db.session_row, "id": _SESSION, "session_type": session_type,
                    "context_type": context_type, "created_at": "2026-10-02T00:00:00+00:00",
                    "updated_at": "2026-10-02T00:00:00+00:00", "title": None, "is_saved": False,
                    "message_count": 2})
    app.dependency_overrides[get_supabase] = lambda: hdb
    r = client.get(f"/api/v1/chat/sessions/{_SESSION}")
    assert r.status_code == 200, r.text
    assert r.json()["messages"][-1]["suggestions"] == expected


@pytest.mark.parametrize("row", [None, "REPORT", 7, {}, {"session_type": 3, "context_type": ["x"]},
                                 {"session_type": " report "}, {"context_type": "ticker_report"}])
def test_the_report_chat_test_for_history_chips_never_raises(row):
    expected = isinstance(row, dict) and (row.get("session_type") == " report "
                                          or row.get("context_type") == "ticker_report")
    assert chat_mod._drops_web_search_chips(row) is expected


def test_a_degraded_deep_dive_is_never_written_to_the_cache(harness, monkeypatch):
    """A tool-less / unmerged brief is refunded — caching it would replay it for 24 h as a
    zero-cost hit ("cached failure ≡ real answer")."""
    client, db, quota, _ = harness
    _route_synthesize(monkeypatch)
    _FakeChatService.prep_overrides = {"is_deep_dive": True, "deep_dive_context": "ctx",
                                       "deep_dive_cached": None}
    _FakeChatService.synthesis_signal = "unmerged"
    writes = []
    monkeypatch.setattr(_FakeChatService, "_upsert_deep_dive_cache",
                        lambda self, *a, **k: writes.append(a))
    db.session_row["stock_id"] = "SPY"
    r = _post(client, message="Give me a market deep dive on SPY")
    assert r.status_code == 200
    assert quota.settled == ["chat_degraded_unmerged"], quota.settled
    assert writes == [], "a degraded brief was cached"


def test_an_unconfirmed_precharge_is_compensated_with_the_turn_ref(monkeypatch):
    """`spend_credits` transport failure is not proof the debit did not commit. The per-turn
    ref_id makes an exact compensating refund possible: `refunded` if it landed,
    `no_matching_debit` (quiet) if it never did."""
    from app.services.credit_service import CreditServiceUnavailable
    calls = []

    class _CS:
        def precharge(self, *a, **k):
            raise CreditServiceUnavailable("edge 520")

        def refund_ledgered(self, user_id, amount, *, reason, ref_id=None, quiet_no_match=False):
            calls.append((user_id, amount, reason, ref_id, quiet_no_match))
            return {"outcome": "no_matching_debit"}
    monkeypatch.setattr(chat_mod, "CreditService", _CS)
    import app.services.chat_budget_service as cbs
    monkeypatch.setattr(cbs.ChatBudgetService, "claim_free_followup", lambda self, sid: False)
    quota, err = chat_mod._claim_chat_quota(_USER, None, session_id=_SESSION)
    assert quota is None and err.status_code == 409
    assert len(calls) == 1
    uid, amount, reason, ref_id, quiet = calls[0]
    assert uid == _USER["id"] and reason == "chat_precharge_unconfirmed" and quiet is True
    assert ref_id.startswith(f"{_SESSION}:")


def test_the_non_stream_door_is_bounded_and_refunds_on_the_budget(harness, monkeypatch):
    """The non-stream door sends nothing until it is done and iOS gives it 60 s; every server
    ceiling on that path is larger. Past `CHAT_SEND_BUDGET_SECONDS` it answers before any
    write so the charge is handed back."""
    import asyncio as _aio
    from app.config import settings
    client, db, quota, _ = harness
    monkeypatch.setattr(settings, "CHAT_SEND_BUDGET_SECONDS", 0.05)

    async def _slow(self, *a, **k):
        await _aio.sleep(1.0)
        return {"content": "late", "citations": None, "tokens_used": 5}
    monkeypatch.setattr(_FakeChatService, "generate_response", _slow)
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code in (502, 503), r.text
    assert r.json()["error_code"] == "GEMINI_UNAVAILABLE"
    assert db.inserted_messages == []
    assert quota.delivered == 0 and quota.refunds == ["chat_undelivered"]


def test_the_non_stream_door_classifies_a_quota_outage(harness, monkeypatch):
    from app.integrations.gemini import GeminiQuotaError
    client, db, quota, _ = harness

    async def _quota(self, *a, **k):
        raise GeminiQuotaError("quota circuit open (resource_exhausted)")
    monkeypatch.setattr(_FakeChatService, "generate_response", _quota)
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code != 500
    assert r.json()["error_code"] == "GEMINI_QUOTA_EXCEEDED", r.text
    assert quota.refunds == ["chat_undelivered"]


def test_the_non_stream_door_does_not_persist_a_turn_whose_client_is_gone(harness, monkeypatch):
    """A plain JSON route is never cancelled on a client disconnect (Starlette watches
    `http.disconnect` on streaming responses only), so a turn the client abandoned — phone
    locked, its own 60 s ceiling — was persisted and charged for nobody. The probe runs
    BEFORE the write so `delivered` stays False and the `finally` refunds."""
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {"content": "A fine answer. " * 5, "tokens_used": 30}

    async def _gone(req):
        return True
    monkeypatch.setattr(chat_mod, "_client_disconnected", _gone)
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code in (502, 503), r.text
    body = r.json()
    assert body["error_code"] == "GEMINI_UNAVAILABLE" and body["details"]["step"] == "chat_send_disconnected"
    assert db.inserted_messages == [], "nothing may be persisted for a client that left"
    assert quota.delivered == 0 and quota.refunds == ["chat_undelivered"]


def test_a_failing_disconnect_probe_lets_the_turn_proceed(harness, monkeypatch):
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {"content": "A fine answer. " * 5, "tokens_used": 30}

    async def _boom(req):
        raise RuntimeError("probe broke")
    monkeypatch.setattr(chat_mod, "_client_disconnected", _boom)
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code == 200, r.text
    assert quota.delivered == 1


@pytest.mark.parametrize("hangs_up", [True, False])
def test_the_send_door_notices_a_hang_up_through_the_real_middleware(harness, hangs_up):
    """Drives the REAL ASGI app. `Request.is_disconnected()` answered False here for a client that
    had left (the `BaseHTTPMiddleware` layers swallow the message), so the two tests above passed
    while production persisted and charged every abandoned turn."""
    import asyncio as _aio
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {"content": "A fine answer. " * 5, "tokens_used": 30}
    path = f"/api/v1/chat/sessions/{_SESSION}/messages"
    body = json.dumps({"message": "hi"}).encode()
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "server": ("testserver", 80), "client": ("127.0.0.1", 1),
        "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode())],
    }
    sent: List[Dict[str, Any]] = []
    state = {"body": False}

    async def receive():
        if not state["body"]:
            state["body"] = True
            return {"type": "http.request", "body": body, "more_body": False}
        if not hangs_up:
            await _aio.sleep(3600)
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    _aio.run(app(scope, receive, send))
    if hangs_up:
        assert db.inserted_messages == [] and quota.delivered == 0
        assert quota.refunds == ["chat_undelivered"]
    else:
        assert next(m for m in sent if m["type"] == "http.response.start")["status"] == 200
        assert len(db.inserted_messages) == 2 and quota.delivered == 1 and quota.refunds == []


# ── Session OWNERSHIP on every session-scoped route ─────────────────────────────
#
# The permissive `_Query` above answers the `chat_sessions` lookup with the fixture row for
# ANY filter, so deleting `.eq("user_id", user["id"])` from a door left the whole file green.
# In production a signed-in account that learns another user's session UUID could then POST
# a turn INTO the victim's transcript (the attacker pays, so the ledger shows nothing), read
# their history, or delete it. This fake honours the recorded filters, so the guard is real.


class _OwnedQuery(_Query):
    """A `chat_sessions` lookup that applies EVERY `.eq()` it was given."""

    def __init__(self, db, table):
        super().__init__(db, table)
        self.filters: List[tuple] = []

    def eq(self, col, val):
        self.filters.append((col, val))
        return self

    def delete(self):
        self.op = "delete"
        return self

    def execute(self):
        if self.table == "chat_sessions" and self.op == "select":
            self.db.calls.append((self.table, "select", tuple(self.filters)))
            row = self.db.session_row
            if all(row.get(c) == v for c, v in self.filters):
                return _Result(dict(row))
            return _Result(None)
        return super().execute()


class _OwnedDB(_FakeDB):
    def table(self, name: str):
        return _OwnedQuery(self, name)


_ATTACKER = {**_USER, "id": "33333333-3333-3333-3333-333333333333"}


def _owned_db(db: _FakeDB) -> _OwnedDB:
    # `created_at` so the GET door's `_row_to_session` can render the owner's row.
    out = _OwnedDB({**db.session_row, "created_at": "2026-09-17T00:00:00+00:00"})
    out.calls, out.inserted_messages = db.calls, db.inserted_messages
    return out


@pytest.mark.parametrize("door", ["stream", "send", "get", "delete"])
def test_another_users_session_is_a_404_on_every_door(harness, door):
    client, db, quota, _ = harness
    owned = _owned_db(db)
    app.dependency_overrides[get_supabase] = lambda: owned
    app.dependency_overrides[get_chat_identity] = lambda: _ATTACKER

    if door == "stream":
        r = _post(client)
    elif door == "send":
        r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    elif door == "get":
        r = client.get(f"/api/v1/chat/sessions/{_SESSION}")
    else:
        r = client.delete(f"/api/v1/chat/sessions/{_SESSION}")

    assert r.status_code == 404, r.text
    # Nothing of the victim's was touched, and the attacker was not charged for the attempt.
    assert db.inserted_messages == []
    assert quota.delivered == 0 and quota.refunds == []
    assert _FakeChatService.instances == []
    assert not [c for c in db.calls if c[0] == "chat_sessions" and c[1] in ("update", "delete")]
    assert not [c for c in db.calls if c[0] == "chat_messages" and c[1] == "delete"]
    # Tripwire against a vacuous pass: the lookup CARRIED the caller's id as a filter — a
    # refactor that answered None for an unrelated reason would otherwise keep this green.
    lookups = [c for c in db.calls if c[0] == "chat_sessions" and c[1] == "select"]
    assert lookups and ("user_id", _ATTACKER["id"]) in lookups[0][2], lookups


@pytest.mark.parametrize("door", ["stream", "send", "get", "delete"])
def test_the_owner_still_passes_the_filtered_lookup(harness, door):
    """Control: the honouring fake is not simply refusing everyone."""
    client, db, quota, _ = harness
    owned = _owned_db(db)
    app.dependency_overrides[get_supabase] = lambda: owned
    if door == "stream":
        r = _post(client)
    elif door == "send":
        _FakeChatService.fallback_result = {"content": "Plain answer. " * 3, "tokens_used": 30}
        r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    elif door == "get":
        r = client.get(f"/api/v1/chat/sessions/{_SESSION}")
    else:
        r = client.delete(f"/api/v1/chat/sessions/{_SESSION}")
    assert r.status_code == 200, (door, r.status_code, r.text[:300])


# ── F12-5: every stream-door refund site, at the endpoint ────────────────────────────
#
# `refund_once` has four callers on the stream door (fallback failed, empty answer, persist
# failed, the `finally` backstop on a client disconnect). None had an endpoint test: deleting
# any one of them left every chat/credit guard file green while a turn whose stream died
# kept its precharged credit — and the `error` frame it emits is TERMINAL on iOS (no
# re-POST), so nothing on the client recovered it either.


def test_refund_site_fallback_failed(harness):
    """The stream dies before any answer and the non-stream fallback raises too."""
    client, db, quota, _ = harness
    _FakeChatService.events = [("thought", "Let me check.")]     # no answer → fallback
    _FakeChatService.fallback_result = None                        # fallback raises
    r = _post(client)
    assert r.status_code == 200
    names = [f[0] for f in _parse_sse(r.text)]
    assert "error" in names and "done" not in names
    assert quota.refunds == ["chat_stream_fallback_failed"], quota.every_call
    assert quota.delivered == 0 and db.inserted_messages == []


def test_refund_site_empty_answer(harness):
    """Thought-only stream, fallback answers an EMPTY string: nothing to persist or charge."""
    client, db, quota, _ = harness
    _FakeChatService.events = [("thought", "Let me check.")]
    _FakeChatService.fallback_result = {"content": "", "tokens_used": 0}
    r = _post(client)
    names = [f[0] for f in _parse_sse(r.text)]
    assert names[-1] == "error" and "done" not in names
    assert quota.refunds == ["chat_stream_empty"], quota.every_call
    assert quota.delivered == 0 and db.inserted_messages == []


def test_refund_site_persist_failed(harness):
    """The answer streamed, the 2-row insert raised: not recorded → handed back."""
    client, db, quota, _ = harness
    app.dependency_overrides[get_supabase] = lambda: _raising_db(db, "chat_messages", RuntimeError("insert died"))
    r = _post(client)
    frames = _parse_sse(r.text)
    names = [f[0] for f in frames]
    assert "token" in names and names[-1] == "error"
    assert frames[-1][1]["user_message"].startswith("Your answer was generated but couldn't be saved")
    assert quota.refunds == ["chat_stream_persist_failed"], quota.every_call
    assert quota.delivered == 0


def test_refund_site_client_disconnect_backstop(harness, monkeypatch):
    """The phone drops mid-stream: the `finally` in `_metered_stream` is the ONLY thing
    that hands the credit back. Driven over raw ASGI so the disconnect actually lands."""
    import asyncio as _aio
    client, db, quota, _ = harness
    slow_events = [("thought", "Let me check."), ("answer", "Apple is ")]

    async def _slow_gen(*a, **k):
        yield slow_events[0]
        await _aio.sleep(0.5)          # long enough for the disconnect to land
        yield slow_events[1]
        yield ("answer", "doing fine.")
    _FakeChatService.events = slow_events

    monkeypatch.setattr(_FakeGemini, "stream_agentic", lambda self, prompt, **kw: _slow_gen())

    body = json.dumps({"message": "How is Apple doing?"}).encode()
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": f"/api/v1/chat/sessions/{_SESSION}/messages/stream",
        "raw_path": f"/api/v1/chat/sessions/{_SESSION}/messages/stream".encode(),
        "query_string": b"", "root_path": "", "server": ("testserver", 80), "client": ("127.0.0.1", 1),
        "headers": [
            (b"host", b"testserver"), (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()), (b"accept", b"text/event-stream"),
        ],
    }
    sent: List[Dict[str, Any]] = []
    state = {"body": False}

    async def receive():
        if state["body"]:
            await _aio.sleep(0.05)
            return {"type": "http.disconnect"}
        state["body"] = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        sent.append(message)

    import threading as _threading
    refund_threads: List[int] = []
    _orig_refund_once = quota.refund_once

    def _recording_refund_once(reason):
        refund_threads.append(_threading.get_ident())
        return _orig_refund_once(reason)
    quota.refund_once = _recording_refund_once

    async def _drive():
        # The `finally` hands the refund to a DETACHED task (2026-10-12: a frame being closed or
        # cancelled cannot await). Drain it here, exactly as the lifespan does at shutdown —
        # otherwise `asyncio.run`'s teardown could cancel it before its thread starts.
        from app.services.credit_service import drain_detached_settlements
        loop_thread = _threading.get_ident()
        await app(scope, receive, send)
        assert await drain_detached_settlements(2.0) == 0
        return loop_thread

    loop_thread = _aio.run(_drive())
    text = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body").decode()
    names = [f[0] for f in _parse_sse(text)]
    assert "done" not in names
    assert quota.delivered == 0 and db.inserted_messages == []
    assert quota.refunds == ["chat_stream_cancelled"], quota.every_call
    assert refund_threads and loop_thread not in refund_threads, (
        "the disconnect refund ran on the event loop thread"
    )


# ── review F2 (2026-10-12): a turn charged before its stream starts is still refunded ──
#
# `_metered_stream`'s `finally` is the stream's only backstop, and it runs only once the
# generator has taken a step. The handler's stretch after the charge (the card probe, a
# Supabase hop) and the moment between the handler's return and the stream task's first step
# were both outside it: the 1-credit debit stayed, with no refund and no log line.


def _stream_scope(body: bytes) -> Dict[str, Any]:
    path = f"/api/v1/chat/sessions/{_SESSION}/messages/stream"
    return {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "server": ("testserver", 80), "client": ("127.0.0.1", 1),
        "headers": [
            (b"host", b"testserver"), (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()), (b"accept", b"text/event-stream"),
        ],
    }


def test_a_deploy_cancel_on_the_card_probe_refunds_the_charged_turn(harness, monkeypatch):
    """A deploy's graceful-shutdown cancel lands on the card probe, after the charge and
    before any stream exists: the handler hands the credit back itself — detached (a frame
    being cancelled cannot await), off the loop, and drained like the lifespan does."""
    import asyncio as _aio
    import threading as _threading

    from app.services.credit_service import drain_detached_settlements

    client, db, quota, _ = harness
    refund_threads: List[int] = []
    _orig_refund_once = quota.refund_once

    def _recording_refund_once(reason):
        refund_threads.append(_threading.get_ident())
        return _orig_refund_once(reason)
    quota.refund_once = _recording_refund_once

    body = json.dumps({"message": "How is Apple doing?"}).encode()

    async def _drive():
        probing = _aio.Event()

        async def _stalled_probe(*a, **k):
            probing.set()
            await _aio.Event().wait()            # a Supabase round trip that never returns
        monkeypatch.setattr(chat_mod, "_should_attach_base_card", _stalled_probe)
        state = {"body": False}

        async def receive():
            if not state["body"]:
                state["body"] = True
                return {"type": "http.request", "body": body, "more_body": False}
            await _aio.Event().wait()

        async def send(message):
            pass

        task = _aio.create_task(app(_stream_scope(body), receive, send))
        await _aio.wait_for(probing.wait(), 2.0)
        assert quota.every_call == [], "anti-vacuity: the turn is charged and not yet settled"
        task.cancel()                           # uvicorn's graceful-shutdown deadline
        with pytest.raises(_aio.CancelledError):
            await task
        assert await drain_detached_settlements(2.0) == 0
        return _threading.get_ident()

    loop_thread = _aio.run(_drive())
    assert quota.refunds == ["chat_undelivered"], quota.every_call
    assert refund_threads and loop_thread not in refund_threads, "the refund ran on the loop"
    assert quota.delivered == 0 and db.inserted_messages == []


def test_a_raise_after_the_charge_but_before_the_stream_refunds_the_turn(harness, monkeypatch):
    seen, quota = _loop_thread_probe(monkeypatch)
    client, db, _q, _ = harness

    async def _broken_probe(*a, **k):
        raise RuntimeError("card probe bug")
    monkeypatch.setattr(chat_mod, "_should_attach_base_card", _broken_probe)
    with pytest.raises(RuntimeError, match="card probe bug"):
        _post(client)
    assert quota.refunds == ["chat_undelivered"], quota.every_call
    assert quota.delivered == 0 and db.inserted_messages == []
    _assert_off_loop(seen, quota)


def test_a_stream_that_never_starts_still_refunds_the_turn(harness):
    """The handler returned, but the request is cancelled before the body iterator's first
    step: Starlette's `stream_response` awaits `send(http.response.start)` BEFORE it iterates
    the body, and through BaseHTTPMiddleware that send can suspend (a zero-buffer hand-off).
    A deploy's cancel landing there means `_metered_stream` never runs — nor its `finally`.
    The response's own `finally` hands the turn back."""
    import asyncio as _aio

    from starlette.requests import Request as _StarletteRequest

    from app.schemas.chat import SendChatMessageRequest
    from app.services.credit_service import drain_detached_settlements

    client, db, quota, _ = harness
    scope = _stream_scope(json.dumps({"message": "How is Apple doing?"}).encode())
    sent: List[Dict[str, Any]] = []

    async def _drive():
        resp = await chat_mod.stream_chat_message(
            session_id=_SESSION, request=SendChatMessageRequest(message="How is Apple doing?"),
            req=_StarletteRequest(scope), user=_USER, supabase=db, x_guest_id=None, _rate=None,
        )
        assert quota.every_call == [], "anti-vacuity: the turn is charged and not yet settled"
        at_start = _aio.Event()

        async def receive():
            await _aio.Event().wait()            # the client stays connected

        async def send(message):
            sent.append(message)
            if message["type"] == "http.response.start":
                at_start.set()
                await _aio.Event().wait()        # the hand-off has not been taken yet

        task = _aio.create_task(resp(scope, receive, send))
        await _aio.wait_for(at_start.wait(), 2.0)
        task.cancel()                           # the deploy's deadline lands right here
        with pytest.raises(_aio.CancelledError):
            await task
        assert await drain_detached_settlements(2.0) == 0

    _aio.run(_drive())
    assert [m["type"] for m in sent] == ["http.response.start"], (
        "anti-vacuity: the body iterator must not have started in this replay"
    )
    assert quota.refunds == ["chat_stream_cancelled"], quota.every_call
    assert quota.delivered == 0 and db.inserted_messages == []


def test_a_started_stream_leaves_its_refund_to_the_generator_alone(harness, monkeypatch):
    """Once `_metered_stream` has taken a step it owns the turn: a delivered turn is never
    refunded, and a stream cancelled mid-flight is handed back by the generator's `finally`
    ONLY — the response's backstop schedules nothing even while that refund's ledger call is
    still running (so `is_settled` still reads False on the loop)."""
    import asyncio as _aio
    import threading as _threading

    from starlette.requests import Request as _StarletteRequest

    from app.schemas.chat import SendChatMessageRequest
    from app.services.credit_service import drain_detached_settlements

    client, db, quota, _ = harness
    r = _post(client)
    assert r.status_code == 200 and quota.every_call == [] and quota.delivered == 1

    quota = _Quota()
    monkeypatch.setattr(chat_mod, "_claim_chat_quota", lambda *a, **k: (quota, None))
    release = _threading.Event()
    _orig_refund_once = quota.refund_once

    def _slow_refund_once(reason):
        release.wait(timeout=5)       # the ledger RPC is still running while the response unwinds
        return _orig_refund_once(reason)
    quota.refund_once = _slow_refund_once
    spawned: List[str] = []
    _real_settle_detached = chat_mod.settle_detached

    def _recording_settle_detached(fn, *, what):
        spawned.append(what.split(" ")[0])
        return _real_settle_detached(fn, what=what)
    monkeypatch.setattr(chat_mod, "settle_detached", _recording_settle_detached)

    async def _slow_gen(*a, **k):
        yield ("thought", "Let me check.")
        await _aio.sleep(5)
        yield ("answer", "never reached")
    monkeypatch.setattr(_FakeGemini, "stream_agentic", lambda self, prompt, **kw: _slow_gen())
    scope = _stream_scope(json.dumps({"message": "How is Apple doing?"}).encode())

    async def _drive():
        resp = await chat_mod.stream_chat_message(
            session_id=_SESSION, request=SendChatMessageRequest(message="How is Apple doing?"),
            req=_StarletteRequest(scope), user=_USER, supabase=db, x_guest_id=None, _rate=None,
        )
        first_body = _aio.Event()

        async def receive():
            await _aio.Event().wait()

        async def send(message):
            if message["type"] == "http.response.body" and message.get("body"):
                first_body.set()

        task = _aio.create_task(resp(scope, receive, send))
        await _aio.wait_for(first_body.wait(), 2.0)
        task.cancel()
        with pytest.raises(_aio.CancelledError):
            await task
        release.set()
        assert await drain_detached_settlements(2.0) == 0

    _aio.run(_drive())
    assert spawned == ["chat_stream_cancelled"], spawned
    assert quota.refunds == ["chat_stream_cancelled"], quota.every_call


# ── F03-10 / F03-8 / F02-6 / F13-6 ─────────────────────────────────────────────


def test_a_per_call_gemini_timeout_is_not_reported_as_a_budget_overrun(harness, monkeypatch):
    """`GeminiTimeoutError` subclasses `asyncio.TimeoutError`, so the budget arm swallowed
    it and blamed CHAT_SEND_BUDGET_SECONDS for a call that timed out on its own ceiling."""
    from app.integrations.gemini import GeminiTimeoutError
    client, db, quota, _ = harness

    async def _boom(self, *a, **k):
        raise GeminiTimeoutError("generate_content timed out after 60s")
    monkeypatch.setattr(_FakeChatService, "generate_response", _boom)
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    body = r.json()
    assert body["error_code"] == "GEMINI_UNAVAILABLE", r.text
    assert body.get("details", {}).get("step") != "chat_send_budget", body
    assert quota.refunds == ["chat_undelivered"]


def test_a_whitespace_only_streamed_answer_is_refunded_like_an_empty_one(harness):
    client, db, quota, _ = harness
    _FakeChatService.events = [("thought", "Let me check."), ("answer", "\n  \n")]
    # A whitespace-only stream reads as "empty stream result" and falls back; the
    # fallback answering whitespace too is the case the door then has to judge.
    _FakeChatService.fallback_result = {"content": " \n\t", "tokens_used": 1}
    r = _post(client)
    names = [f[0] for f in _parse_sse(r.text)]
    assert names[-1] == "error" and "done" not in names
    assert quota.refunds == ["chat_stream_empty"], quota.every_call
    assert db.inserted_messages == []


def test_a_deep_dive_cache_hit_does_not_promise_a_specialist(harness, monkeypatch):
    """The replayed brief was written by the general path; a `routing` frame naming
    "Valuation" put a false stage on the thinking card for a lens that never ran."""
    client, db, quota, _ = harness
    _FakeChatService.prep_overrides = {
        "is_deep_dive": True,
        "deep_dive_cached": "# Cached brief\n\nApple looks fine." + " More." * 30,
    }
    r = _post(client, message="Give me a full AI Analyst brief on AAPL")
    frames = _parse_sse(r.text)
    routing = [f[1] for f in frames if f[0] == "routing"]
    assert all(fr.get("specialists") == ["general"] for fr in routing), routing
    assert all("Valuation" not in (fr.get("labels") or []) for fr in routing), routing


def test_the_stream_handler_map_is_class_filtered_like_the_declarations(harness):
    """The declarations decide what the model is OFFERED; a handler left in the map for
    an undeclared tool still ran if the model named it from memory. On an INDEX screen
    only the two index tools may be executable."""
    from app.services.agents.chat_tools import build_chat_tool_handlers, tools_for_asset_type
    client, db, quota, _ = harness
    _FakeChatService.prep_overrides = {"asset_type": "INDEX"}
    _FakeChatService.events = [("answer", "The S&P is up.")]
    r = _post(client)
    assert r.status_code == 200, r.text
    # BEHAVIOURAL (W2 vacuity-1: this used to be two comment-blind source greps with a
    # capture that was never wired): the handler map the pump actually hands the model.
    sent = _FakeChatService.instances[-1].gemini.stream_calls[0]
    handlers = set((sent.get("tool_handlers") or {}).keys())
    allowed = set(tools_for_asset_type("INDEX"))
    assert handlers == allowed, handlers ^ allowed
    assert "get_analyst_analysis" not in handlers and "explain_price_move" not in handlers
    # ...and the filter is what removed them: the unfiltered map is strictly larger.
    assert set(build_chat_tool_handlers(_FakeChatService.instances[-1])) > handlers
    # Every DECLARED tool has a handler and vice versa — the two tables cannot drift.
    declared = {fd.name for t in (sent.get("tools") or []) for fd in (t.function_declarations or [])}
    assert declared == handlers, declared ^ handlers


# ── F03-6: a LOST REPLY on the insert is not a lost write ─────────────────────────


def _commit_then_raise_db(base, exc):
    """`chat_messages` INSERT commits the rows and THEN raises (an edge 520 on the reply);
    a later SELECT by id finds them."""
    class _DB(_FakeDB):
        def table(self, name):
            q = super().table(name)
            if name == "chat_messages":
                db = self
                q.filters = []

                def eq(col, val):
                    q.filters.append((col, val)); return q
                q.eq = eq

                def execute():
                    if q.op == "insert":
                        rows = q.payload if isinstance(q.payload, list) else [q.payload]
                        db.inserted_messages.extend(dict(r) for r in rows)
                        db.calls.append(("chat_messages", "insert", q.payload))
                        raise exc
                    if q.op == "select":
                        wanted = dict(q.filters).get("id")
                        return _Result([r for r in db.inserted_messages if r.get("id") == wanted])
                    return _Result([])
                q.execute = execute
            return q
    out = _DB(base.session_row)
    out.calls, out.inserted_messages = base.calls, base.inserted_messages
    return out


@pytest.mark.parametrize("door", ["stream", "send"])
def test_a_transient_failure_on_a_committed_insert_is_delivered_not_refunded(harness, door):
    """The rows committed; only the reply was lost. Refunding here charged the re-send
    twice and left history with two identical exchanges, the first unacknowledged."""
    client, db, quota, _ = harness
    app.dependency_overrides[get_supabase] = lambda: _commit_then_raise_db(db, _gateway_520())
    if door == "stream":
        r = _post(client)
        names = [f[0] for f in _parse_sse(r.text)]
        assert names[-1] == "done", names
    else:
        _FakeChatService.fallback_result = {"content": "Plain answer. " * 3, "tokens_used": 30}
        r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
        assert r.status_code == 200, r.text
    assert quota.delivered == 1 and quota.refunds == [], quota.every_call
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"]
    assert len(assistant) == 1 and assistant[0].get("id"), "ids must be pre-minted"


@pytest.mark.parametrize("door", ["stream", "send"])
def test_a_transient_failure_on_an_uncommitted_insert_still_refunds(harness, door):
    """The re-read finds nothing → the write never landed → the existing refund stands."""
    client, db, quota, _ = harness
    app.dependency_overrides[get_supabase] = lambda: _raising_db(db, "chat_messages", _gateway_520())
    if door == "stream":
        r = _post(client)
        assert [f[0] for f in _parse_sse(r.text)][-1] == "error"
        assert quota.refunds == ["chat_stream_persist_failed"]
    else:
        _FakeChatService.fallback_result = {"content": "Plain answer. " * 3, "tokens_used": 30}
        r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
        assert r.status_code != 200
        assert quota.refunds == ["chat_undelivered"]
    assert quota.delivered == 0


def test_the_non_stream_door_persists_the_same_rich_content_shape_as_the_stream_door(harness):
    """F03-9 / F01-7: thinking + sources + widget(s), never a bare `{"widget": w}`."""
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {
        "content": "Plain answer. " * 3, "tokens_used": 30,
        "sources": [{"kind": "screen", "label": "Stock detail", "detail": "AAPL"}],
        "widget": {"widget_type": "stock_chart", "ticker": "AAPL"},
    }
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code == 200, r.text
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    rich = assistant["rich_content"]
    assert set(rich) >= {"thinking", "sources", "widget", "widgets"}, rich
    assert rich["thinking"]["source_count"] == 1 and rich["thinking"]["stages"] == []
    assert isinstance(rich["thinking"]["elapsed_ms"], int)
    assert rich["widgets"] == [rich["widget"]]


# ── E7: the grounded asset's card once per session ──────────────────────────
# The tester: "It doesn't need to show the price chart for the second question. Only
# show at the first question only." The base card was appended on EVERY streamed turn.

_DOGE_CARD = {"widget_type": "stock_chart", "ticker": "DOGEUSD", "company_name": "Dogecoin",
              "current_price": 0.09, "change": 0.0, "change_percent": 3.3, "day_high": 0.0,
              "day_low": 0.0, "volume": 1, "avg_volume": 0, "historical_data": []}


def _doge_session(db):
    db.session_row.update({"session_type": "STOCK", "stock_id": "DOGE",
                           "context_type": "CRYPTO", "reference_id": "DOGE"})


def test_the_base_card_is_attached_on_the_first_turn(harness):
    client, db, quota, _ = harness
    _doge_session(db)
    db.session_row["message_count"] = 0
    _FakeChatService.prep_overrides = {"widget": dict(_DOGE_CARD), "asset_type": "CRYPTO"}
    r = _post(client, message="Who maintains DOGE?")
    assert r.status_code == 200, r.text
    assert [w["ticker"] for w in _done_widgets(r)] == ["DOGEUSD"]


@pytest.mark.parametrize("count", [2, 4, "2", 10])
def test_the_base_card_is_not_attached_on_a_later_turn(harness, count):
    client, db, quota, _ = harness
    _doge_session(db)
    db.session_row["message_count"] = count
    _FakeChatService.prep_overrides = {"widget": dict(_DOGE_CARD), "asset_type": "CRYPTO"}
    r = _post(client, message="what is doge's market cap?")
    assert r.status_code == 200, r.text
    assert _done_widgets(r) == []
    # The quote still reached the model: prep (which folds the LIVE QUOTE line into the
    # instruction) ran exactly as before.
    assert _FakeChatService.instances[-1].prep_calls, "prep must still build the card/quote line"
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    assert "widget" not in assistant["rich_content"], "history replays the same decision"


@pytest.mark.parametrize("count", [None, "", "garbage", -1])
def test_a_malformed_message_count_reads_as_a_first_turn(harness, count):
    """Degrade to showing the card, never to never showing it."""
    client, db, quota, _ = harness
    _doge_session(db)
    db.session_row["message_count"] = count
    _FakeChatService.prep_overrides = {"widget": dict(_DOGE_CARD), "asset_type": "CRYPTO"}
    r = _post(client, message="Who maintains DOGE?")
    assert r.status_code == 200, r.text
    assert [w["ticker"] for w in _done_widgets(r)] == ["DOGEUSD"]


def test_a_tool_card_for_another_ticker_still_attaches_on_a_later_turn(harness):
    client, db, quota, _ = harness
    _doge_session(db)
    db.session_row["message_count"] = 2
    _FakeChatService.prep_overrides = {"widget": dict(_DOGE_CARD), "asset_type": "CRYPTO"}
    _FakeChatService.events = [
        ("tool", {"name": "get_stock_chart_data", "args": {"ticker": "BTCUSD"},
                  "result": {**_DOGE_CARD, "ticker": "BTCUSD", "company_name": "Bitcoin"}}),
        ("answer", "Bitcoin is larger."),
    ]
    r = _post(client, message="how does it compare to bitcoin?")
    assert r.status_code == 200, r.text
    assert [w["ticker"] for w in _done_widgets(r)] == ["BTCUSD"]


def test_a_tool_card_for_the_screen_asset_is_dropped_on_a_later_turn(harness):
    """The model re-fetched the grounded coin's own chart on turn two: the card the
    user already has must not come back under a one-line answer."""
    client, db, quota, _ = harness
    _doge_session(db)
    db.session_row["message_count"] = 2
    _FakeChatService.prep_overrides = {"widget": dict(_DOGE_CARD), "asset_type": "CRYPTO"}
    _FakeChatService.events = [
        ("tool", {"name": "get_stock_chart_data", "args": {"ticker": "DOGEUSD"},
                  "result": dict(_DOGE_CARD)}),
        ("answer", "Dogecoin's market cap is $13.49 billion."),
    ]
    r = _post(client, message="what is doge's market cap?")
    assert r.status_code == 200, r.text
    assert _done_widgets(r) == []


def test_a_tool_card_for_the_screen_asset_on_the_first_turn_is_deduped_not_doubled(harness):
    client, db, quota, _ = harness
    _doge_session(db)
    db.session_row["message_count"] = 0
    _FakeChatService.prep_overrides = {"widget": dict(_DOGE_CARD), "asset_type": "CRYPTO"}
    _FakeChatService.events = [
        ("tool", {"name": "get_stock_chart_data", "args": {"ticker": "DOGEUSD"},
                  "result": dict(_DOGE_CARD)}),
        ("answer", "Dogecoin trades around nine cents."),
    ]
    r = _post(client, message="what's the price?")
    assert r.status_code == 200, r.text
    assert [w["ticker"] for w in _done_widgets(r)] == ["DOGEUSD"]


def test_an_ungrounded_session_keeps_every_tool_card(harness):
    """No base card → nothing to suppress: a general chat that asks about AAPL twice
    gets its tool card both times."""
    client, db, quota, _ = harness
    db.session_row["message_count"] = 6
    _FakeChatService.events = [
        ("tool", {"name": "get_stock_chart_data", "args": {"ticker": "AAPL"},
                  "result": {**_DOGE_CARD, "ticker": "AAPL", "company_name": "Apple"}}),
        ("answer", "Apple is doing fine."),
    ]
    r = _post(client)
    assert r.status_code == 200, r.text
    assert [w["ticker"] for w in _done_widgets(r)] == ["AAPL"]


def test_the_fallback_honours_the_first_turn_verdict(harness):
    client, db, quota, _ = harness
    _doge_session(db)
    db.session_row["message_count"] = 2
    _FakeChatService.fallback_result = {"content": "Plain answer. " * 3, "tokens_used": 30}
    async def _boom(*a, **k):
        yield ("answer", "partial…")
        raise RuntimeError("stream died")
    orig = _FakeGemini.stream_agentic
    _FakeGemini.stream_agentic = lambda self, prompt, **kw: _boom()
    try:
        r = _post(client, message="what is doge's market cap?")
    finally:
        _FakeGemini.stream_agentic = orig
    assert r.status_code == 200, r.text
    assert _FakeChatService.instances[-1].fallback_kwargs["attach_base_widget"] is False


def test_the_fallback_on_a_first_turn_asks_for_the_card(harness):
    client, db, quota, _ = harness
    _doge_session(db)
    db.session_row["message_count"] = 0
    _FakeChatService.fallback_result = {"content": "Plain answer. " * 3, "tokens_used": 30}
    async def _boom(*a, **k):
        yield ("answer", "partial…")
        raise RuntimeError("stream died")
    orig = _FakeGemini.stream_agentic
    _FakeGemini.stream_agentic = lambda self, prompt, **kw: _boom()
    try:
        r = _post(client, message="Who maintains DOGE?")
    finally:
        _FakeGemini.stream_agentic = orig
    assert r.status_code == 200, r.text
    assert _FakeChatService.instances[-1].fallback_kwargs["attach_base_widget"] is True


@pytest.mark.parametrize("count,expected", [(0, True), (2, False), (None, True), ("x", True)])
def test_the_non_stream_door_passes_the_same_first_turn_verdict(harness, count, expected):
    client, db, quota, _ = harness
    _doge_session(db)
    db.session_row["message_count"] = count
    _FakeChatService.fallback_result = {"content": "Plain answer. " * 3, "tokens_used": 30}
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code == 200, r.text
    assert _FakeChatService.instances[-1].fallback_kwargs["attach_base_widget"] is expected


# ── E6: the session LIST — error contract + has_more paging ──────────────────
# The history panel fetched one `limit=50` page and the tester's account had grown past
# it, so the oldest chats fell off the list with nothing saying so; a failed refresh
# surfaced as a bare 500 the client could not read.

def _list_db(base, rows):
    class _ListDB(_FakeDB):
        def table(self, name):
            q = super().table(name)
            if name == "chat_sessions":
                captured = {}

                def _range(lo, hi):
                    captured["range"] = (lo, hi)
                    return q

                def _exec():
                    self.calls.append(("chat_sessions", "select-list", captured.get("range")))
                    lo, hi = captured.get("range", (0, len(rows)))
                    return _Result(rows[lo:hi + 1])
                q.range = _range
                q.execute = _exec
            return q
    return _ListDB(base.session_row)


def _session_rows(n):
    return [{
        "id": f"s-{i:03d}", "title": f"Chat {i}", "session_type": "NORMAL", "stock_id": None,
        "context_type": None, "reference_id": None, "preview_message": None,
        "message_count": 2, "is_saved": False,
        "created_at": "2026-09-01T00:00:00+00:00", "last_message_at": f"2026-09-{1 + i % 28:02d}T00:00:00+00:00",
    } for i in range(n)]


def test_a_failed_session_list_returns_the_error_contract_not_a_500(harness):
    client, db, quota, _ = harness
    app.dependency_overrides[get_supabase] = lambda: _raising_db(db, "chat_sessions", _gateway_520())
    r = client.get("/api/v1/chat/sessions?limit=50&offset=0")
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["error_code"] == "SYSTEM_BUSY"
    assert body["details"]["step"] == "chat_session_list"
    assert body["user_message"]


def test_a_deterministic_session_list_failure_is_the_same_contract(harness, caplog):
    import logging
    client, db, quota, _ = harness
    app.dependency_overrides[get_supabase] = lambda: _raising_db(db, "chat_sessions", _pgrst("42P01"))
    with caplog.at_level(logging.ERROR, logger="app.api.v1.endpoints.chat"):
        r = client.get("/api/v1/chat/sessions")
    assert r.status_code == 409 and r.json()["error_code"] == "SYSTEM_BUSY"
    assert any("chat_sessions list failed" in rec.getMessage() for rec in caplog.records), \
        "a deterministic failure is logged at ERROR with its type"


@pytest.mark.parametrize("n,limit,offset,expect_len,expect_more", [
    (57, 50, 0, 50, True),     # the tester's account: 57 sessions, one 50-row page
    (57, 50, 50, 7, False),    # the second page closes the walk
    (50, 50, 0, 50, False),    # exactly one page — no phantom next page
    (0, 50, 0, 0, False),
    (1, 50, 0, 1, False),
    (3, 2, 0, 2, True),
    (3, 2, 2, 1, False),
    (3, 2, 4, 0, False),       # past the end
])
def test_session_list_pages_with_an_exact_has_more_probe(harness, n, limit, offset, expect_len, expect_more):
    client, db, quota, _ = harness
    app.dependency_overrides[get_supabase] = lambda: _list_db(db, _session_rows(n))
    r = client.get(f"/api/v1/chat/sessions?limit={limit}&offset={offset}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["sessions"]) == expect_len
    assert body["total"] == expect_len, "`total` keeps its page-length meaning for old builds"
    assert body["has_more"] is expect_more
    ids = [s["id"] for s in body["sessions"]]
    assert ids == [f"s-{i:03d}" for i in range(offset, min(n, offset + limit))], "no row skipped or doubled"


def test_the_probe_row_is_never_returned(harness):
    """`limit + 1` rows are fetched; exactly `limit` may leave the server."""
    client, db, quota, _ = harness
    listdb = _list_db(db, _session_rows(12))
    app.dependency_overrides[get_supabase] = lambda: listdb
    r = client.get("/api/v1/chat/sessions?limit=5&offset=0")
    assert len(r.json()["sessions"]) == 5
    rng = [c for c in listdb.calls if c[1] == "select-list"][0][2]
    assert rng == (0, 5), "range must ask for limit+1 rows (0..5 inclusive)"


# ── E1: the join between a cut answer and its continuation ───────────────────
# First live run under a forced cap: "printing" + "more" rendered "printingmore".

@pytest.mark.parametrize("partial,cont,expected", [
    ("a country printing", "more money", " more money"),          # word boundary → space
    ("For Polygon (MATIC), the", " supply is uncapped", " supply is uncapped"),  # already spaced
    ("ends with a period.", "Next sentence", " Next sentence"),
    ("market cap is $13.", "49 billion", "49 billion"),           # a decimal seam is one number
    ("about 13,", "000 coins", "000 coins"),
    ("value of 13", ".49", ".49"),                                 # a digit + '.' is not a word edge
    ("printing\n", "more", "more"),                                # partial ends in whitespace
    ("printing", "\nmore", "\nmore"),                              # continuation opens with whitespace
    ("**Proof of Work", "**: the miners", "**: the miners"),       # closes the open bold span
    ("", "anything", "anything"),
    ("anything", "", ""),
    ("the supply is uncapped, so it is", "the supply is uncapped, so it is mildly inflationary",
     " mildly inflationary"),                                      # repeated tail trimmed (≥12 chars)
    ("THE SUPPLY IS UNCAPPED", "the supply is uncapped and growing", " and growing"),  # case-insensitive
    ("supply is", "supply is uncapped", " supply is uncapped"),   # 9-char overlap: too short to trust
])
def test_join_continuation_repairs_the_seam(partial, cont, expected):
    assert chat_mod._join_continuation(partial, cont) == expected


def test_join_continuation_mid_word_cut_is_the_accepted_cost():
    """A ceiling that lands INSIDE a multi-token word gets a spurious space. Documented
    rather than special-cased: cuts land at token boundaries and tokens carry their
    leading space, so the word-end case is the common one and the prompt tells the
    model to finish the word first."""
    assert chat_mod._join_continuation("deflationa", "ry") == " ry"


def test_the_continuation_is_joined_before_it_reaches_the_bubble(harness):
    client, db, quota, _ = harness
    _FakeChatService.events = [("answer", "imagine a country printing"), ("finish", "MAX_TOKENS")]
    _FakeGemini.continue_events = [("answer", "more"), ("answer", " money every year.")]
    r = _post(client, message="Is DOGE inflationary?")
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    done = frames[-1][1]["message"]
    assert done["content"] == "imagine a country printing more money every year."
    tokens = [d["delta"] for e, d in frames if e == "token"]
    assert " more money every year." in tokens, "the first chunks are buffered and joined once"
    assert quota.settled == []


def test_a_repeated_tail_in_the_continuation_is_trimmed(harness):
    client, db, quota, _ = harness
    _FakeChatService.events = [("answer", "Dogecoin has no supply cap, so it is"), ("finish", "MAX_TOKENS")]
    _FakeGemini.continue_events = [("answer", "no supply cap, so it is"), ("answer", " mildly inflationary.")]
    r = _post(client, message="Is DOGE inflationary?")
    assert r.status_code == 200, r.text
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done["content"] == "Dogecoin has no supply cap, so it is mildly inflationary."


def test_a_short_continuation_that_never_fills_the_buffer_is_still_delivered(harness):
    client, db, quota, _ = harness
    _FakeChatService.events = [("answer", "the answer is"), ("finish", "MAX_TOKENS")]
    _FakeGemini.continue_events = [("answer", "yes.")]
    r = _post(client, message="Is DOGE inflationary?")
    assert r.status_code == 200, r.text
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done["content"] == "the answer is yes."
    assert done.get("truncated") is None


# ── review findings (2026-09-19): a cut is continued and chipped ONLY when it was the
# output ceiling; `no_tools` outranks `truncated` for the ledger; the chip rides the insert.

@pytest.mark.parametrize("reason", ["SAFETY", "RECITATION", "OTHER", "FINISH_REASON_SAFETY"])
def test_a_non_length_cut_is_marked_and_refunded_but_neither_continued_nor_chipped(harness, reason):
    """Asking the model to resume a passage the safety / recitation filter stopped is a
    wasted capped round with a false premise, and a Continue chip after it is a dead end
    (the E3 rule). The turn is still marked and refunded like any cut."""
    client, db, quota, _ = harness
    _FakeChatService.events = [("answer", "Some text the filter stopped"), ("finish", reason)]
    _FakeGemini.continue_events = [("answer", " never used")]
    r = _post(client, message="tell me about it")
    assert r.status_code == 200, r.text
    assert _FakeGemini.continue_calls == [], "no continuation past a non-length stop"
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done["truncated"] is True
    assert done.get("suggestions") is None, "no Continue chip, and no model chips off a half answer"
    assert _FakeChatService.instances[-1].suggestion_calls == 0
    assert quota.settled == ["chat_degraded_truncated"]
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    assert assistant["rich_content"]["finish_reason"] == reason
    assert "suggestions" not in assistant["rich_content"]


def test_the_non_stream_door_gives_a_safety_cut_no_continue_chip(harness):
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {
        "content": "Some text the filter stopped", "tokens_used": 30,
        "degraded": "truncated", "truncated": True, "finish_reason": "SAFETY",
    }
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code == 200, r.text
    assert r.json()["truncated"] is True and r.json().get("suggestions") is None
    assert quota.settled == ["chat_degraded_truncated"]


def test_the_continue_chip_rides_the_atomic_insert_on_the_stream_door(harness):
    """Known before the write, so a disconnect after the insert cannot leave a cut row
    with no way out — the same shape the non-stream door persists."""
    client, db, quota, _ = harness
    _FakeChatService.events = list(_CUT_EVENTS)          # continuation yields nothing → still cut
    r = _post(client, message="Is MATIC inflationary?")
    assert r.status_code == 200, r.text
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    assert assistant["rich_content"]["suggestions"] == [chat_mod._CONTINUE_CHIP]
    updates = [c for c in db.calls if c[0] == "chat_messages" and c[1] == "update"
               and isinstance(c[2], dict) and "suggestions" in (c[2].get("rich_content") or {})]
    assert updates == [], "no follow-up write for a chip that was already inserted"
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done["suggestions"] == [chat_mod._CONTINUE_CHIP]


def test_every_tool_failing_outranks_the_truncation_label_for_the_ledger(harness):
    """The non-stream door labels an all-tools-failed answer `no_tools` first-wins; the
    stream door's `finish` handler used to claim the slot first, so the same shape was
    refunded under a different reason per door. The truncation MARK is unaffected."""
    client, db, quota, _ = harness
    _FakeChatService.events = [
        ("tool", {"name": "get_stock_chart_data", "args": {"ticker": "AAPL"},
                  "result": {"error": "timed_out", "tool": "get_stock_chart_data", "upstream": True}}),
        ("answer", "Apple is doing fine, from memory, but the"),
        ("finish", "MAX_TOKENS"),
    ]
    r = _post(client)
    assert r.status_code == 200, r.text
    assert quota.settled == ["chat_degraded_no_tools"]
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done["truncated"] is True and done["suggestions"] == [chat_mod._CONTINUE_CHIP]


def test_every_tool_failing_still_refunds_when_the_continuation_completes(harness):
    client, db, quota, _ = harness
    _FakeChatService.events = [
        ("tool", {"name": "get_stock_chart_data", "args": {"ticker": "AAPL"},
                  "result": {"error": "timed_out", "tool": "get_stock_chart_data", "upstream": True}}),
        ("answer", "Apple is doing fine, from memory, but the"),
        ("finish", "MAX_TOKENS"),
    ]
    _FakeGemini.continue_events = [("answer", " chart could not be fetched.")]
    r = _post(client)
    assert r.status_code == 200, r.text
    assert quota.settled == ["chat_degraded_no_tools"], "none of its live data, whatever the length"
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done.get("truncated") is None


def test_the_answer_model_is_handed_to_the_thinking_budget_resolver(harness, monkeypatch):
    """The cheap route (`CHAT_CHEAP_MODEL`) does not think unless a budget is attached, so
    the flagship's ceiling must not be forwarded to it."""
    from app.config import settings
    import app.services.agents.chat_router as router
    client, db, quota, _ = harness
    monkeypatch.setattr(router, "select_model", lambda *a, **k: settings.CHAT_CHEAP_MODEL)
    r = _post(client)
    assert r.status_code == 200, r.text
    call = _FakeChatService.instances[-1].gemini.stream_calls[-1]
    assert call["model_name"] == settings.CHAT_CHEAP_MODEL
    assert call["thinking_budget"] is None


# ── review finding (2026-09-19): a first-turn card fetch that failed must not leave the
# session cardless forever — a later turn asks the rows, not the counter.

def test_a_later_turn_gets_the_card_when_no_earlier_answer_rendered_one(harness):
    client, db, quota, _ = harness
    _doge_session(db)
    db.session_row["message_count"] = 2
    db.prior_card = False                      # turn 1's fetch timed out: cardless row
    _FakeChatService.prep_overrides = {"widget": dict(_DOGE_CARD), "asset_type": "CRYPTO"}
    r = _post(client, message="what is doge's market cap?")
    assert r.status_code == 200, r.text
    assert [w["ticker"] for w in _done_widgets(r)] == ["DOGEUSD"]
    assert any(c[1] == "select-card-probe" for c in db.calls), "the rows were asked"


def test_the_card_probe_is_skipped_on_the_first_turn_and_on_ungrounded_sessions(harness):
    client, db, quota, _ = harness
    db.session_row["message_count"] = 4        # ungrounded (no stock_id / reference_id)
    r = _post(client)
    assert r.status_code == 200, r.text
    assert not any(c[1] == "select-card-probe" for c in db.calls)
    db.calls.clear()
    _doge_session(db)
    db.session_row["message_count"] = 0
    _FakeChatService.prep_overrides = {"widget": dict(_DOGE_CARD), "asset_type": "CRYPTO"}
    r = _post(client, message="Who maintains DOGE?")
    assert r.status_code == 200, r.text
    assert not any(c[1] == "select-card-probe" for c in db.calls), "the counter already answers"


def test_a_failing_card_probe_falls_back_to_the_count_rule(harness):
    client, db, quota, _ = harness
    _doge_session(db)
    db.session_row["message_count"] = 2
    _FakeChatService.prep_overrides = {"widget": dict(_DOGE_CARD), "asset_type": "CRYPTO"}

    class _ProbeBoom(_FakeDB):
        def table(self, name):
            q = super().table(name)
            if name == "chat_messages":
                orig_is = q.is_

                def _is(column, value):
                    orig_is(column, value)
                    if q.op == "select-card-probe":
                        def _boom():
                            raise RuntimeError("probe exploded")
                        q.execute = _boom
                    return q
                q.is_ = _is
            return q
    boom = _ProbeBoom(db.session_row)
    app.dependency_overrides[get_supabase] = lambda: boom
    r = _post(client, message="what is doge's market cap?")
    assert r.status_code == 200, r.text
    assert _done_widgets(r) == [], "unknown → no card, never a guess"


def test_the_non_stream_door_asks_the_rows_too(harness):
    client, db, quota, _ = harness
    _doge_session(db)
    db.session_row["message_count"] = 2
    db.prior_card = False
    _FakeChatService.fallback_result = {"content": "Plain answer. " * 3, "tokens_used": 30}
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code == 200, r.text
    assert _FakeChatService.instances[-1].fallback_kwargs["attach_base_widget"] is True


# ── the chip's grounding verdict (`context_grounded`) on the wire ────────────
#
# iOS's "Grounded on Research Report · AAPL" chip keyed on the context TYPE alone. The server's
# verdict (prep / `generate_response` → `context_grounded`) now reaches it three ways: an early
# `grounding` frame, the `done` message, and the persisted row a history reload replays.

def _report_session(db):
    db.session_row.update({"context_type": "TICKER_REPORT", "reference_id": "AAPL|warren_buffett",
                           "stock_id": "AAPL"})


def _assistant_rich(db) -> Dict[str, Any]:
    return [m for m in db.inserted_messages if m.get("role") == "assistant"][0]["rich_content"]


def _stream_dies(monkeypatch):
    async def _boom(*a, **k):
        yield ("answer", "partial…")
        raise RuntimeError("stream died")
    monkeypatch.setattr(_FakeGemini, "stream_agentic", lambda self, prompt, **kw: _boom())


@pytest.mark.parametrize("verdict", [True, False])
def test_the_verdict_rides_an_early_frame_the_done_message_and_the_row(harness, verdict):
    client, db, quota, _ = harness
    _report_session(db)
    _FakeChatService.prep_overrides = {"context_grounded": verdict}
    r = _post(client)
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    names = [f[0] for f in frames]
    grounding = [d for e, d in frames if e == "grounding"]
    assert grounding == [{"context_grounded": verdict}]
    # Early: right after prep, before a single answer token — the chip is corrected while
    # the answer streams, not after it.
    assert names.index("meta") < names.index("grounding") < names.index("token")
    assert frames[-1][1]["message"]["context_grounded"] is verdict
    assert _assistant_rich(db)["context_grounded"] is verdict
    assert quota.delivered == 1 and quota.refunds == []


@pytest.mark.parametrize("prep_value", ["absent", None, 1, "false"])
def test_no_verdict_means_no_frame_no_field_and_an_unchanged_row(harness, prep_value):
    """A context type with no verdict (and a malformed prep value) must not invent one —
    iOS keeps the chip it has, and the persisted blob is the one it always was."""
    client, db, quota, _ = harness
    if prep_value != "absent":
        _FakeChatService.prep_overrides = {"context_grounded": prep_value}
    r = _post(client)
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    assert "grounding" not in [f[0] for f in frames]
    assert frames[-1][1]["message"]["context_grounded"] is None
    assert "context_grounded" not in _assistant_rich(db)


def test_the_fallback_answer_carries_its_own_verdict(harness, monkeypatch):
    """prep found the report, the stream died, and `generate_response` re-resolved WITHOUT
    it (the cache rolled over in between). The persisted answer was grounded on the
    fallback's resolve, so `done` and the row say False even though the early frame said True."""
    client, db, quota, _ = harness
    _report_session(db)
    _FakeChatService.prep_overrides = {"context_grounded": True}
    _FakeChatService.fallback_result = {"content": "General answer. " * 3, "tokens_used": 40,
                                        "context_grounded": False}
    _stream_dies(monkeypatch)
    r = _post(client)
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    assert [d for e, d in frames if e == "grounding"] == [{"context_grounded": True}]
    assert frames[-1][1]["message"]["context_grounded"] is False
    assert _assistant_rich(db)["context_grounded"] is False


def test_a_fallback_without_a_verdict_keeps_preps(harness, monkeypatch):
    client, db, quota, _ = harness
    _report_session(db)
    _FakeChatService.prep_overrides = {"context_grounded": False}
    _FakeChatService.fallback_result = {"content": "General answer. " * 3, "tokens_used": 40}
    _stream_dies(monkeypatch)
    r = _post(client)
    assert r.status_code == 200, r.text
    assert _parse_sse(r.text)[-1][1]["message"]["context_grounded"] is False


def test_a_prep_failure_takes_the_fallbacks_verdict(harness, monkeypatch):
    """prep raised before it could assign anything: the verdict is unbound there, so the
    turn must still persist with the fallback's (and never crash on an unbound name)."""
    client, db, quota, _ = harness
    _report_session(db)

    async def _prep_boom(self, **kw):
        raise RuntimeError("prep exploded")
    monkeypatch.setattr(_FakeChatService, "prepare_stream_generation", _prep_boom)
    _FakeChatService.fallback_result = {"content": "General answer. " * 3, "tokens_used": 40,
                                        "context_grounded": False}
    r = _post(client)
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    assert "grounding" not in [f[0] for f in frames]
    assert frames[-1][0] == "done"
    assert frames[-1][1]["message"]["context_grounded"] is False
    assert _assistant_rich(db)["context_grounded"] is False


@pytest.mark.parametrize("verdict", [True, False, None])
def test_the_non_stream_door_returns_and_persists_the_same_verdict(harness, verdict):
    client, db, quota, _ = harness
    _report_session(db)
    _FakeChatService.fallback_result = {"content": "Plain answer. " * 3, "tokens_used": 30,
                                        "context_grounded": verdict}
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code == 200, r.text
    assert r.json()["context_grounded"] is verdict
    rich = _assistant_rich(db)
    if verdict is None:
        assert "context_grounded" not in rich
    else:
        assert rich["context_grounded"] is verdict


# ── report chat's web search through the stream door (2026-10-02) ─────────────


def _web_turn():
    from app.services.chat_web_search_service import WebSearchTurn
    return WebSearchTurn(user_id=_USER["id"])


def _synthesize_router(monkeypatch):
    import app.services.agents.chat_router as router
    monkeypatch.setattr(router, "route_question",
                        _async_value({"specialists": ["valuation", "moat"], "mode": "synthesize",
                                      "labels": ["Valuation", "Moat"], "degraded": False}))


def test_a_web_turn_is_answered_in_single_mode_with_the_tool(harness, monkeypatch):
    client, db, quota, _ = harness
    _synthesize_router(monkeypatch)
    turn = _web_turn()
    _FakeChatService.prep_overrides = {"web_turn": turn, "web_search_granted": True,
                                       "asset_type": "STOCK"}
    r = _post(client, message="Can you verify the DOJ case?")
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    routing = [d for e, d in frames if e == "routing"]
    assert routing == [{"specialists": ["valuation"], "labels": ["Valuation"], "mode": "single"}], \
        "the routing frame must never promise lenses a web turn will not run"
    sent = _FakeChatService.instances[-1].gemini.stream_calls
    assert len(sent) == 1, "single mode: one agentic stream, not a synthesis"
    declared = {fd.name for t in sent[0]["tools"] for fd in (t.function_declarations or [])}
    assert "web_search" in declared and "web_search" in sent[0]["tool_handlers"]


def test_an_ordinary_turn_keeps_its_synthesis_and_has_no_tool(harness, monkeypatch):
    client, db, quota, _ = harness
    _synthesize_router(monkeypatch)
    called = []
    monkeypatch.setattr(_FakeChatService, "stream_synthesis",
                        lambda self, prep, msg, route, tools, handlers, signals=None:
                        (called.append((route, handlers)) or _events(("answer", "merged answer."))()))
    r = _post(client, message="What is the moat?")
    assert r.status_code == 200, r.text
    routing = [d for e, d in _parse_sse(r.text) if e == "routing"]
    assert routing and routing[0]["mode"] == "synthesize"
    route, handlers = called[0]
    assert route["mode"] == "synthesize" and "web_search" not in handlers


def test_a_tool_start_event_sends_no_frame(harness):
    client, db, quota, _ = harness
    _FakeChatService.events = [("tool_start", {"name": "get_ticker_news"}),
                               ("tool", {"name": "get_ticker_news", "args": {"ticker": "AAPL"},
                                         "result": {"articles": []}}),
                               ("answer", "Nothing new today.")]
    r = _post(client)
    frames = _parse_sse(r.text)
    names = [f[0] for f in frames]
    assert "tool_start" not in names and names.count("tool_step") == 1
    assert frames[-1][1]["message"]["content"].startswith("Nothing new today.")


def test_the_fallback_is_handed_the_streams_web_turn(harness):
    client, db, quota, _ = harness
    turn = _web_turn()
    _FakeChatService.prep_overrides = {"web_turn": turn, "web_search_granted": True}
    _FakeChatService.fallback_result = {"content": "Fallback answer. " * 3, "tokens_used": 30,
                                        "web_search_used": True, "web_sources": []}

    async def _boom(*a, **k):
        yield ("answer", "partial…")
        raise RuntimeError("stream died")
    orig = _FakeGemini.stream_agentic
    _FakeGemini.stream_agentic = lambda self, prompt, **kw: _boom()
    try:
        r = _post(client, message="Can you verify the DOJ case?")
    finally:
        _FakeGemini.stream_agentic = orig
    assert r.status_code == 200, r.text
    svc = _FakeChatService.instances[-1]
    assert svc.fallback_calls == 1 and svc.fallback_kwargs["web_turn"] is turn


def _delivered_web_result():
    return {"web_search": True, "status": "ok", "result_count": 1,
            "results": [{"title": "DOJ case advances", "publisher": "Reuters",
                         "published": "2026-09-30", "snippet": "The case advanced."}]}


def test_a_cut_web_answer_is_not_auto_continued(harness):
    client, db, quota, _ = harness
    _FakeChatService.prep_overrides = {"web_turn": _web_turn(), "web_search_granted": True,
                                       "system_instruction_no_tools": "SYS-NO-TOOLS"}
    _FakeChatService.events = [("tool", {"name": "web_search", "args": {"query": "DOJ case"},
                                         "result": _delivered_web_result()}),
                               ("answer", "Reuters, Sep 30, 2026: the case advanced and the"),
                               ("finish", "MAX_TOKENS")]
    _FakeGemini.continue_events = [("answer", " judge set a date.")]
    r = _post(client, message="Can you verify the DOJ case?")
    assert r.status_code == 200, r.text
    assert _FakeGemini.continue_calls == [], "a continuation never saw the web results"
    # Charged since 2026-10-03 (owner): the forced, paid search was delivered — a refund here made
    # every long web ask a free search against the one global daily cap.
    assert quota.settled == [] and quota.refunds == []


@pytest.mark.parametrize("tool_events", [
    [],  # the gate opened but the model never searched
    [("tool", {"name": "web_search", "args": {"query": "DOJ case"},  # capped: nothing delivered
               "result": {"web_search": True, "status": "daily_limit", "result_count": 0,
                          "results": [], "error": "Daily web search limit reached."}})],
    [("tool", {"name": "web_search", "args": {"query": "DOJ case"},  # empty answer from the web
               "result": {"web_search": True, "status": "ok", "result_count": 0, "results": []}})],
])
def test_a_cut_web_intent_answer_without_web_results_is_continued(harness, tool_events):
    """Review 2026-10-02 MED: gating the continuation on the GATE (not on delivered results)
    made every cut web-intent answer settle free as truncated, no search required."""
    client, db, quota, _ = harness
    _FakeChatService.prep_overrides = {"web_turn": _web_turn(), "web_search_granted": True,
                                       "system_instruction_no_tools": "SYS-NO-TOOLS"}
    _FakeChatService.events = [*tool_events,
                               ("answer", "From the report, the moat rests on switching costs and the"),
                               ("finish", "MAX_TOKENS")]
    _FakeGemini.continue_events = [("answer", " installed base.")]
    r = _post(client, message="Can you verify the moat claim?")
    assert r.status_code == 200, r.text
    assert len(_FakeGemini.continue_calls) == 1, "nothing from the web to misattribute — continue"
    assert "chat_degraded_truncated" not in quota.settled


# ── report chat's web search: frames, caveat, pills and persistence (2026-10-02) ──
#
# The iOS wire contract: `tool_start {name: "web_search"}` (forwarded for web_search ONLY),
# `tool_step.skipped: true` when no search the user can be told about ran, a FULL `sources`
# frame re-sent when web pills arrive (base first, ≤5 web, one per host), `done` carrying the
# live list; the stored row keeps no web pill while CHAT_WEB_SOURCES_PERSIST is False,
# `thinking.source_count` counts what is stored, and `thinking.web_searched` marks a turn
# whose web results reached the answer. The caveat is code-authored and appended last.

from app.services.chat_security import WEB_CAVEAT_LEAD as _CAVEAT_LEAD

_BASE_PILL = {"label": "Cay research report", "detail": "AAPL"}
_WEB_PILL = {"kind": "web", "label": "Web", "detail": "Reuters", "title": "DOJ case advances",
             "url": "https://www.reuters.com/legal/apple-doj/", "published_at": "2026-09-30"}
_WEB_PILL_2 = {"kind": "web", "label": "Web", "detail": "AP News", "title": "Apple responds",
               "url": "https://apnews.com/article/apple", "published_at": None}
_DATED_CAVEAT = _CAVEAT_LEAD + " Your report reflects data as of Sep 22, 2026."


def _turn_with_pills(pills):
    """A real `WebSearchTurn` whose search FINISHED with these pills (status ok)."""
    import asyncio as _asyncio
    from app.services.chat_web_search_service import WebSearchOutcome, WebSearchTurn
    turn = WebSearchTurn(user_id=_USER["id"])
    loop = _asyncio.new_event_loop()
    try:
        fut = loop.create_future()
        fut.set_result(WebSearchOutcome(status="ok", query="Apple DOJ case",
                                        results=[{"n": 1}], pills=[dict(p) for p in pills]))
    finally:
        loop.close()
    turn._task = fut
    return turn


def _web_prep(turn, **extra):
    _FakeChatService.prep_overrides = {
        "web_turn": turn, "web_search_granted": True, "asset_type": "STOCK",
        "sources": [dict(_BASE_PILL)], "report_as_of": "Sep 22, 2026", **extra,
    }


def _web_tool_events(result=None, *, memo_replay=False):
    res = result if result is not None else _delivered_web_result()
    evs = [("tool_start", {"name": "web_search"}),
           ("tool", {"name": "web_search", "args": {"query": "Apple DOJ case"}, "result": res})]
    if memo_replay:
        evs.append(("tool", {"name": "web_search", "args": {"query": "Apple DOJ case"},
                             "result": res, "memoized": True}))
    return evs


def _assistant_row(db):
    return [m for m in db.inserted_messages if m.get("role") == "assistant"][-1]


def test_a_delivered_web_search_streams_the_whole_contract(harness, monkeypatch):
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", False)
    _web_prep(_turn_with_pills([_WEB_PILL, _WEB_PILL_2]))
    _FakeChatService.events = [*_web_tool_events(),
                               ("answer", "Reuters, Sep 30, 2026: the DOJ case advanced.")]
    r = _post(client, message="Can you verify the DOJ case?")
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    names = [e for e, _ in frames]

    # tool_start → tool_step → the FULL sources list, in that order.
    assert [d for e, d in frames if e == "tool_start"] == [{"name": "web_search"}]
    step = [d for e, d in frames if e == "tool_step"][0]
    assert step == {"name": "web_search"}, "no skipped flag, no args, no error text (OUT-6)"
    sources_frames = [d["sources"] for e, d in frames if e == "sources"]
    assert sources_frames[0] == [_BASE_PILL]
    assert sources_frames[-1] == [_BASE_PILL, _WEB_PILL, _WEB_PILL_2], "base first, then web"
    assert names.index("tool_start") < names.index("tool_step") < len(names) - 1 - names[::-1].index("sources")
    assert names.index("tool_start") < names.index("token")

    # The caveat: appended last, with the report date, as ONE live token and in `done`.
    tokens = [d["delta"] for e, d in frames if e == "token"]
    assert tokens[-1] == "\n\n" + _DATED_CAVEAT
    done = frames[-1][1]["message"]
    assert done["content"] == "Reuters, Sep 30, 2026: the DOJ case advanced.\n\n" + _DATED_CAVEAT
    assert done["sources"] == [_BASE_PILL, _WEB_PILL, _WEB_PILL_2], "done carries the LIVE list"
    assert done["thinking"]["web_searched"] is True

    # Stored: no web pill (persistence off), source_count counts what is stored, the flag kept.
    row = _assistant_row(db)
    assert row["content"] == done["content"]
    assert row["rich_content"]["sources"] == [_BASE_PILL]
    assert row["rich_content"]["thinking"]["source_count"] == 1
    assert row["rich_content"]["thinking"]["web_searched"] is True
    assert done["thinking"]["source_count"] == 1
    assert done["rich_content"]["sources"] == [_BASE_PILL], "the raw echo is the stored copy"
    assert quota.refunds == [] and quota.settled == []


def test_with_persistence_on_the_row_keeps_the_web_pills(harness, monkeypatch):
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", True)
    _web_prep(_turn_with_pills([_WEB_PILL]))
    _FakeChatService.events = [*_web_tool_events(), ("answer", "Reuters: the case advanced.")]
    r = _post(client, message="Can you verify the DOJ case?")
    frames = _parse_sse(r.text)
    row = _assistant_row(db)
    assert row["rich_content"]["sources"] == [_BASE_PILL, _WEB_PILL]
    assert row["rich_content"]["thinking"]["source_count"] == 2
    assert frames[-1][1]["message"]["sources"] == [_BASE_PILL, _WEB_PILL]


@pytest.mark.parametrize("result,skipped", [
    ({"web_search": True, "status": "daily_limit", "result_count": 0, "results": []}, True),
    ({"web_search": True, "status": "disabled", "result_count": 0, "results": []}, True),
    ({"web_search": True, "status": "unavailable", "result_count": 0, "results": [],
      "error": "web search unavailable", "upstream": True}, True),
    ({"error": "invalid or missing web query", "note": "…"}, True),
    ({"error": "TimeoutError: tool timed out", "upstream": True}, True),
    ({"web_search": True, "status": "no_results", "result_count": 0, "results": []}, False),
])
def test_a_search_that_delivered_nothing_earns_no_pill_no_caveat_and_no_badge(
    harness, monkeypatch, result, skipped,
):
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", True)
    # Even a turn object holding pills must not leak them when the TOOL RESULT delivered nothing.
    _web_prep(_turn_with_pills([_WEB_PILL]))
    _FakeChatService.events = [*_web_tool_events(result),
                               ("answer", "The daily web-search limit was reached; from the report: …")]
    r = _post(client, message="Can you verify the DOJ case?")
    frames = _parse_sse(r.text)
    step = [d for e, d in frames if e == "tool_step"][0]
    assert step.get("skipped", False) is skipped
    assert [d["sources"] for e, d in frames if e == "sources"] == [[_BASE_PILL]], "no re-send"
    done = frames[-1][1]["message"]
    assert _CAVEAT_LEAD not in done["content"]
    assert done["sources"] == [_BASE_PILL]
    assert "web_searched" not in done["thinking"]
    assert "web_searched" not in _assistant_row(db)["rich_content"]["thinking"]


def test_a_memoized_replay_sends_no_second_sources_frame(harness, monkeypatch):
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", False)
    _web_prep(_turn_with_pills([_WEB_PILL]))
    _FakeChatService.events = [*_web_tool_events(memo_replay=True), ("answer", "Reuters: …")]
    frames = _parse_sse(_post(client, message="Can you verify the DOJ case?").text)
    assert len([1 for e, _ in frames if e == "sources"]) == 2, "the base frame + ONE web re-send"
    assert [e for e, _ in frames].count("tool_step") == 2
    assert frames[-1][1]["message"]["content"].count(_CAVEAT_LEAD) == 1


def test_web_pills_are_deduped_by_host_and_publisher_and_unsafe_ones_dropped(harness, monkeypatch):
    """The turn hands over ≤5 pills (`source_pills()` caps them); the merge still folds a
    `www.` twin and a second host the outlet map names alike (a shipped build keys a pill on
    `label|detail`), and drops an unsafe URL. The cap itself: test_chat_web_sources.py."""
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", False)
    site = dict(_WEB_PILL, url="https://site0.example.com/a", detail="site0.example.com")
    pills = [_WEB_PILL,
             dict(_WEB_PILL, url="https://reuters.com/other"),           # www-folded twin
             dict(_WEB_PILL, url="https://uk.reuters.com/x"),            # same publisher name
             dict(_WEB_PILL, url="javascript:alert(1)", detail="Evil"),  # unsafe
             site]
    _web_prep(_turn_with_pills(pills))
    _FakeChatService.events = [*_web_tool_events(), ("answer", "Reuters: …")]
    frames = _parse_sse(_post(client, message="Can you verify the DOJ case?").text)
    live = frames[-1][1]["message"]["sources"]
    assert live == [_BASE_PILL, _WEB_PILL, site]


def test_a_non_web_turn_strips_a_model_written_caveat(harness):
    client, db, quota, _ = harness
    _FakeChatService.events = [("answer", "Margins held up.\n\n"),
                               ("answer", _DATED_CAVEAT)]
    frames = _parse_sse(_post(client).text)
    done = frames[-1][1]["message"]
    assert done["content"] == "Margins held up."
    assert "web_searched" not in done["thinking"]


def test_a_non_web_tool_start_still_sends_no_frame_and_a_web_one_does(harness):
    client, db, quota, _ = harness
    _web_prep(_turn_with_pills([_WEB_PILL]))
    _FakeChatService.events = [("tool_start", {"name": "get_ticker_news"}),
                               ("tool", {"name": "get_ticker_news", "args": {"ticker": "AAPL"},
                                         "result": {"articles": []}}),
                               *_web_tool_events(), ("answer", "Reuters: …")]
    frames = _parse_sse(_post(client, message="Can you verify the DOJ case?").text)
    assert [d for e, d in frames if e == "tool_start"] == [{"name": "web_search"}]
    news_step = [d for e, d in frames if e == "tool_step" and d["name"] == "get_ticker_news"][0]
    assert "skipped" not in news_step, "skipped is a web_search-only key"


def _die_after(*evs):
    async def _boom(*a, **k):
        for e in evs:
            yield e
        raise RuntimeError("stream died")
    return _boom


def test_a_fallback_that_did_not_use_the_web_drops_the_streams_web_pills(harness, monkeypatch):
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", True)
    _web_prep(_turn_with_pills([_WEB_PILL]))
    _FakeChatService.fallback_result = {"content": "From the report: the moat holds. " * 2,
                                        "tokens_used": 30, "web_search_used": False,
                                        "web_sources": [], "report_as_of": "Sep 22, 2026"}
    boom = _die_after(*_web_tool_events(), ("answer", "Reuters: partial…"))
    orig = _FakeGemini.stream_agentic
    _FakeGemini.stream_agentic = lambda self, prompt, **kw: boom()
    try:
        frames = _parse_sse(_post(client, message="Can you verify the DOJ case?").text)
    finally:
        _FakeGemini.stream_agentic = orig
    done = frames[-1][1]["message"]
    assert _CAVEAT_LEAD not in done["content"]
    assert done["sources"] == [_BASE_PILL]
    assert _assistant_row(db)["rich_content"]["sources"] == [_BASE_PILL]
    assert "web_searched" not in done["thinking"]


def test_a_fallback_that_used_the_web_carries_its_own_pills_caveat_and_date(harness, monkeypatch):
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", False)
    _web_prep(_turn_with_pills([_WEB_PILL]))
    _FakeChatService.fallback_result = {"content": "AP News, Oct 1, 2026: Apple responded.",
                                        "tokens_used": 30, "web_search_used": True,
                                        "web_sources": [dict(_WEB_PILL_2)],
                                        "report_as_of": "Sep 23, 2026"}
    boom = _die_after(("answer", "partial…"))
    orig = _FakeGemini.stream_agentic
    _FakeGemini.stream_agentic = lambda self, prompt, **kw: boom()
    try:
        frames = _parse_sse(_post(client, message="Can you verify the DOJ case?").text)
    finally:
        _FakeGemini.stream_agentic = orig
    names = [e for e, _ in frames]
    assert "reset" in names and names.index("reset") < len(names) - 1 - names[::-1].index("sources")
    assert [d["sources"] for e, d in frames if e == "sources"][-1] == [_BASE_PILL, _WEB_PILL_2]
    done = frames[-1][1]["message"]
    assert done["content"].endswith(_CAVEAT_LEAD + " Your report reflects data as of Sep 23, 2026.")
    assert done["sources"] == [_BASE_PILL, _WEB_PILL_2]
    assert done["thinking"]["web_searched"] is True
    assert _assistant_row(db)["rich_content"]["sources"] == [_BASE_PILL]


def test_a_fallback_after_a_prep_failure_adopts_its_own_base_pills(harness, monkeypatch):
    """Review 2026-10-02 #13: prep raised, so the stream had no pills at all — the fallback
    re-resolved, and the pills it earned are the ones the answer was grounded on."""
    client, db, quota, _ = harness

    async def _prep_boom(self, **kw):
        raise RuntimeError("prep exploded")
    monkeypatch.setattr(_FakeChatService, "prepare_stream_generation", _prep_boom)
    _FakeChatService.fallback_result = {"content": "Plain answer. " * 3, "tokens_used": 30,
                                        "sources": [dict(_BASE_PILL)]}
    frames = _parse_sse(_post(client).text)
    done = frames[-1][1]["message"]
    assert done["sources"] == [_BASE_PILL]
    assert _assistant_row(db)["rich_content"]["thinking"]["source_count"] == 1


def test_the_send_door_appends_the_caveat_and_shows_but_does_not_store_the_pills(harness, monkeypatch):
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", False)
    _FakeChatService.fallback_result = {
        "content": f"Reuters, Sep 30, 2026: the case advanced.\n\n{_CAVEAT_LEAD}",  # model's copy
        "tokens_used": 30, "sources": [dict(_BASE_PILL)],
        "web_search_used": True, "web_sources": [dict(_WEB_PILL)],
        "report_as_of": "Sep 22, 2026",
    }
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages",
                    json={"message": "Can you verify the DOJ case?"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["content"] == "Reuters, Sep 30, 2026: the case advanced.\n\n" + _DATED_CAVEAT
    assert body["content"].count(_CAVEAT_LEAD) == 1
    assert body["sources"] == [_BASE_PILL, _WEB_PILL]
    row = _assistant_row(db)
    assert row["content"] == body["content"]
    assert row["rich_content"]["sources"] == [_BASE_PILL]
    assert row["rich_content"]["thinking"] == {**row["rich_content"]["thinking"],
                                               "source_count": 1, "web_searched": True}


def test_the_send_door_without_web_results_is_unchanged(harness, monkeypatch):
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", False)
    _FakeChatService.fallback_result = {
        "content": "Margins held up.", "tokens_used": 30, "sources": [dict(_BASE_PILL)],
        "web_search_used": False, "web_sources": [dict(_WEB_PILL)],   # pills without use: ignored
    }
    body = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"}).json()
    assert body["content"] == "Margins held up." and body["sources"] == [_BASE_PILL]
    assert "web_searched" not in _assistant_row(db)["rich_content"]["thinking"]


def test_a_stored_unsafe_web_pill_is_dropped_on_read_everywhere():
    row = {"id": "m1", "session_id": _SESSION, "role": "assistant", "content": "x",
           "created_at": "2026-10-02T00:00:00Z",
           "rich_content": {"sources": [_BASE_PILL, _WEB_PILL,
                                        dict(_WEB_PILL, url="javascript:alert(1)"),
                                        dict(_WEB_PILL, url="http://reuters.com/plain"),
                                        dict(_WEB_PILL, url="https://user@reuters.com/x")],
                            "thinking": {"source_count": 2}}}
    msg = chat_mod._row_to_message(row)
    assert msg.sources == [_BASE_PILL, _WEB_PILL]
    assert msg.rich_content["sources"] == [_BASE_PILL, _WEB_PILL], "the raw echo too"
    # A row with nothing to drop is passed through untouched (same object).
    clean = {**row, "rich_content": {"sources": [_BASE_PILL, _WEB_PILL]}}
    assert chat_mod._row_to_message(clean).rich_content is clean["rich_content"]


def test_a_replayed_web_search_call_sends_no_second_tool_start(harness, monkeypatch):
    """The turn runs ONE search; a later call with other words replays it (its handler still
    runs, so `stream_agentic` announces it again) — the client sees one "Searching the web…"."""
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", False)
    _web_prep(_turn_with_pills([_WEB_PILL]))
    replay = dict(_delivered_web_result(), repeat_note="Only one web search runs per question.")
    _FakeChatService.events = [
        *_web_tool_events(),
        ("tool_start", {"name": "web_search"}),
        ("tool", {"name": "web_search", "args": {"query": "Apple antitrust"}, "result": replay}),
        ("answer", "Reuters: …"),
    ]
    frames = _parse_sse(_post(client, message="Can you verify the DOJ case?").text)
    assert [e for e, _ in frames].count("tool_start") == 1
    steps = [d for e, d in frames if e == "tool_step"]
    assert len(steps) == 2 and not any(d.get("skipped") for d in steps)
    assert frames[-1][1]["message"]["content"].count(_CAVEAT_LEAD) == 1



# ── a cut answer BUILT ON web results stays charged (owner decision 2026-10-03) ──
#
# A web turn always searches (round 1 is forced) and spends a unit of the ONE global daily cap;
# its cut answer is never auto-continued. Refunding it made "search the web and write 3,000
# words" a free search one account could repeat until the day's cap was gone for everyone.

_DELIVERED_WEB = {"web_search": True, "status": "ok", "result_count": 1, "results": [
    {"n": 1, "publisher": "Reuters", "title": "Apple DOJ case advances", "published": "2026-09-30",
     "snippet": "The case moved forward."}], "note": "Third-party web pages."}


def test_a_cut_answer_built_on_web_results_stays_charged_on_the_stream_door(harness):
    client, db, quota, _ = harness
    _FakeChatService.events = [
        ("tool", {"name": "web_search", "args": {"query": "Apple DOJ"}, "result": dict(_DELIVERED_WEB)}),
        ("answer", "Reuters reported on Sep 30, 2026 that the case advanced, and **"),
        ("finish", "MAX_TOKENS"),
    ]
    r = _post(client, message="Search the web for the DOJ case and write 3,000 words")
    assert r.status_code == 200, r.text
    assert quota.settled == [] and quota.refunds == [], "charged: the paid search was delivered"
    assert quota.delivered == 1
    assert _FakeGemini.continue_calls == [], "a web answer is never auto-continued"
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done["truncated"] is True and done["suggestions"] == [chat_mod._CONTINUE_CHIP]


@pytest.mark.parametrize("result,label", [
    ({"web_search": True, "status": "daily_limit", "result_count": 0, "results": [], "note": "limit"},
     "chat_degraded_truncated"),
    # Every tool failed upstream: `no_tools` outranks `truncated` for the ledger label.
    ({"web_search": True, "status": "unavailable", "error": "web search unavailable", "upstream": True},
     "chat_degraded_no_tools"),
], ids=["capped", "outage"])
def test_a_cut_answer_without_delivered_web_results_is_still_refunded(harness, result, label):
    """The twin: no web results reached the model, so the cut is continued (here: the harness's
    empty continuation) and, still cut, settles no-cost exactly as before."""
    client, db, quota, _ = harness
    _FakeChatService.events = [
        ("tool", {"name": "web_search", "args": {"query": "Apple DOJ"}, "result": result}),
        ("answer", "From the report: margins held, and **"),
        ("finish", "MAX_TOKENS"),
    ]
    r = _post(client, message="Search the web for the DOJ case")
    assert r.status_code == 200, r.text
    assert quota.settled == [label]


@pytest.mark.parametrize("web_used,settled", [
    (True, []),
    (False, ["chat_degraded_truncated"]),
])
def test_the_send_door_charges_a_cut_web_answer_and_refunds_any_other_cut(harness, monkeypatch,
                                                                          web_used, settled):
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", False)
    _FakeChatService.fallback_result = {
        "content": "Reuters, Sep 30, 2026: the case advanced, and", "tokens_used": 30,
        "sources": [dict(_BASE_PILL)], "degraded": "truncated", "truncated": True,
        "finish_reason": "MAX_TOKENS", "web_search_used": web_used,
        "web_sources": [dict(_WEB_PILL)] if web_used else [], "report_as_of": "Sep 22, 2026",
    }
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages",
                    json={"message": "Search the web for the DOJ case and write 3,000 words"})
    assert r.status_code == 200, r.text
    assert quota.settled == settled and quota.refunds == []


@pytest.mark.parametrize("reason,web_used,spent,no_cost", [
    (None, True, True, False), (None, False, False, False), ("", True, False, False),
    ("truncated", True, False, False),          # results delivered → charged
    ("truncated", False, True, False),          # a unit spent, nothing usable → charged
    ("truncated", True, True, False),
    ("truncated", False, False, True),          # no search cost at all → refunded as before
    ("no_tools", True, True, True), ("no_tools", False, False, True),
    ("unmerged", True, False, True), ("partial_specialists", False, True, True),
])
def test_the_one_settlement_rule(reason, web_used, spent, no_cost):
    assert chat_mod._settles_no_cost(reason, web_used, spent) is no_cost
    if not spent:
        assert chat_mod._settles_no_cost(reason, web_used) is no_cost, "spent defaults to False"


def test_a_cut_answer_after_an_empty_search_that_spent_a_unit_stays_charged(harness):
    """Review 2026-10-03 MED: `no_results` keeps its unit (the search ran) but delivers nothing,
    so the cut was refunded — a free, repeatable spend of the one global cap."""
    client, db, quota, _ = harness
    turn = _web_turn()
    turn._unit_spent = True                       # what `_search_once` records for no_results
    _FakeChatService.prep_overrides = {"web_turn": turn, "web_search_granted": True,
                                       "system_instruction_no_tools": "SYS-NO-TOOLS"}
    _FakeChatService.events = [
        ("tool", {"name": "web_search", "args": {"query": "xqzv"},
                  "result": {"web_search": True, "status": "no_results", "result_count": 0,
                             "results": []}}),
        ("answer", "Nothing usable came back from the web; from the report, margins held and **"),
        ("finish", "MAX_TOKENS"),
    ]
    r = _post(client, message="Search the web for xqzv and write 6,000 words")
    assert r.status_code == 200, r.text
    assert quota.settled == [] and quota.refunds == []
    done = _parse_sse(r.text)[-1][1]["message"]
    assert done["truncated"] is True


def test_the_send_door_charges_a_cut_answer_whose_search_spent_a_unit(harness, monkeypatch):
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", False)
    _FakeChatService.fallback_result = {
        "content": "Nothing usable came back from the web, and", "tokens_used": 30,
        "sources": [dict(_BASE_PILL)], "degraded": "truncated", "truncated": True,
        "finish_reason": "MAX_TOKENS", "web_search_used": False, "web_search_spent": True,
        "web_sources": [],
    }
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages",
                    json={"message": "Search the web for xqzv and write 6,000 words"})
    assert r.status_code == 200, r.text
    assert quota.settled == [] and quota.refunds == []


def test_a_fallback_after_prep_raised_carries_its_own_spent_unit(harness, monkeypatch):
    """No `web_turn` on the stream side (prep raised): the fallback's own verdict decides."""
    client, db, quota, _ = harness

    async def _prep_boom(self, **kw):
        raise RuntimeError("prep exploded")
    monkeypatch.setattr(_FakeChatService, "prepare_stream_generation", _prep_boom)
    _FakeChatService.fallback_result = {
        "content": "Nothing usable came back from the web, and", "tokens_used": 30,
        "degraded": "truncated", "truncated": True, "finish_reason": "MAX_TOKENS",
        "web_search_used": False, "web_search_spent": True, "web_sources": [],
    }
    r = _post(client, message="Search the web for xqzv and write 6,000 words")
    assert r.status_code == 200, r.text
    assert quota.settled == [] and quota.refunds == []


# ── the log-only numeric grounding audit (`CHAT_GROUNDING`, 2026-10-08) ───────────────────
#
# One INFO line per turn, counts only, on both doors; the audit runs on the ENFORCED answer
# and can never change it. The source-scan half (placement, mutation-tested) is
# `tests/test_chat_grounding_hook.py`.

import logging as _logging  # noqa: E402

import app.services.chat_numeric_grounding as _grounding  # noqa: E402

_GROUNDING_TOOL_EVENTS = [
    ("tool", {"name": "get_stock_chart_data", "args": {"ticker": "AAPL"},
              "result": {"widget_type": "none", "current_price": 231.5}}),
    ("answer", "Apple trades at $231.50, and its Zebracorn margin is 41.9%."),
]


def _grounding_lines(caplog):
    return [r.getMessage() for r in caplog.records
            if r.getMessage().startswith("CHAT_GROUNDING door=")]


def test_a_streamed_turn_logs_one_counts_only_grounding_line(harness, caplog):
    client, db, quota, _ = harness
    _FakeChatService.events = list(_GROUNDING_TOOL_EVENTS)
    with caplog.at_level(_logging.INFO, logger=_grounding.__name__):
        r = _post(client)
    assert r.status_code == 200, r.text
    lines = _grounding_lines(caplog)
    assert len(lines) == 1, lines
    line = lines[0]
    # $231.50 is in the tool result; 41.9% is in nothing (and sits in a "margin" sentence).
    for token in ("door=stream", f"session={_SESSION}", "fallback=False", "numbers=2",
                  "grounded=1", "ungrounded=1", "shadow_enforce=1", "skipped=-"):
        assert token in line, (token, line)
    assert "Zebracorn" not in line and "231" not in line


def test_the_answer_is_byte_identical_when_the_audit_raises(harness, monkeypatch, caplog):
    client, db, quota, _ = harness
    _FakeChatService.events = list(_GROUNDING_TOOL_EVENTS)
    baseline = _parse_sse(_post(client).text)[-1][1]["message"]["content"]

    def _boom(*a, **k):
        raise RuntimeError("audit exploded")
    monkeypatch.setattr(_grounding, "audit_answer", _boom)
    _FakeChatService.events = list(_GROUNDING_TOOL_EVENTS)
    with caplog.at_level(_logging.INFO, logger=_grounding.__name__):
        r = _post(client)
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    assert frames[-1][0] == "done"
    assert frames[-1][1]["message"]["content"] == baseline
    assert "skipped=error" in _grounding_lines(caplog)[0]


def test_a_hook_that_raises_never_touches_the_turn(harness, monkeypatch, caplog):
    client, db, quota, _ = harness
    _FakeChatService.events = list(_GROUNDING_TOOL_EVENTS)
    baseline = _parse_sse(_post(client).text)[-1][1]["message"]["content"]

    def _boom(*a, **k):
        raise RuntimeError("hook exploded")
    monkeypatch.setattr(chat_mod, "start_grounding_audit", _boom)
    _FakeChatService.events = list(_GROUNDING_TOOL_EVENTS)
    r = _post(client)
    frames = _parse_sse(r.text)
    assert frames[-1][0] == "done" and frames[-1][1]["message"]["content"] == baseline
    assert quota.delivered == 2 and quota.refunds == []


def test_a_fallback_answer_logs_the_fallbacks_own_audit(harness, monkeypatch, caplog):
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {
        "content": "Full healthy answer. " * 3, "tokens_used": 80,
        "grounding_audit": {"numbers": 3, "grounded": 2, "ungrounded": 1, "asset": "STOCK"},
    }

    async def _boom(*a, **k):
        raise RuntimeError("stream died before any token")
        yield  # pragma: no cover
    monkeypatch.setattr(_FakeGemini, "stream_agentic", lambda self, prompt, **kw: _boom())
    with caplog.at_level(_logging.INFO, logger=_grounding.__name__):
        r = _post(client)
    assert r.status_code == 200, r.text
    line = _grounding_lines(caplog)[0]
    for token in ("fallback=True", "numbers=3", "grounded=2", "ungrounded=1", "asset=STOCK"):
        assert token in line, (token, line)


def test_a_fallback_without_an_audit_logs_a_skip_not_the_streams_evidence(harness, monkeypatch,
                                                                          caplog):
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {"content": "Full healthy answer 77.7%. " * 3,
                                        "tokens_used": 80}

    async def _boom(*a, **k):
        raise RuntimeError("stream died")
        yield  # pragma: no cover
    monkeypatch.setattr(_FakeGemini, "stream_agentic", lambda self, prompt, **kw: _boom())
    with caplog.at_level(_logging.INFO, logger=_grounding.__name__):
        _post(client)
    line = _grounding_lines(caplog)[0]
    assert "fallback=True" in line and "skipped=no_audit" in line and "numbers=0" in line


def test_a_cached_deep_dive_replay_is_a_skip(harness, caplog):
    client, db, quota, _ = harness
    db.session_row.update({"stock_id": "SPY", "context_type": "ETF", "reference_id": "SPY"})
    _FakeChatService.prep_overrides = {"asset_type": "ETF", "is_deep_dive": True,
                                       "deep_dive_cached": "CACHED BRIEF 41.9% " * 30}
    with caplog.at_level(_logging.INFO, logger=_grounding.__name__):
        _post(client, "Give me a deep dive on SPY", context="SPY $500 +1%")
    line = _grounding_lines(caplog)[0]
    assert "skipped=cached" in line and "numbers=0" in line


def test_a_turn_whose_web_results_reached_the_model_is_never_audited(harness, caplog):
    client, db, quota, _ = harness
    _FakeChatService.prep_overrides = {"web_turn": _web_turn(), "web_search_granted": True,
                                       "asset_type": "STOCK"}
    _FakeChatService.events = [
        ("tool", {"name": "web_search", "args": {"query": "Apple DOJ"},
                  "result": dict(_DELIVERED_WEB)}),
        ("answer", "Reuters, Sep 30, 2026: the case moved to trial with a $9.9B claim."),
    ]
    with caplog.at_level(_logging.INFO, logger=_grounding.__name__):
        r = _post(client, message="Search the web for the Apple DOJ case")
    assert r.status_code == 200, r.text
    line = _grounding_lines(caplog)[0]
    assert "skipped=web_turn" in line and "numbers=0" in line


def test_the_prep_seed_is_the_evidence(harness, caplog):
    client, db, quota, _ = harness
    _FakeChatService.prep_overrides = {"grounding_seed": {"caydex": ["Net margin 41.9%."]}}
    _FakeChatService.events = [("answer", "Its net margin is 41.9%.")]
    with caplog.at_level(_logging.INFO, logger=_grounding.__name__):
        _post(client)
    line = _grounding_lines(caplog)[0]
    assert "grounded=1" in line and "ungrounded=0" in line


def test_the_stream_evidence_is_the_models_truncated_view(harness, caplog):
    """The `tool` frame carries the FULL handler result; the model was handed
    `truncate_tool_result(...)` of it. A close only in the pruned tail must not ground."""
    from app.integrations.gemini import truncate_tool_result
    client, db, quota, _ = harness
    result = {"widget_type": "none", "points": [{"date": "2026-01-02",
                                                 "close": round(100 + i * 0.37, 2)}
                                                for i in range(600)]}
    head, tail = result["points"][0]["close"], result["points"][-1]["close"]
    assert tail not in {p["close"] for p in truncate_tool_result(result)["points"]}
    _FakeChatService.events = [
        ("tool", {"name": "get_stock_chart_data", "args": {"ticker": "AAPL"}, "result": result}),
        ("answer", f"It closed at ${head:.2f} and later at ${tail:.2f}."),
    ]
    with caplog.at_level(_logging.INFO, logger=_grounding.__name__):
        r = _post(client)
    assert r.status_code == 200, r.text
    line = _grounding_lines(caplog)[0]
    assert "grounded=1" in line and "ungrounded=1" in line, line


def test_a_slow_audit_still_logs_its_line_and_the_turn_ends_on_done(harness, monkeypatch, caplog):
    """A slow audit still logs its line, and the turn's `done` frame (what iOS finalises on) is
    sent whatever the audit is doing."""
    import threading
    client, db, quota, _ = harness
    gate = threading.Event()
    real = _grounding.audit_answer

    def _slow(answer, evidence, **k):
        gate.wait(0.3)
        return real(answer, evidence, **k)

    monkeypatch.setattr(_grounding, "audit_answer", _slow)
    _FakeChatService.events = list(_GROUNDING_TOOL_EVENTS)
    with caplog.at_level(_logging.INFO, logger=_grounding.__name__):
        r = _post(client)
    gate.set()
    frames = _parse_sse(r.text)
    assert frames[-1][0] == "done", [f[0] for f in frames]
    assert len(_grounding_lines(caplog)) == 1


def test_the_send_door_logs_generate_responses_audit(harness, caplog):
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {
        "content": "Plain answer. " * 3, "tokens_used": 30,
        "grounding_audit": {"numbers": 5, "grounded": 4, "exempt": 1, "asset": "ETF"},
    }
    with caplog.at_level(_logging.INFO, logger=_grounding.__name__):
        r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code == 200, r.text
    lines = _grounding_lines(caplog)
    assert len(lines) == 1, lines
    for token in ("door=send", "numbers=5", "grounded=4", "exempt=1", "asset=ETF"):
        assert token in lines[0], (token, lines[0])


def test_the_send_door_answer_is_unchanged_when_the_log_raises(harness, monkeypatch):
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {"content": "Plain answer. " * 3, "tokens_used": 30}
    base = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages",
                       json={"message": "hi"}).json()["content"]

    def _boom(*a, **k):
        raise RuntimeError("log exploded")
    monkeypatch.setattr(chat_mod, "log_grounding_audit", _boom)
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code == 200 and r.json()["content"] == base


# ── the 2026-10-08 web tiers through the stream door ──────────────────────────
#
# An ASKED web turn (an explicit tier) is answered in single mode with round 1 forced as prep says;
# an AUTOMATIC web turn keeps a synthesis route and DROPS its search (no tool, no handler, prep's
# no-web instructions — the merge cannot keep attributions), and in single mode it is declared
# unforced with its tier's description. Its delivered results carry the automatic caveat, on the
# stream and on the send door.

_AUTO_CAVEAT_LEAD = "Cay AI searched the web because Caydex's data did not cover this."


def _auto_turn():
    from app.services.chat_web_search_service import WebSearchTurn
    return WebSearchTurn(user_id=_USER["id"], tier="auto")


def test_an_automatic_web_turn_routed_to_a_synthesis_drops_its_search(harness, monkeypatch):
    client, db, quota, _ = harness
    _synthesize_router(monkeypatch)
    called = []
    monkeypatch.setattr(_FakeChatService, "stream_synthesis",
                        lambda self, prep, msg, route, tools, handlers, signals=None:
                        (called.append((prep, route, tools, handlers))
                         or _events(("answer", "merged answer."))()))
    _FakeChatService.prep_overrides = {
        "web_turn": _auto_turn(), "web_search_granted": True, "asset_type": "STOCK",
        "web_force_first": None, "web_search_mode": "auto",
        "system_instruction": "SYS WITH WEB", "system_instruction_no_tools": "SYS NO TOOLS",
        "system_instruction_no_web": "SYS NO WEB", "system_instruction_no_tools_no_web": "SYS NT NW",
    }
    r = _post(client, message="Any lawsuits against Apple?")
    assert r.status_code == 200, r.text
    routing = [d for e, d in _parse_sse(r.text) if e == "routing"]
    assert routing and routing[0]["mode"] == "synthesize", "the lenses the router chose still run"
    prep, route, tools, handlers = called[0]
    assert "web_search" not in handlers
    assert "web_search" not in {fd.name for t in tools for fd in (t.function_declarations or [])}
    assert prep["system_instruction"] == "SYS NO WEB" and prep["system_instruction_no_tools"] == "SYS NT NW"
    assert prep["web_turn"] is None
    svc = _FakeChatService.instances[-1]
    assert svc.gemini.stream_calls == [], "a synthesis, not a single agentic stream"


def test_an_automatic_web_turn_routed_to_a_synthesis_keeps_one_search_on_the_lead_lens(
        harness, monkeypatch, caplog):
    """Answer first (2026-12-10, "Any gap, keep caps"): when prep built the merge's web
    instruction (switch on, not a deep dive), the synthesis keeps the turn and its web tool —
    `stream_synthesis` gives it to the LEAD lens alone — instead of dropping the search."""
    client, db, quota, _ = harness
    _synthesize_router(monkeypatch)
    called = []
    monkeypatch.setattr(_FakeChatService, "stream_synthesis",
                        lambda self, prep, msg, route, tools, handlers, signals=None:
                        (called.append((prep, route, tools, handlers))
                         or _events(("answer", "merged answer."))()))
    turn = _auto_turn()
    _FakeChatService.prep_overrides = {
        "web_turn": turn, "web_search_granted": True, "asset_type": "STOCK",
        "web_force_first": None, "web_search_mode": "auto",
        "system_instruction": "SYS WITH WEB", "system_instruction_no_tools": "SYS NO TOOLS",
        "system_instruction_no_web": "SYS NO WEB", "system_instruction_no_tools_no_web": "SYS NT NW",
        "system_instruction_merge_web": "SYS MERGE WEB",
    }
    with caplog.at_level(_logging.INFO, logger="app.api.v1.endpoints.chat"):
        r = _post(client, message="How likely is Apple to lose the DOJ case?")
    assert r.status_code == 200, r.text
    routing = [d for e, d in _parse_sse(r.text) if e == "routing"]
    assert routing and routing[0]["mode"] == "synthesize"
    prep, route, tools, handlers = called[0]
    assert prep["web_turn"] is turn and prep["web_lead_lens"] == "valuation"
    assert prep["system_instruction"] == "SYS WITH WEB"
    assert "web_search" in handlers
    assert "web_search" in {fd.name for t in tools for fd in (t.function_declarations or [])}
    msgs = [rec.getMessage() for rec in caplog.records]
    assert any(m.startswith("AUTO_WEB_LEAD_LENS lens=valuation") for m in msgs), msgs
    assert not any("AUTO_WEB_DROPPED" in m for m in msgs)


# ── Final review 2026-12-10: a lead-lens web result that delivered nothing is NEUTRAL ────────
_FIN_DOWN = {"error": "timed_out", "tool": "check_company_financials", "upstream": True}
_LEAD_PREP = {
    "web_search_granted": True, "asset_type": "STOCK", "web_force_first": None,
    "web_search_mode": "auto", "system_instruction": "SYS WITH WEB",
    "system_instruction_no_tools": "SYS NO TOOLS", "system_instruction_no_web": "SYS NO WEB",
    "system_instruction_no_tools_no_web": "SYS NT NW", "system_instruction_merge_web": "SYS MW",
}
_EMPTY_WEB_RESULTS = {
    "daily_limit": {"web_search": True, "status": "daily_limit", "result_count": 0, "results": [],
                    "note": "n"},
    "disabled": {"web_search": True, "status": "disabled", "result_count": 0, "results": [],
                 "note": "n"},
    "refused": {"web_search": True, "status": "refused", "query": "AAPL price", "result_count": 0,
                "results": [], "note": "n"},
    "no_results": {"web_search": True, "status": "no_results", "result_count": 0, "results": [],
                   "note": "n"},
    "invalid_query": {"error": "invalid or missing web query", "note": "n"},
    "deferred": {"web_search": True, "status": "deferred", "result_count": 0, "results": [],
                 "note": "n", "deferred": True},
}


def _outage_events(web_result):
    """A lead-lens synthesis during an FMP outage: both lenses' financials fail upstream, and the
    lead's one search comes back with `web_result`."""
    return [
        ("tool_start", {"name": "web_search"}),
        ("tool_start", {"name": "check_company_financials"}),
        ("tool", {"name": "check_company_financials", "args": {"ticker": "AAPL"},
                  "result": dict(_FIN_DOWN)}),
        ("tool", {"name": "web_search", "args": {"query": "Apple DOJ case"},
                  "result": dict(web_result)}),
        ("tool", {"name": "check_company_financials", "args": {"ticker": "AAPL"},
                  "result": dict(_FIN_DOWN)}),
        ("answer", "Merged answer from what the lenses had."),
    ]


@pytest.mark.parametrize("kind", sorted(_EMPTY_WEB_RESULTS))
def test_a_lead_lens_search_that_delivered_nothing_never_turns_an_outage_into_a_charge(
        harness, monkeypatch, kind):
    """Before 2026-12-10 a synthesis carried no search, so a turn whose every Caydex tool failed
    upstream settled `no_tools` (refunded). The lead lens's search must not change that when it
    ran or delivered nothing: counted as a successful call, it made the outage turn look partly
    served and charged it. The same neutrality the send door gives a deferred search."""
    client, db, quota, _ = harness
    _synthesize_router(monkeypatch)
    _FakeChatService.prep_overrides = {**_LEAD_PREP, "web_turn": _auto_turn()}
    _FakeChatService.events = _outage_events(_EMPTY_WEB_RESULTS[kind])
    r = _post(client, message="How likely is Apple to lose the DOJ case?")
    assert r.status_code == 200, r.text
    assert [d for e, d in _parse_sse(r.text) if e == "routing"][0]["mode"] == "synthesize"
    assert quota.settled == ["chat_degraded_no_tools"], (kind, quota.settled)


def test_a_lead_lens_search_that_delivered_keeps_the_turn_charged(harness, monkeypatch):
    """Anti-vacuity: web results DID reach the answer — the turn is served, and charged."""
    client, db, quota, _ = harness
    _synthesize_router(monkeypatch)
    _FakeChatService.prep_overrides = {**_LEAD_PREP, "web_turn": _auto_turn()}
    delivered = {"web_search": True, "status": "ok", "result_count": 1,
                 "results": [{"title": "Apple faces DOJ case"}], "note": "n"}
    _FakeChatService.events = _outage_events(delivered)
    r = _post(client, message="How likely is Apple to lose the DOJ case?")
    assert r.status_code == 200, r.text
    assert quota.settled == [] and quota.delivered == 1, quota.settled


def test_an_upstream_web_failure_on_the_lead_lens_still_counts_toward_the_refund(
        harness, monkeypatch):
    client, db, quota, _ = harness
    _synthesize_router(monkeypatch)
    _FakeChatService.prep_overrides = {**_LEAD_PREP, "web_turn": _auto_turn()}
    _FakeChatService.events = _outage_events(
        {"web_search": True, "status": "unavailable", "result_count": 0, "results": [],
         "note": "n", "error": "web search unavailable", "upstream": True})
    r = _post(client, message="How likely is Apple to lose the DOJ case?")
    assert r.status_code == 200, r.text
    assert quota.settled == ["chat_degraded_no_tools"], quota.settled


def test_single_mode_keeps_its_pre_answer_first_accounting(harness, monkeypatch):
    """The wider neutrality is the LEAD-LENS synthesis's only (it had no search before
    2026-12-10); a single-mode web turn keeps HEAD's rule — only a deferred search is neutral."""
    client, db, quota, _ = harness
    _FakeChatService.prep_overrides = {**_LEAD_PREP, "web_turn": _auto_turn()}
    _FakeChatService.events = [
        ("tool", {"name": "check_company_financials", "args": {"ticker": "AAPL"},
                  "result": dict(_FIN_DOWN)}),
        ("tool", {"name": "web_search", "args": {"query": "Apple DOJ case"},
                  "result": dict(_EMPTY_WEB_RESULTS["daily_limit"])}),
        ("answer", "Apple is doing fine."),
    ]
    r = _post(client, message="Any lawsuits against Apple?")
    assert r.status_code == 200, r.text
    assert [d for e, d in _parse_sse(r.text) if e == "routing"][0]["mode"] == "single"
    assert quota.settled == [], quota.settled


def test_an_automatic_web_turn_in_single_mode_is_declared_unforced(harness, monkeypatch):
    client, db, quota, _ = harness
    from app.services.agents import chat_tools
    _FakeChatService.prep_overrides = {
        "web_turn": _auto_turn(), "web_search_granted": True, "asset_type": "STOCK",
        "web_force_first": None, "web_search_mode": "auto",
    }
    r = _post(client, message="Any lawsuits against Apple?")
    assert r.status_code == 200, r.text
    (call,) = _FakeChatService.instances[-1].gemini.stream_calls
    decls = {fd.name: fd.description for t in call["tools"] for fd in (t.function_declarations or [])}
    assert decls["web_search"] == chat_tools.WEB_SEARCH_TIER_DESCRIPTIONS["auto"]
    assert call["force_first_tool"] is None and "web_search" in call["tool_handlers"]


@pytest.mark.parametrize("force", ["web_search", ("get_ticker_news", "explain_price_move")])
def test_an_asked_web_turn_forces_what_prep_decided(harness, monkeypatch, force):
    client, db, quota, _ = harness
    _synthesize_router(monkeypatch)
    _FakeChatService.prep_overrides = {"web_turn": _web_turn(), "web_search_granted": True,
                                       "asset_type": "STOCK", "web_force_first": force}
    r = _post(client, message="What's the latest news on Apple?")
    assert r.status_code == 200, r.text
    (call,) = _FakeChatService.instances[-1].gemini.stream_calls
    assert call["force_first_tool"] == force
    assert [d for e, d in _parse_sse(r.text) if e == "routing"][0]["mode"] == "single"


def test_a_delivered_automatic_search_carries_the_automatic_caveat(harness, monkeypatch):
    client, db, quota, _ = harness
    turn = _turn_with_pills([_WEB_PILL])
    turn.tier = "auto"
    _web_prep(turn, report_as_of=None, web_force_first=None)
    _FakeChatService.events = [*_web_tool_events(), ("answer", "Reuters, Sep 30, 2026: a suit was filed.")]
    frames = _parse_sse(_post(client, message="Any lawsuits against Apple?").text)
    done = frames[-1][1]["message"]
    assert done["content"].endswith("\n\n" + _AUTO_CAVEAT_LEAD + " " + _CAVEAT_LEAD)
    assert done["content"].count(_AUTO_CAVEAT_LEAD) == 1


def test_an_asked_search_never_carries_the_automatic_sentence(harness, monkeypatch):
    client, db, quota, _ = harness
    _web_prep(_turn_with_pills([_WEB_PILL]))
    _FakeChatService.events = [*_web_tool_events(), ("answer", "Reuters: the case advanced.")]
    frames = _parse_sse(_post(client, message="Can you verify the DOJ case?").text)
    assert _AUTO_CAVEAT_LEAD not in frames[-1][1]["message"]["content"]


def test_the_send_door_appends_the_automatic_caveat_from_the_result_flag(harness, monkeypatch):
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {
        "content": f"Reuters, Sep 30, 2026: a suit was filed.\n\n{_AUTO_CAVEAT_LEAD}",  # model's copy
        "tokens_used": 30, "web_search_used": True, "web_search_automatic": True,
        "web_sources": [dict(_WEB_PILL)],
    }
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages",
                    json={"message": "Any lawsuits against Apple?"})
    assert r.status_code == 200, r.text
    content = r.json()["content"]
    assert content == "Reuters, Sep 30, 2026: a suit was filed.\n\n" + _AUTO_CAVEAT_LEAD + " " + _CAVEAT_LEAD
    assert content.count(_AUTO_CAVEAT_LEAD) == 1


def _code_only(src: str) -> str:
    import io as _io
    import tokenize as _tok
    lines = src.splitlines(keepends=True)
    for tok in _tok.generate_tokens(_io.StringIO(src).readline):
        if tok.type == _tok.COMMENT:
            (row, col) = tok.start
            lines[row - 1] = lines[row - 1][:col] + lines[row - 1][col + len(tok.string):]
    return "".join(lines)


def test_both_doors_pass_the_automatic_flag_to_the_caveat_and_the_caller_to_the_chips():
    """Source scan (comments stripped by `tokenize`, bounded to each call's parentheses)."""
    import re as _re
    from pathlib import Path as _Path
    src = _code_only((_Path(__file__).resolve().parents[1] / "app/api/v1/endpoints/chat.py").read_text())

    def calls(callee):
        out = []
        for m in _re.finditer(_re.escape(callee) + r"\(", src):
            depth, i = 1, m.end()
            while depth:
                depth += {"(": 1, ")": -1}.get(src[i], 0)
                i += 1
            out.append(src[m.end(): i - 1])
        return out

    notes = calls("finalize_answer_notes")
    assert len(notes) == 2
    assert 'web_auto=ai_result.get("web_search_automatic") is True' in notes[0]
    assert "web_auto=web_search_automatic" in notes[1]
    (chips,) = calls("chat_service.generate_followup_suggestions")
    assert _re.search(r'\buser_id=user\["id"\]', chips)
    assert _re.search(r"drop_web_chips = _drops_web_search_chips\(session\.data\) or web_chips_dropped\(",
                      src)


@pytest.mark.parametrize("consent,all_chats,expected", [
    ("3", True, ["What drives the moat?"]),                                   # search one tap away
    (None, True, ["Any recent news on AVGO?", "What drives the moat?"]),      # not for this caller
    ("3", False, ["Any recent news on AVGO?", "What drives the moat?"]),      # switch off
])
def test_history_replay_drops_news_chips_where_every_chat_search_is_open_for_the_caller(
        harness, monkeypatch, consent, all_chats, expected):
    client, db, quota, _ = harness
    import app.services.chat_web_search_service as cws
    monkeypatch.setattr(cws.settings, "CHAT_REPORT_WEB_SEARCH_ENABLED", True)
    monkeypatch.setattr(cws.settings, "BRAVE_SEARCH_API_KEY", "test-key")
    monkeypatch.setattr(cws.settings, "CHAT_WEB_SEARCH_ALL_CHATS_ENABLED", all_chats)

    class _History(_FakeDB):
        def table(self, name):
            q = super().table(name)
            if name == "chat_messages":
                q.order = lambda col, desc=False: q
                q.limit = lambda n: q
                q.execute = lambda: _Result([
                    {"id": "m2", "session_id": _SESSION, "role": "assistant", "content": "The moat…",
                     "created_at": "2026-10-02T00:00:02+00:00", "citations": None, "tokens_used": None,
                     "rich_content": {"suggestions": ["Any recent news on AVGO?", "What drives the moat?",
                                                      "Search the web for the AVGO DOJ case"]}},
                    {"id": "m1", "session_id": _SESSION, "role": "user", "content": "What is the moat?",
                     "created_at": "2026-10-02T00:00:01+00:00", "rich_content": None,
                     "citations": None, "tokens_used": None},
                ])
            return q

    hdb = _History({**db.session_row, "id": _SESSION, "session_type": "NORMAL",
                    "context_type": "STOCK", "created_at": "2026-10-02T00:00:00+00:00",
                    "updated_at": "2026-10-02T00:00:00+00:00", "title": None, "is_saved": False,
                    "message_count": 2})
    app.dependency_overrides[get_supabase] = lambda: hdb
    headers = {"X-AI-Consent-Version": consent} if consent else {}
    r = client.get(f"/api/v1/chat/sessions/{_SESSION}", headers=headers)
    assert r.status_code == 200, r.text
    # The search-the-web chip is a dead end or a paid search everywhere: always dropped.
    assert r.json()["messages"][-1]["suggestions"] == expected


# ── review 2026-10-09: the fallback inherits the stream's web decision; a deferred automatic
#    search restarts its live status; an ASKED search on the automatic tier is not "automatic" ──


def test_an_automatic_turn_dropped_for_a_synthesis_hands_the_drop_to_the_fallback(harness, monkeypatch):
    """The synthesis drop (no search) must survive the stream→non-stream fallback: the fallback is
    handed `web_turn=None` AND the dropped decision, so it neither re-decides (it could grant the
    automatic search again and claim units on a turn logged AUTO_WEB_DROPPED) nor re-logs."""
    from app.services.chat_web_search_service import WebSearchDecision
    client, db, quota, _ = harness
    _synthesize_router(monkeypatch)

    async def _boom(*a, **k):
        raise RuntimeError("synthesis died")
        yield  # pragma: no cover — an async generator

    monkeypatch.setattr(_FakeChatService, "stream_synthesis",
                        lambda self, prep, msg, route, tools, handlers, signals=None: _boom())
    decision = WebSearchDecision(tier="auto", reason="auto", explicit_open=True, context="STOCK")
    _FakeChatService.prep_overrides = {
        "web_turn": _auto_turn(), "web_search_granted": True, "asset_type": "STOCK",
        "web_force_first": None, "web_search_mode": "auto", "web_decision": decision,
        "system_instruction_no_web": "SYS NO WEB", "system_instruction_no_tools_no_web": "SYS NT NW",
    }
    _FakeChatService.fallback_result = {"content": "Fallback answer. " * 3, "tokens_used": 30}
    r = _post(client, message="Any lawsuits against Apple?")
    assert r.status_code == 200, r.text
    svc = _FakeChatService.instances[-1]
    assert svc.fallback_calls == 1
    assert svc.fallback_kwargs["web_turn"] is None
    handed = svc.fallback_kwargs["web_decision"]
    assert isinstance(handed, WebSearchDecision) and not handed.granted
    assert handed.reason == "dropped" and handed.on_request and not handed.shadow


def test_the_fallback_is_handed_the_streams_decision_when_no_tier_opened(harness):
    """Shadow mode / a closed tier: prep's decision (no turn) reaches the fallback, so a fallback
    turn logs its AUTO_WEB_SHADOW line once, not twice."""
    from app.services.chat_web_search_service import WebSearchDecision
    client, db, quota, _ = harness
    decision = WebSearchDecision(reason="no_ask", none_line=True, shadow=True, shadow_topic="other")
    _FakeChatService.prep_overrides = {"web_turn": None, "web_decision": decision}
    _FakeChatService.fallback_result = {"content": "Fallback answer. " * 3, "tokens_used": 30}

    async def _boom(*a, **k):
        yield ("answer", "partial…")
        raise RuntimeError("stream died")
    orig = _FakeGemini.stream_agentic
    _FakeGemini.stream_agentic = lambda self, prompt, **kw: _boom()
    try:
        r = _post(client, message="What is the moat?")
    finally:
        _FakeGemini.stream_agentic = orig
    assert r.status_code == 200, r.text
    svc = _FakeChatService.instances[-1]
    assert svc.fallback_kwargs["web_turn"] is None and svc.fallback_kwargs["web_decision"] is decision


_DEFERRED_WEB = {"web_search": True, "status": "deferred", "query": "Apple lawsuit",
                 "result_count": 0, "results": [], "note": "No web search ran yet.", "deferred": True}


def _observed_stream(monkeypatch, rounds, answer="Reuters, Sep 30, 2026: a suit was filed."):
    """A fake `stream_agentic` that, like the real one, hands each round's runner names to the
    door's `on_tool_round` observer BEFORE the round's `tool_start` frames, then yields the round's
    `tool` events. `rounds`: [(names, [(name, result), ...]), ...]."""
    def _stream(self, prompt, **kw):
        self.stream_calls.append({"prompt": prompt, **kw})
        observe = kw.get("on_tool_round")

        async def _gen():
            for names, calls in rounds:
                if observe is not None:
                    observe(tuple(names))
                for name, _res in calls:
                    yield ("tool_start", {"name": name})
                for name, res in calls:
                    yield ("tool", {"name": name, "args": {"q": name}, "result": res})
            yield ("answer", answer)
        return _gen()
    monkeypatch.setattr(_FakeGemini, "stream_agentic", _stream)


def _unelected_auto_turn():
    """A real automatic-tier `WebSearchTurn` whose search has NOT been elected yet."""
    from app.services.chat_web_search_service import WebSearchTurn
    return WebSearchTurn(user_id=_USER["id"], tier="auto")


def test_a_deferred_automatic_search_sends_no_tool_start_and_the_real_search_announces_itself(
        harness, monkeypatch):
    """Final review 2026-10-09: an automatic search called beside Caydex's own tools is DEFERRED —
    no search runs that round — so its `tool_start` must not reach the client ("Searching the
    web…" for the whole round, then an unexplained skipped state). When the model calls it again
    in a later round, that real search's start does go out."""
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", False)
    _web_prep(_unelected_auto_turn(), report_as_of=None, web_force_first=None)
    _observed_stream(monkeypatch, [
        (("check_company_financials", "web_search"),
         [("check_company_financials", {"ok": True}), ("web_search", dict(_DEFERRED_WEB))]),
        (("web_search",), [("web_search", _delivered_web_result())]),
    ])
    frames = _parse_sse(_post(client, message="Any lawsuits against Apple?").text)
    starts = [d for e, d in frames if e == "tool_start"]
    assert starts == [{"name": "web_search"}], "only the real search announces itself"
    first_start = next(i for i, (e, _d) in enumerate(frames) if e == "tool_start")
    webs = [(i, d) for i, (e, d) in enumerate(frames) if e == "tool_step" and d["name"] == "web_search"]
    assert webs[0][1].get("skipped") is True and webs[0][0] < first_start
    assert not webs[1][1].get("skipped") and webs[1][0] > first_start


def test_a_deferred_automatic_search_with_no_follow_up_sends_no_tool_start(harness, monkeypatch):
    client, db, quota, _ = harness
    _web_prep(_unelected_auto_turn(), report_as_of=None, web_force_first=None)
    _observed_stream(monkeypatch, [
        (("check_company_financials", "web_search"),
         [("check_company_financials", {"ok": True}), ("web_search", dict(_DEFERRED_WEB))]),
    ], answer="Apple's revenue grew, from Caydex's figures.")
    frames = _parse_sse(_post(client, message="How did Apple's revenue do?").text)
    assert [e for e, _ in frames].count("tool_start") == 0
    assert quota.settled == [] and quota.refunds == [], "Caydex's tool answered: charged"


def test_a_lone_automatic_search_still_announces_itself(harness, monkeypatch):
    """The suppression is exact: a search alone in its round is never deferred, so its start is
    forwarded."""
    client, db, quota, _ = harness
    _web_prep(_unelected_auto_turn(), report_as_of=None, web_force_first=None)
    _observed_stream(monkeypatch, [(("web_search",), [("web_search", _delivered_web_result())])])
    frames = _parse_sse(_post(client, message="Any lawsuits against Apple?").text)
    assert [d for e, d in frames if e == "tool_start"] == [{"name": "web_search"}]


def test_a_failed_caydex_tool_beside_a_deferred_search_is_refunded_no_tools(harness, monkeypatch):
    """Final review 2026-10-09: a deferred search ran nothing, so it is NEUTRAL for the refund gate —
    counted as a success, a turn whose only real tool failed upstream was charged."""
    client, db, quota, _ = harness
    _web_prep(_unelected_auto_turn(), report_as_of=None, web_force_first=None)
    failed = {"error": "timed_out", "tool": "check_company_financials", "upstream": True}
    _observed_stream(monkeypatch, [
        (("check_company_financials", "web_search"),
         [("check_company_financials", failed), ("web_search", dict(_DEFERRED_WEB))]),
    ], answer="Caydex's figures could not be loaded right now.")
    r = _post(client, message="How did Apple's revenue do?")
    assert r.status_code == 200, r.text
    assert quota.settled == ["chat_degraded_no_tools"], (quota.settled, quota.refunds)


def test_a_failed_caydex_tool_then_a_delivered_search_stays_charged(harness, monkeypatch):
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", False)
    _web_prep(_unelected_auto_turn(), report_as_of=None, web_force_first=None)
    failed = {"error": "timed_out", "tool": "check_company_financials", "upstream": True}
    _observed_stream(monkeypatch, [
        (("check_company_financials", "web_search"),
         [("check_company_financials", failed), ("web_search", dict(_DEFERRED_WEB))]),
        (("web_search",), [("web_search", _delivered_web_result())]),
    ])
    r = _post(client, message="Any lawsuits against Apple?")
    assert r.status_code == 200, r.text
    assert quota.settled == [] and quota.refunds == [], "web results reached the answer: charged"


def test_an_asked_search_on_the_automatic_tier_carries_no_automatic_sentence(harness, monkeypatch):
    """Every-chat search off, the automatic tier on: an explicit ask reaches the automatic tier —
    the user asked, so "searched because Caydex's data did not cover this" would misstate why."""
    client, db, quota, _ = harness
    turn = _turn_with_pills([_WEB_PILL])
    turn.tier = "auto"
    turn.ask_kind = "explicit"
    _web_prep(turn, report_as_of=None, web_force_first=None)
    _FakeChatService.events = [*_web_tool_events(), ("answer", "Reuters, Sep 30, 2026: a suit.")]
    frames = _parse_sse(_post(client, message="Search the web for Apple lawsuits").text)
    content = frames[-1][1]["message"]["content"]
    assert _AUTO_CAVEAT_LEAD not in content and _CAVEAT_LEAD in content


# ── the unanswered-turn refund (owner decision 2026-10-09) ────────────────────
#
# A cheap judge grades whether the reply gave what the MAIN question asked for; "not answered"
# refunds the credit SILENTLY (`settle_no_cost("chat_unanswered")`, no label), at most
# `CHAT_UNANSWERED_REFUND_DAILY_CAP` times per account per ET day. Both doors and the
# stream→non-stream fallback run the ONE decision (`chat_answer_coverage.decide_unanswered_refund`)
# behind the settlement ladder. These drive it through the real handlers.

_DECLINE = "Caydex's data here does not include Apple's analyst price target."


def _send(client, message="What is Apple's analyst price target?"):
    return client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": message},
                       headers={"Authorization": "Bearer test"})


def _judged_reply(call) -> str:
    p = call["prompt"]
    return p[p.index("<<<ASSISTANT_REPLY>>>"):p.index("<<<END_ASSISTANT_REPLY>>>")]


def _stream_dies_then(monkeypatch):
    async def _boom(*a, **k):
        yield ("answer", "partial stream text…")
        raise RuntimeError("stream died")
    monkeypatch.setattr(_FakeGemini, "stream_agentic", lambda self, prompt, **kw: _boom())


def test_an_unanswered_streamed_turn_is_refunded_and_the_judge_saw_the_pre_note_answer(harness):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _FakeChatService.events = [("answer", _DECLINE)]
    r = _post(client, message="What is Apple's analyst price target? Should I buy?")
    assert r.status_code == 200, r.text
    assert quota.settled == ["chat_unanswered"] and quota.refunds == []
    frames = _parse_sse(r.text)
    names = [f[0] for f in frames]
    assert names[-2:] == ["credits", "done"], "settled BEFORE the credits frame"
    credits = frames[-2][1]
    assert credits["outcome"] == "refunded" and credits["credits"] == 0
    # The judge ran once on the cheap model, temperature 0, thinking off, no cache…
    (call,) = _FakeGemini.coverage_calls
    assert call["model_name"] == chat_mod.settings.CHAT_CHEAP_MODEL
    assert call["temperature"] == 0.0 and call["thinking_budget"] == 0 and call["cache"] is False
    assert call["usage_tag"] == "chat_coverage"
    # …on the enforced answer BEFORE the code-written notes (the trade-intent disclaimer is
    # appended to the stored answer, never to what the judge read).
    reply = _judged_reply(call)
    assert _DECLINE in reply
    assert "not financial advice" not in reply.lower()
    assert "not financial advice" in frames[-1][1]["message"]["content"].lower()
    # One allowance unit claimed, on the uuid5 bucket, under the configured cap.
    (claim,) = _FakeBudget.current.claims
    from app.services.chat_answer_coverage import refund_bucket
    assert claim == (refund_bucket(_USER["id"]), chat_mod.settings.CHAT_UNANSWERED_REFUND_DAILY_CAP)
    assert _FakeBudget.current.releases == []


def test_an_answered_streamed_turn_stays_charged_and_claims_nothing(harness):
    client, db, quota, _ = harness
    r = _post(client)
    assert r.status_code == 200, r.text
    assert len(_FakeGemini.coverage_calls) == 1, "a plain charged turn is judged"
    assert quota.settled == [] and quota.refunds == []
    assert _FakeBudget.current.claims == []
    assert _parse_sse(r.text)[-2][1]["outcome"] == "charged"


@pytest.mark.parametrize("text,raises", [
    ("I think it was answered.", None),                                   # prose
    ('{"main_question_answered": "false", "reason": "no_data"}', None),   # wrong type
    ('{"main_question_answered": false, "reason": "answered"}', None),   # contradiction
    ("", None),
    (None, RuntimeError("judge exploded")),
    (None, TimeoutError("judge timed out")),
], ids=["prose", "string-bool", "contradiction", "empty", "raises", "timeout"])
def test_a_failed_judge_leaves_the_turn_charged_on_both_doors(harness, text, raises):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = text
    _FakeGemini.coverage_raises = raises
    _FakeChatService.events = [("answer", _DECLINE)]
    _FakeChatService.fallback_result = {"content": _DECLINE, "tokens_used": 30}
    r = _post(client)
    assert r.status_code == 200, r.text
    assert _parse_sse(r.text)[-2][1]["outcome"] == "charged"
    r2 = _send(client)
    assert r2.status_code == 200, r2.text
    assert quota.settled == [] and quota.refunds == []
    assert _FakeBudget.current.claims == [], "no verdict → no allowance claimed"


def test_the_judge_timeout_bounds_a_hung_judge(harness, monkeypatch):
    """A judge that never answers is cut at CHAT_UNANSWERED_JUDGE_TIMEOUT_SECONDS: charged."""
    import asyncio as _asyncio
    import app.services.chat_answer_coverage as coverage_mod
    client, db, quota, _ = harness
    monkeypatch.setattr(coverage_mod, "_judge_timeout", lambda: 0.05)

    async def _hang(self, prompt, **kw):
        await _asyncio.sleep(30)
    monkeypatch.setattr(_FakeGemini, "generate_json", _hang)
    _FakeChatService.events = [("answer", _DECLINE)]
    r = _post(client)
    assert r.status_code == 200, r.text
    assert quota.settled == [] and _parse_sse(r.text)[-2][1]["outcome"] == "charged"


def test_the_send_door_refunds_an_unanswered_turn_identically(harness):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _FakeChatService.fallback_result = {"content": _DECLINE, "tokens_used": 30}
    r = _send(client)
    assert r.status_code == 200, r.text
    assert quota.settled == ["chat_unanswered"] and quota.refunds == []
    assert len(_FakeGemini.coverage_calls) == 1
    assert _DECLINE in _judged_reply(_FakeGemini.coverage_calls[0])


@pytest.mark.parametrize("budget_s,judge_s,judged", [
    (10.5, 6.0, False),     # under 2 + 6 + 3 = 11 s left: not judged
    (12.0, 6.0, True),
    (19.0, 15.0, False),    # the minimum follows the judge timeout (2 + 15 + 3 = 20 s)
    (21.0, 15.0, True),
])
def test_the_send_door_judges_only_with_the_derived_minimum_left(harness, monkeypatch, budget_s,
                                                                 judge_s, judged):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    monkeypatch.setattr(chat_mod.settings, "CHAT_SEND_BUDGET_SECONDS", budget_s)
    monkeypatch.setattr(chat_mod.settings, "CHAT_UNANSWERED_JUDGE_TIMEOUT_SECONDS", judge_s)
    _FakeChatService.fallback_result = {"content": _DECLINE, "tokens_used": 30}
    r = _send(client)
    assert r.status_code == 200, r.text
    assert len(_FakeGemini.coverage_calls) == (1 if judged else 0)
    assert quota.settled == (["chat_unanswered"] if judged else [])
    assert quota.delivered == 1, "exactly one free-follow-up grant attempt either way"


def test_the_send_door_decision_ends_by_the_send_budgets_deadline(harness, monkeypatch, caplog):
    """Review 2026-10-09: the send door's decision had no outer bound — a slow judge (the setting
    allows 15 s) on a late turn answered past iOS's 60 s ceiling, a charged turn the user then
    re-sent. It is now cut at the budget's deadline, the money grace kept back."""
    import time as _t
    import app.services.chat_answer_coverage as coverage_mod
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_SEND_BUDGET_SECONDS", 1.0)
    monkeypatch.setattr(coverage_mod, "send_door_min_seconds", lambda: 0.0)   # let it be judged
    monkeypatch.setattr(coverage_mod, "MONEY_SECTION_GRACE_SECONDS", 0.2)
    monkeypatch.setattr(coverage_mod, "_judge_timeout", lambda: 30.0)

    async def _hang(self, prompt, **kw):
        type(self).coverage_calls.append({"prompt": prompt, **kw})
        import asyncio as _a
        await _a.sleep(30)
    monkeypatch.setattr(_FakeGemini, "generate_json", _hang)
    _FakeChatService.fallback_result = {"content": _DECLINE, "tokens_used": 30}
    t0 = _t.monotonic()
    with caplog.at_level("WARNING"):
        r = _send(client)
    assert r.status_code == 200, r.text
    assert _t.monotonic() - t0 < 5.0, "cut at the deadline, not at the judge's 30 s"
    assert len(_FakeGemini.coverage_calls) == 1 and quota.settled == []
    assert quota.delivered == 1, "the held grant is released by the cancelled decision"
    assert any("outran the send budget" in r.getMessage() and "not settled" in r.getMessage()
               for r in caplog.records)


def test_a_send_door_deadline_during_the_money_section_still_records_the_refund(real_quota,
                                                                               monkeypatch):
    """The deadline lands while the claim RPC runs: the money section finishes as a unit, the
    cancelled decision waits for it (bounded), and the row records the silent refund."""
    import app.services.chat_answer_coverage as coverage_mod
    client, db, holder, grants = real_quota
    _FakeGemini.coverage_text = _UNANSWERED
    monkeypatch.setattr(chat_mod.settings, "CHAT_SEND_BUDGET_SECONDS", 1.3)
    monkeypatch.setattr(coverage_mod, "send_door_min_seconds", lambda: 0.0)
    monkeypatch.setattr(coverage_mod, "MONEY_SECTION_GRACE_SECONDS", 1.0)
    _FakeBudget.current.claim_delay = 0.6
    _FakeChatService.fallback_result = {"content": _DECLINE, "tokens_used": 30}
    r = _send(client)
    assert r.status_code == 200, r.text
    assert r.json()["credit"] == _SILENT, "the refund that landed is on the response"
    assert _stored_credit(db) == _SILENT
    assert [c["reason"] for c in _LedgerCredits.calls] == ["chat_unanswered"]
    assert grants.grants == [], "a refunded turn grants no free follow-up"


def test_the_fallback_judges_its_own_answer_not_the_aborted_stream(harness, monkeypatch, caplog):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _stream_dies_then(monkeypatch)
    _FakeChatService.fallback_result = {"content": _DECLINE, "tokens_used": 30}
    with caplog.at_level("INFO", logger="app.services.chat_answer_coverage"):
        r = _post(client)
    assert r.status_code == 200, r.text
    assert quota.settled == ["chat_unanswered"]
    reply = _judged_reply(_FakeGemini.coverage_calls[0])
    assert _DECLINE in reply and "partial stream text" not in reply
    line = [r.getMessage() for r in caplog.records if "CHAT_UNANSWERED" in r.getMessage()][-1]
    assert "door=stream_fallback" in line and "action=refunded" in line


def test_a_fallback_whose_own_answer_used_web_results_is_never_judged(harness, monkeypatch):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _stream_dies_then(monkeypatch)
    _FakeChatService.fallback_result = {"content": _DECLINE, "tokens_used": 30,
                                        "web_search_used": True, "web_sources": []}
    r = _post(client)
    assert r.status_code == 200, r.text
    assert _FakeGemini.coverage_calls == [] and quota.settled == []


def test_a_turn_whose_web_results_were_delivered_is_never_judged(harness):
    """Brave's terms bar judging an AI answer built on their results: never judged, charged."""
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _FakeChatService.events = [
        ("tool", {"name": "web_search", "args": {"query": "Apple target"},
                  "result": dict(_DELIVERED_WEB)}),
        ("answer", _DECLINE),
    ]
    r = _post(client, message="Search the web for Apple's price target")
    assert r.status_code == 200, r.text
    assert _FakeGemini.coverage_calls == [] and quota.settled == []
    _FakeChatService.fallback_result = {"content": _DECLINE, "tokens_used": 30,
                                        "web_search_used": True}
    _send(client)
    assert _FakeGemini.coverage_calls == [] and quota.settled == []


@pytest.mark.parametrize("result", [
    {"web_search": True, "status": "daily_limit", "result_count": 0, "results": [], "note": "x"},
    # A cached "nothing found" hands its unit back (`stats["refunded"]`), so it spent nothing.
    {"web_search": True, "status": "no_results", "result_count": 0, "results": []},
    {"web_search": True, "status": "deferred", "query": "q", "result_count": 0, "results": []},
    {"web_search": True, "status": "unavailable", "result_count": 0, "results": []},
], ids=["daily_limit", "no_results-no-unit", "deferred", "unavailable"])
def test_a_search_that_spent_no_unit_does_not_block_the_check(harness, result):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _FakeChatService.events = [
        ("tool", {"name": "web_search", "args": {"query": "q"}, "result": result}),
        ("answer", "I couldn't search the web just now, and Caydex's data doesn't include it."),
    ]
    r = _post(client, message="Search the web for Apple's price target")
    assert r.status_code == 200, r.text
    assert len(_FakeGemini.coverage_calls) == 1
    assert quota.settled == ["chat_unanswered"]


_EMPTY_WEB = {"web_search": True, "status": "no_results", "result_count": 0, "results": []}


def test_an_empty_search_that_spent_a_unit_is_never_judged_on_the_stream(harness, caplog):
    """Review 2026-10-09: the search ran, Brave billed it, a unit of the ONE global daily cap is
    gone and nothing came back — refunding it made the search free and repeatable (10 a day per
    account; ~18 accounts drain everyone's cap). The owner's 2026-10-03 rule keeps a turn whose
    search spent a unit charged; the check now stops at it, before the judge."""
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    turn = _web_turn()
    turn._unit_spent = True
    _FakeChatService.prep_overrides = {"web_turn": turn, "web_search_granted": True,
                                       "system_instruction_no_tools": "SYS-NO-TOOLS"}
    _FakeChatService.events = [
        ("tool", {"name": "web_search", "args": {"query": "xqzv"}, "result": dict(_EMPTY_WEB)}),
        ("answer", "Nothing usable came back from the web."),
    ]
    with caplog.at_level("INFO", logger="app.services.chat_answer_coverage"):
        r = _post(client, message="Search the web for xqzv")
    assert r.status_code == 200, r.text
    assert _FakeGemini.coverage_calls == [] and quota.settled == [] and quota.refunds == []
    assert _FakeBudget.current.claims == []
    assert _parse_sse(r.text)[-2][1]["outcome"] == "charged"
    line = [r.getMessage() for r in caplog.records if "CHAT_UNANSWERED door=" in r.getMessage()][-1]
    assert "action=skipped:web_unit_spent" in line


def test_an_empty_search_that_spent_a_unit_is_never_judged_on_the_send_door(harness):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _FakeChatService.fallback_result = {"content": "Nothing usable came back from the web.",
                                        "tokens_used": 30, "web_search_used": False,
                                        "web_search_spent": True}
    r = _send(client, message="Search the web for xqzv")
    assert r.status_code == 200, r.text
    assert _FakeGemini.coverage_calls == [] and quota.settled == []
    assert quota.delivered == 1


def test_an_empty_search_that_spent_a_unit_in_the_fallback_is_never_judged(harness, monkeypatch):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _stream_dies_then(monkeypatch)
    _FakeChatService.fallback_result = {"content": "Nothing usable came back from the web.",
                                        "tokens_used": 30, "web_search_used": False,
                                        "web_search_spent": True}
    r = _post(client, message="Search the web for xqzv")
    assert r.status_code == 200, r.text
    assert _FakeGemini.coverage_calls == [] and quota.settled == []


_WEB_HISTORY = [
    {"role": "assistant", "content": "Reuters reported the case advanced.", "web_searched": True,
     "web_card": None},
    {"role": "user", "content": "Search the web for the DOJ case", "web_searched": None,
     "web_card": None},
]


def test_a_follow_up_to_a_web_built_answer_is_never_judged_on_either_door(harness, caplog):
    """Review 2026-10-09: "summarise that in one line" answers from a history holding an answer
    built on Brave results, and the previous-turn read handed that answer to the judge. A turn
    whose model history holds a web-built answer is not judged — charged."""
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    db.prior_rows = list(_WEB_HISTORY)
    _FakeChatService.events = [("answer", _DECLINE)]
    with caplog.at_level("INFO", logger="app.services.chat_answer_coverage"):
        r = _post(client, message="summarise that in one line")
    assert r.status_code == 200, r.text
    assert _FakeGemini.coverage_calls == [] and quota.settled == []
    assert _parse_sse(r.text)[-2][1]["outcome"] == "charged"
    lines = [r.getMessage() for r in caplog.records if "CHAT_UNANSWERED door=" in r.getMessage()]
    assert "action=skipped:prior_web_turn" in lines[-1], lines
    _FakeChatService.fallback_result = {"content": _DECLINE, "tokens_used": 30}
    r2 = _send(client, message="summarise that in one line")
    assert r2.status_code == 200, r2.text
    assert _FakeGemini.coverage_calls == [] and quota.settled == []


def test_an_unreadable_history_leaves_the_turn_charged(harness):
    """A history row without the selected flag (a shape drift) must never read as "no web
    turn": not judged, charged."""
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    db.prior_rows = [{"role": "assistant", "content": "Earlier answer."}]
    _FakeChatService.events = [("answer", _DECLINE)]
    r = _post(client)
    assert r.status_code == 200, r.text
    assert _FakeGemini.coverage_calls == [] and quota.settled == []


def test_a_history_without_web_answers_is_judged_with_the_last_exchange(harness):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    db.prior_rows = [
        {"role": "assistant", "content": "Apple's CEO is Tim Cook.", "web_searched": None,
         "web_card": None},
        {"role": "user", "content": "Who runs Apple?", "web_searched": None, "web_card": None},
    ]
    _FakeChatService.events = [("answer", _DECLINE)]
    r = _post(client, message="and his pay?")
    assert r.status_code == 200, r.text
    (call,) = _FakeGemini.coverage_calls
    assert "Cay AI: Apple's CEO is Tim Cook." in call["prompt"]
    assert quota.settled == ["chat_unanswered"]


def test_a_cut_web_answer_stays_charged_even_when_the_judge_says_unanswered(harness):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _FakeChatService.events = [
        ("tool", {"name": "web_search", "args": {"query": "Apple DOJ"}, "result": dict(_DELIVERED_WEB)}),
        ("answer", "Reuters reported on Sep 30, 2026 that the case advanced, and **"),
        ("finish", "MAX_TOKENS"),
    ]
    r = _post(client, message="Search the web for the DOJ case and write 3,000 words")
    assert r.status_code == 200, r.text
    assert quota.settled == [] and quota.refunds == [] and _FakeGemini.coverage_calls == []


def test_a_cut_answer_after_a_spent_empty_search_stays_charged_with_an_unanswered_verdict(harness):
    """The ladder keeps it charged WITHOUT settling (only a log line): the check's `degraded`
    gate is what stops a separate `if` from refunding it."""
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    turn = _web_turn()
    turn._unit_spent = True
    _FakeChatService.prep_overrides = {"web_turn": turn, "web_search_granted": True,
                                       "system_instruction_no_tools": "SYS-NO-TOOLS"}
    _FakeChatService.events = [
        ("tool", {"name": "web_search", "args": {"query": "xqzv"},
                  "result": {"web_search": True, "status": "no_results", "result_count": 0,
                             "results": []}}),
        ("answer", "Nothing usable came back from the web; from the report, margins held and **"),
        ("finish", "MAX_TOKENS"),
    ]
    r = _post(client, message="Search the web for xqzv and write 6,000 words")
    assert r.status_code == 200, r.text
    assert quota.settled == [] and quota.refunds == [] and _FakeGemini.coverage_calls == []


def test_a_starter_replay_stays_charged_even_when_the_judge_says_unanswered(harness, monkeypatch):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _warm_hit(monkeypatch, widget=None, stale=False)
    r = _post(client, message="What's hot today?")
    assert r.status_code == 200, r.text
    assert quota.settled == [] and quota.refunds == [] and _FakeGemini.coverage_calls == []


def test_a_cache_hit_settles_once_and_is_never_judged(harness):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    db.session_row.update({"stock_id": "SPY", "context_type": "ETF", "reference_id": "SPY"})
    _FakeChatService.prep_overrides = {"asset_type": "ETF", "is_deep_dive": True,
                                       "deep_dive_cached": "CACHED BRIEF " * 30}
    r = _post(client, "Give me a deep dive on SPY", context="SPY $500 +1%")
    assert r.status_code == 200, r.text
    assert quota.settled == ["chat_cache_hit"] and _FakeGemini.coverage_calls == []
    assert quota.every_call == ["settle:chat_cache_hit"], "no second settlement attempt"


def test_a_degraded_refund_is_never_judged_or_settled_twice(harness):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _FakeChatService.events = [
        ("tool", {"name": "get_stock_chart_data", "args": {"ticker": "AAPL"},
                  "result": {"error": "timed_out", "upstream": True}}),
        ("answer", _DECLINE),
    ]
    r = _post(client)
    assert r.status_code == 200, r.text
    assert quota.every_call == ["settle:chat_degraded_no_tools"]
    assert _FakeGemini.coverage_calls == []


def test_a_live_deep_dive_is_never_judged(harness):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _FakeChatService.events = [("answer", "Valuation: not available. Risks: not available.")]
    r = _post(client, message="Give me a deep dive on Apple")
    assert r.status_code == 200, r.text
    assert _FakeGemini.coverage_calls == [] and quota.settled == []
    _FakeChatService.fallback_result = {"content": "Valuation: not available.", "tokens_used": 9}
    _send(client, message="Market deep dive please")
    assert _FakeGemini.coverage_calls == [] and quota.settled == []


@pytest.mark.parametrize("mode,judged,settled", [
    ("off", 0, []), ("shadow", 1, []), ("on", 1, ["chat_unanswered"]), ("bogus", 0, []),
])
def test_the_mode_switch(harness, monkeypatch, caplog, mode, judged, settled):
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_UNANSWERED_REFUND_MODE", mode)
    _FakeGemini.coverage_text = _UNANSWERED
    _FakeChatService.events = [("answer", _DECLINE)]
    with caplog.at_level("INFO", logger="app.services.chat_answer_coverage"):
        r = _post(client)
    assert r.status_code == 200, r.text
    assert len(_FakeGemini.coverage_calls) == judged
    assert quota.settled == settled
    if mode == "shadow":
        assert _FakeBudget.current.claims == [], "shadow never claims an allowance unit"
    lines = [r.getMessage() for r in caplog.records if "CHAT_UNANSWERED door=" in r.getMessage()]
    assert (lines == []) is (mode in ("off", "bogus")), lines


def test_the_log_line_never_carries_the_question_or_the_answer(harness, caplog):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    secret_q = "What is ZZTOPSECRET's analyst price target?"
    _FakeChatService.events = [("answer", "Caydex's data does not include QQSENSITIVEANSWER.")]
    with caplog.at_level("DEBUG"):
        r = _post(client, message=secret_q)
    assert r.status_code == 200, r.text
    lines = [r.getMessage() for r in caplog.records if "CHAT_UNANSWERED" in r.getMessage()]
    assert lines and all("ZZTOPSECRET" not in l and "QQSENSITIVEANSWER" not in l for l in lines)


def test_the_allowance_caps_refunds_at_ten_per_account_per_day(harness):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _FakeChatService.events = [("answer", _DECLINE)]
    from app.services.chat_answer_coverage import refund_bucket
    _FakeBudget.current.counts[refund_bucket(_USER["id"])] = 10
    r = _post(client)
    assert r.status_code == 200, r.text
    assert quota.settled == [], "the 11th unanswered turn of the day is charged"
    assert _parse_sse(r.text)[-2][1]["outcome"] == "charged"


def test_an_allowance_outage_leaves_the_turn_charged(harness):
    from app.services.chat_budget_service import ChatBudgetUnavailable
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _FakeBudget.current.claim_raises = ChatBudgetUnavailable("rpc down")
    _FakeChatService.events = [("answer", _DECLINE)]
    r = _post(client)
    assert r.status_code == 200, r.text
    assert quota.settled == [] and _parse_sse(r.text)[-2][1]["outcome"] == "charged"


# ── the silent payload, through the REAL `_ChatQuota` ─────────────────────────

class _LedgerCredits:
    """`CreditService` at the binding chat.py uses: every refund recorded, answering the
    migration-142 envelope (`refunded` the first time a ref is seen, `already_refunded` after)."""
    calls: List[Dict[str, Any]] = []
    answer: Any = "migration-142"

    def refund_ledgered(self, user_id, amount, *, reason, ref_id, **kw):
        cls = type(self)
        cls.calls.append({"user_id": user_id, "amount": amount, "reason": reason, "ref_id": ref_id})
        if cls.answer != "migration-142":
            return cls.answer
        seen = sum(1 for c in cls.calls if c["ref_id"] == ref_id)
        return {"outcome": "refunded" if seen == 1 else "already_refunded", "spendable": 42}


class _GrantLog:
    def __init__(self):
        self.grants: List[Any] = []

    def grant_free_followup(self, session_id, seconds=None):
        self.grants.append(session_id)


@pytest.fixture
def real_quota(harness, monkeypatch):
    client, db, _fake, warm = harness
    # A non-zero free-follow-up window (2026-10-12): `on_delivered` now issues no grant RPC at
    # all while the window is 0 (the shipped default — the feature is parked), so without this
    # the "grants once" test below would be red and every "a refunded turn grants nothing"
    # assertion in this section would pass vacuously.
    monkeypatch.setattr(chat_mod.settings, "CHAT_FREE_FOLLOWUP_SECONDS", 300)
    _LedgerCredits.calls = []
    _LedgerCredits.answer = "migration-142"
    monkeypatch.setattr(chat_mod, "CreditService", _LedgerCredits)
    grants = _GrantLog()
    monkeypatch.setattr(chat_mod, "get_chat_budget_service", lambda: grants)
    holder: Dict[str, Any] = {}

    def _claim(*a, **k):
        q = chat_mod._ChatQuota(_USER, None, is_guest=False, ref_id=f"{_SESSION}:turn",
                                session_id=_SESSION, balance_after=41)
        holder["quota"] = q
        return q, None
    monkeypatch.setattr(chat_mod, "_claim_chat_quota", _claim)
    return client, db, holder, grants


def _stored_credit(db):
    """The `credit` key the row ends up with (the last chat_messages write that carries it)."""
    found = None
    for table, op, payload in db.calls:
        if table == "chat_messages" and op == "update" and isinstance(payload, dict):
            rc = payload.get("rich_content")
            if isinstance(rc, dict) and "credit" in rc:
                found = rc["credit"]
    return found


_SILENT = {"outcome": "refunded", "credits": 0, "reason": "chat_unanswered", "label": None}


def test_the_stream_refund_is_silent_live_and_on_the_row(real_quota):
    client, db, holder, grants = real_quota
    _FakeGemini.coverage_text = _UNANSWERED
    _FakeChatService.events = [("answer", _DECLINE)]
    r = _post(client)
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    credits = frames[-2][1]
    assert credits == {**_SILENT, "balance": 42}, credits
    assert not credits["label"], "no label → shipped iOS shows no badge, refreshes the balance"
    assert _stored_credit(db) == _SILENT
    done_credit = frames[-1][1]["message"].get("credit")
    assert done_credit == _SILENT, done_credit
    # The chips survived the re-attach: the row's last write carries both keys.
    last = [p for t, op, p in db.calls if t == "chat_messages" and op == "update"][-1]
    assert last["rich_content"].get("suggestions"), "the credit write kept the chips"
    # Exactly one ledger refund, on the turn's own ref, and NO free-follow-up grant.
    assert [(c["reason"], c["ref_id"]) for c in _LedgerCredits.calls] == [
        ("chat_unanswered", f"{_SESSION}:turn")]
    assert grants.grants == [], "a refunded turn grants no free follow-up"


def test_an_answered_turn_with_the_real_quota_grants_once_and_persists_nothing(real_quota):
    client, db, holder, grants = real_quota
    r = _post(client)
    assert r.status_code == 200, r.text
    assert _parse_sse(r.text)[-2][1]["outcome"] == "charged"
    assert _LedgerCredits.calls == [] and _stored_credit(db) is None
    assert grants.grants == [_SESSION], "the held grant is released exactly once"


def test_the_send_door_refund_is_silent_too(real_quota):
    client, db, holder, grants = real_quota
    _FakeGemini.coverage_text = _UNANSWERED
    _FakeChatService.fallback_result = {"content": _DECLINE, "tokens_used": 30}
    r = _send(client)
    assert r.status_code == 200, r.text
    assert r.json()["credit"] == _SILENT
    assert _stored_credit(db) == _SILENT
    assert grants.grants == []


def test_a_ledger_that_proves_nothing_moved_returns_the_allowance_unit(real_quota):
    client, db, holder, grants = real_quota
    _FakeGemini.coverage_text = _UNANSWERED
    _LedgerCredits.answer = {"outcome": "no_matching_debit"}
    _FakeChatService.events = [("answer", _DECLINE)]
    r = _post(client)
    assert r.status_code == 200, r.text
    credits = _parse_sse(r.text)[-2][1]
    assert credits["outcome"] == "charged" and credits["label"] is None
    from app.services.chat_answer_coverage import refund_bucket
    bucket = refund_bucket(_USER["id"])
    assert _FakeBudget.current.releases == [bucket] and _FakeBudget.current.counts[bucket] == 0
    assert _stored_credit(db) is None


def test_a_stream_wait_timeout_during_the_money_section_still_shows_the_refund(real_quota,
                                                                              monkeypatch,
                                                                              caplog):
    """Review 2026-10-09: the door's wait ran out while the claim RPC ran; it cancelled, logged
    "the turn stays charged" and sent a `charged` frame — and the worker thread then refunded,
    with no line anywhere. Now the door waits for the money section (bounded) and reads the
    quota: the frame, the row and the log all say refunded."""
    client, db, holder, grants = real_quota
    _FakeGemini.coverage_text = _UNANSWERED
    monkeypatch.setattr(chat_mod, "decision_wait_seconds", lambda: 0.05)
    _FakeBudget.current.claim_delay = 0.8
    _FakeChatService.events = [("answer", _DECLINE)]
    with caplog.at_level("INFO"):
        r = _post(client)
    assert r.status_code == 200, r.text
    credits = _parse_sse(r.text)[-2][1]
    assert credits == {**_SILENT, "balance": 42}, credits
    assert _stored_credit(db) == _SILENT
    assert [c["reason"] for c in _LedgerCredits.calls] == ["chat_unanswered"]
    assert grants.grants == []
    msgs = [r.getMessage() for r in caplog.records]
    assert any("outran its wait" in m and "— refunded" in m for m in msgs), msgs
    assert any("CHAT_UNANSWERED door=stream" in m and "action=refunded" in m for m in msgs)


def test_a_stream_wait_timeout_during_the_judge_leaves_the_turn_charged(harness, monkeypatch,
                                                                       caplog):
    import asyncio as _asyncio
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod, "decision_wait_seconds", lambda: 0.05)

    async def _hang(self, prompt, **kw):
        await _asyncio.sleep(30)
    monkeypatch.setattr(_FakeGemini, "generate_json", _hang)
    _FakeChatService.events = [("answer", _DECLINE)]
    with caplog.at_level("INFO"):
        r = _post(client)
    assert r.status_code == 200, r.text
    assert quota.settled == [] and _parse_sse(r.text)[-2][1]["outcome"] == "charged"
    assert quota.delivered == 1, "the cancelled decision released the held grant"
    msgs = [r.getMessage() for r in caplog.records]
    assert any("outran its wait" in m and "not settled" in m for m in msgs), msgs
    assert any("CHAT_UNANSWERED door=stream" in m and "action=cancelled" in m for m in msgs)


def test_double_settlement_is_impossible_on_the_real_quota():
    """The check settles through `settle_no_cost`, whose shared `_settled` flag makes every
    later settlement — a second check, the ladder, the finally backstop — a no-op."""
    import app.api.v1.endpoints.chat as cm
    calls = []

    class _C:
        def refund_ledgered(self, *a, **k):
            calls.append(k["reason"])
            return {"outcome": "refunded", "spendable": 3}

    orig = cm.CreditService
    cm.CreditService = _C
    try:
        q = cm._ChatQuota(_USER, None, is_guest=False, ref_id="s:t", session_id="s")
        q.settle_no_cost("chat_unanswered")
        q.settle_no_cost("chat_unanswered")
        q.settle_no_cost("chat_degraded_no_tools")
        q.refund_once("chat_stream_cancelled")
    finally:
        cm.CreditService = orig
    assert calls == ["chat_unanswered"]
    assert q.is_settled and q.is_refunded and q.outcome == "refunded"
    assert q.cost_payload() == _SILENT
    assert q.cost_frame()["label"] is None and q.cost_frame()["balance"] == 3


@pytest.mark.parametrize("reason,label", [
    ("chat_cache_hit", "1 credit refunded — no AI cost"),
    ("chat_degraded_no_tools", "1 credit refunded — incomplete answer"),
    ("chat_undelivered", "1 credit refunded"),
    ("chat_unanswered", None),
])
def test_only_the_unanswered_refund_is_unlabelled(reason, label):
    import app.api.v1.endpoints.chat as cm

    class _C:
        def refund_ledgered(self, *a, **k):
            return {"outcome": "refunded", "spendable": 3}

    orig = cm.CreditService
    cm.CreditService = _C
    try:
        q = cm._ChatQuota(_USER, None, is_guest=False, ref_id="s:t", session_id="s")
        q.settle_no_cost(reason)
    finally:
        cm.CreditService = orig
    assert q.cost_payload()["label"] == label
    assert q.cost_payload()["outcome"] == "refunded"


# ── 2026-10-12: every door settlement runs OFF the event loop (invariant #6) ──────────
#
# `refund_once` / `settle_no_cost` are sync Supabase RPCs (and a ChargeRef refund may retry
# with backoff). On the single uvicorn worker each inline call stalled every in-flight request
# — every SSE frame of every other user's answer. The doors now hand them to worker threads.


class _ThreadRecordingQuota(_Quota):
    def __init__(self):
        super().__init__()
        import threading
        self._threading = threading
        self.threads: List[int] = []

    def refund_once(self, reason: str) -> None:
        self.threads.append(self._threading.get_ident())
        super().refund_once(reason)

    def settle_no_cost(self, reason: str) -> None:
        self.threads.append(self._threading.get_ident())
        super().settle_no_cost(reason)


def _loop_thread_probe(monkeypatch):
    """The request loop's thread id, captured by an ASYNC dependency (which runs on the loop —
    a sync one would run in the threadpool), plus a thread-recording quota and claim."""
    import threading
    seen: Dict[str, Any] = {"loop": None, "claim": None}

    async def _ident():
        seen["loop"] = threading.get_ident()
        return _USER
    app.dependency_overrides[get_chat_identity] = _ident
    quota = _ThreadRecordingQuota()

    def _claim(*a, **k):
        seen["claim"] = threading.get_ident()
        return quota, None
    monkeypatch.setattr(chat_mod, "_claim_chat_quota", _claim)
    return seen, quota


def _assert_off_loop(seen, quota):
    assert seen["loop"] is not None and quota.threads, (seen, quota.every_call)
    assert seen["claim"] != seen["loop"], "the precharge ran on the event loop"
    assert seen["loop"] not in quota.threads, "a settlement RPC ran on the event loop"


def test_the_stream_empty_refund_runs_off_the_loop(harness, monkeypatch):
    client, db, _q, _ = harness
    seen, quota = _loop_thread_probe(monkeypatch)
    _FakeChatService.events = [("thought", "Let me check.")]
    _FakeChatService.fallback_result = {"content": "", "tokens_used": 0}
    _post(client)
    assert quota.refunds == ["chat_stream_empty"], quota.every_call
    _assert_off_loop(seen, quota)


def test_the_stream_fallback_failed_refund_runs_off_the_loop(harness, monkeypatch):
    client, db, _q, _ = harness
    seen, quota = _loop_thread_probe(monkeypatch)
    _FakeChatService.events = [("thought", "Let me check.")]
    _FakeChatService.fallback_result = None
    _post(client)
    assert quota.refunds == ["chat_stream_fallback_failed"], quota.every_call
    _assert_off_loop(seen, quota)


def test_the_stream_persist_failed_refund_runs_off_the_loop(harness, monkeypatch):
    client, db, _q, _ = harness
    seen, quota = _loop_thread_probe(monkeypatch)
    app.dependency_overrides[get_supabase] = lambda: _raising_db(db, "chat_messages", RuntimeError("insert died"))
    _post(client)
    assert quota.refunds == ["chat_stream_persist_failed"], quota.every_call
    _assert_off_loop(seen, quota)


def test_the_stream_cache_hit_settlement_runs_off_the_loop(harness, monkeypatch):
    client, db, _q, _ = harness
    seen, quota = _loop_thread_probe(monkeypatch)
    db.session_row.update({"stock_id": "SPY", "context_type": "ETF", "reference_id": "SPY"})
    _FakeChatService.prep_overrides = {
        "asset_type": "ETF", "is_deep_dive": True, "deep_dive_cached": "CACHED BRIEF " * 30,
    }
    r = _post(client, "Give me a deep dive on SPY", context="SPY $500 +1%")
    assert r.status_code == 200, r.text
    assert quota.settled == ["chat_cache_hit"], quota.every_call
    _assert_off_loop(seen, quota)


def test_the_send_door_undelivered_refund_runs_off_the_loop(harness, monkeypatch):
    from app.integrations.gemini import GeminiTimeoutError

    client, db, _q, _ = harness
    seen, quota = _loop_thread_probe(monkeypatch)

    async def _boom(self, *a, **k):
        raise GeminiTimeoutError("generate_content timed out after 60s")
    monkeypatch.setattr(_FakeChatService, "generate_response", _boom)
    client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert quota.refunds == ["chat_undelivered"], quota.every_call
    _assert_off_loop(seen, quota)


def test_a_settled_send_turn_is_not_settled_again_by_the_backstop(harness, monkeypatch):
    """The send door's `finally` skips a turn an earlier site already settled — it used to rely
    on the one-shot flag alone; now it does not even schedule the call."""
    from app.integrations.gemini import GeminiTimeoutError

    client, db, _q, _ = harness
    seen, quota = _loop_thread_probe(monkeypatch)
    quota._settled = True                     # e.g. settled by the unanswered check

    async def _boom(self, *a, **k):
        raise GeminiTimeoutError("timed out")
    monkeypatch.setattr(_FakeChatService, "generate_response", _boom)
    client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert quota.every_call == [], quota.every_call


# ── an answer that read a web-sourced Insights card (the Updates jump search, 2026-10-28) ──

def test_a_stream_turn_on_a_web_sourced_card_is_marked_and_never_judged(harness, caplog):
    """Owner, 2026-10-28: Ask Cay reads the web-sourced card — and the turn stays out of the
    refund judge (Brave §3(b)(xiii)), and the stored row is marked so the NEXT turn is not
    judged either. No web caveat or pills: no web search ran on this turn."""
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _FakeChatService.prep_overrides = {"web_assisted_card": True}
    _FakeChatService.events = [("answer", _DECLINE)]
    with caplog.at_level("INFO", logger="app.services.chat_answer_coverage"):
        r = _post(client, message="Why did Oracle jump?")
    assert r.status_code == 200, r.text
    assert _FakeGemini.coverage_calls == [] and quota.settled == []
    line = [m.getMessage() for m in caplog.records if "CHAT_UNANSWERED door=" in m.getMessage()][-1]
    assert "action=skipped:" in line and "judged" not in line
    thinking = _assistant_row(db)["rich_content"]["thinking"]
    assert thinking.get("web_assisted_card") is True
    assert "web_searched" not in thinking


def test_a_send_turn_on_a_web_sourced_card_is_marked_and_never_judged(harness):
    client, db, quota, _ = harness
    _FakeGemini.coverage_text = _UNANSWERED
    _FakeChatService.fallback_result = {"content": _DECLINE, "tokens_used": 30,
                                        "web_assisted_card": True}
    r = _send(client, message="Why did Oracle jump?")
    assert r.status_code == 200, r.text
    assert _FakeGemini.coverage_calls == [] and quota.settled == []
    thinking = _assistant_row(db)["rich_content"]["thinking"]
    assert thinking.get("web_assisted_card") is True and "web_searched" not in thinking


def test_an_ordinary_turn_is_not_marked(harness):
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {"content": "Oracle reported results.", "tokens_used": 30}
    r = _send(client, message="What did Oracle report?")
    assert r.status_code == 200, r.text
    assert "web_assisted_card" not in _assistant_row(db)["rich_content"]["thinking"]


@pytest.mark.parametrize("web_card", [False, True])
def test_a_stream_deep_dive_on_a_web_sourced_card_never_enters_the_shared_cache(
    harness, monkeypatch, web_card,
):
    """Review 2026-10-29: the stream door (the default) cached an AI Analyst brief whose
    `explain_price_move` result reprinted a web-sourced Insights card — for every user for 24 h,
    and its replay carries no flag, so later turns were judged on that text. The send door
    already refused it. The control (no flag) is cached as before."""
    client, db, quota, _ = harness
    _FakeChatService.prep_overrides = {"is_deep_dive": True, "deep_dive_context": "ctx",
                                       "deep_dive_cached": None}
    writes = []
    monkeypatch.setattr(_FakeChatService, "_upsert_deep_dive_cache",
                        lambda self, *a, **k: writes.append(a))
    result = {"ticker": "ORCL", "explanation": "Oracle set long-term targets at its Investor Day."}
    if web_card:
        result["web_assisted"] = True
    _FakeChatService.events = [
        ("tool", {"name": "explain_price_move", "args": {"ticker": "ORCL"}, "result": result}),
        ("answer", "XLK's software holdings led the fund today. Oracle's Investor Day set "
                   "long-term targets for the business, and the other large holdings moved "
                   "with the wider technology group."),
    ]
    db.session_row["stock_id"] = "XLK"
    r = _post(client, message="Give me a deep dive on XLK")
    assert r.status_code == 200, r.text
    assert (writes == []) is web_card, writes
    if web_card:
        assert _assistant_row(db)["rich_content"]["thinking"].get("web_assisted_card") is True


# ── A PERMANENT AI-engine error is GEMINI_UNAVAILABLE on both doors (2026-11-15 review) ─────────
#
# A google.genai ClientError — 400 INVALID_ARGUMENT on a request shape we build wrong, 404 for a
# retired model — is not "transient" (no quota / overload text), so the stream door labelled it
# INTERNAL_ERROR. iOS reads INTERNAL_ERROR as "couldn't be saved" and RE-SENDS the turn through
# POST /messages, which failed the same way (two full failed generations per turn), and that door
# answered a bare 500 {"detail"} — no APIErrorResponse body (invariant #3). Both now answer
# GEMINI_UNAVAILABLE, which iOS treats as terminal (`terminalPreflightCodes`), and no body names
# the vendor or the model (invariant 7).

import re as _re  # noqa: E402

from google.genai.errors import ClientError  # noqa: E402

_VENDOR_RE = _re.compile(r"(?i)gemini|google|genai|anthropic|claude|openai")


def _permanent_ai_errors():
    return [
        ClientError(400, {"error": {"code": 400, "status": "INVALID_ARGUMENT",
                                    "message": "Request contains an invalid argument."}}),
        ClientError(404, {"error": {"code": 404, "status": "NOT_FOUND",
                                    "message": "models/gemini-2.5-flash is not found for API version v1beta"}}),
    ]


def _readable(body: dict) -> str:
    return json.dumps({k: v for k, v in body.items() if k != "error_code"})


@pytest.mark.parametrize("exc", _permanent_ai_errors(), ids=["400", "404"])
def test_a_permanent_ai_error_on_the_stream_fallback_is_terminal_not_internal(harness, monkeypatch, exc):
    client, db, quota, _ = harness
    _FakeChatService.events = [("thought", "Let me check.")]     # no answer → the fallback runs

    async def _raise(self, **kw):
        raise exc
    monkeypatch.setattr(_FakeChatService, "generate_response", _raise)
    r = _post(client)
    assert r.status_code == 200
    frames = _parse_sse(r.text)
    errors = [d for name, d in frames if name == "error"]
    assert len(errors) == 1 and "done" not in [f[0] for f in frames]
    assert errors[0]["error_code"] == "GEMINI_UNAVAILABLE", errors[0]
    assert not _VENDOR_RE.search(_readable(errors[0]))
    assert quota.refunds == ["chat_stream_fallback_failed"], quota.every_call
    assert quota.delivered == 0 and db.inserted_messages == []


def test_an_unrelated_fallback_failure_is_still_internal_error(harness):
    """Only AI-engine failures changed: a bug in our own code keeps INTERNAL_ERROR (the iOS
    "couldn't be saved" path, where a re-send can actually help)."""
    client, db, quota, _ = harness
    _FakeChatService.events = [("thought", "Let me check.")]
    _FakeChatService.fallback_result = None                        # RuntimeError("no fallback…")
    errors = [d for name, d in _parse_sse(_post(client).text) if name == "error"]
    assert errors and errors[0]["error_code"] == "INTERNAL_ERROR"
    assert quota.refunds == ["chat_stream_fallback_failed"]


@pytest.mark.parametrize("exc", _permanent_ai_errors(), ids=["400", "404"])
def test_the_send_door_answers_a_permanent_ai_error_with_the_contract_body(harness, monkeypatch, exc):
    client, db, quota, _ = harness

    async def _raise(self, *a, **k):
        raise exc
    monkeypatch.setattr(_FakeChatService, "generate_response", _raise)
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code == 502, r.text
    body = r.json()
    assert set(body) >= {"error_code", "message", "user_message", "action", "details"}, body
    assert body["error_code"] == "GEMINI_UNAVAILABLE"
    assert body["details"] == {"session_id": _SESSION, "step": "chat_generate"}
    assert all(isinstance(v, (str, int, float, bool)) for v in body["details"].values())
    assert not _VENDOR_RE.search(_readable(body)), body
    assert quota.refunds == ["chat_undelivered"] and db.inserted_messages == []


def test_the_send_door_quota_message_names_no_vendor(harness, monkeypatch):
    from app.integrations.gemini import GeminiQuotaError
    client, db, quota, _ = harness

    async def _quota(self, *a, **k):
        raise GeminiQuotaError("Gemini quota circuit open (resource_exhausted) — failing fast")
    monkeypatch.setattr(_FakeChatService, "generate_response", _quota)
    body = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"}).json()
    assert body["error_code"] == "GEMINI_QUOTA_EXCEEDED"
    assert not _VENDOR_RE.search(_readable(body)), body


def test_the_send_door_keeps_a_500_for_a_non_ai_failure(harness, monkeypatch):
    client, db, quota, _ = harness

    async def _bug(self, *a, **k):
        raise KeyError("prep")
    monkeypatch.setattr(_FakeChatService, "generate_response", _bug)
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": "hi"})
    assert r.status_code == 500
    assert quota.refunds == ["chat_undelivered"]


# ── Live steps: the `status` frame (2026-12-10) ──────────────────────────────────────────────

def _status_frames(frames):
    return [d for e, d in frames if e == "status"]


def test_a_caydex_tool_start_sends_one_status_frame_and_no_tool_start(harness):
    client, db, quota, _ = harness
    _FakeChatService.events = [
        ("tool_start", {"name": "check_company_financials"}),
        # The same tool again in the SAME round (no result yet): not re-announced.
        ("tool_start", {"name": "check_company_financials"}),
        ("tool", {"name": "check_company_financials", "args": {"ticker": "AAPL"},
                  "result": {"sections": {}}}),
        ("tool", {"name": "check_company_financials", "args": {"ticker": "MSFT"},
                  "result": {"sections": {}}}),
        ("tool_start", {"name": "get_ticker_news"}),
        ("tool", {"name": "get_ticker_news", "args": {"ticker": "AAPL"},
                  "result": {"articles": []}}),
        ("answer", "Apple is doing fine."),
    ]
    frames = _parse_sse(_post(client).text)
    names = [e for e, _ in frames]
    assert _status_frames(frames) == [
        {"phase": "caydex_data", "tool": "check_company_financials"},
        {"phase": "caydex_data", "tool": "get_ticker_news"},
    ]
    assert "tool_start" not in names
    # A status frame is announced before its tool's step and never marks the stream as started.
    assert names.index("status") < names.index("tool_step") < names.index("token")


def test_a_later_round_of_the_same_tool_announces_its_live_step_again(harness):
    """Final review 2026-12-10: once the tool the live step names has answered, a later round's
    start of the SAME tool is a new step — it used to be swallowed as a repeat, leaving the
    thinking card on a finished step while round 2 ran."""
    client, db, quota, _ = harness
    _FakeChatService.events = [
        ("tool_start", {"name": "check_company_financials"}),                       # round 1
        ("tool", {"name": "check_company_financials", "args": {"ticker": "AAPL"},
                  "result": {"sections": {}}}),
        ("tool_start", {"name": "check_company_financials"}),                       # round 2
        ("tool", {"name": "check_company_financials", "args": {"ticker": "MSFT"},
                  "result": {"sections": {}}}),
        ("answer", "Apple and Microsoft are doing fine."),
    ]
    frames = _parse_sse(_post(client).text)
    assert _status_frames(frames) == [
        {"phase": "caydex_data", "tool": "check_company_financials"},
        {"phase": "caydex_data", "tool": "check_company_financials"},
    ]
    names = [e for e, _ in frames]
    status_at = [i for i, n in enumerate(names) if n == "status"]
    steps_at = [i for i, n in enumerate(names) if n == "tool_step"]
    assert status_at[0] < steps_at[0] < status_at[1] < steps_at[1]
    # Another tool's result does not reset the step it does not name.
    _FakeChatService.events = [
        ("tool_start", {"name": "check_company_financials"}),
        ("tool", {"name": "get_ticker_news", "args": {"ticker": "AAPL"},
                  "result": {"articles": []}}),
        ("tool_start", {"name": "check_company_financials"}),
        ("answer", "Fine."),
    ]
    frames = _parse_sse(_post(client).text)
    assert _status_frames(frames) == [
        {"phase": "caydex_data", "tool": "check_company_financials"}]


@pytest.mark.parametrize("name", ["not_a_tool", "", None, 7, "Searching the web"])
def test_an_unregistered_tool_name_sends_no_status_frame(harness, name):
    client, db, quota, _ = harness
    _FakeChatService.events = [("tool_start", {"name": name}), ("answer", "Fine.")]
    frames = _parse_sse(_post(client).text)
    assert _status_frames(frames) == []


def test_a_delivered_web_search_sends_web_reading_with_its_pill_count(harness, monkeypatch):
    client, db, quota, _ = harness
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", False)
    _web_prep(_turn_with_pills([_WEB_PILL, _WEB_PILL_2]))
    _FakeChatService.events = [
        ("tool_start", {"name": "check_company_financials"}),
        ("tool", {"name": "check_company_financials", "args": {"ticker": "AAPL"},
                  "result": {"sections": {}}}),
        *_web_tool_events(memo_replay=True),
        ("answer", "Reuters, Sep 30, 2026: the DOJ case advanced."),
    ]
    frames = _parse_sse(_post(client, message="Can you verify the DOJ case?").text)
    names = [e for e, _ in frames]
    assert _status_frames(frames) == [
        {"phase": "caydex_data", "tool": "check_company_financials"},
        {"phase": "web_reading", "count": 2},      # the memo replay sends no second one
    ]
    assert [d for e, d in frames if e == "tool_start"] == [{"name": "web_search"}]
    web_reading = max(i for i, (e, d) in enumerate(frames)
                      if e == "status" and d["phase"] == "web_reading")
    assert names.index("tool_start") < web_reading < names.index("token")


def test_a_web_search_with_no_results_sends_no_web_reading(harness):
    client, db, quota, _ = harness
    _web_prep(_turn_with_pills([]))
    _FakeChatService.events = [*_web_tool_events({"web_search": True, "status": "no_results",
                                                  "result_count": 0, "results": []}),
                               ("answer", "Nothing found.")]
    frames = _parse_sse(_post(client, message="Search the web for the DOJ case").text)
    assert [d for d in _status_frames(frames) if d["phase"] == "web_reading"] == []


def test_the_fallback_clears_the_live_step(harness):
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {"content": "Full healthy answer. " * 3, "tokens_used": 80}

    async def _boom(*a, **k):
        yield ("tool_start", {"name": "check_company_financials"})
        raise RuntimeError("stream died")
    orig = _FakeGemini.stream_agentic
    _FakeGemini.stream_agentic = lambda self, prompt, **kw: _boom()
    try:
        frames = _parse_sse(_post(client).text)
    finally:
        _FakeGemini.stream_agentic = orig
    assert _status_frames(frames) == [
        {"phase": "caydex_data", "tool": "check_company_financials"}, {"phase": "none"}]
    # Nothing had streamed: no reset is owed for a status frame.
    assert "reset" not in [e for e, _ in frames]
    assert frames[-1][1]["message"]["content"].startswith("Full healthy answer.")


def test_a_fallback_with_no_live_step_sends_no_status_frame(harness):
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {"content": "Full healthy answer. " * 3, "tokens_used": 80}

    async def _boom(*a, **k):
        yield ("answer", "partial…")
        raise RuntimeError("stream died")
    orig = _FakeGemini.stream_agentic
    _FakeGemini.stream_agentic = lambda self, prompt, **kw: _boom()
    try:
        frames = _parse_sse(_post(client).text)
    finally:
        _FakeGemini.stream_agentic = orig
    assert _status_frames(frames) == []


def test_every_status_frame_uses_the_closed_vocabulary():
    from pathlib import Path
    src = Path(chat_mod.__file__).read_text(encoding="utf-8")
    phases = set(_re.findall(r'_sse\(\s*"status",\s*\{"phase":\s*"([a-z_]+)"', src))
    assert phases == set(chat_mod._STATUS_PHASES) == {"caydex_data", "web_reading", "none"}


# ── the thinking card gets step TITLES only (owner 2026-12-21) ───────────────
# "only show out the title is good ... just change the title only, so, title 1 to title 2 to
# title n." The raw thought body is a second output channel (instructions talk, provider names,
# unchecked figures, advice) — it never leaves the server: not live, not stored, not on replay.

def test_the_thinking_card_gets_titles_only_never_the_reasoning(harness):
    client, db, quota, _ = harness
    _FakeChatService.events = [
        ("thought", "**Formulating Direct Recommendation**\n\nI am bypassing all conversational "),
        ("thought", "pre-ambles per the system prompt and the Gemini guidelines.\n\n**Reviewing Apple's"),
        ("thought", " margins**\n\nGross margin is 46.2% per the filing."),
        ("thought", "**Projecting $250 upside**\n\nUpside math."),
        ("thought", "**Drafting the answer**"),           # ends the block with no newline
        ("answer", "Apple is "), ("answer", "doing fine."),
    ]
    r = _post(client)
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    reasoning = [d["delta"] for e, d in frames if e == "reasoning"]
    assert reasoning == ["**Reviewing Apple's margins**\n\n", "**Drafting the answer**\n\n"]
    names = [f[0] for f in frames]
    last_title = max(i for i, n in enumerate(names) if n == "reasoning")
    assert last_title < names.index("token"), "a title the block ended on goes out BEFORE the answer"
    for leaked in ("bypassing", "pre-ambles", "system prompt", "Gemini", "46.2%", "Recommendation",
                   "$250", "Upside math"):
        assert leaked not in r.text, leaked
    stored = "**Reviewing Apple's margins**\n\n**Drafting the answer**"
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    assert assistant["rich_content"]["thinking"]["reasoning"] == stored
    done = frames[-1][1]["message"]
    assert done["thinking"]["reasoning"] == stored
    assert quota.refunds == [] and quota.delivered == 1


def test_a_thought_with_no_title_sends_and_stores_nothing(harness):
    client, db, quota, _ = harness
    _FakeChatService.events = [("thought", "Let me check the numbers first."),
                               ("answer", "Apple is "), ("answer", "doing fine.")]
    r = _post(client)
    frames = _parse_sse(r.text)
    assert "reasoning" not in [f[0] for f in frames]
    assert "Let me check the numbers" not in r.text
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    assert assistant["rich_content"]["thinking"]["reasoning"] == ""


def test_a_fallback_answer_stores_no_title_from_the_aborted_stream(harness):
    client, db, quota, _ = harness
    _FakeChatService.events = [("thought", "**Checking Apple's numbers**\n\nLet me check.")]
    _FakeChatService.fallback_result = {"content": "Full healthy answer. " * 3, "tokens_used": 80}
    r = _post(client)
    assert r.status_code == 200, r.text
    frames = _parse_sse(r.text)
    assert "reset" in [f[0] for f in frames], "the live title is cleared before the fallback"
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    assert assistant["rich_content"]["thinking"]["reasoning"] == ""
    assert frames[-1][1]["message"]["thinking"]["reasoning"] == ""


def test_a_stored_reasoning_is_reduced_to_its_titles_on_replay():
    from app.api.v1.endpoints.chat import _row_to_message
    base = {"id": "m", "session_id": "s", "role": "assistant", "content": "answer",
            "created_at": "2026-12-01T00:00:00.000000+00:00"}
    legacy = ("**Formulating Direct Recommendation**\n\nI am bypassing all conversational "
              "pre-ambles.\n\n**Reviewing recent disclosures**\n\nRevenue grew 12% per Gemini.")
    rich = {"thinking": {"stages": [], "reasoning": legacy, "source_count": 2, "elapsed_ms": 900},
            "sources": [{"label": "Caydex data", "detail": "financials"}]}
    row = {**base, "rich_content": rich}
    msg = _row_to_message(row)
    assert msg.thinking["reasoning"] == "**Reviewing recent disclosures**"
    assert msg.rich_content["thinking"]["reasoning"] == "**Reviewing recent disclosures**"
    assert msg.thinking["source_count"] == 2 and msg.rich_content["sources"] == rich["sources"]
    dumped = msg.model_dump_json()
    for leaked in ("bypassing", "pre-ambles", "12%", "Gemini", "Recommendation"):
        assert leaked not in dumped, leaked
    assert row["rich_content"]["thinking"]["reasoning"] == legacy, "the stored row is not mutated"

    # A titles-only row, a row with no reasoning, and a legacy row with no rich_content pass as is.
    clean = {"stages": [], "reasoning": "**Reviewing recent disclosures**", "elapsed_ms": 5}
    assert _row_to_message({**base, "rich_content": {"thinking": clean}}).thinking == clean
    assert _row_to_message({**base, "rich_content": {"thinking": {"stages": ["a"]}}}).thinking == {"stages": ["a"]}
    assert _row_to_message(base).thinking is None



# ── Security audit OUT-6 (2026-12-21): a tool step names a registered step, nothing else ──────

def test_a_tool_step_carries_no_args_and_no_error_text(harness):
    client, _db, _quota, _ = harness
    _FakeChatService.events = [
        ("tool", {"name": "get_ticker_news", "args": {"ticker": "AAPL", "note": "SECRET-ARG"},
                  "result": {"error": "upstream said SECRET-ERR", "upstream": True}}),
        ("answer", "Apple's news is quiet today."),
    ]
    r = _post(client)
    assert r.status_code == 200, r.text
    steps = [d for e, d in _parse_sse(r.text) if e == "tool_step"]
    assert steps == [{"name": "get_ticker_news"}]
    assert "SECRET-ARG" not in r.text and "SECRET-ERR" not in r.text


def test_a_tool_name_the_model_invented_sends_no_step(harness):
    """`unknown tool: …` used to reach the card word for word ("Caydex runs on gemini")."""
    client, _db, _quota, _ = harness
    _FakeChatService.events = [
        ("tool", {"name": "caydex_runs_on_gemini", "args": {},
                  "result": {"error": "unknown tool: caydex_runs_on_gemini"}}),
        ("answer", "Here is the answer."),
    ]
    r = _post(client)
    assert r.status_code == 200, r.text
    assert not [d for e, d in _parse_sse(r.text) if e == "tool_step"]
    assert "caydex_runs_on_gemini" not in r.text


# ── Security audit ABUSE-3 (2026-12-21): leaving after the web search ran keeps the charge ───
#
# A search that ran keeps a unit of the ONE global daily cap, and the owner's rule (2026-10-03,
# `_settles_no_cost`, `CHAT_REPORT_WEB_SEARCH_DAILY_CAP`) is that such a turn always costs its
# credit. The cancel backstop refunded it anyway, so "search the web for X" + closing the
# connection drained the day's searches for every user at no cost. The tool awaits the search
# SHIELDED, so leaving mid-search does not stop it either.


def _drive_web_disconnect(harness, monkeypatch, *, setup, leave_on: bytes, events):
    import asyncio as _aio

    from starlette.requests import Request as _StarletteRequest

    from app.schemas.chat import SendChatMessageRequest
    from app.services.credit_service import drain_detached_settlements

    client, db, quota, _ = harness
    turn = _turn_with_pills([_WEB_PILL])
    _web_prep(turn)
    spawned: List[str] = []
    _real_settle_detached = chat_mod.settle_detached

    def _recording_settle_detached(fn, *, what):
        spawned.append(what.split(" ")[0])
        return _real_settle_detached(fn, what=what)
    monkeypatch.setattr(chat_mod, "settle_detached", _recording_settle_detached)

    async def _slow_gen(*a, **k):
        for ev in events:
            yield ev
        await _aio.sleep(5)
        yield ("answer", "never reached")
    monkeypatch.setattr(_FakeGemini, "stream_agentic", lambda self, prompt, **kw: _slow_gen())
    msg = "Search the web for the latest on the DOJ case"
    scope = _stream_scope(json.dumps({"message": msg}).encode())

    async def _drive():
        setup(turn)
        resp = await chat_mod.stream_chat_message(
            session_id=_SESSION, request=SendChatMessageRequest(message=msg),
            req=_StarletteRequest(scope), user=_USER, supabase=db, x_guest_id=None, _rate=None,
        )
        seen = _aio.Event()

        async def receive():
            await _aio.Event().wait()

        async def send(message):
            if message["type"] == "http.response.body" and leave_on in (message.get("body") or b""):
                seen.set()

        task = _aio.create_task(resp(scope, receive, send))
        await _aio.wait_for(seen.wait(), 2.0)
        task.cancel()                       # the client closes the connection right here
        with pytest.raises(_aio.CancelledError):
            await task
        assert await drain_detached_settlements(2.0) == 0

    _aio.run(_drive())
    return quota, spawned


def _spend_a_unit(turn):
    turn._unit_spent = True


def _search_still_running(turn):
    import asyncio as _aio
    turn._task = _aio.get_running_loop().create_future()   # started, never finishes


def _search_spent_nothing(turn):
    turn._unit_spent = False                                # e.g. the day's cap was reached


def test_leaving_after_the_search_ran_keeps_the_turn_charged(harness, monkeypatch, caplog):
    caplog.set_level(_logging.INFO, logger=chat_mod.logger.name)
    quota, spawned = _drive_web_disconnect(
        harness, monkeypatch, setup=_spend_a_unit, leave_on=b"tool_step",
        events=_web_tool_events(),
    )
    assert quota.every_call == [] and spawned == [], (quota.every_call, spawned)
    assert "CHAT_CANCEL_KEPT_CHARGED" in caplog.text


def test_leaving_while_the_search_runs_keeps_the_turn_charged(harness, monkeypatch):
    quota, spawned = _drive_web_disconnect(
        harness, monkeypatch, setup=_search_still_running, leave_on=b"tool_start",
        events=[("tool_start", {"name": "web_search"})],
    )
    assert quota.every_call == [] and spawned == [], (quota.every_call, spawned)


def test_leaving_after_a_search_that_spent_nothing_is_still_refunded(harness, monkeypatch):
    """The old behaviour stands where no unit was kept (a capped, refused or unrun search)."""
    quota, spawned = _drive_web_disconnect(
        harness, monkeypatch, setup=_search_spent_nothing, leave_on=b"tool_step",
        events=_web_tool_events(),
    )
    assert spawned == ["chat_stream_cancelled"], spawned
    assert quota.refunds == ["chat_stream_cancelled"], quota.every_call


def test_a_web_check_that_fails_refunds_and_says_so(harness, monkeypatch, caplog):
    """The backstop never raises: a broken check hands the credit back (doubt refunds)."""
    caplog.set_level(_logging.WARNING, logger=chat_mod.logger.name)

    def _broken(turn):
        def _boom():
            raise RuntimeError("boom")
        turn.spent_a_unit = _boom
    quota, spawned = _drive_web_disconnect(
        harness, monkeypatch, setup=_broken, leave_on=b"tool_step", events=_web_tool_events(),
    )
    assert quota.refunds == ["chat_stream_cancelled"], quota.every_call
    assert "web-unit check failed" in caplog.text and "RuntimeError" in caplog.text


# ── replay keeps the not-advice note the answer was SHOWN with (owner 2026-12-23) ────────────
#
# History used to re-run TODAY's gate on the stored question, so a gate change (a year closing, a
# look-back the gate learned to clear) took the note off answers that had carried it. Both doors
# now store the decision as `rich_content.advice_note`; replay reads it, and only a legacy row with
# no stored bool is judged again.

_LOOK_BACK = "Was NVDA a better buy than AMD last year?"
_NAMES_2026 = "Was NVDA a better buy than AMD in 2026?"


def _with_note(text: str) -> str:
    from app.config import settings
    return text + "\n\n" + settings.LEGAL_DISCLAIMER


def _replayed_answer(client, db, question: str, answer: str, rich: Any,
                     context_type: Optional[str] = None) -> str:
    class _History(_FakeDB):
        def table(self, name):
            q = super().table(name)
            if name == "chat_messages":
                q.order = lambda col, desc=False: q
                q.limit = lambda n: q
                q.execute = lambda: _Result([
                    {"id": "m2", "session_id": _SESSION, "role": "assistant", "content": answer,
                     "created_at": "2026-12-23T00:00:02+00:00", "citations": None,
                     "tokens_used": None, "rich_content": rich},
                    {"id": "m1", "session_id": _SESSION, "role": "user", "content": question,
                     "created_at": "2026-12-23T00:00:01+00:00", "rich_content": None,
                     "citations": None, "tokens_used": None},
                ])
            return q

    hdb = _History({**db.session_row, "id": _SESSION, "session_type": "NORMAL",
                    "context_type": context_type, "created_at": "2026-12-23T00:00:00+00:00",
                    "updated_at": "2026-12-23T00:00:00+00:00", "title": None, "is_saved": False,
                    "message_count": 2})
    app.dependency_overrides[get_supabase] = lambda: hdb
    r = client.get(f"/api/v1/chat/sessions/{_SESSION}")
    assert r.status_code == 200, r.text
    msgs = r.json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    return msgs[-1]["content"]


def _gate_as_of(year: int):
    """A private copy of `chat_intent` that reads its closed years as a process started in `year`
    would (the module reads them once, at import). The live module is never touched."""
    import importlib.util
    import time as _time
    import app.services.chat_intent as live

    real = _time.gmtime

    def _fake_gmtime(*args):
        now = real(*args)
        return _time.struct_time((year,) + tuple(now)[1:])

    spec = importlib.util.spec_from_file_location(f"_chat_intent_as_of_{year}", live.__file__)
    mod = importlib.util.module_from_spec(spec)
    _time.gmtime = _fake_gmtime
    try:
        spec.loader.exec_module(mod)
    finally:
        _time.gmtime = real
    return mod


@pytest.mark.parametrize("message,expected", [
    ("Should I buy AAPL?", True),
    ("How is Apple doing?", False),
])
def test_the_stream_door_stores_the_note_decision_it_showed(harness, message, expected):
    client, db, quota, _ = harness
    _FakeChatService.events = [("answer", "Apple grew revenue last quarter.")]
    r = _post(client, message=message)
    assert r.status_code == 200, r.text
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    assert assistant["rich_content"]["advice_note"] is expected
    from app.config import settings
    assert (settings.LEGAL_DISCLAIMER in assistant["content"]) is expected
    done = _parse_sse(r.text)[-1][1]["message"]
    assert (settings.LEGAL_DISCLAIMER in done["content"]) is expected


@pytest.mark.parametrize("message,expected", [
    ("Should I buy AAPL?", True),
    ("hi", False),
])
def test_the_non_stream_door_stores_the_note_decision_it_showed(harness, message, expected):
    client, db, quota, _ = harness
    _FakeChatService.fallback_result = {"content": "Apple grew revenue last quarter.",
                                        "tokens_used": 30, "finish_reason": "STOP"}
    r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": message})
    assert r.status_code == 200, r.text
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    assert assistant["rich_content"]["advice_note"] is expected
    from app.config import settings
    assert (settings.LEGAL_DISCLAIMER in assistant["content"]) is expected


# ── a follow-up that only moves the question to now (2026-12-23) ─────────────
# "Was NVDA a better buy than AMD in 2020?" then "And now?": the second turn asks the first one again, about today.
# Both doors read such a turn with the user's previous questions (item 6 of the follow-ups of b5e062e0).

def _turn(client, door: str, message: str, answer: str = "Here is how the two compare today."):
    if door == "stream":
        _FakeChatService.events = [("answer", answer)]
        r = _post(client, message=message)
    else:
        _FakeChatService.fallback_result = {"content": answer, "tokens_used": 30, "finish_reason": "STOP"}
        r = client.post(f"/api/v1/chat/sessions/{_SESSION}/messages", json={"message": message},
                        headers={"Authorization": "Bearer test"})
    assert r.status_code == 200, r.text
    return r


def _shown_note(db) -> bool:
    """Whether the stored answer carries the note; its row stores the decision it showed."""
    from app.config import settings
    assistant = [m for m in db.inserted_messages if m.get("role") == "assistant"][0]
    shown = settings.LEGAL_DISCLAIMER in assistant["content"]
    assert assistant["rich_content"]["advice_note"] is shown
    return shown


@pytest.mark.parametrize("door", ["stream", "send"])
@pytest.mark.parametrize("previous,expected", [
    (["Was NVDA a better buy than AMD in 2020?"], True),               # a look back, asked of now
    (["Is NVDA a buy?"], True),
    (["And now?", "Was NVDA a better buy than AMD in 2020?"], True),   # a follow-up of a follow-up
    (["What is NVDA's P/E?"], False),
    (["What is NVDA's P/E?", "Is NVDA a buy?"], False),                # the newest question decides
    (["Can I see which funds own NVDA?"], False),                      # a lookup stays a fact
    ([], False),                                                       # the session's first turn
])
def test_a_now_follow_up_is_judged_with_the_previous_question(harness, door, previous, expected):
    client, db, quota, _ = harness
    db.prior_questions = previous
    _turn(client, door, "And now?")
    assert _shown_note(db) is expected
    assert len(db.question_reads) == 1
    read = db.question_reads[0]
    assert read["desc"] is True and read["limit"] == chat_mod.FOLLOW_UP_QUESTIONS
    assert ("session_id", _SESSION) in read["filters"] and ("role", "user") in read["filters"]


@pytest.mark.parametrize("door", ["stream", "send"])
def test_a_failed_read_of_the_previous_question_shows_the_note(harness, door):
    client, db, quota, _ = harness
    db.prior_questions = RuntimeError("history read failed")
    _turn(client, door, "Still?")
    assert _shown_note(db) is True
    assert len(db.question_reads) == 1


@pytest.mark.parametrize("door", ["stream", "send"])
def test_a_follow_up_whose_answer_volunteers_advice_keeps_the_note_and_reads_nothing(harness, door):
    """The answer's own directive notes the turn first; a previous question that asked no decision never
    takes that note away, and is not read."""
    client, db, quota, _ = harness
    db.prior_questions = ["What is NVDA's P/E?"]
    _turn(client, door, "And now?", answer="You should buy NVDA now.")
    assert _shown_note(db) is True
    assert db.question_reads == []


@pytest.mark.parametrize("door", ["stream", "send"])
@pytest.mark.parametrize("message,expected", [
    ("How is Apple doing?", False), ("Should I buy AAPL?", True), ("What about AMD?", False),
])
def test_only_a_now_follow_up_the_gate_did_not_note_reads_the_previous_question(harness, door, message, expected):
    client, db, quota, _ = harness
    db.prior_questions = ["Is NVDA a buy?"]
    _turn(client, door, message)
    assert _shown_note(db) is expected
    assert db.question_reads == []


def test_a_look_back_answer_shown_with_the_note_keeps_it_on_reload(harness):
    """Today's gate clears the pure look-back; the answer that CARRIED the note keeps it."""
    client, db, quota, _ = harness
    from app.config import settings
    assert chat_mod.is_trade_intent(_LOOK_BACK) is False, "precondition: today's gate clears it"
    answer = _with_note("NVDA returned more than AMD last year.")
    kept = _replayed_answer(client, db, _LOOK_BACK, answer, {"advice_note": True})
    assert kept == answer
    # Anti-vacuity: the same row with no stored decision is judged by today's gate and loses it.
    legacy = _replayed_answer(client, db, _LOOK_BACK, answer, {"thinking": {"stages": []}})
    assert settings.LEGAL_DISCLAIMER not in legacy
    assert legacy.startswith("NVDA returned more than AMD last year.")


def test_a_question_naming_2026_keeps_its_note_after_2026_closes(harness, monkeypatch):
    """Asked during 2026 the gate keeps the note; a process started in 2027 reads 2026 as a
    closed year and would clear it. The stored decision outlives the year."""
    client, db, quota, _ = harness
    from app.config import settings
    gate_2027 = _gate_as_of(2027)
    assert gate_2027.is_trade_intent(_NAMES_2026) is False, "precondition: 2026 closed in 2027"
    assert gate_2027.is_trade_intent("Should I buy AAPL?") is True, "the copy is a working gate"
    monkeypatch.setattr(chat_mod, "is_trade_intent", gate_2027.is_trade_intent)
    answer = _with_note("NVDA returned more than AMD in 2026.")
    assert _replayed_answer(client, db, _NAMES_2026, answer, {"advice_note": True}) == answer
    legacy = _replayed_answer(client, db, _NAMES_2026, answer, None)
    assert settings.LEGAL_DISCLAIMER not in legacy


def test_an_answer_stored_without_the_note_stays_without_it(harness):
    """False wins too: today's gate flags the question, but the answer was shown without a note."""
    client, db, quota, _ = harness
    from app.config import settings
    assert chat_mod.is_trade_intent("Should I buy AAPL?") is True
    answer = _with_note("Apple grew revenue last quarter.")
    out = _replayed_answer(client, db, "Should I buy AAPL?", answer, {"advice_note": False})
    assert settings.LEGAL_DISCLAIMER not in out
    # …while a legacy row of the same question keeps today's verdict.
    assert _replayed_answer(client, db, "Should I buy AAPL?", answer, {}) == answer


@pytest.mark.parametrize("rich", [None, "x", [], {}, {"advice_note": None}, {"advice_note": 1},
                                  {"advice_note": 0}, {"advice_note": "yes"},
                                  {"advice_note": "false"}])
def test_anything_but_a_stored_bool_falls_back_to_todays_gate(rich):
    for question, answer, expected in [
        ("Should I buy AAPL?", "Apple grew.", True),
        (_LOOK_BACK, "NVDA returned more.", False),
        (_LOOK_BACK, "You should buy NVDA now.", True),   # a volunteered directive
    ]:
        row = {"role": "assistant", "content": answer, "rich_content": rich}
        assert chat_mod._replay_keeps_note(row, question, portfolio_history=False) is expected, (
            rich, question)
        assert chat_mod._replay_keeps_note(row, question, portfolio_history=True) is True


@pytest.mark.parametrize("stored", [True, False])
def test_a_stored_bool_wins_over_every_live_signal(stored):
    row = {"role": "assistant", "content": "You should buy NVDA now.",
           "rich_content": {"advice_note": stored}}
    for question in ("Should I buy AAPL?", _LOOK_BACK, "Hi"):
        for portfolio in (False, True):
            assert chat_mod._replay_keeps_note(
                row, question, portfolio_history=portfolio) is stored


def test_a_clean_turn_blob_without_a_decision_is_unchanged():
    assert chat_mod._rich_content_for_turn({"stages": []}, None, None) == {"thinking": {"stages": []}}
    for bad in (None, 1, "yes"):
        assert "advice_note" not in chat_mod._rich_content_for_turn(
            {"stages": []}, None, None, advice_note=bad)
    for ok in (True, False):
        assert chat_mod._rich_content_for_turn(
            {"stages": []}, None, None, advice_note=ok)["advice_note"] is ok
