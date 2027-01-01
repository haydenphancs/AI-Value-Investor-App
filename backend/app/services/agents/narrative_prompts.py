"""
Narrative Prompts — Stage B per-field micro-prompts.

After Stage A returns the structured shell (scores, categorized
bullets, moat dimensions, risk factors, etc.), Stage B fires N
parallel `gemini.generate_text` calls — one per narrative field —
each with:
  - The persona system prompt (carries the Cay AI identity rule)
  - The persona's narrative_lens injected into the field instruction
  - A style brief (anti-cliché, anti-hedging, sharp PM voice)
  - A length brief (sentence count + word cap)
  - The specific data points relevant to *that* field (no need to
    dump the whole financial context into every micro-prompt)

This separation means one bad narrative does NOT break the report —
each gather() call falls back to a clearly honest sentinel string,
and the structural shell from Stage A is the only single point of
failure for the response shape.

Total wall time for Stage B ≈ slowest single Gemini call (~3-5s)
since every job runs concurrently. The Gemini client's prompt cache
de-dupes when the same (prompt, system_instruction) pair repeats
across two persona runs of the same ticker.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import statistics
from bisect import bisect_right
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from app.config import settings
from app.integrations.gemini import GeminiClient
from app.log_redaction import redact_secrets
from app.services._insider_common import (
    INSIDER_MOTIVE_NOTE, ensure_insider_label, insider_count_text, insider_prompt_notes,
)
from app.services.financials_metric_gate import names_excluded_metric, without_excluded_metrics
from app.services.agents.persona_config import PersonaConfig
# Reuse the headline scorer's per-vital reader so the Bull/Bear point count is
# driven by the EXACT same 0-10 module substrate that drives the quality score.
from app.services.agents.persona_scoring import (
    _vital_score,
    score_coverage_note,
    unrated_score_parts,
)
from app.services.report_degradation import _mark_degraded
from app.utils.peer_wording import peer_worded_metric_name
from app.utils.currency import currency_code, money_prefix

logger = logging.getLogger(__name__)


# "Insider Ownership" (the Insiders & Ownership snapshot's WIRE name) is 100% minus the free
# float — insiders AND strategic holders (a parent company, a founder's trust, a government
# stake) — not what insiders own. The report's four Fundamentals & Growth cards do not carry
# that metric today; should one ever reach a REPORT-MODEL surface (the card-values block,
# the thesis digest), the model reads this honest label. What the model reads only: the
# wire label, every stored report and every iOS build keep "Insider Ownership". Same words
# as chat (`chat_service._CHAT_INSIDER_OWNERSHIP_LABEL`; a test pins them equal).
REPORT_INSIDER_OWNERSHIP_LABEL = "Held outside the public float (insiders + strategic holders)"
_REPORT_MODEL_METRIC_RENAMES = {"insider ownership": REPORT_INSIDER_OWNERSHIP_LABEL}


def report_model_metric_name(metric: Any) -> str:
    """A snapshot / card metric's name as the REPORT model reads it: peer-worded (an industry
    median named as the industry's), then the model-only renames above. Never raises; never
    used for a wire label."""
    name = peer_worded_metric_name(metric)
    return _REPORT_MODEL_METRIC_RENAMES.get(" ".join(name.split()).lower(), name)


# ── Honest fallbacks (visible to the user when Gemini fails) ──────────


FALLBACK = {
    "executive_summary_text": (
        "Live commentary unavailable. Numbers below reflect the latest filings."
    ),
    "overall_assessment_text": "Quality scoring updated; narrative unavailable.",
    "revenue_analysis_note": None,
    "revenue_forecast_insight": (
        "Forecast reflects analyst estimates; commentary unavailable."
    ),
    "moat_durability_note": "Data unavailable for this ticker.",
    "moat_competitive_insight": "Data unavailable for this ticker.",
    "macro_intelligence_brief": (
        "Macro commentary unavailable. Risk factors above are sourced from "
        "filings and macro data."
    ),
    "price_action_narrative": (
        "Price chart shown above; commentary unavailable."
    ),
    "key_management_insight": "Data unavailable for this ticker.",
    "insider_key_insight": (
        "Insider data refreshed; commentary unavailable."
    ),
    "critical_factor_description": "Signal unavailable for this factor.",
    "critical_factor_watch": None,
    "wall_street_insight": None,
    "hidden_market_signals_insight": "",
}


# ── Style brief shared across all narrative prompts ───────────────────


_STYLE_BRIEF = """STYLE: Catchy, punchy, plain English. Sound like a sharp portfolio manager talking to a smart friend: confident, specific, never marketing speak. NEVER use clichés ("strong tailwinds", "well positioned", "going forward", "in the long run", "robust", "best in class"). NEVER hedge ("could potentially", "may possibly", "it remains to be seen"). Cite a concrete number when one is available in the data.

PUNCTUATION: Never use a dash as punctuation: no em dash, no en dash, no hyphen. Replace any dash break with a comma, semicolon, or period. Write compound terms as two words (e.g. "short selling"). Write ranges with "to" (e.g. "10 to 20%"). Write negative values with a word before the digits (e.g. "negative 27.6%", "down 8%", "fell 3%"), never with a minus sign.

NUMBERS: Always write numbers as digits, exactly as the data shows them (e.g. "38%", "0.02", "33.70"). NEVER spell a number out in words ("thirty eight percent", "zero point zero two" are wrong). Keep the unit exactly as shown ("43.1B", "5.1M shares"); never expand it into a long row of digits ("43100000000" is wrong).

PERSONA VOICE: Stay in character as {persona_name}. Apply your lens ({narrative_lens}) but never name yourself, never mention the underlying technology, model, or AI provider, and never say "as an AI".

OUTPUT: Return ONLY the requested text. Never introduce yourself or mention Cay AI, Caydex, or being an AI; begin directly with the analysis. No JSON, no markdown, no quotes, no preamble like "Here is" or "The narrative is". Just the prose."""


def _style_block(persona: PersonaConfig) -> str:
    return _STYLE_BRIEF.format(
        persona_name=persona.display_name,
        narrative_lens=persona.narrative_lens or "your investment philosophy",
    )


def _excluded_rows_of(shell: Dict[str, Any]) -> List[str]:
    """The `score_excluded_rows` the collector recorded for this report, [] for every other."""
    inputs = shell.get("_scoring_inputs") if isinstance(shell, dict) else None
    signals = inputs.get("_style_signals") if isinstance(inputs, dict) else None
    rows = signals.get("excluded_rows") if isinstance(signals, dict) else None
    return rows if isinstance(rows, list) else []


# What steers a persona towards a measure that says nothing about a bank or an insurer.
_EXCLUDED_LENS_RE = re.compile(
    r"debt|lever|net cash|interest coverage|gross margin|free cash flow|FCF|owner earnings",
    re.I,
)


def _lens_items(items: Any, excluded: bool, limit: int) -> List[str]:
    """The first ``limit`` of a persona's priorities, skipping those a financial company's
    score leaves out, so the next ones move up."""
    usable = [i for i in items if not (excluded and _EXCLUDED_LENS_RE.search(i))]
    return usable[:limit]


def _lens_directive(
    persona: PersonaConfig,
    *,
    want_bull: bool = False,
    want_bear: bool = False,
    want_metrics: bool = True,
    want_flags: bool = False,
    excluded: bool = False,
) -> str:
    """Compact, persona-specific steering built from the structured style fields
    (bull/bear priorities, signature metrics, red flags). Injected ONLY into the
    few builders where the persona genuinely reorders the evidence, so each
    persona leads with different points and cites its own metrics. Stays
    analytical — never a buy/sell directive. Returns "" when the persona carries
    no structured fields (fallback safety)."""
    lines = []
    bull = _lens_items(persona.bull_priority or [], excluded, 3)
    bear = _lens_items(persona.bear_priority or [], excluded, 3)
    metrics = _lens_items(persona.key_metrics or [], excluded, 4)
    flags = _lens_items(persona.red_flags or [], excluded, 3)
    if want_bull and bull:
        lines.append("Lead the bull read with: " + "; ".join(bull) + ".")
    if want_bear and bear:
        lines.append("Lead the bear read with: " + "; ".join(bear) + ".")
    if want_metrics and metrics:
        lines.append(
            "When a number fits, anchor on one of your signature metrics: "
            + ", ".join(metrics) + "."
        )
    if want_flags and flags:
        lines.append("Give weight to your red flags: " + "; ".join(flags) + ".")
    if not lines:
        return ""
    return (
        "LENS PRIORITIES (rank persona-relevant signals above generic ones of "
        "equal magnitude; stay analytical, never a buy/sell/hold call):\n"
        + "\n".join(lines)
    )


def _length_brief(sentences: int, word_cap: int) -> str:
    s = "1 sentence" if sentences == 1 else f"exactly {sentences} sentences"
    return f"LENGTH: Write {s}, total under {word_cap} words."


# ── Cross-section coherence + grounding (shared across insight prompts) ─

# Canonical anti-fabrication rule for any insight that cites values rendered in
# its own section (overall_assessment, wall_street, …). Keeps the "cite what the
# user sees, never invent or recompute" discipline worded identically everywhere.
def _displayed_values_grounding(block_name: str) -> str:
    return (
        f"Grounding rule — STRICT: any number you cite MUST come verbatim from the "
        f"{block_name} below. NEVER invent or recompute a value shown there; if a "
        f"value reads '—' / 'N/A' / 'no coverage', pick a different anchor rather "
        f"than fabricating one."
    )


def _related_context_block(topic: str, context: str) -> str:
    """Wrap a cross-section digest slice in a clearly-labeled, anchored block so
    the insight can stay consistent with related sections WITHOUT drifting onto
    them. Returns "" when there's no context (the insight then stays siloed)."""
    if not context.strip():
        return ""
    return (
        f"\nRELATED CONTEXT (for coherence only — your insight is still about "
        f"{topic}; use these numbers only to stay consistent with the rest of the "
        f"report, do NOT pivot to them as your subject):\n{context}\n"
    )


# ── Output post-processing ────────────────────────────────────────────


_QUOTE_CHARS = ("“", "”", "‘", "’", '"', "'", "`")


_DASH_AS_MINUS_RE = re.compile(r"(?:(?<=^)|(?<=[^\d%\s]\s)|(?<=\())[‒–](?=[$€£¥]?\d)")

# Labels the model puts in FRONT of an answer ("Bull case:", "Watch:", "Here is the point:").
# Never a metric name: "Free cash flow:" says what its figure measures (2026-12-20).
_SCAFFOLD_LABEL_RE = re.compile(
    r"^(?:(?:the\s+)?(?:bull|bear)(?:\s+(?:case|point))?|title|description|watch|signal|"
    r"point|insight|summary|executive\s+summary|(?:key\s+)?takeaway|narrative|answer|output|analysis|overview|verdict|note|"
    r"here(?:['’]s|\s+is|\s+are)[A-Za-z ]{0,40})(?:\s+\d{1,2})?:\s+",
    re.I,
)
# Any other short plain-word label, kept when a figure follows: it is then the metric's name
# ("Net margin: -20.09%" used to become "20.09%").
_LEADING_LABEL_RE = re.compile(
    r"^[A-Za-z][A-Za-z ]{1,30}:\s+(?!\s|[-+~(−–]{0,2}(?:[A-Z]{3}\s?)?[$€£¥]?\d)"
)
# The card's own title in front of its text, with a figure after it ("Price Action: 28% drop"):
# a title, never a metric's name. Not used where the line has no header (`keep_label`), as
# there "Price Action: down 28%" is the only word on what fell.
_SECTION_LABEL_RE = re.compile(
    r"^(?:price\s+action|(?:recent\s+)?price\s+movement|revenue\s+engine|"
    r"fundamentals(?:\s+(?:and|&)\s+growth)?|future\s+forecast|key\s+management|"
    r"insider\s+(?:and|&)\s+management|moat\s+(?:and|&)\s+competition|"
    r"macro\s+(?:and|&)\s+geopolitical|wall\s+street\s+consensus|hidden\s+market\s+signals|"
    r"(?:[A-Za-z&]+\s+){1,4}(?:insight|summary|analysis\s+note)):\s+",
    re.I,
)
# A leading bullet. A hyphen glued to a figure is that figure's minus sign ("-$4.9B",
# "-20.09%", "-TWD 394M"), never a bullet.
_LEADING_BULLET_RE = re.compile(r"^(?:[*•]+\s*|-\s+|-(?=[A-Za-z*])(?![A-Z]{3}\s?\d))+")

# A whole number of seven or more digits, plain or comma-grouped, not part of a decimal.
_RAW_INT = r"(\d{7,15}|\d{1,3}(?:,\d{3}){2,4})(?!\d|[.,]\d)"
_RAW_DOLLARS_RE = re.compile(
    r"\$\s?" + _RAW_INT + r"(?:\s+dollars\b)?(?!\s*(?:thousand|million|billion|trillion)\b|\s?[KMBT]\b)",
    re.I,
)
_RAW_DOLLAR_WORDS_RE = re.compile(
    r"(?<![\w.,$])(?<![A-Z]{3}\s)" + _RAW_INT + r"\s+(?:(?:US|U\.S\.)\s+)?dollars\b")
_RAW_SHARES_RE = re.compile(r"(?<![\w.,$])" + _RAW_INT + r"(\s+(?:net\s+)?shares\b)", re.I)


def _compact_int(digits: str) -> str:
    """"43100000000" → "43.1B", "5,100,000" → "5.1M"; 999,960,000 is "1.0B", never "1000.0M"."""
    n = int(digits.replace(",", ""))
    if n >= 999_950_000_000:
        return f"{n / 1e12:.2f}T"
    if n >= 999_950_000:
        return f"{n / 1e9:.1f}B"
    return f"{n / 1e6:.1f}M"


def _compact_raw_integers(text: str) -> str:
    """Shorten a long raw amount the model expanded from a compact one ("43100000000 dollars",
    "5100000 shares"; served 2026-12). Only beside "$", "dollars" or "shares", so a CIK, a
    NAICS code, a year or a foreign-currency amount is never touched."""
    if not re.search(r"\d{7}|\d,\d{3},\d{3}", text):
        return text
    out = _RAW_DOLLARS_RE.sub(lambda m: f"${_compact_int(m.group(1))}", text)
    out = _RAW_DOLLAR_WORDS_RE.sub(lambda m: f"${_compact_int(m.group(1))}", out)
    return _RAW_SHARES_RE.sub(lambda m: f"{_compact_int(m.group(1))}{m.group(2)}", out)


def _strip_dashes(text: str) -> str:
    """Bulletproof backstop for the STYLE no-dash rule: guarantee no em dash,
    en dash, figure dash, horizontal bar, or spaced connector hyphen survives
    in narrative output, whatever the model does. Em/figure/bar dashes are
    clause connectors and become a comma; an en dash between digits is a range
    and becomes "to" (else a comma); a spaced ASCII hyphen becomes a comma.
    Unspaced hyphens ("10-20", "Coca-Cola") and a minus inside a number ("-8%")
    are LEFT intact so numbers and proper nouns are never mangled."""
    if not text:
        return text
    # An en dash glued to the front of a figure, with no number before it, is its minus sign.
    out = _DASH_AS_MINUS_RE.sub("-", text)
    out = re.sub(r"\s*[‒—―]\s*", ", ", out)
    out = re.sub(r"(?<=\d)\s*–\s*(?=\d)", " to ", out)
    out = re.sub(r"\s*–\s*", ", ", out)
    out = re.sub(r"\s+-\s+", ", ", out)
    out = re.sub(r"\s*,(?:\s*,)+", ",", out)   # collapse doubled commas
    out = re.sub(r"\s+,", ",", out)            # no space before a comma
    out = re.sub(r"\s{2,}", " ", out)
    return re.sub(r"^[\s,]+", "", out).strip()


def _post_process(
    text: str, word_cap: Optional[int] = None, *, keep_label: bool = False,
) -> str:
    """Strip stray markdown, leading labels, enclosing quotes; cap words.

    ``keep_label`` (thesis points, critical factors) drops scaffold labels only: those lines
    render with no header, so "Free Cash Flow: …" is the reader's only clue to the figure."""
    if not text:
        return ""
    # Bold markers first: "**Bull case:** …" hid its label and left "Bull case:** …".
    out = text.replace("**", "").strip()

    # Drop a leading "Foo:" label if Gemini ignored the no-preamble rule.
    out = _SCAFFOLD_LABEL_RE.sub("", out, count=1)
    if not keep_label:
        # One label, never two: after the card's title, "The cause is clear:" is the answer.
        out, titled = _SECTION_LABEL_RE.subn("", out, count=1)
        if not titled:
            out = _LEADING_LABEL_RE.sub("", out, count=1)

    # Strip enclosing quotes (matched or mismatched smart quotes).
    while out and out[0] in _QUOTE_CHARS and out[-1] in _QUOTE_CHARS:
        out = out[1:-1].strip()

    # Strip any markdown bullets/asterisks/code fences that leaked through.
    out = _LEADING_BULLET_RE.sub("", out)
    out = out.replace("```", "").strip()

    # Bulletproof backstop for the STYLE no-dash rule (see _strip_dashes).
    out = _strip_dashes(out)
    out = _compact_raw_integers(out)

    # A self-introduction ("Yes, I'm Cay AI, an AI system by Caydex.") answers a
    # question no one asked: the identity rule rides in every persona system prompt.
    out = _strip_self_intro(out)

    # A lone "-" or "…" is an empty answer: the caller then uses its honest fallback.
    if not re.search(r"[^\W_]", out):
        return ""

    if word_cap and word_cap > 0:
        out = _fit_whole_sentences(out, word_cap)

    return out


# Over its cap, a narrative is kept whole up to this multiple of the cap: the cap is a
# length GOAL the prompt states, not a display limit (owner 2026-12-07: "we should show
# everything out"). Past it, only whole sentences are kept.
_WORD_CAP_SOFT_CEILING = 1.5
# Runaway backstop: only a text with no sentence end within this multiple is cut
# mid-sentence (word boundary, no "…").
_WORD_CAP_RUNAWAY = 3

# A sentence-end CANDIDATE: . ! or ? (optionally followed by a closing quote/paren) then
# whitespace or the end of the text. "37.9", "0.02" and "33.70x" never match.
# `_sentence_ends` then refuses abbreviations, initials and ellipses.
_SENTENCE_END = re.compile(r"[.!?][\"'”’)\]]*(?=\s|$)")
# A period after one of these is not a sentence end ("Apple Inc. earns…").
_ABBREVIATIONS = frozenset({
    "inc", "corp", "co", "ltd", "llc", "plc", "lp", "sa", "ag", "nv", "bv",
    "vs", "etc", "approx", "est", "avg", "no", "st", "mr", "mrs", "ms", "dr", "jr", "sr",
})
# Dotted initials: "U.S.", "U.K.", "e.g.", "i.e.", "a.m.".
_DOTTED_INITIALS = re.compile(r"^(?:[A-Za-z]\.){2,}$")
# One capital and a period is a person's initial ("Michael S. Dell"), except after a word that
# takes a letter ("Class A. Dell …") or before a word that opens sentences ("rated A. The …").
_TAKES_A_LETTER = frozenset(
    "appendix arm category class cohort exhibit fund gen generation grade group hepatitis level "
    "model option part phase plan product rated rating schedule series tier trust type vitamin".split()
)
_OPENS_A_SENTENCE = frozenset(
    "a after all also although an analysts and as at before both but buybacks by capital cash "
    "debt despite dilution directors dividends each earnings even executives for from growth he "
    "her his holders however if in insider insiders investors it its management margins meanwhile "
    "most net new no nobody none not now of officers on one only open or other over recent revenue "
    "sales selling share shareholders shares she since so some still that the their there these "
    "they this those though to two under until when while with without yet".split()
)


def _sentence_ends(text: str) -> List[int]:
    """Offsets just past each real sentence end in ``text``.

    A candidate counts only at the end of the text, or when the next character is
    not a lowercase letter, and (for a period) when the word it closes is not an
    abbreviation, a person's initial, a dotted initial or an ellipsis."""
    ends: List[int] = []
    for m in _SENTENCE_END.finditer(text):
        end = m.end()
        tail = text[end:].lstrip()
        if not tail:
            ends.append(end)
            continue
        if tail[0].islower():
            continue
        if text[m.start()] == ".":
            words = text[: m.start() + 1].split()[-2:]
            token = words[-1].lstrip("\"'“‘(")
            if token.endswith(".."):
                continue
            if (len(token) == 2 and token[0].isupper()
                    and words[0].strip("\"'“‘(,").lower() not in _TAKES_A_LETTER
                    and re.split(r"[^\w'’-]", tail, maxsplit=1)[0].lower() not in _OPENS_A_SENTENCE):
                continue
            if _DOTTED_INITIALS.match(token) or token[:-1].lower() in _ABBREVIATIONS:
                continue
        ends.append(end)
    return ends


def _fit_whole_sentences(text: str, word_cap: int) -> str:
    """Fit ``text`` to ``word_cap`` WITHOUT ever cutting mid-sentence or adding "…".

    - within ``word_cap × _WORD_CAP_SOFT_CEILING`` words → the whole text;
    - longer → the longest run of complete sentences within that ceiling, or the
      first sentence whole when it alone is longer (a run that would keep under half
      the cap is extended to the next sentence end instead);
    - no sentence end within ``word_cap × _WORD_CAP_RUNAWAY`` words (a runaway) →
      cut at that word count on a word boundary.
    """
    words = text.split()
    ceiling = max(word_cap, int(word_cap * _WORD_CAP_SOFT_CEILING))
    if len(words) <= ceiling:
        return text

    runaway = word_cap * _WORD_CAP_RUNAWAY
    ends = _sentence_ends(text)
    best: Optional[int] = None
    for end in ends:
        if len(text[:end].split()) <= ceiling:
            best = end
        else:
            break
    if best is None or len(text[:best].split()) < word_cap / 2:
        later = [e for e in ends if (best is None or e > best)
                 and len(text[:e].split()) <= runaway]
        if later:
            best = later[0]
    if best is not None:
        return text[:best].strip()

    logger.warning(
        f"Stage-B narrative has no sentence end within {runaway} words "
        f"({len(words)} words) — cut at a word boundary"
    )
    return " ".join(words[:runaway]).rstrip(",;:")


# A LEADING self-introduction (RKLB 2026-12-07: "Yes, I'm Cay AI, an AI system by
# Caydex. Rocket Lab lands…"). The identity rule rides in every persona system prompt
# and the model sometimes answers it unasked. Only the OPENING is touched, and only the
# intro itself: analysis that shares its sentence is kept ("I'm Cay AI, and margins are
# 38%." → "Margins are 38%."). A mention of Caydex mid-text is never touched.
_INTRO_QUOTES = r"[\"'“‘”’*_]*"
_INTRO_LEAD = (r"(?:(?:yes|sure|hi|hello|hey|certainly|of\s+course)(?:\s+there)?\b"
               r"[\s,.!:;]*)?")
_INTRO_TAIL = (r"(?:['’]s\s+(?:read|take|view))?"
               r"(?:\s*,?\s*an?\s+(?:ai|artificial\s+intelligence)"
               r"(?:\s+(?:system|assistant|agent|model))?)?"
               r"(?:\s*,?\s*(?:by|from)\s+caydex(?:\s+inc\.?)?)?"
               r"(?:\s+here)?(?:\s+sees\s+it)?(?:\s*,?\s*here\s+to\s+help)?")
# The model naming ITSELF: a verb/"as" in front, or "Cay AI here / by Caydex / an AI".
_INTRO_CORE = (r"(?:(?:(?:i\s*['’]?\s*m|i\s+am|this\s+is|here\s+is|meet|as)\s+cay\s*ai\b"
               + _INTRO_TAIL + r")"
               r"|(?:cay\s*ai\b(?=\s*,?\s*(?:here|by\s+caydex|an?\s+(?:ai|artificial\s+intelligence)\b))" + _INTRO_TAIL + r"))")
_SELF_INTRO = re.compile(
    r"^\s*" + _INTRO_QUOTES + _INTRO_LEAD + _INTRO_QUOTES + _INTRO_CORE + _INTRO_QUOTES
    + r"(?:[.!?]+" + _INTRO_QUOTES + r"(?:\s+|$)"          # a whole intro sentence
    + r"|\s*[,;:]\s*(?:and\s+)?|\s+and\s+)",               # an intro clause
    re.IGNORECASE,
)


def _strip_self_intro(text: str) -> str:
    """Drop a leading self-introduction the model added to analysis text. Returns ""
    when the text was nothing but an introduction (the caller then takes its fallback)."""
    if not text:
        return text
    m = _SELF_INTRO.match(text)
    if not m:
        return text
    rest = re.sub(r"^[\"'”’*_]+\s*", "", text[m.end():].lstrip())
    first = rest.split(" ", 1)[0]
    if first.isalpha() and first.islower():   # "margins" → "Margins"; never "iPhone"
        rest = rest[:1].upper() + rest[1:]
    logger.warning(f"Stage-B narrative opened with a self-introduction — stripped: {text[:80]!r}")
    return rest


# ── NarrativeJob: a single Stage-B call ───────────────────────────────


@dataclass
class NarrativeJob:
    """One Stage-B Gemini call. `apply` writes the result into the shell.

    Each job is independent — failures fall back to `fallback_value`
    so a single Gemini timeout never breaks the overall response.
    """
    label: str
    prompt: str
    word_cap: int
    apply: Callable[[Any], None]
    fallback_value: Any
    # Some fields (guidance_quote, wall_street_insight, ownership_note) are
    # legitimately optional. When True, an empty/whitespace response
    # becomes None instead of the fallback string.
    nullable: bool = False
    # Optional deterministic check on the cleaned text (e.g. the price-action guard).
    # Runs in its own try/except: a bug in it keeps the model text, never the fallback.
    postprocess: Optional[Callable[[str], str]] = None


# When `evidence` is hoisted into a Gemini CachedContent, each per-field
# prompt's inline evidence block is replaced with this pointer (the real
# evidence is the cached prefix the model sees first). Exact-substring replace,
# so a builder that doesn't embed `evidence` is simply left untouched.
_EVIDENCE_POINTER = "[see FINANCIAL EVIDENCE provided above]"


# ── Thinking budgets for the report path (SYSTEM_DESIGN_GUIDELINES 9b.7) ─────
#
# These live here, not in the two services that use them, because this module is
# the only one of the three that already imports `settings` — and both
# `ticker_report_service` and `research_agent` already import several names from
# here, so it adds no coupling.
#
# FUNCTIONS, resolved at call time — never module-level constants. A constant
# computed at import time cannot be monkeypatched, which would silently make the
# "a negative setting restores the model default" test assert nothing.


def _resolve_budget(value: int) -> Optional[int]:
    """Negative -> None (leave the model's own default alone). 0 -> no thinking.

    Mapping negative to None reproduces the pre-cap code path byte for byte,
    rather than relying on Gemini's own `-1` = "dynamic thinking" convention.
    """
    return None if value < 0 else value


def narrative_thinking_budget() -> Optional[int]:
    """Stage B — the ~14-18 word-capped narrative jobs."""
    return _resolve_budget(settings.REPORT_NARRATIVE_THINKING_BUDGET)


def stage_a_thinking_budget() -> Optional[int]:
    """Stage A — the structural JSON shell."""
    return _resolve_budget(settings.REPORT_STAGE_A_THINKING_BUDGET)


def _text_setting(name: str) -> Optional[str]:
    """A model / thinking-level setting as text, read at CALL time (a test or a Railway change
    takes effect without a re-import). None when unset or blank. A non-text value cannot pass
    `config.Settings`' validation; if one appears anyway (a hand-patched settings object), it is
    ignored with a warning and the call goes out exactly as it does with the setting unset."""
    value = getattr(settings, name)
    if value is None:
        return None
    if not isinstance(value, str):
        logger.warning("[report-model-setting] %s=%r ignored (not text)", name, value)
        return None
    return value.strip() or None


def stage_a_model_kwargs() -> Dict[str, Any]:
    """Stage A's model override for `generate_json`: `{"model_name": REPORT_STAGE_A_MODEL}` when
    set, else `{}` — so the default call is byte-identical to before the setting existed (the
    client default, GEMINI_MODEL), and a strict test fake without `model_name` still works."""
    model = _text_setting("REPORT_STAGE_A_MODEL")
    return {"model_name": model} if model else {}


def synthesis_model_kwargs() -> Dict[str, Any]:
    """The two post-assembly syntheses' (`synthesize_core_thesis`, `synthesize_critical_factors`)
    overrides: `model_name=REPORT_SYNTHESIS_MODEL` and `thinking_level=
    REPORT_SYNTHESIS_THINKING_LEVEL`, each only when set. `{}` by default, so neither the request
    nor the response-cache key changes until the owner sets one. The level reaches the wire only
    on a model that accepts it (`gemini._thinking_config`); these calls send no budget."""
    kwargs: Dict[str, Any] = {}
    model = _text_setting("REPORT_SYNTHESIS_MODEL")
    if model:
        kwargs["model_name"] = model
    level = _text_setting("REPORT_SYNTHESIS_THINKING_LEVEL")
    if level:
        kwargs["thinking_level"] = level
    return kwargs


def agentic_thinking_budget() -> Optional[int]:
    """The deep-research tool loop (`ResearchAgent._agentic_research`) — up to five
    calls per deep report that had no budget knob at all until 2026-09-11."""
    return _resolve_budget(getattr(settings, "REPORT_AGENTIC_THINKING_BUDGET", 0))


@dataclass(frozen=True)
class NarrativeRunOutcome:
    """How one Stage B run ended.

    `required` counts the non-nullable jobs, `fell_back` those that ended on their honest
    fallback, through a failed call or an empty answer. A nullable field opting out is an
    answer, not a failure, so nullable jobs count on neither side.
    """
    required: int = 0
    fell_back: int = 0


# A report is refunded, not delivered, when Stage B lost at least this share of its required
# sections and at least this many of them (owner, 2026-11-05: "Half or more"). One or two
# stray misses still ship with their honest fallback; a report that is mostly "Data
# unavailable" is a non-delivery, the same bug as a degraded Stage A one stage later.
STAGE_B_OUTAGE_SHARE = 0.5
STAGE_B_OUTAGE_MIN_JOBS = 2


def stage_b_outage_reason(outcome: Any, *, ticker: str, persona: str) -> Optional[str]:
    """The degrade reason when a Stage B run lost too much to deliver, else None.

    Anything but a `NarrativeRunOutcome` reads as no outage. This logs the one ERROR for an
    outage: `DegradedReportError` is a WARNING at its two log sites, so an outage logged
    nowhere else would raise no Sentry event at all.
    """
    if not isinstance(outcome, NarrativeRunOutcome) or outcome.fell_back <= 0:
        return None
    share = outcome.fell_back / max(outcome.required, 1)
    if outcome.fell_back >= STAGE_B_OUTAGE_MIN_JOBS and share >= STAGE_B_OUTAGE_SHARE:
        logger.error(
            "[report-stage-b-outage] ticker=%s persona=%s fell_back=%d required=%d: too "
            "many sections lost, not delivering this report",
            ticker, persona, outcome.fell_back, outcome.required,
        )
        return "stage_b_outage"
    logger.warning(
        "[report-stage-b-partial] ticker=%s persona=%s fell_back=%d required=%d: "
        "delivering with these sections on their fallback",
        ticker, persona, outcome.fell_back, outcome.required,
    )
    return None


# Recorded in the report's lost sections for a run below the refund line that still lost two
# or more. The buyer keeps a report they were billed for, but it is shared with nobody: a hole
# this size is the same case as a Financials section lost to a degraded upstream build, and a
# shared cache would serve it free, and re-sell it, until the next close.
STAGE_B_PARTIAL_SECTION = "stage_b:narratives"


def stage_b_is_partial(outcome: Any) -> bool:
    """A delivered run that lost too much to share. Ask only after `stage_b_outage_reason`."""
    return (
        isinstance(outcome, NarrativeRunOutcome)
        and outcome.fell_back >= STAGE_B_OUTAGE_MIN_JOBS
    )


def thesis_empty_reason(report: Any, *, ticker: str, persona: str) -> Optional[str]:
    """The degrade reason when the bull or bear case came out empty, else None.

    Stage A's thesis is the fallback for `synthesize_core_thesis`, so a Stage A answer with an
    unusable thesis plus a failed synthesis left a report with no thesis at all, and nothing
    downstream checks for that: it validates, bills and caches. An assembled report always
    holds `core_thesis`, so a missing key is a stub, not an empty thesis.
    """
    thesis = report.get("core_thesis") if isinstance(report, dict) else None
    if not isinstance(thesis, dict) or (thesis.get("bull_case") and thesis.get("bear_case")):
        return None
    logger.error(
        "[report-thesis-empty] ticker=%s persona=%s: no bull or bear case survived, not "
        "delivering this report",
        ticker, persona,
    )
    return "thesis_empty"


async def run_narrative_jobs(
    jobs: List[NarrativeJob],
    gemini: GeminiClient,
    persona: PersonaConfig,
    evidence: str = "",
) -> NarrativeRunOutcome:
    """Execute every job in parallel. Each job's result lands in-place
    via `apply`; failures use the job's `fallback_value`.

    When context caching is enabled AND a cache is created successfully, the
    shared `evidence` + persona system prompt are uploaded ONCE and every call
    bills only its per-field instruction plus the cached prefix (at the
    discounted read rate). A per-call cache hiccup falls back to the inline
    path (full quality); only a failure of BOTH paths lands on the honest
    sentinel. So caching is a pure cost optimization — it can never degrade the
    report on its own.

    Never raises — even a total Gemini outage just leaves every narrative field
    on its honest fallback. The returned `NarrativeRunOutcome` says how many that was, so
    the orchestrators can refuse a report that is mostly fallbacks.
    """
    if not jobs:
        return NarrativeRunOutcome()

    required = sum(1 for job in jobs if not job.nullable)
    fell_back = 0

    use_cache = bool(evidence) and getattr(
        settings, "GEMINI_CONTEXT_CACHE_ENABLED", True
    )
    cache_handle = (
        await gemini.create_narrative_cache(persona.system_prompt, evidence)
        if use_cache else None
    )

    # ⚠️ BOTH paths below take the SAME budget. The inline call is the fail-safe
    # this function promises ("a per-call cache hiccup falls back to the inline
    # path (full quality)") — cap only the cached one and a single cache hiccup
    # silently restores uncapped thinking for that job, under exactly the
    # conditions (quota pressure, cache-create failure) where the saving matters
    # most, with nothing in the logs to say so.
    thinking_budget = narrative_thinking_budget()

    async def _one(job: NarrativeJob) -> None:
        nonlocal fell_back
        try:
            raw: Optional[str] = None
            if cache_handle is not None:
                try:
                    # Drop the inline evidence — it's the cached prefix now.
                    slim = job.prompt.replace(evidence, _EVIDENCE_POINTER)
                    result = await gemini.generate_text_cached(
                        slim, cache_handle, thinking_budget=thinking_budget,
                    )
                    raw = result.get("text") or ""
                    if not raw.strip():
                        # A blank answer raises nothing, but it is a hiccup like any other:
                        # "only a failure of BOTH paths lands on the honest sentinel".
                        logger.warning(
                            f"Cached narrative {job.label} came back blank "
                            f"(finish={result.get('finish_reason') or '-'}) — inline retry"
                        )
                        raw = None
                except Exception as ce:
                    # Cache-path hiccup → inline retry preserves full quality.
                    logger.warning(
                        f"Cached narrative {job.label} failed "
                        f"({type(ce).__name__}: {ce}) — inline retry"
                    )
                    raw = None
            if raw is None:
                result = await gemini.generate_text(
                    prompt=job.prompt,
                    system_instruction=persona.system_prompt,
                    thinking_budget=thinking_budget,
                )
                raw = result.get("text") or ""

            cleaned = _post_process(raw, word_cap=job.word_cap)
            if not cleaned:
                if not job.nullable:
                    fell_back += 1
                job.apply(None if job.nullable else job.fallback_value)
                return
            if job.postprocess is not None:
                try:
                    cleaned = job.postprocess(cleaned) or cleaned
                except Exception as pe:
                    logger.warning(
                        f"Stage-B postprocess {job.label} failed "
                        f"({type(pe).__name__}: {pe}) — keeping the model text"
                    )
            job.apply(cleaned)
        except Exception as e:
            logger.warning(
                f"Stage-B narrative {job.label} failed: "
                f"{type(e).__name__}: {e}"
            )
            if not job.nullable:
                fell_back += 1
            job.apply(job.fallback_value)

    try:
        await asyncio.gather(*(_one(j) for j in jobs))
    finally:
        await gemini.delete_cache(cache_handle)
    return NarrativeRunOutcome(required=required, fell_back=fell_back)


# ── Per-field prompt builders ─────────────────────────────────────────
# Each builder returns the prompt text. Persona system_prompt is
# attached separately by the runner via `system_instruction`.


# Character budget for the REPORT VERDICTS block in the executive summary prompt.
_VERDICTS_CHAR_CAP = 2400


def _executive_summary_text_prompt(
    persona: PersonaConfig, evidence: str, shell: Dict[str, Any]
) -> str:
    # `shell` is the ASSEMBLED report (build_narrative_jobs runs after assemble_report), so
    # the deterministic module verdicts already exist. This prompt took `shell` and never
    # read it — the summary was written blind to the report it summarises, from the raw
    # evidence alone. The digest is the same one the bull/bear synthesis reads, capped so
    # it orients rather than argues.
    digest = ""
    try:
        digest = (build_module_digest(shell) or "").strip()
    except Exception as e:  # noqa: BLE001 — a digest failure must not lose the summary
        logger.warning("executive summary: module digest failed (%s: %s)", type(e).__name__, e)
    # Whole lines only: the digest is ~9 fixed-order module lines and a character cut
    # landed mid-number inside MOAT/MACRO and silently dropped the modules after it. The
    # FUNDAMENTALS line (~450 chars of ratios) is skipped — EVIDENCE already carries every
    # one of those numbers — and the cap is sized to a fully populated digest (~2.3k
    # chars) so MACRO / WALL STREET / HIDDEN SIGNALS, the last three in `_DIGEST_ORDER`,
    # are not the ones that always fall off.
    kept: List[str] = []
    used = 0
    for line in digest.splitlines():
        if line.upper().startswith("FUNDAMENTALS"):
            continue
        if used + len(line) + 1 > _VERDICTS_CHAR_CAP:
            break
        kept.append(line)
        used += len(line) + 1
    verdicts = (
        "\nREPORT VERDICTS (the sections below reached these; agree with them):\n"
        + "\n".join(kept) + "\n"
        if kept else ""
    )
    # The METHOD's name, not "a The Growth Hunter investor": the old wording rendered that,
    # and its "fits your style" could come out addressed to the reader (a suitability read).
    method_name = persona.display_name.removeprefix("The ")
    # The code-owned line after this text says these were not rated. Last in the prompt, because
    # BNY's first run read "a significant margin of safety" directly above "Valuation ... not rated".
    unrated = unrated_score_parts(persona.key, shell)
    unrated_rule = (
        f"\n\nNOT RATED for this company: {', '.join(unrated)}. Whatever the lines above ask, give "
        "no verdict on these and imply none. For Valuation: no margin of safety, no cheap, expensive, "
        "value or opportunity. For Financial Health: no strong or weak balance sheet. For Moat: "
        "no moat or lasting advantage."
        if unrated else ""
    )
    return f"""Write the Executive Summary — a GENERAL, plain-English overview that orients the reader before the detailed sections below.

EVIDENCE:
{evidence}
{verdicts}
{_style_block(persona)}
LENGTH: Write 3-4 sentences, total under 65 words.

Cover, in order:
1. What the company is and does — its business and sector, in one plain sentence (use the company profile/description above).
2. How it's doing overall — the big-picture trajectory and financial health, in broad strokes.
3. The report's bottom-line take — the overall verdict in general terms, framed through your lens (how well the company fits the {method_name} method's criteria). This is a characterization, never a buy, sell, or hold call.

Keep it GENERAL — this is the orientation, not the argument. Do NOT dump metrics or list pros/cons; the Bull/Bear case below carries the specific numbers. Use at most ONE light anchor number, and only if it genuinely helps.{unrated_rule}"""


# ── Fundamentals trajectory digest (for the section Insight) ──────────
# Deterministic multi-year trend per card metric, read straight from the frozen
# history already in the shell (shell["fundamental_metrics"][i]["metrics"][j] →
# annual_history + optional sector_annual_history, each [{"period","value"}]).
# Lets the Insight talk about TRAJECTORIES (rising/falling, vs-peer
# widening/narrowing) instead of a single fixed year. Pure, no I/O.

def _fmt_trend_value(v: float, unit: Optional[str]) -> str:
    if unit == "percent":
        return f"{v:.0f}%" if abs(v) >= 10 else f"{v:.1f}%"
    if unit == "score":
        return f"{v:.1f}"
    return f"{v:.1f}×"  # "x" / multiples (default)


def _trend_direction(start: float, now: float) -> str:
    if start == 0:
        return "rising" if now > 0 else ("falling" if now < 0 else "flat")
    pct = (now - start) / abs(start) * 100.0
    if pct > 5:
        return "rising"
    if pct < -5:
        return "falling"
    return "flat"


def _path_direction(values: List[float]) -> str:
    """The direction of a whole path, or "uneven" when its two ends do not describe it.

    The two ends alone called JPMorgan's revenue growth (-2, 21, 54, 15, 3.3) "rising" and its
    ROE (16.4, 12.9, 15.1, 17.0, 15.7) "flat", and the Insight repeated both (2026-11-06). A
    path is uneven when a flat end hides a wide swing, when the last two years took almost none
    of the move, when the last step undid more than all of it, or when it reverses at nearly
    every step with a reversal half the size of the move. A smooth drift, or a rise with one
    small dip, keeps its direction."""
    whole = _trend_direction(values[0], values[-1])
    if len(values) < 3:
        return whole
    wide = max(values) - min(values) > abs(values[0]) * 0.15
    if whole == "flat":
        return "uneven" if wide else "flat"
    total = values[-1] - values[0]   # never 0 here: `_trend_direction` called it flat if it were
    steps = [b - a for a, b in zip(values, values[1:])]
    if (values[-1] - values[-3]) / total < 0.1:
        return "uneven"
    if steps[-1] * total < 0 and abs(steps[-1]) > abs(total):
        return "uneven"
    reversals = sum(1 for a, b in zip(steps, steps[1:]) if a * b < 0)
    against = max((abs(step) for step in steps if step * total < 0), default=0.0)
    return "uneven" if wide and reversals >= len(steps) - 1 and against * 2 >= abs(total) else whole


_CARD_NUMBER_RE = re.compile(r"[+-]?\d[\d,]*(?:\.\d+)?[%x×]?")


def _card_latest(m: Dict[str, Any], fiscal_end: float, unit: Optional[str]) -> Optional[str]:
    """The card's own figure when it reads differently from the path's last fiscal year: the
    Profitability and Valuation cards are trailing twelve months, the path stops at the fiscal
    year (ROE 15.7 against 17.91). None for a Growth row, whose card IS that year."""
    text = m.get("value")
    if not isinstance(text, str) or not _CARD_NUMBER_RE.fullmatch(text.strip()):
        return None
    shown = float(text.strip().rstrip("%x×").replace(",", ""))
    same = _fmt_trend_value(shown, unit) == _fmt_trend_value(fiscal_end, unit)
    return None if same else text.strip()


def _clean_metric_label(label: str) -> str:
    """Drop the "(… sector avg …)" / "(ROE)" / "(YoY)" parentheticals."""
    return re.sub(r"\s*\([^)]*\)", "", label or "").strip()


def _metric_trajectory_line(m: Dict[str, Any], peer: str) -> Optional[str]:
    rows = [p for p in (m.get("annual_history") or []) if isinstance(p, dict)]
    # ROE is withheld (None) for a year of negative equity (2026-12-20). When that is the
    # newest year, the older points are not the current path and must not be told as one.
    if rows and re.search(r"\broe\b|return on equity", str(m.get("label") or ""), re.I):
        if all(str(p.get("period")).strip().isdigit() for p in rows):
            newest = max(rows, key=lambda p: int(str(p.get("period")).strip()))
        else:
            newest = rows[-1]
        if newest.get("value") is None:
            return None
    pts = [(p.get("period"), p.get("value")) for p in rows if p.get("value") is not None]
    if len(pts) < 2:
        return None
    # Defensive: this consumer assumes oldest→newest (start=window[0], now=window[-1]).
    # A frozen/migrated shell carrying the history newest-first would otherwise invert
    # the trend direction and yield a negative span ("over -3y"). Sort by calendar year
    # ONLY when every period is a plain integer year (annual labels always are); leave
    # any non-numeric labels untouched so fiscal labels aren't scrambled.
    if all(str(p).strip().lstrip("-").isdigit() for p, _ in pts):
        pts.sort(key=lambda kv: int(kv[0]))
    unit = m.get("history_unit")
    window = pts[-5:]  # recent multi-year path
    start_period, start_val = window[0]
    now_period, now_val = window[-1]
    try:  # calendar-year span from the annual labels ("2021"→"2024" = 3y)
        span = int(now_period) - int(start_period)
    except (ValueError, TypeError):
        span = len(window) - 1
    if span <= 0:  # duplicate/identical period labels → fall back to the point count
        span = len(window) - 1
    direction = _path_direction([v for _, v in window])
    # An uneven path prints every year: its two ends are what misled.
    shown = window if direction == "uneven" else [window[0], window[-1]]
    line = (
        f"{_clean_metric_label(m.get('label', ''))} "
        + "→".join(_fmt_trend_value(v, unit) for _, v in shown)
        + f" over {span}y ({direction})"
    )
    latest = _card_latest(m, now_val, unit)

    sector = {
        p.get("period"): p.get("value")
        for p in (m.get("sector_annual_history") or [])
        if isinstance(p, dict) and p.get("value") is not None
    }
    sec_now = sector.get(now_period)
    if sec_now is not None:
        if abs(now_val - sec_now) <= abs(sec_now) * 0.05:
            stance = "in line with"
        else:
            stance = "above" if now_val > sec_now else "below"
        seg = f"{stance} {peer} {_fmt_trend_value(sec_now, unit)}"
        # Gap-trend qualifier only when the company is materially off the peer.
        # When the stance is "in line with", a widening/narrowing suffix is
        # self-contradictory (e.g. "in line with industry 15% (gap widening)" when
        # the company tracked the peer early and drifted a hair within tolerance),
        # so suppress it. The relative gap_start*1.15 test is also unstable when
        # gap_start≈0; gating on a material stance sidesteps that too.
        sec_start = sector.get(start_period)
        if stance != "in line with" and sec_start is not None and direction != "uneven":
            gap_now = abs(now_val - sec_now)
            gap_start = abs(start_val - sec_start)
            if gap_now > gap_start * 1.15:
                seg += " (gap widening)"
            elif gap_now < gap_start * 0.85:
                seg += " (gap narrowing)"
        line += f", {seg}"
        if latest:
            line += " at fiscal year-end"
    return f"{line}, latest {latest}" if latest else line


def _fundamentals_trajectory_block(shell: Dict[str, Any]) -> str:
    excluded = bool(_excluded_rows_of(shell))
    cards = shell.get("fundamental_metrics") or []
    lines: List[str] = []
    for card in cards:
        if not isinstance(card, dict):
            continue
        peer = "industry" if card.get("peer_group_level") == "industry" else "sector"
        metric_lines: List[str] = []
        for m in (card.get("metrics") or []):
            if not isinstance(m, dict):
                continue
            if excluded and names_excluded_metric(m.get("label")):
                continue
            # The line is ONE peer group, named by its own level when the report carries
            # it (2026-10-07); the card-wide word only for reports frozen before that.
            line_level = m.get("sector_annual_level")
            ml = _metric_trajectory_line(
                m, line_level if line_level in ("industry", "sector") else peer,
            )
            if ml:
                metric_lines.append(ml)
        if metric_lines:
            lines.append(f"{card.get('title', 'Card')} — " + "; ".join(metric_lines) + ".")
    if not lines:
        return ""
    return "TRAJECTORY (recent multi-year path, company vs peer):\n" + "\n".join(lines)


def _overall_assessment_text_prompt(
    persona: PersonaConfig, evidence: str, shell: Dict[str, Any]
) -> str:
    avg = shell.get("overall_assessment", {}).get("average_rating", 0.0)
    strong = shell.get("overall_assessment", {}).get("strong_count", 0)
    weak = shell.get("overall_assessment", {}).get("weak_count", 0)
    # The average covers RATED cards only (`_overall_assessment_from_cards`); a bank's
    # Health card is unrated (0) since 2026-10-07, so say how many cards it covers.
    cards = [c for c in (shell.get("fundamental_metrics") or []) if isinstance(c, dict)]
    unrated = [str(c.get("title", "?")) for c in cards
               if isinstance(c.get("star_rating"), int) and not isinstance(c.get("star_rating"), bool)
               and c.get("star_rating") <= 0]
    rated_n = len(cards) - len(unrated) if cards else 4
    across = f"across {rated_n} rated card{'s' if rated_n != 1 else ''}" + (
        f" ({', '.join(unrated)} not rated)" if unrated else ""
    )
    # Cross-section coherence: the Fundamentals & Growth verdict should agree with
    # the forward trajectory (Future Forecast) and the revenue mix (Revenue
    # Engine) — e.g. don't call a business "stalling" when the forecast shows
    # strong forward growth. Surgical: only these two related modules.
    related = _related_context_block(
        "the Fundamentals & Growth quality verdict",
        cross_section_context(shell, ["forecast", "revenue_engine"]),
    )
    trajectory = _fundamentals_trajectory_block(shell)
    trajectory_block = f"{trajectory}\n\n" if trajectory else ""
    pb_premium = _pb_premium_line(cards) if _excluded_rows_of(shell) else None
    if pb_premium:
        trajectory_block += f"{pb_premium.strip()}\n\n"
    return f"""Write the overall quality read for the Fundamentals & Growth section — the whole-picture verdict across all four cards.

CONTEXT: Average rating {avg}/5 {across} ({strong} strong, {weak} weak).
{related}
{trajectory_block}EVIDENCE:
{evidence}

{_style_block(persona)}
LENGTH: Write 3-4 sentences, total under 70 words.

Make it about the TRAJECTORY, not a single year — the cards now carry multi-year history (see the TRAJECTORY block):
- Open with the gestalt verdict framed as a DIRECTION OF TRAVEL — improving or deteriorating, a compounder still accelerating vs decelerating, a re-rating, a turning fixer-upper, a value trap — anchored to one concrete multi-year MOVE or a shift vs the peer group, not just this year's value.
- Name the standout STRENGTH and the main WEAKNESS as TRAJECTORIES tied to a specific card metric (e.g. "margins up three straight years, now above industry" / "leverage climbing as Altman Z slides toward distress") across Profitability, Growth, Valuation, Financial Health.
- Close with the investor bottom-line — consistent with the forward trajectory and revenue mix in the RELATED CONTEXT (don't call it stalling if the forecast shows strong forward growth, or a runaway compounder if growth is decelerating). Use the related context only to stay coherent, not as your subject.

Grounding rules — STRICT:
1. Any number you cite MUST come verbatim from the "CARD VALUES (AS DISPLAYED TO USER)" block OR the TRAJECTORY block above — both are computed from this report. For a metric's CURRENT value use CARD VALUES; use TRAJECTORY only for its multi-year path / standing vs peers. NEVER invent or recompute a value.
2. If you reference Altman Z-Score, quote it exactly as shown in the Financial Health card (e.g. "Z-Score of 2.7"), not a separately-computed value from raw inputs.
3. If a metric shows "—" or "N/A" in the cards, do not invent a number for it — pick a different metric to anchor on.
4. A TRAJECTORY line marked (uneven) has no single direction: describe the path it prints or leave it out. Never call it rising, falling, flat or steady.
5. TRAJECTORY stops at the last fiscal year. Where a line ends with "latest", that is the card's current figure: never give the fiscal-year number as the current level."""


# ── Competitor context for the two Stage-B moat prompts and `_digest_moat` ──
#
# `moat_competition.competitors` arrives in one of two orders, named by the report's
# ORDER MARKER `competitor_order`: "direct" (the research list, most direct rival first)
# or "threat" / None (highest threat score first — every report stored before
# 2026-10-01 is None). So "the biggest threat" is computed over the FULL list BEFORE any
# slice (on a "direct" list the highest score can sit at any row — AVGO: NVDA at row 4),
# and "closest rival" is claimed only when the marker is exactly "direct".


def _competitor_rows(moat: Any) -> List[Dict[str, Any]]:
    """The competitor rows that are dicts; [] for a missing / malformed list."""
    rows = moat.get("competitors") if isinstance(moat, dict) else None
    if not isinstance(rows, list):
        return []
    return [c for c in rows if isinstance(c, dict)]


def _competitor_score(c: Dict[str, Any]) -> Optional[float]:
    """`competitive_score` when it is a real 0-10 number, else None (bool, NaN, inf,
    out of range and unparseable values never rank as the biggest threat)."""
    v = c.get("competitive_score")
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and 0.0 <= f <= 10.0 else None


def _competitor_name(c: Dict[str, Any]) -> str:
    return str(c.get("name") or c.get("ticker") or "?")


def _competitor_prompt_line(c: Dict[str, Any]) -> str:
    """`Name (TICK, threat=high, threat score 9.0/10, competes in: <segment>)`."""
    bits = [f"threat={c.get('threat_level')}"]
    sc = _competitor_score(c)
    if sc is not None:
        bits.append(f"threat score {sc:.1f}/10")
    seg = c.get("segment")
    if isinstance(seg, str) and seg.strip():
        bits.append(f"competes in: {seg.strip()}")
    return f"{c.get('name')} ({c.get('ticker')}, {', '.join(bits)})"


def _biggest_competitor_threat(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The row with the highest valid score over the WHOLE list (first on a tie)."""
    best: Optional[Dict[str, Any]] = None
    best_score: Optional[float] = None
    for c in rows:
        sc = _competitor_score(c)
        if sc is not None and (best_score is None or sc > best_score):
            best, best_score = c, sc
    return best


def _competitors_are_direct(moat: Any) -> bool:
    return isinstance(moat, dict) and moat.get("competitor_order") == "direct"


def _competitor_focus_lines(moat: Any) -> List[str]:
    """`Biggest threat: <name> (<score>/10, <level>)` whenever a row has a score, and
    `Closest rival: <row 0>` only on a "direct" list."""
    rows = _competitor_rows(moat)
    lines: List[str] = []
    big = _biggest_competitor_threat(rows)
    if big is not None:
        level = str(big.get("threat_level") or "unrated")
        lines.append(
            f"Biggest threat: {_competitor_name(big)} "
            f"({_competitor_score(big):.1f}/10, {level})"
        )
    if rows and _competitors_are_direct(moat):
        lines.append(f"Closest rival: {_competitor_name(rows[0])}")
    return lines


def _competitor_prompt_block(moat: Any, limit: int = 4) -> str:
    """The competitor lines for a Stage-B moat prompt, the order stated, the focus
    lines computed over the full list, and the one rule that keeps the two apart."""
    rows = _competitor_rows(moat)
    direct = _competitors_are_direct(moat)
    order = "most direct first" if direct else "highest threat score first"
    comp_str = ", ".join(_competitor_prompt_line(c) for c in rows[:limit]) or "none listed"
    lines = [f"KEY COMPETITORS ({order}): {comp_str}"]
    lines.extend(_competitor_focus_lines(moat))
    if rows:
        lines.append(
            "Only the Closest rival may be called the closest, most direct or main "
            "competitor; the Biggest threat may be a different company."
            if direct else
            "This list is ordered by threat score, not by how directly they compete — never "
            "call any of them the closest, most direct or main competitor."
        )
        lines.append(
            "A threat score is never a moat pillar score: never compare it with one."
        )
    return "\n".join(lines)


def _measured_moat_dims(dims: Any) -> List[Dict[str, Any]]:
    """The moat pillars SCORED from filings (`source == "deterministic"`). An `ai_legacy`
    pillar is Stage A's ungrounded guess — Switching Costs on every report, since its
    transcript input is unlicensed — so it never sets the moat's strength or an edge/gap
    (owner decision 2026-10-28, "Show it, but exclude it from backend verdicts")."""
    return [
        d for d in (dims if isinstance(dims, list) else [])
        if isinstance(d, dict) and d.get("source") == "deterministic"
    ]


def _has_industry_peer(dim: Dict[str, Any]) -> bool:
    """Whether a pillar's `peer_score` is the industry's own measured average, scored on
    the same inputs. The AI's guess and the 5.0 placeholder are not peers to out-defend or
    trail (a report built before `peer_source` existed has no tag and counts as
    unmeasured). Nor is an industry average for a pillar the company was scored with a
    focal-only input on (patents, FDA approvals, transcript figures — the peer recompute
    never fetches them): the IP inputs alone move Intangible Assets by a point or more."""
    from app.services.moat_scoring_service import FOCAL_ONLY_METRICS

    if dim.get("peer_source") != "industry" or _f_num(dim.get("peer_score")) is None:
        return False
    return not any(
        isinstance(dr, dict) and dr.get("metric") in FOCAL_ONLY_METRICS
        and dr.get("sub_score") is not None
        for dr in (dim.get("drivers") or [])
    )


# How far a measured pillar must beat its industry peer to count as an edge: the durability
# note's own test.
_MOAT_EDGE_MIN = 1.0


def _measured_moat_scores(moat: Any) -> List[Tuple[Dict[str, Any], float]]:
    """[(pillar, score)] for the measured pillars with a real score."""
    dims = moat.get("dimensions") if isinstance(moat, dict) else None
    pairs: List[Tuple[Dict[str, Any], float]] = []
    for dim in _measured_moat_dims(dims):
        try:
            score = float(dim.get("score"))
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(score):
            pairs.append((dim, score))
    return pairs


def _moat_is_none(moat: Any) -> bool:
    """True when the measured pillars fall short of a narrow moat: the rating the moat vital and
    the durability note both reach. False when no pillar was measured, as nothing was judged."""
    from app.services.moat_scoring_service import MOAT_RATING_NARROW

    scores = [score for _, score in _measured_moat_scores(moat)]
    return bool(scores) and max(scores) < MOAT_RATING_NARROW


def _moat_verdict_line(moat: Any) -> Optional[str]:
    """The verdict the durability note writes, for the sections that read the digest. They got
    the pillars without it, so JPMorgan's bull case called "Brand Power 5.6 (peer 4.7)" a durable
    competitive advantage beside a moat section saying it has none (2026-11-06). None unless the
    verdict is "no moat", the contradiction that shipped: a narrow moat and an unmeasured one
    keep the prompts they had."""
    from app.services.moat_scoring_service import MOAT_RATING_NARROW

    if not _moat_is_none(moat):
        return None
    pairs = _measured_moat_scores(moat)
    top = max(score for _, score in pairs)
    edges = [
        str(dim.get("name", "?")) for dim, score in pairs
        if _has_industry_peer(dim) and score - float(dim["peer_score"]) >= _MOAT_EDGE_MIN
    ]
    line = (
        f"  Moat verdict: NO MOAT (top measured pillar {top:.1f}, a narrow moat needs "
        f"{MOAT_RATING_NARROW:.1f}). Never call the moat, the brand or the network durable, "
        "wide or strong."
    )
    if edges:
        return f"{line} The only moat point allowed: {', '.join(edges)} above its industry peer."
    return f"{line} No pillar beats its peer by {_MOAT_EDGE_MIN:.1f}, so the moat is no bull point."


def _moat_durability_note_prompt(
    persona: PersonaConfig, evidence: str, shell: Dict[str, Any]
) -> str:
    from app.services.moat_scoring_service import MOAT_RATING_NARROW, MOAT_RATING_WIDE

    moat = shell.get("moat_competition", {})
    dims = [d for d in (moat.get("dimensions") or []) if isinstance(d, dict)]
    measured = _measured_moat_dims(dims)
    top = max(measured, key=lambda d: float(d.get("score") or 0.0), default={})
    max_score = float(top.get("score") or 0.0)

    # The backend rating thresholds (the report's moat vital uses the same pair, over the
    # same MEASURED pillars). iOS `MoatOverallRating.from(dimensions:)` still counts the
    # AI-estimated pillars until its own update, so its badge can read higher than this
    # tone when an estimate is the top pillar.
    if not measured:
        strength_hint = (
            "NOT MEASURED — no moat pillar was scored for this company. Do not call the moat "
            "wide, narrow or absent, do not judge how durable it is, and do not say why it was "
            "not measured."
        )
    elif max_score >= MOAT_RATING_WIDE:
        strength_hint = (
            "WIDE moat — convey ELITE, durable defense. "
            "Phrases like 'fortress', 'wonderfully sticky', 'hard to dislodge' fit."
        )
    elif max_score >= MOAT_RATING_NARROW:
        strength_hint = (
            "NARROW moat — convey STRONG-BUT-BEATABLE defense. "
            "Phrases like 'sticky but beatable', 'credible threats remain', "
            "'durable but not impregnable' fit."
        )
    else:
        strength_hint = (
            "NO moat — convey LACK of structural advantage. "
            "Phrases like 'exposed', 'no real defense', 'commodity-like' fit."
        )

    # Competitor + relative-moat context so the insight can speak to HOW the
    # company competes, not just how strong its moat is in isolation. At
    # Stage B time `shell` is the assembled report, so competitors and the
    # per-dimension peer_score baselines are already populated. The biggest
    # threat is computed over the FULL list inside the block, before the slice.
    competitor_block = _competitor_prompt_block(moat)
    threat_hint = (
        "the Biggest threat line above — the highest threat score"
        if _biggest_competitor_threat(_competitor_rows(moat)) is not None
        else "the highest threat score"
    )
    # Edges and gaps: a measured pillar against a measured industry peer, nothing else.
    compared = [d for d in measured if _has_industry_peer(d)]
    edges = [
        d for d in compared
        if float(d.get("score") or 0.0) - float(d.get("peer_score") or 0.0) >= 1.0
    ]
    gaps = [
        d for d in compared
        if float(d.get("peer_score") or 0.0) - float(d.get("score") or 0.0) >= 1.0
    ]
    edge_str = ", ".join(
        f"{d.get('name')} ({d.get('score')} vs peer {d.get('peer_score')})"
        for d in edges[:3]
    ) or "no measured dimension clearly beats its industry peers"
    gap_str = ", ".join(
        f"{d.get('name')} ({d.get('score')} vs peer {d.get('peer_score')})"
        for d in gaps[:3]
    ) or "no measured gaps"
    top_line = (
        f"{top.get('name', 'unknown')} (score {top.get('score', 0)}/10)" if measured
        else "none measured"
    )
    all_dims = ", ".join(
        f"{d.get('name')} {d.get('score')}/10"
        + ("" if d.get("source") == "deterministic" else " (AI estimate, not measured)")
        for d in dims
    ) or "none"

    if measured:
        task = (
            "Write the moat & competitive read for this company — how durable its moat is AND "
            "how it competes with its rivals."
        )
        peer_lines = (
            f"WHERE IT OUT-DEFENDS PEERS (focal vs industry peer avg): {edge_str}\n"
            f"WHERE IT TRAILS PEERS: {gap_str}\n"
        )
        sentences = (
            "Sentence 1 — judge how durable the moat is (its staying power or the specific "
            "threat to it); weave the moat-strength tone naturally, don't just restate the "
            "score.\n"
            "Sentence 2-3 — state where it beats or trails its INDUSTRY AVERAGE (use the edge "
            "above, with both numbers; skip this when neither line names a pillar), then name "
            "which competitor is the biggest threat "
            f"({threat_hint}). No moat pillar was measured for any named competitor: never say "
            "the company beats, out-defends or trails a named company on one."
        )
    else:
        # No measured pillar: nothing above can back an edge, a gap or a durability call, and
        # "not yet visible in the numbers" is false of a company measured against no peer.
        task = "Write the competitive read for this company — how it competes with its rivals."
        peer_lines = ""
        sentences = (
            f"Sentences 1-3 — how it competes with the named rivals and which competitor is the "
            f'biggest threat ({threat_hint}). Name actual competitors, not "peers" in the abstract. '
            "If none are listed, say only that the moat was not measured and name no company. "
            "Say nothing else about the moat, whatever a lens above asks."
        )

    return f"""{task}

TOP MOAT SOURCE: {top_line}
ALL DIMENSIONS: {all_dims}
Never present an "AI estimate, not measured" dimension as a strength, an edge or a weakness.
MOAT STRENGTH: {strength_hint}
{peer_lines}{competitor_block}

{_style_block(persona)}
{_lens_directive(persona, want_metrics=True, excluded=bool(_excluded_rows_of(shell)))}
LENGTH: Write 2-3 sentences, total under 55 words.

{sentences}"""


def _measured_structure_line(moat: Any) -> str:
    """The measured concentration for the competitive one-liner. Without it the model picked a
    structure from the prompt's own examples: ENPH read "fragmented" beside a measured
    oligopoly (2026-12-19)."""
    md = moat.get("market_dynamics") if isinstance(moat, dict) else None
    md = md if isinstance(md, dict) else {}
    conc = md.get("concentration")
    conc = conc.strip() if isinstance(conc, str) else ""
    if not conc or conc.lower() == "unknown":
        return "MARKET STRUCTURE: not measured. Name none."
    industry = md.get("industry")
    industry = industry.strip() if isinstance(industry, str) else ""
    where = f"the {industry} industry" if industry and industry.lower() != "unknown" else "its industry"
    basis = md.get("concentration_basis")
    words = _CONCENTRATION_BASIS_WORDS.get(basis) if isinstance(basis, str) else None
    return (
        f"MEASURED STRUCTURE of {where}: {conc.replace('_', ' ')}{f' ({words})' if words else ''}. "
        "Never describe the market with a structure that contradicts it."
    )


def _moat_competitive_insight_prompt(
    persona: PersonaConfig, evidence: str, shell: Dict[str, Any]
) -> str:
    moat = shell.get("moat_competition", {})
    competitor_block = _competitor_prompt_block(moat)
    # The PDF prints this field and never the durability note, so it needs the same guard.
    dims = [d for d in (moat.get("dimensions") or []) if isinstance(d, dict)]
    not_measured = "" if _measured_moat_dims(dims) else (
        "The moat was not measured: do not call it wide, narrow, absent or durable, whatever "
        "a lens below asks.\n\n"
    )
    return f"""{not_measured}Summarize the competitive landscape for this stock in one sentence.

{competitor_block}
{_measured_structure_line(moat)}

EVIDENCE:
{evidence}

{_style_block(persona)}
{_length_brief(1, 25)}

Lead with how the rivals compete, not the company name."""


def _macro_intelligence_brief_prompt(
    persona: PersonaConfig, evidence: str, shell: Dict[str, Any]
) -> str:
    macro = shell.get("macro_data", {})
    threat = macro.get("overall_threat_level", "low")
    factors = macro.get("risk_factors", [])
    factor_str = "; ".join(
        f"{f.get('title')} ({f.get('severity')}, {f.get('trend')})"
        for f in factors[:6]
    ) or "no significant macro risks tripping thresholds"
    exposure_examples = "debt/equity, interest coverage, foreign-revenue %, capex intensity, margin, etc."
    financial_rule = ""
    if _excluded_rows_of(shell):
        # The examples do not fit a bank, EVIDENCE holds no net interest income, and the model
        # filled the gap with "typically compress net interest margins", which JPMorgan's own
        # rows run against: its net interest income rose with rates.
        exposure_examples = "return on equity, net margin, foreign-revenue %, etc."
        financial_rule = (
            "\n- This is a financial company and EVIDENCE has no interest-margin figure: never say "
            "how rates move its margins or net interest income. Say what is exposed, not which way."
        )
    return f"""Write the Macro "Insight" — a tight read that captures the WHOLE macro backdrop and lands it on how it hits THIS company.

OVERALL THREAT LEVEL: {threat}
ACTIVE MACRO RISK FACTORS (deterministic FRED / market data): {factor_str}

EVIDENCE (company fundamentals):
{evidence}

{_style_block(persona)}
LENGTH: Write 2-3 sentences, total under 65 words.

Synthesize the set into a verdict, then make it company-specific:
- Open by naming the overall threat level and the 1-2 DOMINANT drivers from the factors above — name the real driver (rate policy, a war / tariff / sanctions event, inflation, credit stress, etc.), never a vague "macro headwinds". A factor marked "improving" is easing: never call it a growing threat.
- Then explain how those drivers actually hit THIS business and cite ONE concrete number from EVIDENCE that proves the exposure ({exposure_examples}).{financial_rule}
- If a sentence remains, end with the concrete macro shift that would flip the picture.
The goal is the company impact — don't just list the factors back."""


# ── Recent Price Movement: prompt, fact lines and output guard ─────────
#
# SIZE (how big the move is against the stock's own swings, plus the absolute-size floor)
# and CAUSE (results, a dated headline, the market, or nothing confirmed) are separate
# questions. The old Typical branch merged them: it ordered every within-1σ move to end
# "routine trading inside the stock's normal range, not a real change in the business",
# and Intel's −20.6% month into a weak quarter was narrated exactly that way (2026-10-30).


def _pa_dir_pct(v: Any) -> Optional[str]:
    """-20.6 → 'down 20.6%', 0.9 → 'up 0.9%', ~0 → 'flat'. Directional words, never a
    signed number: STYLE asks the model to write negatives in words, and a "-20.6%" in the
    prompt came back as "down twenty point six percent"."""
    f = _num_or_none_np(v)
    if f is None:
        return None
    if abs(f) < 0.05:
        return "flat"
    return f"{'up' if f > 0 else 'down'} {abs(f):.1f}%"


def _pa_day_label(iso: Any) -> Optional[str]:
    """'2026-10-29' → 'Oct 29' (None when unparseable)."""
    from datetime import date as _date

    if not isinstance(iso, str) or len(iso) < 10:
        return None
    try:
        d = _date.fromisoformat(iso[:10])
    except ValueError:
        return None
    return d.strftime("%b ") + str(d.day)


# A session this many of the stock's own daily swings from the last close, named in the prompt
# whatever the window did. +4.2% and -4.2% cancel over a month, so JPMorgan's -4.2% on the day of
# its report, on a probe headline, read as a quiet window (z 0.28) and went unmentioned.
_LAST_SESSION_MIN_SIGMAS = 2.0
# The collector swaps `prices` for HOURLY closes on a non-Typical window this short
# (`_INTRADAY_MAX_DAYS`): its last two points are then two hours, not two sessions.
_HOURLY_CHART_MAX_SESSIONS = 15


def _last_session_move(pa: Dict[str, Any]) -> Optional[float]:
    """The last daily close against the one before, %. The collector's own figure when the
    shell has one; from `prices` only when those are surely daily; else None."""
    if "_last_session_pct" in pa:
        return _num_or_none_np(pa.get("_last_session_pct"))
    days = _num_or_none_np(pa.get("_change_days"))
    if _pa_tier(pa) != "typical" and days is not None and days <= _HOURLY_CHART_MAX_SESSIONS:
        return None
    prices = pa.get("prices")
    if not isinstance(prices, list) or len(prices) < 2:
        return None
    last, previous = _num_or_none_np(prices[-1]), _num_or_none_np(prices[-2])
    if last is None or previous is None or previous <= 0:
        return None
    return (last - previous) / previous * 100.0


def _price_action_last_session_line(pa: Dict[str, Any]) -> str:
    """The last session's move when it is large for this stock, else ""."""
    sigma = _num_or_none_np(pa.get("sigma_daily_pct"))
    move = _last_session_move(pa)
    if move is None or sigma is None or sigma <= 0:
        return ""
    if abs(move) < sigma * _LAST_SESSION_MIN_SIGMAS:
        return ""
    day = _pa_day_label(pa.get("_last_bar"))
    return (
        f"\nLAST SESSION: {_pa_dir_pct(move)}{f' on {day}' if day else ''}, large for this stock. "
        "Say so in Sentence 3, and give its cause only from a headline dated that day."
    )


def _pa_tier(pa: Dict[str, Any]) -> str:
    return str(pa.get("tier") or "Typical").strip().lower()


def _price_action_size_line(pa: Dict[str, Any]) -> str:
    floor = pa.get("_floor") if isinstance(pa.get("_floor"), dict) else None
    if floor and floor.get("reason") == "single_session":
        sess = _num_or_none_np(floor.get("session_move_pct"))
        day = _pa_day_label(floor.get("session_date"))
        what = (
            f"a single session {'up' if sess > 0 else 'down'} {abs(sess):.1f}%"
            if sess is not None else "a single session of 10% or more"
        )
        when = f" on {day}" if day else ""
        return (
            f"Large: the window includes {what}{when}. A session that size is significant "
            f"in absolute terms, even for a stock that swings a lot."
        )
    if floor:
        return (
            "Large: a move of 20% or more over this window. The stock swings a lot day to "
            "day, but a move this size is significant in absolute terms."
        )
    tier = _pa_tier(pa)
    if tier == "extreme":
        return "Extremely large for this stock compared with its own history."
    if tier == "unusual":
        return "Unusually large for this stock compared with its own history."
    if tier == "notable":
        return "Larger than this stock usually moves over this length of time."
    if pa.get("sigma_daily_pct") is None:
        return "Not enough price history to judge the size against the stock's own swings."
    return (
        "An ordinary size for this stock over this length of time. Size alone says "
        "nothing about the cause."
    )


def _price_action_market_line(pa: Dict[str, Any]) -> str:
    mk = pa.get("_market") if isinstance(pa.get("_market"), dict) else None
    m = _pa_dir_pct((mk or {}).get("change_pct"))
    if not mk or m is None:
        return "Not available. Do not guess how the broad market moved."
    s = _pa_dir_pct(pa.get("change_pct"))
    base = f"The S&P 500 was {m} over the same days" + (f" (the stock {s})" if s else "")
    read = mk.get("read")
    if read == "company_specific":
        return base + ", so the broad market does not explain this move."
    if read == "market_wide":
        return base + ", so much of this move came with the broad market."
    if read == "partly_market":
        return base + ", which explains only part of this move."
    if read == "market_larger":
        return base + ", far more than the stock moved: the stock did not keep pace with it."
    return base + "."


def _eps_num(v: Any) -> Optional[str]:
    f = _f_num(v, "{:.2f}")
    return f


def _statement_eps_differs(shell: Optional[Dict[str, Any]], eps_actual: Any) -> bool:
    """True when the Growth chart's newest quarter prints another EPS than the earnings feed.
    The feed's actual is what estimates are measured against; the chart is diluted EPS from the
    income statement (JPM Q3 '26: 5.75 and 5.57). The chart may stop a quarter short of a fresh
    report, and that only adds a label that is still true. Which basis the feed uses can't be
    told from the data, so nothing here ever calls it adjusted."""
    chart = shell.get("growth_chart") if isinstance(shell, dict) else None
    rows = chart.get("eps_quarterly") if isinstance(chart, dict) else None
    newest = rows[-1] if isinstance(rows, list) and rows else None
    value = newest.get("value") if isinstance(newest, dict) else None
    numbers = (value, eps_actual)
    if not all(isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)
               for n in numbers):
        return False
    return abs(value - eps_actual) >= 0.005


def _price_action_earnings_line(pa: Dict[str, Any], shell: Optional[Dict[str, Any]] = None) -> str:
    ec = pa.get("_earnings") if isinstance(pa.get("_earnings"), dict) else None
    if not ec:
        if pa.get("_earnings_unavailable"):
            return (
                "Could not be checked (the earnings data was unavailable). Do not say "
                "there was no report."
            )
        return "No quarterly report in this window."
    day = _pa_day_label(ec.get("date")) or "a recent date"
    position = ec.get("position")
    last = _pa_day_label(pa.get("_last_bar"))
    if position == "on_last_bar":
        where = ", the date of the chart's last close"
    elif position == "after_last_bar":
        where = ", after the chart's last close" + (f" ({last})" if last else "")
    else:
        where = ", inside this window"
    if not ec.get("reported"):
        # A pending row whose date has arrived: the release may still be hours away (an
        # after-close report seen at noon), so never say it "reported".
        parts = [
            f"Quarterly results scheduled for {day}{where}. The figures are not in the "
            f"data yet: do not describe results."
        ]
    else:
        parts = [f"Quarterly results reported {day}{where}."]
    eps_a, eps_e = _eps_num(ec.get("eps_actual")), _eps_num(ec.get("eps_estimate"))
    if eps_a is not None and eps_e is not None:
        res = ec.get("eps_result")
        sp = _f_num(abs(ec["eps_surprise_pct"]), "{:.0f}") if isinstance(
            ec.get("eps_surprise_pct"), (int, float)) else None
        if res == "beat":
            verdict = "beat" + (f" by {sp}%" if sp else "")
        elif res == "miss":
            verdict = "missed" + (f" by {sp}%" if sp else "")
        else:
            verdict = "in line"
        parts.append(f"EPS {eps_a} vs {eps_e} estimate ({verdict}).")
        if _statement_eps_differs(shell, ec.get("eps_actual")):
            parts.append(
                f"{eps_a} is the figure estimates are measured against. The Growth chart shows "
                f"the income statement's EPS, which differs, so if you give {eps_a}, follow it "
                'with the words "on the basis estimates use".'
            )
    rev = ec.get("revenue_result")
    rsp = _f_num(abs(ec["revenue_surprise_pct"]), "{:.1f}") if isinstance(
        ec.get("revenue_surprise_pct"), (int, float)) else None
    if rev == "in_line":
        parts.append("Revenue in line with the estimate.")
    elif rev in ("above", "below") and rsp:
        parts.append(f"Revenue {rev} the estimate by {rsp}%.")
    reaction = _pa_dir_pct(ec.get("reaction_pct"))
    if reaction:
        parts.append(
            f"The shares were {reaction} across the report (the session before to the "
            f"session after)."
        )
    if ec.get("reported") and position in ("on_last_bar", "after_last_bar"):
        parts.append("The market's reaction may not be in this chart yet.")
    return " ".join(parts)


# ── What can be the CAUSE of the move shown (2026-12-20) ───────────────
#
# "Dated inside the window" is not enough. Served reports blamed a fall on news that came
# after it (ENPH: down 33% by Dec 11, "driven by" a Dec 12 headline the shares then rose on),
# on news later than the chart's last close (SNDK), and on results the shares had risen on
# (JOBY, ACHR, RKLB). Code decides from dates and closes; the prompt only carries the answer.

# A move into and out of a report larger than this (%) is a price reaction; the collector's
# `_EARNINGS_REACTION_PCT`.
_PA_REACTION_MIN_PCT = 3.0
# News (or a report) followed by less than this share of the window's move did not cause it.
_PA_CAUSE_MIN_SHARE = 0.5

_PA_TIMING_MARKS = {
    "after_close": ", AFTER the chart's last close",
    "before_window": ", before this window",
    "after_move": ", after most of the move",
    "last_session": ", may explain the LAST SESSION only, not the window's move",
}


def _pa_iso(v: Any) -> Optional[str]:
    """'2026-12-18T…' → '2026-12-18'; None when it is not a date."""
    return v[:10] if isinstance(v, str) and _pa_day_label(v) is not None else None


def _pa_share_kind(pa: Dict[str, Any], since: Any) -> Optional[str]:
    """How the move SINCE an event reads against the window's move: "opposite" (the shares
    went the other way), "partial" (under half of it), "most", or None when not measured or
    the window itself is flat."""
    change, moved = _num_or_none_np(pa.get("change_pct")), _num_or_none_np(since)
    if (change is None or moved is None or abs(change) < 0.05
            or str(pa.get("direction") or "") == "flat"):
        return None
    if change * moved < 0:
        return "opposite"
    return "partial" if abs(moved) < abs(change) * _PA_CAUSE_MIN_SHARE else "most"


def _pa_headline_timing(h: Dict[str, Any], pa: Dict[str, Any]) -> Optional[str]:
    """Why a headline can NOT be the cause of the move: "after_close", "before_window",
    "after_move", or "last_session" (too late for the window's move, but the LAST SESSION line
    asks for that day's own cause). None when it still can, or when nothing was measured (an older collection).
    The move since a date depends on the date alone, so a report headline with no figures
    of its own takes those of a matched headline of the same day."""
    day = _pa_iso(h.get("date"))
    last, start = _pa_iso(pa.get("_last_bar")), _pa_iso(pa.get("_window_start"))
    if day and last and day > last:
        return "after_close"
    if day and start and day < start:
        return "before_window"
    since = h.get("move_since_pct")
    if since is None and day:
        rows = pa.get("_news_headlines")
        since = next(
            (r.get("move_since_pct") for r in (rows if isinstance(rows, list) else [])
             if isinstance(r, dict) and _pa_iso(r.get("date")) == day
             and r.get("move_since_pct") is not None),
            None,
        )
    if _pa_share_kind(pa, since) not in ("opposite", "partial"):
        return None
    if day and day == last and _price_action_last_session_line(pa):
        return "last_session"
    return "after_move"


def _pa_headline_line(h: Dict[str, Any], timing: Optional[str]) -> str:
    """One matched headline: its date and timing mark, how the stock moved around it, and its
    catalyst tag, said as a mention when only the article's text (not its title) matched."""
    moves = ""
    if timing not in ("after_close", "before_window"):
        before, since = _pa_dir_pct(h.get("move_before_pct")), _pa_dir_pct(h.get("move_since_pct"))
        parts = [f"{before} in the window before it" if before else "",
                 f"{since} since" if since else ""]
        told = ", ".join(p for p in parts if p)
        moves = f"; the stock: {told}" if told else ""
    tag, title = h.get("tag"), h.get("title")
    said = f"{tag}: {title}" if tag else str(title)
    if tag and h.get("title_match") is False:
        said = f"{title} (the article's text mentions {tag}; its title does not)"
    return (
        f"- [{h.get('date')}{_PA_TIMING_MARKS.get(timing, '')}] {said} "
        f"({h.get('site') or 'wire'}){moves}"
    )


# An empty list means "no headline of a kind we look for", never "no headline".
_PA_LISTED_ONLY = (
    "Only headlines that name a known kind of event are listed: never say there was no news or "
    "no headline, or that none explains the move."
)


def _price_action_headlines_block(pa: Dict[str, Any]) -> str:
    """The matched headlines, split by code into possible causes and context."""
    raw = pa.get("_news_headlines")
    heads = [h for h in (raw if isinstance(raw, list) else [])
             if isinstance(h, dict) and h.get("title")][:20]
    # The feed is the newest N articles: on a heavily covered stock they reach back a day or
    # two of a 45-day window, and "none in window" was stated about weeks never read.
    unread = ""
    if pa.get("_news_truncated"):
        oldest = _pa_iso(pa.get("_news_oldest"))
        unread = (
            f"{f'back to {oldest}' if oldest else 'in the newest articles'}; older news in the "
            "window was not checked. Do not say there was no news in the window."
        )
    if heads:
        timed = [(h, _pa_headline_timing(h, pa)) for h in heads]
        causes = [_pa_headline_line(h, None) for h, t in timed if t is None]
        session = [_pa_headline_line(h, t) for h, t in timed if t == "last_session"]
        context = [_pa_headline_line(h, t) for h, t in timed if t not in (None, "last_session")]
        block = "\nRECENT MATCHED HEADLINES (dated inside the chart window)"
        block += ":\n" + "\n".join(causes) + "\n" if causes else (
            ": none that could have caused this move\n"
        )
        if session:
            block += (
                "NEWS OF THE LAST SESSION (may explain LAST SESSION only, never the window's "
                "move):\n" + "\n".join(session) + "\n"
            )
        if context:
            block += (
                "NEWS THAT CAME AFTER MOST OF THE MOVE OR OUTSIDE THE WINDOW (context, never "
                "the cause):\n" + "\n".join(context) + "\n"
            )
        if unread:
            block += f"Headlines were read only {unread}\n"
        return f"{block}{_PA_LISTED_ONLY}\n"
    if pa.get("_news_unavailable"):
        # The feed FAILED — the absence of headlines is an outage, not evidence. Without
        # this arm a Notable+ move was narrated as having no catalyst, which reads as a
        # finding ("nothing drove it") the collector never actually established.
        return (
            "\nRECENT MATCHED HEADLINES: could not be checked (news feed unavailable). "
            "Do NOT describe the move as having no catalyst or no news — say the news "
            "could not be reviewed.\n"
        )
    if pa.get("_news_scanned") is False:
        # The reason hunt never ran (an ordinary-size move with no report): an empty list
        # is not a finding, so never let it read as "no news".
        return (
            "\nRECENT MATCHED HEADLINES: not checked (an ordinary-size move with no report "
            "in the window). Do not claim there was no news.\n"
        )
    if unread:
        return f"\nRECENT MATCHED HEADLINES: none found {unread} {_PA_LISTED_ONLY}\n"
    if _pa_feed_was_empty(pa):
        return "\nRECENT MATCHED HEADLINES: none in window\n"
    return f"\nRECENT MATCHED HEADLINES: none in window. {_PA_LISTED_ONLY}\n"


def _pa_report_not_cause(pa: Dict[str, Any]) -> Optional[str]:
    """Why a report INSIDE the window does not explain the move shown, None when it can (or
    when nothing was measured). "opposite": the shares went the other way across it or since
    it. "partial": under half of the move came after it.

    A window that opens on the report day holds only what came after that close, while
    `move_since_pct` starts a close earlier and nets off the report day's own move. Comparing
    the two called a crash after the report "not caused by the results" (2026-12-20)."""
    ec = pa.get("_earnings") if isinstance(pa.get("_earnings"), dict) else None
    if not ec or not ec.get("reported") or ec.get("position") in ("on_last_bar", "after_last_bar"):
        return None
    reaction = _num_or_none_np(ec.get("reaction_pct"))
    if (reaction is not None and abs(reaction) > _PA_REACTION_MIN_PCT
            and _pa_share_kind(pa, reaction) == "opposite"):
        return "opposite"
    opened, day = _pa_iso(pa.get("_window_start")), _pa_iso(ec.get("date"))
    if opened and day and opened >= day:
        return None
    kind = _pa_share_kind(pa, ec.get("move_since_pct"))
    if (kind == "partial" and reaction is not None and abs(reaction) > _PA_REACTION_MIN_PCT
            and _pa_share_kind(pa, reaction) == "most"):
        return None   # the report's own reaction is most of the move; part of it came back
    return kind if kind in ("opposite", "partial") else None


def _pa_report_context_fact(pa: Dict[str, Any]) -> str:
    """What the shares did around a report that does not explain the move, in one sentence."""
    ec = pa.get("_earnings") or {}
    reaction, since = _pa_dir_pct(ec.get("reaction_pct")), _pa_dir_pct(ec.get("move_since_pct"))
    told = [f"{reaction} across the report" if reaction else "",
            f"{since} from the close before it to the chart's last close" if since else ""]
    fell = (_num_or_none_np(pa.get("change_pct")) or 0.0) < 0
    ending = (
        f"the results do not explain the {'fall' if fell else 'rise'}"
        if _pa_report_not_cause(pa) == "opposite"
        else f"the results explain at most part of the {'fall' if fell else 'rise'}"
    )
    return f"The shares were {' and '.join(t for t in told if t)}, so {ending}."


def _price_action_report_headlines_block(pa: Dict[str, Any]) -> str:
    ec = pa.get("_earnings") if isinstance(pa.get("_earnings"), dict) else None
    heads = (ec or {}).get("headlines") or []
    lines = [
        f"- [{h.get('date')}{_PA_TIMING_MARKS.get(_pa_headline_timing(h, pa), '')}] "
        f"{h.get('title')} ({h.get('site') or 'wire'})"
        for h in (heads if isinstance(heads, list) else [])[:5]
        if isinstance(h, dict) and h.get("title")
    ]
    if not lines:
        return ""
    heading = (
        "HEADLINES SINCE THE REPORT (by date, unfiltered)" if ec.get("reported")
        else "HEADLINES SINCE THE SCHEDULED REPORT DATE (results not out yet; by date, unfiltered)"
    )
    return f"\n{heading}:\n" + "\n".join(lines) + "\n"


def _price_action_narrative_prompt(
    persona: PersonaConfig, evidence: str, shell: Dict[str, Any]
) -> str:
    pa = shell.get("price_action", {}) or {}
    event = pa.get("event") if isinstance(pa.get("event"), dict) else {}
    not_cause = _pa_report_not_cause(pa)
    # What was found, never "nothing happened": the news is read in part, or not at all.
    if event:
        event_str = f"{event.get('tag')} on {event.get('date')}"
    elif pa.get("_news_unavailable"):
        event_str = "none flagged (the news could not be checked)"
    elif pa.get("_news_scanned") is False:
        event_str = "not looked for (an ordinary-size move)"
    else:
        event_str = "none flagged in the news that was read"
    if not_cause and str(event.get("tag") or "").startswith("Earnings"):
        event_str += " (the date the move is measured from; EARNINGS does not explain the move)"
    headlines_block = _price_action_headlines_block(pa)
    report_headlines_block = _price_action_report_headlines_block(pa)
    last_session_rule = (
        " One marked as explaining the LAST SESSION may be given\n  as the cause of that session only."
        if _PA_TIMING_MARKS["last_session"] in headlines_block + report_headlines_block else ""
    )

    # Macro context — fed stance, sector rotation, geopolitics. Reuse the
    # report's own DETERMINISTIC macro_data (threat level + risk factors) so the AI
    # can attribute moves like "sector rotation" or a rate shock from data already
    # paid for. (Its web-grounded geopolitical overlay was retired 2026-10-02.)
    # NOTE: we deliberately do NOT read macro_data["intelligence_brief"] — that
    # is a Stage-B prose field written in PARALLEL with this one, so at build
    # time it still holds the assemble-time placeholder ("Data unavailable for
    # this ticker."). Surfacing it injected that junk sentence into this prompt.
    # The threat level + risk_factors ARE populated at assemble time. Ungated on
    # threat (unlike the thesis digest): an "elevated" war/tariff/Fed factor is a
    # legitimate driver for a price move.
    macro = shell.get("macro_data") or {}
    threat = str(macro.get("overall_threat_level") or "low")
    risk_factors = macro.get("risk_factors") or []
    macro_block = ""
    if risk_factors:
        top_risks = "\n".join(
            f"  - {r.get('title')} ({r.get('category')}, "
            f"severity={r.get('severity')}, trend={r.get('trend')})"
            for r in risk_factors[:4]
        )
        macro_block = (
            f"\nMACRO / GEOPOLITICAL CONTEXT (deterministic — current):\n"
            f"  Overall threat level: {threat}\n{top_risks}\n"
        )
    elif threat.lower() not in ("low", ""):
        macro_block = (
            f"\nMACRO / GEOPOLITICAL CONTEXT (deterministic — current):\n"
            f"  Overall threat level: {threat}\n"
        )

    # Ground truth — direction / magnitude / window are computed
    # deterministically in _build_price_action. iOS renders the same
    # numbers, so the narrative cannot contradict the chart.
    direction = pa.get("direction", "flat")
    change_pct = _num_or_none_np(pa.get("change_pct")) or 0.0
    window = _pa_window_phrase(pa.get("window_label", "Last 30 Days"))
    # The magnitude without a sign: the direction word carries it ("DOWN -20.6%" read as a
    # double negative, and STYLE has the model write negatives in words).
    if direction == "flat":
        ground_truth = (
            f"The stock is roughly FLAT ({abs(change_pct):.1f}%) {window}."
        )
    else:
        ground_truth = (
            f"The stock is {str(direction).upper()} {abs(change_pct):.1f}% {window}."
        )
    opened, closed = _pa_iso(pa.get("_window_start")), _pa_iso(pa.get("_last_bar"))
    if opened and closed:
        # Without the two dates, news from after the last close read as a cause of the move.
        ground_truth += f" Measured from the {opened} close to the {closed} close."

    ec = pa.get("_earnings") if isinstance(pa.get("_earnings"), dict) else None
    timing_clause = ""
    if ec and ec.get("position") in ("on_last_bar", "after_last_bar"):
        timing_clause = (
            "\n  Results came out on or after the chart's last close: say the market's "
            "reaction may not be in this chart yet, and do not present the chart's move "
            "as the reaction to the report."
            if ec.get("reported") else
            "\n  Results are due on or after the chart's last close and are not in the "
            "data yet: do not describe them, and do not present the chart's move as a "
            "reaction to them."
        )
    floor_rule = ""
    if pa.get("_floor"):
        floor_rule = (
            "\n- This move is large in absolute terms: never describe it as normal, "
            "typical, ordinary, routine or within a range."
        )

    # A report ON or AFTER the chart's last close came out after the move shown: it is
    # context (with the timing caveat), never the cause of that move.
    late_report = bool(ec and ec.get("position") in ("on_last_bar", "after_last_bar"))
    if late_report:
        cause_order = (
            "a catalyst or headline dated inside the window; the broad market or sector,\n"
            "  only when MARKET shows the S&P 500 moved the same way by a similar amount;\n"
            "  otherwise say plainly that no single cause is confirmed in the data. The\n"
            "  report in EARNINGS came at or after the chart's last close: it is not the\n"
            "  cause of the move shown"
        )
        support = (
            "the report in EARNINGS (its results against estimates when known) and that\n"
            "  the market's reaction to it may not be in this chart yet"
        )
        results_rule = (
            "- The report in EARNINGS is company-specific news about the business: name it,\n"
            "  but never present the chart's move as its cause or its reaction, and never call\n"
            "  the move routine, noise or unrelated to the business."
        )
    elif not_cause:
        # The shares went the other way on this report, or most of the move was over before
        # it: "Lead with them" made the insight blame a fall on results the stock rose on.
        fact = _pa_report_context_fact(pa)
        cause_order = (
            "a catalyst or headline dated inside the window and not marked as after\n"
            "  most of the move; the broad market or sector, only when MARKET shows the\n"
            "  S&P 500 moved the same way by a similar amount; otherwise say plainly that no\n"
            f"  single cause is confirmed in the data. {fact.rstrip('.')}"
        )
        support = (
            "the report in EARNINGS as context: how the shares reacted to it, and in which\n"
            "  direction"
        )
        results_rule = (
            "- The report in EARNINGS is company-specific news about the business: name it and\n"
            "  say how the shares moved on it, but never present the results as the cause of\n"
            "  the move shown, and never call the move routine, noise or unrelated to the\n"
            "  business."
        )
    else:
        cause_order = (
            "results reported inside the window (EARNINGS); a catalyst or headline dated\n"
            "  inside the window; the broad market or sector, only when MARKET shows the\n"
            "  S&P 500 moved the same way by a similar amount; otherwise say plainly that no\n"
            "  single cause is confirmed in the data"
        )
        support = (
            "the supporting fact: results against estimates, the dated headline, or the\n"
            "  market comparison"
        )
        results_rule = (
            "- Results reported inside the window are company-specific news about the\n"
            "  business. Lead with them, and never call that move routine, noise, normal-range\n"
            "  or unrelated to the business."
        )

    write_block = f"""WRITE 3 SENTENCES:
Sentence 1: the main cause, checked in this order: {cause_order}.
Sentence 2: {support}.
Sentence 3: what kind of move this is: company-specific (results, guidance, a deal, a
  legal or regulatory event, a product or customer change), market or sector-wide, or not
  explained by the data. Say WHAT changed, in plain language.{timing_clause}

RULES:
- SIZE and CAUSE are separate questions: a move can be ordinary in size and still come
  from real company news, and a large move can come from the market.
{results_rule}
- Never claim the business did not change, or that a move is "not a fundamental change":
  the price alone cannot show that.
- If MARKET shows the S&P 500 flat or moving the other way, do not blame market drift,
  sector rotation or sentiment unless a headline dated in the window says so.
- A headline is a cause only if it is dated inside the window and is not marked as before
  this window, after most of the move or AFTER the chart's last close; a later one may be
  mentioned only as news since then.{last_session_rule} Other news in EVIDENCE is background, never "news of"
  the move.
- Compare EPS only with its estimate, never with the share price.
- Never contradict GROUND TRUTH direction; if a headline points the other way, say the
  price moved against it.
- Do not quote σ, z-scores or any volatility math, and do not shout ALL-CAPS labels.{floor_rule}"""

    return f"""Explain WHY the stock moved over the chart window and what kind of move it is.

GROUND TRUTH: {ground_truth}
SIZE: {_price_action_size_line(pa)}
MARKET: {_price_action_market_line(pa)}
EARNINGS: {_price_action_earnings_line(pa, shell)}{_price_action_last_session_line(pa)}
CATALYST EVENT IN WINDOW: {event_str}
{headlines_block}{report_headlines_block}{macro_block}
EVIDENCE:
{evidence}

{_style_block(persona)}
{_length_brief(3, 60)}

{write_block}"""


# The verdict words the old Typical branch planted, plus their common rewordings, in two
# families. VERDICT phrases (routine, noise, "not a fundamental change", "the business has
# not changed") are wrong on any card that is floored, Notable+ or carries a report.
# SIZE phrases ("normal range", "typical band", "nothing unusual") are wrong only when the
# move is NOT ordinary in size (floored or Notable+): on a Typical card with a report they
# are true, and the prompt itself says the size is ordinary there. A prompt alone did not
# hold this line for the Updates insight card either (its `price_claims` guard).
# "routine" / "noise" are honoured when negated ("not routine", "far from noise"); the
# rest carry their own negation — it IS the forbidden verdict.
_PA_NEGATABLE_VERDICT_PATTERNS: Tuple["re.Pattern[str]", ...] = tuple(
    re.compile(p, re.IGNORECASE) for p in (r"\broutine\b", r"\bnoise\b(?!-)")
)
_PA_VERDICT_PATTERNS: Tuple["re.Pattern[str]", ...] = tuple(
    re.compile(p, re.IGNORECASE) for p in (
        r"\bnot\s+(?:a|any)\s+(?:real|fundamental|genuine|meaningful|lasting|true)\s+"
        r"(?:change|shift)\b",
        r"\bnot\s+(?:a\s+)?(?:change|shift)\s+in\s+(?:the\s+)?(?:company['’]?s?\s+)?"
        r"(?:business|fundamentals)\b",
        r"\b(?:rather\s+than|instead\s+of)\s+(?:a\s+)?(?:real|fundamental|genuine)\s+"
        r"(?:change|shift)\b",
        r"\bno\s+(?:real\s+|fundamental\s+|genuine\s+)?(?:change|shift)\s+in\s+(?:the\s+)?"
        r"(?:business|fundamentals)\b",
        r"\bno\s+(?:real|fundamental|genuine)\s+(?:change|shift)\b",
        r"\b(?:business|fundamentals?)\s+(?:has|have)\s*(?:not|n['’]t)\s+changed\b",
        r"\b(?:business|fundamentals?)\s+(?:is|are|remains?)\s+(?:unchanged|intact)\b",
    )
)
_PA_SIZE_PATTERNS: Tuple["re.Pattern[str]", ...] = tuple(
    re.compile(p, re.IGNORECASE) for p in (
        r"\bnormal[\s-]+range\b",
        r"\b(?:normal|usual|typical|ordinary)\s+(?:monthly\s+|weekly\s+|daily\s+|trading\s+)?"
        r"(?:range|band|envelope|swings?|fluctuations?|volatility|trading|bounds?|move)\b",
        r"\bwithin\s+(?:its|the\s+stock['’]?s|this\s+stock['’]?s|the)\s+(?:normal|usual|typical)\b",
        r"\bnothing\s+(?:statistically\s+)?(?:unusual|out\s+of\s+the\s+ordinary)\b",
        r"\bunremarkable\b",
    )
)
# On a FLOORED card the prompt forbids the bare words too.
_PA_FLOOR_WORDS = re.compile(r"\b(?:normal|typical|ordinary|usual)\b", re.IGNORECASE)
# A size phrase negated or contrasted just before it is compliant ("far from its normal
# range", "outside its usual band", "larger than a typical month") and must not trip.
_PA_NEGATION_BEFORE = re.compile(
    r"(?:\bnot\b|n['’]t\b|\bfar\s+from\b|\boutside\b|\bbeyond\b|\banything\s+but\b|"
    r"\b(?:larger|bigger|greater|more|wider|sharper)\s+than\b|\babove\b|\bexceed\w*\b|"
    r"\bbreak\w*\s+(?:out\s+of|from)\b|\bwell\s+past\b)[^.;]{0,24}$",
    re.IGNORECASE,
)


def _pa_size_hit(pattern: "re.Pattern[str]", text: str) -> bool:
    """True when `pattern` matches somewhere NOT negated or contrasted just before it."""
    for m in pattern.finditer(text):
        if not _PA_NEGATION_BEFORE.search(text[max(0, m.start() - 40):m.start()]):
            return True
    return False


def _price_action_guard_mode(pa: Dict[str, Any]) -> Tuple[bool, bool, bool]:
    """(verdict, size, floor_words) — which pattern families the guard enforces."""
    ec = pa.get("_earnings") if isinstance(pa.get("_earnings"), dict) else None
    floored = bool(pa.get("_floor"))
    large = floored or _pa_tier(pa) in ("notable", "unusual", "extreme")
    verdict = large or bool((ec or {}).get("position"))
    return verdict, large, floored


def _price_action_guard_active(pa: Dict[str, Any]) -> bool:
    return _price_action_guard_mode(pa)[0]


def _price_action_guard_hit(text: str, pa: Dict[str, Any]) -> Optional[str]:
    verdict, size, floor_words = _price_action_guard_mode(pa)
    if verdict:
        for p in _PA_VERDICT_PATTERNS:
            if p.search(text):
                return p.pattern
        for p in _PA_NEGATABLE_VERDICT_PATTERNS:
            if _pa_size_hit(p, text):
                return p.pattern
    if size:
        for p in _PA_SIZE_PATTERNS:
            if _pa_size_hit(p, text):
                return p.pattern
    if floor_words and _pa_size_hit(_PA_FLOOR_WORDS, text):
        return _PA_FLOOR_WORDS.pattern
    return None


def _pa_window_phrase(window_label: Any) -> str:
    label = str(window_label or "").strip()
    if label.lower().startswith("last "):
        return "over the " + label.lower()
    if label.lower().startswith("since "):
        return "since " + label[6:].strip()
    return "over the chart window"


def _pa_news_read_fact(pa: Dict[str, Any]) -> str:
    """How far the company news was read, when that limits what can be said. "" when the feed
    covered the window, when nobody looked (an ordinary-size move) and when the day is unknown."""
    if pa.get("_news_unavailable"):
        return "Company news could not be checked."
    oldest = _pa_day_label(pa.get("_news_oldest")) if pa.get("_news_truncated") else None
    if oldest is None or pa.get("_news_scanned") is False:
        return ""
    return f"Company news was checked only back to {oldest}."


def price_action_fact_text(pa: Dict[str, Any]) -> str:
    """A deterministic three-part insight built only from the section's own facts — the
    guard's replacement when the model's text contradicts them. No model, no names."""
    window = _pa_window_phrase(pa.get("window_label"))
    chg = _num_or_none_np(pa.get("change_pct"))
    direction = str(pa.get("direction") or "flat")
    if chg is None or direction == "flat":
        first = f"The stock was roughly flat {window}"
    else:
        verb = "rose" if chg > 0 else "fell"
        first = f"The stock {verb} {abs(chg):.1f}% {window}"
    mk = pa.get("_market") if isinstance(pa.get("_market"), dict) else None
    m = _num_or_none_np((mk or {}).get("change_pct"))
    if m is not None:
        if abs(m) < 0.05:
            first += " while the S&P 500 was flat"
        else:
            first += f" while the S&P 500 {'rose' if m > 0 else 'fell'} {abs(m):.1f}%"
        read = (mk or {}).get("read")
        if read == "company_specific":
            first += ", so the move was specific to the company"
        elif read == "market_wide":
            first += ", largely in step with the broad market"
        elif read == "partly_market":
            first += ", which explains only part of the move"
        elif read == "market_larger":
            first += ", far more than the stock moved"
    sentences = [first + "."]
    floor = pa.get("_floor") if isinstance(pa.get("_floor"), dict) else None
    event = pa.get("event") if isinstance(pa.get("event"), dict) else None

    ec = pa.get("_earnings") if isinstance(pa.get("_earnings"), dict) else None
    if ec:
        day = _pa_day_label(ec.get("date")) or "a recent date"
        s2 = (
            f"It reported quarterly results on {day}" if ec.get("reported")
            else f"Its quarterly results are scheduled for {day}"
        )
        bits: List[str] = []
        res = ec.get("eps_result")
        sp = ec.get("eps_surprise_pct")
        by = f" by {abs(sp):.0f}%" if isinstance(sp, (int, float)) and math.isfinite(sp) else ""
        if res == "beat":
            bits.append(f"EPS beat estimates{by}")
        elif res == "miss":
            bits.append(f"EPS missed estimates{by}")
        elif res == "in_line":
            bits.append("EPS was in line with estimates")
        rev = ec.get("revenue_result")
        if rev == "above":
            bits.append("revenue came in above the estimate")
        elif rev == "below":
            bits.append("revenue came in below the estimate")
        elif rev == "in_line":
            bits.append("revenue was in line with the estimate")
        if not ec.get("reported"):
            s2 += ", and the figures are not in the data yet"
        elif bits:
            s2 += ": " + " and ".join(bits)
        sentences.append(s2 + ".")
        reaction = _num_or_none_np(ec.get("reaction_pct"))
        if not ec.get("reported"):
            pass
        elif ec.get("position") in ("on_last_bar", "after_last_bar"):
            sentences.append("The market's reaction to those results may not be in this chart yet.")
        elif _pa_report_not_cause(pa):
            sentences.append(_pa_report_context_fact(pa))
        elif reaction is not None:
            sentences.append(
                f"The shares {'rose' if reaction > 0 else 'fell'} {abs(reaction):.1f}% "
                f"across the report."
            )
    elif event and event.get("tag") and event.get("date"):
        sentences.append(f"The move is measured from {event['date']} ({event['tag']}).")
    elif floor and floor.get("reason") == "single_session":
        pct = _num_or_none_np(floor.get("session_move_pct"))
        day = _pa_day_label(floor.get("session_date"))
        what = (
            f"a single session {'up' if pct > 0 else 'down'} {abs(pct):.1f}%"
            if pct is not None else "a single session of 10% or more"
        )
        sentences.append(
            f"The window includes {what}{f' on {day}' if day else ''}, large even for a stock "
            f"that swings a lot."
        )
    elif floor:
        sentences.append("A move this large is significant even for a stock that swings a lot.")
    elif not (mk and mk.get("read") == "market_wide"):
        sentences.append("No single cause is confirmed in the data.")
    # With no cause named above, how far the news was read is part of the answer.
    event_named = bool(event and event.get("tag") and not (
        ec and str(event["tag"]).startswith("Earnings")))
    results_named = bool(
        ec and ec.get("reported") and not _pa_report_not_cause(pa)
        and ec.get("position") not in ("on_last_bar", "after_last_bar")
    )
    news_read = _pa_news_read_fact(pa)
    if news_read and not (
        event_named or results_named or (mk and mk.get("read") == "market_wide")
    ):
        sentences.append(news_read)
    return _strip_dashes(" ".join(sentences))


def _num_or_none_np(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


# Backstop for a report the shares moved AGAINST: a sentence that still makes the results the
# cause ("dropped 28.1%, driven by a quarterly report"). Read one sentence at a time; a
# negation ("not because of the results") or a contrast between the two ("fell despite strong
# results") is honest, and so is a sentence naming the opposite move ("results sent it up 9%").
# A bare "report" is not the results: "a short seller report" is another cause, and replacing
# that sentence lost the real one (2026-12-20). Nor are trial or test results.
_PA_RESULTS_NOUN = (
    r"(?<!trial\s)(?<!test\s)(?<!study\s)"
    r"(?:results?|earnings|quarterly\s+(?:report|update|numbers))\b"
)
_PA_NO_CONTRAST = (
    r"(?:(?!\b(?:despite|even|though|although|while|but|not|never|after|before|since|ahead|"
    r"rather|instead|whereas|analyst|outweigh\w*|offset\w*|overshadow\w*|ignor\w*|yet|"
    r"however|following|alongside)\b|,\s+(?:so|and|with)\b|\s+and\s+(?:an?|the)\b)"
    r"(?:[^.;!?]|\.(?=\d))){0,90}?"
)
_PA_RESULTS_CAUSE_RES: Tuple["re.Pattern[str]", ...] = tuple(
    re.compile(p, re.IGNORECASE) for p in (
        r"\b(?:driven\s+by|because(?:\s+of)?|due\s+to|caused\s+by|triggered\s+by|sparked\s+by|"
        r"fueled\s+by|thanks\s+to|as\s+a\s+result\s+of|on\s+the\s+back\s+of|"
        r"stem(?:s|med|ming)\s+from|punish(?:ed|ing)|"
        r"(?:main|primary|key|clear)\s+(?:cause|driver|reason|catalyst)\s+"
        r"(?:(?:of|for|behind)\s+[^,;]{1,40}?\s+)?(?:is|was|were))\b"
        + _PA_NO_CONTRAST + r"\b" + _PA_RESULTS_NOUN,
        r"\b" + _PA_RESULTS_NOUN + _PA_NO_CONTRAST
        + r"\b(?:drove|caused|sparked|triggered|sent|pushed|dragged|sank|lifted|fueled|"
        r"(?:is|was|were)\s+the\s+(?:main|primary|key|clear)\s+(?:cause|driver|reason|catalyst))\b",
    )
)
_PA_CAUSE_NEGATED = re.compile(
    r"(?:\b(?:nothing|neither|none|unexplained|unclear|puzzling|hard\s+to\s+explain)\b|"
    r"\bnot\b|\bnever\b|n['’]t\b|\bno\b|\bnor\b|\brather\s+than\b|\binstead\s+of\b|"
    r"\bwithout\b)[^.;]{0,30}$", re.IGNORECASE,
)
# "because the results themselves do not explain it": the denial follows the match. Only a
# denial of the CAUSE counts; "because the results did not impress" still blames them.
_PA_CAUSE_DENIED_AFTER = re.compile(
    r"^[^.;]{0,30}(?:\b(?:do|does|did|is|are|was|were|can|could)\s*(?:not|n['’]t)\b|\bcannot\b)"
    r"\s+(?:\w+\s+){0,3}?(?:explain|account|caus|driv|trigger|reason|catalyst|behind|responsible)",
    re.IGNORECASE,
)
# An up/down word about the business, not the shares ("costs up 40%", "cash burn rising").
_PA_NOT_THE_SHARES = re.compile(
    r"\b(?:costs?|expenses?|spending|burn|loss(?:es)?|debt|revenues?|sales|margins?|estimates?)"
    r"\s+(?:(?!(?:shares?|stock|it|them)\b)\w+\s+){0,2}$", re.IGNORECASE,
)
_PA_UP_WORDS = re.compile(
    r"\b(?:up|rose|ris(?:e|es|en|ing)|gain\w*|jump\w*|climb\w*|surg\w*|rall(?:y|ied|ies|ying)|"
    r"higher|soar\w*|advanc\w*)\b", re.IGNORECASE,
)
_PA_DOWN_WORDS = re.compile(
    r"\b(?:down|fell|fall(?:s|en|ing)?|drop\w*|declin\w*|slid\w*|slump\w*|plung\w*|tumbl\w*|"
    r"lower|lost|sank|slipp\w*|retreat\w*|selloff)\b", re.IGNORECASE,
)


def _pa_blames_results(text: str, pa: Dict[str, Any]) -> bool:
    """True when `text` makes the results the cause of a move the shares made AGAINST them."""
    if _pa_report_not_cause(pa) != "opposite":
        return False
    fell = (_num_or_none_np(pa.get("change_pct")) or 0.0) < 0
    other_way = _PA_UP_WORDS if fell else _PA_DOWN_WORDS
    start = 0
    for end in _sentence_ends(text) + [len(text)]:
        sentence, start = text[start:end], end
        if not sentence.strip() or any(
            not _PA_NOT_THE_SHARES.search(sentence[:m.start()])
            for m in other_way.finditer(sentence)
        ):
            continue
        for p in _PA_RESULTS_CAUSE_RES:
            for m in p.finditer(sentence):
                if not (_PA_CAUSE_NEGATED.search(sentence[:m.start()])
                        or _PA_CAUSE_DENIED_AFTER.search(sentence[m.end():])):
                    return True
    return False


# "No headline explains it" is a claim nobody checked (2026-12-28). The feed is the newest 20
# articles and only headlines naming a known kind of event reach the model: Tesla's report denied
# any "dated headlines in the window" when news was read for its last days only. Denied means "no
# headline", "not explained by any news", "headlines do not explain it", "news flow was quiet" or
# "no event in the window"; one item the text names ("the Dec 12 headline", "news of a recall") is
# honest, and so is a denial in another clause.
_PA_NEWS_NOUN = re.compile(   # not News Corp, a news release, headline EPS or headline risk
    r"\b(?:news(?:flow)?(?!\s+(?:corp|releases?\b))|articles?"
    r"|headlines?(?!\s+(?:risks?|eps|earnings|numbers?|figures?|growth|inflation)\b))\b",
    re.IGNORECASE,
)
_PA_CLAUSE_STOP = re.compile(
    r"[;:()—–]|\s-\s|\b(?:and|but|so|because|since|as|yet|though|although|while|whereas|"
    r"however|which|when|before|after)\b", re.IGNORECASE,
)
_PA_IN_WINDOW = re.compile(
    r"\s+(?:in|over|during|within|inside)\s+(?:the|this|that)\s+(?:\w+\s+)?(?:window|period)\b",
    re.IGNORECASE,
)
_PA_NO = (
    r"\b(?:no(?!\s+(?:doubt|longer|matter|wonder|surprise|fewer|less|more)\b)|without|nothing|"
    r"absent|neither|nor(?:\s+(?:do|does|did|is|are|was|were|has|have|can))?|"
    r"(?:none|absence|devoid|void|dearth|free)\s+of|lack(?:s|ed|ing)?(?:\s+of)?|"
    r"(?:hardly|barely|scarcely)\s+any|not\s+(?:much|a\s+(?:whisper|word|hint|trace)\s+of)|"
    r"un(?:explained|supported|accompanied)\s+by)\s+"
)
_PA_NOT = r"(?:\b(?:not|never|cannot)|n['’]t)\s+"
_PA_WORD = r"[\w'’&%/.-]+,?\s+"
# A word of the news word's own phrase, or of the list it closes ("quarterly report or dated").
_PA_PHRASE_WORD = (
    r"(?!(?:in|to|on|by|from|for|with|of|at|against|beyond|is|are|was|were|be|been|has|have|"
    r"had|do|does|did|can|could|will|would)\b)" + _PA_WORD
)
_PA_LINKED_TO = (
    r"(?:expla\w+|driven|caused|tied?|link(?:ed)?|connection|attribut\w+|supported|accompanied|"
    r"matched|triggered|traced|related|backed|confirmed|due|down|reaction|response)\s+"
    r"(?:by|to|with|from)\s+"
)
# The three ways to deny the news word a clause ends on.
_PA_NO_NEWS = re.compile(
    f"{_PA_NO}(?:{_PA_PHRASE_WORD}){{0,10}}(?:in\\s+(?:the|any)\\s+(?:{_PA_PHRASE_WORD}){{0,2}})?$",
    re.IGNORECASE,
)
_PA_NOT_ANY_NEWS = re.compile(
    f"{_PA_NOT}(?:{_PA_WORD}){{0,10}}?(?:any|an?|single)\\s+(?:{_PA_PHRASE_WORD}){{0,6}}$",
    re.IGNORECASE,
)
_PA_NOT_BY_NEWS = re.compile(
    f"(?:{_PA_NO}|{_PA_NOT})(?:{_PA_WORD}){{0,8}}?{_PA_LINKED_TO}(?:{_PA_PHRASE_WORD}){{0,6}}$",
    re.IGNORECASE,
)
_PA_NEWS_OF = re.compile(r"\s+(?:of|about|that|which|on|from)\b", re.IGNORECASE)
_PA_NEWS_EXPLAINS_NOTHING = re.compile(
    r"(?:\s+(?!(?:of|about|that|which|on|after)\b)[\w'’-]+){0,6}?\s+(?:"
    r"(?:(?:do|does|did|can|could)(?:\s*not|n?['’]t)|fail(?:s|ed)?\s+to)\s+"
    r"(?:\w+\s+){0,2}?(?:explain|account|justify|support"
    r"|point\s+to\s+(?:an?|any)\s+(?:\w+\s+)?(?:cause|reason|trigger|driver)\b)"
    r"|(?:is|are|was|were)\s+(?:absent|missing|lacking)\b)", re.IGNORECASE,
)
# "little news", "zero headlines", "a quiet news window", "quiet on the news front". Not "a little
# news", nor "changed little on news of the deal".
_PA_SCANT_NEWS = re.compile(
    r"(?<!\ba )\b(?:little|scant|zero|sparse)\s+(?:in\s+the\s+(?:way\s+of\s+)?)?"
    r"(?:(?!(?:until|despite|amid|through|about)\b)" + _PA_PHRASE_WORD + r"){0,2}$"
    r"|\b(?:light|thin|short)\s+on\s+(?:\w+\s+)?$", re.IGNORECASE,
)
_PA_QUIET = re.compile(r"\b(?:quiet|silent|thin|slow|blank|empty)\s+$", re.IGNORECASE)
_PA_QUIET_ON_THE = re.compile(
    r"\b(?:quiet|silent|calm|nothing|little)\s+(?:\w+\s+)?on\s+the\s+(?:[\w-]+\s+){0,2}$", re.IGNORECASE)
_PA_NEWSLESS = re.compile(r"[- ](?:vacuum|void|free)\b", re.IGNORECASE)
# What follows a bare "news" or "the headlines": "flow was quiet", "offers no reason for the move".
# "Thin on detail" and "no reason for concern" say something about the news.
_PA_NEWS_SAYS_NOTHING = re.compile(
    r"(?:\s+(?:flow|tape|feed|wire|cycle|coverage))?(?:\s+in\s+the\s+window)?\s+(?:"
    r"(?:is|are|was|were|has\s+been|stayed|remained|went|ran)\s+(?:\w+ly\s+|very\s+)?"
    r"(?:quiet|silent|empty|blank|thin|light|sparse|scarce|missing|non-?existent)\b"
    r"(?!\s+for\s+the\s+(?:sector|market|industry)\b)(?!\s+(?:on|about)\s+(?!(?:the\s+)?(?:cause|reason|why|move)\b))"
    r"|(?:offer|give|provide|hold)(?:s|e?d)?\s+(?:no|little)\s+(?:\w+\s+){0,2}?"
    r"(?:explanation|reason|cause|answer|clue)s?\b"
    r"(?!\s+(?:to|for\s+(?!(?:the|this|that|its|an?|such)\s+(?:[\w.%-]+\s+){0,2}(?:move|fall|drop|declin|slid|loss"
    r"|rise|gain|jump|climb|rally|surge|slump|swing|change|retreat|advance|selloff|pullback)))))", re.IGNORECASE,
)
_PA_BARE_NEWS = re.compile(
    r"(?:^\W*|\bthe\s+)(?:(?:available|recent|latest|dated|matched|reported|company)\s+){0,2}$",
    re.IGNORECASE,
)
# "No catalyst was reported", "no filing explains it", "no event in the window". A confirmed cause,
# a scheduled event and an earnings report are other questions, and their denial can be a fact.
_PA_NO_EVENT = re.compile(
    r"\b(?:no|without)\s+(?:(?!(?:the|its|single|one|other|confirmed|scheduled|"
    r"upcoming|due|quarterly|earnings|results|guidance|dividend)\b)[\w'’-]+,?\s+){0,6}?"
    r"(?:catalysts?|events?|announcements?|press\s+releases?|filings?|developments?)"
    r"(?!\s+in\s+(?:the|its)\s+(?!(?:\w+\s+)?(?:window|period|news|headlines|data)\b))"
    r"(?:\s+(?!(?:confirmed|needed|required|due|scheduled|planned|expected|earnings)\b)[\w'’-]+){0,5}?\s+"
    r"(?:(?:explain(?:s|ed)?|accounts?\s+for)(?!\s+(?:the\s+)?(?:whole|full|entire|all)\b)|lines?\s+up|preceded"
    r"|(?:was|were|has\s+been|have\s+been)\s+(?:reported|announced|disclosed|published)"
    r"|(?:in|during|over|within|inside)\s+(?:the|this|that)\s+(?:\w+\s+)?(?:window|period))\b"
    r"(?!\s+(?:is|are|was|were)\s+(?:\w+\s+)?confirmed)"
    r"|\bnothing\s+(?!else\b)(?:dated|(?:\w+\s+)?(?:was|has\s+been)\s+(?:reported|announced|disclosed|published))\b"
    r"|\b(?:reported|announced|disclosed|published)\s+nothing\s+(?:\w+\s+)?(?:in|during|over|within)\s+"
    r"(?:the|this|that)\b", re.IGNORECASE,
)
# The same claim in other words: "a newsless month", "the company stayed silent", "nothing happened",
# "without a clear catalyst". Not "without a confirmed catalyst", "no single filing", a company silent
# on its guidance or an update on one subject.
_PA_THING = (
    r"(?:catalysts?|triggers?|events?|developments?|announcements?|disclosures?|filings?|updates?|stor(?:y|ies)"
    r"|press\s+releases?|(?:fresh|new|outside)\s+information)\b"
    r"(?!\s+(?:(?:to|in)\s+(?:the|its|their)\s+(?!(?:[\w-]+\s+)?(?:window|period|data|record)\b)"
    r"|on\b|about\b|regarding\b|that\s+(?:chang|alter)))"
)
_PA_ANY = (
    r"(?:(?:any|an?|even|single|obvious|clear|material|notable|visible|fresh|new|company|company-specific|"
    r"corporate|outside|public|reported|reportable|newsworthy|recent|major|real|specific)\s+)"
)
_PA_NOT_ONE = r"\b(?:no(?!\s+single\b)|zero|not\s+(?:one|any|a\s+single))\s+"
_PA_NOTHING_HAPPENED = re.compile("|".join((
    r"\b(?:news|headline|event|catalyst|announcement)[- ]?(?:less|free)\b|\buneventful(?:ly)?\b",
    r"\b(?:news|information|media)\s+(?:blackout|drought|vacuum|void)\b|\bin\s+a\s+vacuum\b"
    r"|\bout\s+of\s+(?:nowhere|the\s+headlines)\b|\bon\s+(?:thin\s+)?air\b",
    # somebody or something was quiet
    r"\b(?:company|firm|management|boardroom|newswires?|wires?|press|media|newsroom|tape)\s+(?:[\w-]+\s+){0,3}?"
    r"(?:silent|quiet|mum|dark)\b(?!\s+(?:on|about)\s+(?!(?:the\s+)?(?:company|stock|shares?|move)\b))"
    r"|\bsilence\s+from\b|\ball\s+(?:(?:was|is|has\s+been)\s+)?quiet\b",
    r"(?<!\bafter\sa\s)\b(?:silent|quiet|blank|empty)\s+(?:[\w-]+\s+){0,2}?"
    r"(?:months?|weeks?|stretch|period|spell|window)\b(?!\s+for\s+the\s+(?:\w+\s+)?(?:market|sector|industry)\b)"
    r"|\b(?:calendar|record|pipeline|wires?|tape|window)\b[^,;.]{0,40}\b(?:empty|blank)\b",
    # nothing was said, reported or filed
    r"\b(?:sa(?:id|ying|ys?)|releas\w+|publish\w*|announc\w+|offered|gave|had|with)\s+(?:[\w-]+\s+){0,2}?"
    r"nothing\b(?!\s+(?:(?:new|more|further)\s+)?(?:that|about|on|of|since|else)\b)",
    r"\bnothing\s+(?:(?!(?:that|the|else|in|about|on)\b)[\w-]+\s+){0,3}?(?:happened|occurred|surfaced|emerged"
    r"|newsworthy|filed|new(?!\s+(?:about|on|for|in)\b)|landed|published|preceded)\b"
    r"|\bnothing\s+(?:from\s+the\s+(?:company|firm)|(?:hit|on)\s+the\s+(?:wire|tape)"
    r"|(?:reported|announced|disclosed)\s+(?:in|during|over|within))\b"
    r"|\b(?:nobody|no\s+one)\s+(?:\w+\s+)?(?:reported|published|announced)\b",
    r"\b(?:did|has|have)(?:\s*not|n['’]t)\s+announced?\s+any(?:thing\b(?!\s+(?:about|on)\b)|\s+"
    + _PA_ANY + r"{0,2}" + _PA_THING + r")",
    r"\bneither\b[^.;]{0,60}?\b(?:produced|published|said|reported|announced|released|issued|offered)\s+"
    r"anything\b(?!\s+(?:about|on)\b)"
    r"|\bneither\s+(?:\w+\s+)?(?:filings?|announcements?|events?|press\s+releases?)\s+nor\b",
    # no such thing
    r"\b(?:absent|absence\s+of|devoid\s+of|free\s+of|dearth\s+of|in\s+vain\s+for|lack(?:s|ed|ing)?(?:\s+of)?"
    r"|without)\s+" + _PA_ANY + r"{0,4}" + _PA_THING,
    r"\bwithout\s+(?:being\s+told|hearing|learning|a\s+word)\b"
    r"|\b(?:not|never)\s+(?:\w+\s+){0,3}?(?:by|to)\s+anything\b"
    r"|\bnothing\s+in\s+(?:the|its)\s+(?:[\w-]+\s+)?(?:record|filings|releases|calendar)\b",
    _PA_NOT_ONE + _PA_ANY + r"{0,3}" + _PA_THING + r"(?![^.;,]*\b(?:confirmed|scheduled|due|planned|expected|needed"
    r"|required|since|followed)\b)(?!(?:\s+\w+){0,6}?\s+(?:explain\w*|accounts?\s+for)\s+(?:the\s+)?"
    r"(?:whole|full|entire|all)\b)(?!\s+from\s+(?:the\s+)?(?:earnings|results)\b)",
    r"\b(?:there\s+(?:was|were)|produced)\s+none\b|\bnone\s+(?:occurred|ran|came|appeared|emerged)\b"
    r"|\bnone\s+of\s+the\s+news\b|\bfew\s+headlines\s+(?:appeared|ran|came|emerged)\b"
    r"|\blittle\s+was\s+(?:reported|said|published)\s+about\s+the\s+(?:company|stock)\b",
    # the news itself stopped
    r"\bnews(?:\s*flow)?\s+(?:had\s+|has\s+)?(?:dried\s+up|vanished|ran\s+dry)\b"
    r"|\bheadlines?\s+(?:that\s+)?never\s+(?:came|existed|arrived|appeared|ran)\b"
    r"|\b(?:news|press|media)\s+(?:cycle\s+)?(?:ignored|overlooked)\b"
    r"|\b(?:news\s+(?:about|on|of)\s+(?:the\s+)?(?:company|stock|firm)|events?|announcements?|developments?"
    r"|updates?)\s+(?:is|are|was|were|remained|stayed)\s+(?:\w+\s+)?(?:missing|absent|scarce|lacking|non-?existent)\b",
)), re.IGNORECASE)
# "… beyond the Dec 9 recall" names what there was.
_PA_BUT_FOR = re.compile(
    r"\b(?:beyond|except|besides|other\s+than|apart\s+from|aside\s+from|until)\b", re.IGNORECASE)
# The prompt's own words ("none flagged in the news that was read"): true of what was read.
_PA_NEWS_READ = re.compile(
    r"\b(?:news|headlines?|articles?|stories)\s+(?:(?:that\s+)?(?:was|were)\s+|(?:that\s+)?we\s+)?read\b",
    re.IGNORECASE)
_PA_NAMED_NEWS = re.compile(
    r"\b(?:the|that|this|these|those|its|their|his|her|\d[\w,.%]*)\s+"
    r"(?:(?!(?:n?or|any|an?|no|not|without|nothing|none|neither|absen\w*|lack\w*)\b)"
    + _PA_PHRASE_WORD + r"){0,4}$", re.IGNORECASE,
)
# "the headlines", "in the news", "the available news": all of it, not one item.
_PA_ALL_NEWS = re.compile(
    r"\b(?:in\s+the|the\s+(?:available|recent|dated|matched|reported))\s+$", re.IGNORECASE,
)
# "No other headline explains it" stands beside the one the text named, "no headline is confirmed
# as the cause" is the card's own answer, and "none explains the whole drop" leaves room for one:
# honest, all three. After a denial "no other" is one more ("no results were due, and no other …").
_PA_NO_OTHER = re.compile(
    r"\b(?:no|little|the|without|absent|(?<!\bor\s)(?P<any>any))\s+other\s+"
    r"(?:" + _PA_PHRASE_WORD + r"){0,4}$", re.IGNORECASE,
)
_PA_NO_OTHER_THING = re.compile(r"\bno\s+other\s+(?:[\w-]+\s+){0,2}?" + _PA_THING, re.IGNORECASE)
_PA_DENIAL = re.compile(
    r"\b(?:no|not|never|nothing|none|neither|nor|without|cannot|absent|lack(?:s|ed|ing)?)\b|n['’]t\b",
    re.IGNORECASE)
_PA_HONEST_AFTER = re.compile(
    r"(?:\s+(?:items?|stor(?:y|ies)|events?))?(?:(?:,|,?\s+n?or)\s+[\w'’-]+){0,3}"
    r"(?:\s+in\s+the\s+window)?\s+(?:"
    r"(?:is|are|was|were|has\s+been|have\s+been)\s+(?:\w+\s+)?confirmed"
    r"|(?:explain(?:s|ed)?|account(?:s|ed)?\s+for)\s+(?:the\s+)?(?:whole|full|entire|all))\b", re.IGNORECASE)
_PA_OR_BEFORE = re.compile(r"\bn?or\b[^,]*$", re.IGNORECASE)
_PA_OR_AFTER = re.compile(r",?\s+(?:[\w'’-]+\s+){0,3}?n?or\b", re.IGNORECASE)
_PA_CLAUSE_MAX = 240


def _pa_news_named(clause: str, noun: str, after: str) -> bool:
    """True when the news word means one item the text names."""
    named = _PA_NAMED_NEWS.search(clause)
    if named is None:
        return False
    phrase = named.group().lower()
    if not phrase.startswith("the ") or any(ch.isdigit() for ch in phrase):
        return True
    everything = noun.lower() in ("headlines", "articles") or _PA_IN_WINDOW.match(after)
    return not (everything or _PA_ALL_NEWS.search(clause))


def _pa_other_than_named(before: str) -> bool:
    """True when the news word after `before` (its sentence so far, with the sentence in front of
    it) means the news besides the item just named."""
    m = _PA_NO_OTHER.search(before)
    # "not explained by any other headline" holds its own denial; one more is a denied item.
    return m is not None and len(_PA_DENIAL.findall(before[:m.start()])) == (1 if m["any"] else 0)


def _pa_denies_news(text: str) -> bool:
    """True when a sentence says there was no news, headline or event, or that none explains the
    move."""
    start, previous = 0, ""
    for end in _sentence_ends(text) + [len(text)]:
        sentence, lead = text[start:end], previous
        start, previous = end, sentence[-_PA_CLAUSE_MAX:]
        but_for = max((m.start() for m in _PA_BUT_FOR.finditer(sentence)), default=-1)
        read = _PA_NEWS_READ.search(sentence)
        if not read and any(m.start() > but_for for p in (_PA_NO_EVENT, _PA_NOTHING_HAPPENED)
                            for m in p.finditer(sentence)):
            return True
        if not read and any(m.start() > but_for and _PA_DENIAL.search(lead + sentence[:m.start()])
                            for m in _PA_NO_OTHER_THING.finditer(sentence)):
            return True
        for noun in _PA_NEWS_NOUN.finditer(sentence):
            if read and read.start() <= noun.start() < read.end():
                continue
            after = sentence[noun.end():noun.end() + _PA_CLAUSE_MAX]
            if _PA_HONEST_AFTER.match(after) or _pa_other_than_named(lead + sentence[:noun.start()]):
                continue
            before = sentence[max(0, noun.start() - _PA_CLAUSE_MAX):noun.start()]
            clause = _PA_IN_WINDOW.sub("", _PA_CLAUSE_STOP.split(before)[-1])
            # A comma ends the clause, except inside a list ("no report, guidance or headline").
            if not (_PA_OR_BEFORE.search(clause) or _PA_OR_AFTER.match(after)):
                clause = clause.rsplit(",", 1)[-1]
            if noun.start() > but_for and (
                _PA_SCANT_NEWS.search(clause) or _PA_NEWSLESS.match(after)
                or (_PA_QUIET.search(clause) and not _PA_NEWS_OF.match(after))
                or (_PA_QUIET_ON_THE.search(clause) and after.lower().startswith(" front"))
                or (_PA_BARE_NEWS.search(clause) and _PA_NEWS_SAYS_NOTHING.match(after))
            ):
                return True
            if _pa_news_named(clause, noun.group(), after):
                continue
            if (_PA_NO_NEWS.search(clause) or _PA_NOT_ANY_NEWS.search(clause)
                    or (_PA_NOT_BY_NEWS.search(clause) and not _PA_NEWS_OF.match(after))
                    or _PA_NEWS_EXPLAINS_NOTHING.match(after)):
                return True
    return False


def _pa_feed_was_empty(pa: Dict[str, Any]) -> bool:
    """True only when the feed was read and held no dated article: "no news" is then a fact."""
    return bool(
        pa.get("_news_scanned") and not pa.get("_news_unavailable")
        and "_news_oldest" in pa and pa["_news_oldest"] is None
    )


def guard_price_action_narrative(
    text: str, pa: Dict[str, Any], ticker: Optional[str] = None,
) -> str:
    """Replace a price-action insight that lands on the forbidden verdict ("routine",
    "normal range", "not a fundamental change", "noise" …) with the deterministic fact
    text, when the card is floored, Notable+ or carries a report. The same for one that blames
    the move on results the shares moved against, and for one that says no news or headline
    explains it when only part of the news was read. Otherwise unchanged."""
    if not text or not isinstance(pa, dict):
        return text
    hit = _price_action_guard_hit(text, pa) if _price_action_guard_active(pa) else None
    if hit is None and _pa_blames_results(text, pa):
        hit = "results blamed for a move against them"
    if hit is None and _pa_denies_news(text) and not _pa_feed_was_empty(pa):
        hit = "news denied that was not all read"
    if hit is None:
        return text
    replacement = price_action_fact_text(pa)
    ec = pa.get("_earnings") if isinstance(pa.get("_earnings"), dict) else None
    logger.warning(
        "[price-action-guard] replaced the model insight with the fact text: ticker=%s "
        "tier=%s floor=%s earnings=%s pattern=%s",
        ticker, pa.get("tier"), (pa.get("_floor") or {}).get("reason"),
        (ec or {}).get("position"), hit,
    )
    return replacement


def _fmt_millions_usd(v: Any, currency: Any = None, *, unknown_prefix: str = "$") -> Optional[str]:
    """A Revenue Engine value (always MILLIONS on the wire) as a compact amount:
    209586.0 → "$209.6B". The prompts used to print the raw number beside the section's
    `revenue_unit`, which said "Billions" for any $1B+ company — telling the model iPhone
    earned 209,586 billion. None when missing / non-finite (or a bool).

    `currency` is the engine's `reporting_currency`: a non-USD code prefixes the amount with
    the code instead of "$" ("TWD 2.16T", "-TWD 394M"), so a TWD filer's segments never read
    as dollars to the model; USD keeps the "$". An UNKNOWN currency (None or garbage) takes
    `unknown_prefix` — "$" by default (`app.utils.currency.money_prefix`), "" at the engine's
    prompt sites, which never dress an unconfirmed currency as dollars (final review
    2026-10-09)."""
    if isinstance(v, bool):
        return None
    try:
        m = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(m):
        return None
    prefix = unknown_prefix if currency_code(currency) is None else money_prefix(currency)
    amount = m * 1e6
    sign = "-" if amount < 0 else ""
    a = abs(amount)
    if a >= 1e12:
        return f"{sign}{prefix}{a / 1e12:.2f}T"
    if a >= 1e9:
        return f"{sign}{prefix}{a / 1e9:.1f}B"
    if a >= 1e6:
        return f"{sign}{prefix}{a / 1e6:.0f}M"
    return f"{sign}{prefix}{a:,.0f}"


_UNCONFIRMED_CURRENCY_NOTE = (" (amounts in the company's reporting currency, not confirmed — "
                              "never assume US dollars)")


def _engine_currency_note(engine: Dict[str, Any]) -> str:
    """One clause for the segment figures beside it: "" for a CONFIRMED USD engine (its figures
    read "$"), the code for a non-USD one, and — final review 2026-10-09 — the unconfirmed clause
    for an UNKNOWN currency, whose figures carry no symbol (they used to read "$" beside statement
    lines in the filer's own code). Never converted: the model is told the figures are in that
    currency, not that they equal any dollar amount."""
    code = currency_code(engine.get("reporting_currency")) if isinstance(engine, dict) else None
    if code == "USD":
        return ""
    if code is None:
        return _UNCONFIRMED_CURRENCY_NOTE
    return (f" (amounts in {code}, the company's reporting currency — not US dollars; never "
            f"convert them)")


#: The Revenue Engine takeaway renders INSIDE the card whose rows every shipped iOS build prints
#: with a hard-coded "$" (no build decodes `reporting_currency`), so for any engine whose currency
#: is not CONFIRMED US dollars the note carries NO money amount — "TWD 1.70T" in the note under a
#: "$1.70T" row contradicted the card (final review 2026-10-09). This instruction overrides the
#: STYLE block's "cite a concrete number": the cached Stage B evidence still lists amounts.
_ENGINE_NO_AMOUNTS = (
    "Do not state any money amount (the card beside this line shows the figures in its own "
    "format); cite the shares of revenue and the YoY changes only."
)
#: The same rule where the closing line forbids a YoY number, and where it also forbids the
#: shares (no real business line): never ask for a figure the line above has just ruled out.
_ENGINE_NO_AMOUNTS_SHARES_ONLY = _ENGINE_NO_AMOUNTS.replace(
    "the shares of revenue and the YoY changes only", "the shares of revenue only")
_ENGINE_NO_AMOUNTS_NO_FIGURES = _ENGINE_NO_AMOUNTS.split(";")[0] + "."


#: XBRL names that say nothing about a business ("Reportable Segment" was narrated as one on
#: ENPH, "Other Segments" on DELL). Mirrors the collector's `_is_placeholder_segment`, which
#: this module cannot import: the collector imports this one.
_PLACEHOLDER_SEGMENT_NAMES = frozenset({
    "", "unknown", "other", "unallocated", "other segments", "other segment", "all other",
    "all other segments", "reportable segment", "reportable segments", "operating segment",
    "operating segments", "segment", "segments",
})
#: Below this share of segment revenue with a prior-year figure, the note describes the mix
#: only: SNDK's Consumer (14% of revenue, the one measured line) was called "the engine".
_ENGINE_MIN_MEASURED_SHARE = 0.7
#: INTERNAL Revenue Engine key (2026-12-22, MERGE-1 follow-up): of the row shown as "Other",
#: the part (millions) that had a prior-year figure before the revenue the segments leave
#: unattributed was folded into it (`ticker_report_data_collector._fold_unattributed_remainder`).
#: The row itself reads "No prior-year figure" (a YoY over the remainder would be a wrong
#: number), but the gate above counts this part as measured: folding 2% into a filer's 40%
#: "Other [member]" must not turn a measured mix into "describe the mix only". It rides on its
#: own collection field (`CollectedTickerData.revenue_engine_other_measured`, never inside the
#: cached engine, so a build that does not know it never copies it), `assemble_report` puts it
#: on the report's own engine copy, and `build_narrative_jobs` pops it from there: no stored
#: report carries it.
ENGINE_OTHER_MEASURED_KEY = "_other_measured_revenue"


def _is_placeholder_segment(name: Any) -> bool:
    return " ".join(str(name or "").split()).casefold() in _PLACEHOLDER_SEGMENT_NAMES


def _measured_segment_share(rows: List[Dict[str, Any]]) -> float:
    """The share of segment revenue that has a prior-year figure, 0.0 when nothing does. Over
    the segments' own sum, as a gross stack adds to more than reported revenue; "Unallocated"
    is left out, since it never has a prior year. A row with no YoY of its own still counts its
    `measured` part (a folded "Other", `ENGINE_OTHER_MEASURED_KEY`), never more than the row."""
    counted = [r for r in rows if r["curr"] > 0 and str(r["name"]).strip() != "Unallocated"]
    total = sum(r["curr"] for r in counted)
    if total <= 0:
        return 0.0
    return sum(
        r["curr"] if r["yoy_pct"] is not None else min(max(r.get("measured", 0.0), 0.0), r["curr"])
        for r in counted
    ) / total


def _fiscal_year_in(text: Any) -> Optional[int]:
    """2024 from "FY 2024", "FY2024" or "2024"; None when no single year is named."""
    years = set(re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", text if isinstance(text, str) else ""))
    return int(years.pop()) if len(years) == 1 else None


def _engine_year_lag(report: Dict[str, Any]) -> Optional[Tuple[int, int]]:
    """(segment year, latest reported year) when the segment figures are the OLDER ones, else
    None. Segmentation often lags the statements by a year: RKLB's bull case tied FY2024's +80%
    segment growth to FY2025's +38% revenue growth (2026-12-10)."""
    engine, forecast = report.get("revenue_engine"), report.get("revenue_forecast")
    segment_year = _fiscal_year_in(engine.get("period")) if isinstance(engine, dict) else None
    rows = forecast.get("annual_timeline") if isinstance(forecast, dict) else None
    years = [
        _fiscal_year_in(str(row.get("period"))) for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict) and not row.get("is_forecast")
    ]
    latest = max((y for y in years if y is not None), default=None)
    if segment_year is None or latest is None or segment_year >= latest:
        return None
    return segment_year, latest


def _revenue_engine_analysis_note_prompt(
    persona: PersonaConfig, evidence: str, shell: Dict[str, Any]
) -> str:
    re_section = shell.get("revenue_engine", {}) or {}
    segs = re_section.get("segments", []) or []
    eliminations = re_section.get("intersegment_eliminations")
    # The measured part of a folded "Other" (internal, `ENGINE_OTHER_MEASURED_KEY`): positive
    # and finite, else nothing is credited.
    other_measured = _num_or_none_np(re_section.get(ENGINE_OTHER_MEASURED_KEY))
    if other_measured is not None and other_measured <= 0:
        other_measured = None
    # The figures' own currency (the filer's reporting currency): never dressed as dollars. Only
    # a CONFIRMED USD engine prints amounts here (`_ENGINE_NO_AMOUNTS`).
    money = re_section.get("reporting_currency")
    amounts_ok = currency_code(money) == "USD"

    # Pre-compute YoY % and share-of-total per segment so the model
    # doesn't do arithmetic (it's bad at it) and so the prompt can
    # pick a frame deterministically.
    enriched: List[Dict[str, Any]] = []
    for s in [seg for seg in segs if isinstance(seg, dict)][:5]:
        name = str(s.get("name") or "Unknown")
        curr = _num_or_none_np(s.get("current_revenue")) or 0.0
        prior = _num_or_none_np(s.get("previous_revenue")) or 0.0
        total = _num_or_none_np(s.get("total_revenue")) or 0.0
        yoy_pct = ((curr - prior) / prior * 100) if prior > 0 else None
        share_pct = (curr / total * 100) if total > 0 else 0
        if yoy_pct is None:
            yoy_label = "YoY n/a"
        else:
            yoy_label = f"{yoy_pct:+.1f}% YoY"
        enriched.append({
            "name": name, "curr": curr, "prior": prior,
            "yoy_pct": yoy_pct, "yoy_label": yoy_label,
            "share_pct": share_pct, "measured": 0.0,
        })
    if other_measured is not None:
        # The fold's target only: the first "Other" with no YoY of its own (rows come largest
        # first, and the fold folds into the first row shown as "Other").
        folded = next((s for s in enriched if s["name"] == "Other" and s["yoy_pct"] is None), None)
        if folded is not None:
            folded["measured"] = other_measured

    closing = (
        "Use the YoY numbers above — don't invent them, don't restate them as a list."
    )
    no_amounts_rule = _ENGINE_NO_AMOUNTS
    focus = "Name what is shifting (or what is concentrated) and what it means for the business."
    if not enriched:
        seg_str = "no segment breakdown available"
        frame_hint = "Note the breakdown is unavailable and keep it short."
    else:
        if amounts_ok:
            seg_str = "; ".join(
                f"{s['name']} {_fmt_millions_usd(s['curr'], money) or 'n/a'} "
                f"({s['share_pct']:.0f}% of revenue, {s['yoy_label']})"
                for s in enriched
            )
        else:
            seg_str = "; ".join(
                f"{s['name']} ({s['share_pct']:.0f}% of revenue, {s['yoy_label']})"
                for s in enriched
            )

        # Frame hint — pick the most interesting story based on the data.
        # Rising threshold sits at 10% so mature-large-cap segments (Apple
        # Services, Oracle Cloud) get tagged; fading at -5% catches a real
        # decline without flagging noise.
        # Only REAL segments: "Other" (folded small lines), "Unallocated" (the gap to reported
        # revenue) and an XBRL placeholder are not a business line to lead with.
        real = [s for s in enriched if not _is_placeholder_segment(s["name"])]
        rising = [s for s in real if s["yoy_pct"] is not None and s["yoy_pct"] >= 10]
        fading = [s for s in real if s["yoy_pct"] is not None and s["yoy_pct"] <= -5]
        top = real[0] if real else None

        if top is None:
            frame_hint = (
                "The filing names no real business segment here. Say only that revenue is not "
                "broken out by business line; never describe a mix, a shift or an engine."
            )
            closing = "Do not restate the list above and do not cite a YoY number."
            no_amounts_rule = _ENGINE_NO_AMOUNTS_NO_FIGURES
            focus = "Say in plain words what that means for judging the business."
        elif (
            _measured_segment_share(enriched) < _ENGINE_MIN_MEASURED_SHARE
            # Every row reads "YoY n/a" (only a folded Other's credit passed the gate): a frame
            # rests on figures the prompt SHOWS, so never "steady" with no YoY above it
            # (2026-12-22, GATE-1).
            or all(s["yoy_pct"] is None for s in enriched)
        ):
            frame_hint = (
                "Most segment revenue has no comparable prior-year figure. Describe the current "
                f"mix only: {top['name']} carries {top['share_pct']:.0f}% of revenue"
                + (", so the engine is concentrated. " if top["share_pct"] >= 70 else ". ")
                + "Never describe growth, an engine of growth, a shift, a rotation or a steady mix."
            )
            closing = "Do not cite a YoY number and do not restate the segments as a list."
            no_amounts_rule = _ENGINE_NO_AMOUNTS_SHARES_ONLY
            focus = "Name what revenue rests on today and what it means for the business."
        elif rising and fading:
            frame_hint = (
                f"There's a clear mix rotation: {rising[0]['name']} is rising "
                f"({rising[0]['yoy_label']}) while {fading[0]['name']} is fading "
                f"({fading[0]['yoy_label']}). Lead with the rotation."
            )
        elif rising:
            frame_hint = (
                f"{rising[0]['name']} is the engine pulling growth forward "
                f"({rising[0]['yoy_label']}). Lead with what that means for the mix."
            )
        elif fading:
            frame_hint = (
                f"{fading[0]['name']} is dragging the mix ({fading[0]['yoy_label']}). "
                f"Lead with the drag and what's compensating."
            )
        elif top["share_pct"] >= 70:
            frame_hint = (
                f"The engine is concentrated — {top['name']} carries "
                f"{top['share_pct']:.0f}% of revenue. Name the concentration."
            )
        else:
            frame_hint = (
                "No segment is breaking out or breaking down. Say the mix is "
                "steady and what that means for predictability."
            )

    # A GROSS stack (segments include sales between the company's own segments): the
    # shares of reported revenue add to more than 100%, which the model must not read as
    # an arithmetic error or "narrate" as more than all of revenue.
    elim_str = _fmt_millions_usd(eliminations, money) if eliminations else None
    if elim_str and amounts_ok:
        gross_line = (
            f"\nNOTE: the segments are reported GROSS of {elim_str} of intersegment sales "
            "that consolidation eliminates, so their shares of revenue add to more than 100%. "
            "Do not sum the shares."
        )
    elif elim_str:
        gross_line = (
            "\nNOTE: the segments are reported GROSS of intersegment sales that consolidation "
            "eliminates, so their shares of revenue add to more than 100%. Do not sum the shares."
        )
    else:
        gross_line = ""
    lag = _engine_year_lag(shell)
    # A closing line that forbids a YoY number must not meet a note asking for growth.
    lag_what = "them" if "cite a YoY number" in closing else "their growth"
    lag_line = (
        f"\nNOTE: these segment figures are for FY{lag[0]}, not FY{lag[1]}, the latest reported "
        f"year. Say FY{lag[0]} when citing {lag_what} and never tie them to FY{lag[1]} results."
        if enriched and lag else ""
    )
    # A confirmed-USD engine keeps its amounts (and needs no currency clause); every other engine
    # gets neither amounts nor a currency clause, and the explicit no-amount rule.
    seg_note = ""
    no_amounts = ""
    if enriched and not amounts_ok:
        no_amounts = "\n" + no_amounts_rule

    return f"""Write a one-line takeaway on the revenue engine.

SEGMENTS{seg_note}: {seg_str}{gross_line}{lag_line}

FRAME: {frame_hint}

{_style_block(persona)}
{_length_brief(1, 25)}

{closing}{no_amounts}
{focus}"""


def _signed_pct(value: float) -> str:
    """A whole-percent change with its sign, taken from the ROUNDED value, so a -0.4% change
    reads "0%", never "-0%" (INTC FY2025, 2026-11-14)."""
    rounded = round(float(value))
    if rounded == 0:
        return "0%"
    return f"{rounded:+d}%"


def _finite_number(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _stored_rate(rf: Dict[str, Any], key: str, span_key: str) -> Optional[Tuple[float, Optional[str]]]:
    """(rate, span) the report PRINTS for `cagr` / `eps_growth`, or None for "no rate".

    A stored span ("FY2025–FY2030E", reports from 2026-11-14) means the rate was MEASURED over
    those years, so 0.0 is a flat outlook and is stated. Without a span (older reports) the
    wire's required float uses 0.0 for "no rate"."""
    value, span = rf.get(key), rf.get(span_key)
    if not _finite_number(value):
        return None
    if isinstance(span, str) and span:
        return float(value), span
    return (float(value), None) if value else None


# A yearly revenue change beyond this (%) is measured from a near-zero base: JOBY went from
# $136,000 to $53M (+39,183%), and the insight called a forecast +160% a sharp slowdown.
_NEAR_ZERO_BASE_PCT = 1000.0


def _near_zero_base(change: Any) -> bool:
    return _finite_number(change) and change > _NEAR_ZERO_BASE_PCT


def _beat_summary_text(rf: Dict[str, Any]) -> Optional[str]:
    """The card's beat summary with the misses counted, when a quarter met its estimate:
    "Beat 4 of 10 · 1 met · 5 missed". Left to subtract, the model called the met quarter a
    miss (ACHR, "missed in 6 of its last 10"). Plain when any row has no readable result."""
    summary = rf.get("beat_summary")
    if not summary:
        return None
    text = str(summary)
    track = rf.get("earnings_track_record")
    results = [
        str(q.get("result") or "").strip().lower() if isinstance(q, dict) else ""
        for q in (track if isinstance(track, list) else [])
    ]
    if "met" not in results or not all(x in ("beat", "met", "miss", "missed") for x in results):
        return text
    missed = sum(1 for x in results if x.startswith("miss"))
    return text if "miss" in text.lower() else f"{text} · {missed} missed"


def _latest_vs_forward_rule(rf: Dict[str, Any]) -> str:
    """Which two years "accelerates or decelerates" is read from, "" when the first forecast
    year has no comparable change. Left to the three recent actuals, the model compared with the
    oldest and largest of them: JPM's +54%, then +15%, then +3%, read as a slowdown into +4%."""
    rows = [row for row in (rf.get("annual_timeline") or []) if isinstance(row, dict)]
    reported = [row for row in rows if not row.get("is_forecast")]
    forecast = [row for row in rows if row.get("is_forecast")]
    if not reported or not forecast:
        return ""
    latest, first = reported[-1], forecast[0]
    changes = (latest.get("revenue_yoy_pct"), first.get("revenue_yoy_pct"))
    if not all(isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c)
               for c in changes) or any(_near_zero_base(c) for c in changes):
        return ""
    return (
        f"Judge that from the latest actual year ({latest.get('period')}: "
        f"{_signed_pct(changes[0])}) against the first forecast year ({first.get('period')}: "
        f"{_signed_pct(changes[1])}), not from older years."
    )


def _revenue_forecast_insight_prompt(
    persona: PersonaConfig, evidence: str, shell: Dict[str, Any]
) -> str:
    """The Future Forecast insight — explains WHY the forward revenue / EPS
    trajectory looks the way it does, grounded in the projection bars the
    user sees on the chart plus management's guidance stance."""
    rf = shell.get("revenue_forecast", {}) or {}
    cagr = rf.get("cagr")
    eps_growth = rf.get("eps_growth")
    guidance = rf.get("management_guidance") or "maintained"
    guidance_quote = rf.get("guidance_quote")
    projections = rf.get("projections") or []
    # "unknown" = nothing measured the stance (no earnings-call transcript on
    # file). The card hides the badge, so the read must not narrate a stance
    # the user cannot see — and must not narrate its absence either.
    guidance_known = guidance in ("raised", "maintained", "lowered")

    # The forecast bars the chart DRAWS — the timeline's forecast columns with their own chips
    # (2026-11-14). The old list came from the legacy 4-bar `projections`: its first year was
    # measured against the reported year's CONSENSUS while the chip uses the reported actual
    # (PLUG "+17%" in the prompt beside "+16%" on the bar), it gave an EPS change the chart
    # leaves blank (GAAP → consensus), and it stopped at 4 of the 5 bars. `projections` is
    # only the fallback for a report without a timeline, and is then not called "as charted".
    timeline_forecast = [
        row for row in (rf.get("annual_timeline") or [])
        if isinstance(row, dict) and row.get("is_forecast")
    ]

    def _projection_text(p: Dict[str, Any]) -> str:
        rev_yoy, eps_yoy = p.get("revenue_yoy_pct"), p.get("eps_yoy_pct")
        return (
            f"{p.get('period')}: rev {p.get('revenue_label')}"
            + (f" ({_signed_pct(rev_yoy)} YoY)" if _finite_number(rev_yoy) else "")
            + f", EPS {p.get('eps_label')}"
            + (f" ({_signed_pct(eps_yoy)} YoY)" if _finite_number(eps_yoy) else "")
        )

    if timeline_forecast:
        proj_label = "FORWARD PROJECTIONS (as charted)"
        proj_str = "; ".join(_projection_text(p) for p in timeline_forecast[:5])
    elif projections:
        proj_label = "FORWARD PROJECTIONS"
        proj_str = "; ".join(_projection_text(p) for p in projections[:4])
    else:
        proj_label = "FORWARD PROJECTIONS"
        proj_str = "no analyst projections available"

    # The wire's `cagr` and `eps_growth` are required floats, so 0.0 is how "no rate" arrives
    # (one forward year, or a sign change): it must never read as a measured flat outlook.
    # `chat_context_resolver._stored_growth` reads them the same way. Each carries the fiscal
    # years it spans (`cagr_span`), so the model can never present it as a different horizon.
    def _rate_text(key: str, span_key: str) -> str:
        stored = _stored_rate(rf, key, span_key)
        if stored is None:
            return "n/a"
        rate, span = stored
        # One decimal, as the PDF strip and report chat print it (20.5, never "+20%" here).
        per_year = f"{rate:+.1f}% a year"
        return f"{per_year} over {span}" if span else per_year

    cagr_str = _rate_text("cagr", "cagr_span")
    eps_str = _rate_text("eps_growth", "eps_growth_span")

    # EPS beat/miss history (the EPS Track Record) → lets the read weigh the
    # forecast's CREDIBILITY, not just its shape: steady beats back an
    # accelerating curve, chronic misses undercut it.
    track = rf.get("earnings_track_record") or []
    # The MEDIAN, not the mean: a quarter against a near-zero consensus (0.01 → 0.12 is a
    # true +1100%) dragged a steady ~+3% record to "avg EPS surprise +112.7%".
    surprises = [
        float(q["surprise_percent"]) for q in track
        if isinstance(q, dict)
        and isinstance(q.get("surprise_percent"), (int, float))
        and not isinstance(q.get("surprise_percent"), bool)
        and math.isfinite(q["surprise_percent"])
    ]
    if surprises:
        median_surprise = statistics.median(surprises)
        track_str = (
            f"{_beat_summary_text(rf) or 'mixed'}, "
            f"median EPS surprise {median_surprise:+.1f}% over the last {len(surprises)} quarters"
        )
        if " met" in track_str:
            track_str += " (a quarter that met its estimate is neither a beat nor a miss)"
    else:
        track_str = "no reported beat/miss history"

    # Recent ACTUAL revenue YoY (the timeline's historical years) so the read can
    # frame the forecast as a step-up or a fade vs the real, recent trend.
    actuals = [t for t in (rf.get("annual_timeline") or [])
               if isinstance(t, dict) and not t.get("is_forecast")]
    hist_yoys = [t.get("revenue_yoy_pct") for t in actuals if t.get("revenue_yoy_pct") is not None]
    latest_from_zero = bool(actuals) and _near_zero_base(actuals[-1].get("revenue_yoy_pct"))
    hist_str = (
        "recent actual revenue YoY " + ", ".join(
            _signed_pct(y) for y in hist_yoys[-3:] if _finite_number(y)
        )
        if any(_finite_number(y) for y in hist_yoys) else "recent actual history unavailable"
    )
    # A year left out leaves a gap the reader of the line cannot see: JOBY's read "-87%" (2024)
    # as the recent trend when 2025, left out, had risen from $136,000 to $53M (2026-12-20).
    recent = [(t.get("period") or "an earlier year", t.get("revenue_yoy_pct")) for t in actuals
              if _finite_number(t.get("revenue_yoy_pct"))][-3:]
    if latest_from_zero:
        hist_str = "not comparable (revenue grew from a near-zero base)"
    elif any(_near_zero_base(y) for _, y in recent):
        hist_str = "recent actual revenue YoY " + ", ".join(
            f"{period}: "
            + ("not comparable (from a near-zero base)" if _near_zero_base(y) else _signed_pct(y))
            for period, y in recent
        )
    hist_line = f"HISTORICAL TREND (for contrast): {hist_str}\n"
    anchor_line = (
        "Anchor on ONE concrete projected number; you may sharpen it against the track record "
        "or the historical trend. Do NOT just list the projections back."
    )
    # PLUG (2026-11-14): "forecast to grow at 22% annually, a notable acceleration from the
    # recent 13% year over year growth" — a multi-year average set against one year.
    cagr_rule = (
        "- A CAGR is a yearly average over the years it names: never call it an acceleration "
        "or a slowdown against a single year's YoY, and never cite it for other years. Compare "
        "one year's change with another year's change. The revenue and EPS CAGRs can cover "
        "different years: never set one against the other (no margin or leverage reading "
        "from them)."
    )
    curve_line = (
        "- Whether the forward curve accelerates or decelerates — and how that reads against "
        "the recent ACTUAL trend (a sharp step-up vs history is a bolder claim than more of "
        "the same)."
    )
    latest_vs_forward = _latest_vs_forward_rule(rf)
    if latest_vs_forward:
        curve_line = f"{curve_line} {latest_vs_forward}"
    if latest_from_zero:
        curve_line = (
            "- Whether the forward curve accelerates or decelerates, reading the forecast years "
            "against each other only. The latest reported year's growth is measured from a "
            "near-zero revenue base, so never quote that percentage or call the forecast a "
            "slowdown against it."
        )
        anchor_line = (
            "Anchor on ONE concrete projected number; you may sharpen it against the track "
            "record. Do NOT just list the projections back."
        )
    gross_of_interest = _revenue_gross_of_interest(shell)
    if gross_of_interest or _revenue_basis_unclear(shell):
        # Reported years and forecast years are two different measures here, so the history
        # is not "for contrast": the -26%, and the +54% of 2023, are the gap between them.
        hist_line = ""
        anchor_line = (
            "Anchor on ONE concrete projected number; you may sharpen it against the track "
            "record. The yearly Revenue and Revenue Growth lines in EVIDENCE are reported "
            "figures: never set them beside a forecast. Do NOT just list the projections back."
        )
        basis_reason = (
            "Reported revenue includes interest paid out and analyst estimates usually leave "
            "it out"
            if gross_of_interest else
            "Analyst estimates may be on a different revenue basis from reported revenue"
        )
        curve_line = (
            "- Whether the forward curve accelerates or decelerates, reading the forecast "
            f"years against each other only. {basis_reason}, so never compare a forecast year "
            "with a reported year."
        )

    quote_line = (
        f'\nMANAGEMENT GUIDANCE QUOTE: "{guidance_quote}"'
        if guidance_quote and guidance_known else ""
    )
    # Since 2026-11-14 ("Switch to adjusted") the chart's REPORTED years can plot adjusted EPS,
    # the consensus's basis, while EVIDENCE's EPS lines are GAAP. Unsaid, the read could set a
    # GAAP figure beside the adjusted forecast: the mixed "+40%" the chart now avoids. Only
    # where a reported year's two figures differ (`eps_gaap_label`): a GAAP-only reporter's
    # sums ARE its GAAP figures, and "non-GAAP" would be false for it.
    if any(
        isinstance(row, dict) and not row.get("is_forecast") and row.get("eps_basis") == "adjusted"
        and row.get("eps_gaap_label") not in (None, "", "N/A")
        for row in (rf.get("annual_timeline") or [])
    ):
        quote_line += (
            "\nEPS BASIS: the chart's EPS, reported years included, is ADJUSTED (non-GAAP), the "
            "basis analysts forecast. Never set it beside a GAAP EPS figure from EVIDENCE."
        )
    stance_line = (
        f"MANAGEMENT GUIDANCE STANCE: {guidance} (raised / maintained / lowered)"
        if guidance_known else
        "MANAGEMENT GUIDANCE STANCE: not available — no earnings-call transcript on "
        "file. Do not mention guidance at all (not raised, maintained, lowered, "
        "nor that it is unavailable)."
    )
    trust_line = (
        f"- How much to TRUST the curve: read the guidance stance ({guidance}) together with the EPS beat/miss track record — a raise backed by steady beats is credible; an ambitious forecast from a chronic misser is suspect."
        if guidance_known else
        "- How much to TRUST the curve: read the EPS beat/miss track record — steady beats back an accelerating curve; an ambitious forecast from a chronic misser is suspect."
    )
    # Cross-section coherence: the forward trajectory's WHY is sharpest when it
    # can name the actual revenue driver — so hand it the Revenue Engine's
    # per-segment YoY mix. Surgical: only this one related module.
    related = _related_context_block(
        "the forward revenue/EPS trajectory",
        cross_section_context(shell, ["revenue_engine"]),
    )

    return f"""Write the Future Forecast insight — explain WHY the forward revenue and earnings trajectory looks the way it does.

PROJECTED REVENUE CAGR: {cagr_str}    PROJECTED EPS CAGR: {eps_str}
{stance_line}
EPS BEAT/MISS TRACK RECORD: {track_str}
{hist_line}{proj_label}: {proj_str}{quote_line}
{related}
EVIDENCE:
{evidence}

{_style_block(persona)}
{_lens_directive(persona, want_metrics=True, excluded=bool(_excluded_rows_of(shell)))}
LENGTH: Write 3-4 sentences, total under 70 words. Density over length — every clause must earn its place; do not pad to hit the count.

Focus on the WHY and on whether to BELIEVE it, not just the numbers:
- What is driving the projected growth (or the slowdown) — name the actual driver, and when the RELATED CONTEXT shows a segment leading or dragging the mix, say what it did (e.g. "cloud grew 33% last year"). That is a past result: there is no segment estimate, so never say a segment is expected to lead, contribute to or carry the forecast. Think demand, mix shift, margin leverage, pricing, a maturing base, or headwinds.
{curve_line}
{cagr_rule}
{trust_line}
{anchor_line}"""


def _hidden_market_signals_insight_prompt(
    persona: PersonaConfig, evidence: str, shell: Dict[str, Any]
) -> str:
    """2-4 sentence synthesis of the Hidden Market Signals module — what the
    congressional trades and short selling TOGETHER imply for the stock, with a
    severity read on the short-selling level. Grounded only in the numbers the
    user sees on the card (via the hidden-signals digest).

    With ONE signal on the card the prompt asks about that one only: told to cover both, the
    model wrote about the missing one ("zero congressional trading data provided", RKLB)."""
    signals = _related_context_block(
        "the hidden positioning signals",
        cross_section_context(shell, ["hidden_signals"]),
    )
    hms = shell.get("hidden_market_signals")
    has_congress = _congress_digest(hms) is not None
    has_short = _short_selling_digest(hms) is not None
    short_rule = (
        "* SHORT SELLING: state the % of float and what that LEVEL means (the bracketed tag above "
        "is authoritative). Under 10% is low, little bearish conviction. 10 to 20% is elevated, a "
        "real bearish camp forming. 20 to 30% is high, a serious short squeeze watch. 30% or more "
        'is extreme. If "squeeze fuel" is flagged (days to cover at least 5), note shorts cannot '
        "exit quickly. When a vs 3mo change is given, ALWAYS read it: it is the change in the "
        "number of SHARES SOLD SHORT, never the share price and never trading volume. A rising "
        "value means bearish bets are BUILDING, a falling value means shorts are COVERING "
        "(pressure easing, often bullish). When none is given, say nothing about the trend."
    )
    congress_rule = (
        "* CONGRESS: how many members bought and sold, the dollars behind it, and the net "
        "direction EXACTLY as given above. It already weighs both the head count and the "
        "dollars: never recompute it from either one."
    )
    incomplete_rule = (
        " The figures may be incomplete, so say \"at least\" beside a count."
        if isinstance(hms, dict) and hms.get("congress_unavailable") is True else ""
    )
    short_effect = (
        "high or rising short selling is a sentiment headwind and downward pressure (but elevated "
        "squeeze risk if good news lands), and shorts covering is a tailwind"
    )
    if not has_congress and not has_short:
        # Nothing to read (a lost feed, or no figure): never "positioning looks unremarkable".
        return f"""Write exactly 1 sentence for the Hidden Market Signals card: it has no congressional trading or short selling figure to read for this stock right now.
{_style_block(persona)}
LENGTH: 1 sentence, total under 25 words.

RULES:
* Never say positioning is quiet, unremarkable, bullish or bearish, and never invent a number or a reason why the figures are missing."""
    if has_congress != has_short:
        topic = "short selling implies" if has_short else "congressional trading implies"
        only = "short selling" if has_short else "congressional trading"
        effect = (
            f"For example, {short_effect}." if has_short else
            "Congressional trades are disclosed weeks late and are a weak signal on their own."
        )
        task = f"in 1 to 2 sentences, what {topic} for the stock, and the likely effect on the shares."
        length = (
            "LENGTH: 1 to 2 sentences. If the signal is quiet, 1 sentence saying positioning "
            "looks unremarkable."
        )
        cover = (
            f"{short_rule if has_short else congress_rule + incomplete_rule}\n"
            f"* EFFECT: say what it means for the shares. {effect}\n"
            f"* Write only about {only}. Do not mention any other signal or say that one is "
            "missing."
        )
        cite = '"11% of float", "shares sold short up 8% vs 3mo"' if has_short else '"4 sellers"'
    else:
        task = (
            "in 2 to 4 sentences, what congressional trading and short selling TOGETHER imply for "
            "the stock, and the likely effect on the shares."
        )
        length = (
            "LENGTH: 2 to 4 sentences. Lean to 2 if only one signal is notable, 3 to 4 only if "
            "both carry weight. If both are quiet, 1 to 2 sentences saying positioning looks "
            "unremarkable."
        )
        cover = (
            f"Cover BOTH signals and connect them to the stock:\n{short_rule}\n"
            f"{congress_rule}{incomplete_rule}\n"
            f"* EFFECT: say what it means for the shares. For example, {short_effect}, and "
            "politicians buying while shorts build is a tension worth flagging.\n"
            "* If the two signals conflict, name that tension, because the contrast IS the signal."
        )
        cite = '"11% of float", "shares sold short up 8% vs 3mo", "4 sellers"'
    return f"""Write the Hidden Market Signals insight: {task}
{signals}
{_style_block(persona)}
{length}

{cover}

RULES:
* Ground EVERY claim in the numbers above and cite the key ones (e.g. {cite}). NEVER invent a number.
* The stock's own price move is not on this card: never state or imply one. Insider trades are not on it either: do not bring them in.
* No hype. If a level is low, say so plainly and do not manufacture drama."""


def _share_count_change_known(ca: Dict[str, Any]) -> bool:
    """Whether the capital-allocation block's `share_count_change` is a MEASUREMENT.

    False when the block says so (`share_count_change_known`), and — for a block written
    without the key — when fewer than two of its points report a share count (the SoC
    summary's own rule). Then `share_count_change` is a 0.0 placeholder (non-Optional on
    shipped iOS), and stating it as "roughly flat" / "+0.0%" fabricates a fact."""
    flag = ca.get("share_count_change_known")
    if isinstance(flag, bool):
        return flag
    if ca.get("share_count_change") is None:
        return False
    dps = ca.get("data_points")
    if isinstance(dps, list) and dps:
        reported = 0
        for dp in dps:
            n = dp.get("shares_outstanding") if isinstance(dp, dict) else None
            if isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0:
                reported += 1
        return reported >= 2
    return True


def _stake_pct(row: Dict[str, Any], key: str) -> float:
    """A Key Management row's percent, 0.0 when it has none."""
    value = _num_or_none_np(row.get(key)) if isinstance(row, dict) else None
    return value if value is not None and value > 0 else 0.0


_LARGE_OUTSIDE_FLOAT_PCT = 20.0
_LARGE_HOLDER_PCT = 5.0
# A holder's title that names no office: "director, 10 percent owner:", "10% Owner through …",
# "director, shares held through …", "5%+ Owner, votes shared with others", "Shareholder".
_NO_OFFICE_TITLE_RE = re.compile(
    r"(?=.)(?:(?:director|10 percent owner|other)\b[\s,:]*)*"
    r"(?:(?:(?:10%|5%\+) owner|shareholder(?! )|shares held through)\b.*|votes shared with others)?", re.I
)


def _known_owner_lines(shell: Dict[str, Any]) -> List[str]:
    """What is known about owners the people-only card cannot show (`ownership_base`, written by
    the collector's `_ownership_base`); [] when nothing is. A figure that is missing, garbage or
    small is left out, never guessed."""
    inputs = shell.get("_scoring_inputs")
    base = inputs.get("ownership_base") if isinstance(inputs, dict) else None
    if not isinstance(base, dict):
        return []

    def percent(value: Any) -> float:
        known = isinstance(value, (int, float)) and not isinstance(value, bool)
        return float(value) if known and math.isfinite(value) and value <= 100 else 0.0

    lines: List[str] = []
    outside = percent(base.get("outside_float_pct"))
    if outside >= _LARGE_OUTSIDE_FLOAT_PCT:
        lines.append(
            f"About {outside:.0f}% of the shares are held outside the public float (insiders and "
            "strategic holders such as a parent company): say that a large block is not freely "
            "traded."
        )
    row = base.get("largest_13f")
    name, held = row if isinstance(row, (list, tuple)) and len(row) == 2 else ("", None)
    held = round(percent(held), 1)
    if isinstance(name, str) and name.strip() and held >= _LARGE_HOLDER_PCT:
        lines.append(
            f"The largest holder in 13F filings is {name.strip()} with {held}%. If it is a fund "
            "manager, the shares belong to its clients."
        )
    if lines:
        lines.append("The percentages here can count the same shares: never add them up.")
    return lines


def _recent_buybacks(data_points: Any) -> Optional[float]:
    """Dollars (millions) spent on buybacks over the newest four quarters, None when that is not
    known (fewer than four quarters, or one without a cash-flow filing). A report that covers six
    months (`covers_six_months`, a half-year filer) counts as two of them.

    The share-count change covers about two years. Read alone it called ENPH "returning capital:
    real buybacks are shrinking the share base" when it had bought back nothing for a year and
    its share count was rising again (2026-12-20)."""
    points = [p for p in data_points if isinstance(p, dict)] if isinstance(data_points, list) else []
    newest: List[Dict[str, Any]] = []
    quarters = 0
    for p in reversed(points):
        if quarters >= 4:
            break
        newest.append(p)
        quarters += 2 if p.get("covers_six_months") is True else 1
    if quarters < 4 or any(p.get("cash_flow_reported") is False for p in newest):
        return None
    amounts = [_num_or_none_np(p.get("buyback_amount")) for p in newest]
    return None if any(a is None for a in amounts) else sum(max(a, 0.0) for a in amounts)


def _key_management_insight_prompt(
    persona: PersonaConfig, evidence: str, shell: Dict[str, Any]
) -> str:
    """2 to 3 sentence section insight for "Insider & Management" that
    synthesizes THREE topics into one read on alignment + capital stewardship:
    1. Ownership / management: the dominant 10%+ holder's stake (structural
       alignment).
    2. Insider activity: recent buy/sell flow, applying the BUY/SELL signal
       asymmetry (open-market buys carry more signal than sales).
    3. Capital allocation: dividends plus whether the company is returning
       capital or NET-diluting (share issuance outpacing buybacks).
    """
    km = shell.get("key_management", {}) or {}
    # `top_holders` is the curated 10%+ list from `_build_key_management`
    # (sorted by % desc). When non-empty, the recent 90-day flow has to
    # be judged *against* that base — a $2.6M director sale is rounding
    # error on a $215B founder stake, but it still happened and should
    # be named, not dismissed.
    top_holders = km.get("top_holders") or []
    # The largest stake on the card, wherever it sits: a holder with no 13G stays under
    # `officers`, and an old 13G must not read as dominant beside Buffett's 13.2%.
    stakes = [(_stake_pct(h, "percent_ownership"), h) for h in top_holders] + [
        (_stake_pct(o, "percent_owned"), o) for o in km.get("officers") or []
    ]
    major_pct, major = max(stakes, key=lambda pair: pair[0], default=(0.0, None))
    # 5% on the figure the card PRINTS (one decimal): a 0.5% filer was introduced as the
    # "DOMINANT HOLDER" because the list was not empty (SNDK, 2026-12-18).
    unknown = next(
        (h for h in top_holders
         if isinstance(h, dict) and h.get("name") and not _stake_pct(h, "percent_ownership")),
        None,
    )
    # No value either: a filing at an ADR that does not show what it counts. 30M shares can be 3% or
    # 30%, so the 6% below them on the card may not be the largest stake.
    unsized = (
        unknown is not None and unknown is top_holders[0] and unknown.get("ownership_value") == "—")
    if unsized:
        major_pct, major = 0.0, None

    def worth(holder: Dict[str, Any]) -> Any:
        """Their value, or the number of shares where nobody knows it: never a dash."""
        value = holder.get("ownership_value")
        return f"{holder['ownership']} shares" if value == "—" and holder.get("ownership") else value

    if major and round(major_pct, 1) >= 5.0:
        anchor_line = (
            f"DOMINANT HOLDER: {major.get('name')} holds {round(major_pct, 1)}% "
            f"({worth(major)}). Judge recent activity "
            f"against this base — but name the activity, don't dismiss it."
        )
    elif unknown:
        anchor_line = (
            f"DOMINANT HOLDER: not established. {unknown.get('name')} holds "
            f"({worth(unknown)}), but the share of the company is not certain: "
            "give no percent and never call the stake dominant or small."
            + (" Nor call anybody else the largest or dominant holder." if unsized else "")
        )
    elif any(
        isinstance(o, dict) and o.get("percent_owned") is None
        and any(c in "123456789" for c in str(o.get("ownership") or ""))
        for o in km.get("officers") or []
    ):
        # Shares, but no percent of any: nobody knows of how many. An ADR whose filings do not tell
        # what one US share stands for (`read_ads_ratio`), so a founder's 8% read "none holds 5%+".
        anchor_line = (
            "DOMINANT HOLDER: not established. What share of the company the PEOPLE listed hold is "
            "not known: give no percent, never call a stake dominant, large or small, and never say "
            "there is no dominant, major or 5%+ holder. Judge the insiders by aggregate buy/sell flow."
        )
    else:
        # The card lists people only. Told just "none holds 5%+", the model wrote "no dominant
        # block" about companies a parent controls (2026-12-28).
        anchor_line = (
            "DOMINANT HOLDER: among the PEOPLE listed, none holds 5%+. Judge the insiders by "
            "aggregate buy/sell flow. Companies, funds and governments are not on this list: "
            "never say there is no dominant, major or 5%+ holder, and never call the ownership "
            "dispersed."
        )
    named = major if major and round(major_pct, 1) >= _LARGE_HOLDER_PCT else unknown
    title = str((named or {}).get("title") or "").strip()
    if any(h is named for h in top_holders) and _NO_OFFICE_TITLE_RE.fullmatch(title):
        anchor_line += (
            f"\nListed as \"{title}\". The stake is reported on Schedule 13D/13G and can include "
            "shares held through a fund, trust or company: never call it personal money, "
            "committed capital or conviction."
        )
    anchor_line = "\n".join([anchor_line, *_known_owner_lines(shell)])

    insider = shell.get("insider_data") or {}
    sentiment = insider.get("sentiment", "neutral")
    transactions = insider.get("transactions") or []
    buys = next(
        (t for t in transactions if (t.get("type") or "").lower() == "buys"),
        {},
    )
    sells = next(
        (t for t in transactions if (t.get("type") or "").lower() == "sells"),
        {},
    )
    has_buy = (buys.get("count") or 0) > 0
    has_sell = (sells.get("count") or 0) > 0

    if insider.get("unavailable"):
        # The insider fetch FAILED for this report: the zero counts are a placeholder.
        flow_state = (
            "UNAVAILABLE — the insider trading data could not be loaded for this report. "
            "Do NOT describe insider buying, selling, or the absence of either; cover "
            "ownership and capital allocation only"
        )
    elif has_buy and has_sell:
        flow_state = (
            "BOTH buys and sells in window — lead with the buy (higher signal). "
            f"{INSIDER_MOTIVE_NOTE}"
        )
    elif has_buy:
        flow_state = f"BUYS only — lead with them (higher signal). {INSIDER_MOTIVE_NOTE}"
    elif has_sell:
        flow_state = (
            "SELLS only — say that insiders sold and that none bought on the open market. "
            f"{INSIDER_MOTIVE_NOTE}"
        )
    else:
        flow_state = "NO transactions — focus on structural alignment, not flow"

    # Topic 3: capital allocation (now part of this section). INTERPRET the
    # stewardship signal, don't restate the card's figures. Net share-count
    # change is the tell — a company can buy back stock yet still dilute when
    # share issuance outpaces it. "Share", not "stock-comp": the cause is not known here
    # (INTC's 2025 dilution was equity SOLD to the US government, SoftBank and Nvidia).
    ca = insider.get("capital_allocation") or {}
    if not ca:
        capital_line = "Data unavailable; cover only ownership and insider flow."
    else:
        scc = ca.get("share_count_change")
        div_yield = ca.get("dividend_yield") or 0
        dps = ca.get("data_points") or []
        newest = dps[-1] if isinstance(dps, list) and dps and isinstance(dps[-1], dict) else {}
        newest_bb = _num_or_none_np(newest.get("buyback_amount")) or 0
        year_bb = _recent_buybacks(dps)
        # Eight half-year reports are four years, not two.
        window_start = (
            "a few years ago" if isinstance(dps, list) and any(
                isinstance(p, dict) and p.get("covers_six_months") is True for p in dps)
            else "about two years ago"
        )
        if ca.get("yields_known") is False:
            # The 0.0 on the block is a placeholder (amounts and market cap in two
            # currencies): "pays no dividend" would be false of TSM.
            div_desc = "reports a dividend yield that could not be measured (say nothing about it)"
        else:
            div_desc = (
                f"pays a dividend (about {div_yield}% yield)"
                if div_yield > 0 else "pays no dividend"
            )
        if not _share_count_change_known(ca):
            # Unmeasured (fewer than two reported share counts): the 0.0 on the block is a
            # placeholder. Say so instead of narrating a "roughly flat" share count.
            steward = None
        elif scc is not None and scc > 2.0:
            steward = (
                "is NET-DILUTING: the share count is rising"
                + (
                    " even though it buys back some stock, so new share "
                    "issuance is outpacing repurchases"
                    if newest_bb > 0 or (year_bb or 0) > 0
                    else " and it has bought back no stock in the last four quarters"
                    if year_bb == 0 else ""
                )
                + ", eroding per-share ownership"
            )
        elif scc is not None and scc < -2.0 and year_bb == 0:
            steward = (
                f"has fewer shares than {window_start}, but it has bought back NO stock in "
                "the last four quarters: never say it is buying back stock or returning capital now"
            )
        elif scc is not None and scc < -2.0:
            steward = (
                "is RETURNING capital: real buybacks are shrinking the share "
                "base and concentrating per-share ownership"
            )
        else:
            steward = (
                "keeps the share count roughly flat, neither meaningfully "
                "diluting nor shrinking it"
            )
        if steward is None:
            capital_line = (
                f"The company {div_desc}. Its share-count change is NOT REPORTED for this "
                "window: do not say whether it is diluting, shrinking or holding its share "
                "count steady."
            )
        else:
            capital_line = f"The company {div_desc} and {steward}."

    return f"""Write a 2 to 3 sentence insight for the "Insider & Management" section. Synthesize the THREE topics below into ONE read on how aligned management is with shareholders and how well they steward capital. Weave them; do NOT list them separately.

TOPIC 1 (OWNERSHIP / MANAGEMENT):
{anchor_line}

TOPIC 2 (INSIDER ACTIVITY, recent flow):
Sentiment: {sentiment}. {flow_state}

TOPIC 3 (CAPITAL ALLOCATION):
{capital_line}

EVIDENCE:
{evidence}

{_style_block(persona)}
LENGTH: 2 to 3 sentences, under 60 words.

SIGNAL ASYMMETRY (most important rule):
- BUYS carry the HIGHER signal. Weigh a small buy beside a dominant holder as meaningful, not decisive.
- SELLS carry LOW to medium signal: people sell for many reasons, and the data does not say which. Name selling, never treat it as proof of a bearish view.
- Say what insiders did, never why: no reason, no plan, no state of mind, and never call a trade usual or expected.
- A dominant holder's large stake structurally aligns interests but does NOT erase selling or dilution.

HOW TO WEAVE (synthesis, not a list):
- Open on ownership alignment plus the insider buy/sell signal.
- Then capital-allocation stewardship: are they returning capital or net-diluting shareholders? Dilution despite buybacks (stock-comp heavy) is the key tell; say it plainly.
- Close on the combined implication: aligned and shareholder-friendly, aligned but diluting, misaligned, or too mixed to act on.

RULES:
- INTERPRET; do NOT restate exact buy/sell counts, share totals, dollar values, the dividend yield, or the dilution percentage already shown in the cards.
- If capital-allocation data is unavailable, cover only ownership and insider flow.

FORBIDDEN PHRASES (dismissive or restating the visible cards):
- "suggesting management isn't increasing their stake"
- "indicates a lack of skin in the game"
- "minor insider selling"
- "only a $X million sale"
- "no buys and N sells"
"""


def _insider_key_insight_prompt(
    persona: PersonaConfig, evidence: str, shell: Dict[str, Any]
) -> str:
    insider = shell.get("insider_data", {}) or {}
    sentiment = insider.get("sentiment", "neutral")
    txns = insider.get("transactions", [])
    # How to read an estimated or unknown value, and that no reason is known: each only when
    # the table calls for it.
    notes = "".join(f"\n{note}" for note in insider_prompt_notes(txns))
    # The example is true of THIS table: a fixed one ("CFO selling into the rip") offered a
    # person the data never names.
    example = _insider_flow_text(insider, headline=True)
    lead = f'Lead with the action, e.g., "{example}".' if example else "Lead with the action."
    return f"""Write the catchy headline takeaway shown next to the insider score.

SENTIMENT: {sentiment}
TRANSACTIONS: {txns}{notes}

{_style_block(persona)}
LENGTH: One short fragment under 15 words. NO period.

{lead} Name no person and no job title: the table names none."""


# ── What insiders did, never why (2026-12-28) ─────────────────────────
#
# Nothing we read holds a reason for a trade, so every reason in these texts was invented:
# Teradyne's 35 sales were "routine estate planning", Nike's purchases were made "to back their
# conviction". The prompts forbid it; the two guards below take out what still comes through.

_PEOPLE = (
    r"(?:insiders|executives|directors|officers|c[ef]o"
    r"|(?:an?|one)\s+(?:insider|executive|director|officer))\s+"
)
_TRADERS = r"\b(?:they\s+|" + _PEOPLE + r")"
# "added another 25,000 shares", "topped up their holdings"; never "added new stock awards".
_OF_THE_STOCK = (
    r"(?=\s+(?:[\w$.,%'’-]+\s+){0,5}?(?:shares|stock|holdings?|stakes?|positions?|load)\b"
    r"(?!\s+(?:buy|repurchas|comp|award|option|grant|plan|issu)))"
)
# An insider's purchase or sale, never a buyback or the company's own sales. The last lines hold
# phrases that only ever describe such a trade.
_INSIDER_TRADE_RE = re.compile(
    r"\b(?:sell(?:s|ing|ers?)?(?!\s+prices?\b)|sold|bought(?!\s+back)|purchas(?:e|es|ed|ing)"
    r"|(?<!net )(?<!product )(?<!store )(?<!unit )(?<!asset )sales?(?!\s+(?:growth|volumes?))"
    r"|buy(?:s|ing|ers?)?(?![- ]?backs?\b)|cash(?:es|ed|ing)\s+(?:in|out)|(?:unload|offload|dump)\w*"
    r"|(?:trim|shed|cut|reduc)\w*\s+(?:[\w']+\s+){0,3}(?:stakes?|holdings?|positions?)"
    r"|insider\s+(?:activity|flows?|trad(?:es?|ing)|transactions?|moves?)"
    r"|estate[- ]plan\w*|10b5|trading\s+plans?|profit[- ]taking|(?<!asset )dispositions?"
    r"|(?:money|chips)\s+off\s+the\s+table|vot(?:es?|ed|ing)\s+with\s+their\s+(?:feet|wallets?|money)"
    r"|(?:own|their)\s+money\s+(?:behind|where|on|in(?:to)?)|(?:the|these|those|their)\s+(?:trades|transactions)"
    r"|disposals(?!\s+of\s+(?:its|the|two|three|non)\b)|(?:dispos(?:ed|ing)\s+of|part(?:ed|ing)\s+with)" + _OF_THE_STOCK +
    r"|accumulating|(?:shares|stock)\s+(?:acquired|added)|appetite\s+for\s+(?:the\s+)?(?:shares|stock))\b"
    r"|\b" + _PEOPLE + r"(?:[\w']+\s+){0,3}?(?:trimm(?:ed|ing)|exit(?:ed|ing)|lock(?:s|ed|ing)?\s+in"
    r"|(?:harvest|reali[sz]|moneti[sz]|rebalanc)\w*|capitali[sz]\w*\s+on|cash\s+(?:in|out)"
    r"|t(?:ook|ak\w+)\s+(?:\w+\s+)?(?:profits?|gains?|advantage)"
    r"|believ\w+|doubt\w*|los(?:t|ing)\s+(?:faith|confidence)"
    r"|(?:held|holding)\s+on(?!\s+average)|(?:reduc|lower|cut)\w*\s+(?:their\s+)?(?:exposure|concentration))\b"
    r"|\b(?:insiders?|executives?|directors?|officers?|c[ef]o|managers?|management|leader(?:s|ship)|founders?"
    r"|chair(?:man|woman)|board\s+members)(?:['’]s)?\s+(?:[\w'’-]+\s+){0,3}?"
    r"(?:add(?:ed|ing)|acquir\w+(?!\s+(?:an?|its|two|three)\s+(?!(?:\w+\s+)?stake))|pick(?:ed|ing)\s+up|load(?:ed|ing)\s+up|topp(?:ed|ing)\s+up|doubl(?:ed|ing)\s+down"
    r"|shed(?:ding)?|lighten\w*|head(?:ed|ing)\s+for\s+the\s+exit|turn(?:ed|ing)\s+over|sp(?:ent|end\w*))\b" + _OF_THE_STOCK,
    re.IGNORECASE,
)
_THEY_TRADED = (
    _TRADERS + r"(?:[\w']+\s+){0,2}?(?:sold|sell(?:s|ing)?|bought|buy(?:s|ing)?|trimmed|reduced|exited)\b"
    r"(?!\s+(?:an?|the|its)\s+(?:[\w-]+\s+){0,2}(?:unit|division|business|segment|subsidiary|assets?)\b)"
)
_MOOD = (
    r"(?:bullish|bearish|worried|nervous|uneasy|cautious|wary|upbeat|skeptical|hopeful|comfortable|"
    r"(?:un)?willing|all\s+in|aligned\s+with\s+an?"
    r"(?!\s+(?:[\w.%-]+\s+){0,3}(?:stake|ownership|holding|position|interest)))\b"
)
_TRADE = (
    r"sold|sell(?:s|ing)?|bought|buy(?:s|ing)?|purchases?|trim(?:s|med|ming)?|dispositions?|transactions?"
    r"|trades"
)
_SHOWS = (
    r"\b(?:sign|signal|show|reflect|suggest|underline|underscore|hint|point|speak)(?:s|l?ing)?\s+"
    r"(?:(?:at|of|to|that|an?|the|their|some|clear|real|any|no|little|hardly)\s+){0,4}?"
)
# One more word of the same clause.
_IN_CLAUSE = (
    r"(?:\s+(?!(?:while|as|and|but|so|yet|though|although|when|after|before|even|which)\b)"
    r"[\w'’$.%-]+(?:,\d[\w.%]*)*)"
)
# "Insider sales signal trouble", "insider selling signals trouble"; never the noun: "the insider selling
# signal faded in May", "track insider buying signals, Q3 guidance and the next Fed decision".
_TRADES_SIGNAL = (
    r"(?:(?:(?<=sales )|(?<=purchases ))signal|(?:(?<=selling )|(?<=buying ))signals)\b"
    r"(?!\W*$|\s*[,.;:)]|\s+(?:is|are|was|were|has|have|had|looks?|appears?|seems?|remains?|stays?|in|after|before|at|from|by|and"
    r"|or|on|over|during|around|when|if)\b)"
)
# A reason for a trade, or a state of mind. Never a tax rate, real estate, diversified revenue or
# investor confidence.
_TRADE_REASON_RE = re.compile("|".join((
    # a plan
    r"(?<!real )\bestate[- ]plan\w*|\bestate\s+(?:reasons?|purposes?|needs?)\b",
    r"\b(?:10b5|(?:trading|selling)\s+(?:plan|program|schedule|arrangement)s?\b"
    r"|pre[- ]?(?:arranged|planned|scheduled|set|determined|approved)\b"
    r"|pre[- ]?existing\s+(?:\w+\s+)?(?:plan|program|schedule|arrangement)s?\b)",
    r"\b(?:scheduled|planned|programmed)\s+(?:(?:insider|share|stock|executive)\s+)?"
    r"(?:sales?|selling|trad(?:es?|ing)|purchases?|buying|transactions?|dispositions?)\b"
    r"(?!\s+of\s+(?:its|the|a)\b)",
    # "sold on a regular schedule", "the sales follow a set program", never a repurchase program
    r"\b(?:(?:insider|the|these|their|all)\s+(?:\w+\s+)?sales?|" + _TRADE + r")\b" + _IN_CLAUSE + r"{0,3}?\s+"
    r"(?:on|under|per|via|(?:through|follow(?:s|ed|ing)?|(?:consistent|line)\s+with)\s+(?:an?|their)|consistent\s+with)\s+"
    r"(?:(?!(?:its|no|any|buyback|repurchase|dividend|capital|cost|restructuring|turnaround|growth"
    r"|at-the-market|atm|equity|offering)\b)"
    r"[\w-]+\s+){0,3}?"
    r"(?:plan|program|schedule|timetable|arrangement)s?\b",
    r"\b(?:sales?|" + _TRADE + r")\b" + _IN_CLAUSE + r"{0,3}?\s+(?:as\s+)?part\s+of\s+"
    r"(?:[\w'-]+\s+){0,3}?(?:compensation|pay|programs?|plans?)\b",
    # called usual
    r"\broutine(?:ly)?\b(?!\s+(?:(?:quarterly|annual|monthly|special|cash|steady|growing|but|and)\s+){0,3}"
    r"(?:dividends?|buybacks?|repurchases?|payouts?))",
    r"\b(?:ordinary|normal)\s+course\b|\bbusiness\s+as\s+usual\b|\bnothing\s+out\s+of\s+the\s+ordinary\b",
    r"\b(?:normal|typical|usual|customary|standard|ordinary|benign|mechanical|administrative)\s+"
    r"(?:(?:insider|share|stock|executive)\s+)?"
    r"(?:sales|selling|buying|purchases|trimming)\b(?!\s+(?:growth|volumes?))",
    r"\b(?:sales?|selling|buying|purchases?|trades|transactions?|activity)\s+"
    r"(?:here\s+|(?:of|by|at|from)\s+(?:[\w']+\s+){1,3}?)?(?:is|are|was|were|"
    r"looks?|appears?|seems?)\s+(?:(?:\w+ly|an?|to\s+be)\s+)?(?:(?:normal|typical|usual|customary|standard|"
    r"ordinary|expected|planned|scheduled|benign|mechanical|administrative|harmless|natural)\b"
    r"(?!\s+(?:to|stock|shares?)\b)|common\s+(?:practice|among|when|for\s+(?:an?|executives|insiders|"
    r"directors|officers|companies|firms))\b)",
    r"\b(?:not|nothing|hardly|than)\s+(?:\w+\s+)?(?:alarm(?:ing)?|worry(?:ing)?|troubling|unusual)\b"
    r"|\b(?:no|not\s+an?|little)\s+(?:cause|reason)\s+(?:for\s+(?:alarm|concern|worry)|to\s+worry)\b"
    r"|\b(?:no|not|never|than|without)\s+(?:an?\s+)?(?:\w+\s+)?red\s+flags?\b"
    r"|\b(?:warrant|deserve|raise|merit)s?\s+(?:no|little)\s+(?:concern|worry|alarm|attention)\b"
    r"|\b(?:housekeeping|unsurprising(?:ly)?|inevitabl[ey]|autopilot|automatic(?:ally)?|prudent|sensible|opportunistic)\b"
    r"|\bpar\s+for\s+the\s+course\b|\bstandard\s+(?:move|practice|step|procedure)s?\b"
    r"|\b(?:not|rather\s+than)\s+(?:an?\s+)?(?:verdict|judge?ment|comment|statement)\s+(?:on|about|of)\b",
    # taxes, pay, a need for money
    r"\btax(?:es)?[- ](?:planning|driven|related|motivated|reasons?|purposes?|withholding|"
    r"obligations?|considerations?|needs?)\b",
    r"\b(?:for|driven\s+by|to\s+(?:cover|pay|meet|fund|satisfy|settle|handle))\s+(?:[\w']+\s+){0,2}?"
    r"tax(?:es)?\b(?!\s+(?:rates?|credits?|cuts?|benefits?|breaks?|expenses?|laws?|reform)\b)"
    r"|\bcover(?:s|ed|ing)\s+(?:[\w']+\s+){0,2}?tax(?:es)?\b",
    r"\b(?:compensation|vesting|option|award)s?[- ](?:related|driven|linked)\b",
    r"\bvesting\b|\bvested\s+(?:stock|shares?|awards?|equity|units?|rsus?|grants?)\b"
    r"|\b(?:shares?|stock|awards?|options?|grants?|rsus?)\s+vest(?:s|ed)?\b(?!\s+(?:over|through|until)\b)",
    r"\b(?:tied|linked|related)\s+to\s+(?:[\w']+\s+){0,2}?"
    r"(?:vesting|compensation|options?|awards?|grants?|retirement)\b",
    r"\b(?:stock|share|equity|award|compensation)\s+moneti[sz]ation\b"
    r"|\bmoneti[sz](?:e|es|ed|ing)\s+(?:[\w']+\s+){0,2}?"
    r"(?:awards?|equity|stock|shares?|holdings?|stakes?|grants?|options?)\b",
    r"\boption\s+exercis\w+|\breceived\s+as\s+(?:\w+\s+)?(?:pay|compensation)\b",
    r"\b(?:for|before|ahead\s+of|upon)\s+(?:[\w']+\s+)?retirement\b(?!\s+of\b)|\bcharitable\b"
    r"|\bphilanthrop\w+",
    r"(?<!revenue )(?<!business )(?<!product )(?<!segment )(?<!customer )(?<!geographic )"
    r"(?<!market )\bdiversif(?:y|ying|ication)\b(?!\s+(?:into|across|beyond|(?:of\s+)?"
    r"(?:the\s+|its\s+)?(?:revenues?|business\w*|products?|customers?|company|shareholders?|"
    r"ownership|mix)\b))",
    r"\bdiversified\s+(?:their|his|her)\b",
    r"\b(?:personal|founder|executive|insider|family|for)\s+liquidity\b",
    r"\bliquidity\s+(?:needs?|reasons?|purposes?|events?|driven)\b",
    r"\bto\s+raise\s+cash\b|\bneed\s+for\s+(?:cash|money)\b"
    r"|\bcash\s+needs?\b(?!\s+(?:are|keep|rise|rose|grow|grew)\b)",
    r"\b(?:personal|family|lifestyle)\s+(?:reasons?|financ\w+|needs?|expenses?|wealth)\b",
    r"\bfinancial\s+planning\b|\b(?:wealth|portfolio)\s+(?:planning|trimming|rebalanc\w+|"
    r"management\b(?!\s+(?:revenue|unit|business|fees)))|" + _TRADERS + r"(?:[\w']+\s+){0,2}?rebalanc\w+",
    r"\bprofit[- ]taking\b|\bcash(?:es|ed|ing)\s+(?:in|out)\b|\b(?:money|chips)\s+off\s+the\s+table\b"
    r"|" + _TRADERS + r"cash\s+(?:in|out)\b",
    r"\b(?:tak(?:e|es|en|ing)|took|lock(?:s|ed|ing)?\s+in|harvest(?:s|ed|ing)?|reali[sz](?:e|es|ing)"
    r"|bank(?:s|ed|ing)?)\s+(?:\w+\s+)?(?:profits?|gains?|rally|returns?)\b"
    r"|\b(?:buy|bought|buying|seiz\w+)\s+the\s+dip\b|\bhedg\w+\s+their\s+bets\b",
    r"\b(?:capitali[sz](?:e|es|ed|ing)\s+on|t(?:ake|akes|aking|ook)\s+advantage\s+of)\s+(?:(?:an?|the)\s+)?"
    r"(?:high|higher|elevated|strong|rich|rising|recent)\s+(?:\w+\s+)?(?:prices?|rally|run|valuation)\b",
    r"\bexposure\s+to\s+(?:a\s+single|one)\s+stock\b"
    r"|\bconcentration\s+(?:in\s+the\s+stock|risk\s+management)\b",
    # a state of mind
    r"(?P<good>\bconviction\b|(?<!good )\bfaith\b|\bbelie(?:fs?|ves?|ved|ving)\b|\bconvinced\b|\boptimis\w+"
    r"|\btrust\s+in\b(?!\s+(?:the\s+)?(?-i:[A-Z]))"   # not "a family trust in Delaware"
    r"|(?<!investor )(?<!market )(?<!shareholder )(?<!consumer )(?<!customer )"
    r"\bconfiden(?:ce|t|tly)\b|\bbelievers?\b"
    r"|\b(?:show|gesture|mark|act|sign|statement)\s+of\s+(?:\w+\s+)?(?:support|loyalty|solidarity|trust)\b"
    r"|" + _SHOWS + r"(?:commitment|enthusiasm)\b)",
    r"\bpessimis\w+|\b(?:bet|bets|betting|wager\w*)\s+(?:on|that|big)\b",
    r"(?P<mind>" + _TRADERS + r"(?:[\w']+\s+){0,2}?(?:expect|think|anticipate|feel|doubt|fear|hope|want|worry|"
    r"consider|regard)(?:s|ing)?\b)",
    _TRADERS + r"(?:are|were|look|seem|remain|appear)\s+(?:[\w']+\s+)?" + _MOOD,
    _SHOWS + r"(?:\w+\s+)?(?:worry|doubts?|fears?|caution|unease|concerns?\s+(?:about|over|with))\b"
    r"|\bout\s+of\s+(?:caution|fear|worry)\b",
    r"\bsee(?:s|ing)?\s+(?:\w+\s+)?(?:value|upside|downside|room|bargains?)\b"
    r"|\bview(?:s|ed)?\s+(?:the\s+)?(?:stock|shares)\b"
    r"|\bsee(?:s|ing)?\s+(?:(?:the|its|this)\s+(?:\w+\s+){1,2}|it\s+)?as\b",
    r"(?P<price>\b(?:under|over)[- ]?(?:valued|priced)\b|\bfully\s+(?:valued|priced)\b)",
    # "the purchases show management is comfortable": a mind read out of a trade
    r"\b(?:show|suggest|indicate|signal|hint|reveal|mean|impl|tell|reflect|flag)(?:s|y|ies)?\s+(?:\w+\s+){0,2}?"
    r"(?:management|leadership|insiders|executives|directors|team)\s+"
    r"(?:is\s+(?:\w+\s+)?" + _MOOD + r"|(?:\w+\s+)?(?:thinks?|sees?|considers?|expects?|wants?)\b)",
    r"\bskin\s+in\s+the\s+game\b|\bvot(?:es?|ed|ing)\s+with\s+their\s+(?:feet|wallets?|money)\b"
    r"|\b(?:bullish|bearish)\s+vote\b|\bmoney\s+(?:where|on\s+the\s+line)\b|\b(?:own|their)\s+money\s+behind\b"
    r"|\bback(?:ed|ing)?\s+themselves\b|\bdoubl(?:e|ed|ing)\s+down\b"
    r"|\brush(?:ed|ing)?\s+to\s+(?:sell|buy|exit)\b",
    # a guess, whatever it guesses
    r"(?P<guess>\b(?:likely|probabl[ey]|presumabl[ey]|perhaps|possibl[ey]|evidently|apparent(?:ly)?|seeming(?:ly)?"
    r"|surely|no\s+doubt(?!\s+that)|naturally|typically|usually|often|all\s+likelihood|judging\s+by"
    r"|clearly(?!\s+(?:outpac|exceed|outweigh|outnumber|dominat|more|less|higher|lower))"
    r"|(?:(?-i:may)|might|could|would)(?!\s+(?:or\s+may\s+)?not\s+(?:say|tell|prove|reveal|be\s+(?:part|known|loaded|retrieved|checked|verified)))"
    r"|should\s+(?:not\s+)?(?:be\s+(?:seen|viewed|taken)|read|treat)|need\s+not"
    r"|appears?(?!\s+to\s+(?:own|hold)\s+(?:(?:an?|the|about|around|roughly|nearly|only|just|under|over|almost|combined|total|small\w*"
    r"|large\w*|sizable|significant|modest|fewer|more|less|than|most|some|of|their|all|at|least|remaining|company's)\s+){0,5}"
    r"(?:[$€£]?\d[\w.,%]*|shares?|stock|stakes?)\b(?!\s+in\s+(?:low|high|poor)))|seems?|looks?(?!\s+at\b)|hint(?:s|ing)?|suggest(?:s|ing)?|impl(?:y|ies|ying)"
    r"|(?:indicat(?:es?|ing)|reflect(?:s|ing)?)(?!\s+\d)|signal(?:l?ing|s?\s+that)"
    r"|points?\s+to(?!\s+(?:watch|note|weigh|bear|keep)\b)|pointing\s+to"
    r"|" + _TRADES_SIGNAL +
    # "…, a sign of trouble", never what to look for: "the first sign of insider buying"
    r"|(?:(?<=\()|(?<=[,;:–—] )|(?<=is )|(?<=are )|(?<=was )|(?<=were )|(?<=as )|(?<=yet )|(?<=remains )|(?<=remain ))"
    r"(?:an?|another|one|the)\s+(?!only\s)(?:[\w-]+\s+)?sign\s+(?:of|that)"
    r"|rais(?:es?|ing)\s+(?:\w+\s+){0,2}?(?:questions?|doubts?|concerns?|eyebrows|flags?)"
    r"|cast(?:s|ing)?\s+(?:\w+\s+)?doubts?"
    r"|reads?\s+(?:as|like)|smacks?\s+of|speaks?\s+(?:to|volumes)|tends?\s+to)\b)",
    # a purpose
    r"\b(?:designed|meant|intended|aim(?:ed|ing|s)?|bid|effort|attempt|wish(?:ing)?|desire|eager|keen|hop(?:e|ing)"
    r"|chance|opportunity)\s+(?:(?:for|by)\s+(?:\w+\s+){1,3})?to\b"
    r"|\b(?:arranged|planned|set\s+up|scheduled)\s+(?:\w+\s+){0,2}?(?:ago|in\s+advance|beforehand|earlier)\b",
    # said to be the reason
    r"\b(?:motivated\s+by|unrelated\s+to)\b",
    r"(?P<why>\bexplain(?:s|ed|ing)?\s+(?:(?:the|these|those|their|this|much|most|some|all|of|steady|"
    r"recent|heavy|one-way|insiders?['’]?|executives?['’]?|share|stock)\s+){0,4}"
    r"(?:sales?(?!\s+(?:growth|volumes?))|selling|trad(?:es?|ing)|buying|purchases?)\b)",
    r"\bfor\s+(?!(?:many|various|several|unknown|undisclosed|unstated|unspecified|different|other|no|any)\b)"
    r"(?:[\w']+\s+){1,3}?reasons\b",
    r"\binsider\s+(?:sales?|selling|buying|purchases?)\s+(?:(?:is|are|was|were|comes?|came)\s+)?"
    r"(?:\w+ly\s+)?(?:because|due\s+to|owing\s+to)\b",
    _THEY_TRADED + r"(?:,?" + _IN_CLAUSE + r"){0,6}?,?\s+(?:because|due\s+to|owing\s+to|in\s+order\s+to)\b",
    _THEY_TRADED + _IN_CLAUSE + r"{0,3}?\s+to\s+(?:fund|finance|buy|free|raise|cover|pay|exercise|meet|"
    r"reali[sz]e|reduce|lower|limit|spread|lock|harvest|moneti[sz]e|show|signal|support|reassure)\b",
)), re.IGNORECASE)
# The read these texts are for: "suggests management is aligned", "the signal looks mixed".
_ALIGNMENT_RE = re.compile(
    r"\b(?:(?:mis)?align\w*|mixed|neutral"
    # the noun, not "sales may signal trouble"
    r"|(?<!likely )(?<!may )(?<!might )(?<!could )(?<!would )(?<!can )(?!" + _TRADES_SIGNAL + r")"
    r"signals?(?!\s+(?:that|of)\b))\b", re.IGNORECASE)
# The count of the shares, not of a trade: "…, signaling dilution". Never "reflecting dilution fears".
_READS_DILUTION_RE = re.compile(
    r"\w+\s+(?:\w+\s+){0,2}?dilut(?:ion|ive|ing)\b(?!\s+(?:fears?|concerns?|worr\w*))", re.IGNORECASE)
# "This likely reflects …" right after a sentence about a trade speaks of that trade.
# "The sales suggest …", "The lack of buying points to …" behind a sentence that told a trade: said of that
# trade. Never "the sales mix suggests", "the cloud sales show" or "the pace of bookings points to".
_THE_TRADE_AGAIN = (
    r"the\s+(?:(?:steady|heavy|heavier|net|insider|one-sided|lopsided|persistent|repeated|recent|latest|large|consistent"
    r"|continued|ongoing|sustained|sheer|open[- ]market)\s+){0,2}"
    r"(?:(?:lack|absence|pace|pattern|flow|wave|streak|size|timing)\s+of\s+(?:the\s+|any\s+)?(?:insider\s+)?"
    r"(?:sales|selling|buying|buys|purchases|trades)|sales|selling|buying|purchases|trades|transactions|imbalance|pattern)"
    r"(?=\s+(?:(?:\w+ly|also|still|may|might|could|would|can|will)\s+){0,3}(?:suggest|signal|point|hint|reflect|indicat|impl"
    r"|rais|cast|show|speak|look|appear|seem|mean|reveal|betray|convey|confirm|highlight|underscor|remain|serve|stem"
    r"|is|are|was|were|be)\w*\b)")
_REFERS_BACK_RE = re.compile(r"\W*(?:(?:this|that|these|those|such|it|they)\b|" + _THE_TRADE_AGAIN + r")", re.IGNORECASE)
# Points at the person or the stake of the sentence before it, and at nobody once that is gone.
_POINTS_AT_A_PERSON_RE = re.compile(r"\W*(?:he|she|his|her)\b", re.IGNORECASE)
_POINTS_AT_A_STAKE_RE = re.compile(
    r"\W*(?:he|she|his|her|they|their|this|that|these|those|such)\b", re.IGNORECASE)
_WHO_TRADED_RE = re.compile(r"\b(?:insider|executive|director|officer)s?\b", re.IGNORECASE)

# The same words are honest of the company ("issued shares to raise cash", "a routine dividend"), of
# what nobody knows and of a sign that is missing. Each is judged in its own clause.
_CLAUSE_END_RE = re.compile(
    r"[;:()—–]|(?<!\bvs)[.!?]\s|,(?!\d)"
    r"|\b(?:while|whereas|although|though|and|but|yet|so|after|before|when|once|amid|despite|alongside)\b"
    r"|\bas\b(?!\s+(?:part|an?)\b)"
    r"|(?=\b(?:dividends?|buybacks?|payouts?|repurchases?)\s+(?:that|which)\b)",
    re.IGNORECASE,
)
_WORD = r"[\w'’%.$-]+\s+"
_FIRM = r"(?:company|board|firm|business)\b"
_ITS_PEOPLE = (
    r"(?:\w+\s+)?(?:insiders?|executives?|directors?|officers?|management|leaders\w*|c[ef]o|"
    r"founders?|chair\w*|team)\b"
)
# A clause that opens on the company, its payout or its share count. A hedge or a sign word before
# those speaks of the trade: "likely a dividend cut", "reflecting dilution fears".
_COMPANY_CLAUSE_RE = re.compile(
    r"\W*(?:(?:even|also|with)\s+){0,2}(?:(?:the|its)\s+" + _FIRM +
    r"(?!\s+(?:\w+\s+)?(?:believ|see|confiden|optimis|convinc)\w*)"
    r"(?:['’]s(?!\s+" + _ITS_PEOPLE + r")|\b(?!['’]))"
    # its own sale or purchase; a board that sold is people
    r"(?P<own>(?<!board)\s+(?:(?:is|has|been|to|also|still|usual|normal|own|kept|keeps?|continue[sd]?)\s+){0,3}"
    r"(?:s[eo]l[ld]|b(?:uy|ought)|purchas)\w*)?"
    r"|its\s+(?!" + _FIRM + r"|" + _ITS_PEOPLE + r")"
    r"|(?:(?!(?:to|of|in|for|by|from|on|at|under|over|about|through|via|that|which|who|they|"
    r"(?:their|insiders?|executives?|directors?|officers?)(?!['’]|\s+(?:[\d.%]+\s+)?(?:stake|ownership)\b)|"
    r"likely|probably|perhaps|possibly|presumably|mostly|largely|not|just|signs?|part|result|(?:reflect|show|"
    r"signal|suggest|indicat|point|follow|stem|mean|believ|convinc|confiden|expect|fear|doubt)\w*)\b)"
    + _WORD + r"){0,5}?"
    r"(?:dilut\w+|dividends?|buybacks?|repurchases?|payouts?|issu(?:es|ed|ing|ances?)"
    r"|share\s+(?:count|base)|new\s+shares(?!\s+vest)|(?P<held>stake|ownership|holding)|customers?|suppliers?"
    r"|(?:awards?|compensation|options?|grants?|pay)\b(?=[^,;]*\b(?:dilut\w+|share\s+(?:count|base)|"
    r"holders)))\b)", re.IGNORECASE,
)
# A stake that moved is the trade itself: "a stake cut tied to tax planning".
_STAKE_MOVED_RE = re.compile(
    r"\b(?:increas|reduc|cut|trim|add|build|gr[eo]w|ris(?:e|ing)|rose|rais|shift|chang|larger|bigger|higher|"
    r"smaller|lower|new|fresh)\w*", re.IGNORECASE)
# Shares staff receive, told as dilution: "option exercises and awards lifted the share count".
_STAFF_SHARES_RE = re.compile(r"\boption\s+exercis|\bvest", re.IGNORECASE)
_DILUTES_RE = re.compile(
    r"[^,;:.]*\b(?:dilut\w+|share\s+(?:count|base)|adding\s+shares|buy(?:s|ing)?\s+back)\b",
    re.IGNORECASE)
# Said not to be known: "whether the sales were planned", "no proof of doubt", "conviction cannot
# be judged". What follows a "because" is claimed all the same, except inside the question itself.
_CLAIMED_RE = r"(?!(?:beyond|except|than|besides|because|since|given|when|as|due|owing)\b)"
_NOT_KNOWN_RE = re.compile(
    r"\b(?:(?:whether|may\s+or\s+may\s+not|(?:say|tell|reveal|clear|known)\s+if)\s+"
    r"(?:" + _WORD + r"){0,8}"
    r"|(?:(?:do|does|did|can|could)(?:\s*not|n?['’]t)\s+(?:say|tell|prove|reveal)"
    r"|(?:no|not|nor|hardly)\s+(?:\w+\s+)?(?:evidence|proof)|none\s+of\s+(?:" + _WORD + r"){1,4}?proves?)\s+"
    r"(?:" + _CLAIMED_RE + _WORD + r"){0,8})$", re.IGNORECASE,
)
# "Says little about their confidence" leaves a state of mind open. "Little to read into routine
# sales" calls them routine.
_SAYS_LITTLE_RE = re.compile(
    r"\b(?:nothing|little)\s+(?:can\s+be\s+\w+\s+)?(?:about|on|to\s+(?!do\b)\w+)\s+"
    r"(?:" + _CLAIMED_RE + _WORD + r"){0,8}$", re.IGNORECASE,
)
_NOT_KNOWN_AFTER_RE = re.compile(
    r"\s+(?:can(?:\s*not|['’]t)\s+be\s+(?:judged|read|measured|known|gauged)"
    r"|(?:(?:is|are|stays?|remains?)\s+)?(?:unknown|unclear|unproven|not\s+(?:disclosed|known|stated)))\b",
    re.IGNORECASE,
)
# A sign that is missing: "no vote of confidence", "no insider buying to show conviction".
_NO_SIGN_RE = re.compile(
    r"\b(?:no|nor|without|the\s+only)\s+(?:" + _WORD + r"){0,3}?"
    r"(?:(?:sign|signal|vote|show|read)s?\s+(?:of|on|for)"
    r"|(?:buying|selling|purchases?|sales|trades?|trading|activity|flow)\s+to\s+(?:show|signal))\s+"
    r"(?:(?!(?:los[st]|losing|lack|less|weak|shak)\w*\b)" + _WORD + r"){1,5}$"   # not "no sign of lost faith"
    r"|\bno\s+(?:\w+\s+)?red\s+flags?\s+$", re.IGNORECASE,
)
_NO_STATE_RE = re.compile(r"\bno\s+(?:" + _WORD + r"){0,2}$", re.IGNORECASE)
_DENIED_RE = re.compile(r"\b(?:no|none|nothing|neither|not|cannot)\b|n['’]t\b", re.IGNORECASE)
_STATE_SHOWN_RE = re.compile(
    r"\s+(?:is\s+)?(?:signals?|shown|either\s+way|on\s+display|to\s+(?:lean|read|weigh|speak))\b", re.IGNORECASE)
_LINKING_OPENER_RE = re.compile(
    r"(?:however|meanwhile|further|furthermore|moreover|still|also|additionally|in addition|"
    r"that said|nonetheless|nevertheless|even so),\s+", re.IGNORECASE,
)
_PERCENT_RE = re.compile(r"(\d[\d,]{0,15}(?:\.\d+)?)\s?(?:%|percent\b|pct\b)", re.IGNORECASE)
# "More than 45%" and "nearly 46%" are both true of 45.7. "No more than" is another claim.
_PERCENT_LEAD_RE = re.compile(
    r"\b(?:(?P<at_least>(?<!no )(?<!not )more\s+than|over|above|at\s+least)"
    r"|(?P<at_most>nearly|almost|under|below|(?<!no )(?<!not )less\s+than)"
    r"|about|around|roughly)\s+(?:an?\s+)?$", re.IGNORECASE,
)


def _nobody_traded(insider: Any, side: str) -> bool:
    """True when the loaded table shows a count of 0 for ``side`` ("buys" or "sells")."""
    rows = insider.get("transactions") if isinstance(insider, dict) else None
    if not isinstance(rows, list) or insider.get("unavailable"):
        return False
    counts = [_num_or_none_np(t.get("count")) for t in rows
              if isinstance(t, dict) and str(t.get("type") or "").lower() == side]
    return bool(counts) and all(count == 0 for count in counts)


def _is_about_the_company(clause: str) -> bool:
    """True when ``clause`` opens on the company, its payout, its share count or a stake that did
    not move, and holds no insider's trade."""
    opener = _COMPANY_CLAUSE_RE.match(clause)
    if opener is None or _INSIDER_TRADE_RE.search(clause, max(opener.end("own"), 0)):
        return False
    return not (opener["held"] and _STAKE_MOVED_RE.search(clause))


def _joint_verdict_end(text: str, hit: "re.Match[str]", marks: List["re.Match[str]"], insider: Any) -> int:
    """Where the verdict ends that the verb of ``hit`` opens in "A 48x multiple and insider selling
    suggest a thin margin of safety"; 0 when it is none. The trade is joined to a fact of the company
    in the verb's subject, and what the verb says is about the stock: no reason for the trade. Each
    part is read from a closed list (`_RESTS_ON_RE`, `_THE_TRADE_ITSELF_RE`, `_NAMES_THE_STOCK_RE`), so
    "Earnings missed and insider selling suggests …", "With a 48x multiple and slowing growth, insider
    selling suggests …", "…, perhaps ahead of weaker orders, suggest …" and every sentence with a word
    they do not know are told by the table's counts."""
    if not (hit.lastgroup in ("guess", "price") or _SUGGESTS_CAUTION_RE.match(hit.group())) or (
            not _insider_counts_text(insider)):
        return 0
    starts = [0, *(m.end() for m in marks)]
    n = first = last = bisect_right(starts, hit.start()) - 1
    while first > max(0, n - _JOINT_REACH) and (
            marks[first - 1].group().strip().lower() in ("and", ",", "(", ")", "alongside")
            and _FULL_SENTENCE_RE.search(text, starts[first - 1] + 1, marks[first - 1].start()) is None):
        first -= 1
    subject = text[starts[first]:hit.start()]
    if first and marks[first - 1].group().strip().lower() in ("after", "before", "amid", "despite") and (
            _A_SIGN_RE.match(hit.group()) is None):
        # "Insider selling after [earnings] suggests …", "Despite [strong margins], a 48x multiple and …":
        # their object is no subject of the verb.
        subject = re.split(r",(?!\d)", subject + ",", maxsplit=1)[1].rstrip(",")
    if len(subject) > _JOINT_CHARS or (
            subject.rstrip().endswith(",") and _GUESSES_ASIDE_RE.match(hit.group())):
        return 0
    while last < min(len(marks), n + _JOINT_REACH) and marks[last].group().strip().lower() in ("and", ","):
        last += 1                                        # "… a full price and waning conviction"
    end = marks[last].start() if last < len(marks) else len(text)
    # "… raise questions about capital allocation": the writer's own doubt, whatever it is about.
    doubt = _RAISES_DOUBT_RE.match(hit.group()) is not None
    if _SPEAKS_OF_THE_PEOPLE_RE.search(text, hit.end() if doubt else hit.start(), end) or (
            hit["guess"] and not doubt and _NAMES_THE_STOCK_RE.match(text, hit.end(), end) is None):
        return 0
    items: List[Tuple[bool, str]] = []                   # (joined by "and"/"with" to the one before?, words)
    joined = by_and = False
    for i, piece in enumerate(_SUBJECT_PART_RE.split(subject)):
        if i % 2:
            joined = joined or _JOINED_RE.search(piece) is not None
            by_and = piece.strip().lower() == "and"
        elif _WORDS_RE.search(piece):
            items.append((joined, piece))
            joined = False
    trade = next((i for i in range(len(items) - 1, -1, -1) if _INSIDER_TRADE_RE.search(items[i][1])
                  and _NOTHING_NEW_RE.match(items[i][1]) is None), None)
    if trade is not None and not doubt and not _THE_TRADE_ITSELF_RE.match(items[trade][1]):
        return 0
    # "Debt rises and insider selling suggests X": "suggests" is said of the selling alone, "suggest" of the two.
    # Beside "insider sales" both are "suggest": is there a verb before the "and"?
    if trade == len(items) - 1 and by_and and _SELLING_RE.search(items[trade][1]):
        if _SAYS_RE.match(hit.group()) and _TAKEN_AS_ONE_RE.search(subject) is None:
            return 0
    elif any(_ITS_OWN_VERB_RE.search(words) for _, words in items):
        return 0
    if doubt and trade is not None:                      # it needs no fact of the list, only one more item
        linked = any(joined for joined, _ in items)
        return end if linked and any(_INSIDER_TRADE_RE.search(words) is None
                                     and _NOTHING_NEW_RE.match(words) is None for _, words in items) else 0
    behind = items if trade is None else items[trade + 1:]
    facts = items if trade is not None and items[trade][0] else behind
    if not all(_RESTS_ON_RE.match(words) or _NOTHING_NEW_RE.match(words) for _, words in behind):
        return 0
    return end if any(_RESTS_ON_RE.match(words) for _, words in facts) else 0


def _doubts_the_two(text: str, hit: "re.Match[str]", starts: List[int], marks: List["re.Match[str]"]) -> bool:
    """"The share count rose 4.2% while insiders sold $17.6M, raising concerns about capital allocation":
    the writer's doubt about the two clauses together, one of them a burden of the company. Never beside good
    news alone, where it reads the trade, nor a doubt about the people."""
    n = bisect_right(starts, hit.start()) - 1
    if _RAISES_DOUBT_RE.match(hit.group()) is None or text[starts[n]:hit.start()].strip().lower() not in ("", "which") or (
            n < 2 or marks[n - 1].group().strip().lower() not in (",", "which")
            or _SPEAKS_OF_THE_PEOPLE_RE.search(text, hit.end(), hit.end() + 120)):
        return False
    # ", and" leaves an empty clause between its two marks
    two = [k for k in range(n - 1, max(-1, n - 5), -1) if text[starts[k]:marks[k].start()].strip()][:2]
    return len(two) == 2 and marks[two[0] - 1].group().strip().lower() in _TWO_CLAUSES and any(
        _A_BURDEN_RE.search(text, starts[k], marks[k].start())
        and _INSIDER_TRADE_RE.search(text, starts[k], marks[k].start()) is None for k in two)


def _trade_reason_hit(
    text: str, insider: Any, tied: Optional[Callable[["re.Match[str]"], bool]] = None,
) -> Optional["re.Match[str]"]:
    """The first words of ``text`` that give a trade a reason, a plan or a state of mind. None when
    each one is honest where it stands: in a clause about the company that holds no insider's
    trade, said not to be known, or a sign that is missing because nobody traded that way.
    ``tied`` tells whether words speak of the trade, for a text that is about more than trades."""
    nobody = _nobody_traded(insider, "buys") and _nobody_traded(insider, "sells")
    marks = list(_CLAUSE_END_RE.finditer(text))
    starts = [0, *(m.end() for m in marks)]
    of_the_company: Dict[int, bool] = {}
    aligned: Dict[int, bool] = {}
    judged = 0                                           # one verdict is read once, to its end
    for hit in _TRADE_REASON_RE.finditer(text):
        if (hit.start() < judged and hit.lastgroup in ("guess", "price")) or (tied is not None and not tied(hit)):
            continue
        end = _joint_verdict_end(text, hit, marks, insider)
        if end:
            judged = end
            continue
        if _DOUBT_OR_SIGN_RE.match(hit.group()) and (
                _BEHIND_A_FACT_RE.search(text, max(0, hit.start() - 120), hit.start())
                and _SPEAKS_OF_THE_PEOPLE_RE.search(text, hit.end(), hit.end() + 120) is None):
            continue
        n = bisect_right(starts, hit.start()) - 1
        if _doubts_the_two(text, hit, starts, marks):
            continue
        if n not in of_the_company:
            clause = text[starts[n]:(starts[n + 1:n + 2] or [len(text)])[0]]
            of_the_company[n] = _is_about_the_company(clause)
            aligned[n] = _ALIGNMENT_RE.search(clause) is not None
        before = text[max(starts[n], hit.start() - 160):hit.start()]
        after = text[hit.end():hit.end() + 40]
        if (of_the_company[n] and not hit["price"]) or (
                _NOT_KNOWN_RE.search(before) or _NOT_KNOWN_AFTER_RE.match(after)):
            continue
        if ((hit["good"] or hit["mind"]) and _SAYS_LITTLE_RE.search(before)) or (
                hit["why"] and _DENIED_RE.search(before)):
            continue
        if hit["guess"] and (nobody or aligned[n] or _READS_DILUTION_RE.match(text, hit.start())):
            continue
        if _STAFF_SHARES_RE.search(hit.group()) and not _INSIDER_TRADE_RE.search(before):
            told = _DILUTES_RE.match(text, hit.end(), hit.end() + 160)
            if told and not _INSIDER_TRADE_RE.search(told.group()):
                continue
        if _nobody_traded(insider, "buys" if hit["good"] else "sells") and (
                _NO_SIGN_RE.search(f"{before}{hit.group()} ")
                or (_NO_STATE_RE.search(before) and _STATE_SHOWN_RE.match(after))):
            continue
        return hit
    return None


def _trade_reason(text: str, insider: Any, after_trade: bool = False) -> Optional[str]:
    """The same for a text about the insiders, where every such word counts. Only a doubt and "a sign of"
    may be about something else: "… while the share count rose 18.6%, raising questions about dilution"."""
    of_the_trade = _speaks_of_the_trade(text, after_trade)
    hit = _trade_reason_hit(
        text, insider, lambda hit: _DOUBT_OR_SIGN_RE.match(hit.group()) is None or of_the_trade(hit))
    return hit.group() if hit else None


def _percentages(text: str) -> List[float]:
    """Every percentage in ``text``, without its sign."""
    return [float(figure.replace(",", "")) for figure in _PERCENT_RE.findall(text)]


def _percentage_not_given(sentence: str, given: List[float]) -> Optional[str]:
    """The first percentage that is none of ``given``, each rounded the way the sentence prints
    it: 37% and 37.2% are the 37.2 it was given, "3.72%" is not. After "more than", "nearly" or
    "about" it may be one printed unit off, on the side the words allow."""
    for m in _PERCENT_RE.finditer(sentence):
        figure = m.group(1).replace(",", "")
        unit = 10 ** -len(figure.partition(".")[2])
        lead = _PERCENT_LEAD_RE.search(sentence[max(0, m.start() - 24):m.start()])
        if lead is None:
            low = high = unit / 2
        else:
            low = 0 if lead["at_least"] else unit
            high = 0 if lead["at_most"] else unit
        if not any(-low - 1e-9 <= g - float(figure) <= high + 1e-9 for g in given):
            return m.group()
    return None


def _insider_flow_text(insider: Any, *, headline: bool = False) -> str:
    """What the insiders did, from the card's own counts and with no reason. "" when the trades
    could not be loaded or there are none. A filed sale can be a private one, so only the side
    that did nothing is said of the open market."""
    if not isinstance(insider, dict) or insider.get("unavailable"):
        return ""
    done = {
        str(t.get("type") or "").lower() for t in insider.get("transactions") or []
        if isinstance(t, dict) and (_num_or_none_np(t.get("count")) or 0) > 0
    }
    if {"buys", "sells"} <= done:
        short, full = "both bought and sold", "both bought and sold shares in the last 12 months"
    elif "sells" in done:
        short = "sold, and none bought on the open market"
        full = "sold shares in the last 12 months and bought none on the open market"
    elif "buys" in done:
        short = "bought, and none sold on the open market"
        full = "bought shares in the last 12 months and sold none on the open market"
    else:
        return ""
    return f"Insiders {short}" if headline else f"Insiders {full}. The data does not say why."


def guard_key_management_insight(
    text: str, insider: Any, given: List[float], ticker: Optional[str] = None,
) -> str:
    """The Insider & Management insight without a sentence that gives a trade a reason, or that
    cites a percentage its prompt did not hold (``given``): "a 3.72% stake" was 37.2%. When no
    other sentence says what the insiders did, the card's own counts say it instead."""
    kept: List[str] = []
    dropped: List[str] = []
    place = start = 0
    after_trade = False
    gone: Optional["re.Pattern[str]"] = None     # what a sentence cannot open on, after one that went
    for end in [*_sentence_ends(text), len(text)]:
        sentence, start = text[start:end].strip(), end
        if not sentence:
            continue
        points_back = bool(after_trade and _REFERS_BACK_RE.match(sentence))
        after_trade = about_trade = points_back or bool(_INSIDER_TRADE_RE.search(sentence))
        reason = _trade_reason(sentence, insider, points_back) if about_trade else None
        wrong = reason or _percentage_not_given(sentence, given)
        if wrong is None and gone is not None and gone.match(sentence):
            dropped.append(sentence.split()[0])
            continue
        if wrong is None:
            kept.append(sentence)
            gone = None
            continue
        gone = _POINTS_AT_A_PERSON_RE if reason else _POINTS_AT_A_STAKE_RE
        if not dropped:
            place = len(kept)
        dropped.append(wrong)
    if not dropped:
        return text
    logger.warning(
        "[insider-guard] key-management insight: %d sentence(s) removed: ticker=%s found=%s",
        len(dropped), ticker, dropped,
    )
    told = any(_WHO_TRADED_RE.search(s) and _INSIDER_TRADE_RE.search(s) for s in kept)
    flow = "" if told else _insider_flow_text(insider)
    if not kept and _nobody_traded(insider, "buys") and _nobody_traded(insider, "sells"):
        flow = _NO_INSIDER_TRADES
    if flow:
        kept.insert(place, flow)
    elif kept and place == 0:
        opener = _LINKING_OPENER_RE.match(kept[0])
        if opener:                       # nothing is left for "Meanwhile," to link to
            rest = kept[0][opener.end():]
            kept[0] = rest[:1].upper() + rest[1:]
    return " ".join(kept) or FALLBACK["key_management_insight"]


# ── The same rule outside the Insider & Management section (2026-12-30) ─────────────────────
# Bull and bear points, critical factors and the summary speak of insiders too: a quarter of the
# stored ones read a state of mind into the counts ("0 buys, 32 insider sells signals a lack of
# conviction"), and Teradyne's critical factor said "persistent profit-taking". What stands in
# front of the reading is the fact, and stays.

# Where the telling ends and the reading begins: "…, signaling weak conviction", "… suggests a lack
# of confidence", "… as evidence of conviction", "… that would signal confidence".
_READING_STARTS_RE = re.compile(
    r"\b(?:(?:will|would|could|may|might|can)\s+)?(?:"
    r"(?:signal|suggest|indicat|show|reflect|impl(?:y|ies)|point|hint|rais|confirm|validat|prov(?:e|ing)"
    r"|demonstrat|reveal|underscor|underlin|highlight|express|mean|driven\s+by|due\s+to|because)\w*"
    r"|cast(?:s|ing)?(?=\s+(?:\w+\s+)?doubt)|be\s+(?:seen|viewed|taken|read)"
    r"|as\s+(?:evidence|proof|an?\s+(?:\w+\s+)?(?:sign|signal|indication|show|vote)))\b", re.IGNORECASE)
_DANGLING_RE = re.compile(
    r"(?:[\s,;:–—-]{1,3}(?:and|but|while|with|as|to|for|or|which|that|also|further|even|is|are|was|were|now|still|again|thus"
    r"|not|together|in\s+(?:turn|part)|perhaps|maybe|(?:large|most|main|primari|part|like|potential|possib|probab|simp|mere"
    r"|effective|arguab|quiet|loud|general|broad|usual|typical|clear|strong|collective|there|evident)ly)){1,6}$",
    re.IGNORECASE)
# "…, signaling X" and "… that suggest X" hang on a sentence that stands without them. "… suggest X"
# was its verb, and in "insider selling is signaling X" and "serves as a sign of X" they are the rest of it.
_HANGS_BEHIND_RE = re.compile(r"(?:\w+ing|as|due|because|driven)\b", re.IGNORECASE)
_SET_OFF_RE = re.compile(
    r"(?:[,;:()–—]|\b(?:sales|purchases|trades|transactions|buys|sells|\d[\w.%]*))\s*(?:(?:[a-z]+ly|thus|again|together|not)\s+){0,6}$",
    re.IGNORECASE)
_ITS_LINK_RE = re.compile(
    r"\b(?:that|which)\W*$|[,;:–—]\s*(?:an?|the|one|another)(?:\s+[\w-]+)?\W*$", re.IGNORECASE)
# "…, a trend that, if sustained, [would signal X]", "… that largely [reflect X]"
_BEHIND_ITS_LINK_RE = re.compile(r"\b(?:that|which)\b(,?(?:\s+[a-z’'-]+){1,4},?\s*)$", re.IGNORECASE)
# What is left breaks off: "insider selling remains a [signal of X]", "sales can be read [as a sign of X]".
_BREAKS_OFF_RE = re.compile(
    r"\b(?:an?|the|of|in|on|at|by|from|be|been|being|can|could|may|might|will|would|keeps?|kept|serves?|served|acts?|acted"
    r"|stands?|stood|remains?|remained|comes?|came|across|read|seen|viewed|taken|sends?|sending)$", re.IGNORECASE)
_LOOSE_END_RE = re.compile(
    r"\s*[,;:–—]\s*(?:(?:an?|the|one|another|no)(?:\s+[\w-]+){0,2}"
    r"|(?P<bare>moves|steps|trades|sales|selling|signs|signals|evidence|proof))$", re.IGNORECASE)
# "… in 35 trades. This [suggests X]", "…, and this [signals Y]": it points at what is told already.
_POINTS_BACK_AT_THE_END_RE = re.compile(
    r"(?:(?P<behind_a_stop>(?<=[.!?;])\s+)|,?\s+(?:and|but|yet)\s+)(?:this|that|these|those|such|it|they"
    r"|the(?=(?:\s+[\w-]+){0,5}\s+(?:sales|selling|buying|buys|purchases|trades|transactions|imbalance|pattern)"
    r"(?:\s+(?:may|might|could|would|can|will))?$))\b"
    r"(?P<rest>(?:\s+[\w-]+){0,6})$", re.IGNORECASE)
_OPENS_ASIDE_RE = re.compile(
    r"\W*(?:while|although|though|whereas|since|as|when|if|with|despite|given|after|before)\b", re.IGNORECASE)
_SUBORDINATE_RE = re.compile(                            # never "since June"
    r",?\s(?:even\s)?(?:though|although|while|whereas|since(?!\s+(?:(?-i:[A-Z])|\d{4}\b|last|early|late|mid)))\b"
    r"|,\s(?:and|but|yet)\b", re.IGNORECASE)
_FULL_SENTENCE_RE = re.compile(
    r"\b(?:sold|bought|logged|made|recorded|completed|executed|shows?|showed|(?<!in )total(?:s|ed)?(?=\s+[\w$€£~])|is|are|was|were"
    r"|has|have|had|outweigh\w*|outnumber\w*|outpac\w*|exceed\w*|dominat\w*|dumped|unloaded|reached|rose|fell"
    r"|grew|increased|expanded|diluted|stands?|remains?|came|comes?|continue[sd]?|runs|(?<!% )(?<!the )(?<!a )(?<!['’]s )run)\b",
    re.IGNORECASE)                                       # never "the 140% run", "35 insider sales in total", "$17.6M total"
# These texts are about the company first: "may", "suggests" and "confident" count only where they
# speak of the trade, in its own clause or in one that hangs on it (", signaling …", "and may
# reflect …", ", a sign of …"). "…, while cloud growth may slow" has a subject of its own.
_COUNTED_TRADE_RE = re.compile(
    r"\b(?:insider|executive|director|officer)s?\b"
    r"|(?<![\w$.,])(?:\d[\d,]*|no|zero|one|two|three|net|heavy|steady|persistent)\s+"
    r"(?:open[- ]market\s+|share\s+|stock\s+)?(?:buys?|sells?|sales|selling|buying|purchases?)\b(?!\s+(?:growth|volumes?))"
    r"|\b(?:reduc|trim|cut|add)\w*\s+(?:to\s+)?their\s+(?:stakes?|holdings?|positions?)\b"
    r"|\b(?:none|nobody|no\s+one)\s+(?:of\s+them\s+)?(?:bought|sold|purchased)\b",
    re.IGNORECASE)
_TRADE_NOUN = (
    r"(?:sales?|selling|buying|purchases?|trades?|trading|transactions?|disposals?|activity|flows?|exits?|exodus|spree|wave"
    r"|streak|pace)")
_SIGN_NOUN = (
    r"(?:signs?|signals?|votes?|marks?|hints?|shows?|gestures?|indications?|moves?|patterns?|steps?|reflections?|hedges?"
    r"|bets?|warnings?|endorsements?|verdicts?|statements?|messages?|responses?|reactions?|silence|trends?|decisions?"
    r"|choices?|reminders?|displays?|imbalance|causes?|reasons?|" + _TRADE_NOUN + r")\b")
_MIND = (
    r"(?:conviction|confidence|faith|belief|trust|doubts?|fears?|caution|sentiment|mood|optimism|pessimism|enthusiasm"
    r"|appetite|wariness|worr(?:y|ies)|nerves?|nervousness|uneas(?:e|iness)|skepticism|gloom|reluctance|cold\s+feet)\b")
_STATE = (
    r"(?:un)?(?:sure|certain|convinced|impressed|willing)|confident|wary|cautious|nervous|uneasy|worried|optimistic"
    r"|pessimistic|bullish|bearish|gloomy|skeptical|fearful|pleased|spooked|alarmed|encouraged|eager|keen|reluctant"
    r"|mindful|content|happy|ready|braced|prompted|motivated")
_ADVERBS = (
    r"(?:(?:no\s+doubt|also|even|just|rather|not|perhaps|maybe|still|thus|hence|most|more"
    r"|(?!(?:supply|assembly|italy|july)\b)\w+ly)\s+){0,3}")
# Verbs with no subject between them and the trade: "…, signaling …", "… and may reflect …".
_READS = (
    r"(?:(?:signal|suggest|reflect|hint|show|point|appear|seem|look|read|speak|betray|convey|confirm|reveal|highlight"
    r"|express|mean|remain|serve|stand|amount|cast)(?:e?s|l?ing|l?ed)?|(?:indicat|rais|mak|validat|prov|demonstrat|underscor|underlin|com)(?:es?|ing|ed)"
    r"|impl(?:y|ies|ied|ying)|stem(?:s|ming)?|came|made|shown"
    r"|(?:doubt|fear|expect|tak|cash|lock|hedg|bett|believ|hop|anticipat|worry|brac|lack|los|see|sens|head|endors"
    r"|buy|sell|purchas|acquir|unload|offload|dump|shedd|trimm)ing"
    r"|may|might|could|would|should|can|will|is|are|was|were|has|have|had|do|does|did)\b")
_HANGS_ON_RE = re.compile(
    r"\W*" + _ADVERBS + r"(?:"
    r"(?:which|it|they|their|who(?:se)?|to|for|in|on|under|per|by|from|without|driven|tied|linked|related|out|at"
    r"|ahead|including)\b"
    # "during the summer", never "during a year in which cloud demand appears to have cooled"
    r"|(?:during|over\s+the\s+(?:past|last))\s+[\w'’.%$-]+(?:\s+[\w'’.%$-]+){0,3}\W*$"
    r"|" + _READS +
    r"|(?:this|that|these|those|such)\s+(?:an?\s+)?" + _ADVERBS + r"(?:" + _READS + r"|" + _SIGN_NOUN + r")"
    r"|with\s+(?:[\w'’-]+\s+){0,2}?" + _MIND +
    r"|(?:" + _STATE + r")(?=\s+(?:of|about|over|that|on|by|with|to|for|in|at|as|given|enough|or|the|they)\b|\W*$)"
    r"|(?:moves|trades|sales|steps)\s+(?:that|which)\b"
    r"|(?:as\s+)?(?:part|proof|evidence|signs?)\s+(?:of|that)\b"
    r"|(?:as\s+)?(?:an?|the|one|no|another|clear|further|fresh)\s+(?:[\w'’-]+\s+){0,2}?" + _SIGN_NOUN +
    r"(?=\s+(?:of|that|they|which|to|in|for|on|by|from|rather|driven|tied|linked|related|meant|designed|likely|with|against)\b"
    r"|\W*$)"
    r"|an?\s+(?:\w+\s+)?(?:matter|function|product|result|case|question)\s+of\b"
    r"|(?:an?|the)\s+(?:lack|loss|absence)\s+of\s+(?:[\w'’-]+\s+){0,2}?(?:" + _MIND + r"|" + _TRADE_NOUN + r"\b)"
    r"|(?:an?|the)\s+(?:stake|share|ownership|holding)\s+(?:reduction|increase|cut)\b"
    r"|the\s+(?:[\w'’-]+\s+){0,2}?(?:stakes?|holdings?|selling|buying)\b(?!\s+(?:pressure|prices?|costs?|expenses?|power))"
    r"|" + _THE_TRADE_AGAIN +
    r")", re.IGNORECASE)
# Nothing of its own: "($52M)", ", " before "so", "even" before "once", "unsurprisingly,".
_NO_CLAUSE_RE = re.compile(r"(?:[^A-Za-z]|\b(?:[A-Za-z]{1,2}|even|also|just|then|now|[A-Za-z]+ly)\b|\d[A-Za-z]{1,2}\b)*$")
_THEIR_MIND_RE = re.compile(
    r"\b(?:their|(?:management|leadership|leaders)['’]s?)\s+(?:own\s+)?(?:\w+\s+)?" + _MIND +
    r"|\b" + _MIND + r"\s+at\s+the\s+top\b(?!\s+of)", re.IGNORECASE)
_A_MIND_RE = re.compile(                                  # never "skepticism among hedge funds"
    r"(?<!investor )(?<!market )(?<!shareholder )(?<!consumer )(?<!customer )\b" + _MIND +
    r"(?!\s+(?:among|across|from|towards?)\s+(?!(?:the\s+)?(?:\w+\s+)?(?:" + _ITS_PEOPLE + r"|people|those)))", re.IGNORECASE)
# "… while the shares fell 30%, on fears of a slowdown": the mood of the clause before it.
_OPENS_ON_RE = re.compile(r"\W*(?:on|in|at|under|by|from|with)\b", re.IGNORECASE)
_BOTH_READ_RE = re.compile(
    r"\b(?:both|together|suggest|signal|reflect|indicate|imply|hint|point\s+to)\b", re.IGNORECASE)
# A critical factor's title may name the topic ("Insider Confidence"), never the answer ("Low …").
_TITLE_TOPIC_RE = re.compile(r"\b(?:own|stake|holding|align)", re.IGNORECASE)
_TITLE_MIND_RE = re.compile(r"\b" + _MIND, re.IGNORECASE)
_TITLE_ANSWER_RE = re.compile(
    r"\b(?:loss|lost|losing|lack\w*|no|low|weak\w*|fading|waning|eroding|shaken|signal\w*|show\w*|suggest\w*"
    r"|reveal\w*|rais\w+|high|strong|growing|rising|falling|reversal|deficit|crisis|collapse)\b", re.IGNORECASE)
# Said of nobody but the people who trade.
_ONLY_OF_TRADERS_RE = re.compile(
    r"skin\s+in\s+the\s+game|vot\w+\s+with|10b5|profit[- ]taking|estate|(?:money|chips)\s+off|personal|tax[- ]",
    re.IGNORECASE)
# What selling may do to the price is no reason for it: "insider selling could weigh on the shares".
_EFFECT_RE = re.compile(
    r"(?:may|might|could|would)\s+(?:\w+\s+)?(?:weigh|press|hurt|drag|push|depress|limit|cap|add|put|lead|caus|draw|trigger"
    r"|continu|resum|rise|fall|slow|increas|follow|matter|chang)\w*", re.IGNORECASE)
_OWN_HEAD_RE = re.compile(r"\b(?!" + _SIGN_NOUN + r")[\w'’-]+\s+(?:that|which|who)\s+$", re.IGNORECASE)
# Words that read a mind only beside a trade; anywhere else they are about the business.
_MOOD_BESIDE_A_TRADE_RE = re.compile(
    r"\b(?:fear(?:s|ing|ful)?|anticipat(?:es?|ing)|brac(?:es?|ed|ing)\s+for|wary|wariness|nervous\w*|uneas\w+"
    r"|gloom\w*|(?<!market )(?<!investor )skeptic\w*|spooked|pleased\s+with|reluctan\w+|betray\w*|endors\w+"
    r"|no\s+surprise"
    r"|(?:un)?impressed|cold\s+feet|brighter\s+days|hedg(?:es?|ing)\s+against|too\s+(?:expensive|rich)"
    r"|(?:waning|fading|little|strong|healthy|growing|weak|shrinking)\s+appetite|holding\s+their\s+breath"
    r"|head\w*\s+for\s+the\s+(?:doors?|exits?)"
    r"|part\s+of\s+(?:an?|their)\s+(?:[\w'-]+\s+){0,3}?(?:plans?|programs?)"
    r"|(?:have|has|had)\s+(?:\w+\s+)?(?:grown|turned|become)\s+(?:\w+\s+)?(?:" + _STATE + r"))\b", re.IGNORECASE)
# `_joint_verdict_end`: who such a verdict never names …
_SPEAKS_OF_THE_PEOPLE_RE = re.compile(
    r"\b(?:insiders?|executives?|directors?|officers?|manage(?:rs?|ment)|leaders?(?:hip)?|teams?|board(?:room)?"
    r"|founders?|c[ef]os?|c-suite|chiefs?|chair\w*|people|some(?:one|body)|any(?:one|body)|no(?:body|\s+one)|whos?e?"
    r"|top(?![- ]line)|they|their|them|sellers?|smart\s+money"
    r"|those\s+(?:who|with|in|at|closest|running|inside|selling|holding)|internal(?:ly)?"
    # … nor their trade once more: "…, and the sales likely reflect that"
    r"|(?:the|these|those|such)\s+(?:sales|selling|trades|purchases|buying)(?!\s+(?:growth|volumes?|outlook|mix|trend|cycle))"
    r"|cash\w*\s+(?:in|out)"
    # … nor that the two belong together, or that something is kept from the reader
    r"|the\s+same|linked|connected|undisclosed|hidden|fraud\w*|cover-?up|inside\s+the\s+(?:company|business)"
    r"|commitment|exodus|bad\s+news|behind\s+(?:the\s+scenes|closed\s+doors)|(?:from|on)\s+the\s+inside|priorit\w+|known\s+to"
    r"|too\s+good\s+to|filings\s+do\s+not|shared\s+with|before\s+the\s+market"
    r"|than\s+(?:(?:was\s+|has\s+been\s+)?(?:disclosed|reported|guided|admitted|announced)(?=\W*(?:$|and\b))"
    r"|(?:the\s+(?:company|guidance|filings?|press\s+releases?)|management|investors)\s+(?:has\s+)?"
    r"(?:says?|said|admits?|admitted|shows?|claims?|lets?|are)))\b"
    r"|\b(?!caution)" + _MIND, re.IGNORECASE)
# … what it names at once, before any "of", "about" or verb: the stock ("a thin margin of safety", "that the
# shares are not cheap"), never a feeling about it ("reservations about the valuation") …
_NAMES_THE_STOCK_RE = re.compile(
    r"(?:\s+(?:signal|suggest|indicate|mean|imply|show))?(?:\s+(?:that|at))?"
    r"(?:\s+the\s+(?:company|business)\s+(?:has|is|needs?|faces|carries|may\s+(?:be|need|face)))?(?:\s+(?!(?:about|over|of|on|in|for|from|with|at|to|between|into|after|before|that|which|who|is|are|was|were"
    r"|has|have|had|will|would|may|might|could|should|can|must|not|expect\w*|agree\w*|doubt\w*|want\w*|sees?|knows?|thinks?"
    r"|believ\w*|feels?)\b)\S+){0,5}?"
    r"\s+(?:stocks?|shares|share\s+(?:price|count)|market\s+(?:\w+\s+)?(?:pays|prices|expects)|pric\w+|valu\w+|multiples?"
    r"|premiums?|discounts?|bargains?|upside|downside|margins?|gains|room|cushion|risk\w*|caution|cautious|patience|wait\w*|entry"
    r"|fit|profile|setup|story|growth|earnings|revenues?|orders?|demand|supply|expectations|returns?|rerating|balance\s+sheet"
    r"|dividends?|buybacks?|dilution|capital|quality|quarters?|half|stretch|year|20\d\d|debate|tight|costs?|deal|build-?up"
    r"|cycl\w+|refinancing|los(?:e|ing)\s+(?:market\s+)?share|warnings?|execution|position\s+size|ride|volatil\w+|pullback|correction|outlook|leverage|debt|cash|range-bound|rall(?:y|ies)|reward"
    r"|investors\s+(?:already|should|may|might|must|need|pay)|(?:owners|holders)\s+(?:are\s+)?(?:bear|carry|pay)\w*"
    r"|little\s+can\s+go\s+wrong|(?:much|most)\s+of\s+it\s+is\s+already\s+in\s+the\s+price|it\s+is\s+(?:no|not\s+a)\s+bargain"
    r"|company\s+that\s+does\s+not\s+meet|(?:late|early)\s+in\s+(?:its|the)\s+cycle)\b",
    re.IGNORECASE)
# … and what it rests on besides the trade: "a 48x multiple", "slowing orders", "$3.1B of debt".
_FACT = (
    r"(?:multiples?|valuations?|prices?|premiums?|discounts?|p/[es]|price-to-[a-z-]+|(?:ev/)?ebitda|yields?|ratios?|margins?|growth|slowdown|debt|loans?"
    r"|leverage|liquidity|cash|flows?|burn|capex|(?:capital\s+)?intensity|spending|investments?|inventor(?:y|ies)|receivables"
    r"|dilution|issuance|payouts?|ro(?:e|ic)|beta|goodwill|same-store\s+sales|end\s+markets?|(?:export\s+)?controls|antitrust\s+case"
    r"|dividends?|buybacks?|concentration|orders|order\s+books?|bookings|backlogs?|guidance|outlook|forecasts?|demand|supply"
    r"|volumes?|traffic|utilization|revenues?|earnings|results|profits?|profitability|losses|costs?|inflation|rates?|moats?"
    r"|franchise|competition|competitors|rivals|customers?|contracts?|churn|patents?|cliff|lawsuits?|delays?|limits?|curbs"
    r"|tariffs?|overhang|exposure|reliance|dependence|risks?|uncertainty|volatility|cyclicality|cycle|headwinds?"
    r"|short\s+(?:interest|positions?)|share\s+(?:counts?|base)|quality|fundamentals|loads?|burdens?|returns|expectations"
    r"|estimates|downgrades?|runway|rally|run(?:-?up)?|climb|gains?|trends?|(?:margin|pricing|cost|competitive)\s+(?:pressure|compression"
    r"|erosion)|pricing(?:\s+power)?|balance\s+sheet|stock(?:-based)?\s+compensation|stock\s+pay"
    r"|institutional\s+(?:trimming|selling|outflows|exits)|(?:guidance|dividend|price)\s+cuts?|hits?)")
_OF_A_FACT = (
    r"(?:stretched|deep(?:er)?|credit|rich(?:er)?|full(?:er)?|high(?:er)?|low(?:er)?|elevated|heavy|heavier|lofty|premium|thin(?:ner|ning)?"
    r"|weak(?:er|ening)?|slow(?:er|ing)?|soft(?:er|ening)?|rising|falling|sliding|shrinking|declining|decelerating"
    r"|deteriorating|dilutive|widening|narrow(?:er|ing)?|mounting|growing|fading|slipping|strong(?:er)?|solid|robust|record|improving"
    r"|expanding|healthy|wide(?:r)?|durable|sturdy|cheap|attractive|undemanding|reasonable|accelerating|stable|recurring"
    r"|better|clean|ample|great|good|bad|poor|tight(?:er)?|expiring|pending|cyclical|peak(?:-cycle)?|new|fresh|steady|persistent"
    r"|ongoing|continued|negative|free|net|gross|operating|short|share|stock|forward|trailing|current|recent|regulatory"
    r"|execution|customer|supplier|subscriber|sector|product|export|patent|tariff|per-share|interest|aggressive|ambitious"
    r"|steep|demanding|excessive|limited|modest|flat|uneven|volatile|large(?:st)?|big(?:gest)?|key|major|significant"
    r"|substantial|sizable|considerable|serious|already|very|fairly|quite|debt-to-equity|price-to-[a-z-]+|ev/\w+"
    # the line of business: never a word that is a verb too ("tariffs fuel inflation"), but for "cloud"
    r"|cloud|services|software|hardware|chip|semiconductor|gpu|ai|memory|storage|networking|data[- ]?center|foundry|wafer"
    r"|advertising|ads?|subscription|enterprise|consumer|retail|online|e-commerce|gaming|streaming|iphone|pc|smartphone"
    r"|housing|auto|truck|freight|airline|leisure|restaurant|grocery|apparel|luxury|oil|gas|energy|solar|nuclear|copper"
    r"|steel|commodity|materials?|equipment|component|labor|wage|drug|vaccine|device|hospital|insurance|deposit|mortgage"
    r"|commercial|industrial|defense|aerospace|government|federal|china|chinese|european|international|domestic|overseas"
    r"|us|u\.s\.|holiday|seasonal|organic|core"
    r"|near-term|long-term|\w+-digit|[$€£~]?\d[\w.,%/-]*)")
_RESTS_ON_RE = re.compile(
    r"\W*(?:(?:the\s+|an?\s+)?(?:combination|mix|pairing)\s+of\s+)?"
    r"(?:(?:both|an?|the|its|this|these|such|no|(?:stock|company)['’]s)\s+){0,2}"
    r"(?:(?:" + _OF_A_FACT + r"|missed|lost|delayed)\s+)?"
    r"(?:(?:jump|rise|increase|drop|decline|fall|cut|slowdown|lack|loss|hit)\s+(?:in|of|to)\s+(?:(?:an?|the|its)\s+)?)?"
    r"(?:(?:" + _OF_A_FACT + r"|" + _FACT + r")\s+){0,6}" + _FACT + r"\b"
    r"(?:\s+(?:of|at|in|on|to|near|above|below|over|from|for|against|around|per)\s+[\w'’%$.,/-]+(?:\s+[\w'’%$.,/-]+){0,4})?"
    r"\W*$", re.IGNORECASE)
# The trade as an item of its own: "heavy insider selling", "$17.6M of insider sales in 2026", never
# "(the size and) timing of the insider sales" or "insider selling that may reflect weaker orders".
_THE_TRADE_ITSELF_RE = re.compile(
    r"\W*(?:(?:the|these|this|those|such|its|all|both|some|any|no|zero)\s+){0,2}(?:(?:lack|absence)\s+of\s+)?"
    r"(?:(?:" + _OF_A_FACT + r"|open[- ]market|repeated|frequent|consistent|sustained)\s+){0,4}(?:(?:of|in)\s+)?"
    r"(?:(?:the|net|recent)\s+)?(?:(?:insiders?|executives?|directors?|officers?|management|leadership)['’]?s?\s+"
    r"(?:open[- ]market\s+|share\s+|stock\s+)?(?:sales?|selling|sells|buying|buys|purchases?|trad(?:es?|ing)|transactions?|activity)"
    r"|(?:sales?|selling|buying|purchases?)\s+(?:by|from)\s+(?:the\s+)?(?:insiders|executives|directors|officers))"
    r"(?:\s+(?:of|at|in|on|over|since|during|from|by|worth|totaling|across|and|the|this|last|past|record|file|shares?|stock"
    r"|(?:quarter|year|month|week)s?|first|second|third|fourth|half|spring|summer|autumn|fall|winter|january|february|march|april"
    r"|may|june|july|august|september|october|november|december|one|two|three|four|five|six|[$€£]?\d[\w.,%$-]*))*\W*$", re.IGNORECASE)
_NOTHING_NEW_RE = re.compile(
    r"\W*(?:(?:(?:taken|considered|viewed)\s+)?together|both|all|also|(?:(?:at|worth|totaling)\s+)?[$€£]?\d[\w.,%$-]*(?:\s+\w+)?"
    r"|(?:\d+|no|zero)\s+(?:buys?|sells?|sales?|purchases?)(?:\s+(?:vs\.?|versus|against)\s+(?:\d+|no|zero)\s+\w+)?)\W*$",
    re.IGNORECASE)
_WORDS_RE = re.compile(r"[A-Za-z]{3}")
_RAISES_DOUBT_RE = re.compile(r"rais|cast", re.IGNORECASE)
_TWO_CLAUSES = ("and", "while", "as", "even as", "but", "yet", "though", "although", "whereas")
_A_BURDEN_RE = re.compile(
    r"\b(?:share\s+count|dilut\w+|debt|leverage|multiple|times\s+(?:earnings|sales)|short\s+interest|burn\w*|slow\w+|fell|fall\w*"
    r"|declin\w+|drop\w*|weak\w*|shr[iau]nk\w*|thin\w*)\b", re.IGNORECASE)
_A_SIGN_RE = re.compile(r"(?:an?|another|one|the)\s+(?:[\w-]+\s+)?sign\s", re.IGNORECASE)
_DOUBT_OR_SIGN_RE = re.compile(_RAISES_DOUBT_RE.pattern + r"|" + _A_SIGN_RE.pattern, re.IGNORECASE)
# "Insider sales of $17.6M contrast with a backlog of $2.7B, [a sign of] healthy demand": of the backlog.
# So is "insider selling pairs with a rising share count, which [raises concerns about] dilution".
_BEHIND_A_FACT_RE = re.compile(
    r"\b(?:with|amid|alongside)\s+(?:(?:an?|the|its)\s+)?(?:(?:" + _OF_A_FACT + r"|" + _FACT + r")\s+){0,4}" + _FACT +
    r"(?:\s+of\s+[$€£]?\d[\w.,%]*)?[,;:–—]\s*(?:which\s+)?$", re.IGNORECASE)
# A clause of its own, whose verb is a noun too: "high debt limits investment", "customers delay orders",
# "the multiple contracts" (and insider selling suggests …).
_ITS_OWN_VERB_RE = re.compile(
    r"\b[a-z-]+(?<!s)s\s+(?:limit|delay|curb|climb|discount|demand|burden|gain|cost|risk|cut|hit|cloud)\b"
    r"|\b[a-z-]+[^\Ws]\s+(?:limits|curbs|delays|burdens|discounts|contracts|costs|climbs|gains|risks|cuts|hits)\s+"
    r"(?:(?:an?|the|its)\s+)?(?:" + _OF_A_FACT + r"|" + _FACT + r")\b"
    r"|\b(?:multiple|margin|revenue|demand|backlog)\s+contracts\s*$", re.IGNORECASE)
_SELLING_RE = re.compile(r"\b(?:selling|buying|trading|activity)\b", re.IGNORECASE)
_SAYS_RE = re.compile(r"(?:suggest|indicate|signal|point|hint|look|appear|seem|reflect|raise|cast|implie)s\b", re.IGNORECASE)
_TAKEN_AS_ONE_RE = re.compile(r"\b(?:combination|mix|pairing)\s+of\b", re.IGNORECASE)
# "…, likely tied to a weaker outlook, suggest": the guess is an aside about the trade, no verb.
_GUESSES_ASIDE_RE = re.compile(
    r"likely|probabl|presumabl|perhaps|possibl|evidently|apparent|seeming|surely|no\s|naturally|typically|usually|often|all\s"
    r"|judging|clearly", re.IGNORECASE)
_JOINED_RE = re.compile(r"\b(?:and|alongside|plus|with)\b", re.IGNORECASE)
_SUBJECT_PART_RE = re.compile(                           # one group, so that the split keeps what stands between
    r"(,(?!\d)|[()]|\s+and\s|\b(?:alongside|plus|(?:combined|coupled|paired|together|along)\s+with)\b"
    r"|\b(?:together|both|all)\b(?=\s*$))", re.IGNORECASE)
_JOINT_REACH = 12  # clause marks such a sentence may span; more is a model stuck in a loop
_JOINT_CHARS = 400  # and characters before its verb
_SUGGESTS_CAUTION_RE = re.compile(r"(?:suggest|point)\w*\s.*caution$", re.IGNORECASE)
_MAX_READING_CHARS = 4000  # every field is capped at a few dozen words; more is a model stuck in a loop
_NEUTRAL_INSIDER_WATCH = "Follow new Form 4 filings for insider purchases and sales."
_NO_INSIDER_TRADES = "No insider bought or sold shares on the open market in the last 12 months."


# A clause about the people or their trade: "while leadership …", "as confidence fades", "while the pace …".
# Never "the pace of cloud growth", "while sales may slow".
_OF_THE_TRADERS_RE = re.compile(
    r"\W*(?:the\s+)?" + _ITS_PEOPLE + r"|\W*(?:they|those|sellers?)\b"
    r"|\W*(?:\w+ing\s+)?(?:conviction|confidence|faith|belief|doubts?|caution)\b"
    r"|\W*(?:the|this|that|these|those|such|its|their|an?|insider|net)\s+(?:(?:insider|one[- ](?:way|sided)|heavy|steady|net|sheer|recent"
    r"|selling|buying|trading)\s+){0,2}(?:pace|patterns?|flows?|timing|size|scale|scope|imbalance|activity|skew|tilt|direction|cluster"
    r"|selling|buying|sales|purchases|trades)\b(?!\s+(?:growth|multiple|mix|outlook|forecast|guidance)"
    r"|\s+of\s+(?!(?:(?:the|these|those|all|insider|recent)\s+)*(?:insider|sales?\b|sell|buy|purchase|trade|transaction)))", re.IGNORECASE)
_SAYS_OR_MAY_RE = re.compile(
    r"(?:suggest|signal|point|hint|look|appear|seem|reflect|indicat|impl|rais|cast|read|speak|tend|may|might|could|would)",
    re.IGNORECASE)
_MODAL_RE = re.compile(r"(?:may|might|could|would)\b", re.IGNORECASE)
# A verb with its subject in front: "orders slowed", never "the Fed" or "(for) increased competition".
_A_VERB_RE = re.compile(
    r"\b(?!(?:the|an?|its|their|this|that|these|those|for|from|of|in|on|at|by|with|to|and|or|no|some|any|more|most|less|very"
    r"|over|under|about|through|across|into|than|as)\b)[\w%]+\s+(?:[a-z]{2,}ed|led|held|hit|slid|sank|lost|won|beat|kept|ran|went|cut|paid"
    r"|(?:fall|slow|rise|drop|shrink|weaken|climb|cool|slide|soften|improve|lag|mount|fade|grow|decline|narrow|widen)s?|"
    + _FULL_SENTENCE_RE.pattern + r")\b", re.IGNORECASE)


def _tells_an_insider_trade(text: Any) -> bool:
    return isinstance(text, str) and bool(_WHO_TRADED_RE.search(text) and _INSIDER_TRADE_RE.search(text))


def _speaks_of_the_trade(text: str, after_trade: bool = False) -> Callable[..., bool]:
    """Tells of a hit in ``text`` whether it speaks of an insider's trade: in the trade's own clause, or in
    one that hangs on it. ``after_trade``: the sentence before told one, and this one points back to it."""
    marks = list(_CLAUSE_END_RE.finditer(text))
    starts = [0, *(m.end() for m in marks)]
    clauses = [text[a:b] for a, b in zip(starts, [*(m.start() for m in marks), len(text)])]
    trades = [_COUNTED_TRADE_RE.search(clause) for clause in clauses]
    speaks: List[bool] = []
    told = False
    # "Insider selling, most of it after earnings, points to …", "Insider sales as orders slowed suggest …":
    # the sentence opens on the trade and nothing else, so the verb behind the asides is said of it.
    verbless = _THE_TRADE_ITSELF_RE.match(clauses[0]) is not None
    aside = False
    own_subject: List[int] = []                          # "…, while the 48x multiple looks stretched"
    for n, clause in enumerate(clauses):
        before = marks[n - 1].group().strip().lower() if n else "."
        spoke = speaks[-1] if n else after_trade
        hangs = _NO_CLAUSE_RE.match(clause) or _HANGS_ON_RE.match(clause)
        its_verb = False
        if n and verbless:
            closed = before == ")" or (before == "," and aside)
            if _WORDS_RE.search(clause) is None:
                aside = aside and not closed             # "(35 sales) and …", ", 35 in all, and …"
            elif closed:
                its_verb, verbless = True, False
            elif before in (",", "("):
                aside = True
            elif before in (".", "!", "?", ";", ":", "but", "yet", "so") or (before == "and" and not aside):
                verbless = False
            else:                                        # "after earnings suggests …", "(35 sells and $17.6M)"
                its_verb = not aside
                if before in _TWO_CLAUSES + ("when",) and _OF_THE_TRADERS_RE.match(clause) is None:
                    own_subject.append(n)
        if trades[n] or its_verb:
            speaks.append(True)
        elif before in (".", "!", "?", ";"):
            # "Fearing a slowdown, insiders sold": it waits for its subject.
            waits = hangs and trades[n + 1:n + 2] and trades[n + 1] and marks[n].group() == ","
            speaks.append(bool(waits or (spoke and hangs and _REFERS_BACK_RE.match(clause))))
        else:
            # "Insider sales and buybacks both look routine": two subjects, one verb.
            joined = (before == "and" and not _FULL_SENTENCE_RE.search(clauses[n - 1])
                      and _BOTH_READ_RE.search(clause))
            speaks.append(bool(spoke and (hangs or joined or before in ("amid", "despite", "alongside")))
                          or (told and bool(_THEIR_MIND_RE.search(clause) or (
                              hangs and _OPENS_ON_RE.match(clause) is None and _A_MIND_RE.search(clause)))))
        told = told or bool(trades[n])

    def tied(hit: "re.Match[str]", words: int = 3) -> bool:
        n = bisect_right(starts, hit.start()) - 1
        if _ONLY_OF_TRADERS_RE.match(hit.group()):
            return True
        # "Insider sales as orders slowed suggest …": only its second verb is the sentence's
        if n in own_subject and trades[n] is None and not (
                _SAYS_OR_MAY_RE.match(hit.group()) and _A_VERB_RE.search(text, starts[n], hit.start())):
            return False
        if n - 1 in own_subject and marks[n - 1].group() == "and" and trades[n] is None and _MODAL_RE.match(hit.group()):
            return False                                 # "…, while growth is slowing and could stall"
        if not speaks[n] or _EFFECT_RE.match(text, hit.start()) or (
                _OWN_HEAD_RE.search(text, max(0, hit.start() - 60), hit.start())):
            return False
        # "A buyback plan designed to shrink the float sits beside 5 insider purchases."
        between = text[hit.end():starts[n] + trades[n].start()] if trades[n] else ""
        return len(between) < 200 and len(between.split()) <= words

    return tied


def _insider_reading(text: Any, insider: Any, after_trade: bool = False) -> Optional["re.Match[str]"]:
    """The reason or state of mind ``text`` gives to a trade it calls an insider's. ``after_trade``:
    the sentence before it told one, so "This likely reflects …" speaks of that trade."""
    if not isinstance(text, str) or len(text) > _MAX_READING_CHARS:
        return None
    after_trade = after_trade and _REFERS_BACK_RE.match(text) is not None
    if not after_trade and not _tells_an_insider_trade(text):
        return None
    tied = _speaks_of_the_trade(text, after_trade)
    return _trade_reason_hit(text, insider, tied) or next(
        (hit for hit in _MOOD_BESIDE_A_TRADE_RE.finditer(text) if tied(hit, 8)), None)


_A_STUB_RE = re.compile(r",?\s+(?:while|although|though|whereas|as|when)(?:\s+[a-z][\w-]*){1,6}$", re.IGNORECASE)


def _told_without_the_reading(text: str, insider: Any, kind: str) -> Optional[str]:
    """``text`` up to the words that read a trade, or None when that part does not stand alone: a
    "bullet" needs a figure, a "sentence" a verb as well, a "watch" line neither."""
    hit = _insider_reading(text, insider)
    if hit is None:
        return text
    stop = "." if text.rstrip().endswith(".") else ""
    readings = [reading.span() for reading in _TRADE_REASON_RE.finditer(text)]
    clause_ends = [m for m in _CLAUSE_END_RE.finditer(text) if m.end() <= hit.start()]
    for cut in reversed(list(_READING_STARTS_RE.finditer(text))[-8:]):
        at_a_reading = any(start < cut.end() and cut.start() < end for start, end in readings)
        if not at_a_reading:
            # "… after the company [raised] guidance, a sign of X", "300 basis [points]": a fact, whole
            cut = next((m for m in reversed(clause_ends) if m.start() >= cut.end()), cut)
        before = text[:cut.start()]
        link = _BEHIND_ITS_LINK_RE.search(before)
        if link and (link[1].startswith(",") or _FULL_SENTENCE_RE.search(link[1]) is None):
            before = before[:link.start(1)]
        head = _DANGLING_RE.sub("", before.rstrip(" ,;:–—-")).rstrip(" ,;:–—-")
        loose = _LOOSE_END_RE.search(head)               # "…, a [signal of doubt]"; never "…, no purchases"
        if loose and (loose["bare"] or _INSIDER_TRADE_RE.search(loose.group()) is None):
            head = head[:loose.start()]
        back = _POINTS_BACK_AT_THE_END_RE.search(head)
        if back and (back["behind_a_stop"] or kind != "sentence") and _FULL_SENTENCE_RE.search(back["rest"]) is None:
            head = head[:back.start()].rstrip(" ,;:–—-")  # a sentence's own ", and this" is an aside, below
        if head.count("(") > head.count(")"):            # "… over the last year (35 sales[, signaling X])"
            head = head[:head.rindex("(")].rstrip(" ,;:–—-")
        broken = _BREAKS_OFF_RE.search(head) is not None
        stands = not broken and bool(cut.group() == "," or _ITS_LINK_RE.search(before) or (
            _HANGS_BEHIND_RE.match(cut.group()) and _SET_OFF_RE.search(before)))
        stub = _A_STUB_RE.search(head) if kind == "bullet" and not stands else None
        if stub and _A_VERB_RE.search(stub.group()) is None:
            head = head[:stub.start()]                   # "35 insider sales, while the pace [suggests X]"
        verb = _FULL_SENTENCE_RE.search(head)
        aside = max((m for m in _SUBORDINATE_RE.finditer(head) if m.group().strip(", ").lower() not in ("and", "but", "yet")
                     or (verb and verb.end() <= m.start())), key=lambda m: m.start(), default=None)
        # "…, while the board raised the dividend[, signaling X]": behind a comma the clause has its verb, if one
        # `_FULL_SENTENCE_RE` does not know. In "A guidance cut and insider sales [suggest X]" there is none.
        if kind == "sentence" and aside and (broken or (_FULL_SENTENCE_RE.search(head, aside.end()) is None and not (
                stands and _A_VERB_RE.search(head, aside.end())))):
            # "…, though insider selling [suggests caution]" has lost its verb: the aside goes. Never one of
            # two sides ("2 purchases, but 35 sales") nor the last item of a list ("a 48x multiple, slowing
            # growth, and 35 insider sales"): with ", signaling …" cut they stay whole, without their verb
            # two sides are told by the table's counts.
            listed = aside.group().strip(", ").lower() in ("and", "but", "yet")
            if (stands and listed) or (
                    _tells_an_insider_trade(head[:aside.start()]) and _INSIDER_TRADE_RE.search(head, aside.end())):
                complete = stands
            else:
                head = head[:aside.start()].rstrip(" ,;:–—-")
                complete = len(head.split()) >= 3 and (  # never "Insider selling, most of it."
                    _INSIDER_TRADE_RE.search(head) is None or _FULL_SENTENCE_RE.search(head) is not None)
        else:
            # "While revenue grew 21%, 35 insider sales [suggest …]": the verb before the comma is the aside's.
            main = head.find(",") + 1 if not stands and _OPENS_ASIDE_RE.match(head) else 0
            complete = not broken and len(head.split()) >= 5 and (
                kind == "watch" or any(ch.isdigit() for ch in head)) and (
                kind != "sentence" or _FULL_SENTENCE_RE.search(head, main) is not None)
        # A fact's word never cuts behind the first reading: "… suggest downside the filings do [not show]".
        if complete and (at_a_reading or len(head) < hit.end()) and _insider_reading(head, insider) is None:
            return head if head.endswith(".") else head + stop
    return None


def _insider_counts_text(insider: Any) -> str:
    """The table in one sentence: "6 insiders made 35 sales ($17.6M) in the last 12 months, and none
    bought on the open market." "" when it was not loaded or holds no trade."""
    if not isinstance(insider, dict) or insider.get("unavailable"):
        return ""
    told: Dict[str, str] = {}
    people: Dict[str, int] = {}
    for row in insider.get("transactions") or []:
        side = str(row.get("type") or "").lower() if isinstance(row, dict) else ""
        count = _num_or_none_np(row.get("count")) if side in ("buys", "sells") else None
        if not count or count < 1:
            continue
        noun = {"buys": "purchase", "sells": "sale"}[side] + ("" if count == 1 else "s")
        value = str(row.get("value") or "").replace("~", "about ")
        told[side] = f"{count:,.0f} {noun}" + (f" ({value})" if re.search(r"\$\d", value) else "")
        who = row.get("people")
        if isinstance(who, int) and not isinstance(who, bool) and who > 0:
            people[side] = who
    if not told:
        return ""
    if len(told) == 2:
        return f"Insiders made {told['sells']} and {told['buys']} in the last 12 months."
    (side, trades), = told.items()
    who = people.get(side)
    actor = "Insiders" if who is None else f"{who:,} insider{'' if who == 1 else 's'}"
    other = "bought" if side == "sells" else "sold"
    return f"{actor} made {trades} in the last 12 months, and none {other} on the open market."


def _insiders_were_net(insider: Any, side: str) -> bool:
    """The card's own net side, in dollars: 2 purchases beside 35 sales argue for no bull case."""
    other, sentiment = {"buys": ("sells", "positive"), "sells": ("buys", "negative")}[side]
    return isinstance(insider, dict) and not _nobody_traded(insider, side) and (
        _nobody_traded(insider, other) or insider.get("sentiment") == sentiment)


def _points_without_a_reading(
    points: List[str], insider: Any, side: str, ticker: Any = None,
) -> List[str]:
    """Bull ("buys") or bear ("sells") points, none reading an insider's trade: the fact in front
    of the reading stays, else the table's counts take its place where they argue for that side
    and no other point tells them, else the point goes. A side is never emptied."""
    read = [_insider_reading(point, insider) for point in points]
    if not any(read):
        return points
    kept = [
        point if hit is None else _told_without_the_reading(point, insider, "bullet")
        for point, hit in zip(points, read)
    ]
    # "227 sells vs 0 buys: Signals lack of insider confidence" named the insiders in what went.
    kept = [point and ensure_insider_label(point) for point in kept]
    told = any(_tells_an_insider_trade(point) for point in kept)
    counts = _insider_counts_text(insider)
    out: List[str] = []
    for point in kept:
        if point is None and not told and counts and _insiders_were_net(insider, side):
            point, told = counts, True
        if point:
            out.append(point)
    logger.warning(
        "[insider-guard] thesis %s: %d point(s) corrected: ticker=%s found=%s", side,
        sum(hit is not None for hit in read), ticker, [hit.group() for hit in read if hit],
    )
    return out or ([counts] if counts else points)


def _prose_without_a_reading(text: Any, insider: Any, ticker: Any = None, what: str = "") -> Any:
    """The same for whole sentences (the summary, a critical factor)."""
    if not isinstance(text, str):
        return text
    kept: List[Optional[str]] = []
    found: List[str] = []
    start = 0
    after_trade = False
    for end in [*_sentence_ends(text), len(text)]:
        sentence, start = text[start:end].strip(), end
        if not sentence:
            continue
        hit = _insider_reading(sentence, insider, after_trade)
        tells = _tells_an_insider_trade(sentence)
        after_trade = tells or (after_trade and bool(
            _REFERS_BACK_RE.match(sentence) or _COUNTED_TRADE_RE.search(sentence)))    # "None bought."
        if hit is not None:
            found.append(hit.group())
            sentence = _told_without_the_reading(sentence, insider, "sentence") if tells else None
        kept.append(sentence)
    if not found:
        return text
    told = any(_tells_an_insider_trade(s) for s in kept)
    counts = "" if told else (_insider_counts_text(insider) or (
        _NO_INSIDER_TRADES if _nobody_traded(insider, "buys") and _nobody_traded(insider, "sells") else ""))
    out: List[str] = []
    for sentence in kept:
        if sentence is None:
            sentence, counts = counts, ""
        if sentence:
            out.append(sentence)
    logger.warning("[insider-guard] %s corrected: ticker=%s found=%s", what, ticker, found)
    return " ".join(out) or text


def _title_answers(title: Any, insider: Any) -> bool:
    """True for a title that says what insiders think, not only that the factor is about them."""
    if not isinstance(title, str) or not _WHO_TRADED_RE.search(title) or _TITLE_TOPIC_RE.search(title):
        return False
    hit = _insider_reading(title, insider)
    topic = hit is None or (hit.re is _TRADE_REASON_RE and hit["good"])
    return not topic or bool(_TITLE_MIND_RE.search(title) and _TITLE_ANSWER_RE.search(title))


def _gate_thesis_readings(report: Dict[str, Any], ticker: str) -> None:
    """Every way out of the thesis synthesis, a kept Stage A thesis included."""
    try:
        thesis = report.get("core_thesis")
        for name, side in (("bull_case", "buys"), ("bear_case", "sells")):
            points = thesis.get(name) if isinstance(thesis, dict) else None
            if isinstance(points, list) and all(isinstance(p, str) for p in points):
                thesis[name] = _points_without_a_reading(points, report.get("insider_data"), side, ticker)
    except Exception as e:  # noqa: BLE001 — a filter must never cost the report its thesis
        logger.warning("[insider-guard] %s: thesis kept as it was (%s: %s)", ticker, type(e).__name__, e)


def _gate_factor_readings(report: Dict[str, Any], ticker: str) -> None:
    """Every way out of the critical-factors synthesis, kept Stage A/B factors included."""
    try:
        insider = report.get("insider_data")
        for factor in report.get("critical_factors") or []:
            if not isinstance(factor, dict):
                continue
            if isinstance(factor.get("description"), str):
                told = factor["description"]
                factor["description"] = left = _prose_without_a_reading(told, insider, ticker, "critical factor")
                if left != told and not _tells_an_insider_trade(left) and _WHO_TRADED_RE.search(str(factor.get("title"))):
                    # A card called "Insider Selling" that is left with "Results are strong."
                    factor["description"] = f"{left} {_insider_counts_text(insider)}".strip()
            if _title_answers(factor.get("title"), insider):
                logger.warning(
                    "[insider-guard] critical-factor title corrected: ticker=%s title=%r", ticker, factor["title"])
                factor["title"] = "Insider Activity"
            hit = _insider_reading(factor.get("watch"), insider)
            if hit is not None:
                logger.warning(
                    "[insider-guard] critical-factor watch corrected: ticker=%s found=%r", ticker, hit.group())
                factor["watch"] = (
                    _told_without_the_reading(factor["watch"], insider, "watch") or _NEUTRAL_INSIDER_WATCH)
    except Exception as e:  # noqa: BLE001 — a filter must never cost the report its factors
        logger.warning("[insider-guard] %s: factors kept as they were (%s: %s)", ticker, type(e).__name__, e)


def guard_insider_headline(text: str, insider: Any, ticker: Optional[str] = None) -> str:
    """The insider headline, or the card's own counts in words when it gives a reason."""
    reason = _trade_reason(text, insider)
    if reason is None:
        return text
    logger.warning("[insider-guard] insider headline replaced: ticker=%s found=%r", ticker, reason)
    return _insider_flow_text(insider, headline=True) or FALLBACK["insider_key_insight"]


def _critical_factor_description_prompt(
    persona: PersonaConfig,
    evidence: str,
    factor: Dict[str, Any],
) -> str:
    title = factor.get("title", "Factor")
    severity = factor.get("severity", "medium")
    return f"""Write the SIGNAL line for this watch item — what's notable about it right now and why it matters — in one tight sentence.

FACTOR: {title}
PRIORITY: {severity}

EVIDENCE:
{evidence}

{_style_block(persona)}
LENGTH: Write 1 sentence, under 20 words.

State the concrete situation (the number or fact) and why it matters. This is the SIGNAL only — do NOT give a verdict or advice; the "what to watch next" is written separately.

Grounding rule — STRICT: any number you cite MUST appear verbatim in the EVIDENCE above. If the figure isn't in the evidence, describe the situation qualitatively — NEVER invent a number."""


def _critical_factor_watch_prompt(
    persona: PersonaConfig,
    evidence: str,
    factor: Dict[str, Any],
) -> str:
    title = factor.get("title", "Factor")
    severity = factor.get("severity", "medium")
    return f"""Write the WATCH line for this item — the forward-looking next step the investor should monitor.

FACTOR: {title}
PRIORITY: {severity}

EVIDENCE:
{evidence}

{_style_block(persona)}
LENGTH: Write 1 sentence, under 20 words. Do NOT begin with the word "Watch" — the UI already prints a "Watch:" label, so lead with the thing to track or another imperative verb (Track / Confirm / Check).

Say specifically WHAT to track and WHEN, and what would confirm improvement or deterioration. Be concrete and time-bound when you can ("next earnings", "the next 10-Q", "Q3 guidance"). Shape examples: "Next earnings — is operating cash flow catching up to capex?"; "Track whether net debt falls as the buildout slows."

If there is genuinely nothing actionable to monitor, write the literal word: NULL"""


def wall_street_has_analyst_coverage(ws: Dict[str, Any]) -> bool:
    """Whether the Wall Street card shows ANY sell-side data — a target, a rating
    distribution, or rating momentum. The same signal `ReportConsensusBar` gates its
    analyst blocks on. False on every ticker while "Analyst Ratings & Price Targets"
    is off the FMP Order Form (`analyst_service` returns zeros, not None)."""
    if not isinstance(ws, dict):
        return False
    if ws.get("target_price"):
        return True
    keys = (
        "analyst_strong_buy", "analyst_buy", "analyst_hold", "analyst_sell",
        "analyst_strong_sell", "momentum_upgrades", "momentum_maintains",
        "momentum_downgrades",
    )
    for key in keys:
        n = ws.get(key)
        if isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0:
            return True
    return False


# The Wall Street Consensus "Insight" — a big-picture synthesis across all three
# sub-sections the user sees in that card: Analyst Price Target, Institutions
# (FMP 13F flow), and Momentum (12-month analyst upgrades/maintains/downgrades).
#
# With NO analyst coverage the card shows only the price chart, the 13F flow and
# (via the vitals) the DCF lens — so the prompt becomes an institutional-flow read
# and never mentions analysts. It used to feed two "no coverage / none published"
# lines plus "pivot the read to institutions", and the model dutifully opened every
# uncovered report with "With no analyst consensus or price targets available…"
# (TestFlight 2026-09-11, research_reports E3) — a sentence about a dataset that
# will never be present.
def _wall_street_insight_prompt(
    persona: PersonaConfig, evidence: str, shell: Dict[str, Any]
) -> str:
    ws = shell.get("wall_street_consensus") or {}
    if not wall_street_has_analyst_coverage(ws):
        return _institutional_flow_insight_prompt(persona, evidence, ws)
    return _covered_wall_street_insight_prompt(persona, evidence, ws)


def _dcf_measured(ws: Dict[str, Any]) -> bool:
    """`valuation_status` defaults to "fair_value" with no DCF behind it; the
    collector marks that with `dcf_measured=False` (absent on older reports, which
    are read as measured — the pre-existing behaviour)."""
    return ws.get("dcf_measured") is not False


# Wording rule for the Caydex Fair Value Estimate (hard rule 4 in
# documents/research/dcf-methodology-v2.md §5): a model estimate, stated as a gap; never a verdict.
_CAYDEX_ESTIMATE_RULE = (
    "Refer to the Caydex Fair Value Estimate only as a model estimate: say the price is N% "
    "below or above the estimate. Never call the stock undervalued, overvalued, cheap or "
    "expensive because of it, never call it a price target, and never suggest buying or selling."
)


def _caydex_estimate_line(ws: Dict[str, Any]) -> Optional[str]:
    """The published Caydex estimate as the card shows it, or None when there is none.

    The percent is computed here (the model is bad at arithmetic) against the card's price."""
    est = ws.get("caydex_fair_value")
    if not isinstance(est, dict) or est.get("status") != "ok":
        return None
    fv, lo, hi = est.get("fair_value"), est.get("range_low"), est.get("range_high")
    price = ws.get("current_price")
    if not all(isinstance(v, (int, float)) and v > 0 for v in (fv, lo, hi, price)):
        return None
    gap = (price / fv - 1) * 100
    where = ("in line with" if abs(gap) < 0.5
             else f"{abs(gap):.0f}% {'below' if gap < 0 else 'above'}")
    return (
        f"Caydex Fair Value Estimate (a DCF model estimate, shown on this card): ${fv:,.2f}, "
        f"range ${lo:,.2f}–${hi:,.2f}; the current price is {where} the estimate"
    )


def _valuation_line_for(ws: Dict[str, Any]) -> str:
    """DCF valuation lens — DISTINCT from the analyst-target upside."""
    caydex = _caydex_estimate_line(ws)
    if caydex:
        return caydex
    val_status = str(ws.get("valuation_status") or "").replace("_", " ")
    disc = ws.get("discount_percent")
    if val_status and _dcf_measured(ws):
        disc_str = (
            f", {disc:.0f}% below DCF fair value"
            if isinstance(disc, (int, float)) and disc else ""
        )
        return (
            f"DCF valuation (model-implied, distinct from the analyst target): "
            f"{val_status}{disc_str}"
        )
    return "DCF valuation: n/a"


# 13F positions are filed up to 45 days after a quarter ends, so the flow always stops before
# the latest news. JPMorgan's two years of selling was tied to a probe headline from that day.
_INSTITUTIONS_TIMING_RULE = (
    "13F flow ends at the last filed quarter, weeks or months ago: never link it to recent "
    "news, and never read it as a reaction to a headline."
)


def _institutions_line_for(ws: Dict[str, Any]) -> str:
    """Institutions (13F net informative flow), as the card labels it."""
    smart = ws.get("hedge_fund_smart_money") or {}
    summ = (smart.get("summary") if isinstance(smart, dict) else None) or {}
    net = _num_or_none_np(summ.get("total_net_flow"))
    if net is not None and round(net, 1) != 0:
        # The direction comes from the figure and the size carries no sign: "-12.2M" beside
        # "net selling" reached readers as "shed negative 12.2M shares" (2026-12-20).
        direction = "buying" if net > 0 else "selling"
        period = summ.get("period_description") or "recent quarters"
        return f"Institutions (13F, {period}): net {direction} of {abs(net):,.1f}M shares"
    return "Institutions (13F): no institutional flow data"


def _institutional_flow_insight_prompt(
    persona: PersonaConfig, evidence: str, ws: Dict[str, Any]
) -> str:
    institutions_line = _institutions_line_for(ws)
    caydex = _caydex_estimate_line(ws)
    # The DCF lens is a model value computed from the report's data; the card does
    # not render it, and when no DCF exists there is nothing to reconcile against.
    # EXCEPT the Caydex estimate, which the card DOES render (below).
    if caydex:
        context_block = (
            f"- {caydex}\n\n{_CAYDEX_ESTIMATE_RULE}\n"
        )
        reconcile = "; then say whether the model estimate agrees or diverges with that positioning"
    elif _dcf_measured(ws) and ws.get("valuation_status"):
        valuation_line = _valuation_line_for(ws).replace(
            " (model-implied, distinct from the analyst target)", " (model-implied)"
        )
        context_block = (
            "\nCONTEXT (a model valuation computed from the report's data — NOT a value on this "
            "card; use it only to judge the positioning, and never as something the user is "
            f"looking at):\n- {valuation_line}\n"
        )
        reconcile = "; then say whether the model valuation agrees or diverges with that positioning"
    else:
        context_block = ""
        reconcile = ""
    return f"""Write the Institutional Flow insight — what institutional (13F) positioning says about this stock.

DISPLAYED VALUES (exactly what the user sees in the card):
- {institutions_line}
{context_block}
EVIDENCE (for catalyst context only — financings, acquisitions, guidance changes):
{evidence}

{_style_block(persona)}
{_length_brief(2, 45)}

Lead with the institutional signal and cite its concrete number (the net shares){reconcile}. If a specific catalyst sits in the evidence (a financing, acquisition, guidance change), name it. {_INSTITUTIONS_TIMING_RULE} Give the {"synthesis" if caydex else "verdict"} that ties them together — do NOT just restate the lines.

{_displayed_values_grounding("DISPLAYED VALUES block")}
The card shows {"the Caydex Fair Value Estimate, " if caydex else ""}the price chart and institutional (13F) flow ONLY. Do not mention analysts, analyst ratings, consensus, price targets, upgrades or downgrades — and do not say that any of them are unavailable, missing or lacking. Write as if that topic does not exist.

If the data doesn't show a clear pattern, write the literal word: NULL"""


def _covered_wall_street_insight_prompt(
    persona: PersonaConfig, evidence: str, ws: Dict[str, Any]
) -> str:
    # Surface the EXACT values rendered in the Wall Street Consensus card so the
    # insight reflects what the user sees — not a re-derivation from the dense
    # evidence text. Mirrors the "cite displayed values" discipline used by the
    # Overall Assessment insight. All numbers are computed Python-side (the model
    # is bad at arithmetic); the prompt only synthesizes.

    # ── Analyst Price Target (+ Python-computed analyst-target upside) ──
    cur = ws.get("current_price")
    tgt = ws.get("target_price")  # None when FMP returned no real consensus
    if tgt:
        try:
            upside = (
                (float(tgt) - float(cur)) / float(cur) * 100.0 if cur else None
            )
        except (TypeError, ValueError, ZeroDivisionError):
            upside = None
        lo, hi = ws.get("low_target"), ws.get("high_target")
        range_str = (
            f", range ${float(lo):.0f}–${float(hi):.0f}"
            if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and lo and hi
            else ""
        )
        upside_str = (
            f" ({upside:+.0f}% vs ${float(cur):.0f} current)"
            if upside is not None else ""
        )
        target_line = f"Analyst price target: ${float(tgt):.0f}{upside_str}{range_str}"
    else:
        target_line = "Analyst price target: no analyst coverage (no published consensus)"

    # ── Consensus rating + Buy/Hold/Sell distribution ──────────────────
    rating = str(ws.get("rating") or "").replace("_", " ") or "n/a"
    dist_parts = []
    for label, key in (
        ("Strong Buy", "analyst_strong_buy"), ("Buy", "analyst_buy"),
        ("Hold", "analyst_hold"), ("Sell", "analyst_sell"),
        ("Strong Sell", "analyst_strong_sell"),
    ):
        n = ws.get(key)
        if isinstance(n, int) and n > 0:
            dist_parts.append(f"{n} {label}")
    dist_str = (" — " + ", ".join(dist_parts)) if dist_parts else ""
    # ⚠️ `rating` DEFAULTS to "hold" all the way from `_consensus_to_key(None)`, so with no
    # coverage this line used to assert "Consensus rating: hold" to the model while the two
    # lines around it correctly said there was none. The target line already degrades honestly
    # ("no analyst coverage"); this one did not, and a stated rating is the half the model
    # quotes. The distribution being empty is the same signal `ReportConsensusBar` gates its
    # rating badge on (`hasAnalystDistribution || hasAnalystTargets`), so the prompt and the
    # card now agree about when a rating exists.
    if dist_parts or tgt:
        rating_line = f"Consensus rating: {rating}{dist_str}"
    else:
        rating_line = (
            "Consensus rating: none published — Caydex has no analyst ratings for this "
            "company. Do not state or estimate one."
        )

    # ── DCF valuation lens — DISTINCT from the analyst-target upside ────
    valuation_line = _valuation_line_for(ws)

    # ── Institutions (13F net informative flow) ────────────────────────
    institutions_line = _institutions_line_for(ws)

    # ── Analyst rating momentum (last 12 months) ───────────────────────
    up, maint, down = (
        ws.get("momentum_upgrades"),
        ws.get("momentum_maintains"),
        ws.get("momentum_downgrades"),
    )
    momentum_line = (
        f"Analyst momentum (12mo): {up} upgrades / {maint} maintains / {down} downgrades"
        if up is not None else "Analyst momentum: no recent rating changes"
    )

    return f"""Write the Wall Street Consensus insight — the big-picture read that ties together the analyst price target, institutional (13F) positioning, and analyst rating momentum.

DISPLAYED VALUES (exactly what the user sees in the Wall Street Consensus card):
- {target_line}
- {rating_line}
- {valuation_line}
- {institutions_line}
- {momentum_line}

EVIDENCE (for catalyst context only — financings, acquisitions, guidance changes):
{evidence}

{_style_block(persona)}
{_length_brief(2, 45)}

Synthesize the THREE signals — price target, institutions (13F), and rating momentum: where do they AGREE or DIVERGE? Lead with the dominant signal and cite a concrete number from the DISPLAYED VALUES (the target, the upside %, net institutional shares, or an upgrade count). If a specific catalyst sits in the evidence (a financing, acquisition, guidance change), name it. {_INSTITUTIONS_TIMING_RULE} Do NOT just list the three — give the verdict that ties them together.

{_displayed_values_grounding("DISPLAYED VALUES block")}
The analyst-target upside and the DCF valuation are DIFFERENT lenses — do not merge them; if they disagree, that divergence IS worth calling out.{(chr(10) + _CAYDEX_ESTIMATE_RULE) if _caydex_estimate_line(ws) else ""}
If analyst coverage is absent (target shows "no analyst coverage"), do not fabricate a target — pivot the read to institutions + momentum.

If the data doesn't show a clear pattern, write the literal word: NULL"""


# ── Job builder: turn a structured shell into a list of jobs ─────────


def _revenue_gross_of_interest(shell: Dict[str, Any]) -> bool:
    """The collector's mark on a lender whose reported revenue holds the interest it pays."""
    inputs = shell.get("_scoring_inputs")
    signals = inputs.get("_style_signals") if isinstance(inputs, dict) else None
    return isinstance(signals, dict) and signals.get("revenue_gross_of_interest") is True


def _revenue_basis_unclear(shell: Dict[str, Any]) -> bool:
    """The collector's mark on a lender whose estimates don't show which revenue they use."""
    inputs = shell.get("_scoring_inputs")
    signals = inputs.get("_style_signals") if isinstance(inputs, dict) else None
    return isinstance(signals, dict) and signals.get("revenue_basis_unclear") is True


def _revenue_forecast_basis_note(shell: Dict[str, Any]) -> str:
    """Why a lender's forecast bars step away from its reported ones, "" for every other
    company. The bars stay: the consensus is honest. It says the step "can't be compared",
    never that it is not a decline, which on a bank whose revenue really falls would be false."""
    rf = shell.get("revenue_forecast")
    rows = rf.get("annual_timeline") if isinstance(rf, dict) else None
    has_both = isinstance(rows, list) and {
        row.get("is_forecast") for row in rows if isinstance(row, dict)
    } >= {True, False}
    if not has_both:
        return ""
    if _revenue_gross_of_interest(shell):
        return (
            "Reported revenue includes interest paid out; analyst estimates usually leave it "
            "out, so the first forecast bar can't be compared with the last reported one."
        )
    if _revenue_basis_unclear(shell):
        return (
            "Analyst estimates may be on a different revenue basis from reported revenue, so "
            "the first forecast bar can't be compared with the last reported one."
        )
    return ""


def _revenue_engine_basis_note(re_section: Dict[str, Any]) -> str:
    """What a lender's Revenue Engine total leaves out, "" for every other company. Builds 12 and
    13 print that total under a fixed "Total Revenue" header, so the note names the figure."""
    money = re_section.get("reporting_currency")
    total = _fmt_millions_usd(re_section.get("total_revenue"), money, unknown_prefix="")
    gross = _fmt_millions_usd(re_section.get("gross_reported_revenue"), money, unknown_prefix="")
    if not total or not gross:
        return ""
    return (
        f"The {total} total is segment revenue, after interest paid out. Reported revenue of "
        f"{gross} includes that interest."
    )


def _financial_score_note(shell: Dict[str, Any]) -> str:
    """What these cards leave out for a financial company, "" for every other company. It names
    the rows: revenue growth still counts, so "these cards" is the true scope."""
    if not _excluded_rows_of(shell):
        return ""
    note = (
        "P/S, P/FCF, EV/EBITDA, gross margin and FCF growth do not fit financial companies, so "
        "these cards do not score them."
    )
    inputs = shell.get("_scoring_inputs") or {}
    health = inputs.get("financial_health") if isinstance(inputs, dict) else None
    score = health.get("score") if isinstance(health, dict) else None
    measured = isinstance(score, dict) and score.get("value") is not None
    return note if measured else f"{note} Financial Health is not rated."


def build_narrative_jobs(
    persona: PersonaConfig,
    evidence: str,
    shell: Dict[str, Any],
) -> List[NarrativeJob]:
    """Walk the structured shell and emit one NarrativeJob per narrative
    field. Each job's `apply` mutates the shell in place when run."""
    jobs: List[NarrativeJob] = []

    # ── executive_summary_text (general overview; bullets removed) ────
    # Code-owned, on the fallback text too. The summary is what sits directly under the score in
    # the app and the PDF and leads chat, and the score is what this line qualifies; the
    # Fundamentals section, where the note below goes, starts collapsed.
    summary_note = score_coverage_note(persona.key, shell)

    def _finish_summary(text: str) -> str:
        text = _prose_without_a_reading(
            text, shell.get("insider_data"), shell.get("symbol") or shell.get("ticker"), "summary")
        return f"{text} {summary_note}" if summary_note else text

    jobs.append(NarrativeJob(
        label="executive_summary_text",
        prompt=_executive_summary_text_prompt(persona, evidence, shell),
        word_cap=80,
        apply=lambda v: shell.__setitem__("executive_summary_text", v),
        fallback_value=(
            f'{FALLBACK["executive_summary_text"]} {summary_note}'
            if summary_note else FALLBACK["executive_summary_text"]
        ),
        postprocess=_finish_summary,
    ))

    # ── overall_assessment.text ───────────────────────────────────────
    if isinstance(shell.get("overall_assessment"), dict):
        oa = shell["overall_assessment"]
        # Code-owned, under the cards it explains, and on the fallback text too.
        score_note = _financial_score_note(shell)
        jobs.append(NarrativeJob(
            label="overall_assessment_text",
            prompt=_overall_assessment_text_prompt(persona, evidence, shell),
            word_cap=90,
            apply=_setter_for_dict_key(oa, "text"),
            fallback_value=(
                f'{FALLBACK["overall_assessment_text"]} {score_note}'
                if score_note else FALLBACK["overall_assessment_text"]
            ),
            postprocess=(lambda text: f"{text} {score_note}") if score_note else None,
        ))

    # ── moat: durability + competitive insight ────────────────────────
    moat = shell.get("moat_competition")
    if isinstance(moat, dict):
        # The explanation for pillars that read flat because of the industry. Added here, as
        # a postprocess, because these two jobs overwrite both fields: it runs on real model
        # text only, so the "Data unavailable" fallback never carries a suffix. Popped so the
        # internal key never reaches a stored report.
        coverage_note = moat.pop("_coverage_note", None)
        coverage_suffix = f" {_strip_dashes(coverage_note)}" if coverage_note else ""

        def _append_coverage_note(text: str) -> str:
            return f"{text}{coverage_suffix}"

        moat_postprocess = _append_coverage_note if coverage_suffix else None
        jobs.append(NarrativeJob(
            label="moat_durability_note",
            prompt=_moat_durability_note_prompt(persona, evidence, shell),
            word_cap=70,
            apply=_setter_for_dict_key(moat, "durability_note"),
            fallback_value=FALLBACK["moat_durability_note"],
            postprocess=moat_postprocess,
        ))
        jobs.append(NarrativeJob(
            label="moat_competitive_insight",
            prompt=_moat_competitive_insight_prompt(persona, evidence, shell),
            word_cap=28,
            apply=_setter_for_dict_key(moat, "competitive_insight"),
            fallback_value=FALLBACK["moat_competitive_insight"],
            postprocess=moat_postprocess,
        ))

    # ── macro: intelligence_brief (the "Insight" — synthesizes the whole
    #    Macro section). The old one-phrase `headline` job was dropped when
    #    the headline was removed from the Macro card UI.
    macro = shell.get("macro_data")
    # Not when the indicators could not be read: the job would replace the code-owned "treat the
    # macro backdrop as unknown" brief with one told the threat is low (2026-12-20). Popped so
    # the internal key never reaches a stored report.
    if isinstance(macro, dict) and not macro.pop("_unmeasured", False):
        jobs.append(NarrativeJob(
            label="macro_intelligence_brief",
            prompt=_macro_intelligence_brief_prompt(persona, evidence, shell),
            word_cap=78,
            apply=_setter_for_dict_key(macro, "intelligence_brief"),
            fallback_value=FALLBACK["macro_intelligence_brief"],
        ))

    # ── price_action.narrative ────────────────────────────────────────
    pa = shell.get("price_action")
    if isinstance(pa, dict):
        jobs.append(NarrativeJob(
            label="price_action_narrative",
            # Headroom over the prompt's "under 60 words / 3 sentences" so a
            # full 3-sentence Insight is never chopped mid-thought with "…".
            # The cap is a runaway safety net, not the target length.
            word_cap=90,
            prompt=_price_action_narrative_prompt(persona, evidence, shell),
            apply=_setter_for_dict_key(pa, "narrative"),
            fallback_value=FALLBACK["price_action_narrative"],
            postprocess=lambda text, _pa=pa: guard_price_action_narrative(
                text, _pa, ticker=shell.get("symbol") or shell.get("ticker"),
            ),
        ))

    # ── revenue_engine.analysis_note ──────────────────────────────────
    re_section = shell.get("revenue_engine")
    if isinstance(re_section, dict) and (re_section.get("segments") or []):
        # Code-owned: this field may opt out, and the total above it needs the words anyway.
        engine_note = _revenue_engine_basis_note(re_section)

        def _apply_engine_note(text: Any, _section: Dict[str, Any] = re_section) -> None:
            _section["analysis_note"] = f"{text} {engine_note}" if text else engine_note

        jobs.append(NarrativeJob(
            label="revenue_engine_analysis_note",
            prompt=_revenue_engine_analysis_note_prompt(persona, evidence, shell),
            word_cap=30,  # prompt asks for < 25 words; the cap had been 22 (clipped compliant answers)
            apply=(
                _apply_engine_note if engine_note
                else _setter_for_dict_key(re_section, "analysis_note")
            ),
            fallback_value=FALLBACK["revenue_analysis_note"],
            nullable=True,
        ))
    if isinstance(re_section, dict):
        # Internal: the gate above has read it (the prompt is built eagerly). Popped from the
        # REPORT's copy (`assemble_report` copies the collection's engine), so no stored report
        # carries it and the next persona's report, built from the same collection, still does.
        re_section.pop(ENGINE_OTHER_MEASURED_KEY, None)

    # ── revenue_forecast.insight ─────────────────────────────────────
    rf = shell.get("revenue_forecast")
    if isinstance(rf, dict):
        basis_note = _revenue_forecast_basis_note(shell)
        jobs.append(NarrativeJob(
            label="revenue_forecast_insight",
            prompt=_revenue_forecast_insight_prompt(persona, evidence, shell),
            word_cap=90,
            apply=_setter_for_dict_key(rf, "insight"),
            fallback_value=(
                f'{FALLBACK["revenue_forecast_insight"]} {basis_note}'
                if basis_note else FALLBACK["revenue_forecast_insight"]
            ),
            postprocess=(lambda text: f"{text} {basis_note}") if basis_note else None,
        ))

    # ── hidden_market_signals.insight ────────────────────────────────
    hms = shell.get("hidden_market_signals")
    if isinstance(hms, dict):
        jobs.append(NarrativeJob(
            label="hidden_market_signals_insight",
            prompt=_hidden_market_signals_insight_prompt(persona, evidence, shell),
            # Headroom over the prompt's "2 to 4 sentences" target so the full
            # insight is never chopped mid-thought with "…". 24 → 90 still clipped
            # a 4-sentence, number-heavy synthesis (congress + short interest)
            # that ran ~100 words — it cut at EXACTLY 90 + "…". 130 fits four
            # substantive sentences with real headroom. Safety net, not the
            # target — the prompt's "2 to 4 sentences" controls the real length.
            word_cap=130,
            apply=_setter_for_dict_key(hms, "insight"),
            fallback_value=FALLBACK["hidden_market_signals_insight"],
        ))

    # ── revenue_forecast.guidance_quote ──────────────────────────────
    # PR 6 — extraction moved to Stage A (verbatim from transcript with
    # speaker / period attribution). The previous Stage B paraphrase
    # job overwrote Stage A's verbatim quote with a free-text rewrite,
    # which defeated the anti-fabrication design. No-op here; Stage A's
    # output flows through `assemble_report` unchanged.

    # ── key_management.ownership_insight ─────────────────────────────
    km = shell.get("key_management")
    if isinstance(km, dict):
        km_prompt = _key_management_insight_prompt(persona, evidence, shell)
        # The style brief's own percentages are examples of style, not data.
        km_given = _percentages(km_prompt.replace(_style_block(persona), ""))
        jobs.append(NarrativeJob(
            label="key_management_insight",
            prompt=km_prompt,
            # 2-3 sentence synthesis (ownership + insider flow + capital
            # allocation), up from the old single-sentence (34).
            word_cap=70,
            apply=_setter_for_dict_key(km, "ownership_insight"),
            fallback_value=FALLBACK["key_management_insight"],
            postprocess=lambda text: guard_key_management_insight(
                text, shell.get("insider_data"), km_given,
                ticker=shell.get("symbol") or shell.get("ticker"),
            ),
        ))

    # ── insider_vital.key_insight ────────────────────────────────────
    # NOTE: `insider_data.ownership_note` used to be a Gemini-generated
    # one-liner rendered as a red banner above Key Management. It was
    # removed because it just paraphrased the buy/sell table directly
    # below it ("Insiders dumped $2.6M…" — yes, the table already says
    # that). The schema field stays nullable for backward compatibility
    # with older cached reports.

    iv = (
        shell.get("_scoring_inputs") or shell.get("key_vitals") or {}
    ).get("insider")
    # Not when the insider fetch FAILED: the headline would be written from placeholder
    # zeros ("No insider moves"); `assemble_report` already set the "couldn't be loaded" text.
    if isinstance(iv, dict) and not (shell.get("insider_data") or {}).get("unavailable"):
        jobs.append(NarrativeJob(
            label="insider_key_insight",
            prompt=_insider_key_insight_prompt(persona, evidence, shell),
            word_cap=17,
            apply=_setter_for_dict_key(iv, "key_insight"),
            fallback_value=FALLBACK["insider_key_insight"],
            postprocess=lambda text: guard_insider_headline(
                text, shell.get("insider_data"),
                ticker=shell.get("symbol") or shell.get("ticker"),
            ),
        ))

    # ── fundamental_metrics[i].quality_label ──────────────────────────
    # NOT an AI job anymore: the per-card verdict comment + footer sentiment are
    # computed DETERMINISTICALLY from the sector-relative metric scores, in
    # ticker_report_data_collector._snapshot_to_card (see card_verdict.py) — so the
    # comment always agrees with the data, the star rating, and the chart bands.
    # The section "✨ Insight" (overall_assessment, below) stays AI-generated.

    # ── critical_factors[i].description + watch (fan out) ─────────────
    # Each factor gets TWO Stage-B lines: a short SIGNAL (description) and a
    # forward-looking WATCH action. Both mutate the same factor dict.
    factors = shell.get("critical_factors") or []
    for i, factor in enumerate(factors):
        if not isinstance(factor, dict):
            continue
        jobs.append(NarrativeJob(
            label=f"critical_factor_description_{i}",
            prompt=_critical_factor_description_prompt(persona, evidence, factor),
            word_cap=26,
            apply=_setter_for_dict_key(factor, "description"),
            fallback_value=factor.get("description") or FALLBACK["critical_factor_description"],
        ))
        jobs.append(NarrativeJob(
            label=f"critical_factor_watch_{i}",
            prompt=_critical_factor_watch_prompt(persona, evidence, factor),
            word_cap=28,
            apply=_setter_with_null(factor, "watch"),
            fallback_value=FALLBACK["critical_factor_watch"],
            nullable=True,
        ))

    # ── wall_street_consensus.wall_street_insight ────────────────────
    ws = shell.get("wall_street_consensus")
    if isinstance(ws, dict):
        jobs.append(NarrativeJob(
            label="wall_street_insight",
            prompt=_wall_street_insight_prompt(persona, evidence, shell),
            word_cap=50,  # prompt asks for < 45 words; zero headroom clipped mid-sentence
            apply=_setter_with_null(ws, "wall_street_insight"),
            fallback_value=FALLBACK["wall_street_insight"],
            nullable=True,
        ))

    return jobs


# ── Setter helpers: capture the dict ref so closures don't share state


def _setter_for_dict_key(target: Dict[str, Any], key: str) -> Callable[[Any], None]:
    def _apply(value: Any) -> None:
        target[key] = value
    return _apply


# ── Fundamentals-card footer sentiment ────────────────────────────────
# The per-card footer label and its sentiment are computed DETERMINISTICALLY by
# `card_verdict.generate_card_verdict` (no AI job). `_classify_label_sentiment` below is
# kept as the reference classifier for that vocabulary and is exercised only by
# tests/test_card_label_sentiment.py — nothing in production calls it.
_LABEL_NEG_CUES = (
    "too high", "far too high", "heavy debt", "high debt", "deep debt",
    "debt load", "burning cash", "cash burn", "too pricey", "pricey",
    "overvalued", "overpriced", "expensive", "slowing", "declin", "shrinking",
    "weak", "thin margin", "value trap", "cheap for a reason", "distress",
    "stretched", "unprofitable", "losses", "negative",
)
_LABEL_POS_CUES = (
    "exceptional", "strong", "robust", "healthy", "fat margin", "cash machine",
    "accelerat", "outstanding", "solid", "excellent", "dominant", "wide moat",
    "undervalued", "real growth", "growing", "steady profit", "durable",
    "high quality", "bargain", "rock-solid", "rock solid",
)


def _classify_label_sentiment(text: Optional[str]) -> str:
    """positive / negative / neutral for a fundamentals-card footer label.

    Negative-only cues → "negative"; positive-only → "positive"; both (mixed,
    e.g. "Growing Sales, Burning Cash") or neither → "neutral". iOS renders
    neutral with the existing star-based color, so a mixed/quiet card and any
    legacy report missing this field look exactly as they do today.
    """
    t = (text or "").lower()
    neg = any(c in t for c in _LABEL_NEG_CUES)
    pos = any(c in t for c in _LABEL_POS_CUES)
    if neg and not pos:
        return "negative"
    if pos and not neg:
        return "positive"
    return "neutral"


def _setter_with_null(target: Dict[str, Any], key: str) -> Callable[[Any], None]:
    """Same as _setter_for_dict_key but treats the literal token "NULL"
    as None — used for legitimately-optional narrative fields where the
    AI is asked to opt out of writing rather than fabricate."""
    def _apply(value: Any) -> None:
        if isinstance(value, str) and value.strip().upper().rstrip(".") == "NULL":
            target[key] = None
        else:
            target[key] = value
    return _apply


# ── Stage A: structural / scoring shell prompt ────────────────────────


STAGE_A_GUIDANCE_RULES = '''- revenue_forecast.management_guidance + guidance_quote: STRICT EXTRACTION ONLY from the EARNINGS-CALL TRANSCRIPT EXCERPT above.
  * Set `management_guidance` to "raised" only when the transcript contains explicit raise language ("we now expect", "we are raising our outlook", "we increased our full-year guidance", "guidance was lifted", etc.).
  * "lowered" only on explicit cut language ("we are lowering", "we now see", "guidance was reduced", "below prior outlook", etc.).
  * "maintained" otherwise (including when the transcript didn't mention guidance — this is the safe default).
  * Do NOT infer status from sentiment, tone, or your training-data knowledge.
- revenue_forecast.guidance_quote: when management_guidance is "raised" or "lowered", paste the verbatim sentence containing the guidance language (≤ 280 chars, single line, exact transcript words). When "maintained" or no quote available → return null.
- revenue_forecast.guidance_speaker: when guidance_quote is non-null, set to "CFO" | "CEO" | "IR" based on who said it in the transcript. Null otherwise.
- revenue_forecast.guidance_period: when guidance_quote is non-null and the speaker referenced a period (e.g. "Q4 2025", "FY 2026", "next quarter"), set to that period string ≤ 30 chars. Null when not specified.
'''
STAGE_A_NO_TRANSCRIPT_RULE = (
    '- revenue_forecast: no earnings-call transcript was supplied. Set management_guidance to '
    '"maintained" and guidance_quote, guidance_speaker and guidance_period to null.\n'
)


def build_stage_a_prompt(
    persona: PersonaConfig,
    company_name: str,
    ticker: str,
    evidence: str,
    deep_findings: str = "",
) -> str:
    """Stage-A prompt: scoring + structural fields ONLY, no prose.

    Narrative slots are explicit empty strings — Stage B fills them in
    parallel after this call returns. Real numeric data is in
    `evidence`; the AI sees it as ground truth and is told NOT to
    contradict it. `deep_findings` is the agentic loop's free-text
    research synthesis (only present in the Generate Analysis path).
    """
    findings_block = (
        f"\nDEEP RESEARCH FINDINGS (from your earlier tool-driven research):\n"
        f"{deep_findings[:6000]}\n"
        if deep_findings else ""
    )
    # The rules for reading guidance out of a transcript, only when one is in the evidence.
    # With none (transcripts are outside the licence), `_overlay_ai_guidance` records
    # "unknown" whatever this block says, so the rules only described a file that is not there.
    guidance_rules = (
        STAGE_A_GUIDANCE_RULES if "EARNINGS-CALL TRANSCRIPT EXCERPT" in evidence
        else STAGE_A_NO_TRANSCRIPT_RULE
    )

    return f"""You are analyzing {company_name} ({ticker}) as {persona.display_name}.

REAL FINANCIAL DATA (verified — do NOT contradict):
{evidence}
{findings_block}
Produce the **structural and scoring** layer of the investment report
as JSON. Real numbers (insider trades, analyst targets, segment
revenue, executive roster) are already loaded — your job here is
*scoring* and *categorization*. The narrative prose for every field
will be written separately afterward; do NOT write prose here.

PERSONA LENS: {persona.narrative_lens or "your investment philosophy"}

Return ONLY valid JSON (no markdown fences):

{{
  "quality_score": 0,
  "core_thesis": {{
    "bull_case": ["<2-4 points, each ≤22 words and each CITING A CONCRETE NUMBER from the CARD VALUES block (e.g. '70.51% gross margin', '4.21 D/E'). Count matches the strength — 2 when only two distinct strong points exist, 4 only when four genuinely non-overlapping points exist>"],
    "bear_case": ["<2-4 points, each ≤22 words and each CITING A CONCRETE NUMBER from the CARD VALUES block. Count matches the strength — 2 when only two distinct strong points exist, 4 only when four genuinely non-overlapping points exist>"]
  }},
  "revenue_forecast": {{
    "management_guidance": "raised|maintained|lowered",
    "guidance_quote": null,
    "guidance_speaker": null,
    "guidance_period": null
  }},
  "insider_analysis": {{
    "ownership_note": null,
    "key_insight": ""
  }},
  "key_management": {{
    "ownership_insight": ""
  }},
  "price_action": {{
    "narrative": ""
  }},
  "revenue_engine": {{
    "analysis_note": null
  }},
  "moat_competition": {{
    "market_dynamics": {{
      "industry": "Industry Name",
      "concentration": "monopoly|duopoly|oligopoly|fragmented",
      "cagr_5yr": 0.0,
      "current_tam": 0,
      "future_tam": 0,
      "current_year": "2025",
      "future_year": "2030",
      "lifecycle_phase": "emerging|secular_growth|mature|declining",
      "tam_source_quote": ""
    }},
    "dimensions": [
      {{"name": "Switching Costs",  "score": 0.0, "peer_score": 5.0}},
      {{"name": "Network Effects",  "score": 0.0, "peer_score": 5.0}},
      {{"name": "Brand Power",      "score": 0.0, "peer_score": 5.0}},
      {{"name": "Cost Advantage",   "score": 0.0, "peer_score": 5.0}},
      {{"name": "Intangible Assets","score": 0.0, "peer_score": 5.0}}
    ],
    "durability_note": "",
    "competitive_insight": ""
  }},
  "macro_data": {{
    "overall_threat_level": "low|elevated|high|severe|critical",
    "headline": "",
    "intelligence_brief": ""
  }},
  "wall_street": {{
    "wall_street_insight": null
  }},
  "critical_factors": [
    {{"title": "Factor Title", "severity": "high|medium|low", "description": "", "watch": ""}}
  ]
}}

RULES:
- quality_score: integer 0-100 reflecting your conviction on this stock
- moat dimension scores 0.0-10.0
- 2-4 bull_case + 2-4 bear_case — count matches the case's strength. Bull and bear can have different counts (e.g. 4 bull + 2 bear when the bull case is rich and the bear thin). Do NOT default to 3 — pick the count that fits the data, not the layout. EACH point MUST cite a concrete number drawn from the CARD VALUES block / evidence (gross margin %, D/E, FCF, P/E, EV/EBITDA, revenue/EPS CAGR, ROE, Altman Z, forecast growth) — i.e. reflect the Deep Dive cards. GROUNDING — STRICT: any number cited MUST appear verbatim in the CARD VALUES block; never invent or recompute; if a metric shows "—"/"N/A", anchor on a different one. A generic point with no number is NOT acceptable.
- 2-3 critical_factors normally (1 is fine when little is truly worth flagging; 4 only for a genuinely complex situation; NEVER more than 5). Each names a forward-looking area to MONITOR, NOT a static complaint or a restatement of the bear case. Each factor MUST cover a DIFFERENT area (never two on the same theme): spread across balance-sheet, competitive moat, macro/geopolitical/Fed, growth/forecast, valuation, insider. Make the title a neutral monitor-area name (e.g. "Free Cash Flow", "Competitive Moat", "Fed & Rate Policy", "Geopolitical Exposure", "Growth Durability"). Choose only title and severity here: description and watch stay "" exactly as shown.
- DO NOT include fundamental_metrics or overall_assessment — both are now built deterministically from snapshot services and any AI version is discarded.
- Leave every "text" / "narrative" / "headline" / "ownership_insight" / "key_insight" / "description" / "watch" / "intelligence_brief" / "competitive_insight" / "durability_note" / "analysis_note" / "ownership_note" / "wall_street_insight" field as the placeholder shown above. Those will be written by a separate prose pass.
- moat_competition.market_dynamics.concentration is RECOMPUTED downstream from real FMP peer + sector data — your value is discarded. You may still fill it as a best guess, but accuracy doesn't matter there.
- moat_competition.market_dynamics.current_tam / future_tam: STRICT EXTRACTION ONLY. Set to a USD-denominated number (e.g. 150000000000 for $150B) **only when the EARNINGS-CALL TRANSCRIPT EXCERPT or the company description above contains an explicit, quoted TAM/addressable-market figure**. Set both to 0 when no figure is disclosed. Do NOT estimate from sector context, competitor data, or your training-data knowledge of the industry. Forced fabrication here is the highest-cost failure mode for this product.
- moat_competition.market_dynamics.tam_source_quote: when current_tam > 0, paste the verbatim sentence from the transcript / description that contains the figure (≤ 200 chars). When current_tam = 0, return "".
- moat_competition.market_dynamics.future_year: when future_tam > 0, set to the year in which the projection is stated (e.g. "2030"). Otherwise leave the default.
- moat_competition.dimensions[*].peer_score: 0-10 estimate of how a typical sector PEER scores on each dimension (not the focal company — that's `score`). Use 5.0 only when you have no basis to differentiate; otherwise raise or lower based on industry norms (e.g., enterprise software peers usually score ~7 on Switching Costs; commodity producers usually score ~2 on Brand Power; semiconductor peers usually score ~7 on Intangible Assets / IP).
{guidance_rules}- Return raw JSON only — no markdown fences, no commentary
"""


def parse_stage_a_response(
    raw_text: str,
    *,
    what: str = "Stage-A",
    ticker: str = "?",
    persona: str = "?",
    finish: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Parse one report JSON answer, stripping any code fences. Returns None on failure.

    Used by Stage A and both post-assembly syntheses, so it logs at WARNING and leaves the
    severity to the caller: Stage A degrades the report, a synthesis keeps what it has.
    `what` names the call, because a failed synthesis is not a Stage A failure.

    The line carries the finish reason and a bounded excerpt around the break. Without them
    a stray quote and an early stop look identical: both can read "Expecting ',' delimiter".
    """
    import json as _json

    if not raw_text:
        return None
    text = raw_text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
    if text.endswith("```"):
        text = text[:-3]
    if text.startswith("json"):
        text = text[4:]
    text = text.strip()

    try:
        parsed = _json.loads(text)
    except _json.JSONDecodeError as e:
        logger.warning(
            "[report-json-unparseable] what=%s ticker=%s persona=%s finish=%s chars=%d "
            "line=%d col=%d pos=%d: %s | around the break: %r",
            what, ticker, persona, finish or "-", len(text), e.lineno, e.colno, e.pos, e.msg,
            redact_secrets(text[max(0, e.pos - 120):e.pos + 120]),
        )
        return None
    except RecursionError:
        logger.warning(
            "[report-json-unparseable] what=%s ticker=%s persona=%s finish=%s chars=%d: "
            "nested too deeply to parse",
            what, ticker, persona, finish or "-", len(text),
        )
        return None

    if not isinstance(parsed, dict):
        logger.warning(
            "[report-json-unparseable] what=%s ticker=%s persona=%s finish=%s chars=%d: "
            "a %s, not an object",
            what, ticker, persona, finish or "-", len(text), type(parsed).__name__,
        )
        return None
    return parsed


STAGE_A_TOP_LEVEL_KEYS: Tuple[str, ...] = (
    "quality_score",
    "core_thesis",
    "revenue_forecast",
    "insider_analysis",
    "key_management",
    "price_action",
    "revenue_engine",
    "moat_competition",
    "macro_data",
    "wall_street",
    "critical_factors",
)
_STAGE_A_OBJECT_SECTIONS: Tuple[str, ...] = tuple(
    key for key in STAGE_A_TOP_LEVEL_KEYS if key not in ("quality_score", "critical_factors")
)


def stage_a_shell_problem(shell: Dict[str, Any]) -> Optional[str]:
    """Why a parsed Stage A answer cannot be used as a shell, or None when it can.

    Lives outside `parse_stage_a_response` because the syntheses share that parser and
    return other shapes. Two failures matter. An answer holding none of the Stage A keys
    (`{}`, a wrapped `{"report": {...}}`) carries no more than `stage_a_fallback()`, which is
    refunded, yet it would be billed and cached. A truthy section of the wrong type crashes
    `assemble_report`, which reads each one as a dict. A SPARSE but real shell is fine:
    `assemble_report` reads a missing section as "Stage A never answered".
    """
    if not any(key in shell for key in STAGE_A_TOP_LEVEL_KEYS):
        return "no_known_keys"
    for key in _STAGE_A_OBJECT_SECTIONS:
        if shell.get(key) and not isinstance(shell[key], dict):
            return f"{key}_not_object"
    factors = shell.get("critical_factors")
    if factors and not (
        isinstance(factors, list) and all(isinstance(f, dict) for f in factors)
    ):
        return "critical_factors_not_objects"
    return None


async def generate_stage_a_shell(
    gemini: GeminiClient,
    persona: PersonaConfig,
    ticker: str,
    prompt: str,
) -> Dict[str, Any]:
    """One Stage A shell for either report door. Never raises.

    An unparseable or wrong-shape answer is re-asked ONCE before the report is given up.
    Only an exception reaches `async_retry`, and a 200 with bad JSON is not one, so a single
    bad sample used to end a 20-credit report after the run had spent everything else. The
    re-ask has the same prompt, temperature and thinking. A raised Gemini error is not
    re-asked: `async_retry` already spent its budget on it. Two bad answers degrade the report.

    `cache=False` on both asks. A finished report lives in `ticker_report_cache`, so the
    response cache saves this call almost nothing, and it can hold a valid-JSON answer of the
    wrong shape for an hour, leaving the re-ask as the only real sample every time.

    Stage A runs with a thinking cap (SYSTEM_DESIGN_GUIDELINES 9b.7). MEASURED on
    MSFT/warren_buffett via scripts/eval_report_thinking.py (2026-08-27): default
    1,715-2,295 thought tokens and 18.1s, versus 0 and 6.9s at budget 0 — same 11 top-level
    keys, parseable at every budget. Thought tokens bill at the OUTPUT rate.

    Its OWN setting, separate from Stage B's, because this is the call that decides thesis
    / pros / cons / moat / valuation on a 20-credit product and "valid JSON with 11 keys"
    does not certify that the judgement survived. Set REPORT_STAGE_A_THINKING_BUDGET
    negative in the environment to restore the model default without touching Stage B, and
    re-run the eval before trusting either way.
    """
    reason = "stage_a_unparseable"
    problem: Optional[str] = None
    finish: Optional[str] = None
    chars = 0
    try:
        for attempt in (1, 2):
            result = await gemini.generate_json(
                prompt=prompt,
                system_instruction=persona.system_prompt,
                thinking_budget=stage_a_thinking_budget(),
                usage_tag=(
                    f"report_stage_a{'' if attempt == 1 else '_retry'}:{ticker}:{persona.key}"
                ),
                cache=False,
                **stage_a_model_kwargs(),
            )
            text = result.get("text") or ""
            finish = result.get("finish_reason")
            chars = len(text)
            shell = parse_stage_a_response(
                text, what="Stage-A", ticker=ticker, persona=persona.key, finish=finish,
            )
            problem = "unparseable" if shell is None else stage_a_shell_problem(shell)
            if problem is None:
                missing = [key for key in STAGE_A_TOP_LEVEL_KEYS if key not in shell]
                if missing:
                    logger.warning(
                        "[stage-a-sparse] ticker=%s persona=%s missing=%s",
                        ticker, persona.key, ",".join(missing),
                    )
                return shell
            reason = "stage_a_unparseable" if shell is None else "stage_a_malformed"
            if attempt == 1:
                logger.warning(
                    "[stage-a-retry] ticker=%s persona=%s problem=%s finish=%s chars=%d: "
                    "asking once more",
                    ticker, persona.key, problem, finish or "-", chars,
                )
        logger.error(
            "[stage-a-unparseable] ticker=%s persona=%s reason=%s problem=%s finish=%s "
            "chars=%d: two unusable answers, degrading this report",
            ticker, persona.key, reason, problem, finish or "-", chars,
        )
        return _mark_degraded(stage_a_fallback(), reason)
    except Exception as e:
        logger.error(
            "[stage-a-failed] ticker=%s persona=%s step=stage_a: %s: %s",
            ticker, persona.key, type(e).__name__, e, exc_info=True,
        )
        return _mark_degraded(stage_a_fallback(), f"stage_a_{type(e).__name__}")


def stage_a_fallback() -> Dict[str, Any]:
    """Honest-placeholder shell when Stage A fails entirely.

    Every narrative slot is the empty string / None expected by Stage
    B; if Stage B also fails the assembled report still validates
    against TickerReportResponse Pydantic.
    """
    return {
        "quality_score": 50,
        "executive_summary_bullets": [],  # removed from UI; kept empty for contract
        "core_thesis": {"bull_case": [], "bear_case": []},
        "fundamental_metrics": [],
        "overall_assessment": {
            "text": "",
            "average_rating": 3.0,
            "strong_count": 0,
            "weak_count": 0,
        },
        "revenue_forecast": {
            # Nothing read a transcript on the fallback path — never a stance.
            "management_guidance": "unknown",
            "guidance_quote": None,
        },
        "insider_analysis": {
            "ownership_note": None,
            "key_insight": "",
        },
        "key_management": {"ownership_insight": ""},
        "price_action": {"narrative": ""},
        "revenue_engine": {"analysis_note": None},
        "moat_competition": {
            "market_dynamics": None,
            "dimensions": [],
            "durability_note": "",
            "competitors": [],
            "competitive_insight": "",
        },
        "macro_data": {
            "overall_threat_level": "low",
            "headline": "",
            "risk_factors": [],
            "intelligence_brief": "",
        },
        "wall_street": {"wall_street_insight": None},
        "critical_factors": [],
    }


# ── Core-thesis synthesis (post-assembly, cross-module) ───────────────
# The Bull/Bear case (core_thesis) is generated in Stage A from
# `build_financial_context`, whose evidence is fundamentals-only — so
# Stage A bullets can only cite margins / ratios / growth. The synthesis
# below runs AFTER `assemble_report`, when every Deep Dive module's FINAL
# verdict exists on `report` (moat dimension scores, recomputed
# competitors, computed macro threat, price catalyst, Wall Street
# consensus). It reads those verdicts + the same `evidence`, ranks every
# candidate signal by decision-impact, and rewrites core_thesis with the
# 2-4 STRONGEST points per side drawn across ALL modules — not just
# fundamentals. Stage A's thesis stays as the fallback if this fails.


def _f_num(v: Any, fmt: str = "{:.1f}") -> Optional[str]:
    """Format a numeric value, or None when it's missing / non-numeric."""
    try:
        if v is None:
            return None
        return fmt.format(float(v))
    except (TypeError, ValueError):
        return None


# Macro only earns a spot in the thesis when it's genuinely material.
# "low"/"elevated" macro is background noise, not a buy/sell driver — only
# "high" or worse should surface as a bear point. Ranks mirror the
# collector's _SEVERITY_INT ladder (low<elevated<high<severe<critical).
_MATERIAL_MACRO_THREATS = {"high", "severe", "critical"}
_MACRO_SEVERITY_RANK = {
    "low": 1, "elevated": 2, "high": 3, "severe": 4, "critical": 5,
}


# Per-module digest formatters. Each returns the same line(s) it used to
# append inside `build_module_digest`, so the digest is byte-identical. They
# are also reused individually by `cross_section_context` to hand ONE section's
# insight a surgical slice of a RELATED module's final verdict — that way the
# per-section insight and the cross-module thesis cite the exact same numbers.
# The per-module try/except now lives in the two callers (build_module_digest /
# cross_section_context), so a single broken module never sinks the rest.


def _digest_price_action(report: Dict[str, Any]) -> List[str]:
    """Recent Price Movement (+ catalyst)."""
    out: List[str] = []
    pa = report.get("price_action") or {}
    chg = _f_num(pa.get("change_pct"), "{:+.1f}")
    if chg is not None:
        seg = f"PRICE MOVEMENT: {chg}% over {pa.get('window_label', 'recent period')}"
        tier = pa.get("tier")
        z = _f_num(pa.get("z_score"), "{:.1f}")
        if tier:
            seg += f"; {tier}" + (f" (z={z})" if z is not None else "")
        ev = pa.get("event") if isinstance(pa.get("event"), dict) else None
        tag = (ev or {}).get("tag") or pa.get("tag")
        not_cause = _pa_report_not_cause(pa)
        if not_cause and str(tag or "").startswith("Earnings"):
            tag = None   # never a "catalyst: Earnings Beat" on a fall the results did not cause
        # A tier is the tag when no catalyst survived — never print it as a catalyst.
        if tag and str(tag).strip().lower() not in (
            "typical", "normal", "notable", "unusual", "extreme", "",
        ):
            seg += f"; catalyst: {tag}"
        # The report in (or just after) the window and the market over the same days, so
        # the thesis / critical-factor syntheses read the move as the card does.
        ec = pa.get("_earnings") if isinstance(pa.get("_earnings"), dict) else None
        day = _pa_day_label((ec or {}).get("date"))
        if day and not ec.get("reported"):
            seg += f"; results due {day}, not out yet"
        elif day and ec.get("position") in ("on_last_bar", "after_last_bar"):
            seg += f"; results {day}, after this move"
        elif day:
            seg += f"; results {day}"
            if not_cause:
                reaction = _pa_dir_pct(ec.get("reaction_pct"))
                share = "not its cause" if not_cause == "opposite" else "at most part of it"
                seg += f" ({f'{reaction} on them, ' if reaction else ''}{share})"
        mk = pa.get("_market") if isinstance(pa.get("_market"), dict) else None
        m = _pa_dir_pct((mk or {}).get("change_pct"))
        if m:
            seg += f"; S&P {m}"
        out.append(seg)
    return out


def _digest_revenue_engine(report: Dict[str, Any]) -> List[str]:
    """Revenue Engine (segments)."""
    out: List[str] = []
    reng = report.get("revenue_engine") or {}
    parts: List[str] = []
    rows = [s for s in (reng.get("segments") or []) if isinstance(s, dict)]
    if rows and all(_is_placeholder_segment(s.get("name")) for s in rows):
        return out   # "Reportable Segment $1.5B" names no business to cite
    for s in rows[:3]:
        cur, prev = s.get("current_revenue"), s.get("previous_revenue")
        yoy = None
        try:
            if prev:
                yoy = (float(cur) - float(prev)) / abs(float(prev)) * 100.0
        except (TypeError, ValueError, ZeroDivisionError):
            yoy = None
        # Values are MILLIONS on every report (old and new); the `revenue_unit` beside them
        # used to read "Billions" ("iPhone 209,586Billions"), so format, never append it.
        # An unknown currency carries no "$" (final review 2026-10-09); the header names it.
        curs = _fmt_millions_usd(cur, reng.get("reporting_currency"), unknown_prefix="")
        piece = f"{s.get('name', '?')} {curs}" if curs else f"{s.get('name', '?')}"
        yoys = _f_num(yoy, "{:+.0f}")
        if yoys is not None:
            piece += f" ({yoys}% YoY)"
        parts.append(piece)
    if parts:
        lag = _engine_year_lag(report)
        out.append(
            "REVENUE ENGINE" + _engine_currency_note(reng) + ": " + "; ".join(parts)
            + (f" (FY{lag[0]}, not FY{lag[1]})" if lag else "")
        )
    return out


#: "P/B (1.47x sector avg 1.66)" on the wire, "industry avg" once peer-worded.
_PEER_MULTIPLE_RE = re.compile(r"\((\d+(?:\.\d+)?)x (?:sector|industry) avg\b")
#: How far P/B's premium may sit above ROE's and still be the same premium.
_PB_MATCHES_ROE_RATIO = 1.10
#: A Growth row's printed rate, and how close a history point must sit to be that rate: both
#: are rounded to one decimal, so the same rate can differ by 0.1.
_GROWTH_RATE_RE = re.compile(r"[+-]?\d[\d,]*(?:\.\d+)?%")
_GROWTH_RATE_MATCH = 0.15


def _growth_row_year(metric: Dict[str, Any]) -> Optional[str]:
    """The fiscal year whose rate a Growth row prints, None when that can't be shown. The card is
    annual on purpose, and without the year a thesis read a rate ten months old as today's ("if
    EPS growth moderates from +1.4%", beside +46.9% in the latest quarters). The printed rate and
    `annual_history` are built apart, and the snapshot is cached for a day, so the year comes
    from the point that holds the printed rate: a "—" row, or a rate no point holds, stays plain."""
    text = metric.get("value")
    if not isinstance(text, str) or not _GROWTH_RATE_RE.fullmatch(text.strip()):
        return None
    shown = float(text.strip().rstrip("%").replace(",", ""))
    years = []
    for point in metric.get("annual_history") or []:
        if not isinstance(point, dict):
            continue
        year, value = str(point.get("period")).strip(), point.get("value")
        if not (year.isdigit() and len(year) == 4):
            continue
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            continue
        if abs(value - shown) < _GROWTH_RATE_MATCH:
            years.append(year)
    return max(years) if years else None


def _growth_year_tag(card_title: Any, metric: Dict[str, Any]) -> str:
    year = _growth_row_year(metric) if card_title == "Growth" else None
    return f" FY{year}" if year else ""


def _pb_premium_line(cards: Any) -> Optional[str]:
    """For a covered financial whose P/B premium is its ROE premium, the rule that stops one fact
    counting on both sides: JPM's bull case cited ROE at 1.42x peers while its bear case called
    P/B at 1.47x "stretched". None when either multiple is missing, or P/B has no premium, or the
    return does not beat peers: a premium on an average return is the case for "stretched"."""
    multiples: Dict[str, float] = {}
    for card in cards if isinstance(cards, list) else []:
        for metric in (card.get("metrics") or []) if isinstance(card, dict) else []:
            label = str(metric.get("label") or "") if isinstance(metric, dict) else ""
            found = _PEER_MULTIPLE_RE.search(label)
            if found and label.startswith("P/B"):
                multiples["pb"] = float(found.group(1))
            elif found and "(ROE)" in label:
                multiples["roe"] = float(found.group(1))
    pb, roe = multiples.get("pb"), multiples.get("roe")
    if pb is None or roe is None or pb <= 1.0 or roe <= 1.0 or pb > roe * _PB_MATCHES_ROE_RATIO:
        return None
    return (
        f"  P/B is {pb:.2f}x peers and ROE is {roe:.2f}x peers: the premium matches the higher "
        "return, so never call the valuation stretched or overvalued on P/B."
    )


#: The period a card's figures cover, by card title. Unsaid, a trailing margin was written as a
#: fiscal year's ("FY2025 net margin of -20.09%" on INTC, whose FY2025 was -0.5%). The Growth
#: rows carry their own year (`_growth_year_tag`).
_CARD_PERIOD_WORDS = {
    "Profitability": "trailing twelve months",
    "Valuation": "trailing twelve months",
    "Health": "latest balance sheet",
    "Financial Health": "latest balance sheet",
}


def _card_period_tag(card: Dict[str, Any], shown: List[Dict[str, Any]]) -> str:
    """" (trailing twelve months)" after a card's rows, naming the rows on another basis: a
    valuation row reconstructed from a fiscal year (`current_period`), and a margin served from
    one, which is the only margin row with no `current_value` on a card that has them."""
    title = str(card.get("title") or "").strip()
    words = _CARD_PERIOD_WORDS.get(title)
    if not words or not shown:
        return ""
    has_current = any("current_value" in m for m in shown)
    other: List[str] = []
    for m in shown:
        label = _clean_metric_label(str(m.get("label") or ""))
        if "health" in title.lower() and "interest coverage" in label.lower():
            # Said only when the row is shown: a bank's card withholds it.
            other.append(f"{label} trailing twelve months")
            continue
        fiscal = m.get("current_period")
        if isinstance(fiscal, str) and fiscal.strip():
            other.append(f"{label} {fiscal.strip()}")
        elif (has_current and "margin" in label.lower() and "current_value" not in m
              and str(m.get("value") or "").strip() not in ("", "—", "N/A", "N/M")):
            other.append(f"{label} last fiscal year")
    return f" ({words}{'; except ' + ', '.join(other) if other else ''})"


def _digest_fundamentals(report: Dict[str, Any]) -> List[str]:
    """Fundamentals & Growth (cards + overall) — sector-relative framing lives
    in EVIDENCE; here we give the card values + the headline rollup."""
    excluded = bool(_excluded_rows_of(report))
    out: List[str] = []
    card_strs: List[str] = []
    for c in (report.get("fundamental_metrics") or []):
        if not isinstance(c, dict):
            continue
        stars = c.get("star_rating")
        # An INDUSTRY median keeps the wire words "sector avg" in its label; name it the
        # industry's here, as the EVIDENCE block does (`app/utils/peer_wording.py`). The
        # model-only renames ("Insider Ownership" = 100 − free float) ride the same helper.
        shown = [
            m for m in (c.get("metrics") or [])
            if isinstance(m, dict) and not (excluded and names_excluded_metric(m.get("label")))
        ]
        mstr = ", ".join(
            f"{report_model_metric_name(SimpleNamespace(name=m.get('label', '?'), peer_level=m.get('peer_level')))}"
            f"{_growth_year_tag(c.get('title'), m)} {m.get('value', '?')}"
            for m in shown
        )
        # A card rated 0 is NOT rated (a bank's / insurer's Financial Health card keeps one
        # comparable row, 2026-10-07): "Health 0/5" would read as the worst possible score to
        # the thesis and critical-factors syntheses. Mirrors the collector's
        # `_format_snapshot_card_values` "(unrated)".
        if isinstance(stars, int) and not isinstance(stars, bool):
            star_s = f" {stars}/5" if stars > 0 else " unrated"
        else:
            star_s = ""
        card_strs.append(f"{c.get('title', '?')}{star_s} [{mstr}]{_card_period_tag(c, shown)}")
    if card_strs:
        out.append("FUNDAMENTALS & GROWTH: " + " | ".join(card_strs))
    pb_premium = _pb_premium_line(report.get("fundamental_metrics")) if excluded else None
    if pb_premium:
        out.append(pb_premium)
    oa = report.get("overall_assessment") or {}
    avg = _f_num(oa.get("average_rating"), "{:.1f}")
    if avg is not None:
        out.append(
            f"  Overall fundamentals: {avg}/5 avg "
            f"({oa.get('strong_count', 0)} strong / {oa.get('weak_count', 0)} weak metrics)"
        )
    return out


def _digest_forecast(report: Dict[str, Any]) -> List[str]:
    """Future Forecast."""
    out: List[str] = []
    rf = report.get("revenue_forecast") or {}
    bits: List[str] = []
    # Each rate with the fiscal years it spans (2026-11-14): revenue runs from the last
    # reported year and EPS from the first forecast year, so side by side and unlabelled the
    # thesis read "+12.8% revenue vs +5.0% EPS" as margin compression when both grew 5% a
    # year over the same years. Without a span (older reports) 0.0 is the wire's "no rate".
    rates = [
        (label, _stored_rate(rf, key, span_key))
        for label, key, span_key in (("revenue CAGR", "cagr", "cagr_span"),
                                     ("EPS CAGR", "eps_growth", "eps_growth_span"))
    ]
    for label, stored in rates:
        if stored is None:
            continue
        rate, span = stored
        text = _f_num(rate, "{:+.1f}")
        if text is not None:
            bits.append(f"{label} {text}%" + (f" over {span}" if span else ""))
    spans = {stored[1] for _label, stored in rates if stored is not None and stored[1]}
    if len(spans) > 1:
        bits.append("the two CAGRs cover different years: never compare them")
    # "unknown" (no transcript on file) is not a stance — the card hides it.
    if rf.get("management_guidance") in ("raised", "maintained", "lowered"):
        bits.append(f"guidance {rf['management_guidance']}")
    beat = _beat_summary_text(rf)
    if beat:
        bits.append(beat.lower())  # "beat 6 of 8"
    if bits:
        out.append("FUTURE FORECAST: " + ", ".join(bits))
    return out


def _digest_insider(report: Dict[str, Any]) -> List[str]:
    """Insider & Management."""
    out: List[str] = []
    idata = report.get("insider_data") or {}
    if idata.get("unavailable"):
        # A FAILED fetch, not a quiet year: no counts, and nothing to infer from them.
        out.append(
            "INSIDER: unavailable (the insider trading data could not be loaded) — make no "
            "claim about insider buying, selling or their absence."
        )
        idata = {k: v for k, v in idata.items() if k == "capital_allocation"}
    sent = idata.get("sentiment")
    tx_strs = [
        f"{insider_count_text(t)} ({t.get('value', '?')})"
        for t in (idata.get("transactions") or []) if isinstance(t, dict)
    ]
    if sent or tx_strs:
        seg = f"INSIDER ({idata.get('timeframe', 'recent')}): {sent or 'n/a'}"
        if tx_strs:
            seg += " — " + ", ".join(tx_strs)
        notes = insider_prompt_notes(idata.get("transactions"))
        if notes:
            seg += ". " + " ".join(notes)
        out.append(seg)
    ca = idata.get("capital_allocation")
    if isinstance(ca, dict):
        ca_bits: List[str] = []
        # False = the yields could not be put in one currency (2026-12-20): the 0.0 on the
        # wire, and the buyback verdict read off it, are placeholders.
        yields_known = ca.get("yields_known") is not False
        if ca.get("buyback_status") and yields_known:
            ca_bits.append(f"buybacks {ca['buyback_status']}")
        dy = _f_num(ca.get("dividend_yield"), "{:.1f}") if yields_known else None
        if dy is not None and (ca.get("dividend_yield") or 0) > 0:
            ca_bits.append(f"div yield {dy}%")
        scc = (
            _f_num(ca.get("share_count_change"), "{:+.1f}")
            if _share_count_change_known(ca) else None
        )
        if scc is not None:
            # share_count_change spans the whole series (oldest→newest, up to
            # ~2yr), NOT year-over-year — cite where the window STARTS so the narrative
            # doesn't annualize it: the oldest point that REPORTS a count (the SoC
            # summary's own rule — an edge quarter can ship `shares_outstanding: null`, a
            # refused vendor artifact or an unreported count, and naming it would claim a
            # quarter the figure does not span). The END is not named ("since <start>", as
            # the iOS card says it): the newest point can carry an EPS ESTIMATE drawn for
            # the chart only, which the summary's change skips (round-5 review 2026-10-08),
            # so the newest point is not always where the figure ends.
            dps = [
                d for d in (ca.get("data_points") or [])
                if isinstance(d, dict)
                and isinstance(d.get("shares_outstanding"), (int, float))
                and not isinstance(d.get("shares_outstanding"), bool)
                and d["shares_outstanding"] > 0
            ]
            if len(dps) >= 2:
                ca_bits.append(f"share count {scc}% since {dps[0].get('period')}")
            else:
                ca_bits.append(f"share count {scc}%")
        if ca_bits:
            out.append("  Capital allocation: " + ", ".join(ca_bits))
    return out


def _about_usd_millions(value: Any) -> Optional[str]:
    """A disclosure total held in MILLIONS as a short amount: 4.17 → "$4.2M", 0.04 → "$40K"
    (never "$0.0M"). None when missing, negative or not finite."""
    v = _num_or_none_np(value)
    if v is None or v < 0:
        return None
    if v == 0:
        return "$0"
    if v < 0.9995:
        return f"${max(1, round(v * 1000)):.0f}K"
    if v < 99.95:
        return f"${v:.1f}M"
    return f"${v:.0f}M" if v < 999.5 else f"${v / 1000:.1f}B"


def _congress_digest(hms: Any) -> Optional[str]:
    """Congress's side of the card, None when it shows no trades. The dollars ride beside the
    head counts: told only the counts, the model contradicted the card's own "Net" pill
    (INTC, 4 buyers with $4.2M against 6 sellers with $0.1M)."""
    cg = hms.get("congress") if isinstance(hms, dict) else None
    if not isinstance(cg, dict) or not (cg.get("num_buyers") or cg.get("num_sellers")):
        return None
    buyers, sellers = cg.get("num_buyers") or 0, cg.get("num_sellers") or 0
    bought = _about_usd_millions(cg.get("total_buys_in_millions"))
    sold = _about_usd_millions(cg.get("total_sells_in_millions"))
    dollars = (
        f" ({bought} bought, {sold} sold)"
        if bought and sold and (bought, sold) != ("$0", "$0") else ""
    )
    partial = ", partial data" if hms.get("congress_unavailable") is True else ""
    return (
        f"Congress {buyers} buyer{'' if buyers == 1 else 's'} / "
        f"{sellers} seller{'' if sellers == 1 else 's'}{dollars}, "
        f"net {cg.get('net_direction', '?')} ({cg.get('period', '12mo')}{partial})"
    )


def _short_selling_digest(hms: Any) -> Optional[str]:
    """Short selling's side of the card, None when it has no printable figure."""
    si = hms.get("short_interest") if isinstance(hms, dict) else None
    if not isinstance(si, dict):
        return None
    sbits: List[str] = []
    pf = _num_or_none_np(si.get("percent_of_float"))
    if pf is not None:
        # Deterministic severity by % of float (industry convention): <10 low, 10-20
        # elevated, 20-30 high/squeeze-watch, 30+ extreme. Feed the LABEL to the model so
        # flagging doesn't rely on it comparing numbers itself.
        lvl = ("extreme" if pf >= 30 else "high" if pf >= 20
               else "elevated" if pf >= 10 else "low")
        sbits.append(f"{pf:.1f}% of float [{lvl}]")
    dtc = _num_or_none_np(si.get("days_to_cover"))
    if dtc is not None:
        sbits.append(f"{dtc:.1f}d to cover")
        if dtc >= 5:
            sbits.append("shorts hard to unwind (squeeze fuel)")
    ch = _num_or_none_np(si.get("change_3m"))
    if ch is not None:
        # WHAT rose is said here: a bare "up 33% vs 3mo" became "the stock is up 33%" on JOBY,
        # which had fallen 28% (2026-12-08). Word form, so the evidence carries no minus sign.
        way = "flat" if round(abs(ch)) == 0 else f"{'up' if ch > 0 else 'down'} {abs(ch):.0f}%"
        sbits.append(f"shares sold short {way} vs 3mo")
    # UI label is "Short Selling" (data field stays short_interest).
    return "Short selling " + ", ".join(sbits) if sbits else None


def _digest_hidden_signals(report: Dict[str, Any]) -> List[str]:
    """Hidden Market Signals — congressional trades + short interest."""
    hms = report.get("hidden_market_signals")
    if not isinstance(hms, dict):
        return []
    congress, short = _congress_digest(hms), _short_selling_digest(hms)
    if congress is None and hms.get("congress_unavailable") is True:
        # A failed feed, not a quiet year: silence here would read as "no trades".
        congress = "Congress data unavailable, do not comment on it"
    bits = [b for b in (congress, short) if b]
    return ["HIDDEN SIGNALS: " + "; ".join(bits)] if bits else []


# What a concentration label was measured on, said beside it so the model never reads a
# market-cap or revenue-share HHI of LISTED companies as the whole industry's structure.
_CONCENTRATION_BASIS_WORDS = {
    "revenue_share": "by revenue share of listed companies",
    "peer_revenue_share": "by revenue share of a peer set",
    "market_cap": "by market cap of listed companies",
}
# %/yr. A stored rate beyond this is a corrupt value, not an industry's growth.
_MARKET_GROWTH_MAX_ABS = 1000.0


def _window_year(v: Any) -> Optional[int]:
    """A calendar year (1900-2100) from an int, an integral float or a 4-digit string; else None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, float):
        if not math.isfinite(v) or not v.is_integer():
            return None
        v = int(v)
    elif isinstance(v, str):
        s = v.strip()
        if not (len(s) == 4 and s.isascii() and s.isdigit()):
            return None
        v = int(s)
    if not isinstance(v, int):
        return None
    return v if 1900 <= v <= 2100 else None


def _market_structure_bits(md: Dict[str, Any]) -> List[str]:
    """The moat digest's market-structure pieces (owner decision 2026-10-22, "Measured only").

    The growth rate is said as what it is — a nominal US industry rate over its measured window
    ("US industry growth +0.9%/yr nominal 2017-24") — never "CAGR", which the bear case read as
    a forward market forecast, and never a TAM figure (the card shows the measured one; a
    projection here would put a number in the thesis the reader never sees). The lifecycle is
    named as a reading OF that rate, and only beside it: without a rate the phase is the
    classifier's no-signal default. An 'unknown' concentration is left out — it is not a
    structure, and "fragmented" used to double as "unknown"."""
    bits: List[str] = []
    conc = md.get("concentration")
    conc = conc.strip() if isinstance(conc, str) else ""
    if conc and conc.lower() != "unknown":
        basis = _CONCENTRATION_BASIS_WORDS.get(md.get("concentration_basis"))
        bits.append(f"{conc} {basis}" if basis else conc)

    rate = md.get("cagr_5yr")
    growth: Optional[float] = None
    if isinstance(rate, (int, float)) and not isinstance(rate, bool):
        f = float(rate)
        if math.isfinite(f) and abs(f) <= _MARKET_GROWTH_MAX_ABS:
            growth = round(f, 1) or 0.0   # never "-0.0" (it reads as a decline)
    if growth is not None:
        # A legacy 'global' row is a retired grounded figure: its rate was not a US one.
        scope = "" if str(md.get("tam_scope") or "").strip().lower() == "global" else "US "
        start = _window_year(md.get("cagr_start_year"))
        end = _window_year(md.get("cagr_end_year"))
        window = ""
        if start is not None and end is not None and start < end:
            window = f" {start}-{end % 100:02d}" if start // 100 == end // 100 else f" {start}-{end}"
        bits.append(f"{scope}industry growth {growth:+.1f}%/yr nominal{window}")
        phase = md.get("lifecycle_phase")
        if isinstance(phase, str) and phase.strip():
            bits.append(f"lifecycle by that rate: {phase.strip().replace('_', ' ')}")
    return bits


def _digest_moat(report: Dict[str, Any]) -> List[str]:
    """Industry & Competitive Moat."""
    out: List[str] = []
    moat = report.get("moat_competition") or {}
    dims = moat.get("dimensions") or []
    dim_strs: List[str] = []
    # Measured pillars only, each with its INDUSTRY peer when one exists: an AI-estimated
    # pillar carries no number here, so the thesis can never cite it as a moat signal
    # (owner decision 2026-10-28), and a placeholder / AI peer is never a comparison.
    for d in _measured_moat_dims(dims):
        sc = _f_num(d.get("score"), "{:.1f}")
        if sc is None:
            continue
        piece = f"{d.get('name', '?')} {sc}"
        if _has_industry_peer(d):
            piece += f" (peer {_f_num(d.get('peer_score'), '{:.1f}')})"
        dim_strs.append(piece)
    if dim_strs:
        out.append("MOAT (0-10, measured, focal vs industry peer): " + ", ".join(dim_strs))
    verdict = _moat_verdict_line(moat)
    if verdict:
        out.append(verdict)
    estimated = [
        str(d.get("name")) for d in dims
        if isinstance(d, dict) and d.get("source") != "deterministic" and d.get("name")
    ]
    if estimated:
        out.append("  Moat pillars not measured (AI estimates, never cite): "
                   + ", ".join(estimated))
    md = moat.get("market_dynamics") or {}
    if isinstance(md, dict):
        mbits = _market_structure_bits(md)
        if mbits:
            out.append("  Market structure: " + "; ".join(mbits))
    comp_strs: List[str] = []
    rows = _competitor_rows(moat)
    for cp in rows[:3]:
        piece = _competitor_name(cp)
        cs = _competitor_score(cp)
        if cs is not None:
            piece += f" {cs:.1f}/10"
        if cp.get("threat_level"):
            piece += f" {cp['threat_level']} threat"
        comp_strs.append(piece)
    if comp_strs:
        order = (
            "most direct first" if _competitors_are_direct(moat)
            else "highest threat first"
        )
        out.append(f"  Competitors ({order}): " + ", ".join(comp_strs))
        # Computed over the FULL list, so a biggest threat past row 3 still reaches
        # the thesis (it used to be sliced away on a most-direct-first list).
        for line in _competitor_focus_lines(moat):
            out.append("  " + line)
    return out


def _digest_macro(report: Dict[str, Any]) -> List[str]:
    """Macro & Geopolitical — only surface when MATERIAL (High or above).
    Low/elevated macro is background noise, never a thesis-driving point.
    (Price Action wants the ungated risk factors, so it reads macro_data
    directly rather than through this gated formatter.)"""
    out: List[str] = []
    macro = report.get("macro_data") or {}
    threat = str(macro.get("overall_threat_level") or "").strip().lower()
    if threat in _MATERIAL_MACRO_THREATS:
        rfs = [r for r in (macro.get("risk_factors") or []) if isinstance(r, dict)]
        # Rank by severity first (the high+ factors are what matter),
        # then by impact as a tiebreaker.
        rfs.sort(
            key=lambda r: (
                _MACRO_SEVERITY_RANK.get(str(r.get("severity") or "").lower(), 0),
                r.get("impact") or 0.0,
            ),
            reverse=True,
        )
        top_rf = rfs[:2]
        seg = f"MACRO threat: {threat}"
        if top_rf:
            seg += " — " + ", ".join(
                f"{r.get('title', '?')} ({r.get('severity', '?')})" for r in top_rf
            )
        out.append(seg)
    return out


def _digest_wall_street(report: Dict[str, Any]) -> List[str]:
    """Wall Street Consensus."""
    out: List[str] = []
    ws = report.get("wall_street_consensus") or {}
    bits = []
    # `rating` defaults to "hold" from `_consensus_to_key(None)`; only a published
    # one is a fact the executive summary may lean on.
    if ws.get("rating") and wall_street_has_analyst_coverage(ws):
        bits.append(f"consensus {str(ws['rating']).replace('_', ' ')}")
    cur, tgt = ws.get("current_price"), ws.get("target_price")
    upside = None
    try:
        if cur and tgt:
            upside = (float(tgt) - float(cur)) / float(cur) * 100.0
    except (TypeError, ValueError, ZeroDivisionError):
        upside = None
    ups, tgts = _f_num(upside, "{:+.0f}"), _f_num(tgt, "{:.0f}")
    if ups is not None and tgts is not None:
        bits.append(f"target ${tgts} ({ups}% vs current)")
    # Same class as the defaulted "hold": "fair_value" with no DCF behind it is
    # not a verdict the executive summary may lean on.
    caydex = _caydex_estimate_line(ws)
    if caydex:
        # The published estimate as a GAP, never the internal verdict label (hard rule 4).
        bits.append(caydex.replace(" (a DCF model estimate, shown on this card)", "")
                    + " (a published model estimate, not a verdict: state it only as this gap)")
    elif ws.get("valuation_status") and _dcf_measured(ws):
        bits.append(str(ws["valuation_status"]))
    up, down = ws.get("momentum_upgrades"), ws.get("momentum_downgrades")
    if isinstance(up, int) and isinstance(down, int) and (up or down):
        bits.append(f"momentum {up} upgrades / {down} downgrades (12mo)")
    if bits:
        out.append("WALL STREET: " + ", ".join(bits))
    return out


# Stable registry — keys are the module names the cross-section wiring uses.
# `_DIGEST_ORDER` reproduces the original 1→8 top-to-bottom sequence so the
# concatenated digest is byte-identical to the pre-refactor output.
_DIGEST_FORMATTERS: Dict[str, Callable[[Dict[str, Any]], List[str]]] = {
    "price_action": _digest_price_action,
    "revenue_engine": _digest_revenue_engine,
    "fundamentals": _digest_fundamentals,
    "forecast": _digest_forecast,
    "insider": _digest_insider,
    "moat": _digest_moat,
    "macro": _digest_macro,
    "wall_street": _digest_wall_street,
    "hidden_signals": _digest_hidden_signals,
}
_DIGEST_ORDER: List[str] = list(_DIGEST_FORMATTERS)


def build_module_digest(report: Dict[str, Any]) -> str:
    """Compact, number-rich digest of every FINAL Deep Dive module verdict
    on the assembled `report`. Feeds `synthesize_core_thesis` /
    `synthesize_critical_factors` so the thesis can rank signals across ALL
    modules (moat, competition, macro, Wall Street, forecast, price catalyst,
    insiders, segments) and cite the exact numbers the user sees in each
    section.

    Defensive by construction: any module that errors or is empty is simply
    omitted — a partial digest is fine, a crash is not.
    """
    lines: List[str] = []
    for name in _DIGEST_ORDER:
        try:
            lines.extend(_DIGEST_FORMATTERS[name](report) or [])
        except Exception:
            pass
    return "\n".join(lines)


def cross_section_context(report: Dict[str, Any], modules: List[str]) -> str:
    """Return ONLY the requested modules' digest lines, in registry order,
    each formatter independently defensive. Empty/quiet modules contribute
    nothing (the caller's RELATED block then collapses to ""). Used to give a
    per-section insight a SURGICAL slice of a related module's final verdict so
    the report stays internally consistent — the insight cites the SAME numbers
    the cross-module thesis does."""
    lines: List[str] = []
    for name in _DIGEST_ORDER:  # registry order, not caller order → stable
        if name not in modules:
            continue
        fmt = _DIGEST_FORMATTERS.get(name)
        if fmt is None:
            continue
        try:
            lines.extend(fmt(report) or [])
        except Exception:
            pass
    return "\n".join(lines)


def build_thesis_synthesis_prompt(
    persona: PersonaConfig,
    company_name: str,
    ticker: str,
    evidence: str,
    digest: str,
    bull_target: int,
    bear_target: int,
    excluded: bool = False,
    no_moat: bool = False,
) -> str:
    """Prompt that selects the MOST IMPORTANT bull/bear points across every
    Deep Dive module — ranked by decision-impact, grounded in the data,
    diversified so the thesis isn't four fundamental ratios. `bull_target`/
    `bear_target` (2-5 each) are computed from how many module sub-scores read
    strong/weak, so the count tracks the modules rather than defaulting to 3."""
    moat_rule = (
        "\n- MOAT: the digest's Moat verdict outranks your lens and method. A bull point may "
        "not claim a durable, wide or lasting moat or competitive advantage."
        if no_moat else ""
    )
    return f"""You are assembling the INVESTMENT THESIS — the Bull Case and Bear Case — for {company_name} ({ticker}) as {persona.display_name}.

Two blocks of FINAL, verified data are below. EVIDENCE carries the fundamentals and sector context; MODULE DIGEST carries the headline verdict of every other Deep Dive module (price movement & catalyst, revenue segments, forward forecast & guidance, insider activity, competitive moat, competitors, macro threat, Wall Street consensus).

EVIDENCE (fundamentals, sector, analyst, insider, segments — verified):
{evidence}

MODULE DIGEST (final verdicts the user sees in each Deep Dive section — verified):
{digest}

PERSONA LENS: {persona.narrative_lens or "your investment philosophy"}
{_lens_directive(persona, want_bull=True, want_bear=True, want_metrics=True, excluded=excluded)}

YOUR JOB — think hard, then surface ONLY the most important points:
Pick the {bull_target} STRONGEST reasons to OWN this stock (bull_case) and the {bear_target} STRONGEST reasons to AVOID/worry about it (bear_case). Imagine a portfolio manager with 30 seconds: what actually moves the buy/hold/sell decision?

SELECTION RULES (strict):
- Rank EVERY candidate signal across BOTH blocks by decision-impact = magnitude × how far it deviates from sector / peers / its own history × how much it changes the thesis. Keep only the top few. Discard the merely-fine.
- Return EXACTLY {bull_target} bull and {bear_target} bear points — these counts were computed from how many distinct dimensions show genuinely strong (bull) or weak (bear) signals. Fill every slot with a distinct, grounded point; never pad with filler, never repeat a point, never merge two into one to hit the count. Each must be razor-sharp.
- DIVERSIFY across modules — take at most ~2 points from any single module. A bull_case made of four valuation/margin ratios is a FAILURE: when the real signal is a wide moat, a price catalyst, raised guidance, a critical macro threat, heavy insider selling, or a strong Wall Street target, that is what belongs here. A quiet/neutral module contributes nothing — skip it.
- Each point ≤22 words, plain English, no hedging, no clichés. Lead with the number/verdict.
- SELF-CONTAINED — label the SIGNAL, not just the number: each bullet renders alone with NO section header, so name what each figure measures. Write "10 insider sales by 4 people vs 1 buy", not a bare "10 sales vs 1 buy"; "analyst target +18%", not just "+18%". The reader must be able to tell which Deep Dive signal each point comes from (insider, analyst, moat, guidance, macro, segment, etc.).
- GROUNDING — STRICT: every number or named verdict you cite MUST appear verbatim in the EVIDENCE or MODULE DIGEST above (e.g. 'Cost Advantage moat 8.5 vs peer 7.0', 'analyst target +18%', 'Extreme -12% move on guidance cut', 'Critical macro threat', '70.51% gross margin', '4.21 D/E'). NEVER invent or recompute a number. A generic point with no concrete number/verdict is NOT acceptable.
- PERIODS — a trailing-twelve-month figure is never a fiscal-year figure: never put a year on it. Never join one year's growth with another year's.
- Never name yourself, the underlying model, or any AI provider.{moat_rule}

Return ONLY valid JSON (no markdown fences, no commentary):

{{
  "bull_case": ["<point 1>", "<point 2>"],
  "bear_case": ["<point 1>", "<point 2>"]
}}"""


def _clean_thesis_points(raw: Any) -> List[str]:
    """Coerce a model-returned list into clean, capped bullet strings.
    Caps at 5 (matches `_sanitize_thesis` in the collector)."""
    if not isinstance(raw, list):
        return []
    out: List[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        # Strips quotes / markdown / scaffold labels; the metric's name stays.
        cleaned = _post_process(item, keep_label=True)
        if cleaned:
            # Self-label insider buy/sell bullets so they're readable headerless.
            out.append(ensure_insider_label(cleaned))
    return out[:5]


# A moat claim in a bull point. The bare nouns follow only the durability words: "Strong Cost
# Advantage 6.8", "Wide branch network" and "Strong Brand Power" are honest, and the first is the
# one moat point the verdict line allows. The verdict's own words about the brand and the network
# are left to the prompt.
_MOAT_CLAIM_RE = re.compile(
    r"\b(?:durable|wide|lasting|enduring|sustainable|sustained|entrenched|strong|deep|formidable"
    r"|robust|solid)[\s-]+(?:\w+[\s-]+){0,2}?(?:moats?|competitive[\s-]+(?:advantages?|edges?))\b"
    r"|\b(?:durable|lasting|enduring|sustainable|entrenched)[\s-]+(?:\w+[\s-]+){0,2}?"
    r"(?:advantages?|edges?|franchises?|brands?)\b"
    r"|\b(?:moats?|competitive[\s-]+(?:advantages?|edges?))\s+(?:is|are|remains?|stays?|looks?)\s+"
    r"(?:\w+\s+)?(?:durable|wide|strong|lasting|robust|solid)\b",
    re.I,
)


def _without_moat_claims(points: List[str], ticker: str) -> List[str]:
    """``points`` without those claiming a moat the report's verdict denies. May return nothing:
    a synthesized side left empty keeps the Stage A thesis, which `_gate_stage_a_moat_claims`
    then reads."""
    kept = [point for point in points if _MOAT_CLAIM_RE.search(point[:600]) is None]
    if len(kept) < len(points):
        logger.warning(
            "[thesis-moat-claim] %s: dropped %d of %d bull point(s) claiming a moat the verdict "
            "denies", ticker, len(points) - len(kept), len(points),
        )
    return kept


def _gate_stage_a_moat_claims(report: Dict[str, Any], ticker: str) -> None:
    """Every way out of the synthesis, a kept Stage A thesis included: Stage A writes before the
    verdict exists, beside its own AI pillars. A side it would empty stays, at ERROR: an empty
    side reads as a failed thesis and refunds a 20-credit report over one sentence."""
    try:
        thesis = report.get("core_thesis")
        bull = thesis.get("bull_case") if isinstance(thesis, dict) else None
        if not isinstance(bull, list) or not _moat_is_none(report.get("moat_competition")):
            return
        points = [p for p in bull if isinstance(p, str)]
        kept = _without_moat_claims(points, ticker)
        if kept:
            thesis["bull_case"] = kept
        elif points:
            logger.error(
                "[thesis-moat-claim] %s: every bull point claims a moat the verdict denies; "
                "keeping them rather than emptying the side", ticker,
            )
    except Exception as e:  # noqa: BLE001 — a filter must never cost the report its thesis
        logger.warning(
            "[thesis-moat-claim] %s: gate failed (%s: %s), thesis kept as it was",
            ticker, type(e).__name__, e,
        )


# Signal thresholds on the 0-10 module sub-scores: a dimension is a "strong"
# (bull) signal at/above _BULL_SIGNAL and a "weak" (bear) signal at/below
# _BEAR_SIGNAL. Everything between is a quiet/neutral module that contributes
# no thesis point. Tunable.
_BULL_SIGNAL = 7.5
_BEAR_SIGNAL = 4.0
_SCORING_VITALS = (
    "valuation", "moat", "financial_health", "profitability", "revenue",
    "insider", "macro", "forecast", "wall_street", "capital_allocation",
)


def _thesis_target_counts(report: Dict[str, Any]) -> Tuple[int, int]:
    """Return (bull_target, bear_target) for the Bull/Bear thesis, derived from
    the SAME ten module sub-scores that drive the headline score.

    Counts how many of the ten 0-10 vital sub-scores read strong (≥ _BULL_
    SIGNAL → a bull point) or weak (≤ _BEAR_SIGNAL → a bear point). Clamped to
    the UI's 2-5 range: a quiet stock yields 2/2, a stock with many strong/weak
    fronts up to 5/5. This is what makes the number of bullets track the Deep
    Dive modules instead of clustering at 3.

    NOTE: the four Fundamentals-card vitals (valuation, financial_health,
    profitability, revenue) are counted INDEPENDENTLY here even though they are
    correlated "quality vs industry" signals — a uniformly strong/weak balance
    sheet can trip up to four points on one theme. The [2,5] clamp plus the
    synthesis prompt's ~2-points-per-module rule bound the resulting inflation;
    this is an intentional "count tracks the modules" choice, not a bug.

    Recent Price Movement is deliberately EXCLUDED — it is momentum, not a
    quality signal, and (like the headline score) must not drive the count. A
    material price catalyst can still surface as a thesis POINT via the module
    digest; it just doesn't inflate the target count.
    """
    vitals = report.get("_scoring_inputs") or report.get("key_vitals") or {}
    bull = 0
    bear = 0
    for name in _SCORING_VITALS:
        score = _vital_score(vitals, name)
        if score is None:
            continue
        if score >= _BULL_SIGNAL:
            bull += 1
        elif score <= _BEAR_SIGNAL:
            bear += 1

    return (max(2, min(5, bull)), max(2, min(5, bear)))


async def synthesize_core_thesis(
    report: Dict[str, Any],
    persona: PersonaConfig,
    gemini: GeminiClient,
    evidence: str,
) -> None:
    """Rewrite `report['core_thesis']` with the 2-4 strongest bull/bear
    points drawn across ALL Deep Dive modules. Mutates in place.

    Only overwrites when synthesis yields a COMPLETE thesis (both sides
    non-empty); otherwise the Stage A thesis already on `report` stays as
    the fallback. Never raises — a failed synthesis just leaves the
    existing thesis untouched, bar a moat claim the verdict denies and a
    reason given to an insider's trade.
    """
    await _synthesize_core_thesis(report, persona, gemini, evidence)
    _gate_stage_a_moat_claims(report, report.get("symbol", "?"))
    _gate_thesis_readings(report, report.get("symbol", "?"))


async def _synthesize_core_thesis(
    report: Dict[str, Any],
    persona: PersonaConfig,
    gemini: GeminiClient,
    evidence: str,
) -> None:
    ticker = report.get("symbol", "?")
    excluded = bool(_excluded_rows_of(report))
    try:
        digest = build_module_digest(report)
        if not digest.strip():
            return  # nothing extra to synthesize from; keep Stage A thesis

        company_name = report.get("company_name") or ticker
        bull_target, bear_target = _thesis_target_counts(report)
        no_moat = _moat_is_none(report.get("moat_competition"))
        prompt = build_thesis_synthesis_prompt(
            persona, company_name, ticker, evidence, digest,
            bull_target, bear_target, excluded=excluded, no_moat=no_moat,
        )
        result = await gemini.generate_json(
            prompt=prompt,
            system_instruction=persona.system_prompt,
            usage_tag=f"report_thesis:{ticker}:{persona.key}",
            **synthesis_model_kwargs(),
        )
        parsed = parse_stage_a_response(
            result.get("text") or "",
            what="Thesis synthesis", ticker=ticker, persona=persona.key,
            finish=result.get("finish_reason"),
        )
        if not isinstance(parsed, dict):
            logger.warning(
                f"Thesis synthesis returned unparseable JSON for {ticker}; "
                f"keeping Stage A thesis."
            )
            return

        bull = _clean_thesis_points(parsed.get("bull_case"))
        bear = _clean_thesis_points(parsed.get("bear_case"))
        if excluded:
            bull, bear = without_excluded_metrics(bull), without_excluded_metrics(bear)
        if no_moat:
            bull = _without_moat_claims(bull, ticker)
        if not bull or not bear:
            # An incomplete thesis is worse than the Stage A one — keep it.
            logger.info(
                f"Thesis synthesis for {ticker} returned an incomplete thesis "
                f"({len(bull)} bull / {len(bear)} bear); keeping Stage A thesis."
            )
            return

        report["core_thesis"] = {"bull_case": bull, "bear_case": bear}
        logger.info(
            f"Core thesis synthesized for {ticker}: "
            f"{len(bull)} bull / {len(bear)} bear (cross-module)."
        )
    except Exception as e:
        logger.warning(
            f"Thesis synthesis failed for {ticker}: "
            f"{type(e).__name__}: {e}"
        )
        # keep Stage A thesis


# ── Critical factors synthesis (post-assembly, cross-module) ──────────
# The "Critical Factors to Watch" used to be generated in Stage A from
# fundamentals-only evidence (its example titles were all debt-themed) and
# the Stage B watch prompt only saw fundamentals — so the factors were
# redundant and the watch defaulted to "next earnings". This synthesis runs
# AFTER assembly + the thesis synthesis, reads the FINAL bear case + every
# module verdict + the macro/geopolitical events, and rewrites the factors so
# each covers a DISTINCT area with a broad, real "watch" trigger.


_VALID_CF_SEVERITY = {"high", "medium", "low"}


def _format_macro_watch_block(report: Dict[str, Any]) -> str:
    """Ungated macro/geopolitical context for critical-factor 'watch' triggers
    — threat level + every active risk factor, regardless of the high+ gating the thesis digest uses (a "watch
    the Fed / a war" trigger is relevant even at "elevated")."""
    try:
        macro = report.get("macro_data") or {}
        threat = str(macro.get("overall_threat_level") or "low").strip().lower()
        rfs = [r for r in (macro.get("risk_factors") or []) if isinstance(r, dict)]
        if threat == "low" and not rfs:
            # Also what an UNREAD macro tier looks like here: never an all-clear to build on.
            return (
                "No active macro risk factor in this report's data. Never state that the macro "
                "backdrop is benign, calm or low risk."
            )
        lines = [f"Overall macro threat: {threat}"]
        for r in rfs[:8]:
            lines.append(
                f"- {r.get('title', '?')} "
                f"({r.get('category', '?')}, {r.get('severity', '?')}, {r.get('trend', '?')})"
            )
        return "\n".join(lines)
    except Exception:
        return "Overall macro threat: n/a"


def build_critical_factors_prompt(
    persona: PersonaConfig,
    company_name: str,
    ticker: str,
    evidence: str,
    digest: str,
    bear_block: str,
    macro_watch: str,
    excluded: bool = False,
) -> str:
    """Prompt that picks the 2-3 most important forward-looking things to
    MONITOR — each on a DISTINCT Deep Dive area, with a real, varied watch
    trigger (earnings AND Fed / war / AI-sector / analyst / market)."""
    return f"""You are choosing the "Critical Factors to Watch" for {company_name} ({ticker}) as {persona.display_name} — the 2-3 most important forward-looking things an investor should MONITOR from here.

Use ALL of the data below.

EVIDENCE (company fundamentals — for grounding numbers):
{evidence}

MODULE DIGEST (final verdict of every Deep Dive module):
{digest}

BEAR CASE (the synthesized key risks — turn these into forward monitors, do NOT restate them):
{bear_block}

MACRO / GEOPOLITICAL (current threat level + active risk factors — rates, inflation, credit, commodities, etc.):
{macro_watch}

PERSONA LENS: {persona.narrative_lens or "your investment philosophy"}
{_lens_directive(persona, want_flags=True, want_metrics=False, excluded=excluded)}

Produce 2-3 critical factors. STRICT rules:
- DIVERSITY — each factor MUST cover a DIFFERENT area. NEVER two on the same theme (do NOT give two debt / free-cash-flow factors). Spread across the areas that actually matter here: balance-sheet / fundamentals · competitive moat · macro / geopolitical / Fed · growth / forecast · valuation / Wall-Street · insider activity · price / catalyst. Pick the 2-3 most decision-relevant DISTINCT areas.
- FORWARD-LOOKING — each is a thing to MONITOR going forward, not a static complaint and not a restatement of the bear case. Complement the bear case.
- WATCH TRIGGER (breadth) — the "watch" must name the REAL trigger to track, and across the 2-3 factors SPAN A MIX — do NOT make every watch "next earnings". The trigger can be company-specific (next earnings/guidance, a specific debt/FCF number) OR external: the next Fed / rate decision, an escalation or resolution of a NAMED event from the MACRO block (a war, tariffs, sanctions), a major AI / sector headline, an analyst upgrade / downgrade, or an oil / USD / yield move. Use the macro/geopolitical events above when they are the real swing factor for this company.
- GROUNDING (strict) — any number you cite MUST appear verbatim in EVIDENCE or the MODULE DIGEST. Never invent or recompute a number. A trailing-twelve-month figure is never a fiscal-year figure: never put a year on it.
- title = a short neutral monitor-area name (e.g. "Free Cash Flow", "Competitive Moat", "Fed & Rate Policy", "Geopolitical Exposure", "Growth Durability"). description = ONE sentence (≤22 words): what's notable now + why it matters, with a concrete number. watch = ONE sentence (≤22 words): what to track next + the trigger; do NOT begin with the word "Watch".
- severity: "high" | "medium" | "low" (priority to watch).
- Never name yourself, the underlying model, or any AI provider.

Return ONLY valid JSON (no markdown fences, no commentary):

{{
  "critical_factors": [
    {{"title": "...", "severity": "high|medium|low", "description": "...", "watch": "..."}}
  ]
}}"""


def _clean_critical_factors(raw: Any) -> List[Dict[str, Any]]:
    """Validate/normalize model-returned critical factors. Caps at 5
    (mirrors the assemble_report safety net); `watch` is optional."""
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        title = _post_process(str(item.get("title") or ""), keep_label=True).strip()
        desc = _post_process(str(item.get("description") or ""), keep_label=True).strip()
        if not title or not desc:
            continue
        sev = str(item.get("severity") or "medium").strip().lower()
        if sev not in _VALID_CF_SEVERITY:
            sev = "medium"
        watch: Optional[str] = None
        watch_raw = item.get("watch")
        if isinstance(watch_raw, str):
            w = _post_process(watch_raw, keep_label=True).strip()
            if w and w.lower() not in ("null", "none", "n/a"):
                watch = w
        out.append({
            "title": title[:60],
            "description": desc,
            "severity": sev,
            "watch": watch,
        })
    return out[:5]


async def synthesize_critical_factors(
    report: Dict[str, Any],
    persona: PersonaConfig,
    gemini: GeminiClient,
    evidence: str,
) -> None:
    """Rewrite `report['critical_factors']` with 2-3 forward-looking factors,
    each on a DISTINCT Deep Dive area, drawn across all modules + the Bear
    Case + the macro/geopolitical events. Mutates in place.

    Runs AFTER `synthesize_core_thesis` so it reads the FINAL bear case. Only
    overwrites when synthesis yields ≥2 valid factors; otherwise the Stage
    A/B factors already on `report` stay as the fallback, bar a reason given
    to an insider's trade. Never raises.
    """
    await _synthesize_critical_factors(report, persona, gemini, evidence)
    _gate_factor_readings(report, report.get("symbol", "?"))


async def _synthesize_critical_factors(
    report: Dict[str, Any],
    persona: PersonaConfig,
    gemini: GeminiClient,
    evidence: str,
) -> None:
    ticker = report.get("symbol", "?")
    try:
        digest = build_module_digest(report)
        bear = (report.get("core_thesis") or {}).get("bear_case") or []
        bear_block = "\n".join(
            f"- {b}" for b in bear if isinstance(b, str) and b.strip()
        ) or "(none)"
        macro_watch = _format_macro_watch_block(report)
        if not digest.strip() and bear_block == "(none)":
            return  # nothing to synthesize from; keep Stage A/B factors

        company_name = report.get("company_name") or ticker
        prompt = build_critical_factors_prompt(
            persona, company_name, ticker, evidence, digest, bear_block, macro_watch,
            excluded=bool(_excluded_rows_of(report)),
        )
        result = await gemini.generate_json(
            prompt=prompt,
            system_instruction=persona.system_prompt,
            usage_tag=f"report_factors:{ticker}:{persona.key}",
            **synthesis_model_kwargs(),
        )
        parsed = parse_stage_a_response(
            result.get("text") or "",
            what="Critical-factors synthesis", ticker=ticker, persona=persona.key,
            finish=result.get("finish_reason"),
        )
        if not isinstance(parsed, dict):
            logger.warning(
                f"Critical-factors synthesis returned unparseable JSON for "
                f"{ticker}; keeping Stage A/B factors."
            )
            return

        factors = _clean_critical_factors(parsed.get("critical_factors"))
        if len(factors) < 2:
            logger.info(
                f"Critical-factors synthesis for {ticker} returned "
                f"{len(factors)} valid factor(s); keeping Stage A/B factors."
            )
            return

        report["critical_factors"] = factors
        logger.info(
            f"Critical factors synthesized for {ticker}: "
            f"{len(factors)} (cross-module, distinct-area)."
        )
    except Exception as e:
        logger.warning(
            f"Critical-factors synthesis failed for {ticker}: "
            f"{type(e).__name__}: {e}"
        )
        # keep Stage A/B factors
