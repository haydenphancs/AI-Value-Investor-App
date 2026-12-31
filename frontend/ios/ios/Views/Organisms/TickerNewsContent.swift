//
//  TickerNewsContent.swift
//  ios
//
//  Organism: News tab content for Ticker Detail screen
//

import SwiftUI

struct TickerNewsContent: View {
    let articles: [TickerNewsArticle]
    let currentTicker: String
    var isLoading: Bool = false
    var hasMoreNews: Bool = false
    var onArticleTap: ((TickerNewsArticle) -> Void)?
    var onExternalLinkTap: ((TickerNewsArticle) -> Void)?
    var onRelatedTickerTap: ((String) -> Void)?
    var onLoadMore: (() -> Void)?
    /// Why the feed could not be loaded (already mapped through `AppError` — never a raw
    /// backend string). nil means the feed answered; an empty answer is "No News Available".
    /// All five detail screens pass it (`newsError` on their view models).
    var loadFailureMessage: String? = nil
    var onRetry: (() -> Void)? = nil
    /// The screen's asset class: decides how the own symbol's chip is matched (a coin or a
    /// commodity also by its pair root, `NewsTickerChip.ownChipSymbol`).
    var assetType: MarketTickerType = .stock
    /// A deeper SERVER page is loading (`NewsFeedPager.isLoadingMore`): a spinner row.
    var isLoadingMore: Bool = false
    /// Why the last deeper page failed (already mapped through `AppError`): a retry row in
    /// place of the sentinel, so a failed page never reads as the end of the feed.
    var loadMoreFailureMessage: String? = nil
    var onRetryLoadMore: (() -> Void)? = nil
    /// `NewsFeedPager.sentinelToken`: a new value says the list can take the next ask, so a
    /// sentinel still on screen (a short list, a fast flick) repeats its own.
    var loadMoreToken: Int = 0

    /// The sentinel is on screen. Checked before EVERY ask: each reveal sends its stories to
    /// be summarised, so none may happen while the reader is somewhere else in the list.
    @State private var endIsVisible = false

    /// One height for the spinner row and the retry row's floor, so swapping one for the
    /// other (or for the sentinel) never shifts the cards above it.
    private static let footerRowHeight: CGFloat = 64

    var body: some View {
        LazyVStack(spacing: AppSpacing.md) {
            if isLoading && articles.isEmpty {
                // Shimmer loading state (cache miss — AI is summarizing)
                loadingStateView
            } else if articles.isEmpty, let loadFailureMessage {
                // A failed fetch is not "this ticker has no news": say why, offer a retry.
                DetailLoadFailureCard(
                    message: loadFailureMessage,
                    title: "Couldn't load news",
                    isRetrying: isLoading,
                    onRetry: onRetry
                )
                .padding(.top, AppSpacing.xl)
            } else if articles.isEmpty {
                emptyStateView
            } else {
                // News cards list
                ForEach(articles) { article in
                    TickerNewsCard(
                        article: article,
                        currentTicker: ownChipSymbol,
                        onCardTap: {
                            onArticleTap?(article)
                        },
                        onExternalLinkTap: {
                            onExternalLinkTap?(article)
                        },
                        onTickerTap: { ticker in
                            onRelatedTickerTap?(ticker)
                        }
                    )
                }

                // Load more: a failed page's retry row, a loading page's spinner row, or the
                // sentinel that asks for the next rows when it scrolls into view.
                if let loadMoreFailureMessage {
                    InlineRetryNotice(
                        message: loadMoreFailureMessage,
                        onRetry: { onRetryLoadMore?() }
                    )
                    .frame(minHeight: Self.footerRowHeight)
                } else if isLoadingMore {
                    ProgressView()
                        .tint(AppColors.accentCyan)
                        .frame(maxWidth: .infinity)
                        .frame(height: Self.footerRowHeight)
                        .accessibilityLabel("Loading older stories")
                } else if hasMoreNews {
                    Color.clear
                        .frame(height: 1)
                        .onScrollVisibilityChange(threshold: 0.01) { visible in
                            endIsVisible = visible
                            if visible { onLoadMore?() }
                        }
                        // New rows push it out of the lazy stack at once, which may come
                        // without a last "not visible".
                        .onDisappear { endIsVisible = false }
                }

                // Bottom spacing for AI bar
                Spacer()
                    .frame(height: AppSpacing.aiBarReserve)
            }
        }
        .padding(.horizontal, AppSpacing.lg)
        .padding(.top, AppSpacing.lg)
        // On the stack, which stays; the sentinel leaves it with every page.
        .onChange(of: loadMoreToken) { askAgainAtTheEnd() }
        .onChange(of: isLoading) { _, loading in
            if !loading { askAgainAtTheEnd() }
        }
    }

    /// Repeats an ask that was refused: the view models take one per 300 ms, and the index one
    /// none while its first page reloads. A sentinel that stays on screen reports nothing new,
    /// so after a fast flick the list looked finished at 20 or 30 stories out of 50.
    private func askAgainAtTheEnd() {
        guard endIsVisible else { return }
        onLoadMore?()
    }

    /// The own symbol in the chip row's spelling.
    private var ownChipSymbol: String {
        NewsTickerChip.ownChipSymbol(currentTicker, assetType: assetType)
    }

    private var loadingStateView: some View {
        VStack(spacing: AppSpacing.md) {
            // "AI is summarizing" label
            HStack(spacing: AppSpacing.sm) {
                ProgressView()
                    .tint(AppColors.accentCyan)
                    .scaleEffect(0.8)

                Text("Caydex AI is summarizing...")
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
            }
            .padding(.bottom, AppSpacing.xs)

            // Shimmer skeleton cards
            ForEach(0..<3, id: \.self) { _ in
                TickerNewsShimmerCard()
            }

            // Bottom spacing for AI bar
            Spacer()
                .frame(height: AppSpacing.aiBarReserve)
        }
    }

    private var emptyStateView: some View {
        VStack(spacing: AppSpacing.lg) {
            Image(systemName: "newspaper")
                .font(AppTypography.iconHero)
                .foregroundColor(AppColors.textMuted)

            Text("No News Available")
                .font(AppTypography.titleCompact)
                .foregroundColor(AppColors.textPrimary)

            Text("News articles for \(currentTicker) will appear here when available.")
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.center)

            Spacer()
                .frame(height: 150)
        }
        .frame(maxWidth: .infinity)
        .padding(.top, AppSpacing.xxxl)
    }
}

#Preview {
    ScrollView {
        TickerNewsContent(
            articles: TickerNewsArticle.sampleDataForTicker("AAPL"),
            currentTicker: "AAPL"
        )
    }
    .background(AppColors.background)
}

#Preview("Older page failed") {
    // The first page is on screen; the next server page failed: a retry row, never the end.
    ScrollView {
        TickerNewsContent(
            articles: TickerNewsArticle.sampleDataForTicker("AAPL"),
            currentTicker: "AAPL",
            hasMoreNews: true,
            loadMoreFailureMessage: "We couldn't load older stories. Try again.",
            onRetryLoadMore: {}
        )
    }
    .background(AppColors.background)
}

#Preview("Loading older page") {
    ScrollView {
        TickerNewsContent(
            articles: TickerNewsArticle.sampleDataForTicker("BTC"),
            currentTicker: "BTC",
            hasMoreNews: true,
            assetType: .crypto,
            isLoadingMore: true
        )
    }
    .background(AppColors.background)
}

#Preview("Load failed") {
    // No sample articles on a failed load — the tab shows the reason and a retry.
    ScrollView {
        TickerNewsContent(
            articles: [],
            currentTicker: "AAPL",
            loadFailureMessage: "Unable to connect. Check your internet connection.",
            onRetry: {}
        )
    }
    .background(AppColors.background)
}
