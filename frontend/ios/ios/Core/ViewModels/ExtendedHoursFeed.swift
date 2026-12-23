//
//  ExtendedHoursFeed.swift
//  ios
//
//  One per detail ViewModel (stock, ETF, index, commodity — never crypto). Fetches the
//  pre-market / after-hours print and the last session's after-hours bars
//  (`GET /{asset}/{symbol}/extended-hours`) and keeps them current while the screen is up:
//
//    - pre-market / after-hours: every 60 s (the backend's own cache TTL; bars land every
//      5 min, every minute on a 1-minute chart's own read)
//    - closed (overnight, weekends, holidays, after a half-day bell): every 5 min
//    - the regular session: no request at all, and the value is CLEARED — the big number
//      already is the latest trade. Checked locally once a minute, so the first after-hours
//      read lands within a minute of the bell.
//
//  Decoration under the header, never a blocker: a failure keeps the last good value and
//  logs; nothing is shown to the user. An older backend without the route (404) is quiet.
//

import Foundation
import os

@MainActor
final class ExtendedHoursFeed {
    /// Called on every change of `snapshot` (the owning ViewModel republishes it).
    var onChange: ((ExtendedHoursSnapshot?) -> Void)?

    private(set) var snapshot: ExtendedHoursSnapshot? {
        didSet {
            if snapshot != oldValue { onChange?(snapshot) }
        }
    }

    /// Called when the 24-hour chart's inputs change (stocks only; never for the others).
    var onOvernightChange: ((_ isOffered: Bool, _ bars: OvernightBars?) -> Void)?
    /// The server's switch: may this screen offer the 24-hour chart? False until it says so.
    private(set) var offersOvernight = false
    private(set) var overnightBars: OvernightBars?

    private let asset: ChartHistoryAsset
    private let symbol: String
    private let apiClient: APIClient
    private let log = Logger(subsystem: "com.caydex.ios", category: "ExtendedHours")

    private var loop: Task<Void, Never>?
    /// Bumped by every start / stop / interval change: an answer for an older epoch is
    /// dropped, so a slow reply can never land on a stopped screen or under a new interval.
    private var epoch = 0
    private var interval: String = ChartInterval.fiveMin.rawValue
    /// The 24-hour chart is on screen: ask for the night's bars with every read.
    private var wantsOvernightBars = false
    /// The regular session's one read was answered (`readDuringSession`).
    private var sessionReadDone = false
    /// One "route missing" log per feed, not one per minute.
    private var loggedMissingRoute = false

    static let liveCadenceNanos: UInt64 = 60_000_000_000
    static let closedCadenceNanos: UInt64 = 300_000_000_000
    /// The night session: the backend refreshes it every 5 minutes, so asking every 2 keeps
    /// the line within about 7 of FMP.
    static let nightCadenceNanos: UInt64 = 120_000_000_000

    init(asset: ChartHistoryAsset, symbol: String, apiClient: APIClient = .shared) {
        // A coin trades round the clock: there is no extended session to show.
        // (The backend answers a coin empty anyway; this catches a wiring mistake in DEBUG.)
        assert(asset != .crypto, "ExtendedHoursFeed is never built for crypto")
        self.asset = asset
        self.symbol = symbol
        self.apiClient = apiClient
    }

    /// The interval to fold the tail into: the 1D chart's intraday interval, else 5 minutes
    /// (the header line needs no bars, and 5 minutes is the backend's native read).
    static func tailInterval(range: ChartTimeRange, interval: ChartInterval?) -> String {
        guard range == .oneDay, let interval, interval.minutes != nil else {
            return ChartInterval.fiveMin.rawValue
        }
        return interval.rawValue
    }

    /// The bar size an OLDER server (before 2026-12-22, no `bar_interval`) answered a requested
    /// interval with: never finer than its 5-minute read, so "1min" came back as 5-minute bars.
    static func foldedInterval(_ requested: String) -> String {
        requested == ChartInterval.oneMin.rawValue ? ChartInterval.fiveMin.rawValue : requested
    }

    /// What the answer's bars ARE, which is what they are stamped with (the chart merges a tail
    /// or a night only into bars of the same size: `AfterHoursTail.accepted`,
    /// `OvernightBars.placement`). The server says so (`bar_interval`: a 1-minute chart gets a
    /// 1-minute read since 2026-12-22); an older server's silence means its 5-minute fold.
    /// Stamped "1min" by guess, 5-minute bars passed on a 1-minute chart and every indicator
    /// ran across two bar sizes (MA20 at the first tail bar spanned 68 minutes; MATH-1).
    static func stampedInterval(requested: String, barInterval: String?) -> String {
        barInterval ?? foldedInterval(requested)
    }

    /// Starts (or restarts) the loop: one read now, then on the cadence above.
    func start(interval: String) {
        self.interval = interval
        sessionReadDone = false
        epoch += 1
        let myEpoch = epoch
        loop?.cancel()
        loop = Task { [weak self] in
            while !Task.isCancelled {
                guard let self, self.epoch == myEpoch else { return }
                let status = MarketHoursUtil.liveSessionStatus()
                if case .open? = status {
                    self.snapshot = nil
                    await self.readDuringSession(epoch: myEpoch)
                    try? await Task.sleep(nanoseconds: Self.liveCadenceNanos)
                    continue
                }
                self.sessionReadDone = false
                await self.fetchOnce(epoch: myEpoch)
                let night = self.offersOvernight && MarketHoursUtil.isNightSessionOpen()
                let quiet = night ? Self.nightCadenceNanos : Self.closedCadenceNanos
                let cadence = status == nil ? quiet : Self.liveCadenceNanos
                try? await Task.sleep(nanoseconds: cadence)
            }
        }
    }

    /// Starts the loop unless it already runs (then only follows the interval): the load and
    /// the live-price arm both call this, and the second must not cost a second read.
    func resume(interval: String) {
        if loop == nil {
            start(interval: interval)
        } else {
            setInterval(interval)
        }
    }

    /// The chart's interval changed: refetch at once (every interval is its own bar size; a
    /// 1-minute chart even has its own read). An answer still in flight for the old interval
    /// is dropped by the epoch `start` bumps.
    func setInterval(_ interval: String) {
        guard interval != self.interval else { return }
        if loop == nil {
            self.interval = interval
            return
        }
        start(interval: interval)
    }

    /// The 24-hour chart turned on or off. On, the bars are read at once.
    func setWantsOvernightBars(_ wants: Bool) {
        guard wants != wantsOvernightBars else { return }
        wantsOvernightBars = wants
        if wants, loop != nil { start(interval: interval) }
    }

    /// In the regular session there is no print to show, but a stock screen still needs to know
    /// whether the 24-hour chart exists and, while it is on, last night's bars. That night is
    /// over, so ONE answered read per session is enough; a failed one is tried again next minute.
    private func readDuringSession(epoch myEpoch: Int) async {
        guard asset == .stocks, !sessionReadDone, !offersOvernight || wantsOvernightBars else { return }
        if await fetchOnce(epoch: myEpoch) { sessionReadDone = true }
    }

    private func publishOvernight(isOffered: Bool, bars: OvernightBars?) {
        guard asset == .stocks, isOffered != offersOvernight || bars != overnightBars else { return }
        offersOvernight = isOffered
        overnightBars = bars
        onOvernightChange?(isOffered, bars)
    }

    /// Stops the loop and drops any answer still in flight. Keeps the last value: the header
    /// keeps its line while the screen is covered, and `start` refreshes it on return.
    func stop() {
        epoch += 1
        loop?.cancel()
        loop = nil
    }

    /// One read. True when it was answered (an older backend's 404 is an answer).
    @discardableResult
    private func fetchOnce(epoch myEpoch: Int) async -> Bool {
        let requested = interval
        do {
            let dto = try await apiClient.request(
                endpoint: .getExtendedHours(asset: asset, symbol: symbol, interval: requested,
                                            overnight: wantsOvernightBars),
                responseType: ExtendedHoursResponseDTO.self
            )
            guard !Task.isCancelled, myEpoch == epoch else { return false }
            if dto.droppedBarCount > 0 {
                log.warning("extended-hours \(self.symbol, privacy: .public): dropped \(dto.droppedBarCount) undecodable tail bars (contract drift?)")
            }
            if dto.session != nil, ExtendedSession(rawValue: dto.session ?? "") == nil {
                log.warning("extended-hours \(self.symbol, privacy: .public): unknown session \(dto.session ?? "", privacy: .public) — line hidden")
            }
            // Stamp what the bars ARE, not what was asked (`stampedInterval`).
            let stamped = Self.stampedInterval(requested: requested, barInterval: dto.barInterval)
            if let served = dto.barInterval, served != requested {
                log.warning("extended-hours \(self.symbol, privacy: .public): asked \(requested, privacy: .public), served \(served, privacy: .public) bars — tail not drawn on this chart")
            }
            snapshot = ExtendedHoursSnapshot(dto: dto, interval: stamped)
            publishOvernight(isOffered: dto.overnightEnabled,
                             bars: OvernightBars(dto: dto, interval: stamped))
            return true
        } catch {
            // APIClient wraps a cancel into `.networkError`; a cancelled read is not a failure.
            guard !Task.isCancelled, myEpoch == epoch else { return false }
            if case APIError.notFound = error {
                if !loggedMissingRoute {
                    loggedMissingRoute = true
                    log.info("extended-hours \(self.symbol, privacy: .public): route not found (older backend) — no line")
                }
                snapshot = nil
                return true
            }
            // Keep the last good value: a blip must not blink the line away.
            let appError = AppError.from(error)
            log.warning("extended-hours \(self.symbol, privacy: .public) [\(self.asset.rawValue, privacy: .public)] failed: \(appError.message, privacy: .public)")
            return false
        }
    }
}
