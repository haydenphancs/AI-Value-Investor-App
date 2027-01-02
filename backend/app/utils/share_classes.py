"""The whole company's share count, when FMP's current one leaves a share class out (2026-12-25).

FMP's current market cap is a price times a share count, and FMP takes that count from the
cover page of the newest filing. The page lists ONE COUNT PER CLASS of stock, and for some
companies FMP keeps only the listed class: a company with 752M listed class B shares and 100M
class A ones was valued on 752M, 12% too low. FMP does not do it to every two-class company, and
it can change its mind from one filing to the next, so nothing here is a list of companies: each
one is judged by three counts.

* LISTED: what FMP's cap was built on, cap ÷ price of one and the same row;
* STATEMENT: the newest quarterly statement's average basic count, which covers every class that
  shares in the earnings;
* COVER: the counts on the filing's own cover page (`parse_cover_page`, SEC's ``R1.htm``).

`judge` repairs a cap only when the COMPANY'S OWN FILING explains the gap:

* **a class left out** — LISTED is one of the page's classes and STATEMENT sides with all of them
  together;
* **an old count** — LISTED is below every count the company filed in the last year while that
  count has been rising, and COVER agrees with STATEMENT. With several classes (2026-12-28) the
  counts compared over the year are those of all classes together, because one class can grow by
  taking over another; the whole count is then the listed class or every class, whichever the
  statement agrees with.

STATEMENT alone never overrules FMP. It is a quarter's average, so after a big buyback it is
higher than today's count and FMP's cap is right. A holding company whose second class has votes
but no share in the earnings (an "Up-C") keeps FMP's cap: its own statement leaves that class out
too. When the page shows a class of 5% or more missing and STATEMENT sides with neither count,
nobody can say what the company is worth from these counts: the cap is LEFT OUT, never guessed.

A company whose US share is a depositary one counts other shares on its cover than FMP does.
`depositary_shares` judges those; the verdict, and the rows repaired with it, are these here.

What is remembered is counts, never a price or a cap. `WholeCount.cap` values them at the price
of the row in hand, so a list, a quote and a cached card each repair their own row, and a row FMP
has fixed in the meantime no longer matches LISTED and is left as it is.

Pure: stdlib only, no I/O.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from datetime import date, timedelta
from html.parser import HTMLParser
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "OLD_COUNT_WINDOW",
    "SUSPECT_RATIO",
    "CountedClass",
    "CoverClass",
    "CoverPage",
    "Verdict",
    "WHOLE_KEY",
    "WHOLE_SHARES_KEY",
    "WholeCount",
    "app_symbol",
    "as_sent",
    "count_looks_short",
    "cover_is_recent",
    "iso_day",
    "judge",
    "least_cap",
    "newest_statement",
    "parse_cover_page",
    "row_count",
    "shares_beside_cap",
    "statement_count_from_ttm",
    "symbol_key",
    "whole_company_rows",
    "whole_quote_row",
    "whole_ttm_rows",
    "with_cap_of",
    "without_marks",
]

#: STATEMENT over LISTED above which FMP's count is worth checking. Below it the two cannot be
#: told apart: the statement's figure is a quarter's average, and most companies move that much.
SUSPECT_RATIO = 1.02

#: How far LISTED may sit from a class's own count and still BE that class. FMP takes the count
#: from the page, so it is normally exact; it can be a filing behind, and a foreign filer's page
#: can be a year old.
_CLASS_TOLERANCE = 0.03
#: STATEMENT sides with one of two counts when it is within this share of the gap between them.
#: Measured on 64 two-class filers' pages: with a class that shares in the earnings it lands
#: within a quarter of the gap from the whole count, with an Up-C's a whole gap away.
_GAP_SHARE = 1.0 / 3.0
#: ...and, however large that gap is, no further from the whole count than this. The statement's
#: average leaves out unvested stock and part of a quarter's new shares, so several percent is
#: normal. An old count of ONE class rests on less, so there the two must agree closely.
_STATEMENT_TOLERANCE = 0.10
_OLD_COUNT_STATEMENT_TOLERANCE = 0.03
#: A missing class smaller than this never costs a company its market cap.
_UNCLEAR_MIN_GAP = 0.05

#: The "old count" rule. Above 1.5 a reverse split (one new share for two old ones) looks the
#: same, so nothing is repaired there.
_OLD_COUNT_MIN = 1.05
_OLD_COUNT_MAX = 1.5
_OLD_COUNT_RISE = 1.05
OLD_COUNT_WINDOW = timedelta(days=400)
_OLD_COUNT_MIN_FILINGS = 3
_OLD_COUNT_PAGE_MAX_AGE = timedelta(days=150)
_DOMESTIC_FORMS = frozenset({"10-Q", "10-K", "10-QT", "10-KT"})

#: How far a row's own count may sit from LISTED and still be repaired. A row's price and cap can
#: be a moment apart on a big move (2% was seen). It must also be nearer to LISTED than to the
#: whole count, so a row FMP has already fixed never matches.
_ROW_TOLERANCE = 0.04

#: Where what a US share stands for has changed, two pairs of the counts FMP can use are only twice apart, by the
#: old number: the US shares of before and the ordinary ones, and half of today's and today's. There a count this
#: many times above the lower one is of the higher. Lufax never had more shares than now, and never fewer than 1.27
#: times half as many (its annual reports since 2020). And the count it is held against can be FMP's, a tenth off.
_TWICE_APART = 1.15
#: And there a count of today is taken for the one it is this near to (a logarithm: a third more or less). The
#: ones FMP can use are at least twice apart. Its price can be 5% away from the one behind its cap, and Hong
#: Kong dollars read as yuan are 0.16.
_UNIT_NEAR = 0.3

#: Set on every repaired row: the cap as FMP sent it. It makes a second pass do nothing, and lets
#: a reader that must pair FMP's own figures find the original. Never sent to the app.
WHOLE_KEY = "marketCapAsSent"
#: ...and the shares of every class together (None when the cap is left out). A name of its own:
#: FMP's `sharesOutstanding` stays beside it as sent (`free_float.company_count` prefers this one).
WHOLE_SHARES_KEY = "sharesOfEveryClass"


def _positive(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _finite(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def iso_day(value: Any) -> Optional[date]:
    """The day of an ISO date or timestamp, or None."""
    if isinstance(value, date):
        return date(value.year, value.month, value.day)
    try:
        return date.fromisoformat(value[:10]) if isinstance(value, str) else None
    except ValueError:
        return None


def symbol_key(symbol: Any) -> str:
    """A ticker with its punctuation removed: a page prints "ABC.B" where the app says "ABC-B"."""
    return re.sub(r"[^A-Z0-9]", "", str(symbol or "").upper())


def app_symbol(symbol: Any) -> str:
    """A page's ticker in the app's (FMP's) spelling: "ABC.B" → "ABC-B"."""
    return re.sub(r"[./ ]+", "-", str(symbol or "").strip().upper())


# ── The cover page ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class CoverClass:
    """One class of common stock and the count the cover page gives it."""

    label: str
    shares: float
    symbol: Optional[str] = None  # the class's own ticker, as printed; None when it has none


@dataclass(frozen=True)
class CoverPage:
    classes: Tuple[CoverClass, ...]
    symbols: FrozenSet[str]  # `symbol_key` of every ticker that is common stock (or the company)
    as_of: Optional[date]  # the date the counts are given for
    problem: Optional[str] = None  # why these counts cannot be added up, when they cannot
    # For `depositary_shares`: (`symbol_key` of its ticker, its title) of each American depositary
    # share the page lists, and the ordinary shares alone, which a line of depositary ones leaves
    # countable.
    ads: Tuple[Tuple[str, str], ...] = ()
    ordinary: Optional[float] = None


# A heading ("this block is about class A") carries its dimension and member in the link's id.
_DEFINITION_RE = re.compile(r"'defref_([^']+)'")
_COUNT_CONCEPT = "dei_EntityCommonStockSharesOutstanding"
_SYMBOL_CONCEPT = "dei_TradingSymbol"
_TITLE_CONCEPT = "dei_Security12bTitle"
# The two dimensions a class of stock is reported on (US GAAP, IFRS). A count under any other one
# belongs to a subsidiary or an owner, not to a class of this company's stock.
_CLASS_AXES = frozenset({
    "us-gaap_StatementClassOfStockAxis", "ifrs-full_ClassesOfShareCapitalAxis",
})
_SCALE_RE = re.compile(r"\bshares\s+in\s+(thousands|millions|billions)\b", re.I)
_SCALES = {"thousands": 1e3, "millions": 1e6, "billions": 1e9}
_NUMBER_RE = re.compile(r"\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?")
_DATE_RE = re.compile(r"\b([A-Z][a-z]{2})[a-z]*\.?\s+(\d{1,2}),\s+(\d{4})\b")
_MONTHS = {
    m: i for i, m in enumerate(
        ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)
}
# Not common stock: counting any of these would invent shares.
_NOT_COMMON_RE = re.compile(
    r"warrant|prefer(?:red|ence)|debenture|fully\s*diluted|exchangeable|treasury|obligation"
    r"|\b(?:notes?|bonds?|units?|(?<!voting )rights?|options?|debt|certificates?|escrow)\b"
    r"|partner(?:ship)?s?\s+interests?",
    re.I,
)
_PREFERRED_RE = re.compile(r"prefer(?:red|ence)", re.I)
# "(Note 15)" after a class's name points at a footnote; the class is still a class.
_FOOTNOTE_RE = re.compile(r"\(\s*notes?\s+\d[\d,\s&]*(?:and\s+\d+\s*)?\)", re.I)
# A depositary share stands for some number of ordinary ones, so its count cannot be added.
_DEPOSITARY_RE = re.compile(r"depositar|\bAD[SR]s?\b", re.I)
# ...and this is the one US investors buy of a foreign company. A bank's own depositary shares
# stand for its preferred stock.
_AMERICAN_DEPOSITARY_RE = re.compile(r"american\s*deposit|\bAD[SR]s?\b", re.I)
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_CLASS_LETTER_RE = re.compile(r"\b(?:class|series)\s+([A-Z])(?:[- ]?(\d))?\b", re.I)
# An R1.htm is ~60 KB; the cover table is its first 10-50 KB.
_MAX_TABLE_CHARS = 1_000_000


class _TableReader(HTMLParser):
    """The rows of one ``<table class="report">``: header cells, and (definition, label, cells)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.headers: List[List[str]] = []
        self.rows: List[Tuple[str, str, List[str]]] = []
        self._head: List[str] = []
        self._cells: List[str] = []
        self._definition = ""
        self._label = ""
        self._cell: Optional[str] = None  # "title" | "head" | "label" | "value" | "skip"
        self._text: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        values = {k: v or "" for k, v in attrs}
        kinds = values.get("class", "").split()
        if tag == "tr":
            self._head, self._cells, self._definition, self._label = [], [], "", ""
        elif tag == "th":
            self._cell, self._text = ("title" if "tl" in kinds else "head"), []
        elif tag == "td":
            # `fn` is a footnote mark beside a figure, never the figure.
            self._cell = "label" if "pl" in kinds else "skip" if "fn" in kinds else "value"
            self._text = []
        elif tag == "a" and self._cell == "label" and not self._definition:
            found = _DEFINITION_RE.search(values.get("onclick", ""))
            self._definition = found.group(1) if found else ""
        elif tag in ("br", "div", "sup"):
            self._text.append(" ")

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._cell is not None:
            text = " ".join("".join(self._text).split())
            if self._cell == "title":
                self.title = text
            elif self._cell == "head":
                self._head.append(text)
            elif self._cell == "label":
                self._label = text
            elif self._cell == "value":
                self._cells.append(text)
            self._cell = None
        elif tag == "tr":
            if self._head:
                self.headers.append(self._head)
            if self._label or self._cells:
                self.rows.append((self._definition, self._label, self._cells))


@dataclass
class _Block:
    """What the page says under one heading (or under none: axis "")."""

    axis: str
    label: str
    text: str  # the label and the member's own name, for the word checks
    shares: Optional[float] = None
    readable: bool = True
    as_of: Optional[date] = None
    symbols: Tuple[str, ...] = ()
    titles: Tuple[str, ...] = ()  # what the listed security is called ("Class A common stock, …")


def _cell_date(text: str) -> Optional[date]:
    found = _DATE_RE.search(text)
    if not found or found.group(1) not in _MONTHS:
        return None
    try:
        return date(int(found.group(3)), _MONTHS[found.group(1)], int(found.group(2)))
    except ValueError:
        return None


def _new_block(definition: str, label: str) -> _Block:
    axis, _, member = definition.partition("=")
    name = _CAMEL_RE.sub(" ", member.rpartition("_")[2])
    return _Block(axis=axis, label=label, text=f"{_FOOTNOTE_RE.sub(' ', label)} {name}")


def _read_count(
    cells: Sequence[str], dates: Sequence[Optional[date]], scale: float,
) -> Tuple[Optional[float], Optional[date], bool]:
    """(count, its date, readable) of one row. The same count can be given for two dates: the
    later one is today's. Anything that is not one clear number is unreadable, never a zero."""
    filled = [(i, c) for i, c in enumerate(cells) if c]
    if not filled:
        return None, None, True
    aligned = len(dates) == len(cells)
    found: List[Tuple[Optional[date], float]] = []
    for i, text in filled:
        if not _NUMBER_RE.fullmatch(text):
            return None, None, False
        found.append((dates[i] if aligned else None, float(text.replace(",", "")) * scale))
    if len(found) == 1:
        return found[0][1], found[0][0], True
    if any(day is None for day, _ in found):
        return None, None, False
    day, value = max(found, key=lambda pair: pair[0] or date.min)
    return value, day, True


def parse_cover_page(html: Any) -> Optional[CoverPage]:
    """The share counts on a filing's cover page (SEC's ``R1.htm``), or None when the text is not
    such a page. ``problem`` is set when it is one but its counts cannot be added up."""
    if not isinstance(html, str):
        return None
    start = html.find('class="report"')
    start = html.rfind("<table", 0, start) if start >= 0 else -1
    end = html.find("</table>", start) if start >= 0 else -1
    if start < 0 or end < 0 or end - start > _MAX_TABLE_CHARS:
        return None
    reader = _TableReader()
    reader.feed(html[start:end])
    reader.close()

    scaled = _SCALE_RE.search(" ".join([reader.title, *(" ".join(h) for h in reader.headers)]))
    scale = _SCALES[scaled.group(1).lower()] if scaled else 1.0
    dates: List[Optional[date]] = []
    for head in reader.headers:
        parsed = [_cell_date(c) for c in head]
        if any(parsed):
            dates = parsed

    blocks: List[_Block] = [_new_block("", "")]
    for definition, label, cells in reader.rows:
        if "=" in definition:
            blocks.append(_new_block(definition, label))
        elif definition == _COUNT_CONCEPT:
            value, day, readable = _read_count(cells, dates, scale)
            blocks[-1].shares, blocks[-1].as_of = value, day
            blocks[-1].readable = readable
        elif definition == _SYMBOL_CONCEPT:
            blocks[-1].symbols += tuple(
                c.strip().upper() for c in cells
                if symbol_key(c) and symbol_key(c) not in ("NA", "NONE", "NOTAPPLICABLE")
            )
        elif definition == _TITLE_CONCEPT:
            blocks[-1].titles += tuple(c for c in cells if c.strip())
    return _cover_page(blocks)


def _cover_page(blocks: Sequence[_Block]) -> CoverPage:
    # Tickers first: every block that is not about debt, preferred stock or warrants.
    common = [b for b in blocks if not _NOT_COMMON_RE.search(b.text)]
    symbols = frozenset(symbol_key(s) for b in common for s in b.symbols)
    counted = [
        b for b in blocks
        if (b.axis in _CLASS_AXES or not b.axis) and "|" not in b.label
        and (b.shares or not b.readable)
    ]

    def page(classes: Sequence[CoverClass], problem: Optional[str]) -> CoverPage:
        days = [b.as_of for b in counted if b.as_of is not None]
        return CoverPage(
            tuple(classes), symbols, max(days) if days else None, problem,
            ads=tuple((symbol_key(s), t) for b in blocks for s in b.symbols for t in b.titles
                      if _AMERICAN_DEPOSITARY_RE.search(t)),
            ordinary=_ordinary_shares(counted, common))

    if any(not b.readable for b in counted):
        return page((), "unreadable_count")
    if any(_DEPOSITARY_RE.search(b.text) for b in counted):
        return page((), "depositary_count")
    kept = _without_total_line([b for b in counted if b in common])
    if not kept:
        return page((), "no_count")
    return page([CoverClass(b.label, float(b.shares or 0), _own_ticker(b, kept, common))
                 for b in kept], None)


def _ordinary_shares(counted: Sequence[_Block], common: Sequence[_Block]) -> Optional[float]:
    """Every ordinary share on the page, or None when its lines cannot be added up: one that is not
    a number, a count of preferred stock, or one without a heading beside the classes that is not
    their sum."""
    if any(not b.readable or _PREFERRED_RE.search(b.text) for b in counted):
        return None
    kept = _without_total_line(
        [b for b in counted if b in common and not _DEPOSITARY_RE.search(b.text)])
    if len(kept) > 1 and any(not b.axis for b in kept):
        return None
    return sum(b.shares or 0 for b in kept) or None


def _without_total_line(blocks: List[_Block]) -> List[_Block]:
    """Drop a line that is the sum of all the others: some pages give the total AND its parts."""
    if len(blocks) < 3:
        return blocks
    total = sum(b.shares or 0 for b in blocks)
    for b in blocks:
        rest = total - (b.shares or 0)
        if rest > 0 and abs((b.shares or 0) / rest - 1) <= 1e-6:
            return [other for other in blocks if other is not b]
    return blocks


def _class_letter(text: str) -> Optional[str]:
    found = _CLASS_LETTER_RE.search(text)
    return (found.group(1) + (found.group(2) or "")).upper() if found else None


def _own_ticker(
    block: _Block, counted: Sequence[_Block], common: Sequence[_Block],
) -> Optional[str]:
    """The ticker the page gives this class. It is under the class's own heading, under a second
    one ("NEW YORK STOCK EXCHANGE | Class A") that names the same class, or above every heading
    (`_only_listed_class`). A line that counts shares itself keeps its ticker for them."""
    if block.symbols:
        return block.symbols[0]
    letter = _class_letter(block.text)
    if letter is None or sum(_class_letter(b.text) == letter for b in counted) != 1:
        return None
    for other in common:
        if not other.symbols or any(other is b for b in counted):
            continue
        named = other.label.replace("|", " ") if other.axis else _only_listed_class(other)
        if _class_letter(named) == letter:
            return other.symbols[0]
    return None


def _only_listed_class(company: _Block) -> str:
    """What the page's part about the company itself calls the one security it lists: a company
    with one listed class prints "Class A common stock" and its ticker there, and gives the
    classes only their counts. "" when it lists none or several, or one that is no share of
    common stock (a unit, a depositary share): its ticker is then not a class's."""
    if len(company.symbols) != 1 or len(company.titles) != 1:
        return ""
    title = company.titles[0]
    if _NOT_COMMON_RE.search(title) or _DEPOSITARY_RE.search(title):
        return ""
    return title if len(set(_CLASS_LETTER_RE.findall(title))) == 1 else ""  # one class named


# ── The judgement ──────────────────────────────────────────────────────


def _nearer(count: Any, this: float, other: float) -> bool:
    value = _positive(count)
    return (
        value is not None
        and abs(value / this - 1) <= _ROW_TOLERANCE
        and abs(value - this) < abs(value - other)
    )


@dataclass(frozen=True)
class CountedClass:
    shares: float
    matched: bool  # FMP's count IS this class
    symbol: Optional[str] = None  # its ticker (app spelling), when it is not the row's own


@dataclass(frozen=True)
class WholeCount:
    """Every class of one company, and the count FMP was using when that was judged.

    ``known`` False: a class is missing from FMP's count, but whether it belongs in the value
    cannot be told. Such a cap is left out: `cap` and `shares` answer None.

    ``us_shares``: the count of a foreign company's US shares (`depositary_shares`), one class
    that can be smaller than ``listed``. FMP's figures per share can then be built on the wrong
    count as well, which they never are for a class left out. ``eps_off``: so are the earnings per
    share in its statements.

    ``changed``: the ordinary shares one US share stood for before, and since, where that is no longer what
    the filing says. Then every figure of FMP's can still be of before, one by one, also once its count is
    right: that the two counts agree ends no such verdict (`stands_for`). Which count a row is built on, its
    size tells (`unit`)."""

    listed: float
    classes: Tuple[CountedClass, ...]
    known: bool = True
    us_shares: bool = False
    eps_off: bool = False
    changed: Optional[Tuple[float, float]] = None

    @property
    def total(self) -> float:
        """All the shares, with FMP's own figure for the class it counts."""
        kept = sum(c.shares for c in self.classes if not c.matched)
        return kept + (self.listed if any(c.matched for c in self.classes) else 0.0)

    def own_count(self, count: float) -> float:
        """A share count out of FMP's statements, in this company's US shares. Where the earnings per
        share are off so are these counts, but not in every quarter (RERE: 242M, then 362M for the
        same 242M): one nearer the right count than the wrong one stands. Where what a US share stands
        for has changed there are five kinds, as in `unit`, and its size tells which."""
        if self.changed is not None:
            before, since = self.changed
            old, half = self.total * since / before, self.total / before
            if count > old * _TWICE_APART:
                return count / since
            if count > math.sqrt(old * self.total):
                return count * before / since
            if count > half * _TWICE_APART:
                return count
            return count * (before if count > math.sqrt(half * self.total / since) else since)
        wrong = self.eps_off and (
            (count < math.sqrt(self.listed * self.total)) == (self.listed < self.total))
        return count * self.total / self.listed if wrong else count

    def unit(self, count: Any) -> Optional[float]:
        """Where what a US share stands for has changed: what ``count`` counts, as so many times today's US
        shares. 1.0: those. Else the US shares of before, the ordinary shares, or FMP has divided twice, by the
        number of today or by both. (Not where a real count of an earlier year can be: see `_TWICE_APART`.) None:
        nobody knows, and at every other company."""
        value = _positive(count)
        if self.changed is None or value is None:
            return None
        before, since = self.changed
        most = math.exp(_UNIT_NEAR)
        return next((n for n, above in ((1.0, most), (since / before, most), (since, most), (1 / since, most),
                                        (1 / before, _TWICE_APART))
                     if 1 / most < value / self.total / n < above), None)

    def describes(self, count: Any) -> bool:
        """True when a row built on ``count`` is one FMP left shares out of."""
        if self.changed is not None:
            return self.unit(count) not in (None, 1.0)
        return _nearer(count, self.listed, self.total)

    def already_in(self, count: Any) -> bool:
        """True when a row built on ``count`` has every class in it already."""
        if self.changed is not None:
            return self.unit(count) == 1.0
        return _nearer(count, self.total, self.listed)

    def stands_for(self, count: Any) -> bool:
        """True while this is the answer for a company that FMP counts ``count`` shares of."""
        return self.describes(count) or (self.changed is not None and self.already_in(count))

    def shares(self, count: float) -> Optional[float]:
        """All the shares, for a row whose own count is ``count`` (`describes` it first)."""
        if not self.known:
            return None
        kept = sum(c.shares for c in self.classes if not c.matched)
        return kept + (count if any(c.matched for c in self.classes) else 0.0)

    def cap(
        self, price: float, count: float, price_of: Callable[[str], Optional[float]],
    ) -> Optional[float]:
        """The value of all the shares. A class with its own ticker counts at its own price;
        without that price the value is unknown (None), never one class's price for both."""
        if not self.known:
            return None
        value = 0.0
        matched = sum(c.shares for c in self.classes if c.matched)
        for c in self.classes:
            at = price if c.symbol is None else _positive(price_of(c.symbol))
            if at is None:
                return None
            # The class FMP counts keeps FMP's own figure, which can be newer than the page.
            value += at * (count * c.shares / matched if c.matched else c.shares)
        return value


@dataclass(frozen=True)
class Verdict:
    """What the filing says about FMP's count. ``whole`` None: FMP's figure stands."""

    whole: Optional[WholeCount]
    reason: str


def count_looks_short(listed: Any, statement: Any) -> bool:
    """True when the statement has clearly more shares than FMP's current count."""
    now, filed = _positive(listed), _positive(statement)
    return now is not None and filed is not None and filed / now > SUSPECT_RATIO


def _sides_with(whole: float, listed: float, statement: float, tolerance: float) -> bool:
    """The statement agrees with ``whole``, not with ``listed``."""
    gap = whole - listed
    return (
        gap > 0
        and abs(whole - statement) <= gap * _GAP_SHARE
        and abs(statement / whole - 1) <= tolerance
    )


def judge(
    symbol: str,
    *,
    listed: float,
    statement: float,
    page: Optional[CoverPage],
    form: str = "",
    earlier: Iterable[Tuple[date, float]] = (),
) -> Verdict:
    """Whether the filing's cover page shows that ``listed`` leaves shares out.

    ``earlier``: the company's earlier cover counts, (date, count): every class together when it
    has several. Without them an old count is never repaired, and the reason is
    ``too_few_covers`` when they are all that is missing."""
    if page is None:
        return Verdict(None, "no_cover_page")
    if page.problem:
        return Verdict(None, page.problem)
    if symbol_key(symbol) not in page.symbols:
        # A preferred share, a note or a warrant of the same company: its cap is another matter.
        return Verdict(None, "symbol_not_on_cover")
    if len(page.classes) == 1:
        return _judge_old_count(listed, statement, page, form, earlier)
    verdict = _judge_classes(symbol, listed, statement, page)
    if verdict.reason != "no_class_matches":
        return verdict
    return _judge_old_classes(symbol, listed, statement, page, form, earlier) or verdict


def _judge_classes(symbol: str, listed: float, statement: float, page: CoverPage) -> Verdict:
    classes = page.classes
    total = sum(c.shares for c in classes)
    with_ticker = [i for i, c in enumerate(classes) if c.symbol]
    choices: List[Tuple[int, ...]] = [(i,) for i in range(len(classes))]
    if 1 < len(with_ticker) < len(classes):
        choices.append(tuple(with_ticker))

    found: List[Tuple[float, Tuple[int, ...]]] = []
    for picked in choices:
        counted = sum(classes[i].shares for i in picked)
        gap = total - counted
        off = abs(listed / counted - 1)
        if gap > 0 and off <= min(_CLASS_TOLERANCE, gap / counted * _GAP_SHARE):
            found.append((off, picked))
    if not found:
        every_class = abs(listed / total - 1) <= _CLASS_TOLERANCE
        return Verdict(None, "all_classes_counted" if every_class else "no_class_matches")
    found.sort(key=lambda pair: pair[0])
    picked = found[0][1]
    if len(found) > 1:
        # Two classes of nearly the same size: only the row's own ticker can tell them apart.
        own = [p for _, p in found if len(p) == 1
               and symbol_key(classes[p[0]].symbol) == symbol_key(symbol)]
        if len(own) != 1:
            return Verdict(None, "two_classes_match")
        picked = own[0]

    whole = WholeCount(listed=listed, classes=tuple(
        CountedClass(shares=c.shares, matched=i in picked, symbol=_other_ticker(c, symbol))
        for i, c in enumerate(classes)
    ))
    gap = whole.total - listed
    # The statement can be another class's own count (an Up-C, when FMP counts the votes-only
    # class): then it says nothing for the sum.
    alone = min(abs(c.shares - statement) for c in classes)
    if (abs(whole.total - statement) < alone
            and _sides_with(whole.total, listed, statement, _STATEMENT_TOLERANCE)):
        return Verdict(whole, "class_left_out")
    if statement - listed <= gap * _GAP_SHARE:
        return Verdict(None, "statement_sides_with_fmp")
    if gap / listed < _UNCLEAR_MIN_GAP:
        return Verdict(None, "gap_too_small")
    return Verdict(replace(whole, known=False), "unclear")


def _judge_old_count(
    listed: float, statement: float, page: CoverPage, form: str,
    earlier: Iterable[Tuple[date, float]],
) -> Verdict:
    filed = page.classes[0].shares
    if filed / listed <= _OLD_COUNT_MIN:
        return Verdict(None, "cover_agrees")
    if form not in _DOMESTIC_FORMS:
        return Verdict(None, "foreign_cover")  # often a year old, and counts treasury shares
    if filed / listed >= _OLD_COUNT_MAX:
        return Verdict(None, "gap_too_large")
    if page.as_of is None:
        return Verdict(None, "cover_undated")
    if not _sides_with(filed, listed, statement, _OLD_COUNT_STATEMENT_TOLERANCE):
        return Verdict(None, "statement_disagrees")
    past = _covers_before(page.as_of, earlier)
    if len(past) < _OLD_COUNT_MIN_FILINGS:
        return Verdict(None, "too_few_covers")
    if any(n <= listed for _, n in past) or filed < past[0][1] * _OLD_COUNT_RISE:
        # Flat or falling: FMP may know of a buyback the newest filing does not.
        return Verdict(None, "count_not_rising")
    whole = WholeCount(listed=listed, classes=(CountedClass(shares=filed, matched=False),))
    return Verdict(whole, "old_count")


def _judge_old_classes(
    symbol: str, listed: float, statement: float, page: CoverPage, form: str,
    earlier: Iterable[Tuple[date, float]],
) -> Optional[Verdict]:
    """An old count of a company with several classes, when ``listed`` is none of them. None when
    that is not shown: FMP's figure stands.

    The case it was written for (2026-12-28): FMP on 298M shares, the newest page 411M class A and
    19M class B, the statement on 411M. A year before, all classes together were 298M, and every
    filing since has had more."""
    if form not in _DOMESTIC_FORMS or page.as_of is None:
        return None
    for kept in _counted_in_statement(symbol, statement, page.classes):
        filed = sum(c.shares for c in kept)
        if (_OLD_COUNT_MIN < filed / listed < _OLD_COUNT_MAX
                and _sides_with(filed, listed, statement, _OLD_COUNT_STATEMENT_TOLERANCE)):
            break
    else:
        return None
    past = _covers_before(page.as_of, earlier)
    if len(past) < _OLD_COUNT_MIN_FILINGS:
        return Verdict(None, "too_few_covers")
    total = sum(c.shares for c in page.classes)
    if any(n <= listed for _, n in past) or total < past[0][1] * _OLD_COUNT_RISE:
        return None
    # The covers before are every class together. A large class that is left out would hide that
    # the kept one stood at FMP's count a few months ago, so what it has TODAY is taken off:
    # shares that changed into the kept class since then were the company's already.
    left_out = total - filed
    if any(n - left_out <= listed for _, n in past[-_OLD_COUNT_MIN_FILINGS:]):
        return None
    return Verdict(WholeCount(listed=listed, classes=tuple(
        CountedClass(shares=c.shares, matched=False, symbol=_other_ticker(c, symbol))
        for c in kept)), "old_count")


def _counted_in_statement(
    symbol: str, statement: float, classes: Tuple[CoverClass, ...],
) -> List[Tuple[CoverClass, ...]]:
    """Which classes the statement's figure can be a count of, the likelier answer first: all of
    them, or the listed one alone when the others only vote. A figure above the listed class's
    newest count holds more than that class."""
    own = tuple(c for c in classes if symbol_key(c.symbol) == symbol_key(symbol))
    if len(own) != 1:
        return [classes]
    return [own, classes] if statement <= own[0].shares else [classes, own]


def _covers_before(
    as_of: date, earlier: Iterable[Tuple[date, float]],
) -> List[Tuple[date, float]]:
    """The cover counts of the year before ``as_of``, oldest first."""
    since = as_of - OLD_COUNT_WINDOW
    return sorted((day, n) for day, n in earlier if since <= day < as_of)


def _other_ticker(c: CoverClass, symbol: str) -> Optional[str]:
    """A class's own ticker (app spelling), when it is not the row's."""
    return (app_symbol(c.symbol)
            if c.symbol and symbol_key(c.symbol) != symbol_key(symbol) else None)


def cover_is_recent(page: CoverPage, today: date) -> bool:
    """False for a page too old to speak for a one-class company's count today."""
    return page.as_of is not None and today - page.as_of <= _OLD_COUNT_PAGE_MAX_AGE


# ── Rows ───────────────────────────────────────────────────────────────

_CAP_KEYS = ("marketCap", "mktCap")
# FMP's trailing-twelve-month rows. P/E, P/B, the earnings yield and the dividend yield are
# built per share there (checked on 13 companies' rows, 2026-12-25), so they are right already:
# all but those of a foreign company (`_per_share_moves`).
_CAP_MULTIPLES = (
    "priceToSalesRatio", "priceToFreeCashFlowRatio", "priceToFreeCashFlowsRatio",
    "priceToOperatingCashFlowRatio", "marketCap",
)
_CAP_YIELDS = ("freeCashFlowYield", "debtToMarketCap")
_EV_VALUE = "enterpriseValue"
_EV_MULTIPLES = (
    "enterpriseValueMultiple", "evToSales", "evToEBITDA", "evToFreeCashFlow",
    "evToOperatingCashFlow", "enterpriseValueOverEBITDA",
)
#: Each multiple of a figure per share with that figure, and what moves with it.
_PER_SHARE = (
    ("shareholdersEquityPerShare", ("priceToBookRatio", "priceToFairValue")),
    ("operatingCashFlowPerShare", ("priceToOperatingCashFlowRatio",)),
    ("netIncomePerShare", (
        "priceToEarningsRatio", "priceToEarningsDilutedRatio", "priceToEarningsGrowthRatio",
        "priceToEarningsDilutedGrowthRatio", "forwardPriceToEarningsGrowthRatio",
    )),
)

#: A company's price at home can be well above its US one (BeOne's in Shanghai: a fifth), but a cap
#: this many times off is in another currency (Infosys files in dollars, and its row is in rupees).
_OTHER_MONEY = 2.0
#: Two caps this far apart (a logarithm: one is 1.57 times the other) are told from each other by a rough
#: exchange rate. It may be off by a third of the way between them, so that one twice as wrong still
#: names neither.
_TOLD_APART = 0.45
#: How far outside both caps a row in another currency is still put right by the rough rate itself: one in
#: Hong Kong dollars, read as yuan, is 1.18 times too high.
_RATE_REACH = 1.3
#: How far an exchange rate can have moved since the table of rough ones was written (a logarithm): half
#: the way from a yuan to a Hong Kong dollar, which is the nearest thing to take it for.
_RATE_DRIFT = 0.08
#: Two prices of one share this close are the same cap over the same shares: one count is today's and
#: the other a quarter's average, so they are never quite equal.
_SAME_SHARES = 0.10


def _sent_cap(row: Any) -> Optional[float]:
    """The cap FMP sent in a quote or profile row, repaired since or not."""
    if not isinstance(row, Mapping):
        return None
    caps = (_positive(row.get(k)) for k in (WHOLE_KEY, *_CAP_KEYS))
    return next((cap for cap in caps if cap is not None), None)


def row_count(row: Any) -> Optional[float]:
    """The count FMP built a quote or profile row's cap on: cap ÷ price, as FMP sent them."""
    cap = _sent_cap(row)
    price = _positive(row.get("price")) if cap is not None else None
    return _positive(cap / price) if cap is not None and price is not None else None


def newest_statement(rows: Any) -> Tuple[Optional[float], Optional[date], Any]:
    """(average basic share count, period end, CIK) of the newest income statement in ``rows``.
    An older row never stands in for a newest one without a count: it is not today's company."""
    newest: Tuple[Optional[date], Mapping[str, Any]] = (None, {})
    for row in rows if isinstance(rows, (list, tuple)) else ():
        end = iso_day(row.get("date")) if isinstance(row, Mapping) else None
        if end is not None and (newest[0] is None or end > newest[0]):
            newest = (end, row)
    return _positive(newest[1].get("weightedAverageShsOut")), newest[0], newest[1].get("cik")


def statement_count_from_ttm(ratios: Any, key_metrics: Any) -> Optional[float]:
    """The statement's average count, read out of FMP's own trailing-year rows: the cap over
    (price to sales × sales per share). For a reader that holds no quarterly statement."""
    if not isinstance(ratios, Mapping) or not isinstance(key_metrics, Mapping):
        return None
    cap = _positive(key_metrics.get("marketCap"))
    for multiple, per_share in (
        ("priceToSalesRatioTTM", "revenuePerShareTTM"),
        ("priceToFreeCashFlowRatioTTM", "freeCashFlowPerShareTTM"),
        ("priceToOperatingCashFlowRatioTTM", "operatingCashFlowPerShareTTM"),
    ):
        ratio, share = _finite(ratios.get(multiple)), _finite(ratios.get(per_share))
        if cap is not None and ratio and share:
            return _positive(cap / (ratio * share))
    return None


def whole_quote_row(
    row: Any, whole: Optional[WholeCount], price_of: Callable[[str], Optional[float]],
) -> Any:
    """``row`` with the whole company's cap, as a copy; the same object when FMP's cap stands.
    The cap is None when it cannot be known: a class nobody can place, a class with its own ticker
    and no price for it, or a row without a price, which cannot show the count it was built on."""
    sent = _sent_cap(row)
    if whole is None or sent is None or WHOLE_KEY in row:
        return row
    count = row_count(row)
    if count is not None and not whole.describes(count):
        return row
    cap = whole.cap(float(row["price"]), count, price_of) if count is not None else None
    out: Dict[str, Any] = {**row, **{key: cap for key in _CAP_KEYS if key in row}}
    out[WHOLE_KEY] = sent
    out[WHOLE_SHARES_KEY] = whole.shares(count) if cap is not None and count is not None else None
    return out


def least_cap(row: Mapping[str, Any]) -> Any:
    """``row``'s cap for a size floor. One that is left out still has FMP's figure as its least:
    a class can only add to it."""
    caps = (row.get(key) for key in (*_CAP_KEYS, WHOLE_KEY))
    return next((cap for cap in caps if cap is not None), None)


def as_sent(row: Any) -> Any:
    """``row`` as FMP sent it: the original cap back in place, this module's keys gone."""
    if not isinstance(row, Mapping) or WHOLE_KEY not in row:
        return row
    out = without_marks(row)
    out.update({key: row[WHOLE_KEY] for key in _CAP_KEYS if key in out})
    return out


def with_cap_of(row: Any, repaired: Any) -> Any:
    """``row`` with the cap of ``repaired``, another row of the same company, as a copy: for a
    cached row, which has no price of its own to judge its cap by. The same object when
    ``repaired`` was not repaired."""
    if not row or not isinstance(row, Mapping) or not isinstance(repaired, Mapping) \
            or WHOLE_KEY not in repaired:
        return row  # an empty row is a failed read, and must keep looking like one
    cap = next((repaired[k] for k in _CAP_KEYS if k in repaired), None)
    sent = _sent_cap(row)
    return {**row, **{key: cap for key in _CAP_KEYS if key in row},
            WHOLE_KEY: sent, WHOLE_SHARES_KEY: repaired.get(WHOLE_SHARES_KEY)}


def shares_beside_cap(row: Any, reported: Any) -> Any:
    """The share count to show beside ``row``'s cap: every class for a repaired row (None when
    its cap is left out), else ``reported``."""
    if isinstance(row, Mapping) and WHOLE_KEY in row:
        return row.get(WHOLE_SHARES_KEY)
    return reported


def without_marks(row: Any) -> Any:
    """``row`` without this module's own keys, for a reader outside the backend."""
    if not isinstance(row, Mapping) or WHOLE_KEY not in row:
        return row
    return {k: v for k, v in row.items() if k not in (WHOLE_KEY, WHOLE_SHARES_KEY)}


def _spellings(names: Iterable[str]) -> Tuple[str, ...]:
    return tuple(n for name in names for n in (f"{name}TTM", name))


def whole_ttm_rows(
    ratios: Any, key_metrics: Any, factor: Optional[float],
    *, moves: Optional[Mapping[str, Optional[float]]] = None, cap: Optional[float] = None,
) -> Tuple[Any, Any]:
    """FMP's ratios-ttm and key-metrics-ttm rows on the whole company's cap, as copies.

    ``factor``: the whole cap over the one FMP sent for the same row, or None when the whole cap
    is unknown; every figure built on the cap is then left out. Both rows are restated together,
    so a reader that divides one by the other (the currency rate) reads what it did before.
    ``moves``: figures with a factor of their own (`_per_share_moves`). ``cap``: the one both rows rest
    on, where the key-metrics row is not there to say it (`_row_cap`)."""
    moves = moves or {}
    if factor == 1.0 and all(move == 1.0 for move in moves.values()):
        return ratios, key_metrics
    metrics = key_metrics if isinstance(key_metrics, Mapping) else {}
    cap = _positive(metrics.get("marketCap")) or cap
    added = cap * (factor - 1.0) if cap is not None and factor is not None else None

    def enterprise_value(row: Any) -> Optional[float]:
        values = (_finite(row.get(k)) for k in _spellings((_EV_VALUE,))) \
            if isinstance(row, Mapping) else ()
        return next((v for v in values if v is not None), None)

    out: List[Any] = []
    for row in (ratios, key_metrics):
        if not isinstance(row, Mapping):
            out.append(row)
            continue
        new = dict(row)
        for key in _spellings(_CAP_MULTIPLES):
            value = _finite(new.get(key))
            if value is not None:
                new[key] = value * factor if factor is not None else None
        for key in _spellings(_CAP_YIELDS):
            value = _finite(new.get(key))
            if value is not None:
                new[key] = value / factor if factor is not None else None
        for name, move in moves.items():
            for key in _spellings((name,)):
                value = _finite(row.get(key))
                if value is not None:
                    new[key] = value * move if move is not None else None
        ev = enterprise_value(row)
        if ev is None:
            ev = enterprise_value(key_metrics if row is ratios else ratios)
        grown = (ev + added) / ev if ev and added is not None else None
        for key in _spellings((_EV_VALUE, *_EV_MULTIPLES)):
            value = _finite(new.get(key))
            if value is not None:
                new[key] = value * grown if grown is not None else None
        out.append(new)
    return out[0], out[1]


def _apart(a: float, b: float) -> float:
    return abs(math.log(a / b))


def _price_inside(ratios: Any, multiple: str, figure: str) -> Optional[float]:
    """The price FMP divided in one multiple of its trailing row: the multiple times that row's own
    figure per share. A loss gives it as well."""
    if not isinstance(ratios, Mapping):
        return None
    ratio, per_share = (_finite(ratios.get(f"{name}TTM")) for name in (multiple, figure))
    return _positive(ratio * per_share) if ratio is not None and per_share is not None else None


def _row_cap(ratios: Any, key_metrics: Any, listed: Optional[float]) -> Optional[float]:
    """The cap both of FMP's trailing rows rest on. Without the key-metrics row the P/B has it: there FMP
    divides the cap by its own count of US shares (``listed``), to the last digit in the rows seen."""
    cap = _positive(key_metrics.get("marketCap")) if isinstance(key_metrics, Mapping) else None
    if cap is None and listed is not None:
        price = _price_inside(ratios, "priceToBookRatio", "shareholdersEquityPerShare")
        cap = price * listed if price is not None else None
    return cap


def _newer_rate(ratios: Any, profile: Any, rate: Optional[float]) -> Optional[float]:
    """The rough ``rate`` put right by FMP's own P/E. That is a price in the statements' currency over the
    earnings per share, so over the price in the profile it is the exchange rate of the row's own day. Only
    where it is near the rough one: the earnings can be about another share than the US one."""
    here = _positive(profile.get("price")) if isinstance(profile, Mapping) else None
    there = _price_inside(ratios, "priceToEarningsRatio", "netIncomePerShare")
    if rate is None or rate == 1.0 or here is None or there is None:
        return rate
    return there / here if _apart(there / here, rate) <= _RATE_DRIFT else rate


def _us_share_factor(
    whole: WholeCount, own: Optional[float], sent: Optional[float], right: Optional[float],
    rate: Optional[float], same_money: bool,
) -> Optional[float]:
    """What the cap in FMP's trailing rows of a foreign company is multiplied by to be the right one.
    None when nobody knows it: the multiples are left out then.

    FMP takes those rows from the company's listing at home where it has one, else from the profile
    (2027-01-01). What it has wrong tells which cap to expect there:

    * How many ordinary shares make a US one. A listing at home knows nothing of US shares, so the row is
      right: Sumitomo Mitsui's is the price in Tokyo times the shares there.
    * A count converted twice. No such company trades at home: the row follows the profile.
    * Shares left out. That tells nothing. BeOne's are missing in Shanghai too, Hesai's are not in Hong
      Kong, and FMP can leave a cap from there in Hong Kong dollars (Alibaba's of 2026-10-09 is HK$107.00
      times a whole number of shares). Such a row has to be measured.

    ``own`` is the row's cap, and ``rate`` about how many units of its currency make one of the price's:
    1.0 when they are the same, None when not known. They tell which of the two caps the row rests on, if
    those are far enough apart for so rough a rate."""
    if sent is None or right is None:
        return None
    follows, apart = right / sent, _apart(sent, right)
    left_out = whole.total > whole.listed and not whole.eps_off
    factor = None if left_out else follows if whole.eps_off else 1.0

    def within(cap: float, times: float) -> bool:
        return min(sent, right) / times < cap < max(sent, right) * times

    if own is None:
        return factor
    if rate is None and same_money and not whole.eps_off and within(own, _OTHER_MONEY):
        rate = 1.0                              # no currency is named, and a cap this size is in the price's
    if rate == 1.0:
        factor = right / own if within(own, _OTHER_MONEY) else None
    elif rate is not None:
        about, told = own / rate, left_out or apart >= _TOLD_APART
        if told and _apart(about, sent) < apart / 3:
            factor = follows
        elif told and _apart(about, right) < apart / 3:
            factor = 1.0
        elif left_out and within(about, _RATE_REACH):
            factor = right / about
        elif not within(about, _OTHER_MONEY):
            factor = None
    return 1.0 if factor is not None and abs(factor - 1) <= _ROW_TOLERANCE else factor


def _one_cap(ratios: Any, key_metrics: Any, own: float) -> bool:
    """Whether both trailing rows rest on ``own``, the cap in the key-metrics row. They say it twice: the price
    to free cash flow times the yield of it, and the price to sales times the sales, which are the enterprise
    value over its multiple. Both make one cap to the last digit in FMP's rows: 115 yearly pairs of 23 companies
    and the trailing one of Lufax. One that says otherwise is enough, and so is none that says anything: 0 is a
    figure FMP does not have."""
    if not ratios or not isinstance(ratios, Mapping):
        return True                                 # its read failed: nothing to restate
    cash, sales = (_finite(ratios.get(k)) for k in ("priceToFreeCashFlowRatioTTM", "priceToSalesRatioTTM"))
    yielded, value, multiple = (_finite(key_metrics.get(k)) for k in (
        "freeCashFlowYieldTTM", "enterpriseValueTTM", "evToSalesTTM"))
    said = [cash * yielded] if cash and yielded else []
    if sales and value and multiple:
        said.append(sales * value / multiple / own)
    return bool(said) and all(times > 0 and _apart(times, 1.0) < _RATE_DRIFT for times in said)


def _factor_after_change(
    whole: WholeCount, ratios: Any, key_metrics: Any, right: Optional[float], rate: Optional[float],
) -> Optional[float]:
    """`_us_share_factor` of a company with ``whole.changed``. Nothing tells beforehand what its two trailing
    rows rest on: FMP can put them right before its profile or after it, and Lufax trades in Hong Kong as
    well. So the cap in the key-metrics row is measured: the count it is built on is one of `WholeCount.unit`.
    A little further off than the table of rates can be, it is in Hong Kong dollars or of another day, and the
    rough rate itself puts it right.

    None: where it is near no such count, where there is none (the price in the P/B is the same on each), and
    where the two rows do not rest on one cap, or nobody can tell (`_one_cap`)."""
    own = _row_cap(None, key_metrics, None)
    if own is None or right is None or rate is None or not _one_cap(ratios, key_metrics, own):
        return None
    times = own / rate / right
    unit = whole.unit(times * whole.total)
    return None if unit is None else 1 / (unit if _apart(times, unit) < _RATE_DRIFT else times)


def _per_share_moves(
    whole: WholeCount, ratios: Any, factor: Optional[float],
) -> Dict[str, Optional[float]]:
    """What each multiple of a figure per share is multiplied by, for a foreign company. None, when the
    cap is not known: it is left out then.

    FMP divides the cap by its own count of US shares, and the book value by the statement's. Where only
    one of the two is wrong, so is the multiple: BeOne's P/B was a price on 80M shares over a book value
    on 114M. The cap moves it, and so does the one count over the other. A P/E stays with the earnings
    per share shown beside it, off or not (``eps_off``)."""
    # The price on the statement's own count. P/OCF does not give it: that one is on FMP's count.
    each = _price_inside(ratios, "priceToSalesRatio", "revenuePerShare") or _price_inside(
        ratios, "priceToFreeCashFlowRatio", "freeCashFlowPerShare")
    if each is None and factor is not None:
        return {}
    moves: Dict[str, Optional[float]] = {}
    for figure, multiples in _PER_SHARE:
        price = _price_inside(ratios, multiples[0], figure)
        earnings = figure == "netIncomePerShare"
        if price is None or (earnings and whole.eps_off):
            continue
        move = factor
        if factor is not None and each is not None:
            counts = each / price               # FMP's count over the statement's
            move = factor if abs(counts - 1) <= _SAME_SHARES else factor * counts
        moves.update(dict.fromkeys(multiples, move))
        if earnings:
            moves["earningsYield"] = 1 / move if move is not None else None
    return moves


def whole_company_rows(
    whole: Optional[WholeCount],
    price_of: Callable[[str], Optional[float]],
    *,
    profile: Any,
    ratios: Any = None,
    key_metrics: Any = None,
    same_money: bool = True,
    rate: Optional[float] = None,
) -> Tuple[Any, Any, Any]:
    """One company's profile (or quote), ratios-ttm and key-metrics-ttm rows on the whole
    company's cap. They are restated together: a multiple and the cap beside it must be about the
    same shares, and `market_cap_currency` divides one row's cap by the other's.

    The trailing-year rows carry a cap of their own, and its own count says whether FMP left the class
    out there too. Only in the price's currency: one that is not in it (``same_money`` False) belongs to
    a foreign company, and its rows can rest on a listing at home (`_us_share_factor`, which is what
    ``rate`` is for). With no profile to go by (its read failed) their figures are left out."""
    if whole is None:
        return profile, ratios, key_metrics
    row = whole_quote_row(profile, whole, price_of)
    if whole.us_shares or not same_money:
        right = _positive(next((row[k] for k in _CAP_KEYS if k in row), None)) if row else None
        now = _newer_rate(ratios, profile, rate)
        if whole.changed is not None:
            own = _row_cap(None, key_metrics, None)
            factor = _factor_after_change(whole, ratios, key_metrics, right, now)
        else:
            own = _row_cap(ratios, key_metrics, row_count(profile))
            factor = _us_share_factor(whole, own, _sent_cap(profile), right, now, same_money)
        return (row, *whole_ttm_rows(ratios, key_metrics, factor, cap=own,
                                     moves=_per_share_moves(whole, ratios, factor)))
    price = _positive(profile.get("price")) if isinstance(profile, Mapping) else None
    metrics = key_metrics if isinstance(key_metrics, Mapping) else {}
    own_cap = _positive(metrics.get("marketCap"))
    own_count = own_cap / price if own_cap is not None and price is not None else None

    factor: Optional[float] = 1.0
    if own_cap and own_count and price and whole.describes(own_count):
        value = whole.cap(price, own_count, price_of)
        factor = value / own_cap if value is not None else None
    elif not whole.already_in(own_count):
        sent = _sent_cap(profile)
        if sent is None:
            factor = None
        elif WHOLE_KEY in row:
            value = _positive(next((row[k] for k in _CAP_KEYS if k in row), None))
            factor = value / sent if value is not None else None
    return (row, *whole_ttm_rows(ratios, key_metrics, factor))
