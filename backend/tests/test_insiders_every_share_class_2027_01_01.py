"""An insider who holds two share classes is listed with both (owner, 2027-01-01: "Count all classes").

SES AI's CEO read 1.55% of the company: their Class A shares alone, beside eight times as many Class B.
The Holders tab, Ask Cay AI and the report now count every current balance of every class, held directly or
not, each in today's shares. What must not happen on the way:

* one holding counted twice: under its old and its new name, as a partnership's units beside as many
  Class B shares, or once as the founder's own and once as their trust's;
* a balance that is emptied, unknown, an earlier figure or from before a later trade;
* classes that are not worth the same, or a US-traded share beside the ordinary ones it stands for;
* a sum above the company's own count, or of a company whose count nobody knows;
* a class that the company's count leaves out (Kinetik, DraftKings): over the listed shares alone it
  reads as twice what it is and more, so the cover page of the newest filing is asked first.

Everybody else reads to the character what they did. The lines are those of the filings as the app held
them on January 1, 2027.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.config import settings
from app.integrations.sec_edgar import SECUnavailableException

from app.schemas.holders import InsiderHoldingSchema, InsiderHoldingsSchema, InsiderOwnerSchema
from app.schemas.ticker_report import KeyManagementResponse, KeyManagerResponse
from app.services import chat_context_resolver as ccr
from app.services import chat_ownership_tool as cot
from app.services._insider_holdings import (
    ROSTER_BASIS, ROSTER_BASIS_EVERY_CLASS, every_class, every_class_counted, in_todays_shares,
    insider_holdings_from_rows, roster_from_holdings,
)
from app.services.agents import ticker_report_data_collector as C
from app.utils.share_classes import CoverClass, CoverPage
from _share_class_fakes import FakeSec, cover_html, install, recorded, statement, two_classes
from test_app_check_2026_12_31_ownership import _cold, _day, _filed  # noqa: F401 (an autouse fixture)
from test_chat_ownership_blocks import _hermetic, _resp, _serve  # noqa: F401 (an autouse fixture)
from test_ios_app_check_2026_12_28_chat import _block, _code
from test_ownership_of_todays_company_2026_12_31 import (  # noqa: F401 (an autouse fixture)
    _Adr, _Around, _in_the_report, _no_split_memory, _pat_everywhere, _report, _seen, _with_the_real_looks,
)
from test_report_key_management_2026_12_20 import _f

A, B = "Class A Common Stock", "Class B Common Stock"
ORD_A, ORD_B = (f"Class {c} Ordinary Shares, par value $0.05 per share" for c in "AB")
CAPITAL_C = "Class C Capital Stock"
EARLIER = {"reported_earlier": True}
#: SES AI, 1 new share for 20.
SES_SPLIT = [{"date": "2026-12-28", "numerator": 1, "denominator": 20}]
DAY = "2026-11-20"


def _held(security, shares, as_of=DAY, how="direct", flags=None):
    return InsiderHoldingSchema(security=security, held=how, shares=shares, as_of=as_of, **(flags or {}))


def _owner(lines, name="Pat Founder", role="Chief Executive Officer"):
    return InsiderOwnerSchema(
        name=name, role=role, type_of_owner=f"director, 10 percent owner, officer: {role}",
        latest_transaction_date=DAY, holdings=[_held(*line) for line in lines])


def _listed(lines, company, splits=(), symbol="ACME", **k):
    """The person's row of the shared list, as the Holders tab and the report read it."""
    holdings = InsiderHoldingsSchema(insiders=[_owner(lines)])
    (row,) = in_todays_shares(roster_from_holdings(holdings, symbol=symbol, **k), splits, company)
    return row


# ── the real people ────────────────────────────────────────────────────────────────────

#: who → (symbol, the company's shares, its splits, the lines, the shares of the class they were listed
#: with, the shares of every class, percent of the company)
REAL = {
    "Qichao Hu": ("SES", 17_523_635, SES_SPLIT, [
        (A, 5_449_607, "2026-05-18"), (B, 27_917_023, "2022-02-03"), (B, 11_964_432, "2022-02-03", "indirect"),
    ], 272_480.35, 2_266_553.1, 12.934),
    "Lei Wu": ("GCT", 35_624_024, (), [
        (ORD_A, 60_000, "2026-03-20", "indirect", EARLIER), (ORD_A, 139_000, "2026-12-08"),
        (ORD_A, 700_000, "2026-08-20", "indirect"), (ORD_B, 6_451_732, "2026-08-20", "indirect"),
        (ORD_B, 5_000, "2026-03-30"),
        (ORD_B, 9_326_732, "2024-01-01", "indirect", {**EARLIER, "changed_after": "2024-03-18"}),
    ], 139_000, 7_295_732, 20.480),
    "Sergey Brin": ("GOOGL", 12_139_188_580, (), [
        (A, 37_469, "2026-11-30"), (B, 357_863_158, "2026-11-30"), (CAPITAL_C, 359_101_692, "2026-11-30"),
    ], 359_101_692, 717_002_319, 5.907),
    # Two of this director's trusts hold as many Class A as Class C: two holdings each.
    "Ram Shriram": ("GOOGL", 12_139_188_580, (), [
        (A, 476_024, DAY, "indirect"), (A, 477_044), (A, 148_380, DAY, "indirect"),
        (A, 337_680, "2025-12-31", "indirect", EARLIER), (CAPITAL_C, 184_127.936),
        (CAPITAL_C, 148_380, DAY, "indirect"), (CAPITAL_C, 92_502, DAY, "indirect"),
        (CAPITAL_C, 500_000, "2026-11-12", "indirect", EARLIER),
    ], 477_044, 1_526_457.936, 0.013),
    # The Common Units are the other half of as many Class B shares.
    "Kamal Ghaffarian": ("XE", 393_818_465, (), [
        ("Common Units", 84_292_133, "2026-04-24", "indirect"), (A, 1_240_543, "2026-04-28"),
        (A, 5_416_689, "2026-11-02", "indirect"), (B, 84_292_133, "2026-04-24", "indirect"),
    ], 1_240_543, 90_949_365, 23.094),
    "Brannin McBee": ("CRWV", 563_125_674, (), [
        (A, 100, "2026-08-10", "indirect", EARLIER), (A, 396_453), (A, 48_000, "2026-08-24", "indirect"),
        (A, 6_285, "2026-08-24", "indirect"), (A, 6_274, "2026-08-24", "indirect"),
        (B, 5_322_894, "2026-08-24"), (B, 3_437_227, "2026-08-24", "indirect"),
        (B, 3_341_020, "2026-08-24", "indirect"), (B, 1_780_300, "2026-08-24", "indirect"),
        (B, 411_205, "2026-08-24", "indirect"), (B, 288_000, "2026-08-24", "indirect"),
    ], 396_453, 15_037_658, 2.670),
    "Philip Knight": ("NKE", 1_485_308_893, (), [
        ("Class A Common Convertible", 27_479_487, "2026-02-02"), (B, 8_335_687, "2026-02-11"),
        (B, 4_500_000, "2026-02-11", "indirect"),
    ], 8_335_687, 40_315_174, 2.714),
}


@pytest.mark.parametrize("who", REAL)
def test_the_real_people_are_listed_with_every_class(who):
    symbol, company, splits, lines, one_class, together, percent = REAL[who]
    row = _listed(lines, company, splits, symbol)
    assert row["numberOfShares"] == pytest.approx(together, abs=0.01)
    assert row["one_class"] == pytest.approx(one_class, abs=0.01), "what the list said before"
    assert row["numberOfShares"] / company * 100 == pytest.approx(percent, abs=5.1e-4)
    assert row["basis"] == ROSTER_BASIS_EVERY_CLASS
    # Ask Cay AI counts from the same lines.
    view = cot._person_view(_owner(lines), splits, symbol, company)
    percent = cot._percent(together / company * 100)
    assert view["all_classes"].startswith(f"{round(together):,} shares, {percent}% of the company, as of 20")
    # However the filings' lines are ordered: the first direct one of a class is the traded one.
    assert _listed(list(reversed(lines)), company, splits, symbol)["numberOfShares"] == row["numberOfShares"]


@pytest.mark.parametrize("who,said", [
    ("Qichao Hu", "2,266,553 shares, 12.93% of the company, as of 2022-02-03 to 2026-05-18"),
    ("Lei Wu", "7,295,732 shares, 20.48% of the company, as of 2026-03-30 to 2026-12-08"),
    ("Sergey Brin", "717,002,319 shares, 5.91% of the company, as of 2026-11-30"),
])
def test_the_chats_total_carries_the_days_of_its_parts(who, said):
    """Hu's Class B was last filed in 2022, and a long answer shows only the newest of the entries."""
    symbol, company, splits, lines, *_ = REAL[who]
    assert cot._person_view(_owner(lines), splits, symbol, company)["all_classes"] == said


def test_the_order_of_two_lines_of_one_day_changes_nothing():
    """A 10b5-1 sale prints Class B and Class A on one day: either can come first."""
    lines = [(A, 300_000), (B, 300_000), (B, 50_000, DAY, "indirect")]
    for some in (lines, lines[::-1], [lines[1], lines[2], lines[0]]):
        assert _listed(some, 10e6)["numberOfShares"] == 650_000


# ── who stays exactly as listed ────────────────────────────────────────────────────────

#: why → (symbol, lines)
STAYS = {
    "one class": ("ACME", [(A, 1_000), (A, 5_000, DAY, "indirect")]),
    "one class, no letter": ("ACME", [("Common Stock", 1_000), ("Common Stock", 5_000, DAY, "indirect")]),
    "one holding under its old and its new name (Snowflake)": ("SNOW", [
        ("Common Stock", 227_309, "2026-12-22"), (A, 547_336, "2025-07-01"), (A, 48_568, "2025-06-25", "indirect")]),
    "the same, the new name with the letter": ("SNOW", [
        (A, 227_309, "2026-12-22"), ("Common Stock", 547_336, "2025-07-01")]),
    "units beside as many Class B shares (X-energy)": ("XE", [
        (A, 5_440_619, "2026-04-24"), ("Common Units", 24_418_756, "2026-04-24", "indirect")]),
    "units that name a class": ("ACME", [(A, 1_000), ("Class B Common Units", 24_000, DAY, "indirect")]),
    "two businesses of one filer (Liberty Media)": ("FWONK", [
        ("Series A Common Stock", 1_000), ("Series C Common Stock", 9_000)]),
    "a class beside a series": ("ACME", [(A, 1_000), ("Series B Common Stock", 9_000)]),
    "Berkshire": ("BRK-B", [(A, 188_290), (B, 1_144)]),
    "Berkshire's other share": ("BRK-A", [(A, 188_290), (B, 1_144)]),
    "Biglari": ("BH", [(A, 1_000), (B, 9_000)]),
    "Erie": ("ERIE", [(A, 1_000), (B, 9_000)]),
    "a second class that is sold out (Block)": ("XYZ", [(A, 244_588), (B, 0, "2025-05-12")]),
    "a second class nobody knows (Archer)": ("ACHR", [
        (A, 8_476_543, "2024-12-31"), (A, 27_895_804, "2024-12-31", "indirect"),
        (B, None, "2024-11-18", "direct", {"possible_shares": [6_461_653, 11_463_959]})]),
    "a second class that is an earlier figure (Roku)": ("ROKU", [
        (A, 39_626, "2026-09-01"), (B, 5_402_057, "2026-05-12", "indirect", EARLIER)]),
    "a second class from before a later trade": ("ACME", [
        (A, 1_000), (B, 9_000, "2026-10-01", "indirect", {"changed_after": "2026-10-01"})]),
    "a balance with no date beside a trade": ("ACME", [
        (A, 1_000), (B, 9_000, "", "indirect", {"changed_after": "2026-10-01"})]),
    "a listed class that is sold out, a 2018 balance of one that is gone (Vertiv)": ("VRT", [
        (A, 0, "2026-02-26"), (A, 68_333, "2026-02-26", "indirect"), ("Class B common stock", 35_000, "2018-06-07")]),
    "a negative figure": ("ACME", [(A, 1_000), (B, -9_000, DAY, "indirect")]),
}


@pytest.mark.parametrize("why", STAYS)
def test_everybody_else_is_listed_as_before(why):
    symbol, lines = STAYS[why]
    person = _owner(lines)
    assert every_class(person.holdings, symbol) == []
    roster = roster_from_holdings(InsiderHoldingsSchema(insiders=[person]), symbol=symbol, include_unknown=True)
    assert set(roster[0]) == {"owner", "display_name", "title", "typeOfOwner", "role", "numberOfShares", "as_of",
                              "filed", "price_to_close", "security", "basis"}, "no key more than before"
    assert roster[0]["basis"] == ROSTER_BASIS
    assert in_todays_shares(roster, (), 1e9) == roster
    assert "all_classes" not in cot._person_view(person, (), symbol, 1e9)


@pytest.mark.parametrize("line", [(A, None, DAY, "direct", {"possible_shares": [1, 2]}),
                                  (A, 5_000, "2026-10-01", "direct", {"changed_after": DAY})])
def test_an_unknown_figure_stays_unknown(line):
    """Nobody can say what they hold of the class they trade: a second class is no answer to that."""
    row = _listed([line, (B, 9_000, "2026-10-01", "indirect")], 1e6, include_unknown=True)
    assert row["numberOfShares"] is None and "one_class" not in row and "classes" not in row


def test_who_holds_only_through_a_trust_is_still_not_ranked():
    """Meta's founder holds nothing directly; the list has never had a figure for such a person."""
    lines = [(A, 1_220_703, "2026-09-24", "indirect"), (B, 97_220_640, "2026-11-04", "indirect")]
    assert every_class(_owner(lines).holdings, "META") == []
    assert roster_from_holdings(InsiderHoldingsSchema(insiders=[_owner(lines)]), symbol="META") == []


def test_stock_moved_into_the_founders_own_trust_counts_once():
    """Such a move is no reportable trade: the direct line can keep its last figure for good."""
    moved = [(A, 1_000), (B, 9_000, "2025-01-10"), (B, 9_000, "2026-10-01", "indirect")]
    assert _listed(moved, 1e6)["numberOfShares"] == 10_000
    # Two trusts of one size are two holdings, and so are as many shares of two classes.
    trusts = [(A, 1_000), (B, 9_000, DAY, "indirect"), (B, 9_000, DAY, "indirect"), (A, 9_000, DAY, "indirect")]
    assert _listed(trusts, 1e6)["numberOfShares"] == 28_000
    assert _listed([(A, 9_000), (B, 9_000, DAY, "indirect")], 1e6)["numberOfShares"] == 18_000


def test_units_and_shares_named_together_are_the_shares():
    """NuScale's Fluor: one line for both, so nothing else states the shares."""
    lines = [(A, 1_000), ("Class B Units and Class B Common Stock", 9_000, DAY, "indirect")]
    assert _listed(lines, 1e6, symbol="SMR")["numberOfShares"] == 10_000


@pytest.mark.parametrize("company,shares", [
    (10_000, 10_000), (9_999, 1_000),        # more than there are: one of the two counts something else
    (None, 1_000), (0, 1_000)])              # FMP's own count can leave a class out
def test_the_companys_own_count_has_the_last_word(company, shares):
    row = _listed([(A, 1_000), (B, 9_000, DAY, "indirect")], company)
    assert row["numberOfShares"] == shares
    assert ("one_class" in row) is (shares == 10_000)
    assert row["basis"] == (ROSTER_BASIS_EVERY_CLASS if shares == 10_000 else ROSTER_BASIS)
    view = cot._person_view(_owner([(A, 1_000), (B, 9_000, DAY, "indirect")]), (), "ACME", company)
    assert ("all_classes" in view) is (shares == 10_000)


def test_each_class_is_counted_by_its_own_day():
    """Class A filed after a 10-for-1 split, Class B two years before it."""
    split = [{"date": "2026-10-01", "numerator": 10, "denominator": 1}]
    row = _listed([(A, 1_000, DAY), (B, 9_000, "2024-10-01", "indirect")], 1e6, split)
    assert (row["numberOfShares"], row["one_class"]) == (91_000, 1_000)
    # Filed after the split and already in the new shares (`price_to_close`).
    late = {"filed": "2026-10-05", "price_to_close": 1.0}
    row = _listed([(A, 1_000, "2026-09-30", "direct", late), (B, 9_000, "2024-10-01", "indirect")], 1e6, split)
    assert (row["numberOfShares"], row["one_class"]) == (91_000, 1_000)


def test_an_odd_entry_costs_nobody_the_list():
    people = [{"name": "Ann", "holdings": [None, 7, {}, {"security": A, "held": "direct", "shares": 5, "as_of": DAY},
                                           {"security": None, "shares": "x"}]},
              {"name": "Bob", "holdings": "no list"},
              {"name": "Cy", "holdings": [{"security": A, "held": "direct", "shares": 5, "as_of": DAY},
                                          {"security": B, "held": "indirect", "shares": 4, "as_of": DAY}]}]
    rows = in_todays_shares(roster_from_holdings({"insiders": people}), (), 100.0)
    assert {r["owner"]: r["numberOfShares"] for r in rows} == {"Ann": 5, "Cy": 9}


# ── is every class in the company's count? ─────────────────────────────────────────────

def _cover(*counts, as_of=None):
    return CoverPage(tuple(CoverClass(f"Class {c}", n) for c, n in zip("ABCD", counts)), frozenset(), as_of)


#: symbol → (the count behind its market value on January 1, 2027, the classes of its newest cover page)
COUNTS = {
    "GCT": (35_624_024, (29_167_292, 6_456_732)),
    "XE": (393_818_465, (297_495_177, 108_710_889)),       # bought back since
    "KNTK": (83_473_699, (82_464_974, 79_936_866)),        # the listed class alone
    "VRT": (385_060_006, (385_060_421,)),                  # the other class is gone
}


def test_a_class_outside_the_companys_count_is_seen():
    assert {s: every_class_counted(_cover(*classes), count, ()) for s, (count, classes) in COUNTS.items()} == {
        "GCT": True, "XE": True, "KNTK": False, "VRT": False}
    assert every_class_counted(None, 1e6, ()) is False, "no filing with a cover page"
    # The line between "counted" and "left out": five in a hundred.
    assert every_class_counted(_cover(60e6, 45e6), 100e6, ()) and not every_class_counted(
        _cover(60e6, 46e6), 100e6, ())


def test_on_the_recorded_cover_pages():
    """Companies whose statement has more shares than FMP's count, 2026-12-23. Left out is a class of
    more than five in a hundred; with the count that the app repairs from the same page, none is."""
    data = recorded()
    counted, left_out = set(), set()
    for symbol, page in data["covers"].items():
        cover = _cover(*(shares for _, shares, _ in page["classes"]))
        every = sum(c.shares for c in cover.classes)
        assert every_class_counted(cover, every, ()) is (len(cover.classes) > 1)
        if len(cover.classes) > 1:
            (counted if every_class_counted(cover, data["companies"][symbol][0], ()) else left_out).add(symbol)
    assert counted == {"AKTS", "BETA", "ESRT", "GRAB", "HIMS", "OKTA", "PLTR"}
    assert left_out == {"APP", "HOOD", "MLGO", "NET", "PL", "ROKU", "ROOT", "UPS"}


def test_the_cover_page_is_counted_in_todays_shares():
    """SES AI's is of November 9, 2026, before the 1-for-20 split."""
    cover = _cover(312_949_891, 43_881_251, as_of=date(2026, 11, 9))
    assert every_class_counted(cover, 17_523_635, SES_SPLIT)
    assert not every_class_counted(cover, 17_523_635, ())
    # And one from after the split is not divided again.
    later = _cover(15_647_495, 2_194_063, as_of=date(2026, 12, 30))
    assert every_class_counted(later, 17_523_635, SES_SPLIT)
    # A split that gives more shares hides no class that is left out.
    ten = [{"date": "2026-12-28", "numerator": 10, "denominator": 1}]
    assert not every_class_counted(_cover(50e6, 50e6, as_of=date(2026, 11, 9)), 500e6, ten)


@pytest.mark.asyncio
async def test_the_newest_cover_page_is_read_and_nothing_is_made_of_it(monkeypatch):
    """A verdict of the market-value check remembered here would switch that check off for a day."""
    page = two_classes(100e6, 752e6)
    sec = FakeSec(None, page)            # the newest filing's page is not out yet
    service = install(monkeypatch, sec=sec)
    cover, settled = await service.newest_cover("TWO", 1090727)
    assert settled and [c.shares for c in cover.classes] == [100e6, 752e6]
    assert sec.kinds() == ["submissions", "page", "page"]
    assert service._supabase.rows == {} and service.peek("TWO") is None
    profile = {"symbol": "TWO", "price": 100.0, "mktCap": 75.2e9, "cik": "0001090727"}
    rows = await service.company_rows("TWO", profile=profile, statements=statement(851e6))
    assert rows.profile["mktCap"] == pytest.approx(85.2e9)


@pytest.mark.asyncio
async def test_when_the_cover_page_cannot_be_read(monkeypatch, caplog):
    sec = FakeSec(two_classes(1e6, 1e6), fail=SECUnavailableException("503"))
    service = install(monkeypatch, sec=sec)
    with caplog.at_level(logging.WARNING):
        assert await service.newest_cover("TWO", 1090727) == (None, False)
        sec.fail, sec.gate = None, asyncio.Event()
        slow = service.newest_cover("TWO", 1090727, wait=0.01)
        assert await asyncio.wait_for(slow, 5) == (None, False), "the page waits no longer than that"
    told = [r.getMessage() for r in caplog.records if "cover page could not be read" in r.getMessage()]
    assert len(told) == 2 and "sym=TWO" in told[0] and "SECUnavailableException" in told[0]
    # Nobody to ask, or nobody to ask about: an answer, not a failure.
    sec.gate, sec.calls[:] = None, []
    assert await service.newest_cover("TWO", None) == (None, True)
    monkeypatch.setattr(settings, "SEC_EDGAR_USER_AGENT", "")
    assert await service.newest_cover("TWO", 1090727) == (None, True)
    assert sec.calls == []


# ── through the builds: the Holders tab, the report and Ask Cay AI ─────────────────────

def _sec(monkeypatch, *classes, ago=60, **k):
    """SEC's answer for the company: the newest cover page, 60M Class A and 40M Class B."""
    heads = ("Sep. 30, 2026", (date.today() - timedelta(days=ago)).strftime("%b. %d, %Y"))
    sec = FakeSec(cover_html([
        ((f"Class {c} common stock", f"us-gaap_CommonClass{c}Member"), n)
        for c, n in zip("ABC", classes or (60e6, 40e6))], dates=heads), **k)
    install(monkeypatch, sec=sec)
    return sec


def _line(security, shares, how="D", day=None):
    return {**_filed("Founder Pat", day or _day(300), shares, 0.0, "Chief Executive Officer", "A-Award"),
            "securityName": security, "directOrIndirect": how}


#: 1M Class A, 4M Class B and 3M more in a trust.
TWO = [_line(A, 1_000_000), _line(B, 4_000_000), _line(B, 3_000_000, "I")]


def _company(*a, pat=TWO, **k):
    """`_Adr` (100M shares at $100; Sue sold at the market and has 1M shares of one class)."""
    fmp = _Adr(*a, **{"adr": False, **k})
    fmp.trades = [*pat, *fmp.trades[1:]]
    return fmp


def _in_the_chat(page, who="Pat Founder", symbol="ACME"):
    (person,) = [p for p in cot._insiders_block(page.ownership_detail, symbol)["people"] if p["name"] == who]
    return person


def test_page_report_and_chat_say_the_same(monkeypatch):
    sec = _sec(monkeypatch)
    fmp = _company([(40, 100.0, 100.0)])
    page, reports, degraded, answer = _pat_everywhere(monkeypatch, fmp, adr=False)
    assert page == (8.0, 800.0) and degraded == [], "it read 4% and $400M"
    # A report that could not get the page's answer does not know whether every class is counted.
    assert reports == [(8.0, "$800.0M"), (4.0, "$400.0M")]
    assert sec.kinds() == ["submissions", "page"], "asked once, by the page"
    assert _in_the_chat(answer)["all_classes"] == f"8,000,000 shares, 8.0% of the company, as of {_day(300)}"
    # As somebody with so many shares of one class, and everybody else as beside them.
    other = _pat_everywhere(monkeypatch, _company([(40, 100.0, 100.0)], pat=[_line(A, 8_000_000)]), adr=False)
    assert other[0] == page and other[1] == [reports[0]] * 2
    assert len(sec.calls) == 2, "nobody there holds two classes"
    ours, theirs = (a[3].shareholder_breakdown.model_dump() for a in ((0, 0, 0, answer), other))
    assert ours == theirs, "the list, the totals and every other card"
    people = answer.shareholder_breakdown.top_10_owners.insiders
    assert [(p.name, p.percent_ownership) for p in people] == [("Pat Founder", 8.0), ("Sue Seller", 1.0)]
    assert "all_classes" not in _in_the_chat(answer, "Sue Seller")


def test_the_list_is_ranked_by_what_it_shows(monkeypatch):
    """One Class A share fewer than Sue, and seven times as many shares."""
    _sec(monkeypatch)
    fmp = _company([(40, 100.0, 100.0)], pat=[_line(A, 999_999), *TWO[1:]])
    answer = _with_the_real_looks(monkeypatch, fmp)[-1]
    people = answer.shareholder_breakdown.top_10_owners.insiders
    assert [(p.name, p.percent_ownership) for p in people] == [("Pat Founder", 8.0), ("Sue Seller", 1.0)]


@pytest.mark.parametrize("ago", [60, 0])
@pytest.mark.parametrize("ratio", [0.05, 10.0])
def test_after_a_split_every_line_is_in_todays_shares(monkeypatch, ratio, ago):
    """SES AI: Class B last filed four years before the 1-for-20 split, the cover page weeks before."""
    now = 1.0 if ago else ratio
    _sec(monkeypatch, 60e6 * now, 40e6 * now, ago=ago)
    fmp = _Around(ratio, days=8)
    fmp.trades = [_line(A, 1_000_000 * ratio, day=str(fmp.session)), *(
        _line(B, n, how, day=_day(1500)) for n, how in ((4_000_000, "D"), (3_000_000, "I")))]
    *_, percent, millions, degraded, answer = _seen(monkeypatch, fmp)
    assert (percent, millions, degraded) == (8.0, 800.0, [])
    assert _in_the_report(_report(monkeypatch, fmp, answer))["Pat"][1:] == (pytest.approx(8.0), "$800.0M")
    assert _in_the_chat(answer)["all_classes"].startswith(f"{round(8_000_000 * ratio):,} shares, 8.0% of the company, ")


def test_of_a_company_nobody_counted_one_class_is_shown(monkeypatch):
    """Without a market value only FMP's float row is left, and it can leave a class out."""
    sec = _sec(monkeypatch)
    fmp = _company([(40, 100.0, 100.0)])
    fmp.quote.pop("marketCap")
    people, *_, answer = _with_the_real_looks(monkeypatch, fmp)
    assert people["Pat"] == (4.0, 400.0) and answer.ownership_detail.percent_base is None, (
        "two direct lines of one day: the larger, as before")
    assert "all_classes" not in _in_the_chat(answer) and sec.calls == []
    out = _report(monkeypatch, fmp, answer, shares_float={"freeFloat": 90.0, "outstandingShares": 1e8})
    assert _in_the_report(out)["Pat"] == ("4.0M", 4.0, "$400.0M")
    assert "every_class" not in json.dumps(out.key_management_partial)


@pytest.mark.parametrize("classes", [(100e6, 100e6), (100e6,), (60e6, 46e6)])
def test_a_class_the_companys_count_leaves_out_is_not_added(monkeypatch, classes):
    """8M of the 100M listed shares would read 8%. They are 4% of 200M."""
    sec = _sec(monkeypatch, *classes)
    page, reports, degraded, answer = _pat_everywhere(monkeypatch, _company([(40, 100.0, 100.0)]), adr=False)
    assert page == (4.0, 400.0) and reports == [(4.0, "$400.0M")] * 2
    assert "all_classes" not in _in_the_chat(answer)
    assert degraded == [] and answer.ownership_detail.every_class_counted is False, "settled: good for a day"
    assert sec.kinds() == ["submissions", "page"]


def test_while_sec_does_not_answer_one_class_is_shown_and_not_kept(monkeypatch):
    _sec(monkeypatch, fail=SECUnavailableException("503"))
    page, reports, degraded, answer = _pat_everywhere(monkeypatch, _company([(40, 100.0, 100.0)]), adr=False)
    assert page == (4.0, 400.0) and reports == [(4.0, "$400.0M")] * 2
    assert "all_classes" not in _in_the_chat(answer)
    assert degraded == ["Share classes"] and answer.ownership_detail.every_class_counted is None


def test_a_foreign_companys_classes_are_ordinary_shares(monkeypatch):
    """One US share is two ordinary ones: 8M of 200M. A line of US shares is no third class."""
    _sec(monkeypatch, 120e6, 80e6)
    us_shares = _line("American Depositary Shares, each representing two Class C ordinary shares", 50_000_000)
    pat = [_line(ORD_A, 1_000_000), _line(ORD_B, 4_000_000), _line(ORD_B, 3_000_000, "I"), us_shares]
    page, reports, degraded, answer = _pat_everywhere(
        monkeypatch, _company([(ago, 50.0, 100.0) for ago in (20, 50, 90)], pat=pat, adr=True))
    assert page == (4.0, 400.0) and reports == [(4.0, "$400.0M"), (2.0, "$200.0M")] and degraded == []
    person = _in_the_chat(answer)
    assert person["all_classes"].startswith("8,000,000 shares, 4.0% of the company, ")
    assert "Depositary" not in str(person["holdings"])


def test_a_second_class_brings_no_amount_back(monkeypatch):
    """Nobody knows how many ordinary shares the US share is: no list, no value and no percent. SEC
    is asked once, for the company's share count (test_us_shares_of_foreign_companies_2027_01_01),
    and not for its classes."""
    sec = _sec(monkeypatch)
    page, reports, _, answer = _pat_everywhere(monkeypatch, _company(adr=True))
    assert page is None and answer.shareholder_breakdown.top_10_owners.insiders == []
    assert reports == [(None, "—")] * 2
    assert "all_classes" not in _in_the_chat(answer) and sec.kinds() == ["submissions", "page"]


class _Counting(_Adr):
    """Counts the questions put to FMP."""

    def __getattribute__(self, name):
        if name.startswith("get_"):
            self.__dict__.setdefault("asked", Counter())[name] += 1
        return super().__getattribute__(name)


def test_it_asks_fmp_for_nothing_more(monkeypatch):
    _sec(monkeypatch)
    asked = []
    for pat in (TWO, [_line(A, 8_000_000)]):
        fmp = _Counting([(40, 100.0, 100.0)], adr=False)
        fmp.trades = [*pat, *fmp.trades[1:]]
        people, *_, answer = _with_the_real_looks(monkeypatch, fmp)
        assert people["Pat"] == (8.0, 800.0)
        asked.append(Counter(fmp.asked))
        _report(monkeypatch, fmp, answer)
        asked.append(Counter(fmp.asked))
    assert asked[:2] == asked[2:] and asked[0]["get_insider_trades_since"] >= 1


# ── the report, beside what people filed themselves (13D/13G) ──────────────────────────

def _key_people(people, filings, company, symbol, price=100.0, **k):
    roster = roster_from_holdings(InsiderHoldingsSchema(insiders=people), include_unknown=True, symbol=symbol)
    km = C._build_key_management(
        roster, {"ceo": "Ann Lee"}, price, beneficial_owners=filings, shares_outstanding=company,
        symbol=symbol, today=date(2027, 1, 1), company_shares=company,
        **{"every_class_counted": True, **k})
    KeyManagementResponse.model_validate({**km, "ownership_insight": "x"})
    return km


def test_brin_stays_a_top_holder_and_stands_with_all_three_classes():
    """Brin's own filing counts two of Alphabet's three classes, so the card read 359.4M and 2.96%."""
    symbol, company, _, lines, *_ = REAL["Sergey Brin"]
    km = _key_people([_owner(lines, "Brin Sergey", "director")],
                     [_f("Brin Sergey", 359_400_000, 5.8)], company, symbol)
    assert km["officers"] == []
    (brin,) = km["top_holders"]
    assert (brin["ownership"], brin["ownership_value"], brin["percent_ownership"]) == ("717.0M", "$71.7B", None)
    assert brin["percent_owned"] == pytest.approx(5.9065, abs=1e-4) and brin["every_class"] is True


def test_wu_keeps_the_filing_that_counts_both_classes():
    symbol, company, _, lines, *_ = REAL["Lei Wu"]
    (wu,) = _key_people([_owner(lines, "Lei Wu")], [_f("Wu Lei", 7_316_732, 20.0)], company, symbol)["top_holders"]
    assert (wu["ownership"], wu["percent_ownership"]) == ("7.3M", 20.0)
    assert wu["percent_owned"] == pytest.approx(20.5387, abs=1e-4)
    assert "every_class" not in wu, "it is the filing's figure, not the Form 4s'"


@pytest.mark.parametrize("filed,percent,shares,chip", [
    (6_000_000, 6.0, "6.0M", 6.0),            # a filing that shows what it counts leads up to half as much again
    (5_400_000, 5.4, "5.4M", 5.4),
    (5_300_000, 5.3, "8.0M", None),
    (8_500_000, 30.0, "8.5M", None),          # its percent is another one's, but it counts no less
    (7_900_000, 30.0, "8.0M", None),
])
def test_a_filing_leads_only_while_it_leaves_nothing_out(filed, percent, shares, chip):
    lines = [(A, 1_000_000), (B, 4_000_000), (B, 3_000_000, DAY, "indirect")]
    km = _key_people([_owner(lines)], [_f("Pat Founder", filed, percent)], 100e6, "ACME")
    assert km["officers"] == []
    (pat,) = km["top_holders"]
    assert (pat["ownership"], pat["percent_ownership"]) == (shares, chip)
    assert pat.get("every_class") is (True if shares == "8.0M" else None)


@pytest.mark.parametrize("filed,told", [
    (1_000_000, ("8.0M", 4.0, "$400.0M")),    # even in US shares, 2M, it leaves something out
    (5_000_000, ("5.0M", None, "—")),         # 5M or 10M: it can be all of theirs, so it stands as filed
])
def test_beside_a_foreign_filing_in_unknown_shares(filed, told):
    """One US share is two ordinary ones, and the filing's percent fits neither count."""
    lines = [(ORD_A, 1_000_000), (ORD_B, 7_000_000, DAY, "indirect")]
    km = _key_people([_owner(lines)], [_f("Pat Founder", filed, 30.0)], 100e6, "ACME", ads_ratio=2.0)
    (pat,) = km["top_holders"]
    assert (pat["ownership"], pat["percent_owned"], pat["ownership_value"]) == told
    assert pat["percent_ownership"] is None and pat.get("every_class") is (True if told[1] else None)


def test_an_officer_without_a_filing_stands_with_every_class():
    lines = REAL["Qichao Hu"][3]
    plain = _owner([(A, 1_000_000, "2026-05-18")], "Hong Gan", "Chief Science Officer")
    km = _key_people([_owner(lines, "Qichao Hu"), plain], [], 17_523_635, "SES", price=30.0, splits=SES_SPLIT)
    hu, gan = km["officers"]
    assert (hu["name"], hu["ownership"], hu["ownership_value"]) == ("Qichao Hu", "2.3M", "$68.0M")
    assert hu["percent_owned"] == pytest.approx(12.934, abs=1e-3) and hu["every_class"] is True
    assert set(gan) == {"name", "title", "ownership", "ownership_value", "percent_ownership", "percent_owned"}
    assert gan["ownership"] == "50K"
    # Stored with the report, for report chat. The app does not read it.
    assert KeyManagerResponse(**hu).every_class is True and KeyManagerResponse(**gan).every_class is None


@pytest.mark.parametrize("counted", [False, None])
def test_the_report_adds_no_class_that_the_page_does_not(counted):
    """None: made without the page's answer, or beside one from before anybody asked."""
    (hu,) = _key_people([_owner(REAL["Qichao Hu"][3], "Qichao Hu")], [], 17_523_635, "SES", price=30.0,
                        splits=SES_SPLIT, every_class_counted=counted)["officers"]
    assert (hu["ownership"], hu["ownership_value"]) == ("272K", "$8.2M") and "every_class" not in hu
    assert hu["percent_owned"] == pytest.approx(1.555, abs=1e-3)


def test_berkshires_classes_are_not_added_in_the_report():
    people = [_owner([(A, 188_290), (B, 1_144)], "Warren Buffett")]
    (row,) = _key_people(people, [], 2_122_649_350, "BRK-B", price=500.0)["officers"]
    assert row["ownership"] == "188K Class A" and "every_class" not in row
    assert row["percent_owned"] == pytest.approx(188_290 * 1500 / 2_122_649_350 * 100, abs=1e-4)


# ── the words of Ask Cay AI ────────────────────────────────────────────────────────────

async def _ask(monkeypatch, people, symbol="CRWV", **detail):
    _serve(monkeypatch, _resp(people=people, detail_extra={
        "percent_base": 563_125_674.0, "every_class_counted": True, **detail}))
    return (await cot.fetch_ownership(symbol))["insiders"]


@pytest.mark.asyncio
async def test_the_chat_gives_one_total_before_its_parts(monkeypatch):
    lines = REAL["Brannin McBee"][3]
    block = await _ask(monkeypatch, [_owner(lines, "Brannin McBee"), _owner([(A, 500)], "Jeff Baker")])
    mcbee, baker = block["people"]
    assert mcbee["all_classes"] == "15,037,658 shares, 2.67% of the company, as of 2026-08-24 to 2026-11-20"
    keys = list(mcbee)
    assert keys.index("all_classes") < keys.index("holdings") and len(mcbee["holdings"]) == len(lines)
    assert "all_classes" not in baker
    # Said once, and only where somebody has it.
    assert json.dumps(block).count("all_classes is a person's holding in every share class") == 1
    assert "can be above insiders_percent" in block["all_classes_basis"]
    plain = await _ask(monkeypatch, [_owner([(A, 500)], "Jeff Baker")])
    assert "all_classes" not in json.dumps(plain)
    for unknown in ({"percent_base": None}, {"every_class_counted": None}, {"every_class_counted": False}):
        assert "all_classes" not in json.dumps(await _ask(monkeypatch, [_owner(lines)], **unknown))


@pytest.mark.asyncio
async def test_the_chat_knows_whose_classes_it_adds(monkeypatch):
    """At Berkshire one Class A share is worth 1,500 Class B."""
    people = [_owner([(A, 188_290), (B, 1_144)], "Warren Buffett")]
    block = await _ask(monkeypatch, people, "BRK-B", percent_base=2_122_649_350.0)
    assert block["people"][0]["name"] == "Warren Buffett" and "all_classes" not in json.dumps(block)


@pytest.mark.asyncio
async def test_the_total_outlives_the_shortening(monkeypatch):
    """Of older people a long answer keeps one holding: without the total that is one class again."""
    lines = REAL["Brannin McBee"][3]
    people = [*(_owner([(A, 500)], f"Recent {i}") for i in range(3)),
              *(_owner(lines, f"Founder {i}") for i in range(6))]
    block = await _ask(monkeypatch, people)
    cut = [p for p in block["people"] if p.get("more_holdings_not_shown") == len(lines) - 1]
    assert len(cut) >= 2 and all(p["all_classes"].startswith("15,037,658 shares") for p in cut)
    assert "all_classes_basis" in block


@pytest.mark.parametrize("flag,said", [
    (True, "2.3M shares (every class, direct or not, by Form 4)"),
    (None, "2.3M shares"), (False, "2.3M shares"), ("yes", "2.3M shares")])
def test_report_chat_says_which_shares_it_counts(flag, said):
    """A report from before today has no such key, and reads as it did."""
    row = {"name": "Qichao Hu", "title": "CEO", "ownership": "2.3M", "percent_owned": 12.93}
    for top_holder, percent in ((False, "12.93%"), (True, "12.93% of shares")):
        stored = row if flag is None else {**row, "every_class": flag}
        assert ccr._manager_item(stored, top_holder) == ("qichao hu", f"Qichao Hu (CEO): {said}, {percent}")


# ── the app ────────────────────────────────────────────────────────────────────────────

def test_the_list_explains_why_it_can_add_up_to_more_than_the_total():
    """SES AI's list adds up to 26% beside "Insiders 9.6%": that total is what lies outside the float."""
    source = (Path(__file__).resolve().parents[2]
              / "frontend/ios/ios/Views/Molecules/Top10OwnersSheet.swift").read_text(encoding="utf-8")
    page = _block(_code(source), "struct Top10OwnersInfoSheet")
    (told,) = re.findall(r'title: "Percentage \(5\.2%\)",\s*description: "([^"]+)"', page)
    assert told.startswith("The portion of all outstanding shares owned by this entity. ")
    for words in ("insider", "two share classes", "Class A and Class B", "more than the Insiders total"):
        assert words in told
