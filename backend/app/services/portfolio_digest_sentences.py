"""Weekly AI portfolio digest — the SENTENCES code writes and the model only picks (pure).

Owner 2026-12-12: "Code writes, AI picks". Every sentence of the snapshots section's AI Insight
is written HERE, in fixed words, from the same comparison the section's rows show
(`portfolio_digest_facts.snapshot_changes`); the model returns sentence ids only and
`PortfolioDigestService` validates them against this catalogue. No free model text reaches the
card, so there is nothing to scan for a false claim. (It replaced `portfolio_digest_claims`, a
word scan over free English that seven review rounds never made converge — SYSTEM_DESIGN_
GUIDELINES §9c.1c.)

Owner 2026-12-12 ("All 5, fixed wording"): the five Snapshot points include Price and Insiders &
Ownership. They reach the digest ONLY through these code-written sentences, never as model words
(portfolio Cay AI chat still reads only the three `QUALITY_DIMENSIONS`).

The kinds, in catalogue order:

  first      "There is no earlier summary for this portfolio yet, so changes show from next
             week."
  no_points  "The last summary kept no Snapshot ratings to compare, so changes show from next
             week." (earlier summaries exist, but none kept its ratings)
  change     one per point that moved: "The Profitability rating moved up from Soft to
             Moderate." (always "the … rating": "Price moved up" read as a price rise) · a point
             no holding is rated on now: "No holding is rated on Growth now; it was Soft in the
             last summary."
  same       "The Price and Financial Health ratings stayed at the same level." (some moved) ·
             "Every Snapshot point is at the same level as in the last summary." (none moved —
             the POINTS; a holding's own rating may still have moved inside an unchanged level)
  driver     what moved a point, at most `DRIVERS_PER_AXIS` per point: a holding's own rating
             ("NVDA's Profitability rating moved from Moderate to Solid."), a holding that has an
             amount now or no longer has one (never "added" or "no longer in the portfolio": a
             holding whose amount was cleared is still listed there), one that now counts or no
             longer counts, a larger or smaller share of the largest holdings' value
  meaning    what a move says about the rated stocks, from what the rating measures: one per
             point and direction, offered only when the companies' own ratings moved the point.
             Price adds that it is not a fair-value estimate.
  unknown    "Some ratings could not be read just now, so those points are not compared."
  baseline   "The last summary could not be read just now, so no point is compared."

The model still picks `change` sentences (what moved first, then why), but the card does not show
them: each moved point is its own row there ("Moderate → Solid"; owner 2026-12-18). `with_reasons`
puts the point's largest driver in their place, with the `meaning` after it. A meaning never
stands alone: "On average, the rated stocks now show higher margins …" was the whole Insight in a
week when no company had changed and only one amount had been cleared (app check 2026-12-27). Every
text, a saved one included, goes through `current_text`, which holds the same rule.

"Every Snapshot point is at the same level …" is said only when ALL five points were compared and
none moved; otherwise the points that stayed are named. The first / no_points / baseline line,
when there is one, always leads the AI Insight (`with_required`): it is what the rows' missing
comparison means.

Every sentence also passes the digest's advice scan (`portfolio_ai_compliance.scan_digest_fields`);
one that does not is a code bug or an odd ticker: it is dropped and logged (`SENTENCE_REFUSED`),
never shown.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from app.schemas.portfolio_digest import TREND_DOWN, TREND_SAME, TREND_UP, DigestRowResponse
from app.services import portfolio_digest_facts as facts_mod
from app.services.portfolio_ai_compliance import scan_digest_fields, violation_codes

logger = logging.getLogger(__name__)

KIND_FIRST = "first"
KIND_CHANGE = "change"
KIND_SAME = "same"
KIND_DRIVER = "driver"
KIND_MEANING = "meaning"
KIND_UNKNOWN = "unknown"
KIND_NO_BASELINE = "baseline"
KIND_NO_POINTS = "no_points"
# Always shown when present (`with_required`): each explains why the rows compare nothing.
REQUIRED_KINDS = (KIND_FIRST, KIND_NO_POINTS, KIND_NO_BASELINE)

# Sentences the AI Insight shows at most (above the five rows).
MAX_PICKS = 3

# What a move on each point says about the rated stocks (owner 2026-12-12: "explain simply these
# change. how it effect on the portfolio"), from what each Snapshot rating measures
# (`*_snapshot_service`). The lawyer reads these ten (documents/OWNER_TASKS.md).
MEANINGS: Dict[Tuple[str, str], str] = {
    ("profitability", TREND_UP):
        "On average, the rated stocks now show higher margins and returns on capital against "
        "their sectors.",
    ("profitability", TREND_DOWN):
        "On average, the rated stocks now show lower margins and returns on capital against "
        "their sectors.",
    ("growth", TREND_UP):
        "On average, the rated stocks now show faster growth in sales, earnings and cash flow "
        "against their sectors.",
    ("growth", TREND_DOWN):
        "On average, the rated stocks now show slower growth in sales, earnings and cash flow "
        "against their sectors.",
    ("price", TREND_UP):
        "On average, the rated stocks now trade at lower valuation multiples, such as P/E, "
        "against their peers. Price is not a fair-value estimate.",
    ("price", TREND_DOWN):
        "On average, the rated stocks now trade at higher valuation multiples, such as P/E, "
        "against their peers. Price is not a fair-value estimate.",
    # Health: not "against their sectors" — only some of its checks use a sector median.
    ("health", TREND_UP):
        "On average, the rated stocks now score better on balance-sheet checks such as debt "
        "and short-term liquidity.",
    ("health", TREND_DOWN):
        "On average, the rated stocks now score worse on balance-sheet checks such as debt "
        "and short-term liquidity.",
    # Ownership rates four things: how much insiders and institutions own (the levels) and
    # their recent net share activity (insiders over 12 months, institutions over 8 quarters) —
    # not purchases alone, and not one "past year" (2026-12-12 review).
    ("ownership", TREND_UP):
        "On average, the rated stocks now score higher on how much insiders and institutions "
        "own and on their recent net share purchases.",
    ("ownership", TREND_DOWN):
        "On average, the rated stocks now score lower on how much insiders and institutions "
        "own and on their recent net share purchases.",
}

# ("first" is a number word to the advice scan.)
FIRST_SUMMARY_TEXT = ("There is no earlier summary for this portfolio yet, so changes show from "
                      "next week.")
NO_POINTS_TEXT = ("The last summary kept no Snapshot ratings to compare, so changes show from "
                  "next week.")
# The POINTS, not the holdings' own ratings: one holding up and another down can leave a point's
# level where it was (2026-12-12 review). ("five" is a number word to the advice scan.)
NOTHING_CHANGED_TEXT = "Every Snapshot point is at the same level as in the last summary."
UNKNOWN_TEXT = "Some ratings could not be read just now, so those points are not compared."
NO_BASELINE_TEXT = "The last summary could not be read just now, so no point is compared."

_MOVED = (TREND_UP, TREND_DOWN)


@dataclass(frozen=True)
class Sentence:
    id: str              # "S1".. in catalogue order
    kind: str            # KIND_*
    axis: Optional[str]  # the Snapshot point it is about (None for first / same / unknown)
    text: str


Catalogue = Tuple[Sentence, ...]


def join_names(names: Sequence[str]) -> str:
    """"A" · "A and B" · "A, B and C"."""
    items = [n for n in names if n]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _level(level: int) -> str:
    return facts_mod.LEVEL_NAMES.get(level, "")


def change_text(c: "facts_mod.AxisChange") -> Optional[str]:
    """A point's move in fixed words; None when it did not move (or no rating either time)."""
    if c.state in _MOVED and _level(c.then_level) and _level(c.now_level):
        word = "up" if c.state == TREND_UP else "down"
        return (f"The {c.label} rating moved {word} from {_level(c.then_level)} to "
                f"{_level(c.now_level)}.")
    if c.state == facts_mod.STATE_NOT_RATED and _level(c.then_level):
        return (f"No holding is rated on {c.label} now; it was {_level(c.then_level)} in the "
                f"last summary.")
    return None


def driver_text(label: str, d: "facts_mod.Driver") -> Optional[str]:
    """One driver of a point's move, in fixed words; None for a driver it cannot state."""
    old, new = _level(d.old), _level(d.new)
    if d.kind == facts_mod.DRIVER_RATING and old and new:
        return f"{d.ticker}'s {label} rating moved from {old} to {new}."
    # Only a holding with an amount is known here, so these two speak of the amount: true of a
    # holding that came or left, and of one whose amount was typed in or cleared.
    if d.kind == facts_mod.DRIVER_ADDED and new:
        return f"{d.ticker}, which had no amount in the last summary, is rated {new} on {label}."
    if d.kind == facts_mod.DRIVER_REMOVED and old:
        return (f"{d.ticker} no longer has an amount in this portfolio; it was rated {old} on "
                f"{label}.")
    if d.kind == facts_mod.DRIVER_NOW_COUNTS and new:
        return f"{d.ticker} now counts on {label}, rated {new}."
    if d.kind == facts_mod.DRIVER_NO_LONGER_COUNTS and old:
        return f"{d.ticker} no longer counts on {label}; it was rated {old}."
    if d.kind == facts_mod.DRIVER_WEIGHT and new and d.larger is not None:
        size = "larger" if d.larger else "smaller"
        # The weights are shares of the LARGEST holdings' value (the radar's considered set),
        # not of the whole portfolio.
        return (f"{d.ticker} now makes up a {size} share of the largest holdings' value; "
                f"it is rated {new} on {label}.")
    return None


def _texts(changes: Sequence["facts_mod.AxisChange"]) -> List[Tuple[str, Optional[str], str]]:
    """(kind, axis, text) in catalogue order."""
    out: List[Tuple[str, Optional[str], str]] = []
    if any(c.state == facts_mod.STATE_FIRST for c in changes):
        out.append((KIND_FIRST, None, FIRST_SUMMARY_TEXT))
    if any(c.state == facts_mod.STATE_NO_POINTS for c in changes):
        out.append((KIND_NO_POINTS, None, NO_POINTS_TEXT))
    for c in changes:
        text = change_text(c)
        if text:
            out.append((KIND_CHANGE, c.key, text))
    same = [c for c in changes if c.state == TREND_SAME]
    if same:
        if len(same) == len(facts_mod.SNAPSHOT_AXES) == len(changes):
            out.append((KIND_SAME, None, NOTHING_CHANGED_TEXT))
        else:
            names = join_names([c.label for c in same])
            noun = "rating" if len(same) == 1 else "ratings"
            out.append((KIND_SAME, None, f"The {names} {noun} stayed at the same level."))
    moved = [c for c in changes if c.state in _MOVED]
    for c in moved:
        for d in c.drivers[:facts_mod.DRIVERS_PER_AXIS]:
            text = driver_text(c.label, d)
            if text:
                out.append((KIND_DRIVER, c.key, text))
    for c in moved:
        # A meaning speaks about the companies, so it is offered only when their own ratings
        # moved the point, never for an amount added, cleared or changed in the portfolio.
        companies = (c.by_companies and c.drivers
                     and c.drivers[0].kind == facts_mod.DRIVER_RATING)
        meaning = MEANINGS.get((c.key, c.state)) if companies else None
        if meaning:
            out.append((KIND_MEANING, c.key, meaning))
    if any(c.state == facts_mod.STATE_UNKNOWN for c in changes):
        out.append((KIND_UNKNOWN, None, UNKNOWN_TEXT))
    if any(c.state == facts_mod.STATE_NO_BASELINE for c in changes):
        out.append((KIND_NO_BASELINE, None, NO_BASELINE_TEXT))
    return out


def build_catalogue(facts: "facts_mod.DigestFacts", ctx: str = "") -> Catalogue:
    """Every sentence the AI Insight may show, each with its id. A sentence the advice scan
    refuses is dropped and logged (a code bug or an odd ticker), never offered."""
    kept: List[Sentence] = []
    for kind, axis, text in _texts(facts.changes):
        problems = scan_digest_fields({"insight": text}, ("insight",), held=facts.held,
                                      facts_spans=facts.spans)
        if problems:
            logger.error("[portfolio_digest] SENTENCE_REFUSED kind=%s axis=%s codes=%s %s",
                         kind, axis, violation_codes(problems), ctx)
            continue
        kept.append(Sentence(f"S{len(kept) + 1}", kind, axis, text))
    return tuple(kept)


def by_id(catalogue: Catalogue) -> Dict[str, Sentence]:
    return {s.id: s for s in catalogue}


def catalogue_payload(catalogue: Catalogue) -> List[Dict[str, str]]:
    """What the model reads: each sentence as {id, text}, in code order."""
    return [{"id": s.id, "text": s.text} for s in catalogue]


def default_pick(catalogue: Catalogue) -> List[str]:
    """Code's own choice when the model's picks are unusable (and the whole insight when there
    is nothing to choose): the first MOVED point's change (one with a driver or a meaning — a point
    that is no longer rated has neither, so it comes only when nothing moved; 2026-12-12 review),
    its first driver and its meaning; with nothing moved, the first-summary / nothing-changed
    lines, then the unknown line. At most `MAX_PICKS`."""
    changes = [s for s in catalogue if s.kind == KIND_CHANGE]
    if changes:
        moved = {s.axis for s in catalogue if s.kind in (KIND_DRIVER, KIND_MEANING)}
        lead = next((s for s in changes if s.axis in moved), changes[0])
        axis = lead.axis
        picks = [lead]
        picks += [s for s in catalogue if s.kind == KIND_DRIVER and s.axis == axis][:1]
        picks += [s for s in catalogue if s.kind == KIND_MEANING and s.axis == axis][:1]
        picks += [s for s in catalogue if s.kind == KIND_UNKNOWN]
        return [s.id for s in picks[:MAX_PICKS]]
    picks = [s for s in catalogue
             if s.kind in (KIND_FIRST, KIND_NO_POINTS, KIND_SAME, KIND_UNKNOWN, KIND_NO_BASELINE)]
    return [s.id for s in picks[:MAX_PICKS]]


def with_required(catalogue: Catalogue, ids: Sequence[str]) -> List[str]:
    """`ids` (the model's picks, already validated) with the catalogue's REQUIRED_KINDS sentence
    leading, once, at most `MAX_PICKS` in all (2026-12-12 review: the model could leave out the
    first-summary line, and the rows then showed bare levels with nothing saying why). Such a
    sentence exists only when no point is compared, so nothing the model chose about a moved
    point is ever cut for it."""
    required = [s.id for s in catalogue if s.kind in REQUIRED_KINDS]
    out = required + [i for i in ids if i not in required]
    return out[:MAX_PICKS]


def needs_choice(catalogue: Catalogue) -> bool:
    """Whether there is anything for the model to choose: more sentences than `default_pick`
    would show, or a moved point (whose order of sentences the model decides)."""
    return any(s.kind in (KIND_CHANGE, KIND_DRIVER, KIND_MEANING) for s in catalogue)


def picks_to_text(catalogue: Catalogue, ids: Sequence[str]) -> str:
    """The AI Insight: the picked sentences, in the given order, joined by spaces."""
    index = by_id(catalogue)
    return " ".join(index[i].text for i in ids if i in index)


_AXIS_OF_LABEL: Dict[str, str] = {label: key for key, label in facts_mod.SNAPSHOT_AXES}
_LEVEL_WORDS = "|".join(facts_mod.LEVEL_NAMES.values())
# `change_text`'s moved wording, exactly (a test runs every point and level through both).
_MOVED_SENTENCE_RE = re.compile(
    "The (" + "|".join(re.escape(label) for label in _AXIS_OF_LABEL) + ") rating moved (up|down) "
    f"from (?:{_LEVEL_WORDS}) to (?:{_LEVEL_WORDS})\\.")


def without_row_repeats(text: str, rows: Sequence[DigestRowResponse]) -> str:
    """The AI Insight without the sentences its own rows already show (owner 2026-12-18): "The
    Growth rating moved up from Moderate to Solid." is the Growth row, so the sentence is replaced
    by what that move says (`MEANINGS`), or dropped when the text already says it. A sentence with
    no moved row for it stays. One for one, so the Insight never grows past its picks. Pure; also
    run on a saved summary's text."""
    shown = {(row.label, row.trend) for row in rows if row.trend in _MOVED}
    said = text

    def swap(m: "re.Match[str]") -> str:
        nonlocal said
        trend = TREND_UP if m.group(2) == "up" else TREND_DOWN
        if (m.group(1), trend) not in shown:
            return m.group(0)
        meaning = MEANINGS.get((_AXIS_OF_LABEL[m.group(1)], trend), "")
        if not meaning or meaning in said:
            return ""
        said += meaning
        return meaning

    return re.sub(r"\s+", " ", _MOVED_SENTENCE_RE.sub(swap, text)).strip()


def _company_moved(text: str, axis: str) -> bool:
    """Whether `text` names a company whose own rating on this point moved (`driver_text`)."""
    return f"'s {facts_mod.SNAPSHOT_LABELS[axis]} rating moved from " in text


def _cause_words(s: Sentence) -> str:
    """A driver's words up to the rating. A holding that came, left or weighs more has the same
    ones on every point it moved ("INTC no longer has an amount in this portfolio; it was")."""
    return s.text.split(" rated ", 1)[0]


def with_reasons(catalogue: Catalogue, ids: Sequence[str]) -> List[str]:
    """`ids` with the reason in place of the move: a moved point's change, or its meaning, becomes
    that point's largest driver, and its meaning follows when there is room. Drivers come first,
    so a meaning is never shown without its company (at most `MAX_PICKS` in all). A move with no
    driver to name is left out: its row shows it. A cause that reads the same on two points is
    said once; the second point gives its next driver instead."""
    index = by_id(catalogue)
    drivers = [s for s in catalogue if s.kind == KIND_DRIVER]
    picked: List[Sentence] = []
    points: List[str] = []               # the moved points named, in the order picked
    for s in (index[i] for i in ids if i in index):
        options = [s]
        if s.kind == KIND_MEANING or (
                s.kind == KIND_CHANGE and _MOVED_SENTENCE_RE.fullmatch(s.text)):
            points.append(s.axis)
            options = [d for d in drivers if d.axis == s.axis]
        said = {_cause_words(p) for p in picked if p.kind == KIND_DRIVER and p.axis != s.axis}
        reason = next((o for o in options
                       if o.kind != KIND_DRIVER or _cause_words(o) not in said), None)
        if reason is not None and reason not in picked:
            picked.append(reason)
    picked = picked[:MAX_PICKS]
    for axis in dict.fromkeys(points):
        meaning = next((s for s in catalogue if s.kind == KIND_MEANING and s.axis == axis), None)
        at = next((n for n, p in enumerate(picked)
                   if p.axis == axis and _company_moved(p.text, axis)), None)
        if meaning is not None and at is not None and len(picked) < MAX_PICKS:
            picked.insert(at + 1, meaning)
    return [s.id for s in picked]


def without_unproven_meanings(text: str) -> str:
    """`text` without a meaning that nothing in it supports: what a move says about the companies
    is kept only beside a company whose own rating on that point moved."""
    for (axis, _), meaning in MEANINGS.items():
        if meaning in text and not _company_moved(text, axis):
            text = text.replace(meaning, " ")
    return re.sub(r"\s+", " ", text).strip()


# Driver wordings of the summaries saved before 2026-12-28 → today's (`driver_text`). The old ones
# were also said of a holding that was still listed, only without its amount.
_REWORDED: Dict[str, str] = {
    ", added since the last summary, is rated ":
        ", which had no amount in the last summary, is rated ",
    ", no longer in the portfolio, was rated ":
        " no longer has an amount in this portfolio; it was rated ",
}


def current_text(text: str, rows: Sequence[DigestRowResponse]) -> str:
    """The AI Insight as it may be shown, for a new answer and for a saved summary alike: today's
    wording, nothing its rows already show, no meaning without its cause. "" when nothing is
    left."""
    for old, new in _REWORDED.items():
        text = text.replace(old, new)
    return without_unproven_meanings(without_row_repeats(text, rows))
