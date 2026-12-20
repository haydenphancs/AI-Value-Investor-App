"""Tool-result handling in the Gemini client: structural truncation, the guarded handler
runner, and the thinking budget on the tool-chat factory (2026-09-11).

WHY
---
Three call sites fed tool results back to the model with three different hard cuts —
`json.dumps(result)[:8000]` (stream_agentic), `[:5000]` (the research loop) and no cut at
all (generate_with_tools) — so an oversized result arrived as syntactically broken JSON
with no marker. And `generate_with_tools` ran the tool handlers INSIDE its `@async_retry`
body: an `FMPRateLimitException` ("rate limit" in its message) was classified as a Gemini
QUOTA error, retried on the quota ladder, and counted toward the process-wide circuit
breaker. `create_tool_chat` — the deep-research loop's factory — had no thinking knob at
all while every other report stage was capped.

No network: fakes for the SDK and the handlers.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.config import settings
from app.integrations import gemini as gem
from app.integrations.gemini import (
    GeminiClient, _TTLCache, _run_tool_handler, truncate_tool_result,
)


# ── truncate_tool_result ──────────────────────────────────────────────────────


def _size(v) -> int:
    return len(json.dumps(v, default=str))


def test_small_results_pass_through_untouched():
    r = {"ticker": "AAPL", "price": 1.0, "rows": [1, 2, 3]}
    assert truncate_tool_result(r, budget=500) is r


def test_oversized_result_is_pruned_structurally_and_marked():
    big = {"ticker": "AAPL", "headlines": [{"title": "x" * 300, "body": "y" * 800} for _ in range(60)]}
    out = truncate_tool_result(big, budget=4000)
    assert _size(out) <= 4000
    assert out["_truncated"] is True and out["_dropped"] > 0
    assert out["ticker"] == "AAPL", "scalar fields survive pruning"
    assert 0 < len(out["headlines"]) < 60, "list tails are dropped, not the whole list"
    json.loads(json.dumps(out))  # still valid JSON — the point of pruning over slicing


def test_a_single_huge_scalar_is_wrapped_not_cut():
    out = truncate_tool_result({"text": "z" * 50_000}, budget=1000)
    assert _size(out) <= 1000
    assert out["_truncated"] is True
    json.loads(json.dumps(out))


def test_non_dict_shapes_never_raise():
    assert truncate_tool_result(["a"] * 10_000, budget=200)["_truncated"] is True
    assert truncate_tool_result("s" * 10_000, budget=200)["_truncated"] is True
    assert truncate_tool_result(None, budget=10) is None


def test_the_budget_defaults_to_the_setting(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_TOOL_RESULT_MAX_CHARS", 300)
    out = truncate_tool_result({"rows": list(range(500))})
    assert _size(out) <= 300 and out["_truncated"] is True


# ── _run_tool_handler ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_raising_handler_becomes_an_error_result_not_an_exception():
    from app.integrations.fmp import FMPRateLimitException

    async def boom(args):
        raise FMPRateLimitException("FMP rate limit hit on /quote")

    out = await _run_tool_handler("get_stock_chart_data", boom, {"ticker": "AAPL"})
    assert out["tool"] == "get_stock_chart_data"
    # The model repeats what it is handed: never our vendor's name or the exception class.
    assert out["error"] and "FMP" not in out["error"] and "Exception" not in out["error"]
    assert out["upstream"] is True, "a raising handler is OUR failure — refundable"


@pytest.mark.asyncio
async def test_a_slow_handler_times_out_with_an_explicit_marker(monkeypatch):
    """A tool with no per-tool ceiling runs under the default `CHAT_TOOL_TIMEOUT_SECONDS`."""
    monkeypatch.setattr(settings, "CHAT_TOOL_TIMEOUT_SECONDS", 0.05)

    async def slow(args):
        await asyncio.sleep(1.0)
        return {"never": True}

    out = await _run_tool_handler("get_ticker_news", slow, {"ticker": "AAPL"})
    assert out == {"error": "timed_out", "tool": "get_ticker_news", "timeout_seconds": 0.05,
                   "upstream": True}


@pytest.mark.asyncio
async def test_long_running_market_tools_are_not_cut_at_the_default_ceiling(monkeypatch):
    """The market tools sweep several cached services and may fetch the news feed on a
    miss, so they carry their own ceilings and the 8 s default must not reach them.
    (`explain_price_move` had >= 60 s while it could escalate to a grounded Google search;
    that tier was retired 2026-10-02, and its ceiling came down to the snapshot's.)"""
    from app.integrations.gemini import _TOOL_TIMEOUTS

    monkeypatch.setattr(settings, "CHAT_TOOL_TIMEOUT_SECONDS", 0.01)
    assert _TOOL_TIMEOUTS["explain_price_move"] >= 30.0
    assert _TOOL_TIMEOUTS["get_market_snapshot"] >= 30.0

    async def slower_than_default(args):
        await asyncio.sleep(0.05)      # past the 0.01 s default, far under its own ceiling
        return {"paid": True}

    out = await _run_tool_handler("explain_price_move", slower_than_default, {"ticker": "AAPL"})
    assert out == {"paid": True}


@pytest.mark.asyncio
async def test_an_unknown_tool_is_an_error_result():
    out = await _run_tool_handler("ghost", None, {})
    assert out == {"error": "unknown tool: ghost"}


# ── generate_with_tools: a tool failure must not trip the quota breaker ───────


class _Part:
    def __init__(self, fc=None, text=None):
        self.function_call = fc
        self.text = text
        self.thought = False


class _FC:
    def __init__(self, name, args):
        self.name = name
        self.args = args


class _Content:
    def __init__(self, parts):
        self.parts = parts


class _Cand:
    def __init__(self, parts):
        self.content = _Content(parts)
        self.finish_reason = None


class _Resp:
    def __init__(self, parts):
        self.candidates = [_Cand(parts)]
        self.usage_metadata = None


def _client(responses):
    calls: list = []

    class _Models:
        async def generate_content(self, **kwargs):
            calls.append(kwargs)
            await asyncio.sleep(0)
            return responses.pop(0)

    client = GeminiClient.__new__(GeminiClient)
    client.model_name = "gemini-2.5-flash"
    client._temperature = 0.7
    client._max_tokens = 8192
    client._response_cache = _TTLCache(max_size=8, ttl_seconds=60)
    client._embedding_cache = _TTLCache(max_size=8, ttl_seconds=60)

    class _Aio:
        models = _Models()

    class _C:
        aio = _Aio()

    client._client = _C()
    return client, calls


@pytest.mark.asyncio
async def test_a_tool_that_raises_a_rate_limit_is_not_retried_and_does_not_touch_the_breaker():
    from app.integrations.fmp import FMPRateLimitException

    gem._quota_circuit.reset()
    first = _Resp([_Part(fc=_FC("get_stock_chart_data", {"ticker": "AAPL"}))])
    follow = _Resp([_Part(text="Here is the answer.")])
    client, calls = _client([first, follow])

    async def boom(args):
        raise FMPRateLimitException("FMP rate limit hit on /quote")

    out = await client.generate_with_tools(
        prompt="p", tools=[], tool_handlers={"get_stock_chart_data": boom},
    )
    assert out["text"] == "Here is the answer."
    assert len(calls) == 2, "one model call + one follow-up — NO quota-ladder retry"
    assert gem._quota_circuit._consecutive == 0, "an FMP failure is not a Gemini quota error"
    # The model still received one function_response per call, carrying the error.
    sent = calls[1]["contents"][-1].parts[0].function_response.response["result"]
    assert sent["error"] and "FMP" not in sent["error"]
    assert out["tool_results"] == [], "an error result is not a widget payload"


# ── create_tool_chat: the deep-research loop's thinking budget ────────────────


def test_create_tool_chat_forwards_the_thinking_budget():
    seen: list = []

    class _Chats:
        def create(self, *, model, config):
            seen.append(config)
            return object()

    client = GeminiClient.__new__(GeminiClient)
    client.model_name = "gemini-2.5-flash"

    class _Aio:
        chats = _Chats()

    class _C:
        aio = _Aio()

    client._client = _C()
    client.create_tool_chat("sys", [], thinking_budget=0)
    client.create_tool_chat("sys", [], thinking_budget=None)
    # gemini-2.5-flash refuses 0 after the 2026-12-01 reroute, so 0 ("off") goes out as 1.
    assert seen[0].thinking_config is not None and seen[0].thinking_config.thinking_budget == gem._BUDGET_OFF_ON_REFUSING_MODELS
    assert seen[1].thinking_config is None, "None must attach NO thinking_config (byte-identical to pre-cap)"


@pytest.mark.asyncio
async def test_the_research_loop_passes_its_own_budget(monkeypatch):
    """The loop is up to five calls per deep report and had no budget at all."""
    from app.services.agents.narrative_prompts import agentic_thinking_budget
    from app.services.agents.persona_config import get_persona_config
    from app.services.agents.research_agent import ResearchAgent

    monkeypatch.setattr(settings, "REPORT_AGENTIC_THINKING_BUDGET", 0)
    seen: dict = {}

    class _Chat:
        async def send_message(self, msg):
            return _Resp([_Part(text="findings")])

    class _Gem:
        model_name = "gemini-2.5-flash"

        def create_tool_chat(self, **kwargs):
            seen.update(kwargs)
            return _Chat()

    agent = ResearchAgent.__new__(ResearchAgent)
    agent.gemini = _Gem()
    agent.fmp = object()
    agent.persona = get_persona_config("warren_buffett")

    class _Out:
        ticker = "AAPL"
        profile = {"companyName": "Apple Inc."}
        signal_of_confidence = None

    text = await agent._agentic_research(_Out(), "EVIDENCE")
    assert text == "findings"
    assert seen["thinking_budget"] == agentic_thinking_budget() == 0

    monkeypatch.setattr(settings, "REPORT_AGENTIC_THINKING_BUDGET", -1)
    assert agentic_thinking_budget() is None, "negative restores the model default"


# ── 2026-09-16: the retry wraps ONE model call, and a second-round function call is answered ──

def _client_raising(script):
    """Like `_client`, but a popped Exception instance is RAISED by the fake model."""
    calls: list = []

    class _Models:
        async def generate_content(self, **kwargs):
            calls.append(kwargs)
            await asyncio.sleep(0)
            item = script.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    client = GeminiClient.__new__(GeminiClient)
    client.model_name = "gemini-2.5-flash"
    client._temperature = 0.7
    client._max_tokens = 8192
    client._response_cache = _TTLCache(max_size=8, ttl_seconds=60)
    client._embedding_cache = _TTLCache(max_size=8, ttl_seconds=60)

    class _Aio:
        models = _Models()

    class _C:
        aio = _Aio()

    client._client = _C()
    return client, calls


@pytest.mark.asyncio
async def test_a_failed_follow_up_is_retried_without_re_running_the_tool_handlers(monkeypatch):
    """The decorator used to wrap the whole method: a generic follow-up failure re-entered at
    the top, paid the first call again and re-ran every handler — `explain_price_move`
    claiming a second paid web-search unit. Now only the failed CALL is retried."""
    gem._quota_circuit.reset()
    monkeypatch.setattr(gem.asyncio, "sleep", _instant_sleep())
    first = _Resp([_Part(fc=_FC("get_stock_chart_data", {"ticker": "AAPL"}))])
    follow = _Resp([_Part(text="Here is the answer.")])
    client, calls = _client_raising([first, RuntimeError("503 mid-flight"), follow])
    ran = {"n": 0}

    async def handler(args):
        ran["n"] += 1
        return {"widget_type": "stock_chart", "ticker": "AAPL"}

    out = await client.generate_with_tools(prompt="p", tools=[], tool_handlers={"get_stock_chart_data": handler})
    assert out["text"] == "Here is the answer."
    assert ran["n"] == 1, "the tool handler ran again on the retry"
    assert len(calls) == 3           # first, failed follow-up, retried follow-up
    assert len(out["tool_results"]) == 1


@pytest.mark.asyncio
async def test_a_failed_first_call_is_retried_before_any_handler_runs(monkeypatch):
    gem._quota_circuit.reset()
    monkeypatch.setattr(gem.asyncio, "sleep", _instant_sleep())
    first = _Resp([_Part(fc=_FC("get_stock_chart_data", {"ticker": "AAPL"}))])
    follow = _Resp([_Part(text="ok")])
    client, calls = _client_raising([RuntimeError("boom"), first, follow])
    ran = {"n": 0}

    async def handler(args):
        ran["n"] += 1
        return {"x": 1}
    out = await client.generate_with_tools(prompt="p", tools=[], tool_handlers={"get_stock_chart_data": handler})
    assert out["text"] == "ok" and ran["n"] == 1 and len(calls) == 3


@pytest.mark.asyncio
async def test_a_follow_up_that_fails_twice_raises_without_a_third_handler_run(monkeypatch):
    gem._quota_circuit.reset()
    monkeypatch.setattr(gem.asyncio, "sleep", _instant_sleep())
    first = _Resp([_Part(fc=_FC("get_stock_chart_data", {"ticker": "AAPL"}))])
    client, calls = _client_raising([first, RuntimeError("a"), RuntimeError("b")])
    ran = {"n": 0}

    async def handler(args):
        ran["n"] += 1
        return {"x": 1}
    with pytest.raises(RuntimeError):
        await client.generate_with_tools(prompt="p", tools=[], tool_handlers={"get_stock_chart_data": handler})
    assert ran["n"] == 1 and len(calls) == 3


@pytest.mark.asyncio
async def test_a_second_round_function_call_is_answered_with_a_tool_less_final_round():
    """The follow-up is made with the same config that still declares the tools, so the
    model may ask for ANOTHER tool. `_response_text` skips function-call parts → "" → the
    non-stream door answered GEMINI_UNAVAILABLE and refunded a turn that had real tool data.
    One more round with no tools now produces the answer."""
    gem._quota_circuit.reset()
    first = _Resp([_Part(fc=_FC("get_stock_chart_data", {"ticker": "AAPL"}))])
    second_call = _Resp([_Part(fc=_FC("get_ticker_news", {"ticker": "AAPL"}))])
    final = _Resp([_Part(text="AAPL rose 2% on strong iPhone demand.")])
    client, calls = _client_raising([first, second_call, final])

    async def handler(args):
        return {"widget_type": "stock_chart", "ticker": "AAPL"}
    out = await client.generate_with_tools(prompt="p", tools=[], tool_handlers={"get_stock_chart_data": handler})
    assert out["text"] == "AAPL rose 2% on strong iPhone demand."
    assert len(calls) == 3
    # The final round declares NO tools.
    assert getattr(calls[2]["config"], "tools", None) in (None, [])
    assert len(out["tool_results"]) == 1


def _instant_sleep():
    async def _s(secs):
        return None
    return _s


# ── report chat's web_search (2026-10-02) ─────────────────────────────────────


def test_web_search_has_a_brave_sized_ceiling():
    """Two budget-claim RPCs + Brave's hard bound (timeout + 2 s) must fit under the ceiling, or
    a search that will be billed is reported `timed_out`; and the ceiling stays far under the
    turn budget. The literal key must equal the registry's tool name."""
    from app.config import Settings
    from app.integrations.gemini import _TOOL_TIMEOUTS
    from app.services.agents.chat_tools import WEB_SEARCH_TOOL

    assert WEB_SEARCH_TOOL in _TOOL_TIMEOUTS
    brave_default = Settings.model_fields["BRAVE_SEARCH_TIMEOUT_SECONDS"].default
    assert brave_default + 4 <= _TOOL_TIMEOUTS[WEB_SEARCH_TOOL] <= 15
    assert WEB_SEARCH_TOOL in gem._REDACTED_ARG_TOOLS


@pytest.mark.asyncio
async def test_web_search_args_never_reach_the_timeout_log(monkeypatch, caplog):
    monkeypatch.setitem(gem._TOOL_TIMEOUTS, "web_search", 0.01)

    async def slow(args):
        await asyncio.sleep(1)
        return {}

    with caplog.at_level("WARNING", logger=gem.__name__):
        out = await _run_tool_handler("web_search", slow, {"query": "SECRETQUERY about my portfolio"})
    assert out["error"] == "timed_out"
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "timed out" in text and "SECRETQUERY" not in text and "<30 chars>" in text


@pytest.mark.asyncio
async def test_web_search_args_never_reach_the_invocation_log(caplog):
    gem._quota_circuit.reset()
    first = _Resp([_Part(fc=_FC("web_search", {"query": "SECRETQUERY lawsuit", "recency": "week"})),
                   _Part(fc=_FC("get_ticker_news", {"ticker": "AAPL"}))])
    follow = _Resp([_Part(text="Answer.")])
    client, _ = _client([first, follow])

    async def ok(args):
        return {"ok": True}

    with caplog.at_level("INFO", logger=gem.__name__):
        await client.generate_with_tools(prompt="p", tools=[],
                                         tool_handlers={"web_search": ok, "get_ticker_news": ok})
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "SECRETQUERY" not in text and "'web_search'" in text
    assert "AAPL" in text, "other tools keep their args in the log (anti-vacuity)"


@pytest.mark.parametrize("args,expected", [
    ({"query": "abc", "recency": "week"}, {"query": "<3 chars>", "recency": "<4 chars>"}),
    ("raw string", {"redacted": "str"}),
    (None, {"redacted": "NoneType"}),
])
def test_loggable_args_shape(args, expected):
    assert gem._loggable_tool_args("web_search", args) == expected
    assert gem._loggable_tool_args("get_ticker_news", {"ticker": "AAPL"}) == {"ticker": "AAPL"}


# ── stream_agentic: the `tool_start` event ────────────────────────────────────


class _StreamChunk:
    def __init__(self, *parts):
        self.candidates = [_Cand(list(parts))]
        self.usage_metadata = None


def _stream_client(rounds):
    sent: list = []

    class _Chat:
        async def send_message_stream(self, message):
            sent.append(message)
            chunks = rounds.pop(0)

            async def _gen():
                for c in chunks:
                    yield c
            return _gen()

    class _Chats:
        def create(self, **kw):
            return _Chat()

    class _Aio:
        chats = _Chats()

    class _C:
        aio = _Aio()

    client = GeminiClient.__new__(GeminiClient)
    client.model_name = "gemini-2.5-flash"
    client._temperature = 0.7
    client._max_tokens = 8192
    client._client = _C()
    return client, sent


@pytest.mark.asyncio
async def test_stream_agentic_announces_a_tool_before_its_handler_runs():
    gem._quota_circuit.reset()
    order: list = []
    fc = _FC("web_search", {"query": "Apple DOJ"})
    client, _ = _stream_client([
        [_StreamChunk(_Part(fc=fc), _Part(fc=_FC("ghost", {})))],     # a real tool + an unknown one
        [_StreamChunk(_Part(fc=fc))],                                    # the SAME call again → memo
        [_StreamChunk(_Part(text="Done."))],
    ])

    async def handler(args):
        order.append("handler")
        return {"web_search": True, "status": "ok"}

    events = []
    async for kind, payload in client.stream_agentic("p", tools=[], tool_handlers={"web_search": handler},
                                                     max_rounds=4):
        events.append((kind, payload))
        if kind == "tool_start":
            order.append("tool_start")
    kinds = [k for k, _ in events]
    # Announced once, BEFORE the one real run; never for the unknown tool or the memoized replay.
    assert order == ["tool_start", "handler"]
    assert kinds.count("tool_start") == 1 and kinds.count("tool") == 3
    assert events[kinds.index("tool_start")][1] == {"name": "web_search"}
    assert kinds.index("tool_start") < kinds.index("tool")


# ── force_first_tool: an explicit "search the web" ask MUST search in round 1 ─
#
# Prod 2026-10-03: the prompt rule alone lost — under the routed sentiment lens, and whenever the
# question said "news", the model took the headlines tool (a probe: 0/6 under the lens, 1/6 under
# the general one). The gate already decided the search runs, so round 1 is sent with function
# calling mode ANY restricted to that one tool; every later round runs on the ordinary config.


def _forced_names(cfg):
    tc = getattr(cfg, "tool_config", None)
    fcc = getattr(tc, "function_calling_config", None) if tc is not None else None
    if fcc is None:
        return None
    return (str(fcc.mode), list(fcc.allowed_function_names or []))


def _declared_names(cfg) -> set:
    return {fd.name for t in (getattr(cfg, "tools", None) or []) for fd in (t.function_declarations or [])}


def _real_tools():
    from app.services.agents.chat_tools import build_chat_tool_declarations
    tools = build_chat_tool_declarations("STOCK", web_search=True)
    assert "web_search" in {fd.name for t in tools for fd in (t.function_declarations or [])}
    return tools


def test_forced_tool_config_is_a_full_copy_with_mode_any_on_that_one_name():
    """A per-message config REPLACES the chat's (google-genai `chats.py`: `config if config else
    self._config`), so a forced copy that dropped the declarations or the manual-FC flag would send
    `allowedFunctionNames` with no tools — every web turn rejected, the suite green (review LOW)."""
    from google.genai import types

    async def h(args):
        return {}

    base = GeminiClient.__new__(GeminiClient)
    base._temperature = 0.7
    base._max_tokens = 8192
    cfg = base._config(system_instruction="SYS", tools=_real_tools(), max_output_tokens=777,
                       thinking_config=gem._stream_thinking_config(256, model="gemini-2.5-flash"))
    cfg.automatic_function_calling = types.AutomaticFunctionCallingConfig(disable=True)
    forced = gem._forced_tool_config(cfg, "web_search", {"web_search": h})
    assert forced is not cfg
    mode, names = _forced_names(forced)
    assert mode.endswith("ANY") and names == ["web_search"]
    assert _declared_names(forced) == _declared_names(cfg) and "web_search" in _declared_names(forced)
    assert forced.automatic_function_calling.disable is True
    assert forced.temperature == cfg.temperature == 0.7
    assert forced.system_instruction == "SYS" and forced.max_output_tokens == 777
    assert forced.thinking_config.thinking_budget == 256 and forced.thinking_config.include_thoughts
    assert getattr(cfg, "tool_config", None) is None, "the ordinary config is never mutated"
    assert isinstance(forced.tool_config, types.ToolConfig)


@pytest.mark.parametrize("name,handlers", [
    (None, {"web_search": object()}),
    ("", {"web_search": object()}),
    ("web_search", {}),                       # declared nowhere → forcing would end in an error result
    ("web_search", {"web_search": None}),
])
def test_nothing_is_forced_without_a_name_or_a_handler(name, handlers):
    cfg = object()
    assert gem._forced_tool_config(cfg, name, handlers) is None


def _recording_stream_client(rounds):
    configs: list = []

    class _Chat:
        async def send_message_stream(self, message, **kw):
            configs.append(kw.get("config"))
            chunks = rounds.pop(0)

            async def _gen():
                for c in chunks:
                    yield c
            return _gen()

    class _Chats:
        def create(self, **kw):
            return _Chat()

    class _Aio:
        chats = _Chats()

    class _C:
        aio = _Aio()

    client = GeminiClient.__new__(GeminiClient)
    client.model_name = "gemini-2.5-flash"
    client._temperature = 0.7
    client._max_tokens = 8192
    client._client = _C()
    return client, configs


@pytest.mark.asyncio
async def test_stream_agentic_forces_only_the_first_round():
    gem._quota_circuit.reset()
    client, configs = _recording_stream_client([
        [_StreamChunk(_Part(fc=_FC("web_search", {"query": "MSFT news"})))],
        [_StreamChunk(_Part(fc=_FC("get_ticker_news", {"ticker": "MSFT"})))],
        [_StreamChunk(_Part(text="Done."))],
    ])

    async def h(args):
        return {"ok": True}

    events = [e async for e in client.stream_agentic(
        "p", tools=_real_tools(), tool_handlers={"web_search": h, "get_ticker_news": h},
        max_rounds=4, force_first_tool="web_search",
    )]
    assert [p["name"] for k, p in events if k == "tool"] == ["web_search", "get_ticker_news"]
    assert len(configs) == 3
    mode, names = _forced_names(configs[0])
    assert mode.endswith("ANY") and names == ["web_search"]
    assert "web_search" in _declared_names(configs[0]), "the forced round still declares the tools"
    assert configs[0].automatic_function_calling.disable is True
    assert configs[1] is None and configs[2] is None, "later rounds run on the chat's own config"


@pytest.mark.asyncio
async def test_stream_agentic_without_a_forced_tool_sends_no_override():
    gem._quota_circuit.reset()
    client, configs = _recording_stream_client([[_StreamChunk(_Part(text="Hi."))]])

    async def h(args):
        return {}

    _ = [e async for e in client.stream_agentic("p", tools=[], tool_handlers={"web_search": h})]
    assert configs == [None]


@pytest.mark.asyncio
async def test_stream_agentic_never_forces_a_tool_with_no_handler():
    """The endpoint filters handlers by the asset class's allow-list; a forced name missing from
    the map must not be forced (the model would be made to call a tool that cannot run)."""
    gem._quota_circuit.reset()
    client, configs = _recording_stream_client([[_StreamChunk(_Part(text="Hi."))]])

    async def h(args):
        return {}

    _ = [e async for e in client.stream_agentic(
        "p", tools=[], tool_handlers={"get_ticker_news": h}, force_first_tool="web_search",
    )]
    assert configs == [None]


@pytest.mark.asyncio
async def test_generate_with_tools_forces_only_the_first_request():
    gem._quota_circuit.reset()
    first = _Resp([_Part(fc=_FC("web_search", {"query": "MSFT news"}))])
    follow = _Resp([_Part(text="Here is the answer.")])
    client, calls = _client([first, follow])

    async def h(args):
        return {"web_search": True, "status": "ok"}

    out = await client.generate_with_tools(
        prompt="p", tools=[], tool_handlers={"web_search": h}, force_first_tool="web_search",
    )
    assert out["text"] == "Here is the answer."
    assert len(calls) == 2
    mode, names = _forced_names(calls[0]["config"])
    assert mode.endswith("ANY") and names == ["web_search"]
    assert _forced_names(calls[1]["config"]) is None, "the follow-up answers on the ordinary config"


@pytest.mark.asyncio
async def test_generate_with_tools_without_a_forced_tool_is_unchanged():
    gem._quota_circuit.reset()
    client, calls = _client([_Resp([_Part(text="Hi.")])])

    async def h(args):
        return {}

    await client.generate_with_tools(prompt="p", tools=[], tool_handlers={"web_search": h})
    assert _forced_names(calls[0]["config"]) is None


@pytest.mark.asyncio
async def test_a_forced_first_request_still_lets_the_follow_up_run_its_tools():
    """Review LOW: the non-stream door had ONE executed tool round, and forcing spent it on the
    search — the follow-up's headlines call was dropped for a tool-less answer, and a search outage
    settled `no_tools` (refunded) here but charged on the stream door, whose round 2 ran it."""
    gem._quota_circuit.reset()
    responses = [
        _Resp([_Part(fc=_FC("web_search", {"query": "MSFT news"}))]),
        _Resp([_Part(fc=_FC("get_ticker_news", {"ticker": "MSFT"}))]),
        _Resp([_Part(text="Answer with both.")]),
    ]
    follow_up_content = responses[1].candidates[0].content
    client, calls = _client(responses)
    ran: list = []

    async def web(args):
        ran.append("web_search")
        return {"error": "web search unavailable", "upstream": True}

    async def news(args):
        ran.append("get_ticker_news")
        return {"articles": [{"title": "t"}]}

    out = await client.generate_with_tools(
        prompt="p", tools=_real_tools(), tool_handlers={"web_search": web, "get_ticker_news": news},
        force_first_tool="web_search",
    )
    assert out["text"] == "Answer with both."
    assert ran == ["web_search", "get_ticker_news"]
    assert out["tool_results"] == [{"articles": [{"title": "t"}]}], "the headlines reached the answer"
    assert [e["name"] for e in out["tool_errors"]] == ["web_search"]
    assert len(calls) == 3
    assert _forced_names(calls[0]["config"])[1] == ["web_search"]
    assert _forced_names(calls[1]["config"]) is None and _forced_names(calls[2]["config"]) is None
    assert "get_ticker_news" in _declared_names(calls[2]["config"])
    # One function_response per call, after the model turn that made it (review LOW: pin the
    # PAIRING — the follow-up's own model turn, verbatim, then its responses).
    last = calls[2]["contents"]
    assert last[-2] is follow_up_content
    assert [p.function_response.name for p in last[-1].parts] == ["get_ticker_news"]
    assert len(last[-1].parts) == len([p for p in last[-2].parts if p.function_call])


@pytest.mark.asyncio
async def test_a_forced_turn_gets_one_extra_round_then_a_tool_less_answer():
    gem._quota_circuit.reset()
    responses = [
        _Resp([_Part(fc=_FC("web_search", {"query": "q"}))]),
        _Resp([_Part(fc=_FC("get_ticker_news", {"ticker": "MSFT"}))]),
        _Resp([_Part(fc=_FC("get_stock_chart_data", {"ticker": "MSFT"}))]),   # still calling
        _Resp([_Part(text="Final.")]),
    ]
    client, calls = _client(responses)
    ran: list = []

    def make(name):
        async def h(args):
            ran.append(name)
            return {"ok": name}
        return h

    out = await client.generate_with_tools(
        prompt="p", tools=_real_tools(),
        tool_handlers={n: make(n) for n in ("web_search", "get_ticker_news", "get_stock_chart_data")},
        force_first_tool="web_search",
    )
    assert out["text"] == "Final."
    assert ran == ["web_search", "get_ticker_news"], "bounded: one extra executed round only"
    assert len(calls) == 4 and not _declared_names(calls[3]["config"]), "the last answer is tool-less"


@pytest.mark.asyncio
async def test_an_unforced_turn_keeps_its_single_executed_round():
    """Unchanged for every non-web turn: a follow-up call is answered tool-less, not run."""
    gem._quota_circuit.reset()
    responses = [
        _Resp([_Part(fc=_FC("get_stock_chart_data", {"ticker": "MSFT"}))]),
        _Resp([_Part(fc=_FC("get_ticker_news", {"ticker": "MSFT"}))]),
        _Resp([_Part(text="Final.")]),
    ]
    client, calls = _client(responses)
    ran: list = []

    def make(name):
        async def h(args):
            ran.append(name)
            return {"ok": name}
        return h

    out = await client.generate_with_tools(
        prompt="p", tools=_real_tools(),
        tool_handlers={n: make(n) for n in ("get_stock_chart_data", "get_ticker_news")},
    )
    assert out["text"] == "Final." and ran == ["get_stock_chart_data"] and len(calls) == 3



@pytest.mark.asyncio
async def test_a_forced_follow_up_with_a_preamble_and_a_call_still_runs_the_call():
    """Review 2026-10-03 MED: a follow-up of [text "Let me also pull the headlines.", a call]
    returned the preamble as the whole (charged) answer and never ran the call."""
    gem._quota_circuit.reset()
    responses = [
        _Resp([_Part(fc=_FC("web_search", {"query": "MSFT news"}))]),
        _Resp([_Part(text="Let me also pull the latest headlines for MSFT."),
               _Part(fc=_FC("get_ticker_news", {"ticker": "MSFT"}))]),
        _Resp([_Part(text="The full answer.")]),
    ]
    client, calls = _client(responses)
    ran: list = []

    def make(name):
        async def h(args):
            ran.append(name)
            return {"ok": name}
        return h

    out = await client.generate_with_tools(
        prompt="p", tools=_real_tools(),
        tool_handlers={n: make(n) for n in ("web_search", "get_ticker_news")},
        force_first_tool="web_search",
    )
    assert out["text"] == "The full answer." and ran == ["web_search", "get_ticker_news"]
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_a_forced_round_two_preamble_with_another_call_answers_tool_less():
    gem._quota_circuit.reset()
    responses = [
        _Resp([_Part(fc=_FC("web_search", {"query": "q"}))]),
        _Resp([_Part(fc=_FC("get_ticker_news", {"ticker": "MSFT"}))]),
        _Resp([_Part(text="One more thing first."), _Part(fc=_FC("get_stock_chart_data", {}))]),
        _Resp([_Part(text="Final.")]),
    ]
    client, calls = _client(responses)

    async def h(args):
        return {"ok": True}

    out = await client.generate_with_tools(
        prompt="p", tools=_real_tools(),
        tool_handlers={n: h for n in ("web_search", "get_ticker_news", "get_stock_chart_data")},
        force_first_tool="web_search",
    )
    assert out["text"] == "Final." and len(calls) == 4 and not _declared_names(calls[3]["config"])


@pytest.mark.asyncio
async def test_an_unforced_follow_up_with_a_lead_in_and_a_call_answers_tool_less():
    """A short line beside a call is a lead-in on a non-web turn too (2026-12-20): it was
    returned as the whole charged answer. A full answer is kept (`test_ai_engine_2026_12_20`)."""
    gem._quota_circuit.reset()
    responses = [
        _Resp([_Part(fc=_FC("get_stock_chart_data", {"ticker": "MSFT"}))]),
        _Resp([_Part(text="Here is the chart."), _Part(fc=_FC("get_ticker_news", {}))]),
        _Resp([_Part(text="Final.")]),
    ]
    client, calls = _client(responses)

    async def h(args):
        return {"ok": True}

    out = await client.generate_with_tools(
        prompt="p", tools=_real_tools(), tool_handlers={"get_stock_chart_data": h, "get_ticker_news": h},
    )
    assert out["text"] == "Final." and len(calls) == 3


@pytest.mark.asyncio
async def test_the_extra_round_is_skipped_late_in_the_send_budget(monkeypatch):
    """Unverified review LOW: round 2's tools run sequentially inside the 50 s send budget; past
    the threshold the turn answers tool-less from what it already has."""
    gem._quota_circuit.reset()
    monkeypatch.setattr(gem, "_FORCED_EXTRA_ROUND_MAX_ELAPSED_SECONDS", 0.0)
    responses = [
        _Resp([_Part(fc=_FC("web_search", {"query": "q"}))]),
        _Resp([_Part(fc=_FC("get_ticker_news", {"ticker": "MSFT"}))]),
        _Resp([_Part(text="Answer from the web results.")]),
    ]
    client, calls = _client(responses)
    ran: list = []

    def make(name):
        async def h(args):
            ran.append(name)
            return {"ok": name}
        return h

    out = await client.generate_with_tools(
        prompt="p", tools=_real_tools(),
        tool_handlers={n: make(n) for n in ("web_search", "get_ticker_news")},
        force_first_tool="web_search",
    )
    assert out["text"] == "Answer from the web results." and ran == ["web_search"]
    assert len(calls) == 3 and not _declared_names(calls[2]["config"]), "the tool-less final round"


# ── 2026-10-08 web tiers: a NEWS ask forces Caydex's licensed headlines in round 1 (the web may
# follow); an explicit ask still forces the web search; the AUTOMATIC tier is never forced, and on
# the send door its unforced web call after Caydex's tools earns the one bounded extra round. ──


@pytest.mark.parametrize("force,handlers,expected", [
    (("get_ticker_news", "explain_price_move"), {"get_ticker_news": 1, "explain_price_move": 1},
     ["get_ticker_news", "explain_price_move"]),
    (("get_ticker_news", "explain_price_move"), {"get_ticker_news": 1}, ["get_ticker_news"]),
    (["explain_price_move", "explain_price_move"], {"explain_price_move": 1}, ["explain_price_move"]),
    (frozenset({"get_ticker_news", "explain_price_move"}), {"get_ticker_news": 1, "explain_price_move": 1},
     ["explain_price_move", "get_ticker_news"]),                    # a set: sorted, deterministic
    ("web_search", {"web_search": 1}, ["web_search"]),
    (("get_ticker_news",), {}, []),
    (("", None, 5, "get_ticker_news"), {"get_ticker_news": 1}, ["get_ticker_news"]),
    (None, {"web_search": 1}, []), (5, {"web_search": 1}, []), ({"web_search": 1}, {"web_search": 1}, []),
])
def test_forced_names_keep_order_drop_junk_and_need_a_handler(force, handlers, expected):
    assert gem._forced_names(force, handlers) == expected


def test_a_tuple_forces_mode_any_on_exactly_those_names():
    async def h(args):
        return {}

    base = GeminiClient.__new__(GeminiClient)
    base._temperature = 0.7
    base._max_tokens = 8192
    cfg = base._config(system_instruction="S", tools=_real_tools(), max_output_tokens=10,
                       thinking_config=None)
    forced = gem._forced_tool_config(cfg, ("get_ticker_news", "explain_price_move"),
                                     {"get_ticker_news": h, "explain_price_move": h, "web_search": h})
    mode, names = _forced_names(forced)
    assert mode.endswith("ANY") and names == ["get_ticker_news", "explain_price_move"]
    assert "web_search" in _declared_names(forced), "the web tool stays declared for a later round"
    assert gem._forced_tool_config(cfg, ("get_ticker_news",), {"web_search": h}) is None


@pytest.mark.asyncio
async def test_a_news_ask_streams_licensed_headlines_first_then_may_add_the_web():
    gem._quota_circuit.reset()
    client, configs = _recording_stream_client([
        [_StreamChunk(_Part(fc=_FC("get_ticker_news", {"ticker": "MSFT"})))],
        [_StreamChunk(_Part(fc=_FC("web_search", {"query": "Microsoft antitrust"})))],
        [_StreamChunk(_Part(text="Done."))],
    ])
    ran: list = []

    def make(name):
        async def h(args):
            ran.append(name)
            return {"ok": name}
        return h

    events = [e async for e in client.stream_agentic(
        "p", tools=_real_tools(),
        tool_handlers={n: make(n) for n in ("get_ticker_news", "explain_price_move", "web_search")},
        force_first_tool=("get_ticker_news", "explain_price_move"),
    )]
    assert ran == ["get_ticker_news", "web_search"]
    assert [p["name"] for k, p in events if k == "tool"] == ["get_ticker_news", "web_search"]
    mode, names = _forced_names(configs[0])
    assert mode.endswith("ANY") and names == ["get_ticker_news", "explain_price_move"]
    assert configs[1] is None and configs[2] is None, "round 2 is unforced: the web may follow"


@pytest.mark.asyncio
async def test_the_send_door_runs_the_web_after_a_news_asks_forced_headlines():
    gem._quota_circuit.reset()
    responses = [
        _Resp([_Part(fc=_FC("get_ticker_news", {"ticker": "MSFT"}))]),
        _Resp([_Part(text="Let me also check the web."), _Part(fc=_FC("web_search", {"query": "q"}))]),
        _Resp([_Part(text="Answer with both.")]),
    ]
    client, calls = _client(responses)
    ran: list = []

    def make(name):
        async def h(args):
            ran.append(name)
            return {"ok": name}
        return h

    out = await client.generate_with_tools(
        prompt="p", tools=_real_tools(),
        tool_handlers={n: make(n) for n in ("get_ticker_news", "web_search")},
        force_first_tool=("get_ticker_news", "explain_price_move"),
    )
    assert out["text"] == "Answer with both." and ran == ["get_ticker_news", "web_search"]
    assert _forced_names(calls[0]["config"])[1] == ["get_ticker_news"]


def _named(*pairs):
    ran: list = []

    def make(name):
        async def h(args):
            ran.append(name)
            return {"ok": name}
        return h
    return ran, {n: make(n) for n in pairs}


@pytest.mark.asyncio
async def test_an_automatic_web_call_after_caydex_tools_earns_the_extra_round():
    gem._quota_circuit.reset()
    responses = [
        _Resp([_Part(fc=_FC("check_company_financials", {"ticker": "MSFT"}))]),
        _Resp([_Part(text="Caydex has no lawsuit data; checking the web."),
               _Part(fc=_FC("web_search", {"query": "Microsoft lawsuit"}))]),
        _Resp([_Part(text="Final answer.")]),
    ]
    client, calls = _client(responses)
    ran, handlers = _named("check_company_financials", "web_search")
    out = await client.generate_with_tools(
        prompt="p", tools=_real_tools(), tool_handlers=handlers,
        extra_round_tools=frozenset({"web_search"}),
    )
    assert out["text"] == "Final answer." and ran == ["check_company_financials", "web_search"]
    assert all(_forced_names(c["config"]) is None for c in calls), "the automatic tier is never forced"
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_an_unforced_follow_up_calling_another_tool_runs_nothing_more():
    gem._quota_circuit.reset()
    responses = [
        _Resp([_Part(fc=_FC("check_company_financials", {"ticker": "MSFT"}))]),
        _Resp([_Part(text="Let me check the news."), _Part(fc=_FC("get_ticker_news", {"ticker": "MSFT"}))]),
        _Resp([_Part(text="Final.")]),
    ]
    client, calls = _client(responses)
    ran, handlers = _named("check_company_financials", "get_ticker_news", "web_search")
    out = await client.generate_with_tools(
        prompt="p", tools=_real_tools(), tool_handlers=handlers,
        extra_round_tools=frozenset({"web_search"}),
    )
    assert out["text"] == "Final." and ran == ["check_company_financials"] and len(calls) == 3


@pytest.mark.asyncio
async def test_the_extra_round_is_skipped_late_in_the_send_budget(monkeypatch):
    gem._quota_circuit.reset()
    responses = [
        _Resp([_Part(fc=_FC("check_company_financials", {"ticker": "MSFT"}))]),
        _Resp([_Part(fc=_FC("web_search", {"query": "q"}))]),
        _Resp([_Part(text="Tool-less final.")]),
    ]
    client, calls = _client(responses)
    ran, handlers = _named("check_company_financials", "web_search")
    # The 20 s bound already spent (patched to 0 rather than moving the process clock).
    monkeypatch.setattr(gem, "_FORCED_EXTRA_ROUND_MAX_ELAPSED_SECONDS", 0.0)
    out = await client.generate_with_tools(
        prompt="p", tools=_real_tools(), tool_handlers=handlers,
        extra_round_tools=frozenset({"web_search"}),
    )
    assert out["text"] == "Tool-less final." and ran == ["check_company_financials"]
    assert not _declared_names(calls[-1]["config"]), "the last answer is tool-less"


@pytest.mark.asyncio
async def test_without_extra_round_tools_the_unforced_door_is_unchanged():
    gem._quota_circuit.reset()
    responses = [
        _Resp([_Part(fc=_FC("check_company_financials", {"ticker": "MSFT"}))]),
        _Resp([_Part(fc=_FC("web_search", {"query": "q"}))]),
        _Resp([_Part(text="Final.")]),
    ]
    client, calls = _client(responses)
    ran, handlers = _named("check_company_financials", "web_search")
    out = await client.generate_with_tools(prompt="p", tools=_real_tools(), tool_handlers=handlers)
    assert out["text"] == "Final." and ran == ["check_company_financials"] and len(calls) == 3


def test_the_web_tool_timeout_covers_three_claims_and_the_hard_bound():
    """An automatic search makes three budget RPCs before the Brave call (its hard bound is the
    timeout + 2 s); the handler's ceiling must cover them with slack."""
    assert gem._TOOL_TIMEOUTS["web_search"] >= float(settings.BRAVE_SEARCH_TIMEOUT_SECONDS) + 2.0 + 3.0


@pytest.mark.asyncio
async def test_after_the_automatic_extra_round_a_still_calling_follow_up_answers_tool_less():
    """Bounded: one extra executed round only. A follow-up that STILL calls a tool after it —
    even with a preamble — gets the tool-less final answer, never the bare preamble."""
    gem._quota_circuit.reset()
    responses = [
        _Resp([_Part(fc=_FC("check_company_financials", {"ticker": "MSFT"}))]),
        _Resp([_Part(fc=_FC("web_search", {"query": "Microsoft lawsuit"}))]),
        _Resp([_Part(text="Let me also pull the chart."),
               _Part(fc=_FC("get_stock_chart_data", {"ticker": "MSFT"}))]),
        _Resp([_Part(text="Final.")]),
    ]
    client, calls = _client(responses)
    ran, handlers = _named("check_company_financials", "web_search", "get_stock_chart_data")
    out = await client.generate_with_tools(
        prompt="p", tools=_real_tools(), tool_handlers=handlers,
        extra_round_tools=frozenset({"web_search"}),
    )
    assert out["text"] == "Final." and ran == ["check_company_financials", "web_search"]
    assert len(calls) == 4 and not _declared_names(calls[3]["config"])
