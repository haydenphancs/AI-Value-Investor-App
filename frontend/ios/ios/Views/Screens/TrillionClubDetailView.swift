//
//  TrillionClubDetailView.swift
//  ios
//
//  Screen: one Trillion-Dollar Club company's stakes, opened from its Home tile
//  (GET /home/trillion-club/{slug}). Redesigned 2026-12-18 to sit beside Emerging Frontiers
//  (owner: "combine A and B"): a header in the company's brand colour with its big logo, then for a 13F filer WITH A FILING ON FILE
//  "Value of its stock holdings", the holdings list, and "Private and other
//  stakes" on one scroll — no segments. Every other company (including a 13F filer whose first
//  filing has not been processed) gets its stakes grouped by what is known about them.
//
//  Every holding row shows the company's logo and opens its stock page; a stake opens the
//  stock page or, for a company with no U.S. ticker, the document it was disclosed in.
//
//  FREE vs PRO is decided on the SERVER (`redact_trillion_club_detail`): a Free caller receives
//  the top 3 holdings, the latest changes and every stake, plus a COUNT of what is withheld.
//  This screen draws those counts as blurred placeholder rows and — only when earlier quarters
//  were actually withheld (`locked_history_count` > 0) — a locked value card, both opening
//  `PaywallView(context: .trillionClub)`. It reloads the moment a purchase lands
//  (`appState.entitlementGeneration`), so the list unlocks in place instead of at the next
//  visit — pinned by backend/tests/test_ios_trillion_club_guards.py.
//
//  Home has no NavigationStack, so this screen is a cover and presents its OWN ticker cover
//  (like ThemeDetailView) rather than routing back through Home. Every cover it presents
//  injects BOTH `AppState` spellings: `TickerDetailView` reads `AppState.self`,
//  `WhaleProfileView` and `PaywallView` read `\.appState`, and a presentation inherits neither
//  for free.
//

import SwiftUI

/// "Open profile" on an investor-profile company → its whale profile.
private struct TrillionClubProfileTarget: Identifiable {
    let id = UUID()
    let whaleId: String
}

struct TrillionClubDetailView: View {
    @Environment(AppState.self) private var appState
    @Environment(\.dismiss) private var dismiss
    @Environment(\.colorScheme) private var colorScheme
    @StateObject private var viewModel: TrillionClubDetailViewModel

    /// Lists the reader opened past their first few rows, by title.
    @State private var openLists: Set<String> = []
    /// The list just folded: the screen scrolls back to its title, since the rows that vanish
    /// would otherwise leave the reader somewhere further down.
    @State private var foldedList: String?
    /// A tapped holding or stake with a U.S. ticker → the full TickerDetailView.
    @State private var selectedTicker: MarketTicker?
    @State private var profileTarget: TrillionClubProfileTarget?
    /// A tapped source → the in-app browser (never ejects to Safari).
    @State private var browserLink: BrowserLink?
    @State private var showPaywall = false
    @State private var showInfo = false
    /// Stable id for this screen's copy of the audio player.
    @State private var playerToken = UUID().uuidString
    @State private var isPastHero = false
    /// The status bar's height: the header draws under it, so the header must know it.
    @State private var topInset: CGFloat = 59

    /// A long filing (Alphabet lists dozens) opens on its largest positions.
    private static let holdingsLimit = 10
    private static let lockedRowsLimit = 5
    private static let sourcesLimit = 4
    private static let heroLogoSize: CGFloat = 116
    /// The floating buttons' row (8 + 44) and a gap, below the status bar.
    private static let floatingButtonsHeight: CGFloat = 58
    /// Scrolled this far, the header is leaving the top of the screen.
    private static let heroScrollLimit: CGFloat = 180

    init(slug: String) {
        _viewModel = StateObject(wrappedValue: TrillionClubDetailViewModel(slug: slug))
    }

    /// Previews: a view model that already holds a detail (or an error).
    init(viewModel: @autoclosure @escaping () -> TrillionClubDetailViewModel) {
        _viewModel = StateObject(wrappedValue: viewModel())
    }

    var body: some View {
        content
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .onGeometryChange(for: CGFloat.self) { $0.safeAreaInsets.top } action: { topInset = $0 }
            .background(AppColors.background.ignoresSafeArea())
            .overlay(alignment: .top) { statusBarBand }
            .overlay(alignment: .top) { floatingButtons }
            .navigationBarHidden(true)
            .backSwipe { dismiss() }
            // A cover hides the root's player, so this screen draws its own.
            .globalAudioOverlay(token: playerToken, showBottomMiniPlayer: true)
            .task { await viewModel.load() }
            // Unlock the moment a purchase lands. Keyed on `entitlementGeneration`, not
            // `user.tier` — the tier hydrates from its `.free` default on every cold launch,
            // which is not an unlock (same reasoning as HomeDashboardView / WhaleProfileView).
            .onChange(of: appState.entitlementGeneration) {
                guard appState.auth.status == .authenticated else { return }
                Task { await viewModel.load() }
            }
            .inAppBrowser(link: $browserLink)
            // `.others`: `otherMembers` is EVERY other member, carded or not, so it must never
            // sit under the no-card caption Home's list carries.
            .sheet(isPresented: $showInfo) {
                TrillionClubInfoSheet(members: .others(viewModel.detail?.otherMembers ?? []))
            }
            // A PLAN gate, so the plan sheet. The `\.appState` injection is REQUIRED — without
            // it PaywallView resolves that key's default `AppState()` and highlights the wrong
            // "current plan".
            .sheet(isPresented: $showPaywall) {
                PaywallView(context: .trillionClub)
                    .environment(\.appState, appState)
            }
            .fullScreenCover(item: $selectedTicker) { ticker in
                NavigationStack {
                    TickerDetailView(tickerSymbol: ticker.symbol)
                        .navigationBarHidden(true)
                }
                // A narration that fails here says so in a toast, which the root draws behind this cover.
                .errorPresentationHost()
                .environment(appState)
                .environment(\.appState, appState)
            }
            .fullScreenCover(item: $profileTarget) { target in
                NavigationStack {
                    WhaleProfileView(whaleId: target.whaleId)
                        .globalAudioOverlay(token: "\(playerToken)-profile",
                                            showBottomMiniPlayer: true, hidesNavigationBar: true)
                }
                // A refused Follow was drawn behind this cover.
                .errorPresentationHost()
                .environment(appState)
                .environment(\.appState, appState)
            }
    }

    // MARK: - Content states

    @ViewBuilder
    private var content: some View {
        if let detail = viewModel.detail {
            ScrollViewReader { proxy in
                ScrollView(showsIndicators: false) {
                    VStack(alignment: .leading, spacing: AppSpacing.xl) {
                        hero(detail)
                        sections(detail)
                            .padding(.horizontal, AppSpacing.lg)
                    }
                }
                .ignoresSafeArea(edges: .top)   // the brand colour bleeds under the status bar
                .onScrollGeometryChange(for: Bool.self) { $0.contentOffset.y > Self.heroScrollLimit } action: { _, past in
                    isPastHero = past
                }
                .onChange(of: foldedList) { _, list in
                    guard let list else { return }
                    // Below the floating buttons, not under them.
                    withAnimation { proxy.scrollTo(list, anchor: UnitPoint(x: 0, y: 0.16)) }
                    foldedList = nil
                }
            }
        } else if let error = viewModel.errorMessage, !viewModel.isLoading {
            errorState(error)
        } else {
            ProgressView()
                .tint(AppColors.primaryBlue)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    private func sections(_ detail: TrillionClubDetail) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.xl) {
            notes(detail.company)

            if detail.showsThirteenF {
                thirteenF(detail)
            } else {
                stakesOnly(detail)
            }

            sourcesSection(detail.sources)

            if detail.company.kind == .whaleLink, let whaleId = detail.company.whaleId {
                profileButton(whaleId: whaleId, name: detail.company.name)
            }

            footer
            Spacer().frame(height: 40)
        }
    }

    // MARK: - Hero

    /// The Home tile, opened: the company's brand colour with its logo large and tilted off the
    /// right edge (owner, 2026-12-18: "i pick A"). That logo is the only one, so none sits by the
    /// name. Logo and text are stacked in layout, never overlaid: at any text size or name
    /// length the header grows instead of running white text over a white logo.
    private func hero(_ detail: TrillionClubDetail) -> some View {
        let company = detail.company
        return VStack(alignment: .leading, spacing: AppSpacing.xs) {
            heroLogo(company)
                .padding(.top, topInset + Self.floatingButtonsHeight)
            if let symbol = company.detailSymbol {
                Button {
                    openTicker(symbol, name: company.name)
                } label: {
                    heroTitle(detail, opens: true)
                }
                .buttonStyle(.plain)
                .accessibilityHint("Opens \(company.name)'s stock page")
            } else {
                heroTitle(detail, opens: false)
            }
        }
        .padding([.horizontal, .bottom], AppSpacing.lg)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background {
            // The ink's contrast comes from this scrim, not from the colour behind it: over
            // white the 0.78 stop alone keeps white text above 11:1.
            ZStack {
                heroWash(ClubBrand.color(for: company.slug))
                LinearGradient(
                    colors: [.black.opacity(0.1), .black.opacity(0.4), .black.opacity(0.78)],
                    startPoint: .top, endPoint: .bottom
                )
            }
            .accessibilityHidden(true)
        }
        .overlay(alignment: .top) { statusBarFade }
        .clipped()
    }

    /// In light mode the clock is black, and so is most of the header: the page colour fades in
    /// behind the status bar. Dark mode's white clock needs nothing.
    @ViewBuilder
    private var statusBarFade: some View {
        if colorScheme == .light {
            LinearGradient(stops: [.init(color: AppColors.background.opacity(0.75), location: 0),
                                   .init(color: AppColors.background.opacity(0.6), location: 0.6),
                                   .init(color: AppColors.background.opacity(0), location: 1)],
                           startPoint: .top, endPoint: .bottom)
                .frame(height: topInset + AppSpacing.sm)
                .allowsHitTesting(false)
                .accessibilityHidden(true)
        }
    }

    /// Opens the stock page like the name does. Decorative to VoiceOver: the name says it.
    private func heroLogo(_ company: TrillionClubCompany) -> some View {
        Button {
            if let symbol = company.detailSymbol { openTicker(symbol, name: company.name) }
        } label: {
            ClubLogoTile(symbol: company.logoSymbol, monogram: company.monogram, size: Self.heroLogoSize)
        }
        .buttonStyle(.plain)
        .rotationEffect(.degrees(-8))
        .offset(x: AppSpacing.lg + 22)
        .frame(maxWidth: .infinity, alignment: .trailing)
        .accessibilityHidden(true)
    }

    /// The tile's gradient over black, so the header looks the same in light and dark mode.
    private func heroWash(_ brand: Color) -> some View {
        Color.black.overlay {
            LinearGradient(colors: [brand.opacity(0.75), brand.opacity(0.35)],
                           startPoint: .topLeading, endPoint: .bottomTrailing)
        }
    }

    private func heroTitle(_ detail: TrillionClubDetail, opens: Bool) -> some View {
        let company = detail.company
        let lines = [company.marketValueLine, detail.heroCountsLine].compactMap { $0 }
        return VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: AppSpacing.sm) {
                Text(company.name)
                    .font(AppTypography.titleLarge)
                    .foregroundColor(AppColors.textOnAccent)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityAddTraits(.isHeader)
                if opens {
                    Image(systemName: "chevron.right")
                        .font(AppTypography.iconSmall)
                        .foregroundColor(AppColors.textOnAccent)
                        .accessibilityHidden(true)
                }
            }
            ForEach(lines, id: \.self) { line in
                Text(line)
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textOnAccent.opacity(0.9))
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .multilineTextAlignment(.leading)
        .frame(maxWidth: .infinity, alignment: .leading)
        .contentShape(Rectangle())
    }

    /// Once the header has scrolled away, rows would run under the clock: the status bar takes
    /// the page colour instead. Zero height — only its background reaches into the safe area.
    @ViewBuilder
    private var statusBarBand: some View {
        if isPastHero {
            Color.clear
                .frame(height: 0)
                .background(AppColors.background, ignoresSafeAreaEdges: .top)
                .accessibilityHidden(true)
        }
    }

    private var floatingButtons: some View {
        HStack {
            Button { dismiss() } label: { floatingIcon("chevron.left") }
                .buttonStyle(.plain)
                .accessibilityLabel("Close")
            Spacer()
            Button { showInfo = true } label: { floatingIcon("info.circle") }
                .buttonStyle(.plain)
                .accessibilityLabel("About \(TrillionClubCopy.title)")
        }
        .padding(.horizontal, AppSpacing.lg)
        .padding(.top, AppSpacing.sm)
    }

    /// White on the 0.60 `mediaScrim`: 5.74:1 even over a white photo.
    private func floatingIcon(_ name: String) -> some View {
        Image(systemName: name)
            .font(AppTypography.iconSmall)
            .fontWeight(.semibold)
            .foregroundColor(AppColors.textOnAccent)
            .frame(width: 44, height: 44)
            .background(Circle().fill(AppColors.mediaScrim))
            .contentShape(Circle())
            .accessibilityHidden(true)
    }

    /// Why a company has no holdings list, and any notice about its filing.
    @ViewBuilder
    private func notes(_ company: TrillionClubCompany) -> some View {
        let lines = [company.explainer, company.noticeText].compactMap { $0 }
        if !lines.isEmpty {
            VStack(alignment: .leading, spacing: AppSpacing.xs) {
                ForEach(lines, id: \.self) { line in
                    Text(line)
                        .font(AppTypography.bodySmall)
                        .foregroundColor(AppColors.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }

    // MARK: - A company with a 13F on file

    @ViewBuilder
    private func thirteenF(_ detail: TrillionClubDetail) -> some View {
        // A lock only over something: with no earlier quarter withheld a Free caller sees no
        // card, exactly like a Pro caller with one quarter on file — never a pitch for nothing.
        if detail.showsHistoryLock || !detail.valuePoints.isEmpty {
            ClubValueHistoryCard(points: detail.valuePoints, isLocked: detail.showsHistoryLock) {
                showPaywall = true
            }
        }
        holdingsSection(detail)
        stakesSection("Private and other stakes", detail.otherStakes, limit: 4)
    }

    private func holdingsSection(_ detail: TrillionClubDetail) -> some View {
        let list = "holdings"
        let all = detail.holdings
        let shown = openLists.contains(list) ? all : Array(all.prefix(Self.holdingsLimit))
        let folds = all.count > Self.holdingsLimit
        return VStack(alignment: .leading, spacing: AppSpacing.md) {
            VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                sectionTitle(detail.holdingsTitle)
                    .id(list)
                // A 13F is a quarter-end snapshot, weeks old by the time it is filed.
                if let asOf = detail.company.holdingsAsOfLine {
                    Text(asOf)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            if all.isEmpty && detail.lockedHoldingsText == nil {
                emptyText("No U.S.-listed holdings on this filing.")
            } else {
                listCard {
                    ForEach(Array(shown.enumerated()), id: \.element.id) { pair in
                        positionRow(pair.element)
                        if pair.offset < shown.count - 1 || folds || detail.lockedHoldingsText != nil {
                            rowDivider
                        }
                    }
                    if folds {
                        foldRow("See all \(all.count) holdings", list: list)
                    }
                    if let locked = detail.lockedHoldingsText {
                        lockedHoldingsRow(locked, count: detail.lockedHoldingsCount)
                    }
                }
            }
            // A holding that left the filing has no row to carry a tag, so it is named here.
            if let gone = detail.noLongerReportedText {
                Text(gone)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    @ViewBuilder
    private func positionRow(_ position: ClubPosition) -> some View {
        if let symbol = position.symbol {
            Button {
                openTicker(symbol, name: position.name)
            } label: {
                ClubHoldingRow(position: position)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(position.accessibilityText)
            .accessibilityHint("Opens \(symbol)")
        } else {
            ClubHoldingRow(position: position)
        }
    }

    /// Blurred stand-ins, so the list reads as longer than what is shown (like Emerging
    /// Frontiers). Drawn from the COUNT alone: no withheld holding ever reached this device.
    private func lockedHoldingsRow(_ text: String, count: Int) -> some View {
        let rows = min(count, Self.lockedRowsLimit)
        return Button {
            showPaywall = true
        } label: {
            VStack(spacing: 0) {
                ForEach(0..<rows, id: \.self) { index in
                    ClubHoldingRow(position: .lockedPlaceholder(index), isLocked: true)
                    if index < rows - 1 { rowDivider }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .overlay {
                Label(text, systemImage: "lock.fill")
                    .font(AppTypography.labelEmphasis)
                    .foregroundColor(AppColors.textOnAccent)
                    .padding(.horizontal, AppSpacing.md)
                    .padding(.vertical, AppSpacing.sm)
                    .background(Capsule().fill(AppColors.primaryFill))
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(text), locked")
        .accessibilityHint(TrillionClubCopy.lockedHoldingsHint)
    }

    // MARK: - A company with no 13F list

    @ViewBuilder
    private func stakesOnly(_ detail: TrillionClubDetail) -> some View {
        if detail.stakes.isEmpty {
            emptyText("No disclosed stakes on file yet.")
        }
        if let largest = detail.largestDisclosedStake {
            stakesSection("Largest amount it disclosed", [largest], limit: 1)
        }
        ForEach(detail.stakeGroups) { group in
            stakesSection(group.title, group.stakes, limit: 6)
        }
    }

    // MARK: - Stakes

    @ViewBuilder
    private func stakesSection(_ title: String, _ stakes: [ClubStake], limit: Int) -> some View {
        if !stakes.isEmpty {
            // Hiding one row behind a button saves nothing, so a list one over its limit opens.
            let folds = stakes.count > limit + 1
            let shown = !folds || openLists.contains(title) ? stakes : Array(stakes.prefix(limit))
            VStack(alignment: .leading, spacing: AppSpacing.md) {
                sectionTitle(title)
                    .id(title)
                listCard {
                    ForEach(Array(shown.enumerated()), id: \.element.id) { pair in
                        stakeRow(pair.element)
                        if pair.offset < shown.count - 1 || folds {
                            rowDivider
                        }
                    }
                    if folds {
                        foldRow("See all \(stakes.count) stakes", list: title)
                    }
                }
            }
        }
    }

    private func stakeRow(_ stake: ClubStake) -> some View {
        ClubStakeRow(
            stake: stake,
            onOpenTicker: { openTicker($0, name: stake.investeeName) },
            onOpenSource: { openExternal($0, into: &browserLink, action: "open that source") }
        )
    }

    // MARK: - Sources

    /// The documents behind the figures above: names and dates only.
    @ViewBuilder
    private func sourcesSection(_ sources: [ClubSource]) -> some View {
        if !sources.isEmpty {
            let list = "sources"
            let folds = sources.count > Self.sourcesLimit + 1
            let shown = !folds || openLists.contains(list) ? sources : Array(sources.prefix(Self.sourcesLimit))
            VStack(alignment: .leading, spacing: AppSpacing.md) {
                sectionTitle("Sources")
                    .id(list)
                listCard {
                    ForEach(shown) { source in
                        ClubSourceRow(source: source) {
                            openExternal($0, into: &browserLink, action: "open that source")
                        }
                    }
                    if folds {
                        foldRow("See all \(sources.count) sources", list: list)
                    }
                }
            }
        }
    }

    // MARK: - Pieces

    private func sectionTitle(_ title: String) -> some View {
        Text(title)
            .font(AppTypography.heading)
            .foregroundColor(AppColors.textPrimary)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityAddTraits(.isHeader)
    }

    /// The last row of a long list: opens it, and folds it back once open.
    private func foldRow(_ openTitle: String, list: String) -> some View {
        let isOpen = openLists.contains(list)
        return Button {
            if isOpen {
                openLists.remove(list)
                foldedList = list
            } else {
                openLists.insert(list)
            }
        } label: {
            HStack {
                Text(isOpen ? "Show less" : openTitle)
                    .font(AppTypography.labelEmphasis)
                Spacer(minLength: AppSpacing.sm)
                Image(systemName: isOpen ? "chevron.up" : "chevron.down")
                    .font(AppTypography.iconXS)
                    .accessibilityHidden(true)
            }
            .foregroundColor(AppColors.primaryBlue)
            .padding(.horizontal, AppSpacing.md)
            .frame(maxWidth: .infinity, minHeight: 48)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    /// Starts under the text, past the logo.
    private var rowDivider: some View {
        Divider()
            .overlay(AppColors.divider)
            .padding(.leading, AppSpacing.md + ClubHoldingRow.logoSize + AppSpacing.md)
    }

    private func profileButton(whaleId: String, name: String) -> some View {
        Button {
            profileTarget = TrillionClubProfileTarget(whaleId: whaleId)
        } label: {
            Label(TrillionClubCopy.openProfile, systemImage: "person.crop.circle")
                .font(AppTypography.labelEmphasis)
                .foregroundColor(AppColors.primaryBlue)
                .frame(maxWidth: .infinity, minHeight: 44)
                // Opaque. The 8% `primaryBlue` tint this replaced measured 4.63:1 only on a
                // white card; this button sits on the PAGE, where it was 4.26 in light
                // (test_ios_theme_parity §6c).
                .background(Capsule().fill(AppColors.cardBackgroundLight))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityHint("Opens \(name)'s investor profile")
    }

    /// Rows bring their own insets, so a row's tap area reaches the card's edges.
    private func listCard<Content: View>(@ViewBuilder _ content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            content()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .cardSurface(cornerRadius: AppCornerRadius.large)
    }

    private func emptyText(_ text: String) -> some View {
        Text(text)
            .font(AppTypography.bodySmall)
            .foregroundColor(AppColors.textSecondary)
            .frame(maxWidth: .infinity, alignment: .leading)
            .fixedSize(horizontal: false, vertical: true)
    }

    /// The app-wide disclaimer alone (owner, 2026-12-18); the "not a recommendation" sentence
    /// is in this screen's ⓘ sheet.
    private var footer: some View {
        InlineDisclaimerNotice()
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func errorState(_ message: String) -> some View {
        VStack(spacing: AppSpacing.md) {
            Image(systemName: "wifi.exclamationmark")
                .font(AppTypography.iconDisplay)
                .foregroundColor(AppColors.textMuted)
                .accessibilityHidden(true)
            Text(message)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.center)
            Button("Retry") { Task { await viewModel.load() } }
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.primaryBlue)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(AppSpacing.xl)
    }

    private func openTicker(_ symbol: String, name: String) {
        selectedTicker = MarketTicker(name: name, symbol: symbol, type: .stock,
                                      price: 0, changePercent: 0, sparklineData: [])
    }
}

#Preview("Free — NVIDIA") {
    NavigationStack {
        TrillionClubDetailView(viewModel: TrillionClubDetailViewModel.mockLocked)
    }
    .environment(AppState())
}

#Preview("Error") {
    NavigationStack {
        TrillionClubDetailView(viewModel: TrillionClubDetailViewModel.mockError)
    }
    .environment(AppState())
}
