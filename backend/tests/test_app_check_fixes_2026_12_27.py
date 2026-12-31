"""The second group of the whole-app check (2026-12-27): the server half.

1. "People Also Check" shows US listings only. Every card is priced behind a "$", so LG
   Electronics read "$177,800.00" (Korean won) under Apple's page.
2. The Congress "Last 12 Months" total and its chart count the trailing 365 days, like the
   insider card beside them. They counted whole calendar months, so Apple's $5M-$25M sale of
   Dec 30, 2025 was the first row listed under a card that read $1.06M sold.
3. The Reports list has pages (`before`). It stopped at the newest 50, so the oldest reports of
   an account that owns more could never be opened again.
4. Asking for a report the user already has says so before the charge (`ask_if_repeat`). A second
   Eaton report cost 20 credits six seconds after the first, for the same words.
5. Adding a ticker says whether it was on the watchlist before (`already_tracked`). The welcome
   pages delete on a second tap, and also show on a new phone of an account that has its lists.

Hermetic: inline data, no network. The app half is in `test_ios_app_check_fixes_2026_12_27.py`.
"""
from __future__ import annotations

import ast
import asyncio
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.services.holders_service as hs
from app.schemas.holders import (
    CongressActivitySummarySchema, DailyPricePointSchema, HoldersResponse)
from app.services._insider_common import insider_window_cutoff
from app.services.holders_service import HoldersService, congress_window, in_congress_window
from app.services.stock_overview_service import StockOverviewService
from test_watchlist_row_cap import _SB as _Watchlist, _post_watchlist, wired  # noqa: F401  (a fixture)

# ── 1. "People Also Check" ────────────────────────────────────────────────────

#: Production's saved lists on 2026-12-27, in FMP's order (sorted by symbol, digits first).
_AAPL = ["002241.SZ", "066570.KS", "300857.SZ", "300866.SZ", "603296.SS", "688036.SS",
         "PCRFF", "SONY", "SSNLF", "XIACF"]
_BNS = ["BMO.TO", "BOFA.TO", "CM.TO", "EQB.TO", "JPM.TO", "LB.TO", "NA.TO", "RY.TO", "TD.TO",
        "WFCS.TO"]
_GE = ["012450.KS", "HEI", "HONA", "MOG-A", "RTX", "RYCEY", "SAFRF", "SARO", "TDG", "WWD"]


class _Peers:
    def __init__(self, peers):
        self.peers = peers

    async def get_stock_peers(self, ticker):
        return self.peers


class _Quotes:
    """Prices anything it is asked for, and remembers what that was."""

    def __init__(self, **extra):
        self.asked, self.extra = [], extra

    async def get_quotes_list(self, symbols):
        self.asked.append(list(symbols))
        return [{"symbol": s, "name": s, "price": 10.0, "changePercentage": 1.0,
                 **self.extra.get(s, {})} for s in symbols]


async def _rail(peers, ticker="AAPL", **extra):
    svc = StockOverviewService.__new__(StockOverviewService)
    svc.fmp, svc.price = _Peers(peers), _Quotes(**extra)
    out = await svc._build_related_tickers(ticker)
    return [r.symbol for r in out], svc.price.asked


@pytest.mark.asyncio
async def test_apples_rail_shows_its_us_listings_and_prices_nothing_else():
    shown, asked = await _rail(_AAPL)
    assert shown == ["PCRFF", "SONY", "SSNLF", "XIACF"]
    assert asked == [["PCRFF", "SONY", "SSNLF", "XIACF"]], "a foreign listing costs a profile read"


@pytest.mark.asyncio
async def test_foreign_listings_do_not_use_up_the_candidates():
    """Eight are priced for six cards. Counted against the eight, ten foreign symbols (they sort
    first) would leave the rail empty although six US ones follow."""
    us = ["HEI", "HONA", "MOG-A", "RTX", "RYCEY", "SARO"]
    shown, asked = await _rail(_BNS + us, ticker="GE")
    assert shown == us and asked == [us]


@pytest.mark.asyncio
async def test_a_us_share_class_and_a_us_line_of_a_foreign_company_stay():
    shown, _ = await _rail(_GE, ticker="GE")
    assert shown == ["HEI", "HONA", "MOG-A", "RTX", "RYCEY", "SAFRF"]


@pytest.mark.asyncio
async def test_a_company_with_foreign_listings_only_has_no_rail_and_costs_no_price():
    assert await _rail(_BNS, ticker="BNS") == ([], [])


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["066570.ks", " 9147.T ", "MPE.L", "YDEX.ME", "WAAREEENER.NS"])
async def test_a_foreign_listing_is_recognised_however_it_is_written(raw):
    assert (await _rail([raw, "SONY"]))[0] == ["SONY"]


@pytest.mark.asyncio
@pytest.mark.parametrize("currency,kept", [
    ("USD", True), (None, True),                       # the US universe names no currency
    ("KRW", False), ("GBX", False), ("CAD", False), ("", False), (840, False),
])
async def test_a_quote_that_names_another_currency_is_never_shown_as_dollars(currency, kept):
    shown, _ = await _rail(["LGEIY", "SONY"], LGEIY={"currency": currency})
    assert shown == (["LGEIY", "SONY"] if kept else ["SONY"])


# ── 2. the Congress year ──────────────────────────────────────────────────────

def _freeze(monkeypatch, day: str):
    at = datetime.fromisoformat(f"{day}T18:00:00+00:00")

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at.astimezone(tz) if tz else at.replace(tzinfo=None)

    monkeypatch.setattr(hs, "datetime", _Clock)
    return at


def _trade(day, last="Doe", kind="Sale", amount="$1,001 - $15,000"):
    return {"transactionDate": day, "firstName": "Jo", "lastName": last, "type": kind,
            "amount": amount, "district": "TX11"}


def _build(trades):
    """(the summary card, the chart, every row listed) for one set of House trades."""
    svc = HoldersService.__new__(HoldersService)
    recent = svc._build_recent_activities([], [], [], 100.0, house_trades=trades)
    chart = svc._build_congress_smart_money([], trades, {}, None)
    return recent.congress_activities.summary, chart, recent.congress_activities.activities


def test_apples_sale_of_december_30_is_in_the_total(monkeypatch):
    _freeze(monkeypatch, "2026-12-27")
    small = [_trade(f"2026-{1 + i % 12:02d}-10", last=f"Member{i}", amount="$50,001 - $56,000")
             for i in range(20)]
    big = _trade("2025-12-30", last="Suozzi", amount="$5,000,001 - $25,000,000")
    summary, chart, rows = _build(small + [big])
    assert summary.total_sells_in_millions == pytest.approx(16.06, abs=0.005)
    assert summary.num_sellers == 21 and summary.num_buyers == 0
    assert summary.window_start == "2025-12-27" == insider_window_cutoff(
        datetime(2026, 12, 27, 18, tzinfo=timezone.utc)), "the insider card's own first day"
    assert len(rows) == 21
    assert chart.flow_data[0].month == "12/2025"
    assert chart.flow_data[0].sell_volume == pytest.approx(15.0, abs=0.01)
    assert chart.flow_data[-1].month == "12/2026" and len(chart.flow_data) == 13


@pytest.mark.parametrize("today", [
    "2026-12-27", "2027-01-01", "2027-02-28", "2028-02-29", "2028-03-01", "2027-12-31",
    "2028-12-31", "2027-07-15", "2027-03-31",
])
def test_the_card_and_the_chart_count_the_same_days_all_year_round(monkeypatch, today):
    """One sale a day for 400 days, and three dated in the future: whatever today is, both count
    the last 365 days and today, and nothing else."""
    now = _freeze(monkeypatch, today).date()
    trades = [_trade((now - timedelta(days=d)).isoformat(), last=f"M{d}",
                     amount="$5,000,001 - $25,000,000") for d in range(-3, 400)]
    summary, chart, rows = _build(trades)
    assert summary.num_sellers == 366, "both edge days count"
    assert sum(p.sell_volume for p in chart.flow_data) == summary.total_sells_in_millions
    assert summary.total_sells_in_millions == 366 * 15.0
    assert len(rows) == 403, "the list itself is not cut"


def test_the_card_and_the_chart_show_the_same_net_amount(monkeypatch):
    """Apple's card said -$14.88M beside a chart that said -$14.89M: each bar was rounded to $0.01M
    before the thirteen were added up, and an $8,000 trade was drawn as $10,000."""
    _freeze(monkeypatch, "2026-12-27")
    trades = [_trade(f"2026-{month:02d}-05", last=f"M{month}", kind=kind)
              for month in range(1, 13) for kind in ("Sale", "Purchase", "Sale")]
    card, chart, _ = _build(trades + [_trade("2025-12-30", amount="$5,000,001 - $25,000,000")])
    assert card.total_buys_in_millions == chart.summary.total_buy == 0.096
    assert card.total_sells_in_millions == chart.summary.total_sell == 15.192
    assert chart.summary.total_net_flow == -15.096
    assert {(p.buy_volume, p.sell_volume) for p in chart.flow_data[1:]} == {(0.008, 0.016)}


@pytest.mark.parametrize("today,first_bar", [
    ("2026-12-27", "2025-12-01"), ("2027-01-01", "2026-01-01"), ("2028-02-29", "2027-02-01"),
    ("2027-03-31", "2026-03-01"),
])
def test_the_price_line_starts_where_the_first_bar_starts(monkeypatch, today, first_bar):
    """The app gives each of the 13 months the same width and spreads the line over all of them. A
    line that starts on the 27th stood a month ahead of its bars."""
    now = _freeze(monkeypatch, today).date()
    prices = [DailyPricePointSchema(date=(now - timedelta(days=d)).isoformat(), price=100.0 + d)
              for d in range(740, -1, -1)]
    trades = [_trade((now - timedelta(days=d)).isoformat(), last=f"M{d}") for d in range(366, 397)]
    chart = HoldersService.__new__(HoldersService)._build_congress_smart_money(
        [], trades, {}, prices)
    assert chart.daily_prices[0].date == first_bar
    assert chart.daily_prices[-1].date == today
    assert f"{chart.flow_data[0].month[3:]}-{chart.flow_data[0].month[:2]}-01" == first_bar
    assert not any(p.has_activity for p in chart.flow_data), "the trades keep their own first day"


def test_one_build_counts_the_same_days_in_the_card_and_in_the_chart(monkeypatch):
    """The build waits for other reads between the two. One that crosses midnight must not store a
    card of yesterday beside a chart of today."""
    _freeze(monkeypatch, "2027-01-01")
    days = ("2025-12-31", "2026-12-31")
    edge = _trade("2025-12-31", amount="$1,000,001 - $5,000,000")
    svc = HoldersService.__new__(HoldersService)
    card = svc._build_recent_activities(
        [], [], [], 100.0, house_trades=[edge], congress_days=days).congress_activities.summary
    chart = svc._build_congress_smart_money([], [edge], {}, None, congress_days=days)
    assert (card.num_sellers, card.window_start) == (1, "2025-12-31")
    assert (chart.flow_data[0].month, chart.flow_data[0].sell_volume) == ("12/2025", 3.0)

    build = next(n for n in ast.walk(ast.parse(Path(hs.__file__).read_text(encoding="utf-8")))
                 if isinstance(n, ast.AsyncFunctionDef) and any(
                     isinstance(c, ast.Attribute) and c.attr == "_build_congress_smart_money"
                     for c in ast.walk(n)))
    calls = {name: [c for c in ast.walk(build) if isinstance(c, ast.Call)
                    and getattr(c.func, "attr", getattr(c.func, "id", "")) == name]
             for name in ("congress_window", "_build_recent_activities",
                          "_build_congress_smart_money")}
    assert [len(c) for c in calls.values()] == [1, 1, 1]
    for name in ("_build_recent_activities", "_build_congress_smart_money"):
        handed = {k.arg: ast.unparse(k.value) for k in calls[name][0].keywords}
        assert handed.get("congress_days") == "congress_days", name


@pytest.mark.parametrize("offset,counted", [(0, True), (365, True), (366, False), (-1, False)])
def test_the_edges_of_the_window(monkeypatch, offset, counted):
    now = _freeze(monkeypatch, "2027-05-20").date()
    summary, chart, _ = _build([_trade((now - timedelta(days=offset)).isoformat(),
                                       amount="$1,000,001 - $5,000,000")])
    assert summary.num_sellers == int(counted)
    assert (sum(p.sell_volume for p in chart.flow_data) > 0) is counted


@pytest.mark.parametrize("day", [
    "", None, "N/A", "2026-13-45", "2026-02-30", "2026-1-5", "20261105", "2026-W45-1", 20261105,
    "2062-11-05", "not a date",
])
def test_a_day_that_is_not_a_real_one_is_never_counted(day):
    assert in_congress_window(day, "2025-12-27", "2026-12-27") is False


def test_malformed_trade_dates_cost_neither_the_card_nor_the_chart(monkeypatch):
    _freeze(monkeypatch, "2026-12-27")
    good = _trade("2026-06-10", last="Good", amount="$1,000,001 - $5,000,000")
    summary, chart, _ = _build([_trade(d, last=f"Bad{i}") for i, d in enumerate(
        ["", "N/A", "2026-13-45", "2062-01-01"])] + [good])
    assert (summary.num_sellers, summary.total_sells_in_millions) == (1, 3.0)
    assert sum(p.sell_volume for p in chart.flow_data) == 3.0


def test_the_window_is_the_insider_cards():
    now = datetime(2027, 1, 1, 0, 0, 1, tzinfo=timezone.utc)
    assert congress_window(now) == (insider_window_cutoff(now), "2027-01-01") == (
        "2026-01-01", "2027-01-01")
    start, end = congress_window()
    assert date.fromisoformat(end) - date.fromisoformat(start) == timedelta(days=365)


def test_a_saved_answer_from_before_the_change_is_not_served_but_still_decodes():
    """The 24 h row of the old formula is refused by its version; the report's own saved copy has
    no version, so a summary without the new field has to decode."""
    svc = HoldersService.__new__(HoldersService)
    old = HoldersResponse(symbol="AAPL").model_dump()
    del old["recent_activities"]["congress_activities"]["summary"]["window_start"]
    row = {"response_json": {**old, "payload_version": 9}}
    assert svc._decode_cache_entry("AAPL", row, datetime.now(timezone.utc)) is None
    row["response_json"]["payload_version"] = hs._HOLDERS_PAYLOAD_VERSION
    fresh = svc._decode_cache_entry("AAPL", row, datetime.now(timezone.utc))
    assert fresh.recent_activities.congress_activities.summary.window_start is None
    assert CongressActivitySummarySchema(num_sellers=2).window_start is None


# ── 3. the older pages of the Reports list ────────────────────────────────────

def _uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def _report(n: int, created_at: str, **over):
    return {"id": _uid(n), "ticker": "AAPL", "investor_persona": "warren_buffett",
            "status": "completed", "created_at": created_at, "user_id": "u1", **over}


_BEFORE = re.compile(r"created_at\.lt\.([^,()]+),and\(created_at\.eq\.([^,()]+),id\.lt\.([^,()]+)\)")


class _Reports:
    """`research_reports` as PostgREST would answer it: the filters and orders really run."""

    def __init__(self, rows):
        self.rows, self.queries = rows, 0

    def table(self, name):
        assert name == "research_reports"
        outer = self

        class _Q:
            def __init__(self):
                self.rows, self.orders, self.n = list(outer.rows), [], None

            def select(self, _cols, count=None):
                return self

            def eq(self, col, val):
                self.rows = [r for r in self.rows if r.get(col) == val]
                return self

            def neq(self, col, val):
                self.rows = [r for r in self.rows if r.get(col) != val]
                return self

            def in_(self, col, vals):
                self.rows = [r for r in self.rows if r.get(col) in vals]
                return self

            def gte(self, col, val):
                at = datetime.fromisoformat
                self.rows = [r for r in self.rows if r.get(col) and at(r[col]) >= at(val)]
                return self

            @property
            def not_(self):
                return self

            def is_(self, col, val):
                assert val == "null"                       # only ever used as `not_.is_`
                self.rows = [r for r in self.rows if r.get(col) is not None]
                return self

            def or_(self, text):
                m = _BEFORE.fullmatch(text)
                assert m, f"not the keyset filter: {text}"
                lt, eq = (datetime.fromisoformat(m.group(i)) for i in (1, 2))
                at = datetime.fromisoformat
                self.rows = [r for r in self.rows if at(r["created_at"]) < lt
                             or (at(r["created_at"]) == eq and r["id"] < m.group(3))]
                return self

            def order(self, col, desc=False):
                self.orders.append((col, desc))
                return self

            def limit(self, n):
                self.n = n
                return self

            def execute(self):
                outer.queries += 1
                for col, desc in reversed(self.orders):
                    key = datetime.fromisoformat if col == "created_at" else str
                    self.rows.sort(key=lambda r: key(r[col]), reverse=desc)
                return type("R", (), {"data": [dict(r) for r in self.rows[:self.n]]})()

        return _Q()


async def _page(sb, limit=20, **kw):
    from app.api.v1.endpoints import research as ep

    return await ep.get_my_reports(limit=limit, user={"id": "u1"}, supabase=sb, **kw)


def _after(row) -> str:
    return f"{row['created_at']}|{row['id']}"


#: Postgres drops the zeros at the end of the fraction, so one column holds every width of it.
_STAMPS = ["2026-08-27T10:00:05+00:00", "2026-08-27T10:00:05.1+00:00", "2026-08-27T10:00:05.12+00:00",
           "2026-08-27T10:00:05.123+00:00", "2026-08-27T10:00:05.1234+00:00",
           "2026-08-27T10:00:05.12345+00:00", "2026-08-27T10:00:05.123456+00:00"]


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [1, 2, 3, 7, 50, 100])
async def test_the_pages_give_every_report_once_and_newest_first(limit):
    """123 reports, whole groups of them made in the same instant."""
    rows = [_report(i, _STAMPS[i % 7]) for i in range(105)]
    rows += [_report(200 + i, f"2026-09-{1 + i:02d}T00:00:00+00:00") for i in range(18)]
    sb = _Reports(rows)
    got, page = [], await _page(sb, limit)
    while page:
        got += page
        if len(page) < limit:
            break
        page = await _page(sb, limit, before=_after(page[-1]))
    assert [r["id"] for r in got] == [r["id"] for r in sorted(
        rows, key=lambda r: (datetime.fromisoformat(r["created_at"]), r["id"]), reverse=True)]


@pytest.mark.asyncio
async def test_an_older_page_holds_only_the_callers_own_reports_and_no_deleted_one():
    rows = [_report(9, "2026-12-02T00:00:00+00:00"), _report(1, "2026-08-27T00:00:00+00:00"),
            _report(2, "2026-08-26T00:00:00+00:00", status="deleted"),
            _report(3, "2026-08-25T00:00:00+00:00", user_id="u2")]
    page = await _page(_Reports(rows), before=_after(rows[0]))
    assert [r["id"] for r in page] == [_uid(1)]


@pytest.mark.asyncio
async def test_a_report_made_or_deleted_between_two_pages_neither_repeats_nor_hides_one():
    rows = [_report(i, f"2026-08-{1 + i:02d}T00:00:00+00:00") for i in range(6)]
    first = await _page(_Reports(rows), limit=3)
    changed = [r for r in rows if r["id"] != _uid(4)] + [_report(7, "2026-08-20T00:00:00+00:00")]
    second = await _page(_Reports(changed), limit=3, before=_after(first[-1]))
    assert [r["id"] for r in first + second] == [_uid(i) for i in (5, 4, 3, 2, 1, 0)]


@pytest.mark.asyncio
@pytest.mark.parametrize("before", [
    "", "|", "garbage", "2026-08-27", "2026-08-27T10:00:05+00:00", "2026-08-27T10:00:05+00:00|",
    "2026-08-27T10:00:05+00:00|7", f"|{_uid(1)}", f"yesterday|{_uid(1)}",
    f"2026-08-27T10:00:05+00:00,id.gt.0|{_uid(1)}", f"2026-08-27T10:00:05+00:00|{_uid(1)})",
    f"2026-08-27T10:00:05+00:00|{_uid(1)}|{_uid(2)}",
])
async def test_a_place_that_cannot_be_read_is_refused_and_never_answered_with_page_one(before):
    sb = _Reports([_report(1, "2026-08-27T00:00:00+00:00")])
    answer = await _page(sb, before=before)
    assert answer.status_code == 400 and sb.queries == 0
    body = json.loads(answer.body)
    assert body["error_code"] == "INVALID_INPUT"
    assert body["user_message"] == "We couldn't load your older analyses. Pull to refresh."


@pytest.fixture
def reports_wire():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.v1.endpoints import research as ep
    from app.database import get_supabase
    from app.dependencies import get_current_user, get_current_user_id

    sb = _Reports([_report(i, _STAMPS[i]) for i in range(7)])
    app = FastAPI()
    app.include_router(ep.router, prefix="/research")
    app.dependency_overrides = {get_supabase: lambda: sb, get_current_user: lambda: {"id": "u1"},
                                get_current_user_id: lambda: "u1"}
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("plus", ["%2B", "+"])
def test_the_place_survives_the_address_line(reports_wire, plus):
    """A "+" that was not escaped arrives as a space; that broke page 2 of the alerts list."""
    before = f"{_STAMPS[4]}|{_uid(4)}".replace("+", plus).replace("|", "%7C")
    r = reports_wire.get(f"/research/reports?limit=2&before={before}")
    assert r.status_code == 200, r.text
    assert [x["id"] for x in r.json()] == [_uid(3), _uid(2)]


def test_without_a_place_the_answer_is_the_list_the_installed_apps_know(reports_wire):
    r = reports_wire.get("/research/reports?limit=50")
    assert isinstance(r.json(), list) and [x["id"] for x in r.json()] == [_uid(i) for i in range(6, -1, -1)]
    assert reports_wire.get(f"/research/reports?before={'9' * 129}").status_code == 422


# ── 4. the same report twice ──────────────────────────────────────────────────

_CLOSE = datetime(2026, 12, 25, 23, 0, tzinfo=timezone.utc)          # Friday, 6 pm in New York


def _bought(n: int, minute: int, **over):
    """A finished Eaton report of `u1`, made `minute` minutes after Friday's close."""
    made = _CLOSE + timedelta(minutes=minute)
    return {"id": _uid(n), "user_id": "u1", "ticker": "ETN", "investor_persona": "peter_lynch",
            "status": "completed", "created_at": made.isoformat(),
            "completed_at": (made + timedelta(seconds=30)).isoformat(),
            "ticker_report_data": _words("Eaton"), **over}


def _running(n: int, minute: int, **over):
    """The same report while it is still being made."""
    return _bought(n, minute, **{"status": "processing", "completed_at": None, "ticker_report_data": None, **over})


def _words(text: str):
    from app.services.report_degradation import GROUNDING_FREE_KEY

    return {"symbol": "ETN", "executive_summary_text": text, GROUNDING_FREE_KEY: True}


@pytest.fixture
def desk(monkeypatch):
    """`own_report_a_run_would_repeat` over stored rows, with the REAL reuse rule behind it."""
    from app.services import research_service as rs

    monkeypatch.setattr(rs, "current_close_cycle_start", lambda: _CLOSE)
    monkeypatch.setattr(rs, "CACHE_SCHEMA_FLOOR", _CLOSE)
    monkeypatch.setattr(rs, "report_schema_problem", lambda blob: None)

    async def ask(rows, *, user="u1", ticker="ETN", style="peter_lynch", dead=()):
        """Every row in progress has a worker in this process, except those in `dead`."""
        svc = object.__new__(rs.ResearchService)
        svc.supabase = _Reports(rows)
        return await svc.own_report_a_run_would_repeat(user, ticker, style, being_made={
            r["id"] for r in rows if r["status"] in ("pending", "processing")} - set(dead))

    return ask


@pytest.mark.asyncio
async def test_the_second_eaton_report_is_called_a_repeat(desk):
    first = _bought(1, 60)
    assert await desk([first]) == {"id": _uid(1), "status": "completed"}
    assert await desk([first], ticker=" etn ", style="Peter_Lynch") == {
        "id": _uid(1), "status": "completed"}
    assert await desk([first, _bought(2, 61)]) == {"id": _uid(2), "status": "completed"}


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["pending", "processing"])
async def test_a_second_tap_while_the_first_is_still_being_made_is_one_too(desk, status):
    """Three seconds between two NVDA taps on 2026-09-19: the second joins the first's run."""
    running = _running(3, 90, status=status)
    assert await desk([running]) == {"id": _uid(3), "status": status}
    assert await desk([_bought(1, 60), running]) == {"id": _uid(3), "status": status}


@pytest.mark.asyncio
@pytest.mark.parametrize("why,rows", [
    ("they have none", []),
    ("only someone else has it", [_bought(1, 60, user_id="u2")]),
    ("another company", [_bought(1, 60, ticker="EMR")]),
    ("another style", [_bought(1, 60, investor_persona="cathie_wood")]),
    ("made before the last close", [_bought(1, -5)]),
    # Nothing is stored for a run in progress, so only the row itself can tell these apart.
    ("someone else's is being made", [_running(1, 60, user_id="u2")]),
    ("another company's is being made", [_running(1, 60, ticker="EMR")]),
    ("another style is being made", [_running(1, 60, investor_persona="cathie_wood")]),
    ("it failed", [_bought(1, 60, status="failed")]),
    ("they deleted it", [_bought(1, 60, status="deleted")]),
    ("theirs cannot be opened", [_bought(1, 60, ticker_report_data=None)]),
    ("a fuller one was made since", [
        _bought(1, 60), _bought(2, 90, user_id="u2", ticker_report_data=_words("Eaton, in full"))]),
    ("the run would replace it", [_bought(1, 60, ticker_report_data={"symbol": "ETN"})]),
])
async def test_a_report_that_would_be_another_one_is_sold_without_a_question(desk, why, rows):
    assert await desk(rows) is None, why


@pytest.mark.asyncio
@pytest.mark.parametrize("minutes", [-1, -5, -600])
async def test_a_run_from_before_the_close_is_still_the_one_a_new_run_joins(desk, minutes):
    """Started at 5:58 pm in New York and bought again at 6:01: one run, one text, paid twice."""
    assert await desk([_running(1, minutes)]) == {"id": _uid(1), "status": "processing"}


@pytest.mark.asyncio
async def test_a_run_whose_worker_is_gone_is_not_being_made(desk):
    """A deploy ends the worker and leaves the row `processing` for 15 minutes or more. A new run
    makes a new report then, so "it is already being made" would be false."""
    assert await desk([_running(1, 60)], dead=[_uid(1)]) is None
    assert await desk([_running(1, 60), _running(2, 61)], dead=[_uid(2)]) == {
        "id": _uid(1), "status": "processing"}
    assert await desk([_bought(1, 60), _running(2, 61)], dead=[_uid(2)]) == {
        "id": _uid(1), "status": "completed"}


@pytest.mark.asyncio
async def test_a_finished_report_counts_by_the_day_it_was_finished(desk):
    finished = {"completed_at": (_CLOSE + timedelta(minutes=2)).isoformat()}
    assert await desk([_bought(1, -1, **finished)]) == {"id": _uid(1), "status": "completed"}
    # Two of theirs: the run hands out the one FINISHED last, whichever was started last.
    slow = _bought(1, 10, completed_at=(_CLOSE + timedelta(minutes=50)).isoformat())
    quick = _bought(2, 20, completed_at=(_CLOSE + timedelta(minutes=30)).isoformat(),
                    ticker_report_data=_words("Eaton, another run"))
    assert await desk([slow, quick]) == {"id": _uid(1), "status": "completed"}


@pytest.mark.asyncio
async def test_a_check_that_fails_never_stands_in_front_of_a_purchase(desk, monkeypatch, caplog):
    from app.services import research_service as rs

    class _Down:
        def table(self, _name):
            raise RuntimeError("database down")

    svc = object.__new__(rs.ResearchService)
    svc.supabase = _Down()
    with caplog.at_level(logging.WARNING, logger=rs.__name__):
        assert await svc.own_report_a_run_would_repeat("u1", "ETN", "peter_lynch") is None
    assert "[report-repeat-unchecked] ETN/peter_lynch for user=u1" in caplog.text
    monkeypatch.setattr(rs.ResearchService, "_lookup_shared_cache",
                        AsyncMock(side_effect=RuntimeError("down")))
    assert await desk([_bought(1, 60)]) is None


@pytest.fixture
def door(monkeypatch):
    """`POST /research/generate` up to the charge, which is refused (no credits) when reached."""
    from app.api.v1.endpoints import research as ep
    from app.services import research_service as rs

    state = SimpleNamespace(ask=AsyncMock(return_value=None), credit=MagicMock(), in_flight=0)
    state.credit.precharge.return_value = None
    cls = MagicMock(return_value=state.credit)
    cls.DEEP_RESEARCH_COST = 20
    monkeypatch.setattr(ep, "CreditService", cls)
    monkeypatch.setattr(ep, "get_delisted_for_symbols", AsyncMock(return_value={}))
    monkeypatch.setattr(rs, "ResearchService",
                        lambda: SimpleNamespace(own_report_a_run_would_repeat=state.ask))

    async def buy(**body):
        from app.schemas.research import GenerateResearchRequest

        q = MagicMock()
        for m in ("select", "eq", "in_", "gte"):
            getattr(q, m).return_value = q
        q.execute.return_value = MagicMock(count=state.in_flight, data=[])
        sb = MagicMock()
        sb.table.return_value = q
        answer = await ep.generate_research_report(
            request=GenerateResearchRequest(stock_id="ETN", investor_persona="peter_lynch", **body),
            user={"id": "u1"}, supabase=sb, _rate_limit=None)
        assert not q.insert.called
        return answer

    state.buy = buy
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["completed", "processing", "pending"])
async def test_a_repeat_is_named_and_nothing_is_charged(door, status):
    door.ask.return_value = {"id": "r-1", "status": status}
    answer = await door.buy(ask_if_repeat=True)
    assert (answer.is_repeat, answer.report_id, answer.status) == (True, "r-1", status)
    door.ask.assert_awaited_once_with("u1", "ETN", "peter_lynch", being_made=set())
    door.credit.precharge.assert_not_called()


@pytest.mark.asyncio
async def test_a_new_report_and_an_accepted_copy_are_charged_as_before(door):
    assert (await door.buy(ask_if_repeat=True)).status_code == 402      # asked: not a repeat
    assert door.credit.precharge.call_count == 1
    door.ask.return_value = {"id": "r-1", "status": "completed"}
    assert (await door.buy()).status_code == 402                        # an app that cannot ask,
    assert door.credit.precharge.call_count == 2                        # or the user said yes
    door.ask.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_user_who_has_to_wait_is_told_that_and_not_asked(door):
    from app.config import settings

    door.in_flight = settings.MAX_CONCURRENT_REPORTS_PER_USER
    assert (await door.buy(ask_if_repeat=True)).status_code == 409
    door.ask.assert_not_awaited()


@pytest.mark.asyncio
async def test_only_a_worker_that_still_runs_is_making_a_report(door, monkeypatch):
    from app.api.v1.endpoints import research as ep

    gate = asyncio.Event()
    alive = asyncio.create_task(gate.wait(), name="research:r-1")
    done = asyncio.create_task(asyncio.sleep(0), name="research:r-2")
    await done
    monkeypatch.setattr(ep, "_RESEARCH_TASKS", {alive, done})
    await door.buy(ask_if_repeat=True)
    assert door.ask.await_args.kwargs == {"being_made": {"r-1"}}
    gate.set()
    await alive


class _Stored(_Reports):
    """`_Reports` that also takes the new row, as the generate route writes it."""

    def table(self, name):
        q, outer = super().table(name), self

        def insert(row):
            kept = {**row, "created_at": datetime.now(timezone.utc).isoformat(),
                    "completed_at": None, "ticker_report_data": None}

            def execute():
                outer.rows.append(kept)
                return SimpleNamespace(data=[dict(kept)])

            return SimpleNamespace(execute=execute)

        real = q.execute
        q.insert = insert
        q.execute = lambda: SimpleNamespace(data=(d := real().data), count=len(d))
        return q


@pytest.fixture
def shop(monkeypatch):
    """The REAL route and the REAL check over stored rows; the workers run until told to stop."""
    from app.api.v1.endpoints import research as ep
    from app.integrations import fmp
    from app.schemas.research import GenerateResearchRequest
    from app.services import research_service as rs

    state = SimpleNamespace(db=_Stored([]), charged=[], lookups=[],
                            gate=asyncio.Event(), together=None)

    class Credit:
        DEEP_RESEARCH_COST = 20

        def precharge(self, user, cost, *, reason, ref_id):
            state.charged.append(str(ref_id))
            return 1000

        def refund_ledgered(self, *_a, **_k):
            return {"outcome": "refunded"}

    async def profile(ticker):
        state.lookups.append(ticker)
        if state.together:
            await state.together(ticker)
        await asyncio.sleep(0.05)
        return {"companyName": ticker}

    async def work(*_a):
        await state.gate.wait()

    client = SimpleNamespace(get_company_profile=profile)
    monkeypatch.setattr(ep, "CreditService", Credit)
    monkeypatch.setattr(ep, "get_delisted_for_symbols", AsyncMock(return_value={}))
    monkeypatch.setattr(ep, "_run_research_task", work)
    monkeypatch.setattr(ep, "_RESEARCH_TASKS", set())
    monkeypatch.setattr(fmp, "get_fmp_client", lambda: client)
    monkeypatch.setattr(rs, "get_supabase", lambda: state.db)
    monkeypatch.setattr(rs, "get_gemini_client", MagicMock())
    monkeypatch.setattr(rs, "get_fmp_client", lambda: client)

    async def tap(ticker="ETN", style="peter_lynch", user="u1", ask=True):
        return await ep.generate_research_report(
            request=GenerateResearchRequest(stock_id=ticker, investor_persona=style, ask_if_repeat=ask),
            user={"id": user}, supabase=state.db, _rate_limit=None)

    async def close():
        state.gate.set()
        await asyncio.gather(*ep._RESEARCH_TASKS)

    state.tap, state.close, state.locks = tap, close, ep._PAIR_LOCKS
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["ETN", "etn"])
async def test_two_taps_that_arrive_together_make_one_report_and_one_question(shop, second):
    first, again = await asyncio.gather(shop.tap(), shop.tap(second))
    assert (first.is_repeat, first.status) == (False, "pending")
    assert (again.is_repeat, again.report_id, again.status) == (True, first.report_id, "pending")
    assert len(shop.charged) == len(shop.db.rows) == 1
    assert not shop.locks, "nothing is kept for a pair nobody asks for"
    await shop.close()


@pytest.mark.asyncio
async def test_a_copy_the_user_agreed_to_is_still_made(shop):
    made = await asyncio.gather(shop.tap(), shop.tap(ask=False))
    assert [a.is_repeat for a in made] == [False, False] and len(shop.charged) == 2
    await shop.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("other", [
    {"ticker": "EMR"}, {"style": "cathie_wood"}, {"user": "u2"}])
async def test_another_report_never_waits_for_this_one(shop, other):
    """Both reach the company lookup before either may go on: one queue for all would hang here."""
    async def both(_ticker):
        while len(shop.lookups) < 2:
            await asyncio.sleep(0.01)

    shop.together = both
    made = await asyncio.wait_for(asyncio.gather(shop.tap(), shop.tap(**other)), timeout=5)
    assert [a.is_repeat for a in made] == [False, False] and len(shop.charged) == 2
    await shop.close()


@pytest.mark.asyncio
async def test_a_tap_that_fails_lets_the_next_one_through(shop):
    failed = [True]

    async def once(_ticker):
        if failed:
            failed.clear()
            raise asyncio.CancelledError()          # a deploy ends the request mid-way

    shop.together = once
    first, second = await asyncio.gather(shop.tap(), shop.tap(), return_exceptions=True)
    assert isinstance(first, asyncio.CancelledError)
    assert (second.is_repeat, second.status) == (False, "pending")
    assert len(shop.charged) == 2 and len(shop.db.rows) == 1
    await shop.close()


def test_the_answer_of_a_real_start_says_it_is_none():
    from app.schemas.research import GenerateResearchRequest, ResearchGenerationResponse

    assert ResearchGenerationResponse(report_id="r", status="pending").is_repeat is False
    assert GenerateResearchRequest(stock_id="ETN", investor_persona="x").ask_if_repeat is False


# ── 5. What an add answers ────────────────────────────────────────────────────


@pytest.mark.parametrize("listed,tapped,stored,was_there", [
    ([], "AAPL", "AAPL", False), (["AAPL"], "AAPL", "AAPL", True),
    ([], "BTC", "BTCUSD", False), (["BTCUSD"], "BTC", "BTCUSD", True),
])
def test_an_add_says_whether_the_ticker_was_there_before(wired, listed, tapped, stored, was_there):  # noqa: F811
    answer = _post_watchlist(_Watchlist(listed), tapped)
    assert (answer["ticker"], answer["already_tracked"]) == (stored, was_there)
    if not was_there:       # what the app needs to take exactly this one off again
        assert answer["asset_type"] == ("crypto" if stored == "BTCUSD" else "stock")


@pytest.mark.parametrize("listed", [[], ["AAPL"]])
@pytest.mark.parametrize("in_group", [True, False, None])
def test_an_add_says_whether_the_ticker_reached_the_active_group(wired, monkeypatch, listed, in_group):  # noqa: F811
    from app.api.v1.endpoints import watchlist

    monkeypatch.setattr(watchlist, "_write_through_to_active_portfolio", lambda *_a: in_group)
    assert _post_watchlist(_Watchlist(listed), "AAPL")["in_active_group"] is in_group
