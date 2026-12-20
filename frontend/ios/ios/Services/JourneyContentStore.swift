//
//  JourneyContentStore.swift
//  ios
//
//  Source of Investor Journey lesson content (the swipeable story cards).
//
//  Primary source: the backend `/api/v1/learn/journey` endpoint, which serves each
//  lesson's story_content (cards with remote audio/image URLs) from Supabase.
//  Offline fallback: the bundled journey_lessons.json (text only — narration then
//  falls back to on-device speech until the backend/Storage is reachable).
//
//  Both sources are mapped into the same LessonTopicCard model, so the views and
//  ViewModel never care where the content came from.
//

import Foundation
import Combine
import UIKit

// MARK: - Backend DTOs (GET /api/v1/learn/journey)
//
// Decoding is LENIENT by design. The backend serves each lesson's `story_content` JSONB verbatim
// (no card-shape validation), so a single row hand-edited in Supabase Studio — a card missing
// `type`, a card that isn't even an object, a lesson missing `title` — must NOT fail the decode of
// the WHOLE response. Swift array decoding is all-or-nothing, so one bad card would otherwise throw
// and drop ALL ~27 lessons back to the text-only bundled fallback (every DB-only lesson vanishes,
// every lesson loses its remote audio + read-along). Instead, a bad card/lesson is dropped and the
// rest survive — the same defensive stance ReadAlongSentence already takes for its timings.

/// Never-throwing wrapper: a failed element decodes to `nil` instead of failing the whole array.
///
/// Every drop is LOGGED. A silently dropped lesson/card is invisible — the outer decode succeeds and
/// the store just serves the stale bundled copy — so the only symptom is "the lesson I published
/// never appeared", with nothing to grep. The coding path plus the element's `title`/`type` is
/// enough to find the offending `lessons` row in Supabase.
nonisolated private struct FailableDecodable<Wrapped: Decodable>: Decodable {
    let value: Wrapped?
    init(from decoder: Decoder) throws {
        do {
            value = try Wrapped(from: decoder)
        } catch {
            value = nil
            let id = (try? DroppedElementIdentity(from: decoder))?.label ?? "unidentifiable"
            let path = decoder.codingPath
                .map { $0.intValue.map { i in "[\(i)]" } ?? ".\($0.stringValue)" }
                .joined()
            print("[JourneyContentStore] dropped \(Wrapped.self) at \(path) [\(id)]: \(error)")
        }
    }
}

/// Best-effort identity peek at a dropped element. All fields optional, so it decodes for any JSON
/// object and simply fails (=> nil) for a scalar.
nonisolated private struct DroppedElementIdentity: Decodable {
    let title: String?
    let type: String?

    var label: String {
        let parts = [title.map { "title=\($0)" }, type.map { "type=\($0)" }].compactMap { $0 }
        return parts.isEmpty ? "no title/type" : parts.joined(separator: " ")
    }
}

nonisolated private struct JourneyAPIResponse: Decodable, Sendable {
    let lessons: [JourneyAPILesson]

    private enum CodingKeys: String, CodingKey { case lessons }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let raw = ((try? c.decodeIfPresent([FailableDecodable<JourneyAPILesson>].self, forKey: .lessons)) ?? nil) ?? []
        lessons = raw.compactMap { $0.value }   // drop any lesson that failed (e.g. missing title)
    }
}

nonisolated private struct JourneyAPILesson: Decodable, Sendable {
    let title: String              // required: it's the stable lesson key; a title-less lesson is dropped
    let storyContent: JourneyAPIStory?
    // Catalog metadata. The backend has always sent these (schemas/journey.py) and the decoder
    // always threw them away, so the Learn tab's structure came exclusively from the hardcoded
    // `InvestorJourneyData.sampleData`: a lesson seeded to Supabase was fetched, decoded, cached —
    // and never displayed, because no level owned it. Every field is lenient; a row missing one
    // still contributes its cards.
    let level: String?
    let description: String?
    let durationMinutes: Int?
    let category: String?
    let sortOrder: Int?

    enum CodingKeys: String, CodingKey {
        case title
        case storyContent = "story_content"
        case level
        case description
        case durationMinutes = "duration_minutes"
        case category
        case sortOrder = "sort_order"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        title = try c.decode(String.self, forKey: .title)
        storyContent = (try? c.decodeIfPresent(JourneyAPIStory.self, forKey: .storyContent)) ?? nil
        level = (try? c.decodeIfPresent(String.self, forKey: .level)) ?? nil
        description = (try? c.decodeIfPresent(String.self, forKey: .description)) ?? nil
        durationMinutes = (try? c.decodeIfPresent(Int.self, forKey: .durationMinutes)) ?? nil
        category = (try? c.decodeIfPresent(String.self, forKey: .category)) ?? nil
        sortOrder = (try? c.decodeIfPresent(Int.self, forKey: .sortOrder)) ?? nil
    }
}

/// One server-authored catalog entry, in the shape the journey builder needs.
struct JourneyCatalogEntry: Sendable {
    let title: String
    let description: String
    let level: JourneyLevel
    let durationMinutes: Int
    let category: LessonCategory
    let sortOrder: Int
}

nonisolated private struct JourneyAPIStory: Decodable, Sendable {
    let cards: [JourneyAPICard]

    private enum CodingKeys: String, CodingKey { case cards }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let raw = ((try? c.decodeIfPresent([FailableDecodable<JourneyAPICard>].self, forKey: .cards)) ?? nil) ?? []
        cards = raw.compactMap { $0.value }   // drop malformed cards; keep the good ones
    }
}

nonisolated private struct JourneyAPICard: Decodable, Sendable {
    let type: String
    let headline: String?
    let text: String?
    let audioUrl: String?   // remote Supabase Storage URL
    let imageUrl: String?
    let videoUrl: String?
    let cta: String?
    let readAlongWords: [ReadAlongWord]?   // per-word narration timings (forced-aligned)

    enum CodingKeys: String, CodingKey {
        case type, headline, text, audioUrl, imageUrl, videoUrl, cta, readAlongWords
    }

    init(from decoder: Decoder) throws {
        // A card object with a missing/null `type` still decodes — it maps to a content card
        // (makeCard's default branch) rather than throwing and dropping every sibling card.
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.type = (((try? c.decodeIfPresent(String.self, forKey: .type)) ?? nil) ?? "content")
        self.headline = ((try? c.decodeIfPresent(String.self, forKey: .headline)) ?? nil)
        self.text = ((try? c.decodeIfPresent(String.self, forKey: .text)) ?? nil)
        self.audioUrl = ((try? c.decodeIfPresent(String.self, forKey: .audioUrl)) ?? nil)
        self.imageUrl = ((try? c.decodeIfPresent(String.self, forKey: .imageUrl)) ?? nil)
        self.videoUrl = ((try? c.decodeIfPresent(String.self, forKey: .videoUrl)) ?? nil)
        self.cta = ((try? c.decodeIfPresent(String.self, forKey: .cta)) ?? nil)
        self.readAlongWords = ((try? c.decodeIfPresent([ReadAlongWord].self, forKey: .readAlongWords)) ?? nil)
    }
}

// MARK: - Bundled DTOs (journey_lessons.json)
//
// Decoded with the SAME leniency as the remote path above. The bundle ships in-binary, so a bad
// element is an authoring mistake rather than a Studio edit — but a single bundled card missing
// `type` (or a lesson missing `title`) would otherwise throw in JSONDecoder().decode and drop the
// ENTIRE offline fallback (all 27 lessons), taking down offline mode AND the offline fallback for
// remote-only content. Drop the one bad element, keep the rest — matching JourneyAPICard.
//
// `nonisolated` (like every DTO in this file) so the Decodable conformances work off the main
// actor: the store decodes this 824 KB file on a detached task, never at tab mount on main.

nonisolated private struct JourneyBundleFile: Decodable, Sendable {
    let lessons: [JourneyBundleLesson]

    private enum CodingKeys: String, CodingKey { case lessons }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let raw = ((try? c.decodeIfPresent([FailableDecodable<JourneyBundleLesson>].self, forKey: .lessons)) ?? nil) ?? []
        lessons = raw.compactMap { $0.value }
    }
}

nonisolated private struct JourneyBundleLesson: Decodable, Sendable {
    let title: String
    let cards: [JourneyBundleCard]

    private enum CodingKeys: String, CodingKey { case title, cards }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        title = try c.decode(String.self, forKey: .title)   // title-less lesson dropped by the outer lenient array
        let raw = ((try? c.decodeIfPresent([FailableDecodable<JourneyBundleCard>].self, forKey: .cards)) ?? nil) ?? []
        cards = raw.compactMap { $0.value }
    }
}

nonisolated private struct JourneyBundleCard: Decodable, Sendable {
    let type: String
    let headline: String?
    let text: String?
    let audioClip: String?   // bundle resource basename (legacy / offline)
    let hasImage: Bool?
    let cta: String?
    let readAlongWords: [ReadAlongWord]?   // baked in by align_journey_audio.py

    private enum CodingKeys: String, CodingKey {
        case type, headline, text, audioClip, hasImage, cta, readAlongWords
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        type = (((try? c.decodeIfPresent(String.self, forKey: .type)) ?? nil) ?? "content")
        headline = ((try? c.decodeIfPresent(String.self, forKey: .headline)) ?? nil)
        text = ((try? c.decodeIfPresent(String.self, forKey: .text)) ?? nil)
        audioClip = ((try? c.decodeIfPresent(String.self, forKey: .audioClip)) ?? nil)
        hasImage = ((try? c.decodeIfPresent(Bool.self, forKey: .hasImage)) ?? nil)
        cta = ((try? c.decodeIfPresent(String.self, forKey: .cta)) ?? nil)
        readAlongWords = ((try? c.decodeIfPresent([ReadAlongWord].self, forKey: .readAlongWords)) ?? nil)
    }
}

// MARK: - Store

@MainActor
final class JourneyContentStore: ObservableObject {
    static let shared = JourneyContentStore()

    /// Bumped each time a backend load replaced lessons or the catalog, so the Learn tab's card
    /// can rebuild. Everything it covers is already swapped when it fires.
    @Published private(set) var revision = 0

    private var bundledByTitle: [String: [LessonTopicCard]] = [:]
    private var remoteByTitle: [String: [LessonTopicCard]] = [:]
    /// Latched only after remote content has actually LANDED (see `prefetch()`).
    private var didPrefetch = false
    /// When remote content last landed. The clip URLs in it are signed for a day at most, so an app
    /// left in memory overnight fetches again on the next visit instead of opening on dead URLs.
    private var loadedAt: Date?
    private static let maxContentAge: TimeInterval = 12 * 3600
    /// The single in-flight fetch, so concurrent callers join it instead of racing past it.
    private var prefetchTask: Task<Void, Never>?
    /// The bundled offline fallback being read and decoded off the main thread (see `init`).
    private var bundledLoad: Task<Void, Never>?

    private init() {
        // The file work is DETACHED. This store is first touched while ContentView mounts all
        // five tabs at cold launch (`LearnViewModel.init`), and reading + decoding the 824 KB
        // bundle inline sat on the main thread in front of Home's first content frame (Sentry
        // CAYDEX-APPLE-IOS-S follow-up, 2026-11-01). Only the cheap mapping comes back to main.
        bundledLoad = Task {
            let file = await Task.detached(priority: .utility) { Self.decodeBundledFile() }.value
            self.applyBundled(file)
        }
    }

    /// Returns once the bundled fallback is in place (at once, after the first time). Until then
    /// the readers below see remote content only. `prefetch()` awaits this, so a caller that awaits
    /// a prefetch always reads remote-then-bundled.
    func bundledContentLoaded() async {
        await bundledLoad?.value
    }

    /// Authored cards for a lesson: prefer fresh backend content, fall back to bundled.
    /// Never returns an EMPTY array — a backend lesson served with `cards: []` would otherwise
    /// win over the bundled/generated fallback and crash the player on `cards[0]`. Returning nil
    /// here lets the ViewModel's generated-cards fallback take over instead.
    func cards(forLessonTitled title: String) -> [LessonTopicCard]? {
        if let remote = remoteByTitle[title], !remote.isEmpty { return remote }
        if let bundled = bundledByTitle[title], !bundled.isEmpty { return bundled }
        return nil
    }

    func hasContent(forLessonTitled title: String) -> Bool {
        remoteByTitle[title] != nil || bundledByTitle[title] != nil
    }

    // MARK: - Duration estimate

    /// Estimated minutes to complete a lesson, derived from the lesson's actual narration
    /// content instead of a hand-entered number — so the "X min" the UI shows reflects the
    /// real lesson. Returns nil when no content is available for the title.
    func estimatedMinutes(forLessonTitled title: String) -> Int? {
        guard let cards = cards(forLessonTitled: title) else { return nil }
        return Self.estimatedMinutes(for: cards)
    }

    /// Words narrated at ~150 WPM (the ~170 WPM clips, eased for comprehension and pauses)
    /// plus a short per-card transition, rounded up with a 2-minute floor.
    static func estimatedMinutes(for cards: [LessonTopicCard]) -> Int {
        let words = cards.reduce(0) { $0 + wordCount(of: $1) }
        let listeningWPM = 150.0
        let perCardSeconds = 2.0
        let seconds = Double(words) / listeningWPM * 60.0 + Double(cards.count) * perCardSeconds
        return max(2, Int((seconds / 60.0).rounded(.up)))
    }

    private static func wordCount(of card: LessonTopicCard) -> Int {
        let text: String
        if let audio = card.audioText, !audio.isEmpty {
            text = audio
        } else {
            let segments = (card.subtitleSegments ?? []) + (card.contentSegments ?? [])
            let joined = segments.map(\.text).joined(separator: " ")
            text = joined.isEmpty ? (card.completionSubtitle ?? "") : joined
        }
        return text.split { !$0.isLetter && !$0.isNumber }.count
    }

    /// Fetch lesson content + media URLs from the backend once per session.
    ///
    /// Concurrent callers JOIN the in-flight fetch rather than returning early. Setting a
    /// `didPrefetch` flag before the await let a second caller (the Learn screen pre-fetches on
    /// appear; the user opens a lesson a moment later) sail straight through against still-empty
    /// remote maps and get the text-only bundled lesson — no remote audio, no read-along — for the
    /// rest of the session. Deterministic, not a rare race: both callers hop the same actor.
    func prefetch() async {
        await bundledContentLoaded()
        if didPrefetch {
            guard let loadedAt, Date().timeIntervalSince(loadedAt) > Self.maxContentAge else { return }
        }
        if let inFlight = prefetchTask {
            await inFlight.value
            return
        }
        let task = Task {
            await self.loadRemote()
            // Cleared HERE, not after the await below: a joiner that resumed first found the finished
            // request still in the slot, joined it, and its `forceRefresh()` fetched nothing.
            self.prefetchTask = nil
        }
        prefetchTask = task
        await task.value
    }

    /// Re-fetch even though this session already has content.
    ///
    /// Two reasons. **Expiry**: card audio URLs are signed and finite-lived, while `didPrefetch`
    /// never ages out, so a long-lived session would hold expired URLs and fall through to
    /// on-device TTS — the robotic voice — with no way back but a relaunch (`AIVoiceManager`'s
    /// one-shot recovery after a clip fails to load). And **pull to refresh**, on the Wiser tab and
    /// the Journey screen, where `prefetch()` does nothing once it has succeeded.
    ///
    /// The entitlement reason is gone: Journey narration is free on every tier, so the first
    /// fetch is already complete for everybody and there is no locked→unlocked transition to
    /// recover from. `LearnAudioEntitlement` no longer calls this.
    func forceRefresh() async {
        didPrefetch = false
        await prefetch()
    }

    /// Find the current URL for the same Storage object as `stale`, ignoring the query string.
    ///
    /// A re-signed URL has a new `?token=…`, and one the server could not sign has another form of
    /// the path (`LessonClipURL`); the object is the same. So this is how a caller holding a dead URL finds its replacement
    /// without knowing which lesson or card it came from. Returns nil when nothing matches
    /// (the clip was removed, the caller is locked and URLs were stripped, or `stale` isn't a
    /// remote URL at all) and — deliberately — when the path resolves to the SAME string, so a
    /// caller can't burn a retry replaying a URL that just failed.
    func refreshedClipURL(matching stale: String) -> String? {
        LessonClipURL.replacement(for: stale, in: remoteByTitle.values.flatMap { $0.compactMap(\.audioClip) })
    }

    /// The narration to play for a card of an OPEN lesson: the clip and the timings measured on it,
    /// always as a pair.
    ///
    /// An open lesson keeps the cards it opened with. That is right for the words, and wrong for the
    /// sound: one opened a moment before the first fetch landed had no recordings at all, and one
    /// opened after a night in memory held expired URLs on every card. So the sound is looked up when
    /// the card starts, and only from a card of the same lesson that says exactly the same words.
    func narration(forLessonTitled title: String?, card: LessonTopicCard)
        -> (clip: String?, readAlong: [ReadAlongWord]?) {
        let own = (clip: card.audioClip, readAlong: card.readAlongWords)
        guard let title, let text = card.audioText,
              let stored = remoteByTitle[title]?.first(where: {
                  $0.cardType == card.cardType && $0.audioText == text
              }),
              let clip = LessonClipURL.current(stored: stored.audioClip, card: card.audioClip),
              clip == stored.audioClip else { return own }
        return (clip, stored.readAlongWords)
    }

    /// Server-authored lesson catalog, ordered. Empty until a successful fetch, which is the
    /// signal for the journey builder to fall back to the bundled `InvestorJourneyData`.
    private(set) var remoteCatalog: [JourneyCatalogEntry] = []

    /// The lesson catalog to render: the SERVER's when it has one, the compiled set otherwise
    /// (first launch, offline, a failed fetch). ONE implementation for the Learn tab's card and
    /// the full Journey screen: reading the compiled list on one of them left its card stuck on a
    /// lesson the server had retitled. Statuses are placeholders; each caller derives its own.
    func catalogLevels() -> [LevelProgress] {
        let remote = remoteCatalog
        guard !remote.isEmpty else { return InvestorJourneyData.sampleData.levels }

        // The declared level order, not whatever order the server happened to send.
        return JourneyLevel.allCases.compactMap { level -> LevelProgress? in
            let lessons: [Lesson] = remote.filter { $0.level == level }.map { entry in
                Lesson(
                    title: entry.title,
                    description: entry.description,
                    durationMinutes: entry.durationMinutes,
                    status: .notStarted,
                    category: entry.category
                )
            }
            return lessons.isEmpty ? nil : LevelProgress(level: level, lessons: lessons)
        }
    }

    /// Map one API lesson onto a catalog entry. Returns nil only when the level is unusable —
    /// without a level there is no place in the journey to put it.
    private static func catalogEntry(from lesson: JourneyAPILesson) -> JourneyCatalogEntry? {
        guard let level = journeyLevel(from: lesson.level) else { return nil }
        return JourneyCatalogEntry(
            title: lesson.title,
            description: lesson.description ?? "",
            level: level,
            // 0 would render "0 min"; let the caller substitute a content-derived estimate.
            durationMinutes: max(0, lesson.durationMinutes ?? 0),
            category: (lesson.category ?? "").lowercased() == "crypto" ? .crypto : .standard,
            sortOrder: lesson.sortOrder ?? 0
        )
    }

    /// Level, then `sort_order`, then title. A row with no usable level is listed nowhere: it goes last.
    private static func readingOrder(_ lesson: JourneyAPILesson) -> (Int, Int, String) {
        (journeyLevel(from: lesson.level)?.rawValue ?? Int.max, lesson.sortOrder ?? 0, lesson.title)
    }

    private static func journeyLevel(from raw: String?) -> JourneyLevel? {
        switch (raw ?? "").lowercased() {
        case "foundation": return .foundation
        case "analysis": return .analysis
        case "strategies": return .strategies
        case "mastery": return .mastery
        default: return nil
        }
    }

    private func loadRemote() async {
        do {
            let response = try await APIClient.shared.request(
                endpoint: .getJourney,
                responseType: JourneyAPIResponse.self
            )
            // Build into a fresh map and swap: a retry after a partial/failed attempt must not
            // inherit stale lessons from it.
            var loaded: [String: [LessonTopicCard]] = [:]
            var catalog: [JourneyCatalogEntry] = []
            // Read in the order the journey lists them, so a repeated title opens the row it shows.
            let rows = response.lessons.enumerated().sorted { a, b in
                let left = Self.readingOrder(a.element), right = Self.readingOrder(b.element)
                return left == right ? a.offset < b.offset : left < right
            }.map(\.element)
            for lesson in rows {
                // Capture the catalog entry even when the lesson has no usable cards: a row can
                // legitimately be published metadata-first, and the journey should still show it
                // (it falls back to generated cards) rather than silently omitting the lesson.
                if let entry = Self.catalogEntry(from: lesson) { catalog.append(entry) }
                // Skip nil OR empty card lists — an empty remote array must not shadow the
                // bundled/generated fallback (would crash on cards[0] when the lesson opens).
                guard let story = lesson.storyContent, !story.cards.isEmpty else { continue }
                guard loaded[lesson.title] == nil else {
                    print("[JourneyContentStore] two lessons are titled \"\(lesson.title)\"; showing the first")
                    continue
                }
                let held = remoteByTitle[lesson.title]?.compactMap(\.audioClip) ?? []
                loaded[lesson.title] = story.cards.map { card in
                    let same = held.first { LessonClipURL.recording($0) == LessonClipURL.recording(card.audioUrl) }
                    return makeCard(
                        title: lesson.title,
                        type: card.type,
                        headline: card.headline,
                        text: card.text ?? "",
                        audio: LessonClipURL.merged(incoming: card.audioUrl, held: same),
                        image: card.imageUrl,
                        cta: card.cta,
                        readAlong: card.readAlongWords
                    )
                }
            }
            // Ordered the way the journey renders: by level, then the server's sort_order, then
            // title so ties are deterministic across launches (Swift's sort is not stable).
            let ordered = catalog.sorted {
                ($0.level.rawValue, $0.sortOrder, $0.title) < ($1.level.rawValue, $1.sortOrder, $1.title)
            }
            // A repeated title keeps its first row: title is the key for progress AND for the
            // lesson rows' ForEach, and `public.lessons` has no UNIQUE on it.
            var seenTitles: Set<String> = []
            let uniqueCatalog = ordered.filter { seenTitles.insert($0.title).inserted }
            // An EMPTY half (a cold backend cache degraded to `lessons: []`, every lesson dropped
            // on decode) never replaces what is loaded: the rest of the session would lose its
            // narration. A metadata-only response still applies its catalog.
            if !loaded.isEmpty { remoteByTitle = loaded }
            if !uniqueCatalog.isEmpty { remoteCatalog = uniqueCatalog }
            // Latch ONLY on content that actually landed. A successful-but-empty response (cold
            // backend cache degraded to `lessons: []`, every lesson dropped on decode) used to latch
            // the flag anyway and freeze the whole session on text-only bundled lessons with no
            // retry — a durable outage from one unlucky request.
            didPrefetch = !loaded.isEmpty
            if !loaded.isEmpty { loadedAt = Date() }
            if loaded.isEmpty {
                print("[JourneyContentStore] remote returned 0 usable lessons — keeping the content already loaded, will retry on the next prefetch.")
            }
            if !loaded.isEmpty || !uniqueCatalog.isEmpty { revision += 1 }
        } catch {
            // Stay on bundled content; never block the screen on a network hiccup. But surface the
            // failure loudly + legibly: a DECODE failure here is backend↔iOS contract drift that
            // silently hides just-published content, so it must be diagnosable — not a bare swallow.
            let appError = AppError.from(error)
            print("[JourneyContentStore] remote fetch failed [\(appError.title)]: \(appError.message) — raw: \(error). Keeping the content already loaded.")
        }
    }

    // MARK: - Bundled loading

    /// Read and decode `journey_lessons.json`. Detached task only — never the main thread.
    nonisolated private static func decodeBundledFile() -> JourneyBundleFile? {
        #if DEBUG
        dispatchPrecondition(condition: .notOnQueue(.main))
        #endif
        guard let url = Bundle.main.url(forResource: "journey_lessons", withExtension: "json") else {
            print("[JourneyContentStore] journey_lessons.json not found in bundle")
            return nil
        }
        do {
            let data = try Data(contentsOf: url)
            return try JSONDecoder().decode(JourneyBundleFile.self, from: data)
        } catch {
            print("[JourneyContentStore] bundled read/decode failed: \(error)")
            return nil
        }
    }

    /// Map the decoded bundle into cards, on the main actor.
    private func applyBundled(_ file: JourneyBundleFile?) {
        guard let file else { return }
        for lesson in file.lessons {
            let slug = Self.slug(lesson.title)
            bundledByTitle[lesson.title] = lesson.cards.map { card in
                // Offline fallback only, and only for the TITLE card — the completion
                // card no longer carries artwork. No `journey_*` imageset ships today, so the name
                // is used only when it really resolves: without the check every lesson opened
                // offline showed an "Image unavailable" box. Shipping imagesets later lights
                // offline up with no further change. The names use the TITLE-derived slug.
                let name = "journey_\(slug)_title"
                let image = (card.type == "title" && card.hasImage == true
                             && UIImage(named: name) != nil) ? name : nil
                return makeCard(
                    title: lesson.title,
                    type: card.type,
                    headline: card.headline,
                    text: card.text ?? "",
                    audio: card.audioClip,
                    image: image,
                    cta: card.cta,
                    readAlong: card.readAlongWords
                )
            }
        }
    }

    // MARK: - DTO -> LessonTopicCard (shared by both sources)

    private func makeCard(title lessonTitle: String, type: String, headline: String?,
                          text: String, audio: String?, image: String?, cta: String?,
                          readAlong: [ReadAlongWord]? = nil) -> LessonTopicCard {
        // No `?? "journey_<slug>_<type>"` fallback on either corner card. Those asset names
        // have NEVER resolved — there is not one journey_* imageset in Assets.xcassets — so
        // the fallback only ever produced the "Image coming soon" placeholder. Passing nil
        // instead makes LessonTitleCard/LessonCompletionCard skip the slot entirely, which
        // is why removing this also removes the placeholder from every installed build.
        // It additionally takes Self.slug(_:) out of the artwork path for good: that derived
        // slug disagrees with the authored `slug` for 14 of the 27 lessons, and Storage URLs
        // are keyed on the authored one.
        switch type {
        case "title":
            return .titleCard(
                title: headline ?? "",
                subtitle: Self.segments(from: text),
                audioText: Self.spoken(from: text),
                audioClip: audio,
                imageName: image,
                readAlongWords: readAlong
            )
        case "completion":
            // Deliberately no imageName: the closing card carries no artwork by product
            // decision. Pinned by tests/test_journey_art_parity.py.
            return .completionCard(
                title: headline ?? "You're ready.",
                subtitle: Self.spoken(from: text),
                ctaDestination: Self.cta(cta)
            )
        default: // content
            return .contentCard(
                imageName: image,
                content: Self.segments(from: text),
                audioText: Self.spoken(from: text),
                audioClip: audio,
                readAlongWords: readAlong
            )
        }
    }

    // MARK: - Markup helpers

    static func spoken(from markup: String) -> String {
        markup.replacingOccurrences(of: "**", with: "")
    }

    static func segments(from markup: String) -> [HighlightedTextSegment] {
        let parts = markup.components(separatedBy: "**")
        var result: [HighlightedTextSegment] = []
        for (index, part) in parts.enumerated() where !part.isEmpty {
            result.append(HighlightedTextSegment(part, highlighted: index % 2 == 1))
        }
        return result.isEmpty ? [HighlightedTextSegment(spoken(from: markup))] : result
    }

    static func cta(_ key: String?) -> LessonCTADestination {
        switch key {
        case "viewPortfolio": return .viewPortfolio
        case "practiceQuiz": return .practiceQuiz
        default: return .analyzeStock
        }
    }

    static func slug(_ title: String) -> String {
        title.lowercased()
            .replacingOccurrences(of: ".", with: "")
            .replacingOccurrences(of: "/", with: "")
            .components(separatedBy: CharacterSet.alphanumerics.inverted)
            .filter { !$0.isEmpty }
            .joined(separator: "_")
    }
}
