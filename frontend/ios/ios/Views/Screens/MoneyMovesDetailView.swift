//
//  MoneyMovesDetailView.swift
//  ios
//
//  Money Moves Detail View - Full screen with hero card and categorized case studies
//  Serves as the main listing view for all Money Move articles
//

import SwiftUI

struct MoneyMovesDetailView: View {
    @Environment(\.appState) private var appState
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var audioManager: AudioManager
    @ObservedObject private var bookmarks = MoneyMoveBookmarkStore.shared
    @ObservedObject private var contentStore = MoneyMovesContentStore.shared
    @State private var blueprints: [MoneyMove] = []
    @State private var valueTraps: [MoneyMove] = []
    @State private var battles: [MoneyMove] = []
    @State private var featured: MoneyMoveArticle?
    @State private var selectedArticle: MoneyMoveArticle?
    // NOTE: this screen deliberately does NOT observe MoneyMovesProgressStore. It used to, so
    // the rows could re-sort as completed moves slid to the end; ordering is purely by date
    // now, so the observation drove nothing but extra body passes. Each MoneyMoveCard observes
    // the store itself, so completion checkmarks still update live.

    var body: some View {
        ZStack {
            // Background
            AppColors.background
                .ignoresSafeArea()

            // Main content
            VStack(spacing: 0) {
                // Header
                MoneyMovesDetailHeader(onBackTapped: {
                    dismiss()
                })

                // Scrollable content
                ScrollView(showsIndicators: false) {
                    // A plain VStack, NOT LazyVStack - see HomeDashboardView.content for the full write-up.
                    // The direct children here are a fixed, hand-written list, so laziness bought nothing,
                    // while a lazy stack whose child RESIZES IN PLACE re-walks its predecessor chain and can
                    // wedge the main thread at 100% inside LazySubviewPlacements -> _ViewList_Node.applyNodes.
                    //
                    // Optional hero + bookmark row appear and disappear live as bookmarks change.
                    // NOTE: renders MoneyMoveCoverImage (AsyncImage) eagerly now - bounded, measured.
                    VStack(spacing: AppSpacing.xxl) {
                        // Hero Card - Featured Deep Dive. Dynamic: the isFeatured article served
                        // by the backend. Flipping isFeatured server-side swaps the hero (e.g. a
                        // weekly deep dive) with NO app update.
                        if let featured {
                            FeaturedDeepDiveHeroCard(
                                article: featured,
                                onTap: { selectedArticle = featured }
                            )
                            .padding(.horizontal, AppSpacing.lg)
                            .padding(.top, AppSpacing.md)
                        }

                        // The one saved topic, as a shortcut back into it. Nothing renders
                        // when nothing is saved, or when the saved slug no longer resolves —
                        // see `bookmarkedArticle`.
                        if let saved = bookmarkedArticle {
                            BookmarkedMoneyMoveRow(
                                article: saved,
                                onTap: { selectedArticle = saved }
                            )
                            .padding(.horizontal, AppSpacing.lg)
                        }

                        // Section 1: The Blueprints
                        MoneyMovesCategorySection(
                            category: .blueprints,
                            moves: newestFirst(blueprints),
                            onMoveTap: handleMoveTap
                        )

                        // Section 2: Value Traps
                        MoneyMovesCategorySection(
                            category: .valueTraps,
                            moves: newestFirst(valueTraps),
                            onMoveTap: handleMoveTap
                        )

                        // Section 3: Battles
                        MoneyMovesCategorySection(
                            category: .battles,
                            moves: newestFirst(battles),
                            onMoveTap: handleMoveTap
                        )

                        // Bottom padding for safe area
                        Color.clear.frame(height: AppSpacing.xxxl)
                    }
                }
                // Room for the floating mini player, so the Battles row scrolls clear of it.
                .miniPlayerSafeArea()
            }
        }
        .navigationBarHidden(true)
        // Narrow: the three card rows scroll sideways.
        .backSwipe(edgeWidth: BackSwipe.narrowEdgeWidth) { dismiss() }
        // NO `.globalAudioOverlay` here. This screen is a PUSH inside the Wiser tab's
        // NavigationStack (LearnView), not a cover, so RootContainerView already draws the player
        // over it. The overlay's cover-only `showBottomMiniPlayer` drew a SECOND capsule a couple
        // of points above the root's — the "double edge" reported on this screen.
        .fullScreenCover(item: $selectedArticle) { article in
            MoneyMoveArticleDetailView(article: article)
                .environmentObject(audioManager)
                .environment(appState)
                .environment(\.appState, appState)
        }
        // A PUSH that Learn keeps on a widget or push tap, so Learn's reset never reaches this
        // cover: without its own, the tap would land underneath the open article.
        .onPresentationReset {
            selectedArticle = nil
        }
        .onAppear {
            loadSampleData()
        }
        .task {
            // Upgrade to fresh backend content (prefetch first waits for the store's bundled
            // fallback, decoded off the main thread), then rebuild the rows so any
            // server-side-only topics appear without an app update.
            await MoneyMovesContentStore.shared.prefetch()
            loadSampleData()
            // Hydrated HERE rather than from `AppState.hydrateLearnStores()`: the saved-topic row
            // exists on this screen alone, so putting it in the auth fan-out would add a request
            // to every signed-in launch for a screen most launches never open. "Clear eagerly,
            // fetch lazily" — see project_launch_fanout_and_analytics.
            await bookmarks.hydrate()
        }
        // The store was re-read under this screen (an upgrade, an expired narration link): the hero
        // held here would still open the copy without audio.
        .onChange(of: contentStore.revision) { _, _ in
            loadSampleData()
        }
        // Prevent accidental navigation gestures
        .interactiveDismissDisabled(false)
        // NO `.learnAudioPaywall()`: this is a PUSH in Learn's NavigationStack, and
        // LearnContentView's presenter (outside that stack) already covers it. A second one here
        // would answer the same refusal — two plan sheets for one tap.
    }

    /// Build the card rows from authored content (backend → bundled, served by
    /// MoneyMovesContentStore). Adding an article server-side makes its card appear here with NO
    /// app update. The sample cards stand in ONLY when nothing decoded at all: filling them in by
    /// title brought a renamed article's old card back beside the new one.
    private func loadSampleData() {
        let authored = MoneyMovesContentStore.shared.cards()
        let cards = authored.isEmpty ? MoneyMove.sampleData : authored

        featured = MoneyMovesContentStore.shared.featuredArticle()
        // Exclude ONLY the one card actually promoted to the hero (matched by slug). Filtering on
        // `isFeatured` instead would make a SECOND article flagged isFeatured (e.g. a new weekly
        // hero seeded before the old one is un-flagged) vanish entirely — not the hero, not in any
        // row. Keyed by the hero's slug, an extra featured article still shows in its category row.
        let heroSlug = featured?.slug ?? ""
        func isHero(_ move: MoneyMove) -> Bool { !heroSlug.isEmpty && move.slug == heroSlug }
        blueprints = cards.filter { $0.category == .blueprints && !isHero($0) }
        valueTraps = cards.filter { $0.category == .valueTraps && !isHero($0) }
        battles = cards.filter { $0.category == .battles && !isHero($0) }
    }

    /// The saved topic resolved to its article, or nil.
    ///
    /// Returns nil when the slug no longer resolves. Money Moves content is served from the
    /// backend, so an article can be retired out from under a bookmark made weeks ago — the same
    /// tolerance `MoneyMoveArticleDetailView.openRelated` already applies to a stale related
    /// card. Rendering a row that opens nothing would be worse than rendering none.
    private var bookmarkedArticle: MoneyMoveArticle? {
        guard let slug = bookmarks.bookmarkedSlug, !slug.isEmpty else { return nil }
        return MoneyMovesContentStore.shared.article(forSlug: slug)
    }

    /// Newest first, via the SHARED sorter — the Wiser row and this screen must never drift
    /// into disagreeing about the order of the very same cards.
    ///
    /// This wrapped `newestFirst` in an unread-first partition until the Wiser section was
    /// relabelled "Most Recent"; see `LearnViewModel.newestFirst` for why that partition went.
    private func newestFirst(_ moves: [MoneyMove]) -> [MoneyMove] {
        LearnViewModel.newestFirst(moves)
    }

    private func handleMoveTap(_ move: MoneyMove) {
        // Resolve by slug first (canonical id — a shared title can't open the wrong article), then
        // by title, then fall back to generated placeholder content for cards not yet authored.
        let store = MoneyMovesContentStore.shared
        selectedArticle = store.article(forSlug: move.slug)
            ?? store.article(forTitle: move.title)
            ?? createArticleFromMove(move)
    }

    /// Creates a full MoneyMoveArticle from a MoneyMove card data
    private func createArticleFromMove(_ move: MoneyMove) -> MoneyMoveArticle {
        // Was an inline switch duplicated verbatim in LearnView — see
        // MoneyMoveCategory.gradientColors.
        let gradientColors = move.category.gradientColors

        return MoneyMoveArticle(
            title: move.title,
            subtitle: move.subtitle,
            category: move.category,
            author: ArticleAuthor(
                name: "Caydex Research",
                avatarName: nil,
                title: "Editorial",
                isVerified: false,
                followerCount: ""
            ),
            publishedAt: Date(),
            readTimeMinutes: move.estimatedMinutes,
            // No invented engagement metrics. `stableCount` made the fake comment count
            // consistent across taps, which fixed the flicker but not the fabrication.
            viewCount: "",
            isBookmarked: false,
            hasAudioVersion: false,   // placeholder card: no narration audio (real articles carry audioUrl)
            heroGradientColors: gradientColors,
            tagLabel: move.category == .blueprints ? "BLUEPRINT" : (move.category == .valueTraps ? "CASE STUDY" : "VS"),
            isFeatured: false,
            keyHighlights: [
                ArticleHighlight(
                    icon: "lightbulb.fill",
                    title: "Key Insight",
                    description: "Understanding the core principles behind this investment case study."
                ),
                ArticleHighlight(
                    icon: "chart.line.uptrend.xyaxis",
                    title: "Market Impact",
                    description: "How this story influenced market dynamics and investor behavior."
                ),
                ArticleHighlight(
                    icon: "exclamationmark.triangle.fill",
                    title: "Lessons Learned",
                    description: "Critical takeaways for modern investors and portfolio managers."
                )
            ],
            sections: [
                ArticleSection(
                    title: "Overview",
                    icon: "doc.text.fill",
                    content: [
                        .paragraph("This case study explores the key factors that led to this notable investment story. Understanding these dynamics is crucial for making informed investment decisions in today's complex market environment."),
                        .paragraph("By analyzing the events, decisions, and market reactions, we can extract valuable lessons applicable to future investment opportunities and risk management strategies.")
                    ],
                    hasGlowEffect: true
                ),
                ArticleSection(
                    title: "Background & Context",
                    icon: "clock.fill",
                    content: [
                        .paragraph("To fully appreciate this case study, we must understand the market conditions and competitive landscape that shaped its trajectory."),
                        .callout(
                            icon: "info.circle.fill",
                            text: "The events discussed here occurred during a period of significant market transformation, making them particularly relevant for today's investors.",
                            style: .info
                        ),
                        .bulletList([
                            "Market conditions at the time",
                            "Key players and their motivations",
                            "Regulatory environment",
                            "Technological factors"
                        ])
                    ]
                ),
                ArticleSection(
                    title: "Key Takeaways",
                    icon: "star.fill",
                    content: [
                        .subheading("For Value Investors"),
                        .bulletList([
                            "Understanding market dynamics is essential for long-term success",
                            "Due diligence prevents costly mistakes and protects capital",
                            "Long-term thinking creates lasting value for shareholders",
                            "Risk management is non-negotiable in volatile markets"
                        ]),
                        .subheading("Practical Applications"),
                        .paragraph("These lessons can be directly applied to your investment process. Consider how each principle might have changed outcomes in your own portfolio decisions.")
                    ]
                ),
                ArticleSection(
                    title: "Conclusion",
                    icon: "checkmark.seal.fill",
                    content: [
                        .paragraph("This case study demonstrates the importance of fundamental analysis, proper due diligence, and maintaining a long-term perspective in investing."),
                        .callout(
                            icon: "quote.opening",
                            text: "The best investment you can make is in your own education and understanding of what drives business value.",
                            style: .highlight
                        )
                    ]
                )
            ],
            // Read Time is the only truthfully measurable statistic here.
            statistics: [
                ArticleStatistic(value: "\(move.estimatedMinutes)m", label: "Read Time")
            ],
            relatedArticles: MoneyMoveArticle.sampleDigitalFinance.relatedArticles
        )
    }
}

// MARK: - Header
private struct MoneyMovesDetailHeader: View {
    var onBackTapped: (() -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Navigation bar
            HStack {
                NavBackButton(alignment: .leading) { onBackTapped?() }

                Spacer()
            }

            // Title section
            VStack(alignment: .leading, spacing: AppSpacing.xs) {
                Text("Money Moves")
                    .font(AppTypography.titleLarge)
                    .foregroundColor(AppColors.textPrimary)

                Text("Real-world case studies & deep dives")
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
            }
        }
        .padding(.horizontal, AppSpacing.lg)
        .padding(.top, AppSpacing.sm)
        .padding(.bottom, AppSpacing.lg)
    }
}

// MARK: - Featured Deep Dive Hero Card
//
// THE TYPE SITS BELOW THE ARTWORK, for the same reason it does in MoneyMoveArticleHeroHeader.
// This card used to draw the title, subtitle, meta row and tag pill over the image behind a
// black 0.1 -> 0.5 scrim. That was survivable over the flat orange gradient it always used,
// and is not survivable over cover artwork: eight of the thirteen plates have a near-white
// ground, and clearing 4.5:1 for white type over a 0.99-luminance plate needs roughly 0.82
// alpha of black — which does not dim the picture, it erases it.
//
// `ArticleTagPill(.standard)` moved down with the rest: it is white text on `black.opacity(0.4)`,
// which measures about 1.6:1 on a light plate.
private struct FeaturedDeepDiveHeroCard: View {
    let article: MoneyMoveArticle
    var onTap: (() -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            MoneyMoveCoverImage(
                url: article.imageUrl,
                // Falls back to the article's OWN authored gradient now. The previous card
                // hardcoded flat orange for every featured article and ignored
                // `heroGradientColors` entirely, so the hero disagreed with the article it
                // opened — visible the moment you tapped it.
                gradientColors: article.heroGradientColors,
                cornerRadius: AppCornerRadius.large,
                aspectRatio: 16 / 9
            )
            .padding(.horizontal, AppSpacing.md)

            VStack(alignment: .leading, spacing: AppSpacing.sm) {
                HStack(spacing: AppSpacing.sm) {
                    Text("FEATURED DEEP DIVE")
                        .font(AppTypography.captionEmphasis)
                        .foregroundColor(AppColors.caution)
                        .tracking(1.2)

                    if let tagLabel = article.tagLabel {
                        ArticleTagPill(text: tagLabel, style: .featured)
                    }
                }

                Text(article.title)
                    .font(AppTypography.titleLarge)
                    .foregroundColor(AppColors.textPrimary)
                    .minimumScaleFactor(0.8)
                    .lineLimit(2)
                    .multilineTextAlignment(.leading)

                Text(article.subtitle)
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                    .lineLimit(nil)
                    .fixedSize(horizontal: false, vertical: true)

                HStack(spacing: AppSpacing.lg) {
                    HStack(spacing: AppSpacing.xs) {
                        Image(systemName: "clock")
                            .font(AppTypography.iconXS).fontWeight(.medium)
                        Text("\(article.readTimeMinutes) min")
                            .font(AppTypography.caption)
                    }

                    HStack(spacing: AppSpacing.xs) {
                        // Only shown when we have a real count. Empty means we don't
                        // measure it — better to show nothing than to invent a number.
                        if !article.viewCount.isEmpty {
                            Image(systemName: "person.2.fill")
                                .font(AppTypography.iconXS).fontWeight(.medium)
                            Text("\(article.viewCount) investors")
                                .font(AppTypography.caption)
                        }

                        if article.hasAudioVersion {
                            Image(systemName: "headphones")
                                .font(AppTypography.iconXS).fontWeight(.medium)
                                .padding(.leading, article.viewCount.isEmpty ? 0 : AppSpacing.md)
                        }
                    }
                }
                .foregroundColor(AppColors.textSecondary)
                .padding(.top, AppSpacing.xs)
            }
            .padding(.horizontal, AppSpacing.md)
            .padding(.bottom, AppSpacing.md)
        }
        // The hero is a CARD, not loose page content. Once the headline moved off the artwork
        // the block had nothing holding it together — the plate and its type just floated on
        // the page background, indistinguishable from the category rows below. `.cardSurface()`
        // is the app's standard container and does the right thing per appearance on its own:
        // light gets `cardEdge` (a #FFFFFF card on the #F4F5F8 page is 1.09:1, so light cannot
        // separate them by luminance), dark draws no border at all and separates by fill.
        .padding(.top, AppSpacing.md)
        .cardSurface(cornerRadius: AppCornerRadius.extraLarge)
        .contentShape(RoundedRectangle(cornerRadius: AppCornerRadius.extraLarge))
        .onTapGesture {
            onTap?()
        }
    }
}

// MARK: - Category Section
private struct MoneyMovesCategorySection: View {
    let category: MoneyMoveCategory
    let moves: [MoneyMove]
    var onMoveTap: ((MoneyMove) -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Header
            MoneyMovesCategorySectionHeader(category: category)
                .padding(.horizontal, AppSpacing.lg)

            // Horizontal scroll of cards
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: AppSpacing.sm) {
                    ForEach(moves) { move in
                        MoneyMoveCard(
                            moneyMove: move,
                            onTap: { onMoveTap?(move) }
                        )
                    }
                }
                .padding(.horizontal, AppSpacing.lg)
            }
        }
    }
}

// MARK: - Category Section Header
private struct MoneyMovesCategorySectionHeader: View {
    let category: MoneyMoveCategory

    var body: some View {
        HStack(spacing: AppSpacing.md) {
            // Icon with colored background
            ZStack {
                RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                    .fill(category.iconFillColor)
                    .frame(width: 36, height: 36)

                Image(systemName: category.iconName)
                    .font(AppTypography.iconDefault).fontWeight(.semibold)
                    .foregroundColor(category.iconFillInk)
            }

            // Title and subtitle
            VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                Text(category.rawValue)
                    .font(AppTypography.heading)
                    .foregroundColor(AppColors.textPrimary)

                Text(category.tagline)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)
            }

            Spacer()
        }
    }
}



#Preview {
    MoneyMovesDetailView()
        .environmentObject(AudioManager.shared)
}
