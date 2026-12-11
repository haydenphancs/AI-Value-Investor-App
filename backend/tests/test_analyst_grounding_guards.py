"""Nothing may hand Cay AI the all-zero analyst payload as if it were data.

THE SHAPE OF THE BUG
--------------------
`grades` and `price-target-consensus` fell outside the signed FMP Order Form on 2026-09-03.
`analyst_service` keeps answering — it has to, the response feeds a card — but every field is a
zero default: `consensus=HOLD, total_analysts=0, low/average/high = 0.0`. Those zeros are
STRUCTURALLY INDISTINGUISHABLE from measurements unless a caller checks, and `section_available`
was added to make the check possible.

It was then applied to exactly ONE of four consumers. The other three each shipped the same
falsehood through a different door:

  * `TickerDetailViewModel.analysisContext` → the chat's grounding context, which read
    "Analyst Consensus: HOLD (0 analysts). Price Target: Low $0, Avg $0, High $0" and got the
    model to state Wall Street's consensus on Apple was HOLD with a $0 target — on a
    credit-charged turn.
  * `ChatService._fetch_analyst_data` → `model_dump()` of the same zeros, handed to Gemini
    whenever it called the `get_analyst_analysis` tool.
  * `build_financial_context` → the same two sentences in the Stage-A prompt of a **20-credit**
    report, plus `_wall_street_insight_prompt` asserting "Consensus rating: hold" while the two
    lines around it correctly said there was no coverage.

So the guards below are per-DOOR, not per-file. A fifth consumer is the thing to be afraid of,
which is why `analyst_is_usable` lives in `_analyst_common` and why the iOS side renders through
`AnalystRatingsData.groundingLines` rather than reading fields.

No network, no Supabase, no Gemini.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.schemas.analyst import (
    AnalystActionsSummary,
    AnalystAnalysisResponse,
    AnalystConsensus,
    AnalystPriceTarget,
    AnalystRatingDistribution,
)
from app.services import chat_service as chat_service_module
from app.services._analyst_common import analyst_is_usable, analyst_section_available
from app.services.chat_service import ChatService

_REPO = Path(__file__).resolve().parents[2]


def _response(**over) -> AnalystAnalysisResponse:
    """The exact shape `analyst_service` produces when the section is blocked."""
    base = dict(
        symbol="AAPL",
        has_coverage=False,
        section_available=False,
        total_analysts=0,
        updated_date=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        consensus=AnalystConsensus.HOLD,
        target_price=0.0,
        target_upside=0.0,
        distributions=[
            AnalystRatingDistribution(label=lbl, count=0, percentage=0.0)
            for lbl in ("Strong Buy", "Buy", "Hold", "Sell", "Strong Sell")
        ],
        price_target=AnalystPriceTarget(
            low_price=0.0, average_price=0.0, high_price=0.0, current_price=231.0
        ),
        momentum_data=[],
        net_positive=0,
        net_negative=0,
        actions_summary=AnalystActionsSummary(upgrades=0, downgrades=0, maintains=0),
        actions=[],
    )
    base.update(over)
    return AnalystAnalysisResponse(**base)


# ── 0. The premise, and the one predicate everything keys off ───────────────

def test_the_section_really_is_unlicensed_today():
    """If this ever flips, the guards below stop testing the interesting branch — they will
    still pass, but vacuously. Fail loudly here instead."""
    assert analyst_section_available() is False


def test_all_three_absent_states_collapse_for_a_consumer():
    """Distinct at the UI layer (the card renders an honest empty state for one of them),
    identical for anything that grounds a model or prints a number."""
    assert analyst_is_usable(None) is False
    assert analyst_is_usable(_response()) is False
    assert analyst_is_usable(_response(section_available=True)) is False   # no coverage
    assert analyst_is_usable(_response(has_coverage=True)) is False        # unlicensed


def test_a_covered_licensed_response_IS_usable():
    """Anti-vacuity: a predicate that returned False for everything would satisfy every
    assertion in this file while silently deleting the feature if the package is repurchased."""
    assert analyst_is_usable(
        _response(section_available=True, has_coverage=True, total_analysts=31)
    ) is True


# ── 1. Door one: the chat tool ──────────────────────────────────────────────

def test_the_analyst_tool_hands_back_a_marker_not_zeros(monkeypatch):
    svc = ChatService.__new__(ChatService)

    # `_fetch_analyst_data` does a FUNCTION-SCOPED `from app.services.analyst_service import
    # get_analyst_service`, so the name resolves from the SOURCE module on every call — patch
    # there, not on `chat_service`. Without this the test reached the real service, which calls
    # FMP: the outbound call was blocked by the hermeticity guard, its `except Exception`
    # swallowed the failure, and the assertions below passed off the ERROR path with the
    # marker never actually built.
    class _Svc:
        get_analysis = AsyncMock(return_value=_response())

    monkeypatch.setattr(
        "app.services.analyst_service.get_analyst_service", lambda: _Svc()
    )
    monkeypatch.setattr(
        chat_service_module,
        "analyst_is_usable",
        lambda a: False,
    )
    out = asyncio.run(ChatService._fetch_analyst_data(svc, "AAPL"))

    assert out["available"] is False
    # The zeros must not be in there under ANY key — `model_dump()` spreads them flat, so a
    # partial fix that kept the dump and merely added a flag would still feed the model
    # `consensus: "HOLD"` and `average_price: 0.0`.
    assert "consensus" not in out and "price_target" not in out
    assert "0" not in str(out.get("total_analysts", ""))
    # Stated, not silent. An empty answer invites the model to fill the gap from training data.
    assert "not available" in out["message"].lower()
    assert "do not estimate" in out["message"].lower()


def test_the_analyst_tool_still_returns_real_data_when_it_has_some(monkeypatch):
    """Anti-vacuity for the test above."""
    svc = ChatService.__new__(ChatService)
    good = _response(section_available=True, has_coverage=True, total_analysts=31)

    class _Svc:
        get_analysis = AsyncMock(return_value=good)

    monkeypatch.setattr(
        "app.services.analyst_service.get_analyst_service", lambda: _Svc()
    )
    out = asyncio.run(ChatService._fetch_analyst_data(svc, "AAPL"))
    assert out["available"] is True
    assert out["total_analysts"] == 31


def test_the_tool_is_not_even_offered_while_it_is_unlicensed():
    """The primary guard — `_fetch_analyst_data` above is belt and braces. Both chat tool
    registries filter through `tools_for_asset_type`, so this closes both."""
    from app.services.agents.chat_tools import tools_for_asset_type

    assert "get_analyst_analysis" not in tools_for_asset_type("STOCK")


def test_the_system_prompt_does_not_advertise_a_tool_that_is_gone():
    """It used to say "incorporate the consensus rating, price targets, analyst counts…"
    unconditionally. Telling a model to incorporate output from a tool it does not have is how
    it starts supplying that output from memory."""
    svc = ChatService.__new__(ChatService)
    instruction = ChatService._build_system_instruction(svc, "general", None)

    assert "get_analyst_analysis" not in instruction
    assert "incorporate the consensus rating" not in instruction
    lowered = instruction.lower()
    assert "no analyst ratings or price-target data" in lowered
    # Answer first (2026-12-10): the rest of the question is answered first, then the gap in one
    # clause after it (never an opener).
    assert "never estimating or recalling it" in lowered
    assert "answer the rest of the question first, then say in one short clause after it" in lowered


# ── 2. Door two: the 20-credit report's Stage-A prompt ──────────────────────

def _financial_context(analyst) -> str:
    from app.services.agents.ticker_report_data_collector import (
        CollectedTickerData,
        build_financial_context,
    )

    out = CollectedTickerData(ticker="AAPL", persona_key="value")
    out.analyst_analysis = analyst
    return build_financial_context(out)


def test_the_report_prompt_carries_no_fabricated_consensus():
    text = _financial_context(_response())

    assert "Analyst Consensus: HOLD" not in text, (
        "the paid report's Stage-A prompt still asserts a consensus nobody published"
    )
    assert "$0.00 / $0.00 / $0.00" not in text
    assert "(0 analysts)" not in text
    # Explicit, for the same reason as the chat marker.
    assert "NOT AVAILABLE" in text
    assert "Do not estimate" in text


def test_the_report_prompt_still_carries_a_real_consensus():
    """Anti-vacuity: a gate that suppressed the block unconditionally would pass above."""
    good = _response(
        section_available=True,
        has_coverage=True,
        total_analysts=31,
        # BUY, not HOLD, on purpose: the negative test asserts "Analyst Consensus: HOLD" is
        # absent, and a positive case that also said HOLD could not distinguish "the block was
        # rendered" from "the block was suppressed and something else printed HOLD".
        consensus=AnalystConsensus.BUY,
        target_price=250.0,
        price_target=AnalystPriceTarget(
            low_price=180.0, average_price=250.0, high_price=310.0, current_price=231.0
        ),
    )
    text = _financial_context(good)
    assert "Analyst Consensus: BUY (31 analysts)" in text
    assert "$250.00 / $180.00 / $310.00" in text
    assert "NOT AVAILABLE" not in text


def test_a_missing_response_is_handled_like_an_unusable_one():
    """`None` reaches here whenever the collector's gather leg failed."""
    text = _financial_context(None)
    assert "NOT AVAILABLE" in text
    assert "Analyst Consensus: HOLD" not in text


# ── 3. Door three: the report's Wall Street insight prompt ──────────────────

def _insight_prompt(ws: dict) -> str:
    from app.services.agents.narrative_prompts import _wall_street_insight_prompt
    from app.services.agents.persona_config import get_persona_config

    persona = get_persona_config("value")
    return _wall_street_insight_prompt(persona, "evidence", {"wall_street_consensus": ws})


_NO_COVERAGE_WS = {
    "rating": "hold",          # `_consensus_to_key(None)` defaults to this
    "current_price": 231.0,
    "target_price": None,      # already honest
    "low_target": None,
    "high_target": None,
    "valuation_status": "fair_value",
    "discount_percent": 0.0,
    "analyst_strong_buy": 0, "analyst_buy": 0, "analyst_hold": 0,
    "analyst_sell": 0, "analyst_strong_sell": 0,
}


def test_the_insight_prompt_does_not_state_a_rating_nobody_published():
    """The target line already degraded honestly; the RATING line did not, and a stated rating
    is the half the model quotes. Since E3 (TestFlight 2026-09-11) the uncovered prompt
    does not talk about analysts AT ALL — not a rating, not a target, and not their
    absence, which the model was turning into "With no analyst consensus or price targets
    available…" as the opening sentence of every report."""
    prompt = _insight_prompt(dict(_NO_COVERAGE_WS))
    assert "Consensus rating: hold" not in prompt
    for absent in ("none published", "no analyst coverage", "Analyst price target",
                   "Consensus rating", "Analyst momentum", "upgrades /"):
        assert absent not in prompt, absent
    assert "Institutional Flow insight" in prompt
    assert "Do not mention analysts" in prompt
    assert "do not say that any of them are unavailable" in prompt
    assert "Institutions (13F)" in prompt
    # _NO_COVERAGE_WS carries the collector DEFAULT "fair_value" with no DCF flag →
    # read as measured (legacy rows), so the lens rides along as CONTEXT — never as
    # a "displayed value", because the card renders the price chart + 13F flow only.
    assert "DCF valuation (model-implied)" in prompt
    assert "distinct from the analyst target" not in prompt
    displayed = prompt[prompt.index("DISPLAYED VALUES"):prompt.index("CONTEXT (a model valuation")]
    assert "DCF" not in displayed
    assert "Institutions (13F)" in displayed
    assert "NOT a value on this card" in prompt


def test_no_dcf_means_no_valuation_context_at_all():
    """`valuation_status` defaults to "fair_value" when no DCF exists (ORCL's model is
    negative → fair_value None). With `dcf_measured=False` the uncovered prompt must
    not hand the model a verdict nobody computed, nor ask it to reconcile against one."""
    prompt = _insight_prompt(dict(_NO_COVERAGE_WS, dcf_measured=False))
    assert "CONTEXT" not in prompt
    assert "DCF" not in prompt
    assert "model valuation" not in prompt
    assert "Institutions (13F)" in prompt


def test_a_measured_dcf_is_context_not_a_displayed_value():
    prompt = _insight_prompt(dict(_NO_COVERAGE_WS, dcf_measured=True,
                                  valuation_status="overpriced", discount_percent=-40.0))
    assert "CONTEXT (a model valuation" in prompt
    assert "overpriced" in prompt
    assert "agrees or diverges" in prompt


def test_zero_momentum_alone_is_still_no_coverage():
    """`analyst_service` returns zeros, not None, when the package is blocked — the 0/0/0
    momentum line used to reach the model as if it were a measured quiet year."""
    prompt = _insight_prompt(dict(_NO_COVERAGE_WS, momentum_upgrades=0,
                                  momentum_maintains=0, momentum_downgrades=0))
    assert "0 upgrades" not in prompt
    assert "Institutional Flow insight" in prompt


@pytest.mark.parametrize("field,value", [
    ("target_price", 250.0),
    ("analyst_buy", 12),
    ("analyst_strong_sell", 1),
    ("momentum_upgrades", 3),
    ("momentum_maintains", 2),
    ("momentum_downgrades", 1),
])
def test_any_sell_side_datum_selects_the_covered_prompt(field, value):
    prompt = _insight_prompt(dict(_NO_COVERAGE_WS, **{field: value}))
    assert "Wall Street Consensus insight" in prompt
    assert "Institutional Flow insight" not in prompt


def test_coverage_predicate_ignores_bools_and_garbage():
    from app.services.agents.narrative_prompts import wall_street_has_analyst_coverage
    assert wall_street_has_analyst_coverage(dict(_NO_COVERAGE_WS)) is False
    assert wall_street_has_analyst_coverage(dict(_NO_COVERAGE_WS, analyst_buy=True)) is False
    assert wall_street_has_analyst_coverage(dict(_NO_COVERAGE_WS, analyst_buy="3")) is False
    assert wall_street_has_analyst_coverage(dict(_NO_COVERAGE_WS, analyst_buy=-2)) is False
    assert wall_street_has_analyst_coverage(None) is False
    assert wall_street_has_analyst_coverage(dict(_NO_COVERAGE_WS, target_price=0.0)) is False
    assert wall_street_has_analyst_coverage(dict(_NO_COVERAGE_WS, analyst_hold=1)) is True


def test_the_executive_digest_drops_the_defaulted_hold():
    """`_digest_wall_street` said "consensus hold" on every uncovered ticker because
    `rating` defaults to "hold" from `_consensus_to_key(None)`."""
    from app.services.agents.narrative_prompts import _digest_wall_street
    uncovered = _digest_wall_street({"wall_street_consensus": dict(_NO_COVERAGE_WS)})
    assert not any("consensus" in line for line in uncovered), uncovered
    covered = _digest_wall_street({"wall_street_consensus": dict(
        _NO_COVERAGE_WS, rating="buy", target_price=250.0, analyst_buy=20)})
    assert any("consensus buy" in line for line in covered), covered


def test_the_executive_digest_drops_the_defaulted_fair_value():
    """Same class as the defaulted hold: no DCF → `valuation_status` is only its
    "fair_value" default and must not read as a verdict."""
    from app.services.agents.narrative_prompts import _digest_wall_street
    none = _digest_wall_street({"wall_street_consensus": dict(_NO_COVERAGE_WS, dcf_measured=False)})
    assert none == [], none
    measured = _digest_wall_street({"wall_street_consensus": dict(
        _NO_COVERAGE_WS, dcf_measured=True, valuation_status="underpriced")})
    assert any("underpriced" in line for line in measured), measured
    legacy = _digest_wall_street({"wall_street_consensus": dict(_NO_COVERAGE_WS)})  # no flag
    assert any("fair_value" in line for line in legacy), legacy


def test_the_collector_marks_whether_a_dcf_was_measured():
    from app.services.agents.ticker_report_data_collector import _build_wall_street_sections
    _, with_dcf = _build_wall_street_sections(None, None, 100.0, 120.0, [])
    _, without = _build_wall_street_sections(None, None, 100.0, None, [])
    _, no_price = _build_wall_street_sections(None, None, 0.0, 120.0, [])
    assert with_dcf["dcf_measured"] is True
    assert without["dcf_measured"] is False and without["valuation_status"] == "fair_value"
    assert no_price["dcf_measured"] is False


def test_the_insight_prompt_states_a_real_rating():
    prompt = _insight_prompt(
        dict(_NO_COVERAGE_WS, rating="buy", target_price=250.0,
             low_target=180.0, high_target=310.0, analyst_buy=20)
    )
    assert "Consensus rating: buy" in prompt
    assert "20 Buy" in prompt
    assert "none published" not in prompt


# ── 4. Door four: iOS. Structural — a consumer cannot spell the fields out ──

def _strip_comments(src: str) -> str:
    """Every token asserted below appears verbatim in the comments explaining the fix."""
    return "\n".join(
        "" if l.strip().startswith("//") else re.sub(r"\s//.*$", "", l)
        for l in src.splitlines()
    )


def _decl_block(src: str, header: str) -> str:
    i = src.index(header)
    j = src.index("{", i)
    depth, k = 0, j
    while k < len(src):
        if src[k] == "{":
            depth += 1
        elif src[k] == "}":
            depth -= 1
            if depth == 0:
                return src[j:k + 1]
        k += 1
    raise AssertionError(f"unbalanced braces after {header!r}")


_VIEWMODEL = _REPO / "frontend/ios/ios/ViewModels/TickerDetailViewModel.swift"
_MODELS = _REPO / "frontend/ios/ios/Models/TickerDetailModels.swift"
_CONSENSUS_BAR = _REPO / "frontend/ios/ios/Views/Molecules/ReportConsensusBar.swift"


def test_the_chat_context_cannot_name_an_analyst_field():
    """Brace-bounded to `analysisContext`, or the scan passes on `financialsContext` below it."""
    block = _decl_block(
        _strip_comments(_VIEWMODEL.read_text()), "private var analysisContext: String?"
    )
    assert "groundingLines" in block, (
        "analysisContext renders the analyst fields itself again — it cannot see "
        "sectionAvailable/hasCoverage and will ship '$0 target' to a paid turn"
    )
    for banned in (
        "consensus.rawValue", "priceTarget.lowPrice", "priceTarget.averagePrice",
        "priceTarget.highPrice", "formattedUpside", "totalAnalysts",
    ):
        assert banned not in block, (
            f"analysisContext reads `{banned}` directly, bypassing the availability gate"
        )


def test_grounding_lines_are_gated_on_BOTH_flags():
    block = _decl_block(
        _strip_comments(_MODELS.read_text()), "var groundingLines: [String]?"
    )
    guard = block.index("guard")
    assert "sectionAvailable" in block[:guard + 120]
    assert "hasCoverage" in block[:guard + 120]
    assert "return nil" in block[guard:block.index("\n", guard) + 60]


def test_the_report_momentum_strip_is_gone():
    """The strip used to be GATED on coverage ("0 upgrades · 0 maintains · 0 downgrades" read as
    "no analyst moved" when we could not see analyst actions at all). Since 2026-09-26 the card is
    "Valuation & Institutions" and the whole analyst half — Momentum included — is removed for
    every report, old ones too (owner's decision; unlicensed FMP data). Brace-bound to the live
    view struct, so the `#Preview` mocks that still construct the DTO's momentum fields don't count."""
    block = _decl_block(
        _strip_comments(_CONSENSUS_BAR.read_text()), "struct ReportConsensusBar: View"
    )
    assert "hedgeFundsSection" in block, "brace-bound the wrong declaration"   # anti-vacuity
    for banned in ("momentumSection", "ReportMetricsStrip", "momentumUpgrades",
                   "momentumMaintains", "momentumDowngrades"):
        assert banned not in block, f"the report card renders analyst momentum again ({banned})"


def test_the_scanners_are_not_vacuous():
    """The helpers must actually bite — a `_decl_block` that returned the whole file, or a
    comment stripper that left prose in, would make every assertion above meaningless."""
    src = "// groundingLines everywhere\nlet a = 1 // groundingLines\n"
    assert "groundingLines" not in _strip_comments(src)

    body = _decl_block("func a() { X }\nfunc b() { Y }", "func a()")
    assert "X" in body and "Y" not in body

    for p in (_VIEWMODEL, _MODELS, _CONSENSUS_BAR):
        assert p.exists(), p


# ── MUTATION_LOG ────────────────────────────────────────────────────────────
#
# Broken by hand, observed to fail, restored (`.claude/rules/testing.md` §3). Run 2026-09-07.
#
#  1. `analysisContext` reverted to spelling the fields out
#     (`parts.append("Analyst Consensus: \(ar.consensus.rawValue) ...")`)
#       -> test_the_chat_context_cannot_name_an_analyst_field FAILED ✅
#  2. `groundingLines` gated on `hasCoverage` only, dropping `sectionAvailable` — the exact
#     half-fix that shipped: the card checked both, the AI checked neither
#       -> test_grounding_lines_are_gated_on_BOTH_flags FAILED ✅
#  3. `momentumSection`'s gate replaced with `if true`
#       -> test_the_report_momentum_strip_is_gated FAILED ✅
#     (2026-09-26: the strip was removed outright; the guard is now
#      test_the_report_momentum_strip_is_gone — a `momentumSection` computed property re-added
#      inside `struct ReportConsensusBar`, on a temp copy of the file -> FAILED ✅; the real file,
#      whose #Preview mocks still pass `momentumUpgrades: 0`, passes)
#  4. Stage-A prompt reverted to `if out.analyst_analysis:` — truthy on a response that is
#     ALWAYS present and always zeroed, which is the original bug verbatim
#       -> test_the_report_prompt_carries_no_fabricated_consensus FAILED ✅
#  5. The licence filter in `tools_for_asset_type` replaced with `if False:`
#       -> test_the_tool_is_not_even_offered_while_it_is_unlicensed FAILED ✅
#  6. `_wall_street_insight_prompt`'s new `if dist_parts or tgt:` replaced with `if True:`
#       -> test_the_insight_prompt_does_not_state_a_rating_nobody_published FAILED ✅
#
# The anti-vacuity companions (`..._still_returns_real_data...`,
# `..._still_carries_a_real_consensus`, `test_a_covered_licensed_response_IS_usable`) exist
# because the cheapest way to pass items 1-6 is to suppress the analyst block unconditionally,
# which would silently delete the feature the day the package is repurchased.
