"""
Finding a company by the name people TYPE, in the list the server already holds.

Why (whole-app check, 2026-12-27): "coca cola", "mcdonalds", "jp morgan", "facebook" and
"tsmc" found nothing at all, "google" found one obscure fund, "nasdaq" ten funds without QQQ,
"bitcoin" ten funds without the coin. FMP's `search-name` compares the text letter by letter
("coca cola" is not in "Coca-Cola"), knows no everyday name, and answers in no useful order
("micr" → MicroAlgo, MicroVision, then Microsoft). Three things close that, with NO extra FMP
call:

  • NAMES. `price_service` keeps every US company and ETF above $50M in memory (Home's sweep).
    A name and the typed text are folded the same way — lower case, no accents, apostrophes,
    punctuation or spaces — and the text must begin where a WORD of the name begins: "disney"
    finds The Walt Disney Company, "isney" nothing.
  • EVERYDAY NAMES. A short table for what no registered name contains: Google, TSMC.
  • ORDER. The exact ticker, its share classes, the company named exactly that, an everyday
    name, then every other match with the bigger market value first (`arrange`).

What this finds is only a CANDIDATE: the search endpoint sends it through the same classifier
and listing rules as FMP's rows (`stock_search_service`), so nothing hidden there comes back.
The market value orders rows and is never shown. With no list in memory (the first seconds after
a deploy) FMP's rows are ordered by the text alone, and search still answers.
"""

from __future__ import annotations

import logging
import math
import re
import time
import unicodedata
from typing import Any, Dict, FrozenSet, List, NamedTuple, Optional, Sequence, Tuple

from app.schemas.stock import StockSearchResult
from app.services import price_service
from app.services.crypto_names import CRYPTO_NAMES
from app.services.stock_search_service import _issuer_key

logger = logging.getLogger(__name__)


# ── Everyday names ────────────────────────────────────────────────────────────
# ONLY names no part of the registered name answers ("Alphabet Inc." never says Google); one FMP
# spells out needs no entry. A company is given by its REGISTERED NAME, never by its ticker:
# tickers change (BK → BNY, SQ → XYZ) and are handed on (PARA is a software company now), so a
# ticker could one day answer "youtube" with a stranger. A name that no listing carries any more
# answers nothing, and the log says which (`_report_lost_names`).
EVERYDAY_COMPANIES: Dict[str, Tuple[str, ...]] = {
    "google": ("Alphabet Inc.",),
    "youtube": ("Alphabet Inc.",),
    "facebook": ("Meta Platforms, Inc.",),
    "instagram": ("Meta Platforms, Inc.",),
    "whatsapp": ("Meta Platforms, Inc.",),
    "tsmc": ("Taiwan Semiconductor Manufacturing Company Limited",),
    "spacex": ("Space Exploration Technologies Corp.",),
    "starlink": ("Space Exploration Technologies Corp.",),
    "square": ("Block, Inc.",),
    "cash app": ("Block, Inc.",),
    "venmo": ("PayPal Holdings, Inc.",),
    "microstrategy": ("Strategy Inc",),
    "snapchat": ("Snap Inc.",),
    "coke": ("The Coca-Cola Company",),
    "budweiser": ("Anheuser-Busch InBev SA/NV",),
    "kfc": ("Yum! Brands, Inc.",),
    "taco bell": ("Yum! Brands, Inc.",),
    "burger king": ("Restaurant Brands International Inc.",),
    "instacart": ("Maplebear Inc.",),
    "p&g": ("The Procter & Gamble Company",),
    "proctor & gamble": ("The Procter & Gamble Company",),
    "j&j": ("Johnson & Johnson",),
    "att": ("AT&T Inc.",),
    "general electric": ("GE Aerospace", "GE Vernova Inc.", "GE HealthCare Technologies Inc."),
    "hp": ("HP Inc.", "Hewlett Packard Enterprise Company"),
    "hewlett packard": ("HP Inc.", "Hewlett Packard Enterprise Company"),
    "raytheon": ("RTX Corporation",),
    "john deere": ("Deere & Company",),
    "chrysler": ("Stellantis N.V.",),
    "amex": ("American Express Company",),
    "bofa": ("Bank of America Corporation",),
    "citibank": ("Citigroup Inc.",),
    "us bank": ("U.S. Bancorp",),
    "bny mellon": ("The Bank of New York Mellon Corporation",),
    "united healthcare": ("UnitedHealth Group Incorporated",),
    "anthem": ("Elevance Health, Inc.",),
    "glaxosmithkline": ("GSK plc",),
    "british petroleum": ("BP p.l.c.",),
    "tj maxx": ("The TJX Companies, Inc.",),
    "booking.com": ("Booking Holdings Inc.",),
    "tesla motors": ("Tesla, Inc.",),
    "apple computer": ("Apple Inc.",),
    # Paramount Skydance bought Warner Bros. Discovery in October 2026; the whole is called Skydance.
    "paramount": ("Skydance Corporation",),
    "warner bros": ("Skydance Corporation",),
    "warner bros discovery": ("Skydance Corporation",),
    "warner brothers": ("Skydance Corporation",),
    "under armor": ("Under Armour, Inc.",),
    "pepsi cola": ("PepsiCo, Inc.",),
    "proctor gamble": ("The Procter & Gamble Company",),
    "hr block": ("H&R Block, Inc.",),
    "ups store": ("United Parcel Service, Inc.",),
    "disney plus": ("The Walt Disney Company",),
    "disney world": ("The Walt Disney Company",),
    "prudential insurance": ("Prudential Financial, Inc.",),
    "chase credit card": ("JPMorgan Chase & Co.",),
    # Citi Trends sells clothes and Citizens, Inc. life insurance; "citigroup" is one word.
    "citi card": ("Citigroup Inc.",),
    "citi credit card": ("Citigroup Inc.",),
    "citi app": ("Citigroup Inc.",),
    "citizens app": ("Citizens Financial Group, Inc.",),
    "amazon tv": ("Amazon.com, Inc.",),
    "gm cars": ("General Motors Company",),
    "vans": ("V.F. Corporation",),
}
# Indices and commodities: what people type is the market, what they can open is the fund that
# follows it. Funds go by ticker (it stays, the name does not: SPY became "State Street SPDR …").
EVERYDAY_FUNDS: Dict[str, Tuple[str, ...]] = {
    "s&p 500": ("VOO", "IVV", "SPY"),
    "sp 500": ("VOO", "IVV", "SPY"),
    "spx": ("VOO", "IVV", "SPY"),
    "nasdaq": ("QQQ", "QQQM"),
    "nasdaq 100": ("QQQ", "QQQM"),
    "ndx": ("QQQ", "QQQM"),
    "dow": ("DIA",),
    "dow 30": ("DIA",),
    "dow jones": ("DIA",),
    "djia": ("DIA",),
    "russell 2000": ("IWM",),
    "gold": ("GLD", "IAU"),
    "silver": ("SLV",),
    "oil": ("USO",),
    "crude oil": ("USO",),
    "natural gas": ("UNG",),
}
EVERYDAY_COINS: Dict[str, str] = {
    "ripple": "XRP",
    "binance": "BNB",
    "binance coin": "BNB",
}
# The two coins larger than almost everything listed: they rank by the beginning of their name
# ("bitc"), where any other coin has to be named in full.
_LARGEST_COINS = frozenset({"BTC", "ETH"})


# ── Folding ───────────────────────────────────────────────────────────────────
# Search runs on the single uvicorn worker, on every debounced keystroke, and `q` has no
# length limit of its own: everything below works on a capped string.
_MAX_CHARS = 120
_APOSTROPHE_RE = re.compile("['\u2018\u2019\u02bc`\u00b4]")
# No "\b": Python counts U+02BC as a letter, so a row of them came off one by one, each time through
# the whole list (59 of them: 0.3 s in which the server did nothing else).
_POSSESSIVE_RE = re.compile(_APOSTROPHE_RE.pattern + r"s(?![a-z0-9])", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z0-9]+|&")
# "&" is on a second page of the phone's keyboard, so S&P 500 is typed without it. Alone the table
# answers that; "sp500 growth" has to be read as the names are written.
_SP_500_RE = re.compile(r"\bs ?p ?500\b", re.IGNORECASE)

# Words that begin no search of their own. As the start of a word in the MIDDLE of a name they
# would match everything: "co" every Company, "tr" every Trust, "in" every Inc.
_FILLER_NAME_WORDS = frozenset({
    "&", "the", "of", "for", "in", "to", "by", "inc", "incorporated", "corp", "corporation",
    "co", "company", "companies", "ltd", "limited", "plc", "llc", "lp", "sa", "nv", "ag", "se",
    "class", "common", "stock", "share", "shares", "ordinary", "depositary", "adr", "ads",
    "etf", "etfs", "etn", "etns", "fund", "funds", "trust", "series", "holding", "holdings",
    "group",
})
# Taken off the END of a name to ask "is this company called exactly that?" (Sea Limited →
# "sea"). The single letters are N.V., S.A., P.L.C., S.p.A. and "Class A" taken apart.
# Never "trust" or "fund": Northern Trust is not "northern".
_LEGAL_ENDINGS = (_FILLER_NAME_WORDS - {"the", "trust", "fund", "funds"}) | frozenset("abclnpsv")
# What people add to a name: "apple stock", "gold etf", "s&p 500 index", "tesla share price". The
# text is always tried without them too, and without a share class ("google class c").
_FILLER_TYPED_WORDS = frozenset({
    "&", "a", "an", "the", "stock", "stocks", "share", "shares", "price", "ticker",
    "etf", "etfs", "fund", "funds", "index",
})
# An index is no listing: who asks for one gets the funds that follow it.
_FUND_WORDS = frozenset({"etf", "etfs", "fund", "funds", "index"})
_SHARE_CLASS = "class"
# Tried without ONLY when the whole text finds nothing: "chase bank", "apple company", "google
# inc". Always, "bank of america" would also list everything called America.
_SAID_ALONG = _FILLER_NAME_WORDS | _FILLER_TYPED_WORDS | {"bank", "com"}
# What a business sells, said AFTER its name, and who sells it, as parts of FMP's `industry`: "starbucks
# coffee", "shell oil". Closed. Left out only at the end of a text that found nothing, and only for a
# company in that trade: "ring security" is not Ring Energy, "gap insurance" not The Gap.
_SOLD: Dict[str, Tuple[str, ...]] = {
    word: tuple(trades.split("|"))
    for words, trades in (
        ("store stores shop", "retail|stores|restaurants|home improvement|consumer electronics|apparel|telecom"),
        ("supermarket grocery warehouse", "grocery stores|discount stores|food distribution"),
        ("pharmacy drugstore", "healthcare plans|pharmaceutical|grocery stores|discount stores"),
        ("coffee pizza burgers soup foods donuts restaurant restaurants chicken chocolate",
         "restaurants|food|beverages|farm products|grocery stores"),
        ("beer drink drinks", "beverages|restaurants"),
        ("chips", "semiconductors|packaged foods"),
        ("energy", "beverages|oil & gas|electric|utilities|solar"),
        ("oil gas", "oil & gas|regulated gas"),
        ("wireless phone phones", "telecom|consumer electronics"),
        ("cable tv radio", "telecom|broadcasting|entertainment|consumer electronics"),
        ("music movies news plus",
         "entertainment|broadcasting|publishing|internet content|consumer electronics|specialty retail"),
        ("video", "entertainment|broadcasting|internet content|consumer electronics|specialty retail|software"),
        ("airline airlines", "airlines"),
        ("cruise cruises line lines", "travel services"),
        ("hotel hotels", "lodging|hotel|resorts"),
        ("car cars truck trucks auto parts tires motorcycles bike", "auto - |rental|specialty retail"),
        ("rental", "rental"),
        ("computer computers laptop laptops", "computer hardware|consumer electronics"),
        ("software", "software"),
        ("app", "software|internet content|entertainment|travel services|airlines|financial - |banks|insurance"
                "|retail|stores|restaurants"),
        ("games toys", "gaming|leisure|entertainment"),
        ("shoes sneakers jeans clothing", "apparel|luxury"),
        ("makeup cosmetics toothpaste", "personal products"),
        ("insurance", "insurance|healthcare plans"),
        ("card credit", "credit services|banks|retail|stores|consumer electronics"),
        ("mortgage", "credit services|banks|mortgages"),
        ("security", "security|software"),
        ("elevator elevators", "machinery"),
        ("paint tools furniture", "chemicals|tools|furnishings|specialty retail"),
    )
    for word in words.split()
}
# Not said of the company that is called so: Quantum Corporation makes tape storage, Mission Produce
# sells avocados ("mission foods" are tortillas); "travel app" and "business card" name nobody.
_NOT_WHAT_IT_SELLS = frozenset({"quantum", "mission", "travel", "business"})
# Said beside a coin: "solana coin", "bitcoin crypto", "BTC-USD". Left out to name a coin only.
_SAID_OF_A_COIN = frozenset({
    "coin", "coins", "crypto", "cryptocurrency", "token", "tokens", "usd", "usdt", "com",
})
_SHARE_WORDS = frozenset({"stock", "stocks", "share", "shares"})

#: Below this many letters only the BEGINNING of a name or ticker counts, never a later word
#: or an everyday name: two letters begin some word of a thousand names.
_MIN_LOOSE = 3


def words_of(text: object) -> List[str]:
    """A name or a typed text as folded words: "The Coca-Cola Co." → the, coca, cola, co.

    "and" and "&" become ONE sign that is not a letter. Spelled "sandp", every S&P 500 fund
    would answer "sand" and stand above Sandisk.
    """
    if not isinstance(text, str):
        return []
    text = text[:_MAX_CHARS]
    if not text.isascii():
        text = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
    return ["&" if w == "and" else w for w in _WORD_RE.findall(_APOSTROPHE_RE.sub("", text.lower()))]


def _key(text: str) -> str:
    return "".join(words_of(text))


def _without_the(words: List[str]) -> List[str]:
    return words[1:] if len(words) > 1 and words[0] == "the" else words


_COIN_KEYS: Dict[str, str] = {
    symbol: "".join(_without_the(words_of(name))) for symbol, name in CRYPTO_NAMES.items()
}

# One searchable string per name: a mark, then everything from that point on without spaces.
# "\x01" is the beginning of the name, "\x00" of a later word: "in" of two marks, not a loop.
_NAME_MARK = "\x01"
_WORD_MARK = "\x00"


def _haystack(words: List[str]) -> str:
    # Without "The": a typed "the" is dropped too (`read_text`), and kept here it would make every
    # "The … Company" an answer to "t".
    body = _without_the(words)
    parts = [_NAME_MARK, "".join(body)]
    for i in range(1, len(body)):
        if body[i] not in _FILLER_NAME_WORDS:
            parts += [_WORD_MARK, "".join(body[i:])]
    return "".join(parts)


def _full_name(words: List[str]) -> str:
    """The name without "The" and its legal endings: "The Gap, Inc." → "gap"."""
    body = list(_without_the(words))
    while len(body) > 1 and body[-1] in _LEGAL_ENDINGS:
        body.pop()
    return "".join(body)


# How well a listing answers the text, best first: its ticker, another share class of that company,
# its whole name, an everyday name of it, the beginning of its name or of a word in it, all words
# in any order, and what only the data provider found.
_EXACT, _SIBLING, _NAMED, _EVERYDAY_NAME, _MATCH, _WORDS, _REST = range(7)
#: Up to this one a row answers what was typed; from `_MATCH` on it is a guess.
_LAST_SURE_LEVEL = _EVERYDAY_NAME

# Folded everyday name → what it stands for, in the order shown: a company's folded full name, or
# "$" + the ticker of a fund (a folded name holds no "$", so the two cannot meet).
_FUND = "$"
_EVERYDAY: Dict[str, Tuple[str, ...]] = {
    **{_key(k): tuple(_full_name(words_of(n)) for n in names) for k, names in EVERYDAY_COMPANIES.items()},
    **{_key(k): tuple(_FUND + t for t in tickers) for k, tickers in EVERYDAY_FUNDS.items()},
}
_COIN_HAYSTACKS: Dict[str, str] = {symbol: _haystack(words_of(name)) for symbol, name in CRYPTO_NAMES.items()}
_EVERYDAY_COINS: Dict[str, str] = {
    **{name + "s": symbol for symbol, name in _COIN_KEYS.items() if len(name) > _MIN_LOOSE},  # "bitcoins"
    **{_key(name): symbol for name, symbol in EVERYDAY_COINS.items()},
}


def _by_registered_name() -> Dict[str, Tuple[str, ...]]:
    pairs = [(name, everyday) for everyday, names in EVERYDAY_COMPANIES.items() for name in names]
    pairs += [(CRYPTO_NAMES[symbol], everyday) for everyday, symbol in EVERYDAY_COINS.items()]
    out: Dict[str, Tuple[str, ...]] = {}
    for name, everyday in pairs:
        out[_key(name)] = (*out.get(_key(name), ()), everyday)
    return out


_NAMES_PEOPLE_USE = _by_registered_name()


def everyday_names_of(name: Optional[str]) -> List[str]:
    """What people also call the company or coin of that name: "Alphabet Inc." → google, youtube."""
    return list(_NAMES_PEOPLE_USE.get(_key(name), ()))


class SearchText(NamedTuple):
    """What was typed, in every form a match needs."""

    upper: str                        # as typed, for a ticker
    keys: Tuple[str, ...]             # folded, and again without "stock" / "etf" / "price"
    words: Tuple[str, ...]            # the words that say something, for a match in any order
    everyday: Tuple[str, ...]         # what this IS an everyday name of, in order (`_EVERYDAY`)
    likely: Dict[str, int]            # what it is the BEGINNING of an everyday name of → level
    wants_fund: bool                  # "gold etf": a fund is asked for, not a company or a coin
    coin: str                         # what may name a coin: "solana coin" → solana, "BTC-USD" → btc


def _without_share_class(words: List[str]) -> List[str]:
    """"alphabet class c" → alphabet. The names in memory do not say which class a ticker is."""
    return [
        w for i, w in enumerate(words)
        if w != _SHARE_CLASS and not (i and len(w) == 1 and words[i - 1] == _SHARE_CLASS)
    ]


def read_text(query: str) -> SearchText:
    typed = words_of(_SP_500_RE.sub("s&p 500", (query or "")[:_MAX_CHARS]))
    named = _without_share_class(typed)
    telling = [w for w in named if w not in _FILLER_TYPED_WORDS]
    # "&" says nothing alone but belongs INSIDE a name (S&P, AT&T), so only the words around it go.
    trimmed = [w for w in named if w == "&" or w not in _FILLER_TYPED_WORDS]
    while trimmed and trimmed[0] == "&":
        trimmed.pop(0)
    while trimmed and trimmed[-1] == "&":
        trimmed.pop()
    keys = tuple(dict.fromkeys(k for k in ("".join(typed), "".join(trimmed)) if k))

    coin = "".join(w.removesuffix("usdt").removesuffix("usd") for w in telling if w not in _SAID_OF_A_COIN)
    if any(w in _FUND_WORDS | _SHARE_WORDS for w in typed):
        coin = ""

    likely: Dict[str, int] = {}
    for key in keys:
        if len(key) < _MIN_LOOSE:
            continue
        for name, stands_for in _EVERYDAY.items():
            if name.startswith(key):
                # Half typed it is as good as a name; before that every real name goes first:
                # "star" is Starbucks, "starl" Starlink.
                level = _MATCH if 2 * len(key) > len(name) else _WORDS
                for what in stands_for:
                    likely[what] = min(level, likely.get(what, level))
    return SearchText(
        upper=(query or "").strip().upper()[:_MAX_CHARS],
        keys=keys,
        # Any order, but not from single letters: "s&p" would find every Pan American Silver.
        words=tuple(dict.fromkeys(telling)) if len(typed) > 1 and any(len(w) >= _MIN_LOOSE for w in telling) else (),
        everyday=tuple(dict.fromkeys(what for key in keys for what in _EVERYDAY.get(key, ()))),
        likely=likely,
        wants_fund=len(typed) > 1 and any(w in _FUND_WORDS for w in typed),
        coin=coin,
    )


# ── How well a listing answers the text ───────────────────────────────────────

def _level(text: SearchText, symbol: str, ticker: str, haystack: str, full_name: str, is_fund: bool) -> int:
    if symbol == text.upper:
        return _EXACT
    level = _REST
    for i, key in enumerate(text.keys):
        if ticker == key:
            # "brk.b", "brk b" → BRK-B; "aapl stock" → AAPL.
            level = min(level, _EXACT if i else _SIBLING)
        elif full_name == key:
            level = min(level, _NAMED)
        elif ticker.startswith(key) or _NAME_MARK + key in haystack:
            level = min(level, _MATCH)
        elif len(key) >= _MIN_LOOSE and _WORD_MARK + key in haystack:
            level = min(level, _MATCH)
    if level > _EVERYDAY_NAME and text.everyday and (
        full_name in text.everyday or _FUND + symbol in text.everyday
    ):
        level = _EVERYDAY_NAME
    if level > _MATCH and text.likely:
        level = min(level, text.likely.get(full_name, _REST), text.likely.get(_FUND + symbol, _REST))
    if level > _WORDS and text.words and all(
        ticker == w or _NAME_MARK + w in haystack or _WORD_MARK + w in haystack
        or full_name in _EVERYDAY.get(w, ())  # "meta facebook", "google alphabet"
        for w in text.words
    ):
        level = _WORDS
    if text.wants_fund and not is_fund and level < _WORDS:
        level = _WORDS
    return level


# ── The list in memory ────────────────────────────────────────────────────────

class _Entry(NamedTuple):
    symbol: str
    ticker: str          # folded: "brkb"
    haystack: str
    full_name: str
    size: float
    volume: float
    is_fund: bool
    industry: str        # FMP's, in small letters; "" when it gives none
    row: Dict[str, Any]  # what the endpoint reads, in FMP's search shape


class NameIndex(NamedTuple):
    built_at: float
    entries: Tuple[_Entry, ...]
    by_symbol: Dict[str, _Entry]


# Names do not change by the minute, and the size only orders rows, so the prices' 60 s
# refresh of the list is not followed.
_REBUILD_SECONDS = 900.0
_index: Optional[NameIndex] = None


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 0.0
    return max(float(value), 0.0)


def build_index(universe: Dict[str, Dict[str, Any]], now: float, held: Optional[NameIndex] = None) -> NameIndex:
    """The searchable form of `price_service`'s list. ``held`` is the previous one: a listing
    whose name did not change keeps its folded strings, so only the first build folds them all."""
    before = held.by_symbol if held is not None else {}
    entries: List[_Entry] = []
    for key, raw in universe.items():
        if not isinstance(raw, dict) or not isinstance(key, str):
            continue
        symbol = key.strip().upper()
        name = raw.get("companyName")
        name = name.strip() if isinstance(name, str) else ""
        if not symbol or "." in symbol or not name:
            continue
        known = before.get(symbol)
        if known is not None and known.row["name"] == name:
            ticker, haystack, full_name = known.ticker, known.haystack, known.full_name
        else:
            words = words_of(name)
            ticker, haystack, full_name = _key(symbol), _haystack(words), _full_name(words)
        entries.append(_Entry(
            symbol, ticker, haystack, full_name, _number(raw.get("marketCap")),
            _number(raw.get("avgVolume")) or _number(raw.get("volume")), raw.get("isEtf") is True,
            str(raw.get("industry") or "").lower(),
            {
                "symbol": symbol, "name": name, "currency": "USD",
                "exchange": raw.get("exchange"), "exchangeShortName": raw.get("exchangeShortName"),
                "exchangeFullName": raw.get("exchange"),
                "isEtf": raw.get("isEtf"), "isFund": raw.get("isFund"),
            },
        ))
    return NameIndex(now, tuple(entries), {e.symbol: e for e in entries})


def current_index() -> Optional[NameIndex]:
    """The index, rebuilt at most every 15 min from what is in memory. Never awaits and never
    reads upstream; with nothing in memory the last one is kept, else None. Never raises: a
    fault here costs the names, not the search."""
    global _index
    now = time.time()
    if _index is not None and now - _index.built_at < _REBUILD_SECONDS:
        return _index
    try:
        universe = price_service.peek_universe()
        if universe:
            _index = build_index(universe, now, _index)
            _report_lost_names(_index)
        elif _index is None and _rarely("no list"):
            logger.warning(
                "search_name_index: no company list in memory (normal in the first seconds after a "
                "start) — search answers from FMP alone, without everyday names"
            )
    except Exception as e:  # noqa: BLE001 — see the docstring
        _note_failure("building the name index", "", e)
    return _index


_lost_names: FrozenSet[str] = frozenset()


def _report_lost_names(index: NameIndex) -> None:
    """Say which entries of the everyday tables no listing carries any more. Such a name finds
    nothing, in silence, until somebody types it. Logged when the answer CHANGES."""
    global _lost_names
    held = {e.full_name for e in index.entries} | {_FUND + symbol for symbol in index.by_symbol}
    lost = frozenset(what for stands_for in _EVERYDAY.values() for what in stands_for if what not in held)
    if lost and lost != _lost_names:
        logger.warning(
            "search_name_index: %d everyday name(s) point at no listing in memory (renamed or "
            "delisted? fix EVERYDAY_COMPANIES / EVERYDAY_FUNDS): %s", len(lost), ", ".join(sorted(lost)),
        )
    _lost_names = lost


# ── Finding ───────────────────────────────────────────────────────────────────

#: More than a page: the listing rules drop preferreds and notes AFTER this, and each carries
#: its issuer's own market value (Bank of America alone has a dozen).
CANDIDATES = 80


def find(text: SearchText, index: Optional[NameIndex], limit: int = CANDIDATES) -> List[Dict[str, Any]]:
    """The listings in memory that answer the text, best first, as FMP-shaped search rows.
    Never raises (`_note_failure`)."""
    if index is None or not text.keys:
        return []  # nothing in memory, or a text without one letter or digit ("苹果", "%")
    try:
        hits = _hits(text, index)
        if not hits:
            hits = _said_shorter(text.upper, index)
        if not hits:
            hits = _without_what_it_sells(text.upper, index)
        return [e.row for e in hits[:limit]]
    except Exception as e:  # noqa: BLE001 — FMP's rows still answer
        _note_failure("finding by name", text.upper, e)
        return []


def _said_shorter(query: str, index: NameIndex) -> List[_Entry]:
    """The text without what the name may not have: "chase bank" → chase, "krogers" → kroger ("chess"
    is no plural), "starbucks's stock" → starbucks. Three letters left of a plural are a ticker, an
    everyday name or a whole word of the name: "bdcs" is every BDC, "toys" is not Toyota."""
    # No "&" is left at the end: "eli lillys and company" → eli lillys → LLY.
    said = " ".join(w for w in words_of(query) if w == "&" or w not in _SAID_ALONG).rstrip(" &")
    if len(said) <= _MIN_LOOSE or not said.endswith("s") or said.endswith("ss"):
        hits = _hits(read_text(said), index)
    else:
        said = said[:-1]
        hits = _hits(read_text(said), index)
        if len(said) == _MIN_LOOSE:
            everyday = _EVERYDAY.get(said, ())
            hits = [e for e in hits
                    if e.ticker == said or e.full_name in everyday or said in words_of(e.row["name"])]
    bare = _POSSESSIVE_RE.sub("", query)
    if hits or bare == query:
        return hits
    return _hits(read_text(bare), index) or _said_shorter(bare, index)


def _without_what_it_sells(query: str, index: NameIndex) -> List[_Entry]:
    """"verizon wireless" → verizon, "shell oil company" → shell. Only when what is left is an everyday
    name, or in that trade the whole name of a company or the first words of ONE company's: "puma
    shoes" is not Puma Biotechnology, and "new cars" finds nobody."""
    typed = words_of(query)
    said = [w for w in typed if w not in _SAID_ALONG]
    for words in ([typed] if said == typed else [typed, said]):
        sold: List[str] = []
        while len(words) > 1 and words[-1] in _SOLD:
            words, sold = words[:-1], [*sold, words[-1]]
            if _SOLD.keys() >= set(words):
                break  # "news app", "restaurant foods": no name was said
            hits = _seller("".join(words), sold, index)
            if hits:
                return sorted(hits, key=lambda e: (-e.size, -e.volume))
    return []


def _seller(key: str, sold: List[str], index: NameIndex) -> List[_Entry]:
    if key in _NOT_WHAT_IT_SELLS:
        return []
    short = _singular(key)
    everyday = _EVERYDAY.get(key, ())

    def sells(e: _Entry) -> bool:
        return all(any(trade in e.industry for trade in _SOLD[thing]) for thing in sold)

    called = [e for e in index.entries
              if e.full_name in everyday or (e.full_name in (key, short) and sells(e))]
    if called:
        # Its own name before an everyday one: "hp computers" is HP, not Hewlett Packard Enterprise.
        return [e for e in called if e.full_name in (key, short)] or called
    if len(short) < _MIN_LOOSE:
        return []
    begins = [e for e in index.entries if not e.is_fund and _NAME_MARK + short in e.haystack
              and short in _first_words(e.row["name"])]
    one = len({_issuer_key(e.row["name"]) for e in begins}) == 1
    return begins if one and any(map(sells, begins)) else []


def _singular(key: str) -> str:
    return key.removesuffix("s") if len(key) > _MIN_LOOSE else key


def _first_words(name: str) -> List[str]:
    """The first one, two and three words of a name: "T-Mobile US, Inc." → t, tmobile, tmobileus."""
    words = _without_the(words_of(name))
    return [_singular("".join(words[:n])) for n in range(1, 4)]


def _hits(text: SearchText, index: NameIndex) -> List[_Entry]:
    found = []
    for e in index.entries:
        level = _level(text, e.symbol, e.ticker, e.haystack, e.full_name, e.is_fund)
        if level < _REST:
            found.append((level, -e.size, -e.volume, e))
    found.sort(key=lambda h: h[:3])
    return [h[3] for h in found]


def _coin_keys(text: SearchText) -> Tuple[str, ...]:
    """The forms of the text that may name a coin: "bitcoin price" does, "bitcoin etf" does not."""
    if text.wants_fund:
        return text.keys[:1]
    return (*text.keys, text.coin) if text.coin else text.keys


def coin_matches(text: SearchText, symbol: str) -> bool:
    """Does the text name this coin in a way the plain substring test misses? "doge coin",
    "ripple", "bitcoin price", "btc price"."""
    if symbol == text.coin.upper():
        return True
    name, haystack = _COIN_KEYS.get(symbol, ""), _COIN_HAYSTACKS.get(symbol, "")
    for key in _coin_keys(text):
        if len(key) < _MIN_LOOSE:
            continue
        if key in text.keys and key in name:
            return True
        # Beside "coin" a word is the beginning of the name, or its end: "solana coin", "cash coin".
        # "alt coins" is not Official Trump.
        if name.startswith(key) or (haystack + _WORD_MARK).find(_WORD_MARK + key + _WORD_MARK) >= 0:
            return True
        if any(other == symbol and everyday.startswith(key) for everyday, other in _EVERYDAY_COINS.items()):
            return True
    return False


# ── The order on the screen ───────────────────────────────────────────────────

def _sorted_listings(
    rows: Sequence[StockSearchResult], text: SearchText, index: Optional[NameIndex],
) -> List[Tuple[int, StockSearchResult]]:
    """``rows`` with their level, best answer first."""
    known = index.by_symbol if index is not None else {}

    def fund(r: StockSearchResult) -> bool:
        entry = known.get((r.symbol or "").upper())
        return r.type in ("etf", "fund") or (entry is not None and entry.is_fund)

    # Whose share classes stand together. Never funds: `_issuer_key` ends a name at its first
    # number, so every "Vanguard S&P 500 …" would be one company as large as VOO.
    exact = next((r for r in rows if (r.symbol or "").upper() == text.upper), None)
    exact_issuer = _issuer_key(exact.name) if exact is not None and not fund(exact) else ""

    levels: List[int] = []
    issuers: List[str] = []
    entries: List[Optional[_Entry]] = []
    turns: List[int] = []
    for r in rows:
        symbol = (r.symbol or "").upper()
        entry = known.get(symbol)
        if entry is not None:
            ticker, haystack, full_name = entry.ticker, entry.haystack, entry.full_name
        else:
            words = words_of(r.name)
            ticker, haystack, full_name = _key(symbol), _haystack(words), _full_name(words)
        is_fund = fund(r)
        level = _level(text, symbol, ticker, haystack, full_name, is_fund)
        issuer = symbol if is_fund else _issuer_key(r.name) or symbol
        if level > _SIBLING and text.upper and (
            symbol.split("-", 1)[0] == text.upper or (exact_issuer and issuer == exact_issuer)
        ):
            level = _SIBLING
        levels.append(level)
        issuers.append(issuer)
        entries.append(entry)
        turns.append(next((n for n, what in enumerate(text.everyday) if what in (full_name, _FUND + symbol)), 0))

    # One company's share classes stay together, placed by the larger one: GOOGL and GOOG differ
    # by a fraction of a percent, and by themselves would swap places from day to day.
    size: Dict[Tuple[int, str], float] = {}
    for level, issuer, entry in zip(levels, issuers, entries):
        if entry is not None:
            size[(level, issuer)] = max(size.get((level, issuer), 0.0), entry.size)

    def place(i: int) -> Tuple:
        level, issuer, entry = levels[i], issuers[i], entries[i]
        if level == _EVERYDAY_NAME:
            return level, turns[i], -(entry.volume if entry else 0.0), i  # in the table's order
        biggest = size.get((level, issuer), 0.0)
        if not biggest:
            return level, 1, 0.0, "", 0.0, i  # no size known: after the sized rows, FMP's order
        return level, 0, -biggest, issuer, -(entry.volume if entry else 0.0), i

    return [(levels[i], rows[i]) for i in sorted(range(len(rows)), key=place)]


#: Room kept on the page for coins whose name begins with the text; ten funds would push them out.
_RESERVED_COINS = 3


def arrange(
    listings: Sequence[StockSearchResult],
    coins: Sequence[StockSearchResult],
    text: SearchText,
    index: Optional[NameIndex],
    limit: int,
) -> List[StockSearchResult]:
    """`_page`, or on a fault the listings as they came, between the coin typed by its symbol and
    the rest. Never raises (`_note_failure`)."""
    try:
        return _page(listings, coins, text, index, limit)
    except Exception as e:  # noqa: BLE001 — an order lost, not the answer
        _note_failure("ordering the results", text.upper, e)
        exact = [c for c in coins if c.symbol.upper() == text.upper]
        owned = {(r.symbol or "").upper() for r in listings}
        rest = [c for c in coins if c not in exact and c.symbol.upper() not in owned]
        return [*exact, *listings, *rest][:limit]


def _page(
    listings: Sequence[StockSearchResult],
    coins: Sequence[StockSearchResult],
    text: SearchText,
    index: Optional[NameIndex],
    limit: int,
) -> List[StockSearchResult]:
    """One page: a coin typed by its symbol, what was typed exactly, a coin typed by its name,
    then the other matches by size, then the coins that begin with the text.

    A coin whose ticker a listing on the page also owns (STX: Seagate and Stacks) is dropped only
    when the text merely occurs in it — otherwise both are shown.
    """
    owned = {(r.symbol or "").upper() for r in listings}
    by_symbol: List[StockSearchResult] = []
    by_name: List[StockSearchResult] = []
    beginning: List[StockSearchResult] = []
    other: List[StockSearchResult] = []
    keys = _coin_keys(text)
    for coin in coins:
        symbol = coin.symbol.upper()
        name = _COIN_KEYS.get(symbol, "")
        begins = [k for k in keys if name.startswith(k) or symbol.lower().startswith(k)]
        if symbol in (text.upper, text.coin.upper()):
            by_symbol.append(coin)
        elif name in keys or any(_EVERYDAY_COINS.get(k) == symbol for k in keys) or (
            begins and symbol in _LARGEST_COINS
        ):
            by_name.append(coin)
        elif any(len(k) >= _MIN_LOOSE for k in begins):
            beginning.append(coin)
        elif symbol not in owned:
            other.append(coin)

    ranked = _sorted_listings(listings, text, index)
    sure = [r for level, r in ranked if level <= _LAST_SURE_LEVEL]
    guesses = [r for level, r in ranked if level > _LAST_SURE_LEVEL]
    kept = beginning[:_RESERVED_COINS]
    room = max(limit - len(by_symbol) - len(sure) - len(by_name) - len(kept), 0)
    page = by_symbol + sure + by_name + guesses[:room] + kept + beginning[_RESERVED_COINS:] + other
    return page[:limit]


# ── A fault here must cost the names, never the search ────────────────────────

_LOG_INTERVAL = 600.0
_logged_at: Dict[str, float] = {}


def _rarely(kind: str) -> bool:
    """True once per ``kind`` per 10 min: a search is a keystroke, and a condition that lasts
    would otherwise be logged on every one."""
    now = time.time()
    if now - _logged_at.get(kind, 0.0) < _LOG_INTERVAL:
        return False
    _logged_at[kind] = now
    return True


def _note_failure(what: str, query: str, e: Exception) -> None:
    if _rarely(f"{what}:{type(e).__name__}"):
        logger.error("search_name_index: %s failed for q=%r (%s: %s) — search answers without it",
                     what, query, type(e).__name__, e, exc_info=True)
    else:
        logger.debug("search_name_index: %s failed again for q=%r (%s: %s)", what, query, type(e).__name__, e)
