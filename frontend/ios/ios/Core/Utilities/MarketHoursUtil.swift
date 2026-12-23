//
//  MarketHoursUtil.swift
//  ios
//
//  Utility to check if US equity markets are in an active trading session.
//  Used to gate WebSocket connections — no point streaming when markets are closed.
//

import Foundation

enum MarketHoursUtil {

    /// NYSE/NASDAQ full closures, as `yyyy-MM-dd` in ET. Mirrors the backend's
    /// `US_MARKET_HOLIDAYS` in `app/utils/market_hours.py` — keep both in sync.
    /// Without these the 30s price-refresh timer polled all day on Thanksgiving
    /// and Christmas against a tape that never moved. `nonisolated` so the Home snapshot's
    /// session rule (`numbersSessionDay(at:)`) can read it off the main actor — an immutable
    /// Sendable literal set, the same lever as `commoditySymbols`. Pinned equal to the backend
    /// table by `tests/test_ios_home_instant_paint_guards.py`.
    nonisolated private static let holidays: Set<String> = [
        // 2025
        "2025-01-01", "2025-01-20", "2025-02-17", "2025-04-18", "2025-05-26",
        "2025-06-19", "2025-07-04", "2025-09-01", "2025-11-27", "2025-12-25",
        // 2026
        "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
        "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
        // 2027
        "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
        "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
        // 2028 — no New Year's Day closure (Jan 1 is a Saturday; NYSE does not close Dec 31).
        "2028-01-17", "2028-02-21", "2028-04-14", "2028-05-29", "2028-06-19",
        "2028-07-04", "2028-09-04", "2028-11-23", "2028-12-25",
    ]

    /// Half-days: the market shuts at 13:00 ET, with no after-hours session.
    /// `nonisolated` like `holidays`: `ChartSeries.build` (off the main actor) reads the bell.
    nonisolated private static let earlyCloses: Set<String> = [
        "2025-07-03", "2025-11-28", "2025-12-24",
        "2026-11-27", "2026-12-24",
        "2027-11-26",
        // 2028 (NYSE's published calendar; Christmas Eve is a Sunday, so no half-day for it).
        "2028-07-03", "2028-11-24",
    ]

    /// Whether `ymd` ("YYYY-MM-DD", ET) is a 13:00 early close. The set stays private;
    /// the chart asks this to narrow its session axis to the half-day bell.
    nonisolated static func isEarlyClose(_ ymd: String) -> Bool {
        earlyCloses.contains(ymd)
    }

    /// `nonisolated` for the same reason as `holidays` (a `Calendar` is Sendable).
    nonisolated private static let etCalendar: Calendar = {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "America/New_York") ?? .current
        return calendar
    }()

    // MARK: - The session a dashboard's numbers describe

    /// 09:30 ET, the regular-session open, as a minute of the day.
    nonisolated static let regularOpenMinuteOfDay: Int = 9 * 60 + 30

    /// How long after the open an answer may still carry PRE-OPEN numbers: the backend's
    /// `home_dashboard_service._SESSION_GRACE_SECONDS` (two stacked 60 s caches, one warmer
    /// tick and a build), pinned equal by `tests/test_ios_home_instant_paint_guards.py`. The
    /// backend judges "same session" with both instants shifted back by it; so does Home.
    nonisolated static let numbersSessionGraceSeconds: TimeInterval = 150

    /// The US trading day whose day change a dashboard answered at `instant` describes, as the
    /// America/New_York midnight that starts it — the Swift copy of the backend's
    /// `home_dashboard_service._numbers_session`.
    ///
    /// A trading day at or after the 09:30 open is that day. Anything earlier (pre-market,
    /// overnight) and every weekend or holiday is the PREVIOUS trading day: until the open the
    /// screener still divides by the close before it, so a Monday 07:00 dashboard ranks
    /// Friday's moves. Holidays are best effort — `holidays` above; an unscheduled closure the
    /// backend learns at run time (`_OBSERVED_CLOSURES`) is unknown here.
    nonisolated static func numbersSessionDay(at instant: Date) -> Date {
        let calendar: Calendar = etCalendar
        let parts: DateComponents = calendar.dateComponents([.hour, .minute], from: instant)
        let minuteOfDay: Int = (parts.hour ?? 0) * 60 + (parts.minute ?? 0)
        let day: Date = calendar.startOfDay(for: instant)
        if minuteOfDay >= regularOpenMinuteOfDay && isTradingDay(day, calendar: calendar) {
            return day
        }
        return previousTradingDay(before: day, calendar: calendar)
    }

    /// A weekday that is not a full closure. Half-days ARE trading days (backend `is_trading_day`).
    nonisolated private static func isTradingDay(_ day: Date, calendar: Calendar) -> Bool {
        let parts: DateComponents = calendar.dateComponents([.weekday, .year, .month, .day], from: day)
        guard let weekday = parts.weekday, let year = parts.year,
              let month = parts.month, let dayOfMonth = parts.day else { return false }
        // Sunday = 1, Saturday = 7.
        if weekday == 1 || weekday == 7 { return false }
        let key: String = String(format: "%04d-%02d-%02d", year, month, dayOfMonth)
        return !holidays.contains(key)
    }

    /// The most recent trading day strictly before `day` (an ET midnight). Bounded like the
    /// backend's `previous_trading_day`: no real calendar closes ten days running, and a loop
    /// that cannot end would hang the caller on a malformed table.
    nonisolated private static func previousTradingDay(before day: Date, calendar: Calendar) -> Date {
        var probe: Date = day
        for _ in 0..<10 {
            guard let earlier = calendar.date(byAdding: .day, value: -1, to: probe) else { break }
            probe = earlier
            if isTradingDay(probe, calendar: calendar) { break }
        }
        return probe
    }

    /// The oldest report date `GET /tracking/earnings/{ticker}/live` still serves, as
    /// "yyyy-MM-dd": TWO trading days before `instant`'s New York date, the first of the
    /// backend's `sheet_days` (`tracking_service.get_earnings_live` answers 400 below it). The
    /// first of the live days, then the trading day before it: a result held for the user's
    /// morning can wake the trading day after its report left the live days, and the push it
    /// wakes must still open that report.
    ///
    /// Holidays are best effort, as in `numbersSessionDay`: a closure the backend learns at run
    /// time only moves the server's floor earlier, so this can hide a date the server still
    /// serves, and never offers one it refuses.
    nonisolated static func liveResultsFloorKey(at instant: Date = Date()) -> String {
        let calendar: Calendar = etCalendar
        let today: Date = calendar.startOfDay(for: instant)
        let firstLiveDay: Date = previousTradingDay(before: today, calendar: calendar)
        let day: Date = previousTradingDay(before: firstLiveDay, calendar: calendar)
        let parts: DateComponents = calendar.dateComponents([.year, .month, .day], from: day)
        return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }

    /// 03:01 New York time as a minute of the day: from then the Tracking round asks once about a
    /// report-day card an open tab still draws `upcoming` (`TrackingViewModel.labelStartReports`).
    /// One minute after the backend's `EARNINGS_LIVE_LABEL_START_HOUR_ET` (03:00 ET, pinned by
    /// `tests/test_ios_earnings_live_guards.py`), so a phone clock a little ahead of the server's
    /// never spends that ask on an answer still `upcoming`. The phone only picks when to ask:
    /// whether the card reads LIVE is the server's answer.
    nonisolated static let liveLabelAskMinuteOfDay: Int = 3 * 60 + 1

    /// `instant`'s New York date as "yyyy-MM-dd" once it is past `liveLabelAskMinuteOfDay`, else
    /// nil: the report date a card must carry to be asked about at the LIVE label's start.
    nonisolated static func liveLabelAskDayKey(at instant: Date = Date()) -> String? {
        let calendar: Calendar = etCalendar
        let parts: DateComponents = calendar.dateComponents(
            [.year, .month, .day, .hour, .minute], from: instant
        )
        let minuteOfDay: Int = (parts.hour ?? 0) * 60 + (parts.minute ?? 0)
        guard minuteOfDay >= liveLabelAskMinuteOfDay else { return nil }
        return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }

    /// 00:01 New York time as a minute of the day: from then the Tracking round asks about a card
    /// still wearing the LIVE label from an earlier day (`TrackingViewModel.labelEndReports`),
    /// until an answer takes it off. The label runs to midnight ET on the report day, its results
    /// in or not (2026-11-20); one minute after it, so a phone clock a little ahead of the
    /// server's never spends its ask on an answer still labelled, and one further ahead waits
    /// for the server's midnight. The phone only picks when to ask: the answer says the label.
    nonisolated static let liveLabelEndAskMinuteOfDay: Int = 1

    /// `instant`'s New York date as "yyyy-MM-dd" once it is past `liveLabelEndAskMinuteOfDay`,
    /// else nil: a card whose report date is before it is asked about at the LIVE label's end.
    nonisolated static func liveLabelEndAskDayKey(at instant: Date = Date()) -> String? {
        let calendar: Calendar = etCalendar
        let parts: DateComponents = calendar.dateComponents(
            [.year, .month, .day, .hour, .minute], from: instant
        )
        let minuteOfDay: Int = (parts.hour ?? 0) * 60 + (parts.minute ?? 0)
        guard minuteOfDay >= liveLabelEndAskMinuteOfDay else { return nil }
        return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }

    /// Check if US markets are in an active trading session.
    ///
    /// Returns `true` during:
    /// - Pre-market:  4:00 AM – 9:30 AM ET
    /// - Regular:     9:30 AM – 4:00 PM ET
    /// - After-hours: 4:00 PM – 8:00 PM ET
    ///
    /// Returns `false` during overnight (8 PM – 4 AM ET), weekends, and holidays.
    static func isMarketActive(at now: Date = Date()) -> Bool {
        let calendar = etCalendar
        let components = calendar.dateComponents([.weekday, .hour, .minute, .year, .month, .day], from: now)

        guard let weekday = components.weekday else { return false }

        // Weekend: Sunday=1, Saturday=7
        if weekday == 1 || weekday == 7 {
            return false
        }

        guard let year = components.year,
              let month = components.month,
              let day = components.day,
              let hour = components.hour,
              let minute = components.minute else { return false }

        let key = String(format: "%04d-%02d-%02d", year, month, day)
        if holidays.contains(key) { return false }

        // Active window: 4:00 AM (240 min) to 8:00 PM (1200 min) ET
        let minuteOfDay = hour * 60 + minute
        // Half-day: nothing trades at or after the 13:00 bell.
        if earlyCloses.contains(key) && minuteOfDay >= 13 * 60 { return false }
        return (240..<1200).contains(minuteOfDay)
    }

    /// Whether a price refresh is worth making right now for a set of assets.
    ///
    /// US equities only move during `isMarketActive()`, but crypto trades 24/7 and
    /// the FMP commodity codes are continuously-quoted futures — gating those on
    /// the equity session froze their rows every evening and all weekend, which is
    /// exactly when a crypto holder looks. Mirrors the backend's
    /// `asset_class.trades_extended_hours`.
    static func shouldRefreshPrices(assetTypes: [String], symbols: [String] = []) -> Bool {
        if isMarketActive() { return true }
        // Crypto only since Phase 4: a commodity row is an equity-hours ETF (GLD) or a
        // once-a-day EIA print, and polling it all weekend refreshed a number that
        // cannot move. Mirrors backend `asset_class._ROUND_THE_CLOCK`.
        let roundTheClock: Set<String> = ["crypto"]
        if assetTypes.contains(where: { roundTheClock.contains($0.lowercased()) }) { return true }
        // `asset_type` is unreliable (the column defaults to "Stock" and the
        // watchlist-add path never writes it), so fall back to the symbol shape —
        // the same heuristic the backend uses.
        return symbols.contains(where: symbolTradesAroundTheClock)
    }

    /// FMP's USD-suffixed commodity codes, checked before the generic crypto
    /// `USD` suffix test so gold and crude aren't classified as coins.
    /// Unambiguous FMP futures codes only. The friendly English names the
    /// backend keeps for chat voicing ("GOLD", "OIL", …) are deliberately absent:
    /// GOLD is Barrick Mining (NYSE), a regular-session equity, and treating it
    /// as a commodity here would un-gate the 30s poll 24/7 for an ordinary
    /// equity portfolio. Mirrors backend `asset_class._COMMODITY_SYMBOLS`.
    /// `nonisolated` so `symbolTradesAroundTheClock` can be — an immutable Sendable
    /// literal set, safe to read from any isolation. Same lever as `APIConfig`'s constants.
    /// Mirrors `asset_class._COMMODITY_SYMBOLS` on the backend — pinned by
    /// `tests/test_asset_class.py`. PAUSD (palladium) and ZWUSD (wheat) were missing
    /// from BOTH copies, so both fell through to the generic USD-suffix crypto rule.
    nonisolated static let commoditySymbols: Set<String> = [
        "GCUSD", "SIUSD", "CLUSD", "NGUSD", "PLUSD", "PAUSD", "HGUSD",
        "ZSUSD", "ZCUSD", "ZWUSD", "ZUSD", "LBUSD", "OJUSD", "KCUSD",
        "SBUSD", "CTUSD", "CCUSD",
    ]

    /// `nonisolated`: passed as a function value to `symbols.contains(where:)`, which calls
    /// it in a nonisolated context. Annotated rather than wrapped at the call site (the lever
    /// used in `HomeRepository`) because this really is pure symbol-shape math with no state —
    /// it was only MainActor by `SWIFT_DEFAULT_ACTOR_ISOLATION` default, never by need.
    nonisolated static func symbolTradesAroundTheClock(_ symbol: String) -> Bool {
        let sid = symbol.trimmingCharacters(in: .whitespaces).uppercased()
        guard !sid.isEmpty, !sid.hasPrefix("^") else { return false }
        // A commodity CODE is checked first so it never matches the crypto suffix rule —
        // and answers false since Phase 4: GCUSD is served by GLD (NYSE Arca, equity
        // hours) and CLUSD by a FRED daily print. Nothing on that screen moves overnight.
        if commoditySymbols.contains(sid) { return false }
        // The USD/USDT suffix rule needs a base symbol in front of it — "USD" on
        // its own is a real listed ETF, not a coin. Mirrors the backend's
        // asset_class.detect_asset_class.
        if sid.count > 3 && (sid.hasSuffix("USD") || sid.hasSuffix("USDT")) { return true }
        // A BARE coin ticker is the listed security of that name since migration 160
        // (BTC = Grayscale's ETF, LTC = a REIT); the coin is always the pair form.
        return false
    }

    /// Determine if a given `MarketStatus` represents an active session where refreshing
    /// the live price is useful.
    ///
    /// Named for the FMP WebSocket, which is gone — streaming is excluded from the Order
    /// Form. The predicate is unchanged and still load-bearing: it gates the 15s/30s REST
    /// refresh timers on all five detail screens, which are now the only price source.
    static func shouldStreamLivePrice(for status: MarketStatus) -> Bool {
        switch status {
        case .open, .preMarket, .afterHours:
            return true
        case .closed:
            return false
        }
    }

    /// The US equity session the WALL CLOCK says we are in right now, or nil when no session
    /// is active (overnight, weekend, holiday, after a half-day bell).
    ///
    /// Used by the detail screens' live poll to HEAL a stale badge: `marketStatus` on the
    /// model is whatever the last fetch captured, so a screen opened at 20:30 ET and
    /// foregrounded at 09:40 kept "Market Closed" beside a price that was now moving every
    /// 15 s. A live tick that lands while this says a session is on rewrites the badge.
    static func liveSessionStatus(at now: Date = Date()) -> MarketStatus? {
        guard isMarketActive(at: now) else { return nil }
        let components = etCalendar.dateComponents([.hour, .minute], from: now)
        guard let hour = components.hour, let minute = components.minute else { return nil }
        let minuteOfDay = hour * 60 + minute
        if minuteOfDay < 9 * 60 + 30 { return .preMarket }
        if minuteOfDay < 16 * 60 { return .open }
        return .afterHours
    }

    // MARK: - The night session

    /// 21:00 and 04:00 ET as minutes of the day: US stocks trade overnight between them since
    /// 2026-12-06. Backend `market_hours.NIGHT_OPEN_MINUTE` / `NIGHT_CLOSE_MINUTE`, pinned
    /// equal by `tests/test_ios_overnight_session.py`.
    nonisolated static let nightOpenMinuteOfDay: Int = 21 * 60
    nonisolated static let nightCloseMinuteOfDay: Int = 4 * 60

    /// Whether a bar stamped at `minute` ET belongs to a night session.
    nonisolated static func isNightMinute(_ minute: Int) -> Bool {
        minute >= nightOpenMinuteOfDay || (0..<nightCloseMinuteOfDay).contains(minute)
    }

    /// True while the night session trades: only a night that leads into a trading day
    /// (Sunday to Thursday evenings, never the one before a holiday) — the Swift copy of the
    /// backend's `night_session_trade_date`. Not part of `isMarketActive`: every caller of that
    /// reads it as "official prices move", which they do not at night.
    nonisolated static func isNightSessionOpen(at now: Date = Date()) -> Bool {
        let calendar: Calendar = etCalendar
        let parts: DateComponents = calendar.dateComponents([.hour, .minute], from: now)
        let minuteOfDay: Int = (parts.hour ?? 12) * 60 + (parts.minute ?? 0)
        guard isNightMinute(minuteOfDay) else { return false }
        let today: Date = calendar.startOfDay(for: now)
        if minuteOfDay < nightCloseMinuteOfDay { return isTradingDay(today, calendar: calendar) }
        guard let tomorrow = calendar.date(byAdding: .day, value: 1, to: today) else { return false }
        return isTradingDay(tomorrow, calendar: calendar)
    }

    /// `day`'s New York date as "yyyy-MM-dd".
    nonisolated private static func dayKey(_ day: Date) -> String {
        let parts: DateComponents = etCalendar.dateComponents([.year, .month, .day], from: day)
        return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }

    /// The trading day before `ymd` ("yyyy-MM-dd"): the session the night trading for `ymd`
    /// follows. Nil for a string that is no date.
    nonisolated private static func tradingDay(before ymd: String) -> Date? {
        let numbers: [Int] = ymd.split(separator: "-").compactMap { Int($0) }
        guard numbers.count == 3,
              let day = etCalendar.date(from: DateComponents(year: numbers[0], month: numbers[1], day: numbers[2]))
        else { return nil }
        return previousTradingDay(before: day, calendar: etCalendar)
    }

    /// New York's calendar date at `instant`, as "yyyy-MM-dd": the day a bar's ET stamp is
    /// compared against ("is the newest bar today's?").
    nonisolated static func etDayKey(at instant: Date = Date()) -> String {
        dayKey(instant)
    }

    nonisolated static func tradingDayKey(before ymd: String) -> String? {
        tradingDay(before: ymd).map { dayKey($0) }
    }

    /// 20:00 ET on the trading day before `ymd`, the end of after-hours before that night: 1D
    /// bars fetched earlier may miss part of the session the night follows.
    nonisolated static func afterHoursEnd(beforeNightFor ymd: String) -> Date? {
        tradingDay(before: ymd).flatMap { etCalendar.date(bySettingHour: 20, minute: 0, second: 0, of: $0) }
    }

    /// Whether bars fetched at `instant`, the newest on `ymd`, run to that day's bell: `ymd` is
    /// the last session that had closed by then.
    static func sessionHadClosed(_ ymd: String, at instant: Date) -> Bool {
        dayKey(lastRegularClose(before: instant)) == ymd
    }

    // MARK: - The last close

    /// The instant of the most recent regular-session close at or before `instant`: 16:00 ET,
    /// or 13:00 ET on a half-day (`earlyCloses`), on the last trading day by `holidays`.
    ///
    /// The closed half of `liveSessionStatus(at:)`, and the Swift copy of the backend's
    /// `market_status_fields` (`session_trading_date` + `_close_minute`): a trading day names
    /// its own close from its bell onwards; anything earlier on it (overnight, pre-market) and
    /// every weekend or holiday names the trading day before. The stock screen's fallback badge
    /// stamped `now` at a fixed "4:00 PM EST" instead — a Saturday close that never happened,
    /// 4:00 PM for a 13:00 half-day, and EST all summer. Holidays are best effort, as in
    /// `numbersSessionDay`: a closure the backend learns at run time is unknown here.
    static func lastRegularClose(before instant: Date) -> Date {
        let calendar: Calendar = etCalendar
        let today: Date = calendar.startOfDay(for: instant)
        let parts: DateComponents = calendar.dateComponents([.hour, .minute], from: instant)
        let minuteOfDay: Int = (parts.hour ?? 0) * 60 + (parts.minute ?? 0)
        var day: Date = today
        if !isTradingDay(today, calendar: calendar) || minuteOfDay < closeMinuteOfDay(today, calendar: calendar) {
            day = previousTradingDay(before: today, calendar: calendar)
        }
        let closeMinute: Int = closeMinuteOfDay(day, calendar: calendar)
        var close: DateComponents = calendar.dateComponents([.year, .month, .day], from: day)
        close.hour = closeMinute / 60
        close.minute = closeMinute % 60
        return calendar.date(from: close) ?? day
    }

    /// The bell on `day` (an ET midnight) as an ET minute of the day: 13:00 on a half-day
    /// (`earlyCloses`), else 16:00 — the backend's `_close_minute`.
    private static func closeMinuteOfDay(_ day: Date, calendar: Calendar) -> Int {
        let parts: DateComponents = calendar.dateComponents([.year, .month, .day], from: day)
        let key: String = String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
        return earlyCloses.contains(key) ? 13 * 60 : 16 * 60
    }
}
