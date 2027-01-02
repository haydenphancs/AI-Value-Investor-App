"""When the filing is read for a share class left out, what is remembered, and what a failure does
(`company_shares_service`, 2026-12-25). SEC, the table and the price service are stand-ins.

The rule itself is in test_share_classes.py. Here: SEC is asked about few companies, once; a read
that fails or takes long changes no figure and is never kept as an answer.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest

from app.config import settings
from app.integrations import sec_edgar
from app.integrations.sec_edgar import (
    SECEdgarClient,
    SECEdgarDocumentTooLargeException,
    SECRateLimitException,
    SECUnavailableException,
)
from app.services import company_shares_service as css
from app.utils import share_classes as sc
from app.utils.share_classes import CountedClass, WholeCount

from _share_class_fakes import (
    CLASS_A, CLASS_B, NOW, Clock, FakePrices, FakeSec, FakeTable, cover_html, genuine_page, install,
    one_class, settled_writes, statement, two_classes,
)

_CIK = "0001090727"
_SHORT, _ALL = 752e6, 852e6


def _profile(count=_SHORT, symbol="TWO", price=100.0, **fields):
    return {"symbol": symbol, "price": price, "mktCap": count * price, "cik": _CIK, **fields}


def _page(**kwargs):
    return two_classes(100e6, _SHORT, **kwargs)


async def _ask(service, *, count=_SHORT, stated=851e6, end="2026-09-30", symbol="TWO", **kwargs):
    return await service.company_rows(
        symbol, profile=_profile(count, symbol), statements=statement(stated, end), **kwargs)


def _cap(rows):
    return round(rows.profile["mktCap"] / 1e9, 1)


# ── the ordinary path ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_what_the_apps_own_sec_client_is_asked_for(monkeypatch):
    """Every other test here answers for the client. This one is the client, over a stand-in for
    the network: two small reads, and a third only for an old count of one class."""
    asked = []

    def _answer(request):
        path = request.url.path
        asked.append(f"{request.url.host}{path}")
        if path.startswith("/submissions/"):
            return httpx.Response(200, json={"filings": {"recent": {
                "accessionNumber": ["0001090727-26-000101", "0001090727-26-000100"],
                "form": ["8-K", "10-Q"], "filingDate": ["2026-11-09", "2026-11-05"]}}})
        if path.endswith("/R1.htm"):
            old = "0001090728" in cik
            return httpx.Response(200, text=one_class(396.3e6) if old else genuine_page("UPS"))
        return httpx.Response(200, json={"units": {"shares": [
            {"end": day, "val": count, "form": "10-Q"} for day, count in (
                ("2026-02-18", 327.7e6), ("2026-05-04", 330e6), ("2026-07-29", 394.1e6))]}})

    monkeypatch.setattr(settings, "SEC_EDGAR_BASE_URL", "https://data.sec.gov")
    monkeypatch.setattr(settings, "SEC_EDGAR_MAX_RPS", 1000.0)
    monkeypatch.setattr(sec_edgar, "_circuit_open_until", 0.0)
    monkeypatch.setattr(sec_edgar, "_next_request_at", 0.0)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_answer)) as http:
        monkeypatch.setattr(sec_edgar, "_client", http)
        service = install(monkeypatch, sec=SECEdgarClient())
        cik = "0001090727"
        rows = await service.company_rows(
            "UPS", profile=_profile(751_657_335, "UPS"), statements=statement(851e6))
        assert rows.settled and _cap(rows) == 85.1
        assert asked == [
            "data.sec.gov/submissions/CIK0001090727.json",
            "www.sec.gov/Archives/edgar/data/1090727/000109072726000100/R1.htm"]

        asked.clear()
        cik = "0001090728"
        rows = await service.company_rows(
            "ONE", profile=_profile(317.9e6, "ONE", cik=cik), statements=statement(394e6))
        assert rows.settled and _cap(rows) == 39.6
        assert asked == [
            "data.sec.gov/submissions/CIK0001090728.json",
            "www.sec.gov/Archives/edgar/data/1090728/000109072726000100/R1.htm",
            "data.sec.gov/api/xbrl/companyconcept/CIK0001090728/dei/"
            "EntityCommonStockSharesOutstanding.json"]


@pytest.mark.asyncio
async def test_a_short_count_is_checked_once_and_remembered(monkeypatch):
    service = install(monkeypatch, genuine_page("UPS"))
    profile = _profile(751_657_335, "UPS", 115.23)
    assert service.quote_row(profile) is profile, "nobody has asked yet: a list never does"

    rows = await service.company_rows("UPS", profile=profile, statements=statement(851e6))
    assert rows.settled and rows.profile["mktCap"] == pytest.approx(851_469_372 * 115.23)
    assert service._client.kinds() == ["submissions", "page"]
    assert service._client.calls[1] == ("page", _CIK, "0009999999-26-000100", "R1.htm")

    again = await service.company_rows("UPS", profile=profile, statements=statement(851e6))
    assert again.profile == rows.profile and len(service._client.calls) == 2
    assert service.quote_row(profile)["mktCap"] == rows.profile["mktCap"], "now a list knows"
    assert service.quote_row({"price": 115.23, "marketCap": profile["mktCap"]}, "ups")[
        "marketCap"] == rows.profile["mktCap"]


@pytest.mark.asyncio
@pytest.mark.parametrize("count, stated", [(852e6, 851e6), (752e6, 752e6), (752e6, 700e6), (752e6, 767e6)])
async def test_a_company_whose_count_holds_up_costs_nothing(monkeypatch, count, stated):
    table = FakeTable()
    service = install(monkeypatch, _page(), table=table)
    profile = _profile(count)
    ratios, metrics = {"priceToSalesRatioTTM": 1.0}, {"marketCap": 1.0}
    rows = await service.company_rows("TWO", profile=profile, ratios=ratios, key_metrics=metrics,
                                      statements=statement(stated))
    assert rows.profile is profile and rows.ratios is ratios and rows.key_metrics is metrics
    assert rows.settled and service._client.calls == [] and table.reads == 0


@pytest.mark.asyncio
async def test_without_a_statement_the_trailing_rows_give_the_count(monkeypatch):
    service = install(monkeypatch, _page())
    rows = await service.company_rows(
        "TWO", profile=_profile(), key_metrics={"marketCap": 75.2e9},
        ratios={"priceToSalesRatioTTM": 1.0, "revenuePerShareTTM": 88.36,
                "priceToEarningsRatioTTM": 15.0})
    assert _cap(rows) == 85.2 and rows.key_metrics["marketCap"] == pytest.approx(85.2e9)
    assert rows.ratios["priceToSalesRatioTTM"] == pytest.approx(852 / 752)
    assert rows.ratios["priceToEarningsRatioTTM"] == 15.0


@pytest.mark.asyncio
async def test_a_row_repaired_before_is_judged_on_fmps_own_cap(monkeypatch):
    service = install(monkeypatch, _page())
    first = await _ask(service)
    second = await service.company_rows("TWO", profile=first.profile, statements=statement(851e6))
    assert second.profile == first.profile, "a cap is never topped up twice"


@pytest.mark.asyncio
async def test_with_no_contact_for_sec_the_check_is_off(monkeypatch):
    service = install(monkeypatch, _page())
    monkeypatch.setattr(settings, "SEC_EDGAR_USER_AGENT", "")
    rows = await _ask(service)
    await service.load()
    assert _cap(rows) == 75.2 and rows.settled
    assert service._client.calls == [] and service._supabase.reads == 0


@pytest.mark.asyncio
async def test_a_company_that_does_not_file_with_sec_is_never_looked_up(monkeypatch):
    service = install(monkeypatch, _page())
    for cik in (None, "", "n/a", 0):
        rows = await service.company_rows(
            "TWO", profile=_profile(cik=cik), statements=statement(851e6))
        assert _cap(rows) == 75.2 and rows.settled
    assert service._client.calls == []
    # The statement names the filer when the profile does not.
    rows = await service.company_rows(
        "TWO", profile=_profile(cik=None), statements=statement(851e6, cik=_CIK))
    assert _cap(rows) == 85.2


# ── the figure is left out ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_class_nobody_can_place_leaves_the_cap_out_and_says_so(monkeypatch, caplog):
    service = install(monkeypatch, _page())
    with caplog.at_level(logging.INFO, logger=css.__name__):
        rows = await _ask(service, stated=800e6)
    assert rows.settled and rows.profile["mktCap"] is None
    assert sc.shares_beside_cap(rows.profile, _SHORT) is None
    line = next(r for r in caplog.records if "unclear" in r.getMessage())
    assert line.levelno == logging.WARNING and "sym=TWO" in line.getMessage()
    assert service.quote_row(_profile())["mktCap"] is None, "the lists leave it out as well"


@pytest.mark.asyncio
async def test_multiples_left_out_are_named_in_the_log_once_a_day(monkeypatch, caplog):
    """A "—" on a card has its reason in the log. Here nobody knows the whole company's value."""
    service, now = install(monkeypatch, _page()), css._utcnow()
    for days in (0, 0, 1):
        monkeypatch.setattr(css, "_utcnow", lambda: now + timedelta(days=days))
        with caplog.at_level(logging.WARNING, logger=css.__name__):
            rows = await service.company_rows(
                "TWO", profile=_profile(), statements=statement(800e6), key_metrics={"marketCap": 75.2e9},
                ratios={"priceToSalesRatioTTM": 1.0, "priceToEarningsRatioTTM": 15.0})
        assert rows.ratios == {"priceToSalesRatioTTM": None, "priceToEarningsRatioTTM": 15.0}
    told = [line for line in caplog.messages if "sym=TWO left out" in line]
    assert len(told) == 2 and all(line.endswith(": marketCap, priceToSalesRatioTTM") for line in told)


@pytest.mark.asyncio
async def test_a_class_with_its_own_ticker_is_valued_at_that_price(monkeypatch):
    page = cover_html([(CLASS_A, 201.6e6, "FOXA"), (CLASS_B, 220.2e6, "FOX")])
    prices = FakePrices(FOX=55.0)
    service = install(monkeypatch, page, prices=prices)
    rows = await _ask(service, count=201.6e6, stated=421e6, symbol="FOXA")
    assert rows.profile["mktCap"] == pytest.approx(201.6e6 * 100 + 220.2e6 * 55)
    assert prices.asked == [], "a price already in memory is never asked for"
    listed = service.quote_row(_profile(201.6e6, "FOXA"))
    assert listed["mktCap"] == rows.profile["mktCap"], "a list values it the same way"

    prices.cached.clear()
    assert service.quote_row(_profile(201.6e6, "FOXA"))["mktCap"] is None, "a list only looks"
    prices.live["FOX"] = 60.0
    rows = await _ask(service, count=201.6e6, stated=421e6, symbol="FOXA")
    assert rows.profile["mktCap"] == pytest.approx(201.6e6 * 100 + 220.2e6 * 60)
    assert prices.asked == [("FOX",)]

    prices.live.clear()
    rows = await _ask(service, count=201.6e6, stated=421e6, symbol="FOXA")
    assert rows.profile["mktCap"] is None, "never one class's price for the other"


# ── a read that fails, or takes long ────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    SECUnavailableException("503"), SECRateLimitException("429"), RuntimeError("bug")])
async def test_a_failed_read_changes_no_figure_and_is_tried_again_later(monkeypatch, caplog, error):
    sec = FakeSec(_page(), fail=error)
    service = install(monkeypatch, sec=sec)
    now = [1000.0]
    monkeypatch.setattr(css.time, "monotonic", lambda: now[0])
    with caplog.at_level(logging.WARNING, logger=css.__name__):
        rows = await _ask(service)
    assert _cap(rows) == 75.2 and rows.settled is False
    assert "sym=TWO" in caplog.text and type(error).__name__ in caplog.text

    sec.fail = None
    now[0] += css._RETRY_SECONDS - 1
    assert (await _ask(service)).settled is False and len(sec.calls) == 1, "SEC is not hammered"
    now[0] += 2
    rows = await _ask(service)
    assert _cap(rows) == 85.2 and rows.settled
    assert not service._retry_at


@pytest.mark.asyncio
async def test_a_slow_read_goes_on_without_the_page(monkeypatch, caplog):
    gate = asyncio.Event()
    service = install(monkeypatch, sec=FakeSec(_page(), gate=gate))
    with caplog.at_level(logging.WARNING, logger=css.__name__):
        rows = await _ask(service, wait=0.01)
    assert _cap(rows) == 75.2 and rows.settled is False and "the read goes on" in caplog.text
    gate.set()
    rows = await _ask(service)
    assert _cap(rows) == 85.2 and rows.settled and service._client.kinds() == ["submissions", "page"]


@pytest.mark.asyncio
async def test_many_readers_at_once_share_one_read(monkeypatch):
    service = install(monkeypatch, _page())
    answers = await asyncio.gather(*(_ask(service) for _ in range(8)))
    assert {_cap(r) for r in answers} == {85.2} and service._client.kinds() == ["submissions", "page"]
    assert service._inflight == {}


@pytest.mark.asyncio
async def test_a_reader_that_goes_away_does_not_stop_the_others(monkeypatch):
    gate = asyncio.Event()
    service = install(monkeypatch, sec=FakeSec(_page(), gate=gate))
    gone = asyncio.ensure_future(_ask(service))
    stays = asyncio.ensure_future(_ask(service))
    await asyncio.sleep(0.01)
    gone.cancel()
    gate.set()
    assert _cap(await stays) == 85.2
    with pytest.raises(asyncio.CancelledError):
        await gone


@pytest.mark.asyncio
async def test_a_failure_does_not_undo_what_is_remembered(monkeypatch):
    clock = Clock()
    sec = FakeSec(_page())
    service = install(monkeypatch, sec=sec, clock=clock)
    await _ask(service)
    clock.now += css.FRESH_FOR + timedelta(days=1)
    sec.fail = SECUnavailableException("503")
    rows = await _ask(service, end="2026-12-31")
    assert _cap(rows) == 85.2 and rows.settled, "it still describes FMP's row"
    clock.now += timedelta(days=180)
    monkeypatch.setattr(css.time, "monotonic", lambda: 1e9)
    assert _cap(await _ask(service, end="2026-12-31")) == 75.2, "but not for ever"


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", [None, {}, "x", [], {"price": "abc", "mktCap": []}, {"price": 1}])
@pytest.mark.parametrize("rows", [None, "x", [None], [{"date": 5}], {"date": "2026-09-30"}])
async def test_junk_never_raises(monkeypatch, profile, rows):
    service = install(monkeypatch, _page())
    got = await service.company_rows("TWO", profile=profile, ratios=rows, key_metrics=rows,
                                     statements=rows)
    assert got.profile == profile and got.ratios == rows
    assert service.quote_row(profile) is profile


@pytest.mark.asyncio
async def test_a_bug_in_here_never_costs_the_page(monkeypatch, caplog):
    service = install(monkeypatch, _page())
    monkeypatch.setattr(css, "whole_company_rows", lambda *a, **k: 1 / 0)
    with caplog.at_level(logging.ERROR, logger=css.__name__):
        rows = await _ask(service)
    assert _cap(rows) == 75.2 and rows.settled is False and "ZeroDivisionError" in caplog.text


# ── the filing ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("newest", [None, "<html></html>", SECEdgarDocumentTooLargeException("big", limit_bytes=1)])
async def test_a_filing_without_a_readable_cover_falls_back_to_the_one_before(monkeypatch, newest):
    service = install(monkeypatch, newest, _page())
    assert _cap(await _ask(service)) == 85.2
    record = service._records["TWO"]
    assert record.accession == "0009999999-26-000101" and record.form == "10-Q"


@pytest.mark.asyncio
@pytest.mark.parametrize("pages, reason", [((None, None), "no_cover_page"), ((), "no_filing")])
async def test_without_any_cover_fmps_figure_stands(monkeypatch, pages, reason):
    service = install(monkeypatch, *pages)
    rows = await _ask(service)
    assert _cap(rows) == 75.2 and rows.settled and service._records["TWO"].reason == reason


@pytest.mark.asyncio
@pytest.mark.parametrize("submissions", [
    None, [], {}, {"filings": None}, {"filings": {"recent": {}}},
    {"filings": {"recent": {"accessionNumber": "x", "form": [], "filingDate": []}}},
    {"filings": {"recent": {"accessionNumber": ["bad"], "form": ["10-Q"], "filingDate": ["2026"]}}},
])
async def test_an_odd_filing_list_is_no_filing(submissions):
    assert css._cover_filings(submissions) == []


def test_the_newest_report_is_taken_whatever_the_order():
    got = css._cover_filings({"filings": {"recent": {
        "accessionNumber": ["0000000001-26-000001", "0000000001-26-000002", "0000000001-26-000003"],
        "form": ["10-Q", "10-Q/A", "10-K"],
        "filingDate": ["2026-05-01", "2026-12-01", "2026-11-05"]}}})
    # An amendment often has a cover without counts, so it is never the one read.
    assert [(f.form, f.filed) for f in got] == [("10-K", date(2026, 11, 5)), ("10-Q", date(2026, 5, 1))]


_RISING = [("2026-02-18", 327.7e6), ("2026-04-29", 390.3e6), ("2026-07-29", 394.1e6)]


def test_only_the_counts_of_cover_pages_are_a_history():
    def entry(day, count, form="10-Q"):
        return {"end": day, "val": count, "form": form}

    assert css._earlier_counts({"units": {"shares": [
        entry("2026-07-29", 394.1e6), entry("2026-02-18", 327.7e6, "10-K"),
        entry("2026-03-02", 1.0, "S-3"), entry("2026-03-03", 2.0, None),
        entry("2026-05-05", 0), entry("2026-05-06", True), entry("2026-05-07", "3"),
        entry(None, 5), "x", None,
    ]}}) == [(date(2026, 2, 18), 327.7e6), (date(2026, 7, 29), 394.1e6)]
    for junk in (None, [], {}, {"units": []}, {"units": {"shares": None}}, {"units": {"USD": []}}):
        assert css._earlier_counts(junk) == []


@pytest.mark.asyncio
async def test_an_old_count_of_one_class_needs_the_history(monkeypatch):
    service = install(monkeypatch, one_class(396.3e6, dates=("Sep. 30, 2026", "Nov. 03, 2026")),
                      history=_RISING)
    rows = await _ask(service, count=317.9e6, stated=394.6e6, symbol="ONE")
    assert rows.profile["mktCap"] == pytest.approx(396.3e6 * 100)
    assert service._client.kinds() == ["submissions", "page", "history"]
    assert service._client.calls[2] == (
        "history", _CIK, "EntityCommonStockSharesOutstanding", "dei")


# NuScale's covers, newest first (class A, class B, the day they are counted on). Its one listed
# class is named above both, as on the genuine page; the classes have only their counts.
_SMR_COVERS = [(410_568_229, 19_332_018, "Oct. 30, 2026"), (410_389_522, 19_333_750, "Jul. 30, 2026"),
               (346_105_785, 19_375_371, "Apr. 30, 2026"), (318_603_143, 19_413_185, "Feb. 20, 2026"),
               (167_659_304, 130_817_571, "Oct. 31, 2025")]


def _smr_pages(covers=_SMR_COVERS):
    return [cover_html([(CLASS_A, a), (CLASS_B, b)], symbol="SMR",
                       security="Class A common stock, $0.0001 par value per share",
                       dates=("Sep. 30, 2026", day))
            for a, b, day in covers]


async def _ask_smr(service):
    return await _ask(service, count=298_177_938, stated=410_458_377, symbol="SMR")


@pytest.mark.asyncio
async def test_an_old_count_of_two_classes_is_shown_by_the_covers_of_a_year(monkeypatch):
    """SEC keeps no history of a company with two classes, so its earlier covers are read."""
    service = install(monkeypatch, *_smr_pages())
    rows = await _ask_smr(service)
    assert rows.profile["mktCap"] == pytest.approx(410_568_229 * 100) and rows.settled
    assert service._client.kinds() == ["submissions"] + ["page"] * 5
    record = service._records["SMR"]
    # The newest filing is the one the answer rests on, not the last one read.
    assert (record.reason, record.accession) == ("old_count", "0009999999-26-000100")
    await _ask_smr(service)
    assert len(service._client.calls) == 6, "remembered: the covers are read once"


@pytest.mark.asyncio
@pytest.mark.parametrize("covers, reads", [
    (_SMR_COVERS[:3], 3),                                                      # listed this year
    ([_SMR_COVERS[0], *[(200e6, 98e6, d) for _, _, d in _SMR_COVERS[1:]]], 5),  # as low before
])
async def test_without_that_year_fmps_figure_stands(monkeypatch, covers, reads):
    service = install(monkeypatch, *_smr_pages(covers))
    rows = await _ask_smr(service)
    assert rows.profile["mktCap"] == 298_177_938 * 100 and rows.settled
    assert service._records["SMR"].whole is None
    assert service._client.kinds() == ["submissions"] + ["page"] * reads


@pytest.mark.asyncio
async def test_covers_that_cannot_be_compared_are_left_out(monkeypatch):
    """No page, an unreadable count, another number of classes: three covers are left, enough."""
    pages = _smr_pages()
    odd = [None, cover_html([(CLASS_A, "about 1,000"), (CLASS_B, 5e6)], symbol="SMR"),
           cover_html([((None, ""), 9e6)], symbol="SMR")]
    for i, page in enumerate(odd):
        service = install(monkeypatch, *pages[:2], page, *pages[2:])
        rows = await _ask_smr(service)
        assert rows.profile["mktCap"] == pytest.approx(410_568_229 * 100), i


@pytest.mark.asyncio
async def test_covers_older_than_the_year_are_not_read(monkeypatch):
    pages = _smr_pages() + _smr_pages([(150e6, 131e6, "Jul. 31, 2025"), (140e6, 132e6, "Apr. 30, 2025")])
    service = install(monkeypatch, *pages)
    assert (await _ask_smr(service)).profile["mktCap"] == pytest.approx(410_568_229 * 100)
    assert service._client.kinds() == ["submissions"] + ["page"] * 5


@pytest.mark.asyncio
async def test_a_failed_cover_read_is_tried_again_and_nothing_is_remembered(monkeypatch):
    service = install(monkeypatch, *_smr_pages()[:3], SECUnavailableException("503"))
    rows = await _ask_smr(service)
    assert rows.profile["mktCap"] == 298_177_938 * 100 and rows.settled is False
    assert "SMR" not in service._records


@pytest.mark.asyncio
async def test_a_page_too_old_for_today_is_not_asked_for_its_history(monkeypatch):
    service = install(monkeypatch, one_class(396.3e6, dates=("Jun. 30, 2026", "Jul. 02, 2026")),
                      history=_RISING)
    rows = await _ask(service, count=317.9e6, stated=394.6e6, symbol="ONE")
    assert rows.profile["mktCap"] == 317.9e6 * 100 and rows.settled
    assert service._records["ONE"].reason == "cover_too_old"
    assert service._client.kinds() == ["submissions", "page"]


# ── asked again ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_fmps_figure_that_stands_is_not_checked_every_day(monkeypatch):
    clock = Clock()
    service = install(monkeypatch, one_class(1000e6), clock=clock)
    async def ask(stated):
        return await _ask(service, count=1000e6, stated=stated, symbol="ONE")

    assert (await ask(1030e6)).settled and len(service._client.calls) == 2
    await ask(1060e6)
    assert len(service._client.calls) == 2, "one question a day, whatever the second reader holds"
    clock.now += timedelta(days=2)
    await ask(1035e6)
    assert len(service._client.calls) == 2, "the same counts"
    await ask(1060e6)
    assert len(service._client.calls) == 4, "a new quarter's count"
    clock.now += css.FRESH_FOR
    await ask(1060e6)
    assert len(service._client.calls) == 6, "a month later"


@pytest.mark.asyncio
async def test_a_repair_is_checked_again_with_the_next_quarter(monkeypatch):
    clock = Clock()
    service = install(monkeypatch, _page(), clock=clock)
    await _ask(service)
    clock.now += timedelta(days=5)
    await _ask(service, stated=880e6)
    assert len(service._client.calls) == 2, "the same quarter"
    await _ask(service, end="2026-12-31")
    assert len(service._client.calls) == 4


@pytest.mark.asyncio
async def test_a_repair_ends_when_a_newer_statement_agrees_with_fmp(monkeypatch):
    """The second class was retired: the lists, which only look in memory, must hear of it."""
    service = install(monkeypatch, _page())
    await _ask(service)
    older = await _ask(service, stated=753e6, end="2026-06-30")
    assert _cap(older) == 85.2, "an older statement ends nothing"
    undated = await service.company_rows(
        "TWO", profile=_profile(), statements=None, key_metrics={"marketCap": 75.2e9},
        ratios={"priceToSalesRatioTTM": 1.0, "revenuePerShareTTM": 100.0})
    assert _cap(undated) == 85.2, "nor does one without a date"
    # The row in hand can be one a list repaired a moment ago.
    newer = await service.company_rows(
        "TWO", profile=service.quote_row(_profile()), statements=statement(753e6, "2026-12-31"))
    assert newer.profile == _profile() and newer.settled
    assert service.quote_row(_profile())["mktCap"] == 75.2e9
    assert len(service._client.calls) == 2


@pytest.mark.asyncio
async def test_a_row_fmp_has_fixed_is_left_alone(monkeypatch):
    service = install(monkeypatch, _page())
    await _ask(service)
    fixed = _profile(_ALL)
    assert service.quote_row(fixed) is fixed
    assert (await service.company_rows("TWO", profile=fixed, statements=statement(851e6))
            ).profile is fixed


@pytest.mark.asyncio
async def test_a_row_without_a_price_goes_by_memory(monkeypatch):
    service = install(monkeypatch, _page())
    priceless = _profile(price=100.0) | {"price": None}
    before = await service.company_rows("TWO", profile=priceless, statements=statement(851e6))
    assert before.profile is priceless and service._client.calls == []
    await _ask(service)
    after = await service.company_rows("TWO", profile=priceless, statements=statement(851e6))
    assert after.profile["mktCap"] is None


# ── the table ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_restart_remembers(monkeypatch):
    table = FakeTable()
    first = install(monkeypatch, _page(), table=table)
    await _ask(first)
    await _ask(first, count=1000e6, stated=1030e6, symbol="THREE")
    await settled_writes(first)
    assert set(table.rows) == {"TWO", "THREE"}
    row = table.rows["TWO"]
    assert (row["reason"], row["known"], row["form"], row["period_end"]) == (
        "class_left_out", True, "10-Q", "2026-09-30")
    assert row["classes"] == [{"shares": 100e6, "matched": False, "symbol": None},
                              {"shares": 752e6, "matched": True, "symbol": None}]
    assert table.rows["THREE"]["classes"] is None and table.rows["THREE"]["reason"] != ""

    table.reads = 0
    second = install(monkeypatch, _page(), table=table)
    await second.load()
    assert second.quote_row(_profile())["mktCap"] == pytest.approx(85.2e9)
    assert second._records == first._records
    rows = await _ask(second)
    assert _cap(rows) == 85.2 and second._client.calls == [] and table.reads == 1
    await second.load()
    assert table.reads == 1


@pytest.mark.asyncio
async def test_a_restart_remembers_what_must_be_left_out(monkeypatch):
    table = FakeTable()
    first = install(monkeypatch, _page(), table=table)
    await _ask(first, stated=800e6)
    await settled_writes(first)
    assert table.rows["TWO"]["known"] is False
    second = install(monkeypatch, _page(), table=table)
    await second.load()
    assert second.quote_row(_profile())["mktCap"] is None


@pytest.mark.asyncio
async def test_a_restart_remembers_the_other_classs_ticker(monkeypatch):
    table = FakeTable()
    page = cover_html([(CLASS_A, 201.6e6, "FOXA"), (CLASS_B, 220.2e6, "FOX")])
    first = install(monkeypatch, page, table=table, prices=FakePrices(FOX=55.0))
    await _ask(first, count=201.6e6, stated=421e6, symbol="FOXA")
    await settled_writes(first)
    second = install(monkeypatch, page, table=table, prices=FakePrices(FOX=55.0))
    await second.load()
    assert second.quote_row(_profile(201.6e6, "FOXA"))["mktCap"] == pytest.approx(
        201.6e6 * 100 + 220.2e6 * 55)


@pytest.mark.asyncio
async def test_a_check_before_the_boot_load_reads_the_table_first(monkeypatch):
    table = FakeTable()
    await _ask(install(monkeypatch, _page(), table=table))
    await settled_writes(css._service)
    table.reads = 0
    second = install(monkeypatch, _page(), table=table)
    assert _cap(await _ask(second)) == 85.2
    assert second._client.calls == [] and table.reads == 1


@pytest.mark.asyncio
async def test_a_large_table_is_read_in_pages(monkeypatch):
    clock = Clock()
    record = css._Record("X", 1000e6, 1030e6, "cover_agrees", clock.now)
    rows = [dict(css._to_row(record), symbol=f"S{i:04d}") for i in range(2300)]
    service = install(monkeypatch, table=FakeTable(rows), clock=clock)
    await service.load()
    assert len(service._records) == 2300 and service._supabase.reads == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [1, 2, 3])
async def test_what_an_earlier_rule_could_not_see_is_asked_again(monkeypatch, version):
    """Until 2026-12-28 an old count of a company with two classes was stored as "no class
    matches", good for a month, and so was NuScale's by the second rule. A row of those rules is
    not read, so SEC is asked again. So is every row of an earlier rule that left FMP's count
    alone: which of them today's rule sees more in, nobody can tell from the row (2027-01-01)."""
    clock = Clock()
    record = css._Record("SMR", 298_177_938, 410_458_377, "no_class_matches", clock.now)
    first = dict(css._to_row(record), rule_version=version)
    service = install(monkeypatch, *_smr_pages(), table=FakeTable([first]), clock=clock)
    await service.load()
    assert service._records == {}
    assert (await _ask_smr(service)).profile["mktCap"] == pytest.approx(410_568_229 * 100)
    await settled_writes(service)
    stored = service._supabase.rows["SMR"]
    assert (stored["rule_version"], stored["reason"]) == (css.RULE_VERSION, "old_count")


@pytest.mark.asyncio
@pytest.mark.parametrize("version, reason, kept", [
    (1, "class_left_out", True), (1, "unclear", True), (1, "no_class_matches", False),
    (1, "two_classes_match", False), (2, "two_classes_match", False), (2, "no_class_matches", False),
    (2, "old_count", True), (2, "class_left_out", True), (2, "cover_agrees", False),
    (3, "old_count", True), (3, "class_left_out", True), (3, "unclear", True),
    (3, "foreign_cover", False), (3, "depositary_count", False),
    (css.RULE_VERSION, "no_class_matches", True), (css.RULE_VERSION, "class_left_out", True),
    (0, "class_left_out", False), (None, "class_left_out", False),
])
async def test_an_older_rows_answer_stays_while_todays_rules_give_it(monkeypatch, version, reason, kept):
    """Lists only look in memory: with every older row ignored, Home and Tracking showed FMP's
    wrong cap again after a deploy, until somebody opened the company's page. Without the rows that
    leave FMP's figure alone they show the same as with them."""
    clock = Clock()
    whole = WholeCount(720e6, (CountedClass(130e6, False), CountedClass(720e6, True)), reason != "unclear")
    row = dict(css._to_row(css._Record(
        "UPS", 720e6, 850e6, reason, clock.now,
        whole if reason in ("class_left_out", "unclear", "old_count") else None)), rule_version=version)
    service = install(monkeypatch, table=FakeTable([row]), clock=clock)
    await service.load()
    assert set(service._records) == ({"UPS"} if kept else set())


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"rule_version": css.RULE_VERSION + 1},
    {"checked_at": (NOW - css.USABLE_FOR - timedelta(days=1)).isoformat()},
])
async def test_a_row_of_another_rule_or_another_year_is_not_read(monkeypatch, change):
    table = FakeTable()
    await _ask(install(monkeypatch, _page(), table=table))
    await settled_writes(css._service)
    table.rows["TWO"].update(change)
    second = install(monkeypatch, _page(), table=table)
    await second.load()
    assert second._records == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"listed_shares": None}, {"listed_shares": 0}, {"statement_shares": "x"},
    {"checked_at": "yesterday"}, {"symbol": ""}, {"symbol": None},
    {"classes": [{"shares": 1e8}]}, {"classes": "x"}, {"classes": [None]},
    {"classes": [{"shares": -1, "matched": False, "symbol": None}]},
    {"classes": []},
    # A "whole" count below FMP's own would lower a cap.
    {"classes": [{"shares": 5e8, "matched": False, "symbol": None}]},
])
async def test_a_damaged_row_is_no_answer(monkeypatch, caplog, change):
    table = FakeTable()
    await _ask(install(monkeypatch, _page(), table=table))
    await settled_writes(css._service)
    table.rows["TWO"].update(change)
    second = install(monkeypatch, _page(), table=table)
    monkeypatch.setattr(second, "_read_table", lambda: list(table.rows.values()))
    with caplog.at_level(logging.WARNING, logger=css.__name__):
        await second.load()
    assert second._records == {} and "1 unusable rows" in caplog.text
    assert _cap(await _ask(second)) == 85.2, "the filing answers instead"


@pytest.mark.asyncio
async def test_without_the_table_it_works_from_memory(monkeypatch, caplog):
    service = install(monkeypatch, _page(), table=FakeTable(fail=True))
    with caplog.at_level(logging.WARNING, logger=css.__name__):
        await service.load()
        assert _cap(await _ask(service)) == 85.2
        await settled_writes(service)
        assert _cap(await _ask(service)) == 85.2
    assert "step=load" in caplog.text and "step=write" in caplog.text
    assert "migration 226" in caplog.text


@pytest.mark.asyncio
async def test_a_verdict_reached_while_the_table_loads_is_not_overwritten(monkeypatch):
    table = FakeTable()
    await _ask(install(monkeypatch, _page(), table=table))
    await settled_writes(css._service)
    second = install(monkeypatch, _page(), table=table)
    newer = css._Record("TWO", _SHORT, 753e6, "statement_agrees", NOW)
    second._records["TWO"] = newer
    await second.load()
    assert second._records["TWO"] is newer


def test_the_rows_written_are_the_migrations_columns():
    """A key the table does not have fails every write, silently kept in memory only."""
    sql = (Path(css.__file__).resolve().parents[2]
           / "database" / "migrations" / "226_share_class_cache.sql").read_text(encoding="utf-8")
    sql = "\n".join(line.split("--", 1)[0] for line in sql.splitlines())
    body = sql.split("CREATE TABLE IF NOT EXISTS public.share_class_cache (", 1)[1]
    body = body.split("CONSTRAINT", 1)[0]
    columns = re.findall(r"^\s+([a-z_]+)\s+[A-Z]", body, re.M)
    record = css._Record("TWO", _SHORT, _ALL, "class_left_out", NOW)
    assert columns == list(css._to_row(record))


def test_the_memory_is_bounded(monkeypatch):
    async def fill():
        service = install(monkeypatch)
        monkeypatch.setattr(css, "_MAX_RECORDS", 3)
        monkeypatch.setattr(service, "_write_safe", lambda row: None)
        for symbol in ("A", "B", "C", "A", "D"):
            service._keep(css._Record(symbol, 1.0, 2.0, "cover_agrees", NOW))
        return list(service._records)

    assert asyncio.run(fill()) == ["C", "A", "D"], "the one not looked at for longest goes"
