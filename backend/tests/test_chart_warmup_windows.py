"""Indicator warm-up and window completeness for the shared chart fetcher (plan B3).

  * intraday: ≥ 210 bars of warm-up before the range at every pageable bar size (a flat
    7 days left MA(200) blank on 15m/30m/1h), while 5min keeps its 7-day window; the 1D
    1-minute chart names its sessions instead (`one_minute_chart_days`, 2026-12-22, tested in
    test_one_minute_extended_read.py) and never reaches `_intraday_warmup_from`;
  * stock 5Y monthly is no longer cut at FMP's 5,000-row cap (MA(200) needs ~22 years);
  * a weekly/monthly chart's OLDEST bucket is complete (bucketed from the full daily
    history, then windowed — never from a mid-week window start);
  * crypto 1W carries ≥ 199 hourly warm-up bars; crypto weekly is bucketed from the full
    730-day series; the detail, the light chart route and the shared fetcher draw the
    SAME rows;
  * FRED commodities read 12,000 observations (CL/NG back to their first print).

Hermetic: fake FMP / CoinGecko / FRED clients only.
"""

from __future__ import annotations

import asyncio
import time
from datetime import date, datetime, timedelta, timezone

import pytest

from app.services import chart_helper as CH
from app.services import price_history_service as PH
from app.utils.market_hours import US_MARKET_EARLY_CLOSES, is_trading_day

# Bars per session, written out independently of `chart_helper._session_bars`.
_REGULAR = {"15min": 26, "30min": 13, "1hour": 7}
_REGULAR_EARLY = {"15min": 14, "30min": 7, "1hour": 4}
_EXTENDED = {"15min": 64, "30min": 32, "1hour": 16}
_EXTENDED_EARLY = {"15min": 52, "30min": 26, "1hour": 13}


def _bars_between(start: date, end: date, interval: str, extended: bool) -> int:
    """Bars FMP serves for sessions in [start, end)."""
    total, d = 0, start
    while d < end:
        if is_trading_day(d):
            early = (d.year, d.month, d.day) in US_MARKET_EARLY_CLOSES
            table = (_EXTENDED_EARLY if early else _EXTENDED) if extended else (
                _REGULAR_EARLY if early else _REGULAR)
            total += table[interval]
        d += timedelta(days=1)
    return total


@pytest.fixture(autouse=True)
def _fresh_history_service(monkeypatch):
    monkeypatch.setattr(PH, "_service", None)


@pytest.mark.parametrize("interval", ["15min", "30min", "1hour"])
@pytest.mark.parametrize("extended", [False, True])
@pytest.mark.parametrize("range_start", [
    date(2026, 10, 17),   # a Saturday (1D's "today - 3 days" lands anywhere)
    date(2026, 11, 30),   # just after Thanksgiving and its half-day
    date(2026, 12, 28),   # just after the Christmas Eve half-day
    date(2027, 1, 4),     # over the New Year closure
])
def test_intraday_warmup_holds_210_bars_before_the_range(interval, extended, range_start):
    start = CH._intraday_warmup_from(range_start, interval, extended)
    assert start <= range_start - timedelta(days=7), "the 7-day floor was dropped"
    bars = _bars_between(start, range_start, interval, extended)
    assert bars >= 210, f"{interval} ext={extended}: only {bars} warm-up bars"


def test_the_five_minute_interval_keeps_its_seven_day_window():
    for start in (date(2026, 10, 17), date(2026, 11, 30), date(2026, 12, 28)):
        assert CH._intraday_warmup_from(start, "5min", False) == start - timedelta(days=7)


@pytest.mark.asyncio
@pytest.mark.parametrize("extended", [False, True])
async def test_the_one_minute_chart_never_takes_the_warmup_window(monkeypatch, extended):
    """1min is offered on 1D only, and that window is `one_minute_chart_days`: no 7-day
    floor (FMP answers a 1-minute request with three calendar days, 2026-12-22)."""
    def _refuse(*a, **k):
        raise AssertionError("the 1D 1-minute chart reached _intraday_warmup_from")

    monkeypatch.setattr(CH, "_intraday_warmup_from", _refuse)
    monkeypatch.setattr(CH, "_now_et", lambda: datetime(2026, 12, 23, 12, 0, tzinfo=CH.ET))
    fmp = _RecordingIntraday()
    await CH.fetch_chart_data(fmp, "NVDA", "1D", "1min", extended_hours=extended)
    assert fmp.calls and all(c.get("interval") == "1min" for c in fmp.calls)
    assert min(c["from_date"] for c in fmp.calls) >= "2026-12-21"


class _RecordingIntraday:
    def __init__(self):
        self.calls = []

    async def get_intraday_prices(self, symbol, **kw):
        self.calls.append(kw)
        return []


_BAR_MINUTES = {"5min": 5, "15min": 15, "30min": 30, "1hour": 60}


class _CappedIntraday:
    """FMP `historical-chart` as probed live (2026-10-21): every session's bars in
    [from, to], but a request reaching further back than `cap` days from `to` is answered
    with its NEWEST part only — silently, no error."""

    def __init__(self, cap=None, first_day=None):
        self.cap = dict(CH.FMP_INTRADAY_SPAN_DAYS if cap is None else cap)
        self.first_day = first_day
        self.calls = []

    async def get_intraday_prices(self, symbol, **kw):
        self.calls.append(kw)
        interval = kw["interval"]
        to = date.fromisoformat(kw["to_date"])
        frm = max(date.fromisoformat(kw["from_date"]), to - timedelta(days=self.cap[interval]))
        if self.first_day is not None:
            frm = max(frm, self.first_day)
        step = _BAR_MINUTES[interval]
        open_m, close_m = (4 * 60, 20 * 60) if kw.get("extended") else (9 * 60 + 30, 16 * 60)
        out, d = [], frm
        while d <= to:
            if is_trading_day(d):
                for m in range(open_m, close_m, step):
                    out.append({"date": f"{d.isoformat()} {m // 60:02d}:{m % 60:02d}:00",
                                "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5,
                                "volume": 10.0})
            d += timedelta(days=1)
        return list(reversed(out))


def _missing_sessions(rows) -> list:
    """Trading days between the first and last bar that have no bar at all."""
    days = sorted({r["date"][:10] for r in rows})
    first, last = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
    have, missing, d = set(days), [], first
    while d <= last:
        if is_trading_day(d) and d.isoformat() not in have:
            missing.append(d.isoformat())
        d += timedelta(days=1)
    return missing


@pytest.mark.asyncio
@pytest.mark.parametrize("range_code,interval,max_calls", [
    ("1W", "5min", 4), ("1W", "15min", 1), ("1W", "30min", 2), ("1W", "1hour", 1),
    ("1D", "15min", 1), ("1D", "1hour", 1),
])
async def test_the_chart_receives_its_warmup_through_fmps_request_cap(range_code, interval,
                                                                     max_calls):
    """The warm-up must ARRIVE, not merely be asked for: FMP answers one request with at
    most `FMP_INTRADAY_SPAN_DAYS` of bars, so a 1W 5-minute chart (17 days) used to get 7
    and a 1W 30-minute chart (~36 days) 28 — the MA(200) never drew and RSI/MACD carried
    their seed error into the visible week. Longer windows are stitched, with no hole."""
    fmp = _CappedIntraday()
    rows = await CH.fetch_chart_data(fmp, "NVDA", range_code, interval)
    range_start = CH.compute_date_range(range_code)[0]
    warmup = [r for r in rows if r["date"] < range_start]
    assert len(warmup) >= 210, f"{range_code} {interval}: only {len(warmup)} warm-up bars arrived"
    assert _missing_sessions(rows) == [], "a stitched read left a session out"
    stamps = [r["date"] for r in rows]
    assert stamps == sorted(stamps) and len(set(stamps)) == len(stamps), "unsorted or repeated bars"
    assert len(fmp.calls) <= max_calls, f"{len(fmp.calls)} FMP requests"
    for call in fmp.calls:
        span = (date.fromisoformat(call["to_date"]) - date.fromisoformat(call["from_date"])).days
        assert span <= CH.FMP_INTRADAY_SPAN_DAYS[interval], "a request asked past FMP's cap"


@pytest.mark.asyncio
async def test_the_one_day_chart_still_makes_one_request():
    """1D draws only the latest session; FMP's 7-day answer already carries its warm-up."""
    fmp = _CappedIntraday()
    rows = await CH.fetch_chart_data(fmp, "NVDA", "1D", "5min")
    assert len(fmp.calls) == 1
    last_day = rows[-1]["date"][:10]
    assert len([r for r in rows if r["date"][:10] < last_day]) >= 210


@pytest.mark.asyncio
async def test_a_stitched_read_stops_at_a_listing_inside_the_window():
    """A young listing has no bars before its first day: the read must end there (one
    extra request to confirm), never loop."""
    listing = date.today() - timedelta(days=12)
    fmp = _CappedIntraday(first_day=listing)
    rows = await CH.fetch_chart_data(fmp, "NEWCO", "1W", "5min")
    assert rows and rows[0]["date"][:10] >= listing.isoformat()
    assert len(fmp.calls) <= 3
    assert _missing_sessions(rows) == []


# ── PERF-3 (2026-12-21): a stitched read's CLOSED requests are shared ─────────────

def _today_et() -> date:
    from app.utils.market_hours import ET
    return datetime.now(timezone.utc).astimezone(ET).date()


async def _span(fmp, *, interval="5min", days=17, extended=False):
    today = _today_et()
    return await CH._fetch_intraday_span(
        fmp, "NVDA", interval, (today - timedelta(days=days)).isoformat(), today.isoformat(),
        extended,
    )


@pytest.mark.asyncio
async def test_a_refresh_re_reads_only_the_newest_request_of_a_stitched_window():
    """A 1W 5-minute chart is three FMP requests; the open screen re-reads it every
    30 s. Only the request reaching today can change: the older ones are shared until
    the close cycle turns, so a refresh costs one call instead of three."""
    fmp = _CappedIntraday()
    first = await _span(fmp)
    cold = len(fmp.calls)
    assert cold >= 2, "the fixture must need a stitched read"
    second = await _span(fmp)
    assert len(fmp.calls) == cold + 1, f"{len(fmp.calls) - cold} requests on a refresh"
    assert fmp.calls[-1]["to_date"] == _today_et().isoformat(), "the newest request is live"
    assert second == first, "a cached request changed the stitched rows"
    second[0]["close"] = -1.0
    assert (await _span(fmp))[0]["close"] == 1.5, "a caller's edit leaked into the cache"


@pytest.mark.asyncio
async def test_a_closed_request_is_keyed_on_session_and_interval():
    fmp = _CappedIntraday()
    await _span(fmp)
    base = len(fmp.calls)
    await _span(fmp, extended=True)
    assert len(fmp.calls) == base * 2, "an extended read must never reuse a regular one"


@pytest.mark.asyncio
async def test_the_close_cycle_turning_drops_the_closed_requests(monkeypatch):
    fmp = _CappedIntraday()
    await _span(fmp)
    cold = len(fmp.calls)
    later = PH.current_close_cycle_start() + timedelta(days=1)
    monkeypatch.setattr(PH, "current_close_cycle_start", lambda now=None: later)
    await _span(fmp)
    assert len(fmp.calls) == cold * 2, "a split re-adjusts at a close: re-read after it"


@pytest.mark.parametrize("et_wall,expect_minutes", [
    ("2026-12-21 18:30", 9 * 60 + 30),     # after the close → the next 04:00
    ("2026-12-21 03:59", 1),               # just before pre-market
    ("2026-12-21 04:00", 5 * 60 + 30),     # at 04:00 → the 09:30 open
    ("2026-12-21 09:29", 1),
    ("2026-12-21 09:30", 18 * 60 + 30),    # at the open → tomorrow's 04:00
    ("2026-03-08 01:00", 2 * 60),          # spring forward: 01:00 → 04:00 is two real hours
    ("2026-11-01 01:30", 3 * 60 + 30),     # fall back: 01:30 EDT → 04:00 EST is 3.5 h
])
def test_a_closed_chunk_never_lives_across_a_session_start(et_wall, expect_minutes):
    """A split's ex-date adjustment lands before a session: a closed chunk read before it
    must not sit unadjusted beside the live newest request (a cliff at the 1W seam)."""
    from app.utils.market_hours import ET
    naive = datetime.strptime(et_wall, "%Y-%m-%d %H:%M")
    now = naive.replace(tzinfo=ET)
    if et_wall == "2026-11-01 01:30":
        now = now.replace(fold=0)   # the first 01:30 (EDT)
    got = PH._seconds_until_session_boundary(now.astimezone(timezone.utc))
    assert got == pytest.approx(expect_minutes * 60, abs=1), (et_wall, got / 60)


@pytest.mark.asyncio
async def test_a_closed_chunk_is_re_read_once_a_session_starts(monkeypatch):
    fmp = _CappedIntraday()
    await _span(fmp)
    cold = len(fmp.calls)
    await _span(fmp)
    assert len(fmp.calls) == cold + 1, "inside one session the closed requests are shared"
    # A new client is a new key (`_client_token`), so nothing above is reused.
    monkeypatch.setattr(PH, "_seconds_until_session_boundary", lambda now=None: -1.0)
    fmp2 = _CappedIntraday()
    await _span(fmp2)
    cold2 = len(fmp2.calls)
    await _span(fmp2)
    assert len(fmp2.calls) == 2 * cold2, "a chunk outlived the session start"


class _SlowIntraday(_CappedIntraday):
    """Each read takes `delay` seconds."""

    def __init__(self, delay):
        super().__init__()
        self.delay = delay

    async def get_intraday_prices(self, symbol, **kw):
        await asyncio.sleep(self.delay)
        return await super().get_intraday_prices(symbol, **kw)


class _CrossingIntraday(_CappedIntraday):
    """The first read of a closed request is in flight while a session starts: the clock
    passes the boundary before it answers (`crossed` names that request)."""

    def __init__(self):
        super().__init__()
        self.crossed = None

    async def get_intraday_prices(self, symbol, **kw):
        if kw["to_date"] < _today_et().isoformat() and self.crossed is None:
            await asyncio.sleep(0.02)
            self.crossed = (kw["from_date"], kw["to_date"])
        return await super().get_intraday_prices(symbol, **kw)


@pytest.mark.asyncio
async def test_a_read_in_flight_across_a_session_start_is_not_kept(monkeypatch):
    """The deadline is the boundary as it stood when the read STARTED: a read begun at
    03:59:59.99 ET that answers after 04:00 must not be stored with the next boundary's
    5.5 h life (fix-pass review round 3, FP-BACKEND-2). Before the crossing the helper
    says 10 ms; after it, the NEXT boundary, as the real one does."""
    fmp = _CrossingIntraday()
    monkeypatch.setattr(PH, "_seconds_until_session_boundary",
                        lambda now=None: 5.5 * 3600 if fmp.crossed else 0.01)
    await _span(fmp)
    assert fmp.crossed is not None
    await _span(fmp)
    reads = [c for c in fmp.calls if (c["from_date"], c["to_date"]) == fmp.crossed]
    assert len(reads) == 2, "a chunk read across 04:00 was kept for the next session"


@pytest.mark.asyncio
async def test_a_read_well_before_a_session_start_is_still_shared(monkeypatch):
    """The twin: with the boundary hours away, the same slow read is kept and shared."""
    monkeypatch.setattr(PH, "_seconds_until_session_boundary", lambda now=None: 3 * 3600.0)
    fmp = _SlowIntraday(0.02)
    await _span(fmp)
    cold = len(fmp.calls)
    await _span(fmp)
    assert len(fmp.calls) == cold + 1, "the closed requests must still be shared"


class _FlakyOlder(_CappedIntraday):
    """The first read of any request that ends before today fails (FMP error body)."""

    def __init__(self):
        super().__init__()
        self.failed = False

    async def get_intraday_prices(self, symbol, **kw):
        if kw["to_date"] < _today_et().isoformat() and not self.failed:
            self.failed = True
            self.calls.append(kw)
            return {"Error Message": "upstream"}
        return await super().get_intraday_prices(symbol, **kw)


@pytest.mark.asyncio
async def test_a_failed_or_empty_closed_request_is_never_cached():
    fmp = _FlakyOlder()
    short = await _span(fmp)
    calls = len(fmp.calls)
    whole = await _span(fmp)
    assert len(whole) > len(short), "the failed older request must be re-read"
    assert len(fmp.calls) > calls + 1

    empty = _CappedIntraday(first_day=_today_et() + timedelta(days=30))
    await _span(empty)
    n = len(empty.calls)
    await _span(empty)
    assert len(empty.calls) == 2 * n, "an empty answer was cached"


@pytest.mark.asyncio
async def test_the_paged_history_window_is_not_cached_twice():
    """`_intraday_window` caches a whole window itself; its stitched read must not also
    park every closed request in the same byte budget."""
    import inspect
    src = inspect.getsource(PH.PriceHistoryService._intraday_window)
    code = "\n".join(line.split("#")[0] for line in src.splitlines())
    assert "cache_closed=False" in code


def test_the_recorded_caps_are_the_probed_ones():
    """Measured live 2026-10-21 (`scripts/probe_fmp_intraday_depth.py`); 1min measured live
    2026-12-22 (a request answers [to − 2, to]). Changing one without a new probe is a guess
    about FMP."""
    assert CH.FMP_INTRADAY_SPAN_DAYS == {
        "1min": 2, "5min": 7, "15min": 42, "30min": 28, "1hour": 89}


@pytest.mark.asyncio
async def test_the_five_minute_chart_window_is_unchanged():
    fmp = _RecordingIntraday()
    await CH.fetch_chart_data(fmp, "NVDA", "1D", "5min")
    range_start = date.fromisoformat(CH.compute_date_range("1D")[0])
    assert fmp.calls[-1]["from_date"] == (range_start - timedelta(days=7)).isoformat()


# ── stock weekly / monthly come from the full settled history ────────────────

class _PagedDaily:
    """A weekday history ending yesterday, newest first, 5,000 rows a page."""

    def __init__(self, years: float, volume=1.0):
        end = datetime.now(timezone.utc).date() - timedelta(days=1)
        n = int(years * 261)
        days, d = [], end
        while len(days) < n:
            if d.weekday() < 5:
                days.append(d)
            d -= timedelta(days=1)
        days.reverse()
        self.rows = [{"date": x.isoformat(), "open": 10.0 + i % 9, "high": 20.0, "low": 5.0,
                      "close": 11.0 + i % 9, "volume": volume} for i, x in enumerate(days)]
        self.calls = []

    async def get_historical_prices(self, symbol, from_date=None, to_date=None):
        self.calls.append((from_date, to_date))
        rows = [r for r in self.rows if (from_date or "") <= r["date"] <= (to_date or "9999")]
        return list(reversed(rows[-5000:]))


@pytest.mark.asyncio
async def test_five_year_monthly_is_not_cut_at_the_row_cap():
    fmp = _PagedDaily(26)                      # ~6,800 rows: two FMP pages
    bars = await CH.fetch_chart_data(fmp, "AAPL", "5Y", "monthly")
    window_start = CH.compute_date_range("5Y")[0]
    warmup = [b for b in bars if b["date"] < window_start]
    assert len(warmup) >= 200, f"only {len(warmup)} monthly bars before the 5Y window"
    assert len(fmp.calls) == 2, fmp.calls


@pytest.mark.asyncio
async def test_the_overview_five_year_monthly_chart_is_the_same_untruncated_series():
    """`/overview` builds non-daily ranges through the same fetcher."""
    from app.services.stock_overview_service import StockOverviewService
    from tests._price_fakes import PriceFromFMPFake

    fmp = _PagedDaily(26)
    svc = StockOverviewService.__new__(StockOverviewService)
    svc.fmp = fmp
    svc.price = PriceFromFMPFake(fmp)
    vol = await svc._get_volatile("AAPL", "5Y", "monthly", False)
    window_start = CH.compute_date_range("5Y")[0]
    assert len([b for b in vol["chart_data"] if b["date"] < window_start]) >= 200


@pytest.mark.asyncio
@pytest.mark.parametrize("range_code,interval", [("1Y", "weekly"), ("6M", "weekly"),
                                                 ("2Y", "monthly")])
async def test_the_oldest_bucket_on_the_chart_is_complete(range_code, interval):
    fmp = _PagedDaily(12, volume=1.0)          # every session's volume is 1
    bars = await CH.fetch_chart_data(fmp, "AAPL", range_code, interval)
    first = date.fromisoformat(bars[0]["date"])
    if interval == "weekly":
        bucket_start = first - timedelta(days=first.weekday())
        bucket_end = bucket_start + timedelta(days=6)
    else:
        bucket_start = first.replace(day=1)
        bucket_end = first
    sessions = [r for r in fmp.rows if bucket_start.isoformat() <= r["date"] <= bucket_end.isoformat()]
    assert bars[0]["volume"] == float(len(sessions)), (
        f"the first {interval} bucket holds {bars[0]['volume']} of its {len(sessions)} sessions"
    )
    assert bars[0]["open"] == sessions[0]["open"], "the bucket's open is not its first session's"


# ── crypto ───────────────────────────────────────────────────────────────────

class _CGStub:
    """`_cg_history`: hourly points for `days` (intraday) or one daily row per day."""

    def __init__(self, daily_start_offset: int = 0):
        self.calls = []
        self.now = datetime.now(timezone.utc).replace(minute=11, second=0, microsecond=0)
        # Days the daily series starts AFTER the 730-day cap (0-2 still reads as capped).
        self.daily_start_offset = daily_start_offset

    @staticmethod
    def _history_days_cap():
        return 730

    async def _cg_history(self, symbol, days, *, intraday=False):
        self.calls.append((symbol, days, intraday))
        if intraday:
            return [{"date": (self.now - timedelta(hours=h)).strftime("%Y-%m-%d %H:%M:%S"),
                     "close": 60_000.0 + h * 3.7, "volume": 9.0} for h in range(days * 24, -1, -1)]
        today = self.now.date()
        return [{"date": (today - timedelta(days=k)).isoformat(), "close": 50_000.0 + k * 1.3,
                 "volume": 7.0}
                for k in range(min(days, 730) - self.daily_start_offset, -1, -1)]


@pytest.mark.asyncio
async def test_crypto_one_week_carries_199_warmup_bars(monkeypatch):
    from app.services import crypto_service as cs

    stub = _CGStub()
    monkeypatch.setattr(cs, "get_crypto_service", lambda: stub)
    rows = await CH._fetch_crypto_chart_data("BTCUSD", "1W", "1hour")
    visible_from = (stub.now - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    warmup = [r for r in rows if r["date"] < visible_from]
    assert len(warmup) >= 199, len(warmup)
    assert stub.calls[-1] == ("BTC", 16, True)


@pytest.mark.asyncio
async def test_crypto_weekly_is_bucketed_from_the_whole_capped_series(monkeypatch):
    from app.services import crypto_service as cs

    # Start the capped series mid-week whatever weekday today is, so its first week is
    # PARTIAL — the case the drop exists for (a Monday start would make it vacuous).
    today = datetime.now(timezone.utc).date()
    offset = next(k for k in (0, 1, 2) if (today - timedelta(days=730 - k)).weekday() != 0)
    stub = _CGStub(daily_start_offset=offset)
    monkeypatch.setattr(cs, "get_crypto_service", lambda: stub)
    weekly = await CH._fetch_crypto_chart_data("BTCUSD", "3M", "weekly")
    assert stub.calls[-1] == ("BTC", 730, False)
    assert len(weekly) >= 100, f"{len(weekly)} weekly bars from 730 days"
    first = date.fromisoformat(weekly[0]["date"])
    assert weekly[0]["volume"] == 7.0 * 7, "the oldest weekly bucket is incomplete"
    assert first.weekday() == 6, "a complete crypto week ends on Sunday"


@pytest.fixture
def crypto_svc(monkeypatch):
    """A real CryptoService with every collaborator stubbed (the
    `test_crypto_chart_interval_honoured` fixture), sharing one `_CGStub` series."""
    from app.services import crypto_service as cs

    cs._cache.clear()
    monkeypatch.setattr(cs, "get_supabase", lambda: None, raising=True)
    monkeypatch.setattr(cs, "get_fmp_client", lambda: None, raising=True)
    svc = cs.CryptoService()
    stub = _CGStub()

    async def fake_fundamentals(symbol):
        return {"id": "bitcoin", "name": "Bitcoin",
                "market_data": {"current_price": {"usd": 60_000.0}, "circulating_supply": 1.0,
                                "total_supply": 1.0, "max_supply": 1.0}}

    async def _none(*a, **k):
        return []

    async def fake_band(symbol):
        return (None, None)

    monkeypatch.setattr(svc, "_cg_history", stub._cg_history)
    monkeypatch.setattr(svc, "_get_coin_fundamentals", fake_fundamentals)
    monkeypatch.setattr(svc, "_cg_related_quotes", _none)
    monkeypatch.setattr(svc, "_cg_52_week_band", fake_band)
    monkeypatch.setattr(svc, "_build_snapshots", _none)

    class _NoFMP:
        async def get_historical_prices(self, *a, **k):
            return []

    svc.fmp = _NoFMP()
    monkeypatch.setattr(cs, "get_crypto_service", lambda: svc)
    yield svc
    cs._cache.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("range_code,interval", [("1W", "1hour"), ("3M", "daily"),
                                                 ("1Y", "weekly"), ("2Y", "monthly"),
                                                 ("1D", "5min")])
async def test_the_three_crypto_surfaces_draw_identical_rows(crypto_svc, range_code, interval):
    detail = await crypto_svc.get_crypto_detail("BTC", chart_range=range_code, interval=interval)
    light = await crypto_svc.get_crypto_chart("BTC", chart_range=range_code, interval=interval)
    shared = await CH._fetch_crypto_chart_data(
        "BTCUSD", range_code, CH.resolve_interval(range_code, interval)
    )
    assert detail.chart_data, f"{range_code} {interval} drew nothing"
    assert detail.chart_data == light["prices"] == shared


# ── FRED ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_fred_commodities_read_twelve_thousand_observations(monkeypatch):
    from app.integrations import fred
    from app.services import commodity_service as CS

    assert CS._FRED_OBSERVATION_LIMIT == 12000
    seen = []

    class _Fred:
        is_configured = True

        async def get_observations(self, series_id, limit=None, **kw):
            seen.append((series_id, limit))
            return []

    monkeypatch.setattr(fred, "get_fred_client", lambda: _Fred())
    svc = CS.CommodityService.__new__(CS.CommodityService)
    await svc._fred_observations("DCOILWTICO")
    assert seen == [("DCOILWTICO", 12000)]
