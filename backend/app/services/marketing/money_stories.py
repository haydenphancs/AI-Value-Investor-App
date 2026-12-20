"""Money stories: which company has a surprise worth a short video, and the words for it.

Owner 2026-12-19: two approved looks ("how a company makes money", "a thin slice of a giant pie") become templates;
"if the system skips that company, then it will generate the next one until a company pass (the max is 3-5 times…), if
there is none, then no post". Decided in chat the same day: at most `MAX_COMPANY_TRIES` (5), strongest first.

Two rules from the owner's review of the mock-ups, kept by construction:
* the video OPENS WITH A QUESTION that holds the surprising number;
* no number is shown that the viewer cannot trace: the parts add up to 100, and the costs come out of that same 100.

Pure: no I/O, no FMP, no model. Every figure comes from the caller's company facts; every WORD about a company's parts
is either the reviewed table below or the filing's own short label. A company with no strong surprise is refused with a
reason, never given a dull question. NOT wired to the daily run: nothing here is imported by `script_service`.

The output is a plain dict (`Story.spec`) the worker's `marketing/story_video.py` draws word for word.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import company_news_rules as R

logger = logging.getLogger(__name__)

SPEC_VERSION = "money-story/v1"
#: Companies (or pairs) tried on one day before "no post" (owner 2026-12-19).
MAX_COMPANY_TRIES = 5
#: Below this a story is not a surprise; the company is skipped.
MIN_SCORE = 55.0

SUM_TOLERANCE = 0.005        # the parts may miss revenue by at most 0.5 %
MAX_REST = 30                # "Everything else" above 30 of every 100 explains nothing
MIN_BLOCK = 7                # a smaller block cannot carry its own label
TILE_BELOW = 12              # a known line under this is drawn as the gold tile above its sliver
NOT_ONLY_MAX = 45            # "just N of every hundred" stops being true-sounding above this
BEATEN_MIN_GAP = 4           # points by which another line must beat the one people think of
ONE_THING_MIN = 85
THIN_MAX_LEFT = 6
THIN_MIN_REVENUE = 50e9
PAIR_MIN_PROFIT_LEAD = 1.05
SAME_SLICE = 0.10                      # "both keep about three" needs the exact shares this close too
LABEL_MAX_CHARS = 24


@dataclass(frozen=True)
class Words:
    drawn: str
    spoken: str
    icon: str = "more"
    plural: bool = False


#: (symbol, the feed's label) -> the words a viewer understands. Reviewed by hand; a label not here is used as filed
#: when it is short and means something, else it folds into "Everything else".
LABELS: Dict[Tuple[str, str], Words] = {
    ("MSFT", "Server products and cloud services"): Words("Cloud & servers", "cloud and servers", "cloud"),
    ("MSFT", "Microsoft 365 Commercial products and cloud services"):
        Words("Office apps for work", "Office apps for work", "work"),
    ("MSFT", "Windows and Devices"): Words("Windows & devices", "Windows and devices", "screen", True),
    ("AMZN", "Online Stores"): Words("Its own online store", "its own online store", "cart"),
    ("AMZN", "Third-Party Seller Services"): Words("Fees from other sellers", "fees from other sellers", "tag"),
    ("AMZN", "Amazon Web Services"): Words("Cloud computing", "cloud computing", "cloud"),
    ("AMZN", "Advertising Services"): Words("Ads", "ads", "ad"),
    ("AMZN", "Subscription Services"): Words("Prime & subscriptions", "Prime and other subscriptions", "ticket"),
    ("NVDA", "Data Center"): Words("Data centers", "data centers", "chip"),
    ("NVDA", "Gaming"): Words("Gaming", "gaming", "game"),
    ("GOOGL", "Google Search & other"): Words("Google Search", "Google Search", "search"),
    ("GOOGL", "Google Cloud"): Words("Google Cloud", "Google Cloud", "cloud"),
    ("GOOGL", "Google subscriptions, platforms, and devices"):
        Words("Subscriptions & devices", "subscriptions and devices", "screen"),
    ("GOOGL", "YouTube ads"): Words("YouTube ads", "YouTube ads", "ad", True),
    ("META", "Advertising"): Words("Ads", "ads", "ad"),
    ("TGT", "Food & beverage"): Words("Food & drinks", "food and drinks", "cart", True),
    ("TGT", "Household essentials"): Words("Household basics", "household basics", "home"),
    ("TGT", "Hardlines"): Words("Electronics & toys", "electronics and toys", "game"),
    ("TGT", "Apparel & accessories"): Words("Clothes & accessories", "clothes and accessories", "tag", True),
    ("TGT", "Home furnishings & decor"): Words("Home & decor", "home and decor", "home"),
    ("KO", "Concentrate operations"): Words("Syrups & concentrates", "syrups and concentrates", "drop"),
    ("KO", "Finished product operations"): Words("Finished drinks", "finished drinks", "drink", True),
    ("TSLA", "Automotive"): Words("Cars", "its car business", "car"),
    ("TSLA", "Energy Generation And Storage Segment"): Words("Energy & storage", "energy and storage", "bolt"),
    ("TSLA", "Services And Other"): Words("Services & more", "services and more", "tag"),
    ("WMT", "Walmart U S"): Words("U.S. Walmart stores", "Walmart in the United States", "cart"),
    ("WMT", "Walmart International"): Words("Walmart abroad", "Walmart abroad", "globe"),
    ("WMT", "Sams Club"): Words("Sam's Club", "Sam's Club", "tag"),
}

#: What people think the company lives on: the feed's label. Reviewed by hand; the surprise is the filed share.
KNOWN_FOR: Dict[str, str] = {
    "MSFT": "Windows and Devices", "AMZN": "Online Stores", "NVDA": "Gaming", "GOOGL": "YouTube ads",
    "TGT": "Apparel & accessories", "KO": "Finished product operations",
}

#: Names as people say them (else the company name the caller passes).
SAY_NAME: Dict[str, str] = {"GOOGL": "Google", "KO": "Coca-Cola", "NVDA": "Nvidia", "HD": "Home Depot",
    "PG": "P&G", "CL": "Colgate", "F": "Ford", "GM": "GM", "HSY": "Hershey", "MDLZ": "Mondelez", "UPS": "UPS", "FDX": "FedEx",
    "VZ": "Verizon", "TMUS": "T-Mobile", "AMD": "AMD", "NKE": "Nike", "LULU": "Lululemon", "LOW": "Lowe's", "DE": "John Deere",
    "CRM": "Salesforce", "BKNG": "Booking"}

#: What the cost of sales pays for, where the plain default would be odd.
_BUYS_GOODS: FrozenSet[str] = frozenset({"COST", "WMT", "TGT", "HD"})

#: What the two costs are called (owner 2026-12-19: "making what it sells" was hard to follow; say COST).
_SERVICES: FrozenSet[str] = frozenset({"GOOGL", "META", "NFLX"})
_MIXED: FrozenSet[str] = frozenset({"MSFT", "AMZN"})


def _cost_words(symbol: str) -> Tuple[str, str]:
    """(drawn, spoken) for the cost of sales."""
    if symbol in _BUYS_GOODS:
        return "Cost of the goods", "the cost of the goods"
    if symbol == "TSLA":                             # its cost of revenues holds repairs and charging too
        return "Cost of making", "the cost of making its products and services"
    if symbol in _SERVICES:
        return "Cost of its services", "the cost of its services"
    if symbol in _MIXED:
        return "Cost of what it sells", "the cost of what it sells"
    return "Cost of making", "the cost of making its products"


#: The ONLY companies that may share a match-up: true rivals (owner 2026-12-19: "coca cola should compare with pepsi…
#: we should have a strong pair"). Never two unrelated companies that merely make a good ratio.
RIVALS: FrozenSet[FrozenSet[str]] = frozenset(frozenset(p.split("/")) for p in (
    "KO/PEP", "WMT/COST", "WMT/TGT", "COST/TGT", "AMZN/WMT", "NFLX/DIS", "MCD/SBUX", "MCD/YUM", "AAPL/MSFT",
    "GOOGL/META", "GOOGL/MSFT", "NVDA/AMD", "NVDA/INTC", "AMD/INTC", "HD/LOW", "UPS/FDX", "TSLA/F", "TSLA/GM", "F/GM",
    "NKE/LULU", "HSY/MDLZ", "PG/CL", "VZ/TMUS", "PFE/MRK", "UBER/LYFT", "ABNB/BKNG", "CRM/ORCL", "CAT/DE",
))

#: One reviewed reason per company, read from its own 10-K for THAT fiscal year: (year, spoken, drawn). Another year →
#: no reason, so it never outlives the filing it came from.
WHY: Dict[str, Tuple[str, str, str]] = {
    # 10-K FY2025: concentrate operations 59 % of revenue
    "KO": ("2025", "Most of its revenue is syrup and concentrate that others turn into drinks.", "Mostly sells syrup"),
    # 10-K FY2025: company-owned bottlers are 36 % of revenue; the rest is mostly snacks
    "PEP": ("2025", "Making snacks and bottling many of its drinks costs more.", "Snacks + bottling cost more"),
    # 10-K FY2025: rents 10,442 + royalties 6,018 of 26,885
    "MCD": ("2025", "Most of its revenue is rent and royalties from restaurants other people run.",
            "Mostly rent + royalties"),
    # 10-K FY2025: streaming revenues 45,183 = total revenues 45,183
    "NFLX": ("2025", "It runs one main business: streaming.", "One business: streaming"),
    # 10-K FY2026 operating margins: entertainment 11.7 %, sports 16.6 %, parks and cruises 28.3 %
    "DIS": ("2026", "Its movies, TV and sports keep far less than its parks do.", "Movies + sports keep less"),
    # 10-K FY2026: company-operated coffeehouses are 82 % of revenue
    "SBUX": ("2026", "Most of its revenue comes from coffeehouses it runs itself.", "Runs its own coffeehouses"),
    # 10-K FY2025: AWS operating income 45,606 of 79,975; other income 15,229, mostly gains on its Anthropic stake
    "AMZN": ("2025", "Most of its operating profit is cloud computing, and gains on investments added more.",
             "Cloud + investment gains"),
}

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
         "seventeen eighteen nineteen").split()
_TENS = "x x twenty thirty forty fifty sixty seventy eighty ninety".split()


def say_int(n: int) -> str:
    """0-999 in words."""
    if not 0 <= n <= 999:
        raise ValueError(f"say_int: {n}")
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + (f"-{_ONES[n % 10]}" if n % 10 else "")
    return f"{_ONES[n // 100]} hundred" + (f" {say_int(n % 100)}" if n % 100 else "")


def _tenths(v: float) -> int:
    return int(math.floor(v / 1e8 + 0.5))


def say_billions(v: float) -> str:
    """"twenty-one point nine billion", from 100 up whole billions."""
    t = _tenths(v)
    if t >= 1000 or t % 10 == 0:
        return f"{say_int(int(t / 10 + 0.5))} billion"
    return f"{say_int(t // 10)} point {_ONES[t % 10]} billion"


def draw_billions(v: float) -> str:
    t = _tenths(v)
    return f"${int(t / 10 + 0.5)}B" if t >= 1000 or t % 10 == 0 else f"${t // 10}.{t % 10}B"


def split_100(values: Sequence[float]) -> List[int]:
    """Whole dollars that add up to exactly 100 (largest remainder), so a sum on screen is always right."""
    total = math.fsum(values)
    if not values or total <= 0 or any(v < 0 or not math.isfinite(v) for v in values):
        raise ValueError("split_100: needs finite values >= 0 with a positive total")
    raw = [100.0 * v / total for v in values]
    out = [int(math.floor(x)) for x in raw]
    for i in sorted(range(len(raw)), key=lambda i: (out[i] - raw[i], i))[:100 - sum(out)]:
        out[i] += 1
    return out


@dataclass(frozen=True)
class CompanyMoney:
    """One company's fiscal year, already through the caller's own data gates."""
    symbol: str
    name: str
    fiscal_year: str
    revenue: float
    net_income: float
    cost_of_sales: Optional[float] = None
    operating_profit: Optional[float] = None
    sources: Tuple[Tuple[str, float], ...] = ()

    @property
    def said(self) -> str:
        return SAY_NAME.get(self.symbol, self.name)


@dataclass(frozen=True)
class Story:
    template: str                      # "money_one" | "money_rivals" | "money_pair"
    kind: str
    symbols: Tuple[str, ...]
    score: float
    spec: Dict[str, Any] = field(repr=False, default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.template}:{'-'.join(self.symbols)}:{self.spec.get('fiscal_year', '')}"


@dataclass(frozen=True)
class Refused:
    symbols: Tuple[str, ...]
    reason: str


def _num(v: Any) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _facts_problem(c: CompanyMoney) -> Optional[str]:
    rev, net = _num(c.revenue), _num(c.net_income)
    if rev is None or rev < 1e9 or rev >= 999e9:
        return "revenue_unusable"
    if net is None or abs(net) > rev:
        return "net_income_unusable"
    if not isinstance(c.fiscal_year, str) or len(c.fiscal_year) != 4 or not c.fiscal_year.isdigit():
        return "fiscal_year_unusable"
    if R.company_name_problem(c.name):
        return "company_name_unusable"
    return None


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


#: A drawn label keeps its capital in the middle of a line only when its first word is a name.
_NAMES: FrozenSet[str] = frozenset({"Windows", "YouTube", "Google", "Office", "Prime", "Walmart", "Sam's", "U.S."})


def _mid(s: str) -> str:
    return s if s.split()[0] in _NAMES else s[:1].lower() + s[1:]


def _words(symbol: str, label: str) -> Optional[Words]:
    """The reviewed words, the filed label when short and meaningful, or None (folds into the rest)."""
    got = LABELS.get((symbol, label))
    if got is not None:
        return got
    name = R.segment_display_name(label, symbol=symbol)
    if (not isinstance(name, str) or not name.strip() or len(name) > LABEL_MAX_CHARS or R.segment_fold_reason(name)
            or name.strip().casefold() in ("other", "unallocated", "all other") or not name.isascii()
            or "segment" in name.casefold() or " member" in name.casefold()):
        return None
    return Words(name.strip(), name.strip().replace("&", "and"))


@dataclass(frozen=True)
class _Part:
    label: Optional[str]               # None = everything else
    words: Words
    share: float                       # exact, of 100
    amount: int = 0                    # whole dollars; all parts add up to 100


REST = Words("Everything else", "everything else", "more")


def _parts(c: CompanyMoney) -> "List[_Part] | str":
    """Every part with words of its own, largest first, the rest folded; or why they cannot be drawn."""
    if not c.sources:
        return "no_parts"
    named: List[Tuple[str, Words, float]] = []
    rest = 0.0
    for label, raw in c.sources:
        v = _num(raw)
        if v is None or v < 0 or not isinstance(label, str):
            return "parts_unusable"
        if v == 0:
            continue
        w = _words(c.symbol, label.strip())
        if w is None or any(w.drawn == n[1].drawn for n in named):
            rest += v
        else:
            named.append((label.strip(), w, v))
    total = math.fsum(n[2] for n in named) + rest
    if total > c.revenue * (1 + SUM_TOLERANCE):
        return "parts_above_revenue"   # sales between its own parts: the blocks would not be its revenue
    rest += max(0.0, c.revenue - total)
    named.sort(key=lambda n: (-n[2], n[0]))
    out = [_Part(n[0], n[1], 100 * n[2] / c.revenue) for n in named]
    return out + [_Part(None, REST, 100 * rest / c.revenue)]


def _drawable(parts: Sequence[_Part], keep: Optional[str]) -> "List[_Part] | str":
    """Three named parts (``keep`` among them; a fourth only when needed) plus the rest, in whole dollars that add up to 100."""
    named = [p for p in parts if p.label is not None]
    kept = [p for p in named if p.label == keep]
    for p in named:
        if len(kept) >= 3 and (len(kept) >= 4 or 100 - math.fsum(q.share for q in kept) <= MAX_REST):
            break                      # a fourth part costs two seconds: only when the rest would hide too much
        if p not in kept and p.share >= MIN_BLOCK:
            kept.append(p)
    rest = 100 - math.fsum(p.share for p in kept)
    if rest > 0.5 and rest < MIN_BLOCK and len(kept) > 2:
        drop = min((p for p in kept if p.label != keep), key=lambda p: p.share)
        kept.remove(drop)              # a sliver of "everything else" cannot be labelled: join it with the smallest
        rest += drop.share
    if not kept:
        return "parts_thin"
    if rest > MAX_REST:
        return "mostly_everything_else"
    out = kept + ([_Part(None, REST, rest)] if rest > 0.5 else [])
    amounts = _amounts(out)
    if min(amounts) < 1:
        return "part_rounds_to_zero"
    return [_Part(p.label, p.words, p.share, a) for p, a in zip(out, amounts)]


def _amounts(parts: Sequence[_Part]) -> List[int]:
    """Each named part rounds the ordinary way, so a viewer who checks the filing finds it; "everything else" takes
    the rounding slack. Without one (or if it would move by more than 2) the largest remainder decides."""
    named = [int(p.share + 0.5) for p in parts if p.label is not None]
    rest = next((p.share for p in parts if p.label is None), None)
    if rest is not None and 100 - sum(named) >= 1 and abs(100 - sum(named) - rest) <= 2:
        return named + [100 - sum(named)]
    vague = next((i for i, p in enumerate(parts) if p.label is not None and p.words.drawn.endswith("more")), None)
    if rest is None and vague is not None and abs(100 - sum(named)) == 1:
        named[vague] += 100 - sum(named)             # the spare dollar sits on "Services & more", never on a precise part
        return named
    return split_100([p.share for p in parts])


def _costs(c: CompanyMoney) -> "Tuple[int, int, int] | str":
    """(cost of sales, running the business, left before interest and tax), whole dollars adding up to 100."""
    cos, op = _num(c.cost_of_sales), _num(c.operating_profit)
    if cos is None or op is None or cos <= 0:
        return "no_cost_split"
    running = c.revenue - cos - op
    if op <= 0:
        return "nothing_left"
    if running <= 0:
        return "cost_split_inconsistent"
    goods, run, left = split_100([cos, running, op])
    if min(goods, run) < 5 or left < 1:
        return "cost_too_small_to_draw"
    return goods, run, left


def _line(role: str, text: str) -> Dict[str, str]:
    return {"role": role, "text": text}


def _block(p: _Part, gold: bool = False) -> Dict[str, Any]:
    return {"label": p.words.drawn, "amount": f"${p.amount}", "share": round(p.share, 2), "icon": p.words.icon,
            "gold": gold}


def _one_spec(c: CompanyMoney, kind: str, order: Sequence[_Part], known: Optional[_Part], top: _Part,
              costs: Tuple[int, int, int], hook: Dict[str, str], question: str, payoff: str) -> Dict[str, Any]:
    goods, run, left = costs
    cost_drawn, cost_said = _cost_words(c.symbol)
    lines = [_line("hook", question)]
    for i, p in enumerate(order):
        n = _cap(say_int(p.amount))
        if i == 0:
            s = f"Of every hundred dollars it takes in, {say_int(p.amount)} is {p.words.spoken}."
        elif known is not None and p.label == known.label and i == len(order) - 1:
            s = f"And {p.words.spoken}? {_cap(('' if p.label == top.label else 'just ') + say_int(p.amount))}."
        elif i == len(order) - 1 and p.label == top.label:
            s = f"And {say_int(p.amount)} is {p.words.spoken}."
        else:
            s = f"{n} is {p.words.spoken}."
        lines.append(_line(f"part{i}", s))
    lines += [
        _line("all", "Now take that whole hundred."),
        _line("goods", f"{_cap(say_int(goods))} is {cost_said}."),
        _line("running", f"{_cap(say_int(run))} runs the business."),
        _line("left", f"That leaves {'just ' if left <= THIN_MAX_LEFT else ''}{say_int(left)}, before interest and tax."),
        _line("payoff", payoff),
        _line("follow", "Follow to see the next company."),
    ]
    return {
        "version": SPEC_VERSION, "template": "money_one", "kind": kind, "symbols": [c.symbol], "names": [c.said],
        "fiscal_year": c.fiscal_year, "hook": hook, "lines": lines,
        "blocks": [_block(p, known is not None and p.label == known.label) for p in order],
        "top": next(i for i, p in enumerate(order) if p.label == top.label),
        "sum": " + ".join(f"${p.amount}" for p in order),
        "costs": [{"label": cost_drawn, "amount": f"−${goods}", "n": goods},
                  {"label": "Running costs", "amount": f"−${run}", "n": run}],
        "left": {"label": "Left before interest & tax", "amount": f"${left}", "n": left},
        "head": f"Every $100 {c.said} takes in", "follow": "Follow for the next one",
        "foot": [f"{c.name} annual report, fiscal {c.fiscal_year} · rounded",
                 "Not investment advice · AI voice"],
    }


def one_company(c: CompanyMoney) -> "Story | Refused":
    """The strongest question this company's own figures can answer, or why there is none."""
    sym = (c.symbol,)
    problem = _facts_problem(c)
    if problem:
        return Refused(sym, problem)
    parts = _parts(c)
    if isinstance(parts, str):
        return Refused(sym, parts)
    costs = _costs(c)
    if isinstance(costs, str):
        return Refused(sym, costs)
    named = [p for p in parts if p.label is not None]
    if not named:
        return Refused(sym, "parts_thin")
    top = named[0]
    known = next((p for p in named if p.label == KNOWN_FOR.get(c.symbol)), None)
    name, left = c.said, costs[2]
    found: List[Tuple[float, str]] = []
    if known is not None and known.label != top.label and known.share > 20 and \
            top.share - known.share >= BEATEN_MIN_GAP:
        found.append((70 + min(20.0, top.share - known.share), "beaten"))
    elif known is not None and 1 <= known.share <= NOT_ONLY_MAX:
        found.append((100 - known.share, "not_only"))
    if ONE_THING_MIN <= top.share < 99.5:
        found.append((top.share - 20, "one_thing"))
    if left <= THIN_MAX_LEFT and c.revenue >= THIN_MIN_REVENUE:
        found.append((78 - 3.0 * left, "thin"))
    found = sorted((f for f in found if f[0] >= MIN_SCORE), reverse=True)
    if not found:
        return Refused(sym, "no_strong_surprise")
    last = "no_strong_surprise"
    for score, kind in found:          # the strongest one that can also be drawn
        use_known = kind in ("beaten", "not_only")
        drawn = _drawable(parts, known.label if use_known and known else None)
        if isinstance(drawn, str):
            last = drawn
            continue
        t = next((p for p in drawn if p.label == top.label), None)
        k = next((p for p in drawn if known is not None and p.label == known.label), None) if use_known else None
        if t is None or (use_known and k is None):
            last = "parts_thin"
            continue
        others = [p for p in drawn if p is not k and p is not t]
        if kind == "not_only":
            assert k is not None
            order = ([] if k is t else [t]) + others + [k]
            q = f"What makes {name} money, if {k.words.spoken} {'are' if k.words.plural else 'is'} " \
                f"{'' if k is t else 'just '}{say_int(k.amount)} of every hundred dollars?"
            hook = {"top": f"What makes {name} money?", "big": f"${k.amount}",
                    "bottom": f"of every $100 comes from {_mid(k.words.drawn)}",
                    "icon": k.words.icon}
            if all(p is k or p.label is None for p in drawn):
                last = "parts_thin"
                continue
            rest = max((p.amount for p in drawn if p.label is None), default=0)
            if k is t:
                payoff = f"So {k.words.spoken} {'are' if k.words.plural else 'is'} the biggest part, but not even half."
            elif rest > t.amount:                  # "everything else" looks bigger on screen: never call this one biggest
                payoff = f"So {t.words.spoken} {'bring' if t.words.plural else 'brings'} in more than {k.words.spoken}."
            else:
                payoff = f"So the biggest single part is {t.words.spoken}."
        elif kind == "beaten":
            assert k is not None
            order = [k] + others + [t]
            q = f"What brings {name} more money than {k.words.spoken}?"
            hook = {"top": f"What brings {name} more money", "big": f"than {_mid(k.words.drawn)}?",
                    "bottom": f"${k.amount} of every $100", "icon": k.words.icon}
            payoff = f"So the biggest single part is {t.words.spoken}."
        elif kind == "one_thing":
            order = others + [t] if others and others[0].amount >= MIN_BLOCK else [t] + others
            q = f"What one thing brings in {say_int(t.amount)} of every hundred dollars at {name}?"
            hook = {"top": f"What one thing brings {name}", "big": f"${t.amount}", "bottom": "of every $100?",
                    "icon": "question"}
            payoff = f"So almost all of it comes from one thing: {t.words.spoken}."
        else:
            order = [t] + others
            q = f"How does {name} take in {say_billions(c.revenue)} dollars, yet have just {say_int(left)} of every " \
                f"hundred left?"
            hook = {"top": f"How does {name} take in {draw_billions(c.revenue)}", "big": f"${left}",
                    "bottom": "left of every $100?", "icon": "question"}
            payoff = f"So the {_mid(_cost_words(c.symbol)[0])} takes most of every hundred." if costs[0] > 50 \
                else "So most of every hundred goes out in costs."
        spec = _one_spec(c, kind, order, k, t, costs, hook, q, payoff)
        return Story("money_one", kind, sym, round(score, 1), spec)
    return Refused(sym, last)


def _times(x: float) -> str:
    """"about twice", "more than three times", "nearly four times": true for the figure behind it. ``x`` ≥ 1.75."""
    near = int(x + 0.5)
    n, how = (near, "about") if abs(x - near) <= 0.06 * near else (int(x), "more than") if x - int(x) < 0.7 \
        else (int(x) + 1, "nearly")
    return f"{how} twice" if n == 2 else f"{how} {say_int(n)} times"


def _against(b: CompanyMoney, a: CompanyMoney) -> str:
    return f"{_cap(say_billions(b.net_income))} in profit, against {say_billions(a.net_income).replace(' billion', '')}."


def _reason(c: CompanyMoney) -> Optional[Tuple[str, str]]:
    """Why it keeps what it keeps (spoken, drawn): its reviewed 10-K reason, else what its goods cost, else
    None. Never "its costs take 84" beside "keeps 10": the viewer asks where the other 6 went."""
    got = WHY.get(c.symbol)
    if got is not None and got[0] == c.fiscal_year:
        return got[1], got[2]
    cos = _num(c.cost_of_sales)
    if c.symbol in _BUYS_GOODS and cos is not None and 0.5 * c.revenue < cos < c.revenue:
        n = int(100 * cos / c.revenue + 0.5)
        return f"The goods cost {say_int(n)}. Stores, staff and other bills take the rest.", f"Goods cost ${n} of $100"
    return None


def pair(a: CompanyMoney, b: CompanyMoney) -> "Story | Refused":
    """``b`` makes more profit than its rival ``a``, and the reason is worth a question. Real dollars are always shown,
    never only a percentage. ``a`` first, so each two rivals give at most one story."""
    syms = (a.symbol, b.symbol)
    for c in (a, b):
        problem = _facts_problem(c)
        if problem:
            return Refused(syms, problem)
    if frozenset(syms) not in RIVALS:
        return Refused(syms, "not_rivals")
    if abs(int(a.fiscal_year) - int(b.fiscal_year)) > 1:
        return Refused(syms, "fiscal_years_apart")
    if min(a.net_income, b.net_income) < 1e9:
        return Refused(syms, "no_profit")
    if b.net_income < PAIR_MIN_PROFIT_LEAD * a.net_income or _tenths(b.net_income) <= _tenths(a.net_income):
        return Refused(syms, "no_strong_surprise")
    ka, kb = 100 * a.net_income / a.revenue, 100 * b.net_income / b.revenue
    na, nb = int(ka + .5), int(kb + .5)
    size, gain = b.revenue / a.revenue, b.net_income / a.net_income
    if min(na, nb) < 1:
        return Refused(syms, "no_profit")
    if size <= 1 / 1.2 and nb > na:                 # the answer is "keeps more of each dollar": it must show
        return _revenue_first(a, b, "bigger_loses", 84 + min(10.0, 8 * (1 / size - 1)), na, nb, ka, kb)
    if 0.95 <= size <= 1.05 and gain >= 1.5 and nb > na:
        return _revenue_first(a, b, "same_revenue", 86 + min(8.0, 2 * gain), na, nb, ka, kb)
    if na == nb and abs(kb / ka - 1) <= SAME_SLICE and 1.75 <= size <= 40:
        return _same_slice(a, b, 78 + min(8.0, size), na, ka, kb)
    return Refused(syms, "no_strong_surprise")       # bigger and better at once: nobody asks why


def _pair_base(a: CompanyMoney, b: CompanyMoney, kind: str) -> Dict[str, Any]:
    return {
        "version": SPEC_VERSION, "kind": kind, "symbols": [a.symbol, b.symbol], "names": [a.said, b.said],
        "fiscal_year": max(a.fiscal_year, b.fiscal_year), "revenue": [draw_billions(a.revenue), draw_billions(b.revenue)],
        "profit": [draw_billions(a.net_income), draw_billions(b.net_income)], "gold": "gold = profit",
        "follow": "Follow for the next one",
        "foot": ["Net income and revenue, company filings · circles to scale",
                 f"{b.said} FY{b.fiscal_year}, {a.said} FY{a.fiscal_year}", "Not investment advice · AI voice"],
    }


def _revenue_first(a: CompanyMoney, b: CompanyMoney, kind: str, score: float, na: int, nb: int, ka: float,
                   kb: float) -> "Story | Refused":
    """The rival that takes in more (or the same) makes less."""
    syms = (a.symbol, b.symbol)
    ra, rb = _reason(a), _reason(b)
    if ra is None or rb is None:
        return Refused(syms, "no_reason")            # the question would go unanswered
    an, bn, gain, size = a.said, b.said, b.net_income / a.net_income, a.revenue / b.revenue
    if kind == "same_revenue":
        hook = f"{bn} and {an} take in almost the same amount of money."
        label = "Almost the same revenue"
    elif size >= 1.75:
        hook, label = f"{an} takes in {_times(size)} as much money as {bn}.", f"{an} takes in more"
    else:
        gap = int((_tenths(a.revenue) - _tenths(b.revenue)) / 10 + 0.5)
        if gap < 2:
            return Refused(syms, "no_strong_surprise")
        hook = f"{an} takes in about {say_int(gap)} billion dollars more than {bn}."
        label = f"{an} takes in more"
    more = f"{_times(gain)} the profit" if gain >= 1.75 else "more profit"
    lines = [
        _line("hook", hook), _line("question", f"So why does {bn} make {more}?"),
        _line("a", f"{an} keeps {'just ' if na <= 10 else ''}{say_int(na)} of every hundred dollars. {ra[0]}"),
        _line("b", f"{bn} keeps {say_int(nb)}. {rb[0]}"),
        _line("profit", f"So {bn} keeps more of each dollar. {_against(b, a)}"),
        _line("follow", "Follow for the next match-up."),
    ]
    spec = {
        **_pair_base(a, b, kind), "template": "money_rivals", "lines": lines,
        "hook": {"label": label, "question": f"So why does {bn} make more?"},
        "keeps": [f"${na}", f"${nb}"], "shares": [round(ka, 2), round(kb, 2)], "size": round(b.revenue / a.revenue, 4),
        "why": [ra[1], rb[1]], "under": ["money taken in, one year", "gold = kept of every $100", "gold = profit"],
    }
    return Story("money_rivals", kind, syms, round(score, 1), spec)


def _same_slice(a: CompanyMoney, b: CompanyMoney, score: float, n: int, ka: float, kb: float) -> "Story | Refused":
    """Two rivals keep the same of every $100: only size explains the bigger profit."""
    syms = (a.symbol, b.symbol)
    an, bn = a.said, b.said
    size, gain = b.revenue / a.revenue, b.net_income / a.net_income
    if gain < 1.75:
        return Refused(syms, "no_strong_surprise")
    goods = {a.symbol, b.symbol} <= _BUYS_GOODS and all(
        (_num(c.cost_of_sales) or 0) > 0.6 * c.revenue for c in (a, b))
    lines = [
        _line("hook", f"{bn} and {an} both keep about {say_int(n)} of every hundred dollars."),
        _line("question", f"So why does {bn} make {_times(gain)} the profit?"),
        _line("a", "Most of their money goes right back out to buy the goods." if goods
              else "Most of their money goes right back out in costs."),
        _line("b", "The difference is size."),
        _line("size", f"{bn} takes in {_times(size)} as much."),
        _line("profit", f"So the same thin slice is bigger. {_against(b, a)}" if n <= 10
              else f"So the same slice is bigger. {_against(b, a)}"),
        _line("follow", "Follow for the next match-up."),
    ]
    spec = {
        **_pair_base(a, b, "same_slice"), "template": "money_pair", "lines": lines,
        "hook": {"label": f"Both keep about ${n}", "question": f"So why does {bn} make more?"},
        "keeps": [f"${n}", f"${n}"], "shares": [round(ka, 2), round(kb, 2)], "under": "kept of every $100 in revenue",
        "foot": ["Net income and revenue, company filings · final circles to scale",
                 *_pair_base(a, b, "same_slice")["foot"][1:]],
        "why_both": "Mostly spent on goods" if goods else "Mostly spent on costs", "difference": "The difference is size",
        "size": round(size, 4), "size_label": f"{size:.1f}x the revenue", "takes_in": f"{bn} takes in",
    }
    return Story("money_pair", "same_slice", syms, round(score, 1), spec)


def rank(companies: Iterable[CompanyMoney], *, used: Iterable[str] = ()) -> Tuple[List[Story], List[Refused]]:
    """Every story worth telling, strongest first, and why each other company has none. ``used``: symbols shown lately."""
    skip = set(used)
    pool: Dict[str, CompanyMoney] = {}
    for c in companies:
        if c.symbol not in skip:
            pool.setdefault(c.symbol, c)
    stories: List[Story] = []
    refused: List[Refused] = []
    for c in pool.values():
        got = one_company(c)
        (stories if isinstance(got, Story) else refused).append(got)  # type: ignore[arg-type]
    for a in pool.values():
        for b in pool.values():
            got = pair(a, b)
            if isinstance(got, Story):
                stories.append(got)
    stories.sort(key=lambda s: (-s.score, s.symbols))
    return stories, refused


def line_up(stories: Sequence[Story], count: int, *, max_uses: int = 1) -> List[Story]:
    """The next ``count`` videos: strongest first, one company and two rivals taking turns while both last, each company at
    most ``max_uses`` times so the feed never shows one name twice in a row."""
    left = list(stories)
    uses: Dict[str, int] = {}
    out: List[Story] = []
    while left and len(out) < count:
        ok = [s for s in left if all(uses.get(x, 0) < max_uses for x in s.symbols)]
        if not ok:
            break
        ok = [s for s in ok if not out or not set(s.symbols) & set(out[-1].symbols)]
        if not ok:
            break                                    # only the company just shown is left: fewer videos, never twice running
        turn = [s for s in ok if not out or len(s.symbols) != len(out[-1].symbols)]
        pick = (turn or ok)[0]
        out.append(pick)
        left.remove(pick)
        for x in pick.symbols:
            uses[x] = uses.get(x, 0) + 1
    return out


@dataclass(frozen=True)
class Pick:
    """One day's answer. ``story`` None = no post; ``tried`` says why, for the owner's message."""
    story: Optional[Story]
    tried: Tuple[Refused, ...]
    outage: bool = False               # every try failed on the data source, not on the content


async def pick_first(ranked: Sequence[Story], recheck: Callable[[Story], Awaitable[Any]], *,
                     max_tries: int = MAX_COMPANY_TRIES) -> Pick:
    """Walk the ranked list: the first story whose fresh recheck still passes wins, after ``max_tries`` no post.

    ``recheck`` reads the figures again and returns a fresh `Story`, or a `Refused`. If it raises, that try failed on
    the source (logged, counted): all tries failing that way is an ``outage``, never "nothing qualified"."""
    tried: List[Refused] = []
    down = 0
    for s in list(ranked)[:max(0, max_tries)]:
        try:
            got = await recheck(s)
        except Exception as e:
            logger.warning("money story recheck failed: %s (%s: %s)", s.key, type(e).__name__, e, exc_info=True)
            tried.append(Refused(s.symbols, "source_unavailable"))
            down += 1
            continue
        if isinstance(got, Story):
            return Pick(got, tuple(tried))
        reason = got.reason if isinstance(got, Refused) else "recheck_unreadable"
        logger.info("money story skipped: %s (%s)", s.key, reason)
        tried.append(Refused(s.symbols, reason))
    return Pick(None, tuple(tried), outage=bool(tried) and down == len(tried))


def from_breakdown(symbol: str, name: str, bd: Mapping[str, Any]) -> "CompanyMoney | Refused":
    """`RevenueBreakdownResponse` (as a dict) → facts. A partial build or one with sales between its parts is refused."""
    if bd.get("degraded"):
        return Refused((symbol,), "source_partial")
    rev, net, cos, opx = (_num(bd.get(k)) for k in
                          ("reported_revenue", "net_income", "cost_of_sales", "operating_expense"))
    if rev is None or rev <= 0 or net is None:
        return Refused((symbol,), "revenue_unusable")
    srcs = tuple((s.get("name"), s.get("value")) for s in bd.get("revenue_sources") or () if isinstance(s, Mapping))
    if (_num(bd.get("intersegment_eliminations")) or 0) > 0:
        srcs = ()                      # its parts include sales to itself; a match-up needs only the totals
    op = rev - cos - opx if cos is not None and opx is not None else None
    return CompanyMoney(symbol, name, str(bd.get("fiscal_year") or ""), rev, net, cos, op, srcs)
