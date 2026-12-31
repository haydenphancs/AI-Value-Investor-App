"""Three "a number that is not true any more" defects from the whole-app check (2026-12-27).

S5 — support and resistance were one trading day behind after the close. Seen on Apple on
Sunday Dec 27: "Resistance R1 $343.57" under "Current Price $345.67". The levels came from
the second-newest daily bar, which is the finished one only while today's is still forming.

U1 — Thursday's Market card said "Updated 3 days ago · up to date", badge "24h", above fifty
newer stories, and "the S&P 500 up nearly 7% in the past week" (that week was +1.8%). The
answer now says how many newer stories there are, the badge covers the card's own age, and the
Market card gives no index move over more than one session. No card is rewritten for this
while the market is closed: that would be a paid call for each.

H2 — a member's Amazon buy of March 5, 2020, disclosed on Dec 22, 2026, read "Traded Mar 5 ·
Disclosed Dec 22". The app now prints the year (test_ios_app_check_2026_12_28_numbers.py). For
the versions already installed, the server names the year of a trade more than a year older
than its disclosure, leaves out a trade date that cannot be right, and shows the newest trade
of a filing that lists several.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from app.api.v1.endpoints import updates as updates_endpoint
from app.schemas.updates import AIInsightCardResponse
from app.services import news_insight_service
from app.services import technical_analysis_service as tas
from app.services.insight_index_moves import index_period_moves
from app.services.news_cache_service import MARKET_SCOPE
from app.services.news_insight_service import (
    NewsInsightService,
    count_newer_stories,
    window_for_age,
)
from app.services.signals_service import SignalsService
from app.services.technical_analysis_service import TechnicalAnalysisService
from app.services.updates_materiality import PROMPT_VERSION
from app.utils.market_hours import ET


# ═══ S5 — support and resistance ══════════════════════════════════════════════

# Apple's two bars around the picture: the levels on screen solve back to the Dec 23 bar.
_DEC_23 = {"open": 341.0, "high": 343.10, "low": 340.37, "close": 342.44}
_DEC_24 = {"open": 342.6, "high": 346.20, "low": 342.10, "close": 345.67}
_COLUMNS = ["open", "high", "low", "close", "volume"]


def _et(year, month, day, hour, minute=0, second=0) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=ET)


def _bars(tail: dict[str, dict], *, before: int = 120) -> pd.DataFrame:
    """A daily frame: ``before`` ordinary weekdays, then the named bars, oldest first."""
    first = pd.Timestamp(min(tail)) if tail else pd.Timestamp("2026-12-01")
    days = pd.bdate_range(end=first - pd.Timedelta(days=1), periods=before)
    rows = [
        {"open": 300.0 + i % 7, "high": 303.0 + i % 7, "low": 298.0 + i % 7,
         "close": 301.0 + (i * 3) % 7, "volume": 1_000_000.0 + i}
        for i in range(before)
    ]
    index = list(days)
    for day in sorted(tail):
        index.append(pd.Timestamp(day))
        rows.append({"volume": 2_000_000.0, **tail[day]})
    return pd.DataFrame(rows, index=pd.DatetimeIndex(index))[_COLUMNS]


class _Clock:
    """The service's clock and its cache clock, moved together."""

    def __init__(self, monkeypatch):
        self.now = _et(2026, 12, 28, 12)
        monkeypatch.setattr(tas, "_utcnow", lambda: self.now.astimezone(timezone.utc))
        monkeypatch.setattr(tas, "time", SimpleNamespace(time=lambda: self.now.timestamp()))
        monkeypatch.setattr(tas, "_cache", {})
        monkeypatch.setattr(tas, "_inflight", {})


def _service(frame_for):
    """A service whose price history comes from ``frame_for(ticker)``; counts the fetches."""
    svc = object.__new__(TechnicalAnalysisService)
    svc.fetches = 0

    async def _fetch(ticker):
        svc.fetches += 1
        await asyncio.sleep(0)
        return frame_for(ticker)

    svc._fetch_daily_ohlcv_uncached = _fetch
    return svc


def _by_name(levels) -> dict[str, float]:
    return {level.name: level.value for level in levels}


def _pivots_of(bar: dict) -> dict[str, float]:
    """The classic formulas, written out here so the test does not borrow the code's."""
    h, l_, c = bar["high"], bar["low"], bar["close"]
    p = (h + l_ + c) / 3
    return {
        "R3": round(h + 2 * (p - l_), 2), "R2": round(p + (h - l_), 2),
        "R1": round(2 * p - l_, 2), "Pivot": round(p, 2), "S1": round(2 * p - h, 2),
        "S2": round(p - (h - l_), 2), "S3": round(l_ - 2 * (h - p), 2),
    }


@pytest.mark.parametrize(
    "clock, session",
    [
        (_et(2026, 12, 24, 13, 0), date(2026, 12, 23)),     # half-day: closed, not settled
        (_et(2026, 12, 24, 13, 29, 59), date(2026, 12, 23)),
        (_et(2026, 12, 24, 13, 30), date(2026, 12, 24)),    # 30 minutes after a 1 PM close
        (_et(2026, 12, 24, 13, 45), date(2026, 12, 24)),
        (_et(2026, 12, 25, 12, 0), date(2026, 12, 24)),     # a holiday
        (_et(2026, 12, 26, 12, 0), date(2026, 12, 24)),     # Saturday
        (_et(2026, 12, 27, 23, 59), date(2026, 12, 24)),    # Sunday night
        (_et(2026, 12, 28, 9, 0), date(2026, 12, 24)),      # Monday, before the open
        (_et(2026, 12, 28, 11, 0), date(2026, 12, 24)),     # session running
        (_et(2026, 12, 28, 16, 10), date(2026, 12, 24)),    # closed, not settled
        (_et(2026, 12, 28, 16, 29, 59), date(2026, 12, 24)),
        (_et(2026, 12, 28, 16, 30), date(2026, 12, 28)),
        (_et(2026, 12, 29, 0, 10), date(2026, 12, 28)),     # past midnight ET
        (_et(2026, 7, 6, 16, 30), date(2026, 7, 6)),        # summer time: 20:30 UTC
        (_et(2026, 7, 6, 16, 29), date(2026, 7, 2)),        # Jul 3 was the holiday
    ],
)
def test_the_finished_session_is_read_from_the_market_calendar(clock, session):
    assert tas._completed_session(False, clock) == session
    # The same instant written in UTC is the same session.
    assert tas._completed_session(False, clock.astimezone(timezone.utc)) == session


def test_a_coin_has_no_finished_session():
    assert tas._completed_session(True, _et(2026, 12, 26, 12)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "clock",
    [
        _et(2026, 12, 24, 13, 45),   # half-day, after the settled close
        _et(2026, 12, 25, 12, 0),    # holiday
        _et(2026, 12, 26, 12, 0),    # Saturday
        _et(2026, 12, 27, 20, 0),    # Sunday, the day of the picture
        _et(2026, 12, 28, 9, 0),     # before Monday's open
    ],
)
async def test_after_the_close_the_levels_come_from_the_newest_finished_bar(monkeypatch, clock):
    c = _Clock(monkeypatch)
    c.now = clock
    svc = _service(lambda _t: _bars({"2026-12-23": _DEC_23, "2026-12-24": _DEC_24}))
    detail = await svc.get_analysis_detail("AAPL")

    pivots = _by_name(detail.pivot_points.levels)
    assert pivots == _pivots_of(_DEC_24)
    sr = detail.support_resistance
    assert sr.current_price == 345.67
    assert _by_name(sr.resistance_levels) == {k: pivots[k] for k in ("R3", "R2", "R1")}
    assert _by_name(sr.support_levels) == {k: pivots[k] for k in ("S1", "S2", "S3")}
    assert pivots["S1"] <= sr.current_price <= pivots["R1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("clock", [_et(2026, 12, 28, 11, 0), _et(2026, 12, 28, 16, 10)])
async def test_while_todays_bar_is_unfinished_the_levels_stay_the_previous_sessions(
    monkeypatch, clock,
):
    c = _Clock(monkeypatch)
    c.now = clock
    running = {"open": 345.9, "high": 346.8, "low": 345.0, "close": 346.10}
    svc = _service(lambda _t: _bars(
        {"2026-12-23": _DEC_23, "2026-12-24": _DEC_24, "2026-12-28": running}
    ))
    detail = await svc.get_analysis_detail("AAPL")
    assert _by_name(detail.pivot_points.levels) == _pivots_of(_DEC_24)
    assert detail.support_resistance.current_price == 346.10


@pytest.mark.asyncio
async def test_a_session_whose_bar_has_not_arrived_uses_the_newest_bar_on_file(monkeypatch):
    c = _Clock(monkeypatch)
    svc = _service(lambda _t: _bars({"2026-12-23": _DEC_23, "2026-12-24": _DEC_24}))
    for clock in (_et(2026, 12, 28, 11, 0), _et(2026, 12, 28, 17, 0)):
        c.now = clock
        detail = await svc.get_analysis_detail("AAPL")
        assert _by_name(detail.pivot_points.levels) == _pivots_of(_DEC_24)
        sr = detail.support_resistance
        assert len(sr.resistance_levels) == 3 and len(sr.support_levels) == 3


@pytest.mark.asyncio
async def test_an_answer_built_before_the_close_is_not_served_after_it(monkeypatch):
    """The frame of 3:50 PM holds the day's unfinished bar. Reused at 4:35 PM it would pass
    for the finished one, and a finished answer kept 12 hours would live until 4 AM."""
    c = _Clock(monkeypatch)
    half_done = {"open": 345.9, "high": 346.8, "low": 345.0, "close": 346.10}
    final = {"open": 345.9, "high": 351.0, "low": 345.0, "close": 350.40}
    svc = _service(lambda _t: _bars({
        "2026-12-23": _DEC_23, "2026-12-24": _DEC_24,
        "2026-12-28": final if c.now >= _et(2026, 12, 28, 16) else half_done,
    }))

    c.now = _et(2026, 12, 28, 15, 50)
    before = await svc.get_analysis_detail("AAPL")
    gauge_before = await svc.get_analysis("AAPL")
    assert svc.fetches == 1                                  # one frame for both answers
    assert _by_name(before.pivot_points.levels) == _pivots_of(_DEC_24)

    c.now = _et(2026, 12, 28, 16, 35)
    after = await svc.get_analysis_detail("AAPL")
    assert svc.fetches == 2
    assert _by_name(after.pivot_points.levels) == _pivots_of(final)
    assert after.support_resistance.current_price == 350.40
    assert await svc.get_analysis("AAPL") is not gauge_before
    assert svc.fetches == 2                                  # the gauge reuses the new frame

    # Within one session the finished answers are still served from memory.
    c.now = _et(2026, 12, 28, 23, 0)
    assert await svc.get_analysis_detail("AAPL") is after
    assert svc.fetches == 2


@pytest.mark.asyncio
async def test_two_sheets_opened_at_once_share_one_build(monkeypatch):
    c = _Clock(monkeypatch)
    c.now = _et(2026, 12, 26, 12)
    svc = _service(lambda _t: _bars({"2026-12-23": _DEC_23, "2026-12-24": _DEC_24}))
    one, two, gauge = await asyncio.gather(
        svc.get_analysis_detail("AAPL"), svc.get_analysis_detail("aapl"),
        svc.get_analysis("AAPL"),
    )
    assert one is two
    assert gauge.symbol == "AAPL"
    assert svc.fetches == 1
    assert tas._inflight == {}


def _turning_day(clock):
    """A day on which the price turns: near its averages in the morning, 2% up after lunch."""
    close = 299.0 if clock.now.hour < 12 else 307.0
    return _bars({"2026-12-23": _DEC_23 | {"close": 301.0},
                  "2026-12-24": {"open": 301.0, "high": 303.0, "low": 298.0, "close": 300.5},
                  "2026-12-28": {"open": 300.5, "high": max(close, 301.0), "low": 298.0,
                                 "close": close}})


def _counts(detail) -> tuple[int, int, int]:
    both = (detail.moving_averages_summary, detail.oscillators_summary)
    return tuple(sum(getattr(s, f"{side}_count") for s in both) for side in ("buy", "neutral", "sell"))


def _agree(gauge, detail) -> bool:
    """"N of M" on the page counts the rows of its own side in the sheet."""
    buy, neutral, sell = _counts(detail)
    side = {"Buy": buy, "Sell": sell}.get(gauge.daily_signal.signal.value.split()[-1], neutral)
    return gauge.daily_signal.matching_indicators == side


@pytest.mark.asyncio
@pytest.mark.parametrize("first, second", [("get_analysis", "get_analysis_detail"),
                                           ("get_analysis_detail", "get_analysis")])
async def test_the_gauge_and_the_sheet_are_made_from_one_history(monkeypatch, first, second):
    """The page said "Sell, 8 of 18" from the prices of 9:45 above a sheet with 11 Buy made on
    the spot. Whichever is opened first, the other one is made from the same history."""
    c = _Clock(monkeypatch)
    svc = _service(lambda _t: _turning_day(c))
    answers = {}
    c.now = _et(2026, 12, 28, 11, 45)
    answers[first] = await getattr(svc, first)("AAPL")
    c.now = _et(2026, 12, 28, 12, 15)
    answers[second] = await getattr(svc, second)("AAPL")
    assert _agree(answers["get_analysis"], answers["get_analysis_detail"])
    assert svc.fetches == 1

    # The day really turned: from the afternoon's prices alone the sheet reads differently.
    tas._cache.clear()
    assert _counts(await svc.get_analysis_detail("AAPL")) != _counts(answers["get_analysis_detail"])


@pytest.mark.asyncio
async def test_a_sheet_opened_from_the_page_tells_the_pages_story(monkeypatch):
    """The page may be served from a history that ends a minute later. Its sheet still takes
    that history, or the two would tell different stories once in every hour."""
    c = _Clock(monkeypatch)
    svc = _service(lambda _t: _turning_day(c))
    c.now = _et(2026, 12, 28, 11, 10)
    await svc.get_analysis("AAPL")
    c.now = _et(2026, 12, 28, 12, 9, 50)
    gauge = await svc.get_analysis("AAPL")                   # still the history of 11:10
    c.now = _et(2026, 12, 28, 12, 24)
    assert _agree(gauge, await svc.get_analysis_detail("AAPL"))
    assert svc.fetches == 1
    c.now = _et(2026, 12, 28, 12, 26)                        # an hour and a quarter
    detail = await svc.get_analysis_detail("AAPL")
    assert svc.fetches == 2 and not _agree(gauge, detail)
    assert _agree(await svc.get_analysis("AAPL"), detail)
    assert svc.fetches == 2


@pytest.mark.asyncio
async def test_a_page_with_new_prices_ends_the_sheet_of_the_old_ones(monkeypatch):
    """The sheet lives a quarter of an hour longer than the page. Once the page is made from
    new prices, the old sheet would contradict it."""
    c = _Clock(monkeypatch)
    svc = _service(lambda _t: _turning_day(c))
    c.now = _et(2026, 12, 28, 11, 10)
    assert _agree(await svc.get_analysis("AAPL"), await svc.get_analysis_detail("AAPL"))
    c.now = _et(2026, 12, 28, 12, 11)                        # the page is an hour old, the sheet lives
    gauge = await svc.get_analysis("AAPL")
    assert _agree(gauge, await svc.get_analysis_detail("AAPL"))
    assert svc.fetches == 2


def _growing_day(clock):
    """Dec 28 with the volume traded so far: 0.6M at 9:31, 38.5M at 2:30 PM, 50M at the close.
    Before the open there is no bar for the day."""
    minutes = (clock.now.date() - date(2026, 12, 28)).days * 1440 + clock.now.hour * 60 + clock.now.minute
    traded = min(max(minutes - 570, 0) * 128_000 + 472_000, 50_000_000)
    days = {"2026-12-23": _DEC_23, "2026-12-24": _DEC_24 | {"volume": 50_000_000.0}}
    if minutes >= 570:
        days["2026-12-28"] = {"open": 345.9, "high": 347.0, "low": 344.0, "close": 346.0,
                              "volume": float(traded)}
    return _bars(days)


@pytest.mark.asyncio
@pytest.mark.parametrize("ticker", ["AAPL", "^GSPC", "GCUSD"])
@pytest.mark.parametrize("page_at", [(9, 31), (7, 0), (0, 5)])
async def test_the_sheet_shows_the_volume_of_now_not_of_the_first_page_view(
        monkeypatch, ticker, page_at):
    """Somebody opened the page at 9:31. At 2:30 PM the sheet said "Current Volume 0.6M, -99%
    vs prior day" for everybody, although 38M shares had been traded."""
    c = _Clock(monkeypatch)
    svc = _service(lambda _t: _growing_day(c))
    c.now = _et(2026, 12, 28, *page_at)
    await svc.get_analysis(ticker)
    c.now = _et(2026, 12, 28, 14, 30)
    volume = (await svc.get_analysis_detail(ticker)).volume_analysis
    assert volume.current_volume == pytest.approx(38_872_000)
    assert volume.current_volume_change == pytest.approx(-22.3)
    assert svc.fetches == 2


@pytest.mark.asyncio
async def test_a_history_is_renewed_every_hour_while_the_session_runs(monkeypatch):
    """What it costs: one call an hour for a ticker somebody looks at, and only while its bar
    still grows. The evening, the night, a weekend and a holiday live from one call."""
    c = _Clock(monkeypatch)
    svc = _service(lambda _t: _bars({"2026-12-23": _DEC_23, "2026-12-24": _DEC_24}))
    page, sheet = svc.get_analysis, svc.get_analysis_detail
    for day, hour, minute, call, fetches in (
        (24, 9, 29, page, 1), (24, 9, 30, page, 1), (24, 10, 29, sheet, 1),   # by its own age
        (24, 10, 30, page, 2), (24, 11, 30, page, 2), (24, 11, 31, page, 3),
        (24, 13, 0, page, 4), (24, 13, 29, sheet, 4),   # closed at 1 PM, not settled yet
        (24, 13, 30, page, 5), (25, 1, 30, sheet, 5),   # settled: twelve hours, over midnight
        (25, 14, 0, page, 6), (26, 1, 0, sheet, 6),     # the holiday
        (27, 12, 0, page, 7), (27, 23, 59, page, 7),    # the weekend
        (28, 4, 30, page, 8), (28, 9, 29, page, 8),     # before the open
        (28, 9, 31, page, 9), (28, 16, 0, page, 10),
        (28, 16, 31, page, 11), (29, 4, 0, page, 11),
    ):
        c.now = _et(2026, 12, day, hour, minute)
        await call("AAPL")
        assert svc.fetches == fetches, (day, hour, minute)


@pytest.mark.asyncio
async def test_a_coins_answers_end_with_their_history(monkeypatch):
    """Nothing about a coin closes, so its four hours count from the price history, not from
    the moment somebody opened the sheet."""
    c = _Clock(monkeypatch)
    svc = _service(lambda _t: _bars({"2026-12-25": _DEC_23, "2026-12-26": _DEC_24}))
    c.now = _et(2026, 12, 26, 8, 0)
    gauge = await svc.get_analysis("BTCUSD")
    c.now = _et(2026, 12, 26, 11, 0)
    detail = await svc.get_analysis_detail("BTCUSD")
    assert svc.fetches == 1
    c.now = _et(2026, 12, 26, 11, 59)
    assert await svc.get_analysis("BTCUSD") is gauge
    c.now = _et(2026, 12, 26, 12, 14)
    assert await svc.get_analysis_detail("BTCUSD") is detail
    c.now = _et(2026, 12, 26, 12, 16)
    assert await svc.get_analysis_detail("BTCUSD") is not detail
    assert await svc.get_analysis("BTCUSD") is not gauge
    assert svc.fetches == 2


@pytest.mark.asyncio
async def test_a_new_price_history_ends_the_answers_of_the_old_one(monkeypatch):
    """A full cache drops its oldest entry first, and that is the price history."""
    c = _Clock(monkeypatch)
    svc = _service(lambda _t: _turning_day(c))
    c.now = _et(2026, 12, 28, 9, 45)
    before = await svc.get_analysis("AAPL")
    del tas._cache["ta_ohlcv:AAPL:2026-12-24"]
    c.now = _et(2026, 12, 28, 14, 30)
    detail = await svc.get_analysis_detail("AAPL")
    after = await svc.get_analysis("AAPL")
    assert after is not before and _agree(after, detail)
    assert svc.fetches == 2


@pytest.mark.parametrize("bar, kept", [
    # High 3.10, low 1.00, close 1.20: S2 is -0.33 and S3 -1.67, called "Strong".
    ({"open": 3.0, "high": 3.10, "low": 1.0, "close": 1.20}, {"R1", "R2", "R3", "Pivot", "S1"}),
    ({"open": 2.0, "high": 2.40, "low": 1.30, "close": 1.35},
     {"R1", "R2", "R3", "Pivot", "S1", "S2"}),
    # One price all day: six levels at the price itself, weak and strong at once.
    ({"open": 10.01, "high": 10.01, "low": 10.01, "close": 10.01}, set()),
    ({"open": 10.0, "high": 9.0, "low": 11.0, "close": 10.0}, set()),       # high and low swapped
])
def test_a_level_where_no_price_can_be_is_left_out(bar, kept):
    svc = object.__new__(TechnicalAnalysisService)
    frame = _bars({"2026-12-24": bar}, before=3)
    day = date(2026, 12, 24)
    levels = _by_name(svc._compute_pivot_points(frame, day).levels)
    assert set(levels) == kept and all(value > 0 for value in levels.values())
    sr = svc._compute_support_resistance(frame, day)
    assert set(_by_name(sr.support_levels)) == {name for name in kept if name[0] == "S"}
    assert all(level.value > 0 for level in sr.support_levels + sr.resistance_levels)


@pytest.mark.asyncio
async def test_a_coin_keeps_the_day_before_the_forming_one(monkeypatch):
    c = _Clock(monkeypatch)
    c.now = _et(2026, 12, 26, 18, 0)
    days = {"2026-12-25": _DEC_23, "2026-12-26": _DEC_24}
    svc = _service(lambda _t: _bars(days))
    detail = await svc.get_analysis_detail("BTCUSD")
    assert _by_name(detail.pivot_points.levels) == _pivots_of(_DEC_23)
    # A coin's answers carry no session in their key: nothing about it closes.
    assert set(tas._cache) == {"ta_ohlcv:BTCUSD", "ta_detail:BTCUSD"}


def test_a_frame_without_a_finished_bar_gives_no_levels():
    svc = object.__new__(TechnicalAnalysisService)
    full = _bars({"2026-12-23": _DEC_23, "2026-12-24": _DEC_24}, before=5)
    day = date(2026, 12, 24)

    first_day = _bars({"2026-12-28": _DEC_24}, before=0)      # listed today, still trading
    assert svc._compute_pivot_points(first_day, day).levels == []
    assert svc._compute_support_resistance(first_day, day).current_price == 345.67
    assert svc._compute_support_resistance(first_day, day).resistance_levels == []

    assert svc._compute_pivot_points(full, date(2020, 1, 1)).levels == []
    assert svc._compute_pivot_points(full.iloc[:0], day).levels == []
    assert svc._compute_pivot_points(full.iloc[:0]).levels == []

    holed = full.copy()
    holed.iloc[-1, holed.columns.get_loc("high")] = float("nan")
    assert svc._compute_pivot_points(holed, day).levels == []

    # One finished row is enough, and a row whose date could not be read is never "newest".
    one = _bars({"2026-12-24": _DEC_24}, before=0)
    assert _by_name(svc._compute_pivot_points(one, day).levels) == _pivots_of(_DEC_24)
    undated = full.copy()
    undated.index = pd.DatetimeIndex([*full.index[:-1], pd.NaT])
    assert _by_name(svc._compute_pivot_points(undated, day).levels) == _pivots_of(_DEC_23)


@pytest.mark.parametrize(
    "price, resistances, supports",
    [
        (999.0, set(), {"S1", "S2", "S3"}),                    # above R3
        (1.0, {"R1", "R2", "R3"}, set()),                      # below S3
        (346.0, {"R2", "R3"}, {"S1", "S2", "S3"}),             # R1 passed, R2 not
        (344.0, {"R1", "R2", "R3"}, {"S1", "S2", "S3"}),       # between S1 and R1
    ],
)
def test_a_level_the_price_has_passed_is_not_listed(price, resistances, supports):
    bar = {"open": 344.0, "high": 345.0, "low": 343.0, "close": 344.5}
    levels = _pivots_of(bar)
    assert levels["R1"] < 346.0 < levels["R2"] and levels["S1"] < 344.0 < levels["R1"]
    svc = object.__new__(TechnicalAnalysisService)
    now = {"open": price, "high": price, "low": price, "close": price}
    frame = _bars({"2026-12-24": bar, "2026-12-28": now}, before=3)
    sr = svc._compute_support_resistance(frame, date(2026, 12, 24))
    assert set(_by_name(sr.resistance_levels)) == resistances
    assert set(_by_name(sr.support_levels)) == supports
    # The Pivot Points card above keeps all seven.
    assert len(svc._compute_pivot_points(frame, date(2026, 12, 24)).levels) == 7


def test_a_price_sitting_on_a_level_keeps_that_level():
    """Compared as shown: a price of 345.3349 prints 345.33, exactly R1's text."""
    bar = {"open": 344.0, "high": 345.0, "low": 343.0, "close": 344.5}
    levels = _pivots_of(bar)
    svc = object.__new__(TechnicalAnalysisService)
    for price, name in ((levels["R1"] + 0.0049, "R1"), (levels["S1"] - 0.0049, "S1")):
        now = {"open": price, "high": price, "low": price, "close": price}
        frame = _bars({"2026-12-24": bar, "2026-12-28": now}, before=3)
        sr = svc._compute_support_resistance(frame, date(2026, 12, 24))
        listed = {**_by_name(sr.resistance_levels), **_by_name(sr.support_levels)}
        assert listed[name] == sr.current_price == levels[name]


# ═══ U1 — the Updates card ═════════════════════════════════════════════════════

# The card as it was on screen: written Thursday Dec 24 (a half day), read on Sunday evening.
_READ_AT = datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc)
_AGE_HOURS = 81.6
_HEADLINE = "Trade truce extension boosts market, but AI and Fed policy loom"
_TRUCE = "The US and China extended their trade truce by six months, easing tariff disputes."
_SANTA = ("The market anticipates a 'Santa Claus Rally' with the S&P 500 up nearly 7% in the "
          "past week, though historical performance is mixed.")
_FED = "Concerns remain over potential Fed rate hikes and the sustainability of the AI boom."
_OUTLOOK = ("The truce offers a boost, but Fed policy and doubts about AI spending keep the "
            "market uncertain.")


class _StoppedClock(datetime):
    """The endpoint's clock, stopped at `_READ_AT`."""

    @classmethod
    def now(cls, tz=None):
        return _READ_AT if tz is None else _READ_AT.astimezone(tz)


def _hours_ago(hours) -> str:
    return (_READ_AT - timedelta(hours=hours)).isoformat()


def _story(title, hours_ago, *, tickers=()):
    slug = "".join(c for c in title.lower() if c.isalnum())[:60]
    return {
        "headline": title, "external_id": f"https://news.example/{slug}",
        "article_url": f"https://news.example/{slug}", "related_tickers": list(tickers),
        "published_at": _hours_ago(hours_ago),
    }


def _stored(hours_ago=_AGE_HOURS, *, scope=MARKET_SCOPE, headline=_HEADLINE,
            bullets=(_TRUCE, _FED, _OUTLOOK), **changes):
    """One `ai_insight_cache` row."""
    return {
        "scope": scope, "headline": headline, "bullets": list(bullets), "sentiment": "Bullish",
        "article_count": 25, "prompt_version": PROMPT_VERSION, "sources": [],
        "trigger_reason": "new_articles (25)", "generated_at": _hours_ago(hours_ago), **changes,
    }


class _News:
    def __init__(self, rows):
        self.rows = rows

    async def get_ticker_news(self, scope, **kwargs):
        return {"articles": self.rows, "cached": True}

    async def get_market_news(self, **kwargs):
        return {"articles": self.rows, "cached": True}


class _StoredRows:
    """The one query the card reader makes, over rows given here."""

    def __init__(self, rows):
        self.rows = rows

    def table(self, name):
        return self

    select = in_ = gt = lambda self, *args: self

    def execute(self):
        return SimpleNamespace(data=self.rows)


class _Cards(NewsInsightService):
    """The real reader and the real headline list, no Supabase and no Gemini."""

    def __init__(self, *rows):
        self.supabase = _StoredRows(list(rows))
        self.gemini = None
        self._cache = {}
        self._inflight = {}


def _feed(monkeypatch, stories, *rows, scope=MARKET_SCOPE):
    monkeypatch.setattr(updates_endpoint, "datetime", _StoppedClock)
    monkeypatch.setattr(updates_endpoint, "get_news_cache_service", lambda: _News(stories))
    monkeypatch.setattr(updates_endpoint, "get_news_insight_service", lambda: _Cards(*rows))
    return asyncio.run(updates_endpoint.get_updates_feed(scope=scope, limit=50, offset=0))


def _fresh(count=5, *, first=0.5):
    """`count` different market stories, one an hour."""
    return [_story(f"Fed minutes story number {i} moves the bond market", first + i)
            for i in range(count)]


def test_the_thursday_card_read_on_sunday(monkeypatch):
    """The whole picture from the report, through the real endpoint and the real reader."""
    resp = _feed(monkeypatch, _fresh(20), _stored(bullets=(_TRUCE, _SANTA, _FED, _OUTLOOK)))
    card = resp.insight
    assert card.headline == _HEADLINE and card.ai_generated is True, "the card stays"
    assert card.badge == "96h", "81 hours old is not a 24-hour summary"
    assert card.newer_stories == 20
    assert card.bullets == [_TRUCE, _FED, _OUTLOOK], "the stale index figure is gone"
    # Nothing is coming while the market is closed, so nothing may promise it.
    assert card.is_stale is False and card.refreshing is False


@pytest.mark.parametrize("hours, window", [
    (-3, 24), (0, 24), (23.9, 24), (24, 24), (24.1, 48), (48, 48), (48.1, 72), (72, 72),
    (72.1, 96), (96, 96), (97, 96), (5000, 96),
])
def test_an_age_is_covered_by_the_narrowest_window_that_reaches_it(hours, window):
    assert window_for_age(hours) == window


@pytest.mark.parametrize("scope", [MARKET_SCOPE, "PLUG"])
@pytest.mark.parametrize("hours, badge", [
    (0, "24h"), (23.9, "24h"), (24.1, "48h"), (47, "48h"), (60, "72h"), (_AGE_HOURS, "96h"),
    (97, "96h"),
])
def test_the_badge_is_never_less_than_the_cards_own_age(monkeypatch, scope, hours, badge):
    # Fresh stories about the subject: their window alone says "24h" for a card of any age.
    stories = [_story(f"Plug Power signs hydrogen deal number {i}", 1 + i, tickers=["PLUG"])
               for i in range(5)]
    resp = _feed(monkeypatch, stories, _stored(hours, scope=scope), scope=scope)
    assert resp.insight.ai_generated is True
    assert resp.insight.badge == badge


@pytest.mark.parametrize("hours, badge", [(1, "48h"), (60, "72h"), (_AGE_HOURS, "96h")])
def test_a_card_whose_own_stories_left_the_page_keeps_at_least_48h(monkeypatch, hours, badge):
    stories = [_story("Bloom Energy lands a data-centre deal", 1, tickers=["BE", "PLUG"])]
    resp = _feed(monkeypatch, stories, _stored(hours, scope="PLUG"), scope="PLUG")
    assert resp.insight.ai_generated is True
    assert resp.insight.badge == badge


@pytest.mark.parametrize("generated_at", [None, "", "  ", "last Thursday", 5, _hours_ago(-3)])
def test_a_card_without_a_usable_time_claims_no_age_and_no_count(monkeypatch, generated_at):
    resp = _feed(monkeypatch, _fresh(), _stored(generated_at=generated_at))
    assert resp.insight.badge == "24h", "the stories' window is all that is known"
    assert resp.insight.newer_stories is None


@pytest.mark.parametrize("newer", [0, 1, 2, 3, 40])
def test_the_answer_says_how_many_newer_stories_are_below(monkeypatch, newer):
    before = [_story(f"Older market story number {i} on tariffs", 31 + i) for i in range(4)]
    after = [_story(f"Newer market story number {i} on tariffs", 0.5 + i / 2)
             for i in range(newer)]
    resp = _feed(monkeypatch, after + before, _stored(30))
    assert resp.insight.newer_stories == newer
    assert resp.model_dump(mode="json")["insight"]["newer_stories"] == newer


def test_only_news_about_this_ticker_counts_for_its_card(monkeypatch):
    stories = [
        _story("Plug Power wins a hydrogen contract", 1, tickers=["PLUG"]),
        _story("Plug Power names a finance chief", 2, tickers=["PLUG"]),
        # A peer round-up, a law firm's advert and a holdings filing: in the list below, but
        # no reason to call this card old.
        _story("Bloom Energy lands a data-centre deal", 1, tickers=["BE", "PLUG"]),
        _story("Pomerantz Law Firm Investigates Claims On Behalf of Investors of Plug Power "
               "Inc. - PLUG", 1, tickers=["PLUG"]),
        _story("GAMMA Investing LLC Acquires 7,458 Shares of Plug Power Inc. $PLUG", 1,
               tickers=["PLUG"]),
    ]
    resp = _feed(monkeypatch, stories, _stored(30, scope="PLUG"), scope="PLUG")
    assert len(resp.articles) == 5
    assert resp.insight.newer_stories == 2


def test_the_headline_list_makes_no_claim_about_newer_stories(monkeypatch):
    """The list is stamped with the moment it is served, so stories dated a little ahead by a
    fast clock would count as newer than the list that shows them."""
    monkeypatch.setattr(news_insight_service, "datetime", _StoppedClock)
    resp = _feed(monkeypatch, _fresh(4, first=-1.5) + _fresh(2, first=9))
    assert resp.insight.ai_generated is False and resp.insight.badge == "Latest headlines"
    assert resp.insight.generated_at == "2026-12-28T03:00:00Z"
    assert count_newer_stories(_fresh(4, first=-1.5), resp.insight.generated_at, _READ_AT) == 2
    assert resp.insight.newer_stories is None


def test_a_card_saved_before_the_count_still_reads():
    card = AIInsightCardResponse(scope=MARKET_SCOPE, headline="h", bullets=["a", "b"])
    assert card.newer_stories is None and card.badge == "48h"


def test_odd_story_rows_are_not_counted():
    written = _hours_ago(30)
    twin = "Fed holds rates steady"
    rows = [
        _story(twin, 5), _story(twin, 6), _story("  FED holds   rates steady ", 7),
        _story("Exactly when the card was written", 30), _story("Before the card", 31),
        _story("From next week", -5), _story("A clock a little ahead", -1),
        {**_story("No date", 1), "published_at": None},
        {**_story("Unreadable date", 1), "published_at": "yesterday"},
        {**_story("No headline", 1), "headline": None}, {**_story("Blank", 1), "headline": " "},
        {}, None, "a string", 7,
    ]
    # One headline however often it was syndicated, and the one a small clock error put ahead.
    assert count_newer_stories(rows, written, _READ_AT) == 2
    assert count_newer_stories(rows, written, _READ_AT.replace(tzinfo=None)) == 2
    assert count_newer_stories([], written, _READ_AT) == 0
    assert count_newer_stories(None, written, _READ_AT) == 0
    for unknown in (None, "", "soon", _hours_ago(-0.5)):
        assert count_newer_stories(rows, unknown, _READ_AT) is None


# ── an index's move over more than one session ────────────────────────────────

def _sentences(*signs):
    """The sentences of the list whose line starts with one of ``signs``. The head of the file
    says what + - and ? mean."""
    path = Path(__file__).parent / "data" / "index_move_sentences.txt"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert all(line[:2] in ("", "# ", "##", "+ ", "- ", "? ") for line in lines), "no sign"
    return [line[2:] for line in lines if line[:1] and line[0] in signs]


_INDEX_MOVE_OVER_A_PERIOD = (_SANTA, *_sentences("+"))
_SOMETHING_ELSE = (_TRUCE, _FED, _OUTLOOK, _HEADLINE, *_sentences("-", "?"))


def test_the_list_of_sentences_is_read():
    """An empty or half-read list would pass every test below."""
    assert len(_INDEX_MOVE_OVER_A_PERIOD) > 390 and len(_SOMETHING_ELSE) > 430
    assert len(_sentences("?")) == 13, "the moves let through on purpose stay a short list"


@pytest.mark.parametrize("sentence", _INDEX_MOVE_OVER_A_PERIOD)
def test_an_index_move_over_more_than_one_session_is_found(sentence):
    assert len(index_period_moves(sentence)) == 1


@pytest.mark.parametrize("sentence", _SOMETHING_ELSE)
def test_everything_else_about_the_market_may_be_said(sentence):
    assert index_period_moves(sentence) == []


def test_only_the_sentence_that_says_it_is_returned():
    text = f"{_TRUCE} The S&P 500 is up 7% this week. The S&P 500 fell 1.2% on Tuesday."
    assert index_period_moves(text) == ["The S&P 500 is up 7% this week."]


def test_a_returned_sentence_is_cut_to_a_quotable_length():
    """It goes into a log line and into the repair prompt."""
    text = "The S&P 500 is up 7% this week, " + "and traders keep buying " * 20
    assert index_period_moves(text) == [text[:140]]


@pytest.mark.parametrize("text", [None, "", "   ", 5, 7.5, b"S&P 500 up 7% this week", [], {}])
def test_text_that_is_not_text_has_no_index_move(text):
    assert index_period_moves(text) == []


@pytest.mark.parametrize("text", [
    "S&P 500 " * 400, "up nearly " * 400 + "7%", "7% " * 1000, "the " * 800 + "S&P 500 up 7%",
    "in the past " * 300, "S&P 500 up 7%, " * 4000, "and " * 900, "(" * 3000, "a" * 100_000,
    "since " * 500, "7% in " * 500, "S&P 500 rose as " * 200,
    # Ordinary sentences: a long painted name, then a word the rules do not know. Each of them
    # held the server for 40 seconds or for good (2026-12-28).
    "The Dow Jones Industrial Average outperformed the S&P 500, gaining 1.2% for the week.",
    "The S&P 500 over the holiday-shortened week saw chip stocks climb 9%.",
    "The Dow Jones Industrial Average outshone the Nasdaq, up 2% this week.",
    "Up 1.4% in the holiday-shortened week as investors bet on rate cuts, the S&P 500 closed at a "
    "record.",
    # Words that two lists share, or that can be read as one or as two ("up to", "sell-off").
    "S&P 500 " + "up to " * 170 + "x y z v w 7% gain this week",
    "S&P 500 " + "sell-off run-up " * 60 + "x y z v w 7% gain this week",
    "up 7% this week " + "run-up sell-off " * 60 + "x S&P 500",
    "S&P 500 " + "the by at of a " * 60 + "x y z v w 7% gain this week",
    "up 7% " + "in the of on " * 70 + "x S&P 500", "up 7% " + "'s " * 300 + "x the S&P 500",
    "S&P 500 " + "'\"" * 400 + " x 7% gain this week",
    "the overall broad " * 60 + "x S&P 500 has up 7% this week",
    "7% " + "so far to a record " * 55 + "x this week, S&P 500 rose 7%",
    # A run of digits can be split in as many ways: 24 of them took three seconds.
    "S&P 500 up 7% to " + "1" * 400 + " x this week.", "S&P 500 up 7% to " + "1," * 400 + " x this week.",
    "Nikkei up 1.2% or 582.15 points to 50,731.16 from 50,149.01 on 12-25-2026 amid this week's rally",
    "Ahead of " + "a.b'c 1 " * 100 + "x this week, the S&P 500 rose 7%",
    "With " + "a left " * 150 + "this week, the S&P 500 rose 7%",
    "S&P 500 " + "is up nearly 7% in the past week " * 35,
    # An aside, a level, a mark, a high without a date.
    "S&P 500 rose as " + "x, " * 390 + "up 7% this week",
    "S&P 500 rose, helped by " + "a b c d, " * 130 + "up 7% this week",
    "S&P 500 rose as Nvidia, " + "has now still " * 80 + "up 7% this week",
    "S&P 500 up 7% to 6," + "932," * 280 + "x", "Dow 7% " + "to 6,932.05 " * 95,
    "S&P 500 posted " + "12 gains of " * 95 + "7% this week",
    "S&P 500 up 7% " + "from its low " * 90, "S&P 500 rallied " + "to end the week " * 70 + "up 7%",
], ids=lambda text: f"{text[:12]!r} x{len(text)}")
def test_a_hostile_text_costs_no_noticeable_time(text):
    """A second is far above the real cost (milliseconds): it only catches a pattern that
    runs away. (A pattern that does never comes back here: see `_words`.)"""
    started = time.perf_counter()
    index_period_moves(text)
    assert time.perf_counter() - started < 1.0


# ── the Market card: stored, written, and the headline list in its place ─────


def _served(row):
    return NewsInsightService.__new__(NewsInsightService)._row_to_card(row, market_active=False)


@pytest.mark.asyncio
async def test_every_reader_gets_the_stored_card_without_the_index_move():
    """`get_cards` is the one way to a stored card: the feed, both chat tools, the widget and
    the weekly digest read it."""
    svc = _Cards(_stored(bullets=(_TRUCE, _SANTA, _FED, _OUTLOOK)))
    cards = await svc.get_cards([MARKET_SCOPE])
    assert cards[MARKET_SCOPE]["bullets"] == [_TRUCE, _FED, _OUTLOOK]


@pytest.mark.parametrize("changes", [
    {"headline": "S&P 500 gains 7% in a week as the trade truce holds"},
    {"bullets": (_TRUCE, _FED, "The S&P 500's 7% gain this week leaves little room for bad news.")},
    {"bullets": (_SANTA, _OUTLOOK)},                     # no point would be left
])
def test_a_stored_market_card_that_cannot_lose_the_claim_is_not_shown(monkeypatch, changes):
    row = _stored(**changes)
    assert _served(row) is None
    resp = _feed(monkeypatch, _fresh(), row)
    assert resp.insight.ai_generated is False, "the newest headlines take its place"
    assert len(resp.articles) == 5


def test_a_ticker_card_is_not_touched_by_the_index_rule():
    row = _stored(1, scope="PLUG", headline="Plug Power wins a contract",
                  bullets=("Plug Power won a hydrogen contract.", "The S&P 500 is up 7% this week.",
                           "New orders matter more than ever for the company."))
    assert _served(row)["bullets"] == row["bullets"]
    assert _served({**row, "scope": MARKET_SCOPE})["bullets"] == [row["bullets"][0],
                                                                  row["bullets"][2]]


def test_the_market_headline_list_leaves_out_an_index_move_over_a_week():
    svc = NewsInsightService.__new__(NewsInsightService)
    corpus = [_story("S&P 500 Up Nearly 7% in the Past Week", 40), *_fresh(2, first=41),
              _story("S&P 500 Falls 1.2% Tuesday as Yields Climb", 44)]
    card = svc.build_fallback_card(MARKET_SCOPE, corpus, market_active=False)
    assert card["bullets"] == [r["headline"] for r in corpus[1:]]
    # The same list under a ticker follows the ticker's own rule, as before.
    twin = svc.build_fallback_card("PLUG", corpus, market_active=False)
    assert corpus[0]["headline"] in twin["bullets"]
    assert svc.build_fallback_card(MARKET_SCOPE, corpus[:1], market_active=False) is None


class _Writer:
    """Gemini, with its answers prepared."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    async def generate_json(self, **kwargs):
        self.calls.append(kwargs)
        return {"text": json.dumps(self.answers.pop(0))}


class _Generating(_Cards):
    def __init__(self, *answers):
        super().__init__()
        self.gemini = _Writer(*answers)
        self.written = []

    def _store(self, scope, card, *args, **kwargs):
        self.written.append(card)
        return True

    async def write(self, scope=MARKET_SCOPE):
        stories = [
            {"headline": "S&P 500 up nearly 7% in the past week",
             "summary": "Stocks rallied after the US and China extended their trade truce.",
             "published_at": _hours_ago(5)},
            {"headline": "Fed rate hikes and AI spending worry strategists", "summary": "",
             "published_at": _hours_ago(6)},
        ]
        return await self.generate_and_store(
            scope=scope, corpus=stories, inputset_id="iid", price_band=None,
            trigger_reason="t", quote={"changePercentage": 0.3}, market_active=True, now=_READ_AT,
        )


def _draft(*points, headline=_HEADLINE, conclusion=_OUTLOOK):
    return {"headline": headline, "points": list(points), "sentiment": "bullish",
            "conclusion": conclusion}


@pytest.mark.asyncio
@pytest.mark.parametrize("scope, told", [(MARKET_SCOPE, True), ("PLUG", False), ("BTCUSD", False)])
async def test_only_the_market_cards_writer_is_told_the_rule_beforehand(scope, told):
    """What the check finds in the headline or the takeaway costs a second model call, so the
    first instructions say it too. The other cards have a price rule of their own."""
    svc = _Generating(_draft(_TRUCE, _FED), _draft(_TRUCE, _FED))
    await svc.write(scope)
    prompt = svc.gemini.calls[0]["prompt"]
    assert ("INDEX MOVES" in prompt) is told
    if told:
        rule, price = prompt[prompt.index("- INDEX MOVES. "):].split("\nPrice context: ")
        assert "for one named day only" in rule and "on\n  the screen for days" in rule
        assert index_period_moves(rule) == [], "its own example follows it"
        assert "up 0.30% in the latest regular session" in price


@pytest.mark.asyncio
async def test_the_market_card_is_written_without_the_index_move_and_without_another_call():
    svc = _Generating(_draft(_TRUCE, _SANTA, _FED))
    card = await svc.write()
    assert card["bullets"] == [_TRUCE, _FED, _OUTLOOK]
    assert len(svc.gemini.calls) == 1 and len(svc.written) == 1
    assert "7%" not in json.dumps(svc.written[0])


@pytest.mark.asyncio
@pytest.mark.parametrize("bad, field", [
    (_draft(_SANTA), "point 1"),
    (_draft(_TRUCE, headline="S&P 500 gains 7% in a week as the trade truce holds"), "headline"),
    (_draft(_TRUCE, conclusion="The S&P 500's 7% gain this week leaves little room for bad news."),
     "conclusion"),
])
async def test_a_claim_no_edit_can_remove_costs_one_retry(bad, field):
    good = {"conclusion": _OUTLOOK} if field == "conclusion" else _draft(_TRUCE, _FED)
    svc = _Generating(bad, good)
    card = await svc.write()
    assert card["bullets"][-1] == _OUTLOOK and card["headline"] == _HEADLINE
    assert index_period_moves(" ".join([card["headline"], *card["bullets"]])) == []
    assert len(svc.gemini.calls) == 2 and len(svc.written) == 1
    note = svc.gemini.calls[1]["prompt"]
    start = note.index("The previous draft gave a stock index's percentage move")
    note = note[start:note.index("one named day is fine.", start)]
    assert f"({field})" in note
    # The figure itself is never handed back to the model.
    assert "%" not in note and "7" not in note


@pytest.mark.asyncio
@pytest.mark.parametrize("bad, again", [
    (_draft(_SANTA), _draft(_SANTA)),
    (_draft(_TRUCE, conclusion="The S&P 500's 7% gain this week leaves little room for bad news."),
     {"conclusion": "A 7% rally in the S&P 500 this week leaves little room for bad news."}),
])
async def test_a_market_card_that_repeats_the_claim_is_not_written(bad, again):
    """The card already on file keeps serving, and no third call is made."""
    svc = _Generating(bad, again)
    assert await svc.write() is None
    assert svc.written == [] and len(svc.gemini.calls) == 2
    assert svc.pop_failure_reason(MARKET_SCOPE).startswith("price_guard")


@pytest.mark.asyncio
async def test_a_ticker_card_is_written_with_its_index_line_as_before():
    line = "The S&P 500 is up 7% this week."
    svc = _Generating(_draft("Plug Power won a hydrogen contract.", line,
                             headline="Plug Power wins a contract",
                             conclusion="New orders matter more than ever for the company."))
    card = await svc.write("PLUG")
    assert line in card["bullets"] and len(svc.gemini.calls) == 1


# ═══ H2 — a trade years older than its disclosure ═════════════════════════════


def _buy(traded, disclosed="2026-12-22", **over) -> dict:
    """One House purchase, as the feed gives it."""
    return {
        "symbol": "AMZN", "type": "Purchase", "transactionDate": traded,
        "disclosureDate": disclosed, "firstName": "Lucia Kay Ms", "lastName": "McBath",
        "district": "GA07", "owner": "Spouse", "amount": "$1,001 - $15,000", **over,
    }


async def _members(*house, senate=(), read_on="2026-12-28"):
    """Who bought Amazon, as the drill-down lists it."""
    async def house_latest(limit=1000):
        return list(house)

    async def senate_latest(limit=1000):
        return list(senate)

    svc = SignalsService()
    svc.fmp = SimpleNamespace(get_house_latest=house_latest, get_senate_latest=senate_latest)
    svc._congress_registry_map = lambda: {}
    now = datetime.fromisoformat(read_on).replace(hour=3, tzinfo=timezone.utc)
    rows, _ = await svc._detail_congress_rows("AMZN", now=now)
    return rows


@pytest.mark.asyncio
async def test_a_trade_of_2020_says_its_year_on_every_app_version():
    """The row in the picture. The dates go out whole; the subtitle is what 1.0-1.05 show."""
    (row,) = await _members(_buy("2020-03-05"))
    assert row.subtitle == "Representative (GA-07) · 2020 trade"
    assert (row.transaction_date, row.disclosure_date) == ("2020-03-05", "2026-12-22")
    assert (row.amount_range, row.owner, row.action) == ("$1K – $15K", "Spouse", "BOUGHT")


@pytest.mark.asyncio
@pytest.mark.parametrize("traded, disclosed, year", [
    ("2026-12-22", "2026-12-22", None),      # the same day
    ("2026-01-05", "2026-12-22", None),      # this year
    ("2025-12-23", "2026-12-22", None),      # last year, but less than a year ago
    ("2025-12-22", "2026-12-22", None),      # exactly one year
    ("2025-12-21", "2026-12-22", "2025"),    # one day more
    ("2024-02-29", "2025-02-28", None),      # a leap day: the year is not over yet
    ("2024-02-29", "2025-03-01", "2024"),
    ("2012-04-04", "2026-12-22", "2012"),
])
async def test_the_year_is_named_only_past_one_year(traded, disclosed, year):
    (row,) = await _members(_buy(traded, disclosed), read_on=disclosed)
    note = f" · {year} trade" if year else ""
    assert row.subtitle == "Representative (GA-07)" + note
    assert (row.transaction_date, row.disclosure_date) == (traded, disclosed)


@pytest.mark.asyncio
async def test_the_note_follows_every_kind_of_role():
    senator = _buy("2023-05-10", district="KY", firstName="Ann", lastName="Senator")
    no_district = _buy("2023-05-10", district=None, firstName="Bo", lastName="Nodistrict")
    rows = await _members(no_district, senate=[senator, {**no_district, "lastName": "Other"}])
    assert sorted(r.subtitle for r in rows) == [
        "Representative · 2023 trade", "Senator (KY) · 2023 trade", "Senator · 2023 trade"]


@pytest.mark.asyncio
@pytest.mark.parametrize("traded", [
    None, "", "not a date", "03/05/2020", 20200305, float("nan"), ["2020-03-05"],
    "0001-01-01",       # how the feed writes a missing or mistyped day
    "2062-03-05",       # a mistyped year
    "2026-12-23",       # the day after it was disclosed
])
async def test_a_trade_date_that_cannot_be_right_is_left_out(traded):
    """With its year on screen a wrong date is a false statement; before, "0001-01-01" read as
    "Traded Jan 1"."""
    (row,) = await _members(_buy(traded))
    assert row.transaction_date is None and row.disclosure_date == "2026-12-22"
    assert row.subtitle == "Representative (GA-07)"


@pytest.mark.asyncio
async def test_a_feed_without_disclosure_days_names_no_year():
    """Nothing says how late the trade was disclosed, so nothing is claimed about it."""
    (row,) = await _members(_buy("2020-03-05", "unknown"))
    assert row.subtitle == "Representative (GA-07)"
    assert (row.transaction_date, row.disclosure_date) == ("2020-03-05", None)


@pytest.mark.asyncio
async def test_a_filing_with_several_buys_shows_the_newest_one():
    """The real filing of Dec 22, 2026 lists buys of one stock from 2019 to 2026. Taking the
    first line would call them all "2020 trade"."""
    lines = [_buy("2020-03-05"), _buy("2026-07-07", amount="$15,001 - $50,000"),
             _buy("2022-03-14"), _buy("2062-01-01"), _buy("0001-01-01"), _buy(None)]
    for turn in range(len(lines)):
        (row,) = await _members(*lines[turn:], *lines[:turn])
        assert row.transaction_date == "2026-07-07" and row.amount_range == "$15K – $50K"
        assert row.subtitle == "Representative (GA-07)"


@pytest.mark.asyncio
async def test_the_newest_filing_still_wins_over_a_newer_trade():
    older_filing, newer_filing = _buy("2026-12-01", "2026-12-05"), _buy("2020-03-05")
    for house in ([older_filing, newer_filing], [newer_filing, older_filing]):
        (row,) = await _members(*house)
        assert (row.transaction_date, row.disclosure_date) == ("2020-03-05", "2026-12-22")
        assert row.subtitle.endswith(" · 2020 trade")


@pytest.mark.asyncio
async def test_of_two_buys_on_one_day_the_first_line_stays():
    (row,) = await _members(_buy("2026-07-07", amount="$1,001 - $15,000"),
                            _buy("2026-07-07", amount="$15,001 - $50,000"))
    assert row.amount_range == "$1K – $15K"
