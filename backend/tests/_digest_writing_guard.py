"""The per-alternative guard of `app/services/portfolio_digest_writing.py` (round 3 of the
2026-12-13 review, TV1-TV11): every alternative, at every depth, of every pattern the module
checks lines with has a FIXED case whose verdict changes when that one alternative is removed.

Used two ways:
- `tests/test_portfolio_digest_writing.py` replays the fixture
  (`tests/data/portfolio_digest_writing_cases_v1.json`): for each alternative it removes that
  alternative in memory (`Patch`; the module on disk is never touched) and asserts the case's
  verdict changes. The cases are data, never derived from the patterns at test time (a case
  built from the pattern would vanish with the alternative it pins).
- `cd backend && ./venv/bin/python tests/_digest_writing_guard.py --write` regenerates the
  fixture after a pattern changes (offline: no network, no model, no database). It searches each
  alternative's own example in fixed frames, then swaps it into a working case of the same group
  or of a sibling. A pattern alternative nothing can pin is dead: delete it from the module, or
  add a hand seed below.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:  # Python 3.11+
    import re._constants as _sc
    import re._parser as _sp
except ImportError:  # pragma: no cover
    import sre_constants as _sc  # type: ignore[no-redef]
    import sre_parse as _sp  # type: ignore[no-redef]

if __name__ == "__main__":  # run as a script from backend/: put backend/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import portfolio_digest_writing as w  # noqa: E402

FIXTURE = Path(__file__).parent / "data" / "portfolio_digest_writing_cases_v1.json"

# ── The inventory: every compiled pattern the module holds, and its alternation groups ─────────


def patterns() -> Dict[str, "re.Pattern[str]"]:
    """`_X_RE`, `_X[key]` (dicts) and `_EVENT_FAMILIES[family][i]` (tuples) of the module."""
    out: Dict[str, "re.Pattern[str]"] = {}
    for n in dir(w):
        if not n.startswith("_"):
            continue
        v = getattr(w, n)
        if isinstance(v, re.Pattern):
            out[n] = v
        elif isinstance(v, dict):
            for k, x in v.items():
                if isinstance(x, re.Pattern):
                    out[f"{n}[{k}]"] = x
        elif isinstance(v, (list, tuple)):
            for i, x in enumerate(v):
                if isinstance(x, re.Pattern):
                    out[f"{n}[{i}]"] = x
                elif isinstance(x, tuple):
                    for j, y in enumerate(x):
                        if isinstance(y, re.Pattern):
                            label = x[0] if isinstance(x[0], str) else i
                            out[f"{n}[{label}][{j}]"] = y
    return out


def _close_of(p: str, start: int) -> int:
    depth, i, cls = 0, start, False
    while i < len(p):
        c = p[i]
        if c == "\\":
            i += 2
            continue
        if cls:
            cls = c != "]"
        elif c == "[":
            cls = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _split_top(body: str) -> List[str]:
    parts, depth, cur, i, cls = [], 0, "", 0, False
    while i < len(body):
        c = body[i]
        if c == "\\":
            cur += body[i:i + 2]
            i += 2
            continue
        if cls:
            cls = c != "]"
        elif c == "[":
            cls = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "|" and depth == 0:
            parts.append(cur)
            cur, i = "", i + 1
            continue
        cur += c
        i += 1
    parts.append(cur)
    return parts


def groups(p: str) -> List[Tuple[int, int]]:
    """(lo, hi) of the whole pattern's body and of every group's body with 2+ alternatives, in
    order of their opening — lookarounds included."""
    out: List[Tuple[int, int]] = []
    if len(_split_top(p)) > 1:
        out.append((0, len(p)))
    i, cls = 0, False
    while i < len(p):
        c = p[i]
        if c == "\\":
            i += 2
            continue
        if cls:
            cls = c != "]"
            i += 1
            continue
        if c == "[":
            cls = True
            i += 1
            continue
        if c == "(":
            j = _close_of(p, i)
            if p.startswith("(?P<", i):
                lo = p.index(">", i) + 1
            elif p.startswith("(?<=", i) or p.startswith("(?<!", i):
                lo = i + 4
            elif p.startswith("(?:", i) or p.startswith("(?=", i) or p.startswith("(?!", i):
                lo = i + 3
            elif p.startswith("(?", i):
                lo = p.index(":", i) + 1
            else:
                lo = i + 1
            if len(_split_top(p[lo:j])) > 1:
                out.append((lo, j))
        i += 1
    return out


def alts(p: str, lo: int, hi: int) -> List[Tuple[int, int]]:
    res, start = [], lo
    for part in _split_top(p[lo:hi]):
        res.append((start, start + len(part)))
        start += len(part) + 1
    return res


def mutant(rx: "re.Pattern[str]", lo: int, hi: int, k: int) -> "re.Pattern[str]":
    """`rx` without alternative k of the group body p[lo:hi]."""
    p = rx.pattern
    keep = [p[a:b] for i, (a, b) in enumerate(alts(p, lo, hi)) if i != k]
    return re.compile(p[:lo] + "|".join(keep) + p[hi:], rx.flags)


class Patch:
    """Put `rx` in place of the module's pattern `name` for the duration (in memory only)."""

    def __init__(self, name: str, rx: "re.Pattern[str]"):
        self.name, self.rx = name, rx

    def __enter__(self):
        n = self.name
        if "[" not in n:
            self.old = getattr(w, n)
            setattr(w, n, self.rx)
        elif n.startswith("_EVENT_FAMILIES["):
            fam = n.split("[")[1].rstrip("]")
            j = int(n.rsplit("[", 1)[1].rstrip("]"))
            self.old = w._EVENT_FAMILIES
            w._EVENT_FAMILIES = type(self.old)(
                tuple(self.rx if i == j else x for i, x in enumerate(f)) if f[0] == fam else f
                for f in self.old)
        else:
            d, k = n.split("[", 1)
            self.d, self.k = getattr(w, d), k[:-1]
            self.old = self.d[self.k]
            self.d[self.k] = self.rx
        return self

    def __exit__(self, *exc):
        n = self.name
        if "[" not in n:
            setattr(w, n, self.old)
        elif n.startswith("_EVENT_FAMILIES["):
            w._EVENT_FAMILIES = self.old
        else:
            self.d[self.k] = self.old
        return False


# ── Verdicts: what each pattern decides, read through the module's own entry points ────────────

_NF = "Shares of the company fell this week as orders slowed."
_NR = "Shares of the company rose this week as orders grew."
_DIRS = {"CRM": 1, "ORCL": -1, "ACME": -1}
_CUE_DIRS = {"AI": -1, "NOW": 1, "CRM": 1, "ORCL": -1}
# A reason line per event family, for the "carried by the sources" side.
_EVENT_LINES = {
    "leadership_exit": "Fell after resign.", "probe": "Fell after probe.",
    "lawsuit": "Fell after lawsuit.", "cancellation": "Fell after cancel.",
    "halt": "Fell after halt.", "bankruptcy": "Fell after bankrupt.",
    "layoffs": "Fell after layoff.", "breach": "Fell after breach.",
    "penalty": "Fell after fined.", "lost_business": "Fell after lost customer.",
    "deal": "Fell after acquire.", "share_sale": "Fell after share sale.",
    "approval": "Fell after approval.", "rejection": "Fell after reject.",
    "guidance_down": "Fell after cut outlook.", "beat": "Fell after beat.",
    "miss": "Fell after miss.", "delay": "Fell after the company delayed its launch.",
    "guidance_up": "Rose after the company raised its outlook.",
    "strike": "Fell as workers went on strike.",
}
_KINDS = {
    "_PRICE_ACTION_RE": "reason", "_HIGH_LOW_RE": "reason", "_TIME_OF_DAY_RE": "reason",
    "_WEEKDAY_ABBR_RE": "reason", "_CALENDAR_RE": "reason", "_FIGURE_RE": "reason",
    "_FORECAST_RE": "reason", "_OUTLOOK_RE": "reason", "_HISTORY_RE": "reason",
    "_TONE_RE": "reason", "_TOPIC_RE": "reason", "_RELATIVE_RE": "reason",
    "_ACCORDING_RE": "reason", "_SENTENCE_END_RE": "reason",
    "_PORTFOLIO_TOTAL_RE": "summary", "_PORTFOLIO_EFFECT_RE": "summary",
    "_PORTFOLIO_STATE_RE": "summary",
    "_BLAME_BECAUSE_RE": "blame", "_BLAME_HARM_RE": "blame", "_BLAME_CAUSE_RE": "blame",
    "_BLAME_BEHIND_RE": "blame",
    "_MOVE_SPAN_RE": "direction", "_JOINER_RE": "direction", "_CLAUSE_BREAK_RE": "direction",
    "_ECHO_AFTER_RE": "direction", "_ECHO_BEFORE_RE": "direction",
    "_SUBJECT_CUE_RE": "cue", "_REPORTED_RE": "reported", "_PRONOUN_CLAUSE_RE": "pronoun",
    "_PRICE_OBJECT_RE": "price_object",
    "_OTHER_SUBJECT_RE": "other_subject", "_STOCK_SUBJECT_RE": "stock_subject",
    "_NOT_A_SUBJECT_RE": "not_a_subject", "_PERSON_TITLE_RE": "title",
    "_ADD_BUSINESS_OBJECT_RE": "add_object", "_BUSINESS_OBJECT_RE": "business_object",
    "_BUSINESS_SUBJECT_RE": "business_subject", "_REPORTED_WOULD_RE": "reported_would",
    "_LITERAL_TONE_RE": "literal_tone",
}
# Patterns with no alternation, guarded elsewhere, each with why.
UNGUARDED = {
    "_CAPS_RE": "no alternatives: one character class (capitalised words for the advice scan "
                "of the sources); pinned by the grounding tests",
    "_MAY_RE": "no alternatives: the month May vs the modal; pinned by its twin tests",
}


def kind_of(name: str) -> Optional[str]:
    if name.startswith("_EVENT_FAMILIES["):
        return "event_said" if name.endswith("[1]") else "event_carried"
    if name.startswith("_GROUP_PATTERNS["):
        return "group"
    if name.startswith("_GROUP_SOURCE["):
        return "group_source"
    return _KINDS.get(name)


def _reason(c: str, sources: Optional[Sequence[str]] = None) -> Tuple[str, ...]:
    sign = 1 if c.startswith("Rose") else -1
    return tuple(w.check_reason(c, sign=sign, sources=list(sources or [_NR if sign > 0 else _NF]),
                                held=["ACME"], names=["ACME"]))


_MENTION_CANDIDATES = (
    "Technology stocks", "Healthcare stocks", "Energy stocks", "Utilities stocks",
    "Industrial stocks", "Financial stocks", "Real estate stocks", "Consumer staples",
    "Consumer discretionary stocks", "Communication services stocks", "Materials stocks",
    "The stock market", "Bitcoin", "Retail stocks", "Bank stocks", "Consumer staples stocks",
    "Communication stocks", "Basic materials stocks", "Financials", "Industrials", "Utilities",
    "Telecom stocks", "Crypto prices")
_MENTION: Dict[str, Optional[str]] = {}


def _mention(key: str) -> Optional[str]:
    """A plain mention of group `key` for the source-side check (the LIVE pattern decides)."""
    if key not in _MENTION:
        rx, found = w._GROUP_PATTERNS[key], None
        for cand in _MENTION_CANDIDATES:
            m = rx.search(cand)
            if m and (m.group(0).lower() == cand.lower().removeprefix("the ").strip()
                      or rx.fullmatch(cand) or m.start() <= 4):
                found = cand
                break
        _MENTION[key] = found
    return _MENTION[key]


def verdict(kind: str, name: str, c: str) -> Any:
    """What the module decides for case `c` through the pattern `name`."""
    if kind in ("reason", "other_subject", "stock_subject"):
        return _reason(c)
    if kind == "summary":
        return tuple(w.check_summary(c, sources=[_NF], held=["ACME"], names=["ACME"]))
    if kind in ("blame", "not_a_subject", "title"):
        return w._blames_a_name(c, "")
    if kind == "direction":
        return tuple(w._direction_problems(c, _DIRS, "", strict_groups=True))
    if kind in ("cue", "pronoun", "price_object", "reported"):
        return tuple(w._direction_problems(c, _CUE_DIRS, "", strict_groups=True))
    if kind in ("add_object", "business_object", "business_subject", "reported_would",
                "literal_tone"):
        return _reason(c, ["Shares " + c[0].lower() + c[1:]])
    key = name.split("[", 1)[1].split("]")[0]
    if kind == "group":
        # The direction read AND whether the group is named at all (UNGROUNDED with no figure).
        return (tuple(w._direction_problems(
                    c, {k: (-1 if k == key else 1) for k in w._GROUP_PATTERNS}, "",
                    strict_groups=True)),
                tuple(w._direction_problems(
                    c, {k: 1 for k in w._GROUP_PATTERNS if k != key}, "", strict_groups=True)))
    if kind == "group_source":
        m = _mention(key)
        return None if m is None else tuple(
            w._direction_problems(m + " fell this week.", {}, c, strict_groups=False))
    if kind == "event_said":
        return w.EVENT in _reason(c)
    if kind == "event_carried":
        line = _EVENT_LINES.get(key)
        return None if line is None else w.EVENT in _reason(line, [c])
    raise ValueError(f"unknown kind {kind!r} for {name}")


def mutant_verdict(kind: str, name: str, mut: "re.Pattern[str]", c: str) -> Any:
    """The verdict with `mut` patched in; a mutant that breaks the module (a named group gone)
    is caught too."""
    try:
        with Patch(name, mut):
            return verdict(kind, name, c)
    except Exception as e:  # noqa: BLE001 — a crash is a detected mutant
        return ("EXC", type(e).__name__)


# ── The generator (offline; `--write`) ────────────────────────────────────────────────────────

_WRAPS = {
    "reason": ["Fell as {} this week.", "Fell on {} this week.", "Fell, {}.", "Fell as {}.",
               "Fell after {}.", "{}", "Fell as the stock {}.", "Rose as {} this week.",
               "Rose after {}.", "{} fell.", "Fell as shares {}.", "Fell as {} the shares."],
    "summary": ["{}", "The portfolio {} this week.", "{} this week.", "Chip stocks fell, and {}.",
                "It was {}.", "{} fell this week."],
    "blame": ["Fell as {} the shares.", "{}", "Fell as {} worries.", "Fell as CEO Musk {} worries.",
              "Fell, {}.", "Fell as Musk {} the shares.", "Fell as {}.", "Fell {}."],
    "direction": ["CRM {} after its results.", "ORCL {} after its results.", "CRM {}.", "ORCL {}.",
                  "{}", "Technology stocks fell, {} CRM.", "ORCL rose {} CRM fell.",
                  "ORCL, {} CRM rose.", "CRM rose{} ORCL rose too.", "ORCL fell {} CRM.",
                  "CRM rose after its results {} ORCL fell."],
    "group": ["{} rose this week.", "{} rose.", "The {} rose.", "{}"],
    "event_said": ["Fell after {}.", "Fell as {}.", "Fell after the company {}.", "{}",
                   "Fell as {} this week."],
    "event_carried": ["Shares fell after {}.", "Shares fell as {}.", "{}",
                      "Shares fell after the company {}."],
    "cue": ["AI{} after its results.", "AI{}.", "NOW{} after its results.",
            "AI {} after its results."],
    "reported": ["ORCL{} sales rose.", "Fell after ORCL{} sales rose.", "ORCL{} rose.",
                 "CRM{} fell.", "ORCL{}, and sales rose."],
    "pronoun": ["CRM topped forecasts,{} fell.", "CRM topped forecasts{} fell.",
                "CRM topped forecasts, {} fell.", "ORCL missed forecasts,{} rose."],
    "price_object": ["CRM saw worries hurt{}.", "CRM saw orders lift{}.", "ORCL saw orders lift{}.",
                     "CRM saw worries hurt{} lower."],
    "other_subject": ["Rose as {} hit a record high.", "Rose as {} reached a new high.",
                      "Rose as {} rose to a record high."],
    "stock_subject": ["Rose as {} and gold hit a record high.",
                      "Rose as gold and {} hit a record high."],
    "not_a_subject": ["Fell as worries {} CEO Smith hurt the shares.",
                      "Fell as worries{}CEO Smith hurt the shares.",
                      "Fell as worries {} CEO Smith sparked worries."],
    "title": ["Fell as {} Smith triggered worries.", "Fell as {} Smith sparked worries.",
              "Fell as the {} Smith sparked worries."],
    "add_object": ["Rose after it added more{}.", "Rose after it added more {}."],
    "business_object": ["Rose after it said the deal would boost{}.",
                        "Rose after it said the deal would lift{}."],
    "business_subject": ["Rose after it said {}would rise.", "Rose after it said {}would grow.",
                         "Rose after it said {} would rise."],
    "reported_would": ["Rose after the company {}would cut jobs.",
                       "Rose after the company {} would cut jobs.",
                       "Rose after the company {}would cut costs."],
    "literal_tone": ["Fell as {} rose.", "Fell after {}.", "Rose after {}.", "Fell as {}.", "{}",
                     "Fell after {} hit its plants.", "Rose after the Army ordered {}."],
    "group_source": ["{} this week.", "Shares fell as {} fell this week.", "{}",
                     "Shares fell as {}."],
}
_NOSTRIP = {"cue", "reported", "pronoun", "price_object", "add_object", "business_object",
            "business_subject", "reported_would", "not_a_subject"}

# Hand seeds for alternatives no frame above reaches; the swaps spread them to siblings.
_SEEDS: Dict[str, List[str]] = {
    "_BLAME_CAUSE_RE": [
        "Fell as CEO Smith triggered fears of slower sales.",
        "Fell as Chair Jane Smith sparked new worries about demand.",
        "Fell as CEO Smith triggered a sharp selloff.", "Fell as CEO Smith caused the drop.",
        "Fell as CEO Smith triggered a sharp new selloff."],
    "_BLAME_HARM_RE": [
        "Fell as CEO Smith hurt the shares.", "Fell as CEO Smith's comments hurt the shares.",
        "Fell as Chair Jane Smith hurt the shares.", "Fell as CEO Smith hurt its shares.",
        "Fell as CEO Smith hurt the company.", "Fell as CEO Smith hurt their chip stocks.",
        "Fell as CEO Smith hurt the chip shares.",
        "Fell as CEO Smith hurt the big AI chip shares.",
        "Fell as CEO Smith hurt its big AI chip shares."],
    "_BLAME_BEHIND_RE": ["Fell as CEO Smith was behind the drop.",
                         "Fell as Chair Jane Smith was behind the drop."],
    "_CLAUSE_BREAK_RE": ["CRM topped forecasts while rivals fell.",
                         "CRM topped forecasts; rivals fell.",
                         "CRM topped forecasts even as rivals fell."],
    "_ECHO_AFTER_RE": [
        "Rivals fell after their results, and CRM followed suit.",
        "Rivals fell after their results, and CRM did too.",
        "Rivals fell after their results, and CRM did the same.",
        "Rivals fell after their results, and CRM too.",
        "Rivals fell after their results, and CRM likewise.",
        "Rivals fell after their results, and CRM as well.",
        "Rivals rose while CRM did the opposite.", "Rivals rose while CRM went the other way.",
        "Rivals rose while CRM bucked the trend.",
        "Chip stocks fell, and ORCL did the opposite."],
    "_SUBJECT_CUE_RE": ["AI's shares rose after its results.", "AI stock rose after its results.",
                        "NOW pulled back on hiring, and its shares fell.",
                        "NOW pulled back from a deal, and its shares fell."],
    "_STOCK_SUBJECT_RE": ["Rose as shares of gold miners hit a record high.",
                          "Rose as stock in gold miners hit a record high.",
                          "Rose as stocks of gold miners hit a record high.",
                          "Rose as it beat gold to a record high.",
                          "Rose as its price beat gold to a record high."],
    "_PRICE_OBJECT_RE": ["Weak orders hurt the chip shares, and CRM rose.",
                         "CRM saw weak orders hurt the company shares.",
                         "CRM saw weak orders hurt its chip shares.",
                         "CRM saw weak orders hurt their chip shares.",
                         "CRM saw weak orders hurt the sector.",
                         "CRM saw weak orders hurt the big AI chip shares.",
                         "CRM saw weak orders hurt its big AI chip shares."],
    "_MOVE_SPAN_RE": ["Strong orders lifted ORCL.", "Strong orders boosted ORCL.",
                      "Strong orders helped ORCL.", "Strong orders buoyed ORCL.",
                      "Strong orders are lifting ORCL.", "Strong orders lifts ORCL.",
                      "ORCL edged higher thanks to orders.", "ORCL was lifted by strong orders."],
    "_BUSINESS_OBJECT_RE": [
        "Rose after it said the deal would boost its cloud unit earnings.",
        "Rose after it said the deal would boost their cloud unit earnings.",
        "Rose after it said the deal would boost the cloud unit earnings."],
    "_ADD_BUSINESS_OBJECT_RE": ["Rose after it added more data centers."],
    "_PERSON_TITLE_RE": ["Fell as co-founder Smith sparked worries."],
    "_OUTLOOK_RE": ["Fell, with more declines ahead of the holidays.",
                    "Fell, with more losses ahead of the holidays."],
    "_PRICE_ACTION_RE": ["Fell below the previous level.", "Fell below previous level.",
                         "Fell below the level.", "Fell below a level."],
    "_TOPIC_RE": [
        "Rose after the CEO said the firm bought shares of a supplier.",
        "Rose after the CEO says the firm bought shares of a supplier.",
        "Fell after share sales by its CEO.", "Fell after share sales by the CEO.",
        "Fell after share sales by its CEO and a director.",
        "Fell after share sales by the CEO and a director.",
        "Rose after analysts reiterated its long-standing buy call.",
        "Rose after analysts reiterated their long-standing buy call.",
        "Rose after analysts reiterated the long-standing buy call.",
        "Rose after analysts reiterated a long-standing buy call.",
        "Rose after analysts reiterated an earlier buy call.",
        "Rose after the bank reiterated its long-standing strong buy call.",
        "Rose after the bank reiterated its call.",
        "Rose as it made the top ideas list.", "Rose as it made the top picks list."],
    "_GROUP_PATTERNS[group:market]": ["CRM fell; markets rose this week.",
                                      "The market expected sales to rise."],
    "_EVENT_FAMILIES[guidance_down][1]": [
        "Fell after the company cut its full year outlook.",
        "Fell after the company cut their full year outlook.",
        "Fell after the company cut the full year outlook."],
    "_EVENT_FAMILIES[guidance_up][1]": [
        "Rose after the company raised its full year outlook.",
        "Rose after the company raised their full year outlook.",
        "Rose after the company raised the full year outlook."],
}


def _gen(parsed, tgt, greedy=False) -> str:
    """One string the parsed pattern matches, taking every path into group `tgt`; a negative
    lookahead's own text is marked with NUL so a variant can drop it."""
    out = []
    for op, av in parsed:
        if op is _sc.LITERAL:
            out.append(chr(av))
        elif op is _sc.NOT_LITERAL:
            out.append(" " if chr(av) != " " else "a")
        elif op is _sc.ANY:
            out.append(" ")
        elif op is _sc.IN:
            ch, neg, nospace = None, False, False
            for o, a in av:
                if o is _sc.NEGATE:
                    neg = True
                    continue
                if neg and ((o is _sc.LITERAL and a == 32)
                            or (o is _sc.CATEGORY and a == _sc.CATEGORY_SPACE)):
                    nospace = True
                if o is _sc.LITERAL:
                    ch = chr(a)
                    break
                if o is _sc.RANGE:
                    ch = chr(a[0])
                    break
                if o is _sc.CATEGORY:
                    ch = {_sc.CATEGORY_SPACE: " ", _sc.CATEGORY_DIGIT: "1",
                          _sc.CATEGORY_WORD: "a"}.get(a, "a")
                    break
            out.append(("a" if nospace else " ") if neg else (ch or "a"))
        elif op in (_sc.MAX_REPEAT, _sc.MIN_REPEAT):
            lo, hi, sub = av
            n = max(lo, 1 if (_has(sub, tgt) or (greedy and hi >= 1)) else 0)
            out.append(_gen(sub, tgt, greedy) * n)
        elif op is _sc.SUBPATTERN:
            out.append(_gen(av[-1], tgt, greedy))
        elif op is _sc.BRANCH:
            br = next((b for b in av[1] if _has(b, tgt)), av[1][0])
            out.append(_gen(br, tgt, greedy))
        elif op is _sc.CATEGORY:
            out.append({_sc.CATEGORY_SPACE: " ", _sc.CATEGORY_DIGIT: "1",
                        _sc.CATEGORY_WORD: "a"}.get(av, ""))
        elif op in (_sc.ASSERT, _sc.ASSERT_NOT):
            if _has(av[1], tgt):
                out.append(_gen(av[1], tgt, greedy) + ("\x00" if op is _sc.ASSERT_NOT else ""))
    return "".join(out)


def _has(parsed, tgt) -> bool:
    for op, av in parsed:
        if op is _sc.SUBPATTERN:
            if av[0] == tgt or _has(av[-1], tgt):
                return True
        elif op is _sc.BRANCH:
            if any(_has(b, tgt) for b in av[1]):
                return True
        elif op in (_sc.MAX_REPEAT, _sc.MIN_REPEAT):
            if _has(av[2], tgt):
                return True
        elif op in (_sc.ASSERT, _sc.ASSERT_NOT):
            if _has(av[1], tgt):
                return True
    return False


def _examples(rx, lo, hi, k) -> List[str]:
    """Strings of the whole pattern that go through alternative k."""
    p = rx.pattern
    a, b = alts(p, lo, hi)[k]
    try:
        st = _sp.parse(p[:a] + "(?P<TGTX>" + p[a:b] + ")" + p[b:], rx.flags)
        gid = (st.state if hasattr(st, "state") else st.pattern).groupdict["TGTX"]
    except Exception:  # noqa: BLE001 — a pattern the parser cannot mark has no example
        return []
    out: List[str] = []
    for greedy in (False, True):
        ex = _gen(st, gid, greedy)
        for v in (ex.replace("\x00", ""), ex.replace("\x00", " "),
                  re.sub(r"\x00a(?=\W|$)", "", ex), re.sub(r"\x00\w+", "", ex)):
            if v not in out:
                out.append(v)
    return out


def _own_examples(p, a, b, flags) -> List[str]:
    """Strings of alternative p[a:b] alone."""
    try:
        st = _sp.parse(p[a:b], flags)
    except Exception:  # noqa: BLE001
        return []
    out: List[str] = []
    for greedy in (False, True):
        try:
            ex = _gen(st, -1, greedy)
        except Exception:  # noqa: BLE001
            continue
        for v in (ex.replace("\x00", ""), re.sub(r"\x00\w+", "", ex)):
            v = re.sub(r"\s+", " ", v)
            if v not in out:
                out.append(v)
    return out


def _flips(kind, name, mut, c) -> bool:
    try:
        v0 = verdict(kind, name, c)
    except Exception:  # noqa: BLE001
        return False
    return v0 != mutant_verdict(kind, name, mut, c)


def _search(name, rx, kind, lo, hi, k, mut) -> Optional[str]:
    seen: List[str] = []
    for ex in _examples(rx, lo, hi, k):
        ex = re.sub(r"\s+", " ", ex)
        if kind not in _NOSTRIP:
            ex = ex.strip()
        for wrap in _WRAPS[kind]:
            for c in (wrap.format(ex),
                      wrap.format(ex[:1].upper() + ex[1:]) if wrap.startswith("{}") else None):
                for cand in ((c, c[:-1]) if c and c.endswith(".") else (c,)):
                    if cand and cand not in seen:
                        seen.append(cand)
                        if _flips(kind, name, mut, cand):
                            return cand
    return None


def _substitute(name, rx, kind, lo, hi, k, mut, pool) -> Optional[str]:
    """A working case of the same group, its group text swapped for this alternative's."""
    p = rx.pattern
    try:
        marked = re.compile(p[:lo] + "(?P<GRPX>" + p[lo:hi] + ")" + p[hi:], rx.flags)
    except re.error:
        return None
    mine = _own_examples(p, *alts(p, lo, hi)[k], rx.flags)
    for c in pool:
        for m in marked.finditer(c):
            if m.start("GRPX") < 0:
                continue
            for ex in mine:
                cand = c[:m.start("GRPX")] + ex + c[m.end("GRPX"):]
                if m.start("GRPX") == 0 and cand[:1].islower():
                    cand = cand[:1].upper() + cand[1:]
                if cand != c and _flips(kind, name, mut, cand):
                    return cand
    return None


def _sibling_swap(name, rx, kind, lo, hi, k, mut, pool) -> Optional[str]:
    """A case holding a sibling alternative's text (also inside a lookaround), swapped."""
    p = rx.pattern
    spans = alts(p, lo, hi)
    mine = _own_examples(p, *spans[k], rx.flags)
    for k2, (a2, b2) in enumerate(spans):
        if k2 == k:
            continue
        for e2 in _own_examples(p, a2, b2, rx.flags):
            e2 = e2.strip()
            if len(e2) < 2:
                continue
            for c in pool:
                for m in re.finditer(r"(?<!\w)" + re.escape(e2) + r"(?!\w)", c, re.I):
                    for ex in mine:
                        cand = c[:m.start()] + ex.strip() + c[m.end():]
                        if cand != c and _flips(kind, name, mut, cand):
                            return cand
    return None


def generate(only: Sequence[str] = ()) -> Tuple[Dict[str, List[list]], Dict[str, List[str]]]:
    """{pattern: [[group, alternative, alternative text, case], …]} and what nothing pins."""
    cases: Dict[str, List[list]] = {}
    missing: Dict[str, List[str]] = {}
    for name, rx in sorted(patterns().items()):
        kind = kind_of(name)
        if kind is None or (only and name not in only):
            continue
        p, entries, found_cases, miss = rx.pattern, [], [], []
        seeds = list(_SEEDS.get(name, ()))
        for g, (lo, hi) in enumerate(groups(p)):
            for k, (a, b) in enumerate(alts(p, lo, hi)):
                mut = mutant(rx, lo, hi, k)
                pool = found_cases + [x for x in seeds if x not in found_cases]
                hit = next((c for c in pool if _flips(kind, name, mut, c)), None)
                hit = (hit or _search(name, rx, kind, lo, hi, k, mut)
                       or _substitute(name, rx, kind, lo, hi, k, mut, pool)
                       or _sibling_swap(name, rx, kind, lo, hi, k, mut, pool))
                if hit is None:
                    miss.append(p[a:b])
                    continue
                if hit not in found_cases:
                    found_cases.append(hit)
                entries.append([g, k, p[a:b], hit])
        if entries:
            cases[name] = entries
        if miss:
            missing[name] = miss
    return cases, missing


if __name__ == "__main__":
    args = sys.argv[1:]
    if args not in (["--write"], ["--check"]):
        sys.exit("usage: tests/_digest_writing_guard.py --write | --check")
    built, unpinned = generate()
    for n, alts_ in unpinned.items():
        print(f"UNPINNED {n}: {alts_}")
    print(f"{sum(map(len, built.values()))} alternatives pinned, "
          f"{sum(map(len, unpinned.values()))} not")
    if args == ["--write"]:
        FIXTURE.write_text(json.dumps({"version": 1, "patterns": built}, indent=1,
                                      ensure_ascii=False) + "\n")
        print(f"wrote {FIXTURE}")
    sys.exit(1 if unpinned else 0)
