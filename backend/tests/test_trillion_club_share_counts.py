"""The club's market values rest on the company's own share count (``trillion_club/share_counts.py``).

FMP's market-cap history is a price times a share count it never states. On 2026-12-24 the club
showed Berkshire at $2.17T (3,700M shares, it has 2,126M), Meta at $2.17T (2,946M against 2,556M)
and Tesla at $1.28T (3,240M against 3,953M). The share counts below are the real ones of that day
(FMP's rows, SEC's cover pages); the prices are made up.

``World`` answers for FMP, the app's price service and SEC. Every run goes through the real
``jobs.run_daily``. No network.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence, Tuple, Union

import pytest

import app.database as database
from app.integrations.fmp import FMPClient, FMPRateLimitException, FMPUnavailableException
from app.integrations.sec_edgar import SECConfigException, SECEdgarClient, SECUnavailableException
from app.services.price_service import PriceService
from app.services.trillion_club import jobs as J
from app.services.trillion_club import share_counts as SC

BACKEND = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)      # 07:00 ET, the run that wrote them
TODAY, LAST = date(2026, 12, 25), date(2026, 12, 24)
#: The day of the value each row still holds, written by the run before this one.
STORED_ON, STAMP = date(2026, 12, 21), "2026-12-22T12:00:00+00:00"
AS_SENT = "the cap FMP sent for STORED_ON"
M, T = 1e6, 1e12


def weekdays(n: int, end: date = LAST) -> list:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


DAYS = weekdays(260)
#: Quarter ends whose statement FMP has on the day of the run, newest first.
QUARTERS = (date(2026, 9, 30), date(2026, 6, 30), date(2026, 3, 31), date(2025, 12, 31), date(2025, 9, 30))

Count = Union[float, Callable[[date], float]]


@dataclass
class Listed:
    """One listed company as the three sources see it."""

    symbol: str
    price: float                                      # its close of LAST; other days wobble around it
    fmp: Count                                        # shares behind FMP's cap of a day
    now: Optional[float]                              # shares behind the app's current cap
    statements: Sequence[float] = ()                  # the average count per QUARTERS
    cover: Optional[Dict[str, float]] = None          # SEC cover pages {day: shares}; None = 404
    days: Sequence[date] = tuple(DAYS)
    caps: Optional[Dict[date, float]] = None          # caps FMP sent instead, by day
    moved: float = 1.0                                # the price now, against the close of LAST
    wobble: float = 0.01

    def close(self, day: date) -> float:
        return round(self.price * (1 + ((day - LAST).days % 7) * self.wobble), 4)

    def cap(self, day: date) -> float:
        if self.caps and day in self.caps:
            return self.caps[day]
        return float(round(self.close(day) * (self.fmp(day) if callable(self.fmp) else self.fmp)))


class World:
    def __init__(self, *listed: Listed):
        self.of = {c.symbol: c for c in listed}
        self.calls: list = []
        self.fail: Dict[Tuple[str, str], Any] = {}    # (read, symbol) -> exception, or rows to send
        self.no_feed: frozenset = frozenset()
        self.no_close: frozenset = frozenset()        # the app has no stored close for these

    def _ask(self, read: str, symbol: str) -> Any:
        self.calls.append((read, symbol))
        answer = self.fail.get((read, symbol))
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def asked(self, *reads: str) -> list:
        return [c for c in self.calls if c[0] in (reads or ("prices", "statements", "sec"))]

    # FMP
    async def get_historical_market_cap(self, symbol, from_date=None, to_date=None, limit=500):
        rows = self._ask("history", symbol)
        c = self.of[symbol]
        return rows if rows is not None else [
            {"symbol": symbol, "date": d.isoformat(), "marketCap": c.cap(d)} for d in reversed(c.days)][:limit]

    async def get_historical_prices(self, symbol, from_date=None, to_date=None):
        rows = self._ask("prices", symbol)
        assert date.fromisoformat(from_date) <= DAYS[0] and to_date == TODAY.isoformat()
        c = self.of[symbol]
        return rows if rows is not None else [
            {"symbol": symbol, "date": d.isoformat(), "close": c.close(d)} for d in reversed(c.days)]

    async def get_income_statement(self, symbol, period="annual", limit=10):
        rows = self._ask("statements", symbol)
        assert (period, limit) == ("quarter", J.STATEMENT_QUARTERS)
        return rows if rows is not None else [
            {"symbol": symbol, "date": q.isoformat(), "weightedAverageShsOut": average}
            for q, average in zip(QUARTERS, self.of[symbol].statements)]

    # the app's price service
    async def get_quotes_checked(self, symbols):
        self.calls.append(("quotes", tuple(symbols)))
        out = {}
        for s in symbols:
            c = self.of[s]
            if s not in self.no_feed:
                price = c.close(LAST) * c.moved
                out[s] = {"symbol": s, "price": price, "marketCap": c.now and c.now * price}
        return out, self.no_feed

    async def get_close_snapshots(self, symbols):
        return {s: {"close": self.of[s].close(LAST), "previous_close": None, "trade_date": LAST.isoformat()}
                for s in symbols if s not in self.no_close}

    # SEC
    async def get_company_concept(self, cik, tag, taxonomy="us-gaap"):
        assert (tag, taxonomy) == ("EntityCommonStockSharesOutstanding", "dei")
        [c] = [c for c in self.of.values() if cik_of(c.symbol) == cik]
        self._ask("sec", c.symbol)
        return None if c.cover is None else cover_page(c.cover)


def cover_page(counts: Dict[str, float]) -> Dict[str, Any]:
    return {"units": {"shares": [
        {"end": day, "val": count, "filed": (date.fromisoformat(day) + timedelta(days=7)).isoformat(),
         "form": "10-Q"} for day, count in counts.items()]}}


def cik_of(symbol: str) -> str:
    return f"{sum(ord(ch) * 7 ** i for i, ch in enumerate(symbol)):010d}"


def price_rows(c: Listed, *, without: Sequence[date] = (), also: Sequence[Tuple[date, float]] = ()) -> list:
    """FMP's daily prices of ``c`` less the days in ``without``, then the ``(day, price)`` rows in ``also``."""
    return [{"symbol": c.symbol, "date": d.isoformat(), "close": close}
            for d, close in [(d, c.close(d)) for d in c.days if d not in without] + list(also)]


def step(c: Listed, times: float, since: date) -> Listed:
    """``c`` with every close before ``since`` at ``times`` its price, and FMP's caps with them."""
    after = c.close
    c.close = lambda d: after(d) * (1 if d >= since else times)
    return c


def row(symbol: str, *, member: Optional[str] = None, mode: str = "auto", cap_source: str = "fmp_us",
        cap: Union[float, str, None] = AS_SENT, day: date = STORED_ON, published: bool = True,
        above: int = 0, below: int = 0) -> Dict[str, Any]:
    """A registry row; ``member`` is its stored "member since", ``cap`` its stored value of ``day``,
    ``above`` / ``below`` the streak stored beside it."""
    return {
        "slug": symbol.lower(), "display_name": symbol, "ciks": [cik_of(symbol)],
        "card_kind": "no_thirteen_f", "use_13f": False, "cap_symbol": symbol, "symbol_aliases": [],
        "detail_symbol": symbol, "logo_symbol": symbol, "home_country": "US", "cap_source": cap_source,
        "manual_cap_usd": None, "manual_cap_as_of": None, "membership_mode": mode,
        "is_member": member is not None, "member_since": member, "last_market_cap": cap,
        "last_cap_date": day.isoformat(), "closes_at_or_above": above, "closes_below": below,
        "membership_checked_at": STAMP, "link_whale": False, "published": published,
    }


class Store:
    def __init__(self, rows):
        self.rows, self.written = rows, {}

    async def read_companies(self):
        return self.rows

    async def update_membership(self, slug, state, *, checked_at):
        self.written[slug.upper()] = state

    async def upsert_filing(self, row, *, built_at):
        raise AssertionError("no company here has 13F filings")


def club(world: World, *rows: Dict[str, Any]):
    """One daily run: ``(membership summary, {symbol: written state}, whole summary)``."""
    store = Store([{**r, "last_market_cap": world.of[r["cap_symbol"]].cap(STORED_ON)}
                   if r["last_market_cap"] == AS_SENT else r for r in rows])
    summary = asyncio.run(J.run_daily(NOW, fmp=world, db=store, actions=object(), quotes=world, sec=world))
    return summary["membership"], store.written, summary


def value(c: Listed, count: float) -> Any:
    """What the card must show: the close of LAST times ``count``."""
    return pytest.approx(c.close(LAST) * count, rel=1e-9)


def unchecked(c: Listed, member: Optional[str] = None) -> Any:
    """What FMP's own closes make of the company, without the check."""
    return J.evaluate_fmp_sized([(d, c.cap(d)) for d in c.days], mode="auto", today_et=TODAY,
                                prior=J.parse_company(row(c.symbol, member=member, cap=None)).prior,
                                now_et=NOW.astimezone(J.ET))


MEMBER = "2025-09-25"

# ── The three companies the club showed wrong ────────────────────────────────────────


def berkshire() -> Listed:
    """1.74 times the company's shares on every close; two share classes, so SEC's series stopped in 2011."""
    return Listed("BRK-B", 587.84, lambda d: 3_699.636 * M if d >= date(2026, 7, 1) else 3_730 * M,
                  2_125.520 * M, 2 * [2_139.6 * M] + 3 * [2_157 * M],
                  cover={"2011-02-15": 947_460})


def meta() -> Listed:
    """Right until 2026-11-20, 1.15 times from the next close on; two share classes, SEC answers 404."""
    return Listed("META", 736.89, lambda d: 2_945.861 * M if d >= date(2026, 11, 23) else 2_534 * M,
                  2_556.241 * M, [2_552 * M, 2_534 * M] + 3 * [2_517 * M])


TESLA_COVER = {"2025-10-16": 3_325.819 * M, "2026-01-23": 3_752.432 * M, "2026-04-16": 3_755.724 * M,
               "2026-07-16": 3_949.547 * M, "2026-10-15": 3_952.758 * M}


def tesla() -> Listed:
    """0.82 times: the statements' average, which FMP multiplies by, leaves shares out."""
    return Listed("TSLA", 393.52, 3_240 * M, 3_952.758 * M, 5 * [3_240 * M], cover=TESLA_COVER)


def test_every_wrong_value_becomes_the_close_times_the_companys_own_shares():
    b, m, t = berkshire(), meta(), tesla()
    world = World(b, m, t)
    assert round(b.cap(LAST) / T, 2) == 2.17 and round(t.cap(LAST) / T, 2) == 1.28, "the bug, as shown"
    stage, now, summary = club(world, *(row(c.symbol, member=MEMBER) for c in (b, m, t)))
    assert summary["ok"] is True and stage["kept"] == [] and stage["changed"] == []
    assert now["BRK-B"].last_cap == value(b, 2_125.520 * M) and round(now["BRK-B"].last_cap / T, 2) == 1.25
    assert now["META"].last_cap == value(m, 2_556.241 * M) and round(now["META"].last_cap / T, 2) == 1.88
    assert now["TSLA"].last_cap == value(t, 3_952.758 * M) and round(now["TSLA"].last_cap / T, 2) == 1.56
    # the order of the cards: Berkshire was first
    assert sorted(now, key=lambda s: -now[s].last_cap) == ["META", "TSLA", "BRK-B"]
    for state in now.values():
        assert (state.is_member, state.member_since, state.last_cap_date) == (True, date(2025, 9, 25), LAST)


def test_the_summary_says_what_was_recounted_and_who_vouched_for_it():
    world = World(berkshire(), meta(), tesla())
    stage, now, _ = club(world, *(row(s, member=MEMBER) for s in ("BRK-B", "META", "TSLA")))
    by_slug = {r["slug"]: r for r in stage["recounted"]}
    assert {s: r["by"] for s, r in by_slug.items()} == {
        "brk-b": SC.STATEMENT, "meta": SC.STATEMENT, "tsla": SC.SEC_COVER}
    assert [r["unvouched"] for r in stage["recounted"]] == [0, 0, 0], "a filing speaks for every close"
    assert by_slug["brk-b"]["closes"] == 260
    assert by_slug["meta"]["closes"] == sum(d >= date(2026, 11, 23) for d in DAYS)
    # up to 2026-01-22 the page in force said 3,326M: FMP's 3,240M is the same count then
    assert by_slug["tsla"]["closes"] == sum(d >= date(2026, 1, 23) for d in DAYS)
    assert by_slug["meta"]["fmp_cap"] == meta().cap(LAST) and by_slug["meta"]["cap"] == now["META"].last_cap


def test_a_wrong_count_costs_at_most_two_fmp_calls_and_a_right_one_none():
    right = Listed("AAPL", 345.67, 14_570.2 * M, 14_532.2 * M)
    world = World(berkshire(), meta(), tesla(), right)
    club(world, *(row(s, member=MEMBER) for s in world.of))
    assert world.asked("prices", "statements") == [
        ("prices", "BRK-B"), ("statements", "BRK-B"), ("prices", "META"), ("statements", "META"), ("prices", "TSLA")]
    assert [c for c in world.calls if c[0] == "quotes"] == [("quotes", ("AAPL", "BRK-B", "META", "TSLA"))], \
        "one read of the app's own quotes for the whole club"


def test_every_read_fits_the_client_the_job_gets_in_production():
    """The fakes of this file must not drift from the real clients: each call is bound to theirs."""
    world, seen = World(berkshire(), tesla()), set()
    for real, name in ((FMPClient, "get_historical_market_cap"), (FMPClient, "get_historical_prices"),
                       (FMPClient, "get_income_statement"), (SECEdgarClient, "get_company_concept"),
                       (PriceService, "get_quotes_checked"), (PriceService, "get_close_snapshots")):
        async def read(*args, _fake=getattr(world, name), _real=getattr(real, name), **kw):
            inspect.signature(_real).bind(None, *args, **kw)
            assert inspect.iscoroutinefunction(_real)
            seen.add(_real.__name__)
            return await _fake(*args, **kw)
        setattr(world, name, read)
    _, now, _ = club(world, row("BRK-B", member=MEMBER), row("TSLA", member=MEMBER))
    assert len(now) == 2 and len(seen) == 6


# ── A right count is never touched ───────────────────────────────────────────────────

RIGHT_COUNTS = [      # symbol, close, FMP's count, the current cap's count: 2026-12-23
    ("AAPL", 345.67, 14_570.2, 14_532.2), ("GOOGL", 292.91, 12_256.0, 12_141.3),
    ("MSFT", 466.63, 7_426.0, 7_426.2), ("NVDA", 141.83, 24_106.0, 24_000.0),
    ("AMZN", 274.21, 10_797.0, 10_813.1), ("ANT", 157.05, 13_757.3, 13_757.3),
    ("SPCX", 155.15, 13_299.2, 13_174.2), ("AVGO", 398.38, 4_779.0, 4_784.0),
    ("TSM", 348.11, 5_186.1, 5_186.5), ("LLY", 1349.81, 891.9, 940.7),
    ("WMT", 124.71, 7_931.0, 7_918.5), ("MU", 760.19, 1_134.0, 1_130.7),
    ("JPM", 311.50, 2_678.6, 2_655.6), ("AMD", 481.10, 1_636.0, 1_640.1),
]


def test_the_other_fourteen_are_written_exactly_as_fmp_sent_them():
    listed = [Listed(s, price, fmp * M, now * M) for s, price, fmp, now in RIGHT_COUNTS]
    world = World(*listed)
    stage, now, summary = club(world, *(row(c.symbol, member=MEMBER if c.cap(LAST) >= T else None) for c in listed))
    assert summary["ok"] is True and stage["changed"] == [] and stage["recounted"] == []
    assert {c.symbol: c.cap(LAST) for c in listed} == {s: state.last_cap for s, state in now.items()}
    assert world.asked() == [], "no price, statement or SEC read for a count that agrees"
    small = World(Listed("MU", 760.19, 1_134.0 * M, 1_130.7 * M))
    club(small, row("MU", cap=None))
    assert small.asked() == [], "nor for a company with nothing stored yet"


@pytest.mark.parametrize("over, touched", [(1.099, False), (1.101, True), (1 / 1.099, False), (1 / 1.101, True)])
def test_ten_per_cent_apart_is_the_line_in_both_directions(over, touched):
    c = Listed("AAA", 200.0, 10_000 * over * M, 10_000 * M, [10_000 * M] * 5)
    stage, now, _ = club(World(c), row("AAA", member=MEMBER))
    assert bool(stage["recounted"]) is touched
    assert now["AAA"].last_cap == (value(c, 10_000 * M) if touched else c.cap(LAST))


@pytest.mark.parametrize("moved", [1 / 1.153, 1.153])
def test_a_price_that_moved_since_the_close_neither_hides_nor_invents_a_wrong_count(moved):
    """FMP's cap belongs to the close of its day, so it is read with that close and not with the
    price now: Meta 15% up overnight would otherwise look right on 1.15 times its shares."""
    m, right = meta(), Listed("AAPL", 345.67, 14_570.2 * M, 14_532.2 * M)
    m.moved = right.moved = moved
    world = World(m, right)
    _, now, _ = club(world, row("META", member=MEMBER), row("AAPL", member=MEMBER))
    assert now["META"].last_cap == value(m, 2_556.241 * M) and now["AAPL"].last_cap == right.cap(LAST)
    assert "AAPL" not in {symbol for _read, symbol in world.asked()}


@pytest.mark.parametrize("moved", [0.9, 1.05])
@pytest.mark.parametrize("stored", ["none", "of the day before"])
def test_without_the_apps_close_of_that_day_the_price_now_does_not_stand_in(moved, stored, monkeypatch):
    """Meta 5% up since the close would read as 9.7% off, and pass; Tesla 10% down as 9.8%. The price
    series is read instead."""
    world = World(meta(), tesla())
    world.no_close = frozenset(world.of)
    if stored != "none":
        async def old(symbols):
            return {s: {"close": world.of[s].close(DAYS[-2]), "trade_date": DAYS[-2].isoformat()} for s in symbols}
        monkeypatch.setattr(world, "get_close_snapshots", old)
    for c in world.of.values():
        c.moved = moved
    _, now, _ = club(world, row("META", member=MEMBER), row("TSLA", member=MEMBER))
    assert now["META"].last_cap == value(world.of["META"], 2_556.241 * M)
    assert now["TSLA"].last_cap == value(world.of["TSLA"], 3_952.758 * M)


def test_a_row_dated_today_is_neither_shown_nor_counted():
    """Before the close FMP can already send a row for today; its cap is not a close."""
    b = berkshire()
    b.days, b.caps = [*DAYS[1:], TODAY], {TODAY: 9.9 * T}
    stage, now, _ = club(World(b), row("BRK-B", member=MEMBER))
    assert (now["BRK-B"].last_cap, now["BRK-B"].last_cap_date) == (value(b, 2_125.520 * M), LAST)
    assert stage["recounted"][0]["closes"] == 259


@pytest.mark.parametrize("cap", [AS_SENT, None])
@pytest.mark.parametrize("one_class, stated", [(7_530, 10_000), (8_830, 10_000), (9_000, 9_800)])
def test_a_current_cap_that_leaves_a_share_class_out_does_not_pull_a_right_value_down(one_class, stated, cap):
    """The app's current cap counted one class of two for 6 of 321 companies (UPS, HOOD, APP ...):
    there it is the LOWER count, and the statement is nearer to FMP's history."""
    c = Listed("AAA", 200.0, 10_000 * M, one_class * M, [stated * M] * 5)
    world = World(c)
    stage, now, _ = club(world, row("AAA", member=MEMBER, cap=cap))
    assert now["AAA"].last_cap == c.cap(LAST) and stage["recounted"] == [] and stage["kept"] == []


def test_a_cover_page_can_back_fmps_history_too():
    """Archer, 2026-12-23: the current cap counted 938M shares, the cover page 783M, FMP 793M. It
    had issued shares during the year, so the newest closes speak for FMP, not the oldest."""
    c = Listed("AAA", 2_000.0, lambda d: (793.4 if d >= date(2026, 7, 30) else 640) * M, 937.9 * M,
               [793.4 * M] * 5, cover={"2025-11-04": 640 * M, "2026-07-30": 770 * M, "2026-11-04": 782.557 * M})
    stage, now, _ = club(World(c), row("AAA", member=MEMBER))
    assert now["AAA"].last_cap == c.cap(LAST) and stage["kept"] == stage["recounted"] == []


@pytest.mark.parametrize("times, cover, written", [
    (1.25, True, True), (1.35, True, True), (1.5, True, False), (2, True, False), (3, True, False),
    (1.25, False, False), (1.35, False, False)])
def test_new_shares_the_app_has_not_noticed_are_believed_on_a_cover_page_alone(times, cover, written):
    """An all-stock deal: FMP and the filing have the new shares, the app and the stored value the old
    ones. A statement alone can be wrong together with FMP, which copies it, and so many shares can be a
    split. The old count is not written either: a filing speaks against it."""
    new = 4_000 * M * times
    c = Listed("AAA", 400.0, new, 4_000 * M, [new] + 4 * [4_000 * M],
               cover={"2026-07-20": 4_000 * M, "2026-12-15": new} if cover else None)
    before = c.close(STORED_ON) * 4_000 * M
    if not written:
        return assert_kept(World(c), cap=before)
    stage, now, _ = club(World(c), row("AAA", member=MEMBER, cap=before))
    assert now["AAA"].last_cap == c.cap(LAST) and stage["recounted"] == []


def test_a_company_that_issued_shares_keeps_the_closes_from_before():
    """A quarter more shares since 2026-09-01: $0.88T before, $1.1T after. The older closes count
    fewer shares than today and are right; so are the closes FMP moved up before the next filing."""
    c = Listed("AAA", 220.0, lambda d: (5_000 if d >= date(2026, 9, 1) else 4_000) * M, 5_000 * M,
               cover={"2025-11-04": 4_000 * M, "2026-07-30": 4_000 * M, "2026-10-29": 5_000 * M})
    world = World(c)
    stage, now, _ = club(world, row("AAA"))
    assert ("prices", "AAA") in world.asked() and stage["recounted"] == []
    assert now["AAA"].member_since == [d for d in DAYS if d >= date(2026, 9, 1)][9], "the tenth close above"


def test_closes_that_counted_fewer_shares_still_decide_when_a_filing_vouches_for_them():
    """$1.01T on 4,400M shares until September and $1.15T on 5,000M since: a member from the start."""
    c = Listed("AAA", 230.0, lambda d: (5_000 if d >= date(2026, 9, 1) else 4_400) * M, 5_000 * M,
               cover={"2025-11-04": 4_400 * M, "2026-07-30": 4_400 * M, "2026-10-29": 5_000 * M})
    stage, now, _ = club(World(c), row("AAA"))
    assert now["AAA"].member_since == DAYS[9] and stage["recounted"] == []


# ── A count nobody can vouch for ─────────────────────────────────────────────────────


def assert_kept(world: World, *, symbol: str = "AAA", member: Optional[str] = MEMBER, **kw) -> Dict[str, Any]:
    """The stored row stays as it was, unstamped, and the run is not a failed one."""
    stage, now, summary = club(world, row(symbol, member=member, **kw))
    assert now == {} and stage["count_unknown"] == stage["kept"] == [symbol.lower()]
    assert summary["ok"] is True, "a retry cannot settle it"
    return summary


def test_a_statement_that_only_repeats_fmps_history_does_not_settle_a_higher_current_count():
    """FMP builds the history from the statements, so that agreement is no evidence: this is Tesla
    without SEC. $1.28T or $1.56T cannot be told apart, so neither is written."""
    c = tesla()
    c.cover = None
    assert_kept(World(c), symbol="TSLA")


@pytest.mark.parametrize("published", [True, False])
def test_an_unknown_count_is_an_error_for_a_card_on_home_and_says_the_way_out(published, caplog):
    """After 7 days without a good check the request path drops the card, so the first line must be
    one the owner gets to see."""
    c = tesla()
    c.cover = None
    assert_kept(World(c), symbol="TSLA", published=published)
    [line] = [r for r in caplog.records if "cannot be vouched for" in r.getMessage()]
    text = line.getMessage()
    assert "slug=tsla" in text and "3,953M" in text and "3,240M" in text
    assert line.levelno == (logging.ERROR if published else logging.WARNING)
    assert ("leaves Home 7 days after the last good check" in text and "cap_source manual" in text) is published


@pytest.mark.parametrize("statements", [[], [0] * 5, [4_300 * M] * 5, [2_600 * M] * 5],
                         ids=["none", "a new listing's zeros", "backs neither", "only nearer to one"])
def test_no_filing_that_backs_either_count_leaves_it_unknown(statements):
    assert_kept(World(Listed("AAA", 400.0, 3_600 * M, 3_000 * M, statements)))


@pytest.mark.parametrize("stored, known", [(3_000, True), (3_290, False), (2_600, False)],
                         ids=["the current count", "near both", "neither"])
def test_without_a_filing_the_stored_value_settles_it_only_for_the_current_count(stored, known):
    c = Listed("AAA", 400.0, 3_600 * M, 3_000 * M)
    cap = c.close(STORED_ON) * stored * M
    if not known:
        return assert_kept(World(c), cap=cap)
    stage, now, _ = club(World(c), row("AAA", member=MEMBER, cap=cap))
    assert now["AAA"].last_cap == value(c, 3_000 * M) and stage["recounted"][0]["by"] == SC.STORED_VALUE


@pytest.mark.parametrize("source", [SC.SEC_COVER, SC.STATEMENT])
@pytest.mark.parametrize("age, known", [(200, True), (201, False)])
def test_filings_older_than_200_days_do_not_speak_for_today(source, age, known):
    c, day = Listed("AAA", 400.0, 3_600 * M, 3_000 * M), (TODAY - timedelta(days=age)).isoformat()
    world = World(c)
    if source == SC.SEC_COVER:
        c.cover = {day: 3_000 * M}
    else:
        world.fail[("statements", "AAA")] = [{"symbol": "AAA", "date": day, "weightedAverageShsOut": 3_000 * M}]
    stage, now, _ = club(world, row("AAA", member=MEMBER))
    assert (("AAA" in now), stage["count_unknown"]) == ((True, []) if known else (False, ["aaa"]))


def test_a_company_the_app_has_no_current_cap_for_is_kept():
    summary = assert_kept(World(Listed("AAA", 200.0, 10_000 * M, None)))
    assert summary["failures"] == []


# ── A stock split, and the value the last run stored ─────────────────────────────────

RATIOS = [1.5, 2, 3, 4, 10, 20]


def split(times: float, *, app_behind: bool, fmp_behind: bool, cover_of: str = "2026-10-20") -> Listed:
    """12,000M shares since a split on 2026-12-23, two days after the stored value. Prices are already
    in new shares throughout; a side that is behind still counts the old ones, as every filing does."""
    now, before = 12_000 * M, 12_000 * M / times
    return Listed("AAA", 130.0, lambda d: before if fmp_behind and d > STORED_ON else now,
                  before if app_behind else now, [before] * 5, cover={"2026-07-20": before, cover_of: before})


@pytest.mark.parametrize("times", RATIOS)
@pytest.mark.parametrize("app_behind", [True, False], ids=["the app is behind", "FMP is behind"])
@pytest.mark.parametrize("cover_of", ["2026-10-20", "2026-12-15"], ids=["filed in October", "filed the day before"])
def test_after_a_split_the_stored_value_says_which_count_was_left_behind(times, app_behind, cover_of):
    """No filing does: a 10-Q made since the stored value can still be from the day before the split."""
    c = split(times, app_behind=app_behind, fmp_behind=not app_behind, cover_of=cover_of)
    stage, now, _ = club(World(c), row("AAA", member=MEMBER))
    assert now["AAA"].last_cap == value(c, 12_000 * M) and stage["kept"] == stage["changed"] == []
    assert [(r["by"], r["closes"]) for r in stage["recounted"]] == ([] if app_behind else [(SC.STORED_VALUE, 3)])


@pytest.mark.parametrize("times", RATIOS)
def test_two_counts_from_before_a_split_agree_and_are_still_not_believed(times):
    """The app, FMP, the statements and the cover page all say the same. Only the stored value knows."""
    assert_kept(World(split(times, app_behind=True, fmp_behind=True, cover_of="2026-12-15")))


@pytest.mark.parametrize("times", RATIOS)
def test_closes_fmp_has_not_put_on_the_new_shares_do_not_read_the_stored_value(times):
    """A week after the split its older closes are still in old shares, so the stored value read with
    them would count the old ones and back the app, the one that was left behind."""
    first, before = DAYS[-6], 12_000 * M / times
    c = Listed("AAA", 130.0, lambda d: 12_000 * M if d >= first else before, before, [before] * 5)
    c.close = lambda d: (130.0 + (LAST - d).days % 7) * (1 if d >= first else times)
    assert_kept(World(c), cap=c.cap(DAYS[-8]), day=DAYS[-8])


@pytest.mark.parametrize("times", RATIOS)
@pytest.mark.parametrize("app_behind", [True, False])
@pytest.mark.parametrize("stored", [None, 9_000 * M], ids=["nothing stored", "neither of them stored"])
def test_nobody_else_can_say_which_count_a_split_left_behind(times, app_behind, stored):
    c = split(times, app_behind=app_behind, fmp_behind=not app_behind)
    assert_kept(World(c), cap=stored and c.close(STORED_ON) * stored)


@pytest.mark.parametrize("average, cover", [(3 * 3_240 * M, True), (3_952.758 * M, False)],
                         ids=["the cover page", "the statement"])
def test_a_filing_from_before_a_split_does_not_back_the_count_that_was_left_behind(average, cover):
    """Tesla's shape after a 3-for-1 the app has not noticed: 3,953M (the app, the filing) against FMP's
    9,720M is 2.5 times, no split's ratio. The stored value is exactly 3 times what they say."""
    c = Listed("AAA", 131.0, 3 * 3_240 * M, 3_952.758 * M, [average] * 5, cover=TESLA_COVER if cover else None)
    assert_kept(World(c), cap=c.close(STORED_ON) * 3 * 3_952.758 * M)


@pytest.mark.parametrize("fmp, app, stored, filed", [
    (9_500, 5_300, None, 5_000), (9_500, 5_300, 10_000, 5_000), (6_500, 5_300, 9_500, 5_000), (7_067, 9_500, 9_500, 6_667)],
    ids=["2-for-1, the app missed it", "the same, stored", "2-for-1, both missed it", "3-for-2, FMP missed it"])
def test_a_cover_page_from_before_a_split_backs_no_count_that_missed_it(fmp, app, stored, filed):
    """Every count can be 6% off, so two of them stand 1.79 or 1.34 times apart after a split, which is no
    split's ratio. The cover page stays as it was printed."""
    c = Listed("AAA", 130.0, fmp * M, app * M, cover={"2026-10-20": filed * M})
    assert_kept(World(c), cap=stored and c.close(STORED_ON) * stored * M)


def test_neither_does_a_statement_fmp_has_not_restated_yet():
    """A 2-for-1 both counts missed: 6,500M and 5,300M are no split apart, and the statement backs one."""
    c = Listed("AAA", 130.0, 6_500 * M, 5_300 * M, [5_000 * M] * 5)
    assert_kept(World(c), cap=c.close(STORED_ON) * 10_600 * M)


def test_a_statement_the_stored_value_contradicts_does_not_back_fmps_history():
    """The same company after a 3-for-2, without SEC: 5,929M shares, FMP says 4,860M and the app still
    3,953M. The LOWER count is the old one here, not one that misses a share class."""
    c = Listed("AAA", 260.0, 1.5 * 3_240 * M, 3_952.758 * M, [1.5 * 3_240 * M] * 5)
    assert_kept(World(c), cap=c.close(STORED_ON) * 1.5 * 3_952.758 * M)
    _, now, _ = club(World(c), row("AAA", member=MEMBER))
    assert now["AAA"].last_cap == c.cap(LAST), "with FMP's own value stored, the statement does back it"


@pytest.mark.parametrize("fmp", [10_000, 15_000], ids=["FMP still on the old count", "both on the new one"])
def test_half_as_many_shares_again_are_not_believed_even_when_the_company_says_so(fmp):
    """A real issue of that size and a split look alike. Someone enters the value by hand, or the
    stored one grows too old to object."""
    c = Listed("AAA", 130.0, fmp * M, 15_000 * M, cover={"2026-07-20": 10_000 * M, "2026-12-15": 15_000 * M})
    assert_kept(World(c), cap=c.close(STORED_ON) * 10_000 * M)
    long_ago = [d for d in DAYS if (LAST - d).days > SC.FILING_MAX_AGE_DAYS][-1]
    if fmp == 15_000:
        _, now, _ = club(World(c), row("AAA", member=MEMBER, cap=c.close(long_ago) * 10_000 * M, day=long_ago))
        assert now["AAA"].last_cap == value(c, 15_000 * M)


def test_a_count_that_fell_with_the_price_unmoved_is_not_a_new_value_either():
    """Both on two thirds of the stored count: what a 3-for-2 both have missed looks like."""
    c = Listed("AAA", 130.0, 10_000 * M, 10_000 * M)
    assert_kept(World(c), cap=c.close(STORED_ON) * 15_000 * M)


@pytest.mark.parametrize("times, reads", [(0.7, 1), (0.905, 1), (0.915, 0), (1.095, 0), (1.105, 1), (1.45, 1)])
def test_a_value_that_moved_more_than_ten_per_cent_is_written_after_one_price_read(times, reads):
    """It moved with the price, day by day: the shares are the same."""
    c = Listed("AAA", 130.0, 10_000 * M, 10_000 * M)
    c.close = lambda d: 130.0 * (1 + (1 / times - 1) * min((LAST - d).days / 60, 1))
    day = LAST - timedelta(days=62)
    world = World(c)
    _, now, _ = club(world, row("AAA", member=MEMBER, cap=c.cap(day), day=day))
    assert now["AAA"].last_cap == c.cap(LAST) and world.asked() == [("prices", "AAA")] * reads


def test_a_new_listings_partial_quarter_does_not_pull_its_value_down():
    """FMP moves from the listing's share count to the average of its first, partial quarter: 8,100M of
    13,174M. That is a split's ratio, and no filing backs the 13,174M; the stored value does."""
    c = Listed("AAA", 155.0, lambda d: (13_299 if d <= STORED_ON else 8_100) * M, 13_174 * M, [8_100 * M, 0, 0])
    stage, now, _ = club(World(c), row("AAA", member=MEMBER))
    assert now["AAA"].last_cap == value(c, 13_174 * M) and stage["recounted"][0]["by"] == SC.STORED_VALUE


def test_a_new_listings_first_average_does_not_undo_its_membership():
    """Listed on 2026-07-08 and worth $1.01T to $1.07T since. The average of that quarter counts its
    10,000M shares as 9,120M: with it, no close before October would be over the line."""
    c = Listed("AAA", 101.0, 11_500 * M, 10_000 * M, [9_120 * M, 0, 0],
               days=[d for d in DAYS if d >= date(2026, 7, 8)])
    stage, now, _ = club(World(c), row("AAA", member="2026-07-21", cap=c.close(STORED_ON) * 10_000 * M))
    assert (now["AAA"].is_member, now["AAA"].member_since) == (True, date(2026, 7, 21))
    assert now["AAA"].last_cap == value(c, 10_000 * M) and stage["recounted"][0]["by"] == SC.STATEMENT


@pytest.mark.parametrize("ago, times, kept", [(0, 1.41, True), (6, 1.41, True), (6, 1 / 1.41, True),
                                              (6, 1.39, False), (7, 10, False)])
def test_a_split_sized_step_in_the_closes_is_waited_out_for_a_week(ago, times, kept):
    """FMP carries a split back into the older closes within a day or two. Until then the stored value
    cannot be read in today's shares."""
    m, first = meta(), LAST - timedelta(days=ago)
    m.close = lambda d: 736.89 if d >= first else 736.89 * times
    world = World(m)
    if kept:
        return assert_kept(world, symbol="META", cap=None)
    _, now, _ = club(world, row("META", member=MEMBER, cap=None))
    assert now["META"].last_cap == value(m, 2_556.241 * M)


@pytest.mark.parametrize("times", RATIOS)
@pytest.mark.parametrize("ago", [0, 3, 6])
def test_a_split_nobody_has_noticed_is_not_a_fall_in_the_value(times, ago):
    """Only the newest closes carry it: the older ones, both share counts and the filing are from before."""
    c = step(Listed("AAA", 130.0, 12_000 * M / times, 12_000 * M / times, [12_000 * M / times] * 5),
             times, LAST - timedelta(days=ago))
    c.fmp = c.now
    assert_kept(World(c), cap=c.cap(DAYS[-8]), day=DAYS[-8])


@pytest.mark.parametrize("price, times, closes, member", [(160.0, 10, 15, None), (240.0, 0.1, 8, MEMBER)],
                         ids=["$8T for a year, really $0.8T", "$0.12T for a year, really $1.2T"])
def test_closes_from_before_a_split_fmp_never_carried_back_decide_nothing(price, times, closes, member):
    """Price and cap are both on the wrong shares there, so what one says of the other proves nothing."""
    c = step(Listed("AAA", price, 5_000 * M, 5_000 * M, [5_000 * M] * 5), times, DAYS[-closes])
    assert unchecked(c, member).is_member is (member is None), "FMP's own closes would let it in, or throw it out"
    stage, now, _ = club(World(c), row("AAA", member=member))
    assert now["AAA"].is_member is (member is not None) and stage["changed"] == []
    assert now["AAA"].last_cap == c.cap(LAST) and str(now["AAA"].member_since) == str(member)


@pytest.mark.parametrize("closes, leaves", [(19, False), (20, True)])
def test_a_company_that_really_lost_a_third_in_a_day_leaves_after_twenty_closes(closes, leaves):
    """The step reads like a split's, so the closes before it decide nothing. The ones after it do."""
    c = step(Listed("AAA", 180.0, 5_000 * M, 5_000 * M, [5_000 * M] * 5), 1.5, DAYS[-closes])
    _, now, _ = club(World(c), row("AAA", member=MEMBER))
    assert (now["AAA"].is_member, now["AAA"].closes_below) == (not leaves, closes)
    assert now["AAA"].last_cap == c.cap(LAST)


def test_the_value_a_run_stores_vouches_for_the_next_one():
    """The statements that settled Berkshire are gone: its own last value settles it."""
    b = berkshire()
    first, now, _ = club(World(b), row("BRK-B", member=MEMBER))
    right, b.statements = now["BRK-B"].last_cap, []
    then, now, _ = club(World(b), row("BRK-B", member=MEMBER, cap=right, day=LAST))
    assert [first["recounted"][0]["by"], then["recounted"][0]["by"]] == [SC.STATEMENT, SC.STORED_VALUE]
    assert (now["BRK-B"].last_cap, now["BRK-B"].member_since) == (right, date(2025, 9, 25))


def test_a_history_fmp_puts_right_itself_is_believed_against_the_wrong_value_stored():
    """1.74 times is no split's ratio, and nobody disputes the count any more."""
    b = berkshire()
    wrong, b.fmp = b.cap(STORED_ON), 2_125.520 * M
    world = World(b)
    stage, now, _ = club(world, row("BRK-B", member=MEMBER, cap=wrong))
    assert now["BRK-B"].last_cap == value(b, 2_125.520 * M) and stage["recounted"] == []
    assert world.asked() == [("prices", "BRK-B")], "asked because the value moved"


def test_a_step_in_todays_price_is_not_one_in_the_closes():
    """FMP can send a row for today before the close. The stored value still speaks for the closes."""
    flat = {d: 100.0 for d in DAYS[-5:]}
    assert not SC.awaiting_restatement({**flat, TODAY: 10.0}, until=LAST)
    assert SC.awaiting_restatement({**flat, LAST: 10.0}, until=LAST)
    c = split(3, app_behind=True, fmp_behind=False)
    world = World(c)
    world.fail[("prices", "AAA")] = price_rows(c, also=[(TODAY, c.close(LAST) / 3)])
    _, now, _ = club(world, row("AAA", member=MEMBER))
    assert now["AAA"].last_cap == value(c, 12_000 * M)


def test_split_apart_knows_the_measured_errors_from_a_split():
    assert not any(SC.split_apart(a, b) for a, b in (
        (3_699.6, 2_125.5), (2_945.9, 2_556.2), (3_240.0, 3_952.8), (1.0, 1.0), (1.35, 1), (1.66, 1), (1.81, 1)))
    assert all(SC.split_apart(a, b) for a, b in (
        (1_000, 10_050), (10_050, 1_000), (1.37, 1), (1.64, 1), (1.83, 1), (2.46, 1), (3.35, 1)))
    # a cover page stays as it was printed: on its word the gap between the two ratios counts as well
    assert [SC.split_apart(times, 1, SC.SEC_COVER) for times in (1.35, 1.37, 1.41, 1.74, 6.0)] == [False] + 4 * [True]
    assert [SC.split_apart(1.74, 1, by) for by in (SC.STATEMENT, SC.CURRENT_CAP, SC.STORED_VALUE)] == 3 * [False]


def test_a_stored_value_is_read_in_the_shares_of_today_and_not_for_ever():
    closes = {date(2026, 6, 6): 500.0, date(2026, 6, 7): 50.0, date(2026, 9, 1): 60.0, LAST: 70.0}
    assert SC.stored_count(5_000.0, date(2026, 6, 7), closes, until=LAST) == 100.0, "200 days, after the step"
    assert SC.stored_count(5_000.0, date(2026, 6, 6), closes, until=LAST) is None, "201 days"
    for nothing in ((None, LAST), (5_000.0, None), (5_000.0, DAYS[-2])):
        assert SC.stored_count(*nothing, closes, until=LAST) is None
    split_since = {**closes, LAST: 7.0}
    assert SC.stored_count(5_000.0, date(2026, 6, 7), split_since, until=LAST) is None
    assert SC.stored_count(5_000.0, LAST, split_since, until=LAST) == 5_000 / 7
    assert SC.stored_count(5_000.0, date(2026, 6, 7), {**closes, TODAY: 7.0}, until=LAST) == 100.0, "not in a close"


# ── Membership is never decided by a wrong stretch ───────────────────────────────────


def stretch(first: int, last: int, wrong: float, right: float) -> Callable[[date], float]:
    """``wrong`` from the ``first`` to the ``last`` close counted from the newest (0)."""
    span = DAYS[::-1][first:last + 1]
    return lambda d: wrong if d in span else right


STATED = [5_000 * M] * 5


def test_closes_that_counted_too_many_shares_do_not_let_a_company_in():
    """$0.75T of value, shown at $1.05T for 12 closes up to two weeks ago; today's close is right."""
    c = Listed("AAA", 150.0, stretch(10, 21, 7_000 * M, 5_200 * M), 5_000 * M, STATED)
    assert unchecked(c).is_member is True and unchecked(c).last_cap == c.cap(LAST), "FMP would let it in"
    stage, now, _ = club(World(c), row("AAA"))
    assert now["AAA"].is_member is False and now["AAA"].member_since is None and stage["changed"] == []
    assert now["AAA"].last_cap == c.cap(LAST), "the close that was right is untouched"
    assert (stage["recounted"][0]["closes"], stage["recounted"][0]["count"]) == (12, pytest.approx(5_000 * M))


def test_closes_that_counted_too_few_shares_do_not_throw_a_member_out_or_move_its_date():
    c = Listed("AAA", 300.0, stretch(20, 49, 3_000 * M, 5_000 * M), 5_000 * M, STATED)
    raw = unchecked(c, MEMBER)
    assert raw.is_member is True and raw.member_since > date(2026, 11, 1), "FMP: out, then in again"
    _, now, _ = club(World(c), row("AAA", member=MEMBER))
    assert (now["AAA"].is_member, now["AAA"].member_since) == (True, date(2025, 9, 25))


def test_a_wrong_newest_stretch_does_not_throw_a_member_out():
    """Tesla's shape near the line: $1.19T of value, $0.97T on FMP's count for a year."""
    c = Listed("AAA", 300.0, 3_240 * M, 3_952.758 * M, 5 * [3_240 * M], cover=TESLA_COVER)
    assert c.cap(LAST) < T
    stage, now, _ = club(World(c), row("AAA", member=MEMBER))
    assert now["AAA"].is_member is True and now["AAA"].last_cap == value(c, 3_952.758 * M)
    assert stage["changed"] == []


@pytest.mark.parametrize("price, times, closes, wrong, member", [
    (180.0, 1.25, 24, stretch(10, 15, 6_000 * M, 5_000 * M), MEMBER),
    (230.0, 0.8, 12, stretch(4, 6, 4_000 * M, 5_000 * M), None)], ids=["left", "joined"])
def test_a_wrong_stretch_does_not_hide_a_change(price, times, closes, wrong, member):
    """$0.9T for 24 closes, six of them shown above $1T; and $1.15T for 12, three of them shown below it.
    Today's close is right, and FMP's own closes still say what the row says."""
    c = step(Listed("AAA", price, wrong, 5_000 * M, STATED), times, DAYS[-closes])
    raw = unchecked(c, member)
    assert raw.is_member is (member is not None) and raw.last_cap == value(c, 5_000 * M)
    stage, now, _ = club(World(c), row("AAA", member=member))
    assert stage["changed"] == [{"slug": "aaa", "is_member": member is None}]
    assert now["AAA"].closes_below + now["AAA"].closes_at_or_above == closes


@pytest.mark.parametrize("price, times, member, reads", [
    (180.0, 1.25, MEMBER, 1), (230.0, 0.8, None, 1), (230.0, 1, MEMBER, 0), (180.0, 1, None, 0)],
    ids=["a member below the line", "another company above it", "a member above it", "another one below it"])
def test_the_prices_are_read_while_the_newest_close_is_on_the_other_side_of_the_line(price, times, member, reads):
    c = step(Listed("AAA", price, 5_000 * M, 5_000 * M, STATED), times, DAYS[-5])
    world = World(c)
    stage, now, _ = club(world, row("AAA", member=member))
    assert world.asked() == [("prices", "AAA")] * reads and stage["changed"] == []
    assert now["AAA"] == unchecked(c, member), "right as FMP sent it"


def test_a_real_change_still_goes_through_after_one_price_read():
    joins = Listed("AAA", 250.0, 5_000 * M, 5_000 * M, STATED)
    leaves = Listed("BBB", 150.0, 5_000 * M, 5_000 * M, STATED)
    world = World(joins, leaves)
    stage, now, _ = club(world, row("AAA"), row("BBB", member=MEMBER))
    assert now["AAA"].is_member is True and now["BBB"].is_member is False
    assert stage["changed"] == [{"slug": "aaa", "is_member": True}, {"slug": "bbb", "is_member": False}]
    assert world.asked() == [("prices", "AAA"), ("prices", "BBB")]
    # the next run finds the change stored and asks for nothing
    world.calls.clear()
    club(world, row("AAA", member=now["AAA"].member_since.isoformat()), row("BBB"))
    assert world.asked() == []


def cut_off(price: float, before: float, since: date) -> Listed:
    """5,000M shares; FMP counts 6,000M from ``since`` on and ``before`` (in millions) until then. The
    filings from before ``since`` are in other share units (a split), so no one knows what was right."""
    cover = {"2025-11-01": 500 * M, "2026-02-01": 500 * M, since.isoformat(): 5_000 * M,
             max(since, date(2026, 10, 20)).isoformat(): 5_000 * M}
    return Listed("AAA", price, lambda d: (6_000 if d >= since else before) * M, 5_000 * M, cover=cover)


def test_closes_nobody_can_vouch_for_decide_nothing_and_the_ones_after_them_do():
    """$1.15T, and $0.92T before June on FMP's count. It is in since the tenth close after that, and
    today's value is put right."""
    since = date(2026, 6, 1)
    c = cut_off(230.0, 4_000, since)
    stage, now, _ = club(World(c), row("AAA"))
    assert now["AAA"].last_cap == value(c, 5_000 * M)
    assert now["AAA"].member_since == [d for d in DAYS if d >= since][9]
    assert stage["recounted"][0]["unvouched"] == sum(d < since for d in DAYS)
    assert now["AAA"].closes_at_or_above == sum(d >= since for d in DAYS), "a streak is counted from there"


@pytest.mark.parametrize("vouched, joins", [(9, False), (10, True)])
def test_a_streak_that_began_in_closes_nobody_can_vouch_for_starts_again(vouched, joins):
    c = cut_off(230.0, 4_400, DAYS[-vouched])
    assert unchecked(c).is_member is True and min(c.cap(d) for d in DAYS) > T, "FMP: above the line all year"
    stage, now, _ = club(World(c), row("AAA"))
    assert now["AAA"].is_member is joins and now["AAA"].last_cap == value(c, 5_000 * M)
    assert now["AAA"].closes_at_or_above == vouched


@pytest.mark.parametrize("vouched, leaves", [(19, False), (20, True)])
def test_a_member_leaves_only_on_twenty_closes_someone_can_vouch_for(vouched, leaves):
    """$0.75T of value on 5,000M shares; FMP's closes before that say $1.2T."""
    c = cut_off(150.0, 8_000, DAYS[-vouched])
    _, now, _ = club(World(c), row("AAA", member=MEMBER))
    assert (now["AAA"].is_member, now["AAA"].member_since) == (
        (False, None) if leaves else (True, date(2025, 9, 25)))


@pytest.mark.parametrize("price, member, stored, changes", [
    (300.0, MEMBER, {"below": 16}, False), (300.0, MEMBER, {"below": 17}, True),
    (350.0, None, {"above": 6}, False), (350.0, None, {"above": 7}, True)])
def test_a_streak_goes_on_where_only_the_stored_value_vouches_for_the_closes(price, member, stored, changes):
    """FMP counts 3,600M shares of 3,000M on every close, and no filing says so. Only the closes from the
    stored one on can be put right, three more each run: without the stored streak none would ever end."""
    c = Listed("AAA", price, 3_600 * M, 3_000 * M)
    stage, now, _ = club(World(c), row("AAA", member=member, cap=c.close(STORED_ON) * 3_000 * M, **stored))
    [streak] = stored.values()
    assert (now["AAA"].closes_below if member else now["AAA"].closes_at_or_above) == streak + 3
    assert stage["changed"] == ([{"slug": "aaa", "is_member": member is None}] if changes else [])
    assert (stage["recounted"][0]["closes"], stage["recounted"][0]["unvouched"]) == (4, 256)
    assert now["AAA"].member_since == (LAST if changes and not member else member and not changes and date(2025, 9, 25)
                                       or None)


def test_a_streak_does_not_go_on_over_a_close_nobody_can_vouch_for():
    """Stored three closes ago, and only the last two can be put right."""
    c = cut_off(230.0, 4_000, DAYS[-2])
    stage, now, _ = club(World(c), row("AAA", above=9))
    assert (now["AAA"].is_member, now["AAA"].closes_at_or_above) == (False, 2) and stage["changed"] == []


def test_a_run_on_the_same_close_counts_it_once():
    c = Listed("AAA", 300.0, 3_600 * M, 3_000 * M)
    _, now, _ = club(World(c), row("AAA", member=MEMBER, cap=c.close(LAST) * 3_000 * M, day=LAST, below=19))
    assert (now["AAA"].is_member, now["AAA"].closes_below, now["AAA"].last_cap) == (True, 19, value(c, 3_000 * M))


def test_a_member_is_not_thrown_out_by_closes_nobody_can_vouch_for():
    c = cut_off(230.0, 4_000, DAYS[-5])                        # $0.92T for a year, on FMP's count
    assert unchecked(c, MEMBER).is_member is False, "FMP's own closes would"
    stage, now, _ = club(World(c), row("AAA", member=MEMBER))
    assert (now["AAA"].is_member, now["AAA"].member_since) == (True, date(2025, 9, 25))
    assert now["AAA"].last_cap == value(c, 5_000 * M) and stage["changed"] == []


def test_statements_that_count_one_share_class_say_nothing_about_older_closes():
    """AST SpaceMobile: 410M shares today, in the app and in FMP's history alike, but 300M (class A)
    in its statements. Those cannot say whether FMP's 349M of a year ago was right."""
    since = date(2026, 1, 2)
    c = Listed("AAA", 3_000.0, lambda d: (408.8 if d >= since else 348.6) * M, 409.6 * M,
               [300.1 * M, 299.1 * M, 290.7 * M, 256.0 * M])
    stage, now, _ = club(World(c), row("AAA"))
    assert now["AAA"].member_since == [d for d in DAYS if d >= since][9] and stage["recounted"] == []
    assert now["AAA"].last_cap == c.cap(LAST) and unchecked(c).member_since == DAYS[9]


@pytest.mark.parametrize("mode, member", [("force_in", True), ("force_out", False)])
def test_the_owners_override_still_decides_and_the_value_is_still_put_right(mode, member):
    for c, count in ((berkshire(), 2_125.520 * M), (cut_off(230.0, 4_000, DAYS[-5]), 5_000 * M)):
        _, now, _ = club(World(c), row(c.symbol, member=MEMBER if member else None, mode=mode))
        assert now[c.symbol].is_member is member and now[c.symbol].last_cap == value(c, count)


# ── Repeated caps, missing prices, other listings ────────────────────────────────────


def test_a_cap_fmp_repeats_while_the_price_moves_is_put_right_from_todays_count():
    """FMP sent one cap for SpaceX on 35 closes in late 2026, up to 24% too high."""
    c = Listed("AAA", 150.0, 13_299 * M, 13_174 * M)
    c.caps = {d: 2.45 * T for d in DAYS[-15:]}
    world = World(c)
    stage, now, _ = club(world, row("AAA", member=MEMBER))
    assert now["AAA"].last_cap == value(c, 13_174 * M)
    assert world.asked() == [("prices", "AAA")], "no filing: nobody disputes the share count"
    [told] = stage["recounted"]
    assert (told["by"], told["closes"], told["repeated"], told["unvouched"]) == (SC.CURRENT_CAP, 15, 15, 0)


def test_a_repeated_cap_near_the_right_value_is_not_believed_either():
    """15 of those 35 closes were within the 10% that passes for the same shares, the newest 0.5% off.
    Each of them is another day's value."""
    c = Listed("AAA", 155.0, 13_299 * M, 13_174 * M)
    c.caps = {d: 2.05 * T for d in DAYS[-35:]}
    assert max(abs(2.05 * T / (c.close(d) * 13_174 * M) - 1) for d in DAYS[-35:]) < 0.06
    stage, now, _ = club(World(c), row("AAA", member=MEMBER))
    assert now["AAA"].last_cap == value(c, 13_174 * M) and stage["recounted"][0]["closes"] == 35


@pytest.mark.parametrize("price, stuck, member", [(935.0, 1.02, None), (1_060.0, 0.985, MEMBER)])
def test_a_repeated_cap_on_the_wrong_side_of_the_line_neither_lets_in_nor_throws_out(price, stuck, member):
    """$0.94T shown at $1.02T for 25 closes, and $1.06T shown at $0.985T."""
    c = Listed("AAA", price, 1_000 * M, 1_000 * M)
    c.caps = {d: stuck * T for d in DAYS[-25:]}
    assert unchecked(c, member).is_member is (member is None), "FMP's own closes would"
    stage, now, _ = club(World(c), row("AAA", member=member))
    assert now["AAA"].is_member is (member is not None) and stage["changed"] == []
    assert now["AAA"].last_cap == value(c, 1_000 * M)


def test_a_price_that_did_not_move_explains_a_repeated_cap():
    c = Listed("AAA", 200.0, 10_000 * M, 9_800 * M, wobble=0)
    world = World(c)
    stage, now, _ = club(world, row("AAA", member=MEMBER))
    assert now["AAA"].last_cap == 2 * T and stage["recounted"] == [] and world.asked() == [("prices", "AAA")]


def test_a_company_whose_only_cap_is_repeated_on_every_close_is_unknown():
    c = Listed("AAA", 150.0, 13_299 * M, 13_174 * M, caps={d: 2.0 * T for d in DAYS})
    assert_kept(World(c))


def test_a_repeated_cap_is_never_read_as_a_share_count():
    days = SC.cap_days([(d, 2.0 * T) for d in DAYS[-5:]] + [(DAYS[-6], 1.5 * T)],
                       {d: 100.0 + i for i, d in enumerate(DAYS[-6:])}, until=LAST)
    assert [d.stuck for d in days] == [False] + [True] * 5, "the first of the run included"
    assert SC.history_count(days) == 1.5 * T / 100.0
    flat = SC.cap_days([(d, 2.0 * T) for d in DAYS[-5:]], {d: 100.0 for d in DAYS[-4:]}, until=LAST)
    assert not any(d.stuck for d in flat), "an unmoved price explains an unmoved cap, a missing one says nothing"


@pytest.mark.parametrize("again", [LAST, DAYS[-2]], ids=["the newest row", "its cap, for the day before"])
def test_a_cap_row_sent_again_is_not_a_repeated_cap(again):
    c = Listed("AAA", 200.0, 10_000 * M, 10_000 * M, wobble=0.02)
    world = World(c)
    world.fail[("history", "AAA")] = [
        {"symbol": "AAA", "date": d.isoformat(), "marketCap": cap}
        for d, cap in [(d, c.cap(d)) for d in reversed(DAYS)] + [(again, c.cap(LAST))]]
    _, now, _ = club(world, row("AAA", member=MEMBER))
    assert now["AAA"].last_cap == c.cap(LAST) and world.asked() == []


def test_prices_that_do_not_cover_the_caps_are_a_bad_read():
    caps = [(d, 2.0 * T + i) for i, d in enumerate(DAYS)]
    assert len(SC.cap_days(caps, {d: 100.0 for d in DAYS[5:]}, until=LAST)) == 260
    with pytest.raises(SC.ClosesUnreadable, match="6 of 260 market-cap days have no price"):
        SC.cap_days(caps, {d: 100.0 for d in DAYS[6:]}, until=LAST)
    with pytest.raises(SC.ClosesUnreadable, match=r"1 of 260 .* \(the last one: 2026-12-24\)"):
        SC.cap_days(caps, {d: 100.0 for d in DAYS[:-1]}, until=LAST)
    with pytest.raises(SC.ClosesUnreadable, match="0 of 0 market-cap days have no price"):
        SC.cap_days([], {LAST: 100.0}, until=LAST)


@pytest.mark.parametrize("app_has_it", [True, False], ids=["the app has it", "nobody has it"])
@pytest.mark.parametrize("sent", ["no price", "two prices"])
def test_a_newest_close_fmp_sends_without_its_price_is_read_with_the_apps_own(sent, app_has_it):
    """FMP can have the cap of a day before its price, and Meta's count went wrong from one day to the
    next: read with the day before's, that first wrong cap would have passed for a right one."""
    m = meta()
    m.fmp = lambda d: (2_945.861 if d == LAST else 2_534) * M
    world = World(m)
    world.fail[("prices", "META")] = price_rows(m, without=[LAST]) if sent == "no price" else \
        price_rows(m, also=[(LAST, m.close(LAST) * 1.152)])
    if not app_has_it:
        world.no_close = frozenset({"META"})
    stage, now, summary = club(world, row("META", member=MEMBER))
    if app_has_it:
        assert summary["ok"] is True and now["META"].last_cap == value(m, 2_556.241 * M)
    else:
        assert now == {} and summary["ok"] is False and stage["errors"] == ["meta: share count ClosesUnreadable"]


@pytest.mark.parametrize("off, believed", [(2.0, False), (0.5, False), (1.11, False), (1.09, True), (0.92, True)])
def test_fmps_newest_price_has_to_be_the_apps_own_close(off, believed):
    """It goes into the value as it is."""
    b = berkshire()
    world = World(b)
    world.fail[("prices", "BRK-B")] = price_rows(b, without=[LAST], also=[(LAST, b.close(LAST) * off)])
    stage, now, summary = club(world, row("BRK-B", member=MEMBER))
    assert (set(now), summary["ok"]) == (({"BRK-B"}, True) if believed else (set(), False))
    assert stage["errors"] == ([] if believed else ["brk-b: share count ClosesUnreadable"])


def test_an_older_day_without_a_price_decides_nothing():
    """Nobody can say what its cap counts: the wrong count can begin or end on that very day."""
    b, hole = berkshire(), {DAYS[0], DAYS[100], LAST - timedelta(days=1)}
    world = World(b)
    world.fail[("prices", "BRK-B")] = price_rows(b, without=hole)
    stage, now, _ = club(world, row("BRK-B", member=MEMBER))
    assert now["BRK-B"].last_cap == value(b, 2_125.520 * M) and stage["recounted"][0]["closes"] == 257
    # nine closes above $1T with a price and one without: not ten
    c = step(Listed("AAA", 230.0, 5_000 * M, 5_000 * M, STATED), 0.8, DAYS[-10])
    world = World(c)
    assert unchecked(c).is_member is True
    for without, joins in (((), True), ((DAYS[-4],), False)):
        world.fail[("prices", "AAA")] = price_rows(c, without=without)
        _, now, _ = club(world, row("AAA"))
        assert now["AAA"].is_member is joins and now["AAA"].last_cap == c.cap(LAST)


def test_a_day_without_a_price_does_not_end_the_closes_nobody_can_vouch_for():
    c, hole = cut_off(230.0, 4_000, DAYS[-5]), DAYS[-6]
    days = SC.cap_days([(d, c.cap(d)) for d in DAYS], {d: c.close(d) for d in DAYS if d != hole}, until=LAST)
    got = SC.recount(days, 5_000 * M, SC.filed_on_cover(cover_page(c.cover), today=TODAY))
    assert (got.changed, got.unvouched, got.vouched_from) == (5, 254, hole)
    assert [d for d, _cap in got.caps] == [d for d in DAYS if d != hole]


def test_a_day_sent_with_two_values_has_none_unless_they_are_the_same():
    rows = [(LAST, 100.0), (LAST.isoformat(), 100.9), (DAYS[-2], 100.0), (DAYS[-2], 101.1), (DAYS[-3], 7.0),
            (DAYS[-3], 10 ** 400), (DAYS[-4], None), (DAYS[-5], float("nan")), ("x", 1.0), (None, 1.0)]
    assert SC.values_by_day(rows) == {LAST: 100.9, DAYS[-3]: 7.0} and SC.values_by_day([]) == {}
    assert SC.values_by_day(rows[::-1]) == {LAST: 100.0, DAYS[-3]: 7.0}


@pytest.mark.parametrize("cap_source", ["fmp_adr", "fmp_us"])
def test_an_adrs_cover_page_counts_other_shares_and_falls_back_to_the_statements(cap_source):
    """TSMC's annual report counts 25,930M ordinary shares, five to each ADR."""
    c = Listed("TSM", 348.11, 6_100 * M, 5_186.5 * M, [5_186.1 * M] * 5,
               cover={"2026-10-31": 25_932 * M})
    world = World(c)
    stage, now, _ = club(world, row("TSM", member=MEMBER, cap_source=cap_source))
    assert now["TSM"].last_cap == value(c, 5_186.5 * M) and stage["recounted"][0]["by"] == SC.STATEMENT
    assert world.asked() == [("prices", "TSM"), ("sec", "TSM"), ("statements", "TSM")]


def test_prices_wrapped_in_a_dict_are_read_like_a_list():
    """FMP answers ``{"symbol": ..., "historical": [...]}`` on some plans (``price_window``)."""
    b = berkshire()
    world = World(b)
    rows = asyncio.run(world.get_historical_prices("BRK-B", "2025-01-01", TODAY.isoformat()))
    world.fail[("prices", "BRK-B")] = {
        "symbol": "BRK-B", "historical": [{"date": r["date"], "close": r["close"]} for r in rows]}
    _, now, _ = club(world, row("BRK-B", member=MEMBER))
    assert now["BRK-B"].last_cap == value(b, 2_125.520 * M)


def test_rows_of_another_symbol_never_price_or_count_a_company():
    b = berkshire()
    world = World(b)
    good = asyncio.run(world.get_historical_prices("BRK-B", "2025-01-01", TODAY.isoformat()))
    unlabelled = [{"date": r["date"], "close": r["close"]} for r in good]
    world.fail[("prices", "BRK-B")] = unlabelled + [{**r, "symbol": "BRK-A", "close": r["close"] * 1500} for r in good]
    stated = asyncio.run(world.get_income_statement("BRK-B", period="quarter", limit=8))
    world.fail[("statements", "BRK-B")] = stated + [
        {**r, "symbol": "BRK-A", "weightedAverageShsOut": 1_426_000} for r in stated]
    _, now, _ = club(world, row("BRK-B", member=MEMBER))
    assert now["BRK-B"].last_cap == value(b, 2_125.520 * M)


# ── A read that fails is retried the same day, and changes nothing ───────────────────


@pytest.mark.parametrize("read, answer", [
    ("prices", FMPUnavailableException("503")), ("prices", FMPRateLimitException("429")), ("prices", []),
    ("prices", {"Error Message": "Limit Reach"}),
    ("sec", SECUnavailableException("503")), ("statements", FMPUnavailableException("503")),
], ids=["prices 503", "prices 429", "no prices", "prices: an error body", "sec 503", "statements 503"])
def test_a_failed_read_keeps_that_company_and_fails_the_run_for_a_retry(read, answer):
    c = tesla() if read == "sec" else berkshire()
    world = World(c, Listed("AAPL", 345.67, 14_570.2 * M, 14_532.2 * M))
    world.fail[(read, c.symbol)] = answer
    stage, now, summary = club(world, row(c.symbol, member=MEMBER), row("AAPL", member=MEMBER))
    assert set(now) == {"AAPL"}, "only the company whose read failed is kept"
    assert summary["ok"] is False and stage["ok"] is False and stage["count_unknown"] == []
    assert any(c.symbol.lower() in f and "share count" in f for f in summary["failures"])


def test_sec_not_configured_falls_back_to_the_statements(caplog):
    m = meta()
    world = World(m)
    world.fail[("sec", "META")] = SECConfigException("SEC_EDGAR_USER_AGENT is blank")
    stage, now, summary = club(world, row("META", member=MEMBER))
    assert summary["ok"] is True and now["META"].last_cap == value(m, 2_556.241 * M)
    assert any("SEC's share count was not read" in r.getMessage() for r in caplog.records)


def test_the_quote_feed_down_for_everyone_writes_nothing_and_asks_fmp_for_nothing(caplog):
    world = World(berkshire(), tesla())
    world.no_feed = frozenset(world.of)
    stage, now, summary = club(world, row("BRK-B", member=MEMBER), row("TSLA", member=MEMBER))
    assert now == {} and summary["ok"] is False and stage["kept"] == []
    assert [c for c in world.calls if c[0] != "quotes"] == [], "a history nobody can check is not worth a call"
    assert len(summary["failures"]) == 1, "one outage, not one per company"
    assert len([r for r in caplog.records if "quote feed failed" in r.getMessage()]) == 1


def test_a_quote_reader_that_raises_is_the_same_outage():
    world = World(tesla())

    async def broken(symbols):
        raise RuntimeError("price service")

    world.get_quotes_checked = broken
    stage, now, summary = club(world, row("TSLA", member=MEMBER))
    assert now == {} and summary["ok"] is False and stage["errors"] == ["tsla: no quote"]


def test_quotes_without_one_market_cap_among_them_are_that_outage_too():
    """The screener answered with prices alone. One company without a cap is only that company."""
    t, a = tesla(), Listed("AAPL", 345.67, 14_570.2 * M, None)
    t.now, world = None, World(t, a)
    rows = row("TSLA", member=MEMBER), row("AAPL", member=MEMBER)
    stage, now, summary = club(world, *rows)
    assert now == {} and summary["ok"] is False and stage["kept"] == [] and world.asked("history") == []
    a.now = 14_532.2 * M
    stage, now, summary = club(world, *rows)
    assert set(now) == {"AAPL"} and summary["ok"] is True and stage["count_unknown"] == ["tsla"]


def test_one_company_without_a_feed_does_not_hold_up_the_others():
    world = World(tesla(), Listed("AAPL", 345.67, 14_570.2 * M, 14_532.2 * M))
    world.no_feed = frozenset({"TSLA"})
    stage, now, summary = club(world, row("TSLA", member=MEMBER), row("AAPL", member=MEMBER))
    assert set(now) == {"AAPL"} and summary["ok"] is False and stage["errors"] == ["tsla: no quote"]


def test_a_club_of_hand_sized_companies_reads_no_quotes():
    hand = row("AAA", cap_source="manual", mode="force_in", cap=None) | {
        "cap_symbol": None, "manual_cap_usd": 1.5 * T, "manual_cap_as_of": "2026-12-20"}
    world = World()
    _, now, summary = club(world, hand)
    assert summary["ok"] is True and now["AAA"].is_member is True and world.calls == []


def test_a_recount_the_rule_cannot_replay_keeps_the_stored_row(monkeypatch):
    real, runs = J.evaluate_fmp_sized, []

    def only_once(closes, **kw):
        runs.append(1)
        return real(closes, **kw) if len(runs) == 1 else None

    monkeypatch.setattr(J, "evaluate_fmp_sized", only_once)
    assert_kept(World(berkshire()), symbol="BRK-B")
    assert len(runs) == 2


# ── The current count, and the two kinds of filing ───────────────────────────────────


def test_the_current_count_needs_a_price_and_a_cap_and_a_stored_close_speaks_for_its_own_day():
    quote, stored = {"price": 110.0, "marketCap": 5_500.0}, {"close": 100.0, "trade_date": LAST.isoformat()}
    count = SC.current_count(quote, stored)
    assert (count.count, count.close_on(LAST), count.close_on(DAYS[-2])) == (50.0, 100.0, None)
    assert SC.current_count(quote, None) == SC.CurrentCount(50.0, None, None)
    for unusable in (None, {}, {**quote, "price": None}, {**quote, "price": 0}, {**quote, "marketCap": None}):
        assert SC.current_count(unusable, stored) is None


def fact(end: str, val: Any, filed: str) -> Dict[str, Any]:
    return {"end": end, "val": val, "filed": filed, "form": "10-Q"}


def test_cover_pages_keep_the_last_filed_count_of_each_day_and_nothing_unreadable():
    facts = [fact("2026-10-15", 90, "2026-11-20"), fact("2026-10-15", 100, "2026-10-22"),     # amended
             fact("2026-07-16", 80, "2026-07-23"), fact("2027-01-20", 999, "2026-12-01"),     # not yet
             fact("2026-04-16", 0, "2026-04-23"), fact("x", 70, "2026-01-01"), "junk", {}]
    for order in (facts, facts[::-1]):
        filed = SC.filed_on_cover({"units": {"shares": order}}, today=TODAY)
        assert (filed.source, filed.newest, filed.current_from) == (SC.SEC_COVER, 90.0, date(2026, 10, 15))
        assert filed.earlier == ((date(2026, 7, 16), 80.0),)
    for nothing in (None, {}, {"units": None}, {"units": {"shares": "x"}}, {"units": {"shares": []}}):
        assert SC.filed_on_cover(nothing, today=TODAY) is None


def test_whether_the_newest_cap_repeats_is_asked_of_the_last_two_closes():
    rows = [(LAST, 5.0), (DAYS[-2], 5.0), (DAYS[-3], 7.0)]
    assert SC.newest_repeats(rows, until=LAST) and SC.newest_repeats(rows[::-1], until=LAST)
    assert not SC.newest_repeats(rows, until=DAYS[-2]) and not SC.newest_repeats(rows[:1], until=LAST)
    assert not SC.newest_repeats([(LAST, 5.0), (DAYS[-2], None), (DAYS[-3], 7.0)], until=LAST)


def test_statement_counts_speak_for_their_own_quarter_and_today_for_the_days_after_it():
    rows = [{"date": q.isoformat(), "weightedAverageShsOut": n}
            for q, n in zip((date(2026, 12, 31), *QUARTERS), (999, 100, 98, 96, 0, 92))]   # one not over, one 0
    filed = SC.filed_in_statements(rows, today=TODAY)
    assert filed.newest == 100.0 and filed.current_from == date(2026, 10, 1)
    assert filed.in_force(101.0, LAST) == [
        (date(2025, 7, 1), 92.0), (date(2025, 10, 1), 96.0), (date(2026, 4, 1), 98.0),
        (date(2026, 7, 1), 100.0), (date(2026, 10, 1), 101.0)]


def test_going_back_through_the_filings_stops_at_a_split():
    def back(**counts: float) -> list:
        page = cover_page({f"2026-{month[1:]}-20": n for month, n in counts.items()})
        return [n for _day, n in SC.filed_on_cover(page, today=TODAY).in_force(100.0, LAST)]

    assert back(m01=95, m03=10, m06=101, m10=100) == [101.0, 100.0], "and does not start again before it"
    assert back(m06=140, m10=100) == [100.0], "in either direction, from 1.4 times on"
    assert back(m01=55, m03=65, m06=80, m10=100) == [55.0, 65.0, 80.0, 100.0], "growth is not a split"


@pytest.mark.parametrize("fmp, before, others", [(174, {}, None), (174, {"2025-10-16": 95}, 95),
                                                 (88, {"2025-10-16": 88}, 88)])
def test_the_newest_close_counts_todays_shares_even_before_the_newest_cover_date(fmp, before, others):
    """A cover page dated on the weekend, read before Monday's first close."""
    price = {d: 50.0 + i for i, d in enumerate(DAYS[:-4])}                          # to Friday 2026-12-18
    filed = SC.filed_on_cover(cover_page({**before, "2026-12-19": 100}), today=TODAY)
    days = SC.cap_days([(d, fmp * close) for d, close in price.items()], price, until=date(2026, 12, 18))
    got = SC.recount(days, 100.0, filed)
    assert [cap / price[d] for d, cap in got.caps] == 255 * [others or fmp] + [100]
    assert got.unvouched == (0 if others else 255)


def counting(*stretches: Tuple[int, float]) -> list:
    """Closes at a price that rises by 1, the newest on LAST, in stretches of ``(closes, count)``.
    A count of 0 repeats one cap over its stretch."""
    counts = [count for n, count in stretches for _ in range(n)]
    price = {d: 100.0 + i for i, d in enumerate(DAYS[-len(counts):])}
    return SC.cap_days([(d, price[d] * n if n else 1e4) for d, n in zip(price, counts)], price, until=LAST)


def told(days: list, got: SC.Recounted) -> list:
    """The count behind every recounted cap."""
    return [round(cap / d.close, 1) for d, (_day, cap) in zip(days, got.caps)]


def test_from_the_first_close_that_counts_todays_shares_on_every_later_one_does():
    """An odd stretch between two that agree is FMP's; the closes before the first of them may be right,
    and with no filing nobody can say."""
    days = counting((3, 80), (4, 100), (5, 120), (2, 100))
    got = SC.recount(days, 100.0)
    assert told(days, got) == 3 * [80] + 11 * [100]
    assert (got.changed, got.unvouched, got.vouched_from) == (5, 3, days[3].day)
    opens_repeated = counting((3, 0), (4, 100))
    assert told(opens_repeated, SC.recount(opens_repeated, 100.0)) == 7 * [100]


def test_a_recounted_cap_is_in_whole_dollars_like_the_ones_fmp_sends():
    [(_day, cap)] = SC.recount([SC.CapDay(LAST, 2.17e12, 736.8901, False)], 2_556_241_003.7).caps
    assert cap == round(736.8901 * 2_556_241_003.7) != 736.8901 * 2_556_241_003.7


def test_only_the_closes_since_the_last_split_sized_step_decide():
    """Two splits FMP carried back into nothing. Each close counts today's shares beside its own price."""
    days = [SC.CapDay(d, close * 100.0, close, False)
            for d, close in zip(DAYS[-15:], [600.0 + i for i in range(5)] + [200.0 + i for i in range(5)]
                                + [100.0 + i for i in range(5)])]
    got = SC.recount(days, 100.0)
    assert (got.changed, got.unvouched, got.vouched_from) == (0, 10, days[9].day + timedelta(days=1))


@pytest.mark.parametrize("first, count, vouched_from", [
    (date(2026, 8, 7), 115, date(2026, 10, 1)), (date(2026, 7, 1), 96, None),
    (date(2026, 1, 9), 115, date(2026, 4, 1)), (date(2026, 1, 8), 92, None),
], ids=["listed in a quarter", "on its first day", "349 days ago", "350 days ago: that is where the closes begin"])
def test_an_average_says_nothing_about_the_quarter_a_company_was_listed_in(first, count, vouched_from):
    """It counts the shares sold at the listing for a part of that quarter only."""
    filed = SC.filed_in_statements([{"date": q.isoformat(), "weightedAverageShsOut": n}
                                    for q, n in zip(QUARTERS, (96, 94, 92, 90, 88))], today=TODAY)
    days = counting((sum(d >= first for d in DAYS), 115))
    got = SC.recount(days, 100.0, filed)
    assert days[0].day == first and got.vouched_from == vouched_from
    assert (told(days, got)[0], told(days, got)[-1]) == (count, 100)


def test_a_repeated_cap_takes_todays_count_and_not_the_average_of_a_quarter_the_count_rose_in():
    """The average of the quarter to 2026-08-31 counts the days before new shares were sold too."""
    filed = SC.filed_in_statements([{"date": day, "weightedAverageShsOut": n} for day, n in
                                    (("2026-11-30", 100), ("2026-08-31", 80))], today=TODAY)
    days = counting((170, 100), (5, 0), (85, 100))                      # repeated 2026-08-21 to 08-27
    assert [d.day for d in days if d.stuck][-1] == date(2026, 8, 27)
    assert told(days, SC.recount(days, 100.0, filed)) == 260 * [100]


# ── The rule names no company, and the preview shows the same figures ────────────────


def test_the_rule_names_no_company():
    code = "\n".join([Path(SC.__file__).read_text(), *(
        inspect.getsource(f) for f in (J.current_counts, J._own_rows, J._filed_counts, J.check_share_counts))])
    words = set(code.replace("(", " ").replace(")", " ").replace('"', " ").replace("'", " ").replace(",", " ").split())
    seed = json.loads((BACKEND / "data" / "trillion_club_seed.json").read_text())["companies"]
    assert len(seed) >= 16
    for c in seed:
        assert c["display_name"].lower() not in code.lower(), c["display_name"]
        for symbol in filter(None, [c.get("cap_symbol"), *(c.get("symbol_aliases") or []), *(c.get("ciks") or [])]):
            assert symbol not in words, symbol


def test_the_real_clients_take_the_calls_the_job_makes():
    """``World`` accepts them; this is what says the real ones do too."""
    from app.integrations.fmp import FMPClient
    from app.integrations.sec_edgar import SECEdgarClient
    from app.services.price_service import PriceService

    for method, args, kw in (
        (FMPClient.get_historical_market_cap, ("X",), {"from_date": "", "to_date": "", "limit": 1}),
        (FMPClient.get_historical_prices, ("X",), {"from_date": "", "to_date": ""}),
        (FMPClient.get_income_statement, ("X",), {"period": "quarter", "limit": 1}),
        (SECEdgarClient.get_company_concept, ("1", J.SEC_SHARE_COUNT_TAG), {"taxonomy": "dei"}),
        (PriceService.get_quotes_checked, (["X"],), {}),
        (PriceService.get_close_snapshots, (["X"],), {}),
    ):
        inspect.signature(method).bind(None, *args, **kw)
        assert inspect.iscoroutinefunction(method), method


def test_the_preview_shows_the_recounted_value_and_what_fmp_sent(capsys):
    import scripts.preview_trillion_club as P

    b, right = berkshire(), Listed("AAPL", 345.67, 14_570.2 * M, 14_532.2 * M)
    world = World(b, right)
    rows = asyncio.run(P.preview_membership([row("BRK-B", cap=None), row("AAPL", cap=None)], world, NOW, None,
                                            quotes=world, sec=world))
    got = {r["slug"]: r for r in rows}
    assert got["brk-b"]["state"]["last_market_cap"] == value(b, 2_125.520 * M) and got["brk-b"]["error"] is None
    assert got["aapl"]["state"]["last_market_cap"] == right.cap(LAST) and got["aapl"]["recounted"] is None
    P.print_membership(rows, NOW)
    out = capsys.readouterr().out
    assert "$1.249T" in out and "FMP sent $2.175T on 3,700M shares; the company has 2,126M" in out


def test_the_preview_reports_a_count_it_cannot_settle_instead_of_a_value():
    import scripts.preview_trillion_club as P

    t = tesla()
    t.cover = None
    down = Listed("AAPL", 345.67, 14_570.2 * M, 14_532.2 * M)
    world = World(t, down)
    world.no_feed = frozenset({"AAPL"})
    rows = asyncio.run(P.preview_membership([row("TSLA", cap=None), row("AAPL", cap=None)], world, NOW, None,
                                            quotes=world, sec=world))
    assert [r["state"] for r in rows] == [None, None]
    assert "CountUnknown" in rows[0]["error"] and "could not be read" in rows[1]["error"]


def test_the_preview_reads_the_apps_quotes_with_supabase_refused(monkeypatch):
    """The real price service, with only its screener pages stubbed: the preview's tripwire refuses
    every Supabase read, and the current counts come from the screener rows alone."""
    import scripts.preview_trillion_club as P
    from app.services import price_service

    async def pages(self):
        return [{"symbol": "TSLA", "price": 393.52, "marketCap": 393.52 * 3_952.758 * M, "isEtf": False}]

    monkeypatch.setattr(price_service, "_cache", {})
    monkeypatch.setattr(price_service.PriceService, "_fetch_universe_pages", pages)
    monkeypatch.setattr(database, "_supabase_client", None)
    P.install_supabase_tripwire()
    counts, failed = asyncio.run(J.current_counts(["TSLA"], price_service.PriceService()))
    assert failed == frozenset() and counts["TSLA"].count == pytest.approx(3_952.758 * M)
    assert counts["TSLA"].close_on(LAST) is None, "no stored close: the preview reads the price series"
