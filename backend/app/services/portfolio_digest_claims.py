"""Weekly AI portfolio digest — do the model's sentences AGREE with the facts? (pure)

`portfolio_ai_compliance` checks the ADVICE rules (no directive, no digit, no number word, held
tickers only, ...). It never asks whether a sentence is TRUE: "NVDA rose" passes it when the row
beside the text reads "NVDA -5.0%". This module checks the claim shapes the digest prompt
invites, against the code-built facts (`ClaimFacts`, made by `portfolio_digest_facts`):

* DIRECTION — "rose / fell / unchanged" (and their nouns: gains, a drop, ...) must attach to a
  held ticker IN THE SAME CLAUSE whose movers row shows that direction (the sign of the
  RENDERED figure: "0.0%" is flat). A direction with no ticker ("every holding fell", "the
  portfolio rose", "Nvidia fell" — a company name is not checkable) is refused; so is a
  direction for a holding that has no movers row. FAILS CLOSED on everything else (2026-12-10
  review): a movement word the checks do not read ("strengthened", "pulled back", "sold off",
  "headed south", "held firm", "among the winners", a bare "lower" not right after a ticker)
  is refused (`unlisted`), and in the MOVERS text a named holding is refused
  (`unanchored_ticker`) unless a check reads a claim about THAT name: a direction in its
  clause, a rank word bound to it, an earnings date grouped with it, a rating clause that
  refuses it, or a composition phrase right before its list ("made up of", "holds", "held
  through") / "appear in the movers rows" right after it. The anchor is the name's own, never
  the clause's: "NVDA, held directly, zigzagged" and "NVDA was among the zigzaggers" are
  refused. A direction anchors only the names it is paired with: a name tacked on after the
  last direction word with no link ("BTCUSD rose, and AAPL struggled" — unlike "as did AAPL",
  "followed by AAPL", "AAPL did too") is refused, and a composition list does not run on
  across ", and <name> <more words>" ("holds NVDA and JNJ, and AAPL struggled"). Known limit:
  an unknown verb on a name that a rank word or a closed composition list already anchors
  ("NVDA, the largest holding, zigzagged") is not seen.
* QUANTIFIERS — all, every, each, most, many, few, only, none, whole, mostly, the rest, ... are
  refused outright: an aggregate the facts do not state cannot be checked. (Number words are
  `portfolio_ai_compliance`'s own rule.)
* RANK — "largest / top / leading / led by" must name what PORTFOLIO DATA lists first (the
  largest holding(s) by weight, the largest sector or industry, the largest move(s) of that
  sign); "smallest / lowest / best / worst / weakest" is refused (the facts rank nothing that
  way). "concentrated in / leans toward / weighted toward X" is a rank too (X must be the
  largest sector, industry or holding; "concentrated in its largest holding, NVDA" leaves the
  check to "largest"). A rank word bound to no ticker or label ("Apple is the largest
  holding") is refused (`unbound`), except "the largest holdings" (plural) in a rating clause,
  which names the set the ratings were read for. A PLURAL rank noun bound across an
  appositive comma, or after "among / one of / of", names a set of at least two ("Among the
  largest holdings, AAPL rose", "AAPL is one of the largest holdings"): each name must sit
  within the top max(2, names) — never a licence for the smallest.
* RATINGS — the facts carry only COUNTS per rating band. A band named for a dimension must have
  holdings in it; an unhedged band statement ("Growth is Solid or High") must cover every
  holding considered; "no / not <band>" must be empty; a rating said of one holding is refused.
* DATES — an earnings weekday or timing must match that holding's listed event; a weekday next
  to a price move is refused (no daily moves in the facts); relative days (today, tomorrow,
  next week) and month names are refused: a digest is read on later days.
* COMPARISONS and MAGNITUDE words ("more than", any other "than", "outweighs", "outshone",
  "sharply", "slightly") are refused.

A clause is cut at sentence ends, ; : and a spaced dash, and at the contrastive conjunctions
(while, whereas, but, although, though, yet, however, meanwhile) — never at a comma or "and", so
"NVDA and AAPL fell" and "NVDA, AAPL, and BTCUSD rose" bind every name. Inside a clause a word
binds to the names before it; with none, to the names after it up to a comma (", and" also
starts a new rank / date subject — only a real one: the "and" after a name in ", NVDA and
AAPL" is a list, never a new subject). A rank word's names before it end at a comma that ends
a list (", with BTCUSD as the largest holding" is about BTCUSD), and a singular "the largest
holding / sector / industry / move" binds only the nearest name of its kind. Over-blocking is the safe side: a refused answer is re-asked
once with `claim_repair_hint`, then the digest is `degraded` (never shipped wrong).

Known limit (documented, not checked): an implicit universal hedged with "include" ("Financial
Health ratings include Solid or High") only needs that band to be non-empty — the wording
itself says "some"; and a claim about something the facts do not carry at all (a company
name's move, a cause) is either refused by these rules or by `portfolio_ai_compliance`, never
verified.

Linear time: four compiled scanners (labels, tickers, lexicon, band words) per field. Never
raises on model text: an internal error is ONE `claim_internal:error` finding (fails closed)
and is logged.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field, replace
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from app.schemas.portfolio_digest import SECTION_MOVERS
from app.services.portfolio_ai_compliance import (
    PortfolioAdviceViolation,
    held_symbol_forms,
    normalize_for_scan,
)

logger = logging.getLogger(__name__)

# ── Codes (each with a repair hint) ──────────────────────────────────────────────────────
CLAIM_DIRECTION = "claim_direction"
CLAIM_QUANTIFIER = "claim_quantifier"
CLAIM_RANK = "claim_rank"
CLAIM_RATING = "claim_rating"
CLAIM_DATE = "claim_date"
CLAIM_COMPARISON = "claim_comparison"
CLAIM_MAGNITUDE = "claim_magnitude"
CLAIM_INTERNAL = "claim_internal"

CLAIM_CODES: FrozenSet[str] = frozenset({
    CLAIM_DIRECTION, CLAIM_QUANTIFIER, CLAIM_RANK, CLAIM_RATING, CLAIM_DATE, CLAIM_COMPARISON,
    CLAIM_MAGNITUDE, CLAIM_INTERNAL,
})

CLAIM_REPAIR_HINTS: Dict[str, str] = {
    CLAIM_DIRECTION: "Say a holding rose, fell or was unchanged only for a holding in the movers "
                     "rows, exactly as its row's direction shows, and name that holding in the "
                     "same clause; use only the words rose, fell or unchanged (never "
                     "strengthened, weakened, pulled back, held firm, winners, laggards, higher, "
                     "lower or similar); never a direction for the portfolio, a sector or a "
                     "company name, and in the movers text name only holdings whose row you "
                     "describe.",
    CLAIM_QUANTIFIER: "Write no counting or amount words (all, every, each, most, many, few, "
                      "several, only, none, much, whole, mostly, mainly, the rest).",
    CLAIM_RANK: "Call a holding, sector, industry or move the largest, top or leading (or say the "
                "portfolio is concentrated in it) only when PORTFOLIO DATA lists it first, and "
                "name it by its ticker or label; never smallest, lowest, best or worst.",
    CLAIM_RATING: "Say only which Caydex rating bands appear for a rating dimension, with a word "
                  "like 'include' (for example: Financial Health ratings include Solid or High "
                  "and Not rated); never how any single holding is rated.",
    CLAIM_DATE: "Use only the weekday and timing PORTFOLIO DATA lists for each earnings date; "
                "never today, tomorrow, next week or a month, and no weekday for a price move.",
    CLAIM_COMPARISON: "Do not compare holdings, sectors or moves with each other or with the "
                      "market (no 'than' at all: no 'more than', 'larger than', 'higher than'; "
                      "no 'outweighs', 'outshone', 'compared with').",
    CLAIM_MAGNITUDE: "Do not describe how big a move was (no 'sharply', 'slightly', 'steep', "
                     "'modest', 'strong', 'solid').",
    CLAIM_INTERNAL: "Return every field as short plain text.",
}

MAX_CLAIM_SCAN_CHARS = 4_000
_MAX_LABELS = 400
_MAX_FORMS = 2_000

TIMING_BEFORE_OPEN = "before_open"   # equal to portfolio_digest_facts.TIMING_* (test-pinned)
TIMING_AFTER_CLOSE = "after_close"

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


@dataclass(frozen=True)
class ClaimFacts:
    """What the claim checks compare against. Built by `portfolio_digest_facts.build_facts`."""

    held: Tuple[str, ...] = ()
    # movers rows SHOWN on the card: ticker → sign of the rendered figure (+1, -1, 0 = "0.0%")
    mover_signs: Mapping[str, int] = field(default_factory=dict)
    mover_rank: Tuple[str, ...] = ()     # shown rows, largest absolute move first
    gain_rank: Tuple[str, ...] = ()      # shown rows with a "+" figure, largest first
    drop_rank: Tuple[str, ...] = ()      # shown rows with a "-" figure, largest fall first
    holding_rank: Tuple[str, ...] = ()   # scored holdings by weight, largest first
    largest_sector: Optional[str] = None
    sector_labels: Tuple[str, ...] = ()
    largest_industry: Optional[str] = None
    industry_labels: Tuple[str, ...] = ()
    other_labels: Tuple[str, ...] = ()   # sizes, the score label, section titles, brand names
    # ratings: None = the section has no data (any band claim is refused)
    quality_counts: Optional[Mapping[str, Mapping[str, int]]] = None   # dimension → band → n
    quality_considered: int = 0
    dimension_labels: Tuple[str, ...] = ()
    band_labels: Tuple[str, ...] = ()
    # earnings: None = the section has no data (any weekday / timing claim is refused)
    events: Optional[Mapping[str, FrozenSet[Tuple[str, Optional[str]]]]] = None  # t → {(weekday, timing)}


# ── Lexicon ──────────────────────────────────────────────────────────────────────────────
# One scanner over the lower-cased text with labels and tickers blanked. Alternation order is
# PRIORITY at a position (a phrase before its words): exclusions, separators, comparisons,
# quantifiers, dates, flat/up/down phrases, negation, ratings, ranks, magnitude, move context,
# then bare up/down (a direction only right after a ticker: "NVDA up").
_UP_V = (
    r"rose|rise|rises|rising|risen|gained|gain|gains|gaining|gainer|gainers|climbed|climb|climbs|"
    r"climbing|jumped|jump|jumps|jumping|rallied|rally|rallies|rallying|surged|surge|surges|"
    r"surging|soared|soar|soars|soaring|advanced|advances|advancing|rebounded|rebound|rebounds|"
    r"recovered|recovers|spiked|increased|increase|increases|upturn|upswing|upward|upwards|"
    r"positive"
)
_DOWN_V = (
    r"fell|fall|falls|falling|fallen|lost|lose|loses|losing|loss|losses|loser|losers|dropped|"
    r"drop|drops|dropping|declined|decline|declines|declining|slipped|slip|slips|slipping|slid|"
    r"slide|slides|sliding|sank|sink|sinks|sinking|tumbled|tumble|tumbles|plunged|plunge|"
    r"plunges|dipped|dip|dips|retreated|retreat|retreats|slumped|slump|slumps|eased|sagged|"
    r"skidded|decreased|decrease|decreases|lagged|downturn|downswing|downward|downwards|negative"
)
_LINK_V = (
    r"(?:ended|ends|closed|closes|finished|finishes|moved|moves|went|goes|traded|trades|edged|"
    r"edges|inched|ticked|crept|drifted|headed|trended|was|were|is|are|stayed|came\s+in)"
    r"\s+(?:the\s+week\s+)?"
)
# Movement words the checks do NOT attribute a direction to (2026-12-10 review: "NVDA
# strengthened while AAPL weakened" passed beside rows saying the opposite). The prompt asks
# for rose / fell / unchanged; these are REFUSED wherever they appear (`claim_direction:
# unlisted`), never guessed at. This list is the KNOWN part; an unknown verb in the movers text
# is caught by the movers rule instead (a named ticker with no recognised direction). A bare
# up / down / higher / lower that does not directly follow a ticker joins it (see `_tokens`).
# It is tried FIRST at a position, so "came down" is a move here, not an `excl` phrase.
_UNLISTED = (
    r"\b(?:came|come|comes|coming)\s+(?:down|back)\b"
    r"|\b(?:made|make|makes|making)\s+up\s+ground\b"
    r"|\b(?:pull|pulls|pulled|pulling|gave|give|gives|giving|given)\s+(?:back|up)\b"
    r"|\b(?:sold|sell|sells|selling)\s+off\b"
    r"|\b(?:broke|breaks|break|breaking)\s+out\b"
    # resilience said as a hold (round-2 review: "NVDA held firm" passed beside "-4.3%")
    r"|\b(?:held|holds|holding)\s+(?:firm|its\s+(?:ground|value|own))\b"
    r"|\b(?:held|holds)\s+up\b"
    r"|\b(?:head|heads|headed|heading|went|go|goes|going|move|moves|moved|moving|trended|"
    r"trending|drifted|drifting)\s+(?:south|north|sideways)\b"
    # "stronger than" stays a comparison (`comp`, its own repair hint): not taken here
    r"|\b(?:stronger|weaker)\b(?!\s+(?:[a-z'-]+\s+){0,2}?than\b)"
    r"|\b(?:strengthen|strengthens|strengthened|strengthening|weaken|weakens|weakened|"
    r"weakening|firmed|firming|softened|softening|firmer|softer|improved|"
    r"improves|improving|worsened|worsens|worsening|deteriorated|deteriorates|deteriorating|"
    r"pullbacks?|pull-backs?|selloffs?|sell-offs?|drawdowns?|breakouts?|upticks?|downticks?|"
    r"appreciated|appreciates|appreciating|appreciation|depreciated|depreciates|depreciating|"
    r"depreciation|bounce|bounced|bounces|bouncing|recouped|recoups|recouping|retraced|"
    r"retraces|retracing|pared|pares|paring|tanked|tanking|cratered|cratering|crashed|crashes|"
    r"crashing|collapsed|collapsing|plummeted|plummets|plummeting|nosedived|nosedives|"
    r"nosediving|dived|dove|diving|leapt|leaped|faded|fades|fading|cooled|cooling|rocketed|"
    r"skyrocketed|zoomed|popped|stalled|stumbled|sputtered|trailed|shed|sheds|shedding|peaked|"
    r"bottomed|green|red|"
    # a move said as a standing (round-2 review: "NVDA was among the week's winners")
    r"winners?|laggards?|outperformers?|underperformers?|standouts?|resilient|resilience)\b"
)
_LEXICON = (
    r"(?P<unlisted>" + _UNLISTED + r")"
    # A composition phrase: it anchors, in the movers text, ONLY the list of names right after
    # it ("This portfolio is made up of NVDA, AAPL and BTCUSD", "Healthcare is held through
    # JNJ"). A bare "held" is not one (round-2 review: "NVDA held firm", "NVDA, held directly,
    # was a winner" passed): only "holds" and "held through / via / in / inside / directly / by".
    r"|(?P<compose>\b(?:made|make|makes)\s+up\s+of\b|\b(?:consists?|consisting|composed)\s+of\b|"
    r"\bcompris(?:e|es|ed|ing)\b|\bholds\b|\bheld\s+(?:through|via|in|inside|directly|by)\b)"
    r"|(?P<excl>\b(?:made|makes|make|making|take|takes|took|taking|taken|sum|sums|summed|add|adds|"
    r"added|adding|set|sets|line|lines|lined|break|breaks|broke|broken|narrow|narrows|narrowed|"
    r"drill|drills|drilled|come|comes|came|coming|boil|boils|boiled)\s+(?:up|down)\b|\bup\s+to\b|"
    r"\bdown\s+to\b|\bbreakdown\b|\bin\s+advance\b|\b(?:on|at)\s+(?:the\s+)?top\s+of\b)"
    r"|(?P<sep>[.!?;:\n]|\s-\s|\b(?:while|whereas|but|although|though|yet|however|meanwhile)\b)"
    r"|(?P<commaand>,\s*(?:and|or)\b)"
    r"|(?P<comma>,)"
    r"|(?P<comp>\b(?:larger|bigger|smaller|greater|higher|lower|heavier|lighter|more|less|fewer|"
    r"stronger|weaker|better|worse|faster|slower)\s+(?:[a-z'-]+\s+){0,2}?than\b|\b(?:outweigh|exceed|outpac|outperform|"
    r"underperform|outrun|overtak|surpass|outgrew|outgrow|outshin|outshone|outdid|outdoes|outdone)\w*|"
    r"\bcompared\s+(?:with|to)\b|"
    r"\brelative\s+to\b|\bversus\b|\bvs\b"
    # any other "than" (2026-12-10 review): "AAPL ended higher than BTCUSD" — the direction
    # phrase takes "ended higher", so the comparison above never saw its "higher"
    r"|\bthan\b)"
    r"|(?P<quant>\b(?:all|every|everything|everyone|each|none|nothing|most|mostly|majority|"
    r"minority|many|much|few|fewest|several|numerous|entire|entirely|whole|wholly|only|solely|"
    r"nearly|almost|mainly|largely|predominantly|primarily|chiefly|exclusively|handful|bulk|"
    r"neither|nor|rest|remaining|remainder|others)\b|\bno\s+other\b|\blion's\s+share\b)"
    r"|(?P<reltime>\b(?:today|tomorrow|tonight|yesterday|next\s+week|later\s+this\s+week|"
    r"this\s+coming\s+week|coming\s+week)\b)"
    r"|(?P<month>\b(?:january|february|march|april|june|july|august|september|october|november|"
    r"december|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)\b)"
    r"|(?P<weekday>\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)s?\b)"
    r"|(?P<timing>\b(?:before|after)\s+(?:the\s+)?(?:market\s+|u\.?s\.?\s+)?(?:opening\s+bell|"
    r"closing\s+bell|open|opening|bell|close|closing)\b|\bpre-?market\b|\bafter-?hours\b|"
    r"\bpost-?market\b)"
    r"|(?P<flat>\b(?:flat|unchanged|little\s+changed|barely\s+(?:moved|changed)|held\s+steady|"
    r"steady|stable)\b)"
    r"|(?P<up>\b" + _LINK_V + r"(?:up|higher)\b|\bin\s+(?:the\s+)?green\b|"
    r"\bin\s+positive\s+territory\b|\bto\s+the\s+upside\b|\b(?:" + _UP_V + r")\b)"
    r"|(?P<down>\b" + _LINK_V + r"(?:down|lower)\b|\bin\s+(?:the\s+)?red\b|"
    r"\bin\s+negative\s+territory\b|\bto\s+the\s+downside\b|\b(?:" + _DOWN_V + r")\b)"
    r"|(?P<neg>\b(?:no|not|without|never)\b)"
    r"|(?P<rating>\b(?:rated|rating|ratings|rates)\b)"
    # A rank said as a concentration (2026-12-10 review: "concentrated in Healthcare" passed
    # while Technology was the largest sector): what it names must be what PORTFOLIO DATA
    # lists first, exactly like "the largest sector".
    r"|(?P<conc>\b(?:concentrated|centred|centered|focused|focussed|anchored)\s+(?:in|on|around)\b|"
    r"\b(?:lean|leans|leaned|leaning|tilt|tilts|tilted|tilting|skew|skews|skewed|skewing)\s+"
    r"(?:toward|towards|to|into)\b|\b(?:weighted|weighting|weighs|weigh)\s+(?:toward|towards|to|in)\b|"
    r"\bheavy\s+(?:in|on|toward|towards)\b|\bheavily\s+(?:in|into|toward|towards)\b)"
    r"|(?P<bottom>\b(?:smallest|least|lowest|lightest|best|worst|strongest|weakest|tiniest|"
    r"bottom)\b)"
    r"|(?P<top>\b(?:largest|biggest|top|heaviest|greatest|highest|leading|leads|led|steepest|"
    r"sharpest|dominant|dominates|dominated)\b)"
    r"|(?P<mag>\b(?:sharply|steeply|slightly|modestly|marginally|dramatically|significantly|"
    r"substantially|considerably|massively|hugely|notably|strongly|sharp|steep|slight|modest|"
    r"marginal|dramatic|significant|substantial|considerable|massive|huge|hefty|tiny|outsized|"
    r"sizable|sizeable|strong|weak|robust)\b)"
    r"|(?P<movectx>\b(?:move|moves|moved|mover|movers|moving|swing|swings|change|changes|changed|"
    r"weekly)\b)"
    r"|(?P<hedge>\b(?:include|includes|included|including|among|range|ranges|ranged|ranging|"
    r"span|spans|spanned|spanning|mix|mixed|appear|appears|appeared|some)\b)"
    r"|(?P<updown>\b(?:up|down|higher|lower)\b)"
)
_LEX_RE = re.compile(_LEXICON)

# The noun a rank word ranks: up to two words after it.
_RANK_NOUN_RE = re.compile(
    r"\s+(?:[a-z'-]+\s+){0,2}?(?P<noun>holdings?|positions?|stakes?|names?|company|companies|"
    r"stocks?|tickers?|shares?|weights?|portion|part|slice|piece|chunk|exposure|allocation|"
    r"sectors?|industry|industries|moves?|movers?|swings?|changes?|gains?|gainers?|rises?|"
    r"increases?|drops?|declines?|loss|losses|losers?|falls?|decreases?)\b"
)
_NOUN_CLASS: Dict[str, str] = {}
for _n in ("holding", "holdings", "position", "positions", "stake", "stakes", "name", "names",
           "company", "companies", "stock", "stocks", "ticker", "tickers"):
    _NOUN_CLASS[_n] = "holding"
for _n in ("share", "shares", "weight", "weights", "portion", "part", "slice", "piece", "chunk",
           "exposure", "allocation"):
    _NOUN_CLASS[_n] = "generic"
for _n in ("sector", "sectors"):
    _NOUN_CLASS[_n] = "sector"
for _n in ("industry", "industries"):
    _NOUN_CLASS[_n] = "industry"
for _n in ("move", "moves", "mover", "movers", "swing", "swings", "change", "changes"):
    _NOUN_CLASS[_n] = "move"
for _n in ("gain", "gains", "gainer", "gainers", "rise", "rises", "increase", "increases"):
    _NOUN_CLASS[_n] = "move+"
for _n in ("drop", "drops", "decline", "declines", "loss", "losses", "loser", "losers", "fall",
           "falls", "decrease", "decreases"):
    _NOUN_CLASS[_n] = "move-"
# "the largest holdings" as a SET (the holdings the ratings were read for), never one name.
_PLURAL_HOLDING_NOUNS = frozenset({"holdings", "positions", "stakes", "names", "companies",
                                   "stocks", "tickers"})
# Every plural rank noun ("loss" is the one singular ending in s). A plural noun bound across
# an appositive comma names a SET ("Among the largest holdings, AAPL rose"): see `_rank`.
_PLURAL_RANK_NOUNS = frozenset(n for n in _NOUN_CLASS if n.endswith("s") and n != "loss")
# Right before a rank word: a partitive that makes a plural rank noun a set ("among the
# largest holdings", "one of the largest holdings").
_SET_LEAD_RE = re.compile(r"\b(?:among|one\s+of|of)\s+(?:(?:the|its|this\s+portfolio's)\s+)?$",
                          re.IGNORECASE)

def _timing_of(phrase: str) -> Optional[str]:
    """before + open → before_open; after + close → after_close; anything else is not a
    timing an earnings row can carry (None)."""
    p = phrase.lower()
    if "pre" in p and "market" in p:
        return TIMING_BEFORE_OPEN
    if "after-hours" in p or "afterhours" in p or "after hours" in p or "post" in p:
        return TIMING_AFTER_CLOSE
    before = p.startswith("before")
    opening = any(w in p for w in ("open", "opening"))
    closing = "clos" in p
    if before and opening:
        return TIMING_BEFORE_OPEN
    if p.startswith("after") and closing:
        return TIMING_AFTER_CLOSE
    return None


# ── Tokens ───────────────────────────────────────────────────────────────────────────────


@dataclass
class _Tok:
    start: int
    end: int
    kind: str                      # ticker | label | a lexicon group name
    value: Any = None              # ticker: canonical (None = ambiguous); label: (kind, label)
    extra: Any = None              # rank tokens: the noun class


def _same_length_lower(s: str) -> str:
    return "".join(c.lower() if len(c.lower()) == 1 else c for c in s)


def _label_regex(labels: Iterable[str]) -> Optional["re.Pattern[str]"]:
    parts = sorted({l for l in labels if isinstance(l, str) and l.strip()}, key=len, reverse=True)
    if not parts:
        return None
    alts = "|".join(r"\s+".join(re.escape(w) for w in p.split()) for p in parts[:_MAX_LABELS])
    return re.compile(r"(?<![A-Za-z0-9])(?:" + alts + r")(?![A-Za-z0-9])", re.IGNORECASE)


@dataclass(frozen=True)
class _Compiled:
    label_re: Optional["re.Pattern[str]"]
    label_kind: Mapping[str, Tuple[str, str]]          # lower label → (kind, label)
    ticker_re: Optional["re.Pattern[str]"]
    form_to_ticker: Mapping[str, Optional[str]]        # form → canonical (None = ambiguous)
    band_part_re: Optional["re.Pattern[str]"]
    band_part_label: Mapping[str, str]                 # lower part → band label


def _compile(cf: ClaimFacts) -> _Compiled:
    label_kind: Dict[str, Tuple[str, str]] = {}

    def add(kind: str, labels: Iterable[str]) -> None:
        for l in labels:
            if isinstance(l, str) and l.strip():
                label_kind.setdefault(" ".join(l.lower().split()), (kind, l))

    # Order: the first kind a label gets wins (a band word never becomes a sector, etc.).
    add("band", cf.band_labels)
    add("dimension", cf.dimension_labels)
    add("sector", cf.sector_labels)
    add("industry", cf.industry_labels)
    add("other", cf.other_labels)

    forms: Dict[str, Optional[str]] = {}
    for t in cf.held:
        for form in held_symbol_forms([t]):
            if form in forms and forms[form] != t:
                forms[form] = None          # two holdings share it: ambiguous
            else:
                forms.setdefault(form, t)
        if len(forms) > _MAX_FORMS:
            break
    ticker_re = None
    if forms:
        alts = "|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True))
        ticker_re = re.compile(r"(?<![A-Za-z0-9$])\$?(?:" + alts + r")(?![A-Za-z0-9])")

    part_label: Dict[str, str] = {}
    for b in cf.band_labels:
        if not isinstance(b, str) or not b.strip():
            continue
        for part in re.split(r"\s+or\s+", b.strip().lower()):
            part = " ".join(part.split())
            if part:
                part_label.setdefault(part, b)
        if b.strip().lower() == "not rated":
            part_label.setdefault("unrated", b)
    part_re = None
    if part_label:
        alts = "|".join(r"\s+".join(re.escape(w) for w in p.split())
                        for p in sorted(part_label, key=len, reverse=True))
        part_re = re.compile(r"\b(?:" + alts + r")\b")
    return _Compiled(_label_regex(label_kind[k][1] for k in label_kind), label_kind, ticker_re,
                     forms, part_re, part_label)


def _tokens(text: str, comp: _Compiled) -> List[_Tok]:
    toks: List[_Tok] = []
    taken = bytearray(len(text))

    def claim(s: int, e: int) -> bool:
        if any(taken[s:e]):
            return False
        for i in range(s, e):
            taken[i] = 1
        return True

    if comp.label_re is not None:
        for m in comp.label_re.finditer(text):
            key = " ".join(m.group(0).lower().split())
            kind = comp.label_kind.get(key)
            if kind is not None and claim(m.start(), m.end()):
                toks.append(_Tok(m.start(), m.end(), "label", kind))
    if comp.ticker_re is not None:
        for m in comp.ticker_re.finditer(text):
            form = m.group(0).lstrip("$")
            if form in comp.form_to_ticker and claim(m.start(), m.end()):
                toks.append(_Tok(m.start(), m.end(), "ticker", comp.form_to_ticker[form]))
    blanked = "".join(" " if taken[i] else ch for i, ch in enumerate(text))
    low = _same_length_lower(blanked)
    ticker_ends = {t.end for t in toks if t.kind == "ticker"}
    for m in _LEX_RE.finditer(low):
        kind = m.lastgroup or ""
        end = m.end()
        if kind == "excl":
            continue
        if kind == "commaand" and any(taken[m.start():m.end()]):
            # ", NVDA and AAPL": the name is blanked to spaces, so the pattern read the comma
            # and the list's own "and" as one ", and" — which cut the list ("BTCUSD, NVDA and
            # AAPL are the largest holdings" bound NVDA and AAPL only, and passed). It is a
            # plain comma: the list goes on.
            kind, end = "comma", m.start() + 1
        if kind == "updown":
            j = m.start()
            while j > 0 and text[j - 1] in " \t":   # the ORIGINAL text: a blanked ticker is spaces
                j -= 1
            if j in ticker_ends:
                kind = "up" if m.group(0) in ("up", "higher") else "down"
            else:
                # "up" / "lower" with no ticker right before it ("AAPL turned lower", "NVDA
                # pushed higher"): a direction the checks cannot bind safely. It used to be
                # DROPPED, which let a reversed direction through; it is refused now.
                kind = "unlisted"
        tok = _Tok(m.start(), end, kind)
        if kind in ("top", "bottom"):
            nm = _RANK_NOUN_RE.match(low, m.end())
            tok.extra = _NOUN_CLASS.get(nm.group("noun")) if nm else None
            tok.value = nm.group("noun") if nm else None     # the noun word itself
        elif kind == "timing":
            tok.value = _timing_of(m.group(0))
        elif kind == "weekday":
            tok.value = m.group(0).rstrip("s") if m.group(0).endswith("days") else m.group(0)
        toks.append(tok)
    if comp.band_part_re is not None:
        lex_taken = bytearray(len(low))
        for t in toks:
            if t.kind not in ("ticker", "label"):
                for i in range(t.start, t.end):
                    lex_taken[i] = 1
        for m in comp.band_part_re.finditer(low):
            if not any(taken[m.start():m.end()]) and not any(lex_taken[m.start():m.end()]):
                key = " ".join(m.group(0).split())
                toks.append(_Tok(m.start(), m.end(), "bandpart", comp.band_part_label.get(key)))
    toks.sort(key=lambda t: (t.start, t.end))
    return toks


def _clauses(toks: Sequence[_Tok]) -> List[List[_Tok]]:
    out: List[List[_Tok]] = [[]]
    for t in toks:
        if t.kind == "sep":
            if out[-1]:
                out.append([])
            continue
        out[-1].append(t)
    return [c for c in out if c]


# ── The checks ───────────────────────────────────────────────────────────────────────────


def _v(code: str, rule: str, tok: _Tok, text: str) -> PortfolioAdviceViolation:
    return PortfolioAdviceViolation(code, rule, (tok.start, tok.end), text[tok.start:tok.end])


_DIR_SIGN = {"up": 1, "down": -1, "flat": 0}


# A ticker named AFTER the clause's last direction word is paired with that word ("BTCUSD
# rose, as did AAPL"). Only these links SAY so; with none ("BTCUSD rose, and AAPL struggled")
# the trailing name has a predicate of its own the checks cannot read — the movers rule refuses
# it (`_trailing_unlinked`), while the pairing still catches a contradicting sign everywhere.
_TRAIL_LINK_BEFORE_RE = re.compile(
    r"[\s,]*(?:(?:and|with)\s+)?(?:(?:as|so)\s+(?:did|does|do|had|has|have|was|were|is|are)"
    r"|followed\s+by|along\s+with|together\s+with|joined\s+by)\s+$",
    re.IGNORECASE)
# "AAPL too." / "AAPL did as well." — only when nothing follows ("AAPL also struggled" has a
# verb of its own and is no link).
_TRAIL_LINK_AFTER_RE = re.compile(
    r"\s*,?\s*(?:(?:did|does|do|was|were|is|are|has|had|have)\s+)?(?:too|as\s+well)"
    r"\s*(?:[.;:!?,)]|$)", re.IGNORECASE)


def _direction_walk(clause: Sequence[_Tok]) -> Tuple[
        List[Tuple[_Tok, _Tok]], Set[int], List[_Tok], Optional[_Tok]]:
    """ONE walk, shared by `_direction` (the sign checks) and `_trailing_unlinked` (the movers
    rule), so the two can never pair differently. Returns (pairs, ids of the direction words
    used, the tickers left pending after the last direction word, that last word)."""
    pending: List[_Tok] = []
    dangling: Optional[_Tok] = None
    last: Optional[_Tok] = None
    used: Set[int] = set()
    pairs: List[Tuple[_Tok, _Tok]] = []
    for t in clause:
        if t.kind in ("comma", "commaand"):
            dangling = None      # "The largest gain was BTCUSD's, and NVDA fell": NVDA is not a gain
        elif t.kind == "ticker":
            if dangling is not None:
                pairs.append((t, dangling))
                used.add(id(dangling))
            else:
                pending.append(t)
        elif t.kind in _DIR_SIGN:
            if pending:
                pairs.extend((p, t) for p in pending)
                used.add(id(t))
                pending = []
                dangling = None
            else:
                dangling = t
            last = t
    trailing: List[_Tok] = []
    if pending and last is not None:
        pairs.extend((p, last) for p in pending)   # "BTCUSD rose, as did AAPL"
        used.add(id(last))
        trailing = list(pending)
    return pairs, used, trailing, last


def _trailing_unlinked(clause: Sequence[_Tok], text: str) -> List[_Tok]:
    """The tickers `_direction_walk` paired with an EARLIER direction word through no link
    ("BTCUSD rose and AAPL struggled": AAPL's own verb is unread). Empty when a link joins
    them ("as did AAPL", "followed by AAPL", "AAPL too")."""
    _pairs, _used, trailing, last = _direction_walk(clause)
    if not trailing or last is None:
        return []
    first, final = trailing[0], trailing[-1]
    if (_TRAIL_LINK_BEFORE_RE.fullmatch(text, last.end, first.start) is not None
            or _TRAIL_LINK_AFTER_RE.match(text, final.end) is not None):
        return []
    return trailing


def _direction(clause: Sequence[_Tok], cf: ClaimFacts, text: str) -> List[PortfolioAdviceViolation]:
    out: List[PortfolioAdviceViolation] = []
    pairs, used, _trailing, _last = _direction_walk(clause)
    for t in clause:
        if t.kind in _DIR_SIGN and id(t) not in used:
            out.append(_v(CLAIM_DIRECTION, "unanchored", t, text))
    for tick, d in pairs:
        if tick.value is None:
            out.append(_v(CLAIM_DIRECTION, "ambiguous", tick, text))
        elif tick.value not in cf.mover_signs:
            out.append(_v(CLAIM_DIRECTION, "not_shown", tick, text))
        elif cf.mover_signs[tick.value] != _DIR_SIGN[d.kind]:
            out.append(_v(CLAIM_DIRECTION, "wrong", d, text))
    return out


def _tickers(clause: Sequence[_Tok]) -> List[_Tok]:
    return [t for t in clause if t.kind == "ticker"]


def _labels(clause: Sequence[_Tok], kind: str) -> List[_Tok]:
    return [t for t in clause if t.kind == "label" and t.value[0] == kind]


def _subset_of_top(names: Sequence[Optional[str]], rank: Sequence[str], at_least: int = 0) -> bool:
    """Every name is within the first len(names) of `rank` — or the first `at_least`, when a
    plural rank noun names a set ("Among the largest holdings, AAPL")."""
    wanted = set(names)
    if None in wanted or not wanted:
        return not wanted
    return wanted <= set(rank[:max(len(wanted), at_least)])


_RANK_STOPS = ("comma", "commaand", "top", "bottom", "conc")


def _bind_after(clause: Sequence[_Tok], i: int) -> Tuple[List[_Tok], bool]:
    """The subjects named after `clause[i]` up to the next comma, rank word or the clause end,
    and whether they were reached across an appositive comma. An appositive is followed across
    ONE plain comma when nothing came before it ("The largest holding, NVDA, fell"); never
    across ", and" ("The largest gain was BTCUSD's, and NVDA fell" binds BTCUSD only)."""
    out: List[_Tok] = []
    j = i + 1
    while j < len(clause):
        t = clause[j]
        if t.kind in _RANK_STOPS:
            if not out and t.kind == "comma":
                for u in clause[j + 1:]:
                    if u.kind in _RANK_STOPS:
                        break
                    if _is_subject(u):
                        out.append(u)
                return out, bool(out)
            break
        if _is_subject(t):
            out.append(t)
        j += 1
    return out, False


def _first_stop(clause: Sequence[_Tok], i: int) -> Optional[str]:
    """The kind of the first comma or rank word after `clause[i]` (None: the clause ends)."""
    for t in clause[i + 1:]:
        if t.kind in _RANK_STOPS:
            return t.kind
    return None


def _is_subject(t: _Tok) -> bool:
    return t.kind == "ticker" or (t.kind == "label" and t.value[0] in ("sector", "industry"))


# A SINGULAR rank noun of these classes names ONE subject of this kind ("the largest holding"
# is one ticker): said of the names before it, it binds the nearest one of that kind.
_SINGULAR_WANTS: Dict[str, str] = {"holding": "ticker", "move": "ticker", "move+": "ticker",
                                   "move-": "ticker", "sector": "sector", "industry": "industry"}


def _nearest_of_kind(pending: Sequence[_Tok], t: _Tok) -> List[_Tok]:
    """What a rank word binds among the names before it. A singular holding / sector /
    industry / move noun takes the nearest name of its kind ("NVDA and JNJ sit with AAPL as the
    largest holding" is about AAPL); anything else (a plural, a generic "share", no noun) takes
    them all ("NVDA and AAPL carry the largest share")."""
    want = _SINGULAR_WANTS.get(t.extra) if t.value not in _PLURAL_RANK_NOUNS else None
    if want is not None:
        for s in reversed(pending):
            if (s.kind == "ticker") if want == "ticker" else (s.kind == "label" and s.value[0] == want):
                return [s]
    return list(pending)


def _rank_binds(clause: Sequence[_Tok], text: str) -> List[Tuple[int, _Tok, List[_Tok], bool]]:
    """Every rank word in the clause as (index, token, the subjects it speaks of, crossed an
    appositive comma). ONE walk, shared by `_rank` (the checks) and `_unanchored_tickers` (what
    a rank word anchors in the movers text), so the two can never bind differently.

    "top": the subjects named before it (consumed; `_nearest_of_kind`), else those after it
    (`_bind_after`: "The largest holdings are NVDA and AAPL"). The names before it run back to
    the last ", and" or to a comma that ends a list ("This portfolio holds NVDA, AAPL, JNJ and
    BTCUSD, with BTCUSD as the largest holding" is about BTCUSD alone, never the whole list).
    "conc" ("concentrated in X"): forward only; the subjects before it are left for a later
    rank word. "bottom": nothing (it is refused whatever it names)."""
    out: List[Tuple[int, _Tok, List[_Tok], bool]] = []
    pending: List[_Tok] = []
    for i, t in enumerate(clause):
        if t.kind == "commaand":
            pending.clear()
        elif _is_subject(t):
            if i > 0 and clause[i - 1].kind == "neg":
                # "JNJ, not NVDA, is the largest holding": a negated name is what the rank
                # word is NOT said of — never bind it (the claim is about JNJ).
                continue
            if pending:
                a, b = pending[-1].end, t.start
                same_kind = pending[-1].kind == t.kind and (
                    t.kind == "ticker" or pending[-1].value[0] == t.value[0])
                if (same_kind and "," in text[a:b]
                        and _LIST_GAP_RE.fullmatch(text, a, b) is None):
                    # ", with BTCUSD": the earlier list is over. Only a name of the SAME kind
                    # ends it: "AAPL, in Technology, is the largest holding" is still about
                    # AAPL (an appositive of another kind), never a vacuous bind to the label.
                    pending.clear()
            pending.append(t)
        elif t.kind == "bottom":
            out.append((i, t, [], False))
            pending.clear()
        elif t.kind == "conc":
            bound, crossed = _bind_after(clause, i)
            out.append((i, t, bound, crossed))
        elif t.kind == "top":
            if pending:
                bound, crossed = _nearest_of_kind(pending, t), False
                pending.clear()
            else:
                bound, crossed = _bind_after(clause, i)
            out.append((i, t, bound, crossed))
    return out


def _rank(clause: Sequence[_Tok], cf: ClaimFacts, text: str) -> List[PortfolioAdviceViolation]:
    out: List[PortfolioAdviceViolation] = []
    movers_ctx = any(t.kind in _DIR_SIGN or t.kind == "movectx" for t in clause)
    signs = {_DIR_SIGN[t.kind] for t in clause if t.kind in ("up", "down")}

    def label_ok(labels: Sequence[_Tok], kind: str, largest: Optional[str]) -> bool:
        return all(largest is not None and l.value[1].lower() == largest.lower()
                   for l in labels if l.value[0] == kind)

    rating_clause = any(
        t.kind in ("rating", "bandpart") or (t.kind == "label" and t.value[0] in ("band", "dimension"))
        for t in clause
    )
    for i, t, bound, crossed in _rank_binds(clause, text):
        if t.kind == "bottom":
            out.append(_v(CLAIM_RANK, "bottom", t, text))
            continue
        if t.kind == "conc":
            names = [b.value for b in bound if b.kind == "ticker"]
            labels = [b for b in bound if b.kind == "label"]
            if not bound:
                # "concentrated in its largest holding, NVDA": the rank word right after it
                # names (and is checked for) what the concentration is in. Anything else bound
                # to nothing ("concentrated in Apple") is refused.
                if _first_stop(clause, i) not in ("top", "bottom"):
                    out.append(_v(CLAIM_RANK, "unbound", t, text))
            elif ((names and not _subset_of_top(names, cf.holding_rank))
                  or not label_ok(labels, "sector", cf.largest_sector)
                  or not label_ok(labels, "industry", cf.largest_industry)):
                out.append(_v(CLAIM_RANK, "not_first", t, text))
            continue
        # A plural noun reached across an appositive comma, or after "among / one of / of", is
        # a set of at least two ("Among the largest holdings, AAPL rose", "AAPL is one of the
        # largest holdings": AAPL within the top two). Said of a subject BEFORE it with no such
        # word, a plural is still exact ("AAPL had the largest gains" = AAPL's were the largest).
        is_set = crossed or _SET_LEAD_RE.search(text, max(0, t.start - 40), t.start) is not None
        at_least = 2 if is_set and t.value in _PLURAL_RANK_NOUNS else 0
        if not bound:
            # A rank word bound to nothing a check can read ("Apple is the largest holding":
            # a company name is not a ticker) is refused, never passed vacuously. One shape is
            # kept: "the largest holdings" (PLURAL) in a rating clause names the set of holdings
            # the ratings were read for ("Growth is Not rated for the largest holdings").
            if not (rating_clause and t.value in _PLURAL_HOLDING_NOUNS):
                out.append(_v(CLAIM_RANK, "unbound", t, text))
            continue
        names = [b.value for b in bound if b.kind == "ticker"]
        labels = [b for b in bound if b.kind == "label"]
        noun = t.extra
        if noun is None or noun == "generic":
            noun = "move" if movers_ctx else noun
        if noun in ("move", "move+", "move-"):
            sign = 1 if noun == "move+" else -1 if noun == "move-" else (
                next(iter(signs)) if len(signs) == 1 else None)
            rank = cf.gain_rank if sign == 1 else cf.drop_rank if sign == -1 else cf.mover_rank
            if labels:
                out.append(_v(CLAIM_RANK, "unsupported", t, text))    # no sector / industry moves
            elif names and not _subset_of_top(names, rank, at_least):
                out.append(_v(CLAIM_RANK, "not_first", t, text))
        elif noun == "holding":
            if names and not _subset_of_top(names, cf.holding_rank, at_least):
                out.append(_v(CLAIM_RANK, "not_first", t, text))
        elif noun == "sector":
            if not label_ok(labels, "sector", cf.largest_sector):
                out.append(_v(CLAIM_RANK, "not_first", t, text))
        elif noun == "industry":
            if not label_ok(labels, "industry", cf.largest_industry):
                out.append(_v(CLAIM_RANK, "not_first", t, text))
        else:   # a generic noun or none: whatever it names must be first
            if ((names and not _subset_of_top(names, cf.holding_rank, at_least))
                    or not label_ok(labels, "sector", cf.largest_sector)
                    or not label_ok(labels, "industry", cf.largest_industry)):
                out.append(_v(CLAIM_RANK, "not_first", t, text))
    return out


def _rating_refuses_names(clause: Sequence[_Tok]) -> bool:
    """True when `_rating` refuses a holding named in this clause (`per_holding`): a rating
    claim (a dimension, a full band or a rating word) that names a band or a rating word."""
    dims = bool(_labels(clause, "dimension"))
    full_bands = bool(_labels(clause, "band"))
    rating_words = any(t.kind == "rating" for t in clause)
    parts = any(t.kind == "bandpart" and t.value for t in clause)
    return (dims or full_bands or rating_words) and (full_bands or parts or rating_words)


def _rating(clause: Sequence[_Tok], cf: ClaimFacts, text: str) -> List[PortfolioAdviceViolation]:
    out: List[PortfolioAdviceViolation] = []
    dims = [t.value[1] for t in _labels(clause, "dimension")]
    full_bands = _labels(clause, "band")
    rating_words = [t for t in clause if t.kind == "rating"]
    parts = [t for t in clause if t.kind == "bandpart" and t.value]
    trigger = bool(dims or full_bands or rating_words)
    if not trigger:
        if parts and any(t.kind in _DIR_SIGN or t.kind == "movectx" for t in clause):
            # "a solid gain", "a high move": a band word used as a size word
            out.extend(_v(CLAIM_MAGNITUDE, "band_word", p, text) for p in parts)
        return out
    names = _tickers(clause)
    band_toks = sorted(full_bands + parts, key=lambda t: t.start)
    if names and _rating_refuses_names(clause):
        out.append(_v(CLAIM_RATING, "per_holding", names[0], text))
    if not band_toks:
        return out
    counts = cf.quality_counts
    if not counts:
        out.append(_v(CLAIM_RATING, "unsupported", band_toks[0], text))
        return out
    known_dims = [d for d in dims if d in counts]
    if dims and not known_dims:
        out.append(_v(CLAIM_RATING, "unsupported", band_toks[0], text))
        return out
    scope = known_dims or list(counts)

    # Polarity: a band right after no / not / without / never is a NEGATIVE claim ("Growth has
    # no Solid or High ratings"); a band right after another band shares its polarity.
    positive: List[Tuple[_Tok, str]] = []
    negative: List[Tuple[_Tok, str]] = []
    prev: Optional[_Tok] = None
    prev_negative = False
    for t in clause:
        if t in band_toks:
            label = t.value[1] if t.kind == "label" else t.value
            is_band_prev = prev is not None and (prev in band_toks)
            neg = (prev is not None and prev.kind == "neg") or (is_band_prev and prev_negative)
            (negative if neg else positive).append((t, label))
            prev_negative = neg
        prev = t

    for b, label in negative:
        if any(int(counts[d].get(label, 0)) > 0 for d in scope):
            out.append(_v(CLAIM_RATING, "present", b, text))
    absent = False
    for b, label in positive:
        if known_dims:
            missing = any(int(counts[d].get(label, 0)) <= 0 for d in scope)
        else:
            missing = all(int(counts[d].get(label, 0)) <= 0 for d in scope)
        if missing:
            absent = True
            out.append(_v(CLAIM_RATING, "absent", b, text))
    if positive and not absent and not any(t.kind == "hedge" for t in clause):
        # An unhedged "Growth is Solid or High" says EVERY holding considered sits in the named
        # band(s): together they must cover all of them, in every dimension in scope.
        named = {label for _, label in positive}
        considered = int(cf.quality_considered)
        for d in scope:
            covered = sum(int(counts[d].get(l, 0)) for l in named)
            if considered <= 0 or covered < considered:
                out.append(_v(CLAIM_RATING, "not_all", positive[0][0], text))
                break
    return out


def _dates(clause: Sequence[_Tok], cf: ClaimFacts, text: str) -> List[PortfolioAdviceViolation]:
    out: List[PortfolioAdviceViolation] = []
    for t in clause:
        if t.kind == "reltime":
            out.append(_v(CLAIM_DATE, "relative", t, text))
        elif t.kind == "month":
            out.append(_v(CLAIM_DATE, "month", t, text))
    marks = [t for t in clause if t.kind in ("weekday", "timing")]
    if not marks:
        return out
    if any(t.kind in _DIR_SIGN for t in clause):
        out.append(_v(CLAIM_DATE, "daily_move", marks[0], text))
        return out
    for t in marks:
        if t.kind == "timing" and t.value is None:
            out.append(_v(CLAIM_DATE, "timing_unknown", t, text))
    events = cf.events
    if not events:
        out.append(_v(CLAIM_DATE, "unsupported", marks[0], text))
        return out

    def fits(ev: Iterable[Tuple[str, Optional[str]]], ms: Sequence[_Tok]) -> bool:
        days = {m.value for m in ms if m.kind == "weekday"}
        timings = {m.value for m in ms if m.kind == "timing" and m.value is not None}
        return any((not days or wd in days) and (not timings or tm in timings) for wd, tm in ev)

    for names, ms in _date_groups(clause):
        rule = "wrong_day" if any(m.kind == "weekday" for m in ms) else "wrong_timing"
        if names:
            for n in names:
                if n.value is None or n.value not in events or not fits(events[n.value], ms):
                    out.append(_v(CLAIM_DATE, rule, n, text))
        elif not any(fits(ev, ms) for ev in events.values()):
            out.append(_v(CLAIM_DATE, rule, ms[0], text))
    return out


def _date_groups(clause: Sequence[_Tok]) -> List[Tuple[List[_Tok], List[_Tok]]]:
    """(tickers, weekday / timing marks) groups, shared by `_dates` (the checks) and
    `_unanchored_tickers` (what a date anchors in the movers text).

    Bind like the directions: a weekday / timing takes the tickers named since the previous
    one; with none pending it joins the previous group ("AAPL reports on Thursday, after the
    close"), else it waits for the tickers after it (until a comma)."""
    groups: List[Tuple[List[_Tok], List[_Tok]]] = []      # (tickers, marks)
    pending: List[_Tok] = []
    waiting: Optional[Tuple[List[_Tok], List[_Tok]]] = None
    joinable = True          # ", and" starts a new claim: never join the group before it
    for t in clause:
        if t.kind in ("comma", "commaand"):
            waiting = None
            joinable = joinable and t.kind == "comma"
        elif t.kind == "ticker":
            if waiting is not None:
                waiting[0].append(t)
            else:
                pending.append(t)
        elif t.kind in ("weekday", "timing"):
            if pending:
                groups.append((pending, [t]))
                pending = []
                waiting = None
            elif waiting is not None:
                waiting[1].append(t)
            elif groups and joinable:
                groups[-1][1].append(t)
            else:
                waiting = ([], [t])
                groups.append(waiting)
            joinable = True
    if pending and groups:
        groups[-1][0].extend(pending)        # "Thursday brings reports from AAPL"
    return groups


# A token anywhere in a MOVERS clause that settles every name in it: a direction (`_direction`
# pairs EVERY ticker of a clause that has one, so each is checked), a movement word that is
# itself refused (`unlisted`), and a rank / date claim that is refused whatever it names
# (`bottom`, a relative day, a month). Nothing else is clause-wide (round-2 review: a hedge or
# a bare "held" anywhere in the clause used to excuse every name in it).
_CLAUSE_ANCHORS = frozenset({"up", "down", "flat", "unlisted", "bottom", "reltime", "month"})

# A list of names: the gap between two names is only a comma and / or a joining word.
_LIST_GAP_RE = re.compile(r"\s*(?:,\s*)?(?:(?:and|or|plus|as\s+well\s+as)\s+)?", re.IGNORECASE)
# From a composition phrase to the first name of its list: at most three plain words
# ("holds NVDA", "held directly through BTCUSD", "holds shares of NVDA").
_COMPOSE_LEAD_RE = re.compile(r"\s+(?:[a-z'-]+\s+){0,3}", re.IGNORECASE)
# Right after a list: "... appear in the movers rows" (the names ARE rows; no claim on them).
_ROWS_AFTER_RE = re.compile(
    r"\s+(?:also\s+)?(?:appear|appears|appeared|is\s+listed|are\s+listed)\s+(?:in|on|among)\s+"
    r"(?:the\s+)?(?:weekly\s+)?movers?\b", re.IGNORECASE)
# Right before a list: "The movers rows include / list / show ...".
_ROWS_BEFORE_RE = re.compile(
    r"\bmovers?\s+rows?\s+(?:list|lists|listed|show|shows|showed|include|includes|included)"
    r"\s+$", re.IGNORECASE)


def _name_lists(clause: Sequence[_Tok], text: str) -> List[List[_Tok]]:
    """The clause's names (tickers and labels) grouped into lists: consecutive names whose gap
    is only a comma and / or a joining word ("NVDA, AAPL, and BTCUSD")."""
    lists: List[List[_Tok]] = []
    for t in clause:
        if t.kind not in ("ticker", "label"):
            continue
        if lists and _LIST_GAP_RE.fullmatch(text, lists[-1][-1].end, t.start):
            lists[-1].append(t)
        else:
            lists.append([t])
    return lists


# A composition list ends the sentence or clause ("holds NVDA, JNJ, and AAPL."). When words
# follow its last name after a ", and" / ", or", that name starts a predicate of its own
# ("This portfolio holds NVDA and JNJ, and AAPL struggled"): it is not part of the list.
_LIST_END_RE = re.compile(r"\s*(?:[.;:!?)\]]|$)")
_COMMA_JOIN_RE = re.compile(r"\s*,\s*(?:and|or)\s+", re.IGNORECASE)


def _composition_span(names_list: Sequence[_Tok], text: str) -> List[_Tok]:
    """The names a composition phrase opening `names_list` actually lists: all of them when
    the list ends its clause; otherwise only those before the last ", and" / ", or" join."""
    if _LIST_END_RE.match(text, names_list[-1].end) is not None:
        return list(names_list)
    for k in range(len(names_list) - 1, 0, -1):
        if _COMMA_JOIN_RE.fullmatch(text, names_list[k - 1].end, names_list[k].start):
            return list(names_list[:k])
    return list(names_list)


def _unanchored_tickers(clause: Sequence[_Tok], cf: ClaimFacts,
                        text: str) -> List[PortfolioAdviceViolation]:
    """MOVERS text only (2026-12-10 review; made per-name in the round-2 review). The prompt
    asks for each named holding "in the same clause as the direction its row gives", so a
    ticker in a movers clause is refused unless a check reads a claim about THAT ticker:

    * a direction anywhere in the clause, a refused movement word, or a refused rank / date
      word (`_CLAUSE_ANCHORS`);
    * a rating clause that refuses any holding it names (`_rating_refuses_names`);
    * a rank word bound to it (`_rank_binds`) or an earnings weekday / timing grouped with it
      (`_date_groups`) — the same walks the checks use;
    * a list it belongs to that a composition phrase directly opens ("This portfolio is made up
      of NVDA, AAPL and BTCUSD") or that is called the movers rows ("AAPL and BTCUSD appear in
      the movers rows", "The movers rows include AAPL and BTCUSD").

    A hedge ("among", "some", "include") or a composition phrase elsewhere in the clause
    anchors nothing: "NVDA was among the week's zigzaggers" and "NVDA, held directly,
    zigzagged" are refused. One finding per unanchored ticker; a name called a movers row that
    has none ("JNJ appears in the movers rows" with no weekly figure) is `not_shown`."""
    names = _tickers(clause)
    if not names:
        return []
    if _rating_refuses_names(clause):
        return []
    if any(t.kind in _CLAUSE_ANCHORS for t in clause):
        # A direction anchors the names it is paired with — except a name tacked on after
        # the last direction word with no link ("BTCUSD rose and AAPL struggled").
        return [_v(CLAIM_DIRECTION, "unanchored_ticker", n, text)
                for n in _trailing_unlinked(clause, text)]
    out: List[PortfolioAdviceViolation] = []
    anchored: Set[int] = set()
    for _i, _t, bound, _crossed in _rank_binds(clause, text):
        anchored.update(id(b) for b in bound)
    for tickers, _marks in _date_groups(clause):
        anchored.update(id(n) for n in tickers)
    index = {id(t): k for k, t in enumerate(clause)}
    for names_list in _name_lists(clause, text):
        first, last = names_list[0], names_list[-1]
        k = index[id(first)]
        prev = clause[k - 1] if k > 0 else None
        opened = (prev is not None and prev.kind == "compose"
                  and _COMPOSE_LEAD_RE.fullmatch(text, prev.end, first.start) is not None)
        rows = (_ROWS_AFTER_RE.match(text, last.end) is not None
                or _ROWS_BEFORE_RE.search(text, max(0, first.start - 80), first.start) is not None)
        if rows:
            for n in names_list:
                if n.kind == "ticker" and (n.value is None or n.value not in cf.mover_signs):
                    out.append(_v(CLAIM_DIRECTION, "not_shown", n, text))
        if rows:
            anchored.update(id(n) for n in names_list)
        elif opened:
            anchored.update(id(n) for n in _composition_span(names_list, text))
    out.extend(_v(CLAIM_DIRECTION, "unanchored_ticker", n, text) for n in names
               if id(n) not in anchored)
    return out


def _check_text(raw: str, cf: ClaimFacts, comp: _Compiled,
                field_name: Optional[str] = None) -> List[PortfolioAdviceViolation]:
    text = normalize_for_scan(raw)[:MAX_CLAIM_SCAN_CHARS]
    if not text.strip():
        return []
    toks = _tokens(text, comp)
    out: List[PortfolioAdviceViolation] = []
    for t in toks:
        if t.kind == "quant":
            out.append(_v(CLAIM_QUANTIFIER, "word", t, text))
        elif t.kind == "comp":
            out.append(_v(CLAIM_COMPARISON, "comparison", t, text))
        elif t.kind == "mag":
            out.append(_v(CLAIM_MAGNITUDE, "word", t, text))
        elif t.kind == "unlisted":
            out.append(_v(CLAIM_DIRECTION, "unlisted", t, text))
    for clause in _clauses(toks):
        out.extend(_direction(clause, cf, text))
        out.extend(_rank(clause, cf, text))
        out.extend(_rating(clause, cf, text))
        out.extend(_dates(clause, cf, text))
        if field_name == SECTION_MOVERS:
            out.extend(_unanchored_tickers(clause, cf, text))
    out.sort(key=lambda v: (v.span[0], v.code, v.rule))
    return out


def check_claims(parsed: Mapping[str, Any], fields: Sequence[str],
                 cf: ClaimFacts) -> List[PortfolioAdviceViolation]:
    """Every claim finding over the named string fields, each tagged with its `field`. A field
    that is missing, not text or empty is skipped (the shape is `scan_digest_fields`' rule).
    The `movers` field also refuses a named holding with no recognised direction.
    Never raises: an internal error is one `claim_internal:error` finding (fails closed)."""
    try:
        comp = _compile(cf)
        out: List[PortfolioAdviceViolation] = []
        for name in fields:
            value = parsed.get(name) if isinstance(parsed, Mapping) else None
            if isinstance(value, str) and value.strip():
                out.extend(replace(v, field=name) for v in _check_text(value, cf, comp, name))
        return out
    except Exception as e:  # noqa: BLE001 — a validator must never take the caller down
        logger.exception("[portfolio_digest_claims] check_claims failed: %s: %s",
                         type(e).__name__, e)
        return [PortfolioAdviceViolation(CLAIM_INTERNAL, "error", (0, 0), "")]


def claim_repair_hint(violations: Iterable[PortfolioAdviceViolation]) -> str:
    """One line per violated claim code, in a stable order ("" when none)."""
    codes = sorted({v.code for v in violations
                    if isinstance(v, PortfolioAdviceViolation) and v.code in CLAIM_REPAIR_HINTS})
    return "\n".join(f"- {CLAIM_REPAIR_HINTS[c]}" for c in codes)


def weekday_name(d: Any) -> Optional[str]:
    """A date's lower-case English weekday, the form `ClaimFacts.events` holds."""
    try:
        return _WEEKDAYS[d.weekday()]
    except (AttributeError, IndexError, TypeError):
        return None
