"""Source-scan guards for the stock detail screen's on-disk snapshot (instant re-open).

`TickerDetailSnapshotStore` keeps the last good answers of a ticker's detail screen on disk, per
account, so a re-open after a relaunch paints at once and then refreshes as before. A snapshot is
an OLD answer, so every rule below is about never showing it as a live one, never keeping an
answer the server said was partial, and never letting it outlive the session or leak:

1. It lives in the app's own Caches folder, NEVER the App Group (the widget extension's shared
   container travels with it and would hand one account's detail data to another process).
2. Never a stale price as live: the overview is painted with every quote-derived key statistic
   and every performance period withheld ("—"), no chart, no benchmark row and no delisting; the
   analyst card withholds the current price and the upside; the five non-earnings Financials
   sections paint only beside a kept earnings part whose next report day has not arrived.
3. An overview the server marked incomplete (`incomplete_sections`) and holders it marked
   degraded are never cached in memory and never persisted.
4. It is cleared when a session ends (auth.md §7), re-bound on an account switch, and purged by
   Settings › Clear Cache.
5. The store class carries `nonisolated deinit {}` (ios-swiftui.md, the Swift 6.3 optimizer bug).

No Swift is compiled here. Comments are stripped before every scan, every scan is brace-bound to
the declaration it means, and `test_each_mutation_is_killed` re-breaks each rule in memory to
prove the guard goes red (testing.md §3).
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_IOS = _ROOT / "frontend" / "ios" / "ios"
_SNAPSHOT = _IOS / "Core" / "Repositories" / "TickerDetailSnapshot.swift"
_STORE = _IOS / "Core" / "Repositories" / "TickerDetailSnapshotStore.swift"
_REPO = _IOS / "Core" / "Repositories" / "StockRepository.swift"
_VM = _IOS / "ViewModels" / "TickerDetailViewModel.swift"
_MODELS = _IOS / "Models" / "TickerDetailModels.swift"
_OVERVIEW_DTO = _IOS / "Models" / "StockOverviewResponseModels.swift"
_APP_STATE = _IOS / "Core" / "State" / "AppState.swift"
_SETTINGS = _IOS / "Views" / "Screens" / "AppSettingsView.swift"
_PERF_ITEM = _IOS / "Views" / "Molecules" / "PerformanceItem.swift"
_TARGET_RANGE = _IOS / "Views" / "Molecules" / "PriceTargetRange.swift"
_RELATED_CARD = _IOS / "Views" / "Molecules" / "RelatedTickerCard.swift"
_VIEW = _IOS / "Views" / "Screens" / "TickerDetailView.swift"
_OVERVIEW_SERVICE = _ROOT / "backend" / "app" / "services" / "stock_overview_service.py"

# In-memory source overrides, used ONLY by the mutation test.
_OVERRIDES: dict[Path, str] = {}


def _strip_swift_comments(src: str) -> str:
    """Drop block comments, whole-line `//` comments and trailing `//` tails (a tail needs
    leading whitespace, so a `https://` inside a string survives)."""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for line in src.splitlines():
        if line.lstrip().startswith("//"):
            continue
        out.append(re.sub(r"\s//.*$", "", line))
    return "\n".join(out)


def _raw(path: Path) -> str:
    if path in _OVERRIDES:
        return _OVERRIDES[path]
    assert path.exists(), f"expected to exist: {path}"
    return path.read_text(encoding="utf-8")


def _code(path: Path) -> str:
    return _strip_swift_comments(_raw(path))


def _balanced(src: str, start: int, open_ch: str, close_ch: str, what: str) -> str:
    depth = 0
    for i in range(start, len(src)):
        if src[i] == open_ch:
            depth += 1
        elif src[i] == close_ch:
            depth -= 1
            if depth == 0:
                return src[start:i + 1]
    raise AssertionError(f"unbalanced {open_ch}{close_ch} after `{what}`")


def _block(src: str, header: str) -> str:
    """The brace-balanced body after the ONLY occurrence of `header` (which ends in `{`)."""
    assert src.count(header) == 1, f"expected exactly one `{header}`, found {src.count(header)}"
    return _balanced(src, src.index(header) + len(header) - 1, "{", "}", header)


def _case(block: str, case_header: str) -> str:
    """The text of one `case .x(let d):` arm, up to the next `case .` at any depth."""
    assert block.count(case_header) == 1, f"expected exactly one `{case_header}`"
    start = block.index(case_header) + len(case_header)
    nxt = block.find("case .", start)
    return block[start: nxt if nxt != -1 else len(block)]


# ---------------------------------------------------------------------------
# 1. Never in the App Group
# ---------------------------------------------------------------------------

_APP_GROUP_TOKENS = ("containerURL(", "appGroupIdentifier", "UserDefaults(suiteName", "WidgetSharedConfig")


def test_the_snapshot_never_lives_in_the_app_group():
    store = _code(_STORE)
    assert "final class TickerDetailSnapshotStore {" in store, "store class not found — re-derive"
    assert ".cachesDirectory" in store, (
        "the ticker snapshot no longer lives in the app's own Caches folder")
    for path in (_STORE, _SNAPSHOT):
        code = _code(path)
        for token in _APP_GROUP_TOKENS:
            assert token not in code, (
                f"{path.name} names `{token}` — the ticker detail snapshot must never live in the "
                "App Group (the widget extension's shared container)")


def test_the_store_class_has_an_explicit_nonisolated_deinit():
    body = _block(_code(_STORE), "final class TickerDetailSnapshotStore {")
    assert "func clearForEndedSession()" in body, "not the store class — re-derive this scan"
    assert re.search(r"\bnonisolated\s+deinit\s*\{\s*\}", body), (
        "TickerDetailSnapshotStore lost its `nonisolated deinit {}`")


# ---------------------------------------------------------------------------
# 2. Never a stale price as live
# ---------------------------------------------------------------------------

def _backend_quote_labels() -> set[str]:
    tree = ast.parse(_OVERVIEW_SERVICE.read_text(encoding="utf-8"))
    found: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in ("_KEY_FACTS_INTRADAY", "_KEY_FACTS_NEEDS_PRICE"):
                value = node.value
                if isinstance(value, ast.Call):  # frozenset({...})
                    value = value.args[0]
                found[name] = set(ast.literal_eval(value))
    assert set(found) == {"_KEY_FACTS_INTRADAY", "_KEY_FACTS_NEEDS_PRICE"}, (
        f"backend quote-derived key-stat sets not found, got {sorted(found)} — re-derive")
    return found["_KEY_FACTS_INTRADAY"] | found["_KEY_FACTS_NEEDS_PRICE"]


def _swift_quote_labels() -> set[str]:
    code = _code(_SNAPSHOT)
    header = "static let quoteDerivedKeyStatLabels: Set<String> = ["
    assert code.count(header) == 1, "quoteDerivedKeyStatLabels not found — re-derive"
    literal = _balanced(code, code.index(header) + len(header) - 1, "[", "]", header)
    return set(re.findall(r'"([^"]+)"', literal))


def test_every_quote_derived_key_stat_is_withheld():
    backend = _backend_quote_labels()
    swift = _swift_quote_labels()
    assert backend, "empty backend set — vacuous"
    missing = backend - swift
    assert not missing, (
        f"a snapshot would paint these price-derived key statistics as live: {sorted(missing)}")
    assert "52-Week % Range" in swift, "the 52-week range position moves with the price"


def test_the_overview_blanking_withholds_every_quote_field():
    code = _code(_SNAPSHOT)
    body = _block(code, "static func blankingQuoteFields(_ data: TickerDetailData) -> TickerDetailData {")
    for needle, why in (
        ("withheld.valueWithheld = true", "performance periods are not withheld"),
        ("currentPrice: 0", "the current price is carried"),
        ("changeKnown: false", "the day change is carried"),
        ("chartPricePoints: []", "the price chart is carried"),
        ("benchmarkSummary: nil", "the benchmark row is carried"),
        ("delisting: nil", "the delisting label is carried"),
        ("keyStatistics: data.keyStatistics.map { blankedIfQuoteDerived($0) }", "flat key stats are not blanked"),
        ("group.statistics.map { blankedIfQuoteDerived($0) }", "grouped key stats are not blanked"),
        ("withheld.quoteWithheld = true", "People Also Check prices and moves are not withheld"),
        ("relatedTickers: related,", "People Also Check is painted from the stored quotes"),
        ("profile.sectorPerformanceKnown = false", "the profile's sector move is carried"),
        ("companyProfile: profile,", "the profile is painted with its stored sector move"),
        ("sector.sectorPerformanceKnown = false", "the sector card's day move is carried"),
        ("sectorIndustry: sector,", "the sector card is painted with its stored day move"),
    ):
        assert needle in body, f"blankingQuoteFields(TickerDetailData): {why}"
    blank = _block(code, "private static func blankedIfQuoteDerived(_ stat: KeyStatistic) -> KeyStatistic {")
    assert "guard quoteDerivedKeyStatLabels.contains(stat.label) else { return stat }" in blank
    assert 'value: "—"' in blank, "a quote-derived key statistic keeps its old value"


def test_the_analyst_blanking_withholds_the_current_price_and_upside():
    body = _block(_code(_SNAPSHOT),
                  "static func blankingQuoteFields(_ data: AnalystRatingsData) -> AnalystRatingsData {")
    assert "out.quoteFieldsWithheld = true" in body, "the analyst upside is painted from an old price"
    assert "out.priceTarget.currentPriceWithheld = true" in body, (
        "the analyst current price is painted from an old quote")


def test_the_withheld_flags_render_as_a_dash():
    models = _code(_MODELS)
    period = _block(models, "struct PerformancePeriod: Identifiable {")
    assert 'guard !valueWithheld else { return "—" }' in _block(period, "var formattedChange: String {"), (
        "PerformancePeriod.formattedChange ignores valueWithheld")
    assert "guard !valueWithheld else { return nil }" in _block(period, "var formattedVsMarket: String? {"), (
        "PerformancePeriod.formattedVsMarket ignores valueWithheld")
    target = _block(models, "struct AnalystPriceTarget {")
    for header in ("var formattedCurrent: String {", "var formattedUpside: String {"):
        assert 'guard !currentPriceWithheld else { return "—" }' in _block(target, header), (
            f"AnalystPriceTarget.{header.split()[1]} ignores currentPriceWithheld")
    ratings = _block(models, "struct AnalystRatingsData {")
    assert 'guard !quoteFieldsWithheld else { return "—" }' in _block(ratings, "var formattedUpside: String {"), (
        "AnalystRatingsData.formattedUpside ignores quoteFieldsWithheld")
    assert "period.valueWithheld ? AppColors.textMuted" in _code(_PERF_ITEM), (
        "PerformanceItem paints a withheld period in gain/loss ink")
    assert "if !priceTarget.currentPriceWithheld {" in _code(_TARGET_RANGE), (
        "PriceTargetRange draws the current-price marker from an old quote")
    related = _block(models, "struct RelatedTicker: Identifiable {")
    for header in ("var formattedPrice: String {", "var formattedChange: String {"):
        assert 'guard !quoteWithheld else { return "—" }' in _block(related, header), (
            f"RelatedTicker.{header.split()[1]} ignores quoteWithheld")
    color = _block(_code(_RELATED_CARD), "private var changeColor: Color {")
    assert "if ticker.quoteWithheld { return AppColors.textMuted }" in color, (
        "RelatedTickerCard paints a withheld move in gain/loss ink")


_FIVE_SECTIONS = ("growthData =", "profitPowerData =", "revenueBreakdownData =",
                  "healthCheckData =", "signalOfConfidenceData =")


def test_the_paint_never_puts_a_snapshot_into_a_live_slot():
    body = _block(_code(_VM), "private func paintSnapshot(_ snapshot: TickerDetailSnapshot) {")
    assert "snapshotPaintedParts[.overview]" in body, "not paintSnapshot — re-derive this scan"
    assert not re.search(r"\btickerData\s*=(?!=)", body), (
        "paintSnapshot writes tickerData — a snapshot overview would be shown as the live quote")
    assert "snapshotOverview = TickerDetailSnapshot.blankingQuoteFields(" in body, (
        "the snapshot overview is painted without its quote fields withheld")
    assert "analystRatingsData = TickerDetailSnapshot.blankingQuoteFields(" in body, (
        "the snapshot analyst card is painted without its current price withheld")
    gate = _block(body, "if snapshot.financialSectionsMayPaint {")
    outside = body.replace(gate, "")
    for assign in _FIVE_SECTIONS:
        assert assign not in outside, f"`{assign}` is painted outside the earnings report-day gate"
        assert assign in gate, f"`{assign}` is not painted inside the earnings report-day gate"


def test_the_five_sections_wait_for_a_kept_earnings_part_before_its_report_day():
    body = _block(_code(_SNAPSHOT), "var financialSectionsMayPaint: Bool {")
    assert "guard let earnings else { return false }" in body, (
        "the five sections paint with no earnings part to check the report day against")
    assert "return !earnings.value.nextEarningsDayHasArrived()" in body, (
        "the five sections paint after a new report day has made them stale")


_GATED_PARTS = ("growth", "profitPower", "revenueBreakdown", "healthCheck", "signalOfConfidence")


def test_each_section_was_kept_after_the_latest_report_day():
    """A section kept BEFORE a report (its later live refresh failed, so the old copy stayed
    in the file) must not paint beside an earnings part that holds the reported quarter."""
    code = _code(_SNAPSHOT)
    body = _block(code, "func financialPartMayPaint(stampedAt: Date) -> Bool {")
    assert "guard financialSectionsMayPaint, let earnings," in body, (
        "a section's own check skips the next-report-day gate")
    assert "let lastReport = Self.latestReportDay(earnings.value) else { return false }" in body, (
        "a section paints when no report day is known to check it against")
    assert "return Self.utcDay(stampedAt) > lastReport" in body, (
        "a section kept before the latest report day paints beside the reported quarter")
    latest = _block(code, "static func latestReportDay(_ earnings: EarningsDTO) -> String? {")
    assert "guard q.actualValue != nil, let raw = q.reportDate" in latest, (
        "the latest report day counts a quarter that has not reported")
    gate = _block(_block(_code(_VM), "private func paintSnapshot(_ snapshot: TickerDetailSnapshot) {"),
                  "if snapshot.financialSectionsMayPaint {")
    for part in _GATED_PARTS:
        arm = re.search(rf"if let p = snapshot\.{part},[^{{]*\{{", gate)
        assert arm, f"the snapshot {part} arm is not found inside the gate — re-derive"
        assert "snapshot.financialPartMayPaint(stampedAt: p.stampedAt)" in arm.group(0), (
            f"the snapshot {part} paints without checking it was kept after the latest report day")


def test_an_earnings_part_with_an_uncertain_next_date_keeps_a_short_window():
    code = _code(_SNAPSHOT)
    tier = _block(code, "func filteringTier(entitlement: String?, now: Date) -> TickerDetailSnapshot {")
    assert ("out.earnings = live(earnings).flatMap { Self.earningsWindowHolds($0, now: now) ? $0 : nil }"
            in tier), "the earnings part keeps the full 96 h window whatever its next date"
    body = _block(code, "static func earningsWindowHolds(_ part: Part<EarningsDTO>, now: Date) -> Bool {")
    assert "let nextDay = utcDate(String(next.date.prefix(10))) else { return shortWindow }" in body, (
        "an earnings part with no next report date keeps the full 96 h window")
    assert "if next.isConfirmed { return true }" in body
    assert "return soon ? shortWindow : true" in body, (
        "an earnings part with a close, only projected next date keeps the full 96 h window")


# ---------------------------------------------------------------------------
# 2b. A failed refresh under a snapshot card is told, with a retry; the chat is told too
# ---------------------------------------------------------------------------

_NOTICES = (
    ("viewModel.analysisSnapshotLabel", "viewModel.snapshotRefreshFailed([.analyst, .technical])",
     "viewModel.retryAnalysisRefresh()"),
    ("viewModel.financialsSnapshotLabel",
     "viewModel.snapshotRefreshFailed(TickerDetailSnapshotPart.financialSections)",
     "viewModel.retryFinancials()"),
    ("viewModel.snapshotLabel(.holders)", "viewModel.snapshotRefreshFailed([.holders])",
     "viewModel.reloadHolders()"),
)


def test_a_failed_refresh_under_a_snapshot_card_is_told_with_a_retry():
    vm = _code(_VM)
    landed = _block(vm, "private func markLiveLanded(_ part: TickerDetailSnapshotPart) {")
    assert "liveFailedParts.remove(part)" in landed, "a live answer leaves its part marked failed"
    holders = _block(vm, "keepDataOnFailure: Bool = false) async {")
    assert "markLiveFailed(.holders)" in holders, "a failed holders refresh is not recorded"
    analysis = _block(vm, "private func fetchAnalystAnalysis(_ ticker: String) async {")
    assert "markLiveFailed(.analyst)" in analysis, "a failed analyst refresh is not recorded"
    assert "markLiveFailed(.technical)" in analysis, "a failed technical refresh is not recorded"
    settle = _block(vm, "private func fetchFinancialSections(_ ticker: String) async {")
    assert "liveFailedParts.formUnion(failedParts)" in settle, "a failed Financials refresh is not recorded"
    retry = _block(vm, "func retryTechnicalAnalysis(keepingHeld: Bool = false) async {")
    assert "markLiveLanded(.technical)" in retry, "a successful technical retry keeps the snapshot label"
    paint = _block(vm, "private func paintSnapshot(_ snapshot: TickerDetailSnapshot) {")
    assert "holdersError = nil" in paint and "technicalUnavailableMessage = nil" in paint, (
        "a snapshot painted after a failed fetch leaves that failure's state behind")
    view = _code(_VIEW)
    for label, flag, retry_call in _NOTICES:
        assert view.count(label) == 1, f"expected one snapshot notice for {label} — re-derive"
        start = view.rfind("snapshotNotice(", 0, view.index(label))
        call = _balanced(view, start + len("snapshotNotice"), "(", ")", "snapshotNotice(")
        assert label in call, f"{label} is not inside its snapshotNotice call — re-derive"
        assert flag in call, f"the {label} notice says 'Refreshing.' after its refresh failed"
        assert retry_call in call, f"the {label} notice offers no retry after its refresh failed"


def test_the_chat_context_says_which_parts_are_from_the_snapshot():
    vm = _code(_VM)
    ctx = _block(vm, "var contextForCurrentTab: String? {")
    assert "if let note = snapshotContextNote(for: selectedTab) {" in ctx, (
        "Cay AI is grounded on snapshot-painted parts as if they were current")
    parts = _block(vm, "private static func snapshotContextParts(for tab: TickerDetailTab) "
                       "-> [TickerDetailSnapshotPart] {")
    for needle in ("[.analyst, .technical]", "TickerDetailSnapshotPart.financialSections", "[.holders]"):
        assert needle in parts, f"the chat context's snapshot note misses {needle}"


def test_a_plan_change_during_the_read_never_paints_the_old_plan():
    body = _block(_code(_VM), "private func startSnapshotPaint(_ ticker: String) {")
    assert "if AppActions.shared.currentEntitlementStamp != plan {" in body, (
        "a plan change during the snapshot read is not checked")
    assert "paintable.overview = nil" in body and "paintable.holders = nil" in body
    assert "self.paintSnapshot(paintable)" in body, (
        "the snapshot read under the old plan is painted as read")


def test_a_free_stamp_never_carries_paid_content():
    code = _code(_SNAPSHOT)
    shape = _block(code, "static func tierShapeProblem(_ capture: TickerDetailSnapshotCapture, "
                         "entitlement: String?) -> String? {")
    assert "guard entitlement == UserTier.free.rawValue else { return nil }" in shape
    assert ('$0.caydexEstimate?.status == "ok" && $0.caydexEstimateLocked != true'
            in _case(shape, "case .overview(let d):")), (
        "an unlocked Caydex estimate is painted under the Free plan")
    assert "return d.congressLocked == true ? nil :" in _case(shape, "case .holders(let d):"), (
        "unlocked Congress holders are painted under the Free plan")
    tier = _block(code, "func filteringTier(entitlement: String?, now: Date) -> TickerDetailSnapshot {")
    assert "Self.tierShapeProblem(capture(p.value), entitlement: entitlement) == nil" in tier, (
        "the paint does not check the plan-shaped part against the current plan")
    assert "TickerDetailSnapshot.tierShapeProblem(capture, entitlement: entitlement)" in _code(_STORE), (
        "the store keeps a plan-shaped part its plan stamp contradicts")


def test_a_discard_never_deletes_a_file_rewritten_since_the_read():
    store = _code(_STORE)
    read = _block(store, "directory: TickerDetailSnapshotDirectory, apiClient: APIClient\n"
                         "    ) async -> TickerDetailSnapshot? {")
    assert "readOnDiskTail(ticker: ticker, directory: directory)" in read, "not readAndDecode — re-derive"
    assert read.count("enqueueDelete(ticker: ticker") == 3, "readAndDecode's discards changed — re-derive"
    assert read.count("enqueueDelete(ticker: ticker, ifStamp: readStamp)") == 3, (
        "a discard after a read deletes whatever file is there by then")
    delete = _block(store, "ifStamp expected: TickerDetailSnapshotFileStamp? = nil\n    ) {")
    assert "if let expected, fileStamp(ticker: ticker, in: directory) != expected {" in delete, (
        "deleteTicker ignores the version the read found")


# ---------------------------------------------------------------------------
# 3. Incomplete overview / degraded holders: never cached, never persisted
# ---------------------------------------------------------------------------

def test_an_incomplete_overview_or_degraded_holders_is_never_persisted():
    code = _code(_SNAPSHOT)
    persist = _block(code, "func persistProblem(ticker: String) -> String? {")
    assert "if d.isIncomplete {" in _case(persist, "case .overview(let d):"), (
        "an overview the server marked incomplete would be persisted")
    assert "if d.isDegraded {" in _case(persist, "case .holders(let d):"), (
        "holders the server marked degraded would be persisted")
    assert "if d.nextEarningsDayHasArrived() {" in _case(persist, "case .earnings(let d):"), (
        "an earnings part past its next report day would be persisted")
    assert "guard capture.persistProblem(ticker: ticker) == nil else { return nil }" in code, (
        "a stored part is painted back without re-checking persistProblem")
    store = _code(_STORE)
    assert re.search(r"if let problem = capture\.persistProblem\(ticker: ticker\) \{[^{}]*return\s*\}", store), (
        "the store saves without refusing a part persistProblem names")


def test_the_repository_never_caches_an_incomplete_overview():
    body = _block(_code(_REPO), "func fetchStockOverview(ticker: String, range: String = \"3M\", "
                                "interval: String? = nil, extendedHours: Bool = false) async throws "
                                "-> RepositoryFetch<StockOverviewResponseDTO> {")
    assert body.count("setCache(") == 1, "fetchStockOverview caches on more than one path"
    assert re.search(r"else if response\.isIncomplete\s*\{[^{}]*\}\s*else\s*\{\s*setCache\(", body), (
        "fetchStockOverview caches an overview the server marked incomplete")


def test_the_repository_never_caches_degraded_holders():
    body = _block(_code(_REPO),
                  "func fetchHolders(ticker: String, forceRefresh: Bool) async throws "
                  "-> RepositoryFetch<HoldersResponseDTO> {")
    assert body.count("setCache(") == 1, "fetchHolders caches on more than one path"
    assert re.search(r"if response\.isDegraded\s*\{[^{}]*\}\s*else\s*\{\s*setCache\(cacheKey, value: response, "
                     r"ifEpoch: epoch,\s*maxAge: ServerBuildTime\.cacheCap\(asOf: response\.asOf\)\)", body), (
        "fetchHolders caches degraded holders, or a stale build without its ~60 s cap")


_AS_OF_DTOS = (
    "struct EarningsDTO: nonisolated Codable, FinancialsCacheable {",
    "struct GrowthResponseDTO: nonisolated Codable, FinancialsCacheable {",
    "struct ProfitPowerResponseDTO: nonisolated Codable, FinancialsCacheable {",
    "struct HealthCheckResponseDTO: nonisolated Codable, FinancialsCacheable {",
    "struct RevenueBreakdownDTO: nonisolated Codable, FinancialsCacheable {",
    "struct SignalOfConfidenceResponseDTO: nonisolated Codable, FinancialsCacheable {",
    "struct HoldersResponseDTO: nonisolated Codable {",
)


def test_the_dtos_carry_the_server_markers_optionally():
    overview = _block(_code(_OVERVIEW_DTO), "struct StockOverviewResponseDTO: nonisolated Decodable {")
    assert "let incompleteSections: [String]?" in overview
    assert 'case incompleteSections = "incomplete_sections"' in overview
    repo = _code(_REPO)
    for header in _AS_OF_DTOS:
        body = _block(repo, header)
        assert "let asOf: String?" in body, f"{header} lost its optional asOf"
        assert 'case asOf = "as_of"' in body, f"{header} does not map as_of"
    holders = _block(repo, "struct HoldersResponseDTO: nonisolated Codable {")
    assert "let degraded: [String]?" in holders and "var isDegraded: Bool {" in holders


# ---------------------------------------------------------------------------
# 4. Session end, account switch, Clear Cache
# ---------------------------------------------------------------------------

def test_the_snapshot_is_cleared_when_the_session_ends():
    discard = _block(_code(_APP_STATE), "private func discardDataForEndedSession() {")
    assert "LearnIdentityEpoch.bump()" in discard, "not discardDataForEndedSession — re-derive"
    assert "TickerDetailSnapshotStore.shared.clearForEndedSession()" in discard, (
        "a session end leaves the ended account's ticker snapshots on disk")
    clear = _block(_code(_STORE), "func clearForEndedSession() {")
    for needle in ("epoch &+= 1", "boundOwner = nil", "enqueueDeleteAll()"):
        assert needle in clear, f"TickerDetailSnapshotStore.clearForEndedSession lost `{needle}`"


def test_the_snapshot_is_rebound_after_an_account_switch():
    switch = _block(_code(_APP_STATE),
                    "if let userId, let previous = lastAuthenticatedUserId, previous != userId {")
    discard = switch.find("discardDataForEndedSession()")
    rebind = switch.find("TickerDetailSnapshotStore.shared.bindOwner(userId)")
    assert discard != -1, "not the account-switch block — re-derive"
    assert rebind > discard, (
        "the ticker snapshot store is not re-bound after the account-switch discard — every save "
        "would be refused for the rest of the process")


def test_clear_cache_purges_and_awaits_the_ticker_snapshot():
    body = _block(_code(_SETTINGS), "private func clearCache() {")
    assert "let tickerSnapshotPurge = TickerDetailSnapshotStore.shared.purgeCache()" in body, (
        "Settings › Clear Cache leaves the ticker detail snapshots on disk")
    assert "await tickerSnapshotPurge?.value" in body, "the cache size is recounted before the purge lands"
    purge = _block(_code(_STORE), "func purgeCache() -> Task<Void, Never>? {")
    assert "enqueueDeleteAll()" in purge and "epoch &+= 1" in purge


# ---------------------------------------------------------------------------
# 5. Cross-piece review fixes (2026-12-03): the snapshot settles, closes and survives
# ---------------------------------------------------------------------------

def test_a_legitimately_empty_live_answer_settles_its_snapshot_part():
    """An empty Health Check / Signal of Confidence answer with no failed data leg is the
    company's own record: it must settle the part (the snapshot card leaves, no "Refreshing."
    forever). Only an OUTAGE keeps the snapshot card."""
    vm = _code(_VM)
    hc = _block(vm, "private func fetchHealthCheck(_ ticker: String, generation: Int) async -> FinancialsFailure? {")
    hc_do = hc[: hc.index("} catch {")]
    assert "let healthCheckOutage = model.totalCount == 0 && !failedLegs.isEmpty" in hc_do
    assert "if !(healthCheckOutage && snapshotPaintedParts[.healthCheck] != nil) {" in hc_do, (
        "an empty Health Check answer keeps the snapshot card although no data leg failed")
    settled = re.search(r"\} else if !healthCheckOutage \{\s*markLiveLanded\(\.healthCheck\)\s*\}", hc_do)
    assert settled, "an empty, non-outage Health Check answer never settles its snapshot part"
    soc = _block(vm, "private func fetchSignalOfConfidence(_ ticker: String, generation: Int) async -> FinancialsFailure? {")
    soc_do = soc[: soc.index("} catch {")]
    assert ("let signalOutage = dto.cashFlowLegFailed || (dto.isEmptyPayload && !failedLegs.isEmpty)"
            in soc_do)
    assert "if !(signalOutage && snapshotPaintedParts[.signalOfConfidence] != nil) {" in soc_do, (
        "an empty Signal of Confidence answer keeps the snapshot card although no data leg failed")
    settled = re.search(r"\} else if !signalOutage \{\s*markLiveLanded\(\.signalOfConfidence\)\s*\}", soc_do)
    assert settled, "an empty, non-outage Signal of Confidence answer never settles its snapshot part"


def test_a_dropped_snapshot_holders_card_shows_the_loading_placeholder():
    body = _block(_code(_VM), "func refreshHoldersAfterEntitlementChange() async {")
    dropped = _block(body, "if snapshotPaintedParts[.holders] != nil {")
    assert "dropSnapshotPaint(.holders)" in dropped, "not the snapshot branch — re-derive"
    assert "isHoldersLoaded = false" in dropped and "holdersError = nil" in dropped, (
        "a dropped snapshot holders card leaves the tab saying the symbol has no ownership data")


_SLOT_CLEARS = (
    "case .overview: snapshotOverview = nil", "case .earnings: earningsData = nil",
    "growthData = nil", "profitPowerData = nil", "case .revenueBreakdown: revenueBreakdownData = nil",
    "healthCheckData = nil", "case .signalOfConfidence: signalOfConfidenceData = nil",
    "case .holders: holdersData = nil", "case .analyst: analystRatingsData = nil",
    "case .technical: technicalAnalysisData = nil",
)


def test_a_missing_symbol_closes_every_snapshot_part():
    vm = _code(_VM)
    phase = _block(vm, "private func runOverviewPhase(_ ticker: String) async -> Bool {")
    nf = _block(phase, "if case .notFound = AppError.from(error) {")
    assert "self.snapshotStore.forget(ticker: ticker, epoch: snapshotEpoch)" in nf
    assert "self.closeSnapshotForMissingSymbol()" in nf, (
        "a live 'no such symbol' drops only the overview's snapshot paint")
    close = _block(vm, "private func closeSnapshotForMissingSymbol() {")
    loop = _block(close, "for part in TickerDetailSnapshotPart.allCases where snapshotPaintedParts[part] != nil {")
    for clear in _SLOT_CLEARS:
        assert clear in loop, f"a missing symbol keeps its snapshot slot (`{clear}` absent)"
    assert "snapshotPaintedParts = [:]" in close
    assert "liveLandedParts.formUnion(TickerDetailSnapshotPart.allCases)" in close, (
        "a snapshot read landing after the 'no such symbol' paints the old cards back")


def test_the_financials_retry_clears_its_failed_parts_first():
    retry = _block(_code(_VM), "func retryFinancials() async {")
    clear = retry.find("liveFailedParts.subtract(TickerDetailSnapshotPart.financialSections)")
    run = retry.find("await fetchFinancialSections(tickerSymbol)")
    assert run != -1, "not retryFinancials — re-derive"
    assert clear != -1 and clear < run, (
        "the Financials snapshot notice keeps 'Couldn't refresh' while its retry runs")


def test_a_repeat_load_keeps_answered_empty_sections_settled():
    vm = _code(_VM)
    load = _block(vm, "func loadTickerData() {")
    keep = load.find("let answeredEmpty = financialsSectionsAnsweredEmpty()")
    unload = load.find("isFinancialsLoaded = false")
    reset = load.find("settledFinancialsSections = answeredEmpty")
    assert -1 not in (keep, unload, reset) and keep < unload < reset, (
        "a repeat load re-pends every Financials section and flashes a skeleton per empty one")
    fn = _block(vm, "private func financialsSectionsAnsweredEmpty() -> Set<FinancialsSection> {")
    assert "guard isFinancialsLoaded, !isRetryingFinancials else { return [] }" in fn, (
        "a partial run's settled set is carried into the next load")
    assert "guard !failed.contains(section.displayName) else { return false }" in fn, (
        "a FAILED section stays settled through the reload (no skeleton, no notice)")
    for case, slot in (("earnings", "earningsData"), ("growth", "growthData"),
                       ("revenueBreakdown", "revenueBreakdownData"), ("profitPower", "profitPowerData"),
                       ("healthCheck", "healthCheckData"), ("signalOfConfidence", "signalOfConfidenceData")):
        assert f"case .{case}: return {slot} == nil" in fn, f"{case} is carried while it has a card"


def test_a_pull_to_refresh_fences_only_its_own_symbol():
    repo = _code(_REPO)
    inv = _block(repo, "func invalidate(symbol: String, aliases: [String] = [], fenceEverySymbol: Bool = false) {")
    assert "for name in wanted { symbolInvalidatedAt[name] = invalidationCount }" in inv
    assert "if fenceEverySymbol { cacheEpoch &+= 1 }" in inv
    assert inv.count("cacheEpoch &+= 1") == 1, (
        "invalidate(symbol:) moves the repository-wide epoch on every pull-to-refresh")
    plan = _block(_code(_VM), "func refreshOverviewAfterEntitlementChange() async {")
    assert "stockRepository.invalidate(symbol: tickerSymbol, fenceEverySymbol: true)" in plan, (
        "a plan change leaves other tickers' old-plan answers in flight free to be cached")


def test_the_background_flush_holds_a_background_task_until_the_tail_lands():
    flush = _block(_code(_STORE), "func flushPending() {")
    begin = flush.find('app.beginBackgroundTask(withName: "caydex.ticker-snapshot.flush")')
    wait = flush.find("await tail.value")
    end = flush.rfind("app.endBackgroundTask(assertion)")
    assert -1 not in (begin, wait, end) and begin < wait < end, (
        "the background flush's disk writes run with no background-task assertion")
    assert "guard let tail = diskTail else { return }" in flush


# ---------------------------------------------------------------------------
# Mutation check: every guard above must go red when its rule is broken.
# ---------------------------------------------------------------------------

_MUTATIONS = [
    ("app-group", _STORE,
     (("final class TickerDetailSnapshotStore {",
       "final class TickerDetailSnapshotStore {\n    let g = WidgetSharedConfig.appGroupIdentifier"),),
     test_the_snapshot_never_lives_in_the_app_group, 'must never live in the App Group'),
    ("deinit-dropped", _STORE, (("nonisolated deinit {}", ""),),
     test_the_store_class_has_an_explicit_nonisolated_deinit, 'lost its `nonisolated deinit {}`'),
    ("market-cap-not-withheld", _SNAPSHOT, (('"Market Cap", ', ""),),
     test_every_quote_derived_key_stat_is_withheld, 'Market Cap'),
    ("periods-kept", _SNAPSHOT, (("withheld.valueWithheld = true", "withheld.valueWithheld = false"),),
     test_the_overview_blanking_withholds_every_quote_field, 'performance periods are not withheld'),
    ("chart-kept", _SNAPSHOT, (("chartPricePoints: [],", "chartPricePoints: data.chartPricePoints,"),),
     test_the_overview_blanking_withholds_every_quote_field, 'the price chart is carried'),
    ("analyst-price-kept", _SNAPSHOT, (("out.priceTarget.currentPriceWithheld = true", ""),),
     test_the_analyst_blanking_withholds_the_current_price_and_upside, 'current price is painted from an old quote'),
    ("dash-ignored", _MODELS, (('guard !valueWithheld else { return "—" }', ""),),
     test_the_withheld_flags_render_as_a_dash, "formattedChange ignores valueWithheld"),
    ("overview-into-live-slot", _VM,
     (("snapshotOverview = TickerDetailSnapshot.blankingQuoteFields(p.value.toDisplayModel())",
       "tickerData = p.value.toDisplayModel()"),),
     test_the_paint_never_puts_a_snapshot_into_a_live_slot, 'paintSnapshot writes tickerData'),
    ("sections-ungated", _VM,
     (("if snapshot.financialSectionsMayPaint {", "if true {"),),
     test_the_paint_never_puts_a_snapshot_into_a_live_slot, 'expected exactly one `if snapshot.financialSectionsMayPaint {`'),
    ("section-outside-gate", _VM,
     (("if snapshot.financialSectionsMayPaint {", "if snapshot.financialSectionsMayPaint {}\n        do {"),),
     test_the_paint_never_puts_a_snapshot_into_a_live_slot, "is painted outside the earnings report-day gate"),
    ("report-day-unchecked", _SNAPSHOT,
     (("return !earnings.value.nextEarningsDayHasArrived()", "return true"),),
     test_the_five_sections_wait_for_a_kept_earnings_part_before_its_report_day, 'after a new report day'),
    ("incomplete-persisted", _SNAPSHOT,
     (("if d.isIncomplete {", "if false {"),),
     test_an_incomplete_overview_or_degraded_holders_is_never_persisted, 'marked incomplete would be persisted'),
    ("degraded-persisted", _SNAPSHOT,
     (("if d.isDegraded {", "if false {"),),
     test_an_incomplete_overview_or_degraded_holders_is_never_persisted, 'marked degraded would be persisted'),
    ("incomplete-cached", _REPO,
     (("} else if response.isIncomplete {", "} else if false {"),),
     test_the_repository_never_caches_an_incomplete_overview, 'caches an overview the server marked incomplete'),
    ("degraded-cached", _REPO,
     (("if response.isDegraded {", "if false {"),),
     test_the_repository_never_caches_degraded_holders, 'caches degraded holders'),
    ("stale-holders-uncapped", _REPO,
     (("maxAge: ServerBuildTime.cacheCap(asOf: response.asOf))\n        }\n        print(\"✅ StockRepository: Got holders",
       "maxAge: nil)\n        }\n        print(\"✅ StockRepository: Got holders"),),
     test_the_repository_never_caches_degraded_holders, 'without its ~60 s cap'),
    ("not-cleared-at-session-end", _APP_STATE,
     (("        TickerDetailSnapshotStore.shared.clearForEndedSession()\n", ""),),
     test_the_snapshot_is_cleared_when_the_session_ends, "leaves the ended account's ticker snapshots on disk"),
    ("clear-keeps-owner", _STORE,
     (("        boundOwner = nil\n        dropPending()", "        dropPending()"),),
     test_the_snapshot_is_cleared_when_the_session_ends, 'lost `boundOwner = nil`'),
    ("not-rebound", _APP_STATE,
     (("            TickerDetailSnapshotStore.shared.bindOwner(userId)\n", ""),),
     test_the_snapshot_is_rebound_after_an_account_switch, 'is not re-bound after the account-switch discard'),
    ("related-kept", _SNAPSHOT, (("relatedTickers: related,", "relatedTickers: data.relatedTickers,"),),
     test_the_overview_blanking_withholds_every_quote_field, "People Also Check is painted from the stored quotes"),
    ("sector-move-kept", _SNAPSHOT,
     (("profile.sectorPerformanceKnown = false", "profile.sectorPerformanceKnown = true"),),
     test_the_overview_blanking_withholds_every_quote_field, "the profile's sector move is carried"),
    ("related-dash-ignored", _MODELS,
     (('guard !quoteWithheld else { return "—" }\n        return price.asPriceLevelCurrency',
       'return price.asPriceLevelCurrency'),),
     test_the_withheld_flags_render_as_a_dash, "RelatedTicker.formattedPrice: ignores quoteWithheld"),
    ("related-ink-kept", _RELATED_CARD,
     (("if ticker.quoteWithheld { return AppColors.textMuted }", ""),),
     test_the_withheld_flags_render_as_a_dash, "paints a withheld move in gain/loss ink"),
    ("section-before-report", _SNAPSHOT,
     (("return Self.utcDay(stampedAt) > lastReport", "return true"),),
     test_each_section_was_kept_after_the_latest_report_day, "kept before the latest report day"),
    ("section-arm-unchecked", _VM,
     (("if let p = snapshot.growth, growthData == nil, isOpen(.growth),\n"
       "               snapshot.financialPartMayPaint(stampedAt: p.stampedAt) {",
       "if let p = snapshot.growth, growthData == nil, isOpen(.growth) {"),),
     test_each_section_was_kept_after_the_latest_report_day, "the snapshot growth paints without checking"),
    ("earnings-no-date-full-window", _SNAPSHOT,
     (("else { return shortWindow }", "else { return true }"),),
     test_an_earnings_part_with_an_uncertain_next_date_keeps_a_short_window, "no next report date keeps the full"),
    ("holders-failure-unrecorded", _VM, (("            markLiveFailed(.holders)\n", ""),),
     test_a_failed_refresh_under_a_snapshot_card_is_told_with_a_retry, "a failed holders refresh is not recorded"),
    ("holders-notice-no-failure", _VIEW,
     (("failureMessage: viewModel.snapshotRefreshFailed([.holders])", "failureMessage: false"),),
     test_a_failed_refresh_under_a_snapshot_card_is_told_with_a_retry, "'Refreshing.' after its refresh failed"),
    ("chat-note-dropped", _VM,
     (("if let note = snapshotContextNote(for: selectedTab) {", "if let note = Optional<String>.none {"),),
     test_the_chat_context_says_which_parts_are_from_the_snapshot, "as if they were current"),
    ("plan-change-ignored", _VM,
     (("self.paintSnapshot(paintable)", "self.paintSnapshot(snapshot)"),),
     test_a_plan_change_during_the_read_never_paints_the_old_plan, "painted as read"),
    ("free-congress-unchecked", _SNAPSHOT,
     (("return d.congressLocked == true ? nil :", "return nil ?? "),),
     test_a_free_stamp_never_carries_paid_content, "unlocked Congress holders"),
    ("free-shape-not-painted", _SNAPSHOT,
     (("guard Self.tierShapeProblem(capture(p.value), entitlement: entitlement) == nil else { return nil }", ""),),
     test_a_free_stamp_never_carries_paid_content, "does not check the plan-shaped part"),
    ("discard-unconditional", _STORE,
     (("if let expected, fileStamp(ticker: ticker, in: directory) != expected {", "if false {"),),
     test_a_discard_never_deletes_a_file_rewritten_since_the_read, "ignores the version the read found"),
    ("discard-unstamped", _STORE,
     (("            enqueueDelete(ticker: ticker, ifStamp: readStamp)\n            return nil\n        case .envelope",
       "            enqueueDelete(ticker: ticker)\n            return nil\n        case .envelope"),),
     test_a_discard_never_deletes_a_file_rewritten_since_the_read, "deletes whatever file is there by then"),
    ("clear-cache-skips", _SETTINGS,
     (("let tickerSnapshotPurge = TickerDetailSnapshotStore.shared.purgeCache()",
       "let tickerSnapshotPurge: Task<Void, Never>? = nil"),),
     test_clear_cache_purges_and_awaits_the_ticker_snapshot, 'Clear Cache leaves the ticker detail snapshots'),
    ("hc-empty-keeps-snapshot", _VM,
     (("if !(healthCheckOutage && snapshotPaintedParts[.healthCheck] != nil) {",
       "if !(model.totalCount == 0 && snapshotPaintedParts[.healthCheck] != nil) {"),),
     test_a_legitimately_empty_live_answer_settles_its_snapshot_part, "keeps the snapshot card although"),
    ("hc-empty-unsettled", _VM,
     (("} else if !healthCheckOutage {\n", "} else if false {\n"),),
     test_a_legitimately_empty_live_answer_settles_its_snapshot_part, "never settles its snapshot part"),
    ("soc-empty-unsettled", _VM,
     (("} else if !signalOutage {\n", "} else if false {\n"),),
     test_a_legitimately_empty_live_answer_settles_its_snapshot_part, "Signal of Confidence answer never settles"),
    ("holders-drop-stays-loaded", _VM,
     (("            holdersError = nil\n            isHoldersLoaded = false\n", ""),),
     test_a_dropped_snapshot_holders_card_shows_the_loading_placeholder, "no ownership data"),
    ("not-found-overview-only", _VM,
     (("self.closeSnapshotForMissingSymbol()", "self.dropSnapshotPaint(.overview)"),),
     test_a_missing_symbol_closes_every_snapshot_part, "drops only the overview"),
    ("not-found-read-repaints", _VM,
     (("        liveLandedParts.formUnion(TickerDetailSnapshotPart.allCases)\n", ""),),
     test_a_missing_symbol_closes_every_snapshot_part, "paints the old cards back"),
    ("not-found-holders-kept", _VM,
     (("case .holders: holdersData = nil", "case .holders: break"),),
     test_a_missing_symbol_closes_every_snapshot_part, "holdersData = nil"),
    ("retry-keeps-failure", _VM,
     (("        liveFailedParts.subtract(TickerDetailSnapshotPart.financialSections)\n        print(\"🔁",
       "        print(\"🔁"),),
     test_the_financials_retry_clears_its_failed_parts_first, "keeps 'Couldn't refresh'"),
    ("reload-resets-all", _VM,
     (("settledFinancialsSections = answeredEmpty", "settledFinancialsSections = []"),),
     test_a_repeat_load_keeps_answered_empty_sections_settled, "flashes a skeleton"),
    ("reload-carries-partial", _VM,
     (("guard isFinancialsLoaded, !isRetryingFinancials else { return [] }", "guard true else { return [] }"),),
     test_a_repeat_load_keeps_answered_empty_sections_settled, "partial run's settled set"),
    ("reload-carries-failed", _VM,
     (("guard !failed.contains(section.displayName) else { return false }", ""),),
     test_a_repeat_load_keeps_answered_empty_sections_settled, "FAILED section stays settled"),
    ("invalidate-global", _REPO,
     (("if fenceEverySymbol { cacheEpoch &+= 1 }", "cacheEpoch &+= 1"),),
     test_a_pull_to_refresh_fences_only_its_own_symbol, "if fenceEverySymbol"),
    ("plan-change-scoped", _VM,
     (("stockRepository.invalidate(symbol: tickerSymbol, fenceEverySymbol: true)",
       "stockRepository.invalidate(symbol: tickerSymbol)"),),
     test_a_pull_to_refresh_fences_only_its_own_symbol, "old-plan answers in flight"),
    ("flush-unasserted", _STORE,
     (("            await tail.value\n", ""),),
     test_the_background_flush_holds_a_background_task_until_the_tail_lands, "no background-task assertion"),
]


@pytest.mark.parametrize("name,path,edits,guard,message", _MUTATIONS, ids=[m[0] for m in _MUTATIONS])
def test_each_mutation_is_killed(name, path, edits, guard, message):
    src = _raw(path)
    for old, new in edits:
        assert src.count(old) >= 1, f"mutation `{name}`: anchor not found — re-derive it"
        src = src.replace(old, new, 1)
    _OVERRIDES[path] = src
    try:
        with pytest.raises(AssertionError) as err:
            guard()
        assert message in str(err.value), (
            f"mutation `{name}` turned the guard red for another reason: {err.value}")
    finally:
        _OVERRIDES.pop(path, None)
