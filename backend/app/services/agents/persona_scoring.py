"""
Persona-specific scoring math.

The per-vital judgments are deterministic, module-sourced 0-10 scores
(see the `_build_*_vital` / `_derive_*_vital` builders in
ticker_report_data_collector.py). What changes per persona is how those
vital scores roll up into the headline `overall_score` (0-100). Buffett
caring about moat ≠ Wood caring about moat, and that should change the
number, not just the prose.

`PERSONA_WEIGHTS[persona_key][vital_name]` weights sum to 1.0 and cover
ALL ten vitals (valuation, moat, financial_health, profitability, revenue,
insider, macro, forecast, wall_street, capital_allocation). The first four
mirror the industry-relative Fundamentals cards. Missing vitals are renormalized out (not
counted as 0) so unmeasurable data redistributes weight instead of
capping the score.

Every vital now emits a numeric `score.value`; valuation/moat/
financial_health additionally keep their status/label strings for their
report cards, and the scorer falls back to those strings (via the
`_*_SCALE` maps) for reports cached before the numeric scores existed.
This is an INTERNAL substrate — the user-facing Key Vitals UI was
removed; `_scoring_inputs` is stripped from every client response.
"""

import math
from typing import Any, Dict, List, Optional, Tuple


# ── Per-Persona Weight Vectors ──────────────────────────────────────
#
# Each persona's investing philosophy mapped to a probability mass over
# the 8 vitals. Each row sums to 1.0.

PERSONA_WEIGHTS: Dict[str, Dict[str, float]] = {
    # Quality-at-a-fair-price: moat + balance-sheet durability dominate;
    # capital-allocation discipline (buybacks/dividends) matters to Buffett.
    "warren_buffett": {
        "moat":              0.22,
        "financial_health":  0.18,
        "valuation":         0.14,
        "profitability":     0.12,
        "capital_allocation": 0.12,
        "revenue":           0.05,
        "insider":           0.05,
        "forecast":          0.04,
        "wall_street":       0.04,
        "macro":             0.04,
    },
    # Innovation/growth: revenue + forward forecast lead; value, balance-sheet,
    # profitability and capital-return weight is light; macro/secular regime matters.
    "cathie_wood": {
        "revenue":           0.25,
        "forecast":          0.24,
        "moat":              0.12,
        "macro":             0.08,
        "wall_street":       0.07,
        "valuation":         0.06,
        "financial_health":  0.05,
        "capital_allocation": 0.05,
        "profitability":     0.04,
        "insider":           0.04,
    },
    # GARP: growth (forecast/revenue) is the lead, DISCIPLINED by price (valuation
    # carries his highest single weight) — "buy what you know, at a sane price". He
    # deliberately UNDER-weights the pure-quality vitals (moat/health) so he isn't a
    # watered-down Buffett; his lane is reasonably-priced growth, not premium quality.
    "peter_lynch": {
        "forecast":          0.24,
        "revenue":           0.18,
        "valuation":         0.18,
        "profitability":     0.09,
        "financial_health":  0.08,
        "capital_allocation": 0.05,
        "moat":              0.04,
        "wall_street":       0.05,
        "insider":           0.04,
        "macro":             0.05,
    },
    # Concentrated activist value: PRICE (valuation) + capital-allocation discipline
    # lead, on a solid balance sheet with strong FCF/returns. Deliberately LIGHTER on
    # moat than Buffett — that's the key separation: Ackman buys mispriced quality he
    # can push on, not buy-and-hold-forever wide moats — plus a tilt to forward growth
    # (CMG/UBER-style). His FCF-conversion/-yield style-fit sharpens this further.
    "bill_ackman": {
        "valuation":         0.19,
        "capital_allocation": 0.18,
        "financial_health":  0.15,
        "profitability":     0.12,
        "forecast":          0.10,
        "moat":              0.08,
        "revenue":           0.07,
        "wall_street":       0.04,
        "insider":           0.04,
        "macro":             0.03,
    },
    # Contrarian deep-value SKEPTIC: cheapness (valuation) + balance-sheet safety
    # (financial_health) dominate; growth/forecast and analyst consensus
    # (wall_street) are near-zero because a crowded, expensive, analyst-loved name
    # is a RED FLAG to Burry, not a plus. The style-fit below then PENALIZES rich
    # multiples — so a beloved hyper-growth darling (NVDA/PLTR) scores LOW, matching
    # the real Burry's bets AGAINST the AI hype. This is the app's "bear" lens.
    "michael_burry": {
        "valuation":         0.27,
        "financial_health":  0.20,
        "profitability":     0.11,
        "capital_allocation": 0.10,
        "insider":           0.09,
        "moat":              0.07,
        "macro":             0.06,
        "revenue":           0.05,
        "wall_street":       0.03,
        "forecast":          0.02,
    },
}

# Equal weight across all 10 vitals — used for unknown persona keys so we never
# crash on a missing config and instead degrade to a neutral average. (The
# scorer renormalizes over present vitals, so the exact sum need not be 1.0.)
_EQUAL_WEIGHTS: Dict[str, float] = {
    v: 1.0 / 10.0
    for v in (
        "valuation", "moat", "financial_health", "profitability", "revenue",
        "insider", "macro", "forecast", "wall_street", "capital_allocation",
    )
}


# ── String → 0-10 Score Derivation (FALLBACK only) ──────────────────
#
# New reports give valuation/moat/financial_health a numeric `score.value`
# (preferred by `_vital_score`). These maps are the back-compat bridge for
# reports cached before those numeric scores existed — they translate the
# status/label string each card still carries into a 0-10 number.

_VALUATION_SCALE: Dict[str, float] = {
    "deep_undervalued": 9.5,
    "underpriced":      7.5,
    "fair_value":       5.5,
    "overpriced":       3.0,
}

_MOAT_SCALE: Dict[str, float] = {
    "wide":   8.5,
    "narrow": 6.0,
    "none":   3.0,
}

# Covers BOTH the current builder levels (critical/weak/moderate/strong, see
# _build_health_vital) AND the legacy synonyms older rows carry. The previous
# version mapped only the legacy synonyms, so every grey/distress-zone company
# fell through to None and had its health dimension silently dropped — fixed.
_HEALTH_SCALE: Dict[str, float] = {
    "strong":     8.5,
    "moderate":   5.5,
    "weak":       3.5,
    "critical":   1.5,
    # legacy synonyms (pre-2026 builder output)
    "healthy":    7.0,
    "stressed":   4.0,
    "distressed": 2.0,
}


def _score_number(value: Any) -> Optional[float]:
    """`value` as a float, or None for anything that is not a real number. A bool is an int to
    Python, `min(10.0, nan)` is 10.0 (a corrupted vital would score top marks and count as
    rated), and an int past float range raises."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _vital_score(
    vitals: Dict[str, Any], vital_name: str
) -> Optional[float]:
    """Return a 0-10 score for `vital_name`, or None if missing/unparseable.

    Prefers an explicit numeric `score.value` — all vitals now emit
    one. Falls back to the status/label string scales for
    valuation/moat/financial_health on reports cached before those vitals
    gained a numeric score, so user-history rows still resolve.
    """
    vital = vitals.get(vital_name)
    if not isinstance(vital, dict):
        return None

    # Preferred path: continuous numeric score (new reports, every vital).
    score_obj = vital.get("score")
    if isinstance(score_obj, dict):
        # An explicit `score` dict whose value is None is a DELIBERATE
        # "unmeasured" signal from the builder (no analyst coverage, no
        # forward estimates, no insider trades, no DCF/snapshot). Return None
        # so compute_quality_score renormalizes this dimension out — do NOT
        # fall through to the legacy string scale (that bridge is only for old
        # reports that carry no `score` dict at all).
        return _score_number(score_obj.get("value"))

    # Back-compat: derive 0-10 from the status/label string fields.
    def label(key: str) -> str:
        text = vital.get(key)
        return text.lower() if isinstance(text, str) else ""

    if vital_name == "valuation":
        return _VALUATION_SCALE.get(label("status"))
    if vital_name == "moat":
        return _MOAT_SCALE.get(label("overall_rating"))
    if vital_name == "financial_health":
        return _HEALTH_SCALE.get(label("level"))
    return None


def _vitals_of(report: Any) -> Dict[str, Any]:
    """The report's per-dimension scores: `_scoring_inputs`, or the legacy "key_vitals" on a
    report cached before the key was renamed. {} when neither is a dict."""
    if not isinstance(report, dict):
        return {}
    vitals = report.get("_scoring_inputs") or report.get("key_vitals")
    return vitals if isinstance(vitals, dict) else {}


# ── Persona Style-Fit Adjustment ────────────────────────────────────
#
# The weighted vital rollup re-weights the SAME 10 sub-scores per persona.
# The style-fit term goes one step further: it nudges the score using a few
# RAW signals through each persona's own lens, so the same stock diverges more
# (Wood rewards 40% growth even if unprofitable; Buffett penalizes a no-moat,
# richly-valued name). It is a bounded NUDGE on top of the weighted base, not a
# second engine.
#
# UNITS (enforced by the collector that builds `_style_signals`):
#   percentages are PERCENT numbers — roe/roic/gross_margin/gross_margin_prev/
#   revenue_growth/revenue_cagr/eps_cagr/mos_pct (e.g. 18.0 == 18%);
#   debt_equity is a ratio (0.4); fcf/net_income/mkt_cap are dollars;
#   moat_score is 0-10; equity_negative is an optional bool. Missing signals contribute nothing (never a penalty for
#   unmeasured data) — mirrors the renormalize-over-present rule below.
#
# DE-DOUBLE-COUNT POLICY (since the `profitability` factor scores ROE/ROA/margins
# vs industry): any style sub that reads a return/margin LEVEL is HALVED so it
# doesn't re-spend signal the factor already owns — Buffett's ROE nudge and
# Ackman's ROIC/ROE quality nudge. Wood's gross-margin sub reads a DELTA/TREND
# (gm − gm_prev), not a level, so it is intentionally left full-strength.

STYLE_FIT_CAP: float = 10.0   # max |adjustment| in score points
_PARTIAL_MIN_SUBS = 2         # distinct signals a financial company's style nudge needs


def _lin(value: Optional[float], bad: float, good: float) -> Optional[float]:
    """Map `value` onto [-1, +1]: at `bad` → -1, at `good` → +1, linear between
    and clamped outside. `good` may be below `bad` for "lower is better" metrics
    (e.g. debt-to-equity). None in → None out (signal absent).

    NON-FINITE (NaN / ±inf) in → None out. The max/min clamp below is order-
    dependent on NaN (`min(1.0, nan) == 1.0`), which would silently map a corrupted
    signal to +1.0 — the MOST favorable sub-score. Drop it out instead (mirrors the
    `math.isfinite` guard in `_card_weighted_to_score10`)."""
    if value is None or not math.isfinite(value):
        return None
    if good == bad:
        return 0.0
    frac = (value - bad) / (good - bad)
    return max(-1.0, min(1.0, frac * 2.0 - 1.0))


def _clamp(x: Optional[float], lo: float, hi: float) -> Optional[float]:
    return None if x is None else max(lo, min(hi, x))


def _avg_present(subs) -> float:
    """Average the sub-scores that are present; 0.0 if none."""
    present = [s for s in subs if s is not None]
    return sum(present) / len(present) if present else 0.0


def style_fit_adjustment(persona_key: str, signals: Optional[Dict[str, Any]]) -> float:
    """Bounded persona nudge in [-STYLE_FIT_CAP, +STYLE_FIT_CAP].

    Each persona maps its signature raw signals to sub-scores in [-1, +1],
    averages the ones present, and scales by the cap. Deterministic; returns
    0.0 when `signals` is empty or the persona is unknown."""
    if not signals:
        return 0.0

    def num(key: str) -> Optional[float]:
        v = signals.get(key)
        if not isinstance(v, (int, float)):
            return None
        f = float(v)
        return f if math.isfinite(f) else None   # NaN/inf → absent

    # A company with `score_excluded_rows`: the collector leaves its leverage, cash-flow and
    # gross-margin signals out, so fewer subs remain to average.
    partial = bool(signals.get("excluded_rows"))
    roe = num("roe"); roic = num("roic"); de = num("debt_equity")
    # NEGATIVE debt_equity = NEGATIVE shareholder equity = a DISTRESS signal, not
    # "very low debt". A "lower is better" _lin(de, ...) would map de<0 to +1.0 (a
    # maximal "fortress balance sheet"), the inverse of reality. Gate it out of the
    # leverage subs so it never REWARDS; Burry (balance-sheet-led) penalizes it below.
    de_safe = de if (de is not None and de >= 0) else None
    # The same negative equity flips ROE's sign: a Boeing-shaped loss-maker reads +303% and a
    # McDonald's-shaped profit -216%, so the Profitability card prints "N/M" and does not score it.
    # DELL's -1077% cost 2 points here and cut its moat to 30% (2026-12-20).
    # The collector may say so itself (`equity_negative`) when FMP has no D/E to carry the sign.
    equity_negative = (de is not None and de < 0) or signals.get("equity_negative") is True
    if equity_negative:
        roe = None
    gm = num("gross_margin"); gm_prev = num("gross_margin_prev")
    pe = num("pe_ratio"); fcf = num("fcf"); ni = num("net_income"); mcap = num("mkt_cap")
    rev_g = num("revenue_growth"); rev_cagr = num("revenue_cagr"); eps_cagr = num("eps_cagr")
    moat = num("moat_score"); mos = num("mos_pct")

    # Derived ratios (kept here so the collector only ships raw metrics).
    fcf_yield = (fcf / mcap) if (fcf is not None and mcap not in (None, 0)) else None
    fcf_conv = (fcf / ni) if (fcf is not None and ni is not None and ni > 0) else None
    # The first MEASURED rate, not the first positive one: a forecast of shrinking earnings is a
    # reading, and skipping it paid the top PEG bonus on last year's revenue growth (a -25%
    # forecast scored 11 points above a +3% one, 2026-12-20). No positive growth → no PEG.
    growth = next((c for c in (eps_cagr, rev_cagr, rev_g) if c is not None), None)
    peg = (pe / growth) if (pe is not None and pe > 0 and growth is not None and growth > 0) else None

    subs = []
    if persona_key == "warren_buffett":
        # ROE nudge HALVED — the new `profitability` persona FACTOR already scores
        # ROE/margins vs industry, so don't double-count ROE here at full weight.
        _roe_sub = _lin(roe, 10.0, 20.0)            # ROE 10% → -1, 20% → +1
        subs.append(_roe_sub * 0.5 if _roe_sub is not None else None)
        subs.append(_lin(de_safe, 1.5, 0.5))        # D/E 1.5 → -1, 0.5 → +1
        m = _lin(moat, 4.0, 8.0)                     # moat 0-10
        if m is not None and m > 0 and roe is not None and roe < 15:
            m *= 0.3                                 # a moat with weak returns isn't a Buffett moat
        subs.append(m)
        subs.append(_lin(mos, 0.0, 25.0))           # margin of safety 0% → -1, 25% → +1
    elif persona_key == "cathie_wood":
        subs.append(_lin(rev_g, 20.0, 40.0))        # trailing growth
        subs.append(_lin(rev_cagr, 15.0, 30.0))     # forward CAGR
        # Not for a financial company: analysts' revenue and FMP's gross interest income are
        # on different bases, so the difference has no meaning.
        if rev_cagr is not None and rev_g is not None and not partial:
            subs.append(_clamp(_lin(rev_cagr - rev_g, -15.0, 15.0), -0.5, 0.5))  # acceleration
        if gm is not None and gm_prev is not None:
            subs.append(_clamp(_lin(gm - gm_prev, -3.0, 3.0), -0.4, 0.4))        # margin trend
    elif persona_key == "peter_lynch":
        # PEG is Lynch's SIGNATURE — double-weighted (counted twice in the present-
        # average) so a genuinely cheap grower gets a decisive nudge. This is what
        # separates GARP from growth-at-any-price (Wood ignores price) and quality-
        # at-a-premium (Buffett pays up): Lynch only rewards growth that's cheap
        # RELATIVE to that growth. Widened to 2.2→0.4 so classic ~1 PEG reads clearly
        # positive and a >2 PEG is penalized.
        _peg_sub = _lin(peg, 2.2, 0.4)              # PEG 2.2 → -1, 0.4 → +1
        subs.append(_peg_sub)
        subs.append(_peg_sub)                        # 2× weight (None-safe via _avg_present)
        subs.append(_clamp(_lin(growth, 8.0, 22.0), -0.5, 0.5))   # earnings/revenue growth band
        subs.append(_clamp(_lin(de_safe, 1.5, 0.3), -0.3, 0.3))   # net-cash lean
    elif persona_key == "bill_ackman":
        subs.append(_lin(fcf_conv, 0.6, 0.9))       # FCF conversion 60% → -1, 90% → +1
        subs.append(_lin(fcf_yield, 0.02, 0.06))    # FCF yield 2% → -1, 6% → +1
        quality = roic if roic is not None else roe
        # ROIC/ROE LEVEL nudge HALVED — same de-double-count as Buffett's ROE above:
        # the `profitability` persona factor already scores ROE/ROA vs industry, so a
        # full-weight LEVEL nudge here would double-count it. (Wood's margin nudge is a
        # DELTA/trend, not a level, so it is deliberately left full-strength.)
        _quality_sub = _clamp(_lin(quality, 8.0, 15.0), -0.5, 0.5)
        subs.append(_quality_sub * 0.5 if _quality_sub is not None else None)
        subs.append(_clamp(_lin(de_safe, 2.5, 0.8), -0.5, 0.5))   # leverage
    elif persona_key == "michael_burry":
        # Deep-value contrarian: demand a big margin of safety, cheapness on REAL
        # earnings, and a fortress balance sheet — and PENALIZE rich multiples. The
        # contrarian inversion lives in the P/E sub: an expensive name gets a NEGATIVE
        # nudge (P/E 25 → -1), so a beloved, richly-valued darling is pushed DOWN.
        subs.append(_lin(mos, 10.0, 40.0))          # margin of safety: 10% → -1, 40% → +1
        _pe_pos = pe if (pe is not None and pe > 0) else None
        subs.append(_lin(_pe_pos, 25.0, 8.0))       # cheap on real earnings (P/E 25 → -1, 8 → +1)
        subs.append(_lin(de_safe, 1.5, 0.3))        # fortress balance sheet (low debt)
        if de is not None and de < 0:
            subs.append(-1.0)                        # NEGATIVE equity = distress → push DOWN
        subs.append(_clamp(_lin(fcf_yield, 0.03, 0.09), -0.5, 0.5))  # real free-cash yield
    else:
        return 0.0

    if partial or (equity_negative and persona_key == "warren_buffett"):
        # One signal is not a persona's read: Burry's P/E alone would swing ±10 points. (Lynch's
        # doubled PEG needs growth, which is its own signal, so it cannot pass alone.) Negative
        # equity drops ROE and D/E, which can leave the Quality style the moat alone at +10.
        if sum(s is not None for s in subs) < _PARTIAL_MIN_SUBS:
            return 0.0

    return round(_avg_present(subs) * STYLE_FIT_CAP, 2)


def _signals_from_inputs(vitals: Dict[str, Any]) -> Dict[str, Any]:
    """Raw style signals nested under `_scoring_inputs._style_signals` (the
    collector writes them there; the block is stripped before reaching iOS).
    Empty dict if absent — old cached reports get a 0.0 style-fit."""
    if not isinstance(vitals, dict):
        return {}
    sig = vitals.get("_style_signals")
    return sig if isinstance(sig, dict) else {}


def compute_quality_score(
    persona_key: str,
    ticker_report_data: Dict[str, Any],
    signals: Optional[Dict[str, Any]] = None,
) -> float:
    """Persona-weighted overall score in [0, 100].

    Rolls the 10 vital scores into a single number using the persona's weight
    vector, then RENORMALIZES over the vitals actually present so missing data
    redistributes weight instead of capping the score. A dimension we couldn't
    measure should drop out and let the measured ones speak — not be scored as
    if the company FAILED it. When nothing is measurable, returns 0.0.

    SHARED 0-10 ANCHOR: every builder emits its vital on the same scale —
    5.0 = neutral/par, >=6.5 = good, <3.5 = weak. Keep that anchor when adding
    or tuning a vital, otherwise the persona weights stop being comparable.

    Unknown persona keys fall back to equal weights across all 10 vitals,
    so calling this with a bad key never crashes and never silently
    returns a Buffett-default.
    """
    weights = PERSONA_WEIGHTS.get(persona_key, _EQUAL_WEIGHTS)
    vitals = _vitals_of(ticker_report_data)

    weighted_sum = 0.0
    present_weight = 0.0
    for vital_name, weight in weights.items():
        score = _vital_score(vitals, vital_name)
        if score is None:
            continue
        # Clip into [0, 10] in case a builder emits something out of band.
        clipped = max(0.0, min(10.0, score))
        weighted_sum += weight * clipped
        present_weight += weight

    # No measurable vital → honest 0.0 (better than a confident neutral).
    if present_weight <= 0.0:
        return 0.0

    # Renormalize over the measured weight mass (≤ 1.0), scale 0-10 → 0-100.
    overall = (weighted_sum / present_weight) * 10.0

    # Persona style-fit nudge (bounded ±STYLE_FIT_CAP). Default the signals from
    # `_scoring_inputs._style_signals` so BOTH scoring sites (the collector and
    # the research_service re-score) compute identically without extra plumbing.
    if signals is None:
        signals = _signals_from_inputs(vitals)
    overall += style_fit_adjustment(persona_key, signals)

    # Clip, round to one decimal so iOS sees stable, non-jittering numbers.
    return round(max(0.0, min(100.0, overall)), 1)


# ── Score coverage ──────────────────────────────────────────────────
#
# `compute_quality_score` renormalizes over whatever was measured, so a headline built on a
# third of a style's weight prints exactly like one built on all of it. A company with no peer
# group loses Moat, Valuation and Financial Health together: BNY read 70 (Strong) under the
# Buffett weights with 42% of them rated. The score stays; the report says so (owner decision
# 2026-11-06, "Short line under 75%"). Measured 2026-11-05: a normal report rates 93-97% (no
# report has carried `wall_street` since 2026-09-02), JPM and Berkshire 77-78%, and the five
# no-peer companies measured 34-70%, so 75% separates them cleanly.

SCORE_COVERAGE_FLOOR: float = 0.75

# What a reader calls each vital. `wall_street` is left out on purpose: it is missing from every
# report and has no card, so naming it tells the reader nothing about this company.
_VITAL_READER_NAMES: Dict[str, str] = {
    "moat": "Moat",
    "financial_health": "Financial Health",
    "valuation": "Valuation",
    "profitability": "Profitability",
    "capital_allocation": "Capital Allocation",
    "revenue": "Revenue",
    "forecast": "Forecast",
    "insider": "Insider Activity",
    "macro": "Macro",
}
_COVERAGE_NAMES_SHOWN = 3


def _thin_score(persona_key: str, report: Any) -> Optional[Tuple[float, List[str]]]:
    """(the share of this style's weight that is rated, what a reader calls the unrated parts,
    largest first), or None for a score at or above `SCORE_COVERAGE_FLOOR` and for a report with
    no scores to judge. Reads each vital through `_vital_score`, so rated here means exactly what
    the score counted."""
    vitals = _vitals_of(report)
    if not vitals:
        return None
    weights = PERSONA_WEIGHTS.get(persona_key, _EQUAL_WEIGHTS)
    unrated = sorted(
        (name for name in weights if _vital_score(vitals, name) is None),
        key=lambda name: -weights[name],
    )
    rated = sum(weight for name, weight in weights.items() if name not in unrated)
    if rated >= SCORE_COVERAGE_FLOOR:
        return None
    return rated, [_VITAL_READER_NAMES[name] for name in unrated if name in _VITAL_READER_NAMES]


def unrated_score_parts(persona_key: str, report: Any) -> List[str]:
    """Every unrated part of a thin score, largest first; [] when the score is not thin."""
    thin = _thin_score(persona_key, report)
    return thin[1] if thin else []


def score_coverage_note(persona_key: str, report: Any) -> str:
    """The code-owned line for a report whose score rests on under `SCORE_COVERAGE_FLOOR` of this
    style's weight, "" otherwise. It names the largest unrated parts for THIS style, so the line
    belongs to one persona's report."""
    thin = _thin_score(persona_key, report)
    if thin is None:
        return ""
    rated, parts = thin
    if rated <= 0.0:
        # The deep door prints 0 here and the direct door the Stage A figure.
        return "None of what this style weighs could be rated, so this score is not a rating of the company."

    line = f"This score rests on {rated:.0%} of what this style weighs."
    names = parts[:_COVERAGE_NAMES_SHOWN]
    if not names:
        return line
    if len(names) == 1:
        return f"{line} {names[0]} is not rated."
    return f"{line} {', '.join(names[:-1])} and {names[-1]} are not rated."
