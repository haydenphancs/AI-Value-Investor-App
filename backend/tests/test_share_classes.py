"""The rule that puts a left-out share class back into a market cap (2026-12-25).

FMP's current market cap is a price times a share count from the newest filing's cover page, and for
some companies with two classes of stock it keeps only the listed one. `app/utils/share_classes.py`
repairs a cap only when the company's own filing explains the gap. Pure functions, no I/O.

Every awkward company asserts the right degraded answer: FMP's figure untouched, or no figure at all.
"""
from __future__ import annotations

import copy
from datetime import date

import pytest

from app.utils import share_classes as sc
from app.utils.share_classes import CountedClass, CoverClass, CoverPage, WholeCount, judge

from _share_class_fakes import CLASS_A, CLASS_B, cover_html, genuine_page, one_class, recorded, two_classes

_AS_OF = date(2026, 10, 30)


def _page(*classes, symbols=("TWO",), as_of=_AS_OF, problem=None) -> CoverPage:
    """``classes``: a count in millions, or (count, the class's own ticker)."""
    rows = [c if isinstance(c, tuple) else (c, None) for c in classes]
    return CoverPage(
        tuple(CoverClass(f"Class {chr(65 + i)}", n * 1e6, s) for i, (n, s) in enumerate(rows)),
        frozenset(sc.symbol_key(s) for s in symbols), as_of, problem)


def _judge(listed, stated, page, symbol="TWO", **kwargs):
    return judge(symbol, listed=listed * 1e6, statement=stated * 1e6, page=page, **kwargs)


def _no_price(symbol):
    raise AssertionError(f"asked for a price of {symbol}")


# ── SEC's own pages ─────────────────────────────────────────────────────────


def test_a_genuine_page_gives_one_count_per_class():
    page = sc.parse_cover_page(genuine_page("UPS"))
    assert [(c.label, c.shares, c.symbol) for c in page.classes] == [
        ("Class A common stock", 99_812_037, None), ("Class B common stock", 751_657_335, "UPS")]
    # Its two listed notes have tickers of their own ("UPS28"), and are not common stock.
    assert page.symbols == {"UPS"} and page.as_of == date(2026, 10, 15) and page.problem is None


def test_a_genuine_foreign_page_uses_the_ifrs_heading():
    page = sc.parse_cover_page(genuine_page("GRAB"))
    assert [(c.shares, c.symbol) for c in page.classes] == [
        (3_969_290_878, "GRAB"), (128_355_800, None)]


def test_genuine_pages_with_a_ticker_per_class():
    fox = sc.parse_cover_page(genuine_page("FOXA"))
    assert [(c.shares, c.symbol) for c in fox.classes] == [
        (201_552_650, "FOXA"), (220_248_764, "FOX")]
    # Molson Coors also lists two exchangeable classes: they turn into the other two, so counting
    # them beside those would be guessing.
    tap = sc.parse_cover_page(genuine_page("TAP"))
    assert [(c.shares, c.symbol) for c in tap.classes] == [
        (2_563_034, "TAP.A"), (173_017_657, "TAP")]


def test_a_genuine_page_with_five_classes():
    page = sc.parse_cover_page(genuine_page("V"))
    assert [(c.shares, c.symbol) for c in page.classes] == [
        (1_724_473_215, "V"), (2_180_148, None), (486_669, None), (60_589_871, None),
        (9_080_220, None)]


# ── reading a page ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("junk", [
    None, "", 7, b"bytes", "<html></html>", '<table class="report">', "<table></table>",
    '<table class="report"><tr><td class="pl">no numbers</td></tr>',
])
def test_what_is_not_a_cover_page_is_none(junk):
    assert sc.parse_cover_page(junk) is None


def test_the_built_page_reads_like_a_genuine_one():
    page = sc.parse_cover_page(two_classes(
        99_812_037, 751_657_335, symbol="UPS", security="Class B common stock, par value $0.01 per share"))
    genuine = sc.parse_cover_page(genuine_page("UPS"))
    assert page == genuine


# NuScale's newest cover (10-Q of October 2026) as SEC prints it: one listed class, named with its
# ticker above both classes, which have only their counts.
_SMR_CLASSES = [(("Class A", "us-gaap_CommonClassAMember"), 410_568_229),
                (("Class B", "us-gaap_CommonClassBMember"), 19_332_018)]
_SMR_TITLE = "Class A common stock, $0.0001 par value per share"


def _smr_cover(security=_SMR_TITLE, *, symbol="SMR", classes=_SMR_CLASSES):
    return cover_html(classes, symbol=symbol, security=security, dates=("Sep. 30, 2026", "Oct. 30, 2026"))


def test_the_one_listed_class_is_named_above_the_classes():
    page = sc.parse_cover_page(_smr_cover())
    assert [(c.label, c.shares, c.symbol) for c in page.classes] == [
        ("Class A", 410_568_229, "SMR"), ("Class B", 19_332_018, None)]
    assert page.symbols == {"SMR"} and page.as_of == date(2026, 10, 30)


@pytest.mark.parametrize("security", [
    None,
    "Common stock, $0.0001 par value per share",                                       # which class?
    "Class C capital stock",                                                           # not counted here
    "Class A and Class B common stock",                                                # which of the two?
    "Units, each consisting of one share of Class A common stock and one-half of one warrant",
    "Warrants, each exercisable for one share of Class A common stock",
    "American depositary shares, each representing two Class A ordinary shares",
    "ADSs, each representing two Class A ordinary shares",
])
def test_a_title_that_is_not_one_of_the_classes_gives_no_class_a_ticker(security):
    page = sc.parse_cover_page(_smr_cover(security))
    assert [(c.shares, c.symbol) for c in page.classes] == [(410_568_229, None), (19_332_018, None)]


def test_two_securities_above_the_classes_give_no_class_a_ticker():
    """Which title belongs to which ticker is then not said."""
    html = _smr_cover()
    row = html[html.index("<tr class=\"re\">\n<td class=\"pl\" valign=\"top\"><a class=\"a\" "
                          "href=\"javascript:void(0);\" onclick=\"Show.showAR( this, 'defref_dei_TradingSymbol'"):]
    row = row[:row.index("</tr>\n") + 6]
    twice = html.replace(row, row + row.replace("SMR", "SMR.B"), 1)
    page = sc.parse_cover_page(twice)
    assert page.symbols == {"SMR", "SMRB"}
    assert [c.symbol for c in page.classes] == [None, None]


def test_a_classs_own_ticker_is_not_replaced_by_the_one_above():
    page = sc.parse_cover_page(_smr_cover(classes=[
        (*_SMR_CLASSES[0], "SMR.A"), (*_SMR_CLASSES[1], "SMR.B")]))
    assert [c.symbol for c in page.classes] == ["SMR.A", "SMR.B"]
    # Two parts of the same class: nobody knows which one is meant.
    page = sc.parse_cover_page(_smr_cover(classes=[_SMR_CLASSES[0], (("Class A, held in trust", "x_TrustMember"), 5e6)]))
    assert [c.symbol for c in page.classes] == [None, None]


def test_a_part_about_the_company_that_counts_shares_keeps_its_ticker():
    """Class A twice: once above the classes with the ticker, once under its heading. Two owners of
    one ticker would leave the row without a class."""
    page = sc.parse_cover_page(_smr_cover(classes=[((None, ""), 410_568_229), *_SMR_CLASSES]))
    assert [(c.shares, c.symbol) for c in page.classes] == [
        (410_568_229, "SMR"), (410_568_229, None), (19_332_018, None)]
    # The sum of the classes is no class: it is dropped, and its ticker goes to the one it names.
    page = sc.parse_cover_page(_smr_cover(classes=[((None, ""), 429_900_247), *_SMR_CLASSES]))
    assert [(c.shares, c.symbol) for c in page.classes] == [(410_568_229, "SMR"), (19_332_018, None)]


@pytest.mark.parametrize("title, factor", [
    ("Cover - shares", 1), ("Cover - shares shares in Thousands", 1e3),
    ("Cover - USD ($) shares in Millions", 1e6), ("Cover - USD ($) $ in Billions", 1),
])
def test_a_page_in_thousands_or_millions_of_shares_is_scaled(title, factor):
    page = sc.parse_cover_page(two_classes(100, 752, title=title))
    assert [c.shares for c in page.classes] == [100 * factor, 752 * factor]


@pytest.mark.parametrize("text", ["1,234 shares", "1 234 567", "(1,234)", "-5", "n/a", "1,23,456",
                                  "12.5%", "three"])
def test_a_count_that_is_not_one_clear_number_spoils_the_page(text):
    """Leaving that class out would call the rest the whole company."""
    page = sc.parse_cover_page(cover_html([(CLASS_A, text), (CLASS_B, 752)], symbol="TWO"))
    assert page.problem == "unreadable_count" and page.classes == ()
    assert _judge(752, 852, page).whole is None


@pytest.mark.parametrize("label, member", [
    ("Class A Warrants", "x_WarrantMember"),
    ("Pre-funded warrants", "x_PreFundedWarrantsMember"),
    ("Series B Preferred Stock", "us-gaap_SeriesBPreferredStockMember"),
    ("6.5% Notes due 2030", "x_NotesMember"),
    ("Exchangeable shares", "x_ExchangeableSharesMember"),
    ("Fully diluted shares", "x_FullyDilutedMember"),
    ("Partnership interests", "x_InterestsMember"),
    ("Units", "x_UnitsMember"),
    ("Subscription rights", "x_RightsMember"),
    ("Treasury shares", "x_TreasuryStockMember"),
])
def test_what_is_not_common_stock_is_never_added(label, member):
    page = sc.parse_cover_page(cover_html(
        [(CLASS_A, 752), ((label, member), 100)], symbol="TWO"))
    assert [c.shares for c in page.classes] == [752]


@pytest.mark.parametrize("label, member", [
    ("Class B common stock (Note 15)", "us-gaap_CommonClassBMember"),
    ("Voting Rights Class B Common Stock", "x_VotingRightsClassBMember"),
    ("Multiple Voting Shares", "x_MultipleVotingSharesMember"),
    ("Class V", "x_CommonClassVMember"),
])
def test_a_class_of_common_stock_with_a_misleading_name_still_counts(label, member):
    page = sc.parse_cover_page(cover_html([(CLASS_A, 752), ((label, member), 100)], symbol="TWO"))
    assert [c.shares for c in page.classes] == [752, 100]


@pytest.mark.parametrize("label, axis", [
    ("Subsidiary One", "dei_LegalEntityAxis"),
    # Two headings in one: that class's shares at one owner.
    ("Class A common stock | Subsidiary One", "us-gaap_StatementClassOfStockAxis"),
])
def test_a_count_under_a_subsidiarys_heading_is_not_a_class(label, axis):
    page = sc.parse_cover_page(cover_html(
        [((None, ""), 1000), ((label, "x_OneMember"), 250)], symbol="TWO", axis=axis))
    assert [c.shares for c in page.classes] == [1000]


def test_a_depositary_count_cannot_be_added():
    page = sc.parse_cover_page(cover_html(
        [(CLASS_A, 752), (("American Depositary Shares", "x_AdsMember"), 100)], symbol="TWO"))
    assert page.problem == "depositary_count"


def test_a_line_that_is_the_total_of_the_others_is_dropped():
    page = sc.parse_cover_page(cover_html(
        [((None, ""), 852), (CLASS_A, 100), (CLASS_B, 752)], symbol="TWO"))
    assert [c.shares for c in page.classes] == [100, 752]


def test_a_class_about_as_large_as_the_others_together_is_still_a_class():
    page = sc.parse_cover_page(cover_html(
        [(CLASS_A, 500), (CLASS_B, 300), (("Class C", "us-gaap_CommonClassCMember"), 210)],
        symbol="TWO"))
    assert [c.shares for c in page.classes] == [500, 300, 210]


def test_a_footnote_mark_beside_a_count_is_not_a_count():
    html = one_class(1000, dates=("Oct. 30, 2026",))
    cell = '<td class="nump">1,000<span></span>\n</td>\n'
    assert html.count(cell) == 1
    marked = html.replace(cell, cell + '<td class="fn"><sup>[1]</sup></td>\n')
    page = sc.parse_cover_page(marked)
    assert page.problem is None and page.classes[0].shares == 1000


def test_a_page_of_megabytes_is_not_read():
    html = one_class(1000)
    assert sc.parse_cover_page(html.replace("</table>", " " * 1_000_000 + "</table>", 1)) is None


def test_of_two_dates_the_later_count_is_todays():
    html = one_class(0, dates=("Jan. 31, 2026", "Oct. 30, 2026"))
    cells = '<td class="text">&#160;<span></span>\n</td>\n<td class="nump">0<span></span>'
    assert html.count(cells) == 1
    page = sc.parse_cover_page(html.replace(
        cells, '<td class="nump">900<span></span>\n</td>\n<td class="nump">1,000<span></span>'))
    assert page.classes[0].shares == 1000 and page.as_of == date(2026, 10, 30)
    # Two classes counted on different days: the page speaks for the later one.
    split = two_classes(100, 752).replace(
        '<td class="nump">752<span></span>\n</td>\n', '<td class="nump"></td>\n')
    split = split.replace('<td class="text">&#160;<span></span>\n</td>\n<td class="nump"></td>',
                          '<td class="nump">752<span></span>\n</td>\n<td class="nump"></td>')
    page = sc.parse_cover_page(split)
    assert [c.shares for c in page.classes] == [100, 752] and page.as_of == date(2026, 10, 15)


# ── a class left out ────────────────────────────────────────────────────────


def test_the_listed_class_alone_is_put_right():
    """United Parcel Service, 2026-12-23: FMP valued 751.7M class B shares, without 99.8M class A."""
    page = sc.parse_cover_page(genuine_page("UPS"))
    verdict = judge("UPS", listed=751_657_335, statement=851_000_000, page=page)
    assert verdict.reason == "class_left_out" and verdict.whole.known
    assert verdict.whole.total == 851_469_372
    assert verdict.whole.cap(115.23, 751_657_335, _no_price) == pytest.approx(851_469_372 * 115.23)


def test_a_cap_that_already_counts_every_class_is_not_even_questioned():
    """Meta, Berkshire: FMP's current cap was the right side there."""
    assert not sc.count_looks_short(851.5e6, 851.0e6)
    assert not sc.count_looks_short(851.5e6, 700e6), "a statement that left a class out itself"
    verdict = _judge(851.5, 880, _page(100, 752))
    assert (verdict.whole, verdict.reason) == (None, "all_classes_counted")


def test_a_buyback_is_not_a_missing_class():
    """The statement's quarterly average is higher than today's count; the cover agrees with FMP."""
    assert sc.count_looks_short(45.73e6, 47.41e6)
    verdict = _judge(45.73, 47.41, _page(45.73))
    assert (verdict.whole, verdict.reason) == (None, "cover_agrees")


def test_a_buyback_beside_two_classes_is_not_a_missing_class():
    """FMP counts both classes, after a buyback of 8% in one quarter."""
    verdict = _judge(780, 850, _page(100, 680))
    assert (verdict.whole, verdict.reason) == (None, "all_classes_counted")


def test_a_votes_only_class_stays_out():
    """An "Up-C": the statement counts class A alone, as FMP does. 300M class B units have a vote."""
    verdict = _judge(200, 205, _page(200, 300))
    assert (verdict.whole, verdict.reason) == (None, "statement_sides_with_fmp")


def test_the_votes_only_class_taken_as_the_count_is_not_topped_up():
    """FMP on class B (150M) and the statement on class A (200M): their sum is nobody's count."""
    verdict = _judge(150, 200, _page(200, 150))
    assert verdict.whole is None or not verdict.whole.known


def test_a_votes_only_class_that_is_the_small_one():
    """FMP on 20M class B, the statement on 200M class A alone. The sum, 220M, is close to the
    statement too, but the statement IS class A's own count: it says nothing for class B."""
    verdict = _judge(20, 200, _page(200, 20))
    assert verdict.reason == "unclear" and verdict.whole.known is False


@pytest.mark.parametrize("stated, reason", [
    (240, "class_left_out"), (226, "class_left_out"), (217, "class_left_out"), (215, "unclear"),
])
def test_how_close_the_statement_must_be_to_every_class_together(stated, reason):
    """It leaves out unvested stock, so some percent less is normal; more than a tenth is not,
    however large the gap between the two counts is."""
    verdict = _judge(100, stated, _page(140, 100))
    assert verdict.reason == reason
    assert verdict.whole.known is (reason == "class_left_out")


@pytest.mark.parametrize("stated", [790, 800, 810])
def test_a_class_nobody_can_place_leaves_no_cap(stated):
    """The statement sides with neither count: the cap is left out, not guessed either way."""
    verdict = _judge(752, stated, _page(100, 752))
    assert verdict.reason == "unclear" and verdict.whole.known is False
    assert verdict.whole.cap(100.0, 752e6, _no_price) is None and verdict.whole.shares(752e6) is None


def test_a_small_class_never_costs_a_company_its_cap():
    verdict = _judge(1000, 1021, _page(1000, 45))
    assert (verdict.whole, verdict.reason) == (None, "gap_too_small")


def test_fmps_count_must_be_one_of_the_pages_classes():
    verdict = _judge(500, 850, _page(100, 752))
    assert (verdict.whole, verdict.reason) == (None, "no_class_matches")
    # 5% off a class's count is another number, however large the class beside it.
    verdict = _judge(715, 1052, _page(300, 752))
    assert (verdict.whole, verdict.reason) == (None, "no_class_matches")


def test_a_count_between_one_class_and_all_of_them_is_neither():
    """1,010M, with 1,000M class A and 20M class B: as likely both after a small buyback."""
    verdict = _judge(1010, 1031, _page(1000, 20))
    assert (verdict.whole, verdict.reason) == (None, "all_classes_counted")


def test_classes_of_one_size_are_told_apart_by_their_ticker_only():
    twins = _page(500, 502)
    assert _judge(501, 1002, twins).reason == "two_classes_match"
    named = _page((500, "TWO.A"), (502, "TWO"), symbols=("TWO.A", "TWO"))
    whole = _judge(501, 1002, named).whole
    assert [(c.matched, c.symbol) for c in whole.classes] == [(False, "TWO-A"), (True, None)]
    # One listed class, named above both.
    above = sc.parse_cover_page(two_classes(
        500e6, 502e6, symbol="TWO", security="Class B common stock, $0.01 par value"))
    whole = _judge(501, 1002, above).whole
    assert [(c.matched, c.symbol) for c in whole.classes] == [(False, None), (True, None)]


def test_several_listed_classes_can_be_the_ones_counted():
    """FMP on the two classes with a ticker, without the third that has none."""
    page = _page((300, "TWO.A"), (400, "TWO"), 90, symbols=("TWO.A", "TWO"))
    whole = _judge(700, 790, page).whole
    assert [c.matched for c in whole.classes] == [True, True, False] and whole.total == 790e6


def test_a_preferred_share_of_the_same_company_is_another_matter():
    verdict = _judge(752, 851, _page(100, 752), symbol="TWO-PA")
    assert (verdict.whole, verdict.reason) == (None, "symbol_not_on_cover")


def test_a_ticker_with_a_class_letter_matches_its_printed_form():
    page = _page((100, "BRK.A"), (752, "BRK.B"), symbols=("BRK.A", "BRK.B"))
    whole = _judge(752, 851, page, symbol="BRK-B").whole
    assert [(c.symbol, c.matched) for c in whole.classes] == [("BRK-A", False), (None, True)]


@pytest.mark.parametrize("problem", ["unreadable_count", "depositary_count", "no_count"])
def test_a_page_that_cannot_be_added_up_changes_nothing(problem):
    verdict = _judge(752, 851, _page(symbols=("TWO",), problem=problem))
    assert (verdict.whole, verdict.reason) == (None, problem)


def test_no_page_changes_nothing():
    assert _judge(752, 851, None) == sc.Verdict(None, "no_cover_page")


# ── one class, and FMP on an old count of it ────────────────────────────────

_RISING = [(date(2026, 2, 18), 327.7e6), (date(2026, 4, 29), 390.3e6), (date(2026, 7, 29), 394.1e6)]


def _old(listed=317.9, stated=394.6, filed=396.3, *, form="10-Q", earlier=_RISING, as_of=_AS_OF):
    return _judge(listed, stated, _page(filed, as_of=as_of), form=form, earlier=earlier)


def test_a_count_below_everything_filed_in_a_year_is_put_right():
    """Lucid, 2026-12-23: FMP on 317.9M shares, every cover since February on more."""
    verdict = _old()
    assert verdict.reason == "old_count" and verdict.whole.total == 396.3e6
    # FMP's own count of that one class is the wrong figure, so none of it is kept.
    assert verdict.whole.cap(2.0, 317.9e6, _no_price) == pytest.approx(792.6e6)
    assert verdict.whole.shares(317.9e6) == 396.3e6


@pytest.mark.parametrize("kwargs, reason", [
    ({"form": "20-F"}, "foreign_cover"),
    ({"form": "40-F"}, "foreign_cover"),
    ({"form": ""}, "foreign_cover"),
    ({"as_of": None}, "cover_undated"),
    ({"stated": 360.0}, "statement_disagrees"),
    ({"stated": 415.0}, "statement_disagrees"),
    ({"earlier": ()}, "too_few_covers"),
    ({"earlier": _RISING[:2]}, "too_few_covers"),
    # SEC's history ends with the newest page itself, which is not an earlier one.
    ({"earlier": [*_RISING[1:], (_AS_OF, 396.3e6)]}, "too_few_covers"),
    ({"earlier": [(date(2024, 7, 1), 300e6), *_RISING[1:]]}, "too_few_covers"),
    ({"earlier": [(d, 396e6) for d, _ in _RISING]}, "count_not_rising"),
    ({"earlier": [(d, 420e6) for d, _ in _RISING]}, "count_not_rising"),
    ({"earlier": [(_RISING[0][0], 317e6), *_RISING[1:]]}, "count_not_rising"),
    # One new share for two old ones: every filed count is the old kind.
    ({"listed": 198.0}, "gap_too_large"),
    ({"listed": 380.0}, "cover_agrees"),
])
def test_an_old_count_is_never_assumed(kwargs, reason):
    verdict = _old(**kwargs)
    assert (verdict.whole, verdict.reason) == (None, reason)


# NuScale (2026-12-28), every class together on the covers of the year before its newest one. FMP
# was on 298.18M: about the total of October 2025, from before 131M class B shares became class A
# ones (111.4M of them) and new class A shares were sold.
_SMR = [(date(2025, 10, 31), 298_476_875), (date(2026, 2, 20), 338_016_328),
        (date(2026, 4, 30), 365_481_156), (date(2026, 7, 30), 429_723_272)]


def _smr(listed=298.177938, stated=410.458377, a=410.568229, b=19.332018, *, form="10-Q",
         earlier=_SMR, as_of=date(2026, 10, 30), ticker="SMR"):
    page = _page((a, ticker), b, symbols=("SMR",), as_of=as_of)
    return _judge(listed, stated, page, symbol="SMR", form=form, earlier=earlier)


def test_an_old_count_of_a_company_with_two_classes_is_put_right():
    """The statement counts the class with a share in the earnings, so that one is the company's."""
    verdict = _smr()
    assert verdict.reason == "old_count" and verdict.whole.known
    assert verdict.whole.total == 410_568_229
    assert verdict.whole.cap(3.03, 298_177_938, _no_price) == pytest.approx(1_244_021_734, rel=1e-9)
    # A row FMP has put right in the meantime is left as it is.
    assert not verdict.whole.describes(410_568_229) and not verdict.whole.describes(429_900_247)


def test_an_old_count_is_put_right_from_the_page_as_sec_prints_it():
    """2026-12-30: live, NuScale stayed on FMP's 298M. The ticker was looked for among the classes
    only, so nobody knew which one is listed."""
    page = sc.parse_cover_page(_smr_cover())
    verdict = _judge(298.177938, 410.458377, page, symbol="SMR", form="10-Q", earlier=_SMR)
    assert (verdict.reason, verdict.whole.total) == ("old_count", 410_568_229)
    unnamed = sc.parse_cover_page(_smr_cover("Common stock"))
    verdict = _judge(298.177938, 410.458377, unnamed, symbol="SMR", form="10-Q", earlier=_SMR)
    assert (verdict.whole, verdict.reason) == (None, "no_class_matches")


def test_the_whole_company_when_its_statement_counts_every_class():
    verdict = _smr(stated=429.5)
    assert verdict.reason == "old_count" and verdict.whole.total == pytest.approx(429_900_247)
    # A second class with a ticker of its own is valued at its own price.
    page = _page((410.568229, "SMR"), (19.332018, "SMR.B"), symbols=("SMR", "SMR.B"),
                 as_of=date(2026, 10, 30))
    whole = _judge(298.177938, 429.5, page, symbol="SMR", form="10-Q", earlier=_SMR).whole
    assert [(c.symbol, c.matched) for c in whole.classes] == [(None, False), ("SMR-B", False)]


def _quarters(*totals):
    """The covers of the year before 2026-10-30, oldest first: every class together, in millions."""
    return [(day, n * 1e6) for (day, _), n in zip(_SMR, totals)]


@pytest.mark.parametrize("listed, stated, a, b, earlier, total", [
    # Both classes share in the earnings (Hims & Hers' real sizes). The statement's average trails
    # the growing total and comes nearer to class A; above class A's own count it holds more than it.
    (215.1, 228.0, 226.03, 8.38, (220, 224, 228, 231), 234.41),
    (221.1, 230.1, 226.03, 8.38, (222, 226, 229, 232), 234.41),
    # The listed class alone, which has shrunk since the quarter: every class together does not
    # match the statement (3.8% off), so the second reading is the one.
    (298.0, 408.0, 405.0, 19.0, (330, 350, 380, 410), 405.0),
    # Both readings match the statement. Up to the listed class's newest count it is that class,
    # above it every class.
    (298.0, 409.9, 410.0, 8.0, (330, 350, 380, 417), 410.0),
    (298.0, 410.0, 410.0, 8.0, (330, 350, 380, 417), 410.0),
    (298.0, 410.1, 410.0, 8.0, (330, 350, 380, 417), 418.0),
])
def test_which_classes_an_old_count_is_replaced_by(listed, stated, a, b, earlier, total):
    verdict = _smr(listed=listed, stated=stated, a=a, b=b, earlier=_quarters(*earlier))
    assert verdict.reason == "old_count"
    assert verdict.whole.total == pytest.approx(total * 1e6)


@pytest.mark.parametrize("covers, moves", [
    ((110, 112, 116, 120), False),   # below, at or under FMP's 115 on one of the last three covers
    ((100, 114.9, 116, 120), False),
    ((100, 115, 116, 120), False),
    ((100, 115.1, 116, 120), True),  # above it on all three: what it was a year ago does not count
])
def test_the_listed_class_alone_must_have_stood_above_an_old_count(covers, moves):
    """50M shares that only vote: with them every total stands far above FMP's 115M, although class
    A had that many shares a few months ago. A one-class company with this history stays as it is."""
    verdict = _smr(listed=115.0, stated=124.0, a=125.0, b=50.0,
                   earlier=_quarters(*(n + 50 for n in covers)))
    assert (verdict.whole is not None) is moves
    assert verdict.reason == ("old_count" if moves else "no_class_matches")
    if moves:
        assert verdict.whole.total == pytest.approx(125e6)


@pytest.mark.parametrize("listed, moves", [(393.0, False), (390.0, True)])
def test_a_small_difference_from_the_listed_class_is_left_alone(listed, moves):
    """4.5% and 5.3% below it."""
    verdict = _smr(listed=listed, earlier=_quarters(405, 415, 425, 429))
    assert (verdict.whole is not None) is moves


def test_two_classes_with_the_rows_ticker_do_not_say_which_one_is_listed():
    page = _page((200.0, "SMR"), (210.5, "SMR"), 19.3, symbols=("SMR",))
    verdict = _judge(298.0, 410.0, page, symbol="SMR", form="10-Q", earlier=_SMR)
    assert (verdict.whole, verdict.reason) == (None, "no_class_matches")


def test_shares_taken_over_from_another_class_do_not_count_as_growth_or_loss():
    """Class A was 60M and class B 80M; 60M of them became class A. The economic count was 120M, 125M
    and 130M on the last three covers, not 60M."""
    past = _quarters(136, 140, 145, 150)
    verdict = _smr(listed=118.0, stated=134.0, a=135.0, b=20.0, earlier=past)
    assert (verdict.reason, verdict.whole.total) == ("old_count", pytest.approx(135e6))
    verdict = _smr(listed=121.0, stated=134.0, a=135.0, b=20.0, earlier=past)
    assert (verdict.whole, verdict.reason) == (None, "no_class_matches")


@pytest.mark.parametrize("kwargs, reason", [
    ({"earlier": ()}, "too_few_covers"),
    ({"earlier": _SMR[2:]}, "too_few_covers"),
    # Older than the year, or the newest page itself: neither is an earlier cover.
    ({"earlier": [(date(2024, 10, 31), 290e6), *_SMR[2:], (date(2026, 10, 30), 429.9e6)]},
     "too_few_covers"),
    # One cover of the year was at or below FMP's count: it can be a buyback FMP knows of.
    ({"earlier": [(_SMR[0][0], 298.1e6), *_SMR[1:]]}, "no_class_matches"),
    ({"earlier": [(d, 425e6) for d, _ in _SMR]}, "no_class_matches"),
    ({"form": "20-F"}, "no_class_matches"),
    ({"form": ""}, "no_class_matches"),
    ({"as_of": None}, "no_class_matches"),
    # The statement agrees with neither the class nor all of them.
    ({"stated": 380.0}, "no_class_matches"),
    ({"stated": 450.0}, "no_class_matches"),
    # Half the shares or fewer: one new share for two old ones looks the same.
    ({"listed": 205.0}, "no_class_matches"),
    # Nobody knows which class the ticker is, and all of them do not match the statement.
    ({"ticker": None}, "no_class_matches"),
])
def test_an_old_count_of_two_classes_is_never_assumed(kwargs, reason):
    verdict = _smr(**kwargs)
    assert (verdict.whole, verdict.reason) == (None, reason)


def test_one_class_left_out_still_wins_over_an_old_count():
    """FMP on exactly class A: the other rule answers, whatever the year before looked like."""
    verdict = _smr(listed=410.568229, stated=429.5)
    assert verdict.reason == "class_left_out" and verdict.whole.total == pytest.approx(429_900_247)


@pytest.mark.parametrize("as_of, recent", [
    (date(2026, 11, 1), True), (date(2026, 7, 27), True), (date(2026, 7, 25), False), (None, False)])
def test_an_old_page_does_not_speak_for_today(as_of, recent):
    assert sc.cover_is_recent(_page(396, as_of=as_of), date(2026, 12, 23)) is recent


# ── the 322 recorded companies ──────────────────────────────────────────────

#: symbol → every share, as filed. Nothing else among the recorded companies may move.
_MOVED = {
    "LCID": 396_252_830, "MLGO": 12_437_461, "HOOD": 900_491_277, "ROOT": 15_192_249,
    "UPS": 851_469_372, "ROKU": 149_101_322, "NET": 358_392_255, "APP": 331_322_000,
    "PL": 367_103_796, "OKTA": 174_964_561, "PLTR": 2_409_497_474, "BETA": 234_963_092,
    "HIMS": 234_412_422, "AKTS": 55_797_843, "GRAB": 4_070_355_800,
}


def test_of_the_recorded_companies_exactly_fifteen_move():
    data = recorded()
    assert len(data["companies"]) == 322
    moved, asked = {}, set()
    for symbol, counts in data["companies"].items():
        if counts is None or not sc.count_looks_short(*counts):
            continue
        asked.add(symbol)
        cover = data["covers"][symbol]
        verdict = judge(
            symbol, listed=counts[0], statement=counts[1], form=cover["form"],
            page=CoverPage(tuple(CoverClass(*c) for c in cover["classes"]),
                           frozenset(cover["symbols"]), sc.iso_day(cover["as_of"]), cover["problem"]),
            earlier=[(sc.iso_day(day), n) for day, n in cover["earlier"]],
        )
        if verdict.whole is not None:
            assert verdict.whole.known, f"{symbol} lost its cap"
            moved[symbol] = round(verdict.whole.total)
    assert moved == _MOVED
    assert asked == set(data["covers"]) and len(asked) == 37


def test_the_recorded_companies_do_not_depend_on_which_class_is_listed():
    """The recorded covers were read before a page's own part gave a class its ticker. Whichever
    class gets it, every company keeps its answer."""
    data, tried = recorded(), 0
    for symbol, cover in data["covers"].items():
        classes = [CoverClass(*c) for c in cover["classes"]]
        if len(classes) < 2 or any(c.symbol for c in classes) or cover["problem"]:
            continue
        listed, stated = data["companies"][symbol]
        for i in range(len(classes)):
            named = tuple(CoverClass(c.label, c.shares, symbol if i == k else None)
                          for k, c in enumerate(classes))
            verdict = judge(
                symbol, listed=listed, statement=stated, form=cover["form"],
                page=CoverPage(named, frozenset(cover["symbols"]), sc.iso_day(cover["as_of"]), None),
                earlier=[(sc.iso_day(day), n) for day, n in cover["earlier"]])
            whole = verdict.whole and round(verdict.whole.total)
            assert whole == _MOVED.get(symbol), (symbol, i, verdict.reason)
            tried += 1
    assert tried >= 26


def test_every_correction_raises_the_cap():
    for symbol, total in _MOVED.items():
        assert total > recorded()["companies"][symbol][0]


# ── counts at another moment ────────────────────────────────────────────────

_TWO = WholeCount(listed=752e6, classes=(CountedClass(100e6, False), CountedClass(752e6, True)))


@pytest.mark.parametrize("count, short, whole", [
    (752e6, True, False), (740e6, True, False), (775e6, True, False),
    (852e6, False, True), (840e6, False, True),
    (802e6, False, False), (700e6, False, False), (1504e6, False, False),
    (None, False, False), (0, False, False), (float("nan"), False, False), (True, False, False),
])
def test_a_row_is_judged_by_its_own_count(count, short, whole):
    """FMP can fix a company from one minute to the next; a split is another count altogether."""
    assert (_TWO.describes(count), _TWO.already_in(count)) == (short, whole)


def test_a_small_missing_class_is_not_added_to_a_row_that_has_it():
    """3% apart, one count is within reach of the other: the nearer one decides."""
    small = WholeCount(listed=1000e6, classes=(CountedClass(30e6, False), CountedClass(1000e6, True)))
    assert small.describes(1000e6) and not small.already_in(1000e6)
    assert small.already_in(1030e6) and not small.describes(1030e6)


def test_a_count_that_moved_since_keeps_fmps_newer_figure():
    """Grab: the page is a year old. FMP's 3,942M class A shares stand; class B is added once."""
    page = sc.parse_cover_page(genuine_page("GRAB"))
    whole = judge("GRAB", listed=3_942e6, statement=4_081.4e6, page=page, form="20-F").whole
    assert whole.total == pytest.approx(3_942e6 + 128_355_800)
    assert whole.shares(3_950e6) == pytest.approx(3_950e6 + 128_355_800)
    assert whole.cap(2.0, 3_942e6, _no_price) == pytest.approx(2 * whole.total)


def test_a_class_with_its_own_ticker_counts_at_its_own_price():
    whole = WholeCount(listed=200e6, classes=(
        CountedClass(200e6, True), CountedClass(220e6, False, "FOX")))
    assert whole.cap(60.0, 200e6, {"FOX": 55.0}.get) == pytest.approx(200e6 * 60 + 220e6 * 55)
    for price in (None, 0, float("nan"), -5):
        assert whole.cap(60.0, 200e6, {"FOX": price}.get) is None, "never one price for both"


# ── FMP's rows ──────────────────────────────────────────────────────────────


def _profile(**fields):
    return {"symbol": "TWO", "price": 100.0, "mktCap": 75.2e9, **fields}


def test_a_row_is_repaired_as_a_copy_once():
    row = {"symbol": "TWO", "price": 100.0, "marketCap": 75.2e9, "volume": 5}
    before = copy.deepcopy(row)
    fixed = sc.whole_quote_row(row, _TWO, _no_price)
    assert row == before, "the caches share this row by reference"
    assert fixed["marketCap"] == pytest.approx(85.2e9) and fixed["volume"] == 5
    assert fixed[sc.WHOLE_KEY] == 75.2e9 and fixed[sc.WHOLE_SHARES_KEY] == pytest.approx(852e6)
    assert "mktCap" not in fixed, "no key the row did not have"
    assert sc.whole_quote_row(fixed, _TWO, _no_price) is fixed
    assert sc.as_sent(fixed) == before and sc.without_marks(fixed).keys() == before.keys()
    assert sc.row_count(fixed) == 752e6, "FMP's own count, whatever was done to the row"


@pytest.mark.parametrize("row", [
    {"price": 100.0, "marketCap": 85.2e9},           # FMP has put it right
    {"price": 50.0, "marketCap": 75.2e9},            # a split
    {"price": 100.0, "marketCap": None}, {"price": 100.0}, {}, None, "x",
    {"price": 100.0, "marketCap": 0}, {"price": 100.0, "marketCap": float("nan")},
])
def test_a_row_the_verdict_does_not_describe_is_left_alone(row):
    assert sc.whole_quote_row(row, _TWO, _no_price) is row


def test_without_a_verdict_nothing_changes():
    row, ratios, metrics = _profile(), {"priceToSalesRatioTTM": 1.0}, {"marketCap": 75.2e9}
    assert sc.whole_quote_row(row, None, _no_price) is row
    same = sc.whole_company_rows(None, _no_price, profile=row, ratios=ratios, key_metrics=metrics)
    assert same[0] is row and same[1] is ratios and same[2] is metrics


@pytest.mark.parametrize("price", [None, 0, float("nan"), True])
def test_a_row_without_a_price_cannot_show_its_cap(price):
    """Nothing says which count it was built on, and for this company FMP's was too low."""
    fixed = sc.whole_quote_row(_profile(price=price), _TWO, _no_price)
    assert fixed["mktCap"] is None and fixed[sc.WHOLE_SHARES_KEY] is None
    assert sc.least_cap(fixed) == 75.2e9


def test_a_left_out_cap_still_passes_a_size_floor():
    unknown = WholeCount(listed=752e6, classes=_TWO.classes, known=False)
    fixed = sc.whole_quote_row(_profile(), unknown, _no_price)
    assert fixed["mktCap"] is None and sc.least_cap(fixed) == 75.2e9
    assert sc.least_cap(sc.whole_quote_row(_profile(), _TWO, _no_price)) == pytest.approx(85.2e9)
    assert sc.least_cap(_profile()) == 75.2e9 and sc.least_cap({}) is None


def test_a_cached_row_takes_the_cap_of_the_live_one():
    live = sc.whole_quote_row({"price": 100.0, "marketCap": 75.2e9}, _TWO, _no_price)
    cached = {"symbol": "TWO", "mktCap": 74.0e9, "sector": "Industrials"}
    fixed = sc.with_cap_of(cached, live)
    assert fixed["mktCap"] == live["marketCap"] and fixed["sector"] == "Industrials"
    assert cached["mktCap"] == 74.0e9 and sc.as_sent(fixed) == cached
    for unrepaired in ({"price": 100.0, "marketCap": 85.2e9}, {}, None):
        assert sc.with_cap_of(cached, unrepaired) is cached
    for failed_read in ({}, None):
        assert sc.with_cap_of(failed_read, live) is failed_read, "it must keep looking like one"


def test_the_count_beside_a_repaired_cap_is_every_class():
    fixed = sc.whole_quote_row(_profile(), _TWO, _no_price)
    assert sc.shares_beside_cap(fixed, 752e6) == pytest.approx(852e6)
    assert sc.shares_beside_cap(_profile(), 752e6) == 752e6
    left_out = sc.whole_quote_row(_profile(price=None), _TWO, _no_price)
    assert sc.shares_beside_cap(left_out, 752e6) is None


# ── the trailing-year rows ──────────────────────────────────────────────────

_RATIOS = {
    "priceToSalesRatioTTM": 1.0, "priceToFreeCashFlowRatioTTM": 20.0,
    "priceToOperatingCashFlowRatioTTM": 10.0, "enterpriseValueMultipleTTM": 9.0,
    "priceToEarningsRatioTTM": 15.0, "priceToBookRatioTTM": 5.0, "dividendYieldTTM": 0.057,
    "priceToEarningsGrowthRatioTTM": 1.5, "revenuePerShareTTM": 88.36, "netProfitMarginTTM": 0.07,
    "debtToMarketCapTTM": 0.3,
}
_METRICS = {
    "marketCap": 75.2e9, "enterpriseValueTTM": 90.0e9, "evToEBITDATTM": 9.0, "evToSalesTTM": 1.2,
    "freeCashFlowYieldTTM": 0.05, "earningsYieldTTM": 0.066, "returnOnEquityTTM": 0.35,
}


def test_the_multiples_built_on_the_cap_move_and_the_per_share_ones_do_not():
    ratios, metrics = dict(_RATIOS), dict(_METRICS)
    profile, r, m = sc.whole_company_rows(
        _TWO, _no_price, profile=_profile(), ratios=ratios, key_metrics=metrics)
    up = 852 / 752
    ev = (90.0 + 10.0) / 90.0                         # 100M shares at $100 on top of $90B
    assert profile["mktCap"] == pytest.approx(85.2e9)
    for key, factor in {
        "priceToSalesRatioTTM": up, "priceToFreeCashFlowRatioTTM": up,
        "priceToOperatingCashFlowRatioTTM": up, "enterpriseValueMultipleTTM": ev,
        "debtToMarketCapTTM": 1 / up,
    }.items():
        assert r[key] == pytest.approx(_RATIOS[key] * factor), key
    for key, factor in {"marketCap": up, "enterpriseValueTTM": ev, "evToEBITDATTM": ev,
                        "evToSalesTTM": ev, "freeCashFlowYieldTTM": 1 / up}.items():
        assert m[key] == pytest.approx(_METRICS[key] * factor), key
    # Built per share by FMP: right already.
    for key in ("priceToEarningsRatioTTM", "priceToBookRatioTTM", "dividendYieldTTM",
                "priceToEarningsGrowthRatioTTM", "revenuePerShareTTM", "netProfitMarginTTM"):
        assert r[key] == _RATIOS[key], key
    assert (m["earningsYieldTTM"], m["returnOnEquityTTM"]) == (0.066, 0.35)
    assert ratios == _RATIOS and metrics == _METRICS, "the caller's rows are cached ones"


def test_trailing_rows_that_already_count_every_class_stay():
    """FMP fixes one endpoint before the other."""
    fixed = dict(_METRICS, marketCap=85.2e9)
    profile, r, m = sc.whole_company_rows(
        _TWO, _no_price, profile=_profile(), ratios=_RATIOS, key_metrics=fixed)
    assert profile["mktCap"] == pytest.approx(85.2e9) and r is _RATIOS and m is fixed


def test_a_profile_that_already_counts_every_class_does_not_hide_a_short_trailing_row():
    row = _profile(mktCap=85.2e9)
    profile, r, m = sc.whole_company_rows(
        _TWO, _no_price, profile=row, ratios=_RATIOS, key_metrics=_METRICS)
    assert profile is row and m["marketCap"] == pytest.approx(85.2e9)
    assert r["priceToSalesRatioTTM"] == pytest.approx(852 / 752)


def test_trailing_rows_in_another_currency_follow_the_profile():
    """Their cap is in yuan or rupees, so its own count cannot be read off the price."""
    foreign = dict(_METRICS, marketCap=75.2e9 * 7.1, enterpriseValueTTM=90e9 * 7.1)
    _, r, m = sc.whole_company_rows(
        _TWO, _no_price, profile=_profile(), ratios=_RATIOS, key_metrics=foreign)
    assert m["marketCap"] == pytest.approx(85.2e9 * 7.1)
    assert m["enterpriseValueTTM"] == pytest.approx(100e9 * 7.1)
    assert r["priceToSalesRatioTTM"] == pytest.approx(852 / 752)


@pytest.mark.parametrize("profile", [{}, None])
def test_with_no_profile_to_follow_the_cap_multiples_are_left_out(profile):
    row, r, m = sc.whole_company_rows(
        _TWO, _no_price, profile=profile, ratios=_RATIOS, key_metrics=_METRICS)
    assert row is profile
    for key in ("priceToSalesRatioTTM", "priceToFreeCashFlowRatioTTM", "enterpriseValueMultipleTTM"):
        assert r[key] is None, key
    assert m["marketCap"] is None and m["enterpriseValueTTM"] is None
    assert r["priceToEarningsRatioTTM"] == 15.0 and m["returnOnEquityTTM"] == 0.35


def test_an_unknown_whole_leaves_every_figure_built_on_the_cap_out():
    unknown = WholeCount(listed=752e6, classes=_TWO.classes, known=False)
    row, r, m = sc.whole_company_rows(
        unknown, _no_price, profile=_profile(), ratios=_RATIOS, key_metrics=_METRICS)
    assert row["mktCap"] is None and m["marketCap"] is None
    assert r["priceToSalesRatioTTM"] is None and m["evToEBITDATTM"] is None
    assert m["freeCashFlowYieldTTM"] is None and r["dividendYieldTTM"] == 0.057
    # In another currency their own count cannot be read: they follow the profile, out.
    _, r, m = sc.whole_company_rows(unknown, _no_price, profile=_profile(), ratios=_RATIOS,
                                    key_metrics=dict(_METRICS, marketCap=75.2e9 * 7.1))
    assert r["priceToSalesRatioTTM"] is None and m["marketCap"] is None


def test_an_enterprise_value_below_zero_is_moved_by_the_same_dollars():
    """More cash than cap and debt together: the missing class makes it less negative."""
    ratios, metrics = sc.whole_ttm_rows(
        {"enterpriseValueMultipleTTM": -2.0},
        {"marketCap": 75.2e9, "enterpriseValueTTM": -20e9}, 852 / 752)
    assert metrics["enterpriseValueTTM"] == pytest.approx(-10e9)
    assert ratios["enterpriseValueMultipleTTM"] == pytest.approx(-1.0)


def test_an_ev_multiple_without_an_enterprise_value_is_left_out():
    ratios, _ = sc.whole_ttm_rows({"enterpriseValueMultipleTTM": 9.0}, None, 852 / 752)
    assert ratios["enterpriseValueMultipleTTM"] is None
    ratios, _ = sc.whole_ttm_rows({"enterpriseValueMultipleTTM": 9.0, "priceToSalesRatioTTM": 1.0},
                                  {"marketCap": 75.2e9, "enterpriseValueTTM": 0}, 852 / 752)
    assert ratios["enterpriseValueMultipleTTM"] is None and ratios["priceToSalesRatioTTM"] > 1


def test_the_currency_rate_reads_what_it_did_before():
    """`market_cap_currency` divides one row's cap by the other's: both move, the rate does not."""
    from app.utils.market_cap_currency import statement_currency_rate

    profile = _profile(currency="USD")
    metrics = {"marketCap": 75.2e9 * 7.1}
    rows = [{"reportedCurrency": "CNY"}]
    fixed, _, fixed_metrics = sc.whole_company_rows(
        _TWO, _no_price, profile=profile, ratios=None, key_metrics=metrics)
    assert statement_currency_rate(fixed, rows, fixed_metrics) == pytest.approx(
        statement_currency_rate(profile, rows, metrics)) == pytest.approx(7.1)


# ── the statement's count ───────────────────────────────────────────────────


def test_the_newest_statement_is_found_by_its_date():
    rows = [
        {"date": "2026-06-30", "weightedAverageShsOut": 848e6, "cik": "1"},
        {"date": "2026-09-30", "weightedAverageShsOut": 851e6, "cik": "0001090727"},
        {"date": "garbage", "weightedAverageShsOut": 1}, "x", None,
    ]
    assert sc.newest_statement(rows) == (851e6, date(2026, 9, 30), "0001090727")
    for none in (None, [], "x", [{}], [{"date": None, "weightedAverageShsOut": 5}]):
        assert sc.newest_statement(none) == (None, None, None)


@pytest.mark.parametrize("count", [None, 0, -1, "n/a", float("nan")])
def test_an_older_count_never_stands_in_for_a_missing_newest_one(count):
    rows = [{"date": "2026-09-30", "weightedAverageShsOut": count},
            {"date": "2026-06-30", "weightedAverageShsOut": 851e6}]
    assert sc.newest_statement(rows)[0] is None


def test_the_statements_count_can_be_read_out_of_the_trailing_rows():
    """Cap 75.2B at 1.0x sales is 75.2B of sales; at $88.36 a share that is 851M shares."""
    assert sc.statement_count_from_ttm(_RATIOS, _METRICS) == pytest.approx(851.06e6, rel=1e-3)
    no_sales = {"priceToSalesRatioTTM": 0, "revenuePerShareTTM": 0,
                "priceToFreeCashFlowRatioTTM": -20.0, "freeCashFlowPerShareTTM": -4.418}
    assert sc.statement_count_from_ttm(no_sales, _METRICS) == pytest.approx(851.06e6, rel=1e-3)
    for ratios, metrics in ((None, _METRICS), (_RATIOS, None), (_RATIOS, {}), ({}, _METRICS),
                            (_RATIOS, {"marketCap": 0}), ({"priceToSalesRatioTTM": 1.0}, _METRICS)):
        assert sc.statement_count_from_ttm(ratios, metrics) is None


@pytest.mark.parametrize("listed, stated, short", [
    (100, 102, False), (100, 102.1, True), (100, 90, False),
    (None, 100, False), (100, None, False), (0, 100, False), (float("nan"), 100, False),
])
def test_only_a_clearly_lower_count_is_questioned(listed, stated, short):
    assert sc.count_looks_short(listed, stated) is short
