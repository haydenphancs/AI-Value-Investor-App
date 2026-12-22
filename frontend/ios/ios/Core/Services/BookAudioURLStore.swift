//
//  BookAudioURLStore.swift
//  ios
//
//  Where a book's narration URL comes from, now that it is no longer compiled in.
//
//  `BookAudioContent.swift` used to bake the PUBLIC Supabase Storage URL of all ten books
//  into the binary. That made the Pro/Max narration gate cosmetic: one network request, or
//  one `strings` pass over the app, handed anyone all 276 MB. The URLs are now short-lived
//  SIGNED urls minted per request by GET /api/v1/learn/books/audio, so the bucket can go
//  private (migration 128) and the gate becomes real.
//
//  ⚠️ THE REGRESSION THIS TYPE EXISTS TO AVOID.
//  `AudioManager.isMissingNarration` treats a nil/empty `audioUrl` on a `.books` episode as
//  a hard refuse — correct for a locked user, but it means a PAYING user who taps Play
//  before the fetch has landed is told there is no narration. So:
//    • `prefetch()` runs when a Book screen appears, and
//    • every play site `await`s `url(for:)`, which fetches on demand if the memo is cold.
//  The prefetch makes the wait invisible; the await makes it correct.
//
//  Durations and per-core offsets are NOT here — those stay compiled in `BookAudioInfo`,
//  because they render for locked users too.
//

import Foundation
import Combine

@MainActor
final class BookAudioURLStore: ObservableObject {
    static let shared = BookAudioURLStore()

    /// curriculumOrder -> signed URL. Empty until the first successful fetch, and empty by
    /// design for a locked account (the backend answers 200 with no books).
    @Published private(set) var urls: [Int: String] = [:]

    /// What the backend said about this account's plan on the last fetch that ANSWERED (a failed
    /// fetch says nothing about the plan and clears it). The gate itself is
    /// `LearnAudioEntitlement`; this tells a play site that a nil URL is a plan refusal rather
    /// than an outage (`LibraryBook.PlayableAudioFailure.locked`).
    @Published private(set) var audioLocked: Bool = false

    /// Books whose served recording is not the one this build was made for, on the last fetch
    /// that ANSWERED: the server is being updated (a new build before its recordings, or the
    /// other way round). Their URLs are dropped, so a play site would have said "check your
    /// connection" for something no connection fixes (`PlayableAudioFailure.notOnServerYet`).
    @Published private(set) var revisionMismatch: Set<Int> = []

    /// When this store last asked `AppState` to re-read the plan because the server refused
    /// narration to an account the app still holds as paid. Rate-limits that request.
    private var staleTierSignalledAt: Date?
    private static let staleTierSignalInterval: TimeInterval = 5 * 60

    private var inFlight: Task<Void, Never>?
    /// Bumped by `reset()`. A request that outlives the session that sent it must neither write
    /// that session's signed URLs back nor clear the next session's `inFlight`.
    private var epoch = 0
    /// Signatures live 24h server-side and are reused for 6h, so re-fetching more often than
    /// this is pure waste. A failed fetch does NOT set this, so it retries immediately.
    private var lastLoadedAt: Date?
    private static let refreshInterval: TimeInterval = 60 * 60   // 1h

    private init() {}

    /// Fire-and-forget warm-up. Safe to call from `.task` on every Book screen.
    func prefetch() {
        guard LearnAudioEntitlement.shared.isUnlocked else { return }
        guard needsRefresh else { return }
        Task { await load() }
    }

    /// The playable URL for a book, fetching if the memo is cold. `nil` means "don't play":
    /// either this account isn't entitled, or the URL could not be obtained.
    func url(for curriculumOrder: Int) async -> String? {
        guard LearnAudioEntitlement.shared.isUnlocked else { return nil }
        if let cached = urls[curriculumOrder], !needsRefresh { return cached }
        await load()
        return urls[curriculumOrder]
    }

    /// Drop one book's URL after a playback failure so the next attempt re-fetches.
    /// See `AudioManager.handleItemStatusChange`.
    func invalidate(curriculumOrder: Int) {
        urls.removeValue(forKey: curriculumOrder)
        lastLoadedAt = nil
    }

    /// Clear everything on sign-out / downgrade. A signed URL minted for the previous
    /// account must not survive into the next one on the same device.
    func reset() {
        epoch &+= 1
        inFlight?.cancel()
        inFlight = nil
        urls = [:]
        audioLocked = false
        revisionMismatch = []
        lastLoadedAt = nil
        staleTierSignalledAt = nil
    }

    private var needsRefresh: Bool {
        guard let lastLoadedAt else { return true }
        return Date().timeIntervalSince(lastLoadedAt) > Self.refreshInterval
    }

    /// Single-flight: a burst of taps across the library shares one request.
    private func load() async {
        if let inFlight {
            await inFlight.value
            return
        }
        let started = epoch
        let task = Task { await self.fetch(epoch: started) }
        inFlight = task
        await task.value
        if started == epoch { inFlight = nil }
    }

    private func fetch(epoch started: Int) async {
        do {
            let response = try await APIClient.shared.request(
                endpoint: .getBooksAudio,
                responseType: BooksAudioResponse.self
            )
            // Cancellation alone is not enough: a response that had already arrived still lands.
            guard started == epoch else { return }
            var next: [Int: String] = [:]
            var mismatched: Set<Int> = []
            for book in response.books where !book.audioURL.isEmpty {
                // A server older than this build answers with the older recording, whose cores
                // start elsewhere. Refuse it: it would play the wrong core with no error.
                let served = URL(string: book.audioURL)?.lastPathComponent
                if let expected = BookAudioInfo.byOrder[book.curriculumOrder]?.audioFile, served != expected {
                    print("[BookAudioURLStore] book \(book.curriculumOrder): served \(served ?? "nothing"), this build's offsets are for \(expected) — dropped")
                    mismatched.insert(book.curriculumOrder)
                    continue
                }
                next[book.curriculumOrder] = book.audioURL
            }
            revisionMismatch = mismatched
            if !mismatched.isEmpty {
                Analytics.shared.trackBackgroundFailureOnce(op: "book_audio_revision", code: "revision_mismatch")
            }
            audioLocked = response.audioLocked
            if response.audioLocked && LearnAudioEntitlement.shared.isUnlocked {
                signalStaleTier()
            }

            if response.audioLocked {
                // Genuinely not entitled — drop the memo. A signature minted for the previous
                // plan stays valid for hours, and keeping it would let a downgraded account go
                // on streaming.
                urls = [:]
            } else if !next.isEmpty {
                urls = next
            } else if mismatched.isEmpty {
                // (Every book another recording is not "empty": it is reported above as
                // `book_audio_revision`, and what we have is kept the same way. Reported here too,
                // it was mislabelled and used up this op's slot; review 2026-12-22.)
                //
                // Unlocked but empty. `temporarily_unavailable` says the server couldn't sign,
                // and even without it an empty unlocked response is nonsense for a library that
                // always has ten narrated books — so treat it as an outage either way and KEEP
                // what we have. Overwriting here deleted ten working URLs on one hiccup and
                // killed every Play button until the next fetch.
                print("[BookAudioURLStore] unlocked but no URLs returned (temporarily_unavailable: \(response.temporarilyUnavailable)) — keeping \(urls.count) cached")
                Analytics.shared.trackBackgroundFailureOnce(
                    op: "book_audio_urls",
                    code: response.temporarilyUnavailable ? "temporarily_unavailable" : "empty_unlocked")
            }

            // Latch the timestamp ONLY on a response that actually carried URLs. A locked,
            // empty or degraded response must stay re-fetchable, or upgrading mid-session would
            // leave the library silent for an hour with no way to recover but a relaunch.
            lastLoadedAt = next.isEmpty ? nil : Date()
        } catch {
            // Non-fatal and deliberately quiet in the UI — the play site turns a nil URL into
            // the normal "no narration" path. Logged because a failure here looks to the user
            // exactly like a book that was never narrated.
            guard started == epoch else { return }
            let appError = AppError.from(error)
            print("[BookAudioURLStore] fetch failed [\(appError.title)]: \(appError.message) — raw: \(error)")
            if !appError.isExpectedOffline {
                if appError.isReportableBackgroundFailure(raw: error) {
                    Analytics.shared.trackBackgroundFailureOnce(op: "book_audio_urls", code: appError.analyticsCode)
                }
            }
            lastLoadedAt = nil
            // An unanswered fetch says nothing about the plan: an earlier "locked" must not turn
            // this outage into a plan sheet at the play site.
            audioLocked = false
        }
    }

    /// The server refused narration (`audio_locked`) to an account this app still holds as paid:
    /// a plan that ended (expiry, refund, a downgrade elsewhere) since `/users/me` was last read.
    /// Every Listen tap then met a nil URL and said "check your connection" (2026-12-21). Ask
    /// `AppState` to re-read the plan through the one funnel a plan change already uses
    /// (`AppState.configure` observes it and runs `refreshEntitlement()`), at most once per
    /// `staleTierSignalInterval`, so a server that keeps disagreeing cannot loop it.
    private func signalStaleTier() {
        if let last = staleTierSignalledAt, Date().timeIntervalSince(last) < Self.staleTierSignalInterval {
            return
        }
        staleTierSignalledAt = Date()
        print("[BookAudioURLStore] server says narration is locked but the app holds a paid plan — re-reading the plan")
        NotificationCenter.default.post(name: .caydexEntitlementChanged, object: nil)
    }
}

// MARK: - DTO

/// Mirrors `backend/app/schemas/learn_books_audio.py`.
struct BooksAudioResponse: nonisolated Decodable {
    let books: [BookAudioURLDTO]
    let audioLocked: Bool
    let tierRequired: String?
    /// The server has narration but could not sign it right now. Distinct from `audioLocked`
    /// (a plan decision) and from an empty list (which would otherwise be indistinguishable).
    let temporarilyUnavailable: Bool

    enum CodingKeys: String, CodingKey {
        case books
        case audioLocked = "audio_locked"
        case tierRequired = "tier_required"
        case temporarilyUnavailable = "temporarily_unavailable"
    }

    nonisolated init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        // Every field defaulted: this response is pure enhancement, and a decode failure here
        // would silence narration for a paying user over a field they don't need.
        //
        // `books` decodes ELEMENT-WISE so one malformed row cannot empty the whole array —
        // decoding `[BookAudioURLDTO]` wholesale would throw on the first bad element and the
        // `?? []` would then discard all ten.
        let rows = (try? c.decode([FailableBook].self, forKey: .books)) ?? []
        books = rows.compactMap(\.value)
        audioLocked = (try? c.decode(Bool.self, forKey: .audioLocked)) ?? false
        tierRequired = try? c.decodeIfPresent(String.self, forKey: .tierRequired)
        temporarilyUnavailable = (try? c.decode(Bool.self, forKey: .temporarilyUnavailable)) ?? false
    }

    /// Per-element tolerance: a row that fails to decode becomes nil instead of throwing.
    nonisolated private struct FailableBook: Decodable {
        let value: BookAudioURLDTO?
        init(from decoder: Decoder) throws {
            value = try? BookAudioURLDTO(from: decoder)
        }
    }
}

struct BookAudioURLDTO: nonisolated Decodable {
    let curriculumOrder: Int
    let audioURL: String

    enum CodingKeys: String, CodingKey {
        case curriculumOrder = "curriculum_order"
        case audioURL = "audio_url"
    }
}
