"""The real 1-minute read (2026-12-22, owner: "Add the 1-min read").

A 1-minute chart used to be answered with the shared 5-minute extended-hours bars, so the
app hid the tail and the night on 1 min (mixing two bar sizes broke its indicators). The
detail screens now get a 1-minute read of their own, and the answer says its bar size
(``bar_interval``).

FMP's 1-minute habit, measured live 2026-12-22 (NVDA, SPY; 8 calls): a request answers its
newest THREE calendar days only, ``[to − 2, to]``, weekends counted, while one past day asked
alone comes back whole. So a Monday-morning request ending today held no Friday: no last
regular bar, no print, no tail, and the regular 1D 1-minute chart was "No chart data" from
Sunday evening to the open. Every fake below obeys that cap (`_CapFMP`), so a reader that
goes back to one long request fails here.

Hermetic: no network, no Supabase.
"""

from __future__ import annotations

import asyncio
import logging
import random
from types import SimpleNamespace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pytest

from app.integrations.fmp import FMPUnavailableException
from app.schemas.extended_hours import ExtendedHoursResponse
from app.services import chart_helper as CH
from app.services import extended_hours_service as ehs
from app.services import price_history_service as PH
from app.services.extended_hours_service import ExtendedHoursService
from app.utils.market_hours import ET, is_trading_day, previous_trading_day


# ── the fake FMP ─────────────────────────────────────────────────────────────

#: Calendar days back from ``to`` that FMP answers per request (`FMP_INTRADAY_SPAN_DAYS`).
_CAP = {"1min": 2, "5min": 7}


def _stamp(day: date, minute: int) -> str:
    return f"{day.isoformat()} {minute // 60:02d}:{minute % 60:02d}:00"


def _row(stamp: str, close: float) -> Dict[str, Any]:
    return {"date": stamp, "open": close, "high": close + 0.05, "low": close - 0.05,
            "close": close, "volume": 100}


def _day_rows(day: date, base: float, *, night_for: Optional[date] = None) -> List[Dict[str, Any]]:
    """One calendar day of 1-minute bars: 04:00-20:00 on a trading day (a half-day's
    regular session ends 13:00 and its after-hours 17:00), plus the night session's own
    minutes on this calendar day when ``night_for`` names the night it belongs to."""
    rows: List[Dict[str, Any]] = []
    if is_trading_day(day):
        early = (day.year, day.month, day.day) in CH.US_MARKET_EARLY_CLOSES
        end = 17 * 60 if early else 20 * 60
        for m in range(4 * 60, end):
            rows.append(_row(_stamp(day, m), base + m / 10_000))
    if night_for is not None:
        if night_for == day:                      # the night's morning half: 00:00-03:59
            minutes = range(0, 4 * 60)
        else:                                     # its evening half: 21:00-23:59
            minutes = range(21 * 60, 24 * 60)
        for m in minutes:
            rows.append(_row(_stamp(day, m), base + 50 + m / 10_000))
    return rows


def _minute(stamp: str) -> int:
    return int(stamp[11:13]) * 60 + int(stamp[14:16])


_ERROR_BODY = object()


def _bucket_start(stamp: str) -> str:
    m = _minute(stamp)
    return _stamp(date.fromisoformat(stamp[:10]), m - m % 5)


def _fold_five(minutes: List[Dict[str, Any]], cutoff: str, mode: str) -> List[Dict[str, Any]]:
    """5-minute bars from visible-or-not 1-minute rows: "finished" serves a bucket once it
    has ended (its close is the bucket's last trade); "forming" serves it from its first
    printed minute (its close is the latest printed trade)."""
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for r in sorted(minutes, key=lambda r: r["date"]):
        buckets.setdefault(_bucket_start(r["date"]), []).append(r)
    out = []
    for start, rows in buckets.items():
        end = datetime.fromisoformat(start) + timedelta(minutes=5)
        if mode == "finished":
            if _stamp(end.date(), end.hour * 60 + end.minute) > cutoff:
                continue
        else:
            rows = [r for r in rows if r["date"] <= cutoff]
            if not rows:
                continue
        out.append({"date": start, "open": rows[0]["open"], "close": rows[-1]["close"],
                    "high": max(r["high"] for r in rows), "low": min(r["low"] for r in rows),
                    "volume": sum(r["volume"] for r in rows)})
    return out


class _CapFMP:
    """`get_intraday_prices` as FMP answers it: the cap above, the session filter
    (regular / ``extended`` 04:00-20:00 / ``all_sessions``), newest first, and nothing
    after ``now`` (the bars that have printed).

    ``five`` is how a 5-minute bar is made: "start" (the default, most tests) serves the
    bucket's first minute from that minute; "finished" / "forming" fold the bucket for real
    (`_fold_five`): FMP's habit is unmeasured, and the print ranking must hold under both.
    ``lag_minutes`` may differ per bar size ({"1min": a, "5min": b}): also unmeasured. A
    request answers from the moment it was asked, however long it then waits (``gate`` for
    every request, ``gates`` per bar size)."""

    def __init__(self, rows: List[Dict[str, Any]], now: datetime, *,
                 fail: Optional[Dict[str, Exception]] = None, gate: Optional[asyncio.Event] = None,
                 lag_minutes: Any = 0, five: str = "start",
                 gates: Optional[Dict[str, asyncio.Event]] = None):
        self.rows = rows
        self.five = five
        lags = lag_minutes if isinstance(lag_minutes, dict) else {"1min": lag_minutes,
                                                                  "5min": lag_minutes}
        self.lags = {k: timedelta(minutes=v) for k, v in lags.items()}
        self.gates = gates or {}
        self.set_now(now)
        self.fail = fail or {}
        self.gate = gate
        self.calls: List[Dict[str, Any]] = []
        self.in_flight = 0
        self.max_in_flight = 0

    def set_now(self, now: datetime) -> None:
        """Move the clock; a bar prints ``lag_minutes`` after its stamp (FMP's delay, never
        measured at night)."""
        self.cutoffs = {}
        for interval, lag in self.lags.items():
            seen = (now - lag).astimezone(ET)
            self.cutoffs[interval] = _stamp(seen.date(), seen.hour * 60 + seen.minute)

    async def get_intraday_prices(self, ticker, interval="5min", from_date=None, to_date=None,
                                  extended=False, strict=False, all_sessions=False):
        self.calls.append({"ticker": ticker, "interval": interval, "from_date": from_date,
                           "to_date": to_date, "extended": extended, "strict": strict,
                           "all_sessions": all_sessions})
        cutoff = self.cutoffs[interval]          # what FMP holds when it is asked
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if interval in self.gates:
                await self.gates[interval].wait()
            if self.gate is not None:
                await self.gate.wait()
            else:
                await asyncio.sleep(0)
            if to_date in self.fail:
                if self.fail[to_date] is _ERROR_BODY:
                    # FMP's error body on a 200: `strict` raises, a lenient read sees no list.
                    if strict:
                        raise FMPUnavailableException("error body on a 200")
                    return {"Error Message": "Limit Reach"}
                raise self.fail[to_date]
            to = date.fromisoformat(to_date)
            lo = max(date.fromisoformat(from_date), to - timedelta(days=_CAP[interval]))
            folds = interval == "5min" and self.five != "start"
            step = 5 if interval == "5min" and not folds else 1
            out = []
            for r in self.rows:
                day = date.fromisoformat(r["date"][:10])
                m = _minute(r["date"])
                if not lo <= day <= to or m % step:
                    continue
                if r["date"] > cutoff and not folds:
                    continue
                if all_sessions:
                    pass
                elif extended:
                    if not 4 * 60 <= m < 20 * 60:
                        continue
                elif not 9 * 60 + 30 <= m < (
                    13 * 60 if (day.year, day.month, day.day) in CH.US_MARKET_EARLY_CLOSES
                    else 16 * 60
                ):
                    continue                              # a half-day's bell is 13:00
                out.append(dict(r))
            if folds:
                out = _fold_five(out, cutoff, self.five)
            return sorted(out, key=lambda r: r["date"], reverse=True)
        finally:
            self.in_flight -= 1


def _calendar(first: date, last: date, *, nights: bool = False) -> List[Dict[str, Any]]:
    """1-minute bars for every day in ``[first, last]``; with ``nights``, the night session
    (21:00 the evening before a trading day → 04:00 on it; Sunday evening opens Monday's)."""
    rows: List[Dict[str, Any]] = []
    day = first
    base = 100.0
    while day <= last:
        if is_trading_day(day):
            rows += _day_rows(day, base)
            if nights:
                rows += _day_rows(day, base, night_for=day)[-4 * 60:]
        if nights:
            nxt = day + timedelta(days=1)
            if is_trading_day(nxt) and day.weekday() != 4:   # no Friday-evening night
                rows += [r for r in _day_rows(day, base, night_for=nxt)
                         if _minute(r["date"]) >= 21 * 60]
        base += 1.0
        day += timedelta(days=1)
    rows.sort(key=lambda r: r["date"])
    return rows


def _at(y, mo, d, h, mi) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=ET)


_MON_0530 = _at(2026, 12, 21, 5, 30)     # Monday pre-market, before any regular bar
_SUN_2000 = _at(2026, 12, 20, 20, 0)     # Sunday evening: UTC already says Monday
_MON_0200 = _at(2026, 12, 21, 2, 0)      # Monday's night session, Sunday-evening open
_SUN_2200 = _at(2026, 12, 20, 22, 0)
_WED_1200 = _at(2026, 12, 23, 12, 0)     # mid-session
_TUE_MLK = _at(2027, 1, 19, 8, 0)        # Tuesday pre-market after Martin Luther King Day
_MON_XMAS = _at(2026, 12, 28, 6, 0)      # Monday after the Christmas Eve half-day + Christmas


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(PH, "_service", None)
    # A closed chunk lives until the next 04:00 / 09:30 ET; the real clock may sit on one.
    monkeypatch.setattr(PH, "_seconds_until_session_boundary", lambda now=None: 3600.0)
    ehs._cache.clear()
    ehs._inflight.clear()
    yield
    ehs._cache.clear()
    ehs._inflight.clear()


def _pin(monkeypatch, now: datetime) -> None:
    monkeypatch.setattr(CH, "_now_et", lambda: now.astimezone(ET))


def _days_of(rows: List[Dict[str, Any]]) -> List[str]:
    return sorted({r["date"][:10] for r in rows})


# ── 1. grouping days into requests FMP answers whole ─────────────────────────


@pytest.mark.parametrize("days,expected", [
    ([], []),
    ([date(2026, 12, 21)], [(date(2026, 12, 21), date(2026, 12, 21))]),
    # Friday + Monday are three days apart: never one request (FMP would drop Friday).
    ([date(2026, 12, 18), date(2026, 12, 21)],
     [(date(2026, 12, 21), date(2026, 12, 21)), (date(2026, 12, 18), date(2026, 12, 18))]),
    # Friday + Sunday are exactly two apart: one request is answered whole.
    ([date(2026, 12, 18), date(2026, 12, 20)], [(date(2026, 12, 18), date(2026, 12, 20))]),
    # unsorted, duplicated
    ([date(2026, 12, 23), date(2026, 12, 21), date(2026, 12, 22), date(2026, 12, 23)],
     [(date(2026, 12, 21), date(2026, 12, 23))]),
])
def test_day_groups(days, expected):
    assert CH._intraday_day_groups(days, 2) == expected


def test_day_groups_cover_every_day_once_within_the_span():
    rnd = random.Random(20261222)
    for _ in range(400):
        start = date(2026, 1, 1) + timedelta(days=rnd.randrange(300))
        days = {start + timedelta(days=rnd.randrange(20)) for _ in range(rnd.randrange(1, 9))}
        span = rnd.choice([0, 1, 2, 7])
        groups = CH._intraday_day_groups(list(days), span)
        covered = [d for d in days if any(f <= d <= t for f, t in groups)]
        assert sorted(covered) == sorted(days)
        for f, t in groups:
            assert 0 <= (t - f).days <= span and f in days and t in days
        tos = [t for _f, t in groups]
        assert tos == sorted(tos, reverse=True)
        # no day sits in two requests
        assert all(sum(f <= d <= t for f, t in groups) == 1 for d in days)


# ── 2. the 1D 1-minute chart's sessions ──────────────────────────────────────


@pytest.mark.parametrize("now,expected", [
    (_MON_0530, ["2026-12-17", "2026-12-18", "2026-12-21"]),
    (_SUN_2000, ["2026-12-16", "2026-12-17", "2026-12-18"]),
    (_WED_1200, ["2026-12-21", "2026-12-22", "2026-12-23"]),
    (_TUE_MLK, ["2027-01-14", "2027-01-15", "2027-01-19"]),
    # Christmas Eve is a half-day (210 regular bars < 231): its warm-up is Wednesday whole.
    (_MON_XMAS, ["2026-12-23", "2026-12-24", "2026-12-28"]),
    (_at(2026, 12, 26, 20, 0), ["2026-12-22", "2026-12-23", "2026-12-24"]),
])
def test_one_minute_chart_days(now, expected):
    assert [d.isoformat() for d in CH.one_minute_chart_days(now)] == expected


def test_one_minute_chart_days_over_two_holiday_months():
    """Every hour from Thanksgiving week to past MLK Day: trading days only, oldest first,
    the newest the latest session that has begun, and ≥ 231 warm-up bars (210 + 10%) before
    the OLDER drawable session, whichever of the two the chart draws. The list moves with
    the ET date only, so one cache key serves the whole day."""
    need = 231
    t = _at(2026, 11, 20, 0, 0)
    while t < _at(2027, 1, 26, 0, 0):
        for ext in (False, True):
            days = CH.one_minute_chart_days(t, ext)
            today = t.date()
            assert days == sorted(set(days)) and all(is_trading_day(d) for d in days)
            assert days[-1] == (today if is_trading_day(today) else previous_trading_day(today))
            assert days[-2] == previous_trading_day(days[-1])
            assert sum(CH._session_bars(d, "1min", ext) for d in days[:-2]) >= need
            assert len(days) <= 4
            assert days == CH.one_minute_chart_days(_at(today.year, today.month, today.day, 23, 59), ext)
        t += timedelta(hours=1)


def test_a_naive_clock_is_utc():
    # 2026-12-21 01:00 UTC is Sunday 20:00 ET: Friday is the newest session, not Monday.
    naive = datetime(2026, 12, 21, 1, 0)
    assert CH.one_minute_chart_days(naive)[-1] == date(2026, 12, 18)


# ── 3. the day-by-day reader ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_monday_morning_reads_friday_as_its_own_request(monkeypatch):
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 21)), _MON_0530)
    _pin(monkeypatch, _MON_0530)
    rows = await CH._fetch_intraday_days(
        fmp, "nvda", "1min", [date(2026, 12, 18), date(2026, 12, 21)],
        extended_hours=True, strict=True)
    assert [(c["from_date"], c["to_date"]) for c in fmp.calls] == [
        ("2026-12-21", "2026-12-21"), ("2026-12-18", "2026-12-18")]
    assert all(c["strict"] and c["extended"] and c["interval"] == "1min" for c in fmp.calls)
    assert _days_of(rows) == ["2026-12-18", "2026-12-21"]
    stamps = [r["date"] for r in rows]
    assert stamps == sorted(set(stamps))
    friday = [r for r in rows if r["date"].startswith("2026-12-18")]
    assert len(friday) == 960                                  # 04:00-20:00, every minute
    monday = [r for r in rows if r["date"].startswith("2026-12-21")]
    assert monday[0]["date"] == "2026-12-21 04:00:00" and monday[-1]["date"] == "2026-12-21 05:30:00"


@pytest.mark.asyncio
async def test_finished_days_are_shared_and_today_is_read_fresh(monkeypatch):
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 21)), _MON_0530)
    _pin(monkeypatch, _MON_0530)
    days = [date(2026, 12, 17), date(2026, 12, 18), date(2026, 12, 21)]
    first = await CH._fetch_intraday_days(fmp, "NVDA", "1min", days, extended_hours=True)
    second = await CH._fetch_intraday_days(fmp, "NVDA", "1min", days, extended_hours=True)
    assert first == second
    assert [(c["from_date"], c["to_date"]) for c in fmp.calls] == [
        ("2026-12-21", "2026-12-21"), ("2026-12-17", "2026-12-18"),
        ("2026-12-21", "2026-12-21")]
    # A different session set is a different request, never the extended chunk reused.
    await CH._fetch_intraday_days(fmp, "NVDA", "1min", days, all_sessions=True)
    await CH._fetch_intraday_days(fmp, "NVDA", "1min", days, extended_hours=False)
    assert len(fmp.calls) == 7
    # A caller mutating its rows does not reach the shared chunk.
    first[0]["close"] = -1.0
    third = await CH._fetch_intraday_days(fmp, "NVDA", "1min", days, extended_hours=True)
    assert third[0]["close"] > 0


@pytest.mark.asyncio
async def test_requests_run_together_and_one_failure_fails_the_read(monkeypatch):
    gate = asyncio.Event()
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 21)), _MON_0530,
                  fail={"2026-12-18": FMPUnavailableException("502")}, gate=gate)
    _pin(monkeypatch, _MON_0530)
    task = asyncio.create_task(CH._fetch_intraday_days(
        fmp, "NVDA", "1min", [date(2026, 12, 18), date(2026, 12, 21)], extended_hours=True))
    for _ in range(5):
        await asyncio.sleep(0)
    assert fmp.max_in_flight == 2
    gate.set()
    with pytest.raises(FMPUnavailableException):
        await task
    # Nothing was kept: the next read asks for Friday again.
    fmp.fail.clear()
    rows = await CH._fetch_intraday_days(
        fmp, "NVDA", "1min", [date(2026, 12, 18), date(2026, 12, 21)], extended_hours=True)
    assert _days_of(rows) == ["2026-12-18", "2026-12-21"]
    assert [c["to_date"] for c in fmp.calls].count("2026-12-18") == 2


@pytest.mark.asyncio
async def test_no_day_after_today_and_a_runaway_list_is_capped(monkeypatch, caplog):
    fmp = _CapFMP(_calendar(date(2026, 11, 1), date(2026, 12, 21)), _MON_0530)
    _pin(monkeypatch, _MON_0530)
    await CH._fetch_intraday_days(fmp, "NVDA", "1min",
                                  [date(2026, 12, 21), date(2026, 12, 22), date(2026, 12, 25)])
    assert [c["to_date"] for c in fmp.calls] == ["2026-12-21"]
    fmp.calls.clear()
    weeks = [date(2026, 11, 2) + timedelta(days=7 * i) for i in range(7)]   # 7 lone Mondays
    with caplog.at_level(logging.WARNING, logger=CH.logger.name):
        await CH._fetch_intraday_days(fmp, "NVDA", "1min", weeks)
    assert len(fmp.calls) == CH._MAX_INTRADAY_DAY_REQUESTS
    assert sorted(c["to_date"] for c in fmp.calls) == [d.isoformat() for d in weeks[-4:]]
    assert "day groups requested" in caplog.text
    with pytest.raises(ValueError):
        await CH._fetch_intraday_days(fmp, "NVDA", "4hour", weeks)


@pytest.mark.asyncio
async def test_a_stamp_two_requests_both_hold_is_kept_once(monkeypatch):
    class _Overlap(_CapFMP):
        async def get_intraday_prices(self, ticker, **kw):
            rows = await super().get_intraday_prices(ticker, **kw)
            # FMP slipping the neighbour day's first bar into the answer
            return rows + [_row("2026-12-18 19:59:00", 999.0)] if kw["to_date"] == "2026-12-21" else rows

    fmp = _Overlap(_calendar(date(2026, 12, 14), date(2026, 12, 21)), _MON_0530)
    _pin(monkeypatch, _MON_0530)
    rows = await CH._fetch_intraday_days(
        fmp, "NVDA", "1min", [date(2026, 12, 18), date(2026, 12, 21)], extended_hours=True)
    stamps = [r["date"] for r in rows]
    assert stamps == sorted(set(stamps)) and stamps.count("2026-12-18 19:59:00") == 1


# ── 4. the regular 1D 1-minute chart ─────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("now,drawn,warmup", [
    (_MON_0530, "2026-12-18", "2026-12-17"),
    (_SUN_2000, "2026-12-18", "2026-12-17"),
    (_TUE_MLK, "2027-01-15", "2027-01-14"),
    (_MON_XMAS, "2026-12-24", "2026-12-23"),
])
async def test_the_one_minute_chart_has_bars_before_the_open(monkeypatch, now, drawn, warmup):
    """It answered EMPTY from Sunday 19:00 ET to Monday's open (and after every holiday):
    one request ending on today's UTC date, of which FMP keeps three calendar days."""
    fmp = _CapFMP(_calendar(date(2026, 12, 1), date(2027, 1, 31)), now)
    _pin(monkeypatch, now)
    rows = await CH.fetch_chart_data(fmp, "NVDA", "1D", "1min")
    days = _days_of(rows)
    assert drawn in days and warmup in days
    assert all(9 * 60 + 30 <= _minute(r["date"]) < 16 * 60 for r in rows)
    newest = [r for r in rows if r["date"].startswith(drawn)]
    early = (int(drawn[:4]), int(drawn[5:7]), int(drawn[8:10])) in CH.US_MARKET_EARLY_CLOSES
    assert len(newest) == (210 if early else 390)
    assert len(rows) - len(newest) >= 210                      # MA(200) draws on the first bar
    assert all(c["strict"] for c in fmp.calls)


@pytest.mark.asyncio
async def test_the_one_minute_chart_mid_session_and_extended(monkeypatch):
    fmp = _CapFMP(_calendar(date(2026, 12, 1), date(2026, 12, 31)), _WED_1200)
    _pin(monkeypatch, _WED_1200)
    rows = await CH.fetch_chart_data(fmp, "NVDA", "1D", "1min", extended_hours=True)
    assert _days_of(rows) == ["2026-12-21", "2026-12-22", "2026-12-23"]
    assert rows[-1]["date"] == "2026-12-23 12:00:00"
    assert sum(r["date"].startswith("2026-12-22") for r in rows) == 960
    assert [(c["from_date"], c["to_date"]) for c in fmp.calls] == [
        ("2026-12-23", "2026-12-23"), ("2026-12-21", "2026-12-22")]


@pytest.mark.asyncio
async def test_a_failed_read_of_today_is_an_error_never_yesterday(monkeypatch):
    fmp = _CapFMP(_calendar(date(2026, 12, 1), date(2026, 12, 31)), _WED_1200,
                  fail={"2026-12-23": _ERROR_BODY})
    _pin(monkeypatch, _WED_1200)
    with pytest.raises(FMPUnavailableException):
        await CH.fetch_chart_data(fmp, "NVDA", "1D", "1min")
    # The extended feed's 1-minute read is strict too.
    with pytest.raises(FMPUnavailableException):
        await CH.fetch_extended_bars(fmp, "NVDA", now=_WED_1200, interval="1min")


@pytest.mark.asyncio
async def test_the_five_minute_chart_is_still_one_request(monkeypatch):
    fmp = _CapFMP(_calendar(date(2026, 12, 1), date(2026, 12, 31)), _WED_1200)
    _pin(monkeypatch, _WED_1200)
    await CH.fetch_chart_data(fmp, "NVDA", "1D", "5min")
    assert len(fmp.calls) == 1 and fmp.calls[0]["interval"] == "5min"


# ── 5. the extended-hours reads at 1 minute ──────────────────────────────────


@pytest.mark.asyncio
async def test_extended_bars_at_one_minute_on_a_monday_morning():
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 21)), _MON_0530)
    bars = await CH.fetch_extended_bars(fmp, "NVDA", now=_MON_0530, interval="1min")
    assert [(c["from_date"], c["to_date"], c["extended"], c["strict"]) for c in fmp.calls] == [
        ("2026-12-21", "2026-12-21", True, True), ("2026-12-18", "2026-12-18", True, True)]
    printed = CH.latest_extended_bar(bars)
    assert printed == {"price": bars[-1]["close"], "session": "pre_market",
                       "date": "2026-12-21 05:30:00"}
    tail = CH.after_hours_bars(bars)
    assert tail["session_date"] == "2026-12-18" and len(tail["bars"]) == 240
    # The 5-minute default is untouched: ONE request (`test_tracking_extended_print` pins it).
    fmp.calls.clear()
    await CH.fetch_extended_bars(fmp, "NVDA", now=_MON_0530)
    assert len(fmp.calls) == 1 and fmp.calls[0]["interval"] == "5min"


@pytest.mark.asyncio
@pytest.mark.parametrize("now,requests", [
    # Monday 02:00: the night opened Sunday 21:00; Friday was the last regular session.
    (_MON_0200, [("2026-12-21", "2026-12-21"), ("2026-12-18", "2026-12-20")]),
    # Sunday 22:00: Monday's night is an hour old; its Monday half has not begun.
    (_SUN_2200, [("2026-12-20", "2026-12-20"), ("2026-12-18", "2026-12-18")]),
])
async def test_all_session_bars_at_one_minute(now, requests):
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 22), nights=True), now)
    bars = await CH.fetch_all_session_bars(fmp, "NVDA", now=now, interval="1min")
    assert [(c["from_date"], c["to_date"]) for c in fmp.calls] == requests
    assert all(c["all_sessions"] and c["strict"] for c in fmp.calls)
    others, night = CH.split_night_bars(bars, date(2026, 12, 21), since=date(2026, 12, 18))
    assert night[0]["date"] == "2026-12-20 21:00:00"
    assert night[-1]["date"] == now.strftime("%Y-%m-%d %H:%M:00")
    gaps = {_minute(b["date"]) - _minute(a["date"]) for a, b in zip(night, night[1:])
            if a["date"][:10] == b["date"][:10]}
    assert gaps == {1}
    assert CH.latest_extended_bar(others)["date"] == "2026-12-18 19:59:00"


def _evening_end(bars, evening: date) -> str:
    return [b["date"] for b in bars
            if b["date"][:10] == evening.isoformat() and _minute(b["date"]) >= 21 * 60][-1]


def _asked(calls, day: date) -> int:
    return sum(c["from_date"] <= day.isoformat() <= c["to_date"] for c in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("night,evening", [
    (date(2026, 12, 22), date(2026, 12, 21)),     # Tuesday's night, opened Monday evening
    (date(2026, 12, 21), date(2026, 12, 20)),     # Monday's, opened Sunday evening
])
async def test_a_live_nights_evening_settles_after_midnight(night, evening):
    """Review 2026-12-22: just after midnight the evening a live night opened on became a
    past day and was shared until 04:00, holding only what FMP had printed by then. It is
    read fresh for `_NIGHT_EVENING_SETTLE_MINUTES`, then shared like any finished day (a
    fresh read all night doubled the night's FMP calls: fix review)."""
    assert 10 <= CH._NIGHT_EVENING_SETTLE_MINUTES <= 60
    at = lambda h, m: datetime(night.year, night.month, night.day, h, m, tzinfo=ET)
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 22), nights=True), at(0, 1),
                  lag_minutes=3)
    seen = []
    for clock in (at(0, 1), at(0, 20), at(0, 45), at(1, 30)):
        fmp.set_now(clock)
        before = len(fmp.calls)
        bars = await CH.fetch_all_session_bars(fmp, "NVDA", now=clock, interval="1min")
        seen.append((_evening_end(bars, evening), _asked(fmp.calls[before:], evening)))
    assert seen == [
        (f"{evening} 23:58:00", 1),     # 00:01 less a 3-minute delay
        (f"{evening} 23:59:00", 1),     # still settling: asked again, now whole
        (f"{evening} 23:59:00", 1),     # settled: one shared read...
        (f"{evening} 23:59:00", 0),     # ...then never asked again
    ]


@pytest.mark.asyncio
async def test_a_delay_past_the_window_is_bounded_not_frozen_until_four(monkeypatch):
    """FMP's delay while a night trades has never been measured. Past the settle window the
    evening is shared for `_NIGHT_EVENING_MAX_AGE_SECONDS` at most, never until 04:00, so a
    40-minute delay hides its last minutes for one share life, not 3.5 hours (fix review
    round 3)."""
    assert 300 < CH._NIGHT_EVENING_MAX_AGE_SECONDS <= 1800
    monkeypatch.setattr(CH, "_NIGHT_EVENING_MAX_AGE_SECONDS", 0.05)
    evening = date(2026, 12, 21)
    first, later = _at(2026, 12, 22, 0, 31), _at(2026, 12, 22, 0, 50)
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 22), nights=True), first,
                  lag_minutes=40)
    bars = await CH.fetch_all_session_bars(fmp, "NVDA", now=first, interval="1min")
    assert _evening_end(bars, evening) == "2026-12-21 23:51:00"
    await asyncio.sleep(0.1)
    fmp.set_now(later)
    before = len(fmp.calls)
    bars = await CH.fetch_all_session_bars(fmp, "NVDA", now=later, interval="1min")
    assert _evening_end(bars, evening) == "2026-12-21 23:59:00"
    assert _asked(fmp.calls[before:], evening) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("first,later", [
    (_at(2026, 12, 19, 0, 5), _at(2026, 12, 19, 0, 20)),     # Saturday: no night session
    (_at(2026, 12, 25, 0, 5), _at(2026, 12, 25, 0, 20)),     # Christmas: none either
])
async def test_no_live_night_means_nothing_is_settling(first, later):
    """Just after midnight with no night trading, yesterday is a finished day: shared."""
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 25), nights=True), first)
    await CH.fetch_all_session_bars(fmp, "NVDA", now=first, interval="1min")
    asked = len(fmp.calls)
    assert asked >= 1
    fmp.set_now(later)
    await CH.fetch_all_session_bars(fmp, "NVDA", now=later, interval="1min")
    assert fmp.calls[asked:] == []


@pytest.mark.asyncio
async def test_only_the_evening_is_read_fresh_after_a_holiday():
    """The night after Christmas: Sunday evening opens Monday's night, and Christmas Eve is
    the last session. Only the evening's request is re-read while it settles."""
    first, later = _at(2026, 12, 28, 0, 10), _at(2026, 12, 28, 0, 20)
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 28), nights=True), first)
    await CH.fetch_all_session_bars(fmp, "NVDA", now=first, interval="1min")
    assert sorted((c["from_date"], c["to_date"]) for c in fmp.calls) == [
        ("2026-12-24", "2026-12-24"), ("2026-12-27", "2026-12-27"), ("2026-12-28", "2026-12-28")]
    fmp.set_now(later)
    await CH.fetch_all_session_bars(fmp, "NVDA", now=later, interval="1min")
    assert sorted((c["from_date"], c["to_date"]) for c in fmp.calls[3:]) == [
        ("2026-12-27", "2026-12-27"), ("2026-12-28", "2026-12-28")]


@pytest.mark.asyncio
async def test_the_evening_is_shared_once_its_night_has_ended():
    """After 04:00 the night is over and its evening is a finished day again: one read,
    then shared."""
    first, later = _at(2026, 12, 22, 4, 30), _at(2026, 12, 22, 5, 0)
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 22), nights=True), first,
                  lag_minutes=3)
    await CH.fetch_all_session_bars(fmp, "NVDA", now=first, interval="1min")
    assert sorted((c["from_date"], c["to_date"]) for c in fmp.calls) == [
        ("2026-12-21", "2026-12-21"), ("2026-12-22", "2026-12-22")]
    fmp.set_now(later)
    await CH.fetch_all_session_bars(fmp, "NVDA", now=later, interval="1min")
    assert [(c["from_date"], c["to_date"]) for c in fmp.calls[2:]] == [
        ("2026-12-22", "2026-12-22")]


@pytest.mark.asyncio
async def test_an_empty_evening_is_kept_briefly_and_an_empty_session_never(monkeypatch):
    """Review 2026-12-22: an empty past-day answer was never kept, so a symbol with no night
    trade had its Sunday evening asked for on every refresh after Monday's bell. Kept for
    `_EMPTY_DAYS_TTL_SECONDS` now, for a request holding no trading day and a strict read
    only. A trading day's [] is never kept: a degraded 200 would draw the session before
    as today's for minutes (fix review)."""
    assert 0 < CH._EMPTY_DAYS_TTL_SECONDS <= 900
    sun, mon = date(2026, 12, 20), date(2026, 12, 21)
    no_nights = _calendar(date(2026, 12, 14), mon)          # this symbol never trades at night

    def count(fmp, first, last):
        return [(c["from_date"], c["to_date"]) for c in fmp.calls].count(
            (first.isoformat(), last.isoformat()))

    async def read(fmp, days, *, strict=True, symbol="GLD"):
        return await CH._fetch_intraday_days(fmp, symbol, "1min", days, extended_hours=True,
                                             all_sessions=True, strict=strict, today=mon)

    fmp = _CapFMP(no_nights, _at(2026, 12, 21, 17, 0))
    for _ in range(3):
        await read(fmp, [sun, mon])
    assert count(fmp, sun, sun) == 1

    fmp = _CapFMP(no_nights, _at(2026, 12, 21, 17, 0))
    for _ in range(3):
        await read(fmp, [sun, mon], strict=False)           # [] may be an error body
    assert count(fmp, sun, sun) == 3

    # A listing on Monday: its Friday is a trading day with no bar, asked every time.
    listing = [r for r in no_nights if r["date"] >= "2026-12-21"]
    fmp = _CapFMP(listing, _at(2026, 12, 21, 17, 0))
    for _ in range(3):
        await read(fmp, [date(2026, 12, 18), mon], symbol="NEWCO")
    assert count(fmp, date(2026, 12, 18), date(2026, 12, 18)) == 3

    # Monday before 09:30: Friday and Sunday's evening share one request. Holding a trading
    # day, its [] is never kept (here: a listing that starts on Monday).
    fmp = _CapFMP(listing, _at(2026, 12, 21, 0, 40))
    for _ in range(3):
        await read(fmp, [date(2026, 12, 18), sun, mon], symbol="NEWCO")
    assert count(fmp, date(2026, 12, 18), sun) == 3

    # The empty answer lives that long only; a finished day with bars keeps its full life.
    monkeypatch.setattr(CH, "_EMPTY_DAYS_TTL_SECONDS", 0.05)
    PH._service = None
    fmp = _CapFMP(no_nights, _at(2026, 12, 21, 17, 0))
    await read(fmp, [sun, mon])
    await read(fmp, [date(2026, 12, 18), mon], symbol="SPY")
    await asyncio.sleep(0.1)
    await read(fmp, [sun, mon])
    await read(fmp, [date(2026, 12, 18), mon], symbol="SPY")
    assert count(fmp, sun, sun) == 2
    assert count(fmp, date(2026, 12, 18), date(2026, 12, 18)) == 1
    # A Sunday evening that DID trade at night keeps its full life too.
    trades = _CapFMP(_calendar(date(2026, 12, 14), mon, nights=True), _at(2026, 12, 21, 17, 0))
    assert await read(trades, [sun, mon], symbol="NVDA")
    await asyncio.sleep(0.1)
    await read(trades, [sun, mon], symbol="NVDA")
    assert count(trades, sun, sun) == 1


def _hdr(answer) -> tuple:
    return (answer["session"], answer["session_date"], answer["price"], answer["as_of"])


def _close(fmp: "_CapFMP", stamp: str) -> float:
    return next(r["close"] for r in fmp.rows if r["date"] == stamp)


def _header_price(answer) -> Optional[float]:
    """What the app shows: the night's print when there is one, else the print."""
    return answer["overnight_price"] if answer["overnight_as_of"] else answer["price"]


class _Clock:
    """One fake clock for FMP and the service's cache (`ehs._time`), so a slot ages, and two
    reads rank, exactly as they would in production."""

    def __init__(self, monkeypatch, fmp: "_CapFMP", start: datetime):
        self.fmp, self.origin, self.now = fmp, start, start
        monkeypatch.setattr(ehs, "_time", SimpleNamespace(
            monotonic=lambda: (self.now - self.origin).total_seconds()))
        fmp.set_now(start)

    def at(self, when: datetime) -> None:
        self.now = when
        self.fmp.set_now(when)


def _ah(h, m, sec=0) -> datetime:
    return datetime(2026, 12, 21, h, m, sec, tzinfo=ET)


@pytest.mark.asyncio
@pytest.mark.parametrize("five", ["finished", "forming"])
async def test_the_header_print_never_steps_back_between_bar_sizes(monkeypatch, five):
    """Review 2026-12-22: each bar size has its own slot, read at its own moment, so a phone
    switching between a 1-minute chart and any other interval saw the after-hours price
    step back with no trade in between. A later 5-minute bucket wins; inside one bucket the
    1-minute print stands unless the 5-minute read started a minute or more after it (fix
    review rounds 4-5). The bars stay the chart's own. Both ways FMP may make a 5-minute bar."""
    monkeypatch.setattr(ehs.settings, "OVERNIGHT_SESSION_ENABLED", False)
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 21)), _ah(17, 3), five=five)
    clock = _Clock(monkeypatch, fmp, _ah(17, 3))
    c = lambda hhmm: _close(fmp, f"2026-12-21 {hhmm}:00")
    svc = ExtendedHoursService(fmp)
    shown, answers = [], {}

    async def show(interval, when):
        clock.at(when)
        answer = await svc.get("NVDA", interval=interval, now=when)
        ExtendedHoursResponse.model_validate(answer)
        shown.append(answer["price"])
        answers[interval] = answer
        return answer

    first = await show("15min", _ah(17, 3))
    assert first["as_of"] == ("2026-12-21 16:55:00" if five == "finished" else "2026-12-21 17:00:00")
    one = await show("1min", _ah(17, 3, 10))
    assert (one["as_of"], one["price"]) == ("2026-12-21 17:03:00", c("17:03"))
    back = await show("15min", _ah(17, 3, 20))                  # its slot is still fresh
    assert _hdr(back) == _hdr(one)
    assert back["after_hours_bars"] == first["after_hours_bars"]          # its own bars
    await show("15min", _ah(17, 4, 20))      # re-read 70 s after the 1-minute read
    await show("1min", _ah(17, 4, 30))       # re-read
    await show("15min", _ah(17, 6, 0))       # re-read
    last_one = await show("1min", _ah(17, 6, 10))
    assert last_one["after_hours_bars"][-1]["date"] == "2026-12-21 17:06:00"
    # Nobody re-reads the 1-minute chart: its aged print still lends a later bucket.
    await show("15min", _ah(17, 7, 30))
    if five == "finished":
        assert shown == [c("16:59"), c("17:03"), c("17:03"), c("17:03"), c("17:04"),
                         c("17:04"), c("17:06"), c("17:06")]
    else:
        assert shown == [c("17:03"), c("17:03"), c("17:03"), c("17:04"), c("17:04"),
                         c("17:06"), c("17:06"), c("17:07")]


@pytest.mark.asyncio
@pytest.mark.parametrize("five", ["finished", "forming"])
async def test_the_print_crosses_the_twenty_hundred_phase_change(monkeypatch, five):
    """Fix review round 4: at 20:00 the tag moves from after-hours to closed, and a lend
    by tag alone stopped there: a 5-minute read made at 20:00 that FMP has not yet given
    the 19:55 bucket stepped the header back to 19:50 for the closed tag's 15 minutes.
    Prints are lent within one stretch: the same last session and night switch."""
    monkeypatch.setattr(ehs.settings, "OVERNIGHT_SESSION_ENABLED", False)
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 21)), _ah(19, 59),
                  lag_minutes=1, five=five)
    clock = _Clock(monkeypatch, fmp, _ah(19, 59))
    svc = ExtendedHoursService(fmp)
    one = await svc.get("NVDA", interval="1min", now=_ah(19, 59))
    assert one["as_of"] == "2026-12-21 19:58:00"
    clock.at(_ah(20, 0))
    five_read = await svc.get("NVDA", interval="15min", now=_ah(20, 0))
    assert ehs._cache[("NVDA", "5min")][1] != ehs._cache[("NVDA", "1min")][1]
    if five == "finished":
        assert _hdr(five_read) == _hdr(one)
    else:              # forming: its 19:55 bucket closes on 19:59, read a minute later
        assert five_read["price"] == _close(fmp, "2026-12-21 19:59:00")


@pytest.mark.asyncio
async def test_a_slow_read_ranks_by_when_it_was_asked(monkeypatch):
    """Fix review round 5: a slot was timed when its read FINISHED. A 1-minute read asked at
    17:02:10 that lands after a 5-minute read asked at 17:03:20 counted as the later look,
    and its older print beat the newer one already on screen. A slot is timed from its
    read's start now."""
    monkeypatch.setattr(ehs.settings, "OVERNIGHT_SESSION_ENABLED", False)
    slow = asyncio.Event()
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 21)), _ah(17, 2, 10),
                  five="forming", gates={"1min": slow})
    clock = _Clock(monkeypatch, fmp, _ah(17, 2, 10))
    svc = ExtendedHoursService(fmp)
    pending = asyncio.ensure_future(svc.get("NVDA", interval="1min", now=_ah(17, 2, 10)))
    await asyncio.sleep(0.01)
    clock.at(_ah(17, 3, 20))
    shown = (await svc.get("NVDA", interval="15min", now=_ah(17, 3, 20)))["price"]
    assert shown == _close(fmp, "2026-12-21 17:03:00")
    clock.at(_ah(17, 3, 25))
    slow.set()
    late = await pending
    assert ehs._cache[("NVDA", "1min")][2]["as_of"] == "2026-12-21 17:02:00"
    assert ehs._cache[("NVDA", "1min")][0] == 0.0                  # timed from its ask
    assert late["price"] == shown                                  # even the slow answer
    assert late["after_hours_bars"][-1]["date"] == "2026-12-21 17:02:00"   # its own bars
    for interval in ("15min", "1min"):
        assert (await svc.get("NVDA", interval=interval, now=_ah(17, 3, 30)))["price"] == shown


def _held_prints() -> List[tuple]:
    """(bucket, header price) of each slot's print."""
    out = []
    for size in ("1min", "5min"):
        held = ehs._cache.get(("NVDA", size))
        raw = held[2] if held is not None else None
        stamp = ehs._print_stamp(raw)
        if stamp is None:
            continue
        night = raw.get("overnight")
        price = night["price"] if night and night.get("date") == stamp else raw["price"]
        out.append((ehs._print_bucket(stamp), price))
    return out


async def _walk(monkeypatch, five: str, lags: tuple, overnight: bool, seed: int,
                slack: int = 0):
    """A random stretch of one symbol: two viewers' charts switching sizes and polling at
    random gaps, every slot aging and re-read as in production (`_Clock`). Whatever FMP's
    habit (finished or forming 5-minute bars; equal delays, or a 5-minute close trailing
    the 1-minute feed by up to a minute in all), the header must name the newest bucket
    either slot holds, trail the newest trade by at most a minute, and never step back
    (the fake's prices rise with time). ``slack`` minutes loosen the last two for a trail
    longer than `ehs._SAME_BUCKET_LEAD_SECONDS`, the documented limit."""
    from app.services.extended_hours_service import source_interval
    monkeypatch.setattr(ehs.settings, "OVERNIGHT_SESSION_ENABLED", overnight)
    rng = random.Random(seed)
    start = (_ah(19, 30) if overnight else _ah(16, 2)) + timedelta(seconds=rng.randrange(60))
    end = _at(2026, 12, 22, 0, 45) if overnight else _ah(20, 30)
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 22), nights=overnight), start,
                  lag_minutes={"1min": lags[0], "5min": lags[1]}, five=five)
    clock = _Clock(monkeypatch, fmp, start)
    svc = ExtendedHoursService(fmp)
    shown: List[float] = []
    reads = {"1min": 0, "5min": 0}
    while clock.now < end:
        interval = rng.choice(["1min", "1min", "5min", "15min", "1hour"])
        size = source_interval(interval)
        before = ehs._cache.get(("NVDA", size))
        answer = await svc.get("NVDA", interval=interval, overnight=overnight, now=clock.now)
        reads[size] += ehs._cache.get(("NVDA", size)) is not before
        ExtendedHoursResponse.model_validate(answer)
        held = _held_prints()
        price = _header_price(answer)
        if held:
            stamp = answer["overnight_as_of"] or answer["as_of"]
            newest = max(b for b, _ in held)
            assert ehs._print_bucket(stamp) == newest, (clock.now, interval, stamp, held)
            assert max(p for _, p in held) - price <= 0.0001 * (1 + slack) + 1e-9, (
                clock.now, price, held)
            shown.append(price)
        clock.at(clock.now + timedelta(seconds=rng.randrange(10, 150)))
    steps = [b - a for a, b in zip(shown, shown[1:])]
    assert min(steps) >= -0.0001 * slack - 1e-9, min(steps)
    assert len(shown) > 50 and min(reads.values()) > 5          # both sizes really re-read
    return steps


@pytest.mark.asyncio
@pytest.mark.parametrize("five", ["finished", "forming"])
@pytest.mark.parametrize("lags", [(0, 0), (3, 3), (0, 1), (2, 3)])
@pytest.mark.parametrize("overnight", [False, True])
async def test_the_header_is_always_the_newest_trade_either_read_holds(monkeypatch, five, lags, overnight):
    await _walk(monkeypatch, five, lags, overnight, seed=lags[0] * 7 + lags[1] * 3 + overnight)


@pytest.mark.asyncio
@pytest.mark.parametrize("lags", [(0, 2), (1, 3)])
@pytest.mark.parametrize("overnight", [False, True])
async def test_a_trail_past_the_lead_steps_back_one_minute_at_most(monkeypatch, lags, overnight):
    """The documented limit (fix review round 6): forming 5-minute bars built from finished
    minutes AND a 5-minute feed a minute behind trail the 1-minute feed by two minutes, past
    the lead. The header may step back then, by one minute of trades at most, and is never
    more than two minutes stale. Changing the lead or the claim must move this test."""
    assert ehs._SAME_BUCKET_LEAD_SECONDS == 60.0
    steps = await _walk(monkeypatch, "forming", lags, overnight, seed=lags[1] + overnight,
                        slack=1)
    assert min(steps) < 0                                   # the limit is real, not vacuous


@pytest.mark.asyncio
async def test_a_newer_print_moves_session_and_session_date_with_it(monkeypatch):
    """Fix review: the borrowed print's session and session_date travel with its price."""
    monkeypatch.setattr(ehs.settings, "OVERNIGHT_SESSION_ENABLED", False)
    now = _at(2026, 12, 22, 4, 4)
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 22)), _at(2026, 12, 22, 4, 1),
                  lag_minutes=2)
    svc = ExtendedHoursService(fmp)
    five = await svc.get("NVDA", interval="5min", now=now)          # no pre-market bar yet
    assert (five["session"], five["as_of"]) == ("after_hours", "2026-12-21 19:55:00")
    fmp.set_now(now)
    one = await svc.get("NVDA", interval="1min", now=now)
    assert (one["session"], one["as_of"]) == ("pre_market", "2026-12-22 04:02:00")
    assert _hdr(await svc.get("NVDA", interval="15min", now=now)) == _hdr(one)


@pytest.mark.asyncio
@pytest.mark.parametrize("overnight", [False, True])
async def test_a_read_that_saw_no_trade_yet_borrows_but_never_lends(monkeypatch, overnight):
    """16:01: FMP has no after-hours 5-minute bar yet, the 1-minute read has 16:00-16:02.
    The 5-minute chart shows that print (with no tail of its own), and the empty read never
    blanks the 1-minute chart's print (fix review: with the night switch on, an empty read is
    a dict of Nones and was lent)."""
    monkeypatch.setattr(ehs.settings, "OVERNIGHT_SESSION_ENABLED", overnight)
    now = _at(2026, 12, 21, 16, 4)
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 21), nights=overnight),
                  _at(2026, 12, 21, 16, 1), lag_minutes=2)
    svc = ExtendedHoursService(fmp)
    five = await svc.get("NVDA", interval="15min", now=now)
    assert five["price"] is None and five["after_hours_bars"] == []
    fmp.set_now(now)
    one = await svc.get("NVDA", interval="1min", now=now)
    assert _hdr(one) == ("after_hours", "2026-12-21", one["price"], "2026-12-21 16:02:00")
    assert one["price"] is not None
    borrowed = await svc.get("NVDA", interval="15min", now=now)
    assert _hdr(borrowed) == _hdr(one) and borrowed["after_hours_bars"] == []
    ExtendedHoursResponse.model_validate(borrowed)
    assert _hdr(await svc.get("NVDA", interval="1min", now=now)) == _hdr(one)


@pytest.mark.asyncio
async def test_the_night_print_comes_from_the_newest_read_too(monkeypatch):
    monkeypatch.setattr(ehs.settings, "OVERNIGHT_SESSION_ENABLED", True)
    now = _at(2026, 12, 22, 22, 3)                      # Wednesday's night, Tuesday evening
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 23), nights=True), now)
    svc = ExtendedHoursService(fmp)
    five = await svc.get("NVDA", interval="5min", now=now)
    assert five["overnight_as_of"] == "2026-12-22 22:00:00"
    one = await svc.get("NVDA", interval="1min", now=now)
    assert one["overnight_as_of"] == "2026-12-22 22:03:00"
    back = await svc.get("NVDA", interval="5min", now=now)
    assert (back["overnight_price"], back["overnight_as_of"]) == (
        one["overnight_price"], one["overnight_as_of"])
    assert (back["price"], back["as_of"]) == (one["price"], one["as_of"])
    ExtendedHoursResponse.model_validate(back)


def test_newest_print_ranks_by_bucket_then_by_a_lead():
    """`_newest_print` alone, with states a live request rarely sets up in order."""
    def raw(as_of, night=None, price=1.0):
        return {"price": price, "session": "after_hours", "as_of": as_of, "session_date": "d",
                "overnight": {"price": 2.0, "date": night} if night else None}

    lead = ehs._SAME_BUCKET_LEAD_SECONDS
    assert 30 <= lead <= 300
    T = "2026-12-21:afterhours"
    five = raw("2026-12-21 17:00:00")
    ehs._cache[("X", "5min")] = (100.0, T, five)
    one = raw("2026-12-21 17:05:00")
    ehs._cache[("X", "1min")] = (-1e9, T, one)                       # however old the slot
    assert ehs._newest_print("X", "5min", T, five) is one             # a later bucket
    # Inside one bucket the 1-minute print stands unless the 5-minute read started a lead
    # or more after it, from either side.
    one = raw("2026-12-21 17:04:00")
    for one_ts, winner in ((100.0 - lead, five), (100.0 - lead + 1, one), (150.0, one)):
        ehs._cache[("X", "1min")] = (one_ts, T, one)
        assert ehs._newest_print("X", "5min", T, five) is winner, one_ts
        assert ehs._newest_print("X", "1min", T, one) is winner, one_ts
    # A read not held in its slot (never expected) keeps its own inside the bucket.
    stray = raw("2026-12-21 17:01:00")
    assert ehs._newest_print("X", "5min", T, stray) is stray
    assert ehs._newest_print("X", "5min", T, None) is one             # we saw no trade yet
    # An earlier bucket never lends, however recent.
    ehs._cache[("X", "1min")] = (1e9, T, raw("2026-12-21 16:59:00"))
    assert ehs._newest_print("X", "5min", T, five) is five
    # A read with no print never lends, in either shape.
    for empty in (None, {"price": None, "session": None, "as_of": None, "session_date": None,
                         "overnight": None}):
        ehs._cache[("X", "1min")] = (1e9, T, empty)
        assert ehs._newest_print("X", "5min", T, five) is five
    # The night's print counts as the read's newest bar.
    night = raw("2026-12-21 19:59:00", night="2026-12-21 21:10:00")
    N = "2026-12-21:closed:night:2026-12-22"
    ehs._cache[("X", "1min")] = (1.0, N, night)
    ehs._cache[("X", "5min")] = (2.0, N, five)
    assert ehs._newest_print("X", "5min", N, raw("2026-12-21 19:55:00", night="2026-12-21 21:05:00")) is night
    assert ehs._newest_print("X", "5min", N, five) is night


@pytest.mark.parametrize("mine,theirs,lends", [
    ("2026-12-21:closed", "2026-12-21:afterhours", True),              # the 20:00 change
    ("2026-12-21:premarket", "2026-12-21:closed", True),               # the 04:00 change
    ("2026-12-21:premarket:all", "2026-12-21:closed:night:2026-12-22", True),
    ("2026-12-21:closed:night:2026-12-22", "2026-12-21:afterhours:all", True),
    ("2026-12-22:afterhours", "2026-12-21:afterhours", False),          # another session
    ("2026-12-21:afterhours:all", "2026-12-21:regular:all", False),     # a night-bars read
    ("2026-12-21:afterhours", "2026-12-21:afterhours:all", False),      # the switch flipped
    ("2026-12-21:afterhours:all", "2026-12-21:afterhours", False),
    ("2026-12-21:closed", "2026-12-21:closed:night:2026-12-22", False),
])
def test_a_print_is_lent_within_one_stretch_only(mine, theirs, lends):
    newer = {"price": 2.0, "session": "after_hours", "as_of": "2026-12-21 19:59:00",
             "session_date": "2026-12-21", "overnight": None}
    own = dict(newer, price=1.0, as_of="2026-12-21 19:50:00")
    ehs._cache[("X", "1min")] = (1.0, theirs, newer)
    ehs._cache[("X", "5min")] = (2.0, mine, own)
    assert (ehs._newest_print("X", "5min", mine, own) is newer) is lends


def test_print_bucket_floors_to_five_minutes():
    assert ehs._print_bucket("2026-12-21 17:04:59") == "2026-12-21 17:00"
    assert ehs._print_bucket("2026-12-21 17:05:00") == "2026-12-21 17:05"
    assert ehs._print_bucket("2026-12-21 23:59:00") == "2026-12-21 23:55"
    for odd in ("2026-12-21", "2026-12-21 17:xx:00", "2026-12-21 17:75:00"):
        assert ehs._print_bucket(odd) == odd
    assert ehs._tag_family("2026-12-21:regular") is None
    assert ehs._tag_family("garbage") is None


@pytest.mark.asyncio
async def test_the_detail_feed_serves_one_minute_bars_in_their_own_slot(monkeypatch):
    monkeypatch.setattr(ehs.settings, "OVERNIGHT_SESSION_ENABLED", False)
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 21)), _MON_0530)
    svc = ExtendedHoursService(fmp)
    one = await svc.get("NVDA", interval="1min", now=_MON_0530)
    assert one["bar_interval"] == "1min"
    assert one["session"] == "pre_market" and one["as_of"] == "2026-12-21 05:30:00"
    assert one["session_date"] == "2026-12-18"
    tail = one["after_hours_bars"]
    assert len(tail) == 240 and tail[0]["date"] == "2026-12-18 16:00:00"
    assert tail[1]["date"] == "2026-12-18 16:01:00"
    ExtendedHoursResponse.model_validate(one)
    assert {c["interval"] for c in fmp.calls} == {"1min"}

    # A coarser chart never folds the 1-minute read (it would pass through unfolded):
    # it gets the shared 5-minute read, and the two slots stay apart.
    fifteen = await svc.get("NVDA", interval="15min", now=_MON_0530)
    assert fifteen["bar_interval"] == "15min"
    assert [b["date"][11:16] for b in fifteen["after_hours_bars"][:2]] == ["16:00", "16:15"]
    assert sorted(c["interval"] for c in fmp.calls) == ["1min", "1min", "5min"]
    assert set(ehs._cache) == {("NVDA", "1min"), ("NVDA", "5min")}
    again = await svc.get("NVDA", interval="1min", now=_MON_0530)
    assert again == one and len(fmp.calls) == 3


@pytest.mark.asyncio
async def test_the_detail_feed_draws_the_night_at_one_minute(monkeypatch):
    monkeypatch.setattr(ehs.settings, "OVERNIGHT_SESSION_ENABLED", True)
    fmp = _CapFMP(_calendar(date(2026, 12, 14), date(2026, 12, 22), nights=True), _MON_0200)
    out = await ExtendedHoursService(fmp).get("NVDA", interval="1min", overnight=True, now=_MON_0200)
    assert out["bar_interval"] == "1min" and out["overnight_date"] == "2026-12-21"
    night = out["overnight_bars"]
    assert night[0]["date"] == "2026-12-20 21:00:00" and night[1]["date"] == "2026-12-20 21:01:00"
    assert night[-1]["date"] == "2026-12-21 02:00:00"
    assert out["overnight_price"] == night[-1]["close"]
    assert out["session_date"] == "2026-12-18" and len(out["after_hours_bars"]) == 240
    five = await ExtendedHoursService(fmp).get("NVDA", interval="5min", overnight=True, now=_MON_0200)
    assert five["overnight_bars"][1]["date"] == "2026-12-20 21:05:00"


@pytest.mark.asyncio
async def test_every_answer_names_its_bar_size(monkeypatch):
    svc = ExtendedHoursService(_CapFMP([], _MON_0530))
    regular = _at(2026, 12, 21, 12, 0)
    for iv in ("1min", "5min", "15min", "30min", "1hour"):
        assert (await svc.get("NVDA", interval=iv, now=regular))["bar_interval"] == iv
        assert (await svc.get("BTCUSD", interval=iv, now=_MON_0530))["bar_interval"] == iv


# ── 6. folding, and the wire ─────────────────────────────────────────────────


def test_folding_one_minute_rows():
    day = date(2026, 12, 18)
    rows = [{"date": _stamp(day, 16 * 60 + m), "open": 10 + m, "high": 10.5 + m,
             "low": 9.5 + m, "close": 10.2 + m, "volume": 1} for m in range(7)]
    assert CH.aggregate_intraday(rows, 1, source_minutes=1) == rows
    folded = CH.aggregate_intraday(rows, 5, source_minutes=1)
    assert [b["date"][11:16] for b in folded] == ["16:00", "16:05"]
    assert folded[0]["open"] == 10 and folded[0]["close"] == 14.2
    assert folded[0]["high"] == 14.5 and folded[0]["low"] == 9.5 and folded[0]["volume"] == 5
    # The default source is 5 minutes, as before: a 5-minute request passes through.
    assert CH.aggregate_intraday(rows, 5) == rows
    for bad in (0, -1):
        with pytest.raises(ValueError):
            CH.aggregate_intraday(rows, 5, source_minutes=bad)
    assert CH.INTRADAY_INTERVAL_MINUTES["1min"] == 1
    assert ehs.source_interval("1min") == "1min"
    assert {ehs.source_interval(i) for i in ("5min", "15min", "30min", "1hour")} == {"5min"}


@pytest.mark.parametrize("value,ok", [
    ("1min", True), ("5min", True), ("1hour", True), (None, True), ("2min", False), ("", False),
])
def test_bar_interval_on_the_wire(value, ok):
    payload = {**ehs.empty_extended_hours("NVDA"), "bar_interval": value}
    if ok:
        assert ExtendedHoursResponse.model_validate(payload).bar_interval == value
    else:
        with pytest.raises(Exception):
            ExtendedHoursResponse.model_validate(payload)
