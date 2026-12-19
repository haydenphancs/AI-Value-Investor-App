//
//  AlertDestination.swift
//  ios
//
//  Where an alert can take you, and how to decide that from the alert itself.
//

import SwiftUI

/// One "go here" option offered by an alert's detail screen.
///
/// WHY THIS EXISTS. A tester: *"It should open a screen to show the reason or detail of information
/// first, then users want to go to that ticker or else. This screen should open news tab or
/// financial tab or holder tab or whale tab profile depends on the activity information."*
///
/// Both halves of Activity needed the same answer — the digest cards and the notification rows —
/// so the choice of destinations is modelled once, here, rather than twice in two screens that
/// would drift. `AlertDestinationRow` renders one; `NotificationDetailView` and `AlertDetailView`
/// both consume the lists built below.
struct AlertDestination: Identifiable, Hashable {
    let label: String
    let systemImage: String
    let target: Target

    enum Target: Hashable {
        case ticker(symbol: String, assetType: MarketTickerType, destination: TickerDestination)
        case whale(id: String)
        case report(ticker: String, persona: String?, reportId: String?)
        /// One report's live results (`EarningsLiveScreen`). `reportDate` is "YYYY-MM-DD".
        /// `destinations(for:)` offers this only for a row with a date the endpoint still serves.
        case earningsLive(ticker: String, reportDate: String?)
        /// The Updates TAB on this ticker's chip — a price move's "Read the news" (owner,
        /// 2026-11-27). Never presented in a cover: `AlertDestinationCover` hands it to the shell
        /// (`AppState.pendingUpdatesFocus`), which switches tabs the way a widget tap does. A
        /// ticker the plan locks opens the Updates upgrade sheet; one that is not a chip at all
        /// falls back to its detail screen (`UpdatesTickerFocus.fallback`).
        case updates(symbol: String, assetType: MarketTickerType)
    }

    var id: String { "\(label)|\(systemImage)|\(String(describing: target))" }

    /// The screen-dispatch route for this destination, or nil for one that is not a
    /// `NotificationRoute` family (the whale profile).
    ///
    /// Exists so both detail screens push through `NotificationRouteContent` — the ONE five-way
    /// asset switch — instead of re-deriving "which of the five detail screens is this".
    var route: NotificationRoute? {
        switch target {
        case .ticker(let symbol, let assetType, let destination):
            return .ticker(symbol: symbol, assetType: assetType, destination: destination)
        case .report(let ticker, let persona, let reportId):
            return .report(id: reportId ?? "", ticker: ticker, persona: persona)
        case .whale, .earningsLive, .updates:
            return nil
        }
    }

    /// The Updates focus this destination asks for, or nil for one that opens in a cover.
    ///
    /// The fallback is where a ticker that is not one of the user's chips lands: its detail
    /// screen on the News tab — stock, crypto and ETF (owner, 2026-11-27: "apply for crypto
    /// also … ETF too"), the screens that have one and take it (`NotificationRouteContent`).
    /// An index or commodity opens its own default screen.
    var updatesFocus: UpdatesTickerFocus? {
        guard case .updates(let symbol, let assetType) = target else { return nil }
        let hasNewsTab: Bool = {
            switch assetType {
            case .stock, .crypto, .etf: return true
            case .index, .commodity:    return false
            }
        }()
        return UpdatesTickerFocus(
            symbol: symbol,
            assetType: assetType,
            fallback: hasNewsTab ? TickerDestination(tab: .news, section: nil) : .default
        )
    }
}

// MARK: - Building the list for a delivered notification

extension AlertDestination {

    /// Whether a notification announces a finished REPORT.
    ///
    /// ONE rule, read by every place that treats a report differently — the destination list,
    /// the direct open, and the Alerts row grouping — so no two of them can disagree about which
    /// rows are reports.
    ///
    /// Honours the route the backend DECLARED (`route["route"] == "report"`, what the push payload
    /// carries), with the kind as a fallback for rows written before the dispatcher emitted it.
    /// `research_failed` is NOT a report: no report exists to open.
    static func isReport(_ item: NotificationEventDTO) -> Bool {
        item.route["route"] == "report" || item.kind == "research_complete"
    }

    /// Where a tap on this notification goes WITHOUT a detail screen first, or `nil` to show the
    /// detail. Reports open here; an earnings RESULT opens its live results through
    /// `liveResultsDestination(for:)`, which both doors try right after this one.
    ///
    /// WHY REPORTS SKIP THE DETAIL. The developer, 2026-09-23: *"for 'reports' only, it will open
    /// the report right away, no need to open a screen."* A report alert's whole content is "your
    /// analysis is ready"; the detail screen repeated that and put the report one tap further
    /// away. Every other kind carries information worth reading first (a catalyst, a filing, an
    /// earnings surprise), which is why the detail exists at all.
    ///
    /// Both doors — an Alerts row (`NotificationInboxSection`) and a tapped push (`ContentView`) —
    /// call THIS, so a report can never open directly from one and via the detail from the other.
    ///
    /// Only when the report is reachable: no ticker means no report destination, so that row
    /// falls back to the detail rather than to nothing.
    static func directDestination(for item: NotificationEventDTO) -> AlertDestination? {
        guard isReport(item) else { return nil }
        return destinations(for: item).first { destination in
            if case .report = destination.target { return true }
            return false
        }
    }

    /// An earnings RESULT's live results, opened WITHOUT the detail screen first, or `nil`.
    ///
    /// Owner 2026-12-03: a tapped "CRM results are out" opened a screen that repeated the banner
    /// and put the figures one tap away — "it should open the Earnings Results right away … only
    /// for the earnings results". So `earnings_result` / `earnings_live` skip the detail; every
    /// other kind (an upcoming report included) keeps it.
    ///
    /// Picked out of `destinations(for:)`, never built here, so the same date floor applies: a
    /// row with no `report_date`, or one older than the endpoint still serves, has no live
    /// results to open and returns nil — the detail opens, with its "Open" and "See the numbers".
    ///
    /// Both doors — an Alerts row (`NotificationInboxSection`) and a tapped push (`ContentView`)
    /// — call it as `directDestination(for:) ?? liveResultsDestination(for:)`, so the two never
    /// disagree.
    static func liveResultsDestination(for item: NotificationEventDTO) -> AlertDestination? {
        guard isEarningsResult(item.kind) else { return nil }
        return destinations(for: item).first { destination in
            if case .earningsLive = destination.target { return true }
            return false
        }
    }

    /// The destinations a notification row offers, in the order they should be shown.
    static func destinations(for item: NotificationEventDTO) -> [AlertDestination] {
        let route = item.route
        let symbol = (route["ticker"] ?? "").uppercased()
        let assetType = NotificationRoute.assetType(from: route["asset_type"])
        var out: [AlertDestination] = []

        // The report leads for `research_complete`, because the body literally says "tap to read
        // the full report" — and until this change it opened the ticker screen instead.
        //
        // ⚠️ HONOUR THE ROUTE THE BACKEND DECLARED, not just the kind.
        //
        // `route["route"]` is the family the dispatcher wrote, and it is what the PUSH path
        // reads (`NotificationRoute.init(payload:)`). This screen read only `kind`, so the two
        // taps on the same notification derived "is this a report?" by different rules — the
        // shape that lets a route work on one path and silently open the wrong screen on the
        // other. A new report-family kind would have routed correctly from a banner and landed
        // on the ticker from the inbox, which is exactly the bug this block was added to fix.
        //
        // The kind check stays as a fallback: rows written before the dispatcher emitted
        // `route` are still inside the inbox's retention window (90 days).
        if isReport(item), !symbol.isEmpty {
            out.append(AlertDestination(
                label: "Read the full report",
                systemImage: "doc.text",
                target: .report(
                    ticker: symbol,
                    persona: route["persona"],
                    reportId: route["report_id"]
                )
            ))
        }

        guard !symbol.isEmpty else { return out }

        // An earnings result leads with its own live results — the figures the banner was
        // about, estimate vs actual — before the ticker screen.
        //
        // ONLY while the endpoint serves that report. It answers 400 for a date before the first
        // of its `sheet_days`, two trading days back (`MarketHoursUtil.liveResultsFloorKey`):
        // the live days and the trading day before them, so a result held for the user's
        // morning still opens on the day it wakes. The inbox keeps a row for 90 days, and a row
        // with no date would be answered with some other report. Both keep "Open" and "See the
        // numbers", which show that quarter's figures. Keyed on the route's date, never
        // `createdAt`: a pushed copy's `createdAt` is its delivery time.
        if isEarningsResult(item.kind), let reportDate = route["report_date"],
           reportDate >= MarketHoursUtil.liveResultsFloorKey() {
            out.append(AlertDestination(
                label: "See live results",
                systemImage: "bolt.horizontal.circle",
                target: .earningsLive(ticker: symbol, reportDate: reportDate)
            ))
        }

        out.append(AlertDestination(
            label: "Open \(symbol)",
            systemImage: "chart.line.uptrend.xyaxis",
            target: .ticker(symbol: symbol, assetType: assetType, destination: .default)
        ))

        // A price move's news lives on the Updates tab, on that ticker's chip, where its
        // Insights card and coverage are (owner, 2026-11-27) — not on the ticker screen's News
        // tab, which is where this row used to go. Every asset type: Updates chips are not
        // stock-only, and a ticker that is not a chip falls back to its own detail screen.
        if item.kind == "ticker_move" {
            out.append(AlertDestination(
                label: "Read the news",
                systemImage: "newspaper",
                target: .updates(symbol: symbol, assetType: assetType)
            ))
        }

        // ⚠️ STOCK ONLY. Only `TickerDetailView` accepts a `TickerDestination`; the crypto, ETF,
        // index and commodity screens take a bare symbol and silently ignore a tab they do not
        // have. Offering "Financials" on a BTC alert would be a control that lies — it would open
        // the same screen as the row above it and look like a bug in the tab bar.
        if assetType == .stock, let tab = tabDestination(forKind: item.kind) {
            out.append(AlertDestination(
                label: tab.label,
                systemImage: tab.systemImage,
                target: .ticker(symbol: symbol, assetType: .stock, destination: tab.destination)
            ))
        }

        // The investor the alert is ABOUT. Present only on notifications written after the sender
        // started carrying `whale_id`; older rows fall back to the Holders destination above,
        // which is why that one is not conditional on this.
        if let whaleId = route["whale_id"], !whaleId.isEmpty {
            out.append(AlertDestination(
                label: "View investor profile",
                systemImage: "person.crop.circle",
                target: .whale(id: whaleId)
            ))
        }

        return out
    }

    /// The two kinds that announce a report's RESULTS (`earnings_result`, `earnings_live`).
    static func isEarningsResult(_ kind: String) -> Bool {
        kind == "earnings_result" || kind == "earnings_live"
    }

    /// The extra tab this KIND of alert is about, beyond the ticker's default screen.
    ///
    /// ⚠️ Every kind registered in `backend/app/services/notification_kinds.py` must have an arm
    /// here, even the ones that return nil. `test_ios_alerts_badge_and_filters.py` fails the build
    /// otherwise — a kind that silently falls through to `default` is an alert whose detail screen
    /// offers a generic "Open TICKER" when it could have landed on the exact tab the alert is
    /// about, and nothing on screen would ever look wrong.
    static func tabDestination(
        forKind kind: String
    ) -> (label: String, systemImage: String, destination: TickerDestination)? {
        switch kind {
        case "ticker_move":
            // No ticker TAB: its "Read the news" opens the Updates tab instead, added in
            // `destinations(for:)` (owner, 2026-11-27).
            return nil
        case "earnings_upcoming", "earnings_result", "earnings_live":
            return ("See the numbers", "chart.bar.doc.horizontal",
                    TickerDestination(tab: .financials, section: nil))
        case "insider_trade":
            return ("Insider activity", "person.badge.key.fill",
                    TickerDestination(tab: .holders, section: .insiders))
        case "whale_13f":
            return ("Institutional holders", "building.columns.fill",
                    TickerDestination(tab: .holders, section: .institutions))
        case "congress_trade":
            return ("Congress trades", "building.columns.fill",
                    TickerDestination(tab: .holders, section: .congress))
        // Deliberately no extra tab: these are about the ticker as a whole, or about something
        // that is not on the ticker screen at all.
        case "price_alert", "price_alert_split", "research_complete", "research_failed", "profile_match":
            return nil
        default:
            return nil
        }
    }
}

// MARK: - Building the list for a digest roll-up item

extension AlertDestination {

    /// Where one ROW of a digest card should lead.
    ///
    /// A roll-up spans several tickers ("AAPL, CRM and 2 more"), so the destination belongs to the
    /// item, not to the card — a single action at the bottom could only ever mean one of them.
    ///
    /// Always `.stock`: 13F filings, Form 4s, analyst ratings and earnings are equity-only.
    ///
    /// `isCongress`: a whale card also carries members' disclosures. Those lead to the Congress
    /// section, as the `congress_trade` notification does, not to the 13F holders.
    static func destinations(
        forRollupItem ticker: String,
        in alert: AppAlert,
        isCongress: Bool = false
    ) -> [AlertDestination] {
        let symbol = ticker.uppercased()
        guard !symbol.isEmpty else { return [] }

        var out: [AlertDestination] = [
            AlertDestination(
                label: "Open \(symbol)",
                systemImage: "chart.line.uptrend.xyaxis",
                target: .ticker(symbol: symbol, assetType: .stock, destination: .default)
            )
        ]

        let tab: (String, String, TickerDestination)? = {
            switch alert {
            case .whaleTrade where isCongress:
                return ("Congress trades", "building.columns.fill",
                        TickerDestination(tab: .holders, section: .congress))
            case .whaleTrade:
                return ("Institutional holders", "building.columns.fill",
                        TickerDestination(tab: .holders, section: .institutions))
            case .insiderTransaction:
                return ("Insider activity", "person.badge.key.fill",
                        TickerDestination(tab: .holders, section: .insiders))
            case .analystRating:
                // Wall Street targets and rating history live on Analysis, not Holders.
                return ("Analyst view", "chart.xyaxis.line",
                        TickerDestination(tab: .analysis, section: nil))
            case .earnings:
                return ("See the numbers", "chart.bar.doc.horizontal",
                        TickerDestination(tab: .financials, section: nil))
            case .market:
                return nil
            }
        }()

        if let tab {
            out.append(AlertDestination(
                label: tab.0,
                systemImage: tab.1,
                target: .ticker(symbol: symbol, assetType: .stock, destination: tab.2)
            ))
        }
        return out
    }
}
