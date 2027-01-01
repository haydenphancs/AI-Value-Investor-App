"""The second look at the whole-app check (2026-12-31): the app half.

T1  Technical levels: the sheet kept the answer of its first look, so after a pull or the close it told
    older levels and counts behind a gauge that had moved on. It moves with the gauge now, and "Details"
    asks again; an answer already held is never taken away by a failure. A stock's gauge and levels were
    kept apart on the phone, 30 minutes each: they are dropped together.
R1  Reports: after a failed load, coming back from Research asked for nothing.
R2  The Reports list is searched like the chat history: "coca cola", "BRK.B".
W1  "Your Tickers" and Tracking's search say above their sheet that a save failed. The words waited under
    the sheet until it closed, if they came at all.
W2  A ticker that the portfolio did not take is told. The star filled, emptied again and said nothing.
W3  "Remove from all portfolios" is one request. It was one per portfolio and then the watchlist's own: a
    connection lost in between had already deleted the amounts typed, beside "Couldn't remove".
W4  "Couldn't add" and "Couldn't remove" are said after a look at the server's list: when only the answer
    was lost, the row stayed (or was missing) and every retry was refused.
A1  Deleting an account that the server no longer has ends in "Your account is deleted". Every way on led
    back to "Please sign in again".
H1  Holders: the trades the totals count come first, and a line stands before the older ones. A share
    nobody could work out is a dash.
H2  A report's short-interest chart: "04/26" stood under a May bar. On iOS 27 Charts starts a label at its
    tick, whatever its anchor says, so the app draws these four dates itself, as it does in News Tone.
E2  A company's name does not end in the dash that stood before its share class.
C1  The chart's "Daily" menu closes on a tap anywhere. It was drawn inside the chart, and a tap on a tab,
    the header or a card went past it. So did the two menus of Tracking and the Reports list's "Sort By",
    each drawn over a part of its page. All of them, and the star's list, close too when the bottom bar
    opens another tab: they were still open when the user came back.
H3  A holder's small stake is not "$0M": the Top 10 and "Held:" name the unit that fits. The sheet behind
    the Top 10 says from which day an amount is: an institution's is the quarter end's, not today's.

Source scans, because there is no XCTest target: comments are cut, declarations are bounded by their
braces, and each guard has its mistakes behind it. What can be run without the app runs in
`test_ios_app_check_2026_12_31_swift.py`. The other app fixes of that day stand beside the rule they
change: News Tone's dates, the narrow swipe on an asset's page, Wiser's small words, the welcome pages.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Dict

import pytest

from app.schemas import holders
from test_ios_app_check_2026_12_28_chat import _block, _code, _order

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_PAGES = {name: f"ViewModels/{name}DetailViewModel.swift" for name in ("Ticker", "Crypto", "Index", "Commodity")}
_VIEWS = {f"{name} page": f"Views/Screens/{name}DetailView.swift" for name in (*_PAGES, "ETF")}
FILES = {
    **_PAGES, **_VIEWS,
    "chart": "Views/Molecules/TickerChartView.swift",
    "chart menu": "Views/Molecules/ChartIntervalMenu.swift",
    "menu scrim": "Views/Atoms/MenuScrim.swift",
    "tracking menus": "Views/Molecules/PortfolioHeaderBar.swift",
    "reports list": "Views/Organisms/ReportsListSection.swift",
    "top owners": "Views/Molecules/Top10OwnersSheet.swift",
    "content": "ContentView.swift",
    "research": "ViewModels/ResearchViewModel.swift",
    "updates": "ViewModels/UpdatesViewModel.swift",
    "updates page": "Views/Screens/UpdatesView.swift",
    "tracking": "ViewModels/TrackingViewModel.swift",
    "tracking page": "Views/Screens/TrackingView.swift",
    "store": "Core/Services/PortfolioStore.swift",
    "confirm": "ViewModels/ConfirmIdentityViewModel.swift",
    "confirm page": "Views/Screens/ConfirmIdentityView.swift",
    "settings": "Views/Screens/AppSettingsView.swift",
    "answers": "Core/Repositories/StockRepository.swift",
    "holders": "Models/HoldersModels.swift",
    "trades": "Views/Organisms/RecentActivitiesSection.swift",
    "signals": "Views/Organisms/ReportHiddenMarketSignalsSection.swift",
    "names": "Core/Utilities/CompanyNameFormatter.swift",
}
_RAW: Dict[str, str] = {key: (_IOS / path).read_text(encoding="utf-8") for key, path in FILES.items()}
# Tracking's page without the copy above it, which only its preview draws.
_RAW["tracking root"] = _RAW["tracking page"][_RAW["tracking page"].index("struct TrackingContentViewWithBinding: View"):]
_SOURCES: Dict[str, str] = {key: _code(text) for key, text in _RAW.items()}

_AGAIN = "if technicalAnalysisDetailData != nil { fetchTechnicalAnalysisDetail(again: true) }"
_KEEPS = "guard !keepingHeld else { return }"


# ══ T1 — the levels move with the gauge ═══════════════════════════════════════════════════════

def the_levels_move_with_the_gauge(s: Dict[str, str]) -> None:
    for name in _PAGES:
        page = s[name]
        assert "technicalAnalysisDetailData = nil" not in page, f"{name}: levels already held are taken away"
        detail = _block(page, "func fetchTechnicalAnalysisDetail(again: Bool = false)")
        assert detail.startswith("{ guard again || technicalAnalysisDetailData == nil, !isTechnicalDetailLoading "
                                 "else { return } isTechnicalDetailLoading = true"), f"{name}: {detail[:160]}"
        landed = page.count("technicalAnalysisData = dto.toDisplayModel()") + page.count("technicalAnalysisData = data")
        assert page.count(_AGAIN) == landed == (2 if name == "Ticker" else 1), (
            f"{name}: a gauge lands and its levels stay the older ones")


def details_asks_again_behind_what_is_shown(s: Dict[str, str]) -> None:
    for name in _PAGES:
        page = s[name]
        retry = _block(page, "func retryTechnicalAnalysis(keepingHeld: Bool = false) async")
        assert retry.startswith("{ if !keepingHeld { isTechnicalLoaded = false technicalUnavailableMessage = nil } "), (
            f"{name}: the card on screen turns into a shimmer")
        # A failure behind a card that is on screen changes nothing of it.
        fetch = {"Ticker": "func retryTechnicalAnalysis(keepingHeld: Bool = false) async",
                 "Crypto": "private func fetchCryptoTechnicalAnalysis(keepingHeld: Bool = false) async",
                 }.get(name, "private func fetchTechnicalAnalysis(keepingHeld: Bool = false) async")
        body = _block(page, fetch)
        failed = _block(body, "} catch")
        assert re.match(r'\{ print\("[^"]*"\) ' + re.escape(_KEEPS), failed), (
            f"{name}: a good gauge gives way to an error: {failed[:200]}")
        tap = "showTechnicalAnalysisDetail = true Task { await viewModel.retryTechnicalAnalysis(keepingHeld: true) }"
        assert s[f"{name} page"].count(tap) == 1, f"{name}: \"Details\" shows what was read when the page opened"


def a_stocks_gauge_and_levels_are_dropped_together(s: Dict[str, str]) -> None:
    kept = _block(s["answers"], "final class StockRepository: StockRepositoryProtocol")
    drop = _block(kept, "func dropTechnicalAnalysis(ticker: String)")
    for read in ("func fetchTechnicalAnalysis(ticker: String) async throws -> RepositoryFetch<TechnicalAnalysisDTO>",
                 "func getTechnicalAnalysisDetail(ticker: String) async throws -> TechnicalAnalysisDetailDTO"):
        key = re.search(r'let cacheKey = ("[^"]+")', _block(kept, read))
        assert key and f"cache[{key.group(1)}] = nil" in drop, f"its copy stays: {read}"
    retry = _block(s["Ticker"], "func retryTechnicalAnalysis(keepingHeld: Bool = false) async")
    _order(retry, "stockRepository.dropTechnicalAnalysis(ticker: tickerSymbol) do {",
           "stockRepository.getTechnicalAnalysis(ticker: tickerSymbol)", _AGAIN)


# ══ R1, R2 — Reports ══════════════════════════════════════════════════════════════════════════

def coming_back_to_the_list_asks_for_it(s: Dict[str, str]) -> None:
    assert _block(s["content"], ".onChange(of: viewModel.selectedTab)") == (
        "{ _, tab in guard tab == .reports else { return } viewModel.startReportsPolling() "
        "if !viewModel.isDeletingReports { Task { await viewModel.loadIfStale() } } }")


def the_list_is_searched_like_the_chats(s: Dict[str, str]) -> None:
    listed = _block(s["research"], "var filteredReports: [AnalysisReport]")
    _order(listed, "let q = TypedSearch.key(reportSearchText.trimmingCharacters(in: .whitespacesAndNewlines)) "
                   "if !q.isEmpty { result = result.filter { report in ",
           "[report.ticker, report.companyName, report.persona.name, report.persona.agentLabel] "
           ".contains { TypedSearch.key($0).contains(q) } "
           "|| TypedSearch.names(q, ticker: report.ticker, company: report.companyName) } }")


# ══ W1–W3 — what could not be saved ═══════════════════════════════════════════════════════════

_HOST = ") .errorPresentationHost() .environment(\\.appState, appState)"


def a_sheet_tells_what_it_could_not_save(s: Dict[str, str]) -> None:
    def closing(src: str, call: str) -> list[str]:
        """What follows each `call(…)`."""
        after, at = [], -1
        while (at := src.find(call + "(", at + 1)) >= 0:
            depth = 0
            for i in range(at + len(call), len(src)):
                depth += {"(": 1, ")": -1}.get(src[i], 0)
                if depth == 0:
                    after.append(src[i:i + len(_HOST)])
                    break
        return after

    assert closing(s["updates page"], "ManageAssetsSheet") == [_HOST], "Your Tickers"
    assert closing(s["tracking page"], "TickerLiveSearchSheet") == [_HOST, _HOST], "Tracking's search"
    # It goes where every other failure goes, not into a message of the page under the sheet.
    updates = s["updates"]
    assert "watchlistError" not in updates + s["updates page"]
    for method, words in (("func addTicker(", "add \\(ticker) to"), ("func removeTicker(", "remove \\(ticker) from")):
        failed = _block(_block(updates, _header(updates, method)), "} catch")
        assert f'AppActions.shared.reportMutationFailure(error, action: "{words} your watchlist")' in failed, failed


def _header(src: str, start: str) -> str:
    """The declaration that begins with `start`, up to its brace."""
    assert src.count(start) == 1, f"{start!r} is there {src.count(start)}x"
    at = src.index(start)
    return src[at:src.index("{", at)].rstrip()


def a_ticker_its_portfolio_did_not_take_is_told(s: Dict[str, str]) -> None:
    tracking = s["tracking"]
    add = _block(tracking, _header(tracking, "func addTickerFromSearch("))
    # Asked of this write's own answer: the list on screen keeps the ticker while a second star is saved.
    _order(add, "var refusal: Error? do {", "endpoint: .addToWatchlist(", "} catch { refusal = error ",
           "let confirmed = try await portfolioStore.addTicker(symbol, to: portfolioId) "
           "if let refusal, let confirmed, !confirmed.contains(symbol) { "
           'AppActions.shared.reportMutationFailure(refusal, action: "add \\(symbol) to your watchlist") }')
    taken = _block(s["store"], "func addTicker(_ ticker: String, to portfolioId: String? = nil) async throws -> [String]?")
    assert "return try await enqueueMembershipWrite( portfolios[index].tickers, for: targetId," in taken, taken
    updates = s["updates"]
    added = _block(updates, _header(updates, "func addTicker("))
    _order(added, "let added = try await apiClient.request(", "responseType: WatchlistAddResponseDTO.self",
           "if added.inActiveGroup == false { AppActions.shared.reportMutationFailure(",
           'action: "add \\(ticker) to this portfolio"', "} catch {")


def leaving_every_portfolio_is_one_request(s: Dict[str, str]) -> None:
    store = s["store"]
    assert _block(store, "func removeFromEverywhere(_ ticker: String, assetType: String) async") == (
        "{ let epoch = identityEpoch for id in portfolios.map(\\.id) { await waitForQueuedWrites(in: id) } "
        "guard epoch == identityEpoch else { return } "
        "_ = await takeOffWatchlist(ticker.uppercased(), assetType: assetType, epoch: epoch) }")
    leave = _block(store, _header(store, "private func takeOffWatchlist("))
    assert leave.count("apiClient.request(") == 1
    failed = _block(leave, "} catch")
    assert "portfolios" not in failed and "confirmedItems" not in failed and "return nil" in failed
    _order(failed, "let wasHeld = !groups(holding: symbol).isEmpty", "await loadPortfolios()",
           "guard epoch == identityEpoch else { return nil }",
           "guard wasHeld, groups(holding: symbol).isEmpty else { reportPlacementFailure(error,")
    before = leave[:leave.index("} catch")]
    assert "portfolios" not in before and "confirmedItems" not in before, "an amount goes before the server said yes"
    assert "removeTickerFromAllPortfolios" not in store + s["tracking"], "a request per portfolio is back"


def a_lost_answer_is_looked_up_first(s: Dict[str, str]) -> None:
    """Asked of the portfolio, never of the chips: they stop at thirty tickers, and are only "Market"
    while the database is down. Then a refused removal passed for done, over an empty list."""
    updates = s["updates"]
    assert _block(updates, "private func activeTickers() async -> [String]?") == (
        "{ guard await PortfolioStore.shared.loadPortfolios() else { return nil } "
        "return PortfolioStore.shared.activePortfolio?.tickers }")
    for method, asked, kept, announced in (
            ("func addTicker(",
             "let saved = await activeTickers()?.contains(stored) == true if saved { await loadTabs() }",
             # "Already in your watchlist" is still said when no chip shows the ticker.
             "saved, OnboardingViewModel.mayHaveLanded(error) || filterTabs.contains(where: { $0.scope == stored })",
             "ticker: stored,"),
            # A removal leaves every portfolio: a row that only another one holds went without a word.
            ("func removeTicker(",
             "let read = await PortfolioStore.shared.loadPortfolios() let gone = read && "
             "!PortfolioStore.shared.portfolios.contains { $0.tickers.contains(ticker) }", "gone",
             "ticker: ticker,")):
        body = _block(updates, _header(updates, method))
        failed = _block(body, "} catch")
        _order(failed, asked, "guard generation == identityGeneration else { return }",
               f"guard {kept} else {{ AppActions.shared.reportMutationFailure(error,", "return }")
        assert failed.count("loadTabs()") == asked.count("loadTabs()"), "a failure takes the list away"
        # What the portfolio confirms goes on like a success: the other tabs hear of it.
        after = body[body.index(failed) + len(failed):]
        _order(after, f"PortfolioStore.announceWatchlistChange( {announced}", "await loadTabs()")
        assert body.index("let generation = identityGeneration") < body.index("apiClient.request(")
    assert 'let stored = wireClass == "crypto" ? CryptoSymbol.pair(ticker) : ticker' in updates


# ══ A1 — an account the server no longer has ══════════════════════════════════════════════════

_GONE = 'if let apiError = error as? APIError, case .authError(code: "AUTH_ACCOUNT_NOT_FOUND", message: _) = apiError'


def a_deleted_account_is_let_go(s: Dict[str, str]) -> None:
    confirm = s["confirm"]
    # Before the text: "Please sign in again" can never work for it.
    _order(confirm, "let appError = AppError.from(error)", _GONE + " { accountIsGone = true return nil }",
           "errorMessage = appError.message return nil")
    assert "let account: String?" in confirm, "whose account it was, is not known"
    page = s["confirm page"]
    assert _block(page, ".onChange(of: viewModel.accountIsGone)") == (
        "{ _, isGone in guard isGone else { return } onAccountGone(viewModel.account) dismiss() }")
    # The deletion itself, answered the same way: an earlier one went through.
    lost = _block(s["settings"], "private static func mayStillHaveDeleted(_ error: Error) -> Bool")
    assert lost.startswith("{ " + _GONE + " { return true } switch AppError.from(error) {"), lost


# ══ H1 — Congress and the insiders' share ═════════════════════════════════════════════════════

def the_older_trades_stand_under_a_line(s: Dict[str, str]) -> None:
    rows = _block(s["trades"], "private func congressRows(_ activities: [CongressActivity]) -> some View")
    _order(rows, "let firstOlder = activities.first(where: summary.isOlder)?.id",
           "ForEach(activities) { activity in if activity.id == firstOlder { "
           'Text("Older trades, not in the totals")', "} CongressActivityRow(activity: activity) }")
    assert s["trades"].count("congressRows(displayedActivities)") == 2, "the long list and the short one"
    assert s["trades"].count("CongressActivityRow(activity:") == 1, "rows without the line"
    card = _block(s["holders"], "struct CongressActivitySummary")
    assert "windowStart.map { activity.date < $0 } ?? false" in card
    for amount in ("totalBuysInMillions", "totalSellsInMillions", "net"):
        assert f"SmartMoneyFlowSummary.formatMagnitude({amount}, unit: .dollars)" in card, amount
    assert "String(format:" not in card, "the card rounds in its own way again: $431K beside $432K"
    order = _block(s["holders"], "func sortedActivities(by option: RecentActivitiesSortOption) -> [CongressActivity]")
    _order(order, "let aIsOlder = summary.isOlder(a) guard aIsOlder == summary.isOlder(b) else { return !aIsOlder }",
           "switch option {")


def the_answer_says_what_is_not_known(s: Dict[str, str]) -> None:
    """The keys the server sends, read as optional: an older server has neither."""
    split = _block(s["answers"], "struct ShareholderBreakdownDTO: nonisolated Codable")
    for part in ("let insidersUnknown: Bool?", 'case insidersUnknown = "insiders_unknown"',
                 "insidersUnknown: insidersUnknown ?? false,"):
        assert part in split, part
    total = _block(s["answers"], "struct CongressActivitySummaryDTO: nonisolated Codable")
    for part in ("let windowStart: String?", 'case windowStart = "window_start"',
                 "windowStart: windowStart.flatMap { HoldersISODateFormatter.shared.date(from: $0) },"):
        assert part in total, part
    assert "insiders_unknown" in holders.ShareholderBreakdownSchema.model_fields
    assert "window_start" in holders.CongressActivitySummarySchema.model_fields


def the_short_interest_dates_stand_under_their_bars(s: Dict[str, str]) -> None:
    chart = _block(s["signals"], "private struct ShortInterestTrendChart: View")
    axis = _block(chart, ".chartXAxis")
    assert "anchor" not in axis and "AxisValueLabel" in axis and ".foregroundColor(.clear)" in axis, (
        f"Charts puts the dates again, or the row has no height: {axis}")
    assert ("if let plot = proxy.plotFrame { dateRow(ticks: xTickIdx, proxy: proxy, plot: geo[plot], size: geo.size) }"
            in _block(chart, ".chartOverlay"))
    row = _block(chart, "private func dateRow(")
    assert "let x = proxy.position(forX: i) { Text(Self.mmYY.string(from: points[i].date))" in row, (
        "not the place of this date's own bar")
    assert (".fixedSize() .position(x: max(half, min(plot.minX + x, size.width - half)), "
            "y: (plot.maxY + size.height) / 2)" in row)


# ══ E2 — a company's name ══════════════════════════════════════════════════════════════════════

def no_name_ends_in_a_dash(s: Dict[str, str]) -> None:
    assert ('private static let orphanConnectors: Set<String> = ["de", "of", "and", "&", "-", "–", "—"]'
            in s["names"])


# ══ C1, H3 — the menus, and small stakes ══════════════════════════════════════════════════════

#: How a menu starts: the layer comes first, so the rows above it keep their taps.
_LAYER = "{ ZStack(alignment: .topLeading) { MenuScrim(onDismiss: %s) "
_HELD = ".accessibilityAddTraits(.isModal) .accessibilityAction(.escape, %s)"


def a_tap_beside_a_menu_or_another_tab_closes_it(s: Dict[str, str]) -> None:
    layer = _block(s["menu scrim"], "struct MenuScrim: View")
    assert "@Environment(\\.isActiveTab) private var isActiveTab" in layer
    assert _block(layer, "var body: some View") == (
        "{ Color.black.opacity(0.001) .frame(maxWidth: .infinity, maxHeight: .infinity) "
        ".contentShape(Rectangle()) .onTapGesture(perform: onDismiss) .accessibilityHidden(true) "
        ".onChange(of: isActiveTab) { onDismiss() } }")


def an_open_menu_reaches_its_page(s: Dict[str, str]) -> None:
    # A closed menu sends nil, and it must not wipe out the open one beside it.
    for where, key in (("chart menu", "ChartIntervalMenuKey"), ("tracking menus", "PortfolioHeaderMenuKey"),
                       ("reports list", "ReportSortMenuKey")):
        assert _block(s[where], "struct %s: PreferenceKey" % key).endswith("{ value = value ?? nextValue() } }"), key


def the_charts_menu_closes_wherever_you_tap(s: Dict[str, str]) -> None:
    for page in _VIEWS:
        assert s[page].count("TickerChartView(") == 1
        # On the page's root, beside the star's popup: above the header, the tabs and the AI bar.
        assert s[page].count("onToggle: viewModel.setPortfolio ) .chartIntervalMenu() .navigationBarHidden(true)") == 1, (
            f"{page}: its chart's menu is drawn nowhere")
        assert s[page].count(".chartIntervalMenu()") == 1, f"{page}: its chart's menu is drawn twice"
    chart = _block(s["chart"], "struct TickerChartView: View")
    assert "chartIntervalMenu()" not in chart, "the chart draws its menu itself again"
    assert chart.count("Button { showIntervalMenu.toggle() } label: {") == 1
    assert _block(chart, ".anchorPreference(key: ChartIntervalMenuKey.self, value: .bounds)") == (
        "{ chip in guard showIntervalMenu else { return nil } return ChartIntervalMenu( chip: chip, "
        "intervals: assetContext.allowedIntervals(for: selectedRange), selected: chartSettings.selectedInterval, "
        "onPick: pickInterval, onDismiss: { showIntervalMenu = false } ) }")
    assert _block(chart, "private func pickInterval(_ interval: ChartInterval)").endswith("showIntervalMenu = false }")
    assert ("overlayPreferenceValue(ChartIntervalMenuKey.self) { menu in if let menu { GeometryReader { proxy in "
            "ChartIntervalMenuPanel(menu: menu, chip: proxy[menu.chip], containerSize: proxy.size) } "
            in _block(s["chart menu"], "func chartIntervalMenu() -> some View"))
    panel = _block(s["chart menu"], "private struct ChartIntervalMenuPanel: View")
    _order(panel, _LAYER % "menu.onDismiss",
           "PortfolioMenuRow(title: interval.displayName, isChecked: interval == menu.selected) { menu.onPick(interval) }",
           _HELD % "menu.onDismiss" + " .offset(x: xOffset, y: yOffset)")


def trackings_menus_close_wherever_you_tap(s: Dict[str, str]) -> None:
    body = _block(_block(s["tracking root"], "struct TrackingContentViewWithBinding: View"), "var body: some View")
    root = _block(body, "NavigationStack { ZStack")
    _order(root, "TrackingHeader(", "AssetsTabContent(viewModel: viewModel)")
    assert body.startswith("{ NavigationStack { ZStack " + root + " .portfolioHeaderMenu(viewModel: viewModel) "), (
        "the menus are not drawn over the page's header")
    bar = _block(s["tracking menus"], "struct PortfolioHeaderBar: View")
    for menu in ("portfolio", "options"):
        assert bar.count("toggle(.%s)" % menu) == 1
        assert (".anchorPreference(key: PortfolioHeaderMenuKey.self, value: .bounds) { open(.%s, under: $0) }" % menu
                in bar)
    assert _block(bar, "under button: Anchor<CGRect>) -> PortfolioHeaderOpenMenu?") == (
        "{ guard activeMenu == menu else { return nil } return PortfolioHeaderOpenMenu("
        "menu: menu, button: button, onDismiss: { activeMenu = nil }) }")
    assert ("overlayPreferenceValue(PortfolioHeaderMenuKey.self) { open in if let open { GeometryReader { proxy in "
            "PortfolioHeaderMenuPanel( viewModel: viewModel, menu: open.menu, button: proxy[open.button], "
            "containerWidth: proxy.size.width, onDismiss: open.onDismiss ) } "
            in _block(s["tracking menus"], "func portfolioHeaderMenu(viewModel: TrackingViewModel) -> some View"))
    panel = _block(s["tracking menus"], "private struct PortfolioHeaderMenuPanel: View")
    _order(panel, _LAYER % "onDismiss",
           _HELD % "onDismiss" + " .offset(x: xOffset, y: button.maxY + AppSpacing.xs)")
    # Every row does its work and closes the menu.
    assert panel.count("PortfolioMenuRow(") == panel.count("onDismiss() }") == 7


def the_reports_sort_menu_closes_wherever_you_tap(s: Dict[str, str]) -> None:
    body = _block(_block(s["content"], "struct ResearchViewWithBinding: View"), "var body: some View")
    root = _block(body, "ZStack(alignment: .bottom)")
    _order(root, "ResearchHeader(", "reportsTabContent", "CustomTabBar(")
    assert body.startswith("{ ZStack(alignment: .bottom) " + root + " .reportSortMenu() "), (
        "the menu is not drawn over the page's header and tab bar")
    section = _block(s["reports list"], "struct ReportsListSection: View")
    assert section.count("Button { showSortMenu = true } label: { sortCapsule }") == 1, "nothing opens the menu"
    assert _block(section, ".anchorPreference(key: ReportSortMenuKey.self, value: .topLeading)") == (
        "{ corner in guard showSortMenu else { return nil } return ReportSortMenu( corner: corner, "
        "selected: sortOption, onPick: { sortOption = $0; showSortMenu = false }, "
        "onDismiss: { showSortMenu = false } ) }")
    assert ("overlayPreferenceValue(ReportSortMenuKey.self) { menu in if let menu { GeometryReader { page in "
            "ReportSortMenuPanel(menu: menu, corner: page[menu.corner]) } } }"
            in _block(s["reports list"], "func reportSortMenu() -> some View"))
    panel = _block(s["reports list"], "private struct ReportSortMenuPanel: View")
    _order(panel, _LAYER % "menu.onDismiss", "menu.onPick(option)", "menu.selected == option ? 1 : 0",
           _HELD % "menu.onDismiss" + " .offset(x: corner.x, y: corner.y + 34)")


def a_small_stake_is_not_nothing(s: Dict[str, str]) -> None:
    for header, amount in (("struct TopInstitution: Identifiable", "valueInBillions * 1_000_000_000"),
                           ("struct TopInsider: Identifiable", "valueInMillions * 1_000_000")):
        assert _block(_block(s["holders"], header), "var formattedValue: String") == (
            "{ SignalDollarFormat.compact(%s) }" % amount), header
    row = _block(s["holders"], "struct InstitutionalActivity: Identifiable")
    assert _block(row, "var formattedTotalHeld: String") == (
        '{ "Held: \\(Self.dollars(totalHeldInBillions * 1_000_000_000))" }')
    assert _block(row, "var formattedChange: String").endswith("return sign + Self.dollars(amount * 1_000_000) }")
    assert ('"What the shares are worth: for institutions at the end of the last reported quarter, '
            'for insiders at the current price."' in s["top owners"])


_GUARDS = [the_levels_move_with_the_gauge, details_asks_again_behind_what_is_shown,
           a_stocks_gauge_and_levels_are_dropped_together, a_lost_answer_is_looked_up_first,
           coming_back_to_the_list_asks_for_it,
           the_list_is_searched_like_the_chats, a_sheet_tells_what_it_could_not_save,
           a_ticker_its_portfolio_did_not_take_is_told, leaving_every_portfolio_is_one_request,
           a_deleted_account_is_let_go, the_older_trades_stand_under_a_line, the_answer_says_what_is_not_known,
           the_short_interest_dates_stand_under_their_bars, no_name_ends_in_a_dash,
           a_tap_beside_a_menu_or_another_tab_closes_it, an_open_menu_reaches_its_page,
           the_charts_menu_closes_wherever_you_tap, trackings_menus_close_wherever_you_tap,
           the_reports_sort_menu_closes_wherever_you_tap, a_small_stake_is_not_nothing]


@pytest.mark.parametrize("guard", _GUARDS, ids=lambda g: g.__name__)
def test_the_app(guard: Callable[[Dict[str, str]], None]) -> None:
    guard(_SOURCES)


def test_no_other_page_draws_this_chart() -> None:
    draws = {str(path.relative_to(_IOS)) for path in _IOS.rglob("*.swift")
             if "TickerChartView(" in _code(path.read_text(encoding="utf-8"))}
    assert draws == {*_VIEWS.values(), FILES["chart"]}, "a new page with this chart needs `.chartIntervalMenu()` too"


def test_no_other_menu_has_a_layer_of_its_own() -> None:
    # Reports had such a layer in `Color.clear`: its shape tells it, not its colour.
    layer = ".frame(maxWidth: .infinity, maxHeight: .infinity) .contentShape(Rectangle()) .onTapGesture"
    own = {path.name for path in _IOS.rglob("*.swift")
           if layer in (code := _code(path.read_text(encoding="utf-8"))) or "Color.black.opacity(0.001)" in code}
    # The chats' row menu stands in a cover, and its layer over all of it.
    assert own == {"MenuScrim.swift", "AIChatScreen.swift"}, "draw the menu on its page's root, with `MenuScrim`"


_CATCH_DETAIL = "                // An answer already held stays.\n"
_ASKS = "                            Task { await viewModel.retryTechnicalAnalysis(keepingHeld: true) }\n"
#: (guard, file, what stands there, what a mistake would make of it)
_MUTATIONS = [
    *((the_levels_move_with_the_gauge, name, _CATCH_DETAIL, "                self.technicalAnalysisDetailData = nil\n")
      for name in _PAGES),
    *((the_levels_move_with_the_gauge, name, "guard again || technicalAnalysisDetailData == nil,",
       "guard technicalAnalysisDetailData == nil,") for name in _PAGES),
    (the_levels_move_with_the_gauge, "Ticker",
     f"                        markLiveLanded(.technical)\n                        {_AGAIN}\n",
     "                        markLiveLanded(.technical)\n"),
    (the_levels_move_with_the_gauge, "Ticker",
     f"            markLiveLanded(.technical)\n            {_AGAIN}\n", "            markLiveLanded(.technical)\n"),
    *((the_levels_move_with_the_gauge, name, f"            {_AGAIN}\n", "") for name in ("Crypto", "Index", "Commodity")),
    *((details_asks_again_behind_what_is_shown, name, f"            {_KEEPS}\n", "") for name in _PAGES),
    *((details_asks_again_behind_what_is_shown, name, "        if !keepingHeld {\n", "        if true {\n") for name in _PAGES),
    *((details_asks_again_behind_what_is_shown, f"{name} page", "retryTechnicalAnalysis(keepingHeld: true)",
       "retryTechnicalAnalysis()") for name in _PAGES),
    (coming_back_to_the_list_asks_for_it, "content",
     "            if !viewModel.isDeletingReports { Task { await viewModel.loadIfStale() } }\n", ""),
    (coming_back_to_the_list_asks_for_it, "content", "            if !viewModel.isDeletingReports { Task",
     "            if true { Task"),
    (the_list_is_searched_like_the_chats, "research",
     "                    || TypedSearch.names(q, ticker: report.ticker, company: report.companyName)\n", ""),
    (the_list_is_searched_like_the_chats, "research", "let q = TypedSearch.key(reportSearchText",
     "let q = String(reportSearchText"),
    (a_sheet_tells_what_it_could_not_save, "updates page",
     "                .errorPresentationHost()\n                .environment(\\.appState, appState)\n", ""),
    (a_sheet_tells_what_it_could_not_save, "updates",
     '                AppActions.shared.reportMutationFailure(error, action: "add \\(ticker) to your watchlist")\n', ""),
    (a_sheet_tells_what_it_could_not_save, "updates",
     '                AppActions.shared.reportMutationFailure(error, action: "remove \\(ticker) from your watchlist")\n', ""),
    (a_stocks_gauge_and_levels_are_dropped_together, "Ticker",
     "        stockRepository.dropTechnicalAnalysis(ticker: tickerSymbol)\n", ""),
    (a_stocks_gauge_and_levels_are_dropped_together, "answers", '        cache["tech_detail_\\(ticker)"] = nil\n', ""),
    (a_stocks_gauge_and_levels_are_dropped_together, "answers", '        cache["technical_\\(ticker)"] = nil\n', ""),
    (a_lost_answer_is_looked_up_first, "updates", "let gone = read && !", "let gone = !"),
    (a_lost_answer_is_looked_up_first, "updates", "!PortfolioStore.shared.portfolios.contains { $0.tickers.contains(ticker) }",
     "PortfolioStore.shared.activePortfolio?.tickers.contains(ticker) != true"),
    (a_lost_answer_is_looked_up_first, "updates", "            if saved { await loadTabs() }\n", "            await loadTabs()\n"),
    (a_lost_answer_is_looked_up_first, "updates", "            let read = await PortfolioStore.shared.loadPortfolios()\n",
     "            await loadTabs()\n            let read = true\n"),
    (a_lost_answer_is_looked_up_first, "updates",
     "        guard await PortfolioStore.shared.loadPortfolios() else { return nil }\n        return PortfolioStore.shared.activePortfolio?.tickers\n",
     "        await PortfolioStore.shared.loadPortfolios()\n        return PortfolioStore.shared.activePortfolio?.tickers\n"),
    (a_lost_answer_is_looked_up_first, "updates", 'let stored = wireClass == "crypto" ? CryptoSymbol.pair(ticker) : ticker',
     "let stored = ticker"),
    (a_ticker_its_portfolio_did_not_take_is_told, "tracking", "                refusal = error\n", ""),
    (a_ticker_its_portfolio_did_not_take_is_told, "tracking", "if let refusal, let confirmed, !confirmed.contains(symbol) {",
     "if let refusal, portfolioStore.portfolios.contains(where: { $0.id == portfolioId && !$0.tickers.contains(symbol) }) {"),
    (a_ticker_its_portfolio_did_not_take_is_told, "store",
     "        return try await enqueueMembershipWrite(\n            portfolios[index].tickers, for: targetId, satisfied: { $0.contains(symbol) }\n",
     "        _ = try await enqueueMembershipWrite(\n            portfolios[index].tickers, for: targetId, satisfied: { $0.contains(symbol) }\n"),
    (a_ticker_its_portfolio_did_not_take_is_told, "updates", "if added.inActiveGroup == false {", "if false {"),
    (leaving_every_portfolio_is_one_request, "store",
     "        for id in portfolios.map(\\.id) { await waitForQueuedWrites(in: id) }\n", ""),
    (leaving_every_portfolio_is_one_request, "store",
     "        guard epoch == identityEpoch else { return }\n        _ = await takeOffWatchlist(",
     "        _ = await takeOffWatchlist("),
    (leaving_every_portfolio_is_one_request, "store",
     "        do {\n            // The class is declared so the server deletes",
     "        for index in portfolios.indices { portfolios[index].items.removeAll { $0.ticker == symbol } }\n"
     "        do {\n            // The class is declared so the server deletes"),
    (leaving_every_portfolio_is_one_request, "store",
     "            let wasHeld = !groups(holding: symbol).isEmpty\n            await loadPortfolios()\n",
     "            let wasHeld = !groups(holding: symbol).isEmpty\n"),
    (leaving_every_portfolio_is_one_request, "store", "guard wasHeld, groups(holding: symbol).isEmpty else {",
     "guard groups(holding: symbol).isEmpty else {"),
    (a_deleted_account_is_let_go, "confirm", "                accountIsGone = true\n", ""),
    (a_deleted_account_is_let_go, "confirm page", "            onAccountGone(viewModel.account)\n", ""),
    (a_deleted_account_is_let_go, "settings", " = apiError { return true }\n        switch", " = apiError { return false }\n        switch"),
    (the_older_trades_stand_under_a_line, "trades", "if activity.id == firstOlder {", "if false {"),
    (the_older_trades_stand_under_a_line, "holders", "else { return !aIsOlder }", "else { return aIsOlder }"),
    (the_older_trades_stand_under_a_line, "holders",
     "        return sign + SmartMoneyFlowSummary.formatMagnitude(net, unit: .dollars)\n",
     '        return sign + "$" + String(format: "%.0f", abs(net) * 1000) + "K"\n'),
    (the_answer_says_what_is_not_known, "answers", 'case insidersUnknown = "insiders_unknown"', "case insidersUnknown"),
    (the_answer_says_what_is_not_known, "answers", "insidersUnknown: insidersUnknown ?? false,", ""),
    (the_answer_says_what_is_not_known, "answers", 'case windowStart = "window_start"', "case windowStart"),
    (the_short_interest_dates_stand_under_their_bars, "signals",
     "                    dateRow(ticks: xTickIdx, proxy: proxy, plot: geo[plot], size: geo.size)\n", ""),
    (the_short_interest_dates_stand_under_their_bars, "signals", "min(plot.minX + x, size.width - half)",
     "min(x, size.width - half)"),
    (the_short_interest_dates_stand_under_their_bars, "signals",
     'AxisValueLabel { Text(verbatim: "00/00")', 'AxisValueLabel(anchor: .top) { Text(verbatim: "00/00")'),
    (no_name_ends_in_a_dash, "names", '"&", "-", "–", "—"]', '"&"]'),
    *((the_charts_menu_closes_wherever_you_tap, page, "        .chartIntervalMenu()\n", "") for page in _VIEWS),
    (the_charts_menu_closes_wherever_you_tap, "chart", "guard showIntervalMenu else { return nil }", ""),
    (the_charts_menu_closes_wherever_you_tap, "chart", "onDismiss: { showIntervalMenu = false }", "onDismiss: {}"),
    (the_charts_menu_closes_wherever_you_tap, "chart",
     "            chartSettings.selectedInterval = interval\n        }\n        showIntervalMenu = false\n",
     "            chartSettings.selectedInterval = interval\n        }\n"),
    (the_charts_menu_closes_wherever_you_tap, "chart menu", "            MenuScrim(onDismiss: menu.onDismiss)\n", ""),
    (the_charts_menu_closes_wherever_you_tap, "chart menu", "            .accessibilityAddTraits(.isModal)\n", ""),
    *((a_tap_beside_a_menu_or_another_tab_closes_it, "menu scrim", "            %s\n" % line, "")
      for line in (".frame(maxWidth: .infinity, maxHeight: .infinity)", ".contentShape(Rectangle())",
                   ".onTapGesture(perform: onDismiss)", ".onChange(of: isActiveTab) { onDismiss() }")),
    *((an_open_menu_reaches_its_page, where, "value = value ?? nextValue()", "value = nextValue()")
      for where in ("chart menu", "tracking menus", "reports list")),
    *((guard, where, line, "")
      for guard, where, line in (
          (the_charts_menu_closes_wherever_you_tap, "chart menu", "            .offset(x: xOffset, y: yOffset)\n"),
          (the_charts_menu_closes_wherever_you_tap, "chart menu", ", isChecked: interval == menu.selected"),
          (trackings_menus_close_wherever_you_tap, "tracking menus",
           "                .offset(x: xOffset, y: button.maxY + AppSpacing.xs)\n"),
          (the_reports_sort_menu_closes_wherever_you_tap, "reports list",
           "            .offset(x: corner.x, y: corner.y + 34)"))),
    (the_charts_menu_closes_wherever_you_tap, "chart", "showIntervalMenu.toggle()", "showSettingsSheet = true"),
    (the_charts_menu_closes_wherever_you_tap, "chart", "        .sheet(isPresented: $showSettingsSheet) {\n",
     "        .chartIntervalMenu()\n        .sheet(isPresented: $showSettingsSheet) {\n"),
    (trackings_menus_close_wherever_you_tap, "tracking root",
     "            .portfolioHeaderMenu(viewModel: viewModel)\n", ""),
    (trackings_menus_close_wherever_you_tap, "tracking menus", "guard activeMenu == menu else { return nil }", ""),
    (trackings_menus_close_wherever_you_tap, "tracking menus", "onDismiss: { activeMenu = nil })", "onDismiss: {})"),
    (trackings_menus_close_wherever_you_tap, "tracking menus", "{ open(.options, under: $0) }",
     "{ open(.portfolio, under: $0) }"),
    (trackings_menus_close_wherever_you_tap, "tracking menus", "            MenuScrim(onDismiss: onDismiss)\n", ""),
    (trackings_menus_close_wherever_you_tap, "tracking menus",
     "                    viewModel.selectSortOption(option)\n                    onDismiss()\n",
     "                    viewModel.selectSortOption(option)\n"),
    (the_reports_sort_menu_closes_wherever_you_tap, "content", "        .reportSortMenu()\n", ""),
    (the_reports_sort_menu_closes_wherever_you_tap, "reports list", "guard showSortMenu else { return nil }", ""),
    (the_reports_sort_menu_closes_wherever_you_tap, "reports list", "                showSortMenu = true\n", ""),
    (the_reports_sort_menu_closes_wherever_you_tap, "reports list", "onDismiss: { showSortMenu = false }",
     "onDismiss: {}"),
    (the_reports_sort_menu_closes_wherever_you_tap, "reports list", "sortOption = $0; showSortMenu = false",
     "sortOption = $0"),
    (the_reports_sort_menu_closes_wherever_you_tap, "reports list",
     "            MenuScrim(onDismiss: menu.onDismiss)\n", ""),
    (a_small_stake_is_not_nothing, "holders", "SignalDollarFormat.compact(valueInBillions * 1_000_000_000)",
     'String(format: "$%.0fM", valueInBillions * 1000)'),
    (a_small_stake_is_not_nothing, "holders", "SignalDollarFormat.compact(valueInMillions * 1_000_000)",
     'String(format: "$%.1fM", valueInMillions)'),
    (a_small_stake_is_not_nothing, "holders", "\\(Self.dollars(totalHeldInBillions * 1_000_000_000))",
     '$\\(String(format: "%.0f", totalHeldInBillions * 1000))M'),
    (a_small_stake_is_not_nothing, "holders", "return sign + Self.dollars(amount * 1_000_000)",
     'return "\\(sign)$\\(String(format: "%.2f", amount))M"'),
    (a_small_stake_is_not_nothing, "top owners", "for institutions at the end of the last reported quarter, for insiders "
     "at the current price", "based on current stock price"),
]


@pytest.mark.parametrize("guard, key, old, new", _MUTATIONS, ids=lambda v: getattr(v, "__name__", None))
def test_each_mistake_is_noticed(guard: Callable, key: str, old: str, new: str) -> None:
    raw = _RAW[key]
    assert raw.count(old) == 1, f"`{old.strip()[:90]}` is in {FILES.get(key, key)} {raw.count(old)}x: re-derive this mistake"
    with pytest.raises((AssertionError, ValueError)):
        guard({**_SOURCES, key: _code(raw.replace(old, new))})


def test_each_guard_has_a_mistake() -> None:
    assert {guard for guard, *_ in _MUTATIONS} == set(_GUARDS)
