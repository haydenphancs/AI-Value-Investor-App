"""Overview final review 2026-12-22, finding ios-viewmodels-1: a stock screen whose Key Statistics
were loaded before about 09:34 ET and that stays open into the regular session kept the previous
session's Open / Day High / Day Low / Volume under today's labels all session.

Why: `noteLiveOverviewApplied` stamps the statistics `min(requestedAt, fetchedAt) - 240 s`; a
pre-market stamp makes `patchingSessionKeyStatistics` refuse every in-session poll tick (the backend
fills those rows from the LAST completed session before 09:30), and nothing re-fetched the overview
while the screen stayed up.

The fix (`TickerDetailViewModel`): the 15 s poll (`pollQuotePrice`) calls
`refetchSessionKeyStatisticsIfNeeded()`, which starts ONE overview-only re-fetch per session per
screen once `sessionKeyStatisticsRefetchDue(statisticsAsOf:now:)` says the statistics are not from
the session the rows describe now — the path a pull-to-refresh takes when it joins a load (drop the
ticker's client cache, then `startOverviewPhase` only when no phase is in flight).

Collateral of the same review (fix round 2): the trigger first ran in the open regular session only,
so a pre-market load brought back after the bell (16:00-20:00), or an evening load brought back after
the next session's close, on a weekend or a half-day afternoon, still showed the older session's
figures beside the newer close. The rule now targets the session the rows DESCRIBE at every hour
(`MarketHoursUtil.numbersSessionDay`, the Swift copy of the backend's `ohl_target_session` — checked
against the real backend function below), and the poll loop's 60 s tick outside the active window
calls the same helper. The once-per-session key is that target session, so the after-hours re-fetch
of one day and the in-session re-fetch of the next never share a key.

There is no XCTest target: SOURCE SCANS over the Swift (comments stripped, brace-bound to the
declaration checked, each guard mutation-checked below), plus a Python MODEL of the decision rule
run against outlier clocks, proven consistent with the poll's own patch guard, and proven equal to
"the stamp's session differs from the backend's target session" over two weeks of clocks.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Callable, Optional
from zoneinfo import ZoneInfo

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_VM_PATH = _IOS / "ViewModels" / "TickerDetailViewModel.swift"
_MARKET_HOURS = _IOS / "Core" / "Utilities" / "MarketHoursUtil.swift"
_EXTENDED_HOURS_MODELS = _IOS / "Models" / "ExtendedHoursModels.swift"

_POLL = "private func pollQuotePrice() async {"
_LOOP = "quotePollTask = Task {"
_CLOSED_BRANCH = "guard MarketHoursUtil.isMarketActive() else {"
_HELPER = "private func refetchSessionKeyStatisticsIfNeeded(now: Date = Date()) {"
_DECISION = "static func sessionKeyStatisticsRefetchDue(statisticsAsOf: Date?, now: Date) -> Date? {"
_OUT_OF_SESSION = "guard MarketHoursUtil.isRegularSessionOpen(at: now) else {"
_PATCH = "static func patchingSessionKeyStatistics("
_NUMBERS_SESSION_DAY = "nonisolated static func numbersSessionDay(at instant: Date) -> Date {"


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


def _raw(path: Path) -> str:
    assert path.exists(), f"this scan has drifted — {path} moved"
    return path.read_text(encoding="utf-8")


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
    return _walk(src, src.index("{", start + len(header) - 1))


def _flat(src: str) -> str:
    return re.sub(r"\s+", " ", src)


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


# ── the source checks (each run on the live file, and on mutants below) ──────


def _check_the_poll_calls_the_refetch_before_its_quote(vm_raw: str) -> None:
    vm = _strip_comments(vm_raw)
    poll = _flat(_block(vm, _POLL))
    _ordered(poll, [
        "guard delisting == nil else { stopQuotePoll() return } do {",
        "refetchSessionKeyStatisticsIfNeeded()",
        "stockRepository.getStockQuote(ticker: tickerSymbol, maxAge: 0)",
        "Self.patchingSessionKeyStatistics(",
    ])
    assert poll.count("refetchSessionKeyStatisticsIfNeeded()") == 1, "the poll starts the check once a tick"
    # The declaration + the poll's call + the loop's call outside the active window: no other path
    # (a load, a re-appear, a pull-to-refresh) spends it.
    assert len(re.findall(r"\brefetchSessionKeyStatisticsIfNeeded\(", vm)) == 3


def _check_the_loop_runs_the_refetch_outside_the_window(vm_raw: str) -> None:
    """Outside the active window the 15 s poll sleeps and only the 60 s catch-up runs: a screen
    brought back on Saturday or after 20:00 must be checked there too."""
    vm = _strip_comments(vm_raw)
    loop = _flat(_block(vm, _LOOP))
    closed = _flat(_block(loop, _CLOSED_BRANCH))
    _ordered(closed, [
        "self.refetchSessionKeyStatisticsIfNeeded()",
        "await self.catchUpHeaderAfterBell()",
        "Task.sleep(nanoseconds: 60_000_000_000)",
        "continue",
    ])
    assert closed.count("refetchSessionKeyStatisticsIfNeeded()") == 1
    # Inside the window the poll calls it (one place per branch, never both on one tick).
    assert loop.count("refetchSessionKeyStatisticsIfNeeded()") == 1
    assert loop.index("await self.pollQuotePrice()") > loop.index(closed)


def _check_the_helper_gates_once_per_session_before_the_fetch(vm_raw: str) -> None:
    vm = _strip_comments(vm_raw)
    helper = _flat(_block(vm, _HELPER))
    _ordered(helper, [
        "guard !Task.isCancelled, isScreenVisible, delisting == nil, tickerData != nil else { return }",
        "guard let session = Self.sessionKeyStatisticsRefetchDue(statisticsAsOf: keyStatisticsAsOf, now: now) else { return }",
        # The once-per-session gate, and a phase in flight is never doubled (nor spends the slot).
        "guard keyStatisticsRefetchSession != session, overviewTask == nil else { return }",
        # The gate key is set BEFORE the fetch starts: a failed re-fetch is never re-sent.
        "keyStatisticsRefetchSession = session",
        "[keystats-session-refetch]",
        # The pull-to-refresh path: the client cache dropped, then the overview phase alone.
        "stockRepository.invalidate(symbol: tickerSymbol)",
        "let phase: Task<Bool, Never> = startOverviewPhase(tickerSymbol)",
        "await phase.value",
        "if !self.isScreenVisible { self.stopLivePriceUpdates() }",
    ])
    assert helper.count("startOverviewPhase(") == 1
    # Overview ONLY: never the whole load, the chart, the Financials fetchers or the news pager,
    # and never a plan-change fence over every other ticker.
    for banned in ("loadTickerData(", "fetchChartData(", "fetchFinancialSections(", "fetchStockNews(",
                   "newsPager", "refreshWantsOverview", "fenceEverySymbol", "loadTask",
                   "startLivePriceUpdates(", "retryFinancials("):
        assert banned not in helper, f"the Key Statistics re-fetch reaches {banned}"


def _check_the_gate_is_written_only_by_the_helper(vm_raw: str) -> None:
    vm = _strip_comments(vm_raw)
    assert len(re.findall(r"private var keyStatisticsRefetchSession: Date\?", vm)) == 1
    writes = re.findall(r"\bkeyStatisticsRefetchSession\s*=[^=]", vm)
    assert len(writes) == 1, f"the once-per-session gate is written {len(writes)} times — reset elsewhere?"
    helper = _block(vm, _HELPER)
    assert re.search(r"\bkeyStatisticsRefetchSession\s*=[^=]", helper)


def _check_the_decision_targets_the_session_the_rows_describe(vm_raw: str) -> None:
    vm = _strip_comments(vm_raw)
    decision = _flat(_block(vm, _DECISION))
    # The key (and the target) is the session the rows describe NOW, at every hour.
    assert decision.startswith("{ let session: Date = MarketHoursUtil.numbersSessionDay(at: now) "), decision[:120]
    assert decision.count("let session") == 1
    # Outside the regular session: re-fetch when the stamp's own session is not that target.
    outside = _flat(_block(decision, _OUT_OF_SESSION))
    assert outside == ("{ guard let asOf = statisticsAsOf else { return session } "
                       "guard MarketHoursUtil.numbersSessionDay(at: asOf) == session else { return session } "
                       "return nil }"), outside
    # Inside it: the settle wait, then the patch guard's own session test.
    inside = decision[decision.index(outside) + len(outside):]
    _ordered(inside, [
        "let settled: Date = now.addingTimeInterval(-headerReadSlackCachedSeconds)",
        "guard MarketHoursUtil.isRegularSessionOpen(at: settled) else { return nil }",
        "let close: Date = MarketHoursUtil.lastRegularClose(before: now)",
        "guard MarketHoursUtil.lastRegularClose(before: settled) == close else { return nil }",
        "guard let asOf = statisticsAsOf else { return session }",
        "guard MarketHoursUtil.isRegularSessionOpen(at: asOf) else { return session }",
        "guard MarketHoursUtil.lastRegularClose(before: asOf) == close else { return session }",
    ])
    # Only statistics stamped inside THIS open session fall through to "nothing to do".
    assert decision.rstrip().endswith("else { return session } return nil }"), decision[-120:]
    # The close is a comparison only, never the key handed back.
    assert "return close" not in decision
    # The session test is the regular session's or the rows' target: never the active window.
    assert "isMarketActive" not in decision and "liveSessionStatus" not in decision
    assert decision.count("return session") == 5 and decision.count("return nil") == 4


_CHECKS: list[Callable[[str], None]] = [
    _check_the_poll_calls_the_refetch_before_its_quote,
    _check_the_loop_runs_the_refetch_outside_the_window,
    _check_the_helper_gates_once_per_session_before_the_fetch,
    _check_the_gate_is_written_only_by_the_helper,
    _check_the_decision_targets_the_session_the_rows_describe,
]


@pytest.mark.parametrize("check", _CHECKS, ids=lambda c: c.__name__)
def test_the_live_source(check):
    check(_raw(_VM_PATH))


_OUTSIDE_BRANCH = (
    "        guard MarketHoursUtil.isRegularSessionOpen(at: now) else {\n"
    "            guard let asOf = statisticsAsOf else { return session }\n"
    "            guard MarketHoursUtil.numbersSessionDay(at: asOf) == session else { return session }\n"
    "            return nil\n"
    "        }\n"
)

# Each mutant breaks ONE rule in memory (the live file is never touched); the matching check must
# fail on it. A mutant that does not change the source is itself a failure (a vacuous mutation).
_MUTANTS = [
    ("the poll no longer calls the check",
     "            refetchSessionKeyStatisticsIfNeeded()\n",
     "",
     _check_the_poll_calls_the_refetch_before_its_quote),
    ("the call survives only as a comment",
     "            refetchSessionKeyStatisticsIfNeeded()\n",
     "            // refetchSessionKeyStatisticsIfNeeded()\n",
     _check_the_poll_calls_the_refetch_before_its_quote),
    ("the call moves after the quote read",
     "            refetchSessionKeyStatisticsIfNeeded()\n",
     "",
     _check_the_poll_calls_the_refetch_before_its_quote,
     ("            let readStartedAt = Date()\n"
      "            let quote = try await stockRepository.getStockQuote(ticker: tickerSymbol, maxAge: 0)\n",
      "            let readStartedAt = Date()\n"
      "            let quote = try await stockRepository.getStockQuote(ticker: tickerSymbol, maxAge: 0)\n"
      "            refetchSessionKeyStatisticsIfNeeded()\n")),
    ("the loop's closed branch never checks",
     "                    self.refetchSessionKeyStatisticsIfNeeded()\n",
     "",
     _check_the_loop_runs_the_refetch_outside_the_window),
    ("the loop's call survives only as a comment",
     "                    self.refetchSessionKeyStatisticsIfNeeded()\n",
     "                    // self.refetchSessionKeyStatisticsIfNeeded()\n",
     _check_the_loop_runs_the_refetch_outside_the_window),
    ("a third caller spends the session (the loop calls it on every tick)",
     "                await self.pollQuotePrice()\n",
     "                self.refetchSessionKeyStatisticsIfNeeded()\n                await self.pollQuotePrice()\n",
     _check_the_poll_calls_the_refetch_before_its_quote),
    ("the once-per-session gate is dropped",
     "guard keyStatisticsRefetchSession != session, overviewTask == nil else { return }",
     "guard overviewTask == nil else { return }",
     _check_the_helper_gates_once_per_session_before_the_fetch),
    ("a phase in flight is doubled",
     "guard keyStatisticsRefetchSession != session, overviewTask == nil else { return }",
     "guard keyStatisticsRefetchSession != session else { return }",
     _check_the_helper_gates_once_per_session_before_the_fetch),
    ("the gate key is set after the fetch starts",
     "        keyStatisticsRefetchSession = session\n        let stampedAt",
     "        let stampedAt",
     _check_the_helper_gates_once_per_session_before_the_fetch,
     ("let phase: Task<Bool, Never> = startOverviewPhase(tickerSymbol)\n",
      "let phase: Task<Bool, Never> = startOverviewPhase(tickerSymbol)\n"
      "        keyStatisticsRefetchSession = session\n")),
    ("the whole load runs instead of the overview phase",
     "let phase: Task<Bool, Never> = startOverviewPhase(tickerSymbol)",
     "loadTickerData(); let phase: Task<Bool, Never> = startOverviewPhase(tickerSymbol)",
     _check_the_helper_gates_once_per_session_before_the_fetch),
    ("the client cache is not dropped",
     "        stockRepository.invalidate(symbol: tickerSymbol)\n        let phase",
     "        let phase",
     _check_the_helper_gates_once_per_session_before_the_fetch),
    ("the poll is left armed behind a push",
     "            if !self.isScreenVisible {\n                self.stopLivePriceUpdates()\n            }\n",
     "",
     _check_the_helper_gates_once_per_session_before_the_fetch),
    ("the screen's visibility is not checked",
     "guard !Task.isCancelled, isScreenVisible, delisting == nil, tickerData != nil else { return }",
     "guard !Task.isCancelled, delisting == nil, tickerData != nil else { return }",
     _check_the_helper_gates_once_per_session_before_the_fetch),
    ("the gate is reset on every pull-to-refresh",
     "        refreshWantsOverview = true\n        loadTickerData()",
     "        refreshWantsOverview = true\n        keyStatisticsRefetchSession = nil\n        loadTickerData()",
     _check_the_gate_is_written_only_by_the_helper),
    ("the regular-session branch widens to the active window",
     "        guard MarketHoursUtil.isRegularSessionOpen(at: now) else {\n",
     "        guard MarketHoursUtil.isMarketActive(at: now) else {\n",
     _check_the_decision_targets_the_session_the_rows_describe),
    ("the trigger does not wait for the caches to clear the open",
     "        guard MarketHoursUtil.isRegularSessionOpen(at: settled) else { return nil }\n",
     "",
     _check_the_decision_targets_the_session_the_rows_describe),
    ("in-session statistics from an earlier day are kept",
     "        guard MarketHoursUtil.lastRegularClose(before: asOf) == close else { return session }\n",
     "",
     _check_the_decision_targets_the_session_the_rows_describe),
    # The pre-collateral rule: nothing fires outside the regular session.
    ("nothing fires outside the regular session",
     _OUTSIDE_BRANCH,
     "        guard MarketHoursUtil.isRegularSessionOpen(at: now) else { return nil }\n",
     _check_the_decision_targets_the_session_the_rows_describe),
    ("outside the session an older stamp is accepted",
     "            guard MarketHoursUtil.numbersSessionDay(at: asOf) == session else { return session }\n",
     "",
     _check_the_decision_targets_the_session_the_rows_describe),
    ("outside the session the stamp is judged by its last close",
     "guard MarketHoursUtil.numbersSessionDay(at: asOf) == session else { return session }",
     "guard MarketHoursUtil.lastRegularClose(before: asOf) == session else { return session }",
     _check_the_decision_targets_the_session_the_rows_describe),
    # The old key: the after-hours re-fetch of one day and the in-session one of the next shared it.
    ("the key is the last close",
     "        let session: Date = MarketHoursUtil.numbersSessionDay(at: now)\n",
     "        let session: Date = MarketHoursUtil.lastRegularClose(before: now)\n",
     _check_the_decision_targets_the_session_the_rows_describe),
    ("the close is handed back as the key",
     "        guard MarketHoursUtil.lastRegularClose(before: asOf) == close else { return session }\n",
     "        guard MarketHoursUtil.lastRegularClose(before: asOf) == close else { return close }\n",
     _check_the_decision_targets_the_session_the_rows_describe),
]


@pytest.mark.parametrize("mutation", _MUTANTS, ids=[m[0] for m in _MUTANTS])
def test_each_guard_fails_on_its_mutant(mutation):
    name, old, new, check, *more = mutation
    original = _raw(_VM_PATH)
    mutant = original
    for anchor, replacement in [(old, new), *more]:
        assert mutant.count(anchor) == 1, f"mutant {name!r} no longer applies — the anchor moved"
        mutant = mutant.replace(anchor, replacement)
    assert mutant != original
    with pytest.raises(AssertionError):
        check(mutant)


# ── the decision rule, MODELLED against outlier clocks ──────────────────────

_ET = ZoneInfo("America/New_York")


def _swift_date_set(name: str) -> frozenset[str]:
    src = _strip_comments(_raw(_MARKET_HOURS))
    m = re.search(rf"static let {name}: Set<String> = \[(.*?)\]", src, flags=re.DOTALL)
    assert m, f"MarketHoursUtil.{name} moved — the model cannot read the calendar"
    days = frozenset(re.findall(r'"(\d{4}-\d{2}-\d{2})"', m.group(1)))
    assert days, f"MarketHoursUtil.{name} parsed empty"
    return days


_HOLIDAYS = _swift_date_set("holidays")
_EARLY_CLOSES = _swift_date_set("earlyCloses")


def _swift_seconds(name: str) -> int:
    m = re.search(rf"static let {name}: TimeInterval = (\d+)", _strip_comments(_raw(_VM_PATH)))
    assert m, f"{name} moved"
    return int(m.group(1))


_SLACK_CACHED = _swift_seconds("headerReadSlackCachedSeconds")


def test_the_model_reads_the_swift_constants_and_calendar():
    assert _SLACK_CACHED == 240
    assert "2026-12-24" in _EARLY_CLOSES and "2026-12-25" in _HOLIDAYS
    # isRegularSessionOpen(at:) is `.open` from liveSessionStatus: 09:30 up to 16:00, inside the
    # active window (which a half-day ends at 13:00).
    ext = _flat(_block(_strip_comments(_raw(_EXTENDED_HOURS_MODELS)),
                       "static func isRegularSessionOpen(at now: Date = Date()) -> Bool {"))
    assert "if case .open? = liveSessionStatus(at: now) { return true }" in ext
    hours = _strip_comments(_raw(_MARKET_HOURS))
    live = _flat(_block(hours, "static func liveSessionStatus(at now: Date = Date()) -> MarketStatus? {"))
    _ordered(live, ["guard isMarketActive(at: now) else { return nil }",
                    "if minuteOfDay < 9 * 60 + 30 { return .preMarket }",
                    "if minuteOfDay < 16 * 60 { return .open }"])
    active = _flat(_block(hours, "static func isMarketActive(at now: Date = Date()) -> Bool {"))
    _ordered(active, ["if weekday == 1 || weekday == 7 {",
                      "if holidays.contains(key) { return false }",
                      "if earlyCloses.contains(key) && minuteOfDay >= 13 * 60 { return false }",
                      "return (240..<1200).contains(minuteOfDay)"])
    # numbersSessionDay(at:): a trading day from 09:30 is that day, anything else the trading day
    # before (the model below, `_numbers_session_day`).
    assert "nonisolated static let regularOpenMinuteOfDay: Int = 9 * 60 + 30" in _flat(hours)
    numbers = _flat(_block(hours, _NUMBERS_SESSION_DAY))
    _ordered(numbers, [
        "let minuteOfDay: Int = (parts.hour ?? 0) * 60 + (parts.minute ?? 0)",
        "let day: Date = calendar.startOfDay(for: instant)",
        "if minuteOfDay >= regularOpenMinuteOfDay && isTradingDay(day, calendar: calendar) { return day }",
        "return previousTradingDay(before: day, calendar: calendar)",
    ])
    # The poll's own patch guard, which `_patch_allowed` models.
    patch = _flat(_block(_strip_comments(_raw(_VM_PATH)), _PATCH))
    _ordered(patch, [
        "guard finitePositive(price) != nil, let asOf = statisticsAsOf else { return nil }",
        "guard MarketHoursUtil.isRegularSessionOpen(at: now) else { return nil }",
        "guard MarketHoursUtil.isRegularSessionOpen(at: asOf) else { return nil }",
        "let sessionNow: Date = MarketHoursUtil.lastRegularClose(before: now)",
        "let sessionOfStatistics: Date = MarketHoursUtil.lastRegularClose(before: asOf)",
        "guard sessionNow == sessionOfStatistics else { return nil }",
    ])


def _et(y, mo, d, h=0, mi=0, s=0) -> datetime:
    return datetime(y, mo, d, h, mi, s, tzinfo=_ET)


def _is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in _HOLIDAYS


def _previous_trading_day(d: date) -> date:
    for _ in range(10):
        d -= timedelta(days=1)
        if _is_trading_day(d):
            break
    return d


def _close_minute(d: date) -> int:
    return 13 * 60 if d.isoformat() in _EARLY_CLOSES else 16 * 60


@lru_cache(maxsize=None)
def _last_regular_close(instant: datetime) -> datetime:
    """MarketHoursUtil.lastRegularClose(before:)."""
    local = instant.astimezone(_ET)
    minute = local.hour * 60 + local.minute
    day = local.date()
    if not _is_trading_day(day) or minute < _close_minute(day):
        day = _previous_trading_day(day)
    close = _close_minute(day)
    return _et(day.year, day.month, day.day, close // 60, close % 60)


@lru_cache(maxsize=None)
def _regular_open(instant: datetime) -> bool:
    """MarketHoursUtil.isRegularSessionOpen(at:)."""
    local = instant.astimezone(_ET)
    if not _is_trading_day(local.date()):
        return False
    minute = local.hour * 60 + local.minute
    if local.date().isoformat() in _EARLY_CLOSES and minute >= 13 * 60:
        return False
    return 9 * 60 + 30 <= minute < 16 * 60


def _market_active(instant: datetime) -> bool:
    """MarketHoursUtil.isMarketActive(at:) — the poll loop's 15 s / 60 s switch."""
    local = instant.astimezone(_ET)
    if not _is_trading_day(local.date()):
        return False
    minute = local.hour * 60 + local.minute
    if local.date().isoformat() in _EARLY_CLOSES and minute >= 13 * 60:
        return False
    return 240 <= minute < 1200


@lru_cache(maxsize=None)
def _numbers_session_day(instant: datetime) -> date:
    """MarketHoursUtil.numbersSessionDay(at:) (its ET midnight, as a date)."""
    local = instant.astimezone(_ET)
    minute = local.hour * 60 + local.minute
    if minute >= 9 * 60 + 30 and _is_trading_day(local.date()):
        return local.date()
    return _previous_trading_day(local.date())


def _due(stats_as_of: Optional[datetime], now: datetime) -> Optional[date]:
    """sessionKeyStatisticsRefetchDue(statisticsAsOf:now:)."""
    session = _numbers_session_day(now)
    if not _regular_open(now):
        if stats_as_of is None:
            return session
        if _numbers_session_day(stats_as_of) != session:
            return session
        return None
    settled = now - timedelta(seconds=_SLACK_CACHED)
    if not _regular_open(settled):
        return None
    close = _last_regular_close(now)
    if _last_regular_close(settled) != close:
        return None
    if stats_as_of is None:
        return session
    if not _regular_open(stats_as_of):
        return session
    if _last_regular_close(stats_as_of) != close:
        return session
    return None


def _patch_allowed(stats_as_of: Optional[datetime], now: datetime) -> bool:
    """The session guards of patchingSessionKeyStatistics (the poll's own patch)."""
    if stats_as_of is None:
        return False
    return (_regular_open(now) and _regular_open(stats_as_of)
            and _last_regular_close(now) == _last_regular_close(stats_as_of))


def _stamp(requested_at: datetime, fetched_at: datetime) -> datetime:
    """noteLiveOverviewApplied: min(requestedAt, fetchedAt) - headerReadSlackCachedSeconds."""
    return min(requested_at, fetched_at) - timedelta(seconds=_SLACK_CACHED)


_MON = date(2026, 12, 21)
_TUE = date(2026, 12, 22)
_FRI = date(2026, 12, 18)
_HALF_DAY = date(2026, 12, 24)


@pytest.mark.parametrize("stats_as_of, now, expected", [
    # The finding: a 09:25 pre-market load, Key Statistics = Monday's session.
    (_stamp(_et(2026, 12, 22, 9, 25), _et(2026, 12, 22, 9, 25, 3)), _et(2026, 12, 22, 9, 33, 59), None),
    (_stamp(_et(2026, 12, 22, 9, 25), _et(2026, 12, 22, 9, 25, 3)), _et(2026, 12, 22, 9, 34), _TUE),
    (_stamp(_et(2026, 12, 22, 9, 25), _et(2026, 12, 22, 9, 25, 3)), _et(2026, 12, 22, 15, 59, 59), _TUE),
    # ... and still pre-market: Monday's figures ARE the rows' session until 09:30.
    (_stamp(_et(2026, 12, 22, 9, 25), _et(2026, 12, 22, 9, 25, 3)), _et(2026, 12, 22, 9, 29, 59), None),
    # A 09:31 load (stamped 09:27: possibly a pre-open cached answer) is re-read too.
    (_stamp(_et(2026, 12, 22, 9, 31), _et(2026, 12, 22, 9, 31, 2)), _et(2026, 12, 22, 9, 34), _TUE),
    # A load from 09:34 on is stamped inside the session: nothing to do, in the session or after it.
    (_stamp(_et(2026, 12, 22, 9, 34), _et(2026, 12, 22, 9, 34, 5)), _et(2026, 12, 22, 11), None),
    (_stamp(_et(2026, 12, 22, 9, 34), _et(2026, 12, 22, 9, 34, 5)), _et(2026, 12, 22, 16, 0), None),
    (_stamp(_et(2026, 12, 22, 9, 34), _et(2026, 12, 22, 9, 34, 5)), _et(2026, 12, 23, 9, 29, 59), None),
    (_et(2026, 12, 22, 9, 30), _et(2026, 12, 22, 9, 34), None),                  # the boundary stamp
    (_et(2026, 12, 22, 9, 29, 59), _et(2026, 12, 22, 9, 34), _TUE),              # one second short
    # Statistics from an earlier day — in-session, after hours, or the evening before.
    (_et(2026, 12, 21, 14), _et(2026, 12, 22, 10), _TUE),
    (_et(2026, 12, 21, 16, 56), _et(2026, 12, 22, 10), _TUE),
    (_et(2026, 12, 21, 20, 30), _et(2026, 12, 22, 9, 40), _TUE),
    # Monday after a weekend: Friday's statistics.
    (_et(2026, 12, 18, 15), _et(2026, 12, 21, 9, 40), _MON),
    # Never stamped (no live overview or fallback yet): re-read once the session settles, and at
    # once outside it (no cache can hold an answer for another session there).
    (None, _et(2026, 12, 22, 10), _TUE),
    (None, _et(2026, 12, 22, 9, 32), None),
    (None, _et(2026, 12, 22, 17), _TUE),
    (None, _et(2026, 12, 22, 9, 0), _MON),
    # THE COLLATERAL: outside the regular session, statistics from an older session than the rows
    # describe now — pre-market load brought back after the bell, after hours, overnight.
    (_stamp(_et(2026, 12, 22, 9, 0), _et(2026, 12, 22, 9, 0, 2)), _et(2026, 12, 22, 16, 0), _TUE),
    (_stamp(_et(2026, 12, 22, 9, 0), _et(2026, 12, 22, 9, 0, 2)), _et(2026, 12, 22, 17, 30), _TUE),
    (_stamp(_et(2026, 12, 22, 9, 0), _et(2026, 12, 22, 9, 0, 2)), _et(2026, 12, 22, 23, 0), _TUE),
    (_et(2026, 12, 21, 14), _et(2026, 12, 22, 16, 0), _TUE),
    (_et(2026, 12, 21, 14), _et(2026, 12, 22, 17, 30), _TUE),
    (_et(2026, 12, 21, 14), _et(2026, 12, 23, 2, 0), _TUE),
    # An evening load brought back the next pre-market is still the rows' session ...
    (_et(2026, 12, 21, 20, 30), _et(2026, 12, 22, 8, 0), None),
    # ... and after that next session's close it is not.
    (_et(2026, 12, 21, 20, 30), _et(2026, 12, 22, 16, 30), _TUE),
    # A pre-market load two days stale (Monday's rows, now Wednesday pre-market: Tuesday's).
    (_et(2026, 12, 22, 8, 0), _et(2026, 12, 23, 8, 0), _TUE),
    # The weekend: Friday's rows are current, Thursday's (a Friday pre-market load) are not.
    (_et(2026, 12, 18, 14), _et(2026, 12, 19, 11), None),
    (_et(2026, 12, 18, 8, 0), _et(2026, 12, 19, 11), _FRI),
    (_et(2026, 12, 18, 8, 0), _et(2026, 12, 21, 8, 0), _FRI),
    (_et(2026, 12, 18, 20, 0), _et(2026, 12, 21, 8, 0), None),
    # A holiday describes the trading day before it.
    (_et(2026, 12, 24, 11), _et(2026, 12, 25, 11), None),
    (_et(2026, 12, 23, 14), _et(2026, 12, 25, 11), _HALF_DAY),
    # The half-day afternoon (no session from 13:00) describes the half-day.
    (_et(2026, 12, 23, 14), _et(2026, 12, 24, 13, 0, 1), _HALF_DAY),
    (_et(2026, 12, 24, 10), _et(2026, 12, 24, 13, 0, 1), None),
    # The half-day morning still counts as a session.
    (_et(2026, 12, 23, 14), _et(2026, 12, 24, 12), _HALF_DAY),
    (_et(2026, 12, 24, 9, 40), _et(2026, 12, 24, 12, 59), None),
    # No spurious re-fetch at the bell for a screen loaded during the session.
    (_et(2026, 12, 22, 9, 56), _et(2026, 12, 22, 16, 0), None),
    (_et(2026, 12, 22, 15, 59), _et(2026, 12, 22, 20, 0), None),
    # A stamp in the future (a moved device clock): inside this session = nothing to do; a later
    # day's stamp is another session, re-read once — in the session and outside it.
    (_et(2026, 12, 22, 14), _et(2026, 12, 22, 10), None),
    (_et(2026, 12, 23, 10), _et(2026, 12, 22, 10), _TUE),
    (_et(2026, 12, 22, 19), _et(2026, 12, 22, 17), None),
    (_et(2026, 12, 23, 10), _et(2026, 12, 22, 17), _TUE),
])
def test_the_decision_on_outlier_clocks(stats_as_of, now, expected):
    assert _due(stats_as_of, now) == expected


def _session_minutes(day: date, step_seconds: int = 60):
    start = _et(day.year, day.month, day.day, 4)
    for i in range(0, 16 * 3600 // step_seconds):
        yield start + timedelta(seconds=i * step_seconds)


def _whole_day(day: date, step_seconds: int = 60):
    start = _et(day.year, day.month, day.day)
    for i in range(0, 24 * 3600 // step_seconds):
        yield start + timedelta(seconds=i * step_seconds)


@pytest.mark.parametrize("day", [date(2026, 12, 22), date(2026, 12, 24), date(2026, 12, 21)])
def test_a_due_refetch_always_yields_statistics_the_poll_can_patch(day):
    """Inside the regular session the two rules agree at every minute of a day: a re-fetch started
    when `_due` fires is stamped inside the session (so the poll's patch takes over and `_due` goes
    quiet), and a stamp the patch already accepts is never re-fetched."""
    stamps = [None, _et(day.year, day.month, day.day, 9, 0), _et(day.year, day.month, day.day, 9, 29, 59),
              _et(day.year, day.month, day.day, 9, 31), _et(day.year, day.month, day.day, 11),
              _et(2026, 12, 18, 15), _et(2026, 12, 21, 20, 30)]
    fired = 0
    for now in _session_minutes(day):
        if not _regular_open(now):
            continue
        for stamp in stamps:
            session = _due(stamp, now)
            if _patch_allowed(stamp, now):
                assert session is None, (stamp, now)
            if session is None:
                continue
            fired += 1
            # The re-fetch starts at `now` (its request a moment later) and answers 2 s on.
            restamped = _stamp(now, now + timedelta(seconds=2))
            assert _patch_allowed(restamped, now), (stamp, now)
            assert _due(restamped, now) is None, (stamp, now)
            # A slow (15 s cold) answer is stamped from its request: still this session's.
            assert _stamp(now, now + timedelta(seconds=15)) == restamped
            assert _numbers_session_day(restamped) == session == now.astimezone(_ET).date()
    assert fired > 0, "the model never fired — vacuous"


@pytest.mark.parametrize("day", [date(2026, 12, 22), date(2026, 12, 24), date(2026, 12, 25),
                                 date(2026, 12, 19), date(2026, 12, 21)])
def test_outside_the_session_a_refetch_goes_quiet_until_the_next_open(day):
    """Outside the regular session the rows' session does not move before the next open: a
    re-fetch's own stamp (240 s before its request) always falls in it, so the trigger goes quiet
    at once and stays quiet up to the next open — never a re-fetch a tick."""
    stamps = [None, _et(2026, 12, 17, 15), _et(2026, 12, 18, 8), _et(2026, 12, 21, 20, 30),
              _et(2026, 12, 22, 9, 0), _et(2026, 12, 23, 14)]
    fired = 0
    for now in _whole_day(day, step_seconds=300):
        if _regular_open(now):
            continue
        for stamp in stamps:
            if stamp is not None and stamp > now:
                continue
            session = _due(stamp, now)
            if session is None:
                continue
            fired += 1
            restamped = _stamp(now, now + timedelta(seconds=2))
            assert _numbers_session_day(restamped) == session, (stamp, now)
            assert _due(restamped, now) is None, (stamp, now)
            later = now
            while not _regular_open(later) and later < now + timedelta(days=4):
                assert _due(restamped, later) is None, (stamp, now, later)
                later += timedelta(minutes=7)
    assert fired > 0, "the model never fired — vacuous"


def test_nothing_fires_before_the_caches_can_hold_a_post_open_answer():
    """Before 09:34 a fetch could still be answered from a cache filled before 09:30 (120 s client +
    120 s server, `headerReadSlackCachedSeconds`): firing then would spend the session's one
    re-fetch on the old figures."""
    for second in range(0, _SLACK_CACHED):
        now = _et(2026, 12, 22, 9, 30) + timedelta(seconds=second)
        assert _due(None, now) is None, now
        assert _due(_et(2026, 12, 21, 14), now) is None, now
    assert _due(None, _et(2026, 12, 22, 9, 30) + timedelta(seconds=_SLACK_CACHED)) == _TUE


# ── the rule against the BACKEND's own session (ohl_target_session) ──────────


def _sweep_instants(first: date, last: date, step_minutes: int) -> list[datetime]:
    out: list[datetime] = []
    day = first
    while day <= last:
        start = _et(day.year, day.month, day.day)
        out.extend(start + timedelta(minutes=m) for m in range(0, 24 * 60, step_minutes))
        # Every boundary, to the second: the night, pre-market, the open (+ the settle), a
        # half-day bell, the close, the end of after hours.
        for h, mi, s in [(0, 0, 0), (3, 59, 59), (4, 0, 0), (9, 25, 59), (9, 29, 59), (9, 30, 0),
                         (9, 33, 59), (9, 34, 0), (12, 59, 59), (13, 0, 0), (15, 59, 59), (16, 0, 0),
                         (16, 3, 59), (19, 59, 59), (20, 0, 0), (23, 59, 59)]:
            out.append(_et(day.year, day.month, day.day, h, mi, s))
        day += timedelta(days=1)
    return sorted(set(out))


def test_the_rule_is_exactly_a_session_mismatch_with_the_backend(monkeypatch):
    """For every (stamp, now) over two weeks — a weekend, the 12-24 half-day, the 12-25 holiday —
    the decision equals: "the session the backend's rows described at the stamp is not the one they
    describe now" (`stock_overview_service.ohl_target_session`, the real function, on a frozen
    clock), except during the settle wait after the open. So stale figures are ALWAYS re-read
    (outside the wait), current ones NEVER are, and the key is the backend's target session."""
    from app.services import stock_overview_service as sos
    from app.utils import market_hours as mh

    clock: dict[str, Optional[datetime]] = {"now": None}
    monkeypatch.setattr(sos, "session_phase", lambda now=None: mh.session_phase(clock["now"]))
    monkeypatch.setattr(sos, "session_trading_date", lambda now=None: mh.session_trading_date(clock["now"]))

    def backend_target(instant: datetime) -> date:
        clock["now"] = instant
        return sos.ohl_target_session()

    nows = _sweep_instants(date(2026, 12, 17), date(2026, 12, 29), step_minutes=29)
    stamps = _sweep_instants(date(2026, 12, 15), date(2026, 12, 29), step_minutes=37)
    target = {t: backend_target(t) for t in set(nows) | set(stamps)}
    # The Swift copy of the backend's target (`numbersSessionDay`) agrees at every instant.
    for t, d in target.items():
        assert _numbers_session_day(t) == d, t

    def settling(now: datetime) -> bool:
        if not _regular_open(now):
            return False
        settled = now - timedelta(seconds=_SLACK_CACHED)
        return not _regular_open(settled) or _last_regular_close(settled) != _last_regular_close(now)

    checked = fired = 0
    for now in nows:
        wait = settling(now)
        assert _due(None, now) == (None if wait else target[now]), now
        for stamp in stamps:
            if stamp > now:
                break
            checked += 1
            stale = target[stamp] != target[now]
            expected = target[now] if stale and not wait else None
            assert _due(stamp, now) == expected, (stamp, now)
            fired += expected is not None
    assert checked > 100_000 and fired > 10_000, (checked, fired)


# ── the once-per-session gate, MODELLED over a poll loop ─────────────────────


class _Screen:
    """refetchSessionKeyStatisticsIfNeeded + the poll loop (15 s inside the active window, 60 s
    outside it), with the overview's outcome chosen."""

    def __init__(self, *, stats_as_of, outcome: str, visible: bool = True):
        self.stats_as_of = stats_as_of
        self.outcome = outcome            # "ok" | "fail"
        self.visible = visible
        self.gate: Optional[date] = None
        self.in_flight_until: Optional[datetime] = None
        self.refetches: list[datetime] = []
        self.keys: list[date] = []

    def tick(self, now: datetime) -> None:
        if self.in_flight_until is not None and now >= self.in_flight_until:
            if self.outcome == "ok":
                started = self.refetches[-1]
                self.stats_as_of = _stamp(started, now)
            self.in_flight_until = None
        if not self.visible:
            return
        session = _due(self.stats_as_of, now)
        if session is None or self.gate == session or self.in_flight_until is not None:
            return
        self.gate = session                # spent BEFORE the fetch starts
        self.refetches.append(now)
        self.keys.append(session)
        self.in_flight_until = now + timedelta(seconds=4)

    def run_day(self, day: date) -> None:
        for now in _session_minutes(day, step_seconds=15):
            self.tick(now)

    def run_span(self, start: datetime, end: datetime) -> None:
        """The loop while the app is in front: 15 s ticks in the active window, 60 s outside."""
        now = start
        while now < end:
            self.tick(now)
            now += timedelta(seconds=15 if _market_active(now) else 60)


@pytest.mark.parametrize("outcome", ["ok", "fail"])
def test_one_refetch_per_session_whatever_its_outcome(outcome):
    screen = _Screen(stats_as_of=_stamp(_et(2026, 12, 22, 9, 25), _et(2026, 12, 22, 9, 25, 2)), outcome=outcome)
    screen.run_day(date(2026, 12, 22))
    assert screen.refetches == [_et(2026, 12, 22, 9, 34)], screen.refetches
    if outcome == "ok":
        assert _patch_allowed(screen.stats_as_of, _et(2026, 12, 22, 12))
    else:
        # A failed re-fetch is NOT re-sent every 15 s (nor after the bell): the figures wait for
        # the next load.
        assert not _patch_allowed(screen.stats_as_of, _et(2026, 12, 22, 12))


def test_the_next_session_gets_its_own_refetch():
    screen = _Screen(stats_as_of=_stamp(_et(2026, 12, 22, 9, 25), _et(2026, 12, 22, 9, 25, 2)), outcome="fail")
    screen.run_day(date(2026, 12, 22))
    screen.run_day(date(2026, 12, 23))
    assert screen.refetches == [_et(2026, 12, 22, 9, 34), _et(2026, 12, 23, 9, 34)]


def test_a_phase_already_in_flight_does_not_spend_the_session():
    screen = _Screen(stats_as_of=_stamp(_et(2026, 12, 22, 9, 25), _et(2026, 12, 22, 9, 25, 2)), outcome="fail")
    # A re-appear's overview phase is in flight across 09:34: the slot waits for a later tick.
    screen.in_flight_until = _et(2026, 12, 22, 9, 34, 20)
    screen.refetches.append(_et(2026, 12, 22, 9, 33, 50))   # that phase (fails: stamp unchanged)
    screen.run_day(date(2026, 12, 22))
    assert screen.refetches[1:] == [_et(2026, 12, 22, 9, 34, 30)], screen.refetches


def test_a_hidden_screen_never_refetches():
    screen = _Screen(stats_as_of=None, outcome="ok", visible=False)
    screen.run_day(date(2026, 12, 22))
    screen.run_span(_et(2026, 12, 22, 20), _et(2026, 12, 24))
    assert screen.refetches == []


# ── the collateral, MODELLED: screens brought back outside the regular session ─


@pytest.mark.parametrize("outcome", ["ok", "fail"])
def test_a_pre_market_load_brought_back_after_the_bell_is_re_read_once(outcome):
    """Loaded 09:00 (Monday's rows), the app in the background all session, brought back at 17:00:
    ONE re-fetch at once (the rows describe Tuesday now). Left open overnight, Wednesday's session
    gets its own — the after-hours key (Tuesday) never blocks it."""
    screen = _Screen(stats_as_of=_stamp(_et(2026, 12, 22, 9, 0), _et(2026, 12, 22, 9, 0, 2)), outcome=outcome)
    screen.run_span(_et(2026, 12, 22, 9, 0, 5), _et(2026, 12, 22, 9, 5))     # then backgrounded
    assert screen.refetches == []
    screen.run_span(_et(2026, 12, 22, 17, 0), _et(2026, 12, 23, 12, 0))
    assert screen.refetches == [_et(2026, 12, 22, 17, 0), _et(2026, 12, 23, 9, 34)], screen.refetches
    assert screen.keys == [date(2026, 12, 22), date(2026, 12, 23)]
    if outcome == "ok":
        assert _numbers_session_day(screen.stats_as_of) == date(2026, 12, 23)


@pytest.mark.parametrize("outcome", ["ok", "fail"])
def test_an_evening_load_brought_back_after_the_next_close(outcome):
    screen = _Screen(stats_as_of=_stamp(_et(2026, 12, 21, 20, 30), _et(2026, 12, 21, 20, 30, 2)), outcome=outcome)
    # Brought back the next pre-market: Monday's rows are still the rows' session.
    screen.run_span(_et(2026, 12, 22, 8, 0), _et(2026, 12, 22, 8, 30))
    assert screen.refetches == []
    # Brought back after Tuesday's close: re-read once, then quiet all evening and night.
    screen.run_span(_et(2026, 12, 22, 16, 30), _et(2026, 12, 23, 9, 30))
    assert screen.refetches == [_et(2026, 12, 22, 16, 30)], screen.refetches


@pytest.mark.parametrize("outcome", ["ok", "fail"])
def test_a_friday_pre_market_load_brought_back_on_the_weekend(outcome):
    """Friday 08:00 load (Thursday's rows), backgrounded, brought back Saturday: the 60 s tick
    outside the active window re-reads once; the rest of the weekend and Monday's pre-market stay
    quiet whatever the outcome; Monday's session gets its own."""
    screen = _Screen(stats_as_of=_stamp(_et(2026, 12, 18, 8, 0), _et(2026, 12, 18, 8, 0, 2)), outcome=outcome)
    screen.run_span(_et(2026, 12, 19, 11, 0), _et(2026, 12, 21, 12, 0))
    assert screen.refetches == [_et(2026, 12, 19, 11, 0), _et(2026, 12, 21, 9, 34)], screen.refetches
    assert screen.keys == [_FRI, _MON]


def test_a_half_day_afternoon_and_the_holiday_after_it():
    screen = _Screen(stats_as_of=_stamp(_et(2026, 12, 23, 14), _et(2026, 12, 23, 14, 0, 2)), outcome="ok")
    screen.run_span(_et(2026, 12, 24, 13, 30), _et(2026, 12, 26, 12, 0))
    assert screen.refetches == [_et(2026, 12, 24, 13, 30)], screen.refetches
    assert screen.keys == [_HALF_DAY]
