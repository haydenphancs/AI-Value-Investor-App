"""The detail screens' after-hours line and 1D gray tail (2026-12-08) — the iOS half, pinned.

Owner, 2026-12-08: the header keeps the regular close as its big price and adds a "Second
line" ("☾ After hours $182.20 −1.18 (−0.64%)"), and the 1D chart draws a "Gray after-hours
tail" after the bell — on stocks, ETFs, the index screens (their proxy ETF) and the
ETF-backed commodity screens; never crypto. The backend half is in
`test_extended_hours_detail.py`.

What must not regress, each a way the line or the tail would tell a wrong story:
* the line shows while the regular session trades (the big number already IS the latest
  trade), for a delisting, or from an unknown day change;
* the tail hangs off a new day's bars at 09:30, off the gear's Extended Hours view (which
  already draws those bars its own way), off a chart of another interval, or off crypto;
* the gray covers market hours (a stock halted at 14:30 that trades again after the bell);
* the series memo misses the tail arriving or leaving (a stale chart);
* the endpoint leaves the account-only licence gate, or the DTO drifts from the schema.

Source-scan guards go vacuous easily (`.claude/rules/testing.md` §3): every scan below is
comment-stripped and brace-bounded, and each was mutation-checked once by hand.
"""
from __future__ import annotations

import pathlib
import re
import typing

from app.schemas.extended_hours import ExtendedHoursResponse

_IOS = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_MODELS = _IOS / "Models" / "ExtendedHoursModels.swift"
_TRACKING_MODELS = _IOS / "Models" / "TrackingModels.swift"
_FEED = _IOS / "Core" / "ViewModels" / "ExtendedHoursFeed.swift"
_ENDPOINT = _IOS / "Core" / "Services" / "APIEndpoint.swift"
_CHART = _IOS / "Views" / "Molecules" / "TickerChartView.swift"
_CHART_DIR = _IOS / "Views" / "Molecules" / "Chart"
_LINE = _CHART_DIR / "LineChartRenderer.swift"
_AREA = _CHART_DIR / "AreaChartRenderer.swift"
_CANVAS = _CHART_DIR / "MainChartCanvas.swift"
_COORDS = _CHART_DIR / "ChartCoordinateSystem.swift"
_SERIES = _IOS / "Core" / "ChartSeries.swift"
_HEADER = _IOS / "Views" / "Molecules" / "TickerPriceHeader.swift"
_COMMODITY_HEADER = _IOS / "Views" / "Molecules" / "CommodityPriceHeader.swift"
_SCREENS = _IOS / "Views" / "Screens"
_VMS = _IOS / "ViewModels"

# (screen, view model, the feed's asset) — the four screens that get the line and the tail.
_DETAIL = [
    ("TickerDetailView", "TickerDetailViewModel", ".stocks"),
    ("ETFDetailView", "ETFDetailViewModel", ".etfs"),
    ("IndexDetailView", "IndexDetailViewModel", ".indices"),
    ("CommodityDetailView", "CommodityDetailViewModel", ".commodities"),
]


def _strip_swift_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for raw in src.splitlines():
        if raw.strip().startswith("//"):
            continue
        out.append(re.sub(r"//.*$", "", raw))
    return "\n".join(out)


def _block(src: str, header: str) -> str:
    i = src.find(header)
    assert i != -1, f"guard is stale — {header!r} not found"
    start = src.find("{", i)
    depth, j = 0, start
    while j < len(src):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[start: j + 1]
        j += 1
    raise AssertionError(f"unbalanced braces after {header!r}")


def _code(path: pathlib.Path) -> str:
    assert path.exists(), f"guard is stale — {path.name} moved"
    return _strip_swift_comments(path.read_text(encoding="utf-8"))


def _flat(src: str) -> str:
    return re.sub(r"\s+", " ", src)


# ── 1. The header line ───────────────────────────────────────────────────────


def test_the_move_is_hidden_during_the_session_for_a_delisting_and_an_unknown_change():
    models = _code(_MODELS)
    make = _flat(_block(models, "static func make(\n        session: ExtendedSession,"))
    guard = make[: make.index("else { return nil }")]
    for clause in (
        "printPrice.isFinite, printPrice > 0",
        "regularPrice.isFinite, regularPrice > 0",
        "changeKnown, !isDelisted",
        "!MarketHoursUtil.isRegularSessionOpen(at: now)",
    ):
        assert clause in guard, f"ExtendedHoursMove.make lost its gate: {clause!r}\n{guard}"
    # The move is measured from the price the header SHOWS.
    assert "let rawChange = printPrice - regularPrice" in make
    assert "let rawPercent = rawChange / regularPrice * 100" in make

    is_open = _flat(_block(models, "static func isRegularSessionOpen(at now: Date = Date()) -> Bool"))
    assert "if case .open? = liveSessionStatus(at: now) { return true }" in is_open, is_open
    assert is_open.rstrip(" }").endswith("return false"), is_open


def test_the_header_line_lives_in_the_non_delisting_branch_only():
    body = _block(_code(_HEADER), "var body: some View")
    i = body.find("if let delisting {")
    assert i != -1, "the delisting branch moved — this scan has drifted"
    after_if = body[i:]
    delisted = _block(after_if, "if let delisting")
    regular = _block(after_if[after_if.index("{") + len(delisted):], "else")
    assert "ExtendedHoursPriceLine" not in delisted, "a delisted listing must never show an after-hours line"
    assert "if let extendedMove {" in regular and "ExtendedHoursPriceLine(move: extendedMove)" in regular
    assert body.count("ExtendedHoursPriceLine(") == 1, "a second, ungated copy of the line exists"

    commodity = _block(_code(_COMMODITY_HEADER), "var body: some View")
    assert commodity.count("ExtendedHoursPriceLine(") == 1
    assert "if let extendedMove {" in commodity


def test_every_detail_screen_measures_the_move_from_its_own_header_price():
    stock = _flat(_code(_SCREENS / "TickerDetailView.swift"))
    # Both branches (full model, then the fast core) pass their own price and delisting.
    assert "regularPrice: tickerData.currentPrice, changeKnown: tickerData.changeKnown, isDelisted: tickerData.delisting != nil" in stock
    assert "regularPrice: core.currentPrice, changeKnown: core.changeKnown, isDelisted: core.delisting != nil" in stock
    for screen, binding in (("ETFDetailView", "etfData"), ("IndexDetailView", "indexData"),
                            ("CommodityDetailView", "commodityData")):
        src = _flat(_code(_SCREENS / f"{screen}.swift"))
        assert (f"snapshot: viewModel.extendedHours, regularPrice: {binding}.currentPrice, "
                f"changeKnown: {binding}.changeKnown") in src, screen


# ── 2. The feed and the screens that own one ─────────────────────────────────


def test_the_feed_clears_the_print_while_the_session_trades():
    start = _flat(_block(_code(_FEED), "func start(interval: String)"))
    i = start.find("if case .open? = status {")
    assert i != -1, "the feed no longer checks the live session before fetching"
    open_arm = _block(start[i:], "if case .open? = status")
    assert "self.snapshot = nil" in open_arm and "continue" in open_arm, open_arm
    assert start.index("if case .open? = status") < start.index("await self.fetchOnce("), (
        "the feed fetches before it checks the session"
    )


def test_the_four_detail_screens_own_a_feed_and_crypto_never_does():
    for screen, vm, asset in _DETAIL:
        vm_src = _code(_VMS / f"{vm}.swift")
        assert f"ExtendedHoursFeed(asset: {asset}," in vm_src, vm
        assert "extendedHoursFeed.stop()" in _block(vm_src, "func stopLivePriceUpdates()"), (
            f"{vm}.stopLivePriceUpdates no longer stops the feed — it would poll off-screen"
        )
        screen_src = _code(_SCREENS / f"{screen}.swift")
        assert screen_src.count("afterHoursTail: viewModel.extendedHours?.tail") == 1, screen
    for crypto in (_SCREENS / "CryptoDetailView.swift", _VMS / "CryptoDetailViewModel.swift"):
        src = _code(crypto)
        assert "ExtendedHours" not in src and "afterHoursTail" not in src, crypto.name
    assert "asset != .crypto" in _code(_FEED), "the feed no longer refuses a crypto symbol"


def test_the_endpoint_is_account_only_and_names_the_route():
    src = _code(_ENDPOINT)
    policy = _flat(_block(src, "nonisolated var authPolicy: AuthPolicy"))
    assert re.search(r"case \.getExtendedHours: return \.signInRequired", policy), (
        "getExtendedHours must sit on its own .signInRequired arm (auth.md §1a — FMP intraday bars)"
    )
    assert 'return "/api/v1/\\(asset.rawValue)/\\(symbol)/extended-hours"' in src


def test_the_dto_decodes_exactly_the_schema_fields():
    models = _code(_MODELS)
    dto = _block(models, "struct ExtendedHoursResponseDTO: Decodable, Sendable")
    keys = _block(dto, "enum CodingKeys: String, CodingKey")
    wire: set[str] = set()
    for line in keys.splitlines():
        m = re.match(r"\s*case\s+(.+)$", line)
        if not m:
            continue
        for part in m.group(1).split(","):
            part = part.strip()
            raw = re.match(r'(\w+)\s*=\s*"([^"]+)"', part)
            wire.add(raw.group(2) if raw else part)
    assert wire == set(ExtendedHoursResponse.model_fields), (
        f"iOS CodingKeys {sorted(wire)} != schema fields {sorted(ExtendedHoursResponse.model_fields)}"
    )

    # The session values the backend may send are exactly the ones `ExtendedSession` maps.
    annotation = ExtendedHoursResponse.model_fields["session"].annotation
    literal = next(a for a in typing.get_args(annotation) if typing.get_origin(a) is typing.Literal)
    session_enum = _block(_code(_TRACKING_MODELS), "enum ExtendedSession: String")
    swift_values = set(re.findall(r'case \w+ = "([^"]+)"', session_enum))
    assert swift_values == set(typing.get_args(literal)), (swift_values, typing.get_args(literal))


# ── 3. The 1D gray tail: when it may be drawn ────────────────────────────────


def test_the_tail_is_accepted_only_off_session_same_day_same_interval_and_whole():
    accepted = _flat(_block(_code(_MODELS), "static func accepted("))
    guard = accepted[: accepted.index("else { return [] }")]
    for clause in (
        "let tail, !tail.bars.isEmpty, isOneDay, hasAfterHoursSession",
        "!regularHasExtendedBars, tail.interval == chartInterval",
        "let last = regular.last?.date, ChartSeries.minuteOfDayET(last) >= 0",
        "!MarketHoursUtil.isRegularSessionOpen(at: now)",
    ):
        assert clause in guard, f"AfterHoursTail.accepted lost {clause!r}\n{guard}"
    assert "let bell: Int = MarketHoursUtil.isEarlyClose(String(day)) ? 13 * 60 : 16 * 60" in accepted
    loop = _block(accepted, "for bar in tail.bars")
    for clause in (
        "minute >= bell, minute < bell + 4 * 60",
        "bar.date.prefix(10) == day, bar.date > previous",
        "bar.close.isFinite, bar.close > 0 else { return [] }",
        "previous = bar.date",
    ):
        assert clause in loop, f"a tail bar is no longer checked: {clause!r}\n{loop}"
    # All or nothing: the only success is the whole tail, after the loop.
    assert accepted.rstrip(" }").endswith("return tail.bars"), accepted


def test_the_chart_asks_the_gate_with_its_own_bars_and_never_for_crypto():
    chart = _code(_CHART)
    gate = _flat(_block(chart, "private var acceptedTailBars: [StockPricePoint]"))
    for arg in (
        "afterHoursTail,",
        "regular: pricePoints,",
        "isOneDay: usesIntradayTimeMapping,",
        "hasAfterHoursSession: assetContext != .crypto,",
        "chartInterval: displayedInterval.rawValue,",
        "regularHasExtendedBars: hasExtendedBars",
    ):
        assert arg in gate, f"the chart passes the gate something else: {arg!r}\n{gate}"


def test_the_tail_joins_the_series_only_and_the_memo_keys_on_it():
    chart = _code(_CHART)
    series = _flat(_block(chart, "private var series: ChartSeries"))
    assert "let tail = acceptedTailBars" in series
    assert "var payload = tail.isEmpty ? pricePoints : pricePoints + tail" in series, (
        "the tail must ride after the payload in the SERIES — merging it at the call site "
        "breaks hasExtendedBars, the half-day check and the pane guards"
    )
    for field in ("tailCount: tail.count,", "tailLast: tail.last?.date,", "tailLastClose: tail.last?.close,"):
        assert field in series, f"the series memo no longer keys on the tail: {field!r}"
    key = _block(chart, "struct Key: Equatable")
    for field in ("let tailCount: Int", "let tailLast: String?", "let tailLastClose: Double?"):
        assert field in key, field
    # Everything that judges the BARS still reads the regular payload, never the tail.
    assert "pricePoints.contains" in _block(chart, "private var hasExtendedBars")
    has_tail = _flat(_block(chart, "private var seriesHasTail: Bool"))
    assert "usesIntradayTimeMapping && (seriesBox.builtKey?.tailCount ?? 0) > 0" in has_tail, has_tail


def test_the_tail_window_runs_the_bell_to_eight_and_only_while_the_tail_is_drawn():
    win = _block(_code(_COORDS), "struct SessionWindow")
    assert re.search(r"static let afterHoursTail = SessionWindow\(openMinute: 9 \* 60 \+ 30, closeMinute: 20 \* 60\)", win), win
    assert re.search(
        r"static let afterHoursTailHalfDay = SessionWindow\(openMinute: 9 \* 60 \+ 30, closeMinute: 17 \* 60\)", win
    ), win
    pick = _flat(_block(_code(_COORDS), "static func afterHoursTailWindow(earlyClose: Bool)"))
    assert "earlyClose ? (.afterHoursTailHalfDay, 13 * 60) : (.afterHoursTail, 16 * 60)" in pick, pick
    # The class switch never returns it (that would re-window every chart).
    switch = _block(_code(_COORDS), "static func window(for context: ChartAssetContext) -> SessionWindow")
    assert "afterHoursTail" not in switch

    body = _flat(_block(_code(_CHART), "private var sessionWindow"))
    assert "let tailed = window == .regular && seriesHasTail" in body, body
    assert "if tailed { return TradingDayHelper.afterHoursTailWindow(earlyClose: true).window }" in body
    assert "return tailed ? TradingDayHelper.afterHoursTailWindow(earlyClose: false).window : window" in body


# ── 4. The 1D gray tail: how it is drawn ─────────────────────────────────────


def test_gray_never_covers_market_hours():
    split = _flat(_block(_code(_LINE), "func split(range: Range<Int>, series: ChartSeries, coord: ChartCoordinateSystem) -> (regular: Range<Int>, tail: [CGPoint])"))
    assert "let finalBarMinute = bellMinute - max(intervalMinutes, 1)" in split, split
    assert ("if series.minuteOfDay[anchor] >= finalBarMinute { points.append(last) } "
            "else { points.append(CGPoint(x: bellFraction * coord.width, y: last.y)) }") in split, (
        "a session that ended early (a halt) must leave the gap EMPTY and start the gray AT the "
        "bell — joining back to the last regular bar draws gray over market hours"
    )
    assert "let regular = range.lowerBound..<cut" in split
    tail = _block(_code(_LINE), "struct ChartAfterHoursTail: Equatable")
    assert "static let tone: Color = AppColors.textMuted" in tail, "the chart's gray must be the card's tail tone"


def test_both_line_renderers_draw_the_tail_gray_and_the_canvas_keys_on_it():
    line = _block(_code(_LINE), "struct LineChartRenderer: View")
    tail_arm = _block(line, "if let tail = afterHoursTail")
    assert "with: .color(lineColor)" in tail_arm and "with: .color(ChartAfterHoursTail.tone)" in tail_arm
    assert "dash:" not in tail_arm, "the tail is SOLID gray; dash means the Extended Hours view"
    flat_line = _flat(line)
    assert "let onTail = afterHoursTail.map { series.count - 1 >= $0.start } ?? false" in flat_line
    assert "onTail ? ChartAfterHoursTail.tone : lineColor" in flat_line, "the newest after-hours dot must be gray"

    area = _block(_code(_AREA), "struct AreaChartRenderer: View")
    area_arm = _block(area, "if let tail = afterHoursTail")
    assert "ChartAfterHoursTail.tone" in area_arm and "tail.split(" in area_arm

    canvas = _code(_CANVAS)
    eq = _block(canvas, "static func == (lhs: MainChartCanvas, rhs: MainChartCanvas) -> Bool")
    assert "lhs.afterHoursTail == rhs.afterHoursTail" in eq
    drawn = _flat(_block(canvas, "private var drawnTail: ChartAfterHoursTail?"))
    assert "useIntradayTimeMapping && !shadesExtendedHours ? afterHoursTail : nil" in drawn, drawn
    chart = _flat(_block(_code(_CHART), "var body: some View"))
    assert "baselineClose: baseline, afterHoursTail: tailLayout )" in chart


def test_a_half_days_after_hours_bars_are_never_session_bars():
    build = _flat(_block(_code(_SERIES), "static func build(_ input: ChartSeriesInput) -> ChartSeries"))
    assert "bellMinute = MarketHoursUtil.isEarlyClose(String(day)) ? 13 * 60 : 16 * 60" in build, build
    assert "isExtended.append(minute >= 0 && (minute < 570 || minute >= bellMinute))" in build
    assert ">= 960" not in build, "the fixed 16:00 bell is back — a half-day's tail draws in session colours"


def test_the_live_poll_never_writes_an_off_hours_quote_into_the_sessions_last_bar():
    """The poll writes the live REGULAR price into the newest bar only while that bar is the one
    still trading: the session open and before today's bell, the bar dated today in New York,
    a regular-hours intraday bar or today's daily candle. The old gate also patched an
    Extended Hours bar (the quote is never a pre/after-hours print) and, at 09:30, the previous
    session's 15:55 bar (2026-12-21 deep check, FLOW-3)."""
    vm = _code(_VMS / "TickerDetailViewModel.swift")
    poll = _flat(_block(vm, "private func pollQuotePrice() async"))
    assert "Self.livePatchedBars(data.chartPricePoints, interval: barsInterval, price: price)" in poll
    assert "|| newest.isExtendedHours" not in poll, "the poll patches an extended-hours bar again"
    helper = _flat(_block(vm, "static func livePatchedBars("))
    assert "guard MarketHoursUtil.isRegularSessionOpen(at: now) else { return nil }" in helper
    assert "guard !MarketHoursUtil.sessionHadClosed(today, at: now) else { return nil }" in helper
    assert "guard newest.date.hasPrefix(today) else { return nil }" in helper, (
        "the poll writes today's price into the previous session's last bar"
    )
    assert "guard !newest.isExtendedHours else { return nil }" in helper
    assert "guard interval == .daily else { return nil }" in helper, "a weekly/monthly bar is patched"
