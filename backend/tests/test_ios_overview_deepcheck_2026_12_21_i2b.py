"""Overview deep check 2026-12-21, cluster I2b: the ETF, index, commodity and crypto detail
screens' header catch-up, load errors, profile links, re-appear and share text.

There is no XCTest target, so these are SOURCE SCANS over the Swift tree, plus one MODEL of
the after-bell catch-up rule (section 1) run against outlier clocks. Every scan strips
comments first: the comments beside these fixes quote the very tokens the scans look for
("Unable to load", "https://https://", "GCUSD"), so an un-stripped scan would pass on prose
after the code was reverted (`.claude/rules/testing.md` §3). Each scan is brace-bound to the
declaration it checks. `test_the_scanners_are_not_vacuous` proves the helpers bite.

1. After the bell (finding stock-header-1, ETF / index / commodity half): the 30 s refresh ran
   only while `MarketHoursUtil.isMarketActive()`, so once the window shut nothing moved the
   header again: on the 2026-12-24 half-day it stopped AT the 13:00 bell (a pre-auction price
   under "Market Open"), past 20:00 it said "After Hours" all night, and a phone unlocked on
   Saturday kept Friday 15:30's price under a live badge. `settleAfterBell` takes a light
   slice once the last bell has settled, and again every two minutes until one lands that is
   SURELY past both the settled bell and 20:00. "Surely": every slice projects a server build
   cached 45 s whose quote leg is cached 45 s more, off a 30 s price-service quote, behind the
   repository's 25 s copy, and the build's status is set when it is assembled. Stamping a read
   "now" (the first fix) let a 20:00:10 read answered by a 19:59:30 build ("After Hours") count
   as caught up, so a busy symbol kept "After Hours" all night about half the evenings. The
   stamps are now the request time less every one of those caches (section 1a's server model).
2. Load errors (critic-etf-load-error-ignores-typed-code, index-overview-06): the ETF and index
   full-detail failures said one fixed "Pull to refresh" string whatever the error, the index
   under a wifi.slash glyph for a rate limit too.
3. Profile links (stock-profile-website-placeholder-opens-bad-url, the crypto whitepaper
   double scheme): `"https://\\(website)"` opened "https://" for an empty value and
   "https://https://…" for CoinGecko's full whitepaper URL.
4. Re-appear (critic-reappear-cached-detail-etf-commodity): popping back to an ETF or a
   commodity re-read the full detail from the repository's 120 s copy and stepped the header
   back from the newer 30 s slice. The light slice is taken instead ONLY while that copy can
   still be served; after it expired the full detail is re-read, or a daily chart, the
   performance rows and the holdings would never move again until pull-to-refresh.
5. Share (critic-commodity-share-fmp-code): "SPDR Gold Shares (GCUSD)" shared FMP's code.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_VM = _IOS / "ViewModels"
_SCREENS = _IOS / "Views" / "Screens"
_MARKET_HOURS = _IOS / "Core" / "Utilities" / "MarketHoursUtil.swift"
_REPOSITORY = _IOS / "Core" / "Repositories" / "StockRepository.swift"
_IN_APP_BROWSER = _IOS / "Views" / "Modifiers" / "InAppBrowser.swift"
_SERVICES = Path(__file__).resolve().parents[1] / "app" / "services"

# (view model, the published full model, how its live slice is called)
_AFTER_BELL_VMS = [
    ("ETFDetailViewModel", "etfData", "refreshLiveSlice(includeChart: chartSettings.selectedInterval.isIntraday)"),
    ("IndexDetailViewModel", "indexData", "refreshLiveSlice(includeChart: chartSettings.selectedInterval.isIntraday)"),
    ("CommodityDetailViewModel", "commodityData",
     "refreshLiveSlice( includeChart: chartSettings.selectedInterval.isIntraday, userInitiated: false )"),
]


# ── helpers ──────────────────────────────────────────────────────────────────


def _strip_comments(src: str) -> str:
    """Drop `/* */` blocks, `//` lines and trailing `//` tails (a `//` after whitespace, so
    the `https://` inside a string literal survives)."""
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
    """The brace-balanced block whose `{` sits at `open_at`."""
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


def _block_at(src: str, pattern: str) -> tuple[int, str]:
    """(start, block) of the `{ … }` that the regex `pattern` (ending at its `{`) opens."""
    m = re.search(pattern, src)
    assert m, f"{pattern!r} not found — this scan has drifted"
    brace = src.index("{", m.end() - 1)
    return m.start(), _walk(src, brace)


def _flat(src: str) -> str:
    return re.sub(r"\s+", " ", src)


def _vm(name: str) -> str:
    return _code(_VM / f"{name}.swift")


# ── 1a. The after-bell rule, modelled and run against outlier clocks ─────────
#
# A Python copy of the rule in each `settleAfterBell`, on the calendar READ FROM
# MarketHoursUtil.swift, so a holiday or half-day added there moves the model too.
# `test_the_swift_rule_is_the_modelled_rule` pins the Swift text to this model.

_ET = ZoneInfo("America/New_York")
_SETTLE_SECONDS = 120
_RETRY_SECONDS = 120
# Every cache in front of an answer, as the Swift stamps subtract them. Pinned to the Swift
# constants AND to their sources by `test_the_stamp_slack_is_every_cache_in_front_of_the_answer`.
_SLICE_CLIENT_CACHE = 25       # StockRepository CacheTTL.chart (the light slice)
_DETAIL_CLIENT_CACHE = 120     # StockRepository CacheTTL.volatile (the ETF / commodity detail)
_BUILD_TTL = 45                # {etf,index,commodity}_service._QUOTE_TTL: the assembled build
_QUOTE_LEG_TTL = 45            # the same constant: the build's quote leg
_PRICE_SERVICE_TTL = 30        # price_service._QUOTE_TTL: the single quote under that leg
_SERVER_SLACK = _BUILD_TTL + _QUOTE_LEG_TTL + _PRICE_SERVICE_TTL
_SLICE_STAMP_SLACK = _SLICE_CLIENT_CACHE + _SERVER_SLACK
_DETAIL_STAMP_SLACK = _DETAIL_CLIENT_CACHE + _SERVER_SLACK


def _swift_date_set(name: str) -> frozenset[str]:
    src = _code(_MARKET_HOURS)
    m = re.search(rf"static let {name}: Set<String> = \[(.*?)\]", src, flags=re.DOTALL)
    assert m, f"MarketHoursUtil.{name} moved — the model cannot read the calendar"
    days = frozenset(re.findall(r'"(\d{4}-\d{2}-\d{2})"', m.group(1)))
    assert days, f"MarketHoursUtil.{name} parsed empty"
    return days


_HOLIDAYS = _swift_date_set("holidays")
_EARLY_CLOSES = _swift_date_set("earlyCloses")


def _is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in _HOLIDAYS


def _close_minute(d: date) -> int:
    return 13 * 60 if d.isoformat() in _EARLY_CLOSES else 16 * 60


def _previous_trading_day(d: date) -> date:
    probe = d
    for _ in range(10):
        probe -= timedelta(days=1)
        if _is_trading_day(probe):
            break
    return probe


def _last_regular_close(instant: datetime) -> datetime:
    """MarketHoursUtil.lastRegularClose(before:)."""
    local = instant.astimezone(_ET)
    minute = local.hour * 60 + local.minute
    day = local.date()
    if not _is_trading_day(day) or minute < _close_minute(day):
        day = _previous_trading_day(day)
    close = _close_minute(day)
    return datetime(day.year, day.month, day.day, close // 60, close % 60, tzinfo=_ET)


def _is_market_active(instant: datetime) -> bool:
    """MarketHoursUtil.isMarketActive(at:)."""
    local = instant.astimezone(_ET)
    if local.weekday() >= 5 or local.date().isoformat() in _HOLIDAYS:
        return False
    minute = local.hour * 60 + local.minute
    if local.date().isoformat() in _EARLY_CLOSES and minute >= 13 * 60:
        return False
    return 240 <= minute < 1200


def _settle_due(now, fetched_at, *, has_model=True, around_the_clock=False, attempt_at=None) -> bool:
    """The guard chain of `settleAfterBell`, in order."""
    if not has_model or around_the_clock:
        return False
    settled = _last_regular_close(now) + timedelta(seconds=_SETTLE_SECONDS)
    if not now >= settled:
        return False
    # Swift: `fetchedAt < settled || isMarketActive(at: fetchedAt)`, fetchedAt defaulting to
    # `.distantPast`, which is always `< settled` (the `||` short-circuits before the clock).
    if not (fetched_at is None or fetched_at < settled or _is_market_active(fetched_at)):
        return False
    if attempt_at is not None and (now - attempt_at).total_seconds() < _RETRY_SECONDS:
        return False
    return True


def _grid_floor(t: datetime, period: int, phase: int) -> datetime:
    """The latest instant at or before `t` on the grid `phase + k * period` (epoch seconds)."""
    k = (t.timestamp() - phase) // period
    return datetime.fromtimestamp(phase + k * period, tz=_ET)


class _Server:
    """A BUSY symbol on the backend, other viewers keeping every cache warm: the assembled build
    is rebuilt the moment it expires (a `_BUILD_TTL` grid with its own phase), and its quote leg
    and the price service's single quote are each on their own grid. `answer(t)` is
    `(built, priced)`: the build's market status is the session AT `built` (set at assembly),
    and its price was read from upstream at `priced`."""

    def __init__(self, build_phase: int = 0, quote_phase: int = 0, price_phase: int = 0):
        self.build_phase, self.quote_phase, self.price_phase = build_phase, quote_phase, price_phase

    def answer(self, t: datetime) -> tuple[datetime, datetime]:
        built = _grid_floor(t, _BUILD_TTL, self.build_phase)
        quoted = _grid_floor(built, _QUOTE_LEG_TTL, self.quote_phase)
        return built, _grid_floor(quoted, _PRICE_SERVICE_TTL, self.price_phase)


class _Screen:
    """The 30 s timer as the three view models now run it: inside the active window a tick
    refreshes; outside it, a tick runs `settleAfterBell`. `fail_slices` makes reads fail.

    With a `server`, each read goes through the repository's 25 s copy to that server and the
    answer on screen is kept (`shown`). `stamp_slack` is what the Swift subtracts from the
    request time for `headerFetchedAt`: `_SLICE_STAMP_SLACK` now, 0 for the first fix's
    `Date()` (the regression twin)."""

    def __init__(self, fetched_at, *, fail_slices=False, server=None, stamp_slack=_SLICE_STAMP_SLACK):
        self.fetched_at = fetched_at
        self.attempt_at = None
        self.catch_ups: list[datetime] = []
        self.fail_slices = fail_slices
        self.server = server
        self.stamp_slack = stamp_slack
        self.shown: tuple[datetime, datetime] | None = None
        self._client: tuple[datetime, tuple[datetime, datetime]] | None = None

    def _slice(self, now):
        if self.fail_slices:
            return
        if self.server is not None:
            if self._client is not None and (now - self._client[0]).total_seconds() < _SLICE_CLIENT_CACHE:
                answer = self._client[1]
            else:
                answer = self.server.answer(now)
                self._client = (now, answer)
            self.shown = answer
        self.fetched_at = now - timedelta(seconds=self.stamp_slack)

    @property
    def badge_says_a_session(self) -> bool:
        """The badge on screen names a live session: the answer's build was assembled inside
        the active window (the backend's status is set at assembly)."""
        assert self.shown is not None, "no answer reached the screen"
        return _is_market_active(self.shown[0])

    def settle(self, now):
        if _settle_due(now, self.fetched_at, attempt_at=self.attempt_at):
            self.attempt_at = now
            self.catch_ups.append(now)
            self._slice(now)

    def tick(self, now):
        if not _is_market_active(now):
            self.settle(now)
            return
        self._slice(now)

    def run(self, start, end, step=30):
        t = start
        while t <= end:
            self.tick(t)
            t += timedelta(seconds=step)


def _et(y, mo, d, h, mi, s=0):
    return datetime(y, mo, d, h, mi, s, tzinfo=_ET)


def test_the_model_reads_the_real_calendar():
    # Anti-vacuity: the half-day three days from this check, and Christmas, are in it.
    assert "2026-12-24" in _EARLY_CLOSES and "2026-12-25" in _HOLIDAYS
    assert _last_regular_close(_et(2026, 12, 24, 13, 0, 30)) == _et(2026, 12, 24, 13, 0)
    assert _last_regular_close(_et(2026, 12, 24, 12, 59)) == _et(2026, 12, 23, 16, 0)
    assert _last_regular_close(_et(2026, 12, 26, 10, 0)) == _et(2026, 12, 24, 13, 0)
    assert not _is_market_active(_et(2026, 12, 24, 13, 0))
    assert _is_market_active(_et(2026, 12, 24, 12, 59, 59))


def test_half_day_catches_up_after_the_bell_has_settled_then_stops():
    """Thu 2026-12-24: polling stops at 13:00. The catch-up waits for the settled bell (no
    read of a pre-auction print at 13:00:30), then reads every two minutes until a read's
    OLDEST possible answer (request − every cache) is past 13:02 — three reads — then stops."""
    screen = _Screen(fetched_at=_et(2026, 12, 24, 12, 57))
    screen.run(_et(2026, 12, 24, 12, 58), _et(2026, 12, 24, 16, 0))
    assert screen.catch_ups == [_et(2026, 12, 24, 13, 2), _et(2026, 12, 24, 13, 4), _et(2026, 12, 24, 13, 6)]
    # The boundary itself: one second before the settle, nothing.
    assert not _settle_due(_et(2026, 12, 24, 13, 1, 59), _et(2026, 12, 24, 12, 59, 30))
    assert _settle_due(_et(2026, 12, 24, 13, 2), _et(2026, 12, 24, 12, 59, 30))
    # A read made at 13:04 may carry a 13:02:xx price (or older): not yet surely settled.
    assert _settle_due(_et(2026, 12, 24, 13, 6), _et(2026, 12, 24, 13, 4) - timedelta(seconds=_SLICE_STAMP_SLACK))


def test_a_regular_evening_heals_the_after_hours_badge_and_stays_quiet_overnight():
    """Polling runs until 20:00 (after-hours). The first closed tick takes a slice; its answer
    may be a 19:59 build still saying "After Hours", so the catch-up reads again every two
    minutes until a read is surely past 20:00 — three reads — and the night after that makes
    no request."""
    screen = _Screen(fetched_at=_et(2026, 12, 22, 19, 59))
    screen.run(_et(2026, 12, 22, 19, 59, 30), _et(2026, 12, 23, 3, 59, 30))
    assert screen.catch_ups == [_et(2026, 12, 22, 20, 0), _et(2026, 12, 22, 20, 2), _et(2026, 12, 22, 20, 4)]


# Every phase of the server's three caches against every phase of the 30 s timer.
_PHASES = [
    (build, quote, price, tick)
    for build in range(0, _BUILD_TTL, 5)
    for quote in range(0, _QUOTE_LEG_TTL, 15)
    for price in range(0, _PRICE_SERVICE_TTL, 10)
    for tick in range(0, 30, 10)
]


def _evening(phases, stamp_slack) -> _Screen:
    build, quote, price, tick = phases
    start = _et(2026, 12, 22, 19, 58, tick)
    screen = _Screen(fetched_at=start - timedelta(seconds=stamp_slack),
                     server=_Server(build, quote, price), stamp_slack=stamp_slack)
    screen.run(start, _et(2026, 12, 22, 22, 0))
    return screen


def _half_day(phases, stamp_slack) -> _Screen:
    build, quote, price, tick = phases
    start = _et(2026, 12, 24, 12, 58, tick)
    screen = _Screen(fetched_at=start - timedelta(seconds=stamp_slack),
                     server=_Server(build, quote, price), stamp_slack=stamp_slack)
    screen.run(start, _et(2026, 12, 24, 15, 0))
    return screen


def test_a_busy_symbols_server_cache_never_keeps_after_hours_all_night():
    """The verifier's case: the slice projects a build cached 45 s whose status was set at
    assembly. Every phase of every cache ends the evening on a closed badge, in at most three
    reads, all before 20:05 — and stamped "now" (the first fix), some phases kept "After
    Hours" all night, which proves the model sees the bug."""
    kept_after_hours_when_stamped_now = 0
    for phases in _PHASES:
        screen = _evening(phases, _SLICE_STAMP_SLACK)
        assert not screen.badge_says_a_session, (phases, screen.catch_ups, screen.shown)
        assert 1 <= len(screen.catch_ups) <= 3, (phases, screen.catch_ups)
        assert screen.catch_ups[-1] < _et(2026, 12, 22, 20, 5), (phases, screen.catch_ups)
        kept_after_hours_when_stamped_now += _evening(phases, 0).badge_says_a_session
    assert kept_after_hours_when_stamped_now > 0, "the model no longer reproduces the bug"


def test_a_busy_symbols_server_cache_never_keeps_a_pre_bell_price_on_a_half_day():
    """Same sweep on the 2026-12-24 half-day: the price left on screen was read upstream after
    the settled bell (13:02) and the badge is closed, in at most three reads before 13:07.
    Stamped "now", some phases kept a price read before 13:02."""
    settled = _et(2026, 12, 24, 13, 2)
    kept_pre_settle_price_when_stamped_now = 0
    for phases in _PHASES:
        screen = _half_day(phases, _SLICE_STAMP_SLACK)
        built, priced = screen.shown
        assert priced >= settled and not _is_market_active(built), (phases, screen.catch_ups, screen.shown)
        assert 1 <= len(screen.catch_ups) <= 3, (phases, screen.catch_ups)
        assert screen.catch_ups[-1] < _et(2026, 12, 24, 13, 7), (phases, screen.catch_ups)
        kept_pre_settle_price_when_stamped_now += _half_day(phases, 0).shown[1] < settled
    assert kept_pre_settle_price_when_stamped_now > 0, "the model no longer reproduces the bug"


def test_a_weekend_foreground_catches_up_friday_and_then_stops():
    """Fri 15:30 slice, phone locked, unlocked Saturday: the timer's arm runs the check
    at once and finds the header older than Friday's settled bell."""
    screen = _Screen(fetched_at=_et(2026, 12, 18, 15, 30))
    screen.settle(_et(2026, 12, 19, 10, 0))  # the pre-loop call on arm
    screen.run(_et(2026, 12, 19, 10, 0, 30), _et(2026, 12, 20, 23, 0))
    assert screen.catch_ups == [_et(2026, 12, 19, 10, 0)]


def test_a_screen_opened_while_closed_makes_no_extra_request():
    """Opened Saturday 10:00: the full detail is stamped as old as every cache in front of it
    allows (now − 240 s), which is still after Friday's settled bell — no catch-up. The index
    detail (no client copy, now − 120 s) likewise."""
    opened = _et(2026, 12, 19, 10, 0)
    for slack in (_DETAIL_STAMP_SLACK, _SERVER_SLACK):
        screen = _Screen(fetched_at=opened - timedelta(seconds=slack))
        screen.settle(opened)
        screen.run(opened + timedelta(seconds=30), _et(2026, 12, 19, 18, 0))
        assert screen.catch_ups == [], slack


def test_a_screen_opened_just_past_20_00_catches_up_its_possibly_pre_20_00_detail():
    """Opened Mon 20:02: the full detail may be a 19:58 build ("After Hours"), so the arm's
    check reads a slice at once. Opened at 20:05, the detail is surely past 20:00: nothing."""
    assert _settle_due(_et(2026, 12, 21, 20, 2), _et(2026, 12, 21, 20, 2) - timedelta(seconds=_DETAIL_STAMP_SLACK))
    assert not _settle_due(_et(2026, 12, 21, 20, 5), _et(2026, 12, 21, 20, 5) - timedelta(seconds=_DETAIL_STAMP_SLACK))


def test_a_stamp_from_the_previous_evening_catches_up_the_next_close():
    """Loaded Mon 20:30 (closed), back Tue 22:00 with the app suspended in between: the badge
    must not keep Monday's close."""
    loaded = _et(2026, 12, 21, 20, 30)
    stamp = loaded - timedelta(seconds=_DETAIL_STAMP_SLACK)
    assert not _settle_due(loaded, stamp)
    assert _settle_due(_et(2026, 12, 22, 22, 0), stamp)


def test_a_holiday_reaches_back_to_the_half_day_close():
    """Christmas (a Friday holiday) after the half-day: the last close is Thu 13:00."""
    assert _settle_due(_et(2026, 12, 25, 10, 0), _et(2026, 12, 24, 12, 0))
    assert not _settle_due(_et(2026, 12, 25, 10, 0), _et(2026, 12, 24, 13, 5))


def test_overnight_and_pre_dawn_stay_quiet_after_a_settled_read():
    stamp = _et(2026, 12, 22, 20, 0)  # the catch-up after the window ended
    for now in (_et(2026, 12, 22, 23, 0), _et(2026, 12, 23, 3, 59)):
        assert not _settle_due(now, stamp)


def test_no_model_or_a_round_the_clock_symbol_never_catches_up():
    now, old = _et(2026, 12, 19, 10, 0), _et(2026, 12, 18, 15, 0)
    assert _settle_due(now, old)
    assert not _settle_due(now, old, has_model=False)
    assert not _settle_due(now, old, around_the_clock=True)
    # A nil stamp with a model on screen counts as stale, never as current.
    assert _settle_due(now, None)


def test_a_failing_read_is_retried_every_two_minutes_not_every_tick():
    screen = _Screen(fetched_at=_et(2026, 12, 18, 15, 30), fail_slices=True)
    screen.run(_et(2026, 12, 19, 10, 0), _et(2026, 12, 19, 10, 10))
    gaps = {(b - a).total_seconds() for a, b in zip(screen.catch_ups, screen.catch_ups[1:])}
    # 10:00, 10:02, …, 10:10: six reads in ten minutes, never one per 30 s tick.
    assert len(screen.catch_ups) == 6 and gaps == {120.0}, screen.catch_ups


# ── 1b. …and the Swift is that rule ──────────────────────────────────────────


@pytest.mark.parametrize("vm,data,slice_call", _AFTER_BELL_VMS)
def test_the_swift_rule_is_the_modelled_rule(vm, data, slice_call):
    code = _vm(vm)
    body = _flat(_block(code, "private func settleAfterBell(now: Date = Date()) async"))
    assert re.search(rf"guard {data} != nil[ ,]", body), f"{vm}: catches up with no model to merge into"
    clauses = [
        "let fetchedAt = headerFetchedAt ?? .distantPast",
        "let settled = MarketHoursUtil.lastRegularClose(before: now) .addingTimeInterval(Self.afterBellSettleSeconds)",
        "guard now >= settled, fetchedAt < settled || MarketHoursUtil.isMarketActive(at: fetchedAt) else { return }",
        "if let tried = afterBellAttemptAt, now.timeIntervalSince(tried) < Self.afterBellRetrySeconds { return }",
        "afterBellAttemptAt = now",
    ]
    at = -1
    for clause in clauses:
        i = body.find(clause)
        assert i > at, f"{vm}.settleAfterBell lost or reordered {clause!r}\n{body}"
        at = i
    assert body.find(f"await {slice_call}") > at, f"{vm}: the catch-up no longer reads the light slice"
    flat = _flat(code)
    assert f"private static let afterBellSettleSeconds: TimeInterval = {_SETTLE_SECONDS}" in flat
    assert f"private static let afterBellRetrySeconds: TimeInterval = {_RETRY_SECONDS}" in flat


def test_the_commodity_catch_up_skips_a_round_the_clock_symbol():
    body = _flat(_block(_vm("CommodityDetailViewModel"), "private func settleAfterBell(now: Date = Date()) async"))
    assert "guard commodityData != nil, !MarketHoursUtil.symbolTradesAroundTheClock(commoditySymbol) else { return }" in body


@pytest.mark.parametrize("vm,data,slice_call", _AFTER_BELL_VMS)
def test_the_timer_runs_the_catch_up_on_arm_and_on_every_closed_tick(vm, data, slice_call):
    timer = _block(_vm(vm), "private func startChartRefreshTimer()")
    loop_at = timer.index("while !Task.isCancelled")
    on_arm = re.search(
        r"if\s+!MarketHoursUtil\.isMarketActive\(\)\s*\{\s*await\s+self\?\.settleAfterBell\(\)\s*\}",
        timer[:loop_at])
    assert on_arm, f"{vm}: arming outside the window no longer catches the header up"
    loop = _walk(timer, timer.index("{", loop_at))
    tick = re.search(
        r"if\s+!MarketHoursUtil\.isMarketActive\(\)\s*\{\s*await\s+self\.settleAfterBell\(\)\s*\}", loop)
    assert tick, f"{vm}: a closed tick does nothing again — the header freezes at the bell"
    gate = loop.find("else { continue }")
    assert gate != -1 and tick.start() < gate, f"{vm}: the catch-up sits behind the market-hours gate"
    # The active-window refresh is untouched: the gate still guards the light slice.
    assert loop.find("refreshLiveSlice(", gate) != -1


def _assert_stamped_as_old_as_the_answer(vm: str, body: str, write: str, stamp: str) -> None:
    """`let requestedAt = Date()` before the request's `try await`, then, after the model
    write and in the success path only, `headerFetchedAt` = that request time less `stamp`'s
    caches. Never `Date()` after the await: that is the first fix's bug."""
    flat = _flat(body)
    catch_at = flat.index("} catch {")
    asked, awaited = flat.find("let requestedAt = Date()"), flat.find("try await")
    at, stamped = flat.find(write), flat.find(stamp)
    assert 0 <= asked < awaited, f"{vm}: the request time is not taken before the await\n{flat}"
    assert awaited < at < stamped < catch_at, f"{vm}: the header stamp moved or is gone\n{flat}"
    assert "headerFetchedAt = Date()" not in flat, f"{vm}: a read is stamped 'now' again"
    assert "headerFetchedAt" not in flat[catch_at:], f"{vm}: a FAILED read stamps the header"


_SLICE_STAMP = ("self.headerFetchedAt = requestedAt.addingTimeInterval( "
                "-(Self.sliceClientCacheSeconds + Self.serverReadSlackSeconds) )")
_DETAIL_STAMP = ("self.headerFetchedAt = requestedAt.addingTimeInterval( "
                 "-(Self.detailClientCacheSeconds + Self.serverReadSlackSeconds) )")


@pytest.mark.parametrize("vm,write", [
    ("ETFDetailViewModel", "self.etfData = model"),
    ("IndexDetailViewModel", "self.indexData = merged"),
    ("CommodityDetailViewModel", "self.commodityData = data"),
])
def test_every_merged_slice_stamps_the_header_as_old_as_its_answer(vm, write):
    header = ("private func refreshLiveSlice(includeChart: Bool, userInitiated: Bool) async"
              if vm == "CommodityDetailViewModel" else "private func refreshLiveSlice(includeChart: Bool) async")
    _assert_stamped_as_old_as_the_answer(vm, _block(_vm(vm), header), write, _SLICE_STAMP)


@pytest.mark.parametrize("vm,header,write", [
    ("ETFDetailViewModel", "private func fetchETFDetail(range: ChartTimeRange, interval: ChartInterval) async",
     "self.etfData = model"),
    ("CommodityDetailViewModel", "private func fetchCommodityDetail() async", "self.commodityData = model"),
])
def test_a_client_cached_full_detail_is_stamped_as_old_as_the_cache(vm, header, write):
    """The repository serves these two from a 120 s copy of a server build: a pre-bell copy
    stamped "now" would hide the bell from the catch-up."""
    code = _vm(vm)
    _assert_stamped_as_old_as_the_answer(vm, _block(code, header), write, _DETAIL_STAMP)
    repo = _flat(_code(_REPOSITORY))
    ttl = re.search(r"static let volatile: TimeInterval = (\d+)", repo)
    assert ttl, "StockRepository.CacheTTL.volatile moved"
    assert int(ttl.group(1)) == _DETAIL_CLIENT_CACHE
    assert f"private static let detailClientCacheSeconds: TimeInterval = {ttl.group(1)}" in _flat(code), (
        f"{vm}: the stamp's offset no longer matches the repository's cache age")
    getter = "func getETFDetail(" if vm == "ETFDetailViewModel" else "func getCommodityDetail("
    assert "maxAge: CacheTTL.volatile" in _block(_code(_REPOSITORY), getter)


def test_the_index_full_detail_has_no_client_copy_but_a_server_one():
    body = _block(_vm("IndexDetailViewModel"), "private func fetchIndexDetail() async")
    assert "APIClient.shared.request(" in body, "the index detail gained a client cache — re-read this test"
    _assert_stamped_as_old_as_the_answer(
        "IndexDetailViewModel", body, "self.indexData = model",
        "self.headerFetchedAt = requestedAt.addingTimeInterval(-Self.serverReadSlackSeconds)")


def _backend_ttl(module: str) -> int:
    src = (_SERVICES / f"{module}.py").read_text(encoding="utf-8")
    m = re.search(r"^_QUOTE_TTL = (\d+)(?:\.0)?\b", src, flags=re.MULTILINE)
    assert m, f"{module}._QUOTE_TTL moved — the stamp slack cannot be checked"
    return int(m.group(1))


@pytest.mark.parametrize("vm,service,slice_getter", [
    ("ETFDetailViewModel", "etf_service", "func getETFQuote("),
    ("IndexDetailViewModel", "index_service", "func getIndexQuote("),
    ("CommodityDetailViewModel", "commodity_service", "func getCommodityQuote("),
])
def test_the_stamp_slack_is_every_cache_in_front_of_the_answer(vm, service, slice_getter):
    """The Swift constants, the model's, and their sources agree: the repository's slice copy,
    the service's assembled build and its quote leg (both `_QUOTE_TTL`, and both cached with
    it), and the price service's single quote. A cache added or lengthened there must lengthen
    the stamp here, or a catch-up can stop on a pre-bell answer again."""
    flat = _flat(_vm(vm))
    slack = re.search(r"private static let serverReadSlackSeconds: TimeInterval = (\d+) \+ (\d+) \+ (\d+)", flat)
    assert slack, f"{vm}.serverReadSlackSeconds moved"
    build, leg, price = (int(g) for g in slack.groups())
    ttl = _backend_ttl(service)
    assert (build, leg, price) == (ttl, ttl, _backend_ttl("price_service"))
    assert (build, leg, price) == (_BUILD_TTL, _QUOTE_LEG_TTL, _PRICE_SERVICE_TTL), "the model drifted"
    service_src = _flat((_SERVICES / f"{service}.py").read_text(encoding="utf-8"))
    assert "_cache_set(cache_key, result, _QUOTE_TTL)" in service_src, f"{service}: the assembled build's TTL moved"
    assert "_cache_set(key, quote, _QUOTE_TTL)" in service_src, f"{service}: the quote leg's TTL moved"
    chart = re.search(r"static let chart: TimeInterval = (\d+)", _flat(_code(_REPOSITORY)))
    assert chart and int(chart.group(1)) == _SLICE_CLIENT_CACHE
    assert f"private static let sliceClientCacheSeconds: TimeInterval = {_SLICE_CLIENT_CACHE}" in flat
    assert "maxAge: CacheTTL.chart" in _block(_code(_REPOSITORY), slice_getter)


# ── 2. Load errors go through AppError ───────────────────────────────────────


def test_the_etf_load_error_is_the_typed_message():
    code = _vm("ETFDetailViewModel")
    assert "Unable to load ETF data" not in code, "the fixed 'Pull to refresh' string is back"
    body = _block(code, "private func fetchETFDetail(range: ChartTimeRange, interval: ChartInterval) async")
    catch = body[body.index("} catch {"):]
    _, gate = _block_at(catch, r"if\s+token\s*==\s*self\.chartRequestToken\s*\{")
    cancel = gate.find("guard !Task.isCancelled else { return }")
    write = gate.find("self.errorMessage = AppError.from(error).message")
    assert 0 <= cancel < write, f"cancelled loads must not show an error, and the message must be AppError's\n{gate}"
    assert not re.search(r'errorMessage\s*=\s*"', catch), "a hard-coded error string is back"


def test_the_index_load_error_is_the_typed_message_and_picks_its_glyph():
    code = _vm("IndexDetailViewModel")
    assert "Unable to load index data" not in code, "the fixed 'Pull to refresh' string is back"
    body = _block(code, "private func fetchIndexDetail() async")
    catch = body[body.index("} catch {"):]
    _, gate = _block_at(catch, r"if\s+token\s*==\s*self\.chartRequestToken\s*\{")
    _, cancelled = _block_at(gate, r"guard\s+!Task\.isCancelled\s+else\s*\{")
    assert "self.isLoading = false" in cancelled and "return" in cancelled, (
        "a cancelled load must still clear the loading state")
    flat = _flat(gate)
    assert flat.find("guard !Task.isCancelled") < flat.find("let appError = AppError.from(error)") \
        < flat.find("self.errorMessage = appError.message")
    assert "case .noConnection, .timeout: self.errorIsOffline = true" in flat
    assert "default: self.errorIsOffline = false" in flat
    assert not re.search(r'errorMessage\s*=\s*"', catch), "a hard-coded error string is back"
    assert "@Published private(set) var errorIsOffline: Bool = false" in code


def test_the_index_banner_shows_the_offline_glyph_only_when_offline():
    view = _code(_SCREENS / "IndexDetailView.swift")
    _, banner = _block_at(view, r"if\s+let\s+error\s*=\s*viewModel\.errorMessage\s*\{")
    assert 'Image(systemName: viewModel.errorIsOffline ? "wifi.slash" : "exclamationmark.triangle")' in banner
    assert 'Image(systemName: "wifi.slash")' not in banner, "every error is drawn as offline again"


# ── 3. Profile links ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("vm,fn", [
    # Takes the address the row drew (final review 2026-12-22, ios-models-views-1).
    ("ETFDetailViewModel", "func handleWebsiteTap(_ website: String)"),
    ("IndexDetailViewModel", "func handleWebsiteTap()"),
    ("CryptoDetailViewModel", "func handleWebsiteTap()"),
    ("CryptoDetailViewModel", "func handleWhitepaperTap()"),
])
def test_profile_link_taps_go_through_the_shared_helper(vm, fn):
    body = _block(_vm(vm), fn)
    assert re.search(r"guard\s+let\s+url\s*=\s*profileLinkURL\(", body), (
        f"{vm}.{fn}: builds its own URL again (https://https://…, a bare https://)")
    assert "URL(string:" not in body, f"{vm}.{fn}: a hand-built URL is back"
    _, refused = _block_at(body, r"guard\s+let\s+url\s*=\s*profileLinkURL\([^)]*\)\s*else\s*\{")
    assert "log.warning(" in refused and "return" in refused, f"{vm}.{fn}: an unusable link is dropped silently"
    assert "openExternal(url, into: &browserLink)" in body


def test_the_shared_link_helper_keeps_its_contract():
    """Owned by the profile-section fix; these handlers call it by this exact signature."""
    assert "nonisolated func profileLinkURL(_ raw: String?) -> URL?" in _code(_IN_APP_BROWSER)


# ── 4. Re-appear never re-applies a cached full detail, nor freezes a stale one ──


def _rereads_full_detail(now: datetime, landed: datetime | None) -> bool:
    """`refreshHeaderOnReappear`: the light slice only while the repository can still answer
    the full detail from its copy (`CacheTTL.volatile` after it landed); else the full detail."""
    return landed is None or (now - landed).total_seconds() >= _DETAIL_CLIENT_CACHE


def test_a_reappear_rereads_the_full_detail_only_once_its_client_copy_expired():
    landed = _et(2026, 12, 21, 15, 0)
    # Pushed a related ETF and popped back within two minutes: the copy would step back.
    assert not _rereads_full_detail(landed + timedelta(seconds=119.9), landed)
    assert _rereads_full_detail(landed + timedelta(seconds=120), landed)
    # The verifier's case: SPY on 3M left Monday 15:00, popped back Tuesday 16:30. The slice
    # carries no daily bars, so only the full detail can draw Tuesday's candle.
    assert _rereads_full_detail(_et(2026, 12, 22, 16, 30), landed)
    # No landing on record (never in practice: the model only comes from the full detail).
    assert _rereads_full_detail(landed, None)


def _assert_reappear_helper(code: str, vm: str, slice_call: str, full_call: str, header: str, write: str) -> None:
    """The Swift is `_rereads_full_detail`, and the landing it reads is written only by a
    successful full detail, after the model write."""
    helper = _block(code, "private func refreshHeaderOnReappear() async")
    gate = re.search(
        r"if\s+let\s+landed\s*=\s*fullDetailLandedAt\s*,\s*"
        r"Date\(\)\.timeIntervalSince\(landed\)\s*<\s*Self\.detailClientCacheSeconds\s*\{", helper)
    assert gate, f"{vm}.refreshHeaderOnReappear lost its copy-age gate\n{helper}"
    then = _walk(helper, gate.end() - 1)
    assert f"await {slice_call}" in _flat(then), f"{vm}: a fresh copy no longer takes the light slice"
    assert full_call not in then, f"{vm}: a fresh copy re-applies the cached full detail again"
    rest = helper[gate.end() - 1 + len(then):]
    els = re.match(r"\s*else\s*\{", rest)
    assert els, f"{vm}: an expired copy no longer re-reads the full detail"
    otherwise = _walk(rest, els.end() - 1)
    assert f"await {full_call}" in otherwise and "refreshLiveSlice(" not in otherwise
    body = _block(code, header)
    catch_at = body.index("} catch {")
    landed = body.find("self.fullDetailLandedAt = Date()")
    assert 0 <= body.find(write) < landed < catch_at, f"{vm}: the full detail no longer records its landing"
    assert code.count("fullDetailLandedAt =") == 1, f"{vm}: something else writes the landing"


def test_an_etf_reappear_never_reapplies_the_cached_detail_nor_freezes_a_stale_one():
    code = _vm("ETFDetailViewModel")
    body = _block(code, "func loadETFData()")
    start, reappear = _block_at(body, r"if\s+etfData\s*!=\s*nil\s*\{")
    for needed in ("refreshHeaderOnReappear()", "maybeStartStreaming()", "fetchETFNews()",
                   "checkWatchlistStatus()", "return"):
        assert needed in reappear, f"loadETFData's re-appear path lost {needed!r}"
    for banned in ("fetchETFDetail(", "refreshLiveSlice(", "loadCore(", "isLoading = true", "errorMessage = nil"):
        assert banned not in reappear, f"the re-appear path runs {banned!r} directly again"
    first_load = body[start + len(reappear):]
    for needed in ("isLoading = true", "fetchETFDetail()", "loadCore()"):
        assert needed in first_load, f"the first load lost {needed!r}"
    assert body.index("if etfData != nil") < body.index("isLoading = true")
    _assert_reappear_helper(
        code, "ETFDetailViewModel",
        slice_call="refreshLiveSlice(includeChart: chartSettings.selectedInterval.isIntraday)",
        full_call="fetchETFDetail()",
        header="private func fetchETFDetail(range: ChartTimeRange, interval: ChartInterval) async",
        write="self.etfData = model")


def test_a_commodity_reappear_never_reapplies_the_cached_detail_nor_freezes_a_stale_one():
    code = _vm("CommodityDetailViewModel")
    body = _block(code, "func loadCommodityData()")
    assert re.search(r"let\s+hasFullModel\s*=\s*commodityData\s*!=\s*nil", body)
    _, first_only = _block_at(body, r"if\s+!hasFullModel\s*\{")
    assert "isLoading = true" in first_only and body.count("isLoading = true") == 1
    start, reappear = _block_at(body, r"if\s+hasFullModel\s*\{")
    assert "refreshHeaderOnReappear()" in reappear
    for needed in ("fetchCommodityNews()", "fetchTechnicalAnalysis()", "checkWatchlistStatus()", "return"):
        assert needed in reappear, f"loadCommodityData's re-appear path lost {needed!r}"
    for banned in ("fetchCommodityDetail(", "refreshLiveSlice(", "loadCore("):
        assert banned not in reappear, f"the re-appear path runs {banned!r} directly again"
    rest = body[start + len(reappear):]
    assert "fetchCommodityDetail()" in rest and "loadCore()" in rest
    # The refresh is re-armed on both paths (the pop's onDisappear stopped it).
    assert body.index("self.startLivePriceUpdates()") < start
    _assert_reappear_helper(
        code, "CommodityDetailViewModel",
        slice_call="refreshLiveSlice( includeChart: chartSettings.selectedInterval.isIntraday, userInitiated: false )",
        full_call="fetchCommodityDetail()",
        header="private func fetchCommodityDetail() async",
        write="self.commodityData = model")


# ── 5. The commodity share names the commodity, never FMP's code ─────────────


def test_the_commodity_share_never_carries_the_fmp_code():
    block = _block(_code(_SCREENS / "CommodityDetailView.swift"), "private var shareItems: [Any]")
    assert ".symbol" not in block, "the share prints the model's symbol (FMP's GCUSD / CLUSD) again"
    # The full model's name (never `headerData`: only the header gate may read it).
    assert re.search(r"guard\s+let\s+name\s*=\s*viewModel\.commodityData\?\.name", block)
    assert "return ShareContent.items(name)" in block
    assert "return ShareContent.items(commoditySymbol)" in block  # the mid-load fallback stays


# ── anti-vacuity ─────────────────────────────────────────────────────────────


def test_the_scanners_are_not_vacuous():
    src = 'func a() {\n    // URL(string: "https://\\(x)")\n    let u = "https://x" // tail\n    if b { c() }\n}\n'
    stripped = _strip_comments(src)
    assert "URL(string:" not in stripped and "tail" not in stripped
    assert '"https://x"' in stripped, "the stripper ate a string literal"
    assert _block(stripped, "func a()").endswith("}")
    _, inner = _block_at(stripped, r"if\s+b\s*\{")
    assert inner == "{ c() }"
    with pytest.raises(AssertionError):
        _block(stripped, "func missing()")
