"""Deterministic verdict labels for the 4 Fundamentals & Growth cards.

Replaces the old per-card Gemini "quality_label" job. The label + footer
sentiment are derived ENTIRELY from the per-metric 1-5 scores the snapshot
services already compute against the industry/sector benchmark — so:

  * it's reliable (always matches the data, the star rating, and the new
    directional-band / threshold-zone charts),
  * it's sector-aware "for free" (the score is already normalized to the peer
    group — a 5 means "great for THIS industry"),
  * it's free (no AI call / quota) and identical in logic across all 4 cards.

Pure functions, no I/O — covered by tests/test_card_verdict.py.

NOTE: this is ONLY the short comment under each card. The separate "✨ Insight"
block (overall_assessment) stays AI-generated and is untouched.
"""

import math
from typing import AbstractSet, Any, Callable, Dict, FrozenSet, List, Mapping, Optional, Tuple

from app.utils.margins import free_cash_flow_reading
from app.utils.period_labels import annual_fiscal_year, preferred_annual_row

# Per-card metric weights — mirror the snapshot services' rating weights so the
# label anchors on the metric that actually moved the rating (tie-break only).
_WEIGHTS = {
    "Profitability": {"gross_margin": 0.15, "operating_margin": 0.20, "net_margin": 0.25, "roe": 0.25, "roa": 0.15},
    "Growth": {"revenue_growth": 0.30, "eps_growth": 0.30, "fcf_growth": 0.20, "operating_income_growth": 0.20},
    "Valuation": {"pe": 0.25, "pb": 0.15, "ps": 0.15, "pfcf": 0.20, "ev_ebitda": 0.25},
    "Health": {"altman_z": 0.40, "debt_to_equity": 0.15, "current_ratio": 0.15, "interest_coverage": 0.15, "quick_ratio": 0.15},
}

# metric_key -> (strong phrase, weak phrase). "{peer}" -> "Industry"/"Sector".
# Absolute-threshold metrics (altman_z) carry no "{peer}" (no benchmark).
_VOCAB = {
    "gross_margin": ("Fat Margins vs {peer}", "Thin Margins vs {peer}"),
    "operating_margin": ("Strong Operating Margins", "Weak Operating Margins"),
    "net_margin": ("Fat Bottom-Line Margins", "Thin Bottom-Line Margins"),
    "roe": ("Top Returns on Equity", "Weak Returns on Equity"),
    "roa": ("Efficient Asset Use", "Poor Asset Returns"),
    "revenue_growth": ("Rapid Sales Growth", "Slowing Sales"),
    "eps_growth": ("Surging Earnings", "Falling Earnings"),
    "fcf_growth": ("Cash Flow Surging", "Burning Cash"),
    "operating_income_growth": ("Rising Operating Profit", "Shrinking Operating Profit"),
    "pe": ("Cheaper Than {peer}", "Pricey vs {peer}"),
    "pb": ("Low Price-to-Book", "Rich Price-to-Book"),
    "ps": ("Cheap on Sales", "Pricey on Sales"),
    "pfcf": ("Cheap on Cash Flow", "Pricey on Cash Flow"),
    "ev_ebitda": ("Cheap vs {peer}", "Expensive vs {peer}"),
    "debt_to_equity": ("Light Debt Load", "Heavy Debt Load"),
    "current_ratio": ("Strong Liquidity", "Tight Liquidity"),
    "quick_ratio": ("Solid Quick Liquidity", "Weak Quick Liquidity"),
    "interest_coverage": ("Easily Covers Interest", "Strained Interest Cover"),
    "altman_z": ("Rock-Solid Balance Sheet", "Bankruptcy Risk"),
}

# The peer-free twin of every "{peer}" phrase above (2026-10-09, NET-4), used when the
# card compared nothing with peers (`peer_compared=False`): a listed non-lender member's
# P/E and EV/EBITDA are scored on absolute bands (or not at all) and its gross margin on
# absolute thresholds, so "Pricey vs Industry" would claim a comparison nobody made.
_PEER_FREE_VOCAB = {
    "gross_margin": ("High Gross Margins", "Low Gross Margins"),
    "pe": ("Low P/E", "High P/E"),
    "ev_ebitda": ("Low EV/EBITDA", "High EV/EBITDA"),
}


# The Growth phrases state a direction, but their score compares the row with its peers:
# JPMorgan's FY2025 revenue +3.3% against -0.5% scored 4 and its EPS +1.4% against +18.6% scored
# 1, so the card read "Rapid Sales Growth, Falling Earnings" (2026-11-06). metric_key -> (the
# row's value the strong phrase needs to be above, the phrase when it is not, the phrase when a
# weak score sits on a row above zero, the phrase for a flat row). Values are the row's own
# printed figure, one decimal: the absolute bands (`_growth_score` with no median) give 4+ only
# above 10, which prints 10.0 or more, and 2 or less only at or below 0, so the "Peers" phrases
# are reached only from a real comparison, on every path.
_GROWTH_ROW_CHECK = {
    "revenue_growth": (10.0, "Sales Lead Peers", "Sales Lag Peers", "Flat Sales"),
    "eps_growth": (10.0, "Earnings Lead Peers", "Earnings Lag Peers", "Flat Earnings"),
    "fcf_growth": (10.0, "Cash Flow Leads Peers", "Cash Flow Lags Peers", "Flat Cash Flow"),
    "operating_income_growth": (
        0.1, "Op Profit Leads Peers", "Op Profit Lags Peers", "Flat Operating Profit",
    ),
}
# A falling growth rate does not show cash being burned: that needs the cash flow itself.
_FCF_DECLINE_PHRASE = "Falling Cash Flow"

# The growth rate divides by |previous|, so a loss that shrinks is a POSITIVE percentage: PLUG's
# FY2025 EPS of -1.41 from -2.45 printed +42.5% and headlined "Surging Earnings" on a company
# with a -154% net margin (2026-12-20). metric_key -> what a rise means while the figure itself
# is still below zero (`growth_rows_at_a_loss`).
_NARROWING_PHRASES = {
    "eps_growth": "Losses Narrowing",
    "fcf_growth": "Cash Burn Easing",
    "operating_income_growth": "Operating Loss Narrowing",
}
# Altman's own zones: above 3.0 is safe, 1.8-3.0 is grey. `_zscore_rating` gives a grey 2.5-3.0
# a 4 (kept: stars and scores do not move), which headlined DELL (Z 2.77, 2 stars) and INTC
# "Rock-Solid Balance Sheet" beside a "Grey Zone" gauge (2026-12-20). Only a safe Z, score 5, is
# a strength.
_MIN_STRENGTH_SCORE = {"altman_z": 5}
_DEFAULT_MIN_STRENGTH_SCORE = 4


def _raw_level(record: Mapping[str, Any], field: str) -> Optional[float]:
    """The statement's own figure, or None when it is missing, not a number or not finite."""
    value = record.get(field)
    if value is None or isinstance(value, bool):
        return None
    try:
        level = float(value)
    except (TypeError, ValueError):
        return None
    return level if math.isfinite(level) else None


def growth_rows_at_a_loss(metrics: Any, income: Any, cash_flow: Any) -> FrozenSet[str]:
    """The Growth card's metric keys whose own figure is BELOW ZERO in the fiscal year the row
    shows — pass it as `generate_card_verdict(negative_level_metrics=…)`.

    ``metrics``: the Growth snapshot's rows (`metric_key`, `period_label` "FY2026").
    ``income`` / ``cash_flow``: the ANNUAL FMP statement rows, any order. The year is matched
    exactly: the newest statement can be a year the card does not show yet, and a wrong match
    would call a real profit a loss. No matching year, no label or no readable figure → the key is
    left out and the usual phrase stands. Two rows of one year → the row the Growth chart keeps
    (`period_labels.preferred_annual_row`: a full year over a fiscal-year-end stub, then the
    latest-dated). Pure; never raises on malformed rows."""
    sources: Dict[str, Tuple[Any, str, Optional[Callable[[Optional[float]], Optional[float]]]]] = {
        "eps_growth": (income, "epsDiluted", None),
        "operating_income_growth": (income, "operatingIncome", None),
        "fcf_growth": (cash_flow, "freeCashFlow", free_cash_flow_reading),
    }
    below_zero = set()
    for metric in metrics if isinstance(metrics, (list, tuple)) else []:
        key, label = getattr(metric, "metric_key", None), getattr(metric, "period_label", None)
        if key not in sources or not isinstance(label, str):
            continue
        year = label.strip().upper().removeprefix("FY").strip()
        rows, field, reading = sources[key]
        same_year = [
            rec for rec in (rows if isinstance(rows, (list, tuple)) else [])
            if isinstance(rec, dict) and year
            and isinstance(rec.get("date"), (str, type(None)))
            and annual_fiscal_year(rec) == year
        ]
        if not same_year:
            continue
        level = _raw_level(preferred_annual_row(same_year, rows), field)
        if reading is not None:
            level = reading(level)
        if level is not None and level < 0:
            below_zero.add(key)
    return frozenset(below_zero)


def _growth_row_phrase(key: str, strong: bool, value: float) -> Optional[str]:
    """The phrase a Growth row's own value allows, None when the usual phrase is true of it."""
    floor, leads, lags, flat = _GROWTH_ROW_CHECK[key]
    if strong:
        return None if value >= floor else leads
    if value > 0:
        return lags
    if value == 0:
        return flat
    return _FCF_DECLINE_PHRASE if key == "fcf_growth" else None


def _peer_word(peer_level: Optional[str]) -> str:
    return "Industry" if peer_level == "industry" else "Sector"


_NOT_RATED: Tuple[str, str] = ("Not Rated", "neutral")

# A card none of whose rows was compared with a peer median (`peer_compared=False`) says
# nothing about peers: its neutral and rating-fallback labels name no peer group, and a
# "{peer}" phrase uses its `_PEER_FREE_VOCAB` twin. The report passes it for a Health card
# with no compared row, and for EVERY card of a listed non-lender member (2026-10-09).
_PEER_FREE_NEUTRAL = "Neither Strong Nor Weak"
_PEER_FREE_STRONG = "Strong on Absolute Measures"
_PEER_FREE_WEAK = "Weak on Absolute Measures"


def _rating_fallback(
    star_rating: int, peer: str, *, peer_compared: bool = True,
) -> Tuple[str, str]:
    """No usable per-metric scores → a generic, peer-aware label from the rating.

    A card rated 0 never reaches here: `generate_card_verdict` answers "Not Rated" first
    (kept as a backstop for a direct caller)."""
    if star_rating <= 0:
        return _NOT_RATED
    if star_rating >= 4:
        return (f"Beats {peer} Average" if peer_compared else _PEER_FREE_STRONG), "positive"
    if 1 <= star_rating <= 2:
        return (f"Below {peer} Average" if peer_compared else _PEER_FREE_WEAK), "negative"
    return (f"In Line With {peer}" if peer_compared else _PEER_FREE_NEUTRAL), "neutral"


def generate_card_verdict(
    title: str,
    star_rating: int,
    peer_level: Optional[str],
    scored_metrics: List[Tuple[Optional[str], Optional[int]]],
    *,
    peer_compared: bool = True,
    peer_free_metrics: Optional[AbstractSet[str]] = None,
    row_values: Optional[Mapping[str, float]] = None,
    negative_level_metrics: Optional[AbstractSet[str]] = None,
) -> Tuple[str, str]:
    """Return (label, sentiment) for one card.

    `scored_metrics` is a list of (metric_key, score) — score in 1..5, or None
    for unscored/informational rows (skipped). `peer_level` is "industry" /
    "sector" / None (the card's uniform peer group).

    Composition (mirrors the old 1-2 phrase style): one dominant STRENGTH
    (score >= 4; 5 for Altman Z, `_MIN_STRENGTH_SCORE`) and/or one dominant DRAG (score <= 2), else "In Line With Peer".
    Sentiment is grounded in the drivers, NOT keyword-matched: a strength with no
    drag is positive; a drag (even on a high-starred card) is negative; a mix is
    neutral (iOS then falls back to the star color).

    A card rated 0 is NOT rated, and gets no verdict whatever its rows score
    (2026-10-08). The real shape is a bank's / insurer's / lender's Financial Health
    card: its liquidity and coverage rows are omitted, Altman Z does not apply, and the
    one row left — D/E, scored 2/3/4 against its peers — is too little for a card rating
    (`health_snapshot_service._MIN_SCORED_FOR_RATING`). Composing from that one row gave
    0 stars beside "Light Debt Load" / "Heavy Debt Load" / "In Line With Industry": a
    card-level verdict on a card the design declared unrated.

    `peer_compared=False` (2026-10-08): no row of the card was compared with a peer
    median, so no label may name one. The real shape is a listed non-lender member's
    (`NON_LENDER_MEMBERS`: V, MA, … TREE, PMTS) Financial Health card: Altman Z does not apply in Financial Services and every
    kept row — D/E, current, quick, interest coverage — is judged on absolute bands
    (`financials_metric_gate.peer_median_comparable`), while the ticker-wide peer level
    still says "industry". "In Line With Industry" there claimed a comparison nobody made.
    A failed benchmark lookup leaves the same card. The neutral and rating-fallback labels
    name no peer group, and since 2026-10-09 (NET-4: every card of a listed non-lender
    member is peer-free) a "{peer}" phrase — gross margin, P/E, EV/EBITDA — uses its
    peer-free twin (`_PEER_FREE_VOCAB`: "High P/E", not "Pricey vs Industry"). Every other
    phrase names no peer and is unchanged. The default (``True``) keeps every direct
    caller's output exactly as before.

    `peer_free_metrics` (2026-10-20, the Financial Services rule): the metric keys of THIS
    card that were judged without a peer median while other rows were compared — a Data &
    Stock Exchanges P/E on its absolute bands beside a P/B against the industry. Each of
    them takes its peer-free twin ("Low P/E", not "Cheaper Than Industry"); the card-wide
    words stay as `peer_compared` says. None (the default) changes nothing.

    `row_values` (2026-11-06): the Growth rows' own percentages, keyed by metric. A direction
    phrase is kept only when its row says the same (`_GROWTH_ROW_CHECK`). The score, the stars
    and the sentiment do not change. None (the default) changes nothing.

    `negative_level_metrics` (2026-12-20): the Growth keys whose own figure is still below zero
    in the year the row shows (`growth_rows_at_a_loss`). A rise on one of them is a loss getting
    smaller (`_NARROWING_PHRASES`), never "Surging Earnings"; with no rise to point at (a better
    score than the peers on a figure that fell, or no printed value) it only leads its peers.
    Weak phrases, the score, the stars and the sentiment do not change. None changes nothing.
    """
    if star_rating is None or star_rating <= 0:
        return _NOT_RATED
    peer = _peer_word(peer_level)
    weights = _WEIGHTS.get(title, {})

    valid = [
        (k, s) for (k, s) in scored_metrics
        if k and s is not None and k in _VOCAB
    ]
    if not valid:
        return _rating_fallback(star_rating, peer, peer_compared=peer_compared)

    def weight(k: str) -> float:
        return weights.get(k, 0.1)

    # Strongest strength: highest score, tie-break by card weight.
    strengths = sorted(
        [
            (k, s) for (k, s) in valid
            if s >= _MIN_STRENGTH_SCORE.get(k, _DEFAULT_MIN_STRENGTH_SCORE)
        ],
        key=lambda x: (x[1], weight(x[0])), reverse=True,
    )
    # Most severe drag: lowest score, tie-break by card weight (desc).
    drags = sorted(
        [(k, s) for (k, s) in valid if s <= 2],
        key=lambda x: (x[1], -weight(x[0])),
    )

    def phrase(key: str, strong: bool) -> str:
        if strong and key in _NARROWING_PHRASES and key in (negative_level_metrics or ()):
            value = (row_values or {}).get(key)
            if value is not None and value > 0:
                return _NARROWING_PHRASES[key]
            return _GROWTH_ROW_CHECK[key][1]
        if row_values is not None and key in row_values and key in _GROWTH_ROW_CHECK:
            checked = _growth_row_phrase(key, strong, row_values[key])
            if checked is not None:
                return checked
        row_peer_free = not peer_compared or (
            peer_free_metrics is not None and key in peer_free_metrics
        )
        vocab = _PEER_FREE_VOCAB if row_peer_free and key in _PEER_FREE_VOCAB else _VOCAB
        return vocab[key][0 if strong else 1].replace("{peer}", peer)

    if strengths and drags:
        return f"{phrase(strengths[0][0], True)}, {phrase(drags[0][0], False)}", "neutral"
    if strengths:
        return phrase(strengths[0][0], True), "positive"
    if drags:
        return phrase(drags[0][0], False), "negative"
    return (f"In Line With {peer}" if peer_compared else _PEER_FREE_NEUTRAL), "neutral"
