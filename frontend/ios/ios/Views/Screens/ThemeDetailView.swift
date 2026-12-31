//
//  ThemeDetailView.swift
//  ios
//
//  Screen: the Emerging Frontiers theme drill-down, opened by tapping a theme
//  card on Home. A hero image with the theme title + subtitle overlaid, then a
//  "Companies" list of the theme's constituents (logo + name + ticker + current
//  price + green/red daily change), each tappable → the stock's TickerDetailView.
//  All content is server-driven (GET /home/themes/{slug}).
//
//  FREE vs PRO is decided on the SERVER (`theme_detail_redaction.py`, 2026-10-04): a Free
//  caller receives the theme's first companies plus a COUNT of the rest. This screen draws
//  one blurred stand-in row per withheld company — the list keeps its real length — and
//  every one of them opens `PaywallView(context: .themeCompanies)`. It reloads the moment a
//  purchase lands (`appState.entitlementGeneration`), so the list unlocks in place.
//
//  INSTANT OPEN (owner, 2026-12-21: "it took around 2 second to open ... make it feel
//  instantly"). The page used to be a bare spinner until its JSON arrived, then an AsyncImage
//  fetched the 1290×1080 hero on top of that. Now the tapped Home card hands over a
//  `ThemeDetailSeed` — its title, subtitle, colour and its ALREADY DECODED 720 px photo — so the
//  hero paints at frame 0 in the very layout the loaded page uses, with `ThemeDetailSkeleton`
//  below it; the full-size photo is decoded in the background (`DownsampledImageLoader`) and
//  swapped in without a gradient flash. The seed is the HERO only: companies, numbers and the
//  plan gate always come from this page's own load.
//

import SwiftUI

struct ThemeDetailView: View {
    @Environment(AppState.self) private var appState
    @StateObject private var viewModel: ThemeDetailViewModel
    @Environment(\.dismiss) private var dismiss

    /// A tapped company row → the full TickerDetailView (same router as Home).
    @State private var selectedTicker: MarketTicker?
    /// A tapped news headline → the in-app browser (never ejects to Safari).
    @State private var browserLink: BrowserLink?
    @State private var showMethodology = false
    /// Stable id for this screen's copy of the audio player.
    @State private var playerToken = UUID().uuidString
    /// A tapped blurred row (or a withheld change) → the plan sheet.
    @State private var showPaywall = false
    /// The hero's title has reached the back button: the button gets a bar of its own, so it
    /// never sits on the title, the subtitle or the cards passing under it.
    @State private var isPastTitle = false
    /// The title and subtitle as laid out, padding included (they wrap at large text sizes).
    @State private var heroTextHeight: CGFloat = 0
    /// The status bar's height: the hero draws under it.
    @State private var topInset: CGFloat = 59

    /// A pull-to-refresh is running. The system spinner sits under the Dynamic Island here,
    /// because the scroll view starts at the top of the screen, so this screen draws its own.
    @State private var isPulling = false

    /// The hero photo on screen and the address it was decoded from: the tapped card's 720 px
    /// bitmap at frame 0, then the full-size one. Drawn only while that address is still the
    /// hero's (`heroBackground`), so a live page with another picture never shows the card's.
    @State private var heroBitmap: UIImage? = nil
    @State private var heroBitmapURL: String? = nil
    /// This screen's own loader for the full-size photo, released with the screen. The shared
    /// one keeps every bitmap it decodes for the session — right for the Home cards' 720 px
    /// copies, but a full-size hero is ~5.6 MB decoded, and every theme opened would stay pinned.
    @State private var heroLoader = DownsampledImageLoader()

    private static let heroHeight: CGFloat = 300
    /// The back button's row: 8 above, 36, 8 below.
    private static let topBarHeight: CGFloat = 52
    /// The heroes are 1290 px wide: decoded at their own size, never upscaled (the card's copy
    /// is 720 px, sharp on a tile but soft across a 3× phone's full width).
    private static let heroMaxPixelSize: CGFloat = 1290

    /// The tapped card's own number, so the page opens with exactly the same one.
    private let cardMove: ThemeDayMove?
    /// The tapped card's hero, painted until the page's own detail lands. nil from a caller
    /// with no card (previews): a neutral hero placeholder instead.
    private let seed: ThemeDetailSeed?

    init(slug: String, cardMove: ThemeDayMove? = nil, seed: ThemeDetailSeed? = nil) {
        self.cardMove = cardMove
        self.seed = seed
        _viewModel = StateObject(wrappedValue: ThemeDetailViewModel(slug: slug))
        // Frame 0: the card's own decoded photo, when it had one of a loadable address.
        let seededURL: String? = seed?.hero == nil ? nil : Self.loadableHeroURL(seed?.imageUrl)
        _heroBitmap = State(initialValue: seededURL == nil ? nil : seed?.hero)
        _heroBitmapURL = State(initialValue: seededURL)
    }

    var body: some View {
        ZStack(alignment: .topLeading) {
            AppColors.background.ignoresSafeArea()
            content
            topBar
            backButton
            refreshSpinner
        }
        .onGeometryChange(for: CGFloat.self) { $0.safeAreaInsets.top } action: { topInset = $0 }
        .navigationBarHidden(true)
        .backSwipe { dismiss() }
        // A cover hides the root's player, so this screen draws its own.
        .globalAudioOverlay(token: playerToken, showBottomMiniPlayer: true)
        .task { await viewModel.load() }
        // The full-size hero, in the background. Keyed on the hero's ADDRESS: the card's until
        // the live page lands, then the page's — the same address keeps this task running.
        .task(id: heroURL) { await loadFullHero(heroURL) }
        // Unlock the moment a purchase lands. Keyed on `entitlementGeneration`, not
        // `user.tier` — the tier hydrates from its `.free` default on every cold launch,
        // which is not an unlock (same reasoning as TrillionClubDetailView / Home).
        .onChange(of: appState.entitlementGeneration) {
            guard appState.auth.status == .authenticated else { return }
            Task { await viewModel.load() }
        }
        // Back in the app hours later, the rows would still show the prices they were opened
        // with. Home does the same.
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)) { _ in
            guard appState.auth.status == .authenticated else { return }
            Task { await viewModel.loadIfStale() }
        }
        .inAppBrowser(link: $browserLink)
        .sheet(isPresented: $showMethodology) { ThemeMethodologySheet() }
        // A PLAN gate, so the plan sheet. The `\.appState` injection is REQUIRED — without
        // it PaywallView resolves that key's default `AppState()` and highlights the wrong
        // "current plan".
        .sheet(isPresented: $showPaywall) {
            PaywallView(context: .themeCompanies)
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
    }

    // MARK: - Content states

    /// The first load failed and there is nothing to show: the error screen, not the page.
    /// While a load runs (a Retry included) the page with its skeleton stands instead.
    private var firstLoadError: String? {
        guard viewModel.detail == nil, !viewModel.isLoading else { return nil }
        return viewModel.errorMessage
    }

    @ViewBuilder
    private var content: some View {
        if let error = firstLoadError {
            errorState(error)
        } else {
            // ONE page from frame 0 — before the load has even started — to the loaded one: the
            // hero keeps its identity, its photo and its title's position, and only what is
            // below it changes from the skeleton to the live cards.
            ScrollView(showsIndicators: false) {
                VStack(alignment: .leading, spacing: AppSpacing.xl) {
                    hero(heroFace)

                    if let detail = viewModel.detail {
                        liveSections(detail)
                    } else {
                        ThemeDetailSkeleton()
                    }
                }
            }
            .refreshable {
                isPulling = true
                await viewModel.refresh()
                isPulling = false
            }
            .ignoresSafeArea(edges: .top)   // hero bleeds under the status bar
            // The moment the title's top edge reaches the bar's bottom one.
            .onScrollGeometryChange(for: Bool.self) { [topInset, heroTextHeight] geometry in
                geometry.contentOffset.y >= Self.titleReachesBar(textHeight: heroTextHeight,
                                                                 topInset: topInset)
            } action: { _, past in
                withAnimation(.easeOut(duration: 0.15)) { isPastTitle = past }
            }
        }
    }

    /// Everything below the hero, once the page's own detail has landed.
    @ViewBuilder
    private func liveSections(_ detail: ThemeDetail) -> some View {
        if viewModel.showsEarlierNumbers {
            Text("Couldn't refresh. Showing earlier numbers.")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textSecondary)
                .padding(.horizontal, AppSpacing.lg)
        }

        // Monthly review + daily insights. Each block renders only when the
        // server sent it, so an older backend shows the screen as it was.
        if !detail.isEmpty, let move = shownMove(detail),
           ThemeMovers.isNews(day: move.day, note: detail.insight?.asOf) {
            ThemeTodayCard(move: move, movers: detail.movers,
                           companyCount: detail.companies.count + detail.lockedCompanyCount,
                           onTickerTap: openTicker)
                .padding(.horizontal, AppSpacing.lg)
        }
        if let insight = detail.insight {
            ThemeInsightCard(insight: insight,
                             move: detail.isEmpty ? nil : insight.explained(shownMove(detail)),
                             onTickerTap: openTicker)
                .padding(.horizontal, AppSpacing.lg)
        }
        if let performance = detail.performance {
            ThemePerformanceCard(performance: performance, accent: detail.chartAccent,
                                 showsDate: detail.insight?.asOf == nil)
                .padding(.horizontal, AppSpacing.lg)
        }
        if detail.showsChangesCard {
            ThemeChangesCard(reviewedOn: detail.reviewedOn, changes: detail.changes,
                             onTickerTap: openTicker,
                             lockedCount: detail.lockedChangeCount,
                             onLockedTap: openPaywall)
                .padding(.horizontal, AppSpacing.lg)
        }

        VStack(alignment: .leading, spacing: AppSpacing.md) {
            Text("Companies")
                .font(AppTypography.heading)
                .foregroundColor(AppColors.textPrimary)
                .padding(.horizontal, AppSpacing.lg)

            if detail.isEmpty {
                emptyState
            } else {
                companyList(detail)
                    .padding(.horizontal, AppSpacing.lg)
            }
        }

        if !detail.news.isEmpty {
            VStack(alignment: .leading, spacing: AppSpacing.md) {
                Text("Latest news")
                    .font(AppTypography.heading)
                    .foregroundColor(AppColors.textPrimary)
                ThemeNewsList(items: detail.news) { url in
                    openExternal(url, into: &browserLink, action: "open that article")
                }
            }
            .padding(.horizontal, AppSpacing.lg)
        }

        methodologyFooter
            .padding(.horizontal, AppSpacing.lg)

        Spacer().frame(height: 40)
    }

    /// How far the page scrolls before the hero's title meets the bar. Never at rest: the bar
    /// must not cover a title that very large text has already pushed up to it.
    private static func titleReachesBar(textHeight: CGFloat, topInset: CGFloat) -> CGFloat {
        let titleTop: CGFloat = heroHeight - textHeight + AppSpacing.lg
        return max(1, titleTop - topInset - topBarHeight)
    }

    // MARK: - Hero (image + scrim + overlaid title/subtitle)

    /// What the hero shows: the live page's once it has landed, the tapped card's until then,
    /// and a neutral stand-in when there is no card.
    private var heroFace: ThemeHeroFace {
        if let detail = viewModel.detail { return ThemeHeroFace(detail: detail) }
        if let seed { return ThemeHeroFace(seed: seed) }
        return .placeholder
    }

    /// The address of the hero's photo, when it has a loadable one.
    private var heroURL: String? {
        Self.loadableHeroURL(heroFace.imageUrl)
    }

    /// An http(s) address the loader can fetch, else nil (nil, empty or junk → the colour).
    private static func loadableHeroURL(_ raw: String?) -> String? {
        guard let raw, raw.hasPrefix("http"), URL(string: raw) != nil else { return nil }
        return raw
    }

    private func hero(_ face: ThemeHeroFace) -> some View {
        // The photo is a `.background`, never a ZStack child: `.fill` reports the photo's
        // oversized height, so the stack grew to it and the centre crop cut the subtitle off
        // (the same trap as TrendingThemeTile's image band).
        Color.clear
            .frame(maxWidth: .infinity)
            .frame(height: Self.heroHeight)
            .background(heroBackground(face))
            .overlay {
                LinearGradient(
                    colors: [.clear, .black.opacity(0.15), .black.opacity(0.78)],
                    startPoint: .top, endPoint: .bottom
                )
            }
            .clipped()
            .overlay(alignment: .bottomLeading) { heroText(face) }
    }

    private func heroText(_ face: ThemeHeroFace) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            // This ink's contrast comes from the 0.78 black scrim above, NOT from
            // the accent stops behind it — over a white photo the scrim alone still
            // gives 11.73:1. If that scrim is ever removed or weakened, these stop
            // being safe and the fallback gradient's own alphas become load-bearing.
            // Empty only on the neutral stand-in (no card, page not landed yet).
            if !face.title.isEmpty {
                Text(face.title)
                    .font(AppTypography.titleLarge)
                    .foregroundColor(AppColors.textOnAccent)
                    .lineLimit(2)
                    // The bar carries the name from here on: never two at once.
                    .opacity(isPastTitle ? 0 : 1)
            }
            if !face.subtitle.isEmpty {
                Text(face.subtitle)
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textOnAccent.opacity(0.9))
                    .lineLimit(2)
            }
        }
        .padding(AppSpacing.lg)
        .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { heroTextHeight = $0 }
    }

    /// The photo when one of THIS hero's address is decoded — the card's 720 px copy at first,
    /// the full-size one once `loadFullHero` has it — else the colour. Never an AsyncImage: it
    /// would fetch and decode the photo again, after the page's JSON, behind a gradient.
    @ViewBuilder
    private func heroBackground(_ face: ThemeHeroFace) -> some View {
        if let heroBitmap, let shownURL = heroBitmapURL, shownURL == Self.loadableHeroURL(face.imageUrl) {
            Image(uiImage: heroBitmap)
                .resizable()
                .aspectRatio(contentMode: .fill)
        } else {
            heroFallback(face)
        }
    }

    /// Decodes the hero at full size and swaps it in over what is shown. A failure keeps what
    /// is shown — the card's copy or the colour; the loader has logged why. A new address drops
    /// a bitmap of the old one first (the live page sent another picture, or none).
    private func loadFullHero(_ urlString: String?) async {
        if heroBitmapURL != urlString {
            heroBitmap = nil
            heroBitmapURL = nil
        }
        guard let urlString, let url = URL(string: urlString) else { return }
        let full: UIImage? = await heroLoader.image(at: url, maxPixelSize: Self.heroMaxPixelSize)
        // Superseded (another address, or the screen went away): never paint a stale photo.
        guard let full, !Task.isCancelled else { return }
        heroBitmap = full
        heroBitmapURL = urlString
    }

    @ViewBuilder
    private func heroFallback(_ face: ThemeHeroFace) -> some View {
        if let accent = face.accent {
            // `accent` is `.fill`-clamped (darker in both appearances), so the old 0.25 low
            // stop washed out to near-nothing. 0.55 keeps this reading as a tile rather than a
            // fade. The title ink above rides the 0.78 scrim, not these stops — see `hero(_:)`.
            LinearGradient(
                colors: [accent.opacity(0.85), accent.opacity(0.55)],
                startPoint: .topLeading, endPoint: .bottomTrailing
            )
        } else {
            // No card to borrow a colour from, and the page has not landed: a neutral,
            // shimmering stand-in — never a guessed colour that would then change.
            AppColors.cardBackgroundLight
                .shimmer()
        }
    }

    // MARK: - Company list (card with hairline dividers)

    private func shownMove(_ detail: ThemeDetail) -> ThemeDayMove? {
        ThemeDayMove.shown(page: detail.dayMove, card: cardMove, reloaded: viewModel.reloaded)
    }

    private func companyList(_ detail: ThemeDetail) -> some View {
        let companies = detail.companies
        let lockedCount = detail.lockedCompanyCount
        return VStack(spacing: 0) {
            ForEach(Array(companies.enumerated()), id: \.element.id) { pair in
                ThemeCompanyRow(company: pair.element) {
                    selectedTicker = MarketTicker(
                        name: pair.element.name,
                        symbol: pair.element.ticker,
                        type: .stock,
                        price: 0,
                        changePercent: 0,
                        sparklineData: []
                    )
                }
                if pair.offset < companies.count - 1 || lockedCount > 0 {
                    rowDivider
                }
            }
            if lockedCount > 0 {
                lockedRows(lockedCount)
            }
        }
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.large)
                .cardFill()
        )
    }

    private var rowDivider: some View {
        Rectangle()
            .fill(AppColors.textPrimary.opacity(0.06))
            .frame(height: 1)
            .padding(.leading, 68)   // align under the text, past the logo
    }

    /// One blurred stand-in per company the caller's plan withholds, so the list keeps its
    /// real length, each opening the plan sheet; the first carries the unlock badge. Drawn
    /// from the COUNT alone — no withheld company ever reached this device.
    private func lockedRows(_ count: Int) -> some View {
        let spoken: String = count == 1
            ? "1 more company, locked"
            : "\(count) more companies, locked"
        return VStack(spacing: 0) {
            ForEach(0..<count, id: \.self) { index in
                ThemeCompanyRow(company: .lockedPlaceholder(index), onTap: openPaywall, isLocked: true)
                    .overlay {
                        if index == 0 {
                            unlockBadge(count)
                        }
                    }
                if index < count - 1 {
                    rowDivider
                }
            }
        }
        // ONE VoiceOver element for the whole block — not a list of placeholder rows.
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(spoken)
        .accessibilityHint("Shows upgrade options")
        .accessibilityAddTraits(.isButton)
        .accessibilityAction { openPaywall() }
    }

    private func unlockBadge(_ count: Int) -> some View {
        let title: String = count == 1 ? "See 1 more company" : "See \(count) more companies"
        return Label(title, systemImage: "lock.fill")
            .font(AppTypography.labelEmphasis)
            // `textOnAccent` is the ink `primaryFill` DECLARES (a frozen fill → white ink).
            .foregroundColor(AppColors.textOnAccent)
            .lineLimit(1)
            .minimumScaleFactor(0.8)
            .padding(.horizontal, AppSpacing.md)
            .padding(.vertical, AppSpacing.sm)
            .background(Capsule().fill(AppColors.primaryFill))
            // Decoration over the row: the row beneath takes the tap.
            .allowsHitTesting(false)
    }

    private func openPaywall() {
        showPaywall = true
    }

    // MARK: - Methodology

    private var methodologyFooter: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button { showMethodology = true } label: {
                Label("How we pick these stocks", systemImage: "info.circle")
                    .font(AppTypography.labelEmphasis)
                    .foregroundColor(AppColors.primaryBlue)
            }
            .buttonStyle(.plain)
            Text("Informational only — not a recommendation to buy or sell any security.")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func openTicker(_ symbol: String) {
        selectedTicker = MarketTicker(name: symbol, symbol: symbol, type: .stock,
                                      price: 0, changePercent: 0, sparklineData: [])
    }

    // MARK: - Back button (floats over the hero) and the bar it sits on past the title

    /// The page colour behind the status bar and the back button, with the theme's name — the
    /// hero's, so the skeleton page scrolled under the bar names its theme too.
    @ViewBuilder
    private var topBar: some View {
        if isPastTitle, firstLoadError == nil {
            let title: String = heroFace.title
            Text(title)
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)
                .lineLimit(1)
                // Clear of the back button on the left, and centred with the same on the right.
                .padding(.horizontal, 60)
                .frame(maxWidth: .infinity)
                .frame(height: Self.topBarHeight)
                .background(AppColors.background, ignoresSafeAreaEdges: .top)
                .overlay(alignment: .bottom) {
                    Rectangle().fill(AppColors.textPrimary.opacity(0.06)).frame(height: 1)
                }
                .accessibilityAddTraits(.isHeader)
                // The neutral stand-in has no name yet: no empty header for VoiceOver.
                .accessibilityHidden(title.isEmpty)
        }
    }

    private var backButton: some View {
        Button { dismiss() } label: {
            Image(systemName: "chevron.left")
                .font(AppTypography.iconSmall).fontWeight(.semibold)
                .foregroundColor(AppColors.textOnAccent)
                .frame(width: 36, height: 36)
                // This floats over an arbitrary hero image, so the worst case is a
                // near-white photo: `Color.black.opacity(0.35)` composited to #A6A6A6
                // and put this chevron at 2.44:1. `mediaScrim` is 0.60 — 5.74:1 on
                // white, better on anything darker.
                .background(Circle().fill(AppColors.mediaScrim))
                .hitSlop(reaching: 36)
        }
        .accessibilityLabel("Back")
        .padding(.horizontal, AppSpacing.lg)
        .padding(.top, AppSpacing.sm)
    }

    /// Opposite the back button, on the same scrim: readable over the hero and over the bar.
    @ViewBuilder
    private var refreshSpinner: some View {
        if isPulling {
            ProgressView()
                .tint(AppColors.textOnAccent)
                .frame(width: 36, height: 36)
                .background(Circle().fill(AppColors.mediaScrim))
                .accessibilityLabel("Refreshing")
                .padding(.horizontal, AppSpacing.lg)
                .padding(.top, AppSpacing.sm)
                .frame(maxWidth: .infinity, alignment: .trailing)
                .allowsHitTesting(false)
        }
    }

    // MARK: - Empty / error

    private var emptyState: some View {
        VStack(spacing: AppSpacing.sm) {
            Image(systemName: "tray")
                .font(AppTypography.iconDisplay)
                .foregroundColor(AppColors.textMuted)
            Text("We couldn't load the companies right now.")
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
            if viewModel.isLoading {
                ProgressView().tint(AppColors.primaryBlue)
            } else {
                Button("Retry") { Task { await viewModel.load() } }
                    .font(AppTypography.bodySmallEmphasis)
                    .foregroundColor(AppColors.primaryBlue)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, AppSpacing.xxl)
    }

    private func errorState(_ message: String) -> some View {
        VStack(spacing: AppSpacing.md) {
            Image(systemName: "wifi.exclamationmark")
                .font(AppTypography.iconDisplay)
                .foregroundColor(AppColors.neutral)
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
        // This screen replaces the scroll view, and the skeleton could be scrolled past the title
        // before the first load failed. The scroll view a Retry brings back starts at the top, but
        // only a scroll ever wrote the flag: without this the opaque bar would sit over the hero
        // at rest, with the hero's own title hidden. Here, never on the scroll view's own
        // appearance: that fires again when a ticker's cover closes, scrolled down.
        .onAppear { isPastTitle = false }
    }
}

/// The hero's words, photo address and colour — from the live page, or from the tapped card
/// until the page lands — so both draw through ONE layout and nothing moves when it arrives.
private struct ThemeHeroFace {
    let title: String
    let subtitle: String
    let imageUrl: String?
    /// nil → no card to borrow a colour from: the neutral stand-in.
    let accent: Color?

    init(detail: ThemeDetail) {
        self.init(title: detail.title, subtitle: detail.subtitle,
                  imageUrl: detail.imageUrl, accent: detail.accent)
    }

    init(seed: ThemeDetailSeed) {
        self.init(title: seed.title, subtitle: seed.subtitle,
                  imageUrl: seed.imageUrl, accent: seed.accent)
    }

    /// No card and no page yet: no words, no photo, no colour.
    static var placeholder: ThemeHeroFace {
        ThemeHeroFace(title: "", subtitle: "", imageUrl: nil, accent: nil)
    }

    private init(title: String, subtitle: String, imageUrl: String?, accent: Color?) {
        self.title = title
        self.subtitle = subtitle
        self.imageUrl = imageUrl
        self.accent = accent
    }
}

/// "How we pick these stocks" — the plain-language methodology behind every theme list.
/// Static copy on purpose: it describes the rules in `services/theme_rotation`, and a
/// change to those rules must change this text in the same release.
private struct ThemeMethodologySheet: View {
    @Environment(\.dismiss) private var dismiss

    private let points: [String] = [
        "Every month we re-check each theme's stocks against the strongest candidates.",
        "What counts most is how much of a company's business is the theme — from its revenue by segment or its own business description — and whether the leading funds that track the theme hold it.",
        "Size and trading volume matter too, and recent 3-6 month performance is only a small tie-breaker.",
        "A company usually has to rank lower for two months in a row before it is replaced, the biggest names stay put, and at most about a third of a list can change in a month. Most months change only a few names, or none.",
        "Performance is shown for the theme's current stocks, equal-weighted — it is not the record of an investable fund.",
    ]

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: AppSpacing.md) {
                    ForEach(points, id: \.self) { point in
                        HStack(alignment: .top, spacing: AppSpacing.sm) {
                            Text("•").foregroundColor(AppColors.textMuted)
                            Text(point)
                                .foregroundColor(AppColors.textPrimary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .font(AppTypography.bodySmall)
                    }
                    Text("Theme lists are for education and information only. They are not a recommendation to buy, sell or hold any security.")
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                        .padding(.top, AppSpacing.sm)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(AppSpacing.lg)
            }
            .background(AppColors.background)
            .navigationTitle("How we pick stocks")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}

#Preview {
    NavigationStack {
        ThemeDetailView(slug: "silicon-rush")
    }
    .environment(AppState())
}

/// Opened from a Home card: the card's title and colour paint at once, the skeleton below.
#Preview("Seeded from the card") {
    NavigationStack {
        ThemeDetailView(slug: "silicon-rush",
                        seed: ThemeDetailSeed(theme: MockHomeRepository.themes[0], hero: nil))
    }
    .environment(AppState())
}
