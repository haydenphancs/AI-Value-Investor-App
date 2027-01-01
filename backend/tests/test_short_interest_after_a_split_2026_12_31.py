"""After a stock split the short interest as a percentage of the free float is right from the first
session on, or none is shown.

The newest settlement counts the shares of its day and stands for two to five weeks; the float it is
divided by is today's. After a 10-for-1 split the stock page, Ask Cay AI and the paid report showed
0.22% where 2.22% is right, after a 1-for-10 they showed 22.22% (2026-12-31).

FMP does not change everything at once. Its quote counts the new shares from the first session on, its
price history some hours later. Its float row and the company's own count can be late by days, and by
the same days: the two old ones then agree with each other. Only the count behind the last 13F filings
is not changed by a later split, so it tells which shares the float row counts.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import math
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import app.integrations.finra_short_interest as finra
from app.services import _insider_common as common
from app.services import _insider_holdings as holdings
from app.services import chat_ownership_tool as cot
from app.services import corporate_actions_service as cas
from app.services import free_float as ff
from app.services import holders_service as hs
from app.services import price_service as prices
from app.services import short_interest_basis as sib
from app.services import stock_overview_service as sos
from app.services.agents import ticker_report_data_collector as C
from app.services.corporate_actions_service import CorporateActionsService
from app.services.free_float import filed_count
from app.services.short_interest_basis import RESTATED_KEY, on_one_share_basis
from app.utils import market_hours, period_labels
from app.utils.market_hours import ET, previous_trading_day
from _pinned_clock import pin_clock
from test_app_check_2026_12_28_short_interest import _fallback
from test_app_check_2026_12_31_ownership import _cold  # noqa: F401
from test_chat_ownership_blocks import _serve
from test_ownership_of_todays_company_2026_12_31 import (
    _Around, _no_split_memory, _report, _with_the_real_looks,  # noqa: F401
)
from test_stock_overview_cold_path import _priced, _service
from test_stock_overview_key_facts import _Price, _bundle, _svc

#: The split's first session, a Wednesday. The newest settlement FINRA had published was November 30.
_FIRST = date(2026, 12, 16)
_SETTLED = ("2026-12-15", "2026-11-30", "2026-11-13", "2026-10-30", "2026-10-15", "2026-09-30",
            "2026-09-15", "2026-08-31")
#: 2.0M of the 90M shares that trade freely, whichever shares one counts in; 6.38% more than three
#: months before.
_RIGHT, _CHANGE = 2.22, 6.38


def _at(monkeypatch, day=_FIRST, hour=11):
    """Every module that reads the clock sees ``hour`` o'clock in New York."""
    now = datetime(day.year, day.month, day.day, hour, tzinfo=ET).astimezone(timezone.utc)
    pin_clock(monkeypatch, now, market_hours, period_labels, common, holdings, hs, ff, sib, sos, cot,
              prices, C)

    class _Day(date):
        @classmethod
        def today(cls): return cls(now.year, now.month, now.day)

    monkeypatch.setattr(cas, "date", _Day)


@pytest.fixture(autouse=True)
def _that_morning(monkeypatch):
    async def nothing(*a, **k): return None

    _at(monkeypatch)
    monkeypatch.setattr(CorporateActionsService, "_db_get", nothing)
    monkeypatch.setattr(CorporateActionsService, "_db_put", nothing)
    monkeypatch.setattr(cot, "_issuer_profile_flags", nothing)
    for name in ("_fresh_reads", "_fresh_views", "_last_probe", "_probe_inflight"):
        monkeypatch.setattr(cot, name, {})


def _short(newest="2026-11-30", ratio=1.0, first="9999"):
    """FINRA's answer: seven settlements, each 1% of 2.0M below the next one. A count from the split's
    ``first`` session on is in the new shares."""
    days = _SETTLED[_SETTLED.index(newest):][:7]
    counts = {d: round(2_000_000 * (1 - i / 100) * (ratio if d >= first else 1)) for i, d in enumerate(days)}
    return {"shares_short": counts[newest], "shares_short_prior_month": counts[days[1]],
            "short_percent_of_float": None, "short_ratio": 2.0, "settlement_date": newest,
            "short_change_3m": round((counts[newest] / counts[days[6]] - 1) * 100, 2),
            "history": [{"settlement_date": d, "shares_short": counts[d], "days_to_cover": 2.0}
                        for d in reversed(days)]}


class _Shorted(_Around):
    """`_Around`'s company (100M shares on the 13F day), 90% of it in the free float, 2.0M sold short on
    the newest settlement, before the split. ``late`` can also name FMP's "float" row."""

    def __init__(self, ratio=1.0, late=(), grown=1.0, short=None, adr=False, **around):
        super().__init__(ratio, late, grown, **around)
        self.summary["date"], self.adr, self.asked = self.end, adr, []
        self.shares = 100e6 * grown * (1.0 if "float" in late else ratio)
        self.shorted = _short() if short is None else short
        day = previous_trading_day(min(date.fromisoformat(d) for d in self.traded if d > self.end))
        while (self.session - day).days < 70:
            self.traded[str(day)], day = self.now if day >= self.first else 100.0, previous_trading_day(day)

    def row(self):
        return {"symbol": "ACME", "date": f"{self.session} 03:11:30", "freeFloat": 90.0,
                "outstandingShares": self.shares, "floatShares": 0.9 * self.shares}

    async def get_shares_float(self, t): return self.row()
    async def get_stock_price_quote(self, t): return {**self.quote, "isAdr": self.adr}

    async def get_historical_prices_non_split_adjusted(self, t, since=None, until=None):
        self.asked.append((since, until))
        return await super().get_historical_prices_non_split_adjusted(t, since, until)

    def looks(self):
        """The requests for the running quarter: one per stock and trading day."""
        return [window for window in self.asked if window[1] == str(self.session)]


def _kept(monkeypatch, fmp, evening=False):
    """What the stock page reads now and keeps for a day: the settled closes, oldest first (in the
    ``evening`` with today's), and the short interest as it restates it."""
    async def shorted(sym): return copy.deepcopy(fmp.shorted)

    monkeypatch.setattr(cas, "get_fmp_client", lambda: fmp)
    closes = [r for r in asyncio.run(fmp.get_historical_prices("ACME"))
              if evening or r["date"] < str(fmp.session)]
    plain = _bundle()
    return {**plain, "profile": {**plain["profile"], "isAdr": fmp.adr},
            "stock_historical": sorted(closes, key=lambda r: r["date"]), "shares_float": fmp.row(),
            "inst_ownership": [dict(fmp.summary)],
            "short_interest": asyncio.run(sos._short_interest_today("ACME", shorted))}


def _number(text):
    return None if text in (None, "—", "N/A") else float(str(text).rstrip("%"))


def _on_page(monkeypatch, fmp, kept=None):
    """(short % of float, 3-month change, days to cover) of the page's Key Stats, on ``kept``."""
    async def shorted(sym): return fmp.shorted

    svc = _svc(monkeypatch, kept or _kept(monkeypatch, fmp), quote=dict(fmp.quote))
    monkeypatch.setattr(sos, "get_short_interest", shorted)
    monkeypatch.setattr(cas, "get_fmp_client", lambda: fmp)
    return _three(asyncio.run(svc.get_key_facts("ACME"))["rows"])


def _three(rows):
    return tuple(_number(rows.get(label)) for label in ("Short % of Float", "3M Short Change", "Days to Cover"))


def _in_chat(monkeypatch, fmp, held, degraded=(), short=None):
    """The same three in Ask Cay AI's answer, on the Holders answer ``held``."""
    async def shorted(sym): return copy.deepcopy(fmp.shorted if short is None else short)

    monkeypatch.setattr(cas, "get_fmp_client", lambda: fmp)
    monkeypatch.setattr(finra, "get_short_interest", shorted)
    _serve(monkeypatch, held, degraded)
    block = asyncio.run(cot.fetch_ownership("ACME"))["short_interest"]
    return tuple(_number(block.get(key)) for key in (
        "percent_of_float", "change_3_months_percent", "days_to_cover"))


def _in_report(monkeypatch, fmp, held, **more):
    """The same three in the paid report, and the counts its chart draws."""
    out = _report(monkeypatch, fmp, held, adr=fmp.adr, **{
        "restate": sib.restate_short_interest_for_splits, "short_interest": copy.deepcopy(fmp.shorted),
        "shares_float": fmp.row(), **more})
    row = out.shares_float or {}
    signals = C._build_hidden_market_signals(
        held, out.short_interest, row.get("floatShares"), outstanding=row.get("outstandingShares"),
        company=C.company_count(out.profile, out.quote))
    shown = (signals or {}).get("short_interest") or {}
    return (shown.get("percent_of_float"), shown.get("change_3m"), shown.get("days_to_cover")), [
        point["shares_short"] for point in shown.get("history") or []]


def _holders(monkeypatch, fmp):
    """(the Holders answer built now, what degraded)"""
    *_, degraded, out = _with_the_real_looks(monkeypatch, fmp)
    return out, degraded


def _everywhere(monkeypatch, fmp, kept=None, held=None):
    """The three short percentages: on the page, in the chat, in the report. ``kept`` and ``held`` are
    the page's bundle and the Holders answer, else both are read now. No split changes the other two
    figures."""
    held, degraded = held or _holders(monkeypatch, fmp)
    page, chat = _on_page(monkeypatch, fmp, kept), _in_chat(monkeypatch, fmp, held, degraded)
    report, _ = _in_report(monkeypatch, fmp, held)
    assert page[1:] == chat[1:] == report[1:] == (_CHANGE, 2.0)
    return page[0], chat[0], report[0]


# ── the three screens ──────────────────────────────────────────────────────────────────

LATE = [(), ("float",), ("count",), ("float", "count"), ("history",), ("float", "count", "history")]


@pytest.mark.parametrize("bell", [False, True])
@pytest.mark.parametrize("late", LATE, ids=lambda late: "+".join(late) or "nothing")
@pytest.mark.parametrize("ratio", [10.0, 2.0, 1.5, 0.1])
def test_on_a_splits_first_day_all_three_show_the_right_percentage(monkeypatch, ratio, late, bell):
    """Whichever of FMP's answers is late, and before the first bell as well as after it."""
    _at(monkeypatch, hour=11 if bell else 8)
    fmp = _Shorted(ratio, late, bell=bell)
    assert _everywhere(monkeypatch, fmp) == (_RIGHT, _RIGHT, _RIGHT)
    assert len(fmp.looks()) == 1, "one look per stock and day, for all three"


@pytest.mark.parametrize("late", LATE[:4], ids="+".join)
@pytest.mark.parametrize("ratio", [10.0, 0.1])
def test_two_sessions_later_too(monkeypatch, ratio, late):
    assert _everywhere(monkeypatch, _Shorted(ratio, late, days=2)) == (_RIGHT,) * 3


@pytest.mark.parametrize("late,shown", [((), _RIGHT), (("count",), _RIGHT), (("float",), None)])
@pytest.mark.parametrize("ratio", [10.0, 0.1])
def test_a_week_later_a_float_still_in_the_old_shares_is_no_answer(monkeypatch, ratio, late, shown):
    """FMP had changed all its counts within a week."""
    assert _everywhere(monkeypatch, _Shorted(ratio, late, days=8)) == (shown,) * 3


@pytest.mark.parametrize("newer", [False, True])
@pytest.mark.parametrize("late", LATE, ids="+".join)
@pytest.mark.parametrize("ratio", [10.0, 1.5, 0.1])
def test_on_answers_kept_since_the_evening_before(monkeypatch, ratio, late, newer):
    """The page keeps its closes and its float for a day, and the chat and the report the Holders answer.
    ``newer``: another screen has read FMP's float row since."""
    _at(monkeypatch, date(2026, 12, 15), 19)
    before = _Shorted()
    kept, held = _kept(monkeypatch, before, evening=True), _holders(monkeypatch, before)
    _at(monkeypatch)
    fmp = _Shorted(ratio, late)
    if newer:
        ff.newest_float_row("ACME", fmp.row())
    assert _everywhere(monkeypatch, fmp, kept, held) == (_RIGHT,) * 3
    assert len(fmp.looks()) == 1


class _Tomorrow(_Shorted):
    """The split begins tomorrow. FMP has divided its whole price history already, nothing else."""

    def __init__(self, coming):
        super().__init__()
        self.coming = coming

    async def get_historical_prices(self, *a, **k):
        return [{**r, "close": r["close"] / self.coming} for r in await super().get_historical_prices(*a, **k)]


@pytest.mark.parametrize("coming", [10.0, 1.5, 0.1])
def test_the_evening_before_a_split_nothing_has_changed(monkeypatch, coming):
    _at(monkeypatch, date(2026, 12, 15), 19)
    fmp = _Tomorrow(coming)
    assert _everywhere(monkeypatch, fmp, _kept(monkeypatch, fmp, evening=True)) == (_RIGHT,) * 3
    assert _everywhere(monkeypatch, fmp) == (_RIGHT,) * 3


#: The states nobody can tell, for FMP's few days: (the split, the company's growth, is the float late)
_UNTOLD = {*((0.1, grown, True) for grown in (0.85, 1.22, 1.39, 2.5)), (3.0, 2.5, True), (3.0, 0.85, False)}


@pytest.mark.parametrize("late", LATE[:4], ids="+".join)
@pytest.mark.parametrize("grown,right", [(0.85, 2.61), (1.22, 1.82), (1.39, 1.6), (2.5, 0.89)])
@pytest.mark.parametrize("ratio", [10.0, 3.0, 0.1])
def test_beside_a_poor_count_of_the_13f_day_it_is_right_or_unknown(monkeypatch, ratio, grown, right, late):
    """FMP counted too few shares on the 13F day for 11 of 84 companies: NuScale has 2.5 times as many,
    Tesla 1.22 times. Most float rows can still be told. A late one after a reverse split cannot: it
    would also fit a company that has grown."""
    untold = (ratio, grown, "float" in late) in _UNTOLD
    assert _everywhere(monkeypatch, _Shorted(ratio, late, grown)) == (None if untold else right,) * 3


@pytest.mark.parametrize("grown,right", [(0.85, 2.61), (1.0, _RIGHT), (1.22, 1.82), (2.5, 0.89)])
def test_a_stock_without_a_split_reads_as_before(monkeypatch, grown, right):
    fmp = _Shorted(grown=grown)
    assert _everywhere(monkeypatch, fmp) == (right,) * 3
    assert len(fmp.looks()) == 1


@pytest.mark.parametrize("ratio", [1.0, 10.0, 0.1])
def test_a_stock_without_short_interest_has_none_after_a_split_either(monkeypatch, ratio):
    fmp, nothing = _Shorted(ratio, short={}), (None, None, None)
    held, degraded = _holders(monkeypatch, fmp)
    assert _on_page(monkeypatch, fmp) == _in_chat(monkeypatch, fmp, held, degraded) == nothing
    assert _in_report(monkeypatch, fmp, held) == (nothing, [])


@pytest.mark.parametrize("ratio,text", [(10.0, "20.00 million shares"), (0.1, "200,000 shares")])
def test_every_count_shown_is_in_todays_shares(monkeypatch, ratio, text):
    """The chart of the report and the number the chat names stand beside the percentage."""
    fmp = _Shorted(ratio)
    held, degraded = _holders(monkeypatch, fmp)
    _, chart = _in_report(monkeypatch, fmp, held)
    assert chart == [round(20_000 * ratio * percent) for percent in range(94, 101)]
    assert _in_chat(monkeypatch, fmp, held, degraded)[0] == _RIGHT
    assert asyncio.run(cot.fetch_ownership("ACME"))["short_interest"]["shares_short"] == text


@pytest.mark.parametrize("first", ["2026-12-15", "2026-12-16"])
@pytest.mark.parametrize("ratio", [10.0, 0.1])
def test_a_settlement_on_the_splits_first_day_is_in_the_new_shares_already(monkeypatch, ratio, first):
    """On the day before it is not. Read on December 28, when the settlement of the 15th is out."""
    _at(monkeypatch, date(2026, 12, 28))
    fmp = _Shorted(ratio, days=_sessions_since(first), short=_short("2026-12-15", ratio, first))
    assert str(fmp.first) == first
    assert _everywhere(monkeypatch, fmp) == (_RIGHT,) * 3


def _sessions_since(first):
    day, sessions = market_hours.session_trading_date(), 0
    while str(day) > first:
        day, sessions = previous_trading_day(day), sessions + 1
    return sessions


@pytest.mark.parametrize("day", [date(2027, 1, 4), date(2027, 1, 8)])
@pytest.mark.parametrize("ratio", [10.0, 0.1])
def test_after_new_year_a_split_of_december_is_still_known(monkeypatch, ratio, day):
    """The settlement of December 15 is the newest one until mid-January, and the quarter of the split
    is a finished one by then."""
    _at(monkeypatch, day)
    fmp = _Shorted(ratio, days=_sessions_since("2026-12-16"), short=_short("2026-12-15"))
    assert _everywhere(monkeypatch, fmp) == (_RIGHT,) * 3
    assert fmp.looks() == [("2026-11-26", str(day))], "35 days before December 31, and once"


def test_the_report_restates_a_count_once_when_both_its_steps_see_the_split(monkeypatch):
    """A trade whose price gives the split away makes the report read the year's splits for the
    3-month change: that step restates the newest count too."""
    async def seen(*a, **k): return [{"date": "2026-12-16", "numerator": 10, "denominator": 1}]

    fmp = _Shorted(10.0)
    held, _ = _holders(monkeypatch, fmp)
    (percent, change, _), chart = _in_report(monkeypatch, fmp, held, split_rows=seen)
    assert (percent, change, chart[-1]) == (_RIGHT, _CHANGE, 20_000_000)


# ── nobody could look ──────────────────────────────────────────────────────────────────

class _NoTradedPrices(_Shorted):
    async def get_historical_prices_non_split_adjusted(self, t, since=None, until=None):
        self.asked.append((since, until))
        raise RuntimeError("503")


@pytest.mark.parametrize("ratio,late,grown,shown", [
    (1.0, (), 1.0, _RIGHT), (10.0, ("float", "count"), 1.0, _RIGHT),    # the shares of the 13F day
    (10.0, (), 1.0, None), (0.1, (), 1.0, None),                        # others: a split, maybe
    (1.0, (), 1.22, None),                                              # new shares here, but who knows
])
def test_without_the_look_only_the_shares_of_the_13f_day_give_a_percentage(monkeypatch, ratio, late, grown, shown):
    assert _everywhere(monkeypatch, _NoTradedPrices(ratio, late, grown)) == (shown,) * 3


@pytest.mark.parametrize("late,page,rest", [
    ((), None, _RIGHT),                     # the company's count confirms the split to the Holders build
    (("count",), None, None),
    (("float",), _RIGHT, _RIGHT),           # both sides still of the 13F day
    (("float", "count"), _RIGHT, _RIGHT),
], ids=lambda v: "+".join(v) if isinstance(v, tuple) else str(v))
def test_a_five_for_four_is_right_or_unknown(monkeypatch, late, page, rest):
    """In the prices it looks like a spin-off, which changes no share count."""
    fmp = _Shorted(1.25, late)
    held, _ = _holders(monkeypatch, fmp)
    assert held.ownership_detail.split_possible is True
    assert _everywhere(monkeypatch, fmp) == (page, rest, rest)


def test_an_unnamed_step_older_than_any_settlement_in_use_is_forgotten(monkeypatch):
    """It would leave the percentage out for a whole quarter."""
    fmp = _Shorted(1.25, ("count",), days=28, short=_short("2026-11-30", 1.25, "2026-08-31"))
    assert (_FIRST - fmp.first).days > 35
    held, _ = _holders(monkeypatch, fmp)
    assert held.ownership_detail.split_possible is False
    assert _everywhere(monkeypatch, fmp) == (_RIGHT,) * 3


class _Slow(_Shorted):
    """FMP's traded prices come when ``self.release`` is set."""
    release: asyncio.Event

    async def get_historical_prices_non_split_adjusted(self, t, since=None, until=None):
        rows = await super().get_historical_prices_non_split_adjusted(t, since, until)
        await self.release.wait()
        return rows


def test_a_slow_look_holds_no_page_up_and_serves_the_next_one(monkeypatch):
    fmp = _Slow(10.0)
    svc = _svc(monkeypatch, _kept(monkeypatch, fmp), quote=dict(fmp.quote))
    monkeypatch.setattr(sos, "_SPLIT_LOOK_WAIT", 0.05)

    async def two_pages():
        fmp.release = asyncio.Event()
        first = (await asyncio.wait_for(svc.get_key_facts("ACME"), 2))["rows"]
        fmp.release.set()
        await asyncio.sleep(0.05)
        return _three(first), _three((await svc.get_key_facts("ACME"))["rows"])

    assert asyncio.run(two_pages()) == ((None, _CHANGE, 2.0), (_RIGHT, _CHANGE, 2.0))
    assert len(fmp.looks()) == 1


# ── the page's own ways ────────────────────────────────────────────────────────────────

def _overview(monkeypatch, fmp, fundamentals=None):
    """(the whole overview as the app asks for it, the service)"""
    async def live(*a, **k): return {"quote": dict(fmp.quote), "chart_data": []}

    svc = _service()
    svc.price = _Price(dict(fmp.quote))
    _priced(monkeypatch, svc, fundamentals=_kept(monkeypatch, fmp))
    monkeypatch.setattr(svc, "_get_volatile", live)
    if fundamentals is not None:
        monkeypatch.setattr(svc, "_get_fundamentals", fundamentals)
    return asyncio.run(asyncio.wait_for(svc.get_overview("ACME", "3M", "1day", False), 5)), svc


def _rows(overview):
    return {item.label: item.value for group in overview.key_statistics_groups for item in group.statistics}


@pytest.mark.parametrize("late", [(), ("float", "count"), ("history",)], ids="+".join)
@pytest.mark.parametrize("ratio", [10.0, 0.1])
def test_the_whole_overview_shows_it_and_its_floats_too(monkeypatch, ratio, late):
    """Ask Cay AI's Key Stats tool reads the same card without another request."""
    fmp = _Shorted(ratio, late)
    overview, svc = _overview(monkeypatch, fmp)
    rows = _rows(overview)
    assert (rows["Short % of Float"], rows["3M Short Change"], rows["Days to Cover"]) == ("2.22%", "+6.38%", "2.00")
    assert rows["Free Float"] == ("900.00M" if ratio > 1 else "9.00M")
    assert asyncio.run(svc.get_key_facts("ACME"))["rows"]["Short % of Float"] == "2.22%"
    assert len(fmp.looks()) == 1


def test_an_overview_that_cannot_load_fails_as_before(monkeypatch):
    async def down(ticker): raise RuntimeError("no fundamentals")

    with pytest.raises(RuntimeError, match="no fundamentals"):
        _overview(monkeypatch, _Shorted(10.0), fundamentals=down)


def test_the_look_is_one_leg_and_never_the_whole_page(monkeypatch):
    def broken(*a, **k): raise ValueError("odd prices")

    monkeypatch.setattr(sos, "history_in_todays_shares", broken)
    overview, _ = _overview(monkeypatch, _Shorted(10.0))
    rows = _rows(overview)
    assert rows["Short % of Float"] in ("—", "N/A") and rows["Days to Cover"] == "2.00"


@pytest.mark.parametrize("change", [
    {"price": None}, {"previousClose": 31.0},       # no live price, or one of shares nobody can name
])
def test_a_quote_that_shows_no_split_is_no_look(monkeypatch, change):
    fmp = _Shorted(10.0)
    fmp.quote.update(change)
    svc = _svc(monkeypatch)
    kept = _kept(monkeypatch, _Shorted())
    monkeypatch.setattr(cas, "get_fmp_client", lambda: fmp)
    assert asyncio.run(svc._running_splits("ACME", kept, fmp.quote)) is None
    assert fmp.asked == []
    assert asyncio.run(svc._running_splits("ACME", {**kept, "stock_historical": []}, _Shorted().quote)) is None


def test_the_look_reads_the_newest_closes_of_a_long_history(monkeypatch):
    """The page keeps five years of them, oldest first."""
    fmp = _Shorted(10.0, days=20)
    svc, kept = _svc(monkeypatch), _kept(monkeypatch, fmp)
    old = [{"date": str(date(2022, 1, 3) + timedelta(days=i)), "close": 5.0} for i in range(1200)]
    found = asyncio.run(svc._running_splits(
        "ACME", {**kept, "stock_historical": old + kept["stock_historical"]}, fmp.quote))
    assert [(r["date"], r["numerator"], r["denominator"]) for r in found] == [(str(fmp.first), 10, 1)]


@pytest.mark.parametrize("read", [None, "x", []])
def test_an_unreadable_quote_or_bundle_is_no_look_either(monkeypatch, read):
    svc, kept = _svc(monkeypatch), _kept(monkeypatch, _Shorted())
    assert asyncio.run(svc._running_splits("ACME", kept, read)) is None
    assert asyncio.run(svc._running_splits("ACME", {"profile": read, "stock_historical": read}, None)) is None


@pytest.mark.parametrize("ratio", [1.0, 10.0])
def test_an_adr_is_read_as_before_and_not_looked_for(monkeypatch, ratio):
    """Its split says nothing about the ordinary shares behind it. All three leave it alone alike."""
    fmp = _Shorted(ratio, grown=2.5, adr=True)
    shown = 0.89 if ratio == 1.0 else 0.09
    assert _on_page(monkeypatch, fmp)[0] == shown and fmp.asked == []
    assert _everywhere(monkeypatch, fmp) == (shown,) * 3


@pytest.mark.parametrize("ratio", [1.0, 10.0])
def test_nor_by_a_look_for_its_insiders_that_failed(monkeypatch, ratio):
    """The Holders build looks for a split of the US share: a price filed before one does not tell how many
    ordinary shares it is. The chat took that look's failure for a split that may be missing, and alone
    of the three left the percentage out."""
    fmp = _NoTradedPrices(ratio, grown=2.5, adr=True)
    held, degraded = _holders(monkeypatch, fmp)
    assert hs.INSIDER_SPLITS_UNREAD in degraded
    assert _everywhere(monkeypatch, fmp, held=(held, degraded)) == (0.89 if ratio == 1.0 else 0.09,) * 3
    # Without the quote nobody knows that it is one: a percentage only where the counts agree.
    unknown = held.model_copy(update={"ownership_detail": held.ownership_detail.model_copy(update={"is_adr": None})})
    assert _in_chat(monkeypatch, fmp, unknown, degraded)[0] is None


@pytest.mark.parametrize("ratio,late,grown,shown", [
    (1.0, (), 1.0, 2.22), (1.0, (), 1.08, 2.06), (10.0, ("float", "count"), 1.0, 2.22),
    (10.0, (), 1.0, None), (0.1, ("count",), 1.0, None),     # 0.22% and 22.22%
    (1.0, (), 1.22, None),                                   # it cannot tell growth from a split
])
def test_the_fallback_page_looks_for_no_split_and_shows_only_what_needs_none(monkeypatch, ratio, late, grown, shown):
    fmp = _Shorted(ratio, late, grown)
    profile = {"symbol": "ACME", "companyName": "Acme", "currency": "USD", **fmp.quote}

    def answer(summary):
        async def read(ticker): return summary

        page = _fallback(monkeypatch, profile, fmp.row(), fmp.shorted)
        from app.api.v1.endpoints import stocks
        monkeypatch.setattr(type(stocks.get_fmp_client()), "get_institutional_ownership_summary",
                            staticmethod(read), raising=True)
        return asyncio.run(page)

    found = answer(fmp.summary)
    assert found.get("short_percent_float") == shown
    assert found["float_shares"] == 0.9 * fmp.shares and found["percent_insiders"] == 10.0
    # A company with no 13F filing has nothing to compare with.
    assert "short_percent_float" in answer([])


# ── the chat and the report ────────────────────────────────────────────────────────────

def test_the_chat_says_when_the_float_cannot_be_told(monkeypatch, caplog):
    """Its counts go with the percentage: one of them could be of the old shares."""
    fmp = _Shorted(0.1, ("float",), 2.5)
    held, degraded = _holders(monkeypatch, fmp)
    with caplog.at_level(logging.INFO, logger=cot.logger.name):
        assert _in_chat(monkeypatch, fmp, held, degraded) == (None, _CHANGE, 2.0)
    assert "ACME the float may count the shares from before a split" in caplog.text
    answer = asyncio.run(cot.fetch_ownership("ACME"))
    assert answer["short_interest"]["shares_short"] == "200,000 shares"
    assert {"public_float", "shares_outstanding"}.isdisjoint(answer["float"])
    assert answer["float"]["free_float_percent"] == 90.0


def test_the_report_without_a_holders_answer_is_right_or_unknown(monkeypatch):
    """The count of the 13F day comes with that answer."""
    for fmp, shown in ((_Shorted(10.0), None), (_Shorted(10.0, days=8), _RIGHT), (_Shorted(), _RIGHT)):
        cas._cache.clear()
        assert _in_report(monkeypatch, fmp, None)[0] == (shown, _CHANGE, 2.0)


@pytest.mark.parametrize("quote", [{}, {"previousClose": 31.0}])
def test_a_report_whose_quote_shows_no_split_has_not_looked(monkeypatch, quote):
    """No live price, or one beside a close of shares nobody can name."""
    fmp = _Shorted(grown=1.22)
    held, _ = _holders(monkeypatch, fmp)
    assert _in_report(monkeypatch, fmp, held)[0][0] == 1.82
    fmp.quote = {**fmp.quote, **quote} if quote else {}
    assert _in_report(monkeypatch, fmp, held)[0][0] is None
    fmp.adr = True                  # nobody looks for an ADR's: shown as before
    assert _in_report(monkeypatch, fmp, held)[0][0] == 1.82


def test_a_report_step_that_breaks_leaves_out_one_figure(monkeypatch, caplog):
    def broken(*a, **k): raise ValueError("odd counts")

    fmp = _Shorted(10.0)
    held, _ = _holders(monkeypatch, fmp)
    monkeypatch.setattr(C, "on_one_share_basis", broken)
    shown, chart = _in_report(monkeypatch, fmp, held)
    assert shown == (None, _CHANGE, 2.0) and len(chart) == 7
    assert "short interest beside a split failed for ACME: ValueError: odd counts" in caplog.text
    assert "[report-short-interest] ACME" in caplog.text


# ── what the Holders answer carries for it ─────────────────────────────────────────────

@pytest.mark.parametrize("fmp,possible", [
    (lambda: _Shorted(), False), (lambda: _Shorted(10.0), False), (lambda: _Shorted(1 / 150), False),
    (lambda: _Shorted(1.25), True), (lambda: _Shorted(1.25, adr=True), False),
])
def test_the_holders_answer_says_what_the_13f_day_counted_and_whether_a_split_can_be_missing(monkeypatch, fmp, possible):
    held, _ = _holders(monkeypatch, fmp())
    detail = held.ownership_detail
    assert detail.filed_count == pytest.approx(100e6) and detail.percent_base_day == "2026-09-30"
    assert detail.split_possible is possible


def test_a_look_that_failed_is_not_waited_for_a_second_time(monkeypatch):
    """Five seconds of a hanging provider are enough for one Holders build, and for one report."""
    real, asked = CorporateActionsService.get_running_split_rows, []

    async def counted(self, *a, **k):
        asked.append(k)
        return await real(self, *a, **k)

    monkeypatch.setattr(CorporateActionsService, "get_running_split_rows", counted)
    held, degraded = _holders(monkeypatch, _NoTradedPrices())
    assert hs.INSIDER_SPLITS_UNREAD in degraded and asked == [{}]
    _in_report(monkeypatch, _NoTradedPrices(), held)
    assert asked == [{}, {}]


def test_without_prices_a_split_can_be_missing(monkeypatch):
    class _NoPrices(_Shorted):
        async def get_historical_prices(self, *a, **k): return []

    assert _holders(monkeypatch, _NoPrices())[0].ownership_detail.split_possible is True
    assert _holders(monkeypatch, _NoPrices(adr=True))[0].ownership_detail.split_possible is False


# ── the rule alone ─────────────────────────────────────────────────────────────────────

def _split(day="2026-12-16", ratio=10.0):
    return {"symbol": "ACME", "date": day, "numerator": ratio if ratio > 1 else 1,
            "denominator": 1 if ratio > 1 else round(1 / ratio)}


def _floats(count): return {"floatShares": 0.9 * count, "outstandingShares": count, "freeFloat": 90.0}


_FILED = (100e6, "2026-09-30")


def _rule(short, count, splits, filed=_FILED, **k):
    """(the short count, the float row's share count or None) in today's shares, and nothing it was
    handed has changed."""
    row, splits = _floats(count), list(splits)
    before = copy.deepcopy((short, row, splits))
    short_now, row_now = on_one_share_basis(short, row, splits, filed=filed, **k)
    assert (short, row, splits) == before
    return short_now["shares_short"], row_now and row_now["outstandingShares"]


def test_without_a_split_it_hands_back_what_it_got():
    short, row = _short(), _floats(100e6)
    for splits in ([], (), [_split("2026-11-30")], [_split("2026-10-20")], [{"date": None}, "x"]):
        got = on_one_share_basis(short, row, splits, filed=_FILED)
        assert got[0] is short and got[1] is row


@pytest.mark.parametrize("short", [None, {}, [], "x", {"short_ratio": 2.0}, {"shares_short": None},
                                   {"shares_short": math.nan}, {"shares_short": "—"}, {"shares_short": 10 ** 400}])
def test_without_a_short_count_there_is_nothing_to_restate(short):
    row = _floats(100e6)
    got = on_one_share_basis(short, row, [_split()], filed=_FILED)
    assert got[0] is short and got[1] is row
    assert on_one_share_basis(short, None, [_split()]) == (short, {})


@pytest.mark.parametrize("row", [None, {}, [], {"freeFloat": 90.0}, {"floatShares": None, "outstandingShares": 1e9},
                                 {"floatShares": 0, "outstandingShares": 1e9}])
def test_without_a_float_the_count_is_restated_all_the_same(row):
    short, kept = on_one_share_basis(_short(), row, [_split()], filed=_FILED)
    assert short["shares_short"] == 20_000_000 and kept == (row or {})


def test_every_count_of_the_series_is_multiplied_and_the_two_ratios_stay():
    short = _short()
    now, _ = on_one_share_basis(short, None, [_split()])
    assert [h["shares_short"] for h in now["history"]] == [10 * h["shares_short"] for h in short["history"]]
    assert now["shares_short_prior_month"] == 10 * short["shares_short_prior_month"]
    same = ("short_ratio", "short_change_3m", "settlement_date", "short_percent_of_float")
    assert [now[k] for k in same] == [short[k] for k in same]
    assert {h["days_to_cover"] for h in now["history"]} == {2.0}
    # An odd point of the series and a missing prior month stay as they are.
    odd = {"shares_short": 5, "settlement_date": "2026-11-30", "history": [None, {"shares_short": None}, "x"]}
    assert on_one_share_basis(odd, None, [_split(ratio=0.1)])[0]["history"] == odd["history"]
    assert "history" not in on_one_share_basis({"shares_short": 5, "settlement_date": "2026-11-30"}, None, [_split()])[0]


@pytest.mark.parametrize("settled,ratio", [("2026-12-14", 10), ("2026-12-15", 10), ("2026-12-16", 1), ("2026-12-17", 1)])
def test_only_a_settlement_from_before_the_first_session_is_in_the_old_shares(settled, ratio):
    short = {"shares_short": 1_000, "settlement_date": settled}
    assert _rule(short, 1000e6, [_split()])[0] == 1_000 * ratio


def test_the_newest_point_of_the_series_dates_a_count_without_a_date():
    short = {**_short(), "settlement_date": None}
    assert _rule(short, 1000e6, [_split()]) == (20_000_000, 1000e6)
    assert _rule(short, 100e6, [_split("2026-10-20")]) == (2_000_000, 100e6)     # it lies within the series
    # With no date at all nobody knows which shares it counts; without a split it does not matter.
    undated = {"shares_short": 2_000_000}
    assert _rule(undated, 1000e6, [_split()]) == (2_000_000, None)
    assert _rule(undated, 100e6, []) == (2_000_000, 100e6)


@pytest.mark.parametrize("count,behind", [(100e6, 20), (200e6, 10), (2000e6, 1)])
def test_of_two_splits_a_late_float_can_miss_one_or_both(count, behind):
    splits = [_split("2026-12-14", 2.0), _split("2026-12-16", 10.0)]
    assert _rule(_short(), count, splits) == (40_000_000, count * behind)
    assert _rule(_short(), count, splits[::-1]) == (40_000_000, count * behind)


def test_a_restated_count_remembers_every_split_it_was_restated_for():
    first, second = _split("2026-12-01", 2.0), _split("2026-12-16", 10.0)
    once, _ = on_one_share_basis({**_short(), RESTATED_KEY: [first]}, None, [second])
    assert once["shares_short"] == 20_000_000
    assert on_one_share_basis(once, None, [first, second])[0] is once


def test_a_series_restated_for_an_older_split_takes_the_new_one_too():
    """The page's bundle of the evening before, out of the database: an October split lies within its
    series, and the next one comes in the morning."""
    class _October:
        async def get_split_rows(self, *a): return [_split("2026-10-20", 2.0)]
        async def unclassified_adjustment_dates_or_none(self, *a): return []

    kept = asyncio.run(sib.restate_short_interest_for_splits(
        "ACME", _short("2026-11-30", 2.0, "2026-10-20"), owner=SimpleNamespace(corporate_actions=_October())))
    assert (kept["shares_short"], kept["short_change_3m"]) == (4_000_000, _CHANGE)
    both = [_split("2026-10-20", 2.0), _split()]
    assert _rule(json.loads(json.dumps(kept)), 2000e6, both) == (40_000_000, 2000e6)


@pytest.mark.parametrize("done,count", [
    ([_split()], 2_000_000),                                 # the same split
    ([_split("2026-12-17")], 2_000_000),                     # dated on the next session
    ([_split("2026-10-20", 2.0)], 20_000_000),               # an older one: this one is new
    ([_split("2026-10-20", 2.0), _split()], 2_000_000),
])
def test_a_count_restated_before_is_not_multiplied_again(done, count):
    """`restate_short_interest_for_splits` names the splits on the copy it makes."""
    got, _ = on_one_share_basis({**_short(), RESTATED_KEY: done}, None, [_split("2026-10-20", 2.0), _split()])
    assert got["shares_short"] == count
    again, _ = on_one_share_basis(got, None, [_split("2026-10-20", 2.0), _split()])
    assert again is got


def test_a_float_beside_a_restated_count_is_judged_by_its_splits_too():
    short = {**_short(), RESTATED_KEY: [_split()]}
    assert _rule(short, 100e6, []) == (2_000_000, 1000e6)
    assert _rule(short, 1000e6, []) == (2_000_000, 1000e6)


def test_a_bundle_stored_before_this_is_left_alone():
    """Its mark was True: for which splits, it does not say. Gone with the next day's bundle."""
    short, row = {**_short(), RESTATED_KEY: True}, _floats(1000e6)
    got = on_one_share_basis(short, row, [_split()], filed=_FILED)
    assert got[0] is short and got[1] is row


@pytest.mark.parametrize("count,ratio,shown", [
    (1000e6, 10.0, 1), (100e6, 10.0, 10), (10e6, 0.1, 1), (100e6, 0.1, 0.1),     # the 13F day's shares
    (909e6, 10.0, 1), (1111e6, 10.0, 1),                                         # a tenth apart
    (250e6, 10.0, 10), (2500e6, 10.0, 1),                                        # NuScale's growth
    (25e6, 0.1, 1), (250e6, 0.1, None),
    (250e6, 2.0, None), (550e6, 2.0, 1), (650e6, 2.0, None),                     # at most three times as many
    (40e6, 10.0, None), (30e6, 2.0, None),                                       # fewer than there can be
])
def test_which_shares_a_float_row_counts_in_the_first_week(count, ratio, shown):
    got = _rule(_short(), count, [_split(ratio=ratio)])[1]
    assert got == (None if shown is None else pytest.approx(count * shown))


@pytest.mark.parametrize("first,fresh", [("2026-12-10", True), ("2026-12-09", False)])
def test_a_week_after_the_split_the_row_counts_as_sent(first, fresh):
    splits = [_split(first)]
    for unknown in ((None, "2026-09-30"), (100e6, None), (100e6, "x"), (0, "2026-09-30"), (math.nan, "2026-09-30")):
        assert _rule(_short(), 700e6, splits, unknown) == (20_000_000, None if fresh else 700e6)
    assert _rule(_short(), 250e6, [_split(first, 2.0)]) == (4_000_000, None if fresh else 250e6)
    assert _rule(_short(), 700e6, [_split("2026-12-01", 2.0), _split(first)], (None, None))[1] == (
        None if fresh else 700e6)
    assert _rule(_short(), 100e6, splits) == (20_000_000, 1000e6 if fresh else None)


def test_a_split_of_the_13f_days_own_quarter_is_in_its_count():
    """Only a split after that day multiplies it."""
    for day in ("2026-09-22", "2026-09-30"):
        splits = [_split(day, 2.0), _split("2026-12-16", 10.0)]
        assert _rule(_short(), 1000e6, splits) == (20_000_000, 1000e6)
    assert _rule(_short(), 1000e6, splits, (100e6, "2026-09-18"))[1] is None     # 2,000M expected


@pytest.mark.parametrize("count,splits,shown", [
    (100e6, [], True), (109e6, [], True), (122e6, [], False), (1000e6, [], False),
    (1000e6, [_split()], True), (100e6, [_split()], True), (1400e6, [_split()], False),
])
def test_when_nobody_could_look_the_row_has_to_fit_the_13f_day(count, splits, shown):
    """The known splits count: another one may have come since."""
    got = _rule(_short(), count, splits, looked=False)[1]
    assert (got is not None) is shown
    assert _rule(_short(), 100e6, [], (None, None), looked=False)[1] is None


def test_a_row_without_a_share_count_is_restated_by_nobody():
    row = {"floatShares": 90e6}
    assert on_one_share_basis(_short(), row, [], filed=_FILED)[1] is row
    assert on_one_share_basis(_short(), row, [_split()], filed=_FILED)[1] is None


@pytest.mark.parametrize("summary,found", [
    ({"numberOf13Fshares": 70e6, "ownershipPercent": 70.0, "date": "2026-09-30"}, (100e6, "2026-09-30")),
    ([{"numberOf13Fshares": 70e6, "ownershipPercent": 70.0, "date": "2026-09-30"}], (100e6, "2026-09-30")),
    ({"numberOf13Fshares": 70e6, "ownershipPercent": 0, "date": "2026-09-30"}, (None, "2026-09-30")),
    ({"ownershipPercent": 70.0}, (None, None)), (None, (None, None)), ([], (None, None)), ({}, (None, None)),
    ("x", (None, None)), ([None], (None, None)),
])
def test_the_count_behind_the_13f_filings(summary, found):
    assert filed_count(summary) == found


# ── the look ───────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("ratio,days,named", [
    (1.0, 0, True), (10.0, 0, True), (1 / 150, 0, True), (1.25, 0, False), (1.25, 24, False), (1.25, 28, True),
    (0.8, 0, False), (1.09, 0, True), (1.12, 0, False), (0.92, 0, True),
])
def test_an_unnamed_step_of_the_last_weeks_is_could_not_look(monkeypatch, ratio, days, named):
    """35 days: 24 sessions are 34 of them, 28 are 41. A step under a tenth is no split."""
    fmp = _Shorted(ratio, days=days)
    monkeypatch.setattr(cas, "get_fmp_client", lambda: fmp)
    rows = asyncio.run(fmp.get_historical_prices("ACME"))
    plain, strict = (asyncio.run(CorporateActionsService().get_running_split_rows("ACME", rows, **more))
                     for more in ({}, {"all_named": True}))
    assert strict == (plain if named else None) and plain is not None
    assert len(fmp.looks()) == 1, "both answers come from one request"
