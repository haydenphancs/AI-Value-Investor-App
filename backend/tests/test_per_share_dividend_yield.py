"""The payout card counts its dividend yields per share wherever the payments can be checked (owner, 2026-12-25; payload 24).

From cash, four quarters hold three or five quarterly payments as the calendar falls: Toronto-Dominion read 2.37% for
2.85%, Coca-Cola 2.78% for 2.26%. Here: what a price step paid, which payments make a year, when the rule keeps cash,
the whole card behind FMP's own client, and what Cay AI is told.
"""
from __future__ import annotations

import asyncio
import random
from datetime import date, datetime, timedelta, timezone

import pytest

from app.integrations.fmp import FMPUnavailableException
from app.schemas.signal_of_confidence import SignalOfConfidenceResponse, SignalOfConfidenceSummarySchema
from app.services import _stale_while_revalidate as swr
from app.services import chat_financials_tool as cft
from app.services import corporate_actions_service as cas
from app.services import per_share_dividend_yield as ps
from app.services import signal_of_confidence_service as sos
from app.services.agents.fmp_tools import shareholder_returns_block
from app.services.corporate_actions_service import (
    AdjustmentEvent,
    CorporateActionsService,
    dividend_steps,
    estimated_dividend_amount,
)
from app.services.price_service import PriceService
from app.services.signal_of_confidence_service import SignalOfConfidenceService as S
from test_ai_datatools_2026_12_20 import _half_payer, _kf
from test_fund_shape_caching_soc_hc import _FakeSupabase, _run_upserts_inline, _soc_reset, _soc_written
from test_soc_wrong_share_counts import (  # noqa: F401 — `card` and `service` are fixtures
    _FROM,
    _FULL,
    _TORONTO_DOMINION,
    _TORONTO_DOMINION_YEARS,
    _traded,
    _Upstream,
    _yields,
    card,
    service,
)

_LOWERED = "historical-price-eod/dividend-adjusted"


def _weekdays(first, last):
    day, end = date.fromisoformat(first), date.fromisoformat(last)
    while day <= end:
        if day.weekday() < 5:
            yield day.isoformat()
        day += timedelta(days=1)


def _legs(paid, closes):
    """FMP's two price series, to the cent: the closes, and the closes lowered by every later payment."""
    days, factor, lowered = sorted(closes), 1.0, {}
    for before, day in reversed(list(zip([None, *days], days))):
        lowered[day] = round(closes[day] * factor, 2)
        if day in paid:
            factor *= 1 - paid[day] / closes[before]
    return ([{"date": day, "close": closes[day]} for day in days],
            [{"date": day, "adjClose": lowered[day]} for day in days])


def _steps(paid, closes):
    """The dividend steps as the service derives them."""
    return dividend_steps(CorporateActionsService._events_from_legs("X", _legs(paid, closes), "dividend"))


def _walk(first, last, price):
    """A share that wanders by a cent or a few every day."""
    rng, out = random.Random(1), {}
    for day in _weekdays(first, last):
        price = round(price + rng.choice((-.07, -.03, -.01, .01, .02, .08)), 2)
        out[day] = price
    return out


# ── what a price step paid ───────────────────────────────────────────────────

_FORD = {day: 0.15 for day in ("2024-02-15", "2024-05-07", "2024-08-07", "2024-11-07", "2025-02-18", "2025-05-12",
                               "2025-08-11", "2025-11-07", "2026-02-13", "2026-05-08", "2026-08-07", "2026-11-06")}


def test_a_payment_is_measured_to_a_fraction_of_a_cent():
    """One day's step of a $10 share carries most of a cent of rounding; a whole stretch between payments does not, and
    a year's error is only that of its two ends."""
    steps = _steps(_FORD, _walk("2023-08-01", "2026-12-24", 12.0))
    found = {ev.date: ev.amount for ev in steps if ev.amount}
    assert found == {day: pytest.approx(0.15, abs=0.0025) for day in _FORD}
    assert max(abs(estimated_dividend_amount(ev) - 0.15) for ev in steps if ev.date in _FORD) > 0.005
    for year in ("2024", "2025", "2026"):
        assert sum(amount for day, amount in found.items() if day[:4] == year) == pytest.approx(0.60, rel=0.005)
    assert len(steps) > len(_FORD), "the series must hold rounding steps too, and none of them is a payment"


def test_a_special_dividend_is_measured_whole():
    paid = {"2023-11-02": 1.02, "2023-12-27": 15.0, "2024-02-01": 1.02, "2024-04-25": 1.16}
    steps = _steps(paid, _walk("2023-08-01", "2024-12-24", 660.0))
    assert {ev.date: ev.amount for ev in steps if ev.amount} == {
        day: pytest.approx(amount, abs=0.005) for day, amount in paid.items()}


def test_a_payment_rounding_alone_could_make_has_no_amount():
    """The step itself, and its date, stay."""
    (step,) = [ev for ev in _steps({"2024-05-07": 0.01}, _walk("2024-01-02", "2024-12-24", 10.0)) if ev.date == "2024-05-07"]
    assert step.amount is None and estimated_dividend_amount(step) == pytest.approx(0.01, abs=0.005)


def test_a_payment_of_four_cents_has_one():
    (step,) = [ev for ev in _steps({"2024-05-07": 0.04}, _walk("2024-01-02", "2024-12-24", 10.0)) if ev.date == "2024-05-07"]
    assert step.amount == pytest.approx(0.04, abs=0.0025)


def test_a_payment_of_the_newest_session_is_measured_too():
    assert _steps({"2024-12-24": 0.5}, _walk("2024-01-02", "2024-12-24", 60.0))[0].amount == pytest.approx(0.5, abs=0.02)


def test_a_payment_is_measured_on_the_close_before_it():
    """The share falls or jumps on the day itself, whatever it paid."""
    closes = {day: 100.0 if day < "2024-05-07" else 130.0 for day in _weekdays("2024-01-02", "2024-12-24")}
    assert _steps({"2024-05-07": 1.0}, closes)[0].amount == pytest.approx(1.0, abs=0.01)


@pytest.mark.parametrize("seen", [("2024-02-05", "2024-05-06"), ("2019-08-05", "2019-11-04")])
def test_payments_too_small_to_see_are_not_added_to_the_one_beside_them(seen):
    """Howmet's two cents a quarter for four years read as 13.5 cents on the first payment that shows."""
    small = {f"{year}-{day}": 0.02 for year in range(2020, 2024) for day in ("02-03", "05-05", "08-04", "11-03")}
    steps = _steps({**small, **dict.fromkeys(seen, 0.05)}, _walk("2019-02-01", "2024-12-24", 100.0))
    assert {ev.date: ev.amount for ev in steps if ev.amount} == {day: pytest.approx(0.05, abs=0.0025) for day in seen}


def test_a_price_that_comes_back_over_two_days_paid_nothing():
    """Five dollars on the day itself, and none between the weeks before it and the weeks after."""
    full, lowered = _legs({}, {day: 1000.0 for day in _weekdays("2024-01-02", "2024-12-24")})
    lowered[100]["adjClose"], lowered[101]["adjClose"] = 1005.0, 1002.0
    (step,) = dividend_steps(CorporateActionsService._events_from_legs("X", (full, lowered), "dividend"))
    assert estimated_dividend_amount(step) == pytest.approx(4.975, abs=0.001) and step.amount is None


def test_the_amount_does_not_make_a_step_another_step():
    """A stored step carries none."""
    assert AdjustmentEvent("2024-05-07", 0.99, amount=0.5) == AdjustmentEvent("2024-05-07", 0.99)


# ── which payments make a year ───────────────────────────────────────────────

def _paid(*rows):
    return [(date.fromisoformat(day), amount) for day, amount in rows]


def _every(*gaps, last="2026-12-01", amount=1.0):
    """Payments these many days apart, the newest on ``last``."""
    days = [date.fromisoformat(last)]
    for gap in reversed(gaps):
        days.insert(0, days[0] - timedelta(days=gap))
    return [(day, amount) for day in days]


@pytest.mark.parametrize("gaps, a_year", [
    ((30, 31, 28, 31), 12), ((91, 91, 84, 98), 4), ((182, 183, 182), 2), ((365, 364), 1),
    ((147, 218, 147, 218, 147), 2),                         # Novo Nordisk: March and August
    ((91, 91, 91, 273, 91), 4),                             # one payment not seen
    ((50, 50, 50), None), ((60, 60, 60), None), ((120, 120, 120), None), ((280, 280), None), ((500, 500), None),
    ((91,), None), ((), None),
])
def test_the_rhythm(gaps, a_year):
    assert ps.payments_a_year(_every(*gaps)) == a_year


def _total(payments, end, a_year=4, **reading):
    """The year to ``end`` as it reads that day, or once the last of ``payments`` has come."""
    end = date.fromisoformat(end)
    return ps.year_total(payments, ps.counts_until(payments, max(end, payments[-1][0]), **reading), end, a_year)


_QUARTERLY = _paid(("2024-07-10", 1), ("2024-10-10", 2), ("2025-01-10", 4), ("2025-04-10", 8),
                   ("2025-07-10", 16), ("2025-10-10", 32), ("2026-01-09", 64), ("2026-04-09", 128),
                   ("2026-07-10", 256), ("2026-10-09", 512))


@pytest.mark.parametrize("end, quarters", [
    ("2026-12-24", 64 + 128 + 256 + 512),
    ("2026-10-09", 64 + 128 + 256 + 512),                   # 365 days hold five: 10 October 2025 as well
    ("2026-10-08", 32 + 64 + 128 + 256),
    ("2025-10-09", 2 + 4 + 8 + 16),                         # 10 October 2024 is 364 days back
    ("2026-01-09", 8 + 16 + 32 + 64),
])
def test_a_quarters_payment_counts_once(end, quarters):
    assert _total(_QUARTERLY, end) == quarters


@pytest.mark.parametrize("known_later", [True, False])
def test_a_payment_that_comes_late_is_last_years_until_it_does(known_later):
    """365 days before 7 November 2026 no longer hold 31 October 2025; its repeat went ex on the 12th. The answer is
    the same before and after that payment is known, or every bar would move with the next one."""
    payments = _paid(("2024-10-31", 1), ("2025-01-31", 1), ("2025-04-30", 1), ("2025-07-31", 1), ("2025-10-31", 2),
                     ("2026-01-30", 4), ("2026-04-30", 8), ("2026-07-31", 16), ("2026-11-12", 32))
    assert _total(payments if known_later else payments[:-1], "2026-11-07") == 2 + 4 + 8 + 16
    if known_later:
        assert _total(payments, "2026-11-12") == 4 + 8 + 16 + 32


def test_a_one_off_shortly_before_the_regular_payment_is_not_its_repeat():
    payments = _paid(("2025-10-31", 1), ("2026-01-30", 1), ("2026-05-01", 1), ("2026-07-31", 1),
                     ("2026-10-10", 30), ("2026-10-30", 1))
    assert _total(payments, "2026-10-15") == _total(payments, "2026-12-24") == 34


def test_a_one_off_comes_on_top_for_a_year():
    """Costco's $30, 24 days after its regular payment, repeats nothing and replaces nothing."""
    costco = _paid(("2025-05-02", 1.30), ("2025-08-01", 1.30), ("2025-10-31", 1.30), ("2026-01-30", 1.30),
                   ("2026-05-01", 1.47), ("2026-07-24", 1.47), ("2026-10-30", 1.47), ("2026-11-24", 30.0),
                   ("2027-01-29", 1.47), ("2027-04-30", 1.62), ("2027-07-30", 1.62), ("2027-10-29", 1.62))
    assert _total(costco, "2026-11-23") == pytest.approx(5.71)
    assert _total(costco, "2026-12-24") == _total(costco[:8], "2026-12-24") == pytest.approx(35.71)
    assert _total(costco, "2027-11-23") == pytest.approx(36.33)
    assert _total(costco, "2027-11-24") == pytest.approx(6.33), "a year, and not a day more"


def test_a_year_holds_no_date_twice():
    """Beacon Financial's payment of 30 September 2024 is no part of the year to 30 September 2025: its bar read 3.80%
    for 3.03%."""
    paid = _paid(("2024-02-20", 1), ("2024-05-20", 1), ("2024-08-20", 1), ("2024-09-30", 5), ("2024-11-20", 1),
                 ("2025-02-20", 1), ("2025-05-20", 1), ("2025-08-20", 1), ("2025-11-20", 1))
    assert (_total(paid, "2025-09-29"), _total(paid, "2025-09-30")) == (9, 4)


def test_a_payment_of_a_leap_day_counts_through_february():
    yearly = _paid(("2022-02-28", 1), ("2023-02-28", 1), ("2024-02-29", 1))
    assert _total(yearly, "2025-02-28", 1, late=False) == 1 and _total(yearly, "2025-03-01", 1, late=False) is None


@pytest.mark.parametrize("next_one, repeated", [("2025-11-15", True), ("2025-11-16", False)])
def test_a_repeat_comes_within_45_days_of_the_same_date(next_one, repeated):
    paid = _paid(("2024-08-11", 1), ("2024-10-01", 10), ("2024-11-10", 1), ("2025-02-10", 1), ("2025-05-11", 1),
                 ("2025-08-11", 1), ("2025-11-10", 1), (next_one, 10))
    assert _total(paid, "2025-10-31") == (14 if repeated else 4)


def test_a_one_off_before_the_next_regular_payment_has_two_readings():
    """Costco's $15 of 27 December 2023: that quarter's dividend early, or on top of last year's? Dates cannot tell."""
    costco = _paid(("2022-02-03", 0.79), ("2022-04-28", 0.90), ("2022-07-28", 0.90), ("2022-10-27", 0.90), ("2023-02-02", 0.90),
                   ("2023-05-04", 1.02), ("2023-08-24", 1.02), ("2023-11-02", 1.02), ("2023-12-27", 15.0), ("2024-02-01", 1.02))
    assert _total(costco[:-1], "2023-12-31", early=True) == pytest.approx(18.06)
    assert _total(costco[:-1], "2023-12-31", early=False) == pytest.approx(18.96)
    assert _total(costco, "2023-12-31") == pytest.approx(18.96), "settled once the regular one has come"


@pytest.mark.parametrize("payments, end, a_year", [
    (_QUARTERLY[:-3], "2026-10-31", 4),                     # nothing since January
    (_QUARTERLY[-3:], "2026-10-31", 4),                     # began this April
    ([p for p in _QUARTERLY if p[1] != 64], "2026-10-31", 4),
    (_every(365, 365, last="2025-05-01"), "2026-12-24", 1),
    (_every(*[30] * 9, last="2026-12-01"), "2026-12-24", 12),
    (_every(*[30] * 14, last="2026-10-15"), "2026-12-24", 12),
    # four payments, one of them a one-off that hides a hole in the middle, at the end, at the start
    (_paid(("2025-01-10", 1), ("2025-04-10", 1), ("2025-05-20", 9), ("2025-10-10", 1)), "2025-12-24", 4),
    (_paid(("2025-01-10", 1), ("2025-04-10", 1), ("2025-05-20", 9), ("2025-07-10", 1)), "2025-12-24", 4),
    (_paid(("2025-05-20", 9), ("2025-06-10", 1), ("2025-09-10", 1), ("2025-12-10", 1)), "2025-12-24", 4),
])
def test_a_year_that_is_not_whole_has_no_total(payments, end, a_year):
    assert _total(payments, end, a_year) is None


def test_the_other_rhythms_make_a_year_too():
    assert _total(_every(*[30] * 24, last="2026-12-01"), "2026-12-24", 12) == 12
    assert _total(_every(147, 218, 147, 218, last="2026-08-17"), "2026-12-24", 2) == 2
    assert _total(_every(147, 218, 147, 218, last="2026-08-17"), "2026-03-10", 2) == 2
    assert _total(_every(370, 360, 365, last="2026-05-12"), "2026-05-01", 1) == 1


# ── when the rule answers ────────────────────────────────────────────────────

_ENDS = ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]
_FLAT = {day: 100.0 for day in _weekdays("2021-08-23", "2026-12-24")}
_DAYS = [f"{year}-{month}" for year in range(2022, 2027) for month in ("02-10", "05-11", "08-11", "11-10")]


def _events(paid=None):
    paid = {day: 1.0 for day in _DAYS} if paid is None else paid
    return [AdjustmentEvent(day, 0.99, prev_close=100.0, amount=amount) for day, amount in paid.items()]


def _ask(paid=None, *, closes=_FLAT, at_ends=None, fmp=4.0, price=80.0, previous_close=100.0):
    at_ends = dict.fromkeys(_ENDS, 100.0) if at_ends is None else at_ends
    return ps.per_share_yields(_events(paid), closes, at_ends, fmp, price, previous_close)


def test_today_is_fmps_figure_over_the_price_and_each_bar_its_own_year():
    paid = {day: 1.0 if day < "2025-11" else 1.5 for day in _DAYS}
    yields, why = _ask(paid, fmp=6.0, at_ends={**dict.fromkeys(_ENDS, 100.0), "2026-09-30": 125.0})
    assert (yields.now, why) == (7.5, "")
    assert yields.by_end == dict(zip(_ENDS, [4.0, 4.0, 4.0, 4.5, 5.0, 5.5, 4.8]))


@pytest.mark.parametrize("fmp, checked", [(4.0, True), (4.08, True), (3.93, True), (4.09, False), (3.91, False), (5.0, False)])
def test_the_newest_year_must_agree_with_fmp_within_two_percent(fmp, checked):
    yields, why = _ask(fmp=fmp)
    assert (yields is not None) is checked and bool(why) is not checked


@pytest.mark.parametrize("fmp, checked", [(0.149, True), (0.131, True), (0.151, False), (0.129, False)])
def test_a_yearly_total_of_cents_must_agree_within_one(fmp, checked):
    """Empire State Realty pays 3.5 cents a quarter: half a cent of rounding in the newest payment is 4% of the year."""
    assert (_ask({day: 0.035 for day in _DAYS}, fmp=fmp)[0] is not None) is checked


@pytest.mark.parametrize("fmp, amount", [(4.0, 1.25), (4.25, 1.25), (4.0, 0.52)])
def test_a_payment_of_the_newest_session_changes_no_bar(fmp, amount):
    """FMP counts it the same day or the next; or it is no payment at all, only that day's price moving."""
    paid = {day: 1.0 for day in _DAYS if day != "2026-11-10"} | {"2026-12-24": amount}
    if amount == 0.52:
        paid["2026-11-10"] = 1.0
    yields, _why = _ask(paid, fmp=fmp, at_ends=dict.fromkeys([*_ENDS, "2026-12-24"], 100.0))
    assert set(yields.by_end.values()) == {4.0} and yields.now == round(fmp / 80 * 100, 2)


@pytest.mark.parametrize("newest, fmp", [
    ({"2026-12-16": 15.0}, 19.0),                           # a one-off five weeks before the next regular payment
    ({"2026-12-16": 1.0}, 4.0),                             # that payment itself, early
])
def test_fmps_figure_tells_a_one_off_from_an_early_payment(newest, fmp):
    """Today's figure and the bar it falls into are read the same way."""
    paid = {f"{year}-{day}": 1.0 for year in range(2022, 2027) for day in ("01-20", "04-21", "07-21", "10-20")} | newest
    yields, _why = _ask(paid, fmp=fmp, at_ends=dict.fromkeys(["2026-09-30", "2026-12-20"], 100.0))
    assert yields.by_end == {"2026-09-30": 4.0, "2026-12-20": fmp}


def test_a_one_off_paid_two_years_running_ends_with_its_year():
    """Petrobras's of December 2024 (its bar read 14.40% for 10.20%), CME's (3.95% for 1.83%): having repeated another
    is no reason to count for longer than a year."""
    paid = {**{day: 1.0 for day in _DAYS}, "2023-12-12": 10.0, "2024-12-11": 10.0}
    ends = {"2024-12-31": 14.0, "2025-09-30": 14.0, "2025-12-31": 4.0, "2026-09-30": 4.0}
    assert _ask(paid, at_ends=dict.fromkeys(ends, 100.0))[0].by_end == ends


@pytest.mark.parametrize("fmp", [14.0, 4.0])
def test_fmps_figure_tells_an_overdue_payment_from_one_that_stopped(fmp):
    """A one-off of the last two Decembers has not come by the 24th."""
    paid = {**{day: 1.0 for day in _DAYS}, "2024-12-09": 10.0, "2025-12-10": 10.0}
    yields, _why = _ask(paid, fmp=fmp, at_ends=dict.fromkeys(["2025-12-31", "2026-12-15"], 100.0))
    assert yields.by_end == {"2025-12-31": 14.0, "2026-12-15": fmp}


def test_a_payment_is_overdue_for_45_days():
    """Then it has stopped, whatever FMP's figure still holds."""
    ask = lambda last: _ask({**{day: 1.0 for day in _DAYS}, "2024-11-05": 10.0, last: 10.0}, fmp=14.0)[0]
    assert ask("2025-11-09") is not None and ask("2025-11-08") is None


@pytest.mark.parametrize("older, counted", [
    (["2024-01-22"], True),
    (["2022-01-10", "2022-04-11", "2022-07-11", "2022-10-10", "2024-01-22"], True),    # quarterly until 2022
    ([], False), (["2022-01-24"], False),
])
def test_a_yearly_payer_keeps_its_rhythm_until_its_next_payment(older, counted):
    """From late July to mid August the years on ICICI Bank's card hold two payments: it read 0.00% for 0.70%."""
    yields, why = _ask(dict.fromkeys([*older, "2025-01-20", "2026-01-20"], 4.0))
    assert (yields and set(yields.by_end.values())) == ({4.0} if counted else None)
    assert ("no steady rhythm in 2" in why) is not counted


@pytest.mark.parametrize("fmp, checked", [(4.0, True), (3.0, False)])
def test_a_regular_payment_running_late_still_counts(fmp, checked):
    """FedEx's of 15 December 2025, nine days overdue on 24 December 2026, is in FMP's own figure. Once FMP drops it
    there is no whole year to count."""
    paid = {f"{year}-{day}": 1.0 for year in range(2022, 2027) for day in ("03-09", "06-22", "09-14", "12-15")}
    del paid["2026-12-15"]
    yields, _why = _ask(paid, fmp=fmp)
    assert (yields is not None) is checked
    if checked:
        assert set(yields.by_end.values()) == {4.0}


@pytest.mark.parametrize("day, amount, checked", [
    ("2024-12-11", 15.0, True), ("2024-12-11", 15.1, False),
    ("2023-12-11", 36.0, True),                             # before the years this card draws
])
def test_a_payment_the_size_of_a_spin_off_keeps_cash(day, amount, checked):
    """Danaher's Fortive reads as a payment of $24.56, 36% of the price: FMP adjusted one of its two series for it."""
    assert (_ask({**{day: 1.0 for day in _DAYS}, day: amount})[0] is not None) is checked


@pytest.mark.parametrize("quote", [
    {"previous_close": 66.7, "price": 66.0}, {"previous_close": 80.0, "price": 80.4},       # 3 for 2, 5 for 4: not yet in the series
    {"previous_close": 200.0, "price": 201.0},                                              # 2 for 1: not yet in the quote
    {"previous_close": 100.0, "price": 66.7}, {"previous_close": 100.0, "price": 200.0},    # in one of its two prices
    {"previous_close": 94.0}, {"previous_close": 106.0},
])
def test_no_yield_across_a_split(quote):
    yields, said = _ask(**quote)
    assert yields is None and "not of the same share" in said


@pytest.mark.parametrize("quote", [
    {"price": 138.0},                                       # Oracle rose 36% in a day
    {"price": 74.0, "closes": {**_FLAT, "2026-12-24": 74.0}},
    {"previous_close": 95.5},                               # FMP lowers it by the day's dividend
    {"closes": {**_FLAT, "2026-12-23": 60.0, "2026-12-24": 60.0}, "price": 90.0},   # the third close back
])
def test_a_wild_day_is_no_split(quote):
    assert _ask(**quote)[0] is not None


@pytest.mark.parametrize("change, why", [
    ({"price": None}, "no price"), ({"price": 0.0}, "no price"), ({"closes": {}}, "no price"),
    ({"previous_close": None}, "no close"),
    ({"paid": {}}, "no steady rhythm in 0"),
    ({"paid": {day: 1.0 for day in _DAYS if day != "2024-08-11"}}, "the year to 2025-03-31 is not whole"),
    ({"at_ends": {**dict.fromkeys(_ENDS, 100.0), "2026-06-30": None}}, "the year to 2026-06-30 is not whole, or has no price"),
])
def test_what_cannot_be_checked_keeps_cash_for_the_whole_card(change, why):
    yields, said = _ask(**change)
    assert yields is None and why in said


def test_the_answer_does_not_hang_on_how_far_back_the_caller_reads():
    """Paid every month until 2023: those years are no part of the rhythm the bars need."""
    monthly = {day.isoformat(): 0.6 for day, _ in _every(*[30] * 24, last="2023-10-25")}
    yields = _ask({**{day: 1.0 for day in _DAYS}, **monthly})[0]
    assert yields == _ask()[0] and yields is not None


def test_the_oldest_bar_keeps_a_payment_whose_repeat_came_late():
    """10 February 2024 is 370 days before that bar's end, and its repeat went ex six days after it."""
    paid = {("2025-02-20" if day == "2025-02-10" else day): 1.0 for day in _DAYS}
    assert _ask(paid, at_ends={"2025-02-14": 100.0, "2026-09-30": 100.0})[0].by_end == {"2025-02-14": 4.0, "2026-09-30": 4.0}


def _years_later(day, years):
    return date(day.year + years, 3, 1) if (day.month, day.day) == (2, 29) else day.replace(year=day.year + years)


def test_every_bar_is_the_year_it_was_built_from():
    """400 invented payers, so the right answer is known without the rule: each line pays once a year, and its newest
    payment counts until the next one, or for a year after the last. (A replay of real payers that reused the rule to
    find the right answer missed three wrong bars.)"""
    rng, answered = random.Random(1), 0
    for _ in range(400):
        def line(first, amount, years):
            return [(_years_later(first, n) + timedelta(days=rng.randint(-8, 8)), amount + n / 10) for n in range(years)]

        def truth(end):
            total = 0.0
            for payments in lines:
                paid = [payment for payment in payments if payment[0] <= end]
                if paid and (len(payments) > len(paid) or end < _years_later(paid[-1][0], 1)):
                    total += paid[-1][1]
            return total

        a_year, today = rng.choice((1, 2, 4)), date(2026, 1, 1) + timedelta(days=rng.randrange(360))
        opening, apart = date(2021, 1, 10) + timedelta(days=rng.randrange(60)), 365 // a_year
        lines = [line(opening + timedelta(days=n * apart), 1.0, 8) for n in range(a_year)]
        # A one-off halfway between two of them, none to three years running.
        one_off = opening + timedelta(days=rng.randrange(a_year) * apart + apart // 2 + 365 * rng.randint(1, 4))
        lines.append(line(one_off, 3.0, rng.randint(0, 3)))
        paid = {day.isoformat(): amount for payments in lines for day, amount in payments if day <= today}
        ends = [today - timedelta(days=rng.randint(1, 60) + 91 * n) for n in range(8)]
        yields, _ = _ask(paid, closes={today.isoformat(): 100.0}, at_ends={end.isoformat(): 100.0 for end in ends},
                         fmp=truth(today), price=100.0)
        if yields is not None:
            answered += 1
            assert yields.by_end == {end.isoformat(): pytest.approx(truth(end), abs=0.011) for end in ends}
    assert answered > 250


# ── the whole card ───────────────────────────────────────────────────────────

#: Toronto-Dominion's payments in US dollars, as FMP's price series hold them.
_TD_PAID = dict([("2021-10-07", 0.6271), ("2022-01-07", 0.6987), ("2022-04-07", 0.7069), ("2022-07-07", 0.6859),
                 ("2022-10-06", 0.6485), ("2023-01-05", 0.7112), ("2023-04-05", 0.7134), ("2023-07-07", 0.7174),
                 ("2023-10-05", 0.6978), ("2024-01-09", 0.7649), ("2024-04-08", 0.7510), ("2024-07-10", 0.7485),
                 ("2024-10-10", 0.7440), ("2025-01-10", 0.7241), ("2025-04-10", 0.7502), ("2025-07-10", 0.7659),
                 ("2025-10-10", 0.7503), ("2026-01-09", 0.7775), ("2026-04-09", 0.7826), ("2026-07-10", 0.7925),
                 ("2026-10-09", 0.7843)])
_PER_SHARE = [5.20, 4.65, 4.09, 3.64, 3.26, 2.86, 2.59, 2.52]
_CASH = [5.23, 4.81, 4.37, 3.94, 2.77, 3.14, 2.86, 2.09]
_BUYBACK = [11.89, 11.90, 11.08, 10.97, 10.21, 9.03, 9.10, 9.77]


class _Payer(_Upstream):
    """Toronto-Dominion with a price every session (straight lines between its quarter ends) and its real payments."""

    def __init__(self, quarters=_TORONTO_DOMINION, *, paid=None, per_share=3.1368):
        super().__init__(quarters, _TORONTO_DOMINION_YEARS, 110.12, 1623.2)
        self.profile["lastDividend"] = per_share
        self.quote["previousClose"] = 109.0
        points = [("2021-01-01", 59.32), *((_traded(q[0]), q[-2]) for q in _TORONTO_DOMINION), ("2026-12-24", 110.12)]
        points = [(date.fromisoformat(day), close) for day, close in points]
        closes = {}
        for (start, a), (end, b) in zip(points, points[1:]):
            for day in _weekdays(start.isoformat(), end.isoformat()):
                closes[day] = round(a + (b - a) * (date.fromisoformat(day) - start).days / (end - start).days, 2)
        self.series = dict(zip((_FULL, _LOWERED), _legs(_TD_PAID if paid is None else paid, closes)))

    def _rows(self, endpoint, params):
        if endpoint in self.series:
            return [row for row in self.series[endpoint] if row["date"] >= params["from"]]
        return super()._rows(endpoint, params)


def _basis(response):
    return response.summary.dividend_yield_basis


@pytest.mark.asyncio
async def test_toronto_dominions_card_counts_per_share(card):  # noqa: F811
    response = await card(_Payer())
    summary, info = response.summary, response.dividend_info
    assert _yields(response, "dividend") == pytest.approx(_PER_SHARE, abs=0.011)
    assert (summary.dividend_yield, _basis(response)) == (2.85, "per_share")
    assert (info.five_year_avg_yield, info.avg_yield_window, info.status) == (pytest.approx(3.60, abs=0.011), "8Q", "Low")
    # The buybacks are cash over market cap, as they were.
    assert _yields(response, "buyback") == pytest.approx(_BUYBACK, abs=0.011)
    assert summary.total_yield == pytest.approx(summary.dividend_yield + summary.buyback_yield, abs=0.0051)
    assert info.ex_dividend_date == "2026-10-09"


@pytest.mark.asyncio
async def test_it_costs_no_request_more(card):  # noqa: F811
    """The payments and the closes are one read of each series, and nobody asks about a spin-off."""
    upstream = _Payer()
    await card(upstream)
    prices = [request for request in upstream.asked if request[0].startswith("historical-price-eod/")]
    assert sorted(prices) == [(_LOWERED, _FROM), (_FULL, _FROM)]


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs", [
    {"per_share": 3.2309},                                  # FMP says 3% more
    {"per_share": None}, {"per_share": 0},                  # FMP says nothing, or that it stopped
    {"paid": {day: amount for day, amount in _TD_PAID.items() if day != "2024-07-10"}},     # one year is not whole
    {"paid": {}},
])
async def test_what_cannot_be_checked_keeps_every_figure_on_cash(card, kwargs):  # noqa: F811
    response = await card(_Payer(**kwargs))
    assert _yields(response, "dividend") == pytest.approx(_CASH, abs=0.011)
    assert (response.summary.dividend_yield, _basis(response)) == (2.37, None)


@pytest.mark.asyncio
async def test_a_quarter_without_a_cash_flow_row_stays_unknown(card):  # noqa: F811
    upstream, real = _Payer(), _Payer._rows
    gone = "2025-07-31"
    upstream._rows = lambda endpoint, params: [
        row for row in real(upstream, endpoint, params)
        if not (endpoint == "cash-flow-statement" and row["date"] == gone)]
    response = await card(upstream)
    at = 2
    assert [point.cash_flow_reported for point in response.data_points].index(False) == at
    assert _yields(response, "dividend") == pytest.approx([*_PER_SHARE[:at], 0.0, *_PER_SHARE[at + 1:]], abs=0.011)
    assert response.dividend_info.five_year_avg_yield == pytest.approx((sum(_PER_SHARE) - _PER_SHARE[at]) / 7, abs=0.011)


@pytest.mark.asyncio
async def test_a_short_cash_history_no_longer_costs_the_verdict(card):  # noqa: F811
    """Eight reports: the oldest three bars are one quarter times four from cash, too few are left to compare with."""
    eight = _TORONTO_DOMINION[-8:]
    response = await card(_Payer(eight))
    assert _yields(response, "dividend") == pytest.approx(_PER_SHARE, abs=0.011)
    assert response.dividend_info.status == "Low"
    cash = await card(_Payer(eight, per_share=None))
    assert _basis(cash) is None and cash.dividend_info.status != "Low"


@pytest.mark.asyncio
async def test_unknown_yields_stay_unknown(card):  # noqa: F811
    """No safe rate between the statements' currency and the shares'."""
    upstream = _Payer()
    upstream.answers["key-metrics-ttm", None] = []
    response = await card(upstream)
    assert response.summary.yields_known is False
    assert (response.summary.dividend_yield, _basis(response)) == (0.0, None)
    assert not any(_yields(response, "dividend"))


@pytest.mark.asyncio
@pytest.mark.parametrize("series", [_LOWERED, _FULL])
async def test_a_card_whose_payments_could_not_be_read_is_not_kept_for_a_day(monkeypatch, service, series):  # noqa: F811
    """A bad read must not move a payer's yields to cash and back over two days. The figures are right, only counted the
    other way: nothing is degraded, and memory serves them."""
    _soc_reset()
    _run_upserts_inline(monkeypatch)
    upstream = _Payer()
    svc = service(upstream)
    svc.supabase = _FakeSupabase()
    upstream.answers[series, _FROM] = FMPUnavailableException("503")
    response = await svc.get_signal_of_confidence("X")
    assert response.degraded == [] and _basis(response) == "unread"
    assert response.summary.dividend_yield == 2.37 and _soc_written(svc) == []
    assert sos._cache["signal_of_confidence:X"][2] == sos._CACHE_TTL
    _soc_reset()
    upstream.answers.clear()
    assert _basis(await svc.get_signal_of_confidence("X")) == "per_share"
    (row,) = _soc_written(svc)
    assert row["response_json"]["summary"]["dividend_yield_basis"] == "per_share"
    assert row["response_json"]["payload_version"] == sos._PAYLOAD_VERSION
    _soc_reset()


@pytest.mark.asyncio
async def test_yesterdays_card_is_served_until_the_payments_are_read_again(monkeypatch, service):  # noqa: F811
    """The detail screen shows the stored card while a new one is built. One built without the payments must not
    replace it, and is looked past in memory."""
    _soc_reset()
    swr.reset_for_tests()
    sos._SWR.memo_clear()
    _run_upserts_inline(monkeypatch)
    monkeypatch.setattr(swr, "previous_close_cycle_start", lambda _now: datetime(2000, 1, 1, tzinfo=timezone.utc))
    upstream = _Payer()
    svc = service(upstream)
    svc.supabase = _FakeSupabase()
    good = await svc.get_signal_of_confidence("X")
    (row,) = _soc_written(svc)
    row.update(cached_at="2026-12-24T06:00:00+00:00", next_earnings_date="2099-01-01")     # 30 hours before "now"
    _soc_reset()
    cas._cache.clear()
    upstream.answers[_LOWERED, _FROM] = FMPUnavailableException("503")
    for _ in range(2):
        served = await svc.get_signal_of_confidence("X", allow_stale=True)
        assert (served.summary.dividend_yield, _basis(served)) == (good.summary.dividend_yield, "per_share") == (2.85, "per_share")
        await asyncio.gather(*swr._tasks.values())
        assert _basis(sos._cache["signal_of_confidence:X"][1]) == "unread", "built again, and only in memory"
    assert len(_soc_written(svc)) == 1
    _soc_reset()
    swr.reset_for_tests()
    sos._SWR.memo_clear()


_QUOTE = {"price": 80.0, "previousClose": 100.0}


@pytest.mark.parametrize("events, closes, ends, paid, basis", [
    (None, _FLAT, _ENDS, 4.0, "unread"),
    (_events({"2026-02-10": 1.0}), {}, _ENDS, 4.0, "unread"),
    ([], {}, _ENDS, 4.0, None),                             # read, and nothing in it
    (None, {}, _ENDS, 0.0, None), (None, {}, _ENDS, None, None),        # no payer
    (None, {}, [], 4.0, None),                              # no known yield to count
    (_events(), _FLAT, ["2026-02-30"], 4.0, None),
    (_events({"not a day": 1.0}), _FLAT, _ENDS, 4.0, None),
])
def test_only_an_unread_payer_is_unread_and_an_odd_date_never_costs_the_card(events, closes, ends, paid, basis):
    assert S._per_share_yields("X", {"lastDividend": paid}, _QUOTE, events, closes, ends) == (None, basis)


def test_todays_figure_is_over_the_quotes_price():
    ask = lambda quote: S._per_share_yields("X", {"lastDividend": 4.0, "price": 100.0}, quote, _events(), _FLAT, _ENDS)
    yields, basis = ask(_QUOTE)
    assert (yields.now, basis) == (5.0, "per_share")
    assert ask({}) == ask({"price": 80.0}) == ask({"previousClose": 100.0}) == (None, None)


@pytest.mark.parametrize("row, quote, now", [
    ({"price": 80.0, "change": -20.0}, {"price": 80.0}, 5.0),
    ({"price": 80.0, "change": -20.0}, {}, 5.0),
    ({"price": 100.0, "change": 0.0}, {"price": 100.0}, 4.0),           # Iridium: delisted, its price stands still
    ({"price": 80.0, "change": 2.0}, _QUOTE, 5.0),          # the quote's own close before goes first
    ({"price": 80.0, "change": 2.0}, {}, None),             # a split between the row and the series
    ({"price": 80.0, "change": 85.0}, {}, None),
    ({"price": 80.0}, {}, None), ({"change": -20.0}, {}, None),
])
def test_the_close_before_comes_from_the_profile_when_the_quote_hides_it(row, quote, now):
    yields, basis = S._per_share_yields("X", {"lastDividend": 4.0, **row}, quote, _events(), _FLAT, _ENDS)
    assert (yields and yields.now, basis) == (now, now and "per_share")


def test_a_payer_fmp_marks_inactive_is_counted_like_any_other():
    """FMP marked Energy Transfer inactive when it moved to the Texas exchange (October 2026); it pays on."""
    row = {"symbol": "ZZZZ", "price": 80.0, "change": -20.0, "isActivelyTrading": False, "lastDividend": 4.0}
    quote = PriceService._from_profile(row)
    assert (quote["price"], quote["previousClose"]) == (80.0, None)
    assert S._per_share_yields("ZZZZ", row, quote, _events(), _FLAT, _ENDS)[1] == "per_share"


# ── what Cay AI is told ──────────────────────────────────────────────────────

def test_cay_ai_is_told_how_the_yield_is_counted():
    soc = _half_payer()
    cash = cft._dividends_block(soc, _kf())
    assert "are cash paid in the last four reported quarters" in cash["basis"]
    assert "so dividend_yield_ttm and buyback_yield_ttm, where shown, are cash paid" in cash["reporting_cadence"]
    soc.summary.dividend_yield_basis = "per_share"
    per_share = cft._dividends_block(soc, _kf())
    assert "that dividend per share over a recent price" in per_share["basis"]
    assert "three or five" not in per_share["basis"] and "buyback_yield_ttm, where shown, is cash" in per_share["basis"]
    assert "so buyback_yield_ttm, where shown, is cash paid" in per_share["reporting_cadence"]
    assert "{" not in cash["basis"] + cash["reporting_cadence"] + per_share["basis"] + per_share["reporting_cadence"]


@pytest.mark.parametrize("basis, currency, said", [
    ("per_share", "USD", True), (None, "USD", False), ("unread", "USD", False), ("per_share", "CAD", False)])
def test_the_reports_research_agent_is_told_too(basis, currency, said):
    """It gets the quarters' cash beside the yield."""
    soc = SignalOfConfidenceResponse(symbol="X", data_points=[], summary=SignalOfConfidenceSummarySchema(
        dividend_yield=2.85, dividend_yield_basis=basis))
    note = shareholder_returns_block(soc, currency).get("yields_note", "")
    assert ("dividends per share over the share price" in note) is said


def test_a_card_from_before_the_field_is_a_cash_card():
    assert SignalOfConfidenceSummarySchema.model_validate({"dividend_yield": 2.0}).dividend_yield_basis is None
