"""VoiceOver and Audio Graphs read a chart's REAL numbers (2026-12-31).

Ten charts draw a mark at a number that is not its value: a % line rescaled onto the bars' axis,
days to cover squeezed into the shares scale, a bar lifted to a visible minimum, an outlier pinned
to the plot's edge. Swift Charts reads the PLOTTED number out loud, so the short-selling chart said
"Days to cover 82.9" beside a dot at 2.7.

`.accessibilityLabel` / `.accessibilityValue` on the marks do not repair it: they are spoken only for
a mark that is alone in its column, and are dropped without a warning as soon as a second one shares
it (measured on iOS 26.5 and macOS 27.2). So each chart hands its real numbers to
`.chartSpeaks(...)` (`Views/Modifiers/ChartSpokenValues.swift`), pinned here chart by chart:

* the modifier sits on the Chart itself, BEFORE `.chartOverlay` (attached after it, the texts in the
  overlay are no longer read);
* its list holds the real values in the format the chart prints them in, and never the height a mark
  is drawn at;
* a missing value is left out: never "0", never "—".

Two more were silent in another way and use the same words: the price line above the Smart Money bars,
drawn over counted days ("0 to 25"), and the hand-drawn yearly forecast chart, whose EPS is only a dot
on a line and was heard only after a tap.

Comment-stripped, brace-bound, each check broken once by hand (`.claude/rules/testing.md` §3).
"""
from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass

import pytest

_VIEWS = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios" / "Views"


# ── Reading the Swift ─────────────────────────────────────────────────────────────────────────

def _code(rel: str) -> str:
    path = _VIEWS / rel
    assert path.exists(), f"{rel} moved: update this guard, do not delete it"
    src = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
    return "\n".join(re.sub(r"//.*$", "", line) for line in src.splitlines())


def _flat(src: str) -> str:
    return " ".join(src.split())


def _span(src: str, start: int) -> int:
    """The index just past the bracket that closes the one at `start`."""
    pairs = {"(": ")", "{": "}", "[": "]"}
    opened, closed = src[start], pairs[src[start]]
    depth = 0
    for i in range(start, len(src)):
        depth += (src[i] == opened) - (src[i] == closed)
        if depth == 0:
            return i + 1
    raise AssertionError(f"unbalanced {opened!r}")


def _decl(src: str, prefix: str) -> str:
    """The brace block of the ONE declaration that starts with `prefix`."""
    assert src.count(prefix) == 1, f"{prefix!r} found {src.count(prefix)} times"
    start = src.index("{", src.index(prefix))
    return src[start:_span(src, start)]


def _chart_modifiers(src: str) -> list[tuple[str, str]]:
    """(name, whole call) of every modifier attached to the Chart itself, in order."""
    charts = list(re.finditer(r"\bChart\s*(?:\([^(){}]*\)\s*)?\{", src))
    assert len(charts) == 1, f"{len(charts)} charts in one declaration"
    i = _span(src, charts[0].end() - 1)
    out: list[tuple[str, str]] = []
    while link := re.compile(r"\s*\.(\w+)\s*").match(src, i):
        start, i = i, link.end()
        if src[i] == "(":
            i = _span(src, i)
        if closure := re.compile(r"\s*\{").match(src, i):
            i = _span(src, closure.end() - 1)
        out.append((link.group(1), _flat(src[start:i])))
    return out


# ── The ten charts ────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class _Chart:
    path: str
    view: str                  # the view's declaration
    draws: str                 # the declaration in it that builds the Chart
    speaks: str                # the exact modifier on that Chart
    says: str                  # the declaration of the list it reads out
    figures: tuple[str, ...]   # the list's entries: the real value and how it is printed
    drawn: tuple[str, ...]     # what only places a mark: still in the view, never in the list
    printed: tuple[str, ...]   # where the chart prints the same numbers in the same format


_CASH = ('{ viewType == .yield ? String(format: "%.2f%%", value) : ', "(value) }")

_CHARTS = {
    "growth": _Chart(
        path="Molecules/GrowthChartView.swift",
        view="struct GrowthChartView: View",
        draws="private func chartArea(barsWidth: CGFloat) -> some View",
        speaks='.chartSpeaks(spokenPeriods, scale: "Value", format: formatLargeNumber)',
        says="private var spokenPeriods: [SpokenPeriod]",
        figures=(
            '.onScale("Value", point.value, formatLargeNumber)',
            '.rescaled("YoY", point.yoyChangePercent, fmtYoY)',
            r'.rescaled("\(peerWord) Average (YoY)", point.sectorAverageYoY, fmtYoY)',
        ),
        drawn=("normalizeYoY(",),
        printed=(
            "Text(formatLargeNumber(dataPoint.value))",
            'Text(dataPoint.yoyChangePercent.map { fmtYoY($0) } ?? "—")',
            'Text(dataPoint.sectorAverageYoY.map { fmtYoY($0) } ?? "—")',
        ),
    ),
    "capital_allocation": _Chart(
        path="Molecules/CapitalAllocationMiniChart.swift",
        view="struct CapitalAllocationMiniChart: View",
        draws="private var chart: some View",
        speaks='.chartSpeaks(spokenQuarters, scale: viewType == .yield ? "Yield" : "Capital", format: cashText)',
        says="private var spokenQuarters: [SpokenPeriod]",
        figures=(
            '.onScale("Dividends", viewType == .yield ? cash?.dividendYield : cash?.dividendAmount, cashText)',
            '.onScale("Buybacks", viewType == .yield ? cash?.buybackYield : cash?.buybackAmount, cashText)',
            '.rescaled("Shares Outstanding", dp.sharesOutstanding, formatShares)',
        ),
        drawn=("normalizeShares(",),
        printed=(
            # A cell the popup prints as "—" is not said.
            "let cash: SignalOfConfidenceDataPoint? = popupPoint(dp).cashFlowReported ? dp : nil",
            _CASH[0] + "formatMoney" + _CASH[1],
            'viewType == .yield ? String(format: "%.2f%%", dp.dividendYield) : formatMoney(dp.dividendAmount)',
            'viewType == .yield ? String(format: "%.2f%%", dp.buybackYield) : formatMoney(dp.buybackAmount)',
            'dp.sharesOutstanding.map(formatShares) ?? "—"',
        ),
    ),
    "signal_of_confidence": _Chart(
        path="Molecules/SignalOfConfidenceChartView.swift",
        view="struct SignalOfConfidenceChartView: View",
        draws="private var chartContent: some View",
        speaks='.chartSpeaks(spokenQuarters, scale: viewType == .yield ? "Yield" : "Capital", format: cashText)',
        says="private var spokenQuarters: [SpokenPeriod]",
        figures=(
            '.onScale("Dividends", dividendWithheld(point) ? nil : dividend, cashText)',
            '.onScale("Buybacks", buybackWithheld(point) ? nil : shownBuyback(point), cashText)',
            '.rescaled("Shares Outstanding", point.sharesOutstanding, formatSharesValue)',
        ),
        drawn=("normalizeShares(",),
        printed=(
            "let dividend: Double = viewType == .yield ? point.dividendYield : point.dividendAmount",
            _CASH[0] + "formatLargeNumber" + _CASH[1],
            '? String(format: "%.2f%%", dataPoint.dividendYield) : formatLargeNumber(dataPoint.dividendAmount)',
            '? String(format: "%.2f%%", dataPoint.buybackYield) : formatLargeNumber(dataPoint.buybackAmount)',
            'Text(dataPoint.sharesOutstanding.map(formatSharesValue) ?? "—")',
        ),
    ),
    "short_interest": _Chart(
        path="Organisms/ReportHiddenMarketSignalsSection.swift",
        view="private struct ShortInterestTrendChart: View",
        draws="var body: some View",
        speaks=".chartSpeaks(spokenDates(withDays: hasDTC), scale: shortName, format: shortText)",
        says="private func spokenDates(withDays: Bool) -> [SpokenPeriod]",
        figures=(
            ".onScale(shortName, point.sharesM, shortText)",
            '.rescaled("Days to cover", withDays ? point.dtc : nil) { String(format: "%.1f", $0) }',
        ),
        drawn=("dtcToY(",),
        printed=(
            # Two bars a month share one "12/26": the full date is said, in the parser's own zone.
            "SpokenPeriod(Self.spokenDate.string(from: point.date), [",
            'f.dateFormat = "MMM d, yyyy" f.locale = Locale(identifier: "en_US_POSIX") '
            'f.timeZone = TimeZone(identifier: "UTC")',
            'private var shortName: String { pctPerM != nil ? "Short float" : "Short interest" }',
            'if let k = pctPerM { return String(format: "%.1f%%", sharesM * k) }',
            'if let k = pctPerM { return String(format: "%.1f%%", m * k) }',
            'Text(String(format: "%.1f", yToDtc(m)))',
        ),
    ),
    "forecast": _Chart(
        path="Molecules/ReportForecastChart.swift",
        view="struct ReportForecastChart: View",
        draws="var body: some View",
        speaks='.chartSpeaks(spokenYears, scale: "Revenue", format: revenueText)',
        says="private var spokenYears: [SpokenPeriod]",
        # The server sends 0 (and prints "$0") for a year with no estimate.
        figures=(
            '.onScale("Revenue", year.revenue == 0 ? nil : year.revenue) { _ in year.revenueLabel }',
            '.rescaled("EPS", year.eps == 0 ? nil : year.eps) { _ in year.epsLabel }',
        ),
        drawn=("epsScaleFactor",),
        printed=("Text(projection.revenueLabel)", "Text(projection.epsLabel)"),
    ),
    "smart_money_flow": _Chart(
        path="Molecules/SmartMoneyFlowChart.swift",
        view="struct SmartMoneyFlowChart: View",
        draws="private var volumeChart: some View",
        speaks='.chartSpeaks(spokenMonths, scale: "Volume", format: spokenVolume)',
        says="private var spokenMonths: [SpokenPeriod]",
        figures=(
            ".onScale(buyName, isQuiet || point.buyVolume > 0 ? point.buyVolume : nil, spokenVolume)",
            ".onScale(sellName, isQuiet || point.sellVolume > 0 ? point.sellVolume : nil, spokenVolume)",
        ),
        drawn=("displayVolume(",),
        printed=(
            "let isQuiet: Bool = point.buyVolume <= 0 && point.sellVolume <= 0",
            # 82 shares were printed "0.1K".
            '{ let whole: Double = (millions * 1_000_000).rounded() return whole < 1_000 '
            '? volumeUnitPrefix + String(format: "%.0f", whole) : formatVolumeLabel(millions) }',
            r'Text("\(formatVolumeLabel(value))\(arrow)")',
        ),
    ),
    "metric_history_line": _Chart(
        path="Molecules/MetricHistoryLineChart.swift",
        view="struct MetricHistoryLineChart: View",
        draws="private func chartArea(plotWidth: CGFloat) -> some View",
        speaks='.chartSpeaks(spokenPeriods, scale: "Value", format: fmtAxis)',
        says="private var spokenPeriods: [SpokenPeriod]",
        figures=(
            '.onScale("Company", row.company, fmtValue)',
            r'.onScale("\(peerWord) Average", row.sector, fmtValue)',
        ),
        drawn=("clamped(",),
        printed=(
            'Text(r.company.map { fmtValue($0) } ?? "—")',
            'Text(r.sector.map { fmtValue($0) } ?? "—")',
        ),
    ),
    "metric_history": _Chart(
        path="Molecules/MetricHistoryChart.swift",
        view="struct MetricHistoryChart: View",
        draws="private func plot(width: CGFloat) -> some View",
        speaks='.chartSpeaks(spokenPeriods, scale: "Value", format: format)',
        says="private var spokenPeriods: [SpokenPeriod]",
        figures=(
            '.onScale("Company", point.value, format)',
            r'.onScale("\(peerWord) Average", peer, format)',
        ),
        drawn=("clamped(",),
        printed=(
            "let peer: Double? = sectorValued.first { $0.period == point.period }?.value",
            "Text(format(v))",
        ),
    ),
    "profitability": _Chart(
        path="Molecules/ProfitabilityChartView.swift",
        view="struct ProfitabilityChartView: View",
        draws="private func chartArea(plotWidth: CGFloat) -> some View",
        speaks='.chartSpeaks(spokenPeriods, scale: "Percent", format: fmtPctAxis)',
        says="private var spokenPeriods: [SpokenPeriod]",
        figures=(
            '.onScale("Company", point.company, fmtPct)',
            r'.onScale("\(peerWord) Average", point.sector, fmtPct)',
        ),
        drawn=("ChartDomain.clamp(", ".edgeValue"),
        printed=(
            'Text(p.company.map { fmtPct($0) } ?? "—")',
            'Text(p.sector.map { fmtPct($0) } ?? "—")',
        ),
    ),
    "profit_power": _Chart(
        path="Molecules/ProfitPowerChartView.swift",
        view="struct ProfitPowerChartView: View",
        draws="private func chartArea(contentWidth: CGFloat) -> some View",
        speaks='.chartSpeaks(spokenPeriods, scale: "Margin") { CompactNumberFormat.percentString($0) }',
        says="private var spokenPeriods: [SpokenPeriod]",
        figures=(
            '.onScale("Gross Margin", point.grossMargin, text)',
            '.onScale("Operating Margin", point.operatingMargin, text)',
            '.onScale("FCF Margin", point.fcfMargin, text)',
            '.onScale("Net Margin", point.netMargin, text)',
            r'.onScale("\(peerWord) Average Net Margin", point.sectorAverageNetMargin, text)',
        ),
        drawn=(".drawn", ".edgeValue"),
        printed=(
            "ChartDomain.isOffScale(margin, in: domain) ? CompactNumberFormat.percentString(margin) "
            ': String(format: "%.1f%%", margin)',
            "Text(CompactNumberFormat.percentString(marker.actual))",
        ),
    ),
}


@pytest.mark.parametrize("name", _CHARTS)
def test_the_chart_says_its_real_numbers(name: str):
    chart = _CHARTS[name]
    view = _decl(_code(chart.path), chart.view)

    modifiers = _chart_modifiers(_decl(view, chart.draws))
    names = [modifier for modifier, _ in modifiers]
    assert names.count("chartSpeaks") == 1, f"the Chart must carry one .chartSpeaks: {names}"
    at = names.index("chartSpeaks")
    assert modifiers[at][1] == chart.speaks
    assert "chartOverlay" not in names[:at], "attached after the overlay, its texts are no longer read"

    said = _flat(_decl(view, chart.says))
    for figure in chart.figures:
        assert figure in said, f"no longer said: {figure}\n{said}"
    assert said.count(".onScale(") + said.count(".rescaled(") == len(chart.figures), said
    assert "?? 0" not in said, "a missing value would be read out as 0"

    flat = _flat(view)
    for word in chart.drawn:
        assert word in flat, f"{word} is gone from the chart: update this guard"
        assert word not in said, f"{word} places a mark, it is not the number"
    for text in chart.printed:
        assert text in flat, f"the chart no longer prints it this way: {text}"


# ── Whose average, whose bars: the caller's own words ─────────────────────────────────────────

@pytest.mark.parametrize("path,call,legend", [
    ("Organisms/GrowthSectionCard.swift",
     "GrowthChartView(dataPoints: currentDataPoints, "
     "peerWord: growthData.peerWord(for: displayedMetric, period: displayedPeriod))",
     "peerWord: growthData.peerWord(for: displayedMetric, period: displayedPeriod),"),
    ("Molecules/GrowthChartSheet.swift",
     "GrowthChartView(dataPoints: series, peerWord: peerWord)", r'Text("\(peerWord) Average")'),
    ("Molecules/FundamentalsHistorySheet.swift",
     "thresholds: MetricThresholdZones.forHistoryKey(m.historyKey), peerWord: peerWord(m) )",
     r'Text("\(peerWord(m)) Average")'),
    ("Molecules/FundamentalsHistorySheet.swift",
     "MetricHistoryChart(points: points(m), unit: m.historyUnit, sector: sectorPoints(m), "
     "peerWord: peerWord(m))", r'Text("\(peerWord(m)) Average")'),
    ("Molecules/ProfitabilityChartSheet.swift",
     "ProfitabilityChartView(points: current, higherIsBetter: card.starRating > 0 ? true : nil, "
     "peerWord: peerWord)", r'Text("\(peerWord) Average")'),
    ("Organisms/SmartMoneySection.swift",
     "isDollarDenominated: selectedTab == .congress, buyName: barLabels.buy, sellName: barLabels.sell )",
     "SmartMoneyFlowLegend(buyLabel: barLabels.buy, sellLabel: barLabels.sell)"),
])
def test_the_chart_is_told_the_words_of_its_legend(path: str, call: str, legend: str):
    flat = _flat(_code(path))
    assert call in flat
    assert legend in flat, "the legend changed its word: the spoken one must change with it"


def test_the_flow_charts_default_words_are_the_reports_legend():
    init = _flat(_code("Molecules/SmartMoneyFlowChart.swift"))
    assert 'buyName: String = "Bought", sellName: String = "Sold" ) {' in init
    assert "self.buyName = buyName self.sellName = sellName" in init
    report = _flat(_code("Molecules/ReportInsiderActivityTable.swift"))
    assert "buyName:" not in report
    assert 'SmartMoneyFlowLegend(buyLabel: "Bought", sellLabel: "Sold")' in report


# ── The price line above the Smart Money bars ─────────────────────────────────────────────────

_FLOW = ("Molecules/SmartMoneyFlowChart.swift", "struct SmartMoneyFlowChart: View")


@pytest.mark.parametrize("line", ["dailyPriceChart", "monthlyPriceChart"])
def test_the_price_line_does_not_say_counted_days(line: str):
    view = _decl(_code(_FLOW[0]), _FLOW[1])
    said = [call for name, call in _chart_modifiers(_decl(view, f"private var {line}: some View"))
            if name == "chartSpeaks"]
    assert said == ['.chartSpeaks(spokenCloses, scale: "Price", format: formatPriceValue)']


def _stops(days: list[str], quarterly: bool) -> list[str]:
    """Port of `spokenCloses`: the days VoiceOver stops at."""
    def bar(day: str) -> str:
        return f"{day[:4]}-Q{(int(day[5:7]) + 2) // 3}" if quarterly else day[:7]
    return [day for i, day in enumerate(days) if i == len(days) - 1 or bar(day) != bar(days[i + 1])]


def test_a_stop_on_the_price_line_is_the_last_close_of_its_bar_and_says_its_date():
    view = _decl(_code(_FLOW[0]), _FLOW[1])
    # The lines the port copies.
    assert _flat(_decl(view, "private var spokenCloses: [SpokenPeriod]")) == (
        "{ guard useDailyPrices else { "
        "return priceData.map { spokenClose(spokenMonth($0.month), $0.price) } } "
        "return dailyPrices.indices "
        ".filter { $0 == dailyPrices.count - 1 || barPeriod(at: $0) != barPeriod(at: $0 + 1) } "
        ".map { spokenClose(ProfileDateFormat.display(dailyPrices[$0].date), dailyPrices[$0].price) } }")
    assert _flat(_decl(view, "private func barPeriod(at index: Int) -> String")) == (
        "{ let date: String = dailyPrices[index].date "
        "guard isQuarterly, let month = Int(date.dropFirst(5).prefix(2)) "
        "else { return String(date.prefix(7)) } "
        r'return "\(date.prefix(4))-Q\((month + 2) / 3)" }')
    assert _flat(_decl(view, "private func spokenClose(")) == (
        '{ SpokenPeriod(day, [.onScale("Price", price, formatPriceValue)]) }')
    assert "Text(formatPriceValue(doubleValue))" in _flat(view), "the axis prints prices another way"

    days = ["2025-12-31", "2026-01-02", "2026-01-30", "2026-02-02", "2026-03-31", "2026-04-01", "2026-04-02"]
    assert _stops(days, quarterly=False) == [
        "2025-12-31", "2026-01-30", "2026-02-02", "2026-03-31", "2026-04-02"]
    assert _stops(days, quarterly=True) == ["2025-12-31", "2026-03-31", "2026-04-02"]
    assert [_stops([f"2026-{m:02d}-15", "2027-01-15"], quarterly=True)[0][5:7] for m in range(1, 13)] == [
        f"{m:02d}" for m in range(1, 13)], "a day of the last quarter falls out"


# ── The yearly forecast chart: drawn by hand ──────────────────────────────────────────────────

def test_the_forecast_chart_says_revenue_and_eps_of_every_year():
    view = _decl(_code("Molecules/EarningsTimelineChart.swift"), "struct EarningsTimelineChart: View")
    said = _flat(_decl(view, "private var spokenYears: [SpokenPeriod]"))
    for part in (
        # A forecast's only sign on the screen is its lighter bar.
        'let fiscal: String = isOffCalendarFiscalYear ? "FY" : ""',
        r'return points.map { pt in SpokenPeriod("\(fiscal)\(pt.year)\(pt.isForecast ? " forecast" : "")", [',
        '.onScale("Revenue", pt.revenueLabel == "N/A" ? nil : pt.revenue) { _ in '
        '[pt.revenueLabel, pt.revenueYoYText].compactMap { $0 }.joined(separator: ", ") }',
        '.rescaled(epsSeriesLabel, pt.hasEPS ? pt.eps : nil) { _ in '
        '[pt.epsLabel, pt.epsYoYText].compactMap { $0 }.joined(separator: ", ") }',
    ):
        assert part in said, f"no longer said: {part}\n{said}"
    assert said.count(".onScale(") + said.count(".rescaled(") == 2, said

    flat = _flat(view)
    assert 'var hasEPS: Bool { epsLabel != "N/A" }' in flat
    body = _flat(_decl(view, "var body: some View"))
    # One stop over each column: the bars stand in equal columns between the two side pads.
    assert body.count("SpokenColumns(periods: spokenYears) .padding(.horizontal, sidePad)") == 1
    assert "let plotWidth = geo.size.width - sidePad * 2" in body
    assert "let centerX: (Int) -> CGFloat = { i in sidePad + (CGFloat(i) + 0.5) * colW }" in body
    # The texts a stop repeats are silent; the number box of a tapped year is still read.
    for text in ("Text(pt.revenueLabel)", "Text(pt.revenueYoYText ?? \" \")"):
        assert text in body
    assert ".position(x: centerX(i), y: labelCenterY) .accessibilityHidden(true)" in body
    assert (".position(x: centerX(i), y: plotBottom + labelStripHeight / 2) "
            ".accessibilityHidden(true)") in body
    assert flat.count(".accessibilityHidden(") == 2
    popup = _flat(_decl(view, "private func inspectPopup("))
    assert "value: pt.revenueLabel" in popup and "value: pt.epsLabel" in popup


# ── The shared modifier ───────────────────────────────────────────────────────────────────────

_MODIFIER = "Modifiers/ChartSpokenValues.swift"


def test_a_figure_without_a_number_is_not_said():
    src = _code(_MODIFIER)
    figure = _decl(src, "struct SpokenFigure")
    for factory, plotted in (("static func onScale(", "plotted: value)"),
                             ("static func rescaled(", "plotted: nil)")):
        body = _flat(_decl(figure, factory))
        assert body.startswith("{ guard let value, value.isFinite else { return nil } "), body
        assert "text: format(value)" in body and plotted in body, body
    assert "self.figures = figures.compactMap { $0 }" in _flat(_decl(src, "struct SpokenPeriod"))


def test_the_modifier_replaces_the_stops_and_the_audio_graph():
    src = _code(_MODIFIER)
    modifier = _decl(src, "private struct ChartSpokenValues: ViewModifier")
    body = _flat(_decl(modifier, "func body(content: Content) -> some View"))
    assert ".accessibilityChildren { SpokenColumns(periods: periods).padding(axisRoom) }" in body
    assert (".accessibilityChartDescriptor(SpokenAudioGraph("
            "periods: periods, scale: scale, format: format))") in body
    columns = _flat(_decl(src, "struct SpokenColumns: View"))
    # A period with nothing to say keeps its column and is no stop of its own.
    assert "if period.figures.isEmpty { Color.clear } else {" in columns
    assert ".accessibilityLabel(period.name)" in columns
    assert r'.accessibilityValue( period.figures.map { "\($0.name) \($0.text)" }.joined(separator: ", ") )' \
        in columns


def test_the_audio_graph_follows_a_toggle():
    graph = _decl(_code(_MODIFIER), "private struct SpokenAudioGraph: AXChartDescriptorRepresentable")
    assert "guard let value = figure.plotted else { continue }" in _flat(
        _decl(graph, "func makeChartDescriptor() -> AXChartDescriptor"))
    update = _flat(_decl(graph, "func updateChartDescriptor(_ descriptor: AXChartDescriptor)"))
    for part in ("xAxis", "yAxis", "series"):
        assert f"descriptor.{part} = current.{part}" in update


# ── Any other chart ───────────────────────────────────────────────────────────────────────────

# A number a mark may be drawn at as it is: a value, its mirror below zero, or a choice of two.
_REAL = re.compile(r"-?(?:Double\([\w.]+\)|[\w.]+(?: == \.\w+ \? [\w.]+ : [\w.]+)?)")
# Names that say "where it is drawn": a clamped, pinned or rescaled number.
_PLACED = re.compile(r"\.(?:drawn|edgeValue|pinned|lower|upper)\b")


def _mark_heights(src: str) -> list[str]:
    out: list[str] = []
    for mark in re.finditer(r"\b(?:Line|Point|Bar|Area|Rectangle)Mark\(", src):
        call = src[mark.start():_span(src, mark.end() - 1)]
        for value in re.finditer(r"\by(?:Start|End)?: \.value\(", call):
            args = call[value.end() - 1:_span(call, value.end() - 1)][1:-1]
            out.append(_flat(args.split(",", 1)[1]))
    return out


def test_every_chart_drawn_off_its_real_numbers_speaks():
    moved: dict[str, list[str]] = {}
    for path in sorted(_VIEWS.rglob("*.swift")):
        rel = path.relative_to(_VIEWS).as_posix()
        src = _code(rel)
        if "import Charts" not in src:
            continue
        heights = [y for y in _mark_heights(src) if not _REAL.fullmatch(y) or _PLACED.search(y)]
        if heights:
            moved[rel] = heights
    known = {chart.path for chart in _CHARTS.values()}
    assert known <= set(moved), f"the sweep no longer sees {known - set(moved)}"
    silent = {rel: ys for rel, ys in moved.items() if ".chartSpeaks(" not in _code(rel)}
    assert not silent, f"drawn at a number that is not the value, and read out as it: {silent}"
