//
//  AllWhalesView.swift
//  ios
//
//  All Whales screen — shown when user taps "more" on Most Popular Whales
//  Horizontal category filter + categorized whale sections
//

import SwiftUI

// MARK: - Filter Option
private enum WhaleCategoryFilter: String, CaseIterable {
    case all = "All"
    case investors = "Investors"
    case institutions = "Institutions"
    case politicians = "Politicians"

    var matchedCategory: WhaleCategory? {
        switch self {
        case .all: return nil
        case .investors: return .investors
        case .institutions: return .institutions
        case .politicians: return .politicians
        }
    }
}

// MARK: - Sort Option (only for "All" filter)
private enum WhaleSortOption: String, CaseIterable {
    case alphabetical = "A–Z"
    case followers = "Followers"

    var icon: String {
        switch self {
        case .alphabetical: return "textformat.abc"
        case .followers: return "person.2.fill"
        }
    }

    /// What `caydex_all_whales_sort` stores — NEVER `rawValue`, a display label ("A–Z", with
    /// an en dash) that a copy edit would change and orphan every saved choice. A storage
    /// contract: never change an id.
    var storageID: String {
        switch self {
        case .alphabetical: return "alphabetical"
        case .followers: return "followers"
        }
    }

    /// An absent or garbage id reads as the default, Followers — without being written back.
    init(storageID: String) {
        self = Self.allCases.first { $0.storageID == storageID } ?? .followers
    }
}

// MARK: - AllWhalesView
struct AllWhalesView: View {
    @ObservedObject var viewModel: TrackingViewModel
    @Environment(\.appState) private var appState
    /// Session-local on purpose: the category chip is navigation within this screen, not a
    /// setting. Only the sort below is kept.
    @State private var selectedFilter: WhaleCategoryFilter = .all
    /// The saved sort (TestFlight 1.0 (9): "set up once and permanently keep them" — it was
    /// `@State` and fell back to Followers every time the screen opened). A device display
    /// preference, deliberately NOT cleared by `AppState.discardDataForEndedSession()` — the
    /// same standing as `TrackingView.sortOption`. Read through `sortOption`; written only by
    /// the Sort tap.
    @AppStorage("caydex_all_whales_sort") private var storedSortID: String = WhaleSortOption.followers.storageID
    private var sortOption: WhaleSortOption { WhaleSortOption(storageID: storedSortID) }
    @State private var isSearching: Bool = false
    @State private var searchText: String = ""
    @FocusState private var isSearchFocused: Bool
    /// The profile opened from this list. The tab root's own `selectedWhaleId` would put it in
    /// place of the list, and Back would skip the list, its place and its filter.
    @State private var openedWhaleId: String?

    var body: some View {
        ZStack {
            AppColors.background
                .ignoresSafeArea()

            VStack(spacing: 0) {
                // Expandable search bar
                if isSearching {
                    HStack(spacing: AppSpacing.sm) {
                        HStack(spacing: AppSpacing.sm) {
                            Image(systemName: "magnifyingglass")
                                .font(AppTypography.iconSmall)
                                .foregroundColor(AppColors.textMuted)

                            TextField("Search whales...", text: $searchText)
                                .font(AppTypography.body)
                                .foregroundColor(AppColors.textPrimary)
                                // Names are not dictionary words: "Akre" became "Kate".
                                .autocorrectionDisabled()
                                .textInputAutocapitalization(.never)
                                .focused($isSearchFocused)

                            if !searchText.isEmpty {
                                Button {
                                    searchText = ""
                                } label: {
                                    Image(systemName: "xmark.circle.fill")
                                        .font(AppTypography.iconSmall)
                                        .foregroundColor(AppColors.textMuted)
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(.horizontal, AppSpacing.md)
                        .padding(.vertical, AppSpacing.sm)
                        .cardSurface(cornerRadius: AppCornerRadius.pill)

                        Button {
                            withAnimation(.easeInOut(duration: 0.25)) {
                                isSearching = false
                                searchText = ""
                                isSearchFocused = false
                            }
                        } label: {
                            Text("Cancel")
                                .font(AppTypography.bodySmall)
                                .foregroundColor(AppColors.primaryBlue)
                        }
                        .buttonStyle(.plain)
                    }
                    .padding(.horizontal, AppSpacing.lg)
                    .padding(.vertical, AppSpacing.sm)
                    .transition(.opacity.combined(with: .move(edge: .top)))
                }

                // Category filter chips (horizontal scroll) — hidden while searching
                if !isSearching {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: AppSpacing.sm) {
                            ForEach(WhaleCategoryFilter.allCases, id: \.self) { filter in
                                Button {
                                    withAnimation(.easeInOut(duration: 0.2)) {
                                        selectedFilter = filter
                                    }
                                } label: {
                                    Text(filter.rawValue)
                                        .font(AppTypography.bodySmallEmphasis)
                                        .foregroundColor(
                                            selectedFilter == filter
                                                ? AppColors.textPrimary
                                                : AppColors.textSecondary
                                        )
                                        .padding(.horizontal, AppSpacing.lg)
                                        .padding(.vertical, AppSpacing.sm)
                                        .background(
                                            selectedFilter == filter
                                                ? AppColors.cardBackgroundLight
                                                : AppColors.cardBackground
                                        )
                                        .cornerRadius(AppCornerRadius.pill)
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(.horizontal, AppSpacing.lg)
                    }
                    .padding(.top, AppSpacing.md)
                    .padding(.bottom, AppSpacing.sm)
                }

                // Sort control — only visible when "All" is selected and not searching
                if selectedFilter == .all && !isSearching {
                    HStack {
                        Button {
                            withAnimation(.easeInOut(duration: 0.2)) {
                                let next: WhaleSortOption = sortOption == .alphabetical ? .followers : .alphabetical
                                storedSortID = next.storageID
                            }
                        } label: {
                            HStack(spacing: 4) {
                                Text("Sort by:")
                                    .font(AppTypography.caption)
                                
                                Text(sortOption == .alphabetical ? "A-Z" : "Followed")
                                    .font(AppTypography.caption)
                            }
                            .foregroundColor(AppColors.textMuted)
                            .padding(.horizontal, AppSpacing.md)
                            .padding(.vertical, AppSpacing.xs)
                            .cardSurface(cornerRadius: AppCornerRadius.pill)
                        }
                        .buttonStyle(.plain)

                        Spacer()
                    }
                    .padding(.horizontal, AppSpacing.lg)
                    .padding(.bottom, AppSpacing.sm)
                }

                // Whale sections
                ScrollView(showsIndicators: false) {
                    // A plain VStack, NOT LazyVStack - see HomeDashboardView.content for the full write-up.
                    // The direct children here are a fixed, hand-written list, so laziness bought nothing,
                    // while a lazy stack whose child RESIZES IN PLACE re-walks its predecessor chain and can
                    // wedge the main thread at 100% inside LazySubviewPlacements -> _ViewList_Node.applyNodes.
                    //
                    // A 3-way swap between a full list and a short empty state as the user types.
                    VStack(spacing: AppSpacing.xxl) {
                        if isSearching {
                            // Search results — flat list
                            if searchResults.isEmpty && !searchQuery.isEmpty {
                                VStack(spacing: AppSpacing.md) {
                                    Image(systemName: "magnifyingglass")
                                        .font(AppTypography.iconXXL)
                                        .foregroundColor(AppColors.textMuted)

                                    Text("No results for \"\(searchQuery)\"")
                                        .font(AppTypography.body)
                                        .foregroundColor(AppColors.textSecondary)

                                    Text("Try a different name or institution")
                                        .font(AppTypography.caption)
                                        .foregroundColor(AppColors.textMuted)
                                }
                                .frame(maxWidth: .infinity)
                                .padding(.top, AppSpacing.xxxl)
                            } else {
                                AllWhalesFlatList(
                                    whales: searchResults,
                                    onFollowToggle: { whale in viewModel.toggleFollowWhale(whale) },
                                    onWhaleTapped: { whale in openedWhaleId = whale.id }
                                )
                            }
                        } else if selectedFilter == .all {
                            // Flat sorted list
                            AllWhalesFlatList(
                                whales: allWhalesSorted,
                                onFollowToggle: { whale in viewModel.toggleFollowWhale(whale) },
                                onWhaleTapped: { whale in openedWhaleId = whale.id }
                            )
                        } else {
                            // Category-specific section
                            if let category = selectedFilter.matchedCategory {
                                AllWhalesCategorySection(
                                    title: category.rawValue,
                                    whales: whalesForCategory(category),
                                    onFollowToggle: { whale in viewModel.toggleFollowWhale(whale) },
                                    onWhaleTapped: { whale in openedWhaleId = whale.id }
                                )
                            }
                        }

                        // Bottom spacing
                        Spacer()
                            .frame(height: 100)
                    }
                    .padding(.top, AppSpacing.sm)
                }
            }
        }
        .navigationTitle("Popular Whales")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .navigationBarTrailing) {
                if !isSearching {
                    Button {
                        withAnimation(.easeInOut(duration: 0.25)) {
                            isSearching = true
                        }
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) {
                            isSearchFocused = true
                        }
                    } label: {
                        Image(systemName: "magnifyingglass")
                            .font(AppTypography.iconDefault).fontWeight(.medium)
                            .foregroundColor(AppColors.textPrimary)
                    }
                }
            }
        }
        // Same VM as the Tracking tab, so the same flag drives the sheet here — the whole
        // reason the locked-tap decision lives on the ViewModel rather than in a closure.
        .sheet(isPresented: $viewModel.showWhalePaywall) {
            PaywallView(context: .whaleFollowLimit)
                .environment(\.appState, appState)
        }
        .navigationDestination(item: $openedWhaleId) { whaleId in
            WhaleProfileView(whaleId: whaleId)
        }
        // Tracking's own reset takes this list down; its sheet closes from here, or a widget or push
        // tap lands underneath it.
        .onPresentationReset {
            viewModel.showWhalePaywall = false
            openedWhaleId = nil
        }
    }

    // MARK: - Search

    /// What is searched for: the typed text without the space a keyboard suggestion adds
    /// ("Bridgewater " found nobody). The clear button alone reads the raw text.
    private var searchQuery: String {
        searchText.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var searchResults: [TrendingWhale] {
        let query = searchQuery
        guard !query.isEmpty else { return syncFollowState(viewModel.allPopularWhales) }
        return syncFollowState(viewModel.allPopularWhales.filter { matches($0, query) })
    }

    /// Accents and case are ignored, as in the phone's own search fields.
    private func matches(_ whale: TrendingWhale, _ query: String) -> Bool {
        // Searching a firm ("Bridgewater") finds its person-fronted whale (Ray Dalio) — one
        // merged profile per 13F filer.
        let fields: [String] = [
            whale.name, whale.title, whale.firmName ?? "", whale.category.rawValue,
        ]
        return fields.contains { $0.localizedStandardContains(query) }
    }

    // MARK: - Data

    private var allWhalesSorted: [TrendingWhale] {
        let whales = syncFollowState(viewModel.allPopularWhales)
        switch sortOption {
        case .alphabetical:
            return whales.sorted { $0.name < $1.name }
        case .followers:
            return whales.sorted { $0.followersCount > $1.followersCount }
        }
    }

    private func whalesForCategory(_ category: WhaleCategory) -> [TrendingWhale] {
        syncFollowState(viewModel.allPopularWhales.filter { $0.category == category })
    }

    private func syncFollowState(_ whales: [TrendingWhale]) -> [TrendingWhale] {
        let trackedNames = Set(viewModel.trackedWhales.map(\.name))
        return whales.map { whale in
            if trackedNames.contains(whale.name) && !whale.isFollowing {
                // `withFollowing` rather than a hand-written rebuild: this site has already
                // dropped `id` once (breaking profile navigation for followed rows) and
                // would have dropped `firmName` the same way. The helper exists so a field
                // added to TrendingWhale — `isLocked` being the latest — cannot go missing
                // here silently. It also clears the lock, which is correct: a whale you
                // follow is never locked, or you could not unfollow it.
                return whale.withFollowing(true)
            }
            return whale
        }
    }
}

// MARK: - Flat List (for "All" with sorting)
private struct AllWhalesFlatList: View {
    let whales: [TrendingWhale]
    var onFollowToggle: ((TrendingWhale) -> Void)?
    var onWhaleTapped: ((TrendingWhale) -> Void)?

    var body: some View {
        VStack(spacing: AppSpacing.md) {
            ForEach(whales) { whale in
                WhaleCard(
                    whale: whale,
                    onFollowToggle: { onFollowToggle?(whale) },
                    onTap: { onWhaleTapped?(whale) }
                )
            }
        }
        .padding(.horizontal, AppSpacing.lg)
    }
}

// MARK: - Category Section
struct AllWhalesCategorySection: View {
    let title: String
    let whales: [TrendingWhale]
    var onFollowToggle: ((TrendingWhale) -> Void)?
    var onWhaleTapped: ((TrendingWhale) -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            // Section Header
            Text(title)
                .font(AppTypography.heading)
                .foregroundColor(AppColors.textPrimary)
                .padding(.horizontal, AppSpacing.lg)

            // Whale Cards
            VStack(spacing: AppSpacing.md) {
                ForEach(whales) { whale in
                    WhaleCard(
                        whale: whale,
                        onFollowToggle: { onFollowToggle?(whale) },
                        onTap: { onWhaleTapped?(whale) }
                    )
                }
            }
            .padding(.horizontal, AppSpacing.lg)
        }
    }
}

// MARK: - Preview
#Preview {
    NavigationStack {
        AllWhalesView(viewModel: TrackingViewModel())
    }
}
