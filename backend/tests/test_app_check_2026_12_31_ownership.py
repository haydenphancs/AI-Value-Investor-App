"""The Holders tab, Ask Cay AI and the report after the second look at the whole-app check
(2026-12-31): figures of the live app on December 30 that did not add up.

* Apple's Congress list opened with two $5M-$25M sales its "last 12 months" card does not count,
  and the card's net was $1K off the chart's.
* After a stock split, eight quarters of 13F share counts were added in two kinds of share
  (Netflix: 233M sold, right is 406M), the quarter was valued at a restated price (a tenth of the
  dollars), and an insider who last filed before the split stood with the old count.
* Berkshire: "insiders 99.9%" from a float row of one day's trading, and Buffett's estate at
  19.5% of the listed class instead of 12.8% of the company.
* NuScale: "insiders 2.8%" of a third of the company.
"""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from app.integrations.fmp import FMPClient, FMPRateLimitException, FMPUnavailableException
from app.schemas.holders import (
    DailyPricePointSchema, HoldersResponse, InsiderHoldingSchema, SmartMoneyFlowDataPointSchema,
)
from app.services import chat_ownership_tool as cot
from app.services import corporate_actions_service as cas
from app.services import free_float as ff
from app.services import holders_service as hs
from app.services._insider_common import (
    insider_percent_base, insider_window_cutoff, restated_share_count, split_steps,
)
from app.services._insider_holdings import in_todays_shares, insider_holdings_from_rows
from app.services.agents import ticker_report_data_collector as C
from app.services.corporate_actions_service import recent_quarters, window_for_quarters
from app.services.holders_service import HoldersService
from app.services.thirteen_f_splits import split_ratio_in_window
from app.utils.period_labels import latest_filed_13f_quarter
from test_app_check_2026_12_28_institutions import _PAIRS, _close, _fmp_row, _service, _stored
from test_app_check_fixes_2026_12_27 import _build, _freeze, _trade
from test_chat_ownership_blocks import _resp, _serve
from test_holders_institutional_plausibility import _FMP, _wired
from test_report_key_management_2026_12_20 import _f, _r
from test_ticker_report_schema_parity import (  # noqa: F401 (an autouse fixture)
    _make_collected_data, _no_live_benchmark_lookup,
)


@pytest.fixture(autouse=True)
def _cold(monkeypatch):
    """No float row, Holders answer or side read of another test."""
    monkeypatch.setattr(ff, "_rows", {})
    for name in ("_cache", "_inflight"):
        monkeypatch.setattr(hs, name, {})
    monkeypatch.setattr(hs, "_background_tasks", set())
    monkeypatch.setattr(cot, "_side_tasks", set())


# ── Congress: the trades the card counts come first ────────────────────────────────────

_OLD_BIG = [_trade("2025-12-30", "Pelosi", amount="$5,000,001 - $25,000,000"),
            _trade("2025-12-24", "Pelosi", amount="$5,000,001 - $25,000,000"),
            _trade("2021-10-29", "Hickenlooper", amount="$25,000,001 - $50,000,000")]
_COUNTED = [_trade("2026-10-02", "Sessions", amount="$250,001 - $500,000"),
            _trade("2025-12-31", "Edge"), _trade("2026-03-27", "Armstrong")]


def _by_value(rows):
    """The app's own order of the list (`HoldersModels.swift`, "By Value")."""
    return sorted(rows, key=lambda a: -a.amount_range_max_millions)


def test_no_uncounted_trade_stands_above_a_counted_one(monkeypatch):
    _freeze(monkeypatch, "2026-12-31")
    card, _, rows = _build(_OLD_BIG + _COUNTED)
    assert {a.date for a in _by_value(rows)[:3]} == {"2026-10-02", "2026-03-27", "2025-12-31"}
    old = [a.date for a in _by_value(rows) if a.date < card.window_start]
    assert old == ["2021-10-29", "2025-12-30", "2025-12-24"], "still by size among themselves"
    assert len(rows) == 6 and card.num_sellers == 3, "nothing is taken off the list"
    printed = {a.date: (a.amount_range, a.change_in_millions) for a in rows}
    assert printed["2025-12-30"] == ("$5,000,001 - $25,000,000", -15.0), "what a row prints stays"


def test_the_card_says_what_its_totals_cover_and_the_report_keeps_its_own_words(monkeypatch):
    _freeze(monkeypatch, "2026-12-31")
    recent = HoldersService.__new__(HoldersService)._build_recent_activities(
        [], [], [], 100.0, house_trades=_OLD_BIG + _COUNTED)
    assert recent.congress_activities.summary.period_description == "Totals: last 12 months"
    signals = C._build_hidden_market_signals(
        HoldersResponse(symbol="AAPL", recent_activities=recent), None, None)
    assert signals["congress"]["period"] == "Last 12 Months", "it lists the counted trades only"
    assert [t["date"] for t in signals["congress"]["trades"]] == [
        "2026-10-02", "2026-03-27", "2025-12-31"]


def _app_net_on_the_card(card):
    """`CongressActivitySummary.netFlowInMillions`, printed in thousands."""
    return f"{abs(card.total_buys_in_millions - card.total_sells_in_millions) * 1000:.0f}K"


def test_the_card_and_the_chart_print_the_same_net(monkeypatch):
    """Apple: $623,500 bought and $1,055,000 sold. The card subtracts and says $431K; the chart
    got the rounded net and said $432K."""
    bars = [SmartMoneyFlowDataPointSchema(month="12/2026", buy_volume=0.6235, sell_volume=1.055)]
    whole = HoldersService._build_summary(bars, share_digits=6, plain_net=True)
    assert f"{abs(whole.total_net_flow) * 1000:.0f}K" == "431K"
    assert whole.total_net_flow == whole.total_buy - whole.total_sell and whole.is_positive is False
    # Through the build: half-thousands of every size, on both sides.
    _freeze(monkeypatch, "2026-12-31")
    amounts = ["$1,000 - $2,000", "$2,000 - $5,000", "$15,001 - $50,000", "$50,001 - $100,000"]
    trades = [_trade(f"2026-{1 + i % 12:02d}-10", f"M{i}", "Sale" if i % 3 else "Purchase",
                     amounts[i % 4]) for i in range(41)]
    card, chart, _ = _build(trades)
    assert chart.summary.total_net_flow == (
        card.total_buys_in_millions - card.total_sells_in_millions)
    assert f"{abs(chart.summary.total_net_flow) * 1000:.0f}K" == _app_net_on_the_card(card)


# ── institutions: one kind of share after a split ──────────────────────────────────────

#: Netflix's stored nets, oldest first; it split 10-for-1 in the fifth of these quarters.
_NETFLIX = ("-5.05", "-0.21", "-5.92", "-8.03", "-35.92", "-25.89", "24.36", "-176.45")


def _chart(monkeypatch, nets, split=None, ratio=(10.0, 1.0), **kw):
    """Six stored quarters; the newest two are always read again (`volatile`)."""
    rows = [_stored(pair, net, "0", "0") for pair, net in zip(_PAIRS, nets)]
    newest = iter([_fmp_row(net=float(net) * 1e6) for net in nets[-2:]])
    splits = []
    if split is not None:
        year, quarter = _PAIRS[split]
        splits = [{"date": f"{year}-{quarter * 3 - 1:02d}-17",
                   "numerator": ratio[0], "denominator": ratio[1]}]
    svc = _service(monkeypatch, rows=rows, splits=kw.pop("splits", splits),
                   quarter=lambda: next(newest))
    return svc, svc._build_hedge_fund_smart_money("NFLX", None)


@pytest.mark.asyncio
async def test_two_years_across_a_split_are_added_in_todays_shares(monkeypatch):
    _, build = _chart(monkeypatch, _NETFLIX, split=4)
    chart = await build
    assert chart.summary.total_net_flow == pytest.approx(-406.0)
    assert [round(p.buy_volume - p.sell_volume, 2) for p in chart.flow_data] == [
        -50.5, -2.1, -59.2, -80.3, -35.92, -25.89, 24.36, -176.45]


@pytest.mark.asyncio
async def test_the_direction_can_turn_with_the_split(monkeypatch):
    """Small sales before it were ten times as large as the purchases after it."""
    nets = ("-13", "0", "0", "0", "0", "0", "65", "0")
    _, build = _chart(monkeypatch, nets, split=4)
    chart = await build
    assert chart.summary.total_net_flow == -65.0 and chart.summary.is_positive is False


@pytest.mark.asyncio
@pytest.mark.parametrize("ratio,first", [((1.0, 20.0), -5.0), ((3.0, 2.0), -150.0)])
async def test_a_reverse_split_and_a_small_one(monkeypatch, ratio, first):
    nets = ("-100",) + ("-1",) * 7
    _, build = _chart(monkeypatch, nets, split=4, ratio=ratio)
    chart = await build
    assert -chart.flow_data[0].sell_volume == first
    assert -chart.flow_data[4].sell_volume == -1.0, "the split's own quarter is already restated"


@pytest.mark.asyncio
@pytest.mark.parametrize("splits,total", [([], -233.11), (None, -81.02)])
async def test_without_a_known_split_the_quarters_stay_as_filed(monkeypatch, splits, total):
    """None = the lookup failed: the two newest quarters are withheld, as before."""
    _, build = _chart(monkeypatch, _NETFLIX, splits=splits)
    assert (await build).summary.total_net_flow == pytest.approx(total)


@pytest.mark.asyncio
async def test_what_is_stored_stays_as_filed(monkeypatch):
    """Stored in today's shares, a quarter would be multiplied again on the next build."""
    svc, build = _chart(monkeypatch, _NETFLIX, split=7)
    chart = await build
    await asyncio.gather(*hs._background_tasks)
    saved = {(r["year"], r["quarter"]): float(r["net_flow"]) for r in svc.saved[0]}
    assert saved[_PAIRS[6]] == 24.36
    assert chart.flow_data[6].buy_volume == 243.6


@pytest.mark.asyncio
async def test_a_reverse_split_leaves_small_quarters_their_direction(monkeypatch):
    """1-for-20: rounded to 10,000 shares, six quarters of selling were empty and the two years
    read "Net Buy 20K shares" where 3,500 were sold."""
    nets = ("-0.09", "-0.08", "-0.07", "-0.09", "-0.06", "-0.08", "0.01", "0.01")
    _, build = _chart(monkeypatch, nets, split=6, ratio=(1.0, 20.0))
    chart = await build
    assert chart.flow_data[0].net_flow == -0.0045 and all(p.has_activity for p in chart.flow_data)
    assert (chart.summary.total_net_flow, chart.summary.is_positive) == (-0.0035, False)
    assert (chart.summary.total_buy, chart.summary.total_sell) == (0.02, 0.0235)


def _prices(first, today):
    """Daily closes of a stock whose first session is ``first``."""
    first, today = date.fromisoformat(first), date.fromisoformat(today)
    days = (first + timedelta(days=i) for i in range((today - first).days + 1))
    return [DailyPricePointSchema(date=d.isoformat(), price=20.0) for d in days if d.weekday() < 5]


#: Wolfspeed on 2026-12-30. Its old shares were replaced by new ones on 2025-09-29.
_WOLFSPEED = ("-12.47", "-0.48", "0", "0", "0", "8.9", "24.39", "-9.23")


async def _two_years(monkeypatch, today, first, nets=_WOLFSPEED):
    """The chart with the clock on ``today`` for a stock that first traded on ``first``."""
    at = datetime.fromisoformat(f"{today}T18:00:00+00:00")
    _freeze(monkeypatch, today)
    monkeypatch.setattr(hs, "latest_filed_13f_quarter", lambda now=None: latest_filed_13f_quarter(at))
    pairs = HoldersService._generate_quarter_keys(8)
    newest = iter([_fmp_row(net=float(net) * 1e6) for net in nets[-2:]])
    svc = _service(monkeypatch, quarter=lambda: next(newest),
                   rows=[_stored(pair, net, "0", "0") for pair, net in zip(pairs, nets)])
    return await svc._build_hedge_fund_smart_money("WOLF", _prices(first, today))


@pytest.mark.asyncio
async def test_the_quarters_of_a_replaced_stock_are_not_the_new_ones(monkeypatch):
    """The total read "Net Buy 11.11M shares": 12.95M sales of the old stock were taken off."""
    chart = await _two_years(monkeypatch, "2026-12-30", "2025-09-29")
    assert [p.net_flow for p in chart.flow_data] == [0, 0, 0, 0, 0, 8.9, 24.39, -9.23]
    assert chart.summary.total_net_flow == pytest.approx(24.06)
    assert [p.buyers_count is None for p in chart.flow_data] == [True] * 3 + [False] * 5


@pytest.mark.asyncio
async def test_small_purchases_after_a_reverse_split_are_counted_too(monkeypatch):
    nets = ("0.09", "0.08", "0", "0", "0", "0", "0", "-0.01")
    _, build = _chart(monkeypatch, nets, split=6, ratio=(1.0, 20.0))
    total = (await build).summary
    assert (total.total_buy, total.total_sell, total.total_net_flow) == (0.0085, 0.01, -0.0015)


@pytest.mark.asyncio
@pytest.mark.parametrize("today,first", [
    ("2026-12-30", "2024-12-02"),
    # The oldest quarter (to 2024-12-31) ended before the 760 days of prices asked for.
    ("2027-02-10", "2025-01-13"), ("2027-02-10", "2025-01-21"),
])
async def test_an_older_stock_keeps_all_eight_quarters(monkeypatch, today, first):
    chart = await _two_years(monkeypatch, today, first)
    assert chart.flow_data[0].net_flow == -12.47
    assert chart.summary.total_net_flow == pytest.approx(11.11)


@pytest.mark.asyncio
@pytest.mark.parametrize("closes", [
    [("2026-12-15", .02090278, 3.01), ("2026-12-16", .01854167, 2.67),
     ("2026-12-17", .215, 2.58), ("2026-12-18", 2.54, 2.54)],           # ZYN, divided twice
    [("2026-12-16", .2225, 2.67), ("2026-12-17", .215, 2.58), ("2026-12-18", 2.54, 2.54)],
])
async def test_a_split_that_fmp_divides_twice_is_one_split(monkeypatch, closes):
    """Measured 2026-12-19. Two rows made 1-for-144 of it, in every reader that multiplies them:
    the institutions' quarters, the whales' trades and the Trillion-Dollar Club."""
    class _Bars:
        async def get_historical_prices(self, *a):
            return [{"symbol": "ZYN", "date": d, "close": now} for d, _, now in closes]

        async def get_historical_prices_non_split_adjusted(self, *a):
            return [{"symbol": "ZYN", "date": d, "adjClose": was} for d, was, _ in closes]

    async def nothing(*a, **k):
        return None

    monkeypatch.setattr(cas, "get_fmp_client", lambda: _Bars())
    svc = cas.CorporateActionsService()
    monkeypatch.setattr(svc, "_db_get", nothing)
    monkeypatch.setattr(svc, "_db_put", nothing)
    rows = await svc.get_split_rows("ZYN", "2026-10-01", "2026-12-31")
    assert [(r["date"], r["numerator"], r["denominator"]) for r in rows] == [("2026-12-18", 1, 12)]
    assert HoldersService._quarter_split_ratios(rows, [(2026, 4)]) == {
        (2026, 4): pytest.approx(1 / 12)}
    assert split_ratio_in_window(rows, "2026-09-30", "2026-12-31") == pytest.approx(1 / 12)


@pytest.mark.asyncio
async def test_two_splits_of_one_ratio_a_month_apart_stay_two(monkeypatch):
    svc = cas.CorporateActionsService()
    events = [cas.AdjustmentEvent(date=d, observed=2.0, numerator=n, denominator=1)
              for d, n in (("2026-03-02", 2), ("2026-04-06", 2), ("2026-04-08", 3))]

    async def known(*a, **k):
        return events

    monkeypatch.setattr(svc, "_events_or_none", known)
    rows = await svc.get_split_rows("ACME", "2026-01-01", "2026-06-30")
    assert [(r["date"], r["numerator"]) for r in rows] == [
        ("2026-04-08", 3), ("2026-04-06", 2), ("2026-03-02", 2)]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [FMPRateLimitException("slow"), FMPUnavailableException("down")])
async def test_an_outage_is_never_a_company_without_institutions(monkeypatch, error):
    """A failed read was an empty list: "not available" for everybody for 24 hours."""
    async def fails(self, endpoint, params=None, **kw):
        assert endpoint == "institutional-ownership/extract-analytics/holder"
        raise error

    monkeypatch.setattr(FMPClient, "_make_request", fails)
    client = FMPClient.__new__(FMPClient)
    with pytest.raises(type(error)):
        await client.get_institutional_holder("ACME")
    # The build that gets it is served, and not kept.
    fmp = _FMP({"ownershipPercent": 60.0})
    fmp.get_institutional_holder = client.get_institutional_holder
    out, degraded = await _wired(fmp)._build_holders("ACME")
    assert "Institutional holders" in degraded
    assert out.shareholder_breakdown.top_10_owners.institutions == []


def _holders(price, n=5):
    return [{"investorName": f"F{i}", "sharesNumber": 1e6 * (i + 1), "changeInSharesNumber": 0,
             "marketValue": 1e6 * (i + 1) * price, "ownership": 1.0} for i in range(n)]


def _flow(holders, net, close):
    svc = HoldersService.__new__(HoldersService)
    return svc._build_recent_activities(
        holders, [], [], 0.0, inst_quarter_aggregate=_fmp_row(net=net),
        daily_prices=_close(close)).institutional_flow_summary.net_flow_in_billions


def test_the_quarter_is_valued_at_the_price_the_filings_used():
    """SanDisk split 10-for-1 after the quarter: 10M shares at $1,000 are $10B, not $1B."""
    assert _flow(_holders(1000.0), 10_000_000, 100.0) == pytest.approx(10.0)
    assert _flow(_holders(2.0), -2_000_000, 40.0) == pytest.approx(-0.004), "a reverse split"
    assert _flow(_holders(0.1), -20_000_000, 15.0) == pytest.approx(-0.002), "1-for-150, not $300M"


@pytest.mark.parametrize("holders", [
    _holders(101.0),                                     # agrees with the close
    _holders(1000.0, n=2),                               # too few to vouch for a price
    _holders(100_000.0), _holders(0.1),                  # no split: wrong values on the filings
    [h for p in (10.0, 500.0, 900.0, 2000.0, 5000.0) for h in _holders(p, n=1)],   # no two alike
    [], [{"sharesNumber": 0, "marketValue": 5}, None, "x", {"sharesNumber": float("nan")}],
])
def test_otherwise_the_close_stands(holders):
    svc = HoldersService.__new__(HoldersService)
    out = svc._build_institutional_flow_summary(
        [], aggregate_data=_fmp_row(net=10_000_000), daily_prices=_close(100.0),
        filed_price=svc._filed_share_price(holders))
    assert out.net_flow_in_billions == pytest.approx(1.0)


# ── insiders: today's shares, and a percent of the right count ─────────────────────────

_SPLIT = [{"date": "2026-11-20", "numerator": 10.0, "denominator": 1.0}]


def test_a_balance_from_before_a_split_is_counted_in_todays_shares():
    roster = [{"owner": "Before", "numberOfShares": 1000.0, "as_of": "2026-11-19"},
              {"owner": "After", "numberOfShares": 9000.0, "as_of": "2026-11-20"},
              {"owner": "Unknown", "numberOfShares": None, "as_of": "2026-01-02"},
              {"owner": "Undated", "numberOfShares": 7.0, "as_of": None}]
    out = in_todays_shares(roster, _SPLIT)
    assert [r["numberOfShares"] for r in out] == [10_000.0, 9000.0, None, 7.0]
    assert roster[0]["numberOfShares"] == 1000.0, "the caller's rows are not changed"
    for none in (None, [], ()):
        assert in_todays_shares(roster, none) is roster


def _filed(who, day, owned, price, title, kind="S-Sale"):
    return {"symbol": "ACME", "companyCik": "0000320193", "reportingName": who,
            "reportingCik": who[:4], "typeOfOwner": f"officer: {title}",
            "transactionType": kind, "acquisitionOrDisposition": "D",
            "securitiesTransacted": 10, "price": price, "securitiesOwned": owned,
            "directOrIndirect": "D", "securityName": "Common Stock", "formType": "4",
            "transactionDate": day, "filingDate": day}


_TODAY = datetime.now(timezone.utc).date()
_FOUR_QUARTERS = window_for_quarters(recent_quarters(4))
_TWO_YEARS = window_for_quarters(HoldersService._generate_quarter_keys(8))
# The end of the newest quarter in both windows. For six weeks after a quarter's end the chart's last
# quarter is still one behind, so the end of the four quarters lies in just one of them.
_IN_BOTH = min(_FOUR_QUARTERS[1], _TWO_YEARS[1])


def _day(ago=0, before=_TODAY.isoformat()):
    return (date.fromisoformat(before) - timedelta(days=ago)).isoformat()


class _Actions:
    """Answers like the real service: the splits inside the window asked for, None for a
    window in ``lost``, None to the first ``down`` questions (an outage of some seconds) and to
    question number ``hiccup`` alone. The daily look at the running quarter answers ``running``."""

    def __init__(self, splits, lost=(), down=0, hiccup=0, running=()):
        self.splits, self.lost, self.down, self.asked = splits, lost, down, []
        self.hiccup, self.running = hiccup, running

    async def get_running_split_rows(self, symbol, history, **_):
        return None if self.running is None else list(self.running)

    async def get_unusual_split_rows(self, symbol, history):
        return [], []

    async def get_split_rows(self, symbol, since=None, until=None):
        self.asked.append((since, until))
        number = len(self.asked)
        if (since, until) in self.lost or number <= self.down or number == self.hiccup:
            return None
        return [s for s in self.splits if since <= s["date"] <= until]

    async def unclassified_adjustment_dates_or_none(self, *a, **k): return []
    async def has_unclassified_adjustment(self, *a, **k): return False


class _Split(_FMP):
    """A company that split 10-for-1; one insider's last filing is from before it, one's after."""

    def __init__(self, filed, kind, price, adr=False):
        super().__init__({"ownershipPercent": 60.0, "cik": "0000320193"})
        self.adr = adr
        self.rows = [_filed("Before Ann", filed, 200_000, price, "Chief Executive Officer", kind),
                     _filed("Later Bob", _day(5), 1_500_000, 10.0, "Chief Financial Officer")]

    async def get_shares_float(self, t): return {"freeFloat": 99.0, "outstandingShares": 1e8}
    async def get_stock_price_quote(self, t):
        return {"price": 10.0, **({"isAdr": True} if self.adr else {})}

    async def get_insider_trades_since(self, since, **k): return self.rows

    async def get_historical_prices(self, t, from_date=None, to_date=None):
        """On the market since before the two years, plus the days of the filings."""
        return [{"date": day, "close": 10.0} for day in
                (_day(759), _day(758), *(r["transactionDate"] for r in self.rows))]


def _built(split_day, filed, kind="A-Award", price=0.0, adr=False, lost=(), down=0,
           ratio=(10.0, 1.0), also=(), hiccup=0, running=(), **ann):
    """(the Top 10 Insiders sheet, the windows asked, what degraded, the whole answer). ``ann``
    changes fields of the CEO's line, ``also`` adds lines of other people or holdings."""
    fmp = _Split(filed, kind, price, adr)
    fmp.rows[0].update(ann)
    fmp.rows.extend(also)
    svc = _wired(fmp)
    svc.corporate_actions = _Actions(
        [{"date": split_day, "numerator": ratio[0], "denominator": ratio[1]}], lost, down, hiccup,
        running)
    out, degraded = asyncio.run(svc._build_holders("ACME"))
    sheet = [(i.name, i.value_in_millions, i.percent_ownership)
             for i in out.shareholder_breakdown.top_10_owners.insiders]
    return sheet, svc.corporate_actions.asked, degraded, out


_IN_TODAYS_SHARES = [("Ann Before", 20.0, 2.0), ("Bob Later", 15.0, 1.5)]
_AS_FILED = [("Bob Later", 15.0, 1.5), ("Ann Before", 2.0, 0.2)]


@pytest.mark.parametrize("kind", ["S-Sale", "P-Purchase", "F-InKind", "S-Sale+OE", "S-Sale+DIS"])
def test_any_line_filed_at_the_market_price_gives_a_split_away(kind):
    """The split is a month old, in no finished quarter. Only pure sales and purchases counted, so
    after a tax withholding the CEO stood with a tenth of the shares."""
    sheet, asked, degraded, _ = _built(_day(30), _day(60), kind, price=100.0)
    assert sheet == _IN_TODAYS_SHARES and degraded == []
    assert (insider_window_cutoff(), _day()) in asked


@pytest.mark.parametrize("split_day,filed", [
    (_day(20, _IN_BOTH), _day(40, _IN_BOTH)),
    (_day(60, _FOUR_QUARTERS[0]), _day(90, _FOUR_QUARTERS[0])),   # older than the four quarters
])
def test_a_split_no_filed_price_gives_away_is_known_from_the_13f_part(split_day, filed):
    """Netflix, 10-for-1 on 2025-11-17: a director with just an award before it read $2.2M, 0.0009%
    where it is $21.9M. Nothing more is asked for: both windows are the institutions' own."""
    sheet, asked, degraded, out = _built(split_day, filed)
    assert sheet == _IN_TODAYS_SHARES and degraded == []
    assert set(asked) == {_FOUR_QUARTERS, _TWO_YEARS}
    assert [s["date"] for s in split_steps_of(out)] == [split_day]
    assert "share_splits" not in json.dumps(out.model_dump()), "the server's own, never on the wire"


def split_steps_of(out):
    """The splits on the build's detail, one split named by two look-ups counted once."""
    rows = {r["date"]: r for r in out.ownership_detail.share_splits}
    return [rows[day] for day, _ in split_steps(out.ownership_detail.share_splits)]


def test_an_older_split_counts_beside_the_one_a_trade_gives_away():
    fmp = _Split(_day(20, _FOUR_QUARTERS[0]), "A-Award", 0.0)
    fmp.rows.append(_filed("Seller Cy", _day(60), 100, 100.0, "Vice President"))
    svc = _wired(fmp)
    svc.corporate_actions = _Actions([
        {"date": day, "numerator": 10.0, "denominator": 1.0}
        for day in (_day(-2, _FOUR_QUARTERS[0]), _day(30))])
    out, _ = asyncio.run(svc._build_holders("ACME"))
    first = out.shareholder_breakdown.top_10_owners.insiders[0]
    assert (first.name, first.value_in_millions) == ("Ann Before", 200.0), "10-for-1 twice"


def test_the_two_years_stand_in_for_a_lost_read_of_the_four_quarters():
    day = _day(20, _TWO_YEARS[1])
    sheet, _, _, _ = _built(day, _day(20, day), lost=(_FOUR_QUARTERS,))
    assert sheet == _IN_TODAYS_SHARES
    # Neither can be read: as filed, and the build is not kept for a day.
    sheet, _, degraded, _ = _built(day, _day(20, day), lost=(_FOUR_QUARTERS, _TWO_YEARS))
    assert sheet == _AS_FILED and degraded


def test_an_outage_of_some_seconds_is_not_kept_for_a_day_either(monkeypatch):
    """The two questions for the insiders fail, the chart's own a moment later is answered: the
    CEO's award stood in old shares, and the build was kept as complete."""
    # Both windows end on the same day, as on most days of the year.
    monkeypatch.setattr(hs, "recent_quarters",
                        lambda count: HoldersService._generate_quarter_keys(8)[-count:])
    day = _day(20, _IN_BOTH)
    sheet, asked, degraded, _ = _built(day, _day(20, day), down=2)
    assert len(asked) > 2 and sheet == _AS_FILED and degraded == ["Insider share basis"]
    sheet, _, degraded, _ = _built(day, _day(20, day), down=1)
    assert sheet == _IN_TODAYS_SHARES and degraded == [], "one of the two is enough"


def test_the_four_quarters_do_not_stand_in_for_a_lost_read_of_the_two_years():
    """A split older than the four quarters, and only the second look-up refused: the CEO's award
    stayed in old shares ($2.0M for $20.0M) and was kept for a day, the chart's own look-up a
    moment later having been answered."""
    split_day = _day(60, _FOUR_QUARTERS[0])
    sheet, asked, degraded, _ = _built(split_day, _day(30, split_day), hiccup=2)
    assert asked[:3] == [_FOUR_QUARTERS, _TWO_YEARS, _TWO_YEARS]
    assert sheet == _AS_FILED and degraded == ["Insider share basis"]


@pytest.mark.parametrize("kind,price", [("A-Award", 0.0), ("S-Sale", 100.0)])
def test_a_split_that_was_found_does_not_vouch_for_the_years_nobody_could_read(kind, price):
    """Found in the four quarters and applied; an older one may still be missing."""
    split_day = _day(20, _IN_BOTH)
    sheet, _, degraded, _ = _built(split_day, _day(20, split_day), kind, price, hiccup=2)
    assert sheet == _IN_TODAYS_SHARES and degraded == ["Insider share basis"]
    _, _, degraded, _ = _built(split_day, _day(20, split_day), kind, price, adr=True, hiccup=2)
    assert degraded == ["Insider share basis"], "one nobody could look for can hide what a US share is"


def test_without_the_quote_the_counts_stay_as_filed_and_are_not_kept():
    """The quote says whether the shares are an ADR's. A second read of the profile did, too: asked
    for again by every build of a stock that had split."""
    svc = _wired(_Split(_day(60), "S-Sale", 100.0))
    svc.fmp.get_company_profile = AsyncMock(side_effect=AssertionError("the quote knows"))
    prices = [DailyPricePointSchema(date=_day(60), price=10.0)]
    split = {"date": _day(30), "numerator": 10.0, "denominator": 1.0}

    def basis(is_adr):
        return asyncio.run(svc._insider_basis("ACME", svc.fmp.rows, prices, [split], is_adr))[1:]

    # At an ADR it is the ADS that split, and no insider's count is restated for it. The last value:
    # how many ordinary shares one ADS is. The one sale is from before the split.
    assert (basis(None), basis(True), basis(False)) == (
        ([], False, 1.0), ([split], True, None), ([split], True, 1.0))


def test_a_lost_look_up_of_the_trades_keeps_what_the_other_two_found():
    """Cay AI keeps such a build for a day: it said "200,000 shares" and no word about the split,
    while the look-ups of the 13F part had found it."""
    split_day = _day(20, _IN_BOTH)
    sheet, asked, degraded, out = _built(split_day, _day(20, split_day), "S-Sale", 100.0,
                                         lost=((insider_window_cutoff(), _day()),))
    assert (insider_window_cutoff(), _day()) in asked
    assert sheet == _IN_TODAYS_SHARES and degraded == ["Insider share basis"]
    people = {p["name"]: p["holdings"] for p in cot._insiders_block(out.ownership_detail)["people"]}
    assert "(2,000,000 in today's shares, after the 10-for-1 split" in people["Ann Before"][0]


def test_the_trades_own_look_up_still_counts_when_the_other_two_failed():
    """A sale at $100 gives the split away; its look-up is the third and is answered."""
    day = _day(20, _IN_BOTH)
    sheet, asked, _, _ = _built(day, _day(20, day), "S-Sale", 100.0, down=2)
    assert (insider_window_cutoff(), _day()) in asked[2:] and sheet == _IN_TODAYS_SHARES


def test_a_recent_split_does_not_hide_an_older_one():
    recent, older = _day(20, _IN_BOTH), _day(60, _FOUR_QUARTERS[0])
    svc = _wired(_Split(_day(30, older), "A-Award", 0.0))
    svc.corporate_actions = _Actions([
        {"date": day, "numerator": 10.0, "denominator": 1.0} for day in (recent, older)])
    out, _ = asyncio.run(svc._build_holders("ACME"))
    first = out.shareholder_breakdown.top_10_owners.insiders[0]
    assert (first.name, first.value_in_millions) == ("Ann Before", 200.0), "10-for-1 twice"


def test_a_stock_that_began_trading_later_has_no_split_to_miss():
    svc = _wired(_Split(_day(30), "A-Award", 0.0))
    svc.corporate_actions = _Actions([], down=9)
    new, old = ([DailyPricePointSchema(date=day, price=10.0)]
                for day in (_day(-1, _TWO_YEARS[1]), _TWO_YEARS[1]))
    assert asyncio.run(svc._splits_in_hand("ACME", new, [])) == ([], True)
    assert asyncio.run(svc._splits_in_hand("ACME", old, [])) == ([], False)


def test_after_new_year_both_windows_must_have_been_read(monkeypatch):
    """From January 1 to mid-February the four quarters end on December 31, the chart's two years
    still on September 30. The look-up of the four quarters refused, a split of November was missed
    and the CEO's $2.0M for $20.0M kept for a day."""
    monkeypatch.setattr(hs, "recent_quarters", lambda count: [(2026, q) for q in (1, 2, 3, 4)])
    monkeypatch.setattr(HoldersService, "_generate_quarter_keys", staticmethod(
        lambda count: [(2024, 4), *((2025, q) for q in (1, 2, 3, 4)), *((2026, q) for q in (1, 2, 3))]))
    svc = _wired(_Split("2026-10-30", "A-Award", 0.0))
    split = {"date": "2026-11-20", "numerator": 10.0, "denominator": 1.0}

    def read(days, four_quarters):
        bars = [DailyPricePointSchema(date=day, price=10.0) for day in days]
        return asyncio.run(svc._splits_in_hand("ACME", bars, four_quarters))

    ordinary, stopped = ("2026-06-01", "2026-11-02"), ("2025-03-03", "2025-11-14")
    svc.corporate_actions = _Actions([])
    assert read(ordinary, [split]) == ([split], True)
    assert read(ordinary, []) == ([], True)
    assert read(ordinary, None) == ([], False), "nobody looked at October to December"
    assert read(["2026-11-02"], None) == ([], False)
    assert read(["2027-01-08"], None) == ([], True), "it first traded after both"
    assert read(["2026-12-31", "2027-01-04"], None) == ([], True), (
        "listed on the last day: one bar never answers the look-up, and no split can lie before it")
    assert read(stopped, None) == ([], True), (
        "a stock taken over a year ago answers None for the four quarters on every build; the two "
        "years were read and hold every day it traded: its page was built again at each opening")
    assert read(["2025-03-03", "2026-09-30"], None) == ([], True), "its last day is in the two years"
    assert read([*stopped, "2027-01-08"], None) == ([], True), "halted the whole quarter"
    assert read([*stopped, "2026-12-31"], None) == ([], False), (
        "it traded again on the quarter's last day: a split can lie just before it")
    assert read([], None) == ([], False), "no price history: nobody knows whether it traded"
    svc.corporate_actions = _Actions([], down=9)
    assert read(["2026-06-01"], [split]) == ([split], False)
    assert read(["2026-11-02"], [split]) == ([split], True), "it first traded after the two years"
    assert read(["2026-11-02"], None) == ([], False)
    assert read(stopped, None) == ([], False), "the look-up that could tell was lost"


def _trust(day, owned):
    return dict(_filed("Before Ann", day, owned, 0, "Chief Executive Officer", "G-Gift"),
                directOrIndirect="I")


def test_a_trust_from_before_an_older_split_is_told_in_the_chat_and_found_in_the_report():
    """The CEO's own shares are from this year, her trust's from before a split older than the last
    four quarters: only the balances of the sheet, all direct, decided how far back to look."""
    day = _day(60, _FOUR_QUARTERS[0])
    before = _day(90, _FOUR_QUARTERS[0])
    _, _, degraded, out = _built(day, _day(9), also=[_trust(before, 500_000)])
    held = {p["name"]: p["holdings"] for p in
            cot._insiders_block(out.ownership_detail)["people"]}["Ann Before"]
    assert held == [
        f"Common Stock held directly: 200,000 shares as of {_day(9)}",
        f"Common Stock held indirectly: 500,000 shares as of {before} (5,000,000 in today's "
        f"shares, after the 10-for-1 split of {day})"]
    assert degraded == []
    # The same splits restate a founder's yearly 13G in the report.
    data = _make_collected_data(ticker="ACME")
    data.holders_response, data.insider_split_rows = out, []
    assert [s["date"] for s in C._known_splits(data)] == [day]


# A Form 4 filed after a split for a trade before it: in old shares or in new ones.
_SPLIT_DAY = _day(20, _IN_BOTH)


@pytest.mark.parametrize("trade_ago,kind", [(1, "S-Sale"), (1, "F-InKind"), (2, "P-Purchase")])
@pytest.mark.parametrize("owned,price", [(2_000_000, 10.0), (200_000, 100.0)])
def test_a_late_filing_is_counted_in_the_shares_it_states(trade_ago, kind, owned, price):
    """Sold the day before a 10-for-1 split and filed two days after it, in new shares: the CEO's
    $20M read $200M, 20% of the company. The filed price beside that day's close tells which."""
    traded = _day(trade_ago, _SPLIT_DAY)
    sheet, _, degraded, out = _built(_SPLIT_DAY, traded, kind, price, securitiesOwned=owned,
                                     filingDate=_day(-2, _SPLIT_DAY))
    assert sheet == _IN_TODAYS_SHARES and degraded == []
    (ann,) = [p["holdings"] for p in cot._insiders_block(out.ownership_detail)["people"]
              if p["name"] == "Ann Before"]
    said = "already" if owned == 2_000_000 else "2,000,000"
    assert ann == [f"Common Stock held directly: {owned:,} shares as of {traded} ({said} in "
                   f"today's shares, after the 10-for-1 split of {_SPLIT_DAY})"]
    assert "price_to_close" not in json.dumps(out.model_dump())


@pytest.mark.parametrize("from_holders", [True, False])
def test_the_report_counts_a_late_filing_the_same_way(from_holders):
    """Also when the Holders build came without the balances and the report reads its own rows."""
    traded, late = _day(1, _SPLIT_DAY), _day(-2, _SPLIT_DAY)
    rows = [dict(_filed("Before Ann", traded, 2_000_000, 10.0, "Chief Executive Officer"),
                 filingDate=late)]
    split = [{"date": _SPLIT_DAY, "numerator": 10, "denominator": 1}]
    data = _make_collected_data(ticker="ACME")
    data.profile = {**data.profile, "ceo": "Ann Before", "cik": "0000320193"}
    data.quote = {**data.quote, "price": 10.0, "marketCap": 1e9}
    data.shares_float = {"freeFloat": 99.0, "outstandingShares": 1e8}
    data.insider_trades, data.insider_split_rows = rows, split
    data.historical = {"historical": [{"date": _day(n), "close": 10.0} for n in range(300)]}
    if from_holders:
        data.holders_response = _built(_SPLIT_DAY, traded, "S-Sale", 10.0, filingDate=late,
                                       securitiesOwned=2_000_000)[3]
    C.TickerReportDataCollector()._build_sections(data)
    ceo = data.key_management_partial["officers"][0]
    assert (ceo["name"], ceo["ownership"], ceo["percent_owned"]) == ("Ann Before", "2.0M", 2.0)


def test_a_filing_without_a_price_is_in_the_shares_of_the_trade_day():
    """An award filed late: nothing tells, and forms count the shares of the day they report."""
    sheet, _, _, _ = _built(_SPLIT_DAY, _day(1, _SPLIT_DAY), filingDate=_day(-2, _SPLIT_DAY))
    assert sheet == _IN_TODAYS_SHARES


def test_every_holding_of_the_filing_goes_by_its_one_price():
    """The sale is on the CEO's own line; the trust in the same Form 4 has no price of its own."""
    traded, late = _day(1, _SPLIT_DAY), {"filingDate": _day(-2, _SPLIT_DAY)}
    _, _, _, out = _built(_SPLIT_DAY, traded, "S-Sale", 10.0, securitiesOwned=2_000_000,
                          also=[{**_trust(traded, 700_000), **late}], **late)
    (ann,) = [p["holdings"] for p in cot._insiders_block(out.ownership_detail)["people"]
              if p["name"] == "Ann Before"]
    assert ["(already in today's shares" in text for text in ann] == [True, True]
    # The sale of that filing is in today's shares as well: the note under the list said that
    # every transaction from before the split is "in the shares of its day".
    assert cot._insiders_block(out.ownership_detail)["share_splits"].endswith(
        "A transaction dated before it stands as filed: in the shares of its day, or in today's "
        "where that day's holding is already in them.")


def test_a_purchase_at_the_offering_price_is_not_a_late_filing():
    """X-energy's insiders bought at $23 on a day that closed at $36. After a later 2-for-1 that
    price sits nearer the new close, but nobody can file in shares that do not exist yet."""
    split_day, bought = _day(30), _day(60)
    sheet, _, degraded, out = _built(split_day, bought, "P-Purchase", 12.8, ratio=(2.0, 1.0),
                                     securitiesOwned=1_000_000, acquisitionOrDisposition="A",
                                     securitiesTransacted=400_000, filingDate=_day(58))
    assert sheet[0] == ("Ann Before", 20.0, 2.0) and degraded == []
    card = out.recent_activities.insider_activities.summary
    chart = out.insider_data.summary
    assert card.informative_buys_in_millions == chart.total_buy == 0.8, "400,000 then"
    assert "filed" not in out.model_dump()["recent_activities"]["insider_activities"]["activities"][0]
    people = {p["name"]: p["holdings"] for p in cot._insiders_block(out.ownership_detail)["people"]}
    assert f"1,000,000 shares as of {bought} (2,000,000 in today's" in people["Ann Before"][0]


def _ratio(*rows, symbol="ACME", close=10.0):
    """`price_to_close` of the balances read from Form 4 lines (kind, traded, filed, price, extra)."""
    made = [{**_filed("Lee Ann", traded, 1000 - n, price, "Chief Executive Officer", kind),
             "filingDate": filed, **(extra or {})}
            for n, (kind, traded, filed, price, extra) in enumerate(rows)]
    held = insider_holdings_from_rows(
        made, close_on=lambda day: close, symbol=symbol, today=date(2026, 12, 31))
    return [e["price_to_close"] for e in held["insiders"][0]["holdings"]]


def test_the_price_that_tells_is_a_market_price_of_the_same_filing():
    late = ("2026-09-09", "2026-09-11")
    assert _ratio(("S-Sale", *late, 100.0, None)) == [10.0]
    # An option's strike, a gift and a missing price say nothing about the shares.
    assert _ratio(("M-Exempt", *late, 10.0, {"acquisitionOrDisposition": "A"})) == [None]
    assert _ratio(("G-Gift", *late, 0, None)) == _ratio(("S-Sale", *late, None, None)) == [None]
    # Another filing of the same day, and another day of the same filing, are others.
    trust = {"directOrIndirect": "I"}
    award = {**trust, "acquisitionOrDisposition": "A"}
    assert _ratio(("S-Sale", "2026-09-09", "2026-09-09", 100.0, None),
                  ("A-Award", *late, 0, award)) == [10.0, None]
    assert _ratio(("S-Sale", "2026-09-10", "2026-09-11", 10.0, None),
                  ("A-Award", *late, 0, award)) == [1.0, None]
    # 1 Class A share of Berkshire is 1,500 of the Class B its page prices.
    assert _ratio(("S-Sale", *late, 750_000.0, {"securityName": "Class A Common Stock"}),
                  symbol="BRK-B", close=500.0) == [1.0]
    for nothing in (None, 0, -5.0, float("nan")):
        assert _ratio(("S-Sale", *late, 100.0, None), close=nothing) == [None]


def test_without_closes_the_balances_are_read_as_before():
    rows = [_filed("Lee Ann", "2026-09-09", 500, 100.0, "Chief Executive Officer")]
    (entry,) = insider_holdings_from_rows(rows, today=date(2026, 12, 31))["insiders"][0]["holdings"]
    assert (entry["shares"], entry["price_to_close"]) == (500, None)


def test_an_emptied_holding_needs_no_word_about_a_split():
    gone = InsiderHoldingSchema(shares=0, as_of="2026-07-01")
    assert cot._holding_text(gone, _SPLIT) == "Shares held directly: 0 shares as of 2026-07-01"


_TWO = [{"date": "2026-06-01", "numerator": 2, "denominator": 1},
        {"date": "2026-09-10", "numerator": 10, "denominator": 1}]


@pytest.mark.parametrize("filed,price,times", [
    ("2026-06-03", 10.0, 10),      # in the shares between the two splits
    ("2026-06-03", 20.0, 20),      # in those of the trade day
    ("2026-06-03", None, 20), ("2026-06-03", 0, 20), ("2026-06-03", float("nan"), 20),
    ("2026-05-29", 10.0, 20),      # filed before both: no shares but the old ones
    ("2026-09-12", 1.0, 1), ("2026-09-12", 20.0, 20),
    ("", 1.0, 1), (None, 1.0, 1), ("junk", 1.0, 1), ("2026-05-01", 1.0, 1),   # unknown, or a typo
])
def test_which_splits_a_late_filing_can_know(filed, price, times):
    assert restated_share_count(
        100, "2026-05-29", _TWO, price=price, close=1.0, filed=filed) == 100 * times


def test_a_reverse_split_works_the_same_way():
    split = [{"date": "2026-09-10", "numerator": 1, "denominator": 20}]
    for price, shares in ((1.0, 100_000), (0.05, 5_000)):
        assert restated_share_count(100_000, "2026-09-09", split, price=price, close=1.0,
                                    filed="2026-09-11") == shares


def test_an_adrs_split_leaves_the_insiders_shares_alone():
    """The split is the depositary share's; a Form 4 counts ordinary shares."""
    day = _day(20, _IN_BOTH)
    sheet, _, degraded, out = _built(day, _day(20, day), adr=True)
    assert sheet == _AS_FILED and degraded == [] and out.ownership_detail.share_splits == []


@pytest.mark.parametrize("found", [True, False])
def test_a_lookup_that_failed_is_not_kept_for_a_day(found):
    """The split is in the running quarter and the trades' own look-up failed: the daily look can
    still have found it, and the build is made again either way."""
    split_day = _day(30) if found else max(_day(30), _day(-1, _FOUR_QUARTERS[1]))
    split = {"symbol": "ACME", "date": split_day, "numerator": 10, "denominator": 1}
    sheet, _, degraded, _ = _built(split_day, _day(60), "S-Sale", price=100.0,
                                   lost=((insider_window_cutoff(), _day()),),
                                   running=[split] if found else [])
    assert sheet == (_IN_TODAYS_SHARES if found else _AS_FILED)
    assert degraded == ["Insider share basis"]


def test_the_chat_gives_a_balance_from_before_a_split_in_todays_shares_too():
    """The sheet ranked the CEO first with $20M; the chat's text had 200,000 shares beside the CFO's
    1,500,000 and no word about the split."""
    day, filed = _day(30), _day(60)
    out = _built(day, filed, "S-Sale", price=100.0)[3]
    said = cot._insiders_block(out.ownership_detail)
    held = {p["name"]: p["holdings"] for p in said["people"]}
    assert held["Ann Before"] == [
        f"Common Stock held directly: 200,000 shares as of {filed} (2,000,000 in today's shares, "
        f"after the 10-for-1 split of {day})"]
    assert held["Bob Later"] == [
        f"Common Stock held directly: 1,500,000 shares as of {_day(5)}"]
    assert said["share_splits"].startswith(f"10-for-1 split of {day}. ")
    plain = out.ownership_detail.model_copy(update={"share_splits": []})
    assert "split" not in json.dumps(cot._insiders_block(plain))


@pytest.mark.parametrize("splits,said", [
    ([(1, 20, "2026-11-20")], "10 in today's shares, after the 1-for-20 split of 2026-11-20"),
    ([(3, 2, "2026-10-01"), (2, 1, "2026-11-20")],
     "600 in today's shares, after the 3-for-2 split of 2026-10-01 and the 2-for-1 split of 2026-11-20"),
    ([(2, 1, "2026-07-01")], None),        # dated on the split's first session: already new shares
    ([(2, 1, None), ("x", 1, "2026-11-20"), (1, 1, "2026-11-20")], None),
])
def test_how_the_chat_words_a_split(splits, said):
    rows = [{"date": d, "numerator": n, "denominator": m} for n, m, d in splits]
    text = cot._holding_text(InsiderHoldingSchema(shares=200, as_of="2026-07-01"), rows)
    assert text == "Shares held directly: 200 shares as of 2026-07-01" + (f" ({said})" if said else "")


def test_a_balance_the_filings_leave_open_is_restated_in_both_readings():
    split = [{"date": "2026-11-20", "numerator": 10, "denominator": 1}]
    open_ = InsiderHoldingSchema(possible_shares=[100, 250], as_of="2026-07-01")
    assert "(1,000 or 2,500 in today's shares, after the 10-for-1 split" in cot._holding_text(open_, split)
    unknown = InsiderHoldingSchema(as_of="2026-07-01")
    assert "split" not in cot._holding_text(unknown, split)


def test_the_reports_people_are_counted_in_todays_shares():
    """Balances and 13D/13G filings from before the split, and none counted twice."""
    today = date(2026, 12, 31)
    roster = [dict(_r("Ann Lee", "officer: Chief Executive Officer", 1000), as_of="2026-05-01"),
              dict(_r("Bo Ray", "officer: Chief Financial Officer", 5000), as_of="2026-12-01")]
    filed = [_f("Cy Holt", 6_000_000, 6.0, "2026-08-14")]
    plain = dict(beneficial_owners=filed, shares_outstanding=1_000_000_000, today=today)
    km = C._build_key_management(roster, {"ceo": "Ann Lee"}, 10.0, splits=_SPLIT, **plain)
    people = {m["name"]: (m["ownership"], m["ownership_value"]) for m in km["officers"]}
    assert people["Ann Lee"] == ("10K", "$100K") and people["Bo Ray"] == ("5K", "$50K")
    holder = km["top_holders"][0]
    assert (holder["ownership"], holder["percent_ownership"]) == ("60.0M", 6.0)
    old = C._build_key_management(roster, {"ceo": "Ann Lee"}, 10.0, **plain)
    assert old["top_holders"] == [], "6M of 1B shares is no 6%: the holder was lost"


@pytest.mark.parametrize("own,build", [
    (_SPLIT, None),              # the report's own look-up
    ([], _SPLIT),                # what the Holders build it holds found: no filed price told the report
    (_SPLIT, _SPLIT),            # both: counted once
    (None, _SPLIT),              # the report's own look-up failed
    ([], []),
])
def test_the_report_hands_its_people_the_splits_and_the_whole_companys_count(own, build):
    """Through the report's own section builder. Class B of a company with two classes: 30,000 of
    its 2,157M shares, on a balance filed before the split."""
    out = _make_collected_data(ticker="BRK-B")
    out.quote = {**out.quote, "price": 500.0, "marketCap": 500.0 * 2.157e9}
    out.profile = {**out.profile, "ceo": "Ann Lee", "cik": "0000320193"}
    out.shares_float = {"freeFloat": 0.088, "outstandingShares": 1.396e9}
    out.insider_trades = [dict(
        _filed("Lee Ann", "2026-11-19", 3_000, 0, "Chief Executive Officer", "A-Award"),
        symbol="BRK-B", securityName="Class B Common Stock")]
    out.insider_split_rows = own
    if build is not None:
        out.holders_response = HoldersResponse(symbol="BRK-B", ownership_detail={
            "insider_holdings": insider_holdings_from_rows(out.insider_trades),
            "share_splits": build})
    C.TickerReportDataCollector()._build_sections(out)
    (ceo,) = out.key_management_partial["officers"]
    shares = 30_000 if own or build else 3_000
    assert (ceo["ownership"], ceo["percent_owned"]) == (
        f"{shares // 1000}K", pytest.approx(shares / 2.157e9 * 100, abs=1e-6))


def test_the_percent_of_a_two_class_company_is_of_the_whole_company():
    """The estate's 13.8% of Class A and B together is stated in Class B terms; the listed count
    leaves Class A out."""
    listed, company, estate = 1.396e9, 2.157e9, 2.717e8
    assert insider_percent_base(listed, company) == company
    for unknown in (None, 0, -1, float("nan"), "x", True):
        assert insider_percent_base(listed, unknown) == listed, "FMP's count stands in"
        assert insider_percent_base(unknown, company) == company
        assert insider_percent_base(unknown, unknown) == 0.0
    roster = [_r("Warren E. Buffett", "10 percent owner", estate)]
    km = C._build_key_management(roster, {}, 495.0, shares_outstanding=listed, symbol="BRK-B",
                                 company_shares=company, today=date(2026, 12, 31))
    assert km["officers"][0]["percent_owned"] == pytest.approx(12.596, abs=0.01)


# ── a float row that cannot be right says nothing about the insiders ───────────────────

_BERKSHIRE = {"freeFloat": 0.088, "floatShares": 1_230_000, "outstandingShares": 1_396_000_000,
              "date": "2026-12-30 02:00:00"}
_NUSCALE = {"freeFloat": 97.19, "floatShares": 130_148_378, "outstandingShares": 133_910_243,
            "date": "2026-12-30 02:00:00"}


@pytest.mark.parametrize("free,counted,problem", [
    (1.23e6, 1.40e9, ff.FLOAT_TOO_SMALL),              # BRK-B
    (486_229, 53_746_670, ff.FLOAT_TOO_SMALL),         # AKTS
    (46.8e6, 2.34e9, None),                            # 2%: a real closely held company
    (0.01 * 1e9, 1e9, None), (0.0099 * 1e9, 1e9, ff.FLOAT_TOO_SMALL),
    (None, 1e9, None),
])
def test_a_hundredth_of_the_company_is_the_least_float(free, counted, problem):
    assert ff.float_problem(free, counted) == problem
    assert "FLOAT_TOO_SMALL" in ff.__all__


class _Company(_FMP):
    def __init__(self, row, quote, summary, insiders=()):
        super().__init__(summary)
        self.row, self.quote, self.insiders = row, quote, list(insiders)

    async def get_insider_trades_since(self, since, **k): return self.insiders
    async def get_shares_float(self, t): return dict(self.row)
    async def get_stock_price_quote(self, t): return dict(self.quote)


@pytest.mark.asyncio
async def test_berkshires_insiders_are_unknown_and_its_institutions_stay():
    quote = {"price": 495.0, "marketCap": 495.0 * 2.157e9}
    estate = dict(_filed("Buffett Warren E", datetime.now(timezone.utc).date().isoformat(),
                         188_290, 0.0, "x"), typeOfOwner="10 percent owner",
                  securityName="Class A Common Stock")
    out = (await _wired(_Company(_BERKSHIRE, quote, {"ownershipPercent": 42.6}, [estate]))
           .get_holders("BRK-B"))
    assert [i.percent_ownership for i in out.shareholder_breakdown.top_10_owners.insiders] == [
        pytest.approx(188_290 * 1500 / 2.157e9 * 100, abs=0.001)], "of the whole company"
    b = out.shareholder_breakdown
    assert (b.insiders_unknown, b.insiders_percent) == (True, 0.0)
    assert (b.institutions_unknown, b.institutions_percent) == (False, 42.6)
    assert C._ownership_base(out)["outside_float_pct"] is None
    json.dumps(out.model_dump(), allow_nan=False)


def _breakdown(row, company, percent, held=0.0, holders=True, split_factor=1.0):
    return HoldersService._build_shareholder_breakdown(
        object.__new__(HoldersService), profile=row,
        inst_holders=[{"investorName": name, "ownership": share, "sharesNumber": share * 1.637e6}
                      for name, share in (("VAN ECK", 17.13), *((f"F{i}", 16.4) for i in range(5))) if holders],
        top_insiders=[], current_price=10.0, ticker="T", company_shares=company,
        inst_summary={"ownershipPercent": percent, "numberOf13Fshares": held}, split_factor=split_factor)


def test_insiders_are_unknown_beside_more_13f_shares_than_the_row_counts():
    for percent, held in ((170.0, 0.0), (0.0, 2.2e8)):
        out = _breakdown(_NUSCALE, 410_570_000, percent, held)
        assert (out.insiders_unknown, out.insiders_percent) == (True, 0.0)
    # Neither total fits and nobody can tell a split from new shares: a holder's percent of FMP's
    # count is no fact for the paid report. Otherwise it is a share of the company, and one.
    for factor, largest in ((None, None), (1.0, ["VAN ECK", 6.83])):
        out = _breakdown(_NUSCALE, 410_570_000, 170.0, split_factor=factor)
        assert out.institutions_unknown is (factor is None)
        holders = type("H", (), {"shareholder_breakdown": out})()
        assert C._ownership_base(holders) == {"outside_float_pct": None, "largest_13f": largest}


@pytest.mark.parametrize("row,company,percent", [
    ({"freeFloat": 66.35, "outstandingShares": 53_581_878}, 53_581_878, 130.0),   # Wolfspeed
    ({"freeFloat": 66.35, "outstandingShares": 53_581_878}, None, 130.0),         # not known
    ({"freeFloat": 90.0, "outstandingShares": 5e7}, 1e8, 60.0),   # half unlisted, nothing odd
])
def test_an_ordinary_insider_figure_stays(row, company, percent):
    out = _breakdown(row, company, percent)
    assert out.insiders_unknown is False
    assert out.insiders_percent == pytest.approx(100 - row["freeFloat"], abs=0.06)
    holders = type("H", (), {"shareholder_breakdown": out})()
    assert C._ownership_base(holders)["largest_13f"] == ["VAN ECK", 17.13]


def test_a_company_without_any_13f_total_keeps_its_insider_figure():
    """Half of the shares unlisted is no sign of an old count by itself."""
    out = _breakdown({"freeFloat": 90.0, "outstandingShares": 5e7}, 1e8, 0.0, holders=False)
    assert out.institutions_unknown is True
    assert (out.insiders_unknown, out.insiders_percent) == (False, 10.0)


def test_a_real_block_beside_filers_above_one_hundred_percent_stays():
    """Wolfspeed: its float row counts the whole company, so its 33.7% is a fact although the 13F
    total (Renesas on both sides) is unusable."""
    row = {"freeFloat": 66.35, "outstandingShares": 53_581_878}
    out = _breakdown(row, 53_581_878, 130.0, held=6.9e7, holders=False)
    assert out.institutions_unknown is True
    assert out.insiders_unknown is False and out.insiders_percent == pytest.approx(33.65, abs=0.06)


# ── Ask Cay AI ─────────────────────────────────────────────────────────────────────────

async def _ask(monkeypatch, detail, whole=False, **breakdown):
    async def no_short(sym):
        return {}

    async def no_flags(sym):
        return None

    monkeypatch.setattr(cot, "_load_short_interest", no_short)
    monkeypatch.setattr(cot, "_issuer_profile_flags", no_flags)
    resp = _resp(detail_extra=detail)
    if breakdown:
        resp = resp.model_copy(update={
            "shareholder_breakdown": resp.shareholder_breakdown.model_copy(update=breakdown)})
    _serve(monkeypatch, resp)
    said = await cot.fetch_ownership("CRWV")
    return said if whole else said["institutions"]


@pytest.mark.asyncio
@pytest.mark.parametrize("row,company", [(_BERKSHIRE, 2.157e9)])
async def test_the_chat_states_no_insider_percent_from_a_refused_float(monkeypatch, row, company):
    said = await _ask(monkeypatch, {
        "float_shares": row["floatShares"], "outstanding_shares": row["outstandingShares"],
        "free_float_percent": row["freeFloat"], "float_as_of": "2026-12-30",
        "company_shares": company}, insiders_percent=99.9, institutions_percent=42.6)
    assert "insiders_percent" not in said and "public_and_other_percent" not in said
    assert said["institutions_percent"] == 42.6


@pytest.mark.asyncio
@pytest.mark.parametrize("unknown,newer,insiders", [
    (True, None, None),                                    # NuScale: the count the tab refused
    (True, (_NUSCALE["outstandingShares"], 97.3), None),   # read again since, the same old count
    (True, (410_570_000, 95.0), 5.0),                      # a row that counts the whole company
    (False, None, 2.81),
])
async def test_the_chat_says_unknown_where_the_tab_does(monkeypatch, unknown, newer, insiders):
    """The short interest, the chat's own sign of an old count, is not always there in time: it
    said "insiders 2.8%" of 133.91 million shares beside a tab that says unknown."""
    if newer:
        ff.newest_float_row("CRWV", {"floatShares": 1.3e8, "outstandingShares": newer[0],
                                     "freeFloat": newer[1], "date": "2026-12-31 03:11:30"})
    said = await _ask(monkeypatch, {
        "float_shares": _NUSCALE["floatShares"], "outstanding_shares": _NUSCALE["outstandingShares"],
        "free_float_percent": _NUSCALE["freeFloat"], "float_as_of": "2026-12-30",
        "company_shares": 410_570_000}, insiders_unknown=unknown,
        insiders_percent=0.0 if unknown else 2.8, institutions_unknown=True, whole=True)
    assert said["institutions"].get("insiders_percent") == insiders
    assert said["float"].get("available", True) is (insiders is not None)


@pytest.mark.asyncio
async def test_the_chats_three_shares_still_add_up_after_a_newer_float(monkeypatch):
    stored = {"float_shares": 31_268_840, "outstanding_shares": 53_581_878,
              "free_float_percent": 58.36, "float_as_of": "2026-12-26"}
    split = dict(insiders_percent=41.6, institutions_percent=40.0, public_other_percent=18.4,
                 institutions_unknown=False)
    before = await _ask(monkeypatch, stored, **split)
    assert before["public_and_other_percent"] == 18.4, "the tab's own figure while nothing moved"
    ff.newest_float_row("CRWV", {"floatShares": 35_552_381, "outstandingShares": 53_581_878,
                                 "freeFloat": 66.35, "date": "2026-12-27 03:11:30"})
    after = await _ask(monkeypatch, stored, **split)
    assert (after["insiders_percent"], after["public_and_other_percent"]) == (33.65, 26.35)
    assert after["insiders_percent"] + 40.0 + after["public_and_other_percent"] == 100.0
