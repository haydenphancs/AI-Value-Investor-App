"""Revenue-denominated figures FMP reports for a company with NO revenue (2026-10-11).

FMP divides by revenue and answers 0 when there is none: grossProfitMargin =
operatingProfitMargin = netProfitMargin = 0 with revenuePerShare 0 in /ratios (every fiscal
year and quarter) and /ratios-ttm, and priceToSalesRatio / assetTurnover 0 too (VKTX, a
pre-revenue biotech, live 2026-10-11). Read as figures, those zeros said a heavy loss-maker
"breaks even", scored Brand Power and Cost Advantage 0.0/10 for every pre-revenue company,
and pinned Biotechnology's peer net-margin median at 0.0% (72 of 213 companies; the
revenue-backed median is -76.9%).

Pure and dependency-free so the median producers (`sector_benchmark_service`,
`industry_benchmark_service`), moat scoring and the report collector share ONE rule.
`profitability_snapshot_service._ttm_margin` (the Profitability card) applies the same rule
and, in addition, requires the TTM revenue per share to be present.
"""

import math
from statistics import median
from typing import Any, Mapping, Optional, Sequence

#: The `sector_benchmarks` metrics that are a margin of revenue. A STORED median of exactly
#: 0 for one of them is the no-revenue answer above counted as a figure: the fiscal rows the
#: 2026-10-04 run wrote (before this rule reached the producers) held 1,113 of them, drawn as
#: a 0.0% peer line on Profit Power, the report drill-down and Cay AI's grounding (Healthcare
#: sector net margin 0.0% for every year 2016-2025, n ~440). The lookup never serves one
#: (`sector_benchmark_lookup.servable_benchmark_rows`, 2026-10-21).
MARGIN_METRICS = frozenset({"gross_margin", "operating_margin", "net_margin", "fcf_margin"})


def is_zero_median(value: Any) -> bool:
    """True when a stored median reads as exactly 0 (``0``, ``0.0``, ``-0.0``,
    ``"0.000000"``). Anything that is not a number is False: unreadable values are another
    gate's job, and guessing would hide real rows."""
    if isinstance(value, bool):
        return False
    try:
        return float(value) == 0.0
    except (TypeError, ValueError):
        return False


def revenue_backed_margin(
    margin: Optional[float], revenue_per_share: Optional[float],
) -> Optional[float]:
    """A margin that can be a real margin, else None.

    Dropped: an exact 0 (the no-revenue answer; a true break-even to the last digit is
    vanishingly rare, and the Profitability card drops it too) and any margin whose revenue
    per share is present and not positive (no revenue, or a negative one that sign-flips a
    loss into a "+113%" margin). A MISSING revenue per share keeps a non-zero margin: FMP
    sent the field on all 1,325 sampled fiscal ratio rows, and requiring it would let a
    vendor schema change silently empty every margin median. A non-finite margin is no
    reading; a non-finite revenue per share counts as missing.
    """
    if margin is None or not math.isfinite(margin) or margin == 0:
        return None
    if (
        revenue_per_share is not None
        and math.isfinite(revenue_per_share)
        and revenue_per_share <= 0
    ):
        return None
    return margin


#: The NARROW rule for a vendor glitch in a just-reported quarter (2026-12-20). FMP's first
#: version of an Oracle quarter carries almost no cost of revenue (gross margin 98.96%, then
#: corrected to 60.0%; the next quarter 99.19%), and that one quarter lifted the TTM card from
#: 0.89x to 1.01x its peers. All three conditions must hold, so a real 95%+ software company, a
#: real business change (operating margin moves too) and an odd old quarter are left alone.
_GROSS_GLITCH_MIN_PCT = 95.0
_GROSS_GLITCH_MIN_JUMP_PTS = 20.0
_GROSS_GLITCH_MAX_OPERATING_MOVE_PTS = 5.0
_GROSS_GLITCH_PRIOR_QUARTERS = 4
_GROSS_GLITCH_MIN_PRIOR = 3


def _finite_number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):      # a JSON integer can exceed any float
        return None
    return number if math.isfinite(number) else None


def newest_gross_margin_is_suspect(
    gross_pct: Sequence[Any], operating_pct: Sequence[Any],
) -> bool:
    """True when the NEWEST quarter's gross margin looks like the vendor glitch above.

    Both series are QUARTERLY margins in percent (60.0 = 60%), OLDEST first, one entry per
    quarter, None for a gap. Suspect = the newest gross margin is at least 95%, more than 20
    points above the median of the four quarters before it, and the newest operating margin is
    less than 5 points from the median of those same quarters. At least three of the four must
    carry both margins; with fewer, or an unreadable newest quarter, nothing is judged (False).

    The caller WITHHOLDS the figure (None / "—"), never replaces it. Only the newest quarter is
    ever judged: an older one has settled, right or wrong."""
    if len(gross_pct) != len(operating_pct) or len(gross_pct) < _GROSS_GLITCH_MIN_PRIOR + 1:
        return False
    new_gross, new_operating = _finite_number(gross_pct[-1]), _finite_number(operating_pct[-1])
    if new_gross is None or new_operating is None or new_gross < _GROSS_GLITCH_MIN_PCT:
        return False
    window = slice(-1 - _GROSS_GLITCH_PRIOR_QUARTERS, -1)
    prior = [
        (gross, operating)
        for gross, operating in zip(
            map(_finite_number, gross_pct[window]), map(_finite_number, operating_pct[window]),
        )
        if gross is not None and operating is not None
    ]
    if len(prior) < _GROSS_GLITCH_MIN_PRIOR:
        return False
    gross_jump = new_gross - median(gross for gross, _ in prior)
    operating_move = abs(new_operating - median(operating for _, operating in prior))
    return (
        gross_jump > _GROSS_GLITCH_MIN_JUMP_PTS
        and operating_move < _GROSS_GLITCH_MAX_OPERATING_MOVE_PTS
    )


def suspect_newest_gross_margin_date(quarterly_income: Any) -> Optional[str]:
    """`newest_gross_margin_is_suspect` on raw FMP QUARTERLY income rows, any order.

    Returns the newest row's ``date`` ("yyyy-MM-dd") when its gross margin must be withheld,
    else None. Margins are grossProfit / revenue and operatingIncome / revenue, None where
    revenue is missing or not positive. Undated and non-dict rows are skipped; of two rows with
    one date the newest filing is read, else the first (`period_labels.newest_filing_per_date`,
    the row Profit Power's chart reads — so the card and the chart withhold the same quarter,
    2026-12-21). Never raises."""
    from app.utils.period_labels import newest_filing_per_date

    by_date: dict = {}
    rows = [
        row for row in (quarterly_income if isinstance(quarterly_income, (list, tuple)) else [])
        if isinstance(row, Mapping) and isinstance(row.get("date"), str) and row["date"]
    ]
    for row in newest_filing_per_date([dict(row) for row in rows]):
        by_date[row["date"]] = row
    dates = sorted(by_date)

    def series(field: str) -> list:
        out = []
        for day in dates:
            numerator = _finite_number(by_date[day].get(field))
            revenue = _finite_number(by_date[day].get("revenue"))
            out.append(
                numerator / revenue * 100
                if numerator is not None and revenue is not None and revenue > 0 else None
            )
        return out

    if newest_gross_margin_is_suspect(series("grossProfit"), series("operatingIncome")):
        return dates[-1]
    return None


def newest_gross_margin_was_withheld(quarterly_points: Any) -> bool:
    """True when a Profit Power quarterly series (oldest first) carries the mark of a withheld
    newest quarter: an operating margin but no gross margin, after at least three of the four
    quarters before it had one. A trailing-twelve-month gross margin that includes that quarter
    is then no reading either. A company with no gross margin at all (a bank's line is left out
    on every point) is False."""
    points = list(quarterly_points) if isinstance(quarterly_points, (list, tuple)) else []
    if len(points) < _GROSS_GLITCH_MIN_PRIOR + 1:
        return False
    newest = points[-1]
    if (
        _finite_number(getattr(newest, "gross_margin", None)) is not None
        or _finite_number(getattr(newest, "operating_margin", None)) is None
    ):
        return False
    prior = points[-1 - _GROSS_GLITCH_PRIOR_QUARTERS:-1]
    return sum(
        _finite_number(getattr(p, "gross_margin", None)) is not None for p in prior
    ) >= _GROSS_GLITCH_MIN_PRIOR


def free_cash_flow_reading(value: Optional[float]) -> Optional[float]:
    """Free cash flow (a total or per share) that can be a real figure, else None.

    FMP fills a cash-flow statement it does not have with zeros: HSBC, a half-year filer,
    reads freeCashFlow = operatingCashFlow = capitalExpenditure = 0 for every quarter, and
    JPM's newest, not-yet-filed quarter read the same (live 2026-10-21). Counted as a figure,
    that 0 drew a flat 0.0% FCF-margin line for the company and set 77 calendar-quarter
    FCF-margin MEDIANS to exactly 0 on the 2026-10-21 recompute (Banks - Diversified alone
    23). A true free cash flow of exactly 0 to the last unit is vanishingly rare, so an exact
    0 is no reading — the same rule as `revenue_backed_margin`. A non-finite value is no
    reading either; a negative one is real (kept)."""
    if value is None or not math.isfinite(value) or value == 0:
        return None
    return value


def operating_cash_flow_reading(value: Optional[float]) -> Optional[float]:
    """Operating cash flow that can be a real figure, else None (2026-11-14).

    The same zero-fill as free cash flow: a cash-flow statement FMP does not have reads
    operatingCashFlow = 0 (HSBC's quarters, JPM's not-yet-filed quarter — see
    `free_cash_flow_reading`), and charted as a figure it drew a 0.00 bar with a -100% YoY. A
    company whose operations moved exactly no cash to the last unit is vanishingly rare, so an
    exact 0 (``-0.0`` too) is no reading, nor is a non-finite value. A negative is real (kept):
    a cash burn is a figure, not a blank."""
    if value is None or not math.isfinite(value) or value == 0:
        return None
    return value


def capital_expenditure_reading(value: Optional[float]) -> Optional[float]:
    """Capital expenditure as the cash SPENT (a positive amount), else None (2026-11-14).

    FMP files ``capitalExpenditure`` NEGATIVE — an outflow on the cash-flow statement — so a
    finite negative value is returned flipped (-value): "spent 2.78B", which is what a person
    means by capex and what a year-over-year change of spending must be computed on. No
    reading (None):

    * 0 / ``-0.0`` — FMP's zero-fill for a statement it does not have (`free_cash_flow_reading`),
      never "spent nothing";
    * a POSITIVE value — a sign anomaly or disposals netted into the line. Flipping it would
      present cash RECEIVED as spending, and keeping it would print a negative "spend"; the
      caller logs it (`[growth-capex-sign]`);
    * a non-finite value.
    """
    if value is None or not math.isfinite(value) or value >= 0:
        return None
    return -value


def sga_reading(value: Optional[float]) -> Optional[float]:
    """SG&A (a total, or its share of revenue) that can be a real figure, else None.

    FMP writes 0 for a company whose statements do not use that line, so an exact 0 is a
    blank: every one of the 209 FY2025 zeros in the benchmark universe also has blank G&A and
    selling lines, Progressive reads 0 on $87.6B of revenue and $11.6B of operating costs, and
    MetLife reads $6.0B for FY2024 and 0 for FY2025 (measured 2026-11-06). No company with
    revenue spends nothing on selling and administration, so the median and the company side
    share this rule: counted as 0%, six blanks took the Insurance - Diversified median from
    7.78% to 4.45%, and scored against that median a blank would read as a perfect 10. A
    negative or non-finite value is no reading either. `researchAndDevelopmentExpenses` does
    NOT follow this rule: a company can have no R&D, and both sides read its 0 as a figure.
    """
    if value is None or not math.isfinite(value) or value <= 0:
        return None
    return value


def revenue_scaled_ratio(value: Optional[float]) -> Optional[float]:
    """Price-to-sales or asset turnover, else None: both are positive whenever the company
    has revenue (price / revenue per share; revenue / assets), so FMP's 0 (no revenue) or a
    negative (negative revenue) is no reading, nor is a non-finite value."""
    if value is None or not math.isfinite(value) or value <= 0:
        return None
    return value
