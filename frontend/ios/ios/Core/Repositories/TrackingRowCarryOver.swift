//
//  TrackingRowCarryOver.swift
//  ios
//
//  What a Holdings row may keep when a new answer comes without it.
//
//  `GET /tracking/assets` answers at its time budget and says `complete: false` when a slow
//  per-ticker read was still running: that row comes without its sparkline, or without its
//  extended-hours chip, and the app re-asks a few seconds later (`scheduleFeedCatchUp`). The
//  answer replaces every row, so a line that was already on screen went blank until the re-ask
//  landed. Here the blank takes back what the row was showing, for as long as it is still true:
//
//    • the LINE, while it draws the day a fresh one would (`TrackedAsset.sparkDay`, the date of
//      the line's own last bar, sent by the server). It can be older than the price beside it,
//      and says so: its span (`sparkFrom` / `sparkTo`) ends where its data ends. Kept over a
//      COMPLETE answer too: a day's trades do not un-happen, so a blank after a line of the
//      same day is a read that failed, which the server does not call partial;
//    • the extended-hours CHIP, which is a PRICE: only over a partial answer, for
//      `printMaxAgeSeconds`, in the same trading phase, beside the same regular price. In a
//      complete answer a missing chip is the answer;
//    • the gray after-hours TAIL, never without a chip: with a kept chip, or with a kept line
//      beside the answer's own chip, in the same trading phase. The server hangs a tail off
//      the line, so a row that came without its line came without its tail too, and the line
//      alone would be drawn over the tail's part of the axis.
//
//  Prices, day changes and the row list always come from the new answer, whichever it is.
//
//  Foundation only, on purpose: `tests/test_ios_tracking_row_carry_over.py` runs this file.
//

import Foundation

enum TrackingRowCarryOver {
    /// How long a chip may outlive the answer that brought it — the backend's own bound for a
    /// print whose refresh is still running (`tracking_service._EXTENDED_STALE_EXTRA_SECONDS`,
    /// pinned equal by the test). Short because the app cannot tell a read that is still
    /// running from one that failed, and after a failed one the server drops the chip.
    static let printMaxAgeSeconds: TimeInterval = 240

    /// The rows to show for a feed answer that landed at `now`.
    ///
    /// - Parameters:
    ///   - fresh: the answer's rows, in its order. The result has exactly these rows.
    ///   - complete: the answer's own `complete`. True keeps no chip.
    ///   - shown: the rows on screen before it (live ones, or the saved snapshot's).
    ///   - shownAt: when `shown` was received, for chips that carry no stamp of their own (a
    ///     snapshot read from disk). Nil: such a chip is not kept.
    static func rows(
        _ fresh: [TrackedAsset], complete: Bool, shown: [TrackedAsset], shownAt: Date?, now: Date
    ) -> [TrackedAsset] {
        var shownByTicker: [String: TrackedAsset] = [:]
        for row in shown { shownByTicker[row.ticker.uppercased()] = row }
        return fresh.map { answer in
            var row: TrackedAsset = answer
            // A kept chip carries its FIRST stamp on, so it ages from when it was really
            // received, however many partial answers it outlives.
            row.printReceivedAt = hasPrint(row) ? now : nil
            // A delisted row draws neither a price nor a line that is still current.
            guard !row.isDelisted, let old = shownByTicker[row.ticker.uppercased()] else { return row }
            let printAt: Date? = old.printReceivedAt ?? shownAt
            keepLine(of: old, in: &row, now: now)
            keepTail(of: old, receivedAt: printAt, in: &row, now: now)
            if !complete { keepPrint(of: old, receivedAt: printAt, in: &row, now: now) }
            return row
        }
    }

    private static func hasPrint(_ row: TrackedAsset) -> Bool {
        row.extendedPrice != nil || row.extendedChangePercent != nil || row.extendedSession != nil
    }

    private static func keepLine(of old: TrackedAsset, in row: inout TrackedAsset, now: Date) {
        guard row.sparklineData.isEmpty, !old.sparklineData.isEmpty, let day = old.sparkDay else { return }
        let coin: Bool = old.assetType.lowercased() == "crypto"
            || MarketHoursUtil.symbolTradesAroundTheClock(old.ticker)
        guard day == currentLineDay(tradesAroundTheClock: coin, now: now) else { return }
        row.sparklineData = old.sparklineData
        row.sparkFrom = old.sparkFrom
        row.sparkTo = old.sparkTo
        row.sparkDay = day
        row.lineWasKept = true
    }

    /// Beside the answer's OWN chip only (`keepPrint` brings its own tail). Not aged like the
    /// chip: it is trades, on a time axis that ends where its data ends (`extendedSpanTo`).
    private static func keepTail(
        of old: TrackedAsset, receivedAt: Date?, in row: inout TrackedAsset, now: Date
    ) {
        guard row.lineWasKept, hasPrint(row), row.extendedSparkline.isEmpty,
              let receivedAt, phase(at: receivedAt) == phase(at: now) else { return }
        copyTail(from: old, to: &row)
    }

    private static func copyTail(from old: TrackedAsset, to row: inout TrackedAsset) {
        row.extendedSparkline = old.extendedSparkline
        row.extendedRegularShare = old.extendedRegularShare
        row.extendedSpanTo = old.extendedSpanTo
    }

    private static func keepPrint(
        of old: TrackedAsset, receivedAt: Date?, in row: inout TrackedAsset, now: Date
    ) {
        guard !hasPrint(row), hasPrint(old), let receivedAt else { return }
        // The chip is a move FROM the row's regular price: beside another price it is wrong.
        guard row.priceKnown, old.priceKnown, row.price == old.price else { return }
        guard printIsCurrent(receivedAt: receivedAt, now: now) else { return }
        row.extendedPrice = old.extendedPrice
        row.extendedChangePercent = old.extendedChangePercent
        row.extendedSession = old.extendedSession
        copyTail(from: old, to: &row)
        row.printReceivedAt = receivedAt
    }

    /// The day a fresh line would draw at `now`, "YYYY-MM-DD": the latest regular session, or
    /// New York's date for a coin — the server's own rule (`_get_all_sparklines`).
    static func currentLineDay(tradesAroundTheClock: Bool, now: Date) -> String {
        guard !tradesAroundTheClock else { return MarketHoursUtil.etDayKey(at: now) }
        return MarketHoursUtil.etDayKey(at: MarketHoursUtil.numbersSessionDay(at: now))
    }

    /// Whether an extended-hours print received at `receivedAt` may still be shown at `now`:
    /// young enough, and no bell between the two (pre-market, regular, after-hours, night).
    static func printIsCurrent(receivedAt: Date, now: Date) -> Bool {
        let age: TimeInterval = now.timeIntervalSince(receivedAt)
        guard age >= 0, age <= printMaxAgeSeconds else { return false }
        return phase(at: receivedAt) == phase(at: now)
    }

    /// The trading phase at `instant`, as text: the server's `session_cache_tag`.
    private static func phase(at instant: Date) -> String {
        let session: String = MarketHoursUtil.etDayKey(at: MarketHoursUtil.numbersSessionDay(at: instant))
        let night: String = MarketHoursUtil.isNightSessionOpen(at: instant) ? "night" : "day"
        let clock: String
        switch MarketHoursUtil.liveSessionStatus(at: instant) {
        case .preMarket?: clock = "pre_market"
        case .open?: clock = "open"
        case .afterHours?: clock = "after_hours"
        default: clock = "closed"
        }
        return "\(session):\(clock):\(night)"
    }

    // MARK: - The saved snapshot

    /// A kept line with its gray tail, for the device snapshot: its file holds the answer's own
    /// bytes, where this row is blank (`TrackingSnapshot.keptLinesPart`).
    nonisolated struct KeptLine: Codable {
        let ticker: String
        let line: [Double]
        let from: Double
        let to: Double
        let day: String
        let tail: [Double]
        let regularShare: Double?
        let spanTo: Double?
    }

    static func keptLines(in rows: [TrackedAsset]) -> [KeptLine] {
        rows.compactMap { row in
            guard row.lineWasKept, !row.sparklineData.isEmpty, let day = row.sparkDay else { return nil }
            return KeptLine(ticker: row.ticker, line: row.sparklineData,
                            from: row.sparkFrom, to: row.sparkTo, day: day,
                            tail: row.extendedSparkline, regularShare: row.extendedRegularShare,
                            spanTo: row.extendedSpanTo)
        }
    }

    /// The saved rows as they were on screen. The lines were still current beside these prices
    /// when both were saved, so there is no day to check here; the next answer checks it.
    static func rows(_ saved: [TrackedAsset], with kept: [KeptLine]) -> [TrackedAsset] {
        var keptByTicker: [String: KeptLine] = [:]
        for line in kept { keptByTicker[line.ticker.uppercased()] = line }
        return saved.map { row in
            guard row.sparklineData.isEmpty, !row.isDelisted,
                  let line = keptByTicker[row.ticker.uppercased()] else { return row }
            var restored: TrackedAsset = row
            restored.sparklineData = line.line
            restored.sparkFrom = line.from
            restored.sparkTo = line.to
            restored.sparkDay = line.day
            restored.lineWasKept = true
            // A chip kept over the answer is not in the file, and there is no tail without one.
            if hasPrint(row), row.extendedSparkline.isEmpty {
                restored.extendedSparkline = line.tail
                restored.extendedRegularShare = line.regularShare
                restored.extendedSpanTo = line.spanTo
            }
            return restored
        }
    }
}
