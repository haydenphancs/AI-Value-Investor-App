//
//  SearchView.swift
//  ios
//
//  Ticker/company lookup plus the user's own history. Opened from the Home, Updates, Learn,
//  ETF, Crypto and Commodity screens' search bars.
//
//  From Learn (Wiser) it also finds that tab's own lessons, Money Moves, books and cores
//  (`searchesLearn`), above the companies and without the network. Everywhere else it is
//  TICKERS ONLY.
//
//  NO CHAT DOOR. This screen used to double as a Cay AI entry — an "Ask Cay AI" row above the
//  results and a strip of starter-question chips. Both are gone: chat has its own door in the
//  global header (`AskCayAIButton`), and leaving a second one here meant two controls a few
//  points apart claiming the same thing.
//
//  TWO STATES, and keeping them apart is the point:
//    field has text → live Results, or "Nothing found"
//    field empty    → Recent Searches (durable history), then the trending chips
//  They used to share one array, which is why "Recent Searches" was never a history at all.
//
//  Deliberately no news section. Market news lives on the Updates tab, and duplicating a feed
//  here made the primary action harder to find.
//

import SwiftUI

struct SearchView: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.appState) private var appState
    @StateObject private var viewModel: SearchViewModel
    /// Observed so a recorded search re-renders the history list without the ViewModel having
    /// to mirror the store's contents.
    @ObservedObject private var history = SearchHistoryStore.shared
    /// Stable id for this screen's copy of the audio player.
    @State private var playerToken = UUID().uuidString
    /// Given the title of the lesson to open. Called just before this screen closes itself.
    private let onLessonPicked: ((String) -> Void)?

    init(searchesLearn: Bool = false, onLessonPicked: ((String) -> Void)? = nil) {
        _viewModel = StateObject(wrappedValue: SearchViewModel(searchesLearn: searchesLearn))
        self.onLessonPicked = onLessonPicked
    }

    /// The current query with surrounding whitespace stripped. Chooses between the two states:
    /// empty (or spaces-only) shows the durable history, anything else shows live results.
    private var trimmedQuery: String {
        viewModel.searchText.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var body: some View {
        ZStack {
            AppColors.background
                .ignoresSafeArea()

            VStack(spacing: 0) {
                SearchHeader(
                    searchText: $viewModel.searchText,
                    onBackTapped: handleBackTapped,
                    onSearchSubmit: handleSearchSubmit
                )

                ScrollView(showsIndicators: false) {
                    // A plain VStack, NOT LazyVStack - see HomeDashboardView.content for the full write-up.
                    // The direct children here are a fixed, hand-written list, so laziness bought nothing,
                    // while a lazy stack whose child RESIZES IN PLACE re-walks its predecessor chain and can
                    // wedge the main thread at 100% inside LazySubviewPlacements -> _ViewList_Node.applyNodes.
                    //
                    // Recent vs Results swap on EVERY keystroke, plus an inserted error banner.
                    VStack(spacing: AppSpacing.xxl) {
                        if let error = viewModel.error {
                            errorBanner(message: error)
                        }

                        if trimmedQuery.isEmpty {
                            // Nothing typed → the durable history, then the trending chips.
                            // With no history the Recent section would only draw its tall
                            // "Tickers you open show up here" placeholder above the chips,
                            // so it is shown only when there is something to show.
                            let trendingSections = viewModel.trendingSections
                            if !history.entries.isEmpty || trendingSections.isEmpty {
                                RecentSearchesSection(
                                    entries: history.entries,
                                    onClearAll: viewModel.clearAllHistory,
                                    onEntryTapped: handleHistoryTapped,
                                    onEntryRemoved: viewModel.removeHistoryEntry
                                )
                            }
                            SearchTrendingChipsSection(
                                sections: trendingSections,
                                onItemTapped: viewModel.openTrendingItem
                            )
                        } else {
                            if !viewModel.learnHits.isEmpty {
                                SearchLearnSection(
                                    hits: viewModel.learnHits,
                                    searchText: viewModel.searchText,
                                    onHitTapped: handleLearnTapped
                                )
                            }
                            if viewModel.showsCompanyResults {
                                SearchResultsSection(
                                    items: viewModel.results,
                                    nothingFoundFor: viewModel.nothingFoundFor,
                                    isBelowLearn: viewModel.searchesLearn,
                                    onItemTapped: viewModel.selectSearchResult
                                )
                            }
                            // Wiser's rows are already up; this says the companies are still coming.
                            if viewModel.isLoading && viewModel.results.isEmpty && !viewModel.learnHits.isEmpty {
                                ProgressView()
                                    .tint(AppColors.textSecondary)
                                    .frame(maxWidth: .infinity)
                                    .accessibilityLabel("Searching companies, funds and coins")
                            }
                        }

                        Spacer()
                            .frame(height: AppSpacing.xxxl)
                    }
                    .padding(.top, AppSpacing.md)
                }
            }

            // Never over Wiser's own rows: they are there already, and the overlay takes every tap.
            if viewModel.isLoading && viewModel.learnHits.isEmpty {
                LoadingOverlay()
            }
        }
        .navigationBarHidden(true)
        .backSwipe { handleBackTapped() }
        // A cover hides the root's player, so this screen draws its own: a narration started from
        // a result plays on when its page closes.
        .globalAudioOverlay(token: playerToken, showBottomMiniPlayer: true)
        .task { await viewModel.prefetchTrending() }
        .task { await viewModel.loadLearnContent() }
        .modifier(SearchLearnCovers(viewModel: viewModel))
        .fullScreenCover(item: $viewModel.selectedSearchSelection) { selection in
            NavigationStack {
                AssetDetailRouter(selection: selection)
                    .navigationBarHidden(true)
            }
            // A narration that fails here says so in a toast, which the root draws behind this cover.
            .errorPresentationHost()
            .environment(appState)
            .environment(\.appState, appState)
        }
    }

    // MARK: - Error Banner
    private func errorBanner(message: String) -> some View {
        HStack(spacing: AppSpacing.sm) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundColor(AppColors.caution)

            Text(message)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textPrimary)

            Spacer()

            Button {
                viewModel.dismissError()
            } label: {
                Image(systemName: "xmark")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            }
        }
        .padding(AppSpacing.md)
        .cardSurface(cornerRadius: AppCornerRadius.medium)
        .padding(.horizontal, AppSpacing.lg)
    }

    // MARK: - Action Handlers
    private func handleBackTapped() {
        dismiss()
    }

    private func handleSearchSubmit() {
        viewModel.performSearch()
    }

    /// A lesson belongs to the Journey page, which Wiser opens once this screen is gone. Everything
    /// else opens over the results, so closing it leads back to them.
    private func handleLearnTapped(_ hit: LearnSearchHit) {
        if case .lesson(let title) = hit.target {
            onLessonPicked?(title)
            dismiss()
        } else {
            viewModel.openLearnHit(hit)
        }
    }

    /// A history row reopens the ticker's detail screen.
    ///
    /// `.question` cannot occur: `SearchHistoryStore.load` filters the history to `.ticker`
    /// since this screen stopped being able to ask anything. The case still EXISTS in the model
    /// on purpose — dropping it would fail to decode any stored question row, and that decode
    /// error deletes the whole blob, taking the user's ticker history with it. So the switch
    /// stays exhaustive and this arm is deliberately inert rather than removed.
    private func handleHistoryTapped(_ entry: SearchHistoryEntry) {
        switch entry.kind {
        case .ticker:
            viewModel.openHistoryEntry(entry)
        case .question:
            break
        }
    }
}

/// The article, book and core opened from Wiser's own results. Item-based on purpose: this screen
/// is a cover itself, and `fullScreenCover(isPresented:)` silently fails to present inside another
/// cover (see `AIChatCoverModifier`).
private struct SearchLearnCovers: ViewModifier {
    @ObservedObject var viewModel: SearchViewModel
    @Environment(\.appState) private var appState

    func body(content: Content) -> some View {
        content
            .fullScreenCover(item: $viewModel.openedArticle) { article in
                MoneyMoveArticleDetailView(article: article)
                    .environmentObject(AudioManager.shared)
                    .environment(appState)
                    .environment(\.appState, appState)
            }
            .fullScreenCover(item: $viewModel.openedBook) { book in
                BookDetailView(book: book)
                    .environmentObject(AudioManager.shared)
                    .environment(appState)
                    .environment(\.appState, appState)
            }
            .narratedCoreReader(item: $viewModel.openedCore)
    }
}

#Preview {
    SearchView()
}
