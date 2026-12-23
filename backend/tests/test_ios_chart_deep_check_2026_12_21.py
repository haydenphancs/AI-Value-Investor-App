"""The asset-detail chart deep check of 2026-12-21: every iOS fix, pinned.

An adversarial review of the chart (data, indicator maths, chart types, Chart Settings, the E
markers, the live updates) confirmed these iOS defects; each test below names its finding:

- MATH-1   a 1-minute 1D chart got 5-minute after-hours / night bars stamped "1min". Since
           2026-12-22 the backend reads a 1-minute chart at 1 minute and says so
           (`bar_interval`): the app stamps what the server says, and the tail, the night and
           the 24-Hour toggle are back on 1 min.
- MATH-2   the MACD readout printed "%.2f": a $0.00001 coin read "0.00 / 0.00 / -0.00".
- MATH-3   the Stoch swatch was not the colour of the %K line it names.
- DRAW-1   the selected chart-type chip was primaryBlue text on its own 15% tint (3.87:1).
- DRAW-3   the sub-chart said "MACD" with no parameters.
- DRAW-6   a one-bar Area chart drew nothing.
- VIEW-1   year / month-year axis labels sat on arbitrary bars ("2007 2012 2018 2024").
- VIEW-2   "Mon 10 AM" labels on a 1W window reaching into last week (two Mondays).
- VIEW-4   a weekly / monthly crosshair said one day.
- VIEW-5   a one-bar daily chart scrubbed over "No chart data"; a one-bar 1D hid its axis.
- stock-chart-4  the stock 1W window was 10 calendar days.
- FLOW-2   the overview replaced /chart's daily bars and dropped today's candle.
- FLOW-3   the quote poll painted today's price into the previous session's last candle.
- stock-chart-3  pre-market, the 1D baseline was the close from two sessions back.
- FLOW-4   the crypto 24 h change kept its load-time anchor and drifted.
- FLOW-5   an index range reload erased the bars of the range already on screen.
- PERF-1   the earnings dates were fetched on every open with the toggle off.
- (markers) two reports in one monthly bar collapsed the median gap and hid every E.

Two kinds of test, as in `test_ios_chart_indicator_math.py`:

* Source scans (Swift-free). Comments are stripped before every assertion (the comment beside
  a fix names the very tokens looked for) and each scan is brace-bound to the declaration it
  means. Each was mutation-checked once (`test_the_scans_fail_on_the_old_code` does it in
  process, on temp copies — never on the shared checkout).
* EXECUTED tests run the real Swift functions, extracted from the source, under
  `xcrun swift -`. They compile Swift: on the owner's Mac they need a build slot (CLAUDE.md
  "Machine safety"). Each has "executed" in its name so a subagent can run
  `-k "not executed"`. They skip when xcrun is missing.

Category 3 (source-scan) + category 1 (pure, executed). No network.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Dict, List

import pytest

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"

PATHS: Dict[str, Path] = {
    "feed": _IOS / "Core/ViewModels/ExtendedHoursFeed.swift",
    "subchart": _IOS / "Views/Molecules/Chart/SubChartCanvas.swift",
    "chart_models": _IOS / "Models/ChartModels.swift",
    "settings_sheet": _IOS / "Views/Molecules/Chart/ChartSettingsSheet.swift",
    "chart_view": _IOS / "Views/Molecules/TickerChartView.swift",
    "detail_models": _IOS / "Models/TickerDetailModels.swift",
    "area": _IOS / "Views/Molecules/Chart/AreaChartRenderer.swift",
    "canvas": _IOS / "Views/Molecules/Chart/MainChartCanvas.swift",
    "axis": _IOS / "Views/Molecules/Chart/ChartXAxisLabels.swift",
    "stock_vm": _IOS / "ViewModels/TickerDetailViewModel.swift",
    "repository": _IOS / "Core/Repositories/StockRepository.swift",
    "market_hours": _IOS / "Core/Utilities/MarketHoursUtil.swift",
    "crypto_vm": _IOS / "ViewModels/CryptoDetailViewModel.swift",
    "index_vm": _IOS / "ViewModels/IndexDetailViewModel.swift",
    "extended_models": _IOS / "Models/ExtendedHoursModels.swift",
}


# ── scanning helpers ──────────────────────────────────────────────────────────────────


def _strip_comments(src: str) -> str:
    """Drop `/* */` blocks and `//` comments; string literals survive intact."""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for line in src.splitlines():
        blanked = re.sub(r'"(?:[^"\\]|\\.)*"', lambda m: '"' + " " * (len(m.group(0)) - 2) + '"', line)
        idx = blanked.find("//")
        out.append(line[:idx] if idx != -1 else line)
    return "\n".join(out)


def _code(key: str) -> str:
    return _strip_comments(PATHS[key].read_text(encoding="utf-8"))


def _raw(key: str) -> str:
    return PATHS[key].read_text(encoding="utf-8")


def _block(src: str, header: str) -> str:
    """The brace-balanced `{ … }` after the first literal `header` (header included)."""
    start = src.find(header)
    assert start != -1, f"{header!r} not found: this scan has drifted (it would be vacuous)"
    open_brace = src.index("{", start)
    depth = 0
    for i in range(open_brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[start: i + 1]
    raise AssertionError(f"unbalanced braces after {header!r}")


def _flat(src: str) -> str:
    return re.sub(r"\s+", " ", src)


def test_the_helpers_are_not_vacuous():
    assert _strip_comments("  // fetchChartEvents(ticker)").strip() == ""
    assert _strip_comments('let s = "a // b" // tail') == 'let s = "a // b" '
    assert _block("x { y { z } w } v", "x {") == "x { y { z } w }"


# ── MATH-1 / MATH-2 / MATH-3 / DRAW-1 / DRAW-3 ─────────────────────────────────────────


def test_math1_the_feed_stamps_bars_with_the_size_the_server_served():
    feed = _code("feed")
    folded = _flat(_block(feed, "static func foldedInterval(_ requested: String) -> String"))
    assert "requested == ChartInterval.oneMin.rawValue ? ChartInterval.fiveMin.rawValue : requested" in folded
    stamped = _flat(_block(feed, "static func stampedInterval(requested: String, barInterval: String?) -> String"))
    assert "barInterval ?? foldedInterval(requested)" in stamped, (
        "an older server's silence must read as its 5-minute fold, never the requested 1min"
    )
    fetch = _flat(_block(feed, "func fetchOnce("))
    assert "let stamped = Self.stampedInterval(requested: requested, barInterval: dto.barInterval)" in fetch
    assert "ExtendedHoursSnapshot(dto: dto, interval: stamped)" in fetch
    assert "OvernightBars(dto: dto, interval: stamped)" in fetch
    assert "interval: requested)" not in fetch and "interval: folded" not in fetch
    dto = _flat(_block(_code("extended_models"), "nonisolated struct ExtendedHoursResponseDTO: Decodable, Sendable"))
    assert 'case barInterval = "bar_interval"' in dto
    assert "barInterval = lenient(String.self, .barInterval)" in dto


def test_math2_the_macd_readout_scales_its_decimals_to_the_price():
    readout = _block(_code("subchart"), "private struct SubChartReadout: View")
    macd_arm = _flat(readout[readout.find("case .macd"):readout.find("case .stochastic")])
    assert "Self.macdDecimals(close: series.close[i])" in macd_arm
    assert macd_arm.count("Self.macdText(") == 3
    assert '"%.2f"' not in macd_arm, "a fixed two decimals is back in the MACD readout"


def test_math3_the_stoch_and_rsi_strokes_are_their_swatches():
    models = _code("chart_models")
    color = _flat(_block(models, "var defaultColor: Color"))
    assert "case .stochastic: return AppColors.primaryGraphic" in color
    canvas = _code("subchart")
    assert "TechnicalIndicatorType.stochastic.defaultColor" in canvas, "the %K stroke is not the swatch"
    assert "TechnicalIndicatorType.rsi14.defaultColor" in canvas


def test_draw3_the_macd_label_names_its_parameters():
    assert 'case macd = "MACD(12,26,9)"' in _code("chart_models")


def test_draw1_the_selected_chart_type_chip_is_opaque_behind_its_ink():
    sheet = _code("settings_sheet")
    assert "AppColors.primaryBlue.opacity(" not in sheet, (
        "primaryBlue text on its own tint is back (3.87:1 in light mode)"
    )
    assert "AppColors.cardBackground" in sheet


# ── DRAW-5/VIEW-3 (pinned in test_ios_chart_extended_window), VIEW-4, DRAW-6, VIEW-5 ────


def test_view4_the_crosshair_labels_a_weekly_or_monthly_bar_as_its_period():
    view = _code("chart_view")
    header = _block(view, "struct ChartScrubHeader")
    assert "let barInterval: ChartInterval?" in header
    assert "displayedRange.formatDateForCrosshair(point.date, interval: barInterval)" in _flat(header)
    assert "barInterval: seriesBox.builtKey?.stamp.interval ?? displayedInterval" in _flat(view)
    models = _code("detail_models")
    fmt = _flat(_block(models, "func formatDateForCrosshair(_ dateString: String, interval: ChartInterval?) -> String"))
    assert "guard interval == .weekly || interval == .monthly," in fmt
    assert "if interval == .monthly { return ChartDateFormatters.monthYearFull.string(from: date) }" in fmt
    assert "value: -((weekday + 5) % 7), to: date)" in fmt and '"Wk of "' in fmt
    assert 'static let monthYearFull: DateFormatter = marketFormatter("MMM yyyy")' in models


def test_draw6_a_one_bar_area_chart_draws_its_bar():
    area = _flat(_block(_code("area"), "struct AreaChartRenderer"))
    assert "if range.count == 1, range.upperBound == series.count, let last = series.close.last {" in area
    assert "Path(ellipseIn:" in area


def test_view5_the_axis_and_the_scrub_follow_the_canvas_predicate():
    view = _code("chart_view")
    pred = _flat(_block(view, "private func canvasDrawsBars(_ frame: ChartFrame) -> Bool"))
    assert "frame.drawRange.count > 1 || (usesIntradayTimeMapping && !frame.isEmpty)" in pred
    flat = _flat(view)
    assert "canScrub: !awaiting && canvasDrawsBars(frame)," in flat
    assert "if canvasDrawsBars(frame) { ChartXAxisLabels(" in flat
    assert "if frame.drawRange.count > 1 { ChartXAxisLabels(" not in flat
    # The canvas's own rule is the one mirrored: if it changes, this test must be revisited.
    canvas = _flat(_code("canvas"))
    assert "if frame.drawRange.count > 1 || (useIntradayTimeMapping && frame.drawRange.count == 1) {" in canvas


# ── VIEW-1 / VIEW-2 / stock-chart-4 ────────────────────────────────────────────────────


def test_view1_year_and_month_labels_go_to_calendar_boundaries():
    axis = _code("axis")
    bars = _flat(_block(axis, "private func barLabels(width: CGFloat) -> [Label]"))
    assert ("if format === ChartDateFormatters.year || format === ChartDateFormatters.monthYear {"
            in bars)
    assert "if wantsBoundaries, !boundaries.isEmpty { return boundaries }" in bars
    fn = _flat(_block(axis, "private func boundaryLabels("))
    assert "series.lowerBound(key)" in fn and "range.contains(i)" in fn
    assert "x - previous.x < Self.minBoundarySpacing" in fn
    assert "if i == 0 {" in fn, "a series' first bar is a year boundary again"


def test_view2_weekday_labels_only_when_the_whole_window_is_this_week():
    fmt = _flat(_block(_code("axis"), "private static func format(first: String, last: String) -> DateFormatter"))
    assert "calendar.isDate(a, equalTo: now, toGranularity: .weekOfYear)" in fmt
    assert "calendar.isDate(b, equalTo: now, toGranularity: .weekOfYear)" in fmt


def test_stock_chart_4_a_week_is_seven_calendar_days_for_every_asset():
    cutoff = _flat(_block(_code("chart_view"), "private static func computeCutoff("))
    assert "case .oneWeek: shifted = calendar.date(byAdding: .day, value: -7, to: reference)" in cutoff
    assert "-10" not in cutoff


# ── FLOW-2 + the cached overview / FLOW-3 / stock-chart-3 ─────────────────────────────


def test_flow2_the_overview_never_drops_todays_candle_or_covers_newer_bars():
    vm = _code("stock_vm")
    apply = _flat(_block(vm, "private func applyOverview("))
    assert "fetchedAt: Date = Date()," in apply
    assert ("let shownRunsPastOverview: Bool = sameStampShown && !requestedStamp.interval.isIntraday "
            "&& shownNewestDay > overviewNewestDay") in apply
    assert "let overviewIsOlder: Bool = sameStampShown && fetchedAt < (self.chartFetchedAt ?? .distantPast)" in apply
    keep = apply[apply.find("let keepShownBars"):apply.find("if keepShownBars")]
    assert "|| shownRunsPastOverview" in keep and "|| overviewIsOlder" in keep
    assert "self.noteChartFetched(at: fetchedAt)" in apply
    # A daily chart whose overview bars were just WRITTEN and stop before today re-reads the
    # range-tap route (a new screen on a cached overview; fix-pass review of FLOW-2), off the
    # load's path.
    # Daily on 3M/6M/1Y only (weekly / monthly / ALL `/chart` come from the same settled
    # history as the overview's), never for a delisted listing (review round 3).
    assert ("let overviewMissesToday: Bool = !keepShownBars && requestedStamp.interval == .daily "
            "&& requestedStamp.range != .all && display.delisting == nil "
            "&& Self.barsMissTodaysSession(newestDay: overviewNewestDay)") in apply
    # A `/chart` read for this stamp already in flight brings today's candle: the overview
    # neither supersedes it nor asks again (review round 3, FP-STOCK-FLOW-3).
    assert ("let inFlightCoversToday: Bool = overviewMissesToday && self.inFlightChartFetch.map "
            "{ $0.stamp == requestedStamp && $0.gen == self.chartRequestGen } == true") in apply
    assert "if !display.chartPricePoints.isEmpty && !inFlightCoversToday { self.chartRequestGen += 1 }" in apply
    assert ("} else if !keepBarsOnScreen && !drewFirstPaint "
            "&& (keptBarsAreOlder || (overviewMissesToday && !inFlightCoversToday)) {") in apply
    assert apply.find("let inFlightCoversToday") < apply.find("if keepShownBars {"), (
        "the in-flight check must decide before the generation bump"
    )
    fetch = _flat(_block(vm, "private func fetchChartData(_ ticker: String, range: ChartTimeRange, reportFailure: Bool = true) async"))
    assert ("inFlightChartFetch = (requested, gen) "
            "defer { if inFlightChartFetch?.gen == gen { inFlightChartFetch = nil } }") in fetch
    assert fetch.find("inFlightChartFetch = (requested, gen)") < fetch.find("try await stockRepository.getStockChart(")
    tail = apply[apply.find("(keptBarsAreOlder || (overviewMissesToday && !inFlightCoversToday)) {"):]
    assert "Task { [weak self] in await self?.fetchChartData(ticker, range: range, reportFailure: false) }" in tail
    assert "await self.fetchChartData(ticker, range: requestedStamp.range" not in apply, (
        "the advisory re-read blocks the load (and the un-veil) again"
    )
    miss = _flat(_block(vm, "nonisolated static func barsMissTodaysSession(newestDay: String, now: Date = Date()) -> Bool"))
    assert "MarketHoursUtil.etDayKey(at: MarketHoursUtil.numbersSessionDay(at: now))" in miss
    assert "guard session == today, !newestDay.isEmpty else { return false }" in miss
    assert "return newestDay < today" in miss
    assert "self.noteChartFetched(at: Date())" not in apply
    assert "fetchedAt < asOf" in apply, "a cached overview steps the header price back again"
    callers = re.findall(r"applyOverview\(response,[^)]*\)", _flat(vm))
    assert len(callers) == 2 and all("fetchedAt: fetch.capturedAt" in c for c in callers), (
        f"an applyOverview caller drops the answer's time: {callers}"
    )
    repo = _flat(_block(_code("repository"), "func fetchStockOverview("))
    assert "return RepositoryFetch(value: hit.value, body: nil, capturedAt: hit.storedAt)" in repo
    assert "capturedAt: Date())" in repo  # the miss: answered now
    helper = _flat(_block(_code("repository"), "private func getCachedWithTime<T>("))
    assert "return (value, entry.timestamp)" in helper


def test_flow3_the_poll_patches_only_todays_trading_bar():
    # Body pinned in test_ios_detail_extended_hours (the live-poll test); the helper exists:
    vm = _code("stock_vm")
    assert "static func livePatchedBars(_ bars: [StockPricePoint], interval: ChartInterval, price: Double," in vm
    mh = _flat(_block(_code("market_hours"), "nonisolated static func etDayKey(at instant: Date = Date()) -> String"))
    assert "dayKey(instant)" in mh


def test_stock_chart_3_premarket_baseline_is_the_last_close():
    vm = _code("stock_vm")
    close = _flat(_block(vm, "var chartPreviousClose: Double?"))
    first = close.find("if chartShowsOnlyTodaysPreMarket {")
    assert first != -1 and first < close.find("if let data = tickerData {"), (
        "the pre-market rule must decide before price − change"
    )
    gate = _flat(_block(vm, "private var chartShowsOnlyTodaysPreMarket: Bool"))
    assert "switch MarketHoursUtil.liveSessionStatus() { case .preMarket?: break case .open?:" in gate
    # From 09:30 the header decides, not the clock: a pre-open quote keeps the last close as
    # the baseline until a read made after the open lands (fix-pass review of stock-chart-3).
    open_arm = gate[gate.find("case .open?:"):gate.find("default:")]
    assert "guard let asOf = headerPriceAsOf else { return false }" in open_arm
    assert "MarketHoursUtil.numbersSessionDay(at: asOf)" in open_arm
    assert "guard readSession != MarketHoursUtil.etDayKey() else { return false }" in open_arm
    assert "default: return false" in gate, "the night must keep price − change"
    assert "minute < MarketHoursUtil.regularOpenMinuteOfDay" in gate and "newest.date.hasPrefix(today)" in gate


# ── FLOW-4 / FLOW-5 / PERF-1 / markers ─────────────────────────────────────────────────


def test_flow4_the_crypto_24h_anchor_rolls_forward():
    vm = _code("crypto_vm")
    tick = _flat(_block(vm, "private func refreshChartOnly() async"))
    assert "await refreshedRollingAnchor(range: range, interval: interval)" in tick
    assert "let anchor: Double? = freshAnchor ?? (data.changeKnown ? data.currentPrice - data.priceChange : nil)" in tick
    assert "let anchor = data.currentPrice - data.priceChange" not in tick
    read = _flat(_block(vm, "private func refreshedRollingAnchor("))
    assert "Self.rollingAnchorMaxAge" in read and "core.changeKnown != false" in read
    assert "data.currentPrice = core" not in read, "the anchor read must never move the header price"


def test_flow5_an_index_reload_keeps_the_bars_of_the_range_on_screen():
    vm = _code("index_vm")
    helper = _flat(_block(vm, "private func showsBars(range: ChartTimeRange, interval: ChartInterval) -> Bool"))
    assert "lastChartStamp == ChartBarsStamp(range: range, interval: interval, hasBars: true)" in helper
    reload = _block(vm, "let light = try await StockRepository.shared.getIndexQuote(")
    flat = _flat(_block(vm, "func loadChartData(") if "func loadChartData(" in vm else reload)
    assert "if light.chartData.isEmpty && !showsThisRange { data.chartPricePoints = [] }" in flat
    catch_arm = flat[flat.find("} catch {"):]
    assert "if showsBars(range: range, interval: interval) {" in catch_arm


def test_perf1_earnings_dates_are_fetched_only_when_drawn():
    vm = _code("stock_vm")
    load = _flat(_block(vm, "func loadTickerData() {"))
    assert "if self.chartSettings.showEarningsDates { group.addTask { await self.fetchChartEvents(ticker) } }" in load
    flat = _flat(vm)
    assert "chartSettings.$showEarningsDates .dropFirst() .removeDuplicates()" in flat
    sink = flat[flat.find("chartSettings.$showEarningsDates"):]
    sink = sink[:sink.find(".store(in: &cancellables)")]
    assert "guard let self, show, self.chartEventDates == nil" in sink
    fetch = _flat(_block(vm, "private func fetchChartEvents(_ ticker: String) async"))
    assert "guard !isFetchingChartEvents else { return }" in fetch


def test_markers_one_per_bar_before_the_median_gap():
    markers = _flat(_block(_code("canvas"), "private struct ChartEventMarkers: View"))
    assert "idx != lastIdx" in markers and "lastIdx = idx" in markers


def test_math1_the_one_minute_chart_gets_its_night_and_toggle_back():
    """2026-12-22 ("Add the 1-min read"): every 1D interval reads and draws the night, the
    24-Hour toggle works on 1 min, and changing the interval re-reads at once (each interval
    is its own bar size; 1 min is even its own backend read)."""
    vm = _code("stock_vm")
    helper = _flat(_block(vm, "static func feedWantsOvernightBars(range: ChartTimeRange, drawsOvernight: Bool) -> Bool"))
    assert helper.endswith("{ range == .oneDay && drawsOvernight }"), helper
    flat = _flat(vm)
    assert flat.count("setWantsOvernightBars(") == 4
    assert flat.count("setWantsOvernightBars(Self.feedWantsOvernightBars(") == 4
    assert "foldedInterval" not in flat
    night = _flat(_block(vm, "private func refreshChartBeforeNight()"))
    assert ("guard Self.feedWantsOvernightBars(range: selectedChartRange, "
            "drawsOvernight: chartSettings.drawsOvernight),") in night
    feed = _flat(_block(_code("feed"), "func setInterval(_ interval: String)"))
    assert ("guard interval != self.interval else { return } if loop == nil { "
            "self.interval = interval return } start(interval: interval) }") in feed
    sheet = _code("settings_sheet")
    assert "nightIsDrawable" not in sheet and "Overnight trading is drawn at" not in sheet
    toggle = sheet[sheet.find("Toggle(isOn: overnightBinding)"):]
    toggle = _flat(toggle[:toggle.find("Earnings Dates")])
    assert '"Add overnight trading, 9 PM to 4 AM ET, to the 1D chart"' in toggle
    assert ".disabled(" not in toggle


def test_math2_fixpass_the_readout_shrinks_rather_than_truncates():
    readout = _flat(_block(_code("subchart"), "private struct SubChartReadout: View"))
    body = readout[:readout.find("private func text(at i: Int)")]
    assert ".lineLimit(1) .minimumScaleFactor(0.6) .layoutPriority(1)" in body


def test_view1_fixpass_bucket_dates_and_a_pan_stable_step():
    axis = _code("axis")
    assert "var barInterval: ChartInterval? = nil" in _block(axis, "struct ChartXAxisLabels: View")
    fn = _flat(_block(axis, "private func boundaryLabels("))
    assert "case .monthly?: startsInFirstWeek = true" in fn
    assert "case .weekly?: startsInFirstWeek = day - 4 <= 7" in fn
    assert "default: startsInFirstWeek = day <= 7" in fn
    assert "boundaryStep(years: years, budget: count + 1).map { [$0] }" in fn
    step = _flat(_block(axis, "private func boundaryStep(years: Bool, budget: Int) -> Int?"))
    assert "guard let periods = zoomPeriods(years: years) else { return nil }" in step
    zoom = _flat(_block(axis, "private func zoomPeriods(years: Bool) -> Double?"))
    assert "min(frame.slotCount, Double(series.count))" in zoom, "the step must come from the zoom"
    # The LAYOUT follows the zoom too (review round 3, FP-VIEWS-FEED-1).
    labels = _flat(_block(axis, "private func barLabels(width: CGFloat) -> [Label]"))
    assert ("let wantsBoundaries: Bool = boundaryLayoutFromZoom(years: years, budget: count + 1) "
            "?? (boundaries.count >= 2)") in labels
    assert "if wantsBoundaries, !boundaries.isEmpty { return boundaries }" in labels
    assert "if boundaries.count >= 2 { return boundaries }" not in labels
    layout = _flat(_block(axis, "private func boundaryLayoutFromZoom(years: Bool, budget: Int) -> Bool?"))
    assert "return periods / Double(step) >= 2.1" in layout, "no margin: a 42-bar window can hold one boundary"
    assert "return max(barsInWindow - 1, 0) * daysPerBar /" in zoom, "N bars in view span N - 1 bars of dates"
    assert "barInterval: seriesBox.builtKey?.stamp.interval ?? displayedInterval )" in _flat(_code("chart_view"))


# ── the scans fail on the old code (mutation check, in process, on temp copies) ────────

_MUTATIONS: List[tuple] = [
    ("stock_vm", "(keptBarsAreOlder || (overviewMissesToday && !inFlightCoversToday))", "(keptBarsAreOlder)",
     test_flow2_the_overview_never_drops_todays_candle_or_covers_newer_bars),
    ("stock_vm", "!keepShownBars && requestedStamp.interval == .daily", "!keepShownBars && !requestedStamp.interval.isIntraday",
     test_flow2_the_overview_never_drops_todays_candle_or_covers_newer_bars),
    ("stock_vm", "            && requestedStamp.range != .all && display.delisting == nil\n",
     "            && requestedStamp.range != .all\n",
     test_flow2_the_overview_never_drops_todays_candle_or_covers_newer_bars),
    ("stock_vm", "if !display.chartPricePoints.isEmpty && !inFlightCoversToday {",
     "if !display.chartPricePoints.isEmpty {", test_flow2_the_overview_never_drops_todays_candle_or_covers_newer_bars),
    ("stock_vm", "        defer { if inFlightChartFetch?.gen == gen { inFlightChartFetch = nil } }\n", "",
     test_flow2_the_overview_never_drops_todays_candle_or_covers_newer_bars),
    ("axis", "            if wantsBoundaries, !boundaries.isEmpty { return boundaries }",
     "            if boundaries.count >= 2 { return boundaries }",
     test_view1_fixpass_bucket_dates_and_a_pan_stable_step),
    ("stock_vm", "            guard readSession != MarketHoursUtil.etDayKey() else { return false }\n", "",
     test_stock_chart_3_premarket_baseline_is_the_last_close),
    ("feed", "        barInterval ?? foldedInterval(requested)", "        foldedInterval(requested)",
     test_math1_the_feed_stamps_bars_with_the_size_the_server_served),
    ("extended_models", "        barInterval = lenient(String.self, .barInterval)\n",
     "        barInterval = nil\n", test_math1_the_feed_stamps_bars_with_the_size_the_server_served),
    ("feed", "        if loop == nil {\n            self.interval = interval",
     "        if loop == nil || Self.foldedInterval(interval) == Self.foldedInterval(self.interval) {\n"
     "            self.interval = interval",
     test_math1_the_one_minute_chart_gets_its_night_and_toggle_back),
    ("stock_vm", "        range == .oneDay && drawsOvernight\n    }",
     "        range == .oneDay && drawsOvernight && !ChartSettings.isOneMinute\n    }",
     test_math1_the_one_minute_chart_gets_its_night_and_toggle_back),
    ("settings_sheet", "                            .tint(AppColors.primaryBlue)\n                        }\n                    }\n\n                    // Earnings Dates",
     "                            .tint(AppColors.primaryBlue)\n                            .disabled(chartSettings.selectedInterval == .oneMin)\n                        }\n                    }\n\n                    // Earnings Dates",
     test_math1_the_one_minute_chart_gets_its_night_and_toggle_back),
    ("subchart", "                .minimumScaleFactor(0.6)\n", "",
     test_math2_fixpass_the_readout_shrinks_rather_than_truncates),
    ("axis", "let barsInWindow: Double = min(frame.slotCount, Double(series.count))",
     "let barsInWindow: Double = Double(series.count)", test_view1_fixpass_bucket_dates_and_a_pan_stable_step),

    ("stock_vm", "|| shownRunsPastOverview", "", test_flow2_the_overview_never_drops_todays_candle_or_covers_newer_bars),
    ("stock_vm", "self.noteChartFetched(at: fetchedAt)", "self.noteChartFetched(at: Date())",
     test_flow2_the_overview_never_drops_todays_candle_or_covers_newer_bars),
    ("chart_view", "value: -7, to: reference)", "value: crypto ? -7 : -10, to: reference)",
     test_stock_chart_4_a_week_is_seven_calendar_days_for_every_asset),
    ("chart_view", "canScrub: !awaiting && canvasDrawsBars(frame),", "canScrub: !awaiting,",
     test_view5_the_axis_and_the_scrub_follow_the_canvas_predicate),
    ("axis", "calendar.isDate(a, equalTo: now, toGranularity: .weekOfYear),", "",
     test_view2_weekday_labels_only_when_the_whole_window_is_this_week),
    ("crypto_vm", "let anchor: Double? = freshAnchor\n                        ?? (data.changeKnown",
     "let anchor: Double? = nil\n                        ?? (data.changeKnown",
     test_flow4_the_crypto_24h_anchor_rolls_forward),
    ("index_vm", "if showsBars(range: range, interval: interval) {", "if false {",
     test_flow5_an_index_reload_keeps_the_bars_of_the_range_on_screen),
    ("stock_vm", "if self.chartSettings.showEarningsDates {", "if true {",
     test_perf1_earnings_dates_are_fetched_only_when_drawn),
    ("canvas", "idx >= range.lowerBound, idx != lastIdx", "idx >= range.lowerBound",
     test_markers_one_per_bar_before_the_median_gap),
    ("stock_vm", "if chartShowsOnlyTodaysPreMarket {", "if false {",
     test_stock_chart_3_premarket_baseline_is_the_last_close),
    ("subchart", "let places = Self.macdDecimals(close: series.close[i])", "let places = 2",
     test_math2_the_macd_readout_scales_its_decimals_to_the_price),
    ("axis", "if wantsBoundaries, !boundaries.isEmpty { return boundaries }", "",
     test_view1_year_and_month_labels_go_to_calendar_boundaries),
]


@pytest.mark.parametrize("key,old,new,test", _MUTATIONS, ids=[f"{m[0]}-{i}" for i, m in enumerate(_MUTATIONS)])
def test_the_scans_fail_on_the_old_code(tmp_path, monkeypatch, key, old, new, test: Callable[[], None]):
    src = _raw(key)
    assert src.count(old) == 1, f"mutation anchor {old!r} drifted in {PATHS[key].name}"
    mutated = tmp_path / PATHS[key].name
    mutated.write_text(src.replace(old, new), encoding="utf-8")
    monkeypatch.setitem(PATHS, key, mutated)
    with pytest.raises(AssertionError):
        test()


# ── EXECUTED: the real Swift functions, extracted ──────────────────────────────────────


def _run_swift(source: str) -> str:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable: Swift cannot be executed on this host")
    try:
        proc = subprocess.run(["xcrun", "swift", "-"], input=source, text=True, encoding="utf-8",
                              capture_output=True, timeout=240)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"xcrun swift did not run: {type(exc).__name__}")
    assert proc.returncode == 0, f"swift failed:\n{proc.stderr[-4000:]}"
    return proc.stdout


def _decl(src: str, header: str) -> str:
    return _block(src, header).replace("nonisolated ", "")


def test_math1_stamped_interval_executed():
    """The stamp is what the server served; an older server's silence is its 5-minute fold."""
    feed = _raw("feed")
    funcs = _decl(feed, "static func foldedInterval(_ requested: String) -> String") + "\n" + _decl(
        feed, "static func stampedInterval(requested: String, barInterval: String?) -> String")
    cases = [("1min", None), ("1min", "1min"), ("5min", None), ("15min", None), ("15min", "15min"),
             ("1min", "5min"), ("1hour", "1hour")]
    body = "\n".join(
        f'print(H.stampedInterval(requested: {json.dumps(r)}, barInterval: {json.dumps(b) if b else "nil"}))'
        for r, b in cases)
    out = _run_swift('import Foundation\nenum ChartInterval: String { case oneMin = "1min", fiveMin = "5min" }\n'
                     f"enum H {{\n{funcs}\n}}\n{body}\n")
    assert out.split() == ["5min", "1min", "5min", "15min", "15min", "5min", "1hour"], out


def test_math2_macd_text_executed():
    sub = _raw("subchart")
    funcs = _decl(sub, "static func macdDecimals(close: Double) -> Int") + "\n" + _decl(
        sub, "static func macdText(_ value: Double?, decimals: Int) -> String")
    closes = [150.0, 1000.0, 5.0, -5.0, 0.1, 0.00001, 1e-12, 700000.0, 0.0]
    texts = [("nil", 2), ("Double.nan", 2), ("-0.0", 2), ("-0.0049", 2), ("-0.0123", 2),
             ("0.00001234", 8), ("Double.infinity", 2), ("12.5", 3)]
    body = "\n".join(f'print("D", H.macdDecimals(close: {c!r}))' for c in closes)
    body += '\nprint("D", H.macdDecimals(close: .nan))\nprint("D", H.macdDecimals(close: .infinity))'
    body += "\n" + "\n".join(f'print("T", H.macdText({v}, decimals: {d}))' for v, d in texts)
    out = _run_swift(f"import Foundation\nenum H {{\n{funcs}\n}}\n{body}\n")
    d = [int(line.split()[1]) for line in out.splitlines() if line.startswith("D ")]
    t = [line[2:] for line in out.splitlines() if line.startswith("T ")]
    assert d == [2, 2, 3, 3, 4, 8, 10, 2, 2, 2, 2], d
    assert t == ["-", "-", "0.00", "0.00", "-0.01", "0.00001234", "-", "12.500"], t


def test_et_minute_of_day_executed():
    fn = _decl(_raw("stock_vm"), "static func etMinuteOfDay(_ stamp: String) -> Int?")
    stamps = ["2026-12-21 09:30:00", "2026-12-21 9:5", "2026-12-21 10:30", "2026-12-21",
              "2026-12-21 25:00:00", "2026-12-21 10:61", "", "2026-12-21 00:00:00", "2026-12-21 23:59:59"]
    body = "\n".join(f'print(H.etMinuteOfDay({json.dumps(s)}).map(String.init) ?? "nil")' for s in stamps)
    out = _run_swift(f"import Foundation\nenum H {{\n{fn}\n}}\n{body}\n").split()
    assert out == ["570", "545", "630", "nil", "nil", "nil", "nil", "0", "1439"], out


_PATCH_HARNESS = r"""
import Foundation
enum ChartInterval: Equatable { case fiveMin, oneHour, daily, weekly, monthly
    var isIntraday: Bool { self == .fiveMin || self == .oneHour } }
enum MarketHoursUtil {
    static var open = true
    static var today = "2026-12-21"
    static var closed = false
    static func isRegularSessionOpen(at now: Date = Date()) -> Bool { open }
    static func etDayKey(at instant: Date = Date()) -> String { today }
    static func sessionHadClosed(_ ymd: String, at instant: Date) -> Bool { closed }
}
%(point)s
enum H {
%(fn)s
}
func show(_ r: [StockPricePoint]?) {
    guard let r else { print("nil"); return }
    let p = r[r.count - 1]
    print("\(r.count) \(p.date) c=\(p.close) h=\(p.high.map { "\($0)" } ?? "-") l=\(p.low.map { "\($0)" } ?? "-") o=\(p.open.map { "\($0)" } ?? "-") v=\(p.volume.map { "\($0)" } ?? "-")")
}
let y = StockPricePoint(date: "2026-12-18 15:55:00", close: 100, open: 99, high: 101, low: 98, volume: 5)
let t = StockPricePoint(date: "2026-12-21 10:05:00", close: 100, open: 99, high: 101, low: 98, volume: 5)
let pre = StockPricePoint(date: "2026-12-21 08:00:00", close: 100, open: 99, high: 101, low: 98, volume: 5)
let dToday = StockPricePoint(date: "2026-12-21", close: 100, open: 99, high: 101, low: 98, volume: 5)
let dOld = StockPricePoint(date: "2026-12-18", close: 100, open: 99, high: 101, low: 98, volume: 5)
let bare = StockPricePoint(date: "2026-12-21 10:05:00", close: 100, open: nil, high: nil, low: nil, volume: nil)
show(H.livePatchedBars([y, t], interval: .fiveMin, price: 105))       // today's bar: patched, high widened
show(H.livePatchedBars([y], interval: .fiveMin, price: 105))          // 09:30, yesterday's bar: nil
show(H.livePatchedBars([pre], interval: .fiveMin, price: 105))        // an extended bar: nil
show(H.livePatchedBars([y, t], interval: .fiveMin, price: 95))        // low widened
show(H.livePatchedBars([dOld, dToday], interval: .daily, price: 105)) // today's daily candle: patched
show(H.livePatchedBars([dOld], interval: .daily, price: 105))         // no daily bar for today: nil
show(H.livePatchedBars([dToday], interval: .weekly, price: 105))      // weekly: nil
show(H.livePatchedBars([dToday], interval: .monthly, price: 105))     // monthly: nil
show(H.livePatchedBars([t], interval: .fiveMin, price: .nan))         // bad price: nil
show(H.livePatchedBars([t], interval: .fiveMin, price: 0))            // zero price: nil
show(H.livePatchedBars([], interval: .fiveMin, price: 105))           // no bars: nil
show(H.livePatchedBars([bare], interval: .fiveMin, price: 105))       // no high/low: the price
MarketHoursUtil.open = false
show(H.livePatchedBars([t], interval: .fiveMin, price: 105))          // session not open: nil
MarketHoursUtil.open = true; MarketHoursUtil.closed = true
show(H.livePatchedBars([t], interval: .fiveMin, price: 105))          // half-day bell rung: nil
"""


def test_flow3_live_patched_bars_executed():
    vm, repo = _raw("stock_vm"), _raw("repository")
    point = _decl(repo, "nonisolated struct StockPricePoint: Codable, Equatable, Sendable {")
    point = point.replace("struct StockPricePoint: Codable, Equatable, Sendable {", "struct StockPricePoint: Equatable {", 1)
    fn = _decl(vm, "static func livePatchedBars(")
    out = _run_swift(_PATCH_HARNESS % {"point": point, "fn": fn}).splitlines()
    assert out == [
        "2 2026-12-21 10:05:00 c=105.0 h=105.0 l=98.0 o=99.0 v=5.0",
        "nil",
        "nil",
        "2 2026-12-21 10:05:00 c=95.0 h=101.0 l=95.0 o=99.0 v=5.0",
        "2 2026-12-21 c=105.0 h=105.0 l=98.0 o=99.0 v=5.0",
        "nil",
        "nil",
        "nil",
        "nil",
        "nil",
        "nil",
        "1 2026-12-21 10:05:00 c=105.0 h=105.0 l=105.0 o=- v=-",
        "nil",
        "nil",
    ], out


_AXIS_HARNESS = r"""
import Foundation
import CoreGraphics
struct Label { let index: Int; let x: CGFloat; let text: String }
enum ChartDateFormatters {
    static let ny = TimeZone(identifier: "America/New_York")!
    static func make(_ p: String) -> DateFormatter {
        let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX")
        f.calendar = Calendar(identifier: .gregorian); f.timeZone = ny; f.dateFormat = p; return f
    }
    static let input = make("yyyy-MM-dd")
    static let year = make("yyyy")
    static let monthYear = make("MMM ''yy")
    static func parseDate(_ s: String) -> Date? { input.date(from: String(s.prefix(10))) }
}
struct FakeSeries {
    let dates: [String]
    var count: Int { dates.count }
    func lowerBound(_ c: String) -> Int {
        var lo = 0, hi = dates.count
        while lo < hi { let mid = (lo + hi) / 2; if dates[mid] < c { lo = mid + 1 } else { hi = mid } }
        return lo
    }
}
struct FakeFrame {
    let lo: Int; let hi: Int
    var slotCount: Double { Double(hi - lo) }
    func x(_ i: Int, width: CGFloat) -> CGFloat { (CGFloat(i - lo) + 0.5) / CGFloat(hi - lo) * width }
}
enum ChartInterval { case daily, weekly, monthly }
struct Axis {
    let series: FakeSeries
    let frame: FakeFrame
    var barInterval: ChartInterval? = nil
%(statics)s
%(fn)s
%(step)s
    func run(count: Int, width: CGFloat, years: Bool) -> String {
        let r = frame.lo..<frame.hi
        let f = years ? ChartDateFormatters.year : ChartDateFormatters.monthYear
        return boundaryLabels(range: r, count: count, width: width, years: years, format: f)
            .map { "\($0.text)@\(series.dates[$0.index])@\(Int($0.x))" }.joined(separator: "|")
    }
}
func monthEnds(_ y0: Int, _ m0: Int, _ y1: Int, _ m1: Int) -> [String] {
    // What `chart_helper._aggregate_prices` emits: each month's bar dated by its last weekday.
    var cal = Calendar(identifier: .gregorian); cal.timeZone = ChartDateFormatters.ny
    return monthly(y0, m0, y1, m1).map { first in
        var d = cal.date(byAdding: DateComponents(month: 1, day: -1), to: ChartDateFormatters.input.date(from: first)!)!
        while [1, 7].contains(cal.component(.weekday, from: d)) { d = cal.date(byAdding: .day, value: -1, to: d)! }
        return ChartDateFormatters.input.string(from: d)
    }
}
func monthly(_ y0: Int, _ m0: Int, _ y1: Int, _ m1: Int) -> [String] {
    var out: [String] = []; var (y, m) = (y0, m0)
    while (y, m) <= (y1, m1) { out.append(String(format: "%%04d-%%02d-01", y, m)); (y, m) = m == 12 ? (y + 1, 1) : (y, m + 1) }
    return out
}
func weekdays(from a: String, to b: String) -> [String] {
    let f = ChartDateFormatters.input; var cal = Calendar(identifier: .gregorian); cal.timeZone = ChartDateFormatters.ny
    var d = f.date(from: a)!; let end = f.date(from: b)!; var out: [String] = []
    while d <= end { let wd = cal.component(.weekday, from: d); if wd != 1 && wd != 7 { out.append(f.string(from: d)) }
        d = cal.date(byAdding: .day, value: 1, to: d)! }
    return out
}
let crm = monthly(2004, 7, 2026, 12)
print(Axis(series: FakeSeries(dates: crm), frame: FakeFrame(lo: 0, hi: crm.count)).run(count: 4, width: 350, years: true))
let w44 = monthly(2022, 9, 2026, 4)
print(Axis(series: FakeSeries(dates: w44), frame: FakeFrame(lo: 0, hi: w44.count)).run(count: 4, width: 350, years: true))
let jan = ["2004-01-02"] + monthly(2004, 2, 2007, 12)
print(Axis(series: FakeSeries(dates: jan), frame: FakeFrame(lo: 0, hi: jan.count)).run(count: 4, width: 350, years: true))
let long = monthly(2000, 1, 2026, 12)
print(Axis(series: FakeSeries(dates: long), frame: FakeFrame(lo: 120, hi: 240)).run(count: 5, width: 350, years: true))
let days = weekdays(from: "2023-03-15", to: "2024-11-20")
print(Axis(series: FakeSeries(dates: days), frame: FakeFrame(lo: 0, hi: days.count)).run(count: 4, width: 350, years: false))
print(Axis(series: FakeSeries(dates: crm), frame: FakeFrame(lo: 0, hi: crm.count)).run(count: 4, width: 100, years: true))
let few = monthly(2024, 3, 2024, 4)
print("[" + Axis(series: FakeSeries(dates: few), frame: FakeFrame(lo: 0, hi: few.count)).run(count: 4, width: 350, years: true) + "]")
let ends = monthEnds(2005, 1, 2008, 12)   // month-end dated, a whole January first (step 1)
print(Axis(series: FakeSeries(dates: ends), frame: FakeFrame(lo: 0, hi: ends.count), barInterval: .monthly).run(count: 4, width: 350, years: true))
print(Axis(series: FakeSeries(dates: ends), frame: FakeFrame(lo: 0, hi: ends.count)).run(count: 4, width: 350, years: true))
let july = monthEnds(2004, 7, 2011, 12)   // a July listing: no "2004"
print(Axis(series: FakeSeries(dates: july), frame: FakeFrame(lo: 0, hi: july.count), barInterval: .monthly).run(count: 4, width: 350, years: true))
let fridays = ["2010-01-08", "2010-01-15"] + weekdays(from: "2010-01-18", to: "2014-12-31").filter { s in
    var cal = Calendar(identifier: .gregorian); cal.timeZone = ChartDateFormatters.ny
    return cal.component(.weekday, from: ChartDateFormatters.input.date(from: s)!) == 6 }
print(Axis(series: FakeSeries(dates: fridays), frame: FakeFrame(lo: 0, hi: fridays.count), barInterval: .weekly).run(count: 4, width: 350, years: true))
// A pan: a 78-month window (6 or 7 Januaries in view, around the budget of 6) slid month by
// month across 2000-2026. Counted from the boundaries in view, the step flipped 1 <-> 2.
for lo in stride(from: 60, through: 180, by: 3) {
    print("PAN " + Axis(series: FakeSeries(dates: long), frame: FakeFrame(lo: lo, hi: lo + 78)).run(count: 5, width: 350, years: true))
}
// Every zoom from 30 to 60 sessions at every pan position: whenever the boundary layout is
// chosen, it holds at least two labels (at exactly two periods, a 42-bar window starting just
// after a month start held one; review round 4).
var fewest = Int.max
for width in 30...60 {
    for lo in 0...(days.count - width) {
        let a = Axis(series: FakeSeries(dates: days), frame: FakeFrame(lo: lo, hi: lo + width))
        if a.boundaryLayoutFromZoom(years: false, budget: 5) == true {
            fewest = min(fewest, a.run(count: 4, width: 350, years: false).split(separator: "|").count)
        }
    }
}
print("FEWEST \(fewest)")
// The layout at a zoom, across a pan: ~1.5 months (33 sessions) and ~3 months (63) of daily
// bars on a month-year axis. Fixed per zoom, whatever month starts are in view.
for (width, tag) in [(33, "NARROW"), (63, "WIDE")] {
    for lo in stride(from: 0, through: 300, by: 5) {
        let a = Axis(series: FakeSeries(dates: days), frame: FakeFrame(lo: lo, hi: lo + width))
        print("\(tag) \(a.boundaryLayoutFromZoom(years: false, budget: 5).map { String($0) } ?? "nil")")
    }
}
"""


def test_view1_boundary_labels_executed():
    axis = _raw("axis")
    statics = "\n".join(
        line for line in axis.splitlines()
        if re.match(r"\s*static let (yearSteps|monthSteps|minBoundarySpacing)\b", line)
    )
    assert statics.count("static let") == 3
    fn = _decl(axis, "private func boundaryLabels(")
    step = "\n".join(_decl(axis, header) for header in (
        "private func boundaryStep(years: Bool, budget: Int) -> Int?",
        "private func boundaryLayoutFromZoom(years: Bool, budget: Int) -> Bool?",
        "private func zoomPeriods(years: Bool) -> Double?",
    )).replace("private func ", "func ")
    out = _run_swift(_AXIS_HARNESS % {"statics": statics, "fn": fn, "step": step}).splitlines()

    def parse(line: str):
        return [tuple(part.split("@")) for part in line.split("|") if part]

    crm = parse(out[0])
    assert [t for t, _, _ in crm] == ["2005", "2010", "2015", "2020", "2025"], out[0]
    assert all(d == f"{t}-01-01" for t, d, _ in crm), "a year label is not on its year's first bar"
    assert [t for t, _, _ in parse(out[1])] == ["2023", "2024", "2025", "2026"], out[1]
    jan = parse(out[2])
    assert [t for t, _, _ in jan] == ["2004", "2005", "2006", "2007"], out[2]
    assert jan[0][1] == "2004-01-02", "a series opening in its year's first week labels that year"
    assert [t for t, _, _ in parse(out[3])] == ["2010", "2012", "2014", "2016", "2018"], out[3]
    months = parse(out[4])
    assert [t for t, _, _ in months] == ["Jul '23", "Jan '24", "Jul '24"], out[4]
    assert [d for _, d, _ in months] == ["2023-07-03", "2024-01-01", "2024-07-01"], out[4]
    narrow = parse(out[5])
    xs = [int(x) for _, _, x in narrow]
    assert len(narrow) >= 2 and all(b - a >= 44 for a, b in zip(xs, xs[1:])), out[5]
    assert out[6] == "[]", "one boundary must fall back to the screen-fraction labels"
    # Monthly bars are dated by their month's last session (`_aggregate_prices`): a whole
    # January as bar 0 opens its year; read as daily ("2005-01-31", day 31) it did not.
    monthly = parse(out[7])
    assert [t for t, _, _ in monthly][:2] == ["2005", "2006"] and monthly[0][1] == "2005-01-31", out[7]
    assert parse(out[8])[0][0] != "2005", "daily reading of a month-end bar 0 changed (control)"
    assert "2004" not in [t for t, _, _ in parse(out[9])], out[9]
    weekly = parse(out[10])
    assert weekly[0][:2] == ("2010", "2010-01-08"), "a weekly bar 0 in January's first week opens 2010"
    pans = [line[4:] for line in out[11:] if line.startswith("PAN ")]
    assert len(pans) == 41
    gaps = set()
    for line in pans:
        years = [int(t) for t, _, _ in parse(line)]
        assert len(years) >= 2, line
        gaps |= {b - a for a, b in zip(years, years[1:])}
    assert gaps == {2}, f"the label step changed during a pan: {sorted(gaps)}"
    narrow_layouts = {line.split()[1] for line in out if line.startswith("NARROW ")}
    wide_layouts = {line.split()[1] for line in out if line.startswith("WIDE ")}
    assert narrow_layouts == {"false"}, f"a 1.5-month window switched layouts in a pan: {narrow_layouts}"
    assert wide_layouts == {"true"}, f"a 3-month window switched layouts in a pan: {wide_layouts}"
    fewest = [int(line.split()[1]) for line in out if line.startswith("FEWEST ")]
    assert fewest and 2 <= fewest[0] < 10**9, f"the boundary layout drew fewer than two labels: {fewest}"
