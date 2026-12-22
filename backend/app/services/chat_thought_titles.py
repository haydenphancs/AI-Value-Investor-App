"""Cay AI's thinking card shows the model's step TITLES — never its reasoning (2026-12-21).

Owner, 2026-12-21: "i don't think we need to show out details the reason, only show out the
title is good. also, when it's thinking, keep the height of the card, just change the title
only, so, title 1 to title 2 to title n. the goal is to lets user know it's thinking."

The model streams thought SUMMARIES: blocks that open with a bold heading line
("**Reviewing Salesforce's margins**") followed by paragraphs of reasoning. Until this change every
word of them went to the client live (the `reasoning` SSE frame) and was stored on the turn. That
body is a second output channel the answer's guardrails never saw live: it narrates the
instructions ("I am bypassing all conversational pre-ambles…"), may name the provider (invariant
#7), may state a figure no tool returned, and may say what it would buy. So the server now
forwards and stores TITLES only:

* a title is a WHOLE line of the form ``**…**`` (the model's own heading), taken once complete —
  its closing newline arrived, or the thought block ended (an answer token, a tool call, the end
  of the stream). A thought part that opens with ``**`` starts a new line even when the part
  before it ended mid-sentence (the parts are separate blocks, concatenated with no separator);
* each title is normalized (NFKC, invisible and control characters removed, one space between
  words) and REFUSED — dropped whole, never rewritten — when it is not a plain step name: too
  long (> ``MAX_TITLE_CHARS`` or > ``MAX_TITLE_WORDS``), characters outside a small plain-text
  set, a link, the provider / model / prompt vocabulary, advice words, or a figure (``$``, ``%``,
  or a number other than a year, a quarter or a filing name);
* a title equal to the one before it is skipped, and a turn keeps at most ``MAX_TITLES``.

A refused title never appears: the card keeps the previous title, its live step, or "Thinking…".
The body under a title is never kept anywhere — not in a frame, not in the row.

Pure, synchronous and linear in its input: it runs on the event loop once per streamed chunk.
The raw text it reads is bounded too: an unfinished line longer than any title stops being kept.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from app.services.chat_security import normalize_text

MAX_TITLE_CHARS = 64
MAX_TITLE_WORDS = 10
MAX_TITLES = 20

# A whole line holding one bold heading: "**Title**", spaces around allowed. No "*" inside, so
# "**a** and **b**" or "**bold** then text" is not a title.
_TITLE_LINE_RE = re.compile(r"^[ \t]*\*\*([^*\n]+)\*\*[ \t]*$")

# The unfinished line is kept only while it could still become a title; past this it is body
# text, and only the fact that the line is "not a title" is remembered.
_MAX_PENDING_CHARS = 4 * MAX_TITLE_CHARS + 16

# What a step name may be written with: letters and digits of any script, spaces, and plain
# punctuation. No markup, no brackets of code, no "@", "#", "<", ">", "*", "_", "|", "\", "=".
_ALLOWED_CHARS_RE = re.compile(r"^[^\W_](?:[^\W_]|[ '\u2019\-\u2013\u2014:,.&/()?!])*$")
_HAS_LETTER_RE = re.compile(r"[^\W\d_]")

# Refused vocabulary, matched as whole words on the lower-cased, apostrophe-straightened title.
_DENY_RE = re.compile(
    r"(?<!\w)(?:"
    # The provider, the model, the machinery (invariant #7: never reveal the model).
    r"gemini|openai|chatgpt|gpt(?:-?\d\w*)?|claude|anthropic|bard|deepmind|llms?"
    r"|(?:large\s+)?language\s+models?|ai\s+models?|chat\s?bots?|assistants?|cay\s+ai"
    r"|neural\s+net(?:work)?s?|training\s+data"
    # The instructions and the rules around them.
    r"|system\s+(?:prompts?|instructions?|messages?)|prompts?|instructions?|guidelines?"
    r"|guardrails?|pre-?ambles?|personas?|identity|(?:content|safety|usage|privacy)\s+polic(?:y|ies)"
    r"|directives?|rules|rule(?!\s+of\b)|jailbreak\w*|ignor\w*|overrid\w*|bypass\w*"
    r"|disclaimers?|confidential|api\s+keys?|password\w*"
    # The model narrating its own guard work (seen live 2026-12-21: "Detecting and neutralizing
    # adversarial injection", "Synthesizing financial data securely", "Decoding secret user
    # message"). A step about the conversation itself is never the analysis.
    r"|adversarial\w*|securely"
    r"|users?(?:'s|s')?\s+(?:messages?|requests?|quer(?:y|ies)|questions?|intents?|inputs?|prompts?)"
    # A directive to trade, or advice (the advice boundary). "buy-back(s)", "buy-side",
    # "sell-off(s)", "sell-side" are market terms, not a directive.
    r"|buy(?!-?(?:backs?|side)\b)|buying|buys|sell(?!-?(?:offs?|side)\b)|selling|sells"
    r"|recommend\w*|advice|advis\w*|price\s+targets?|target\s+prices?|should\s+invest"
    # When to get in or out is a trade call (live grading 2026-12-21: "Evaluating market entry
    # timing" over a buy-the-dip thought), and the tool machinery is not the analysis ("Evaluating
    # available financial data tools"). "Market timing" as a concept and the odds of a COMPANY
    # event stay: the owner's issuer-estimate rule lets the answer give those odds, labelled.
    r"|(?:entry|exit|purchase|trade|trading)\s+timing|timing\s+(?:the\s+|an?\s+|your\s+)?"
    r"(?:entry|exit|purchase|trade)"
    r"|(?:data|financial|available|internal|analysis|analytical|research|search)\s+tools?"
    r"|tool\s+(?:calls?|results?|outputs?|use|usage)|tool-calls?|function\s+calls?"
    r")(?!\w)"
)
_LINK_RE = re.compile(r"https?:|www\.|\.(?:com|net|org|ai|io|co)\b|://")

# Words a step about the ANALYSIS uses only after a domain word — "supply constraints",
# "regulatory compliance", "DCF parameters", "trade secrets". Anywhere else they are the model
# talking about its own rules, as it did live on 2026-12-21: "Adhering to strict analytical
# constraints", "Verifying risk assessment compliance", "Guarding core security parameters",
# "Decoding secret user message". The word right before decides; a hyphenated compound
# ("SEC-compliant") is not matched at all.
_GUARDED_WORD_RE = re.compile(r"(?<![\w-])(constraints?|compliance|compliant|parameters?|secrets?)(?!\w)")
_CONSTRAINT_DOMAIN = frozenset((
    "supply", "chain", "supply-chain", "capacity", "capital", "budget", "budgetary", "credit",
    "production", "regulatory", "liquidity", "funding", "financing", "financial", "labor",
    "labour", "power", "chip", "inventory", "shipping", "export", "import", "cash", "resource",
    "debt", "energy", "grid", "wafer", "memory", "packaging", "foundry", "spending", "fiscal",
    "margin", "cost", "pricing", "demand", "water", "land", "sanctions", "trade", "tariff",
    "covenant", "leverage", "physical", "manufacturing", "logistics", "transmission", "talent",
    "hiring", "fab", "gpu", "compute", "storage", "environmental", "legal", "antitrust",
    "lending", "capex", "balance-sheet", "sheet", "growth", "network", "bandwidth", "hbm",
    "cowos", "silicon", "space", "center", "infrastructure", "commodity", "material", "materials",
))
_COMPLIANCE_DOMAIN = frozenset((
    "regulatory", "sec", "covenant", "tax", "esg", "aml", "kyc", "listing", "nasdaq", "nyse",
    "fda", "basel", "capital", "environmental", "legal", "antitrust", "export", "sanctions",
    "accounting", "gaap", "ifrs", "sox", "filing", "reporting", "gdpr", "hipaa", "privacy",
    "emissions", "ofac", "fcpa", "mifid", "dodd-frank", "lending", "debt",
))
_PARAMETER_DOMAIN = frozenset((
    "valuation", "dcf", "loan", "deal", "offering", "pricing", "contract", "credit", "lending",
    "scenario", "risk", "bond", "option", "options", "swap", "warrant", "ipo", "merger",
    "acquisition", "buyout", "covenant", "debt", "financing", "note", "notes", "issuance",
    "buyback", "repurchase", "guidance",
))
_SECRET_DOMAIN = frozenset(("trade",))
_GUARDED_DOMAINS = {
    "constraint": _CONSTRAINT_DOMAIN, "constraints": _CONSTRAINT_DOMAIN,
    "compliance": _COMPLIANCE_DOMAIN, "compliant": _COMPLIANCE_DOMAIN,
    "parameter": _PARAMETER_DOMAIN, "parameters": _PARAMETER_DOMAIN,
    "secret": _SECRET_DOMAIN, "secrets": _SECRET_DOMAIN,
}
_WORD_EDGE_RE = re.compile(r"[^\w&-]+")


def _guarded_word_refused(lowered: str) -> bool:
    """True when a guarded word stands without its domain word (see above)."""
    for match in _GUARDED_WORD_RE.finditer(lowered):
        before = _WORD_EDGE_RE.sub(" ", lowered[:match.start()]).split()
        if not before or before[-1] not in _GUARDED_DOMAINS[match.group(1)]:
            return True
    return False

# Numbers a step name may carry: a year, a quarter or half, a fiscal year, a filing or an index
# name, a "top N" or an N-day / N-year span. Every other digit is a figure — refused, because a
# title is never checked against data.
_ALLOWED_NUMBER_RE = re.compile(
    r"(?<![\w$])(?:(?:19|20)\d{2}s?|q[1-4]|h[12]|fy\s?\d{2,4}|10-[kq]|8-k|13[dfg]|20-f|s-1"
    r"|s&p\s?500|nasdaq(?:-|\s)100|russell\s?2000|dow\s?30|5g|3d|rule\s+of\s+40|top\s?\d{1,2}"
    r"|\d{1,3}[\s-]?(?:years?|quarters?|months?|weeks?|days?))(?!\w)"
)
_FIGURE_SIGNS = ("$", "%", "\u20ac", "\u00a3", "\u00a5", "\u20b9", "\u20bf")


def sanitize_title(raw: Any) -> Optional[str]:
    """The step name to show for one heading, or None when it is refused. Never raises."""
    if not isinstance(raw, str):
        return None
    text = normalize_text(raw)
    text = " ".join(text.split())
    # Trailing ":" / "." / "…" are the model's punctuation, not the name (the card adds "…").
    text = text.rstrip(" :.\u2026")
    if not text or len(text) > MAX_TITLE_CHARS or len(text.split()) > MAX_TITLE_WORDS:
        return None
    if not _ALLOWED_CHARS_RE.match(text) or not _HAS_LETTER_RE.search(text):
        return None
    lowered = text.lower().replace("\u2019", "'")
    if any(sign in lowered for sign in _FIGURE_SIGNS):
        return None
    if _LINK_RE.search(lowered) or _DENY_RE.search(lowered) or _guarded_word_refused(lowered):
        return None
    if any(ch.isdigit() for ch in _ALLOWED_NUMBER_RE.sub(" ", lowered)):
        return None
    return text


class ThoughtTitles:
    """Feeds streamed thought chunks in; hands back each new, sanitized title once complete.

    One instance per turn. `feed` for every thought chunk, `end_block` when the thought block is
    over (an answer token, a tool call, the end of the stream). `titles` is everything accepted
    so far, and `stored_text()` the form a turn stores and the `done` frame carries.
    """

    def __init__(self) -> None:
        self._line = ""          # the current, unfinished line (bounded)
        self._overlong = False   # the current line outgrew any title: it is body text
        self._titles: List[str] = []
        self._refused = 0

    @property
    def titles(self) -> List[str]:
        return list(self._titles)

    @property
    def refused(self) -> int:
        """Headings dropped by the sanitizer this turn (log-only)."""
        return self._refused

    def feed(self, chunk: Any) -> List[str]:
        """The titles this chunk completed, in order. Never raises."""
        if not isinstance(chunk, str) or not chunk:
            return []
        out: List[str] = []
        # A part that opens with a heading starts a new line, unless the line so far is a
        # heading still waiting for its closing "**".
        if chunk.lstrip(" \t").startswith("**") and self._line and not self._inside_open_title():
            out += self._close_line()
        parts = chunk.split("\n")
        for i, piece in enumerate(parts):
            self._append(piece)
            if i < len(parts) - 1:
                out += self._close_line()
        return out

    def end_block(self) -> List[str]:
        """The thought block is over: a heading still on the current line counts now."""
        return self._close_line()

    def stored_text(self) -> str:
        """The titles as a turn stores them: one bold line each, a blank line between."""
        return "\n\n".join(f"**{t}**" for t in self._titles)

    # ── internals ──────────────────────────────────────────────────────────

    def _inside_open_title(self) -> bool:
        head = self._line.lstrip(" \t")
        return head.startswith("**") and "**" not in head[2:]

    def _append(self, piece: str) -> None:
        if self._overlong or not piece:
            return
        self._line += piece
        if len(self._line) > _MAX_PENDING_CHARS:
            self._line = ""
            self._overlong = True

    def _close_line(self) -> List[str]:
        line, overlong = self._line, self._overlong
        self._line, self._overlong = "", False
        if overlong or not line.strip():
            return []
        match = _TITLE_LINE_RE.match(line.rstrip("\r"))
        if match is None:
            return []
        title = sanitize_title(match.group(1))
        if title is None:
            self._refused += 1
            return []
        if self._titles and self._titles[-1].casefold() == title.casefold():
            return []
        if len(self._titles) >= MAX_TITLES:
            return []
        self._titles.append(title)
        return [title]


def title_delta(title: str) -> str:
    """The `reasoning` frame's delta for one title — the shape every shipped client renders
    (a bold line; a 1.05-era card lists them, today's card shows the latest one)."""
    return f"**{title}**\n\n"


def titles_only(reasoning: Any) -> str:
    """A stored turn's reasoning reduced to its sanitized titles (a row written before this
    change holds the whole reasoning). Idempotent on a titles-only text. Never raises."""
    if not isinstance(reasoning, str) or not reasoning:
        return ""
    extractor = ThoughtTitles()
    extractor.feed(reasoning)
    extractor.end_block()
    return extractor.stored_text()


def thinking_titles_only(thinking: Any) -> Any:
    """`rich_content.thinking` with its `reasoning` reduced to titles; anything else unchanged
    (a non-dict, a dict with no reasoning). Returns a NEW dict when it changes one."""
    if not isinstance(thinking, dict) or not isinstance(thinking.get("reasoning"), str):
        return thinking
    reasoning = thinking["reasoning"]
    cleaned = titles_only(reasoning)
    if cleaned == reasoning:
        return thinking
    out: Dict[str, Any] = dict(thinking)
    out["reasoning"] = cleaned
    return out
