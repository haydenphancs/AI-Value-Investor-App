"""One short-interest percentage on every screen (whole-app check 2026-12-27, `free_float`).

Home said 97.3% of Wolfspeed's free shares were sold short, its own page 85.60%: both divided the
same FINRA count by FMP's float, each by a copy from another day. NuScale's page said 77.44% on a
float row that knew 134M of the company's 411M shares.

Pinned here: whoever reads first, Home, the stock page and Ask Cay AI divide by the newest row FMP
has sent; a failed, empty or zero float is never remembered; a percentage that cannot be right is
"N/A" on the page and no row on Home. The figures are the stored ones of 2026-12-27.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.schemas.holders import HoldersResponse, OwnershipDetailSchema
from app.services import chat_ownership_tool as cot
from app.services import free_float as ff
from app.services import home_dashboard_service as hds
from app.services.free_float import (
    FLOAT_ABOVE_COMPANY,
    OLD_SHARE_COUNT,
    company_count,
    float_problem,
    newest_float_row,
    remembered_float_row,
    short_percent_of_float,
)
from app.services.home_dashboard_service import HomeDashboardService
from app.services.stock_overview_service import StockOverviewService
from app.utils.share_classes import WHOLE_KEY, WHOLE_SHARES_KEY

DAY = 86_400

# Wolfspeed on two days: 30,433,963 shares short is 97.33% of the older float, 85.60% of the newer.
_WOLF_SHORT = 30_433_963
_WOLF_OLD = {"symbol": "WOLF", "date": "2026-12-26 03:11:30", "freeFloat": 58.36,
             "floatShares": 31_268_840, "outstandingShares": 53_581_878}
_WOLF_NEW = {"symbol": "WOLF", "date": "2026-12-27 03:11:30", "freeFloat": 66.35,
             "floatShares": 35_552_381, "outstandingShares": 53_581_878}
_WOLF_QUOTE = {"symbol": "WOLF", "name": "Wolfspeed", "price": 26.89, "marketCap": 1_440_816_699,
               "changesPercentage": 1.5}

_SMR_SHORT = 100_792_724
_SMR_ROW = {"symbol": "SMR", "date": "2026-12-27 03:11:30", "freeFloat": 97.19,
            "floatShares": 130_148_378, "outstandingShares": 133_910_243}
_SMR_QUOTE = {"symbol": "SMR", "name": "NuScale", "price": 3.03, "marketCap": 903_479_152,
              "changesPercentage": -2.0}


def _short(shares, **extra):
    return {"shares_short": shares, "short_ratio": 3.2, "short_change_3m": 4.0,
            "settlement_date": (datetime.now(timezone.utc) - timedelta(days=9)).date().isoformat(),
            **extra}


# ── one reading ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("order", [(_WOLF_OLD, _WOLF_NEW), (_WOLF_NEW, _WOLF_OLD)])
def test_the_newest_row_wins_whoever_reads_first(order):
    for row in order:
        newest_float_row("wolf ", row)
    for row in (_WOLF_OLD, _WOLF_NEW, None, {}):
        assert newest_float_row("WOLF", row)["floatShares"] == 35_552_381
    assert remembered_float_row("WOLF", DAY)["floatShares"] == 35_552_381


@pytest.mark.parametrize("row", [
    None, {}, [], "x", {"floatShares": 0}, {"floatShares": None}, {"floatShares": -5},
    {"floatShares": float("nan")}, {"floatShares": float("inf")}, {"floatShares": True},
    {"floatShares": "abc"}, {"freeFloat": 99.0, "outstandingShares": 5e6},
])
def test_a_row_without_a_float_is_never_remembered(row):
    assert newest_float_row("KWEB", row) == (row if isinstance(row, dict) else {})
    assert remembered_float_row("KWEB", DAY) is None
    # ...and does not push out the one that is.
    newest_float_row("KWEB", _WOLF_NEW)
    assert newest_float_row("KWEB", row) == _WOLF_NEW


def test_a_row_fmp_did_not_date_is_used_as_it_is():
    newest_float_row("AAA", _WOLF_NEW)
    undated = {"floatShares": 7e6}
    assert newest_float_row("AAA", undated) is undated
    assert remembered_float_row("AAA", DAY) == undated


@pytest.mark.parametrize("stamp", ["2099-01-01 00:00:00", "soon", "", 20261227, None, "0000-00-00",
                                   "0001-01-01T00:00:00+14:00"])
def test_an_impossible_date_never_outlives_a_real_one(stamp):
    newest_float_row("AAA", {**_WOLF_OLD, "date": stamp})
    assert newest_float_row("AAA", _WOLF_NEW) == _WOLF_NEW


def test_dates_are_compared_as_times_not_as_text():
    newest_float_row("AAA", {**_WOLF_OLD, "date": "2026-12-27T00:30:00+00:00"})
    later = {**_WOLF_NEW, "date": "2026-12-27 01:00:00"}  # as text, " " sorts before "T"
    assert newest_float_row("AAA", later) == later
    assert newest_float_row("AAA", {**_WOLF_OLD, "date": "2026-12-27"}) == later


def test_a_row_does_not_become_younger_by_being_shown(monkeypatch):
    """Home asks FMP again after a day. The page showing the same row must not put that off."""
    clock = [1_000_000.0]
    monkeypatch.setattr(ff.time, "time", lambda: clock[0])
    newest_float_row("WOLF", _WOLF_OLD)
    clock[0] += DAY - 60
    newest_float_row("WOLF", dict(_WOLF_OLD))
    assert remembered_float_row("WOLF", DAY) is not None
    clock[0] += 61
    assert remembered_float_row("WOLF", DAY) is None
    # A read that fails still has it for a second day, not for ever.
    assert newest_float_row("WOLF", {}) == _WOLF_OLD
    clock[0] += DAY
    assert newest_float_row("WOLF", {}) == {}


def test_the_memory_is_bounded(monkeypatch):
    monkeypatch.setattr(ff, "_MAX_ROWS", 3)
    for i in range(5):
        newest_float_row(f"T{i}", _WOLF_NEW)
    assert sorted(ff._rows) == ["T2", "T3", "T4"]


@pytest.mark.parametrize("symbol", [None, "", "  ", 5])
def test_without_a_ticker_nothing_is_kept(symbol):
    assert newest_float_row(symbol, _WOLF_NEW) == _WOLF_NEW and ff._rows == {}


# ── one rule ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("shares, row, quote, expected", [
    (_WOLF_SHORT, _WOLF_NEW, _WOLF_QUOTE, 85.6),                    # very high, and right
    (_SMR_SHORT, _SMR_ROW, _SMR_QUOTE, None),                       # 77.44% on an old row
    (4_313_744, {"floatShares": 486_229, "outstandingShares": 53_746_670},
     {"price": 16.45, "marketCap": 884_132_722}, None),              # Akoustis: 887.18%
    (32_948_477, {"floatShares": 2_247_838_675, "outstandingShares": 287_458_734},
     {"price": 10.75, "marketCap": 4_233_548_499}, None),            # X-energy: float > company
    (104_720_148, {"floatShares": 152_385_602, "outstandingShares": 317_878_185},
     {"price": 2.86, "marketCap": 909_131_609}, 68.72),              # Lucid: most held by one owner
    (6_452_234, {"floatShares": 306_650_918, "outstandingShares": 296_752_929},
     {"price": 941.74, "marketCap": 279_464_103_356}, 2.1),          # 3% over is a refresh apart
    (64_828_174, {"floatShares": 266_491_707, "outstandingShares": 299_789_000},
     {"price": 38.77, "marketCap": 15_830_280_200}, 24.33),          # a second class not listed
])
def test_the_real_figures(shares, row, quote, expected):
    assert short_percent_of_float(
        _short(shares), row["floatShares"], outstanding=row["outstandingShares"],
        company=company_count(quote)) == expected


@pytest.mark.parametrize("percent, counted, company, problem", [
    (40.0, 66e6, 100e6, OLD_SHARE_COUNT), (39.99, 66e6, 100e6, None),   # only beside a high one
    (77.0, 67e6, 100e6, None), (77.0, 66e6, None, None), (77.0, None, 100e6, None),
    (None, 10e6, 100e6, None), (77.0, float("nan"), 100e6, None),
])
def test_a_float_row_is_doubted_only_on_all_three_figures(percent, counted, company, problem):
    assert float_problem(5e6, counted, company=company, percent=percent) == problem


@pytest.mark.parametrize("free, counted, problem", [
    (111e6, 100e6, FLOAT_ABOVE_COMPANY), (109e6, 100e6, None), (111e6, None, None), (None, 100e6, None)])
def test_a_float_cannot_be_larger_than_its_company(free, counted, problem):
    assert float_problem(free, counted) == problem


def test_a_refused_figure_can_still_be_the_sources_own():
    si = _short(200e6, short_percent_of_float=45.0)
    assert short_percent_of_float(si, 40e6) == 45.0
    # ...but not one that is itself impossible, nor FMP's metrics: something WAS worked out.
    assert short_percent_of_float(_short(200e6, short_percent_of_float=435.86), 40e6) is None
    assert short_percent_of_float(_short(200e6), 40e6, [{"shortPercentFloat": 0.3}]) is None
    assert short_percent_of_float({}, None, [{"shortPercentFloat": 0.3}]) == pytest.approx(30.0)


def test_the_companys_count_is_every_class_of_a_repaired_row():
    assert company_count(_SMR_QUOTE) == pytest.approx(298_177_938, rel=1e-6)
    repaired = {**_SMR_QUOTE, "marketCap": 1_244_021_734, WHOLE_KEY: 903_479_152,
                WHOLE_SHARES_KEY: 410_568_229}
    assert company_count(repaired) == 410_568_229
    # A cap that is left out still has FMP's count as its least.
    unknown = {**_SMR_QUOTE, "marketCap": None, WHOLE_KEY: 903_479_152, WHOLE_SHARES_KEY: None}
    assert company_count(unknown) == pytest.approx(298_177_938, rel=1e-6)
    assert company_count({"price": 3.03}, _SMR_QUOTE) == pytest.approx(298_177_938, rel=1e-6)
    assert company_count({}, None, "x", {"price": 0, "marketCap": 5}) is None


# ── the screens ─────────────────────────────────────────────────────────────


class _Fmp:
    """FMP's float, by ticker; a list is one answer per read."""

    def __init__(self, floats):
        self.floats, self.reads = floats, []

    async def get_shares_float(self, ticker):
        self.reads.append(ticker)
        answer = self.floats[ticker]
        if isinstance(answer, BaseException):
            raise answer
        return answer


class _Prices:
    def __init__(self, quotes):
        self.quotes = {q["symbol"]: q for q in quotes}

    async def get_quotes_list(self, symbols):
        return [self.quotes[s] for s in symbols if s in self.quotes]

    async def get_quote(self, symbol):
        return self.quotes[symbol]


def _home(monkeypatch, shorts, floats, quotes):
    service = HomeDashboardService()
    service.fmp, service.price = _Fmp(floats), _Prices(quotes)

    async def _si(ticker):
        return shorts[ticker]

    async def _as_they_are(rows):
        return rows

    async def _no_sparks(lists):
        return None

    monkeypatch.setattr(hds, "get_short_interest", _si)
    monkeypatch.setattr(hds, "_load_short_universe", lambda: list(shorts))
    monkeypatch.setattr(service, "_without_split_since_settlement", _as_they_are)
    monkeypatch.setattr(service, "_attach_rank1_sparks", _no_sparks)
    return service


async def _home_rows(service):
    group = await service._build_shorts()
    return [(r.symbol, r.short_percent_of_float) for r in group.entries] if group else []


def _page(ticker, row, shares, quote, profile=None):
    """The Key Stats card of the whole overview answer, from a bundle that holds ``row``."""
    fund = {"profile": {"symbol": ticker, "currency": "USD", **(profile or {})},
            "shares_float": row, "short_interest": _short(shares)}
    service = StockOverviewService.__new__(StockOverviewService)
    answer = service._build_full_response(
        ticker, fund, {"quote": {"changesPercentage": 1.0, "change": 0.1, **quote},
                       "chart_data": []}, "3M", None, False)
    return {i.label: i.value for g in answer.key_statistics_groups for i in g.statistics}


@pytest.mark.asyncio
async def test_home_follows_the_pages_newer_float(monkeypatch):
    """Home read FMP yesterday; the page has read it since. (97.3% against 85.60%.)"""
    home = _home(monkeypatch, {"WOLF": _short(_WOLF_SHORT)}, {"WOLF": _WOLF_OLD}, [_WOLF_QUOTE])
    assert await _home_rows(home) == [("WOLF", 97.33)]
    assert _page("WOLF", _WOLF_NEW, _WOLF_SHORT, _WOLF_QUOTE)["Short % of Float"] == "85.60%"
    assert await _home_rows(home) == [("WOLF", 85.6)]
    assert home.fmp.reads == ["WOLF"], "remembered for a day, whoever read it"


@pytest.mark.asyncio
async def test_the_page_follows_homes_newer_float(monkeypatch):
    """The page's bundle is from yesterday; Home has read FMP since."""
    home = _home(monkeypatch, {"WOLF": _short(_WOLF_SHORT)}, {"WOLF": _WOLF_NEW}, [_WOLF_QUOTE])
    assert await _home_rows(home) == [("WOLF", 85.6)]
    page = _page("WOLF", _WOLF_OLD, _WOLF_SHORT, _WOLF_QUOTE)
    assert page["Short % of Float"] == "85.60%" and page["Free Float"] == "35.55M"


@pytest.mark.asyncio
async def test_a_figure_that_cannot_be_right_is_left_out_everywhere(monkeypatch):
    home = _home(monkeypatch, {"SMR": _short(_SMR_SHORT), "WOLF": _short(_WOLF_SHORT)},
                 {"SMR": _SMR_ROW, "WOLF": _WOLF_NEW}, [_SMR_QUOTE, _WOLF_QUOTE])
    assert await _home_rows(home) == [("WOLF", 85.6)], "the next stock moves up"
    page = _page("SMR", _SMR_ROW, _SMR_SHORT, _SMR_QUOTE)
    assert (page["Short % of Float"], page["Free Float"], page["Shares Outstanding"]) == (
        "N/A", "—", "—")
    # What does not rest on the float stays.
    assert page["Days to Cover"] == "3.20" and page["3M Short Change"] == "+4.00%"


def test_the_page_shows_the_shares_the_market_cap_was_put_right_with():
    quote = {**_SMR_QUOTE, "marketCap": 1_244_021_734, WHOLE_KEY: 903_479_152,
             WHOLE_SHARES_KEY: 410_568_229}
    page = _page("SMR", _SMR_ROW, _SMR_SHORT, quote)
    assert (page["Shares Outstanding"], page["Short % of Float"], page["Free Float"]) == (
        "410.57M", "N/A", "—")


def test_a_float_larger_than_the_company_is_not_shown():
    row = {"floatShares": 2_247_838_675, "outstandingShares": 287_458_734,
           "freeFloat": 781.9691697830837, "date": "2026-12-26 19:53:35"}
    page = _page("XE", row, 32_948_477, {"price": 10.75, "marketCap": 4_233_548_499})
    assert (page["Short % of Float"], page["Free Float"], page["Shares Outstanding"]) == (
        "N/A", "—", "287.46M")


def test_an_ordinary_stock_is_untouched():
    row = {"floatShares": 14_514_267_265, "outstandingShares": 14_532_200_000, "freeFloat": 99.88,
           "date": "2026-12-27 03:11:30"}
    page = _page("AAPL", row, 149_531_875, {"price": 345.67, "marketCap": 5_023_345_574_000})
    assert (page["Short % of Float"], page["Free Float"], page["Shares Outstanding"]) == (
        "1.03%", "14.51B", "14.53B")


@pytest.mark.asyncio
async def test_a_failed_float_read_drops_the_row_not_the_card(monkeypatch):
    home = _home(monkeypatch, {"AAA": _short(5e6), "WOLF": _short(_WOLF_SHORT)},
                 {"AAA": RuntimeError("FMP down"), "WOLF": _WOLF_NEW}, [_WOLF_QUOTE])
    assert await _home_rows(home) == [("WOLF", 85.6)]
    assert "AAA" not in ff._rows


# ── Ask Cay AI ──────────────────────────────────────────────────────────────


def _holders_answer(row, company):
    return HoldersResponse(symbol="WOLF", ownership_detail=OwnershipDetailSchema(
        float_shares=row["floatShares"], outstanding_shares=row["outstandingShares"],
        free_float_percent=row["freeFloat"], float_as_of=row["date"][:10], company_shares=company))


def test_the_chat_states_the_screens_reading():
    """The ownership build is kept for a day; the page has read a newer float since."""
    stored = _holders_answer(_WOLF_OLD, 53_581_878.0)
    newest_float_row("WOLF", _WOLF_NEW)
    answer = cot._with_newest_float("WOLF", stored, _short(_WOLF_SHORT))
    assert cot._short_block(_short(_WOLF_SHORT), "loaded", answer)["percent_of_float"] == 85.6
    block = cot._float_block(answer)
    assert block["free_float_percent"] == 66.35 and block["as_of"] == "2026-12-27"
    assert stored.ownership_detail.float_shares == 31_268_840, "the shared answer is not changed"


def test_the_chat_leaves_out_what_the_page_leaves_out():
    answer = cot._with_newest_float(
        "SMR", _holders_answer(_SMR_ROW, 298_177_938.0), _short(_SMR_SHORT))
    block = cot._short_block(_short(_SMR_SHORT), "loaded", answer)
    assert "percent_of_float" not in block and block["shares_short"] == "100.79 million shares"
    assert cot._float_block(answer)["available"] is False
    # The rule holds on the ownership answer as it was stored, too.
    stored = _holders_answer(_SMR_ROW, 298_177_938.0)
    assert "percent_of_float" not in cot._short_block(_short(_SMR_SHORT), "loaded", stored)


def test_an_ownership_answer_without_the_detail_is_passed_on():
    bare = HoldersResponse(symbol="WOLF")
    assert cot._with_newest_float("WOLF", bare, None) is bare


def test_the_ownership_build_keeps_the_companys_count():
    """`company_shares` is stamped beside the float figures by the build itself."""
    from app.services.holders_service import HoldersService

    detail = HoldersService.__new__(HoldersService)._ownership_detail(
        "SMR", [], ["Issuer CIK"], 2026, 3, float_row=_SMR_ROW, company_shares=298_177_938.0)
    assert (detail.company_shares, detail.outstanding_shares) == (298_177_938.0, 133_910_243)


@pytest.mark.asyncio
async def test_the_ownership_build_uses_the_newest_reading():
    """Through the real build: its own read is yesterday's row, the page has read today's."""
    from test_holders_institutional_plausibility import _FMP as OwnershipFmp, _wired

    class _Upstream(OwnershipFmp):
        async def get_shares_float(self, ticker):
            return dict(_WOLF_OLD)

        async def get_stock_price_quote(self, ticker):
            return dict(_WOLF_QUOTE)

    newest_float_row("WOLF", _WOLF_NEW)
    answer = await _wired(_Upstream(summary={"ownershipPercent": 61.0})).get_holders("WOLF")
    detail = answer.ownership_detail
    assert (detail.float_shares, detail.free_float_percent) == (35_552_381, 66.35)
    assert detail.company_shares == pytest.approx(53_581_878, rel=1e-6)
    assert answer.shareholder_breakdown.insiders_percent == pytest.approx(33.65, abs=0.06)


# ── GET /stocks/{ticker}: what the stock page shows while its overview is down ──


def _fallback(monkeypatch, profile, row, shares, whole=None, funds=()):
    from app.api.v1.endpoints import stocks

    async def answer(value):
        if isinstance(value, Exception):
            raise value
        return value

    class _RouteFmp:
        get_company_profile = staticmethod(lambda t: answer(dict(profile)))
        get_shares_float = staticmethod(lambda t: answer(row(t) if callable(row) else row))
        get_analyst_estimates = staticmethod(lambda t, **k: answer([]))
        get_institutional_ownership_summary = staticmethod(lambda t: answer(list(funds)))
        get_income_statement = staticmethod(lambda t, **k: answer([]))

    class _Plain:
        with_plain_change = staticmethod(lambda p: answer(p))

    class _Whole:
        quote_row = staticmethod(lambda p, t: {**p, **(whole or {})})

    monkeypatch.setattr(stocks, "get_fmp_client", lambda: _RouteFmp())
    monkeypatch.setattr(stocks, "get_short_interest", lambda t: answer(shares))
    monkeypatch.setattr(stocks, "get_price_service", lambda: _Plain())
    monkeypatch.setattr(stocks, "get_company_shares_service", lambda: _Whole())
    monkeypatch.setattr(stocks, "get_delisted", lambda *a, **k: answer(None))
    return stocks.get_stock_details(profile["symbol"])


@pytest.mark.asyncio
async def test_the_fallback_page_shows_the_figures_of_the_stock_page(monkeypatch, caplog):
    keys = ("float_shares", "percent_insiders", "short_percent_float")
    newest_float_row("WOLF", _WOLF_NEW)                    # another screen read the newer row
    shown = await _fallback(monkeypatch, _WOLF_QUOTE, _WOLF_OLD, _short(_WOLF_SHORT))
    assert [shown[k] for k in keys] == [35_552_381.0, 33.65, 85.6]
    # A failed read is answered with the row another screen has; a failed short read leaves only that out.
    shown = await _fallback(monkeypatch, _WOLF_QUOTE, RuntimeError("503"), RuntimeError("503"))
    assert [shown.get(k) for k in keys] == [35_552_381.0, 33.65, None]
    assert "stock-details-float" not in caplog.text
    # A row that knows a third of the company's shares shows none of the three, on FMP's own market
    # cap and on the one put right for the class it leaves out.
    for whole in (None, {"marketCap": 1_244_021_734, WHOLE_KEY: 903_479_152, WHOLE_SHARES_KEY: 410_568_229}):
        shown = await _fallback(monkeypatch, _SMR_QUOTE, _SMR_ROW, _short(_SMR_SHORT), whole)
        assert [k for k in keys if k in shown] == []
    assert "[stock-details-float] SMR: float row not used (old_share_count)" in caplog.text
    # The source's own percentage still counts where ours is refused.
    shown = await _fallback(monkeypatch, _SMR_QUOTE, _SMR_ROW, _short(_SMR_SHORT, short_percent_of_float=24.5))
    assert [shown.get(k) for k in keys] == [None, None, 24.5]


@pytest.mark.asyncio
async def test_only_the_repaired_count_can_show_that_the_float_row_is_old(monkeypatch):
    """FMP's own cap leaves the second class out: its count agrees with the old row."""
    row = {"symbol": "TWO", "date": "2026-12-27 03:11:30", "freeFloat": 90.0, "floatShares": 90e6,
           "outstandingShares": 100e6}
    profile = {"symbol": "TWO", "price": 10.0, "marketCap": 1_000_000_000}
    repaired = {"marketCap": 3_000_000_000, WHOLE_KEY: 1_000_000_000, WHOLE_SHARES_KEY: 300e6}
    shown = await _fallback(monkeypatch, profile, row, _short(45e6))
    assert shown["short_percent_float"] == 50.0 and shown["float_shares"] == 90e6
    shown = await _fallback(monkeypatch, profile, row, _short(45e6), repaired)
    assert "short_percent_float" not in shown and "float_shares" not in shown


def test_every_screen_asks_the_shared_rule():
    """A copy of the division somewhere else is how the two figures came apart."""
    from pathlib import Path

    services = Path(hds.__file__).parent
    assert hds.short_percent_of_float is short_percent_of_float
    from app.services import stock_overview_service as sos
    assert sos.short_percent_of_float is short_percent_of_float
    owners = [p.name for p in services.glob("*.py")
              if "def short_percent_of_float(" in p.read_text(encoding="utf-8")]
    assert owners == ["free_float.py"]


# ── the report ──────────────────────────────────────────────────────────────


def _report_short(shares, row, quote):
    from app.services.agents.ticker_report_data_collector import _build_hidden_market_signals

    return _build_hidden_market_signals(
        None, _short(shares), row.get("floatShares"), outstanding=row.get("outstandingShares"),
        company=company_count(quote))["short_interest"]


def test_the_report_prints_the_percentage_of_the_stock_page():
    assert _report_short(_WOLF_SHORT, _WOLF_NEW, _WOLF_QUOTE)["percent_of_float"] == 85.6


@pytest.mark.parametrize("row", [_SMR_ROW, {}, {"outstandingShares": 133_910_243},
                                 {"floatShares": 0, "outstandingShares": 133_910_243}])
def test_the_report_leaves_out_a_percentage_it_cannot_know(row):
    """Without a float it used to print the share of ALL the shares under the same name."""
    short = _report_short(_SMR_SHORT, row, _SMR_QUOTE)
    assert short["percent_of_float"] is None
    assert short["shares_short"] == _SMR_SHORT and short["days_to_cover"] == 3.2


@pytest.mark.asyncio
async def test_the_report_divides_by_the_newest_row_another_screen_read(monkeypatch):
    from app.services.agents import ticker_report_data_collector as C
    from tests.test_ticker_report_collector_math import _PeerFmp, _stub_pass_two

    coll, _ = _stub_pass_two(monkeypatch)
    coll.fmp = _PeerFmp()
    newest_float_row("WOLF", _WOLF_NEW)                      # Home, this morning
    out = C.CollectedTickerData(ticker="WOLF", persona_key="warren_buffett", profile={})
    out.shares_float = dict(_WOLF_OLD)                       # the report's own read, yesterday's row
    await coll._fetch_dependent(out)
    assert out.shares_float == _WOLF_NEW


def test_the_report_asks_with_the_companys_own_count():
    """The whole assembly takes a page of inputs, so its one call is read instead."""
    import ast
    import inspect

    from app.services.agents import ticker_report_data_collector as C

    call = next(n for n in ast.walk(ast.parse(inspect.getsource(C)))
                if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_build_hidden_market_signals")
    given = {k.arg: ast.unparse(k.value) for k in call.keywords}
    assert ast.unparse(call.args[2]) == "(out.shares_float or {}).get('floatShares')"
    assert given["outstanding"] == "(out.shares_float or {}).get('outstandingShares')"
    assert given["company"] == "company_count(out.profile, out.quote)"


def test_the_report_never_divides_by_all_the_shares():
    """No float, and a share count the company confirms: still no percentage."""
    row = {"outstandingShares": _WOLF_NEW["outstandingShares"]}
    assert company_count(_WOLF_QUOTE)
    assert _report_short(_WOLF_SHORT, row, _WOLF_QUOTE)["percent_of_float"] is None
