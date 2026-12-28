"""The detail star's portfolio popup (2026-12-24): one ticker, any set of portfolios.

Owner: "should open all the portfolio first, then users can choose what portfolio to save …
users can pick one or multiple portfolio to save"; then, of a Save row: "we don't need right?" —
so each tap on a portfolio saves at once.

`PortfolioStore.setTicker` is EXECUTED here: the real store, models, write sequencer and
`CryptoSymbol` run against a fake server that keeps the backend's rules
(`endpoints/watchlist.py`, `endpoints/portfolios.py`):

* `POST /watchlist` also files the ticker in the ACTIVE group, best-effort, and answers 409 when
  that group already holds it;
* `PUT /portfolios/{id}/tickers` drops a ticker that is not on the watchlist, silently, and
  keeps the typed-in shares only of the tickers that stay;
* `DELETE /watchlist` takes the ticker out of every group.

The wiring of the popup (five screens, the crypto options menu, the new-portfolio action) is a
source scan, comment-stripped and brace-bound. Skips the executed half without xcrun.
⚠️ It compiles Swift: on the owner's Mac it needs a build slot (CLAUDE.md "Machine safety").

Category 1 + 3: no network, no Supabase.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_STORE = _IOS / "Core/Services/PortfolioStore.swift"
_PICKER = _IOS / "Views/Organisms/PortfolioPickerMenu.swift"
_HEADER = _IOS / "Views/Molecules/TickerDetailHeader.swift"
_REAL = [
    _IOS / "Core/Services/MembershipWriteSequencer.swift",
    _IOS / "Models/PortfolioModels.swift",
    _STORE,
]

_STUBS = r"""
import Foundation

struct StockSearchResult { let ticker: String; let type: String? }
struct HoldingUpdateItem: Encodable, Sendable { let ticker: String; let shares: Double?; let marketValue: Double? }
enum APIError: Error { case unknown(message: String) }
enum AppError {
    case signInRequired, other
    static func from(_ error: Error) -> AppError { .other }
    var isCancellation: Bool { false }
    var message: String { "Server trouble." }
}
@MainActor final class AppActions {
    static let shared = AppActions()
    var reported: [String] = []
    func reportMutationFailure(_ error: Error, action: String, signInFeature: String? = nil) { reported.append(action) }
}
@MainActor final class WidgetRefreshService { static let shared = WidgetRefreshService(); func contentChanged() {} }
/// Never the host's own preferences.
final class FakeDefaults: @unchecked Sendable {
    static let standard = FakeDefaults()
    private var values: [String: String] = [:]
    func string(forKey k: String) -> String? { values[k] }
    func set(_ v: String, forKey k: String) { values[k] = v }
    func removeObject(forKey k: String) { values[k] = nil }
}
enum APIEndpoint {
    case getPortfolios, createPortfolio(name: String), renamePortfolio(id: String, name: String)
    case deletePortfolio(id: String), reorderPortfolios(ids: [String]), activatePortfolio(id: String)
    case setPortfolioTickers(id: String, tickers: [String])
    case setPortfolioHoldings(id: String, items: [HoldingUpdateItem])
    case addToWatchlist(stockId: String, assetType: String?)
    case removeFromWatchlist(stockId: String, assetType: String?)
}

@MainActor final class APIClient {
    static let shared = APIClient()
    struct Row { var ticker: String; var shares: Double? }
    struct Group { var id: String; var name: String; var rows: [Row] }

    var watchlist: Set<String> = []
    var groups: [Group] = []
    var active = "A"
    var calls: [String] = []
    var mirrorFails = false, postFails = false, postAnswerLost = false, deleteFails = false
    var putFails: Set<String> = []
    var onCall: ((String) -> Void)?
    var holdNextList = false

    private func note(_ call: String) async { calls.append(call); await Task.yield(); onCall?(call) }
    private func json(_ g: Group) -> [String: Any] {
        ["id": g.id, "name": g.name, "sort_order": groups.firstIndex { $0.id == g.id } ?? 0, "is_active": g.id == active,
         "items": g.rows.map { r -> [String: Any] in r.shares.map { ["ticker": r.ticker, "shares": $0] } ?? ["ticker": r.ticker] }]
    }

    private func answer(_ endpoint: APIEndpoint) async throws -> Any {
        let boom = APIError.unknown(message: "boom")
        switch endpoint {
        case .getPortfolios:
            let body: [String: Any] = ["portfolios": groups.map(json)]   // read before the wire
            await note("GET")
            while holdNextList { await Task.yield() }
            return body
        case .createPortfolio(let name):
            await note("CREATE \(name)")
            groups.append(Group(id: name, name: name, rows: [])); return json(groups.last!)
        case .activatePortfolio(let id):
            await note("ACTIVATE \(id)"); active = id
            return json(groups.first { $0.id == id }!)
        case .setPortfolioTickers(let id, let tickers):
            await note("PUT \(id) \(tickers.joined(separator: ","))")
            if putFails.contains(id) { throw boom }
            let i = groups.firstIndex { $0.id == id }!
            let before = groups[i].rows
            groups[i].rows = tickers.filter(watchlist.contains).map { t in before.first { $0.ticker == t } ?? Row(ticker: t, shares: nil) }
            return json(groups[i])
        case .addToWatchlist(let ticker, let type):
            await note("POST \(ticker) \(type ?? "nil")")
            if postFails { throw boom }
            let i = groups.firstIndex { $0.id == active }!
            if watchlist.contains(ticker), groups[i].rows.contains(where: { $0.ticker == ticker }) { throw boom }   // 409
            watchlist.insert(ticker)
            if !mirrorFails { groups[i].rows.append(Row(ticker: ticker, shares: nil)) }
            if postAnswerLost { throw boom }
            return [String: Any]()
        case .removeFromWatchlist(let ticker, let type):
            await note("DELETE \(ticker) \(type ?? "nil")")
            if deleteFails { throw boom }
            watchlist.remove(ticker)
            for i in groups.indices { groups[i].rows.removeAll { $0.ticker == ticker } }
            return [String: Any]()
        default: fatalError("not used here")
        }
    }
    func request(endpoint: APIEndpoint) async throws { _ = try await answer(endpoint) }
    func request<T: Decodable>(endpoint: APIEndpoint, responseType: T.Type) async throws -> T {
        try await requestReturningBody(endpoint: endpoint, responseType: responseType).value
    }
    func requestReturningBody<T: Decodable>(endpoint: APIEndpoint, responseType: T.Type) async throws -> (value: T, body: Data) {
        let data = try JSONSerialization.data(withJSONObject: try await answer(endpoint))
        return (try JSONDecoder().decode(T.self, from: data), data)
    }
}
"""

_HARNESS = r"""
@MainActor final class Bench {
    let server = APIClient()
    let store: PortfolioStore
    var told: [String] = []
    private var token: NSObjectProtocol?

    /// Groups A (active), B and C; the watchlist is whatever they hold.
    init(_ rows: [String: [APIClient.Row]] = [:]) async {
        server.groups = ["A", "B", "C"].map { .init(id: $0, name: "List \($0)", rows: rows[$0] ?? []) }
        server.watchlist = Set(server.groups.flatMap { $0.rows.map(\.ticker) })
        store = PortfolioStore(apiClient: server)
        AppActions.shared.reported = []
        _ = await store.loadPortfolios()
        server.calls = []
        token = NotificationCenter.default.addObserver(
            forName: PortfolioStore.watchlistDidChangeNotification, object: nil, queue: nil
        ) { [weak self] note in
            MainActor.assumeIsolated {
                if let c = WatchlistChange(note) { self?.told.append("\(c.ticker) \(c.assetType) \(c.added)") }
            }
        }
    }
    /// One tap on a portfolio's row, as a detail screen sends it.
    func tap(_ t: String, _ id: String, _ held: Bool, _ type: String = "stock", saved: Bool = false) async -> Bool? {
        await store.setTicker(t, assetType: type, in: id, held: held, wasSaved: saved)
    }
    /// Taps made one after the other without waiting for the server.
    func taps(_ t: String, _ list: [(String, Bool)], saved: Bool = false) async -> [String] {
        var runs: [Task<Bool?, Never>] = []
        for (id, held) in list {
            let was = saved || !runs.isEmpty
            runs.append(Task { await self.tap(t, id, held, saved: was) })
            await Task.yield()
        }
        var out: [String] = []
        for run in runs { out.append(text(await run.value)) }
        return out
    }
    func done() { token.map(NotificationCenter.default.removeObserver) }
    func onServer(_ t: String) -> String { server.groups.filter { $0.rows.contains { $0.ticker == t } }.map(\.id).joined() }
    func onScreen(_ t: String) -> String { store.portfolios.filter { $0.tickers.contains(t) }.map(\.id).joined() }
    var reported: String { AppActions.shared.reported.joined(separator: " | ") }
    var calls: String { server.calls.joined(separator: " > ") }
}

@MainActor func check(_ name: String, _ got: String, _ want: String) {
    print(got == want ? "ok|\(name)" : "FAIL|\(name)|got \(got)|want \(want)")
}
func text(_ v: Bool?) -> String { v.map(String.init) ?? "nil" }

@MainActor func runAll() async {
    var b = await Bench()
    // ── the first tick, on the active portfolio ──
    var r = await b.tap("nvda", "A", true)
    check("first|answer", text(r), "true")
    check("first|server", b.onServer("NVDA"), "A")
    check("first|posted_first", String(b.calls.hasPrefix("POST NVDA stock")), "true")
    check("first|announced_once", b.told.joined(separator: ";"), "NVDA stock true")
    check("first|nothing_reported", b.reported, "")
    // ── a second portfolio: only that one is written ──
    b.server.calls = []
    r = await b.tap("NVDA", "C", true, saved: true)
    check("second|calls", b.calls, "PUT C NVDA")
    check("second|server", b.onServer("NVDA"), "AC")
    check("second|screen", b.onScreen("NVDA"), "AC")
    check("second|settled", String(b.store.pendingPlacements.isEmpty), "true")
    b.done()

    // ── another portfolio than the active one: the server's own copy there is taken out ──
    b = await Bench()
    r = await b.tap("NVDA", "B", true)
    check("not_active|answer", text(r), "true")
    check("not_active|server", b.onServer("NVDA"), "B")
    check("not_active|screen", b.onScreen("NVDA"), "B")
    check("not_active|watchlist", String(b.server.watchlist.contains("NVDA")), "true")
    b.done()

    // ── the server's best-effort copy failed: the ticked active portfolio still gets it ──
    b = await Bench(); b.server.mirrorFails = true
    _ = await b.tap("NVDA", "A", true)
    check("mirror_failed|server", b.onServer("NVDA"), "A")
    b.done()

    // ── fast taps: every one lands, in one run, and each caller hears the end state ──
    b = await Bench()
    var all = await b.taps("NVDA", [("B", true), ("C", true), ("A", true)])
    check("fast|answers", all.joined(separator: ","), "true,true,true")
    check("fast|server", b.onServer("NVDA"), "ABC")
    check("fast|screen", b.onScreen("NVDA"), "ABC")
    check("fast|one_post", String(b.server.calls.filter { $0.hasPrefix("POST") }.count), "1")
    check("fast|announced_once", b.told.joined(separator: ";"), "NVDA stock true")
    b.done()

    // ── ticked and unticked again while the add is still on its way: ends off the watchlist ──
    b = await Bench()
    all = await b.taps("NVDA", [("B", true), ("B", false)])
    check("changed_mind|answers", all.joined(separator: ","), "false,false")
    check("changed_mind|server", b.onServer("NVDA") + String(b.server.watchlist.contains("NVDA")), "false")
    check("changed_mind|settled", String(b.store.pendingPlacements.isEmpty), "true")
    b.done()

    // ── moved: ticked in B, then unticked in A; the neighbours keep their shares ──
    b = await Bench(["A": [.init(ticker: "NVDA", shares: 5), .init(ticker: "AAPL", shares: 7)], "B": [.init(ticker: "MSFT", shares: 3)]])
    all = await b.taps("NVDA", [("B", true), ("A", false)], saved: true)
    check("move|answers", all.joined(separator: ","), "true,true")
    check("move|calls", b.calls, "PUT B MSFT,NVDA > PUT A AAPL")
    check("move|neighbour_shares", "\(b.server.groups[0].rows.first?.shares ?? 0) \(b.server.groups[1].rows.first?.shares ?? 0)", "7.0 3.0")
    check("move|not_a_watchlist_change", b.told.joined(), "")
    b.done()

    // ── a row answers its tap before the server does ──
    b = await Bench(["A": [.init(ticker: "NVDA", shares: 5)]])
    let busy = b
    let running = Task { await busy.taps("NVDA", [("B", true)], saved: true) }
    while b.store.pendingPlacements.isEmpty { await Task.yield() }
    check("at_once|ticked", b.store.placement(of: "nvda").sorted().joined(), "AB")
    _ = await running.value
    check("at_once|kept_shares", "\(b.server.groups[0].rows.first?.shares ?? 0)", "5.0")
    b.done()

    // ── unticked everywhere: off the watchlist; the fund with the coin's letters stays ──
    b = await Bench(["A": [.init(ticker: "BTCUSD", shares: 1), .init(ticker: "BTC", shares: 2)]])
    var writes = b.store.confirmedMutationCount
    r = await b.tap("BTCUSD", "A", false, "crypto", saved: true)
    check("last|counted", String(b.store.confirmedMutationCount > writes), "true")
    check("last|answer", text(r), "false")
    check("last|calls", b.calls, "DELETE BTCUSD crypto")
    check("last|screen", b.onScreen("BTCUSD"), "")
    check("last|the_same_letter_fund_stays", b.onScreen("BTC") + b.onServer("BTC"), "AA")
    check("last|announced", b.told.joined(separator: ";"), "BTCUSD crypto false")
    b.done()

    // ── a list read before the removal must not bring the ticker back ──
    b = await Bench(["A": [.init(ticker: "NVDA", shares: 5)]])
    let store = b.store
    b.server.holdNextList = true // on the wire until the DELETE has been answered
    let late = Task { await store.loadPortfolios() }
    while b.server.calls.isEmpty { await Task.yield() }
    _ = await b.tap("NVDA", "A", false, saved: true)
    b.server.holdNextList = false
    _ = await late.value
    check("stale_list|screen", b.onScreen("NVDA"), "")
    b.done()

    // ── failures: nothing changes, the star goes back, the user is told once ──
    b = await Bench(); b.server.postFails = true
    writes = b.store.confirmedMutationCount
    all = await b.taps("NVDA", [("B", true)])
    check("add_failed|not_counted", String(b.store.confirmedMutationCount == writes), "true")
    check("add_failed|answer", all.joined(), "false")
    check("add_failed|screen", b.onScreen("NVDA") + b.store.placement(of: "NVDA").joined(), "")
    check("add_failed|reported", b.reported, "add NVDA to your watchlist")
    check("add_failed|silent_to_tabs", b.told.joined(), "")
    // two taps that both fail must not leave the star filled
    all = await b.taps("NVDA", [("A", true), ("B", true)])
    check("both_failed|answers", all.joined(separator: ","), "false,false")
    b.done()

    b = await Bench(["B": [.init(ticker: "NVDA", shares: 5)]]); b.server.deleteFails = true
    r = await b.tap("NVDA", "B", false, saved: true)
    check("remove_failed|answer", text(r), "true")
    check("remove_failed|screen", b.onScreen("NVDA") + b.store.placement(of: "NVDA").joined(), "BB")
    check("remove_failed|reported", b.reported, "remove NVDA from your watchlist")
    b.done()

    // ── the ticked portfolio refused after the watchlist took it: shown where it really is ──
    b = await Bench(); b.server.putFails = ["A", "C"]
    writes = b.store.confirmedMutationCount
    r = await b.tap("BTCUSD", "C", true, "crypto")
    // Tracking drops its saved snapshot on this counter: the add alone changed the server.
    check("put_failed|counted", String(b.store.confirmedMutationCount > writes), "true")
    check("put_failed|answer", text(r), "true")
    check("put_failed|screen_is_the_server", b.onScreen("BTCUSD") + b.onServer("BTCUSD"), "AA")
    check("put_failed|reported", b.reported, "save BTC to List C")
    check("put_failed|announced", b.told.joined(separator: ";"), "BTCUSD crypto true")
    b.done()

    // ── an untick refused: still there, with its shares, and said so ──
    b = await Bench(["A": [.init(ticker: "NVDA", shares: 5)], "B": [.init(ticker: "NVDA", shares: 1)]]); b.server.putFails = ["A"]
    r = await b.tap("NVDA", "A", false, saved: true)
    check("untick_failed|screen", b.onScreen("NVDA"), "AB")
    check("untick_failed|shares", "\(b.server.groups[0].rows.first?.shares ?? 0)", "5.0")
    check("untick_failed|reported", b.reported, "remove NVDA from List A")
    b.done()

    // ── added on another phone since (409): the tap goes on, and THAT portfolio is not emptied ──
    b = await Bench()
    b.server.watchlist.insert("NVDA"); b.server.groups[0].rows.append(.init(ticker: "NVDA", shares: 9))
    r = await b.tap("NVDA", "B", true)
    check("other_phone|answer", text(r), "true")
    check("other_phone|server", b.onServer("NVDA"), "AB")
    check("other_phone|shares", "\(b.server.groups[0].rows.first?.shares ?? 0)", "9.0")
    check("other_phone|reported", b.reported, "")
    b.done()

    // ── the add landed but its answer was lost: the tick still lands ──
    b = await Bench(); b.server.postAnswerLost = true
    r = await b.tap("NVDA", "B", true)
    check("lost_answer|ticked", String(b.onServer("NVDA").contains("B")), "true")
    check("lost_answer|screen_is_the_server", String(b.onServer("NVDA") == b.onScreen("NVDA")), "true")
    check("lost_answer|reported", b.reported, "")
    b.done()

    // ── the session ends mid-save: nothing is published, announced or reported ──
    b = await Bench()
    let ending = b
    b.server.onCall = { call in if call.hasPrefix("POST") { ending.store.reset() } }
    r = await b.tap("NVDA", "B", true)
    check("signed_out|answer", text(r), "nil")
    check("signed_out|stops", b.calls, "POST NVDA stock")
    check("signed_out|quiet", b.told.joined() + b.reported, "")
    check("signed_out|settled", String(b.store.pendingPlacements.isEmpty), "true")
    b.done()

    // ── a list made from the popup is not switched to; from Tracking it still is ──
    b = await Bench()
    writes = b.store.confirmedMutationCount
    _ = try? await b.store.createPortfolio(named: "Quiet", activate: false)
    check("create|counted", String(b.store.confirmedMutationCount > writes), "true")
    check("create|stays", b.store.activePortfolioId ?? "nil", "A")
    check("create|no_switch_sent", b.calls, "CREATE Quiet")
    _ = try? await b.store.createPortfolio(named: "Loud")
    check("create|tracking_switches", b.store.activePortfolioId ?? "nil", "Loud")
    b.done()

    print("DONE")
    exit(0)
}
Task { @MainActor in await runAll() }
RunLoop.main.run()
"""


def _program() -> str:
    store = _STORE.read_text(encoding="utf-8")
    assert "UserDefaults.standard" in store, "the preferences stub no longer replaces anything"
    # The store is a singleton in the app; the bench needs a fresh one per case.
    assert store.count("private init(apiClient: APIClient = .shared)") == 1
    parts = [_STUBS]
    # `bare` / `pair` need the coin table, which lives beside them.
    parts.append((_IOS / "Core/Utilities/CryptoSymbol.swift").read_text(encoding="utf-8"))
    for path in _REAL:
        parts.append(path.read_text(encoding="utf-8")
                     .replace("UserDefaults.standard", "FakeDefaults.standard")
                     .replace("private init(apiClient: APIClient = .shared)", "init(apiClient: APIClient = .shared)"))
    return "\n".join(parts) + "\n" + _HARNESS


@pytest.fixture(scope="module")
def swift_lines() -> list[str]:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable: Swift cannot be executed on this host")
    try:
        proc = subprocess.run(["xcrun", "swift", "-"], input=_program(), text=True, encoding="utf-8",
                              capture_output=True, timeout=240, env={**os.environ})
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not run swift: {type(exc).__name__}: {exc}")
    errors = "\n".join(l for l in proc.stderr.splitlines() if "error:" in l)
    assert "\nDONE" in proc.stdout, (
        f"the harness did not finish (exit {proc.returncode}):\n{errors[-4000:]}\n{proc.stdout[-1500:]}\n{proc.stderr[-1500:]}"
    )
    return [l for l in proc.stdout.splitlines() if l.startswith(("ok|", "FAIL|"))]


def test_the_shared_save_keeps_every_promise(swift_lines):
    failed = [l for l in swift_lines if l.startswith("FAIL|")]
    assert not failed, "\n" + "\n".join(failed)
    ran = {l.split("|")[1] for l in swift_lines}
    expected = set(re.findall(r'check\("(\w+)\|', _HARNESS))
    assert ran == expected, f"cases that never ran: {expected - ran}"


# ── the wiring ───────────────────────────────────────────────────────────────────


def _code(path: Path) -> str:
    src = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
    return "\n".join(re.sub(r"(?<!:)//.*$", "", line) for line in src.splitlines())


def _block(src: str, header: str) -> str:
    start = src.index("{", src.index(header))
    depth = 0
    for i in range(start, len(src)):
        depth += (src[i] == "{") - (src[i] == "}")
        if depth == 0:
            return src[start : i + 1]
    raise AssertionError(f"unbalanced braces after {header!r}")


@pytest.mark.parametrize("screen", ["Ticker", "ETF", "Crypto", "Index", "Commodity"])
def test_the_star_opens_the_popup_and_never_saves_by_itself(screen):
    body = _block(_code(_IOS / f"Views/Screens/{screen}DetailView.swift"), f"struct {screen}DetailView")
    flat = re.sub(r"\s+", " ", body)
    assert "onFavoriteTapped: { showPortfolioPicker = true }," in flat
    assert (
        ".portfolioPicker( isPresented: $showPortfolioPicker, ticker: viewModel.storedSymbol, "
        "onToggle: viewModel.setPortfolio )"
    ) in flat
    assert flat.count("viewModel.setPortfolio") == 1, "only a tap in the popup may save"


def test_the_crypto_options_menu_opens_the_same_popup():
    body = _block(_code(_IOS / "Views/Screens/CryptoDetailView.swift"), "func handleAddToWatchlist()")
    assert "showPortfolioPicker = true" in body


def test_the_popup_hangs_from_the_star():
    src = _code(_HEADER)
    star = src[src.index('isFavorite ? "star.fill" : "star"'):]
    anchor = star.index(".anchorPreference(key: PortfolioPickerAnchorKey.self, value: .bounds)")
    assert not re.search(r"\bButton\b", star[:anchor]), "the anchor sits on another button"


def test_a_tap_on_a_portfolio_saves_at_once_and_keeps_the_popup_open():
    src = _code(_PICKER)
    menu = _block(src, "struct PortfolioPickerMenu")
    row = _block(menu, "ForEach(store.portfolios)")
    # Taking a tick away saves at once too, unless a typed-in amount goes with it: that asks first
    # (owner, 2026-12-27; the question is pinned in test_ios_app_check_fixes_2026_12_27.py).
    assert "{ takeOut(of: portfolio.id) } else { onToggle(portfolio.id, true) }" in row
    take_out = re.sub(r"\s+", " ", _block(menu, "func takeOut(of portfolioId: String)"))
    assert "let remove = { onToggle(portfolioId, false) }" in take_out
    assert "{ removal = known } else if isRead { remove() } else {" in take_out
    assert "{ removal = asked } else { remove() }" in take_out
    assert "onDismiss" not in row + take_out, "several portfolios are ticked in one go"
    assert '"Save"' not in menu, "the owner asked for no Save button"
    # Drawn from the store with the unsettled taps on top, never from the popup's own copy.
    assert "let ticked = store.placement(of: ticker)" in menu
    # Tapping outside closes, and the active portfolio stays where the user left it.
    assert ".onTapGesture(perform: onDismiss)" in menu
    assert "store.createPortfolio(named: name, activate: false)" in menu
