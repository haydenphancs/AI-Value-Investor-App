"""How many US shares a foreign company has, by its own paper, and when FMP's count is wrong
(`app/utils/depositary_shares.py`, 2027-01-01). Pure functions, no I/O.

One US share (ADS) of most foreign companies stands for several ordinary shares, or for part of one.
FMP counted the US shares of 27 of the 352 companies checked that day wrong, up to fifty times.
`recorded_us_shares_2027_01_01.json` holds the counts that were measured; ONC.htm, SMFG.htm and
SMFG_report.htm are SEC's own pages. The reading of a filing and the screens that show a market
value: test_us_shares_of_foreign_companies_2027_01_01.py.
"""
from __future__ import annotations

import time
from datetime import date, timedelta

import pytest

from app.utils import depositary_shares as ads
from app.utils import share_classes as sc

from _share_class_fakes import CLASS_A, CLASS_B, cover_html, genuine_page, recorded

_TODAY = date(2027, 1, 1)


# ── what one US share stands for ────────────────────────────────────────────


@pytest.mark.parametrize("ratio, title", [
    (13, "American Depositary Shares, each representing 13 Ordinary Shares, par value $0.0001 per share"),
    # The pages as SEC makes them lose the blank between two words.
    (1, "American Depositary Shares, each representingone Ordinary Share, par value oneNew Israeli Shekel per share"),
    (4, "American Depositary Shares, each representing fourordinary shares, par value US$0.00002 per share"),
    (48, "American Depositary Shares, each representing forty-eightClass A ordinary shares"),
    (7, "American Depositary Shares ( eachrepresenting seven Class A ordinary shares,par value US$0.00001 per share)"),
    (25, "American Depositary Shares, or ADSs,each representing 25 common shares"),
    (20, "American Depositary Shares (ADS(s)), each ADSrepresenting the right to receive twenty (20) Ordinary "
         "Shares ofAmarin Corporation plc"),
    # Every way to write a number.
    (2.5, "American Depositary Shares,each representing 2.5 ordinary shares"),
    (100, "American Depositary Shares, each representing one hundred Ordinary Shares, par value NIS 0.1"),
    (80, "American Depositary Shares, each representing eighty (80) ordinary shares, no par value per share"),
    (10_000, "American Depositary Shares, each representing ten thousand (10,000) Ordinary Shares (1)"),
    (2_160, "American Depository Shares, each representing 2,160 ordinary shares"),
    (0.5, "American Depositary Shares, eachrepresenting one-half of one share ofCommon Stock"),
    (0.5, "American Depositary Shares, each representing ½ of one ordinary share"),
    (1.5, "American Depositary Shares, each representing one and one-half ordinary shares"),
    (1.5, "American Depositary Shares, each representing one and a half (1.5) ordinary shares"),
    (1.5, "American Depositary Shares, each representing 1 1/2 ordinary shares"),
    (2.25, "American Depositary Shares, each representing 2¼ ordinary shares"),
    (1, "American Depositary Shares (evidenced by Depositary Receipts) each representing one ordinary share of "
        "the nominal amount of 3 1/2 pence each"),
    (4, "American Depositary Shares, each representing four 25p ordinary shares"),
    # Several US shares for a number of ordinary ones.
    (1 / 3, "American Depositary Shares, each three representing one Class A common share"),
    (2 / 3, "American depositary shares, every threerepresenting two Class A ordinary shares"),
    (40 / 3, "American depositary shares, every 3 of which represent 40 Class A common shares"),
    (2.3, "American depositary shares, each ten(10) American depositary shares representing twenty-three (23) "
          "ordinary shares"),
    (0.05, "American Depositary Shares, or ADSs, each twenty (20) ADSsrepresenting one (1) Common Share"),
    (2_400, "American depositary shares (one American depositary share representing two thousand four hundred "
            "(2,400) Class A ordinary shares"),
    # Other words around it.
    (1, "American depository shares (the “ADSs”), each of which represents one share"),
    (6, "American Depositary Shares, each represented by Six Equity Shares, par value ₹ 10per share"),
    (400, "American Depositary Shares (“ADS”), each representing the right to receive 400 Shares of Common Stock"),
    (100, "American Depositary Share representing 100 Series B Shares, par value 50 Rupiah per share"),
    (1, "Series B common shares, in the form of American Depositary Shares each representing one Series B share"),
    (5, "One American Depositary Share represents five Ordinary Shares"),
])
def test_the_ratio_companies_print_in_a_title(ratio, title):
    assert ads.shares_per_ads(title) == pytest.approx(ratio)


@pytest.mark.parametrize("text", [
    "American Depositary Shares",                                                   # does not say
    "American Depositary Shares representing ordinary shares",
    "American Depositary Shares, each representing ten",                            # cut off by SEC
    "American depositary shares, each representing one Class A",
    "Ordinary Shares, as represented by American Depositary Shares",                # the other way round
    "274,057 shares representing 5% of the share capital",                          # no US share at all
    # It stands for something else than ordinary shares, which the cover does not count.
    "American Depositary Shares, each representing one Preferred Share",
    "American Depositary Shares, each representing 10 units",
    "American Depositary Shares, each representing 20 ordinary participation certificates",
    # Two numbers: which is today's?
    "Ordinary Shares American Depositary Shares, each representing 200 Ordinary Shares (each representing 10 "
    "Ordinary Shares prior to September 28, 2026)",
    "American Depositary Shares, each representing thirteen (10) ordinary shares",
    "American Depositary Shares, each representing two (2) and one-half ordinary shares",
    "American Depositary Shares, each representing one one-hundredth of one ordinary share",
    "American Depositary Shares, each representing 2 and 3/2 ordinary shares",
    "American Depositary Shares, each representing zero ordinary shares",
    "", None, 13, b"American Depositary Shares, each representing 13 Ordinary Shares",
])
def test_without_one_clear_number_there_is_no_ratio(text):
    assert ads.shares_per_ads(text) is None


_FIRST_PAGE = "<p>American Depositary Shares, each representing {} ordinary shares</p>"


def test_sumitomos_report_says_what_its_cover_page_leaves_out():
    """Its US share is 3/5 of an ordinary one: "each American Depositary Share representing 3/5 of
    one share of the registrant's common stock", under the table of its securities."""
    assert ads.shares_per_ads(*ads.ads_titles(sc.parse_cover_page(genuine_page("SMFG")), "SMFG")) is None
    assert ads.ratio_in_document(genuine_page("SMFG_report")) == pytest.approx(0.6)


@pytest.mark.parametrize("document, ratio", [
    (_FIRST_PAGE.format("two"), 2),
    # The pages after the first tell of ratios of the past.
    (_FIRST_PAGE.format("two") + "<p>Indicate by check mark whether</p>" + "<p>x</p>" * 400
     + "Until 2020 " + _FIRST_PAGE.format("ten"), 2),
    ("<p>American Depositary Shares</p><p>Indicate by check mark whether</p>" + "<p>x</p>" * 400
     + "Until 2020 " + _FIRST_PAGE.format("ten"), None),
    ("x" * 20_000 + _FIRST_PAGE.format("ten"), None),
    # What no reader sees does not count: the data ahead of the page, a script, a style sheet.
    ("<ix:header>" + _FIRST_PAGE.format("ten") + "</ix:header>" + _FIRST_PAGE.format("two"), 2),
    ("<script>" + "one ADS represents ten ordinary shares;" + "</script>" + _FIRST_PAGE.format("two"), 2),
    # The part that was read ends within those data: the page itself was not seen.
    ("<ix:header>" + _FIRST_PAGE.format("two"), None),
    (_FIRST_PAGE.format("two") + _FIRST_PAGE.format("ten"), None),
    ("", None), (None, None), (b"<p></p>", None),
])
def test_only_the_first_page_of_a_report_is_asked(document, ratio):
    assert ads.ratio_in_document(document) == ratio


@pytest.mark.parametrize("start, rest", [
    ("<", "a"), ("", "<"), ("", "<p>x</p>"), ("<img src='", "A"),
], ids=["a tag that never closes", "tags that never begin", "small tags", "a picture cut off"])
def test_a_long_report_is_read_in_no_time(start, rest):
    """The server reads a megabyte of whatever a company files. A short one first: where the time grows
    with the square of the length, that one takes seconds and the long one a night."""
    for length, seconds in ((40_000, 1), (1_000_000, 5)):
        began = time.perf_counter()
        assert ads.ratio_in_document(start + rest * (length // len(rest))) is None
        assert time.perf_counter() - began < seconds


# ── the cover page ──────────────────────────────────────────────────────────


def test_genuine_pages_name_the_us_share_and_count_the_ordinary_ones():
    onc, smfg = (sc.parse_cover_page(genuine_page(s)) for s in ("ONC", "SMFG"))
    assert onc.ordinary == 1_484_939_031 and onc.as_of == date(2026, 10, 30)
    assert [ads.shares_per_ads(t) for t in ads.ads_titles(onc, "onc")] == [13]
    assert smfg.ordinary == 3_827_498_140 and smfg.as_of == date(2026, 3, 31)
    assert ads.ads_titles(smfg, "SMFG") == ("American Depositary Shares",)
    # The page of one company says nothing about another ticker, and no page says nothing at all.
    assert ads.ads_titles(onc, "SMFG") == ads.ads_titles(None, "ONC") == ()
    assert ads.ads_titles(sc.parse_cover_page(genuine_page("UPS")), "UPS") == ()


_ADS_LINE = ("American Depositary Shares", "x_AdsMember")
_PREFERRED = ("Preferred shares", "us-gaap_PreferredStockMember")


@pytest.mark.parametrize("lines, ordinary", [
    ([((None, ""), 100e6)], 100e6),
    ([(CLASS_A, 60e6), (CLASS_B, 40e6)], 100e6),
    ([((None, ""), 100e6), (CLASS_A, 60e6), (CLASS_B, 40e6)], 100e6),      # their sum above them
    ([(CLASS_A, 60e6), (CLASS_B, 40e6), (_ADS_LINE, 7e6)], 100e6),         # the same shares again
    # Lines that cannot be added up.
    ([((None, ""), 90e6), (CLASS_A, 60e6), (CLASS_B, 40e6)], None),
    ([(CLASS_A, 60e6), (_PREFERRED, 40e6)], None),
    ([(CLASS_A, 60e6), (CLASS_B, "about 40")], None),
])
def test_the_ordinary_shares_of_a_page(lines, ordinary):
    assert sc.parse_cover_page(cover_html(lines)).ordinary == ordinary


# ── the judgement ───────────────────────────────────────────────────────────


def _page(ordinary, as_of=date(2026, 10, 30)):
    return sc.CoverPage((), frozenset(), as_of, ordinary=ordinary)


def _judge(listed, ordinary, ratio, statement=None, as_of=date(2026, 10, 30), then=None, symbol="ONC"):
    page = _page(ordinary, as_of)
    ratio, change = ads.ratio_of_today(symbol, ratio, as_of)
    return ads.judge_us_shares(listed=listed, page=page, ratio=ratio,
                               today=_TODAY, statement=statement, then=then, change=change)


def test_every_company_measured():
    """28 of the 283 whose paper tells get another count, and every other one keeps FMP's: Toyota,
    Alibaba and the rest of the large ones among them."""
    data = recorded("recorded_us_shares_2027_01_01")
    repaired = {}
    for symbol, (listed, ordinary, ratio, day, statement) in data["companies"].items():
        verdict = _judge(listed, ordinary, ratio, statement, date.fromisoformat(day),
                         data["then"].get(symbol), symbol)
        if verdict.whole is not None:
            repaired[symbol] = [round(verdict.whole.total), verdict.reason]
            assert verdict.whole.us_shares, symbol
            assert verdict.whole.changed == ((2.0, 20.0) if symbol == "LU" else None), symbol
    assert repaired == data["repaired"] and (len(repaired), len(data["companies"])) == (28, 283)
    assert repaired["ONC"] == [114_226_079, "us_shares_missing"]
    assert repaired["SMFG"] == [6_379_163_567, "ordinary_shares_counted"]
    assert repaired["LU"] == [86_668_889, "ads_ratio_changed"]
    large = {"TM", "BABA", "SONY", "PDD", "NIO", "LI", "JD", "NTES", "LEGN", "MUFG", "AMX", "UMC"}
    assert large < set(data["companies"]) - set(repaired)


_M = 1e6


@pytest.mark.parametrize("listed, ordinary, ratio, statement, reason", [
    # Within a tenth of the paper's 100M US shares, either way.
    (109.9, 1000, 10, 100.0, "us_shares_agree"), (91.0, 1000, 10, 100.0, "us_shares_agree"),
    # Ten times too few: divided by the ten a second time. FMP's own statement has the same fault.
    (10.4, 1000, 10, 10.0, "ads_ratio_applied_twice"), (9.6, 1000, 10, None, "ads_ratio_applied_twice"),
    (1000, 10, 1 / 10, None, "ads_ratio_applied_twice"),                          # too many, by ten
    (11.1, 1000, 10, 100.0, "gap_too_large"), (8.9, 1000, 10, 100.0, "gap_too_large"),
    # Studio City: FMP had counted its listed class alone.
    (48.147, 842.864, 4, None, "ads_ratio_applied_twice"),
    # One for one, nearly: every count is "off by the ratio" there.
    (80, 104, 1.04, 100.0, "us_shares_missing"), (87.5, 109, 1.09, None, "fmp_may_be_newer"),
    # A smaller gap needs the newest statement on the paper's side, and nothing else asks for one.
    (80, 1000, 10, None, "no_statement"), (1000, 1000, 10, None, "no_statement"),
    (80, 1000, 10, 102.9, "us_shares_missing"), (80, 1000, 10, 97.1, "us_shares_missing"),
    (80, 1000, 10, 103.1, "statement_disagrees"), (80, 1000, 10, 80.0, "statement_disagrees"),
    (67, 1000, 10, 100.0, "us_shares_missing"), (66, 1000, 10, None, "gap_too_large"),
    # Toyota bought back a tenth of its shares soon after its paper: FMP knew first.
    (87.1, 1000, 10, None, "fmp_may_be_newer"), (86.9, 1000, 10, 100.0, "us_shares_missing"),
    # Too many is only believed when it is the ordinary shares, or a round number of times them.
    (1000, 1000, 10, 100.0, "ordinary_shares_counted"), (1029, 1000, 10, 100.0, "ordinary_shares_counted"),
    (2000, 1000, 10, 100.0, "ordinary_shares_counted"), (1000, 100, 1, 100.0, "ordinary_shares_counted"),
    (1000, 1000, 10, 1000.0, "statement_disagrees"),
    (1031, 1000, 10, None, "fmp_may_be_newer"), (130, 1000, 10, 100.0, "fmp_may_be_newer"),
])
def test_a_gap_alone_never_overrules_fmp(listed, ordinary, ratio, statement, reason):
    verdict = _judge(listed * _M, ordinary * _M, ratio, statement and statement * _M)
    assert verdict.reason == reason
    assert (verdict.whole is not None) is (reason in ads.US_SHARE_REPAIRS)
    if verdict.whole is not None:
        assert verdict.whole.total == pytest.approx(ordinary * _M / ratio)


@pytest.mark.parametrize("listed, ratio, then, reason", [
    (150, 2 / 3, None, "no_count_of_then"),                                       # asks for it
    (150, 2 / 3, 165, "ads_ratio_applied_twice"), (150, 2 / 3, 123, "ads_ratio_applied_twice"),
    (150, 2 / 3, 122, "fmp_may_be_newer"), (150, 2 / 3, 100, "fmp_may_be_newer"),
    (150, 2 / 3, 0, "fmp_may_be_newer"),                                          # it has none
    (67, 1.5, 67, "ads_ratio_applied_twice"), (67, 1.5, 100, "no_statement"), (67, 1.5, 0, "no_statement"),
    # From two on the gap itself tells, whichever way it goes.
    (50, 2, None, "ads_ratio_applied_twice"), (200, 1 / 2, None, "ads_ratio_applied_twice"),
])
def test_a_small_ratio_needs_a_count_that_was_wrong_from_the_start(listed, ratio, then, reason):
    """FMP's count of 1.5 times the paper's may come from two thirds applied twice, or from shares the
    company issued since. Only the first was wrong in the very quarter the paper was made in."""
    verdict = _judge(listed * _M, 100 * _M * ratio, ratio, then=then and then * _M)
    assert verdict.reason == reason and (verdict.whole is None) is (reason not in ads.US_SHARE_REPAIRS)


@pytest.mark.parametrize("page, reason", [
    (_page(None), "no_ordinary_count"),
    (_page(1e9, None), "cover_undated"),
    (_page(1e9, _TODAY - timedelta(days=551)), "cover_too_old"),
    (_page(1e9, _TODAY - timedelta(days=550)), "ads_ratio_applied_twice"),
])
def test_a_page_that_cannot_speak_for_today(page, reason):
    verdict = ads.judge_us_shares(listed=10e6, page=page, ratio=10, today=_TODAY, statement=100e6)
    assert verdict.reason == reason


def test_which_of_fmps_figures_per_share_are_off_too():
    """Converted twice, FMP's statements have the same fault: their counts are brought along, and
    the earnings per share stay its own, off as they are. RERE's count of one quarter had been right."""
    twice, whole = (_judge(n, 1e9, 10, 100e6).whole for n in (10e6, 1e9))
    assert twice.us_shares and twice.eps_off and twice.own_count(11e6) == pytest.approx(110e6)
    listed, ordinary, ratio, day, stated = recorded("recorded_us_shares_2027_01_01")["companies"]["RERE"]
    rere = _judge(listed, ordinary, ratio, stated, date.fromisoformat(day), stated).whole
    assert [round(rere.own_count(n) / 1e6) for n in (stated, 242.1e6)] == [241, 242]
    assert whole.us_shares and not whole.eps_off and whole.own_count(1e9) == 1e9
    assert twice.describes(10.1e6) and not twice.describes(99e6), "a row FMP has fixed is left alone"
    row = sc.whole_quote_row({"price": 21.8, "marketCap": 21.8e9}, whole, lambda symbol: None)
    assert row["marketCap"] == pytest.approx(2.18e9), "ten times too much before"
    left_out = sc.WholeCount(752e6, (sc.CountedClass(100e6, False), sc.CountedClass(752e6, True)))
    assert not left_out.us_shares and left_out.own_count(752e6) == 752e6


# ── a split of the US share since the paper ─────────────────────────────────

_DAY = date(2026, 3, 31)


def _closes(*prices):
    """(traded, restated) on days from two before `_DAY` on."""
    return [((_DAY + timedelta(days=i - 2)).isoformat(), traded, restated)
            for i, (traded, restated) in enumerate(prices)]


@pytest.mark.parametrize("closes, changed", [
    ([(100, 100)] * 6, False),
    ([(100, 100), (101, 101), (60, 60), (100, 100), (90, 90)], False),               # a bad day is none
    # One US share became ten: the closes from before are a tenth of what was paid.
    ([(100, 10), (100, 10), (100, 10), (100, 10), (10, 10), (10, 10)], True),
    ([(10, 100), (10, 100), (10, 100), (100, 100), (100, 100)], True),               # and the reverse
    ([(104, 100), (104, 100), (104, 100), (100, 100)], False),                       # a dividend, rounding
    ([(106, 100), (106, 100), (106, 100), (100, 100)], True),
    # Nobody has restated anything yet, and the price fell to a tenth overnight.
    ([(100, 100), (100, 100), (100, 100), (10, 10), (10, 10)], True),
    ([(100, 100), (100, 100), (100, 100), (179, 179), (179, 179)], False),
    ([(100, 100), (100, 100), (100, 100), (181, 181), (181, 181)], True),
    # While a session runs, FMP's two series each have a live price of their own.
    ([(100, 100), (100, 100), (100, 100), (108, 100)], False),
    # Nothing from before the day of the count: nobody can tell.
    ([], None),
])
def test_a_split_since_the_count_is_seen_in_the_prices(closes, changed):
    assert ads.changed_since(_DAY, _closes(*closes)) is changed


def test_only_the_prices_since_the_count_matter():
    split_before = [("2025-06-01", 100.0, 10.0), ("2026-03-30", 10.0, 10.0), ("2026-04-01", 10.0, 10.0)]
    assert ads.changed_since(_DAY, split_before) is False
    # The close of the count's own day may be from before or after the count.
    assert ads.changed_since(_DAY, split_before[2:]) is None
    assert ads.changed_since(_DAY, [("2026-03-31", 10.0, 10.0), ("2026-04-01", 10.0, 10.0)]) is None


# ── who is asked about ──────────────────────────────────────────────────────


@pytest.mark.parametrize("rows, foreign", [
    ([{"isAdr": True, "country": "US"}], True),                       # Legend Biotech's row
    ([{"isAdr": False, "country": "NL"}], True),                      # AgomAb's: FMP does not mark it
    ([{"symbol": "ONC"}, {"country": "CH"}], True),                   # a quote, and the profile beside it
    ([{"isAdr": False, "country": "US"}], False), ([{"country": " us "}], False),
    ([{"country": ""}], False), ([{"country": None}], False), ([{"isAdr": "true"}], False),
    ([None, "x", 7, [], {}], False), ([], False),
])
def test_whose_us_share_may_be_a_depositary_one(rows, foreign):
    assert ads.may_be_ads(*rows) is foreign


@pytest.mark.parametrize("ratio, same", [(1, True), (1.09, True), (0.92, True), (1.2, False), (0.6, False)])
def test_one_us_share_for_one_ordinary_share(ratio, same):
    assert ads.one_for_one(ratio) is same


@pytest.mark.parametrize("end, recent", [
    (_TODAY - timedelta(days=300), True), (_TODAY - timedelta(days=301), False), (None, False)])
def test_how_old_a_statement_may_be(end, recent):
    assert ads.statement_is_recent(end, _TODAY) is recent
