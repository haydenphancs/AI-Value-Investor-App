"""The second group of the whole-app check (2026-12-27): the app half.

1. The Reports list goes on below its newest page. It stopped at 50, so the oldest reports of an
   account that owns more could never be opened again. The merge of the two runs for real here,
   against a pretend server that adds and deletes reports between any two reads.
2. Credits never buy the same report twice without a question. A second Eaton report cost 20
   credits six seconds after the first, for the same words.
3. A chat, and a ticker with an amount typed for it, are only deleted after a question. Nothing
   else keeps either of them. The welcome pages, which do not ask, take back only what they added.
4. An investor or a filing opened from a "See All" list goes on TOP of that list, so Back returns
   to it, at the same place and with the same filter.

Swift source scans, comment-stripped and brace-bound, each with a mutation behind it (in memory
only: other sessions read these files). The server half is `test_app_check_fixes_2026_12_27.py`.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_ENDPOINT = _IOS / "Core/Services/APIEndpoint.swift"
_POLLING = _IOS / "Core/Services/TaskPollingManager.swift"
_REPORT_MODELS = _IOS / "Models/ResearchModels.swift"
_PORTFOLIO = _IOS / "Models/PortfolioModels.swift"
_VM = _IOS / "ViewModels/ResearchViewModel.swift"
_WELCOME = _IOS / "ViewModels/OnboardingViewModel.swift"
_CONTENT = _IOS / "ContentView.swift"
_LIST = _IOS / "Views/Organisms/ReportsListSection.swift"
_REPORT = _IOS / "Views/Screens/TickerReportView.swift"
_QUESTION = _IOS / "Views/Modifiers/HoldingRemovalQuestion.swift"
_TRACKING = _IOS / "Views/Screens/TrackingView.swift"
_ROWS = _IOS / "Views/Organisms/AssetsListSection.swift"
_MANAGE = _IOS / "Views/Organisms/ManageTickersSheet.swift"
_EDIT = _IOS / "Views/Organisms/EditPortfolioSheet.swift"
_PICKER = _IOS / "Views/Organisms/PortfolioPickerMenu.swift"
_UPDATES = _IOS / "Views/Screens/UpdatesView.swift"
_CHAT = _IOS / "Views/Screens/AIChatScreen.swift"
_WHALES = _IOS / "Views/Screens/AllWhalesView.swift"
_TRADES = _IOS / "Views/Screens/AllRecentTradesView.swift"

_PLACING = "private static func placing("
_OLDER = "private func loadOlderReports(below edge: BackendReportListItem?)"


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?m)(?<![:\"])//.*$", "", src)


def _code(path: Path) -> str:
    """The shipped source: no comments, no previews."""
    assert path.exists(), f"{path} moved: update this guard, do not delete it"
    return _strip_comments(path.read_text(encoding="utf-8")).split("\n#Preview")[0]


def _block(src: str, header: str) -> str:
    """The braces that follow the ONE occurrence of `header`."""
    assert src.count(header) == 1, f"`{header}` occurs {src.count(header)}x: re-derive this scan"
    return _braces(src, src.index("{", src.index(header) + len(header) - header.endswith("{")))


def _braces(src: str, start: int) -> str:
    depth = 0
    for i in range(start, len(src)):
        depth += (src[i] == "{") - (src[i] == "}")
        if depth == 0:
            return src[start:i + 1]
    raise AssertionError("unbalanced braces")


def _flat(src: str) -> str:
    return re.sub(r"\s+", " ", src)


def _in_order(src: str, *parts: str) -> None:
    at = -1
    for part in parts:
        found = src.find(part, at + 1)
        assert found >= 0, f"missing, or out of order: `{part}`"
        at = found


# ── 1. The older reports ─────────────────────────────────────────────────────

_HARNESS = r'''
import Darwin
struct BackendReportListItem: Equatable { let id: String; let micros: Int; let createdAt: String }
extension BackendReportListItem __ORDER__
enum List { static func placing(__PLACING__ }

var seed: UInt64 = 1
func roll(_ n: Int) -> Int {
    seed = seed &* 6364136223846793005 &+ 1442695040888963407
    return Int((seed >> 33) % UInt64(n))
}
/// The way Postgres writes it: no trailing zeros, and no fraction at all on a whole second.
func stamp(_ micros: Int) -> String {
    var fraction = String(String(micros % 1_000_000 + 1_000_000).dropFirst())
    while fraction.hasSuffix("0") { fraction.removeLast() }
    let s = micros / 1_000_000
    func two(_ n: Int) -> String { (n < 10 ? "0" : "") + String(n) }
    return "2026-12-27T\(two(s / 3600)):\(two(s / 60 % 60)):\(two(s % 60))"
        + (fraction.isEmpty ? "" : "." + fraction) + "+00:00"
}

/// Stops at the first mistake: a list that repeats itself doubles with every read.
func check(_ ok: Bool, _ what: String, _ run: Int) {
    if !ok { print("FAIL|run \(run): \(what)"); exit(0) }
}

for run in 0..<400 {
    seed = UInt64(run) &* 7919 &+ 17
    let first = 2 + roll(4), below = 2 + roll(6)      // page sizes
    var server: [BackendReportListItem] = []          // newest first, by time and then id
    var clock = 1_000_000 * roll(80_000)
    var held: [BackendReportListItem] = []
    var gone: Set<String> = []

    func change() {
        if roll(3) > 0 || server.isEmpty {
            clock += [0, 1, 10, 100_000, 1_000_000, 999_990][roll(6)]     // ties, whole seconds
            let id = String(100_000 + roll(900_000)) + "-" + String(server.count + gone.count)
            server.append(BackendReportListItem(id: id, micros: clock, createdAt: stamp(clock)))
            server.sort { ($0.micros, $0.id) > ($1.micros, $1.id) }
        } else {
            gone.insert(server.remove(at: roll(server.count)).id)
        }
    }
    func page(_ size: Int, _ edge: BackendReportListItem?) -> [BackendReportListItem] {
        Array(server.filter { r in edge.map { (r.micros, r.id) < ($0.micros, $0.id) } ?? true }.prefix(size))
    }
    func hold(_ rows: [BackendReportListItem]) {
        held = rows
        for (a, b) in zip(held, held.dropFirst()) {
            check((a.micros, a.id) > (b.micros, b.id), "repeated, or out of order", run)
        }
    }
    /// The 5 s poll: the newest page only, and it says nothing about the rows below it.
    func poll() -> [BackendReportListItem] {
        let answer = page(first, nil), before = held
        hold(List.placing(answer, size: first, below: nil, in: held))
        check(Array(held.prefix(answer.count)) == answer, "the newest page is not on top", run)
        if answer.count == first, let last = answer.last {
            let below = before.filter { ($0.micros, $0.id) < (last.micros, last.id) }
            check(Array(held.dropFirst(first)) == below, "a poll changes the older rows", run)
        }
        return answer
    }
    /// A full load; `busy` = reports come and go between its pages.
    func load(busy: Bool) {
        let there = Set(server.map(\.id))
        var answer = poll()
        var size = first
        while answer.count == size, var edge = answer.last {
            if busy { change() }
            size = below
            answer = page(size, edge)
            check(answer.allSatisfy { $0.isOlder(than: edge) }, "an older page is refused", run)
            hold(List.placing(answer, size: size, below: edge, in: held))
            edge = answer.last ?? edge
        }
        let kept = there.subtracting(gone)
        check(kept.isSubset(of: Set(held.map(\.id))), "a report the account owns is missing", run)
    }
    for _ in 0..<roll(30) { change() }
    for _ in 0..<12 {
        for _ in 0..<roll(4) { change() }
        if roll(2) == 0 { _ = poll() } else { load(busy: roll(2) == 0) }
    }
    load(busy: false)
    check(held == server, "after an undisturbed load the list is not the account's", run)
}
print("DONE")
'''


def _merge_program(polling: str, vm: str) -> str:
    order = _block(polling, "extension BackendReportListItem {")
    placing = vm[vm.index(_PLACING) + len(_PLACING):]
    placing = placing[:placing.index("{")] + _braces(placing, placing.index("{"))
    return _HARNESS.replace("__ORDER__", order).replace("__PLACING__", placing)


def _run_swift(program: str) -> subprocess.CompletedProcess:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable: Swift cannot be executed on this host")
    return subprocess.run(["xcrun", "swift", "-"], input=program, text=True, capture_output=True, timeout=240)


_SWIFT_ONLY = pytest.mark.skipif(
    os.environ.get("CAYDEX_SWIFT_HARNESS") != "1",
    reason="Swift compile, main session only (CLAUDE.md Machine safety); set CAYDEX_SWIFT_HARNESS=1",
)


@_SWIFT_ONLY
def test_the_list_is_the_account_whatever_happens_between_two_reads():
    ran = _run_swift(_merge_program(_code(_POLLING), _code(_VM)))
    assert ran.stdout == "DONE\n", f"{ran.stdout[-2000:]}\n{ran.stderr[-3000:]}"


#: The merge, broken five ways. Each must be seen by the run above.
_MERGE_BUGS = {
    "older-rows-dropped-by-every-poll": ("if page.count >= size, let last = page.last {", "if false, let last = page.last {"),
    "deleted-rows-kept-under-a-short-page": ("if page.count >= size, let last", "if page.count >= 0, let last"),
    "the-newest-page-lost-by-an-older-one": ("rows = held.filter { !$0.isOlder(than: edge) } + rows", "rows = page"),
    "rows-under-the-page-repeated": ("rows += held.filter { $0.isOlder(than: last) }", "rows += held"),
    "ties-lost": ("(createdAt, id) < (other.createdAt, other.id)", "createdAt < other.createdAt"),
}


@_SWIFT_ONLY
@pytest.mark.parametrize("bug", _MERGE_BUGS)
def test_the_pretend_server_sees_a_broken_merge(bug):
    old, new = _MERGE_BUGS[bug]
    polling, vm = _code(_POLLING), _code(_VM)
    assert (polling + vm).count(old) == 1, f"re-derive: `{old}`"
    ran = _run_swift(_merge_program(polling.replace(old, new), vm.replace(old, new)))
    assert ran.stdout.startswith("FAIL|"), f"{bug}: {ran.stdout or 'did not run'}\n{ran.stderr[-3000:]}"


def test_the_older_page_is_asked_for_by_the_last_rows_place():
    endpoint = _flat(_code(_ENDPOINT))
    assert "case getMyReports(limit: Int, before: String? = nil)" in endpoint
    assert 'case .getMyReports(let limit, let before): var q = ["limit": String(limit)] ' \
           'if let before { q["before"] = before } return q' in endpoint
    assert 'var listCursor: String { "\\(createdAt)|\\(id)" }' in _code(_POLLING)
    body = _flat(_block(_code(_VM), _OLDER))
    assert "endpoint: .getMyReports(limit: Self.olderReportsPageSize, before: edge.listCursor)" in body
    _in_order(body, "let page: [BackendReportListItem] = try await",
              "guard page.allSatisfy({ $0.isOlder(than: edge) }) else { throw",
              "self.backendReportsHeld = Self.placing( page, size: Self.olderReportsPageSize, below: edge",
              "self.showReportsHeld()", "isLastPage = page.count < Self.olderReportsPageSize",
              "edge = page.last ?? edge",
              "self.olderReportsPhase = self.isHoldingOlderReportsBack ? .heldBack : .complete")
    assert "private static let olderReportsPageSize = 100" in _code(_VM), "the server's own maximum"


def test_a_full_load_reads_to_the_end_and_a_poll_does_not():
    vm = _code(_VM)
    assert "wantsOlderReports = true" in _block(vm, "private func loadBackendData() async")
    load = _flat(_block(vm, "func loadReports() async"))
    _in_order(load, "guard seq > reportsAppliedSeq else",
              "if backendReports.count < Self.reportsPageSize { olderReportsTask?.cancel() olderReportsTask = nil "
              "olderReportsPhase = .complete } else if wantsOlderReports { loadOlderReports(below: backendReports.last) } "
              "wantsOlderReports = false", "} catch {")
    body = _flat(_block(vm, _OLDER))
    assert body.startswith("{ guard let edge else { return } olderReportsTask?.cancel() "), (
        "two reads at once: the one that ends first says the list is whole while the other still runs")
    poll = _flat(_block(vm, "func startReportsPolling()"))
    assert re.findall(r"[^{;]*wantsOlderReports = true", poll) == [" self.wantsOlderReports = true"]
    assert ("if self.isOlderReportRunning, self.olderReportsTask == nil { self.wantsOlderReports = true } "
            "await self.loadReports()") in poll, (
        "every 5 s poll reads the whole account again, or a report that runs below the newest page "
        "never finishes on screen")
    assert "if !hasInflight { if self.olderReportsTask != nil || self.loadTask != nil { continue } return }" in poll, (
        "the poll ends before the list, or its older pages, have shown whether they hold a running report")


def test_the_rows_do_not_move_while_the_user_picks():
    """Selecting is how reports are deleted: a list that changes then gets another one picked."""
    vm = _code(_VM)
    show = _flat(_block(vm, "private func showReportsHeld()"))
    assert show.startswith("{ if isSelectingReports && !reports.isEmpty { return } reports = backendReportsHeld ")
    built = [line.strip() for line in vm.splitlines() if re.match(r"\s*(?:self\.)?reports = ", line)]
    assert sorted(built) == ["reports = []", "reports = []", "reports = backendReportsHeld",
                             "reports = reports.map { report in"], f"another writer of the rows: {built}"
    held_back = _flat(_block(vm, "private var isHoldingOlderReportsBack: Bool"))
    assert "let shown = Set(reports.compactMap(\\.backendId))" in held_back
    assert "!shown.contains($0.id) && !dismissedReportIds.contains($0.id)" in held_back
    assert _flat(_block(vm, "func exitSelectionMode()")) == (
        "{ isSelectingReports = false selectedReportIds.removeAll() showReportsHeld() "
        "if olderReportsPhase == .heldBack { olderReportsPhase = .complete } }"), (
        "what arrived while the user was picking never gets into the list")
    ends = [m for p in sorted(_IOS.rglob("*.swift")) for m in re.findall(r"\w*[iI]sSelectingReports = false", _code(p))]
    assert len(ends) == 2, f"selecting ends without catching up (only an account change may): {ends}"
    _in_order(_flat(_block(vm, "func generateAnalysis(askIfRepeat: Bool = true)")),
              "selectedTab = .reports", "if isSelectingReports { exitSelectionMode() }", "let task = Task {")


def test_a_deleted_report_stays_gone_and_another_account_gets_nothing():
    vm = _code(_VM)
    assert "reports = backendReportsHeld .filter { !dismissedReportIds.contains($0.id) }" in _flat(
        _block(vm, "private func showReportsHeld()")), "a report deleted a moment ago is drawn again"
    drop = _flat(_block(vm, "private func dropReportsHeld()"))
    for reset in ("olderReportsTask?.cancel()", "olderReportsTask = nil", "olderReportsPhase = .unknown",
                  "backendReportsHeld = []", "wantsOlderReports = true"):
        assert reset in drop, f"dropReportsHeld lost `{reset}`"
    _in_order(_flat(_block(vm, "func handleIdentityChange(isActiveTab: Bool) async")),
              "dropReportsHeld()", "reports = []", "guard isActiveTab else { return }")
    _in_order(_flat(_block(vm, "func loadReports() async")),
              "if case .signInRequired = appError {", "dropReportsHeld()", "reports = []")


def test_missing_older_reports_are_said_with_a_way_out():
    vm = _code(_VM)
    failed = _flat(_block(vm, _OLDER).split("} catch {")[1])
    _in_order(failed, "guard !Task.isCancelled else { return }", "Analytics.shared.track(",
              "if self.olderReportsPhase == .loading { self.olderReportsPhase = .failed }",
              "self.olderReportsTask = nil")
    entry = _flat(_block(vm, "func loadIfStale(maxAge: TimeInterval = ResearchViewModel.stalenessWindow) async"))
    assert entry.startswith("{ if olderReportsPhase == .failed { retryOlderReports() }")
    view = _flat(_code(_LIST))
    assert "let olderPhase: OlderReportsPhase @Binding" in view, "a default here hides the gap"
    assert "if !isSelecting { loadNotice }" in view and "if isSelecting { loadNotice }" in view
    assert "} else if phase == .loaded, olderPhase == .failed { InlineRetryNotice(" in view
    assert 'message: "Couldn\'t load your older analyses.", onRetry: onRetryOlder)' in view
    _in_order(view, "sections.isEmpty, isFiltered, let stillToCome { olderReportsRow(stillToCome)",
              "sections.isEmpty && isFiltered { emptyFilterState")
    assert "if let stillToCome { olderReportsRow(stillToCome) }" in _flat(
        _block(_code(_LIST), "private var list: some View"))
    assert _flat(_block(_code(_LIST), "private var stillToCome: String?")) == (
        '{ switch olderPhase { case .loading: return "Loading your older analyses…" '
        'case .heldBack: return "Tap Done to see your older analyses." '
        "case .unknown, .failed, .complete: return nil } }")
    assert "if olderPhase == .loading { ProgressView() }" in view, "a spinner that never ends"
    content = _code(_CONTENT)
    assert "olderPhase: viewModel.olderReportsPhase," in content
    assert "onRetryOlder: { viewModel.retryOlderReports() }" in content
    confirm = _flat(_block(vm, "var deleteConfirmMessage: String"))
    assert "if olderReportsPhase != .complete && areAllVisibleReportsSelected { lines.append(" in confirm


# ── 2. The same report again ─────────────────────────────────────────────────


def _arm(vm: str) -> str:
    """The `.repeats` arm of the monitor, up to the next one."""
    at = vm.index("case .repeats(let existingId, let isRunning):")
    return vm[at:vm.index("case .progress(let percent, let step):", at)]


def test_every_purchase_asks_and_only_a_yes_does_not():
    endpoint = _flat(_code(_ENDPOINT))
    assert "case generateResearch(stockId: String, persona: String, askIfRepeat: Bool)" in endpoint, (
        "a default here lets a new door buy a copy without a word")
    assert "return GenerateResearchRequest( stockId: stockId, investorPersona: persona, askIfRepeat: askIfRepeat)" in endpoint
    assert "let askIfRepeat: Bool }" in _flat(_block(_code(_ENDPOINT), "struct GenerateResearchRequest: Encodable, Sendable"))
    vm = _code(_VM)
    assert "func generateAnalysis(askIfRepeat: Bool = true)" in vm
    assert "var askIfRepeat = true" in _block(_code(_REPORT_MODELS), "struct ResearchRerunRequest: Equatable")
    assert "generateAnalysis(askIfRepeat: request.askIfRepeat)" in _block(
        vm, "func rerunAnalysis(_ request: ResearchRerunRequest)")
    noes = [p.name for p in sorted(_IOS.rglob("*.swift")) for _ in re.findall(r"askIfRepeat(?:: Bool)?\s*[:=]\s*false", _code(p))]
    assert noes == [_VM.name], f"a purchase that skips the question outside its answer: {noes}"
    assert "askIfRepeat: false)" in _arm(vm)


def test_a_repeat_starts_nothing_and_ends_in_the_question():
    polling = _code(_POLLING)
    assert "let isRepeat: Bool?" in polling, "a server without the field must still decode"
    start = _flat(_block(polling, "func generateAndMonitorResearch("))
    _in_order(start, "if response.isRepeat == true { continuation.yield(.repeats(",
              'isRunning: response.status != "completed")) continuation.finish() return }',
              "continuation.yield(.started(taskId: reportId))")
    arm = _flat(_arm(_code(_VM)))
    for spent in ("inFlightReportIds", "liveProgress", ".reportRequested", "startedId", "loadCredits"):
        assert spent not in arm, f"a run that never started is counted: `{spent}`"
    _in_order(arm, "await self.loadReports()", "guard self.monitorMayAct(owner) else { return }",
              "ownerId: owner, askIfRepeat: false)", "self.repeatPurchase = RepeatPurchase(")


def test_the_question_waits_until_it_can_be_seen_and_is_asked_once():
    """Set while a report, a sheet or another question is open it is lost: nothing shows it, and the
    answer to the other question wipes it. The tap then seems to have done nothing."""
    vm = _code(_VM)
    arm = _flat(_arm(vm))
    _in_order(arm, "while self.repeatPurchase != nil || ModalPresentationProbe.isAnythingPresented { "
                   "if self.repeatPurchase?.request == request { return } try? await Task.sleep(",
              "guard self.monitorMayAct(owner) else { return } }",
              "self.repeatPurchase = RepeatPurchase( request: request, analyst: analyst, "
              "isRunning: isRunning, report: ready())")
    start = _flat(_block(vm, "func generateAnalysis(askIfRepeat: Bool = true)"))
    assert start.index("let analyst = selectedPersona.compactName") < start.index("let task = Task {"), (
        "read when the question shows, it is whichever analyst is picked by then")
    model = _flat(_block(_code(_REPORT_MODELS), "struct RepeatPurchase"))
    assert model.count("\\(request.ticker) report by the \\(analyst)") == 2, (
        "it may show over another company: both sentences name the one it asks about")


def test_the_question_names_the_price_and_opens_the_report_they_have():
    content = _code(_CONTENT)
    at = content.index('.alert("Buy the same report again?"')
    alert = _flat(content[at:content.index("Text(question.message)", at)])
    assert "presenting: viewModel.repeatPurchase" in alert
    assert 'if let report = question.report { Button("Open My Report") { handleReportTapped(report) } }' in alert
    assert ('Button("Buy Again · \\(viewModel.analysisCost.credits) credits") { '
            "appState.pendingResearchRerun = question.request }") in alert, (
        "run from here it stays on the tab the question stood over, and a refusal has nowhere to show")
    assert 'Button("Cancel", role: .cancel) { }' in alert
    assert "viewModel.repeatPurchase = nil" in _block(content[content.index("struct ResearchViewWithBinding"):], ".onPresentationReset")
    assert "repeatPurchase = nil" in _block(_code(_VM), "func handleIdentityChange(isActiveTab: Bool) async")
    report = _flat(_code(_REPORT))
    assert "onRunAgain: { showRunAgainConfirm = true }," in report
    assert 'Button("Run Again · \\(AnalysisCost.standard.credits) credits") { handleRunAgain() }' in report


# ── 3. Nothing the user typed or wrote goes without a question ───────────────

#: Every call in a view that takes a ticker out, by file. A new one must ask as these do.
_DOORS = {
    _TRACKING: ["viewModel.removeAsset(asset, from: portfolio?.id)", "viewModel.removeAssetFromAll(asset)"],
    _MANAGE: ["viewModel.removeTickers(toRemove, from: portfolio.id)"],
    _EDIT: ["viewModel.removeTickers(toRemove, from: portfolio.id)"],
    _PICKER: ["onToggle(portfolioId, false)"],
    _UPDATES: ["onRemoveTicker?(ticker)", "onRemoveTicker?(ticker)"],
}
_REMOVAL = re.compile(  # `onToggle(id, true)` puts the ticker in
    r"\b(?:viewModel\.remove(?:Asset|AssetFromAll|Tickers)|onRemoveTicker\?|onToggle)"
    r"\((?![\w.]+, true\))(?:[^()]|\([^()]*\))*\)")


def test_every_way_to_take_a_ticker_out_is_known():
    found = {}
    for path in sorted((_IOS / "Views").rglob("*.swift")):
        calls = _REMOVAL.findall(_code(path))
        if calls and (path in _DOORS or "PortfolioStore" in _code(path) or "TrackingViewModel" in _code(path)):
            found[path] = calls
    assert found == _DOORS, "a new way to take a ticker out: does it ask before a typed amount goes?"
    server = {p.name: n for p in sorted(_IOS.rglob("*.swift"))
              if (n := len(re.findall(r"endpoint: \.removeFromWatchlist\(", _code(p))))}
    assert server == {"TrackingViewModel.swift": 1, "UpdatesViewModel.swift": 1, "PortfolioStore.swift": 1,
                      "OnboardingViewModel.swift": 1}, (
        "a new way off the watchlist: the server takes the ticker out of every portfolio with it")


def test_a_typed_amount_never_goes_without_a_question():
    question = _flat(_code(_QUESTION))
    _in_order(question, "init?( of tickers: [String], from portfolio: Portfolio, amountsAreKnown: Bool = true,",
              "let losing = tickers.filter(portfolio.hasAmount)",
              'if !losing.isEmpty { message = "The amount you entered for ',
              '} else if !amountsAreKnown { message = "Any amount you entered for ', "} else { return nil }")
    assert 'Button("Cancel", role: .cancel) {}' in question
    assert 'Button("Remove", role: .destructive, action: question.remove)' in question
    assert "items.contains { $0.ticker == ticker.uppercased() && $0.isHolding }" in _block(
        _code(_PORTFOLIO), "func hasAmount(for ticker: String) -> Bool")

    held = _flat(_block(_code(_TRACKING)[_code(_TRACKING).index("struct AssetsTabContent: View"):],
                        "private var holdingsList: some View"))
    _in_order(held, "onRemoveAsset: { asset in let portfolio = viewModel.portfolioStore.activePortfolio "
                    "let remove = { viewModel.removeAsset(asset, from: portfolio?.id) }",
              "HoldingRemoval(of: [asset.ticker], from: $0, remove: remove)", "if removal == nil { remove() }")
    _in_order(held, "onRemoveFromAll: { asset in let remove = { viewModel.removeAssetFromAll(asset) }",
              "guard viewModel.canEditHoldings else { return remove() }",
              "removal = HoldingRemoval(everywhere: asset.ticker, remove: remove) }")
    for path, header in ((_MANAGE, "private func handleDelete(at offsets: IndexSet)"),
                         (_EDIT, "private func handleDeleteTicker(at offsets: IndexSet)")):
        body = _flat(_block(_code(path), header))
        _in_order(body, "let remove = { viewModel.removeTickers(toRemove, from: portfolio.id) }",
                  "removal = HoldingRemoval(of: toRemove, from: ", "if removal == nil { remove() }")
    updates = _flat(_block(_code(_UPDATES), "struct ManageAssetsSheet: View"))
    assert ("if !knowsAmounts || PortfolioStore.shared.portfolios.contains(where: { $0.hasAmount(for: ticker) }) { "
            "removal = HoldingRemoval(everywhere: ticker) { onRemoveTicker?(ticker) } } else { "
            "onRemoveTicker?(ticker) }") in updates
    for path in _DOORS:
        assert _code(path).count(".holdingRemovalQuestion($removal)") == 1, f"{path.name} never shows its question"


def test_an_amount_typed_on_another_device_is_asked_about_too():
    """Neither place reads the portfolios on a schedule of its own: what is in memory may be hours
    old, and an amount missing there is deleted without a word."""
    updates = _flat(_block(_code(_UPDATES), "struct ManageAssetsSheet: View"))
    assert "@State private var knowsAmounts = false" in updates
    assert ".task { knowsAmounts = await PortfolioStore.shared.loadPortfolios() }" in updates
    picker = _code(_PICKER)
    assert "if ticked.contains(portfolio.id) { takeOut(of: portfolio.id) } else { onToggle(portfolio.id, true) }" in _flat(
        _block(picker, "private var rows: some View"))
    assert "isRead = await store.loadPortfolios()" in _block(picker, "private func load() async")
    _in_order(_flat(_block(picker, "private func takeOut(of portfolioId: String)")),
              "let remove = { onToggle(portfolioId, false) }",
              "store.portfolios.first { $0.id == portfolioId }.flatMap { "
              "HoldingRemoval(of: [ticker], from: $0, amountsAreKnown: amountsAreKnown, remove: remove) }",
              "if let known = question(amountsAreKnown: true) { removal = known } "
              "else if isRead { remove() } else { isWaiting = true",
              "let wasRead = await store.loadPortfolios()", "isWaiting = false",
              "if let asked = question(amountsAreKnown: wasRead) { removal = asked } else { remove() }")


def test_the_question_under_the_star_comes_even_when_the_popup_has_closed():
    """It was the popup's own. Closed before the read had ended, or with a second tick tapped
    meanwhile, the ticker simply stayed and nobody was told."""
    picker = _code(_PICKER)
    host = _flat(_block(picker, "private struct PortfolioPicker: ViewModifier"))
    menu = _flat(_block(picker, "struct PortfolioPickerMenu: View"))
    assert "@State private var removal: HoldingRemoval?" in host
    _in_order(host, "PortfolioPickerMenu(", "removal: $removal", ".holdingRemovalQuestion($removal)")
    assert "@Binding var removal: HoldingRemoval?" in menu
    assert "isDisabled: isWaiting && ticked.contains(portfolio.id)" in menu, "two answers, one question"


def test_the_row_stays_while_the_question_is_open():
    """The destructive role slides the row away at the tap; the question comes after it."""
    rows = _flat(_code(_ROWS))
    assert "Button(role: asksBeforeRemoving(asset) ? nil : .destructive) {" in rows
    held = _flat(_block(_code(_TRACKING)[_code(_TRACKING).index("struct AssetsTabContent: View"):],
                        "private var holdingsList: some View"))
    assert ("asksBeforeRemoving: { asset in viewModel.portfolioStore.activePortfolio?"
            ".hasAmount(for: asset.ticker) == true }") in held, "not the rows the question is asked for"


def test_the_welcome_pages_take_back_only_what_they_added():
    """They also show on a new phone of an account that has its lists: there the second tap on Apple
    took it out of every portfolio, with the amount typed for it."""
    dto = _flat(_block(_code(_PORTFOLIO), "struct WatchlistAddResponseDTO: nonisolated Codable"))
    for field in ("let ticker: String", "let assetType: String?", "let alreadyTracked: Bool?",
                  "let inActiveGroup: Bool?", 'case assetType = "asset_type"',
                  'case alreadyTracked = "already_tracked"', 'case inActiveGroup = "in_active_group"'):
        assert field in dto, f"`{field}`: the answer does not decode, or says nothing"
    welcome = _code(_WELCOME)
    _in_order(_flat(_block(welcome, "private func add(_ symbol: String, assetType: String?)")),
              "let earlier = writes[symbol] writes[symbol] = Task {", "let ours = await earlier?.value",
              "responseType: WatchlistAddResponseDTO.self", "saveStates[symbol] = .saved",
              # Saved, and in no portfolio: no screen would show it (2026-12-31).
              "if added.inActiveGroup == false { saveStates[symbol] = .failed(",
              "return added.alreadyTracked == false ? added : ours",
              "} catch {", "return ours }")
    _in_order(_flat(_block(welcome, "private func remove(_ symbol: String)")),
              "let earlier = writes[symbol] writes[symbol] = Task {",
              "guard let added = await earlier?.value else { removeErrors[symbol] = unconfirmed[symbol] return nil }",
              "endpoint: .removeFromWatchlist(stockId: added.ticker, assetType: added.assetType) )", "return nil",
              "} catch {", "return added }")


def test_a_chat_is_deleted_by_the_yes_only():
    callers = [p.name for p in sorted((_IOS / "Views").rglob("*.swift")) for _ in re.findall(r"\.deleteSession\(", _code(p))]
    assert callers == [_CHAT.name], f"another way to delete a chat: {callers}"
    chat = _code(_CHAT)
    assert _flat(_block(chat, "private func handleDelete(_ item: ChatHistoryItem)")) == "{ menuItem = nil deletingItem = item }"
    alert = _flat(chat[chat.index('.alert("Delete this chat?"'):])
    _in_order(alert, "presenting: deletingItem) { item in", 'Button("Cancel", role: .cancel) {}',
              'Button("Delete", role: .destructive) { if let sid = item.sessionId { viewModel.deleteSession(sid) } }',
              "} message: { item in")


# ── 4. Back returns to the list ──────────────────────────────────────────────


@pytest.mark.parametrize("path,state,screen,opens", [
    (_WHALES, "openedWhaleId", "WhaleProfileView(whaleId: whaleId)", 3),
    (_TRADES, "openedTrade", "TradeGroupDetailView(activity: trade.activity, whaleName: trade.whaleName)", 1),
], ids=["investors", "filings"])
def test_a_see_all_list_opens_on_top_of_itself(path, state, screen, opens):
    code = _code(path)
    assert not re.search(r"viewModel\.(?:view\w*(?:Whale|Trade)\w*\(|selected\w+)", code), (
        "opened through the tab root, whose own destination takes this list's place: Back skips it")
    assert len(re.findall(rf"{state} = (?!nil)", code)) == opens
    assert re.search(rf"\.navigationDestination\(item: \${state}\) {{ \w+ in {re.escape(screen)} }}", _flat(code))
    assert f"{state} = nil" in _block(code, ".onPresentationReset"), "a push tap lands under it"


def test_the_tracking_tab_itself_takes_both_lists_down():
    """The page on top of a list covers it, and a covered page never hears the reset: after Deep
    Research or a widget tap, Tracking came back to the investor that was opened from the list."""
    tab = _code(_TRACKING)
    tab = _braces(tab, tab.index("{", tab.index("struct TrackingContentViewWithBinding: View")))
    reset = _flat(_block(tab, ".onPresentationReset"))
    lists = re.findall(r"\.navigationDestination\(isPresented: \$viewModel\.(\w+)\)", _code(_TRACKING))
    assert sorted(lists) == ["showAllTrades", "showAllWhales"], f"another list pushed by a tab's content: {lists}"
    for shown in lists:
        assert f" viewModel.{shown} = false " in reset, f"`{shown}` stays open under whatever comes next"


# ── Mutations ────────────────────────────────────────────────────────────────

_investors = lambda: test_a_see_all_list_opens_on_top_of_itself(  # noqa: E731
    _WHALES, "openedWhaleId", "WhaleProfileView(whaleId: whaleId)", 3)
_filings = lambda: test_a_see_all_list_opens_on_top_of_itself(  # noqa: E731
    _TRADES, "openedTrade", "TradeGroupDetailView(activity: trade.activity, whaleName: trade.whaleName)", 1)

_MUTATIONS = [
    ("place-not-sent", _ENDPOINT, '            if let before { q["before"] = before }\n', "",
     test_the_older_page_is_asked_for_by_the_last_rows_place),
    ("half-a-place", _POLLING, '"\\(createdAt)|\\(id)"', '"\\(createdAt)"',
     test_the_older_page_is_asked_for_by_the_last_rows_place),
    ("same-page-for-ever", _VM, "                    edge = page.last ?? edge\n", "",
     test_the_older_page_is_asked_for_by_the_last_rows_place),
    ("page-one-again-accepted", _VM, "guard page.allSatisfy({ $0.isOlder(than: edge) }) else {", "guard true else {",
     test_the_older_page_is_asked_for_by_the_last_rows_place),
    ("refresh-leaves-old-rows", _VM, "        wantsOlderReports = true\n        let task", "        let task",
     test_a_full_load_reads_to_the_end_and_a_poll_does_not),
    ("poll-reads-everything", _VM, "if self.isOlderReportRunning, self.olderReportsTask == nil { self.wantsOlderReports = true }",
     "self.wantsOlderReports = true", test_a_full_load_reads_to_the_end_and_a_poll_does_not),
    ("poll-starts-the-read-over", _VM, "if self.isOlderReportRunning, self.olderReportsTask == nil {",
     "if self.isOlderReportRunning {", test_a_full_load_reads_to_the_end_and_a_poll_does_not),
    ("poll-ends-too-early", _VM,
     "                    if self.olderReportsTask != nil || self.loadTask != nil { continue }\n", "",
     test_a_full_load_reads_to_the_end_and_a_poll_does_not),
    ("poll-ends-while-it-loads", _VM, "self.olderReportsTask != nil || self.loadTask != nil",
     "self.olderReportsTask != nil", test_a_full_load_reads_to_the_end_and_a_poll_does_not),
    ("two-reads-at-once", _VM, "        guard let edge else { return }\n        olderReportsTask?.cancel()\n",
     "        guard let edge else { return }\n", test_a_full_load_reads_to_the_end_and_a_poll_does_not),
    ("short-page-never-complete", _VM, "                olderReportsPhase = .complete\n            } else if", "            } else if",
     test_a_full_load_reads_to_the_end_and_a_poll_does_not),
    ("list-changes-while-picking", _VM, "        if isSelectingReports && !reports.isEmpty { return }\n", "",
     test_the_rows_do_not_move_while_the_user_picks),
    ("a-page-goes-straight-in", _VM, "                    self.showReportsHeld()\n",
     "                    self.reports = self.backendReportsHeld.map { AnalysisReport.from($0) }\n",
     test_the_rows_do_not_move_while_the_user_picks),
    ("done-does-not-catch-up", _VM, "        showReportsHeld()   // what arrived meanwhile\n", "",
     test_the_rows_do_not_move_while_the_user_picks),
    ("tap-done-for-ever", _VM, "        if olderReportsPhase == .heldBack { olderReportsPhase = .complete }\n", "",
     test_the_rows_do_not_move_while_the_user_picks),
    ("done-in-the-view-only", _CONTENT, "            viewModel.exitSelectionMode()\n", "            viewModel.isSelectingReports = false\n",
     test_the_rows_do_not_move_while_the_user_picks),
    ("held-back-not-said", _VM, "self.isHoldingOlderReportsBack ? .heldBack : .complete", ".complete",
     test_the_older_page_is_asked_for_by_the_last_rows_place),
    ("new-card-waits-for-done", _VM, "        if isSelectingReports { exitSelectionMode() }   // the new card would wait for \"Done\"\n", "",
     test_the_rows_do_not_move_while_the_user_picks),
    ("deleted-comes-back", _VM, "            .filter { !dismissedReportIds.contains($0.id) }\n            .map { AnalysisReport.from($0) }\n",
     "            .map { AnalysisReport.from($0) }\n",
     test_a_deleted_report_stays_gone_and_another_account_gets_nothing),
    ("next-account-sees-them", _VM, "        dropReportsHeld()\n        reports = []\n        selectedReportIds",
     "        reports = []\n        selectedReportIds", test_a_deleted_report_stays_gone_and_another_account_gets_nothing),
    ("old-read-goes-on", _VM, "        olderReportsTask?.cancel()\n        olderReportsTask = nil\n        olderReportsPhase = .unknown",
     "        olderReportsTask = nil\n        olderReportsPhase = .unknown",
     test_a_deleted_report_stays_gone_and_another_account_gets_nothing),
    ("gap-silent", _VM, "if self.olderReportsPhase == .loading { self.olderReportsPhase = .failed }", "",
     test_missing_older_reports_are_said_with_a_way_out),
    ("notice-without-a-button", _CONTENT, "onRetryOlder: { viewModel.retryOlderReports() }", "onRetryOlder: nil",
     test_missing_older_reports_are_said_with_a_way_out),
    ("no-match-too-early", _LIST, "} else if sections.isEmpty, isFiltered, let stillToCome {", "} else if false, let stillToCome {",
     test_missing_older_reports_are_said_with_a_way_out),
    ("spins-until-done", _LIST, "            if olderPhase == .loading { ProgressView() }\n", "            ProgressView()\n",
     test_missing_older_reports_are_said_with_a_way_out),
    ("held-back-silent", _LIST, 'case .heldBack: return "Tap Done to see your older analyses."', "case .heldBack: return nil",
     test_missing_older_reports_are_said_with_a_way_out),
    ("select-all-says-nothing", _VM, "if olderReportsPhase != .complete && areAllVisibleReportsSelected {",
     "if false && areAllVisibleReportsSelected {", test_missing_older_reports_are_said_with_a_way_out),
    ("generate-does-not-ask", _VM, "func generateAnalysis(askIfRepeat: Bool = true)", "func generateAnalysis(askIfRepeat: Bool = false)",
     test_every_purchase_asks_and_only_a_yes_does_not),
    ("run-again-does-not-ask", _REPORT_MODELS, "var askIfRepeat = true", "var askIfRepeat = false",
     test_every_purchase_asks_and_only_a_yes_does_not),
    ("flag-not-sent", _ENDPOINT, "investorPersona: persona, askIfRepeat: askIfRepeat)", "investorPersona: persona, askIfRepeat: true)",
     test_every_purchase_asks_and_only_a_yes_does_not),
    ("yes-asks-for-ever", _VM, "ownerId: owner, askIfRepeat: false)", "ownerId: owner, askIfRepeat: true)",
     test_every_purchase_asks_and_only_a_yes_does_not),
    ("repeat-monitored-as-a-run", _POLLING, "                    if response.isRepeat == true {", "                    if false {",
     test_a_repeat_starts_nothing_and_ends_in_the_question),
    ("repeat-takes-a-slot", _VM, "                        self.repeatPurchase = RepeatPurchase(",
     "                        self.inFlightReportIds.insert(existingId)\n                        self.repeatPurchase = RepeatPurchase(",
     test_a_repeat_starts_nothing_and_ends_in_the_question),
    ("next-account-is-asked", _VM, "                            guard self.monitorMayAct(owner) else { return }\n                            if isRunning {",
     "                            if isRunning {", test_a_repeat_starts_nothing_and_ends_in_the_question),
    ("next-account-is-asked-later", _VM, "                            try? await Task.sleep(nanoseconds: 300_000_000)\n                            guard self.monitorMayAct(owner) else { return }\n",
     "                            try? await Task.sleep(nanoseconds: 300_000_000)\n",
     test_the_question_waits_until_it_can_be_seen_and_is_asked_once),
    ("asked-behind-a-report", _VM, "while self.repeatPurchase != nil || ModalPresentationProbe.isAnythingPresented {",
     "while self.repeatPurchase != nil {", test_the_question_waits_until_it_can_be_seen_and_is_asked_once),
    ("wiped-by-another-answer", _VM, "while self.repeatPurchase != nil || ModalPresentationProbe.isAnythingPresented {",
     "while ModalPresentationProbe.isAnythingPresented {", test_the_question_waits_until_it_can_be_seen_and_is_asked_once),
    ("asked-twice", _VM, "                            if self.repeatPurchase?.request == request { return }\n", "",
     test_the_question_waits_until_it_can_be_seen_and_is_asked_once),
    ("names-another-analyst", _VM, "request: request, analyst: analyst, isRunning", "request: request, analyst: self.selectedPersona.compactName, isRunning",
     test_the_question_waits_until_it_can_be_seen_and_is_asked_once),
    ("yes-stays-behind", _CONTENT, "                appState.pendingResearchRerun = question.request\n",
     "                viewModel.rerunAnalysis(question.request)\n",
     test_the_question_names_the_price_and_opens_the_report_they_have),
    ("question-without-the-price", _CONTENT, 'Button("Buy Again · \\(viewModel.analysisCost.credits) credits")', 'Button("Buy Again")',
     test_the_question_names_the_price_and_opens_the_report_they_have),
    ("question-over-another-screen", _CONTENT, "            viewModel.repeatPurchase = nil\n        }\n        .fullScreenCover",
     "        }\n        .fullScreenCover", test_the_question_names_the_price_and_opens_the_report_they_have),
    ("menu-spends-at-the-tap", _REPORT, "onRunAgain: { showRunAgainConfirm = true },", "onRunAgain: handleRunAgain,",
     test_the_question_names_the_price_and_opens_the_report_they_have),
    ("a-seventh-door", _EDIT, "    private func handleDeleteTicker(at offsets: IndexSet) {\n",
     "    private func clearAll() { viewModel.removeTickers(liveTickers, from: portfolio.id) }\n\n"
     "    private func handleDeleteTicker(at offsets: IndexSet) {\n", test_every_way_to_take_a_ticker_out_is_known),
    ("never-asks", _QUESTION, "if !losing.isEmpty {", "if false {", test_a_typed_amount_never_goes_without_a_question),
    ("unread-amounts-go", _QUESTION, "} else if !amountsAreKnown {", "} else if false {",
     test_a_typed_amount_never_goes_without_a_question),
    ("a-value-is-not-an-amount", _PORTFOLIO, "$0.ticker == ticker.uppercased() && $0.isHolding", "$0.ticker == ticker && $0.shares != nil",
     test_a_typed_amount_never_goes_without_a_question),
    ("swipe-removes-first", _TRACKING, "                if removal == nil { remove() }\n", "                remove()\n",
     test_a_typed_amount_never_goes_without_a_question),
    ("swipe-in-another-portfolio", _TRACKING, "viewModel.removeAsset(asset, from: portfolio?.id)",
     "viewModel.removeAsset(asset, from: viewModel.portfolioStore.activePortfolioId)", test_every_way_to_take_a_ticker_out_is_known),
    ("star-does-not-ask", _PICKER,
     "if let asked = question(amountsAreKnown: wasRead) { removal = asked } else { remove() }", "remove()",
     test_an_amount_typed_on_another_device_is_asked_about_too),
    ("star-decides-from-memory", _PICKER, "} else if isRead {", "} else if true {",
     test_an_amount_typed_on_another_device_is_asked_about_too),
    ("star-trusts-a-failed-read", _PICKER, "question(amountsAreKnown: wasRead)", "question(amountsAreKnown: true)",
     test_an_amount_typed_on_another_device_is_asked_about_too),
    ("star-question-dies-with-the-popup", _PICKER, "    @Binding var removal: HoldingRemoval?\n",
     "    @State private var removal: HoldingRemoval?\n",
     test_the_question_under_the_star_comes_even_when_the_popup_has_closed),
    ("star-loses-a-second-removal", _PICKER, "isDisabled: isWaiting && ticked.contains(portfolio.id)", "isDisabled: false",
     test_the_question_under_the_star_comes_even_when_the_popup_has_closed),
    ("unread-lists-are-empty", _UPDATES, "if !knowsAmounts || PortfolioStore.shared.portfolios", "if PortfolioStore.shared.portfolios",
     test_a_typed_amount_never_goes_without_a_question),
    ("never-read", _UPDATES, "        .task { knowsAmounts = await PortfolioStore.shared.loadPortfolios() }\n",
     "        .task { knowsAmounts = true }\n", test_an_amount_typed_on_another_device_is_asked_about_too),
    ("welcome-deletes-what-was-there", _WELCOME, "added.alreadyTracked == false ? added : ours", "added",
     test_the_welcome_pages_take_back_only_what_they_added),
    ("welcome-does-not-wait", _WELCOME, "            guard let added = await earlier?.value else {\n"
     "                removeErrors[symbol] = unconfirmed[symbol]\n                return nil\n            }\n",
     "            let added = WatchlistAddResponseDTO(ticker: symbol, assetType: nil, alreadyTracked: nil)\n",
     test_the_welcome_pages_take_back_only_what_they_added),
    ("welcome-forgets-what-stayed", _WELCOME, "                return added\n            }\n", "                return nil\n            }\n",
     test_the_welcome_pages_take_back_only_what_they_added),
    ("answer-not-read", _PORTFOLIO, 'case alreadyTracked = "already_tracked"', "case alreadyTracked",
     test_the_welcome_pages_take_back_only_what_they_added),
    ("another-way-off-the-list", _WELCOME, "    private func remove(_ symbol: String) {\n",
     "    private func clear() async { try? await apiClient.request(endpoint: .removeFromWatchlist(stockId: \"AAPL\")) }\n\n"
     "    private func remove(_ symbol: String) {\n", test_every_way_to_take_a_ticker_out_is_known),
    ("question-not-drawn", _MANAGE, "            .holdingRemovalQuestion($removal)\n", "",
     test_a_typed_amount_never_goes_without_a_question),
    ("row-slides-away", _ROWS, "asksBeforeRemoving(asset) ? nil : .destructive", ".destructive",
     test_the_row_stays_while_the_question_is_open),
    ("chat-deleted-at-the-tap", _CHAT, "        menuItem = nil\n        deletingItem = item\n",
     "        menuItem = nil\n        if let sid = item.sessionId { viewModel.deleteSession(sid) }\n",
     test_a_chat_is_deleted_by_the_yes_only),
    ("investor-replaces-the-list", _WHALES, "        .navigationDestination(item: $openedWhaleId) { whaleId in",
     "        .navigationDestination(item: $viewModel.selectedWhaleId) { whaleId in", _investors),
    ("filing-replaces-the-list", _TRADES, "onTapped: { openedTrade = TradeGroupNavigation(activity: activity) }",
     "onTapped: { viewModel.viewTradeGroupDetail(activity) }", _filings),
    ("filing-over-another-screen", _TRADES, "        .onPresentationReset { openedTrade = nil }\n", "", _filings),
    ("investors-left-open", _TRACKING, "                viewModel.showAllWhales = false\n", "",
     test_the_tracking_tab_itself_takes_both_lists_down),
    ("filings-left-open", _TRACKING, "                viewModel.showAllTrades = false\n", "",
     test_the_tracking_tab_itself_takes_both_lists_down),
]


@pytest.mark.parametrize("path,old,new,guard", [m[1:] for m in _MUTATIONS], ids=[m[0] for m in _MUTATIONS])
def test_each_mutation_is_killed(monkeypatch, path, old, new, guard):
    real = Path.read_text
    source = real(path, encoding="utf-8")
    assert source.count(old) == 1, (
        f"`{old[:60]!r}` occurs {source.count(old)}x in {path.name}: re-derive this mutation")
    mutated = source.replace(old, new, 1)
    monkeypatch.setattr(
        Path, "read_text",
        lambda self, *a, **k: mutated if Path(self) == path else real(self, *a, **k))
    with pytest.raises((AssertionError, ValueError)):
        guard()
