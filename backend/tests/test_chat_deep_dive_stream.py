"""The "AI Analyst" button on the path users actually take.

`_is_deep_dive_request` was consulted ONLY by the non-streaming `generate_response`, and
streaming is on by default (`ChatViewModel.streamingEnabled = true`). So on every real tap:

  * the 24h `market_deep_dive_cache` was never read and never written — a cache nobody hit;
  * there was nowhere to hang a deep-dive answer format, leaving the button's "comprehensive
    analysis" prompt fighting a global STYLE rule that capped answers at 2-3 bullets.

No network, no Supabase, no Gemini.
"""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.api.v1.endpoints.chat import _replay_cached_answer
from app.services.chat_service import ChatService


# The prompts the app actually ships on its AI Analyst buttons, read back out of the Swift by
# `test_the_pinned_prompts_are_the_shipped_ones`. The question names what the user sees: the
# bare coin ("BTC", the chat grounded on the pair "BTCUSD"), the index by name ("the S&P 500",
# `MarketSubjectName`; "this index" for one it cannot name), never the route code (2026-12-22).
_CRYPTO_TAP = ("Give me a comprehensive Deep Analysis of BTC. Analyze the current price "
               "action, market position, key risks, and outlook.")
_INDEX_TAP = ("Give me a comprehensive Market Deep Dive of the S&P 500. Analyze the current "
              "valuation, breadth and sector rotation, and the macro risks. Include what to "
              "watch this week.")
_INDEX_TAP_UNNAMED = _INDEX_TAP.replace("the S&P 500", "this index")
# What an installed build from before 2026-12-22 still sends: the route code.
_INDEX_TAP_FIELD = _INDEX_TAP.replace("the S&P 500", "^GSPC")
_ETF_TAP = ("Give me a comprehensive Deep Analysis of SPY. Cover what it holds, how "
            "concentrated it is, cost, how it has tracked its benchmark, and the key risks.")


@pytest.mark.parametrize("prompt,symbol", [
    (_CRYPTO_TAP, "BTCUSD"), (_INDEX_TAP, "^GSPC"), (_INDEX_TAP_UNNAMED, "^GSPC"),
    (_INDEX_TAP_FIELD, "^GSPC"), (_ETF_TAP, "SPY"),
])
def test_every_shipped_button_prompt_is_recognised(prompt, symbol):
    """If a button's wording drifts out of the trigger set, it silently loses both the cache
    and the structured format — with no error anywhere. Pin the shipped strings."""
    assert ChatService._is_deep_dive_request(False, symbol, prompt) is True


_SCREENS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios" / "Views" / "Screens"
# screen -> (the interpolation in its seed, what it reads as for the pinned example, the pin)
_SHIPPED_SEEDS = {
    "CryptoDetailView.swift": (r"\(cryptoSymbol)", "BTC", _CRYPTO_TAP),
    "IndexDetailView.swift": (
        r"\(MarketSubjectName.indexQuestionSubject(indexSymbol))", "the S&P 500", _INDEX_TAP,
    ),
    "ETFDetailView.swift": (r"\(etfSymbol)", "SPY", _ETF_TAP),
}


@pytest.mark.parametrize("screen", sorted(_SHIPPED_SEEDS))
def test_the_pinned_prompts_are_the_shipped_ones(screen):
    """The pins above drifted once (the index pin lost a sentence, the crypto one kept the
    pair after the screen moved to the bare coin). Read each button's one seed out of its
    screen, whole-line comments dropped, and require the pin to be it, word for word."""
    code = "\n".join(
        line for line in (_SCREENS / screen).read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("//")
    )
    seeds = re.findall(r'firstMessage:\s*"(Give me a comprehensive [^"\n]*)"\s*[,)]', code)
    # One seed, and the literal is the whole argument: nothing is glued on after it with `+`.
    assert len(seeds) == 1, (screen, seeds)
    assert code.count("Give me a comprehensive") == 1, screen
    token, reads_as, pinned = _SHIPPED_SEEDS[screen]
    assert token in seeds[0], (screen, seeds[0])
    assert seeds[0].replace(token, reads_as) == pinned


def test_the_crypto_seed_reads_the_bare_coin():
    """The crypto pin reads `\\(cryptoSymbol)` as "BTC". That holds only while the screen keeps
    the BARE coin: Home opens it with "BTCUSD", and without the normalisation every crypto chip
    and this seed would say "Deep Analysis of BTCUSD" with the pin still green."""
    from test_ios_chat_starters_guards import _code, _decl_block

    code = re.sub(r"(?<!:)//.*$", "", _code(_SCREENS / "CryptoDetailView.swift"), flags=re.M)
    squash = lambda t: re.sub(r"\s+", "", t)  # noqa: E731
    assert re.search(r"\blet\s+cryptoSymbol\s*:\s*String\b", code), "a `var` could be re-set later"
    sets = [squash(v) for v in re.findall(r"self\.cryptoSymbol\s*=\s*([^\n]+)", code)]
    assert sets == ["CryptoSymbol.bare(cryptoSymbol)"], sets
    assert "self.cryptoSymbol=CryptoSymbol.bare(cryptoSymbol)" in squash(_decl_block(code, "init(cryptoSymbol:"))
    # The chips take the same bare coin ("What moved BTC this week?"), and `bare` strips only a
    # TRAILING "USD": a global replace would also rewrite a coin whose code holds USD inside.
    chips = squash(_decl_block(code, "private var rotatingAISuggestions"))
    assert "detailStarters(for:.crypto,symbol:cryptoSymbol)" in chips, chips
    assert code.count("detailStarters(") == 1, "a second fill could pass the pair"
    helper = _code(_SCREENS.parents[1] / "Core" / "Utilities" / "CryptoSymbol.swift")
    bare = squash(_decl_block(helper, "static func bare("))
    assert bare == (
        '{lets=symbol.trimmingCharacters(in:.whitespacesAndNewlines).uppercased()'
        'guards.count>3,s.hasSuffix("USD")else{returns}returnString(s.dropLast(3))}'
    ), bare


def test_an_ordinary_question_is_not_a_deep_dive():
    """Anti-vacuity: a predicate that returned True for everything would pass the table above."""
    for q in ("What is the P/E?", "Hi", "why did it drop today", "what are the top holdings"):
        assert ChatService._is_deep_dive_request(False, "BTCUSD", q) is False


# ── The streaming prep carries the deep-dive state ──────────────────────────

async def _prep(svc, message, *, cached=None):
    """Drive `prepare_stream_generation` with every I/O collaborator stubbed out."""
    svc._get_recent_messages = lambda *a, **k: []
    svc._retrieve_context = AsyncMock(return_value=([], []))
    svc._condense_history = AsyncMock(return_value=None)
    svc._deterministic_widget = AsyncMock(return_value=None)
    svc._build_sources = lambda *a, **k: None
    svc._check_deep_dive_cache = lambda *a, **k: cached
    return await svc.prepare_stream_generation(
        session_id="s", user_message=message, session_type="STOCK",
        stock_id="BTCUSD", context="the crypto screen", context_type="CRYPTO",
        reference_id="BTCUSD",
    )


@pytest.mark.asyncio
async def test_stream_prep_reports_the_deep_dive_and_formats_for_it(monkeypatch):
    monkeypatch.setattr(
        "app.services.chat_context_resolver.get_chat_context_resolver",
        lambda: type("R", (), {"resolve": AsyncMock(return_value="grounding")})(),
    )
    prep = await _prep(ChatService.__new__(ChatService), _CRYPTO_TAP)
    assert prep["is_deep_dive"] is True
    assert "FULL BRIEF" in prep["system_instruction"]
    assert "AT MOST 2-3 brief" not in prep["system_instruction"]
    # Carried so the endpoint can write the answer back under the same key it looked up.
    assert prep["deep_dive_context"]


@pytest.mark.asyncio
async def test_an_ordinary_streamed_turn_keeps_the_brief_style(monkeypatch):
    monkeypatch.setattr(
        "app.services.chat_context_resolver.get_chat_context_resolver",
        lambda: type("R", (), {"resolve": AsyncMock(return_value="grounding")})(),
    )
    prep = await _prep(ChatService.__new__(ChatService), "What is the market cap?")
    assert prep["is_deep_dive"] is False
    assert "AT MOST 2-3 brief" in prep["system_instruction"]
    assert prep["deep_dive_cached"] is None
    assert prep["deep_dive_context"] is None


@pytest.mark.asyncio
async def test_a_cached_brief_is_surfaced_to_the_endpoint(monkeypatch):
    """The hit is what makes a second tap free — the endpoint replays it with no Gemini call."""
    monkeypatch.setattr(
        "app.services.chat_context_resolver.get_chat_context_resolver",
        lambda: type("R", (), {"resolve": AsyncMock(return_value="grounding")})(),
    )
    prep = await _prep(ChatService.__new__(ChatService), _CRYPTO_TAP, cached="a stored brief")
    assert prep["deep_dive_cached"] == "a stored brief"


# ── Replaying a cached brief ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_replay_reassembles_the_text_exactly():
    text = "".join(f"section {i} body. " for i in range(120))
    events = [ev async for ev in _replay_cached_answer(text)]
    assert {kind for kind, _ in events} == {"answer"}
    assert "".join(payload for _, payload in events) == text


@pytest.mark.asyncio
async def test_replay_chunks_rather_than_sending_one_wall_of_text():
    """iOS meters the reveal per chunk; one 4KB frame lands as an instant wall."""
    events = [ev async for ev in _replay_cached_answer("x" * 2000)]
    assert len(events) > 1


@pytest.mark.asyncio
async def test_replay_of_empty_text_yields_nothing():
    """Must not emit an empty frame — the endpoint treats a blank stream as a failure."""
    assert [ev async for ev in _replay_cached_answer("")] == []


# ── The output ceiling must fit the format we asked for ─────────────────────

def test_a_deep_dive_gets_a_larger_output_ceiling():
    """Found on a live SPY tap, not in review: under the ordinary 1200-token cap the brief was
    cut off MID-SENTENCE, leaving a dangling `**` that rendered as literal asterisks.

    Thinking competes with the answer for the same GENERATION ceiling (it is not counted in
    `output_tok`), and the agentic round spent 683 of the budget on thinking + tool calls
    before the prose began. A format directive the token budget cannot hold is worse than no
    directive — it produces a confidently truncated answer.
    """
    from app.config import settings
    from app.services.chat_service import _chat_output_cap

    assert _chat_output_cap(True) == settings.CHAT_DEEP_DIVE_MAX_OUTPUT_TOKENS
    assert _chat_output_cap(False) == settings.CHAT_MAX_OUTPUT_TOKENS
    # The whole point: the deep-dive ceiling must actually be higher.
    assert settings.CHAT_DEEP_DIVE_MAX_OUTPUT_TOKENS > settings.CHAT_MAX_OUTPUT_TOKENS


def test_the_ordinary_ceiling_is_not_raised_for_everyone():
    """The ordinary cap is a deliberate per-turn cost control (reports keep 8192, chat does
    not). Raising it globally to fit one button would move the cost base of every turn.

    It was 1200 until the TestFlight "answer cut off mid-sentence" report: Gemini's
    `max_output_tokens` bounds THOUGHTS + ANSWER together, and the prod turn behind it
    thought for 1150 tokens and streamed 40 (`GEMINI_USAGE … output_tok=40
    thoughts_tok=1150`). 2048 leaves a full brief after a thinking pass that is now
    itself bounded by `CHAT_THINKING_BUDGET`; it is still a fraction of the report cap.
    """
    from app.config import settings
    assert settings.CHAT_MAX_OUTPUT_TOKENS == 2048
    assert settings.CHAT_MAX_OUTPUT_TOKENS < settings.GEMINI_MAX_TOKENS
    # The thinking ceiling must leave the visible answer at least half the budget —
    # the arithmetic that makes the cap above hold.
    assert 0 < settings.CHAT_THINKING_BUDGET <= settings.CHAT_MAX_OUTPUT_TOKENS // 2


@pytest.mark.asyncio
async def test_the_synthesis_path_also_honours_the_deep_dive_ceiling(monkeypatch):
    """The endpoint's cap never reached `stream_synthesis` — it had `CHAT_MAX_OUTPUT_TOKENS`
    hard-coded internally, so a deep dive routed to a specialist silently kept the 1200 ceiling.

    Found ONLY at runtime: the endpoint logged `cap=3500` while the answer still truncated at
    ~220 characters, because the route was a specialist one and never used that number.
    """
    from app.config import settings
    from app.services.chat_service import ChatService

    caps: list = []

    class _Gem:
        async def stream_agentic(self, *a, **kw):
            caps.append(kw.get("max_output_tokens"))
            yield "answer", "specialist view"

        async def stream_text(self, *a, **kw):
            caps.append(kw.get("max_output_tokens"))
            yield "answer", "merged"

    svc = ChatService.__new__(ChatService)
    svc.gemini = _Gem()
    prep = {"prompt": "p", "system_instruction": "sys", "is_deep_dive": True}
    route = {"specialists": ["macro"], "labels": ["Macro"], "mode": "synthesize"}
    _ = [ev async for ev in svc.stream_synthesis(prep, "deep dive", route, [], {})]

    # The MERGE — the answer the user actually reads — must get the larger ceiling.
    assert settings.CHAT_DEEP_DIVE_MAX_OUTPUT_TOKENS in caps
    # The per-specialist runs deliberately keep the ordinary cap: their text is truncated to
    # 1200 chars when merged, so a larger budget there is spent and then thrown away.
    assert settings.CHAT_MAX_OUTPUT_TOKENS in caps


@pytest.mark.asyncio
async def test_an_ordinary_synthesis_turn_keeps_the_ordinary_ceiling(monkeypatch):
    from app.config import settings
    from app.services.chat_service import ChatService

    caps: list = []

    class _Gem:
        async def stream_agentic(self, *a, **kw):
            caps.append(kw.get("max_output_tokens"))
            yield "answer", "v"

        async def stream_text(self, *a, **kw):
            caps.append(kw.get("max_output_tokens"))
            yield "answer", "m"

    svc = ChatService.__new__(ChatService)
    svc.gemini = _Gem()
    prep = {"prompt": "p", "system_instruction": "sys", "is_deep_dive": False}
    route = {"specialists": ["macro"], "labels": ["Macro"], "mode": "synthesize"}
    _ = [ev async for ev in svc.stream_synthesis(prep, "what is the p/e", route, [], {})]

    assert caps and set(caps) == {settings.CHAT_MAX_OUTPUT_TOKENS}
