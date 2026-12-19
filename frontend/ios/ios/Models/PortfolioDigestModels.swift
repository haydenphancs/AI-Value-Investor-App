//
//  PortfolioDigestModels.swift
//  ios
//
//  The weekly AI portfolio summary (owner 2026-12-10: Pro/Max only, built switched OFF until
//  counsel approves — `PORTFOLIO_DIGEST_ENABLED`):
//  `GET /api/v1/portfolios/{id}/digest` reads it (never generates), `POST` writes it. There is
//  no button since 2026-12-13 (owner: "Saturday morning, no button"): the server writes every
//  summary on Saturday morning, and the app POSTs only a portfolio's FIRST summary of the week,
//  on its own (`PortfolioDigestViewModel.autoWriteIfDue`, or after Allow Cay AI on the card).
//  Backend contract: `backend/app/schemas/portfolio_digest.py`.
//
//  Every content outcome is a 200 body whose `status` says what happened. The status is decoded
//  as a STRING and mapped here, never a failed decode. A NON-EMPTY value this build does not
//  know (a newer server's) HIDES the card (`statusIsUnrecognised`; the backend contract in
//  `schemas/portfolio_digest.py` says so, and a Retry would only fetch the same value again).
//  A missing or empty status is a malformed answer and reads `.unavailable` (with a Retry).
//
//  Two sections since 2026-12-12 (owner: "only keep those two"): `movers` ("Top Movers" since
//  2026-12-13: this week's top moves and why) and `snapshots` (the five Snapshot points against
//  the last summary).
//
//  What the card may show, and where it comes from:
//    * `rows` (label / value / detail / trend) — the value rendered by the SERVER's code. A
//      mover's `detail` is the reason line (owner 2026-12-13, "Cay AI writes it"): one short
//      sentence Cay AI wrote from that week's news or the Updates move card, shown only after
//      the server's checks (no number, source, day, blame word, advice or forecast); else the
//      server's own sector line ("Technology stocks also fell this week."); else its fixed
//      "No news found …" line.
//    * the `movers` section's `text` — the Insight: two or three sentences (four at most) Cay AI
//      wrote summing up the week's moves (a whole sector's move included), checked the same
//      way. Drawn in full, never clipped.
//    * the `snapshots` section's `text` — the Insight: sentences the SERVER's code wrote,
//      picked and ordered by Cay AI (it returns ids only). Shown as sent.
//    * a section's `ai_label` — the server's code-owned label over Cay AI's part of it,
//      "Insight", drawn with the spark icon by `AIInsightLabel` (`shownAILabel`; an older body
//      gets `insightLabel` over its text).
//    * `headline` — "" since the two-part summary (an empty one is hidden); an older cached
//      body may still carry one.
//    * a section's `subtitle` — the older week the ratings were compared with ("Since the week of
//      Nov 16"), drawn instead of the covered week; nil when it is simply the week before.
//    * `title`, `note`, `disclaimer` — code-owned server text. The `title` is decoded but not drawn
//      (owner 2026-12-18: "use one title only" — the movers sit under the card's own "Weekly Top
//      Movers", the ratings under the Snapshots card's "Recent changes"); nor is the `disclaimer`:
//      the Insights section's Data Disclaimer sits under both cards (owner 2026-12-13, "we already
//      have it below it").
//    * Colour — a mover's ONLY from the sign of `change_pct` as rendered to one decimal
//      (`PortfolioDigestRowDTO.renderedSign`); a Snapshot point's ONLY from its `trend`
//      (`PortfolioDigestTrend`). Through the gain / loss TEXT tokens; never from `value`.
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

/// The section keys this build draws (`SECTION_KEYS`). A key it does not know is skipped —
/// including the four of the first format (`concentration`, `events`, `quality`), which an
/// outdated cached summary may still carry.
nonisolated enum PortfolioDigestSectionKey: String, Sendable, Equatable {
    case movers
    case snapshots

    /// Used only when the server sent no title (it always does today).
    var fallbackTitle: String {
        switch self {
        case .movers: return "Top Movers"
        case .snapshots: return "Snapshot ratings"
        }
    }
}

/// A Snapshot point's direction since the last summary (`TRENDS`). Unknown or missing → nil
/// (drawn without colour).
nonisolated enum PortfolioDigestTrend: String, Sendable, Equatable {
    case up
    case down
    case same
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
    /// "Nov 30" for "2026-11-30"; nil when unreadable. `daysBefore` counts back from that day.
    static func dayText(_ isoDay: String?, daysBefore: Int = 0) -> String? {
        guard let isoDay, isoDay.count == 10 else { return nil }
        let parser = DateFormatter()
        parser.locale = Locale(identifier: "en_US_POSIX")
        parser.calendar = Calendar(identifier: .gregorian)
        parser.timeZone = TimeZone(identifier: "UTC")
        parser.dateFormat = "yyyy-MM-dd"
        guard let day = parser.date(from: isoDay) else { return nil }
        let date: Date = day.addingTimeInterval(TimeInterval(-daysBefore) * 86_400)
        let printer = DateFormatter()
        printer.locale = Locale(identifier: "en_US_POSIX")
        printer.calendar = Calendar(identifier: .gregorian)
        printer.timeZone = TimeZone(identifier: "UTC")
        printer.dateFormat = "MMM d"
        return printer.string(from: date)
    }
}

// MARK: - DTOs

/// The two grey lines the owner retired on 2026-12-18: "Change from the Fri, Dec 4 close to the Fri,
/// Dec 11 close." and "Compared with the summary for Nov 30 to Dec 4.". A server from before that
/// day still sends them inside a section's `note`, so the app drops them too, by the server's own
/// rule (`current_movers_note` / `current_snapshot_compare` in portfolio_digest_facts.py): those
/// exact sentences only, and every other word of the note is kept.
nonisolated enum PortfolioDigestRetiredNote {
    private static let day: String = "[A-Z][a-z]{2} [0-9]{1,2}"
    private static let moversLine: String =
        "Change from the [A-Z][a-z]{2}, \(day) close to the [A-Z][a-z]{2}, \(day) close\\."
    private static let comparedLine: String = "Compared with the summary for \(day) to \(day)\\."

    /// The movers' note without its line.
    static func movers(_ note: String?) -> String? {
        split(note, at: moversLine).rest
    }

    /// The ratings' subtitle and note without their line. Ratings compared with an OLDER week than
    /// the one before `week` (a missed summary) keep that fact as "Since the week of Nov 16".
    static func ratings(subtitle: String?, note: String?,
                        week: PortfolioDigestWeekDTO?) -> (subtitle: String?, note: String?) {
        let parts = split(note, at: comparedLine)
        guard subtitle == nil, let line = parts.line,
              let dayRange = line.range(of: day, options: .regularExpression) else {
            return (subtitle, parts.rest)
        }
        let compared: String = String(line[dayRange])
        let weekBefore: String? = PortfolioDigestDates.dayText(week?.startDate, daysBefore: 7)
        return (compared == weekBefore ? nil : "Since the week of " + compared, parts.rest)
    }

    /// The note without the first match of `pattern`, and that match. An untouched note is returned
    /// as it came; nil when nothing is left of it.
    private static func split(_ note: String?, at pattern: String) -> (rest: String?, line: String?) {
        guard let note, let found = note.range(of: pattern, options: .regularExpression) else {
            return (note, nil)
        }
        let words: [Substring] = note.replacingCharacters(in: found, with: " ")
            .split(whereSeparator: \.isWhitespace)
        let rest: String = words.joined(separator: " ")
        return (rest.isEmpty ? nil : rest, String(note[found]))
    }
}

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

/// A Snapshot row's two levels, split out of the server's own "Moderate → Solid". For LAYOUT
/// only (the old level is drawn quiet, the new one inked): the direction is the row's `trend`.
nonisolated struct PortfolioDigestRatingChange: Sendable, Equatable {
    let before: String
    let after: String

    /// The server's five level names (`LEVEL_NAMES`), weakest first.
    static let levelNames: [String] = ["Low", "Soft", "Moderate", "Solid", "High"]

    /// nil unless the value is exactly two non-empty levels around one arrow.
    init?(value: String) {
        let parts: [String] = value.components(separatedBy: "→").map {
            $0.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        guard parts.count == 2, !parts[0].isEmpty, !parts[1].isEmpty else { return nil }
        before = parts[0]
        after = parts[1]
    }

    /// 1...5 for the new level; nil for a name this build does not know (no marks are drawn).
    var afterStep: Int? {
        Self.levelNames.firstIndex(of: after).map { $0 + 1 }
    }
}

/// `DigestRowResponse`: one line of a section. A mover's reason line may be Cay AI's checked
/// sentence (2026-12-13), the server's sector line or its "No news found …" line.
nonisolated struct PortfolioDigestRowDTO: Decodable, Sendable, Equatable {
    let label: String
    let value: String
    let detail: String?
    let ticker: String?
    /// Movers only: the signed weekly % change (3.2 = +3.2%). Non-finite → nil.
    let changePct: Double?
    /// Snapshot rows only: the point's direction since the last summary. Unknown → nil.
    let trend: PortfolioDigestTrend?

    enum CodingKeys: String, CodingKey {
        case label, value, detail, ticker, trend
        case changePct = "change_pct"
    }

    init(label: String, value: String, detail: String? = nil, ticker: String? = nil,
         changePct: Double? = nil, trend: PortfolioDigestTrend? = nil) {
        self.label = label
        self.value = value
        self.detail = detail
        self.ticker = ticker
        self.changePct = changePct.flatMap { $0.isFinite ? $0 : nil }
        self.trend = trend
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
        trend = DigestDecoding.text(c, .trend).flatMap { PortfolioDigestTrend(rawValue: $0.lowercased()) }
    }

    /// The two levels of a Snapshot row ("Moderate → Solid"), or nil for any other value.
    var ratingChange: PortfolioDigestRatingChange? { PortfolioDigestRatingChange(value: value) }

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

/// `DigestSectionResponse`: `rows` plus the section's `text` (its Insight: Cay AI's summary of
/// the top movers, or the Snapshot sentences Cay AI picked) and `aiLabel`, the server's own
/// label over the part that is Cay AI's ("Insight", on both sections).
nonisolated struct PortfolioDigestSectionDTO: Decodable, Sendable, Equatable {
    /// The raw wire key. `sectionKey` is nil for a key this build does not know.
    let key: String
    let title: String
    /// The older week the ratings were compared with ("Since the week of Nov 16"); nil when that is
    /// simply the week before, when nothing is compared, and on the movers.
    let subtitle: String?
    let status: PortfolioDigestSectionStatus
    /// The section's Insight (movers: Cay AI's checked summary; snapshots: code-written
    /// sentences Cay AI picked); "" when the section has none.
    let text: String
    let rows: [PortfolioDigestRowDTO]
    /// Code-owned footnote (source, "as of", "Not known" …).
    let note: String?
    /// The server's code-owned label over Cay AI's part of the section; nil = nothing to mark
    /// (or an older body, which `shownAILabel` covers).
    let aiLabel: String?

    enum CodingKeys: String, CodingKey {
        case key, title, subtitle, status, text, rows, note
        case aiLabel = "ai_label"
    }

    init(key: String, title: String, subtitle: String? = nil, status: PortfolioDigestSectionStatus,
         text: String, rows: [PortfolioDigestRowDTO], note: String?, aiLabel: String? = nil) {
        self.key = key
        self.title = title
        self.subtitle = subtitle
        self.status = status
        self.text = text
        self.rows = rows
        self.note = note
        self.aiLabel = aiLabel
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let rawKey = DigestDecoding.text(c, .key) ?? ""
        key = rawKey.lowercased()
        let knownKey = PortfolioDigestSectionKey(rawValue: rawKey.lowercased())
        title = DigestDecoding.text(c, .title) ?? knownKey?.fallbackTitle ?? ""
        subtitle = DigestDecoding.text(c, .subtitle)
        status = PortfolioDigestSectionStatus(wire: DigestDecoding.lenient(c, String.self, .status))
        text = DigestDecoding.text(c, .text) ?? ""
        rows = DigestDecoding.lossyArray(c, PortfolioDigestRowDTO.self, .rows)
        note = DigestDecoding.text(c, .note)
        aiLabel = DigestDecoding.text(c, .aiLabel)
    }

    var sectionKey: PortfolioDigestSectionKey? { PortfolioDigestSectionKey(rawValue: key) }

    /// This section without the grey lines retired on 2026-12-18 (`PortfolioDigestRetiredNote`).
    /// `week` is the summary's own week.
    func withoutRetiredLines(week: PortfolioDigestWeekDTO?) -> PortfolioDigestSectionDTO {
        var shownSubtitle: String? = subtitle
        var shownNote: String? = note
        switch sectionKey {
        case .movers:
            shownNote = PortfolioDigestRetiredNote.movers(note)
        case .snapshots:
            (shownSubtitle, shownNote) = PortfolioDigestRetiredNote.ratings(
                subtitle: subtitle, note: note, week: week)
        case nil:
            break
        }
        return PortfolioDigestSectionDTO(key: key, title: title, subtitle: shownSubtitle, status: status,
                                         text: text, rows: rows, note: shownNote, aiLabel: aiLabel)
    }

    /// Rows are drawn only for an `ok` section (an empty / unavailable one has none to show).
    var shownRows: [PortfolioDigestRowDTO] { status == .ok ? rows : [] }

    /// Snapshot rows that moved since the last summary: those that rose, then those that fell,
    /// each in the server's order.
    var changedRows: [PortfolioDigestRowDTO] {
        shownRows.filter { $0.trend == .up } + shownRows.filter { $0.trend == .down }
    }

    /// Snapshot rows compared and unchanged.
    var unchangedRows: [PortfolioDigestRowDTO] { shownRows.filter { $0.trend == .same } }

    /// Snapshot rows with nothing to compare (a first summary, "Not rated", "Not known yet").
    var uncomparedRows: [PortfolioDigestRowDTO] { shownRows.filter { $0.trend == nil } }

    /// The one line every rating repeats when none has an earlier level ("No earlier rating to
    /// compare"); nil when anything WAS compared, or the lines differ.
    var sharedUncomparedDetail: String? {
        let rows: [PortfolioDigestRowDTO] = uncomparedRows
        guard rows.count > 1, rows.count == shownRows.count, let first = rows[0].detail,
              rows.allSatisfy({ $0.detail == first }) else { return nil }
        return first
    }

    /// The uncompared ratings worth a row of their own: all of them beside compared ones; with
    /// nothing compared, only those that say something of their own ("Not rated", "Was Moderate").
    /// Bare levels are never listed: the star rows above already show them.
    var listedUncomparedRows: [PortfolioDigestRowDTO] {
        let rows: [PortfolioDigestRowDTO] = uncomparedRows
        if rows.count < shownRows.count { return rows }
        return sharedUncomparedDetail == nil ? rows.filter { $0.detail != nil } : []
    }

    /// The quiet line for the ratings that did not move: their names beside a change or a listed
    /// row ("No change: Profitability, Price"). With nothing moved the Insight says so; without an
    /// Insight this line does.
    var unmovedText: String? {
        let names: [String] = unchangedRows.map(\.label)
        let hasOtherRows: Bool = !changedRows.isEmpty || !listedUncomparedRows.isEmpty
        if hasOtherRows {
            return names.isEmpty ? nil : PortfolioDigestCopy.unchanged + ": " + names.joined(separator: ", ")
        }
        guard !shownRows.isEmpty, shownText == nil else { return nil }
        if !names.isEmpty { return PortfolioDigestCopy.nothingChanged }
        return sharedUncomparedDetail ?? PortfolioDigestCopy.nothingToCompare
    }

    /// Anything to draw at all: the Insight, a row or the note.
    var hasContent: Bool { shownAILabel != nil || !shownRows.isEmpty || note != nil }

    /// The text is drawn only for an `ok` section; the server sends "" otherwise.
    var shownText: String? { status == .ok && !text.isEmpty ? text : nil }

    /// The label drawn over Cay AI's part of an `ok` section: the server's `aiLabel`; for an
    /// older body without one, `insightLabel` whenever there is text (what the card drew
    /// before), never nothing over AI-chosen text.
    var shownAILabel: String? {
        guard status == .ok else { return nil }
        if let label = aiLabel, !label.isEmpty { return label }
        return shownText == nil ? nil : PortfolioDigestCopy.insightLabel
    }
}

/// `DigestBodyResponse`: a generated digest.
nonisolated struct PortfolioDigestBodyDTO: Decodable, Sendable, Equatable {
    /// "" since the two-part summary (hidden when empty); an older cached body may have one.
    let headline: String
    let sections: [PortfolioDigestSectionDTO]
    let holdingsCount: Int?
    /// ISO-8601 UTC, decoded as a String (whole seconds today). Not drawn since 2026-12-18.
    let generatedAt: String?
    /// Code-owned server disclaimer (`PORTFOLIO_DIGEST_DISCLAIMER`); decoded, not drawn (the
    /// host's Data Disclaimer covers the card).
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

    /// This summary without the grey lines retired on 2026-12-18 (`PortfolioDigestRetiredNote`).
    func withoutRetiredLines(week: PortfolioDigestWeekDTO?) -> PortfolioDigestBodyDTO {
        PortfolioDigestBodyDTO(headline: headline, sections: sections.map { $0.withoutRetiredLines(week: week) },
                               holdingsCount: holdingsCount, generatedAt: generatedAt, disclaimer: disclaimer)
    }

    /// The sections this build draws: known keys only, in the server's order.
    var visibleSections: [PortfolioDigestSectionDTO] {
        sections.filter { $0.sectionKey != nil }
    }

    /// The first section with this key.
    func section(_ key: PortfolioDigestSectionKey) -> PortfolioDigestSectionDTO? {
        sections.first { $0.sectionKey == key }
    }

    /// "12 holdings · Updated every Saturday" (owner 2026-12-18: no "Written Dec 13", which read
    /// as if the summary were written more than once a week).
    var footerText: String {
        guard let count = holdingsCount, count > 0 else { return PortfolioDigestCopy.cadence }
        let holdings: String = count == 1 ? "1 holding" : "\(count) holdings"
        return holdings + " · " + PortfolioDigestCopy.cadence
    }

    /// True when the card draws anything Cay AI wrote or chose: an older body's headline, or a
    /// section whose AI label is shown (`shownAILabel`). Drives the Data Disclaimer's AI line.
    var showsAIWriting: Bool {
        !headline.isEmpty || visibleSections.contains { $0.shownAILabel != nil }
    }

    /// True when there is anything to draw besides the footer.
    var hasContent: Bool { !headline.isEmpty || !visibleSections.isEmpty }
}

/// The "Recent changes" part of the Snapshots card: the summary's rating changes, with the
/// portfolio they belong to (the host draws them only for the portfolio on screen).
nonisolated struct PortfolioRatingChanges: Sendable, Equatable {
    let portfolioId: String
    let section: PortfolioDigestSectionDTO
    /// The summary's week, "Dec 7 – Dec 11".
    let weekText: String?
    let staleReason: PortfolioDigestStaleReason?

    /// nil when the summary has nothing to say about the ratings: no such section, or one with no
    /// rating at all (`empty`: the card above says that itself).
    init?(portfolioId: String, digest: PortfolioDigestBodyDTO, weekText: String?,
          staleReason: PortfolioDigestStaleReason?) {
        guard let section = digest.section(.snapshots), section.status != .empty else { return nil }
        self.portfolioId = portfolioId
        self.section = section
        self.weekText = weekText
        self.staleReason = staleReason
    }

    /// Beside the title: the covered week, or the older week the ratings were compared with.
    var periodText: String? { section.subtitle ?? weekText }

    /// The star rows above are for today's holdings; these changes are not.
    var staleNote: String? {
        staleReason == .holdingsChanged ? PortfolioDigestCopy.staleHoldingsChanged : nil
    }

    /// The server's note. For ratings it could not read on Saturday, the app's own line: "could not
    /// be read just now" would sit under star rows that were.
    var note: String? {
        section.status == .unavailable ? PortfolioDigestCopy.changesUnavailable : section.note
    }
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
        let summaryWeek: PortfolioDigestWeekDTO? = DigestDecoding.lenient(c, PortfolioDigestWeekDTO.self, .week)
        week = summaryWeek
        digest = DigestDecoding.lenient(c, PortfolioDigestBodyDTO.self, .digest)?
            .withoutRetiredLines(week: summaryWeek)
        staleReason = DigestDecoding.text(c, .staleReason).flatMap {
            PortfolioDigestStaleReason(rawValue: $0.lowercased())
        }
        message = DigestDecoding.text(c, .message)
        requiredTier = DigestDecoding.text(c, .requiredTier)
        minConsentVersion = DigestDecoding.lenient(c, Int.self, .minConsentVersion)
    }
}

// MARK: - The Saturday schedule's record

/// `PUT /portfolios/digest/schedule` (`PortfolioDigestScheduleSync`). The server takes a strict
/// bool: true = Insights on with the current Cay AI permission (sent as `X-AI-Consent-Version`).
nonisolated struct PortfolioDigestScheduleRequestBody: Encodable, Sendable {
    let enabled: Bool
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
    /// A generation is running (this app's own first write, or the server said `generating`).
    case working
    /// `generating` outlasted the app's polls: offer "Check again" — unless this portfolio
    /// already showed a summary, which the ViewModel draws instead (`lastShownSummary`).
    case stillWorking
    /// Not Pro / Max.
    case locked
    /// The AI consent this install accepted is older than the server needs. `canGrantHere`
    /// false = this build's consent text is itself too old to satisfy it (an update is needed).
    case consentRequired(canGrantHere: Bool)
    /// No summary to show for this week (none yet, or the write failed): the next one is
    /// Saturday's. No button (owner 2026-12-13).
    case notGenerated
    /// The account's weekly limit refused this portfolio's summary (`capped`). A portfolio past
    /// the Saturday job's per-account number is capped every week, so this says only that there
    /// is none this week: no Saturday promise, never "limit reached" (owner 2026-12-13).
    case noSummaryThisWeek
    case ready(PortfolioDigestBodyDTO)
    case outdated(PortfolioDigestBodyDTO, PortfolioDigestStaleReason?)
    case notEnoughData
    /// A read failed, or the answer had no status at all. Retry re-reads. (A NON-EMPTY status
    /// this build does not know is `.hidden`: `PortfolioDigestResponseDTO.statusIsUnrecognised`.)
    /// Never over a summary this portfolio already showed: the ViewModel draws that instead.
    case unavailable
}

// MARK: - iOS copy

/// Every string the card owns. Plain and descriptive: it says what the summary is and what
/// happened, never what anyone should do with a holding.
nonisolated enum PortfolioDigestCopy {
    /// The card's one title (owner 2026-12-18: "use one title only … like Weekly top movers?").
    static let title = "Weekly Top Movers"
    /// The rating changes, inside the Snapshots card (owner 2026-12-18: "recent changed or
    /// something").
    static let changesTitle = "Recent changes"
    static let byline = "Cay AI"
    /// Beside the spark icon (owner 2026-12-13: "the spark icon and "Insight" only"): over an
    /// older cached body's headline.
    static let aiLabel = "Insight"
    /// Above a section's text when the body carries no `ai_label` (an older cached body).
    static let insightLabel = "Insight"
    /// Appended to the Insights section's Data Disclaimer while a summary with AI-written parts
    /// is on screen (owner 2026-12-13: "yes. add it"), since the card draws no disclaimer of its
    /// own. Never shown without one: a Free user, a locked card or the switched-off feature
    /// sees the Data Disclaimer as before.
    static let aiMayContainErrors = "AI-written parts may contain errors."

    /// The footer's second half: the server writes one summary a week, on Saturday morning.
    static let cadence = "Updated every Saturday"
    /// Before the names of the ratings that did not move.
    static let unchanged = "No change"
    /// Nothing moved, and there is no Insight to say so.
    static let nothingChanged = "No rating changed level."
    /// No earlier rating, and no Insight to say so.
    static let nothingToCompare = "No earlier ratings to compare yet."
    static let changesUnavailable = "The rating changes couldn't be worked out for this week."
    /// A summary with no movers part.
    static let noMovers = "No top movers to show for this week."
    /// Over the ratings one of the two summaries could not rate.
    static let notCompared = "Not compared"

    static let checking = "Checking for this week's summary…"
    static let working = "Writing this week's summary…"
    static let workingDetail = "This can take up to a minute."
    static let stillWorking = "This week's summary is still being written."
    static let checkAgain = "Check again"

    /// No summary to show this week (none yet, or a write failed). There is no button: the
    /// server writes every summary on Saturday morning (owner 2026-12-13).
    static let notGenerated = "Your weekly summary arrives Saturday morning."
    /// A `capped` answer: neutral, it promises nothing (a portfolio past the account's weekly
    /// number is capped every week) and never says "limit reached" (owner 2026-12-13).
    static let noSummaryThisWeek = "No summary for this portfolio this week."

    static let staleHoldingsChanged = "Written before your latest holdings change."
    static let staleNewWeek = "This summary covers an earlier week."
    static let staleUnknown = "This summary was written for an earlier version of this portfolio."

    static let notEnoughData = "Enter shares or an amount for at least two holdings to get a weekly summary."
    static let unavailable = "The summary couldn't be loaded just now."
    static let retry = "Retry"

    static let lockedTitle = title
    static let lockedMessage = "This portfolio's top movers and rating changes each week, explained by Cay AI, are part of Pro and Max."

    static let consentNeeded = "The weekly summary uses the updated Cay AI data permission."
    static let allowCayAI = "Allow Cay AI"
    static let consentNeedsUpdate = "The weekly summary needs a newer version of Caydex."

    /// The quiet line over an older summary, or nil when there is nothing worth saying: a summary
    /// in an earlier FORMAT is still this week's, about these holdings.
    static func staleNote(_ reason: PortfolioDigestStaleReason?) -> String? {
        switch reason {
        case .holdingsChanged: return staleHoldingsChanged
        case .newWeek: return staleNewWeek
        case .formatChanged: return nil
        case nil: return staleUnknown
        }
    }

    /// "Nov 30 – Dec 4", beside the card's title; nil when the week is unreadable.
    static func weekLine(_ week: PortfolioDigestWeekDTO?) -> String? { week?.rangeText }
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
    /// SAMPLE figures for previews only.
    private static func makeSampleBody() -> PortfolioDigestBodyDTO {
        var sections: [PortfolioDigestSectionDTO] = []
        var moverRows: [PortfolioDigestRowDTO] = []
        moverRows.append(PortfolioDigestRowDTO(
            label: "NVDA", value: "+6.3%", detail: "Rose as demand for data-center chips stayed strong.",
            ticker: "NVDA", changePct: 6.3))
        moverRows.append(PortfolioDigestRowDTO(
            label: "AAPL", value: "-2.1%", detail: "Technology stocks also fell this week.",
            ticker: "AAPL", changePct: -2.1))
        moverRows.append(PortfolioDigestRowDTO(label: "MSFT", value: "0.0%", ticker: "MSFT", changePct: 0.02))
        sections.append(PortfolioDigestSectionDTO(
            key: "movers", title: "Top Movers", status: .ok,
            text: "Chip stocks rose on data-center demand while the wider technology group slipped, pulling AAPL lower.",
            rows: moverRows, note: nil,
            aiLabel: "Insight"
        ))
        var snapshotRows: [PortfolioDigestRowDTO] = []
        snapshotRows.append(PortfolioDigestRowDTO(
            label: "Profitability", value: "Soft → Moderate", detail: "Up", trend: .up))
        snapshotRows.append(PortfolioDigestRowDTO(
            label: "Growth", value: "Solid → Solid", detail: "No change", trend: .same))
        snapshotRows.append(PortfolioDigestRowDTO(
            label: "Price", value: "Moderate → Soft", detail: "Down", trend: .down))
        snapshotRows.append(PortfolioDigestRowDTO(
            label: "Financial Health", value: "Solid → Solid", detail: "No change", trend: .same))
        snapshotRows.append(PortfolioDigestRowDTO(label: "Insiders & Ownership", value: "Not known yet"))
        sections.append(PortfolioDigestSectionDTO(
            key: "snapshots", title: "Snapshot ratings", status: .ok,
            text: "NVDA's Profitability rating moved from Moderate to Solid.",
            rows: snapshotRows,
            note: "Not known yet: a rating was still loading or could not be read just now. Try again later.",
            aiLabel: "Insight"
        ))
        return PortfolioDigestBodyDTO(
            headline: "",
            sections: sections, holdingsCount: 6,
            generatedAt: "2026-12-12T20:00:07+00:00",
            disclaimer: "Educational only, not a recommendation; may contain errors."
        )
    }
}

extension PortfolioRatingChanges {
    static var sample: PortfolioRatingChanges? {
        PortfolioRatingChanges(portfolioId: "sample-portfolio", digest: PortfolioDigestResponseDTO.sampleBody,
                               weekText: PortfolioDigestResponseDTO.sampleWeek.rangeText, staleReason: nil)
    }
}
