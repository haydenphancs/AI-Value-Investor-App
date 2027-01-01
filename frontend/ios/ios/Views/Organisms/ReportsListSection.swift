//
//  ReportsListSection.swift
//  ios
//
//  Organism: Grouped, searchable, multi-selectable list of analysis reports.
//  Header row hosts Sort + Search + Edit/Done; the list is grouped into time
//  bands (Recent / Last Month / Older) with the Sort option ordering cards
//  within each band.
//

import SwiftUI

struct ReportsListSection: View {
    let sections: [ReportSectionGroup]
    /// What an empty `sections` means. No default on purpose: a caller that left it out would be
    /// back to telling someone whose reports did not load that they have none.
    let phase: ReportsListPhase
    /// Whether `sections` holds the reports below the newest page too. No default either: without
    /// it "No reports match" would be said of a list that is still being read.
    let olderPhase: OlderReportsPhase
    @Binding var sortOption: ReportSortOption
    @Binding var searchText: String
    @Binding var isSearchActive: Bool
    @Binding var isSelecting: Bool
    let selectedIds: Set<String>
    let personaTags: [AnalysisPersona]
    let selectedPersonaKeys: Set<String>
    var onReportTapped: ((AnalysisReport) -> Void)?
    var onRetryTapped: ((AnalysisReport) -> Void)?
    var onToggleSelect: ((AnalysisReport) -> Void)?
    /// Enter selection mode (when idle) or exit + clear (when selecting).
    var onToggleSelectingMode: (() -> Void)?
    var onTogglePersonaTag: ((AnalysisPersona) -> Void)?
    /// Tapped from the first-run zero-state. When nil the CTA is hidden.
    var onGenerateFirst: (() -> Void)?
    /// True when the list is empty because the user is signed out, not because they have no
    /// reports. Different cause, different copy, different action — "Generate your first
    /// analysis" is a dead end for someone who needs an account first.
    var requiresSignIn: Bool = false
    /// Tapped from the signed-out state. When nil the CTA is hidden.
    var onSignIn: (() -> Void)?
    /// A credential is stored but not armed yet — the session is being restored. Takes
    /// precedence over `requiresSignIn`: this user is NOT signed out, so offering them a Sign In
    /// button is both wrong and inert (`AppState.requestSignIn` deliberately declines to prompt
    /// while a restore is pending, and shows "Reconnecting your account…" instead).
    var isReconnecting: Bool = false
    /// "Try Again" on the failed state and on the not-refreshed notice.
    var onRetryLoad: (() -> Void)?
    /// "Try Again" when only the older reports did not load.
    var onRetryOlder: (() -> Void)?

    @State private var showSortMenu = false

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            headerRow

            if isSearchActive {
                searchReveal
            }

            if !isSelecting { loadNotice }

            if sections.isEmpty && isReconnecting {
                // Checked BEFORE `requiresSignIn`: during a restore we cannot prove the session
                // yet, but we hold a credential, so "sign in" would be a false statement.
                reconnectingState
            } else if sections.isEmpty && requiresSignIn {
                signedOutState
            } else if sections.isEmpty, phase == .loading {
                // Before the filter and first-run branches: both state a fact about the user's
                // reports, and nothing is known until the server has answered.
                loadingState
            } else if sections.isEmpty, case .failed(let message) = phase {
                DetailLoadFailureCard(
                    message: message,
                    title: "Couldn't load your analyses",
                    onRetry: onRetryLoad
                )
            } else if sections.isEmpty, isFiltered, let stillToCome {
                olderReportsRow(stillToCome)   // the one they are after may be among them
            } else if sections.isEmpty && isFiltered {
                // A FILTER matched nothing — the user has reports, just not these.
                // `isFiltered` covers the persona chips as well as the search box:
                // previously only `searchText` was checked, so tapping "Disruption" with
                // no Cathie Wood analyses fell through to the FIRST-RUN state below and
                // told someone with forty paid reports "No analyses yet", under a button
                // offering to generate their first one.
                emptyFilterState
            } else if sections.isEmpty {
                // First run: the server SAID there are no reports, and no active search.
                // Without this branch a
                // brand-new user's first visit to the paid feature was a completely
                // blank screen under a sort/filter bar.
                emptyFirstRunState
            } else {
                list
            }

            // Under the cards while the user picks: coming or going above them it would move them
            // under the finger, and another report would be picked.
            if isSelecting { loadNotice }
        }
        // The open Sort menu goes up to the page, which draws it (see `reportSortMenu()`).
        // BEFORE the horizontal padding, so the panel's leading edge lines up with the Sort
        // capsule's leading edge.
        .anchorPreference(key: ReportSortMenuKey.self, value: .topLeading) { corner in
            guard showSortMenu else { return nil }
            return ReportSortMenu(
                corner: corner,
                selected: sortOption,
                onPick: { sortOption = $0; showSortMenu = false },
                onDismiss: { showSortMenu = false }
            )
        }
        .padding(.horizontal, AppSpacing.lg)
    }

    // MARK: - Header

    private var headerRow: some View {
        HStack(spacing: AppSpacing.sm) {
            // Sort — opens a custom dropdown (see ReportSortMenu). Not a system
            // Menu (can't shrink its ~280pt min width) and not a .popover
            // (has a beak that isn't the iOS-standard look here).
            Button {
                showSortMenu = true
            } label: {
                sortCapsule
            }
            .buttonStyle(PlainButtonStyle())

            // Persona filter tags — horizontally scrollable, fills the middle
            // between Sort (left) and Search/Edit (right).
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: AppSpacing.xs) {
                    ForEach(personaTags) { persona in
                        personaTagChip(persona)
                    }
                }
                .padding(.horizontal, 2)
            }

            // Search toggle
            Button {
                withAnimation(.easeInOut(duration: 0.2)) {
                    isSearchActive.toggle()
                    if !isSearchActive { searchText = "" }
                }
            } label: {
                iconCapsule(systemName: "magnifyingglass", active: isSearchActive)
            }
            .buttonStyle(PlainButtonStyle())

            // Edit / Done toggle
            Button {
                onToggleSelectingMode?()
            } label: {
                if isSelecting {
                    Text("Done")
                        .font(AppTypography.caption).fontWeight(.semibold)
                        .foregroundColor(AppColors.primaryBlue)
                        .padding(.horizontal, AppSpacing.sm)
                        .padding(.vertical, AppSpacing.xs)
                        .background(Capsule().fill(AppColors.cardBackgroundLight))
                } else {
                    iconCapsule(systemName: "pencil", active: false)
                }
            }
            .buttonStyle(PlainButtonStyle())
        }
    }

    private var sortCapsule: some View {
        HStack(spacing: AppSpacing.xxs) {
            Text("Sort")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textSecondary)

            Image(systemName: "arrow.up.arrow.down")
                .font(AppTypography.iconTiny).fontWeight(.medium)
                .foregroundColor(AppColors.textSecondary)
        }
        .padding(.horizontal, AppSpacing.sm)
        .padding(.vertical, AppSpacing.xs)
        .background(Capsule().fill(AppColors.cardBackgroundLight))
    }

    private func iconCapsule(systemName: String, active: Bool) -> some View {
        Image(systemName: systemName)
            .font(AppTypography.iconSmall).fontWeight(.medium)
            .foregroundColor(active ? AppColors.primaryBlue : AppColors.textSecondary)
            .padding(.horizontal, AppSpacing.sm)
            .padding(.vertical, AppSpacing.xs)
            .background(Capsule().fill(AppColors.cardBackgroundLight))
    }

    // Persona filter chip — tinted with the persona's accent color. Selected =
    // solid accent + white text; unselected = faint accent tint + accent text.
    //
    // The body lives in `AccentFilterChip` (Atoms) because the Alerts tab's Activity filters
    // must look identical — a TestFlight tester asked for them "just like in the Report tab",
    // and two copies of this closure is the drift that request is made of. `accentFill` is the
    // clamped `.fill`-role colour, `accentColor` the `.text`-role one; the atom pairs each with
    // the correct ink, so do not pass the same colour twice.
    private func personaTagChip(_ persona: AnalysisPersona) -> some View {
        AccentFilterChip(
            label: persona.shortName,
            accent: persona.accentColor,
            accentFill: persona.accentFill,
            isSelected: selectedPersonaKeys.contains(persona.key),
            action: { onTogglePersonaTag?(persona) }
        )
    }

    private var searchReveal: some View {
        HStack(spacing: AppSpacing.sm) {
            SearchBar(text: $searchText,
                      placeholder: "Search ticker, company, or persona",
                      autoFocus: true)
            Button("Cancel") {
                withAnimation(.easeInOut(duration: 0.2)) {
                    isSearchActive = false
                    searchText = ""
                }
            }
            .font(AppTypography.caption)
            .foregroundColor(AppColors.primaryBlue)
        }
        .transition(.move(edge: .top).combined(with: .opacity))
    }

    // MARK: - List

    private var list: some View {
        LazyVStack(alignment: .leading, spacing: AppSpacing.md) {
            ForEach(sections) { group in
                ReportTimeSectionHeader(section: group.section)
                    .padding(.top, AppSpacing.xs)

                ForEach(group.reports) { report in
                    SelectableReportRow(
                        report: report,
                        isSelecting: isSelecting,
                        isSelected: report.backendId.map { selectedIds.contains($0) } ?? false,
                        onTap: { onReportTapped?(report) },
                        onRetry: { onRetryTapped?(report) },
                        onToggleSelect: { onToggleSelect?(report) }
                    )
                }
            }

            if let stillToCome { olderReportsRow(stillToCome) }
        }
    }

    /// Why the last card may not be the last one; nil = it is, or `loadNotice` says it.
    private var stillToCome: String? {
        switch olderPhase {
        case .loading: return "Loading your older analyses…"
        case .heldBack: return "Tap Done to see your older analyses."
        case .unknown, .failed, .complete: return nil
        }
    }

    private func olderReportsRow(_ text: String) -> some View {
        HStack(spacing: AppSpacing.sm) {
            if olderPhase == .loading { ProgressView() }
            Text(text)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, AppSpacing.md)
        .accessibilityElement(children: .combine)
    }

    /// What did not load. On top, not under the last card: the search, the tags and every sort
    /// order go over the list that is missing it.
    @ViewBuilder
    private var loadNotice: some View {
        if let notRefreshedMessage {
            InlineRetryNotice(message: notRefreshedMessage, onRetry: onRetryLoad)
        } else if phase == .loaded, olderPhase == .failed {
            InlineRetryNotice(message: "Couldn't load your older analyses.", onRetry: onRetryOlder)
        }
    }

    /// What to say of rows the newest read did not refresh; nil = nothing to say. The rows
    /// stay: they are the user's own, only older than they look.
    private var notRefreshedMessage: String? {
        switch phase {
        case .stale:
            return "Couldn't refresh your analyses."
        case .failed where !sections.isEmpty:
            // A run started here while the list itself was unread: its row is not the list.
            return "Couldn't load your other analyses."
        case .loading, .loaded, .failed:
            return nil
        }
    }

    /// The list's first read, or a retry of it.
    private var loadingState: some View {
        VStack(spacing: AppSpacing.md) {
            ProgressView()
                .controlSize(.large)

            Text("Loading your analyses…")
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
        }
        .frame(maxWidth: .infinity)
        .padding(.top, AppSpacing.xxxl)
        .accessibilityElement(children: .combine)
    }

    private var emptyFirstRunState: some View {
        VStack(spacing: AppSpacing.md) {
            Image(systemName: "doc.text.magnifyingglass")
                .font(.system(size: 40))
                .foregroundColor(AppColors.textMuted)

            Text("No analyses yet")
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)

            Text("Pick a ticker and an analyst on the Research tab, and your report will show up here.")
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.center)
                .padding(.horizontal, AppSpacing.xl)

            if let onGenerateFirst {
                Button(action: onGenerateFirst) {
                    Text("Generate your first analysis")
                        .font(AppTypography.bodySmallEmphasis)
                        .foregroundColor(AppColors.textOnAccent)
                        .padding(.horizontal, AppSpacing.xl)
                        .padding(.vertical, AppSpacing.md)
                        .background(AppColors.primaryFill)
                        .cornerRadius(AppCornerRadius.medium)
                }
                .buttonStyle(PlainButtonStyle())
                .padding(.top, AppSpacing.xs)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.top, AppSpacing.xxxl)
    }

    /// A stored credential that has not been validated yet. This user IS signed in as far as
    /// they are concerned, so the one thing this must not do is ask them to sign in — that copy
    /// shipped next to their own loaded avatar. It also offers no button on purpose: the session
    /// heals itself (launch / foreground / network-restored / backoff), and `requestSignIn`
    /// declines to prompt in this window, so any CTA here would be inert.
    private var reconnectingState: some View {
        // Layout moved to `AccountGateEmptyState` (Home, Updates and both Tracking sub-tabs
        // needed the same thing and each had grown its own version). The COPY stays here —
        // "Getting your analyses" is this screen's promise, not a shared one — and so does
        // the rule: `.reconnecting` carries no closure, so no Sign In button can be wired
        // into it.
        AccountGateEmptyState(
            headline: "Reconnecting…",
            subtitle: "Getting your analyses. This usually takes a moment.",
            mode: .reconnecting
        )
    }

    /// Reports live on an account, so a signed-out user genuinely has none to show. Saying
    /// "No analyses yet" here would be a lie by omission — their reports may exist, just not
    /// for this device.
    @ViewBuilder
    private var signedOutState: some View {
        // This layout is the one the TestFlight tester pointed at ("just the sign in button as
        // in reports … apply for the rest"), so it now lives in `AccountGateEmptyState` and
        // four other surfaces render it too. The copy stays here.
        if let onSignIn {
            AccountGateEmptyState(
                headline: "Sign in to see your analyses",
                subtitle: "Your reports are saved to your account so they follow you across devices.",
                mode: .signedOut(onSignIn: onSignIn)
            )
        } else {
            // No CTA supplied — say the same thing without offering a button that goes
            // nowhere. `test_ios_no_dead_buttons.py` is the reason this is not just a Button
            // with an empty closure.
            AccountGateEmptyState(
                headline: "Sign in to see your analyses",
                subtitle: "Your reports are saved to your account so they follow you across devices.",
                mode: .reconnecting
            )
        }
    }

    /// True when the list is empty because of something the USER applied, not because
    /// they have no reports. Either half of the filter counts.
    private var isFiltered: Bool {
        !searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || !selectedPersonaKeys.isEmpty
    }

    private var emptyFilterState: some View {
        let personaNames = personaTags
            .filter { selectedPersonaKeys.contains($0.key) }
            .map(\.shortName)
        let query = searchText.trimmingCharacters(in: .whitespacesAndNewlines)

        // Name what is actually filtering, so the way out is obvious.
        let message: String = {
            if !query.isEmpty && !personaNames.isEmpty {
                return "No \(personaNames.joined(separator: " / ")) reports match \"\(query)\""
            }
            if !query.isEmpty {
                return "No reports match \"\(query)\""
            }
            if personaNames.count == 1 {
                return "No \(personaNames[0]) analyses yet"
            }
            return "No analyses yet for the selected analysts"
        }()

        return VStack(spacing: AppSpacing.sm) {
            Image(systemName: query.isEmpty ? "line.3.horizontal.decrease.circle" : "magnifyingglass")
                .font(.system(size: 32))
                .foregroundColor(AppColors.textMuted)
            Text(message)
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.center)
                .padding(.horizontal, AppSpacing.xl)
            Text(query.isEmpty
                 ? "Clear the analyst filter to see your other reports."
                 : "Try a different ticker, company, or analyst.")
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textMuted)
                .multilineTextAlignment(.center)
                .padding(.horizontal, AppSpacing.xl)
        }
        .frame(maxWidth: .infinity)
        .padding(.top, AppSpacing.xxxl)
        .accessibilityElement(children: .combine)
    }
}

// MARK: - Sort menu

/// The open "Sort By" menu, sent up by the list. nil while it is closed.
struct ReportSortMenu {
    /// The list's top left corner; the panel opens just below the Sort capsule there.
    let corner: Anchor<CGPoint>
    let selected: ReportSortOption
    let onPick: (ReportSortOption) -> Void
    let onDismiss: () -> Void
}

struct ReportSortMenuKey: PreferenceKey {
    static var defaultValue: ReportSortMenu? = nil
    static func reduce(value: inout ReportSortMenu?, nextValue: () -> ReportSortMenu?) {
        value = value ?? nextValue()
    }
}

extension View {
    /// Draws the Reports list's "Sort By" menu over this whole screen while it is open: put it on
    /// the page's root. Drawn inside the list, a tap on the header or the tab bar went past it and
    /// left it open.
    func reportSortMenu() -> some View {
        overlayPreferenceValue(ReportSortMenuKey.self) { menu in
            if let menu {
                GeometryReader { page in
                    ReportSortMenuPanel(menu: menu, corner: page[menu.corner])
                }
            }
        }
    }
}

/// Custom dropdown (no popover beak), anchored under the Sort button. iOS-style: a "Sort By"
/// section header on top, then the options with a right-aligned checkmark on the active one (kept
/// right, not the system menu's left). Width is fixed; height grows by the header row.
private struct ReportSortMenuPanel: View {
    let menu: ReportSortMenu
    let corner: CGPoint

    var body: some View {
        ZStack(alignment: .topLeading) {
            MenuScrim(onDismiss: menu.onDismiss)

            VStack(alignment: .leading, spacing: 0) {
                // Section header — mirrors the iOS "Sort By" menu caption.
                Text("Sort By")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)
                    .padding(.leading, AppSpacing.lg)
                    .padding(.trailing, AppSpacing.md)
                    .padding(.top, AppSpacing.sm + 2)
                    .padding(.bottom, AppSpacing.xs)

                ForEach(ReportSortOption.allCases, id: \.rawValue) { option in
                    Button {
                        menu.onPick(option)
                    } label: {
                        HStack(spacing: AppSpacing.md) {
                            Text(option.rawValue)
                                .font(AppTypography.body)
                                .foregroundColor(AppColors.textPrimary)
                            Spacer(minLength: AppSpacing.md)
                            Image(systemName: "checkmark")
                                .font(AppTypography.iconSmall).fontWeight(.semibold)
                                .foregroundColor(AppColors.primaryBlue)
                                .opacity(menu.selected == option ? 1 : 0)   // reserve space → rows stay aligned
                        }
                        .padding(.leading, AppSpacing.lg)    // more space at left
                        .padding(.trailing, AppSpacing.md)   // less space at right
                        .padding(.vertical, AppSpacing.sm + 2)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(PlainButtonStyle())
                }
            }
            .frame(width: 178)
            // Native iOS 26 Liquid Glass — the material supplies the translucent
            // frost, the rounded shape, the adaptive edge highlight, AND the
            // floating-layer shadow, so there's no manual fill / stroke / shadow
            // (an opaque fill would defeat the translucency; a manual shadow
            // would double up). Honors Reduce Transparency automatically.
            .glassPanel(cornerRadius: AppCornerRadius.medium)
            .accessibilityElement(children: .contain)
            .accessibilityAddTraits(.isModal)
            .accessibilityAction(.escape, menu.onDismiss)
            .offset(x: corner.x, y: corner.y + 34)   // drop just below the Sort capsule
        }
    }
}

#Preview {
    ScrollView {
        ReportsListSection(
            sections: [ReportSectionGroup(section: .recent, reports: AnalysisReport.mockReports)],
            phase: .stale,
            olderPhase: .loading,
            sortOption: .constant(.dateNewest),
            searchText: .constant(""),
            isSearchActive: .constant(false),
            isSelecting: .constant(false),
            selectedIds: [],
            personaTags: AnalysisPersona.allCases,
            selectedPersonaKeys: [],
            onReportTapped: { _ in },
            onRetryTapped: { _ in },
            onToggleSelect: { _ in },
            onToggleSelectingMode: { },
            onTogglePersonaTag: { _ in },
            onRetryLoad: { }
        )
    }
    .background(AppColors.background)
    .reportSortMenu()
}

#Preview("Failed first load") {
    ScrollView {
        ReportsListSection(
            sections: [],
            phase: .failed(message: "Unable to connect. Check your internet connection."),
            olderPhase: .unknown,
            sortOption: .constant(.dateNewest),
            searchText: .constant(""),
            isSearchActive: .constant(false),
            isSelecting: .constant(false),
            selectedIds: [],
            personaTags: AnalysisPersona.allCases,
            selectedPersonaKeys: [],
            onRetryLoad: { }
        )
    }
    .background(AppColors.background)
}
