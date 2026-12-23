"""Source-scan guards: the report PDF viewer and three app-side formatting fixes (2026-12-21).

"View Detailed Analysis" opens the server-rendered PDF in `ReportPDFView`. The owner's bar:
the PDF matches the in-app report, and the flow works on every edge case. Pinned here:

1. `ReportPDFViewModel` logs every failure with the report id (never the URL or a body),
   writes no error state for a cancelled or abandoned load, and offers Retry only when a
   second identical request can succeed (a deleted report answered REPORT_NOT_FOUND forever).
2. The shared file is "Caydex <SYMBOL> <Style> Analysis.pdf" under tmp/report-pdfs/<reportId>/
   (it was caydex_report_<uuid>.pdf), the caption names the company and never a price, the
   report's folder goes when the viewer closes, and `removeCachedReportPDFs()` drops the lot.
3. A segment's YoY never prints "-0.0%": the sign comes from the PRINTED value, like the
   PDF's `pct` macro (round(1) + 0.0). Compared against the real macro below.
4. The Institutions block uses ONE predicate (activity, not array length), so all-zero
   legacy rows show "No recent institutional trading activity." instead of an empty axis.
5. The Growth chart's YoY label normalises a rounded -0.0.

There is no XCTest target, so these read the Swift source. Comments are stripped before
every assertion and each check is bounded to its declaration (`.claude/rules/testing.md` §3);
`test_*_guards_bite` feeds each checker a mutated copy of the source IN MEMORY and requires
it to complain, so no guard is vacuous.

The Python twins assume Swift's `String(format: "%.1f")` and Python's `"%.1f"` print the same
digits: both are C printf, correctly rounded (half to even on an exact binary tie).
"""

import math
import re
from pathlib import Path

import jinja2
import pytest

_ROOT = Path(__file__).resolve().parents[2]
_IOS = _ROOT / "frontend/ios/ios"
_VM = _IOS / "ViewModels/ReportPDFViewModel.swift"
_VIEW = _IOS / "Views/Screens/ReportPDFView.swift"
_TICKER_REPORT_VIEW = _IOS / "Views/Screens/TickerReportView.swift"
_REVENUE = _IOS / "Models/RevenueEngineModels.swift"
_CONSENSUS = _IOS / "Views/Molecules/ReportConsensusBar.swift"
_GROWTH = _IOS / "Views/Molecules/GrowthChartView.swift"
_TEMPLATE = _ROOT / "backend/app/templates/pdf/report.html"


# ── helpers ───────────────────────────────────────────────────────────


def _strip_comments(src: str) -> str:
    """Drop `/* */` blocks, `//` lines and trailing `//` tails."""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.DOTALL)
    out = []
    for line in src.splitlines():
        if line.strip().startswith("//"):
            continue
        out.append(re.sub(r"\s//.*$", "", line))
    return "\n".join(out)


class _Missing(Exception):
    pass


def _block(code: str, header: str) -> str:
    """The brace-balanced body of the ONE declaration starting with `header` (comment-free)."""
    count = code.count(header)
    if count != 1:
        raise _Missing(f"{header!r} found {count} times")
    start = code.index(header)
    open_brace = code.index("{", start)
    depth = 0
    for i in range(open_brace, len(code)):
        if code[i] == "{":
            depth += 1
        elif code[i] == "}":
            depth -= 1
            if depth == 0:
                return code[open_brace : i + 1]
    raise _Missing(f"unbalanced braces after {header!r}")


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def _checked(checker, src: str) -> list[str]:
    """Run a checker on RAW source; a declaration it cannot find is itself a problem."""
    try:
        return checker(_strip_comments(src))
    except _Missing as exc:
        return [f"declaration drifted: {exc}"]


# ── 1 + 2. ReportPDFViewModel ─────────────────────────────────────────

_FORBIDDEN_IN_LOG = re.compile(
    r"\\\((?:self\.)?(?:url|data|request|body|payload|error)\b|localizedDescription|"
    r"String\(describing:\s*error\)")


def _vm_problems(code: str) -> list[str]:
    problems: list[str] = []
    flat = _flat(code)

    if 'directoryName = "report-pdfs"' not in flat:
        problems.append("PDFs are no longer written under tmp/report-pdfs")
    if "caydex_report_\\(" in code:
        problems.append("the file is named after the report uuid again")
    if 'fallbackFileName = "caydex_report.pdf"' not in flat:
        problems.append("the unknown-ticker fallback name changed")

    init = _flat(_block(code, "init(reportId: String,"))
    if "Self.directoryComponent(forReportId: reportId)" not in init:
        problems.append("the per-report folder is not derived from a sanitised report id")
    if "Self.pdfFileName(symbol: symbol, styleLabel: styleLabel)" not in init:
        problems.append("the file name no longer comes from the ticker and style")

    name = _flat(_block(code, "nonisolated static func pdfFileName("))
    for needle in ('"Caydex \\(ticker) \\(style) Analysis.pdf"',
                   '"Caydex \\(ticker) Analysis.pdf"',
                   "guard !ticker.isEmpty else { return fallbackFileName }"):
        if needle not in name:
            problems.append(f"pdfFileName lost {needle}")

    sanitise = _block(code, "nonisolated static func sanitizedFileNameComponent(")
    for needle in ('scalar == "/"', 'scalar == ":"', 'scalar == "\\\\"', "CharacterSet.controlCharacters"):
        if needle not in sanitise:
            problems.append(f"the file-name sanitiser no longer handles {needle}")

    folder = _block(code, "nonisolated static func directoryComponent(forReportId")
    if "scalar.isASCII" not in folder or '"/"' in folder:
        problems.append("a report id could climb out of tmp/report-pdfs")

    fetch = _block(code, "private func fetchPDF(generation gen: Int)")
    if "if isAbandoned(gen) { throw CancellationError() }" not in fetch:
        problems.append("a download landing after the viewer closed still writes a file")
    elif fetch.index("isAbandoned(gen)") > fetch.index("data.write(to:"):
        problems.append("the abandoned check runs after the write")
    if "reportDirectory.appendingPathComponent(fileName" not in fetch:
        problems.append("the PDF is not written inside the report's folder")

    load = _block(code, "func load() async {")
    if load.count("guard !isAbandoned(gen) else { return }") < 2:
        problems.append("an abandoned load can still write an error state")
    if load.count(".isCancellation else { return }") < 2:
        problems.append("a cancellation can still reach the error state")
    if "state = .error" in load:
        problems.append("load() writes an error state without logging it (use fail)")
    if load.count("fail(") != 2:
        problems.append("both the fetch and the regenerate failure must go through fail()")
    if load.count("AppError.from(") < 2:
        problems.append("an error bypasses AppError.from")
    if "isRecoverable(error)" not in load or "regenerateResearchReportPDF" not in load:
        problems.append("the regenerate-once path for REPORT_NOT_READY / DATA_INCOMPLETE is gone")
    if "Self.log.warning(" not in load or "self.reportId" not in load:
        problems.append("the first failure is not logged with the report id before regenerating")

    fail = _flat(_block(code, "private func fail(_ appError: AppError"))
    if "Self.log.error(" not in fail or "self.reportId" not in fail:
        problems.append("fail() does not log with the report id")
    if "canRetry: Self.offersRetry(appError.suggestedAction)" not in fail:
        problems.append("the Retry decision no longer follows the error's suggested action")

    retry = _flat(_block(code, "static func offersRetry(_ action: ErrorAction) -> Bool"))
    if "default" in retry:
        problems.append("offersRetry has a default arm: a new ErrorAction would not have to decide")
    yes = re.search(r"case ([^:]+): return true", retry)
    no = re.search(r"case ([^:]+): return false", retry)
    yes_set = {s.strip() for s in yes.group(1).split(",")} if yes else set()
    no_set = {s.strip() for s in no.group(1).split(",")} if no else set()
    if yes_set != {".retry", ".waitAndRetry", ".waitForConnection"}:
        problems.append(f"Retry is offered for {sorted(yes_set)}")
    if not {".goBack", ".signIn"} <= no_set:
        problems.append("a deleted report or an ended session still offers Retry")

    discard = _block(code, "func discardDownloadedPDF()")
    for needle in ("generation &+= 1", "retryTask?.cancel()", "removeItem(at: reportDirectory"):
        if needle not in discard:
            problems.append(f"discardDownloadedPDF lost {needle}")

    sweep = _block(code, "nonisolated static func removeCachedReportPDFs()")
    if "removeItem(at: rootDirectory" not in sweep:
        problems.append("the session-end sweep no longer removes tmp/report-pdfs")
    if "legacyFilePrefix" not in sweep:
        problems.append("the session-end sweep forgot the files older builds left")
    remove = _block(code, "nonisolated private static func removeItem(at url: URL")
    if "try?" in sweep or "try?" in remove:
        problems.append("a cleanup failure is swallowed with try?")
    if "catch" not in remove or "log.warning(" not in remove:
        problems.append("a cleanup failure is not logged")

    describe = _block(code, "private static func describe(_ error: Error) -> String")
    if _FORBIDDEN_IN_LOG.search(describe):
        problems.append("describe() prints the error's own description (a URLError's holds the URL)")
    for line in code.splitlines():
        if re.search(r"\blog\.(?:debug|info|notice|warning|error|fault)\(", line):
            hit = _FORBIDDEN_IN_LOG.search(line)
            if hit:
                problems.append(f"a log line prints {hit.group(0)!r}: {line.strip()}")
    return problems


def test_view_model_logs_names_cleans_up_and_gates_retry():
    assert _checked(_vm_problems, _VM.read_text()) == []


def test_view_model_guards_bite():
    src = _VM.read_text()
    mutations = [
        ('directoryName = "report-pdfs"', 'directoryName = "pdfs"'),
        ("if isAbandoned(gen) { throw CancellationError() }", ""),
        ("guard !isAbandoned(gen) else { return }", ""),
        ("canRetry: Self.offersRetry(appError.suggestedAction)", "canRetry: true"),
        ("case .signIn, .goBack, .fixInput, .upgrade, .contactSupport:\n            return false",
         "default:\n            return false"),
        ("case .retry, .waitAndRetry, .waitForConnection:", "case .retry, .waitAndRetry, .waitForConnection, .goBack:"),
        ("        retryTask?.cancel()\n        retryTask = nil\n", ""),
        ("removeItem(at: rootDirectory", "removeItem(at: FileManager.default.temporaryDirectory"),
        ("            try fm.removeItem(at: url)\n", "            try? fm.removeItem(at: url)\n"),
        ('"Caydex \\(ticker) \\(style) Analysis.pdf"', '"caydex_report_\\(ticker).pdf"'),
        ('if scalar == "/" || scalar == ":" || scalar == "\\\\" {', 'if scalar == ":" {'),
        ("scalar.isASCII && (", "("),
        ("failed: \\(cause, privacy: .public)", "failed: \\(String(describing: error), privacy: .public)"),
        ('Self.log.error("report PDF \\(self.reportId, privacy: .public) ',
         'Self.log.error("report PDF '),
    ]
    for old, new in mutations:
        assert old in src, f"mutation target drifted: {old!r}"
        assert _checked(_vm_problems, src.replace(old, new)), f"the guard did not notice: {old!r} -> {new!r}"
    # A fix kept only in a comment does not count.
    reverted = src.replace("if isAbandoned(gen) { throw CancellationError() }",
                           "// if isAbandoned(gen) { throw CancellationError() }")
    assert _checked(_vm_problems, reverted)


# ── 2. ReportPDFView ──────────────────────────────────────────────────

#: The share licence rule (`test_ios_share_payload.py`): no market data in a share.
_MARKET_DATA_RE = re.compile(
    r"formatted(?:Price|Change|ChangePercent|MarketCap|Volume)|\b(?:last|current)?[pP]rice\b|"
    r"[cC]hangePercent|priceChange|priceLine|lastClose|marketCap|%")


def _view_problems(code: str) -> list[str]:
    problems: list[str] = []
    flat = _flat(code)
    if not re.search(
            r"init\(reportId: String, autoShare: Bool = false, symbol: String\? = nil, "
            r"companyName: String\? = nil, styleLabel: String\? = nil\)", flat):
        problems.append("the init no longer takes optional symbol / companyName / styleLabel after autoShare")
    if "ReportPDFViewModel(reportId: reportId, symbol: symbol, styleLabel: styleLabel)" not in flat:
        problems.append("the ViewModel is not told the ticker and style")

    body = _flat(_block(code, "var body: some View {"))
    if ".onDisappear { viewModel.discardDownloadedPDF() }" not in body:
        problems.append("the downloaded PDF is not removed when the viewer closes")
    if "ShareSheet(items: ShareContent.items(shareBody, attaching: [payload.url]))" not in body:
        problems.append("the share sheet no longer leads with the PDF and the named caption")

    caption = _block(code, "private var shareBody: String {")
    flat_caption = _flat(caption)
    for needle in ('let title = "Detailed Analysis"', '"\\(company) (\\(ticker)) · \\(title)"',
                   '"\\(ticker) · \\(title)"', "return company.isEmpty ? title"):
        if needle not in flat_caption:
            problems.append(f"the caption lost {needle}")
    hit = _MARKET_DATA_RE.search(caption)
    if hit:
        problems.append(f"the caption carries market data: {hit.group(0)!r}")

    content = _block(code, "private var content: some View {")
    if "case .error(let message, let canRetry):" not in content:
        problems.append("the error state no longer carries whether Retry makes sense")
    gated = _block(content, "if canRetry {") if "if canRetry {" in content else ""
    if content.count('Button("Retry")') != 1 or 'Button("Retry")' not in gated:
        problems.append("Retry is shown for every error (a deleted report retried forever)")
    if "viewModel.retry()" not in gated:
        problems.append("Retry starts an untracked Task the dismissal cannot cancel")
    return problems


def test_viewer_names_the_share_gates_retry_and_cleans_up():
    assert _checked(_view_problems, _VIEW.read_text()) == []


def test_viewer_guards_bite():
    src = _VIEW.read_text()
    mutations = [
        ("        .onDisappear { viewModel.discardDownloadedPDF() }\n", ""),
        ("                if canRetry {\n", "                if true {\n"),
        ("viewModel.retry()", "Task { await viewModel.load() }"),
        ('let title = "Detailed Analysis"', 'let title = "Detailed Analysis \\(currentPrice)"'),
        ('"\\(company) (\\(ticker)) · \\(title)"', '"\\(company) (\\(ticker)) · \\(title) · 2.1%"'),
        ("ShareContent.items(shareBody,", 'ShareContent.items("Detailed Analysis",'),
        ("         styleLabel: String? = nil) {", "         styleLabel: String) {"),
        ("case .error(let message, let canRetry):", "case .error(let message, _):"),
    ]
    for old, new in mutations:
        assert old in src, f"mutation target drifted: {old!r}"
        assert _checked(_view_problems, src.replace(old, new)), f"the guard did not notice: {old!r} -> {new!r}"


def test_the_held_call_site_still_compiles_against_the_new_init():
    """TickerReportView is edited by another session; its call must stay a label-ordered
    subset of the new init (reportId, autoShare, symbol, companyName, styleLabel)."""
    code = _strip_comments(_TICKER_REPORT_VIEW.read_text())
    calls = [m.end() for m in re.finditer(r"\bReportPDFView\(", code)]
    assert calls, "TickerReportView no longer opens ReportPDFView"
    order = ["reportId", "autoShare", "symbol", "companyName", "styleLabel"]
    for start in calls:
        depth, i = 1, start
        while depth:
            depth += {"(": 1, ")": -1}.get(code[i], 0)
            i += 1
        args = code[start : i - 1]
        labels = re.findall(r"(?:^|,)\s*([A-Za-z_]\w*)\s*:", args)
        assert labels and labels[0] == "reportId", args
        positions = [order.index(label) for label in labels]
        assert positions == sorted(positions) and len(set(positions)) == len(positions), labels


# ── 3. Revenue segment YoY ────────────────────────────────────────────


def _revenue_problems(code: str) -> list[str]:
    problems: list[str] = []
    growth = _flat(_block(code, "var formattedGrowth: String {"))
    if "Self.signedOneDecimalPercent(growth * 100)" not in growth:
        problems.append("formattedGrowth no longer prints through the sign-from-printed-value rule")
    if re.search(r'growth\s*>=\s*0\s*\?\s*"\+"', growth) or "%@%.1f" in growth:
        problems.append("the sign is taken from the UNROUNDED growth again (-0.0%)")
    for tier in ("if growth >= 0.40", "else if growth >= -0.05", "else if growth >= -0.20"):
        if tier not in growth:
            problems.append(f"the tier words no longer read the unrounded rate ({tier})")
    helper = _flat(_block(code, "static func signedOneDecimalPercent(_ percent: Double) -> String {"))
    for needle in ('Double(String(format: "%.1f", percent))', "+ 0.0", '"%+.1f%%"'):
        if needle not in helper:
            problems.append(f"signedOneDecimalPercent lost {needle}")
    if ".rounded(" in helper:
        problems.append("signedOneDecimalPercent rounds with .rounded(), which is not the PDF's rounding")
    return problems


def test_segment_yoy_takes_its_sign_from_the_printed_value():
    assert _checked(_revenue_problems, _REVENUE.read_text()) == []


def test_segment_yoy_guards_bite():
    src = _REVENUE.read_text()
    old = "        let percentString = Self.signedOneDecimalPercent(growth * 100)\n"
    assert old in src
    reverted = src.replace(old, (
        "        let percentage = growth * 100\n"
        '        let sign = growth >= 0 ? "+" : ""\n'
        '        let percentString = String(format: "%@%.1f%%", sign, percentage)\n'
        "        // Self.signedOneDecimalPercent(growth * 100)\n"))
    assert _checked(_revenue_problems, reverted)
    for a, b in [("?? percent) + 0.0", "?? percent)"), ("if growth >= 0.40", "if (growth * 1000).rounded() / 1000 >= 0.40"),
                 ('Double(String(format: "%.1f", percent))', "((percent * 10).rounded() / 10)")]:
        assert a in src
        assert _checked(_revenue_problems, src.replace(a, b, 1)), (a, b)


def _pdf_pct():
    """The REAL `pct` macro from the PDF template, rendered by Jinja."""
    tpl = _TEMPLATE.read_text()
    m = re.search(r"\{%\s*macro pct\(.*?\{%\s*endmacro\s*%\}", tpl, flags=re.DOTALL)
    assert m, "report.html no longer defines the pct macro this parity test compares against"
    template = jinja2.Environment().from_string(m.group(0) + "{{ pct(v) }}")
    return lambda v: template.render(v=v)


def _swift_signed_one_decimal(p: float) -> str:
    """Twin of `RevenueSegment.signedOneDecimalPercent` (pinned by the scan above)."""
    shown = float("%.1f" % p) + 0.0
    return "%+.1f%%" % shown


def _old_swift_rule(p: float) -> str:
    return ("+" if p >= 0 else "") + "%.1f%%" % p


def _half_away_rule(p: float) -> str:
    shown = math.copysign(math.floor(abs(p * 10) + 0.5), p) / 10 + 0.0
    return "%+.1f%%" % shown


_YOY_SWEEP = [-0.04, 0.04, -1e-8, 1e-8, -0.049999, -0.05, 0.05, 0.25, 0.35, -0.35, 1.45, 2.675,
              33.6, -15.0, 150.25, -99.96, 0.0, -0.0, 12345.65, -0.0004]


@pytest.mark.parametrize("p", _YOY_SWEEP)
def test_segment_yoy_matches_the_pdf_pct_macro(p):
    assert _swift_signed_one_decimal(p) == _pdf_pct()(p)


def test_the_old_and_the_half_away_rules_both_break_parity():
    pdf = _pdf_pct()
    # The bug: a -0.04% decline read "-0.0%" in the app and "+0.0%" in the PDF.
    assert _old_swift_rule(-0.04) == "-0.0%" and pdf(-0.04) == "+0.0%"
    # Why not `(x * 10).rounded() / 10`: 0.35 is just below the tie in binary, but x * 10 is
    # exactly 3.5, so it rounds up where the PDF (and "%.1f") round down.
    assert _half_away_rule(0.35) == "+0.4%" and pdf(0.35) == "+0.3%"


# ── 4. Institutions empty state ───────────────────────────────────────


def _consensus_problems(code: str) -> list[str]:
    problems: list[str] = []
    gate = _flat(_block(code, "private var hasInstitutionalData: Bool {"))
    if "smartMoneyHasActivity || legacyFlowHasActivity" not in gate:
        problems.append("hasInstitutionalData is not the one activity predicate")
    if "isEmpty" in gate:
        problems.append("hasInstitutionalData counts rows again (all-zero rows drew an empty axis)")
    smart = _flat(_block(code, "private var smartMoneyHasActivity: Bool {"))
    if "flowData.contains(where: { $0.hasActivity })" not in smart:
        problems.append("smart-money activity is no longer read from hasActivity")
    legacy = _flat(_block(code, "private var legacyFlowHasActivity: Bool {"))
    if "hedgeFundFlowData.contains(where: { $0.buyVolume > 0 || $0.sellVolume > 0 })" not in legacy:
        problems.append("legacy activity is no longer read from the volumes")
    content = _flat(_block(code, "private var hedgeFundFlowContent: some View {"))
    if "} else if legacyFlowHasActivity {" not in content:
        problems.append("the legacy chart branch does not use the same predicate")
    if "hedgeFundPriceData.isEmpty" in content or "hedgeFundFlowData.isEmpty" in content:
        problems.append("the legacy chart branch is gated on array length again")
    section = _block(code, "private var hedgeFundsSection: some View {")
    if '"No recent institutional trading activity."' not in section or "if hasInstitutionalData {" not in section:
        problems.append("the empty-state line is no longer behind hasInstitutionalData")
    return problems


def test_institutions_use_one_activity_predicate():
    assert _checked(_consensus_problems, _CONSENSUS.read_text()) == []


def test_institutions_guards_bite():
    src = _CONSENSUS.read_text()
    mutations = [
        ("        smartMoneyHasActivity || legacyFlowHasActivity\n",
         "        smartMoneyHasActivity || (!consensus.hedgeFundPriceData.isEmpty && !consensus.hedgeFundFlowData.isEmpty)\n"),
        ("} else if legacyFlowHasActivity {",
         "} else if !consensus.hedgeFundPriceData.isEmpty && !consensus.hedgeFundFlowData.isEmpty {"),
        ("$0.buyVolume > 0 || $0.sellVolume > 0", "$0.hasActivity"),
    ]
    for old, new in mutations:
        assert old in src, f"mutation target drifted: {old!r}"
        assert _checked(_consensus_problems, src.replace(old, new)), f"the guard did not notice: {old!r}"


def _institutions_have_data(smart_rows, legacy_rows) -> bool:
    """Twin of the Swift predicate, the rule the PDF must use too. A smart-money row without
    `has_activity` falls back to its volumes, as `SmartMoneyFlowDataPointDTO.toDisplayModel`
    does; a legacy row's activity is always read from its volumes."""
    def active_volumes(r):
        return (r.get("buy_volume") or 0) > 0 or (r.get("sell_volume") or 0) > 0

    def smart_active(r):
        flag = r.get("has_activity")
        return flag if flag is not None else active_volumes(r)

    smart = any(smart_active(r) for r in (smart_rows or []))
    legacy = any(active_volumes(r) for r in (legacy_rows or []))
    return smart or legacy


def test_the_predicate_on_the_collectors_shapes():
    zero_legacy = [{"month": f"{m:02d}/2025", "buy_volume": 0.0, "sell_volume": 0.0} for m in range(1, 13)]
    quiet_smart = [{"month": "Q1", "has_activity": False, "buy_volume": 0, "sell_volume": 0}] * 8
    # Holders read failed (no smart money) or no quarter had a 13F row: twelve zero legacy rows.
    assert _institutions_have_data(None, zero_legacy) is False
    assert _institutions_have_data(quiet_smart, zero_legacy) is False
    assert _institutions_have_data([], []) is False
    # Real activity on either side.
    assert _institutions_have_data(quiet_smart[:7] + [{"has_activity": True}], zero_legacy) is True
    assert _institutions_have_data(None, zero_legacy[:11] + [{"buy_volume": 0.0, "sell_volume": 1.2}]) is True
    # A smart-money row stored without has_activity reads its volumes, like the iOS DTO.
    assert _institutions_have_data([{"buy_volume": 0.4, "sell_volume": 0.0}], zero_legacy) is True
    assert _institutions_have_data([{"buy_volume": 0.0, "sell_volume": 0.0}], zero_legacy) is False
    # An explicit has_activity=False wins over volumes (a suppressed quarter keeps its counts).
    assert _institutions_have_data([{"has_activity": False, "buy_volume": 3.0}], zero_legacy) is False
    # The old Swift gate ("both legacy arrays non-empty") said True for the dead shape.
    twelve_prices = [{"month": f"{m:02d}/2025", "price": 10.0 + m} for m in range(1, 13)]
    old_gate = bool(twelve_prices) and bool(zero_legacy)
    assert old_gate is True and _institutions_have_data(None, zero_legacy) is False


# ── 5. Growth chart YoY label ─────────────────────────────────────────


def _growth_problems(code: str) -> list[str]:
    problems: list[str] = []
    fmt = _flat(_block(code, "private func fmtYoY(_ v: Double) -> String {"))
    shown = _flat(_block(code, "private func shownYoY(_ v: Double) -> Double {"))
    if 'String(format: format + "%%", shownYoY(v))' not in fmt:
        problems.append("fmtYoY no longer prints the shown (rounded, +0.0) value")
    for needle in ('let format = abs(v) >= 100 ? "%.0f" : "%.1f"',
                   "return (Double(String(format: format, v)) ?? v) + 0.0"):
        if needle not in shown:
            problems.append(f"shownYoY lost {needle}")
    # The label's colour reads the PRINTED sign: -0.04 prints "0.0%" and must not be red.
    labels = _flat(_block(code, "private func yoyPercentageLabels("))
    if "shownYoY($0) >= 0 ? AppColors.bullish : AppColors.bearish" not in labels:
        problems.append("the YoY label colour no longer follows the printed value")
    return problems


def test_growth_chart_yoy_label_has_no_negative_zero():
    assert _checked(_growth_problems, _GROWTH.read_text()) == []


def test_growth_chart_guards_bite():
    src = _GROWTH.read_text()
    assert _checked(_growth_problems, src) == []
    old = "        return (Double(String(format: format, v)) ?? v) + 0.0\n"
    assert src.count(old) == 1
    assert _checked(_growth_problems, src.replace(old, "        return v\n"))
    assert _checked(_growth_problems, src.replace(old, "        // " + old.strip() + "\n        return v\n"))
    colour = "shownYoY($0) >= 0 ? AppColors.bullish : AppColors.bearish"
    assert src.count(colour) == 1
    assert _checked(_growth_problems, src.replace(colour, "$0 >= 0 ? AppColors.bullish : AppColors.bearish"))
    printed = 'String(format: format + "%%", shownYoY(v))'
    assert src.count(printed) == 1
    assert _checked(_growth_problems, src.replace(printed, 'String(format: format + "%%", v)'))


def _swift_fmt_yoy(v: float) -> str:
    """Twin of `GrowthChartView.fmtYoY` (pinned above): the PDF chart label must equal it."""
    fmt = "%.0f" if abs(v) >= 100 else "%.1f"
    shown = float(fmt % v) + 0.0
    return (fmt % shown) + "%"


@pytest.mark.parametrize("v, want", [
    (-0.4, "-0.4%"), (0.3, "0.3%"), (33.6, "33.6%"), (150.2, "150%"), (-150.2, "-150%"),
    (-0.04, "0.0%"), (-0.0, "0.0%"), (0.0, "0.0%"), (-1e-9, "0.0%"), (-99.96, "-100.0%"),
    (-4325.4, "-4325%"),
])
def test_growth_chart_yoy_label_values(v, want):
    assert _swift_fmt_yoy(v) == want
    # The old rule printed the minus on a value that rounds to zero.
    if want == "0.0%" and math.copysign(1.0, v) < 0:
        assert ("%.1f%%" % v) == "-0.0%"
