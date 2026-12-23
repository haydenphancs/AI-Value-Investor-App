"""Financials tab — Revenue Breakdown views and the report's Revenue Engine: iOS fixes of the
2026-12-21 review (group "revenue").

  RB-IOS-2  The loss / fallback y-axis labels its break-even line (`gridValues`). Quarters of the
            range never land on 0, so a tick a few points off it read as break-even's value —
            JOBY's card printed "-17M" / "-32%" 2.5pt under its unlabelled zero line.
  RB-IOS-3  The plot top is sized from what is drawn ABOVE zero (`chartTopValue`).
            `drawnWaterfallTotal` is the cost lane's LENGTH, hung down from the revenue top;
            as a level it left 47% of JOBY's plot empty under ticks reading "1.1B / 2025%".
  RB-IOS-5  A card-colour hairline between adjacent revenue slices (`revenueStackedBar`), as the
            credit column already has: "Other" and "Unallocated" are two greys ~1.3:1 apart in
            dark, and two legend rows drew one block.
  RPTFIN-1  The paid report's Revenue Engine draws no role badge on a catch-all row
            (`segmentCard` gates it on `RevenueSegmentRole.showsBadge`; the role rule itself is
            pinned by test_ios_financials_data_2026_12_21.py).

Part 1 runs the chart's geometry through the Python port in
test_revenue_breakdown_deepcheck_ios.py — imported, never copied — with its `ceiling` swapped,
per test, for the ceiling READ FROM THE SWIFT (`_ceiling_from_swift`), so a Swift revert fails
these tests too. Part 2 pins the Swift: comment-stripped (string-aware) and brace-bound
(.claude/rules/testing.md §3). Mutation-checked 2026-12-21: each fix reverted or broken in
memory (10 mutants, every one caught; an unchanged control survived).
"""
from __future__ import annotations

import math
import pathlib
import re
from typing import Callable, Dict, List

import pytest

import test_revenue_breakdown_deepcheck_ios as geo

_REPO = pathlib.Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend" / "ios" / "ios"
_CHART = _IOS / "Views" / "Molecules" / "RevenueBreakdownChartView.swift"
_ENGINE_SECTION = _IOS / "Views" / "Organisms" / "ReportRevenueEngineSection.swift"
_ENGINE_MODELS = _IOS / "Models" / "RevenueEngineModels.swift"

H, LABEL_GAP = geo.H, geo.LABEL_GAP
EPS = 1e-6
M = 1e6

# ── Swift scanning helpers ──────────────────────────────────────────────────────────────


def _strip_comments(src: str) -> str:
    """Drop `//` line comments and `/* */` blocks, leaving string literals intact (a `//`
    inside a string is not a comment)."""
    out: List[str] = []
    i, n = 0, len(src)
    in_str = False
    while i < n:
        c = src[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j == -1 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _code(path: pathlib.Path) -> str:
    assert path.exists(), f"guard is stale — {path.name} moved"
    return _strip_comments(path.read_text(encoding="utf-8"))


def _block(src: str, decl_regex: str) -> str:
    """The brace-balanced block opened by the first `{` at or after the first match of
    `decl_regex` (braces inside string literals are skipped)."""
    m = re.search(decl_regex, src)
    assert m, f"declaration not found: {decl_regex}"
    start = src.index("{", m.start())
    depth, i, n = 0, start, len(src)
    in_str = False
    while i < n:
        ch = src[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src[start:i + 1]
        i += 1
    raise AssertionError(f"unbalanced braces after {decl_regex!r}")


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", s)


_TOP_DECL = r"private var chartTopValue:\s*Double\s*\{"
_FLOOR_DECL = r"private var chartBottomValue:\s*Double\s*\{"
_GRID_DECL = r"private var gridValues:\s*\[Double\]\s*\{"
_STACK_DECL = r"private func revenueStackedBar\("
_SEGMENT_CARD_DECL = r"private func segmentCard\("


# ── Part 1: the geometry, through the port, with the Swift's own ceiling ────────────────

# Each Swift term of the ceiling's `max(...)`, as the port's Card reads it. A term the port
# cannot map fails loudly rather than being guessed.
_CEILING_TERMS: Dict[str, Callable[[geo.Card], float]] = {
    "data.totalRevenue": lambda c: c.total_revenue,
    "data.netProfit": lambda c: c.net_profit,
    "data.creditStepTop": lambda c: c.credit_top,
    "data.drawnWaterfallTotal": lambda c: c.drawn,
    "0": lambda c: 0.0,
}


def _ceiling_from_swift() -> Callable[[geo.Card], float]:
    """`chartTopValue`'s `ceiling`, built from the terms the Swift actually lists."""
    body = _block(_code(_CHART), _TOP_DECL)
    m = re.search(r"let ceiling = max\(([^()]*)\) \* 1\.1\b", body)
    assert m, f"the ceiling expression moved — re-derive the port:\n{body}"
    terms = [t.strip() for t in m.group(1).split(",")]
    unknown = [t for t in terms if t not in _CEILING_TERMS]
    assert not unknown, f"a ceiling term the port cannot map: {unknown}"
    fns = [_CEILING_TERMS[t] for t in terms]
    return lambda c: max(f(c) for f in fns) * 1.1


def _old_ceiling(c: geo.Card) -> float:
    """Before RB-IOS-3: the cost lane's length counted as a level."""
    return max(c.total_revenue, c.net_profit, c.drawn, c.credit_top, 0.0) * 1.1


@pytest.fixture
def swift_top(monkeypatch):
    """The port's plot top, for this test only, with the ceiling the Swift draws today."""
    monkeypatch.setattr(geo, "ceiling", _ceiling_from_swift())


# JOBY FY2025, rebuilt from the card's own axes (the review's fixture): revenue 53.38M, CoS
# 69.4M, OpEx 704M, no tax, net loss 929.3M; "Interest & Other" is the backend's plug.
JOBY = geo.Card([53.38 * M], 69.4 * M, 704 * M, 0.0, ni=-929.3 * M,
                other=(53.38 - 69.4 - 704 - 0 + 929.3) * M)
CARDS = {**geo.ALL, "joby25": JOBY}

_DRAWN_PARTS = ("revenue", "cost", "net", "caption", "credit", "credit_caption")


def _empty_band(c: geo.Card) -> float:
    """Points between the plot top and the highest thing drawn (column, bar or caption)."""
    e = geo.extents(c)
    return min(e[p][0] for p in _DRAWN_PARTS if p in e)


def _revenue_stack(c: geo.Card) -> float:
    return c.total_revenue / geo.rng(c) * H


@pytest.mark.parametrize("name", list(CARDS))
def test_rb_ios_3_the_top_leaves_only_its_ten_percent_headroom_empty(name, swift_top):
    """Above the highest drawn element sits at most the ceiling's 10% (1/11 of a plot whose
    floor is at or below zero) — never a band sized from a level nothing is drawn at."""
    band = _empty_band(CARDS[name])
    assert band <= H / 11 + EPS, f"{name}: {band:.1f}pt of empty plot above the drawing"


@pytest.mark.parametrize("name", list(CARDS))
def test_rb_ios_3_every_card_still_fits_its_plot(name, swift_top):
    c = CARDS[name]
    assert c.has_chartable_magnitude
    e = geo.extents(c)
    for part in _DRAWN_PARTS:
        if part not in e:
            continue
        lo, hi = e[part]
        assert math.isfinite(lo) and math.isfinite(hi), (name, part, e[part])
        assert lo >= -EPS and hi <= H + EPS, f"{name}: {part} spans {lo:.1f}..{hi:.1f} in a {H:.0f}pt plot"
    t, b = geo.top(c), geo.bottom(c)
    assert b <= 0 <= t and t > b
    assert t >= c.total_revenue - EPS and t >= c.net_profit - EPS
    assert b <= c.total_revenue - c.drawn + EPS and b <= c.net_profit + EPS, "the floor lost the cost lane"
    if c.credit_total > 0:
        assert t >= c.credit_top - EPS, "the credit lane's top is above the plot"


def test_rb_ios_3_joby_gets_back_the_half_plot_the_old_top_left_empty(monkeypatch):
    """Non-vacuity: the old ceiling reproduces the review's numbers on JOBY."""
    monkeypatch.setattr(geo, "ceiling", _old_ceiling)
    assert geo.top(JOBY) == pytest.approx(1080.9 * M, abs=0.1 * M), "the old top was 1.1B"
    old_band, old_stack = _empty_band(JOBY), _revenue_stack(JOBY)
    assert old_band == pytest.approx(149.7, abs=0.5), "the reported 47% of the plot"
    assert old_stack < 8.0

    monkeypatch.setattr(geo, "ceiling", _ceiling_from_swift())
    new_band, new_stack = _empty_band(JOBY), _revenue_stack(JOBY)
    assert new_band < 2.0, new_band
    assert new_stack > 14.0 and new_stack > 1.8 * old_stack, (old_stack, new_stack)


def test_rb_ios_3_intc_lane_is_the_12_5pt_its_new_scale_gives(swift_top):
    """INTC FY2025's green column fills the gap between its cost foot and its net loss: 12.6pt
    as reported, 11.7pt after the credit caption's reservation, ~12.5pt now the top no longer
    counts the cost lane's length (test_revenue_breakdown_deepcheck_ios pins it there)."""
    c = geo.CONTROLS["intc25_live"]
    gap = (c.total_revenue - c.drawn - c.net_profit) * -H / geo.rng(c)
    assert gap == pytest.approx(12.5, abs=0.3), gap
    e = geo.extents(c)
    assert e["credit"][1] - e["credit"][0] == pytest.approx(gap, abs=1e-6)


# ── RB-IOS-2: the break-even line is labelled, and nothing else prints on it ──

_PORT_GRID = geo.grid_values   # the profit branch, which this change does not touch


def _quarters(c: geo.Card) -> List[float]:
    """The loss / fallback branch before RB-IOS-2, whole: five lines a quarter apart."""
    b, t = geo.bottom(c), geo.top(c)
    step = geo.rng(c) / 4
    return [b, b + step, b + 2 * step, b + 3 * step, t]


def _takes_the_quarter_ladder(c: geo.Card) -> bool:
    quarter_step = c.net_revenue * 0.25 / geo.rng(c) * H
    return not (c.is_profit and c.net_revenue > 0 and quarter_step >= LABEL_GAP)


def _grid_values(c: geo.Card) -> List[float]:
    """`gridValues` after RB-IOS-2 (pinned to the Swift by the Part 2 scan)."""
    if not _takes_the_quarter_ladder(c):
        return _PORT_GRID(c)
    quarters = _quarters(c)
    if not (quarters[0] < 0 < quarters[-1]):
        return quarters
    points_per_unit = H / geo.rng(c)
    kept = [0.0]
    for value in quarters:
        if all(abs(k - value) * points_per_unit >= LABEL_GAP for k in kept):
            kept.append(value)
    return sorted(kept)


def _right_label(c: geo.Card, value: float) -> str:
    """`percentageLabels` for one line."""
    if not c.net_revenue > 0:
        return "—"
    pct = value / c.net_revenue * 100
    return "—" if not math.isfinite(pct) or abs(pct) > 9_999 else f"{geo._swift_round(pct)}%"


def _assert_axis_reads(c: geo.Card, name: str) -> None:
    grid = _grid_values(c)
    ys = sorted(geo.y(c, v) for v in grid)
    assert all(-EPS <= v <= H + EPS for v in ys), (name, ys)
    gaps = [b - a for a, b in zip(ys, ys[1:])]
    assert all(g >= LABEL_GAP - EPS for g in gaps), f"{name}: label gaps {gaps}"
    b, t = geo.bottom(c), geo.top(c)
    if b < 0 < t:
        assert 0.0 in grid, f"{name}: the break-even line carries no label: {grid}"
        z = geo.zero_y(c)
        assert geo.y(c, 0.0) == pytest.approx(z, abs=1e-6)
        near = [v for v in grid if v != 0.0 and abs(geo.y(c, v) - z) < LABEL_GAP - EPS]
        assert not near, f"{name}: {near} print level with the zero line"


@pytest.mark.parametrize("name", list(CARDS))
def test_rb_ios_2_a_plot_spanning_zero_labels_it_and_no_other_tick_sits_on_it(name, swift_top):
    _assert_axis_reads(CARDS[name], name)


def test_rb_ios_2_the_loss_ratio_sweep_never_prints_a_tick_on_break_even(swift_top):
    """The review's sweep — a net loss from 0.05x to 60x revenue — plus a pre-revenue biotech
    with a sliver of collaboration revenue."""
    rev = 100 * M
    for k in range(1, 1201):
        x = 0.05 * k
        _assert_axis_reads(geo.Card([rev], 0.3 * rev, (0.7 + x) * rev, 0.0, ni=-x * rev, other=0.0),
                           f"loss {x:.2f}x revenue")
    _assert_axis_reads(geo.Card([5 * M], 1 * M, 500 * M, 0.0, ni=-480 * M, other=-16 * M),
                       "5M-revenue biotech")


def test_rb_ios_2_the_plain_quarter_ladder_did_print_a_tick_on_break_even(monkeypatch):
    """Non-vacuity, on the review's own JOBY numbers (the old top) and on today's top."""
    monkeypatch.setattr(geo, "ceiling", _old_ceiling)
    z = geo.zero_y(JOBY)
    near = [v for v in _quarters(JOBY) if abs(geo.y(JOBY, v) - z) < LABEL_GAP]
    assert len(near) == 1 and near[0] == pytest.approx(-17.1 * M, abs=0.1 * M), near
    assert abs(geo.y(JOBY, near[0]) - z) == pytest.approx(2.5, abs=0.1)
    assert _right_label(JOBY, near[0]) == "-32%"
    assert 0.0 in _grid_values(JOBY) and near[0] not in _grid_values(JOBY)

    monkeypatch.setattr(geo, "ceiling", _ceiling_from_swift())
    hits = []
    for name, c in CARDS.items():
        if not _takes_the_quarter_ladder(c) or not geo.bottom(c) < 0 < geo.top(c):
            continue
        z = geo.zero_y(c)
        if any(abs(geo.y(c, v) - z) < LABEL_GAP for v in _quarters(c)):
            hits.append(name)
    assert "rivian_sample" in hits, hits


def test_rb_ios_2_the_zero_tick_reads_0_percent_with_revenue_and_a_dash_without(swift_top):
    assert 0.0 in _grid_values(JOBY) and _right_label(JOBY, 0.0) == "0%"
    for name in ("biotech_pre_revenue_loss", "negative_revenue_filer"):
        c = CARDS[name]
        assert geo.top(c) == 0.0, f"{name}: no revenue — the plot top IS the zero line"
        grid = _grid_values(c)
        assert max(grid) == 0.0 and grid.count(0.0) == 1, grid
        assert _right_label(c, 0.0) == "—"


def test_rb_ios_2_the_profit_ladder_is_untouched(swift_top):
    for rev in (1.0, 7.0, 52.853e9, 391.035e9):
        c = geo.Card([rev], rev * 0.5, rev * 0.2, rev * 0.05, ni=rev * 0.25, other=0.0)
        assert [_right_label(c, v) for v in _grid_values(c)] == ["0%", "25%", "50%", "75%", "100%"]


# ── Part 2: the Swift ───────────────────────────────────────────────────────────────────


def test_rb_ios_3_the_swift_top_counts_no_drawn_cost_level():
    code = _code(_CHART)
    top = _block(code, _TOP_DECL)
    assert "letceiling=max(data.totalRevenue,data.netProfit,data.creditStepTop,0)*1.1" in _squash(top), top
    assert "drawnWaterfallTotal" not in top, "the cost lane's LENGTH is a level in the top again"
    assert "guarddata.isProfitelse{returnceiling}" in _squash(top), "the profit caption reservation moved"
    # The floor still holds the whole cost lane (its own `drawnCosts`).
    floor = _squash(_block(code, _FLOOR_DECL))
    assert "letdrawnCosts=data.waterfallItems.filter{!$0.isCredit}.reduce(0){$0+$1.value}" in floor
    assert "letwaterfallBottom=data.totalRevenue-drawnCosts" in floor


def test_rb_ios_2_the_swift_grid_labels_zero_and_keeps_every_other_line_a_label_away():
    grid = _squash(_block(_code(_CHART), _GRID_DECL))
    # The profit branch is not this change's.
    assert "ifdata.isProfit&&data.netRevenue>0&&quarterStep>=minimumLabelGap{" in grid
    assert "returnhasNegativeRegion&&floorGap>=minimumLabelGap?[chartBottomValue]+ladder:ladder}" in grid
    tail = grid[grid.index("letstep=chartRange/4"):]
    steps = (
        "letquarters:[Double]=[chartBottomValue,chartBottomValue+step,chartBottomValue+step*2,"
        "chartBottomValue+step*3,chartTopValue]",
        "guardchartBottomValue<0&&chartTopValue>0else{returnquarters}",
        "letpointsPerUnit:Double=Double(chartHeight)/chartRange",
        "letlabelGap:Double=Double(minimumLabelGap)",
        "varkept:[Double]=[0]",
        "forvalueinquarters{ifkept.allSatisfy({abs($0-value)*pointsPerUnit>=labelGap}){kept.append(value)}}",
        "returnkept.sorted()}",
    )
    at = 0
    for step in steps:
        found = tail.find(step, at)
        assert found >= 0, f"missing or out of order: {step}\n{tail}"
        at = found + len(step)
    assert tail.endswith("returnkept.sorted()}"), tail


def test_rb_ios_5_the_swift_splits_revenue_slices_with_a_card_colour_hairline():
    stack = _block(_code(_CHART), _STACK_DECL)
    slice_ = _squash(_block(stack, r"ForEach\(0\.\.<segments\.count,\s*id:\s*\\\.self\)\s*\{"))
    assert (
        ".fill(segments[index].color).frame(width:barWidth,height:segments[index].height)"
        ".overlay(alignment:.top){ifindex>0{Rectangle().fill(AppColors.cardBackground)"
        ".frame(height:min(CGFloat(1),segments[index].height/2))}}"
    ) in slice_, slice_
    # The stack is still placed by offset at the revenue top, rounded at the top only.
    assert ".offset(y:topY)" in _squash(stack)


def test_rptfin_1_the_swift_badge_is_drawn_only_for_a_role_that_shows_one():
    card = _block(_code(_ENGINE_SECTION), _SEGMENT_CARD_DECL)
    badge = _block(card, r"if role\.showsBadge\s*\{")
    assert "Text(role.rawValue.uppercased())" in badge
    assert "Capsule()" in badge and ".fill(AppColors.cardBackgroundLight)" in badge
    assert ".padding(.horizontal, AppSpacing.sm)" in badge and ".padding(.vertical, AppSpacing.xs)" in badge
    rest = card.replace(badge, "", 1)
    assert "role.rawValue" not in rest and "Capsule()" not in rest, "a badge part is drawn outside the gate"
    # Only the badge hides: the row keeps its spacer and the segment's amount.
    row = _block(card, r"HStack\(alignment:\s*\.center\)\s*\{")
    assert _squash(row).startswith("{ifrole.showsBadge{"), row
    assert "Spacer()" in row.replace(badge, "", 1)
    assert "Text(data.formattedRevenue(for: segment))" in row.replace(badge, "", 1)
    # The gate's API: false only for the catch-all role.
    role = _block(_code(_ENGINE_MODELS), r"enum RevenueSegmentRole: String\s*\{")
    assert "var showsBadge: Bool { self != .unassigned }" in role


def test_the_scans_really_bound_and_really_strip():
    chart, section = _code(_CHART), _code(_ENGINE_SECTION)
    for decl in (_TOP_DECL, _FLOOR_DECL, _GRID_DECL, _STACK_DECL):
        assert len(_block(chart, decl)) < len(chart) / 8, decl
    assert len(_block(section, _SEGMENT_CARD_DECL)) < len(section) / 2
    # Every fix's WHY comment names its finding; none of that prose reaches the scans.
    raw_chart = _CHART.read_text(encoding="utf-8")
    raw_section = _ENGINE_SECTION.read_text(encoding="utf-8")
    for token in ("RB-IOS-2", "RB-IOS-3", "RB-IOS-5"):
        assert token in raw_chart and token not in chart, token
    assert "RPTFIN-1" in raw_section and "RPTFIN-1" not in section
