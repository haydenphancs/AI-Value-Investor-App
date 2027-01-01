"""The second look at the whole-app check (2026-12-31): what the Holders tab prints, and what "Your
Tickers" on Updates says about a save or a removal that failed, run for real.

"Totals: last 12 months" stood over trades from 13 months ago, sorted to the top by their size; the
card said $431K where the chart said $432K, and "+ $0K" where the chart said "$0"; a share nobody could
work out read "0.0%"; a stake under half a million read "$0M"; and a company's name on Home ended in the dash
that had stood before its share class. A ticker saved as the 31st of its portfolio was called failed when the answer got lost, and one
the server had refused to remove passed for gone while the database was down. What decides is cut out of the app's source and run under `xcrun swift -`, then once more for
every mistake it must not make.

That compiles Swift, so those tests are GATED behind CAYDEX_SWIFT_HARNESS=1 (main session only,
CLAUDE.md Machine safety). The ones above the gate check that the pieces can still be cut out, and that
the stand-ins match the app. The source scans are in `test_ios_app_check_2026_12_31.py`.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_HOLDERS = _IOS / "Models/HoldersModels.swift"
_NAMES = _IOS / "Core/Utilities/CompanyNameFormatter.swift"
_MENU = _IOS / "Views/Molecules/ChartIntervalMenu.swift"

#: What each `__NAME__` below stands for: the file, and the header of the declaration.
_PIECES = {
    "BREAKDOWN": (_HOLDERS, "struct ShareholderBreakdown: Identifiable {"),
    "MAGNITUDE": (_HOLDERS, "    fileprivate static func formatMagnitude("
                            "_ value: Double, unit: SmartMoneyFlowUnit) -> String {"),
    "SUMMARY": (_HOLDERS, "struct CongressActivitySummary {"),
    "TRADES": (_HOLDERS, "struct CongressActivitiesData {"),
    "NAMES": (_NAMES, "enum CompanyNameFormatter {"),
    "DOLLARS": (_IOS / "Core/Utilities/SignalDollarFormat.swift", "nonisolated enum SignalDollarFormat {"),
    "INSTITUTION": (_HOLDERS, "struct TopInstitution: Identifiable {"),
    "INSIDER": (_HOLDERS, "struct TopInsider: Identifiable {"),
    "PERCENT": (_HOLDERS, "private func formatOwnershipPercent(_ value: Double) -> String {"),
    "ACTIVITY": (_HOLDERS, "struct InstitutionalActivity: Identifiable {"),
    "MENUX": (_MENU, "    private var xOffset: CGFloat {"),
    "MENUY": (_MENU, "    private var yOffset: CGFloat {"),
}

_PROGRAM = r'''
import CoreGraphics
import Foundation

var failures = 0, cases = 0
func check(_ got: String, _ want: String, _ what: String) {
    cases += 1
    if got != want { failures += 1; print("FAIL|\(what)|\(got)|\(want)") }
}

enum Color: String { case green, red, grey }
enum AppColors { static let bullish = Color.green, bearish = Color.red, textSecondary = Color.grey }
struct InstitutionalHolder {}
struct Top10OwnersData {}
enum SmartMoneyFlowUnit { case dollars, shares }
enum RecentActivitiesSortOption: CaseIterable { case byValue, byDate }
struct CongressActivity: Identifiable {
    let id = UUID()
    let name: String, date: Date, amountRangeMaxMillions: Double
}
struct SmartMoneyFlowSummary {
__MAGNITUDE__
}
__BREAKDOWN__
__SUMMARY__
__TRADES__
__NAMES__
enum HoldersDateFormatters { static let displayFormatter = DateFormatter() }
__DOLLARS__
__INSTITUTION__
__INSIDER__
__PERCENT__
__ACTIVITY__
enum AppSpacing { static let xs: CGFloat = 4, sm: CGFloat = 8 }
struct Menu { let intervals: [Int] }
struct Panel {
    let menu: Menu, chip: CGRect, containerSize: CGSize, width: CGFloat = 124, rowHeight: CGFloat = 33
    var place: String { "\(Int(xOffset)) \(Int(yOffset))" }
__MENUX__
__MENUY__
}

// 1. A share nobody could work out is a dash, never 0%. The public's share is what the others leave.
func shares(_ insidersUnknown: Bool, _ institutionsUnknown: Bool) -> String {
    let all = ShareholderBreakdown(
        insidersPercent: insidersUnknown ? 0 : 0.6, institutionsPercent: institutionsUnknown ? 0 : 56.2,
        publicOtherPercent: 43.2, institutionsUnknown: institutionsUnknown, insidersUnknown: insidersUnknown,
        topHolders: [], top10Owners: Top10OwnersData())
    return [all.formattedInsiders, all.formattedInstitutions, all.formattedPublicOther].joined(separator: " ")
}
check(shares(false, false), "0.6% 56.2% 43.2%", "all three known")
check(shares(true, false), "— 56.2% —", "Berkshire: the insiders are not known")
check(shares(false, true), "0.6% — —", "the institutions are not known")
check(shares(true, true), "— — —", "neither is known")

// 2. The trades the totals count come first; what is older follows, and nothing is left out.
func day(_ text: String) -> Date {
    let format = DateFormatter()
    format.dateFormat = "yyyy-MM-dd"
    format.locale = Locale(identifier: "en_US_POSIX")
    return format.date(from: text)!
}
func trade(_ name: String, _ date: String, _ most: Double) -> CongressActivity {
    CongressActivity(name: name, date: day(date), amountRangeMaxMillions: most)
}
let trades = [
    trade("old-25M", "2025-12-30", 25), trade("new-50K", "2026-11-03", 0.05), trade("old-5M", "2025-12-24", 5),
    trade("new-1M", "2026-02-10", 1), trade("first-day", "2025-12-31", 0.25), trade("oldest", "2019-05-01", 0.015),
]
func order(from start: String?, _ option: RecentActivitiesSortOption, _ rows: [CongressActivity] = trades) -> String {
    let summary = CongressActivitySummary(
        periodDescription: "Totals: last 12 months", windowStart: start.map(day),
        totalBuysInMillions: 1, totalSellsInMillions: 1, numBuyers: 1, numSellers: 1)
    return CongressActivitiesData(summary: summary, activities: rows)
        .sortedActivities(by: option).map(\.name).joined(separator: " ")
}
check(order(from: "2025-12-31", .byValue), "new-1M first-day new-50K old-25M old-5M oldest", "by value")
check(order(from: "2025-12-31", .byDate), "new-50K new-1M first-day old-25M old-5M oldest", "by date")
check(order(from: nil, .byValue), "old-25M old-5M new-1M first-day new-50K oldest", "a server that names no first day, by value")
check(order(from: nil, .byDate), "new-50K new-1M first-day old-25M old-5M oldest", "a server that names no first day, by date")
check(order(from: "2027-01-01", .byValue), "old-25M old-5M new-1M first-day new-50K oldest", "nothing is counted")
check(order(from: "2010-01-01", .byValue), "old-25M old-5M new-1M first-day new-50K oldest", "everything is counted")
check(order(from: "2025-12-31", .byValue, []), "", "no trade at all")
func older(from start: String?) -> String {
    let summary = CongressActivitySummary(periodDescription: "", windowStart: start.map(day), totalBuysInMillions: 0,
                                          totalSellsInMillions: 0, numBuyers: 0, numSellers: 0)
    return trades.filter(summary.isOlder).map(\.name).joined(separator: " ")
}
check(older(from: "2025-12-31"), "old-25M old-5M oldest", "the line stands before these")
check(older(from: nil), "", "and nowhere when the server names no first day")

// 3. The card prints as the chart does: one rule, and no sign or colour on a zero.
func money(_ buys: Double, _ sells: Double) -> String {
    let card = CongressActivitySummary(periodDescription: "", totalBuysInMillions: buys, totalSellsInMillions: sells,
                                       numBuyers: 1, numSellers: 1)
    return [card.formattedBuys, card.formattedSells, card.formattedNetFlow, card.netFlowColor.rawValue].joined(separator: " | ")
}
check(money(0, 0), "$0 | $0 | $0 | grey", "nobody traded")
check(money(0.0325, 0.0325), "$32K | $32K | $0 | grey", "as much bought as sold")
check(money(0.0005, 0), "$500 | $0 | + $500 | green", "less than a thousand dollars")
check(money(0.008, 0.5), "$8K | $500K | - $492K | red", "thousands")
check(money(16.5, 1.25), "$16.50M | $1.25M | + $15.25M | green", "millions")
check(money(1200, 2500), "$1.20B | $2.50B | - $1.30B | red", "billions")
for (buys, sells) in [(0.6235, 1.055), (0.0825, 0.4), (3.0045, 0.0015), (0.1, 0.3)] {
    // The server hands the chart this very difference (`plain_net`).
    let chart = SmartMoneyFlowSummary.formatMagnitude(buys - sells, unit: .dollars)
    check(money(buys, sells).components(separatedBy: " | ")[2], (buys > sells ? "+ " : "- ") + chart, "\(buys) less \(sells)")
}
check([2, 0.0005, 0, 1500].map { SmartMoneyFlowSummary.formatMagnitude($0, unit: .shares) }.joined(separator: " "),
      "2.00M shares 500 shares 0 shares 1.50B shares", "shares stay shares")

// 4. No name ends in the dash that stood before its share class.
for (raw, shown) in [
    ("Apple Inc. - Common Stock", "Apple"), ("Alphabet Inc. - Class C Capital Stock", "Alphabet"),
    ("Meta Platforms, Inc. - Class A Common Stock", "Meta Platforms"), ("Shell plc – American Depositary Shares", "Shell"),
    ("Constellation — Class A", "Constellation"),
    // A dash inside a name stays, and so does a name that is nothing else.
    ("ProShares - Ultra Bitcoin ETF", "ProShares - Ultra Bitcoin ETF"), ("Coca-Cola Company", "Coca-Cola"),
    ("Rolls-Royce Holdings plc", "Rolls-Royce Holdings"), ("-", "-"), ("", ""),
    ("Tiffany & Co.", "Tiffany"), ("Amazon.com, Inc.", "Amazon.com"),
] {
    check(CompanyNameFormatter.clean(raw), shown, raw)
}

// 5. A holder's dollars, from the server's billions and millions. Under half a million it read "$0M".
for (dollars, shown) in [(14_500_000_000.0, "$14.5B"), (999_960_000, "$1B"), (460_200_000, "$460.2M"), (1_400_000, "$1.4M"),
                         (65_305, "$65.3K"), (22_488, "$22.5K"), (512, "$512"), (0, "—")] {
    check(TopInstitution(rank: 1, name: "", category: "", valueInBillions: dollars / 1e9, percentOwnership: 0).formattedValue,
          shown, "an institution's \(dollars)")
    check(TopInsider(rank: 1, name: "", title: "", valueInMillions: dollars / 1e6, percentOwnership: 0).formattedValue,
          shown, "an insider's \(dollars)")
}
func moved(_ millions: Double, held billions: Double) -> String {
    let row = InstitutionalActivity(institutionName: "", category: "", date: Date(), changeInMillions: millions,
                                    changePercent: 0, totalHeldInBillions: billions)
    return row.formattedChange + " | " + row.formattedTotalHeld
}
check(moved(1_250, held: 14.5), "+$1.25B | Held: $14.5B", "billions")
check(moved(-45.3, held: 0.0453), "-$45.30M | Held: $45.3M", "millions")
check(moved(0.006531, held: 0.000065305), "+$6.5K | Held: $65.3K", "thousands")
check(moved(-0.000881, held: 0.000000512), "-$881 | Held: $512", "hundreds")
check(moved(-3.2, held: 0), "-$3.20M | Held: $0", "sold everything")
check(moved(0, held: 0), "+$0 | Held: $0", "nothing at all")

// 6. The chart's menu: over the chip, at its right edge; under it when the page is scrolled up to it.
func menu(_ x: CGFloat, _ y: CGFloat, rows: Int = 3) -> String {
    Panel(menu: Menu(intervals: Array(0..<rows)), chip: CGRect(x: x, y: y, width: 60, height: 24),
          containerSize: CGSize(width: 390, height: 760)).place
}
check(menu(290, 420), "226 309", "above the chip")
check(menu(290, 111), "226 0", "there is just room")
check(menu(290, 110), "226 138", "no room above")
check(menu(290, 200, rows: 6), "226 228", "six rows need more of it")
check(menu(20, 420), "8 309", "never past the left edge")
check(menu(360, 420), "258 309", "nor past the right one")
print("DONE|\(failures)|\(cases)")
'''
_CASES = 64

_UPDATES = _IOS / "ViewModels/UpdatesViewModel.swift"
_SAVE_PIECES = {
    "ADD": (_UPDATES, "    func addTicker(_ symbol: String, assetType: String?) async {"),
    "REMOVE": (_UPDATES, "    func removeTicker(_ symbol: String) async {"),
    "HELD": (_UPDATES, "    private func activeTickers() async -> [String]? {"),
    "LANDED": (_IOS / "ViewModels/OnboardingViewModel.swift",
               "    static func mayHaveLanded(_ error: Error) -> Bool {"),
}
_SAVES = r'''
import Foundation

enum APIError: Error {
    case unknown(message: String), serverError(statusCode: Int), networkError(Error), authRequired
}
struct WatchlistAddResponseDTO { let inActiveGroup: Bool? }
struct Tab { let scope: String }
struct Portfolio { let tickers: [String] }
enum MarketTickerType: String {
    case stock
    static func resolve(_ declared: String?, symbol: String) -> MarketTickerType { .stock }
}
enum CryptoSymbol { static func pair(_ symbol: String) -> String { symbol + "USD" } }
enum ChatViewModel {
    static func errorIfNeverSent(_ error: Error) -> Error? {
        (error as? URLError)?.code == .notConnectedToInternet ? error : nil
    }
}

/// The server: what the active portfolio and another one hold, and what becomes of the next write.
@MainActor enum Server {
    static var held: [String] = [], elsewhere: [String] = [], error: Error?, lands = true, isReadable = true
    static var whileAsked: () -> Void = {}
}
enum Endpoint {
    case addToWatchlist(stockId: String, assetType: String?), removeFromWatchlist(stockId: String, assetType: String)
}
@MainActor final class Client {
    func request(endpoint: Endpoint) async throws {
        if Server.lands {
            switch endpoint {
            case .addToWatchlist(let symbol, _): if !Server.held.contains(symbol) { Server.held.append(symbol) }
            case .removeFromWatchlist(let symbol, _):
                Server.held.removeAll { $0 == symbol }
                Server.elsewhere.removeAll { $0 == symbol }
            }
        }
        if let error = Server.error { throw error }
    }
    func request(endpoint: Endpoint, responseType: WatchlistAddResponseDTO.Type) async throws -> WatchlistAddResponseDTO {
        try await request(endpoint: endpoint)
        return WatchlistAddResponseDTO(inActiveGroup: true)
    }
}
@MainActor final class AppActions {
    static let shared = AppActions()
    var said: [String] = []
    func reportMutationFailure(_ error: Error, action: String) { said.append("Couldn't " + action) }
}
@MainActor final class PortfolioStore {
    enum Source { case updates }
    static let shared = PortfolioStore()
    static var told: [String] = []
    var portfolios: [Portfolio] = []
    var activePortfolio: Portfolio? { portfolios.first }
    func loadPortfolios() async -> Bool {
        Server.whileAsked()
        guard Server.isReadable else { return false }
        portfolios = [Portfolio(tickers: Server.held), Portfolio(tickers: Server.elsewhere)]
        return true
    }
    static func announceWatchlistChange(ticker: String, assetType: String, added: Bool, source: Source) {
        told.append((added ? "+" : "-") + ticker)
    }
}
@MainActor final class OnboardingViewModel {
__LANDED__
}
@MainActor final class Updates {
    let apiClient = Client()
    var identityGeneration = 0, filterTabs: [Tab] = [], selectedTab: Tab?, feedCache: [String: Int] = [:]
    /// As `/updates/tabs` answers: at most thirty tickers, and "Market" alone while the database is down.
    func loadTabs() async {
        filterTabs = ([ "market" ] + (Server.isReadable ? Array(Server.held.prefix(30)) : [])).map { Tab(scope: $0) }
    }
    func loadFeed(for tab: Tab, force: Bool) async {}
    func print(_ text: String) {}
__ADD__
__REMOVE__
__HELD__
}

var failures = 0, cases = 0
/// What the person reads, what the other tabs hear, and the list on this page.
@MainActor func check(
    _ want: String, _ what: String, shown: [String], held: [String]? = nil, elsewhere: [String] = [],
    error: Error? = nil, lands: Bool = true, isReadable: Bool = true, isSignedOut: Bool = false,
    _ act: (Updates) async -> Void
) async {
    let page = Updates()
    (Server.held, Server.isReadable) = (shown, true)
    await page.loadTabs()
    AppActions.shared.said = []
    PortfolioStore.told = []
    PortfolioStore.shared.portfolios = [Portfolio(tickers: shown), Portfolio(tickers: elsewhere)]
    (Server.held, Server.elsewhere) = (held ?? shown, elsewhere)
    (Server.error, Server.lands, Server.isReadable) = (error, lands, isReadable)
    Server.whileAsked = { if isSignedOut { page.identityGeneration += 1 } }
    await act(page)
    let list = page.filterTabs.dropFirst().map(\.scope)
    let got = [AppActions.shared.said.joined(separator: " "), PortfolioStore.told.joined(separator: " "),
               list.count > 5 ? "\(list.count)" : list.joined(separator: " ")].joined(separator: " | ")
    cases += 1
    if got != want { failures += 1; Swift.print("FAIL|\(what)|\(got)|\(want)") }
}
let lost = APIError.networkError(URLError(.networkConnectionLost)), fault = APIError.serverError(statusCode: 500)
let isThere = APIError.unknown(message: "ZM is already in your watchlist")
let two = ["AAPL", "KO"], thirty = (1...30).map { "T\($0)" }
let no = "Couldn't add ZM to your watchlist", notGone = "Couldn't remove AAPL from your watchlist"

let add: (Updates) async -> Void = { await $0.addTicker("zm", assetType: "stock") }
await check(" | +ZM | AAPL KO ZM", "saved", shown: two, add)
await check(" | +ZM | AAPL KO ZM", "saved, the answer lost", shown: two, error: lost, add)
await check(" | +ZM | 30", "saved as the 31st, the answer lost", shown: thirty, error: lost, add)
await check("\(no) |  | AAPL KO", "refused", shown: two, error: fault, lands: false, add)
await check("\(no) |  | AAPL KO", "refused, the database down", shown: two, error: fault, lands: false, isReadable: false, add)
await check(" | +ZM | AAPL KO ZM", "there already, and not on this page yet", shown: two, held: two + ["ZM"],
            error: isThere, lands: false, add)
await check("\(no) |  | 30", "there already, past the thirty", shown: thirty, held: thirty + ["ZM"],
            error: isThere, lands: false, add)
await check(" |  | AAPL KO", "signed out meanwhile", shown: two, error: fault, lands: false, isSignedOut: true, add)

let remove: (Updates) async -> Void = { await $0.removeTicker("AAPL") }
await check(" | -AAPL | KO", "removed", shown: two, remove)
await check(" | -AAPL | KO", "removed, the answer lost", shown: two, error: lost, remove)
await check("\(notGone) |  | AAPL KO", "refused", shown: two, error: fault, lands: false, remove)
await check("\(notGone) |  | AAPL KO", "refused, the database down", shown: two, error: fault, lands: false,
            isReadable: false, remove)
// A row another portfolio holds: the chips are the whole watchlist while the active one cannot be read.
await check("\(notGone) |  | AAPL KO", "refused, the row is from another portfolio", shown: two, held: ["KO"],
            elsewhere: ["AAPL"], error: fault, lands: false, remove)
await check(" | -AAPL | KO", "the same row removed, the answer lost", shown: two, held: ["KO"], elsewhere: ["AAPL"],
            error: lost, remove)
await check(" |  | AAPL KO", "signed out meanwhile", shown: two, error: fault, lands: false, isSignedOut: true, remove)
Swift.print("DONE|\(failures)|\(cases)")
'''
_SAVE_CASES = 15


def _cut(src: str, header: str) -> str:
    """The declaration with this header, comments and all."""
    assert src.count(header) == 1, f"`{header.strip()}` occurs {src.count(header)}x: re-derive this harness"
    start, depth = src.index(header), 0
    for i in range(start + len(header) - 1, len(src)):
        depth += (src[i] == "{") - (src[i] == "}")
        if depth == 0:
            return src[start:i + 1]
    raise AssertionError(f"unbalanced braces after `{header.strip()}`")


def _program(old: str = "", new: str = "", program: str = _PROGRAM, pieces: dict = _PIECES) -> str:
    for name, (path, header) in pieces.items():
        program = program.replace(f"__{name}__", _cut(path.read_text(encoding="utf-8"), header))
    assert not re.search(r"__[A-Z]+__", program)
    if old:
        assert program.count(old) == 1, f"`{old}` occurs {program.count(old)}x: re-derive this mistake"
        program = program.replace(old, new)
    return program


#: The mistakes that were there, or the ones next to them. The run must notice each.
_BUGS = {
    "the-insiders-hold-nothing": ('insidersUnknown ? "—" : String(format: "%.1f%%", insidersPercent)',
                                  'String(format: "%.1f%%", insidersPercent)'),
    "the-public-holds-theirs": ("insidersUnknown || institutionsUnknown\n", "institutionsUnknown\n"),
    "the-biggest-trade-first": ("let aIsOlder = summary.isOlder(a)\n", "let aIsOlder = summary.isOlder(b)\n"),
    "the-first-day-is-not-counted": ("activity.date < $0", "activity.date <= $0"),
    "older-when-nobody-knows": ("activity.date < $0 } ?? false", "activity.date < $0 } ?? true"),
    "a-plus-before-nothing": ('let sign = net > 0 ? "+ " : (net < 0 ? "- " : "")', 'let sign = net >= 0 ? "+ " : "- "'),
    "green-for-nothing": ("return net > 0 ? AppColors.bullish : (net < 0 ? AppColors.bearish : AppColors.textSecondary)",
                          "return net >= 0 ? AppColors.bullish : AppColors.bearish"),
    "hundreds-are-0k": ('            if mag >= 0.001 { return "$\\(String(format: "%.0f", mag * 1000))K" }\n'
                        '            return "$\\(String(format: "%.0f", mag * 1_000_000))"\n',
                        '            return "$\\(String(format: "%.0f", mag * 1000))K"\n'),
    "the-card-counts-shares": ("SmartMoneyFlowSummary.formatMagnitude(totalBuysInMillions, unit: .dollars)",
                               "SmartMoneyFlowSummary.formatMagnitude(totalBuysInMillions, unit: .shares)"),
    "the-dash-stays": ('"&", "-", "–", "—"]', '"&"]'),
    "only-the-short-dash": ('"&", "-", "–", "—"]', '"&", "-"]'),
    "whole-millions": ("SignalDollarFormat.compact(valueInBillions * 1_000_000_000)",
                       'String(format: "$%.0fM", valueInBillions * 1000)'),
    "an-insiders-tenths-of-a-million": ("SignalDollarFormat.compact(valueInMillions * 1_000_000)",
                                        'String(format: "$%.1fM", valueInMillions)'),
    "a-thousand-times-too-much": ("Self.dollars(amount * 1_000_000)", "Self.dollars(amount * 1_000_000_000)"),
    "sold-everything-is-unknown": ('amount > 0 ? SignalDollarFormat.compact(amount) : "$0"',
                                   "SignalDollarFormat.compact(amount)"),
    "the-menu-leaves-the-screen": ("return above >= 0 ? above : chip.maxY + AppSpacing.xs", "return above"),
}
_SAVE_BUGS = {
    "the-chips-prove-a-save": ("let saved = await activeTickers()?.contains(stored) == true\n            if saved { await loadTabs() }\n",
                               "await loadTabs()\n            let saved = filterTabs.contains(where: { $0.scope == stored })\n"),
    "the-chips-prove-a-removal": ("let read = await PortfolioStore.shared.loadPortfolios()\n",
                                  "await loadTabs()\n            let read = !filterTabs.contains(where: { $0.scope == ticker })\n"),
    "the-active-portfolio-proves-a-removal": (
        "!PortfolioStore.shared.portfolios.contains { $0.tickers.contains(ticker) }",
        "PortfolioStore.shared.activePortfolio?.tickers.contains(ticker) == false"),
    "unread-is-saved": ("?.contains(stored) == true\n", "?.contains(stored) != false\n"),
    "unread-is-removed": ("let gone = read && !", "let gone = !read || !"),
    "a-refusal-goes-unsaid": ("guard saved, OnboardingViewModel.mayHaveLanded(error)\n"
                              "                    || filterTabs.contains(where: { $0.scope == stored }) else {",
                              "guard saved else {"),
    "the-row-stays-missing": ("            if saved { await loadTabs() }\n", ""),
    "the-next-person-is-told": ("            if saved { await loadTabs() }\n            guard generation == identityGeneration else { return }\n",
                                "            if saved { await loadTabs() }\n"),
    "the-next-person-is-told-of-a-removal": (
        "$0.tickers.contains(ticker) }\n            guard generation == identityGeneration else { return }\n",
        "$0.tickers.contains(ticker) }\n"),
}


def _saves(old: str = "", new: str = "") -> str:
    return _program(old, new, _SAVES, _SAVE_PIECES)


def test_the_pieces_can_be_cut_out_and_broken():
    for program, bugs in ((_program, _BUGS), (_saves, _SAVE_BUGS)):
        whole = program()
        for old, new in bugs.values():
            assert program(old, new) != whole


def test_the_stand_ins_match_the_app():
    """The program declares its own small types: a new case has to be tried here too."""
    models = _HOLDERS.read_text(encoding="utf-8")
    for header, cases in (("enum SmartMoneyFlowUnit {", ["dollars", "shares"]),
                          ("enum RecentActivitiesSortOption: String, CaseIterable {", ["byValue", "byDate"])):
        assert re.findall(r"\bcase (\w+)", _cut(models, header)) == cases, header
    trade = _cut(models, "struct CongressActivity: Identifiable {")
    for field in ("let name: String", "let date: Date", "let amountRangeMaxMillions: Double"):
        assert field in trade, field
    # The chart menu's place is worked out from these numbers, and the program types them again.
    # `rowHeight` is what `PortfolioMenuRow` draws: another font or padding there needs another one.
    panel = _cut(_MENU.read_text(encoding="utf-8"), "private struct ChartIntervalMenuPanel: View {")
    space = _cut((_IOS / "Theme/AppTheme.swift").read_text(encoding="utf-8"), "struct AppSpacing {")
    row = _cut((_IOS / "Views/Molecules/PortfolioHeaderBar.swift").read_text(encoding="utf-8"),
               "struct PortfolioMenuRow: View {")
    for where, lines in ((panel, ["private let width: CGFloat = 124", "private let rowHeight: CGFloat = 33",
                                  ".frame(width: width, alignment: .leading)", ".padding(.vertical, AppSpacing.xs)"]),
                         (space, ["static let xs: CGFloat = 4", "static let sm: CGFloat = 8"]),
                         (row, [".font(.system(size: 14))", ".padding(.vertical, 7)"])):
        for line in lines:
            assert line in where, line


_SWIFT_ONLY = pytest.mark.skipif(
    os.environ.get("CAYDEX_SWIFT_HARNESS") != "1",
    reason="Swift compile, main session only (CLAUDE.md Machine safety); set CAYDEX_SWIFT_HARNESS=1",
)


def _run(program: str) -> subprocess.CompletedProcess:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable: Swift cannot be executed on this host")
    return subprocess.run(["xcrun", "swift", "-"], input=program, text=True, capture_output=True, timeout=240)


@_SWIFT_ONLY
def test_every_line_is_what_the_person_should_read():
    ran = _run(_program())
    assert ran.stdout == f"DONE|0|{_CASES}\n", f"{ran.stdout[-3000:]}\n{ran.stderr[-3000:]}"


@_SWIFT_ONLY
def test_a_failed_save_or_removal_says_what_is_true():
    ran = _run(_saves())
    assert ran.stdout == f"DONE|0|{_SAVE_CASES}\n", f"{ran.stdout[-3000:]}\n{ran.stderr[-3000:]}"


@_SWIFT_ONLY
@pytest.mark.parametrize("bug", [*_BUGS, *_SAVE_BUGS])
def test_a_mistake_put_back_is_noticed(bug):
    ran = _run(_program(*_BUGS[bug]) if bug in _BUGS else _saves(*_SAVE_BUGS[bug]))
    assert "FAIL|" in ran.stdout and ran.stdout.endswith(f"|{_CASES if bug in _BUGS else _SAVE_CASES}\n"), (
        f"{bug}: {ran.stdout[-1500:] or 'did not run'}\n{ran.stderr[-3000:]}")
