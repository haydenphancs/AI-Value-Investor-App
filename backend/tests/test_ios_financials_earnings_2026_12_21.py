"""Financials → Earnings card, the VIEW half of the 2026-12-21 deep check (EARN-IOS-1..5).

The data-layer half (the model helpers these views call, the Gregorian display formatter) is
pinned in `test_ios_financials_data_2026_12_21.py`; the backend unit fix for EARN-IOS-1 in
`test_financials_tab_deepcheck_2026_12_21.py`. This file pins what the four Earnings views do:

* EARN-IOS-2 — the price line turns the next report Date back into a day with the Gregorian
  calendar and the device zone SET, exactly as the repository parses it.
* EARN-IOS-3 — a quarter reported against a 0.00 consensus (a beat, miss or match with no
  percentage) gets a muted "—" in the 1Y row, never the blank of a future quarter.
* EARN-IOS-4 — the 1Y caption speaks the 3Y bar's sentence: a sign-less "<0.1%" beat and
  miss are no longer read alike.
* EARN-IOS-5 — the y-axis never prints one value at three heights: a magnitude-relative
  minimum domain plus label precision chosen across the three labels; an all-zero series
  prints one "0".

There is no XCTest target and no Swift is compiled here. Each scan strips comments (string-
and interpolation-aware) and is brace-bound to the declaration it means; the numeric rules
are Python ports whose constants are READ from the Swift (testing.md §3). Every guard was
mutation-checked once (in memory, never on disk).
"""
from __future__ import annotations

import math
import random
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_IOS = _ROOT / "frontend" / "ios" / "ios"
_ROW = _IOS / "Views" / "Molecules" / "EarningsSurpriseRow.swift"
_CHART = _IOS / "Views" / "Molecules" / "EarningsChartView.swift"
_NEXT_CARD = _IOS / "Views" / "Molecules" / "NextEarningsDateCard.swift"
_BAR = _IOS / "Views" / "Organisms" / "EarningsSurpriseBarChart.swift"
_MODELS = _IOS / "Models" / "TickerDetailModels.swift"


# ── Swift source helpers ─────────────────────────────────────────────────────────────────────


def _skip_interpolation(src: str, j: int) -> int:
    """`j` is just past `\\(`; the index just past its matching `)` (nested strings skipped)."""
    depth, n = 1, len(src)
    while j < n and depth:
        ch = src[j]
        if ch == '"':
            j = _skip_string(src, j)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        j += 1
    return j


def _skip_string(src: str, i: int) -> int:
    """The index just past the string literal starting at `i` (`"` or `\"\"\"`). An
    interpolation's own quotes and braces neither end the string nor open a block."""
    n = len(src)
    multi = src.startswith('"""', i)
    j = i + (3 if multi else 1)
    while j < n:
        if src.startswith("\\(", j):
            j = _skip_interpolation(src, j + 2)
            continue
        if src[j] == "\\":
            j += 2
            continue
        if multi and src.startswith('"""', j):
            return j + 3
        if not multi and src[j] == '"':
            return j + 1
        if not multi and src[j] == "\n":
            return j
        j += 1
    return n


def _strip_comments(src: str) -> str:
    """Drop `//` and nested `/* */` comments; string literals are copied untouched."""
    out: list[str] = []
    i, n = 0, len(src)
    while i < n:
        if src[i] == '"':
            j = _skip_string(src, i)
            out.append(src[i:j])
            i = j
        elif src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
        elif src.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if src.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif src.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            i = j
        else:
            out.append(src[i])
            i += 1
    return "".join(out)


def _code(path: Path) -> str:
    assert path.exists(), f"guard is stale: {path.name} moved"
    return _strip_comments(path.read_text(encoding="utf-8"))


def _block(src: str, prefix: str) -> str:
    """The brace-balanced body that opens at the END of the FIRST `prefix` (its own trailing
    `{`, else the next one), so a closure inside the prefix is not taken for the body.
    Braces in strings are skipped."""
    assert prefix in src, f"declaration not found: {prefix!r}"
    at = src.index(prefix)
    start = src.index("{", at + len(prefix.rstrip("{")))
    depth, i, n = 0, start, len(src)
    while i < n:
        ch = src[i]
        if ch == '"':
            i = _skip_string(src, i)
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src[start:i + 1]
        i += 1
    raise AssertionError(f"unbalanced braces after {prefix!r}")


def _chart() -> str:
    return _block(_code(_CHART), "struct EarningsChartView: View {")


def _row_cells() -> str:
    """The per-quarter cell of `EarningsSurpriseRow` (its ForEach closure)."""
    row = _block(_code(_ROW), "struct EarningsSurpriseRow: View {")
    return _block(row, "ForEach(Array(quarters.enumerated())")


def test_helpers_strip_comments_and_bound_braces():
    """Anti-vacuity: the scans below are `token in body`, so prove the helpers strip and bound."""
    stripped = _strip_comments('let a = "x // y" // gone\n/* a /* nested */ b */let b = 1')
    assert '"x // y"' in stripped and "gone" not in stripped and "nested" not in stripped
    assert "let b = 1" in stripped
    # An interpolation holding quotes and braces neither ends its string nor opens a block.
    src = 'func f() { let s = "\\(a ? "}" : "{") // kept"; return } // gone\nfunc g() { 1 }'
    clean = _strip_comments(src)
    assert "// kept" in clean and "gone" not in clean
    assert _block(clean, "func f()") == '{ let s = "\\(a ? "}" : "{") // kept"; return }'
    assert _block("struct A { var x: Int { 1 } } struct B { let y = 2 }", "struct A") == \
        "{ var x: Int { 1 } }"
    # A closure INSIDE the prefix is not the body: the prefix's own trailing `{` is.
    assert _block("if xs.allSatisfy({ $0 == 0 }) { return 1 }",
                  "if xs.allSatisfy({ $0 == 0 }) {") == "{ return 1 }"


# ══ EARN-IOS-2 — the next report day, back to a day in the zone it was parsed in ══════════════


def test_earn_ios_2_the_price_line_formats_the_next_report_day_gregorian_in_the_device_zone():
    """`EarningsDTO.toDisplayModel` parses "yyyy-MM-dd" with the Gregorian calendar and
    `.autoupdatingCurrent`; the chart turns that Date back into a day for the price line's
    next-report anchor. Both must SET the same calendar and zone (never UTC on one side)."""
    formatter = _block(_code(_CHART), "private let _dailyPriceDateFormatter: DateFormatter = {")
    assert 'f.dateFormat = "yyyy-MM-dd"' in formatter
    assert 'f.locale = Locale(identifier: "en_US_POSIX")' in formatter
    assert "f.calendar = Calendar(identifier: .gregorian)" in formatter, \
        "the chart formats the next report day in the device calendar again"
    assert "f.timeZone = .autoupdatingCurrent" in formatter, \
        "the chart no longer sets the zone the repository parses the day in"
    for one_sided in ("UTC", "secondsFromGMT", "TimeZone(identifier"):
        assert one_sided not in formatter, f"`{one_sided}` on one side only moves the day"
    line = _block(_chart(), "private func dailyPriceLine(")
    assert "EarningsPriceTimeline.dayNumber(_dailyPriceDateFormatter.string(from: date))" in line


def test_earn_ios_2_the_card_prints_the_one_gregorian_display_formatter():
    """The card renders the model's `formattedDate` (TickerDetailFormatters.longDateFormatter,
    POSIX + Gregorian since this pass), never a device-calendar formatter of its own."""
    card = _block(_code(_NEXT_CARD), "struct NextEarningsDateCard: View {")
    assert "Text(nextEarningsDate.formattedDate)" in card
    assert "DateFormatter" not in card and ".formatted(" not in card
    model = _block(_code(_MODELS), "struct NextEarningsDate {")
    assert "TickerDetailFormatters.longDateFormatter.string(from: date)" in \
        _block(model, "var formattedDate: String")


# ══ EARN-IOS-3 / EARN-IOS-4 — the 1Y row's cells, drawn and spoken ═══════════════════════════


def test_earn_ios_3_a_zero_consensus_outcome_gets_a_muted_dash_before_the_future_blank():
    cells = _row_cells()
    order = [
        "if let surprise = quarter.formattedSurprise {",
        "else if quarter.result == .noEstimate {",
        "else if quarter.hasOutcomeWithoutPercentage {",
        'Text("")',
    ]
    for token in order:
        assert token in cells, f"the row lost `{token}`"
    positions = [cells.index(token) for token in order]
    assert positions == sorted(positions), (
        "a reported outcome with no percentage must be decided before the future-quarter blank")
    dash = _block(cells, "else if quarter.hasOutcomeWithoutPercentage {")
    for token in ('Text("—")', ".font(AppTypography.labelSmall)",
                  ".foregroundColor(AppColors.textMuted)", ".lineLimit(1)",
                  ".frame(maxWidth: .infinity)",
                  ".accessibilityLabel(Text(quarter.noPercentageAccessibilityLabel))"):
        assert token in dash, f"the zero-consensus cell lost `{token}`"
    assert "surpriseColor" not in dash, "no percentage is not a beat or a miss colour"


def test_earn_ios_4_the_caption_speaks_the_quarter_and_the_outcome():
    cells = _row_cells()
    caption = _block(cells, "if let surprise = quarter.formattedSurprise {")
    assert "Text(surprise)" in caption
    assert ".accessibilityLabel(Text(quarter.surpriseAccessibilityLabel(surprise)))" in caption, \
        'a bare "<0.1%" is read with no quarter and no beat or miss'
    # The bar's own sentence is left as it is (pinned by test_ios_earnings_round2).
    bar = _block(_block(_code(_BAR), "struct EarningsSurpriseBarChart: View {"),
                 "private func chart(")
    assert 'let outcome: String = quarter.spokenOutcome.isEmpty ? "" : " \\(quarter.spokenOutcome),"' in bar
    assert 'let spoken: String = "\\(quarter.quarter)\\(outcome) surprise \\(valueText)\\(scaleNote)"' in bar


def test_the_model_helpers_the_row_calls_say_what_the_port_says():
    """The row calls three model helpers (data layer); the port below mirrors their text."""
    quarter = _block(_code(_MODELS), "struct EarningsQuarterData: Identifiable {")
    flag = _block(quarter, "var hasOutcomeWithoutPercentage: Bool {")
    for token in ("actualValue != nil", "!spokenOutcome.isEmpty", "formattedSurprise == nil"):
        assert token in flag
    label = _block(quarter, "var noPercentageAccessibilityLabel: String {")
    assert '"\\(quarter): \\(spokenOutcome), no percentage"' in label
    assert 'estimateValue == 0 ? base + ", the consensus was zero" : base' in label
    spoken = _block(quarter, "func surpriseAccessibilityLabel(_ surprise: String) -> String {")
    assert '"\\(quarter)\\(spokenOutcome.isEmpty ? "" : " \\(spokenOutcome),") surprise \\(surprise)"' in spoken


# ── Port: EarningsQuarterData + EarningsSurpriseRow's branch choice ─────────────────────────


def _result(q: dict) -> str:
    actual = q.get("actual")
    if actual is None:
        return "pending"
    if not q.get("has_estimate", True):
        return "noEstimate"
    if actual > q["estimate"]:
        return "beat"
    if actual < q["estimate"]:
        return "missed"
    return "matched"


def _surprise_text(surprise: float, is_match: bool) -> str:
    """`EarningsQuarterData.surpriseText`, below the compact (>= 1000%) tier."""
    if not math.isfinite(surprise):
        return "—"
    magnitude = abs(surprise)
    assert magnitude < 1000, "port covers the non-compact tiers only"
    if magnitude < 0.05:
        return "0%" if is_match else "<0.1%"
    sign = "+" if surprise > 0 else "-"
    if magnitude >= 99.95:
        return f"{sign}{magnitude:.0f}%"
    return f"{sign}{magnitude:.1f}%"


def _formatted_surprise(q: dict):
    surprise = q.get("surprise")
    if surprise is None or not math.isfinite(surprise):
        return None
    outcome = _result(q)
    if outcome in ("noEstimate", "pending"):
        return None
    return _surprise_text(surprise, outcome == "matched")


def _spoken_outcome(q: dict) -> str:
    return {"beat": "beat", "missed": "missed", "matched": "matched"}.get(_result(q), "")


def _row_cell(q: dict):
    """(drawn text, VoiceOver label) of one 1Y cell, in the row's branch order."""
    caption = _formatted_surprise(q)
    if caption is not None:
        outcome = _spoken_outcome(q)
        return caption, f"{q['quarter']}{' ' + outcome + ',' if outcome else ''} surprise {caption}"
    if _result(q) == "noEstimate":
        return "—", f"{q['quarter']}: no analyst consensus"
    if q.get("actual") is not None and _spoken_outcome(q) and caption is None:
        label = f"{q['quarter']}: {_spoken_outcome(q)}, no percentage"
        return "—", label + (", the consensus was zero" if q["estimate"] == 0 else "")
    return "", None


def _bar_spoken(q: dict) -> str:
    """`EarningsSurpriseBarChart`'s `spoken` for an in-scale bar."""
    outcome = _spoken_outcome(q)
    return f"{q['quarter']}{' ' + outcome + ',' if outcome else ''} surprise {_formatted_surprise(q)}"


@pytest.mark.parametrize("q,text,spoken", [
    # The finding: EPS 0.03 against a 0.00 consensus — a Beat dot over a blank caption.
    ({"quarter": "Q1 '26", "actual": 0.03, "estimate": 0.0, "surprise": None},
     "—", "Q1 '26: beat, no percentage, the consensus was zero"),
    # A pre-revenue company's 0 revenue against a 0 estimate: a dashed Matched dot.
    ({"quarter": "Q2 '26", "actual": 0.0, "estimate": 0.0, "surprise": None},
     "—", "Q2 '26: matched, no percentage, the consensus was zero"),
    ({"quarter": "Q3 '26", "actual": -0.02, "estimate": 0.0, "surprise": None},
     "—", "Q3 '26: missed, no percentage, the consensus was zero"),
    # An unusable (non-finite) surprise on a real consensus: still reported, no clause.
    ({"quarter": "Q4 '26", "actual": 1.2, "estimate": 1.0, "surprise": float("nan")},
     "—", "Q4 '26: beat, no percentage"),
    # Unchanged: no consensus keeps its own dash, a future quarter stays blank.
    ({"quarter": "Q1 '27", "actual": 0.42, "estimate": 0.42, "surprise": None, "has_estimate": False},
     "—", "Q1 '27: no analyst consensus"),
    ({"quarter": "Q2 '27", "actual": None, "estimate": 0.5, "surprise": None}, "", None),
])
def test_earn_ios_3_a_reported_quarter_never_reads_as_a_future_one(q, text, spoken):
    assert _row_cell(q) == (text, spoken)
    if q.get("actual") is not None:
        assert _row_cell(q)[0], "a reported quarter left a blank slot"


@pytest.mark.parametrize("q,spoken", [
    ({"quarter": "Q1 '25", "actual": 9.9996, "estimate": 10.0, "surprise": -0.004},
     "Q1 '25 missed, surprise <0.1%"),
    ({"quarter": "Q2 '25", "actual": 10.0004, "estimate": 10.0, "surprise": 0.0},
     "Q2 '25 beat, surprise <0.1%"),
    ({"quarter": "Q3 '25", "actual": 0.25, "estimate": 0.25, "surprise": 0.0},
     "Q3 '25 matched, surprise 0%"),
    ({"quarter": "Q4 '25", "actual": 13.07, "estimate": 13.0, "surprise": 0.3},
     "Q4 '25 beat, surprise +0.3%"),
    ({"quarter": "Q1 '26", "actual": 1.0, "estimate": 2.0, "surprise": -50.0},
     "Q1 '26 missed, surprise -50.0%"),
])
def test_earn_ios_4_the_row_speaks_the_bars_sentence(q, spoken):
    text, label = _row_cell(q)
    assert label == spoken == _bar_spoken(q)
    assert text == _formatted_surprise(q)


def test_earn_ios_4_a_tiny_beat_and_a_tiny_miss_no_longer_sound_alike():
    beat = {"quarter": "Q2 '25", "actual": 10.0004, "estimate": 10.0, "surprise": 0.0}
    miss = {"quarter": "Q2 '25", "actual": 9.9996, "estimate": 10.0, "surprise": -0.004}
    assert _row_cell(beat)[0] == _row_cell(miss)[0] == "<0.1%", "the fixture lost its defect"
    assert _row_cell(beat)[1] != _row_cell(miss)[1]


# ══ EARN-IOS-5 — three different heights never print one value ══════════════════════════════


def _axis_constants() -> tuple[float, int, int]:
    """The Swift's own constants, so a change there moves the port with it."""
    view = _chart()
    frac = re.search(r"static let minimumSpanFraction: Double = ([0-9.]+)", view)
    rev = re.search(r"static let revenueAxisMaxDecimals: Int = (\d+)", view)
    eps = re.search(r"static let epsAxisMaxDecimals: Int = (\d+)", view)
    assert frac and rev and eps, "the axis constants moved"
    return float(frac.group(1)), int(rev.group(1)), int(eps.group(1))


def _value_pad(lo: float, hi: float, frac: float) -> float:
    span = hi - lo
    magnitude = max(abs(lo), abs(hi))
    return max(span * 0.1, (magnitude * frac - span) / 2, 0.01)


def _old_pad(lo: float, hi: float) -> float:
    return max((hi - lo) * 0.1, 0.01)


def _domain(values, pad_fn):
    finite = [v for v in values if math.isfinite(v)]
    lo = min(finite) if finite else 0.0
    hi = max(finite) if finite else 1.0
    pad = pad_fn(lo, hi)
    low = max(lo - pad, 0.0) if lo >= 0 else lo - pad
    high = min(hi + pad, 0.0) if (hi <= 0 and lo < 0) else hi + pad
    return low, high


def _drop_negative_zero(text: str) -> str:
    if text.startswith("-"):
        try:
            if float(text[1:]) == 0:
                return text[1:]
        except ValueError:
            return text
    return text


def _format_large(value: float, extra: int, cap: int) -> str:
    magnitude, sign = abs(value), "-" if value < 0 else ""
    decimals = min(1 + extra, cap)
    for divisor, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if magnitude >= divisor:
            return f"{sign}{magnitude / divisor:.{decimals}f}{suffix}"
    return f"{value:.{min(extra, cap)}f}"


def _format_y(value: float, revenue: bool, extra: int, caps: tuple[int, int]) -> str:
    rev_cap, eps_cap = caps
    if revenue:
        return _drop_negative_zero(_format_large(value, extra, rev_cap))
    magnitude = abs(value)
    decimals = 0 if magnitude >= 100 else (1 if magnitude >= 10 else 2)
    return _drop_negative_zero(f"{value:.{min(decimals + extra, eps_cap)}f}")


def _axis_labels(values, revenue: bool, consts=None) -> list[str]:
    """`EarningsChartView.axisLabels` over `axisValues` (top, middle, bottom)."""
    frac, rev_cap, eps_cap = consts or _axis_constants()
    low, high = _domain(values, lambda lo, hi: _value_pad(lo, hi, frac))
    axis = [high, (high + low) / 2, low]
    caps = (rev_cap, eps_cap)
    if all(v == 0 for v in values if math.isfinite(v)):
        return [_format_y(x, revenue, 0, caps) if x == 0 else "" for x in axis]
    cap = rev_cap if revenue else eps_cap
    for extra in range(cap + 1):
        labels = [_format_y(x, revenue, extra, caps) for x in axis]
        if len(set(labels)) == len(labels):
            return labels
    return [_format_y(x, revenue, cap, caps) for x in axis]


def _old_axis_labels(values, revenue: bool) -> list[str]:
    """Before this pass: the cent floor and one fixed precision per tier."""
    low, high = _domain(values, _old_pad)
    return [_format_y(x, revenue, 0, (1, 2)) for x in (high, (high + low) / 2, low)]


_FLAT_CASES = [
    # (values, revenue) — the finding's degenerate and low-spread series.
    ([1.234e9], True),                                     # a new listing, one quarter
    ([1.50e9, 1.51e9, 1.52e9, 1.53e9], True),              # a flat ~$1.5B company
    ([2.05e9, 2.07e9, 2.08e9, 2.10e9, 2.11e9, 2.12e9], True),
    ([10.50, 10.52, 10.55], False),
    ([150.0], False),
    ([-0.005], False),
    ([0.0, 0.0, 0.001], False),
]


def test_the_axis_constants_are_the_reviewed_ones():
    assert _axis_constants() == (0.03, 2, 3)


@pytest.mark.parametrize("values,revenue", _FLAT_CASES)
def test_earn_ios_5_three_heights_print_three_values(values, revenue):
    labels = _axis_labels(values, revenue)
    assert all(labels) and len(set(labels)) == 3, labels
    low, high = _domain(values, lambda lo, hi: _value_pad(lo, hi, _axis_constants()[0]))
    assert low <= min(values) and high >= max(values), "the domain must contain every value"
    if min(values) >= 0:
        assert low >= 0, "a non-negative series never gets a negative floor"


@pytest.mark.parametrize("values,revenue", _FLAT_CASES[:4])
def test_the_flat_fixtures_reproduce_the_defect(values, revenue):
    """Anti-vacuity: before this pass these printed one value at two or three heights."""
    labels = _old_axis_labels(values, revenue)
    assert len(set(labels)) < 3, labels


@pytest.mark.parametrize("values,revenue,expected", [
    ([1.234e9], True, ["1.25B", "1.23B", "1.22B"]),
    ([2.05e9, 2.07e9, 2.08e9, 2.10e9, 2.11e9, 2.12e9], True, ["2.13B", "2.08B", "2.04B"]),
    ([10.50, 10.52, 10.55], False, ["10.7", "10.5", "10.4"]),
])
def test_earn_ios_5_the_labels_read_as_expected(values, revenue, expected):
    assert _axis_labels(values, revenue) == expected


@pytest.mark.parametrize("values,revenue,zero", [
    ([0.0] * 6, True, "0"),          # a pre-revenue company: revenue 0, estimate 0
    ([0.0, 0.0], False, "0.00"),
    ([0.0, -0.0, 0.0], False, "0.00"),
])
def test_earn_ios_5_an_all_zero_series_prints_one_zero_where_its_dots_sit(values, revenue, zero):
    labels = _axis_labels(values, revenue)
    assert labels == ["", "", zero], labels
    low, _ = _domain(values, lambda lo, hi: _value_pad(lo, hi, _axis_constants()[0]))
    assert low == 0, "the one label must sit on the bottom line, where 0 plots"


@pytest.mark.parametrize("values,revenue", [
    ([22.2e6, 25e9], True),                                # AVGO's dropped digit
    ([0.0222e9, 25.0e9, 22.13e9, 15.0e9, 14.0e9], True),
    ([25e9, 26e9, 27e9], True),
    ([1.8e9, 1.9e9, 2.0e9], True),
    ([0.05e9, 2.0e9], True),
    ([1.0, 1.1, 1.3], False),
    ([-2.0, -0.5, 0.3, 1.2], False),
    ([-0.5, -0.2, -0.01], False),
])
def test_earn_ios_5_an_ordinary_series_keeps_its_axis(values, revenue):
    """A series spanning 2.5% of its magnitude or more keeps today's domain and labels."""
    frac = _axis_constants()[0]
    assert _domain(values, lambda lo, hi: _value_pad(lo, hi, frac)) == _domain(values, _old_pad)
    assert _axis_labels(values, revenue) == _old_axis_labels(values, revenue)
    low, high = _domain(values, _old_pad)
    if min(values) >= 0:
        assert low >= 0
    if max(values) < 0:
        assert high <= 0, "an all-negative series never pads above 0"


def test_earn_ios_5_no_random_series_prints_a_value_twice_and_labels_fit_the_gutter():
    """Seeded sweep over revenue ($1K-$3T) and EPS (±0.001-1000) with 0-30% spreads."""
    consts = _axis_constants()
    rng = random.Random(20261221)
    for _ in range(3000):
        revenue = rng.random() < 0.5
        if revenue:
            level = 10 ** rng.uniform(3, 12.5)
        else:
            level = 10 ** rng.uniform(-3, 3) * rng.choice((1, -1))
        spread = rng.choice((0.0, 1e-4, 1e-3, 0.005, 0.01, 0.02, 0.03, 0.06, 0.1, 0.3))
        values = [level * (1 + rng.uniform(-spread, spread)) for _ in range(rng.randint(1, 12))]
        if revenue:
            values = [abs(v) for v in values]
        labels = _axis_labels(values, revenue, consts)
        assert len(set(labels)) == 3 and all(labels), (values, labels)
        # 50pt revenue / 40pt EPS gutters (minimumScaleFactor 0.7): "999.99M", "-0.125".
        assert max(len(label) for label in labels) <= (7 if revenue else 6), labels


def test_earn_ios_5_the_domain_pad_scales_with_the_magnitude():
    view = _chart()
    pad = _block(view, "static func valuePad(lo: Double, hi: Double) -> Double {")
    assert "let span: Double = hi - lo" in pad
    assert "let magnitude: Double = max(abs(lo), abs(hi))" in pad
    assert "return max(span * 0.1, (magnitude * minimumSpanFraction - span) / 2, 0.01)" in pad
    low = _block(view, "private var minValue: Double {")
    high = _block(view, "private var maxValue: Double {")
    for body in (low, high):
        assert "let pad = Self.valuePad(lo: lo, hi: hi)" in body
        assert "max((hi - lo) * 0.1, 0.01)" not in body, "the cent floor alone is back"
    assert "return lo >= 0 ? max(lo - pad, 0) : lo - pad" in low
    assert "return (hi <= 0 && lo < 0) ? min(hi + pad, 0) : hi + pad" in high


def test_earn_ios_5_the_labels_are_chosen_together():
    view = _chart()
    labels = _block(view, "private var axisLabels: [String] {")
    assert "let values: [Double] = axisValues" in labels
    zero = labels.index("if earningsValues.allSatisfy({ $0 == 0 }) {")
    assert 'return values.map { $0 == 0 ? formatYValue($0) : "" }' in _block(
        labels[zero:], "if earningsValues.allSatisfy({ $0 == 0 }) {")
    assert ("let cap: Int = dataType == .revenue ? Self.revenueAxisMaxDecimals "
            ": Self.epsAxisMaxDecimals") in labels
    loop = labels.index("for extra in 0...cap {")
    assert zero < loop, "an all-zero series must be decided before any precision"
    body = _block(labels[loop:], "for extra in 0...cap {")
    assert "let labels: [String] = values.map { formatYValue($0, extraDecimals: extra) }" in body
    assert "if Set(labels).count == labels.count {" in body
    assert "return values.map { formatYValue($0, extraDecimals: cap) }" in labels

    axis = _block(view, "private func yAxisLabels()")
    assert "let labels: [String] = axisLabels" in axis
    drawn = [axis.index(f"Text(labels[{k}])") for k in range(3)]
    assert drawn == sorted(drawn), "top, middle, bottom"
    assert "formatYValue(" not in axis, "a label is formatted on its own again"
    assert axis.count("normalizedY(") == 3


def test_earn_ios_5_the_formatters_add_decimals_only_up_to_the_cap():
    view = _chart()
    assert re.search(r"private func formatYValue\(_ value: Double, extraDecimals: Int = 0\) -> String \{",
                     view)
    fmt = _block(view, "private func formatYValue(")
    assert "Self.dropNegativeZero(formatLargeNumber(value, extraDecimals: extraDecimals))" in fmt
    assert re.search(r"if magnitude >= 100 \{\s*decimals = 0\s*\} else if magnitude >= 10 \{\s*"
                     r"decimals = 1\s*\} else \{\s*decimals = 2\s*\}", fmt), \
        "the default EPS precision is still chosen by magnitude"
    assert "let shown: Int = min(decimals + extraDecimals, Self.epsAxisMaxDecimals)" in fmt
    assert r'String(format: "%.\(shown)f", value)' in fmt

    large = _block(view, "private func formatLargeNumber(")
    assert r'let tierFormat: String = "%.\(min(1 + extraDecimals, Self.revenueAxisMaxDecimals))f"' in large
    assert large.count("String(format: tierFormat, ") == 4, "every tier (T/B/M/K) takes the precision"
    assert '"%.1f"' not in large, "a tier kept the fixed one-decimal format"
    assert r'String(format: "%.\(min(extraDecimals, Self.revenueAxisMaxDecimals))f", value)' in large
