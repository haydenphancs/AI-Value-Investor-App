"""An empty Reports list says WHY it is empty (whole-app check, 2026-12-27).

"No analyses yet · Generate your first analysis" was drawn for every empty list: while the first
load was still running, and after it had failed. An owner of fifty paid reports read it on a slow
or failing first load, and it stayed for up to five minutes after the server was back, because
`performBackendLoad` stamped a load without a list as fresh. A failed pull-to-refresh over a list
already on screen said nothing at all.

What is pinned, from the Swift source (no XCTest target), comment-stripped and brace-bound:

1. `ReportsListPhase` says what the list knows; `reportsPhase` starts `.loading`, is
   `private(set)`, and goes back to `.loading` for the next identity and for a refused pass.
2. Only a list answer that was APPLIED makes a load fresh or the phase `.loaded`, and a tab
   entry skips its read only while the phase is `.loaded` (a failed refresh leaves the stamp
   young: found in the simulator, "Couldn't refresh" outlived the outage by the whole window).
3. A real failure without rows is `.failed`; a full load that ends without a list keeps the rows
   and says so (`.stale`). The 5 s poll can never set `.stale` (a note that blinks). The Error
   box is only for the Research side: over the Reports side it said the card's words twice.
4. "Try Again" replaces a load that is still running instead of joining it.
5. The view draws loading / failed BEFORE the filter and first-run branches, and has no default
   for the phase.
6. ContentView hands both over.

Every guard has a mutation behind it (in memory only: other sessions read these files).
"""

import re
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"
_VM = _IOS / "ViewModels/ResearchViewModel.swift"
_MODELS = _IOS / "Models/ResearchModels.swift"
_LIST = _IOS / "Views/Organisms/ReportsListSection.swift"
_CONTENT = _IOS / "ContentView.swift"

_LOAD = "func loadReports() async"
_PERFORM = "private func performBackendLoad() async"
_NOTE = "private func noteReportsDidNotArrive()"
_RETRY = "func retryReportsLoad()"
_ENTRY = "func loadIfStale(maxAge: TimeInterval = ResearchViewModel.stalenessWindow) async"
_IDENTITY = "func handleIdentityChange(isActiveTab: Bool) async"
_STALE_GUARD = "guard seq > reportsAppliedSeq else"
_REFUSAL = "if case .signInRequired = appError"
_ARRIVED = "if appliedReportAnswers != answersBefore"


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?m)(?<![:\"])//.*$", "", src)


def _code(path: Path) -> str:
    assert path.exists(), f"{path} moved: update this guard, do not delete it"
    return _strip_comments(path.read_text(encoding="utf-8"))


def _span(src: str, header: str) -> tuple[int, int]:
    """(start, end) of the braces that follow the ONE occurrence of `header`."""
    assert src.count(header) == 1, f"`{header}` occurs {src.count(header)}x: re-derive this scan"
    start = src.index("{", src.index(header) + len(header) - (1 if header.endswith("{") else 0))
    depth = 0
    for i in range(start, len(src)):
        depth += (src[i] == "{") - (src[i] == "}")
        if depth == 0:
            return start, i + 1
    raise AssertionError(f"unbalanced braces after `{header}`")


def _block(src: str, header: str) -> str:
    a, b = _span(src, header)
    return src[a:b]


def _without(src: str, header: str) -> str:
    a, b = _span(src, header)
    return src[:a] + src[b:]


def _do_and_catch(load: str) -> tuple[str, str]:
    assert load.count("do {") == 1 and load.count("} catch {") == 1, "re-derive: not one do/catch"
    at = load.index("} catch {")
    return load[load.index("do {"):at], load[at:]


def _writes(src: str) -> list[str]:
    return [m.strip() for m in re.findall(r"\breportsPhase\s*=(?!=)\s*([^\n]+)", src)]


# ── 1. The phase and its resets ──────────────────────────────────────────────


def test_the_phase_starts_unread_and_only_the_view_model_moves_it():
    models = _block(_code(_MODELS), "enum ReportsListPhase: Equatable")
    for case in ("case loading", "case loaded", "case stale", "case failed(message: String)"):
        assert case in models, f"ReportsListPhase lost `{case}`"
    vm = _code(_VM)
    assert re.search(
        r"@Published private\(set\) var reportsPhase: ReportsListPhase = \.loading\b", vm), (
        "the list must start unread (`.loading`) and only the ViewModel may move it")


def test_the_next_identity_starts_unread():
    body = _block(_code(_VM), _IDENTITY)
    gate = "guard isActiveTab else { return }"
    assert body.count(gate) == 1, "re-derive: the isActiveTab return moved"
    assert _writes(body[:body.index(gate)]) == [".loading"], (
        "a new identity keeps the previous one's phase: `.loaded` over a list just emptied says "
        "\"No analyses yet\" to an account whose reports were never read")


def test_a_hidden_tab_never_joins_the_last_identitys_load():
    vm = _code(_VM)
    body = _block(vm, _IDENTITY)
    gate = "guard isActiveTab else { return }"
    assert re.search(r"if !isActiveTab \{ loadTask\?\.cancel\(\) \}\s*$", body[:body.index(gate)]), (
        "a load of the previous identity stays joinable: re-entering the tab while it runs ends "
        "with nothing applied, and \"Loading your analyses…\" never goes away")
    join = _block(vm, "private func loadBackendData() async")
    assert "if let running = loadTask, !running.isCancelled {" in join, "a cancelled load is joined"


def test_deleting_a_full_page_is_not_an_empty_account():
    body = _block(_code(_VM), "func deleteSelectedReports() async")
    said = ("if reports.isEmpty, olderReportsPhase != .complete || reportsPhase != .loaded "
            "{ reportsPhase = .loading }")
    assert body.count(said) == 1 and _writes(body) == [".loading }"], (
        "\"No analyses yet\" stands for as long as 50 deletes take, over reports not loaded yet")
    assert -1 < body.find("exitSelectionMode()") < body.index(said) < body.index("withTaskGroup"), (
        "it must be said between the rows going and the deletes")
    assert body.rindex("await loadReports()") > body.index("withTaskGroup"), (
        "nothing reads the list after the deletes, so the loading state never ends")
    ended = "if reportsPhase == .loading, !reports.isEmpty { noteReportsDidNotArrive() }"
    assert body.find(ended) > body.rindex("await loadReports()"), (
        "that read failed over rows that came in meanwhile: the list stays \"loading\" for good")


# ── 2. Only a list that arrived is fresh ─────────────────────────────────────


def test_only_an_applied_answer_counts_as_a_list():
    vm = _code(_VM)
    assert len(re.findall(r"\bappliedReportAnswers\s*&\+=\s*1\b", vm)) == 1, (
        "the answer counter is bumped more than once, or never")
    assert len(re.findall(r"\bappliedReportAnswers\s*(?:=(?!=)|[-+*/&|^%<>]+=)", vm)) == 2, (
        "the answer counter is written elsewhere too (its declaration and one bump are allowed)")
    do_part, catch = _do_and_catch(_block(vm, _LOAD))
    assert "appliedReportAnswers" not in catch, "a failed or refused read counts as a list"
    guard_end = _span(do_part, _STALE_GUARD)[1]
    at = do_part.index("appliedReportAnswers &+= 1")
    assert at > guard_end, "a superseded answer counts as a list"
    assert at > do_part.find("showReportsHeld()") > -1, (
        "the answer is counted before its rows are applied")
    assert _writes(do_part) == [".loaded"] and do_part.index("reportsPhase = .loaded") > guard_end, (
        "a superseded answer calls the list loaded")


def test_a_load_without_a_list_is_never_stamped_fresh():
    perf = _block(_code(_VM), _PERFORM)
    capture = "let answersBefore = appliedReportAnswers"
    assert perf.count(capture) == 1 and perf.index(capture) < perf.index("async let reportsTask"), (
        "the answer counter is read after the loads started, so a quick answer is not seen")
    assert "lastLoadedAt = Date()" in _block(perf, _ARRIVED), "the stamp left its arrival check"
    assert "lastLoadedAt" not in _without(perf, _ARRIVED), (
        "a load whose list never arrived is stamped fresh: \"No analyses yet\" stays for five "
        "minutes after the server is back")


def test_a_tab_entry_reads_again_unless_the_newest_read_brought_the_list():
    entry = _block(_code(_VM), _ENTRY)
    skip = re.findall(r"\bif ([^{}]+) \{ return \}", entry)
    assert len(skip) == 1 and entry.count("return") == 1, f"re-derive: the skips are {skip}"
    asked = [c.strip() for c in skip[0].split(",")]
    assert asked == [
        "reportsPhase == .loaded", "let last = lastLoadedAt",
        "Date().timeIntervalSince(last) < maxAge",
    ], (
        "a tab entry skips its read on something else than `the newest read brought the list, and "
        f"recently`: a failed refresh stays on screen for the rest of the window ({asked})")
    assert entry.index("{ return }") < entry.index("await loadBackendData()")


# ── 3. What a failure says ───────────────────────────────────────────────────


def test_a_failed_first_read_is_a_failed_state_not_an_empty_list():
    _, catch = _do_and_catch(_block(_code(_VM), _LOAD))
    assert _writes(_block(catch, _REFUSAL)) == [".loading"], (
        "a refused pass drops the rows, so whatever lifts its gate must read them again first")
    rest = _without(catch, _REFUSAL)
    empty = _block(rest, "if reports.isEmpty")
    assert _writes(empty) == [".failed(message: appError.message)"], (
        "a failed read with no rows on screen no longer says it failed")
    assert _writes(_without(rest, "if reports.isEmpty")) == [], (
        "a failed read moves the phase although rows are on screen: every lost 5 s tick would "
        "blink a notice")


def test_the_error_box_never_covers_a_list_that_says_it_itself():
    _, catch = _do_and_catch(_block(_code(_VM), _LOAD))
    empty = _block(catch, "if reports.isEmpty")
    box = "if selectedTab != .reports"
    assert empty.count(box) == 1 and "self.error = appError.message" in _block(empty, box), (
        "a failed first load says nothing on the Research side, where the list is not in view")
    assert "self.error" not in _without(empty, box), (
        "the Error box covers the card that says the same thing and holds the Try Again")
    assert "self.error" not in _without(catch, "if reports.isEmpty"), (
        "a lost 5 s tick over rows raises an Error box")


def test_a_refresh_that_brings_no_list_says_so_and_the_poll_cannot():
    vm = _code(_VM)
    note = _block(vm, _NOTE)
    rows = _block(note, "if !reports.isEmpty")
    assert _writes(rows) == [".stale"], "a failed refresh over rows says nothing"
    ended = _block(note, "else if reportsPhase == .loading")
    assert len(_writes(ended)) == 1 and _writes(ended)[0].startswith(".failed("), (
        "a first load that ended without any outcome spins forever")
    # The only writer of `.stale`, called only by the full load: never by the 5 s poll.
    assert _writes(_without(vm, _NOTE)).count(".stale") == 0, "`.stale` has a second writer"
    calls = len(re.findall(r"(?<!func )\bnoteReportsDidNotArrive\(\)", vm))
    perf = _block(vm, _PERFORM)
    delete = _block(vm, "func deleteSelectedReports() async")  # its closing read is a full one too
    assert calls == 2 and "noteReportsDidNotArrive()" in perf and "noteReportsDidNotArrive()" in delete, (
        "the not-refreshed note is raised outside the full load: a lost poll tick would blink it")
    missing = _block(perf, "else if !Task.isCancelled")
    assert "noteReportsDidNotArrive()" in missing, (
        "a load that a retry replaced speaks for the list")


# ── 4. Try Again ─────────────────────────────────────────────────────────────


def test_try_again_asks_again_even_while_an_old_load_is_open():
    vm = _code(_VM)
    retry = _block(vm, _RETRY)
    assert re.search(r"if isDeletingReports \{ return \}", retry), (
        "a retry races the delete fan-out")
    assert _writes(retry) == ["reports.isEmpty ? .loading : .loaded"], (
        "the notice stays after the tap, so a slow retry looks like a dead button")
    order = ["loadTask?.cancel()", "loadBackendData()", "startReportsPolling()"]
    at = [retry.find(step) for step in order]
    assert -1 not in at and at == sorted(at), (
        f"the retry no longer replaces the running load, reads again and re-arms the poll: {at}")
    load = _block(vm, "private func loadBackendData() async")
    assert "if !Task.isCancelled { self.loadTask = nil }" in load, (
        "a replaced load clears the slot its replacement holds, so the next caller starts a third")


# ── 5. The view ──────────────────────────────────────────────────────────────


def test_the_view_never_calls_an_unread_list_empty():
    view = _block(_code(_LIST), "struct ReportsListSection: View")
    assert re.search(r"(?m)^\s*let phase: ReportsListPhase\s*$", view), (
        "the phase must have no default: a caller that leaves it out says \"No analyses yet\"")
    body = _block(view, "var body: some View")
    branches = [
        "sections.isEmpty && isReconnecting", "sections.isEmpty && requiresSignIn",
        "sections.isEmpty, phase == .loading", "sections.isEmpty, case .failed(let message) = phase",
        "sections.isEmpty && isFiltered", "emptyFirstRunState",
    ]
    at = [body.find(b) for b in branches]
    assert -1 not in at and at == sorted(at), (
        f"loading and failed must come after the account gates and before the two branches that "
        f"state a fact about the user's reports: {at}")
    assert "loadingState" in _block(body, "phase == .loading")
    failed = _block(body, "case .failed(let message) = phase")
    assert "message: message" in failed and "onRetry: onRetryLoad" in failed, (
        "the failed state lost its reason or its Try Again")
    assert body.count("emptyFirstRunState") == 1


def test_rows_that_were_not_refreshed_say_so_with_a_way_out():
    view = _block(_code(_LIST), "struct ReportsListSection: View")
    text = _block(view, "private var notRefreshedMessage: String?")
    assert re.search(r"case \.stale:\s*return \"Couldn't refresh your analyses\.\"", text)
    assert "case .failed where !sections.isEmpty:" in text, (
        "a run started while the list was unread hides that the older reports are missing")
    notice = _block(_block(view, "private var loadNotice: some View"), "if let notRefreshedMessage")
    assert "InlineRetryNotice(" in notice and "onRetry: onRetryLoad" in notice
    body = _block(view, "var body: some View")
    top, bottom = body.find("if !isSelecting { loadNotice }"), body.find("if isSelecting { loadNotice }")
    assert -1 < top < body.index("sections.isEmpty && isReconnecting"), "the notice left the top of the list"
    assert bottom > body.rindex("list\n") and body.count("loadNotice") == 2, (
        "above the cards, a notice that comes or goes moves them under the finger that is picking "
        "reports to delete")


# ── 6. The wiring ────────────────────────────────────────────────────────────


def test_the_tab_hands_the_phase_and_the_retry_over():
    src = _code(_CONTENT)
    at = src.index("ReportsListSection(")
    call = src[at: src.index(".padding(.top", at)]
    assert "phase: viewModel.reportsPhase," in call
    assert "onRetryLoad: { viewModel.retryReportsLoad() }" in call


# ── Mutations ────────────────────────────────────────────────────────────────

_MUTATIONS = [
    ("starts-loaded", _VM, "ReportsListPhase = .loading", "ReportsListPhase = .loaded",
     test_the_phase_starts_unread_and_only_the_view_model_moves_it),
    ("public-setter", _VM, "@Published private(set) var reportsPhase", "@Published var reportsPhase",
     test_the_phase_starts_unread_and_only_the_view_model_moves_it),
    ("identity-keeps-phase", _VM, "        reportsPhase = .loading\n        identityEpoch &+= 1\n",
     "        identityEpoch &+= 1\n", test_the_next_identity_starts_unread),
    ("hidden-tab-joins-the-old-load", _VM, "        if !isActiveTab { loadTask?.cancel() }\n", "",
     test_a_hidden_tab_never_joins_the_last_identitys_load),
    ("cancelled-load-joined", _VM, "        if let running = loadTask, !running.isCancelled {\n            await running.value\n            return\n",
     "        if let running = loadTask {\n            await running.value\n            return\n",
     test_a_hidden_tab_never_joins_the_last_identitys_load),
    ("full-page-delete-says-empty", _VM,
     "        if reports.isEmpty, olderReportsPhase != .complete || reportsPhase != .loaded "
     "{ reportsPhase = .loading }\n", "",
     test_deleting_a_full_page_is_not_an_empty_account),
    ("said-only-of-a-full-page", _VM,
     "olderReportsPhase != .complete || reportsPhase != .loaded { reportsPhase",
     "olderReportsPhase != .complete { reportsPhase",
     test_deleting_a_full_page_is_not_an_empty_account),
    ("a-failed-closing-read-spins", _VM,
     "        if reportsPhase == .loading, !reports.isEmpty { noteReportsDidNotArrive() }\n", "",
     test_deleting_a_full_page_is_not_an_empty_account),
    ("failure-counts", _VM, "                reportsPhase = .failed(message: appError.message)\n",
     "                reportsPhase = .failed(message: appError.message)\n"
     "                appliedReportAnswers &+= 1\n", test_only_an_applied_answer_counts_as_a_list),
    ("never-counted", _VM, "            appliedReportAnswers &+= 1\n", "",
     test_only_an_applied_answer_counts_as_a_list),
    ("superseded-is-loaded", _VM, "            reportsAppliedSeq = seq\n            requiresSignIn",
     "            reportsPhase = .loaded\n            reportsAppliedSeq = seq\n            requiresSignIn",
     test_only_an_applied_answer_counts_as_a_list),
    ("stamped-without-a-list", _VM, "                noteReportsDidNotArrive()\n",
     "                noteReportsDidNotArrive()\n                lastLoadedAt = Date()\n",
     test_a_load_without_a_list_is_never_stamped_fresh),
    ("arrival-check-gone", _VM, "if appliedReportAnswers != answersBefore {", "if true {",
     test_a_load_without_a_list_is_never_stamped_fresh),
    ("stamp-alone-is-fresh", _VM, "if reportsPhase == .loaded, let last = lastLoadedAt",
     "if let last = lastLoadedAt", test_a_tab_entry_reads_again_unless_the_newest_read_brought_the_list),
    ("a-failed-refresh-is-fresh", _VM, "if reportsPhase == .loaded, let last = lastLoadedAt",
     "if reportsPhase != .loading, let last = lastLoadedAt",
     test_a_tab_entry_reads_again_unless_the_newest_read_brought_the_list),
    ("a-second-skip", _VM, "        await loadBackendData()\n    }\n\n    /// The signed-in identity changed",
     "        if reportsPhase == .stale { return }\n        await loadBackendData()\n    }\n\n"
     "    /// The signed-in identity changed",
     test_a_tab_entry_reads_again_unless_the_newest_read_brought_the_list),
    ("box-over-the-card", _VM, "if selectedTab != .reports { self.error = appError.message }",
     "self.error = appError.message", test_the_error_box_never_covers_a_list_that_says_it_itself),
    ("box-on-the-wrong-side", _VM, "if selectedTab != .reports { self.error = appError.message }",
     "if selectedTab == .reports { self.error = appError.message }",
     test_the_error_box_never_covers_a_list_that_says_it_itself),
    ("research-side-silent", _VM, "if selectedTab != .reports { self.error = appError.message }", "",
     test_the_error_box_never_covers_a_list_that_says_it_itself),
    ("poll-raises-the-box", _VM, "            showReportsHeld()\n            if reports.isEmpty {\n",
     "            self.error = appError.message\n            showReportsHeld()\n            if reports.isEmpty {\n",
     test_the_error_box_never_covers_a_list_that_says_it_itself),
    ("refusal-keeps-loaded", _VM,
     "                reportsPhase = .loading\n                // Drop rows", "                // Drop rows",
     test_a_failed_first_read_is_a_failed_state_not_an_empty_list),
    ("failure-silent", _VM, "                reportsPhase = .failed(message: appError.message)\n", "",
     test_a_failed_first_read_is_a_failed_state_not_an_empty_list),
    ("poll-blinks-a-notice", _VM, "            showReportsHeld()\n            if reports.isEmpty {\n",
     "            reportsPhase = .stale\n            showReportsHeld()\n            if reports.isEmpty {\n",
     test_a_failed_first_read_is_a_failed_state_not_an_empty_list),
    ("refresh-silent", _VM, "            reportsPhase = .stale\n", "",
     test_a_refresh_that_brings_no_list_says_so_and_the_poll_cannot),
    ("spins-forever", _VM, "            reportsPhase = .failed(message: AppError.unknown(message: \"\").message)\n",
     "", test_a_refresh_that_brings_no_list_says_so_and_the_poll_cannot),
    ("replaced-load-speaks", _VM, "} else if !Task.isCancelled {", "} else {",
     test_a_refresh_that_brings_no_list_says_so_and_the_poll_cannot),
    ("retry-joins", _VM, "        loadTask?.cancel()\n", "",
     test_try_again_asks_again_even_while_an_old_load_is_open),
    ("retry-notice-stays", _VM, "        reportsPhase = reports.isEmpty ? .loading : .loaded\n", "",
     test_try_again_asks_again_even_while_an_old_load_is_open),
    ("replaced-load-clears-the-slot", _VM, "if !Task.isCancelled { self.loadTask = nil }",
     "self.loadTask = nil", test_try_again_asks_again_even_while_an_old_load_is_open),
    ("phase-defaulted", _LIST, "    let phase: ReportsListPhase\n",
     "    var phase: ReportsListPhase = .loaded\n", test_the_view_never_calls_an_unread_list_empty),
    ("first-run-while-loading", _LIST, "sections.isEmpty, phase == .loading", "false, phase == .loading",
     test_the_view_never_calls_an_unread_list_empty),
    ("failed-without-retry", _LIST, "                    onRetry: onRetryLoad\n", "                    onRetry: nil\n",
     test_the_view_never_calls_an_unread_list_empty),
    ("stale-silent", _LIST, "            return \"Couldn't refresh your analyses.\"\n",
     "            return nil\n", test_rows_that_were_not_refreshed_say_so_with_a_way_out),
    ("notice-moves-the-cards", _LIST, "            if !isSelecting { loadNotice }\n", "            loadNotice\n",
     test_rows_that_were_not_refreshed_say_so_with_a_way_out),
    ("missing-rows-silent", _LIST, "case .failed where !sections.isEmpty:", "case .failed where false:",
     test_rows_that_were_not_refreshed_say_so_with_a_way_out),
    ("phase-not-passed", _CONTENT, "phase: viewModel.reportsPhase,", "phase: .loaded,",
     test_the_tab_hands_the_phase_and_the_retry_over),
    ("retry-not-wired", _CONTENT, "onRetryLoad: { viewModel.retryReportsLoad() }", "onRetryLoad: nil",
     test_the_tab_hands_the_phase_and_the_retry_over),
]


@pytest.mark.parametrize("path,old,new,test", [m[1:] for m in _MUTATIONS], ids=[m[0] for m in _MUTATIONS])
def test_each_mutation_is_killed(monkeypatch, path, old, new, test):
    real = Path.read_text
    source = real(path, encoding="utf-8")
    assert source.count(old) == 1, (
        f"`{old[:60]!r}` occurs {source.count(old)}x in {path.name}: re-derive this mutation")
    mutated = source.replace(old, new, 1)
    monkeypatch.setattr(
        Path, "read_text",
        lambda self, *a, **k: mutated if Path(self) == path else real(self, *a, **k))
    with pytest.raises(AssertionError):
        test()


def test_the_mutation_table_covers_every_guard():
    guards = {f for n, f in globals().items() if n.startswith("test_") and callable(f)}
    guards -= {test_each_mutation_is_killed, test_the_mutation_table_covers_every_guard}
    assert guards == {m[4] for m in _MUTATIONS}
