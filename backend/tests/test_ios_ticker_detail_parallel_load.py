"""
The stock detail screen starts every tab at t0, beside the overview (iOS 1.05, owner
2026-12-03: "Core fix only (Recommended)").

Production logs showed ``TickerDetailViewModel.loadTickerData()`` awaiting
``getStockOverview`` (14.8 s cold for ORCL, ~5 s typical) and only THEN starting the
Financials, Holders, News, Analysis, chart-event and watchlist fetches — each of which
answers in 0.02-2 s. The overview is now its own retryable phase and nothing waits for it.

There is no XCTest target, so these read the Swift. Every scan strips comments first (the
comment beside each fix names the very tokens looked for) and is brace-bound to the exact
declaration it means. Each guard was mutation-tested once by hand: break the Swift, watch the
test fail, restore.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"
_VM = _IOS / "ViewModels/TickerDetailViewModel.swift"
_REPOSITORY = _IOS / "Core/Repositories/StockRepository.swift"
_SCREEN = _IOS / "Views/Screens/TickerDetailView.swift"
_NEWS = _IOS / "Views/Organisms/TickerNewsContent.swift"
_FINANCIALS = _IOS / "Views/Organisms/TickerFinancialsContent.swift"
_ANALYSIS = _IOS / "Views/Organisms/TickerAnalysisContent.swift"
_MODELS = _IOS / "Models/TickerDetailModels.swift"

_TAB_FETCHES = (
    "self.fetchFinancialSections(ticker)",
    "self.fetchHolders(ticker)",
    "self.fetchStockNews(ticker)",
    "self.fetchAnalystAnalysis(ticker)",
    "self.fetchChartEvents(ticker)",
    "self.checkWatchlistStatus()",
)


# ── scanning helpers ─────────────────────────────────────────────────────────


def _code_only(src: str) -> str:
    """Drop `/* */` blocks and `//` comments, keeping string literals intact."""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for line in src.splitlines():
        blanked = re.sub(r'"(?:[^"\\]|\\.)*"',
                         lambda m: '"' + " " * (len(m.group(0)) - 2) + '"', line)
        idx = blanked.find("//")
        out.append(line[:idx] if idx != -1 else line)
    return "\n".join(out)


def _block(src: str, header: str) -> str:
    """Brace-balanced `{ … }` body of the first literal `header` in `src`."""
    start = src.find(header)
    assert start != -1, f"{header!r} not found — this scan has drifted (vacuous otherwise)"
    open_brace = src.index("{", start)
    depth = 0
    for i in range(open_brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[open_brace: i + 1]
    pytest.fail(f"unbalanced braces after {header!r}")


def _read(path: Path) -> str:
    return _code_only(path.read_text(encoding="utf-8"))


def _flat(src: str) -> str:
    return re.sub(r"\s+", " ", src)


def _vm() -> str:
    return _block(_read(_VM), "class TickerDetailViewModel: ObservableObject {")


def _load() -> str:
    return _block(_vm(), "func loadTickerData() {")


def _repository() -> str:
    return _block(_read(_REPOSITORY), "final class StockRepository: StockRepositoryProtocol {")


def test_the_helpers_are_not_vacuous():
    assert _code_only("    // fetchHolders(ticker)").strip() == ""
    assert _code_only('let s = "a // b" // tail') == 'let s = "a // b" '
    assert _block("x { y { z } w } v", "x {") == "{ y { z } w }"


# ── 1. the tabs start at t0, beside the overview ─────────────────────────────


def test_every_tab_fetch_starts_at_t0_not_behind_the_overview():
    load = _load()
    assert "getStockOverview(" not in load, "the overview request is back inside loadTickerData"
    start = load.find("startOverviewPhase(tickerSymbol)")
    spawn = load.find("loadTask = Task")
    assert -1 not in (start, spawn) and start < spawn, (
        "the overview phase must be started (not awaited) before the tab task"
    )
    task = _block(load[spawn:], "loadTask = Task")
    group = _block(task, "await withTaskGroup(of: Void.self) { group in")
    for fetch in _TAB_FETCHES:
        assert fetch in group, f"{fetch} is not in the t0 group"
    # The overview's value is awaited ONLY inside the Financials + holders child (for the
    # report warm), never before the group starts.
    assert task.find("overview.value") > task.find("await withTaskGroup(of: Void.self)")
    child = _block(group, "group.addTask {")
    assert "async let financials" in child and "async let holders" in child
    assert "await overview.value" in child
    # Nothing in the group reads `tickerData` before starting.
    assert "tickerData" not in group


def test_the_overview_phase_owns_the_overview_and_settles_no_tab():
    vm = _vm()
    start = _block(vm, "private func startOverviewPhase(_ ticker: String) -> Task<Bool, Never> {")
    assert "isLoading = true" in start and "errorMessage = nil" in start
    assert "overviewTask = task" in start
    assert "defer { self.overviewTask = nil }" in _flat(start)
    phase = _block(vm, "private func runOverviewPhase(_ ticker: String) async -> Bool {")
    assert "self.stockRepository.fetchStockOverview(" in phase
    assert "self.startLivePriceUpdates()" in phase
    for flag in ("isFinancialsLoaded", "isHoldersLoaded", "isTechnicalLoaded",
                 "isAnalystLoaded", "isSentimentLoaded", "isNewsLoading"):
        assert not re.search(rf"\b{flag}\s*=", phase), f"the overview phase settles {flag}"


# ── 2. the header Retry re-runs ONLY the overview while the tabs still load ───


def test_the_coalescer_retries_the_overview_alone_while_tabs_load():
    load = _load()
    coalescer = _block(load, "if let existing = loadTask, !existing.isCancelled {")
    branch = _block(coalescer, "if errorMessage != nil, overviewTask == nil {")
    assert "startOverviewPhase(tickerSymbol)" in branch
    assert coalescer.rstrip("}").rstrip().endswith("return"), "the coalescer must return"
    # The resets sit AFTER the coalescer: a joined load must not un-settle the one it joins.
    assert load.find("settledFinancialsSections = answeredEmpty") > load.find(coalescer)
    # A retry already in flight is reused, never doubled.
    assert "let overview = overviewTask ?? startOverviewPhase(tickerSymbol)" in load


# ── 3. the early-return settle helper is gone ─────────────────────────────────


def test_the_failed_overview_settle_helper_is_deleted():
    vm = _vm()
    assert "settlePhaseTwoAfterFailedLoad" not in vm
    assert "settlePhaseTwoAfterFailedLoad" not in _read(_VM)


# ── 4. no duplicate sentiment request ─────────────────────────────────────────


def test_sentiment_is_requested_once_by_the_analysis_fetch():
    vm = _vm()
    assert vm.count("getSentimentAnalysis(") == 1, "the t0 sentiment prefetch is back"
    assert "getSentimentAnalysis(" in _block(vm, "private func fetchAnalystAnalysis(_ ticker: String) async {")


# ── 5. the report warm: after the screen's calls, gated, re-fired by a retry ─


def test_the_report_warm_is_gated_and_runs_after_financials_and_holders():
    vm = _vm()
    assert vm.count("prewarmReportCollection(ticker:") == 1
    warm = _block(vm, "private func prewarmReportCollectionIfEligible(_ ticker: String, overviewLoaded: Bool) async {")
    assert "prewarmReportCollection(ticker:" in warm
    gate = _flat(warm)
    assert "guard overviewLoaded else { reportPrewarmAwaitsOverview = true return }" in gate
    for cond in ("delisting == nil", "!Task.isCancelled", "AppActions.shared.isSignedIn"):
        assert cond in gate[: gate.find("prewarmReportCollection(ticker:")], cond
    child = _block(_block(_load(), "await withTaskGroup(of: Void.self) { group in"), "group.addTask {")
    settled = child.find("await (financials, holders)")
    fire = child.find("prewarmReportCollectionIfEligible(")
    assert -1 not in (settled, fire) and settled < fire


def test_a_successful_overview_retry_fires_a_parked_warm():
    start = _block(_vm(), "private func startOverviewPhase(_ ticker: String) -> Task<Bool, Never> {")
    flat = _flat(start)
    assert "if loaded, self.reportPrewarmAwaitsOverview {" in flat
    parked = _block(start, "if loaded, self.reportPrewarmAwaitsOverview {")
    assert "self.reportPrewarmAwaitsOverview = false" in parked
    assert "prewarmReportCollectionIfEligible(ticker, overviewLoaded: true)" in parked
    # A fresh load un-parks it (its own group decides again).
    assert "reportPrewarmAwaitsOverview = false" in _load()


# ── 6. a plan change waits for the overview only ──────────────────────────────


def test_the_entitlement_overview_refresh_awaits_the_overview_task():
    fn = _block(_vm(), "func refreshOverviewAfterEntitlementChange() async {")
    assert "if let inFlight = overviewTask { _ = await inFlight.value }" in _flat(fn)
    assert "loadTask" not in fn


# ── 7. the holders fence ──────────────────────────────────────────────────────


def test_holders_answers_are_fenced_on_their_generation():
    fn = _block(_vm(), "private func fetchHolders(")
    bump = fn.find("holdersGeneration &+= 1")
    capture = fn.find("let generation = holdersGeneration")
    request = fn.find("stockRepository.fetchHolders(")
    assert -1 not in (bump, capture, request) and bump < capture < request
    success = fn[request: fn.find("} catch {")]
    success_fence = success.find("guard generation == holdersGeneration else")
    assert success_fence != -1 and success_fence < success.find("self.holdersData =")
    failure = _block(fn, "} catch {")
    fence = failure.find("guard generation == holdersGeneration else")
    cancelled = failure.find("guard !Task.isCancelled else { return }")
    first_write = min(i for i in (failure.find("self.holdersData ="), failure.find("self.holdersError =")) if i != -1)
    assert -1 not in (fence, cancelled) and fence < first_write and cancelled < first_write
    # A superseded fetch returns before the settle: `isHoldersLoaded` flips for the current one.
    assert fn.rfind("self.isHoldersLoaded = true") > fn.find("} catch {")
    keep = _block(failure, "if keepDataOnFailure, self.holdersData != nil {")
    assert "holdersData = nil" not in keep and "holdersError" not in keep


def test_the_entitlement_holders_refresh_keeps_the_card_on_failure():
    fn = _block(_vm(), "func refreshHoldersAfterEntitlementChange() async {")
    assert "fetchHolders(tickerSymbol, forceRefresh: true, keepDataOnFailure: true)" in fn


# ── 8. news: loading from the first frame, a failure card, a retry ────────────


def test_news_starts_loading_and_reports_a_failure():
    vm = _vm()
    assert re.search(r"@Published var isNewsLoading: Bool = true\b", vm), "news must start loading"
    load = _load()
    assert load.find("if newsArticles.isEmpty { isNewsLoading = true }") > load.find(
        "if let existing = loadTask"
    )
    fetch = _block(vm, "private func fetchStockNews(_ ticker: String) async {")
    catch = _block(fetch, "} catch {")
    guard = catch.find("guard !Task.isCancelled else {")
    write = catch.find("self.newsError = AppError.from(error).message")
    assert -1 not in (guard, write) and guard < write
    assert "self.newsError = nil" in fetch[: fetch.find("} catch {")]
    retry = _block(vm, "func retryNews() async {")
    assert "guard !isNewsLoading else" in retry and "await fetchStockNews(tickerSymbol)" in retry


def test_the_news_tab_shows_the_failure_between_loading_and_empty():
    body = _block(_block(_read(_NEWS), "struct TickerNewsContent: View {"), "var body: some View {")
    loading = body.find("if isLoading && articles.isEmpty {")
    failure = body.find("} else if articles.isEmpty, let loadFailureMessage {")
    empty = body.find("} else if articles.isEmpty {")
    assert -1 not in (loading, failure, empty) and loading < failure < empty
    card = body[failure: empty]
    assert "DetailLoadFailureCard(" in card and "onRetry: onRetry" in card
    screen = _flat(_read(_SCREEN))
    call = screen[screen.find("TickerNewsContent("):]
    call = call[: call.find(".onAppear")]
    assert "loadFailureMessage: viewModel.newsError" in call
    assert "onRetry: { Task { await viewModel.retryNews() } }" in call


# ── 9. Analysis: the valuation card no longer waits for all six sections ──────


def test_the_valuation_snapshot_slot_holds_until_the_overview_lands():
    content = _block(_read(_ANALYSIS), "struct TickerAnalysisContent: View {")
    body = _block(content, "var body: some View {")
    assert re.search(
        r"if let snapshot = valuationSnapshot \{.*?\} else if isValuationSnapshotLoading \{\s*"
        r"analysisSectionPlaceholder\(height: \d+\)",
        body, re.S,
    )
    prop = _block(_vm(), "var isValuationSnapshotPending: Bool {")
    assert "tickerData == nil" in prop and "errorMessage == nil" in prop
    assert "isValuationSnapshotLoading: viewModel.isValuationSnapshotPending" in _flat(_read(_SCREEN))


# ── 10. Financials: a skeleton per section, until THAT section settles ────────


def test_each_financials_child_marks_its_own_section_settled():
    vm = _vm()
    own = _block(vm, "private func fetchFinancialSections(_ ticker: String) async {")
    group = _block(own, "await withTaskGroup(of: FinancialsFailure?.self)")
    pairs = {
        "fetchEarnings": ".earnings", "fetchGrowth": ".growth", "fetchProfitPower": ".profitPower",
        "fetchRevenueBreakdown": ".revenueBreakdown", "fetchHealthCheck": ".healthCheck",
        "fetchSignalOfConfidence": ".signalOfConfidence",
    }
    flat = _flat(group)
    for fetch, case in pairs.items():
        assert re.search(
            rf"let failure = await self\.{fetch}\(ticker, generation: generation\) "
            rf"await self\.markFinancialsSectionSettled\({re.escape(case)}, generation: generation\) "
            r"return failure",
            flat,
        ), f"{fetch} does not mark {case} settled"
    mark = _block(vm, "private func markFinancialsSectionSettled(_ section: FinancialsSection, generation: Int) {")
    flat_mark = _flat(mark)
    assert flat_mark.find("guard generation == financialsGeneration else { return }") < flat_mark.find(
        "settledFinancialsSections.insert(section)"
    )
    # Reset by a fresh load only — a retry keeps the cards (and their settled slots).
    assert "settledFinancialsSections = answeredEmpty" in _load()
    assert vm.count("settledFinancialsSections = ") == 1
    assert "settledFinancialsSections" not in _block(vm, "func retryFinancials() async {")


def test_the_financials_tab_draws_a_skeleton_slot_per_pending_section():
    content = _block(_read(_FINANCIALS), "struct TickerFinancialsContent: View {")
    body = _block(content, "var body: some View {")
    for case in (".earnings", ".growth", ".revenueBreakdown", ".profitPower",
                 ".healthCheck", ".signalOfConfidence"):
        assert re.search(
            rf"\}} else if pendingSections\.contains\({re.escape(case)}\) \{{\s*"
            rf"sectionSkeleton\(height: \d+, section: {re.escape(case)}\)",
            body,
        ), f"no skeleton slot for {case}"
    assert "loadingPlaceholder" not in content, "the whole-tab placeholder is back"
    screen = _flat(_read(_SCREEN))
    call = screen[screen.find("TickerFinancialsContent("):]
    call = call[: call.find("onEarningsDetailTap")]
    assert "pendingSections: viewModel.pendingFinancialsSections" in call
    enum = _block(_read(_MODELS), "enum FinancialsSection: CaseIterable, Sendable {")
    for case in ("earnings", "growth", "revenueBreakdown", "profitPower", "healthCheck",
                 "signalOfConfidence"):
        assert case in enum


# ── 11. the repository never re-caches an answer that outlived its session ────


def test_the_repository_epoch_moves_on_clear_and_invalidate():
    repo = _repository()
    clear = _block(repo, "func clearCache() {")
    assert "cacheEpoch &+= 1" in clear
    # `clearForEndedSession` reaches the bump through `clearCache()`.
    assert "clearCache()" in _block(repo, "func clearForEndedSession() {")
    invalidate = _flat(_block(
        repo, "func invalidate(symbol: String, aliases: [String] = [], fenceEverySymbol: Bool = false) {"))
    # A pull-to-refresh fences ITS symbol; only a plan change fences every symbol.
    assert "invalidationCount &+= 1" in invalidate
    assert "for name in wanted { symbolInvalidatedAt[name] = invalidationCount }" in invalidate
    assert "if fenceEverySymbol { cacheEpoch &+= 1 }" in invalidate
    assert invalidate.count("cacheEpoch &+= 1") == 1, "invalidate bumps the repository-wide epoch unconditionally"
    fenced = _flat(_block(
        repo, "private func setCache(_ key: String, value: Any, ifEpoch epoch: CacheFence, maxAge: TimeInterval? = nil) {"
    ))
    guard = fenced.find("guard epoch.epoch == cacheEpoch else {")
    symbol = fenced.find("(symbolInvalidatedAt[String($0)] ?? 0) > epoch.invalidations")
    write = fenced.find("setCache(key, value: value")
    assert -1 not in (guard, symbol, write) and guard < write and symbol < write


# The parts the on-device ticker snapshot keeps are fetched by a `fetchX` that also returns the
# exact response bytes (`requestReturningBody`); their `getX` is a one-line wrapper over it.
@pytest.mark.parametrize("sig", [
    'func fetchStockOverview(ticker: String, range: String = "3M"',
    'func getStockOverviewCore(ticker: String, range: String = "3M"',
    "func getStockNews(ticker: String, limit: Int = 50, offset: Int = 0)",
    "func fetchAnalystAnalysis(ticker: String)",
    "func getSentimentAnalysis(ticker: String)",
    "func fetchTechnicalAnalysis(ticker: String)",
    "func getTechnicalAnalysisDetail(ticker: String)",
    "func getChartEvents(ticker: String)",
    "func fetchEarnings(ticker: String)",
    "func fetchGrowth(ticker: String)",
    "func fetchProfitPower(ticker: String)",
    "func fetchHealthCheck(ticker: String)",
    "func fetchSignalOfConfidence(ticker: String)",
    "func fetchHolders(ticker: String, forceRefresh: Bool)",
    "func fetchRevenueBreakdown(ticker: String)",
])
def test_each_ticker_detail_fetch_captures_the_epoch_before_its_request(sig):
    fn = _block(_repository(), sig)
    capture = fn.find("let epoch = cacheFence")
    hits = [i for i in (fn.find("apiClient.request("), fn.find("apiClient.requestReturningBody(")) if i != -1]
    request = min(hits) if hits else -1
    assert -1 not in (capture, request) and capture < request, sig
    assert re.search(r"setCache\(cacheKey, value: response\)", fn) is None, (
        f"{sig} caches without the epoch fence"
    )
    assert ("ifEpoch: epoch" in fn) or ("epoch: epoch" in fn), sig


@pytest.mark.parametrize("name, call", [
    ("getStockOverview(ticker: String, range: String = \"3M\"", "fetchStockOverview("),
    ("getAnalystAnalysis(ticker: String)", "fetchAnalystAnalysis("),
    ("getTechnicalAnalysis(ticker: String)", "fetchTechnicalAnalysis("),
    ("getEarnings(ticker: String)", "fetchEarnings("),
    ("getGrowth(ticker: String)", "fetchGrowth("),
    ("getProfitPower(ticker: String)", "fetchProfitPower("),
    ("getHealthCheck(ticker: String)", "fetchHealthCheck("),
    ("getSignalOfConfidence(ticker: String)", "fetchSignalOfConfidence("),
    ("getHolders(ticker: String, forceRefresh: Bool)", "fetchHolders("),
    ("getRevenueBreakdown(ticker: String)", "fetchRevenueBreakdown("),
])
def test_each_get_wrapper_goes_through_its_fenced_fetch(name, call):
    """A `getX` that kept its own request would bypass the epoch fence pinned above."""
    fn = _block(_repository(), "func " + name)
    assert call in fn and "apiClient." not in fn, name
