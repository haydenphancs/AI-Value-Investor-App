//
//  PortfolioDigestModels.swift
//  ios
//
//  The weekly AI portfolio summary (owner 2026-12-10: Pro/Max only, built switched OFF until
//  counsel approves — `PORTFOLIO_DIGEST_ENABLED`):
//  `GET /api/v1/portfolios/{id}/digest` reads it (never generates), `POST` writes it on an
//  explicit tap. Backend contract: `backend/app/schemas/portfolio_digest.py`.
//
//  Every content outcome is a 200 body whose `status` says what happened. The status is decoded
//  as a STRING and mapped here, never a failed decode. A NON-EMPTY value this build does not
//  know (a newer server's) HIDES the card (`statusIsUnrecognised`; the backend contract in
//  `schemas/portfolio_digest.py` says so, and a Retry would only fetch the same value again).
//  A missing or empty status is a malformed answer and reads `.unavailable` (with a Retry).
//
//  What the card may show, and where it comes from:
//    * `rows` (label / value / detail) — rendered by the SERVER's code from deterministic facts.
//    * `headline` and each section's `text` — written by Cay AI and checked server-side (no
//      digits, no advice, only held tickers). Shown as written; nothing is derived from them.
//    * `title`, `note`, `disclaimer` — code-owned server text.
//    * Mover colour — ONLY the sign of `change_pct` as rendered to one decimal, through the
//      gain / loss TEXT tokens (`PortfolioDigestRowDTO.renderedSign`). Never from `value`.
//  Every other string on the card is the iOS copy in `PortfolioDigestCopy` (plain, descriptive,
//  never advice — pinned by `tests/test_ios_portfolio_digest_guards.py`).
//

import Foundation
import OSLog

nonisolated private let digestDecodeLog = Logger(subsystem: "com.phan.caydex", category: "portfolio-digest")

// MARK: - Wire vocabularies

/// The response `status` (schemas/portfolio_digest.py `DIGEST_STATUSES`).
nonisolated enum PortfolioDigestStatus: String, Sendable, Equatable {
    case ready
    case outdated
    /// Wire `"none"`. Not named `none`: `case .none` on an Optional would read as nil.
    case notGenerated = "none"
    case generating
    case degraded
    case capped
    case notEnoughData = "not_enough_data"
    case locked
    case consentRequired = "consent_required"
    case disabled
    case unavailable

    /// An unknown or missing value reads `.unavailable` — never a failed decode.
    init(wire: String?) {
        let key = (wire ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        self = PortfolioDigestStatus(rawValue: key) ?? .unavailable
    }
}

/// Why an `outdated` digest is outdated (`STALE_REASONS`). Unknown → nil (generic copy).
nonisolated enum PortfolioDigestStaleReason: String, Sendable, Equatable {
    case holdingsChanged = "holdings_changed"
    case newWeek = "new_week"
    case formatChanged = "format_changed"
}

/// The section keys this build draws (`SECTION_KEYS`). A key it does not know is skipped.
nonisolated enum PortfolioDigestSectionKey: String, Sendable, Equatable {
    case concentration
    case movers
    case events
    case quality

    /// Used only when the server sent no title (it always does today).
    var fallbackTitle: String {
        switch self {
        case .concentration: return "Where the value sits"
        case .movers: return "This week's moves"
        case .events: return "Earnings in the next 7 days"
        case .quality: return "Caydex quality ratings"
        }
    }
}

/// A section's own status (`SECTION_STATUSES`). Unknown → `.unavailable` (title + note only).
nonisolated enum PortfolioDigestSectionStatus: String, Sendable, Equatable {
    case ok
    case empty
    case unavailable

    init(wire: String?) {
        let key = (wire ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        self = PortfolioDigestSectionStatus(rawValue: key) ?? .unavailable
    }
}

// MARK: - Lenient decoding

/// Field-by-field leniency: a malformed optional field costs that field (logged — a non-nil
/// error here is backend↔iOS contract drift), never the whole response.
nonisolated private enum DigestDecoding {
    static func lenient<K: CodingKey, T: Decodable>(
        _ c: KeyedDecodingContainer<K>, _ type: T.Type, _ key: K
    ) -> T? {
        do {
            return try c.decodeIfPresent(type, forKey: key)
        } catch {
            let field: String = key.stringValue
            let reason: String = String(describing: error)
            digestDecodeLog.warning("portfolio digest: dropped `\(field, privacy: .public)` — \(reason, privacy: .public)")
            return nil
        }
    }

    /// A non-empty, trimmed string, else nil.
    static func text<K: CodingKey>(_ c: KeyedDecodingContainer<K>, _ key: K) -> String? {
        guard let raw = lenient(c, String.self, key) else { return nil }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    /// An optional array whose malformed elements are dropped one by one (each logged).
    static func lossyArray<K: CodingKey, T: Decodable>(
        _ c: KeyedDecodingContainer<K>, _ type: T.Type, _ key: K
    ) -> [T] {
        let wrapped = lenient(c, [LossyDigestElement<T>].self, key) ?? []
        return wrapped.compactMap(\.value)
    }
}

/// Decodes one element of an array, dropping (and logging) a malformed one.
nonisolated private struct LossyDigestElement<Wrapped: Decodable>: Decodable {
    let value: Wrapped?

    init(from decoder: Decoder) throws {
        do {
            value = try Wrapped(from: decoder)
        } catch {
            value = nil
            let typeName: String = String(describing: Wrapped.self)
            let path: String = decoder.codingPath.map { $0.stringValue }.joined(separator: ".")
            let reason: String = String(describing: error)
            digestDecodeLog.warning("portfolio digest: dropped \(typeName, privacy: .public) at \(path, privacy: .public): \(reason, privacy: .public)")
        }
    }
}

// MARK: - Dates

/// The digest's dates. A date-only value ("YYYY-MM-DD") is parsed AND printed in one zone
/// (UTC), so it never shifts by a day on a phone west or east of New York.
nonisolated enum PortfolioDigestDates {
    /// "Nov 30" for "2026-11-30"; nil when unreadable.
    static func dayText(_ isoDay: String?) -> String? {
        guard let isoDay, isoDay.count == 10 else { return nil }
        let parser = DateFormatter()
        parser.locale = Locale(identifier: "en_US_POSIX")
        parser.calendar = Calendar(identifier: .gregorian)
        parser.timeZone = TimeZone(identifier: "UTC")
        parser.dateFormat = "yyyy-MM-dd"
        guard let date = parser.date(from: isoDay) else { return nil }
        let printer = DateFormatter()
        printer.locale = Locale(identifier: "en_US_POSIX")
        printer.calendar = Calendar(identifier: .gregorian)
        printer.timeZone = TimeZone(identifier: "UTC")
        printer.dateFormat = "MMM d"
        return printer.string(from: date)
    }

    /// The server's ISO-8601 instant ("2026-12-12T20:00:07+00:00", whole seconds, UTC).
    static func instant(_ raw: String?) -> Date? {
        guard let raw, !raw.isEmpty else { return nil }
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        if let date = f.date(from: raw) { return date }
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f.date(from: raw)
    }

    /// "Dec 12" for an instant, on the phone's own calendar day (it is when the user's
    /// summary was written, not a market time).
    static func writtenDayText(_ date: Date) -> String {
        let printer = DateFormatter()
        printer.locale = Locale(identifier: "en_US_POSIX")
        printer.calendar = Calendar(identifier: .gregorian)
        printer.timeZone = TimeZone.current
        printer.dateFormat = "MMM d"
        return printer.string(from: date)
    }
}

// MARK: - DTOs

/// `DigestWeekResponse`: the covered week (the last COMPLETED Monday-Friday week, ET).
nonisolated struct PortfolioDigestWeekDTO: Decodable, Sendable, Equatable {
    let label: String?
    let startDate: String?
    let endDate: String?
    let flipsAt: String?

    enum CodingKeys: String, CodingKey {
        case label
        case startDate = "start_date"
        case endDate = "end_date"
        case flipsAt = "flips_at"
    }

    init(label: String?, startDate: String?, endDate: String?, flipsAt: String?) {
        self.label = label
        self.startDate = startDate
        self.endDate = endDate
        self.flipsAt = flipsAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        label = DigestDecoding.text(c, .label)
        startDate = DigestDecoding.text(c, .startDate)
        endDate = DigestDecoding.text(c, .endDate)
        flipsAt = DigestDecoding.text(c, .flipsAt)
    }

    /// "Nov 30 – Dec 4", or nil when either end is unreadable.
    var rangeText: String? {
        guard let start = PortfolioDigestDates.dayText(startDate),
              let end = PortfolioDigestDates.dayText(endDate) else { return nil }
        return "\(start) – \(end)"
    }
}

/// `DigestRowResponse`: one code-rendered line of a section. Never model text.
nonisolated struct PortfolioDigestRowDTO: Decodable, Sendable, Equatable {
    let label: String
    let value: String
    let detail: String?
    let ticker: String?
    /// Movers only: the signed weekly % change (3.2 = +3.2%). Non-finite → nil.
    let changePct: Double?

    enum CodingKeys: String, CodingKey {
        case label, value, detail, ticker
        case changePct = "change_pct"
    }

    init(label: String, value: String, detail: String? = nil, ticker: String? = nil,
         changePct: Double? = nil) {
        self.label = label
        self.value = value
        self.detail = detail
        self.ticker = ticker
        self.changePct = changePct.flatMap { $0.isFinite ? $0 : nil }
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        // `label` and `value` ARE the row: without either it is dropped (and logged by the
        // lossy array), never drawn half-blank.
        label = try c.decode(String.self, forKey: .label)
        value = try c.decode(String.self, forKey: .value)
        detail = DigestDecoding.text(c, .detail)
        ticker = DigestDecoding.text(c, .ticker)
        changePct = DigestDecoding.lenient(c, Double.self, .changePct).flatMap { $0.isFinite ? $0 : nil }
    }

    /// +1 / −1 / 0: the sign of `changePct` as RENDERED to one decimal, half away from zero —
    /// the server's `rendered_sign`, so a row reading "0.0%" is never painted as a gain or a
    /// loss. The mover colour comes ONLY from this; never from `value` or any model text.
    var renderedSign: Int {
        guard let pct = changePct, pct.isFinite else { return 0 }
        let tenths = (pct * 10).rounded(.toNearestOrAwayFromZero)
        if tenths > 0 { return 1 }
        if tenths < 0 { return -1 }
        return 0
    }
}

/// `DigestSectionResponse`: code-rendered `rows` plus Cay AI's number-free `text`.
nonisolated struct PortfolioDigestSectionDTO: Decodable, Sendable, Equatable {
    /// The raw wire key. `sectionKey` is nil for a key this build does not know.
    let key: String
    let title: String
    let status: PortfolioDigestSectionStatus
    /// Cay AI's text, validated server-side; "" when the section has no data.
    let text: String
    let rows: [PortfolioDigestRowDTO]
    /// Code-owned footnote (source, "as of", "Not known" …).
    let note: String?

    enum CodingKeys: String, CodingKey {
        case key, title, status, text, rows, note
    }

    init(key: String, title: String, status: PortfolioDigestSectionStatus, text: String,
         rows: [PortfolioDigestRowDTO], note: String?) {
        self.key = key
        self.title = title
        self.status = status
        self.text = text
        self.rows = rows
        self.note = note
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let rawKey = DigestDecoding.text(c, .key) ?? ""
        key = rawKey.lowercased()
        let knownKey = PortfolioDigestSectionKey(rawValue: rawKey.lowercased())
        title = DigestDecoding.text(c, .title) ?? knownKey?.fallbackTitle ?? ""
        status = PortfolioDigestSectionStatus(wire: DigestDecoding.lenient(c, String.self, .status))
        text = DigestDecoding.text(c, .text) ?? ""
        rows = DigestDecoding.lossyArray(c, PortfolioDigestRowDTO.self, .rows)
        note = DigestDecoding.text(c, .note)
    }

    var sectionKey: PortfolioDigestSectionKey? { PortfolioDigestSectionKey(rawValue: key) }

    /// Rows are drawn only for an `ok` section (an empty / unavailable one has none to show).
    var shownRows: [PortfolioDigestRowDTO] { status == .ok ? rows : [] }

    /// The AI text is drawn only for an `ok` section; the server sends "" otherwise.
    var shownText: String? { status == .ok && !text.isEmpty ? text : nil }
}

/// `DigestBodyResponse`: a generated digest.
nonisolated struct PortfolioDigestBodyDTO: Decodable, Sendable, Equatable {
    /// Cay AI's headline, validated server-side. "" when absent.
    let headline: String
    let sections: [PortfolioDigestSectionDTO]
    let holdingsCount: Int?
    /// ISO-8601 UTC, decoded as a String (whole seconds today).
    let generatedAt: String?
    /// Code-owned server disclaimer (`PORTFOLIO_DIGEST_DISCLAIMER`).
    let disclaimer: String?

    enum CodingKeys: String, CodingKey {
        case headline, sections, disclaimer
        case holdingsCount = "holdings_count"
        case generatedAt = "generated_at"
    }

    init(headline: String, sections: [PortfolioDigestSectionDTO], holdingsCount: Int?,
         generatedAt: String?, disclaimer: String?) {
        self.headline = headline
        self.sections = sections
        self.holdingsCount = holdingsCount
        self.generatedAt = generatedAt
        self.disclaimer = disclaimer
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        headline = DigestDecoding.text(c, .headline) ?? ""
        sections = DigestDecoding.lossyArray(c, PortfolioDigestSectionDTO.self, .sections)
        holdingsCount = DigestDecoding.lenient(c, Int.self, .holdingsCount)
        generatedAt = DigestDecoding.text(c, .generatedAt)
        disclaimer = DigestDecoding.text(c, .disclaimer)
    }

    /// The sections this build draws: known keys only, in the server's order.
    var visibleSections: [PortfolioDigestSectionDTO] {
        sections.filter { $0.sectionKey != nil }
    }

    /// The server's disclaimer, else the iOS copy of the same line. Always shown.
    var disclaimerText: String { disclaimer ?? PortfolioDigestCopy.disclaimerFallback }

    /// "12 holdings · Written Dec 12", or whichever half is known; nil when neither is.
    var footerText: String? {
        var parts: [String] = []
        if let count = holdingsCount, count > 0 {
            parts.append(count == 1 ? "1 holding" : "\(count) holdings")
        }
        if let date = PortfolioDigestDates.instant(generatedAt) {
            parts.append("Written \(PortfolioDigestDates.writtenDayText(date))")
        }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    /// True when there is anything to draw besides the disclaimer.
    var hasContent: Bool { !headline.isEmpty || !visibleSections.isEmpty }
}

/// `PortfolioDigestResponse`: the body of both routes.
nonisolated struct PortfolioDigestResponseDTO: Decodable, Sendable, Equatable {
    let status: PortfolioDigestStatus
    /// The wire value as sent (kept for the log line when it is unknown).
    let rawStatus: String?
    let portfolioId: String?
    let week: PortfolioDigestWeekDTO?
    let digest: PortfolioDigestBodyDTO?
    let staleReason: PortfolioDigestStaleReason?
    /// Code-owned server one-liner. Decoded, not drawn: the card speaks `PortfolioDigestCopy`.
    let message: String?
    let requiredTier: String?
    let minConsentVersion: Int?

    enum CodingKeys: String, CodingKey {
        case status, week, digest, message
        case portfolioId = "portfolio_id"
        case staleReason = "stale_reason"
        case requiredTier = "required_tier"
        case minConsentVersion = "min_consent_version"
    }

    init(status: PortfolioDigestStatus, portfolioId: String?, week: PortfolioDigestWeekDTO? = nil,
         digest: PortfolioDigestBodyDTO? = nil, staleReason: PortfolioDigestStaleReason? = nil,
         requiredTier: String? = nil, minConsentVersion: Int? = nil) {
        self.status = status
        self.rawStatus = status.rawValue
        self.portfolioId = portfolioId
        self.week = week
        self.digest = digest
        self.staleReason = staleReason
        self.message = nil
        self.requiredTier = requiredTier
        self.minConsentVersion = minConsentVersion
    }

    /// A NON-EMPTY status this build does not know (a newer server's): the card HIDES for it,
    /// as the backend contract says — a Retry would only fetch the same value again. A missing
    /// or empty status is a malformed answer and stays `.unavailable` (Retry may help).
    var statusIsUnrecognised: Bool { Self.isUnrecognised(rawStatus) }

    static func isUnrecognised(_ wire: String?) -> Bool {
        let key: String = (wire ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !key.isEmpty else { return false }
        return PortfolioDigestStatus(rawValue: key) == nil
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let wire: String? = DigestDecoding.text(c, .status)
        let decodedStatus = PortfolioDigestStatus(wire: wire)
        rawStatus = wire
        status = decodedStatus
        if decodedStatus == .unavailable {
            let sent: String = wire ?? "(missing)"
            if sent.lowercased() != PortfolioDigestStatus.unavailable.rawValue {
                let outcome: String = Self.isUnrecognised(wire) ? "card hidden" : "shown as unavailable"
                digestDecodeLog.warning("portfolio digest: unknown status `\(sent, privacy: .public)` — \(outcome, privacy: .public)")
            }
        }
        portfolioId = DigestDecoding.text(c, .portfolioId)
        week = DigestDecoding.lenient(c, PortfolioDigestWeekDTO.self, .week)
        digest = DigestDecoding.lenient(c, PortfolioDigestBodyDTO.self, .digest)
        staleReason = DigestDecoding.text(c, .staleReason).flatMap {
            PortfolioDigestStaleReason(rawValue: $0.lowercased())
        }
        message = DigestDecoding.text(c, .message)
        requiredTier = DigestDecoding.text(c, .requiredTier)
        minConsentVersion = DigestDecoding.lenient(c, Int.self, .minConsentVersion)
    }
}

// MARK: - What the card shows

/// The card's state, derived by `PortfolioDigestViewModel.display` from the active
/// portfolio's last answer. One case per thing the card can say.
nonisolated enum PortfolioDigestDisplay: Equatable, Sendable {
    /// The feature switch is off (`disabled`): the card renders NOTHING.
    case hidden
    /// The first read is on the wire. `showsCard` false = nothing has proven the feature is on
    /// yet, so nothing is drawn (no card that vanishes again while the switch is off).
    case loading(showsCard: Bool)
    /// A generation is running (this app's tap, or the server said `generating`).
    case working
    /// `generating` outlasted the app's polls: offer "Check again".
    case stillWorking
    /// Not Pro / Max.
    case locked
    /// The AI consent this install accepted is older than the server needs. `canGrantHere`
    /// false = this build's consent text is itself too old to satisfy it (an update is needed).
    case consentRequired(canGrantHere: Bool)
    /// Nothing generated for this week yet.
    case notGenerated
    case ready(PortfolioDigestBodyDTO)
    case outdated(PortfolioDigestBodyDTO, PortfolioDigestStaleReason?)
    case degraded
    case capped
    case notEnoughData
    /// A read failed, or the answer had no status at all. Retry re-reads. (A NON-EMPTY status
    /// this build does not know is `.hidden`: `PortfolioDigestResponseDTO.statusIsUnrecognised`.)
    case unavailable
}

// MARK: - iOS copy

/// Every string the card owns. Plain and descriptive: it says what the summary is and what
/// happened, never what anyone should do with a holding.
nonisolated enum PortfolioDigestCopy {
    static let title = "Weekly Summary"
    static let byline = "Cay AI"
    static let aiLabel = "Cay AI summary"
    static let disclaimerFallback = "Educational only, not a recommendation; may contain errors."

    static let checking = "Checking for this week's summary…"
    static let working = "Writing this week's summary…"
    static let workingDetail = "This can take up to a minute."
    static let stillWorking = "This week's summary is still being written."
    static let checkAgain = "Check again"

    static let notGenerated = "No summary for this week yet."
    static let generate = "Generate this week's summary"
    static let regenerate = "Generate new summary"

    static let staleHoldingsChanged = "Holdings changed since this summary was written."
    static let staleNewWeek = "This summary covers an earlier week."
    static let staleFormatChanged = "This summary was written in an earlier format."
    static let staleUnknown = "This summary was written for an earlier version of this portfolio."

    static let degraded = "This week's summary couldn't be written just now."
    static let tryAgain = "Try again"
    static let capped = "This week's summary limit is reached. A new week starts Saturday."
    static let notEnoughData = "Enter shares or an amount for at least two holdings to get a weekly summary."
    static let unavailable = "The summary couldn't be loaded just now."
    static let retry = "Retry"

    static let lockedTitle = "Weekly Summary"
    static let lockedMessage = "A weekly Cay AI summary of this portfolio is part of Pro and Max."

    static let consentNeeded = "The weekly summary uses the updated Cay AI data permission."
    static let allowCayAI = "Allow Cay AI"
    static let consentNeedsUpdate = "The weekly summary needs a newer version of Caydex."

    static func staleNote(_ reason: PortfolioDigestStaleReason?) -> String {
        switch reason {
        case .holdingsChanged: return staleHoldingsChanged
        case .newWeek: return staleNewWeek
        case .formatChanged: return staleFormatChanged
        case nil: return staleUnknown
        }
    }

    /// "Week of Nov 30 – Dec 4", or nil when the week is unreadable.
    static func weekLine(_ week: PortfolioDigestWeekDTO?) -> String? {
        guard let range = week?.rangeText else { return nil }
        return "Week of \(range)"
    }
}

// MARK: - Samples (previews)

extension PortfolioDigestResponseDTO {
    static var sampleWeek: PortfolioDigestWeekDTO {
        PortfolioDigestWeekDTO(
            label: "2026-W49", startDate: "2026-11-30", endDate: "2026-12-04",
            flipsAt: "2026-12-12T05:00:00+00:00"
        )
    }

    static var sampleBody: PortfolioDigestBodyDTO { makeSampleBody() }

    static var sampleReady: PortfolioDigestResponseDTO {
        PortfolioDigestResponseDTO(
            status: .ready, portfolioId: "sample-portfolio", week: sampleWeek, digest: sampleBody
        )
    }

    static var sampleOutdated: PortfolioDigestResponseDTO {
        PortfolioDigestResponseDTO(
            status: .outdated, portfolioId: "sample-portfolio", week: sampleWeek, digest: sampleBody,
            staleReason: .holdingsChanged
        )
    }

    /// Built statement by statement (never one large literal), so the type-checker stays cheap.
    private static func makeSampleBody() -> PortfolioDigestBodyDTO {
        var sections: [PortfolioDigestSectionDTO] = []
        let concentrationRows: [PortfolioDigestRowDTO] = [
            PortfolioDigestRowDTO(label: "Largest holding", value: "NVDA, 31.4%", ticker: "NVDA"),
            PortfolioDigestRowDTO(label: "Largest sector", value: "Technology, 54.2%")
        ]
        sections.append(PortfolioDigestSectionDTO(
            key: "concentration", title: "Where the value sits", status: .ok,
            text: "NVDA is the largest holding, and Technology is the largest sector.",
            rows: concentrationRows,
            note: "Percentages are shares of the value entered for the counted holdings."
        ))
        let moverRows: [PortfolioDigestRowDTO] = [
            PortfolioDigestRowDTO(label: "NVDA", value: "+6.3%", ticker: "NVDA", changePct: 6.3),
            PortfolioDigestRowDTO(label: "AAPL", value: "-2.1%", ticker: "AAPL", changePct: -2.1),
            PortfolioDigestRowDTO(label: "MSFT", value: "0.0%", ticker: "MSFT", changePct: 0.02)
        ]
        sections.append(PortfolioDigestSectionDTO(
            key: "movers", title: "This week's moves", status: .ok,
            text: "NVDA rose and AAPL fell over the week.",
            rows: moverRows,
            note: "Change from the Fri, Nov 27 close to the Fri, Dec 4 close."
        ))
        sections.append(PortfolioDigestSectionDTO(
            key: "events", title: "Earnings in the next 7 days", status: .unavailable,
            text: "", rows: [],
            note: "Not known: the earnings calendar could not be read just now."
        ))
        return PortfolioDigestBodyDTO(
            headline: "Technology holds the largest share of this portfolio.",
            sections: sections, holdingsCount: 6,
            generatedAt: "2026-12-12T20:00:07+00:00",
            disclaimer: "Educational only, not a recommendation; may contain errors."
        )
    }
}
