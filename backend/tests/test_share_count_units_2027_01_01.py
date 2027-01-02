"""Every quarter and year on a foreign company's payout card counts the same share (2027-01-01).

FMP counts the ordinary shares of Sumitomo Mitsui up to 2025 and its US shares since, each of them 0.6
ordinary ones. So the card said 61% more shares and "Diluting" for a company with 4% fewer. The counts
of TAL Education and Silicon Motion jump for the same reason.

SMFG.htm, SMFG_report.htm and SMFG_2025.htm are SEC's own pages; the quarterly counts and share prices
are FMP's own. SEC, FMP and the table are stand-ins.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

import pytest

from app.config import settings
from app.integrations.sec_edgar import SECUnavailableException
from app.services import company_shares_service as shares_service
from app.services import signal_of_confidence_service as payout
from app.utils.share_classes import CountedClass, WholeCount
from app.utils.share_count_units import (
    OwnCount, levels_on_show, reports_wanted, share_levels, us_share_factors,
)

from _share_class_fakes import FakeSec, _row, genuine_page, install, one_class, two_classes

M = 1_000_000.0


def _ends(first_year: int) -> List[date]:
    """Every quarter end from that year to 2026, oldest first."""
    return [date(y, m, d) for y in range(first_year, 2027) for m, d in ((3, 31), (6, 30), (9, 30), (12, 31))]


ENDS = _ends(2024)


def _quarters(*millions: Optional[float], last: date = date(2026, 9, 30)) -> Dict[date, Optional[float]]:
    """Share counts by quarter end, the newest at ``last``."""
    until = ENDS.index(last) + 1
    return {day: count and count * M
            for day, count in zip(ENDS[until - len(millions):until], millions, strict=True)}


def _on(end: date, ordinary: float, per_us_share: float, counted: Optional[date] = None) -> Tuple[date, OwnCount]:
    """A report on the quarter or year that ends on ``end``. Its cover counts the shares on that day too."""
    return end, OwnCount(counted or end, ordinary, per_us_share)


def _on_each(*us_shares: float, per_us_share: float, last: date = date(2026, 9, 30)) -> List[Tuple[date, OwnCount]]:
    """A report on every quarter: how many million US shares there are on its last day."""
    return [_on(day, count * per_us_share, per_us_share)
            for day, count in _quarters(*us_shares, last=last).items()]


def _factors_of(counts: Dict[date, Optional[float]], *reports: Tuple[date, OwnCount]) -> Dict[date, Optional[float]]:
    (factors,) = us_share_factors([counts], dict(reports))
    return factors


def _put_right(counts: Dict[date, Optional[float]], *reports: Tuple[date, OwnCount]) -> List[Optional[float]]:
    """The counts in millions after the rule, None where nobody can tell."""
    factors = _factors_of(counts, *reports)
    return [count and factors.get(day, 1.0) and round(count * factors.get(day, 1.0) / M, 2)
            for day, count in counts.items()]


# ── the rule ────────────────────────────────────────────────────────────────

_SUMITOMO = (3935.34, 3874.26, 3874.26, 3847.55, 3847.55, 6302.85, 6348.76, 6316.93)
_SUMITOMO_RIGHT = [6558.9, 6457.1, 6457.1, 6412.58, 6412.58, 6302.85, 6348.76, 6316.93]
_SUMITOMO_2024 = _on(date(2024, 3, 31), 1_337_529_084, 0.2)        # before its shares were split in three
_SUMITOMO_2025 = _on(date(2025, 3, 31), 3_884_445_458, 0.6)
_SUMITOMO_2026 = _on(date(2026, 3, 31), 3_827_498_140, 0.6)
#: Three of TAL's US shares are one ordinary share, and it closes its year in February.
_TAL_DAYS = (date(2024, 5, 31), date(2024, 8, 31), date(2024, 11, 30), date(2025, 2, 28),
             date(2025, 5, 31), date(2025, 8, 31), date(2025, 11, 30), date(2026, 2, 28))
_TAL = dict(zip(_TAL_DAYS, [n * M for n in (66.52, 67.63, 69.14, 67.54, 201.98, 189.85, 185.06, 184.63)]))
_TALS_REPORTS = (_on(date(2024, 2, 29), 201_406_829, 1 / 3), _on(date(2025, 2, 28), 202_773_011, 1 / 3),
                 _on(date(2026, 2, 28), 184_478_048, 1 / 3))
#: One US share of Silicon Motion is four ordinary ones.
_SILICON = _quarters(33.68, 33.69, 33.88, 33.56, 8.39, 8.39, 8.39, 8.42, last=date(2026, 3, 31))
_SILICONS_REPORTS = (_on(date(2023, 12, 31), 133_676_000, 4), _on(date(2024, 12, 31), 134_763_588, 4),
                     _on(date(2025, 12, 31), 134_245_052, 4))


@pytest.mark.parametrize("counts, reports, right", [
    (_quarters(*_SUMITOMO), (_SUMITOMO_2024, _SUMITOMO_2025, _SUMITOMO_2026), _SUMITOMO_RIGHT),
    (_TAL, _TALS_REPORTS, [598.68, 608.67, 622.26, 607.86, 605.94, 569.55, 555.18, 553.89]),
    (_SILICON, _SILICONS_REPORTS, [33.68, 33.69, 33.88, 33.56, 33.56, 33.56, 33.56, 33.68]),
], ids=["ordinary shares, then US shares", "divided instead of multiplied, then ordinary shares",
        "US shares, then converted twice"])
def test_the_three_companies_found(counts, reports, right):
    assert _put_right(counts, *reports) == right
    assert _put_right(counts, *reversed(reports)) == right, "in whatever order the reports come"


def test_a_split_at_home_does_not_change_the_number_of_us_shares():
    """Sumitomo split its shares in three in October 2024, and a US share stands for three times as many
    since: 0.2, then 0.6. Whether FMP put the split into the older quarters or not, the answer is the same."""
    in_2023 = _on(date(2023, 3, 31), 1_370e6, 0.2)                 # about: that cover is not at hand
    for older in (1337.53, 1337.53 * 3):
        counts = {date(2023, 12, 31): older * M, **_quarters(older, older, older, *_SUMITOMO)}
        right = _put_right(counts, in_2023, _SUMITOMO_2024, _SUMITOMO_2025, _SUMITOMO_2026)
        assert right == [pytest.approx(6687.65, abs=0.02)] * 4 + _SUMITOMO_RIGHT


@pytest.mark.parametrize("per_us_share", [0.5, 0.6, 2, 3, 10])
def test_a_real_move_is_never_taken_for_another_share(per_us_share):
    """FMP counts one kind of share throughout and the company makes one move: a merger, an offer, a
    buyback. Nothing changes, whatever its size and its day, whichever share FMP counts, and whether the
    covers count the shares on the last day of a year or weeks after that of a quarter."""
    quarters, years = _ends(2021)[3:23], [date(y, 12, 31) for y in range(2020, 2026)]

    def held(until: date, days: int) -> float:
        """How many shares on average in the ``days`` up to ``until``, before the move: 1."""
        return 1 + (size - 1) * min(max((until - moved).days, 0), days) / days

    for size in (0.5, 0.6, 1.5, 2, 3, 10):
        for moved in (date(2025, 1, 8) + timedelta(days=24 * n) for n in range(19)):
            for ends, later in ((quarters, 40), (years, 0)):
                told = {end: OwnCount(day, held(day, 1) * per_us_share * M, per_us_share)
                        for end in ends for day in (end + timedelta(days=later),)}
                for kind in (-1, 0, -2, 1):
                    series = [{end: held(end, days) * per_us_share ** (1 + kind) * M for end in of}
                              for of, days in ((quarters, 91), (years, 365))]
                    assert us_share_factors(series, told) == [{}, {}], (size, moved, later, kind)


_AUTUMN_BEFORE, _YEAR_END, _SPRING, _SUMMER, _AUTUMN = ENDS[6:11]


@pytest.mark.parametrize("counts, reports", [
    # No report on one of the two levels, or none from before it.
    (_SUMITOMO, ()),
    (_SUMITOMO, (_SUMITOMO_2024, _SUMITOMO_2025)),
    (_SUMITOMO, (_SUMITOMO_2025, _SUMITOMO_2026)),
    (_SUMITOMO, (_SUMITOMO_2024, _SUMITOMO_2026)),
    # A US share is one ordinary share: there is nothing to tell apart.
    ((100, 100, 300, 300), _on_each(100, 100, 300, 300, per_us_share=1)),
    # A US share stands for four times as many ordinary shares since: a quarter of the US shares. Or for
    # a quarter as many.
    ((100, 100, 200, 200), (*_on_each(100, 100, per_us_share=2, last=_SPRING),
                            *_on_each(25, 25, per_us_share=8))),
    ((200, 200, 100, 100), (*_on_each(25, 25, per_us_share=8, last=_SPRING),
                            *_on_each(100, 100, per_us_share=2))),
    # A US share stood for three ordinary shares and stands for two since, and the company buys back half of
    # its shares at the same time. FMP counts US shares and has put the change into the older quarters: 150M
    # for 100M. By the next cover they look like ordinary shares, and as many as there are since.
    ((150, 150, 150, 75, 75), (*_on_each(100, 100, per_us_share=3, last=_YEAR_END),
                               *_on_each(75, 75, 75, per_us_share=2))),
    # Ordinary shares throughout. One report prints "one third", the other "0.333".
    ((100, 100, 120, 120), (*_on_each(300, 300, per_us_share=0.333, last=_SPRING),
                            *_on_each(360, 360, per_us_share=1 / 3))),
], ids=["no report", "the newer level unproven", "nothing before the older level", "the older level unproven",
        "one for one", "a bigger US share", "a smaller one", "a smaller one and half the shares",
        "one ratio printed in two ways"])
def test_what_is_not_proven_stays_as_fmp_sent_it(counts, reports):
    assert _factors_of(_quarters(*counts), *reports) == {}


@pytest.mark.parametrize("since, changed", [(1.24, True), (1 / 1.24, True), (1.26, False), (1 / 1.26, False)])
def test_where_fmp_counts_another_share_there_are_still_about_as_many(since, changed):
    """The change from one share to the other must be what makes the step."""
    counts = _quarters(100, 100, 300 * since, 300 * since)
    reports = _on_each(100, 100, 100 * since, 100 * since, per_us_share=3)
    assert bool(_factors_of(counts, *reports)) is changed


def test_what_the_quarters_prove_holds_for_the_years():
    """The company had half as many shares again on average in 2025 as in 2024, and FMP began to count its
    US shares in between. By the years alone that can be something else. The quarters go on from one another."""
    quarters = _quarters(*[300] * 5, 100, 100, 200, 200, 200, 200, last=ENDS[10])
    years = {date(2023, 12, 31): 300 * M, date(2024, 12, 31): 300 * M, date(2025, 12, 31): 150 * M}
    reports = dict([_on(day, 300 * M, 3) for day in _ends(2022)[3:13]]
                   + _on_each(*[100] * 3, *[200] * 4, per_us_share=3))
    assert us_share_factors([years], reports) == [{}]
    by_quarter, by_year = us_share_factors([quarters, years], reports)
    assert list(by_quarter.values()) == [pytest.approx(1 / 3)] * 5 + [1] * 6
    assert by_year == {date(2023, 12, 31): pytest.approx(1 / 3), date(2024, 12, 31): pytest.approx(1 / 3),
                       date(2025, 12, 31): 1}
    # Each of them counts one kind of share, and not the same one: nothing jumps that should not.
    assert us_share_factors([_quarters(100, 100, 200, 200), years | {date(2025, 12, 31): 450 * M}], reports) == [{}, {}]


def test_a_cover_from_before_a_split_does_not_know_of_it():
    """The company splits its shares and its US shares in two, two ordinary ones to a US share as before.
    FMP puts that into every count it has, and by the older covers, which say half as many, those look like
    ordinary shares. It sells shares at the same time, so there is a step."""
    assert _factors_of(_quarters(100, 100, 150, 150), *_on_each(50, 50, 150, 150, per_us_share=2)) == {}


@pytest.mark.parametrize("newest", [12_617.0, 7_570.0, 3_785.0], ids=[
    "divided by the old ratio", "ordinary shares", "ordinary shares as before the split"])
def test_a_level_no_report_speaks_for_is_unknown(newest):
    """Sumitomo split its shares in two in October 2026: a US share is 1.2 ordinary ones since, and its next
    report comes in June. Until then a new size can be anything. Beside the quarters that are put right it
    would read as a jump."""
    reports = (_SUMITOMO_2024, _SUMITOMO_2025, _SUMITOMO_2026)
    counts = _quarters(*_SUMITOMO, newest, last=date(2026, 12, 31))
    assert _put_right(counts, *reports) == [*_SUMITOMO_RIGHT, None]
    in_us_shares = _quarters(*_SUMITOMO, 6_308.0, last=date(2026, 12, 31))
    assert _put_right(in_us_shares, *reports) == [*_SUMITOMO_RIGHT, 6308.0]
    for older in ((50.0,), (1_337.53, 1_337.53)):
        assert _put_right(_quarters(*older, *_SUMITOMO), *reports) == [None] * len(older) + _SUMITOMO_RIGHT


def test_what_no_page_shows_any_more_proves_nothing_about_what_it_shows():
    """A page shows eight quarters, or the eight before the newest one. They are of one kind here, and the
    newest jump can be the company's own."""
    autumn, winter = date(2023, 9, 30), date(2023, 12, 31)
    counts = {autumn: 300 * M, winter: 300 * M,
              **_quarters(100, 101, 100, 99, 100, 101, 100, 99, 140, 141, last=_SUMMER)}
    reports = [_on(day, 300 * M, 3) for day in (autumn, winter, ENDS[0], ENDS[3])]
    assert _factors_of(counts, *reports) == {}
    del counts[ENDS[1]]
    assert _put_right(counts, *reports) == [100, 100, 100, 100, 99, 100, 101, 100, 99, None, None], "one is on show"


_DOUBLED = (554, 542, 266, 264, 266, 269, 535, 525)


def test_a_company_that_really_doubled_looks_like_the_ordinary_shares_it_had_before():
    """One US share is two ordinary ones. FMP counted the ordinary shares in the first two quarters. The
    newest two are of the same size, and only reports from after the company doubled can tell that they
    count something else."""
    counts = _quarters(*_DOUBLED, last=_SUMMER)
    yearly = (_on(date(2023, 12, 31), 552 * M, 2), _on(ENDS[3], 542 * M, 2), _on(_YEAR_END, 538 * M, 2))
    at_first = [277, 271, 266, 264, 266, 269, None, None]
    summer = _on(_SUMMER, 1050 * M, 2)
    assert _put_right(counts, *yearly) == at_first
    assert _put_right(counts, *yearly, summer) == at_first, "by that one the company can have had 262M on average"
    assert _put_right(counts, *yearly, _on(_SPRING, 1070 * M, 2), summer) == [*at_first[:6], 535, 525]


def test_tals_new_shares_wait_for_its_report():
    """40% more shares, counted as FMP counts them since. Beside the quarters before, put right, they would
    be a fall by half."""
    counts = {**_TAL, date(2026, 5, 31): 260 * M}
    assert _put_right(counts, *_TALS_REPORTS)[-2:] == [553.89, None]
    assert _put_right(counts, *_TALS_REPORTS, _on(date(2026, 5, 31), 260 * M, 1 / 3))[-2:] == [553.89, 780]


def test_days_of_one_size_that_are_proven_to_count_different_shares_are_unknown():
    """By its covers the company had 100M US shares, and then a third of them, when FMP had begun to count
    the ordinary ones: the same number."""
    third = 100 / 3
    counts = _quarters(100, 100, 100, 100, third / 3, third / 3, third, third)
    reports = _on_each(100, 100, *[third] * 6, per_us_share=3)
    assert _put_right(counts, *reports) == [None] * 4 + [33.33] * 4


@pytest.mark.parametrize("off, changed", [(0.953, True), (1.049, True), (0.951, False), (1.051, False)])
def test_a_count_must_lie_where_its_covers_put_it(off, changed):
    """Between them, or 5% beside them at most."""
    counts = _quarters(100 * off, 100 * off, 300, 300)
    assert bool(_factors_of(counts, *_on_each(100, 100, 100, 100, per_us_share=3))) is changed


@pytest.mark.parametrize("which, closes, counts_on, tells", [
    # FMP's date of a quarter and the report's own are at most two weeks apart.
    (_AUTUMN, -15, 0, True), (_AUTUMN, 15, 0, True), (_AUTUMN, -16, 0, False), (_AUTUMN, 16, 0, False),
    # A cover that counts the shares of an earlier day says nothing about the end of the quarter.
    (_AUTUMN, 0, -15, True), (_AUTUMN, 0, 60, True), (_AUTUMN, 0, -16, False),
    # One that counts them after the next quarter began says nothing about its beginning.
    (_YEAR_END, 0, 15, True), (_YEAR_END, 0, -300, True), (_YEAR_END, 0, 16, False),
])
def test_which_covers_stand_before_and_after_a_quarter(which, closes, counts_on, tells):
    reports = [_on(end + timedelta(days=closes), 300 * M, 3, counted=end + timedelta(days=counts_on))
               if end == which else _on(end, 300 * M, 3) for end in (_YEAR_END, _SPRING, _AUTUMN)]
    assert bool(_factors_of(_quarters(100, 100, 300, 300), *reports)) is tells


def test_one_wrong_quarter_is_put_right_and_the_others_stay():
    counts = _quarters(100, 101, 300, 99, 100)
    assert _put_right(counts, *_on_each(*[100] * 5, per_us_share=3)) == [100, 101, 100, 99, 100]
    assert share_levels(counts) == [ENDS[6:8], [ENDS[8]], ENDS[9:11]]


def test_one_size_in_between_that_no_report_speaks_for_is_unknown():
    """Also where the sizes on both sides of it count the same share."""
    reports = _on_each(*[100] * 7, per_us_share=3)
    counts = _quarters(300, 300, 100, 100, 250, 100, 100)
    assert _put_right(counts, *(own for own in reports if own[0] != _SPRING)) == [100] * 4 + [None, 100, 100]


@pytest.mark.parametrize("newest, known", [(262, False), (258, True)])
def test_a_second_way_a_little_beside_the_covers_leaves_it_open(newest, known):
    """FMP counts US shares by now, and the company grows from 100M of them to 270M. An average of 262M can
    be them, or ordinary shares: 87M US ones, a little less than there were."""
    reports = _on_each(100, 100, 100, 100, 270, per_us_share=3)
    assert _put_right(_quarters(300, 300, 100, 100, newest), *reports) == [100] * 4 + [newest if known else None]


def test_a_day_without_a_count_is_known_where_the_days_around_it_agree():
    """It can have figures per share."""
    reports = _on_each(*[100] * 7, per_us_share=3)
    factors = _factors_of(_quarters(None, 100, None, 100, None, 300, None), *reports)
    assert [factors[day] and round(factors[day], 4) for day in sorted(factors)] == [
        None, 1, 1, 1, None, 0.3333, None]
    assert us_share_factors([_quarters(None, None), {}], dict(reports)) == [{}, {}]


@pytest.mark.parametrize("step, levels", [(1.149, 1), (1.151, 2), (1 / 1.149, 1), (1 / 1.151, 2)])
def test_what_counts_as_a_step(step, levels):
    assert len(share_levels(_quarters(100, 100, 100 * step))) == levels
    # A company that grows a little every quarter never makes one.
    assert len(share_levels(_quarters(*(100 * 1.1 ** n for n in range(8))))) == 1


_MERGED = dict(zip(_ends(2022)[3:], [100] * 3 + [200] * 13))


@pytest.mark.parametrize("counts", [
    {ENDS[6]: 100, ENDS[7]: 100, ENDS[8]: 150, ENDS[8] + timedelta(days=3): 150, ENDS[9]: 200, ENDS[10]: 200},
    {date(2023, 12, 31): 150, date(2024, 12, 31): 200, date(2025, 12, 31): 200},
], ids=["a quarter sent twice", "the oldest year"])
def test_when_a_quarter_or_a_year_began(counts):
    """Four US shares are three ordinary ones here, and FMP counts US shares. With a merger in between, 150M on
    average are 100M before and 200M after, or 200M all along, if they were ordinary shares. A quarter that is
    sent twice, three days apart, began where the one before it ended. Of the oldest year nobody knows it."""
    of_quarters = [_on(day, count * 0.75 * M, 0.75) for day, count in zip(ENDS[6:11], (100, 100, 200, 200, 200))]
    of_years = [_on(day, count * 0.75 * M, 0.75) for day, count in _MERGED.items()]
    assert _factors_of({day: count * M for day, count in counts.items()},
                       *(of_years if len(counts) == 3 else of_quarters)) == {}


def test_two_rows_on_one_quarter_take_one_place_on_the_page():
    """FMP sends a quarter twice now and then, three days apart."""
    counts = {date(2023, 12, 31): 300 * M, **_quarters(*[100] * 10, last=_SUMMER)}
    assert len(levels_on_show(counts)) == 1
    counts.pop(ENDS[1])
    counts[ENDS[4] + timedelta(days=3)] = 100 * M
    assert len(levels_on_show(counts)) == 2


def test_which_reports_are_read():
    """Of each size on show the newest two days a report is on, and for each of them that one and the newest
    one filed before the day's quarter or year began."""
    def march(*years: int) -> set:
        return {date(year, 3, 31) for year in years}

    filed = {day: day + timedelta(days=88) for day in march(*range(2018, 2027))}
    assert reports_wanted(_quarters(*_SUMITOMO), filed) == march(2024, 2025, 2026)
    five_years = {**dict.fromkeys(_ends(2021)[6:13], 3_900 * M), **_quarters(3935.34, 3935.34, *_SUMITOMO)}
    assert reports_wanted(five_years, filed) == march(2023, 2024, 2025, 2026), "a size that began long ago"
    a_weekend_before = {day - timedelta(days=3): on for day, on in filed.items()}
    assert reports_wanted(_quarters(*_SUMITOMO), a_weekend_before) == {
        day - timedelta(days=3) for day in march(2024, 2025, 2026)}
    years = {date(year, 3, 31): count * M for year, count in zip(
        range(2021, 2027), (4111.5, 4112.6, 4086.9, 3998.0, 3909.5, 6404.0), strict=True)}
    assert reports_wanted(years, filed) == march(2022, 2023, 2024, 2025, 2026)
    assert reports_wanted(years, {}) == reports_wanted({}, filed) == set()
    # A report that is filed in the first two weeks of a quarter was written before it.
    for january, read in ((15, {_AUTUMN_BEFORE, _SPRING}), (16, set())):
        assert reports_wanted(_quarters(100, 100, 100, 300, 300), {
            _AUTUMN_BEFORE: date(2026, 1, january), _SPRING: date(2026, 5, 9)}) == read
    no_longer_shown = dict.fromkeys(_ends(2022)[3:8], 1 * M)
    assert reports_wanted({**no_longer_shown, **_quarters(*[100] * 10, last=_SUMMER)}, filed) == march(
        2024, 2025, 2026)


# ── what SEC is asked ───────────────────────────────────────────────────────


#: The day `one_class` writes above a count.
_ANY_DAY = "Oct. 15, 2026"


class _Report(NamedTuple):
    period: str
    filed: str
    cover: Any
    first_page: Any = None


class _Reports(FakeSec):
    """SEC with a company's reports, newest first, each with the day it reports on. Of an annual report of
    a foreign company the cover counts the shares on that day, of any other a week before it is filed."""

    def __init__(self, *reports: _Report, form: str = "20-F", dated: bool = True, **kwargs: Any) -> None:
        super().__init__(*(r.cover for r in reports), form=form, **kwargs)
        self.reports, self.dated, self.most_at_once, self._now = reports, dated, 0, 0

    async def _answer(self, *call: str) -> None:
        self._now += 1
        self.most_at_once = max(self.most_at_once, self._now)
        try:
            await asyncio.sleep(0)
            await super()._answer(*call)
        finally:
            self._now -= 1

    async def get_submissions(self, cik: str) -> Dict[str, Any]:
        answer = await super().get_submissions(cik)
        recent = answer["filings"]["recent"]
        recent["filingDate"] = ["2026-12-31"] + [r.filed for r in self.reports]
        recent["primaryDocument"] = ["news.htm"] + [f"r{i}.htm" for i in range(len(self.reports))]
        if self.dated:
            recent["reportDate"] = ["2026-12-30"] + [r.period for r in self.reports]
        return answer

    async def get_filing_document(self, cik, accession, document, *, max_bytes=None, start_only=False):
        assert start_only is (document != "R1.htm") and (max_bytes is None) is start_only
        await self._answer("report" if start_only else "page", accession, document)
        report = self.reports[int(accession[-2:])]
        assert document in ("R1.htm", f"r{accession[-2:].lstrip('0') or '0'}.htm"), "another filing's"
        if start_only or not isinstance(report.cover, str):
            return report.first_page if start_only else report.cover
        day = (date.fromisoformat(report.period) if self.form == "20-F"
               else date.fromisoformat(report.filed) - timedelta(days=7))
        return report.cover.replace(_ANY_DAY, f"{day:%b}. {day.day}, {day.year}")


def _cover(shares: float, symbol: str, words: str) -> str:
    return one_class(shares, symbol=symbol,
                     security=f"American Depositary Shares, each representing {words} ordinary shares")


def _sumitomos_reports() -> Tuple[_Report, ...]:
    """The older two are not SEC's pages. That of 2023 does not say what a US share stands for."""
    return (_Report("2026-03-31", "2026-06-26", genuine_page("SMFG"), genuine_page("SMFG_report")),
            _Report("2025-03-31", "2025-06-27", genuine_page("SMFG_2025"), genuine_page("SMFG_report")),
            _Report("2024-03-31", "2024-06-27",
                    one_class(1_337_529_084, symbol="SMFG", security="American Depositary Shares"),
                    "<p>each American Depositary Share representing 1/5 of one share of the registrant's "
                    "common stock</p>"),
            _Report("2023-03-31", "2023-06-29", one_class(1_374e6, symbol="SMFG")))


_JAPAN = {"symbol": "SMFG", "country": "JP", "isAdr": True}
#: The list, the three covers, which leave out how many shares a US share stands for, and the first pages.
_SUMITOMOS_READS = ["submissions", *["page"] * 3, *["report"] * 3]


async def _factors(service, counts, *, symbol="SMFG", company=(_JAPAN,), cik="1022837", **kwargs):
    """What is found about one series of counts. None at the end: some days are unknown."""
    (factors,), settled = await service.share_factors(
        symbol, company=company, cik=cik, series=(counts,), **kwargs)
    unknown = [None] if None in factors.values() else []
    return sorted({round(f, 4) for f in factors.values() if f}) + unknown, settled


@pytest.mark.asyncio
async def test_sumitomos_own_reports_are_read_once_and_side_by_side(monkeypatch):
    sec = _Reports(*_sumitomos_reports())
    service = install(monkeypatch, sec=sec)
    assert await _factors(service, _quarters(*_SUMITOMO)) == ([1.0, 1.6667], True)
    assert sec.kinds() == _SUMITOMOS_READS and sec.most_at_once == 3
    assert {call[1][-2:] for call in sec.calls[1:]} == {"00", "01", "02"}
    # A filed report never changes: after that only the list is asked, for a newer one.
    assert await _factors(service, _quarters(*_SUMITOMO)) == ([1.0, 1.6667], True)
    assert sec.kinds()[len(_SUMITOMOS_READS):] == ["submissions"]


@pytest.mark.asyncio
async def test_what_lies_before_the_quarters_on_show_is_not_asked_about(monkeypatch):
    """FMP sends five years. However its count jumped in the first three, nothing is read for them."""
    sec = _Reports(*_sumitomos_reports())
    newest_ten = _quarters(3935.34, 3935.34, *_SUMITOMO)
    jumps = {day: (n + 1) ** 3 * M for n, day in enumerate(_ends(2021)[6:13])}
    counts = {**jumps, **newest_ten}
    assert len(share_levels(counts)) == 9 and len(levels_on_show(counts)) == 2
    assert await _factors(install(monkeypatch, sec=sec), counts) == ([1.0, 1.6667, None], True)
    assert sec.kinds() == _SUMITOMOS_READS
    assert _put_right(counts, _SUMITOMO_2024, _SUMITOMO_2025, _SUMITOMO_2026) == [
        None] * 7 + [6558.9] * 2 + _SUMITOMO_RIGHT


@pytest.mark.asyncio
async def test_the_quarters_and_the_years_are_judged_together(monkeypatch):
    """What the quarters count is proven to change. The years count US shares throughout then, by the same
    reports, or they do not: a change is looked for in both."""
    by_year = {date(2024, 3, 31): 6687, date(2025, 3, 31): 6474, date(2026, 3, 31): 6379}
    for quarters, in_us_shares in ((_SUMITOMO, True), (_SUMITOMO, False), (_SUMITOMO_RIGHT, False)):
        service = install(monkeypatch, sec=_Reports(*_sumitomos_reports()))
        years = {day: count * M * (1 if in_us_shares or day.year == 2026 else 0.6) for day, count in by_year.items()}
        found, settled = await service.share_factors(
            "SMFG", company=(_JAPAN,), cik="1022837", series=(_quarters(*quarters), years))
        assert settled and [round(factor, 4) for factor in found[1].values()] == (
            [1, 1, 1] if in_us_shares else [1.6667, 1.6667, 1])
        assert set(found[0].values()) == ({1.0} if quarters is _SUMITOMO_RIGHT else {1.0, 1 / 0.6})


@pytest.mark.asyncio
async def test_two_us_shares_of_one_company_are_not_mixed_up(monkeypatch):
    """Each has its own number of shares, and its own ticker at FMP."""
    second = (_row("us-gaap_StatementClassOfStockAxis=xyz_SecondAdsMember", "Second ADS [Member]", [""])
              + _row("dei_Security12bTitle", "Security 12(b) Title",
                     ["American Depositary Shares, each representing five ordinary shares"])
              + _row("dei_TradingSymbol", "Trading Symbol", ["FIVE"]))
    both = one_class(1000e6, symbol="TWO", dates=(_ANY_DAY,),
                     security="American Depositary Shares, each representing two ordinary shares"
                     ).replace("</table>", second + "</table>", 1)
    service = install(monkeypatch, sec=_Reports(
        *(_Report(day.isoformat(), (day + timedelta(days=35)).isoformat(), both) for day in reversed(ENDS[6:11])),
        form="10-Q"))
    for symbol, ratio in (("TWO", 2), ("FIVE", 5), ("TWO", 2)):
        counts = _quarters(1000 / ratio, 1000 / ratio, 1000 / ratio, 1000, 1000)
        assert await _factors(service, counts, symbol=symbol) == ([1 / ratio, 1.0], True), symbol


@pytest.mark.asyncio
@pytest.mark.parametrize("how", [
    {"counts": _quarters(100, 101, 112, 99)},                                  # no step
    {"counts": _quarters(None, None)},
    {"counts": _quarters(100, 140, 200, 300, 450, 700)},                       # in real motion
    {"company": ({"symbol": "DVN", "country": "US", "isAdr": False},)},
    {"company": ({}, None)},
    {"cik": None}, {"cik": "no number"},
], ids=lambda how: next(iter(how)))
async def test_when_sec_is_not_asked(monkeypatch, how):
    sec = _Reports(*_sumitomos_reports())
    service = install(monkeypatch, sec=sec)
    how = {"counts": _quarters(*_SUMITOMO), **how}
    assert await _factors(service, how.pop("counts"), **how) == ([], True)
    assert sec.calls == []


@pytest.mark.asyncio
async def test_a_company_with_up_to_five_sizes_is_asked_about(monkeypatch):
    sec = _Reports(*_sumitomos_reports())
    assert await _factors(install(monkeypatch, sec=sec), _quarters(100, 140, 200, 300, 450)) == ([], True)
    assert sec.calls


@pytest.mark.asyncio
async def test_sec_is_not_asked_while_it_is_switched_off(monkeypatch):
    sec = _Reports(*_sumitomos_reports())
    service = install(monkeypatch, sec=sec)
    monkeypatch.setattr(settings, "SEC_EDGAR_USER_AGENT", "")
    assert await _factors(service, _quarters(*_SUMITOMO)) == ([], True) and sec.calls == []


@pytest.mark.asyncio
async def test_sec_is_not_asked_about_a_foreign_company_without_a_depositary_share(monkeypatch):
    """Its filing has said so already: a merger, at a company of another country listed in New York."""
    page = one_class(300e6, symbol="ORD", security="Ordinary shares")
    sec = _Reports(_Report("2026-03-31", "2026-05-01", page), _Report("2025-03-31", "2025-05-01", page))
    service = install(monkeypatch, sec=sec)
    row = {"symbol": "ORD", "country": "GB", "price": 10.0, "marketCap": 3e9, "cik": "77"}
    statement = [{"date": "2026-09-30", "weightedAverageShsOut": 300e6}]
    assert (await service.company_rows("ORD", profile=row, statements=statement)).settled
    asked = len(sec.calls)
    assert await _factors(service, _quarters(100, 300), symbol="ORD", company=(row,), cik="77") == ([], True)
    assert len(sec.calls) == asked


@pytest.mark.asyncio
@pytest.mark.parametrize("reports, kwargs", [
    (_sumitomos_reports(), {"dated": False}),                   # the list does not say what a report is on
    ((), {}),
    # No report says what a US share stands for, how many shares there are, or on which day.
    (tuple(r._replace(first_page=None) for r in _sumitomos_reports()), {}),
    (tuple(r._replace(cover=None) for r in _sumitomos_reports()), {}),
    (tuple(r._replace(cover=one_class("see page 9", symbol="SMFG", security="American Depositary Shares"))
           for r in _sumitomos_reports()), {}),
    (tuple(r._replace(cover=two_classes(3e9, "see page 9", symbol="SMFG", security="American Depositary Shares"))
           for r in _sumitomos_reports()), {}),
    (tuple(r._replace(cover=r.cover.replace("Mar. 31, 20", "the year 20").replace(_ANY_DAY, "the year"))
           for r in _sumitomos_reports()), {}),
], ids=["undated", "no reports", "no ratio", "no cover", "no number of shares", "one class without a number",
        "no day of the count"])
async def test_reports_that_do_not_tell_change_nothing(monkeypatch, reports, kwargs):
    service = install(monkeypatch, sec=_Reports(*reports, **kwargs))
    assert await _factors(service, _quarters(*_SUMITOMO)) == ([], True)


@pytest.mark.asyncio
async def test_when_the_newest_report_has_no_cover_yet_the_one_before_it_tells(monkeypatch):
    """SEC lists a report some minutes before its cover page can be read."""
    covers = [_cover(200 * M, "QTR", "two")] * 8
    counts = _quarters(200, 200, 200, 200, 100, 100, 100, 100)
    for newest in (covers[0], None, one_class("see page 9", symbol="QTR")):
        reports = (_Report(day.isoformat(), (day + timedelta(days=40)).isoformat(), cover)
                   for day, cover in zip(reversed(ENDS[3:11]), [newest, *covers[1:]], strict=True))
        service = install(monkeypatch, sec=_Reports(*reports, form="10-Q"))
        assert await _factors(service, counts, symbol="QTR") == ([0.5, 1.0], True)
        assert {own.counted for own in service._own_counts.values()} <= {
            day + timedelta(days=40 - 7) for day in ENDS}, "the day the cover counts them, not the quarter's last"


@pytest.mark.asyncio
async def test_a_first_page_that_is_not_there_yet_is_asked_for_again(monkeypatch):
    """Without it nobody knows what a US share stands for. That is no answer to keep."""
    sec = _Reports(*(r._replace(first_page=None) for r in _sumitomos_reports()))
    service = install(monkeypatch, sec=sec)
    assert await _factors(service, _quarters(*_SUMITOMO)) == ([], True) and not service._own_counts
    sec.reports = _sumitomos_reports()
    assert await _factors(service, _quarters(*_SUMITOMO)) == ([1.0, 1.6667], True)


@pytest.mark.parametrize("column", ["reportDate", "primaryDocument"])
def test_a_column_of_the_list_that_is_too_short_is_not_read(column):
    """Nobody can tell which filing its lines belong to. The filings are all there without it."""
    lines = {"accessionNumber": ["0009999999-26-000101", "0009999999-26-000100"], "form": ["10-Q", "10-Q"],
             "filingDate": ["2026-11-05", "2026-08-06"], "reportDate": ["2026-09-30", "2026-06-30"],
             "primaryDocument": ["new.htm", "old.htm"]}

    def read(lines):
        return [(filing.filed.month, filing.document, filing.period and filing.period.month)
                for filing in shares_service._cover_filings({"filings": {"recent": lines}})]

    assert read(lines) == [(11, "new.htm", 9), (8, "old.htm", 6)]
    lines[column] = lines[column][:1]
    assert read(lines) == ([(11, "new.htm", None), (8, "old.htm", None)] if column == "reportDate"
                           else [(11, None, 9), (8, None, 6)])


@pytest.mark.asyncio
async def test_the_first_reports_of_a_newly_listed_company_prove_nothing(monkeypatch):
    """Listed in November: half of its shares were out for half of the quarter, and the average, 150M, is
    the very number of its US shares. FMP counted ordinary shares all along. Its first report can be the
    one on the quarter before, filed late in November: its cover counts the new shares too."""
    def on(period: str, filed: str) -> _Report:
        return _Report(period, filed, _cover(300e6, "NEW", "two"))

    later = [on(day.isoformat(), (day + timedelta(days=40)).isoformat()) for day in reversed(ENDS[7:11])]
    for older, answer in (((), []), ((on("2025-09-30", "2025-11-28"),), []),
                          ((on("2025-06-30", "2025-08-09"),), [0.5, 1.0, None])):
        service = install(monkeypatch, sec=_Reports(*later, *older, form="10-Q"))
        assert await _factors(service, _quarters(20, 150, 300, 300, 300), symbol="NEW", cik="5") == (
            answer, True), "the last one was listed in summer"


@pytest.mark.asyncio
async def test_when_sec_is_down_the_next_call_finds_the_answer(monkeypatch, caplog):
    sec = _Reports(*_sumitomos_reports(), fail=SECUnavailableException("503"))
    service = install(monkeypatch, sec=sec)
    with caplog.at_level(logging.WARNING):
        assert await _factors(service, _quarters(*_SUMITOMO)) == ([], False)
    assert [(r.levelname, r.exc_info) for r in caplog.records] == [("WARNING", None)]
    sec.fail = None
    assert await _factors(service, _quarters(*_SUMITOMO)) == ([1.0, 1.6667], True)


@pytest.mark.asyncio
async def test_a_slow_read_goes_on_without_the_page(monkeypatch):
    gate = asyncio.Event()
    sec = _Reports(*_sumitomos_reports(), gate=gate)
    service = install(monkeypatch, sec=sec)
    assert await _factors(service, _quarters(*_SUMITOMO), wait=0.05) == ([], False)
    assert len(service._report_reads) == 1
    gate.set()
    await asyncio.gather(*service._report_reads)
    assert service._report_reads == set() and sec.kinds() == _SUMITOMOS_READS
    assert await _factors(service, _quarters(*_SUMITOMO)) == ([1.0, 1.6667], True)
    assert sec.kinds()[len(_SUMITOMOS_READS):] == ["submissions"], "what it read is there"


@pytest.mark.asyncio
async def test_a_read_that_is_cut_off_is_not_an_answer(monkeypatch):
    """The server is going down. The page is not taken down with the read."""
    service = install(monkeypatch, sec=_Reports(*_sumitomos_reports(), gate=asyncio.Event()))
    page = asyncio.ensure_future(_factors(service, _quarters(*_SUMITOMO)))
    while not service._report_reads:
        await asyncio.sleep(0)
    for read in service._report_reads:
        read.cancel()
    assert await page == ([], False)


@pytest.mark.asyncio
async def test_a_fault_in_the_reading_is_logged_and_costs_nothing_else(monkeypatch, caplog):
    service = install(monkeypatch, sec=_Reports(*_sumitomos_reports(), fail=RuntimeError("a bug")))
    with caplog.at_level(logging.ERROR):
        assert await _factors(service, _quarters(*_SUMITOMO)) == ([], False)
    assert len(caplog.records) == 1 and caplog.records[0].exc_info


@pytest.mark.asyncio
async def test_what_is_remembered_has_a_bound(monkeypatch):
    service = install(monkeypatch, sec=_Reports(*_sumitomos_reports()))
    monkeypatch.setattr(shares_service, "_MAX_RECORDS", 2)
    assert await _factors(service, _quarters(*_SUMITOMO)) == ([1.0, 1.6667], True)
    assert len(service._own_counts) == 2


# ── the payout card ─────────────────────────────────────────────────────────


class _Company(NamedTuple):
    """A foreign company as FMP sends it. ``times``: what its own reports say each count is to be
    multiplied by."""

    symbol: str
    cik: str
    country: str
    money: str
    rate: float                                    # of that money to the dollar
    price: float
    cap: float
    us_shares: float
    quarters: Tuple[Tuple[str, float, float], ...]  # (last day, count in millions, times)
    years: Tuple[Tuple[str, float, float, float], ...]  # (last day, count, times, dividend per such share)
    closes: Tuple[float, ...]                      # at the end of each quarter
    reports: Tuple[_Report, ...]
    form: str = "20-F"

    def sec(self, **kwargs: Any) -> _Reports:
        return _Reports(*self.reports, form=self.form, **kwargs)


_THEN = 1 / 0.6
SUMITOMO = _Company(
    "SMFG", "0001022837", "JP", "JPY", 163.44, 21.80, 165_218_423_150, 3_827_498_140 / 0.6,
    (("2024-12-31", 3935.34, _THEN), ("2025-03-31", 3874.26, _THEN), ("2025-06-30", 3874.26, _THEN),
     ("2025-09-30", 3847.554, _THEN), ("2025-12-31", 3847.554, _THEN), ("2026-03-31", 6302.847, 1),
     ("2026-06-30", 6348.757, 1), ("2026-09-30", 6316.93, 1)),
    # The counts of the years before 2026 are made up; the dividends are FMP's.
    (("2021-03-31", 4111.5, _THEN, 64.9824), ("2022-03-31", 4112.6, _THEN, 66.6449),
     ("2023-03-31", 4086.9, _THEN, 73.6632), ("2024-03-31", 3998.0, _THEN, 87.2845),
     ("2025-03-31", 3909.5, _THEN, 105.4725), ("2026-03-31", 6404.0, 1, 89.4183)),
    (14.49, 15.46, 15.11, 16.74, 19.33, 19.75, 23.58, 25.91), _sumitomos_reports())
#: The dividends, the years and the prices of these two are made up.
TAL = _Company(
    "TAL", "0001499620", "CN", "USD", 1.0, 11.0, 553_434_144 * 11.0, 553_434_144,
    tuple((day.isoformat(), count / M, 9 if n < 4 else 3) for n, (day, count) in enumerate(_TAL.items())),
    (("2024-02-29", 66.9, 9, 0.9), ("2025-02-28", 67.7, 9, 0.9), ("2026-02-28", 190.4, 3, 0.45)),
    (10.0, 9.0, 10.5, 12.0, 10.0, 11.0, 11.5, 11.0),
    tuple(_Report(period, filed, one_class(
        shares, symbol="TAL", security="American Depositary Shares, each three representing one Class A common share"))
        for period, filed, shares in (("2026-02-28", "2026-06-12", 184_478_048),
                                      ("2025-02-28", "2025-06-16", 202_773_011),
                                      ("2024-02-29", "2024-05-31", 201_406_829))))
SILICON = _Company(
    "SIMO", "0001329394", "TW", "USD", 1.0, 90.0, 33_561_263 * 90.0, 33_561_263,
    tuple((day.isoformat(), count / M, 1 if n < 4 else 4) for n, (day, count) in enumerate(_SILICON.items())),
    (("2023-12-31", 33.4, 1, 1.0), ("2024-12-31", 33.7, 1, 2.0), ("2025-12-31", 8.39, 4, 8.0)),
    (80.0, 60.0, 54.0, 50.0, 75.0, 90.0, 95.0, 90.0),
    tuple(_Report(period, filed, _cover(shares, "SIMO", "four")) for period, filed, shares in (
        ("2025-12-31", "2026-04-30", 134_245_052), ("2024-12-31", "2025-04-30", 134_763_588),
        ("2023-12-31", "2024-04-30", 133_676_000))))
every_company = pytest.mark.parametrize("co", [SUMITOMO, TAL, SILICON], ids=lambda co: co.symbol)


def _made_up(
    us_shares: Tuple[float, ...], per_us_share: float, words: str, *, times: Optional[Tuple[float, ...]] = None,
    covers: Dict[date, float], years: Tuple[Tuple[str, float, float, float], ...], form: str = "10-Q",
) -> _Company:
    """A company with so many million US shares in the quarters up to September 2026. ``times``: as in
    `_Company`. ``covers``: how many its reports count, by the last day of the quarter or year they are on."""
    days = ENDS[11 - len(us_shares):11]
    times = times or (1,) * len(days)
    return _Company(
        "TEST", "0000000123", "GB", "USD", 1.0, 20.0, us_shares[-1] / times[-1] * M * 20, us_shares[-1] * M,
        tuple((day.isoformat(), count / by, by) for day, count, by in zip(days, us_shares, times, strict=True)),
        years, (20.0,) * len(days),
        tuple(_Report(day.isoformat(), (day + timedelta(days=40 if form == "10-Q" else 110)).isoformat(),
                      _cover(count * per_us_share * M, "TEST", words)) for day, count in reversed(covers.items())), form)


def _payout(
    monkeypatch, co: _Company, *, right: bool = False,
    edit: Callable[[Dict[str, List[Dict[str, Any]]]], Any] = lambda sent: None, **changed: Any,
) -> payout.SignalOfConfidenceService:
    """The service with what FMP sends about that company. ``right``: as if FMP counted US shares
    throughout. ``edit`` changes what it sends, the rows by name and the oldest first."""
    from test_soc_deepcheck import _FMP, _CorporateActions, _wire

    co = co._replace(**changed)

    def on(count: float, times: float) -> float:
        return count * M * (times if right else 1)

    def row(day: str) -> Dict[str, Any]:
        end = date.fromisoformat(day)
        first = int(co.years[-1][0][5:7]) % 12                  # the month its year begins in
        return {"date": day, "reportedCurrency": co.money, "cik": co.cik,
                "period": f"Q{(end.month - first - 1) % 12 // 3 + 1}",
                "fiscalYear": str(end.year + (end.month > (first or 12)))}

    value = co.us_shares * co.price * co.rate
    flows = {"commonDividendsPaid": -value / 200, "netDividendsPaid": -value / 200, "preferredDividendsPaid": 0,
             "commonStockRepurchased": -value / 300, "netCommonStockIssuance": -value / 300,
             "operatingCashFlow": value / 20, "freeCashFlow": value / 25, "netIncome": value / 50}
    yearly = {key: amount * 4 for key, amount in flows.items()}
    sent: Dict[str, List[Dict[str, Any]]] = {
        name: [] for name in ("income", "quarterly", "ratios", "annual", "prices", "caps")}
    for (day, count, times), close in zip(co.quarters, co.closes, strict=True):
        shares = on(count, times)
        sent["income"].append({
            **row(day), "weightedAverageShsOut": shares, "weightedAverageShsOutDil": shares,
            "netIncome": flows["netIncome"], "eps": flows["netIncome"] / shares})
        sent["quarterly"].append({**row(day), **flows})
        for n in range(-45, 46):
            on_day = (date.fromisoformat(day) + timedelta(days=n)).isoformat()
            sent["prices"].append({"date": on_day, "close": close})
            sent["caps"].append({"symbol": co.symbol, "date": on_day, "marketCap": close * shares})
    for day, count, times, dividend in co.years:
        shares = on(count, times)
        sent["ratios"].append({
            **row(day), "period": "FY", "dividendPerShare": dividend / (times if right else 1),
            "operatingCashFlowPerShare": yearly["operatingCashFlow"] / shares,
            "netIncomePerShare": yearly["netIncome"] / shares})
        sent["annual"].append({**row(day), "period": "FY", **yearly})
    edit(sent)
    profile = {"symbol": co.symbol, "price": co.price, "marketCap": co.cap, "currency": "USD", "cik": co.cik,
               "isAdr": co.country != "US", "country": co.country, "lastDividend": 0.6}
    fmp = _FMP(cashflow=sent["quarterly"][::-1], income=sent["income"][::-1], ratios=sent["ratios"][::-1],
               profile=[profile], quote={"symbol": co.symbol, "price": co.price, "marketCap": co.cap},
               hist=sent["caps"])

    async def _statement(ticker, period="quarter", limit=20):
        return sent["annual" if period == "annual" else "quarterly"][::-1]

    async def _closes(*args, **kwargs):
        return sent["prices"]

    async def _trailing(*args, **kwargs):
        return [{"marketCap": value}]

    async def _nothing_to_correct(*args, **kwargs):             # its own SEC check, not this one
        return {}, False

    fmp.get_cash_flow_statement, fmp.get_historical_prices = _statement, _closes
    fmp.get_key_metrics_ttm = _trailing
    service = _wire(fmp, _CorporateActions())
    monkeypatch.setattr(service, "_verify_buybacks", _nothing_to_correct)
    return service


async def _card(monkeypatch, co: _Company, **how: Any):
    """(the card, the cards that were stored)."""
    from test_soc_deepcheck import _served

    return await _served(_payout(monkeypatch, co, **how), co.symbol, monkeypatch)


def _shown(card) -> Dict[str, Any]:
    return card.model_dump(exclude={"as_of"})


def _shares(card) -> List[Optional[float]]:
    return [point.shares_outstanding for point in card.data_points]


def _dividends(card) -> List[Tuple[str, float]]:
    return [(year.year, year.per_share) for year in card.dividend_info.annual_dividends]


async def _as_before(*args, **kwargs):
    return [{} for _ in kwargs["series"]], True


@pytest.mark.asyncio
@every_company
async def test_the_card_is_the_one_of_a_company_counted_in_us_shares_throughout(monkeypatch, co):
    """The line, the change, the status, every market value and yield, and the dividends per share."""
    sec = co.sec()
    install(monkeypatch, sec=sec)
    card, stored = await _card(monkeypatch, co)
    assert card.degraded == [] and len(stored) == 1
    asked = len(sec.calls)
    right, _ = await _card(monkeypatch, co, right=True)
    assert len(sec.calls) == asked, "nothing to ask about"
    assert _shown(card) == _shown(right)
    assert _shares(card) == [pytest.approx(count * times, abs=0.01) for _day, count, times in co.quarters]


@pytest.mark.asyncio
async def test_sumitomos_card(monkeypatch):
    install(monkeypatch, sec=SUMITOMO.sec())
    shared = payout.get_company_shares_service()
    monkeypatch.setattr(shared, "share_factors", _as_before)
    card, _ = await _card(monkeypatch, SUMITOMO)
    assert (card.summary.share_count_change, card.summary.buyback_status) == (60.52, "Diluting")
    caps = [9_319_844.6, 9_789_417.19, 9_567_793.9, 10_526_847.07, 12_155_552.8, 20_345_201.76]
    assert [point.market_cap for point in card.data_points][:6] == pytest.approx(caps, rel=1e-5)
    assert card.dividend_info.dividend_growth_pct == 37.6, "all of it as on the day it was found"
    monkeypatch.undo()

    install(monkeypatch, sec=SUMITOMO.sec())
    card, stored = await _card(monkeypatch, SUMITOMO)
    assert _shares(card) == [6558.9, 6457.1, 6457.1, 6412.59, 6412.59, 6302.85, 6348.76, 6316.93]
    assert card.summary.share_count_change == -3.69 and card.summary.share_count_change_known
    assert card.summary.buyback_status == card.dividend_info.buyback_status == "Moderate"
    assert [point.market_cap for point in card.data_points][:6] == pytest.approx(
        [cap / 0.6 for cap in caps[:5]] + caps[5:], rel=1e-5), "five of them were 40% too low"
    assert _dividends(card) == [("2021", 38.9894), ("2022", 39.9869), ("2023", 44.1979), ("2024", 52.3707),
                                ("2025", 63.2835), ("2026", 89.4183)]
    assert card.dividend_info.dividend_growth_pct == 129.3
    assert card.degraded == [] and len(stored) == 1


@pytest.mark.asyncio
async def test_while_the_reports_cannot_be_read_the_card_is_not_an_answer(monkeypatch):
    """It is not stored, and the paid report and the chat do not use what it says about the shares."""
    from test_soc_buyback_wiring import _report_refuses

    sec = SUMITOMO.sec()
    service = install(monkeypatch, sec=sec)
    await _card(monkeypatch, SUMITOMO)                          # its market value is known by now
    service._own_counts.clear()
    sec.fail = SECUnavailableException("503")
    card, stored = await _card(monkeypatch, SUMITOMO)
    assert card.summary.buyback_status == "Diluting"
    assert card.degraded == ["share_count_check"] and stored == []
    kept, missing = _report_refuses(card)
    assert kept is None and missing
    sec.fail = None
    card, stored = await _card(monkeypatch, SUMITOMO)
    assert card.summary.buyback_status == "Moderate" and card.degraded == [] and len(stored) == 1


@pytest.mark.asyncio
async def test_a_good_card_stays_while_the_reports_cannot_be_read(monkeypatch):
    """Yesterday's. A page shows it and has it built again behind the scenes."""
    from app.services import _stale_while_revalidate as again

    sec = SUMITOMO.sec()
    shared = install(monkeypatch, sec=sec)
    good, _ = await _card(monkeypatch, SUMITOMO)
    service, stored = _payout(monkeypatch, SUMITOMO), []
    row = again.CachedRow(good, datetime.now(timezone.utc) - timedelta(hours=25), None)
    monkeypatch.setattr(service, "_check_supabase_cache", lambda *args, **kwargs: None)
    monkeypatch.setattr(service, "_read_cache_row", lambda *args, **kwargs: row)
    monkeypatch.setattr(service, "_upsert_supabase_cache_safe", lambda *args, **kwargs: stored.append(args))
    shared._own_counts.clear()                                  # nothing is remembered after a restart
    sec.fail = SECUnavailableException("503")
    try:
        for _visitor in range(3):
            payout._cache.clear()
            again.reset_for_tests()
            asked = len(sec.calls)
            assert await service.get_signal_of_confidence("SMFG", allow_stale=True) is good
            await asyncio.gather(*again._tasks.values())
            assert len(sec.calls) > asked and stored == []
        sec.fail = None
        payout._cache.clear()
        card = await service.get_signal_of_confidence("SMFG")
        assert card.summary.buyback_status == "Moderate" and card.degraded == []
    finally:
        payout._cache.clear()
        again.reset_for_tests()


def _no_count(which: int) -> Callable[[Dict[str, List[Dict[str, Any]]]], None]:
    """FMP has no share count of that quarter."""
    return lambda sent: sent["income"][which].update(weightedAverageShsOut=None, weightedAverageShsOutDil=None)


@pytest.mark.asyncio
@every_company
async def test_a_newest_quarter_without_a_count(monkeypatch, co):
    """FMP sends a new quarter before its share count now and then. The card works it out from the
    earnings per share, which are divided by the same kind of share as the quarter before."""
    install(monkeypatch, sec=co.sec())
    await _card(monkeypatch, co)                                # its market value is known by now
    card, _ = await _card(monkeypatch, co, edit=_no_count(-1))
    right, _ = await _card(monkeypatch, co, edit=_no_count(-1), right=True)
    assert card.summary == right.summary and card.dividend_info == right.dividend_info
    assert _shares(card) == [pytest.approx(count * times, abs=0.01) for _day, count, times in co.quarters]


@pytest.mark.asyncio
async def test_years_alone_are_put_right_as_well(monkeypatch):
    """The dividends of the years before, when every quarter shown counts US shares."""
    install(monkeypatch, sec=SUMITOMO.sec())
    quarters = tuple((day, count * times, 1) for day, count, times in SUMITOMO.quarters)
    card, stored = await _card(monkeypatch, SUMITOMO, quarters=quarters)
    right, _ = await _card(monkeypatch, SUMITOMO, quarters=quarters, right=True)
    assert _shown(card) == _shown(right) and card.dividend_info.dividend_growth_pct == 129.3 and stored


@pytest.mark.asyncio
@pytest.mark.parametrize("newest", [12_617.0, 7_570.0], ids=["divided by the old ratio", "ordinary shares"])
async def test_sumitomos_next_quarter_is_blank_until_a_report_tells_what_it_counts(monkeypatch, newest):
    """FMP sends it at the end of January, the annual report comes in June."""
    install(monkeypatch, sec=SUMITOMO.sec())
    card, stored = await _card(
        monkeypatch, SUMITOMO, closes=(*SUMITOMO.closes, 24.0),
        quarters=(*SUMITOMO.quarters, ("2026-12-31", newest, 6_308 / newest)))
    assert _shares(card) == [6457.1, 6457.1, 6412.59, 6412.59, 6302.85, 6348.76, 6316.93, None]
    assert (card.summary.share_count_change, card.summary.share_count_change_to) == (-2.17, "Q2 '27")
    assert card.summary.buyback_status == "Moderate"
    before, last = (point.market_cap for point in card.data_points[-2:])
    assert last / before == pytest.approx(24.0 / SUMITOMO.closes[-1]), "by the shares of the quarter before it"
    assert card.degraded == [] and len(stored) == 1


@pytest.mark.asyncio
async def test_a_year_nobody_can_tell_about_is_left_out(monkeypatch):
    """Two years from before the split at home, which no report that is read speaks for."""
    install(monkeypatch, sec=SUMITOMO.sec())
    years = (("2021-03-31", 1370.5, 5, 195.0), ("2022-03-31", 1370.9, 5, 200.0), *SUMITOMO.years[2:])
    card, stored = await _card(monkeypatch, SUMITOMO, years=years)
    assert _dividends(card) == [("2023", 44.1979), ("2024", 52.3707), ("2025", 63.2835), ("2026", 89.4183)]
    assert card.dividend_info.dividend_growth_pct == 102.3 and card.degraded == [] and len(stored) == 1


@pytest.mark.asyncio
async def test_a_year_without_a_count_is_left_out(monkeypatch):
    """Nobody can tell where between 2023 and 2025 FMP began to count US shares. Its cash flow of 2024 is
    missing, and with it the count that the dividend of that year is divided by."""
    co = _made_up((100,) * 8, 4, "four", form="20-F", covers={date(y, 12, 31): 100 for y in range(2020, 2026)},
                  years=(("2021-12-31", 400, .25, .25), ("2022-12-31", 400, .25, .26), ("2023-12-31", 400, .25, .27),
                         ("2024-12-31", 100, 1, 1.12), ("2025-12-31", 100, 1, 1.16)))
    install(monkeypatch, sec=co.sec())
    card, _ = await _card(monkeypatch, co)
    assert [paid for _year, paid in _dividends(card)] == [1.0, 1.04, 1.08, 1.12, 1.16]
    card, _ = await _card(monkeypatch, co, edit=lambda sent: sent["annual"].pop(3))
    assert _dividends(card) == [("2021", 1.0), ("2022", 1.04), ("2023", 1.08), ("2025", 1.16)]
    assert card.dividend_info.dividend_growth_pct == 16.0


_ONE_DIVIDEND = tuple((f"{year}-12-31", 100, 1, 1.0) for year in range(2021, 2026))


@pytest.mark.asyncio
@pytest.mark.parametrize("ordinary, edit", [
    (1, lambda sent: sent["quarterly"].pop()),
    (2, lambda sent: sent["income"].insert(5, {**sent["income"][5], "date": "2026-01-03"})),
], ids=["the newest cash flow is not in yet", "a quarter sent twice, three days apart"])
async def test_every_quarter_on_the_card_is_judged(monkeypatch, ordinary, edit):
    """The oldest one on the card is FMP's ninth day then. FMP counts ordinary shares in it, no report tells,
    and the company has as many shares as ever."""
    co = _made_up((100,) * 9, 3, "three", times=(*[1 / 3] * ordinary, *[1] * (5 - ordinary), *[1 / 3] * 4),
                  years=_ONE_DIVIDEND, covers={date(y, 3, 31): 100 for y in (2024, 2025, 2026)}, form="20-F")
    install(monkeypatch, sec=co.sec())
    card, _ = await _card(monkeypatch, co, edit=edit)
    assert _shares(card) == [None] + [100.0] * 7
    assert card.summary.share_count_change == 0.0 and card.summary.buyback_status != "Diluting"


@pytest.mark.asyncio
@pytest.mark.parametrize("us_shares, covers, years, form, change, growth", [
    # Between the end of September and the day that quarter is filed. Its cover counts them already.
    ((*[100] * 4, *[200] * 4), dict(zip(ENDS[:11], [100] * 6 + [200] * 5)),
     (("2024-12-31", 100, 1, 1.0), ("2025-12-31", 125, 1, 1.1)), "10-Q", 100.0, 10.0),
    # On October 1, 2025: a quarter of the year, whose average is half of what its cover counts.
    ((*[100] * 4, *[300] * 4), {date(y, 12, 31): 100 if y < 2025 else 300 for y in range(2019, 2026)},
     (*_ONE_DIVIDEND[:4], ("2025-12-31", 150, 1, 1.1)), "20-F", 200.0, 10.0),
], ids=["it doubles its shares before it files", "a merger"])
async def test_what_a_foreign_company_really_does_is_shown(monkeypatch, us_shares, covers, years, form, change, growth):
    """One US share is two ordinary ones, and FMP counts US shares throughout. Half of them, or twice as
    many, would fit one cover or the other."""
    co = _made_up(us_shares, 2, "two", covers=covers, years=years, form=form)
    sec = co.sec()
    service = install(monkeypatch, sec=sec)
    card, stored = await _card(monkeypatch, co)
    assert {call[0] for call in sec.calls} >= {"page", "submissions"} and service._own_counts
    assert _shares(card) == list(us_shares) and card.summary.buyback_status == "Diluting"
    assert (card.summary.share_count_change, card.dividend_info.dividend_growth_pct) == (change, growth)
    assert card.degraded == [] and len(stored) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [.25, 1], ids=["ordinary shares at first", "US shares at first"])
async def test_a_company_converted_twice_today_that_has_grown(monkeypatch, first):
    """Its newest counts are put right as its market value is (`WholeCount.own_count`), and that must not
    run again on the older ones: 14M of its US shares look like 34M converted twice. Where FMP had those
    right, 14M, that one makes 56M of them, and the reports bring them back."""
    us_shares = (14, 14, 20, 28, 34, 34, 34, 34)
    co = _made_up(us_shares, 4, "four", times=(first, first, .25, .25, *[4] * 4),
                  covers=dict(zip(ENDS[:11], (14, 14, 14, *us_shares))),
                  years=(("2024-12-31", 14, 1, 1.0), ("2025-12-31", 24, 1, 1.0)))
    service = install(monkeypatch, sec=co.sec())
    card, _ = await _card(monkeypatch, co)
    assert service.peek("TEST").eps_off
    assert _shares(card) == list(us_shares) and card.summary.share_count_change == 142.86
    assert [point.market_cap for point in card.data_points] == [count * 20 for count in us_shares]


#: One US share is two ordinary ones, which FMP counted in the first two quarters, and the company has twice
#: the shares since autumn.
DOUBLED = _made_up(
    (277, 271, 266, 264, 535, 525, 526, 527), 2, "two", times=(.5, .5, *[1] * 6),
    covers=dict(zip(_ends(2023)[2:], (276, 276, 276, 276, 277, 271, 266, 264, 535, 525, 526, 527, 527))),
    years=(("2023-12-31", 552.0, .5, 1.0), ("2024-12-31", 549.0, .5, 1.1), ("2025-12-31", 397.5, 1, 2.3)),
)._replace(closes=(30.0, 31.0, 33.0, 30.0, 36.0, 38.0, 41.0, 40.0))


@pytest.mark.asyncio
@pytest.mark.parametrize("today, edit, values", [
    (527 * M, None, (277 * 30, 271 * 31)), (700 * M, None, (277 * 30, 271 * 31)),
    (527 * M, _no_count(0), (271 * 30, 271 * 31)),
], ids=["as many shares today", "more of them since", "a quarter without a count"])
async def test_the_market_values_of_a_company_that_really_doubled(monkeypatch, today, edit, values):
    """FMP's market value of a day is its close times the count FMP had that day, so it goes the way of
    that count: also in a quarter with half the shares of today."""
    install(monkeypatch, sec=DOUBLED.sec())
    how = {"us_shares": today, "cap": today * 20, **({"edit": edit} if edit else {})}
    card, _ = await _card(monkeypatch, DOUBLED, **how)
    assert [point.market_cap for point in card.data_points][:3] == [*values, 266 * 33]
    assert card.summary.buyback_status == "Diluting"
    right, _ = await _card(monkeypatch, DOUBLED, **how, right=True)
    if edit is None:
        assert _shown(card) == _shown(right) and card.summary.share_count_change == 90.25


@pytest.mark.parametrize("today, behind, stays", [
    (100, 200, False), (100, 228, False), (100, 97, True),
    (400, 200, False), (400, 97, True), (400, 50, True), (400, 300, True),
], ids=["on the count FMP sent", "a little off it", "on US shares already", "today's count is another one",
        "another one, and on US shares", "another one, and nobody knows what it stands on",
        "another one, and it is nearer to the one FMP sent"])
def test_only_a_market_value_on_a_count_that_was_put_right_is_rebuilt(today, behind, stays):
    ends = [day.isoformat() for day in ENDS[:4]]
    caps = {end: 30.0 * (behind if n == 1 else 100) * M for n, end in enumerate(ends)}
    out = payout.SignalOfConfidenceService._recounted_market_caps(
        caps, dict.fromkeys(ends, 100 * M), dict.fromkeys(ends, 30.0), today * M, "TEST",
        sent=dict.fromkeys(ends[:2], 200 * M))
    assert out == {**caps, ends[1]: caps[ends[1]] if stays else 3_000 * M}


def test_a_market_value_on_the_shares_of_its_own_day_is_not_rebuilt():
    """FMP counted ordinary shares up to September, 554M, and the company sold as many shares as it had
    within the next quarter: 420M on average, 535M at the end of it."""
    ends = [day.isoformat() for day in ENDS[6:9]]
    caps = dict(zip(ends, (20.0 * 554 * M, 20.0 * 535 * M, 20.0 * 535 * M)))
    out = payout.SignalOfConfidenceService._recounted_market_caps(
        caps, dict(zip(ends, (277 * M, 420 * M, 535 * M))), dict.fromkeys(ends, 20.0), 535 * M, "TEST",
        sent={ends[0]: 554 * M})
    assert out == {**caps, ends[0]: 20.0 * 277 * M}


@pytest.mark.asyncio
@pytest.mark.parametrize("country", ["US", "GB"])
async def test_a_merger_is_still_a_jump(monkeypatch, country):
    """Devon Energy's. A US company is never asked about; the reports of a foreign one say the shares are
    real."""
    counts = (623, 643, 635, 628, 621, 616, 937, 1142)
    merged = _made_up(counts, 3, "three", covers=dict(zip(ENDS[3:11], counts)),
                      years=(("2024-12-31", 630, 1, 1.4), ("2025-12-31", 620, 1, 0.96)))._replace(country=country)
    sec = merged.sec()
    install(monkeypatch, sec=sec)
    card, stored = await _card(monkeypatch, merged)
    assert _shares(card) == list(counts)
    assert card.summary.buyback_status == "Diluting" and card.summary.share_count_change == 83.31
    assert len(stored) == 1 and (sec.calls == []) is (country == "US")


@pytest.mark.asyncio
@pytest.mark.parametrize("quarters", [
    [(866.69, .1)] * 8, [(1_733.38, .05)] * 4 + [(866.69, .1)] * 4, [(866.69, .1)] * 7 + [(86.67, 1)],
], ids=["US shares of before", "ordinary shares at first", "today's since the change"])
async def test_a_company_whose_us_share_has_changed_since_its_reports(monkeypatch, quarters):
    """Lufax: two ordinary shares to a US one in each of its reports, and twenty since October 2026. FMP counts
    its ordinary shares in one of the years, which the reports prove, and nothing they say fits today's US
    shares: all eight quarters were blank, which `WholeCount.own_count` has put right already."""
    reports = tuple(
        _Report(period, filed, _cover(count, "LU", "two")) for period, filed, count in (
            ("2025-12-31", "2026-04-20", 1_733_377_784), ("2024-12-31", "2025-04-20", 1_733_377_784),
            ("2023-12-31", "2024-04-20", 1_146_319_171)))
    sec = _Reports(*reports, form="20-F")
    service = install(monkeypatch, sec=sec)
    card, stored = await _card(monkeypatch, _Company(
        "LU", "0001816007", "CN", "CNY", 7.0, 7.32, 866_688_892 * 7.32, 1_733_377_784 / 20,
        tuple((day.isoformat(), *count) for day, count in zip(_ends(2025)[:8], quarters, strict=True)),
        (("2023-12-31", 573.16, .1, 0.0), ("2024-12-31", 1_440.0, .05, 0.0), ("2025-12-31", 866.69, .1, 0.0)),
        (.732,) * 7 + (7.32,), reports))
    assert service.peek("LU").changed == (2.0, 20.0)
    assert _shares(card) == [86.67] * 8 and card.summary.share_count_change == 0
    assert card.degraded == [] and len(stored) == 1


async def _rows_on_us_shares(symbol, income, ratios, annual, company, counted=None):
    service = payout.SignalOfConfidenceService.__new__(payout.SignalOfConfidenceService)
    return await service._on_us_shares(symbol, income, ratios, annual, company, counted)


@pytest.mark.asyncio
@pytest.mark.parametrize("cik, of_the_row, newest", [
    ("0001022837", None, True), (None, "1022837", True), ("0001022837", "0000000077", False)])
async def test_a_row_is_put_on_us_shares_as_a_whole(monkeypatch, caplog, cik, of_the_row, newest):
    """Its count and everything in it that is divided by that count. In a row without a count the earnings
    per share tell which one it is. SEC is asked by the filer's number in the statements, else by the one of
    the company's row. Of two rows for one quarter the card reads FMP's first, and a year's count is the one
    of its cash flow: net income is often another in two statements."""
    sec = SUMITOMO.sec()
    install(monkeypatch, sec=sec)

    def quarter(day, count, eps, known=True, **more):
        return {"date": day, "cik": cik, "weightedAverageShsOut": count if known else None, "eps": eps,
                "netIncome": count * eps, **more}

    def year(number, per_share):
        return {"date": f"{number}-03-31", "fiscalYear": str(number), "period": "FY", **dict.fromkeys(
            ("dividendPerShare", "operatingCashFlowPerShare", "netIncomePerShare"), per_share), "currentRatio": 3.0}

    income = [quarter("2026-03-31", 6302.847e6, 30.36, known=newest), quarter("2025-12-31", 3847.554e6, 362.51, False),
              quarter("2025-03-31", 3874.26e6, 50.0), quarter("2025-03-31", 9e9, 21.5),
              quarter("2024-12-31", 3935.34e6, 50.0), quarter(None, 1.0, 1.0), quarter("n/a", 1.0, 1.0)]
    ratios = [year(2026, 3.0), year(2025, 6.0), year(2024, 6.0),
              {"period": "FY", "fiscalYear": "2023", "dividendPerShare": 1.0}]
    annual = [{"date": f"{number}-03-31", "fiscalYear": str(number), "period": "FY",
               "operatingCashFlow": count * per_share, "netIncome": count * per_share * 1.2}
              for number, count, per_share in ((2026, 6404e6, 3.0), (2025, 3909.5e6, 6.0), (2024, 3998e6, 6.0))]
    company = ({"symbol": "SMFG"}, {"country": "JP", "cik": of_the_row})
    rows, years, checked = await _rows_on_us_shares("SMFG", income, ratios, annual, company)
    assert checked and {call[1] for call in sec.calls if call[0] == "submissions"} == {"0001022837"}
    assert rows[0] is income[0] and rows[5:] == income[5:] and years[0] is ratios[0] and years[3] is ratios[3]
    assert rows[1] == {**income[1], "eps": pytest.approx(362.51 * 0.6), payout._COUNT_AS_SENT: None}
    assert rows[2] == {**income[2], "weightedAverageShsOut": pytest.approx(6457.1e6), "eps": pytest.approx(30),
                       payout._COUNT_AS_SENT: 3874.26e6}
    for before, after in zip(ratios[1:3], years[1:3]):
        assert after == {**before, **dict.fromkeys(
            ("dividendPerShare", "operatingCashFlowPerShare", "netIncomePerShare"), pytest.approx(3.6)),
            payout._COUNT_AS_SENT: None}
    await _rows_on_us_shares("SMFG", income, [], [], company)
    quarters = "quarters 2024-12-31 x1.667, 2025-03-31 x1.667, 2025-12-31 x1.667"
    assert [r.getMessage().split("put on US shares: ")[1] for r in caplog.records
            if "[soc-share-units] ticker=SMFG" in r.getMessage()] == [
        f"{quarters}; years 2024-03-31 x1.667, 2025-03-31 x1.667", f"{quarters}; years none"]


@pytest.mark.asyncio
async def test_a_row_nobody_can_tell_about_has_nothing_that_depends_on_it(monkeypatch, caplog):
    """No count and no figure per share. A dividend of nothing is nothing per any share."""
    install(monkeypatch, sec=SUMITOMO.sec())
    income = [{"date": day.isoformat(), "cik": SUMITOMO.cik, "weightedAverageShsOut": count, "eps": 2.0, "revenue": 7.0}
              for day, count in {**_quarters(50, *_SUMITOMO)}.items()]
    per_share = {"operatingCashFlowPerShare": 6.0, "netIncomePerShare": 5.0}
    ratios = [{"date": f"{year}-03-31", "fiscalYear": str(year), "period": "FY", "dividendPerShare": paid, **per_share}
              for year, paid in ((2026, 3.0), (2025, 2.0), (2024, 1.0), (2023, 0.0))]
    annual = [{**row, "operatingCashFlow": count * 6.0 * M, "netIncome": count * 5.0 * M}
              for row, count in zip(ratios, (6404.0, 3909.5, 50.0, 50.0), strict=True)]
    rows, years, checked = await _rows_on_us_shares("SMFG", income, ratios, annual, (_JAPAN,))
    assert checked and rows[0] == {
        **income[0], "weightedAverageShsOut": None, "eps": None, payout._COUNT_AS_SENT: 50 * M}
    assert rows[1]["weightedAverageShsOut"] == pytest.approx(3935.34e6 / 0.6) and rows[-1] is income[-1]
    nothing = {**dict.fromkeys(per_share), payout._COUNT_AS_SENT: None}
    assert years[2:] == [{**ratios[2], "dividendPerShare": None, **nothing}, {**ratios[3], **nothing}]
    assert "2024-09-30 unknown, 2024-12-31 x1.667" in caplog.text
    assert "years 2023-03-31 unknown, 2024-03-31 unknown, 2025-03-31 x1.667" in caplog.text


@pytest.mark.asyncio
async def test_a_company_converted_twice_in_some_quarters_keeps_its_own_repair(monkeypatch):
    """ATRenew: 242M, then 362M for the same 242M US shares. Its count is put right quarter by quarter
    since the market value is (`WholeCount.own_count`), and no older report is asked for."""
    counts = (240.0, 241.0, 242.0, 242.1, 362.27, 361.86, 362.57, 361.69)
    page = _cover(146_337_408, "RERE", "0.6667")
    sec = _Reports(_Report("2025-12-31", "2026-03-31", page), _Report("2024-12-31", "2025-04-01", page))
    service = install(monkeypatch, sec=sec)
    whole = WholeCount(361.69 * M, (CountedClass(241.13 * M, False),), us_shares=True, eps_off=True)
    monkeypatch.setattr(service, "peek", lambda symbol: whole)
    asked: List[float] = []
    real = service.share_factors

    async def _share_factors(symbol, **kwargs):
        asked.extend(count / M for count in kwargs["series"][0].values())
        return await real(symbol, **kwargs)

    monkeypatch.setattr(service, "share_factors", _share_factors)
    income = [{"date": day.isoformat(), "weightedAverageShsOut": count * M, "eps": 1.0}
              for day, count in zip(ENDS[3:11], counts, strict=True)]
    rows, ratios, checked = await _rows_on_us_shares("RERE", income, [], [], ({"country": "CN"},), whole)
    assert checked and ratios == [] and all(new is old for new, old in zip(rows, income, strict=True))
    assert sec.calls == [] and asked == pytest.approx([241] * 8, abs=1.2)
