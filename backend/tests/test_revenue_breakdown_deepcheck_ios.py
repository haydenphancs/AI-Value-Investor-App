"""Revenue Breakdown chart — iOS deep-check guards + a Python port of its geometry (2026-09-30).

Findings #8, #9, #15, #84 (and the iOS half of #83) of the Financials-tab review. The
"How X Makes Money" waterfall sized its 320pt plot from `max(totalRevenue, totalCosts)` with
a floor fixed at 0 in a PROFIT year, never looked at net income for the top, stood a zero
-revenue chart on a constant 1-dollar scale, and laid each column out as a spacer stack that
its frame CENTRED when over-full. Nothing clipped. So:

  * an operating loss rescued by other income (Lyft FY2024 shape) ran the cost column out
    of the bottom of the frame — into the legend;
  * net income above revenue (eBay FY2021 shape) drew the profit bar over the header;
  * a pre-revenue SPAC with trust income drew a bar billions of points tall;
  * a small loss left no room for "-Net Loss", and centring lifted the bar off zero.

The chart now sizes itself from what is DRAWN (one rule for profit and loss, plus a
closed-form caption reservation), places bars by offset, overlays captions, clips as a
backstop, and shows "No revenue reported" when nothing reaches a dollar.

Part 1 is a faithful Python port of `RevenueBreakdownChartView`'s bounds + column extents,
run over the review's fixtures; it also runs the OLD rule over the same fixtures to prove
they really overflowed (so the port is not vacuously green). Part 2 is the source scan that
pins the Swift to that port — comment-stripped, brace-bound, mutation-tested once by hand
(`.claude/rules/testing.md` §3).

The credit lane (2026-10-22). A CREDIT line (other income, a tax benefit, other operating
income) was listed in the legend in green and drawn nowhere: `costWaterfallBar` filters it
out of the cost stack and no other view drew it. INTC FY2025 (live FMP) showed "Other Income,
net 3.5B" beside a cost column ending at −3.745B over a −0.267B net-loss bar — a ~12.6pt gap
with nothing in it. The cost column now splits when the year has credits: the costs keep a
35pt lane, and an 18pt green lane rises from their foot by the credits. Because the
backend's "Interest & Other" is the plug `revenue − CoS − OpEx − tax − NI`, that lane ends at
net income exactly (within the ±3% segment band when the segments do not net to revenue).
"""
from __future__ import annotations

import math
import pathlib
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import pytest

# ── Part 1: geometry port ───────────────────────────────────────────────────────────

H = 320.0            # chartHeight
L = 22.0             # captionAllowance
MIN_BAR = 2.0        # minimumNetBarHeight
LABEL_GAP = 16.0     # minimumLabelGap
MIN_CREDIT = 2.0     # minimumCreditStepHeight
MIN_GAP = 4.0        # minimumNetGapHeight
MAX_BAR_W = 55.0     # maxBarWidth
BAR_SHARE = 0.75     # barShareOfSlot
GAP = 2.0            # caption ↔ bar gap (the alignmentGuide offset)
TEXT_H = 17.0        # one captionSmall line at its 1.4× Dynamic Type cap (14pt font)
OLD_TEXT_H = 13.0    # the same line at the default size — what the old layout stacked
EPS = 1e-6
B = 1e9


@dataclass
class Card:
    """Mirror of `RevenueBreakdownData`'s inputs (the iOS model, not the DTO)."""
    segments: List[float]
    cogs: float
    opex: float
    tax: float
    ni: Optional[float] = None            # reportedNetIncome
    other: Optional[float] = None         # otherExpense
    elim: Optional[float] = None          # intersegmentEliminations

    # -- model ports (RevenueBreakdownModels.swift) --
    @property
    def total_revenue(self) -> float:
        return sum(self.segments)

    @property
    def net_revenue(self) -> float:
        return self.total_revenue - (self.elim or 0.0)

    def cost_items(self) -> List[Tuple[float, bool]]:
        lines = [self.cogs, self.opex, self.tax] + ([self.other] if self.other is not None else [])
        return [(-v, True) if v < 0 else (v, False) for v in lines]          # costLine

    def waterfall_items(self) -> List[Tuple[float, bool]]:
        step = [(self.elim, False)] if self.elim is not None and self.elim > 0 else []
        return step + self.cost_items()

    @property
    def drawn(self) -> float:                                                # drawnWaterfallTotal
        return sum(v for v, credit in self.waterfall_items() if not credit)

    def credits(self) -> List[float]:                                        # creditItems
        return [v for v, credit in self.waterfall_items() if credit]

    @property
    def credit_total(self) -> float:                                         # drawnCreditTotal
        return sum(self.credits())

    @property
    def credit_top(self) -> float:                                           # creditStepTop
        return self.total_revenue - self.drawn + self.credit_total

    @property
    def total_costs(self) -> float:
        return self.cogs + self.opex + self.tax + (self.other or 0.0)

    @property
    def net_profit(self) -> float:
        return self.ni if self.ni is not None else self.net_revenue - self.total_costs

    @property
    def is_profit(self) -> bool:
        return self.net_profit >= 0

    @property
    def has_chartable_magnitude(self) -> bool:
        largest = max(self.total_revenue, self.drawn, abs(self.net_profit))
        return math.isfinite(largest) and largest >= 1


# -- view ports (RevenueBreakdownChartView.swift) --

def ceiling(c: Card) -> float:
    # 2026-12-21 (RB-IOS-3): the drawn cost lane no longer sizes the TOP — it hangs down from
    # the revenue top, so nothing is drawn at that level above zero (it sized the floor only).
    return max(c.total_revenue, c.net_profit, c.credit_top, 0.0) * 1.1


def floor_(c: Card) -> float:
    return min(c.net_profit, c.total_revenue - c.drawn, 0.0) * 1.2


def top(c: Card) -> float:                                                   # chartTopValue
    if not c.is_profit:
        return ceiling(c)
    needed = (c.net_profit * H - L * bottom(c)) / (H - L)
    return max(ceiling(c), needed) if math.isfinite(needed) else ceiling(c)


def shows_gap(c: Card) -> bool:                                              # showsNetLossGap
    return (not c.is_profit) and c.credit_total > 0 and c.other is not None and c.ni is not None


def long_slack(c: Card) -> float:                                            # longSegmentSlack
    return max(c.credit_top - c.net_profit, 0.0) if shows_gap(c) else 0.0


def max_stretch(c: Card) -> float:                                           # maximumCostStretch
    return MIN_GAP + len(c.credits()) * MIN_CREDIT if shows_gap(c) else 0.0


def bottom(c: Card) -> float:                                                # chartBottomValue
    if c.is_profit:
        return floor_(c)
    l = L + ((MIN_GAP - MIN_BAR) if shows_gap(c) else 0.0)
    needed = (c.net_profit * H - l * top(c)) / (H - l)
    b = min(floor_(c), needed) if math.isfinite(needed) else floor_(c)
    e = max_stretch(c) + (L if shows_gap(c) else 0.0)                       # + the credit caption
    if e > 0:
        stretched = ((c.total_revenue - c.drawn - long_slack(c)) * H - e * top(c)) / (H - e)
        if math.isfinite(stretched):
            b = min(b, stretched)
    return b


def net_bar_height(c: Card) -> float:                                        # netBarHeight
    if c.net_profit == 0:
        return 0.0
    true_h = abs(c.net_profit) * H / rng(c)
    return max(true_h, MIN_GAP if shows_gap(c) else MIN_BAR)


def credit_steps(c: Card) -> List[float]:                                    # creditStepHeight
    ppu = H / rng(c)
    return [max(v * ppu, MIN_CREDIT) for v in c.credits()]


def cost_stretch(c: Card) -> float:                                          # costStretch
    if not shows_gap(c):
        return 0.0
    ppu = H / rng(c)
    lane_top_depth = -c.credit_top * ppu - (sum(credit_steps(c)) - c.credit_total * ppu)
    short_slack = max(c.net_profit - c.credit_top, 0.0) * ppu
    s = net_bar_height(c) - lane_top_depth
    return min(max(s, -short_slack), max_stretch(c) + long_slack(c) * ppu)


def rng(c: Card) -> float:
    r = top(c) - bottom(c)
    return r if r > 0 and math.isfinite(r) else 1.0


def y(c: Card, v: float) -> float:
    return (top(c) - v) / rng(c) * H


def zero_y(c: Card) -> float:
    frac = -bottom(c) / rng(c) if bottom(c) < 0 else 0.0
    return H * (1 - frac)


def extents(c: Card) -> dict:
    """[top, bottom] of every drawn thing, in points from the plot top."""
    ppu = H / rng(c)
    z = zero_y(c)
    rev_top = y(c, c.total_revenue)
    rev = (rev_top, rev_top + c.total_revenue / rng(c) * H)
    cost_top = max((top(c) - c.total_revenue) * ppu, 0.0)
    cost = (cost_top, cost_top + c.drawn * ppu + cost_stretch(c))
    bar_h = net_bar_height(c)
    if c.is_profit:
        net = (z - bar_h, z)
        caption = (z - bar_h - GAP - TEXT_H, z - bar_h - GAP)
    else:
        net = (z, z + bar_h)
        caption = (z + bar_h + GAP, z + bar_h + GAP + TEXT_H)
    out = {"revenue": rev, "cost": cost, "net": net, "caption": caption, "zero": z}
    if c.credit_total > 0:                                                   # creditStepBar
        steps = credit_steps(c)
        foot = max((top(c) - c.total_revenue) * ppu, 0.0) + c.drawn * ppu + cost_stretch(c)   # footY
        out["credit"] = (foot - sum(steps), foot)
        out["credit_steps"] = steps
        if shows_gap(c):                                                     # its amount caption
            out["credit_caption"] = (foot + GAP, foot + GAP + TEXT_H)
    return out


def grid_values(c: Card) -> List[float]:
    quarter_step = c.net_revenue * 0.25 / rng(c) * H
    if c.is_profit and c.net_revenue > 0 and quarter_step >= LABEL_GAP:
        r = c.net_revenue
        ladder = [0.0, r * 0.25, r * 0.5, r * 0.75, r]
        frac = -bottom(c) / rng(c) if bottom(c) < 0 else 0.0
        return ([bottom(c)] + ladder) if bottom(c) < 0 and frac * H >= LABEL_GAP else ladder
    step = rng(c) / 4
    quarters = [bottom(c), bottom(c) + step, bottom(c) + 2 * step, bottom(c) + 3 * step, top(c)]
    # 2026-12-21 (RB-IOS-2), mirrors the Swift: a plot spanning zero labels its break-even
    # line, and keeps a quarter tick only a full label from every tick already kept.
    if not (bottom(c) < 0 < top(c)):
        return quarters
    ppu = H / rng(c)
    kept = [0.0]
    for v in quarters:
        if all(abs(k - v) * ppu >= LABEL_GAP for k in kept):
            kept.append(v)
    return sorted(kept)


def _swift_round(x: float) -> int:
    return int(math.copysign(math.floor(abs(x) + 0.5), x))


def percentage_labels(c: Card) -> List[str]:
    if not c.net_revenue > 0:
        return ["—" for _ in grid_values(c)]
    out = []
    for v in grid_values(c):
        pct = v / c.net_revenue * 100
        out.append("—" if not math.isfinite(pct) or abs(pct) > 9999 else f"{_swift_round(pct)}%")
    return out


# -- the OLD rule, for the non-vacuity control --

def old_overflows(c: Card) -> bool:
    """True when some column of the pre-fix layout was taller than its 320pt frame."""
    m = max(c.total_revenue, c.total_costs)
    t = m * 1.1 if m > 0 else 1.0
    b = 0.0 if c.is_profit else min(c.net_profit, c.total_revenue - c.drawn, 0.0) * 1.2
    r = t - b if t - b > 0 else 1.0
    ppu = H / r
    zero_frac = 0.0 if c.is_profit else abs(b) / r
    rev_col = c.total_revenue / r * H + (0 if c.is_profit else zero_frac * H)
    cost_col = max((t - c.total_revenue) * ppu, 0) + c.drawn * ppu
    nb = abs(c.net_profit) * ppu
    net_col = (OLD_TEXT_H + 2 + nb) if c.is_profit else (H * (1 - zero_frac) + nb + 2 + OLD_TEXT_H)
    return max(rev_col, cost_col, net_col) > H + 0.5


# The review's fixtures. Units are dollars; `other` is what the backend's plug sends:
# reported_revenue − cogs − opex − tax − net_income.
FIXTURES = {
    # #15 Lyft FY2024 shape: operating loss, tiny net profit, other income a credit.
    "lyft24_op_loss_net_profit": Card([5.786 * B], 3.4 * B, 2.54 * B, 0.01 * B, ni=0.023 * B,
                                      other=(5.786 - 3.4 - 2.54 - 0.01 - 0.023) * B),
    # #15 eBay FY2021 shape: net income above revenue from a one-off gain.
    "ebay21_ni_above_revenue": Card([10.42 * B], 3.0 * B, 5.0 * B, 1.5 * B, ni=13.6 * B,
                                    other=(10.42 - 9.5 - 13.6) * B),
    # #9(a): NI 3x revenue.
    "ni_three_x_revenue": Card([1 * B], 0.3 * B, 0.5 * B, 0.1 * B, ni=3 * B, other=(1 - 0.9 - 3) * B),
    # #9(b): pre-revenue SPAC with trust-interest income — the 1-dollar scale.
    "spac_zero_revenue_profit": Card([0.0], 0.0, 2e6, 1e6, ni=8e6, other=0 - 2e6 - 1e6 - 8e6),
    # #8 Example A: operating loss covered by non-operating income.
    "example_a_credit_rescue": Card([10 * B], 8 * B, 4 * B, 0.5 * B, ni=1 * B, other=(10 - 12.5 - 1) * B),
    # #8 Example B: valuation-allowance release (tax is a credit).
    "example_b_tax_benefit": Card([5 * B], 3 * B, 2.5 * B, -1 * B, ni=0.3 * B,
                                  other=(5 - 3 - 2.5 + 1 - 0.3) * B),
    # #8 third trigger: a stack 3% short of revenue ("exact" band) on thin margins.
    "thin_margin_short_stack": Card([97 * B], 70 * B, 25 * B, 4 * B, ni=1 * B, other=0.0),
    # #15 / #84: small losses.
    "small_loss_50b": Card([50 * B], 40 * B, 9.5 * B, 0.5 * B, ni=-0.5 * B, other=0.5 * B),
    "small_loss_10b": Card([10 * B], 6 * B, 3.5 * B, 0.3 * B, ni=-0.05 * B, other=0.25 * B),
    "loss_10b_costs_11b": Card([10 * B], 7 * B, 3.5 * B, 0.5 * B, ni=-1 * B, other=0.0),
    # INTC FY2025: gross stack + eliminations, a credit, the loss-floor fixture.
    "intc25_gross_with_credit": Card([32.228 * B, 17.826 * B, 16.919 * B, 3.563 * B], 34.478 * B,
                                     18.398 * B, 1.531 * B, ni=-0.267 * B,
                                     other=(52.853 - 34.478 - 18.398 - 1.531 + 0.267) * B,
                                     elim=17.683 * B),
}

CONTROLS = {
    # Ordinary shapes that must keep rendering inside the frame (and did before).
    "apple_sample": Card([205.5 * B, 73.1 * B, 32.2 * B, 25.1 * B, 20.45 * B], 192 * B, 91 * B, 5 * B),
    "rivian_sample": Card([4.4 * B, 0.3 * B, 0.1 * B], 6.5 * B, 3.2 * B, 0.05 * B),
    "lmt_credit_opex": Card([75.06 * B], 67.429 * B, -0.112 * B, 1.0 * B, ni=5.0 * B,
                            other=(75.06 - 67.429 + 0.112 - 1.0 - 5.0) * B),
    "biotech_pre_revenue_loss": Card([0.0], 0.0, 500e6, 0.0, ni=-480e6, other=0 - 500e6 + 480e6),
    "negative_revenue_filer": Card([0.0], 0.5 * B, 0.3 * B, 0.0, ni=-2.0 * B,
                                   other=(-1.2 - 0.5 - 0.3 + 2.0) * B),
    "breakeven_exact_zero": Card([10 * B], 6 * B, 4 * B, 0.0, ni=0.0, other=0.0),
    "extreme_gain_1e6x": Card([1 * B], 0.3 * B, 0.5 * B, 0.1 * B, ni=1e15, other=1 * B - 0.9 * B - 1e15),
    "extreme_loss_1e6x": Card([1e6], 0.0, 1e12, 0.0, ni=-1e12 + 1e6, other=0.0),
    "one_dollar_revenue": Card([1.0], 0.0, 0.0, 0.0, ni=0.0, other=1.0),
    # ── The credit lane (2026-10-22) ──
    # Live INTC FY2025 (FMP): OpEx is 20.589B, not the fixture's 18.398B, so the plug is a
    # 3.478B credit and the cost lane ends at −3.745B under a −0.267B loss.
    "intc25_live": Card([32.228 * B, 17.826 * B, 16.919 * B, 3.563 * B], 34.478 * B, 20.589 * B,
                        1.531 * B, ni=-0.267 * B,
                        other=(52.853 - 34.478 - 20.589 - 1.531 + 0.267) * B, elim=17.683 * B),
    # `sampleMultipleCredits`: a tax benefit THEN other income, stacked in one lane that
    # crosses zero (an operating loss that ends as a small profit).
    "multiple_credits_sample": Card([8 * B], 5 * B, 4.2 * B, -0.6 * B, ni=0.4 * B,
                                    other=(8 - 5 - 4.2 + 0.6 - 0.4) * B),
    # A 1M credit on 50B of revenue is ~0.005pt tall: the step floor must keep it visible.
    "tiny_credit_2pt_floor": Card([50 * B], 40 * B, 9.5 * B, 0.5 * B, ni=1e6, other=-1e6),
    # An older backend sends no plug: a big tax benefit then ends the lane (22B) far above
    # the reported net income (5B) and above revenue — only `creditStepTop` in the ceiling
    # keeps it inside the plot.
    "tax_benefit_no_plug": Card([10 * B], 2 * B, 1 * B, -15 * B, ni=5 * B),
    # Segments 3% short of the 100B the plug was taken against (the "exact" band): the lane
    # ends 3B (3% of revenue) below net income, not at it.
    "segment_band_3pct_short": Card([97 * B], 60 * B, 45 * B, 1 * B, ni=-2 * B,
                                    other=(100 - 60 - 45 - 1 + 2) * B),
    # Segments 2.9% LONG of the 100B the plug was taken against: the lane's value top sits
    # 2.9B ABOVE a −3B loss — the review's "gap under 1pt" case (2026-12-07).
    "segment_band_long_small_loss": Card([102.9 * B], 60 * B, 45 * B, 1 * B, ni=-3 * B,
                                         other=(100 - 60 - 45 - 1 + 3) * B),
    # 1% long with a −1B loss: unstretched, the lane would end AT or above zero.
    "segment_band_long_lane_at_zero": Card([101 * B], 60 * B, 45 * B, 1 * B, ni=-1 * B,
                                           other=(100 - 60 - 45 - 1 + 1) * B),
    # FMP with no revenue line: reported NI, no plug — the lane is unrelated to the loss,
    # so no gap mode (the chart stays true to scale).
    "no_plug_loss_with_tax_credit": Card([10 * B], 6 * B, 4.2 * B, -0.1 * B, ni=-0.5 * B),
}

# Plug-carrying shapes whose segments net to the revenue the plug was taken against: the
# credit lane's VALUE top is net income exactly.
LANE_ENDS_AT_NI = (
    "intc25_gross_with_credit", "intc25_live", "lyft24_op_loss_net_profit", "ebay21_ni_above_revenue",
    "multiple_credits_sample", "example_a_credit_rescue", "example_b_tax_benefit", "lmt_credit_opex",
    "spac_zero_revenue_profit", "biotech_pre_revenue_loss", "ni_three_x_revenue", "extreme_gain_1e6x",
    "tiny_credit_2pt_floor",
)
# The three the review named: credits tall enough that no step floor binds, so the lane top
# sits on net income to the point.
LANE_TOP_EXACT = ("intc25_gross_with_credit", "intc25_live", "lyft24_op_loss_net_profit",
                  "ebay21_ni_above_revenue")

ALL = {**FIXTURES, **CONTROLS}


@pytest.mark.parametrize("name", list(FIXTURES))
def test_the_old_rule_really_overflowed_on_every_regression_fixture(name):
    """Non-vacuity control: each fixture is one the old layout drew out of its frame."""
    assert old_overflows(FIXTURES[name]), f"{name} never overflowed — it proves nothing"


@pytest.mark.parametrize("name", list(ALL))
def test_every_column_and_caption_stays_inside_the_plot(name):
    c = ALL[name]
    assert c.has_chartable_magnitude
    e = extents(c)
    for part in ("revenue", "cost", "net", "caption") + tuple(k for k in ("credit", "credit_caption") if k in e):
        lo, hi = e[part]
        assert all(math.isfinite(v) for v in (lo, hi)), (name, part, e[part])
        assert lo >= -EPS and hi <= H + EPS, f"{name}: {part} spans {lo:.1f}..{hi:.1f} in a {H:.0f}pt plot"


@pytest.mark.parametrize("name", list(ALL))
def test_bars_stand_on_the_zero_line_and_the_waterfall_starts_at_the_stack_top(name):
    c = ALL[name]
    e = extents(c)
    z = e["zero"]
    assert e["revenue"][1] == pytest.approx(z, abs=1e-6), "the revenue stack must stand on zero"
    if c.is_profit:
        assert e["net"][1] == pytest.approx(z, abs=1e-6), "the profit bar must stand on zero"
    else:
        assert e["net"][0] == pytest.approx(z, abs=1e-6), "the loss bar must hang FROM zero"
    assert e["cost"][0] == pytest.approx(e["revenue"][0], abs=1e-6), \
        "the cost column's top must line up with the revenue top"


@pytest.mark.parametrize("name", list(ALL))
def test_the_bounds_contain_every_drawn_value(name):
    c = ALL[name]
    t, b = top(c), bottom(c)
    assert b <= 0 <= t and t > b
    assert t >= c.total_revenue - EPS and t >= c.net_profit - EPS
    assert b <= c.total_revenue - c.drawn + EPS and b <= c.net_profit + EPS
    if c.credit_total > 0:
        assert t >= c.credit_top - EPS, "the credit lane's top is above the plot"


@pytest.mark.parametrize("name", LANE_ENDS_AT_NI)
def test_the_credit_lane_rises_from_the_cost_foot_to_net_income(name):
    c = ALL[name]
    e = extents(c)
    assert "credit" in e, f"{name}: a credit year draws no credit lane"
    lane_top, lane_bottom = e["credit"]
    assert lane_bottom == pytest.approx(e["cost"][1], abs=1e-6), "the lane must start at the cost lane's foot"
    assert c.credit_top == pytest.approx(c.net_profit, rel=1e-9, abs=1e-3), \
        "with the backend's plug the lane's value top IS net income"
    if shows_gap(c):
        # A loss year: the band above the lane is the loss, the same height as the red bar.
        assert lane_top == pytest.approx(e["net"][1], abs=1e-6), (name, lane_top, e["net"])
        return
    # Points: the lane top is net income's level, raised only by a step's 2pt floor.
    ppu = H / rng(c)
    floored = sum(MIN_CREDIT - v * ppu for v in c.credits() if v * ppu < MIN_CREDIT)
    assert lane_top == pytest.approx(y(c, c.net_profit) - floored, abs=1e-6)
    # Level with the net bar, which itself differs from its value only by ITS 2pt floor.
    net_end = e["net"][0] if c.is_profit else e["net"][1]
    assert abs(lane_top - net_end) <= MIN_BAR + floored + 1e-6, (name, lane_top, net_end)


@pytest.mark.parametrize("name", LANE_TOP_EXACT)
def test_the_reviewed_shapes_end_the_lane_on_net_income_to_the_point(name):
    c = ALL[name]
    e = extents(c)
    ppu = H / rng(c)
    assert all(v * ppu >= MIN_CREDIT for v in c.credits()), "a floor binds — the exact check proves less"
    if shows_gap(c):
        assert e["credit"][0] == pytest.approx(e["zero"] + max(abs(c.net_profit) * ppu, MIN_GAP), abs=1e-6)
    else:
        assert e["credit"][0] == pytest.approx(y(c, c.net_profit), abs=1e-6)


def test_intc_live_the_gap_the_lane_fills_is_the_12_6pt_the_user_saw():
    """Non-vacuity: before the lane, INTC's cost column ended ~12.6pt below its net-loss bar
    with nothing drawn between them — the reported bug, in points. The lane is that tall
    still: the visible net-loss gap moves the cost foot, never the lane's own height."""
    c = CONTROLS["intc25_live"]
    e = extents(c)
    assert c.total_revenue - c.drawn == pytest.approx(-3.745 * B, abs=1e6), "the live foot is −3.745B"
    gap = (c.total_revenue - c.drawn - c.net_profit) * -H / rng(c)
    # 12.6pt when reported; 11.7pt since the credit caption's reservation (2026-12-07)
    # lowered the floor and so the scale; 12.5pt since the top stopped counting the cost
    # lane's length (2026-12-21, RB-IOS-3). Still far from the sub-point it would hide in.
    assert gap == pytest.approx(12.5, abs=0.3), gap
    assert e["credit"][1] - e["credit"][0] == pytest.approx(gap, abs=1e-6), "the lane fills exactly that gap"


# ── The visible net-loss gap (owner 2026-12-07) ──

GAP_SHAPES = tuple(n for n, c in ALL.items() if shows_gap(c))


def test_the_gap_shapes_are_the_loss_years_with_credits():
    assert set(GAP_SHAPES) == {"intc25_gross_with_credit", "intc25_live", "biotech_pre_revenue_loss",
                               "segment_band_3pct_short", "segment_band_long_small_loss",
                               "segment_band_long_lane_at_zero"}, GAP_SHAPES
    assert not shows_gap(CONTROLS["no_plug_loss_with_tax_credit"]), "no plug → no gap mode"
    assert CONTROLS["no_plug_loss_with_tax_credit"].credit_top < 0, "it would have qualified under the old gate" 


@pytest.mark.parametrize("name", GAP_SHAPES)
def test_the_band_above_the_green_column_is_the_loss_bar(name):
    """The empty band between zero and the green top is the loss, as tall as the red bar."""
    c = ALL[name]
    e = extents(c)
    band = e["credit"][0] - e["zero"]
    red = e["net"][1] - e["net"][0]
    assert e["net"][0] == pytest.approx(e["zero"], abs=1e-6)
    # Both sides of the ±3% segment band too: the stretch (or a ≤3% shortening) pays for it.
    assert band == pytest.approx(red, abs=1e-6), (name, band, red)
    assert band >= MIN_GAP - 1e-6, f"{name}: the gap is {band:.2f}pt — not clearly visible"


def test_intc_was_under_a_point_and_now_shows_the_4pt_gap():
    """Non-vacuity: the −267M loss is under 1pt true to scale — the reported 'no gap'."""
    c = CONTROLS["intc25_live"]
    e = extents(c)
    assert abs(c.net_profit) * H / rng(c) < 1.0
    assert e["credit"][0] - e["zero"] == pytest.approx(MIN_GAP, abs=1e-6)
    assert e["net"][1] - e["net"][0] == pytest.approx(MIN_GAP, abs=1e-6)


@pytest.mark.parametrize("name", GAP_SHAPES)
def test_the_cost_stretch_is_small_bounded_and_keeps_the_lane_true(name):
    c = ALL[name]
    e = extents(c)
    ppu = H / rng(c)
    st = cost_stretch(c)
    short = max(c.net_profit - c.credit_top, 0.0) * ppu
    assert -short - 1e-9 <= st <= max_stretch(c) + long_slack(c) * ppu + 1e-9
    assert c.drawn * ppu + st > 0
    cost_h = e["cost"][1] - e["cost"][0]
    assert cost_h == pytest.approx(c.drawn * ppu + st, abs=1e-6)
    assert e["credit"][1] == pytest.approx(e["cost"][1], abs=1e-6), "the lane must start at the cost foot"
    assert e["credit"][1] - e["credit"][0] == pytest.approx(sum(credit_steps(c)), abs=1e-6), \
        "the green column must keep its own height"


def test_intc_stretch_is_a_few_percent_of_the_cost_column():
    c = CONTROLS["intc25_live"]
    e = extents(c)
    st = cost_stretch(c)
    assert 2.0 < st < 4.0, st                     # 4pt gap − ~1pt true loss
    assert st / (e["cost"][1] - e["cost"][0]) < 0.03


def test_a_loss_already_taller_than_the_floor_is_drawn_true():
    c = CONTROLS["biotech_pre_revenue_loss"]
    ppu = H / rng(c)
    assert abs(c.net_profit) * ppu > MIN_GAP, "this shape must have a naturally visible loss"
    assert net_bar_height(c) == pytest.approx(abs(c.net_profit) * ppu)
    assert cost_stretch(c) == pytest.approx(0.0, abs=1e-6)


@pytest.mark.parametrize("name", [n for n in ALL if n not in GAP_SHAPES])
def test_no_stretch_and_the_2pt_floor_everywhere_else(name):
    c = ALL[name]
    assert cost_stretch(c) == 0.0 and max_stretch(c) == 0.0
    if c.net_profit != 0:
        assert net_bar_height(c) == pytest.approx(max(abs(c.net_profit) * H / rng(c), MIN_BAR))


def test_several_credits_stack_in_one_lane_across_the_zero_line():
    c = CONTROLS["multiple_credits_sample"]
    e = extents(c)
    assert len(c.credits()) == 2 and len(e["credit_steps"]) == 2
    top_y, bottom_y = e["credit"]
    assert bottom_y > e["zero"] > top_y, "this lane crosses zero — the zero line must cut through it"


def test_a_sliver_of_credit_still_draws_a_2pt_step():
    c = CONTROLS["tiny_credit_2pt_floor"]
    e = extents(c)
    assert c.credits()[0] * H / rng(c) < 0.1, "the credit must really be sub-pixel for this to prove anything"
    assert e["credit_steps"] == [MIN_CREDIT]


def test_without_the_plug_the_ceiling_still_holds_the_lane():
    """An older backend sends no "Interest & Other": the credit lane then ends where the
    credits take it, not at net income. Without `creditStepTop` in the ceiling, this lane's
    top would be cut off by the plot top."""
    c = CONTROLS["tax_benefit_no_plug"]
    assert c.credit_top > max(c.total_revenue, c.net_profit, c.drawn), "the new ceiling term must bind"
    old_top = max(max(c.total_revenue, c.net_profit, c.drawn, 0.0) * 1.1,
                  (c.net_profit * H - L * bottom(c)) / (H - L))
    assert old_top < c.credit_top, "the old ceiling would have contained it anyway — proves nothing"
    assert top(c) >= c.credit_top


def test_a_short_segment_stack_ends_the_lane_inside_the_band():
    c = CONTROLS["segment_band_3pct_short"]
    reported = 100 * B
    assert c.credit_top != pytest.approx(c.net_profit), "the band case must not be exact"
    assert abs(c.credit_top - c.net_profit) <= 0.03 * reported + EPS


# Plot widths between the two 50pt axes: the small phone (slot B, 390pt) and the large one
# (slot A, 402pt), measured on the simulator 2026-12-07, plus a 375pt phone / Display Zoom
# (~211pt) and a narrower worst case.
_PLOT_WIDTHS = (200.0, 211.0, 226.0, 238.0)
# "-Net Loss" in captionSmall (10pt) is ~46pt wide; at the 1.4× text cap ~64pt.
_NET_CAPTION_WIDTHS = (46.0, 64.0)


def _columns(plot_w: float, with_credit: bool) -> Tuple[float, List[float]]:
    """chartContent's slot layout: (barWidth, centre x of each drawn column)."""
    count = 4 if with_credit else 3
    slot = max(plot_w, 0.0) / count
    bar = min(MAX_BAR_W, slot * BAR_SHARE)
    return bar, [slot * (i + 0.5) for i in range(count)]


@pytest.mark.parametrize("plot_w", _PLOT_WIDTHS)
@pytest.mark.parametrize("with_credit", [False, True])
def test_every_column_has_one_width_and_they_sit_evenly(plot_w, with_credit):
    bar, centres = _columns(plot_w, with_credit)
    edges = [(x - bar / 2, x + bar / 2) for x in centres]
    gaps = [b[0] - a[1] for a, b in zip(edges, edges[1:])]
    assert edges[0][0] >= 0 and edges[-1][1] <= plot_w, "a bar leaves the plot"
    assert min(gaps) >= 10 - EPS, f"bars crowd each other: {gaps}"
    assert max(gaps) - min(gaps) < EPS, "columns are not evenly spaced"
    # The free margins at the two ends match: the row is balanced, not pushed to one side.
    assert edges[0][0] == pytest.approx(plot_w - edges[-1][1])
    if not with_credit:
        assert bar == MAX_BAR_W or plot_w < 220, "three columns lost their 55pt on a phone"


@pytest.mark.parametrize("plot_w", _PLOT_WIDTHS)
@pytest.mark.parametrize("with_credit", [False, True])
@pytest.mark.parametrize("caption_w", _NET_CAPTION_WIDTHS)
def test_the_net_caption_stays_in_its_slot(plot_w, with_credit, caption_w):
    """netProfitBar caps its caption at the slot width (`captionMaxWidth: slotWidth`): inside
    the plot, clear of the column before it, and shrunk no further than 0.7."""
    bar, centres = _columns(plot_w, with_credit)
    slot = plot_w / len(centres)
    drawn = min(caption_w, slot)
    left, right = centres[-1] - drawn / 2, centres[-1] + drawn / 2
    assert right <= plot_w + EPS, "the caption is cut at the plot edge"
    assert left >= centres[-2] + bar / 2 + 4, "the caption runs over the column before it"
    assert drawn / caption_w >= 0.7, "the caption would need to shrink past minimumScaleFactor"
    if caption_w == 46.0 and plot_w >= 226:
        assert drawn == caption_w, "a default-size caption shrank on a real phone"


def test_a_profit_year_whose_waterfall_dips_below_zero_gets_a_zero_line():
    c = FIXTURES["lyft24_op_loss_net_profit"]
    assert c.is_profit and bottom(c) < 0, "the floor is no longer pinned at 0 in a profit year"
    assert zero_y(c) < H


def test_the_caption_reservation_is_exact_not_iterated():
    """(NI − bottom)·h/(top − bottom) == l at the binding constraint, to rounding."""
    c = FIXTURES["small_loss_10b"]
    assert bottom(c) < floor_(c), "the caption, not the 1.2 pad, must bind for a small loss"
    assert (c.net_profit - bottom(c)) / rng(c) * H == pytest.approx(L, rel=1e-9)


@pytest.mark.parametrize("card", [
    Card([0.0], 0.0, 0.0, 0.0),                       # the backend's "no data" placeholder
    Card([0.0], 0.0, 0.0, 0.0, ni=0.0, other=0.0),    # a shell with every line at zero
    Card([0.4], 0.0, 0.0, 0.0, ni=0.3, other=0.1),    # sub-dollar
])
def test_nothing_reaching_a_dollar_gets_the_placeholder_not_a_scale(card):
    assert not card.has_chartable_magnitude


@pytest.mark.parametrize("name", list(ALL))
def test_grid_labels_sit_inside_the_plot_and_never_overlap(name):
    c = ALL[name]
    ys = sorted(y(c, v) for v in grid_values(c))
    assert all(-EPS <= v <= H + EPS for v in ys), (name, ys)
    gaps = [b - a for a, b in zip(ys, ys[1:])]
    assert all(g >= LABEL_GAP - EPS for g in gaps), f"{name}: label gaps {gaps}"
    assert len(percentage_labels(c)) == len(grid_values(c))


@pytest.mark.parametrize("rev", [1.0, 3.0, 7.0, 52.853 * B, 75.06 * B, 391.035 * B, 5.786 * B])
def test_the_profit_ladder_still_reads_exactly_0_to_100_percent(rev):
    c = Card([rev], rev * 0.5, rev * 0.2, rev * 0.05, ni=rev * 0.25, other=0.0)
    assert percentage_labels(c) == ["0%", "25%", "50%", "75%", "100%"]


def test_a_profit_floor_label_reads_its_real_share():
    c = FIXTURES["example_a_credit_rescue"]
    labels = percentage_labels(c)
    assert grid_values(c)[0] == pytest.approx(bottom(c)) and labels[0].startswith("-"), labels
    assert labels[1:] == ["0%", "25%", "50%", "75%", "100%"]


def test_no_revenue_means_dashes_not_percentages():
    assert set(percentage_labels(CONTROLS["biotech_pre_revenue_loss"])) == {"—"}
    assert set(percentage_labels(FIXTURES["spac_zero_revenue_profit"])) == {"—"}


def test_an_off_the_chart_share_is_a_dash_not_a_repeated_clamp():
    labels = percentage_labels(CONTROLS["extreme_gain_1e6x"])
    assert "9999%" not in labels and labels.count("—") >= 3, labels


# ── Part 2: source scans pinning the Swift to the port ──────────────────────────────

_REPO = pathlib.Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend" / "ios" / "ios"
_CHART = _IOS / "Views" / "Molecules" / "RevenueBreakdownChartView.swift"
_MODEL = _IOS / "Models" / "RevenueBreakdownModels.swift"
_LEGEND = _IOS / "Views" / "Molecules" / "RevenueBreakdownLegendView.swift"
_CARD = _IOS / "Views" / "Organisms" / "RevenueBreakdownSectionCard.swift"


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return "\n".join(re.sub(r"//.*$", "", line) for line in src.splitlines())


def _body(src: str, prefix: str) -> str:
    at = src.index(prefix)
    start = src.index("{", at)
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[start: i + 1]
    raise AssertionError(f"unbalanced braces after {prefix!r}")


def _code(path: pathlib.Path) -> str:
    assert path.exists(), f"guard is stale — {path.name} moved"
    return _strip_comments(path.read_text(encoding="utf-8"))


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", s)


def test_the_top_frames_net_profit_and_the_drawn_costs_with_no_one_dollar_scale():
    body = _body(_code(_CHART), "private var chartTopValue: Double")
    # 2026-12-21 (RB-IOS-3): the cost lane hangs DOWN from the revenue top, so its length
    # never sets the top (it left up to half the plot empty above a loss year's bars).
    assert re.search(r"max\(\s*data\.totalRevenue,\s*data\.netProfit,"
                     r"\s*data\.creditStepTop,\s*0\s*\)\s*\*\s*1\.1", body), body
    assert "drawnWaterfallTotal" not in body, "the drawn cost lane is sizing the top again"
    assert not re.search(r"return\s+1(\.0*)?\s*$", body, re.M), "the constant 1-dollar scale is back"
    assert "data.totalCosts" not in body, "credits are netted into totalCosts — it is not what is drawn"
    assert "captionAllowance" in body and "chartBottomValue" in body, "the profit caption reservation is gone"


def test_the_floor_follows_the_waterfall_in_both_branches():
    body = _body(_code(_CHART), "private var chartBottomValue: Double")
    assert re.search(r"min\(data\.netProfit,\s*waterfallBottom,\s*0\)\s*\*\s*1\.2", body), body
    assert not re.search(r"return\s+0(\.0*)?\s*$", body, re.M), "a profit year's floor is pinned at 0 again"
    floor_at = body.index("waterfallBottom, 0)")
    branch_at = body.index("isProfit")
    assert floor_at < branch_at, "the waterfall floor must be computed BEFORE any profit/loss branch"
    assert "captionAllowance" in body and "chartTopValue" in body, "the loss caption reservation is gone"


def test_the_port_constants_and_closed_forms_match_the_swift():
    """Part 1 proves the geometry only if it IS the Swift's geometry."""
    src = _code(_CHART)
    for name, value in (("chartHeight", H), ("captionAllowance", L), ("minimumNetBarHeight", MIN_BAR),
                        ("minimumLabelGap", LABEL_GAP), ("minimumCreditStepHeight", MIN_CREDIT),
                        ("maxBarWidth", MAX_BAR_W), ("barShareOfSlot", BAR_SHARE),
                        ("minimumNetGapHeight", MIN_GAP)):
        m = re.search(rf"private let {name}: CGFloat = ([0-9.]+)", src)
        assert m and float(m.group(1)) == value, (name, m and m.group(1))
    t = _squash(_body(src, "private var chartTopValue: Double"))
    assert "guarddata.isProfitelse{returnceiling}" in t
    assert "letneeded=(data.netProfit*h-l*chartBottomValue)/(h-l)" in t
    assert "max(ceiling,needed)" in t
    b = _squash(_body(src, "private var chartBottomValue: Double"))
    assert "letfloor=min(data.netProfit,waterfallBottom,0)*1.2" in b
    assert "guard!data.isProfitelse{returnfloor}" in b
    assert "letneeded=(data.netProfit*h-l*chartTopValue)/(h-l)" in b
    assert "min(floor,needed)" in b
    assert "+(showsNetLossGap?Double(minimumNetGapHeight-minimumNetBarHeight):0)" in b
    assert "lete=Double(maximumCostStretch)" in b
    assert "ife>0{letfoot=waterfallBottom-longSegmentSlack" in b
    assert "letstretched=(foot*h-e*chartTopValue)/(h-e)" in b
    assert "ifstretched.isFinite{bottom=min(bottom,stretched)}}returnbottom}" in b
    assert ("!data.isProfit&&data.drawnCreditTotal>0&&data.otherExpense!=nil&&data.reportedNetIncome!=nil"
            in _squash(_body(src, "private var showsNetLossGap: Bool")))
    ls = _squash(_body(src, "private var longSegmentSlack: Double"))
    assert "guardshowsNetLossGapelse{return0}" in ls
    assert "letslack=data.creditStepTop-data.netProfit" in ls and "max(slack,0)" in ls
    assert "minimumNetGapHeight+CGFloat(data.creditItems.count)*minimumCreditStepHeight" in _squash(
        _body(src, "private var maximumCostStretch: CGFloat"))
    nb = _squash(_body(src, "private func netBarHeight("))
    assert "guarddata.netProfit!=0else{return0}" in nb
    assert "letraw=CGFloat(abs(data.netProfit))*(height/chartRange)" in nb
    assert "lettrueHeight=raw.isFinite?raw:0" in nb
    assert "max(trueHeight,showsNetLossGap?minimumNetGapHeight:minimumNetBarHeight)" in nb
    cs = _squash(_body(src, "private func costStretch("))
    assert "guardshowsNetLossGapelse{return0}" in cs
    assert "letppu=height/chartRange" in cs
    assert "lettrueCredits=CGFloat(data.drawnCreditTotal)*ppu" in cs
    assert "letlane=data.creditItems.reduce(CGFloat(0)){$0+creditStepHeight($1.value,height:height)}" in cs
    assert "letlaneTopDepth=-CGFloat(data.creditStepTop)*ppu-(lane-trueCredits)" in cs
    assert "letshortSlack=CGFloat(max(data.netProfit-data.creditStepTop,0))*ppu" in cs
    assert "letlongSlack=CGFloat(longSegmentSlack)*ppu" in cs
    assert "letstretch=netBarHeight(height:height)-laneTopDepth" in cs
    assert "returnmin(max(stretch,-shortSlack),maximumCostStretch+longSlack)" in cs
    cost = _squash(_body(src, "private func costWaterfallBar"))
    assert "letdrawnHeight=costSegments.reduce(CGFloat(0)){$0+barHeight($1.value)}" in cost
    assert "letstretch=costStretch(height:height)" in cost
    assert "letstretchScale:CGFloat=drawnHeight>0?max(drawnHeight+stretch,0)/drawnHeight:1" in cost
    assert "height:barHeight(item.value)*stretchScale" in cost
    credit = _squash(_body(src, "private func creditStepBar"))
    assert "letrawFootY=costTopY+CGFloat(data.drawnWaterfallTotal)*pixelsPerUnit+costStretch(height:height)" in credit
    net = _squash(_body(src, "private func netProfitBar"))
    assert "letnetProfitHeight=netBarHeight(height:height)" in net
    assert "alignmentGuide(.top){$0[.bottom]+2}" in net and "alignmentGuide(.bottom){$0[.top]-2}" in net
    content = _squash(_body(src, "private var chartContent: some View"))
    assert "letcolumnCount:CGFloat=hasCreditColumn?4:3" in content
    assert "letslotWidth:CGFloat=max(width,0)/columnCount" in content
    assert "letbarWidth:CGFloat=min(maxBarWidth,slotWidth*barShareOfSlot)" in content
    assert "letnetSlot:CGFloat=hasCreditColumn?3.5:2.5" in content
    credit = _squash(_body(src, "private func creditStepBar"))
    # The foot: the cost column's own top expression plus its drawn height.
    assert "letrawCostTopY=CGFloat(chartTopValue-data.totalRevenue)*pixelsPerUnit" in credit
    assert "letcostTopY=rawCostTopY.isFinite?max(rawCostTopY,0):0" in credit
    assert "letrawFootY=costTopY+CGFloat(data.drawnWaterfallTotal)*pixelsPerUnit" in credit
    assert "returnh.isFinite?max(h,minimumCreditStepHeight):minimumCreditStepHeight" in _squash(
        _body(src, "private func creditStepHeight("))
    assert ".offset(y:footY-laneHeight)" in credit
    cost = _squash(_body(src, "private func costWaterfallBar"))
    assert "letrawRevenueTopY=CGFloat(chartTopValue-data.totalRevenue)*pixelsPerUnit" in cost
    assert "letrevenueTopY=rawRevenueTopY.isFinite?max(rawRevenueTopY,0):0" in cost


def test_the_drawn_total_is_one_expression_in_the_model_and_the_floor():
    """`drawnWaterfallTotal` (model, feeds the empty check; since 2026-12-21 never the top)
    and the floor's local `drawnCosts` (pinned by test_ios_revenue_reconciliation) must not
    drift apart."""
    model = _body(_code(_MODEL), "var drawnWaterfallTotal: Double")
    floor_ = _body(_code(_CHART), "private var chartBottomValue: Double")
    expr = "waterfallItems.filter{!$0.isCredit}.reduce(0){$0+$1.value}"
    assert expr in _squash(model), model
    assert ("data." + expr) in _squash(floor_), floor_


def test_the_zero_line_derives_from_the_floor_not_the_sign_of_net_income():
    src = _code(_CHART)
    zero = _body(src, "private var zeroLinePosition: CGFloat")
    assert "data.isProfit" not in zero and "chartBottomValue" in zero
    neg = _body(src, "private var hasNegativeRegion: Bool")
    assert "chartBottomValue < 0" in neg
    content = _body(src, "private var chartContent: some View")
    assert "if hasNegativeRegion" in content and "!data.isProfit" not in content


def test_the_plot_is_clipped_as_a_backstop():
    content = _body(_code(_CHART), "private var chartContent: some View")
    assert ".clipped()" in content, "nothing stops a bar painting over the header and legend"
    # On the GeometryReader itself (after its closing brace), not on one child inside it.
    reader = _body(content, "GeometryReader")
    assert ".clipped()" not in reader and content.index(".clipped()") > content.index(reader)


@pytest.mark.parametrize("func", ["private func revenueStackedBar", "private func costWaterfallBar",
                                  "private func creditStepBar", "private func netProfitBar"])
def test_columns_are_placed_by_offset_in_a_top_aligned_frame_never_by_spacers(func):
    body = _body(_code(_CHART), func)
    assert "Spacer(" not in body, f"{func}: an over-full spacer stack is CENTRED by its frame"
    assert ".offset(y:" in body
    assert re.search(r"\.frame\(width:\s*barWidth,\s*height:\s*height,\s*alignment:\s*\.top\)", body), body
    assert "if !data.isProfit" not in body


def test_both_net_bars_stand_on_the_zero_line_with_overlaid_captions():
    body = _body(_code(_CHART), "private func netProfitBar")
    assert re.search(r"let zeroY = height \* \(1 - zeroLinePosition\)", body)
    assert ".offset(y: zeroY - netProfitHeight)" in body, "the profit bar must stand on zero"
    assert ".offset(y: zeroY)" in body, "the loss bar must hang from zero"
    assert body.count(".overlay(alignment:") == 2, "captions must be overlays, not stack members"
    assert "netBarHeight(height: height)" in body
    # The stack-top revenue bar shares the same zero: its offset is the stack top.
    stack = _body(_code(_CHART), "private func revenueStackedBar")
    assert "yPosition(for: data.totalRevenue" in stack


def test_the_empty_state_replaces_the_chart_and_the_legend():
    src = _code(_CHART)
    body = _body(src, "var body: some View")
    assert "if data.hasChartableMagnitude" in body and "noRevenuePlaceholder" in body
    assert '"No revenue reported"' in _body(src, "private var noRevenuePlaceholder: some View")
    card = _body(_code(_CARD), "var body: some View")
    gate = card.index("if data.hasChartableMagnitude")
    assert gate < card.index("RevenueBreakdownLegendView(data: data)"), "the legend lists zeros again"
    model = _body(_code(_MODEL), "var hasChartableMagnitude: Bool")
    assert re.search(r"max\(totalRevenue,\s*drawnWaterfallTotal,\s*abs\(netProfit\)\)", model), model
    assert ">= 1" in model


def test_the_ladder_keeps_its_labels_apart():
    body = _body(_code(_CHART), "private var gridValues: [Double]")
    assert "quarterStep >= minimumLabelGap" in body, "a gain far above revenue squeezes the ladder"
    assert "floorGap >= minimumLabelGap" in body


def test_percentages_are_nan_not_zero_without_positive_revenue():
    model = _code(_MODEL)
    # Scope CostItem FIRST: RevenueSource declares an identically-signed function earlier.
    cost = _body(_body(model, "struct CostItem: Identifiable"), "func percentage(of total: Double) -> Double")
    src_ = _body(_body(model, "struct RevenueSource: Identifiable"), "func percentage(of total: Double) -> Double")
    net = _body(model, "func netProfitPercentage() -> Double")
    for name, body in (("CostItem", cost), ("RevenueSource", src_), ("netProfitPercentage", net)):
        guard = re.search(r"guard [^\n]*> 0 else \{ return ([^}]*)\}", body)
        assert guard, (name, body)
        assert guard.group(1).strip() == ".nan", f"{name}: '0%' beside a non-zero amount is back"


def test_the_legend_prints_a_negative_reported_revenue_signed():
    model = _body(_code(_MODEL), "func legendValue(for source: RevenueSource) -> String")
    assert "reportedRevenue < 0" in model and "CompactNumberFormat.string(reportedRevenue)" in model
    assert 'source.name == "Total Revenue"' in model and "revenueSources.count == 1" in model
    legend = _body(_code(_LEGEND), "var body: some View")
    rev_col = legend[legend.index("ForEach(data.revenueSources)"): legend.index("ForEach(data.costItems)")]
    assert "data.legendValue(for: source)" in rev_col
    assert "source.formattedValue" not in rev_col


def test_previews_carry_the_outlier_shapes():
    raw = _CHART.read_text(encoding="utf-8")
    preview = raw[raw.index("#Preview"):]
    for sample in ("sampleOperatingLossTurnedProfit", "sampleGainAboveRevenue", "sampleSmallLoss",
                   "sampleGrossLossWithCredit", "sampleMultipleCredits", "sampleNoRevenue"):
        assert sample in preview, f"#Preview lost the {sample} case"
        assert f"static let {sample}" in _code(_MODEL)


# ── The credit lane (2026-10-22) ──

def test_the_model_exposes_the_credit_lane_and_drops_the_dead_waterfall_position():
    model = _code(_MODEL)
    assert "waterfallItems.filter{$0.isCredit}" in _squash(_body(model, "var creditItems: [CostItem]"))
    assert "creditItems.reduce(0){$0+$1.value}" in _squash(_body(model, "var drawnCreditTotal: Double"))
    assert "totalRevenue-drawnWaterfallTotal+drawnCreditTotal" in _squash(_body(model, "var creditStepTop: Double"))
    # A credit's bar colour is the GRAPHIC token (the legend dot keeps the text token).
    assert "chartColor:AppColors.gainGraphic,isCredit:true" in _squash(_body(model, "private func costLine("))
    assert "waterfallPosition" not in model, "the dead helper that subtracted a credit as a cost is back"


def test_the_credit_lane_draws_the_credits_in_their_graphic_colour():
    body = _body(_code(_CHART), "private func creditStepBar")
    assert "data.creditItems" in body
    assert "data.creditItems.reversed()" in body, "credits must stack bottom-up in waterfall order"
    assert ".fill(item.chartColor)" in body
    assert "item.color" not in body, "the legend's TEXT token must not fill a chart bar"
    assert "AppColors.gain)" not in body and "AppColors.bullish" not in body
    assert "creditStepHeight(value, height: height)" in body
    assert re.search(r"\.frame\(width:\s*barWidth,\s*height:\s*stepHeight", body), "the credit column is not full width"
    assert "creditLaneWidth" not in body and "alignment: .trailing" not in body, "the squeezed lane is back"
    # The hairline between stacked credits: an overlay in the card colour, never on the top step.
    assert ".overlay(alignment: .top)" in body and "AppColors.cardBackground" in body and "if index > 0" in body
    # Rounded at the FREE end only (owner 2026-12-07): a profit-year lane meets the Net
    # Profit bar's rounded top; a loss-year lane's top sits square on the net line and its
    # foot is rounded, beside the cost lane's rounded foot.
    shape = _squash(body)
    for corner in ("topLeadingRadius", "topTrailingRadius"):
        assert f"{corner}:data.isProfit?4:0" in shape, corner
    for corner in ("bottomLeadingRadius", "bottomTrailingRadius"):
        assert f"{corner}:data.isProfit?0:4" in shape, corner


def test_the_cost_column_keeps_its_full_width_beside_credits():
    body = _body(_code(_CHART), "private func costWaterfallBar")
    assert re.search(r"\.frame\(width:\s*barWidth,\s*height:\s*barHeight", body), body
    assert "costLaneWidth" not in body and "alignment: .leading" not in body, "the cost lane is squeezed again"
    assert "data.waterfallItems.filter { !$0.isCredit }" in body, "a credit is being stacked as a cost"


def test_chart_content_puts_each_column_in_its_own_slot():
    sq = _squash(_body(_code(_CHART), "private var chartContent: some View"))
    assert "lethasCreditColumn=data.drawnCreditTotal>0" in sq
    assert "revenueStackedBar(height:height,barWidth:barWidth).position(x:slotWidth*0.5,y:height/2)" in sq
    assert "costWaterfallBar(height:height,barWidth:barWidth).position(x:slotWidth*1.5,y:height/2)" in sq
    assert ("ifhasCreditColumn{creditStepBar(height:height,barWidth:barWidth,captionMaxWidth:slotWidth)"
            ".position(x:slotWidth*2.5,y:height/2)}") in sq, "the credit column is not drawn in its own slot"
    assert ("netProfitBar(height:height,barWidth:barWidth,captionMaxWidth:slotWidth)"
            ".position(x:slotWidth*netSlot,y:height/2)") in sq
    assert "width*0." not in sq, "a hard-coded fractional position is back"


def test_both_net_captions_are_capped_at_the_slot():
    body = _squash(_body(_code(_CHART), "private func netProfitBar"))
    cap = (".lineLimit(1).minimumScaleFactor(0.7).frame(width:max(captionMaxWidth,0))"
           ".fixedSize(horizontal:false,vertical:true)")
    assert body.count(cap) == 2, "the Net Profit and -Net Loss captions must both stay in the net slot"
    assert ".fixedSize()" not in body, "an unbounded caption can run past the plot edge"


def test_the_net_bar_fills_with_graphic_tokens_not_text_tokens():
    body = _body(_code(_CHART), "private func netProfitBar")
    assert ".fill(AppColors.gainGraphic)" in body and ".fill(AppColors.lossGraphic)" in body
    for text_token in ("AppColors.bullish", ".fill(AppColors.loss)", ".fill(AppColors.gain)"):
        assert text_token not in body, f"{text_token}: a text token fills a chart bar"


def test_the_chart_reads_as_one_accessibility_sentence_naming_the_credits():
    sq = _squash(_body(_code(_CHART), "var body: some View"))
    assert ".accessibilityElement(children:.ignore).accessibilityLabel(data.chartAccessibilityLabel)" in sq
    # On the chart row, i.e. inside the `hasChartableMagnitude` branch, before the placeholder.
    assert sq.index("accessibilityLabel(data.chartAccessibilityLabel)") < sq.index("noRevenuePlaceholder")
    label = _body(_code(_MODEL), "var chartAccessibilityLabel: String")
    assert "for credit in creditItems" in label and "adds back" in label
    assert "netProfitLabel" in label and "formattedNetProfit" in label


def test_the_scan_bounds_really_bound():
    """Brace-bounding control: each scanned body is a small part of its file."""
    chart = _code(_CHART)
    for prefix in ("private var chartTopValue: Double", "private var chartBottomValue: Double",
                   "private func netProfitBar", "private var chartContent: some View",
                   "private func creditStepBar", "private func costWaterfallBar"):
        assert len(_body(chart, prefix)) < len(chart) / 4, prefix
    model = _code(_MODEL)
    for prefix in ("var creditItems: [CostItem]", "var drawnCreditTotal: Double", "var creditStepTop: Double",
                   "var chartAccessibilityLabel: String"):
        assert len(_body(model, prefix)) < len(model) / 10, prefix
    # The stripping really strips: the file's comments narrate the removed spacer layout,
    # and none of that prose may survive into the code the scans read.
    raw = _CHART.read_text(encoding="utf-8")
    assert "spacer" in raw.lower() and "spacer" not in chart.lower()


# ── Amount captions beside the visible gap (owner 2026-12-07, "Yes, build option 1") ──

@pytest.mark.parametrize("name", GAP_SHAPES)
def test_the_credit_amount_caption_hangs_inside_the_plot(name):
    e = extents(ALL[name])
    lo, hi = e["credit_caption"]
    assert lo == pytest.approx(e["credit"][1] + GAP) and hi <= H + EPS, (name, lo, hi)


def test_the_caption_reservation_really_binds_somewhere():
    """Non-vacuity: without the caption term some gap shape's credit caption leaves the plot."""
    global L
    hits = []
    for name in GAP_SHAPES:
        c = ALL[name]
        b_with = bottom(c)
        e0 = max_stretch(c)
        foot_v = c.total_revenue - c.drawn - long_slack(c)
        b_without = min(floor_(c), (c.net_profit * H - (L + MIN_GAP - MIN_BAR) * top(c)) / (H - (L + MIN_GAP - MIN_BAR)),
                        (foot_v * H - e0 * top(c)) / (H - e0))
        if b_with < b_without - 1e-9:
            hits.append(name)
    assert hits, "the caption reservation never moves the floor — it proves nothing"


def test_the_amount_captions_print_in_gap_mode_only():
    src = _code(_CHART)
    credit = _squash(_body(src, "private func creditStepBar"))
    assert "ifshowsNetLossGap{Text(data.formattedCreditTotal)" in credit
    # A sibling of the column in the top-aligned ZStack, placed by offset 2pt under the foot
    # — an alignment-guide overlay on the clipped stack drew it ON the column (simulator).
    cap = credit.index("ifshowsNetLossGap{Text(data.formattedCreditTotal)")
    assert credit.index(".offset(y:footY-laneHeight)") < cap
    assert ".frame(width:max(captionMaxWidth,0))" in credit[cap:]
    assert ".offset(y:footY+2)" in credit[cap:]
    assert ".overlay(alignment:.bottom)" not in credit
    net = _squash(_body(src, "private func netProfitBar"))
    assert 'Text(showsNetLossGap?data.formattedNetProfit:"-NetLoss")' in net
    content = _squash(_body(src, "private var chartContent: some View"))
    assert "creditStepBar(height:height,barWidth:barWidth,captionMaxWidth:slotWidth)" in content
    b = _squash(_body(src, "private var chartBottomValue: Double"))
    assert "lete=Double(maximumCostStretch)+(showsNetLossGap?Double(captionAllowance):0)" in b
    model = _squash(_body(_code(_MODEL), "var formattedCreditTotal: String"))
    assert '"+"+CompactNumberFormat.string(drawnCreditTotal)' in model


def test_intc_reads_as_a_rough_ratio_not_one_to_one():
    """Owner 2026-12-07: at 8pt the 267M loss looked as big as the 3.5B credit; "i want to
    feel a bit ratio here (but not exactly)". The green column stays at least ~2.5x the red
    bar, while the red bar is still clearly taller than its true sub-point height."""
    c = CONTROLS["intc25_live"]
    e = extents(c)
    green = e["credit"][1] - e["credit"][0]
    red = e["net"][1] - e["net"][0]
    assert green / red >= 2.5, (green, red)
    assert red >= 3 * abs(c.net_profit) * H / rng(c), "the band must still be visibly there"


# ── The "i" sheet states the equation the four columns draw (owner 2026-12-07) ──────

_INFO_SHEET = _IOS / "Views" / "Molecules" / "RevenueBreakdownInfoSheet.swift"


def test_the_info_sheet_opens_on_the_formula_with_a_plus_minus_other():
    src = _code(_INFO_SHEET)
    body = _body(src, "var body: some View")
    # The formula card comes right after the header, before "Reading the Chart".
    assert body.index("formulaCard") < body.index("chartExplanation")
    card = _body(src, "private var formulaCard")
    # "±", not "+": the plug is a grey cost when positive, a green credit when negative.
    assert "Revenue − Cost of Sales − Op. Expense − Tax ± Other = Net Profit (or Loss)" in card
    assert "Other Income" in card and "Interest & Other" in card
    # The worked example must add up.
    assert "$100 − $40 − $30 − $5 + $10 = $35" in card and 100 - 40 - 30 - 5 + 10 == 35


def test_the_info_sheet_explains_the_loss_gap_and_the_real_amounts():
    rows = _body(_code(_INFO_SHEET), "private var chartExplanation")
    assert "Other Income (green column)" in rows
    assert "the gap between the green column and the zero line is the loss" in rows
    assert "the amounts under the bars show the real sizes" in rows


def test_the_info_sheet_uses_the_growth_sheets_text_sizes():
    """Owner 2026-12-07: "i want to have the same size as here" (the Growth "i" sheet):
    card titles bodyEmphasis, card text bodySmall — never the old 12pt labelSmall."""
    growth = _code(_IOS / "Views" / "Molecules" / "GrowthInfoSheet.swift")
    g_row = _body(growth, "private func metricExplanationRow")
    assert "AppTypography.bodyEmphasis" in g_row and "AppTypography.bodySmall)" in g_row

    src = _code(_INFO_SHEET)
    for decl in ("private func explanationRow", "private func infoCard", "private func ratioRow"):
        body = _body(src, decl)
        assert "AppTypography.bodyEmphasis" in body, decl
        assert "AppTypography.bodySmall)" in body, decl
    card = _body(src, "private var formulaCard")
    assert "AppTypography.bodyEmphasis" in card and "AppTypography.bodySmall)" in card
    assert "labelSmall" not in src and "bodySmallEmphasis" not in src
