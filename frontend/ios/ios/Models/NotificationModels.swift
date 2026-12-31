//
//  NotificationModels.swift
//  ios
//
//  DTOs for the notification inbox and user-set price alerts, plus the route type the
//  tap handler resolves a payload into.
//
//  Co-located per the model-file convention: the `Codable` DTOs and the UI-facing
//  helpers live in ONE file per feature.
//
//  ⚠️ Every DTO field below is decoded from a backend response. A field the backend
//  renames — or makes nullable — without a matching change here is a DECODE CRASH in
//  production, not a missing row. `backend/tests/test_notification_schema_parity.py`
//  is the guard rail; keep it updated in the same change as any shape edit.
//

import CryptoKit
import Foundation
import SwiftUI

// MARK: - Notification inbox

/// One row of the in-app inbox.
///
/// The backend writes a row BEFORE it attempts delivery, so this includes notifications
/// that were deferred by quiet hours or that found no registered device. That is the
/// point: a push arriving while the phone is face-down is otherwise gone forever.
struct NotificationEventDTO: nonisolated Decodable, Identifiable, Hashable, Sendable {
    let id: String
    /// `NotificationKind` key — `ticker_move`, `earnings_upcoming`, `price_alert`, …
    let kind: String
    /// Cap bucket: `watchlist` | `earnings` | `smart_money` | `price_alert` | `app` | `match`.
    ///
    /// SIX values, not five — `profile_match` is `CATEGORY_MATCH`. The list was wrong here from
    /// the day it was written, and nothing noticed because nothing read `category` at all until
    /// `ActivityFilter` below. `test_ios_alerts_badge_and_filters.py` now pins it against
    /// `notification_kinds.py`.
    let category: String
    let title: String
    let body: String
    /// The tap target, exactly as it shipped in the APNs payload — flattened to strings.
    ///
    /// The backend guarantees FLAT SCALARS here (it drops anything nested before
    /// serializing), and every consumer — `NotificationRouter` and the deep-link chain —
    /// wants a string. Decoding straight to `[String: String]`, coercing the occasional
    /// numeric, keeps the type `Hashable`/`Sendable` and removes a whole class of
    /// "what is inside this Any?" from the call sites.
    let route: [String: String]
    let createdAt: String
    let readAt: String?
    /// When the buzz went out. Hours after `createdAt` for a row held overnight, and nil for a
    /// row never delivered or an older server. Read `receivedAt`, not this.
    let sentAt: String?
    /// `sent` | `deferred` | `no_device` | `dry_run` | `failed` | `pending`.
    /// Surfaced so "I never got it" is answerable inside the app rather than from logs.
    let deliveryState: String

    enum CodingKeys: String, CodingKey {
        case id, kind, category, title, body, route
        case createdAt = "created_at"
        case readAt = "read_at"
        case sentAt = "sent_at"
        case deliveryState = "delivery_state"
    }

    nonisolated init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? "unknown"
        category = try c.decodeIfPresent(String.self, forKey: .category) ?? "unknown"
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? ""
        body = try c.decodeIfPresent(String.self, forKey: .body) ?? ""
        createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt) ?? ""
        readAt = try c.decodeIfPresent(String.self, forKey: .readAt)
        sentAt = try c.decodeIfPresent(String.self, forKey: .sentAt)
        deliveryState = try c.decodeIfPresent(String.self, forKey: .deliveryState) ?? "sent"
        route = (try? c.decode([String: RouteScalar].self, forKey: .route))?
            .compactMapValues(\.stringValue) ?? [:]
    }

    /// Decodes a single flat JSON scalar into a String.
    ///
    /// Tolerant on purpose: a route value the backend widens to a number later must not
    /// crash an older build, and a nested value must not either. Both degrade to a
    /// dropped key, which the router already handles by falling back to the inbox.
    nonisolated private struct RouteScalar: Decodable {
        let stringValue: String?

        init(from decoder: Decoder) throws {
            let c = try decoder.singleValueContainer()
            if let s = try? c.decode(String.self) { stringValue = s }
            else if let i = try? c.decode(Int.self) { stringValue = String(i) }
            else if let d = try? c.decode(Double.self) { stringValue = String(d) }
            else if let b = try? c.decode(Bool.self) { stringValue = b ? "true" : "false" }
            else { stringValue = nil }
        }
    }

    var isRead: Bool { readAt != nil }

    /// True when the buzz genuinely went out. Everything else is a row the user is
    /// seeing here FIRST, which is worth saying in the UI.
    var wasDelivered: Bool { deliveryState == "sent" }

    /// When the phone got this: the send time once it went out, else when it was decided. A
    /// row held overnight is decided at 23:30 and buzzes at 07:00, so reading `createdAt` here
    /// would show a 07:00 buzz as eight hours old.
    var receivedAt: String {
        guard wasDelivered, let sentAt, !sentAt.isEmpty else { return createdAt }
        return sentAt
    }

    /// Where a tap should land.
    var destination: NotificationRoute { NotificationRoute(payload: route) }

    // MARK: - Visual vocabulary

    /// Icon for this notification's kind.
    ///
    /// `kind` has been on the wire and decoded since the inbox shipped, and NOTHING read
    /// it — the router deliberately switches on `route` instead. That left notifications
    /// as the only rows in the Alerts tab with no icon, sitting beside `AppAlert` cards
    /// that have one, which is most of why the two looked like different apps.
    ///
    /// Glyphs are taken from `NotificationSettingsViewModel.groups`, where the same
    /// categories already have icons the user has seen — inventing a second set would
    /// mean the Notifications settings screen and the Alerts tab disagreed about what an
    /// earnings alert looks like. `price_alert` has no settings group of its own (its
    /// toggle lives under Watchlist), so it borrows the app's price-alert bell.
    ///
    /// An unknown `kind` decodes to `"unknown"` upstream and lands on the default here,
    /// so a kind added by a newer backend degrades to a neutral glyph rather than a gap.
    var iconName: String {
        switch kind {
        case "ticker_move":       return "chart.line.uptrend.xyaxis"
        case "earnings_upcoming",
             "earnings_result",
             "earnings_live":     return "calendar.badge.clock"
        case "insider_trade":     return "person.badge.key.fill"
        case "whale_13f":         return "building.columns.fill"
        case "congress_trade":    return "building.columns.fill"
        case "price_alert",
             "price_alert_split": return "bell.badge"
        // The RESEARCH TAB'S OWN GLYPH, read from `HomeTab` rather than written here a
        // second time — that is what makes "the same icon as the navigator" true by
        // construction instead of by coincidence. A tester asked for this directly.
        //
        // It also frees `sparkles` for `profile_match` alone, which sharpens the
        // vocabulary rather than blurring it: sparkles = an AI topic match the app
        // derived, magnifier = a report you asked for.
        case "research_complete": return HomeTab.research.systemIconName
        case "research_failed":   return "exclamationmark.arrow.circlepath"
        case "profile_match":     return AppSymbols.ai
        default:                  return "app.badge.fill"
        }
    }

    /// Tint for `iconName`.
    ///
    /// ⚠️ These are TEXT-role tokens, and they must stay that way. The icon is a
    /// meaningful glyph carrying the row's category — not chart furniture — so it needs
    /// the 4.5:1 bar, not the 3:1 `*Graphic` one. See the role table in
    /// `.claude/rules/ios-swiftui.md`.
    ///
    /// Deliberately NOT direction-coloured (bullish/bearish) the way `AppAlert` is: a
    /// `NotificationEventDTO` carries no direction — "Insider activity in ACHR" does not
    /// say bought or sold in any structured field — so tinting by sentiment would mean
    /// guessing, and a green icon over a sale is worse than a neutral one.
    var iconColor: Color {
        switch kind {
        case "insider_trade", "whale_13f", "congress_trade":
            return AppColors.alertOrange
        case "profile_match":
            return AppColors.alertPurple
        case "price_alert", "price_alert_split":
            return AppColors.caution
        // A failure the user paid for. `caution` and not `loss`: the credits came back,
        // so this is something to look at, not a loss to mourn — and `loss` in a feed of
        // market rows would read as a price move.
        case "research_failed":
            return AppColors.caution
        default:
            return AppColors.primaryBlue
        }
    }

    var relativeTime: String {
        guard let date = NotificationEventDTO.isoFormatter.date(from: receivedAt)
                ?? NotificationEventDTO.isoFormatterNoFraction.date(from: receivedAt)
        else { return "" }
        let formatter = RelativeDateTimeFormatter()
        formatter.unitsStyle = .abbreviated
        return formatter.localizedString(for: date, relativeTo: Date())
    }

    // Two parsers: Postgres emits fractional seconds for `timestamptz` but not always,
    // and `ISO8601DateFormatter` is strict about which one it was configured for. A
    // single formatter silently returns nil for the other shape, which would blank
    // every timestamp in the inbox.
    private static let isoFormatter: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    private static let isoFormatterNoFraction: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()
}

struct NotificationListDTO: nonisolated Decodable, Sendable {
    let items: [NotificationEventDTO]
    let unreadCount: Int
    /// Keyset cursor for the next page. `nil` = no more.
    let nextCursor: String?

    enum CodingKeys: String, CodingKey {
        case items
        case unreadCount = "unread_count"
        case nextCursor = "next_cursor"
    }
}

struct MarkNotificationsReadDTO: nonisolated Decodable, Sendable {
    let updated: Int
    let unreadCount: Int

    enum CodingKeys: String, CodingKey {
        case updated
        case unreadCount = "unread_count"
    }
}

/// `GET /users/me/notifications/lookup` — one row by `dedup_key`. `item` is null when this
/// account has no such row, a normal answer the caller treats as "keep the pushed copy".
struct NotificationLookupDTO: nonisolated Decodable, Sendable {
    let item: NotificationEventDTO?
}

extension NotificationEventDTO {
    /// Memberwise, for a row that did not come off the wire: the copy of a TAPPED PUSH that
    /// `PushedNotification.event` builds so the push door can open the very same
    /// `NotificationDetailView` the Alerts rows open. The struct's own `init(from:)` is what
    /// the network uses; this one exists only for that.
    init(
        id: String, kind: String, category: String, title: String, body: String,
        route: [String: String], createdAt: String, readAt: String?, deliveryState: String
    ) {
        self.id = id
        self.kind = kind
        self.category = category
        self.title = title
        self.body = body
        self.route = route
        self.createdAt = createdAt
        self.readAt = readAt
        self.sentAt = nil
        self.deliveryState = deliveryState
    }
}

// MARK: - A tapped push

/// A notification the user TAPPED from outside the app — the lock screen, Notification
/// Center, a banner, or its "View" action — carried from `AppDelegate.didReceive` to the one
/// place that presents it (`ContentView`).
///
/// WHY IT CARRIES THE CONTENT AND NOT JUST THE ROUTE. A push tap used to resolve straight to
/// a `NotificationRoute` and open the ticker (or report) screen, so the alert's own words
/// were gone the moment it was tapped. The developer: *"open the detail screen first, so they
/// can read the content before they decide to go any further. Not to open the ticker right
/// away."* The detail needs the title, the body and the time, which only the notification
/// content has.
///
/// ⚠️ `body` is the BANNER cut — the backend trims it to 180 chars + "…" for APNs while the
/// inbox row keeps the full text. The detail screen shows this copy at once and swaps in the
/// row fetched by `dedupKey` (`PushNotificationDetailViewModel`).
struct PushedNotification: Identifiable, Equatable, Sendable {
    /// `UNNotificationRequest.identifier` — unique per delivery, so two taps on two
    /// notifications are two different sheets.
    let id: String
    let title: String
    let body: String
    /// `NotificationKind` key; drives the icon and the kind-specific destination row.
    let kind: String
    /// `aps.category` — the backend sends the kind's thread id, which IS the category bucket.
    let category: String
    /// The other half of the backend's `(user_id, dedup_key)` unique index; the only field
    /// in a payload that names the row.
    let dedupKey: String?
    /// Every top-level SCALAR of the payload except `aps` and the recipient tag, as strings —
    /// the same flat map an inbox row's `route` is, so `AlertDestination.destinations(for:)`
    /// reads both alike.
    let route: [String: String]
    /// The account the push was SENT to (`PushRecipientTag`); nil from a server that tags none.
    /// Kept OUT of `route`, which the detail screen, its destinations and analytics all read.
    let recipientTag: String?
    /// When the phone received it. The fetched row's `created_at` replaces it once it lands.
    let deliveredAt: Date

    init(
        identifier: String, title: String, body: String,
        userInfo: [AnyHashable: Any], deliveredAt: Date
    ) {
        var flat: [String: String] = [:]
        for (rawKey, value) in userInfo {
            guard let key = rawKey as? String, key != "aps", key != PushRecipientTag.payloadKey
            else { continue }
            if let s = value as? String {
                let trimmed = s.trimmingCharacters(in: .whitespacesAndNewlines)
                if !trimmed.isEmpty { flat[key] = trimmed }
            } else if let n = value as? NSNumber {
                flat[key] = n.stringValue
            }
            // Anything nested is dropped, exactly as the inbox's `RouteScalar` drops it.
        }
        let aps = userInfo["aps"] as? [String: Any]

        self.id = identifier
        self.title = title
        self.body = body
        self.kind = flat["kind"] ?? "unknown"
        self.category = (aps?["category"] as? String) ?? (aps?["thread-id"] as? String) ?? "unknown"
        self.dedupKey = flat["dedup_key"]
        self.route = flat
        self.recipientTag = PushRecipientTag.tag(in: userInfo)
        self.deliveredAt = deliveredAt
    }

    /// The pushed copy as an inbox row, for `NotificationDetailView`.
    var event: NotificationEventDTO {
        NotificationEventDTO(
            id: "push:\(id)", kind: kind, category: category, title: title, body: body,
            route: route, createdAt: PushedNotification.iso.string(from: deliveredAt),
            readAt: nil, deliveryState: "sent"
        )
    }

    /// No fractional seconds — the shape `NotificationDetailView`'s second parser reads.
    private static let iso = ISO8601DateFormatter()
}

// MARK: - Whose push it is

// ── PUSH-RECIPIENT-PURE-BEGIN ─────────────────────────────────────────────────────────────────
// Foundation and CryptoKit only, no app type, no logger: backend/tests/test_ios_push_recipient_tag.py
// cuts out the lines between this marker and PUSH-RECIPIENT-PURE-END and runs them under
// `xcrun swift -` against the server's `push_recipient_tag` (main session, build slot).

/// The account a push was SENT to: the server tags every alert (`recipient_tag`,
/// `push_dispatch_service.push_recipient_tag`), and the app opens it only inside that account.
///
/// A digest of the account id, never the id: the payload passes through Apple. The same
/// derivation runs on both sides, so the app names its own account from the signed-in profile's
/// id, with no new field and no round trip. ⚠️ Never log a tag. Never change `of(accountId:)` in
/// place: servers and builds in the field must agree, so a new derivation needs a new payload key.
nonisolated enum PushRecipientTag {
    static let payloadKey = "recipient_tag"
    private static let domain = "caydex.push-recipient.v1:"

    /// The first 128 bits of SHA-256 over `domain` + the trimmed, lowercased id, in lowercase hex.
    static func of(accountId: String) -> String {
        let normalized = accountId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let digest = SHA256.hash(data: Data((domain + normalized).utf8))
        return digest.prefix(16).map { String(format: "%02x", $0) }.joined()
    }

    /// The tag a payload carries. nil = it carries none (a server from before the tag), so the
    /// caller's old rule decides. One that is there but unreadable comes back EMPTY: it names no
    /// account, so that push opens nowhere.
    static func tag(in userInfo: [AnyHashable: Any]) -> String? {
        guard let raw = userInfo[payloadKey] else { return nil }
        return ((raw as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    /// Whether `tag` names `accountId`. An empty id names nobody.
    static func names(_ tag: String, accountId: String) -> Bool {
        !accountId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && tag == of(accountId: accountId)
    }
}

/// Whose push it is, against the session on screen (`AppState.pushRecipient`).
nonisolated enum PushRecipientVerdict: Equatable, Sendable {
    /// The payload names no account (a server from before the tag): the old rule decides.
    case untagged
    /// Sent to the account signed in on screen.
    case signedInAccount
    /// Sent to another account: it never opens or marks anything here, and never banners or
    /// badges in the open app (iOS still shows it, with its badge, while the app is not in front).
    case anotherAccount
    /// Tagged, and no signed-in profile to compare it with yet (the sign-in wall, `.restoring`, a
    /// launch still reading it, a background launch for a notification's action).
    case unconfirmed

    /// `sentTo`: the push's tag, nil when it has none. `signedInAccount`: the id of the profile
    /// this session read with its own credential, nil when there is none.
    static func of(sentTo: String?, signedInAccount: String?) -> PushRecipientVerdict {
        guard let sentTo else { return .untagged }
        guard let account = signedInAccount,
              !account.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return .unconfirmed }
        return PushRecipientTag.names(sentTo, accountId: account) ? .signedInAccount : .anotherAccount
    }
}
// ── PUSH-RECIPIENT-PURE-END ───────────────────────────────────────────────────────────────────

// MARK: - Price alerts

enum PriceAlertKind: String, Codable, CaseIterable, Sendable {
    case above = "price_above"
    case below = "price_below"
    case percentMove = "percent_move"

    var label: String {
        switch self {
        case .above: return "Rises above"
        case .below: return "Falls below"
        case .percentMove: return "Moves by"
        }
    }

    /// `%` reads as a percentage of the previous close; the other two are dollars.
    var isPercent: Bool { self == .percentMove }
}

enum PriceAlertRepeat: String, Codable, CaseIterable, Sendable {
    case once
    case daily

    var label: String {
        switch self {
        case .once: return "Once"
        case .daily: return "Once a day"
        }
    }

    var explanation: String {
        switch self {
        case .once: return "Alerts you the first time, then turns itself off."
        case .daily: return "Alerts you at most once per trading day."
        }
    }
}

struct PriceAlertDTO: nonisolated Decodable, Identifiable, Hashable, Sendable {
    let id: String
    let ticker: String
    let assetType: String
    let kind: String
    let threshold: Double
    let repeatMode: String
    let isActive: Bool
    /// False after a fire, until the price retreats past the re-arm band. Surfaced so
    /// the sheet can explain a rule that is active but deliberately quiet — otherwise
    /// it looks broken.
    let armed: Bool
    let lastPrice: Double?
    let lastTriggeredAt: String?
    let triggerCount: Int
    let note: String?
    let createdAt: String?
    /// The ticker's confirmed delisting, the same four keys every other surface carries
    /// (delisting Phase 2, owner 2026-11-13). All nil unless the server confirmed one, and
    /// Optional so a server that predates them decodes as "not delisted".
    let listingStatus: String?
    let delistedDate: String?
    let delistedExchange: String?
    let lastTradeDate: String?
    /// Why the server is not watching this rule right now: "delisted" | nil. Computed per
    /// request, never stored — nothing on the rule changes, and it resumes on its own if the
    /// ticker trades again.
    let pausedReason: String?

    enum CodingKeys: String, CodingKey {
        case id, ticker, kind, threshold, armed, note
        case assetType = "asset_type"
        case repeatMode = "repeat_mode"
        case isActive = "is_active"
        case lastPrice = "last_price"
        case lastTriggeredAt = "last_triggered_at"
        case triggerCount = "trigger_count"
        case createdAt = "created_at"
        case listingStatus = "listing_status"
        case delistedDate = "delisted_date"
        case delistedExchange = "delisted_exchange"
        case lastTradeDate = "last_trade_date"
        case pausedReason = "paused_reason"
    }

    /// The caption a paused rule's row shows, in the bell sheet and in Tracking → Alerts.
    static let pausedDelistedCaption = "Paused: delisted"

    /// True only for `paused_reason` "delisted" (trimmed, any case). Anything else — nil, blank,
    /// a reason this build does not know — is a live rule: fail open, today's behaviour.
    ///
    /// The server writes the same word `listing_status` carries, so it is read through the ONE
    /// wire rule (`DelistedListing.from`) rather than a second copy of that word here.
    var isPausedForDelisting: Bool {
        DelistedListing.from(status: pausedReason, delistedDate: nil,
                             exchange: nil, lastTradeDate: nil) != nil
    }

    static let noLivePriceCaption = "Paused: no live price"

    /// No live quote exists for an index or a commodity (the server refuses new rules on them),
    /// so a rule saved before that refusal can never fire. `^` catches rows an older build
    /// stored as "stock".
    var hasNoLivePrice: Bool {
        Self.hasNoLivePrice(ticker: ticker, assetType: assetType)
    }

    static func hasNoLivePrice(ticker: String, assetType: String) -> Bool {
        ["index", "commodity"].contains(assetType.lowercased()) || ticker.hasPrefix("^")
    }

    /// Why the server is not watching this rule, else nil.
    var pausedCaption: String? {
        if isPausedForDelisting { return Self.pausedDelistedCaption }
        return hasNoLivePrice ? Self.noLivePriceCaption : nil
    }

    /// The ticker's delisting through the ONE wire rule every surface uses, or nil.
    var delisting: DelistedListing? {
        DelistedListing.from(status: listingStatus, delistedDate: delistedDate,
                             exchange: delistedExchange, lastTradeDate: lastTradeDate)
    }

    var alertKind: PriceAlertKind { PriceAlertKind(rawValue: kind) ?? .above }
    var repeatRule: PriceAlertRepeat { PriceAlertRepeat(rawValue: repeatMode) ?? .once }

    var thresholdLabel: String {
        alertKind.isPercent
            ? String(format: "%g%%", threshold)
            : Self.priceLabel(threshold)
    }

    /// "$1,234.50" from $1 up; below it up to 6 significant digits, never fewer than two
    /// decimals, never scientific. Two fixed decimals drew every SHIB rule as "$0.00".
    /// Mirrors the backend's `format_alert_price`, so the row and the push name one number.
    static func priceLabel(_ price: Double) -> String {
        var places = 2
        if price > 0 && price < 1 {
            places = min(max(5 - Int(floor(log10(price))), 2), 18)
        }
        let style = FloatingPointFormatStyle<Double>(locale: Locale(identifier: "en_US"))
            .precision(.fractionLength(2...places))
        return "$" + price.formatted(style)
    }

    var summary: String { "\(alertKind.label) \(thresholdLabel)" }

    /// The price is already where an above or below rule waits for it. The server fires only when
    /// the price CROSSES the line (`evaluate_alert`), so such a rule is silent until the price has
    /// gone back over it. Same edges as the server: a price at the line counts as past it. A
    /// percent rule compares the size of the move, so it never waits this way.
    static func alreadyPassed(kind: PriceAlertKind, threshold: Double, price: Double?) -> Bool {
        guard let price, price.isFinite, price > 0 else { return false }
        switch kind {
        case .above: return price >= threshold
        case .below: return price <= threshold
        case .percentMove: return false
        }
    }

    /// A one-line explanation of why a live rule might be silent right now, or nil when
    /// there is nothing to explain. Without this, "armed = false" is invisible state and
    /// the user concludes the feature is broken.
    var quietReason: String? {
        guard isActive else { return "Turned off" }
        // A paused rule's own caption says why it is quiet. "Re-arms when the price moves
        // back" would promise a move a delisted ticker cannot make.
        guard !isPausedForDelisting else { return nil }
        guard !hasNoLivePrice else { return nil }
        guard armed else { return "Already triggered — re-arms when the price moves back" }
        // `lastPrice` is the server's own last look, the one its next check starts from. Read from
        // the raw kind: a kind this build does not know must not be described as "above".
        guard let knownKind = PriceAlertKind(rawValue: kind),
              Self.alreadyPassed(kind: knownKind, threshold: threshold, price: lastPrice)
        else { return nil }
        return knownKind == .above
            ? "Already at or above. Waits for a drop below, then a rise."
            : "Already at or below. Waits for a rise above, then a drop."
    }

    /// A copy with `isActive` flipped, for `PriceAlertStore`'s optimistic toggle.
    ///
    /// The properties stay `let` deliberately — this is a decoded server row, and the only
    /// legitimate reason to change one locally is the brief optimistic window before the
    /// server's own row replaces it. An explicit copy makes that window visible at the call
    /// site instead of letting any holder mutate a DTO in place.
    func withIsActive(_ newValue: Bool) -> PriceAlertDTO {
        PriceAlertDTO(
            id: id,
            ticker: ticker,
            assetType: assetType,
            kind: kind,
            threshold: threshold,
            repeatMode: repeatMode,
            isActive: newValue,
            armed: armed,
            lastPrice: lastPrice,
            lastTriggeredAt: lastTriggeredAt,
            triggerCount: triggerCount,
            note: note,
            createdAt: createdAt,
            listingStatus: listingStatus,
            delistedDate: delistedDate,
            delistedExchange: delistedExchange,
            lastTradeDate: lastTradeDate,
            pausedReason: pausedReason
        )
    }
}

struct PriceAlertListDTO: nonisolated Decodable, Sendable {
    let items: [PriceAlertDTO]
    let maxPerUser: Int
    let maxPerTicker: Int

    enum CodingKeys: String, CodingKey {
        case items
        case maxPerUser = "max_per_user"
        case maxPerTicker = "max_per_ticker"
    }
}

struct DeletePriceAlertDTO: nonisolated Decodable, Sendable {
    let deleted: Bool
}

// MARK: - Activity filtering

/// The chip buckets on Tracking → Alerts → Activity.
///
/// WHY. A TestFlight tester: *"Activity is a very long list. Should add tags on the top (same row
/// as Activity), just like in the Report tab."* Activity is two concatenated families — roll-up
/// `AppAlert` cards and delivered `NotificationEventDTO` rows — so a chip has to mean something on
/// BOTH, which is what the two `bucket(for:)` overloads below are for.
///
/// Buckets key off `category`, not `kind`: `category` is the coarse grouping the backend already
/// maintains (it is the daily-cap bucket), so a NEW kind lands in the right chip with no client
/// change. `kind` would need an entry per kind, added by hand, every time.
enum ActivityFilter: String, CaseIterable, Identifiable, Hashable, Sendable {
    case prices
    case earnings
    case smartMoney
    case reports

    var id: String { rawValue }

    var label: String {
        switch self {
        case .prices:     return "Prices"
        case .earnings:   return "Earnings"
        case .smartMoney: return "Smart Money"
        case .reports:    return "Reports"
        }
    }

    /// Text-role accent (4.5:1) — the chip's ink when unselected, and its resting tint at 0.15.
    ///
    /// These are chosen for legibility as a set, the way the Reports tab's persona accents are.
    /// They are deliberately NOT claimed to equal `NotificationEventDTO.iconColor` for every row
    /// in the bucket, because two buckets contain kinds that disagree: `.prices` holds
    /// `price_alert` (caution) alongside `ticker_move` (primaryBlue), and `.reports` holds
    /// `profile_match` (alertPurple) alongside `research_complete` (primaryBlue). Asserting a
    /// parity that only holds for half the rows would be a guard that lies.
    var accent: Color {
        switch self {
        case .prices:     return AppColors.caution
        case .earnings:   return AppColors.primaryBlue
        case .smartMoney: return AppColors.alertOrange
        case .reports:    return AppColors.alertPurple
        }
    }

    /// Fill-role colour for the SELECTED state, carrying `AppColors.textOnAccent`.
    ///
    /// ⚠️ Must always be a `*Fill` token, never the `accent` above. A text-role token used as a
    /// saturated fill puts white ink at ~2.3–2.8:1 in dark — see the fill/ink table in
    /// `AppTheme.swift`. The two halves move together.
    var accentFill: Color {
        switch self {
        case .prices:     return AppColors.cautionFill
        case .earnings:   return AppColors.primaryFill
        case .smartMoney: return AppColors.alertOrangeFill
        case .reports:    return AppColors.alertPurpleFill
        }
    }

    /// Bucket for a delivered notification, or `nil` when its category is unknown to this build.
    ///
    /// ⚠️ Every `CATEGORY_*` in `backend/app/services/notification_kinds.py` must appear here;
    /// `test_ios_alerts_badge_and_filters.py` fails the build otherwise. `nil` therefore only
    /// happens when the BACKEND is ahead of the client — and `admits` fails OPEN on it, so an
    /// unrecognised row stays visible under every filter rather than silently disappearing.
    static func bucket(forCategory category: String) -> ActivityFilter? {
        switch category {
        case "price_alert", "watchlist": return .prices
        case "earnings":                 return .earnings
        case "smart_money":              return .smartMoney
        case "app", "match":             return .reports
        default:                         return nil
        }
    }

    /// Bucket for a digest roll-up card.
    ///
    /// `.earnings` and `.market` are `isUpcoming`, so they render in the Upcoming section and
    /// never reach a filtered list — mapped anyway so the switch stays exhaustive and a future
    /// re-split of the sections cannot silently drop them.
    static func bucket(forRollup alert: AppAlert) -> ActivityFilter? {
        switch alert {
        case .whaleTrade, .analystRating, .insiderTransaction: return .smartMoney
        case .earnings:                                        return .earnings
        case .market:                                          return nil
        }
    }

    /// UserDefaults key for the persisted chip selection.
    ///
    /// Declared HERE, beside the values it encodes, so the writer (`AlertsTabContent`) and the
    /// clearer (`AppState.discardDataForEndedSession`) cannot drift apart on a string literal.
    static let storageKey = "activity_filters"

    /// Encode a selection for `@AppStorage`.
    ///
    /// Iterates `allCases` rather than the Set so the order is STABLE. A `Set`'s iteration
    /// order is not, and joining it directly would rewrite the stored string — and wake every
    /// `@AppStorage` reader — on writes that changed nothing.
    static func encode(_ selection: Set<ActivityFilter>) -> String {
        allCases.filter { selection.contains($0) }.map(\.rawValue).joined(separator: ",")
    }

    /// Decode a persisted selection, dropping anything this build no longer knows.
    ///
    /// Tolerant on purpose: a bucket renamed or removed in a later version must degrade to
    /// "not selected", never to a crash or to a filter nobody can clear.
    static func decode(_ raw: String) -> Set<ActivityFilter> {
        Set(raw.split(separator: ",").compactMap { ActivityFilter(rawValue: String($0)) })
    }

    /// The chips in the places they already have on screen: one whose rows are gone leaves, a new
    /// one joins at the END. In the fixed order above, a chip that arrived with a later page slid
    /// in between the others, under the finger of whoever was about to tap one.
    static func keepingPlaces(
        _ shown: [ActivityFilter], available: [ActivityFilter]
    ) -> [ActivityFilter] {
        shown.filter { available.contains($0) } + available.filter { !shown.contains($0) }
    }

    /// Does `selection` admit a notification in `category`? Empty selection admits everything.
    static func admits(_ selection: Set<ActivityFilter>, category: String) -> Bool {
        guard !selection.isEmpty else { return true }
        guard let bucket = bucket(forCategory: category) else { return true }
        return selection.contains(bucket)
    }

    /// Does `selection` admit this roll-up? Empty selection admits everything.
    static func admits(_ selection: Set<ActivityFilter>, rollup: AppAlert) -> Bool {
        guard !selection.isEmpty else { return true }
        guard let bucket = bucket(forRollup: rollup) else { return true }
        return selection.contains(bucket)
    }
}
