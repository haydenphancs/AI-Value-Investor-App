//
//  PortfolioPickerMenu.swift
//  ios
//
//  Organism: the popup under the star on the five detail screens. It lists every portfolio in the
//  same glass menu as Tracking's switcher (`PortfolioHeaderMenuOverlay`). Each tap saves at once
//  (owner, 2026-12-24: no Save button) and the popup stays open, so several can be ticked in one
//  go. Tapping outside closes it.
//
//  Host it with `.portfolioPicker(...)` on the screen's root, above the scroll content.
//

import SwiftUI

/// The star's bounds, emitted by `TickerDetailHeader`.
struct PortfolioPickerAnchorKey: PreferenceKey {
    static var defaultValue: Anchor<CGRect>? = nil
    static func reduce(value: inout Anchor<CGRect>?, nextValue: () -> Anchor<CGRect>?) {
        value = value ?? nextValue()
    }
}

extension View {
    /// Draws the star's portfolio popup over this screen while `isPresented`.
    ///
    /// - Parameters:
    ///   - ticker: the STORED spelling (the pair for a coin), which is what portfolios hold.
    ///   - onToggle: a portfolio was tapped: its id, and whether it holds the ticker now.
    func portfolioPicker(
        isPresented: Binding<Bool>, ticker: String, onToggle: @escaping (String, Bool) -> Void
    ) -> some View {
        overlayPreferenceValue(PortfolioPickerAnchorKey.self) { anchor in
            if isPresented.wrappedValue, let anchor {
                GeometryReader { proxy in
                    PortfolioPickerMenu(
                        ticker: ticker, starRect: proxy[anchor], containerSize: proxy.size,
                        onToggle: onToggle, onDismiss: { isPresented.wrappedValue = false }
                    )
                }
                // On or off at once, like Tracking's menus.
                .transition(.identity)
            }
        }
    }
}

struct PortfolioPickerMenu: View {
    @ObservedObject var store: PortfolioStore = .shared
    let ticker: String
    let starRect: CGRect
    let containerSize: CGSize
    let onToggle: (String, Bool) -> Void
    let onDismiss: () -> Void

    @State private var loadFailed = false
    @State private var isNamingPortfolio = false
    @State private var newPortfolioName = ""
    @State private var isCreating = false
    @State private var nameProblem: String?

    // Same panel as `PortfolioHeaderMenuOverlay`.
    private let menuWidth: CGFloat = 196
    private let edgeInset: CGFloat = 8
    /// One line of `PortfolioMenuRow`: 14pt text and 7pt above and below.
    private let rowHeight: CGFloat = 31

    var body: some View {
        ZStack(alignment: .topLeading) {
            Color.black.opacity(0.001)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .contentShape(Rectangle())
                .onTapGesture(perform: onDismiss)
                .accessibilityHidden(true)

            panel
                .frame(width: menuWidth, alignment: .leading)
                .padding(.vertical, AppSpacing.xs)
                .glassPanel(cornerRadius: AppCornerRadius.large)
                .accessibilityElement(children: .contain)
                .accessibilityAddTraits(.isModal)
                .accessibilityAction(.escape, onDismiss)
                .offset(x: xOffset, y: starRect.maxY + AppSpacing.xs)
        }
        .task { await load() }
        .alert("New Portfolio", isPresented: $isNamingPortfolio) {
            TextField("Portfolio name", text: $newPortfolioName)
            Button("Cancel", role: .cancel) {}
            Button("Create") { createPortfolio() }
        }
    }

    // MARK: Panel

    private var panel: some View {
        VStack(spacing: 0) {
            if store.hasLiveData {
                portfolioRows
                if !store.portfolios.isEmpty {
                    PortfolioMenuDivider()
                }
                if let nameProblem {
                    note(nameProblem)
                }
                PortfolioMenuRow(
                    title: isCreating ? "Creating…" : "New Portfolio", systemImage: "plus", isDisabled: isCreating
                ) {
                    newPortfolioName = ""
                    nameProblem = nil
                    isNamingPortfolio = true
                }
            } else if loadFailed {
                note(store.loadErrorMessage ?? "Couldn't load your portfolios.")
                PortfolioMenuRow(title: "Try Again", systemImage: "arrow.clockwise") {
                    Task { await load() }
                }
            } else {
                HStack(spacing: AppSpacing.sm) {
                    ProgressView()
                        .controlSize(.mini)
                        .frame(width: 16)
                    Text("Loading portfolios…")
                        .font(.system(size: 14))
                        .foregroundColor(AppColors.textSecondary)
                    Spacer(minLength: 0)
                }
                .padding(.horizontal, AppSpacing.md)
                .padding(.vertical, 7)
            }
        }
    }

    /// Scrolls only when the list is taller than the room under the star, so New Portfolio stays
    /// on screen.
    @ViewBuilder
    private var portfolioRows: some View {
        let room = max(rowHeight * 3, containerSize.height - starRect.maxY - rowHeight * 3)
        // A long name wraps (up to 60 characters, about 22 to a line).
        let lines = store.portfolios.reduce(0) { $0 + 1 + max(0, $1.name.count - 1) / 22 }
        if CGFloat(lines) * rowHeight > room {
            ScrollView { rows }
                .frame(height: room)
        } else {
            rows
        }
    }

    private var rows: some View {
        let ticked = store.placement(of: ticker)
        return VStack(spacing: 0) {
            ForEach(store.portfolios) { portfolio in
                PortfolioMenuRow(title: portfolio.name, isChecked: ticked.contains(portfolio.id)) {
                    onToggle(portfolio.id, !ticked.contains(portfolio.id))
                }
            }
        }
    }

    private func note(_ text: String) -> some View {
        Text(text)
            .font(AppTypography.caption)
            .foregroundColor(AppColors.textSecondary)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, AppSpacing.md)
            .padding(.vertical, AppSpacing.xs)
    }

    /// Trailing-aligned with the star, never past a screen edge.
    private var xOffset: CGFloat {
        let maxX = max(edgeInset, containerSize.width - menuWidth - edgeInset)
        return min(max(edgeInset, starRect.maxX - menuWidth), maxX)
    }

    // MARK: Actions

    /// Refreshes on every open: another device may have changed the lists, and the rows already
    /// here stay on screen meanwhile.
    private func load() async {
        loadFailed = false
        let loaded = await store.loadPortfolios()
        guard !loaded, !store.hasLiveData, !Task.isCancelled else { return }
        guard AppActions.shared.isSignedIn else {
            AppActions.shared.requestSignIn(for: "save this to a portfolio")
            onDismiss()
            return
        }
        loadFailed = true
    }

    /// Makes the list and saves the ticker to it. The active portfolio stays as it is.
    private func createPortfolio() {
        // The server refuses a name over 60 characters.
        let name = String(newPortfolioName.trimmingCharacters(in: .whitespacesAndNewlines).prefix(60))
        guard !name.isEmpty, !isCreating else { return }
        guard !store.portfolios.contains(where: { $0.name.lowercased() == name.lowercased() }) else {
            nameProblem = "A portfolio with that name already exists."
            return
        }
        isCreating = true
        Task { @MainActor in
            defer { isCreating = false }
            do {
                let created = try await store.createPortfolio(named: name, activate: false)
                onToggle(created.id, true)
            } catch {
                AppActions.shared.reportMutationFailure(error, action: "create that portfolio")
            }
        }
    }
}

#Preview {
    ZStack {
        AppColors.background.ignoresSafeArea()
        PortfolioPickerMenu(
            ticker: "NVDA",
            starRect: CGRect(x: 280, y: 0, width: 44, height: 44),
            containerSize: CGSize(width: 390, height: 700),
            onToggle: { _, _ in }, onDismiss: {}
        )
    }
}
