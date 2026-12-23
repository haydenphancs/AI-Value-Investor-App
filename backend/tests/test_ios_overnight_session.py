"""The US night session (21:00-04:00 ET) on iOS: the chip, the badge, and the 24-hour 1D chart.

The backend half is `test_overnight_session.py`. What must not regress:
* the phone's night clock drifting from the backend's (a chip refreshed on the wrong nights);
* a night drawn on the wrong side of the session, over the wrong day, or at 0 (the clamp);
* the official status, `session` values or the settings default changing for anyone.

EXECUTED: the pure Swift (clock, placement, window) runs through `xcrun swift -`; those tests have
"executed" in their name. SOURCE SCAN: comment-stripped and brace-bounded (testing.md §3).
"""
from __future__ import annotations

import datetime as dt
import pathlib
import re
import subprocess
from zoneinfo import ZoneInfo

import pytest

from app.services.extended_hours_service import OVERNIGHT_TTL
from app.utils import market_hours as mh

_IOS = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_CLOCK = _IOS / "Core/Utilities/MarketHoursUtil.swift"
_MODELS = _IOS / "Models/ExtendedHoursModels.swift"
_COORDS = _IOS / "Views/Molecules/Chart/ChartCoordinateSystem.swift"
_CHART = _IOS / "Views/Molecules/TickerChartView.swift"
_ET = ZoneInfo("America/New_York")


def _strip(src: str) -> str:
    return "\n".join(re.sub(r"//.*$", "", line) for line in src.splitlines())


def _code(path) -> str:
    return _strip((_IOS / path).read_text(encoding="utf-8"))


def _block(src: str, header: str) -> str:
    i = src.find(header)
    assert i != -1, f"guard is stale: {header!r} not found"
    start = src.index("{", i)
    depth = 0
    for j in range(start, len(src)):
        depth += {"{": 1, "}": -1}.get(src[j], 0)
        if depth == 0:
            return src[i: j + 1]
    raise AssertionError("unbalanced")


def _flat(src: str) -> str:
    return re.sub(r"\s+", " ", src)


# ── Executed ────────────────────────────────────────────────────────────────

_INSTANTS = [
    dt.datetime(2026, 12, 18, 20, 59, tzinfo=_ET),  # Friday evening: no night before Saturday
    dt.datetime(2026, 12, 18, 21, 30, tzinfo=_ET),
    dt.datetime(2026, 12, 19, 2, 0, tzinfo=_ET),
    dt.datetime(2026, 12, 20, 20, 59, tzinfo=_ET),  # Sunday: opens at 21:00
    dt.datetime(2026, 12, 20, 21, 0, tzinfo=_ET),
    dt.datetime(2026, 12, 21, 0, 0, tzinfo=_ET),
    dt.datetime(2026, 12, 21, 3, 59, tzinfo=_ET),
    dt.datetime(2026, 12, 21, 4, 0, tzinfo=_ET),
    dt.datetime(2026, 12, 21, 12, 0, tzinfo=_ET),
    dt.datetime(2026, 12, 24, 22, 0, tzinfo=_ET),   # before Christmas (a Friday)
    dt.datetime(2026, 12, 25, 1, 0, tzinfo=_ET),
    dt.datetime(2027, 1, 18, 1, 0, tzinfo=_ET),     # MLK Day's early hours: no session
    dt.datetime(2027, 1, 18, 21, 0, tzinfo=_ET),    # MLK Day's own evening: yes
    dt.datetime(2027, 3, 14, 21, 30, tzinfo=_ET),   # the evening of the DST change
]

_STUBS = """
import Foundation
enum MarketStatus { case open, preMarket, afterHours, closed(date: String, time: String, timezone: String) }
struct StockPricePoint: Equatable { let date: String; let close: Double }
struct ExtendedHoursResponseDTO { let overnightDate: String?; let overnightBars: [StockPricePoint] }
enum ChartSeries { static func minuteOfDayET(_ d: String) -> Int {
    guard d.count >= 16 else { return -1 }
    let t = d.dropFirst(11).split(separator: ":"); return Int(t[0])! * 60 + Int(t[1])! } }
"""

_HARNESS = """
func p(_ d: String) -> StockPricePoint { StockPricePoint(date: d, close: 10) }
let et = ISO8601DateFormatter()
func at(_ s: String) -> Date { et.date(from: s)! }
let noon = at("2026-12-17T12:00:00-05:00"), late = at("2026-12-17T22:00:00-05:00")
let day = [p("2026-12-17 04:00:00"), p("2026-12-17 12:00:00"), p("2026-12-17 19:55:00")]
let led = OvernightBars(tradeDate: "2026-12-17", bars: [p("2026-12-16 21:00:00"), p("2026-12-17 03:55:00")], interval: "5min")
let next = OvernightBars(tradeDate: "2026-12-18", bars: [p("2026-12-17 21:00:00"), p("2026-12-18 00:05:00")], interval: "5min")
func place(_ n: OvernightBars?, _ s: [StockPricePoint], oneDay: Bool = true, on: Bool = true,
           interval: String = "5min", ext: Bool = true, done: Bool = true, now: Date = late) -> String {
    let r = OvernightBars.placement(of: n, in: s, isOneDay: oneDay, isEnabled: on, chartInterval: interval,
                                    sessionHasExtendedBars: ext, sessionIsComplete: done, now: now)
    return r.map { "\\($0)" } ?? "none"
}
print("P|before|" + place(led, day, now: noon))
print("P|after|" + place(next, day))
print("P|session-open|" + place(next, day, now: noon))
print("P|partial-day|" + place(next, [p("2026-12-17 04:00:00"), p("2026-12-17 10:30:00")], done: false))
print("P|skipped-day|" + place(next, [p("2026-12-16 04:00:00"), p("2026-12-16 19:55:00")]))
print("P|before-partial|" + place(led, day, done: false, now: noon))
let mon = OvernightBars(tradeDate: "2026-12-21", bars: [p("2026-12-20 21:00:00")], interval: "5min")
print("P|sunday|" + place(mon, [p("2026-12-18 04:00:00"), p("2026-12-18 19:55:00")], now: at("2026-12-20T22:00:00-05:00")))
for (d, t) in [("2026-12-17", "2026-12-17T15:59:00-05:00"), ("2026-12-17", "2026-12-17T16:00:00-05:00"),
               ("2026-12-16", "2026-12-17T22:00:00-05:00"), ("2026-12-24", "2026-12-24T13:00:00-05:00"),
               ("2026-12-18", "2026-12-20T22:00:00-05:00"), ("", "2026-12-17T22:00:00-05:00")] {
    print("C|\\(d) \\(t.prefix(16))|\\(MarketHoursUtil.sessionHadClosed(d, at: at(t)))")
}
print("E|end|\\(MarketHoursUtil.afterHoursEnd(beforeNightFor: "2026-12-21")! == at("2026-12-18T20:00:00-05:00"))")
print("E|bad|\\(MarketHoursUtil.afterHoursEnd(beforeNightFor: "soon") == nil)")
print("P|off|" + place(led, day, on: false))
print("P|week|" + place(led, day, oneDay: false))
print("P|interval|" + place(led, day, interval: "1min"))
// 2026-12-22: a 1-minute chart gets a 1-minute night of its own (the backend's 1-minute read).
let led1 = OvernightBars(tradeDate: "2026-12-17", bars: [p("2026-12-16 21:00:00"), p("2026-12-16 21:01:00"), p("2026-12-17 03:59:00")], interval: "1min")
let day1 = [p("2026-12-17 04:00:00"), p("2026-12-17 12:00:00"), p("2026-12-17 19:59:00")]
print("P|one-minute|" + place(led1, day1, interval: "1min", now: noon))
print("P|one-minute-on-five|" + place(led1, day1, now: noon))
print("P|regular-only|" + place(led, day, ext: false))
print("P|nil|" + place(nil, day))
print("P|no-chart|" + place(led, []))
print("P|daily-bars|" + place(led, [p("2026-12-17")]))
print("P|stale|" + place(OvernightBars(tradeDate: "2026-12-16", bars: [p("2026-12-15 21:00:00")], interval: "5min"), day))
print("P|day-bar|" + place(OvernightBars(tradeDate: "2026-12-17", bars: [p("2026-12-17 05:00:00")], interval: "5min"), day))
print("P|unsorted|" + place(OvernightBars(tradeDate: "2026-12-17", bars: led.bars.reversed(), interval: "5min"), day))
print("P|duplicate|" + place(OvernightBars(tradeDate: "2026-12-17", bars: [led.bars[0], led.bars[0]], interval: "5min"), day))
print("P|empty|" + place(OvernightBars(tradeDate: "2026-12-17", bars: [], interval: "5min"), day))
print("P|zero|" + place(OvernightBars(tradeDate: "2026-12-17", bars: [StockPricePoint(date: "2026-12-17 01:00:00", close: 0)], interval: "5min"), day))
print("P|overlap|" + place(led, [p("2026-12-17 01:00:00")] + day))
let two = [p("2026-12-16 12:00:00"), p("2026-12-16 19:55:00")] + day
print("M|before|" + led.merged(into: two, at: .before).map(\\.date).joined(separator: ","))
print("M|after|" + next.merged(into: day, at: .after).map(\\.date).joined(separator: ","))
typealias W = SessionWindow
for (n, w) in [("regular", W.regular), ("before", W.nightThenDay), ("half", W.nightThenHalfDay), ("after", W.dayThenNight)] {
    print("W|\\(n)|" + [1260, 1439, 0, 239, 240, 570, 1199].map { String(w.placed($0)) }.joined(separator: ","))
}
print("DONE|")
"""


@pytest.fixture(scope="module")
def out():
    clock = _CLOCK.read_text(encoding="utf-8")
    night = _block(_MODELS.read_text(encoding="utf-8"), "struct OvernightBars: Equatable")
    window = _block(_COORDS.read_text(encoding="utf-8"), "struct SessionWindow")
    # The one member `OvernightBars` borrows from the models file.
    ext = _block(_MODELS.read_text(encoding="utf-8"), "extension MarketHoursUtil")
    nights = "".join(f'print("N|{t.isoformat()}|\\(MarketHoursUtil.isNightSessionOpen(at: at("{t.isoformat()}")))")\n'
                     for t in _INSTANTS)
    src = _STUBS + clock + "\n" + ext + "\n" + night + "\n" + window + "\n" + _HARNESS.replace('print("DONE|")', nights + 'print("DONE|")')
    try:
        proc = subprocess.run(["xcrun", "swift", "-"], input=src, text=True, capture_output=True, timeout=240)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not run swift: {type(exc).__name__}: {exc}")
    if "DONE|" not in proc.stdout:
        pytest.fail(f"harness did not finish\n{proc.stdout[-1500:]}\n{proc.stderr[-3000:]}")
    rows: dict = {}
    for line in proc.stdout.splitlines():
        kind, key, value = (line.split("|") + ["", ""])[:3]
        rows[(kind, key)] = value
    return rows


def test_the_phone_night_clock_is_the_backends_executed(out):
    for t in _INSTANTS:
        want = mh.night_session_trade_date(t.astimezone(dt.timezone.utc)) is not None
        assert out[("N", t.isoformat())] == str(want).lower(), t


def test_the_night_goes_on_the_right_side_or_nowhere_executed(out):
    assert out[("P", "before")] == "before"
    assert out[("P", "after")] == "after"
    # A night that led INTO the day needs no finished session; Sunday's follows Friday's.
    assert out[("P", "before-partial")] == "before" and out[("P", "sunday")] == "after"
    assert out[("P", "one-minute")] == "before"          # a 1-minute night on a 1-minute chart
    for case in ("one-minute-on-five", "partial-day", "skipped-day", "session-open", "off", "week", "interval", "regular-only", "nil", "no-chart", "daily-bars",
                 "stale", "day-bar", "unsorted", "duplicate", "empty", "zero", "overlap"):
        assert out[("P", case)] == "none", case


def test_a_session_counts_as_whole_only_from_its_bell_executed(out):
    got = {k[1]: v for k, v in out.items() if k[0] == "C"}
    assert got == {
        "2026-12-17 2026-12-17T15:59": "false", "2026-12-17 2026-12-17T16:00": "true",
        "2026-12-16 2026-12-17T22:00": "false", "2026-12-24 2026-12-24T13:00": "true",
        "2026-12-18 2026-12-20T22:00": "true", " 2026-12-17T22:00": "false"}
    assert out[("E", "end")] == out[("E", "bad")] == "true"


def test_the_merged_bars_stay_in_date_order_executed(out):
    for case, count in (("before", 7), ("after", 5)):
        dates = out[("M", case)].split(",")
        assert dates == sorted(dates) and len(dates) == count, dates


def test_the_24_hour_windows_place_every_minute_once_executed(out):
    assert out[("W", "regular")] == "1260,1439,0,239,240,570,1199"
    assert out[("W", "before")] == out[("W", "half")] == "-180,-1,0,239,240,570,1199"
    assert out[("W", "after")] == "1260,1439,1440,1679,240,570,1199"


# ── Source scan ─────────────────────────────────────────────────────────────


def test_the_night_minutes_and_pace_match_the_backend():
    clock = _code("Core/Utilities/MarketHoursUtil.swift")
    assert "nightOpenMinuteOfDay: Int = 21 * 60" in clock and mh.NIGHT_OPEN_MINUTE == 21 * 60
    assert "nightCloseMinuteOfDay: Int = 4 * 60" in clock and mh.NIGHT_CLOSE_MINUTE == 4 * 60
    vm = _code("ViewModels/TrackingViewModel.swift")
    assert f"nightRefreshSeconds: TimeInterval = {OVERNIGHT_TTL}" in vm


def test_is_market_active_still_says_the_night_is_closed():
    """About twenty callers read it as "official prices move"."""
    body = _block(_code("Core/Utilities/MarketHoursUtil.swift"), "static func isMarketActive(")
    assert "(240..<1200).contains(minuteOfDay)" in body and "ight" not in body.replace("overnight", "")


def test_the_print_takes_the_chip_only_when_both_parts_came():
    row = _flat(_block(_code("Models/TrackingModels.swift"), "func toTrackedAsset() -> TrackedAsset"))
    assert "let showsOvernight: Bool = overnightPrice != nil && overnightChangePercent != nil" in row
    assert "extendedPrice: showsOvernight ? overnightPrice : extendedPrice," in row
    assert "extendedChangePercent: showsOvernight ? overnightChangePercent : extendedChangePercent," in row
    assert "extendedSession: showsOvernight ? .overnight :" in row
    # The gray tail stays the last session's after-hours.
    assert "extendedSparkline: extendedSparkline," in row


def test_the_home_dto_keys_are_optional():
    dto = _code("Models/HomeDashboardModels.swift")
    dto = dto[dto.index("struct MarketPulseItemDTO"):]
    dto = _block(dto, "struct MarketPulseItemDTO")
    assert "let overnightPrice: Double?" in dto and "let overnightChangePercent: Double?" in dto


def test_the_toggle_is_off_by_default_and_shown_only_when_the_server_offers_it():
    settings = _code("Models/ChartModels.swift")
    assert "@Published var showOvernight: Bool = false {" in settings
    assert "var drawsOvernight: Bool { showExtendedHours && showOvernight }" in settings
    sheet = _flat(_code("Views/Molecules/Chart/ChartSettingsSheet.swift"))
    assert "if offersOvernight { Toggle(isOn: overnightBinding)" in sheet
    assert "var offersOvernight: Bool = false" in sheet
    chart = _flat(_code("Views/Molecules/TickerChartView.swift"))
    assert "offersOvernight: offersOvernight && displayedRange == .oneDay" in chart
    place = _block(_code("Views/Molecules/TickerChartView.swift"), "private var overnightPlacement")
    assert "isEnabled: offersOvernight && assetContext.supportsExtendedHours && chartSettings.drawsOvernight" in place


def test_the_series_memo_and_the_window_follow_the_bars_drawn():
    chart = _code("Views/Molecules/TickerChartView.swift")
    key = _block(chart, "struct Key: Equatable")
    for field in ("overnight: OvernightBars.Placement?", "overnightCount: Int", "overnightLast: String?",
                  "overnightLastClose: Double?", "sessionStart: String?"):
        assert f"let {field}" in key, field
    window = _block(chart, "private var sessionWindow")
    assert "seriesBox.builtKey?.overnight" in window and "return .dayThenNight" in window
    assert "sessionStart: key.sessionStart" in chart
    assert "lowerBound(dates, input.sessionStart ?? String(last.prefix(10)))" in _code("Core/ChartSeries.swift")


def test_the_bars_are_placed_on_the_windows_own_scale():
    coords = _code("Views/Molecules/Chart/ChartCoordinateSystem.swift")
    assert "CGFloat(minute - window.openMinute)" not in coords
    assert "CGFloat(window.placed(minute) - window.openMinute)" in coords


def test_the_badge_changes_only_while_the_night_trades_and_shows():
    rule = "isOvernight: extendedMove?.session == .overnight && MarketHoursUtil.isNightSessionOpen()"
    for header in ("TickerPriceHeader", "CommodityPriceHeader"):
        assert rule in _flat(_code(f"Views/Molecules/{header}.swift")), header


def test_only_the_stock_feed_asks_for_the_bars_and_only_on_one_day():
    feed = _flat(_code("Core/ViewModels/ExtendedHoursFeed.swift"))
    assert "guard asset == .stocks, !sessionReadDone, !offersOvernight || wantsOvernightBars else { return }" in feed
    assert "overnight: wantsOvernightBars" in feed
    vm = _flat(_code("ViewModels/TickerDetailViewModel.swift"))
    # Every switch goes through one rule: the 1D range and the 24-hour chart on, at every 1D
    # interval (1 min included since the backend's own 1-minute read, 2026-12-22).
    assert vm.count("setWantsOvernightBars(") == 4
    assert vm.count("setWantsOvernightBars(Self.feedWantsOvernightBars(") == 4
    rule = _flat(_block(_code("ViewModels/TickerDetailViewModel.swift"),
                        "static func feedWantsOvernightBars(range: ChartTimeRange, drawsOvernight: Bool) -> Bool"))
    assert rule.endswith("{ range == .oneDay && drawsOvernight }"), rule
    for other in ("ETFDetailViewModel", "IndexDetailViewModel", "CommodityDetailViewModel"):
        assert "setWantsOvernightBars" not in _code(f"ViewModels/{other}.swift")


def test_a_screen_back_at_night_fetches_the_missing_session_once():
    vm = _code("ViewModels/TickerDetailViewModel.swift")
    heal = _flat(_block(vm, "private func refreshChartBeforeNight()"))
    assert "(chartFetchedAt ?? .distantPast) < sessionEnd else { return }" in heal
    assert "chartSettings.drawsOvernight" in heal and "night > String(newest.prefix(10))" in heal
    assert "refreshChartBeforeNight()" in _block(vm, "func startLivePriceUpdates()")
    assert "self?.overnightBars = bars self?.refreshChartBeforeNight()" in _flat(vm)
    # Every network write of the bars says when it was asked for.
    assert vm.count("noteChartFetched(at: ") == 3
    assert "sessionIsComplete: viewModel.chartSessionIsComplete" in _code("Views/Screens/TickerDetailView.swift")


def test_the_night_poll_needs_no_overnight_chip_to_start():
    vm = _code("ViewModels/TrackingViewModel.swift")
    timer = _block(vm, "func startPriceRefreshTimer()")
    assert "self.feedOffersOvernight" in timer and ".overnight" not in timer
    feed = _flat(_block(vm, "private func loadTrackingFeed() async -> Bool"))
    assert "self.feedOffersOvernight = feed.overnightEnabled ?? false self.lastFeedBuildAt = Date()" in feed
    assert "let overnightEnabled: Bool?" in _block(_code("Models/TrackingModels.swift"), "struct TrackingFeedResponse")


def test_a_stale_status_never_contradicts_the_overnight_line():
    init = _flat(_block(_code("Views/Atoms/MarketStatusBadge.swift"), "init(status: MarketStatus, isOvernight: Bool = false)"))
    assert "self.status = isOvernight ? .lastRegularClosed(before: Date()) : status" in init
