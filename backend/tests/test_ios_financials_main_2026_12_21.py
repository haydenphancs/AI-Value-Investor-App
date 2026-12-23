"""Source-scan guards for the Financials-tab iOS fixes the main session applied itself
(2026-12-21): the needs the file-owned groups could not reach.

There is no XCTest target, so the Swift is pinned from Python (testing.md §3): comments are
stripped first, every assertion is brace-bound to the declaration it means, and each guard
was mutation-checked once (break the Swift in memory → the test fails).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_RB_MODELS = _IOS / "Models/RevenueBreakdownModels.swift"


def _strip_comments(src: str) -> str:
    """Drop // and /* */ comments, leaving string literals (and the // inside them) intact."""
    out, i, n = [], 0, len(src)
    while i < n:
        ch = src[i]
        if src.startswith('"""', i):
            j = src.find('"""', i + 3)
            j = n if j < 0 else j + 3
            out.append(src[i:j])
            i = j
        elif ch == '"':
            j = i + 1
            while j < n and src[j] != '"' and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            out.append(src[i:j + 1])
            i = j + 1
        elif src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _code(path: Path) -> str:
    return _strip_comments(path.read_text(encoding="utf-8"))


def _body(src: str, signature: str) -> str:
    """The brace-matched body of the FIRST declaration matching `signature` (a regex)."""
    m = re.search(signature, src)
    assert m, f"declaration not found: {signature}"
    start = src.index("{", m.end() - 1 if src[m.end() - 1] == "{" else m.end())
    depth = 0
    for k in range(start, len(src)):
        if src[k] == "{":
            depth += 1
        elif src[k] == "}":
            depth -= 1
            if depth == 0:
                return src[start:k + 1]
    raise AssertionError(f"unbalanced braces after {signature}")


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", s)


# ── RB-IOS-1: the legend's share of revenue is never clamped at ±999% ─────────────────


def _cost_item(src: str) -> str:
    return _body(src, r"struct\s+CostItem\b[^{]*\{")


def test_a_cost_share_is_never_clamped():
    body = _body(_cost_item(_code(_RB_MODELS)), r"func\s+percentage\s*\(\s*of\s+total\s*:\s*Double\s*\)\s*->\s*Double\s*\{")
    assert "guard total > 0 else { return .nan }" in body, "a share of no revenue must stay NaN (→ \"—\")"
    assert "999" not in body and "min(max(" not in body, "the ±999% clamp printed a false figure"
    assert re.search(r"return\s*\(\s*value\s*/\s*total\s*\)\s*\*\s*100", body), body


def test_the_net_result_share_is_never_clamped():
    body = _body(_code(_RB_MODELS), r"func\s+netProfitPercentage\s*\(\s*\)\s*->\s*Double\s*\{")
    assert "guard revenueBasis > 0 else { return .nan }" in body
    assert "999" not in body and "min(max(" not in body, "JOBY's −1,741% read as −999%"
    assert re.search(r"return\s*\(\s*netProfit\s*/\s*revenueBasis\s*\)\s*\*\s*100", body), body


def test_a_share_of_a_thousand_percent_or_more_prints_compact():
    body = _squash(_body(_code(_RB_MODELS), r"enum\s+PercentShare\s*\{"))
    compact = "ifmagnitude>=1000{returnCompactNumberFormat.percentString(pct)}"
    plain = 'returnString(format:"%.0f%%",pct)'
    assert compact in body, body
    assert body.index(compact) < body.index(plain), "the compact tier must run before the plain one"
    # The sub-1% tiers stay first and unchanged (pinned elsewhere too).
    assert body.index('String(format:"%.1f%%",pct)') < body.index(compact)


# A port of PercentShare.string + CompactNumberFormat.percentString, for the values the
# finding names. Kept away from tier boundaries (a value just under 1,000k% is another
# finding's rounding case), so it states only what this fix changed.
def _scaled(v: float) -> str:
    if v >= 10:
        return f"{v:.0f}"
    one = round(v * 10) / 10
    return f"{one:.0f}" if one == round(one) else f"{one:.1f}"


def _percent_string(value: float) -> str:
    mag, sign = abs(value), ("-" if value < 0 else "")
    if mag >= 1_000_000:
        return sign + _scaled(mag / 1_000_000) + "M%"
    if mag >= 1_000:
        return sign + _scaled(mag / 1_000) + "k%"
    return f"{int(round(value))}%"


def _share(pct: float) -> str:
    if pct != pct or pct in (float("inf"), float("-inf")):
        return "—"
    mag = abs(pct)
    if mag < 0.05:
        return "0%" if mag == 0 else ("<-0.1%" if pct < 0 else "<0.1%")
    if mag < 1:
        return f"{pct:.1f}%"
    if mag >= 1000:
        return _percent_string(pct)
    return f"{pct:.0f}%"


@pytest.mark.parametrize("pct,expected", [
    (704.0 / 53.38 * 100, "1.3k%"),      # JOBY FY2025 operating expense
    (-929.3 / 53.38 * 100, "-1.7k%"),    # JOBY FY2025 net loss
    (999.4, "999%"),                     # below 1,000%: unchanged
    (1000.0, "1k%"),
    (-1e8, "-100M%"),
    (0.03, "<0.1%"),
    (0.5, "0.5%"),
    (0.0, "0%"),
    (float("nan"), "—"),
])
def test_the_ported_share_reads_the_true_figure(pct, expected):
    assert _share(pct) == expected


# ── RB-IOS-6: ten distinct segment colours, three of them new registered tokens ──────────

import itertools  # noqa: E402
import math  # noqa: E402

_REPO = _IOS / "Core/Repositories/StockRepository.swift"
_THEME = _IOS / "Theme/AppTheme.swift"
_NEW_SEGMENT_TOKENS = ("segmentBrown", "segmentIndigo", "segmentPlum")
# Every surface a segment colour is drawn on: the page, the card, the inset card.
_SURFACES = {"light": ("F4F5F8", "FFFFFF", "EDF0F5"), "dark": ("171B26", "1E2330", "252B3B")}


def _theme_hex(theme: str, token: str) -> tuple[str, str]:
    m = re.search(rf'static let {token} = Color\(lightHex: "([0-9A-F]{{6}})", darkHex: "([0-9A-F]{{6}})"', theme)
    assert m, f"AppColors.{token} is not a plain adaptive token"
    return m.group(1), m.group(2)


def _palette() -> list[tuple[str, str, str]]:
    """(name, light hex, dark hex) for every rotation entry, in order."""
    mapper = _body(_code(_REPO), r"func\s+toDisplayModel\s*\(\s*\)\s*->\s*RevenueBreakdownData\s*\{")
    m = re.search(r"let colorPalette: \[Color\] = \[(.*?)\]\s*\n", mapper, re.S)
    assert m, "the segment palette literal is gone — re-derive"
    theme = _code(_THEME)
    out = []
    for entry in (e.strip() for e in m.group(1).split("\n")):
        entry = entry.rstrip(",").strip()
        if not entry:
            continue
        inline = re.fullmatch(r'Color\(lightHex: "([0-9A-F]{6})", darkHex: "([0-9A-F]{6})"\)', entry)
        token = re.fullmatch(r"AppColors\.(\w+)", entry)
        assert inline or token, f"unexpected palette entry: {entry}"
        out.append((entry, *inline.groups()) if inline else (entry, *_theme_hex(theme, token.group(1))))
    return out


def _lin(c: int) -> float:
    c /= 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _rgb(h: str) -> tuple[int, int, int]:
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _luminance(h: str) -> float:
    r, g, b = (_lin(x) for x in _rgb(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _lab(h: str) -> tuple[float, float, float]:
    r, g, b = (_lin(x) for x in _rgb(h))
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883
    f = lambda t: t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116  # noqa: E731
    return 116 * f(y) - 16, 500 * (f(x) - f(y)), 200 * (f(y) - f(z))


def test_the_palette_holds_ten_colours_ending_in_the_three_new_tokens():
    names = [p[0] for p in _palette()]
    assert len(names) == 10, names
    assert names[-3:] == [f"AppColors.{t}" for t in _NEW_SEGMENT_TOKENS], names
    assert len(set(names)) == len(names), "a colour appears twice in the rotation"
    for reserved in ("growthSectorGray", "textSecondary", "gain", "loss", "gainGraphic", "lossGraphic"):
        assert f"AppColors.{reserved}" not in names, f"{reserved} is reserved (catch-all grey / profit / loss)"


def test_every_segment_colour_is_distinct_and_clears_3_to_1_on_every_surface():
    palette = _palette()
    for mode, k in (("light", 1), ("dark", 2)):
        for p in palette:
            worst = min(_contrast(p[k], s) for s in _SURFACES[mode])
            assert worst >= 3.0, f"{p[0]} {mode} {p[k]}: {worst:.2f}:1 < 3:1"
        for a, b in itertools.combinations(palette, 2):
            d = math.dist(_lab(a[k]), _lab(b[k]))
            assert d >= 15, f"{a[0]} vs {b[0]} ({mode}): ΔE {d:.1f} — two segments read as one colour"


def test_the_tenth_colour_is_never_a_second_blue():
    """Review 2026-12-21: a navy tenth colour read as the first slot's blue in dark mode (ΔE
    20.5, 1.41:1), so the 1st and 10th legend dots looked alike. The tenth now sits ≥ 25 ΔE from
    every other segment colour in BOTH modes, and well away from profit green / loss red."""
    palette = _palette()
    tenth = palette[9]
    theme = _code(_THEME)
    for mode, k in (("light", 1), ("dark", 2)):
        for other in palette[:9]:
            d = math.dist(_lab(tenth[k]), _lab(other[k]))
            assert d >= 25, f"{tenth[0]} vs {other[0]} ({mode}): ΔE {d:.1f}"
        for reserved in ("gain", "loss", "gainGraphic", "lossGraphic"):
            hexes = _theme_hex(theme, reserved)
            d = math.dist(_lab(tenth[k]), _lab(hexes[k - 1]))
            assert d >= 50, f"{tenth[0]} reads as {reserved} ({mode}): ΔE {d:.1f}"


def test_the_new_tokens_are_registered_as_graphic_in_both_lists():
    theme = _code(_THEME)
    inventory = _body(theme, r"struct\s+TokenInventory\s*\{")
    for t in _NEW_SEGMENT_TOKENS:
        assert f"let {t} = AppColors.{t}" in inventory, f"{t} missing from TokenInventory"
        assert re.search(rf'TokenSpec\("{t}", {t}, \.graphic, on: \["background", "cardBackground"\]\)', theme), (
            f"{t} missing from auditManifest as a graphic token")


# ── SOC-IOS-1: the report's capital-allocation chart prints the filer's currency ─────────

_MINI = _IOS / "Views/Molecules/CapitalAllocationMiniChart.swift"
_TOGGLE = _IOS / "Views/Atoms/SignalOfConfidenceViewToggle.swift"
_INSIDER = _IOS / "Views/Organisms/ReportInsiderSection.swift"


def test_the_toggle_names_the_currency_it_is_given():
    toggle = _body(_code(_TOGGLE), r"struct\s+SignalOfConfidenceViewToggle\s*:\s*View\s*\{")
    assert "var currency: String? = nil" in toggle, "a defaulted parameter keeps every caller compiling"
    # 2026-12-22: and whether the amounts are in two currencies ("Capital", no symbol).
    assert "Text(viewType.title(currency: currency, mixed: currencyMixed))" in toggle
    assert "Text(viewType.rawValue)" not in toggle, "the raw value says \"Capital ($)\" over TWD amounts"


def test_the_mini_chart_formats_every_amount_in_the_reporting_currency():
    chart = _body(_code(_MINI), r"struct\s+CapitalAllocationMiniChart\s*:\s*View\s*\{")
    assert "var reportingCurrency: String? = nil" in chart
    money = _body(chart, r"private\s+func\s+formatMoney\s*\(\s*_\s+millions\s*:\s*Double\s*\)\s*->\s*String\s*\{")
    # 2026-12-22: `mixed:` — amounts in two currencies print no symbol.
    assert re.search(r"SignalOfConfidenceFormat\.money\(millions: millions, currency: reportingCurrency,"
                     r"\s*mixed: currencyMixed\)", money)
    assert re.search(r"SignalOfConfidenceViewToggle\([^)]*currency:\s*reportingCurrency,"
                     r"\s*currencyMixed:\s*currencyMixed\s*\)", chart, re.S), (
        "the toggle must be told the currency")
    # Every amount goes through formatMoney: no "$" format string and no bare money(millions:) call.
    assert 'String(format: "$' not in chart
    assert not re.search(r"SignalOfConfidenceFormat\.money\(millions:\s*[^,)]+\)", chart)


def test_the_report_passes_its_reporting_currency_to_the_mini_chart():
    insider = _code(_INSIDER)
    call = re.search(r"CapitalAllocationMiniChart\((.*?)\n\s*\)", insider, re.S)
    assert call, "the mini chart call is gone — re-derive"
    assert re.search(r"reportingCurrency:\s*ca\.reportingCurrency", call.group(1)), call.group(1)


# ── RPTFIN-3 / GROWTH-I-1: the report's sheets are told what their frozen chart lost ──────

_FUND = _IOS / "Views/Organisms/ReportFundamentalsSection.swift"
_REPORT_VIEW = _IOS / "Views/Screens/TickerReportView.swift"
_GROWTH_SHEET = _IOS / "Views/Molecules/GrowthChartSheet.swift"
_RPTFIN3_VARS = ("growthChartLostData", "growthChartPeerLost", "profitPowerLostData", "profitPowerPeerLost")


def test_the_fundamentals_section_takes_the_frozen_flags_and_passes_them_on():
    section = _body(_code(_FUND), r"struct\s+ReportFundamentalsSection\s*:\s*View\s*\{")
    for v in _RPTFIN3_VARS:
        assert f"var {v}: Bool = false" in section, f"{v}: a defaulted var keeps legacy callers compiling"
    assert "var growthCurrencyFallback: String? = nil" in section
    sq = _squash(section)
    assert ("GrowthChartSheet(card:card,growthData:growthData,fallbackCurrency:growthCurrencyFallback,"
            "lostData:growthChartLostData,peerLost:growthChartPeerLost)") in sq
    assert ("ProfitabilityChartSheet(card:card,marginSeries:profitabilityData,"
            "lostData:profitPowerLostData,peerLost:profitPowerPeerLost)") in sq
    assert "GrowthChartSheet(card:card,growthData:growthData)" not in sq, "the two-argument call drops the notes"


def test_the_report_view_hands_the_section_its_report_flags():
    view = _code(_REPORT_VIEW)
    call = re.search(r"ReportFundamentalsSection\((.*?)\n\s*\)", view, re.S)
    assert call, "the fundamentals call is gone — re-derive"
    args = _squash(call.group(1))
    for v in _RPTFIN3_VARS:
        assert f"{v}:report.{v}" in args, f"{v} is not passed from the report"
    assert "growthCurrencyFallback:report.revenueEngine.reportingCurrency" in args


# ── GROWTH-I-6: the report sheet's spread never prints a negative zero ───────────────────

def test_the_sheet_spread_collapses_a_negative_zero():
    body = _body(_code(_GROWTH_SHEET),
                 r"private\s+func\s+deltaText\s*\(\s*name:\s*String,\s*company:\s*Double,\s*sector:\s*Double,"
                 r"\s*peer:\s*String\s*\)\s*->\s*String\s*\{")
    assert 'String(format: "%+.1f", company - sector)' in body
    assert re.search(r'let spread: String = formatted == "-0\.0" \? "\+0\.0" : formatted', body), body


# ── SOC-IOS-1: the Financials tab's card names the filer's currency too ──────────────────

_SOC_CARD = _IOS / "Views/Organisms/SignalOfConfidenceSectionCard.swift"
_SOC_CHART = _IOS / "Views/Molecules/SignalOfConfidenceChartView.swift"


def _soc_card_body() -> str:
    card = _body(_code(_SOC_CARD), r"struct\s+SignalOfConfidenceSectionCard\s*:\s*View\s*\{")
    return _body(card, r"var\s+body\s*:\s*some\s+View\s*\{")


def test_the_financials_card_names_the_reporting_currency_on_its_toggle_and_chart():
    """Review 2026-12-21: TSM (TWD) read "Capital ($)" and "$130B" on the Financials tab while
    the report's mini chart read "TWD 130B". Labelled, never converted."""
    sq = _squash(_soc_card_body())
    assert ("SignalOfConfidenceViewToggle(selectedView:Binding(get:{selectedView},set:{selectedView=$0}),"
            "currency:signalData.reportingCurrency,currencyMixed:signalData.currencyMixed)") in sq
    chart = sq[sq.index("SignalOfConfidenceChartView("):]
    chart = chart[: chart.index(".padding")]
    assert "reportingCurrency:signalData.reportingCurrency" in chart, "the chart's amounts print \"$\""


# ── PP-IOS-2 build warning: the label step handed to the snap is nonisolated ─────────────

_PP_CHART = _IOS / "Views/Molecules/ProfitPowerChartView.swift"


def test_the_label_step_handed_to_the_snap_is_nonisolated():
    """A main-actor `labelStep` passed as the snap's `step:` function warned at all three call
    sites (the app target builds with 0 warnings; Swift 6 mode makes it an error)."""
    code = _code(_PP_CHART)
    assert "private nonisolated static func labelStep(_ magnitude: Double) -> Double {" in code
    assert code.count("step: Self.labelStep") == 3


# ── FIN-X-1 race: a kept real split replaces a live segment-outage card ─────────────────

_VM = _IOS / "ViewModels/TickerDetailViewModel.swift"


def test_a_kept_split_replaces_a_live_segment_outage_card():
    """Review 2026-12-21 (plausible race): the outage answer can land before the snapshot is
    read; its one-bar card never lands the part, so the kept split must still paint over it."""
    paint = _body(_code(_VM), r"private\s+func\s+paintSnapshot\s*\(\s*_\s+snapshot\s*:\s*TickerDetailSnapshot\s*\)\s*\{")
    assert ("ifletp=snapshot.revenueBreakdown,revenueBreakdownData==nil||"
            "revenueBreakdownData?.segmentsUnavailable==true,isOpen(.revenueBreakdown),") in _squash(paint)


# ── FIN-STATE-2: only what is BUILT from an unchecked buyback figure is withheld ──────────

_DIV = _IOS / "Views/Molecules/DividendInfoCard.swift"


def test_only_the_buyback_figures_read_the_unchecked_flag():
    """Review 2026-12-21: the card dashed a dividend payer's checked dividend rows when only the
    buyback check failed. Dividend rows read the yield flag alone; the total yield, the buyback
    yield and a yield-graded status also need a checked figure; "Diluting" still shows."""
    code = _code(_DIV)
    div = _body(code, r"struct\s+DividendInfoCard\s*:\s*View\s*\{")
    bb = _body(code, r"struct\s+BuybackOnlyInfoCard\s*:\s*View\s*\{")
    for card, status in ((div, "dividendInfo.buybackStatus"), (bb, "buybackStatus")):
        assert "var buybacksChecked: Bool = true" in card
        assert "private var buybackFiguresKnown: Bool { yieldsKnown && buybacksChecked }" in card
        assert card.count("buybacksChecked") == 2, "the flag is read outside buybackFiguresKnown"
        assert f"private var buybackStatusKnown: Bool {{ buybackFiguresKnown || {status}.isDiluting }}" in card
    assert 'value: buybackFiguresKnown ? String(format: "%.1f%%", total) : "—"' in div, "Total Yield"
    for row in ('guard yieldsKnown else { return "—" }',
                'yieldsKnown ? dividendInfo.formattedYield : "—"',
                'yieldsKnown ? dividendInfo.status.rawValue : "—"'):
        assert row in div, f"a dividend row reads the buyback flag: {row}"
    assert div.count("buybackFiguresKnown") == 3, "declared, the status and the total yield only"
    assert 'guard buybackFiguresKnown else { return "—" }' in bb, "the buyback yield"


def test_an_unchecked_buyback_figure_is_never_drawn_as_a_buyback():
    """INTC's "$617M of buybacks" (tax withholding) drew as a buyback bar and cell under a note
    saying the figure was withheld. Unchecked: zero-height bars in place (never filtered), "—"
    cells, and the figure never sizes the axis."""
    chart = _body(_code(_SOC_CHART), r"struct\s+SignalOfConfidenceChartView\s*:\s*View\s*\{")
    assert "var buybacksUnchecked: Bool = false" in chart
    shown = _body(chart, r"private\s+func\s+shownBuyback\s*\(\s*_\s+point\s*:\s*SignalOfConfidenceDataPoint\s*\)"
                         r"\s*->\s*Double\s*\{")
    assert _squash(shown) == _squash(
        "{ guard !buybacksUnchecked else { return 0 } "
        "return viewType == .yield ? point.buybackYield : point.buybackAmount }"
    ), shown
    totals = _body(chart, r"private\s+var\s+barTotals\s*:\s*\[Double\]\s*\{")
    assert "$0.dividendYield + shownBuyback($0)" in totals and "$0.dividendAmount + shownBuyback($0)" in totals
    assert "buybackYield" not in totals and "buybackAmount" not in totals, "the unchecked figure sizes the axis"
    assert 'y: .value("Buybacks", shownBuyback(dataPoint))' in chart
    labels = _body(chart, r"private\s+var\s+buybackLabels\s*:\s*some\s+View\s*\{")
    assert "Text(dataPoint.cashFlowReported && !buybacksUnchecked" in labels
    # The card hands the chart its flag (and the note says the figures are withheld).
    body = _soc_card_body()
    sq = _squash(body)
    chart_call = sq[sq.index("SignalOfConfidenceChartView("):]
    assert "buybacksUnchecked:buybacksUnchecked" in chart_call[: chart_call.index(".padding")]
    note = _body(_code(_SOC_CARD), r"private\s+var\s+buybacksUncheckedNote\s*:\s*some\s+View\s*\{")
    assert "so they're withheld (—) until they can be." in note


def test_a_bar_whose_cell_prints_a_dash_is_hidden_from_voiceover():
    """Review 2026-12-22: Swift Charts reads a mark's PLOTTED value to VoiceOver, so a bar drawn
    at a stand-in 0 (an unchecked buyback, a quarter with no cash-flow figures, a 0.0 yield
    placeholder) was read out as "0" while its cell printed "—". Each series hides exactly the
    bars whose cell prints "—"; every other bar keeps Swift Charts' own reading."""
    chart = _body(_code(_SOC_CHART), r"struct\s+SignalOfConfidenceChartView\s*:\s*View\s*\{")
    div = _body(chart, r"private\s+func\s+dividendWithheld\s*\(\s*_\s+point\s*:\s*SignalOfConfidenceDataPoint\s*\)"
                       r"\s*->\s*Bool\s*\{")
    assert _squash(div) == _squash("{ !point.cashFlowReported || yieldsUnknownInView }"), div
    bb = _body(chart, r"private\s+func\s+buybackWithheld\s*\(\s*_\s+point\s*:\s*SignalOfConfidenceDataPoint\s*\)"
                      r"\s*->\s*Bool\s*\{")
    assert _squash(bb) == _squash("{ dividendWithheld(point) || buybacksUnchecked }"), bb
    sq = _squash(chart)
    for series, gate in (("Dividends", "dividendWithheld"), ("Buybacks", "buybackWithheld")):
        # The LAST modifier on that series' mark, inside its ForEach.
        tail = f'.position(by:.value("Type","{series}")).accessibilityHidden({gate}(dataPoint))}}'
        assert sq.count(tail) == 1, f"the {series} bar is read to VoiceOver at its stand-in 0"
    # The cells the two gates mirror ("—" exactly where a gate is true).
    assert "private var yieldsUnknownInView: Bool { viewType == .yield && !yieldsKnown }" in chart
    assert "Text(dataPoint.cashFlowReported?" in _squash(
        _body(chart, r"private\s+var\s+dividendLabels\s*:\s*some\s+View\s*\{"))
    assert "Text(dataPoint.cashFlowReported&&!buybacksUnchecked?" in _squash(
        _body(chart, r"private\s+var\s+buybackLabels\s*:\s*some\s+View\s*\{"))
