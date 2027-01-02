"""How many US shares a foreign company has, when FMP's count is another number (2027-01-01).

The US share of most foreign companies is an American depositary share (ADS). It stands for a
number of the company's ordinary shares: 13 at one company, 1.2 or two thirds of one at others.
The cover page of a filing counts the ORDINARY shares, and the same paper says what one ADS stands
for, so the company itself says how many US shares its value is spread over:

    ordinary shares on the cover ÷ ordinary shares per ADS

FMP does that conversion too, and its market cap is price × the result. At 27 of the 352 companies
checked on 2027-01-01 that result was wrong: converted TWICE (19 of them, in its statements as
well), not at all (the ordinary shares themselves, or a round number of times them), or from an old
or unknown number. The value shown was up to ten times too much, or fifty times too little.

The cover alone never overrules FMP: it can be a year old, one page counts its shares ten times too
low, and FMP can know of a large buyback first. `judge_us_shares` wants a second sign, and its
caller must still rule out that the ADS itself was split since the cover (`changed_since`): a ratio
that really went from 10 to 100 looks exactly like one applied twice.

One more was wrong, and nothing in the two told (Lufax): the ratio had changed since the report, and
FMP's count was still the one of before, as the report's is. Such a change is written down here, from
the company's own announcement (`RATIO_CHANGES`).

Pure: stdlib only, no I/O.
"""

from __future__ import annotations

import html
import math
import re
from datetime import date, timedelta
from fractions import Fraction
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from app.utils.share_classes import (
    CountedClass,
    CoverPage,
    Verdict,
    WholeCount,
    symbol_key,
)

__all__ = [
    "CONVERTED_TWICE",
    "NO_COUNT_THEN",
    "NO_STATEMENT",
    "RATIO_CHANGED",
    "RATIO_CHANGES",
    "RatioChange",
    "US_SHARE_REPAIRS",
    "ads_titles",
    "changed_since",
    "history_on_ratio_of_today",
    "judge_us_shares",
    "may_be_ads",
    "one_for_one",
    "ratio_in_document",
    "ratio_of_today",
    "shares_per_ads",
    "statement_is_recent",
]

# ── What one ADS stands for ────────────────────────────────────────────
#
# Strict on purpose: a full statement ("each ADS represents N shares", "N ADSs represent M
# shares") or nothing, and every statement of a text must say the same. Companies write it in many
# ways, with digits, words and fractions, and SEC's pages lose blanks between words.

_ONES = {word: n for n, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split())}
_TENS = {word: 10 * n for n, word in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_PARTS = {
    "half": 2, "halve": 2, "third": 3, "quarter": 4, "fourth": 4, "fifth": 5, "sixth": 6,
    "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10, "twelfth": 12, "fifteenth": 15,
    "twentieth": 20, "twenty-fifth": 25, "fortieth": 40, "fiftieth": 50, "hundredth": 100,
    "thousandth": 1000,
}


def _any_of(words: Any) -> str:
    return "(?:%s)" % "|".join(sorted(words, key=len, reverse=True))


_WORD = _any_of([*_ONES, *_TENS, "hundred", "thousand"])
_WORDS = rf"(?:an? )?{_WORD}(?:(?:[ -]| and ){_WORD})*"
_PART = _any_of(_PARTS)
_DIGITS = r"\d[\d,]*(?:\.\d+)?(?: ?/ ?\d[\d,]*)?"
_FRACTION = rf"(?:{_WORDS}[ -]{_PART}s?|(?:an? )?{_PART}s?|\d+ ?/ ?\d+)"
_MIXED = rf"(?:(?:{_WORDS}|\d+) and |\d+ ){_FRACTION}"
_ONE_NUMBER = (rf"(?:{_MIXED}|{_WORDS}[ -]{_PART}s?|(?:an? )?{_PART}s?|{_WORDS}|{_DIGITS})"
               r"(?:ths?|rds?|nds?)?")
# "thirteen (13)": the number in brackets must say the same.
_NUMBER = rf"{_ONE_NUMBER}(?: ?\( ?{_ONE_NUMBER} ?\))?"
_NUMBER_RE = re.compile(rf"({_ONE_NUMBER})(?: ?\( ?({_ONE_NUMBER}) ?\))?")
_PART_RE = re.compile(rf"(?:(.*?)[ -])?({_PART})s?")
_MIXED_RE = re.compile(rf"(?:({_WORDS}|\d+) and |(\d+) )({_FRACTION})")

_ADS = (r"(?:(?:american |global |sponsored |restricted )*deposit[ao]ry (?:shares?|receipts?)"
        r"|adss?|adrs?|ads\(s\)|adr\(s\))")
_ADS_RE = re.compile(_ADS)
# The short name given right after it: 'American depositary shares ("ADSs")'.
_ADS_NAME = (r"(?: ?\((?:the )?(?:adss?|adrs?|ads\(s\)|american depositary shares?"
             r"|depositary shares?)\)| ?,? ?or adss?)?")
_REPRESENTS_RE = re.compile(r"represent(?:ing|s|ed by|)\b")
# Before "represents": how many ADSs the sentence is about ("each", "274,057", none at all).
_ADS_SIDE_RE = re.compile(
    rf"(?:^|[\s,(])(?:(?:each|every|one|a|an|any) )?(?:(?P<n>{_NUMBER}) )?(?:of which |of them )?"
    rf"(?:{_ADS}{_ADS_NAME} ?,? ?)?(?:each ?|which ?)?$")
# After it: how many shares.
_SHARE_SIDE_RE = re.compile(
    r" ?(?:the right to receive |a right to receive |the right to "
    r"|an? (?:ownership |beneficial )?interest in |(?:beneficial )?ownership of |receive )?"
    rf"(?P<n>{_NUMBER})(?![-/\w]| and\b| ?\()"  # nor "two (2)" of "two (2) and one-half"
    r"(?P<what>(?: of (?:one|an?|1))?(?: \(1\))?[^.;]{0,70}?"
    r"\b(?:shares?|stock|units?|cpos?|certificates?|participation|depositary interests?|cdis?))\b")
# What an ADS can stand for instead of ordinary shares; the cover's count says nothing for it.
_NOT_ORDINARY_RE = re.compile(
    r"\b(?:units?|cpos?|certificates?|cdis?|participation|depositary interests?"
    r"|prefer(?:red|ence))\b")

_FRACTION_SIGNS = {"½": "1/2", "¼": "1/4", "¾": "3/4", "⅓": "1/3", "⅔": "2/3", "⅕": "1/5",
                   "⅖": "2/5", "⅗": "3/5", "⅘": "4/5", "⅛": "1/8"}
# Blanks that SEC's pages lose, put back where a word cannot go on ("eachrepresenting", "fiveClass
# A", "sharespar value"), and the bracket in "ADSs (representing 1,370,285 ordinary shares)".
_LOST_BLANKS = tuple((re.compile(pattern), new) for pattern, new in (
    (r"(represent(?:ing|s|ed by))(?=[a-z0-9])", r"\1 "),
    (r"(?<=[a-z0-9)])(?=represent(?:ing|s|ed|)\b)", " "),
    (r"\b(each|every)(?=represent|of which|one\b|\d)", r"\1 "),
    (r"(?<=[a-z0-9])(?=(?:class|ordinary|common|preferred|american|depositary)\b)", " "),
    (r"(?<=american)(?=depositary)|(?<=depositary)(?=share)|(?<=ordinary)(?=share)"
     r"|(?<=common)(?=share)", " "),
    (r"(?<=[a-z0-9])\(", " ("),
    (r"(?<=\bshares)(?=(?:par|with|of|each|without|nominal)\b)", " "),
    (r"(ad[sr]s|depositary shares) ?\( ?(?=represent)", r"\1 "),
    (r" ?- ?", "-"),
    (r" +", " "),
))


def _plain(text: str) -> str:
    text = " ".join(text.replace("\u200b", "").lower().split())
    text = re.sub(r"[“”„\"‘’'`*]", "", text)
    text = re.sub(r"[‐‑‒–—−]", "-", text)
    for sign, spelled in _FRACTION_SIGNS.items():
        text = re.sub(rf"(\d?) ?{sign}", lambda m: f"{m[1]} {spelled}", text)  # "1½" is 1 1/2
    for pattern, new in _LOST_BLANKS:
        text = pattern.sub(new, text)
    return text.strip()


def _words_value(text: str) -> Optional[int]:
    total = current = 0
    for word in re.split(r"[ -]+", text):
        if word in _ONES or word in _TENS:
            value = _ONES.get(word) or _TENS.get(word, 0)
            if current % (10 if value < 10 else 100):
                return None  # "one one-hundredth" is not two of them
            current += value
        elif word == "hundred":
            current = (current or 1) * 100
        elif word == "thousand":
            total, current = total + (current or 1) * 1000, 0
        elif word not in ("and", "a", "an", ""):
            return None
    return total + current


def _value(text: str) -> Optional[Fraction]:
    """"13", "1/5", "0.6", "1 1/2", "thirteen", "two-thirds", "one and a half"; None for zero."""
    text = re.sub(r"(?<=\d)(?:ths?|rds?|nds?)$", "", text.strip())
    mixed = _MIXED_RE.fullmatch(text)
    if mixed:
        whole, part = _value(mixed[1] or mixed[2]), _value(mixed[3])
        return whole + part if whole and part and part < 1 else None
    if text[:1].isdigit():
        parts = [Fraction(part.strip().replace(",", "")) for part in text.split("/")]
        value = parts[0] / parts[1] if len(parts) == 2 and parts[1] else parts[0]
        return value if value and all(parts) else None
    part = _PART_RE.fullmatch(text)
    if part:
        many = 1 if part[1] in (None, "", "a", "an") else _words_value(part[1])
        return Fraction(many, _PARTS[part[2]]) if many else None
    number = _words_value(text)
    return Fraction(number) if number else None


def _number(text: str) -> Optional[Fraction]:
    found = _NUMBER_RE.fullmatch(text)
    if found is None:
        return None
    value = _value(found[1])
    again = _value(found[2]) if found[2] else value
    if value is None or again is None or abs(value - again) > value / 100:  # "one-third (0.33)"
        return None
    return value


def shares_per_ads(text: Any) -> Optional[float]:
    """How many ordinary shares one ADS stands for, by ``text``'s own words. None when it does not
    say, says it about something else than ordinary shares, cannot be read, or says two things."""
    if not isinstance(text, str):
        return None
    plain = _plain(text)
    found = set()
    for verb in _REPRESENTS_RE.finditer(plain):
        shares = _SHARE_SIDE_RE.match(plain[verb.end():verb.end() + 200])
        before = plain[max(0, verb.start() - 150):verb.start()]
        if shares is None or not _ADS_RE.search(before):
            continue  # another sentence ("shares representing 5% of the capital")
        side = None
        for side in _ADS_SIDE_RE.finditer(before):
            pass  # the last one stands next to the verb
        if side is None or _NOT_ORDINARY_RE.search(shares["what"]):
            return None
        each, many = _number(side["n"]) if side["n"] else Fraction(1), _number(shares["n"])
        if each is None or many is None:
            return None
        found.add(many / each)
    return float(found.pop()) if len(found) == 1 else None


# ── …in the filing itself ──────────────────────────────────────────────
#
# A quarter of the cover pages SEC makes (``R1.htm``) name the ADS without its ratio. The filing's
# own document has it on its first page. The pages after that one can name a ratio of the past.

#: How much of a document is read when its first page has no end, in characters a reader sees.
_OPENING_CHARS = 20_000
# The check marks close the first page, a few lines after the securities and the share count.
_FIRST_PAGE_END_RE = re.compile(r"indicate\s+by\s+check\s+mark", re.I)
_FIRST_PAGE_REST = 600
# The name has a limit, or the time on a tag that never closes grows with its length squared.
_TOKEN_RE = re.compile(r"<(/?)([a-z][a-z0-9:-]{0,40})?[^<>]*>|[^<]+", re.I)
_BREAKS = frozenset({"p", "div", "tr", "td", "th", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6"})
_UNSEEN = frozenset({"script", "style"})


def _opening_text(document: str) -> str:
    """The first words a reader sees in a filing's HTML. "" when they lie past the part that was
    read: an inline XBRL filing starts with up to 1.6 MB of hidden data."""
    start = 0
    if "<ix:header" in document:
        start = document.find("</ix:header>")
        if start < 0:
            return ""
    pieces: List[str] = []
    size, unseen = 0, False
    for token in _TOKEN_RE.finditer(document, start):
        name = (token[2] or "").lower()
        if token[0].startswith("<"):
            if name in _UNSEEN:
                unseen = not token[1]
            elif name in _BREAKS:
                pieces.append(" ")
        elif not unseen:
            pieces.append(html.unescape(token[0]))
            size += len(token[0].strip())
            if size >= _OPENING_CHARS:
                break
    return " ".join("".join(pieces).split())[:_OPENING_CHARS]


def ratio_in_document(document: Any) -> Optional[float]:
    """`shares_per_ads` of the first page of a filing's own document."""
    if not isinstance(document, str):
        return None
    text = _opening_text(document)
    end = _FIRST_PAGE_END_RE.search(text)
    return shares_per_ads(text[:end.start() + _FIRST_PAGE_REST] if end else text)


# ── …and since the filing ──────────────────────────────────────────────


class RatioChange(NamedTuple):
    """One ADS stood for ``before`` ordinary shares, and since ``day`` it has stood for ``since`` of them.
    ``looked_up``: when somebody saw that it still did. A later split of the ADS ends it."""

    before: float
    since: float
    day: date
    looked_up: date


#: The companies whose ratio has changed since their newest annual report, each by its own
#: announcement. For the US share that is a split; the ordinary shares stay. The report prints the
#: ratio of before until the next one, up to 16 months, and while FMP's count is the one of before as
#: well, the two agree on a wrong value. Lufax: $6.34B for $634M ten weeks after the change (announced in its
#: 6-K of 2026-09-30, and its circular of 2026-11-27 says twenty).
#: Never add one for how its number looks. An entry does no harm once FMP is right. The new ratio belongs
#: into `_insider_common._ADS_KNOWN` too: the prices insiders filed can still tell the one of before. FMP had
#: Lufax's dividends per share of 2022 to 2024 on today's US share when they were read (2027-01-02). Look at
#: another company's first: nothing puts those right.
#: The rules tell FMP's figures of before and since apart by how far they are from each other: a change of less
#: than four times, or to fewer ordinary shares, needs others first (a test asks).
RATIO_CHANGES: Dict[str, RatioChange] = {
    "LU": RatioChange(2.0, 20.0, date(2026, 10, 23), date(2027, 1, 1)),
}
#: How far the price may have moved besides, in a step that is taken for the change (a logarithm): by more
#: than half. Lufax's earlier change, of December 2023, was one of four times, and is further away than that.
_STEP_NEAR = math.log(1.6)


def ratio_of_today(
    symbol: Any, printed: Optional[float], day: Optional[date],
) -> Tuple[Optional[float], Optional[RatioChange]]:
    """(the ordinary shares one ADS stands for now, the change that made it so) for a filing that prints
    ``printed`` and counts the shares of ``day``. The next one can still print the number of before
    (Mizuho's has for years), or none; one that prints the new number has looked it up itself. The change
    is None where none is known, and beside a third number: then there was another."""
    change = RATIO_CHANGES.get(symbol_key(symbol))
    if change is None or printed not in (None, change.before, change.since):
        return printed, None
    if printed == change.since and day is not None:
        change = change._replace(looked_up=max(day, change.looked_up))
    return change.since, change


def history_on_ratio_of_today(
    whole: Optional[WholeCount], closes: Dict[str, float], caps: Dict[str, float],
    price: Optional[float],
) -> Tuple[Dict[str, float], Dict[str, float]]:
    """FMP's past ``closes`` and market ``caps`` ({yyyy-MM-dd: value}) of a company with ``whole.changed``, as
    if its US share had always stood for what it does today; every other company's as they came. ``price``:
    today's, in their currency.

    FMP had restated Lufax's closes ten weeks after the change. It need not have its caps, nor be as quick the
    next time, or have the change on its day. The closes show it: going back from today's price, a step of as
    many times as the ratio changed is the change, and is taken out of every close before it. No share moves
    that far from one day to the next. Cap ÷ close then is the count a cap was struck on. That of a day without
    a close is left out: nobody can tell."""
    if whole is None or whole.changed is None:
        return closes, caps
    before, since = whole.changed
    times = since / before
    right: Dict[str, float] = {}
    steps, newer = 0, price
    for day in sorted(closes, reverse=True):
        moved = math.log(newer / closes[day]) if newer else 0.0
        steps += next((n for n in (1, -1) if abs(moved - n * math.log(times)) < _STEP_NEAR), 0)
        right[day], newer = closes[day] * times ** steps, closes[day]
    return right, {
        day: cap / times ** round(math.log(cap / right[day] / whole.total) / math.log(times))
        for day, cap in caps.items() if day in right}


# ── The judgement ──────────────────────────────────────────────────────

#: FMP's count stands while it is within a tenth of the paper's: the paper can be a year old.
_OFF = 1.10
#: "Converted twice": how closely FMP's count × the ratio must give the paper's. FMP can have counted
#: the listed class alone (Studio City: 8.6% fewer).
_TWICE_TOLERANCE = 0.10
#: A smaller gap than this can also come from a large issue or buyback since the cover. Then FMP's
#: count must have been wrong in the cover's own quarter too.
_RATIO_ALONE_TELLS = 2
#: How closely the newest quarterly count must match the paper's.
_STATEMENT_TOLERANCE = 0.03
#: FMP counts too few. Below the first its count can be the newest of the three: Toyota bought back a
#: tenth of its shares within months of its annual report of 2026. Above the second a real split of
#: the ADS is as likely.
_RAISE_MIN, _RAISE_MAX = 1.15, 1.5
#: FMP counts too many: only as the ORDINARY shares themselves, or those of after a split of them.
_ORDINARY_TIMES = (1, 2, 3, 4, 5, 10)
_ORDINARY_TOLERANCE = 0.03
#: An annual report's count is at most 16 months old when the next one comes; the slow ones 18.
_COVER_MAX_AGE = timedelta(days=550)
#: A company that reports half-yearly: six months, and the four until the next report.
_STATEMENT_MAX_AGE = timedelta(days=300)

CONVERTED_TWICE = "ads_ratio_applied_twice"
_ORDINARY_COUNTED = "ordinary_shares_counted"
_US_SHARES_MISSING = "us_shares_missing"
RATIO_CHANGED = "ads_ratio_changed"
#: The verdicts that give a company another count of US shares; it can be lower than FMP's.
US_SHARE_REPAIRS = frozenset({CONVERTED_TWICE, _ORDINARY_COUNTED, _US_SHARES_MISSING, RATIO_CHANGED})
#: The answer hangs on the newest quarterly count, and the caller had none.
NO_STATEMENT = "no_statement"
#: The answer hangs on FMP's count for the quarter the cover was made in.
NO_COUNT_THEN = "no_count_of_then"


def may_be_ads(*rows: Any) -> bool:
    """Whether FMP's profile or quote rows leave it open that the US share is a depositary one:
    marked so, or a company of another country. The filing decides."""
    for row in rows:
        if isinstance(row, Mapping):
            country = row.get("country")
            if row.get("isAdr") is True or (
                    isinstance(country, str) and country.strip().upper() not in ("", "US", "USA")):
                return True
    return False


def ads_titles(page: Optional[CoverPage], symbol: Any) -> Tuple[str, ...]:
    """What the page calls the American depositary share behind ``symbol``; () when it lists
    another kind of security under that ticker, or none."""
    key = symbol_key(symbol)
    return tuple(title for ticker, title in page.ads if ticker == key) if page else ()


def one_for_one(ratio: float) -> bool:
    """One ADS for about one ordinary share: the page's class counts are US shares too."""
    return 1 / _OFF < ratio < _OFF


def statement_is_recent(period_end: Optional[date], today: date) -> bool:
    return period_end is not None and today - period_end <= _STATEMENT_MAX_AGE


def judge_us_shares(
    *,
    listed: float,
    page: CoverPage,
    ratio: float,
    today: date,
    statement: Optional[float] = None,
    then: Optional[float] = None,
    change: Optional[RatioChange] = None,
) -> Verdict:
    """Whether ``listed``, FMP's count of a company's US shares, is wrong by the company's paper.

    ``ratio`` and ``change``: `ratio_of_today`. ``statement``: the newest quarterly count, None when
    nobody has a recent one; `NO_STATEMENT` is the reason when, and only when, the answer hangs on it.
    ``then``: FMP's count for the cover's own quarter (0: it has none), and `NO_COUNT_THEN` likewise."""
    if page.ordinary is None:
        return Verdict(None, "no_ordinary_count")
    if page.as_of is None:
        return Verdict(None, "cover_undated")
    if today - page.as_of > _COVER_MAX_AGE:
        return Verdict(None, "cover_too_old")
    paper = page.ordinary / ratio
    short = paper / listed
    agree = 1 / _OFF < short < _OFF
    if change is not None:
        # Whichever of its counts FMP has: its other rows can be on another one, so the company keeps a
        # verdict. Today's count stands where FMP has it, like everywhere.
        whole = WholeCount(
            listed=listed, classes=(CountedClass(shares=listed if agree else paper, matched=False),),
            us_shares=True, eps_off=True, changed=(change.before, change.since))
        return Verdict(whole, RATIO_CHANGED) if whole.stands_for(listed) else Verdict(None, "no_ratio_fits")
    if agree:
        return Verdict(None, "us_shares_agree")

    def repair(reason: str) -> Verdict:
        return Verdict(WholeCount(
            listed=listed, classes=(CountedClass(shares=paper, matched=False),),
            us_shares=True, eps_off=reason == CONVERTED_TWICE), reason)

    if not one_for_one(ratio) and abs(listed * ratio / paper - 1) <= _TWICE_TOLERANCE:
        tells = max(ratio, 1 / ratio) >= _RATIO_ALONE_TELLS
        if not tells and then is None:
            return Verdict(None, NO_COUNT_THEN)
        if tells or (then and (then < math.sqrt(listed * paper)) == (listed < paper)):
            return repair(CONVERTED_TWICE)
    if short >= _RAISE_MAX:
        return Verdict(None, "gap_too_large")
    if short >= _RAISE_MIN:
        reason = _US_SHARES_MISSING
    elif short < 1 and any(
            abs(listed / (page.ordinary * n) - 1) <= _ORDINARY_TOLERANCE for n in _ORDINARY_TIMES):
        reason = _ORDINARY_COUNTED
    else:
        return Verdict(None, "fmp_may_be_newer")
    if statement is None:
        return Verdict(None, NO_STATEMENT)
    if abs(statement / paper - 1) > _STATEMENT_TOLERANCE:
        return Verdict(None, "statement_disagrees")
    return repair(reason)


#: A split changes FMP's restated closes by this much at least; below it they are only rounded.
_SPLIT_MIN = 0.05
#: A close this many times the one before it, or that much less, is taken for a split nobody has
#: written down yet.
_STEP_MAX = 1.8


def changed_since(day: date, closes: Sequence[Tuple[str, float, float]]) -> Optional[bool]:
    """Whether the ADS was split, or its ratio changed, after ``day``; None when ``closes`` cannot
    tell, for want of one from before it. ``closes``: (day, as traded, on today's share count),
    oldest first (`corporate_actions_service.get_daily_basis_or_none`)."""
    before = [i for i, (on, _, _) in enumerate(closes) if on < day.isoformat()]
    if not before:
        return None
    seen = closes[before[-1]:]
    # Not the newest day: while it runs, each of the two prices is a live one of its own.
    if any(abs(traded / restated - 1) > _SPLIT_MIN for _, traded, restated in seen[:-1]):
        return True
    return any(not 1 / _STEP_MAX < after / earlier < _STEP_MAX
               for (_, _, earlier), (_, _, after) in zip(seen, seen[1:]))
