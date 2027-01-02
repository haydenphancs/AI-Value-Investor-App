"""Two foreign companies whose US shares were counted ten and nine times wrong (2027-01-01).

Lufax read $6.34B for $634M. Since October 23, 2026 one of its US shares stands for twenty ordinary shares and
no longer for two. FMP's count is still the one of before, and so is the one in the annual report: the two
agreed, and nothing was repaired.

TAL Education read "Free Float 51.11M" of its 608.5M US shares, and nine times the short interest there is:
FMP's row has both counts divided by three twice. Four small companies have the same fault once.

Lufax's page was held against FMP's real answers on January 2, 2027. They showed one fault more: the funds held
"68.8%" of it, for 6.9%.

Hermetic: FMP's rows and the companies' own counts as they were on the first day, and fakes.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.api.v1.endpoints import stocks
from app.services import _insider_common as common
from app.services import chat_ownership_tool as cot
from app.services import company_shares_service as css
from app.services import free_float as ff
from app.services import ownership_snapshot_service as oss
from app.services import signal_of_confidence_service as soc
from app.utils import depositary_shares as ads
from app.utils import share_classes as sc
from app.utils.market_hours import is_trading_day

import test_share_class_cap_wiring as wiring
import test_us_shares_of_foreign_companies_2027_01_01 as foreign
from _share_class_fakes import Clock, FakeActions, FakeTable, cover_html, recorded, settled_writes
from test_app_check_2026_12_28_short_interest import (
    _fallback, _home, _home_rows, _page as _key_stats, _short)
from test_chat_ownership_blocks import _serve
from test_large_owners_at_home_2027_01_01 import _Fmp
from test_ownership_of_todays_company_2026_12_31 import (  # noqa: F401 (the fixture is used by every test)
    _Adr, _day, _holders, _no_split_memory, _pat_everywhere, _with_the_real_looks)
from test_share_units_2027_01_01 import _built
from test_us_shares_of_foreign_companies_2027_01_01 import _nothing_remembered  # noqa: F401 (autouse)

DAY = 86_400
MEASURED = recorded("recorded_us_shares_2027_01_01")["companies"]

# ── TAL: both counts of the float row ───────────────────────────────────────

#: FMP's rows of January 1, 2027: the percentage free, the free shares, all shares, and how many times too few
#: both counts are.
ROWS = {
    "AMBR": (19.04653, 3_568_669, 18_736_585, 5.0),
    "GMTL": (41.8385, 3_260_189, 7_792_319, 5.0),
    "NBP": (83.75023681563556, 41_971_997, 50_115_675, 2.3),
    "NTZ": (None, 934_171, 2_202_922, 5.0),
    "TAL": (75.59025469842095, 51_109_234, 67_613_523, 9.0),
}
every_row = pytest.mark.parametrize("symbol", ROWS)


def _row(symbol, **fields):
    percent, free, count, _ = ROWS[symbol]
    return {"symbol": symbol, "date": "2027-01-01 05:16:25", "freeFloat": percent, "floatShares": free,
            "outstandingShares": count, **fields}


def _paper(symbol):
    """The US shares there are, by the company's annual report."""
    _, ordinary, ratio, *_ = MEASURED[symbol]
    return ordinary / ratio


@every_row
def test_both_counts_are_in_full(symbol):
    percent, free, count, times = ROWS[symbol]
    sent = _row(symbol)
    got = ff.newest_float_row(symbol.lower(), sent)
    assert got == {**sent, "floatShares": round(free * times), "outstandingShares": round(count * times)}
    # It is the count behind FMP's own market value, and the company's paper says the same.
    assert got["outstandingShares"] == pytest.approx(MEASURED[symbol][0], rel=1e-6)
    assert got["outstandingShares"] == pytest.approx(_paper(symbol), rel=0.1)
    assert sent == _row(symbol), "the caller's row is its own"
    # Home reads it from the memory, and a page's stored row comes back, also after a restart.
    assert ff.remembered_float_row(symbol, DAY) == got == ff.newest_float_row(symbol, dict(got))
    ff._rows.clear()
    assert ff.newest_float_row(symbol, dict(got)) == got


@every_row
@pytest.mark.parametrize("off", [1 / 1.25, 1.0, 1.25])
@pytest.mark.parametrize("fewer", [0.35, 0.45, 0.78, 1.0, 1.19])
@pytest.mark.parametrize("named", [True, False])
def test_a_row_fmp_has_put_right_is_left_alone(symbol, off, fewer, named):
    """Also when there are more shares by then, or fewer of them are free."""
    count = round(_paper(symbol) * off)
    free = round(count * (ROWS[symbol][0] or 42.4) / 100 * fewer)
    right = _row(symbol, outstandingShares=count, floatShares=free, freeFloat=100 * free / count if named else None)
    got = ff.newest_float_row(symbol, right)
    if symbol == "NBP" and fewer < 0.5:
        # NovaBridge's fault is a small one: as few are free by then, or FMP has put only the total right.
        assert got == {**right, "floatShares": None, "freeFloat": None}
    else:
        assert got is right


@every_row
@pytest.mark.parametrize("named", ["by FMP", "as before", "not"])
@pytest.mark.parametrize("half", ["neither", "the company", "the free shares"])
def test_where_fmp_has_put_only_one_of_the_two_right(symbol, named, half):
    """It works the percentage out of the two: TAL is 8.4% free then, or 680%. Natuzzi's row names none. The
    free shares are unknown: as few, or as many, can be free by then, and FMP right."""
    percent, free, count, times = ROWS[symbol]
    row = _row(symbol, **{"neither": {}, "the company": {"outstandingShares": round(count * times)},
                          "the free shares": {"floatShares": round(free * times)}}[half])
    row["freeFloat"] = {"by FMP": 100 * row["floatShares"] / row["outstandingShares"], "as before": percent,
                        "not": None}[named]
    got = ff.newest_float_row(symbol, row)
    assert got["outstandingShares"] == pytest.approx(count * times, abs=1)
    if half == "neither":
        assert (got["floatShares"], got["freeFloat"]) == (round(free * times), row["freeFloat"])
        assert type(got["floatShares"]) is int
    else:
        assert (got["floatShares"], got["freeFloat"]) == (None, None)
    assert ff.newest_float_row(symbol, dict(got)) == got


@pytest.mark.parametrize("symbol,total,free,right", [
    # Six tenths of TAL are free by then: as many times too few as the whole company, or right as they are.
    ("TAL", 67_613_523, 40_568_114, 365_113_026), ("TAL", 608_521_707, 365_113_026, 365_113_026),
    # A quarter is: unlike any day, and FMP knows it best.
    ("TAL", 608_521_707, 153_327_702, 153_327_702),
    # More than there are, in the row itself or in full.
    ("TAL", 67_613_523, 153_327_702, None), ("TAL", 608_521_707, 700_000_000, None),
    ("TAL", 67_613_523, 70_000_000, None),
    # A new parent holds all but 9% of TAL, and 87% of Amber are free by then: each is the share of today read
    # the other way, and the row would say the same had FMP put one of its two counts right.
    ("TAL", 608_521_707, 54_766_954, None), ("TAL", 67_613_523, 6_085_217, None),
    ("AMBR", 18_736_585, 16_300_829, None), ("AMBR", 93_682_925, 81_504_145, 81_504_145),
    # A twentieth of TAL is free, or a tenth of Amber, and FMP has put these right first: nine times as many, or
    # five, would be wrong.
    ("TAL", 67_613_523, 30_426_085, None), ("AMBR", 18_736_585, 9_368_292, None),
])
@pytest.mark.parametrize("named", [True, False])
def test_free_shares_unlike_those_of_then(caplog, symbol, total, free, right, named):
    """They have the fault of the whole company, or nobody knows them."""
    ff._say_unknown.cache_clear()
    got = ff.newest_float_row(symbol, _row(
        symbol, floatShares=free, outstandingShares=total, freeFloat=100 * free / total if named else None))
    assert (got["outstandingShares"], got["floatShares"]) == (pytest.approx(MEASURED[symbol][0], abs=20), right)
    assert got["freeFloat"] == (pytest.approx(100 * free / total) if right and named else None)
    assert ("[float-counts-unknown] " + symbol in caplog.text) == (right is None), "somebody has to look it up"


@pytest.mark.parametrize("count", [None, 0, "n/a", float("nan"), 30e6, 202_840_569, 1e9])
def test_a_total_that_fits_neither_leaves_no_count(caplog, count):
    """Divided by three once only, or after a split nobody has looked at: what the row counts is unknown."""
    ff._say_unknown.cache_clear()
    row = _row("TAL", outstandingShares=count)
    for _ in range(3):
        assert ff.newest_float_row("TAL", row) == {**row, "floatShares": None, "outstandingShares": None}
    assert caplog.text.count("[float-counts-unknown] TAL") == 1, "said once, not by every page"
    ff._rows.clear()
    row = _row("TAL", outstandingShares=None, floatShares=None)
    assert ff.newest_float_row("TAL", row) is row


def test_a_row_without_free_shares_still_has_the_company_in_full():
    row = _row("TAL", floatShares=None)
    assert ff.newest_float_row("TAL", row) == {**row, "outstandingShares": 608_521_707}


def test_the_list_holds_these_five_and_their_papers():
    assert {s: times for s, (times, *_) in ff._ROW_COUNTS_TOO_LOW.items()} == {s: r[3] for s, r in ROWS.items()}
    for symbol, (times, there, usual) in ff._ROW_COUNTS_TOO_LOW.items():
        percent, free, count, _ = ROWS[symbol]
        assert there == pytest.approx(_paper(symbol))
        assert usual == pytest.approx(percent or 100 * free / count, abs=0.06)
        assert times > 1.2 * ff._TOTAL_NEAR ** 2, "one total, one reading"
    assert not set(ff._ROW_COUNTS_TOO_LOW) & (set(ff._HOME_LISTING) | set(ff._FLOAT_UNITS)), "one row, one repair"
    row = {**_row("TAL"), "symbol": "EDU"}
    assert ff.newest_float_row("EDU", row) is row, "every other row is FMP's"


@pytest.mark.parametrize("symbol,percent,count", [
    ("NTZ", None, 2_202_922), ("MFG", 19.9972, 67_613_523), ("NTES", 99.9942, 67_613_523)])
def test_a_count_beyond_all_numbers_is_none(symbol, percent, count):
    """It stopped the whole page: no whole number is that large."""
    asyncio.run(ff.read_float_row(_Fmp("NTES"), "NTES"))
    got = ff.newest_float_row(symbol, {"symbol": symbol, "date": "2027-01-02", "freeFloat": percent,
                                       "floatShares": 1e308, "outstandingShares": count})
    assert got["floatShares"] is None and (percent is None or got["freeFloat"] > 50)


@pytest.mark.parametrize("symbol,now,times", [
    # One new US share for five old ones: the right total of then is the wrong one of today...
    ("AMBR", 18_736_585, 1.0), ("AMBR", 18_736_585, 5.0), ("TAL", 60_852_172, 1.0), ("TAL", 60_852_172, 9.0),
    ("NBP", 57_633_026, 1.0), ("NBP", 57_633_026, 2.3),
    # ...or half as many again were sold.
    ("NBP", 175_204_400, 1.0), ("NBP", 175_204_400, 2.3), ("AMBR", 140_524_385, 5.0),
])
@pytest.mark.parametrize("last,mine", [(1.0, None), (5.0, 1.0), (0.2, 1.0)], ids=["asked", "mine", "mine, other"])
def test_the_count_of_today_goes_before_the_one_in_the_report(monkeypatch, symbol, now, times, last, mine):
    """FMP's row is right by then, or has its fault still. The count is the one a page has asked for last, or
    goes before that one too: a caller's own, of this moment."""
    monkeypatch.setattr(css.CompanySharesService, "last_count", lambda self, sym: {symbol: now * last}.get(sym))
    percent, mine = ROWS[symbol][0], mine and now * mine
    sent = _row(symbol, outstandingShares=round(now / times), floatShares=round(now / times * percent / 100))
    got = ff.newest_float_row(symbol, sent, mine)
    assert got["outstandingShares"] == pytest.approx(now, rel=1e-6)
    assert got["floatShares"] == pytest.approx(now * percent / 100, rel=1e-5)
    assert ff.newest_float_row(symbol, dict(got), mine) == got


@every_row
@pytest.mark.parametrize("fewer", [0.8, 1.0, 1.25])
def test_a_count_of_today_that_is_as_many_times_too_high_proves_nothing(symbol, fewer):
    """FMP counts the ordinary shares behind its market value, say, and SEC cannot be read to see it. Its float
    row, put right by then, is as many times lower: it would have been multiplied."""
    percent, free, count, times = ROWS[symbol]
    wrong = _paper(symbol) * times * fewer
    right = _row(symbol, outstandingShares=round(count * times * fewer), floatShares=round(free * times * fewer))
    assert ff.newest_float_row(symbol, right, wrong) == {**right, "outstandingShares": None, "floatShares": None}
    # The same number in both, as after a split that everybody knows of: FMP's own row.
    both = _row(symbol, outstandingShares=round(wrong), floatShares=round(wrong * (percent or 42.4) / 100))
    assert ff.newest_float_row(symbol, both, wrong) is both


class _Split(foreign._Company):
    """Amber International after one new US share for five old ones: its report of 2025 knows nothing of it."""

    def paper(self):
        return {"pages": [cover_html([((None, ""), 471_376_257)], symbol="AMBR", dates=("Dec. 31, 2025",),
                                     security="American Depositary Shares, each representing five ordinary shares")],
                "form": "20-F"}


AMBER = _Split("AMBR", "0000000005", "SG", 2.40, 2.40 * 18_736_585, 18_736_585, 18_736_585, "2025-12-31",
               ("submissions", "page"), "split_since_cover", ("$44.97M", "18.74M", "3.57M"))
SPLIT = [("2025-12-30", 0.5, 2.5), ("2026-12-11", 0.46, 2.3), ("2026-12-14", 2.35, 2.35), ("2026-12-31", 2.4, 2.4)]


BEFORE = _Split("AMBR", "0000000005", "SG", 0.46, 0.46 * 93_682_923, 93_682_923, 93_682_923, "2025-12-31",
                ("submissions", "page"), "us_shares_agree", ("$43.09M", "93.68M", "17.84M"))


@pytest.mark.asyncio
@pytest.mark.parametrize("times", [1.0, 5.0])
@pytest.mark.parametrize("hours", [None, 20, 30])
async def test_the_stock_page_after_a_reverse_split(monkeypatch, times, hours):
    """A page asks for the company's count first. By its report alone, or by what FMP counted ``hours`` ago when
    somebody opened the page, the right row read 93.68M and 17.84M."""
    _, free, count, _ = ROWS["AMBR"]
    monkeypatch.setitem(foreign.FLOATS, "AMBR", _row(
        "AMBR", outstandingShares=round(count / times), floatShares=round(free / times)))
    clock = Clock(datetime(2027, 1, 1, 15, tzinfo=timezone.utc))
    service = foreign._service(monkeypatch, AMBER, actions=FakeActions(SPLIT), clock=clock)
    assert service.last_count("AMBR") is None, "nobody has asked yet"
    if hours:
        service.corporate_actions = FakeActions([("2025-12-30", 0.5, 0.5), ("2026-12-31", 0.46, 0.46)])
        await foreign._ask(service, BEFORE)
        assert service._records["AMBR"].reason == BEFORE.reason
        assert service.last_count("AMBR") == pytest.approx(BEFORE.shares)
        service.corporate_actions, clock.now = FakeActions(SPLIT), clock.now + timedelta(hours=hours)
    svc, *_ = foreign._page(monkeypatch, AMBER)
    shown = wiring._stats(await svc.get_overview("AMBR", "3M", "1day", False))
    assert (shown["Market Cap"], shown["Shares Outstanding"], shown["Free Float"]) == AMBER.printed
    assert service._records["AMBR"].reason == (BEFORE if hours == 20 else AMBER).reason, "asked once a day at most"
    assert service.last_count("ambr") == pytest.approx(AMBER.shares), "FMP's own, where it stands"


@pytest.mark.parametrize("times", [1.0, 5.0])
@pytest.mark.parametrize("last", [None, 93_682_923])
def test_a_route_that_asks_nobody_has_the_count_in_its_quote(monkeypatch, times, last):
    """The price poll, and what stands in for the page: the split was last night, and nobody has opened it since."""
    monkeypatch.setattr(css.CompanySharesService, "last_count", lambda self, sym: last)
    _, free, count, _ = ROWS["AMBR"]
    row = _row("AMBR", outstandingShares=round(count / times), floatShares=round(free / times))
    quote = {"symbol": "AMBR", "name": "AMBR", "price": 2.4, "changesPercentage": 1.0, "marketCap": 2.4 * count}
    shown = asyncio.run(_fallback(monkeypatch, quote, row, _short(round(free / 50))))
    assert (shown["float_shares"], shown["short_percent_float"]) == (pytest.approx(free, rel=1e-6), 2.0)
    older = {**quote, "price": 0.46, "marketCap": 0.46 * 93_682_923}
    # The profile's stands in for a quote without one.
    for known, profile in ((quote, quote), (quote, older), ({**quote, "marketCap": None}, quote)):
        ff._rows.clear()
        assert _poll(monkeypatch, known, row, profile)["shares_outstanding"] == pytest.approx(count, rel=1e-6)


@pytest.mark.asyncio
async def test_the_last_count_is_the_right_one(monkeypatch):
    service = foreign._service(monkeypatch, foreign.JINKO)
    await foreign._ask(service, foreign.JINKO)
    assert service.last_count("JKS") == pytest.approx(foreign.JINKO.shares), "the filing's, where FMP's is wrong"
    await foreign._ask(service, foreign.JINKO, 30e6 * foreign.JINKO.price)
    assert service.last_count("JKS") == pytest.approx(30e6), "neither of the two: FMP's own of now"
    await foreign._ask(service, foreign.JINKO)
    assert service.last_count("JKS") == pytest.approx(foreign.JINKO.shares)


@pytest.mark.asyncio
async def test_the_last_count_outlives_a_restart_but_not_for_ever(monkeypatch):
    table, clock = FakeTable(), Clock(datetime(2027, 1, 1, 15, tzinfo=timezone.utc))
    for company in (foreign.JINKO, AMBER):          # the filing's own, and one that is FMP's
        service = foreign._service(monkeypatch, company, table=table, clock=clock, actions=FakeActions(
            SPLIT if company is AMBER else [("2025-12-30", 6.0, 6.0), ("2026-12-31", 6.62, 6.62)]))
        await foreign._ask(service, company)
        await settled_writes(service)
    later = foreign._service(monkeypatch, AMBER, table=table, clock=clock)
    await later.load()
    assert [later.last_count(company.symbol) for company in (foreign.JINKO, AMBER)] == [
        pytest.approx(foreign.JINKO.shares), pytest.approx(AMBER.shares)]
    clock.now += css.USABLE_FOR + timedelta(hours=1)
    assert [later.last_count(company.symbol) for company in (foreign.JINKO, AMBER)] == [None, None]


@pytest.mark.asyncio
async def test_the_last_count_is_known_where_the_filing_cannot_be_read(monkeypatch):
    """A reverse split on a day without the SEC: the price poll, which has no count of its own, read five times
    as many shares as the page."""
    service = foreign._service(monkeypatch, AMBER, fail=foreign.SECUnavailableException("503"))
    rows = await foreign._ask(service, AMBER)
    assert not rows.settled and "AMBR" not in service._records
    assert service.last_count("AMBR") == pytest.approx(AMBER.shares)


class _Tal(_Adr):
    """TAL by FMP's answers: institutions hold 70% of it."""

    def __init__(self):
        super().__init__(price=9.62, count=MEASURED["TAL"][0], held=1_000_000)

    async def get_shares_float(self, t): return _row("TAL")


def _chat(monkeypatch, page):
    """(all shares, the free ones, the percentage) as the chat is told them."""
    async def nothing(sym): return None

    monkeypatch.setattr(cot, "_load_short_interest", nothing)
    monkeypatch.setattr(cot, "_issuer_profile_flags", nothing)
    _serve(monkeypatch, page)
    said = asyncio.run(cot.fetch_ownership("TAL"))["float"]
    return tuple(said.get(k) for k in ("shares_outstanding", "public_float", "free_float_percent"))


def test_the_ownership_page_and_the_chat_count_the_whole_company(monkeypatch):
    page = _built(monkeypatch, _Tal(), "TAL")
    card = page.shareholder_breakdown
    assert (card.insiders_percent, card.institutions_percent, card.insiders_unknown) == (24.4, 70.0, False)
    item = object.__new__(oss.OwnershipSnapshotService)._compute_from_holders(page)
    assert {m.name: m.value for m in item.metrics}["Insider Ownership"] == "24.4%"
    for _ in range(2):      # the second time after a restart: the page's stored answer is all there is
        assert _chat(monkeypatch, page) == (
            "608.52 million shares", "459.98 million shares", pytest.approx(75.59))
        ff._rows.clear()


async def _answer(value=None, *args, **kwargs): return value


def _poll(monkeypatch, quote, row, profile=None):
    """What the page asks for every 15 seconds."""
    symbol = quote["symbol"]
    with monkeypatch.context() as patched:
        patched.setattr(stocks, "get_fmp_client", lambda: SimpleNamespace(
            get_income_statement=lambda *a, **k: _answer([]), get_shares_float=lambda t: _answer(row),
            get_company_profile=lambda *a: _answer(profile or {"symbol": symbol, "currency": "USD"})))
        patched.setattr(stocks, "price_source", lambda: SimpleNamespace(get_quote=lambda t: _answer(dict(quote))))
        patched.setattr(stocks, "get_delisted", lambda *a, **k: _answer())
        patched.setattr(stocks, "get_stock_overview_service", lambda: SimpleNamespace(
            quote_valuation=lambda *a, **k: _answer({})))
        return asyncio.run(stocks.get_stock_quote(symbol))


WHOLE = ("459.98M", "608.52M", "2.00%"), (459_983_106, 2.0), [("TAL", 2.0)], 608_521_707, (
    "608.52 million shares", "459.98 million shares"), 75.59
HALF = ("—", "608.52M", "N/A"), (None, None), [], 608_521_707, ("608.52 million shares", None), None
UNKNOWN = ("—", "—", "N/A"), (None, None), [], None, (None, None), 75.59


@pytest.mark.parametrize("fields,said", [
    ({}, WHOLE), ({"outstandingShares": 608_521_722, "floatShares": 459_983_117}, WHOLE),
    ({"outstandingShares": 608_521_722}, HALF), ({"floatShares": 459_983_117}, HALF),
    ({"outstandingShares": 202_840_569}, UNKNOWN), ({"outstandingShares": None}, UNKNOWN),
], ids=["as sent", "put right", "total put right", "free put right", "by three once", "no total"])
def test_every_screen_says_the_same(monkeypatch, fields, said):
    """A fiftieth of TAL's free shares is sold short. It read 18.00% of 51.11M. The percentage that is free is
    right in the row, but for the day FMP puts only one of its two counts right."""
    page, fallback, on_home, polled, chatted, percent = said
    shorted, row = 9_199_662, _row("TAL", **fields)
    quote = {"symbol": "TAL", "name": "TAL", "price": 9.62, "changesPercentage": 1.0,
             "marketCap": 9.62 * MEASURED["TAL"][0]}
    shown = _key_stats("TAL", row, shorted, quote)
    assert (shown["Free Float"], shown["Shares Outstanding"], shown["Short % of Float"]) == page
    ff._rows.clear()
    stands_in = asyncio.run(_fallback(monkeypatch, quote, row, _short(shorted)))
    assert (stands_in.get("float_shares"), stands_in.get("short_percent_float")) == pytest.approx(fallback, rel=1e-6)
    assert stands_in.get("percent_insiders") == (percent and pytest.approx(100 - percent, abs=0.001))
    ff._rows.clear()
    home = _home(monkeypatch, {"TAL": _short(shorted)}, {"TAL": row}, [quote])
    assert asyncio.run(_home_rows(home)) == on_home
    ff._rows.clear()

    assert _poll(monkeypatch, quote, row).get("shares_outstanding") == pytest.approx(polled, rel=1e-6)
    ff._rows.clear()
    monkeypatch.setattr(_Tal, "get_shares_float", lambda self, t: _answer(row))
    assert _chat(monkeypatch, _built(monkeypatch, _Tal(), "TAL")) == (*chatted, percent and pytest.approx(percent))


def test_a_symbol_in_small_letters_is_the_same_company():
    for symbol in ("tal", " TAL "):
        assert ff.counts_in_full(symbol, _row("TAL"))["outstandingShares"] == ROWS["TAL"][2] * 9


@pytest.mark.parametrize("symbol,row", [
    ("MFG", {"freeFloat": 19.9972, "floatShares": 2.4e9, "outstandingShares": 12.1e9}),       # its float is in other
    ("SMFG", {"freeFloat": 99.95, "floatShares": 3.87e9, "outstandingShares": 7.58e9}),       # shares; it has too many
    ("NTES", {"freeFloat": 99.99, "floatShares": 6.3e8, "outstandingShares": 6.3e8}),         # a large owner is left out
    ("LUV", {"freeFloat": 97.0, "floatShares": 4.6e8, "outstandingShares": 4.7e8})])
def test_the_price_poll_of_every_other_company_is_as_it_was(monkeypatch, symbol, row):
    """It reads one number of the row it has asked for, every 15 seconds: nothing else is put right there, and
    nothing another screen has read stands in."""
    asyncio.run(ff.read_float_row(_Fmp("NTES"), "NTES"))
    service = foreign._service(monkeypatch, foreign.SUMITOMO)
    asyncio.run(foreign._ask(service, foreign.SUMITOMO))
    newer = {"symbol": symbol, "date": "2027-01-03", "freeFloat": 50.0, "floatShares": 1e6, "outstandingShares": 2e6}
    ff.newest_float_row(symbol, newer)
    known = dict(ff._rows)
    quote = {"symbol": symbol, "price": 7.0, "marketCap": None}
    sent = {"symbol": symbol, "date": "2027-01-02", **row}
    assert _poll(monkeypatch, quote, sent)["shares_outstanding"] == row["outstandingShares"]
    assert ff._rows == known, "and it keeps nothing for the others"


# ── Lufax: the ratio has changed since the report ───────────────────────────

ORDINARY = 1_733_377_784
OLD_COUNT, TODAY = 866_688_892, ORDINARY / 20
TITLE = "American depositary shares (each representing {} ordinary shares, par value US$0.00001 per share)"


def _cover(stands_for="two", ordinary=ORDINARY, day="Dec. 31, 2025"):
    title = TITLE.format(stands_for) if stands_for else "Ordinary shares, par value US$0.00001 per share"
    return cover_html([((None, ""), ordinary)], symbol="LU", security=title, dates=(day,))


class _Lufax(foreign._Company):
    def paper(self):
        return {"pages": [_cover()], "form": "20-F"}


LUFAX = _Lufax("LU", "0001816007", "CN", 7.32, 6_344_162_689, ORDINARY / 20, 866_688_892, "2025-12-31",
               ("submissions", "page"), "ads_ratio_changed", ("$634.42M", "86.67M", "22.67M"))
NEW_YEAR, MAY = (datetime(2027, *day, 15, tzinfo=timezone.utc) for day in ((1, 1), (5, 3)))
SETTLED = [("2026-10-29", 7.1, 7.1), ("2026-12-31", 7.32, 7.32), ("2027-04-30", 7.3, 7.3)]


def _next_report(stands_for="twenty", year=2026):
    """The next annual report is out, in May."""
    return {"pages": [_cover(stands_for, 1_733_377_798, f"Dec. 31, {year}")],
            "clock": Clock(MAY.replace(year=year + 1))}


def _service(monkeypatch, *, pages=None, **kwargs):
    if pages is not None:
        monkeypatch.setattr(_Lufax, "paper", lambda self: {"pages": pages, "form": "20-F"})
    return foreign._service(monkeypatch, LUFAX, **kwargs)


@pytest.mark.asyncio
async def test_lufax_is_worth_a_tenth(monkeypatch):
    table = FakeTable()
    service, sent = _service(monkeypatch, table=table), LUFAX.row()
    rows = await foreign._ask(service, LUFAX, stated=False)
    assert rows.settled and rows.profile["marketCap"] == rows.profile["mktCap"] == pytest.approx(634_416_268, abs=1e3)
    assert service._records["LU"].reason == "ads_ratio_changed"
    assert tuple(service._client.kinds()) == LUFAX.reads and service._fmp.asked == [], "FMP is asked for no count"
    # The prices are read from the day somebody looked the change up: it is no split that nobody knows of.
    (_, since, until), = service.corporate_actions.asked
    assert "2026-12-15" < since < "2027-01-01" == until
    # Every list knows it now, and a restart loses nothing.
    assert service.quote_row(sent)["marketCap"] == pytest.approx(LUFAX.right)
    await settled_writes(service)
    later = _service(monkeypatch, table=table)
    await later.load()
    assert later.peek("LU") == service.peek("LU") and later.peek("LU").us_shares
    assert later.quote_row(sent)["marketCap"] == pytest.approx(LUFAX.right) and later._client.calls == []


@pytest.mark.asyncio
async def test_what_was_said_before_the_change_was_known_is_asked_again(monkeypatch):
    old = foreign._stored("us_shares_agree", 866_688_892, 866_688_892, 4, symbol="LU", classes=None)
    service = _service(monkeypatch, table=FakeTable([old]))
    await service.load()
    assert (await foreign._ask(service, LUFAX)).profile["marketCap"] == pytest.approx(LUFAX.right)


@pytest.mark.asyncio
@pytest.mark.parametrize("history", [
    # FMP has restated the prices of before...
    [("2025-12-30", 0.7, 7.0), ("2026-10-22", 0.72, 7.2), ("2026-10-23", 7.3, 7.3), *SETTLED],
    # ...or never did, and the price went up tenfold in a day...
    [("2025-12-30", 0.7, 0.7), ("2026-10-22", 0.72, 0.72), ("2026-10-23", 7.3, 7.3), *SETTLED],
    # ...or wrote it down weeks late.
    [("2026-10-22", 0.72, 7.2), ("2026-10-30", 7.2, 72.0), ("2026-11-20", 7.2, 72.0), ("2026-12-31", 7.32, 7.32)],
])
async def test_the_change_itself_is_no_split_nobody_knows_of(monkeypatch, history):
    service = _service(monkeypatch, actions=FakeActions(history))
    assert (await foreign._ask(service, LUFAX)).profile["marketCap"] == pytest.approx(LUFAX.right)


@pytest.mark.asyncio
@pytest.mark.parametrize("paper", [{}, _next_report("two"), _next_report("a number of"), _next_report()])
@pytest.mark.parametrize("history,reason", [
    ([("2026-12-31", 7.3, 73.0), ("2027-02-12", 7.3, 73.0), ("2027-02-16", 73.0, 73.0), ("2027-04-30", 73.2, 73.2)],
     "split_since_cover"),
    # FMP does not restate the prices, and the change is back to two.
    ([("2026-12-31", 7.3, 7.3), ("2027-02-12", 7.3, 7.3), ("2027-02-16", 0.73, 0.73), ("2027-04-30", 0.7, 0.7)],
     "split_since_cover"),
    ([("2027-01-04", 7.3, 7.3), ("2027-04-30", 7.32, 7.32)], "no_price_history"),
    ([], "no_price_history"),
])
async def test_a_second_change_is_one(monkeypatch, history, reason, paper):
    """Also where the report of before it says twenty."""
    service = _service(monkeypatch, actions=FakeActions(history), **{"clock": Clock(MAY), **paper})
    sent = LUFAX.row()
    rows = await service.company_rows("LU", profile=sent)
    assert rows.settled and rows.profile is sent and service._records["LU"].reason == reason


@pytest.mark.asyncio
@pytest.mark.parametrize("stands_for,reason", [
    ("twenty", "ads_ratio_changed"), ("two", "split_since_cover"), ("a number of", "split_since_cover")])
async def test_what_happened_before_a_report_that_says_twenty_is_in_it(monkeypatch, stands_for, reason):
    """A day of +85% in 2027, and the report of that year."""
    jump = [("2026-12-31", 7.3, 7.3), ("2027-09-23", 7.3, 7.3), ("2027-09-24", 13.5, 13.5), ("2027-12-30", 13.4, 13.4),
            ("2028-04-28", 13.4, 13.4)]
    service = _service(monkeypatch, actions=FakeActions(jump), **_next_report(stands_for, 2027))
    await foreign._ask(service, LUFAX)
    assert service._records["LU"].reason == reason


@pytest.mark.asyncio
async def test_without_the_price_history_the_page_is_not_kept(monkeypatch):
    service, sent = _service(monkeypatch, actions=FakeActions(None)), LUFAX.row()
    rows = await service.company_rows("LU", profile=sent)
    assert rows.profile is sent and not rows.settled and service.peek("LU") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("paper", [
    {}, _next_report(), _next_report("two"), _next_report("a number of"), _next_report(None)],
    ids=["today", "twenty", "two again", "no number", "no US share"])
@pytest.mark.parametrize("counted,right,total", [
    (866_688_892, TODAY, TODAY), (660e6, TODAY, TODAY), (1_140e6, TODAY, TODAY),    # FMP counts as before...
    (1_733_377_784, TODAY, TODAY), (4_333_444, TODAY, TODAY),   # ...or ordinary shares, or divides by twenty twice,
    (43_334_444, TODAY, TODAY),                                 # or by two and by twenty, as for what the funds hold,
    (86_668_889, 86_668_889, 86_668_889), (95e6, 95e6, 95e6), (80e6, 80e6, 80e6),   # or is right: it can know of a
    (110e6, 110e6, TODAY), (66e6, 66e6, TODAY),                 # sale first, or its price is not the cap's
    (600e6, None, None), (1_240e6, None, None), (433e6, None, None), (8_666_889, None, None),   # no count of any day
])
async def test_the_change_is_written_down_for_good(monkeypatch, paper, counted, right, total):
    """It does no harm once FMP counts right, and still helps when the next report is out, whatever that prints.
    And what FMP sends beside a right count can still be of before: the company keeps its verdict. FMP's price and
    its market value can be of two moments, so that a count off by less than a third is taken for the one it is
    near to. One near to none stands, as everywhere."""
    table, clock = FakeTable(), Clock(paper["clock"].now if "clock" in paper else NEW_YEAR)
    paper = {**paper, "clock": clock, "table": table}
    service, sent = _service(monkeypatch, actions=FakeActions(SETTLED), **paper), LUFAX.row(counted * 7.32)
    rows = await service.company_rows("LU", profile=sent)
    assert rows.settled and rows.profile["marketCap"] == pytest.approx((right or counted) * 7.32, rel=1e-6)
    whole = service.peek("LU")
    if right is None:
        assert rows.profile is sent and whole is None
        return
    assert (rows.profile is sent) == (right == counted)
    assert (whole.total, whole.changed, whole.us_shares, whole.eps_off) == (
        pytest.approx(total, rel=1e-6), (2.0, 20.0), True, True)
    assert service._records["LU"].reason == "ads_ratio_changed"
    assert whole.stands_for(counted) and whole.stands_for(right) and not whole.stands_for(433e6)
    # Nothing is asked again for FMP's other count, this day or after a restart.
    await settled_writes(service)
    later = _service(monkeypatch, actions=FakeActions(SETTLED), **paper)
    await later.load()
    assert later.peek("LU") == whole
    for known in (service, later):
        reads = len(known._client.calls)
        for other, worth in ((OLD_COUNT, whole.total), (ORDINARY, whole.total), (whole.total, whole.total),
                             (TODAY * 1.05, TODAY * 1.05), (counted, right if right == counted else whole.total)):
            again = await known.company_rows("LU", profile=LUFAX.row(other * 7.32))
            assert again.settled and again.profile["marketCap"] == pytest.approx(worth * 7.32, rel=1e-6)
        assert len(known._client.calls) == reads


fmps_own = [OLD_COUNT, ORDINARY, TODAY, TODAY / 2, TODAY / 20]


@pytest.mark.asyncio
@pytest.mark.parametrize("first", fmps_own)
@pytest.mark.parametrize("then", fmps_own)
async def test_another_count_of_fmps_is_looked_into_once(monkeypatch, first, then):
    """A day later at the earliest. Mostly that is the correction. (Of one kind a count can differ by some percent.)"""
    clock, actions = Clock(NEW_YEAR), FakeActions(SETTLED)
    service = _service(monkeypatch, clock=clock, actions=actions)
    await service.company_rows("LU", profile=LUFAX.row(first * 7.32))
    look, looks = len(service._client.calls), 1
    for hours, count in ((20, then), (8, then), (20, first), (8, then), (24 * 20, then * 0.97)):
        clock.now += timedelta(hours=hours)
        looks += (hours, count) == (8, then) and looks == 1 and first != then
        for _ in range(2):
            rows = await service.company_rows("LU", profile=LUFAX.row(count * 7.32))
            assert rows.settled and rows.profile["marketCap"] == pytest.approx(LUFAX.right, rel=0.031)
        assert (len(service._client.calls), len(actions.asked)) == (look * looks, looks), (hours, count)


@pytest.mark.asyncio
@pytest.mark.parametrize("by", [2, 20, 0.1, 0.05], ids=["one for two", "one for twenty", "ten for one", "twenty for one"])
@pytest.mark.parametrize("first", [TODAY, OLD_COUNT], ids=["FMP was right", "FMP counted as before"])
async def test_one_more_change_is_seen_once_fmp_counts_by_it(monkeypatch, first, by):
    """Its count is right then, and another of the five. Taken for a slip it was $1.27B for $634M, for a month."""
    if (first, by) == (OLD_COUNT, 0.1):
        return                            # back to two: FMP's count does not move, so the next look is a month later
    clock = Clock(NEW_YEAR)
    service = _service(monkeypatch, clock=clock, actions=FakeActions(SETTLED))
    await service.company_rows("LU", profile=LUFAX.row(first * 7.32))
    clock.now, price = clock.now + timedelta(days=5), 7.32 * by
    service.corporate_actions = FakeActions([("2026-10-29", price, 7.32), ("2026-12-31", price, 7.32), (
        "2027-01-04", price, price), ("2027-04-30", price, price)])
    sent = {**LUFAX.row(TODAY * 7.32), "price": price}
    rows = await service.company_rows("LU", profile=sent)
    assert rows.settled and rows.profile is sent and service.peek("LU") is None
    assert service._records["LU"].reason == "split_since_cover"


@pytest.mark.asyncio
async def test_a_stored_answer_outlives_no_entry(monkeypatch):
    """Somebody takes Lufax out again, and the rows stored with it are still there."""
    table = FakeTable()
    for company in (LUFAX, foreign.JINKO):
        service = foreign._service(monkeypatch, company, table=table)
        await foreign._ask(service, company)
        await settled_writes(service)
    monkeypatch.delitem(ads.RATIO_CHANGES, "LU")
    later, sent = _service(monkeypatch, table=table), LUFAX.row()
    await later.load()
    assert later.peek("LU") is None and later.peek("JKS") is not None, "the others stay"
    rows = await foreign._ask(later, LUFAX)
    assert rows.settled and rows.profile["marketCap"] == sent["marketCap"]
    assert later._records["LU"].reason == "us_shares_agree"


@pytest.mark.asyncio
async def test_a_third_number_is_another_change(monkeypatch):
    service, sent = _service(monkeypatch, actions=FakeActions(SETTLED), **_next_report("five")), LUFAX.row()
    rows = await service.company_rows("LU", profile=sent)
    assert rows.profile is sent and service._records["LU"].reason not in ads.US_SHARE_REPAIRS


LU = ads.RATIO_CHANGES["LU"]


@pytest.mark.parametrize("symbol,printed,day,ratio,looked_up", [
    ("LU", 2.0, date(2025, 12, 31), 20.0, LU.looked_up), ("lu", None, date(2026, 12, 31), 20.0, LU.looked_up),
    ("LU", 2.0, date(2027, 12, 31), 20.0, LU.looked_up), ("LU", 20.0, None, 20.0, LU.looked_up),
    ("LU", 20.0, date(2026, 12, 31), 20.0, LU.looked_up), ("LU", 20.0, date(2027, 12, 31), 20.0, date(2027, 12, 31)),
    ("LU", 5.0, date(2026, 4, 1), 5.0, None), ("BABA", 8.0, date(2026, 3, 31), 8.0, None),
    ("BABA", None, None, None, None), ("LUV", 2.0, date(2025, 12, 31), 2.0, None),
])
def test_the_ratio_of_today(symbol, printed, day, ratio, looked_up):
    change = LU._replace(looked_up=looked_up) if looked_up else None
    assert ads.ratio_of_today(symbol, printed, day) == (ratio, change)


def test_every_change_is_one():
    """...and the insiders are counted in the ratio of today: filed prices can still tell the one of before."""
    for symbol, change in ads.RATIO_CHANGES.items():
        # FMP's figures of before and since, and those in ordinary shares, are told apart by their size alone.
        assert change.since / change.before >= 4 and (change.before == 1 or change.before >= 2), symbol
        # What the funds hold is counted by that day: one the US share was first traded on for what it stands for now.
        assert is_trading_day(change.day) and change.day < change.looked_up, symbol
        assert common._ADS_KNOWN[symbol] == (change.since, change.looked_up.isoformat()), symbol


# ── Lufax: the years before, on the payout card ─────────────────────────────

ENDS = ("2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30", "2026-12-31")
CHANGED = "2026-10-23"
TWICE = ("2025-03-31", "2025-09-30", "2026-09-30")          # the quarters FMP had divided by twenty once more
#: FMP's closes: never restated, or restated from the day on that it has for the change.
CLOSES = {"as traded": None, "restated": CHANGED, "months early": "2026-08-12", "at a quarter's end": "2026-10-01",
          "early": "2026-10-19", "late": "2026-10-26", "very late": "2026-12-15", "not yet": "2027-02-01"}
restated_from = pytest.mark.parametrize("split", CLOSES.values(), ids=CLOSES)
TRADED = {day: 0.732 if day < CHANGED else 7.32
          for day in ((date(2025, 2, 1) + timedelta(days=n)).isoformat() for n in range(700))}


def _closes(split):
    return {day: close * 10 if day < (split or "") else close for day, close in TRADED.items()}


async def _payout(monkeypatch, *, closes, caps, stated, now=OLD_COUNT, symbol="LU", apart=1.0,
                  rests_on="the count of before", earned=None, newest=(), income=-1e7):
    """(the card, what was stored): eight quarters that each bought back a two hundredth of the company. Its price
    never moved: $0.732, and $7.32 since one US share stands for ten times as many. ``apart``: FMP's market value
    of now is of another moment than its price. The statements are in yuan, as Lufax's are, and FMP's market value
    in them, which gives the card its exchange rate, can rest on any count too (`RESTS_ON`). ``earned``: what a
    quarter's earnings per share are, of its count; else the statements have none. ``newest``: what the newest
    quarter has for its count."""
    from test_soc_deepcheck import _FMP, _CorporateActions, _served, _wire

    past = {"as struck": {day: price * OLD_COUNT for day, price in TRADED.items()},
            "restated": dict.fromkeys(TRADED, 7.32 * OLD_COUNT), "right": dict.fromkeys(TRADED, LUFAX.right),
            "divided twice": dict.fromkeys(TRADED, 7.32 * TODAY / 20),
            "ordinary shares": dict.fromkeys(TRADED, 7.32 * ORDINARY)}[caps]
    ends = [{"date": d, "reportedCurrency": "CNY", "period": f"Q{int(d[5:7]) // 3}"} for d in ENDS]
    bought = LUFAX.right * RESTS_ON[rests_on][2] / 200
    in_yuan = _rows(rests_on, OLD_COUNT)[1]["marketCap"] / 10.0 * 7.32 * apart
    counts = stated if isinstance(stated, dict) else dict.fromkeys(ENDS, stated)
    fmp = _FMP(
        cashflow=[{**end, "commonStockRepurchased": -bought, "netCommonStockIssuance": -bought,
                   "freeCashFlow": 2e7} for end in ends],
        income=[{**end, "weightedAverageShsOut": counts[end["date"]], "weightedAverageShsOutDil": counts[end["date"]],
                 "netIncome": income, **({"eps": earned(income / counts[end["date"]])} if earned else {}),
                 **(dict(newest) if end == ends[-1] else {})} for end in ends],
        profile=[{**LUFAX.row(now * 7.32 * apart), "symbol": symbol}], ratios=[],
        quote={"symbol": symbol, "marketCap": now * 7.32 * apart, "price": 7.32},
        hist=[{"symbol": symbol, "date": day, "marketCap": cap} for day, cap in past.items()])

    async def prices(*a, **k):
        if closes is None:
            raise RuntimeError("503")
        return [{"date": day, "close": close} for day, close in closes.items()]

    async def nothing_to_correct(*a, **k): return {}, False

    async def trailing(*a, **k): return [{"marketCap": in_yuan}]

    fmp.get_historical_prices, fmp.get_key_metrics_ttm = prices, trailing
    svc = _wire(fmp, _CorporateActions())
    monkeypatch.setattr(svc, "_verify_buybacks", nothing_to_correct)
    return await _served(svc, symbol, monkeypatch)


@pytest.mark.asyncio
@restated_from
@pytest.mark.parametrize("caps", ["as struck", "restated", "right", "divided twice", "ordinary shares"])
@pytest.mark.parametrize("now", [OLD_COUNT, TODAY], ids=["FMP counts as before", "FMP is right"])
async def test_the_payout_card_of_lufax(monkeypatch, split, caps, now):
    """It buys back 2% of its value a year. When FMP was asked (2027-01-02) the closes were restated, and three of the
    eight quarters divided twice. Its market values of past days were not asked for: they can rest on any of the
    counts seen, and FMP never corrects one. At the next change all of it can be another way."""
    _service(monkeypatch)
    for stated in (OLD_COUNT, TODAY, ORDINARY, {end: OLD_COUNT if end < CHANGED else TODAY for end in ENDS},
                   {end: TODAY / 20 if end in TWICE else TODAY for end in ENDS},
                   {end: TODAY / 2 if end in TWICE else TODAY for end in ENDS},
                   {end: ORDINARY if end < "2026-01" else OLD_COUNT for end in ENDS}):
        card, stored = await _payout(monkeypatch, closes=_closes(split), caps=caps, stated=stated, now=now)
        assert [round(point.buyback_yield, 2) for point in card.data_points] == [2.0] * 8
        assert round(card.summary.buyback_yield, 2) == 2.0
        assert {point.shares_outstanding for point in card.data_points} == {86.67}, "the US shares of today"
        assert card.summary.share_count_change == 0
        assert stored and not card.degraded


@pytest.mark.asyncio
@pytest.mark.parametrize("earned", [None, lambda eps: eps, lambda eps: round(eps / 20, 2) * 20],
                         ids=["no EPS", "to the last digit", "the cents of an ordinary share, times twenty"])
async def test_a_quarter_is_judged_beside_others_of_its_kind(monkeypatch, earned):
    """A count its neighbours are far from is a slip of FMP's and has no dot, unless the earnings per share beside it
    agree to 2%. Lufax's did, for three quarters divided twice and the right one between two. They are so rounded that
    the next may not."""
    _service(monkeypatch)
    shares = dict.fromkeys(ENDS, TODAY)
    for more in (1.0, 1.25):                 # ...and a real one: its own earnings say so, if not rounded by 2.6%
        shares["2025-09-30"] = TODAY * more
        card, stored = await _payout(
            monkeypatch, closes=_closes(CHANGED), caps="right", earned=earned,
            stated={end: count / 20 if end in TWICE else count for end, count in shares.items()})
        known = more == 1.0 or (earned is not None and earned(-0.1) == -0.1)
        assert [point.shares_outstanding for point in card.data_points] == [
            round(count / 1e6, 2) if known or count == TODAY else None for count in shares.values()], more
        assert stored and not card.degraded and card.summary.share_count_change == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("unit", [1, 2, 20, 40, 400], ids=[
    "ordinary shares", "US shares of before", "US shares of today", "divided by both", "divided twice"])
@pytest.mark.parametrize("now", [OLD_COUNT, TODAY], ids=["FMP counts as before", "FMP is right"])
async def test_the_shares_lufax_sold_are_no_change_of_its_ratio(monkeypatch, unit, now):
    """It had 1,146M ordinary shares until July 2024, and half as many again since."""
    _service(monkeypatch)
    stated = {end: (1_146_319_171 if end < "2025-07" else ORDINARY) / unit for end in ENDS}
    card, _ = await _payout(monkeypatch, closes=_closes(None), caps="as struck", stated=stated, now=now)
    assert [point.shares_outstanding for point in card.data_points] == [57.32] * 2 + [86.67] * 6
    assert card.summary.share_count_change == pytest.approx(51.2, abs=0.05)


@pytest.mark.asyncio
@pytest.mark.parametrize("unit", [1, 2, 20, 40, 400], ids=[
    "ordinary shares", "US shares of before", "US shares of today", "divided by both", "divided twice"])
@pytest.mark.parametrize("now", [78.3e6, TODAY, 93e6, 95e6])
async def test_the_quarters_are_put_right_together(monkeypatch, now, unit):
    """FMP's own count can be a tenth off the last report's. Held against that one, some of eight quarters "divided by
    both" were half of what they should be and some were not: +106.55% for +3.27%."""
    _service(monkeypatch)
    shares = dict(zip(ENDS, (83.92e6, 86.67e6, 86.77e6, 85.09e6, 86.72e6, 85.11e6, 83.56e6, TODAY)))
    card, _ = await _payout(monkeypatch, closes=_closes(CHANGED), caps="right", now=now, earned=lambda eps: eps,
                            stated={end: count * 20 / unit for end, count in shares.items()})
    assert [point.shares_outstanding for point in card.data_points] == [
        round(count / 1e6, 2) for count in shares.values()]
    assert card.summary.share_count_change == pytest.approx(3.27, abs=0.01)


@pytest.mark.asyncio
@pytest.mark.parametrize("apart", [0.75, 0.94, 1.05, 1.3])
@pytest.mark.parametrize("now", [OLD_COUNT, TODAY, ORDINARY], ids=["FMP counts as before", "right", "ordinary"])
@pytest.mark.parametrize("split", [None, CHANGED], ids=["as traded", "restated"])
async def test_a_price_of_another_moment_than_the_market_value(monkeypatch, apart, now, split):
    """The two were seen 5% apart. The value over the shares was taken for today's price then: $73, so that every
    past one counted ten times as much, and a card of 0.2% a year was kept for a day. The card's exchange rate
    is a market value over a price, so it can be as far off as the two are."""
    _service(monkeypatch)
    card, stored = await _payout(
        monkeypatch, closes=_closes(split), caps="as struck", stated=OLD_COUNT, now=now, apart=apart)
    assert [point.buyback_yield for point in card.data_points] == pytest.approx([2.0] * 8, rel=0.07) and stored
    assert {point.shares_outstanding for point in card.data_points} == {86.67}


@pytest.mark.asyncio
@pytest.mark.parametrize("now", [OLD_COUNT, TODAY], ids=["FMP counts as before", "FMP is right"])
@pytest.mark.parametrize("split", [None, CHANGED], ids=["as traded", "restated"])
async def test_whatever_fmps_market_value_in_yuan_counts(monkeypatch, split, now):
    """Over the one in dollars it is the card's exchange rate. That is 0.67, 67 or 133 yuan to the dollar where the
    two count different shares."""
    _service(monkeypatch)
    for rests_on in RESTS_ON:
        card, stored = await _payout(
            monkeypatch, closes=_closes(split), caps="as struck", stated=OLD_COUNT, now=now, rests_on=rests_on)
        assert [round(point.buyback_yield, 2) for point in card.data_points] == [2.0] * 8, rests_on
        assert stored and not card.degraded, rests_on


@pytest.mark.asyncio
@pytest.mark.parametrize("caps", ["as struck", "restated", "right"])
async def test_a_past_value_nobody_can_judge_gives_way_to_todays(monkeypatch, caps):
    """FMP's closes begin after the change: whether an older market value is ten times too high, nobody can tell."""
    _service(monkeypatch)
    card, stored = await _payout(monkeypatch, caps=caps, stated=TODAY, closes={
        day: close for day, close in TRADED.items() if day > "2026-11-15"})
    assert [round(point.buyback_yield, 2) for point in card.data_points] == [2.0] * 8 and stored


@pytest.mark.asyncio
@pytest.mark.parametrize("symbol,kept", [("LU", False), ("BABA", True)])
async def test_without_the_closes_the_payout_card_of_lufax_is_not_kept(monkeypatch, symbol, kept):
    """Which of its old market values are ten times too high, only they tell."""
    _service(monkeypatch)
    card, stored = await _payout(
        monkeypatch, closes=None, caps="right", stated=TODAY, now=TODAY, symbol=symbol)
    assert (bool(stored), card.degraded or []) == ((True, []) if kept else (False, ["market_cap"]))


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [{"weightedAverageShsOut": None}, {"weightedAverageShsOut": 0}],
                         ids=["none", "0, as FMP sent at CD"])
@pytest.mark.parametrize("unit", [1, 2, 20, 40, 400], ids=[
    "ordinary shares", "US shares of before", "US shares of today", "divided by both", "divided twice"])
@pytest.mark.parametrize("newest", [1, 2, 20, 40, 400])
async def test_a_newest_quarter_without_a_count_has_the_one_it_earned_by(monkeypatch, newest, unit, count):
    """The card works it out of the earnings per share, where that is near the quarter before. The two can be per
    another share: -35.38 yuan per US share of today, and -1.77 or -3.54 per one of the others."""
    _service(monkeypatch)
    card, _ = await _payout(
        monkeypatch, closes=_closes(CHANGED), caps="right", income=-3.066e9, earned=lambda eps: round(eps, 2),
        stated={end: ORDINARY / (newest if end == ENDS[-1] else unit) for end in ENDS}, newest=count)
    assert [point.shares_outstanding for point in card.data_points] == pytest.approx([86.67] * 8, rel=0.005)
    assert [point.shares_estimated for point in card.data_points] == [None] * 7 + [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("stated", [TODAY, {end: TODAY / 20 if end in TWICE else TODAY for end in ENDS}, OLD_COUNT],
                         ids=["right", "three divided twice", "as before"])
@pytest.mark.parametrize("why,now,kept", [
    ("SEC cannot be read", OLD_COUNT, False), ("FMP's own count is near none of the five", 131e6, True)])
async def test_without_a_verdict_the_payout_card_has_no_share_count(monkeypatch, why, now, kept, stated):
    """Which of the five a quarter has, only its size beside the company's tells. From a right one to one divided twice
    the card said 94.84% fewer shares, and 4.33M for the newest."""
    said = []
    monkeypatch.setattr(soc, "history_on_ratio_of_today", lambda *a: said.append(a) or a[1:3])
    _service(monkeypatch, **({} if kept else {"fail": foreign.SECUnavailableException("503")}))
    card, stored = await _payout(
        monkeypatch, closes=_closes(CHANGED), caps="right", stated=stated, now=now, earned=lambda eps: eps)
    assert {point.shares_outstanding for point in card.data_points} == {None}, why
    assert not card.summary.share_count_change_known and card.summary.share_count_change == 0
    assert (bool(stored), said) == (kept, [])


@pytest.mark.asyncio
async def test_without_a_verdict_a_years_dividend_stands(monkeypatch):
    """FMP had it per US share of today. The reports of those years say what a US share stood for then: by them nobody
    could tell, and the card would lose a figure that is right."""
    service = _service(monkeypatch)

    async def told(*a, **k): return [{date(2026, 9, 30): 1.0}, {date(2024, 12, 31): None}], True

    monkeypatch.setattr(service, "share_factors", told)
    quarter = {"date": "2026-09-30", "weightedAverageShsOut": TODAY, "eps": -35.38}
    years = [{"date": "2024-12-31", "fiscalYear": "2024", "dividendPerShare": 177.38}]
    card = soc.SignalOfConfidenceService.__new__(soc.SignalOfConfidenceService)
    assert await card._on_us_shares("LU", [quarter], years, [], ({},), None) == (
        [{**quarter, "weightedAverageShsOut": None, "eps": None, soc._COUNT_AS_SENT: TODAY}], years, True)


def _whole(listed=OLD_COUNT, total=TODAY, changed=(2.0, 20.0)):
    return sc.WholeCount(listed, (sc.CountedClass(total, False),), us_shares=True, eps_off=True, changed=changed)


@pytest.mark.parametrize("count,unit", [
    (TODAY, 1.0), (TODAY * 1.3, 1.0), (TODAY / 1.3, 1.0), (TODAY * 1.4, None), (TODAY / 1.4, None),
    (OLD_COUNT, 10.0), (OLD_COUNT * 1.3, 10.0), (OLD_COUNT / 1.3, 10.0), (OLD_COUNT * 1.4, None), (OLD_COUNT / 1.4, None),
    (ORDINARY, 20.0), (ORDINARY * 1.3, 20.0), (ORDINARY / 1.3, 20.0), (ORDINARY * 1.4, None),
    (TODAY / 2, 1 / 2), (TODAY / 2 * 1.14, 1 / 2), (TODAY / 2 / 1.3, 1 / 2), (TODAY / 2 / 1.4, None),
    (57_315_959, None), (55_207_750, None),                 # as many as it had before 2024, and the fewest ever
    (TODAY / 20, 1 / 20), (TODAY / 10, None), (None, None), (0, None), (-TODAY, None), ("many", None)])
def test_what_a_count_of_lufax_counts(count, unit):
    """As so many times today's US shares. Its price and its market value can be of two moments."""
    for listed in (OLD_COUNT, TODAY):
        whole = _whole(listed)
        assert whole.unit(count) == unit and whole.stands_for(count) == (unit is not None)
        assert whole.already_in(count) == (unit == 1.0) and whole.describes(count) == (unit not in (None, 1.0))
    assert _whole(changed=None).unit(count) is None, "of every other company nobody asks"


@restated_from
@pytest.mark.parametrize("moved", [1.0, 1.5, 0.65])
def test_every_close_is_on_the_ratio_of_today(split, moved):
    """Whatever day FMP has for the change, and whatever the market did on that day."""
    sent = {day: close * (moved if day >= CHANGED else 1.0) for day, close in _closes(split).items()}
    right = {day: 7.32 * (moved if day >= CHANGED else 1.0) for day in TRADED}
    assert ads.history_on_ratio_of_today(_whole(), sent, {}, 7.32 * moved)[0] == pytest.approx(right)
    if split != CLOSES["not yet"]:      # without a price, the newest close is taken to be of today
        assert ads.history_on_ratio_of_today(_whole(), sent, {}, None)[0] == pytest.approx(right)


def test_an_earlier_change_is_not_this_one():
    """In December 2023 four US shares of Lufax became one: whatever FMP made of that, it stays."""
    then = {(date(2023, 11, 1) + timedelta(days=n)).isoformat(): 0.183 if n < 44 else 0.732 for n in range(300)}
    got, _ = ads.history_on_ratio_of_today(_whole(), {**then, **_closes(None)}, {}, 7.32)
    assert got == pytest.approx({**{day: close * 10 for day, close in then.items()}, **dict.fromkeys(TRADED, 7.32)})


@pytest.mark.parametrize("wrong", [0.01, 0.1, 0.33, 3.0, 10.0, 100.0])
def test_one_wrong_close_is_wrong_on_its_day_alone(wrong):
    for day in ("2026-11-20", max(TRADED), min(TRADED)):
        got, _ = ads.history_on_ratio_of_today(_whole(), {**_closes(None), day: TRADED[day] * wrong}, {}, 7.32)
        assert {d: close for d, close in got.items() if d != day} == pytest.approx(
            {d: 7.32 for d in TRADED if d != day})


@restated_from
@pytest.mark.parametrize("off", [0.1, 1.0, 10.0, 20.0])
def test_every_past_value_counts_the_us_shares_of_today(split, off):
    """Ten or twenty times too high, or too low, on any of its days. What the company itself was worth stays."""
    for shares in (1.0, 0.66, 1.4):
        value = {day: LUFAX.right * shares for day in TRADED}
        sent = {day: cap * (off if i % 3 else 1.0) for i, (day, cap) in enumerate(value.items())}
        if off == 20.0:             # between ten and a hundred times: the price was half of what it is
            value = {day: cap * (2.0 if i % 3 else 1.0) for i, (day, cap) in enumerate(value.items())}
        got = ads.history_on_ratio_of_today(_whole(), _closes(split), {**sent, "2024-01-31": 1e9}, 7.32)[1]
        assert got == pytest.approx(value), "and a day without a close has none"


def test_the_history_of_every_other_company_is_as_it_came():
    closes, caps = {"2026-10-22": 0.7, "2026-10-23": 7.0}, {"2026-10-22": 7e9, "2026-10-23": 7e9}
    for whole in (None, _whole(changed=None)):
        got = ads.history_on_ratio_of_today(whole, closes, caps, 7.0)
        assert got[0] is closes and got[1] is caps
    assert ads.history_on_ratio_of_today(_whole(), {}, caps, 7.0) == ({}, {})
    assert ads.history_on_ratio_of_today(_whole(), {}, {}, None) == ({}, {})


five_kinds = pytest.mark.parametrize("divided", [1, 2, 20, 40, 400], ids=[
    "ordinary shares", "US shares of before", "US shares of today", "divided by both", "divided twice"])


@five_kinds
@pytest.mark.parametrize("off", [0.9, 0.95, 1.0, 1.05, 1.1])
def test_a_statements_count_in_lufaxs_us_shares_of_today(off, divided):
    """Any since 2020. 1,104M ordinary shares were the fewest, and in 2024 it sold half as many again. The company's
    count is FMP's own where that is within a tenth of the last report's."""
    whole = _whole(total=TODAY * off)
    for ordinary in (1_104_155_000, 1_146_319_171, 1_562_153_560, 1_678_440_000, ORDINARY):
        own = whole.own_count(ordinary / divided)
        assert own == pytest.approx(ordinary / 20, rel=1e-6) and whole.own_count(own) == own, ordinary


def test_a_count_of_more_shares_than_today_stands():
    assert [_whole().own_count(TODAY * more) for more in (1.3, 2.5)] == [TODAY * 1.3, TODAY * 2.5]


# ── Lufax: the multiples beside its market value ────────────────────────────


#: What FMP's two trailing rows rest on: the listing in Hong Kong, which knows nothing of US shares, or a count of
#: them. And yuan for a US dollar: about 6.67, when the table was written. A value from Hong Kong can be in the
#: dollars of there, beside sales in yuan (FMP's row of Alibaba was).
RESTS_ON = {"Hong Kong": (True, OLD_COUNT, 6.67, 1.0), "Hong Kong, an old rate": (True, OLD_COUNT, 6.67 * 1.07, 1.0),
            "Hong Kong dollars": (True, OLD_COUNT, 6.67, 7.84 / 6.67),
            "the count of before": (False, OLD_COUNT, 6.67, 1.0), "the count of today": (False, TODAY, 6.67, 1.0),
            "the count of today, an old rate": (False, TODAY, 6.67 / 1.07, 1.0),
            "the ordinary shares": (False, ORDINARY, 6.67, 1.0)}
RIGHT = {"priceToSalesRatioTTM": 4, "priceToFreeCashFlowRatioTTM": 20, "priceToBookRatioTTM": 2.5,
         "priceToOperatingCashFlowRatioTTM": 15, "enterpriseValueMultipleTTM": 9.6}


def _rows(rests_on, stated, **kwargs):
    home, count, rate, above = RESTS_ON[rests_on]
    return _with_sales(*foreign._made_rows(count, TODAY, stated, rate=rate, home=home, above=above, **kwargs))


def _with_sales(ratios, metrics):
    """...and the one figure more that a real row has: what the company is worth with its debt, over its sales."""
    return ratios, {**metrics, "evToSalesTTM": (
        metrics["enterpriseValueTTM"] * ratios["priceToSalesRatioTTM"] / metrics["marketCap"])}


async def _multiples(service, ratios, metrics, counted, money="CNY"):
    _, now, then, settled = await service.company_rows(
        "LU", profile=LUFAX.row(counted * 10.0, price=10.0), ratios=ratios, key_metrics=metrics,
        reported=money and [{"reportedCurrency": money}])
    # A P/E stays with the earnings per share beside it.
    assert settled and now["priceToEarningsRatioTTM"] == ratios["priceToEarningsRatioTTM"]
    return {name: now[name] for name in RIGHT}, then and then.get("marketCap")


@pytest.mark.asyncio
@pytest.mark.parametrize("rests_on", RESTS_ON)
@pytest.mark.parametrize("stated", [OLD_COUNT, TODAY, ORDINARY], ids=["old US shares", "new ones", "ordinary"])
@pytest.mark.parametrize("counted", [OLD_COUNT, TODAY, ORDINARY], ids=["FMP as before", "FMP right", "FMP ordinary"])
async def test_lufaxs_multiples_are_the_companys(monkeypatch, rests_on, stated, counted):
    """When FMP was asked (2027-01-02) it had them from the listing in Hong Kong, in the dollars of there. They need not
    stay so: it does not put all of its figures right on one day. The value in the row tells: today's, or ten or
    twenty times that."""
    table, rows = FakeTable(), _rows(rests_on, stated)
    for restarted in (False, True):
        service = _service(monkeypatch, table=table)
        await service.load()
        assert (service.peek("LU") is not None) is restarted
        shown, cap = await _multiples(service, *rows, counted)
        await settled_writes(service)
        assert shown == pytest.approx(RIGHT)
        assert cap == pytest.approx(TODAY * 10.0 * RESTS_ON[rests_on][2])


@pytest.mark.asyncio
@pytest.mark.parametrize("rests_on", ["Hong Kong", "the count of before", "the count of today"])
@pytest.mark.parametrize("counted", [OLD_COUNT, TODAY], ids=["FMP as before", "FMP right"])
@pytest.mark.parametrize("unread", ["statements", "currency", "key metrics", "market value", "one cap", "no count"])
async def test_a_multiple_nobody_can_judge_is_left_out(monkeypatch, rests_on, counted, unread):
    """Dividing by ten would make a right one wrong, and leaving it alone can show ten times too much."""
    (ratios, metrics), money = _rows(rests_on, OLD_COUNT), {"statements": None, "currency": "TRY"}.get(unread, "CNY")
    if unread == "key metrics":
        metrics = None
    elif unread == "market value":
        del metrics["marketCap"]
    elif unread == "one cap":       # FMP has put one of its two rows right
        other = "the count of today" if rests_on == "the count of before" else "the count of before"
        metrics = _rows(other, OLD_COUNT)[1]
    elif unread == "no count":      # two and a half times the company, or forty
        ratios, metrics = _with_sales(*foreign._made_rows(
            TODAY * (2.5 if counted == TODAY else 40), TODAY, OLD_COUNT, rate=6.67, home=False))
    shown, cap = await _multiples(_service(monkeypatch), ratios, metrics, counted, money)
    assert shown == dict.fromkeys(RIGHT) and cap is None


#: What a row of FMP's can be without. It sends 0 for a figure it does not have.
LACKS = {"nothing": {}, "cash": {"priceToFreeCashFlowRatioTTM": 0}, "the yield": {"freeCashFlowYieldTTM": None},
         "sales": {"priceToSalesRatioTTM": 0}, "the value with debt": {"enterpriseValueTTM": 0},
         "its multiple": {"evToSalesTTM": None}, "cash and sales": {
             "priceToFreeCashFlowRatioTTM": 0, "priceToSalesRatioTTM": 0}}


@pytest.mark.asyncio
@pytest.mark.parametrize("year", ["profit", "loss", "more cash than debt"])
@pytest.mark.parametrize("lacks", LACKS)
@pytest.mark.parametrize("first", ["both", "ratios", "key metrics"])
@pytest.mark.parametrize("before", ["the count of before", "the ordinary shares"])
async def test_fmp_puts_one_of_its_two_rows_right_first(monkeypatch, before, first, lacks, year):
    """The price over the free cash flow is 0 at a bank. With nothing else to tell, a right row was divided by ten
    along with the one of before."""
    old, new = (_rows(on, OLD_COUNT, year="loss" if year == "loss" else "profit") for on in (before, "the count of today"))
    ratios, metrics = (dict(new[0] if first != "key metrics" else old[0]), dict(new[1] if first != "ratios" else old[1]))
    if year == "more cash than debt":
        for key in ("enterpriseValueTTM", "evToSalesTTM"):
            metrics[key] *= -1
    for row in (ratios, metrics):
        row.update({key: value for key, value in LACKS[lacks].items() if key in row})
    shown, cap = await _multiples(_service(monkeypatch), ratios, metrics, OLD_COUNT)
    if first != "both" or lacks == "cash and sales":
        assert shown == dict.fromkeys(RIGHT) and cap is None, "two values, or nobody can tell"
        return
    assert cap == pytest.approx(TODAY * 10.0 * 6.67)
    assert {name: abs(shown[name]) for name in shown if ratios[name] and "enterprise" not in name} == pytest.approx(
        {name: right for name, right in RIGHT.items() if ratios[name] and "enterprise" not in name})


@pytest.mark.asyncio
async def test_two_figures_that_contradict_each_other_tell_nothing(monkeypatch):
    """FMP writes the one and has not yet written the other, or the one is of a year with a loss."""
    (ratios, metrics), (older, _) = (_rows(f"the count of {day}", OLD_COUNT) for day in ("today", "before"))
    for name in ("priceToSalesRatioTTM", "priceToFreeCashFlowRatioTTM"):
        for other in (older[name], -ratios[name]):
            shown, cap = await _multiples(_service(monkeypatch), {**ratios, name: other}, metrics, OLD_COUNT)
            assert shown == dict.fromkeys(RIGHT) and cap is None


@pytest.mark.asyncio
async def test_without_the_ratios_nothing_in_them_can_be_wrong(monkeypatch):
    """Their read failed: the other row tells of itself."""
    for ratios in (None, {}):
        rows = await _service(monkeypatch).company_rows(
            "LU", profile=LUFAX.row(OLD_COUNT * 10.0, price=10.0), ratios=ratios,
            key_metrics=_rows("the count of before", OLD_COUNT)[1], reported=[{"reportedCurrency": "CNY"}])
        assert not rows.ratios and rows.key_metrics["marketCap"] == pytest.approx(TODAY * 10.0 * 6.67)


@pytest.mark.parametrize("unknown", [
    {"rate": None}, {"right": None}, {"key_metrics": None}, {"key_metrics": {}}, {"whole": _whole(changed=None)}],
    ids=["rate", "right cap", "row", "its cap", "change"])
def test_what_the_rows_rest_on_is_measured_or_unknown(unknown):
    """Without a rate nobody knows the currency: ten times the market value can be one of today in another."""
    known = {"whole": _whole(), "ratios": {}, "key_metrics": {"marketCap": LUFAX.right * 10},
             "right": LUFAX.right, "rate": 1.0}
    assert sc._factor_after_change(**known) == pytest.approx(0.1)
    assert sc._factor_after_change(**{**known, **unknown}) is None


# ── Lufax: its people, and its page ─────────────────────────────────────────


class _People(_Adr):
    """Lufax's people while its US share has stood for ten times as many ordinary shares for 70 days. Pat
    holds a fifth of a percent. Sue sold on those days ago, at the price of one ordinary share. ``restated``:
    FMP has multiplied its prices of before by ten."""

    def __init__(self, sold, restated):
        super().__init__([(ago, 0.366, 0.0) for ago in sold], price=7.32, count=ORDINARY / 20, held=3_466_755)
        self.since, self.restated = _day(70), restated
        sessions = [day for day in map(_day, range(1, 300)) if is_trading_day(date.fromisoformat(day))]
        self.traded = {day: 7.32 if day >= self.since else 0.732 for day in (*self.traded, *sessions)}
        self.then = 1.0 if self.end >= self.since else 10.0             # the US shares there were on the 13F day
        self.summary = {**self.summary, "numberOf13Fshares": round(0.7 * self.count * self.then)}

    async def get_institutional_holder(self, t, limit=20):
        return _holders(self.count * self.then, self.traded[self.end], ("A", 9.0), ("B", 8.0), ("C", 7.0), ("D", 6.0))

    async def get_historical_prices(self, t, from_date=None, to_date=None):
        return [{"date": day, "close": price * (10 if self.restated and day < self.since else 1)}
                for day, price in sorted(self.traded.items(), reverse=True)]


@pytest.mark.parametrize("sold,restated,known", [
    ((90, 120, 200), True, True), ((30, 50, 90, 120, 200), True, True), ((30, 50), True, True), ((), True, True),
    ((30, 50), False, True), ((), False, True),
    # A US share at $0.73 beside filings at $0.37: two of them, as before, and the page's price is that of twenty.
    ((90, 120, 200), False, False), ((30, 50, 90, 120, 200), False, False)])
def test_lufaxs_people_hold_what_they_hold_or_nobody_knows(monkeypatch, sold, restated, known):
    """Counted on the right number of US shares, a ratio of before made 2.0% and $12.7M of 0.2% and $1.27M."""
    monkeypatch.setitem(common._ADS_KNOWN, "ACME", (common._ADS_KNOWN["LU"][0], _day(60)))
    page, reports, *_ = _pat_everywhere(monkeypatch, _People(sold, restated))
    assert page == ((0.2, 1.268832) if known else None)
    assert reports == [(pytest.approx(0.2), "$1.3M") if known else (None, "—")] * 2


#: By how many times too few US shares FMP divides what Lufax's funds have filed: on January 2, 2027 by twenty.
#: Ten is the number there is today, a half that of its ordinary shares, one right.
any_division = pytest.mark.parametrize("short", [20, 10, 2, 1, 0.5])


class _Funds(_People):
    """Lufax's funds have filed 6.88% of its US shares, for a day before they stood for ten times as many
    ordinary shares, and the four largest 1.7% and less. FMP divides by a ``short``th of all there were."""

    def __init__(self, short, cap):
        super().__init__((), restated=True)
        self.quote = {**LUFAX.row(cap), "previousClose": 7.32}
        self.summary = {**self.summary, **_funds_of_lufax(short, self.end, self.count * self.then)}
        self.held = [{**row, "date": self.end} for row in _holders(
            self.count * self.then / short, self.traded[self.end],
            *((name, percent * short) for name, percent in (("A", 1.7), ("B", 1.25), ("C", 0.9), ("D", 0.65))))]

    async def get_shares_float(self, t): return await _Fmp("LU").get_shares_float(t)
    async def get_institutional_holder(self, t, limit=20): return self.held


def _funds_of_lufax(short, day="2026-09-30", there=OLD_COUNT, held=6.88):
    return {"symbol": "LU", "date": day, "numberOf13Fshares": round(held * there / 100),
            "ownershipPercent": round(held * short, 4), "lastOwnershipPercent": round(held * short * 1.1, 4)}


@pytest.mark.parametrize("counted", [OLD_COUNT, TODAY, ORDINARY], ids=["FMP as before", "FMP right", "FMP ordinary"])
@any_division
def test_the_funds_of_lufax_hold_a_share_of_the_company_there_was(monkeypatch, short, counted):
    """59.6M old US shares of 866.7M. FMP said 137.6%, and the page divided them by the 86.7M of today:
    "Institutions 68.8%", and 33.8% for the largest owner instead of 1.7%."""
    _service(monkeypatch)
    fmp = _Funds(short, counted * 7.32)
    monkeypatch.setitem(ads.RATIO_CHANGES, "LU", LU._replace(day=date.fromisoformat(fmp.since)))
    _, inst, largest, degraded, page = _with_the_real_looks(monkeypatch, fmp, "LU")
    assert (inst, largest, degraded) == (6.9, pytest.approx(1.7, abs=1e-3), [])
    card = page.shareholder_breakdown
    assert [h.percent_ownership for h in card.top_holders] == [1.7, 1.25, 0.9, 0.65]
    assert (card.insiders_percent, card.public_other_percent) == (73.8, 19.3)
    item = object.__new__(oss.OwnershipSnapshotService)._compute_from_holders(page)
    assert {m.name: m.value for m in item.metrics}["Institutional Ownership"] == "6.9%"


@any_division
def test_what_stands_in_for_the_stock_page_says_the_same_of_its_funds(monkeypatch, short):
    row = asyncio.run(_Fmp("LU").get_shares_float("LU"))
    unknown = asyncio.run(_fallback(monkeypatch, LUFAX.row(TODAY * 7.32), row, None, funds=[_funds_of_lufax(20)]))
    assert unknown.get("percent_institutional") is None, "nobody has asked the filing yet"
    asyncio.run(foreign._ask(_service(monkeypatch), LUFAX))
    shown = asyncio.run(_fallback(monkeypatch, LUFAX.row(TODAY * 7.32), row, None, funds=[_funds_of_lufax(short)]))
    assert shown["percent_institutional"] == pytest.approx(6.88, abs=1e-4)


@any_division
def test_a_funds_percentage_is_its_shares_over_those_of_their_day(monkeypatch, short):
    asyncio.run(foreign._ask(_service(monkeypatch), LUFAX))
    for day, there in (("2026-06-30", OLD_COUNT), ("2026-09-30", OLD_COUNT), ("2026-10-22", OLD_COUNT),
                       ("2026-10-23", TODAY), ("2026-12-31", TODAY)):
        total = _funds_of_lufax(short, day, there, held=6.8783)
        largest = {"investorName": "A", "date": day, "sharesNumber": round(0.016912 * there), "ownership": 1.6912 * short}
        for symbol in ("LU", " lu "):
            got = ff.filed_percentages(symbol, [total, largest])
            assert got[0] == ff.filed_percentages(symbol, total) == {
                **total, "ownershipPercent": 6.8783, "lastOwnershipPercent": None}, "that of the quarter before is FMP's"
            assert got[1] == {**largest, "ownership": 1.6912} and ff.filed_percentages(symbol, got) == got


@pytest.mark.parametrize("off", [0.76, 0.95, 1.05, 1.1])
def test_a_percentage_fmp_has_put_right_stands(monkeypatch, off):
    """Its count of that day can be another than ours: it knows of a sale first, or its price and its market value, which
    ours can be taken from, are of two moments. 5% was seen. (More than a tenth too few shares give way to the company's
    own count at every company, once no change lies between.)"""
    _service(monkeypatch)
    for counted in (OLD_COUNT, TODAY):
        fmp = _Funds(off, counted * 7.32)
        monkeypatch.setitem(ads.RATIO_CHANGES, "LU", LU._replace(day=date.fromisoformat(fmp.since)))
        _, inst, largest, degraded, _ = _with_the_real_looks(monkeypatch, fmp, "LU")
        assert (inst, largest, degraded) == (round(6.88 * off, 1), pytest.approx(1.7 * off, abs=1e-3), [])


@pytest.mark.parametrize("off", [0.76, 0.95, 1.05, 1.3])
def test_a_percentage_fmp_has_put_right_stands_beside_one_it_has_not(monkeypatch, off):
    asyncio.run(foreign._ask(_service(monkeypatch), LUFAX))
    for day, there in (("2026-09-30", OLD_COUNT), ("2026-12-31", TODAY)):
        total, largest = _funds_of_lufax(off, day, there), {"date": day, "sharesNumber": there / 50, "ownership": 2 * off}
        wrong = {**largest, "ownership": 2.0 * 20}
        assert ff.filed_percentages("LU", [total, largest, wrong]) == [
            {**total, "lastOwnershipPercent": None}, largest, {**wrong, "ownership": 2.0}]


@pytest.mark.parametrize("why,counted,left_out", [
    ("SEC cannot be read", OLD_COUNT, ["Share count"]), ("SEC cannot be read", TODAY, ["Share count"]),
    ("FMP's count is near none of the five", 131e6, []), ("FMP's count is near none of the five", 63e6, [])])
@any_division
def test_without_the_companys_count_the_funds_have_no_percentage(monkeypatch, short, why, counted, left_out):
    """Nobody knows what there was to divide by. The page took the 86.7M shares of FMP's float row, for shares filed
    before the change: 68.8% again."""
    _service(monkeypatch, **({"fail": foreign.SECUnavailableException("503")} if left_out else {}))
    fmp = _Funds(short, counted * 7.32)
    monkeypatch.setitem(ads.RATIO_CHANGES, "LU", LU._replace(day=date.fromisoformat(fmp.since)))
    fmp.get_institutional_ownership_for_quarter = lambda *a, strict=False, **k: _answer(
        _funds_of_lufax(short, fmp.end, fmp.count * fmp.then, held=5.2) if strict else None)
    _, inst, largest, degraded, page = _with_the_real_looks(monkeypatch, fmp, "LU")
    card = page.shareholder_breakdown
    assert (inst, card.institutions_unknown, card.institutions_source, degraded) == (0.0, True, "unknown", left_out), why
    assert {h.percent_ownership for h in card.top_holders} == {largest} == {0.0}
    assert card.top_holders[0].shares_held > 0, "what they have filed is a fact"
    told = cot._institutions_block(page, degraded)["largest_institutions"]
    assert told and all(": percentage of shares unknown, worth $" in line for line in told), "not 0.0%"


def test_an_owner_of_some_shares_holds_next_to_nothing_and_the_chat_says_so(monkeypatch):
    """0.0% is unknown only while the total is. The smallest of MicroAlgo's ten largest owners have one to three shares."""
    _service(monkeypatch)
    fmp = _Funds(20, OLD_COUNT * 7.32)
    monkeypatch.setitem(ads.RATIO_CHANGES, "LU", LU._replace(day=date.fromisoformat(fmp.since)))
    fmp.held.append({**fmp.held[-1], "investorName": "FEW", "sharesNumber": 2, "marketValue": 15, "ownership": 0.0})
    *_, degraded, page = _with_the_real_looks(monkeypatch, fmp, "LU")
    for unknown, few in ((False, "0.0% of shares"), (True, "percentage of shares unknown")):
        page.shareholder_breakdown.institutions_unknown = unknown       # a total nobody can believe says nothing of A
        told = cot._institutions_block(page, degraded)["largest_institutions"]
        assert (told[0].split(",")[0], told[-1].split(",")[0]) == ("A: 1.7% of shares", f"FEW: {few}")


def test_a_total_nobody_filed_gives_way_to_the_quarter_before(monkeypatch):
    """Its percentage is FMP's as well. 68.8%, over the US shares of today, would pass for one."""
    _service(monkeypatch)
    for short in (20, 10):
        fmp = _Funds(short, OLD_COUNT * 7.32)
        monkeypatch.setitem(ads.RATIO_CHANGES, "LU", LU._replace(day=date.fromisoformat(fmp.since)))
        fmp.summary = {**fmp.summary, "numberOf13Fshares": None}
        before = _funds_of_lufax(short, fmp.end, fmp.count * fmp.then, held=5.2)
        fmp.get_institutional_ownership_for_quarter = lambda *a, strict=False, **k: _answer(before if strict else None)
        _, inst, _, degraded, page = _with_the_real_looks(monkeypatch, fmp, "LU")
        assert (inst, page.shareholder_breakdown.institutions_source, degraded) == (5.2, "last_quarter", [])


@pytest.mark.parametrize("rows,got", [
    ([], []), (None, None), ({}, {}), ("x", "x"), ([None, 7], [None, 7]),
    ({"date": "2026-09-30", "sharesNumber": None, "ownership": 3.0}, {"ownership": None}),
    ({"date": "2026-09-30", "numberOf13Fshares": 0, "ownershipPercent": 3.0}, {"ownershipPercent": None}),
    ({"date": "2026-09-30", "numberOf13Fshares": "many", "ownershipPercent": 3.0}, {"ownershipPercent": None}),
    # FMP names the day in each. Without it nobody knows which shares these are.
    ({"date": None, "sharesNumber": 5, "ownership": 3.0}, {"ownership": None}),
    ({"numberOf13Fshares": 5, "ownershipPercent": 3.0}, {"numberOf13Fshares": None, "ownershipPercent": None})])
def test_a_row_that_does_not_say_what_a_fund_held(monkeypatch, rows, got):
    asyncio.run(foreign._ask(_service(monkeypatch), LUFAX))
    assert ff.filed_percentages("LU", rows) == ({**rows, **got} if isinstance(rows, dict) else got)


def test_the_funds_of_every_other_company_are_as_fmp_has_them(monkeypatch):
    """Also of one whose own paper gives it another number of US shares."""
    rows = [_funds_of_lufax(20), {"date": "2026-09-30", "sharesNumber": 5, "ownership": 3.0}]
    asyncio.run(foreign._known(monkeypatch, foreign.BEONE))
    for symbol in ("ONC", "TAL", "", None):
        assert ff.filed_percentages(symbol, rows) is rows and ff.filed_percentages(symbol, rows[0]) is rows[0], symbol
    for answer, why in ((None, "nobody has asked for its count yet"),
                        (_whole(changed=None), "one by a third number: nobody knows what FMP's figures are of")):
        monkeypatch.setattr(ff.get_company_shares_service(), "peek", lambda symbol: answer)
        assert ff.filed_percentages("LU", rows) == [
            {**rows[0], **dict.fromkeys(("ownershipPercent", "lastOwnershipPercent", "numberOf13Fshares"))},
            {**rows[1], "ownership": None}], why


@pytest.mark.asyncio
@pytest.mark.parametrize("counted", [OLD_COUNT, TODAY, ORDINARY], ids=["FMP as before", "FMP right", "FMP ordinary"])
async def test_the_stock_page_of_lufax(monkeypatch, counted):
    """Beside $6.34B it said 86.67M shares of $7.32."""
    fmp = _Fmp("LU")
    await ff.read_float_row(fmp, "LU")
    monkeypatch.setitem(foreign.FLOATS, "LU", fmp.answers["LU"])
    _service(monkeypatch)
    svc, *_ = foreign._page(monkeypatch, LUFAX._replace(cap=counted * 7.32))
    page = await svc.get_overview("LU", "3M", "1day", False)
    shown = wiring._stats(page)
    assert (shown["Market Cap"], shown["Shares Outstanding"], shown["Free Float"]) == LUFAX.printed
    assert not page.incomplete_sections
    wiring._never_marked(page.model_dump())


@pytest.mark.asyncio
@pytest.mark.parametrize("counted,told", [
    (TODAY, TODAY), (110e6, 110e6), (66e6, 66e6),           # US shares of today: FMP can know of a sale first
    (OLD_COUNT, TODAY), (1_140e6, TODAY), (ORDINARY, TODAY), (433e6, TODAY)])
async def test_the_float_row_of_lufax(monkeypatch, counted, told):
    """It is not put right on the day the market value is, and has the percentage of the listing in Hong Kong."""
    await ff.read_float_row(_Fmp("LU"), "LU")
    await foreign._ask(_service(monkeypatch), LUFAX)
    got = ff.newest_float_row("LU", {"symbol": "LU", "date": "2027-01-02", "freeFloat": 97.0,
                                     "floatShares": 0.97 * counted, "outstandingShares": counted})
    assert (got["outstandingShares"], got["floatShares"], got["freeFloat"]) == (
        pytest.approx(told, abs=1), pytest.approx(told * 0.26158, rel=1e-6), 26.158)
    assert ff.newest_float_row("LU", dict(got)) == got


@pytest.mark.parametrize("counted", [OLD_COUNT, TODAY, ORDINARY], ids=["row as before", "row right", "row ordinary"])
@pytest.mark.parametrize("now", [OLD_COUNT, TODAY, ORDINARY], ids=["FMP counts as before", "right", "ordinary"])
def test_the_price_poll_of_lufax(monkeypatch, now, counted):
    """Once its market value is right the poll takes the count from the float row, and that one can be of before."""
    asyncio.run(foreign._ask(_service(monkeypatch), LUFAX))
    row = {"symbol": "LU", "date": "2027-01-02", "freeFloat": 26.158, "floatShares": 0.26 * counted,
           "outstandingShares": counted}
    told = _poll(monkeypatch, {"symbol": "LU", "price": 7.32, "marketCap": now * 7.32}, row)
    assert told["shares_outstanding"] == pytest.approx(TODAY, abs=1)
