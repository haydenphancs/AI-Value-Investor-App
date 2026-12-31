"""Whole-app check 2026-12-27, "Shares Bought / Shares Sold" for institutions.

13F filings show what an institution HOLDS at the end of a quarter, never what it bought and sold
in between. The app drew a green and a red bar anyway, estimated from the number of buyers and
sellers: about 3:2 for almost every company (1,528 of 3,607 stored rows of 2025 Q3 are exactly
3:2). A quarter now carries its real net on one side; the activity card shows how many
institutions added and trimmed.

A quarter with a stock split has no counts: FMP counts who holds more shares than a quarter
earlier, and across a split that is nearly everybody (stored rows of 2026-12-28). The same holds
for a 5% stock dividend, and nothing is known when the look-up failed.
"""

from __future__ import annotations

import asyncio
import math
from datetime import date
from types import SimpleNamespace
from typing import Any, List, Optional

import pytest

from app.schemas.holders import (
    DailyPricePointSchema,
    InstitutionalActivitySchema,
    SmartMoneyFlowDataPointSchema,
)
from app.services import holders_service as hs
from app.services.agents.ticker_report_data_collector import (
    CollectedTickerData,
    build_financial_context,
)
from app.services.holders_service import HoldersService, latest_filed_13f_quarter


# ── the two-year chart ──────────────────────────────────────────────────────────────────

_PAIRS = HoldersService._generate_quarter_keys(8)


def _fmp_row(net=-232_480_000, held=9_600_000_000, last=None, added=2789, trimmed=3396):
    return {"date": "2026-09-30", "numberOf13Fshares": held,
            "lastNumberOf13Fshares": held - net if last is None else last,
            "numberOf13FsharesChange": net, "newPositions": 189, "increasedPositions": added - 189,
            "closedPositions": 196, "reducedPositions": trimmed - 196}


def _stored(pair, net, buy, sell, buyers=2838, sellers=3330, **over):
    row = {"ticker": "AAPL", "year": pair[0], "quarter": pair[1], "net_flow": net, "buy_volume": buy,
           "sell_volume": sell, "buyers_count": buyers, "sellers_count": sellers,
           "computed_at": "2026-12-20T00:00:00+00:00"}
    row.update(over)
    return row


#: AAPL's stored rows on 2026-12-28 (oldest six quarters), estimated split included.
_AAPL = [("125.96", "377.89", "251.93"), ("-55.69", "111.39", "167.08"), ("27.97", "83.91", "55.94"),
         ("-202.37", "404.74", "607.11"), ("335.25", "1005.75", "670.50"), ("-140.80", "281.60", "422.40")]


def _service(monkeypatch, *, splits: Any = (), rows: Optional[List[dict]] = None, quarter=_fmp_row,
             unnamed: Any = ()):
    """The builder over stored rows (through the real `_load_existing_quarters`) and a fake FMP.
    ``unnamed``: the days of share adjustments that are no split; None: they could not be read."""
    svc = HoldersService.__new__(HoldersService)
    reads: List[tuple] = []
    asked: List[tuple] = []
    saved: List[list] = []

    class _Query:
        def __getattr__(self, name):
            return lambda *a, **k: self

        def execute(self):
            return type("R", (), {"data": rows or []})()

    class _FMP:
        async def get_institutional_ownership_for_quarter(self, ticker, y, q, strict=False):
            reads.append((y, q))
            return quarter()

    class _Actions:
        async def get_split_rows(self, ticker, from_date, to_date):
            asked.append((from_date, to_date))
            return None if splits is None else list(splits)

        async def unclassified_adjustment_dates_or_none(self, ticker, from_date, to_date):
            assert [(from_date, to_date)] == asked, "another window would be another set of reads"
            if isinstance(unnamed, Exception):
                raise unnamed
            return None if unnamed is None else list(unnamed)

    svc.fmp = _FMP()
    svc.supabase = type("S", (), {"table": lambda self, name: _Query()})()
    monkeypatch.setattr(hs, "_background_tasks", set())
    monkeypatch.setattr(hs, "corporate_actions_source", lambda owner=None: _Actions())
    monkeypatch.setattr(svc, "_save_quarters", lambda ticker, new: saved.append(new))
    svc.reads, svc.asked, svc.saved = reads, asked, saved
    return svc


@pytest.mark.asyncio
async def test_stored_estimates_are_drawn_as_their_net_without_a_refetch(monkeypatch):
    svc = _service(monkeypatch, rows=[_stored(p, *f) for p, f in zip(_PAIRS, _AAPL)])
    out = await svc._build_hedge_fund_smart_money("AAPL", daily_prices=[])
    await asyncio.sleep(0.05)
    nets = [float(n) for n, _, _ in _AAPL] + [-232.48, -232.48]
    assert [p.net_flow for p in out.flow_data] == nets
    assert [(p.buy_volume, p.sell_volume) for p in out.flow_data] == [
        (max(n, 0.0), max(-n, 0.0)) for n in nets]
    assert out.summary.total_net_flow == pytest.approx(sum(nets), abs=0.01)
    assert out.summary.is_positive is False
    # A row with one side 0 is not stale: only the two unsettled quarters are read again.
    assert svc.reads == list(_PAIRS[-2:])
    assert [(r["buy_volume"], r["sell_volume"], r["net_flow"]) for r in svc.saved[0]] == [
        (0.0, 232.48, -232.48)] * 2


@pytest.mark.asyncio
async def test_a_new_one_sided_row_is_not_read_again(monkeypatch):
    svc = _service(monkeypatch, rows=[_stored(p, "4.20", "4.20", "0.00") for p in _PAIRS])
    await svc._build_hedge_fund_smart_money("COST", daily_prices=[])
    assert svc.reads == list(_PAIRS[-2:])


@pytest.mark.asyncio
async def test_a_row_without_a_net_uses_the_difference_of_its_two_sides(monkeypatch):
    svc = _service(monkeypatch, rows=[_stored(_PAIRS[0], None, "12.60", "8.40"),
                                      _stored(_PAIRS[1], None, "2.00", None)])
    out = await svc._build_hedge_fund_smart_money("COST", daily_prices=[])
    assert [(p.net_flow, p.buy_volume, p.sell_volume) for p in out.flow_data[:2]] == [
        (4.2, 4.2, 0.0), (2.0, 2.0, 0.0)]


#: (split, added, trimmed) as stored on 2026-12-28 for quarters with a stock split.
_SPLIT_QUARTERS = {"KLAC": ((10, 1), 3012, 127), "NFLX": ((10, 1), 3956, 447),
                   "ORLY": ((15, 1), 1773, 123), "IBKR": ((4, 1), 935, 108), "reverse": ((1, 10), 60, 900)}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(_SPLIT_QUARTERS))
@pytest.mark.parametrize("index", [1, 7], ids=["stored-quarter", "newest-quarter"])
async def test_a_split_quarter_has_a_net_and_no_counts(monkeypatch, name, index):
    (num, den), added, trimmed = _SPLIT_QUARTERS[name]
    y, q = _PAIRS[index]
    split = {"date": f"{y}-{q * 3 - 1:02d}-12", "numerator": num, "denominator": den}
    svc = _service(monkeypatch, splits=[split],
                   rows=[_stored(p, "49.49", "51.67", "2.18", added, trimmed) for p in _PAIRS])
    out = await svc._build_hedge_fund_smart_money(name, daily_prices=[])
    for i, p in enumerate(out.flow_data):
        assert (p.buyers_count is None and p.sellers_count is None) == (i == index), p.month
        assert p.net_flow != 0 and p.has_activity
    # The lookup covers the whole chart, not only the quarters read again.
    (start, end), = svc.asked
    oldest, newest = _PAIRS[0], _PAIRS[-1]
    assert date.fromisoformat(start) < date(oldest[0], oldest[1] * 3 - 2, 1)
    assert end[:7] == f"{newest[0]}-{newest[1] * 3:02d}"


@pytest.mark.asyncio
async def test_a_failed_split_lookup_keeps_the_stored_nets_and_vouches_for_no_count(monkeypatch):
    svc = _service(monkeypatch, splits=None, rows=[_stored(p, *f) for p, f in zip(_PAIRS, _AAPL)])
    degraded: List[str] = []
    out = await svc._build_hedge_fund_smart_money("AAPL", daily_prices=[], degraded=degraded)
    assert degraded == [hs.INST_FLOW_SPLITS_FAILED] and svc.reads == []
    assert [p.net_flow for p in out.flow_data[:6]] == [float(n) for n, _, _ in _AAPL]
    assert all(p.buyers_count is None and p.sellers_count is None for p in out.flow_data)


@pytest.mark.asyncio
@pytest.mark.parametrize("index", [1, 7], ids=["stored-quarter", "newest-quarter"])
async def test_a_stock_dividend_leaves_a_quarter_without_counts_too(monkeypatch, index):
    y, q = _PAIRS[index]
    first, last = f"{y}-{q * 3 - 2:02d}-01", f"{y}-{q * 3:02d}-{30 if q in (2, 3) else 31}"
    for day in (first, last):
        svc = _service(monkeypatch, unnamed=[day], rows=[_stored(p, "1.00", "1.00", "0.00") for p in _PAIRS])
        out = await svc._build_hedge_fund_smart_money("GROW", daily_prices=[])
        assert [p.buyers_count is None and p.sellers_count is None for p in out.flow_data] == [
            i == index for i in range(8)], day


@pytest.mark.asyncio
@pytest.mark.parametrize("unnamed", [None, RuntimeError("down")])
async def test_a_check_that_fails_costs_the_counts_and_not_the_chart(monkeypatch, unnamed):
    svc = _service(monkeypatch, unnamed=unnamed,
                   rows=[_stored(p, "1.00", "1.00", "0.00") for p in _PAIRS])
    out = await svc._build_hedge_fund_smart_money("GROW", daily_prices=[])
    assert [p.net_flow for p in out.flow_data[:6]] == [1.0] * 6
    assert all(p.buyers_count is None for p in out.flow_data)


# ── the report's evidence ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("newest, line", [
    ((41, 38), "  Latest quarter (Q3 '26): 41 added / 38 trimmed"),
    ((0, 0), "  Latest quarter (Q3 '26): 0 added / 0 trimmed"),
    ((None, None), None), ((41, None), None), ((None, 38), None),
])
def test_the_evidence_names_the_newest_quarter_or_none(newest, line):
    """After a split the newest quarter has no counts, and the one before stood there as "Latest
    quarter": the paid report could say that most institutions trimmed."""
    def point(month, net, counts):
        return SmartMoneyFlowDataPointSchema(month=month, buy_volume=max(net, 0), sell_volume=max(-net, 0),
                                             net_flow=net, buyers_count=counts[0], sellers_count=counts[1])

    hedge = SimpleNamespace(
        summary=SimpleNamespace(total_net_flow=18.0, period_description="2-Year"),
        flow_data=[point("Q2\n'26", -2.0, (1111, 1777)), point("Q3\n'26", 20.0, newest)])
    out = CollectedTickerData(ticker="ACME", persona_key="warren_buffett",
                              profile={"companyName": "Acme", "symbol": "ACME", "mktCap": 1e11},
                              quote={"price": 70.0},
                              holders_response=SimpleNamespace(hedge_funds_data=hedge))
    text = build_financial_context(out)
    assert "Institutions (13F, 2-Year): net buying" in text
    assert [x for x in text.splitlines() if "Latest quarter" in x] == ([line] if line else [])


def test_the_evidence_without_a_quarter_names_none():
    hedge = SimpleNamespace(summary=SimpleNamespace(total_net_flow=0.0, period_description="2-Year"),
                            flow_data=[])
    out = CollectedTickerData(ticker="ACME", persona_key="warren_buffett", quote={"price": 70.0},
                              holders_response=SimpleNamespace(hedge_funds_data=hedge))
    assert "Latest quarter" not in build_financial_context(out)


# ── the activity card ───────────────────────────────────────────────────────────────────

_YEAR, _QUARTER = latest_filed_13f_quarter()


def _close(price=52.5):
    return [DailyPricePointSchema(date=f"{_YEAR}-{_QUARTER * 3:02d}-28", price=price)]


def _acts():
    return [InstitutionalActivitySchema(institution_name=n, date="2026-11-14", change_in_millions=c)
            for n, c in (("Vanguard Group Inc", 120.0), ("BlackRock", 30.5), ("Seller Fund", -80.0))]


def _summary(aggregate, *, prices=None, acts=None, **kw):
    svc = HoldersService.__new__(HoldersService)
    return svc._build_institutional_flow_summary(
        _acts() if acts is None else acts, aggregate_data=aggregate,
        daily_prices=_close() if prices is None else prices, **kw)


def test_the_card_carries_the_net_and_the_real_counts():
    out = _summary(_fmp_row())
    assert out.net_flow_in_billions == pytest.approx(-12.2052)       # 232.48M shares at $52.50
    assert (out.in_flow_in_billions, out.out_flow_in_billions) == (0.0, 12.2052)
    assert (out.institutions_added, out.institutions_trimmed) == (2789, 3396)
    assert out.listed_holders_only is False


def test_the_two_old_fields_still_give_the_net_to_an_installed_app():
    for net in (-232_480_000, 3_000_000, 900):
        out = _summary(_fmp_row(net=net))
        assert min(out.in_flow_in_billions, out.out_flow_in_billions) == 0.0
        assert out.in_flow_in_billions - out.out_flow_in_billions == pytest.approx(
            out.net_flow_in_billions, abs=0.0001)


@pytest.mark.parametrize("kw", [
    dict(split_ratio=10.0), dict(split_ratio=0.1), dict(unclassified_action=True)])
def test_no_counts_across_a_split_or_an_unnamed_adjustment(kw):
    ratio = kw.get("split_ratio", 1.0)
    out = _summary(_fmp_row(net=5_000_000, held=1_000_000_000, last=995_000_000 / ratio), **kw)
    assert out.institutions_added is None and out.institutions_trimmed is None
    assert out.net_flow_in_billions == pytest.approx(0.2625)


@pytest.mark.parametrize("aggregate,prices", [
    (None, None),                                                      # no total for the quarter
    (_fmp_row(), []),                                                  # no quarter-end close
    (_fmp_row(net=900_000_000, held=1_000_000_000), None),             # an implausible total
    (_fmp_row(net=0), None),                                           # FMP gave no change
])
def test_without_a_usable_total_the_listed_holders_are_summed_and_it_says_so(aggregate, prices):
    out = _summary(aggregate, prices=prices)
    assert out.listed_holders_only is True
    assert (out.in_flow_in_billions, out.out_flow_in_billions) == (0.1505, 0.08)
    assert out.net_flow_in_billions == pytest.approx(0.0705)
    # The counts describe every filer, so they stay whenever FMP gave them.
    assert (out.institutions_added is None) == (aggregate is None)


def test_nothing_known_is_nothing_stated():
    out = _summary(None, acts=[])
    assert out.net_flow_in_billions is None
    assert out.institutions_added is None and out.institutions_trimmed is None


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), None, "x", -5])
def test_unusable_counts_never_reach_the_card(bad):
    row = dict(_fmp_row(), newPositions=bad, increasedPositions=bad, closedPositions=bad,
               reducedPositions=bad)
    out = _summary(row)
    assert out.institutions_added is None and out.institutions_trimmed is None
    assert math.isfinite(out.net_flow_in_billions)
    one = _summary(dict(row, increasedPositions=7))
    assert one.institutions_trimmed == 0
    assert one.institutions_added == (2 if bad == -5 else 7)


def test_the_build_hands_the_unnamed_adjustment_to_the_card():
    """`_build_recent_activities` knew about it and the summary did not."""
    svc = HoldersService.__new__(HoldersService)
    for flag, expected in ((True, None), (False, 2789)):
        out = svc._build_recent_activities(
            [], [], [], 52.5, inst_quarter_aggregate=_fmp_row(), daily_prices=_close(),
            unclassified_action=flag)
        assert out.institutional_flow_summary.institutions_added == expected
