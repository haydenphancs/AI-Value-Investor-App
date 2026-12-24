"""What a Holdings row keeps when the feed answers before everything has loaded, EXECUTED (2026-12-24).

Owner: "i have to refresh to see more data". `GET /tracking/assets` answers at its time budget and
says `complete: false`; the app then re-asks. Three gaps on the app's side, pinned here:

  1. the partial answer replaced every row, so a line or an after-hours chip already on screen went
     blank until the re-ask landed. `TrackingRowCarryOver` puts it back while it is still TRUE: a
     line only while it draws the day a fresh one would (its own `spark_day`, from the server), a
     chip (a price) for four minutes, in the same trading phase, beside the same regular price;
  2. the blanks were saved and painted at the next cold launch. The kept lines are now saved with
     the list, and the whole list replaces it once it lands;
  3. two re-asks gave up after about 7 s (reads of 13 s were measured), a re-ask that failed ended
     the chain, and a pull after spent re-asks got none.

Part 1 is Foundation-only, so the real file and the real `MarketHoursUtil` are piped into
`xcrun swift -` and run (precedent: test_ios_holdings_sort_behaviour.py). Skips when xcrun is
unavailable. ⚠️ This compiles Swift: in a session on the owner's Mac it needs the build slot
(CLAUDE.md "Machine safety"), like every executed-Swift test.

Parts 2-3 are source scans, comment-stripped and brace-bounded, each with its mutation. The re-ask
itself is pinned by test_tracking_feed_budget.py.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_CARRY = _IOS / "Core" / "Repositories" / "TrackingRowCarryOver.swift"
_HOURS = _IOS / "Core" / "Utilities" / "MarketHoursUtil.swift"
_VM = _IOS / "ViewModels" / "TrackingViewModel.swift"
_MODELS = _IOS / "Models" / "TrackingModels.swift"

# The app types the two files name, cut to the fields they use. The canonical iOS build is what
# proves the real ones still have them.
_STUBS = r"""
enum MarketStatus { case open; case closed(date: Date, time: String, timezone: String); case preMarket; case afterHours }
enum ExtendedSession: String { case preMarket = "pre_market"; case afterHours = "after_hours"; case overnight }
struct TrackedAsset {
    var ticker: String
    var price: Double = 100
    var priceKnown: Bool = true
    var sparklineData: [Double] = []
    var sparkFrom: Double = 0
    var sparkTo: Double = 1
    var assetType: String = "stock"
    var extendedPrice: Double? = nil
    var extendedChangePercent: Double? = nil
    var extendedSession: ExtendedSession? = nil
    var extendedSparkline: [Double] = []
    var extendedRegularShare: Double? = nil
    var extendedSpanTo: Double? = nil
    var isDelisted: Bool = false
    var sparkDay: String? = nil
    var lineWasKept: Bool = false
    var printReceivedAt: Date? = nil
}
"""

_HARNESS = r"""
var failures = 0
func check<T: Equatable>(_ name: String, _ got: T, _ want: T) {
    if got == want { print("ok|\(name)") } else { failures += 1; print("FAIL|\(name)|got \(got)|want \(want)") }
}
/// "MM-dd HH:mm:ss" on New York's December clock (UTC-5), 2026.
func et(_ s: String) -> Date {
    let f = ISO8601DateFormatter()
    let p = s.split(separator: " ")
    return f.date(from: "2026-\(p[0])T\(p[1])-05:00")!
}
func day(_ at: String, coin: Bool = false) -> String {
    TrackingRowCarryOver.currentLineDay(tradesAroundTheClock: coin, now: et(at))
}
func chip(_ from: String, _ to: String) -> Bool {
    TrackingRowCarryOver.printIsCurrent(receivedAt: et(from), now: et(to))
}

// ── the day a fresh line draws. 12-18 is a Friday, 12-21 a Monday, 12-24 a half-day, 12-25 a holiday ──
check("day|before_the_bell_is_yesterdays", day("12-22 09:29:59"), "2026-12-21")
check("day|from_the_bell", day("12-22 09:30:00"), "2026-12-22")
check("day|late_evening", day("12-21 23:59:59"), "2026-12-21")
check("day|small_hours", day("12-22 03:00:00"), "2026-12-21")
check("day|weekend_is_fridays", day("12-20 12:00:00"), "2026-12-18")
check("day|monday_before_the_bell_is_fridays", day("12-21 09:00:00"), "2026-12-18")
check("day|holiday_is_the_half_days", day("12-25 12:00:00"), "2026-12-24")
check("day|coin_is_new_yorks_date", day("12-20 00:01:00", coin: true), "2026-12-20")
check("day|coin_before_midnight", day("12-19 23:59:00", coin: true), "2026-12-19")

// ── the chip is a price: four minutes, one phase ──
check("chip|young", chip("12-21 17:00:00", "12-21 17:03:00"), true)
check("chip|at_the_bound", chip("12-21 17:00:00", "12-21 17:04:00"), true)
check("chip|past_the_bound", chip("12-21 17:00:00", "12-21 17:04:01"), false)
check("chip|clock_set_back", chip("12-21 17:00:00", "12-21 16:59:59"), false)
check("chip|opening_bell", chip("12-21 09:29:00", "12-21 09:31:00"), false)
check("chip|premarket_starts", chip("12-22 03:59:00", "12-22 04:01:00"), false)
check("chip|after_hours_end", chip("12-21 19:59:00", "12-21 20:01:00"), false)
check("chip|night_starts", chip("12-21 20:59:00", "12-21 21:01:00"), false)
check("chip|inside_the_night", chip("12-21 23:59:00", "12-22 00:01:00"), true)
check("chip|weekend", chip("12-19 12:00:00", "12-19 12:03:00"), true)

// ── the merge ──
let t0 = et("12-21 17:00:00")
func full(_ ticker: String, price: Double = 100, day: String? = "2026-12-21") -> TrackedAsset {
    var a = TrackedAsset(ticker: ticker, price: price)
    a.sparklineData = [1, 2, 3]; a.sparkFrom = 0.1; a.sparkTo = 0.9; a.sparkDay = day
    a.extendedPrice = 101; a.extendedChangePercent = 1; a.extendedSession = .afterHours
    a.extendedSparkline = [3, 4]; a.extendedRegularShare = 0.6; a.extendedSpanTo = 0.7
    return a
}
func merged(_ fresh: [TrackedAsset], _ shown: [TrackedAsset], complete: Bool = false,
            shownAt: Date? = nil, now: Date) -> [TrackedAsset] {
    TrackingRowCarryOver.rows(fresh, complete: complete, shown: shown, shownAt: shownAt, now: now)
}
let live = merged([full("JOBY"), full("AAPL")], [], complete: true, now: t0)
check("stamp|chip", live[0].printReceivedAt, t0)
check("stamp|own_line_is_not_a_kept_one", live[0].lineWasKept, false)
check("stamp|no_chip_carries_none",
      merged([TrackedAsset(ticker: "X")], [], complete: true, now: t0)[0].printReceivedAt == nil, true)

let t1 = t0.addingTimeInterval(30)
let kept = merged([TrackedAsset(ticker: "JOBY"), full("AAPL")], live, now: t1)[0]
check("keep|line", kept.sparklineData, [1, 2, 3])
check("keep|line_span_travels_with_it", [kept.sparkFrom, kept.sparkTo], [0.1, 0.9])
check("keep|line_day_travels_with_it", kept.sparkDay, "2026-12-21")
check("keep|line_is_marked", kept.lineWasKept, true)
check("keep|chip", [kept.extendedPrice ?? 0, kept.extendedChangePercent ?? 0], [101, 1])
check("keep|chip_session", kept.extendedSession, .afterHours)
check("keep|tail", kept.extendedSparkline + [kept.extendedRegularShare ?? 0, kept.extendedSpanTo ?? 0], [3, 4, 0.6, 0.7])
check("keep|chip_first_stamp", kept.printReceivedAt, t0)

// A complete answer: a blank LINE after one of the same day is a failed read; no chip is the answer.
let whole = merged([TrackedAsset(ticker: "JOBY")], live, complete: true, now: t1)[0]
check("complete|same_day_line_kept", whole.sparklineData, [1, 2, 3])
check("complete|chip_dropped", whole.extendedPrice == nil && whole.extendedSparkline.isEmpty, true)
let nextDay = merged([TrackedAsset(ticker: "JOBY")], live, complete: true, now: et("12-22 09:30:00"))[0]
check("complete|gone_at_the_next_bell", nextDay.sparklineData.isEmpty, true)

// The line's OWN day decides, never when it arrived. A stock with no trade before 11:00 is
// sent yesterday's line at 10:45: it must not come back at 14:00 beside today's price.
let thin = merged([full("THIN", day: "2026-12-18")], [], complete: true, now: et("12-21 10:45:00"))
check("day|yesterdays_line_received_today_is_shown", thin[0].sparklineData, [1, 2, 3])
check("day|yesterdays_line_received_today_is_not_kept",
      merged([TrackedAsset(ticker: "THIN")], thin, now: et("12-21 14:00:00"))[0].sparklineData.isEmpty, true)
check("day|unknown_day_is_not_kept",
      merged([TrackedAsset(ticker: "JOBY")], [full("JOBY", day: nil)], now: t1)[0].sparklineData.isEmpty, true)
check("day|garbage_is_not_kept",
      merged([TrackedAsset(ticker: "JOBY")], [full("JOBY", day: "")], now: t1)[0].sparklineData.isEmpty, true)

var freshLine = TrackedAsset(ticker: "JOBY"); freshLine.sparklineData = [9, 9]; freshLine.sparkDay = "2026-12-21"
let won = merged([freshLine], live, now: t1)[0]
check("fresh|line_wins", won.sparklineData, [9, 9])
check("fresh|line_is_its_own", won.lineWasKept, false)
check("fresh|line_and_kept_chip", won.extendedPrice, 101)
var freshChip = full("JOBY"); freshChip.extendedPrice = 102; freshChip.extendedChangePercent = 2
let newer = merged([freshChip], live, now: t1)[0]
check("fresh|chip_wins", [newer.extendedPrice ?? 0, newer.extendedChangePercent ?? 0], [102, 2])
check("fresh|chip_stamp", newer.printReceivedAt, t1)

// The answer has its own chip but its line was cut, so the server sent no tail either (it hangs
// the tail off the line): the kept line takes its tail back, or it is stretched over the axis.
func chipOnly(_ price: Double = 100) -> TrackedAsset {
    var a = TrackedAsset(ticker: "JOBY", price: price)
    a.extendedPrice = 103; a.extendedChangePercent = 3; a.extendedSession = .afterHours
    return a
}
func tail(_ a: TrackedAsset) -> [Double] {
    a.extendedSparkline + [a.extendedRegularShare ?? 0, a.extendedSpanTo ?? 0]
}
let both = merged([chipOnly()], live, now: t1)[0]
check("tail|returns_with_its_line", tail(both), [3, 4, 0.6, 0.7])
check("tail|the_chip_is_the_answers", both.extendedPrice, 103)
check("tail|the_chips_stamp_is_the_answers", both.printReceivedAt, t1)
check("tail|over_a_complete_answer_too", tail(merged([chipOnly()], live, complete: true, now: t1)[0]), [3, 4, 0.6, 0.7])
check("tail|is_trades_not_a_price", tail(merged([chipOnly(100.01)], live, now: t0.addingTimeInterval(3600))[0]), [3, 4, 0.6, 0.7])
check("tail|not_past_the_bell", tail(merged([chipOnly()], live, now: et("12-21 20:00:01"))[0]), [0, 0])
check("tail|not_without_its_line", tail(merged([chipOnly()], [full("JOBY", day: "2026-12-18")], now: t1)[0]), [0, 0])
check("tail|undated_is_not_kept", tail(merged([chipOnly()], [full("JOBY")], now: t1)[0]), [0, 0])
check("tail|from_the_saved_rows", tail(merged([chipOnly()], [full("JOBY")], shownAt: et("12-21 16:20:00"), now: t0)[0]), [3, 4, 0.6, 0.7])
var ownLine = chipOnly(); ownLine.sparklineData = [9, 9]; ownLine.sparkDay = "2026-12-21"
check("tail|a_fresh_line_without_one_has_none", tail(merged([ownLine], live, now: t1)[0]), [0, 0])
var ownTail = chipOnly(); ownTail.extendedSparkline = [8]; ownTail.extendedRegularShare = 0.5; ownTail.extendedSpanTo = 0.9
check("tail|its_own_wins", tail(merged([ownTail], live, now: t1)[0]), [8, 0.5, 0.9])
check("tail|never_without_a_chip", tail(merged([TrackedAsset(ticker: "JOBY")], live, complete: true, now: t1)[0]), [0, 0])

let moved = merged([TrackedAsset(ticker: "JOBY", price: 100.01)], live, now: t1)[0]
check("price_moved|chip_dropped", moved.extendedPrice == nil && moved.extendedSparkline.isEmpty, true)
check("price_moved|line_kept", moved.sparklineData, [1, 2, 3])
check("price_moved|price_is_the_new_one", moved.price, 100.01)
let unknown = merged([TrackedAsset(ticker: "JOBY", price: 100, priceKnown: false)], live, now: t1)[0]
check("price_unknown|chip_dropped", unknown.extendedPrice == nil, true)
check("price_unknown|line_kept", unknown.sparklineData, [1, 2, 3])
let gone = merged([TrackedAsset(ticker: "JOBY", isDelisted: true)], live, now: t1)[0]
check("delisted|keeps_nothing", gone.sparklineData.isEmpty && gone.extendedPrice == nil, true)

// Rows come from the answer alone: its order, no removed ticker back, a new one as it is.
let rows = merged([TrackedAsset(ticker: "NEW"), TrackedAsset(ticker: "aapl")], live, now: t1)
check("rows|only_the_answers", rows.map(\.ticker), ["NEW", "aapl"])
check("rows|new_ticker_blank", rows[0].sparklineData.isEmpty, true)
check("rows|case_insensitive", rows[1].sparklineData, [1, 2, 3])
check("rows|case_insensitive_both_ways",
      merged([TrackedAsset(ticker: "JOBY")], [full("joby")], now: t1)[0].sparklineData, [1, 2, 3])
check("rows|empty_answer", merged([], live, now: t1).count, 0)
check("rows|nothing_shown", merged([TrackedAsset(ticker: "JOBY")], [], now: t1)[0].sparklineData.isEmpty, true)
check("rows|duplicate_shown_does_not_trap", merged([TrackedAsset(ticker: "JOBY")], live + live, now: t1).count, 1)

// Partial after partial: the chip ages from when it was RECEIVED, not from the last merge.
let second = merged([TrackedAsset(ticker: "JOBY")], [kept], now: t0.addingTimeInterval(239))[0]
check("chain|chip_still_young", second.extendedPrice, 101)
let third = merged([TrackedAsset(ticker: "JOBY")], [second], now: t0.addingTimeInterval(241))[0]
check("chain|chip_expires_from_its_first_receipt", third.extendedPrice == nil, true)
check("chain|line_stays", third.sparklineData, [1, 2, 3])
let over = merged([full("JOBY")], [third], now: t0.addingTimeInterval(300))[0]
check("chain|its_own_line_ends_the_mark", over.lineWasKept, false)

// The saved snapshot's chips carry no stamp: they are as old as the snapshot.
let seed = [full("JOBY")]
let fromSeed = merged([TrackedAsset(ticker: "JOBY")], seed, shownAt: et("12-21 16:30:00"), now: t0)[0]
check("seed|same_day_line", fromSeed.sparklineData, [1, 2, 3])
check("seed|old_chip_dropped", fromSeed.extendedPrice == nil, true)
check("seed|young_chip_kept",
      merged([TrackedAsset(ticker: "JOBY")], seed, shownAt: et("12-21 16:58:00"), now: t0)[0].extendedPrice, 101)
check("seed|undated_chip_dropped", merged([TrackedAsset(ticker: "JOBY")], seed, now: t0)[0].extendedPrice == nil, true)
check("seed|yesterdays_line_dropped",
      merged([TrackedAsset(ticker: "JOBY")], [full("JOBY", day: "2026-12-18")], now: t0)[0].sparklineData.isEmpty, true)

// A coin by its class or by its symbol follows New York's date, not the stock session.
for (name, ticker, kind) in [("by_class", "BTC", "Crypto"), ("by_symbol", "BTCUSD", "Stock")] {
    var coin = full(ticker, day: "2026-12-18"); coin.assetType = kind
    let sat = merged([TrackedAsset(ticker: ticker)], [coin], now: et("12-19 12:00:00"))[0]
    check("coin|\(name)_yesterday_dropped", sat.sparklineData.isEmpty, true)
    coin.sparkDay = "2026-12-19"
    let same = merged([TrackedAsset(ticker: ticker)], [coin], now: et("12-19 12:00:00"))[0]
    check("coin|\(name)_today_kept", same.sparklineData, [1, 2, 3])
}
let stock = merged([TrackedAsset(ticker: "JOBY")], [full("JOBY", day: "2026-12-18")], now: et("12-20 12:00:00"))[0]
check("coin|a_stock_line_stays_over_the_weekend", stock.sparklineData, [1, 2, 3])

// ── the saved file: the answer's bytes plus the lines the screen had kept ──
let toSave = TrackingRowCarryOver.keptLines(in: [kept, live[1], TrackedAsset(ticker: "BLANK")])
check("file|only_kept_lines", toSave.map(\.ticker), ["JOBY"])
let encoded = try! JSONEncoder().encode(toSave)
let decoded = try! JSONDecoder().decode([TrackingRowCarryOver.KeptLine].self, from: encoded)
let back = TrackingRowCarryOver.rows([TrackedAsset(ticker: "joby", price: 100), full("AAPL")], with: decoded)
check("file|line_back", back[0].sparklineData, [1, 2, 3])
check("file|span_back", [back[0].sparkFrom, back[0].sparkTo], [0.1, 0.9])
check("file|day_back", back[0].sparkDay, "2026-12-21")
check("file|still_marked_as_kept", back[0].lineWasKept, true)
check("file|no_chip_is_saved_with_it", back[0].extendedPrice == nil, true)
check("file|no_tail_without_a_saved_chip", tail(back[0]), [0, 0])
check("file|own_line_untouched", back[1].lineWasKept, false)
let bothSaved = try! JSONDecoder().decode([TrackingRowCarryOver.KeptLine].self,
                                          from: JSONEncoder().encode(TrackingRowCarryOver.keptLines(in: [both])))
check("file|tail_back_beside_the_saved_chip", tail(TrackingRowCarryOver.rows([chipOnly()], with: bothSaved)[0]), [3, 4, 0.6, 0.7])
check("file|own_tail_wins", tail(TrackingRowCarryOver.rows([ownTail], with: bothSaved)[0]), [8, 0.5, 0.9])
var bare = kept; bare.extendedSparkline = []; bare.extendedRegularShare = nil; bare.extendedSpanTo = nil
let bareSaved = try! JSONDecoder().decode([TrackingRowCarryOver.KeptLine].self,
                                          from: JSONEncoder().encode(TrackingRowCarryOver.keptLines(in: [bare])))
check("file|a_line_with_no_tail_round_trips", tail(TrackingRowCarryOver.rows([chipOnly()], with: bareSaved)[0]), [0, 0])
check("file|own_line_wins", TrackingRowCarryOver.rows([freshLine], with: decoded)[0].sparklineData, [9, 9])
check("file|a_line_for_no_row_is_ignored", TrackingRowCarryOver.rows([full("AAPL")], with: decoded).count, 1)
check("file|delisted_row_gets_none",
      TrackingRowCarryOver.rows([TrackedAsset(ticker: "JOBY", isDelisted: true)], with: decoded)[0].sparklineData.isEmpty, true)
check("file|the_next_day_drops_it",
      merged([TrackedAsset(ticker: "JOBY")], back, now: et("12-22 10:00:00"))[0].sparklineData.isEmpty, true)
check("file|nothing_kept", TrackingRowCarryOver.rows([full("AAPL")], with: [])[0].sparklineData, [1, 2, 3])

print("DONE|\(failures)")
"""


def _run_swift(carry: str) -> str:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable — Swift cannot be executed on this host")
    source = _HOURS.read_text(encoding="utf-8") + _STUBS + carry + _HARNESS
    try:
        proc = subprocess.run(
            ["xcrun", "swift", "-"], input=source,
            text=True, capture_output=True, timeout=240, env={**os.environ},
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not run swift: {type(exc).__name__}: {exc}")
    if "DONE|" not in proc.stdout:
        pytest.fail(
            "the Swift harness did not run to completion — usually a file stopped compiling "
            "standalone (a SwiftUI import or a new app type will do it).\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr[-4000:]}"
        )
    return proc.stdout


@pytest.fixture(scope="module")
def swift_output() -> str:
    return _run_swift(_CARRY.read_text(encoding="utf-8"))


def test_every_carry_over_case(swift_output: str):
    failures = [line for line in swift_output.splitlines() if line.startswith("FAIL|")]
    assert not failures, "mismatches:\n  " + "\n  ".join(line.replace("|", "  ") for line in failures)


def test_the_harness_ran_every_case(swift_output: str):
    """Anti-vacuity: a harness that stopped early would pass the test above."""
    ran = {line.split("|", 1)[1] for line in swift_output.splitlines() if line.startswith("ok|")}
    named = set(re.findall(r'check\("([^"\\]+)"', _HARNESS))
    assert len(named) >= 75, len(named)
    assert named <= ran, sorted(named - ran)
    assert {"coin|by_class_yesterday_dropped", "coin|by_symbol_yesterday_dropped"} <= ran


# ── source guards: the wiring ────────────────────────────────────────────────

def _strip(src: str) -> str:
    return "\n".join(re.sub(r"//.*$", "", line) for line in src.splitlines())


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


def _vm() -> str:
    return _strip(_VM.read_text(encoding="utf-8"))


_FEED = "private func loadTrackingFeed() async -> Bool"
_LOAD = "private func performLoad() async"
_HELD = "private func saveHeldSnapshotOnceWhole()"
_IDENTITY = "func handleIdentityChange(isActiveTab: Bool) async"


def test_the_chip_bound_is_the_servers_own():
    import app.services.tracking_service as ts

    src = _strip(_CARRY.read_text(encoding="utf-8"))
    bound = re.search(r"static let printMaxAgeSeconds: TimeInterval = (\d+)", src)
    assert bound and int(bound.group(1)) == ts._EXTENDED_STALE_EXTRA_SECONDS


def test_the_stamps_never_travel_on_the_wire():
    models = _strip(_MODELS.read_text(encoding="utf-8"))
    row = _block(models, "struct TrackedAsset: Identifiable")
    assert "var printReceivedAt: Date? = nil" in row and "var lineWasKept: Bool = false" in row
    dto = _block(models, "struct TrackedAssetDTO")
    assert "ReceivedAt" not in dto and "lineWasKept" not in dto


def test_the_lines_day_comes_from_the_server():
    """Decoded leniently (an older server sends none) and carried onto the row; without it the
    app keeps no line at all, silently."""
    dto = _flat(_block(_strip(_MODELS.read_text(encoding="utf-8")), "struct TrackedAssetDTO"))
    assert "let sparkDay: String?" in dto
    assert 'case sparkDay = "spark_day"' in dto
    assert "sparkDay = lenient(String.self, .sparkDay)" in dto
    assert "sparkDay: sparkDay" in dto[dto.index("func toTrackedAsset()"):]


def _check_wiring(vm: str) -> None:
    feed = _flat(_block(vm, _FEED))
    assert "let feedComplete: Bool = feed.complete ?? true" in feed
    assert ("self.trackedAssets = TrackingRowCarryOver.rows( feed.assets.map { $0.toTrackedAsset() }, "
            "complete: feedComplete, shown: shownIsSeed ? (snapshotSeed?.assets ?? []) : trackedAssets, "
            "shownAt: shownIsSeed ? snapshotSeedSavedAt : nil, now: Date() )") in feed
    # The held save runs once the answer is recorded as whole (or not), never on a failure.
    assert ("self.scheduleFeedCatchUp(complete: feedComplete) self.saveHeldSnapshotOnceWhole() "
            "return true } catch {") in feed
    assert feed.count("saveHeldSnapshotOnceWhole()") == 1


def _check_every_load_is_saved_with_its_kept_lines(vm: str) -> None:
    """A partial list is SAVED: its prices and membership are the newest there are (keeping an
    older file instead painted a ticker removed elsewhere back as a holding, review 2026-12-24).
    What it lacks travels beside it, and the whole list follows."""
    load = _flat(_block(vm, _LOAD))
    capture = load.index("let capturedFeedComplete = lastFeedComplete")
    assert load.index("let capturedFeedBody = lastLiveFeedBody") < capture
    assert capture < load.index("await portfolioStore.purgeTickers("), "captured with the body it describes"
    assert ("insights: insights ) TrackingSnapshot.setKeptLines(of: capturedAssets, in: &parts) "
            "snapshotStore.save(parts: parts, payload: payload, savedAt: capturedAt, epoch: snapshotEpoch) "
            "heldSnapshot = capturedFeedComplete ? nil : HeldSnapshot( parts: parts, payload: payload, "
            "epoch: snapshotEpoch, generation: generation ) saveHeldSnapshotOnceWhole()") in load


def _snapshot() -> str:
    return _strip((_IOS / "Core" / "Repositories" / "TrackingSnapshot.swift").read_text(encoding="utf-8"))


def _check_the_file(src: str) -> None:
    decode = _flat(_block(src, "static func decode(parts: [String: Data], apiClient: APIClient)"))
    assert "let kept = await decodeKeptLines(parts[keptLinesPart], apiClient: apiClient)" in decode
    assert "TrackingRowCarryOver.rows(feed.assets.map { $0.toTrackedAsset() }, with: kept)" in decode
    # An optional part that never costs the list: absent or unreadable, the rows still open.
    read = _flat(_block(src, "private static func decodeKeptLines("))
    assert "guard let body else { return [] }" in read
    assert "return []" in read[read.index("catch"):] and "throw" not in read
    assert ("do { return try await apiClient.decodeBody([TrackingRowCarryOver.KeptLine].self, from: body) } "
            "catch") in read, "the saved lines are never read back"
    write = _flat(_block(src, "static func setKeptLines("))
    assert write.index("parts[keptLinesPart] = nil") < write.index("guard !kept.isEmpty else { return }"), (
        "a held load's earlier kept lines would stay beside the whole list")
    assert "let kept = TrackingRowCarryOver.keptLines(in: rows)" in write
    assert "do { parts[keptLinesPart] = try JSONEncoder().encode(kept) } catch" in write, (
        "the kept lines are never written")
    required = re.search(r"requiredParts:\s*\[(.*?)\]", src, re.S)
    assert required and "keptLinesPart" not in required.group(1)
    # A part over its cap refuses the WHOLE save: a line and its tail, ~20 characters a point.
    from app.config import settings
    from app.services import tracking_service as ts
    points = 30 + ts._AFTER_HOURS_SPARK_POINTS
    cap = re.search(r"TrackingSnapshot\.keptLinesPart: ([\d* ]+),", src)
    assert cap and eval(cap.group(1)) >= int(settings.WATCHLIST_MAX_ITEMS) * (points * 22 + 200)


def test_the_file_carries_the_kept_lines():
    _check_the_file(_snapshot())


@pytest.mark.parametrize("old, new", [
    ("parts[keptLinesPart] = try JSONEncoder().encode(kept)", "_ = try JSONEncoder().encode(kept)"),
    ("let kept = TrackingRowCarryOver.keptLines(in: rows)", "let kept: [TrackingRowCarryOver.KeptLine] = []"),
    ("return try await apiClient.decodeBody([TrackingRowCarryOver.KeptLine].self, from: body)", "return []"),
    ("with: kept)", "with: [])"),
    ("        parts[keptLinesPart] = nil\n", ""),
])
def test_the_file_guards_are_not_vacuous(old, new):
    src = _snapshot()
    assert old in src, f"mutation target vanished: {old!r}"
    with pytest.raises((AssertionError, ValueError)):
        _check_the_file(src.replace(old, new, 1))


def _check_held_save(vm: str) -> None:
    held = _flat(_block(vm, _HELD))
    assert ("guard lastFeedComplete, let held = heldSnapshot, let feedBody = lastLiveFeedBody "
            "else { return } heldSnapshot = nil") in held, "only a whole feed completes it, and once"
    for token in ("held.generation == loadGeneration",
                  "held.parts[TrackingSnapshot.portfoliosPart] == portfolioStore.lastLiveBody",
                  "held.payload.activePortfolioId == portfolioStore.activePortfolioId",
                  "heldTickers == wholeTickers"):
        assert token in held, f"the held save no longer checks `{token}`"
        assert held.index(token) < held.index("snapshotStore.save(")
    assert "epoch: held.epoch)" in held, "an edit since the load must void the save (the store's fence)"
    assert ("parts[TrackingSnapshot.assetsPart] = feedBody "
            "TrackingSnapshot.setKeptLines(of: trackedAssets, in: &parts)") in held
    # It holds one account's portfolios (auth.md §7): gone before the hidden-tab gate.
    identity = _flat(_block(vm, _IDENTITY))
    assert "heldSnapshot = nil" in identity
    assert identity.index("heldSnapshot = nil") < identity.index("guard isActiveTab else")


def test_the_wiring():
    vm = _vm()
    _check_wiring(vm)
    _check_every_load_is_saved_with_its_kept_lines(vm)
    _check_held_save(vm)


@pytest.mark.parametrize("check, old, new", [
    (_check_wiring, "complete: feedComplete,\n", "complete: true,\n"),
    (_check_wiring, "shownAt: shownIsSeed ? snapshotSeedSavedAt : nil", "shownAt: Date()"),
    (_check_wiring, "            self.saveHeldSnapshotOnceWhole()\n", ""),
    (_check_every_load_is_saved_with_its_kept_lines, "            snapshotStore.save(parts", "            if capturedFeedComplete { return }\n            snapshotStore.save(parts"),
    (_check_every_load_is_saved_with_its_kept_lines, "TrackingSnapshot.setKeptLines(of: capturedAssets, in: &parts)", ""),
    (_check_every_load_is_saved_with_its_kept_lines, "let capturedFeedComplete = lastFeedComplete", "let capturedFeedComplete = true"),
    (_check_every_load_is_saved_with_its_kept_lines, "heldSnapshot = capturedFeedComplete ? nil : HeldSnapshot(", "_ = HeldSnapshot("),
    (_check_held_save, "TrackingSnapshot.setKeptLines(of: trackedAssets, in: &parts)", ""),
    (_check_held_save, "guard lastFeedComplete, let held", "guard let held"),
    (_check_held_save, "              heldTickers == wholeTickers else {", "              true else {"),
    (_check_held_save, "held.generation == loadGeneration,", "true,"),
    (_check_held_save, "epoch: held.epoch)", "epoch: snapshotStore.epoch)"),
    (_check_held_save, "        heldSnapshot = nil\n        snapshotSeed = nil\n", "        snapshotSeed = nil\n"),
])
def test_the_wiring_guards_are_not_vacuous(check, old, new):
    vm = _vm()
    assert old in vm, f"mutation target vanished: {old!r}"
    with pytest.raises((AssertionError, ValueError)):
        check(vm.replace(old, new, 1))
