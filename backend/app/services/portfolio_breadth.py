"""
Portfolio breadth score v2 — the fixed-scale diversification math, pure (no I/O).

Owner 2026-12-10: "Fixed-scale breadth (Recommended)" and "20 holdings / 6 sectors, 60/40
(Recommended)". The v1 score (normalized HHI over the buckets HELD) read two equal holdings
as 100 "Excellent"; v2 measures BREADTH on a fixed scale instead:

  Holdings Spread (60 pts) = ln(N) / ln(20)   N = 1 / HHI over positions (effective count)
  Sector Spread   (40 pts) = ln(S) / ln(6)    S = 1 / HHI over known sector groups

each clamped to [0, 1] and snapped to integer micro-units, then turned into points with
integer half-up arithmetic, so no float survives into the last step and the iOS mirror
(`DiversificationBreadth.swift`, iOS phase) can reproduce every point exactly.

* KNOWN groups are the equity sectors (as the service normalises them) plus "Crypto" (one
  asset-class group). UNKNOWN value (no sector, a placeholder, an un-split fund, an index,
  a commodity) is folded into the LARGEST known group: the pessimistic assignment, so the
  sector score is a lower bound that never overstates breadth.
* EXCLUDED value (named non-equity fund slices: "Bonds", "Commodities", "Currencies") is
  left out of sector breadth; the sector score is computed over the remaining value.
* When no known group remains (100% bonds, or every sector unknown) the Sector Spread bar
  is omitted and Holdings Spread takes all 100 points (the v1 `_BUDGETS_NO_CAP` fold).
* Size (market cap) is display-only: it earns no points.

Documented NON-monotone cases (pinned by tests, not accidents): adding a holding to an
EXISTING group, or one whose sector is unknown, can lower the total (6 equal holdings in
5 sectors read 70 "Well diversified"; a 7th equal one in the largest sector reads 69); and
the FIRST known group can lower it too (the 100-point fold ends). Only a new holding in a
NEW group, no bigger than 1/(n+1) of the book, in a book that already has a known group,
is provably monotone (P1).

Every sum is taken in ASCENDING order (`sorted_sum`, an explicit loop, never `sum()` —
compensated in Python 3.12+) so Python and Swift add in the same order whatever order the
holdings arrive in. The vectors in `tests/data/portfolio_breadth_vectors_v2.json` are the
contract the Swift mirror replays.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

# ── Constants (the one place they live; the iOS mirror copies these values) ─────────────

SCORING_VERSION = 2

TARGET_EFFECTIVE_HOLDINGS = 20.0
TARGET_EFFECTIVE_SECTORS = 6.0

# Qualities are integers in [0, QUALITY_SCALE] ("micro-units").
QUALITY_SCALE = 1_000_000

POSITION_KEY = "position"
SECTOR_KEY = "sector"
POSITION_LABEL = "Holdings Spread"
SECTOR_LABEL = "Sector Spread"
POSITION_BUDGET = 60
SECTOR_BUDGET = 40
# Holdings Spread's budget when no sector group is known (the Sector Spread bar is omitted).
POSITION_BUDGET_ALONE = POSITION_BUDGET + SECTOR_BUDGET

# (key, label, max points) for the two bars, in display order.
BUDGETS: Tuple[Tuple[str, str, int], ...] = (
    (POSITION_KEY, POSITION_LABEL, POSITION_BUDGET),
    (SECTOR_KEY, SECTOR_LABEL, SECTOR_BUDGET),
)

# The five verdict strings and their lower bounds (unchanged from v1).
MESSAGE_BANDS: Tuple[Tuple[int, str], ...] = (
    (85, "Excellent diversification"),
    (70, "Well diversified"),
    (55, "Moderately diversified"),
    (40, "Somewhat concentrated"),
)
MESSAGE_FLOOR = "Highly concentrated"

ZONE_BANDS: Tuple[Tuple[int, str], ...] = ((70, "green"), (40, "yellow"))
ZONE_FLOOR = "red"

# The asset-class group a coin (or a crypto fund) joins. Equal to the service's
# `CRYPTO_BUCKET` (pinned by a test).
CRYPTO_GROUP = "Crypto"


# ── Arithmetic ───────────────────────────────────────────────────────────────────────────


def sorted_sum(xs: Iterable[float]) -> float:
    """Σ xs added in ascending order — the same order in Python and Swift, whatever order
    the inputs arrive in. An explicit loop: `sum()` is compensated from Python 3.12, which
    Swift's `reduce` is not."""
    total = 0.0
    for x in sorted(xs):
        total += x
    return total


def round_half_up(x: float) -> int:
    """Schoolbook rounding (.5 goes UP) for a non-negative number.

    Python's ``round`` rounds .5 to EVEN, while the iOS offline mirror uses Swift's
    ``.rounded()`` (.5 away from zero), so the same holdings could read one point apart
    online and offline ($1k / $3k / $6k: 40 vs 41). Both sides use this rule."""
    return int(math.floor(x + 0.5))


def hhi(weights: Iterable[float]) -> float:
    """Herfindahl-Hirschman Index Σ wᵢ², summed in ascending order."""
    return sorted_sum(w * w for w in weights)


def effective_count(weights: Iterable[float]) -> float:
    """1 / HHI — how many equal parts the weights behave like (0.0 for no weight)."""
    h = hhi(weights)
    return (1.0 / h) if h > 0 else 0.0


def quality_micro(n: float, target: float) -> int:
    """ln(n) / ln(target) in micro-units, clamped to [0, QUALITY_SCALE].

    0 for n <= 1 (one part, or nothing) and for a non-finite n. Snapped with
    floor(q * scale + 0.5) — Swift: ``Int((q * Double(qualityScale) + 0.5).rounded(.down))``."""
    if not isinstance(n, (int, float)) or not math.isfinite(n) or n <= 1.0:
        return 0
    q = math.log(n) / math.log(target)
    micro = math.floor(q * QUALITY_SCALE + 0.5)
    return int(max(0, min(QUALITY_SCALE, micro)))


def points(q_micro: int, budget: int) -> int:
    """Integer half-up: round(q / scale * budget) with no float in the step."""
    return (q_micro * budget + QUALITY_SCALE // 2) // QUALITY_SCALE


def ratio_pct(earned: int, max_points: int) -> int:
    """round_half_up(earned / max_points * 100) in integers (0 when max_points is 0)."""
    if max_points <= 0:
        return 0
    return (200 * earned + max_points) // (2 * max_points)


def zone(ratio_0_100: int) -> str:
    """Colour band for a 0..100 ratio."""
    for floor_value, name in ZONE_BANDS:
        if ratio_0_100 >= floor_value:
            return name
    return ZONE_FLOOR


def message(score: int) -> str:
    """The neutral verdict for a 0..100 score (no advice)."""
    for floor_value, text in MESSAGE_BANDS:
        if score >= floor_value:
            return text
    return MESSAGE_FLOOR


def pessimistic_sector_weights(known: Mapping[str, float], unknown: float) -> List[float]:
    """The known group weights with ``unknown`` added to the LARGEST known group.

    That assignment is the HHI maximum over every way the unknown value could really be
    split (HHI is convex), so the sector score it yields never overstates breadth. Ties for
    the largest are broken by name; the HHI is the same whichever tied group takes it.
    With no known group: ``[unknown]`` when it is positive, else ``[]``."""
    if not known:
        return [unknown] if unknown > 0 else []
    top = min(known.items(), key=lambda kv: (-kv[1], kv[0]))[0]
    return [w + unknown if name == top else w for name, w in known.items()]


def position_key(ticker: str) -> str:
    """The key a holding (or a fund constituent) is merged under: upper-cased, with the
    class-share punctuation unified (BRK.B ↔ BRK-B, BRK/B)."""
    return str(ticker or "").strip().upper().replace(".", "-").replace("/", "-")


def _finite_positive(x: object) -> bool:
    return (isinstance(x, (int, float)) and not isinstance(x, bool)
            and math.isfinite(x) and x > 0)


# ── Detail-line text (facts only, never advice) ─────────────────────────────────────────


def pct_text(weight: float, *, is_whole: bool) -> str:
    """A 0..1 weight as a whole-number percent that never overstates: a slice that is not
    the whole book never reads "100%", and a non-zero slice never reads "0%".

    ``is_whole`` = the slice is the ONLY one in its group — decided by structure, the way
    the app decides it (`DiversificationCard.shareText(_:isWhole:)`: the slice count), never
    by how close the weight is to 1. An epsilon swallowed a sliver of 1e-10 of the book
    that the app still listed, so the reason line read "100%" under a legend reading ">99%".

    Rounded from the SAME 1-decimal percent the response carries (``round(w * 100, 1)``),
    because the app rounds that number, not the raw weight: 40.46 % is sent as 40.5 and the
    legend reads "41%", so the reason line above it must read "41%" too, never "40%".
    `DiversificationCard.shareText` is the app's half of this rule."""
    p = round(weight * 100.0, 1)
    if p >= 99.5 and not is_whole:
        return ">99%"
    if weight > 0 and p < 0.5:
        return "<1%"
    return f"{round_half_up(p)}%"


def effective_text(eff: float) -> str:
    """"4.2" below 10, "27" from 10 (one decimal reads as precision a small book lacks)."""
    text = f"{eff:.0f}" if eff >= 10 else f"{eff:.1f}"
    if text.endswith(".0"):
        text = text[:-2]
    return text


def position_detail(
    largest_ticker: str,
    largest_weight: float,
    *,
    entered_positions: int,
    effective_holdings: float,
    counting_fund_holdings: bool,
) -> str:
    """"Largest: NVDA 31% · weighted like 4.2 equal-size holdings" — the largest ENTERED
    holding, and the effective count (", counting fund holdings" when a fund's listed
    holdings were looked through)."""
    eff = effective_text(effective_holdings)
    noun = "holding" if eff == "1" else "holdings"
    share = pct_text(largest_weight, is_whole=entered_positions <= 1)
    tail = ", counting fund holdings" if counting_fund_holdings else ""
    return f"Largest: {largest_ticker} {share} · weighted like {eff} equal-size {noun}{tail}"


def _join_names(names: Sequence[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def sector_detail(
    known: Mapping[str, float],
    unknown: float,
    excluded: Mapping[str, float],
) -> Optional[str]:
    """The Sector Spread reason line, or None when no group is known (no bar).

    {pct} is the RAW share of the whole book a group holds — never the pessimistically
    folded one ("Technology holds >99%" would be false when most of the value is unknown).
    Singular wording (no count) when exactly one group is known."""
    known = {k: w for k, w in known.items() if _finite_positive(w)}
    if not known:
        return None
    unknown = unknown if _finite_positive(unknown) else 0.0
    excluded = {k: w for k, w in excluded.items() if _finite_positive(w)}
    total = sorted_sum(list(known.values()) + [unknown] + list(excluded.values()))
    ranked = sorted(known.items(), key=lambda kv: (-kv[1], kv[0]))
    top, top_w = ranked[0]
    if len(ranked) == 1 and unknown == 0.0 and not excluded:
        return f"All of the value is in {top}"
    parts = [f"{top} holds {pct_text(top_w / total, is_whole=False)} of value"]
    if len(ranked) >= 2:
        noun = "groups" if CRYPTO_GROUP in known else "sectors"
        parts.append(f"{len(ranked)} {noun}")
    if unknown > 0.0:
        parts.append(f"sector unknown for {pct_text(unknown / total, is_whole=False)}")
    if excluded:
        names = [k for k, _ in sorted(excluded.items(), key=lambda kv: (-kv[1], kv[0]))]
        share = sorted_sum(excluded.values()) / total
        parts.append(f"{_join_names(names)} {pct_text(share, is_whole=False)} not counted")
    return " · ".join(parts)


# ── Exposures → score ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class BreadthExposures:
    """What the score reads. Values are shares of the book at any positive scale.

    ``positions``    position key → value (a fund's constituents and its unseen tail are
                     positions of their own when it was looked through)
    ``known_groups`` sector group (or "Crypto") → value
    ``unknown``      value with no known group (folded into the largest known group)
    ``excluded``     named non-equity slices → value (left out of sector breadth)
    """

    positions: Mapping[str, float]
    known_groups: Mapping[str, float] = field(default_factory=dict)
    unknown: float = 0.0
    excluded: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class BreadthResult:
    effective_holdings: float
    effective_sectors: Optional[float]      # None when no sector group is known
    position_quality_micro: int
    sector_quality_micro: Optional[int]
    position_points: int
    position_max: int
    sector_points: Optional[int]
    sector_max: Optional[int]
    score: int
    message: str
    zone: str
    position_zone: str
    sector_zone: Optional[str]

    @property
    def has_sector_bar(self) -> bool:
        return self.sector_points is not None


def score_breadth(e: BreadthExposures) -> BreadthResult:
    """The v2 score for one set of exposures (no I/O, deterministic, order-independent)."""
    pos = [v for v in e.positions.values() if _finite_positive(v)]
    p_total = sorted_sum(pos)
    n_eff = effective_count([v / p_total for v in pos]) if p_total > 0 else 0.0
    q_pos = quality_micro(n_eff, TARGET_EFFECTIVE_HOLDINGS)

    known = {k: v for k, v in e.known_groups.items() if _finite_positive(v)}
    unknown = e.unknown if _finite_positive(e.unknown) else 0.0
    if known:
        folded = pessimistic_sector_weights(known, unknown)
        s_total = sorted_sum(folded)
        s_eff = effective_count([w / s_total for w in folded])
        q_sec: Optional[int] = quality_micro(s_eff, TARGET_EFFECTIVE_SECTORS)
        pos_max = POSITION_BUDGET
        sec_max: Optional[int] = SECTOR_BUDGET
        sec_pts: Optional[int] = points(q_sec, SECTOR_BUDGET)
        eff_sectors: Optional[float] = s_eff
    else:
        q_sec = None
        pos_max = POSITION_BUDGET_ALONE
        sec_max = None
        sec_pts = None
        eff_sectors = None
    pos_pts = points(q_pos, pos_max)
    total = pos_pts + (sec_pts or 0)
    return BreadthResult(
        effective_holdings=n_eff,
        effective_sectors=eff_sectors,
        position_quality_micro=q_pos,
        sector_quality_micro=q_sec,
        position_points=pos_pts,
        position_max=pos_max,
        sector_points=sec_pts,
        sector_max=sec_max,
        score=total,
        message=message(total),
        zone=zone(total),
        position_zone=zone(ratio_pct(pos_pts, pos_max)),
        sector_zone=(zone(ratio_pct(sec_pts, sec_max))
                     if sec_pts is not None and sec_max else None),
    )


# ── Direct rows → exposures (the offline mirror's input; no funds) ──────────────────────


@dataclass(frozen=True)
class BreadthRow:
    """One entered holding as the offline mirror sees it.

    ``group``    a known group (sector or "Crypto"), or None for unknown
    ``excluded`` a named non-equity slice ("Bonds" ...); wins over ``group``
    """

    ticker: str
    value: float
    group: Optional[str] = None
    excluded: Optional[str] = None


@dataclass(frozen=True)
class DirectBook:
    exposures: BreadthExposures
    largest_ticker: Optional[str]
    largest_weight: float
    entered_positions: int


def merge_rows(rows: Iterable[BreadthRow]) -> List[BreadthRow]:
    """Rows of one position key merged into one (values summed, ascending). The merged row
    keeps the display ticker and classification of its largest member (ties: the smaller
    ticker string), so duplicate rows score exactly like one merged row (P9)."""
    by_key: Dict[str, List[BreadthRow]] = {}
    for r in rows:
        if not _finite_positive(r.value):
            continue
        by_key.setdefault(position_key(r.ticker), []).append(r)
    merged: List[BreadthRow] = []
    for key in sorted(by_key):
        members = by_key[key]
        lead = min(members, key=lambda r: (-r.value, str(r.ticker).strip().upper()))
        merged.append(BreadthRow(
            ticker=str(lead.ticker).strip().upper(),
            value=sorted_sum(m.value for m in members),
            group=lead.group,
            excluded=lead.excluded,
        ))
    return merged


def exposures_from_rows(rows: Iterable[BreadthRow]) -> DirectBook:
    """Direct holdings → exposures + the largest entered holding (what the iOS offline
    estimate computes; a book holding a fund never reaches it — iOS withholds the estimate
    then)."""
    merged = merge_rows(rows)
    total = sorted_sum(r.value for r in merged)
    positions: Dict[str, List[float]] = {}
    known: Dict[str, List[float]] = {}
    excluded: Dict[str, List[float]] = {}
    unknown: List[float] = []
    for r in merged:
        w = r.value / total
        positions.setdefault(position_key(r.ticker), []).append(w)
        if r.excluded:
            excluded.setdefault(r.excluded, []).append(w)
        elif r.group:
            known.setdefault(r.group, []).append(w)
        else:
            unknown.append(w)
    largest = min(merged, key=lambda r: (-r.value, r.ticker)) if merged else None
    return DirectBook(
        exposures=BreadthExposures(
            positions={k: sorted_sum(v) for k, v in positions.items()},
            known_groups={k: sorted_sum(v) for k, v in known.items()},
            unknown=sorted_sum(unknown),
            excluded={k: sorted_sum(v) for k, v in excluded.items()},
        ),
        largest_ticker=largest.ticker if largest else None,
        largest_weight=(largest.value / total) if largest else 0.0,
        entered_positions=len(merged),
    )
