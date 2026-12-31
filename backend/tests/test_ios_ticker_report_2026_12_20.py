"""iOS ticker report: the 2026-12-20 fix pass.

There is no XCTest target, so each fix is pinned twice:

* a source guard: comments stripped, the declaration brace-bounded, and every guard killed by
  at least one mutation of the real source (`MUTATIONS`, in memory, never on disk);
* a Python port of the Swift arithmetic for the outliers. The guards pin the Swift lines the
  ports copy, so a port cannot drift from the app in silence.
"""

from __future__ import annotations

import math
import pathlib
import re
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

import pytest

_IOS = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"

_FILES = {
    "vm": "ViewModels/TickerReportViewModel.swift",
    "list": "ViewModels/ResearchViewModel.swift",
    "detail_vm": "ViewModels/TickerDetailViewModel.swift",
    "view": "Views/Screens/TickerReportView.swift",
    "header": "Views/Molecules/ReportHeaderBar.swift",
    "stale": "Views/Atoms/StaleDataBanner.swift",
    "sheet": "Views/Molecules/FundamentalsHistorySheet.swift",
    "band": "Views/Molecules/DirectionalBandSegments.swift",
    "domain": "Core/Utilities/ChartDomain.swift",
    "metric_chart": "Views/Molecules/MetricHistoryLineChart.swift",
    "profit_chart": "Views/Molecules/ProfitabilityChartView.swift",
    "profit_sheet": "Views/Molecules/ProfitabilityChartSheet.swift",
    "models": "Models/TickerReportModels.swift",
    "dto": "Models/TickerReportResponse.swift",
    "soc_models": "Models/SignalOfConfidenceModels.swift",
    "soc_dto": "Core/Repositories/StockRepository.swift",
    "soc_cards": "Views/Molecules/DividendInfoCard.swift",
    "soc_chart": "Views/Molecules/SignalOfConfidenceChartView.swift",
    "soc_section": "Views/Organisms/SignalOfConfidenceSectionCard.swift",
    "mini": "Views/Molecules/CapitalAllocationMiniChart.swift",
    "insider": "Views/Organisms/ReportInsiderSection.swift",
    "hidden": "Views/Organisms/ReportHiddenMarketSignalsSection.swift",
    "consensus": "Views/Molecules/ReportConsensusBar.swift",
    "flow": "Views/Molecules/SmartMoneyFlowChart.swift",
}


# ── helpers ──────────────────────────────────────────────────────────────────


def _strip(src: str) -> str:
    """Drop `//` and nested `/* */` comments; string literals stay as they are."""
    out, i, depth, in_str = [], 0, 0, False
    while i < len(src):
        two = src[i:i + 2]
        if depth:
            if two == "/*":
                depth, i = depth + 1, i + 2
            elif two == "*/":
                depth, i = depth - 1, i + 2
            else:
                i += 1
            continue
        c = src[i]
        if in_str:
            if c == "\\":
                out.append(src[i:i + 2])
                i += 2
                continue
            in_str = c not in '"\n'
            out.append(c)
            i += 1
            continue
        if two == "//":
            while i < len(src) and src[i] != "\n":
                i += 1
            continue
        if two == "/*":
            depth, i = 1, i + 2
            continue
        in_str = c == '"'
        out.append(c)
        i += 1
    return "".join(out)


def _block(src: str, header: str) -> str:
    """The brace-bounded body of the declaration that starts with `header`."""
    at = src.find(header)
    assert at != -1, f"{header!r} not found"
    start = src.index("{", at + len(header) - (1 if header.endswith("{") else 0))
    depth = 0
    for i in range(start, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[start + 1:i]
    raise AssertionError(f"{header!r} is not closed")


def _sources() -> dict[str, str]:
    return {k: _strip((_IOS / p).read_text(encoding="utf-8")) for k, p in _FILES.items()}


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def test_the_helpers_are_not_vacuous():
    src = 'let a = "// not a comment" // gone\n/* x /* y */ z */struct S { func f() { if t { u() } } var g = 1 }'
    code = _strip(src)
    assert "// not a comment" in code and "gone" not in code and "z" not in code
    assert _block(code, "func f()").strip() == "if t { u() }"
    with pytest.raises(AssertionError, match="not found"):
        _block(code, "func h()")
    assert all(len(s) > 300 for s in _sources().values())


# ── guards (each named by the finding it pins) ───────────────────────────────


def g_list_tap_never_bills(s):
    """endpoints#0 / ios-screen#0"""
    body = _block(s["vm"], "init(report: AnalysisReport)")
    assert re.findall(r"self\.allowPaidOnOpen = (\w+)", body) == ["false"], "a list tap can bill"


def g_deleted_report_leaves_the_list(s):
    """endpoints#0: the list hears about a confirmed delete, and only a confirmed one."""
    delete = _block(s["vm"], "func deleteReport()")
    ok, failed = delete.split("catch", 1)
    assert ok.index("try await") < ok.index("name: .caydexReportDeleted"), "announced before the server said so"
    assert "caydexReportDeleted" not in failed, "a failed delete hides a live report"
    assert "forName: .caydexReportDeleted" in s["list"], "nobody listens"
    heard = s["list"][s["list"].index("forName: .caydexReportDeleted"):][:400]
    assert "self?.adoptDeletedReport(reportId)" in heard, "the list hears the delete and does nothing"
    adopt = _block(s["list"], "func adoptDeletedReport(_ reportId: String)")
    assert "dismissedReportIds.insert(reportId)" in adopt, "an older list answer brings the card back"
    assert "reports.removeAll { $0.backendId == reportId }" in adopt, "the dead card stays"
    assert "await" not in adopt and "apiClient" not in adopt, "adopting a delete must not call the server"


def g_failed_delete_speaks(s):
    """endpoints#1 / ios-screen#2"""
    failed = _block(s["vm"], "func deleteReport()").split("catch", 1)[1]
    assert 'AppActions.shared.reportMutationFailure(error, action: "delete this report")' in failed, "silent delete"
    assert "self.error =" not in failed, "that message is drawn under the report and never seen"
    assert re.search(r"if canDelete \{\s*Divider\(\)\s*Button\(role: \.destructive", s["header"]), "Delete always shown"
    assert "canDelete: viewModel.canDelete" in s["view"], "the screen does not pass canDelete"


def g_replaced_report_drops_its_id(s):
    """ios-screen#1"""
    assert re.search(r"private var reportId: String\?", s["vm"]), "reportId is constant again"
    paid = s["vm"][s["vm"].index("endpoint: .getTickerReport("):]
    assert "self.reportId = nil" in paid[:paid.index("} catch {")], "the replaced report's id survives"
    button = _block(s["view"], "private var unavailableView: some View")
    assert re.search(
        r"if let target = viewModel\.savedRunTarget \{\s*appState\.pendingResearchRerun = ResearchRerunRequest\(",
        button), "the paid report is not saved to the Reports list"
    assert "ownerId: AppActions.shared.currentAccountId" in button, "the run carries no account stamp"
    assert re.search(r"if !allowPaidGeneration \{ if self\.reportData != nil \{ self\.transientError = ", _flat(s["vm"])), \
        "refreshing a report just bought offers to sell it again"
    target = _block(s["vm"], "var savedRunTarget: (ticker: String, personaKey: String)?")
    assert "let personaKey = routePersona" in target, "a saved run borrows the default analyst"


def g_refresh_alert_runs_again(s):
    """ios#0 (round 2): the alert's priced button saves the report and keeps the analyst on screen."""
    v = s["view"]
    alert = v[v.index("isPresented: $viewModel.needsPaidRegeneration"):]
    alert = alert[:alert.index("} message:")]
    priced = _flat(_block(alert, 'Button("Regenerate · \\(AnalysisCost.standard.credits) credits")')).strip()
    assert priced == "handleRunAgain()", f"the alert buys another way: {priced}"
    run = _block(v, "private func handleRunAgain()")
    assert "guard let report = viewModel.reportData" in run, "a run with no report on screen"
    assert "personaKey: report.agent.personaKey" in run, "the route's analyst is bought, not the one on screen"


def g_credits_sheet_never_spends(s):
    """ios-screen#3"""
    assert re.search(r"isPresented: \$showBuyCreditsFromError, onDismiss: \{ viewModel\.resumeAfterCreditsSheet\(\) \}",
                     s["view"]), "closing the credits sheet changes nothing"
    assert s["view"].count("isPresented: $showBuyCreditsFromError") == 1, "two presenters for one flag"
    body = _block(s["vm"], "func resumeAfterCreditsSheet()")
    assert "needsPaidRegeneration = true" in body, "no priced button comes back"
    for spend in ("await", "Task", "_fetchReport", "regenerateForCredits", "allowPaid"):
        assert spend not in body, f"a sheet's dismissal reaches {spend}"


def g_cancelled_refresh_is_quiet(s):
    """ios-screen#4"""
    assert "await Task { await self._fetchReport(allowPaidGeneration: false) }.value" in _block(
        s["vm"], "func refresh()"), "a re-render cancels the refresh"
    assert "if appError.isCancellation, self.reportData != nil {" in s["vm"], "a cancelled refresh shows a blank banner"


def g_no_developer_copy(s):
    """ios-screen#5"""
    assert "backend is running" not in s["vm"], "developer copy on a user screen"
    copy = _block(s["vm"], "func userFriendlyError(_ error: Error)")
    assert "let message = AppError.from(apiError).message" in copy, "the message does not come from AppError"
    assert "message.isEmpty ?" in copy, "an empty message reaches the screen"


def g_refused_regeneration_is_named(s):
    """ios-screen#6"""
    banner = s["view"][s["view"].index("let isRegeneration: Bool = viewModel.transientErrorIsRegeneration"):][:2600]
    assert '"Couldn\'t regenerate" : "Couldn\'t refresh"' in banner, "wrong title"
    assert re.search(r"if viewModel\.transientErrorAction == \.upgrade \{\s*Button\(\"Get Credits\"\)", banner), "no way to buy"
    assert ".accessibilityElement(children: .contain)" in banner, "VoiceOver cannot reach the buttons"
    reset = _block(s["vm"], "func clearTransientError()")
    assert "transientErrorIsRegeneration = false" in reset and "transientErrorAction = .retry" in reset, "stale flags"


def g_age_uses_the_new_york_day(s):
    """ios-screen#7"""
    v = s["view"]
    assert "to = cal.startOfDay(for: Self.newYorkToday())" in v, "the age counts from the UTC day"
    assert "cal.component(.year, from: Self.newYorkToday())" in v, "the year test uses the UTC day"
    fmt = v[v.index("private static let newYorkDayFormatter"):][:420]
    assert 'TimeZone(identifier: "America/New_York")' in fmt and 'dateFormat = "yyyy-MM-dd"' in fmt, "wrong zone"


def g_banner_names_a_real_control(s):
    """ios-screen#8"""
    assert "Use Run Again in the menu above" in s["stale"], "the banner names no control"
    assert "regenerate it before" not in s["stale"], "the banner names no control"
    assert '.accessibilityLabel("Report options")' in s["header"], "the menu has no name"
    assert '.accessibilityLabel("Go Back")' in s["header"], "the back button has no name"


def g_negative_ratio_is_never_good(s):
    """fundamentals#4 / ios-sections#1"""
    assert "if !hib && pair.company < 0 { return false }" in _block(s["sheet"], "func isCurrentlyGood("), \
        "a negative Debt/Equity reads green"
    band = _flat(_block(s["band"], "func directionalBandSegments("))
    assert "higherIsBetter ? d > 0 : (d < 0 && value >= 0)" in band, "the band is green under zero"
    assert "if !higherIsBetter && flipsSign(cL, cR)" in band, "the band is not split at zero"
    assert "let mid: Double = (a.t + b.t) / 2" in band, "the colour is not read inside the part"
    assert band.index("cuts.sort { $0.t < $1.t }") < band.index("zip(cuts, cuts.dropFirst())"), "port drift: cut order"


def g_roe_note(s):
    """fundamentals#7"""
    p = s["profit_sheet"]
    assert "selectedMetric == .roe && cardRow?.currentValue != nil" in _block(p, "var showsROEBasisNote: Bool"), \
        "the note shows where there is no trailing figure"
    assert re.search(r"legendAndDelta\s+if showsROEBasisNote \{ roeBasisNote \}", _block(p, "var body: some View")), \
        "the note is not on the sheet"
    note = _block(p, "var roeBasisNote: some View")
    assert "average equity over the last four quarters" in note and "end of each period" in note, "bases not named"
    assert "currentPrefix" not in note, "the note must not print a second 'Current'"


def g_axis_ticks_are_their_labels(s):
    """ios-sections#4"""
    for key in ("metric_chart", "profit_chart"):
        src = s[key]
        assert "ChartTickLabels(ticks: gridValues, domain: yDomain, height: chartHeight" in src, f"{key}: spread labels"
        assert "ChartDomain.snappedTicks(in: domain, plotHeight: Double(chartHeight))" in src, f"{key}: raw thirds"
        assert "ChartDomain.tickDecimals(for: yDomain)" in src, f"{key}: whole numbers on a small span"
    ticks = _flat(_block(s["domain"], "static func snappedTicks("))
    assert "let units: Double = value / size * (1 + 1e-12)" in ticks, "port drift: nudge"
    assert "candidates.append(Swift.min(snap(hi, .towardZero), hi))" in ticks, "port drift: top tick"
    assert "candidates.append(Swift.max(snap(lo, .towardZero), lo))" in ticks, "port drift: bottom tick"
    for third in ("2 * hi / 3", "hi / 3", "lo / 3", "2 * lo / 3"):
        assert f"candidates.append(snap({third}, .toNearestOrAwayFromZero))" in ticks, f"port drift: {third}"
    assert "domain.contains(0) ? [0] : []" in ticks, "the baseline has no tick"
    assert "abs(kept - candidate) / span * plotHeight >= minGap" in ticks, "labels can overlap"
    assert "where candidate.isFinite && domain.contains(candidate)" in ticks, "a tick outside the plot"
    assert "if span < 1 { return 2 } return span < 6 ? 1 : 0" in _flat(
        _block(s["domain"], "static func tickDecimals(")), "port drift: decimals"


def g_share_count_sign(s):
    """ios-contract#5"""
    f = s["soc_models"]
    assert "let rounded: Double = (pct * 10).rounded() / 10" in _block(
        f, "static func roundedShareCountChange("), "port drift: rounding"
    body = _block(f, "static func shareCountChange(")
    assert 'guard pct.isFinite else { return "—" }' in body, "NaN reaches the screen"
    assert 'rounded == 0 ? "0.0%" : String(format: "%+.1f%%", rounded)' in body, "-0.0%"
    assert "var shareCountChangeText: String { SignalOfConfidenceFormat.shareCountChange(shareCountChange) }" in \
        s["models"], "the report has its own sign rule"
    assert "SignalOfConfidenceFormat.shareCountChange(shareCountChange)" in _block(
        s["soc_cards"], "var formattedShareCountChange: String"), "the Financials card has its own sign rule"
    assert "roundedShareCountChange(shareCountChange)" in _block(
        s["soc_cards"], "var shareCountChangeColor: Color"), "a 0.0% is coloured"
    assert "roundedShareCountChange(shareCountChange) == 0" in _block(
        f, "var shareCountDescription: String"), "'decrease by 0.0%' reaches Cay AI"


def g_short_change_sign(s):
    """ios-contract#5"""
    body = _flat(_block(s["hidden"], "func shortMetrics("))
    assert "if let ch = s.change3m, ch.isFinite {" in body, "a non-finite change prints"
    assert "let rounded: Double = ch.rounded()" in body, "port drift: rounding"
    assert 'rounded == 0 ? "0%" : String(format: "%+.0f%%", rounded)' in body, "-0%"
    assert "rounded > 0 ? AppColors.bearish : rounded < 0 ? AppColors.bullish : AppColors.textSecondary" in body, \
        "a flat short interest is coloured"


def g_suppressed_quarter_is_unknown(s):
    """ios-sections#5"""
    body = _flat(_block(s["consensus"], "func flowQuarterPopup("))
    assert 'bar.hasActivity ? Self.formatNetShares(net) : "Net flow not available"' in body, "an unknown net reads Flat"
    assert "!bar.hasActivity || net == 0 ? AppColors.textMuted : net > 0 ? HoldersColors.buyVolume" in body, \
        "a flat or unknown net is green"
    assert "added / " in body, "the holder counts are lost"


def g_volume_axis_prints_its_tick(s):
    """ios-sections#6"""
    body = _block(s["consensus"], "func formatVolumeAxis(")
    assert body.count("places: 2)") == 4 and "%.0f" not in body, "12.5M prints as 12M"
    trim = _flat(_block(s["domain"], "static func trimmedNumber("))
    assert 'while text.hasSuffix("0") { text.removeLast() }' in trim, "port drift: zeros"
    assert 'if text.contains(".")' in trim, "100 would print as 1"
    assert 'return text == "-0" ? "0" : text' in trim, "-0"


def g_owner_chip(s):
    """ios-sections#7"""
    body = _block(s["models"], "var percentOwnershipLabel: String?")
    assert "let pct = percentOwnership, pct >= 1, pct <= 100 else { return nil }" in body, "'0% owner'"
    assert "percentOwnershipLabel == nil" in _block(s["models"], "var ownershipPrimaryText: String"), \
        "the direct figure stays hidden"


def g_price_axis(s):
    """ios-sections#8"""
    body = _flat(_block(s["flow"], "func formatPriceValue("))
    for line in ("if value >= 100_000 {", "if value >= 10_000 {", "if whole >= 1_000 {",
                 "if value < 1_000, abs(value - whole) >= 0.005 { return String(format: \"$%.2f\", value) }",
                 'return "$" + whole.formatted(usStyle.precision(.fractionLength(0)))',
                 'return "$" + ChartDomain.trimmedNumber(value / 1000, places: 1) + "K"'):
        assert line in body, f"port drift: {line}"
    assert s["flow"].count("Text(formatPriceValue(doubleValue))") == 2, "a third price axis appeared"
    assert len(re.findall(r"Text\(formatPriceValue\(doubleValue\)\)\s*\.font\([^\n]*\n[^\n]*\n\s*"
                          r"\.lineLimit\(1\)\s*\.minimumScaleFactor\(0\.7\)", re.sub(r"\n\s*\n", "\n", s["flow"]))) == 2, \
        "a wide price wraps in the 40 pt column"


def g_volume_axis_on_one_line(s):
    """2026-12-31: the Congress tab's "$-200K" broke onto two lines, "$-200" above "K"."""
    body = _flat(_block(s["flow"], "func formatVolumeValue("))
    assert 'let p = (value < 0 ? "-" : "") + volumeUnitPrefix ' in body, "the minus stands after the dollar sign"
    assert re.findall(r'"\\\(p\)%\.\df[BMK]", (\w+)', body) == ["absValue"] * 4, "a second minus after the first"
    uniform = _flat(_block(s["flow"], "if uniformVolumeAxis {"))
    assert re.search(r"Text\(formatVolumeValue\(doubleValue\)\) \.font\(\.system\(size: 11\)\) \.foregroundStyle\([\w.]+\) "
                     r"\.lineLimit\(1\) \.minimumScaleFactor\(0\.7\) \.frame\(width: yAxisLabelWidth", uniform), \
        "a wide amount wraps in the 40 pt column"


def g_congress_unavailable(s):
    """insider#8 / ios-contract#3 / ios-sections#3"""
    dto = _block(s["dto"], "struct HiddenMarketSignalsDTO")
    assert "let congressUnavailable: Bool?" in dto, "a stored report without the key would not decode"
    assert 'case congressUnavailable = "congress_unavailable"' in dto, "wrong key"
    assert "congressUnavailable: hms.congressUnavailable == true" in s["dto"], "the flag is dropped in the mapping"
    empty = _flat(_block(s["hidden"], "func congressEmptyCard()"))
    assert ('data.congressUnavailable ? "Congressional trading data couldn\'t be loaded for this report."'
            ' : "No congressional trades in the last 12 months."') in empty, "a lost feed reads as no trades"
    card = _block(s["hidden"], "func congressCard(")
    assert "Congressional data may be incomplete." in _block(card, "if data.congressUnavailable"), \
        "half a feed reads as all of it"
    assert 'c.netDirection == "sell" ? AppColors.bearish : AppColors.textSecondary' in card, \
        "'balanced' carries a verdict colour"


def g_unknown_yields_in_the_report(s):
    """assemble#1 (report half)"""
    dto = _block(s["dto"], "struct CapitalAllocationDTO")
    assert "let yieldsKnown: Bool?" in dto and 'case yieldsKnown = "yields_known"' in dto, "not decoded"
    assert "yieldsKnown: c.yieldsKnown ?? true" in s["dto"], "a report without the key reads as unknown"
    model = _block(s["models"], "struct ReportCapitalAllocation")
    cell = _block(model, "var dividendYieldCellText: String")
    assert 'guard yieldsKnown, dividendYield.isFinite else { return "—" }' in cell, "an unknown yield reads None"
    assert 'guard yieldsKnown else { return "neutral" }' in _block(model, "var buybackSentiment: String"), "a verdict"
    assert "value: ca.dividendYieldCellText" in s["insider"], "the cell has its own rule"
    assert "yieldsKnown: ca.yieldsKnown" in s["insider"], "the chart is not told"
    point = _block(s["mini"], "func popupPoint(")
    assert "if yieldsUnknownInView { shown.cashFlowReported = false }" in point, "the popup prints 0.00%"
    assert "popup(popupPoint(dp))" in s["mini"], "the popup prints 0.00%"
    assert "if yieldsUnknownInView {" in _block(s["mini"], "var body: some View"), "the empty chart is not explained"


def g_unknown_yields_in_financials(s):
    """assemble#1 (the Financials tab reads the same service)"""
    dto = _block(s["soc_dto"], "struct SignalOfConfidenceSummaryDTO")
    assert "let yieldsKnown: Bool?" in dto and 'case yieldsKnown = "yields_known"' in dto, "not decoded"
    assert "summaryModel.yieldsKnown = summary.yieldsKnown ?? true" in s["soc_dto"], "the flag is dropped"
    assert s["soc_section"].count("yieldsKnown: signalData.summary.yieldsKnown") == 3, "a card is not told"
    cards = s["soc_cards"]
    assert "yieldsKnown ? dividendInfo.status.rawValue" in cards, "a fabricated Dividend Status"
    # Dilution is graded from the share count alone and stands; "N/A" decodes to `.low`, so the
    # test is for the diluting cases, never for "not low".
    assert "var isDiluting: Bool { self == .diluting || self == .dilutingMild }" in _block(
        s["soc_models"], "enum BuybackStatus: String"), "an N/A verdict shows as Low, or dilution is hidden"
    for card, status in (("DividendInfoCard", "dividendInfo.buybackStatus"), ("BuybackOnlyInfoCard", "buybackStatus")):
        body = _block(cards, f"struct {card}: View")
        # 2026-12-21 (FIN-STATE-2): a yield-graded status also needs a CHECKED buyback figure.
        assert "var buybackFiguresKnown: Bool { yieldsKnown && buybacksChecked }" in body, \
            f"{card}: a status graded from an unknown yield or an unchecked buyback figure"
        assert f"var buybackStatusKnown: Bool {{ buybackFiguresKnown || {status}.isDiluting }}" in body, \
            f"{card}: a dilution verdict is hidden, or a fabricated one shown"
        assert f'value: buybackStatusKnown ? {status}.rawValue : "—"' in body, f"{card}: a fabricated Buyback Status"
        assert f"valueColor: buybackStatusKnown ? {status}.color : AppColors.textSecondary" in body, f"{card}: colour"
    # The dividend yield (DividendInfoCard) and the buyback yield (BuybackOnlyInfoCard, which
    # also needs a checked buyback figure since 2026-12-21).
    assert cards.count('guard yieldsKnown else { return "—" }') == 1, "0.00% printed"
    assert cards.count('guard buybackFiguresKnown else { return "—" }') == 1, "0.00% printed"
    assert re.search(r"if yieldsUnknownInView \{\s*unknownYieldLabels", s["soc_chart"]), "0.00% printed per quarter"
    assert "guard yieldsKnown else" in _block(s["soc_models"], "var formattedSummary: String"), "0.0% told to Cay AI"
    ctx = _block(s["detail_vm"], "var signalOfConfidenceContext: String?")
    assert ctx.index("guard data.summary.yieldsKnown") < ctx.index('"Buyback Status:'), "a verdict told to Cay AI"
    unknown = _flat(_block(ctx, "guard data.summary.yieldsKnown else")).strip()
    assert unknown == ('if data.summary.buybackStatus.isDiluting { parts.append("Buyback Status: '
                       '\\(data.summary.buybackStatus.rawValue)") } return parts.joined(separator: " ")'), \
        "Cay AI misses the dilution, or is told a verdict graded from an unknown yield"
    assert ctx.count('"Buyback Status:') == 2 and "Dividend Status" not in unknown, "a verdict told to Cay AI"


_GUARDS = {n: f for n, f in list(globals().items()) if n.startswith("g_")}


@pytest.mark.parametrize("name", sorted(_GUARDS))
def test_guard_holds_on_the_real_source(name):
    _GUARDS[name](_sources())


# (guard, file, before, after): every edit reverts one fix.
MUTATIONS = [
    ("g_list_tap_never_bills", "vm", "self.allowPaidOnOpen = false", "self.allowPaidOnOpen = true"),
    ("g_deleted_report_leaves_the_list", "vm", "name: .caydexReportDeleted", "name: .other"),
    ("g_deleted_report_leaves_the_list", "list", "forName: .caydexReportDeleted", "forName: .other"),
    ("g_deleted_report_leaves_the_list", "list", "dismissedReportIds.insert(reportId)\n        reports", "reports"),
    ("g_deleted_report_leaves_the_list", "list", "self?.adoptDeletedReport(reportId)", "_ = self"),
    ("g_failed_delete_speaks", "vm", 'AppActions.shared.reportMutationFailure(error, action: "delete this report")',
     "self.error = self.userFriendlyError(error)"),
    ("g_failed_delete_speaks", "header", "if canDelete {", "if true {"),
    ("g_failed_delete_speaks", "view", "canDelete: viewModel.canDelete", "canDelete: true"),
    ("g_replaced_report_drops_its_id", "vm", "private var reportId: String?", "private let reportId: String?"),
    ("g_replaced_report_drops_its_id", "vm", "self.reportId = nil\n            self.isLoading = false", "self.isLoading = false"),
    ("g_replaced_report_drops_its_id", "view", "if let target = viewModel.savedRunTarget {", "if false {"),
    ("g_replaced_report_drops_its_id", "vm", "let personaKey = routePersona", "let personaKey = persona"),
    ("g_replaced_report_drops_its_id", "vm", "self.transientError = \"This report isn't saved",
     "self.needsPaidRegeneration = true; _ = \"This report isn't saved"),
    ("g_refresh_alert_runs_again", "view", "                        handleRunAgain()\n",
     "                        Task { await viewModel.regenerateForCredits() }\n"),
    ("g_refresh_alert_runs_again", "view", "personaKey: report.agent.personaKey", "personaKey: viewModel.persona"),
    ("g_credits_sheet_never_spends", "view", ", onDismiss: { viewModel.resumeAfterCreditsSheet() }", ""),
    ("g_credits_sheet_never_spends", "vm", "errorAction = .retry\n        needsPaidRegeneration = true",
     "errorAction = .retry\n        Task { await regenerateForCredits() }"),
    ("g_cancelled_refresh_is_quiet", "vm", "await Task { await self._fetchReport(allowPaidGeneration: false) }.value",
     "await _fetchReport(allowPaidGeneration: false)"),
    ("g_cancelled_refresh_is_quiet", "vm", "if appError.isCancellation, self.reportData != nil {", "if false {"),
    ("g_no_developer_copy", "vm", "let message = AppError.from(apiError).message",
     'let message = "make sure the backend is running"'),
    ("g_no_developer_copy", "vm", "message.isEmpty ?", "false ?"),
    ("g_refused_regeneration_is_named", "view", "if viewModel.transientErrorAction == .upgrade {", "if false {"),
    ("g_refused_regeneration_is_named", "vm", "transientErrorIsRegeneration = false\n    }", "}"),
    ("g_age_uses_the_new_york_day", "view", "to = cal.startOfDay(for: Self.newYorkToday())",
     "to = cal.startOfDay(for: Date())"),
    ("g_age_uses_the_new_york_day", "view", 'identifier: "America/New_York"', 'identifier: "UTC"'),
    ("g_banner_names_a_real_control", "stale", "Use Run Again in the menu above", "Regenerate it"),
    ("g_banner_names_a_real_control", "header", '.accessibilityLabel("Report options")', ""),
    ("g_negative_ratio_is_never_good", "sheet", "if !hib && pair.company < 0 { return false }", ""),
    ("g_negative_ratio_is_never_good", "band", "(d < 0 && value >= 0)", "d < 0"),
    ("g_negative_ratio_is_never_good", "band", "if !higherIsBetter && flipsSign(cL, cR)", "if false"),
    ("g_negative_ratio_is_never_good", "band", "cuts.sort { $0.t < $1.t }", ""),
    ("g_roe_note", "profit_sheet", "if showsROEBasisNote { roeBasisNote }", ""),
    ("g_roe_note", "profit_sheet", "selectedMetric == .roe && cardRow?.currentValue != nil", "selectedMetric == .roe"),
    ("g_axis_ticks_are_their_labels", "domain", "/ span * plotHeight >= minGap", "/ span * plotHeight >= 0"),
    ("g_axis_ticks_are_their_labels", "domain", "Swift.min(snap(hi, .towardZero), hi)", "Swift.min(snap(hi, .up), hi)"),
    ("g_axis_ticks_are_their_labels", "domain", "Swift.max(snap(lo, .towardZero), lo)", "Swift.max(snap(lo, .down), lo)"),
    ("g_axis_ticks_are_their_labels", "domain", "candidates.append(snap(hi / 3, .toNearestOrAwayFromZero))", ""),
    ("g_axis_ticks_are_their_labels", "domain", "domain.contains(0) ? [0] : []", "[]"),
    ("g_axis_ticks_are_their_labels", "profit_chart", "ChartDomain.snappedTicks(in: domain, plotHeight: Double(chartHeight))",
     "ChartDomain.gridValues(in: domain, count: 3)"),
    ("g_share_count_sign", "soc_models", 'rounded == 0 ? "0.0%" : ', ""),
    ("g_share_count_sign", "models", "SignalOfConfidenceFormat.shareCountChange(shareCountChange)",
     'String(format: "%+.1f%%", shareCountChange)'),
    ("g_share_count_sign", "soc_cards", "SignalOfConfidenceFormat.roundedShareCountChange(shareCountChange)",
     "shareCountChange"),
    ("g_share_count_sign", "soc_models", "roundedShareCountChange(shareCountChange) == 0", "shareCountChange.isNaN"),
    ("g_short_change_sign", "hidden", 'rounded == 0 ? "0%" : ', ""),
    ("g_short_change_sign", "hidden", "rounded < 0 ? AppColors.bullish : AppColors.textSecondary", "AppColors.bullish"),
    ("g_suppressed_quarter_is_unknown", "consensus",
     'bar.hasActivity ? Self.formatNetShares(net) : "Net flow not available"', "Self.formatNetShares(net)"),
    ("g_suppressed_quarter_is_unknown", "consensus", "!bar.hasActivity || net == 0 ?", "!bar.hasActivity ?"),
    ("g_volume_axis_prints_its_tick", "consensus", 'ChartDomain.trimmedNumber(millions, places: 2) + "M"',
     'String(format: "%.0fM", millions)'),
    ("g_volume_axis_prints_its_tick", "domain", 'if text.contains(".") {', "if true {"),
    ("g_owner_chip", "models", "pct >= 1, pct <= 100", "pct > 0"),
    ("g_price_axis", "flow", "if whole >= 1_000 {", "if false {"),
    ("g_price_axis", "flow", "if value < 1_000, abs(", "if value < 10, abs("),
    ("g_price_axis", "flow", 'return String(format: "$%.2f", value)', 'return String(format: "$%.0f", value)'),
    ("g_price_axis", "flow", 'return "$" + whole.formatted(usStyle.precision(.fractionLength(0)))',
     'return String(format: "$%.0fK", whole / 1000)'),
    ("g_price_axis", "flow", ".lineLimit(1)\n", "\n"),
    ("g_volume_axis_on_one_line", "flow", '(value < 0 ? "-" : "") + volumeUnitPrefix', "volumeUnitPrefix"),
    ("g_volume_axis_on_one_line", "flow", '%.0fK", absValue * 1000)', '%.0fK", value * 1000)'),
    ("g_volume_axis_on_one_line", "flow", ".lineLimit(1)\n", "\n"),
    ("g_volume_axis_on_one_line", "flow", ".minimumScaleFactor(0.7)\n", "\n"),
    ("g_congress_unavailable", "dto", "let congressUnavailable: Bool?", "let congressUnavailable: Bool"),
    ("g_congress_unavailable", "dto", '"congress_unavailable"', '"congressUnavailable"'),
    ("g_congress_unavailable", "dto", "hms.congressUnavailable == true", "false"),
    ("g_congress_unavailable", "hidden", "if data.congressUnavailable {", "if false {"),
    ("g_congress_unavailable", "hidden", "AppColors.bearish : AppColors.textSecondary\n",
     "AppColors.bearish : AppColors.neutral\n"),
    ("g_unknown_yields_in_the_report", "dto", "c.yieldsKnown ?? true", "c.yieldsKnown ?? false"),
    ("g_unknown_yields_in_the_report", "models", "guard yieldsKnown, dividendYield.isFinite else", "guard true else"),
    ("g_unknown_yields_in_the_report", "insider", "yieldsKnown: ca.yieldsKnown", ""),
    ("g_unknown_yields_in_the_report", "mini", "popup(popupPoint(dp))", "popup(dp)"),
    ("g_unknown_yields_in_financials", "soc_dto", "summary.yieldsKnown ?? true", "true"),
    ("g_unknown_yields_in_financials", "soc_cards", "yieldsKnown ? dividendInfo.status.rawValue",
     "true ? dividendInfo.status.rawValue"),
    ("g_unknown_yields_in_financials", "soc_cards", "{ buybackFiguresKnown || dividendInfo.buybackStatus.isDiluting }",
     "{ buybackFiguresKnown }"),
    ("g_unknown_yields_in_financials", "soc_cards", "{ buybackFiguresKnown || buybackStatus.isDiluting }", "{ true }"),
    ("g_unknown_yields_in_financials", "soc_cards", "guard buybackFiguresKnown else", "guard true else"),
    ("g_unknown_yields_in_financials", "soc_models", "self == .diluting || self == .dilutingMild", "self != .low"),
    ("g_unknown_yields_in_financials", "detail_vm", "if data.summary.buybackStatus.isDiluting {", "if true {"),
    ("g_unknown_yields_in_financials", "soc_chart", "if yieldsUnknownInView {", "if false {"),
    ("g_unknown_yields_in_financials", "detail_vm", "guard data.summary.yieldsKnown", "guard true"),
]


@pytest.mark.parametrize("guard,key,before,after", MUTATIONS, ids=[f"{i}-{m[0][2:]}" for i, m in enumerate(MUTATIONS)])
def test_every_guard_kills_its_mutation(guard, key, before, after):
    src = _sources()
    assert before in src[key], f"anchor not found in {key}: {before!r}"
    src[key] = src[key].replace(before, after)
    with pytest.raises((AssertionError, ValueError)):
        _GUARDS[guard](src)


def test_every_guard_has_a_mutation():
    assert {m[0] for m in MUTATIONS} == set(_GUARDS)


# ── ports ────────────────────────────────────────────────────────────────────


def _away(x: float) -> float:
    """Swift `.rounded()`: half away from zero."""
    if not math.isfinite(x):
        return x
    return math.copysign(math.floor(abs(x) + 0.5) if abs(x) < 2 ** 52 else abs(x), x)


def _band(company, sector, higher):
    """`directionalBandSegments`: [(x0, x1, good)]"""
    out = []
    flips = lambda l, r: (l > 0 > r) or (l < 0 < r)  # noqa: E731
    for i in range(min(len(company), len(sector)) - 1):
        cl, sl, cr, sr = company[i], sector[i], company[i + 1], sector[i + 1]
        if None in (cl, sl, cr, sr):
            continue
        dl, dr = cl - sl, cr - sr
        cuts = [(0.0, (sl, cl)), (1.0, (sr, cr))]
        if flips(dl, dr):
            t = dl / (dl - dr)
            y = cl + t * (cr - cl)
            cuts.append((t, (y, y)))
        if not higher and flips(cl, cr):
            t = cl / (cl - cr)
            cuts.append((t, (sl + t * (sr - sl), 0.0)))
        cuts.sort(key=lambda c: c[0])
        for a, b in zip(cuts, cuts[1:]):
            if not b[0] > a[0] or not any(abs(u - lo) > 0 for lo, u in (a[1], b[1])):
                continue
            mid = (a[0] + b[0]) / 2
            c, d = cl + mid * (cr - cl), dl + mid * (dr - dl)
            out.append((i + a[0], i + b[0], d > 0 if higher else (d < 0 and c >= 0)))
    return out


@pytest.mark.parametrize("company,sector,higher,expected", [
    # negative equity all along: never green
    ([-2.0, -1.0], [1.0, 1.0], False, [(0, 1, False)]),
    # falls through zero under the benchmark: green, then red from the zero crossing
    ([0.5, -0.5], [1.0, 1.0], False, [(0, 0.5, True), (0.5, 1, False)]),
    # crosses the benchmark AND zero in one span: red, green, red
    ([2.0, -2.0], [1.0, 1.0], False, [(0, 0.25, False), (0.25, 0.5, True), (0.5, 1, False)]),
    # both crossings at the same point (benchmark at zero)
    ([1.0, -1.0], [0.0, 0.0], False, [(0, 0.5, False), (0.5, 1, False)]),
    # exactly zero debt is the best reading, not a negative one
    ([0.0, 0.0], [1.0, 1.0], False, [(0, 1, True)]),
    # a negative MARGIN below its peer stays red, above it stays green
    ([-5.0, -5.0], [-9.0, -9.0], True, [(0, 1, True)]),
    ([-5.0, 5.0], [0.0, 0.0], True, [(0, 0.5, False), (0.5, 1, True)]),
    # gaps, one point, unequal lengths, coincident lines
    ([1.0, None, 1.0], [2.0, 2.0, 2.0], False, []),
    ([1.0], [2.0], False, []),
    ([], [], True, []),
    ([1.0, 1.0, 1.0], [2.0, 2.0], False, [(0, 1, True)]),
    ([1.0, 1.0], [1.0, 1.0], False, []),
])
def test_band_port(company, sector, higher, expected):
    got = _band(company, sector, higher)
    assert [(pytest.approx(a), pytest.approx(b), g) for a, b, g in got] == expected


@pytest.mark.parametrize("huge", [1e300, 1e-300])
def test_band_port_is_never_green_below_zero_at_any_magnitude(huge):
    for a, b, good in _band([huge, -huge], [2 * huge, 2 * huge], False):
        assert good is (b <= 0.5)


def _decimals(lo, hi):
    span = hi - lo
    return 2 if span < 1 else (1 if span < 6 else 0)


def _ticks(lo, hi, plot=220.0, gap=24.0, step=None):
    """`ChartDomain.snappedTicks`"""
    size = step or [1, 0.1, 0.01][_decimals(lo, hi)]
    span = hi - lo
    if not (math.isfinite(span) and span > 0 and plot > 0):
        return []

    def snap(v, toward_zero):
        units = v / size * (1 + 1e-12)
        return (math.trunc(units) if toward_zero else _away(units)) * size

    cand = []
    if hi > 0:
        cand.append(min(snap(hi, True), hi))
    if lo < 0:
        cand.append(max(snap(lo, True), lo))
    if hi > 0:
        cand += [snap(2 * hi / 3, False), snap(hi / 3, False)]
    if lo < 0:
        cand += [snap(lo / 3, False), snap(2 * lo / 3, False)]
    ticks = [0.0] if lo <= 0 <= hi else []
    for c in cand:
        if math.isfinite(c) and lo <= c <= hi and all(abs(k - c) / span * plot >= gap for k in ticks):
            ticks.append(c)
    return sorted(ticks, reverse=True)


@pytest.mark.parametrize("lo,hi", [
    (0, 0.5), (0, 1.15), (0, 0.04), (0, 3.3), (0, 47.3), (0, 999.4), (-0.4, 0.2), (-3.1, 64.0), (-1250.0, 80.0),
    (-64.0, 0.0), (-0.9, 0.0), (0, 1.0), (0, 5.999), (0, 6.0), (2.0, 9.0), (-9.0, -2.0), (0, 1e9), (-1e9, 1e-9),
])
def test_axis_labels_are_distinct_and_exact(lo, hi):
    ticks, d = _ticks(lo, hi), _decimals(lo, hi)
    labels = [f"{t:.{d if t else 0}f}" for t in ticks]
    assert ticks, "an axis with no label"
    assert len(set(labels)) == len(labels), f"repeated labels {labels}"
    for tick, label in zip(ticks, labels):
        assert float(label) == pytest.approx(tick, abs=1e-6), f"{label} does not name {tick}"
        assert lo <= tick <= hi
    if lo <= 0 <= hi:
        assert 0.0 in ticks, "the baseline is unlabelled"


@pytest.mark.parametrize("lo,hi", [(0, 0), (5, 5), (0, math.inf), (math.nan, 1), (-math.inf, 0)])
def test_axis_ticks_of_a_broken_domain_are_empty(lo, hi):
    assert _ticks(lo, hi, step=1.0) == []


def _fmt(v: float, places: int) -> str:
    return f"{v:.{places}f}"


def _trim(v: float, places: int) -> str:
    text = _fmt(v, places)
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def _volume_axis(m: float) -> str:
    mag = abs(m)
    if not math.isfinite(m) or not mag > 0:
        return "0"
    if mag >= 1000:
        return _trim(m / 1000, 2) + "B"
    if mag >= 1:
        return _trim(m, 2) + "M"
    if mag >= 0.001:
        return _trim(m * 1000, 2) + "K"
    return _trim(m * 1_000_000, 2)


@pytest.mark.parametrize("millions,label", [
    (12.5, "12.5M"), (-12.5, "-12.5M"), (2.5, "2.5M"), (1.25, "1.25M"), (25, "25M"), (100, "100M"), (2500, "2.5B"),
    (1000, "1B"), (0.5, "500K"), (0.0125, "12.5K"), (0.00125, "1.25K"), (0.0005, "500"), (0, "0"), (-0.0, "0"),
    (math.nan, "0"), (math.inf, "0"),
])
def test_volume_axis_port(millions, label):
    assert _volume_axis(millions) == label


def test_every_reachable_volume_axis_has_five_distinct_exact_labels():
    unit = {"B": 1000.0, "M": 1.0, "K": 0.001}
    for exponent in range(-5, 6):
        for nice in (1, 2, 2.5, 5, 10):
            top = nice * 10.0 ** exponent
            labels = [_volume_axis(t) for t in (top, top / 2, 0, -top / 2, -top)]
            assert len(set(labels)) == 5, labels
            for tick, label in zip((top, top / 2), labels):
                value = float(label.rstrip("BMK")) * unit.get(label[-1], 1e-6)
                assert value == pytest.approx(tick), (label, tick)


def _price(v: float) -> str:
    if not math.isfinite(v):
        return ""
    if v >= 100_000:
        return f"${v / 1000:.0f}K"
    if v >= 10_000:
        return "$" + _trim(v / 1000, 1) + "K"
    whole = _away(v)
    if whole >= 1_000:
        return f"${whole:,.0f}"
    if v < 1_000 and abs(v - whole) >= 0.005:
        return f"${v:.2f}"
    return f"${v:.0f}"


@pytest.mark.parametrize("value,label", [
    (1200, "$1,200"), (1400, "$1,400"), (999.6, "$1,000"), (9999, "$9,999"), (10_000, "$10K"), (12_500, "$12.5K"),
    (750_000, "$750K"), (0.4, "$0.40"), (0.6, "$0.60"), (2.5, "$2.50"), (3.0, "$3"), (150, "$150"),
    (10.0, "$10"), (10.5, "$10.50"), (12.5, "$12.50"), (17.5, "$17.50"), (512.5, "$512.50"), (10.004, "$10"), (999.4, "$999.40"), (0, "$0"),
    (math.nan, ""), (math.inf, ""),
])
def test_price_axis_port(value, label):
    assert _price(value) == label


@pytest.mark.parametrize("ticks", [
    (1000, 1200, 1400), (1500, 2000, 2500), (0.4, 0.6, 0.8), (2, 2.5, 3), (12_000, 12_500, 13_000),
    (9.5, 10, 10.5), (10, 10.2, 10.4), (10, 12.5, 15, 17.5), (995, 997.5, 1000),
])
def test_price_axis_never_repeats_a_label(ticks):
    labels = [_price(t) for t in ticks]
    assert len(set(labels)) == len(ticks)
    for tick, label in zip(ticks, labels):
        value = float(label.strip("$K").replace(",", "")) * (1000 if label.endswith("K") else 1)
        assert value == pytest.approx(tick), f"{label} does not name {tick}"


def _share_change(pct: float) -> str:
    if not math.isfinite(pct):
        return "—"
    r = _away(pct * 10) / 10
    return "0.0%" if r == 0 else f"{r:+.1f}%"


@pytest.mark.parametrize("pct,text", [
    (-0.04, "0.0%"), (0.04, "0.0%"), (0.0, "0.0%"), (-0.0, "0.0%"), (-0.05, "-0.1%"), (0.06, "+0.1%"), (3.7, "+3.7%"),
    (-4.1, "-4.1%"), (12345.6, "+12345.6%"), (math.nan, "—"), (-math.inf, "—"),
])
def test_share_count_change_port(pct, text):
    assert _share_change(pct) == text


def _short_change(ch):
    if ch is None or not math.isfinite(ch):
        return None
    r = _away(ch)
    return ("0%" if r == 0 else f"{r:+.0f}%", "bearish" if r > 0 else "bullish" if r < 0 else "textSecondary")


@pytest.mark.parametrize("change,expected", [
    (None, None), (math.nan, None), (0.0, ("0%", "textSecondary")), (-0.4, ("0%", "textSecondary")),
    (0.4, ("0%", "textSecondary")), (-0.5, ("-1%", "bullish")), (0.5, ("+1%", "bearish")), (812.0, ("+812%", "bearish")),
])
def test_short_interest_change_port(change, expected):
    assert _short_change(change) == expected


def _owner(pct):
    return None if pct is None or not (1 <= pct <= 100) else f"{Decimal(pct).quantize(0, ROUND_HALF_UP)}% owner"


@pytest.mark.parametrize("pct,label", [
    (None, None), (math.nan, None), (-3.0, None), (0.0, None), (0.1, None), (0.5, None), (0.99, None), (1.0, "1% owner"),
    (40.3, "40% owner"), (100.0, "100% owner"), (100.1, None), (101.0, None), (math.inf, None),
])
def test_owner_chip_port(pct, label):
    assert _owner(pct) == label


def _age_days(now_utc: datetime, close: str) -> int:
    today = now_utc.astimezone(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    return (date.fromisoformat(today) - date.fromisoformat(close)).days


def test_report_age_is_counted_on_new_york_days():
    # 2026-12-17 17:30 in Denver is 19:30 in New York and already the 18th in UTC.
    denver = datetime(2026, 12, 17, 17, 30, tzinfo=ZoneInfo("America/Denver"))
    assert denver.astimezone(timezone.utc).date() == date(2026, 12, 18)
    assert _age_days(denver, "2026-12-11") == 6
    # 20:00 ET on New Year's Eve is still 2026.
    eve = datetime(2027, 1, 1, 1, 0, tzinfo=timezone.utc)
    assert eve.astimezone(ZoneInfo("America/New_York")).year == 2026
    assert _age_days(eve, "2026-12-31") == 0
    # 00:30 in New York is a new day; a phone in Tokyo gets the same answer.
    assert _age_days(datetime(2026, 7, 2, 4, 30, tzinfo=timezone.utc), "2026-07-01") == 1
    assert _age_days(datetime(2026, 7, 2, 8, 0, tzinfo=ZoneInfo("Asia/Tokyo")), "2026-07-01") == 0
