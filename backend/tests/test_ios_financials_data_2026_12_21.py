"""Source-scan guards for the Financials-tab DATA LAYER fixes of the 2026-12-21 deep check.

The stock-detail Financials tab (Earnings, Growth, How X Makes Money, Profit Power, Health Check,
Signal of Confidence) and its paid-report twin read their numbers through the iOS repository
DTOs and the display models. These guards pin the data-layer half of the review's findings:

* FIN-X-1 / FIN-STATE-3 / RB-IOS-4 — a failed segment feed reaches the display model.
* RB-IOS-5 / RB-IOS-6 — distinguishable catch-all greys; the palette skips grey rows.
* RPTFIN-1 — catch-all rows take no Revenue Engine role (mirrors the backend predicate).
* RPT-FIN-5 (iOS part) — the Revenue Engine prints sub-million amounts in K, never "$0M".
* RPTFIN-3 — the report reads its frozen charts' `degraded` with the tab's one rule.
* SOC-IOS-1 / -2 / -3 / -5 — currency-labelled amounts, the "nothing returned" rule, unknown
  yields without measured cash, dilution graded on the printed change.
* GROWTH-I-1 / -6 / -10 — reporting currency + six-month periods, printed-value YoY, period
  fallback.
* EARN-IOS-2 / -3 / -4 — Gregorian POSIX dates in the device zone on both sides, the
  zero-consensus outcome, the 1Y caption's VoiceOver sentence.
* FIN-STATE-5 — the snapshot's report-day rule fails closed.

No Swift is compiled here. Comments are stripped (string-aware) before every scan, every scan is
brace-bound to the declaration it means, and each guard was mutation-checked by hand once
(testing.md §3).
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_IOS = _ROOT / "frontend" / "ios" / "ios"
_REPO = _IOS / "Core" / "Repositories" / "StockRepository.swift"
_SNAPSHOT = _IOS / "Core" / "Repositories" / "TickerDetailSnapshot.swift"
_DETAIL_MODELS = _IOS / "Models" / "TickerDetailModels.swift"
_ENGINE = _IOS / "Models" / "RevenueEngineModels.swift"
_SOC = _IOS / "Models" / "SignalOfConfidenceModels.swift"
_GROWTH = _IOS / "Models" / "GrowthModels.swift"
_HEALTH = _IOS / "Models" / "HealthCheckModels.swift"
_REPORT_MODELS = _IOS / "Models" / "TickerReportModels.swift"
_REPORT_RESPONSE = _IOS / "Models" / "TickerReportResponse.swift"
_RB_MODELS = _IOS / "Models" / "RevenueBreakdownModels.swift"
_VM = _IOS / "ViewModels" / "TickerDetailViewModel.swift"
_BAR_CHART = _IOS / "Views" / "Organisms" / "EarningsSurpriseBarChart.swift"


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


def _block(code: str, header: str) -> str:
    """The brace-balanced body that opens at the first `{` at or after `header` (which must
    occur exactly once, or the guard would scan the wrong declaration)."""
    count = code.count(header)
    assert count == 1, f"{header!r} found {count} times — re-derive the guard"
    at = code.index(header)
    start = code.index("{", at)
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
    raise AssertionError(f"unbalanced braces after {header!r}")


def _string_set(code: str, decl: str) -> set[str]:
    """The string literals of the `[...]` collection literal that follows `decl`."""
    at = code.index(decl)
    open_at = code.index("[", at + len(decl) - 1)
    close_at = code.index("]", open_at)
    return set(re.findall(r'"([^"]*)"', code[open_at:close_at]))


def test_the_comment_stripper_keeps_strings_and_drops_comments():
    src = (
        'let a = "//not a comment" // gone\n'
        'let b = "\\(x ? "" : " \\(y),") tail" /* gone /* nested */ still gone */ let c = 1\n'
        'let r = #"\\(raw"# // gone\n'
    )
    out = _strip_swift_comments(src)
    assert '"//not a comment"' in out
    assert '"\\(x ? "" : " \\(y),") tail"' in out
    assert "let c = 1" in out and '#"\\(raw"#' in out
    assert "gone" not in out and "nested" not in out


# ── FIN-STATE-5: the snapshot's report-day rule fails closed ─────────────────────────────────


def test_fin_state_5_a_newest_reported_quarter_without_a_report_day_fails_closed():
    body = _block(_code(_SNAPSHOT), "static func latestReportDay(_ earnings: EarningsDTO) -> String? {")
    assert "let reported = quarters.filter { $0.actualValue != nil }" in body, (
        "the newest quarter must be chosen among REPORTED quarters only")
    assert "guard let fiscal = q.fiscalDate, fiscal.count >= 10 else { return nil }" in body, (
        "a reported quarter with no period end leaves 'newest' unknown: fail closed")
    assert "if newestPeriodEnd.map({ periodEnd > $0 }) ?? true { newestPeriodEnd = periodEnd }" in body, (
        "the newest reported quarter is the one with the LATEST period end")
    newest = _block(body, "let newestHasReportDay: Bool = reported.contains { q in")
    assert "q.fiscalDate.map { String($0.prefix(10)) } == newestPeriodEnd" in newest
    assert "(q.reportDate?.count ?? 0) >= 10" in newest, "the newest quarter needs a usable report day"
    guard = body.index("guard newestHasReportDay else { return nil }")
    assert guard < body.index("return days.max()"), (
        "the latest KNOWN day is returned even though the newest quarter's day is unknown")
    # The pinned per-quarter guard (test_ios_ticker_detail_snapshot) is kept.
    assert "guard q.actualValue != nil, let raw = q.reportDate" in body


# ── EARN-IOS-2: Gregorian POSIX dates, the device zone set on BOTH sides ────────────────────

_GREGORIAN_POSIX_DEVICE = (
    'locale = Locale(identifier: "en_US_POSIX")',
    "calendar = Calendar(identifier: .gregorian)",
    "timeZone = .autoupdatingCurrent",
)


def _assert_gregorian_posix_device_zone(block: str, what: str) -> None:
    for token in _GREGORIAN_POSIX_DEVICE:
        assert token in block, f"{what}: missing `{token}`"
    assert "UTC" not in block, f"{what}: UTC on one side only renders a day early west of UTC"
    # Setting the locale resets the calendar, and the zone is set last.
    assert block.index("locale =") < block.index("calendar =") < block.index("timeZone =")


def test_earn_ios_2_the_next_earnings_date_is_gregorian_posix_in_the_device_zone():
    display = _block(_code(_DETAIL_MODELS), "static let longDateFormatter: DateFormatter = {")
    _assert_gregorian_posix_device_zone(display, "longDateFormatter (display)")
    assert 'f.dateFormat = "MMMM d, yyyy"' in display
    parse = _block(_code(_REPO), "func toDisplayModel() -> EarningsData {")
    head = parse[:parse.index("let eps = epsQuarters.map")]
    _assert_gregorian_posix_device_zone(head, "EarningsDTO.toDisplayModel (parse)")


def test_earn_ios_2_the_dividend_dates_are_gregorian_posix_in_the_device_zone():
    soc = _code(_SOC)
    display = _block(soc, "private enum DividendDateFormatter {")
    _assert_gregorian_posix_device_zone(display, "DividendDateFormatter (display)")
    info = _block(soc, "struct DividendInfo {")
    for getter in ("var formattedExDividendDate: String {", "var formattedPaymentDate: String {"):
        body = _block(info, getter)
        assert "DividendDateFormatter.dayMonthYear.string(from: date)" in body, getter
        assert "DateFormatter()" not in body, f"{getter} builds a device-calendar formatter per render"
    mapper = _block(_code(_REPO), "func toDisplayModel() -> SignalOfConfidenceSectionData {")
    parse = mapper[mapper.index("let dateFormatter = DateFormatter()"):mapper.index("let exDate =")]
    _assert_gregorian_posix_device_zone(parse, "SignalOfConfidenceResponseDTO (parse)")


# ── EARN-IOS-3 / EARN-IOS-4: the zero-consensus outcome and the caption's VoiceOver ─────────


def test_earn_ios_3_a_reported_outcome_with_no_percentage_is_told_apart_from_a_future_quarter():
    quarter = _block(_code(_DETAIL_MODELS), "struct EarningsQuarterData: Identifiable {")
    flag = _block(quarter, "var hasOutcomeWithoutPercentage: Bool {")
    for token in ("actualValue != nil", "!spokenOutcome.isEmpty", "formattedSurprise == nil"):
        assert token in flag, f"hasOutcomeWithoutPercentage lost `{token}`"
    label = _block(quarter, "var noPercentageAccessibilityLabel: String {")
    assert '"\\(quarter): \\(spokenOutcome), no percentage"' in label
    assert 'estimateValue == 0 ? base + ", the consensus was zero" : base' in label, (
        "the consensus clause is read only when the consensus really was zero")


def test_earn_ios_4_the_1y_caption_speaks_the_3y_bars_sentence():
    quarter = _block(_code(_DETAIL_MODELS), "struct EarningsQuarterData: Identifiable {")
    caption = _block(quarter, "func surpriseAccessibilityLabel(_ surprise: String) -> String {")
    assert '"\\(quarter)\\(spokenOutcome.isEmpty ? "" : " \\(spokenOutcome),") surprise \\(surprise)"' in caption
    bar = _code(_BAR_CHART)
    if "let spoken: String = " in bar:
        # The bar still builds its own sentence: same outcome clause, same order.
        assert 'let outcome: String = quarter.spokenOutcome.isEmpty ? "" : " \\(quarter.spokenOutcome),"' in bar
        assert 'let spoken: String = "\\(quarter.quarter)\\(outcome) surprise \\(valueText)' in bar


# ── GROWTH-I-1 / GROWTH-I-6 / GROWTH-I-10 ────────────────────────────────────────────────────


def test_growth_i_1_the_reporting_currency_and_six_month_points_are_decoded():
    repo = _code(_REPO)
    point = _block(repo, "struct GrowthDataPointDTO: nonisolated Codable {")
    assert re.search(r"let coversSixMonths:\s*Bool\?", point), "an older payload has no key: Optional"
    assert 'case coversSixMonths = "covers_six_months"' in point
    dto = _block(repo, "struct GrowthResponseDTO: nonisolated Codable, FinancialsCacheable {")
    assert re.search(r"let reportingCurrency:\s*String\?", dto)
    assert 'case reportingCurrency = "reporting_currency"' in dto
    mapper = _block(dto, "func toDisplayModel() -> GrowthSectionData {")
    assert "coversSixMonths: $0.coversSixMonths ?? false" in mapper
    assert "section.reportingCurrency = reportingCurrency" in mapper
    assert mapper.index("section.reportingCurrency = reportingCurrency") < mapper.index("return section")


def test_growth_i_1_one_muted_caption_names_a_non_usd_currency():
    growth = _code(_GROWTH)
    assert "var coversSixMonths: Bool = false" in _block(growth, "struct GrowthDataPoint: Identifiable, Equatable, Hashable {")
    assert "var reportingCurrency: String? = nil" in _block(growth, "struct GrowthSectionData {")
    caption = _block(growth, "func currencyCaption(fallbackCurrency: String? = nil) -> String? {")
    assert "ReportRevenueEngineData.currencyCode(reportingCurrency)" in caption
    assert "?? ReportRevenueEngineData.currencyCode(fallbackCurrency)" in caption, (
        "a report frozen before the field falls back to the Revenue Engine's code")
    assert 'guard let code, code != "USD" else { return nil }' in caption, "US dollars get no caption"
    assert 'return "Figures in \\(code), as reported, not converted"' in caption
    six = _block(growth, "func hasSixMonthPeriods(for metric: GrowthMetricType, period: GrowthPeriodType) -> Bool {")
    assert "dataPoints(for: metric, period: period).contains { $0.coversSixMonths }" in six
    assert 'static let sixMonthPeriodsCaption: String = "Six-month periods: the company reports every half-year."' in growth


def test_growth_i_6_the_yoy_sign_and_colour_come_from_the_printed_value():
    point = _block(_code(_GROWTH), "struct GrowthDataPoint: Identifiable, Equatable, Hashable {")
    shown = _block(point, "var shownYoY: Double? {")
    assert "guard let yoy = yoyChangePercent, yoy.isFinite else { return nil }" in shown
    assert "return (yoy * 100).rounded() / 100 + 0.0" in shown, "-0.004 must print 0.00%, never -0.00%"
    for getter in ("var isPositiveYoY: Bool? {", "var formattedYoY: String {", "var yoyColor: Color {"):
        body = _block(point, getter)
        assert "shownYoY" in body, f"{getter} reads the raw YoY, not the printed one"
        assert "yoyChangePercent" not in body, f"{getter} still reads the raw YoY"
    fmt = _block(point, "private func formatLargeNumber(_ number: Double) -> String {")
    assert "guard number.isFinite else { return \"—\" }" in fmt
    assert "let cents: Double = (number * 100).rounded() / 100" in fmt
    assert 'return String(format: "%.2f", cents == 0 ? 0 : cents)' in fmt, "-0.001 EPS printed -0.00"
    assert "return CompactNumberFormat.string(number)" in fmt, "the header must name a bar as the chart does"
    assert '"%.1fB"' not in fmt and '"%.1fK"' not in fmt, "the old private tiers drifted from the chart"


def test_growth_i_10_switching_metric_keeps_a_period_that_has_data():
    body = _block(_code(_GROWTH), (
        "func period(keeping current: GrowthPeriodType, for metric: GrowthMetricType, minimum: Int = 1)"
        " -> GrowthPeriodType {"))
    assert "let periods: [GrowthPeriodType] = periodsWithData(for: metric, minimum: minimum)" in body
    assert "return periods.contains(current) ? current : (periods.first ?? current)" in body


# ── SOC-IOS-1 / -2 / -3 / -5 ─────────────────────────────────────────────────────────────────


def test_soc_ios_1_amounts_are_labelled_in_their_currency_and_usd_is_byte_identical():
    soc = _code(_SOC)
    fmt = _block(soc, "enum SignalOfConfidenceFormat {")
    # 2026-12-22: `mixed` (amounts in two currencies) drops the symbol first; its own guards
    # are in test_soc_currency_mixed_2026_12_22.py. Unset, both read as before.
    labelled = _block(fmt, "static func money(millions: Double, currency: String?, mixed: Bool = false)"
                           " -> String {")
    assert "inCurrency(money(millions: millions), currency: currency, mixed: mixed)" in labelled
    relabel = _block(fmt, "static func inCurrency(_ dollars: String, currency: String?,"
                          " mixed: Bool = false) -> String {")
    assert "let prefix: String = ReportRevenueEngineData.moneyPrefix(currency)" in relabel
    assert 'guard prefix != "$" else { return dollars }' in relabel, "nil / USD must stay byte-identical"
    assert 'return dollars.replacingOccurrences(of: "$", with: prefix)' in relabel
    usd = _block(fmt, "static func money(millions: Double) -> String {")
    assert "currency" not in usd and 'return "$0"' in usd, "the US-dollar formatter itself is unchanged"
    prefix = _block(_code(_ENGINE), "static func moneyPrefix(_ currency: String?) -> String {")
    assert 'guard let code = currencyCode(currency), code != "USD" else { return "$" }' in prefix
    view_type = _block(soc, "enum SignalOfConfidenceViewType: String, CaseIterable, Identifiable {")
    assert 'case capital = "Capital ($)"' in view_type, "the raw value is the stored preference token"
    title = _block(view_type, "func title(currency: String?, mixed: Bool = false) -> String {")
    assert "guard self == .capital else { return rawValue }" in title
    assert "guard let code = ReportRevenueEngineData.currencyCode(currency)," in title
    assert 'code != "USD" else { return rawValue }' in title
    assert 'return "Capital (\\(code))"' in title


def test_soc_ios_1_per_share_dividends_carry_their_own_currency():
    soc = _code(_SOC)
    annual = _block(soc, "struct AnnualDividend: Identifiable {")
    assert "var currency: String? = nil" in annual
    assert ('SignalOfConfidenceFormat.inCurrency(String(format: "$%.4f", perShare), currency: currency)'
            in _block(annual, "var formatted: String {"))
    info = _block(soc, "struct DividendInfo {")
    assert "var perShareCurrency: String? = nil" in info
    per_share = _block(info, "var formattedPerShare: String {")
    assert 'let dollars: String = String(format: "$%.4f", v)' in per_share
    assert "return SignalOfConfidenceFormat.inCurrency(dollars, currency: perShareCurrency)" in per_share
    assert "var reportingCurrency: String? = nil" in _block(soc, "struct SignalOfConfidenceSectionData {")


def test_soc_ios_1_the_repository_decodes_every_new_wire_field_as_optional():
    repo = _code(_REPO)
    point = _block(repo, "struct SignalOfConfidenceDataPointDTO: nonisolated Codable {")
    assert re.search(r"let sharesEstimated:\s*Bool\?", point)
    assert 'case sharesEstimated = "shares_estimated"' in point
    assert "sharesEstimated: sharesEstimated ?? false," in point
    summary = _block(repo, "struct SignalOfConfidenceSummaryDTO: nonisolated Codable {")
    for name, key in (("shareCountChangeFrom", "share_count_change_from"),
                      ("shareCountChangeTo", "share_count_change_to")):
        assert re.search(rf"let {name}:\s*String\?", summary), name
        assert f'case {name} = "{key}"' in summary, key
    dividend = _block(repo, "struct DividendInfoDTO: nonisolated Codable {")
    assert re.search(r"let perShareCurrency:\s*String\?", dividend)
    assert 'case perShareCurrency = "per_share_currency"' in dividend
    response = _block(repo, "struct SignalOfConfidenceResponseDTO: nonisolated Codable, FinancialsCacheable {")
    assert re.search(r"let reportingCurrency:\s*String\?", response)
    assert 'case reportingCurrency = "reporting_currency"' in response
    mapper = _block(response, "func toDisplayModel() -> SignalOfConfidenceSectionData {")
    for token in (
        "summaryModel.shareCountChangeFrom = summary.shareCountChangeFrom",
        "summaryModel.shareCountChangeTo = summary.shareCountChangeTo",
        # 2026-12-22: each year's own code first, the block's for an older payload; the
        # headline takes its own year's code (test_currency_change_growth_dividends_chat).
        "currency: $0.currency ?? dto.perShareCurrency)",
        "info.perShareCurrency = (dto.annualDividends ?? [])",
        "?.currency\n                ?? dto.perShareCurrency",
        "section.reportingCurrency = reportingCurrency",
    ):
        assert token in mapper, token
    model = _block(_code(_SOC), "struct SignalOfConfidenceDataPoint: Identifiable {")
    assert model.index("var sharesEstimated: Bool = false") < model.index("var cashFlowReported: Bool = true"), (
        "cashFlowReported stays the LAST stored property (every memberwise init)")


def test_soc_ios_1_the_reports_buyback_header_is_labelled_in_its_currency():
    cap = _block(_code(_REPORT_MODELS), "struct ReportCapitalAllocation {")
    assert "var reportingCurrency: String? = nil" in cap
    newest = _block(cap, "var newestBuybackText: String {")
    # 2026-12-22: amounts in two currencies (`currencyMixed`) take the same branch, symbol-free.
    non_usd = newest.index(
        'if currencyMixed || ReportRevenueEngineData.moneyPrefix(reportingCurrency) != "$" {')
    assert re.search(r"return SignalOfConfidenceFormat\.money\(millions: shown, currency: reportingCurrency,"
                     r"\s*mixed: currencyMixed\)", newest)
    assert newest.index('if dataPoints.last?.cashFlowReported == false { return "—" }') < non_usd, (
        "an unreported newest quarter stays a dash in any currency")
    assert non_usd < newest.index('return "$0"'), "a non-USD filer's zero must not read \"$0\""
    dto = _block(_code(_REPORT_RESPONSE), "struct CapitalAllocationDTO: nonisolated Codable {")
    # Named apart from RevenueEngineDTO's `reportingCurrency`: test_ticker_report_schema_parity
    # finds that declaration (and its coding key) by their text, first match in the file.
    assert re.search(r"let amountsCurrency:\s*String\?", dto)
    assert 'case amountsCurrency = "reporting_currency"' in dto
    assert "let reportingCurrency: String?" not in dto
    assert 'case reportingCurrency = "reporting_currency"' not in dto
    mapping = _block(_code(_REPORT_RESPONSE), "func toTickerReportData() -> TickerReportData {")
    cap_map = _block(mapping, "capitalAllocation: insiderData.capitalAllocation.map {")
    # 2026-12-22: a block with no usable code takes the revenue
    # engine's, so a report stored before the block carried its code labels a TWD filer "TWD",
    # never "$" — the block's own code first, both validated. A block in two currencies
    # (`currency_mixed`, 2026-12-22) takes neither: the engine's is the older one.
    assert re.search(
        r"let amountsCode:\s*String\?\s*=\s*mixed\s*\?\s*nil\s*:\s*"
        r"ReportRevenueEngineData\.currencyCode\(c\.amountsCurrency\)\s*"
        r"\?\?\s*ReportRevenueEngineData\.currencyCode\(revenueEngine\.reportingCurrency\)\s", cap_map), (
        "the capital card's currency must fall back to the revenue engine's")
    init_call = cap_map[cap_map.index("return ReportCapitalAllocation("):]
    assert re.search(r"reportingCurrency:\s*amountsCode,", init_call), "the card is handed that code"
    assert "shareCountChangeFrom: c.shareCountChangeFrom," in mapping
    assert "yieldsKnown: c.yieldsKnown ?? true," in mapping


def test_soc_ios_2_the_nothing_returned_note_needs_an_empty_bar_band_too():
    scale = _block(_code(_SOC), "enum SignalOfConfidenceScale {")
    rule = _block(scale, "static func showsNothingReturned(")
    assert "guard returnedNothing(points) else { return false }" in rule
    assert re.search(r"case \.capital:\s*return true", rule)
    assert re.search(
        r"case \.yield:\s*return !points\.contains \{ \$0\.dividendYield \+ \$0\.buybackYield > 0 \}", rule), (
        "real trailing-12-month yield bars must keep their 0% baseline and lose the note")
    cash = _block(scale, "static func returnedNothing(_ points: [SignalOfConfidenceDataPoint]) -> Bool {")
    assert "point.cashFlowReported && !(point.dividendAmount + point.buybackAmount > 0)" in cash, (
        "the cash rule itself stays as it was")
    assert "Yield" not in cash


def test_soc_ios_3_no_quarter_of_measured_cash_makes_the_yields_unknown():
    response = _block(_code(_REPO), "struct SignalOfConfidenceResponseDTO: nonisolated Codable, FinancialsCacheable {")
    mapper = _block(response, "func toDisplayModel() -> SignalOfConfidenceSectionData {")
    wire = mapper.index("summaryModel.yieldsKnown = summary.yieldsKnown ?? true")
    rule = re.search(
        r"if !points\.contains\(where: \{ \$0\.cashFlowReported \}\) \{\s*summaryModel\.yieldsKnown = false\s*\}",
        mapper)
    assert rule, "a card with no measured cash prints a made-up 0.0% and 'Low'"
    assert rule.start() > wire, "the wire flag must not overwrite the defensive rule"


def test_soc_ios_5_the_report_grades_dilution_on_the_printed_change():
    cap = _block(_code(_REPORT_MODELS), "struct ReportCapitalAllocation {")
    diluting = _block(cap, "private var _shareCountDiluting: Bool {")
    reducing = _block(cap, "private var _shareCountReducing: Bool {")
    assert "shareCountChangeKnown && SignalOfConfidenceFormat.roundedShareCountChange(shareCountChange) > 2.0" in diluting
    assert "shareCountChangeKnown && SignalOfConfidenceFormat.roundedShareCountChange(shareCountChange) < -2.0" in reducing
    for body in (diluting, reducing):
        rest = body.replace("roundedShareCountChange(shareCountChange)", "")
        assert "shareCountChange >" not in rest and "shareCountChange <" not in rest, (
            "a +2.04% change prints +2.0% and must not read (Diluting)")


# ── FIN-X-1 / FIN-STATE-3 / RB-IOS-4 / RB-IOS-5 / RB-IOS-6 ───────────────────────────────────


def _rb_dto() -> str:
    return _block(_code(_REPO), "struct RevenueBreakdownDTO: nonisolated Codable, FinancialsCacheable {")


def test_fin_x_1_a_failed_segment_feed_reaches_the_display_model():
    dto = _rb_dto()
    flag = _block(dto, "var segmentsUnavailable: Bool {")
    assert '(degraded ?? []).contains("segmentation_unavailable")' in flag
    for other in ("earnings_calendar_unavailable", "income_statement_empty", "revenue_unreported", "isEmpty"):
        assert other not in flag, f"`{other}` is not a segment outage"
    mapper = _block(dto, "func toDisplayModel() -> RevenueBreakdownData {")
    assert "segmentsUnavailable: segmentsUnavailable" in mapper
    model = _block(_code(_RB_MODELS), "struct RevenueBreakdownData {")
    assert "let segmentsUnavailable: Bool" in model
    assert "segmentsUnavailable: Bool = false) {" in model, "a defaulted init parameter keeps every sample compiling"
    assert "self.segmentsUnavailable = segmentsUnavailable" in model
    assert re.search(r'static let segmentsUnavailableNote: String =\s*"[^"]+"', model)
    assert re.search(r'static let segmentsUnavailableContextLine: String =\s*"[^"]+"', model)


def test_rb_ios_5_and_6_catch_all_greys_differ_and_the_palette_skips_them():
    mapper = _block(_rb_dto(), "func toDisplayModel() -> RevenueBreakdownData {")
    loop = _block(mapper, "for source in revenueSources {")
    unallocated = re.search(
        r'if source\.name == "Unallocated" \|\| source\.name == "Interest Paid and Other" \{\s*'
        r"color = (AppColors\.\w+)\s*\}", loop)
    other = re.search(r'else if source\.name == "Other" \{\s*color = (AppColors\.\w+)\s*\}', loop)
    assert unallocated and other, "the two catch-all branches are not found — re-derive"
    assert other.group(1) == "AppColors.growthSectorGray"
    assert unallocated.group(1) == "AppColors.textSecondary"
    assert unallocated.group(1) != other.group(1), "two adjacent catch-all slices drew one grey block"
    assert re.search(
        r"\} else \{\s*color = colorPalette\[namedIndex % colorPalette\.count\]\s*namedIndex \+= 1\s*\}", loop), (
        "the palette must advance only for a NAMED segment")
    assert "enumerated()" not in mapper and "index % colorPalette.count" not in mapper.replace("namedIndex", "")
    assert mapper.count("namedIndex += 1") == 1


# ── RPTFIN-1: catch-all rows take no role (mirrors the backend predicate) ───────────────────


def test_rptfin_1_a_catch_all_row_takes_no_role_and_never_takes_one_away():
    engine = _code(_ENGINE)
    role = _block(engine, "enum RevenueSegmentRole: String {")
    assert 'case unassigned = ""' in role
    assert "var showsBadge: Bool { self != .unassigned }" in role
    assert re.search(r"case \.diversified, \.unassigned:\s*return AppColors\.textSecondary",
                     _block(role, "var color: Color {"))
    assert "case .unassigned:" in _block(role, "var iconName: String {")
    rule = _block(engine, "func roleForSegment(_ segment: RevenueSegment) -> RevenueSegmentRole {")
    assert "if Self.isCatchAllSegment(segment.name) { return .unassigned }" in rule
    assert "let named = segments.filter { !Self.isCatchAllSegment($0.name) }" in rule
    assert "let anchored = named.filter { $0.hasPriorAnchor }" in rule
    assert "let maxRevenue = named.map { $0.currentRevenue }.max() ?? 0" in rule
    assert "segments.filter { $0.hasPriorAnchor }" not in rule and "segments.map { $0.currentRevenue }" not in rule
    assert rule.index("return .unassigned") < rule.index("return .risingSegment")


def _swift_catch_all_rule() -> dict:
    """The data the Swift `isCatchAllSegment` family is built from, read from its source."""
    engine = _code(_ENGINE)
    top = _block(engine, "static func isCatchAllSegment(_ name: String) -> Bool {")
    other = _block(engine, "private static func isOtherCatchAll(_ text: String) -> Bool {")
    total = _block(engine, "private static func isTotalLikeName(_ text: String) -> Bool {")
    words = _block(engine, "private static func startsWithWord(_ text: Substring, _ word: String) -> Bool {")
    assert ".split(whereSeparator: { $0.isWhitespace })" in top and ".lowercased()" in top
    assert "return isOtherCatchAll(text) || isTotalLikeName(text)" in top
    assert 'if words.first == "all" { words = words.dropFirst() }' in other
    assert 'guard words.first == "other" else { return false }' in other
    assert "return words.isEmpty" in other
    assert 'if startsWithWord(all, "total") { return true }' in total
    assert 'startsWithWord(tail.dropFirst().drop(while: { $0 == " " }), "aggregation")' in total
    assert '!(next.isLetter || next.isNumber || next == "_")' in words
    modifiers = re.search(r'if let w = words\.first, ((?:w == "\w+"(?: \|\| )?)+) \{\s*words = words\.dropFirst\(\)',
                          other)
    nouns = re.search(r'if let w = words\.first, w == "segment" \|\| w == "segments" \{ words = words\.dropFirst\(\) \}',
                      other)
    assert modifiers and nouns, "the 'other' modifier / noun steps are not found — re-derive"
    consolidated = re.search(r"for word in \[([^\]]*)\] where startsWithWord\(named, word\)", total)
    segment_nouns = re.search(r"for noun in \[([^\]]*)\] where rest\.hasPrefix\(noun\)", total)
    assert consolidated and segment_nouns
    return {
        "explicit": set(re.findall(r'text == "([^"]*)"', top)),
        "other_modifiers": set(re.findall(r'"(\w+)"', modifiers.group(1))),
        "exact": _string_set(total, "let exact: Set<String> = ["),
        "consolidated": set(re.findall(r'"(\w+)"', consolidated.group(1))),
        "qualifiers": _string_set(total, "let qualifiers: Set<Substring> = ["),
        "segment_nouns": re.findall(r'"(\w+)"', segment_nouns.group(1)),
    }


def _starts_with_word(text: str, word: str) -> bool:
    if not text.startswith(word):
        return False
    rest = text[len(word):]
    return not rest or not (rest[0].isalnum() or rest[0] == "_")


def _evaluate_swift_rule(name: str, rule: dict) -> bool:
    """The Swift algorithm (asserted token by token above), run on the data read from Swift."""
    text = " ".join(name.split()).lower()
    if text in rule["explicit"]:
        return True
    words = [w for w in text.split(" ") if w]
    if words and words[0] == "all":
        words = words[1:]
    if words and words[0] == "other":
        words = words[1:]
        if words and words[0] in rule["other_modifiers"]:
            words = words[1:]
        if words and words[0] in ("segment", "segments"):
            words = words[1:]
        if not words:
            return True
    if _starts_with_word(text, "total") or text in rule["exact"]:
        return True
    if text.startswith("consolidated "):
        named = text[len("consolidated "):]
        if any(_starts_with_word(named, w) for w in rule["consolidated"]):
            return True
    rest = text
    while " " in rest and rest[:rest.index(" ")] in rule["qualifiers"]:
        rest = rest[rest.index(" ") + 1:]
    for noun in rule["segment_nouns"]:
        if rest.startswith(noun):
            tail = rest[len(noun):]
            if not tail:
                return True
            if tail.startswith(",") and _starts_with_word(tail[1:].lstrip(" "), "aggregation"):
                return True
    return False


_CATCH_ALL_CORPUS = (
    "Other", "other", " OTHER ", "Other Segments", "Other Segment", "All Other", "All Other Segments",
    "Other Operating Segments", "other reportable segments", "Other Business", "Other Business Segment",
    "Other Operating", "Unallocated", "Reportable Segment", "Reportable Segments", "Operating Segments",
    "Single Segment", "One Segment", "Segment", "Segments", "Total Segments", "Business Segments",
    "All Segments", "Operating Segments, Aggregation", "Segments, Aggregation of Operating Segments",
    "segments,aggregation", "Total", "Total Revenue", "Total revenues", "Total Gas & Power",
    "Reportable Subsegments", "Segment Total", "Segment Totals", "Consolidated Revenues",
    "Consolidated Total", "Consolidated Net Sales", "Revenue", "Revenues", "Net Revenue",
    "Net Revenues",
    # Real business names — never a catch-all.
    "Other Products", "Other Bets", "All Others", "Segment Solutions", "Segmental", "Totally",
    "Consolidated", "Consolidated Network", "Net", "Business", "All", "Cloud", "iPhone",
    "Services", "Wearables, Home and Accessories", "Unallocated Costs", "segments, aggregations",
    "Other segments, aggregation", "Data Center", "",
)


def test_rptfin_1_the_swift_predicate_mirrors_the_backend_is_catch_all_segment():
    from app.services.revenue_breakdown_service import (
        _CATCH_ALL_SEGMENT_RE,
        _TOTAL_LIKE_RE,
        is_catch_all_segment,
    )

    rule = _swift_catch_all_rule()
    # The alternations the backend regexes are built from, read from the compiled patterns.
    qualifiers = re.search(r"\(\?:\(\?:([a-z|]+)\)\\s\+\)\*segments\?", _TOTAL_LIKE_RE.pattern)
    modifiers = re.search(r"other\(\?: \(\?:([a-z|]+)\)\)\?", _CATCH_ALL_SEGMENT_RE.pattern)
    assert qualifiers and modifiers, "the backend regexes changed shape — re-derive this guard"
    assert rule["qualifiers"] == set(qualifiers.group(1).split("|"))
    assert rule["other_modifiers"] == set(modifiers.group(1).split("|"))
    # The ONE deliberate difference: a lender's interest gap is the tab's grey no-role row.
    assert rule["explicit"] == {"interest paid and other", "unallocated"}
    assert _evaluate_swift_rule("Interest Paid and Other", rule) is True
    mismatches = [
        name for name in _CATCH_ALL_CORPUS
        if _evaluate_swift_rule(name, rule) != is_catch_all_segment(name)
    ]
    assert not mismatches, f"Swift and the backend disagree on {mismatches}"


# ── RPT-FIN-5 (iOS part): sub-million Revenue Engine amounts print in K ──────────────────────


def test_rpt_fin_5_a_sub_million_engine_amount_prints_in_k_never_zero_m():
    body = _block(_code(_ENGINE), "private func formatMillions(_ value: Double) -> String {")
    k_tier = body.index("if abs(value) < 1, (abs(value) * 1_000).rounded() < 1_000 {")
    assert "return prefix + CompactNumberFormat.string(value * 1_000_000)" in body
    assert k_tier < body.index("if value >= 1_000_000 {"), "the K tier must run before the M/B/T tiers"
    assert k_tier < body.index('String(format: "%.0fM", value)')
    assert body.index("let prefix = Self.moneyPrefix(reportingCurrency)") < k_tier, (
        "a non-USD filer's small amount keeps its code")


# ── RPTFIN-3: the report reads its frozen charts' `degraded` with the tab's rule ────────────


def test_rptfin_3_the_report_and_the_tab_read_degraded_with_one_rule():
    shared = _block(_code(_DETAIL_MODELS), "nonisolated enum FinancialsDegradedReasons {")
    reasons = _string_set(shared, "static let nonDataLegReasons: Set<String> = [")
    assert reasons == {"profile", "benchmarks", "no_metrics", "cash_flow_row", "cash_flow_statement_missing"}
    assert 'static let peerLookupReason: String = "benchmarks"' in shared
    legs = _block(shared, "static func failedDataLegs(_ degraded: [String]?) -> [String] {")
    assert "(degraded ?? []).filter { !nonDataLegReasons.contains($0) }" in legs
    peer = _block(shared, "static func peerLookupFailed(_ degraded: [String]?) -> Bool {")
    assert "(degraded ?? []).contains(peerLookupReason)" in peer
    vm = _code(_VM)
    if "private static let nonDataLegReasons: Set<String> = [" in vm:
        # The tab still keeps its private copy: it must be the same set and reason.
        assert _string_set(vm, "private static let nonDataLegReasons: Set<String> = [") == reasons
        assert 'private static let peerLookupReason = "benchmarks"' in vm
    else:
        assert "FinancialsDegradedReasons." in vm, "the tab reads degraded with neither rule"
    data = _block(_code(_REPORT_MODELS), "struct TickerReportData: Identifiable {")
    for name in ("growthChartLostData", "growthChartPeerLost", "profitPowerLostData", "profitPowerPeerLost"):
        assert f"var {name}: Bool = false" in data, f"{name} must default to complete (legacy reports)"
    mapping = _block(_code(_REPORT_RESPONSE), "func toTickerReportData() -> TickerReportData {")
    for token in (
        "growthChartLostData: !FinancialsDegradedReasons.failedDataLegs(growthChart?.degraded).isEmpty,",
        "growthChartPeerLost: FinancialsDegradedReasons.peerLookupFailed(growthChart?.degraded),",
        "profitPowerLostData: !FinancialsDegradedReasons.failedDataLegs(profitPower?.degraded).isEmpty,",
        "profitPowerPeerLost: FinancialsDegradedReasons.peerLookupFailed(profitPower?.degraded),",
    ):
        assert token in mapping, token


# ── HC-IOS-3 (iOS half, already in place): interest coverage prints two decimals ────────────


def test_hc_ios_3_interest_coverage_prints_the_two_decimals_it_was_judged_on():
    metric = _block(_code(_HEALTH), "struct HealthCheckMetric: Identifiable {")
    value = _block(metric, "var formattedValue: String {")
    assert re.search(r'case \.interestCoverage:\s*return String\(format: "%\.2f", value\)', value)


@pytest.mark.parametrize("path", [_REPO, _SNAPSHOT, _DETAIL_MODELS, _ENGINE, _SOC, _GROWTH,
                                  _REPORT_MODELS, _REPORT_RESPONSE, _RB_MODELS])
def test_no_dto_field_added_here_is_required(path: Path):
    """Every field this change decodes is Optional: an older backend, a device-cached payload
    or a frozen report without the key must still decode (a required key is a decode crash)."""
    code = _code(path)
    for name in ("reportingCurrency", "amountsCurrency", "perShareCurrency", "sharesEstimated",
                 "coversSixMonths", "shareCountChangeFrom", "shareCountChangeTo"):
        for match in re.finditer(rf"\blet {name}:\s*([A-Za-z\[\]: ]+\??)", code):
            assert match.group(1).strip().endswith("?"), f"{path.name}: `let {name}` must be Optional"
