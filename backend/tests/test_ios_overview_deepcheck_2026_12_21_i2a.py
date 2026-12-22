"""Overview deep check 2026-12-21, cluster I2a: the STOCK detail screen's header, Key Statistics,
refresh and profile link (`TickerDetailViewModel`, `StockRepository`, `AppState.applyProfile`).

There is no XCTest target, so these are SOURCE SCANS over the Swift tree, plus Python MODELS of
the two new rules (the after-bell catch-up, the session Key Statistics patch) run against
outlier clocks and outlier values, each pinned to the Swift text. Every scan strips comments
first (the comments beside these fixes quote the very tokens the scans look for) and is
brace-bound to the declaration it checks (`.claude/rules/testing.md` §3).
`test_the_scanners_are_not_vacuous` proves the helpers bite.

1. stock-header-1 — after the bell nothing moved the header: the 15 s poll sleeps outside
   `isMarketActive()`, so a half-day stopped on a pre-auction print under "Market Open", and a
   screen brought back on Saturday kept Friday 15:30's price and badge.
2. stock-header-2 (iOS) — the fallback painted "$0.00 ▲ +0.00 (+0.00%)" from a profile priced 0.
3. stock-keystats-refresh-failure-replaces-overview — a failed pull-to-refresh replaced a whole
   live Overview with the fallback's partial model.
4. stock-keystats-frozen-during-session — Day High stayed below the live header price.
5. stock-ios-state-refresh-join-skips-overview — a pull that joined a load re-fetched nothing.
6. stock-ios-state-fallback-reuses-stale-quote — the fallback rebuilt from a previous attempt's
   quote; `/stocks/{t}` (price and change) was cached 24 h.
7. stock-ios-state-core-failure-silent — `try?` swallowed every fast-core failure.
8. stock-ios-state-plan-change-purges-only-open-ticker — a plan change dropped the plan-shaped
   cache entries of the OPEN ticker only.
9. stock-profile-website-placeholder-opens-bad-url / stock-profile-snapshot-paint-website-dead-tap.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_VM_PATH = _IOS / "ViewModels" / "TickerDetailViewModel.swift"
_REPOSITORY = _IOS / "Core" / "Repositories" / "StockRepository.swift"
_APP_STATE = _IOS / "Core" / "State" / "AppState.swift"
_MARKET_HOURS = _IOS / "Core" / "Utilities" / "MarketHoursUtil.swift"


# ── helpers ──────────────────────────────────────────────────────────────────


def _strip_comments(src: str) -> str:
    """Drop `/* */` blocks, `//` lines and trailing `//` tails (a `//` after whitespace, so the
    `https://` inside a string literal survives)."""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.DOTALL)
    out = []
    for line in src.splitlines():
        if line.strip().startswith("//"):
            continue
        out.append(re.sub(r"\s//.*$", "", line))
    return "\n".join(out)


def _code(path: Path) -> str:
    assert path.exists(), f"this scan has drifted — {path} moved"
    return _strip_comments(path.read_text(encoding="utf-8"))


def _walk(src: str, open_at: int) -> str:
    assert src[open_at] == "{", src[open_at: open_at + 40]
    depth = 0
    for i in range(open_at, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[open_at: i + 1]
    pytest.fail("unbalanced braces")


def _block(src: str, header: str) -> str:
    """The brace-balanced body of the first declaration starting with `header`."""
    start = src.find(header)
    assert start != -1, f"{header!r} not found — this scan has drifted"
    return _walk(src, src.index("{", start))


def _flat(src: str) -> str:
    return re.sub(r"\s+", " ", src)


def _vm() -> str:
    return _code(_VM_PATH)


def _ordered(body: str, steps: list[str]) -> None:
    at = [body.find(s) for s in steps]
    assert -1 not in at and at == sorted(at), dict(zip(steps, at))


def test_the_scanners_are_not_vacuous():
    src = "func a() {\n    // guard x\n    let y = 1 /* guard z */\n    if y { b() }\n}\nfunc c() { d() }"
    body = _block(_strip_comments(src), "func a()")
    assert "guard" not in body and "b()" in body and "d()" not in body
    assert '"https://x"' in _strip_comments('let u = "https://x"')
    with pytest.raises(AssertionError):
        _block(src, "func missing()")
    with pytest.raises(AssertionError):
        _ordered("b a", ["a", "b"])


# ── the market calendar, READ FROM MarketHoursUtil.swift ─────────────────────

_ET = ZoneInfo("America/New_York")


def _swift_date_set(name: str) -> frozenset[str]:
    src = _code(_MARKET_HOURS)
    m = re.search(rf"static let {name}: Set<String> = \[(.*?)\]", src, flags=re.DOTALL)
    assert m, f"MarketHoursUtil.{name} moved — the model cannot read the calendar"
    days = frozenset(re.findall(r'"(\d{4}-\d{2}-\d{2})"', m.group(1)))
    assert days, f"MarketHoursUtil.{name} parsed empty"
    return days


_HOLIDAYS = _swift_date_set("holidays")
_EARLY_CLOSES = _swift_date_set("earlyCloses")


def _et(y, mo, d, h=0, mi=0, s=0) -> datetime:
    return datetime(y, mo, d, h, mi, s, tzinfo=_ET)


def _is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in _HOLIDAYS


def _close_minute(d: date) -> int:
    return 13 * 60 if d.isoformat() in _EARLY_CLOSES else 16 * 60


def _last_regular_close(instant: datetime) -> datetime:
    """MarketHoursUtil.lastRegularClose(before:)."""
    local = instant.astimezone(_ET)
    minute = local.hour * 60 + local.minute
    day = local.date()
    if not _is_trading_day(day) or minute < _close_minute(day):
        day -= timedelta(days=1)
        while not _is_trading_day(day):
            day -= timedelta(days=1)
    close = _close_minute(day)
    return _et(day.year, day.month, day.day, close // 60, close % 60)


def _is_market_active(instant: datetime) -> bool:
    """MarketHoursUtil.isMarketActive(at:)."""
    local = instant.astimezone(_ET)
    if not _is_trading_day(local.date()):
        return False
    minute = local.hour * 60 + local.minute
    if local.date().isoformat() in _EARLY_CLOSES and minute >= 13 * 60:
        return False
    return 240 <= minute < 1200


def _live_status(instant: datetime):
    """MarketHoursUtil.liveSessionStatus(at:)."""
    if not _is_market_active(instant):
        return None
    local = instant.astimezone(_ET)
    minute = local.hour * 60 + local.minute
    if minute < 9 * 60 + 30:
        return "pre"
    if minute < 16 * 60:
        return "open"
    return "after"


def _regular_open(instant: datetime) -> bool:
    """MarketHoursUtil.isRegularSessionOpen(at:)."""
    return _live_status(instant) == "open"


def test_the_calendar_model_knows_the_half_day_this_cluster_was_found_on():
    assert "2026-12-24" in _EARLY_CLOSES and "2026-12-25" in _HOLIDAYS
    assert _last_regular_close(_et(2026, 12, 24, 13, 0, 1)) == _et(2026, 12, 24, 13, 0)
    assert _last_regular_close(_et(2026, 12, 26, 10)) == _et(2026, 12, 24, 13, 0)
    assert not _is_market_active(_et(2026, 12, 24, 13, 0))
    assert _regular_open(_et(2026, 12, 24, 12, 59)) and not _regular_open(_et(2026, 12, 24, 13, 0))


# ── 1. The after-bell catch-up (stock-header-1), modelled ────────────────────

_CLOSE_SETTLE = 300          # closeSettleSeconds
_SLACK_QUOTE = 30            # headerReadSlackQuoteSeconds
_SLACK_CACHED = 240          # headerReadSlackCachedSeconds


def _needs_read(as_of, close) -> bool:
    """headerNeedsCloseRead(priceAsOf:close:)."""
    return as_of is None or as_of < close + timedelta(seconds=_CLOSE_SETTLE)


def _badge_needs_close(status, close) -> bool:
    """badgeNeedsClose(_:close:): status is ("closed", instant) or a live name."""
    if isinstance(status, tuple):
        return status[1] < close - timedelta(seconds=60)
    return True


class _StockScreen:
    """The stock poll loop as it now runs: inside the active window a 15 s quote poll; outside
    it, `catchUpHeaderAfterBell` then a 60 s sleep. `fail` makes every quote read fail."""

    def __init__(self, *, price_as_of, status, fail=False):
        self.as_of = price_as_of
        self.status = status
        self.price_read_at = price_as_of
        self.fail = fail
        self.reads: list[datetime] = []

    def _quote(self, now) -> bool:
        self.reads.append(now)
        return not self.fail

    def poll(self, now):
        if self._quote(now):
            self.as_of = now - timedelta(seconds=_SLACK_QUOTE)
            self.price_read_at = now
            live = _live_status(now)
            if live:
                self.status = live

    def catch_up(self, now):
        if _live_status(now) is not None:
            return
        close = _last_regular_close(now)
        needs = _needs_read(self.as_of, close)
        stale = _badge_needs_close(self.status, close)
        if not (needs or stale):
            return
        read = needs and self._quote(now)
        if read:
            self.as_of = now - timedelta(seconds=_SLACK_QUOTE)
            self.price_read_at = now
        live_badge = not isinstance(self.status, tuple)
        if _badge_needs_close(self.status, close) and (live_badge or read):
            self.status = ("closed", close)

    def run(self, start, end):
        now = start
        while now < end:
            if _is_market_active(now):
                self.poll(now)
                now += timedelta(seconds=15)
            else:
                self.catch_up(now)
                now += timedelta(seconds=60)
        return self


def test_half_day_lands_the_official_close_and_the_closed_badge():
    """(a) Thu 2026-12-24: the poll stops at 13:00; the catch-up reads until a read made 5 min
    past the bell lands, then stops for the whole holiday weekend."""
    s = _StockScreen(price_as_of=_et(2026, 12, 24, 12, 50), status="open")
    s.run(_et(2026, 12, 24, 12, 59), _et(2026, 12, 28, 3, 59))
    after_bell = [r for r in s.reads if r >= _et(2026, 12, 24, 13, 0)]
    assert after_bell and len(after_bell) <= 7, after_bell
    assert max(after_bell) < _et(2026, 12, 24, 13, 7)
    assert s.price_read_at >= _et(2026, 12, 24, 13, 5), "the official close never landed"
    assert s.status == ("closed", _et(2026, 12, 24, 13, 0))


def test_saturday_reopen_takes_one_read_for_fridays_close():
    """(b) Opened Fri 15:30, phone locked, back Sat 10:00: one read, then nothing all weekend."""
    s = _StockScreen(price_as_of=_et(2026, 12, 18, 15, 29, 30), status="open")
    s.run(_et(2026, 12, 19, 10), _et(2026, 12, 21, 3, 59))
    assert s.reads == [_et(2026, 12, 19, 10)]
    assert s.status == ("closed", _et(2026, 12, 18, 16, 0))


def test_a_night_reopen_a_day_later_takes_that_days_close():
    """(c) Loaded Mon 20:30 (overview stamp: request - 240 s), back Tue 22:00."""
    s = _StockScreen(price_as_of=_et(2026, 12, 21, 20, 26), status=("closed", _et(2026, 12, 21, 16)))
    s.run(_et(2026, 12, 22, 22), _et(2026, 12, 23, 3, 59))
    assert s.reads == [_et(2026, 12, 22, 22)]
    assert s.status == ("closed", _et(2026, 12, 22, 16))


def test_a_regular_evening_flips_the_badge_at_20_00_without_a_read():
    s = _StockScreen(price_as_of=_et(2026, 12, 22, 19), status="after")
    s.run(_et(2026, 12, 22, 19, 58), _et(2026, 12, 23, 3, 59))
    assert all(_is_market_active(r) for r in s.reads), "a night read the poll's stamp made needless"
    assert s.status == ("closed", _et(2026, 12, 22, 16))


def test_failed_reads_never_pair_an_old_price_with_a_newer_close():
    """Every read fails: an older day's closed badge stays beside the older price (consistent);
    a LIVE badge still flips (no session is on), the price stays."""
    older = ("closed", _et(2026, 12, 17, 16))
    s = _StockScreen(price_as_of=_et(2026, 12, 17, 21), status=older, fail=True)
    s.run(_et(2026, 12, 19, 10), _et(2026, 12, 19, 10, 5))
    assert s.status == older and s.price_read_at == _et(2026, 12, 17, 21)
    assert len(s.reads) == 5, "a failed read retries on the next minute"
    live = _StockScreen(price_as_of=_et(2026, 12, 18, 15, 29), status="open", fail=True)
    live.run(_et(2026, 12, 19, 10), _et(2026, 12, 19, 10, 1))
    assert live.status == ("closed", _et(2026, 12, 18, 16))
    assert live.price_read_at == _et(2026, 12, 18, 15, 29)


@pytest.mark.parametrize("offset, needs", [(None, True), (-1, True), (299, True), (300, False), (301, False)])
def test_the_settle_boundary(offset, needs):
    close = _et(2026, 12, 22, 16)
    as_of = None if offset is None else close + timedelta(seconds=offset)
    assert _needs_read(as_of, close) is needs


@pytest.mark.parametrize("status, stale", [
    ("open", True), ("pre", True), ("after", True),
    (("closed", _et(2026, 12, 22, 15, 59)), False),        # a minute off: the same close
    (("closed", _et(2026, 12, 22, 15, 58, 59)), True),
    (("closed", _et(2026, 12, 21, 16)), True),
    (("closed", _et(2026, 12, 22, 16)), False),
])
def test_the_badge_rule(status, stale):
    assert _badge_needs_close(status, _et(2026, 12, 22, 16)) is stale


def test_the_swift_catch_up_is_the_modelled_rule():
    vm = _vm()
    assert re.search(r"static let closeSettleSeconds: TimeInterval = 300\b", vm)
    assert re.search(r"static let headerReadSlackQuoteSeconds: TimeInterval = 30\b", vm)
    assert re.search(r"static let headerReadSlackCachedSeconds: TimeInterval = 240\b", vm)
    needs = _flat(_block(vm, "static func headerNeedsCloseRead("))
    assert "guard let asOf = priceAsOf else { return true }" in needs
    assert "close.addingTimeInterval(closeSettleSeconds)" in needs and "return asOf < settled" in needs
    badge = _flat(_block(vm, "static func badgeNeedsClose("))
    assert "if case .closed(let date, _, _) = status {" in badge
    assert "close.addingTimeInterval(-60)" in badge and "return date < earliest" in badge
    assert badge.rstrip("} ").endswith("return true")

    body = _flat(_block(vm, "private func catchUpHeaderAfterBell() async {"))
    _ordered(body, [
        "guard delisting == nil, let shown = tickerData else { return }",
        "guard MarketHoursUtil.liveSessionStatus(at: startedAt) == nil else { return }",
        "MarketHoursUtil.lastRegularClose(before: startedAt)",
        "Self.headerNeedsCloseRead(priceAsOf: headerPriceAsOf, close: close)",
        "Self.badgeNeedsClose(shown.marketStatus, close: close)",
        "guard needsRead || badgeIsStale else { return }",
        "if needsRead {",
        "stockRepository.getStockQuote(ticker: tickerSymbol, maxAge: 0)",
        "applyDelistingFromPoll(delisted)",
        "guard !Task.isCancelled, let current = tickerData, current.delisting == nil else { return }",
        "headerPriceAsOf = startedAt.addingTimeInterval(-Self.headerReadSlackQuoteSeconds)",
        "if Self.badgeNeedsClose(data.marketStatus, close: close), liveBadge || quoteRead != nil {",
        "data.marketStatus = MarketStatus.lastRegularClosed(before: startedAt)",
        "guard Self.pollChangesWhatIsShown(from: current, to: data) else { return }",
        "tickerData = data",
    ])
    # Only a finite, positive price is a read; a failure is logged (never swallowed).
    assert "if Self.finitePositive(quote.price) != nil { quoteRead = quote }" in body
    assert "if let quote = quoteRead, let price = Self.finitePositive(quote.price) {" in body
    assert "log.error(\"after-bell quote failed" in body
    assert "try?" not in body


def test_the_loop_runs_the_catch_up_outside_the_window_and_only_there():
    loop = _flat(_block(_vm(), "quotePollTask = Task {"))
    inactive = _flat(_block(loop, "guard MarketHoursUtil.isMarketActive() else {"))
    _ordered(inactive, ["await self.catchUpHeaderAfterBell()", "Task.sleep(nanoseconds: 60_000_000_000)", "continue"])
    assert loop.count("catchUpHeaderAfterBell()") == 1
    assert _vm().count("catchUpHeaderAfterBell()") == 2, "declaration + the one loop call"


def test_every_header_read_stamps_its_age():
    vm = _vm()
    poll = _flat(_block(vm, "private func pollQuotePrice() async {"))
    _ordered(poll, [
        "let readStartedAt = Date()",
        "stockRepository.getStockQuote(ticker: tickerSymbol, maxAge: 0)",
        "guard let shown = self.tickerData, shown.delisting == nil, let price = quote.price else { return }",
        "guard price.isFinite, price > 0 else {",
        "self.headerPriceAsOf = readStartedAt.addingTimeInterval(-Self.headerReadSlackQuoteSeconds)",
        "data.currentPrice = price",
    ])
    note = _flat(_block(vm, "private func noteLiveOverviewApplied(requestedAt: Date, fetchedAt: Date) {"))
    _ordered(note, [
        "tickerDataIsLiveOverview = true",
        "min(requestedAt, fetchedAt)",
        "addingTimeInterval(-Self.headerReadSlackCachedSeconds)",
        "keyStatisticsAsOf = asOf",
        # A header `applyOverview` kept (newer than this cached answer) keeps its stamp.
        "if let shownAsOf = headerPriceAsOf, fetchedAt < shownAsOf { return }",
        "headerPriceAsOf = asOf",
    ])
    # Each of the two `applyOverview` calls is followed by the note, with the answer's capture.
    calls = [m.start() for m in re.finditer(r"await (self\.)?applyOverview\(", vm)]
    assert len(calls) == 2, calls
    for at in calls:
        tail = _flat(vm[at: at + 400])
        assert re.search(r"noteLiveOverviewApplied\(requestedAt: \w+, fetchedAt: fetch\.capturedAt\)", tail), tail


# ── 2/6. The overview-failed fallback (stock-header-2, …-fallback-reuses-stale-quote) ──


def _fallback_header(quote, detail):
    """fallbackHeaderSource(quote:detail:): quote / detail are (price, change, pct) or None."""
    def finite(v):
        return v if v is not None and math.isfinite(v) else None

    for src in (quote, detail):
        if src is not None and src[0] is not None and math.isfinite(src[0]) and src[0] > 0:
            return (src[0], finite(src[1]), finite(src[2]))
    return None


@pytest.mark.parametrize("quote, detail, expected", [
    (None, (0.0, 0.0, 0.0), None),                               # the "$0.00 page"
    ((None, None, None), (0.0, None, None), None),
    ((-1.0, 0.1, 1.0), (0.0, 0.0, 0.0), None),
    ((float("nan"), 0.1, 1.0), None, None),
    ((float("inf"), 0.1, 1.0), (5.0, 0.2, 4.0), (5.0, 0.2, 4.0)),
    ((3.95, None, None), (3.82, 0.1, 2.6), (3.95, None, None)),  # never the profile's change
    (None, (3.82, 0.1, 2.6), (3.82, 0.1, 2.6)),
    ((3.95, 0.13, 3.4), (3.82, 0.1, 2.6), (3.95, 0.13, 3.4)),
])
def test_the_fallback_header_model(quote, detail, expected):
    assert _fallback_header(quote, detail) == expected


def test_the_swift_fallback_is_the_modelled_rule():
    vm = _vm()
    src = _flat(_block(vm, "static func fallbackHeaderSource("))
    _ordered(src, [
        "if let price = finitePositive(quote?.price) {",
        "return (price, finiteOrNil(quote?.change), finiteOrNil(quote?.changePercent))",
        "if let price = finitePositive(detail?.price) {",
        "return (price, finiteOrNil(detail?.change), finiteOrNil(detail?.changePercent))",
        "return nil",
    ])
    assert "value.isFinite, value > 0" in _flat(_block(vm, "static func finitePositive("))
    build = _flat(_block(vm, "private func buildTickerDetailData() -> TickerDetailData {"))
    assert "let header = Self.fallbackHeaderSource(quote: stockQuote, detail: stockDetail)" in build
    assert "let rawChange = header?.change" in build and "let rawChangePercent = header?.changePercent" in build
    assert "stockQuote?.price ?? stockDetail?.price" not in build
    assert "stockQuote?.change ?? stockDetail?.change" not in build


def _overview_catch(vm: str) -> str:
    phase = _block(vm, "private func runOverviewPhase(")
    at = phase.find("fetchStockOverview(")
    assert at != -1
    catch_at = phase.find("} catch {", phase.find("self.noteLiveOverviewApplied(", at))
    assert catch_at != -1
    return _walk(phase, phase.index("{", catch_at + 2))


def test_a_failed_refresh_keeps_a_live_overview_and_a_fallback_starts_clean():
    vm = _vm()
    catch = _flat(_overview_catch(vm))
    keep = "if self.tickerData != nil, self.tickerDataIsLiveOverview {"
    assert keep in catch
    kept = _block(catch, keep)
    assert "log.warning(" in kept and "tickerData =" not in kept and "buildTickerDetailData" not in kept
    fallback = catch[catch.index(keep) + len(keep) - 1 + len(kept):]
    assert fallback.lstrip().startswith("else {"), fallback[:60]
    _ordered(fallback, [
        "self.stockQuote = nil",
        "self.stockDetail = nil",
        "group.addTask { await self.fetchStockDetail(ticker) }",
        "if Self.fallbackHeaderSource(quote: self.stockQuote, detail: self.stockDetail) == nil {",
        "self.errorMessage = AppError.from(error).message",
        "return false",
        "self.tickerData = self.buildTickerDetailData()",
        "self.tickerDataIsLiveOverview = false",
        "self.headerPriceAsOf = fallbackAsOf",
        "self.keyStatisticsAsOf = fallbackAsOf",
    ])
    refuse = _flat(_block(fallback, "if Self.fallbackHeaderSource(quote: self.stockQuote, detail: self.stockDetail) == nil {"))
    assert "buildTickerDetailData" not in refuse and "log.error(" in refuse
    # The only writers of the flag: the note (true) and the fallback (false).
    assert len(re.findall(r"tickerDataIsLiveOverview = true", vm)) == 1
    assert len(re.findall(r"(?<!var )tickerDataIsLiveOverview = false", vm)) == 1
    assert "private var tickerDataIsLiveOverview = false" in vm


def test_the_profile_payload_is_cached_like_a_quote():
    repo = _code(_REPOSITORY)
    get = _flat(_block(repo, "func getStock(ticker: String) async throws -> StockDetail {"))
    assert "getCached(cacheKey, maxAge: CacheTTL.volatile)" in get
    assert "CacheTTL.fundamental" not in get and "refreshStock" not in get
    assert "setCache(cacheKey, value: stock, ifEpoch: epoch)" in get
    assert "func refreshStock(" not in repo


def test_the_fallback_reads_log_their_failures():
    vm = _vm()
    for header in ("private func fetchStockDetail(_ ticker: String) async {",
                   "private func fetchStockQuote(_ ticker: String) async {"):
        catch = _flat(_block(_block(vm, header), "} catch {"[2:]))
        assert "log.warning(" in catch and "print(" not in catch, header


# ── 4. Key Statistics follow the session (stock-keystats-frozen-during-session) ──

_SWIFT_DOUBLE = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?|[+-]?(nan|inf|infinity)", re.IGNORECASE)


def _swift_double(text: str):
    return float(text) if _SWIFT_DOUBLE.fullmatch(text) else None


def _pos(v):
    return v if v is not None and math.isfinite(v) and v > 0 else None


def _ks_price(text: str):
    """keyStatPrice(_:)."""
    return _pos(_swift_double(text.replace(",", "").replace("$", "").strip(" ")))


def _ks_volume(text: str):
    """keyStatVolume(_:)."""
    cleaned = text.replace(",", "").strip(" ")
    scale = 1
    for suffix, s in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if cleaned.endswith(suffix):
            scale = s
            break
    if scale > 1:
        cleaned = cleaned[:-1]
    n = _pos(_swift_double(cleaned))
    return None if n is None else n * scale


def _fmt_volume(v: float) -> str:
    """formatKeyStatVolume(_:)."""
    if v >= 1e9:
        return f"{v / 1e9:.2f}B"
    if v >= 1e6:
        return f"{v / 1e6:.2f}M"
    if v >= 1e3:
        return f"{v / 1e3:.1f}K"
    return f"{v:.0f}"


def _widened_high(shown, price, quote_high):
    if shown is None or _ks_price(shown) is None:
        return None
    high = max(_ks_price(shown), price)
    if _pos(quote_high) is not None:
        high = max(high, quote_high)
    value = f"{high:.2f}"
    return None if value == shown else value


def _widened_low(shown, price, quote_low):
    if shown is None or _ks_price(shown) is None:
        return None
    low = min(_ks_price(shown), price)
    if _pos(quote_low) is not None:
        low = min(low, quote_low)
    value = f"{low:.2f}"
    return None if value == shown else value


def _grown_volume(shown, quote_volume):
    if shown is None or _ks_volume(shown) is None or _pos(quote_volume) is None:
        return None
    if not quote_volume > _ks_volume(shown):
        return None
    value = _fmt_volume(quote_volume)
    return None if value == shown else value


def _filled_open(shown, quote_open):
    if shown is None or _ks_price(shown) is not None or _pos(quote_open) is None:
        return None
    value = f"{quote_open:.2f}"
    return None if value == shown else value


def _session_patch_allowed(stats_as_of, now) -> bool:
    """The session guards of patchingSessionKeyStatistics."""
    if stats_as_of is None:
        return False
    return (_regular_open(now) and _regular_open(stats_as_of)
            and _last_regular_close(now) == _last_regular_close(stats_as_of))


@pytest.mark.parametrize("shown, price, quote_high, expected", [
    ("100.10", 101.5, None, "101.50"),       # the finding: the header above Day High
    ("100.10", 99.0, None, None),            # never lowered
    ("100.10", 99.0, 100.5, "100.50"),
    ("1,234.50", 1240.0, None, "1240.00"),
    ("—", 101.5, 102.0, None),               # a dash stays a dash: one price is not a range
    ("--", 101.5, None, None),
    ("N/A", 101.5, None, None),
    ("0.00", 101.5, None, None),             # a zero is no high
    ("nan", 101.5, None, None),
    (None, 101.5, None, None),
    ("100.10", 101.5, float("nan"), "101.50"),
    ("100.10", 101.5, -5.0, "101.50"),
])
def test_day_high_widens_only_upward_from_a_real_value(shown, price, quote_high, expected):
    assert _widened_high(shown, price, quote_high) == expected


@pytest.mark.parametrize("shown, price, quote_low, expected", [
    ("98.20", 97.0, None, "97.00"),
    ("98.20", 99.0, None, None),             # never raised
    ("98.20", 99.0, 98.0, "98.00"),
    ("98.20", 99.0, 0.0, None),              # a zero low from the quote is no low
    ("—", 97.0, None, None),
])
def test_day_low_widens_only_downward_from_a_real_value(shown, price, quote_low, expected):
    assert _widened_low(shown, price, quote_low) == expected


@pytest.mark.parametrize("shown, volume, expected", [
    ("12.34M", 15_000_000.0, "15.00M"),
    ("12.34M", 12_000_000.0, None),          # a lagging (smaller) read never shrinks it
    ("12.34M", 12_340_000.0, None),
    ("999.9K", 1_000_000.0, "1.00M"),
    ("940", 1_200.0, "1.2K"),
    ("1.20B", 1_300_000_000.0, "1.30B"),
    ("—", 15_000_000.0, None),
    ("12.34M", float("inf"), None),
    ("12.34M", None, None),
    ("12.34X", 15_000_000.0, None),
])
def test_volume_only_grows_from_a_readable_value(shown, volume, expected):
    assert _grown_volume(shown, volume) == expected


@pytest.mark.parametrize("shown, quote_open, expected", [
    ("—", 100.0, "100.00"), ("--", 100.0, "100.00"), ("99.50", 100.0, None), ("—", None, None), ("—", 0.0, None),
])
def test_open_is_only_filled_where_the_overview_had_none(shown, quote_open, expected):
    assert _filled_open(shown, quote_open) == expected


@pytest.mark.parametrize("stats_as_of, now, allowed", [
    (_et(2026, 12, 22, 9, 40), _et(2026, 12, 22, 11), True),
    (_et(2026, 12, 22, 9, 29), _et(2026, 12, 22, 11), False),     # pre-market stats: last session's
    (_et(2026, 12, 21, 11), _et(2026, 12, 22, 11), False),        # yesterday's session
    (_et(2026, 12, 22, 11), _et(2026, 12, 22, 16, 1), False),     # the bell has rung
    (_et(2026, 12, 24, 12), _et(2026, 12, 24, 13, 1), False),     # half-day bell
    (None, _et(2026, 12, 22, 11), False),
])
def test_the_session_guard(stats_as_of, now, allowed):
    assert _session_patch_allowed(stats_as_of, now) is allowed


def test_the_volume_format_is_the_backends():
    from app.services.stock_overview_service import _fmt_large

    for v in (1, 940, 999, 1_000, 1_234, 99_999, 999_949, 1_000_000, 12_340_000, 999_994_999,
              1_000_000_000, 4_560_000_000, 12_000_000_000_000):
        assert _fmt_volume(float(v)) == _fmt_large(float(v)), v
        assert _ks_volume(_fmt_large(float(v))) is not None, v


def test_the_swift_patch_is_the_modelled_rule():
    vm = _vm()
    patch = _flat(_block(vm, "static func patchingSessionKeyStatistics("))
    _ordered(patch, [
        "guard finitePositive(price) != nil, let asOf = statisticsAsOf else { return nil }",
        "guard MarketHoursUtil.isRegularSessionOpen(at: now) else { return nil }",
        "guard MarketHoursUtil.isRegularSessionOpen(at: asOf) else { return nil }",
        "MarketHoursUtil.lastRegularClose(before: now)",
        "MarketHoursUtil.lastRegularClose(before: asOf)",
        "guard sessionNow == sessionOfStatistics else { return nil }",
        "guard !updates.isEmpty else { return nil }",
        "keyStatistics: flat",
        "keyStatisticsGroups: groups",
    ])
    for label, fn in (("Open", "filledOpen"), ("Day High", "widenedHigh"), ("Day Low", "widenedLow"),
                      ("Volume", "grownVolume")):
        assert f'updates["{label}"] = value' in patch and f"{fn}(shown: shown(\"{label}\")" in patch, label
    high = _flat(_block(vm, "static func widenedHigh("))
    assert "guard let shown, let shownHigh = keyStatPrice(shown) else { return nil }" in high
    assert "max(shownHigh, price)" in high and "high = max(high, quoted)" in high
    low = _flat(_block(vm, "static func widenedLow("))
    assert "guard let shown, let shownLow = keyStatPrice(shown) else { return nil }" in low
    assert "min(shownLow, price)" in low and "low = min(low, quoted)" in low
    vol = _flat(_block(vm, "static func grownVolume("))
    assert "volume > shownVolume" in vol
    opened = _flat(_block(vm, "static func filledOpen("))
    assert "keyStatPrice(shown) == nil" in opened
    fmt = _flat(_block(vm, "static func formatKeyStatVolume("))
    _ordered(fmt, ['"%.2fB"', '"%.2fM"', '"%.1fK"', '"%.0f"'])
    parse = _flat(_block(vm, "static func keyStatVolume("))
    _ordered(parse, ['hasSuffix("B")', 'hasSuffix("M")', 'hasSuffix("K")', "finitePositive(Double(cleaned))"])


def test_the_poll_patches_the_statistics_after_the_chart_bars_and_writes_them():
    poll = _flat(_block(_vm(), "private func pollQuotePrice() async {"))
    # The chart's last bar is patched by the Chart work's `livePatchedBars` helper, or by the
    # inline block that helper replaced, in a tree without it: either one, before the statistics.
    bars = next((s for s in ("Self.livePatchedBars(data.chartPricePoints",
                             "data.chartPricePoints[lastIndex] = updatedPoint") if s in poll), None)
    assert bars is not None, "the poll no longer patches the chart's last bar"
    _ordered(poll, [
        bars,
        "Self.patchingSessionKeyStatistics( data, quote: quote, price: price, statisticsAsOf: self.keyStatisticsAsOf, now: Date() )",
        "keyStatisticsMoved = true",
        "guard keyStatisticsMoved || Self.pollChangesWhatIsShown(from: shown, to: data) else { return }",
        "self.tickerData = data",
    ])


# ── 5. Pull-to-refresh re-fetches the overview when it joins a load ──────────


def test_a_pull_that_joins_a_load_refetches_the_overview():
    vm = _vm()
    load = _flat(_block(vm, "func loadTickerData() {"))
    _ordered(load, [
        "let wantsOverview = refreshWantsOverview",
        "refreshWantsOverview = false",
        "if let existing = loadTask, !existing.isCancelled {",
        "if errorMessage != nil, overviewTask == nil {",
        "} else if wantsOverview, overviewTask == nil {",
        'print("⏳ TickerDetailVM: load already in flight — joining it")',
    ])
    joined = _block(load, "} else if wantsOverview, overviewTask == nil {")
    assert "_ = startOverviewPhase(tickerSymbol)" in joined and "loadTask" not in joined
    refresh = _flat(_block(vm, "func refresh() async {"))
    _ordered(refresh, ["stockRepository.invalidate(symbol: tickerSymbol)",
                       "refreshWantsOverview = true", "loadTickerData()"])
    # Raised by pull-to-refresh ONLY: a `.task` re-appear and the Retry keep joining.
    assert len(re.findall(r"refreshWantsOverview = true", vm)) == 1
    assert "refreshWantsOverview = true loadTickerData()" in refresh


# ── 7. A fast-core failure is logged ─────────────────────────────────────────


def test_a_core_failure_is_logged_not_swallowed():
    phase = _block(_vm(), "private func runOverviewPhase(")
    flat = _flat(phase)
    assert "try? await self.stockRepository.getStockOverviewCore(" not in flat
    assert "try? await stockRepository.getStockOverviewCore(" not in flat
    at = flat.index("core = try await self.stockRepository.getStockOverviewCore(")
    catch = _flat(_block(flat[at:], "} catch {"[2:]))
    _ordered(catch, ["guard !Task.isCancelled, !AppError.from(error).isCancellation else { return }",
                     'self.log.error("overview core failed for', "String(describing: error)"])


# ── 8. A plan change drops every ticker's plan-shaped entries ────────────────


def _plan_shaped(key: str) -> bool:
    """StockRepository.isPlanShapedKey(_:)."""
    parts = [p for p in key.split("_") if p]
    if not parts:
        return False
    if parts[0] == "holders":
        return True
    if parts[0] != "overview":
        return False
    return len(parts) < 2 or parts[1] != "core"


@pytest.mark.parametrize("key, shaped", [
    ("holders_AAPL", True),
    ("holders_BRK-B", True),
    ("overview_AAPL_1D_5min_true", True),
    ("overview_CORE_1D_5min_false", True),       # a ticker named CORE: still the full overview
    ("overview_core_AAPL_1D_5min_true", False),  # the fast core is plan-free
    ("stock_HOLDERS", False),                    # a ticker named HOLDERS never collides
    ("quote_OVERVIEW", False),
    ("chart_events_AAPL", False),
    ("analyst_AAPL", False),
    ("", False),
])
def test_the_plan_shaped_key_model(key, shaped):
    assert _plan_shaped(key) is shaped


def test_the_swift_plan_purge_is_the_modelled_rule_and_runs_on_every_plan_change():
    repo = _code(_REPOSITORY)
    key = _flat(_block(repo, "nonisolated static func isPlanShapedKey(_ key: String) -> Bool {"))
    _ordered(key, ['key.split(separator: "_")', 'if first == "holders" { return true }',
                   'guard first == "overview" else { return false }', 'parts.count < 2 || parts[1] != "core"'])
    drop = _flat(_block(repo, "func dropPlanShapedEntries() {"))
    _ordered(drop, ["cacheEpoch &+= 1", "cache = cache.filter { key, _ in !Self.isPlanShapedKey(key) }",
                    "Self.log.info("])
    # The key families the model assumes are the ones the repository writes.
    assert 'let cacheKey = "holders_\\(ticker)"' in repo
    assert 'let cacheKey = "overview_\\(ticker)_' in repo
    assert 'let cacheKey = "overview_core_\\(ticker)_' in repo

    apply = _block(_code(_APP_STATE), "func applyProfile(_ profile: UserProfile) {")
    branch = _flat(_block(apply, "if hasHydratedProfileOnce, previousTier != incomingTier {"))
    _ordered(branch, ["entitlementGeneration &+= 1", "StockRepository.shared.dropPlanShapedEntries()"])
    assert _flat(apply).count("dropPlanShapedEntries()") == 1, "only on a real plan change"


# ── 9. The Website row opens what it shows, or logs why not ──────────────────


def test_the_website_tap_reads_what_the_row_shows():
    tap = _flat(_block(_vm(), "func handleWebsiteTap() {"))
    _ordered(tap, [
        "let shown = tickerData?.companyProfile.website ?? snapshotOverview?.companyProfile.website",
        "guard let url = profileLinkURL(shown) else {",
        "log.warning(",
        "return",
        "openExternal(url, into: &browserLink)",
    ])
    assert "URL(string:" not in tap and "https://" not in tap and "stockDetail?.website" not in tap
