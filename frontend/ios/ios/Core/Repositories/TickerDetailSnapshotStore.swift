//
//  TickerDetailSnapshotStore.swift
//  ios
//
//  The last good LIVE answers of a stock's detail screen, kept on THIS device for THIS account,
//  so re-opening a ticker after a relaunch paints the cards at once — labelled "Updated <time>"
//  — while the live load runs exactly as before. One file per ticker, parts merged as they land.
//
//  It follows `AccountSnapshotStore`'s contract (owner fence, epoch fence, the 96 h window of
//  `AccountSnapshotPolicy`, one serial detached disk tail, the raw live response bytes decoded
//  back through the live DTOs) but is its own NON-generic type: that store writes one fixed
//  file holding one load's parts, while this one needs a file per ticker, parts that arrive at
//  different times with their own stamps, merge-writes and an LRU bound. The payload (decoded
//  parts + persist rules) lives in `TickerDetailSnapshot.swift`, which makes no file-system call.
//
//  ── PUBLIC API (`@MainActor`) ─────────────────────────────────────────────────────────────
//    TickerDetailSnapshotStore.shared
//    private(set) var epoch: Int        // capture BEFORE a request; pass to `save`
//    func bindLaunchOwner(ownerUserId: String?)   // AppState.configure. No I/O on main.
//    func bindOwner(_ userId: String)             // applyProfile / account switch
//    func prepare(ticker:entitlement:apiClient:) async -> TickerDetailSnapshot?   // disk only
//    func save(_ capture:, body:, capturedAt:, entitlement:, ticker:, epoch:)
//    func forget(ticker:epoch:)                   // a live "no such symbol": drop its file
//    func flushPending()                          // scene → .background
//    func clearForEndedSession()                  // discardDataForEndedSession only
//    @discardableResult func purgeCache() -> Task<Void, Never>?   // Settings › Clear Cache
//
//  ⚠️ OWNER-FENCED (auth.md §7). The files hold one account's view of a ticker, tier-shaped
//  parts included (the overview's Caydex estimate, holders' Congress segment). A session end
//  deletes the WHOLE directory; an account switch does too; Clear Cache does too.
//
//  ⚠️ NEVER IN THE APP GROUP. The directory is this app's own `Library/Caches` (not backed up,
//  not readable by the widget extension). A source-scan guard refuses any App Group token here.
//
//  ⚠️ NEVER A STALE PRICE AS LIVE. This store keeps bytes; what may be PAINTED from them is
//  decided by `TickerDetailSnapshot` and the ViewModel (quote-derived key stats, performance
//  periods and the analyst's current price are withheld until the live answer).
//

import Foundation
import OSLog
import UIKit

// File-scope and explicitly `nonisolated`: read from the detached disk tail, and the target
// defaults to MainActor isolation.
nonisolated private let tickerSnapshotLog = Logger(subsystem: "com.phan.caydex", category: "ticker-detail-snapshot")

// MARK: - Parts

/// The pieces of one ticker's snapshot. Raw values are the on-disk part names.
nonisolated enum TickerDetailSnapshotPart: String, CaseIterable, Sendable {
    case overview
    case earnings
    case growth
    case profitPower = "profit_power"
    case revenueBreakdown = "revenue_breakdown"
    case healthCheck = "health_check"
    case signalOfConfidence = "signal_of_confidence"
    case holders
    case analyst
    case technical

    /// Byte cap of one part's body. Plain products, several times the largest real body.
    var cap: Int {
        switch self {
        case .overview, .holders: return 2 * 1024 * 1024
        case .earnings: return 1024 * 1024
        case .growth: return 512 * 1024
        case .profitPower, .revenueBreakdown, .healthCheck, .signalOfConfidence, .analyst: return 256 * 1024
        case .technical: return 64 * 1024
        }
    }

    /// The server shapes these by plan (`gate_caydex_estimate`, `get_holders_for_tier`): one
    /// is painted only under the plan it was fetched for, and never saved without a plan.
    var isTierShaped: Bool {
        self == .overview || self == .holders
    }

    /// The six Financials sections, earnings first.
    static let financialSections: [TickerDetailSnapshotPart] = [
        .earnings, .growth, .profitPower, .revenueBreakdown, .healthCheck, .signalOfConfidence,
    ]
}

// MARK: - Policy

nonisolated enum TickerDetailSnapshotPolicy {
    static let name = "ticker-detail-snapshot"
    /// `Library/Caches/<directoryName>`.
    static let directoryName = "TickerDetailSnapshot"
    /// Bump with any change to the envelope, the part set or a persist rule. A bump needs no
    /// cleanup step: every file is `<hex>.v<N>.plist` and the prune deletes other versions.
    static let schemaVersion = 1
    /// LRU bounds, newest first by modification date.
    static let maxTickers = 20
    static let maxDirectoryBytes = 32 * 1024 * 1024
    /// Saves landing within this window are written as ONE merge per ticker.
    static let flushDelayNanoseconds: UInt64 = 1_500_000_000

    /// The whole file: every part at its cap, plus the plist envelope.
    static var maxFileBytes: Int {
        TickerDetailSnapshotPart.allCases.reduce(0) { $0 + $1.cap } + AccountSnapshotPolicy.envelopeOverheadBytes
    }

    /// Trimmed + uppercased, 1...16 of [A-Z0-9.-]; anything else is never snapshotted.
    static func normalizedTicker(_ raw: String) -> String? {
        let t = raw.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard (1...16).contains(t.count) else { return nil }
        let allowed = Set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-")
        guard t.allSatisfy({ allowed.contains($0) }) else { return nil }
        return t
    }

    /// `<hex of the UTF-8 ticker>.v<schema>.plist` — no raw ticker in a path, no traversal.
    static func fileName(ticker: String) -> String {
        let hex = ticker.utf8.map { String(format: "%02x", $0) }.joined()
        return "\(hex).v\(schemaVersion).plist"
    }

    /// The file suffix every current file carries; the prune deletes anything else.
    static var fileSuffix: String { ".v\(schemaVersion).plist" }
}

// MARK: - Directory

/// Where the files live, resolved only when a disk operation runs. The store holds this, not
/// a URL, so creating `.shared` on the main actor asks the file system nothing.
nonisolated struct TickerDetailSnapshotDirectory: Sendable {
    /// `Library/Caches/TickerDetailSnapshot`, or nil when the sandbox has no Caches directory.
    /// Disk tail only — a file-system call.
    func resolve() -> URL? {
        #if DEBUG
        dispatchPrecondition(condition: .notOnQueue(.main))
        #endif
        return FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first?
            .appendingPathComponent(TickerDetailSnapshotPolicy.directoryName, isDirectory: true)
    }
}

// MARK: - Envelope

/// One part as stored: the exact live response bytes and their stamps.
nonisolated struct TickerDetailSnapshotPartRecord: Codable, Sendable {
    /// The exact live response body.
    let body: Data
    /// min(when this device received it, the server's build time `as_of`). The label and the
    /// 96 h window read this — a stale-while-revalidate serve is never labelled "just now".
    let stampedAt: Date
    /// The plan (`UserTier` raw value) the answer was fetched under. Required for a
    /// tier-shaped part; nil for the others.
    let entitlement: String?
}

/// The on-disk record of one ticker. Binary plist, so each body is raw bytes (no base64).
nonisolated struct TickerDetailSnapshotEnvelope: Codable, Sendable {
    let schemaVersion: Int
    /// Lowercased. Compared against the bound owner on every read.
    let ownerUserId: String
    /// The normalized ticker the file belongs to.
    let ticker: String
    /// Keyed by `TickerDetailSnapshotPart.rawValue`.
    var parts: [String: TickerDetailSnapshotPartRecord]
}

/// What one read found. A READ failure (data protection before first unlock) is kept apart
/// from a CORRUPT file: only the second is grounds to delete.
nonisolated enum TickerDetailSnapshotReadOutcome: Sendable {
    case missing
    case readFailed(String)
    case corrupt(String)
    case envelope(TickerDetailSnapshotEnvelope)
}

/// What identifies one version of a ticker's file: its modification date and size. A discard
/// decided from a read deletes the file only while it is still the version that was read.
nonisolated struct TickerDetailSnapshotFileStamp: Equatable, Sendable {
    let modified: Date
    let size: Int
}

// MARK: - Disk

/// The file I/O, all synchronous and run ONLY on the store's detached disk tail.
nonisolated enum TickerDetailSnapshotDisk {

    static func read(ticker: String, in directory: TickerDetailSnapshotDirectory) -> TickerDetailSnapshotReadOutcome {
        guard let dir = directory.resolve() else { return .missing }
        let url = dir.appendingPathComponent(TickerDetailSnapshotPolicy.fileName(ticker: ticker), isDirectory: false)
        guard FileManager.default.fileExists(atPath: url.path) else { return .missing }
        let bytes: Data
        do {
            bytes = try Data(contentsOf: url)
        } catch {
            return .readFailed("\(type(of: error)): \(error)")
        }
        let cap = TickerDetailSnapshotPolicy.maxFileBytes
        guard bytes.count <= cap else {
            return .corrupt("file is \(bytes.count) bytes, over the \(cap)-byte cap")
        }
        do {
            return .envelope(try PropertyListDecoder().decode(TickerDetailSnapshotEnvelope.self, from: bytes))
        } catch {
            return .corrupt("envelope decode failed — \(type(of: error)): \(error)")
        }
    }

    /// Why `envelope` must not be shown to `owner` for `ticker`, or nil when it may.
    static func rejection(of envelope: TickerDetailSnapshotEnvelope, owner: String, ticker: String) -> String? {
        if envelope.schemaVersion != TickerDetailSnapshotPolicy.schemaVersion {
            return "schema \(envelope.schemaVersion), expected \(TickerDetailSnapshotPolicy.schemaVersion)"
        }
        if AccountSnapshotPolicy.normalizedOwner(envelope.ownerUserId) != owner {
            return "owned by another account"
        }
        if envelope.ticker != ticker {
            return "holds another ticker"
        }
        for (name, record) in envelope.parts {
            guard let part = TickerDetailSnapshotPart(rawValue: name) else {
                return "unknown part \(name)"
            }
            if record.body.isEmpty || record.body.count > part.cap {
                return "part \(name) is \(record.body.count) bytes (cap \(part.cap))"
            }
        }
        return nil
    }

    /// Read the ticker's file, keep it only if it is this owner's, apply `upserts` (a part is
    /// replaced only by one stamped no earlier) and `removals`, drop parts outside the display
    /// window, then write it back — or delete it when no part is left — and prune.
    static func merge(
        ticker: String, owner: String,
        upserts: [String: TickerDetailSnapshotPartRecord], removals: Set<String>,
        in directory: TickerDetailSnapshotDirectory
    ) {
        guard let dir = directory.resolve() else {
            tickerSnapshotLog.warning("ticker-detail-snapshot: no Caches directory — not written")
            return
        }
        let url = dir.appendingPathComponent(TickerDetailSnapshotPolicy.fileName(ticker: ticker), isDirectory: false)
        var parts: [String: TickerDetailSnapshotPartRecord] = [:]
        if case .envelope(let existing) = read(ticker: ticker, in: directory),
           rejection(of: existing, owner: owner, ticker: ticker) == nil {
            parts = existing.parts
        }
        for (name, record) in upserts {
            if let old = parts[name], old.stampedAt > record.stampedAt { continue }
            parts[name] = record
        }
        for name in removals { parts.removeValue(forKey: name) }
        let now = Date()
        parts = parts.filter { AccountSnapshotPolicy.isDisplayable(savedAt: $0.value.stampedAt, now: now) }
        let fm = FileManager.default
        if parts.isEmpty {
            if fm.fileExists(atPath: url.path) {
                do {
                    try fm.removeItem(at: url)
                } catch {
                    let detail = "\(type(of: error)): \(error)"
                    tickerSnapshotLog.warning("ticker-detail-snapshot: delete failed — \(detail, privacy: .public)")
                }
            }
            return
        }
        let envelope = TickerDetailSnapshotEnvelope(
            schemaVersion: TickerDetailSnapshotPolicy.schemaVersion, ownerUserId: owner, ticker: ticker, parts: parts
        )
        do {
            let encoder = PropertyListEncoder()
            encoder.outputFormat = .binary
            let bytes = try encoder.encode(envelope)
            try fm.createDirectory(at: dir, withIntermediateDirectories: true)
            try bytes.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
            tickerSnapshotLog.debug("ticker-detail-snapshot: saved \(bytes.count, privacy: .public) bytes, \(parts.count, privacy: .public) part(s)")
        } catch {
            let detail = "\(type(of: error)): \(error)"
            tickerSnapshotLog.warning("ticker-detail-snapshot: write failed — \(detail, privacy: .public)")
            return
        }
        prune(dir: dir)
    }

    /// The current version of `ticker`'s file, or nil when there is none (or it cannot be
    /// stat-ed).
    static func fileStamp(ticker: String, in directory: TickerDetailSnapshotDirectory) -> TickerDetailSnapshotFileStamp? {
        guard let dir = directory.resolve() else { return nil }
        let url = dir.appendingPathComponent(TickerDetailSnapshotPolicy.fileName(ticker: ticker), isDirectory: false)
        guard let values = try? url.resourceValues(forKeys: [.contentModificationDateKey, .fileSizeKey]),
              let modified = values.contentModificationDate, let size = values.fileSize else { return nil }
        return TickerDetailSnapshotFileStamp(modified: modified, size: size)
    }

    /// Deletes `ticker`'s file. With `ifStamp`, only while the file is still that version: a
    /// merge that rewrote it since (a live save racing the discard) keeps its new file.
    static func deleteTicker(
        _ ticker: String, in directory: TickerDetailSnapshotDirectory,
        ifStamp expected: TickerDetailSnapshotFileStamp? = nil
    ) {
        guard let dir = directory.resolve() else { return }
        let url = dir.appendingPathComponent(TickerDetailSnapshotPolicy.fileName(ticker: ticker), isDirectory: false)
        let fm = FileManager.default
        guard fm.fileExists(atPath: url.path) else { return }
        if let expected, fileStamp(ticker: ticker, in: directory) != expected {
            tickerSnapshotLog.info("ticker-detail-snapshot: discard skipped — the file was rewritten since it was read")
            return
        }
        do {
            try fm.removeItem(at: url)
            tickerSnapshotLog.info("ticker-detail-snapshot: one ticker's file deleted")
        } catch {
            let detail = "\(type(of: error)): \(error)"
            tickerSnapshotLog.warning("ticker-detail-snapshot: delete failed — \(detail, privacy: .public)")
        }
    }

    /// Removes the WHOLE directory: every ticker, every schema version.
    static func deleteAll(in directory: TickerDetailSnapshotDirectory) {
        guard let dir = directory.resolve() else { return }
        let fm = FileManager.default
        guard fm.fileExists(atPath: dir.path) else { return }
        do {
            try fm.removeItem(at: dir)
            tickerSnapshotLog.info("ticker-detail-snapshot: every file deleted")
        } catch {
            // Logged, not retried: the next read re-checks owner and schema and deletes again.
            let detail = "\(type(of: error)): \(error)"
            tickerSnapshotLog.warning("ticker-detail-snapshot: delete-all failed — \(detail, privacy: .public)")
        }
    }

    /// Deletes files of another schema and files past the display window, then keeps the
    /// newest `maxTickers` files within `maxDirectoryBytes`.
    private static func prune(dir: URL) {
        let fm = FileManager.default
        let keys: [URLResourceKey] = [.contentModificationDateKey, .fileSizeKey]
        guard let urls = try? fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: keys) else { return }
        let now = Date()
        var current: [(url: URL, date: Date, size: Int)] = []
        for url in urls {
            let values = try? url.resourceValues(forKeys: Set(keys))
            let date = values?.contentModificationDate ?? .distantPast
            let size = values?.fileSize ?? 0
            if !url.lastPathComponent.hasSuffix(TickerDetailSnapshotPolicy.fileSuffix)
                || now.timeIntervalSince(date) > AccountSnapshotPolicy.maxDisplayAge {
                try? fm.removeItem(at: url)
                continue
            }
            current.append((url, date, size))
        }
        current.sort { $0.date > $1.date }
        var kept = 0
        var bytes = 0
        var removed = 0
        for file in current {
            if kept < TickerDetailSnapshotPolicy.maxTickers,
               bytes + file.size <= TickerDetailSnapshotPolicy.maxDirectoryBytes {
                kept += 1
                bytes += file.size
            } else {
                try? fm.removeItem(at: file.url)
                removed += 1
            }
        }
        if removed > 0 {
            tickerSnapshotLog.info("ticker-detail-snapshot: pruned \(removed, privacy: .public) least-recent file(s)")
        }
    }
}

// MARK: - Store

@MainActor
final class TickerDetailSnapshotStore {

    static let shared = TickerDetailSnapshotStore(persistsToDisk: true)

    /// Bumped by every change of WHO the store serves (another owner, a session end) and by a
    /// purge. A load captures it before its request; `save` refuses a stale capture, and a
    /// read that started under an older epoch publishes nothing.
    private(set) var epoch = 0
    private var boundOwner: String?
    /// Saves waiting for their ticker's one merge write, with the epoch they were taken under.
    private var pending: [String: (epoch: Int, parts: [String: TickerDetailSnapshotPartRecord])] = [:]
    private var flushTasks: [String: Task<Void, Never>] = [:]
    /// One in-flight read per ticker; a second `prepare` joins it.
    private var readTasks: [String: Task<TickerDetailSnapshot?, Never>] = [:]
    /// The last queued disk operation. Every read, write and delete awaits its predecessor.
    private var diskTail: Task<Void, Never>?
    /// nil = memory only (previews, DEBUG screenshot mode): nothing is read or written.
    private let directory: TickerDetailSnapshotDirectory?

    init(persistsToDisk: Bool) {
        let dir = persistsToDisk ? TickerDetailSnapshotDirectory() : nil
        #if DEBUG
        directory = StoreScreenshotMode.isOn ? nil : dir
        #else
        directory = dir
        #endif
    }

    // Written out on purpose (ios-swiftui.md): an implicit deinit inferred @MainActor is the
    // Swift 6.3 -O optimizer crash for a GENERIC class; this one is not generic, but making it
    // generic later must not reintroduce that crash. App-lifetime singleton: never runs.
    nonisolated deinit {}

    // MARK: - Owner

    /// Launch: bind the stored credential's owner WITHOUT reading anything. No credential →
    /// nobody's ticker snapshots may stay on this device.
    func bindLaunchOwner(ownerUserId: String?) {
        let owner = AccountSnapshotPolicy.normalizedOwner(ownerUserId)
        if owner != boundOwner {
            epoch &+= 1
            dropPending()
        }
        boundOwner = owner
        if owner == nil {
            enqueueDeleteAll()
            tickerSnapshotLog.info("ticker-detail-snapshot: no stored credential at launch — every file deleted")
        }
    }

    /// The signed-in account is now `userId`. Another owner than the bound one voids every
    /// captured epoch and deletes every file.
    func bindOwner(_ userId: String) {
        let owner = AccountSnapshotPolicy.normalizedOwner(userId)
        guard owner != boundOwner else { return }
        epoch &+= 1
        dropPending()
        boundOwner = owner
        enqueueDeleteAll()
        tickerSnapshotLog.info("ticker-detail-snapshot: bound to a new account — previous snapshots dropped")
    }

    // MARK: - Read

    /// The bound owner's snapshot of `ticker`, decoded through the live DTOs, or nil. Disk only
    /// — never a request — and single-flight per ticker. Parts outside the display window, or
    /// that this build would not save now, are left out; a tier-shaped part fetched under
    /// another plan than `entitlement` (or with no known plan) is left out too.
    func prepare(ticker raw: String, entitlement: String?, apiClient: APIClient = .shared) async -> TickerDetailSnapshot? {
        guard let ticker = TickerDetailSnapshotPolicy.normalizedTicker(raw),
              let owner = boundOwner, let directory else { return nil }
        let task: Task<TickerDetailSnapshot?, Never>
        if let running = readTasks[ticker] {
            task = running
        } else {
            flush(ticker: ticker)
            let readEpoch = epoch
            task = Task { [weak self] in
                guard let self else { return nil }
                let result = await self.readAndDecode(
                    ticker: ticker, owner: owner, readEpoch: readEpoch, directory: directory, apiClient: apiClient
                )
                self.readTasks[ticker] = nil
                return result
            }
            readTasks[ticker] = task
        }
        guard let snapshot = await task.value else { return nil }
        // Re-checked for THIS caller: a joiner may come after a session change.
        guard boundOwner == owner else { return nil }
        return snapshot.filteringTier(entitlement: entitlement, now: Date())
    }

    private func readAndDecode(
        ticker: String, owner: String, readEpoch: Int,
        directory: TickerDetailSnapshotDirectory, apiClient: APIClient
    ) async -> TickerDetailSnapshot? {
        let (outcome, readStamp) = await readOnDiskTail(ticker: ticker, directory: directory)
        guard epoch == readEpoch, boundOwner == owner else {
            tickerSnapshotLog.info("ticker-detail-snapshot: read superseded — ignored")
            return nil
        }
        let envelope: TickerDetailSnapshotEnvelope
        switch outcome {
        case .missing:
            return nil
        case .readFailed(let reason):
            // Kept: a read refused by data protection says nothing about the file.
            tickerSnapshotLog.warning("ticker-detail-snapshot: read failed, file kept — \(reason, privacy: .public)")
            return nil
        case .corrupt(let reason):
            tickerSnapshotLog.warning("ticker-detail-snapshot: discarding a file — \(reason, privacy: .public)")
            enqueueDelete(ticker: ticker, ifStamp: readStamp)
            return nil
        case .envelope(let read):
            envelope = read
        }
        if let reason = TickerDetailSnapshotDisk.rejection(of: envelope, owner: owner, ticker: ticker) {
            tickerSnapshotLog.warning("ticker-detail-snapshot: discarding a file — \(reason, privacy: .public)")
            enqueueDelete(ticker: ticker, ifStamp: readStamp)
            return nil
        }
        do {
            let snapshot = try await TickerDetailSnapshot.decode(
                ticker: ticker, records: envelope.parts, apiClient: apiClient
            )
            guard epoch == readEpoch, boundOwner == owner else {
                tickerSnapshotLog.info("ticker-detail-snapshot: decode superseded — ignored")
                return nil
            }
            return snapshot
        } catch {
            // A body this build can no longer decode: the file is discarded, never shown.
            let detail = "\(type(of: error)): \(error)"
            tickerSnapshotLog.warning("ticker-detail-snapshot: decode failed, file discarded — \(detail, privacy: .public)")
            if epoch == readEpoch, boundOwner == owner {
                enqueueDelete(ticker: ticker, ifStamp: readStamp)
            }
            return nil
        }
    }

    // MARK: - Write

    /// Persist one LIVE answer. `epoch` is the value the caller captured BEFORE its request;
    /// `capturedAt` is when the response arrived; `entitlement` the plan it was fetched under.
    func save(
        _ capture: TickerDetailSnapshotCapture, body: Data?, capturedAt: Date,
        entitlement: String?, ticker raw: String, epoch captured: Int
    ) {
        let part = capture.part
        let partName = part.rawValue
        guard let body else { return }   // a cache hit: nothing new to keep
        guard captured == epoch else {
            tickerSnapshotLog.info("ticker-detail-snapshot: \(partName, privacy: .public) refused — the account changed while it was in flight")
            return
        }
        guard boundOwner != nil else {
            tickerSnapshotLog.info("ticker-detail-snapshot: \(partName, privacy: .public) refused — no account bound")
            return
        }
        guard let ticker = TickerDetailSnapshotPolicy.normalizedTicker(raw) else { return }
        guard !Task.isCancelled else { return }
        if part.isTierShaped, entitlement == nil {
            tickerSnapshotLog.info("ticker-detail-snapshot: \(partName, privacy: .public) refused — no known plan for a plan-shaped answer")
            return
        }
        if part.isTierShaped, let problem = TickerDetailSnapshot.tierShapeProblem(capture, entitlement: entitlement) {
            tickerSnapshotLog.info("ticker-detail-snapshot: \(partName, privacy: .public) not kept — \(problem, privacy: .public)")
            return
        }
        if let problem = capture.persistProblem(ticker: ticker) {
            // A degraded / partial / incomplete answer is never kept, and never replaces the
            // part already kept (it stays the better copy).
            tickerSnapshotLog.info("ticker-detail-snapshot: \(partName, privacy: .public) not kept — \(problem, privacy: .public)")
            return
        }
        guard !body.isEmpty, body.count <= part.cap else {
            let size = body.count
            tickerSnapshotLog.warning("ticker-detail-snapshot: \(partName, privacy: .public) refused — \(size, privacy: .public) bytes (cap \(part.cap, privacy: .public))")
            return
        }
        let stampedAt = TickerDetailSnapshot.stamp(capturedAt: capturedAt, asOf: capture.asOf)
        guard AccountSnapshotPolicy.isDisplayable(savedAt: stampedAt, now: Date()) else {
            tickerSnapshotLog.info("ticker-detail-snapshot: \(partName, privacy: .public) not kept — built outside the display window")
            return
        }
        let record = TickerDetailSnapshotPartRecord(
            body: body, stampedAt: stampedAt, entitlement: part.isTierShaped ? entitlement : nil
        )
        var batch = pending[ticker] ?? (epoch: epoch, parts: [:])
        if batch.epoch != epoch { batch = (epoch: epoch, parts: [:]) }
        batch.parts[partName] = record
        pending[ticker] = batch
        scheduleFlush(ticker: ticker)
    }

    /// The live load said this symbol does not exist: its file goes.
    func forget(ticker raw: String, epoch captured: Int) {
        guard captured == epoch, let ticker = TickerDetailSnapshotPolicy.normalizedTicker(raw) else { return }
        pending[ticker] = nil
        flushTasks.removeValue(forKey: ticker)?.cancel()
        enqueueDelete(ticker: ticker)
    }

    /// Write every waiting batch now (the app is going to the background).
    ///
    /// Held open by a background-task assertion until the disk tail (this flush's merges and
    /// anything queued before them) has landed: the merges run on a `.utility` detached task,
    /// and a process suspended before it ran, then killed (jetsam, a swipe-away), lost that
    /// visit's parts — the batch had already left `pending`, so nothing tried again. Same
    /// shape as `Analytics.flushNow()`.
    func flushPending() {
        guard !pending.isEmpty else { return }
        for ticker in Array(pending.keys) {
            flush(ticker: ticker)
        }
        guard let tail = diskTail else { return }
        Task { @MainActor in
            let app = UIApplication.shared
            var assertion: UIBackgroundTaskIdentifier = .invalid
            assertion = app.beginBackgroundTask(withName: "caydex.ticker-snapshot.flush") {
                guard assertion != .invalid else { return }
                app.endBackgroundTask(assertion)
                assertion = .invalid
            }
            await tail.value
            guard assertion != .invalid else { return }
            app.endBackgroundTask(assertion)
            assertion = .invalid
        }
    }

    private func scheduleFlush(ticker: String) {
        guard flushTasks[ticker] == nil else { return }
        flushTasks[ticker] = Task { [weak self] in
            try? await Task.sleep(nanoseconds: TickerDetailSnapshotPolicy.flushDelayNanoseconds)
            guard let self, !Task.isCancelled else { return }
            self.flushTasks[ticker] = nil
            self.flush(ticker: ticker)
        }
    }

    private func flush(ticker: String) {
        flushTasks.removeValue(forKey: ticker)?.cancel()
        guard let batch = pending.removeValue(forKey: ticker) else { return }
        guard batch.epoch == epoch, let owner = boundOwner, let directory else { return }
        let upserts = batch.parts
        enqueue(priority: .utility) {
            TickerDetailSnapshotDisk.merge(ticker: ticker, owner: owner, upserts: upserts, removals: [], in: directory)
        }
    }

    // MARK: - Clear

    /// The session ended (auth.md §7). Unbinds — nothing is shown or saved until an owner is
    /// bound again — and deletes every file.
    func clearForEndedSession() {
        epoch &+= 1
        boundOwner = nil
        dropPending()
        enqueueDeleteAll()
        tickerSnapshotLog.info("ticker-detail-snapshot: cleared for the ended session")
    }

    /// Settings › Clear Cache: deletes every file but keeps the binding, so the next live load
    /// saves afresh. Returns the queued delete so the caller can wait for it to land.
    @discardableResult
    func purgeCache() -> Task<Void, Never>? {
        epoch &+= 1
        dropPending()
        enqueueDeleteAll()
        return diskTail
    }

    private func dropPending() {
        pending.removeAll()
        for task in flushTasks.values { task.cancel() }
        flushTasks.removeAll()
    }

    // MARK: - Disk tail

    private func enqueue(priority: TaskPriority, _ operation: @escaping @Sendable () -> Void) {
        let previous = diskTail
        diskTail = Task.detached(priority: priority) {
            await previous?.value
            operation()
        }
    }

    /// `ifStamp`: delete only the version a read found unusable (see `deleteTicker`).
    private func enqueueDelete(ticker: String, ifStamp stamp: TickerDetailSnapshotFileStamp? = nil) {
        guard let directory else { return }
        enqueue(priority: .utility) { TickerDetailSnapshotDisk.deleteTicker(ticker, in: directory, ifStamp: stamp) }
    }

    private func enqueueDeleteAll() {
        guard let directory else { return }
        enqueue(priority: .utility) { TickerDetailSnapshotDisk.deleteAll(in: directory) }
    }

    /// The read, ordered behind anything already queued and ahead of anything after it, with
    /// the version of the file it read (for a later discard).
    private func readOnDiskTail(
        ticker: String, directory: TickerDetailSnapshotDirectory
    ) async -> (TickerDetailSnapshotReadOutcome, TickerDetailSnapshotFileStamp?) {
        let previous = diskTail
        let read = Task.detached(priority: .userInitiated) { () -> (TickerDetailSnapshotReadOutcome, TickerDetailSnapshotFileStamp?) in
            await previous?.value
            let stamp = TickerDetailSnapshotDisk.fileStamp(ticker: ticker, in: directory)
            return (TickerDetailSnapshotDisk.read(ticker: ticker, in: directory), stamp)
        }
        diskTail = Task.detached(priority: .utility) { _ = await read.value }
        return await read.value
    }
}
