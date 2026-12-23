//
//  ExtendedHoursModels.swift
//  ios
//
//  The detail screens' pre-market / after-hours line and 1D gray tail (owner, 2026-12-08:
//  "Second line", "Gray after-hours tail"):
//  `GET /{stocks|etfs|indices|commodities}/{symbol}/extended-hours?interval=`.
//
//  The backend reads the licensed `extended=true` bars (5-minute, the Assets chip's source;
//  1-minute for a 1-minute chart since 2026-12-22, and says which in `bar_interval`) and
//  answers the newest print plus the last session's own after-hours bars. It computes no
//  move: the move is measured HERE from the price the header shows (`ExtendedHoursMove`), so
//  the line and the big number above it always agree — the Assets rule ("measured from the
//  row's own price").
//

import Foundation

// MARK: - Wire

/// Backend `ExtendedHoursResponse`. Lenient on purpose: this is decoration under the header, so
/// a malformed field costs that field (or one bar), never the screen. Every field is Optional
/// (an older backend 404s the route instead; `ExtendedHoursFeed` handles that).
/// `nonisolated`: `APIClient` (an actor) decodes it, like the other DTOs.
nonisolated struct ExtendedHoursResponseDTO: Decodable, Sendable {
    let symbol: String?
    /// Raw wire value, `"pre_market"` | `"after_hours"`; mapped by `ExtendedHoursSnapshot`, so an
    /// unknown value reads as "no print" rather than failing the decode.
    let session: String?
    let price: Double?
    /// The print's own ET stamp, `YYYY-MM-DD HH:MM:SS`.
    let asOf: String?
    /// The regular session the tail belongs to, `YYYY-MM-DD`.
    let sessionDate: String?
    /// That session's after-hours bars at the requested interval, oldest first. Bars that fail
    /// to decode, or carry a non-finite / non-positive close, are dropped one by one.
    let afterHoursBars: [StockPricePoint]
    /// The night session (21:00-04:00 ET). `overnightEnabled` is the server's switch: whether
    /// the 24-hour chart may be offered at all. The print is sent only while it is the newest
    /// trade; the bars only for a request that asked, with the trade date they lead into.
    let overnightEnabled: Bool
    let overnightPrice: Double?
    let overnightAsOf: String?
    let overnightDate: String?
    let overnightBars: [StockPricePoint]
    /// The size of every bar in the answer (`"1min"` … `"1hour"`), 2026-12-22. Nil from an
    /// older server, which answered a 1-minute request with 5-minute bars
    /// (`ExtendedHoursFeed.stampedInterval` falls back to that).
    let barInterval: String?
    /// How many tail bars were dropped by the lenient decode (logged by the feed — a non-zero
    /// count is backend↔iOS contract drift).
    let droppedBarCount: Int

    enum CodingKeys: String, CodingKey {
        case symbol, session, price
        case barInterval = "bar_interval"
        case asOf = "as_of"
        case sessionDate = "session_date"
        case afterHoursBars = "after_hours_bars"
        case overnightEnabled = "overnight_enabled"
        case overnightPrice = "overnight_price"
        case overnightAsOf = "overnight_as_of"
        case overnightDate = "overnight_date"
        case overnightBars = "overnight_bars"
    }

    /// One bar that may fail to decode without failing the array.
    nonisolated private struct LossyPoint: Decodable {
        let point: StockPricePoint?
        init(from decoder: Decoder) throws {
            point = try? StockPricePoint(from: decoder)
        }
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        func lenient<T: Decodable>(_ type: T.Type, _ key: CodingKeys) -> T? {
            (try? c.decodeIfPresent(type, forKey: key)) ?? nil
        }
        symbol = lenient(String.self, .symbol)
        session = lenient(String.self, .session)
        // A non-finite price is read as no price.
        price = lenient(Double.self, .price).flatMap { $0.isFinite ? $0 : nil }
        asOf = lenient(String.self, .asOf)
        sessionDate = lenient(String.self, .sessionDate)
        let raw = lenient([LossyPoint].self, .afterHoursBars) ?? []
        let kept = raw.compactMap(\.point).filter { $0.close.isFinite && $0.close > 0 }
        afterHoursBars = kept
        overnightEnabled = lenient(Bool.self, .overnightEnabled) ?? false
        overnightPrice = lenient(Double.self, .overnightPrice).flatMap { $0.isFinite ? $0 : nil }
        overnightAsOf = lenient(String.self, .overnightAsOf)
        overnightDate = lenient(String.self, .overnightDate)
        let rawNight = lenient([LossyPoint].self, .overnightBars) ?? []
        let keptNight = rawNight.compactMap(\.point).filter { $0.close.isFinite && $0.close > 0 }
        overnightBars = keptNight
        barInterval = lenient(String.self, .barInterval)
        droppedBarCount = raw.count - kept.count + rawNight.count - keptNight.count
    }

    init(
        symbol: String?, session: String?, price: Double?, asOf: String?,
        sessionDate: String?, afterHoursBars: [StockPricePoint],
        overnightEnabled: Bool = false, overnightPrice: Double? = nil,
        overnightAsOf: String? = nil, overnightDate: String? = nil,
        overnightBars: [StockPricePoint] = [], barInterval: String? = nil
    ) {
        self.barInterval = barInterval
        self.symbol = symbol
        self.session = session
        self.price = price
        self.asOf = asOf
        self.sessionDate = sessionDate
        self.afterHoursBars = afterHoursBars
        self.overnightEnabled = overnightEnabled
        self.overnightPrice = overnightPrice
        self.overnightAsOf = overnightAsOf
        self.overnightDate = overnightDate
        self.overnightBars = overnightBars
        self.droppedBarCount = 0
    }
}

// MARK: - What a screen holds

/// One answer, validated: a known session and a finite, positive print. The tail rides only
/// beside a print (the backend never sends one alone; this keeps that true on device too).
struct ExtendedHoursSnapshot: Equatable {
    let session: ExtendedSession
    let price: Double
    let asOf: String?
    let sessionDate: String?
    let afterHoursBars: [StockPricePoint]
    /// The interval the tail was folded to — the chart merges it only into bars of the SAME
    /// interval (`AfterHoursTail`), never a 5-minute tail into a 15-minute chart.
    let interval: String

    init?(dto: ExtendedHoursResponseDTO, interval: String) {
        // The night print is the newest trade whenever the backend sends one: it takes the
        // header's line over. The gray tail below stays the last session's after-hours.
        if let night = dto.overnightPrice, night.isFinite, night > 0 {
            self.session = .overnight
            self.price = night
            self.asOf = dto.overnightAsOf
            self.sessionDate = dto.sessionDate
            self.afterHoursBars = dto.afterHoursBars
            self.interval = interval
            return
        }
        guard let raw = dto.session, let session = ExtendedSession(rawValue: raw),
              let price = dto.price, price.isFinite, price > 0 else { return nil }
        self.session = session
        self.price = price
        self.asOf = dto.asOf
        self.sessionDate = dto.sessionDate
        self.afterHoursBars = dto.afterHoursBars
        self.interval = interval
    }

    /// The tail for the 1D chart, or nil when there is none.
    var tail: AfterHoursTail? {
        afterHoursBars.isEmpty ? nil : AfterHoursTail(bars: afterHoursBars, interval: interval)
    }
}

/// The 1D chart's gray after-hours tail: real bars at their own times, and the interval they
/// were folded to. `TickerChartView` decides whether to draw it (`AfterHoursTail.accepted`).
struct AfterHoursTail: Equatable {
    let bars: [StockPricePoint]
    let interval: String

    /// The tail bars the 1D chart may draw after `regular`, or `[]`. All or nothing — a tail
    /// that breaks any rule is dropped whole, never trimmed into a different story:
    /// - the chart shows 1D, on an asset with an after-hours session (never crypto);
    /// - the regular session is NOT on now: during it the bars are the latest trading, and a
    ///   tail held over from before the open must never hang off them;
    /// - the regular bars carry no pre/after-hours bars of their own — the gear's Extended
    ///   Hours view already draws those, its own way, and must stay exactly as it is;
    /// - the tail was folded to the chart's own interval (never 5-minute bars on a 15-minute
    ///   chart);
    /// - every tail bar is an intraday bar of the SAME day as the last regular bar (at 09:30 a
    ///   new day's bars never wear yesterday's tail; before the open the chart shows
    ///   yesterday's session with yesterday's after-hours, as the Tracking card does), inside
    ///   that day's after-hours session (the bell — 13:00 on a half-day — to four hours
    ///   later), strictly after the last regular bar and after the bar before it, with a
    ///   finite, positive close.
    static func accepted(
        _ tail: AfterHoursTail?,
        regular: [StockPricePoint],
        isOneDay: Bool,
        hasAfterHoursSession: Bool,
        chartInterval: String,
        regularHasExtendedBars: Bool,
        now: Date = Date()
    ) -> [StockPricePoint] {
        guard let tail, !tail.bars.isEmpty, isOneDay, hasAfterHoursSession,
              !regularHasExtendedBars, tail.interval == chartInterval,
              let last = regular.last?.date, ChartSeries.minuteOfDayET(last) >= 0,
              !MarketHoursUtil.isRegularSessionOpen(at: now) else { return [] }
        let day = last.prefix(10)
        let bell: Int = MarketHoursUtil.isEarlyClose(String(day)) ? 13 * 60 : 16 * 60
        var previous: String = last
        for bar in tail.bars {
            let minute: Int = ChartSeries.minuteOfDayET(bar.date)
            guard minute >= bell, minute < bell + 4 * 60,
                  bar.date.prefix(10) == day, bar.date > previous,
                  bar.close.isFinite, bar.close > 0 else { return [] }
            previous = bar.date
        }
        return tail.bars
    }
}

// MARK: - The 24-hour chart

/// One night session's bars (21:00-04:00 ET) and the trading day they lead into, for the stock
/// 1D chart's 24-hour view.
struct OvernightBars: Equatable {
    /// `YYYY-MM-DD`, the trade date: Monday for the bars that start on Sunday at 21:00.
    let tradeDate: String
    let bars: [StockPricePoint]
    let interval: String

    init?(dto: ExtendedHoursResponseDTO, interval: String) {
        guard let day = dto.overnightDate, day.count == 10, !dto.overnightBars.isEmpty else { return nil }
        self.init(tradeDate: day, bars: dto.overnightBars, interval: interval)
    }

    init(tradeDate: String, bars: [StockPricePoint], interval: String) {
        self.tradeDate = tradeDate
        self.bars = bars
        self.interval = interval
    }

    /// Where the night sits against the session the chart shows.
    enum Placement: Equatable {
        /// It led into that session: 21:00 the evening before → the end of after-hours.
        case before
        /// It follows that session (tonight's, before the next pre-market): 04:00 → 04:00.
        case after
    }

    /// Where these bars belong in `session` (the chart's own bars, pre/after-hours included),
    /// or nil to draw none. All or nothing, like `AfterHoursTail.accepted`:
    /// - every bar is a night bar, in order, at the chart's own interval;
    /// - a night that led into the chart's day must fall in one gap between the chart's bars;
    /// - a night AFTER the chart's day must be the very next one, start after its last bar, and
    ///   follow a session the bars hold to its bell (`sessionIsComplete`): a screen left open at
    ///   10:30 and looked at again at 22:00 would otherwise join 10:30 to 21:00 with one line.
    ///   Never while the regular session trades: by then the chart's day is out of date;
    /// - a night older than the chart's day is never drawn.
    static func placement(
        of night: OvernightBars?,
        in session: [StockPricePoint],
        isOneDay: Bool,
        isEnabled: Bool,
        chartInterval: String,
        sessionHasExtendedBars: Bool,
        sessionIsComplete: Bool,
        now: Date = Date()
    ) -> Placement? {
        guard let night, isOneDay, isEnabled, sessionHasExtendedBars,
              night.interval == chartInterval,
              let first = night.bars.first?.date, let newest = night.bars.last?.date,
              let last = session.last?.date, ChartSeries.minuteOfDayET(last) >= 0 else { return nil }
        var previous: String = ""
        for bar in night.bars {
            guard MarketHoursUtil.isNightMinute(ChartSeries.minuteOfDayET(bar.date)),
                  bar.date > previous, bar.close.isFinite, bar.close > 0 else { return nil }
            previous = bar.date
        }
        let day = String(last.prefix(10))
        if night.tradeDate > day {
            guard sessionIsComplete, first > last,
                  MarketHoursUtil.tradingDayKey(before: night.tradeDate) == day,
                  !MarketHoursUtil.isRegularSessionOpen(at: now) else { return nil }
            return .after
        }
        guard night.tradeDate == day, newest < last,
              !session.contains(where: { $0.date >= first && $0.date <= newest }) else { return nil }
        return .before
    }

    /// `session` with the night's bars put in at `placement`, oldest first.
    func merged(into session: [StockPricePoint], at placement: Placement) -> [StockPricePoint] {
        switch placement {
        case .after:
            return session + bars
        case .before:
            let start = bars.first?.date ?? ""
            let index = session.firstIndex { $0.date > start } ?? session.count
            return Array(session[..<index]) + bars + Array(session[index...])
        }
    }
}

// MARK: - The header's second line

/// "☾ After hours $182.20 −$1.18 (−0.64%)": the print and its move from the price the header
/// shows. Pure, so a harness can compile it alone.
struct ExtendedHoursMove: Equatable {
    let session: ExtendedSession
    let price: Double
    let change: Double
    let changePercent: Double

    /// Nil — no line — unless every input is trustworthy:
    /// - the print is finite and positive,
    /// - the header's own price is finite and positive and its day change is KNOWN (an unknown
    ///   change means the regular price is a placeholder-adjacent read; no move from it),
    /// - the listing is not delisted (no session, no after-hours),
    /// - and the regular session is NOT on now: during it the big number already is the latest
    ///   trade, so a print held over from before the open must never show beside it.
    static func make(
        session: ExtendedSession,
        printPrice: Double,
        regularPrice: Double,
        changeKnown: Bool,
        isDelisted: Bool,
        now: Date = Date()
    ) -> ExtendedHoursMove? {
        guard printPrice.isFinite, printPrice > 0,
              regularPrice.isFinite, regularPrice > 0,
              changeKnown, !isDelisted,
              !MarketHoursUtil.isRegularSessionOpen(at: now) else { return nil }
        let rawChange = printPrice - regularPrice
        let rawPercent = rawChange / regularPrice * 100
        guard rawChange.isFinite, rawPercent.isFinite else { return nil }
        // Signed zero collapsed: -0.0 prints "-$0.00" beside an UP colour otherwise.
        return ExtendedHoursMove(
            session: session,
            price: printPrice,
            change: rawChange == 0 ? 0 : rawChange,
            changePercent: rawPercent == 0 ? 0 : rawPercent
        )
    }

    /// The same convenience for a screen that holds a snapshot.
    static func make(
        snapshot: ExtendedHoursSnapshot?,
        regularPrice: Double,
        changeKnown: Bool,
        isDelisted: Bool,
        now: Date = Date()
    ) -> ExtendedHoursMove? {
        guard let snapshot else { return nil }
        return make(
            session: snapshot.session, printPrice: snapshot.price, regularPrice: regularPrice,
            changeKnown: changeKnown, isDelisted: isDelisted, now: now
        )
    }

    /// The move as the header shows it: exactly zero is neither up nor down.
    var direction: Direction {
        // Compared at display precision: a $0.004 move reads "+0.00 (+0.00%)", which must
        // not wear a gain colour (4 places below $1, as `formattedChange` prints —
        // `HeaderMoney.places(forPrice:)`).
        let halfUnit = HeaderMoney.places(forPrice: price) == 4 ? 0.00005 : 0.005
        if abs(change) < halfUnit { return .flat }
        return change > 0 ? .up : .down
    }

    enum Direction { case up, down, flat }

    /// "After hours" / "Pre-market" / "Overnight".
    var label: String { session.spokenName }

    /// The header's own money rule (`HeaderMoney`): a sub-dollar print keeps its cents' meaning
    /// at 4 places below $1, as the stock header above it does, and the grouping is en-US
    /// whatever the phone's region. This was a `NumberFormatter` on the phone's locale, so on a
    /// German phone the line under "$183.38" read "182,20 $".
    var formattedPrice: String {
        HeaderMoney.price(price, places: HeaderMoney.places(forPrice: price))
    }

    /// "+1.18" / "-1.18" — the header's own day-change format ("+3.17 (+1.76%)"), so the two
    /// lines read alike. A flat move prints zero, so a rounded -0.00 can never print.
    var formattedChange: String {
        let places = HeaderMoney.places(forPrice: price)
        return HeaderMoney.signed(direction == .flat ? 0 : change, places: places)
    }

    /// "+0.64%" / "-0.64%".
    var formattedPercent: String {
        guard direction != .flat else { return "+0.00%" }
        let sign = changePercent > 0 ? "+" : "-"
        return "\(sign)\(String(format: "%.2f", abs(changePercent)))%"
    }

    /// "After hours, $182.20, down 1.18, 0.64 percent".
    var spokenDescription: String {
        let amount = String(format: price < 1 ? "%.4f" : "%.2f", abs(change))
        let percent = String(format: "%.2f", abs(changePercent))
        switch direction {
        case .flat: return "\(label), \(formattedPrice), unchanged"
        case .up:   return "\(label), \(formattedPrice), up \(amount), \(percent) percent"
        case .down: return "\(label), \(formattedPrice), down \(amount), \(percent) percent"
        }
    }
}

extension MarketHoursUtil {
    /// True while the regular session trades right now (`liveSessionStatus` is `.open`).
    /// `MarketStatus` carries a close instant and is not `Equatable`, so the after-hours code
    /// shares this one pattern match instead of comparing.
    static func isRegularSessionOpen(at now: Date = Date()) -> Bool {
        if case .open? = liveSessionStatus(at: now) { return true }
        return false
    }
}
