"""An ownership percentage is a share of the company as it is today (all but the insiders' total,
which is 100% minus FMP's free float), and a stock split of the running quarter is known the day it
takes effect. Both decided by the owner, 2026-12-31.

* FMP divides a 13F holding by a share count of its own. For 11 of 84 companies that count was far
  below the company's: NuScale's institutions read 152%, so "unknown", and its largest holder 17.1%
  on 6.8% of the shares. Tesla, Scotiabank, IonQ, Archer and Devon read 20% to 39% too much.
* After a split the filed shares AND FMP's count are from before it. Sandisk's percentages need no
  repair although its count reads an eighth of today's: the old shares over today's count would be
  ten times too small.
* Only a filed price could make a look-up reach the running quarter: a director whose last filing
  was an award from before a split of last month stood with a tenth of the shares.
* In a split's first days FMP changes its prices, its history and the company's count at different
  times. No figure may be off by the split, whichever comes first.

The figures are FMP's own answers of December 31, 2026.
"""
from __future__ import annotations

import ast
import asyncio
import dataclasses
import inspect
import json
import math
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction

import pytest

from app.integrations.fmp import FMPUnavailableException
from app.services import _insider_common as common
from app.services import chat_ownership_tool as cot
from app.services import corporate_actions_service as cas
from app.services import free_float as ff
from app.services import holders_service as hs
from app.services import ownership_snapshot_service as oss
from app.services import price_service as prices
from app.services.agents import narrative_prompts as np_
from app.services.agents import ticker_report_data_collector as C
from app.services.agents.persona_config import get_persona_config
from app.services.corporate_actions_service import (
    CorporateActionsService, effective_window_for_quarter,
)
from app.services.free_float import ownership_count, ownership_scale
from app.services.holders_service import HoldersService, _institutions_of_today
from app.utils.market_hours import previous_trading_day, session_trading_date
from app.utils.period_labels import latest_filed_13f_quarter
from test_app_check_2026_12_31_ownership import (
    _Actions, _Split, _cold, _day, _filed, _AS_FILED, _IN_TODAYS_SHARES, _NUSCALE,  # noqa: F401
)
from test_app_check_fixes_2026_12_27 import _freeze
from test_chat_ownership_blocks import _serve
from test_holders_institutional_plausibility import _FMP, _FakeSupabase, _wired
from test_price_alert_splits import MEASURED
from test_report_key_management_2026_12_20 import _f, _r


@pytest.fixture(autouse=True)
def _no_split_memory(monkeypatch):
    monkeypatch.setattr(cas, "_cache", {})
    monkeypatch.setattr(cas, "_inflight", {})


NAN, INF = float("nan"), float("inf")
SMR_COMPANY = 410_568_229.0
#: symbol → (FMP's percentage, the 13F shares behind it, the company's own count, the right one)
SHORT = {
    "SMR": (152.0494, 248_953_018, SMR_COMPANY, 60.6),
    "TSLA": (51.9395, 1_681_282_650, 3_952_757_946, 42.5),
    "BNS": (61.7798, 538_643_564, 1_210_212_001, 44.5),
    "IONQ": (49.3332, 181_378_622, 462_881_896, 39.2),
    "ACHR": (49.9019, 390_083_250, 937_864_000, 41.6),
    "DVN": (107.2843, 1_005_253_971, 1_139_710_000, 88.2),
}


# ── the rule ───────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("symbol", SHORT)
def test_a_percentage_of_too_few_shares_becomes_a_share_of_the_company(symbol):
    percent, shares, company, right = SHORT[symbol]
    scale = ownership_scale(ownership_count(shares, percent), company)
    assert percent * scale == pytest.approx(shares / company * 100)
    assert round(percent * scale, 1) == right


@pytest.mark.parametrize("percent,shares,company", [
    (42.585, 917_563_463, 2_122_649_350),     # Berkshire: the whole company, not the listed class
    (124.4, 66_655_856, 53_581_878),          # Wolfspeed: a wrong total on the RIGHT count
    (70.0, 70e6, 96e6),                       # 4% off: a quarter's average is never today's count
    (50.0, 60e6, 100e6),                      # Lucid's way round: a little too low is left alone
    (60.0, 216e6, 100e6),                     # a reverse split the company's count already has
])
def test_a_percentage_that_fits_the_company_stays_as_sent(percent, shares, company):
    assert ownership_scale(ownership_count(shares, percent), company) is None


@pytest.mark.parametrize("counted,company,factor,scale", [
    (90.0, 100.0, 1.0, None), (89.9, 100.0, 1.0, 0.899),        # the limit
    (13.0, 100.0, 10.0, None),     # Sandisk: shares and count both from before a 10-for-1 split
    (4.0, 100.0, 10.0, 0.4),       # NuScale, had it split since
    (100.0, 100.0, 10.0, None),    # the split is not in the company's count yet
    (100.0, 100.0, 0.1, None),     # nor a reverse one
    (100.0, 10.0, 0.1, None),      # a reverse split known to both
    (40.0, 10.0, 0.1, 0.4),        # NuScale after a 1-for-10
])
def test_a_split_is_no_growth_of_the_company(counted, company, factor, scale):
    assert ownership_scale(counted, company, factor) == (
        None if scale is None else pytest.approx(scale))


@pytest.mark.parametrize("bad", [None, 0, -1, NAN, INF, "x", "", True, [], 10 ** 400])
def test_anything_unknown_changes_nothing(bad):
    assert ownership_count(bad, 5.0) is None and ownership_count(5.0, bad) is None
    assert ownership_scale(bad, 100.0) is None
    assert ownership_scale(10.0, bad) is None
    assert ownership_scale(10.0, 100.0, bad) is None


# ── the 13F rows ───────────────────────────────────────────────────────────────────────

def _holders(shares_of_fmp, price, *named):
    """13F rows as FMP sends them: whole shares, four decimals, sorted by percentage."""
    return [{"investorName": name, "ownership": percent, "sharesNumber": round(percent * shares_of_fmp / 100),
             "marketValue": round(percent * shares_of_fmp / 100) * price} for name, percent in named]


def _nuscale_holders():
    """NuScale's Top 10, on the 163.7M shares FMP divided by, at $7.90 on September 30."""
    return _holders(163_731_693, 7.90, ("VAN ECK", 17.1295), ("BLACKROCK", 16.9131), ("MIRAE", 14.395),
                    ("VANGUARD CAPITAL", 11.2881), ("VANGUARD PORTFOLIO", 10.5402),
                    ("MORGAN STANLEY", 8.5075), ("GEODE", 5.6314), ("STATE STREET", 5.088),
                    ("UBS", 4.828), ("MAREX", 4.7939))


def _summary(symbol="SMR", **more):
    percent, shares, _, _ = SHORT[symbol]
    return {"cik": "0000320193", "ownershipPercent": percent, "numberOf13Fshares": shares, **more}


def test_every_holder_of_nuscale_is_a_share_of_the_company():
    sent = _nuscale_holders()
    kept = json.dumps(sent)
    rows, short = _institutions_of_today(sent, _summary(), SMR_COMPANY, 1.0)
    assert short is True and json.dumps(sent) == kept, "FMP's rows are shared: never changed"
    for row in rows:
        assert row["ownership"] == pytest.approx(row["sharesNumber"] / SMR_COMPANY * 100, abs=1e-3)
    assert round(rows[0]["ownership"], 1) == 6.8


@pytest.mark.parametrize("factor,company", [(1.0, None), (1.0, 0.0), (None, SMR_COMPANY)])
def test_without_a_count_or_a_split_answer_the_rows_stay_as_sent(factor, company):
    sent = _nuscale_holders()
    rows, short = _institutions_of_today(sent, _summary(), company, factor)
    assert short is False and all(a is b for a, b in zip(rows, sent))


def _sandisk_holders():
    """Before a 10-for-1 split: FMP's count and the shares agree, but for one row."""
    rows = _holders(146_000_000, 1_739.9, ("BLACKROCK", 8.669), ("VANGUARD", 7.2), ("STATE STREET", 4.1),
                    ("FMR", 3.3), ("GEODE", 2.2))
    return [*rows, {"investorName": "MORGAN STANLEY", "ownership": 14.42, "sharesNumber": 2_649_332,
                    "marketValue": 2_649_332 * 1_739.9}]


@pytest.mark.parametrize("factor", [10.0, None])
def test_sandisk_stays_and_its_one_impossible_row_is_repaired(factor):
    sent = _sandisk_holders()
    rows, short = _institutions_of_today(
        sent, {"ownershipPercent": 75.0, "numberOf13Fshares": 109_500_000}, 1_138_300_000.0, factor)
    assert short is False and all(a is b for a, b in zip(rows[:-1], sent))
    assert rows[-1]["ownership"] == pytest.approx(2_649_332 / 146e6 * 100, rel=1e-3)
    out = _card(_NUSCALE_LIKE, rows=sent, summary={}, company=1_138_300_000.0, factor=factor)
    assert C._ownership_base(_answer(out))["largest_13f"] == ["BLACKROCK", 8.67]


def test_a_row_whose_shares_are_the_mistake_keeps_its_percentage():
    """Ten times too many shares on the right percentage: its value a share is not the others'."""
    sent = [*_sandisk_holders()[:5], {"investorName": "TYPO", "ownership": 1.0, "sharesNumber": 14_600_000,
                                      "marketValue": 1_460_000 * 1_739.9}]
    rows, _ = _institutions_of_today(sent, {}, 146e6, 1.0)
    assert rows[-1] is sent[-1]


def test_odd_rows_neither_vote_nor_break_the_list():
    odd = [None, "x", {}, {"ownership": None}, {"ownership": NAN, "sharesNumber": 5},
           {"ownership": 5.0, "sharesNumber": 0}, {"ownership": 0.0, "sharesNumber": 9e9},
           {"ownership": 0.0001, "sharesNumber": 1}, {"percentOfSharesHeld": 10.0}]
    rows, short = _institutions_of_today([*odd, *_nuscale_holders()], _summary(), SMR_COMPANY, 1.0)
    assert short is True and len(rows) == len(odd) - 2 + 10
    by_name = {r.get("investorName"): r["ownership"] for r in rows if r.get("investorName")}
    assert round(by_name["VAN ECK"], 1) == 6.8
    # A row that states no shares is on the count the others agree on.
    assert rows[6]["ownership"] == pytest.approx(10.0 * 163_731_693 / SMR_COMPANY, rel=1e-3)
    assert rows[3] == {"ownership": pytest.approx(5.0 * 0.39879, rel=1e-3), "sharesNumber": 0}
    json.dumps([r for r in rows if r.get("ownership") == r.get("ownership")], allow_nan=False)


def test_tiny_rows_do_not_vote_and_are_not_repaired():
    """FMP rounds a percentage to four decimals: 900 shares at "0.0004" say 225M, not 164M."""
    tiny = [{"investorName": f"T{i}", "ownership": 0.0004, "sharesNumber": 900, "marketValue": 7_110}
            for i in range(9)]
    rows, short = _institutions_of_today([*_nuscale_holders()[:4], *tiny], {}, SMR_COMPANY, 1.0)
    assert short is True and round(rows[0]["ownership"], 1) == 6.8
    assert rows[-1]["ownership"] == pytest.approx(0.0004 * 0.39879, rel=1e-3)


@pytest.mark.parametrize("counts", [(40e6, 90e6, 164e6, 300e6, 700e6), (SMR_COMPANY,), (164e6, SMR_COMPANY)])
def test_rows_that_agree_on_no_count_stay_as_sent(counts):
    """Also beside a total that stands on too few shares: it says nothing about rows on another count."""
    sent = [{"investorName": str(count), "ownership": 5.0, "sharesNumber": count * 0.05,
             "marketValue": count * 0.05 * 7.9} for count in counts]
    for summary in ({}, _summary()):
        rows, short = _institutions_of_today(sent, summary, SMR_COMPANY, 1.0)
        assert short is bool(summary) and all(a is b for a, b in zip(rows, sent))


@pytest.mark.parametrize("rows", [[], None, _nuscale_holders()[:1], _nuscale_holders()[:2]])
def test_with_too_few_rows_the_total_speaks_for_them(rows):
    """A small company with two filers: a total over the whole company and a largest holder over
    FMP's old count would stand on one card."""
    seen, short = _institutions_of_today(rows, _summary(), SMR_COMPANY, 1.0)
    assert short is True and [round(h["ownership"], 1) for h in seen] == [6.8, 6.7][:len(rows or [])]
    kept, short = _institutions_of_today(rows, {}, SMR_COMPANY, 1.0)
    assert short is False and kept == (rows or []), "neither count is known"


def test_a_total_on_another_count_does_not_move_the_rows():
    sent = _holders(SMR_COMPANY, 7.90, ("VAN ECK", 6.8), ("BLACKROCK", 6.7), ("MIRAE", 5.7), ("UBS", 1.9))
    rows, short = _institutions_of_today(sent, _summary(), SMR_COMPANY, 1.0)
    assert short is True and all(a is b for a, b in zip(rows, sent))


# ── in which shares a build counts ─────────────────────────────────────────────────────

END = "2026-09-30"


def _bars(end_close, *last):
    """The quarter's end and the last days, oldest close first, the newest on December 31."""
    days = [(date(2026, 12, 31) - timedelta(days=len(last) - 1 - i)).isoformat() for i in range(len(last))]
    return [{"date": END, "close": end_close}, *({"date": d, "close": c} for d, c in zip(days, last))]


def _basis(price, history, company, splits=(), now=0.0, holders=None, summary=None, **k):
    """`_share_basis` of a company FMP divides by 100M shares for."""
    rows = _holders(100e6, price, ("A", 9.0), ("B", 8.0), ("C", 7.0), ("D", 6.0)) if holders is None else holders
    return HoldersService._share_basis(rows, summary or {}, history, END, now, company, [
        {"date": d, "numerator": n, "denominator": m} for d, n, m in splits], **k)


@pytest.mark.parametrize("price,close,split,since", [
    (7.90, 7.90, (), 1.0), (71.0, 70.92, (), 1.0),       # Scotiabank: 0.11% off
    (1_739.9, 173.99, (10, 1), 10.0),                    # Sandisk
    (30.0, 20.0, (3, 2), 1.5), (2.0, 20.0, (1, 10), 0.1), (1.0, 30.0, (1, 30), pytest.approx(1 / 30)),
    (0.0512, 0.05, (), 1.0),                             # a penny stock's rounded close
])
def test_a_company_that_grew_is_counted_in_todays_shares(monkeypatch, price, close, split, since):
    """2.5 times as many shares as FMP counts, and the filers' own price agrees with the splits found."""
    _freeze(monkeypatch, "2026-12-31")
    splits = [("2026-11-20", *split)] if split else []
    company = 250e6 * (split[0] / split[1] if split else 1)
    assert _basis(price, _bars(close, close, close), company, splits) == (since, None, True)


@pytest.mark.parametrize("price,close,split", [
    (1_739.9, 173.99, ()),        # a split no look-up found
    (100.0, 100.0, (10, 1)), (106.0, 100.0, (10, 1)),   # or one that has not taken place
    (125.0, 100.0, ()),           # 5-for-4 is a ratio no look-up names
    (150.0, 100.0, ()), (200.0, 100.0, ()), (210.0, 100.0, ()), (70.0, 100.0, ()),   # no spin-off's
])
def test_a_price_no_found_split_explains_keeps_fmps_percentages(monkeypatch, price, close, split):
    _freeze(monkeypatch, "2026-12-31")
    splits = [("2026-11-20", *split)] if split else []
    since = split[0] / split[1] if split else 1.0
    assert _basis(price, _bars(close, close, close), 5e9, splits) == (None, 100e6 * since, True)


@pytest.mark.parametrize("history,holders", [
    ([], None), ([{"date": END}], None), ([{"date": END, "close": 0}], None),
    ([{"date": "2026-09-01", "close": 7.9}], None),       # halted for a month
    ([{"date": "2026-10-01", "close": 7.9}], None),       # not yet listed
    (_bars(7.9, 7.9), [{"sharesNumber": s, "ownership": s / 1e6, "marketValue": s * p}
                       for s, p in ((9e6, 1.0), (8e6, 2.0), (7e6, 4.0), (6e6, 8.0))]),
])
def test_without_a_filed_price_the_splits_found_decide(monkeypatch, history, holders):
    _freeze(monkeypatch, "2026-12-31")
    assert _basis(7.90, history, 250e6, holders=holders) == (1.0, None, True)


@pytest.mark.parametrize("company,holders", [
    (None, None), (0.0, None), (250e6, []), (250e6, _nuscale_holders()[:2]), (250e6, [None, "x", {}]),
])
def test_with_no_count_to_compare_nothing_is_decided(monkeypatch, company, holders):
    _freeze(monkeypatch, "2026-12-31")
    assert _basis(7.90, _bars(100.0, 100.0, 10.0), company, holders=holders) == (1.0, None, True)


@pytest.mark.parametrize("ratio", [10.0, 1 / 10, 2.0, 1 / 2])
@pytest.mark.parametrize("last,now", [((1.0, 1.0), 0), ((1.0, 0, 0, 0), 0), ((1.0,), 0)])
def test_a_history_still_in_the_old_shares_is_seen_by_the_step_in_it(monkeypatch, ratio, last, now):
    """The company's count reads ten times as many shares (or a tenth), FMP's history still shows the
    old closes: every percentage of the card would be ten times off for a day."""
    _freeze(monkeypatch, "2026-12-31")
    closes = [100.0 if day else 100.0 / ratio for day in last]
    basis = _basis(100.0, _bars(100.0, *closes), 100e6 * ratio, now=100.0 / ratio)
    assert basis == (None, 100e6, False), "FMP's own percentages, and not kept for a day"


@pytest.mark.parametrize("company,fall", [
    (250e6, 0.65), (240e6, 0.56), (112e6, 0.6), (250e6, 1.8), (112e6, 1.5),
    (125.9e6, 0.61), (141e6, 0.7),         # IonQ on January 8, 2025: the count alone explains it
])
def test_a_bad_day_is_no_split(monkeypatch, company, fall):
    """The price fell, and the company has more shares than FMP counts: NuScale's figures do not go
    back to three times too much for a week after a bad day."""
    _freeze(monkeypatch, "2026-12-31")
    fell = 10.0 * fall
    for last in ((10.0, fell), (10.0, 10.0), (10.0, fell, fell, fell)):
        assert _basis(10.0, _bars(10.0, *last), company, now=fell) == (1.0, None, True)


@pytest.mark.parametrize("change", [0.5, 0.29, 0.02, 2.0, 10.0])
def test_a_price_that_halved_or_doubled_overnight_waits_a_week(monkeypatch, change):
    """Whatever the count says: this company also grew, so the step does not explain it."""
    _freeze(monkeypatch, "2026-12-31")
    basis = _basis(10.0, _bars(10.0, 10.0, 10.0 * change), 1e9 * change, now=10.0 * change)
    assert basis == (None, 100e6, False)


def test_a_step_of_two_weeks_ago_is_no_split_under_way(monkeypatch):
    _freeze(monkeypatch, "2026-12-31")
    history = [{"date": END, "close": 100.0}, {"date": "2026-12-16", "close": 100.0},
               {"date": "2026-12-17", "close": 40.0}, {"date": "2026-12-31", "close": 40.0}]
    assert _basis(100.0, history, 250e6, now=40.0) == (1.0, None, True)


@pytest.mark.parametrize("day,kept", [("2026-12-30", False), ("2026-11-20", True)])
def test_a_split_the_filed_price_knows_nothing_of_is_not_kept_in_its_first_week(monkeypatch, day, kept):
    """The filers' $100 is the close of the quarter's end: nothing has split since. Two months later
    an answer that is never kept would cost twenty requests with every opening."""
    _freeze(monkeypatch, "2026-12-31")
    basis = _basis(100.0, _bars(100.0, 100.0, 100.0), 125e6, [(day, 1, 10)], now=100.0)
    assert basis == (None, 10e6, kept)


@pytest.mark.parametrize("day,kept", [("2026-12-24", True), ("2026-12-25", False), ("2026-12-31", False)])
def test_for_a_week_after_a_split_the_companys_count_can_be_the_old_one(monkeypatch, day, kept):
    """NuScale after a 1-for-10: 411M shares can be the old count or 25 times the new one."""
    _freeze(monkeypatch, "2026-12-31")
    basis = _basis(1.0, _bars(10.0, 10.0, 10.0), 250e6, [(day, 1, 10)], now=10.0)
    assert basis == ((0.1, None, True) if kept else (None, 10e6, True))


@pytest.mark.parametrize("day", ["2026-10-20", "2026-12-31"])
def test_a_count_that_never_heard_of_the_split_is_not_used(monkeypatch, day):
    """Two months later too: it says what FMP's count said before the split."""
    _freeze(monkeypatch, "2026-12-31")
    basis = _basis(100.0, _bars(10.0, 10.0, 10.0), 104e6, [(day, 10, 1)], now=10.0)
    assert basis == (None, 1e9, True)


@pytest.mark.parametrize("company", [None, 104e6])
@pytest.mark.parametrize("day,filed,kept", [
    ("2026-12-31", 100.0, True), ("2026-12-31", None, False), ("2026-12-25", None, False),
    ("2026-12-24", None, True), ("2026-12-31", 10.0, False)])
def test_a_split_of_this_week_is_kept_only_when_a_second_figure_tells_it(monkeypatch, company, day, filed, kept):
    """The evening before a split FMP can divide its older closes twice, which reads like the split
    itself: with no 13F price to compare, the CEO's $800M were stored as $8,000M for a day."""
    _freeze(monkeypatch, "2026-12-31")
    total = {"numberOf13Fshares": 70_000_000, "ownershipPercent": 70.0}
    holders = [] if filed is None else _holders(100e6, filed, ("A", 9.0), ("B", 8.0), ("C", 7.0))
    basis = _basis(None, _bars(10.0, 10.0, 10.0), company, [(day, 10, 1)], now=10.0, holders=holders, summary=total)
    assert basis == ((10.0, None, kept) if company is None else (None, 1e9, kept))


def test_two_counts_that_agree_need_no_more_questions(monkeypatch):
    """The split of this morning is in the company's count already. Only a split nobody could name
    keeps the build from being stored: its dollars can still be wrong."""
    _freeze(monkeypatch, "2026-12-31")
    history, split = _bars(10.0, 10.0, 10.0), [("2026-12-31", 10, 1)]
    assert _basis(100.0, history, 0.95e9, split, now=10.0) == (10.0, None, True)
    assert _basis(100.0, history, 0.95e9, split, now=10.0, one_kind_of_share=False) == (10.0, None, False)


def test_a_split_before_the_filing_day_is_in_the_filed_shares_already(monkeypatch):
    _freeze(monkeypatch, "2026-12-31")
    for day in ("2026-08-03", END):
        assert _basis(7.9, _bars(7.9, 7.9, 7.9), 250e6, [(day, 10, 1)]) == (1.0, None, True)


def test_the_filers_total_says_which_count_fmp_used_when_no_holder_is_listed(monkeypatch):
    """And it goes before the listed holders' percentages, which are rounded."""
    _freeze(monkeypatch, "2026-12-31")
    total = {"numberOf13Fshares": 70_000_000, "ownershipPercent": 70.0}
    for holders in ([], _holders(103e6, 100.0, ("A", 9.0), ("B", 8.0), ("C", 7.0))):
        assert _basis(100.0, _bars(100.0, 100.0, 10.0), 1e9, holders=holders, summary=total) == (
            None, pytest.approx(100e6), False)


# ── the history in the shares of the live price ────────────────────────────────────────

_THU = date(2026, 12, 31)


def _history(*closes, **more):
    """Newest first, as FMP sends it; the last close is December 30's."""
    days = ["2026-12-30", "2026-12-29", "2026-12-28", "2026-12-24", "2026-12-23", "2026-12-22", "2026-12-21"]
    return [{"date": d, "close": c, **more} for d, c in zip(days, reversed(closes))]


@pytest.mark.parametrize("ratio", [10.0, 20.0, 1.5, 2.0, 1 / 10, 1 / 80])
def test_on_the_day_of_a_split_the_history_is_restated(ratio):
    rows = _history(90.0, 95.0, 100.0)
    kept = json.dumps(rows)
    out, current = hs.history_in_todays_shares(
        rows, {"price": 100 / ratio * 1.04, "previousClose": round(100 / ratio, 4)}, _THU)
    assert current is True and json.dumps(rows) == kept, "FMP's rows are shared: never changed"
    assert [(r["date"], round(r["close"] * ratio, 6)) for r in out[1:]] == [
        ("2026-12-30", 100.0), ("2026-12-29", 95.0), ("2026-12-28", 90.0)]
    live = 100 / ratio * 1.04
    assert out[0] == {"date": "2026-12-31", "close": live, "traded": live}, "the running session"


def test_a_bar_of_the_running_session_stays_and_every_close_is_restated():
    rows = [{"date": "2026-12-31", "close": 10.2}, *_history(95.0, 100.0, adjClose=50.0, volume=7)]
    out, _ = hs.history_in_todays_shares(rows, {"price": 10.3, "previousClose": 10.0}, _THU)
    assert out[0] == {"date": "2026-12-31", "close": 10.2, "traded": 10.3} and "traded" not in rows[0]
    assert out[1] == {"date": "2026-12-30", "close": 10.0, "adjClose": 5.0, "volume": 7}


@pytest.mark.parametrize("before,last,ratio", [
    (99.0, 101.0, 10.0), (2.0, 2.1, 1 / 20), (2.1, 2.0, 1 / 20), (101.0, 89.8, 9.0),
])
def test_before_the_open_the_quote_measures_from_the_day_before(before, last, ratio):
    """And the last session's own move is no part of the split: with 5% it named a 1-for-19."""
    out, current = hs.history_in_todays_shares(
        _history(before, last), {"price": last / ratio, "previousClose": before / ratio}, _THU)
    assert current is True
    assert [r["close"] for r in out] == pytest.approx([last / ratio, last / ratio, before / ratio])


@pytest.mark.parametrize("before,last,now", [
    (95.0, 100.0, 95.0), (105.0, 100.0, 105.0), (100.0, 95.0, 95.0),
    (95.0, 100.0, 105.2),                  # up 5% on both days: a 19-for-1, almost
])
@pytest.mark.parametrize("ratio", [20.0, 1 / 20, 10.0])
def test_in_the_session_the_last_close_names_the_split(before, last, now, ratio):
    """Whatever moved before and since, by whatever other ratio that would fit."""
    out, current = hs.history_in_todays_shares(
        _history(before, last), {"price": now / ratio, "previousClose": last / ratio}, _THU)
    assert current is True
    assert [r["close"] for r in out] == pytest.approx([now / ratio, last / ratio, before / ratio])


@pytest.mark.parametrize("ratio", [10.0, 1 / 10])
def test_a_history_divided_the_evening_before_comes_back_to_the_quotes_shares(ratio):
    """The last session's bar as well: left alone, the chart ended with a tenfold jump."""
    rows = [{"date": "2026-12-31", "close": 98.0 / ratio}, *_history(99.0 / ratio, 100.0 / ratio)]
    out, current = hs.history_in_todays_shares(rows, {"price": 98.0, "previousClose": 100.0}, _THU)
    assert current is True and [r["close"] for r in out] == pytest.approx([98.0, 100.0, 99.0])


@pytest.mark.parametrize("quote", [
    {"price": 55.0, "previousClose": 99.0}, {"price": 160.0, "previousClose": 86.0},   # real moves
    {"price": 10.0, "previousClose": 80.5},            # four days old: near one of the last five
    {"price": 10.0}, {"price": 10.0, "previousClose": None}, {"price": None, "previousClose": 10.0},
    {"price": 0, "previousClose": 10.0}, {"price": 10.0, "previousClose": 0}, {}, None, "x",
    {"price": NAN, "previousClose": 10.0}, {"price": 10.0, "previousClose": -10.0},
])
def test_without_a_split_the_history_is_the_same_object(quote):
    rows = _history(80.0, 90.0, 95.0, 98.0, 100.0)
    out, current = hs.history_in_todays_shares(rows, quote, _THU)
    assert out is rows and current is True


@pytest.mark.parametrize("rows", [[], [{}], [{"date": None, "close": 1.0}], [{"date": "2026-12-31", "close": 9.0}]])
def test_a_history_with_no_earlier_close_is_left_alone(rows):
    assert hs.history_in_todays_shares(rows, {"price": 10.0, "previousClose": 10.0}, _THU) == (rows, True)


@pytest.mark.parametrize("previous,price,rows", [
    (80.0, 80.0, _history(95.0, 100.0)),               # 5-for-4 is a ratio nobody names
    (80.0, 81.0, _history(83.0, 87.0, 95.0, 100.0)),   # also after a good week: 83 is not 80
    (80.0, 50.0, _history(120.0, 100.0)),              # the two closes name a split each, not the same
    (25_000.0, 25_000.0, _history(95.0, 100.0)),       # nor is 1-for-250
    (10.0, 10.0, _history(95.0, 100.0)[1:]),           # the close it is measured from is missing
])
def test_other_shares_by_no_split_that_can_be_named(caplog, previous, price, rows):
    with caplog.at_level("WARNING"):
        out, current = hs.history_in_todays_shares(rows, {"price": price, "previousClose": previous}, _THU)
    assert out is rows and current is False and "no split that can be named" in caplog.text


# ── the card ───────────────────────────────────────────────────────────────────────────

_NUSCALE_LIKE = {"freeFloat": 95.0, "outstandingShares": 1e9}


def _card(row, rows, summary, company, factor=1.0, prior=None, insiders=()):
    return HoldersService._build_shareholder_breakdown(
        object.__new__(HoldersService), profile=row, inst_holders=rows, top_insiders=list(insiders),
        current_price=2.85, inst_summary=summary, prior_summary=prior, ticker="T",
        company_shares=company, split_factor=factor)


def _answer(breakdown):
    return type("H", (), {"shareholder_breakdown": breakdown})()


@pytest.mark.parametrize("symbol", [s for s in SHORT if s != "SMR"])
def test_the_institutions_total_is_a_share_of_the_company(symbol):
    _, shares, company, right = SHORT[symbol]
    out = _card({"freeFloat": 95.0, "outstandingShares": company}, [], _summary(symbol), company)
    assert (out.institutions_percent, out.institutions_unknown) == (right, False)
    assert out.institutions_source == "recomputed" and out.insiders_percent == 5.0
    assert out.public_other_percent == pytest.approx(95.0 - right, abs=0.1)


def test_neither_fmps_percentage_nor_last_quarters_comes_back():
    """Without the filers' share count nothing but the list itself is left: a lower bound."""
    summary = {"ownershipPercent": 99.0, "lastOwnershipPercent": 61.4}
    out = _card(_NUSCALE_LIKE, _nuscale_holders()[3:], summary, SMR_COMPANY, prior={"ownershipPercent": 63.9})
    assert out.institutions_source == "top_holders_sum"
    assert out.institutions_percent == pytest.approx(
        sum(h["sharesNumber"] for h in _nuscale_holders()[3:]) / SMR_COMPANY * 100, abs=0.06)


def test_a_company_that_split_and_grew_is_counted_in_one_kind_of_share():
    """NuScale, had it also split 10-for-1 since September."""
    after = SMR_COMPANY * 10
    out = _card({**_NUSCALE, "outstandingShares": 1_339_102_430}, _nuscale_holders(), _summary(), after, 10.0)
    assert out.institutions_percent == 60.6
    assert [round(i.percent_ownership, 1) for i in out.top_10_owners.institutions[:2]] == [6.8, 6.7]


def test_a_wrong_total_on_the_right_count_keeps_its_old_way_out():
    out = _card({"freeFloat": 66.35, "outstandingShares": 53_581_878}, [],
                {"ownershipPercent": 124.4, "numberOf13Fshares": 66_655_856, "lastOwnershipPercent": 61.4},
                53_581_878)
    assert (out.institutions_percent, out.institutions_source) == (61.4, "last_quarter")


def test_a_split_nobody_can_rule_out_is_said_in_the_log(caplog):
    with caplog.at_level("WARNING"):
        out = _card(_NUSCALE_LIKE, _nuscale_holders(), _summary("TSLA"), 3_952_757_946.0, None)
    assert out.institutions_percent == 51.9 and out.institutions_source == "summary"
    assert "[holders-inst-count] T:" in caplog.text
    caplog.clear()
    with caplog.at_level("WARNING"):
        _card(_NUSCALE_LIKE, [], {"ownershipPercent": 60.0, "numberOf13Fshares": 6e8}, 1e9, None)
    assert "[holders-inst-count]" not in caplog.text, "a count that fits needs no word"


# ── NuScale from the filings to every place that prints it ─────────────────────────────

class _NuScale(_FMP):
    """FMP's answers for NuScale on December 31, 2026."""

    price, held = 2.85, None

    def __init__(self, summary=None, prior=None):
        super().__init__(summary or _summary(lastOwnershipPercent=137.4381), prior)
        self.end = effective_window_for_quarter(*latest_filed_13f_quarter())[1]

    async def get_shares_float(self, t): return dict(_NUSCALE)
    async def get_institutional_holder(self, t, limit=20): return self.held or _nuscale_holders()

    async def get_stock_price_quote(self, t):
        return {"price": self.price, "marketCap": self.price * SMR_COMPANY}

    async def get_historical_prices(self, t, from_date=None, to_date=None):
        return [{"date": _day(), "close": 2.85}, {"date": _day(1), "close": 2.9}, {"date": self.end, "close": 7.90}]

    async def get_insider_trades_since(self, since, **k):
        return [_filed("Scott Clayton", _day(9), 132_843, 2.9, "Chief Commercial Officer")]


def _built(fmp, running=()):
    svc = _wired(fmp)
    svc.corporate_actions = _Actions([], running=running)
    out, degraded = asyncio.run(svc._build_holders("SMR"))
    json.dumps(out.model_dump(), allow_nan=False)
    return out, degraded


def test_nuscale_on_the_holders_tab():
    fmp = _NuScale(prior={"ownershipPercent": 63.9})
    out, degraded = _built(fmp)
    card = out.shareholder_breakdown
    assert (card.institutions_percent, card.institutions_unknown, card.institutions_source) == (
        60.6, False, "recomputed")
    assert (card.insiders_unknown, card.insiders_percent) == (True, 0.0), "2.8% of the old count"
    assert card.public_other_percent == pytest.approx(39.4), "App Store's 1.05 draws all three"
    top = card.top_10_owners
    assert [(i.name, round(i.percent_ownership, 1)) for i in top.institutions[:3]] == [
        ("VAN ECK", 6.8), ("BLACKROCK", 6.7), ("MIRAE", 5.7)]
    assert sum(i.percent_ownership for i in top.institutions) < card.institutions_percent
    assert [round(i.percent_ownership, 4) for i in top.insiders] == [0.0324], "it read 0.0992"
    assert [h.percent_ownership for h in card.top_holders[:2]] == [6.83, 6.74]
    # The eight quarters' chart reads the quarter before once; the total does not ask again.
    y, q = latest_filed_13f_quarter()
    assert fmp.prior_calls.count((y, q - 1) if q > 1 else (y - 1, 4)) == 1 and degraded == []


@pytest.mark.parametrize("again,institutions,degraded", [
    (FMPUnavailableException("503"), 63.9, ["Quote"]),        # an outage: served, not kept
    ({"price": 2.85, "marketCap": 2.85 * SMR_COMPANY}, 60.6, []),
    ({}, 63.9, []),                                           # FMP has no price for it at all
])
def test_a_failed_price_read_is_not_kept_for_a_day(monkeypatch, again, institutions, degraded):
    """`get_quote` answers {} for a failed read too. Without the price nobody knows the company's own
    count, and Van Eck's 17.1% stood for 24 hours."""
    class Blip:
        async def get_quote(self, t): return {}

        async def get_quote_strict(self, t):
            if isinstance(again, Exception):
                raise again
            return again

    monkeypatch.setattr(hs, "price_source", lambda owner: Blip())
    out, seen = _built(_NuScale(prior={"ownershipPercent": 63.9}))
    assert (out.shareholder_breakdown.institutions_percent, seen) == (institutions, degraded)


def test_nuscale_on_the_overview_in_the_report_and_in_the_chat(monkeypatch):
    out, _ = _built(_NuScale())
    item = object.__new__(oss.OwnershipSnapshotService)._compute_from_holders(out)
    shown = {m.name: m.value for m in item.metrics}
    assert shown["Institutional Ownership"] == "60.6%" and shown["Insider Ownership"] == "—"
    assert C._ownership_base(out) == {"outside_float_pct": None, "largest_13f": ["VAN ECK", 6.83]}

    async def nothing(sym): return None

    monkeypatch.setattr(cot, "_load_short_interest", nothing)
    monkeypatch.setattr(cot, "_issuer_profile_flags", nothing)
    _serve(monkeypatch, out)
    said = asyncio.run(cot.fetch_ownership("SMR"))["institutions"]
    assert said["institutions_percent"] == 60.6
    assert "divided by the company's share count" in said["institutions_basis"]
    assert said["largest_institutions"][0].startswith("VAN ECK: 6.83% of shares")
    assert "insiders_percent" not in said and "public_and_other_percent" not in said


class _OldFloat(_NuScale):
    """A float row that counts fewer shares than the company has, as FMP sent it on December 31."""

    def __init__(self, free, listed, price, company, percent):
        self.price, self.company = price, company
        self.row = {"freeFloat": free / listed * 100, "floatShares": free, "outstandingShares": listed,
                    "date": "2026-12-30 02:00:00"}
        super().__init__({"cik": "0000320193", "ownershipPercent": percent,
                          "numberOf13Fshares": percent / 100 * self.fmp_count})

    async def get_institutional_holder(self, t, limit=20): return []
    async def get_shares_float(self, t): return dict(self.row)
    async def get_stock_price_quote(self, t): return {"price": self.price, "marketCap": self.price * self.company}

    async def get_historical_prices(self, t, from_date=None, to_date=None):
        return [{"date": day, "close": self.price} for day in (_day(), _day(1), self.end)]


class _Asts(_OldFloat):      # 300M of AST SpaceMobile's 424M shares, in both of FMP's counts
    fmp_count = 300_100_000

    def __init__(self): super().__init__(266_491_707, 299_789_000, 24.13, 424_112_803, 60.06)


class _Brcc(_OldFloat):      # Black Rifle Coffee: a third of its 31.8M
    fmp_count = 11_831_000

    def __init__(self): super().__init__(7_307_820, 11_700_400, 10.43, 31_755_420, 54.5)


@pytest.mark.parametrize("company,institutions,free", [(_Asts, 42.5, 88.89), (_Brcc, 20.3, None)])
def test_insiders_of_an_older_company_do_not_stand_beside_todays_institutions(
        monkeypatch, company, institutions, free):
    """11.1% of 300M shares, 42.5% of 424M and "46.4% public" described two companies."""
    out, degraded = _built(company())
    card = out.shareholder_breakdown
    assert (card.institutions_percent, card.institutions_source) == (institutions, "recomputed")
    assert (card.insiders_unknown, card.insiders_percent) == (True, 0.0) and degraded == []
    assert card.public_other_percent == pytest.approx(100 - institutions, abs=0.06)
    shown = {m.name: m.value for m in
             object.__new__(oss.OwnershipSnapshotService)._compute_from_holders(out).metrics}
    assert shown["Insider Ownership"] == "—" and shown["Institutional Ownership"] == f"{institutions}%"

    async def nothing(sym): return None

    monkeypatch.setattr(cot, "_load_short_interest", nothing)
    monkeypatch.setattr(cot, "_issuer_profile_flags", nothing)
    _serve(monkeypatch, out)
    said = asyncio.run(cot.fetch_ownership("SMR"))
    assert said["institutions"]["institutions_percent"] == institutions
    assert not {"insiders_percent", "public_and_other_percent"} & set(said["institutions"])
    # The float itself is stated while it may be right: under two thirds of the company it is not.
    assert said["float"].get("free_float_percent") == (free and pytest.approx(free, abs=0.01))
    assert "100 minus" not in json.dumps(said), "11.1% by way of the float"


@pytest.mark.parametrize("symbol,free", [("TSLA", 71.5), ("BNS", 99.9)])
def test_a_float_row_of_the_whole_company_keeps_its_insiders(symbol, free):
    _, _, company, right = SHORT[symbol]
    out = _card({"freeFloat": free, "outstandingShares": company * 0.95}, [], _summary(symbol), company)
    assert (out.insiders_unknown, out.insiders_percent) == (False, pytest.approx(100 - free))
    assert out.public_other_percent == pytest.approx(free - right, abs=0.11)


def test_a_newer_float_row_answers_for_the_insiders_again(monkeypatch):
    """Another screen has read a row of today's company since the build refused the old one."""
    out, _ = _built(_Asts())
    ff.newest_float_row("SMR", {"freeFloat": 92.0, "floatShares": 390e6, "outstandingShares": 424e6,
                                "date": "2026-12-31 02:00:00"})
    seen = cot._with_newest_float("SMR", out, None)
    said = cot._institutions_block(seen, [])
    assert said["insiders_percent"] == 8.0 and said["public_and_other_percent"] == pytest.approx(49.5)
    assert "100 minus" in cot._float_block(seen)["basis"]
    assert out.shareholder_breakdown.insiders_unknown is True, "the stored answer is not changed"


@pytest.mark.parametrize("company,counted,free", [
    (_Asts, 299_800_000, 88.89),      # the next day's row: 11,000 shares more
    (_Asts, 345_000_000, 88.89),      # new shares, still a fifth short of the company
    (_Brcc, 11_710_400, None),
    (_NuScale, 134_010_243, None),
    (_NuScale, 300_000_000, 88.89),   # no longer far fewer: stated, as on the Overview
])
def test_a_newer_float_row_as_short_as_the_refused_one_changes_nothing(company, counted, free):
    """Cay AI said "insiders 11.11%, public 46.39%" the next morning, beside a "—" in the app."""
    out, _ = _built(company())
    ff.newest_float_row("SMR", {"freeFloat": 88.89, "floatShares": counted * 0.8889,
                                "outstandingShares": counted, "date": "2026-12-31 02:00:00"})
    seen = cot._with_newest_float("SMR", out, None)
    assert not {"insiders_percent", "public_and_other_percent"} & set(cot._institutions_block(seen, []))
    assert (seen.shareholder_breakdown.insiders_unknown, seen.ownership_detail.free_float_percent) == (
        True, free)


@pytest.mark.parametrize("found", [True, False])
def test_sandisk_stays_as_fmp_sent_it(monkeypatch, caplog, found):
    """Its 10-for-1 split through the whole build. Not found by any look-up, the filers' price of the
    13F quarter's last session still tells that the shares are not today's, and the log says so."""
    class _Sandisk(_NuScale):
        price = 230.0
        held = _sandisk_holders()

        async def get_stock_price_quote(self, t): return {"price": 230.0, "marketCap": 230.0 * 1_138_300_000}

        async def get_historical_prices(self, t, from_date=None, to_date=None):
            return [{"date": _day(), "close": 230.0}, {"date": self.end, "close": 173.99}]

    split = {"symbol": "SMR", "date": _day(30), "numerator": 10, "denominator": 1}
    with caplog.at_level("WARNING"):
        out, _ = _built(_Sandisk({"ownershipPercent": 75.0, "numberOf13Fshares": 109_500_000}),
                        [split] if found else [])
    assert ("[holders-inst-count]" in caplog.text) is not found
    card = out.shareholder_breakdown
    assert (card.institutions_percent, card.institutions_source) == (75.0, "summary")
    assert {i.name: round(i.percent_ownership, 1) for i in card.top_10_owners.institutions} == {
        "BLACKROCK": 8.7, "VANGUARD": 7.2, "STATE STREET": 4.1, "FMR": 3.3, "GEODE": 2.2,
        "MORGAN STANLEY": 1.8}


# ── the days around a split, through the whole build ───────────────────────────────────

class _Around(_FMP):
    """Institutions hold 70% and the founder 8% of 100M shares on the 13F day, at $100. Then the
    company grows by ``grown`` and splits by ``ratio``, ``days`` sessions ago. The live price and its
    previous close are in the new shares, as FMP's are; ``late`` says what is not yet: the price
    "history", the company's "count". Without ``bell`` the session has not begun: the quote tells the
    last one, and no price series has a bar of today."""

    def __init__(self, ratio, late=(), grown=1.0, move=1.0, days=0, previous=True, bell=True):
        self.session = session_trading_date()
        self.first = self.session
        for _ in range(days):
            self.first = previous_trading_day(self.first)
        super().__init__({"cik": "0000320193", "ownershipPercent": 70.0, "numberOf13Fshares": 70_000_000})
        self.ratio, self.late, self.now = ratio, late, 100.0 / ratio * move
        self.count = 100e6 * grown * (1.0 if "count" in late else ratio)
        self.before = self.now if days else 100.0 / ratio
        self.quote = {"price": self.now, "marketCap": self.now * self.count,
                      **({"previousClose": self.before} if previous else {})}
        days_back, day = [], self.session
        for _ in range(9):
            days_back.append(day)
            day = previous_trading_day(day)
        self.end = effective_window_for_quarter(*latest_filed_13f_quarter())[1]
        started = _quarter_start()
        self.traded = {str(d): self.now if d >= self.first else 100.0
                       for d in (*days_back[not bell:], started, date.fromisoformat(self.end))}
        self.trades = [_filed("Founder Pat", (self.first - timedelta(days=30)).isoformat(), 8_000_000, 0.0,
                              "Chief Executive Officer", "A-Award")]

    async def get_shares_float(self, t): return {"freeFloat": 90.0, "outstandingShares": 1e8}
    async def get_stock_price_quote(self, t): return dict(self.quote)

    async def get_institutional_holder(self, t, limit=20):
        return _holders(100e6, 100.0, ("A", 9.0), ("B", 8.0), ("C", 7.0), ("D", 6.0))

    async def get_historical_prices(self, t, from_date=None, to_date=None):
        by = 1.0 if "history" in self.late else self.ratio
        return [{"date": d, "close": p if d >= str(self.first) else p / by}
                for d, p in sorted(self.traded.items(), reverse=True)]

    async def get_historical_prices_non_split_adjusted(self, t, since=None, until=None):
        return [{"symbol": t, "date": d, "adjClose": p} for d, p in self.traded.items()]

    async def get_insider_trades_since(self, since, **k): return self.trades


def _split_row(day, ratio):
    return {"date": str(day), "numerator": max(ratio, 1.0), "denominator": max(1 / ratio, 1.0)}


def _quarter_start():
    """A session just before the running quarter, so that the daily look has one to compare."""
    ended = effective_window_for_quarter(*cas.recent_quarters(1)[0])[1]
    return previous_trading_day(date.fromisoformat(ended))


class _DailyLook(_Actions):
    """The finished quarters' look-ups, and the running quarter through the real look."""

    async def get_running_split_rows(self, symbol, history, **options):
        return await CorporateActionsService().get_running_split_rows(symbol, history, **options)


def _around(monkeypatch, *a, **k):
    """`_seen` of an `_Around` company."""
    return _seen(monkeypatch, _Around(*a, **k))


def _seen(monkeypatch, fmp):
    """(institutions %, their largest %, the founder's %, his $M, what degraded, the answer)"""
    monkeypatch.setattr(cas, "get_fmp_client", lambda: fmp)
    cas._cache.clear()
    svc = _wired(fmp)
    # In the first days of a quarter a split of last week lies in a finished one.
    svc.corporate_actions = _DailyLook([] if "history" in fmp.late or fmp.first == fmp.session else [
        _split_row(fmp.first, fmp.ratio)])
    out, degraded = asyncio.run(svc._build_holders("ACME"))
    card = out.shareholder_breakdown
    pat = next(i for i in card.top_10_owners.insiders if i.name == "Pat Founder")
    return (card.institutions_percent, card.top_10_owners.institutions[0].percent_ownership,
            pat.percent_ownership, pat.value_in_millions, degraded, out)


LATE = [(), ("history",), ("count",), ("history", "count")]
#: Tesla after its growth, Scotiabank's, NuScale's.
GROWN = [1.0, 1.22, 1.39, 2.5]


@pytest.mark.parametrize("grown", GROWN)
@pytest.mark.parametrize("late", LATE)
@pytest.mark.parametrize("ratio,move", [(10.0, 1.0), (3.0, 1.126), (1.5, 0.93), (2.0, 1.0), (0.1, 0.8), (0.05, 1.3)])
def test_on_a_splits_first_day_no_figure_is_off_by_the_split(monkeypatch, ratio, move, late, grown):
    """Whatever FMP has not changed yet. A company that also grew reads as FMP counts it for a week:
    the split and the growth cannot be told apart before."""
    inst, largest, pat, dollars, degraded, _ = _around(monkeypatch, ratio, late, grown, move)
    assert dollars == pytest.approx(800.0 * move, abs=0.1) and degraded == []
    assert (inst, largest) == (70.0, 9.0)
    # A tenth: 1.39 times the old count is by chance almost the new count of a 3-for-2.
    assert pat == pytest.approx(8.0, rel=0.1 if grown > 1 else 1e-9)


@pytest.mark.parametrize("late", LATE)
@pytest.mark.parametrize("ratio", [10.0, 3.0, 1.5, 0.1, 0.05])
def test_before_the_first_bell_of_a_split_too(monkeypatch, ratio, late):
    """The quote still tells the last session, in the new shares. With the history divided as well
    no day stands out: the founder's $800M read $80M, or $8,000M, until the next day."""
    inst, largest, pat, dollars, degraded, _ = _around(monkeypatch, ratio, late, bell=False)
    assert (inst, largest, pat, dollars, degraded) == (70.0, 9.0, pytest.approx(8.0), 800.0, [])


def _with_the_real_looks_of(monkeypatch, fmp):
    people, inst, _, degraded, _ = _with_the_real_looks(monkeypatch, fmp)
    return inst, people["Pat"][0], degraded


class _EveningBefore(_Around):
    """A split of ``coming`` begins tomorrow. FMP has divided its whole price history already; the
    quote and everything else are still in the old shares."""

    def __init__(self, coming, filers=4, twice=False):
        super().__init__(1.0)
        self.coming, self.filers, self.twice = coming, filers, twice

    async def get_institutional_holder(self, t, limit=20):
        return (await super().get_institutional_holder(t))[:self.filers]

    async def get_historical_prices(self, t, from_date=None, to_date=None):
        rows = await super().get_historical_prices(t, from_date, to_date)
        return [{**r, "close": r["close"] / self.coming} for r in rows]

    async def get_historical_prices_non_split_adjusted(self, t, since=None, until=None):
        rows = await super().get_historical_prices_non_split_adjusted(t)
        return [{**r, "adjClose": r["adjClose"] * (
            self.coming if self.twice and r["date"] < str(self.session) else 1.0)} for r in rows]


@pytest.mark.parametrize("coming", [10.0, 1.5, 0.1, 0.025])
def test_the_evening_before_a_split_nothing_has_changed(monkeypatch, coming):
    """The chart ended with a tenfold jump, and the jump read as a split of its own."""
    inst, largest, pat, dollars, degraded, out = _seen(monkeypatch, _EveningBefore(coming))
    assert (inst, largest, pat, dollars, degraded) == (70.0, 9.0, 8.0, 800.0, [])
    assert {round(bar.price, 2) for bar in out.insider_data.daily_prices} == {100.0}


@pytest.mark.parametrize("filers", [0, 2, 4])
@pytest.mark.parametrize("coming", [10.0, 2.0, 0.1])
def test_the_evening_before_with_the_closes_divided_twice_is_not_kept(monkeypatch, coming, filers):
    """The split reads like one of today. The percentages are right, the founder's dollars are not."""
    fmp = _EveningBefore(coming, filers, twice=True)
    inst, pat, degraded = _with_the_real_looks_of(monkeypatch, fmp)
    assert (inst, pat, degraded) == (70.0, 8.0, ["Insider share basis"])


@pytest.mark.parametrize("late", LATE)
@pytest.mark.parametrize("ratio", [10.0, 1.5, 0.1])
def test_a_trade_without_a_price_from_before_the_split_has_none(monkeypatch, ratio, late):
    """Its shares are the old ones and its day's close is in the new ones: a sale of $50M read $5M,
    or $500M, and so did the year's total."""
    fmp = _Around(ratio, late)
    day = previous_trading_day(previous_trading_day(fmp.first)).isoformat()
    fmp.trades.append({**_filed("Seller Sue", day, 300_000, 0.0, "Chief Financial Officer"),
                       "securitiesTransacted": 500_000})
    out = _seen(monkeypatch, fmp)[-1]
    (sale,) = [a for a in out.recent_activities.insider_activities.activities if a.name == "Sue Seller"]
    assert (sale.price_at_transaction, sale.price_estimated) == (0.0, None)
    # Without a split that day's close stands in, and says so.
    fmp = _Around(1.0)
    fmp.trades.append({**_filed("Seller Sue", day, 300_000, 0.0, "Chief Financial Officer"),
                       "securitiesTransacted": 500_000})
    out = _seen(monkeypatch, fmp)[-1]
    (sale,) = [a for a in out.recent_activities.insider_activities.activities if a.name == "Sue Seller"]
    assert (sale.price_at_transaction, sale.price_estimated) == (100.0, True)


@pytest.mark.parametrize("days", [0, 3, 6])
@pytest.mark.parametrize("grown,move", [(1.259, 0.61), (1.22, 0.7), (1.39, 0.68), (2.5, 0.6)])
def test_a_bad_day_of_a_company_that_grew_is_no_split(monkeypatch, grown, move, days):
    """IonQ fell 39% in one day and has 1.26 times the shares FMP counts: the fall "explains" the
    count, and its holders read a quarter too much for a week."""
    inst, largest, pat, _, degraded, _ = _around(monkeypatch, 1.0, (), grown, move, days)
    assert inst == pytest.approx(70 / grown, abs=0.06) and largest == pytest.approx(9 / grown, abs=1e-4)
    assert pat == pytest.approx(8 / grown, abs=1e-4) and degraded == []


@pytest.mark.parametrize("grown", GROWN)
@pytest.mark.parametrize("ratio", [10.0, 1.5, 0.1])
def test_two_weeks_after_a_split_the_growth_counts_again(monkeypatch, ratio, grown):
    inst, largest, pat, dollars, degraded, out = _around(monkeypatch, ratio, (), grown, days=8)
    assert inst == pytest.approx(70 / grown, abs=0.06) and largest == pytest.approx(9 / grown, abs=1e-4)
    assert pat == pytest.approx(8 / grown, abs=1e-4) and dollars == 800.0 and degraded == []
    assert out.ownership_detail.percent_base == pytest.approx(100e6 * grown * ratio)


@pytest.mark.parametrize("late", [("history",), ("history", "count")])
@pytest.mark.parametrize("ratio,previous", [(10.0, False), (0.1, False), (1.25, True), (1 / 250, True)])
def test_a_split_nobody_can_name_yet_is_shown_but_not_kept(monkeypatch, ratio, previous, late):
    """Without the quote's previous close, or at 5-for-4: the percentages are right, the founder's
    dollars are not, so the next opening asks again."""
    inst, largest, pat, _, degraded, _ = _around(monkeypatch, ratio, late, previous=previous)
    assert (inst, largest, pat) == (70.0, 9.0, 8.0)
    if previous or "count" not in late:
        assert degraded == ["Insider share basis"]


@pytest.mark.parametrize("grown", GROWN)
@pytest.mark.parametrize("ratio,move", [(10.0, 1.0), (10.0, 1.5), (3.0, 0.65), (0.1, 0.6), (0.05, 1.4), (2.0, 0.9)])
def test_the_next_morning_a_late_history_still_shows_the_step(monkeypatch, ratio, move, grown):
    """The quote measures from the first day's close by then. FMP was never seen to be this late;
    if it ever is, no percentage is ten times off and the next opening asks again."""
    inst, largest, pat, _, degraded, _ = _around(monkeypatch, ratio, ("history",), grown, move, days=1)
    assert (inst, largest, pat) == (70.0, 9.0, 8.0) and degraded == ["Insider share basis"]


class _Unusual(_Around):
    """`_Around` with Ann, who filed after the split, and Sue, who sold at the market price before
    it. Pat's shares are the old ones, Ann's the new ones; each held 8% on the 13F day. ``filers``
    of the 13F holders are listed. ``twice``: FMP has divided the closes older than the last one
    before the split a second time (ZYN, WFF)."""

    def __init__(self, ratio, days=8, company=None, adr=False, filers=4, twice=False, **k):
        super().__init__(ratio, days=days, **k)
        self.filers, self.twice = filers, twice
        if company:
            self.quote["marketCap"] = self.now * company
        if adr:
            self.quote["isAdr"] = True
        before = (self.first - timedelta(days=30)).isoformat()
        self.trades += [
            _filed("Officer Ann", str(self.session), 8_000_000 * ratio, 0.0, "President", "A-Award"),
            _filed("Seller Sue", before, 1_000_000, 100.0, "Chief Financial Officer")]
        for day in (before, *(str(self.first - timedelta(days=n)) for n in range(45, 800, 25))):
            self.traded.setdefault(day, 100.0)

    async def get_company_profile(self, t): raise AssertionError("the quote says it is an ADR")

    async def get_institutional_holder(self, t, limit=20):
        return (await super().get_institutional_holder(t))[:self.filers]

    async def get_historical_prices(self, t, from_date=None, to_date=None):
        rows = await super().get_historical_prices(t)
        return [r for r in rows if (from_date or "") <= r["date"] <= (to_date or "9")]

    async def get_historical_prices_non_split_adjusted(self, t, since=None, until=None):
        last_old = str(previous_trading_day(self.first))
        rows = await super().get_historical_prices_non_split_adjusted(t)
        return [{**r, "adjClose": r["adjClose"] * (self.ratio if self.twice and r["date"] < last_old else 1.0)}
                for r in rows if (since or "") <= r["date"] <= (until or "9")]


def _with_the_real_looks(monkeypatch, fmp, symbol="ACME"):
    """({insider: (%, $M)}, institutions %, the largest one's %, what degraded, the answer)"""
    async def nothing(*a, **k): return None

    monkeypatch.setattr(cas, "get_fmp_client", lambda: fmp)
    monkeypatch.setattr(CorporateActionsService, "_db_get", nothing)
    monkeypatch.setattr(CorporateActionsService, "_db_put", nothing)
    cas._cache.clear()
    svc = _wired(fmp)
    svc.corporate_actions = CorporateActionsService()
    out, degraded = asyncio.run(svc._build_holders(symbol))
    card = out.shareholder_breakdown
    people = {i.name.split()[0]: (i.percent_ownership, i.value_in_millions) for i in card.top_10_owners.insiders}
    largest = next((i.percent_ownership for i in card.top_10_owners.institutions), None)
    return people, card.institutions_percent, largest, degraded, out


def _splits_of(out):
    return {(r["date"], r["numerator"], r["denominator"]) for r in out.ownership_detail.share_splits}


@pytest.mark.parametrize("days,filers,twice", [(1, 4, False), (1, 0, True), (3, 2, True), (8, 1, False), (8, 4, False)])
@pytest.mark.parametrize("grown", [0.94, 1.0, 1.08])
@pytest.mark.parametrize("ratio,name", [
    (1.25, (5, 4)), (4 / 3, (4, 3)), (5 / 3, (5, 3)), (1.2, (6, 5)), (0.8, (4, 5)), (1 / 150, (1, 150)),
    (1 / 401, (1, 401)), (1 / 5000, (1, 5000)), (10.0, (10, 1))])
def test_an_unusual_split_counts_like_any_other(monkeypatch, ratio, name, grown, days, filers, twice):
    """A step of 1.25 in the prices has no name, it could be a spin-off. Left out, Ann read 10%
    after a 5-for-4 and 0.05% after a 1-for-150 until the next 13F deadline, and Pat's $800M were
    $120,000M. The company's count tells it, some percent off as counts are; the filers' price does
    not, a spin-off moves it too."""
    fmp = _Unusual(ratio, days, grown=grown, filers=filers, twice=twice)
    people, inst, _, degraded, out = _with_the_real_looks(monkeypatch, fmp)
    # Past a hundred, the look-up of Sue's sale has no name for the second date of the split: right,
    # and asked again until FMP has settled.
    assert (inst, degraded) == (70.0, ["Insider share basis"] if twice and ratio < 0.01 else [])
    assert people == {who: (pytest.approx(8.0 / grown, abs=1e-3), pytest.approx(800.0)) for who in ("Pat", "Ann")} | {
        "Sue": (pytest.approx(1.0 / grown, abs=1e-3), pytest.approx(100.0))}
    # With its older closes doubled, a split of a quarter's first session has a second date in the
    # finished quarter: one split all the same.
    told = _splits_of(out)
    assert (str(fmp.first), *name) in told and {split[1:] for split in told} == {name}
    assert len(told) == 1 or twice
    assert len(common.split_steps(out.ownership_detail.share_splits)) == 1
    (pat,) = [p for p in cot._insiders_block(out.ownership_detail)["people"] if p["name"] == "Pat Founder"]
    assert any(f"after the {name[0]}-for-{name[1]} split of {day}" in pat["holdings"][0] for day, *_ in told)


def test_a_six_for_five_beside_a_smaller_count_stays_untold(monkeypatch):
    """1.2 times the shares and 8% bought back: the count fits the old number too, and a spin-off
    of a sixth would look the same. The old shares stay, as before 2026-12-31."""
    fmp = _Unusual(1.2, grown=0.92)
    people, inst, *_, out = _with_the_real_looks(monkeypatch, fmp)
    assert _splits_of(out) == set() and inst == 70.0
    assert people["Pat"][0] == pytest.approx(8.0 / 0.92 / 1.2, abs=1e-3)


@pytest.mark.parametrize("grown", [0.95, 1.0, 1.02, 1.04, 1.1])
@pytest.mark.parametrize("step", [1.056091, 1.047968, 1.128001, 1.252967, 1.06, 1.1, 1.25, 0.8])
def test_a_spin_off_is_no_split(monkeypatch, step, grown):
    """Sylvamo left International Paper, Veralto Danaher, GE Vernova GE. The price fell and nobody
    has more shares, whatever the company issued: 1.056091 was told as a "19-for-18"."""
    people, inst, largest, degraded, out = _with_the_real_looks(
        monkeypatch, _Unusual(step, company=100e6 * grown))
    assert _splits_of(out) == set() and degraded == []
    assert (inst, largest, people["Pat"][0]) == (70.0, 9.0, pytest.approx(8.0 / grown, abs=1e-3))


def test_a_spin_off_of_a_fifth_at_a_company_that_grew_keeps_fmps_percentages(monkeypatch):
    """1.25 to a thousandth: more likely a 5-for-4 that the company's count does not show."""
    people, inst, largest, degraded, out = _with_the_real_looks(monkeypatch, _Unusual(1.25, company=112e6))
    assert _splits_of(out) == set() and degraded == []
    assert (inst, largest, people["Pat"][0]) == (70.0, 9.0, 8.0)


@pytest.mark.parametrize("grown", [0.8, 1.39, 1.6, 2.5])
@pytest.mark.parametrize("step", [1.056091, 1.128001, 1.18, 1.252967, 1.2808, 1.72])
def test_after_a_spin_off_a_company_of_another_size_keeps_its_own_count(monkeypatch, step, grown):
    """The filers' price falls in a spin-off as it does in a split, and until the next 13F deadline
    the company stood on FMP's count again: an insider's 3.2% read 8%. Nobody's shares change."""
    people, inst, largest, degraded, out = _with_the_real_looks(
        monkeypatch, _Unusual(step, company=100e6 * grown, days=12))
    assert _splits_of(out) == set() and degraded == []
    assert people["Pat"][0] == pytest.approx(8.0 / grown, abs=1e-3)
    assert inst == pytest.approx(70.0 / max(grown, 1.0), abs=0.1), "never corrected upward"


@pytest.mark.parametrize("ratio", [1.15, 1.18, 7 / 5, 8 / 5, 7 / 4])
@pytest.mark.parametrize("grown", [0.97, 1.0, 1.04])
def test_a_stock_dividend_nobody_names_keeps_fmps_percentages(monkeypatch, ratio, grown):
    """Here the company's count moved with the price, so the filed shares and FMP's count are the
    old ones together. Taken for a spin-off, 70% of the company read 61%."""
    people, inst, largest, degraded, out = _with_the_real_looks(
        monkeypatch, _Unusual(ratio, company=100e6 * ratio * grown, days=12))
    assert _splits_of(out) == set() and degraded == []
    assert (inst, largest, people["Pat"][0]) == (70.0, 9.0, 8.0)


@pytest.mark.parametrize("ratio", [1.25, 10.0])
def test_a_split_of_an_adr_changes_no_insider(monkeypatch, ratio):
    """Its price series counts the American shares, a Form 4 the ordinary ones."""
    *_, degraded, out = _with_the_real_looks(monkeypatch, _Unusual(ratio, adr=True))
    assert _splits_of(out) == set() and "Insider share basis" not in degraded


def test_the_look_for_unusual_splits_asks_for_nothing_of_its_own(monkeypatch):
    class _Counted(_Unusual):
        async def get_historical_prices_non_split_adjusted(self, t, since=None, until=None):
            asked.append((since, until))
            return await super().get_historical_prices_non_split_adjusted(t, since, until)

    windows = []
    for ratio in (1.25, 1 / 150, 10.0):
        asked = []
        assert _splits_of(_with_the_real_looks(monkeypatch, _Counted(ratio))[-1])
        windows.append(asked)
    assert windows[0] == windows[1] == windows[2], "as for a split with a name"
    assert len(set(windows[0])) == len(windows[0])


@pytest.mark.parametrize("x,name", [
    (1.25, "5/4"), (1.2504, "5/4"), (4 / 3, "4/3"), (5 / 3, "5/3"), (1.2, "6/5"),
    (0.8, "4/5"), (0.75, "3/4"), (0.6, "3/5"), (5 / 6, "5/6"),
    (1 / 101, "1/101"), (1 / 150, "1/150"), (1 / 401, "1/401"), (1 / 5000, "1/5000"), (150.0, "150"),
    (1.2486, None), (1.252967, None), (1.056091, None), (1.047968, None), (1.128001, None),
    (1.1, None), (1.05, None), (1.4, None), (7 / 6, None), (0.0, None), (-1.0, None)])
def test_what_a_step_without_a_name_can_be(x, name):
    split = cas.possible_split(x)
    assert (str(split) if split else None) == name


def test_every_reverse_split_past_a_hundred_has_its_exact_name():
    """1-for-500 was told as "1-for-499", 1-for-5000 as "0-for-1"."""
    for k in range(101, 5001, 7):
        split = cas.possible_split(1 / k)
        assert (split.numerator, split.denominator) == (1, k)
        assert common.splits_since("2026-10-01", [{"date": "2026-12-18", "numerator": 1, "denominator": k}]) == (
            f"1-for-{k} split of 2026-12-18")


def test_a_damaged_price_goes_there_and_back(monkeypatch):
    """One bar of the traded series at a five-hundredth of its price, between two trades."""
    fmp = _Unusual(1.0)
    bad = str(fmp.first - timedelta(days=20))
    fmp.traded[bad] = 100.0
    rows = fmp.get_historical_prices_non_split_adjusted

    async def damaged(t, since=None, until=None):
        return [{**r, "adjClose": 0.2} if r["date"] == bad else r for r in await rows(t, since, until)]

    fmp.get_historical_prices_non_split_adjusted = damaged
    people, inst, largest, degraded, _ = _with_the_real_looks(monkeypatch, fmp)
    assert (inst, largest, degraded) == (70.0, 9.0, [])
    assert people["Pat"] == (pytest.approx(8.0, abs=1e-3), 800.0) == people["Ann"]


def test_the_steps_without_a_name_come_from_both_looks(monkeypatch):
    """A spin-off, a stock dividend of a tenth, a 4-for-3, a 1-for-150 in the finished quarters; in
    the running one a 2-for-1, which has a name, and a 5-for-4 dated on two sessions."""
    class _Now(date):
        @classmethod
        def today(cls): return cls(2026, 12, 31)

    monkeypatch.setattr(cas, "date", _Now)
    steps = {"2026-03-10": 1.22, "2026-05-12": 1.1, "2026-08-20": 4 / 3, "2026-09-10": 1 / 150,
             "2026-10-20": 2.0, "2026-11-20": 1.25, "2026-11-23": 1.25}
    days = sorted([*steps, "2026-02-02", "2026-04-01", "2026-06-30", "2026-07-01", "2026-09-21", "2026-10-01",
                   "2026-12-30", "2026-12-31"])
    raw = {day: 100.0 * math.prod(by for first, by in steps.items() if first > day) for day in days}
    adjusted = {day: 100.0 for day in days}
    monkeypatch.setattr(cas, "get_fmp_client", lambda: _TwoSeries(raw, adjusted))

    async def nothing(*a, **k): return None

    monkeypatch.setattr(CorporateActionsService, "_db_get", nothing)
    monkeypatch.setattr(CorporateActionsService, "_db_put", nothing)
    history = [{"date": d, "close": c} for d, c in adjusted.items()]
    sure, possible = asyncio.run(CorporateActionsService().get_unusual_split_rows("acme", history))
    assert sure == [{"symbol": "ACME", "date": "2026-09-10", "numerator": 1, "denominator": 150}]
    assert [(r["date"], r["numerator"], r["denominator"]) for r in possible] == [
        ("2026-11-23", 5, 4), ("2026-08-20", 4, 3)]


def _in_hand(grown, named=(), sure=(), possible=(), *, running=True, finished=True):
    """What a build holds of what its look-ups name (``named``) and leave without a name."""
    def rows(ratios):
        return [{"symbol": "ACME", "date": d, "numerator": n, "denominator": m} for d, n, m in ratios]

    class _Looks(_Actions):
        async def get_unusual_split_rows(self, symbol, history):
            assert running and finished, "a failed look is not asked a second time"
            return rows(sure), rows(possible)

    svc = _wired(_FMP({}))
    svc.corporate_actions = _Looks([], running=rows(named) if running else None)
    found, _ = asyncio.run(svc._splits_in_hand(
        "ACME", [], [] if finished else None, [{"date": _day(), "close": 9.0}], "2026-09-30", grown))
    return [(r["date"], r["numerator"], r["denominator"]) for r in found]


_FIVE_FOR_FOUR, _FOUR_FOR_THREE = ("2026-11-20", 5, 4), ("2026-10-20", 4, 3)
_TEN, _HUGE = ("2026-10-22", 10, 1), ("2026-11-02", 1, 150)


@pytest.mark.parametrize("grown,named,possible,taken", [
    (1.25, [], [_FIVE_FOR_FOUR], True), (1.13, [], [_FIVE_FOR_FOUR], True), (1.38, [], [_FIVE_FOR_FOUR], True),
    # It fits without the split, or with neither, or nobody knows the count.
    (1.0, [], [_FIVE_FOR_FOUR], False), (1.1, [], [_FIVE_FOR_FOUR], False), (1.12, [], [_FIVE_FOR_FOUR], False),
    (1.6, [], [_FIVE_FOR_FOUR], False), (None, [], [_FIVE_FOR_FOUR], False),
    # Beside a split that has a name: one of before the 13F day is in FMP's count already.
    (12.5, [_TEN], [_FIVE_FOR_FOUR], True), (1.25, [_TEN], [_FIVE_FOR_FOUR], False),
    (10.0, [_TEN], [_FIVE_FOR_FOUR], False), (1.25, [("2026-09-30", 10, 1)], [_FIVE_FOR_FOUR], True),
    # Two of them count together or not at all.
    (5 / 3, [], [_FIVE_FOR_FOUR, _FOUR_FOR_THREE], True), (1.25, [], [_FIVE_FOR_FOUR, _FOUR_FOR_THREE], False),
])
def test_only_the_companys_count_tells_a_small_split_from_a_spin_off(grown, named, possible, taken):
    assert _in_hand(grown, named, [], possible) == [*named, *(possible if taken else [])]


def test_a_step_of_before_the_13f_day_is_never_told_by_the_count():
    """The count of the 13F day has it already, so the count of today says nothing about it."""
    old = [("2026-09-30", 5, 4), ("2026-05-20", 4, 3)]
    assert _in_hand(1.25, [], [], old) == [] == _in_hand(1.0, [], [], old)
    assert _in_hand(1.25, [], [], [*old, _FIVE_FOR_FOUR]) == [_FIVE_FOR_FOUR]


def test_a_split_past_a_hundred_needs_no_count():
    for grown in (None, 1.0, 1 / 150, 1 / 120):
        assert _in_hand(grown, [], [_HUGE]) == [_HUGE]
        assert _in_hand(grown, [], [("2026-03-02", 1, 150)]) == [("2026-03-02", 1, 150)]
    assert _in_hand(1.25 / 150, [], [_HUGE], [_FIVE_FOR_FOUR]) == [_HUGE, _FIVE_FOR_FOUR]
    assert _in_hand(1 / 150, [], [_HUGE], [_FIVE_FOR_FOUR]) == [_HUGE]


def test_a_failed_look_is_not_asked_a_second_time():
    assert _in_hand(1.25, [_TEN], [_HUGE], [_FIVE_FOR_FOUR], finished=False) == [_TEN]
    assert _in_hand(1.25, [], [_HUGE], [_FIVE_FOR_FOUR], running=False) == []


def test_a_build_knows_the_13f_day_of_its_count(monkeypatch):
    """A 2-for-1 of before it, and a 5-for-4 after it."""
    class _Older(_Unusual):
        def __init__(self):
            super().__init__(1.25)
            self.older = previous_trading_day(date.fromisoformat(self.end) - timedelta(days=30))
            self.traded = {d: 200.0 if d < str(self.older) else p for d, p in self.traded.items()}

        async def get_historical_prices(self, t, from_date=None, to_date=None):
            rows = await super().get_historical_prices(t, from_date, to_date)
            return [{**r, "close": r["close"] / (2 if r["date"] < str(self.older) else 1)} for r in rows]

    fmp = _Older()
    people, inst, _, degraded, out = _with_the_real_looks(monkeypatch, fmp)
    told = _splits_of(out)
    assert {t[1:] for t in told} == {(5, 4), (2, 1)} and (str(fmp.first), 5, 4) in told
    assert people["Pat"] == (pytest.approx(8.0, abs=1e-3), 800.0) == people["Ann"] and (inst, degraded) == (70.0, [])


@pytest.mark.parametrize("unnamed,known,answer", [
    ([41], [(41, 5, 4)], []), ([41, 21], [(41, 5, 4)], None),
    ([41], [(21, 5, 4)], None), ([41], [], None), (None, [(41, 5, 4)], None),
])
def test_a_named_step_no_longer_hides_a_trades_basis(unnamed, known, answer):
    """A sale at 150 times that day's close, and a 1-for-150 after it. The figures are days ago."""
    def day(ago):
        return str(date.today() - timedelta(days=ago))

    class _Looks(_Actions):
        async def unclassified_adjustment_dates_or_none(self, *a, **k):
            return unnamed and [day(ago) for ago in unnamed]

    rows = [{"date": day(ago), "numerator": n, "denominator": m} for ago, n, m in known]
    sale = _filed("Seller Sue", day(59), 1_000, 15_000.0, "Chief Financial Officer")
    assert asyncio.run(common.insider_split_rows(
        _Looks([]), "ACME", [sale], [(day(59), 100.0), (day(1), 100.0)], known=rows)) == answer


def test_a_wrong_total_and_a_late_count_give_last_quarters_figure(monkeypatch):
    """Wolfspeed's 124.4% stood on the right count. After a 1-for-10 its 66.7M filed shares over ten
    times the old count read 12.4%."""
    async def summary(self, t):
        return {"cik": "0000320193", "ownershipPercent": 124.4, "numberOf13Fshares": 124_400_000,
                "lastOwnershipPercent": 61.4}

    monkeypatch.setattr(_Around, "get_institutional_ownership_summary", summary)
    for late in LATE:
        out = _around(monkeypatch, 0.1, late)[-1].shareholder_breakdown
        assert (out.institutions_percent, out.institutions_source) == (61.4, "last_quarter"), late


@pytest.mark.parametrize("late", [(), ("count",)])
@pytest.mark.parametrize("ratio", [10.0, 0.1])
@pytest.mark.parametrize("own", [False, True])
def test_the_report_counts_on_the_day_of_a_split_as_the_tab_did(monkeypatch, own, ratio, late):
    """The Holders answer is from the evening before, the report's quote from the first session, and
    its own look-up, asked where a filed price gives the split away, knows the split."""
    fmp = _Around(ratio, late)
    old = _Around(1.0)
    monkeypatch.setattr(cas, "get_fmp_client", lambda: old)
    svc = _wired(old)
    svc.corporate_actions = _DailyLook([])
    out, _ = asyncio.run(svc._build_holders("ACME"))
    held = type("Out", (), {"holders_response": out, "running_split_rows": [], "insider_split_rows":
                            [_split_row(fmp.first, ratio)] if own else None})()
    roster = C.roster_from_holdings(out.ownership_detail.insider_holdings, include_unknown=True, symbol="ACME")
    people = C._build_key_management(
        roster, {"ceo": "Pat Founder"}, fmp.now, shares_outstanding=1e9, symbol="ACME",
        company_shares=ff.company_count(fmp.quote), splits=C._known_splits(held),
        percent_base=C._holders_percent_base(held))
    (pat,) = people["officers"] or people["top_holders"]
    assert pat["percent_owned"] == pytest.approx(8.0), "it read 80, or 0.8"


@pytest.mark.parametrize("days", [0, 3, 6, 15])
@pytest.mark.parametrize("ratio", [10.0, 0.1])
def test_the_report_beside_a_tab_that_could_not_restate(monkeypatch, ratio, days):
    """The tab's price read failed, and with it the word on whether these are ADR shares: every
    balance stays in the old ones and counts with FMP's old count, which is right and not kept. The
    report has found the split itself."""
    async def down(t): raise FMPUnavailableException("503")

    fmp = _Around(ratio, days=days)
    fmp.get_stock_price_quote = down
    *_, pat, _, degraded, out = _seen(monkeypatch, fmp)
    assert pat == 8.0 and {"Quote", "Insider share basis"} <= set(degraded)
    held = type("Out", (), {"holders_response": out, "insider_split_rows": None,
                            "running_split_rows": [_split_row(fmp.first, ratio)]})()
    people = C._build_key_management(
        C.roster_from_holdings(out.ownership_detail.insider_holdings, include_unknown=True, symbol="ACME"),
        {"ceo": "Pat Founder"}, fmp.now, shares_outstanding=1e8, symbol="ACME",
        company_shares=ff.company_count(fmp.quote), splits=C._known_splits(held),
        percent_base=C._holders_percent_base(held))
    (pat,) = people["officers"] or people["top_holders"]
    assert pat["percent_owned"] == pytest.approx(8.0)


def _report(monkeypatch, fmp, held=None, adr=False, evening=False, **more):
    """The paid report on ``fmp``'s own rows and prices, with the Holders answer it was handed.
    The last settled close is that of the session before, or in the ``evening`` today's."""
    from test_report_collector_data_2026_12_20 import _pass_two
    from test_report_score_bugs_2026_11_05 import _NoLookup

    settled = fmp.session if evening else previous_trading_day(fmp.session)
    monkeypatch.setattr("app.services.ticker_report_cache.current_close_cycle_start", lambda now=None: datetime(
        settled.year, settled.month, settled.day, 23, tzinfo=timezone.utc))
    monkeypatch.setattr("app.services.sector_benchmark_lookup.get_sector_benchmark_lookup", lambda: _NoLookup())
    monkeypatch.setattr(cas, "get_fmp_client", lambda: fmp)
    out = _pass_two(
        monkeypatch, peers=0, ticker="ACME", insider_trades=list(fmp.trades), quote=dict(fmp.quote),
        holders_response=held, historical={"historical": asyncio.run(fmp.get_historical_prices("ACME"))},
        profile={"price": fmp.now, "marketCap": fmp.quote.get("marketCap"), "cik": "0000320193",
                 "isAdr": adr, "ceo": "Pat Founder"},
        **{"split_rows": common.insider_split_rows, "short_interest": None, **more})
    collector = C.TickerReportDataCollector.__new__(C.TickerReportDataCollector)
    collector._compute_metrics(out)
    collector._build_sections(out)
    return out


def _pat(out):
    people = out.key_management_partial["officers"] + out.key_management_partial["top_holders"]
    (pat,) = [p for p in people if p["name"] == "Pat Founder"]
    return pat["ownership"], pat["percent_owned"], pat["ownership_value"]


@pytest.mark.parametrize("bell,evening", [(True, False), (False, False), (True, True)])
@pytest.mark.parametrize("late", [(), ("history",)])
@pytest.mark.parametrize("ratio,shares", [(10.0, "80.0M"), (2.0, "16.0M"), (0.1, "800K")])
def test_a_report_on_a_splits_first_day_knows_it_without_a_filed_price(monkeypatch, ratio, shares, late, bell, evening):
    """Pat was only ever granted shares, so no price of his gives the split away, and the Holders
    answer is of the evening before: his 8M old shares stood beside the new price. With FMP's
    history still in the old ones it was the other way round, and $800M read as $8B."""
    *_, held = _seen(monkeypatch, _Around(1.0))
    assert held.ownership_detail.share_splits == []
    cas._cache.clear()   # the next day
    out = _report(monkeypatch, _Around(ratio, late, bell=bell), held, evening=evening)
    assert _pat(out) == (shares, pytest.approx(8.0), "$800.0M")


@pytest.mark.parametrize("late", [(), ("history",)])
@pytest.mark.parametrize("ratio,holds,sold", [(10.0, "30.0M", "300K"), (0.1, "300K", "3K")])
def test_that_morning_a_filing_in_the_new_shares_is_not_restated_again(monkeypatch, ratio, holds, sold, late):
    """Larry sold before the split and filed after it, in the new shares. Beside FMP's close of that
    day, still the old one, his price looked like one from before it: 3% of the company read 30%."""
    fmp = _Around(ratio, late)
    fmp.trades.append({
        **_filed("Lately Larry", str(previous_trading_day(fmp.first)), 3_000_000 * ratio, 100.0 / ratio, "President"),
        "securitiesTransacted": 30_000 * ratio, "filingDate": str(fmp.first)})
    out = _report(monkeypatch, fmp)
    (larry,) = [p for p in out.key_management_partial["officers"] if p["name"] == "Larry Lately"]
    assert (larry["ownership"], larry["percent_owned"], larry["ownership_value"]) == (
        holds, pytest.approx(3.0), "$300.0M")
    _, sells = out.insider_data_partial["transactions"]
    assert (sells["shares"], sells["value"]) == (sold, "$3.0M")


def test_the_evening_before_a_split_the_report_stays_in_todays_shares(monkeypatch):
    """FMP has divided its whole history already, and nobody holds the new shares yet."""
    assert _pat(_report(monkeypatch, _EveningBefore(10.0))) == ("8.0M", pytest.approx(8.0), "$800.0M")


def test_only_the_ownership_part_reads_the_converted_closes(monkeypatch):
    """The earnings beside the report's own price are in FMP's old shares too, that morning."""
    out = _report(monkeypatch, _Around(10.0, ("history",), bell=False))
    assert out.computed["current_price"] == 100.0
    assert [p["price"] for p in out.computed["monthly_prices"]][-1] == 100.0
    assert {row["close"] for row in C._hist_list(out.historical)} == {100.0}


def _later_that_day(fmp, move):
    """(the Holders answer once the price has moved, what degraded): the day's look is kept."""
    fmp.now *= move
    fmp.traded[str(fmp.session)] = fmp.now
    fmp.quote.update(price=fmp.now, marketCap=fmp.now * fmp.count)
    svc = _wired(fmp)
    svc.corporate_actions = CorporateActionsService()
    return asyncio.run(svc._build_holders("ACME"))


def _pats_dollars(out):
    (pat,) = [i for i in out.shareholder_breakdown.top_10_owners.insiders if i.name == "Pat Founder"]
    return pat.value_in_millions


@pytest.mark.parametrize("move", [1.4985, 1.5, 2.0, 2.5, 3.0, 2 / 3, 0.5, 0.4])
def test_a_stock_that_doubled_since_the_days_look_did_not_split(monkeypatch, move):
    """The look is kept for the day. Its price of 9:45 beside the live one of 2 pm read as a 2-for-1
    of today: the tab kept nothing of it, a report for good."""
    fmp = _Around(1.0)
    morning = _with_the_real_looks(monkeypatch, fmp)[-1]
    tab, degraded = _later_that_day(fmp, move)
    assert (tab.ownership_detail.share_splits, degraded) == ([], [])
    assert _pats_dollars(tab) == pytest.approx(800.0 * move, abs=0.1)
    out = _report(monkeypatch, fmp, morning)
    assert (out.running_split_rows, out.degraded_sections) == ([], [])
    assert _pat(out) == ("8.0M", pytest.approx(8.0), "$800.0M"), "at the last settled close"


@pytest.mark.parametrize("move", [0.5, 0.7, 0.8, 1.25, 1.4])
@pytest.mark.parametrize("ratio", [10.0, 2.0, 0.1, 0.04])
def test_a_split_keeps_its_ratio_when_the_price_moves_after_the_days_look(monkeypatch, ratio, move):
    """A 2-for-1 that rose by a quarter since the first look read as a 5-for-2, by 1.4 as no split."""
    fmp = _Around(ratio)
    split = {(str(fmp.session), *Fraction(ratio).limit_denominator(100).as_integer_ratio())}
    *_, degraded, out = _with_the_real_looks(monkeypatch, fmp)
    assert (_splits_of(out), degraded) == (split, [])
    out, degraded = _later_that_day(fmp, move)
    assert (_splits_of(out), degraded) == (split, [])
    assert _pats_dollars(out) == pytest.approx(800.0 * move, abs=0.1)


def test_the_report_and_the_tab_ask_once_for_the_running_quarter(monkeypatch):
    class _Counted(_Unusual):
        async def get_historical_prices_non_split_adjusted(self, t, since=None, until=None):
            asked.append((since, until))
            return await super().get_historical_prices_non_split_adjusted(t, since, until)

    asked, fmp = [], _Counted(10.0)
    out = _with_the_real_looks(monkeypatch, fmp)[-1]
    by_the_tab = list(asked)
    _report(monkeypatch, fmp, out)
    assert asked == by_the_tab and len(set(asked)) == len(asked)


def test_a_report_on_an_adr_restates_nothing(monkeypatch):
    out = _report(monkeypatch, _Around(10.0), adr=True)
    assert (out.insider_split_rows, out.running_split_rows) == ([], []) and _pat(out)[0] == "8.0M"


def _without_traded_prices(monkeypatch, hangs, ratio=1.0):
    """`_Around` while FMP's series of traded prices fails, or answers nobody."""
    class _Lost(_Around):
        async def get_historical_prices_non_split_adjusted(self, t, since=None, until=None):
            await asyncio.sleep(60 if hangs else 0)
            raise FMPUnavailableException("503")

    assert cas._RUNNING_TIMEOUT == 5.0
    monkeypatch.setattr(cas, "_RUNNING_TIMEOUT", 0.05)
    return _Lost(ratio)


@pytest.mark.parametrize("hangs", [True, False])
def test_the_holders_page_does_not_wait_for_a_lost_daily_look(monkeypatch, hangs):
    """FMP's client gives a hanging read 90 seconds. The page is shown, not kept for a day."""
    fmp = _without_traded_prices(monkeypatch, hangs)
    monkeypatch.setattr(cas, "get_fmp_client", lambda: fmp)
    cas._cache.clear()
    svc = _wired(fmp)
    svc.corporate_actions = _DailyLook([])
    out, degraded = asyncio.run(asyncio.wait_for(svc._build_holders("ACME"), 10))
    assert degraded == ["Insider share basis"]
    assert out.shareholder_breakdown.institutions_percent == pytest.approx(70.0)


@pytest.mark.parametrize("ratio", [10.0, 0.1, 1 / 150])
@pytest.mark.parametrize("known", [True, False])
def test_a_report_whose_daily_look_failed_on_a_splits_day_is_its_buyers_alone(monkeypatch, ratio, known):
    """With yesterday's Holders answer and no look, nobody names the split: Pat's 8.0M shares stood
    there for 80.0M until the close. The company's own count says that something happened."""
    held = _with_the_real_looks(monkeypatch, _Around(1.0))[-1]
    fmp = _without_traded_prices(monkeypatch, hangs=False, ratio=ratio)
    if not known:   # a company without a market value: nothing to compare, as before the look
        fmp.quote["marketCap"] = None
    cas._cache.clear()
    out = _report(monkeypatch, fmp, held)
    assert out.running_split_rows == []
    assert ("share_splits:unconfirmed" in out.degraded_sections) is known


@pytest.mark.parametrize("lost", ["raises", "hangs", "cannot look"])
def test_a_lost_daily_look_costs_the_report_no_time_and_no_other_split(monkeypatch, lost):
    """One time limit held both looks: a hanging request took 20 seconds of every report, and with
    it what the filings had told."""
    async def look(self, symbol, rows): raise RuntimeError("a defect of the look")
    async def filed(*a, **k): return [_split_row("2026-08-03", 2.0)]

    if lost == "raises":
        monkeypatch.setattr(CorporateActionsService, "get_running_split_rows", look)
    cas._cache.clear()
    out = _report(monkeypatch, _without_traded_prices(monkeypatch, hangs=lost == "hangs"), split_rows=filed)
    assert (out.insider_split_rows, out.running_split_rows) == ([_split_row("2026-08-03", 2.0)], [])
    assert out.degraded_sections == [] and _pat(out)[0] == "8.0M"


@pytest.mark.parametrize("fmp,shared", [
    (lambda: _Around(10.0), True), (lambda: _Around(0.1, ("history",)), True),
    (lambda: _Around(1.0), True), (lambda: _Around(1.0, grown=2.5), None),
    (lambda: _Around(10.0, ("count",)), False), (lambda: _Around(0.1, ("count",), days=3), False),
    (lambda: _EveningBefore(10.0), True), (lambda: _EveningBefore(10.0, twice=True), False),
    (lambda: _Around(10.0, ("count",), days=12), False), (lambda: _Around(1.0, grown=2.5, move=0.5), False),
    (lambda: _Unusual(1.25, days=0), None), (lambda: _Unusual(0.8, days=0), None),
    (lambda: _Unusual(10.0, adr=True), True)])   # nothing of an ADR's insiders is restated
@pytest.mark.parametrize("old_answer", [True, False])
def test_a_report_on_a_split_nothing_confirms_is_its_buyers_alone(monkeypatch, fmp, shared, old_answer):
    """The evening before a split FMP can divide its older closes twice, which reads like a split of
    today: the tab shows that and does not keep it, the report was sold to everybody until the
    close. A count that is days late reads the same, and so does one that no split explains: a
    merger of last night beside yesterday's Holders answer, or a day that halved the price."""
    fmp = fmp()
    before = _Around(1.0) if fmp.first == fmp.session else fmp   # yesterday's answer knew an older one
    held = _with_the_real_looks(monkeypatch, before if old_answer else fmp)[-1]
    cas._cache.clear()
    shared = not old_answer if shared is None else shared   # None: an answer of now knows it
    out = _report(monkeypatch, fmp, held, adr=fmp.quote.get("isAdr") is True)
    assert ("share_splits:unconfirmed" not in out.degraded_sections) is shared


@pytest.mark.parametrize("days,marked", [(0, True), (3, True), (12, False)])
def test_without_a_market_value_only_a_split_of_the_last_week_is_its_buyers_alone(monkeypatch, days, marked):
    fmp = _Around(10.0, days=days)
    fmp.quote["marketCap"] = None
    held = _with_the_real_looks(monkeypatch, fmp)[-1]
    cas._cache.clear()
    assert ("share_splits:unconfirmed" in _report(monkeypatch, fmp, held).degraded_sections) is marked


def test_the_daily_look_is_stored_with_the_collection():
    from app.services.ticker_data_cache import _deserialize, _serialize
    from test_ticker_data_cache import _sample

    out = _sample()
    out.running_split_rows = [_split_row("2026-12-31", 10.0)]
    payload, names = json.loads(json.dumps(_serialize(out))), {f.name for f in dataclasses.fields(out)}
    assert _deserialize(payload, names).running_split_rows == out.running_split_rows
    payload.pop("running_split_rows")
    assert _deserialize(payload, names).running_split_rows == [], "one stored before the field"


@pytest.mark.parametrize("ratio,shares", [(1 / 150, "53K"), (150.0, "1200.0M"), (1 / 401, "20K")])
def test_a_report_of_a_very_large_splits_first_day(monkeypatch, ratio, shares):
    """The Holders answer is of the evening before. Past 1-for-100 no other look names the split."""
    held = _with_the_real_looks(monkeypatch, _Around(1.0))[-1]
    cas._cache.clear()
    out = _report(monkeypatch, _Around(ratio), held)
    assert _pat(out) == (shares, pytest.approx(8.0), "$800.0M")


def test_short_interest_asks_for_no_look_of_its_own_after_a_split(monkeypatch):
    """One request per stock and trading day (owner, 2026-12-31). The daily look told the short
    interest's step of a split, and it read a year of both price series for it."""
    from app.services.short_interest_basis import restate_short_interest_for_splits

    asked = []

    class _Counted(_Around):
        async def get_historical_prices(self, t, from_date=None, to_date=None):
            asked.append("adjusted")
            return await super().get_historical_prices(t, from_date, to_date)

        async def get_historical_prices_non_split_adjusted(self, t, since=None, until=None):
            asked.append("traded")
            return await super().get_historical_prices_non_split_adjusted(t, since, until)

    fmp = _Counted(10.0)
    held = _with_the_real_looks(monkeypatch, _Around(1.0))[-1]
    cas._cache.clear()
    out = _report(monkeypatch, fmp, held, restate=restate_short_interest_for_splits, short_interest={
        "shares_short": 2_000_000, "short_change_3m": 8.1, "settlement_date": str(fmp.first - timedelta(days=16)),
        "history": [{"settlement_date": str(fmp.first - timedelta(days=d)), "shares_short": n}
                    for d, n in ((106, 1_850_000), (16, 2_000_000))]})
    assert out.running_split_rows and asked == ["adjusted", "traded"], "the first is the report's own history"


@pytest.mark.parametrize("ratio,shares", [(1.25, "1.2M"), (4 / 3, "1.3M"), (1 / 150, "7K"), (10.0, "10.0M")])
def test_the_reports_insider_table_counts_in_the_shares_of_its_bars(monkeypatch, ratio, shares):
    """Its monthly bars and its list are the tab's. The table beside them read a 5-for-4 as none:
    1.0M shares sold beside a bar of 1.25M. Sam's sale was filed without a price, and that day's
    close is one of a new share."""
    fmp = _Unusual(ratio)
    (sue,) = [t for t in fmp.trades if t["reportingName"] == "Seller Sue"]
    sue["securitiesTransacted"] = 1_000_000
    out = _with_the_real_looks(monkeypatch, fmp)[-1]
    bars = sum(p.sell_volume for p in out.insider_data.flow_data)
    assert bars == pytest.approx(ratio)
    report = _report(monkeypatch, fmp, out)
    _, sells = report.insider_data_partial["transactions"]
    assert (sells["type"], sells["shares"], sells["value"]) == ("Sells", shares, "$100.0M")
    fmp.trades.append({**_filed("Seller Sam", str(fmp.first - timedelta(days=30)), 300_000, 0.0, "Chief Financial Officer"),
                       "securitiesTransacted": 500_000})
    assert _report(monkeypatch, fmp, out).insider_vital_partial["unpriced_rows"] == 1


def test_a_tab_without_the_companys_count_leaves_the_base_to_the_report(monkeypatch):
    """Its own quote had failed; the report's has not."""
    fmp = _Around(1.0, grown=2.5)
    fmp.quote.pop("marketCap")
    *_, out = _seen(monkeypatch, fmp)
    assert out.ownership_detail.percent_base is None and out.ownership_detail.company_shares is None
    assert C._holders_percent_base(type("Out", (), {"holders_response": out})()) is None


@pytest.mark.parametrize("held,own,times", [
    ([], [], 1.0),
    ([], [("2026-12-31", 10.0)], 10.0),
    ([], [("2026-12-31", 0.1)], 0.1),
    ([("2026-12-31", 10.0)], [("2026-12-31", 10.0)], 1.0),
    ([("2026-12-31", 10.0)], [], 1.0),
    ([("2026-12-31", 10.0)], [("2026-12-30", 10.0)], 1.0),      # dated a session earlier
    ([("2026-12-31", 9.5)], [("2026-12-31", 10.0)], 1.0),       # another name for it
    ([("2026-09-30", 10.0)], [("2026-10-01", 10.0)], 1.0),      # on both sides of the 13F day
    ([], [("2026-09-01", 10.0)], 1.0),                          # the 13F day counts it already
    ([], [("2026-09-30", 10.0)], 1.0),                          # so does its own first session
    ([("2025-06-10", 3.0)], [("2025-06-10", 3.0), ("2026-12-31", 10.0)], 10.0),
])
def test_the_tabs_count_in_the_reports_shares(held, own, times):
    detail = type("Detail", (), {"percent_base": 1e8, "percent_base_day": "2026-09-30",
                                 "share_splits": [_split_row(*s) for s in held]})()
    found = [_split_row(*s) for s in own]
    for by_filings, by_the_day in ((found, []), (None, found), (found, found)):
        out = type("Out", (), {"holders_response": type("R", (), {"ownership_detail": detail})(),
                               "insider_split_rows": by_filings, "running_split_rows": by_the_day})()
        assert C._holders_percent_base(out) == pytest.approx(1e8 * times)
    detail.percent_base_day = None
    assert C._holders_percent_base(out) is None, "a stored answer without the day: its own count"


def test_the_collector_hands_that_count_over():
    (call,) = [node for node in ast.walk(ast.parse(inspect.getsource(C)))
               if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_build_key_management"]
    given = {k.arg: ast.unparse(k.value) for k in call.keywords}
    assert given["percent_base"] == "_holders_percent_base(out)"
    assert C._holders_percent_base(type("Out", (), {})()) is None


def test_the_page_that_stands_in_for_the_overview_leaves_the_figure_out():
    from app.api.v1.endpoints.stocks import _plausible_percent_institutional as shown
    percent, shares, company, _ = SHORT["TSLA"]
    row = {"ownershipPercent": percent, "numberOf13Fshares": shares}
    assert shown([row], 5.0, "TSLA", company) is None
    assert shown([row], 5.0, "TSLA") == shown([row], 5.0, "TSLA", None) == percent, "count not known"
    assert shown([row], 5.0, "TSLA", shares / percent * 100) == percent
    assert shown([{"ownershipPercent": 60.0}], 5.0, "X", 1e9) == 60.0, "no 13F count to check it with"


def test_that_page_hands_the_companys_own_count_over():
    from app.api.v1.endpoints import stocks
    (call,) = [node for node in ast.walk(ast.parse(inspect.getsource(stocks.get_stock_details)))
               if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_plausible_percent_institutional"]
    assert [ast.unparse(arg) for arg in call.args][-1] == "company_shares"


# ── the paid report's people ───────────────────────────────────────────────────────────

def _people(roster, filings, **k):
    return C._build_key_management(roster, {"ceo": "Ann Lee"}, 2.85, beneficial_owners=filings,
                                   shares_outstanding=_NUSCALE["outstandingShares"], symbol="SMR",
                                   today=date(2026, 12, 31), **k)


def test_the_reports_people_are_a_share_of_the_company_too():
    """40.2M shares were 30% when they were filed and are 9.8% now: no "30% owner" beside it."""
    roster = [_r("Ann Lee", "officer: Chief Executive Officer", 132_843)]
    filing = _f("Pat Founder", 40_173_072, 30.0)
    now = _people(roster, [filing], company_shares=SMR_COMPANY)
    assert now["officers"][0]["percent_owned"] == pytest.approx(0.032356, abs=1e-6)
    (founder,) = now["top_holders"]
    assert founder["percent_owned"] == pytest.approx(9.7847, abs=1e-3)
    assert founder["percent_ownership"] is None
    # The company's count not known: FMP's stands in, as before.
    before = _people(roster, [filing])
    assert before["officers"][0]["percent_owned"] == pytest.approx(0.0992, abs=1e-4)
    assert before["top_holders"][0]["percent_ownership"] == 30.0


# ── an ADR: one US share can be several of the shares its filings count ────────────────

#: Every 2026 line of an insider at a market price: (days before December 31, filed price, close of the
#: US share, how many lines). One US share of Toyota is ten ordinary shares, one of Sony is one.
TOYOTA = [(197, 17.83, 172.77, 1), (189, 16.71, 166.50, 13), (176, 17.84, 177.15, 2), (160, 17.84, 177.42, 4),
          (148, 18.41, 185.89, 1), (17, 21.20, 210.01, 1), (6, 22.17, 221.43, 15)]
SONY = [(227, 22.61, 22.71, 2), (197, 20.54, 20.24, 1), (178, 21.08, 21.16, 2), (149, 22.71, 22.35, 2),
        (148, 22.49, 22.44, 2), (136, 23.83, 23.70, 1), (106, 24.29, 23.73, 1), (29, 26.49, 27.09, 9),
        (28, 26.92, 26.42, 1), (15, 25.22, 24.64, 1)]
#: What Sony's people paid for their options: the US share cost 1.4 to 5.3 times as much.
SONY_OPTIONS = [(232, 4.28, 22.79), (232, 16.47, 22.79), (202, 4.21, 20.53), (140, 8.08, 23.61), (136, 11.61, 23.70),
                (111, 8.35, 23.90), (20, 14.10, 25.39)]


def _lines(lines, kind="S-Sale", who="Seller Sue", title="Chief Financial Officer"):
    return [{**_filed(who, _day(ago), 1_000_000, filed, title, kind), "securitiesTransacted": 10 + n}
            for ago, filed, _, *times in lines for n in range(times[0] if times else 1)]


class _Adr(_Around):
    """An ADR at ``price`` with ``count`` US shares. Pat was granted ``held`` of the shares its filings
    count and never traded one; Sue did, on the days of ``lines``."""

    def __init__(self, lines=(), price=100.0, count=100e6, held=8_000_000, adr=True):
        super().__init__(1.0)
        self.now, self.count = price, count
        self.summary = {**self.summary, "numberOf13Fshares": round(0.7 * count)}
        self.quote = {"price": price, "previousClose": price, "marketCap": price * count,
                      **({"isAdr": True} if adr else {})}
        self.traded = {**dict.fromkeys(self.traded, price), **{_day(ago): close for ago, _, close, *_ in lines}}
        self.trades = [_filed("Founder Pat", _day(300), held, 0.0, "Chief Executive Officer", "A-Award"),
                       *_lines(lines)]

    async def get_shares_float(self, t): return {"freeFloat": 90.0, "outstandingShares": self.count}

    async def get_institutional_holder(self, t, limit=20):
        return _holders(self.count, self.traded[self.end], ("A", 9.0), ("B", 8.0), ("C", 7.0), ("D", 6.0))


def _in_the_report(out):
    """{first name: (shares, %, value)} of its Key Management"""
    rows = out.key_management_partial["officers"] + out.key_management_partial["top_holders"]
    return {p["name"].split()[0]: (p["ownership"], p["percent_owned"], p["ownership_value"]) for p in rows}


def _pat_everywhere(monkeypatch, fmp, adr=True):
    """(% and $M on the page, [% and value in a report with the page's answer in hand, and in one
    without], what degraded, the page)"""
    people, *_, degraded, page = _with_the_real_looks(monkeypatch, fmp)
    reports = [_in_the_report(_report(monkeypatch, fmp, held, adr=adr))["Pat"] for held in (page, None)]
    return people.get("Pat"), [pat[1:] for pat in reports], degraded, page


def test_toyotas_chairman_holds_a_fifth_of_a_percent(monkeypatch):
    """24,459,830 ordinary shares at $222.43, the price of ten, over the number of US shares: the page
    and the paid report read $5,440.6M and 2.07%."""
    fmp = _Adr(TOYOTA, price=222.43, count=1_178_887_740, held=24_459_830)
    page, reports, degraded, answer = _pat_everywhere(monkeypatch, fmp)
    assert page == (0.2075, 544.059999) and degraded == []
    assert reports == [(pytest.approx(0.207482, abs=1e-6), "$544.1M")] * 2
    # A report whose own profile does not say that it is an ADR takes the page's word.
    assert _in_the_report(_report(monkeypatch, fmp, answer, adr=False))["Pat"][1:] == reports[0]
    # What was filed is told as it was filed, by the chat too.
    assert answer.ownership_detail.share_splits == []
    (pat,) = [p for p in cot._insiders_block(answer.ownership_detail)["people"] if p["name"] == "Pat Founder"]
    assert "24,459,830" in pat["holdings"][0] and "today's shares" not in pat["holdings"][0]


#: (price, the company's count, its largest insider's shares worked back from them, and what the page
#: read on December 31, 2026 before this change)
AS_BEFORE = {
    "SONY": (26.39, 5_872_000_000, 663_130, 0.0113, 17.5),
    "NVDA": (135.03, 24_012_000_000, 69_780_789, 0.2906, 9422.5),
    "TSLA": (389.99, 3_952_757_946, 710_172_568, 17.9665, 276960.2),
    "INTC": (56.57, 5_315_000_000, 383_596, 0.0072, 21.7),
    "AAPL": (337.33, 14_532_200_000, 3_559_719, 0.0245, 1200.8),
}


@pytest.mark.parametrize("symbol", AS_BEFORE)
def test_a_us_share_that_is_one_share_reads_to_the_digit_what_it_did(monkeypatch, symbol):
    """Sony is an ADR like Toyota, the others are none. What people pay for options is no market price."""
    price, count, held, percent, dollars = AS_BEFORE[symbol]
    seen = []
    for adr in {symbol == "SONY", False}:
        lines = [(ago, filed * price / 26.39, close * price / 26.39, *n) for ago, filed, close, *n in SONY]
        fmp = _Adr(lines, price, count, held, adr)
        fmp.trades += _lines([(ago, paid * price / 26.39, 0) for ago, paid, _ in SONY_OPTIONS], "M-Exempt")
        page, reports, degraded, answer = _pat_everywhere(monkeypatch, fmp, adr)
        assert (page[0], round(page[1], 1), degraded) == (percent, dollars, [])
        assert page[1] == pytest.approx(held * price / 1e6, abs=1e-6)
        assert reports == [(pytest.approx(percent, abs=5.1e-5), C._format_currency_short(held * price))] * 2
        seen.append((answer.model_dump(), reports))
    assert seen[0] == seen[-1]


@pytest.mark.parametrize("ratio", [2, 3, 5, 10, 25, 100, 2000, 1, 1 / 2, 1 / 4])
def test_the_page_and_the_report_count_in_the_shares_that_were_filed(monkeypatch, ratio):
    fmp = _Adr([(ago, 100.0 / ratio, 100.0) for ago in (20, 50, 90)])
    page, reports, degraded, answer = _pat_everywhere(monkeypatch, fmp)
    assert page == (pytest.approx(8.0 / ratio, abs=1e-4), pytest.approx(800.0 / ratio, abs=1e-6))
    assert reports == [(pytest.approx(8.0 / ratio, abs=1e-6), C._format_currency_short(800e6 / ratio))] * 2
    assert answer.ownership_detail.percent_base == pytest.approx(100e6 * ratio) and degraded == []


def test_an_adr_whose_filings_do_not_tell_shows_no_amount(monkeypatch, caplog):
    """Grants and options only. The app prints a 0 as "$0.0M"; for an empty list it says that it has
    no figures. One sale is enough, so not every ADR goes blank."""
    unknown = _Adr()
    unknown.trades += _lines([(40, 10.0, 0)], "M-Exempt")
    with caplog.at_level("INFO"):
        page, reports, degraded, answer = _pat_everywhere(monkeypatch, unknown)
    assert page is None and reports == [(None, "—")] * 2 and degraded == []
    assert "[insider-ads-ratio] ACME: one US share is an unknown number of ordinary share(s)" in caplog.text
    assert answer.ownership_detail.percent_base is None and answer.ownership_detail.ads_ratio is None
    assert _in_the_report(_report(monkeypatch, unknown, answer, adr=True))["Pat"][0] == "8.0M"
    assert "8,000,000" in str(cot._insiders_block(answer.ownership_detail))
    # Nothing but the list is missing.
    other = _with_the_real_looks(monkeypatch, _Adr(adr=False))[-1].shareholder_breakdown.model_dump()
    told = answer.shareholder_breakdown.model_dump()
    assert other["top_10_owners"].pop("insiders") and told["top_10_owners"].pop("insiders") == []
    assert told == other
    assert _pat_everywhere(monkeypatch, _Adr([(40, 101.0, 100.0)]))[0] == (8.0, 800.0)


def _anchor(people):
    """What the paid report's insight is told about the largest holder."""
    prompt = np_._key_management_insight_prompt(
        get_persona_config("warren_buffett"), "EV", {"key_management": people})
    return next(line for line in prompt.splitlines() if line.startswith("DOMINANT HOLDER"))


@pytest.mark.parametrize("lines,told,never", [
    ([(40, 10.0, 100.0)], "Pat Founder holds 8.0% ($800.0M).", "not established"),
    ([], "What share of the company the PEOPLE listed hold is not known", "none holds 5%+")])
def test_the_report_is_not_told_that_nobody_holds_five_percent(monkeypatch, lines, told, never):
    """The founder has 8%. While nobody knows that, the insight must not be written from "none holds
    5%+". For a company whose people hold no share at all it still is."""
    people = _report(monkeypatch, _Adr(lines, held=80_000_000), None, adr=True).key_management_partial
    assert told in _anchor(people) and never not in _anchor(people)
    assert "none holds 5%+" in _anchor({"officers": [
        {"name": "Data unavailable", "ownership": "—", "percent_owned": None}, {"ownership": "0"}, None]})


def _ratio(*lines, splits=(), symbol="ACME", kind="S-Sale", expected=None):
    """The rule on lines of (days ago, close of the US share, filed price)."""
    lines = [(ago, filed, close) for ago, close, filed in lines]
    closes = {_day(ago): close for ago, _, close in lines}
    return common.read_ads_ratio(
        _lines(lines, kind), common.close_lookup(closes.items()), splits, symbol, expected)


@pytest.mark.parametrize("seen,ratio", [
    *((n, n) for n in (1, 2, 3, 4, 5, 6, 7, 8, 10, 13, 15, 20, 25, 50, 100, 200, 400, 2000)),
    (9.6, 10), (10.4, 10), (1.96, 2), (3.1, 3), (0.85, 1), (1.17, 1), (0.5, 0.5), (0.25, 0.25), (0.2, 0.2),
    # Between two of them, or off one by what a US share can cost more than its shares at home.
    (1.3, None), (1.6, None), (2.5, None), (5.5, None), (9.0, None), (11.0, None), (12.0, None), (0.6, None),
    (0.47, None),
    # One share each, filed in Hong Kong dollars, reais, kronor, yen and won.
    (1 / 7.8, None), (1 / 5.3, None), (1 / 9.9, None), (1 / 155, None), (1 / 1400, None)])
def test_the_ratio_is_a_number_of_shares_or_nothing(seen, ratio):
    assert _ratio(*((ago, 100.0 * seen, 100.0) for ago in (10, 40, 90))) == ratio


@pytest.mark.parametrize("kind,told", [
    ("S-Sale", True), ("P-Purchase", True), ("F-InKind", True), ("S-Sale+OE", True), ("S-Sale+DIS", True),
    ("M-Exempt", False), ("A-Award", False), ("G-Gift", False), ("X-InTheMoney", False), ("C-Conversion", False)])
def test_only_a_market_price_tells_the_ratio(kind, told):
    assert _ratio((10, 100.0, 10.0), (40, 100.0, 10.0), kind=kind) == (10.0 if told else None)


def test_every_trade_day_has_one_vote():
    days = [(ago, 100.0, 10.0) for ago in (30, 60, 90)]
    assert _ratio(*[(50, 100.0, 20.0)] * 30, *days) == 10.0, "thirty tax lines of one day"
    assert _ratio(*[(10, 100.0, 10.0)] * 2, (10, 100.0, 1000.0)) == 10.0, "a typing error"
    # Two kinds of line side by side, some priced like the US share: nobody knows which counts what.
    assert _ratio(*days, (40, 100.0, 100.0), (50, 100.0, 100.0)) is None
    assert _ratio(*[(ago, 100.0, 100.0) for ago in (30, 60, 90)], (40, 100.0, 10.0), (50, 100.0, 10.0)) is None


@pytest.mark.parametrize("old,new", [(1, 3), (2, 10), (1, 8), (10, 50), (10, 1)])
def test_a_split_at_home_that_the_us_share_does_not_follow_is_seen_at_the_first_sale(monkeypatch, old, new):
    """Japanese and Hong Kong companies split their shares and let the US share stand for more of them
    (Toyota in 2021: two, then ten). No price of FMP's shows it. Twenty sale days said two and the next
    six said ten: for months the chairman's new shares read five times too high."""
    before = [(40 + 10 * n, 100.0 / old, 100.0) for n in range(20)]
    for after in (1, 2, 6):         # the newest line first, as FMP sends them
        fmp = _Adr([*((3 * n + 1, 100.0 / new, 100.0) for n in range(after)), *before])
        page, reports, degraded, _ = _pat_everywhere(monkeypatch, fmp)
        assert page is None and reports == [(None, "—")] * 2 and degraded == []
    # The same odd day among the older ones is somebody's mistake.
    assert _ratio(*((ago, 100.0, filed) for ago, filed, _ in before), (35, 100.0, 100.0 / new),
                  (30, 100.0, 100.0 / old)) == old


@pytest.mark.parametrize("jump,ratio", [(1.25, 10.0), (0.8, 10.0), (4 / 3, None), (0.75, None)])
def test_the_newest_sale_may_be_of_a_day_the_stock_jumped(jump, ratio):
    """Shares withheld at the close before a day of +25% emptied the whole list until the next sale. A
    4-for-3 split at home still shows."""
    newest = (5, 100.0 * jump, 10.0)
    assert _ratio(newest, *((ago, 100.0, 10.0) for ago in (30, 60))) == ratio
    # It is the only day with that much room.
    assert _ratio((5, 100.0, 10.0), (30, *newest[1:]), (60, 100.0, 10.0)) is None
    # Two in a row are no jump: for a year of sales after a 5-for-4 at home, 12.5 would have read ten.
    older = [(ago, 100.0, 10.0) for ago in range(30, 330, 15)]
    assert _ratio(newest, *older) == ratio and _ratio(newest, (12, *newest[1:]), *older) is None


def test_an_earlier_reading_holds_until_a_line_says_otherwise():
    lines = [(ago, 100.0, 10.0) for ago in (10, 40, 90)]
    assert [_ratio(*lines, expected=was) for was in (10.0, 1.0, 2.0, None)] == [10.0, None, None, 10.0]
    assert [_ratio(expected=was) for was in (10.0, 1.0, None)] == [10.0, 1.0, None]
    assert _ratio((10, 100.0, 62.0), expected=10.0) is None


def test_a_part_of_a_share_needs_three_trade_days():
    """A price in another currency can look like a half or a fifth, and the amounts would be too high."""
    days = [(ago, 50.0, 100.0) for ago in (10, 40, 90)]
    assert (_ratio(*days), _ratio(*days[:2]), _ratio(*days[:2] * 9)) == (0.5, None, None)
    assert _ratio(*((ago, 51.5, 100.0) for ago in (10, 40, 90))) is None


def test_a_line_from_before_the_last_year_tells_nothing():
    assert _ratio((400, 100.0, 10.0)) is None and _ratio((400, 100.0, 50.0), (10, 100.0, 10.0)) == 10.0


@pytest.mark.parametrize("junk", [None, "", 0.0, -5.0, NAN, INF, "x", True])
def test_a_price_that_is_none_tells_nothing(junk):
    assert _ratio((10, 100.0, junk)) is None and _ratio((10, junk, 10.0)) is None
    assert _ratio((10, 100.0, junk), (20, 100.0, 10.0)) == 10.0
    assert common.read_ads_ratio(junk, common.close_lookup(()), None, None) is None


@pytest.mark.parametrize("premium", [0.97, 1.03, 1.09, 1.2, 1.25, 1 / 31])
def test_tsmcs_us_share_is_five_shares_whatever_it_costs(premium):
    """It cost 3% to over 20% more than five shares in Taipei during 2026: read from the prices it
    would be five, six or nothing. Nor do Taiwan dollars change it."""
    lines = [(ago, 500.0 * premium, 100.0) for ago in (10, 40, 90)]
    assert _ratio(*lines, symbol="TSM") == _ratio(*lines, symbol=" tsm ") == 5.0
    assert _ratio(symbol="TSM") == 5.0
    # Somebody whose lines are priced like the US share may have counted US shares.
    assert _ratio(*((ago, 100.0, 100.0) for ago in (10, 40)), symbol="TSM") is None
    assert _ratio(*lines, (50, 100.0, 100.0), symbol="TSM") == 5.0
    assert _ratio(*lines, (50, 100.0, 100.0), (60, 100.0, 100.0), symbol="TSM") is None
    # The number written down ends with a split in Taipei, or of the US share alone.
    for now in (50.0, 10.0, 2.5):
        assert _ratio(*lines, (5, 500.0 * max(premium, 0.97), 500.0 / now), symbol="TSM") is None


@pytest.mark.parametrize("split", [2.0, 5.0, 10.0])
def test_tsmcs_five_ends_with_a_split_of_its_us_share(monkeypatch, split):
    """After a 5-for-1 the US share is one share. With the old five the founder's $160M read $32M."""
    written = _day(100)
    monkeypatch.setitem(common._ADS_KNOWN, "ACME", (5.0, written))
    after = [(ago, 500.0 / split, 100.0) for ago in (10, 40, 90)]
    for day, told in ((_day(95), None if split == 2.0 else 5.0 / split), (written, None), (_day(200), None)):
        assert _ratio(*after, splits=[_split_row(day, split)], symbol="ACME") == told, "a number in use, or none"
        assert _ratio(splits=[_split_row(day, split)], symbol="ACME") == (None if day > written else 5.0)
    # On the morning of the split a stored page knows nothing of it. The lines do.
    assert _ratio(*after, symbol="ACME", expected=5.0) is None
    people, *_ = _with_the_real_looks(monkeypatch, _Unusual(split, adr=True))
    assert people == {}
    # A number written down needs no price. Without a history nobody looks for that split either.
    async def down(*a, **k): raise FMPUnavailableException("503")

    fmp = _Unusual(split, adr=True)
    fmp.get_historical_prices = down
    assert _with_the_real_looks(monkeypatch, fmp)[0] == {}


def test_the_page_and_the_report_both_say_whose_ratio_they_ask_for(monkeypatch):
    monkeypatch.setitem(common._ADS_KNOWN, "ACME", (5.0, _day(0)))
    fmp = _Adr()
    page, reports, *_ = _pat_everywhere(monkeypatch, fmp)
    assert page == (1.6, 160.0) and reports == [(1.6, "$160.0M")] * 2
    # Without a quote nobody knows that it is an ADR, but of one written down here.
    async def down(t): raise FMPUnavailableException("503")

    fmp.get_stock_price_quote = down
    assert _with_the_real_looks(monkeypatch, fmp)[0] == {"Pat": (1.6, 0.0)}
    monkeypatch.delitem(common._ADS_KNOWN, "ACME")
    assert _with_the_real_looks(monkeypatch, fmp)[0] == {"Pat": (8.0, 0.0)}


#: (ordinary shares, US shares) in millions: the companies' own count in their papers of 2026, beside the one
#: FMP's market value of January 1, 2027 stands for. UMC's: its profit of Q3 2026 over that per share.
#: Lufax's: the one in FMP's float row, because its market value still stood for the US shares of before.
COUNTED = {
    "ASX": (4_447.0, 2_207.6), "HMC": (3_892.6, 1_297.7), "ITUB": (11_022.3, 11_022.0),
    "MFG": (2_489.8, 12_189.8), "MUFG": (11_867.7, 11_349.4), "NIO": (2_501.2, 2_405.5),
    "NTES": (3_192.1, 638.7), "PDD": (5_693.6, 1_423.4), "TAK": (1_579.8, 3_178.2),
    "TCOM": (629.7, 656.1), "UMC": (12_447.0, 2_494.4), "LU": (1_733.4, 86.67)}


def test_every_number_written_down_fits_the_companys_own_count():
    """The cover of Mizuho's annual report says that its US share is two shares, as it was until
    October 2020. Two would have made every amount ten times too low: it is a fifth of one."""
    assert set(common._ADS_KNOWN) == {"TSM", *COUNTED}, "a new one needs its evidence here"
    for symbol, (ordinary, us) in COUNTED.items():
        assert _ratio(symbol=symbol) == pytest.approx(ordinary / us, rel=0.06), symbol


@pytest.mark.parametrize("symbol,price,count,held,dollars,percent", [
    # Seiji Imai: at the Tokyo close of December 30, 2026 (7,630 yen, 162.4 a dollar) $2.33M.
    ("MFG", 9.21, 12_189_811_788, 49_688, 2.288132, 0.002),
    ("TAK", 21.56, 3_178_170_977, 70_200, 3.027024, 0.0044),
    ("HMC", 35.50, 1_297_672_335, 487_834, 5.772702, 0.0125),
    ("ASX", 30.53, 2_207_573_634, 15_598_000, 238.10347, 0.3533),
    ("MUFG", 18.78, 11_349_423_579, 477_762, 8.97237, 0.0042)])
def test_the_largest_insiders_of_those_companies(monkeypatch, symbol, price, count, held, dollars, percent):
    """Nobody there files a market price of an ordinary share: their lists were empty on January 1, 2027."""
    fmp = _Adr(price=price, count=count, held=held)
    assert _with_the_real_looks(monkeypatch, fmp)[0] == {}
    monkeypatch.setitem(common._ADS_KNOWN, "ACME", common._ADS_KNOWN[symbol])
    page, reports, degraded, _ = _pat_everywhere(monkeypatch, fmp)
    assert page == (pytest.approx(percent, abs=6e-5), pytest.approx(dollars, abs=2e-6)) and degraded == []
    assert reports == [(pytest.approx(percent, abs=6e-5), C._format_currency_short(dollars * 1e6))] * 2


def _filing(who, ago, before, owned, kind="S-Sale", **more):
    """A Form 4 of ``ago`` days ago that took ``who`` from ``before`` shares to ``owned``, without a price."""
    return {**_filed(who, _day(ago), owned, 0.0, "Vice President", kind), "securitiesTransacted": abs(owned - before),
            "acquisitionOrDisposition": "A" if owned > before else "D", **more}


#: Sumitomo Mitsui's shares split 2-for-1 on October 1, 2026, its US share did not. What the five who filed next
#: had left in July, had before they sold in November, and had after that.
FIVE = [("Nagata", 55_134, 110_268, 64_268), ("Takamatsu", 59_115, 118_230, 96_230), ("Samejima", 72_384, 144_768, 104_768),
        ("Kobayashi", 91_989, 183_978, 171_978), ("Ito", 89_752, 179_504, 119_504)]


@pytest.mark.parametrize("split", [2, 3, 5, 10])
def test_a_split_at_home_ends_a_number_written_down(monkeypatch, split):
    """Nobody files a price, so only what people hold tells that one US share has become more shares. With
    the old number whoever files next would read so many times too high."""
    monkeypatch.setitem(common._ADS_KNOWN, "ACME", (5.0, _day(100)))
    fmp = _Adr()
    for who, left, before, after in FIVE:
        fmp.trades.append(_filing(who, 150, left + 9_000, left))
    people = _with_the_real_looks(monkeypatch, fmp)[0]
    assert people["Pat"] == (1.6, 160.0) and len(people) == 6
    yesterday = _with_the_real_looks(monkeypatch, fmp)[-1]
    # The first of them is enough, whoever it is.
    for who, left, before, after in FIVE:
        fmp.trades.insert(0, _filing(who, 5, left * split, left * split - (before - after)))
        page, reports, degraded, _ = _pat_everywhere(monkeypatch, fmp)
        assert page is None and reports == [(None, "—")] * 2 and degraded == []
        # Nor does a report take the number from a page of the evening before.
        assert _in_the_report(_report(monkeypatch, fmp, yesterday, adr=True))["Pat"][1:] == (None, "—")
        fmp.trades.pop(0)
    assert _with_the_real_looks(monkeypatch, fmp)[0] == people


def test_who_files_once_a_year_shows_it_too(monkeypatch):
    """The filing of a year ago has left the page's twelve months, and the split is seen only beside it."""
    monkeypatch.setitem(common._ADS_KNOWN, "ACME", (5.0, _day(200)))
    fmp = _Adr()
    (pat,) = fmp.trades
    for now, page, report in ((1_000, (1.6, 160.0), "$160.0M"), (3_000, None, "—")):
        fmp.trades = [_filing("Kudo", 2, now, now + 500, "A-Award"), pat, _filing("Kudo", 370, 400, 1_000, "A-Award")]
        seen, reports, degraded, _ = _pat_everywhere(monkeypatch, fmp)
        assert seen == page and [value for _, value in reports] == [report] * 2 and degraded == []


@pytest.mark.parametrize("filings,holds", [
    ([("Ann", 50, 1_000, 900), ("Ann", 20, 900, 700)], True),
    ([("Ann", 50, 1_000, 900), ("Ann", 20, 2_700, 700)], False),
    ([("Ann", 150, 1_000, 900), ("Ann", 20, 2_700, 700)], False),
    # Bought in between, as far as the filing says: 900 and 1,800 more.
    ([("Ann", 50, 1_000, 900), ("Ann", 20, 900, 2_700)], True),
    ([("Ann", 50, 1_000, 900), ("Ann", 20, 2_701, 700)], True),
    ([("Ann", 50, 1_000, 900), ("Ann", 20, 1_350, 700)], True),
    ([("Ann", 50, 1_000, 900), ("Ann", 20, 9_900, 700)], True),
    ([("Ann", 50, 1_000, 900), ("Ann", 20, 300, 100)], True),
    ([("Ann", 50, 1_000, 0), ("Ann", 20, 2_700, 700)], True),
    # Somebody else's, those of a trust, and another class.
    ([("Ann", 50, 1_000, 900), ("Bob", 20, 2_700, 700)], True),
    ([("Ann", 50, 1_000, 900, "I"), ("Ann", 20, 2_700, 700, "I")], True),
    ([("Ann", 50, 1_000, 900, "D"), ("Ann", 20, 2_700, 700, "I")], True),
    ([("Ann", 50, 1_000, 900, "D", "Class A Common Stock"), ("Ann", 20, 2_700, 700, "D", "Class B Common Stock")], True),
    ([("Ann", 50, 1_000, 900, "D", "American Depositary Shares"), ("Ann", 20, 2_700, 700, "D", "American Depositary Shares")], True),
    # Two lines that name nobody may be two people.
    ([("", 50, 1_000, 900), ("", 20, 2_700, 700)], True),
    # The day's lines in any order: one of them goes on from where the last filing ended.
    ([("Ann", 50, 1_000, 900), ("Ann", 20, 2_700, 700), ("Ann", 20, 900, 2_700)], True),
    # From before the number was looked up: it is in it. So it is for who files for the first time since.
    ([("Ann", 190, 1_000, 900), ("Ann", 150, 2_700, 700)], True),
    ([("Ann", 190, 1_000, 900), ("Ann", 150, 2_700, 700), ("Bob", 180, 500, 400), ("Bob", 20, 1_200, 1_100)], True),
    ([("Ann", 190, 1_000, 900), ("Ann", 150, 2_700, 700), ("Bob", 180, 500, 400), ("Bob", 20, 800, 700)], False),
    ([("Ann", 190, 1_000, 900), ("Ann", 150, 2_700, 700), ("Ann", 20, 1_400, 700)], False)])
def test_only_a_split_makes_a_holding_grow_without_a_trade(monkeypatch, filings, holds):
    monkeypatch.setitem(common._ADS_KNOWN, "ACME", (5.0, _day(100)))
    rows = [_filing(who, ago, before, owned, **dict(zip(("directOrIndirect", "securityName"), more)))
            for who, ago, before, owned, *more in filings]
    for feed in (rows, rows[::-1]):
        for expected in (None, 5.0):
            assert common.read_ads_ratio(feed, common.close_lookup(()), (), "ACME", expected) == (5.0 if holds else None)
        # Where the prices tell the number, they tell of a split too.
        assert common.read_ads_ratio(feed, common.close_lookup(()), (), "ELSE", 5.0) == 5.0


@pytest.mark.parametrize("junk", [None, "", "x", -5.0, NAN, INF, True, {}, []])
def test_a_filing_with_gaps_ends_no_number(monkeypatch, junk):
    monkeypatch.setitem(common._ADS_KNOWN, "ACME", (5.0, _day(100)))
    good = [_filing("Ann", 50, 1_000, 900), _filing("Ann", 20, 900, 700)]
    for field in ("securitiesOwned", "securitiesTransacted", "directOrIndirect", "acquisitionOrDisposition",
                  "reportingName", "securityName", "filingDate"):
        for rows in ([{**good[0], field: junk}, good[1]], [good[0], {**good[1], field: junk}], [junk, *good], junk):
            assert common.read_ads_ratio(rows, common.close_lookup(()), (), "ACME") == 5.0, field


def test_a_number_that_has_ended_is_not_one_share_each_either(monkeypatch, caplog):
    """Without the quote nobody knows whether a company is an ADR, and one share each holds unless the filings
    say otherwise. Of a company written down it is known."""
    monkeypatch.setitem(common._ADS_KNOWN, "ACME", (5.0, _day(100)))
    for expected in (None, 1.0, 5.0):
        caplog.clear()
        with caplog.at_level("INFO", logger=common.logger.name):
            assert _ratio(splits=[_split_row(_day(50), 2.0)], symbol="ACME", expected=expected) is None
        assert [r.levelname for r in caplog.records if "insider-ads-ratio" in r.message] == ["WARNING"]
    assert _ratio(splits=[_split_row(_day(150), 2.0)], symbol="ACME", expected=1.0) == 5.0


@pytest.mark.parametrize("ratio", [10.0, 2.0, 0.5, 0.1])
def test_a_split_is_no_ratio_of_an_adr(monkeypatch, ratio):
    """Sue sold before it at the old price, which is off its close as at an ADR. Here it is a split:
    the old shares are restated, and nobody asks what a US share stands for."""
    def never(*a, **k): raise AssertionError("not an ADR")

    monkeypatch.setattr(hs, "read_ads_ratio", never)
    monkeypatch.setattr(C, "read_ads_ratio", never)
    fmp = _Unusual(ratio)
    people, *_, degraded, page = _with_the_real_looks(monkeypatch, fmp)
    assert people == {"Pat": (8.0, 800.0), "Ann": (8.0, 800.0), "Sue": (1.0, 100.0)} and degraded == []
    assert (page.ownership_detail.is_adr, page.ownership_detail.ads_ratio) == (False, 1.0)
    for held in (page, None):
        told = _in_the_report(_report(monkeypatch, fmp, held))
        assert {who: told[who][1:] for who in told} == {
            "Pat": (pytest.approx(8.0), "$800.0M"), "Ann": (pytest.approx(8.0), "$800.0M"),
            "Sue": (pytest.approx(1.0), "$100.0M")}


@pytest.mark.parametrize("grown", [1.0, 1.25])
@pytest.mark.parametrize("ratio", [10.0, 2.0, 0.5, 0.1])
def test_a_split_of_an_adr_is_no_ratio_either(monkeypatch, ratio, grown):
    """One US share is one share, and both split. Sue's old price beside today's closes reads like ten
    shares each after a 1-for-10. The split is known, so her line says nothing; one from after it does,
    be it of the split's own day."""
    fmp = _Unusual(ratio, grown=grown, adr=True)
    people, inst, largest, degraded, page = _with_the_real_looks(monkeypatch, fmp)
    assert people == {} and page.ownership_detail.ads_ratio is None and degraded == []
    # The report reads the ratio again. It knows that split from the page, and nothing to restate for it.
    assert page.ownership_detail.share_splits == [] and page.ownership_detail.ads_splits
    told = _in_the_report(_report(monkeypatch, fmp, page, adr=True))
    assert told["Pat"] == ("8.0M", None, "—") and told["Ann"][1:] == (None, "—")
    fmp.trades.append(_filed("Later Lou", str(fmp.first), 1_000_000 * ratio, fmp.now, "General Counsel"))
    people, *also, degraded, page = _with_the_real_looks(monkeypatch, fmp)
    assert (people["Ann"], people["Lou"]) == ((8.0 / grown, 800.0), (1.0 / grown, 100.0)) and degraded == []
    # Nobody's ordinary shares are restated: Pat's stay those of before the split, as they were filed.
    assert people.get("Pat", (0.8 / grown, 80.0)) == (
        pytest.approx(8.0 / ratio / grown), pytest.approx(800.0 / ratio))
    # FMP's percentages of its 13F holders stay around a split of an ADR, as they did.
    assert (inst, largest) == tuple(also) == (70.0, 9.0)
    ann = [_in_the_report(_report(monkeypatch, fmp, held, adr=True))["Ann"][1:] for held in (page, None)]
    # A report never looks for an ADR's splits. Without the page's answer it has two prices, and no ratio.
    assert ann == [(pytest.approx(8.0 / grown), "$800.0M"), (None, "—")]


def test_an_adrs_split_of_today_that_no_second_figure_confirms_is_not_kept(monkeypatch):
    """The company's count is still the old one and no 13F holder is listed: the insiders' count may not
    have split yet. As at any other company, the next opening asks again."""
    for adr in (True, False):
        fmp = _Unusual(10.0, days=0, filers=0, adr=adr, late=("count",))
        assert _with_the_real_looks(monkeypatch, fmp)[3] == ["Insider share basis"], adr


@pytest.mark.parametrize("ratio", [10, 4])
def test_a_us_share_that_becomes_more_shares_changes_nobodys_stake(monkeypatch, ratio):
    """A company whose US share got too cheap makes it stand for ten shares instead of one. FMP shows
    a 1-for-10 split, and the 13F day's count is ten times today's: nobody at home has fewer shares."""
    fmp = _Unusual(1 / ratio, adr=True)
    fmp.trades = [t for t in fmp.trades if "Ann" not in t["reportingName"]]
    fmp.trades.append(_filed("Later Lou", str(fmp.session), 1_000_000, 100.0, "General Counsel"))
    for page, reports, degraded, answer in [_pat_everywhere(monkeypatch, fmp)]:
        assert page == (8.0, 800.0) and reports == [(pytest.approx(8.0), "$800.0M")] * 2 and degraded == []
        assert answer.ownership_detail.ads_ratio == ratio
        assert answer.ownership_detail.percent_base == pytest.approx(100e6)


@pytest.mark.parametrize("unpriced", [False, True])
@pytest.mark.parametrize("ratio", [10.0, 1.0, None])
def test_a_ratio_read_while_the_look_for_a_split_failed_is_not_kept(monkeypatch, ratio, unpriced):
    """A split nobody could look for reads like a ratio of ten, or hides it. The page is shown, and the
    next opening asks again."""
    async def lost(*a): return None

    monkeypatch.setattr(CorporateActionsService, "get_running_split_rows", lost)
    fmp = _Adr([(20, 100.0 / ratio, 100.0)] if ratio else [])
    fmp.trades += _lines([(10, 0.0, 0)], who="Nopriced Ned") if unpriced else []
    people, *_, degraded, page = _with_the_real_looks(monkeypatch, fmp)
    assert people.get("Pat") == ((8.0 / ratio, 800.0 / ratio) if ratio else None)
    assert degraded == ["Insider share basis"]


def _look_lost(fmp):
    """FMP does not send the closes as they traded: nobody can look for a split."""
    async def down(*a, **k): raise FMPUnavailableException("503")

    fmp.get_historical_prices_non_split_adjusted = down
    return fmp


def _held_back(out):
    return "share_splits:unconfirmed" in out.degraded_sections


@pytest.mark.parametrize("sign", ["both", "count", "price", "neither"])
@pytest.mark.parametrize("stood,ratio,home,sold", [
    (1, 0.1, False, False), (1, 0.25, False, True), (10, 5.0, False, False), (1, 0.1, True, False),
    (10, 5.0, True, False)])
def test_a_split_nobody_could_look_for_gives_no_figure(monkeypatch, stood, ratio, home, sold, sign):
    """The US share, which ``stood`` for one share, comes to stand for ten, or both split 1-for-10
    (``home``), and FMP does not answer the look for it. Filed prices from before read ten to one either
    way: 8% of the company stood at 0.8% in the paid report, for every buyer of the day. The company's
    count gives it away, or the price its 13F filers used. Either can be missing or days late, and
    with ``neither`` nobody can say that there was none."""
    fmp = _look_lost(_Unusual(ratio, adr=True, filers=0 if sign in ("count", "neither") else 4,
                              late=("count",) if sign in ("price", "neither") else ()))
    fmp.trades = [{**t, "price": t["price"] / stood} for t in fmp.trades if "Ann" not in t["reportingName"] or home]
    if sold:
        fmp.trades.append(_filed("Later Lou", str(fmp.session), 1_000_000, 100.0, "General Counsel"))
    people, *_, degraded, page = _with_the_real_looks(monkeypatch, fmp)
    assert people == {} and "Insider share basis" in degraded
    assert page.ownership_detail.ads_ratio is page.ownership_detail.percent_base is None
    out = _report(monkeypatch, fmp, page, adr=True)
    assert _in_the_report(out)["Pat"] == ("8.0M", None, "—")
    # A dash is right for every buyer. At some stocks the look may fail on every build, and a report
    # that is its buyer's alone is written and paid for anew each time.
    assert not _held_back(out)


@pytest.mark.parametrize("stored", [False, True])
@pytest.mark.parametrize("lost", ["get_historical_prices", "get_insider_trades_since"])
def test_a_page_that_lost_more_than_the_look_hands_no_all_clear_to_the_report(monkeypatch, lost, stored):
    """One outage took its price history too, or its insiders' rows. It had no ratio of its own to doubt,
    and told the report that nothing had split. That one read ten to one from a price of before both
    shares split 1-for-10: Ann's 8% stood at 0.8%. Without a history nobody looks at the running quarter
    at all, whatever is ``stored`` of the quarters before it."""
    async def down(*a, **k): raise FMPUnavailableException("503")
    async def none_found(*a, **k): return []

    if stored:
        monkeypatch.setattr(CorporateActionsService, "get_split_rows", none_found)
    fmp = _look_lost(_Unusual(0.1, adr=True))
    setattr(fmp, lost, down)
    people, *_, page = _with_the_real_looks(monkeypatch, fmp)
    told = _in_the_report(_report(monkeypatch, _Unusual(0.1, adr=True), page, adr=True))
    assert people == {} and (told["Pat"], told["Ann"]) == (("8.0M", None, "—"), ("800K", None, "—"))


@pytest.mark.parametrize("lines,price,count,held,told", [
    (TOYOTA, 222.43, 1_178_887_740, 24_459_830, (0.2075, 544.059999)), (SONY, 26.39, 5_872_000_000, 663_130, (0.0113, 17.500001))])
def test_a_failed_look_alone_blanks_no_adr(monkeypatch, lines, price, count, held, told):
    """It can fail for a moment, and at some stocks on every build."""
    fmp = _look_lost(_Adr(lines, price, count, held))
    people, *_, degraded, page = _with_the_real_looks(monkeypatch, fmp)
    assert people["Pat"] == told and "Insider share basis" in degraded
    out = _report(monkeypatch, fmp, page, adr=True)
    assert _in_the_report(out)["Pat"][1] == pytest.approx(told[0], abs=5.1e-5) and not _held_back(out)
    # But where the quote counts other shares than the history, by no split with a name.
    fmp.quote.update(price=price * 1.37, previousClose=price * 1.37, marketCap=price * 1.37 * count)
    assert _with_the_real_looks(monkeypatch, fmp)[0] == {}


def test_a_split_that_one_look_found_explains_the_count(monkeypatch):
    """The look at the two years before failed. The one at the running quarter found the 1-for-10, and
    beside it the company's count and the filers' price say that there was no other."""
    async def lost(*a, **k): return None

    monkeypatch.setattr(CorporateActionsService, "get_split_rows", lost)
    fmp = _Unusual(0.1, adr=True, days=3)
    fmp.trades.append(_filed("Later Lou", str(fmp.session), 100_000, 1000.0, "General Counsel"))
    people, *_, degraded, page = _with_the_real_looks(monkeypatch, fmp)
    assert page.ownership_detail.ads_splits and "Insider share basis" in degraded
    assert (people["Ann"], people["Lou"]) == ((8.0, 800.0), (1.0, 100.0))


def test_a_split_from_before_the_13f_day_is_in_both_counts(monkeypatch):
    """The look at the two years before found it, the one at the running quarter failed. The 13F
    filers and the company both count the shares of after it: nothing is left to explain."""
    async def older(*a, **k): return [{"date": _day(200), "numerator": 5, "denominator": 1}]

    monkeypatch.setattr(CorporateActionsService, "get_split_rows", older)
    fmp = _look_lost(_Adr(TOYOTA, price=222.43, count=1_178_887_740, held=24_459_830))
    people, *_, degraded, page = _with_the_real_looks(monkeypatch, fmp)
    assert page.ownership_detail.ads_splits and "Insider share basis" in degraded
    assert people["Pat"] == (0.2075, 544.059999)


def test_a_report_beside_a_page_without_a_quote_reads_the_ratio_itself(monkeypatch):
    """The quote says whether it is an ADR. Without one the page does not know, and is not kept."""
    async def down(t): raise FMPUnavailableException("503")

    fmp = _Adr(TOYOTA, price=222.43, count=1_178_887_740, held=24_459_830)
    fmp.get_stock_price_quote = down
    people, *_, degraded, page = _with_the_real_looks(monkeypatch, fmp)
    assert page.ownership_detail.is_adr is None and "Quote" in degraded
    assert people == {}, "it read 2.0748%: filed prices a tenth of the closes are no US company's"
    assert _in_the_report(_report(monkeypatch, fmp, page, adr=True))["Pat"] == (
        "24.5M", pytest.approx(0.207482, abs=1e-6), "$544.1M")
    # No filed price speaks against it: as before, whether it is an ADR or not.
    for lines in (SONY, []):
        other = _Adr(lines, price=26.39, count=5_872_000_000, held=663_130)
        other.get_stock_price_quote = down
        people, *_, page = _with_the_real_looks(monkeypatch, other)
        assert people["Pat"] == (0.0113, 0.0)
        # The report's own profile knows that it is one, and no sale tells its ratio.
        told = _in_the_report(_report(monkeypatch, other, page, adr=True))["Pat"]
        assert told == (("663K", pytest.approx(0.011293, abs=1e-6), "$17.5M") if lines else ("663K", None, "—"))
    # Sue's sale of before a split that the looks found says nothing either.
    split = _Unusual(10.0)
    split.get_stock_price_quote = down
    assert _with_the_real_looks(monkeypatch, split)[0]["Pat"] == (8.0, 0.0)


@pytest.mark.parametrize("look", [True, False])
@pytest.mark.parametrize("lines,price,count,held,told", [
    (TOYOTA, 222.43, 1_178_887_740, 24_459_830, ("24.5M", pytest.approx(0.207482, abs=1e-6), "$544.1M")),
    (SONY, 26.39, 5_872_000_000, 663_130, ("663K", pytest.approx(0.011293, abs=1e-6), "$17.5M"))])
def test_a_report_beside_a_page_without_prices_reads_the_ratio_itself(
        monkeypatch, lines, price, count, held, told, look):
    """A page whose price history did not load can read no ratio, nor ask the price of the 13F day. That
    says nothing about the company, whose count is still that of the 13F day."""
    async def down(*a, **k): raise FMPUnavailableException("503")

    fmp = _Adr(lines, price, count, held) if look else _look_lost(_Adr(lines, price, count, held))
    fmp.get_historical_prices = down
    people, *_, degraded, page = _with_the_real_looks(monkeypatch, fmp)
    assert people == {} and "Historical prices" in degraded
    assert _in_the_report(_report(monkeypatch, _Adr(lines, price, count, held), page, adr=True))["Pat"] == told


@pytest.mark.parametrize("old,new,split", [
    (1, 10, 0.1), (1, 4, 0.25), (10, 2, 5.0), (5, 1, 5.0),      # the US share stands for another number
    (1, 1, 10.0), (10, 10, 10.0), (10, 10, 0.5)])               # it still does not: both shares split
def test_a_page_of_the_evening_before_gives_no_old_ratio_to_the_report(monkeypatch, old, new, split):
    """Overnight a US share of $100 comes to stand for ten shares instead of one, and costs $1,000. With
    the stored page's "one" the founder's $800M read $8.0B in the paid report, for every buyer of the
    day. Or both shares split: then the old number is right and his old count is not."""
    filed = [(ago, 100.0 / old, 100.0) for ago in (20, 50, 90)]
    page = _with_the_real_looks(monkeypatch, _Adr(filed))[-1]
    assert page.ownership_detail.ads_ratio == old
    same_day = _in_the_report(_report(monkeypatch, _Adr(filed), page, adr=True))["Pat"]
    assert same_day == ("8.0M", pytest.approx(8.0 / old), C._format_currency_short(800e6 / old))
    morning = _Adr([(ago, price, 100.0 / split) for ago, price, _ in filed], 100.0 / split, 100e6 * split)
    out = _report(monkeypatch, morning, page, adr=True)
    assert _in_the_report(out)["Pat"] == ("8.0M", None, "—") and _held_back(out)
    # No line of its own says otherwise: the stored number stands, for this buyer alone.
    morning.trades = morning.trades[:1]
    assert _held_back(_report(monkeypatch, morning, page, adr=True))
    assert not _held_back(_report(monkeypatch, _Adr(filed), page, adr=True))


def test_a_stored_page_hands_its_ratio_to_the_report(monkeypatch):
    """The detail is not sent to the app, so the row of the 24 hours carries it beside the answer. The
    day's filings have changed since; page and report still agree."""
    fmp = _Adr([(ago, 10.0, 100.0) for ago in (20, 50, 90)])
    page = _with_the_real_looks(monkeypatch, fmp)[-1]
    store = _FakeSupabase()
    _wired(fmp, store)._upsert_supabase_cache_safe("ACME", page)
    row = {"response_json": json.loads(json.dumps(store.upserts[0]["response_json"])),
           "cached_at": datetime.now(timezone.utc).isoformat()}
    stored = _wired(fmp, _FakeSupabase(row))._check_supabase_cache("ACME")
    assert (stored.ownership_detail.is_adr, stored.ownership_detail.ads_ratio) == (True, 10.0)
    fmp.trades = fmp.trades[:1]
    assert _in_the_report(_report(monkeypatch, fmp, stored, adr=True))["Pat"][1:] == (pytest.approx(0.8), "$80.0M")


@pytest.mark.parametrize("filed,percent,ratio,told", [
    (60_000_000, 6.0, 10.0, ("5%+ Owner", "60.0M", 6.0, 6.0, "$600.0M")),
    # 6% if it counted US shares. Or 6% of a share class with a tenth of the company.
    (6_000_000, 6.0, 10.0, ("Shareholder", "6.0M", None, None, "—")),
    # At two to one a class of half the company is nothing rare: this read 120.0M, 12% and $6.0B.
    (12_000_000, 12.0, 2.0, ("5%+ Owner", "12.0M", None, None, "—")),
    # The founder holds all of class B, a fifth of the company: this read 100% of it.
    (100_000_000, 100.0, 5.0, ("10% Owner", "100.0M", None, None, "—")),
    (8_000_000, 8.0, 0.5, ("5%+ Owner", "8.0M", None, None, "—")),
    # More than the 50M shares there are, but not when it counts US shares, of half a share each.
    (60_000_000, 60.0, 0.5, ("10% Owner", "60.0M", None, None, "—")),
    # A percent that fits neither is an old one, or a class's. 30M US shares filed as 48% read 3% and
    # $300M for the 30% and $3.0B they are. Nor is a filing without one a proof of what it counts.
    (30_000_000, 48.0, 10.0, ("Shareholder", "30.0M", None, None, "—")),
    (60_000_000, 25.0, 10.0, ("5%+ Owner", "60.0M", None, None, "—")),
    (60_000_000, None, 10.0, ("5%+ Owner", "60.0M", None, None, "—")),
    # At one to one there is nothing to mistake, as at any other company.
    (12_000_000, 24.0, 1.0, ("10% Owner", "12.0M", None, 12.0, "$1.2B")),
    # Nobody knows the ratio: what the filing itself says, and no value.
    (6_000_000, 6.0, None, ("5%+ Owner", "6.0M", 6.0, None, "—"))])
@pytest.mark.parametrize("listed", [False, True])
def test_a_13g_whose_percent_fits_only_us_shares_gives_no_figure(filed, percent, ratio, told, listed):
    """100M US shares at $100. Nothing in such a filing says which shares it counts, or that its percent
    is that of one class: the count stands as filed. Also for the founder the officers' list knows with a
    small balance of their own."""
    roster = [_r("Ann Lee", "officer: Chief Executive Officer", 2_000_000)]
    roster += [_r("Pat Founder", "director", 1_000)] if listed else []
    people = C._build_key_management(
        roster, {"ceo": "Ann Lee"}, 100.0, beneficial_owners=[_f("Pat Founder", filed, percent)],
        shares_outstanding=100e6, symbol="ACME", today=date(2026, 12, 31), company_shares=100e6,
        ads_ratio=ratio)
    (pat,) = people["top_holders"]
    figures = ("ownership", "percent_ownership", "percent_owned", "ownership_value")
    assert tuple(pat[name] for name in figures) == told[1:]
    assert pat["title"] == ("director" if listed else told[0])
    # Nor is the insight handed a dash for a figure.
    unsure = f"Pat Founder holds ({told[1]} shares), but the share of the company is not certain"
    assert (unsure in _anchor(people)) == (told[2:4] == (None, None)) and "(—)" not in _anchor(people)


@pytest.mark.parametrize("own", [None, 1_000, 40_000_000])
@pytest.mark.parametrize("pat,count", [((30_000_000, 30.0), "30.0M"), ((51_000_000, None), "51.0M")])
def test_beside_a_filing_that_does_not_show_what_it_counts_nobody_leads(pat, count, own):
    """Pat's 30M US shares are 30% of the company. Read as ordinary ones, 3%. Without a figure the
    founder fell off the card behind three holders of 5% to 6%, and one of those was introduced to the
    insight as the dominant holder. So did one whose ``own`` balance, in ordinary shares, is a larger
    number: 40M of them are 4%."""
    roster = [_r("Ann Lee", "officer: Chief Executive Officer", 2_000_000)]
    roster += [_r("Pat Founder", "director", own)] if own else []
    people = C._build_key_management(
        roster, {"ceo": "Ann Lee"}, 100.0,
        beneficial_owners=[_f("Bob Smaller", 60_000_000, 6.0), _f("Cat Third", 55_000_000, 5.5),
                           _f("Dan Fourth", 52_000_000, 5.2), _f("Pat Founder", *pat),
                           # At most 0.3% in US shares: not listed, as at any other company.
                           _f("Eve Tiny", 300_000, 7.0)],
        shares_outstanding=100e6, symbol="ACME", today=date(2026, 12, 31), company_shares=100e6, ads_ratio=10.0)
    assert [(p["name"], p["percent_owned"]) for p in people["top_holders"]] == [
        ("Pat Founder", None), ("Bob Smaller", 6.0), ("Cat Third", 5.5)]
    assert {frozenset(p) for p in people["top_holders"]} == {frozenset(people["officers"][0])}
    told = _anchor(people)
    assert f"Pat Founder holds ({count} shares), but" in told and "Bob" not in told
    assert "Nor call anybody else the largest or dominant holder." in told


def _leaders(owners, own=None, count=100e6, **adr):
    """Key Management at $100 per US share, beside Ann's 2M shares and an ``own`` balance of Pat's."""
    return C._build_key_management(
        [_r("Ann Lee", "officer: Chief Executive Officer", 2_000_000), _r("Pat Founder", "director", own),
         _r("Gus Seventh", "director", 0)], {"ceo": "Ann Lee"}, 100.0, beneficial_owners=owners,
        shares_outstanding=count, symbol="ACME", today=date(2026, 12, 31), company_shares=count, **adr)


def test_a_filing_that_is_too_small_or_too_large_in_either_count_is_an_old_one():
    """30M shares, 300M if they are US shares, beside Pat's own 400M. And 120M of a company that has 50M,
    or 60M if they are US shares."""
    people = _leaders([_f("Pat Founder", 30_000_000, 30.0)], own=400_000_000, ads_ratio=10.0)
    assert people["top_holders"] == [] and [
        (p["percent_owned"], p["ownership_value"]) for p in people["officers"] if "Pat" in p["name"]] == [(40.0, "$4.0B")]
    assert _leaders([_f("Pat Founder", 120_000_000, 60.0)], ads_ratio=0.5)["top_holders"] == []


def test_a_larger_stake_that_shows_what_it_counts_keeps_the_lead():
    """Eve's 1.5M shares are 1.5% at the most, whatever part of a class the form says. They silenced Pat's
    30%."""
    people = _leaders([_f("Eve Tiny", 1_500_000, 5.5), _f("Pat Founder", 300_000_000, 30.0)], ads_ratio=10.0)
    assert [(p["name"], p["percent_ownership"]) for p in people["top_holders"]] == [
        ("Pat Founder", 30.0), ("Eve Tiny", None)]
    assert "Pat Founder holds 30.0% ($3.0B)" in _anchor(people) and "Eve" not in _anchor(people)


@pytest.mark.parametrize("shares,value,place", [(30_000_000, "$3.0B", 1), (80_000_000, "$8.0B", 0)])
def test_at_any_other_company_a_holder_of_one_class_takes_nobodys_lead(shares, value, place):
    """Pat files 30M or 80M shares as 30% of one class. Everybody can count them, 3% or 8% of the company:
    its card and its insight stay as they were. Nor does Gus go first, whose form says 9.9% and four
    shares."""
    people = _leaders([_f("Gus Seventh", 4, 9.9), _f("Pat Founder", shares, 30.0),
                       _f("Bob Smaller", 60_000_000, 6.0)], count=1e9)
    expected = [("Bob Smaller", 6.0, "$6.0B"), ("Gus Seventh", None, "$400")]
    expected.insert(place, ("Pat Founder", None, value))
    assert [(p["name"], p["percent_ownership"], p["ownership_value"]) for p in people["top_holders"]] == expected
    assert "Bob Smaller holds 6.0% ($6.0B)" in _anchor(people)


# ── a split of the running quarter: one look per stock and trading day ─────────────────

class _Prices:
    """FMP's raw price series. ``raw``: {day: price as it traded} or an exception."""

    def __init__(self, raw, symbol="ACME"):
        self.raw, self.symbol, self.asked = raw, symbol, []

    async def get_historical_prices_non_split_adjusted(self, symbol, since=None, until=None):
        self.asked.append((symbol, since, until))
        if isinstance(self.raw, Exception):
            raise self.raw
        return [{"symbol": self.symbol, "date": d, "adjClose": p} for d, p in self.raw.items()]

    async def get_historical_prices(self, *a, **k):
        raise AssertionError("the caller holds these closes already: one request, not two")


def test_a_slow_answer_serves_the_next_page_and_is_asked_for_once(monkeypatch):
    """Five seconds, then thrown away: a provider that took six was asked by every build of the
    day, and no page was kept (owner, 2026-12-31: "just one call per day each stock")."""
    class _Slow(_Prices):
        async def get_historical_prices_non_split_adjusted(self, *a, **k):
            rows = await super().get_historical_prices_non_split_adjusted(*a, **k)
            await asyncio.sleep(0.1)
            return rows

    async def day():
        rows = [{"date": d, "close": c} for d, c in _ADJUSTED.items()]
        look = lambda: CorporateActionsService().get_running_split_rows("ACME", rows)   # noqa: E731
        early = [*await asyncio.gather(look(), look()), await look()]
        await asyncio.sleep(0.15)
        return early, await look()

    prices = _Slow(_TRADED)
    monkeypatch.setattr(cas, "_RUNNING_TIMEOUT", 0.02)
    monkeypatch.setattr(cas, "session_trading_date", lambda: date(2026, 12, 31))
    monkeypatch.setattr(cas, "recent_quarters", lambda n: [(2026, 3)])
    monkeypatch.setattr(cas, "get_fmp_client", lambda: prices)
    cas._cache.clear()
    early, late = asyncio.run(day())
    assert early == [None, None, None] and late == _SPLIT
    assert len(prices.asked) == 1


def _look(monkeypatch, prices, adjusted, today=date(2026, 12, 31), symbol="ACME", svc=None):
    class _Today(date):
        @classmethod
        def today(cls): return cls(today.year, today.month, today.day)

    monkeypatch.setattr(cas, "date", _Today)
    monkeypatch.setattr(cas, "session_trading_date", lambda: today)
    monkeypatch.setattr(cas, "get_fmp_client", lambda: prices)
    rows = [{"date": d, "close": c} for d, c in adjusted.items()]
    return asyncio.run((svc or CorporateActionsService()).get_running_split_rows(symbol, rows))


#: A 10-for-1 split on November 20: the closes before it, restated and as they traded.
_ADJUSTED = {"2026-09-21": 9.0, "2026-10-01": 9.5, "2026-11-19": 10.0, "2026-11-20": 10.2, "2026-12-31": 11.0}
_TRADED = {"2026-09-21": 90.0, "2026-10-01": 95.0, "2026-11-19": 100.0, "2026-11-20": 10.2, "2026-12-31": 11.0}
_SPLIT = [{"symbol": "ACME", "date": "2026-11-20", "numerator": 10, "denominator": 1}]


def test_a_split_of_the_running_quarter_is_found_with_one_request_a_day(monkeypatch):
    prices, svc = _Prices(_TRADED), CorporateActionsService()
    older = {"2025-01-02": 5.0, **_ADJUSTED}
    for _ in range(3):
        assert _look(monkeypatch, prices, older, symbol="acme ", svc=svc) == _SPLIT
    assert prices.asked == [("ACME", "2026-08-26", "2026-12-31")], "35 days before September 30"
    # Another stock is another question, and so is a new session: the split may have come overnight.
    assert _look(monkeypatch, _Prices(_ADJUSTED, "OTHER"), _ADJUSTED, symbol="OTHER", svc=svc) == []
    assert _look(monkeypatch, prices, {**older, "2027-01-04": 11.1}, svc=svc) == _SPLIT
    assert len(prices.asked) == 2


def test_no_split_is_remembered_for_the_day_too(monkeypatch):
    prices = _Prices(_ADJUSTED)
    assert _look(monkeypatch, prices, _ADJUSTED) == [] == _look(monkeypatch, prices, _ADJUSTED)
    assert len(prices.asked) == 1


def test_a_failed_look_is_no_answer_and_asked_again_with_the_next_build(monkeypatch):
    """Not kept, such a build costs some twenty requests when it is made again: it must ask then."""
    prices = _Prices(FMPUnavailableException("503"))
    assert _look(monkeypatch, prices, _ADJUSTED) is None is _look(monkeypatch, prices, _ADJUSTED)
    assert len(prices.asked) == 1, "two readers of one build ask once"
    assert 0 < cas._RUNNING_RETRY < hs._CACHE_TTL
    prices.raw = _TRADED
    clock = cas.time.time() + cas._RUNNING_RETRY + 1
    monkeypatch.setattr(cas.time, "time", lambda: clock)
    assert _look(monkeypatch, prices, _ADJUSTED) == _SPLIT and len(prices.asked) == 2


@pytest.mark.parametrize("raw,symbol", [
    ({}, "ACME"), ({"2026-12-31": 11.0}, "ACME"), (_TRADED, "OTHER"),
    ({"2026-09-22": 90.0, "2026-10-02": 95.0}, "ACME"),       # no day in common
    ({"2026-09-21": 0.0, "2026-10-01": NAN, "2026-11-19": None, "2026-12-31": 11.0}, "ACME"),
])
def test_an_answer_that_cannot_be_compared_is_no_answer(monkeypatch, raw, symbol):
    assert _look(monkeypatch, _Prices(raw, symbol), _ADJUSTED) is None


@pytest.mark.parametrize("symbol,adjusted", [
    ("^GSPC", _ADJUSTED), ("", _ADJUSTED), ("ACME", {}), ("ACME", {"2026-12-31": 11.0}),
    ("ACME", {"2025-03-03": 5.0, "2026-09-18": 5.1}),        # taken over in September
])
def test_where_no_split_can_be_nothing_is_asked(monkeypatch, symbol, adjusted):
    prices = _Prices(_TRADED)
    assert _look(monkeypatch, prices, adjusted, symbol=symbol) == [] and prices.asked == []


@pytest.mark.parametrize("today_raw", [11.02, 10.8, 12.6, 9.4, None])
def test_the_running_sessions_two_live_prices_are_no_split(monkeypatch, today_raw):
    """Each series has its own live price for the running session, or none yet."""
    raw = {**_ADJUSTED, "2026-12-31": today_raw}
    if today_raw is None:
        del raw["2026-12-31"]
    assert _look(monkeypatch, _Prices(raw), _ADJUSTED) == []


@pytest.mark.parametrize("live", [None, 10.25, 10.5575, 11.124, 9.2])
def test_a_split_of_this_morning_is_found_whatever_the_raw_series_says_of_today(monkeypatch, live):
    """No price yet, or one up to 11% from the other series' (the stock moves 20% on such a day)."""
    adjusted = {"2026-12-29": 10.0, "2026-12-30": 10.1, "2026-12-31": 10.3}
    raw = {"2026-12-29": 100.0, "2026-12-30": 101.0, **({"2026-12-31": live} if live else {})}
    (row,) = _look(monkeypatch, _Prices(raw), adjusted)
    assert (row["date"], row["numerator"], row["denominator"]) == ("2026-12-31", 10, 1)


def test_a_split_is_found_as_soon_as_fmp_restates_its_history(monkeypatch):
    """The traded closes are kept, not the answer: no second request, and no day of waiting."""
    prices, svc = _Prices({"2026-12-29": 100.0, "2026-12-30": 101.0, "2026-12-31": 10.3}), CorporateActionsService()
    late = {"2026-12-29": 100.0, "2026-12-30": 101.0, "2026-12-31": 10.2}
    assert _look(monkeypatch, prices, late, svc=svc) == []
    (row,) = _look(monkeypatch, prices, {"2026-12-29": 10.0, "2026-12-30": 10.1, "2026-12-31": 10.4}, svc=svc)
    assert (row["date"], row["numerator"], row["denominator"]) == ("2026-12-31", 10, 1)
    assert len(prices.asked) == 1


@pytest.mark.parametrize("ratio", [10, 1.5, 0.1])
def test_a_split_after_the_last_session_waits_for_its_first_one(monkeypatch, ratio):
    """The evening before, FMP may divide the whole history already; the price is still the old one."""
    raw = {day: close * ratio for day, close in _ADJUSTED.items()}
    assert _look(monkeypatch, _Prices(raw), _ADJUSTED) == []


def test_one_split_seen_on_two_days_counts_once(monkeypatch):
    """FMP can divide the older closes twice in the days around a split (ZYN, WFF)."""
    adjusted = {"2026-12-01": 100.0, "2026-12-15": 100.0, "2026-12-16": 100.0, "2026-12-17": 100.0,
                "2026-12-31": 100.0}
    raw = {"2026-12-01": 10.0 / 10, "2026-12-15": 10.0, "2026-12-16": 10.0, "2026-12-17": 100.0, "2026-12-31": 100.0}
    (row,) = _look(monkeypatch, _Prices(raw), adjusted)
    assert (row["date"], row["numerator"], row["denominator"]) == ("2026-12-17", 1, 10)


@pytest.mark.parametrize("names", [((2, 81), (1, 40)), ((1, 40), (2, 81)), ((1, 40), (1, 40), (2, 79))])
def test_one_split_read_twice_on_its_first_day_counts_once(names):
    """Two look-ups named a 1-for-40 as 1-for-40 and as 2-for-81, and a holding stood with a
    sixteen-hundredth of its shares."""
    rows = [{"date": "2026-12-31", "numerator": n, "denominator": m} for n, m in names]
    assert common.split_steps(rows) == [("2026-12-31", 1 / 40)]
    assert common.restated_share_count(4_000, "2026-12-01", rows) == 100
    two = [*rows, {"date": "2026-11-02", "numerator": 2, "denominator": 1}]
    assert common.split_steps(two) == [("2026-11-02", 2.0), ("2026-12-31", 1 / 40)]


class _TwoSeries(_Prices):
    """Both of FMP's price series, each cut to the window asked for."""

    def __init__(self, raw, adjusted, symbol="ACME"):
        super().__init__(raw, symbol)
        self.adjusted = adjusted

    async def get_historical_prices(self, symbol, since=None, until=None):
        return [{"date": d, "close": c} for d, c in self.adjusted.items() if (since or "") <= d <= (until or "9")]

    async def get_historical_prices_non_split_adjusted(self, symbol, since=None, until=None):
        rows = await super().get_historical_prices_non_split_adjusted(symbol, since, until)
        return [r for r in rows if (since or "") <= r["date"] <= (until or "9")]


def _windowed(monkeypatch, raw, adjusted, since, until, symbol="ACME"):
    async def nothing(*a, **k): return None

    monkeypatch.setattr(cas, "get_fmp_client", lambda: _TwoSeries(raw, adjusted, symbol))
    monkeypatch.setattr(CorporateActionsService, "_db_get", nothing)
    monkeypatch.setattr(CorporateActionsService, "_db_put", nothing)
    cas._cache.clear()
    return asyncio.run(CorporateActionsService().get_split_rows(symbol, since, until))


@pytest.mark.parametrize("twice", [False, True])
@pytest.mark.parametrize("gap", [0.9, 0.952, 0.98, 1.0, 1.02, 1.048, 1.11])
@pytest.mark.parametrize("ratio", [10.0, 1.5, 1 / 10, 1 / 20, 1 / 25, 1 / 40, 1 / 80, 1 / 100])
def test_every_look_that_reaches_today_names_the_split_of_this_morning(monkeypatch, ratio, gap, twice):
    """FMP's two series have a live price each, some percent apart: the trades' look-up read 1-for-19
    beside the daily look's 1-for-20, dated a day later, and the founder's $719M stood at $38M. And
    the closes older than the last one before a split can carry its factor twice (ZYN, WFF)."""
    day, before, older = (_day(n) for n in (0, 1, 2))
    adjusted = {older: 100.0 / ratio, before: 101.0 / ratio, day: 102.0 / ratio}
    raw = {older: 100.0 * (ratio if twice else 1.0), before: 101.0, day: 102.0 / ratio * gap}
    (row,) = _windowed(monkeypatch, raw, adjusted, older, day)
    assert row["numerator"] / row["denominator"] == pytest.approx(ratio, abs=1e-12) and row["date"] == day


def _steps(adjusted, traded, session="2026-12-31"):
    days = ["2026-12-29", "2026-12-30", "2026-12-31"]
    return [round(ev.observed, 4) for ev in cas.derive_adjustment_events(
        [{"date": d, "close": c} for d, c in zip(days, adjusted)],
        [{"date": d, "adjClose": c} for d, c in zip(days, traded)], session=session)]


@pytest.mark.parametrize("apart", [0.89, 0.97, 1.02, 1.11, 1.19])
def test_the_two_live_prices_of_a_session_are_no_step(apart):
    """Read as one, it was a spin-off for the payout card and a step without a name for Cay AI. The
    close before can be off by a hair too. Once the session is over, both are real closes."""
    for off in (1.0, 1.0003, 0.9997):
        assert _steps((100, 100, 100), (100 * off, 100 * off, 100 * apart)) == []
    assert _steps((100, 100, 100), (100, 100, 100 * apart), session="2027-01-04") == [round(1 / apart, 4)]


@pytest.mark.parametrize("step", [1.2, 1.1, 1.03, 1 / 1.1])
def test_a_small_step_known_the_evening_before_is_not_todays(step):
    assert _steps((100 / step,) * 3, (100, 100, 100)) == []


def _measured(monkeypatch, symbol, cut, today):
    """({day: traded close}, {day: adjusted close}) up to ``cut``, as they stood on ``today``."""
    class _Now(date):
        @classmethod
        def today(cls): return cls(*today)

    monkeypatch.setattr(cas, "date", _Now)
    monkeypatch.setattr(cas, "session_trading_date", lambda: date(2026, 12, 18))
    bars = [b for b in MEASURED[symbol][1] if b[0] <= cut]
    return {d: traded for d, traded, _ in bars}, {d: adjusted for d, _, adjusted in bars}


@pytest.mark.parametrize("symbol", MEASURED)
@pytest.mark.parametrize("cut,today,until", [
    ("2026-12-17", (2026, 12, 18), "2026-12-18"),     # the first morning, before a bar of the day
    ("2026-12-18", (2026, 12, 18), "2026-12-18"), ("2026-12-18", (2026, 12, 19), "2026-12-19"),
    ("2026-12-17", (2026, 12, 18), "2026-12-17"), ("2026-12-17", (2026, 12, 20), "2026-12-17"),
])
def test_the_four_measured_splits_are_told_once_in_every_look(monkeypatch, symbol, cut, today, until):
    """FMP's own closes. Older ones carried the ratio twice for two of them, and with no bar of the
    first session yet the last old close was taken for a live price: 1-for-100 for a 1-for-10."""
    ratio = MEASURED[symbol][0]
    traded, adjusted = _measured(monkeypatch, symbol, cut, today)
    looks = [_windowed(monkeypatch, traded, adjusted, "2026-12-01", until, symbol)]
    if until == "2026-12-18":
        live = {**adjusted, "2026-12-18": MEASURED[symbol][1][-1][2]}
        rows = [{"date": d, "close": c} for d, c in live.items()]
        looks.append(asyncio.run(CorporateActionsService().get_running_split_rows(symbol, rows)))
    for rows in looks:
        told = [r for _, r in common.split_steps(rows)]
        assert told in ([], [pytest.approx(ratio)]), "nothing yet, or the split"
        if cut == "2026-12-18":
            assert [(r["date"], r["denominator"]) for r in rows] == [("2026-12-18", round(1 / ratio))]


@pytest.mark.parametrize("spun", [1.25, 1.056091, 1.02])
def test_a_spin_off_on_the_morning_after_a_split_does_not_change_its_name(monkeypatch, spun):
    """The closes are divided by both, the traded ones by none, and today has no bar yet."""
    adjusted = {"2026-12-28": 10 / spun, "2026-12-29": 10 / spun, "2026-12-30": 10 / spun, "2026-12-31": 10 / spun}
    traded = {"2026-12-28": 100.0, "2026-12-29": 100.0, "2026-12-30": 10.0}
    for (row,) in (_look(monkeypatch, _Prices(traded), adjusted),
                   _windowed(monkeypatch, traded, adjusted, "2026-12-01", "2026-12-31")):
        assert (row["date"], row["numerator"], row["denominator"]) == ("2026-12-30", 10, 1)


@pytest.mark.parametrize("coming,twice,told", [
    (10.0, True, [(10, 1)]), (0.1, True, [(1, 10)]), (2.0, True, [(2, 1)]),
    (10.0, False, []), (1.2, False, []), (1.1, False, []), (1.03, False, [])])
def test_the_evening_before_a_split_never_makes_it_a_bigger_one(monkeypatch, coming, twice, told):
    """The adjusted closes are in tomorrow's shares and today's traded one is not. A split told a day
    early keeps its ratio, and one told by nothing yet stays unknown."""
    days = ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"]
    traded = {d: 100.0 * (coming if twice and d < "2026-12-31" else 1.0) for d in days}
    rows = _look(monkeypatch, _Prices(traded), {d: 100.0 / coming for d in days})
    assert [(r["numerator"], r["denominator"]) for r in rows] == told


@pytest.mark.parametrize("year,today,first,stored", [
    (2026, (2027, 1, 5), "2026-12-31", False), (2026, (2027, 1, 13), "2026-12-31", False),
    (2026, (2027, 1, 14), "2026-12-31", True), (2026, (2027, 1, 5), "2026-12-30", True),
    (2026, (2027, 1, 5), None, True),
    (2023, (2024, 1, 5), "2023-12-29", False), (2023, (2024, 1, 5), "2023-12-28", True)])   # ended on a Sunday
def test_a_split_on_a_quarters_last_session_is_stored_two_weeks_later(monkeypatch, year, today, first, stored):
    """A stored answer never expires. With the older closes divided twice, a split of January 4 reads
    as one of December 31, and stood in the finished quarter for good."""
    class _Now(date):
        @classmethod
        def today(cls): return cls(*today)

    async def put(self, sym, kind, since, until, events): kept.append((kind, len(events)))

    kept, days = [], [f"{year}-10-02", *(f"{year}-12-{d}" for d in (27, 28, 29, *((30, 31) if year == 2026 else ())))]
    traded = {d: 100.0 * (10 if first and d < first else 1) for d in days}
    monkeypatch.setattr(cas, "get_fmp_client", lambda: _TwoSeries(traded, {d: 100.0 for d in days}))
    monkeypatch.setattr(cas, "date", _Now)

    async def nothing(*a, **k): return None

    monkeypatch.setattr(CorporateActionsService, "_db_get", nothing)
    monkeypatch.setattr(CorporateActionsService, "_db_put", put)
    rows = asyncio.run(CorporateActionsService().get_split_rows("ACME", f"{year}-10-01", f"{year}-12-31"))
    assert [r["date"] for r in rows] == ([first] if first else [])
    assert kept == ([("split", len(rows))] if stored else [])


def test_a_dividend_on_a_quarters_last_session_is_stored_at_once(monkeypatch):
    """Its price series carries no split twice."""
    class _Now(date):
        @classmethod
        def today(cls): return cls(2027, 1, 5)

    class _Paid(_TwoSeries):
        async def get_historical_prices_dividend_adjusted(self, symbol, since=None, until=None):
            return [{"symbol": symbol, "date": d, "adjClose": 99.0 if d < "2026-12-31" else 100.0} for d in self.adjusted]

    async def nothing(*a, **k): return None
    async def put(self, sym, kind, since, until, events): kept.append((kind, [e.date for e in events]))

    kept, days = [], ["2026-10-01", "2026-12-29", "2026-12-30", "2026-12-31"]
    monkeypatch.setattr(cas, "get_fmp_client", lambda: _Paid({}, {d: 100.0 for d in days}))
    monkeypatch.setattr(cas, "date", _Now)
    monkeypatch.setattr(CorporateActionsService, "_db_get", nothing)
    monkeypatch.setattr(CorporateActionsService, "_db_put", put)
    asyncio.run(CorporateActionsService().get_adjustment_events("ACME", "2026-10-01", "2026-12-31", kind="dividend"))
    assert kept == [("dividend", ["2026-12-31"])]


def test_a_finished_window_is_read_as_it_stands(monkeypatch):
    """Its last day has no live price. Here a 10-for-1 begins on it and a 2-for-1 follows later: the
    newest factor is 2, and taking it for 1 made the first split a 20-for-1."""
    adjusted = {"2025-06-26": 5.0, "2025-06-27": 5.0, "2025-06-30": 5.0}
    raw = {"2025-06-26": 100.0, "2025-06-27": 100.0, "2025-06-30": 10.0}
    (row,) = _windowed(monkeypatch, raw, adjusted, "2025-06-01", "2025-06-30")
    assert (row["numerator"], row["denominator"]) == (10, 1)


@pytest.mark.parametrize("days", [
    ("2026-12-30", "2026-12-31"), ("2026-12-31", "2026-12-30"), ("2026-12-28", "2026-12-31", "2026-12-29")])
def test_one_split_dated_on_two_days_counts_on_the_later(days):
    rows = [{"date": day, "numerator": 1, "denominator": 40} for day in days]
    assert common.split_steps(rows) == [("2026-12-31", 1 / 40)]
    weeks = [{**rows[0], "date": day} for day in ("2026-12-10", "2026-12-31")]
    assert common.split_steps(weeks) == [("2026-12-10", 1 / 40), ("2026-12-31", 1 / 40)]


def test_two_splits_of_one_week_are_two():
    rows = [{"date": "2026-12-28", "numerator": 1, "denominator": 10},
            {"date": "2026-12-31", "numerator": 2, "denominator": 1}]
    assert common.split_steps(rows) == [("2026-12-28", 0.1), ("2026-12-31", 2.0)]


def test_a_company_that_spun_off_a_part_did_not_split(monkeypatch):
    raw = {d: (c * 1.280866 if d < "2026-11-20" else c) for d, c in _ADJUSTED.items()}
    assert _look(monkeypatch, _Prices(raw), _ADJUSTED) == []


def test_a_stock_listed_yesterday_has_nothing_to_compare(monkeypatch):
    """One close and today's live price: the look had no traded close of today to set beside it and
    answered "could not look", so the page was built again at every opening before the bell."""
    fmp = _Around(1.0, bell=False)
    listed = previous_trading_day(fmp.session)
    fmp.traded = {str(listed): 100.0}
    fmp.trades = [dict(t, transactionDate=min(fmp.traded), filingDate=min(fmp.traded)) for t in fmp.trades]
    *_, degraded, _ = _with_the_real_looks(monkeypatch, fmp)
    # Its one price in a quarter that is over by now: that could be an answer cut short, too.
    over = listed <= cas._quarter_bounds(*cas.recent_quarters(1)[0])[1]
    assert degraded == (["Insider share basis"] if over else [])
    alone = [{"date": "2026-12-30", "close": 100.0}]
    assert cas.with_live_bar(alone, 101.0, _THU) is alone and cas.with_live_bar([], 101.0, _THU) == []
    assert cas.with_live_bar([*alone, *alone], 101.0, _THU)[0] == {
        "date": "2026-12-31", "close": 101.0, "traded": 101.0}
    for unread in (None, 0.0):
        assert cas.with_live_bar([*alone, *alone], unread, _THU) == [*alone, *alone]


@pytest.mark.parametrize("last,asked", [("2026-12-30", 1), ("2026-12-24", 1), ("2026-12-23", 0), ("2026-09-21", 0)])
def test_a_stock_that_stopped_trading_is_not_asked_for_again_and_again(monkeypatch, last, asked):
    """Its quote repeats the last close. Beside the one close of the running window, a bar of today
    made two of it: FMP was asked with every build, had nothing to compare, and nothing was kept."""
    closes = {last: 100.0, "2026-08-25": 90.0}
    prices = _Prices(closes)
    rows = cas.with_live_bar([{"date": d, "close": c} for d, c in closes.items()], 100.0, _THU)
    found = _look(monkeypatch, prices, {r["date"]: r["close"] for r in rows})
    assert (len(prices.asked), found) == (asked, None if asked else [])


def test_a_stock_halted_for_weeks_resumes_with_its_split(monkeypatch):
    """Before the bell FMP has no bar of that day. Without the live price as that bar no step shows,
    and 8% of the company read 0.8% for a day."""
    closes = {"2026-11-18": 10.1, "2026-11-19": 10.0}
    rows = cas.with_live_bar([{"date": d, "close": c} for d, c in closes.items()], 10.0, _THU)
    found = _look(monkeypatch, _Prices({d: c * 10 for d, c in closes.items()}), {r["date"]: r["close"] for r in rows})
    assert [(r["date"], r["numerator"], r["denominator"]) for r in found] == [("2026-12-31", 10, 1)]


@pytest.mark.parametrize("flag,carried", [(True, True), (False, None), (None, None), ("true", None), (1, None)])
def test_the_quote_says_whose_shares_an_adr_counts(monkeypatch, flag, carried):
    class _Profiles:
        async def get_company_profile(self, t): return [{"symbol": t, "price": 200.0, "change": 1.0, "isAdr": flag}]

    monkeypatch.setattr(prices, "get_fmp_client", lambda: _Profiles())
    for read in ("get_quote", "get_quote_strict"):
        prices._cache.clear()
        quote = asyncio.run(getattr(prices.PriceService(), read)("TM"))
        assert quote["price"] == 200.0 and quote.get("isAdr") is carried
    prices._cache.clear()


def test_after_new_year_the_look_begins_before_december_31(monkeypatch):
    prices = _Prices({**_ADJUSTED, "2027-01-04": 1.1})
    adjusted = {**{d: c / 10 for d, c in _ADJUSTED.items()}, "2027-01-04": 1.1}
    (row,) = _look(monkeypatch, prices, adjusted, today=date(2027, 1, 4))
    assert row["date"] == "2027-01-04" and prices.asked == [("ACME", "2026-11-26", "2027-01-04")]


# ── ...and the Holders tab counts in it ────────────────────────────────────────────────

def _director(running, filed=40):
    """An award from before a split of 20 days ago, and no trade whose price gives it away."""
    svc = _wired(_Split(_day(filed), "A-Award", 0.0))
    svc.corporate_actions = _Actions([], running=running)
    out, degraded = asyncio.run(svc._build_holders("ACME"))
    sheet = [(i.name, i.value_in_millions, i.percent_ownership)
             for i in out.shareholder_breakdown.top_10_owners.insiders]
    return sheet, degraded, out


def test_an_award_from_before_a_split_of_this_quarter_is_in_todays_shares():
    split = {"symbol": "ACME", "date": _day(20), "numerator": 10, "denominator": 1}
    sheet, degraded, out = _director([split])
    assert sheet == _IN_TODAYS_SHARES and degraded == []
    # The chat and the paid report read the same splits.
    assert out.ownership_detail.share_splits == [split]
    held = {p["name"]: p["holdings"] for p in cot._insiders_block(out.ownership_detail)["people"]}
    assert "(2,000,000 in today's shares, after the 10-for-1 split" in held["Ann Before"][0]
    # Filed after it: the shares are the new ones already.
    assert _director([split], filed=10)[0] == _AS_FILED


def test_a_look_that_failed_is_served_but_not_kept_for_a_day():
    sheet, degraded, _ = _director(None)
    assert sheet == _AS_FILED and degraded == ["Insider share basis"]


def test_the_build_hands_its_own_unrounded_prices_over():
    """The card's closes are rounded to the cent: a $0.0149 stock reads $0.01, a "split"."""
    class _Asked(_Actions):
        async def get_running_split_rows(self, symbol, history, **_):
            self.seen = (symbol, list(history))
            return []

    fmp = _Split(_day(40), "A-Award", 0.0)

    async def history(t, from_date=None, to_date=None):
        return {"symbol": t, "historical": [{"date": _day(), "close": 0.0149}, None, {"date": _day(1), "close": 0.0151}]}

    fmp.get_historical_prices = history
    svc = _wired(fmp)
    svc.corporate_actions = _Asked([])
    asyncio.run(svc._build_holders("ACME"))
    symbol, rows = svc.corporate_actions.seen
    assert symbol == "ACME"
    assert {r["date"]: r["close"] for r in rows if r["date"] in (_day(), _day(1))} == {
        _day(): 0.0149, _day(1): 0.0151}


def test_every_figure_of_the_card_is_a_number():
    for company in (None, 0.0, NAN, INF, 1.0, 1e18):
        for factor in (None, 1.0, 10.0, 0.0):
            out = _card(_NUSCALE, _nuscale_holders(), _summary(), company, factor)
            for figure in (out.institutions_percent, out.insiders_percent, out.public_other_percent):
                assert math.isfinite(figure) and 0.0 <= figure <= 100.0
            assert all(math.isfinite(i.percent_ownership) for i in out.top_10_owners.institutions)
