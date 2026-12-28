//
//  ResearchModels.swift
//  ios
//
//  Data models for the Research screen
//

import Foundation
import SwiftUI

// MARK: - Cached Formatters
private enum ResearchFormatters {
    /// `"MMM d, yyyy"` for a plain instant, rendered in the DEVICE's zone.
    ///
    /// Locale/calendar are pinned even though the zone is not: a fixed `dateFormat` is
    /// resolved against the device's calendar unless told otherwise, so on a phone set to
    /// Thai (Buddhist), Japanese (era) or an Islamic calendar this pattern rendered that
    /// calendar's month and year — "9月 1, 0008" — which matches nothing else in the app.
    /// `en_US_POSIX` is the fixed-format locale that regional settings cannot reinterpret.
    ///
    /// Device zone is CORRECT here: the only caller is `AnalysisReport.formattedDate`, whose
    /// `created_at` is a plain moment in time with no business timezone attached, so "when it
    /// happened where you are" is the right reading.
    static let mediumDateFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.calendar = Calendar(identifier: .gregorian)
        f.dateFormat = "MMM d, yyyy"
        return f
    }()

    /// Server times; Postgres sends them with and without a fraction. Kept, because building one
    /// costs far more than using it and the Reports list maps every row at each 5 s read.
    static let isoWithFraction: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()
    static let isoWithoutFraction = ISO8601DateFormatter()

    // The credit renewal day is formatted by `CreditRenewalDate` (Core/Utilities), shared with
    // Account so the two never disagree: ET for the calendar allowance's 1st, the device's zone
    // for a subscriber's Apple renewal day (migration 196).
}

// MARK: - Research Tab
enum ResearchTab: String, CaseIterable {
    case research = "Research"
    case reports = "Reports"
}

// MARK: - Quick Ticker
struct QuickTicker: Identifiable, Equatable {
    let id = UUID()
    let symbol: String

    static let defaults: [QuickTicker] = [
        QuickTicker(symbol: "AAPL"),
        QuickTicker(symbol: "TSLA"),
        QuickTicker(symbol: "NVDA"),
        QuickTicker(symbol: "BTC")
    ]
}

// MARK: - Analysis Persona

/// Persona used to drive AI research. Originally an enum; now a struct so the
/// list can be hot-swapped from the backend `agent_personas` table without an
/// app release. Static instances + `allCases` preserve enum-style ergonomics.
struct AnalysisPersona: Identifiable, Hashable {
    let key: String           // snake_case backend key (e.g. "warren_buffett")
    let name: String          // display name (e.g. "The Quality Compounder")
    let tagline: String
    let iconName: String
    let systemIconName: String
    let accentColorHex: String
    let description: String

    var id: String { key }

    /// Backwards-compat alias — many call-sites use `persona.rawValue`.
    var rawValue: String { name }

    /// Backwards-compat alias — call-sites used `persona.backendKey`.
    var backendKey: String { key }

    /// Short "running" label, e.g. "Quality Agent" — shown while a report is processing.
    ///
    /// Keyed on `key`, NOT derived from `name`. `name` is now a style name, so the old
    /// `name.split(" ").last + " Agent"` produced "Compounder Agent" while the backend
    /// sent "Quality Agent" — a visible mismatch. Mirrors
    /// persona_config.PersonaConfig.agent_label_text; keep the two in sync.
    var agentLabel: String {
        "\(shortName) Agent"
    }

    /// Short tag label, e.g. "Quality". Mirrors the backend's agent_label stem.
    var shortName: String {
        switch key {
        case "warren_buffett": return "Quality"
        case "cathie_wood":    return "Disruption"
        case "peter_lynch":    return "GARP"
        case "bill_ackman":    return "Activist"
        case "michael_burry":  return "Contrarian"
        default:
            // Unknown key (a persona added backend-first): fall back to the last word
            // of the display name rather than showing nothing.
            return name.split(separator: " ").last.map(String.init) ?? name
        }
    }

    /// `name` without the leading article — "The Quality Compounder" → "Quality Compounder".
    ///
    /// For anywhere the name sits inline beside a label and cannot afford 22–26 characters.
    /// The General Settings "Default Analyst" row is the case that prompted it: at full length
    /// the longest names truncated to a fragment that named nothing. Dropping the article buys
    /// 4 characters and costs no meaning — the same trade `cardNameLines` already makes, which
    /// is why that now shares this instead of repeating the rule. The report chat's mode label
    /// ("Growth Hunter Agent") is built from it too.
    var compactName: String {
        let words = name.split(separator: " ").map(String.init)
        guard words.count > 1, words[0].caseInsensitiveCompare("the") == .orderedSame else {
            return name
        }
        return words.dropFirst().joined(separator: " ")
    }

    /// The display name split for the two-line persona card, with the leading article
    /// dropped: "The Quality Compounder" → ("Quality", "Compounder"); "The Deep Value
    /// Skeptic" → ("Deep Value", "Skeptic").
    ///
    /// PersonaCard used to split `name` itself into first-word / last-word, which became
    /// "The" / "Compounder" once the personas were renamed to style names.
    var cardNameLines: (top: String, bottom: String) {
        let words = compactName.split(separator: " ").map(String.init)
        guard let last = words.last else { return ("", name) }
        return (words.dropLast().joined(separator: " "), last)
    }

    /// Lens word for the persona-aware headline label ("Strong <lens> Profile").
    /// Mirrors ReportAgentPersona.lensWord — keep the two in sync.
    var lensWord: String {
        switch key {
        case "cathie_wood":   return "Growth"
        case "peter_lynch":   return "GARP"
        case "bill_ackman":   return "Value"
        case "michael_burry": return "Contrarian"
        default:              return "Value"   // warren_buffett + unknown
        }
    }

    /// The persona's hue as TEXT / a meaningful glyph, on a card. This is the SHARED
    /// default, per the palette rule that the shared token is always the text-safe one:
    /// a text value leaking into a stroke is merely less vivid, a graphic value leaking
    /// into text fails AA.
    ///
    /// Was `role: .graphic` — a 3:1 floor — so on a light card the shipped accents
    /// rendered their taglines at 3.04–4.23:1, i.e. below AA as body text at
    /// `PersonaCard`, `ReportCard` and `PersonasSheet`.
    var accentColor: Color { Color(themedHex: accentColorHex, role: .text, fallback: AppColors.primaryBlue) }

    /// The same hue as a SATURATED FILL that `AppColors.textOnAccent` ink sits on.
    ///
    /// Split from `accentColor` rather than replacing it, mirroring
    /// `LessonCategory.iconBackgroundColor` / `iconFillColor` in LearnModels.swift and
    /// for the same measured reason: the two roles pull in OPPOSITE directions. A
    /// `.fill`-clamped accent measures 3.25–3.45:1 against the DARK card, so one value
    /// for both jobs would trade seven readable foregrounds for two readable tiles.
    ///
    /// Pair this with `AppColors.textOnAccent` — never `.white`, never `textPrimary`.
    var accentFill: Color { Color(themedHex: accentColorHex, role: .fill, fallback: AppColors.primaryFill) }

    static func == (lhs: AnalysisPersona, rhs: AnalysisPersona) -> Bool {
        lhs.key == rhs.key
    }

    func hash(into hasher: inout Hasher) {
        hasher.combine(key)
    }

    // ── Hardcoded fallbacks ──────────────────────────────────────────────
    // Used when the backend fetch fails so the UI still works offline.

    static let warrenBuffett = AnalysisPersona(
        key: "warren_buffett",
        name: "The Quality Compounder",
        tagline: "Durable, Long-term Value",
        iconName: "icon_persona_buffett",
        systemIconName: "building.columns.fill",
        accentColorHex: "3B82F6",
        description: "Focuses on fundamental value, durable moats, consistent earnings, and long-term competitive advantages, and asks for a margin of safety on price."
    )

    static let cathieWood = AnalysisPersona(
        key: "cathie_wood",
        name: "The Disruption Seeker",
        tagline: "Disruptive Innovation",
        iconName: "icon_persona_wood",
        systemIconName: "bolt.fill",
        accentColorHex: "A855F7",
        description: "Emphasizes disruptive innovation, emerging technologies, and high-growth potential companies that could reshape industries."
    )

    static let peterLynch = AnalysisPersona(
        key: "peter_lynch",
        name: "The Growth Hunter",
        tagline: "Growth at a Reasonable Price",
        iconName: "icon_persona_lynch",
        systemIconName: "chart.line.uptrend.xyaxis",
        accentColorHex: "06B6D4",
        description: "Looks for growth at a reasonable price (GARP), weighing earnings growth against valuation, with a focus on understandable businesses."
    )

    static let billAckman = AnalysisPersona(
        key: "bill_ackman",
        name: "The Activist Concentrator",
        tagline: "Activist Value",
        iconName: "icon_persona_ackman",
        systemIconName: "megaphone.fill",
        accentColorHex: "F97316",
        description: "Takes concentrated positions in high-quality businesses, uses activist strategies to unlock value, and focuses on companies with durable competitive advantages."
    )

    static let michaelBurry = AnalysisPersona(
        key: "michael_burry",
        name: "The Deep Value Skeptic",
        tagline: "Contrarian Deep Value",
        iconName: "icon_persona_burry",
        systemIconName: "magnifyingglass",
        accentColorHex: "DC2626",
        description: "A contrarian skeptic who hunts deeply undervalued, out-of-favor companies with a large margin of safety, scrutinizes the balance sheet for hidden risk, and is wary of hype, crowded trades, and expensive darlings."
    )

    /// ⚠️ ORDER MATTERS: this is the display order of the persona row until
    /// `GET /research/personas` lands, and the order of Settings → Default Analyst. It must
    /// match the backend's `_PERSONA_DISPLAY_ORDER` (research.py), which is what the served list
    /// is sorted by — a mismatch makes the cards visibly reshuffle when the fetch arrives.
    /// Growth Hunter second, right after Quality Compounder (developer, 2026-09-23).
    /// Pinned by `backend/tests/test_persona_display_order.py`.
    static let allCases: [AnalysisPersona] = [
        .warrenBuffett, .peterLynch, .cathieWood, .billAckman, .michaelBurry
    ]

    static let fallbacks: [AnalysisPersona] = allCases

    /// The `UserDefaults` key behind Settings → AI & Research → "Default Analyst".
    /// Written by `AppSettingsView`'s `@AppStorage`, synced by `SettingsSyncManager`
    /// (`stringKeys`) and allow-listed by the backend's `_KNOWN_KEYS`. All four sites must
    /// agree; `test_ios_default_persona_setting.py` fails the build if one drifts.
    static let defaultPersonaStorageKey = "default_persona"

    /// The user's "Default Analyst" (Settings → AI & Research), stored by `.key`.
    /// Falls back to the Quality Compounder when unset or unrecognized.
    ///
    /// ⚠️ A stored-property initializer must never be the ONLY read of this.
    /// `ResearchViewModel.selectedPersona` still seeds itself from here for first paint, which
    /// is fine — what shipped the TestFlight bug is that the seed was the *only* read. That
    /// ViewModel is a `@StateObject` on a view `ContentView` opacity-mounts once and never
    /// re-creates, so the setting was read a single time per app process and changing it did
    /// nothing for the rest of the run. Anything that pre-selects an analyst must also re-read
    /// it — see `ResearchViewModel.applyDefaultPersona(force:)` and its two observers.
    static var settingsDefault: AnalysisPersona {
        settingsDefault(in: allCases)
    }

    /// `settingsDefault` resolved against a runtime persona list.
    ///
    /// `GET /research/personas` can serve a persona that is not in the hardcoded `allCases`
    /// (a backend-first addition), and resolving only against `allCases` would silently
    /// downgrade such a stored key to Buffett. Candidates win; `allCases` is the fallback so
    /// the setting still resolves before the fetch has landed.
    static func settingsDefault(in candidates: [AnalysisPersona]) -> AnalysisPersona {
        // EVERY rung must stay inside the pool. An earlier version fell back to
        // `allCases.first { $0.key == storedKey }`, which could hand back a persona the
        // backend no longer serves — leaving `selectedPersona` outside `personas`, so the
        // carousel highlighted NO card and the description card described an analyst that was
        // not on screen. That is worse than the arbitrary `mapped[0]` it replaced.
        let pool = candidates.isEmpty ? allCases : candidates
        let storedKey = UserDefaults.standard.string(forKey: defaultPersonaStorageKey)
        // Builds before 2026-07-28 stored a short name ("lynch"); it still means that analyst.
        let aliasKey = storedKey.flatMap { forPersonaToken($0)?.key }
        return pool.first { $0.key == storedKey }
            ?? pool.first { $0.key == aliasKey }
            ?? pool.first { $0.key == warrenBuffett.key }
            ?? pool.first
            ?? warrenBuffett
    }

    /// Build an `AnalysisPersona` from a backend `agent_personas` row.
    /// Falls back to the matching hardcoded persona's fields when the backend
    /// returns null/empty for icon/color/description.
    static func from(_ backend: BackendPersona) -> AnalysisPersona {
        let fallback = allCases.first { $0.key == backend.key }
        return AnalysisPersona(
            key: backend.key,
            name: backend.name,
            tagline: backend.tagline ?? fallback?.tagline ?? "",
            iconName: fallback?.iconName ?? "icon_persona_default",
            systemIconName: backend.iconName?.nonEmpty
                ?? fallback?.systemIconName
                ?? "person.crop.circle",
            accentColorHex: backend.accentColor?.nonEmpty
                ?? fallback?.accentColorHex
                ?? "3B82F6",
            description: backend.description ?? fallback?.description ?? ""
        )
    }
}

// MARK: - Report chat persona resolution

extension AnalysisPersona {
    /// The analysis style a report chat's `reference_id` ("TICKER|persona[|report_id]") names,
    /// or nil when it names none.
    ///
    /// Mirrors the backend's `report_voice_prompt.report_persona_key` step for step: over 512
    /// code points → nil, split KEEPING empty parts (Python's `split("|")`), segment [1] through
    /// the token rule below. Swift's default `split` drops empty parts, so "AAPL||peter_lynch"
    /// would have read Growth Hunter here while the server saw an empty segment and no mode.
    static func forChatReference(_ referenceId: String?) -> AnalysisPersona? {
        guard let referenceId, referenceId.unicodeScalars.count <= 512 else { return nil }
        let parts = referenceId.split(separator: "|", omittingEmptySubsequences: false)
        guard parts.count >= 2 else { return nil }
        return forPersonaToken(String(parts[1]))
    }

    /// One persona token — an agent tag ("lynch", legacy "dalio") or a persona key
    /// ("peter_lynch") — resolved the way the backend's `persona_key_from_tag` does.
    ///
    /// CLOSED, on purpose, in two ways:
    /// - It matches only the hard-coded `allCases`, never the server-fetched persona list: a
    ///   production `agent_personas` row can still carry an older display name, and that must
    ///   never reach the chat's mode label.
    /// - It has no fallback. The backend's grounding parse falls back to a default persona;
    ///   this does not, so an unknown token shows NO mode rather than borrowing one.
    ///
    /// Lengths count Unicode code points (`unicodeScalars`), which is what Python's `len` counts.
    static func forPersonaToken(_ raw: String) -> AnalysisPersona? {
        guard raw.unicodeScalars.count <= 64 else { return nil }
        let token = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !token.isEmpty else { return nil }
        let key = ReportAgentPersona(agentTag: token)?.personaKey ?? token
        return allCases.first { $0.key == key }
    }
}

// MARK: - Backend Persona DTO

struct BackendPersona: Decodable, Sendable {
    let id: String
    let key: String
    let name: String
    let tagline: String?
    let description: String?
    let iconName: String?
    let accentColor: String?
    let isActive: Bool?

    enum CodingKeys: String, CodingKey {
        case id, key, name, tagline, description
        case iconName = "icon_name"
        case accentColor = "accent_color"
        case isActive = "is_active"
    }
}

private extension String {
    var nonEmpty: String? { isEmpty ? nil : self }
}

// MARK: - Analysis Feature
struct AnalysisFeature: Identifiable {
    let id = UUID()
    let title: String
    let subtitle: String
    let iconName: String
    let systemIconName: String
    let iconColor: Color

    static let allFeatures: [AnalysisFeature] = [
        AnalysisFeature(
            title: "Financials & Forecasts",
            subtitle: "Revenue engine, fundamentals, growth metrics, and future projections",
            iconName: "icon_feature_financial",
            systemIconName: "chart.line.uptrend.xyaxis",
            iconColor: AppColors.gain
        ),
        AnalysisFeature(
            title: "Moat & Competitive Edge",
            subtitle: "Competitive position, pricing power, and macro risks",
            iconName: "icon_feature_competitive",
            systemIconName: "shield.fill",
            iconColor: AppColors.primaryBlue
        ),
        // Was "Insider & Wall Street" / "…and analyst consensus". Analyst price targets and
        // grades are outside the FMP licence, so a report can no longer deliver a Wall Street
        // consensus, and the card was promising one. Capital allocation replaces it because it IS
        // in every report — the "Insider & Management" deep dive is exactly Insider Activity,
        // Capital Allocation (dividends, buybacks, share count) and Key Management — and was the
        // one part of that module this list never mentioned (developer, 2026-09-23).
        AnalysisFeature(
            title: "Insider & Capital Allocation",
            subtitle: "Insider activity, buybacks and dividends, and key management",
            iconName: "icon_feature_whales",
            systemIconName: "person.2.fill",
            iconColor: AppColors.alertOrange
        ),
        AnalysisFeature(
            title: "Hidden Market Signals",
            subtitle: "Smart money flows with congressional trading activity and short positions",
            iconName: "icon_feature_signals",
            systemIconName: "antenna.radiowaves.left.and.right",
            iconColor: Color(lightHex: "0F766E", darkHex: "2DD4BF")
        ),
        AnalysisFeature(
            title: "AI Chat with Report",
            subtitle: "Ask follow-up questions and get instant answers",
            iconName: "icon_feature_ai",
            systemIconName: AppSymbols.ai,
            iconColor: AppColors.alertPurple
        )
    ]
}

// MARK: - Credit Balance
struct CreditBalance {
    /// The full spendable balance — both pools.
    let credits: Int
    let renewalDate: Date
    /// Credits that will survive the reset (bought as consumable IAP). 0 when the backend
    /// predates the split, which is correct there: no packs existed, so none were permanent.
    let purchasedCredits: Int
    /// Whether `renewalDate` came from the server's `resets_at`. When it did not (absent or
    /// unparseable), `renewalDate` is a one-month-out PLACEHOLDER, and copy that would state it
    /// as a fact about this account (`monthlyResetSummary`) says nothing instead.
    var renewalDateIsKnown: Bool = true

    /// Credits that actually expire at `renewalDate`.
    var monthlyCredits: Int { max(credits - purchasedCredits, 0) }

    /// `"Nov 1, 2026"` — the renewal day (`CreditRenewalDate`: ET for the calendar 1st, the
    /// device's zone for a subscriber's Apple renewal day).
    private var renewalDateText: String {
        CreditRenewalDate.long(renewalDate)
    }

    /// "Renews <date>" — or `nil` when NOTHING here renews.
    ///
    /// Optional on purpose. This string used to be unconditional and was rendered directly
    /// beneath the full balance, so a user who bought a 1,200-credit pack was told those
    /// credits renew — i.e. expire. App Store Guideline 3.1.1 forbids purchased credits
    /// expiring, so stating that they do is both false and a review risk. Callers that have a
    /// purchased component should render `purchasedSummary` alongside.
    var formattedRenewalDate: String? {
        guard monthlyCredits > 0 else { return nil }
        return "Renews \(renewalDateText)"
    }

    /// "Monthly credits renew <date>" — when the monthly allowance comes back, for a balance
    /// with NO monthly credits left (`formattedRenewalDate` is nil there). Without it a user
    /// at 0 was told "No credits remaining" and nothing about when that ends. It names the
    /// MONTHLY pool only, so it never implies purchased credits expire (Guideline 3.1.1). nil
    /// when the date is a placeholder rather than the server's.
    var monthlyResetSummary: String? {
        guard renewalDateIsKnown else { return nil }
        return "Monthly credits renew \(renewalDateText)"
    }

    /// "N never expire" — the honest counterpart, or nil when there is no purchased balance.
    var purchasedSummary: String? {
        purchasedCredits > 0 ? "\(purchasedCredits) never expire" : nil
    }

    /// One line describing the whole balance truthfully, whatever the mix.
    var compositionSummary: String {
        switch (formattedRenewalDate, purchasedSummary) {
        // Built from the date text, not `renews.lowercased()`: that lowercased the MONTH too
        // ("30 renews nov 1, 2026").
        case (.some, .some(let kept)):  return "\(monthlyCredits) renews \(renewalDateText) · \(kept)"
        case (.some(let renews), .none): return renews
        case (.none, .some(let kept)):
            guard let reset = monthlyResetSummary else { return kept }
            return "\(kept) · \(reset.lowercasedFirstLetter)"
        case (.none, .none):
            guard let reset = monthlyResetSummary else { return "No credits remaining" }
            return "No credits remaining · \(reset.lowercasedFirstLetter)"
        }
    }

    /// PREVIEW ONLY. No shipping code path may fall back to this — a fabricated
    /// balance shown as if real is worse than showing none (it contradicted the user's
    /// actual balance on two other tabs). The Research tab renders nothing until a real
    /// balance arrives; `LearnView` renders no balance at all.
    static let mock = CreditBalance(
        credits: 47,
        renewalDate: Calendar.current.date(byAdding: .month, value: 1, to: Date()) ?? Date(),
        purchasedCredits: 0
    )
}

private extension String {
    /// "Monthly credits renew Nov 1" → "monthly credits renew Nov 1": only the first letter, so
    /// a month name keeps its capital (`lowercased()` would not).
    var lowercasedFirstLetter: String {
        guard let head = first else { return self }
        return head.lowercased() + String(dropFirst())
    }
}

// MARK: - Trending Analysis
struct TrendingCompany: Identifiable, Hashable {
    let id = UUID()
    let ticker: String
    let name: String
    let price: String
    let marketCap: String
}

struct TrendingAnalysis: Identifiable, Hashable {
    let id: UUID
    let title: String
    let description: String
    let companies: [TrendingCompany]
    let interestPercent: Int
    let iconName: String
    let systemIconName: String

    /// TEXT-safe. Read as a foreground and as a 20%-alpha wash — `TrendingAnalysisDetailView`
    /// inks the hero glyph and the stat-card icons with it and washes the hero circle behind
    /// it. NOT a tile surface: see `iconFillColor`.
    let iconBackgroundColor: Color

    /// The same hue as a SATURATED TILE that ink sits on — `TrendingAnalysisRow`'s 44×44
    /// icon square.
    ///
    /// Split from `iconBackgroundColor` rather than replacing it, exactly as
    /// `LessonCategory.iconBackgroundColor`/`iconFillColor` and `AnalysisPersona.accentColor`/
    /// `accentFill` already are, and for the same measured reason: the two roles pull in
    /// OPPOSITE directions in dark. The text-safe values LIGHTEN there, so white on
    /// `primaryBlue` #60A5FA is 2.24:1, on `gain` #22C55E 2.28:1, on `alertPurple` #C084FC
    /// 2.64:1 — which is what the row was rendering, because it painted the text token.
    let iconFillColor: Color

    /// The ink `iconFillColor` requires. Stored rather than derived because this member spans
    /// BOTH fill families — `gainFill` is adaptive and needs near-black, the frozen fills need
    /// white — and a `Color` value cannot be asked at runtime which family it came from.
    /// One ink cannot serve both: near-black on frozen `primaryFill` is 3.81:1.
    let iconFillInk: Color

    init(title: String, description: String, companies: [TrendingCompany], interestPercent: Int, iconName: String, systemIconName: String, iconBackgroundColor: Color, iconFillColor: Color, iconFillInk: Color) {
        self.id = UUID()
        self.title = title
        self.description = description
        self.companies = companies
        self.interestPercent = interestPercent
        self.iconName = iconName
        self.systemIconName = systemIconName
        self.iconBackgroundColor = iconBackgroundColor
        self.iconFillColor = iconFillColor
        self.iconFillInk = iconFillInk
    }

    static func == (lhs: TrendingAnalysis, rhs: TrendingAnalysis) -> Bool {
        lhs.id == rhs.id
    }

    func hash(into hasher: inout Hasher) {
        hasher.combine(id)
    }

    var companiesCount: Int { companies.count }

    var formattedCompaniesCount: String {
        "\(companiesCount) companies"
    }

    var formattedInterest: String {
        "+\(interestPercent)% interest"
    }

    static let mockTrending: [TrendingAnalysis] = [
        TrendingAnalysis(
            title: "AI & Machine Learning Stocks",
            description: "NVDA, MSFT, GOOGL leading the AI infrastructure boom with record data center spending",
            companies: [
                TrendingCompany(ticker: "NVDA", name: "NVIDIA Corp.", price: "$142.50", marketCap: "$3.5T"),
                TrendingCompany(ticker: "MSFT", name: "Microsoft Corp.", price: "$428.30", marketCap: "$3.2T"),
                TrendingCompany(ticker: "GOOGL", name: "Alphabet Inc.", price: "$178.90", marketCap: "$2.2T"),
                TrendingCompany(ticker: "AMD", name: "Advanced Micro Devices", price: "$164.20", marketCap: "$265B"),
                TrendingCompany(ticker: "PLTR", name: "Palantir Technologies", price: "$24.80", marketCap: "$54B"),
                TrendingCompany(ticker: "SNOW", name: "Snowflake Inc.", price: "$162.40", marketCap: "$53B"),
                TrendingCompany(ticker: "AI", name: "C3.ai Inc.", price: "$28.50", marketCap: "$3.5B"),
                TrendingCompany(ticker: "PATH", name: "UiPath Inc.", price: "$22.10", marketCap: "$12.5B"),
                TrendingCompany(ticker: "AMZN", name: "Amazon.com Inc.", price: "$186.40", marketCap: "$1.9T"),
                TrendingCompany(ticker: "META", name: "Meta Platforms Inc.", price: "$512.60", marketCap: "$1.3T"),
                TrendingCompany(ticker: "CRM", name: "Salesforce Inc.", price: "$272.80", marketCap: "$264B"),
                TrendingCompany(ticker: "ORCL", name: "Oracle Corp.", price: "$128.90", marketCap: "$351B"),
            ],
            interestPercent: 127,
            iconName: "icon_trending_ai",
            systemIconName: "brain.head.profile",
            iconBackgroundColor: AppColors.primaryBlue,
            iconFillColor: AppColors.primaryFill,
            iconFillInk: AppColors.textOnAccent
        ),
        TrendingAnalysis(
            title: "Clean Energy Sector",
            description: "Solar and EV supply chains rebounding as global policy shifts accelerate adoption",
            companies: [
                TrendingCompany(ticker: "ENPH", name: "Enphase Energy Inc.", price: "$124.50", marketCap: "$16.8B"),
                TrendingCompany(ticker: "SEDG", name: "SolarEdge Technologies", price: "$68.30", marketCap: "$3.8B"),
                TrendingCompany(ticker: "FSLR", name: "First Solar Inc.", price: "$198.70", marketCap: "$21.2B"),
                TrendingCompany(ticker: "NEE", name: "NextEra Energy Inc.", price: "$76.40", marketCap: "$157B"),
                TrendingCompany(ticker: "TSLA", name: "Tesla Inc.", price: "$248.50", marketCap: "$792B"),
                TrendingCompany(ticker: "RIVN", name: "Rivian Automotive", price: "$16.20", marketCap: "$16.4B"),
                TrendingCompany(ticker: "PLUG", name: "Plug Power Inc.", price: "$3.85", marketCap: "$2.8B"),
                TrendingCompany(ticker: "BE", name: "Bloom Energy Corp.", price: "$14.60", marketCap: "$3.3B"),
            ],
            interestPercent: 89,
            iconName: "icon_trending_energy",
            systemIconName: "bolt.fill",
            iconBackgroundColor: AppColors.gain,
            // The one ADAPTIVE case here, hence near-black ink rather than white.
            iconFillColor: AppColors.gainFill,
            iconFillInk: AppColors.textOnFill
        ),
        TrendingAnalysis(
            title: "Quantum Computing",
            description: "IONQ, RGTI, QBTS gaining momentum as enterprise pilots move toward production",
            companies: [
                TrendingCompany(ticker: "IONQ", name: "IonQ Inc.", price: "$12.40", marketCap: "$2.7B"),
                TrendingCompany(ticker: "RGTI", name: "Rigetti Computing", price: "$1.85", marketCap: "$340M"),
                TrendingCompany(ticker: "QBTS", name: "D-Wave Quantum Inc.", price: "$1.20", marketCap: "$230M"),
                TrendingCompany(ticker: "IBM", name: "IBM Corp.", price: "$188.60", marketCap: "$172B"),
                TrendingCompany(ticker: "GOOGL", name: "Alphabet Inc.", price: "$178.90", marketCap: "$2.2T"),
                TrendingCompany(ticker: "HON", name: "Honeywell International", price: "$204.30", marketCap: "$134B"),
            ],
            interestPercent: 156,
            iconName: "icon_trending_quantum",
            systemIconName: "atom",
            iconBackgroundColor: AppColors.alertPurple,
            iconFillColor: AppColors.alertPurpleFill,
            iconFillInk: AppColors.textOnAccent
        )
    ]
}

// MARK: - Analysis Cost
struct AnalysisCost {
    let credits: Int

    static let standard = AnalysisCost(credits: 20)
}

// MARK: - Run Again Request

/// "Run Again" on a report, parked on `AppState.pendingResearchRerun` by `TickerReportView` and
/// run by the Research tab through the same `generateAnalysis()` the Generate button uses.
///
/// Equatable for `.onChange`. Consumed and cleared, so a second tap with equal values is still
/// a change from nil and runs again.
struct ResearchRerunRequest: Equatable {
    let ticker: String
    /// Backend persona key ("warren_buffett") of the report ON SCREEN — `report.agent.personaKey`.
    let personaKey: String
    /// `AppActions.shared.currentAccountId` at the tap. A request whose account no longer holds
    /// the session is dropped, never charged to whoever holds it now.
    let ownerId: String?
    /// false only for the "yes" to a `RepeatPurchase`.
    var askIfRepeat = true
}

/// Asked before credits buy the same report a second time. Until the next market close a new run
/// of a company and analyst hands back the report that exists, at the full price.
struct RepeatPurchase {
    /// What a "yes" runs.
    let request: ResearchRerunRequest
    /// The analyst's name: by the time this shows, the screen may hold another company or analyst.
    let analyst: String
    let isRunning: Bool
    /// The report they have. nil while it is being made, or if the list could not be read.
    let report: AnalysisReport?

    var message: String {
        isRunning && report == nil
            ? "Your \(request.ticker) report by the \(analyst) is already being made, and a second "
                + "one would be word for word the same."
            : "You already have the \(request.ticker) report by the \(analyst), and a new one would "
                + "be word for word the same. Reports get new numbers after each market close."
    }
}

// MARK: - Report Status
enum ReportStatus: String {
    case processing = "Processing"
    case failed = "Failed"
    case ready = "Ready"

    var color: Color {
        switch self {
        case .processing: return AppColors.primaryBlue  // Blue
        case .failed: return AppColors.loss       // Red
        case .ready: return AppColors.gain        // Green
        }
    }
}

// MARK: - Analysis Report
struct AnalysisReport: Identifiable, Hashable {
    /// The server row id, so a card keeps its identity across reloads. It used to be a fresh
    /// `UUID` minted on every construction — and `loadReports()` rebuilds every row on the 5 s
    /// poll, so SwiftUI tore down and re-inserted every card each tick, and every company logo
    /// flashed back to its initials tile (TestFlight 1.0 (9): "the whole screen here is
    /// blink"). Mock / UI-only rows have no `backendId`; their (ticker, persona) pairs are
    /// unique by construction. Never ticker alone: one ticker under two analysts is two rows.
    var id: String { backendId ?? "mock:\(ticker):\(persona.key)" }
    /// Backend `research_reports.id` UUID. Optional because mock data
    /// (and any UI-only AnalysisReport) won't have one. Used by
    /// TickerReportViewModel to fetch the cached `ticker_report_data`
    /// JSONB instead of regenerating via /stocks/{ticker}/report.
    let backendId: String?
    let companyName: String
    let ticker: String
    let industry: String
    let persona: AnalysisPersona
    let status: ReportStatus
    var progress: Double? // 0.0 to 1.0, only for processing
    /// Live progress text from `research_reports.current_step` (e.g.
    /// "Analyzing fundamentals..."). Rendered under the progress bar
    /// while a report is in-flight. `var` so the live generation stream
    /// can mirror its real-time progress onto this row (the list query lags).
    var currentStep: String?
    let rating: Double?   // 0-100, only for ready
    let ratingLabel: String? // e.g. "Strong Quality Business", only for ready
    let date: Date
    let isRefunded: Bool
    /// Credits ACTUALLY charged for THIS row (5 pre-migration, 20 now). Drives the refund
    /// chip's amount so an old row shows its real refund, not a hardcoded constant. Optional
    /// for decode resilience + mock/UI-only reports (the view falls back to the current cost).
    var creditsCharged: Int? = nil
    /// When the server actually STARTED the work (`processing_started_at`); nil while the
    /// report is still queued behind the agent semaphore, and for mock / old-backend rows.
    /// The server's 600 s pipeline ceiling runs from here, so this — not `date` — is what
    /// the local timeout pass measures against.
    var processingStartedAt: Date? = nil
    /// Whether the refund behind `isRefunded` actually LANDED — `refund_confirmed` on the list.
    /// `isRefunded` is only the CLAIM (taken before the refund runs, and what Retry's balance
    /// gate keys on); this says whether the credits came back. nil = unknown (an older backend,
    /// a refund from before the column): the legacy chip stands.
    var refundConfirmed: Bool? = nil

    /// The failed card's credits line: "Refunded N credits" once the refund is claimed, unless
    /// the server says it has NOT landed yet — then "Refund pending", so a card never claims
    /// credits came back while they are still owed. nil = no line (not failed, or nothing
    /// claimed). The amount is what THIS row was charged (`credits_charged`: 5 on a
    /// pre-migration row, 20 now), falling back to the current cost only when absent.
    var refundChipText: String? {
        guard status == .failed, isRefunded else { return nil }
        if refundConfirmed == false { return "Refund pending" }
        let amount = creditsCharged ?? AnalysisCost.standard.credits
        return "Refunded \(amount) \(amount == 1 ? "credit" : "credits")"
    }

    /// Claimed but not confirmed: the refund is owed and has not landed.
    var refundIsPending: Bool { status == .failed && isRefunded && refundConfirmed == false }

    var formattedDate: String {
        ResearchFormatters.mediumDateFormatter.string(from: date)
    }

    var tickerAndIndustry: String {
        industry.isEmpty ? ticker : "\(ticker) • \(industry)"
    }

    var progressPercent: Int {
        Int((progress ?? 0) * 100)
    }

    /// Copy with status flipped to `.failed` for the client-side timeout path.
    /// Other fields pass through unchanged so the card identity (ticker /
    /// persona / date) stays stable across the transition.
    func withClientTimeout() -> AnalysisReport {
        AnalysisReport(
            backendId: backendId,
            companyName: companyName,
            ticker: ticker,
            industry: industry,
            persona: persona,
            status: .failed,
            progress: progress,
            currentStep: "Service temporarily unavailable. Tap Retry to try again.",
            rating: rating,
            ratingLabel: ratingLabel,
            date: date,
            isRefunded: isRefunded,
            creditsCharged: creditsCharged,
            processingStartedAt: processingStartedAt,
            refundConfirmed: refundConfirmed
        )
    }

    // Equatable / Hashable are SYNTHESIZED (memberwise) on purpose — no hand-written `==`.
    // SwiftUI compares a row's `report` with `==`; an id-only `==` over a stable id would call
    // a card "unchanged" when only its progress, step text or status moved, and freeze it.

    static let mockReports: [AnalysisReport] = [
        AnalysisReport(
            backendId: nil,
            companyName: "Oracle Corporation",
            ticker: "ORCL",
            industry: "Enterprise Software",
            persona: .warrenBuffett,
            status: .ready,
            progress: nil,
            currentStep: nil,
            rating: 82,
            ratingLabel: "Strong Quality Business",
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 2, day: 7)) ?? Date(),
            isRefunded: false
        ),
        AnalysisReport(
            backendId: nil,
            companyName: "Tesla Inc.",
            ticker: "TSLA",
            industry: "Automotive",
            persona: .cathieWood,
            status: .processing,
            progress: 0.67,
            currentStep: "Analyzing fundamentals...",
            rating: nil,
            ratingLabel: nil,
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 2, day: 20)) ?? Date(),
            isRefunded: false
        ),
        AnalysisReport(
            backendId: nil,
            companyName: "Meta Platforms",
            ticker: "META",
            industry: "Social Media",
            persona: .billAckman,
            status: .failed,
            progress: nil,
            currentStep: nil,
            rating: nil,
            ratingLabel: nil,
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 2, day: 19)) ?? Date(),
            isRefunded: true
        ),
        AnalysisReport(
            backendId: nil,
            companyName: "Apple Inc.",
            ticker: "AAPL",
            industry: "Technology",
            persona: .warrenBuffett,
            status: .ready,
            progress: nil,
            currentStep: nil,
            rating: 90,
            ratingLabel: "Excellent Quality Business",
            date: Calendar.current.date(from: DateComponents(year: 2024, month: 12, day: 24)) ?? Date(),
            isRefunded: false
        ),
        AnalysisReport(
            backendId: nil,
            companyName: "NVIDIA Corp.",
            ticker: "NVDA",
            industry: "Semiconductors",
            persona: .peterLynch,
            status: .ready,
            progress: nil,
            currentStep: nil,
            rating: 95,
            ratingLabel: "Excellent Quality Business",
            date: Calendar.current.date(from: DateComponents(year: 2024, month: 12, day: 23)) ?? Date(),
            isRefunded: false
        )
    ]
}

// MARK: - Community Insight

/// A community comment row. No sample rows are compiled in: the old static samples were invented
/// testimonials ("Highly recommend!") naming real investors, shipped in release builds as the
/// ViewModel's default. Previews build their own neutral sample inline.
struct CommunityInsight: Identifiable {
    let id = UUID()
    let userName: String
    let userAvatarName: String
    let postedAt: Date
    let comment: String
    let likesCount: Int
    let commentsCount: Int

    var timeAgo: String {
        let formatter = RelativeDateTimeFormatter()
        formatter.unitsStyle = .abbreviated
        return formatter.localizedString(for: postedAt, relativeTo: Date())
    }
}

// MARK: - Report Sort Option
enum ReportSortOption: String, CaseIterable {
    case dateNewest = "Newest First"
    case dateOldest = "Oldest First"
    case ratingHigh = "Highest Rated"
    case ratingLow = "Lowest Rated"
}

extension ReportSortOption {
    /// What `ResearchViewModel` persists for the Reports sort — NEVER `rawValue`.
    ///
    /// `rawValue` is the menu label ("Newest First") and `ReportsListSection` renders it, so
    /// rewording the menu would silently orphan every stored choice and drop users back on
    /// the default. A storage contract: never change an id; a new case gets its own (the switch
    /// has no `default:`, so it cannot compile without one).
    var storageID: String {
        switch self {
        case .dateNewest: return "date_newest"
        case .dateOldest: return "date_oldest"
        case .ratingHigh: return "rating_high"
        case .ratingLow: return "rating_low"
        }
    }

    /// nil for an absent, retired or garbage id — the caller shows the default and leaves
    /// the stored value alone (it is only ever overwritten by the user's next pick).
    init?(storageID: String) {
        guard let match = Self.allCases.first(where: { $0.storageID == storageID }) else {
            return nil
        }
        self = match
    }
}

// MARK: - Report Time Section
/// Time bands used to group the Reports list for scannability. `allCases`
/// order IS the display order (newest → oldest). Bucketing uses lower date
/// cutoffs so the bands tile the timeline with no gap and no overlap: the
/// "last 7 days" rolling window and the "previous calendar month" band would
/// otherwise leave the 8–30-day region homeless — `.lastMonth` absorbs it.
enum ReportTimeSection: String, CaseIterable {
    case recent    = "RECENT"      // within the last 7 days (rolling)
    case lastMonth = "LAST MONTH"  // older than Recent, on/after the 1st of the previous calendar month
    case older     = "OLDER"       // everything else

    /// Classify a report date. `now` / `calendar` are injectable for tests.
    static func bucket(for date: Date, now: Date = Date(), calendar: Calendar = .current) -> ReportTimeSection {
        // Recent: within the last 7 days. Anchored to startOfDay so the window
        // is stable regardless of the current time-of-day (and future-dated
        // rows from clock skew fall here, which is correct).
        let startToday = calendar.startOfDay(for: now)
        if let recentCutoff = calendar.date(byAdding: .day, value: -7, to: startToday), date >= recentCutoff {
            return .recent
        }
        // Last Month: older than Recent but on/after the 1st of the previous
        // calendar month (absorbs the 8–30-day "gap" region).
        let comps = calendar.dateComponents([.year, .month], from: now)
        if let firstThisMonth = calendar.date(from: comps),
           let firstPrevMonth = calendar.date(byAdding: .month, value: -1, to: firstThisMonth),
           date >= firstPrevMonth {
            return .lastMonth
        }
        return .older
    }
}

/// What the Reports list knows, which an empty array alone cannot say.
///
/// The tab used to read every empty list as a first run, so while the first load was still
/// running, and after it had failed, an owner of fifty paid reports was told "No analyses yet"
/// over a "Generate your first analysis" button (2026-12-27).
enum ReportsListPhase: Equatable {
    /// No list answer yet for this identity: the first read is running or about to.
    case loading
    /// The rows are what the server last said, so an empty list is a true statement.
    case loaded
    /// Rows are on screen, but the newest full load (tab entry, pull-to-refresh) brought no list.
    /// Never set by the 5 s poll: a note that came and went with one lost tick on mobile data
    /// would be the "blink" a tester reported.
    case stale
    /// The newest read failed and there were no rows to keep. Carries the mapped message.
    case failed(message: String)
}

/// What is known about the reports below the newest page (the list shows that page first).
enum OlderReportsPhase {
    /// No list has arrived yet.
    case unknown
    case loading
    /// The read stopped before the end, so the list is missing some.
    case failed
    /// Read, but not put in the list while the user is picking from it.
    case heldBack
    /// Every report of the account is in the list.
    case complete
}

/// One time-grouped section of the Reports list. A struct (not a tuple) so it's
/// `Identifiable` — SwiftUI `ForEach` can't key off a tuple element.
struct ReportSectionGroup: Identifiable {
    let section: ReportTimeSection
    let reports: [AnalysisReport]
    var id: ReportTimeSection { section }
}

// MARK: - Backend → UI Mapping

extension AnalysisReport {
    /// Map a backend report list item to a local AnalysisReport for UI.
    static func from(_ item: BackendReportListItem) -> AnalysisReport {
        // Look up persona by backend key; default to first fallback if unknown.
        let persona = AnalysisPersona.allCases.first {
            $0.key == item.investorPersona
        } ?? .warrenBuffett

        // Map backend status string to enum
        let status: ReportStatus = {
            switch item.status {
            case "completed": return .ready
            case "failed": return .failed
            default: return .processing // "pending" or "processing"
            }
        }()

        func parseISO(_ raw: String?) -> Date? {
            guard let raw else { return nil }
            return ResearchFormatters.isoWithFraction.date(from: raw)
                ?? ResearchFormatters.isoWithoutFraction.date(from: raw)
        }
        let date: Date = parseISO(item.createdAt) ?? Date()
        let processingStartedAt: Date? = parseISO(item.processingStartedAt)

        // Progress: backend sends 0-100 int, UI expects 0.0-1.0 Double
        let progress: Double? = {
            if status == .processing, let p = item.progress {
                return Double(p) / 100.0
            }
            return nil
        }()

        // Rating label from overall_score — route through QualityBand (the single
        // source of truth) so the list row and the report gauge can never disagree.
        // (Previously this used its own 81/61/41 cutoffs + different labels, so the
        // same score showed one band on the list and another on the report.)
        let ratingLabel: String? = {
            guard let score = item.overallScore else { return nil }
            return QualityBand.forScore(Int(score.rounded())).profileLabel(lens: persona.lensWord)
        }()

        return AnalysisReport(
            backendId: item.id,
            companyName: item.companyName ?? item.ticker,
            ticker: item.ticker,
            industry: item.industry ?? "",
            persona: persona,
            status: status,
            progress: progress,
            currentStep: item.currentStep,
            rating: item.overallScore,
            ratingLabel: ratingLabel,
            date: date,
            isRefunded: item.isRefunded ?? false,
            creditsCharged: item.creditsCharged,
            processingStartedAt: processingStartedAt,
            refundConfirmed: item.refundConfirmed
        )
    }
}

extension CreditBalance {
    /// Map backend credits response to CreditBalance.
    static func from(_ response: BackendCreditsResponse) -> CreditBalance {
        CreditBalance(
            credits: response.remaining,
            renewalDate: Self.parseResetDate(response.resetsAt),
            // 0 when the backend predates the split — correct, since no packs existed then.
            purchasedCredits: response.purchasedRemaining ?? 0,
            renewalDateIsKnown: Self.parseResetDateIfPresent(response.resetsAt) != nil
        )
    }

    /// Map `AppState.user.credits` — the app-wide single source of truth — to the
    /// display model. Lets any screen render the SAME balance without issuing its own
    /// `/users/me/credits` request (the Learn tab previously hardcoded a fabricated
    /// one instead, which then disagreed with Research and Profile).
    static func from(_ info: CreditInfo) -> CreditBalance {
        CreditBalance(
            credits: info.remaining,
            renewalDate: Self.parseResetDate(info.resetsAt),
            purchasedCredits: info.purchasedCredits,
            renewalDateIsKnown: Self.parseResetDateIfPresent(info.resetsAt) != nil
        )
    }

    /// Shared ISO-8601 parsing for the reset timestamp. The backend emits it with and
    /// without fractional seconds depending on the row, so both are attempted; an
    /// unparseable or absent value falls back to one month out rather than to `Date()`
    /// (which would render as "Renews today" forever).
    static func parseResetDate(_ resetsAt: String?) -> Date {
        parseResetDateIfPresent(resetsAt)
            ?? Calendar.current.date(byAdding: .month, value: 1, to: Date()) ?? Date()
    }

    /// The server's reset instant, or nil when it is absent or unparseable — the signal
    /// `renewalDateIsKnown` carries, so a placeholder date is never stated as this account's.
    static func parseResetDateIfPresent(_ resetsAt: String?) -> Date? {
        guard let resetsAt else { return nil }
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = formatter.date(from: resetsAt) { return d }
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.date(from: resetsAt)
    }
}

// MARK: - Backend Trending Analysis DTOs

/// Decodable DTO matching backend GET /research/trending response items.
struct BackendTrendingCompany: Decodable, Sendable {
    let ticker: String
    let name: String
    let price: String?
    let marketCap: String?

    enum CodingKeys: String, CodingKey {
        case ticker, name, price
        case marketCap = "market_cap"
    }
}

struct BackendTrendingAnalysis: Decodable, Sendable {
    let title: String
    let description: String
    let companies: [BackendTrendingCompany]
    let interestPercent: Int
    let systemIconName: String
    let iconBackgroundColor: String

    enum CodingKeys: String, CodingKey {
        case title, description, companies
        case interestPercent = "interest_percent"
        case systemIconName = "system_icon_name"
        case iconBackgroundColor = "icon_background_color"
    }
}

extension TrendingAnalysis {
    /// Map a backend trending analysis to a local TrendingAnalysis for UI.
    static func from(_ item: BackendTrendingAnalysis) -> TrendingAnalysis {
        let companies = item.companies.map { c in
            TrendingCompany(
                ticker: c.ticker,
                name: c.name,
                price: c.price ?? "",
                marketCap: c.marketCap ?? ""
            )
        }
        return TrendingAnalysis(
            title: item.title,
            description: item.description,
            companies: companies,
            interestPercent: item.interestPercent,
            iconName: "",
            systemIconName: item.systemIconName,
            // ONE server hex, clamped TWICE — once per role, because this value is read as
            // both. Previously it was clamped `.fill` only, on the grounds that
            // `TrendingAnalysisRow` paints it as a saturated 44×44 tile; that left
            // `TrendingAnalysisDetailView` inking its hero glyph and stat-card icons with a
            // `.fill`-clamped colour, which is the same role confusion pointing the other
            // way. The row now takes `iconFillColor` and the detail view keeps the text-safe
            // arm, so each clamp matches the job it is used for.
            iconBackgroundColor: Color(themedHex: item.iconBackgroundColor, role: .text, fallback: AppColors.primaryBlue),
            iconFillColor: Color(themedHex: item.iconBackgroundColor, role: .fill, fallback: AppColors.primaryFill),
            // `.fill` guarantees white clears 4.5 ON the result, which is what that clamp is
            // FOR — so the server arm is always the frozen family's ink.
            iconFillInk: AppColors.textOnAccent
        )
    }
}
