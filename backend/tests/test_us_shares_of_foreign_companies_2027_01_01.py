"""The market value of a foreign company whose US shares FMP counts wrong is right on every screen
(2027-01-01; the rule itself: test_depositary_shares.py).

Three companies stand for the three faults found that day, with FMP's own figures:

* BeOne Medicines (ONC), 80.4M US shares at FMP and 114.2M by its own paper: $36.8B, not $52.3B;
* Sumitomo Mitsui (SMFG), its ordinary shares counted as US shares: $165.2B, not $139.1B;
* JinkoSolar (JKS), divided by the four ordinary shares of a US share twice: $0.09B, not $0.35B.

ONC.htm, SMFG.htm and SMFG_report.htm are SEC's own pages. SEC, FMP, the table and the price history
are stand-ins.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from types import SimpleNamespace
from typing import Any, NamedTuple, Tuple

import httpx
import pytest

from app.config import settings
from app.integrations import sec_edgar
from app.integrations.fmp import FMPUnavailableException
from app.integrations.sec_edgar import (
    SECEdgarClient, SECEdgarDocumentTooLargeException, SECUnavailableException,
)
from app.schemas.stock_overview import SnapshotItemResponse
from app.services import _insider_common as common
from app.services import company_shares_service as css
from app.services import free_float as ff
from app.services import health_check_service as hc
from app.services import health_snapshot_service as hs
from app.services import holders_service
from app.services import market_movers_service as mm
from app.services import ownership_snapshot_service as ownership
from app.services import price_service as ps
from app.services import signal_of_confidence_service as payout
from app.services import stock_overview_service as sos
from app.services import valuation_snapshot_service as vs
from app.services.agents import ticker_report_data_collector as col
from app.utils.depositary_shares import CONVERTED_TWICE
from app.utils.market_cap_currency import rough_rate, statement_currency_rate
from app.utils.share_classes import CountedClass, WholeCount, whole_company_rows

import test_share_class_cap_wiring as wiring
from _share_class_fakes import (
    NO_SPLIT, Clock, FakeActions, FakeFmp, FakeSec, FakeTable, cover_html, genuine_page, install,
    recorded, settled_writes, statement,
)
from test_ownership_of_todays_company_2026_12_31 import (  # noqa: F401 (an autouse fixture)
    _Adr, _day, _in_the_report, _no_split_memory, _pat_everywhere, _report, _with_the_real_looks,
)

_NEW_YEAR = datetime(2027, 1, 1, 20, tzinfo=timezone.utc)
_FOUR = "American Depositary Shares, each representing four ordinary shares"


class _Company(NamedTuple):
    symbol: str
    cik: str
    country: str
    price: float
    cap: float                   # as FMP sends it
    shares: float                # US shares, by the company's own paper
    stated: float                # FMP's newest quarterly count
    counted_on: str              # the day the paper counts its shares for
    reads: Tuple[str, ...]       # what SEC is asked for
    reason: str
    printed: Tuple[str, str, str]  # market cap, shares and free float on the stock page

    @property
    def right(self) -> float:
        return self.shares * self.price

    def row(self, cap: Any = None, **fields: Any) -> dict:
        """FMP's profile."""
        cap = self.cap if cap is None else cap
        return {"symbol": self.symbol, "companyName": self.symbol, "price": self.price,
                "marketCap": cap, "mktCap": cap, "isAdr": True, "country": self.country,
                "cik": self.cik, "currency": "USD", "exchange": "NYSE", "sector": "Industrials",
                "industry": "Conglomerates", "isEtf": False, "isFund": False,
                "averageVolume": 5e6, "volume": 4e6, "change": 1.0, "changePercentage": 1.0, **fields}

    def paper(self) -> dict:
        """What SEC answers."""
        if self.symbol == "JKS":
            return {"pages": [cover_html([((None, ""), 209_429_353)], symbol="JKS", security=_FOUR,
                                         dates=("Dec. 31, 2025",))], "form": "20-F"}
        return {"pages": [genuine_page(self.symbol)], "form": "10-Q" if self.symbol == "ONC" else "20-F",
                "report": genuine_page("SMFG_report") if self.symbol == "SMFG" else None}


BEONE = _Company("ONC", "0001651308", "CH", 457.86, 36_830_889_331, 1_484_939_031 / 13, 113_698_030,
                 "2026-10-30", ("submissions", "page"), "us_shares_missing",
                 ("$52.30B", "114.23M", "71.81M"))
SUMITOMO = _Company("SMFG", "0001022837", "JP", 21.80, 165_218_423_150, 3_827_498_140 / 0.6,
                    6_316_930_000, "2026-03-31", ("submissions", "page", "report"),
                    "ordinary_shares_counted", ("$139.07B", "6.38B", "6.38B"))
JINKO = _Company("JKS", "0001481513", "CN", 6.62, 86_672_655, 209_429_353 / 4, 13_274_788,
                 "2025-12-31", ("submissions", "page"), "ads_ratio_applied_twice",
                 ("$346.61M", "52.36M", "47.12M"))
#: FMP's shares-float rows; JinkoSolar's is made up on the count FMP has.
FLOATS = {
    "ONC": {"freeFloat": 62.86943564532696, "floatShares": 67_181_319, "outstandingShares": 80_441_377},
    "SMFG": {"freeFloat": 99.95, "floatShares": 3_872_326_909, "outstandingShares": 7_578_826_750},
    "JKS": {"freeFloat": 90.0, "floatShares": 11_783_291, "outstandingShares": 13_092_546},
}
COMPANIES = [BEONE, SUMITOMO, JINKO]
every_company = pytest.mark.parametrize("co", COMPANIES, ids=lambda co: co.symbol)


@pytest.fixture(autouse=True)
def _nothing_remembered(monkeypatch):
    monkeypatch.setattr(ff, "_rows", {})
    monkeypatch.setattr(ps.PriceService, "_select_closes", staticmethod(lambda syms: []))
    for cache in (ps._cache, sos._cache, mm._cache):
        cache.clear()
    yield
    for cache in (ps._cache, sos._cache, mm._cache):
        cache.clear()


def _service(monkeypatch, co, *, clock=None, **kwargs):
    paper = {**co.paper(), **{k: kwargs.pop(k) for k in ("report", "fail", "gate") if k in kwargs}}
    sec = FakeSec(*paper.pop("pages"), **paper)
    return install(monkeypatch, sec=sec, clock=clock or Clock(_NEW_YEAR), **kwargs)


async def _ask(service, co, cap=None, *, stated=True, **kwargs):
    """A page is opened: with FMP's newest statement in hand, or without one."""
    return await service.company_rows(
        co.symbol, profile=co.row(cap), statements=statement(co.stated) if stated else None, **kwargs)


async def _known(monkeypatch, co, **kwargs):
    """The service, after somebody opened the company's page once."""
    service = _service(monkeypatch, co, **kwargs)
    await _ask(service, co)
    return service


# ── the look-up ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@every_company
async def test_the_count_comes_out_of_the_companys_own_paper(monkeypatch, co):
    table = FakeTable()
    service, sent = _service(monkeypatch, co, table=table), co.row()
    assert service.quote_row(sent) is sent, "nobody has asked yet: a list never does"

    rows = await _ask(service, co)
    assert rows.settled and rows.profile["marketCap"] == rows.profile["mktCap"] == pytest.approx(co.right)
    assert service._records[co.symbol].reason == co.reason
    assert tuple(service._client.kinds()) == co.reads and service._fmp.asked == []
    # Before it overrules FMP it makes sure that the US share was not split since the paper.
    (symbol, since, until), = service.corporate_actions.asked
    assert symbol == co.symbol and since < co.counted_on and until == "2027-01-01"

    # Now every list knows, the next page asks nobody, and a restart loses nothing.
    assert service.quote_row(sent)["marketCap"] == pytest.approx(co.right)
    await _ask(service, co)
    assert tuple(service._client.kinds()) == co.reads
    await settled_writes(service)
    later = _service(monkeypatch, co, table=table)
    await later.load()
    assert later.peek(co.symbol) == service.peek(co.symbol) is not None
    assert later.quote_row(sent)["marketCap"] == pytest.approx(co.right) and later._client.calls == []


def _history(*rows):
    """Closes as (day, as traded, on today's share count)."""
    return FakeActions([*rows])


@pytest.mark.asyncio
@every_company
@pytest.mark.parametrize("history, reason", [
    # FMP divided the older closes by two: the US share was split.
    ([("2025-11-03", 100.0, 50.0), ("2026-11-02", 50.0, 50.0), ("2026-11-03", 50.0, 50.0)], "split_since_cover"),
    # Nobody has written the split down yet, but the price fell to a half in a day.
    ([("2025-11-03", 100.0, 100.0), ("2026-11-02", 50.0, 50.0), ("2026-11-03", 50.0, 50.0)], "split_since_cover"),
    ([("2026-11-02", 50.0, 50.0), ("2026-11-03", 50.0, 50.0)], "no_price_history"),
    ([], "no_price_history"),
])
async def test_a_us_share_that_may_have_been_split_keeps_fmps_count(monkeypatch, co, history, reason):
    """Ten US shares for one look exactly like a count ten times too high."""
    service, sent = _service(monkeypatch, co, actions=_history(*history)), co.row()
    rows = await service.company_rows(co.symbol, profile=sent, statements=statement(co.stated))
    assert rows.settled and rows.profile is sent and service._records[co.symbol].reason == reason
    assert service.quote_row(sent) is sent


@pytest.mark.asyncio
@pytest.mark.parametrize("co, listed, asked, reason", [
    (BEONE, None, 1, "us_shares_missing"), (SUMITOMO, None, 1, "ordinary_shares_counted"),
    (JINKO, None, 0, "ads_ratio_applied_twice"),          # FMP's statement has the same fault
    (BEONE, 114e6, 0, "us_shares_agree"), (SUMITOMO, 6.3e9, 0, "us_shares_agree"),
    (BEONE, 103e6, 0, "fmp_may_be_newer"), (BEONE, 11e6, 0, "gap_too_large"),
])
async def test_fmp_is_asked_for_a_statement_only_when_the_answer_hangs_on_it(
        monkeypatch, co, listed, asked, reason):
    """For a page that holds none. The answer is the one a page with the statement gets."""
    fmp = FakeFmp(statement(co.stated))
    service = _service(monkeypatch, co, fmp=fmp)
    rows = await _ask(service, co, listed and listed * co.price, stated=False)
    assert rows.settled and service._records[co.symbol].reason == reason
    assert fmp.asked == [(co.symbol, "quarter", 1)] * asked
    repaired = rows.profile["marketCap"] == pytest.approx(co.right)
    assert repaired is (reason == co.reason)
    await settled_writes(service)
    assert css._from_row(service._supabase.rows[co.symbol]), "the table takes no row without a count"


@pytest.mark.asyncio
async def test_a_count_read_out_of_the_trailing_year_is_not_taken_for_the_newest(monkeypatch):
    """It has no date. A page that holds the real statement would be answered with this one's verdict."""
    fmp = FakeFmp(statement(BEONE.stated))
    service = _service(monkeypatch, BEONE, fmp=fmp)
    rows = await _ask(service, BEONE, stated=False, key_metrics={"marketCap": 1e9},
                      ratios={"priceToSalesRatioTTM": 1.0, "revenuePerShareTTM": 1e9 / 80e6})
    assert rows.profile["marketCap"] == pytest.approx(BEONE.right) and len(fmp.asked) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("sent", [
    [], [{"date": "2026-09-30"}], statement(BEONE.stated, end="2026-02-28"), None])
async def test_without_a_recent_statement_fmps_count_stays(monkeypatch, sent):
    service = _service(monkeypatch, BEONE, fmp=FakeFmp(sent))
    rows = await _ask(service, BEONE, stated=False)
    assert rows.settled and rows.profile["marketCap"] == BEONE.cap
    assert service._records["ONC"].reason == "no_statement" and service.corporate_actions.asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize("co, broken", [
    (BEONE, "price history"), (BEONE, "statement"), (SUMITOMO, "report"), (SUMITOMO, "filing")])
async def test_what_could_not_be_read_is_no_answer_and_is_asked_again(monkeypatch, caplog, co, broken):
    table, out = FakeTable(), SECUnavailableException("503")
    service = _service(
        monkeypatch, co, table=table,
        actions=FakeActions(None if broken == "price history" else NO_SPLIT),
        fmp=FakeFmp(statement(co.stated), fail=FMPUnavailableException("503") if broken == "statement" else None),
        **({"report": out} if broken == "report" else {"fail": out} if broken == "filing" else {}))
    rows = await _ask(service, co, stated=False)
    assert not rows.settled and rows.profile["marketCap"] == co.cap
    assert service._records == {} and table.rows == {}
    calls = len(service._client.calls)
    assert not (await _ask(service, co, stated=False)).settled and len(service._client.calls) == calls
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR], "a source that is down is no bug"

    service.corporate_actions.closes, service._fmp.fail, service._client.fail = NO_SPLIT, None, None
    service._client.report = co.paper().get("report")
    service._retry_at.clear()
    rows = await _ask(service, co, stated=False)
    assert rows.settled and rows.profile["marketCap"] == pytest.approx(co.right)


@pytest.mark.asyncio
async def test_what_fmp_would_not_say_to_one_page_another_brings_along(monkeypatch):
    service = _service(monkeypatch, BEONE, fmp=FakeFmp(fail=FMPUnavailableException("429")))
    assert not (await _ask(service, BEONE, stated=False)).settled
    rows = await _ask(service, BEONE)
    assert rows.settled and rows.profile["marketCap"] == pytest.approx(BEONE.right)


@pytest.mark.asyncio
async def test_fmps_count_that_held_up_holds_while_sec_is_down(monkeypatch):
    """Else no page of any foreign company would be kept in an outage. Not for other counts than the ones
    it was checked on, and not for ever."""
    clock, right = Clock(_NEW_YEAR), BEONE.row(BEONE.right)
    service = _service(monkeypatch, BEONE, clock=clock)

    async def settled(days, sent=right, end="2026-09-30"):
        clock.now = _NEW_YEAR + timedelta(days=days)
        service._retry_at.clear()
        rows = await service.company_rows("ONC", profile=sent, statements=statement(BEONE.stated, end=end))
        assert rows.profile is sent
        return rows.settled

    assert await settled(0) and service._records["ONC"].reason == "us_shares_agree"
    service._client.fail = SECUnavailableException("503")
    assert await settled(40) and len(service._client.calls) == 3, "it was asked, and could not say"
    assert not await settled(40, sent=BEONE.row()) and not await settled(40, end="2026-12-31")
    assert not await settled(201)


@pytest.mark.asyncio
async def test_a_page_waits_for_the_filing_once(monkeypatch):
    """Its cards ask together and the page itself after them: that would have been 3 seconds twice."""
    service, waits = _service(monkeypatch, BEONE, gate=asyncio.Event()), []
    service._loaded = True

    async def _in_vain(tasks, timeout=None):
        waits.append(round(timeout, 1))
        return set(), tasks

    monkeypatch.setattr(css.asyncio, "wait", _in_vain)
    for gone_by in (0, 2, 5):
        if waits:
            service._reading_since["ONC"] -= gone_by
        assert not (await _ask(service, BEONE)).settled
    await _ask(service, BEONE, wait=10.0)                  # a report, seven seconds after the first
    assert waits == [3.0, 1.0, 0.0, 3.0]
    service._inflight["ONC"].cancel()


#: RERE (AiHuishou): three US shares for two ordinary ones, FMP's own statements of 2025 and 2026.
_RERE_QUARTERS = [
    row for end, count in (("2026-09-30", 361_686_639), ("2026-06-30", 362_567_394), ("2026-03-31", 361_863_901),
                           ("2025-12-31", 362_266_966), ("2025-09-30", 242_095_984))
    for row in statement(count, end=end)]


@pytest.mark.asyncio
@pytest.mark.parametrize("quarters, reason", [
    (_RERE_QUARTERS, "ads_ratio_applied_twice"),
    # As if the company had sold half as many shares again since its paper: FMP's count is the newer one.
    ([{**row, "weightedAverageShsOut": 219_506_112} if row["date"] == "2025-12-31" else row
      for row in _RERE_QUARTERS], "fmp_may_be_newer"),
    (_RERE_QUARTERS[:2], "fmp_may_be_newer"), ([], "fmp_may_be_newer"), (None, "fmp_may_be_newer"),
])
async def test_a_small_gap_must_have_been_there_from_the_start(monkeypatch, quarters, reason):
    page = cover_html([((None, ""), 146_337_408)], symbol="RERE", dates=("Dec. 31, 2025",), security=(
        "American Depositary Shares, every three of which represent two Class A ordinary shares"))
    service = install(monkeypatch, page, form="20-F", clock=Clock(_NEW_YEAR), fmp=FakeFmp(quarters))
    sent = {"symbol": "RERE", "price": 4.0, "marketCap": 328_914_000 * 4.0, "country": "CN", "cik": "1838957"}
    rows = await service.company_rows("RERE", profile=sent, statements=_RERE_QUARTERS[:1])
    assert rows.settled and service._records["RERE"].reason == reason
    repaired = reason == "ads_ratio_applied_twice"
    assert rows.profile["marketCap"] == pytest.approx((219_506_112 if repaired else 328_914_000) * 4.0)
    assert service._fmp.asked == [("RERE", "quarter", 8)]


@pytest.mark.asyncio
async def test_pages_opened_together_share_one_read(monkeypatch):
    fmp = FakeFmp(statement(SUMITOMO.stated))
    service = _service(monkeypatch, SUMITOMO, fmp=fmp)
    answers = await asyncio.gather(*(_ask(service, SUMITOMO, stated=bool(n % 2)) for n in range(6)))
    assert {round(rows.profile["marketCap"]) for rows in answers} == {round(SUMITOMO.right)}
    assert tuple(service._client.kinds()) == SUMITOMO.reads and len(fmp.asked) <= 1
    assert len(service.corporate_actions.asked) == 1


@pytest.mark.asyncio
@every_company
async def test_a_page_without_a_statement_does_not_ask_again_after_one_that_had_it(monkeypatch, co):
    clock = Clock(_NEW_YEAR)
    service = await _known(monkeypatch, co, clock=clock, fmp=FakeFmp(statement(co.stated)))
    for days in (0, 2, 25):
        clock.now = _NEW_YEAR + timedelta(days=days)
        for stated in (True, False):
            rows = await _ask(service, co, stated=stated)
            assert rows.settled and rows.profile["marketCap"] == pytest.approx(co.right)
    assert tuple(service._client.kinds()) == co.reads and service._fmp.asked == []
    # The next quarter's statement is a reason to look again.
    clock.now = _NEW_YEAR + timedelta(days=28)
    await service.company_rows(co.symbol, profile=co.row(), statements=statement(co.stated, end="2026-12-31"))
    assert tuple(service._client.kinds()) == co.reads * 2


@pytest.mark.asyncio
@every_company
async def test_a_reader_that_cannot_tell_where_the_company_is_from_keeps_the_answer(monkeypatch, co):
    """A bare quote names no country, and FMP's statement agrees with FMP's count at some: that is no
    reason to take the repair back, on this page or on the lists."""
    service = await _known(monkeypatch, co)
    bare = {"symbol": co.symbol, "price": co.price, "marketCap": co.cap}
    for stated in (co.stated, co.cap / co.price):
        rows = await service.company_rows(co.symbol, profile=bare, statements=statement(stated, end="2026-12-31"))
        assert rows.settled and rows.profile["marketCap"] == pytest.approx(co.right)
    assert service._records[co.symbol].reason == co.reason


@pytest.mark.asyncio
async def test_the_first_statement_there_is_is_a_reason_to_look_again(monkeypatch):
    """FMP answers nothing now and then. "No statement" would have stood for a month."""
    clock = Clock(_NEW_YEAR)
    service = _service(monkeypatch, BEONE, clock=clock, fmp=FakeFmp([]))
    assert (await _ask(service, BEONE, stated=False)).profile["marketCap"] == BEONE.cap
    clock.now = _NEW_YEAR + timedelta(days=2)
    assert (await _ask(service, BEONE, stated=False)).profile["marketCap"] == BEONE.cap
    assert len(service._fmp.asked) == 1, "a page that brings none has nothing new to say"
    assert (await _ask(service, BEONE)).profile["marketCap"] == pytest.approx(BEONE.right)
    assert service._client.kinds() == [*BEONE.reads] * 2


@pytest.mark.asyncio
@every_company
async def test_a_company_fmp_has_put_right_is_left_alone(monkeypatch, co):
    clock = Clock(_NEW_YEAR)
    service = await _known(monkeypatch, co, clock=clock)
    fixed = co.row(co.right * 1.004)                       # a few shares issued since the paper
    assert service.quote_row(fixed) is fixed
    for days in (0, 2):
        clock.now = _NEW_YEAR + timedelta(days=days)
        rows = await service.company_rows(co.symbol, profile=fixed, statements=statement(co.stated))
        assert rows.settled and rows.profile is fixed
    assert service._records[co.symbol].reason == "us_shares_agree" and service.peek(co.symbol) is None


_PLAIN = "American Depositary Shares"
_TWO_LINES = [((None, ""), 1000e6)]


def _cover(security, classes=_TWO_LINES):
    return cover_html(classes, symbol="ABC", security=security)


@pytest.mark.asyncio
@pytest.mark.parametrize("sec, reason, kinds", [
    (FakeSec(_cover("Ordinary Shares")), "not_an_ads", ["page"]),
    (FakeSec(_cover(None)), "not_an_ads", ["page"]),
    (FakeSec(_cover(_PLAIN)), "no_ads_ratio", ["page", "report"]),
    (FakeSec(_cover(_PLAIN), report="<p>American Depositary Shares</p>"), "no_ads_ratio", ["page", "report"]),
    (FakeSec(_cover(_PLAIN), report=ValueError("invalid filing document name")), "no_ads_ratio",
     ["page", "report"]),
    (FakeSec(_cover("American Depositary Shares, each representing 2 units")), "no_ads_ratio",
     ["page", "report"]),
    (FakeSec(_cover("American Depositary Shares, each representing 10 preferred shares")), "no_ads_ratio",
     ["page", "report"]),
    (FakeSec(None, None), "no_cover_page", ["page", "page"]), (FakeSec(), "no_filing", []),
])
async def test_a_paper_that_does_not_tell_changes_nothing(monkeypatch, sec, reason, kinds):
    service = install(monkeypatch, sec=sec, fmp=FakeFmp(statement(1000e6)))
    sent = {"symbol": "ABC", "price": 10.0, "marketCap": 10e9, "country": "BR", "cik": "0000000123"}
    rows = await service.company_rows("ABC", profile=sent)
    assert rows.settled and rows.profile is sent and service._records["ABC"].reason == reason
    assert sec.kinds() == ["submissions", *kinds]


@pytest.mark.asyncio
async def test_two_titles_that_say_different_things_say_nothing(monkeypatch):
    service = install(monkeypatch)
    filing = css._Filing("0000000123-26-000001", "20-F", date(2026, 4, 1), None)
    two, three, bare = (f"American Depositary Shares{rest}" for rest in (
        ", each representing two ordinary shares", ", each representing three ordinary shares", ""))
    assert await service._shares_per_ads("123", filing, (two, two)) == 2.0
    for titles in ((two, three), (two, bare), (bare,)):
        assert await service._shares_per_ads("123", filing, titles) is None


#: Hesai: one US share is one class B share, and FMP left class A out.
_HESAI = {"symbol": "HSAI", "price": 17.06, "marketCap": 2_228_775_773, "country": "CN", "cik": "1861737"}
_HESAIS_STATEMENT = statement(156_214_918)
_HESAI_WHOLE = 2_228_775_773 + 26_998_861 * 17.06


def _hesai(monkeypatch):
    page = cover_html([(("Class B ordinary share", "a_ClassBMember"), 129_146_306),
                       (("Class A ordinary share", "a_ClassAMember"), 26_998_861)], symbol="HSAI",
                      security="American depositary shares, each representing one Class B ordinary share",
                      dates=("Dec. 31, 2025",))
    return install(monkeypatch, sec=FakeSec(page, form="20-F"), clock=Clock(_NEW_YEAR),
                   fmp=FakeFmp(_HESAIS_STATEMENT))


@pytest.mark.asyncio
@pytest.mark.parametrize("stated", [True, False])
async def test_a_us_share_that_is_one_ordinary_share_keeps_the_rule_for_classes(monkeypatch, stated):
    """That rule goes by the newest statement, which a page without one has read for it."""
    service = _hesai(monkeypatch)
    rows = await service.company_rows("HSAI", profile=_HESAI, statements=_HESAIS_STATEMENT if stated else None)
    assert rows.profile["marketCap"] == pytest.approx(_HESAI_WHOLE)
    assert service._records["HSAI"].reason == "class_left_out" and not service.peek("HSAI").us_shares


def _stored(reason, listed, shares, version=css.RULE_VERSION, **fields):
    return {"symbol": "ABC", "cik": "0000000123", "accession": None, "form": "20-F", "reason": reason,
            "listed_shares": listed, "statement_shares": shares, "period_end": "2026-09-30",
            "classes": [{"shares": shares, "matched": False, "symbol": None}], "known": True,
            "rule_version": version, "checked_at": _NEW_YEAR.isoformat(), **fields}


@pytest.mark.asyncio
@pytest.mark.parametrize("reason, lowered, eps_off", [
    ("ordinary_shares_counted", True, False), ("us_shares_missing", True, False),
    ("ads_ratio_applied_twice", True, True), ("class_left_out", False, None), ("old_count", False, None)])
async def test_only_a_count_of_us_shares_can_lower_a_stored_value(monkeypatch, reason, lowered, eps_off):
    service = install(monkeypatch, clock=Clock(_NEW_YEAR), table=FakeTable([_stored(reason, 200e6, 100e6)]))
    await service.load()
    row = service.quote_row({"symbol": "ABC", "price": 10.0, "marketCap": 2e9})
    assert row["marketCap"] == (1e9 if lowered else 2e9)
    whole = service.peek("ABC")
    assert (whole and (whole.us_shares, whole.eps_off)) == ((True, eps_off) if lowered else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["foreign_cover", "depositary_count", "cover_agrees"])
async def test_what_an_earlier_rule_said_of_a_foreign_company_is_asked_again(monkeypatch, reason):
    """Toyota's stored answer of December was "a foreign cover: FMP's figure stands"."""
    old = _stored(reason, SUMITOMO.cap / SUMITOMO.price, SUMITOMO.stated, 3, symbol="SMFG", classes=None)
    service = _service(monkeypatch, SUMITOMO, table=FakeTable([old]))
    await service.load()
    assert (await _ask(service, SUMITOMO)).profile["marketCap"] == pytest.approx(SUMITOMO.right)


@pytest.mark.asyncio
async def test_every_company_measured_reads_as_it_should(monkeypatch):
    """All the way from FMP's row and the company's cover page: 28 get their own count, and the row
    of every other one is handed on untouched, Toyota's and Alibaba's among them."""
    data, moved = recorded("recorded_us_shares_2027_01_01"), {}
    for symbol, (listed, ordinary, ratio, day, stated) in data["companies"].items():
        each = Fraction(ratio).limit_denominator(1000)
        page = cover_html([((None, ""), ordinary)], symbol=symbol, security=(
            f"American Depositary Shares, each representing {each} ordinary shares"),
            dates=(date.fromisoformat(day).strftime("%b. %d, %Y"),))
        closes, then = [("2025-06-30", 9.0, 9.0), ("2026-12-31", 9.0, 9.0)], data["then"].get(symbol)
        service = install(
            monkeypatch, sec=FakeSec(page, form="20-F"), clock=Clock(_NEW_YEAR), actions=FakeActions(closes),
            fmp=FakeFmp([*(statement(stated) if stated else []), *(statement(then, end=day) if then else [])]))
        sent = {"symbol": symbol, "price": 8.0, "marketCap": listed * 8.0, "country": "XX", "cik": "123"}
        rows = await service.company_rows(symbol, profile=sent)
        assert rows.settled
        if rows.profile is not sent:
            moved[symbol] = [round(rows.profile["marketCap"] / 8.0), service._records[symbol].reason]
    assert moved == {s: [pytest.approx(count, abs=1), reason] for s, (count, reason) in data["repaired"].items()}
    assert len(moved) == 28 and not {"TM", "BABA", "PDD", "LEGN", "LI", "NIO", "SONY", "MUFG"} & set(moved)


# ── the first part of a report, by the app's own SEC client ─────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("length", [{"content-length": "180000"}, {}])
async def test_only_the_first_part_of_a_long_report_is_read(monkeypatch, length):
    """An annual report can have 20 MB. The page that says what a US share stands for is the first."""
    sent, line = [], "<p>é</p>"                            # 9 bytes: two of them are the é

    async def _body():
        for n in range(200):
            sent.append(n)
            yield (line * 100).encode()

    def _answer(request):
        return httpx.Response(200, content=_body(), headers={
            "content-type": "text/html; charset=utf-8", **length})

    monkeypatch.setattr(settings, "SEC_EDGAR_USER_AGENT", "test-agent test@example.com")
    monkeypatch.setattr(settings, "SEC_EDGAR_MAX_RPS", 1000.0)
    monkeypatch.setattr(sec_edgar, "_circuit_open_until", 0.0)
    monkeypatch.setattr(sec_edgar, "_next_request_at", 0.0)
    monkeypatch.setattr(sec_edgar, "MAX_DOCUMENT_BYTES", 9 * 200 + 4)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_answer)) as http:
        monkeypatch.setattr(sec_edgar, "_client", http)
        read, filing = SECEdgarClient().get_filing_document, ("123", "0000000123-26-000001", "report.htm")
        assert await read(*filing, start_only=True) == line * 200 + "<p>", "never half a character"
        assert len(sent) < 10, "and the rest is not downloaded"
        assert await read(*filing, start_only=True, max_bytes=1_000_000) == line * 20_000
        for kwargs in ({}, {"max_bytes": 5000}):           # everybody else is refused as before
            with pytest.raises(SECEdgarDocumentTooLargeException):
                await read(*filing, **kwargs)


# ── quotes and lists ────────────────────────────────────────────────────────


@pytest.mark.asyncio
@every_company
async def test_every_quote_and_every_list(monkeypatch, co):
    from test_market_movers_service import _screener, _wire
    from test_price_service import _FakeFMP, _install, _screener_row

    _install(monkeypatch, _FakeFMP(screener=[_screener_row(co.symbol, co.price, marketCap=co.cap)],
                                   profiles={co.symbol: co.row(), "ONE": co.row(symbol="ONE", country="US", isAdr=False)}))
    await _known(monkeypatch, co)
    service = ps.PriceService()
    single = await service.get_quote(co.symbol)
    for row in ((await service.get_quotes([co.symbol]))[co.symbol], single, await service.get_quote_strict(co.symbol)):
        assert row["marketCap"] == pytest.approx(co.right)
    # By these two the Holders tab finds the paper itself, when no page was opened before it.
    assert (single["country"], single["cik"]) == (co.country, co.cik)
    assert not {"country", "cik"} & set(await service.get_quote("ONE")), "a US company's quote is as it was"

    _wire(monkeypatch, [_screener(co.symbol, co.price, mcap=co.cap)], {co.symbol: {"close": co.price}})
    assert (await mm.MarketMoversService().get_universe())[co.symbol]["marketCap"] == pytest.approx(co.right)


# ── the stock page and Ask Cay AI ───────────────────────────────────────────


def _page(monkeypatch, co, cap=None):
    """A live quote names no country: only the page's own profile tells that the company is foreign."""
    cap = co.cap if cap is None else cap
    bundle = wiring._bundle(
        profile={k: v for k, v in co.row(cap).items() if k != "price"}, shares_float=FLOATS[co.symbol],
        income_quarterly=statement(co.stated, reportedCurrency="USD", epsDiluted=1.5))
    quote = {"symbol": co.symbol, "price": co.price, "marketCap": cap}
    return wiring._page_service(monkeypatch, bundle=bundle, live={"quote": quote, "chart_data": []}), bundle, quote


@pytest.mark.asyncio
@every_company
async def test_the_stock_page(monkeypatch, co):
    _service(monkeypatch, co)
    svc, bundle, quote = _page(monkeypatch, co)
    page = await svc.get_overview(co.symbol, "3M", "1day", False)
    shown = wiring._stats(page)
    assert (shown["Market Cap"], shown["Shares Outstanding"], shown["Free Float"]) == co.printed
    assert not page.incomplete_sections
    wiring._never_marked(page.model_dump())
    assert quote["marketCap"] == bundle["profile"]["marketCap"] == co.cap, "the caches' own rows stay"

    from test_stock_overview_key_facts import _svc

    facts = (await _svc(monkeypatch, bundle=bundle, quote=quote).get_key_facts(co.symbol))["rows"]
    assert (facts["Market Cap"], facts["Shares Outstanding"], facts["Free Float"]) == co.printed


@pytest.mark.asyncio
@every_company
async def test_a_stock_page_opened_while_sec_is_down_is_not_kept(monkeypatch, co):
    """Also where FMP counts too many shares, which no statement gives away."""
    service = _service(monkeypatch, co, fail=SECUnavailableException("503"))
    svc, *_ = _page(monkeypatch, co)
    page = await svc.get_overview(co.symbol, "3M", "1day", False)
    assert page.incomplete_sections == ["share_count"]
    service._client.fail = None
    service._retry_at.clear()
    page = await svc.get_overview(co.symbol, "3M", "1day", False)
    assert wiring._stats(page)["Market Cap"] == co.printed[0] and not page.incomplete_sections


@pytest.mark.asyncio
@every_company
async def test_the_free_float_is_the_same_on_every_screen(monkeypatch, co):
    """FMP's percentage is kept, its two counts are not."""
    row = FLOATS[co.symbol]
    assert ff.newest_float_row(co.symbol, row) is row
    await _known(monkeypatch, co)
    for seen in (ff.newest_float_row(co.symbol, row), ff.newest_float_row(co.symbol),
                 ff.remembered_float_row(co.symbol, 60)):
        assert seen["outstandingShares"] == round(co.shares) and seen["freeFloat"] == row["freeFloat"]
        assert seen["floatShares"] == pytest.approx(co.shares * row["freeFloat"] / 100, abs=1)
    assert ff._rows[co.symbol].row == row, "remembered as FMP sent it"
    fixed = {**row, "outstandingShares": round(co.shares * 1.01), "floatShares": 1e7}
    assert ff.newest_float_row(co.symbol, fixed) is fixed, "once FMP has it right"


def _counted(monkeypatch, wrong, right):
    """FMP counts ``wrong`` US shares where there are ``right``."""
    whole = WholeCount(listed=wrong, classes=(CountedClass(shares=right, matched=False),), us_shares=True)
    monkeypatch.setattr(ff, "get_company_shares_service", lambda: SimpleNamespace(peek=lambda symbol: whole))


#: FMP's rows of January 1, 2027, beside the annual reports: (FMP's count, its float and percentage, the
#: company's count, what is free of it).
_FLOATS_IN_US_SHARES = {
    "RERE": (328_913_916, 131_391_551, 39.94709, 146_337_408 * 1.5, 59.86),
    "HERE": (35_961_061, 35_190_416, 97.857, 157_742_233 / 3, 66.93),
    "MSC": (48_147_044, 13_756_573, 28.572, 842_864_460 / 4, 6.53),
    "PONY": (354_115_480, 278_408_021, 78.62069, 433_541_553, 64.22),
}


@pytest.mark.parametrize("symbol", sorted(_FLOATS_IN_US_SHARES))
def test_a_float_that_counts_us_shares_stays(monkeypatch, symbol):
    """RERE: 131,391,551 US shares are 87,594,367 class A shares, and its annual report has 87,656,534.
    39.95% of the company would be a third fewer, and read "Insiders 60%" where FMP's float says 40%."""
    counted, free, percent, shares, shown = _FLOATS_IN_US_SHARES[symbol]
    row = {"symbol": symbol, "freeFloat": percent, "floatShares": free, "outstandingShares": counted}
    _counted(monkeypatch, counted, shares)
    for seen in (ff.newest_float_row(symbol.lower(), row), ff.remembered_float_row(symbol, 60)):
        assert (seen["floatShares"], seen["outstandingShares"]) == (free, round(shares))
        assert seen["freeFloat"] == pytest.approx(shown, abs=0.005)
        assert ff.newest_float_row(symbol, seen) == seen, "a stored page hands the repaired row back in"
    seen = ff.newest_float_row(symbol, {**row, "floatShares": shares * 1.01})
    assert seen["freeFloat"] == percent and seen["floatShares"] == round(shares * percent / 100), (
        "more than the company has: no count of its US shares")


def test_everywhere_else_the_percentage_stays(monkeypatch):
    """GPCR's officers and directors hold 5.5%. FMP's float is as old as its count, 23.6% too low."""
    row = {"freeFloat": 95.06914, "floatShares": 54_728_133, "outstandingShares": 57_566_667}
    _counted(monkeypatch, 57_566_667, 214_771_065 / 3)
    seen = ff.newest_float_row("GPCR", row)
    assert seen["freeFloat"] == row["freeFloat"] and seen["floatShares"] == pytest.approx(68.06e6, rel=1e-3)
    assert ff._FLOAT_COUNTS_US_SHARES == set(_FLOATS_IN_US_SHARES) <= set(
        recorded("recorded_us_shares_2027_01_01")["repaired"])


@pytest.mark.asyncio
async def test_the_float_of_a_us_company_is_as_fmp_sends_it(monkeypatch):
    """A share of the class that trades, whatever class FMP leaves out."""
    service = install(monkeypatch, wiring._page())
    await service.company_rows("TWO", profile=wiring._profile(wiring._SHORT), statements=statement(851e6))
    assert service.peek("TWO") is not None
    row = {"freeFloat": 99.0, "floatShares": 744e6, "outstandingShares": 752e6}
    assert ff.newest_float_row("TWO", row) is row and ff.remembered_float_row("TWO", 60) == row


@pytest.mark.asyncio
@pytest.mark.parametrize("percent", [None, 0, 101.0, "x"])
async def test_a_float_without_a_percentage_is_unknown(monkeypatch, percent):
    await _known(monkeypatch, SUMITOMO)
    row = ff.newest_float_row("SMFG", {**FLOATS["SMFG"], "freeFloat": percent})
    assert row["floatShares"] is None and row["outstandingShares"] == round(SUMITOMO.shares)


# ── the Price card ──────────────────────────────────────────────────────────

#: FMP's own trailing rows of January 1, 2027, as far as anybody reads them. Sumitomo's rest on the price
#: in Tokyo (2,999 yen) times the shares there, and are right. BeOne's rest on a price a fifth above the
#: US one, $556 where the US share never cost more than $458, times a count as short as the profile's;
#: their figures per share are right. JinkoSolar's are made up: everything on FMP's count.
_TRAILING = {
    "SMFG": ({"priceToEarningsRatioTTM": 13.82155, "netIncomePerShareTTM": 218.0372,
              "priceToBookRatioTTM": 1.435725, "shareholdersEquityPerShareTTM": 2088.8395,
              "priceToSalesRatioTTM": 2.147136, "revenuePerShareTTM": 1396.60956,
              "priceToFreeCashFlowRatioTTM": 0, "freeCashFlowPerShareTTM": 0,
              "enterpriseValueMultipleTTM": 3.517145},
             {"marketCap": 22_728_897_374_600, "enterpriseValueTTM": 8_326_537_374_600,
              "earningsYieldTTM": 0.0727033}),
    "ONC": ({"priceToEarningsRatioTTM": 68.239385, "netIncomePerShareTTM": 8.07,
             "priceToBookRatioTTM": 10.868887, "shareholdersEquityPerShareTTM": 51.19,
             "priceToSalesRatioTTM": 6.744443, "revenuePerShareTTM": 58.37,
             "priceToFreeCashFlowRatioTTM": 31.155348, "freeCashFlowPerShareTTM": 12.64,
             "enterpriseValueMultipleTTM": 27.674566},
            {"marketCap": 44_755_837_771, "enterpriseValueTTM": 40_124_950_578,
             "earningsYieldTTM": 0.0146543}),
    "JKS": ({"priceToEarningsRatioTTM": 20.0, "netIncomePerShareTTM": 2.2078,
             "priceToBookRatioTTM": 0.05, "shareholdersEquityPerShareTTM": 883.1,
             "priceToSalesRatioTTM": 0.01, "revenuePerShareTTM": 4415.5},
            {"marketCap": 86_672_655 * 6.67, "earningsYieldTTM": 0.05}),
}
_MONEY = {"SMFG": "JPY", "ONC": "USD", "JKS": "CNY"}       # what the statements are in


async def _price_card(monkeypatch, co, **answers):
    from test_valuation_snapshot_earnings_stamp_2026_12_20 import _svc

    ratios, metrics = _TRAILING[co.symbol]
    answers.setdefault("get_income_statement",
                       [{"date": "2025-12-31", "reportedCurrency": _MONEY.get(co.symbol)}])
    svc = _svc(monkeypatch, get_company_profile=co.row(), get_ratios_ttm=[dict(ratios)],
               get_key_metrics_ttm=[dict(metrics)], **answers)
    card, degraded = await svc.get_price_snapshot_with_status(co.symbol)
    assert degraded == []
    return {m.name: m.value for m in card.metrics}


@pytest.mark.asyncio
@pytest.mark.parametrize("co, moved", [
    (SUMITOMO, {}),
    # $52.30B over the four quarters' $0.916B, $6.61B and $1.43B, and over a book value of $5.82B, is
    # 57.1, 7.9, 36.6 and 9.0. FMP's figures per share are rounded to the cent.
    (BEONE, {"P/E": ("68.24", "57.00"), "Earnings Yield": ("1.47%", "1.75%"), "P/B": ("10.87", "8.99"),
             "P/S": ("6.74", "7.88"), "P/FCF": ("31.16", "36.41"), "EV/EBITDA": ("27.67", "32.88")}),
    # A P/E stays with the earnings per share beside it, which FMP still gets wrong.
    (JINKO, {"P/B": ("0.05", "0.20"), "P/S": ("0.01", "0.04")}),
], ids=lambda v: getattr(v, "symbol", ""))
async def test_the_price_card(monkeypatch, co, moved):
    wiring._switched_off(monkeypatch)
    before = await _price_card(monkeypatch, co)
    _service(monkeypatch, co, fmp=FakeFmp(statement(co.stated)))
    after = await _price_card(monkeypatch, co)
    assert {name: (before[name], after[name]) for name in before if before[name] != after[name]} == moved


# ── what FMP's trailing rows rest on ────────────────────────────────────────

#: The companies among the 27 that also trade at home, and the currency of each one's statements (the
#: others': yuan). Written down by hand, FMP does not say: the app has to tell from the row.
_AT_HOME = {"SMFG": "JPY", "VIV": "BRL", "YPF": "ARS", "ONC": "USD", "HSAI": "CNY", "PONY": "USD"}
_MONEY_OF = {**_AT_HOME, "GPCR": "USD", "MSC": "USD", "XNET": "USD", "TKLF": "JPY"}
_RATES = {"USD": 1.0, "CNY": 6.67, "JPY": 162.6, "BRL": 5.72, "ARS": 1629.0}


def _all_27():
    data = recorded("recorded_us_shares_2027_01_01")
    for symbol, (right, reason) in data["repaired"].items():
        wrong, twice = data["companies"][symbol][0], reason == CONVERTED_TWICE
        for stated in {wrong} if twice else {wrong, right}:
            yield pytest.param(symbol, wrong, right, twice, stated, id=f"{symbol}-{stated / right:.2f}")


def _made_rows(wrong, right, stated, *, rate, home, above=1.0, year="profit", counted=None):
    """FMP's two rows of a company worth 4 times its sales, 2.5 times its book value and so on, built the
    way the real ones were on 2027-01-01. Their cap is the profile's, or where the share trades at home the
    price there (``above``: so many times the US one) times the shares there, without the ones FMP leaves
    out. P/S divides it by the year's sales. P/B divides it by FMP's count of US shares, and the book value
    by the statement's. ``year``: a company can also have a loss, and no sales at all (Structure).
    ``counted``: the shares behind the cap, where it is neither (Hesai's listing at home has them all)."""
    worth, knows = right * 10.0 * rate, home and wrong > right     # only a US share is counted wrong
    counted = counted or (right if knows else wrong)
    cap = counted * 10.0 * rate * above
    sales, earnings, book, cash, free = (worth / x for x in (4, 16, 2.5, 15, 20))
    if year != "profit":
        earnings, cash, free = -earnings, -cash, -free
    if year == "no sales":
        sales = 0.0
    each = cap / wrong
    at_home = cap / (stated if knows else counted)                  # a P/E is price and earnings there
    return ({"priceToSalesRatioTTM": cap / sales if sales else 0, "revenuePerShareTTM": sales / stated,
             "priceToFreeCashFlowRatioTTM": cap / free, "freeCashFlowPerShareTTM": free / stated,
             "priceToBookRatioTTM": each / (book / stated), "shareholdersEquityPerShareTTM": book / stated,
             "priceToOperatingCashFlowRatioTTM": each / (cash / stated),
             "operatingCashFlowPerShareTTM": cash / stated,
             "priceToEarningsRatioTTM": at_home / (earnings / stated),
             "netIncomePerShareTTM": earnings / stated,
             "enterpriseValueMultipleTTM": (cap + worth / 5) / (worth / 8)},
            {"marketCap": cap, "enterpriseValueTTM": cap + worth / 5,
             "earningsYieldTTM": (earnings / stated) / at_home, "freeCashFlowYieldTTM": free / cap})


def _restated(wrong, right, twice, rows, money):
    whole = WholeCount(listed=wrong, classes=(CountedClass(right, False),), us_shares=True, eps_off=twice)
    profile = {"price": 10.0, "marketCap": wrong * 10.0, "currency": "USD"}
    return whole_company_rows(
        whole, lambda symbol: None, profile=profile, ratios=rows[0], key_metrics=rows[1],
        same_money=money in ("USD", None), rate=rough_rate(profile, [{"reportedCurrency": money}]))


@pytest.mark.parametrize("year, sign", [("profit", 1), ("loss", -1), ("no sales", -1)])
@pytest.mark.parametrize("symbol, wrong, right, twice, stated", _all_27())
def test_every_multiple_is_the_companys_whatever_fmps_row_rests_on(
        symbol, wrong, right, twice, stated, year, sign):
    """All 27 companies, and both counts a statement's figures per share can stand on."""
    money, home = _MONEY_OF.get(symbol, "CNY"), symbol in _AT_HOME
    # Only in the price's own money does the row show that the share costs more at home.
    above = 1.3 if home and money == "USD" else 1.0
    rows = _made_rows(wrong, right, stated, rate=_RATES[money], home=home, above=above, year=year)
    profile, ratios, metrics = _restated(wrong, right, twice, rows, money)
    assert profile["marketCap"] == pytest.approx(right * 10.0)
    close = pytest.approx
    assert metrics["marketCap"] == close(right * 10.0 * _RATES[money])
    assert {name: ratios[f"{name}TTM"] for name in (
        "priceToSalesRatio", "priceToFreeCashFlowRatio", "priceToBookRatio", "priceToOperatingCashFlowRatio",
        "enterpriseValueMultiple")} == {
        "priceToSalesRatio": close(4 if year != "no sales" else 0),
        "priceToFreeCashFlowRatio": close(20 * sign), "priceToBookRatio": close(2.5),
        "priceToOperatingCashFlowRatio": close(15 * sign), "enterpriseValueMultiple": close(9.6)}
    assert metrics["freeCashFlowYieldTTM"] == close(0.05 * sign)
    if twice:                                   # its P/E belongs to the earnings per share FMP sends
        assert (ratios["priceToEarningsRatioTTM"], metrics["earningsYieldTTM"]) == (
            rows[0]["priceToEarningsRatioTTM"], rows[1]["earningsYieldTTM"])
    else:
        assert (ratios["priceToEarningsRatioTTM"], metrics["earningsYieldTTM"]) == (
            close(16 * sign), close(sign / 16))
    # The cap in the statements' money over the one in dollars is the exchange rate, for who needs that.
    assert metrics["marketCap"] / profile["marketCap"] == close(_RATES[money])


#: What FMP can have wrong: its count, the right one, converted twice or not, and what the cap in a row
#: nobody can measure is multiplied by. A listing at home knows nothing of US shares, so where ordinary
#: ones were counted as such the row stands. Converted twice: it follows the profile. Shares left out tell
#: nothing (Hesai's are not missing in Hong Kong): the multiples are left out.
_LEFT_OUT = (10e6, 14e6, False, None)
_FAULTS = [(20e6, 10e6, False, 1.0), _LEFT_OUT, (5e6, 10e6, True, 2.0), (1e6, 10e6, True, 10.0),
           (15e6, 10e6, True, 2 / 3)]


@pytest.mark.parametrize("fault, money, rate, has_cap", [
    pytest.param(fault, *row, id=f"{why}-{fault[0] / 1e6:.0f}M") for why, *row in (
        ("no cap", "CNY", 6.67, False), ("no currency", None, 6.67, True),
        ("a currency without a rate", "TRY", 7.0, True),
        ("one of those, and worth more than a dollar", "JOD", 0.709, True),
        # The yuan has moved by two fifths since the table was written, towards the other cap or away from it.
        ("a rate too old", "CNY", 6.67 * 1.4, True), ("too old", "CNY", 6.67 / 1.4, True))
    for fault in _FAULTS
    # Nothing but the rate can tell where FMP left shares out, and this one names the wrong cap.
    if not (fault is _LEFT_OUT and why == "a rate too old")])
def test_a_row_that_cannot_be_measured_goes_by_what_fmp_had_wrong(fault, money, rate, has_cap):
    wrong, right, twice, moves = fault
    ratios, metrics = _made_rows(wrong, right, wrong, rate=rate, home=False)
    if not has_cap:
        metrics = {"earningsYieldTTM": metrics["earningsYieldTTM"]}
        ratios.pop("priceToBookRatioTTM")
    profile, now, _ = _restated(wrong, right, twice, (ratios, metrics), money)
    assert profile["marketCap"] == right * 10.0
    assert now["priceToSalesRatioTTM"] == (
        pytest.approx(ratios["priceToSalesRatioTTM"] * moves) if moves is not None else None)


# Where the two caps are ten times apart, one in Hong Kong dollars lies between them. No such company is there.
@pytest.mark.parametrize("wrong, right, twice", [fault[:3] for fault in _FAULTS if fault[1] / fault[0] < 7])
@pytest.mark.parametrize("money, rate", [
    pytest.param("USD", 7.84, id="Hong Kong dollars for US ones"), pytest.param("USD", 0.15, id="a dear one"),
    pytest.param("CNY", 1.0, id="still in US dollars"), pytest.param("ARS", 1630.0 * 50, id="a peso gone")])
def test_a_cap_in_another_currency_leaves_its_multiples_out(wrong, right, twice, money, rate):
    """Pony AI files in US dollars and trades in Hong Kong as well: a cap from there over its sales would
    be a P/S of 67, for 8.5. Nobody knows what such a row was divided by."""
    rows = _made_rows(wrong, right, right, rate=rate, home=False)
    profile, ratios, metrics = _restated(wrong, right, twice, rows, money)
    assert profile["marketCap"] == right * 10.0
    assert {key for key, value in ratios.items() if value is not None} == {
        key for key in ratios if key.endswith("PerShareTTM")} | ({"priceToEarningsRatioTTM"} if twice else set())
    assert {key for key, value in metrics.items() if value is not None} == ({"earningsYieldTTM"} if twice else set())


def test_without_sales_the_other_multiples_of_an_unknown_cap_are_left_out_too():
    """A company with no sales and no free cash flow on its record still has a book value."""
    wrong, right, twice, _ = _LEFT_OUT
    ratios, metrics = _made_rows(wrong, right, right, rate=7.84, home=False, year="no sales")
    ratios = {key: value for key, value in ratios.items() if "freecashflow" not in key.lower()}
    _, now, _ = _restated(wrong, right, twice, (ratios, metrics), "USD")
    assert (now["priceToBookRatioTTM"], now["priceToOperatingCashFlowRatioTTM"]) == (None, None)


@pytest.mark.parametrize("counted", [10e6, 14e6], ids=["missing at home too", "not missing at home"])
@pytest.mark.parametrize("money, above", [("USD", 1.05), ("USD", 1.3), ("CNY", 1.15), ("CNY", 1.25)])
def test_a_share_that_costs_more_at_home_is_brought_back_to_its_us_price(money, above, counted):
    """BeOne's costs a fifth more in Shanghai. In the price's own money a cap shows it to the last digit, in
    another one only when it is more than the rate can be off."""
    wrong, right, twice, _ = _LEFT_OUT
    rows = _made_rows(wrong, right, right, rate=_RATES[money], home=True, above=above, counted=counted)
    _, now, metrics = _restated(wrong, right, twice, rows, money)
    assert metrics["marketCap"] == pytest.approx(right * 10.0 * _RATES[money])
    for name, true in (("priceToSalesRatio", 4), ("priceToFreeCashFlowRatio", 20), ("priceToBookRatio", 2.5),
                       ("priceToOperatingCashFlowRatio", 15), ("priceToEarningsRatio", 16)):
        assert now[f"{name}TTM"] == pytest.approx(true), name


_HESAI_SHORT, _HESAI_RIGHT = 130_643_363, 156_145_167


@pytest.mark.parametrize("times", [1.31, 1.6, 0.6])
def test_hesais_row_that_fits_neither_cap_is_left_out(times):
    rows = _made_rows(_HESAI_SHORT, _HESAI_RIGHT, _HESAI_RIGHT, rate=6.67, home=False, counted=_HESAI_RIGHT * times)
    _, ratios, _ = _restated(_HESAI_SHORT, _HESAI_RIGHT, False, rows, "CNY")
    assert all(value is None for key, value in ratios.items() if key.startswith("priceTo"))


@pytest.mark.parametrize("stated", [_HESAI_SHORT, _HESAI_RIGHT])
@pytest.mark.parametrize("counted, above, rate, earns, within", [
    pytest.param(_HESAI_SHORT, 1.0, 6.67 * 1.08, True, 1e-9, id="the US listing, an old rate"),
    pytest.param(_HESAI_SHORT, 1.0, 6.67 / 1.08, True, 1e-9, id="the US listing, an old rate the other way"),
    pytest.param(_HESAI_SHORT, 1.0, 6.67 * 1.05, False, 1e-9, id="the US listing, no earnings"),
    pytest.param(_HESAI_SHORT, 1.0, 6.67 * 1.08, False, 0.081, id="the US listing, no earnings, an old rate"),
    pytest.param(_HESAI_RIGHT, 1.0, 6.67 * 1.08, True, 1e-9, id="Hong Kong, an old rate"),
    pytest.param(_HESAI_RIGHT, 1.06, 6.67, True, 0.061, id="Hong Kong, dearer there"),
    pytest.param(_HESAI_RIGHT, 0.95, 6.67, False, 0.051, id="Hong Kong, no earnings"),
    pytest.param(_HESAI_RIGHT, 7.84 / 6.67, 6.67, True, 1e-9, id="in Hong Kong dollars"),
    pytest.param(_HESAI_RIGHT, 7.84 / 6.94, 6.94, False, 0.041, id="in Hong Kong dollars, an old rate"),
    # A P/E on 131M shares beside sales on 140M: that near, two counts are taken for the same.
    pytest.param(140e6, 1.0, 6.67 * 1.08, True, 0.07, id="another count")])
def test_what_hesais_row_rests_on_is_measured_and_not_assumed(counted, above, rate, earns, within, stated):
    """Its listing in Hong Kong has the shares FMP leaves out of the US one (1,248.4M there are 156M here),
    and FMP may take the row from either. A price there is not quite the one here: then the multiples are
    as far off as that. The exchange rate comes from FMP's P/E, where there is one."""
    ratios, metrics = _made_rows(
        _HESAI_SHORT, _HESAI_RIGHT, stated, rate=rate, home=False, counted=counted, above=above)
    if not earns:
        ratios = {**ratios, "priceToEarningsRatioTTM": 0, "netIncomePerShareTTM": 0}
    _, ratios, metrics = _restated(_HESAI_SHORT, _HESAI_RIGHT, False, (ratios, metrics), "CNY")
    for name, true in (("priceToSalesRatio", 4), ("priceToFreeCashFlowRatio", 20), ("priceToBookRatio", 2.5),
                       ("priceToOperatingCashFlowRatio", 15), ("priceToEarningsRatio", 16 * earns)):
        assert ratios[f"{name}TTM"] == pytest.approx(true, rel=within), name


@pytest.mark.asyncio
@pytest.mark.parametrize("at_home", [False, True], ids=["the US listing", "Hong Kong"])
async def test_hesais_real_cover_is_measured_as_well(monkeypatch, at_home):
    """It lists the class that FMP leaves out, so the older rule answers, for all companies with two
    classes. In the price's own money that one reads the row's count; here it cannot."""
    service, right = _hesai(monkeypatch), _HESAI_SHORT + 26_998_861
    rows = _made_rows(_HESAI_SHORT, right, right, rate=6.67 * 1.05, home=False,
                      counted=right if at_home else _HESAI_SHORT)
    sent = {**_HESAI, "currency": "USD", "price": 10.0, "marketCap": _HESAI_SHORT * 10.0}
    _, ratios, metrics, settled = await service.company_rows(
        "HSAI", profile=sent, ratios=rows[0], key_metrics=rows[1],
        statements=statement(156_214_918, reportedCurrency="CNY"))
    assert settled and not service.peek("HSAI").us_shares
    assert [ratios[f"{name}TTM"] for name in (
        "priceToSalesRatio", "priceToBookRatio", "priceToEarningsRatio")] == [
        pytest.approx(true) for true in (4, 2.5, 16)]
    assert metrics["marketCap"] == pytest.approx(right * 10.0 * 6.67 * 1.05)


async def _hesais_pe(monkeypatch, rows):
    """(Key Statistics' two P/Es, the quote's, the Price card's, the page's bundle) for FMP's two rows."""
    price, eps = 10.0, rows[0]["netIncomePerShareTTM"]
    sent = {**_HESAI, "companyName": "Hesai", "currency": "USD", "marketCap": _HESAI_SHORT * price}
    quarters = [{"date": day, "period": name, "reportedCurrency": "CNY", "epsDiluted": eps / 4,
                 "weightedAverageShsOut": 156_214_918}
                for day, name in (("2026-09-30", "Q3"), ("2026-06-30", "Q2"), ("2026-03-31", "Q1"), ("2025-12-31", "Q4"))]
    bundle = wiring._bundle(
        profile=sent, income_quarterly=quarters, ratios_ttm=sos._provider_pe_fields([rows[0]]),
        analyst_est=[{"date": "2099-12-31", "epsAvg": eps * 1.6, "numAnalystsEps": 9}])
    quote = {"symbol": "HSAI", "price": price, "marketCap": sent["marketCap"]}
    svc = wiring._page_service(monkeypatch, bundle=bundle, live={"quote": quote, "chart_data": []})
    shown = wiring._stats(await svc.get_overview("HSAI", "3M", "1day", False))

    async def _ratios_ttm(ticker):
        return [dict(rows[0])]

    monkeypatch.setattr(svc.fmp, "get_ratios_ttm", _ratios_ttm)
    polled = await svc.quote_valuation("HSAI", price=price, quote={**quote, "currency": "USD"}, profile=sent,
                                       income_quarterly=quarters)

    from test_valuation_snapshot_earnings_stamp_2026_12_20 import _svc

    card, _ = await _svc(monkeypatch, get_company_profile={**sent, "price": price}, get_ratios_ttm=[dict(rows[0])],
                         get_key_metrics_ttm=[dict(rows[1])],
                         get_income_statement=quarters).get_price_snapshot_with_status("HSAI")
    return (shown["P/E (TTM)"], shown["P/E (FWD)"]), polled, {m.name: m.value for m in card.metrics}, bundle


@pytest.mark.asyncio
@pytest.mark.parametrize("counted, above, pe", [
    pytest.param(_HESAI_SHORT, 1.0, "16.00", id="the US listing"),
    pytest.param(_HESAI_SHORT + 26_998_861, 7.84 / 6.67, "16.00", id="in Hong Kong dollars"),
    pytest.param(_HESAI_SHORT * 2, 1.0, None, id="fits neither cap")])
async def test_key_statistics_and_the_quote_show_the_price_cards_pe(monkeypatch, caplog, counted, above, pe):
    """One P/E on one screen: a P/E in Hong Kong dollars over earnings in yuan read 18.81 in two places
    and 16 in the third."""
    right = _HESAI_SHORT + 26_998_861
    rows = _made_rows(_HESAI_SHORT, right, right, rate=6.67, home=False, counted=counted, above=above)
    _hesai(monkeypatch)
    with caplog.at_level(logging.WARNING):
        listed, polled, card, bundle = await _hesais_pe(monkeypatch, rows)
    assert listed == ((pe, "10.00") if pe else ("—", "—"))
    assert polled == ({"pe": 16.0} if pe else {})
    assert card.get("P/E", "—") == (pe or "—")
    assert bundle["ratios_ttm"] == sos._provider_pe_fields([rows[0]]), "the cache's own row stays"
    assert ("one on a share count nobody can tell" in caplog.text) is (pe is None)
    told = [line for line in caplog.messages if "[share-classes] sym=HSAI left out" in line]
    assert len(told) == (pe is None) and all("priceToEarningsRatioTTM" in line for line in told), "once, of three"


@pytest.mark.asyncio
async def test_a_quote_does_not_wait_for_the_filing(monkeypatch):
    """It is there for the next one."""
    right = _HESAI_SHORT + 26_998_861
    rows = _made_rows(_HESAI_SHORT, right, right, rate=6.67, home=False, counted=right, above=7.84 / 6.67)
    service, gate = _hesai(monkeypatch), asyncio.Event()
    service._client.gate = gate
    svc = sos.StockOverviewService.__new__(sos.StockOverviewService)
    svc.fmp = SimpleNamespace(get_ratios_ttm=lambda ticker: asyncio.sleep(0, [dict(rows[0])]))
    eps = rows[0]["netIncomePerShareTTM"] / 4
    asked = dict(price=10.0, quote={"symbol": "HSAI", "price": 10.0, "marketCap": _HESAI_SHORT * 10.0, "currency": "USD"},
                 profile={**_HESAI, "currency": "USD"}, income_quarterly=[
                     {"date": day, "reportedCurrency": "CNY", "epsDiluted": eps, "weightedAverageShsOut": 156_214_918}
                     for day in ("2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31")])
    first = await asyncio.wait_for(svc.quote_valuation("HSAI", **asked), 1)
    assert first == {"pe": pytest.approx(16 * 7.84 / 6.67, abs=0.01)}, "as FMP sent it"
    gate.set()
    await asyncio.gather(*service._inflight.values())
    assert await svc.quote_valuation("HSAI", **asked) == {"pe": 16.0}


@pytest.mark.parametrize("symbol, wrong, right, twice, stated", _all_27())
def test_the_ratios_row_alone_gives_the_same_multiples(symbol, wrong, right, twice, stated):
    """The key-metrics read can fail, the report does not always ask for it, and Key Statistics never does.
    FMP's P/B holds the same cap."""
    money = _MONEY_OF.get(symbol, "CNY")
    rows = _made_rows(wrong, right, stated, rate=_RATES[money], home=symbol in _AT_HOME)
    _, both, _ = _restated(wrong, right, twice, rows, money)
    _, alone, nothing = _restated(wrong, right, twice, (rows[0], None), money)
    assert nothing is None
    both, alone = ({k: v for k, v in row.items() if k != "enterpriseValueMultipleTTM"} for row in (both, alone))
    assert alone == pytest.approx(both)
    # FMP's own ratios row names the enterprise value as well. Then that multiple is right too.
    named = {**rows[0], "enterpriseValueTTM": rows[1]["enterpriseValueTTM"]}
    _, alone, _ = _restated(wrong, right, twice, (named, None), money)
    assert alone["enterpriseValueMultipleTTM"] == pytest.approx(9.6)


@pytest.mark.parametrize("wrong, right, twice", [(20e6, 10e6, False), _LEFT_OUT[:3]])
def test_a_cap_of_the_right_size_is_in_dollars_when_no_currency_is_named(wrong, right, twice):
    """Not where the two caps are far enough apart to take yuan for dollars: the rows of a count converted
    twice follow the profile."""
    for home in (True, False):
        rows = _made_rows(wrong, right, right, rate=1.0, home=home, above=1.2)
        _, now, _ = _restated(wrong, right, twice, rows, None)
        assert now["priceToSalesRatioTTM"] == pytest.approx(4) and now["priceToBookRatioTTM"] == pytest.approx(2.5)


def test_the_price_over_cash_flow_does_not_show_the_statements_count():
    """It is on FMP's own count. A company without sales and without free cash flow keeps FMP's P/B."""
    wrong, right = 57_566_666, 71_590_355       # Structure Therapeutics'
    ratios, metrics = _made_rows(wrong, right, right, rate=1.0, home=False)
    for name in ("priceToSalesRatioTTM", "priceToFreeCashFlowRatioTTM"):
        ratios[name] = 0
    _, now, _ = _restated(wrong, right, False, (ratios, metrics), "USD")
    assert now["priceToBookRatioTTM"] == ratios["priceToBookRatioTTM"]


@pytest.mark.parametrize("money, rate", [("USD", 1.0), ("CNY", 6.67 * 1.1), ("CNY", 6.67 / 1.1)])
@pytest.mark.parametrize("wrong, right, twice", [fault[:3] for fault in _FAULTS])
def test_a_row_on_fmps_wrong_count_moves(wrong, right, twice, money, rate):
    """Also where ordinary shares were counted as US ones, and the company has no listing at home after all."""
    for stated in (wrong, right):
        rows = _made_rows(wrong, right, stated, rate=rate, home=False)
        _, now, _ = _restated(wrong, right, twice, rows, money)
        assert now["priceToSalesRatioTTM"] == pytest.approx(4) and now["priceToBookRatioTTM"] == pytest.approx(2.5)


@pytest.mark.parametrize("stated", [3_932.6e6, 393.26e6])
@pytest.mark.parametrize("home", [pytest.param(True, id="Buenos Aires"), pytest.param(False, id="the profile")])
@pytest.mark.parametrize("drift", [1 / 2, 1.0, 2.0])
def test_even_a_poor_peso_rate_tells_ypfs_two_caps_apart(drift, home, stated):
    """They are ten times apart. So whichever of the two FMP's row rests on, the multiples are the
    company's, with the peso at half or at twice the rate in the table."""
    rows = _made_rows(3_932.6e6, 393.26e6, stated, rate=1630.0 * drift, home=home)
    _, now, _ = _restated(3_932.6e6, 393.26e6, False, rows, "ARS")
    assert [now[f"{name}TTM"] for name in (
        "priceToSalesRatio", "priceToBookRatio", "priceToOperatingCashFlowRatio", "priceToEarningsRatio")] == [
        pytest.approx(true) for true in (4, 2.5, 15, 16)]


@pytest.mark.parametrize("home, price_to_sales", [(True, 4), (False, None)])
def test_a_peso_three_times_as_weak_tells_nothing(home, price_to_sales):
    """It is nearer to the one cap than to the other, and not near enough: the row from Buenos Aires is left
    as it is. One that is three times above both caps is left out."""
    rows = _made_rows(3_932.6e6, 393.26e6, 393.26e6, rate=1630.0 * 3, home=home)
    _, now, _ = _restated(3_932.6e6, 393.26e6, False, rows, "ARS")
    assert now["priceToSalesRatioTTM"] == (pytest.approx(price_to_sales) if price_to_sales else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("co, left", [
    (BEONE, {"priceToEarningsRatioTTM": None}), (JINKO, {"priceToEarningsRatioTTM": 20.0})], ids=["ONC", "JKS"])
async def test_without_fmps_profile_nobody_knows_what_the_multiples_are(monkeypatch, co, left):
    """No price, no market value. A P/E that belongs to the earnings per share beside it stays."""
    service = await _known(monkeypatch, co)
    ratios, metrics = _TRAILING[co.symbol]
    rows = await service.company_rows(co.symbol, profile=None, ratios=ratios, key_metrics=metrics,
                                      reported=[{"reportedCurrency": _MONEY[co.symbol]}])
    assert {key: rows.ratios[key] for key in ratios if key.startswith("priceTo") and rows.ratios[key] != 0} == {
        **dict.fromkeys((key for key in ratios if key.startswith("priceTo"))), **left}
    assert rows.key_metrics["marketCap"] is None
    assert rows.key_metrics["earningsYieldTTM"] == (None if co is BEONE else metrics["earningsYieldTTM"])


def test_a_rough_rate_is_known_or_it_is_not_given():
    def rate(trading, *statements):
        return rough_rate({"currency": trading}, [{"reportedCurrency": code} for code in statements])

    assert (rate("USD", "USD", "USD"), rate("USD", "JPY"), rate("CNY", "CNY")) == (1.0, 163.0, 1.0)
    assert rate("USD", "ARS") == 1630.0
    assert rate("HKD", "CNY") == pytest.approx(0.85, abs=0.01)
    unknown = rate("USD", "TRY"), rate("USD", "CNY", "HKD"), rate("USD", None), rate(None, "USD"), rate("USD")
    assert unknown == (None,) * 5


@pytest.mark.asyncio
@pytest.mark.parametrize("money, rate, each, word", [("HKD", 7.8, 8, "eight"), ("CNY", 7.05, 7, "seven")])
async def test_an_exchange_rate_is_not_taken_for_a_share_count(monkeypatch, money, rate, each, word):
    """FMP's trailing rows are in the currency of the statements. With 8 ordinary shares to a US share and
    7.8 Hong Kong dollars to the US one, their cap over the price reads like a count FMP has put right."""
    ordinary, price, sales = 1_120_000_000, 150.0, 2e9
    right, twice = ordinary / each, ordinary / each ** 2
    co = _Company("FUT", "0001754581", "HK", price, twice * price, right, twice, "2025-12-31", (),
                  "ads_ratio_applied_twice", ("", "", ""))
    metrics = {"marketCap": co.cap * rate}
    monkeypatch.setitem(_TRAILING, "FUT", (
        {"priceToSalesRatioTTM": co.cap / sales, "revenuePerShareTTM": sales * rate / twice}, metrics))
    year = [{"date": "2025-12-31", "reportedCurrency": money}]
    wiring._switched_off(monkeypatch)
    before = await _price_card(monkeypatch, co, get_income_statement=year)
    quarters = statement(twice, reportedCurrency=money)
    service = install(monkeypatch, cover_html(
        [((None, ""), ordinary)], symbol="FUT", dates=("Dec. 31, 2025",),
        security=f"American Depositary Shares, each representing {word} ordinary shares"),
        form="20-F", clock=Clock(_NEW_YEAR), fmp=FakeFmp(quarters))
    after = await _price_card(monkeypatch, co, get_income_statement=year)
    assert float(after["P/S"]) / float(before["P/S"]) == pytest.approx(each, rel=0.01)
    # The report names no year's statement, and what the two caps are compared for is still the rate.
    rows = await service.company_rows("FUT", profile=co.row(), key_metrics=metrics, statements=quarters)
    assert rows.profile["marketCap"] == pytest.approx(co.right)
    assert statement_currency_rate(rows.profile, quarters, rows.key_metrics) == pytest.approx(rate)


@pytest.mark.asyncio
@pytest.mark.parametrize("money, rate", [("USD", 1.0), ("CNY", 6.8)])
async def test_trailing_rows_fmp_has_right_already_stay(monkeypatch, money, rate):
    """It can put one endpoint right before the other. The row is a day old, and so is its price."""
    ratios, metrics = {"priceToSalesRatioTTM": 0.04}, {"marketCap": JINKO.right * rate * 0.97}
    rows = await _service(monkeypatch, JINKO).company_rows(
        "JKS", profile=JINKO.row(), ratios=ratios, key_metrics=metrics,
        statements=statement(JINKO.stated, reportedCurrency=money))
    assert rows.profile["marketCap"] == pytest.approx(JINKO.right)
    assert rows.ratios is ratios and rows.key_metrics is metrics


# ── what a card remembers ───────────────────────────────────────────────────


def _card():
    return SnapshotItemResponse(category="Price", rating=3, metrics=[])


#: A service, its getter, its builder, and what that one answers.
_CARDS = [
    (holders_service, "HoldersService", "get_holders", "_build_holders",
     lambda: (holders_service.HoldersResponse(symbol="ONC"), [])),
    (payout, "SignalOfConfidenceService", "get_signal_of_confidence", "_build_signal_of_confidence_full",
     lambda: payout._SocBuild(payout.SignalOfConfidenceResponse.model_construct(data_points=[1]), None, [])),
    (hc, "HealthCheckService", "get_health_check", "_build_health_check_full",
     lambda: hc._HcBuild(hc.HealthCheckResponse.model_construct(metrics=[1]), None)),
    (hs, "HealthSnapshotService", "get_health_snapshot", "_compute_with_status", lambda: (_card(), [])),
    (vs, "ValuationSnapshotService", "get_price_snapshot_with_status", "_compute_with_status",
     lambda: (_card(), [])),
    (ownership, "OwnershipSnapshotService", "get_ownership_snapshot", "_compute_with_status",
     lambda: (_card(), [])),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("module, name, getter, builder, answer", _CARDS, ids=[card[1] for card in _CARDS])
async def test_what_was_built_before_the_filing_was_read_is_not_handed_out_after(
        monkeypatch, module, name, getter, builder, answer):
    """A card stays in memory for five minutes, and readers that come together share one build. Both had
    FMP's count beside a page that knew better by then."""
    for memory in ("_cache", "_inflight"):
        monkeypatch.setattr(module, memory, type(getattr(module, memory))())
    service, cls = _service(monkeypatch, BEONE), getattr(module, name)
    card, begun, go_on, built = cls.__new__(cls), asyncio.Event(), asyncio.Event(), []

    async def _build(ticker, *args, **kwargs):
        built.append(ticker)
        if len(built) == 1:
            begun.set()
            await go_on.wait()
        return answer()

    async def _ask_for_it():
        got = await getattr(card, getter)("ONC")
        return got[0] if isinstance(got, tuple) else got

    monkeypatch.setattr(card, builder, _build)
    for io in ("_check_supabase_cache", "_upsert_supabase_cache", "_upsert_supabase_cache_safe"):
        if hasattr(cls, io):
            monkeypatch.setattr(card, io, lambda *args, **kwargs: None)
    early = asyncio.ensure_future(_ask_for_it())
    await asyncio.wait_for(begun.wait(), 5)
    await _ask(service, BEONE)                             # the stock page has read the filing
    late = await asyncio.wait_for(_ask_for_it(), 5)        # joining the first build, it would wait for ever
    go_on.set()
    assert await early is not late and await _ask_for_it() is late and built == ["ONC"] * 2
    for peek in (each for each in dir(cls) if each.startswith("peek_")):  # the portfolio's reads
        assert (await getattr(card, peek)("ONC"))[0] is late


# ── the payout card ─────────────────────────────────────────────────────────


async def _payout_card(
        monkeypatch, co, *, right=False, past_right=None, sound=0,
        money="USD", rate=1.0, row_right=False, nameless=False, ordinary=0, behind=None, meanwhile=None):
    """Eight quarters of buybacks at one share price. Each day's cap in FMP's history stands on the
    count FMP had, and a count in JinkoSolar's statements is as wrong as the one behind its cap.
    ``right``: as if FMP had it right; ``past_right``: its history too; ``sound``: so many of the
    oldest statements; ``money``: theirs, ``rate`` to the dollar. ``row_right``: so is the trailing row,
    as Sumitomo's always is. ``nameless``: FMP's quote says what the share trades in, its profile not.
    ``ordinary``: so many of the oldest statements count Sumitomo's ordinary shares, as the real ones up to
    2025 do. ``behind``: FMP's history stands on so many times the true count instead. ``meanwhile``: what
    happens while the trailing row is being read."""
    from test_soc_deepcheck import _FMP, _QEND, _CorporateActions, _served, _wire

    off = co.cap / co.right                                # FMP's count over the true one
    stated = [co.shares * (off if co is JINKO and not right and n >= sound else 1.0) for n in range(8)]
    stated = [count * (0.6 if n < ordinary else 1.0) for n, count in enumerate(stated)]
    past = co.right * (behind or (1.0 if (right if past_right is None else past_right) else off))
    ends = [{"date": d, "reportedCurrency": money, "period": f"Q{int(d[5:7]) // 3}"} for d in _QEND[-8:]]
    days = [(date.fromisoformat(_QEND[-8]) + timedelta(days=n)).isoformat() for n in range(-30, 700)]
    profile = co.row(co.right if right else None)
    quote = {"symbol": co.symbol, "marketCap": profile["marketCap"], "price": co.price}
    if nameless:
        quote["currency"] = profile.pop("currency")
    fmp = _FMP(
        cashflow=[{**end, "commonStockRepurchased": -co.right * rate / 200,
                   "netCommonStockIssuance": -co.right * rate / 200, "freeCashFlow": 2e9} for end in ends],
        income=[{**end, "weightedAverageShsOut": count, "weightedAverageShsOutDil": count,
                 "netIncome": 1.5e9} for end, count in zip(ends, stated)],
        profile=[profile], ratios=[], quote=quote,
        hist=[{"symbol": co.symbol, "date": d, "marketCap": past} for d in days])

    async def _closes(*a, **k):
        return [{"date": d, "close": co.price} for d in days]

    async def _trailing(*a, **k):
        if meanwhile is not None:
            await meanwhile()
        return [{"marketCap": (co.right if right or row_right or co is SUMITOMO else co.cap) * rate}]

    async def _nothing_to_correct(*a, **k):                # its own SEC check, not this one
        return {}, False

    fmp.get_historical_prices, fmp.get_key_metrics_ttm = _closes, _trailing
    svc = _wire(fmp, _CorporateActions())
    monkeypatch.setattr(svc, "_verify_buybacks", _nothing_to_correct)
    return await _served(svc, co.symbol, monkeypatch)


async def _payout(monkeypatch, co, **how):
    card, writes = await _payout_card(monkeypatch, co, **how)
    bars = [round(point.buyback_yield, 1) for point in card.data_points]
    return bars, round(card.summary.buyback_yield, 1), len(writes)


@pytest.mark.asyncio
@every_company
async def test_the_payout_card_and_its_older_quarters(monkeypatch, co):
    wiring._switched_off(monkeypatch)
    bars, now, _ = await _payout(monkeypatch, co)
    assert now != 2.0 and len(bars) == 8 and 2.0 not in bars, "2% of its value every year"
    _service(monkeypatch, co)
    bars, now, writes = await _payout(monkeypatch, co)
    assert (now, writes) == (2.0, 1) and bars == [2.0] * 8
    assert bars == (await _payout(monkeypatch, co, right=True))[0]

    service = _service(monkeypatch, co, fail=SECUnavailableException("503"))
    *_, writes = await _payout(monkeypatch, co)
    assert writes == 0 and service._records == {}, "shown on FMP's figures, never stored"


@pytest.mark.asyncio
@pytest.mark.parametrize("co, money, rate", [(SUMITOMO, "JPY", 162.6), (JINKO, "CNY", 6.67)], ids=["SMFG", "JKS"])
async def test_the_payout_card_of_a_company_that_reports_in_its_own_currency(monkeypatch, co, money, rate):
    """The card turns the cap into yen with FMP's two caps, one over the other. That is no exchange rate
    while one of them alone is on the wrong count: 138 yen to the dollar, and every yield a fifth too high."""
    wiring._switched_off(monkeypatch)
    before = await _payout(monkeypatch, co, money=money, rate=rate)
    assert before[1] == (2.0 if co is SUMITOMO else 8.0), "Sumitomo's two faults cancelled out"
    _service(monkeypatch, co)
    for how in ({}, {"nameless": True}, {"row_right": True}, {"right": True}):
        assert await _payout(monkeypatch, co, money=money, rate=rate, **how) == ([2.0] * 8, 2.0, 1), how


@pytest.mark.asyncio
@pytest.mark.parametrize("ordinary", [5, 6])
async def test_sumitomos_older_quarters_whose_statements_count_ordinary_shares(monkeypatch, ordinary):
    """Such a count says nothing about a cap of US shares. That FMP struck it on the count it has wrong
    today does; with any other count behind it the cap stands."""
    _service(monkeypatch, SUMITOMO)
    how = dict(money="JPY", rate=162.6, ordinary=ordinary)
    assert await _payout(monkeypatch, SUMITOMO, **how) == ([2.0] * 8, 2.0, 1)
    assert await _payout(monkeypatch, SUMITOMO, past_right=True, **how) == ([2.0] * 8, 2.0, 1)
    bars, now, _ = await _payout(monkeypatch, SUMITOMO, behind=1.4, **how)
    assert (bars, now) == ([1.4] * (ordinary + 1) + [2.0] * (7 - ordinary), 2.0), "2% of a cap 1.4 times as large"


@pytest.mark.asyncio
async def test_the_payout_card_uses_one_count_from_start_to_end(monkeypatch):
    """The filing can be read while the card is being built, after its cap was taken from FMP and before
    the exchange rate: all of it stays on FMP's figures then, and is not stored."""
    how = dict(money="JPY", rate=162.6)
    wiring._switched_off(monkeypatch)
    bars, now, _ = await _payout(monkeypatch, SUMITOMO, **how)
    service = _service(monkeypatch, SUMITOMO)
    service._retry_at.update({("SMFG", undated): float("inf") for undated in (True, False)})

    async def _the_filing_is_read():
        service._retry_at.clear()
        await _ask(service, SUMITOMO)

    assert await _payout(monkeypatch, SUMITOMO, meanwhile=_the_filing_is_read, **how) == (bars, now, 0)
    assert service.peek("SMFG") and await _payout(monkeypatch, SUMITOMO, **how) == ([2.0] * 8, 2.0, 1)


@pytest.mark.asyncio
@every_company
async def test_the_payout_card_once_fmp_has_the_count_right_but_not_its_history(monkeypatch, co):
    """FMP never corrects a day's market cap. The statements are right by then: not multiplied again."""
    await _known(monkeypatch, co)
    bars, now, _ = await _payout(monkeypatch, co, right=True, past_right=False)
    assert (bars, now) == ([2.0] * 8, 2.0)


@pytest.mark.asyncio
@every_company
async def test_the_payout_cards_own_share_counts(monkeypatch, co):
    """FMP's statements count JinkoSolar's shares as wrong as its market cap does, but such a company's
    are not wrong in every quarter: RERE's went from 242M to 362M and nothing had happened."""
    _service(monkeypatch, co)
    for how in ({}, {"sound": 3}, {"right": True}):
        card, _ = await _payout_card(monkeypatch, co, **how)
        assert {point.shares_outstanding for point in card.data_points} == {round(co.shares / 1e6, 2)}, how
        assert card.summary.share_count_change == 0 and card.summary.share_count_change_known, how


@pytest.mark.parametrize("us_shares, count", [(True, 1_400), (False, 1_000)])
def test_a_quarter_in_other_terms_is_rebuilt_for_a_foreign_company_alone(us_shares, count):
    """A US company whose class FMP leaves out can have split its shares: its old counts are another thing."""
    from app.services.signal_of_confidence_service import SignalOfConfidenceService as Card

    counted = WholeCount(1_000e6, (CountedClass(1_400e6, False),), us_shares=us_shares)
    caps = {"2025-12-31": 50.0 * 1_000e6, "2026-12-31": 50.0 * 1_400e6}
    out = Card._recounted_market_caps(caps, {"2025-12-31": 700e6, "2026-12-31": 1_400e6},
                                      dict.fromkeys(caps, 50.0), 1_400e6, "TEST", counted)
    assert out == {"2025-12-31": pytest.approx(50.0 * count * 1e6), "2026-12-31": 50.0 * 1_400e6}


@pytest.mark.asyncio
async def test_a_us_companys_older_quarters_are_judged_by_fmps_count_as_before(monkeypatch):
    from app.services.signal_of_confidence_service import SignalOfConfidenceService as Card

    asked, recount = [], Card._recounted_market_caps

    def _spy(caps, counts, closes, shares_now, *a):
        asked.append((shares_now, set(counts.values())))
        return recount(caps, counts, closes, shares_now, *a)
    monkeypatch.setattr(Card, "_recounted_market_caps", staticmethod(_spy))
    install(monkeypatch, wiring._page())
    card, _ = await wiring._payout(monkeypatch, wiring._SHORT)
    assert asked == [(pytest.approx(752e6), {851e6})] and card.summary.buyback_yield > 0


# ── the health check ────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("money", ["USD", "CNY"])
async def test_the_altman_z_of_a_company_counted_twice_over(monkeypatch, money):
    """The company of the other suite as a foreign one: two ordinary shares to a US share, and FMP
    counts the ordinary ones. $170.4B, not $85.2B, and no statement that gives it away."""
    own = wiring._profile
    monkeypatch.setattr(wiring, "_profile", lambda cap: own(cap, isAdr=True, country="JP"))
    paper = cover_html([((None, ""), 2 * 852e6)], symbol="TWO",
                       security="American Depositary Shares, each representing two ordinary shares")
    install(monkeypatch, paper)
    repaired, *_, stamp = await wiring._health(monkeypatch, 2 * wiring._WHOLE, money)
    right, *_ = await wiring._health(monkeypatch, wiring._WHOLE, money)
    assert repaired == right and stamp != wiring.hc.CALENDAR_UNKNOWN
    wiring._switched_off(monkeypatch)
    before, *_ = await wiring._health(monkeypatch, 2 * wiring._WHOLE, money)
    assert {name for name in before if before[name] != repaired[name]} == {"altman_z_score"}


@pytest.mark.asyncio
@pytest.mark.parametrize("co, pe", [(BEONE, 57.0), (SUMITOMO, 13.8), (JINKO, 20.0)], ids=lambda v: getattr(v, "symbol", ""))
async def test_the_pe_of_the_health_check_is_the_price_cards(monkeypatch, co, pe):
    """It printed FMP's own: 68.2 for BeOne, beside 57.0 on the other card."""
    from test_health_check_deepcheck_altman import _FakeFMP, _Lookup

    await _known(monkeypatch, co)
    (ratios, metrics), money = _TRAILING[co.symbol], _MONEY[co.symbol]
    monkeypatch.setitem(wiring._RATE, money, 1.0)
    svc = hc.HealthCheckService.__new__(hc.HealthCheckService)
    svc.supabase, svc.fmp = None, _FakeFMP({
        **wiring._health_answers(co.cap, money), "get_company_profile": co.row(),
        "get_ratios_ttm": [dict(ratios)], "get_key_metrics_ttm": [dict(metrics)]})
    monkeypatch.setattr(hc, "get_sector_benchmark_lookup", lambda: _Lookup())
    response, _ = await svc._build_health_check(co.symbol)
    assert {m.type: round(m.value, 1) for m in response.metrics}["pe_ratio"] == pe


# ── the research report ─────────────────────────────────────────────────────


#: What FMP's trailing figures are multiplied by, beside Sumitomo's, which are right.
_UP = BEONE.right / 44_755_837_771                # the cap in BeOne's row
_MOVED = {
    "SMFG": {},
    "ONC": {"marketCap": _UP, "priceToSalesRatioTTM": _UP, "priceToFreeCashFlowRatioTTM": _UP,
            "priceToBookRatioTTM": _UP * 0.70756, "priceToEarningsRatioTTM": _UP * 0.71487,
            "earningsYieldTTM": 1 / (_UP * 0.71487), "enterpriseValueTTM": 1.18802,
            "enterpriseValueMultipleTTM": 1.18802},
    "JKS": dict.fromkeys(("marketCap", "priceToSalesRatioTTM", "priceToBookRatioTTM"),
                         JINKO.right / JINKO.cap),
}


def _collected(co):
    ratios, metrics = _TRAILING[co.symbol]
    out = col.CollectedTickerData(ticker=co.symbol, persona_key="warren_buffett", profile=co.row())
    out.quote = {"symbol": co.symbol, "price": co.price, "marketCap": co.cap}
    out.income_q = statement(co.stated, reportedCurrency=_MONEY[co.symbol])
    out.ratios_ttm, out.focal_km_ttm = [dict(ratios)], dict(metrics)
    return out


@pytest.mark.asyncio
@every_company
async def test_the_report(monkeypatch, co):
    _service(monkeypatch, co)
    out = _collected(co)
    await col._count_every_share_class(out)
    assert out.profile["marketCap"] == out.quote["marketCap"] == pytest.approx(co.right)
    # Its insiders' percentages divide by this one.
    assert ff.company_count(out.quote, out.profile) == pytest.approx(co.shares)
    for row, sent in zip((out.ratios_ttm[0], out.focal_km_ttm), _TRAILING[co.symbol]):
        assert row == {key: pytest.approx(value * _MOVED[co.symbol].get(key, 1), rel=1e-4)
                       for key, value in sent.items()}
    assert out.degraded_sections == []
    (line,) = [x for x in col.build_financial_context(out).splitlines() if "Market Cap" in x]
    right = _collected(co)
    right.profile = co.row(co.right)
    assert line in col.build_financial_context(right).splitlines()

    _service(monkeypatch, co, fail=SECUnavailableException("503"))
    out = _collected(co)
    await col._count_every_share_class(out)
    assert out.profile["marketCap"] == co.cap and out.degraded_sections == ["share_count:transient"]


def _past_figures(out):
    """What the report shows of past years, of FMP's rows for two years and for a quarter of each."""
    for suffix, period in (("", "FY"), ("_q", "Q4")):
        for name, fields in {
            "income": {"revenue": 9e9, "operatingIncome": 1e9, "ebitda": 2e9, "netIncome": 8e8},
            "balance": {"totalAssets": 2e10, "totalLiabilities": 1e10, "totalStockholdersEquity": 1e10,
                        "totalCurrentAssets": 8e9, "totalCurrentLiabilities": 5e9, "retainedEarnings": 3e9},
            "cash_flow": {"freeCashFlow": 7e8},
            "key_metrics": {"marketCap": 9e9, "enterpriseValue": 1.1e10},
            "ratios": {"priceToEarningsRatio": 11.0, "priceToBookRatio": 0.9, "priceToSalesRatio": 1.0,
                       "netProfitMargin": 0.09, "revenuePerShare": 12.0},
        }.items():
            setattr(out, name + suffix, [
                {"date": f"{year}-12-31", "calendarYear": str(year), "period": period, **fields}
                for year in (2025, 2024)])
    return {key: (len(past["annual"]), len(past["quarterly"]))
            for key, past in col._build_fundamentals_history(out).items()}


@pytest.mark.asyncio
@every_company
async def test_past_years_on_fmps_wrong_count_are_left_out(monkeypatch, co):
    """Where FMP converted twice, its past market caps are off as well. Beside today's repaired
    multiples they would tell of a jump that never was, in the chart and in the written part. A P/E
    is FMP's today too, and BeOne's and Sumitomo Mitsui's past statements have the right count."""
    _service(monkeypatch, co)
    as_sent, out = _past_figures(_collected(co)), _collected(co)
    await col._count_every_share_class(out)
    on_the_cap = {"pb", "ps", "pfcf", "ev_ebitda", "altman_z"}
    assert as_sent.keys() >= on_the_cap | {"pe", "earnings_yield", "net_margin"}
    gone = on_the_cap if co is JINKO else set()
    assert _past_figures(out) == {key: n for key, n in as_sent.items() if key not in gone}


class _Anything:
    """Something the report's first round asks: an FMP client, or a service. It notes what it was asked
    for, and whether the app knew the company's own share count by then."""

    def __init__(self, asked, **answers):
        self._asked, self._answers = asked, answers

    def __getattr__(self, name):
        async def _answer(ticker=None, *args, **kwargs):
            await asyncio.sleep(0)
            self._asked.append((name, css.get_company_shares_service().peek("ONC") is not None))
            answer = self._answers.get(name, (None, []) if name.endswith("_with_status") else None)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return _answer


#: What divides by the company's share count, and so waits for it.
_WAITS = {"get_holders_with_status", "get_signal_of_confidence", "get_health_snapshot_with_status",
          "get_valuation_snapshot_with_status", "get_fair_value"}


async def _first_round(monkeypatch, **answers):
    """The report's own first round, with a stand-in for every source."""
    asked = []
    fmp = _Anything(asked, **{"get_company_profile": BEONE.row(),
                              "get_income_statement": statement(BEONE.stated), **answers})
    service = lambda *args, **kwargs: _Anything(asked)  # noqa: E731
    for module, name in (
            ("analyst_service", "AnalystService"), ("holders_service", "HoldersService"),
            ("profitability_snapshot_service", "get_profitability_snapshot_service"),
            ("health_snapshot_service", "get_health_snapshot_service"),
            ("growth_snapshot_service", "get_growth_snapshot_service"),
            ("profit_power_service", "get_profit_power_service"),
            ("valuation_snapshot_service", "get_valuation_snapshot_service"),
            ("revenue_breakdown_service", "get_revenue_breakdown_service"),
            ("signal_of_confidence_service", "get_signal_of_confidence_service"),
            ("earnings_service", "get_earnings_service"),
            ("dcf_fair_value_service", "get_dcf_fair_value_service")):
        monkeypatch.setattr(f"app.services.{module}.{name}", service)
    monkeypatch.setattr("app.integrations.finra_short_interest.get_short_interest", service().get_short_interest)
    monkeypatch.setattr(settings, "DCF_ENABLED", True)
    collector = col.TickerReportDataCollector.__new__(col.TickerReportDataCollector)
    collector.fmp = fmp
    monkeypatch.setattr(col, "price_source", lambda owner: fmp)
    monkeypatch.setattr(col, "_growth_chart_with_status", service().get_growth)
    for later in ("_fetch_macro_indicators", "_fetch_fred_indicators", "_fetch_dependent"):
        monkeypatch.setattr(collector, later, getattr(service(), later))
    out = col.CollectedTickerData(ticker="ONC", persona_key="warren_buffett")
    await collector._fetch_all(out)
    return out, asked


@pytest.mark.asyncio
async def test_the_reports_cards_wait_for_the_count_and_nothing_else_does(monkeypatch):
    """Built at the same time, its Holders part would have had BeOne's chief executive at 0.54% under
    the right market cap, in a report somebody paid for."""
    service, waits = _service(monkeypatch, BEONE), []
    ask = service.company_rows

    async def _noted(*args, **kwargs):
        waits.append(kwargs["wait"])
        return await ask(*args, **kwargs)

    monkeypatch.setattr(service, "company_rows", _noted)
    out, asked = await _first_round(monkeypatch)
    assert {name for name, known in asked if known} == _WAITS | {"_fetch_dependent"}
    names = [name for name, _ in asked]
    assert names.count("get_company_profile") == 1 and names.count("get_income_statement") == 2
    await col._count_every_share_class(out)
    assert out.profile["marketCap"] == pytest.approx(BEONE.right) and waits == [10.0, 10.0]
    assert not [reason for reason in out.degraded_sections if "share_count" in reason]


@pytest.mark.asyncio
async def test_a_report_whose_cards_are_on_fmps_count_goes_to_its_buyer_only(monkeypatch):
    """The filing came through a moment after they were built: the market cap is right, they are not."""
    service = _service(monkeypatch, BEONE, fail=SECUnavailableException("503"))
    out, asked = await _first_round(monkeypatch)
    assert not [name for name, known in asked if known] and _WAITS < {name for name, _ in asked}
    service._client.fail = None
    service._retry_at.clear()
    await col._count_every_share_class(out)
    assert out.profile["marketCap"] == pytest.approx(BEONE.right)
    assert "share_count:transient" in out.degraded_sections


@pytest.mark.asyncio
async def test_a_report_that_is_given_up_leaves_nothing_waiting(monkeypatch):
    service = _service(monkeypatch, BEONE, gate=asyncio.Event())
    service._loaded, others = True, asyncio.all_tasks()
    report = asyncio.ensure_future(_first_round(monkeypatch))
    while not (service._inflight or report.done()):
        await asyncio.sleep(0)
    report.cancel()
    with pytest.raises(asyncio.CancelledError):
        await report
    await asyncio.sleep(0)
    (reading,) = asyncio.all_tasks() - others             # the next page's answer
    assert reading is service._inflight["ONC"] and reading.cancel()


@pytest.mark.asyncio
async def test_a_failed_read_costs_a_report_no_more_than_before(monkeypatch):
    """The count is asked for with two of its reads in hand, and must not fail with them: without the
    quarterly statements there still is a report, and without a profile it says why there is none."""
    _service(monkeypatch, BEONE, fmp=FakeFmp(statement(BEONE.stated)))
    out, asked = await _first_round(monkeypatch, get_income_statement=FMPUnavailableException("503"))
    assert out.income_q == [] and out.cards_on_checked_count
    assert {name for name, known in asked if known} == _WAITS | {"_fetch_dependent"}
    with pytest.raises(FMPUnavailableException, match="out of order"):
        await _first_round(monkeypatch, get_company_profile=FMPUnavailableException("out of order"))


@pytest.mark.asyncio
async def test_the_quote_of_a_foreign_company_with_a_class_left_out_follows(monkeypatch):
    """Its Holders build divides by the filing's count as well. Without the quote the two differed, and
    the report of Hesai went to its buyer only."""
    _hesai(monkeypatch)
    out = col.CollectedTickerData(ticker="HSAI", persona_key="warren_buffett", profile=dict(_HESAI))
    out.quote, out.income_q = {k: _HESAI[k] for k in ("symbol", "price", "marketCap")}, _HESAIS_STATEMENT
    await col._count_every_share_class(out)
    assert out.quote["marketCap"] == out.profile["marketCap"] == pytest.approx(_HESAI_WHOLE)
    assert not out.past_caps_off and out.degraded_sections == []


@pytest.mark.asyncio
async def test_the_report_of_a_us_company_keeps_its_quote_and_its_past_years(monkeypatch):
    """The Holders build of the same pass divides by the count in the quote. Restated here alone, the
    two differ by the class left out, and a good report would go to its buyer only."""
    def collected():
        return wiring._collected(
            quote={"symbol": "TWO", "price": wiring._PRICE, "marketCap": wiring._SHORT})

    install(monkeypatch, wiring._page())
    out = collected()
    sent = out.quote
    await col._count_every_share_class(out)
    assert out.profile["marketCap"] == pytest.approx(wiring._WHOLE) and out.quote is sent
    assert _past_figures(out) == _past_figures(collected()) and "pb" in _past_figures(out)


# ── the Holders tab, and the same people in the report ──────────────────────


class _Foreign(_Adr):
    """One of the companies in the Holders suite's harness, where every ticker is ACME. Pat holds
    ``held`` ordinary shares, ``ratio`` to a US share; the funds' filings are FMP's own sums."""

    def __init__(self, co, ratio, held, percent, shares):
        super().__init__([(ago, co.price / ratio, co.price) for ago in (20, 50, 90)], co.price,
                         co.cap / co.price, held)
        self.co, self.count = co, shares / percent * 100   # what FMP divides a fund's shares by
        self.summary.update(ownershipPercent=percent, numberOf13Fshares=shares)
        self.quote.update(country=co.country, cik=co.cik)

    async def get_shares_float(self, t):
        return dict(FLOATS[self.co.symbol])


def _as_acme(monkeypatch, co, **kwargs):
    """The company's paper, under the harness's ticker."""
    paper = co.paper()
    (page,) = paper.pop("pages")
    assert page.count(f">{co.symbol}<") == 1
    return install(monkeypatch, sec=FakeSec(page.replace(f">{co.symbol}<", ">ACME<"), **{**paper, **kwargs}),
                   clock=Clock(_NEW_YEAR), fmp=FakeFmp(statement(co.stated)))


def _beone():
    return _Foreign(BEONE, 13, 5_697_649, 32.9081, 36_717_490)


def test_beones_chief_executive_holds_a_share_of_the_whole_company(monkeypatch):
    """5,697,649 ordinary shares are 438,281 US shares: 0.38% of the company, not 0.54%."""
    wiring._switched_off(monkeypatch)
    (before, dollars), reports, *_ = _pat_everywhere(monkeypatch, _beone())
    assert before == 0.5448 and [percent for percent, _ in reports] == [pytest.approx(0.5448, abs=1e-4)] * 2

    sec = _as_acme(monkeypatch, BEONE)._client
    page, reports, degraded, answer = _pat_everywhere(monkeypatch, _beone())
    assert page == (0.3837, dollars) and round(dollars, 1) == 200.7 and degraded == []
    assert reports == [(pytest.approx(0.3837, abs=1e-4), "$200.7M")] * 2
    assert answer.shareholder_breakdown.institutions_percent == 32.9, "FMP's own count was right there"
    assert sec.kinds() == ["submissions", "page"], "the tab finds the paper by itself, once"


def test_a_report_of_a_company_nobody_has_opened_finds_the_paper_itself(monkeypatch):
    """Its quote is read before the filing is, and the percentages divide by the quote's count."""
    _as_acme(monkeypatch, BEONE)
    fmp = _beone()
    assert _in_the_report(_report(monkeypatch, fmp, None, adr=True))["Pat"][1:] == (
        pytest.approx(0.3837, abs=1e-4), "$200.7M")


def test_sumitomos_funds_are_no_longer_made_smaller(monkeypatch):
    """FMP's 2.18% was right. Beside 7.58B shares it looked like a share of too few, and was cut."""
    fmp = _Foreign(SUMITOMO, 1, 1_000_000, 2.1799, 138_397_169)
    wiring._switched_off(monkeypatch)
    assert _with_the_real_looks(monkeypatch, fmp)[1] == 1.8
    _as_acme(monkeypatch, SUMITOMO)
    _, funds, _, degraded, _ = _with_the_real_looks(monkeypatch, fmp)
    assert funds == 2.2 and degraded == []
    # Its insiders, once the 1.2 ordinary shares of a US share are written down for it.
    monkeypatch.setitem(common._ADS_KNOWN, "ACME", (1.2, _day(200)))
    people, *_ = _with_the_real_looks(monkeypatch, _Foreign(SUMITOMO, 1, 120_000_000, 2.1799, 138_397_169))
    assert people["Pat"][0] == round(100e6 / SUMITOMO.shares * 100, 4)


def test_percentages_on_an_unchecked_count_are_kept_by_nobody(monkeypatch):
    """Without this a Holders tab built while SEC is down said 0.54% for a day."""
    _as_acme(monkeypatch, BEONE, fail=SECUnavailableException("503"))
    page, _, degraded, answer = _pat_everywhere(monkeypatch, _beone())
    assert page[0] == 0.5448 and degraded == ["Share count"]
    out = col.CollectedTickerData(ticker="ACME", persona_key="warren_buffett", profile={})
    col._settle_holders_result(out, (answer, degraded), "ACME")
    assert out.degraded_sections == ["holders_response:Share count"], "nor is a report made of it"


@pytest.mark.parametrize("fields", [{"isAdr": False, "country": "US"}, {"country": "US"}, {}])
def test_the_holders_tab_of_a_us_company_asks_nobody(monkeypatch, fields):
    sec = _as_acme(monkeypatch, BEONE)._client
    fmp = _Adr(adr=False)
    fmp.quote.update(cik="0000320193", **fields)
    assert _pat_everywhere(monkeypatch, fmp, adr=False)[0] == (8.0, 800.0) and sec.calls == []


def test_a_foreign_company_fmp_does_not_mark_as_an_adr_is_asked_about_too(monkeypatch):
    sec = _as_acme(monkeypatch, BEONE)._client
    fmp = _beone()
    del fmp.quote["isAdr"]
    _with_the_real_looks(monkeypatch, fmp)
    assert sec.kinds() == ["submissions", "page"]
