//
//  AudioManager.swift
//  ios
//
//  Central state management for the Global Audio Player
//  Injected environment-wide to enable playback control from anywhere in the app
//

import Foundation
import SwiftUI
import Combine
import AVFoundation
import MediaPlayer
import UIKit

// MARK: - Audio Manager
@MainActor
final class AudioManager: ObservableObject {
    // MARK: - Singleton (for environment injection)
    static let shared = AudioManager()

    // MARK: - Published State
    @Published private(set) var currentEpisode: AudioEpisode?
    @Published private(set) var playbackState: PlaybackState = .idle
    @Published private(set) var currentTime: TimeInterval = 0
    @Published private(set) var duration: TimeInterval = 0
    // Initial speed from the user's saved default (Settings → Playback); 0.0 when
    // unset falls back to .normal.
    //
    // `private(set)` so there are exactly two writers, and they mean different things:
    // `setPlaybackSpeedFromUser(_:)` is a person CHOOSING a speed (persisted + synced), and
    // `adoptStoredPlaybackSpeed()` is the live value catching up with the store (a hydrate, a
    // session end, the Settings row) and must never write or push. A view assigning the
    // property directly would be neither, which is how the player's choice used to revert.
    @Published private(set) var playbackSpeed: PlaybackSpeed =
        PlaybackSpeed(rawValue: UserDefaults.standard.double(forKey: "playback_speed")) ?? .normal
    @Published var sleepTimer: SleepTimerOption = .off
    @Published private(set) var sleepTimerRemaining: TimeInterval = 0

    // Queue management
    @Published private(set) var queue: [AudioQueueItem] = []
    @Published private(set) var playbackHistory: [AudioEpisode] = []

    // Playback completion publisher - fires when current episode finishes naturally
    let playbackDidComplete = PassthroughSubject<AudioEpisode, Never>()

    // MARK: - Journey lesson hand-off (Lock Screen / headphone controls)

    /// A play / pause press on the Lock Screen, in Control Center or on the headphones.
    enum RemoteTransport { case play, pause, toggle }

    /// Presses that arrive while an Investor Journey lesson is on screen. The LESSON VIEW handles
    /// them: its pause is sticky view state and an auto-advance may be armed, so neither engine can
    /// answer on its own. This class owns the only `MPRemoteCommandCenter` targets in the app, so
    /// without the hand-off a press meant for the lesson resumed a paused book over it.
    let lessonTransport = PassthroughSubject<RemoteTransport, Never>()

    /// A Play was refused because the episode has no narration URL. The open article reloads itself,
    /// so the next tap works.
    let narrationWasMissing = PassthroughSubject<AudioEpisode, Never>()

    /// The lesson on screen, if any. While it is set the system controls belong to it.
    private struct LessonNowPlaying: Equatable {
        let id: UUID
        var title: String
        var isPlaying: Bool
    }
    private var lessonNowPlaying: LessonNowPlaying?

    // UI State
    @Published var isMiniPlayerExpanded: Bool = false
    @Published var showFullScreenPlayer: Bool = false
    /// True while the screen on top hosts its own player beside its Ask Cay AI bar
    /// (`ChatBarAudioControl`) or in the chat's top bar, so the root's floating mini player stands
    /// down instead of landing on that bar.
    @Published private(set) var isCompactMode: Bool = false

    /// True once the CURRENT episode has actually been started by the user (play / resume), false
    /// while it is merely PREPARED by `load(_:)`.
    ///
    /// The distinction exists because `load(_:)` parks `playbackState` at `.paused` so resume is
    /// instant — indistinguishable, to every player-visibility gate, from "the user paused it".
    /// Without this the player appears unbidden; see `hasActiveEpisode`. Reset by `load(_:)` (new
    /// episode, not yet started) and `stop()` (episode cleared); deliberately NOT reset by
    /// `pause()` / `pauseForExternalAudio()`, where the player must stay on screen to resume from.
    @Published private(set) var hasStartedPlayback: Bool = false

    // Compact-mode is requested by several independent drivers (each asset screen's and the
    // report's lifetime, the AI chat cover's). Track them as a reason set keyed by a stable
    // per-screen token so they can't stomp each other and so duplicate appear/disappear are
    // idempotent. `isCompactMode` is true while ANY reason is active.
    private var compactReasons: Set<String> = []

    /// The screens now showing whose only player control is too small for text (the square beside an
    /// Ask Cay AI bar, the chat pill), by their `GlobalAudioOverlay` token. NOT the same as compact
    /// mode: the book and article screens have the square and hold no compact reason, because no
    /// root player can land on them. Read by `surfacePlaybackFailure`.
    private var smallControlScreens: Set<String> = []

    // MARK: - Computed Properties
    var isPlaying: Bool {
        playbackState == .playing
    }

    /// True while a started clip is fetching or has stalled. `isPlaying` stays false on purpose
    /// then (the system scrubber must not run ahead of a frozen playhead).
    var isBuffering: Bool {
        playbackState == .loading
    }

    /// What a play/pause button should DRAW: the pause glyph whenever a tap would pause.
    /// `togglePlayPause()` pauses a buffering clip, so a button keyed on `isPlaying` alone showed
    /// "play" there and the tap did the opposite of its picture.
    var showsPauseControl: Bool {
        isPlaying || isBuffering
    }

    /// What VoiceOver says on a play/pause button, matching `showsPauseControl` and the retry glyph.
    var transportLabel: String {
        if playbackErrorMessage != nil { return "Playback failed. Try again" }
        return showsPauseControl ? "Pause narration" : "Play narration"
    }

    /// True while WE hold the shared `.playback` session — including states where `isPlaying`
    /// deliberately reports false: `.loading` (a freshly started remote clip still buffering)
    /// and `.paused` (which holds the session on purpose so resume is instant).
    ///
    /// `AIVoiceManager`'s deferred teardown must test THIS, not `isPlaying`: a Journey lesson
    /// closing 1.2s before a Money Moves clip finishes buffering would otherwise deactivate the
    /// session out from under it, killing audio that had already started.
    var ownsAudioSession: Bool { isSessionActive }

    /// Drives whether `GlobalAudioOverlay` mounts the mini/compact player at all.
    ///
    /// `.error` is deliberately treated as active even though `PlaybackState.isActive` excludes it:
    /// a 404 / expired Storage URL used to unmount the whole player, so the audio appeared to simply
    /// VANISH mid-tap and the retry affordance (the play button → `togglePlayPause` → `.error` case)
    /// became unreachable. Keeping the episode mounted is what makes that retry reachable.
    ///
    /// It ALSO requires `hasStartedPlayback`, because `load(_:)` prepares an episode without playing
    /// it and parks the state at `.paused` — which `PlaybackState.isActive` reports as active. The
    /// book reader loads the narration on `.onAppear` purely so the play button is instant, so
    /// merely OPENING a chapter and closing it again used to leave the mini player sitting on the
    /// book screen (and every other surface) for audio the user never started.
    var hasActiveEpisode: Bool {
        currentEpisode != nil && hasStartedPlayback && (playbackState.isActive || isPlaybackErrored)
    }

    /// The user-facing failure message while the current episode is in `.error`, for any surface that
    /// wants to explain the stalled player rather than silently showing a dead play button.
    var playbackErrorMessage: String? {
        if case .error(let message) = playbackState { return message }
        return nil
    }

    /// 0...1, clamped. `duration` starts as the episode's ESTIMATE and is only replaced once the
    /// player reports the real length, so a playhead can briefly run past it — unclamped, the mini
    /// player's fill and the full-screen slider then drew past the end of their tracks.
    var progress: Double {
        guard duration > 0 else { return 0 }
        return min(max(currentTime / duration, 0), 1)
    }

    var remainingTime: TimeInterval {
        max(0, duration - currentTime)
    }

    var formattedCurrentTime: String {
        AudioClock.label(currentTime)
    }

    /// The whole seconds the remaining labels show: whole total minus whole elapsed
    /// (`AudioClock.remainingSeconds`). `remainingTime` stays the exact Double the sleep timer
    /// reads; only the LABELS round. Truncating the two labels separately made elapsed +
    /// remaining one second short of the book's length half the time ("0:10" + "-23:17" under a
    /// "Listen Now 23:28", 2026-12-21).
    var displayRemainingSeconds: Int {
        AudioClock.remainingSeconds(duration: duration, currentTime: currentTime)
    }

    var formattedRemainingTime: String {
        "-" + AudioClock.label(seconds: displayRemainingSeconds)
    }

    /// The same value unsigned, for the mini player's "M:SS Remaining...".
    var formattedRemainingClock: String {
        AudioClock.label(seconds: displayRemainingSeconds)
    }

    var formattedDuration: String {
        AudioClock.label(duration)
    }

    // MARK: - Private Properties
    private var playbackTimer: Timer?          // drives the simulated fallback (URL-less episodes)
    private var sleepTimerInstance: Timer?
    private var cancellables = Set<AnyCancellable>()

    // Real playback — used when an episode carries an audioUrl. URL-less episodes
    // (e.g. Books / Daily Brief without narration) keep the simulated timer path below.
    private var player: AVPlayer?
    private var timeObserver: Any?
    private var endObserver: NSObjectProtocol?
    // Detect a failed load (404 / expired / malformed Storage object / bad URL) so the player
    // surfaces .error instead of sitting in a false "playing" state with silence forever.
    private var statusObserver: NSKeyValueObservation?
    private var failedToEndObserver: NSObjectProtocol?
    /// One-shot budget for the signed-URL refresh retry in `handlePlaybackFailure`.
    ///
    /// ⚠️ NEVER reset it in `preparePlayer` or `begin`: the automatic retry goes through both, so
    /// clearing it there would let a genuinely dead URL retry forever. It is reset only
    ///   • on `.readyToPlay` — something actually played, so a later expiry earns a fresh try
    ///   • when a DIFFERENT episode starts — a new book gets its own budget. The retry keeps
    ///     the same `episode.id`, so this check deliberately does not fire for it.
    ///   • in `resume()` from `.error` — a person asked again. Without it, one refresh that failed
    ///     offline left the retry button replaying the same expired URL for good.
    ///   • when the refresh finished after the listener had already paused — nothing was replayed.
    private var didRetryAfterURLRefresh = false
    /// One rebuild per media-server restart (`handlePlaybackFailure`); a working item resets it.
    private var didRebuildAfterMediaReset = false
    /// The episode a signed-URL refresh is in flight for, while there is no player to resume.
    private var refreshingEpisodeID: String?

    /// Bumped by everything a person (or the system on their behalf) does to playback: load, play,
    /// resume, pause, stop, and a Journey lesson taking over. Async work that may START or fail
    /// audio later captures it and bails if it moved. Without it, the signed-URL retry brought back
    /// a book its listener had closed, restarted one they had paused, or replaced (or failed) the
    /// episode they had switched to. Same idea as `AIVoiceManager.playbackGeneration`.
    private(set) var playbackGeneration: UInt64 = 0

    /// The end of the current item was reached by a long drag, not by listening. Such an end still
    /// advances the queue, but must not mark the article or the book's last core complete.
    private(set) var endReachedBySeek = false
    /// `nonisolated`: `usableResumePoint` reads it too.
    nonisolated private static let endSeekWindow: TimeInterval = 1
    private static let endSeekMinimumJump: TimeInterval = 30
    // A mid-stream STALL (Airplane Mode, dead Wi-Fi) never fails the item — AVPlayer just stops
    // advancing while the requested rate stands. Observed so the UI/Lock Screen don't keep claiming
    // playback against a frozen playhead.
    private var timeControlObserver: NSKeyValueObservation?

    // MARK: - On-device audio mirroring (egress)

    /// Cadence of the periodic time observer, in MEDIA seconds. Shared with `listenedSeconds`,
    /// which accumulates it — keep them together or the warm threshold silently drifts.
    private static let timeObserverInterval: TimeInterval = 0.5
    /// Below this, mirror on the first tick. At ~103 kbps mono, ten minutes is ~8 MB, so the
    /// duplicated fetch costs less than a single replay would. Books (23-58 min) sit above it.
    private static let warmImmediatelyMaxDuration: TimeInterval = 600
    /// Content listened to before mirroring a LONG asset — the intent signal.
    private static let warmAfterListenedSeconds: TimeInterval = 45
    /// Remote URL of the streaming item, until it is either mirrored or torn down. Nil whenever
    /// the current item is already cache-backed (nothing left to fetch).
    private var pendingWarmURL: URL?
    /// Content played on the current item, accumulated from the periodic observer.
    private var listenedSeconds: TimeInterval = 0

    // Audio session configuration
    private let audioSession = AVAudioSession.sharedInstance()
    // Whether WE currently hold the (non-mixable) shared session. Tracked so activation is taken
    // lazily — at first real playback — and released with `.notifyOthersOnDeactivation` afterwards.
    private var isSessionActive = false

    // Rendered gradient artwork per episode, for the system Now Playing (Dynamic Island / Lock
    // Screen / Control Center). Cached so it's built once per episode.
    private var artworkCache: [String: MPMediaItemArtwork] = [:]

    // Whether playback was active when a system interruption (call / Siri) began — so .ended only
    // resumes audio the user was actually playing, not something they'd paused or a finished episode.
    private var wasPlayingBeforeInterruption = false

    // The in-flight seek target (real-player only). While set, the periodic observer ignores stale
    // pre-seek ticks so the scrubber doesn't flick backward after a scrub. Cleared on seek completion.
    private var pendingSeekTarget: TimeInterval?
    /// Names the newest seek: only ITS completion may clear `pendingSeekTarget`. Matching the
    /// target instead let an outgoing player's late completion clear the guard of the NEW player
    /// that the move onto the copy on the phone seeks to the same second, and that player's first
    /// tick then published 0:00, which counted every earlier core as heard (review 2026-12-22).
    private var seekToken: UInt64 = 0

    /// Bumped on every playhead move the listener did NOT listen through — a scrub, a ±15s skip,
    /// or the jump `play(_:startAt:)` makes to a core's start.
    ///
    /// `BookProgressStore.markListenedThrough` auto-completes cores the playhead crosses, and it
    /// has to tell "played through this boundary" from "jumped over it". It used to infer that
    /// from the SIZE of the step (`to - from < 2.0`), which silently mis-classified a long but
    /// perfectly real advance — the periodic observer coalesces ticks when the app is backgrounded
    /// or recovering from a stall — so those cores were never marked and a fully-listened book
    /// showed "mastered" with holes. An explicit signal can't be fooled by tick timing.
    private(set) var seekEpoch: UInt64 = 0

    // MARK: - Resume points

    /// Where each book and article narration was left (Books deep check, 2026-12-21).
    ///
    /// Only the LOADED episode used to keep its place, and only in memory: playing anything else,
    /// or the app being closed, sent "Continue Core N" back to the start of the core (up to six
    /// minutes heard again) and an article back to 0:00. Keyed by what survives a relaunch, never
    /// `episode.id` (a book's is `book-<UUID>`, new on every launch): a book's curriculum order AND
    /// this build's recording of it (`BookAudioInfo.audioFile`, which names its revision), an
    /// article's slug. Listening data with no user id in it:
    /// `AppState.discardDataForEndedSession()` clears it (auth.md §7).
    ///
    /// Seconds into one recording are other words in the next (the last book revision moved core
    /// starts by up to 58 s), so a place is used only in the recording it was saved in (review
    /// 2026-12-22). A book's file says which; its length cannot (book 8 kept 1286 s across that
    /// revision while its cores moved 8 s), and a place under a book's old file simply ages out.
    /// Stored as `[key: [seconds, length, savedAt]]`: `length` (`AudioEpisode.duration`, the
    /// article's served length) is what tells a re-narrated article. Readers take a point only
    /// where it agrees with what the screen promises: the book row and the core reader only inside
    /// the core they name.
    static let resumePointsKey = "audio.resumePoints"
    /// Old entries go first; a phone holds ten books and a few dozen articles.
    private static let resumePointsLimit = 40
    /// A playing narration writes its place down this often (in playhead seconds), so an app
    /// killed mid-listen loses at most this much.
    private static let resumeSaveInterval: TimeInterval = 15
    private var resumePoints: [String: [Double]] =
        (UserDefaults.standard.dictionary(forKey: AudioManager.resumePointsKey) as? [String: [Double]]) ?? [:]
    /// The playhead at the last save, for the 15 s cadence.
    private var lastResumeSaveAt: TimeInterval?
    /// The episode that just played to its end. Its place was forgotten there, and nothing may
    /// write it back before it plays again (autoplay starts the next one with the old playhead,
    /// a tick short of the end, still showing).
    private var finishedEpisodeID: String?

    /// The stable key a narration's place is kept under, or nil for audio that keeps none.
    static func resumeKey(for episode: AudioEpisode) -> String? {
        if let order = episode.bookCurriculumOrder {
            return "book:\(order):\(BookAudioInfo.byOrder[order]?.audioFile ?? "")"
        }
        if episode.category == .moneyMoves, !episode.sourceId.isEmpty { return "article:\(episode.sourceId)" }
        return nil
    }

    /// Where this narration was left: the live playhead when it is the one loaded and started,
    /// else the saved place. Nil at the very start or end, and for audio that keeps none.
    func savedResumePoint(for episode: AudioEpisode) -> TimeInterval? {
        guard let key = Self.resumeKey(for: episode) else { return nil }
        if let current = currentEpisode, Self.resumeKey(for: current) == key, hasStartedPlayback {
            return Self.usableResumePoint(currentTime, duration: duration)
        }
        guard let entry = resumePoints[key], entry.count == 3,
              abs(entry[1] - episode.duration) < 0.5 else { return nil }
        return Self.usableResumePoint(entry[0], duration: episode.duration)
    }

    /// A place worth going back to: past the first second, and before the drag-to-end window
    /// (`endSeekWindow`). A place inside that window came from a drag, and the replay of its last
    /// moments would mark the article or the book's last core complete (review 2026-12-22).
    nonisolated private static func usableResumePoint(_ t: TimeInterval, duration: TimeInterval) -> TimeInterval? {
        guard t.isFinite, t >= 1 else { return nil }
        if duration > 0, t >= duration - endSeekWindow { return nil }
        return t
    }

    /// Write down where the CURRENT narration is, once the listener has started it. At the very
    /// start or end the saved place is dropped instead (a restart or a finish replaces it).
    func saveResumePoint() {
        guard let episode = currentEpisode, hasStartedPlayback,
              episode.id != finishedEpisodeID,
              let key = Self.resumeKey(for: episode), currentTime.isFinite else { return }
        lastResumeSaveAt = currentTime
        if let t = Self.usableResumePoint(currentTime, duration: duration) {
            resumePoints[key] = [t, episode.duration, Date().timeIntervalSince1970]
            if resumePoints.count > Self.resumePointsLimit {
                let oldest = resumePoints.sorted { ($0.value.last ?? 0) < ($1.value.last ?? 0) }
                    .prefix(resumePoints.count - Self.resumePointsLimit).map(\.key)
                for stale in oldest { resumePoints[stale] = nil }
            }
        } else {
            guard resumePoints[key] != nil else { return }
            resumePoints[key] = nil
        }
        UserDefaults.standard.set(resumePoints, forKey: Self.resumePointsKey)
    }

    /// The narration was heard to its end: nothing to resume.
    private func forgetResumePoint(for episode: AudioEpisode) {
        finishedEpisodeID = episode.id
        guard let key = Self.resumeKey(for: episode), resumePoints[key] != nil else { return }
        resumePoints[key] = nil
        UserDefaults.standard.set(resumePoints, forKey: Self.resumePointsKey)
    }

    /// Session end: another account must not resume this one's books (auth.md §7).
    func clearResumePointsForEndedSession() {
        resumePoints = [:]
        lastResumeSaveAt = nil
        UserDefaults.standard.removeObject(forKey: Self.resumePointsKey)
    }

    // MARK: - Initialization
    private init() {
        configureAudioSession()
        setupObservers()
        setupRemoteCommands()
        setupAudioSessionInterruptionObservers()
    }

    // MARK: - Audio Session Setup

    /// Declare HOW we'd play, without taking the session. `RootContainerView` holds this singleton,
    /// so init runs the moment the app launches — activating here stopped the user's Spotify /
    /// Podcasts before they had tapped anything. Category is non-disruptive; the disruptive part
    /// (`setActive(true)`) is deferred to `activateAudioSession()`.
    ///
    /// Not cheap, though, and so not on the main thread: `setCategory` is a synchronous XPC to the
    /// audio server, and this init runs from `RootContainerView`'s `@StateObject` while the tabs
    /// mount at cold launch, in front of Home's first content frame (Sentry CAYDEX-APPLE-IOS-S
    /// follow-up, 2026-11-01). Nothing waits for it: `activateAudioSession()` re-asserts the same
    /// category before any real playback, so a tap that beats this write is unaffected.
    private func configureAudioSession() {
        Task.detached(priority: .utility) {
            Self.setPlaybackCategory()
        }
    }

    /// Declares the shared category + mode. Detached task only (see `configureAudioSession()`).
    nonisolated private static func setPlaybackCategory() {
        do {
            try AVAudioSession.sharedInstance().setCategory(.playback, mode: .spokenAudio, options: [.allowBluetoothA2DP, .allowAirPlay])
        } catch {
            print("[AudioManager] audio session category setup failed: \(error)")
        }
    }

    /// Take the shared session — called only when REAL audio is about to start (a prepared AVPlayer).
    /// The URL-less simulated path makes no sound, so it must never evict another app's audio.
    /// Re-asserts category+mode because `AIVoiceManager` drives Journey narration on the same shared
    /// session; whichever engine speaks last would otherwise leave its own mode in place.
    private func activateAudioSession() {
        // Reverse of `AIVoiceManager.pauseForExternalAudio`: silence Journey narration before we
        // take the shared session. This lives HERE, not at the call sites, because it was
        // previously done only in `play(_:startAt:)` (the book path) — so a Money Moves "Listen"
        // (`play(_:)`) or the mini-player's play button (`resume()`) started ON TOP of a lesson
        // that was still speaking, and the user heard two voices at once. Every path that takes
        // the session now yields it first; the two managers own separate AVPlayers, so nothing
        // else stops the other one.
        AIVoiceManager.shared.stop()
        do {
            try audioSession.setCategory(.playback, mode: .spokenAudio, options: [.allowBluetoothA2DP, .allowAirPlay])
            try audioSession.setActive(true)
            isSessionActive = true
        } catch {
            print("[AudioManager] audio session activation failed: \(error)")
        }
    }

    /// Release the session so whatever was playing before us (Spotify, Podcasts) can resume.
    /// Deliberately NOT called from `pause()`: a paused episode keeps its Lock Screen / Dynamic
    /// Island transport, and the user is one tap away from resuming.
    private func deactivateAudioSession() {
        guard isSessionActive else { return }
        // AIVoiceManager narrates Investor Journey on this SAME session. If it took over (it calls
        // pauseForExternalAudio on us first), releasing the session here would cut ITS audio off —
        // so treat that as a handover: we no longer own the session, but it stays active.
        guard !AIVoiceManager.shared.isPlaying else {
            isSessionActive = false
            return
        }
        do {
            try audioSession.setActive(false, options: [.notifyOthersOnDeactivation])
            isSessionActive = false
        } catch {
            print("[AudioManager] audio session deactivation failed: \(error)")
        }
    }

    /// Keep playback state + Now Playing correct across system interruptions (calls / Siri) and audio
    /// route changes (e.g. unplugging headphones) — expected of any background-audio app. Observers
    /// live for the app lifetime (this is a singleton), so they're never removed.
    private func setupAudioSessionInterruptionObservers() {
        let nc = NotificationCenter.default
        nc.addObserver(forName: AVAudioSession.interruptionNotification, object: audioSession, queue: .main) { [weak self] note in
            guard let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
                  let type = AVAudioSession.InterruptionType(rawValue: raw) else { return }
            let optionRaw = (note.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt) ?? 0
            let shouldResume = AVAudioSession.InterruptionOptions(rawValue: optionRaw).contains(.shouldResume)
            Task { @MainActor [weak self] in self?.handleInterruption(type: type, shouldResume: shouldResume) }
        }
        nc.addObserver(forName: AVAudioSession.routeChangeNotification, object: audioSession, queue: .main) { [weak self] note in
            guard let raw = note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt,
                  let reason = AVAudioSession.RouteChangeReason(rawValue: raw) else { return }
            Task { @MainActor [weak self] in self?.handleRouteChange(reason: reason) }
        }
        // The system's media server restarted: every player and the session's settings are gone.
        nc.addObserver(forName: AVAudioSession.mediaServicesWereResetNotification, object: audioSession, queue: .main) { [weak self] _ in
            Task { @MainActor [weak self] in self?.rebuildAfterMediaServicesReset() }
        }
    }

    /// Rebuild the player at the playhead after a media-server restart (rare: the server crashed),
    /// PAUSED. Nothing is wrong with the file or the URL, so the copy on the phone is never deleted
    /// for it and the one URL refresh is not spent. Never started again by itself: the route may
    /// have fallen back to the speaker with the restart, and audio the listener did not ask for
    /// must not come out of it (the reason a lost headphone pauses, too). Play carries on.
    private func rebuildAfterMediaServicesReset() {
        guard player != nil, let episode = currentEpisode,
              let urlString = episode.audioUrl, let url = URL(string: urlString) else { return }
        let wasActive = isPlaying || isBuffering
        let at = currentTime
        print("[AudioManager] media services were reset — rebuilding the player paused (episode: \(episode.id), at: \(at), was active: \(wasActive))")
        // The session went with the server; `activateAudioSession` re-takes it (and its category).
        isSessionActive = false
        wasPlayingBeforeInterruption = false
        preparePlayer(url: url)
        seekPreparedPlayer(to: at, countsAsJump: false)
        if wasActive { pauseEngine() }
    }

    /// Move a STREAMING player onto the copy that has landed on the phone since, at the same
    /// playhead. The rest of the listen then costs no data, its seeks are instant, and a lost
    /// connection no longer stops it (2026-12-21: once a warm landed, the stream used to run to the
    /// end of the book). Called only where audio is already stopped (Play after a pause, a stall),
    /// never mid-sentence. Not a jump: listening credit and the reader's follow carry on. Returns
    /// whether it swapped; the caller starts the new player.
    private func swapToLocalCopyIfLanded() -> Bool {
        guard let player, let episode = currentEpisode,
              let streaming = (player.currentItem?.asset as? AVURLAsset)?.url, !streaming.isFileURL,
              let urlString = episode.audioUrl, let url = URL(string: urlString),
              LearnAudioCache.shared.cachedFile(for: url) != nil else { return false }
        let at = currentTime
        print("[AudioManager] the copy on the phone landed — moving off the stream (episode: \(episode.id), at: \(at))")
        preparePlayer(url: url)
        seekPreparedPlayer(to: at, countsAsJump: false)
        return true
    }

    private func handleInterruption(type: AVAudioSession.InterruptionType, shouldResume: Bool) {
        switch type {
        case .began:
            // Remember whether we were actually playing, THEN reflect the system pause.
            // `.loading` counts: a clip that is buffering is a clip the listener asked for, and
            // ignoring it left the player stuck in `.loading` after the call.
            // `pauseEngine()`, not `pause()`: the user-facing one clears the latch just set.
            let wasActive = isPlaying || isBuffering
            wasPlayingBeforeInterruption = wasActive
            if wasActive { pauseEngine() }
        case .ended:
            // Resume only if the system permits AND we were playing when it began — `.shouldResume`
            // alone means "you MAY resume", not "you were playing" (a user-paused or finished
            // episode would otherwise auto-start after a call).
            if shouldResume, wasPlayingBeforeInterruption, currentEpisode != nil {
                // The interruption deactivated the session out from under us; resume() re-takes it.
                isSessionActive = false
                resume()
            }
            wasPlayingBeforeInterruption = false
        @unknown default:
            break
        }
    }

    private func handleRouteChange(reason: AVAudioSession.RouteChangeReason) {
        // Headphones / Bluetooth disconnected → pause, like Music / Podcasts / Spotify.
        // Buffering too, or the clip starts out of the speaker once the buffer fills.
        if reason == .oldDeviceUnavailable, isPlaying || isBuffering {
            pause()
        }
    }

    private func setupObservers() {
        // Observe playback speed changes
        $playbackSpeed
            .sink { [weak self] speed in
                // Apply the rate ONLY. Persisting lives in `setPlaybackSpeedFromUser(_:)`.
                //
                // This sink used to write "playback_speed" on EVERY emission, which was wrong
                // twice over. It never PUSHED, so a speed picked in the player stayed
                // local-only and the next cold launch's hydrate (every cold launch hydrates)
                // overwrote it with the server's older value — the "it turns on again"
                // complaint, for audio speed. And a `@Published` sink fires once on subscribe
                // and again after a hydrate or a session-end reset, so it wrote the DEFAULT
                // 1.0 into a synced key nobody had chosen: "never chose" became "chose 1x",
                // which then diffs as dirty against an empty `lastServerBlob` and can be
                // replayed over the next account's real speed.
                self?.updatePlaybackSpeed(speed)
            }
            .store(in: &cancellables)

        // ...and the other direction. This is a process-lifetime singleton, so a hydrate or a
        // session end writing "playback_speed" in UserDefaults never reached the LIVE value:
        // user B inherited user A's speed in the player for the whole process.
        NotificationCenter.default.publisher(for: .caydexSettingsHydrated)
            .receive(on: DispatchQueue.main)
            .sink { [weak self] _ in self?.adoptStoredPlaybackSpeed() }
            .store(in: &cancellables)

        // The place of a narration that is playing when the app leaves the screen: iOS may end the
        // process from the background without another word. NO `.receive(on:)`: UIKit posts both on
        // the main thread, and a re-dispatch never runs for willTerminate, whose process exits
        // first (review 2026-12-22).
        NotificationCenter.default.publisher(for: UIApplication.didEnterBackgroundNotification)
            .merge(with: NotificationCenter.default.publisher(for: UIApplication.willTerminateNotification))
            .sink { [weak self] _ in self?.saveResumePoint() }
            .store(in: &cancellables)

        // Observe sleep timer changes
        $sleepTimer
            .sink { [weak self] option in
                self?.configureSleepTimer(option)
            }
            .store(in: &cancellables)

        // Mirror playback state + speed into the system Now Playing (Dynamic Island / Lock Screen).
        // `.receive(on:)` defers delivery until AFTER the @Published property has settled, so the
        // handler reads the current value (publishers fire in willSet, before the property updates).
        $playbackState
            .receive(on: DispatchQueue.main)
            .sink { [weak self] _ in self?.updateNowPlayingInfo() }
            .store(in: &cancellables)
        $playbackSpeed
            .receive(on: DispatchQueue.main)
            .sink { [weak self] _ in self?.updateNowPlayingInfo() }
            .store(in: &cancellables)
    }

    // MARK: - System Now Playing (Dynamic Island / Lock Screen / Control Center)

    /// Wire the Control Center / Lock Screen / Dynamic Island / headphone transport buttons to our
    /// playback. Remote command handlers are delivered on the main thread; we hop to the main actor
    /// defensively and return `.success` immediately.
    private func setupRemoteCommands() {
        let center = MPRemoteCommandCenter.shared()

        center.playCommand.addTarget { [weak self] _ in
            Task { @MainActor [weak self] in self?.handleRemoteTransport(.play) }
            return .success
        }
        center.pauseCommand.addTarget { [weak self] _ in
            Task { @MainActor [weak self] in self?.handleRemoteTransport(.pause) }
            return .success
        }
        center.togglePlayPauseCommand.addTarget { [weak self] _ in
            Task { @MainActor [weak self] in self?.handleRemoteTransport(.toggle) }
            return .success
        }
        center.skipForwardCommand.preferredIntervals = [15]
        center.skipForwardCommand.addTarget { [weak self] _ in
            Task { @MainActor [weak self] in self?.handleRemoteSeek { $0.skipForward() } }
            return .success
        }
        center.skipBackwardCommand.preferredIntervals = [15]
        center.skipBackwardCommand.addTarget { [weak self] _ in
            Task { @MainActor [weak self] in self?.handleRemoteSeek { $0.skipBackward() } }
            return .success
        }
        center.changePlaybackPositionCommand.addTarget { [weak self] event in
            guard let positionEvent = event as? MPChangePlaybackPositionCommandEvent else { return .commandFailed }
            let time = positionEvent.positionTime
            Task { @MainActor [weak self] in self?.handleRemoteSeek { $0.seek(to: time) } }
            return .success
        }
        // We expose 15s skip, not track-to-track.
        center.nextTrackCommand.isEnabled = false
        center.previousTrackCommand.isEnabled = false
    }

    /// Whether the system controls belong to the lesson on screen. Not while this engine is the one
    /// making sound (it took the session back, so the press is about what is audible).
    private var lessonOwnsRemote: Bool {
        lessonNowPlaying != nil && !isPlaying && !isBuffering
    }

    private func handleRemoteTransport(_ command: RemoteTransport) {
        if lessonOwnsRemote {
            lessonTransport.send(command)
            return
        }
        switch command {
        case .play: resume()
        case .pause: pause()
        case .toggle: togglePlayPause()
        }
    }

    /// Skip and scrub have no meaning inside a lesson, and must not move a paused book behind it.
    private func handleRemoteSeek(_ action: (AudioManager) -> Void) {
        guard !lessonOwnsRemote, currentEpisode != nil else { return }
        action(self)
    }

    /// A Journey lesson came on screen, or its narration started / stopped.
    func lessonNarrationChanged(id: UUID, title: String, isPlaying: Bool) {
        let next = LessonNowPlaying(id: id, title: title, isPlaying: isPlaying)
        guard next != lessonNowPlaying else { return }
        lessonNowPlaying = next
        updateNowPlayingInfo()
    }

    /// The lesson left the screen: hand the system controls back to the book or article, if any.
    /// Keyed by id so a late call from an old lesson cannot end a newer one.
    func lessonNarrationEnded(id: UUID) {
        guard lessonNowPlaying?.id == id else { return }
        lessonNowPlaying = nil
        updateNowPlayingInfo()
    }

    /// True while the current episode is in the failed (.error) state.
    private var isPlaybackErrored: Bool {
        if case .error = playbackState { return true }
        return false
    }

    /// Publish the current episode + playback state to the system so it renders in the Dynamic
    /// Island / Lock Screen / Control Center. Call on every state change (load/play/pause/seek/speed).
    private func updateNowPlayingInfo() {
        // A lesson on screen owns the Lock Screen card: the paused book's title there, over the
        // lesson's voice, is what made a press look like it would control the lesson.
        if lessonOwnsRemote, let lesson = lessonNowPlaying {
            MPNowPlayingInfoCenter.default().nowPlayingInfo = [
                MPMediaItemPropertyTitle: lesson.title.isEmpty ? "Investor Journey" : lesson.title,
                MPMediaItemPropertyArtist: "Cay AI by Caydex",
                MPNowPlayingInfoPropertyPlaybackRate: lesson.isPlaying ? 1.0 : 0.0,
                MPNowPlayingInfoPropertyMediaType: MPNowPlayingInfoMediaType.audio.rawValue,
            ]
            return
        }
        // Clear on failure too (not only when there's no episode): handlePlaybackFailure leaves
        // currentEpisode set, and the deferred $playbackState sink would otherwise republish the dead
        // episode, leaving a stale/frozen entry in the Dynamic Island / Lock Screen.
        guard let episode = currentEpisode, !isPlaybackErrored else {
            clearNowPlayingInfo()
            return
        }

        // Clamp before publishing — malformed server data (e.g. a negative audio_duration_seconds)
        // must not produce a broken/backwards system scrubber.
        let safeDuration = max(0, duration)
        var info: [String: Any] = [
            MPMediaItemPropertyTitle: episode.title.isEmpty ? "Caydex" : episode.title,
            MPMediaItemPropertyArtist: episode.authorName.isEmpty ? "Cay AI by Caydex" : episode.authorName,
            MPMediaItemPropertyPlaybackDuration: safeDuration,
            MPNowPlayingInfoPropertyElapsedPlaybackTime: min(max(0, currentTime), safeDuration),
            // iOS extrapolates elapsed time from the rate, so we don't need per-tick updates.
            MPNowPlayingInfoPropertyPlaybackRate: isPlaying ? playbackSpeed.rawValue : 0.0,
            MPNowPlayingInfoPropertyMediaType: MPNowPlayingInfoMediaType.audio.rawValue,
        ]

        if let artwork = artwork(for: episode) {
            info[MPMediaItemPropertyArtwork] = artwork
        }

        MPNowPlayingInfoCenter.default().nowPlayingInfo = info
    }

    private func clearNowPlayingInfo() {
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
    }

    /// Lazily render (and cache) a gradient + icon artwork image from the episode's theme so the
    /// Now Playing surfaces show something on-brand instead of a blank tile.
    private func artwork(for episode: AudioEpisode) -> MPMediaItemArtwork? {
        if let cached = artworkCache[episode.id] { return cached }

        let size = CGSize(width: 600, height: 600)
        // Non-dynamic on purpose, and clamped as a FILL.
        //
        // Two defects here, both silent. (1) `UIColor(Color(hex:))` yields a DYNAMIC
        // UIColor, and `.cgColor` on a dynamic colour resolves against whatever
        // `UITraitCollection.current` happens to be inside this render block — then the
        // result is memoised in `artworkCache` forever, so nothing re-renders it on an
        // appearance change. `clampedAsFill` is appearance-invariant, which makes the
        // question moot instead of merely unlikely. (2) `Color(hex:)` is LENIENT: a
        // malformed server hex became opaque black and the `isEmpty` guard below never
        // fired, because the array was not empty — it was full of black. `compactMap`
        // + `validatingHexString` lets the real fallback run.
        var uiColors: [UIColor] = episode.artworkGradientColors.compactMap {
            UIColor(validatingHexString: $0)?
                .withAlphaComponent(1)
                .clampedAsFill(carrying: .white)
        }
        if uiColors.isEmpty { uiColors = [.black, .darkGray] }
        if uiColors.count == 1 { uiColors.append(uiColors[0]) } // CGGradient needs ≥ 2 stops
        let cgColors = uiColors.map { $0.cgColor }

        // Scale 2, not the screen's: at @3x every narration left an 1800 px, ~12 MiB bitmap behind.
        let format = UIGraphicsImageRendererFormat.default()
        format.scale = 2
        let renderer = UIGraphicsImageRenderer(size: size, format: format)
        let image = renderer.image { ctx in
            let cg = ctx.cgContext
            let locations: [CGFloat] = (0..<cgColors.count).map { CGFloat($0) / CGFloat(cgColors.count - 1) }
            if let gradient = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(),
                                         colors: cgColors as CFArray, locations: locations) {
                cg.drawLinearGradient(gradient, start: .zero,
                                      end: CGPoint(x: size.width, y: size.height), options: [])
            }
            let config = UIImage.SymbolConfiguration(pointSize: size.width * 0.30, weight: .semibold)
            if let icon = UIImage(systemName: episode.artworkIcon, withConfiguration: config)?
                .withTintColor(.white, renderingMode: .alwaysOriginal) {
                let rect = CGRect(x: (size.width - icon.size.width) / 2,
                                  y: (size.height - icon.size.height) / 2,
                                  width: icon.size.width, height: icon.size.height)
                icon.draw(in: rect)
            }
        }

        let artwork = MPMediaItemArtwork(boundsSize: size) { _ in image }
        // The CURRENT episode's only: the Lock Screen shows nothing else, and every narration
        // loaded in the process used to stay here for good (2026-12-21). One that comes back is
        // re-rendered in milliseconds.
        artworkCache = [episode.id: artwork]
        return artwork
    }

    // MARK: - Playback Controls

    /// Load a new episode without starting playback (starts paused)
    /// - Parameter startAt: where the prepared player waits, so its first Play from anywhere (the
    ///   Lock Screen, Control Center, headphones) starts where the screen that prepared it would
    ///   start it (`parkPrepared(_:at:)` moves it later).
    /// - Parameter isAutomaticRetry: see `begin`.
    func load(_ episode: AudioEpisode, startAt: TimeInterval = 0, isAutomaticRetry: Bool = false) {
        // Even PREPARING is gated: `preparePlayer` starts buffering, which spends Storage
        // egress for a listener who is not entitled to hear it. Silently: nobody tapped anything,
        // so neither the plan sheet nor a sign-in prompt belongs here.
        guard !LearnAudioEntitlement.shared.isLocked(episode) else { return }
        guard !isMissingNarration(episode) else { return }
        if !isAutomaticRetry { playbackGeneration &+= 1 }
        // The outgoing narration's place, as in `begin`.
        saveResumePoint()
        finishedEpisodeID = nil
        lastResumeSaveAt = nil
        // Add current episode to history if exists
        if let current = currentEpisode {
            addToHistory(current)
        }

        teardownPlayer()
        stopPlaybackTimer()
        // A DIFFERENT episode gets a fresh signed-URL retry budget. The refresh retry in
        // `handlePlaybackFailure` replays the SAME episode.id, so it deliberately misses this.
        if episode.id != currentEpisode?.id { didRetryAfterURLRefresh = false }
        let start = startAt.isFinite ? max(0, startAt) : 0
        currentEpisode = episode
        duration = episode.duration
        endReachedBySeek = false
        seekEpoch &+= 1   // before the playhead moves: see `begin`
        currentTime = start
        playbackState = .paused
        // PREPARED, not started — keep the player UI off screen until the user actually plays.
        hasStartedPlayback = false

        // Prepare (but don't start) a real player when narration is available.
        if let urlString = episode.audioUrl, let url = URL(string: urlString) {
            preparePlayer(url: url)
            seekPreparedPlayer(to: start)
        }
    }

    /// Moves the playhead of an episode that is only PREPARED (`load(_:startAt:)`, never started)
    /// to where the screen that prepared it now starts it: the reader turned to another core, whose
    /// Play starts there, and a Lock Screen or headphone Play must too (review 2026-12-22). Does
    /// nothing once the episode has started, or for another episode.
    func parkPrepared(_ episode: AudioEpisode, at start: TimeInterval) {
        guard currentEpisode?.id == episode.id, !hasStartedPlayback,
              start.isFinite, abs(start - currentTime) >= 0.5 else { return }
        seek(to: start)
    }

    /// Lets go of an episode that is only PREPARED when the screen that prepared it closes. The
    /// reader parks the book at the core on screen; once the reader was gone, a Lock Screen,
    /// Control Center or headphone Play still started that core with nothing on screen, and its
    /// first tick wrote over the saved place (review 2026-12-22). A started episode stays (the mini
    /// player owns it), and so does any other episode.
    ///
    /// Deliberately not `stop()`: nothing was listened to, so there is no place to save, no history
    /// entry, no sleep timer or compact state to reset and no audio session to hand back (`load`
    /// never activates one). `playbackGeneration` stays put too: a Play tapped just before the
    /// screen closed is still waiting for its URL, and must not read as "moved on" (`hasMovedOn`).
    func unloadPrepared(_ episode: AudioEpisode) {
        guard currentEpisode?.id == episode.id, !hasStartedPlayback else { return }
        stopPlaybackTimer()
        teardownPlayer()
        endReachedBySeek = false
        currentEpisode = nil
        currentTime = 0
        duration = 0
        playbackState = .idle
    }

    /// Play a new episode from its beginning.
    func play(_ episode: AudioEpisode) {
        play(episode, startAt: 0)
    }

    /// Play an episode starting at a time offset. Used for one-file book narration that jumps to a
    /// core's start. Seeks BEFORE playing so the listener doesn't hear a moment of audio from 0:00.
    func play(_ episode: AudioEpisode, startAt: TimeInterval) {
        // BEFORE anything else. A locked episode must never reach `begin`: with no
        // `audioUrl` it takes the simulated-playback branch, which mounts the mini player,
        // advances a fake progress bar and fires `playbackDidComplete` — silently marking
        // the article or core COMPLETE for someone who heard nothing.
        guard !LearnAudioEntitlement.shared.refuseIfLocked(episode) else { return }
        guard !isMissingNarration(episode) else {
            reportMissingNarration(episode)
            return
        }
        // Kind only — episode titles are high-cardinality authored content. Here and not in
        // `begin`, so the automatic URL retry is not counted as a second play.
        Analytics.shared.track(.audioPlayed, ["kind": .string(episode.category.rawValue)])
        begin(episode, startAt: startAt)
    }

    /// The shared start, for a person's tap and for the automatic retry after a URL refresh.
    /// Callers have already passed the entitlement and missing-narration checks.
    ///
    /// - Parameter isAutomaticRetry: true when the engine restarts a clip on a fresh URL. Nobody chose
    ///   that, so `playbackGeneration` stays put: counting it made a Listen tap on ANOTHER book, still
    ///   waiting for its own URL, believe the listener had moved on, and that tap did nothing.
    private func begin(_ episode: AudioEpisode, startAt: TimeInterval, isAutomaticRetry: Bool = false) {
        if !isAutomaticRetry { playbackGeneration &+= 1 }
        wasPlayingBeforeInterruption = false
        // The outgoing narration's place, before `currentTime` moves to the new start.
        saveResumePoint()
        finishedEpisodeID = nil
        lastResumeSaveAt = nil
        // (Journey narration is silenced in `activateAudioSession()`, which every path that
        // takes the shared session goes through — see the note there.)
        if let current = currentEpisode {
            addToHistory(current)
        }

        teardownPlayer()
        stopPlaybackTimer()
        // A DIFFERENT episode gets a fresh signed-URL retry budget. The refresh retry in
        // `handlePlaybackFailure` replays the SAME episode.id, so it deliberately misses this.
        if episode.id != currentEpisode?.id { didRetryAfterURLRefresh = false }
        let start = startAt.isFinite ? max(0, startAt) : 0
        currentEpisode = episode
        duration = episode.duration
        if !isAutomaticRetry { endReachedBySeek = false }   // a drag to the end is still a drag
        // BEFORE `currentTime`: its observers run as it changes and read `seekEpoch` to tell a jump
        // from listening. Bumped after, a jump into core 5 looked like cores 1-4 had been heard.
        seekEpoch &+= 1
        currentTime = start
        playbackState = .loading
        hasStartedPlayback = true

        if let urlString = episode.audioUrl, let url = URL(string: urlString) {
            // Real playback via AVPlayer (the periodic time observer drives currentTime/duration).
            activateAudioSession()
            preparePlayer(url: url)
            seekPreparedPlayer(to: start)
            player?.playImmediately(atRate: Float(playbackSpeed.rawValue))
            playbackState = .playing
        } else {
            // No narration URL: keep the legacy simulated progress so non-audio episodes
            // (e.g. Daily Brief) behave exactly as before. Guard on (still loading, same
            // episode) so a pause/stop/switch during the 0.5s window cancels this stale start.
            let episodeID = episode.id
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in
                guard let self, self.player == nil,
                      self.playbackState == .loading, self.currentEpisode?.id == episodeID else { return }
                self.playbackState = .playing
                self.startPlaybackTimer()
                self.resumeSleepTimerIfNeeded()
            }
        }
        resumeSleepTimerIfNeeded()
    }

    /// Resume playback
    func resume() {
        guard let episode = currentEpisode else { return }
        // Covers the Lock Screen and Control Center remote commands, which reach the engine
        // without passing any in-app button.
        guard !LearnAudioEntitlement.shared.refuseIfLocked(episode) else { return }
        guard !isMissingNarration(episode) else {
            reportMissingNarration(episode)
            return
        }
        playbackGeneration &+= 1
        // A person asked again after a failure: they get one fresh URL refresh (see the flag).
        if isPlaybackErrored { didRetryAfterURLRefresh = false }
        // Playing again after the end: from here its place is kept again.
        finishedEpisodeID = nil
        // The first Play of an episode that was only prepared is where its listening starts. It
        // starts at the playhead it was prepared at (`load(_:startAt:)`, the start the reader's own
        // Play would use) or moved to since: only the Lock Screen, Control Center or headphones
        // reach here for a prepared episode, and a skip or drag made there is the listener's.
        if !hasStartedPlayback {
            Analytics.shared.track(.audioPlayed, ["kind": .string(episode.category.rawValue)])
        }
        // Play tapped after the episode finished (e.g. from the Lock Screen) → restart from the top.
        // A live player is still parked at the end (pause, scrub to the end, play), so move IT too:
        // resetting only the published time showed 0:00 over an item with nothing left to play.
        if duration > 0, currentTime >= duration - 0.5 { seek(to: 0) }
        // A fresh URL is already on its way for this episode (`handlePlaybackFailure`). Say so and let
        // that request start the audio: rebuilding on the old URL here only fails a second time, with
        // the one retry already spent.
        if player == nil, refreshingEpisodeID == episode.id {
            playbackState = .loading
            hasStartedPlayback = true
            return
        }
        playbackState = .playing
        // This is the path a PREPARED episode takes on its first play (togglePlayPause → .paused →
        // resume), so it is what reveals the player for a `load(_:)`-ed episode.
        hasStartedPlayback = true
        // Paused on a stream whose copy has landed since: carry on from the copy.
        _ = swapToLocalCopyIfLanded()
        if let player {
            activateAudioSession()
            player.playImmediately(atRate: Float(playbackSpeed.rawValue))
        } else if let urlString = episode.audioUrl, let url = URL(string: urlString) {
            // The real player was torn down (after natural completion, or by handlePlaybackFailure
            // on the retry path) — rebuild it so resume produces ACTUAL audio rather than the silent
            // simulated fallback.
            activateAudioSession()
            preparePlayer(url: url)
            seekPreparedPlayer(to: currentTime)
            player?.playImmediately(atRate: Float(playbackSpeed.rawValue))
        } else {
            startPlaybackTimer()
        }
        resumeSleepTimerIfNeeded()
    }

    /// Pause playback — the USER's pause (or a lost headphone route, which is treated like one).
    ///
    /// Also drops the interruption latch: a listener who pauses during a phone call must not have
    /// the book start on its own when the call ends.
    func pause() {
        wasPlayingBeforeInterruption = false
        pauseEngine()
    }

    /// The pause itself, shared with a system interruption, which must KEEP its latch so `.ended`
    /// can resume what was actually playing.
    private func pauseEngine() {
        playbackGeneration &+= 1   // any retry still in flight is now stale
        // Nothing loaded: a Lock Screen pause must not turn `.idle` into a paused nothing.
        guard currentEpisode != nil else { return }
        playbackState = .paused
        player?.pause()
        stopPlaybackTimer()
        saveResumePoint()
        // Suspend (don't clear) the sleep countdown: a 15-minute timer must not burn down while the
        // episode is paused. `resume()` re-arms it with the remaining time intact.
        stopSleepTimer()
    }

    /// `true` when this episode claims to be narrated but carries no URL — refuse rather
    /// than simulate.
    ///
    /// The simulated-playback branch below exists for episodes that legitimately have no
    /// audio (Daily Brief), and it fires `playbackDidComplete` on a timer. For the NARRATED
    /// library that behaviour is a trap: a Money Moves article or book core with a missing
    /// URL would mount a mini player, run a fake progress bar and silently mark itself
    /// COMPLETE for someone who heard nothing. That happens for real whenever content
    /// cached while locked outlives an upgrade, so it is not a theoretical case.
    private func isMissingNarration(_ episode: AudioEpisode) -> Bool {
        guard episode.category == .moneyMoves || episode.category == .books else { return false }
        guard let url = episode.audioUrl, !url.isEmpty else { return true }
        return false
    }

    /// Say so when a tap found no narration. Never from `load(_:)`, which nobody tapped.
    private func reportMissingNarration(_ episode: AudioEpisode) {
        narrationWasMissing.send(episode)
        print("🔇 AudioManager: refusing \(episode.category.rawValue) episode \(episode.id) with no narration URL — not simulating playback (it would auto-complete in silence)")
        AppActions.shared.reportMutationFailure(
            AppError.unknown(message: "This narration isn't available right now."),
            action: "play this narration"
        )
    }

    /// Whether a Play tapped when `playbackGeneration` read `generation` is out of date by the time
    /// its narration URL arrives: something else was started, or the player was closed, meanwhile.
    /// This book merely being prepared silently (a reader's warm start) is not "something else".
    func hasMovedOn(since generation: UInt64, from episode: AudioEpisode) -> Bool {
        guard playbackGeneration != generation else { return false }
        return currentEpisode?.id != episode.id || hasActiveEpisode
    }

    /// Tear down Learn narration that this account is no longer entitled to hear.
    ///
    /// Called from `LearnAudioEntitlement.update` on a downgrade or sign-out. Deliberately a
    /// no-op for non-Learn audio: the gate is on the produced library, not on the player.
    func stopForLostEntitlement() {
        guard let episode = currentEpisode,
              LearnAudioEntitlement.shared.isLocked(episode) else { return }
        stop()
    }

    /// Yield the shared audio session to the OTHER engine (AIVoiceManager, which
    /// drives Investor Journey narration).
    ///
    /// The two managers own separate AVPlayers on the same non-mixable
    /// `.playback` session and had no knowledge of each other, so starting a
    /// Journey lesson mid-book left both voices audible at once. Only pauses
    /// when something is actually playing, so this is safe to call
    /// unconditionally on every Journey playback entry point.
    func pauseForExternalAudio() {
        // Both BEFORE the guard. The lesson is now what the listener chose, so a book paused by a
        // phone call must not resume over it, and a slow Listen tap or URL retry must not land.
        wasPlayingBeforeInterruption = false
        playbackGeneration &+= 1
        // `.loading` is ALSO the buffering/stall state, not just "pre-play" — a freshly
        // started remote clip sits in `.loading` for as long as the network takes, with the
        // AVPlayer already holding the session and a requested rate of 1.0. Guarding on
        // `.playing` alone meant that during that window this yielded NOTHING: starting a
        // Journey lesson while a Money Moves article was still buffering left both streams
        // audible on the same non-mixable session, with both read-along highlights tracking
        // the wrong audio and no visible control to stop the other one. That is the exact
        // failure this method was introduced to prevent, surviving in its most likely window.
        guard playbackState == .playing || playbackState == .loading else { return }
        print("🔇 AudioManager: yielding the audio session to Journey narration (state=\(playbackState))")
        pause()
    }

    /// Toggle play/pause
    func togglePlayPause() {
        switch playbackState {
        case .playing:
            pause()
        case .paused:
            resume()
        case .idle:
            if let episode = currentEpisode {
                play(episode)
            }
        case .error:
            // RETRY after a load/stream failure (404 / expired URL / mid-stream network drop).
            // handlePlaybackFailure tore the player down but left `currentEpisode` + `currentTime`
            // intact, and the full-screen player stays visible (it's gated on `showFullScreenPlayer`,
            // not `hasActiveEpisode`), so its play button must DO something rather than be a dead
            // no-op. resume() rebuilds the player at the last position via the exact same path it uses
            // to resume after natural completion; if the URL is still bad it simply returns to .error
            // and the user can tap again. This deliberately does NOT touch the load-bearing
            // `hasActiveEpisode` gating (the broader error/retry UI remains a separate follow-up).
            if currentEpisode != nil { resume() }
        case .loading:
            // .loading is also the STALLED state (see handleTimeControlStatusChange), which can last
            // as long as the network is down — the button must not be a dead no-op there. Pausing
            // during the 0.5s simulated-start window is equally correct: it cancels the stale start.
            pause()
        }
    }

    /// Stop playback and clear current episode
    func stop() {
        playbackGeneration &+= 1
        wasPlayingBeforeInterruption = false
        // Closing the player keeps the narration's place for the next Listen.
        saveResumePoint()
        endReachedBySeek = false
        stopPlaybackTimer()
        teardownPlayer()
        // Clear the SELECTION, not just the Timer: invalidating alone left `sleepTimer` on e.g.
        // "30 minutes", so the full-screen player kept showing an armed moon badge for a countdown
        // that no longer existed — and the next episode then played straight through the night.
        // (Assigning .off routes through configureSleepTimer, which also zeroes `sleepTimerRemaining`.)
        sleepTimer = .off
        sleepTimerRemaining = 0
        stopSleepTimer()
        playbackState = .idle

        // Add to history before clearing
        if let episode = currentEpisode {
            addToHistory(episode)
        }

        currentEpisode = nil
        currentTime = 0
        duration = 0
        showFullScreenPlayer = false
        hasStartedPlayback = false

        // Drop any compact-mode requests so a later, unrelated episode doesn't inherit a stale
        // "collapsed to island" state. Screens re-assert compact on their next appear/focus.
        compactReasons.removeAll()
        isCompactMode = false

        // Nothing left to control → hand the session back so other apps' audio can resume.
        deactivateAudioSession()
    }

    /// Seek to specific time
    func seek(to time: TimeInterval) {
        guard time.isFinite, duration.isFinite else { return }
        let clamped = max(0, min(time, duration))
        seekEpoch &+= 1   // this playhead move was NOT listened through — see `seekEpoch`
        // A short skip inside the last seconds is still listening to the end; a long drag is not.
        // Dragging on within the end window keeps the verdict of the drag that got there.
        let landsAtEnd = duration > 0 && clamped >= duration - Self.endSeekWindow
        endReachedBySeek = landsAtEnd
            && (endReachedBySeek || clamped - currentTime > Self.endSeekMinimumJump)
        currentTime = clamped
        if let player {
            // Suppress stale post-seek ticks until the player actually reaches the target.
            pendingSeekTarget = clamped
            seekToken &+= 1
            let token = seekToken
            player.seek(to: CMTime(seconds: clamped, preferredTimescale: 600)) { [weak self] finished in
                Task { @MainActor [weak self] in
                    guard let self, finished, self.seekToken == token else { return }
                    self.pendingSeekTarget = nil
                }
            }
        }
        updateNowPlayingInfo() // scrubbing/skip doesn't change playbackState
    }

    /// Seek by offset (positive = forward, negative = backward)
    func seekBy(_ offset: TimeInterval) {
        seek(to: currentTime + offset)
    }

    /// Skip forward 15 seconds
    func skipForward() {
        seekBy(15)
    }

    /// Skip backward 15 seconds
    func skipBackward() {
        seekBy(-15)
    }

    /// Seek to progress (0.0 - 1.0)
    func seekToProgress(_ progress: Double) {
        let clampedProgress = max(0, min(1, progress))
        seek(to: duration * clampedProgress)
    }

    // MARK: - Queue Management

    /// Add episode to queue
    func addToQueue(_ episode: AudioEpisode) {
        let item = AudioQueueItem(episode: episode)
        queue.append(item)
    }

    /// Remove from queue
    func removeFromQueue(at index: Int) {
        guard queue.indices.contains(index) else { return }
        queue.remove(at: index)
    }

    /// Play next in queue
    func playNext() {
        guard !queue.isEmpty else {
            stop()
            return
        }

        let nextItem = queue.removeFirst()
        play(nextItem.episode)
    }

    /// Clear queue
    func clearQueue() {
        queue.removeAll()
    }

    // MARK: - Speed Control

    /// A person picked a speed in the player (`PlaybackSpeedSheet`, the mini player's cycle
    /// button). The ONLY path that persists and syncs a player-side choice.
    ///
    /// "playback_speed" is a SYNCED key (`SettingsSyncManager.doubleKeys`), and a synced key
    /// that is written without a `push()` is a change the next hydrate silently reverts —
    /// `push()` is what marks it dirty (durably, before the PUT goes out), so a kill or an
    /// offline launch replays it instead of losing it. It self-gates: a guest stays local, an
    /// un-hydrated or `.restoring` session defers it.
    ///
    /// Device display preference, synced per account: `clearLocalForEndedSession()` already
    /// drops it at session end, so nothing here belongs in `discardDataForEndedSession()`.
    func setPlaybackSpeedFromUser(_ speed: PlaybackSpeed) {
        playbackSpeed = speed
        UserDefaults.standard.set(speed.rawValue, forKey: "playback_speed")
        SettingsSyncManager.shared.push()
    }

    /// Bring the LIVE speed in line with the stored preference — after a hydrate, a session
    /// end, or the Settings → Default Speed row (which writes the key itself via @AppStorage).
    ///
    /// Read-only on purpose: it never writes the key and never pushes. An absent or unknown
    /// value (cleared at session end, or a speed this build has no case for) plays at the
    /// declared default WITHOUT recording it, so "never chose" stays "never chose" and a
    /// foreign value is not overwritten with a guess.
    func adoptStoredPlaybackSpeed() {
        let stored = UserDefaults.standard.object(forKey: "playback_speed") as? Double
        let resolved = stored.flatMap { PlaybackSpeed(rawValue: $0) } ?? .normal
        guard resolved != playbackSpeed else { return }
        playbackSpeed = resolved
    }

    private func updatePlaybackSpeed(_ speed: PlaybackSpeed) {
        if let player {
            // A non-zero rate also resumes playback, so never apply it while paused. While
            // BUFFERING it must be applied: playback is already requested, and skipping it left the
            // audio at the old speed under a label (and a Lock Screen rate) showing the new one.
            if playbackState == .playing || playbackState == .loading {
                player.rate = Float(speed.rawValue)
            }
        } else if playbackState == .playing {
            // Simulated fallback: re-arm the timer at the new interval.
            //
            // Pass the SETTLED value through. `$playbackSpeed` is an @Published publisher, so
            // it fires from `willSet` — the stored property still holds the OLD speed while
            // this runs. `startPlaybackTimer()` reads `self.playbackSpeed` to compute its
            // interval, so re-arming without the argument rebuilt the timer at the previous
            // speed: on a book with no generated narration (the simulated path), changing to
            // 1.5x left the scrubber advancing at 1.0x until something else restarted it.
            stopPlaybackTimer()
            startPlaybackTimer(speed: speed)
        }
    }

    // MARK: - Sleep Timer

    private func configureSleepTimer(_ option: SleepTimerOption) {
        stopSleepTimer()

        guard option != .off else {
            sleepTimerRemaining = 0
            return
        }

        if option == .endOfEpisode {
            sleepTimerRemaining = remainingTime
        } else {
            sleepTimerRemaining = TimeInterval(option.rawValue * 60)
        }

        // Arming while paused must not burn the countdown; playback start re-arms it.
        if playbackState == .playing { startSleepTimer() }
    }

    /// Re-arm a still-selected sleep timer whenever playback (re)starts. `pause()` suspends the
    /// countdown rather than clearing it, so the timer measures listening time, not wall-clock time.
    private func resumeSleepTimerIfNeeded() {
        guard sleepTimer != .off, sleepTimerInstance == nil else { return }
        guard sleepTimer == .endOfEpisode || sleepTimerRemaining > 0 else { return }
        startSleepTimer()
    }

    private func startSleepTimer() {
        // Use .common run-loop mode so the countdown keeps firing while the user scrolls/interacts;
        // a plain scheduledTimer runs only in .default mode and would stall during UI tracking,
        // making the timer fire late (or appear not to stop).
        let timer = Timer(timeInterval: 1.0, repeats: true) { [weak self] _ in
            guard let self = self else { return }
            Task { @MainActor [weak self] in
                guard let self = self else { return }
                if self.sleepTimer == .endOfEpisode {
                    // "End of episode" is a MEDIA distance, not a wall-clock one. It was seeded from
                    // `remainingTime` (media seconds) but decremented once per real second, so at
                    // 1.5x/2x the episode ended long before the countdown did — and the timer then
                    // fired in the MIDDLE of the next episode. Re-read the true remaining media time
                    // each tick so the fire point tracks the playhead at any speed.
                    guard self.duration > 0 else { return }  // duration not settled yet — don't fire at 0
                    self.sleepTimerRemaining = self.remainingTime
                    // Display only. `handlePlaybackComplete` does the stopping: pausing here at a
                    // zero taken from a rounded-down duration cut the last moment of the clip, so
                    // its end never fired and a finished article stayed incomplete.
                    return
                }
                // A minute timer counts while the narration plays OR waits for the network to play
                // it. A pause, a clip parked at its end and a failure suspend the timer itself
                // (`pauseEngine`, `handlePlaybackComplete`, `surfacePlaybackFailure`), so none of
                // them burn it. A stall (`.loading`) must count: AVPlayer keeps the requested rate
                // through it and plays again by itself when the network returns, so a countdown
                // frozen there let a stream that recovered at 2 AM narrate past the deadline
                // (2026-12-21). Firing here pauses the player, and a paused player stays silent.
                guard self.playbackState == .playing || self.playbackState == .loading else { return }
                if self.sleepTimerRemaining > 0 {
                    self.sleepTimerRemaining -= 1
                }

                if self.sleepTimerRemaining <= 0 {
                    self.pause()          // also suspends this timer
                    self.sleepTimer = .off  // clears the armed moon badge (see stop())
                    self.stopSleepTimer()
                }
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        sleepTimerInstance = timer
    }

    private func stopSleepTimer() {
        sleepTimerInstance?.invalidate()
        sleepTimerInstance = nil
    }

    // MARK: - Real Playback (AVPlayer)

    /// Build an AVPlayer for the URL and attach observers that mirror playback into the
    /// published state the UI binds to (currentTime, real duration, completion). Does not start.
    private func preparePlayer(url: URL) {
        teardownPlayer()

        // Prefer a local mirror. `AVPlayer` ignores `URLCache` for progressive media, so without
        // this every replay, backward scrub and relaunch re-pulled the whole 17-45 MB file from
        // Storage — see `LearnAudioCache` for the full note.
        let cached = LearnAudioCache.shared.cachedFile(for: url)
        // Only a STREAMED asset is a warm candidate; a cache hit has nothing left to fetch.
        pendingWarmURL = (cached == nil) ? url : nil
        listenedSeconds = 0

        let item = AVPlayerItem(url: cached ?? url)
        if cached == nil {
            // Cap read-ahead while streaming. Unbounded, AVFoundation happily pulls tens of MB
            // for a listener who sampled a few seconds; two minutes is far more than enough to
            // ride out a network dip.
            item.preferredForwardBufferDuration = 120
        }
        let newPlayer = AVPlayer(playerItem: item)
        newPlayer.automaticallyWaitsToMinimizeStalling = true
        player = newPlayer

        // Mirror playback position (and the real duration once known) into published state.
        let interval = CMTime(seconds: Self.timeObserverInterval, preferredTimescale: 600)
        timeObserver = newPlayer.addPeriodicTimeObserver(forInterval: interval, queue: .main) { [weak self, weak newPlayer] time in
            Task { @MainActor [weak self, weak newPlayer] in
                // Only honor ticks from the CURRENT player — a tick from a torn-down player must not
                // clobber the new episode's playhead (rapid replay/switch race).
                guard let self, let np = newPlayer, self.player === np else { return }
                let secs = time.seconds
                // Ignore stale ticks while a seek is settling, so the scrubber doesn't flick backward.
                if secs.isFinite, self.pendingSeekTarget == nil { self.currentTime = secs }
                if self.isPlaying,
                   abs(self.currentTime - (self.lastResumeSaveAt ?? -.infinity)) >= Self.resumeSaveInterval {
                    self.saveResumePoint()
                }
                // A periodic observer ticks on the MEDIA timeline and only while the player is
                // progressing, so accumulating the interval measures content actually listened
                // to — not wall time, and not the playhead (a book core starts at a large
                // offset, which is why position can't be used here).
                self.listenedSeconds += Self.timeObserverInterval
                self.warmCacheIfWorthwhile()
                // Adopt the real duration once it settles (only when it actually changes — avoids a
                // per-tick republish) and refresh the Lock Screen / Dynamic Island scrubber length.
                if let itemDuration = self.player?.currentItem?.duration.seconds,
                   itemDuration.isFinite, itemDuration > 0,
                   abs(self.duration - itemDuration) > 0.5 {
                    self.duration = itemDuration
                    // Re-sync an "End of episode" sleep timer to the real length (the estimate the
                    // user picked it against can be off for Money Moves narration).
                    if self.sleepTimer == .endOfEpisode { self.sleepTimerRemaining = self.remainingTime }
                    self.updateNowPlayingInfo()
                }
            }
        }

        // Advance the queue / settle state when the clip finishes naturally.
        endObserver = NotificationCenter.default.addObserver(
            forName: .AVPlayerItemDidPlayToEndTime, object: item, queue: .main
        ) { [weak self, weak item] _ in
            Task { @MainActor [weak self, weak item] in
                // Only the CURRENT item may finish the episode: this hops, so a switch made as a
                // clip ended would otherwise complete (and tear down) the one just started.
                guard let self, let item, self.player?.currentItem === item else { return }
                self.handlePlaybackComplete()
            }
        }

        // Surface load/playback FAILURES. Without these, a 404 / expired / malformed Storage
        // object (or a bad URL that still parses, e.g. a trailing "?") leaves item.status == .failed
        // while playbackState was optimistically set to .playing — the UI shows "playing" at 0:00
        // with no audio, no completion, and a frozen read-along, indefinitely.
        statusObserver = item.observe(\.status, options: [.new]) { [weak self, weak item] _, _ in
            guard let item else { return }
            Task { @MainActor [weak self] in self?.handleItemStatusChange(item) }
        }
        failedToEndObserver = NotificationCenter.default.addObserver(
            forName: .AVPlayerItemFailedToPlayToEndTime, object: item, queue: .main
        ) { [weak self, weak item] note in
            let err = note.userInfo?[AVPlayerItemFailedToPlayToEndTimeErrorKey] as? Error
            Task { @MainActor [weak self, weak item] in
                guard let self, let item, self.player?.currentItem === item else { return }
                self.handlePlaybackFailure(err)
            }
        }

        // Surface BUFFERING/STALLS. Nothing else observes them: on a mid-narration network drop the
        // item neither fails nor ends, so playbackState stayed .playing forever while currentTime
        // froze — and updateNowPlayingInfo kept publishing rate > 0, so the Lock Screen scrubber
        // happily extrapolated past the real (stuck) playhead.
        timeControlObserver = newPlayer.observe(\.timeControlStatus, options: [.new]) { [weak self, weak newPlayer] _, _ in
            Task { @MainActor [weak self, weak newPlayer] in
                guard let self, let np = newPlayer, self.player === np else { return }
                self.handleTimeControlStatusChange(np.timeControlStatus)
            }
        }
    }

    /// Reflect AVPlayer's own view of whether audio is actually flowing.
    /// `.loading` is reused as the stalled/buffering state: it keeps the player mounted
    /// (`PlaybackState.isActive`) while making `isPlaying` false, which drops the published Now
    /// Playing rate to 0 so the system scrubber stops running ahead of the truth.
    private func handleTimeControlStatusChange(_ status: AVPlayer.TimeControlStatus) {
        switch status {
        case .waitingToPlayAtSpecifiedRate:
            // Only downgrade an optimistic .playing — a user-initiated pause must stay .paused.
            if playbackState == .playing { playbackState = .loading }
            // Stalled on a stream with the whole file already on the phone: go on from the copy.
            if playbackState == .loading, swapToLocalCopyIfLanded() {
                player?.playImmediately(atRate: Float(playbackSpeed.rawValue))
                playbackState = .playing
            }
        case .playing:
            if playbackState == .loading {
                playbackState = .playing
                // Backstop for a speed picked during the stall.
                if let player, player.rate != Float(playbackSpeed.rawValue) {
                    player.rate = Float(playbackSpeed.rawValue)
                }
                // A timer picked during the stall was never armed (`configureSleepTimer` arms only
                // while .playing). One already running skipped its ticks while stalled.
                resumeSleepTimerIfNeeded()
            }
        case .paused:
            break   // pause() / handlePlaybackComplete already own this transition
        @unknown default:
            break
        }
    }

    /// Seek a freshly-prepared player, suppressing stale pre-seek ticks exactly like `seek(to:)`.
    /// Without the `pendingSeekTarget` handshake the periodic observer's first tick publishes
    /// `currentTime = 0`, and a book-core jump visibly flashes the WRONG core before snapping back.
    /// - Parameter countsAsJump: false only for a NEW player at the SAME playhead (a media-server
    ///   rebuild, a move onto the copy on the phone): nothing was skipped, so `seekEpoch` stays.
    private func seekPreparedPlayer(to time: TimeInterval, countsAsJump: Bool = true) {
        guard let player, time > 0 else { return }
        if countsAsJump { seekEpoch &+= 1 }   // jumping into a core is not "listened through" either
        pendingSeekTarget = time
        seekToken &+= 1
        let token = seekToken
        player.seek(to: CMTime(seconds: time, preferredTimescale: 600)) { [weak self] finished in
            Task { @MainActor [weak self] in
                guard let self, finished, self.seekToken == token else { return }
                self.pendingSeekTarget = nil
            }
        }
    }

    private func teardownPlayer() {
        if let timeObserver, let player {
            player.removeTimeObserver(timeObserver)
        }
        timeObserver = nil
        statusObserver?.invalidate()
        statusObserver = nil
        timeControlObserver?.invalidate()
        timeControlObserver = nil
        if let endObserver {
            NotificationCenter.default.removeObserver(endObserver)
        }
        endObserver = nil
        if let failedToEndObserver {
            NotificationCenter.default.removeObserver(failedToEndObserver)
        }
        failedToEndObserver = nil
        player?.pause()
        player = nil
        pendingSeekTarget = nil
        // Abandon any un-earned mirror: this item is gone, and `preparePlayer` re-arms for the
        // next one. Not clearing it here would let a warm fire against the previous episode.
        pendingWarmURL = nil
        listenedSeconds = 0
    }

    /// Mirror the streaming asset to disk once it has earned it.
    ///
    /// ⚠️ Deliberately NOT immediate for long assets. AVFoundation only pulls as much of a 45 MB
    /// book as it actually plays, so warming on the first tick would ADD egress for someone who
    /// sampled four seconds and left. Past the threshold the listener is committed, and the one
    /// mirrored copy then covers every future replay, scrub and relaunch — which is where the
    /// waste actually was. Short clips skip the wait: duplicating a few MB once is cheaper than
    /// a single extra replay of it.
    private func warmCacheIfWorthwhile() {
        guard let url = pendingWarmURL else { return }
        let isShort = duration > 0 && duration <= Self.warmImmediatelyMaxDuration
        guard isShort || listenedSeconds >= Self.warmAfterListenedSeconds else { return }
        // The copy is optional and costs the whole file (a book is 13-43 MB) on top of the stream:
        // on cellular, a hotspot or Low Data Mode it stays pending for a later tick on Wi-Fi, and
        // so does an unknown network (no path report yet). The stream itself is never held back.
        guard NetworkMonitor.shared.isMetered == false else { return }
        pendingWarmURL = nil
        LearnAudioCache.shared.warm(url, unmeteredOnly: true)
    }

    /// React to AVPlayerItem readiness. On `.failed`, surface a real error state (so the UI stops
    /// showing a false "playing"); on `.readyToPlay`, confirm playing if we were still loading.
    private func handleItemStatusChange(_ item: AVPlayerItem) {
        guard player?.currentItem === item else { return }   // ignore a torn-down item's late callback
        switch item.status {
        case .failed:
            handlePlaybackFailure(item.error)
        case .readyToPlay:
            // The URL works, so a LATER expiry has earned its own one-shot refresh+retry.
            didRetryAfterURLRefresh = false
            didRebuildAfterMediaReset = false
            // Don't promote out of a STALL: .loading now doubles as the buffering state, and a late
            // readyToPlay would otherwise claim playback while the playhead is still frozen.
            if playbackState == .loading, player?.timeControlStatus != .waitingToPlayAtSpecifiedRate {
                playbackState = .playing
            }
        default:
            break
        }
    }

    /// Whether this episode's URL is a minted, expiring signature that can be re-fetched.
    ///
    /// Books and Money Moves only. Daily Brief / podcast URLs are not gated Learn narration and
    /// are not signed, so a failure there is a real failure and must surface immediately rather
    /// than burn a pointless refresh.
    private func isSignedLearnNarration(_ episode: AudioEpisode) -> Bool {
        episode.bookCurriculumOrder != nil || episode.category == .moneyMoves
    }

    /// Re-mint this episode's URL, or nil if it could not be obtained.
    ///
    /// The two products refresh through different doors: book URLs come from a dedicated
    /// endpoint keyed by curriculum order, Money Moves URLs ride inside the article payload —
    /// so the whole content fetch is what has to be redone there.
    private func refreshedURL(for episode: AudioEpisode) async -> String? {
        if let order = episode.bookCurriculumOrder {
            BookAudioURLStore.shared.invalidate(curriculumOrder: order)
            let refreshed = await BookAudioURLStore.shared.url(for: order)
            // Same equality check as the Money Moves arm below, and it matters more here: the
            // server reuses a signature for 6h, so a refresh inside that window returns the
            // BYTE-IDENTICAL string. Replaying it would fail again for the same reason, having
            // spent the one-shot budget — and worse, it would satisfy the caller's `guard let`
            // and restart playback of an episode that cannot play.
            return (refreshed != episode.audioUrl) ? refreshed : nil
        }
        guard episode.category == .moneyMoves else { return nil }
        await MoneyMovesContentStore.shared.forceRefresh()
        // By SLUG (the episode's `sourceId`, see `MoneyMoveArticleDetailView.audioEpisode`): it
        // survives a refresh and a retitled article. Title is the fallback for an episode whose
        // article had no slug, whose `sourceId` is then a locally minted UUID.
        let store = MoneyMovesContentStore.shared
        let refreshed = (store.article(forSlug: episode.sourceId) ?? store.article(forTitle: episode.title))?.audioUrl
        // Only worth a retry if it actually CHANGED — replaying the identical dead URL would
        // just fail again and spend the one-shot budget for nothing.
        return (refreshed != episode.audioUrl) ? refreshed : nil
    }

    /// A load/playback failure on the current item: stop the false "playing", tear the player down,
    /// surface a typed `.error` state (isPlaying becomes false, so the mini-player / Lock Screen stop
    /// claiming playback), and log loudly for diagnosability.
    private func handlePlaybackFailure(_ error: Error?) {
        // Already torn down (e.g. status + failed-to-end both fired) — nothing to do.
        guard player != nil else { return }

        // What the listener had asked for at the moment it failed. Read before any teardown.
        let wasActive = isPlaying || isBuffering
        let failedURL: URL? = (player?.currentItem?.asset as? AVURLAsset)?.url
        let failedLocalMirror = failedURL?.isFileURL ?? false

        // The media server restarted under the player (AVError -11819): the file and the URL are
        // fine. Rebuild ONCE, paused at the playhead (the system's notification may do it too); it
        // used to delete the complete copy on the phone as if it were corrupt. A second one before
        // the rebuilt item played is reported, still without touching the copy or the URL budget.
        if Self.isMediaServicesReset(error) {
            if !didRebuildAfterMediaReset {
                didRebuildAfterMediaReset = true
                rebuildAfterMediaServicesReset()
            } else {
                surfacePlaybackFailure(error)
            }
            return
        }

        if let urlString = currentEpisode?.audioUrl, let url = URL(string: urlString) {
            if failedLocalMirror {
                // Drop a corrupt mirror BEFORE the retry below: `preparePlayer` prefers the local
                // file, so it would be handed back on every attempt and re-signing could never fix
                // it. ONLY when the mirror is what failed — a dropped connection on the STREAM used
                // to delete the complete copy that had just been downloaded beside it.
                LearnAudioCache.shared.invalidate(url)
                // The copy is gone and the URL never failed: go on from the STREAM, at the playhead,
                // without spending the one refresh (within 6 h of signing it hands back the same URL,
                // and the failure showed with the stream never tried, 2026-12-21). Cannot loop: the
                // player now streams, and a second failure is a stream failure.
                if LearnAudioCache.shared.cachedFile(for: url) == nil {
                    if hasStartedPlayback {
                        print("[AudioManager] the copy on the phone failed — streaming from the playhead (episode: \(currentEpisode?.id ?? "nil"), at: \(currentTime))")
                        preparePlayer(url: url)
                        seekPreparedPlayer(to: currentTime)
                        if wasActive {
                            activateAudioSession()
                            player?.playImmediately(atRate: Float(playbackSpeed.rawValue))
                            playbackState = .playing
                        }
                    } else {
                        // Only prepared (the reader's warm start, allowed from a copy on the phone
                        // and nothing else): never stream for someone who did not press Play. Stand
                        // down quietly; Play resolves the URL then.
                        print("[AudioManager] a prepared copy failed — standing down until Play (episode: \(currentEpisode?.id ?? "nil"))")
                        teardownPlayer()
                        stopPlaybackTimer()
                    }
                    return
                }
            } else if LearnAudioCache.shared.cachedFile(for: url) != nil
                        || (failedURL != nil && failedURL != url) {
                // The stream died but something better is already here: the whole file on the phone,
                // or a fresh URL that landed while this player still held the old one. Carry on from
                // it, at the same playhead, in the same state. Cannot loop: a second failure is the
                // mirror's own, or on the URL now stored.
                print("[AudioManager] stream failed — continuing from the copy or URL already held (episode: \(currentEpisode?.id ?? "nil"), at: \(currentTime))")
                preparePlayer(url: url)
                seekPreparedPlayer(to: currentTime)
                if wasActive {
                    // Re-takes the session (a failure can follow its loss) and silences Journey,
                    // as every other start does.
                    activateAudioSession()
                    player?.playImmediately(atRate: Float(playbackSpeed.rawValue))
                    playbackState = .playing
                }
                return
            }
        }

        // Learn narration streams from an EXPIRING signed URL. A signature is minted for 24h and
        // reused server-side for at most 6h, so it cannot die mid-episode — but the CLIENT
        // memoises: `BookAudioURLStore` caches URLs and `MoneyMovesContentStore.didPrefetch`
        // latches once per session with no expiry, so a long-foregrounded app can hold a dead
        // URL with no way back but a relaunch. Refresh and retry ONCE from the same playhead
        // before declaring the audio broken.
        //
        // Retry unconditionally rather than trying to tell an expired token from an offline blip:
        // that distinction isn't reliably available here, and one extra request during an outage
        // is cheap.
        if let episode = currentEpisode, !didRetryAfterURLRefresh, isSignedLearnNarration(episode) {
            didRetryAfterURLRefresh = true
            // Whether the user had actually STARTED this episode, or it was merely prepared by
            // `load(_:)`. `BookCoreDetailView.ensureBookEpisodeLoaded()` pre-buffers on every
            // `.onAppear` and chapter change, and `preparePlayer` attaches the status observer
            // either way — so a failure on a merely-prepared item lands here too. Starting such
            // an item would activate the audio session and read the whole book
            // OUT LOUD from 0:00 to someone who opened a core purely to read (and then
            // tick cores off as it ran).
            let wasStarted = hasStartedPlayback
            print("[AudioManager] learn narration failed — refreshing signed URL and retrying once (episode: \(episode.id), at: \(currentTime), started: \(wasStarted), active: \(wasActive))")
            teardownPlayer()
            stopPlaybackTimer()
            // There is no player for the length of the refresh, so stop claiming playback.
            if wasActive { playbackState = .loading }
            let generation = playbackGeneration
            refreshingEpisodeID = episode.id
            Task { @MainActor in
                let fresh = await self.refreshedURL(for: episode)
                if self.refreshingEpisodeID == episode.id { self.refreshingEpisodeID = nil }
                // BEFORE both arms below. The listener may have paused, closed the player or
                // started something else during the request; neither replaying the old episode nor
                // reporting its failure (which would tear down the NEW one) is right then.
                let isStillHere = self.currentEpisode?.id == episode.id && self.player == nil
                // Playing when it failed, or Play pressed since: they are looking at a spinner.
                let isWaiting = isStillHere && self.isBuffering
                // Only prepared, and nobody has touched the player since: prepare it again.
                let isUntouched = isStillHere && !wasStarted && self.playbackGeneration == generation
                guard isWaiting || isUntouched else {
                    self.keepRefreshedURL(fresh, for: episode)
                    print("[AudioManager] URL refresh finished after the listener moved on; not restarting \(episode.id)")
                    return
                }
                guard let fresh else {
                    // Couldn't re-mint (commonly: the same signature came back, or we're
                    // offline). `handlePlaybackFailure` would return at its `guard player != nil`
                    // — teardownPlayer() above nil'd it — so call the surfacing half DIRECTLY.
                    // Routing back through the entry point left `playbackState` at `.playing`
                    // with no player: the mini player kept claiming playback, the Lock Screen
                    // kept extrapolating, and the audio session was never released.
                    self.surfacePlaybackFailure(error)
                    return
                }
                var retried = episode
                retried.audioUrl = fresh
                if isWaiting {
                    // The CURRENT playhead: a scrub made during the refresh must hold.
                    self.begin(retried, startAt: self.currentTime, isAutomaticRetry: true)
                } else {
                    // Stay prepared-but-silent, as it was, where it was parked.
                    self.load(retried, startAt: self.currentTime, isAutomaticRetry: true)
                }
            }
            return
        }

        surfacePlaybackFailure(error)
    }

    /// Keep a re-signed URL without starting anything, so the next `resume()` uses it. Only for the
    /// episode it belongs to; a different one already has its own budget.
    private func keepRefreshedURL(_ fresh: String?, for episode: AudioEpisode) {
        guard currentEpisode?.id == episode.id else { return }
        didRetryAfterURLRefresh = false
        if let fresh { currentEpisode?.audioUrl = fresh }
    }

    /// The one sentence a failed narration shows when the failure is not a lost connection.
    /// It reads alone (the full player's line, the mini player's line) and after the toast's
    /// "Couldn't play this narration." prefix.
    static let narrationStoppedMessage = "Playback stopped. Tap to retry."

    /// What a failed narration SAYS (Books deep check, 2026-12-21).
    ///
    /// `AppError.from` reads URLSession, API and StoreKit errors only. An AVPlayerItem failure
    /// arrives in AVFoundationErrorDomain (often with a URL or CoreMedia error underneath), fell
    /// through to `.unknown(localizedDescription)`, and the player printed the system's words
    /// ("The operation could not be completed"); a cancelled-type error printed an EMPTY line
    /// (`.cancelled.message` is ""). Only a lost connection or a timeout anywhere in the chain
    /// keeps its own words, because the listener can act on them; every other failure says
    /// `narrationStoppedMessage`. Never empty. The raw error is still logged by the caller.
    /// AVError -11819 (the media server restarted) anywhere in the error's chain.
    private static func isMediaServicesReset(_ error: Error?) -> Bool {
        var next = error.map { $0 as NSError }
        var depth = 0
        while let current = next, depth < 8 {
            if current.domain == AVFoundationErrorDomain,
               current.code == AVError.Code.mediaServicesWereReset.rawValue { return true }
            next = current.userInfo[NSUnderlyingErrorKey] as? NSError
            depth += 1
        }
        return false
    }

    private static func narrationFailure(_ error: Error?) -> AppError {
        var next = error.map { $0 as NSError }
        var depth = 0
        while let current = next, depth < 8 {
            if current.domain == NSURLErrorDomain {
                let mapped = AppError.from(URLError(URLError.Code(rawValue: current.code)))
                switch mapped {
                case .noConnection, .timeout:
                    return mapped
                default:
                    break
                }
            }
            next = current.userInfo[NSUnderlyingErrorKey] as? NSError
            depth += 1
        }
        return .unknown(message: narrationStoppedMessage)
    }

    /// The second half of `handlePlaybackFailure`: tear down and report.
    ///
    /// Split out precisely because it must be callable when `player` is ALREADY nil. The
    /// refresh-retry above tears the player down before its async work, so its failure path
    /// cannot re-enter `handlePlaybackFailure` — that function's first line is
    /// `guard player != nil else { return }`, which would swallow the report entirely.
    private func surfacePlaybackFailure(_ error: Error?) {
        let appError = Self.narrationFailure(error)
        // Identify WHICH episode/URL died — a 404 on one Storage object is otherwise indistinguishable
        // from a general network outage in the logs.
        let nsError = error.map { $0 as NSError }
        let underlying = nsError?.userInfo[NSUnderlyingErrorKey] as? NSError
        print("""
        [AudioManager] playback failed — episode: \(currentEpisode?.id ?? "nil") \
        url: \(currentEpisode?.audioUrl ?? "nil") \
        message: \(appError.message) \
        domain: \(nsError?.domain ?? "nil") code: \(nsError?.code ?? 0) \
        underlying: \(underlying.map { "\($0.domain) \($0.code)" } ?? "nil") \
        raw: \(error.map { String(describing: $0) } ?? "nil")
        """)
        teardownPlayer()
        stopPlaybackTimer()
        stopSleepTimer()   // nothing is playing; don't burn a sleep countdown against dead audio
        playbackState = .error(appError.message)
        // The episode stays set (hasActiveEpisode keeps the player mounted for retry), but no audio
        // is flowing — let other apps have the session back until the user retries.
        deactivateAudioSession()

        // The mini player and the full player show the reason themselves. A screen whose only
        // control is the small square or the chat pill has no room for it, so say it once in a
        // toast: a Listen button that silently turned back into "play" read as broken. Never for an
        // episode that was only prepared: nobody asked for it.
        if hasStartedPlayback, currentEpisode != nil, !smallControlScreens.isEmpty, !showFullScreenPlayer {
            AppActions.shared.reportMutationFailure(appError, action: "play this narration")
        }
    }

    // MARK: - Playback Timer (Simulation)

    /// - Parameter speed: the speed to arm at. Pass it explicitly when calling from a
    ///   `@Published` observer — the publisher fires in `willSet`, so `self.playbackSpeed` is
    ///   still the PREVIOUS value at that point and reading it here arms the wrong interval.
    private func startPlaybackTimer(speed: PlaybackSpeed? = nil) {
        stopPlaybackTimer()

        let interval = 1.0 / (speed ?? playbackSpeed).rawValue
        playbackTimer = Timer.scheduledTimer(withTimeInterval: interval, repeats: true) { [weak self] _ in
            guard let self = self else { return }
            Task { @MainActor [weak self] in
                guard let self = self else { return }
                if self.currentTime < self.duration {
                    self.currentTime += 1
                } else {
                    self.handlePlaybackComplete()
                }
            }
        }
    }

    private func stopPlaybackTimer() {
        playbackTimer?.invalidate()
        playbackTimer = nil
    }

    private func handlePlaybackComplete() {
        stopPlaybackTimer()
        teardownPlayer()

        // An armed "End of episode" timer means STOP here — advancing the queue would be exactly the
        // "woke up three episodes later" failure the option exists to prevent.
        let stopAtEndOfEpisode = (sleepTimer == .endOfEpisode)
        if stopAtEndOfEpisode {
            sleepTimer = .off
            stopSleepTimer()
        }

        // Notify listeners that the episode completed naturally — not when a long drag put the
        // playhead at the end (see `endReachedBySeek`).
        let heardTheEnd = !endReachedBySeek
        if heardTheEnd, let episode = currentEpisode {
            playbackDidComplete.send(episode)
        }
        // Played (or dragged) to its end: the next Listen starts it over, not a tick before the end.
        if let episode = currentEpisode { forgetResumePoint(for: episode) }

        // Autoplay-next honors the user's setting (Settings → Playback); default on.
        let autoplayNext = UserDefaults.standard.object(forKey: "autoplay_next") as? Bool ?? true
        if !queue.isEmpty && !stopAtEndOfEpisode && autoplayNext {
            playNext()
        } else {
            playbackState = .paused
            // Suspends a minute sleep timer, as a user pause does (the selection and its time left
            // stay; `begin` / `resume` re-arm it). It kept counting after the narration ended.
            stopSleepTimer()
            currentTime = duration
            endReachedBySeek = false   // after the line above: its observers read it
            // Nothing further will play — release the session so other apps' audio can come back.
            deactivateAudioSession()
        }
    }

    // MARK: - History Management

    private func addToHistory(_ episode: AudioEpisode) {
        // Remove if already in history to avoid duplicates
        playbackHistory.removeAll { $0.id == episode.id }
        // Add to front
        playbackHistory.insert(episode, at: 0)
        // Keep only last 50 items
        if playbackHistory.count > 50 {
            playbackHistory = Array(playbackHistory.prefix(50))
        }
    }

    // MARK: - UI Actions

    /// Expand mini player to full screen
    func expandPlayer() {
        // The player covers the screen but not the keyboard, which floated over its controls.
        UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder),
                                        to: nil, from: nil, for: nil)
        withAnimation(.spring(response: 0.4, dampingFraction: 0.8)) {
            showFullScreenPlayer = true
        }
    }

    /// Collapse full screen player to mini player
    func collapsePlayer() {
        withAnimation(.spring(response: 0.4, dampingFraction: 0.8)) {
            showFullScreenPlayer = false
        }
    }

    /// Request (or release) compact mode for a given reason token. `isCompactMode` is true while ANY
    /// reason is active. A stable per-screen token makes appear/disappear and focus on/off idempotent
    /// and safe under nested presentation (e.g. asset → asset pushes).
    func setCompactMode(_ active: Bool, reason: String) {
        let was = !compactReasons.isEmpty
        if active { compactReasons.insert(reason) } else { compactReasons.remove(reason) }
        let now = !compactReasons.isEmpty
        guard now != was else { return }  // no-op: don't emit a redundant animation
        withAnimation(.spring(response: 0.3, dampingFraction: 0.85)) {
            isCompactMode = now
        }
    }

    func setSmallControlScreen(_ showing: Bool, token: String) {
        if showing { smallControlScreens.insert(token) } else { smallControlScreens.remove(token) }
    }
}

// MARK: - Environment Key
struct AudioManagerKey: EnvironmentKey {
    static let defaultValue: AudioManager = AudioManager.shared
}

extension EnvironmentValues {
    var audioManager: AudioManager {
        get { self[AudioManagerKey.self] }
        set { self[AudioManagerKey.self] = newValue }
    }
}

// MARK: - View Extension for Easy Access
extension View {
    func withAudioManager() -> some View {
        self.environmentObject(AudioManager.shared)
    }
}
