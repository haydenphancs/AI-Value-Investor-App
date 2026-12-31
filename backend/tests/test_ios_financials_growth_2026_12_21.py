"""Source-scan guards for the Financials-tab GROWTH VIEWS fixes of the 2026-12-21 deep check,
plus the paid report's Growth / Profitability drill-down sheets.

* GROWTH-I-1 — a non-USD filer's growth figures carry ONE muted currency line ("Figures in TWD,
  as reported, not converted"): on the tab card, and on the report sheet (which falls back to
  the report's Revenue Engine code for a report frozen before `reporting_currency`).
* GROWTH-I-2 — the info sheet no longer says "points above the midline indicate positive growth"
  (the YoY line has no % axis) nor "taller bars mean higher values" (a loss is a red bar below 0).
* GROWTH-I-4 — a half-year filer's six-month "quarters" say so (card and report sheet).
* GROWTH-I-5 — an all-zero series labels only its baseline (no made-up 1.00 / 0.67 / 0.33 axis).
* GROWTH-I-7 — a value that rounds to 1,000 of a unit prints in the next unit ("1B", never
  "1000M"); the top tier keeps "1000T".
* GROWTH-I-9 — the muted peer row is drawn only when the series has a peer value; otherwise a
  clear row of the same height keeps the card from jumping.
* GROWTH-I-10 / RPTFIN-2 — the report sheets fall back to the period the chosen metric HAS, both
  ways, and offer the Annual/Quarterly toggle only when the metric has both.
* RPTFIN-3 — the report sheets say what the frozen chart could not load ("… couldn't be loaded
  for this report."), never showing an outage as the company's record.

(GROWTH-I-6 was already fixed by the GrowthChartView / data-layer sessions and is pinned there.)

No Swift is compiled here. Comments are stripped (string-aware) before every scan, every scan is
brace-bound to the declaration it means, and every guard was mutation-checked once (testing.md §3).
"""
from __future__ import annotations

import itertools
import math
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_IOS = _ROOT / "frontend" / "ios" / "ios"
_CHART = _IOS / "Views" / "Molecules" / "GrowthChartView.swift"
_SHEET = _IOS / "Views" / "Molecules" / "GrowthChartSheet.swift"
_INFO = _IOS / "Views" / "Molecules" / "GrowthInfoSheet.swift"
_CARD = _IOS / "Views" / "Organisms" / "GrowthSectionCard.swift"
_PP_SHEET = _IOS / "Views" / "Molecules" / "ProfitabilityChartSheet.swift"
_COMPACT = _IOS / "Core" / "Utilities" / "CompactNumberFormat.swift"
_GROWTH_MODELS = _IOS / "Models" / "GrowthModels.swift"


# ── Swift source helpers ─────────────────────────────────────────────────────────────────────


def _skip_string(src: str, i: int) -> int:
    """Index just past the string literal that starts at `i` (a `"`, `\"\"\"` or `#"` raw
    string). Interpolations `\\( … )` are skipped with their nested strings."""
    n = len(src)
    hashes = 0
    while i + hashes < n and src[i + hashes] == "#":
        hashes += 1
    j = i + hashes
    if src.startswith('"""', j):
        close = '"""' + "#" * hashes
        end = src.find(close, j + 3)
        return n if end == -1 else end + len(close)
    if hashes:
        close = '"' + "#" * hashes
        end = src.find(close, j + 1)
        return n if end == -1 else end + len(close)
    j += 1
    while j < n and src[j] != '"' and src[j] != "\n":
        if src[j] == "\\":
            if j + 1 < n and src[j + 1] == "(":
                k, depth = j + 2, 1
                while k < n and depth:
                    if src[k] == '"':
                        k = _skip_string(src, k)
                        continue
                    if src[k] == "(":
                        depth += 1
                    elif src[k] == ")":
                        depth -= 1
                    k += 1
                j = k
                continue
            j += 2
            continue
        j += 1
    return min(n, j + 1)


def _strip_swift_comments(src: str) -> str:
    """Drop `//` and (nested) `/* */` comments, keeping string literals intact — so a `"//"`
    inside a string survives and a token named only in a comment does not."""
    out: list[str] = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == '"' or (c == "#" and re.match(r'#+"', src[i:i + 8])):
            j = _skip_string(src, i)
            out.append(src[i:j])
            i = j
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j == -1 else j
            continue
        if src.startswith("/*", i):
            depth, j = 0, i
            while j < n:
                if src.startswith("/*", j):
                    depth += 1
                    j += 2
                    continue
                if src.startswith("*/", j):
                    depth -= 1
                    j += 2
                    if depth == 0:
                        break
                    continue
                j += 1
            out.append("\n" * src.count("\n", i, j))
            i = j
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _code(path: Path) -> str:
    assert path.exists(), f"guard is stale — {path.name} moved"
    return _strip_swift_comments(path.read_text(encoding="utf-8"))


def _block_from(code: str, start: int) -> str:
    """The brace-balanced block whose `{` is at `start` (string literals skipped)."""
    assert code[start] == "{", code[start:start + 40]
    depth, i, n = 0, start, len(code)
    while i < n:
        c = code[i]
        if c == '"' or (c == "#" and re.match(r'#+"', code[i:i + 8])):
            i = _skip_string(code, i)
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return code[start:i + 1]
        i += 1
    raise AssertionError(f"unbalanced braces at {start}")


def _block(code: str, header: str) -> str:
    """The brace-balanced body that opens at the first `{` at or after `header` (which must
    occur exactly once, or the guard would scan the wrong declaration)."""
    count = code.count(header)
    assert count == 1, f"{header!r} found {count} times — re-derive the guard"
    return _block_from(code, code.index("{", code.index(header)))


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _if_else(code: str, if_header: str) -> tuple[str, str | None]:
    """(then-block, else-block or None) of the ONE `if …{` that starts with `if_header`."""
    count = code.count(if_header)
    assert count == 1, f"{if_header!r} found {count} times"
    then = _block_from(code, code.index("{", code.index(if_header)))
    after = code.index(then, code.index(if_header)) + len(then)
    m = re.match(r"\s*else\s*\{", code[after:])
    if not m:
        return then, None
    return then, _block_from(code, after + m.end() - 1)


def _in_order(body: str, *tokens: str) -> None:
    """Each token occurs exactly once in `body`, in the given order."""
    at = -1
    for tok in tokens:
        assert body.count(tok) == 1, f"{tok!r} occurs {body.count(tok)} times"
        nxt = body.index(tok)
        assert nxt > at, f"{tok!r} is out of order"
        at = nxt


def _swift_round(x: float) -> float:
    """Swift `.rounded()`: schoolbook rounding, half away from zero."""
    return float(math.floor(x + 0.5)) if x >= 0 else -float(math.floor(-x + 0.5))


def test_the_helpers_strip_comments_and_bound_blocks():
    src = (
        'let a = "//not a comment" // allSatisfy gone\n'
        'func f() { let s = "}"; if x { y } else { z } } /* showsPeerRow /* nested */ */ let c = 1\n'
    )
    out = _strip_swift_comments(src)
    assert '"//not a comment"' in out and "let c = 1" in out
    assert "allSatisfy" not in out and "showsPeerRow" not in out and "nested" not in out
    assert _block(out, "func f()") == '{ let s = "}"; if x { y } else { z } }'
    assert _if_else(out, "if x {") == ("{ y }", "{ z }")
    with pytest.raises(AssertionError):
        _block("func f() {} func f() {}", "func f()")
    with pytest.raises(AssertionError):
        _in_order("b a", "a", "b")


# ── GROWTH-I-7: a value that rounds to 1,000 of a unit prints in the next unit ─────────────

_TIER_RE = re.compile(
    r"if magnitude >= ([\d_]+) \|\| roundsToNextTier\(magnitude, unit: ([\d_]+)\) \{"
    r"\s*return sign \+ scaled\(magnitude / ([\d_]+)\) \+ \"([TBMK])\"\s*\}"
)


def _tiers() -> list[tuple[float, float, float, str]]:
    """(threshold, promotion unit, divisor, suffix) of every tier in `string`, in order."""
    body = _block(_code(_COMPACT), "static func string(_ value: Double) -> String {")
    tiers = [(float(t.replace("_", "")), float(u.replace("_", "")), float(d.replace("_", "")), s)
             for t, u, d, s in _TIER_RE.findall(body)]
    assert body.count("return sign + scaled(") == 5, "a tier escaped the promotion rule"
    assert re.search(r"return sign \+ scaled\(magnitude\)\s*\}\s*$", body), "the sub-thousand tail moved"
    return tiers


def _scaled(v: float) -> str:
    """Port of CompactNumberFormat.scaled (shape pinned below and in test_growth_round2_ios)."""
    if v >= 10:
        return f"{v:.0f}"
    one = _swift_round(v * 10) / 10
    if one == _swift_round(one):
        return f"{one:.0f}"
    return f"{one:.1f}"


def _compact(value: float, promote: bool = True) -> str:
    """Port of CompactNumberFormat.string, built from the tiers READ from the Swift source.
    `promote=False` is the pre-fix rule (the non-vacuity twin)."""
    if not math.isfinite(value):
        return "—"
    sign = "-" if value < 0 else ""
    m = abs(value)
    for threshold, unit, divisor, suffix in _tiers():
        if m >= threshold or (promote and _swift_round(m / unit) >= 1_000):
            return sign + _scaled(m / divisor) + suffix
    return sign + _scaled(m)


def test_growth_i7_every_tier_is_promoted_when_it_would_print_1000():
    assert _tiers() == [
        (1e12, 1e9, 1e12, "T"),
        (1e9, 1e6, 1e9, "B"),
        (1e6, 1e3, 1e6, "M"),
        (1e3, 1.0, 1e3, "K"),
    ], "each tier must promote on its OWN unit (B on millions, M on thousands, K on ones)"
    helper = _block(_code(_COMPACT),
                    "private static func roundsToNextTier(_ magnitude: Double, unit: Double) -> Bool {")
    assert _flat(helper) == "{ (magnitude / unit).rounded() >= 1_000 }", helper
    # `scaled` is unchanged: its whole-unit threshold is the one GrowthChartView.snapToLabel
    # snaps to (test_growth_round2_ios.py::test_snap_precision_matches_the_label_formatter).
    scaled = _flat(_block(_code(_COMPACT), "private static func scaled(_ v: Double) -> String {"))
    assert 'if v >= 10 { return String(format: "%.0f", v) }' in scaled
    assert "let oneDecimal = (v * 10).rounded() / 10" in scaled


@pytest.mark.parametrize("value, label", [
    (999.6e6, "1B"),        # the bug: "1000M"
    (999_700.0, "1M"),      # "1000K"
    (999.5e9, "1T"),        # "1000B"
    (999.6, "1K"),          # the sub-thousand tail: "1000"
    (-999.6e6, "-1B"),
    (999.4e6, "999M"),      # rounds to 999: stays
    (9.96e9, "10B"),
    (1e15, "1000T"),        # the top tier keeps its number
    (474e9, "474B"),
    (1500.0, "1.5K"),
    (3.81e12, "3.8T"),
    (0.0, "0"),
    (float("nan"), "—"),
])
def test_growth_i7_labels(value, label):
    assert _compact(value) == label


def test_growth_i7_no_label_reads_1000_of_a_unit_below_the_top_tier():
    for unit in (1.0, 1e3, 1e6, 1e9):
        for frac in (999.49, 999.5, 999.51, 999.6, 999.9, 999.99, 999.999):
            for sign in (1, -1):
                label = _compact(sign * frac * unit)
                assert not re.fullmatch(r"-?1000[KMB]?", label), (frac, unit, label)
                # …and the label still names the value: within half a printed step of it (whole
                # units from 10, one decimal below).
                m = re.fullmatch(r"(-?[\d.]+)([KMBT]?)", label)
                scale = {"": 1.0, "K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[m.group(2)]
                shown = float(m.group(1))
                half_step = (0.5 if abs(shown) >= 10 else 0.05) * scale
                assert abs(shown * scale - sign * frac * unit) <= half_step * (1 + 1e-9), (frac, unit, label)
    # Non-vacuity: the pre-fix rule printed exactly the labels this test forbids.
    assert _compact(999.6e6, promote=False) == "1000M"
    assert _compact(999_700.0, promote=False) == "1000K"
    assert _compact(999.6, promote=False) == "1000"


# ── GROWTH-I-5: an all-zero series labels only its baseline ──────────────────────────────────


def test_growth_i5_an_all_zero_series_has_no_made_up_scale():
    code = _code(_CHART)
    bars = _block(code, "private var barValues: [Double] {")
    assert _flat(bars) == "{ dataPoints.map { $0.value } }", "the guard must read the drawn bar values"
    ticks = _flat(_block(code, "private var yTicks: [Double] {"))
    # The FIRST statement, before yDomain's 0...1 band (which only sizes the plot) is read.
    assert ticks.startswith(
        "{ if barValues.allSatisfy({ $0 == 0 }) { return [0] } let hi = yDomain.upperBound"
    ), ticks[:160]
    assert ticks.count("return [0]") == 2, "the all-zero guard and the degenerate-span guard"


# ── GROWTH-I-9: the peer row only when the series has a peer value ───────────────────────────


def test_growth_i9_the_peer_row_is_gated_and_keeps_its_height():
    code = _code(_CHART)
    gate = _block(code, "private var showsPeerRow: Bool {")
    assert _flat(gate) == "{ dataPoints.contains { $0.sectorAverageYoY != nil } }", gate
    body = _block(code, "private var chartBody: some View {")
    assert body.count("sectorAverageLabels(") == 1, "an ungated copy of the peer row"
    then, otherwise = _if_else(body, "if showsPeerRow {")
    assert "sectorAverageLabels(barsWidth: barsWidth, totalWidth: contentWidth)" in then
    assert ".padding(.top, AppSpacing.sm)" in then
    assert otherwise is not None, "no same-height placeholder: the card would jump between chips"
    flat = _flat(otherwise)
    assert "Color.clear" in flat and ".frame(width: contentWidth, height: 20)" in flat, flat
    assert ".padding(.top, AppSpacing.sm)" in flat
    _in_order(body, "yoyPercentageLabels(", "if showsPeerRow {")
    # The column heights still count three label rows under the x-axis row.
    height = _flat(_block(code, "private var componentHeight: CGFloat {"))
    assert height == "{ chartHeight + 20 + AppSpacing.md + (20 + AppSpacing.sm) * 3 }", height


# ── GROWTH-I-2: the reading guide matches the chart ──────────────────────────────────────────


def test_growth_i2_the_reading_guide_matches_the_chart():
    guide = _block(_code(_INFO), "private var chartReadingGuideSection: some View {")
    assert "midline" not in guide.lower(), "the YoY line has no % axis: its middle is not 0%"
    assert "Taller bars mean higher values" not in guide, "a bigger loss is a longer RED bar"
    assert "red bars below zero are negative values (losses)" in guide
    assert "the longer a red bar, the bigger the loss" in guide
    assert "there is no % axis" in guide
    assert "green for growth, red for decline" in guide


# ── GROWTH-I-1 / GROWTH-I-4: what the figures ARE, on the tab card ──────────────────────────


def test_growth_i1_i4_the_card_names_the_currency_and_six_month_periods():
    card = _block(_code(_CARD), "struct GrowthSectionCard: View {")
    captions = _flat(_block(card, "private var chartCaptions: some View {"))
    assert "let currency: String? = growthData.currencyCaption()" in captions
    assert ("let sixMonths: Bool = growthData.hasSixMonthPeriods(for: displayedMetric, "
            "period: displayedPeriod)") in captions, "the series ON SCREEN, never the stored choice"
    assert "if currency != nil || sixMonths {" in captions
    assert "if let currency { mutedCaption(currency) }" in captions
    assert "if sixMonths { mutedCaption(GrowthSectionData.sixMonthPeriodsCaption) }" in captions
    muted = _block(card, "private func mutedCaption(_ text: String) -> some View {")
    assert ".font(AppTypography.caption)" in muted and ".foregroundColor(AppColors.textMuted)" in muted
    content = _block(card, "private var card: some View {")
    # Under the legend, above the peer note (the peer note stays the last line).
    _in_order(content, "GrowthLegendView(", "chartCaptions", "PeerComparisonUnavailableNote()")


# ── GROWTH-I-10 / RPTFIN-2: the report sheets fall back both ways ────────────────────────────


def _period_keeping(current: str, periods: list[str]) -> str:
    """Port of GrowthSectionData.period(keeping:for:minimum:) — its body is pinned below."""
    return current if current in periods else (periods[0] if periods else current)


def test_growth_i10_the_growth_sheet_uses_the_tabs_period_rule():
    sheet = _block(_code(_SHEET), "struct GrowthChartSheet: View {")
    picker = _flat(_block(sheet, "private var metricPicker: some View {"))
    assert ("selectedPeriod = growthData.period(keeping: selectedPeriod, for: m, "
            "minimum: Self.minimumPoints)") in picker, picker
    assert "selectedPeriod = .annual" not in picker, "the one-way Quarterly → Annual correction is back"
    toggle = _flat(_block(sheet, "private var showsPeriodToggle: Bool {"))
    assert toggle == "{ growthData.periodsWithData(for: selectedMetric, minimum: Self.minimumPoints).count > 1 }"
    body = _block(sheet, "var body: some View {")
    assert "if showsPeriodToggle { periodToggle }" in body
    assert "quarterlyAvailable" not in sheet, "the quarterly-only availability test is back"
    # The data-layer helper the chip calls (read-only here) keeps the tab card's rule.
    keeping = _flat(_block(_code(_GROWTH_MODELS), "func period(keeping current: GrowthPeriodType,"))
    assert ("let periods: [GrowthPeriodType] = periodsWithData(for: metric, minimum: minimum) "
            "return periods.contains(current) ? current : (periods.first ?? current)") in keeping


@pytest.mark.parametrize("current, periods, expected", [
    ("annual", ["quarterly"], "quarterly"),            # FCF annual [] / quarterly 4, from EPS/Annual
    ("annual", ["annual", "quarterly"], "annual"),     # both: unchanged
    ("quarterly", ["annual", "quarterly"], "quarterly"),
    ("quarterly", ["annual"], "annual"),               # annual-only from Quarterly
    ("annual", [], "annual"),                          # nothing: the honest "No data" state
])
def test_growth_i10_the_chip_rule(current, periods, expected):
    assert _period_keeping(current, periods) == expected


_PP_ATOMS = [  # Swift condition atom → Python name (longest first)
    ("(series(selectedMetric)?.hasAnnual ?? false)", " a "),
    ("quarterlyAvailable(selectedMetric)", " q "),
    ("(series(m)?.hasAnnual ?? false)", " a "),
    ("quarterlyAvailable(m)", " q "),
    ("selectedPeriod == .quarterly", " sel_q "),
    ("selectedPeriod == .annual", " sel_a "),
]


def _py_condition(cond: str) -> str:
    for swift, py in _PP_ATOMS:
        cond = cond.replace(swift, py)
    cond = cond.replace("&&", " and ").replace("||", " or ")
    cond = re.sub(r"!(?!=)", " not ", cond)
    assert re.fullmatch(r"[\w\s()]+", cond), f"a condition this port does not model: {cond}"
    assert set(re.findall(r"[A-Za-z_]\w*", cond)) <= {"a", "q", "sel_q", "sel_a", "and", "or", "not"}, cond
    return cond


def _pp_chip_rule() -> tuple[str, str]:
    picker = _flat(_block(_block(_code(_PP_SHEET), "struct ProfitabilityChartSheet: View {"),
                          "private var metricPicker: some View {"))
    m = re.search(r"selectedMetric = m if (.+?) \{ selectedPeriod = \.annual \} "
                  r"else if (.+?) \{ selectedPeriod = \.quarterly \} \}", picker)
    assert m, f"the chip action's two-way fallback moved: {picker[:400]}"
    return _py_condition(m.group(1)), _py_condition(m.group(2))


def test_rptfin2_the_profitability_chip_lands_on_a_period_with_data():
    to_annual, to_quarterly = _pp_chip_rule()
    for sel, a, q in itertools.product(("annual", "quarterly"), (False, True), (False, True)):
        if not (a or q):
            continue  # no chip for a metric with no series (`availableMetrics`)
        env = {"a": a, "q": q, "sel_q": sel == "quarterly", "sel_a": sel == "annual"}
        new = sel
        if eval(to_annual, {"__builtins__": {}}, env):  # noqa: S307 - whitelisted above
            new = "annual"
        elif eval(to_quarterly, {"__builtins__": {}}, env):  # noqa: S307
            new = "quarterly"
        has = {"annual": a, "quarterly": q}
        assert has[new], (sel, a, q, new)
        if has[sel]:
            assert new == sel, "a period that has data is never left"


def test_rptfin2_the_profitability_toggle_needs_both_periods():
    sheet = _block(_code(_PP_SHEET), "struct ProfitabilityChartSheet: View {")
    gate = _flat(_block(sheet, "private var showsPeriodToggle: Bool {"))
    m = re.fullmatch(r"\{ (.+) \}", gate)
    assert m, gate
    cond = _py_condition(m.group(1))
    for a, q in itertools.product((False, True), repeat=2):
        assert bool(eval(cond, {"__builtins__": {}}, {"a": a, "q": q})) == (a and q), (a, q)  # noqa: S307
    body = _block(sheet, "var body: some View {")
    assert "if showsPeriodToggle { periodToggle }" in body
    assert "if quarterlyAvailable(selectedMetric) { periodToggle }" not in body


# ── RPTFIN-3: the report sheets say what the frozen chart could not load ────────────────────

_LOST = "Some of this chart's data couldn't be loaded for this report."
_PEER_LOST = "Peer comparison couldn't be loaded for this report."


def test_rptfin3_the_growth_sheet_takes_the_flags_through_a_delegating_init():
    sheet = _block(_code(_SHEET), "struct GrowthChartSheet: View {")
    for decl in ("private(set) var fallbackCurrency: String? = nil",
                 "private(set) var lostData: Bool = false",
                 "private(set) var peerLost: Bool = false"):
        assert sheet.count(decl) == 1, decl
    # The pinned two-argument init stays (test_growth_deepcheck_ios); the flags arrive through
    # a delegating init, as GrowthSectionCard's `isDegraded` does.
    original = _block(sheet, "init(card: DeepDiveMetricCard, growthData: GrowthSectionData) {")
    assert "initialSelection(minimum: Self.minimumPoints)" in original
    assert re.search(r"init\(card: DeepDiveMetricCard, growthData: GrowthSectionData, "
                     r"fallbackCurrency: String\?,\s*lostData: Bool, peerLost: Bool\) \{", sheet)
    init = _flat(_block(sheet, "init(card: DeepDiveMetricCard, growthData: GrowthSectionData, "
                               "fallbackCurrency: String?,"))
    assert init == ("{ self.init(card: card, growthData: growthData) "
                    "self.fallbackCurrency = fallbackCurrency self.lostData = lostData "
                    "self.peerLost = peerLost }"), init
    assert f'static let lostDataNote: String = "{_LOST}"' in sheet
    assert f'static let peerLostNote: String = "{_PEER_LOST}"' in sheet


def test_rptfin3_gi1_gi4_the_growth_sheet_draws_its_notes():
    sheet = _block(_code(_SHEET), "struct GrowthChartSheet: View {")
    body = _block(sheet, "var body: some View {")
    _in_order(body, "header", "if lostData { reportNote(Self.lostDataNote) }",
              "if showsPeriodToggle { periodToggle }", "GrowthChartView(dataPoints: series, peerWord: peerWord)",
              "legendAndDelta", "chartNotes")
    notes = _flat(_block(sheet, "private var chartNotes: some View {"))
    assert "let currency: String? = growthData.currencyCaption(fallbackCurrency: fallbackCurrency)" in notes
    assert ("let sixMonths: Bool = growthData.hasSixMonthPeriods(for: selectedMetric, "
            "period: selectedPeriod)") in notes
    # Never under a drawn peer line (the tab's rule), over the series ON SCREEN.
    assert "let peerNote: Bool = peerLost && !showsPeerLine" in notes
    assert _flat(_block(sheet, "private var showsPeerLine: Bool {")) == \
        "{ series.contains { $0.sectorAverageYoY != nil } }"
    assert "if currency != nil || sixMonths || peerNote {" in notes
    _in_order(notes, "reportNote(currency)", "reportNote(GrowthSectionData.sixMonthPeriodsCaption)",
              "reportNote(Self.peerLostNote)")
    note = _block(sheet, "private func reportNote(_ text: String) -> some View {")
    assert ".font(AppTypography.caption)" in note and ".foregroundColor(AppColors.textMuted)" in note
    # The comparison lines' block stays the comparison lines (test_growth_deepcheck_ios pins it).
    legend = _block(sheet, "private var legendAndDelta: some View {")
    assert "reportNote" not in legend and "chartNotes" not in legend


def test_rptfin3_the_profitability_sheet_draws_its_notes():
    sheet = _block(_code(_PP_SHEET), "struct ProfitabilityChartSheet: View {")
    assert sheet.count("private let lostData: Bool") == 1 and sheet.count("private let peerLost: Bool") == 1
    assert re.search(r"init\(card: DeepDiveMetricCard, marginSeries: \[ProfitabilityMetricSeries\],\s*"
                     r"lostData: Bool = false, peerLost: Bool = false\) \{", sheet), \
        "the flags default to false, so every existing call still compiles"
    init = _block(sheet, "init(card: DeepDiveMetricCard, marginSeries: [ProfitabilityMetricSeries],")
    assert "self.lostData = lostData" in init and "self.peerLost = peerLost" in init
    body = _block(sheet, "var body: some View {")
    _in_order(body, "header", "if lostData { reportNote(GrowthChartSheet.lostDataNote) }",
              "if showsPeriodToggle { periodToggle }", "ProfitabilityChartView(", "legendAndDelta",
              "if showsROEBasisNote { roeBasisNote }",
              "if showsPeerLostNote { reportNote(GrowthChartSheet.peerLostNote) }")
    gate = _flat(_block(sheet, "private var showsPeerLostNote: Bool {"))
    assert gate == "{ peerLost && !current.contains(where: { $0.sector != nil }) }", gate
    note = _block(sheet, "private func reportNote(_ text: String) -> some View {")
    assert ".font(AppTypography.caption)" in note and ".foregroundColor(AppColors.textMuted)" in note
