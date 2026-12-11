"""The chat system-instruction SHAPES the answer-first rollback switch is proven against.

`CHAT_ANSWER_FIRST_ENABLED=false` (2026-12-10) must return every chat system instruction to the
text it had before the answer-first change, byte for byte. The proof is a golden of sha256 digests
captured from the pre-change HEAD over these shapes (`tests/data/chat_prompt_pre_answer_first_
golden.json`), rebuilt by `test_chat_answer_first_policy.py` with the switch off.

Every shape is deterministic: the date line is off, the two licence probes are pinned, the data-
tools switch and the report-voice switch are set explicitly, and nothing touches the network.
Shared by the capture script and the test — never edit a shape without recapturing from a build
that predates the change (a recapture from the new code would make the proof circular).
"""

from __future__ import annotations

import hashlib
from contextlib import ExitStack
from typing import Dict, Iterator, Tuple
from unittest import mock

_ASSET_SYMBOL = {
    "STOCK": "AAPL", "NORMAL": None, "ETF": "SPY", "CRYPTO": "BTCUSD", "INDEX": "^GSPC",
    "COMMODITY": "GCUSD",
}

_WEB = {
    "none": {},
    "auto": {"web_search_granted": True, "web_search_tier": "auto"},
    "explicit": {"web_search_granted": True, "web_search_tier": "explicit",
                 "web_ask_kind": "explicit"},
    "news": {"web_search_granted": True, "web_search_tier": "explicit", "web_ask_kind": "news"},
    "report_explicit": {"web_search_granted": True, "web_search_tier": "report_explicit",
                        "web_ask_kind": "explicit"},
    "unavailable_asked": {"web_search_unavailable": True, "web_search_asked": True},
    "unavailable": {"web_search_unavailable": True},
    "on_request": {"web_search_on_request": True},
    "web_none": {"web_search_none": True},
}

_PERSONAS = ("warren_buffett", "cathie_wood", "peter_lynch", "bill_ackman", "michael_burry")

_REPORT_CONTEXT = "The user is viewing the in-depth Cay research report for Oracle (ORCL)."
_SCREEN_CONTEXT = "SCREEN: Apple Inc. (AAPL) stock detail. Section: Financial Health."


def iter_shapes() -> Iterator[Tuple[str, dict, dict]]:
    """(key, builder kwargs, environment) for every shape. Environment keys: `analyst` (the
    ratings/targets licence), `estimates` (the estimates licence), `data_tools`
    (CHAT_DATA_TOOLS_ENABLED), `voice` (CHAT_REPORT_VOICE_ENABLED)."""
    base_env = {"analyst": False, "estimates": True, "data_tools": True, "voice": True}

    # Plain chats: every asset type x tools x web line x licence x data-tools switch.
    for asset, symbol in _ASSET_SYMBOL.items():
        for tools in (True, False):
            for web_key in ("none", "auto", "explicit", "news", "unavailable_asked",
                            "unavailable", "on_request", "web_none"):
                for analyst in (False, True):
                    for data_tools in (True, False):
                        if not tools and web_key not in ("none", "web_none"):
                            continue
                        env = dict(base_env, analyst=analyst, data_tools=data_tools)
                        kw = dict(session_type="NORMAL", stock_id=symbol, asset_type=asset,
                                  tools_granted=tools, **_WEB[web_key])
                        yield (f"plain|{asset}|tools={tools}|web={web_key}|analyst={analyst}"
                               f"|data_tools={data_tools}", kw, env)

    # Deep dives (no web line), with and without the estimates licence.
    for asset, symbol in _ASSET_SYMBOL.items():
        for estimates in (True, False):
            env = dict(base_env, estimates=estimates)
            kw = dict(session_type="NORMAL", stock_id=symbol, asset_type=asset,
                      tools_granted=True, is_deep_dive=True)
            yield f"deep_dive|{asset}|estimates={estimates}", kw, env

    # Screen context (live and replayed) and a reader lens.
    for replayed in (False, True):
        for web_key in ("none", "auto"):
            kw = dict(session_type="NORMAL", stock_id="AAPL", asset_type="STOCK",
                      tools_granted=True, client_context=_SCREEN_CONTEXT,
                      context_is_replayed=replayed, **_WEB[web_key])
            yield f"screen|replayed={replayed}|web={web_key}", kw, dict(base_env)
    kw = dict(session_type="NORMAL", stock_id="AAPL", asset_type="STOCK", tools_granted=True,
              reader_lens="\nUSER PREFERENCES: Experience: beginner. Interests: dividends.\n")
    yield "lens|STOCK", kw, dict(base_env)

    # Learn chats.
    for session_type in ("BOOK", "CONCEPT", "JOURNEY"):
        kw = dict(session_type=session_type, stock_id=None, asset_type="NORMAL",
                  tools_granted=True)
        yield f"learn|{session_type}", kw, dict(base_env)

    # Report chats: every persona x the web lines a report turn can carry x voice switch.
    for persona in _PERSONAS:
        for web_key in ("none", "auto", "report_explicit", "news", "on_request",
                        "unavailable_asked", "web_none"):
            for voice in (True, False):
                for grounded in (True, False):
                    env = dict(base_env, voice=voice)
                    kw = dict(session_type="REPORT", stock_id="ORCL", asset_type="STOCK",
                              tools_granted=True, report_grounded=grounded,
                              client_context=_REPORT_CONTEXT,
                              reference_id=f"ORCL|{persona}|r1",
                              report_persona_key=persona if grounded else None,
                              **_WEB[web_key])
                    yield (f"report|{persona}|web={web_key}|voice={voice}|grounded={grounded}",
                           kw, env)


def build(kw: dict, env: dict, *, extra_settings: Dict[str, object] | None = None) -> str:
    """Build one shape's system instruction under its pinned environment."""
    import app.services.chat_service as cs
    from app.services.agents import chat_tools
    from app.config import settings

    with ExitStack() as stack:
        for module in (cs, chat_tools):
            if hasattr(module, "analyst_section_available"):
                stack.enter_context(mock.patch.object(
                    module, "analyst_section_available", lambda v=env["analyst"]: v))
            if hasattr(module, "analyst_estimates_available"):
                stack.enter_context(mock.patch.object(
                    module, "analyst_estimates_available", lambda v=env["estimates"]: v))
        stack.enter_context(mock.patch.object(settings, "CHAT_DATA_TOOLS_ENABLED",
                                              env["data_tools"]))
        stack.enter_context(mock.patch.object(settings, "CHAT_REPORT_VOICE_ENABLED",
                                              env["voice"]))
        for name, value in (extra_settings or {}).items():
            stack.enter_context(mock.patch.object(settings, name, value))
        svc = cs.ChatService.__new__(cs.ChatService)
        kw = dict(kw)
        session_type = kw.pop("session_type")
        stock_id = kw.pop("stock_id")
        return svc._build_system_instruction(session_type, stock_id, include_today_line=False,
                                             **kw)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
