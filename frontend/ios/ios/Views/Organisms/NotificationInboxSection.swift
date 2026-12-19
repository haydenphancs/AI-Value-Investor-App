//
//  NotificationInboxSection.swift
//  ios
//
//  The notification list — rows, paging and the non-content states — as PIECES a parent
//  emits, not as a self-contained screen.
//
//  WHY IT IS NOT A `View`. It used to be `NotificationInboxContent`, a View that owned its own
//  `ScrollView` + `LazyVStack`, which was fine while it was the entire body of two screens. It
//  is now one of THREE sections stacked in Tracking → Alerts, and three sections cannot each
//  own a scroll container.
//
//  Emitting the rows through a `@ViewBuilder` func rather than a child `View` struct is
//  deliberate and load-bearing:
//
//    • Nested `LazyVStack`s render their contents EAGERLY — only the outermost one, the
//      ScrollView's direct child, virtualizes. A nested one would materialize every row at
//      once on the main thread.
//    • A child `View` struct is an OPAQUE boundary to the enclosing lazy stack: it
//      re-eager-renders and breaks header pinning. A `@ViewBuilder` func splices its output
//      straight into the parent's subview list, so the rows really are children of the one
//      lazy stack.
//
//  Both traps are documented at `project_updates_screen_wiring` / `project_home_feed_lazyvstack_hang`;
//  the second one cost a 100%-CPU main-thread hang that left nothing in the simulator log.
//
//  The list is still backed by ONE `NotificationInboxViewModel`, which remains the single
//  writer of `AppState.notificationUnreadDidChange(_:)`.
//

import SwiftUI

enum NotificationInboxSection {

    /// The rows themselves, plus the paging spinner.
    ///
    /// Returns a `ForEach` (not a stack) so the caller's `LazyVStack` sees each row as its own
    /// subview and can virtualize them. Do NOT wrap this in a `VStack` at the call site.
    ///
    /// `items` is passed in rather than read off the view model because the Activity section
    /// filters it. Read state, paging and the unread count still come from `viewModel`, which
    /// remains the single owner of all three.
    ///
    /// `selection` receives the whole `CollapsedGroup`, not a route: the detail screen needs
    /// every member to list them, and it derives the destinations itself.
    @ViewBuilder
    static func rows(
        viewModel: NotificationInboxViewModel,
        items: [NotificationEventDTO],
        selection: Binding<CollapsedGroup?>,
        openDirectly: Binding<AlertDestination?>
    ) -> some View {
        let groups = collapse(items)
        // Paging is decided from the FLAT list, never from the collapsed groups.
        //
        // The trigger is "is this row near the end of what we fetched". Measuring that on
        // the groups is wrong twice over: a page that collapses heavily produces fewer rows
        // than the trigger window, so nothing ever satisfies it and the list silently stops —
        // the same failure as the model-tail trigger this replaced, one level up.
        let pagingTrigger = Set(items.suffix(3).map(\.id))

        ForEach(groups) { group in
            let item = group.newest
            // ONE row shape for the whole Alerts tab. This used to be a private
            // `NotificationRow` — a full-bleed square slab with no icon and an 8pt dot,
            // sitting beside the digest's rounded, tinted, shadowed cards. Same screen,
            // same importance, two visual languages.
            //
            // Its `.background(AppColors.cardBackground)` was also a bare colour with no
            // shape and no edge: #FFFFFF on the #F4F5F8 page in LIGHT mode, 1.09:1,
            // invisible. Dark separates by fill, which is why it looked fine in review.
            ActivityRow(
                systemName: item.iconName,
                iconColor: item.iconColor,
                title: item.title,
                subtitle: item.body,
                footnote: footnote(for: item),
                // ANY unread member lights the dot. A collapsed row that looked read while
                // hiding an unread one would be a notification the user can never find.
                isNew: group.items.contains { viewModel.showsUnreadDot($0) },
                onTap: {
                    // EVERY member, not just the one on screen. The others have no row of
                    // their own any more, so marking only the newest would strand them
                    // unread forever and hold the badge up with nothing to clear it.
                    Task {
                        for member in group.items { await viewModel.markRead(member) }
                    }
                    // The DETAIL screen, not the destination. A tap used to land straight on
                    // the ticker, which meant the alert's own text existed nowhere but this
                    // row — clamped to three lines. `NotificationDetailView` shows it whole
                    // and then offers where to go.
                    //
                    // Opened even for an unroutable payload. The old code stayed put on
                    // `.inbox` because "the row itself is already the content"; that stopped
                    // being true the moment the row started truncating.
                    //
                    // EXCEPT a report: it opens the report itself, by request — see
                    // `AlertDestination.directDestination`, which the push tap reads too. And
                    // an earnings result opens its live results (owner 2026-12-03,
                    // `AlertDestination.liveResultsDestination`), the push tap's rule too.
                    if let direct = AlertDestination.directDestination(for: item)
                        ?? AlertDestination.liveResultsDestination(for: item) {
                        openDirectly.wrappedValue = direct
                    } else {
                        selection.wrappedValue = group
                    }
                },
                trailing: {
                    if group.count > 1 {
                        TintedTagBadge(text: "×\(group.count)", color: AppColors.textSecondary)
                    }
                }
            )
            // Keyed on paging progress: a page that adds no visible row (a filter is on) leaves
            // these rows in place, and an un-keyed task would never ask for the next one.
            .task(id: "\(viewModel.pagingKey)|\(groups.count)") {
                guard group.items.contains(where: { pagingTrigger.contains($0.id) }) else {
                    return
                }
                await viewModel.autoLoadNextPage(renderedRows: groups.count)
            }
        }

        pagingFooter(viewModel: viewModel, renderedRows: groups.count)
    }

    /// Paging for a list whose loaded rows are ALL hidden (a filter, or the section's own
    /// suppression): there is no row to carry the trigger, and later pages may hold matches.
    @ViewBuilder
    static func emptyListPaging(viewModel: NotificationInboxViewModel) -> some View {
        if viewModel.hasNextPage {
            VStack(spacing: 0) {
                // A real view, so the task below has something to appear with.
                Color.clear.frame(height: 1)
                pagingFooter(viewModel: viewModel, renderedRows: 0)
            }
            .frame(maxWidth: .infinity)
            .task(id: viewModel.pagingKey) {
                await viewModel.autoLoadNextPage(renderedRows: 0)
            }
        }
    }

    @ViewBuilder
    private static func pagingFooter(
        viewModel: NotificationInboxViewModel, renderedRows: Int
    ) -> some View {
        if viewModel.isLoadingMore {
            ProgressView()
                .tint(AppColors.textSecondary)
                .padding(.vertical, AppSpacing.lg)
        } else if viewModel.needsManualPaging(renderedRows: renderedRows) {
            Button("Load more") {
                Task { await viewModel.loadNextPage() }
            }
            .font(AppTypography.bodySmallEmphasis)
            .foregroundColor(AppColors.primaryBlue)
            .padding(.vertical, AppSpacing.lg)
        }
    }

    // MARK: - Collapsing repeats

    /// One rendered row: a single notification, or several ADJACENT ones saying the same
    /// thing about the same ticker.
    struct CollapsedGroup: Identifiable {
        /// Newest first, matching the feed order. Never empty.
        let items: [NotificationEventDTO]
        var id: String { items[0].id }
        var newest: NotificationEventDTO { items[0] }
        var count: Int { items.count }
    }

    /// Merge CONSECUTIVE rows that share a ticker and a kind.
    ///
    /// WHY. A tester read two `ticker_move` alerts for CRM on consecutive days as one
    /// duplicate. They were two genuinely separate >=2-sigma sessions — the dedup key is
    /// `move:{TICKER}:{ET-date}` — but the title was the bare ticker on both and the bodies
    /// were two Gemini paraphrases of the same earnings story, so they read as a repeat.
    /// The server now puts the percentage in the title, which fixes it going forward; this
    /// fixes the rows already in the inbox, and any future run of genuinely repetitive
    /// alerts about one ticker.
    ///
    /// ⚠️ ADJACENT ONLY, and the feed is never reordered. Grouping globally by ticker would
    /// pull a week-old row up next to today's and silently rewrite the chronology, which is
    /// the same "sorting on invented data" the Upcoming/Activity split exists to avoid.
    ///
    /// A row with no ticker in its route is never collapsed — `groupKey` returns nil and it
    /// starts its own group. Two unroutable rows are not evidence of the same event.
    static func collapse(_ items: [NotificationEventDTO]) -> [CollapsedGroup] {
        var groups: [CollapsedGroup] = []
        for item in items {
            if let key = groupKey(item),
               let last = groups.last,
               key == groupKey(last.newest) {
                groups[groups.count - 1] = CollapsedGroup(items: last.items + [item])
            } else {
                groups.append(CollapsedGroup(items: [item]))
            }
        }
        return groups
    }

    /// `nil` = never collapse this row.
    ///
    /// ⚠️ A REPORT is never collapsed. Each one is a separate artifact (its own persona, its own
    /// id), and a report row opens its report DIRECTLY — so a "×2" row could only ever open one
    /// of the two and would hide the other. One row per report (developer's choice, 2026-09-23).
    private static func groupKey(_ item: NotificationEventDTO) -> String? {
        guard !AlertDestination.isReport(item) else { return nil }
        let ticker = (item.route["ticker"] ?? "").uppercased()
        guard !ticker.isEmpty else { return nil }
        // Two investors trading one stock are two events, each with its own profile to open.
        return "\(item.kind)|\(ticker)|\(item.route["whale_id"] ?? "")"
    }

    /// Relative time, plus a note ONLY while the buzz is held back.
    ///
    /// ⚠️ `no_device` ("not sent to this device") and `failed` ("couldn't be delivered") used to
    /// be shown here too, and were removed on request (2026-09-23). The developer asked what they
    /// meant; neither told a user anything they could act on, and the row they sat on IS the
    /// delivery — the user is reading the alert. "This device" was also wrong: `no_device` means
    /// the account had NO registered phone at send time. In production the recent `failed` rows
    /// were all report alerts generated on a laptop backend with no APNs keys ("APNs is not
    /// configured on this server"), i.e. dev noise shown to the account that ran them.
    ///
    /// The state still lives in `notification_events.push_state` / `last_error` for support.
    /// The hold stays: it explains why the phone has not buzzed for this row. Its words are true
    /// of every hold the server makes, and promise nothing. The holds: the user's own Quiet
    /// Hours, and the night hold an earnings result gets when the user never set any
    /// (22:00-07:00 their time). "Quiet hours" would send that user to a Settings toggle that
    /// reads Off, and "until morning" is false for a daytime window the user chose. No promise
    /// either ("delivered later", "not sent yet"): the wake re-checks a held row and may never
    /// send it (a figure that moved, a category turned off, the day's cap). The note goes when
    /// the row stops being held, sent or not.
    private static func footnote(for item: NotificationEventDTO) -> String {
        let note: String?
        switch item.deliveryState {
        case "deferred":  note = "held back"
        default:          note = nil
        }
        guard let note else { return item.relativeTime }
        return item.relativeTime.isEmpty ? note : "\(item.relativeTime) · \(note)"
    }

    /// Nothing has ever been sent to this account.
    @ViewBuilder
    static func emptyNotice() -> some View {
        InlineRetryNotice(
            message: "No notifications yet. Alerts about the stocks and investors you track "
                + "will show up here — even the ones you miss on your lock screen.",
            systemImage: "bell.slash",
            // Not `caution`: an empty inbox is not a failure.
            iconColor: AppColors.textMuted
        )
    }

    /// Deliberately NOT the empty state. The backend answers 503 rather than an empty 200
    /// precisely so these two can look different — "you have none" rendered over a read
    /// failure is a bug nobody reports, because it looks intentional.
    @ViewBuilder
    static func errorNotice(_ message: String, onRetry: @escaping () -> Void) -> some View {
        InlineRetryNotice(message: message, onRetry: onRetry)
    }
}
