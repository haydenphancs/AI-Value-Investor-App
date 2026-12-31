//
//  PriceAlertsSheet.swift
//  ios
//
//  The bell in the ticker header opens this: set a price target, see the ones you have.
//
//  This is the first notification in the app a user asks for BY NAME — everything else is
//  something the system decided was interesting. That is why it is the only kind delivered
//  `time-sensitive` (it pierces Focus) and the only one exempt from quiet hours: an alert
//  that arrives after the move is over is worthless.
//
//  The list here and the "Price Alerts" section in Tracking → Alerts are the SAME rows, read
//  from the same `PriceAlertStore` — so creating one here shows up there immediately, and the
//  bell that opened this sheet badges the moment it exists.
//

import SwiftUI
import UserNotifications

struct PriceAlertsSheet: View {
    @Environment(\.dismiss) private var dismiss
    /// The draft form only.
    @StateObject private var viewModel: PriceAlertsViewModel
    /// The rows, shared with Tracking → Alerts and with the header bell.
    @ObservedObject private var store = PriceAlertStore.shared

    /// iOS's notification permission, read on appear and re-read after we ask.
    ///
    /// THIS SCREEN IS THE HIGHEST-INTENT MOMENT IN THE PRODUCT for that permission — the user
    /// is typing "tell me when ORCL hits $147" — and until now it neither asked nor admitted
    /// it could not deliver. The onboarding prompt is gated on finishing the flow AND picking
    /// a ticker (`OnboardingView.finish`), which is a defensible choice — iOS asks once, so a
    /// wasted prompt is permanent — but it left no second chance: Skip, or pick nothing, and
    /// the app never asks again. Anyone who installed before that flow existed already has
    /// `has_completed_onboarding = true` and never saw it at all. Measured consequence: 1 of
    /// 16 production users had a device token.
    @State private var permission: UNAuthorizationStatus = .notDetermined

    /// Settings → Notifications → "My Price Alerts". Off means the server sends nothing for any
    /// rule here, so the sheet has to say so. `@AppStorage` redraws when a settings sync lands.
    @AppStorage("notify_price_alerts") private var priceAlertsEnabled: Bool =
        NotificationsSettingsView.preferenceDefaults["notify_price_alerts"] ?? true

    /// The ticker is CONFIRMED delisted (delisting Phase 2, owner 2026-11-13): its price no
    /// longer moves, so a new alert could never fire and the server refuses one. The add form
    /// gives way to a notice saying so; existing rules stay listed, shown paused by their rows.
    /// Only the stock detail screen knows this today; every other caller keeps the default.
    private let isDelisted: Bool

    /// The price on the screen that opened this sheet. nil when it is not known: the form then
    /// leaves it out, and never says a rule is already past its line.
    private let currentPrice: Double?

    @FocusState private var isThresholdFocused: Bool

    /// The number once no key has come for a moment, nil while it is being typed. On the way to
    /// 350 the field holds 3 and 35, and what is true of those must not come up below it.
    @State private var restedThreshold: String?

    init(ticker: String, assetType: String = "stock", currentPrice: Double? = nil,
         isDelisted: Bool = false) {
        self.currentPrice = currentPrice
        self.isDelisted = isDelisted
        _viewModel = StateObject(
            wrappedValue: PriceAlertsViewModel(ticker: ticker, assetType: assetType)
        )
    }

    var body: some View {
        NavigationStack {
            ZStack {
                AppColors.background
                    .ignoresSafeArea()

                ScrollView(showsIndicators: false) {
                    VStack(alignment: .leading, spacing: AppSpacing.xl) {
                        // Only when DENIED. `.notDetermined` is handled by asking after the
                        // first successful create instead — a pre-emptive CTA here would
                        // compete with the button the user actually came to press.
                        if permission == .denied {
                            NotificationPermissionBanner(status: permission) {}
                        }
                        if hasNoLivePrice {
                            noLivePriceNotice
                        } else {
                            if !priceAlertsEnabled {
                                preferenceOffNotice
                            }
                            createSection
                        }
                        existingSection
                    }
                    .padding(.horizontal, AppSpacing.lg)
                    .padding(.top, AppSpacing.md)
                    .padding(.bottom, AppSpacing.xxxl)
                }
                .scrollDismissesKeyboard(.interactively)
            }
            .navigationTitle("\(viewModel.ticker) Alerts")
            .navigationBarTitleDisplayMode(.inline)
            .toolbarBackground(AppColors.background, for: .navigationBar)
            .toolbarBackground(.visible, for: .navigationBar)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Done") { dismiss() }
                        .font(AppTypography.bodyEmphasis)
                        .foregroundColor(AppColors.primaryBlue)
                }
                // The number pad has no key that closes it, and it covers the alerts below.
                ToolbarItemGroup(placement: .keyboard) {
                    Spacer()
                    Button {
                        isThresholdFocused = false
                    } label: {
                        Image(systemName: "keyboard.chevron.compact.down")
                            .foregroundColor(AppColors.primaryBlue)
                    }
                    .accessibilityLabel("Hide keyboard")
                }
            }
            .task {
                await viewModel.load()
                await refreshPermission()
            }
            // Re-read on return from iOS Settings, so the banner clears without a re-entry.
            .onReceive(NotificationCenter.default.publisher(
                for: UIApplication.willEnterForegroundNotification
            )) { _ in
                Task { await refreshPermission() }
            }
        }
    }

    // MARK: - Create

    private func refreshPermission() async {
        permission = await UNUserNotificationCenter.current().notificationSettings()
            .authorizationStatus
    }

    /// Ask iOS, but only when it has never been asked.
    ///
    /// Mirrors `NotificationSettingsViewModel.requestPermissionIfNeeded`: calling this while
    /// `.denied` is a silent no-op that would leave the screen looking identical to the
    /// granted case. Denied users get the banner above instead, which sends them to Settings.
    private func requestPermissionIfNeeded() async {
        guard permission == .notDetermined else { return }
        // AWAIT the answer. Sleeping a fixed 500ms and re-reading was wrong: the prompt is
        // modal and a person takes seconds to read it, so the re-read observed
        // `.notDetermined` and the denial warning never appeared. Caught on the simulator.
        await PushNotificationManager.shared.requestAuthorizationResult()
        await refreshPermission()
    }

    /// An index or commodity has no live quote for the server to watch, and it refuses the rule.
    private var hasNoLivePrice: Bool {
        PriceAlertDTO.hasNoLivePrice(ticker: viewModel.ticker, assetType: viewModel.assetType)
    }

    private var noLivePriceNotice: some View {
        InlineRetryNotice(message: "Price alerts aren't available for indexes and commodities. "
                              + "You can set one on any stock, ETF or crypto.",
                          systemImage: "bell.slash", iconColor: AppColors.textMuted)
    }

    private var preferenceOffNotice: some View {
        InlineRetryNotice(message: "My Price Alerts is off in your notification settings, "
                              + "so these alerts won't reach you.",
                          systemImage: "bell.slash",
                          retryTitle: "Turn On",
                          onRetry: turnOnPriceAlerts)
    }

    /// The settings screen's own path (`NotificationSettingsViewModel.setToggle`): write, then
    /// push in the same step. Writing alone would clear the notice while the server still
    /// suppresses the alerts.
    private func turnOnPriceAlerts() {
        UserDefaults.standard.set(true, forKey: "notify_price_alerts")
        SettingsSyncManager.shared.push()
    }

    /// The add form, or — for a delisted ticker — the notice that takes its place.
    @ViewBuilder
    private var createSection: some View {
        if isDelisted {
            delistedNotice
        } else {
            createCard
        }
    }

    /// Information, not a failure: a muted icon and no action. The server refuses a new rule
    /// on a delisted ticker anyway; this says why before the user types a number.
    private var delistedNotice: some View {
        InlineRetryNotice(
            message: "Price alerts are paused — \(viewModel.ticker) is delisted, "
                + "so its price no longer moves.",
            systemImage: "bell.slash",
            iconColor: AppColors.textMuted
        )
    }

    /// A price the form may show and compare against, else nil.
    private var shownPrice: Double? {
        guard let currentPrice, currentPrice.isFinite, currentPrice > 0 else { return nil }
        return currentPrice
    }

    /// The price of a stock or a fund is the regular session's. Once that is over it is the last
    /// close, and the page behind can show a newer after-hours price. A coin trades all the time.
    private var priceIsLive: Bool {
        viewModel.assetType.lowercased() == "crypto" || MarketHoursUtil.isRegularSessionOpen()
    }

    private var thresholdPlaceholder: String {
        if viewModel.draftKind.isPercent { return "5" }
        guard let shownPrice else { return "0.00" }
        return PriceAlertDTO.priceLabel(shownPrice).replacingOccurrences(of: "$", with: "")
    }

    /// The server fires only when the price CROSSES the line. A line the price has already passed
    /// is allowed, but it says up front what the alert will wait for: it looked broken instead.
    private var waitingExplanation: String? {
        guard restedThreshold == viewModel.draftThreshold else { return nil }
        guard let threshold = viewModel.parsedThreshold,
              PriceAlertDTO.alreadyPassed(kind: viewModel.draftKind, threshold: threshold, price: shownPrice)
        else { return nil }
        let line = PriceAlertDTO.priceLabel(threshold)
        let subject = priceIsLive ? viewModel.ticker : "The last close"
        if viewModel.draftKind == .above {
            return "\(subject) is already at or above \(line). "
                + "This alert waits until the price drops below that, then rises to it again."
        }
        return "\(subject) is already at or below \(line). "
            + "This alert waits until the price rises above that, then falls to it again."
    }

    /// A percent rule is a level, not a crossing, so it can fire at the server's next check. For a
    /// stock or a fund there is none at night or on a weekend, and by the next morning the move is
    /// yesterday's. A coin has no daily close: its change covers the last 24 hours.
    private var percentExplanation: String {
        if viewModel.assetType.lowercased() == "crypto" {
            return "Measured over the last 24 hours. "
                + "If the price has already moved this much, the alert can come right away."
        }
        return "Measured from the previous close. Between 4 AM and 8 PM ET on a trading day, "
            + "if today's move is already this big, the alert can come right away."
    }

    /// Under the field: the price it is held against, and what the rule being typed will do.
    @ViewBuilder
    private var thresholdHints: some View {
        if viewModel.draftKind.isPercent {
            Text(percentExplanation)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
        } else {
            if let shownPrice {
                Text("\(priceIsLive ? "Current price" : "Last close"): \(PriceAlertDTO.priceLabel(shownPrice))")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            }
            if let waitingExplanation {
                Text(waitingExplanation)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.caution)
            }
        }
    }

    private var createCard: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            Text("Alert me when")
                .font(AppTypography.bodyEmphasis)
                .foregroundColor(AppColors.textPrimary)

            Picker("Condition", selection: $viewModel.draftKind) {
                ForEach(PriceAlertKind.allCases, id: \.self) { kind in
                    Text(kind.label).tag(kind)
                }
            }
            .pickerStyle(.segmented)

            HStack(spacing: AppSpacing.sm) {
                Text(viewModel.draftKind.isPercent ? "%" : "$")
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.textSecondary)

                TextField(thresholdPlaceholder, text: $viewModel.draftThreshold)
                    .keyboardType(.decimalPad)
                    .focused($isThresholdFocused)
                    .font(AppTypography.body)
                    .foregroundColor(AppColors.textPrimary)
                    // The placeholder is a number, so it cannot name the field for VoiceOver.
                    .accessibilityLabel(viewModel.draftKind.isPercent ? "Percent" : "Price")
            }
            .padding(AppSpacing.md)
            .background(
                RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                    // A field INSIDE a card must use the nested fill: sharing the parent's
                    // fill measures 1.00:1 against it in dark mode and the control vanishes.
                    .fill(AppColors.cardBackgroundNested)
            )
            .task(id: viewModel.draftThreshold) {
                let typed = viewModel.draftThreshold
                restedThreshold = nil
                try? await Task.sleep(for: .milliseconds(600))
                guard !Task.isCancelled else { return }     // the next key came
                restedThreshold = typed
            }

            thresholdHints

            Picker("Repeat", selection: $viewModel.draftRepeat) {
                ForEach(PriceAlertRepeat.allCases, id: \.self) { mode in
                    Text(mode.label).tag(mode)
                }
            }
            .pickerStyle(.segmented)

            Text(viewModel.draftRepeat.explanation)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)

            Button {
                // Closed on Add, so the new alert is not created behind the number pad.
                isThresholdFocused = false
                Task {
                    // Ask ONLY after a rule exists. The prompt is one-shot, so spending it on
                    // a failed create — or before the user has committed to anything — is how
                    // a permanent denial happens.
                    if await viewModel.create() {
                        await requestPermissionIfNeeded()
                    }
                }
            } label: {
                Text(viewModel.isSaving ? "Saving…" : "Add Alert")
                    .font(AppTypography.bodyEmphasis)
                    // On a saturated fill: `textOnAccent`, never `.white`.
                    .foregroundColor(AppColors.textOnAccent)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, AppSpacing.md)
                    .background(
                        RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                            // ALWAYS the accent fill. Swapping in `textMuted` for the
                            // disabled state put `textOnAccent` at 2.54:1 in dark — the
                            // fill/ink pair has to change TOGETHER or not at all, so the
                            // disabled look comes from opacity on the whole control.
                            .fill(AppColors.primaryFill)
                    )
            }
            .buttonStyle(.plain)
            .disabled(!viewModel.canSave)
            .opacity(viewModel.canSave ? 1 : 0.4)

            // A disabled button with no reason is indistinguishable from a broken one.
            if viewModel.atCap {
                Text("You can have \(viewModel.maxPerTicker) alerts on \(viewModel.ticker). "
                     + "Remove one to add another.")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.caution)
            } else if viewModel.atAccountCap {
                Text("You have \(viewModel.maxPerUser) active alerts, the most an account can have. "
                     + "Turn one off or delete it to add another.")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.caution)
            }
        }
        .padding(AppSpacing.lg)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.large)
                .cardFill()
        )
        .cardBorder(cornerRadius: AppCornerRadius.large)
    }

    // MARK: - Existing

    @ViewBuilder
    private var existingSection: some View {
        let alerts = store.alerts(for: viewModel.ticker, assetType: viewModel.assetType)
        switch store.state {
        case .loading:
            ProgressView().tint(AppColors.textSecondary)
                .frame(maxWidth: .infinity)

        case .error(let message):
            Text(message)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.caution)

        // Inherited from the store rather than reimplemented: a guest tapping the bell used to
        // get `AppError`'s raw string, because this sheet had no auth guard of its own.
        case .signedOut:
            Text("Sign in to set price alerts.")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)

        case .reconnecting:
            Text("Reconnecting…")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)

        case .loaded where alerts.isEmpty:
            Text("No alerts on \(viewModel.ticker) yet.")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)

        case .loaded:
            VStack(alignment: .leading, spacing: AppSpacing.sm) {
                Text("Your alerts")
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.textPrimary)

                // Self-carded rows (`ActivityRow`), so no group wrapper — nesting a
                // card in a card measures 1.00:1 in dark and the rows disappear.
                VStack(spacing: AppSpacing.md) {
                    ForEach(alerts) { alert in
                        PriceAlertRuleRow(
                            alert: alert,
                            onToggle: { Task { await viewModel.toggleActive(alert) } },
                            onDelete: { Task { await viewModel.delete(alert) } }
                        )
                    }
                }

                // Answers the question the tester actually asked — "how do users know they
                // are the same?" The bell badge is the implicit signal; this is the stated one.
                Text("These also show in Tracking → Alerts.")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            }
        }
    }
}

#Preview {
    PriceAlertsSheet(ticker: "AAPL", currentPrice: 345.67)
}

#Preview("Index") {
    PriceAlertsSheet(ticker: "^GSPC", assetType: "index")
}

#Preview("Delisted") {
    PriceAlertsSheet(ticker: "ROKU", isDelisted: true)
}
