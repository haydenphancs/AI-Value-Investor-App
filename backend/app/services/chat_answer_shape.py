"""Did Cay AI open with the answer? — a counts-only answer-shape log (owner goal, 2026-12-10).

A report-chat turn asked "What is the % chance it will go bankrupt?" and the answer opened with
"Caydex's data does not provide a specific percentage probability…". The owner's goal: Cay AI
answers every question FIRST (a labelled estimate where one is asked for), names a missing input
in one short clause AFTER the answer, and refuses only trade directives and personal suitability.

This module measures that, for free: a deterministic classifier reads the FIRST SENTENCE of the
enforced answer and labels it `direct` or `deflect` (with the deflection's kind), and one log line
per turn carries the labels only:

    CHAT_ANSWER_SHAPE door= ctx= ask= trade= web= opener= kind= figure= gap= session=

Never the question, never the answer, never a query. `ask` is `chat_intent.answer_ask_kind`.

WHAT IT DOES NOT READ. A turn whose web results reached the answer (`web=1`) is COUNTED but its
text is never classified (`opener=-`): the repository reads Brave's terms as "never grade an
answer built on their results" (the unanswered-refund judge and `CHAT_GROUNDING` skip those turns
the same way). A replayed answer (a starter or deep-dive cache) logs `opener=-` too — it was not
written on this turn. Compare before/after on turns that could not search (fixed population), and
read the web count beside the rate: the change turns some gap questions INTO web turns.

It decides nothing and changes nothing: the doors call it after `enforce_answer` and before the
code-written notes, inside their own try/except. Pure, linear-time on a capped input, never raises.
"""

from __future__ import annotations

import logging
import re
from typing import Optional, Tuple

from app.services.chat_intent import answer_ask_kind

logger = logging.getLogger(__name__)

OPENERS = ("direct", "deflect", "-")
DEFLECT_KINDS = ("no_data", "cannot", "impossible", "unavailable")

_SCAN_MAX = 1200
_SENTENCE_MAX = 400

_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'", "＇": "'"})

# Up to three lead-ins ("Unfortunately, while …", "I'm sorry, but …", "Bottom line: …") before
# the deflection itself. "I'm" is ONE token (the apostrophes are normalised first).
_LEAD = (r"(?:(?:unfortunately|honestly|to\s+be\s+clear|sadly|in\s+short|short\s+answer|while|"
         r"although|though|however|currently|at\s+the\s+moment|right\s+now|(?:the\s+)?bottom\s+line|"
         r"(?:i'm|i\s+am)\s+(?:sorry|afraid)|sorry|but)\b[\s,:;\-—–]{0,4}){0,3}")
_NEG = (r"(?:does\s+not|doesn't|do\s+not|don't|did\s+not|didn't|cannot|can't|can\s+not|"
        r"is\s+not\s+able\s+to|isn't\s+able\s+to)")
_DATA_SUBJECT = (r"(?:caydex(?:'s)?(?:\s+(?:own\s+)?(?:data|report|research|figures|information|"
                 r"dataset|tools?))?|(?:the|this|my|our|available)\s+(?:data|report|information|"
                 r"research|dataset|figures)(?:\s+(?:here|provided|available|i\s+have))?)")
_DATA_VERB = (r"(?:include|provide|have|contain|cover|offer|show|give|list|hold|specify|state|"
              r"break\s+out|mention|track|report|carry|supply)")

_KIND_RES: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("no_data", re.compile(
        rf"^{_LEAD}{_DATA_SUBJECT}\s+(?:here\s+|provided\s+|available\s+)?{_NEG}\s+(?:\w+\s+)?"
        rf"{_DATA_VERB}\b", re.IGNORECASE)),
    ("cannot", re.compile(
        # "I'm" is ONE token: the contraction never has a space before its apostrophe.
        rf"^{_LEAD}(?:(?:i|cay\s+ai)\s+(?:cannot|can't|can\s+not|am\s+unable\s+to|"
        r"am\s+not\s+able\s+to|don't\s+have|do\s+not\s+have|"
        r"won't\s+be\s+able\s+to|am\s+not\s+in\s+a\s+position\s+to)|"
        r"i'm\s+(?:unable\s+to|not\s+able\s+to|not\s+in\s+a\s+position\s+to))"
        r"\s+(?:\w+\s+){0,2}?(?:predict|provide|give|offer|calculate|estimate|determine|say|tell|"
        r"forecast|know|assign|put|quantify|access|share|guarantee|answer|the\s+ability|a\s+specific|"
        r"a\s+precise|a\s+reliable|an\s+exact|a\s+way|specific|precise|exact|data|information|"
        r"enough|reliable|real-time)\b", re.IGNORECASE)),
    ("impossible", re.compile(
        rf"^{_LEAD}(?:(?:(?:it|that)(?:'s|\s+is)\s+(?:not\s+possible|impossible|not\s+feasible)|"
        r"(?:it|that)\s+isn't\s+(?:possible|feasible))"
        r"(?:\s+for\s+(?:me|us|anyone|anybody|cay\s+ai|caydex))?\s+to|"
        r"there(?:\s+is|'s)\s+no\s+(?:(?:reliable|accurate|precise|sure|certain)\s+)?way\s+to|"
        r"there(?:\s+isn't|\s+is\s+not|'s\s+not)\s+(?:a|any)\s+(?:(?:reliable|accurate|precise|"
        r"sure|certain)\s+)?way\s+to|no\s+one\s+can)\s+"
        r"(?:\w+\s+)?(?:predict|say|know|determine|estimate|give|provide|put|assign|quantify|"
        r"forecast|tell)\b", re.IGNORECASE)),
    ("unavailable", re.compile(
        rf"^{_LEAD}(?P<subject>(?:[\w%'&-]+\s+){{1,6}}?)(?:is|are|was|were|isn't|aren't|wasn't|"
        r"weren't)\s+(?:not\s+)?(?:currently\s+|yet\s+)?"
        r"(?:unavailable|available|included|provided|covered)(?P<rest>\s+(?:in|from|by|within)\s+"
        rf"{_DATA_SUBJECT}\b)?", re.IGNORECASE)),
)
# The "unavailable" row needs an explicit negation (it also matches "X is available in …") AND a
# DATA reading: the missing thing is in a data source ("… not available in Caydex's data", "… not
# included in the report") or is itself a piece of information ("That figure is not available").
# "Tesla vehicles are not available in India", "The stock is not included in the S&P 500" and
# "Dividends are not included in the P/E ratio" are facts about the world: direct answers.
_UNAVAILABLE_NEG = re.compile(r"\b(?:not|isn't|aren't|wasn't|weren't|unavailable)\b", re.IGNORECASE)
_INFO_NOUN = re.compile(
    r"\b(?:figures?|numbers?|data|information|info|probabilit(?:y|ies)|percentages?|estimates?|"
    r"breakdowns?|metrics?|details?|forecasts?|projections?|statistics?|stats|odds|likelihood)\b",
    re.IGNORECASE)

_BULLET = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)])\s+")
_MARKDOWN = re.compile(r"[*_`]+")
# A line that is only emphasis ("**Cash runway**", "__Risk:__") — a heading written in bold.
_EMPHASIS_LINE = re.compile(r"^(\*{1,3}|_{1,3})([^*_\n]{1,120})\1\s*:?$")
_HEADING_WORDS_MAX = 6
# A short VERDICT is the answer, never a label (C7d): "**Low risk**", "**Unlikely**", "Probably
# not:", "Low; here's why:", "**Highly unlikely**", "Not likely:", "**Likely yes**", "Yes and
# no:", "**Extremely unlikely**", "**Low to moderate**", "**Not very likely**", "**Probably
# yes**". A closed vocabulary — an optional intensifier ("not" may precede one), the verdict word
# ("risk" only after a level or a range of levels: low / high / moderate, "low to moderate") —
# that is the whole line or is followed by punctuation or a spaced dash; "Low-cost leaders:",
# "High risk factors:", "Possible risk:", "No data:" and "Highly uncertain:" are labels still.
# "Not possible" ("Not quite possible") is no verdict: it is how a deflection opens.
_VERDICT_DEGREE = r"(?:very|highly|fairly|quite|moderately|extremely|relatively|somewhat)"
_VERDICT_INTENSIFIER = (rf"(?:not\s+{_VERDICT_DEGREE}(?!\s+possible\b)|{_VERDICT_DEGREE}|"
                        r"not(?!\s+possible\b))")
_VERDICT_WORD = (r"(?:yes(?:\s+and\s+no)?|no|unlikely|likely(?:\s+(?:yes|no))?|"
                 r"(?:low|high|moderate)(?:\s+to\s+(?:moderate|high))?(?:\s+risk)?|possible|"
                 r"doubtful|probably(?:\s+(?:not|yes|no))?|most\s+likely(?:\s+(?:yes|no))?)")
_VERDICT_LINE = re.compile(
    rf"^(?:{_VERDICT_INTENSIFIER}\s+)?{_VERDICT_WORD}"
    r"(?:\s*$|\s*[;:,.!?]|\s+[-—–](?:\s|$)|[—–])", re.IGNORECASE)
_LABEL_WORDS_MAX = 5
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)")
_FIGURE = re.compile(r"\d")
_CTX = re.compile(r"[A-Z_]{1,24}")


def _is_label_line(marked: str, plain: str) -> bool:
    """A line that labels what follows instead of answering: a bold-only heading ("**Cash
    runway**": a few words, no sentence end, no ':' inside, no figure, no comma) or a short plain
    label ending with ':' ("Short answer:", "Here's the picture:": at most five words, no figure,
    no comma). A figure or a comma makes the line the answer itself: "**Roughly 20-35%**",
    "**Short answer: low**", "Roughly 20-35%, based on three inputs:", "About 18 months,
    assuming:", "Unlikely, for three reasons:". So does a short verdict (`_VERDICT_LINE`):
    "**Low risk**", "**Probably not**", "Unlikely:", "Low; here's why:". A bold line the bold rule
    declines is NEVER read again as a plain label ("**About 18 months, assuming:**" is the
    answer). "Short answer: Roughly 20-35%." on one line is no label."""
    m = _EMPHASIS_LINE.match(marked)
    if m:
        inner = m.group(2).strip()
        body = inner[:-1].rstrip() if inner.endswith(":") else inner
        return bool(body and len(body.split()) <= _HEADING_WORDS_MAX and ":" not in body
                    and "," not in body and not _SENTENCE_END.search(body)
                    and not _FIGURE.search(body) and not _VERDICT_LINE.match(body))
    return (plain.endswith(":") and len(plain.split()) <= _LABEL_WORDS_MAX
            and "," not in plain and not _FIGURE.search(plain)
            and not _VERDICT_LINE.match(plain))


def first_sentence(answer: object) -> Optional[str]:
    """The answer's first sentence as a reader sees it: the first non-blank line that is not a
    markdown heading or a label line (`_is_label_line`), one bullet/number marker and emphasis
    stripped, cut at the first sentence end (a '.' inside '0.41' is not one), capped. None for a
    non-string / blank answer."""
    if not isinstance(answer, str):
        return None
    label: Optional[str] = None
    for line in answer[:_SCAN_MAX].translate(_APOSTROPHES).splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        marked = _BULLET.sub("", s).strip()
        s = _MARKDOWN.sub("", marked).strip()
        if not s:
            continue
        if _is_label_line(marked, s):
            label = label or s
            continue
        m = _SENTENCE_END.search(s)
        return (s[: m.start() + 1] if m else s)[:_SENTENCE_MAX]
    # Nothing but labels: the first label is all the reader sees.
    return label[:_SENTENCE_MAX] if label else None


def _deflect_kind(sentence: str) -> Optional[str]:
    for kind, rx in _KIND_RES:
        m = rx.search(sentence)
        if not m:
            continue
        # The negation is read in the verb phrase only: "Data that is not audited is included in
        # the report" negates its subject's clause, not the availability.
        if kind == "unavailable" and not (
                _UNAVAILABLE_NEG.search(sentence, m.end("subject"), m.end())
                and (m.group("rest") or _INFO_NOUN.search(m.group("subject")))):
            continue
        return kind
    return None


def classify_opener(answer: object) -> Tuple[str, Optional[str], bool]:
    """(`opener`, `kind`, `figure`): `deflect` with its `DEFLECT_KINDS` label when the first
    sentence opens by saying the data, Cay AI or anyone cannot give the answer; `direct`
    otherwise; `-` for an empty answer. `figure` = the first sentence carries a digit."""
    try:
        sentence = first_sentence(answer)
        if not sentence:
            return "-", None, False
        kind = _deflect_kind(sentence)
        return ("deflect" if kind else "direct"), kind, bool(_FIGURE.search(sentence))
    except Exception as e:  # noqa: BLE001 — a log label never fails a turn
        logger.warning("answer-shape classifier failed (%s)", type(e).__name__)
        return "-", None, False


def has_gap_clause(answer: object) -> bool:
    """True when a sentence AFTER the first one names missing data (the answer-first shape:
    the gap goes after the answer). Never raises."""
    try:
        if not isinstance(answer, str):
            return False
        text = answer[:_SCAN_MAX].translate(_APOSTROPHES)
        first = first_sentence(text) or ""
        idx = text.find(first[:40]) if first else -1
        rest = text[idx + len(first):] if idx >= 0 else text
        for part in re.split(r"(?<=[.!?])\s+|\n+", rest):
            s = _MARKDOWN.sub("", _BULLET.sub("", part.strip())).strip()
            if s and _deflect_kind(s) in ("no_data", "unavailable"):
                return True
        return False
    except Exception as e:  # noqa: BLE001
        logger.warning("answer-shape gap scan failed (%s)", type(e).__name__)
        return False


def _ctx_label(context_type: object) -> str:
    if not isinstance(context_type, str) or not context_type.strip():
        return "NONE"
    c = context_type.strip().upper()
    return c if _CTX.fullmatch(c) else "OTHER"


def log_answer_shape(
    answer: object, user_message: object, *, door: str, context_type: object = None,
    trade_intent: bool = False, web_turn: bool = False, replay: Optional[str] = None,
    session_id: Optional[str] = None,
) -> None:
    """ONE counts-only `CHAT_ANSWER_SHAPE` line for a delivered answer. Never raises."""
    try:
        ask = answer_ask_kind(user_message) or "-"
        if web_turn or replay:
            opener, kind, figure, gap = "-", None, False, False
        else:
            opener, kind, figure = classify_opener(answer)
            gap = has_gap_clause(answer) if opener == "direct" else False
        logger.info(
            "CHAT_ANSWER_SHAPE door=%s ctx=%s ask=%s trade=%d web=%d replay=%s opener=%s kind=%s "
            "figure=%d gap=%d session=%s",
            door if door in ("stream", "send") else "other", _ctx_label(context_type), ask,
            1 if trade_intent else 0, 1 if web_turn else 0, "1" if replay else "0", opener,
            kind or "-", 1 if figure else 0, 1 if gap else 0, session_id or "-",
        )
    except Exception as e:  # noqa: BLE001 — log-only
        logger.warning("CHAT_ANSWER_SHAPE log line failed (%s: %s)", type(e).__name__, e)
