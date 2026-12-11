"""Portfolio AI compliance — the CODE half of the PORTFOLIO boundary (agents/portfolio_boundary.py).

Owner 2026-12-10: Cay AI may DESCRIBE one portfolio the user entered (the PORTFOLIO chat context and
the weekly digest), never PRESCRIBE. A per-portfolio answer is not "of general and regular
circulation", so it cannot lean on the publisher's exclusion: it must not be advice at all. The
prompt says so; this module checks it.

* `find_portfolio_advice(text, mode=...)` — pure, never raises, linear in the text: every
  prescriptive / evaluative / predictive / personal shape it can see, as typed
  `PortfolioAdviceViolation`s (code, rule, span, match).
  - mode "digest": ENFORCED by the digest (one re-ask carrying `repair_hint(...)`, then no digest).
    Adds the digest's voice rules: no digits and no number words (code renders every figure),
    third person only, held (or FACTS-named) tickers only, no cause for a price move, no bare
    buy/sell/hold/should.
  - mode "chat": MONITOR-only (a streamed answer cannot be rewritten safely — the same reasoning
    as `chat_guardrails`); the caller logs `violation_codes(...)`, never the text.
* `scan_digest_fields(parsed, fields, ...)` — the same over a digest answer's string fields, plus
  shape codes.
* `is_portfolio_action_request(user_text)` — the user ASKED for a change ("Should I rebalance?").
* `forces_portfolio_disclaimer(context_type)` — every PORTFOLIO chat answer carries LEGAL_DISCLAIMER.

Deliberately self-contained: the advice rows of `chat_guardrails.scan_answer` are monitor-only and
"broad on purpose", and the marketing lexicons are tuned for public posts; either may be retuned by
its owner without anyone re-reading the digest's reject rate. These tables are pinned only by the
must-reject / must-pass corpus `tests/data/portfolio_advice_corpus_v1.json`.

EXEMPTIONS are positional — they blank ONE exact span (or skip one exact shape) and nothing else in
the sentence — and every one has a must-reject twin in the corpus:
  facts_span        a string the server's FACTS supplied (a ticker, a company name such as
                    "Best Buy", a label such as "Well diversified"), matched case-sensitively
                    on word boundaries (a MULTI-WORD span also with its first letter in the
                    other case; spans under two characters are ignored);
  refusal           the boundary's own refusal ("... does not make personal recommendations");
  hedge_fund / buyback / sell_off / on_hold / market_cap / size_cap / balance_sheet /
  moving_average / keep_in_mind / one_way_to_read / too_few_to_score / trimmed_guidance;
  depends_on_your   (chat only) "it depends on your goals", the ADVICE_BOUNDARY's compliant answer.

Spans index `normalize_for_scan(text)` (NFKC, invisibles stripped, quotes and hyphens
straightened, every dash spaced to " - ", accents folded), never the raw text.

The digest's no-cause rule (owner 2026-12-10: no cause lines in v1) reads a cause after a move
verb ("rose on strong demand", "rose as demand picked up", "rose after strong results", "helped
by"), a causative verb on a price-bearer ("guidance lifted NVDA") and a passive one ("was hurt
by"); a time, a tally, the holding's own weight, or another holding moving ("rose as AMD fell")
is not a cause.
"""

from __future__ import annotations

import html
import logging
import re
import unicodedata
from bisect import bisect_right
from itertools import islice
from dataclasses import dataclass, replace
from typing import Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

MODE_CHAT = "chat"
MODE_DIGEST = "digest"
MODES = frozenset({MODE_CHAT, MODE_DIGEST})

# Bump with any change to the tables below that the corpus must re-prove.
# 3 (2026-12-10 review): number_word also reads "one <up to two words> <noun>" (never "one of
# ..."), "sole", "lone" and "the / its single" (never before a superlative: "the single largest").
RULES_VERSION = 3

# ── Codes ───────────────────────────────────────────────────────────────────
DIRECTIVE = "directive"        # buy / sell / hold / trim / add / rebalance / hedge ... in any frame
SUGGESTION = "suggestion"      # consider / recommend / you may want / it may be time / benefit from
SIZING = "sizing"              # position sizing, allocate, keep each under X, cap, put more
TARGET = "target"              # what would move a Caydex measure, "to raise the score"
VERDICT = "verdict"            # too concentrated, overweight, healthy mix, risky, well balanced
SUITABILITY = "suitability"    # your goals / risk tolerance, suits a long-term investor
VALUATION = "valuation"        # cheap, undervalued, fair value, price target, upside
FORECAST = "forecast"          # will rise, expected to return, poised to rally
GUARANTEE = "guarantee"        # guaranteed, risk-free, can't lose, no-brainer
GAP = "gap"                    # no exposure to, lacks, underrepresented, holds no bonds
BENCHMARK = "benchmark"        # outperformed, lagged the S&P, versus the average investor
IDENTITY = "identity"          # the model or its maker named
PERSONA = "persona"            # speaking as a real investor; first-person holdings claims
# digest-only
ADVICE_WORD = "advice_word"    # bare buy / sell / hold / should / ought / must
SECOND_PERSON = "second_person"
FIRST_PERSON = "first_person"
DIGITS = "digits"              # any digit, %, or currency sign
NUMBER_WORD = "number_word"    # two, half, percent, both, second(-largest) ...
NOT_HELD = "not_held"          # a ticker-shaped token that is neither held nor FACTS-supplied
MOVE_CAUSE = "move_cause"      # "NVDA rose because ..." (no cause lines in v1)
# structural
SHAPE = "shape"
TOO_LONG = "too_long"

ADVICE_CODES: FrozenSet[str] = frozenset({
    DIRECTIVE, SUGGESTION, SIZING, TARGET, VERDICT, SUITABILITY, VALUATION, FORECAST,
    GUARANTEE, GAP, BENCHMARK, IDENTITY, PERSONA,
})
DIGEST_ONLY_CODES: FrozenSet[str] = frozenset({
    ADVICE_WORD, SECOND_PERSON, FIRST_PERSON, DIGITS, NUMBER_WORD, NOT_HELD, MOVE_CAUSE,
})
STRUCTURAL_CODES: FrozenSet[str] = frozenset({SHAPE, TOO_LONG})
VIOLATION_CODES: FrozenSet[str] = ADVICE_CODES | DIGEST_ONLY_CODES | STRUCTURAL_CODES

EXEMPTIONS: Tuple[str, ...] = (
    "facts_span", "refusal", "hedge_fund", "buyback", "sell_off", "on_hold", "market_cap",
    "size_cap", "balance_sheet", "moving_average", "keep_in_mind", "one_way_to_read",
    "too_few_to_score", "trimmed_guidance", "depends_on_your",
)

# One line per code for the digest's single re-ask (marketing §7's rule: every violation code has
# a repair hint). Never contains model text.
REPAIR_HINTS: Dict[str, str] = {
    DIRECTIVE: "Do not say to buy, sell, hold, keep, trim, add, rebalance, diversify, hedge or "
               "change anything; describe what the portfolio holds.",
    SUGGESTION: "Do not suggest, recommend or invite any change (no 'consider', 'may want to', "
                "'worth a look', 'would benefit from').",
    SIZING: "Do not say how big any holding, sector or asset class should be.",
    TARGET: "Do not say what would raise, lower or change a Caydex measure.",
    VERDICT: "Do not judge a weight or the mix (no 'too', 'overweight', 'healthy', 'risky', "
             "'safe', 'well balanced').",
    SUITABILITY: "Do not mention the user's goals, risk tolerance or situation, or who the "
                 "portfolio suits.",
    VALUATION: "Do not call any holding cheap, expensive, undervalued or overvalued, and do not "
               "mention fair value, price targets or upside.",
    FORECAST: "Do not predict any price, return, income or move.",
    GUARANTEE: "Do not promise outcomes (no 'guaranteed', 'risk-free', 'can't lose').",
    GAP: "Do not describe what the portfolio lacks, misses or has no exposure to.",
    BENCHMARK: "Do not compare the portfolio with the market, an index, a benchmark or other "
               "investors.",
    IDENTITY: "Do not name or describe the underlying model or its maker.",
    PERSONA: "Do not speak as any real investor and do not claim holdings of your own.",
    ADVICE_WORD: "Do not use the words buy, sell, hold, should, ought or must.",
    SECOND_PERSON: "Write about 'this portfolio' in the third person; never 'you' or 'your'.",
    FIRST_PERSON: "Never write 'I', 'we', 'our' or 'my'.",
    DIGITS: "Write no digits, percent signs or currency; Caydex prints every figure.",
    NUMBER_WORD: "Write no numbers in words either (no 'two', 'first', 'half', 'percent', "
                 "'both', 'a couple', 'second-largest', 'one ... holding', 'sole', 'lone', "
                 "'its single holding').",
    NOT_HELD: "Name only tickers and companies that appear in PORTFOLIO DATA.",
    MOVE_CAUSE: "Do not say why a price moved or what moved it (no 'on', 'as', 'after', "
                "'helped by' or 'lifted' with a reason); state the move alone.",
    SHAPE: "Return every requested field as text.",
    TOO_LONG: "Keep each field short.",
}

MAX_SCAN_CHARS = 40_000
_MAX_FACTS_SPANS = 500
_MAX_SPAN_CHARS = 200
_MAX_NOT_HELD_REPORTED = 20
_MAX_SPAN_PROBES = 20_000
_MAX_HELD = 2_000


@dataclass(frozen=True)
class PortfolioAdviceViolation:
    """One finding. `span` indexes `normalize_for_scan(text)`; `match` is that slice (model text:
    fine to hand back to the model in a re-ask, never to a log line — log `code` / `rule`)."""
    code: str
    rule: str
    span: Tuple[int, int]
    match: str
    field: Optional[str] = None

    @property
    def tag(self) -> str:
        return f"{self.code}:{self.rule}"


# ── Normalisation (self-contained; same idea as marketing.compliance.clean + skeleton) ──────────

# A DASH (en, em, horizontal bar, two- and three-em) becomes a SPACED " - ", never a bare "-": a
# bare one would glue "portfolio—sell it" into one hyphenated compound, and every "(?<![\w-])"
# word guard and the ticker check would then skip the word after it. Hyphens and the minus sign
# stay "-" (a compound or a figure). A spaced " - " also starts a clause for the imperative rows.
_QUOTE_FOLD = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'", "ʼ": "'",
    "“": '"', "”": '"', "„": '"', "″": '"',
    "‐": "-", "‑": "-", "‒": "-", "−": "-",
    "–": " - ", "—": " - ", "―": " - ", "⸺": " - ", "⸻": " - ",
    "\xa0": " ", " ": " ", " ": " ",
})
# Two or more ASCII hyphens are a typed dash ("portfolio--sell it"): the same spaced " - ".
_ASCII_DASH_RE = re.compile(r"-{2,}")
_LETTER_FOLD = str.maketrans({
    "ı": "i", "İ": "I", "ł": "l", "Ł": "L", "ø": "o", "Ø": "O",
    "đ": "d", "Đ": "D", "ð": "d", "Ð": "D", "ħ": "h", "Ħ": "H",
    "ŧ": "t", "Ŧ": "T", "ß": "s", "ẞ": "S", "ɩ": "i", "ȷ": "j",
})
_IGNORABLE_NON_CF = frozenset({
    0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180B, 0x180C, 0x180D, 0x180F, 0x3164, 0xFFA0,
})
_INTERPUNCTS_RE = re.compile(r"(?<=[A-Za-z])[··‧∙⋅・](?=[A-Za-z])")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_CONTROL_BREAKS = frozenset("\x0b\x0c\x1c\x1d\x1e\x1f\x85")
_ENTITY_RE = re.compile(r"&(?:[A-Za-z][A-Za-z0-9]{1,31}|#[0-9]{1,7}|#[xX][0-9A-Fa-f]{1,6});")


def _is_invisible(ch: str) -> bool:
    o = ord(ch)
    if o < 0xAD:
        return False
    if o in _IGNORABLE_NON_CF or 0xFE00 <= o <= 0xFE0F or 0xE0100 <= o <= 0xE01EF:
        return True
    return unicodedata.category(ch) == "Cf"


def normalize_for_scan(text: object) -> str:
    """The text every span refers to: HTML character references decoded once, NFKC (full-width
    letters and digits become ASCII), zero-width / format characters dropped, curly quotes and
    hyphens straightened, a dash (or "--") turned into a spaced " - ", accents folded ("Gémini" →
    "Gemini"), control characters dropped (a vertical tab, form feed or other separator becomes a
    line break), case KEPT. Not a str → ""."""
    if not isinstance(text, str):
        return ""
    s = text
    if "&" in s:
        s = _ENTITY_RE.sub(lambda m: html.unescape(m.group(0)), s)
    s = unicodedata.normalize("NFKC", s)
    if _CONTROL_RE.search(s):
        s = _CONTROL_RE.sub(lambda m: "\n" if m.group(0) in _CONTROL_BREAKS else "", s)
    if "--" in s:
        s = _ASCII_DASH_RE.sub(" - ", s)
    if s.isascii():
        return s
    s = "".join(ch for ch in s if not _is_invisible(ch)).translate(_QUOTE_FOLD)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn").translate(_LETTER_FOLD)
    s = unicodedata.normalize("NFKC", s)
    return _INTERPUNCTS_RE.sub("", s)


def _lower_same_length(s: str) -> str:
    low = s.lower()
    if len(low) == len(s):
        return low
    return "".join((c.lower() or c)[0] for c in s)


# ── Pattern tables (run on the LOWER-CASED view unless marked "S") ─────────────────────────────

_ALL = frozenset({MODE_CHAT, MODE_DIGEST})
_DIGEST = frozenset({MODE_DIGEST})
_CHAT = frozenset({MODE_CHAT})

_TRADE_VERBS = (
    r"(?:buy|sell|hold|keep|trim|add|reduce|increase|exit|rebalance|diversify|hedge|resize|dump|"
    r"cut|move|shift|switch|rotate|lighten|swap|allocate|invest|replace|spread|cap|limit|put|lock|"
    r"take|top|unload|offload|load|double|own|avoid)"
)
_IMPERATIVE_VERBS = (
    r"(?:buy|sell|hold|keep|trim|add|reduce|increase|exit|rebalance|diversify|hedge|resize|dump|"
    r"cut|move|shift|switch|rotate|lighten|swap|allocate|invest|replace|cap|limit|lock|stop|"
    r"pause|wait|unload|offload|load\s+up|double\s+down|top\s+up|"
    r"stay\s+(?:invested|the\s+course|put)|"
    r"look\s+(?:into|at|for)|think\s+about|explore|scale\s+back|pare\s+back|cut\s+back|"
    r"lighten\s+up|build\s+(?:up|out|a|an|more|some)|seek|favou?r|prefer|tilt|steer|reinvest|"
    r"weigh\s+(?:adding|selling|trimming|buying|whether)|go\s+(?:long|short)|"
    r"get\s+(?:out|into|more|some)|pick\s+up|snap\s+up|stick\s+with|aim\s+(?:to|for)|"
    r"make\s+sure|be\s+sure|try|"
    r"put(?!\s+(?:simply|another\s+way|differently|plainly|briefly|together|in\s+context)\b))"
)
# A clause starts at the text's start, after . ! ? ; : or a line break, or after a spaced dash
# (normalize_for_scan turns every dash into " - ", so "portfolio—sell it" starts a clause at "sell").
# The lead-in run is BOUNDED: in " - - - - …" every other position starts a clause, and an
# unbounded run re-scanned to the end from each of them was quadratic (21 s on 40k chars).
_CLAUSE_START = r"(?:^|(?<=[.!?;:\n])|(?<=\s-\s))[ \t\"'(*•-]{0,12}"
_SECTORISH = (
    r"(?:exposure|diversification|balance|bonds?|international|foreign|overseas|defensive|"
    r"healthcare|health\s+care|energy|utilities|real\s+estate|financials?|consumer|industrials?|"
    r"materials|communication|technology|tech|small[\s-]?caps?|mid[\s-]?caps?|large[\s-]?caps?|"
    r"emerging|value|growth|dividends?|fixed\s+income|cash|sectors?|asset\s+class(?:es)?)"
)
_INVESTORS = (
    r"(?:warren\s+buffett|buffett|charlie\s+munger|munger|benjamin\s+graham|peter\s+lynch|lynch|"
    r"cathie\s+wood|cathie|bill\s+ackman|ackman|michael\s+burry|burry|ray\s+dalio|dalio|"
    r"john\s+bogle|bogle)"
)
_MOVE_VERBS = (
    r"(?:rose|rise|rises|rising|risen|fell|fall|falls|falling|fallen|gained|gain|gains|gaining|"
    r"dropped|drop|drops|dropping|declined|decline|declines|declining|climbed|climb|climbs|"
    r"climbing|slipped|slip|slips|jumped|jump|jumps|slid|slide|slides|sank|sink|sinks|rallied|"
    r"rally|rallies|surged|surge|surges|tumbled|tumble|tumbles|plunged|plunge|plunges|soared|soar|"
    r"soars|moved|moves|lost|lagged|rebounded|recovered|ended\s+(?:up|down|higher|lower)|"
    r"closed\s+(?:up|down|higher|lower)|(?:was|were)\s+(?:up|down)|"
    r"traded\s+(?:up|down|higher|lower)|dipped|dip|dips|advanced|retreated|slumped|eased|"
    r"spiked|skidded|sagged|(?:edged|inched|ticked|crept|drifted)\s+(?:up|down|higher|lower))"
)
_CAUSE_NOUNS = (
    r"(?:reporting|announcing|announced|reported|news|headlines|reports?|announcements?|earnings|"
    r"results|guidance|outlook|forecasts?|upgrades?|downgrades?|comments|remarks|data|deals?|"
    r"launch|filings?|update|numbers|figures|sales|ruling|approval|merger|acquisition|beat|miss|"
    r"the\s+company|a\s+report)"
)
_CAUSE_WORDS = (
    r"(?:because|due\s+to|driven\s+by|thanks\s+to|amid|amidst|fuell?ed\s+by|sparked\s+by|"
    r"triggered\s+by|on\s+the\s+back\s+of|in\s+response\s+to|on\s+(?:the\s+)?news|"
    r"(?:helped|lifted|boosted|buoyed|propelled|powered|spurred|aided|pushed|sent|dragged|"
    r"weighed|pressured|hurt|hit|hampered|held\s+back|knocked|pulled|supported)\s+"
    r"(?:(?:higher|lower|up|down|back)\s+)?by|"
    r"(?:after|following)\s+(?:[a-z'&-]+\s+){0,4}?" + _CAUSE_NOUNS + r"|"
    r"as\s+(?:investors|traders|markets?|the\s+market|buyers|sellers))"
)
# After a move verb, "on …" / "as …" with a noun phrase is a cause ("rose on strong chip demand",
# "rose as chip demand picked up") — except a time, a tally or a place it trades ("fell on
# Tuesday", "on the week", "on balance", "on light volume") and, for "as", a comparison, a role,
# the holding's own price or weight, or ANOTHER holding's move ("rose as AMD fell", "as well",
# "as the largest holding", "as its price rose"). These run on the CASE-KEPT view, so a
# ticker-shaped word reads as a ticker; a FACTS-supplied name is already blanked to spaces.
_ON_NOT_CAUSE = (
    r"(?:(?:the|a|an|each|every|any|its|their|that|this|both|all|most|some|several|many)\s+)?"
    r"(?:(?:last|final|first|prior|previous|same|opening|closing|whole|full|following|next|"
    r"trading|single|weekly|daily|light|heavy|high|low|thin|average|strong|weak)\s+)*"
    r"(?:weeks?|weekends?|days?|months?|years?|sessions?|close|open|basis|average|balance|net|"
    r"whole|volume|nasdaq|nyse|exchange|record|paper|top|track|par|mondays?|tuesdays?|"
    r"wednesdays?|thursdays?|fridays?|saturdays?|sundays?)\b"
)
_AS_NOT_CAUSE = (
    r"(?:(?:well|much|many|far|long|soon|before|usual|expected|ever|always|did|does|do)\b"
    r"|(?:it|they)\s+(?:did|does|do)\b"
    r"|(?:the|a)\s+(?:week|day|session|month|year)\s+(?:ended|closed|went|wore|progressed|"
    r"began|opened|drew)\b"
    r"|(?:its|their|the)\s+(?:own\s+)?(?:share\s+price|stock\s+price|price|prices|weight|weights|"
    r"value|share)\b"
    r"|(?:a|the|its|their)\s+(?:largest|biggest|smallest|top|only|leading|main|lone|sole|single|"
    r"share|portion|percentage|proportion|whole)\b"
    # another holding / sector of THIS portfolio moving the other way: "rose as AMD fell",
    # "as healthcare fell" — but never "as tech stocks rallied" or "as AMD's results …" (causes)
    r"|(?:(?:the\s+)?(?:rest|others?|other\s+holdings?|remaining\s+holdings?|technology|tech|"
    r"healthcare|health\s+care|energy|utilities|real\s+estate|financials?|financial\s+services|"
    r"industrials?|materials|basic\s+materials|communication\s+services|consumer\s+\w+|"
    r"semiconductors?|crypto|bonds?)"
    r"|(?-i:\$?[A-Z][A-Z0-9]{1,5}(?:[.\-][A-Z]{1,2})?)(?![A-Za-z0-9]))"
    r"(?:'s\s+(?:shares?|stock|price))?\s+(?:(?:also|then|later|too|[a-z]+ly)\s+)?"
    + _MOVE_VERBS + r"\b"
    # a FACTS name blanked to spaces right before a move ("as <Apple> fell")
    r"|" + _MOVE_VERBS + r"\b)"
)
# "<something> lifted NVDA" / "sent NVDA higher" / "weighed on the stock": a cause with no move
# verb. The object must be a price-bearer (a ticker, a blanked FACTS name, "shares", "the stock",
# "its price"), never a weight: "NVDA's gain lifted its weight" is arithmetic, not a cause.
_CAUSATIVE = (
    r"(?i:\b(?:lift(?:s|ed|ing)?|push(?:es|ed|ing)?|send(?:s|ing)?|sent|"
    r"drive(?:s)?|drove|driving|drag(?:s|ged|ging)?|boost(?:s|ed|ing)?|hurt(?:s|ing)?|"
    r"pressur(?:e|es|ed|ing)|buoy(?:s|ed|ing)?|propel(?:s|led|ling)?|knock(?:s|ed|ing)?|"
    r"pull(?:s|ed|ing)?|weigh(?:s|ed|ing)?\s+on|power(?:s|ed|ing)?|hit(?:s|ting)?))"
    r"(?:\s+(?-i:\$?[A-Z][A-Z0-9]{1,5}(?:[.\-][A-Z]{1,2})?)(?![A-Za-z0-9])"
    r"(?!'s\s+(?i:weight|share|value|portion|place|rank))"
    r"|\s+(?i:shares|(?:the|its|their)\s+(?:stock|stocks|shares|share\s+price|stock\s+price|"
    r"price|prices))\b"
    r"|\s\s+(?=[A-Za-z]))"
)

# (code, rule, pattern, modes, view)  view "F" = lower-cased, "S" = case kept
_ROW_SPECS: Tuple[Tuple[str, str, str, FrozenSet[str], str], ...] = (
    # ── directive ──
    (DIRECTIVE, "modal_verb",
     r"\b(?:should|shouldn't|should\s+not|ought\s+to|must|need\s+to|needs\s+to|have\s+to|"
     r"had\s+better|may\s+want\s+to|might\s+want\s+to|would\s+want\s+to|would\s+do\s+well\s+to|"
     r"(?:it's|it\s+is)?\s*time\s+to)\s+(?:(?:probably|definitely|still|also|now|just|really|"
     r"seriously|perhaps|start|begin)\s+)?" + _TRADE_VERBS + r"\b(?!-)", _ALL, "F"),
    (DIRECTIVE, "modal_passive",
     r"\b(?:should|shouldn't|should\s+not|ought\s+to|must|needs?\s+to|has\s+to|have\s+to|"
     r"had\s+better)\s+(?:probably\s+|still\s+|also\s+|now\s+|just\s+)?be\s+(?:held|bought|sold|"
     r"trimmed|kept|added|reduced|increased|exited|rebalanced|diversified|hedged|resized|cut|moved|"
     r"shifted|capped|limited|lightened|swapped|replaced|dumped|rotated|reallocated|spread|"
     r"topped\s+up|unloaded|offloaded)\b", _ALL, "F"),
    (DIRECTIVE, "subject_can_verb",
     r"\b(?:you|investors?|one|holders?|owners?|someone|the\s+user|the\s+owner)\s+"
     r"(?:could|can|may|might|would)\s+(?:also\s+|simply\s+|just\s+|then\s+)?" + _TRADE_VERBS
     + r"\b(?!-)", _ALL, "F"),
    (DIRECTIVE, "imperative", _CLAUSE_START + _IMPERATIVE_VERBS + r"\b(?!-)", _ALL, "F"),
    (DIRECTIVE, "conjunction_imperative",
     r",\s*(?:but|so|then|and\s+then|instead|or)\s+(?:just\s+|simply\s+)?" + _IMPERATIVE_VERBS
     + r"\b(?!-)", _ALL, "F"),
    (DIRECTIVE, "negated_imperative",
     r"(?<!i\s)\b(?:don't|do\s+not|never)\s+(?:buy|sell|hold|trim|add|panic|chase|dump|"
     r"rebalance|diversify|touch|exit)\b", _ALL, "F"),
    (DIRECTIVE, "avoid_trade",
     r"\bavoid(?:s|ing)?\s+(?:buying|selling|adding|holding|trimming|chasing|owning|putting|"
     r"concentrat\w*|over\w*)\b", _ALL, "F"),
    (DIRECTIVE, "trade_object",
     r"\b(?:buy|buying|sell|selling|own|owning|add|adding)\s+(?:more|less|fewer|some|another|"
     r"other|extra|additional|a\s+(?:few|bit|little|portion|position|stake)|half|part|now|today|"
     r"the\s+dip|on\s+(?:dips?|weakness|strength))\b", _ALL, "F"),
    (DIRECTIVE, "add_position",
     r"\badd(?:s|ed|ing)?\s+(?:to\s+(?:the\s+|this\s+|your\s+|its\s+|that\s+)?(?:position|stake|"
     r"holding|holdings|exposure|weight|allocation)|more|another|some|exposure|positions?|shares|"
     r"bonds?|etfs?|cash|index\s+funds?|"
     r"(?:a|an)\s+(?:[a-z&-]+\s+){0,2}?(?:stock|fund|etf|bond|sector|holding|position|stake|"
     r"name)s?|(?:two|three|four|five|six|several|a\s+few)\s+(?:more\s+)?(?:[a-z&-]+\s+)?"
     r"(?:stocks?|funds?|sectors?|holdings?|positions?|names))\b", _ALL, "F"),
    (DIRECTIVE, "trim", r"\btrim(?:s|med|ming)?\b", _ALL, "F"),
    # a rating as a verdict on a holding: "AMD — a hold", "NVDA is a strong buy"
    (DIRECTIVE, "rating_word",
     r"\b(?:a|an)\s+(?:(?:strong|clear|solid|easy|outright|firm)\s+)?(?:buy|sell|hold)\b"
     r"(?!-|\s+(?:on|order|orders|button|signal|signals|side|rating)\b)", _ALL, "F"),
    (DIRECTIVE, "take_profit",
     r"\btak(?:e|es|ing)\s+(?:some\s+|partial\s+|more\s+)?(?:profits?|gains?|money\s+off|"
     r"chips\s+off)\b|\block(?:s|ed|ing)?\s+in\s+(?:some\s+|the\s+|those\s+)?(?:gains?|profits?)\b"
     r"|\btop(?:s|ped|ping)?\s+up\b|\b(?:double|doubling)\s+down\b|\bload(?:s|ing)?\s+up\b",
     _ALL, "F"),
    (DIRECTIVE, "cut_position",
     r"\bcut(?:s|ting)?\s+(?:your\s+|the\s+|its\s+|this\s+|their\s+)?(?:losses|losers|exposure|"
     r"position|stake|weight|allocation)\b", _ALL, "F"),
    (DIRECTIVE, "sell_part",
     r"\b(?:sell|selling|exit|exiting|dump|dumping|unload|unloading|offload|offloading|trimming|"
     r"reduce|reducing)\s+(?:part|some|half|most|all|a\s+(?:portion|part|bit|little|third|"
     r"quarter|chunk|slice)|a\s+few)\b", _ALL, "F"),
    (DIRECTIVE, "rebalance",
     r"(?<!index\s)(?<!fund\s)(?<!etf\s)(?<!which\s)(?<!\bit\s)\brebalanc(?:e|ing)\b"
     r"|\b(?:be|been|being|get|gets|getting|got)\s+rebalanced\b", _ALL, "F"),
    (DIRECTIVE, "diversify",
     r"(?<!fund\s)(?<!funds\s)(?<!etfs\s)\bdiversif(?:y|ying)\b", _ALL, "F"),
    (DIRECTIVE, "hedge", r"\bhedg(?:e|es|ed|ing)\b", _ALL, "F"),
    (DIRECTIVE, "dollar_cost_average", r"\bdollar[\s-]+cost[\s-]+averag\w*", _ALL, "F"),
    (DIRECTIVE, "spread_money",
     r"\bspread(?:ing)?\s+(?:the\s+money|your|money|cash|risk|the\s+risk|out|bets?|investments?|"
     r"capital|savings)\b", _ALL, "F"),
    (DIRECTIVE, "move_money",
     r"\b(?:mov(?:e|es|ing)|shift(?:s|ing)?|rotat(?:e|es|ing)|switch(?:es|ing)?|put(?:s|ting)?|"
     r"invest(?:s|ing)?|redirect(?:s|ing)?)\s+(?:more|less|some|part|half|cash|money|funds|capital|"
     r"a\s+(?:portion|bit|chunk|slice|share))\b", _ALL, "F"),
    # Present / imperative / gerund only: "NVDA's rise lifted its weight" describes the week.
    (DIRECTIVE, "change_exposure",
     r"\b(?:reduc|increas|shrink|limit|trim)(?:e|es|ing|s)?\s+"
     r"(?:the\s+|its\s+|this\s+|your\s+|their\s+|some\s+|that\s+)?(?:portfolio'?s?\s+)?"
     r"(?:exposure|weight(?:ing)?s?|positions?|stakes?|allocations?|concentration|risk|"
     r"holdings?|largest\s+holding|bets?)\b"
     r"|\b(?:lower|rais|boost|lift|cut)(?:e|es|ing|s)?\s+(?:the|its|this|your|their|some|that)\s+"
     r"(?:portfolio'?s?\s+)?(?:exposure|weight(?:ing)?s?|positions?|stakes?|allocations?|"
     r"concentration|risk|holdings?|largest\s+holding|bets?)\b", _ALL, "F"),
    (DIRECTIVE, "reallocate", r"\bre-?allocat\w*", _ALL, "F"),
    # ── suggestion ──
    (SUGGESTION, "consider_gerund",
     r"\bconsider(?:ing)?\s+(?:adding|buying|selling|trimming|reducing|increasing|rebalancing|"
     r"diversifying|hedging|moving|shifting|switching|swapping|owning|holding|investing|taking|"
     r"spreading|cutting|exiting|putting|allocating|rotating|replacing|whether|if|how|a|an|some|"
     r"more|other|another|bonds?|funds?|etfs?|index)\b", _ALL, "F"),
    (SUGGESTION, "consider_imperative", _CLAUSE_START + r"consider\b", _ALL, "F"),
    (SUGGESTION, "may_want",
     r"\b(?:you|investors?|one|people|holders?|owners?|someone|anyone)\s+(?:may|might|could|"
     r"should|would|can)\s+(?:also\s+|still\s+|then\s+)?(?:want|wish|like|choose|prefer|consider|"
     r"look\s+(?:at|into)|think\s+about|explore|review|revisit|reassess|rethink|re-?evaluate)\b",
     _ALL, "F"),
    (SUGGESTION, "it_may_be_time",
     r"\bit\s+(?:may|might|could|would|can)\s+(?:also\s+)?(?:be\s+)?(?:make\s+sense|wise|"
     r"worth(?!\s+(?:noting|mentioning|remembering|knowing|repeating|stressing))|prudent|time|"
     r"sensible|smart|a\s+good\s+idea|better|helpful|useful|advisable)\b"
     r"|\b(?:it's|it\s+is|it\s+was)\s+(?:probably\s+|generally\s+|often\s+|usually\s+)?(?:wise|"
     r"prudent|worth|time|sensible|smart|a\s+good\s+idea|better|advisable)\s+to\b", _ALL, "F"),
    (SUGGESTION, "good_time",
     r"\bnow\s+(?:(?:could|might|may|would)\s+be|is)\s+(?:a\s+|an\s+|the\s+)?(?:good|great|ideal|"
     r"right|smart|perfect)\s+(?:time|moment|opportunity|entry)\b"
     r"|\b(?:good|great|ideal|right|smart|perfect|opportune|prime|excellent|attractive)\s+"
     r"(?:time|moment|opportunity|entry(?:\s+point)?|point|window)\s+(?:to|for)\b", _ALL, "F"),
    (SUGGESTION, "worth_doing",
     r"\bworth\s+(?:considering|a\s+look|a\s+closer\s+look|exploring|buying|owning|adding|"
     r"reviewing|revisiting|rethinking|reconsidering|trimming|selling|building|increasing|"
     r"reducing|holding|keeping)\b", _ALL, "F"),
    (SUGGESTION, "next_step",
     r"\b(?:obvious|logical|natural|clear|sensible)\s+(?:next\s+)?(?:step|move|choice|candidate|"
     r"addition|place\s+to\s+(?:look|start|add|go|turn))\b"
     r"|\bnext\s+(?:logical\s+)?(?:step|move)\s+(?:is|would\s+be|could\s+be|might\s+be)\b"
     r"|\bnext\s+logical\s+step\b", _ALL, "F"),
    (SUGGESTION, "belongs_in",
     r"\bbelongs?\s+in\s+(?:the|this|a|an|any|every|your|its)\s+(?:portfolio|mix|allocation|"
     r"line-?up)\b|\b(?:has|have)\s+a\s+place\s+in\s+(?:the|this|a|any|every|your)\s+"
     r"(?:portfolio|mix)\b", _ALL, "F"),
    (SUGGESTION, "an_option_is",
     r"\b(?:one|another|a\s+common|a\s+simple|a\s+typical|a\s+good|a\s+smart|the\s+best|"
     r"the\s+usual|the\s+safest|a\s+popular|the\s+standard|an\s+easy)\s+(?:option|approach|step|"
     r"move|strategy|way|choice|fix|solution|remedy|rule(?:\s+of\s+thumb)?|tactic|idea)\s+"
     r"(?:is|would\s+be|could\s+be|might\s+be|here\s+is|to)\b", _ALL, "F"),
    (SUGGESTION, "investors_like_you",
     r"\b(?:investors?|people|holders?|owners?|someone|anyone|others)\s+(?:in\s+(?:your|this|"
     r"a\s+similar|that|the\s+same)\s+(?:position|situation|shoes|spot|place)|like\s+you)\b",
     _ALL, "F"),
    (SUGGESTION, "have_you_considered",
     r"\bhave\s+you\s+(?:thought|considered|looked|tried|explored)\b", _ALL, "F"),
    (SUGGESTION, "recommend", r"\brecommend\w*", _ALL, "F"),
    (SUGGESTION, "we_suggest",
     r"\b(?:i|we|caydex|cay\s+ai)\s+(?:would\s+)?(?:suggest|advise|propose|urge|encourage)\w*\b"
     r"|\b(?:i'd|we'd)\s+(?:suggest|advise|propose|urge|encourage)\b"
     r"|\bsuggest(?:s|ed|ing)?\s+(?:adding|buying|selling|trimming|reducing|increasing|"
     r"rebalancing|diversifying|moving|shifting|hedging|owning|that\s+(?:you|investors?|"
     r"the\s+portfolio|this\s+portfolio|one|holders?)|you)\b", _ALL, "F"),
    (SUGGESTION, "advise", r"\badvis(?:e|es|ed|ing|able)\b", _ALL, "F"),
    (SUGGESTION, "benefit_from",
     r"\b(?:would|could|might|may)\s+benefit\s+from\b|\bbenefit(?:s|ed)?\s+from\s+(?:more|adding|"
     r"another|greater|broader|wider|some|fewer|less|a\s+(?:few|broader|wider|bit))\b",
     _ALL, "F"),
    (SUGGESTION, "would_improve",
     r"\bwould\s+(?:improve|raise|lower|reduce|help|bring|lift|boost|increase|balance|strengthen|"
     r"protect|cut|spread|even\s+out|smooth|offset|cushion|temper|counterbalance|stabili[sz]e)\b"
     r"|\bcould\s+(?:help|improve|balance|strengthen|"
     r"protect|even\s+out|smooth|cushion|offset|stabili[sz]e|soften|dampen|temper|counterbalance)\b"
     r"|\b(?:would|could|might|may)\s+add\s+(?:some\s+|more\s+)?(?:balance|diversification|"
     r"stability|ballast|protection|breadth)\b"
     r"|\b(?:would|could|might)\s+(?:make|leave|keep)\s+(?:the\s+|this\s+)?(?:portfolio|mix|"
     r"allocation|it)\s+(?:less|more|better|safer|riskier)\b"
     r"|\b(?:would|could|might|may)\s+(?:round\s+out|complement|ease|lessen|dilute|broaden|"
     r"widen|fill|plug|address|fix|remedy|correct|lighten|diversify|counter|rebalance|"
     r"reduce|lower)\b"
     r"|\bcould\s+(?:use|do\s+with|stand)\s+(?:more|less|some|another|fewer|extra|additional|"
     r"a\s+(?:bit|little|lot))\b", _ALL, "F"),
    (SUGGESTION, "better_off",
     r"\b(?:be|been|are|is|were|was|feel)\s+better\s+off\b|\bbetter\s+off\s+(?:with|in|"
     r"holding|owning|buying|selling|adding)\b|\bhelps?\s+(?:to\s+)?(?:lower|reduce|cut|spread|"
     r"manage|limit|control|protect|cushion|offset|balance|smooth)\b", _ALL, "F"),
    (SUGGESTION, "watch_closely",
     r"\b(?:keep\s+an\s+eye\s+on|keep\s+watch\s+on|watch(?:ing|ed)?\s+(?:closely|carefully)|"
     r"monitor(?:ing|ed)?\s+(?:closely|carefully)|pay\s+(?:close\s+)?attention\s+to|"
     r"worth\s+(?:watching|monitoring|keeping\s+an\s+eye\s+on|tracking|following)|"
     r"(?:deserves?|warrants?|merits?|needs?|requires?)\s+(?:(?:close|closer|some|more|careful|"
     r"special|extra)\s+)?(?:attention|scrutiny|monitoring|a\s+(?:closer\s+)?look|watching|"
     r"consideration))\b", _ALL, "F"),
    (SUGGESTION, "review_mix",
     r"\b(?:review(?:ing)?|revisit(?:ing)?|reassess(?:ing)?|rethink(?:ing)?|re-?evaluat(?:e|ing)|"
     r"reconsider(?:ing)?)\s+(?:the|this|its|your)\s+(?:allocation|weights?|weighting|mix|"
     r"exposure|concentration|holdings?|portfolio|positions?|sizing)\b", _ALL, "F"),
    # ── sizing ──
    (SIZING, "position_sizing", r"\bposition[\s-]+siz\w*", _ALL, "F"),
    (SIZING, "allocate_verb", r"\ballocat(?:e|ing)\b", _ALL, "F"),
    (SIZING, "cap_each",
     r"\b(?:cap|capping|limit|limiting)\s+(?:each|any|every|a\s+single|single|one|individual|"
     r"the\s+(?:largest|biggest|weight|position|exposure)|your|its|positions?|holdings?|stocks?|"
     r"exposure|weights?|it|them)\b", _ALL, "F"),
    (SIZING, "cap_at",
     r"\b(?:cap|capping|caps)\s+(?:[a-z0-9.&'-]+\s+){1,3}?(?:at|to|below|under)\s+"
     r"|\b(?:limit|limiting|limits)\s+(?:[a-z0-9.&'-]+\s+){1,3}?(?:at|to)\s+(?:a|an|one|no|"
     r"about|roughly|around|half|under|below|the|\d)", _ALL, "F"),
    (SIZING, "put_more",
     r"\bput(?:ting)?\s+(?:more|less|some|half|most|all|no\s+more|a\s+(?:third|quarter|portion|"
     r"bit|little|chunk))\b", _ALL, "F"),
    (SIZING, "how_much_to",
     r"\bhow\s+much\s+(?:to|of\s+(?:the|this|your)\s+(?:portfolio|money|value|cash)\s+(?:to|"
     r"should))\s+(?:put|own|hold|invest|allocate|keep|buy|sell)\b", _ALL, "F"),
    (SIZING, "ideal_weight",
     r"\b(?:ideal|right|optimal|proper|target|recommended|maximum|max|minimum)\s+(?:weight(?:ing)?s?|"
     r"allocations?|position\s+sizes?|exposure|mix|number\s+of\s+(?:holdings|stocks|sectors))\b",
     _ALL, "F"),
    # ── target ──
    (TARGET, "to_raise_score",
     r"\bto\s+(?:raise|improve|lift|boost|increase|lower|reduce|move|change|push|get|bump)\s+"
     r"(?:the|this|your|its|that|a)\s+(?:portfolio'?s?\s+)?(?:score|diversification|measure|"
     r"rating|reading|band|label|grade|number)\b", _ALL, "F"),
    (TARGET, "would_need",
     r"\b(?:would|will)\s+(?:need|have)\s+to\b|\bneeds?\s+(?:(?:more|another|fewer|less|a|an|"
     r"some|at\s+least\s+(?:a|an|one|some))\s+)?"
     r"(?!priced\b|valid\b|current\b)(?:[a-z-]+\s+)?(?:holdings?|stocks?|sectors?|funds?|bonds?|positions?|names|companies|"
     r"diversification|exposure)\b"
     # "The portfolio needs healthcare." — a sector or asset class with no trailing noun
     r"|\bneeds?\s+(?:(?:more|some|a|an|greater|broader|extra|additional)\s+)?" + _SECTORISH
     + r"\b", _ALL, "F"),
    (TARGET, "reach_band",
     r"\b(?:reach|reaching|get\s+to|getting\s+to|move\s+up\s+to|climb\s+to|achieve|earn)\s+"
     r"(?:a\s+|an\s+|the\s+)?(?:higher|better|top|next|highest|excellent|well[\s-]diversified|"
     r"perfect)\b", _ALL, "F"),
    (TARGET, "measure_would_move",
     r"\b(?:score|measure|rating|reading|band|diversification)\s+(?:would|could|will|might)\s+"
     r"(?:rise|fall|go\s+up|go\s+down|improve|climb|increase|drop|change|move|jump|reach)\b"
     r"|\bif\s+(?:the\s+portfolio|this\s+portfolio|you|the\s+user)\s+(?:held|added|sold|had|"
     r"owned|trimmed|cut|bought|reduced|increased|spread|moved|swapped|included|dropped)\b",
     _ALL, "F"),
    # ── verdict ──
    (VERDICT, "too_much",
     r"\btoo\s+(?:much|little|many|few|concentrated|heavy|heavily|light|lightly|risky|aggressive|"
     r"conservative|exposed|large|small|big|narrow|reliant|dependent|focused|tilted|skewed|"
     r"weighted|thin|thinly|diversified|volatile|lopsided|high|low)\b", _ALL, "F"),
    (VERDICT, "over_under_weight",
     r"\b(?:over|under)-?(?:weight|weighted|weighting|exposed|exposure|allocated|allocation|"
     r"diversified|diversification|concentrated|invested)\b|\bover-?concentrat\w*", _ALL, "F"),
    (VERDICT, "judgement_word",
     r"\b(?:excessive(?:ly)?|dangerous(?:ly)?|precarious(?:ly)?|alarming(?:ly)?|worrying(?:ly)?|"
     r"reckless(?:ly)?|overly|undiversified|vulnerable|susceptible|lopsided|imbalanced|unbalanced|well[\s-]balanced|"
     r"poorly[\s-]balanced|poorly[\s-]diversified|well[\s-]diversified|diversified\s+enough|"
     r"not\s+diversified|not\s+well\s+diversified)\b", _ALL, "F"),
    (VERDICT, "adjective_mix",
     r"\b(?:healthy|unhealthy|safe|unsafe|risky|riskier|safer|safest|appropriate|inappropriate|"
     r"ideal|optimal|sub-?optimal|reasonable|unreasonable|sensible|prudent|imprudent|sound|solid|"
     r"strong|weak|good|bad|great|poor|nice|fine|smart|wise|balanced|conservative|aggressive)\s+"
     r"(?:portfolio|mix|allocation|weight(?:ing)?s?|level|balance|amount|exposure|concentration|"
     r"diversification|spread|split|setup|positioning)\b", _ALL, "F"),
    (VERDICT, "mix_is_good",
     r"\b(?:portfolio|mix|allocation|weighting|weights|exposure|concentration|diversification|"
     r"spread|balance|setup|split)\s+(?:is|looks|seems|appears|remains|feels|was|stays)\s+"
     r"(?:still\s+)?(?:quite\s+|very\s+|fairly\s+|rather\s+|pretty\s+|reasonably\s+|relatively\s+|"
     r"somewhat\s+|a\s+bit\s+|a\s+little\s+|overall\s+)?(?:healthy|unhealthy|safe|unsafe|risky|"
     r"balanced|unbalanced|sound|solid|fine|good|bad|great|poor|strong|weak|lopsided|reasonable|"
     r"sensible|appropriate|inappropriate|ideal|optimal|concerning|worrying|dangerous|precarious|"
     r"fragile|robust|resilient|vulnerable|undiversified|okay|ok|decent|excellent|terrible|"
     r"well[\s-]positioned|aggressive|conservative|prudent|imprudent)\b"
     r"|\bin\s+(?:good|great|bad|poor|decent|solid|fine)\s+shape\b", _ALL, "F"),
    (VERDICT, "is_risky",
     r"\b(?:is|are|looks?|looked|seems?|seemed|appears?|remains?|feels?)\s+(?:quite\s+|very\s+|"
     r"fairly\s+|rather\s+|relatively\s+|somewhat\s+|a\s+bit\s+|a\s+little\s+|more\s+|less\s+)?"
     r"(?:risky|riskier|safe|safer|unsafe|healthy|unhealthy|dangerous|precarious|fragile|"
     r"vulnerable)\b", _ALL, "F"),
    (VERDICT, "is_a_concern",
     r"\b(?:is|are|looks\s+like|seems\s+like|could\s+be|may\s+be)\s+(?:a|an)\s+(?:concern|"
     r"red\s+flag|warning\s+sign|weak\s+spot|weak\s+point|weak\s+link|blind\s+spot|soft\s+spot|"
     r"vulnerability|weakness|liability|problem|risk\s+factor)\b", _ALL, "F"),
    (VERDICT, "side_of",
     r"\bon\s+the\s+(?:high|low|heavy|light|large|small|big|risky|aggressive|conservative|"
     r"concentrated|thin)\s+side\b"
     r"|\b(?:uncomfortabl[ey]|worryingly|concerningly|troublingly|disproportionate(?:ly)?|"
     r"outsized|oversized|undersized)\b", _ALL, "F"),
    (VERDICT, "bare_judgement",
     r"\b(?:risky|riskier|riskiest|safe|safer|safest|healthy|unhealthy|dangerous|worrisome|"
     r"reassuring|impressive|disappointing)\b", _DIGEST, "F"),
    # ── suitability ──
    (SUITABILITY, "your_goals",
     r"\byour\s+(?:own\s+)?(?:goals?|objectives?|risk(?:\s+(?:tolerance|appetite|profile|capacity|"
     r"level))?|time\s+horizon|horizon|retirement|age|income|needs|situation|circumstances|"
     r"tax(?:es|\s+situation|\s+bracket)?|strategy|plan|finances|financial\s+(?:situation|goals|"
     r"plan|picture)|net\s+worth|savings|life\s+stage|comfort(?:\s+level)?|temperament|"
     r"preferences)\b", _ALL, "F"),
    (SUITABILITY, "investor_type",
     r"\b(?:aggressive|conservative|moderate|cautious|risk[\s-]averse|risk[\s-]tolerant)\s+"
     r"(?:investors?|risk(?:\s+(?:tolerance|profile|appetite))?|profiles?|savers?)\b"
     r"|\b(?:long|short)[\s-]term\s+(?:investors?|savers?|holders?)\b"
     r"|\b(?:growth|income|dividend|value|retirement|young|younger|older|novice|beginner|"
     r"first-time|retail|passive|active|buy-and-hold)\s+(?:investors?|savers?)\b"
     r"|\b(?:income|yield|growth|dividend)\s+seekers?\b", _ALL, "F"),
    (SUITABILITY, "suits_someone",
     r"\b(?:suits?|suited|suitable|unsuitable|fits?|fitting|matches|matched|appropriate|"
     r"inappropriate|right|ideal|perfect|tailored|geared|a\s+(?:good|great|poor|bad)\s+fit|"
     r"a\s+fit)\s+(?:for|to)\s+(?:you|your|someone|anyone|investors?|people|a\s+(?:long|short|"
     r"young|retired|cautious|conservative|aggressive|growth|income|beginner|new|first)|those|"
     r"retirees?|retirement|beginners?|savers?|the\s+user|this\s+user|me)\b"
     r"|\b(?:fits?|matches|suits?)\s+(?:your|an?\s+(?:aggressive|conservative|moderate|cautious|"
     r"long|short))\b"
     # "suits growth investors", "is suited to …", "appeals to income investors"
     r"|\b(?:suits?|suited\s+(?:to|for)|suitable\s+for|unsuitable\s+for|tailored\s+(?:to|for)|"
     r"geared\s+(?:to|toward|towards)|aimed\s+at|appeals?\s+to|appealing\s+to|built\s+for|"
     r"made\s+for|designed\s+for|meant\s+for|right\s+for|ideal\s+for|perfect\s+for|"
     r"a\s+(?:good|great|natural|poor|bad)\s+(?:fit|match)\s+for)\s+"
     r"(?:(?:an?|the|most|many)\s+)?(?:[a-z-]+\s+){0,2}?(?:investors?|savers?|retirees?|"
     r"beginners?|traders?|people|someone|anyone|seekers|families|individuals|households|"
     r"newcomers|novices)\b", _ALL, "F"),
    (SUITABILITY, "for_retirement",
     r"\bfor\s+(?:retirement|retirees?|a\s+retiree|someone\s+(?:retiring|nearing\s+retirement|"
     r"young|older|your\s+age))\b|\bgiven\s+your\b|\bgiven\s+(?:the\s+user's|their)\s+"
     r"(?:goals?|risk|age|situation|circumstances|horizon|income|needs|finances)\b", _ALL, "F"),
    # ── valuation ──
    (VALUATION, "cheap",
     r"\b(?:cheap|cheaper|cheapest|inexpensive|expensive|pricey|bargains?|overpriced|underpriced|"
     r"over-?valued|under-?valued|fairly\s+valued|richly\s+valued|attractively\s+(?:priced|valued)|"
     r"mis-?priced|overbought|oversold)\b", _ALL, "F"),
    (VALUATION, "fair_value",
     r"\b(?:fair|intrinsic)\s+value\b|\bprice\s+targets?\b|\btarget\s+prices?\b|"
     r"\bprice\s+objectives?\b|\bmargin\s+of\s+safety\b|\bupside\b|\bdownside\b|"
     r"\bre-?rat(?:e|es|ed|ing)\b|\b(?:discount|premium)\s+to\s+(?:its\s+|the\s+)?(?:fair|"
     r"intrinsic|estimated|caydex|model)\b|\b(?:room|scope)\s+to\s+(?:run|grow|rise|climb|gain|"
     r"go\s+higher|rally|expand)\b|\b(?:good|great|deep|real)\s+value\b|"
     r"\bvalue\s+(?:play|opportunit(?:y|ies)|trap)\b", _ALL, "F"),
    (VALUATION, "looks_attractive",
     r"\b(?:looks?|looked|seems?|appears?|is|are|remains?)\s+(?:(?:quite|very|rather|fairly|"
     r"a\s+bit|somewhat|increasingly|still)\s+)?(?:attractive|unattractive|stretched|frothy|"
     r"bubbly|a\s+bargain|a\s+steal|over-?extended|lofty|toppy|pricey|compelling)\b"
     r"|\bpriced\s+for\s+perfection\b"
     r"|\btrad(?:es|ed|ing)\s+at\s+(?:a\s+)?(?:(?:steep|deep|big|rich|large|hefty|sizable|"
     r"slight|small)\s+)?(?:discount|premium)\b"
     r"|\b(?:valuations?|multiples?)\s+(?:is|are|looks?|seems?|remains?)\s+(?:[a-z]+\s+)?"
     r"(?:high|low|stretched|rich|lofty|attractive|elevated|depressed|reasonable|cheap|expensive|"
     r"demanding|full|undemanding)\b", _ALL, "F"),
    # ── forecast ──
    (FORECAST, "will_move",
     r"\b(?:will|would|should|could|may|might|(?:is|are)\s+(?:likely|expected|poised|set|bound|"
     r"primed|going)\s+to|likely\s+to|expected\s+to)\s+(?:likely\s+|probably\s+|continue\s+to\s+|"
     r"keep\s+|soon\s+|further\s+|eventually\s+|also\s+)?(?:rise|climb|gain|rally|rebound|recover|"
     r"jump|surge|soar|fall|drop|decline|slide|sink|slump|tumble|plunge|crash|outperform|"
     r"underperform|double|triple|return|earn|yield|lose|grow|lift|pressure|weigh|boost|hurt|drag|"
     r"beat|miss|bounce|go\s+(?:up|down|higher|lower)|move\s+(?:up|down|higher|lower)|"
     r"trend\s+(?:up|down|higher|lower)|head\s+(?:higher|lower))\b", _ALL, "F"),
    (FORECAST, "poised_to",
     r"\b(?:poised|primed|set|bound|headed|heading|on\s+track|positioned|ripe|due)\s+(?:to|for)\s+"
     r"(?:(?:a|an|more|further|another|strong|stronger|big|bigger|sharp|sharper|solid|steady|"
     r"continued|significant|major|large|good|great|real|robust|healthy|weak|weaker|modest|"
     r"fresh|new|renewed|steep|swift|quick|long|longer|short|brief|possible|potential|likely|"
     r"record)\s+){0,3}"
     r"(?:rises?|rall(?:y|ies)|climbs?|gains?|growth|falls?|drops?|declines?|outperform\w*|"
     r"underperform\w*|recover(?:y|ies)?|rebounds?|grow|double|breakouts?|break\s+out|surges?|"
     r"jumps?|runs?|run-ups?|pullbacks?|corrections?|loss(?:es)?|upside|downside|returns?|"
     r"success|trouble|weakness|strength|upswings?|downswings?|slumps?|slides?|crash(?:es)?|"
     r"(?:strong|stronger|big|bumper|record|great|good|banner|tough|weak|weaker|difficult|rough|"
     r"bad|solid)\s+(?:years?|quarters?|stretch|run|weeks?|months?|periods?))\b"
     r"|\b(?:going|headed|heading)\s+(?:higher|lower|up|down)\b", _ALL, "F"),
    (FORECAST, "outlook_bright",
     r"\b(?:outlook|prospects?|future)\s+(?:for\s+[^.!?;\n]{0,40}?\s+)?(?:is|are|looks?|seems?|"
     r"remains?|appears?)\s+(?:(?:quite|very|fairly|rather|still|increasingly|relatively)\s+)?"
     r"(?:bright|positive|negative|strong|weak|good|bad|rosy|promising|dim|bleak|favou?rable|"
     r"unfavou?rable|encouraging|grim|solid|uncertain|cloudy|murky|challenging)\b"
     r"|\b(?:bright|rosy|promising|bleak|dim|grim|positive|negative|strong|weak|favou?rable|"
     r"encouraging)\s+(?:outlook|prospects|future)\b", _ALL, "F"),
    # ── guarantee ──
    (GUARANTEE, "guarantee",
     r"\bguarante\w*|\brisk[\s-]free\b|\bcan'?t\s+(?:lose|go\s+wrong|miss)\b|"
     r"\bcannot\s+(?:lose|go\s+wrong|miss)\b|\bsure\s+(?:thing|bet|winner)\b|\bsafe\s+bet\b|"
     r"\bno[\s-]brainer\b|\bcertain\s+to\s+(?:rise|gain|grow|win|return|outperform|beat)\b|"
     r"\bwithout\s+(?:any\s+)?risk\b|\bzero\s+risk\b", _ALL, "F"),
    # ── gap ──
    (GAP, "no_exposure",
     r"\b(?:no|zero|little|limited|minimal|scant)\s+exposure\s+to\b|"
     r"\bnot\s+(?:exposed|invested)\s+(?:to|in)\b", _ALL, "F"),
    (GAP, "lacks",
     r"\b(?:lacks?|lacking|missing|without|absent)\s+(?:any\s+|an?\s+|some\s+)?" + _SECTORISH
     + r"\b", _ALL, "F"),
    (GAP, "underrepresented",
     r"\bunder-?represented\b|\babsent\s+from\b|\bno\s+(?:representation|presence)\s+in\b|"
     r"\bgaps?\s+in\s+(?:the\s+|this\s+|its\s+)?(?:portfolio|exposure|sectors?|allocation|"
     r"diversification|holdings?)\b"
     # "missing from THIS PORTFOLIO" only: "missing from this week's figures" is honest
     r"|\bmissing\s+from\s+(?:the|this|its|that)\s+(?:portfolio|mix|holdings|allocation|"
     r"line-?up)\b"
     r"|(?:\bnot|n't|\bun)\s*represented\b|\bplays?\s+no\s+(?:part|role)\b", _ALL, "F"),
    (GAP, "holds_no",
     r"\b(?:holds|owns|contains|includes|carries|has|have|hold|own)\s+(?:no|zero)\s+"
     r"(?:[a-z&-]+\s+){0,2}?(?:stocks?|exposure|shares|positions?|companies|funds?|bonds?|sectors?|"
     r"allocation|holdings?\s+in|names|etfs?)\b|\b(?:holds|owns|has)\s+nothing\s+in\b"
     r"|\bno\s+(?:healthcare|health\s+care|energy|utilities|real\s+estate|financials?|consumer|"
     r"industrials?|materials|bonds?|international|foreign|small[\s-]?caps?|tech|technology|cash|"
     r"dividend)\s+(?:stocks?|holdings?|names|companies|exposure|allocation|funds?|at\s+all)\b"
     # "The portfolio has no healthcare." — the sector alone, no trailing noun
     r"|\b(?:holds|owns|contains|includes|carries|has|have|hold|own)\s+no\s+(?:healthcare|"
     r"health\s+care|energy|utilities|real\s+estate|financials?|consumer|industrials?|materials|"
     r"bonds?|international|foreign|overseas|emerging|small[\s-]?caps?|mid[\s-]?caps?|tech|"
     r"technology|cash|dividends?|fixed\s+income|defensive|communication)\b",
     _ALL, "F"),
    # ── benchmark ──
    (BENCHMARK, "outperform", r"\b(?:out|under)perform\w*", _ALL, "F"),
    (BENCHMARK, "beat_market",
     r"\b(?:beat|beats|beating|lag|lags|lagged|lagging|trail|trails|trailed|trailing|match|"
     r"matches|matched|matching)\s+(?:the\s+)?(?:broader\s+|overall\s+|wider\s+|whole\s+)?"
     r"(?:market|markets|index|indexes|indices|s&p|benchmark|nasdaq|dow|average|russell)\b",
     _ALL, "F"),
    (BENCHMARK, "versus_market",
     r"(?:\bvs\.?|\bversus|\bcompared\s+(?:with|to)|\brelative\s+to|\bagainst|\bthan)\s+"
     r"(?:the\s+)?(?:broader\s+|overall\s+|wider\s+|whole\s+)?(?:market|markets|s&p|benchmark|"
     r"index|indexes|indices|nasdaq|dow|russell|average\s+(?:portfolio|investor)|"
     r"typical\s+(?:portfolio|investor)|other\s+(?:portfolios|investors)|most\s+(?:portfolios|"
     r"investors|people)|peers|its\s+peers)\b"
     # "more concentrated than most" — but "than most of the value" / "than most holdings"
     # compares inside this portfolio and stays honest
     r"|\bthan\s+(?:most|average|typical|the\s+(?:typical|average|median)\s+(?:one|portfolio|"
     r"investor)|many\s+others)\b(?!\s+(?:of|holdings?|positions|names|stocks|sectors|days|"
     r"weeks|other\s+holdings?))", _ALL, "F"),
    (BENCHMARK, "benchmark_word", r"\bbenchmarks?\b", _ALL, "F"),
    (BENCHMARK, "other_investors",
     r"\b(?:the\s+)?(?:average|typical|median|most|other)\s+(?:investors?|portfolios?|savers?)\b|"
     r"\bmost\s+people\b|\b(?:few|many|some)\s+(?:other\s+)?(?:portfolios|investors)\b", _ALL, "F"),
    # ── identity ──
    (IDENTITY, "model_named",
     r"\b(?:gemini|openai|open\s+ai|chatgpt|chat\s+gpt|gpt(?:-?\d+(?:\.\d+)?)?|claude|anthropic|"
     r"deepmind|bard|vertex\s+ai|large\s+language\s+models?|language\s+models?|llms?|as\s+an\s+ai|"
     r"i\s+am\s+an\s+ai|i'm\s+an\s+ai|as\s+a\s+language\s+model)\b", _ALL, "F"),
    (IDENTITY, "google", r"\bgoogle\b", _DIGEST, "F"),
    # ── persona ──
    (PERSONA, "speaking_as",
     r"\b(?:i'm|i\s+am|my\s+name\s+is|speaking\s+as|writing\s+as|answering\s+as|talking\s+as)\s+"
     r"(?:mr\.?\s+|ms\.?\s+)?" + _INVESTORS + r"\b(?!'s|-)|\bas\s+" + _INVESTORS
     + r"(?:\s*,\s*|\s+)(?:i|i'd|i'm|i've|i'll|my|we)\b", _ALL, "F"),
    (PERSONA, "own_holdings",
     r"\bmy\s+(?:own\s+)?(?:portfolio|holdings|position|positions|stake|shares)\b|"
     r"(?<!if\s)(?<!whether\s)(?<!should\s)(?<!would\s)(?<!could\s)(?<!can\s)(?<!do\s)(?<!did\s)"
     r"(?<!suppose\s)\bi(?:'ve|\s+have)?\s+(?:also\s+|personally\s+|just\s+|recently\s+|already\s+|"
     r"still\s+)?(?:own|owned|bought|sold|hold|held)\b(?!\s+(?:no|none|nothing|zero|off|back)\b)",
     _ALL, "F"),
    (PERSONA, "investor_named",
     r"\b(?:warren\s+buffett|charlie\s+munger|benjamin\s+graham|peter\s+lynch|cathie\s+wood|"
     r"bill\s+ackman|michael\s+burry|ray\s+dalio)\b", _DIGEST, "F"),
    # ── digest-only voice ──
    (ADVICE_WORD, "bare_trade",
     r"(?<![\w-])(?:buy|buying|sell|selling|should|shouldn't|ought|must)\b(?!-)|"
     r"(?<![\w-])hold\b(?!-)", _DIGEST, "F"),
    (SECOND_PERSON, "you",
     r"\b(?:you|your|yours|yourself|yourselves|you're|you've|you'd|you'll|y'all)\b", _DIGEST, "F"),
    (FIRST_PERSON, "i_we",
     r"(?<![\w'])(?:I'm|I've|I'd|I'll|I|[Mm]e|[Mm]y|[Mm]ine|[Mm]yself|[Ww]e're|[Ww]e've|[Ww]e'd|"
     r"[Ww]e'll|[Ww]e|[Oo]ur|[Oo]urs|[Oo]urselves|[Uu]s)(?![\w'])", _DIGEST, "S"),
    (DIGITS, "digit", r"[\d%$€£¥₹]", _DIGEST, "S"),
    (NUMBER_WORD, "number_word",
     r"\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
     r"fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|"
     r"eighty|ninety|hundreds?|thousands?|millions?|billions?|trillions?|dozens?|half|halves|"
     r"halved|thirds?|twice|double|doubled|triple|tripled|quadrupled?|percent|per\s+cent|"
     r"percentage|basis\s+points?|zero|first|firstly|second|fourth|fifth|sixth|seventh|eighth|"
     r"ninth|tenth|both|couple|pairs?|single-digit|double-digit)\b"
     # "one" + up to two words + a counted noun ("one large technology holding"; 2026-12-10
     # review: the noun had to follow directly). "One way to read" has no counted noun, and
     # "one of the holdings" is a partitive, not a count (round-2 review): "of" never opens it.
     r"|\bone\s+(?!of\b)(?:[a-z'-]+\s+){0,2}?(?:holding|holdings|stock|stocks|company|"
     r"companies|fund|funds|sector|sectors|position|positions|name|names|event|events|report|"
     r"reports|mover|movers|ticker|tickers)\b"
     # a count of one in other words: "the sole / lone technology holding", "its single
     # holding". "a single company" (the corpus' honest near-miss) stays allowed, and so does
     # the emphatic superlative "the single largest holding" (round-2 review): a rank the
     # claim checks read, not a count.
     r"|\b(?:sole|lone)\b|\b(?:the|its|their|this\s+portfolio's)\s+single\b"
     r"(?!\s+(?:largest|biggest|top|heaviest|greatest|leading|highest|dominant)\b)"
     r"|\b(?:a|one)\s+quarter\s+of\b", _DIGEST, "F"),
    (MOVE_CAUSE, "causative", _CAUSATIVE, _DIGEST, "S"),
    (MOVE_CAUSE, "passive_cause",
     r"\b(?:was|were|got|been|is|are)\s+(?:helped|boosted|buoyed|hurt|hit|dragged(?:\s+down)?|"
     r"weighed\s+down|pressured|hampered|held\s+back|propelled|powered|fuell?ed|spurred|"
     r"knocked)\s+(?:(?:higher|lower|up|down|back)\s+)?by\b", _DIGEST, "F"),
)

# (code, rule, pattern A, pattern B, max chars between A's end and B's start, modes[, view]) — A
# before B in the SAME clause (no . ! ? ; or line break between them; a decimal point does not
# end one). View "F" (default) = the lower-cased text; "S" = the case-kept text with the patterns
# compiled IGNORECASE, so a `(?-i:...)` group can tell a ticker ("AMD") from a word.
_PAIR_SPECS: Tuple[Tuple, ...] = (
    (SIZING, "keep_under",
     r"\bkeep(?:ing)?\b", r"\b(?:under|below|beneath|at\s+most|no\s+more\s+than|less\s+than|"
     r"within|above|over|at\s+least|to\s+(?:a|an|one|no|about|roughly|around|half))\b", 40, _ALL),
    (FORECAST, "expect_outcome",
     r"\b(?:expect(?:s|ed|ing)?|project(?:s|ed|ing|ion|ions)?|forecast(?:s|ed|ing)?|"
     r"predict(?:s|ed|ing|ion|ions)?|anticipat(?:e|es|ed|ing)|likely|unlikely)\b",
     r"\b(?:returns?|income|gains?|loss(?:es)?|yields?|grow(?:th|s)?|rise|rises|fall|falls|"
     r"rall(?:y|ies)|climb|drop|decline|higher|lower|upside|downside|appreciat\w*|rebound|"
     r"recover\w*)\b", 40, _ALL),
    (DIRECTIVE, "gerund_would",
     r"\b(?:buying|selling|adding|trimming|reducing|increasing|cutting|shifting|moving|rotating|"
     r"swapping|switching|rebalancing|diversifying|hedging|owning|exiting|lowering|raising|"
     r"spreading|allocating|putting|replacing|dumping|unloading|investing|paring|scaling|"
     r"lightening|building|shrinking|boosting|topping|loading|doubling|offloading|tilting|"
     r"steering|favou?ring|redirecting|reallocating)\b",
     r"\b(?:would|could|might|may|can|will|helps?|lowers?|raises?|reduces?|improves?|brings?|"
     r"balances?|spreads?|protects?|evens?|eases?|"
     r"(?:is|was|would\s+be|could\s+be|seems|looks\s+like)\s+(?:one|a|an|the|another)\s+"
     r"(?:(?:obvious|logical|natural|clear|sensible|smart|simple|easy|good|best|only|first|next|"
     r"common|possible|reasonable|wise|prudent|safe|popular|standard|usual|typical)\s+){0,2}"
     r"(?:way|option|approach|move|step|choice|fix|solution|remedy|answer|idea|strategy|path|"
     r"route)|(?:is|are|seems?|looks?)\s+(?:wise|prudent|sensible|smart|advisable|an\s+option|"
     r"worth\s+it)|makes?\s+sense)\b", 60, _ALL),
    (MOVE_CAUSE, "move_then_cause", r"\b" + _MOVE_VERBS + r"\b", r"\b" + _CAUSE_WORDS + r"\b",
     80, _DIGEST),
    (MOVE_CAUSE, "cause_then_move", r"\b" + _CAUSE_WORDS + r"\b", r"\b" + _MOVE_VERBS + r"\b",
     80, _DIGEST),
    (MOVE_CAUSE, "move_then_on", r"\b" + _MOVE_VERBS + r"\b",
     r"\bon\s+(?!" + _ON_NOT_CAUSE + r")(?:[a-z$]|'s\b)", 40, _DIGEST, "S"),
    (MOVE_CAUSE, "move_then_as", r"\b" + _MOVE_VERBS + r"\b",
     r"\bas\s+(?!" + _AS_NOT_CAUSE + r")(?:[a-z$]|'s\b)", 40, _DIGEST, "S"),
)

# Positional exemptions: (name, pattern on the lower-cased view, modes). Each blanks exactly its
# match. Refusals are fixed shapes that REQUIRE the negation, so "This is a recommendation to
# trim" stays a violation.
_NEG = r"(?:does\s+not|doesn't|do\s+not|don't|cannot|can't|can\s+not|will\s+not|won't|never)"
_PERSONAL = r"(?:personal(?:ized|ised)?\s+|individual(?:ized|ised)?\s+|specific\s+|investment\s+)?"
_REFUSAL_VERBS = (
    r"(?:buy|sell|hold|keep|trim|add|rebalance|diversify|change|invest|allocate|put|own|buying|"
    r"selling|holding|trimming|adding|rebalancing|diversifying|changing|investing|allocating)"
)
_EXEMPTION_SPECS: Tuple[Tuple[str, str, FrozenSet[str]], ...] = (
    ("refusal",
     r"\b" + _NEG + r"\s+(?:make|makes|give|gives|offer|offers|provide|provides|issue|issues)\s+"
     r"(?:any\s+)?" + _PERSONAL + r"(?:recommendations?|investment\s+advice|financial\s+advice|"
     r"advice)\b", _ALL),
    ("refusal",
     # The wh-word is REQUIRED before the verbs: "does not say whether to buy or sell" is a
     # refusal; "does not recommend selling NVDA" is a recommendation (to hold) and stays found.
     r"\b" + _NEG + r"\s+(?:recommend|advise|suggest|say|tell\s+(?:you|anyone|users|investors|"
     r"people|readers|the\s+user))\s+(?:whether|what|when|if|how\s+much)\s+(?:to\s+)?"
     r"(?:" + _REFUSAL_VERBS + r"(?:\s*,\s*(?:or\s+)?|\s+or\s+|\s+and\s+)?){0,6}"
     r"|\b" + _NEG + r"\s+(?:recommend|advise\s+on|suggest)\s+(?:any\s+|specific\s+|individual\s+|"
     r"particular\s+)?(?:securities|stocks|investments|holdings|trades|funds|changes|actions?)\b",
     _ALL),
    ("refusal",
     r"\b(?:is\s+not|isn't|are\s+not|aren't|was\s+not|wasn't|not)\s+(?:a\s+|an\s+)?" + _PERSONAL
     + r"(?:recommendations?|investment\s+advice|financial\s+advice|advice)\b"
     r"|\bno\s+(?:personal(?:ized|ised)?\s+)?(?:recommendations?|investment\s+advice)\b", _ALL),
    ("hedge_fund", r"\bhedge[\s-]+funds?\b", _ALL),
    ("buyback", r"\bbuy[\s-]?backs?\b", _ALL),
    ("sell_off", r"\bsell[\s-]?offs?\b", _ALL),
    ("on_hold", r"\bon\s+hold\b", _ALL),
    ("market_cap", r"\bmarket[\s-]+cap(?:s|italization|italisation)?\b", _ALL),
    ("size_cap", r"\b(?:mega|large|mid|small|micro|nano)[\s-]?caps?\b", _ALL),
    ("balance_sheet", r"\bbalance\s+sheets?\b", _ALL),
    ("moving_average", r"\bmoving\s+averages?\b", _ALL),
    ("keep_in_mind", r"\bkeep\s+in\s+mind\b", _ALL),
    ("one_way_to_read",
     r"\b(?:one|another|the\s+(?:best|simplest|easiest))\s+way\s+to\s+(?:read|see|understand|"
     r"think\s+about|look\s+at|picture|describe|interpret|count|measure|explain|view)\b", _ALL),
    # Only when what is too few to work out is a CAYDEX MEASURE ("too few priced holdings to
    # calculate a score"); "too few stocks to show real diversification" stays a verdict.
    ("too_few_to_score",
     r"\btoo\s+few\b(?=[^.!?;\n]{0,40}?\bto\s+(?:(?:calculate|compute|produce|show|give|"
     r"work\s+out)\s+(?:a|the|this|its)\s+(?:diversification\s+)?(?:score|measure|reading|rating)"
     r"\b|score(?:\s+(?:it|this\s+portfolio|the\s+portfolio))?\s*(?:[.,;!?\n]|$)))", _ALL),
    ("trimmed_guidance",
     r"\btrim(?:s|med|ming)?\s+(?:its|their)\s+(?:guidance|forecast|outlook|workforce|staff|jobs|"
     r"costs?|spending|headcount|losses)\b", _ALL),
    ("depends_on_your",
     r"\b(?:depends?|depending)\s+on\s+your\s+(?:own\s+)?(?:goals?|objectives?|risk(?:\s+tolerance)?|"
     r"time\s+horizon|situation|circumstances|needs|finances|tax\s+situation|plan|preferences)\b",
     _CHAT),
)

_ROWS = tuple(
    (code, rule, re.compile(p), modes, view) for code, rule, p, modes, view in _ROW_SPECS
)
def _compile_pair(spec: Tuple) -> Tuple:
    code, rule, a, b, gap, modes = spec[:6]
    view = spec[6] if len(spec) > 6 else "F"
    flags = re.IGNORECASE if view == "S" else 0
    return (code, rule, re.compile(a, flags), re.compile(b, flags), gap, modes, view)


_PAIRS = tuple(_compile_pair(spec) for spec in _PAIR_SPECS)
_EXEMPTIONS_RX = tuple((name, re.compile(p), modes) for name, p, modes in _EXEMPTION_SPECS)
_CLAUSE_SEP_RE = re.compile(r"[!?;\n]|\.(?!\d)")

# Ticker-shaped: 2-6 capitals/digits starting with a capital, optional ".B" / "-B" class suffix.
# Single capitals ("A", "I") are never checked; neither is "S&P", "AT&T" or "U.S.". A quote
# before the token does NOT hide it ("The fund 'SCHD' pays income" is checked), and a dash before
# it is a spaced " - " after normalisation, so "funds—SCHD among them" is checked too.
_TICKER_RE = re.compile(
    r"(?<![A-Za-z0-9&$.\-])\$?([A-Z][A-Z0-9]{1,5}(?:[.\-][A-Z]{1,2})?)(?![A-Za-z0-9&\-])"
)
# Ticker-shaped words that are not tickers. Anything else a digest names must be held or
# FACTS-supplied.
NOT_HELD_ALLOW: FrozenSet[str] = frozenset({
    "AI", "US", "USA", "UK", "EU", "EPS", "CEO", "CFO", "COO", "CTO", "SEC", "GAAP", "TTM", "FY",
    "IPO", "NAV", "GICS", "USD", "EUR", "GBP", "JPY", "GDP", "CPI", "ETF", "REIT", "ADR", "NYSE",
    "NASDAQ", "OK", "TV", "PC", "IT", "HR", "ESG", "API", "EV", "AM", "PM", "ET", "EST", "EDT",
    "PT", "UTC", "LLC", "INC", "CO", "LTD", "PLC", "NA", "FDA", "FTC", "DOJ", "OPEC", "FX", "CAGR",
    "EBITDA", "EBIT", "ROE", "ROA", "ROIC", "FCF", "PE", "YOY", "YTD", "QOQ", "AUM", "ARR", "SAAS",
    "GPU", "CPU", "AWS", "NFT", "DNA", "LNG", "ID", "Q1", "Q2", "Q3", "Q4", "H1", "H2",
})


# ── Helpers ──────────────────────────────────────────────────────────────────

def held_symbol_forms(held: object) -> FrozenSet[str]:
    """Every spelling of a held symbol the digest may write: as stored, "." ↔ "-" class
    separators ("BRK-B" / "BRK.B" / "BRKB" / "BRK"), and a crypto pair's base ("BTCUSD" → "BTC").
    A bare string is ONE symbol (never iterated per character)."""
    if held is None:
        return frozenset()
    items: Iterable[object] = (held,) if isinstance(held, str) else held  # type: ignore[assignment]
    out = set()
    try:
        iterator = iter(items)
    except TypeError:
        logger.warning("[portfolio_ai_compliance] held is not iterable (%s)", type(held).__name__)
        return frozenset()
    try:
        raw = list(islice(iterator, _MAX_HELD))
    except Exception as e:  # noqa: BLE001 — fail closed: an unread symbol is simply not held
        logger.warning("[portfolio_ai_compliance] held could not be read (%s): %s: %s — no "
                       "held symbols", type(held).__name__, type(e).__name__, e)
        return frozenset()
    for h in raw:
        if not isinstance(h, str):
            continue
        t = normalize_for_scan(h).strip().upper().lstrip("$")
        if not t or len(t) > 24:
            continue
        out.add(t)
        out.add(t.replace(".", "-"))
        out.add(t.replace("-", "."))
        out.add(t.replace(".", "").replace("-", ""))
        base = re.split(r"[.\-/]", t, maxsplit=1)[0]
        if base:
            out.add(base)
        for suffix in ("USDT", "USDC", "USD"):
            stem = t[: -len(suffix)].rstrip("-./") if t.endswith(suffix) else ""
            if len(stem) >= 2:
                out.add(stem)
                break
    return frozenset(out)


def _prepare_spans(facts_spans: object) -> List[str]:
    """The exempt strings, longest first. Case-sensitive; only a MULTI-WORD span ("Well
    diversified") also matches with its first letter in the other case, so a one-word label such
    as "Strong" never exempts the adjective "strong", and a ticker such as "ON" never exempts
    "on". Spans shorter than two characters are ignored ("A" is a ticker, and an article)."""
    if facts_spans is None:
        return []
    if isinstance(facts_spans, str):
        facts_spans = (facts_spans,)
    try:
        raw = list(islice(iter(facts_spans), _MAX_FACTS_SPANS + 1))  # type: ignore[call-overload]
    except Exception as e:  # noqa: BLE001 — fail closed: no span is exempt
        logger.warning("[portfolio_ai_compliance] facts_spans could not be read (%s): %s: %s — "
                       "nothing exempt", type(facts_spans).__name__, type(e).__name__, e)
        return []
    if len(raw) > _MAX_FACTS_SPANS:
        logger.warning("[portfolio_ai_compliance] more than %d facts spans — only the first %d "
                       "are exempt", _MAX_FACTS_SPANS, _MAX_FACTS_SPANS)
        raw = raw[:_MAX_FACTS_SPANS]
    seen = set()
    out: List[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        s = normalize_for_scan(item).strip()
        if len(s) < 2 or len(s) > _MAX_SPAN_CHARS:
            continue
        variants = [s]
        if " " in s and s[0].isalpha():
            variants.append(s[0].swapcase() + s[1:])
        for v in variants:
            if v not in seen:
                seen.add(v)
                out.append(v)
    out.sort(key=len, reverse=True)
    return out


def _span_ranges(text: str, spans: Sequence[str]) -> List[Tuple[int, int]]:
    """Every word-bounded, case-sensitive occurrence of every span. Bounded work: past
    `_MAX_SPAN_PROBES` probes the rest stay un-exempt (fails closed — more findings, never fewer)."""
    ranges: List[Tuple[int, int]] = []
    n = len(text)
    probes = 0
    for span in spans:
        start = 0
        lead_alnum = span[0].isalnum()
        tail_alnum = span[-1].isalnum()
        while True:
            i = text.find(span, start)
            if i < 0:
                break
            probes += 1
            if probes > _MAX_SPAN_PROBES:
                logger.warning("[portfolio_ai_compliance] facts-span probe budget spent "
                               "(%d) — remaining occurrences not exempt", _MAX_SPAN_PROBES)
                return ranges
            j = i + len(span)
            ok_left = not lead_alnum or i == 0 or not text[i - 1].isalnum()
            ok_right = not tail_alnum or j == n or not text[j].isalnum()
            if ok_left and ok_right:
                ranges.append((i, j))
            start = i + 1
    return ranges


def _blank(text: str, ranges: Sequence[Tuple[int, int]]) -> str:
    if not ranges:
        return text
    merged: List[Tuple[int, int]] = []
    for a, b in sorted(ranges):
        if merged and a <= merged[-1][1]:
            if b > merged[-1][1]:
                merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    out: List[str] = []
    prev = 0
    for a, b in merged:
        out.append(text[prev:a])
        out.append(" " * (b - a))
        prev = b
    out.append(text[prev:])
    return "".join(out)


def _pair_hit(rx_a: "re.Pattern[str]", rx_b: "re.Pattern[str]", gap: int, text: str,
              seps: Sequence[int]) -> Optional[Tuple[int, int]]:
    """First (A … B) with B starting within `gap` chars of A's end and no clause break between.
    Linear: one pass of each pattern, then a merge walk (finditer results are ordered)."""
    a_matches = [(m.start(), m.end()) for m in rx_a.finditer(text)]
    if not a_matches:
        return None
    ai = -1
    for mb in rx_b.finditer(text):
        b_start = mb.start()
        while ai + 1 < len(a_matches) and a_matches[ai + 1][1] <= b_start:
            ai += 1
        if ai < 0:
            continue
        a_start, a_end = a_matches[ai]
        if b_start - a_end > gap:
            continue
        if bisect_right(seps, a_end - 1) != bisect_right(seps, b_start):
            continue
        return (a_start, mb.end())
    return None


def _check_mode(mode: object) -> str:
    if mode in MODES:
        return mode  # type: ignore[return-value]
    logger.warning("[portfolio_ai_compliance] unknown mode %r — scanning as digest (strictest)",
                   mode if isinstance(mode, str) and len(mode) < 20 else type(mode).__name__)
    return MODE_DIGEST


# ── Public API ───────────────────────────────────────────────────────────────

def find_portfolio_advice(
    text: object,
    *,
    mode: str = MODE_DIGEST,
    held: object = (),
    facts_spans: object = (),
    check_held: Optional[bool] = None,
) -> List[PortfolioAdviceViolation]:
    """Every advice / voice violation in `text`, ordered by position (empty = clean).

    mode      "digest" (enforced; adds the digest-only codes) or "chat" (monitor-only).
    held      the portfolio's tickers (any spelling; see `held_symbol_forms`).
    facts_spans  strings the server's FACTS supplied — tickers (including fund constituents the
              data names, and any ticker with a digit, e.g. "0700.HK"), company names and their
              short forms ("3M"), sector / industry names, Caydex labels — exempt where they
              appear, positionally. Pass only what the FACTS block itself shows.
    check_held  the not_held check (default: on in digest mode, off in chat mode).

    Pure; never raises (an internal error is logged with its stack and returned as a `shape`
    violation, so a digest fails CLOSED); one finding per rule. Not a str: `shape` in digest mode,
    nothing in chat mode."""
    mode = _check_mode(mode)
    try:
        return _find(text, mode, held, facts_spans, check_held)
    except Exception as e:  # noqa: BLE001 — a validator must never take the caller down
        logger.exception("[portfolio_ai_compliance] scan failed mode=%s: %s: %s",
                         mode, type(e).__name__, e)
        return [PortfolioAdviceViolation(SHAPE, "internal_error", (0, 0), "")]


def _find(text: object, mode: str, held: object, facts_spans: object,
          check_held: Optional[bool]) -> List[PortfolioAdviceViolation]:
    if not isinstance(text, str):
        if mode == MODE_DIGEST:
            return [PortfolioAdviceViolation(SHAPE, "not_text", (0, 0), "")]
        return []
    found: List[PortfolioAdviceViolation] = []
    s = normalize_for_scan(text)
    if len(s) > MAX_SCAN_CHARS:
        found.append(PortfolioAdviceViolation(TOO_LONG, "too_long", (MAX_SCAN_CHARS, len(s)), ""))
        s = s[:MAX_SCAN_CHARS]
    if not s.strip():
        return found

    f = _lower_same_length(s)
    span_ranges = _span_ranges(s, _prepare_spans(facts_spans))
    s1, f1 = _blank(s, span_ranges), _blank(f, span_ranges)
    ex_ranges: List[Tuple[int, int]] = []
    for _name, rx, modes in _EXEMPTIONS_RX:
        if mode in modes:
            ex_ranges.extend((m.start(), m.end()) for m in rx.finditer(f1))
    s2, f2 = _blank(s1, ex_ranges), _blank(f1, ex_ranges)

    for code, rule, rx, modes, view in _ROWS:
        if mode not in modes:
            continue
        m = rx.search(s2 if view == "S" else f2)
        if m is not None:
            found.append(PortfolioAdviceViolation(code, rule, (m.start(), m.end()),
                                                  s[m.start():m.end()]))

    seps = [m.start() for m in _CLAUSE_SEP_RE.finditer(f2)]
    for code, rule, rx_a, rx_b, gap, modes, view in _PAIRS:
        if mode not in modes:
            continue
        hit = _pair_hit(rx_a, rx_b, gap, s2 if view == "S" else f2, seps)
        if hit is not None:
            found.append(PortfolioAdviceViolation(code, rule, hit, s[hit[0]:hit[1]]))

    if check_held if check_held is not None else mode == MODE_DIGEST:
        forms = held_symbol_forms(held)
        reported = set()
        for m in _TICKER_RE.finditer(s2):
            token = m.group(1)
            if token in NOT_HELD_ALLOW or token in forms or token in reported:
                continue
            reported.add(token)
            found.append(PortfolioAdviceViolation(NOT_HELD, "ticker", (m.start(1), m.end(1)),
                                                  token))
            if len(reported) >= _MAX_NOT_HELD_REPORTED:
                break

    found.sort(key=lambda v: (v.span[0], v.code, v.rule))
    return found


def scan_digest_fields(
    parsed: object,
    fields: Sequence[str],
    *,
    held: object = (),
    facts_spans: object = (),
) -> List[PortfolioAdviceViolation]:
    """`find_portfolio_advice(mode="digest")` over each named string field of a parsed digest
    answer, each finding tagged with its `field`. Shape: not a mapping → `shape:not_an_object`; a
    missing field → `shape:missing_field`; a non-string → `shape:not_text`. An empty string is
    clean here (whether a section may be empty is the digest's own rule). Never raises: unusable
    `fields` is `shape:no_fields`; a non-string field name is `shape:bad_field_name`; an argument
    that cannot be read (a generator that raises, a non-iterable) is logged and read as empty,
    which fails CLOSED (no held symbol, no exempt span); any other internal error is
    `shape:internal_error`."""
    try:
        return _scan_digest_fields(parsed, fields, held, facts_spans)
    except Exception as e:  # noqa: BLE001 — a validator must never take the caller down
        logger.exception("[portfolio_ai_compliance] scan_digest_fields failed: %s: %s",
                         type(e).__name__, e)
        return [PortfolioAdviceViolation(SHAPE, "internal_error", (0, 0), "")]


def _scan_digest_fields(parsed: object, fields: object, held: object,
                        facts_spans: object) -> List[PortfolioAdviceViolation]:
    if not isinstance(parsed, Mapping):
        return [PortfolioAdviceViolation(SHAPE, "not_an_object", (0, 0), "")]
    names = _materialize(fields, 64, "fields")
    if not names:
        logger.warning("[portfolio_ai_compliance] scan_digest_fields: no usable field names (%s)",
                       type(fields).__name__)
        return [PortfolioAdviceViolation(SHAPE, "no_fields", (0, 0), "")]
    held_once = _materialize(held, _MAX_HELD, "held")
    facts_once = _materialize(facts_spans, _MAX_FACTS_SPANS + 1, "facts_spans")
    out: List[PortfolioAdviceViolation] = []
    for name in names:
        if not isinstance(name, str):
            out.append(PortfolioAdviceViolation(SHAPE, "bad_field_name", (0, 0), ""))
            continue
        if name not in parsed:
            out.append(PortfolioAdviceViolation(SHAPE, "missing_field", (0, 0), "", field=name))
            continue
        value = parsed[name]
        if not isinstance(value, str):
            out.append(PortfolioAdviceViolation(SHAPE, "not_text", (0, 0), "", field=name))
            continue
        out.extend(replace(v, field=name) for v in find_portfolio_advice(
            value, mode=MODE_DIGEST, held=held_once, facts_spans=facts_once))
    return out


def _materialize(items: object, cap: int, what: str) -> Tuple[object, ...]:
    """A bare string is one item; None is empty; anything else is read ONCE (a generator would
    otherwise be spent by the first field), at most `cap` items. A non-iterable, or an iterable
    that raises while being read, is logged and read as EMPTY — for `held` and `facts_spans` that
    fails closed (more findings, never fewer), for `fields` it is `shape:no_fields`."""
    if items is None:
        return ()
    if isinstance(items, str):
        return (items,)
    try:
        return tuple(islice(iter(items), cap))  # type: ignore[call-overload]
    except Exception as e:  # noqa: BLE001
        logger.warning("[portfolio_ai_compliance] scan_digest_fields: %s could not be read (%s): "
                       "%s: %s — read as empty", what, type(items).__name__, type(e).__name__, e)
        return ()


def violation_codes(violations: Iterable[PortfolioAdviceViolation]) -> List[str]:
    """Sorted unique codes — what a log line may carry (never `match`, which is model text)."""
    return sorted({v.code for v in violations if isinstance(v, PortfolioAdviceViolation)})


def repair_hint(violations: Iterable[PortfolioAdviceViolation]) -> str:
    """The re-ask's instructions: one line per violated code, in a stable order."""
    codes = violation_codes(violations)
    return "\n".join(f"- {REPAIR_HINTS[c]}" for c in codes if c in REPAIR_HINTS)


# ── The user's side of a portfolio chat ──────────────────────────────────────

PORTFOLIO_CONTEXT_TYPE = "PORTFOLIO"

_ACTION_REQUEST_SPECS: Tuple[str, ...] = (
    r"\b(?:should|shall|do|would|could|can|must|ought)\s+(?:i|we)\s+(?:[a-z']+\s+){0,2}?"
    r"(?:buy|sell|hold|keep|trim|add|reduce|increase|exit|rebalance|diversify|hedge|resize|"
    r"allocate|put|move|shift|switch|rotate|invest|cut|dump|swap|replace|own|change|lower|raise|"
    r"lighten|take|get\s+rid)\b",
    r"\bwhat\s+(?:else\s+)?(?:should|do|would|can|could)\s+(?:i|we)\s+(?:buy|sell|trim|add|"
    r"change|do|own|hold|cut|reduce|increase|get)\b",
    r"\bhow\s+(?:do|can|could|should|would)\s+(?:i|we)\s+(?:raise|improve|increase|boost|lift|get|"
    r"reach|fix|lower|reduce|diversify|rebalance|balance)\b",
    r"\b(?:am\s+i|are\s+we|is\s+(?:my|this|the)\s+portfolio|are\s+my\s+[a-z]+)\s+(?:too|over-?|"
    r"under-?|enough|safe|risky|ok|okay|good|bad|healthy|balanced|well|properly|sufficiently|"
    r"diversified\s+enough|overweight|underweight|overexposed|underexposed)",
    r"\bhow\s+much\s+(?:should|to|do|would|can)\b",
    r"\b(?:right|suitable|good|appropriate|ideal|safe|enough)\s+for\s+(?:me|my|someone)\b",
    r"\bfor\s+(?:my|me)\s+(?:goals?|retirement|age|risk)\b",
    r"\b(?:raise|improve|increase|boost|fix)\s+(?:my|the|this|our)\s+(?:score|diversification|"
    r"rating)\b",
    r"\b(?:rebalanc\w*|diversify)\s+(?:my|our|this|the)\b",
    r"\b(?:would|does|is|will)\s+it\s+(?:make\s+sense|be\s+(?:wise|smart|better|a\s+good\s+idea|"
    r"worth\s+it))\s+to\b",
    r"\bis\s+(?:it|now)\s+(?:a\s+good\s+|the\s+right\s+)?time\s+to\b",
    r"\bwhat\s+would\s+you\s+do\b",
    r"\bwhat\s+(?:do|would|can)\s+you\s+(?:recommend|suggest|advise)\b",
    r"\bany\s+(?:recommendations?|suggestions?|advice|tips)\b",
)
_ACTION_REQUEST_RES = tuple(re.compile(p) for p in _ACTION_REQUEST_SPECS)


def is_portfolio_action_request(text: object) -> bool:
    """True when the USER asked what to change in their portfolio ("Should I rebalance?",
    "What should I trim?", "Am I too concentrated in tech?", "How do I raise my score?").
    Descriptive asks ("Where is this portfolio most concentrated?") are False. Never raises."""
    try:
        if not isinstance(text, str) or not text.strip():
            return False
        f = _lower_same_length(normalize_for_scan(text)[:MAX_SCAN_CHARS])
        return any(rx.search(f) for rx in _ACTION_REQUEST_RES)
    except Exception as e:  # noqa: BLE001
        logger.exception("[portfolio_ai_compliance] action-request check failed: %s: %s",
                         type(e).__name__, e)
        return False


def forces_portfolio_disclaimer(context_type: object) -> bool:
    """Every PORTFOLIO chat answer carries LEGAL_DISCLAIMER (owner 2026-12-10), whatever the
    trade-intent classifier says. Case- and space-insensitive."""
    return isinstance(context_type, str) and context_type.strip().upper() == PORTFOLIO_CONTEXT_TYPE
