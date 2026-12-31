"""The account points of the whole-app check (2026-12-27), run for real.

Three pieces of the app decide what a person is told, and none of them needs the app to run: what the
last welcome page says about the picks, what the Personalized Explanations row says, and whether the
phone has moved on from the account a deletion was started for. Each is cut out of the source and run
under `xcrun swift -`, then once more for every original mistake, which it must notice.

That compiles Swift, so those tests are GATED behind CAYDEX_SWIFT_HARNESS=1 (main session only,
CLAUDE.md Machine safety). The ones above the gate only check that the pieces can still be cut out.
The source scans are in `test_ios_app_check_2026_12_28_account.py`.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_PICKS = _IOS / "ViewModels/OnboardingViewModel.swift"
_CONSENT = _IOS / "ViewModels/PersonalizationConsentViewModel.swift"
_STATE = _IOS / "Core/State/AppState.swift"
_CHAT = _IOS / "ViewModels/ChatViewModel.swift"
_ERRORS = _IOS / "Core/Utilities/AppError.swift"

#: What each `__NAME__` below stands for: the file, and the header its braces follow.
_PIECES = {
    "SUMMARY": (_PICKS, "nonisolated struct OnboardingPickSummary: Equatable {"),
    "PHASE": (_CONSENT, "    var phase: Phase {"),
    "STATUS": (_CONSENT, "    var statusText: String {"),
    "MOVED": (_STATE, "    func hasMovedOn(from accountId: String?) -> Bool {"),
}

_PROGRAM = r'''
import Foundation

func check(_ got: String, _ want: String, _ what: String) {
    if got != want { print("FAIL|\(what)|\(got)") }
}

// 1. The last welcome page.
__SUMMARY__

func page(_ picked: Int, _ notSaved: [String] = [], saving: Bool = false) -> String {
    let summary = OnboardingPickSummary(picked: picked, notSaved: notSaved, isSaving: saving)
    return summary.text + (summary.offersRetry ? " [Try Again]" : "")
}
let next = " in the Tracking tab. Updates has news for one ticker on Free, more on Pro and Max. Next, try a full AI analysis in the Research tab."
check(page(0), "Add tickers any time from the star icon. Head to Research to generate your first AI analysis on any company.", "nothing picked")
check(page(1), "Your pick is" + next, "one pick, there")
check(page(4), "Your 4 picks are" + next, "four picks, all there")
check(page(4, ["COST"]), "3 of your 4 picks are in the Tracking tab. We couldn't add COST. [Try Again]", "one of four missing")
check(page(4, ["COST", "DIS", "JPM"]), "1 of your 4 picks is in the Tracking tab. We couldn't add COST, DIS and JPM. [Try Again]", "one of four there")
check(page(6, ["COST", "DIS", "JPM", "AMD", "META"]), "1 of your 6 picks is in the Tracking tab. We couldn't add COST, DIS, JPM and 2 more. [Try Again]", "a long list keeps its count")
check(page(1, ["COST"]), "We couldn't add COST. Try again, or add it later in Tracking. [Try Again]", "the only pick is missing")
check(page(2, ["COST", "DIS"]), "We couldn't add COST and DIS. Try again, or add them later in Tracking. [Try Again]", "both are missing")
check(page(4, ["COST", "DIS", "JPM", "AMD"]), "We couldn't add COST, DIS, JPM and 1 more. Try again, or add them later in Tracking. [Try Again]", "all four are missing")
check(page(4, saving: true), "Saving your picks…", "still saving")
check(page(4, ["COST"], saving: true), "Saving your picks…", "one failed, one still saving")
check(OnboardingPickSummary.names([]), "", "no names")

// 2. The Personalized Explanations row.
enum Phase: Equatable { case checking, known, failed }
struct Row {
    var isKnown = true
    var isLoading = false
    var hasLoadFailed = false
    var pendingValue: Bool?
    var requiredTier: String?
    var isOn = true
    var hasPreferences = true
    var wouldPersonalize = true
    var isApplied = true
    var phase: Phase __PHASE__
    var statusText: String __STATUS__
}
func line(_ change: (inout Row) -> Void) -> String {
    var row = Row()
    change(&row)
    return row.statusText
}
let unused = "Saved, but not used on Free. Works with Pro or Max"
check(line { _ in }, "On — Cay AI explains things just for you", "a paid plan, in use")
check(line { $0.requiredTier = "pro"; $0.isApplied = false }, unused, "Free, on, with answers")
check(line { $0.requiredTier = "pro"; $0.isApplied = false; $0.hasPreferences = false; $0.wouldPersonalize = false }, unused, "Free, on, no answers yet")
check(line { $0.requiredTier = "pro"; $0.isOn = false; $0.isApplied = false }, "Off — works with Pro or Max", "Free, off")
check(line { $0.isOn = false; $0.isApplied = false }, "Off — answers are the same for everyone", "a paid plan, off")
check(line { $0.hasPreferences = false }, "On — add your preferences in Learning Preferences above", "a paid plan, no answers yet")
check(line { $0.wouldPersonalize = false }, "On — your answers match our defaults, so replies look the same. Add a subject to see a difference", "a paid plan, the default answers")
check(line { $0.isApplied = false }, "On — not switched on yet, we'll start using it soon", "a paid plan, the server's switch is off")
check(line { $0.isKnown = false }, "Checking…", "nothing known yet")
check(line { $0.isKnown = false; $0.hasLoadFailed = true }, "Couldn't check — tap to retry", "the check failed")
check(line { $0.isKnown = false; $0.hasLoadFailed = true; $0.isLoading = true }, "Checking…", "the check runs again")

let answers: [Bool] = [false, true]
let positions: [Bool?] = [nil, false, true]
let plans: [String?] = [nil, "pro", "premium"]
for known in answers { for loading in answers { for failed in answers { for pending in positions { for plan in plans {
    for bits in 0..<16 {
        var row = Row()
        row.isKnown = known
        row.isLoading = loading
        row.hasLoadFailed = failed
        row.pendingValue = pending
        row.requiredTier = plan
        row.isOn = bits & 1 != 0
        row.hasPreferences = bits & 2 != 0
        row.wouldPersonalize = bits & 4 != 0
        row.isApplied = bits & 8 != 0
        let said = row.statusText
        let on = said.hasPrefix("On —"), off = said.hasPrefix("Off —")
        var wrong = ""
        if row.phase != .known || pending != nil {
            if on || off { wrong = "says On or Off without knowing it" }
        } else if plan != nil {
            if on || !said.hasSuffix("orks with Pro or Max") { wrong = "sounds like it works on Free" }
        } else if said.contains("Pro") || (on != row.isOn) || (off == row.isOn) {
            wrong = "blames the plan, or states the other position"
        }
        if !wrong.isEmpty { print("FAIL|\(wrong)|\(said)|\(row)") }
    }
} } } } }

// 3. Whose phone it is when a deletion is answered. The deletion was started for account A.
enum AuthStatus: Equatable { case unknown, loading, authenticated, unauthenticated, restoring }
struct Profile { var id: String }
struct Auth { var status: AuthStatus }
struct User { var profile: Profile? }
struct Phone {
    var auth: Auth
    var user: User
    var signInsInFlight: Set<UInt64> = []
    var endedSessionUserId: String?
    var adoptedSessionOwner: String?
    func hasMovedOn(from accountId: String?) -> Bool __MOVED__
}
func moved(_ status: AuthStatus, _ profile: String?, from account: String? = "aaaa-1",
           _ change: (inout Phone) -> Void = { _ in }) -> String {
    var phone = Phone(auth: Auth(status: status), user: User(profile: profile.map { Profile(id: $0) }))
    change(&phone)
    return phone.hasMovedOn(from: account) ? "moved on" : "still theirs"
}
check(moved(.authenticated, "aaaa-1"), "still theirs", "the same account")
check(moved(.authenticated, "AAAA-1"), "still theirs", "the same account, written in capitals")
check(moved(.authenticated, "aaaa-1") { $0.signInsInFlight = [7] }, "still theirs", "its own sign-in has not finished its last step")
check(moved(.authenticated, "bbbb-2"), "moved on", "another account is signed in")
check(moved(.authenticated, nil), "moved on", "a session nobody can name")
check(moved(.unauthenticated, nil), "still theirs", "signed out, and nobody else was here")
check(moved(.unauthenticated, nil) { $0.endedSessionUserId = "AAAA-1" }, "still theirs", "its session ended before the answer")
check(moved(.unauthenticated, nil) { $0.endedSessionUserId = "bbbb-2" }, "moved on", "another account came and went")
check(moved(.unauthenticated, nil) { $0.endedSessionUserId = "aaaa-1"; $0.signInsInFlight = [8] }, "moved on", "somebody is signing in")
for status in [AuthStatus.restoring, .loading, .unknown] {
    check(moved(status, "aaaa-1"), "still theirs", "\(status): its own session is being restored")
    check(moved(status, "aaaa-1") { $0.adoptedSessionOwner = "bbbb-2" }, "moved on", "\(status): another account signed in, its profile not read")
    check(moved(status, "bbbb-2") { $0.adoptedSessionOwner = "aaaa-1" }, "still theirs", "\(status): it signed in again, the profile is an earlier one's")
    check(moved(status, nil), "moved on", "\(status): a session nobody can name")
}
for status in [AuthStatus.authenticated, .unauthenticated, .restoring] {
    check(moved(status, "bbbb-2", from: nil) { $0.signInsInFlight = [9] }, "still theirs", "\(status): no account was known at the tap")
}
print("DONE")
'''


#: The picks of the welcome pages: the app's own class against a stand-in server that can store a ticker
#: and lose the answer. One ticker, every mix of what was there before, what fails and what is tapped.
_PICKS_PROGRAM = r'''
import Combine
import Foundation

enum Event { case onboardingCompleted, onboardingSkipped, watchlistAdded, backgroundSyncFailed }
enum Prop { case string(String), int(Int) }
final class Analytics { static let shared = Analytics(); func track(_ event: Event, _ props: [String: Prop]) {} }
enum InvestorExperienceLevel { case new }
enum InvestorExplanationStyle { case plain }
enum InvestorTopic { case value }
struct UpdateInvestorProfileBody {
    let experienceLevel: InvestorExperienceLevel?
    let explanationStyle: InvestorExplanationStyle?
    let topics: [InvestorTopic]?
}
struct AppError: Error {
    static let noConnection = AppError()
    static func from(_ error: Error) -> AppError { AppError() }
    let analyticsCode = "test"
}
__APIERROR__
struct WatchlistAddResponseDTO {
    let ticker: String, assetType: String?, alreadyTracked: Bool?, inActiveGroup: Bool?
}
enum APIEndpoint {
    case addToWatchlist(stockId: String, assetType: String?)
    case removeFromWatchlist(stockId: String, assetType: String?)
    case updateMyInvestorProfile(body: UpdateInvestorProfileBody)
}
enum CryptoSymbol { static func pair(_ symbol: String) -> String { symbol + "USD" } }
/// Foundation's own, thrown and caught by a script, does not come back `as? URLError`.
struct URLError: Error {
    enum Code {
        case notConnectedToInternet, dataNotAllowed, internationalRoamingOff, dnsLookupFailed
        case cannotFindHost, cannotConnectToHost, timedOut, networkConnectionLost
    }
    let code: Code
    init(_ code: Code) { self.code = code }
}
enum ChatViewModel { __NEVERSENT__ }

enum Fault: CaseIterable { case none, answerLost, halfStored, groupMissed, failed, offline }

/// The server's rules (`watchlist.py`): a new ticker lands on the watchlist and in the active group, one of
/// another group is put in the active one as well (200, already tracked), one that is there is refused (409).
/// When only the group fails, the answer is still a 200, and says so.
@MainActor final class APIClient {
    static let shared = APIClient()
    var watchlist: Set<String> = [], active: Set<String> = []
    var addFaults: [Fault] = [], removeFault = Fault.none, listFails = false, deletes = 0

    func request(endpoint: APIEndpoint, responseType: WatchlistAddResponseDTO.Type) async throws -> WatchlistAddResponseDTO {
        guard case .addToWatchlist(let symbol, let type) = endpoint else { fatalError("not an add") }
        await Task.yield()
        let fault = addFaults.isEmpty ? .none : addFaults.removeFirst()
        if fault == .offline { throw APIError.networkError(URLError(.notConnectedToInternet)) }
        if fault == .failed { throw APIError.serverError(statusCode: 503) }
        if fault == .halfStored { watchlist.insert(symbol); throw APIError.serverError(statusCode: 500) }
        let there = active.contains(symbol), known = watchlist.contains(symbol)
        watchlist.insert(symbol)
        if fault != .groupMissed { active.insert(symbol) }
        if fault == .answerLost { throw APIError.networkError(URLError(.timedOut)) }
        if there { throw APIError.unknown(message: "\(symbol) is already in your watchlist") }
        return WatchlistAddResponseDTO(ticker: symbol, assetType: type, alreadyTracked: known,
                                       inActiveGroup: active.contains(symbol))
    }

    func request(endpoint: APIEndpoint) async throws {
        guard case .removeFromWatchlist(let symbol, _) = endpoint else { return }
        await Task.yield()
        deletes += 1
        if removeFault != .failed { watchlist.remove(symbol); active.remove(symbol) }
        if removeFault != .none { throw APIError.networkError(URLError(.networkConnectionLost)) }
    }
}
struct Group { let tickers: [String] }
@MainActor final class PortfolioStore {
    static let shared = PortfolioStore()
    var activePortfolio: Group?
    func loadPortfolios() async -> Bool {
        await Task.yield()
        if APIClient.shared.listFails { return false }
        activePortfolio = Group(tickers: Array(APIClient.shared.active))
        return true
    }
}
@MainActor final class AppActions {
    static let shared = AppActions()
    var currentAccountId: String? = "aaaa-1"
    var said: [String] = []
    func reportMutationFailure(_ error: Error, action: String, signInFeature: String? = nil) {
        var why = ""
        if case APIError.unknown(let message) = error { why = message }
        said.append("\(action)|\(why)")
    }
}
__PICKS__

enum Tap: String, CaseIterable {
    case stays, unticked, again, againUnticked, back, backUnticked, atOnce, atOnceBack
}
@MainActor func settle() async { for _ in 0..<40 { await Task.yield() } }

@MainActor func run() async {
    let api = APIClient.shared, store = PortfolioStore.shared, actions = AppActions.shared
    var tried = 0
    for start in ["nowhere", "another group", "there"] { for first in Fault.allCases { for second in Fault.allCases {
    for removal in [Fault.none, .answerLost, .failed] { for unread in 0..<4 { for tap in Tap.allCases {
        tried += 1
        api.watchlist = start == "nowhere" ? [] : ["COST"]
        api.active = start == "there" ? ["COST"] : []
        api.addFaults = [first, second]
        api.removeFault = removal
        api.listFails = unread & 1 != 0
        api.deletes = 0
        store.activePortfolio = Group(tickers: Array(api.active))
        actions.said = []
        let page = OnboardingViewModel(apiClient: api)
        let cost = OnboardingTicker(symbol: "COST", name: "Costco")

        page.toggle(cost)
        if tap != .atOnce && tap != .atOnceBack { await settle() }
        switch tap {
        case .stays: break
        case .unticked, .atOnce: page.toggle(cost)
        case .again: page.retryNotSaved()
        case .againUnticked: page.retryNotSaved(); await settle(); page.toggle(cost)
        case .back, .atOnceBack: page.toggle(cost); page.toggle(cost)
        case .backUnticked: page.toggle(cost); await settle(); page.toggle(cost); await settle(); page.toggle(cost)
        }
        await settle()
        api.listFails = unread & 2 != 0
        page.reportFailuresAfterLeaving()
        await settle()

        let isThere = api.active.contains("COST"), isPick = page.isSelected("COST")
        let said = actions.said.first ?? ""
        let addNamed = said.contains("add COST to"), removeNamed = said.contains("remove COST from")
        // Whether anything went wrong that leaves a doubt when the list cannot be read at the end.
        let used = [first, second].prefix(2 - api.addFaults.count)
        let inDoubt = used.contains { $0 != .none && $0 != .offline } || (api.deletes > 0 && removal != .none)
        var wrong = ""
        if actions.said.count > 1 { wrong = "two messages, the second replaces the first" }
        if start != "nowhere" && api.deletes > 0 { wrong = "deleted a ticker that was there before" }
        if isPick {
            if removeNamed { wrong = "a pick is called not removed" }
            if !isThere && !addNamed { wrong = "a pick is missing, and nobody is told" }
            if isThere && addNamed && !api.listFails { wrong = "a pick that is there is called missing" }
        } else {
            if addNamed { wrong = "an un-ticked ticker is called missing" }
            if isThere && start != "there" && !removeNamed { wrong = "it stays after the un-tick, and nobody is told" }
            if !isThere && removeNamed && !(api.listFails && inDoubt) { wrong = "called not removed, but it is gone" }
            if isThere && start == "there" && removeNamed && !inDoubt { wrong = "nothing failed, and the person is told it did" }
            if start == "another group" && first == .none && tap == .unticked && !said.hasSuffix("|Tickers you already had in another group stay in Tracking.") {
                wrong = "not told why it stays"
            }
        }
        if !wrong.isEmpty {
            print("FAIL|\(wrong)|was \(start), first \(first), second \(second), removal \(removal), lists unread \(unread), \(tap.rawValue)|\(said)")
        }
    } } } } } }
    print("DONE \(tried)")
}
await run()
'''


def _cut(src: str, header: str) -> str:
    """The braces that follow the ONE occurrence of `header`, comments and all."""
    assert src.count(header) == 1, f"`{header.strip()}` occurs {src.count(header)}x: re-derive this harness"
    start, depth = src.index(header) + len(header) - 1, 0
    for i in range(start, len(src)):
        depth += (src[i] == "{") - (src[i] == "}")
        if depth == 0:
            return src[start:i + 1]
    raise AssertionError(f"unbalanced braces after `{header.strip()}`")


def _program(old: str = "", new: str = "") -> str:
    program = _PROGRAM
    for name, (path, header) in _PIECES.items():
        piece = _cut(path.read_text(encoding="utf-8"), header)
        if name == "SUMMARY":
            piece = f"{header[:-1]}{piece}"
        program = program.replace(f"__{name}__", piece)
    assert not re.search(r"__[A-Z]+__", program)
    if old:
        assert program.count(old) == 1, f"`{old}` occurs {program.count(old)}x: re-derive this mutation"
        program = program.replace(old, new)
    return program


def _picks_program(old: str = "", new: str = "") -> str:
    picks = _PICKS.read_text(encoding="utf-8")
    never_sent = "    static func errorIfNeverSent(_ error: Error) -> Error? {"
    program = (_PICKS_PROGRAM
               .replace("__APIERROR__", "enum APIError: Error, @unchecked Sendable " + _cut(
                   _ERRORS.read_text(encoding="utf-8"), "enum APIError: Error, @unchecked Sendable {"))
               .replace("__NEVERSENT__", never_sent[:-1] + _cut(_CHAT.read_text(encoding="utf-8"), never_sent))
               .replace("__PICKS__", picks[picks.index("@MainActor\nfinal class OnboardingViewModel"):]))
    assert not re.search(r"__[A-Z]+__", program)
    if old:
        assert program.count(old) == 1, f"`{old}` occurs {program.count(old)}x: re-derive this mutation"
        program = program.replace(old, new)
    return program


#: Mistakes in what an un-tick takes back and in what is said after the pages are gone.
_PICK_BUGS = {
    "a-lost-answer-needs-a-list": (
        "                if Self.mayHaveLanded(error) { unconfirmed[symbol] = error }\n"
        "                if holds(await activeTickers(), symbol) == true {\n",
        "                if holds(await activeTickers(), symbol) == true {\n"
        "                    if Self.mayHaveLanded(error) { unconfirmed[symbol] = error }\n"),
    "another-group-without-a-word": (
        "if added.alreadyTracked == true, unconfirmed[symbol] == nil {", "if false {"),
    "never-sent-taken-for-lost": ("return ChatViewModel.errorIfNeverSent(cause) == nil", "return true"),
    "the-refusal-taken-for-lost": ("        case .unknown?, .authRequired?:\n            return false",
                                   "        case .unknown?, .authRequired?:\n            return true"),
    "deletes-what-was-there": ("return added.alreadyTracked == false ? added : ours", "return added"),
    "an-unread-list-clears-it": ("untapped.filter { holds(tickers, $0) != false }",
                                 "untapped.filter { holds(tickers, $0) == true }"),
    "there-but-called-missing": ("notSaved.filter { holds(tickers, $0) != true }", "notSaved"),
    "saved-on-no-screen": ("if added.inActiveGroup == false {", "if false {"),
    "a-failed-removal-is-silent": ("                removeErrors[symbol] = error\n", ""),
    "a-pick-again-still-named": ("removeErrors.keys.sorted().filter { !isSelected($0) }",
                                 "removeErrors.keys.sorted()"),
    "an-old-list-believed": ("guard await store.loadPortfolios() else { return nil }",
                             "_ = await store.loadPortfolios()"),
    "ours-forgotten-after-a-failed-removal": ("                return added\n            }\n        }\n    }\n",
                                              "                return nil\n            }\n        }\n    }\n"),
}

#: The original mistakes, or the ones next to them. Each must be noticed by the run below.
_BUGS = {
    "taps-counted-as-saved": ("let saved = picked - notSaved.count", "let saved = picked"),
    "said-saved-while-saving": ('        if isSaving { return "Saving your picks…" }\n', ""),
    "retry-while-saving": ("var offersRetry: Bool { !isSaving && !notSaved.isEmpty }",
                           "var offersRetry: Bool { !notSaved.isEmpty }"),
    "names-dropped-without-a-word": (
        'if symbols.count > parts.count { parts.append("\\(symbols.count - parts.count) more") }', ""),
    "a-free-account-told-it-is-on": (
        "        if requiredTier != nil {\n"
        '            return isOn ? "Saved, but not used on Free. Works with Pro or Max" : "Off — works with Pro or Max"\n'
        "        }\n", ""),
    "the-plan-guessed-while-checking": ('        if phase == .checking { return "Checking…" }\n', ""),
    "the-old-position-while-saving": ('        if pendingValue != nil { return "Saving…" }\n', ""),
    "its-own-sign-in-taken-for-another": (
        "if auth.status != .authenticated, !signInsInFlight.isEmpty { return true }",
        "if !signInsInFlight.isEmpty { return true }"),
    "a-running-sign-in-ignored": (
        "        if auth.status != .authenticated, !signInsInFlight.isEmpty { return true }\n", ""),
    "the-last-to-leave-forgotten": ("owner = endedSessionUserId ?? accountId", "owner = accountId"),
    "an-ended-session-nobody-knows": ("owner = endedSessionUserId ?? accountId", "owner = endedSessionUserId"),
    "the-earlier-profile-believed": ("owner = adoptedSessionOwner ?? user.profile?.id", "owner = user.profile?.id"),
    "an-unnamed-session-signed-out": ("guard let here = owner else { return true }", "guard let here = owner else { return false }"),
    "capitals-are-another-account": ("here.caseInsensitiveCompare(accountId) != .orderedSame", "here != accountId"),
}


def test_the_pieces_can_be_cut_out_and_broken():
    whole = _program()
    for old, new in _BUGS.values():
        assert _program(old, new) != whole
    whole = _picks_program()
    for old, new in _PICK_BUGS.values():
        assert _picks_program(old, new) != whole


def test_the_stand_ins_match_the_app():
    """The program declares its own small `AuthStatus` and `Phase`: a new case has to be tried here too."""
    for path, header, stub in ((_STATE, "enum AuthStatus: Equatable {", r"enum AuthStatus: Equatable \{ case ([^}]*) \}"),
                               (_CONSENT, "    enum Phase: Equatable {", r"enum Phase: Equatable \{ case ([^}]*) \}")):
        code = re.sub(r"//.*", "", _cut(path.read_text(encoding="utf-8"), header))
        real = {name.strip() for line in re.findall(r"\bcase ([^\n}]+)", code) for name in line.split(",")}
        assert real == set(re.search(stub, _PROGRAM).group(1).split(", ")), header


_SWIFT_ONLY = pytest.mark.skipif(
    os.environ.get("CAYDEX_SWIFT_HARNESS") != "1",
    reason="Swift compile, main session only (CLAUDE.md Machine safety); set CAYDEX_SWIFT_HARNESS=1",
)


def _run_swift(program: str) -> subprocess.CompletedProcess:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable: Swift cannot be executed on this host")
    return subprocess.run(["xcrun", "swift", "-"], input=program, text=True, capture_output=True, timeout=240)


@_SWIFT_ONLY
def test_every_case_is_told_the_truth():
    ran = _run_swift(_program())
    assert ran.stdout == "DONE\n", f"{ran.stdout[-3000:]}\n{ran.stderr[-3000:]}"


@_SWIFT_ONLY
@pytest.mark.parametrize("bug", _BUGS)
def test_a_mistake_put_back_is_noticed(bug):
    ran = _run_swift(_program(*_BUGS[bug]))
    assert "FAIL|" in ran.stdout and ran.stdout.endswith("DONE\n"), (
        f"{bug}: {ran.stdout[-1500:] or 'did not run'}\n{ran.stderr[-3000:]}")


@_SWIFT_ONLY
def test_every_pick_ends_where_the_person_was_told():
    ran = _run_swift(_picks_program())
    assert ran.stdout == "DONE 10368\n", f"{ran.stdout[:3000]}\n{ran.stderr[-3000:]}"


@_SWIFT_ONLY
@pytest.mark.parametrize("bug", _PICK_BUGS)
def test_a_mistake_with_the_picks_is_noticed(bug):
    ran = _run_swift(_picks_program(*_PICK_BUGS[bug]))
    assert "FAIL|" in ran.stdout and ran.stdout.endswith("DONE 10368\n"), (
        f"{bug}: {ran.stdout[-1500:] or 'did not run'}\n{ran.stderr[-3000:]}")
