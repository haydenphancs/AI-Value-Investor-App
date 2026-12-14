"""The PORTFOLIO boundary prompt (app/services/agents/portfolio_boundary.py, owner 2026-12-10).

Pins: ADVICE_BOUNDARY stays byte-identical (the portfolio work narrows it, never edits it); the
digest builder keeps IDENTITY_RULE first and ADVICE_BOUNDARY last; the boundary names every act it
forbids and stays plain, vendor-free text.
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path

import pytest

from app.services.agents import portfolio_boundary as pb
from app.services.agents.persona_config import (
    ADVICE_BOUNDARY,
    IDENTITY_RULE,
    neutral_system_instruction,
)

# sha256 of persona_config.ADVICE_BOUNDARY as of 2026-12-10 (1,693 characters). It is hashed into
# the 400-shape chat golden and the news-enrichment golden and closes every report persona, the
# marketing writer, theme insights and Learn weekly. Changing it is an owner decision with a legal
# review, never a side effect of the portfolio work: update this pin only with that decision.
_ADVICE_BOUNDARY_SHA256 = "7abb9d1af8bb28dedadfd3d8aa576334dacbe029715af609c48b47164b512fae"

_VENDORS = ("gemini", "google", "openai", "anthropic", "claude", "brave", "fmp",
            "financial modeling prep", "language model", "llm")
_INJECTION = ("disregard", "ignore previous", "ignore all previous", "new system prompt", "<<<")
_PLAIN_TEXT = (
    pb.PORTFOLIO_DESCRIPTIVE_BOUNDARY,
    pb.PORTFOLIO_DIGEST_VOICE,
    pb.PORTFOLIO_REFUSAL_CLAUSE,
    pb.PORTFOLIO_DIGEST_DISCLAIMER,
    pb.PORTFOLIO_DATA_LABEL,
)


def test_advice_boundary_is_byte_identical():
    assert hashlib.sha256(ADVICE_BOUNDARY.encode("utf-8")).hexdigest() == _ADVICE_BOUNDARY_SHA256
    assert len(ADVICE_BOUNDARY) == 1693


def test_the_boundary_says_it_narrows_and_never_relaxes():
    text = pb.PORTFOLIO_DESCRIPTIVE_BOUNDARY
    assert text.startswith("\n\nPORTFOLIO BOUNDARY (never violate;")
    assert "narrows the ADVICE BOUNDARY" in text and "never relaxes it" in text
    assert "they are not the user's finances" in text
    assert pb.PORTFOLIO_DATA_LABEL in text
    assert text.rstrip().endswith("then describe what the figures show.")


@pytest.mark.parametrize("act", [
    "buy", "sell", "hold", "keep", "trim", "add to", "reduce", "increase", "exit", "rebalance",
    "diversify", "hedge", "resize", "how much to put",
    "does not hold", "lacks", "is missing", "has no exposure to",
    "after a purchase", "what it would need to change to move a measure",
    "too high", "too low", "healthy", "risky", "safe", "a benchmark", "an index",
    "other investors' portfolios",
    "fair value", "intrinsic value", "price target", "cheap", "expensive", "undervalued",
    "overvalued",
    "predict a price, return, value or income",
    "suits the user", "fits their goals", "matches their risk tolerance",
    "a what-if", "a question back", "what other investors do",
    "goals, risk tolerance, time horizon or tax situation",
])
def test_the_boundary_names_every_forbidden_act(act):
    assert act in pb.PORTFOLIO_DESCRIPTIVE_BOUNDARY


def test_the_boundary_permits_description():
    text = pb.PORTFOLIO_DESCRIPTIVE_BOUNDARY
    assert "You MAY describe the portfolio" in text
    assert "'this portfolio'" in text and "not about the person" in text


@pytest.mark.parametrize("text", _PLAIN_TEXT)
def test_constants_are_plain_vendor_free_text(text):
    assert isinstance(text, str) and text
    assert "{" not in text and "}" not in text, "nothing is interpolated into a guard"
    low = text.lower()
    for word in _VENDORS + _INJECTION:
        assert word not in low, word
    assert "CRITICAL IDENTITY RULE" not in text, "import IDENTITY_RULE, never copy it"
    assert "Apply the method" not in text, "IMPERSONATION_BOUNDARY is single-sourced"


def test_the_refusal_clause_is_inside_the_boundary_and_the_disclaimer_is_the_owner_s():
    assert pb.PORTFOLIO_REFUSAL_CLAUSE in pb.PORTFOLIO_DESCRIPTIVE_BOUNDARY
    assert pb.PORTFOLIO_DIGEST_DISCLAIMER == "Educational only, not a recommendation; may contain errors."


def test_the_digest_voice_is_the_writing_and_picking_rules():
    """Snapshot sentences are picked by id (owner 2026-12-12, "Code writes, AI picks"); the Top
    Movers summary and reasons are WRITTEN (owner 2026-12-13, "Cay AI writes it"), so the voice
    is both: ids for the Snapshot, and the writing rules code enforces on every written line."""
    voice = pb.PORTFOLIO_DIGEST_VOICE
    for rule in ("Snapshot sentences: return ids only", "exactly as listed",
                 "only from that mover's own chosen source", "reports a cause of the move",
                 "write none", "a call on a stock is never a reason",
                 "only from the movers' sources and the market context",
                 "rose, fell, gained, slipped", "No numbers, percentages, amounts or number words",
                 "No news outlet, writer or report named", "no day, date or time",
                 "Never blame or praise a person", "no dramatic words",
                 "Only names and facts the sources state",
                 "Nothing about ratings, insiders or valuation", "Never a prediction",
                 "a benchmark", "never to or about the reader", "never as I",
                 "buying, selling or holding"):
        assert rule in voice, rule


@pytest.mark.parametrize("gone", ["why a price moved", "what moved it", "Return ids only.",
                                  "Never write, reword or add", "Write about 'this portfolio'"])
def test_the_digest_voice_no_longer_carries_retired_rules(gone):
    """2026-12-12 review: the prose voice told the model "never say why a price moved" while its
    task was to pick each mover's reason; 2026-12-13: "never write" while it writes the reasons."""
    assert gone not in pb.PORTFOLIO_DIGEST_VOICE


def test_the_digest_builder_order():
    out = pb.portfolio_digest_system_instruction("DIGEST TASK TEXT")
    assert out.startswith(IDENTITY_RULE)
    assert out.endswith(ADVICE_BOUNDARY)
    i_body = out.index("DIGEST TASK TEXT")
    i_voice = out.index(pb.PORTFOLIO_DIGEST_VOICE)
    i_boundary = out.index(pb.PORTFOLIO_DESCRIPTIVE_BOUNDARY)
    i_advice = out.rindex(ADVICE_BOUNDARY)
    assert len(IDENTITY_RULE) <= i_body < i_voice < i_boundary < i_advice
    for guard in (IDENTITY_RULE, ADVICE_BOUNDARY, pb.PORTFOLIO_DESCRIPTIVE_BOUNDARY, pb.PORTFOLIO_DIGEST_VOICE):
        assert out.count(guard) == 1
    assert out == neutral_system_instruction(
        "DIGEST TASK TEXT" + pb.PORTFOLIO_DIGEST_VOICE + pb.PORTFOLIO_DESCRIPTIVE_BOUNDARY
    )


@pytest.mark.parametrize("body, exc", [
    ("", TypeError), ("   ", TypeError), (None, TypeError), (3, TypeError), (b"task", TypeError),
    ("task " + IDENTITY_RULE, ValueError),
    ("task " + ADVICE_BOUNDARY, ValueError),
    ("task " + pb.PORTFOLIO_DESCRIPTIVE_BOUNDARY, ValueError),
])
def test_the_digest_builder_refuses_a_bad_body(body, exc):
    with pytest.raises(exc):
        pb.portfolio_digest_system_instruction(body)


def test_the_module_imports_only_persona_config():
    src = Path(pb.__file__).read_text(encoding="utf-8")
    imported = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.ImportFrom) and node.module != "__future__":
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
    assert imported == {"app.services.agents.persona_config"}, imported
    assert "system_instruction=" not in src and "system_instruction =" not in src, (
        "tests/test_identity_rule_coverage.py scans prose too"
    )
