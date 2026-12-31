"""Three untrue texts in the ticker report (whole-app check of 2026-12-27, points R4, R5, R6).

* R4: the AI invented a motive for insider trades ("largely reflects routine estate planning"),
  because its instruction asked for one. No prompt asks for, offers or allows a motive any more,
  and `guard_key_management_insight` / `guard_insider_headline` take out what still comes through,
  with any percentage the insight was never given ("a 3.72% stake" was 37.2%).
* R5: the price card said "larger than this stock usually moves" next to "Normal range: ±21.8%"
  for a 12.7% rise. The range is ONE sigma now, the line where the size word turns, and stored
  reports are corrected on read. A text no longer says that no headline explains a move when only
  part of the news was read.
* R6: "67 insider sales" were 67 price lines of 10 sales by 4 people. One sale = one person, one
  trade day, one direction, in the count, the list and the month popup.

The long sentences are the stored reports' own words. Hermetic: no network, no Supabase, no model.
"""

from __future__ import annotations

import copy
import itertools
import json
import logging
import math
import random
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.schemas.holders import (
    HoldersResponse, InsiderActivitiesDataSchema, InsiderActivitySchema, RecentActivitiesSchema,
)
from app.schemas.ticker_report import InsiderTransactionResponse, TickerReportResponse
from app.services import _insider_common as ic
from app.services import industry_moat_benchmark_service, moat_scoring_service, sector_benchmark_lookup
from app.services import report_display_patches as patches
from app.services.agents import narrative_prompts as np_
from app.services.agents import ticker_report_data_collector as C
from app.services.agents.persona_config import PERSONA_KEYS, get_persona_config
from app.services.holders_service import HoldersService

NAN, INF = float("nan"), float("inf")
BUFFETT = get_persona_config("warren_buffett")


def _day(days_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%d")


# ═══ R6: one sale = one person, one trade day, one direction ═════════════════════════════════

def _line(name, shares, price, days_ago, tx="S-Sale", **extra):
    """One price line of a Form 4, as FMP sends it."""
    return {
        "reportingName": name, "typeOfOwner": "officer: CFO", "transactionType": tx,
        "securityName": "Common Stock", "securitiesTransacted": shares, "price": price,
        "transactionDate": _day(days_ago), "filingDate": _day(max(days_ago - 2, 0)), **extra,
    }


def _table(rows):
    """({"Buys": row, "Sells": row}, vital) through the report's own builder."""
    data, vital = C._build_insider_sections(rows)
    return {t["type"]: t for t in data["transactions"]}, vital


def _activities(rows):
    """The Holders tab's rows, through its own builder."""
    return HoldersService._build_insider_activities(object.__new__(HoldersService), rows, [])


def _teslas_67_lines():
    """67 price lines: 10 sales (person + day) by 4 people."""
    orders = [("BADER ADAM", 12, 9), ("BADER ADAM", 40, 8), ("BADER ADAM", 75, 7),
              ("KIM SOPHIE", 12, 7), ("KIM SOPHIE", 80, 6), ("ORTIZ RAUL", 33, 6),
              ("ORTIZ RAUL", 34, 6), ("ORTIZ RAUL", 120, 6), ("LEE DANA", 200, 6),
              ("LEE DANA", 201, 6)]
    rows = [_line(name, 100 + 10 * i, 400.0 + i, days, line=i)
            for name, days, lines in orders for i in range(lines)]
    assert len(rows) == 67
    return rows


def test_67_price_lines_of_one_order_are_one_sale_by_one_person():
    rows = [_line("SMITH JOHN", 1000 + i, 400.0, 20) for i in range(67)]
    table, vital = _table(rows)
    # 67,000 + (0 + 1 + … + 66 = 2,211) shares at $400.
    assert table["Sells"] == {"type": "Sells", "count": 1, "people": 1, "shares": "69K",
                              "value": "$27.7M"}
    assert table["Buys"]["count"] == 0 and table["Buys"]["people"] == 0
    assert (vital["buy_count"], vital["sell_count"]) == (0, 1)


def test_the_dollars_the_shares_and_the_score_are_those_of_every_line():
    """Counting trades must not move the money: ten lines and one line of the same total agree."""
    ten = [_line("SMITH JOHN", 1000, 50.0, 20) for _ in range(10)] + [
        _line("DOE JANE", 500, 50.0, 30, tx="P-Purchase") for _ in range(4)]
    one = [_line("SMITH JOHN", 10_000, 50.0, 20), _line("DOE JANE", 2000, 50.0, 30, tx="P-Purchase")]
    (many_table, many_vital), (one_table, one_vital) = _table(ten), _table(one)
    assert many_table == one_table and many_vital == one_vital
    assert many_table["Sells"]["value"] == "$500K" and many_table["Buys"]["value"] == "$100K"


@pytest.mark.parametrize("rows, buys, sells", [
    ([("SMITH JOHN", 5, "S-Sale"), ("SMITH JOHN", 5, "S-Sale")], (0, 0), (1, 1)),
    ([("SMITH JOHN", 5, "S-Sale"), ("SMITH JOHN", 6, "S-Sale")], (0, 0), (2, 1)),
    ([("SMITH JOHN", 5, "S-Sale"), ("DOE JANE", 5, "S-Sale")], (0, 0), (2, 2)),
    ([("SMITH JOHN", 5, "S-Sale"), ("SMITH JOHN", 5, "P-Purchase")], (1, 1), (1, 1)),
    # One person under the two spellings FMP uses.
    ([("SMITH JOHN", 5, "S-Sale"), ("Smith, John", 5, "S-Sale")], (0, 0), (1, 1)),
    ([], (0, 0), (0, 0)),
])
def test_a_trade_is_one_person_one_day_one_direction(rows, buys, sells):
    table, vital = _table([
        _line(name, 100 + i, 10.0 + i, days, tx=tx) for i, (name, days, tx) in enumerate(rows)])
    assert (table["Buys"]["count"], table["Buys"]["people"]) == buys
    assert (table["Sells"]["count"], table["Sells"]["people"]) == sells
    assert (vital["buy_count"], vital["sell_count"]) == (buys[0], sells[0])


def test_teslas_67_lines_are_10_sales_by_4_people():
    table, _ = _table(_teslas_67_lines())
    assert (table["Sells"]["count"], table["Sells"]["people"]) == (10, 4)
    assert ic.insider_count_text(table["Sells"]) == "Sells 10 by 4 insiders"


@pytest.mark.parametrize("bad", [None, 0, NAN, INF, "", "many"])
def test_a_line_without_a_share_count_is_not_a_trade(bad):
    rows = [_line("SMITH JOHN", bad, 10.0, 5), _line("DOE JANE", 100, 10.0, 5)]
    assert ic.count_insider_trades(rows) == (1, 1)
    assert ic.count_insider_trades(rows[:1]) == (0, 0)


def test_two_lines_without_a_name_are_never_joined_and_the_people_stay_unknown():
    nameless = [_line(None, 100, 10.0, 5), _line("  ", 200, 11.0, 5)]
    assert ic.count_insider_trades(nameless) == (2, None)
    assert ic.count_insider_trades([*nameless, _line("DOE JANE", 100, 10.0, 5)]) == (3, None)
    assert ic.insider_count_text({"type": "Sells", "count": 3, "people": None}) == "Sells 3"
    merged = ic.merge_same_day_trades(_activities(nameless))
    assert len(merged) == 2 and {a.name for a in merged} == {"Insider"}


def test_a_filer_known_only_by_its_number_is_one_person():
    rows = [_line(None, 100, 10.0, 5, reportingCik="0001903011"),
            _line("", 200, 11.0, 5, reportingCik="0001903011"),
            _line(None, 300, 12.0, 5, reportingCik=1903022)]
    assert ic.count_insider_trades(rows) == (2, 2)
    assert len(ic.merge_same_day_trades(_activities(rows))) == 2


def test_the_joint_filers_of_one_trade_still_count_once():
    joint = [_line(name, 5000, 20.0, 9, securitiesOwned=90_000, reportingCik=cik)
             for name, cik in (("ROLLINS TRUST", "1"), ("ROLLINS GARY", "2"))]
    table, _ = _table(joint)
    assert (table["Sells"]["count"], table["Sells"]["people"]) == (1, 1)
    assert table["Sells"]["value"] == "$100K"


@pytest.mark.parametrize("row, text", [
    ({"type": "Sells", "count": 10, "people": 4}, "Sells 10 by 4 insiders"),
    ({"type": "Buys", "count": 3, "people": 1}, "Buys 3 by 1 insider"),
    ({"type": "Buys", "count": 0, "people": 0}, "Buys 0"),
    ({"type": "Sells", "count": 67}, "Sells 67"),                       # an older report
    ({"type": "Sells", "count": 1, "people": True}, "Sells 1"),
    ({"type": "Sells", "count": 1, "people": "4"}, "Sells 1"),
    ({}, "? ?"),
])
def test_the_count_in_words(row, text):
    assert ic.insider_count_text(row) == text


# ── the list under the table ─────────────────────────────────────────

def _act(name="John Smith", day="2026-12-01", shares=-0.0001, price=10.0, kind="Informative Sell",
         estimated=None):
    return InsiderActivitySchema(name=name, title="CFO", date=day, change_in_millions=shares,
                                 transaction_type=kind, price_at_transaction=price,
                                 price_estimated=estimated)


def test_a_joined_row_shows_the_shares_added_up_at_their_average_price():
    rows = [_act(shares=-0.0001, price=10.0), _act(shares=-0.0003, price=20.0)]
    before = [r.model_copy() for r in rows]
    [joined] = ic.merge_same_day_trades(rows)
    assert joined.change_in_millions == -0.0004                       # 100 + 300 shares sold
    assert joined.price_at_transaction == 17.5                        # not the plain average, 15
    assert joined.price_estimated is None
    assert rows == before and joined is not rows[0], "the Holders answer other readers share"


@pytest.mark.parametrize("parts, price, estimated", [
    ([(100, 10.0, True), (300, 20.0, None)], 17.5, True),      # one price is a day's close
    ([(100, 0.0, None), (300, 20.0, None)], 20.0, True),       # a missing price is never averaged in
    ([(100, 0.0, None), (300, 0.0, None)], 0.0, None),         # no price at all stays unknown
    ([(1, 0.3, None), (1, 0.31, None)], 0.3, None),            # 0.305 rounds as Python does
])
def test_a_joined_row_never_invents_a_price(parts, price, estimated):
    [joined] = ic.merge_same_day_trades(
        [_act(shares=-n / 1e6, price=p, estimated=e) for n, p, e in parts])
    assert joined.price_at_transaction == price and joined.price_estimated is estimated
    assert joined.change_in_millions == pytest.approx(-sum(n for n, _, _ in parts) / 1e6)


def test_only_the_same_person_day_and_direction_are_joined():
    rows = [_act(), _act(day="2026-12-02"), _act(name="Jane Doe"), _act(shares=0.0001, kind="Informative Buy"),
            _act()]
    joined = ic.merge_same_day_trades(rows)
    assert [(a.name, a.date, a.transaction_type) for a in joined] == [
        ("John Smith", "2026-12-01", "Informative Sell"),
        ("John Smith", "2026-12-02", "Informative Sell"),
        ("Jane Doe", "2026-12-01", "Informative Sell"),
        ("John Smith", "2026-12-01", "Informative Buy"),
    ]
    assert joined[0].change_in_millions == -0.0002
    assert joined[1] is rows[1], "a trade of one line is passed on as it is"
    assert ic.merge_same_day_trades([]) == []


# ── the whole report ─────────────────────────────────────────────────

class _NoPeers:
    """No industry rows, and no Supabase to ask for them."""

    def __getattr__(self, name):
        if name.startswith("get_"):
            return lambda *a, **k: {}
        raise AttributeError(name)


@pytest.fixture(autouse=True)
def _no_live_benchmarks(monkeypatch):
    """The shared instances are replaced, never the factory that hands them out: a service first
    imported by one of these tests would keep a patched factory for the rest of the run."""
    monkeypatch.setattr(sector_benchmark_lookup, "_lookup", _NoPeers())
    monkeypatch.setattr(industry_moat_benchmark_service, "_lookup_singleton", _NoPeers())
    monkeypatch.setattr(moat_scoring_service, "_service_singleton", None)


def _collected(rows, *, persona="warren_buffett", activities=None):
    """A collection whose insider rows go through the real builders of both screens."""
    out = C.CollectedTickerData(ticker="TSLA", persona_key=persona)
    out.profile = {"companyName": "Tesla, Inc.", "industry": "Auto - Manufacturers",
                   "sector": "Consumer Cyclical", "mktCap": 1.4e12}
    out.quote = {"price": 440.0}
    out.insider_trades = rows
    collector = C.TickerReportDataCollector()
    collector._compute_metrics(out)
    collector._build_sections(out)
    out.holders_response = HoldersResponse(symbol="TSLA", recent_activities=RecentActivitiesSchema(
        insider_activities=InsiderActivitiesDataSchema(
            activities=_activities(rows) if activities is None else activities)))
    return out


def _report(out):
    return C.TickerReportDataCollector().assemble_report(out, np_.stage_a_fallback())


def test_the_count_the_list_and_the_month_popups_agree():
    """The three places a reader can count: "Sells 10", the rows below it, and the popup of a
    month's bar, which lists that month's rows."""
    rows = _teslas_67_lines() + [_line("KIM SOPHIE", 50 + i, 390.0 + i, 12, tx="P-Purchase")
                                 for i in range(5)]
    out = _collected(rows)
    holders_rows = len(out.holders_response.recent_activities.insider_activities.activities)
    report = _report(out)
    table = {t["type"]: t for t in report["insider_data"]["transactions"]}
    listed = report["insider_data"]["recent_transactions"]["activities"]
    for kind, row_type, trades, people in (("Sells", "Informative Sell", 10, 4),
                                           ("Buys", "Informative Buy", 1, 1)):
        mine = [a for a in listed if a["transaction_type"] == row_type]
        assert table[kind]["count"] == len(mine) == trades
        assert table[kind]["people"] == len({a["name"] for a in mine}) == people
        popups: dict = {}
        for a in mine:
            popups[a["date"][:7]] = popups.get(a["date"][:7], 0) + 1
        assert sum(popups.values()) == trades
        lines = [r for r in rows if (r["transactionType"] == "S-Sale") == (kind == "Sells")]
        assert sum(abs(a["change_in_millions"]) for a in mine) * 1e6 == pytest.approx(
            sum(r["securitiesTransacted"] for r in lines)), "no share is lost"
    assert [a["date"] for a in listed] == sorted((a["date"] for a in listed), reverse=True)
    assert holders_rows == 72 and len(
        out.holders_response.recent_activities.insider_activities.activities) == 72, \
        "the Holders tab keeps every price line"
    TickerReportResponse.model_validate(report)


def test_a_collection_cached_before_the_change_keeps_its_own_way_of_counting():
    """Its table counted price lines, so its list stays one row per line: 5 beside 5, not 5
    beside 1."""
    out = _collected([_line("SMITH JOHN", 100, 10.0 + i, 5) for i in range(5)])
    for row in out.insider_data_partial["transactions"]:
        row.pop("people")
    out.insider_data_partial["transactions"][1]["count"] = 5
    report = _report(out)
    assert len(report["insider_data"]["recent_transactions"]["activities"]) == 5
    validated = TickerReportResponse.model_validate(report)
    assert validated.insider_data.transactions[1].people is None


def test_the_list_starts_on_the_day_the_table_started():
    """A collection is reused until the next close. Cut by today's clock, its list would miss a
    trade of the first day that the count above it still holds."""
    first_day = _day(367)
    out = _collected([_line("SMITH JOHN", 100, 10.0, 5)], activities=[
        _act(day=_day(5)), _act(name="Jane Doe", day=first_day), _act(name="Too Old", day=_day(368))])
    out.insider_data_partial["_window_start"] = first_day
    report = _report(out)
    listed = report["insider_data"]["recent_transactions"]["activities"]
    assert [a["name"] for a in listed] == ["John Smith", "Jane Doe"]
    assert "_window_start" not in report["insider_data"]
    assert out.insider_data_partial["_window_start"] == first_day, "the collection is not changed"


def test_a_collection_without_its_first_day_is_cut_by_the_shared_window():
    out = _collected([_line("SMITH JOHN", 100, 10.0, 5)],
                     activities=[_act(day=_day(5)), _act(name="Too Old", day=_day(367))])
    assert out.insider_data_partial["_window_start"] == ic.insider_window_cutoff()
    del out.insider_data_partial["_window_start"]
    listed = _report(out)["insider_data"]["recent_transactions"]["activities"]
    assert [a["name"] for a in listed] == ["John Smith"]


def test_people_is_optional_and_the_rest_of_the_row_is_unchanged():
    """1.0-1.05 decode type, count, shares and value; `people` is new and may be missing."""
    old = {"type": "Sells", "count": 67, "shares": "52K", "value": "$17.6M"}
    row = InsiderTransactionResponse.model_validate(old)
    assert row.people is None and row.model_dump() == {**old, "people": None}
    assert InsiderTransactionResponse.model_validate({**old, "people": 4}).people == 4


def test_every_prompt_counts_trades_and_people():
    out = _collected(_teslas_67_lines())
    evidence, report = C.build_financial_context(out), _report(out)
    assert "Sells 10 by 4 insiders (" in evidence and "Sells 67" not in evidence
    assert "Sells 10 by 4 insiders (" in np_.build_module_digest(report)


# ═══ R5: the normal range, and what is said about the news ═══════════════════════════════════

def _sessions(n, last=date(2026, 12, 24)):
    """The last ``n`` weekdays up to ``last``."""
    days, day = [], last
    while len(days) < n:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return days[::-1]


def _random_walk(seed):
    """~200 sessions of a stock whose daily swing and last days differ per seed."""
    rng = random.Random(seed)
    sigma = rng.uniform(0.004, 0.05)
    prices = [100.0]
    for i in range(199):
        push = rng.uniform(-3, 3) * sigma if i >= 194 else 0.0
        prices.append(max(prices[-1] * (1 + rng.gauss(0, sigma) + push), 0.5))
    return [round(p, 4) for p in prices]


def _price_card(prices, **kw):
    dates = _sessions(len(prices))
    return C._build_price_action(prices, prices[-1], [], [], recent_price_dates=dates,
                                 today=dates[-1], **kw)


def test_a_move_called_typical_is_inside_the_printed_range_and_any_other_is_outside():
    """The defect: every move between one and two sigma was "larger than this stock usually
    moves" under a range that contained it."""
    seen = {"Typical": 0, "larger": 0, "hidden": 0}
    for seed in range(120):
        card = _price_card(_random_walk(seed))
        move, band = abs(card["change_pct"]), card["expected_band_pct"]
        if card["_floor"]:
            assert band is None, "a move the size floor lifted prints no range"
            seen["hidden"] += 1
        elif card["tier"] == "Typical":
            assert move <= band + 0.06, (seed, card["tier"], move, band)     # 0.05 is the rounding
            seen["Typical"] += 1
        else:
            assert move >= band - 0.06, (seed, card["tier"], move, band)
            seen["larger"] += 1
    assert min(seen.values()) >= 5, seen


def test_a_move_measured_since_a_report_follows_the_same_line():
    seen = 0
    for seed in range(60):
        prices = _random_walk(seed)
        prices.append(round(prices[-1] * 0.78, 4))                # a crash the day after a report
        dates = _sessions(len(prices))
        card = C._build_price_action(
            prices, prices[-1], [dates[-2].isoformat()], [], recent_price_dates=dates, today=dates[-1])
        if card["event"] and not card["_floor"]:
            seen += 1
            assert card["tier"] != "Typical" and abs(card["change_pct"]) >= card["expected_band_pct"] - 0.06
    assert seen >= 5


def test_the_range_is_one_sigma_over_the_windows_sessions():
    card = _price_card(_random_walk(3))
    assert card["expected_band_pct"] == pytest.approx(
        card["sigma_daily_pct"] * math.sqrt(card["_change_days"]), rel=0.01)


# ── stored reports, corrected on read ────────────────────────────────

# The price cards of three stored reports (2026-12): two sigma in the range.
_NKE = {"change_pct": -16.5, "direction": "down", "window_label": "Last 45 Days", "tier": "Notable",
        "tag": "Notable", "z_score": 1.34, "sigma_daily_pct": 2.17, "_change_days": 32,
        "expected_band_pct": 24.58, "current_price": 60.0, "prices": [72.0, 60.0]}
_TER = {"change_pct": -13.7, "direction": "down", "window_label": "Last 7 Days", "tier": "Notable",
        "tag": "Notable", "z_score": 1.1, "sigma_daily_pct": 5.58, "_change_days": 5,
        "expected_band_pct": 24.94, "current_price": 345.0, "prices": [400.0, 345.0]}
_PLUG = {"change_pct": 15.8, "direction": "up", "window_label": "Last 30 Days", "tier": "Typical",
         "tag": "Typical", "z_score": 0.64, "sigma_daily_pct": 5.29, "_change_days": 22,
         "expected_band_pct": 49.66, "current_price": 2.0, "prices": [1.7, 2.0]}


@pytest.mark.parametrize("price, band", [(_NKE, 12.29), (_TER, 12.47), (_PLUG, 24.83)])
def test_a_stored_two_sigma_range_is_halved_once(price, band):
    report = {"symbol": "X", "price_action": price}
    before = copy.deepcopy(report)
    once = patches.apply_display_patches(report)
    assert once["price_action"] == {**price, "expected_band_pct": band}
    assert report == before, "the stored row is never changed"
    assert patches.apply_display_patches(once) is once, "a second read changes nothing"
    inside = abs(price["change_pct"]) <= band
    assert inside is (price["tier"] == "Typical"), "the size word and the range now agree"


def test_a_stored_range_without_a_session_count_is_told_by_the_z_score():
    older = {k: v for k, v in _NKE.items() if k != "_change_days"}
    assert patches.apply_display_patches({"price_action": older})["price_action"][
        "expected_band_pct"] == 12.29


@pytest.mark.parametrize("change", [
    {"expected_band_pct": None}, {"expected_band_pct": 0}, {"expected_band_pct": -24.58},
    {"expected_band_pct": NAN}, {"expected_band_pct": INF}, {"expected_band_pct": "24.58"},
    {"expected_band_pct": True}, {"expected_band_pct": 10 ** 400},
    {"expected_band_pct": 12.29},                                         # one sigma already
    {"expected_band_pct": 60.0},                                          # neither kind
    # Nothing left to tell which kind it is.
    {"_change_days": None, "z_score": None}, {"_change_days": None, "z_score": 0},
    {"_change_days": None, "z_score": 0.09}, {"_change_days": 0, "z_score": NAN},
    {"_change_days": None, "z_score": -1.34}, {"_change_days": None, "change_pct": 0},
    {"sigma_daily_pct": 0, "change_pct": None}, {"sigma_daily_pct": "2.17", "z_score": "1.34"},
])
def test_a_range_that_cannot_be_told_is_left_alone(change):
    report = {"price_action": {**_NKE, **change}}
    assert patches.apply_display_patches(report) is report


@pytest.mark.parametrize("price", [None, [], "x", 5, {}])
def test_a_malformed_price_card_is_left_alone(price):
    report = {"price_action": price}
    assert patches.apply_display_patches(report) is report


def test_the_new_builders_range_is_never_halved():
    """A report built today must not be "corrected" on its first read."""
    for seed in range(120):
        report = {"price_action": _price_card(_random_walk(seed))}
        assert patches.apply_display_patches(report) is report, seed


def test_the_app_and_the_pdf_read_the_corrected_range():
    from app.api.v1.endpoints.ticker_report import _for_caller
    from app.services import pdf_report_service as pdf

    stored = {"symbol": "NKE", "price_action": copy.deepcopy(_NKE)}
    served = _for_caller(stored, {"id": "u1", "tier": "pro"})
    assert served["price_action"]["expected_band_pct"] == 12.29
    assert pdf.build_context(stored)["price"]["expected_band_pct"] == 12.29
    assert stored["price_action"] == _NKE


# ── "no headline explains it" ────────────────────────────────────────

_DENIES_NEWS = """\
The move is not explained by any reported quarterly results or dated headlines in the window.
This move is not explained by the data since no quarterly report or dated headline appears in the window.
There was no news in the window.
The stock rose with no company news to explain it.
None of the headlines in the window explains the fall.
Neither results nor headlines explain the drop.
The shares fell in the absence of any dated headline.
No earnings report, guidance change, or headline in the window explains the decline.
The drop came without any company-specific news.
There is no dated headline or quarterly report in the window to explain the rise.
No headline, filing or report accounts for the gain.
The gain cannot be tied to a specific headline.
The decline isn't linked to any single news event.
Headlines in the window do not explain the drop.
No matched headlines explain the move.
The data shows no news catalyst for the move.
The move lacks a clear headline or report behind it.
Absent any dated headline, the rise looks like a re-rating.
The rise is unexplained by any headline.
This was not driven by company news.
There were no headlines, results or guidance changes in the window.
The drop happened with neither a quarterly report nor a headline in the window.
There is nothing in the news to explain the fall.
No quarterly report landed inside the window, and no headline explains the rise.
The 13.7% fall is not supported by any dated news.
There wasn't any news in the window.
There wasn’t any news in the window.
The data does not show any headline that explains the rise.
The move isn't matched by a dated headline.
It came with no clear trigger in the headlines.
News flow in the window does not explain the decline.
The fall is not due to news.
Nor do any headlines explain the move.
No quarterly results in the window or dated headlines explain it.
This is a company-specific move, not explained by the results or the headlines in the window.
No part of the drop is explained by headlines.
The rise is not a reaction to news.
There is a lack of news in the window.
This drop cannot be explained by the news in the window.
No article in the window explains the drop.
The move lacks news.
The stock fell without news.
The company had no news in the window.
The chart window holds no dated headline.
The stock moved with no quarterly report, no dated headline and no market help.
Nothing in the headlines explains it.
The drop is unexplained by any dated headline or report.
The data holds no results or headlines that explain the drop.
There is no quarterly report in the window and no headline that explains the rise.
No reported results or company headlines explain the 12.7% rise.
The move has no clear link to news or results in the window.
With no results or headlines in the window, the cause is not confirmed.
The gain isn't explained by the data, as no quarterly report or headline falls in the window.
Without a report or a headline in the window, no cause is confirmed.
This move remains unexplained: no earnings, no headline and a flat market.
No catalyst or headline is flagged in the window.
The slide happened without a catalyst, a headline or a report.
The company did not publish any news in the window.
The rise does not come with any news.
This drop is not explained by the available news.
The headlines in the window do not explain the fall.
No news accounts for it.
The rise came with no headlines.
NO HEADLINES IN THE WINDOW EXPLAIN IT.
The move is not explained by headlines or results.
There was little news in the window.
There was little in the way of news.
There was little in the headlines to explain it.
The move came on scant news.
Zero headlines explain the drop.
The stock fell on sparse company news.
There was hardly any news in the window.
There was barely any news over the period.
There was scarcely any company news.
There was not much news in the window.
There was a dearth of headlines.
The window was void of news.
The period was free of company news.
A quiet news window offers no explanation.
It was a silent news week for the company.
The stock slid on a thin news day.
The stock fell on a slow news day.
The window was light on news.
The period was short on company headlines.
The company was quiet on the news front.
There was nothing on the news front.
All stayed calm on the company news front.
In a news vacuum, the stock fell 13.7%.
The slide came in a news void.
The decline is news free.
In a news-free week, the stock slid.
News flow was quiet over the window.
The newsflow was quiet.
The news tape was empty.
The news feed was blank.
News coverage was light during the window.
News in the window stayed very thin.
Company news was scarce.
Recent headlines were quiet.
The headlines are silent on the cause.
The headlines offer no explanation.
The news offers no clear reason for the move.
The available news provides no clue.
Headlines give little reason for the slide.
The headlines hold no answer for the drop.
The headlines do not point to a cause.
No catalyst was reported in the window.
No event in the window explains it.
No corporate event accounts for the move.
No company announcements explain the move.
No press release or filing explains the drop.
No announcement lines up with the drop.
No filings were disclosed in the period.
No new developments explain the rise.
There were no company-specific developments in the window.
With no event in the window, the cause is not confirmed.
The stock fell without a catalyst in the window.
The move happened without any announcement from the company in the window.
No major development was announced during this window.
There is nothing dated in the window that explains the fall.
Nothing was announced in the window.
Nothing new was reported.
The company announced nothing during the window.
The company published nothing new over the period.
Beyond the weak market, no filing explains the drop.
Other than the Dec 9 recall, there was little news.""".splitlines()

_HONEST_ABOUT_NEWS = """\
No single cause is confirmed in the data for the 12.7% rise.
This move is company-specific, occurring without a confirmed catalyst in the window.
The fall was driven not by the results but by news of a recall.
The shares did not react to the news.
This was not routine, news of a takeover bid lifted the shares.
There was no report in the window, and news of the deal sent the shares up 9%.
The drop is not explained by the Dec 12 headline, which came after most of it.
News Corp fell 8.2% with no quarterly report in the window.
The company news could not be checked for this window.
Company news was checked only back to Dec 23, and no single cause is confirmed.
Headline risk around tariffs did not fade.
The shares fell 9% on news of a Justice Department probe.
No quarterly report landed in the window; news of the FDA decision drove the gain.
The stock did not recover after the headline about the export ban.
The headline EPS beat did not help, because guidance was cut.
No single cause is confirmed, but headlines point to a regulatory probe.
The market did not move, so the deal news is the likely cause.
The shares kept falling even though the news was not bad.
The move came before the news, so it was not the cause.
The fall is not a reaction to the Dec 12 news.
It is not clear whether the merger news or the weak market weighed more.
There was no change in guidance in the news release.
The stock never recovered from news of the recall.
The recall news does not explain the whole fall.
News that came after the drop does not explain it.
No single cause is confirmed in the data, while older news was not checked.
No report is due in the window, with headlines about tariffs weighing on the group.
The cause is not confirmed: headlines on the deal came later.
Nothing in the results explains it, and the FDA news came later.
There was no earnings surprise, so the tariff news is the main driver.
Not every headline was negative.
The shares slid on no fewer than three downgrade headlines.
Shares rose 27.2% with no confirmed catalyst; a single article before the window mentioned an acquisition.
The stock fell 5% even without the bad news from its supplier.
The drop does not have a single confirmed cause, and headlines since the report are mixed.
No quarterly report landed in the window to offset news of a recall.
The drop was not caused by news of the recall, which came later.
No dated catalyst explains the move beyond headlines about tariffs.
There is no doubt the news lifted the shares.
The company did not report in the window, and the Dec 18 headline about the export ban is the likely cause.
The market does not explain it, and the news of a probe on Dec 9 does.
Older news in the window was not checked.
The S&P 500 rose 3.0% over the same days, so the broad market does not explain this move.
A Dec 10 headline about a probe explains the fall; the results do not.
The guidance cut, not the market, explains the fall, and the news came on Dec 11.
The S&P 500 did not fall, and the headline from Dec 9 names a probe.
The company did not beat estimates, and the news weighed on the shares.
Not even the good news about the buyback helped.
The stock has not recovered since the Dec 9 news.
The deal news did not surprise investors.
No single cause is confirmed in the data or headlines.
No single cause is confirmed. The company reported results on Dec 17.
Intel fell sharply into its report; the noise-cancelling unit was not a factor.
Micron fell on a Reuters report, not on results.
Shares fell after the company said it would not pay a dividend, news that hit the whole group.
The news of the recall, not the results, explains the fall.
Results were not the driver; headlines on the export ban were.
The shares never traded below the price seen before the news.
It did not help that headlines about tariffs returned.
The regulator did not approve the drug, and this news drove the fall.
No other bank fell as much on the news.
Investors did not welcome the news of the share sale.
The stock did not fall because of the news; it fell with the market.
The fall is not explained by the Dec 12 headlines, which came later.
The Dec 12 headlines do not explain the fall.
This news does not explain the whole fall.
News.
Headlines
There was a little news in the window: a contract renewal.
The shares changed little on news of the deal.
There was little reaction to the news.
The market gave little weight to the news.
The stock was quiet until news of the bid.
The stock was quiet despite news of a probe.
The stock was quiet on the news and fell two days later.
Trading was quiet on the day of the news.
Trading was thin before the news.
The quiet start to the window ended with the Dec 9 headline.
The deal news was thin on detail.
The deal news is silent on price.
The headlines are light on detail about the probe.
The news has been silent about the size of the fine.
News of the deal was quiet confirmation of the plan.
The news flow picked up after Dec 9.
The recall news offers no explanation for the earlier fall.
The Dec 9 headline gives no reason for the recall.
The headlines give no reason to expect a quick recovery.
The news gives no reason for concern.
The news gives no guidance for next year.
The headlines do not point to a quick recovery.
No catalyst was reported in the window other than the Dec 9 recall.
No event was reported in the window except the Dec 9 recall.
No event besides the Dec 9 recall explains the fall.
No events apart from the recall were reported in the window.
No filing aside from the notice explains the fall.
Nothing was reported beyond the Dec 9 recall.
News flow was quiet until the FDA decision on Dec 3.
No catalyst was flagged in the window in the news that was read.
There was little news beyond the Dec 9 recall.
No catalyst in the window is confirmed.
No event in the window was clearly confirmed as the cause.
The stock fell without a scheduled event in the window.
There is no dividend event in the window.
No earnings event falls in the window.
There was no earnings announcement in the window.
No quarterly filing landed in the window.
No single event explains the fall.
No other event in the window comes close to the FDA approval.
No event explains the whole fall, but the Dec 9 recall explains part of it.
No event is needed to explain a move this small in the window.
Without the Dec 9 filing in the window, the fall would be hard to explain.
The guidance cut is the only event in the window, and it explains the fall.
No dividend cut was announced.
No merger was announced, but the headline on Dec 9 names a bidder.
The company has not commented on the Dec 9 headline.
The company published nothing that changed its guidance.""".splitlines()


def test_a_sentence_that_denies_the_news_is_found_and_an_honest_one_is_not():
    assert [s for s in _DENIES_NEWS if not np_._pa_denies_news(s)] == []
    assert [s for s in _HONEST_ABOUT_NEWS if np_._pa_denies_news(s)] == []
    assert not np_._pa_denies_news("") and not np_._pa_denies_news("   ")


def _each(*families):
    """[("Insiders are {}.", "bullish|wary"), ...] -> every sentence."""
    return [template.format(word) for template, words in families for word in words.split("|")]


_NEWS_DENIED_IN_OTHER_WORDS = _each(
    ("The headlines do not point to {}.", "a cause|any cause|a clear reason|a trigger|any single driver"),
    ("The headlines {} explain the move.", "do not|don't|don\u2019t|did not|didn't|can not|cannot|can't|can\u2019t|"
                                           "could not|couldn't|fail to|failed to"),
    ("Recent news {} explain the move.", "does not|doesn't|fails to"),
    ("There was {} news about the company in the window.", "little|scant|zero|sparse"),
    ("No {} was found in the news that was read.", "headline|dated headline|matched headline"),
    ("In the news that was read, no {} explains the move.", "headline|article"),
    ("It was a {} news week.", "quiet|silent|thin|slow"),
    ("The window was {} on news.", "light|thin|short"),
    ("The window was {} of news.", "devoid|void|free"),
    ("The company was {} on the news front.", "quiet|silent|calm|very quiet"),
    ("There was {} on the news front.", "nothing|little|little new"),
    ("The news {} quiet.", "flow was|tape was|feed was|wire was|cycle was|coverage was|is|has been|stayed|"
                           "remained|went|ran|was very|was unusually"),
    ("The headlines were {}.", "quiet|silent|empty|blank|thin|light|sparse|scarce"),
    ("The headlines are silent {}.", "on the cause|on the reason|on why|about the move|about cause"),
    ("The news {} no reason for the move.", "offers|offered|gives|provides|provided|holds"),
    ("The news offers no {}.", "explanation|reason|cause|answer|clue|clear single reason"),
    ("The headlines give no reason for {} fall.", "the|this|that|its|a 9%"),
    ("The {} news was quiet.", "available|recent|latest|dated|matched|reported|company"),
    ("No {} was reported.", "catalyst|event|announcement|press release|filing|development"),
    ("No catalyst {}.", "explains it|explained it|accounts for it|account for it|lines up|was reported|"
                        "has been announced|was disclosed|was published"),
    ("No filings {}.", "explain it|were announced|have been published|line up"),
    ("No event landed {}.", "in the window|during the window|over the period|within that period|inside this window|"
                            "in the reported window"),
    ("The stock fell without {} explained by it.", "a filing that|any event we could see|an event nobody"),
    ("{} during the window.", "Nothing was reported|Nothing has been announced|Nothing was disclosed|"
                              "Nothing new was published|The company reported nothing|It announced nothing|"
                              "It disclosed nothing new|The company published nothing"),
    ("The company announced nothing {}.", "in the window|during that week|over this period|within the window"),
)
_HONEST_ABOUT_NEWS_IN_OTHER_WORDS = _each(
    ("The stock moved little {} news of the probe.", "until|despite|amid|through"),
    ("The company said little about news of a probe{}.", ""),
    ("The headlines are silent on {}.", "price|the size of the fine|a date"),
    ("The headlines give no reason {}.", "to sell|for concern|for investors to leave"),
    ("No {} filing landed in the window.", "single|other|confirmed|scheduled|upcoming|due|quarterly|earnings|"
                                           "results|guidance|dividend"),
    ("Without {} filing in the window, the fall would be hard to explain.", "the|its|one"),
    ("No event is {} to explain a fall in the window.", "confirmed|needed|required|due|scheduled|planned|expected"),
    ("There was no catalyst from {} in the window, since results come on Jan 28.", "earnings"),
    ("The {} news from China weighed on the group.", "slow|quiet|thin"),
    ("No event explains {} fall.", "the whole|the full|the entire|all the|the whole of the"),
    ("No filing in the window {} confirmed as the cause.", "is|was|is yet"),
    ("No filings in the window {} confirmed as the cause.", "are|were"),
    ("No event {} the recall was reported.", "beyond|except|besides|other than|apart from|aside from"),
    ("News flow was quiet {}.", "until the FDA decision|beyond the recall|except for the recall"),
    # what the prompt itself says when no event is known
    ("No {} was reported in the news that was read.", "event|catalyst|specific catalyst"),
    ("With no {} flagged in the news that was read, rates are the likely driver.", "event|cause|catalyst|clear cause"),
    ("In the news {}, no event explains the move.", "read|that was read|we read"),
)


# The same claim without the word "news", or with it at the front (2026-12-30: two writers who had
# not seen the filter got 91 of 122 such sentences past it).
_NOTHING_HAPPENED = _each(
    ("It was a {} month.", "newsless|news-free|headline-free|headlineless|event-free|catalyst free|announcementless|uneventful"),
    ("The month passed uneventfully{}.", ""),
    ("The stock fell during {}.", "a news blackout|a news drought|an information vacuum|a media void"),
    ("The stock {}.", "traded in a vacuum|jumped out of nowhere|rose on air|rose on thin air|"
                      "stayed out of the headlines"),
    ("The {} silent while the price fell.",
     "company was|firm stayed|management was|boardroom was|newswire was|wires were|wire was|press was|media were|"
     "newsroom was|tape was|company itself had been"),
    ("The company went {} during the fall.", "silent|quiet|mum|dark"),
    ("The press was silent about the {}.", "company|stock|share|shares|move"),
    ("There was silence {} the company.", "from"),
    ("It {} quiet at the company.", "was all|has been all|is all"),
    ("All {} quiet at the company.", "was|is|has been"),
    ("The price slid through a {}.", "silent month|quiet week|blank stretch|empty period|quiet spell|quiet window|"
                                     "quiet pre-holiday week|run of silent weeks"),
    ("The {} was blank.", "calendar|record|pipeline|wire|tape|window|news calendar for the month"),
    ("The calendar was {}.", "empty|blank"),
    ("The company {} nothing.", "said|says nothing, or almost|released|release|published|publish|announced|announce|"
                                "offered|gave|had|had next to"),
    ("The stock fell, with nothing {}.", "to explain it"),
    ("The company was saying nothing{}.", "| at all"),
    ("Nothing {} in those weeks.", "happened|at all happened|occurred|surfaced|emerged|newsworthy took place|was filed|"
                                   "new came|landed|had been published|preceded it"),
    ("There was nothing {}.", "from the company|from the firm"),
    ("Nothing on the {} explains the fall.", "wire|tape"),
    ("Nothing {} the wire.", "hit"),
    ("Nothing reported {} those weeks can explain the fall.", "in|during|over|within"),
    ("Nothing {} in those weeks can explain the fall.", "announced|disclosed"),
    ("{} anything about the company.", "Nobody reported|No one published|Nobody has announced"),
    ("The company {} announced any new events.", "has not|hasn't|hasn\u2019t|have not"),
    ("The company did not announce {}.", "anything|any news story|any clear catalyst|any filing"),
    ("Neither the company nor the press {} anything.", "produced|published|said|reported|announced|released|issued|"
                                                       "offered"),
    ("It fell with neither {} nor rumors.", "filings|filing|press announcements|news|an event|press releases"),
    ("The stock fell {} catalyst.", "absent any|in the absence of a|devoid of any|free of any|amid a dearth of real|"
                                    "with a lack of any|and lacks a|and lacked a|lacking a clear|without a"),
    ("One looks in vain for {} event.", "an|any"),
    ("The stock rose without {}.", "being told anything new|hearing from the company|learning anything|"
                                   "a word from the company"),
    ("The slide was {} anything the company said.", "not prompted by|never tied to|not at all linked to"),
    ("Nothing in {} explains the gain.", "the public record|its filings|the releases|the calendar"),
    ("{} is on record for those weeks.",
     "No catalyst|No trigger|No event|No development|No announcement|No disclosure|No filing|No update|No story|"
     "No press release|No fresh information|No new information|No outside information|Zero events|Not one event|"
     "Not any event|Not a single event|No stories"),
    ("The price fell with no {} event.",
     "obvious|clear|material|notable|visible|fresh|new|company|company-specific|corporate|outside|"
     "public|reported|reportable|newsworthy|recent|major|real|specific|clear company-specific"),
    ("It rose without {} event.", "any|a single|even an"),
    ("There was no trigger in {}.", "the window|the whole window|the period|the data|the record"),
    ("There was no announcement {} explain the fall.", "to"),
    ("No report, filing or statement {} the drop.", "preceded"),
    ("The month offered no earnings, no deals {} no {}.".replace("{}", "{0}", 1).replace(" {}.", " updates."), "and|or"),
    ("It saw no deals, no earnings, and no {}.", "news|new filings"),
    ("Asked for events, {}.", "there were none|there was none|the period produced none"),
    ("Of the usual reports none {}.", "occurred|ran|came|appeared|emerged"),
    ("None of the {} explains the move.", "news|headlines"),
    ("Few headlines {}.", "appeared|ran|came|emerged"),
    ("Little was {} about the company.", "reported|said|published"),
    ("Little was said about the stock{}.", ""),
    ("Company news {}.", "dried up|had dried up|has vanished|flow ran dry"),
    ("A headline never {}.", "came|existed|arrived|appeared|ran"),
    ("It waited for headlines that never {}.", "came"),
    ("The {} ignored the company.", "news cycle|press|media"),
    ("The press overlooked the company{}.", ""),
    ("{} scarce.", "News about the company was|News on the stock was|News of the firm is|Events were|Announcements were|"
                   "Developments remained|Updates stayed"),
    ("Events {} scarce.", "is|are|were|remained|stayed"),
    ("Events were {}.", "missing|absent|scarce|lacking|nonexistent|non-existent|simply missing"),
    ("Not a {} of news came out.", "whisper|word|hint|trace"),
    ("The rally unfolded against a {} news calendar.", "blank|empty"),
    ("The news was {}.", "missing|nonexistent|non-existent"),
    ("The news offers no reason for {}.", "the move|this 9% fall|its drop|a decline|the slide|such a loss|the rise|"
                                          "the gain|the jump|the climb|the rally|the surge|the slump|the swing|the change|"
                                          "the retreat|the advance|the selloff|the pullback|the sharp fall"),
)
_SOMETHING_HAPPENED = _each(
    ("The company was {} its guidance, and the shares fell.", "silent on|quiet about|mum on"),
    ("After a quiet {} the headline on Dec 9 lifted the shares.", "week|month"),
    ("In a quiet week for the {}, the approval on Dec 4 drove the gain.", "market|broad market|sector|industry"),
    ("The company announced nothing {}.", "about its dividend|on guidance|of the kind it had hinted at|since the recall|"
                                          "new about the merger|more on the probe|further about it|"
                                          "that changed its guidance|else"),
    ("Nothing {} was announced.", "else"),
    ("Nothing {} changed its guidance.", "that happened|the company filed|in what surfaced|about what emerged|"
                                         "on what was filed"),
    ("The recall drove the fall, and nothing else {}.", "was reported in the window|happened|was filed"),
    ("Nothing in the {} explains the fall.", "announcement|new filing"),
    ("There is nothing new {} the merger.", "about|on|for|in"),
    ("The company has not announced any {}.", "change to its guidance|new dividend"),
    ("The company did not announce anything {} its dividend.", "about|on"),
    ("Neither the company nor the agency has {}.", "confirmed the report|said anything about the date"),
    ("The company gave no update {}.", "to its guidance|to their plan|to the forecast|in the lawsuit|on the trial|"
                                       "about the trial|regarding the trial"),
    ("There was no announcement that {} guidance.", "changed|altered"),
    ("No event is {}.", "confirmed|scheduled|due before Jan 28|planned|expected|needed to explain it|required"),
    ("No filing has been made since the {}.", "recall"),
    ("A downgrade hit the shares, and no company announcement {}.", "followed"),
    ("No event {} the whole fall.", "explains|by itself explains|accounts for|explained"),
    ("No event explains {} fall.", "the full|the entire|all the|all of the"),
    ("There was no catalyst from {}.", "earnings|results|the results"),
    ("No developments in the {} were reported in the window.", "lawsuit|patent case"),
    ("News flow was light for the {}, but the company reported results on Dec 17.", "sector|market|industry"),
    ("The news gives no reason for the {}.", "delay|resignation|date"),
    # true of what was read
    ("None of the {} read names a cause.", "headlines|articles"),
    ("No event stands out in the {} read.", "headlines|articles|stories"),
    ("Nothing in the articles {} confirms why the price jumped.", "read|we read|that we read|that were read"),
    ("No headline {} explains the move.", "that was read|we read"),
    ("The headlines read name a probe, and no event {} them stands out.", "in"),
)


def test_nothing_happened_is_found_in_other_words_and_what_did_happen_is_not():
    assert [s for s in _NOTHING_HAPPENED if not np_._pa_denies_news(s)] == []
    assert [s for s in _SOMETHING_HAPPENED if np_._pa_denies_news(s)] == []


# "No other headline" stands beside the one just named, and that one was thrown away with it: the
# card then said "No single cause is confirmed" of a guidance cut its own text had named
# (2026-12-30). After another denial "no other" is one more.
_CUT = "It followed the Dec 9 headline that Acme cut its full-year guidance."
_NO_OTHER_NEWS_BESIDE_ONE = _each(
    (_CUT + " No other {} explains the drop.", "headline|news|company news|dated headline|company news in the window|"
                                               "recent company headline|news item|big new outside company headline"),
    (_CUT + " {} other headlines touched the company.", "Few|No"),
    (_CUT + " There was {} news in the window.", "no other|little other"),
    (_CUT + " It came {} news from the company.", "without other|without any other|absent any other|absent other"),
    (_CUT + " The {} do not explain the drop.", "other headlines|other headlines in the window|other news articles"),
    ("The drop followed the recall. It is not {} any other headline in the window.", "explained by|tied to"),
    ("The drop is explained by the recall, not by {} other headline.", "any"),
    ("The stock fell after the Dec 9 recall, and no other {}.", "dated headline explains the size of the drop|"
                                                               "event in the window comes close|filing explains it"),
    # the card's own answer, and one that leaves room for a cause
    ("No headline{} confirmed as the cause.", " is| was| has been| is yet| in the window is| or filing is|, filing or event is"),
    ("No headlines {} confirmed as the cause.", "are|were|have been|or filings are"),
    ("No news {} is confirmed as the cause.", "item|story|event"),
    ("No news {} are confirmed as the cause.", "items|stories|events"),
    ("No single headline {} drop.", "explains the whole|explained the entire|accounts for the full|accounted for all the|"
                                    "explains all of the"),
    ("No headlines {} the entire drop.", "explain|account for"),
)
_NO_OTHER_NEWS_AFTER_A_DENIAL = _each(
    ("{} and no other headline explains the drop.", "No results were due,|Results did not land in the window,|"
     "Results didn't land in the window,|Results didn\u2019t land in the window,|It never reported,|"
     "Nothing in the results stands out,|None of the results stands out,|Neither report explains it,|"
     "It fell without a report,|It cannot be the results,|The results lack a surprise,|The results lacked a surprise,|"
     "The window lacks a report,|Lacking a report it drifted,|A report was absent,|Nor did it report,"),
    ("{} No other headline explains the drop.", "The company reported no results in the window.|"
                                                "Results were not due until January."),
    ("{} no other event in the window explains the drop.", "No earnings report landed in the window, and|"
                                                           "The company did not report in the window."),
    ("No results were due, and no other {} was made.", "announcement|company announcement|big company announcement"),
    ("The move was not tied to earnings {} any other company news.", "or|nor"),
    ("The drop came without {} any other headline.", "an earnings report or"),
    ("It fell with no filing, headline or {} behind it.", "other news"),
    ("Neither results nor {} explains the slide.", "any other headline"),
    ("No {} explains the drop.", "headline|headline or filing|news event"),
    ("No headline explained the drop {}.", "at all"),
)


def test_no_other_headline_is_honest_beside_the_one_that_was_named():
    assert [s for s in _NO_OTHER_NEWS_BESIDE_ONE if np_._pa_denies_news(s)] == []
    assert [s for s in _NO_OTHER_NEWS_AFTER_A_DENIAL if not np_._pa_denies_news(s)] == []


@pytest.mark.parametrize("last", [
    "No other company news in the window explains the drop.", "No other headline in the window stands out.",
    "No headline is confirmed as the cause of the rest.",
])
def test_the_headline_that_was_named_stays_in_the_card(last):
    card = {
        "change_pct": -9.0, "direction": "down", "window_label": "Last 14 Days", "tier": "Notable",
        "_news_scanned": True, "_news_unavailable": False, "_news_truncated": False,
        "_news_oldest": "2026-12-01", "_window_start": "2026-12-05", "_last_bar": "2026-12-24",
        "_news_headlines": [{"date": "2026-12-09", "title": "Acme cuts full-year guidance"}],
        "_market": {"change_pct": 1.0, "read": "company_specific"}, "_floor": None, "event": None,
        "_earnings": None,
    }
    text = f"The stock fell 9.0% over the last 14 days while the S&P 500 rose 1.0%. {_CUT} {last}"
    assert np_.guard_price_action_narrative(text, card, "ACME") == text
    denied = np_.guard_price_action_narrative(text.replace(_CUT, "No results were due."), card, "ACME")
    assert (denied == np_.price_action_fact_text(card)) is ("other" in last)


def test_every_word_that_denies_the_news_is_found_and_its_honest_neighbours_are_not():
    assert [s for s in _NEWS_DENIED_IN_OTHER_WORDS if not np_._pa_denies_news(s)] == []
    assert [s for s in _HONEST_ABOUT_NEWS_IN_OTHER_WORDS if np_._pa_denies_news(s)] == []


def test_the_denial_is_found_beside_honest_sentences():
    honest = "The stock rose 12.7% over the last 14 days. "
    for sentence in _DENIES_NEWS:
        assert np_._pa_denies_news(honest + sentence), sentence
        assert np_._pa_denies_news(f"{sentence} {honest}"), sentence


def test_a_very_long_text_is_read_quickly():
    """No pattern may back-track over a degenerate answer: it runs inside a paid report."""
    started = time.perf_counter()
    for text in ("no " + "a, " * 4000 + "news", "not " + "explained " * 3000 + "news",
                 "the " * 5000 + "headline", "no quarterly or " * 2000 + "headline.",
                 "headline " + "in the window " * 3000 + "do not explain", "news " * 3000,
                 "little in the way of " * 3000 + "news", "quiet on the " * 3000 + "news front",
                 "no " + "new " * 9000 + "event explains", "no a b c d event a b c d " * 1500,
                 "nothing new was " * 3000 + "reported", "the news offers no " * 3000,
                 "news flow in the window " * 2000, "until " * 6000 + "news", "9" * 60000 + " news"):
        np_._pa_denies_news(text)
        np_.guard_key_management_insight(text + " sales tax " * 2000, {}, [1.0])
    assert time.perf_counter() - started < 20


# Tesla's card of 2026-12-27: news read from Dec 23 only, the window opened on Dec 9.
_TSLA = {
    "change_pct": 12.7, "direction": "up", "window_label": "Last 14 Days", "tier": "Notable",
    "z_score": 1.17, "sigma_daily_pct": 3.3, "_change_days": 11, "_news_scanned": True,
    "_news_unavailable": False, "_news_truncated": True, "_news_oldest": "2026-12-23",
    "_news_headlines": [], "_window_start": "2026-12-09", "_last_bar": "2026-12-24",
    "_market": {"change_pct": 1.1, "read": "company_specific"}, "_floor": None, "event": None,
    "_earnings": None,
}
_TSLA_TEXT = ("Tesla rose 12.7% over the last 14 days. The move is not explained by any reported "
              "quarterly results or dated headlines in the window.")
_TSLA_FACTS = ("The stock rose 12.7% over the last 14 days while the S&P 500 rose 1.1%, so the "
               "move was specific to the company. No single cause is confirmed in the data. "
               "Company news was checked only back to Dec 23.")
# Teradyne's feed reached past the window's first day; only its list of known events was empty.
_TER_CARD = {
    **_TER, "_news_scanned": True, "_news_unavailable": False, "_news_truncated": False,
    "_news_oldest": "2026-12-07", "_news_headlines": [], "_window_start": "2026-12-17",
    "_last_bar": "2026-12-24", "_market": {"change_pct": 2.9, "read": "company_specific"},
    "_floor": None, "event": None, "_earnings": None,
}
_TER_TEXT = (
    "Teradyne fell 13.7% over the 7 days ending 2026-12-24, and no single cause is confirmed in "
    "the data for this drop. The broad market rose 2.9% over the same days, so the market does "
    "not explain the decline. This move is not explained by the data since no quarterly report or "
    "dated headline appears in the window.")


def test_the_two_wrong_stored_sentences_are_replaced_by_the_facts(caplog):
    with caplog.at_level(logging.WARNING, logger=np_.__name__):
        assert np_.guard_price_action_narrative(_TSLA_TEXT, _TSLA, "TSLA") == _TSLA_FACTS
    assert "TSLA" in caplog.text and "news denied" in caplog.text
    fixed = np_.guard_price_action_narrative(_TER_TEXT, _TER_CARD, "TER")
    assert fixed == ("The stock fell 13.7% over the last 7 days while the S&P 500 rose 2.9%, so the "
                     "move was specific to the company. No single cause is confirmed in the data.")
    assert not np_._pa_denies_news(_TSLA_FACTS) and not np_._pa_denies_news(fixed)


@pytest.mark.parametrize("text, card", [
    ("No single cause is confirmed in the data for the 16.5% drop over the last 45 days. The "
     "company reported quarterly results where EPS of 0.37 missed the 0.39 estimate by 4%, and the "
     "shares fell 5.5% across the report. This price decline is a company-specific move driven by "
     "deteriorating financial performance and growing competitive pressures.",
     {**_NKE, "_news_scanned": True, "_news_truncated": True, "_news_oldest": "2026-12-21"}),
    ("No single cause is confirmed in the data for the 27.2% gain over the last 30 days. The S&P "
     "500 rose 3.0% over the same days, so the broad market does not explain this move. This move "
     "is company-specific, occurring without a confirmed catalyst in the window.",
     {"change_pct": 27.2, "direction": "up", "window_label": "Last 30 Days", "tier": "Notable",
      "_news_scanned": True, "_news_oldest": "2026-11-20", "_news_truncated": False,
      "_floor": {"reason": "window"}}),
])
def test_an_honest_stored_text_is_kept(text, card):
    assert np_.guard_price_action_narrative(text, card, "X") == text


@pytest.mark.parametrize("change, replaced", [
    # The feed was read and held nothing at all: "no news" is a fact.
    ({"_news_oldest": None, "_news_truncated": False}, False),
    ({"_news_oldest": None, "_news_unavailable": True}, True),     # the feed failed
    ({"_news_oldest": None, "_news_scanned": False}, True),        # nobody looked
    ({"_news_oldest": "2026-12-01", "_news_truncated": False}, True),
    ({}, True),
])
def test_no_news_may_be_said_only_of_a_feed_that_was_read_and_empty(change, replaced):
    card = {**_TSLA, **change}
    answer = np_.guard_price_action_narrative(_TSLA_TEXT, card, "TSLA")
    assert (answer != _TSLA_TEXT) is replaced
    assert np_._pa_feed_was_empty(card) is not replaced


def test_a_card_stored_before_the_feeds_reach_was_kept_is_not_taken_for_an_empty_feed():
    card = {k: v for k, v in _TSLA.items() if k != "_news_oldest"}
    assert not np_._pa_feed_was_empty(card)
    assert np_.guard_price_action_narrative(_TSLA_TEXT, card, "TSLA") != _TSLA_TEXT


# ── how far the news was read, in the plain text ─────────────────────

_READ_BACK, _NOT_CHECKED = "Company news was checked only back to Dec 23.", "Company news could not be checked."


@pytest.mark.parametrize("change, ends_with", [
    ({}, _READ_BACK),
    ({"_news_unavailable": True}, _NOT_CHECKED),
    ({"_news_unavailable": True, "_news_scanned": False}, _NOT_CHECKED),
    # The whole window was read, or nobody can say how far: no sentence.
    ({"_news_truncated": False}, None),
    ({"_news_oldest": None}, None), ({"_news_oldest": "soon"}, None), ({"_news_oldest": 20261223}, None),
    # An ordinary-size move: nobody looked, and nothing is claimed.
    ({"_news_scanned": False}, None),
    # The market explains it.
    ({"_market": {"change_pct": 11.0, "read": "market_wide"}}, None),
    # A cause is named: the results, or an event found in the news.
    ({"_earnings": {"date": "2026-12-17", "position": "inside_window", "reported": True,
                    "reaction_pct": 9.0}}, None),
    ({"event": {"tag": "Legal", "date": "Dec 23"}}, None),
    # Results that came after the move, or that the shares moved against, are no cause.
    ({"_earnings": {"date": "2026-12-24", "position": "after_last_bar", "reported": True}}, _READ_BACK),
    ({"_earnings": {"date": "2026-12-17", "position": "inside_window", "reported": True,
                    "reaction_pct": -9.0}}, _READ_BACK),
])
def test_the_plain_text_says_how_far_the_news_was_read_when_no_cause_is_named(change, ends_with):
    text = np_.price_action_fact_text({**_TSLA, **change})
    if ends_with:
        assert text.endswith(ends_with) and text.count("Company news") == 1
    else:
        assert "Company news" not in text
    assert not np_._pa_denies_news(text)


# ── the instruction ──────────────────────────────────────────────────

def _price_prompt(**change):
    return np_._price_action_narrative_prompt(BUFFETT, "EVIDENCE TEXT", {"price_action": {**_TSLA, **change}})


_NEVER_DENY = "never say there was no news or no headline, or that none explains the move."


@pytest.mark.parametrize("change, event_line, listed_only", [
    ({}, "none flagged in the news that was read", True),
    ({"_news_truncated": False, "_news_oldest": "2026-12-01"},
     "none flagged in the news that was read", True),
    ({"_news_truncated": False, "_news_oldest": None},
     "none flagged in the news that was read", False),                # read, and really empty
    ({"_news_unavailable": True}, "none flagged (the news could not be checked)", False),
    ({"_news_scanned": False}, "not looked for (an ordinary-size move)", False),
    ({"event": {"tag": "Legal", "date": "Dec 23"}}, "Legal on Dec 23", True),
])
def test_the_prompt_says_what_was_read_and_never_that_nothing_happened(change, event_line, listed_only):
    prompt = _price_prompt(**change)
    assert f"CATALYST EVENT IN WINDOW: {event_line}\n" in prompt
    assert (_NEVER_DENY in prompt) is listed_only
    assert "no specific catalyst flagged in the window" not in prompt


def test_a_prompt_with_headlines_also_says_the_list_is_a_choice():
    headline = {"tag": "Legal", "date": "2026-12-23", "title": "Tesla sued over X", "site": "reuters.com",
                "title_match": True, "move_before_pct": 9.0, "move_since_pct": 3.4}
    prompt = _price_prompt(_news_headlines=[headline])
    assert "Tesla sued over X" in prompt and prompt.count(_NEVER_DENY) == 1


# ═══ R4: what insiders did, never why ════════════════════════════════════════════════════════

_NOTE = "The data does not say why an insider bought or sold: never state or suggest a reason."


def _insider(buys=0, sells=0, **extra):
    return {"sentiment": "negative", "timeframe": "Last 12 Months", "transactions": [
        {"type": "Buys", "count": buys, "people": min(buys, 2), "shares": "80K", "value": "$2.1M"},
        {"type": "Sells", "count": sells, "people": min(sells, 6), "shares": "52K", "value": "$17.6M"},
    ], **extra}


_UNAVAILABLE = {"sentiment": "neutral", "timeframe": "Insider data couldn't be loaded",
                "transactions": [], "unavailable": True}
# Words that offer a reason, a plan or a state of mind.
_MOTIVE_WORDS = ("motive", "high-conviction", "high conviction", "estate planning", "diversification",
                 "10b5-1", "tax,", "cfo selling", "expecting the business", "profit-taking")


def _insider_prompts(insider, persona=BUFFETT):
    shell = {"symbol": "TER", "key_management": {"managers": []}, "insider_data": insider,
             "insider_vital": {}}
    return (np_._key_management_insight_prompt(persona, "EVIDENCE TEXT", shell),
            np_._insider_key_insight_prompt(persona, "EVIDENCE TEXT", shell))


@pytest.mark.parametrize("persona_key", PERSONA_KEYS)
@pytest.mark.parametrize("insider", [_insider(0, 35), _insider(3, 0), _insider(5, 10)],
                         ids=["sales", "purchases", "both"])
def test_no_insider_prompt_asks_for_a_motive_and_each_forbids_one(insider, persona_key):
    for prompt in _insider_prompts(insider, get_persona_config(persona_key)):
        lowered = prompt.lower()
        assert [w for w in _MOTIVE_WORDS if w in lowered] == []
        assert prompt.count(_NOTE) == 1


@pytest.mark.parametrize("insider", [_insider(0, 0), _UNAVAILABLE, {}], ids=["none", "failed", "empty"])
def test_the_note_is_left_out_when_nobody_traded(insider):
    for prompt in _insider_prompts(insider):
        assert _NOTE not in prompt
        assert [w for w in _MOTIVE_WORDS if w in prompt.lower()] == []


def test_the_management_prompt_says_which_side_did_nothing():
    sales, purchases = _insider_prompts(_insider(0, 35))[0], _insider_prompts(_insider(3, 0))[0]
    assert "SELLS only — say that insiders sold and that none bought on the open market." in sales
    assert "BUYS only — lead with them (higher signal)." in purchases
    for prompt in (sales, purchases):
        assert "Say what insiders did, never why: no reason, no plan, no state of mind" in prompt


@pytest.mark.parametrize("insider, example", [
    (_insider(0, 35), "Insiders sold, and none bought on the open market"),
    (_insider(3, 0), "Insiders bought, and none sold on the open market"),
    (_insider(5, 10), "Insiders both bought and sold"),
    (_insider(0, 0), None),
])
def test_the_headline_example_is_true_of_the_table(insider, example):
    prompt = _insider_prompts(insider)[1]
    lead = f'Lead with the action, e.g., "{example}".' if example else "Lead with the action."
    assert f"\n{lead} Name no person and no job title: the table names none." in prompt


@pytest.mark.parametrize("table, notes", [
    ([{"type": "Buys", "count": 0, "value": "$0"}, {"type": "Sells", "count": 0, "value": "$0"}], []),
    ([{"type": "Sells", "count": 1, "value": "$5K"}], [ic.INSIDER_MOTIVE_NOTE]),
    ([{"type": "Sells", "count": 1, "value": "~$5K"}], [ic.INSIDER_VALUE_NOTE, ic.INSIDER_MOTIVE_NOTE]),
    ([{"type": "Buys", "count": 2, "value": "N/A"}], [ic.INSIDER_VALUE_NOTE, ic.INSIDER_MOTIVE_NOTE]),
    ([{"type": "Buys", "count": "2"}, "junk", None, {"count": NAN}, {"count": None}], [ic.INSIDER_MOTIVE_NOTE]),
    ([], []), (None, []), ({}, []), ("Sells", []),
])
def test_which_notes_a_table_needs(table, notes):
    assert ic.insider_prompt_notes(table) == notes


def test_the_evidence_and_the_digest_carry_the_note_only_when_someone_traded():
    """The bull and bear case and the critical factors read these two, not the insider prompts."""
    traded, quiet = _collected(_teslas_67_lines()), _collected([])
    failed = _collected([])
    failed.insider_data_partial, failed.insider_vital_partial = C._build_insider_sections([], unavailable=True)
    for out, present in ((traded, True), (quiet, False), (failed, False)):
        assert (_NOTE in C.build_financial_context(out)) is present
        assert (_NOTE in np_.build_module_digest(_report(out))) is present


def test_the_thesis_prompt_names_sales_and_people_and_no_hostile_selling():
    digest = np_.build_module_digest(_report(_collected(_teslas_67_lines())))
    prompt = np_.build_thesis_synthesis_prompt(BUFFETT, "Tesla, Inc.", "TSLA", "EVIDENCE TEXT", digest, 3, 3)
    assert 'Write "10 insider sales by 4 people vs 1 buy", not a bare "10 sales vs 1 buy"' in prompt
    assert "heavy insider selling" in prompt and "hostile insider" not in prompt
    assert _NOTE in prompt and "Sells 10 by 4 insiders" in prompt


# ── what its prompt says of a large holder ───────────────────────────

def _holder_prompt(title, percent=None, base=None):
    holder = {"name": "Sam Roe", "title": title, "percent_ownership": percent, "ownership_value": "$265.4M"}
    return np_._key_management_insight_prompt(BUFFETT, "EVIDENCE TEXT", {
        "key_management": {"top_holders": [holder], "officers": []},
        "_scoring_inputs": {"ownership_base": base},
    })


_NOT_HIS_MONEY = "never call it personal money, committed capital or conviction."


@pytest.mark.parametrize("title", [
    "10% Owner", "5%+ Owner", "Shareholder", "director", "director, 10 percent owner",
    "10% Owner through Neos Partners, LP", "5%+ Owner through several entities",
    "director, 10% Owner through Public Investment Fund", "10% Owner, shared with 2 others",
    "5%+ Owner, votes shared with others", "Shareholder, votes shared with others",
    "Shareholder, shared with 1 other", "director, votes shared with others",
    "10 percent owner, votes shared with others", "director, 10 percent owner, votes shared with others",
    "shares held through Critical Minerals Trust", "shares held through several entities",
    "director, shares held through Critical Minerals Trust", "Director, Shares held through A & B Trust",
    "shares held through Jones Trust, shared with 2 others",
])
def test_a_stake_filed_without_an_office_is_never_called_personal_money(title):
    """Two directors of SpaceX and one of USA Rare Earth hold their stakes through funds and trusts."""
    for percent in (12.0, None):
        prompt = _holder_prompt(title, percent)
        assert f'Listed as "{title}". The stake is reported on Schedule 13D/13G' in prompt
        assert _NOT_HIS_MONEY in prompt


@pytest.mark.parametrize("title", [
    "", "CEO", "director, CEO", "director, CEO, shares held through Critical Minerals Trust",
    "director, CEO, 5%+ Owner through Equatorial Trust", "CFO, votes shared with others",
    "Shareholder Relations Officer", "Vice President, Shareholder Services", "director of shares held",
    "votes shared with others, CEO", "shares held", None,
])
def test_an_office_keeps_the_prompt_as_it_was(title):
    for percent in (12.0, None):
        prompt = _holder_prompt(title, percent)
        assert "Listed as" not in prompt and _NOT_HIS_MONEY not in prompt


def test_a_stake_without_a_certain_percent_is_called_not_certain():
    """His row prints 4.15% while the filing says 6.8%: the share is not unknown, it is not certain."""
    lines = _holder_prompt("director, shares held through Critical Minerals Trust").splitlines()
    assert ("DOMINANT HOLDER: not established. Sam Roe holds ($265.4M), but the share of the company "
            "is not certain: give no percent and never call the stake dominant or small.") in lines


@pytest.mark.parametrize("holder", ["BERKSHIRE HATHAWAY INC", "NVIDIA CORP", "BlackRock, Inc."])
def test_the_largest_13f_holder_is_a_fund_manager_only_if_it_is_one(holder):
    prompt = _holder_prompt("10% Owner", 12.0, {"outside_float_pct": None, "largest_13f": [holder, 14.06]})
    assert (f"The largest holder in 13F filings is {holder} with 14.1%. If it is a fund manager, the "
            "shares belong to its clients.\n") in prompt
    assert "A fund manager holds" not in prompt


# ── the guard on the Insider & Management insight ────────────────────

_TER_INSIGHT = (
    "Insiders have engaged exclusively in 35 sales totaling 52K shares and 17.6M dollars over the "
    "past year, though this flow largely reflects routine estate planning or diversification rather "
    "than a loss of faith. Management balances these departures by actively shrinking the share base "
    "through buybacks while returning cash via a 0.23% dividend yield. Overall, capital allocation "
    "remains shareholder friendly even as internal ownership relies more on structural alignment "
    "than fresh open market purchases.")
_NKE_INSIGHT = (
    "Insiders stepped up with notable open market purchases to back their conviction, outweighing "
    "routine diversification sales. Capital allocation balances a 4.93% dividend yield while keeping "
    "share counts steady without reckless dilution. Management demonstrates shareholder alignment by "
    "funding payouts while protecting equity value.")
_FPS_INSIGHT = (
    "Although Peter Jonna anchors the cap table with a 3.72% stake, recent insider selling "
    "overshadows a small open market buy of 80000 shares. Meanwhile, management compounds dilution "
    "by paying no dividend and halting buybacks, eroding per share ownership while keeping capital "
    "trapped inside the business.")
_PLUG_INSIGHT = (
    "With no dominant shareholder and recent insider activity showing one small buy against six "
    "larger sales, management's direct financial alignment appears limited. Further, despite a small "
    "dividend, the company is net diluting shareholders, with stock compensation outpacing buybacks "
    "and eroding per share ownership.")
_SOLD = "Insiders sold shares in the last 12 months and bought none on the open market. The data does not say why."
_BOUGHT = "Insiders bought shares in the last 12 months and sold none on the open market. The data does not say why."
_BOTH = "Insiders both bought and sold shares in the last 12 months. The data does not say why."
_NOBODY = "No insider bought or sold shares on the open market in the last 12 months."


@pytest.mark.parametrize("stored, insider, given, shown", [
    (_TER_INSIGHT, _insider(0, 35), [0.23], f"{_SOLD} {_TER_INSIGHT.split('. ', 1)[1]}"),
    (_NKE_INSIGHT, _insider(5, 10), [4.93], f"{_BOTH} {_NKE_INSIGHT.split('. ', 1)[1]}"),
    (_FPS_INSIGHT, _insider(1, 1), [37.2], f"{_BOTH} {_FPS_INSIGHT.split('. ', 1)[1]}"),
    (_PLUG_INSIGHT, _insider(1, 6), [], _PLUG_INSIGHT),
], ids=["Teradyne", "Nike", "Forgent", "Plug"])
def test_the_stored_insights_lose_only_their_untrue_sentence(stored, insider, given, shown, caplog):
    before = copy.deepcopy(insider)
    with caplog.at_level(logging.WARNING, logger=np_.__name__):
        assert np_.guard_key_management_insight(stored, insider, given, "TER") == shown
    assert insider == before
    assert ("[insider-guard]" in caplog.text and "ticker=TER" in caplog.text) is (shown != stored)


_GIVES_A_REASON = """\
Insiders sold stock for routine tax planning.
The selling was done under 10b5-1 plans.
Executives trimmed holdings to diversify their wealth.
Insider sales reflect scheduled share sales, not worry.
Directors bought shares, a sign of confidence in the turnaround.
The open market purchases back up management's conviction.
Insiders cashed in gains.
Profit taking by executives dominates.
Insider sales are likely liquidity driven.
Sales were made to cover taxes on vested stock.
The sales look routine.
Pre-arranged sales explain most of the activity.
Prearranged sales explain most of the activity.
Insider activity reflects ordinary course diversification.
Insiders believe the shares are cheap, so they bought.
Insiders are betting on a rebound with open market buys.
Selling by executives points to lost confidence.
Insider selling looks tax driven.
Insiders sold for tax and estate reasons, not doubt.
The purchases signal optimism about the turnaround.
Insider sales look like portfolio diversification.
Executives sold to diversify.
Insiders took profits after the rally by selling 12K shares.
The sales came from a pre planned trading plan.
Executives sold stock to pay their taxes.
Insider buying shows strong belief in the business.
The CEO sold shares to diversify his holdings.
Sales reflect personal financial planning.
Insider selling is light and appears routine rather than a red flag.
Recent selling looks more like diversification than a warning.
Insiders have been net sellers, though the scale suggests portfolio rebalancing.
The lone buy signals insiders see value.
Insider buying suggests management views the stock as cheap.
Insider sales reflect the normal course of business.
The selling is unrelated to the business outlook.
Officers trimmed their stakes for tax reasons.
Executives dumped stock under pre-set plans.
Insider purchases show trust in the strategy.
Insiders bought because they believe in the turnaround.
Directors reduced their holdings to raise cash.
Insider selling is just profit-taking after a long rally.
The CFO's sales were scheduled sales.
Insiders sold for diversification.
Sales by insiders were for taxes.
Insiders sold to cover their tax bills.
Management's purchases, though small, speak to their confidence.
Insider selling was routine; the buyback was not.
Insiders are bullish, with 3 purchases and no sales.
Insider buying suggests executives are upbeat.
Insiders sold, a sign they doubt the turnaround.
Directors bought because they expect a rebound.
Insider sales are mostly compensation related.
The sales came from vested stock awards.
Executives sold shares ahead of retirement.
Insider sales funded charitable gifts.
Insider selling looks normal for a company this size.
This is typical insider selling.
The selling is business as usual.
Insiders sold for estate reasons.
Insider purchases underline their commitment to the company.
Executives sold shares to exercise options.
Insiders sold to fund a home purchase.
Insider sales tied to vesting dominate.
The sales were automatic.
Selling by insiders reflects a need for cash.
Insiders sold because of taxes.
The insider sales are not a sign of worry.
Insider sales are part of a regular program.
Executives regularly sell shares as part of compensation.
The insider buying is a vote of confidence.
Insiders want to own more, buying 80K shares.
Insider selling likely reflects personal cash needs rather than a change in outlook.
Insiders sold to meet cash needs.
Insiders have been monetizing their equity awards through steady sales.
The sales look like standard compensation monetization.
Insiders sold stock they received as pay.
Insider sales stem from RSU vesting.
Insiders sold following the vesting of awards.
Executives sold after their shares vested.
Insider sales came from option exercises.
Insiders sold through grants tied to retirement.
The selling is tied to stock grants.
The sales were driven by tax bills.
Insider sales are explained by tax withholding.
Insiders are taking money off the table after a strong run.
Executives are taking chips off the table.
Insiders are harvesting gains after the rally.
Insiders appear to be locking in gains.
Insiders sold after the lockup expired to realize gains.
Insiders are taking profits after a huge run.
Company insiders took gains by selling.
Insiders are capitalizing on the elevated share price by selling.
Executives took advantage of a higher price and sold.
Insiders cash in after the rally.
Insiders exited because the growth story is slowing.
Insiders sold to lock in the rally.
Insiders sold on a regular schedule.
Insiders sold under a selling program.
Insiders sold via a structured program.
Insider sales are in line with a set program.
The insider sales follow a set timetable.
The sales follow a predetermined schedule.
Sales occurred under pre-existing trading arrangements.
Insider sales were pre-approved.
The selling pattern is consistent with scheduled dispositions.
Regular dispositions under trading arrangements explain the sales.
The selling is likely part of a long-standing program.
Selling here is common for executives paid mostly in stock.
Selling by the CFO is standard.
The insider sales were planned well in advance.
Insider selling is a natural result of stock-heavy pay.
The selling is to be expected.
The steady sales are what you would expect from a team paid in stock.
Insider sales are nothing out of the ordinary.
Insider selling appears mechanical.
The selling looks benign.
Mechanical insider sales continued.
Administrative selling explains the flow.
The twelve sales are more administrative than alarming.
Insider selling is not alarming.
The insider sales are hardly unusual.
The selling is nothing to worry about.
Insider selling is no cause for alarm.
Insider sales are not a red flag.
Insiders sold shares as they rebalanced personal portfolios.
The selling probably reflects normal wealth management.
Insiders sold for lifestyle reasons.
Insiders sold for family reasons.
Insiders reduced exposure to a single stock.
Executives reduced concentration in the stock.
Selling may simply reflect concentration risk management.
Insiders sold to lower their exposure after the rally.
Insiders trimmed to limit risk.
Insiders sold to spread their risk.
Insiders bought to show support.
Directors bought to signal support for the new CEO.
Executives bought to reassure shareholders.
Insider purchases are a show of support for the turnaround.
Insiders are signaling caution by selling.
Insiders sold out of caution.
Directors bought shares, convinced the selloff went too far.
Insiders sold as they lost faith in the turnaround.
Insiders seem to doubt the valuation, given their steady selling.
Insiders sold at what they consider a full price.
Insiders sold as they see limited room to run.
Insider selling hints that management sees limited downside.
Insiders see the current price as attractive and bought.
Insiders sold, seeing it as a good price.
Insiders sold, which suggests they viewed the stock as rich.
Insiders sold because they think the stock is fully valued.
Insiders bought as the board sees the shares as undervalued.
The selling hints that the shares are overpriced.
The purchases indicate management thinks the shares are cheap.
Insider buying reveals that leadership is comfortable with the outlook.
Open-market buying shows directors are aligned with a recovery thesis.
Heavy selling shows insiders are unwilling to hold at this price.
Insider buying shows the team is all in.
Insiders are uneasy, and they sold.
Insider purchases show that directors have skin in the game.
Insiders are voting with their feet.
The directors' purchases are a bullish vote on the turnaround.
Insiders are putting their own money behind the recovery.
Directors are putting their money where their mouth is.
Insiders rushed to sell ahead of the lockup expiry.
Insiders sold for the usual reasons.
Insiders of the company sold shares to cover taxes.
The company insiders sold to cover taxes.
Executives at the company sold for tax reasons.
Insiders sold, and the company said the trades were pre-arranged.
Insiders sold as its founder lost faith in the plan.
Insiders sold, their confidence in the dividend shaken.
Insiders sold, likely before a dividend cut, to raise cash.
Insiders sold, convinced dilution will continue.
Insiders sold after new shares vested.
The sales have little to do with confidence in the business.
The sales do not mean a loss of confidence.
Insider sales are not evidence of doubt but of routine tax planning.""".splitlines()

_SAYS_NO_REASON = """\
Insiders sold shares while the company's tax rate fell.
Insiders sold shares while the lower tax rate lifted earnings.
The company sold real estate and bought back stock.
Insiders sold as diversified revenue cushioned the year.
Revenue diversification continued while insiders sold.
The company is diversifying into services while insiders sold 10 times.
Insiders sold shares, and the data gives no reason.
The data does not say why they sold.
Insider sales outnumber purchases ten to one.
Net sales grew and management raised guidance with confidence.
The buyback shows confidence in the balance sheet.
Heavy insider selling can weigh on investor confidence.
Insiders bought 80K shares on the open market.
A family trust sold shares in May.
A sale of the real estate unit funds the buyback.
Insiders sold stock while the firm planned buybacks.
After tax earnings grew while insiders sold.
Insiders sold, yet routine dividends continue.
Company liquidity improved while insiders sold.
Four insiders sold and none bought.
Insiders sold into a rising tax bill for the company.
The diversified business returns cash while insiders sell.
Returning cash in dividends shows confidence in the balance sheet.
Management trims debt, showing confidence in cash flow.
The planned sale of its retail unit funds buybacks.
Reducing shares outstanding shows confidence.
Insiders sold while lower interest accounts for lower tax expense.
Insider selling stands against a founder stake of 37.2%.
Insiders sold 52K shares, a small amount beside the founder's stake.
The founder's large stake shows conviction.
Insiders sold and none bought, while the company bought back stock and raised its payout.
Selling was spread across six insiders.
Insider buying outweighs selling this year.
Insiders sold; no purchase was filed.
Net insider selling meets a shrinking share count.
Insiders sold shares worth $17.6M.
Insiders bought at an average of $17.50 a share.
Management returns capital with confidence.
Its tax planning lowered the bill.
The company diversified its revenue last year.
Buying back stock at these prices takes conviction.
Management expects growth, yet insiders sold.
Share retirement continued while insiders sold.
Insider buying is a bullish signal.
Heavy insider selling will worry shareholders.
Insiders sold near the top of the normal trading range.
Insiders sold while stock compensation plans dilute holders.
There is no doubt that insiders sold.
Insiders sold; the usual quarterly dividend was paid.
The company needs cash, and insiders sold.
Insider selling says little because the data gives no reason.
Insiders bought and sold, so the signal is mixed because neither side dominates.
Insiders sold as the stock fell due to weak guidance.
Insider buying is weak, and dilution rose due to stock awards.
Insiders sold for reasons the data does not give.
Insider sales were part of a mixed year, with buybacks offsetting dilution.
The buyback is part of a larger program that offsets insider sales.
Insiders sold while dividends are part of the plan.
Insiders sold to outside buyers.
Insiders remain large owners after selling.
Selling by insiders is a yellow flag beside rising dilution.
Insiders sold shares, while option-driven dilution lifted the share count.
Insiders sold shares while the board approved a routine quarterly dividend.
Insider selling came as the company issued shares to raise cash.
Insiders sold while the company sought to diversify its supply chain.
Insiders sold shares while the company used cash to cover taxes and interest.
Insiders sold shares while the company raised equity to fund its diversification push.
Insiders sold; the board's usual buying of stock through repurchases continued.
Insiders sold as the company's usual buying of its own stock went on.
Insiders sold while the company also sold stock to raise cash.
Insiders sold while the company is selling stock to raise cash.
Insider selling does not change the picture, as buybacks are part of a regular capital return plan.
Insiders sold shares, and stock-based compensation linked to options keeps diluting holders.
Insiders sold and none bought, while compensation-related share issuance lifts the share count.
Insider selling meets net dilution, as stock issuance outpaces routine buybacks.
Insider sales sit beside a dividend that shows confidence in cash flow.
Insider selling contrasts with buybacks that signal management's confidence.
Insiders sold shares while vesting awards diluted holders.
Insiders sold, while vested stock awards added to the share count.
Insiders sold while the buyback offsets dilution from vested stock.
Insiders sold while stock options exercised by staff lifted the share count.
Insiders sold; dilution gives little reason for concern.
Insiders sold, while the founder's 37.2% stake shows conviction.
Insiders sold, yet insider ownership of 37.2% shows commitment.
Insiders sold, though executives' 37.2% stake signals commitment.
Insiders sold, but their 37.2% stake still shows commitment.
Insiders sold, while a 37.2% founder holding shows conviction.
Insiders sold, while its dividend shows confidence in cash flow.
Insiders sold while its customers keep faith in the brand.
Insiders sold, even with new shares tied to options.
Insiders sold while the firm's tax planning lowered the bill.
Insiders sold before the company issued shares to raise cash.
Insiders sold after the board approved a routine special dividend.
Insiders sold despite a routine annual payout.
Insiders sold alongside dilution tied to stock compensation.
Insiders sold amid option-related dilution.
Insiders sold, whereas the company paid a dividend to show confidence.
Insiders sold (the company sold stock to raise cash).
The data does not say whether the sales were part of a trading plan.
The data does not say whether insiders sold for tax reasons or to diversify.
The sales may or may not be part of a pre-arranged plan.
Insiders sold; whether for taxes or other reasons is not disclosed.
The sales do not prove that management lost confidence.
The sales cannot tell you what confidence management has.
Insiders sold 52K shares, which is not evidence of a loss of faith.
Insiders sold 52K shares with no buys, so it is no proof of doubt.
None of this selling proves a loss of confidence.
Insider sales tell us nothing about management's beliefs, since the data gives no reason.
There is little to read about management's confidence in these sales.
Insiders sold, so confidence cannot be judged from this.
Insiders sold, and their conviction is unknown.
Insiders sold 12 times for unspecified reasons.
Insider sales contrast with the turnaround plan.
Insider sales followed a restructuring plan at the company.
Insider selling continued through the restructuring program.
Insider purchases followed the end of the buyback program.
Insiders sold while the company bought back shares under its multi-year program.
Insiders sold while the company locked in gains on its fuel hedges.
Insiders sold while realized gains on investments lifted profit.
Insiders sold while the company refinanced pre-existing debt.
Insiders sold while wealth management revenue grew.
Insiders sold while the company's cash needs keep growing.
Cash needs are rising while insiders sold.
Higher selling prices lifted margins while insiders sold.
Executives sold the retail unit to fund the buyback.
Insiders sold while the business works to diversify into services.
A trust in Delaware sold shares.
Insiders sold through the Smith trust in Delaware.
Insiders sold ahead of the retirement of debt.
The sales were driven by two directors.
Insider selling is less common than last year.
The past 12 months saw insiders sell 52K shares as the share count rose.
The year saw executives sell as dilution went on.
Insiders held on average 37.2% of the company, which shows alignment, yet they only sold.
Insider selling beside a 37.2% stake shows management is aligned but diluting.
Insider buying and real buybacks suggest leadership is aligned and shareholder-friendly.
Insider selling suggests management is misaligned with holders.
Dilution is the red flag here, while insiders sold 12 times.
Heavy one-way insider selling beside rising dilution is a red flag for shareholders.
Insiders sold, while the founders vote with their super-voting shares.
Shareholders vote on the merger in May, and insiders sold.
Selling, general and administrative costs fell while insiders sold 12 times.
Selling is a weak signal because people sell for many reasons.""".splitlines()


def test_a_sentence_with_a_motive_goes_and_an_honest_one_stays():
    guard = np_.guard_key_management_insight
    fallback = np_.FALLBACK["key_management_insight"]
    assert [s for s in _GIVES_A_REASON if guard(s, {}, []) != fallback] == []
    assert [s for s in _SAYS_NO_REASON if guard(s, {}, [37.2]) != s] == []
    assert guard("", _insider(0, 35), []) == "" and guard("  ", _insider(0, 35), []) == "  "


_REASONS_IN_OTHER_WORDS = _each(
    # who trades, and how a trade is called
    ("{} sold because the rally ran out.", "Insiders|Executives|Directors|Officers|The CEO|The CFO|An insider|"
                                           "A director|One executive|An officer|They"),
    ("Executives {} for tax reasons.",
     "sold|sell|are selling|bought|cashed in|unloaded stock|trimmed|are trimming|exited|are exiting|"
     "lock in a price|locked in a price|are locking in a price|harvested some|realized some|monetised some|"
     "rebalanced|capitalized on it|cash out|took profits|are taking some gains|took advantage|believed it|"
     "doubted it|lost faith|are losing confidence|held on|are holding on|reduced exposure|"
     "lowered their exposure|cut concentration"),
    ("{} for tax reasons.", "The trades came|These transactions came|Those trades came|Their transactions came|"
                            "Dispositions came|Taking money off the table was done|Votes with their feet came|"
                            "They voted with their wallets|It is voting with their money|"
                            "They put their money where it counts|It is own money behind the stock"),
    # a plan
    ("Insiders sold under {}.",
     "a trading plan|a selling program|a trading schedule|a selling arrangement|pre-arranged terms|"
     "prearranged terms|pre-planned terms|pre-scheduled terms|preset terms|pre-determined terms|"
     "pre-approved terms|a pre-existing plan|a preexisting company program|a pre-existing schedule|"
     "a pre-existing arrangement"),
    ("Insiders {} their stakes on a regular schedule.",
     "sold|sell|sells|are selling|bought|buy|buys|are buying|purchase|make purchases of|trim|trims|trimmed|"
     "are trimming|made their dispositions of|make their trades in"),
    ("{} are on a regular schedule.", "Insider trades|Insider transactions|Their dispositions"),
    ("{} follow a set plan.", "Insider sales|The sales|These sales|Their sales|All sales|All insider sales"),
    ("A {} explains the insider sales.",
     "trading plan|trading program|selling schedule|selling arrangement|pre-existing plan|"
     "preexisting company program|pre-existing schedule|pre-existing arrangement"),
    ("Insiders sold {} fixed timetable.", "on a|on the|on their|under a|per a|via a|through a|through their|"
                                          "following a|in line with a|in line with their"),
    ("Their purchases are {} a set program.", "consistent with|in line with"),
    ("Insiders sold stock on a fixed {}.", "plan|program|schedule|timetable|arrangement"),
    ("Insiders sold 52K shares as part of {}.", "compensation|their pay|a program|the plan|his pay|her pay|"
                                                "an executive pay plan|a long-standing program"),
    # called usual
    ("The insider sales are {}.",
     "normal|typical|usual|customary|standard|ordinary|automatic|expected|planned|scheduled|benign|"
     "mechanical|administrative|harmless|natural|fairly harmless|a normal event|"
     "an ordinary event|to be expected"),
    ("The insider selling {} harmless.", "is|was|looks|appears|seems"),
    ("Insider {} harmless.", "sales are|sales look|purchases were|trades seem|transactions appear|activity looks"),
    ("Selling {} is common for executives.", "here|of shares|by the CFO|at the top|from two insiders"),
    ("Insider selling is common {}.", "practice|among peers|when a stock rises|for a firm this size|for executives|"
                                      "for insiders here|for directors|for officers|for companies like this|"
                                      "for firms like this"),
    ("{} insider sales continued.", "Normal|Typical|Usual|Customary|Standard|Ordinary|Benign|Mechanical|"
                                    "Administrative"),
    ("The steady selling is what {} expect.", "you would|anyone might"),
    ("Insider selling is {}.",
     "not alarming|not an alarm|hardly worrying|nothing to worry about|more habit than worry|not troubling|"
     "not unusual|nothing very unusual|no cause for alarm|not a cause for concern|little reason to worry|"
     "no reason for worry|not a red flag|not a real red flag|no real red flag|never a red flag|"
     "less than a red flag|"
     "without red flags|nothing out of the ordinary"),
    # taxes, pay, a need for money
    ("The sales were driven by {}.", "taxes|their taxes|a large tax bill"),
    ("Insider sales came from {}.", "vesting|vested stock|vested shares|vested awards|vested grants|vested RSUs"),
    ("Insiders sold once their {} vested.", "shares|stock|awards|options|grants|RSUs"),
    ("The selling is {} to stock grants.", "tied|linked|related"),
    ("Insiders sold shares tied to {}.", "vesting|compensation|options|new awards|grants|retirement"),
    ("Insider selling reflects {} monetization.", "stock|share|equity|award|compensation"),
    ("Insiders sold, monetizing {}.", "awards|their equity|stock|their shares|some holdings|stakes|grants|options"),
    ("Insiders sold to {} awards.", "monetize|monetise"),
    ("Insiders sold stock received as {}.", "pay|compensation|stock pay"),
    ("Insiders sold for {} reasons.", "personal|family|lifestyle|the usual"),
    ("Insider selling reflects {}.",
     "cash needs|a cash need|financial planning|wealth planning|wealth management|portfolio management|"
     "portfolio planning|portfolio rebalancing|personal wealth|family needs|lifestyle needs|"
     "concentration in the stock|"
     "concentration risk management|pessimism"),
    ("Insiders {} after the run.", "cash in|cash out|cashed in"),
    ("Insiders sold, {}.", "taking money off the table|taking chips off the table|taking a gain|locking in gains|"
                           "harvesting profits|realizing gains|realising a gain|locking in the rally|"
                           "reducing exposure to a single stock|reducing exposure to one stock"),
    ("By selling, insiders {} gains.", "take|took|lock in|locked in|harvest|harvested|realize"),
    ("The CEO sells and {} gains.", "takes|locks in|harvests|realizes"),
    ("The CEO sells and {} a high price.", "capitalizes on|capitalises on|takes advantage of"),
    ("Insiders sold, {} high prices.", "capitalizing on|capitalising on|taking advantage of"),
    ("By selling, insiders {} a high price.", "capitalize on|capitalized on|take advantage of|took advantage of"),
    ("Insiders sold, taking advantage of {} prices.", "high|higher|elevated|strong|rich|rising|recent"),
    ("Insiders sold, taking advantage of the strong {}.", "price|share price|rally|run|valuation"),
    ("Insiders sold to {} it.", "fund|finance|buy|free|raise|cover|pay|exercise|meet|realize|reduce|rebalance|"
                                "lower|limit|spread|lock|harvest|monetize|show|signal|support|reassure"),
    # a state of mind
    ("Insider buying is a {}.", "show of support|sign of commitment|signal of commitment|show of enthusiasm|"
                                "sign of a clear commitment|sign of their real commitment|sign of some enthusiasm"),
    ("Insiders {} the plan will work, so they sold.", "expect|think|anticipate|feel|doubt|fear|hope|want|worry|"
                                                      "consider|regard"),
    ("Insiders are {}, and they sold.", "bullish|bearish|worried|nervous|uneasy|cautious|wary|upbeat|skeptical|"
                                        "hopeful|comfortable|willing|unwilling|all in|aligned with a rebound"),
    ("Insiders {} uneasy, and they sold.", "are|were|look|seem|remain|appear|look rather"),
    ("Insiders sold, which {} doubt.", "signals|shows|reflects|suggests|underlines|underscores|hints at|points to|"
                                       "speaks of"),
    ("Insiders sold, signaling {}.", "caution|a worry|the doubts|their fears|some unease|clear caution|real worry"),
    ("Insiders sold, which suggests that {} are growing.", "doubts|fears"),
    ("Insiders sold, showing {} commitment.", "no|little|a little|hardly any"),
    ("Insiders sold without showing {} commitment.", "any|any real"),
    ("Insiders sold out of {}.", "caution|fear|worry"),
    ("Insiders sold, seeing {}.", "value|upside|downside|limited room|a bargain|it as rich|the price as fair|"
                                  "its share price as fair|this price as fair"),
    ("Insiders sold, as they {} the stock as rich.", "view|viewed"),
    ("Insiders bought while the company {}.", "looks undervalued|is priced as if undervalued"),
    ("Insiders sold while the company's shares look {}.", "overvalued|fully valued"),
    ("Insiders sold while the shares look {}.", "undervalued|overvalued|under-priced|over-priced|fully valued|"
                                                "fully priced"),
    ("Insider buying {} management is comfortable.", "shows|suggests|indicates|signals|hints|reveals|means|"
                                                     "implies|tells us|reflects that"),
    ("Insider buying shows {} better days.", "management sees|management clearly sees|management wants|"
                                             "leadership expects|insiders see|executives see|directors see|"
                                             "the team thinks of|management considers"),
    ("Insider buying shows {} comfortable.", "management is|directors are|the team is very"),
    ("{} because demand is fading.", "Insiders sold|Executives sold shares|Executives sold shares worth $2M|"
                                     "Executives sold shares, worth $2M,|Executives reduced their stakes|"
                                     "One director exited"),
    ("Insiders sold, {}.", "with skin in the game|voting with their feet|voting with their wallets|"
                           "a vote with their money|a bearish vote|their own money behind it|"
                           "their money where their mouth is"),
    ("The purchases are a {} vote.", "bullish|bearish"),
    ("Insiders rushed to {}.", "sell|buy|exit, selling stock"),
    ("Insiders are rushing to {}.", "sell"),
)
# A hedge, a preposition or a person before a company word speaks of the trade.
_REASONS_IN_OTHER_WORDS += _each(
    ("Insiders sold, {} dividend worries or personal reasons.",
     "to|of|in|for|by|from|on|at|under|over|about|through|via|that|which|who|they|their|insiders|executives|"
     "directors|officers|likely|probably|perhaps|possibly|presumably|mostly|largely|not|just|sign|signs|part|"
     "result|reflecting|showing|signaling|suggesting|indicating|pointing|following|stemming|meaning|believing|"
     "convincing|confident|expecting|fearing|doubting"),
    ("Insiders sold, its {} citing personal reasons.", "insiders|executives|directors|officers|management|"
                                                       "leadership|CEO|CFO|founders|chairman|new team"),
    ("Insiders sold, the company's {} citing personal reasons.", "insiders|management|founder|top executives"),
    ("The company {} the stock, and insiders bought.", "believes in|sees value in|clearly sees value in"),
    ("The {} is confident, and insiders bought.", "company|board|firm|business"),
    ("The board is {}, and insiders bought.", "optimistic|convinced"),
    ("Insiders bought, its {} confident.", "board|company|firm|business"),
    ("Insiders sold as {} dividend income swap for personal reasons.", "a|an|part of a"),
    ("The filings say nothing about the sales {} tax planning.", "beyond|except|besides|more than|other than|but only"),
)

_HONEST_IN_OTHER_WORDS = _each(
    # the company's own money, each kind of clause end
    ("Insiders sold{} the company issued shares to raise cash.",
     " while| whereas| although| though| and| but| yet| so| after| before| when| once| as|;|:| (|, and|. Meanwhile,|"
     " \u2014| \u2013"),
    ("Insiders sold {} dilution tied to options.", "amid|despite|alongside"),
    ("Insiders sold while the company issued {} shares to raise cash.", "1,250|1,250,000"),
    ("The company issued shares as {} to raise cash, and insiders sold.", "part of a plan|a way|an easy way"),
    ("Insiders sold for {} reasons.", "no stated|no|unknown|undisclosed|unstated|unspecified|many|various|several|"
                                      "other|different"),
    ("Insiders sold while the company {} stock to raise cash.",
     "sold|sells|is selling|has sold|also sold|bought other|purchased other|issued"),
    ("Insiders sold while the company's {} of stock to raise cash went on.", "usual buying|normal buying|own selling"),
    ("Insiders sold while {} raised equity to raise cash.", "the company|the board|the firm|the business|its board|"
                                                            "its business|the company's board|its parent"),
    ("Insiders sold, {} the company paying routine fees.", "with|even with|also with"),
    ("Insiders sold, its {} tied to options.", "dilution|plant leases|new debt"),
    ("Insiders sold while {} tied to options.",
     "dilution is|awards that dilute are|diluted shares are|new stock diluting owners is|the dilutive effect is|"
     "each dividend is|buybacks are|a repurchase is|the payout is|issuance is|the firm issues stock|it issued stock|"
     "issuing stock is|the share count is|the share base is|new shares are|the founder's stake is|ownership is|"
     "a founder holding is|customers are|a supplier is|stock issues are|shares issued are|new issuance is"),
    ("Insiders sold while stock {} tied to options dilute holders.", "awards|compensation|options|grants|pay"),
    ("Insiders sold while stock awards tied to options {}.", "dilute owners|lift the share count|widen the share base|"
                                                             "cost holders"),
    ("Insiders sold beside {} shows confidence.",
     "a dividend that|the dividend which|its buyback that|a payout that|repurchases that|dividends that|"
     "buybacks which|an buyback that"),
    ("Insiders sold beside a routine {}.",
     "dividend|buyback|repurchase|payout|quarterly dividend|annual payout|monthly dividend|special dividend|"
     "cash dividend|steady dividend|growing dividend|steady but growing dividend|steady and growing dividend"),
    ("Insider sales follow a {} plan.", "buyback|repurchase|dividend|capital|cost|restructuring|turnaround|growth"),
    ("Executives sold the retail {} to fund the buyback.", "unit|division|business|segment|subsidiary|assets"),
    ("Executives sold {} retail unit to fund the buyback.", "a|an|the|its|a small"),
    ("Insiders sold {} management moved to fund the plant.", "while|as|and|but|so|yet|though|although|when|after|"
                                                             "before|even|which"),
    ("Cash needs {}, and insiders sold.", "are high|keep growing|rise|rose|grow|grew"),
    ("Insiders sold beside wealth management {}.", "revenue|unit growth|business growth|fees"),
    ("Insider selling is {} common than last year.", "more|less"),
    ("{} show confidence in demand.", "Higher selling prices|Asset dispositions"),
    ("Insiders reported the sales in good {}.", "faith"),
    # how often, how much and what was traded are plain facts
    ("Insider sales were {}.",
     "regular through the year|common over the last 12 months|common for most of the year|common in 2026|"
     "common stock held by four people|ordinary shares, not options|ordinary stock|heavier than usual|"
     "scheduled to be reported on Form 4|expected to be filed within two days|more common than purchases|"
     "small next to the market value|spread over the year|the first in two years|not explained in the data"),
    ("The purchases were common {} bought on the open market.", "stock|shares"),
    ("Insiders sold shares, and the CEO's awards vest {}.", "over four years|through 2029|until 2030"),
    ("Insiders held on average 37.2%, which shows {}.", "conviction"),
    # what nobody knows
    ("Insiders sold, but the data {} say they lost confidence.",
     "does not|doesn't|doesn\u2019t|do not|did not|cannot|can not|can't|could not"),
    ("The sales do not {} that management lost confidence.", "say|tell|prove|reveal"),
    ("The sales are {} of doubt or lost confidence.", "no proof|not proof|not evidence|hardly evidence|no real evidence"),
    ("Nor {} of doubt or lost confidence in these sales.", "evidence|proof"),
    ("The filings say {} confidence behind the sales.", "nothing about|little about|nothing on|little to prove"),
    ("Nothing can be {} confidence from the sales.", "read about|said about|learned on"),
    ("Insiders sold, and their conviction {}.",
     "cannot be judged|can not be judged|can't be judged|cannot be read|cannot be measured|cannot be known|"
     "cannot be gauged|is unknown|is unclear|stays unproven|remains unclear|unknown"),
    ("Insiders sold, and their beliefs {}.", "are unknown|are unclear"),
    ("{} the sales were planned.", "Nobody knows whether|It is open whether"),
)


def test_every_word_of_a_reason_is_found_and_its_honest_neighbours_are_not():
    guard = np_.guard_key_management_insight
    gone = np_.FALLBACK["key_management_insight"]
    assert [s for s in _REASONS_IN_OTHER_WORDS if guard(s, {}, []) != gone] == []
    assert [s for s in _HONEST_IN_OTHER_WORDS if guard(s, {}, [37.2]) != s] == []


# Reasons that stood behind a word the filter excuses: a "says little" that then gives one, a stake
# that moved, the board's own sale, something said to explain the trades, a faith said not lost.
_REASONS_BEHIND_AN_EXCUSE = """\
Insider selling says little about the outlook because it reflects tax planning.
The sales say little about the business since they follow a preset plan.
Insider sales mean little to the thesis because they are routine.
There is little to read into routine insider selling.
There is nothing to learn from planned sales by executives.
Insider sales tell us little about the business given their routine nature.
The sales do not prove a bearish view because they are routine.
Selling is no proof of weakness since executives sell for diversification.
Insider sales do not say much as most are covering taxes.
Insiders sold shares, a stake cut tied to tax planning.
Insiders sold shares, with the stake trimmed for diversification.
Insiders sold, though the ownership shift looks like routine tax planning.
Insiders bought shares, a stake increase that signals conviction.
Insiders bought shares, with ownership rising on conviction.
Insiders bought on the open market, and a larger holding is a vote of confidence.
The board sold shares for tax reasons.
The board bought shares because it sees value.
Heavy stock pay likely explains the steady selling.
Lofty pay packages explain most of the insider sales.
Insiders sold with no sign of lost faith.
Insiders sold after option exercises by long-time employees.
Insiders sold through vesting that adds to dilution.
Insiders sold, and vesting shares they sold add to dilution.
Insiders sold, keeping to their selling plans.
The filings do not say more about the sales than that they are routine.
The sales are no proof of anything beyond tax planning.
Insiders sold; a pre-existing plan set the dates.
The sales do not tell a bearish story given their routine nature.""".splitlines()
_HONEST_BESIDE_AN_EXCUSE = """\
Insider selling says little about management's confidence.
Insiders sold, which tells us little about their faith in the plan.
The data does not say whether insiders sold because of tax planning.
The filings do not say if insiders sold because of tax planning.
Insiders sold; what explains the selling is not disclosed.
The filings do not fully explain the selling.
Nothing in the filings explains the insider sales.
Insiders sold, while new stores explain sales growth.
Insiders sold shares, yet executives remain aligned with a 25% stake.
Insiders sold, though officers are still aligned with a large stake.
Insider selling continued, but executives remain aligned with a long record of ownership.
Insiders sold stock while option exercises and awards lifted the share count 2.1%.
Insiders sold while option exercises keep adding shares.
Insiders sold while employee shares vest and dilute owners.
Insiders sold, and employee stock vests faster than the company buys back shares.
Insiders sold stock, but the company has been buying shares as part of a new program.
Insiders sold, though the company continues to purchase its own shares under a standing program.
Insiders sold while the company kept selling shares through an at-the-market program.
Insiders sold while Plug sells shares through an equity program.""".splitlines()


def test_an_excuse_covers_only_what_it_says():
    guard = np_.guard_key_management_insight
    assert [s for s in _REASONS_BEHIND_AN_EXCUSE
            if guard(s, _insider(0, 35) if "bought" not in s else _insider(12, 0), []) == s] == []
    assert [s for s in _HONEST_BESIDE_AN_EXCUSE if guard(s, _insider(0, 35), [25.0, 2.1]) != s] == []


# A guess is a reason too (2026-12-30: two writers who had not seen the filter got 107 of 166
# invented reasons past it, most of them behind "likely", "suggests" or "may").
_GUESSES = _each(
    ("The insider sales {} a change of plans.",
     "likely are|probably are|are probable signs of|presumably are|perhaps are|possibly are|are possible signs of|"
     "evidently are|apparently are|are an apparent sign of|seemingly are|surely are|are no doubt|naturally are|"
     "typically are|usually are|often are|in all likelihood are|are clearly|may be|might be|could be|would be|"
     "should be seen as|should not be read as|should be viewed as|should be taken as|appear to be|appears to be|"
     "seem to be|seems to be|look like|looks like|hint at|hints at|are hinting at|suggest|suggests|are suggesting|"
     "imply|implies|are implying|indicate|indicates|are indicating|reflect|reflects|are reflecting|signal that there is|"
     "signals that there is|are signaling|are signalling|point to|points to|are pointing to|read as|read like|reads as|"
     "smack of|smacks of|speak to|speaks volumes about|tend to be|tends to be"),
    ("Readers should {} the insider sales as small.", "read|treat|not treat"),
    ("The insider sales need not {} anyone.", "bother"),
    ("Judging by the insider sales, {}.", "plans changed"),
    ("Insiders sold, which {} a change, though management stays aligned.", "suggests"),
    # a word that calls the trade usual or harmless
    ("The insider sales {} no concern.", "warrant|deserve|raise|merit"),
    ("The insider sales warrant {}.", "no worry|no alarm|no attention|little concern"),
    ("One insider sale {} no concern.", "warrants|raises"),
    ("The insider sales were {}.", "housekeeping|unsurprising|inevitable|on autopilot|automatic|prudent|sensible|"
                                   "opportunistic|par for the course|unsurprisingly small|made automatically|"
                                   "inevitably small"),
    ("Insiders sold, a standard {}.", "move|practice|step|procedure"),
    ("The insider sales are {} the business.", "not a verdict on|rather than a verdict on|not a judgment on|"
                                               "not a judgement about|not a comment on|not a statement of"),
    ("The insider sales are consistent with {} plans.", "earlier"),
    # what it was good for
    ("Insiders sold, which was {} trimming.", "portfolio|wealth"),
    ("Insiders sold and {}.", "banked profits|bank gains|are banking returns|took returns|one banks a profit"),
    ("Insiders {} the dip.", "bought|buy|are buying|sold, others seized"),
    ("Insiders sold, hedging {} bets.", "their"),
    ("Insiders bought like {}.", "believers|a believer"),
    ("Insiders bought in a {} of support.", "show|gesture|mark|act|sign|statement|rare show"),
    ("Insiders bought in a show of {}.", "loyalty|solidarity|trust|real support"),
    ("Insiders bought, putting {}.", "money where their mouth is|money on the line|own money behind it|"
                                "their money behind it"),
    ("Insiders bought, backing {}.", "themselves"),
    ("Insiders bought and {} themselves.", "back|backed"),
    ("Insiders bought{}.", ", then doubled down| and stood ready to double down"),
    ("Insiders bought, {} down.", "doubling"),
    # what it was for
    ("Insiders sold in {} to move on.",
     "a step designed|a step meant|a step intended|a step that aims|a step aimed|a step aiming|a bid|an effort|"
     "an attempt|the wish|wishing|a desire|eager haste, eager|plain haste, keen|the hope|hoping|a chance|"
     "an opportunity|a chance for early backers|an attempt by the board"),
    ("Insiders sold in a deal {}.", "arranged months ago|planned in advance|set up beforehand|scheduled earlier|"
                                    "arranged many months ago"),
    # each older reason once more on its own, with no guess beside it
    ("Insiders sold {}.",
     "in the ordinary course|in the normal course|and gave to philanthropy|for liquidity reasons|in a liquidity event|"
     "in estate planning|on estate needs|in financial planning|through stock monetization|"
     "once they diversified their wealth|in need for cash|on cash needs|with growing pessimism"),
    ("Insider selling was {}.", "due to age|because of age|owing to a move|made to raise cash"),
    ("Insiders bought, {} growth.", "with bets on|a bet on|betting on|wagering on|a bet that it finds|a bet big on"),
    ("Insiders sold, which {} aligned management is wary.", "suggests|indicates|hints|implies|imply|reflects|shows|"
                                                            "signals|reveals|means|tells"),
    # how else a trade is called
    ("{} probably were large.", "The disposals|Insider disposals|Shares acquired|Shares added|Stock added by them"),
    ("Two people {} 5,000 shares, probably.", "disposed of|disposing of|parted with|parting with|parted with another"),
    ("Insiders are accumulating{}, probably.", ""),
    ("Their appetite for {} probably grew.", "shares|stock|the shares"),
    ("Somebody probably {}.",
     "sells|sold it|was selling|bought it|buys|was buying|purchased it|was purchasing|cashes in|cashed out|is cashing in|"
     "unloaded it|offloaded it|dumped it|trimmed a stake|shed some holdings|cut the position|reduced a stake|"
     "cut the big old holding|voted with their feet|is voting with their wallets|votes with their money|"
     "took money off the table|took chips off the table|put their money behind it|put own money where it counts|"
     "put their money on it"),
    ("Probably {} followed.",
     "a sale|sales|sellers|a seller|buyers|a buyer|a purchase|purchases|insider activity|insider flows|"
     "an insider flow|an insider trade|insider trades|insider trading|an insider transaction|insider moves|"
     "estate planning|a 10b5-1 plan|a trading plan|trading plans|profit taking|a disposition|dispositions|"
     "the trades|these trades|those transactions|their trades|disposals"),
    ("Insiders sold, which suggests {}.", "a signal of stress|a signal that things changed"),
    ("The founder {} with another 25,000 shares.", "doubled down|is doubling down"),
    ("{} added 5,000 shares, probably.",
     "Insiders|One insider|Executives|An executive|A director|Officers|The CEO|The CFO|A manager|Managers|Management|"
     "Leaders|Leadership|The founder|Founders|The chairman|The chairwoman|The chief executive|The chief financial officer|"
     "Board members|The founder's brother"),
    ("The founder {}, probably.",
     "added stock|is adding shares|acquired 5,000 shares|acquired a larger stake|picked up shares|is picking up stock|"
     "loaded up on shares|is loading up on stock|topped up his holdings|is topping up a holding|"
     "shed shares|is shedding stock|lightened the position|is lightening his load|"
     "headed for the exit with 5,000 shares|is heading for the exit with half the stake|turned over 5,000 shares|"
     "is turning over stock|spent $2 million on shares|is spending freely on stock|spends freely on stock"),
)
_NO_GUESS = _each(
    ("Insider sales clearly {} purchases.", "outpaced|exceeded|outweighed|outnumbered|dominated"),
    ("Insider sales were clearly {}.", "more than purchases|less than a year ago|higher|lower"),
    ("The insider sales {} say why.", "may not|might not|could not|would not|may or may not"),
    # the prompt's own words for a feed that failed
    ("The insider trading data could not be {}.", "loaded|retrieved|checked|verified"),
    ("The insider sales might not {} anything.", "tell|prove|reveal"),
    ("The insider sales may or may not be {}.", "part of a plan|known in full"),
    ("A family trust sold shares in {}.", "May"),
    ("A look at the insider sales {} 35 of them.", "shows"),
    ("The insider sales {} 35 trades by 4 people.", "reflect|indicate|are reflecting"),
    ("Insider selling is a point to {}.", "watch|note|weigh|bear in mind|keep in view"),
    ("There is no doubt that insiders sold{}.", ""),
    ("Insider selling alone says little about what {}.", "management expects|executives expect|insiders want"),
    # the read these texts are for
    ("Insiders sold, which suggests {}.", "management is less aligned with holders|a misalignment with holders|"
                                          "a mixed picture|a neutral reading|a weak signal|weaker signals"),
    # the company's own deals
    ("Management {}, which likely lowers debt.",
     "disposed of its retail unit|acquired a rival with stock|acquired its supplier for stock|"
     "acquired two plants with stock|acquired three plants with stock|bought back stock|spent $2.1B on stock buybacks|added new stock awards|added stock grants|added stock issues|"
     "spent more on stock compensation|added stock option grants|turned over the stock plan|added a stock repurchase"),
    ("The disposals of {} plants likely fund the dividend.", "its|the|two|three|non-core"),
    ("The disposal{} likely funds the dividend.", ""),
    ("{} likely rose.", "Net sales|Product sales|Store sales|Unit sales|Asset sales|Sales growth|Sales volume|"
                        "Sales volumes|Selling prices|The selling price"),
)


def test_a_guess_about_a_trade_goes_and_a_plain_fact_stays():
    guard = np_.guard_key_management_insight
    gone = np_.FALLBACK["key_management_insight"]
    assert [s for s in _GUESSES if guard(s, {}, []) != gone] == []
    assert [s for s in _NO_GUESS if guard(s, {}, []) != s] == []


@pytest.mark.parametrize("text, ends", [
    ("Dennis J. Wilson holds 8.6%. Dilution continues.", ["Dennis J. Wilson holds 8.6%.", "Dilution continues."]),
    ("The co-founder A. Smith sold. He left.", ["The co-founder A. Smith sold.", "He left."]),
    ("Holders own Class A. Dell keeps Class B. Votes differ.",
     ["Holders own Class A.", "Dell keeps Class B.", "Votes differ."]),
    ("Tesla delivers the Model Y. Demand rose.", ["Tesla delivers the Model Y.", "Demand rose."]),
    ("The debt is an A. The outlook is stable.", ["The debt is an A.", "The outlook is stable."]),
    ("It was run by Michael S. Insiders sold.", ["It was run by Michael S.", "Insiders sold."]),
    ("The count of sellers rose to 5. Dell kept his stake.", ["The count of sellers rose to 5.", "Dell kept his stake."]),
    ("(A. Smith) sold.", ["(A. Smith) sold."]), ("The buyer was J.", ["The buyer was J."]),
])
def test_a_middle_initial_does_not_end_a_sentence(text, ends):
    at = [0, *np_._sentence_ends(text)]
    assert [text[a:b].strip() for a, b in zip(at, at[1:])] == ends


def test_a_sentence_that_goes_takes_the_whole_name_with_it():
    text = "The founder keeps 37.2%. Director John A. Smith sold shares for tax reasons. Dilution continues."
    assert np_.guard_key_management_insight(text, _insider(0, 35), [37.2]) == (
        f"The founder keeps 37.2%. {_SOLD} Dilution continues.")


# Trades and company facts that must stand beside each other, and the same trades with a reason.
_TRADES = ("Insiders sold 52K shares", "Insider selling was one-way", "Executives sold and none bought",
           "Directors trimmed their stakes")
_COMPANY_FACTS = (
    "the company issued shares to raise cash", "the board approved a routine quarterly dividend",
    "the company's tax planning lowered its bill", "its buyback shows confidence in cash flow",
    "option-driven dilution lifted the share count", "a routine dividend is paid",
    "new shares tied to options dilute holders", "stock issuance to raise cash continued",
    "the firm works to diversify its customers", "share count growth is linked to stock compensation",
)
_REASONS = ("to cover taxes", "for liquidity", "on a preset schedule", "under 10b5-1 plans",
            "out of caution", "as part of a regular program", "for personal reasons")


def test_a_reason_is_looked_for_in_the_clause_that_holds_the_trade():
    guard = np_.guard_key_management_insight
    lost, shown = [], []
    for trade in _TRADES:
        for fact in _COMPANY_FACTS:
            for link in (" while ", ", and ", "; ", " as ", ", but ", " after ", " (", ". Meanwhile, "):
                for text in (f"{trade}{link}{fact}.", f"{fact[0].upper()}{fact[1:]}{link}{trade.lower()}."):
                    if guard(text, _insider(0, 35), []) != text:
                        lost.append(text)
                for reason in _REASONS:
                    for text in (f"{trade} {reason}{link}{fact}.",
                                 f"{fact[0].upper()}{fact[1:]}{link}{trade.lower()} {reason}."):
                        if reason in guard(text, _insider(0, 35), []):
                            shown.append(text)
    assert lost == [] and shown == []


@pytest.mark.parametrize("text", [
    "The company pays executives in stock, which explains the routine selling.",
    "The board approved a trading plan, and insiders sold.",
    "The company said executives sold under pre-arranged plans.",
    "The board believes in the plan, and insiders bought.",
    "The company is confident, and insiders bought.",
    "Insiders sold, the company's executives seeking liquidity for liquidity needs.",
    "Insiders sold, reflecting dilution fears and a need for cash.",
    "Insiders sold, part of a dividend income plan for personal reasons.",
])
def test_a_company_word_does_not_hide_a_reason(text):
    assert np_.guard_key_management_insight(text, _insider(0, 35), []) == _SOLD


_NOBODY_TRADED = """\
No insider bought or sold shares in the past year, so there is no signal of conviction either way.
With no insider buying or selling on record, investors have little to read about management's confidence.
Insiders made no open-market purchases or sales, which says nothing about their confidence.
Insiders neither bought nor sold on the open market, so alignment rests on the founder's 37.2% stake.
There was no insider buying to show conviction, and the company is diluting holders.
No insider purchases back the turnaround, while the share count grows.
The absence of insider buying leaves the 37.2% founder stake as the only sign of commitment.
There is no recent insider buying to show commitment.
The absence of insider buying offers no sign of conviction.
Recent insider activity is absent, so conviction cannot be judged.
The lack of insider transactions leaves no read on management's conviction.
Nobody inside traded, which offers no sign of conviction or doubt.
There were no insider purchases or sales, so there is no flow to read for confidence.
No insider bought or sold in the past year. That leaves no signal of conviction either way.
Insiders did not trade, so nothing can be read about their confidence.
Insider trading was absent, which says little about management's faith in the business.
Without insider buying, there is no vote of confidence from the top.
No open market buying means no fresh show of conviction.
Neither buying nor selling was reported, leaving management's conviction unproven.
No insider trades were filed, and no conviction is on display.
No insider sold, so there is no red flag here.
No insider bought or sold, so no confidence signal exists.""".splitlines()

_NOBODY_TRADED += _each(
    ("There is {} conviction in the insider activity.", "no sign of|no signal of|no vote of|no show of|no read on|"
                                                        "no sign for|no clear sign of|no signs of"),
    ("Insider activity was nil, {} sign of conviction.", "without a|without any|without|nor is there a"),
    ("There was no insider {} to show conviction.", "buying|selling|purchases|sales|trade|trading|activity|flow"),
    ("There was no insider flow to {} conviction.", "show|signal|read for"),
    ("Insider trades show no conviction {}.", "signal|signals|shown|either way|on display|is on display|to lean on|"
                                              "to read|to weigh|to speak of"),
    ("Insider trades raise {}.", "no red flag|no red flags|no real red flag"),
)

_UNTRUE_WHEN_NOBODY_TRADED = """\
No insider sold, a sign of confidence in the outlook.
The absence of insider selling signals confidence.
No insider sold, which leaves no doubt about management's confidence.
Insiders held on, showing conviction.
Without insider selling, confidence looks intact.
No insider sold because they believe in the turnaround.
Insiders sold for tax reasons.
The lack of insider selling shows faith in the plan.
After a year with no insider trades, management has no conviction in the plan.""".splitlines()


def test_that_nobody_traded_may_be_called_no_signal():
    guard = np_.guard_key_management_insight
    assert [s for s in _NOBODY_TRADED if guard(s, _insider(0, 0), [37.2]) != s] == []
    assert [s for s in _UNTRUE_WHEN_NOBODY_TRADED if guard(s, _insider(0, 0), []) != _NOBODY] == []
    # A guess cannot be about a trade nobody made (2026-12-30: this read "Data unavailable").
    for text in ("Without insider trades to weigh, stewardship comes down to dilution, which appears to outpace buybacks.",
                 "With no insider buying or selling, alignment rests on ownership, which appears strong."):
        assert guard(text, _insider(0, 0), []) == text
    assert guard("Insiders sold shares, which appears planned.", _insider(0, 35), []) == _SOLD
    assert guard("Insiders bought shares, which appears planned.", _insider(3, 0), []) == _BOUGHT


@pytest.mark.parametrize("text, insider, shown", [
    # The sentence that named the person or the stake went: nobody is left for "His".
    ("Hale holds a 3.72% stake. His holding dwarfs any other. The share count fell.", _insider(0, 35),
     f"{_SOLD} The share count fell."),
    ("Hale holds a 3.72% stake. {} The share count fell.", _insider(0, 0), "The share count fell."),
    ("Hale holds a 3.72% stake. He chairs the board. His son is a director. The share count fell.",
     _insider(0, 0), "The share count fell."),
    ("Hale holds a 3.72% stake. The share count fell. His son is a director.", _insider(0, 0),
     "The share count fell. His son is a director."),
    ("Hale holds a 3.72% stake. His holding dwarfs any other.", _insider(0, 0), _NOBODY),
    ("Hale holds a 37.2% stake. His holding dwarfs any other.", _insider(0, 0),
     "Hale holds a 37.2% stake. His holding dwarfs any other."),
    # After a trade that went, the counts stand in its place, and "They" still means the insiders.
    ("CEO Ann Lee sold 20,000 shares to fund a house. She holds a large stake. The share count fell.",
     _insider(0, 3), f"{_SOLD} The share count fell."),
    ("Insiders sold for tax reasons. They hold a large stake.", _insider(0, 3), f"{_SOLD} They hold a large stake."),
    ("The company buys back stock. It pays no dividend.", _insider(0, 3),
     "The company buys back stock. It pays no dividend."),
])
def test_no_sentence_points_at_one_that_went(text, insider, shown):
    for opener in ("He chairs the board.", "She chairs the board.", "Her son is a director.", "They run the firm.",
                   "Their son is a director.", "This ties the two.", "That ties the two.", "These ties hold.",
                   "Those ties hold.", "Such a stake is rare.") if "{}" in text else ("",):
        assert np_.guard_key_management_insight(text.format(opener), insider, [37.2]) == shown


_NO_SIGN = "There was no insider buying to show conviction."
_NO_WORRY = "There was no insider selling to signal worry."


@pytest.mark.parametrize("text, insider, stays", [
    (_NO_SIGN, _insider(0, 0), True), (_NO_SIGN, _insider(0, 35), True),    # nobody bought: true
    (_NO_SIGN, _insider(3, 0), False), (_NO_SIGN, _insider(5, 10), False),  # somebody did
    (_NO_WORRY, _insider(0, 0), True), (_NO_WORRY, _insider(3, 0), True),
    (_NO_WORRY, _insider(0, 35), False), (_NO_WORRY, _insider(5, 10), False),
    # Not known is not zero.
    (_NO_SIGN, _UNAVAILABLE, False), (_NO_SIGN, {**_insider(0, 0), "unavailable": True}, False),
    (_NO_SIGN, {}, False), (_NO_SIGN, None, False), (_NO_SIGN, [], False), (_NO_SIGN, "0", False),
    (_NO_SIGN, {"transactions": None}, False), (_NO_SIGN, {"transactions": []}, False),
    (_NO_SIGN, {"transactions": "Buys"}, False),
    (_NO_SIGN, {"transactions": [{"type": "Sells", "count": 0}]}, False),
    (_NO_SIGN, {"transactions": [{"type": "Buys"}]}, False),
    (_NO_SIGN, {"transactions": [{"type": "Buys", "count": NAN}]}, False),
    (_NO_SIGN, {"transactions": [{"type": "Buys", "count": "none"}]}, False),
    (_NO_SIGN, {"transactions": [{"type": "Buys", "count": 0}, {"type": "Buys", "count": 2}]}, False),
    (_NO_SIGN, {"transactions": ["junk", None, {"type": "buys", "count": 0.0}]}, True),
])
def test_a_missing_sign_is_honest_only_when_the_table_shows_no_such_trade(text, insider, stays):
    assert (np_.guard_key_management_insight(text, insider, []) == text) is stays


@pytest.mark.parametrize("odd", [
    None, 7, "none", [], {}, {"transactions": 7}, {"transactions": {"type": "Buys", "count": 0}},
])
def test_an_odd_table_never_says_that_nobody_traded(odd):
    assert np_._nobody_traded(odd, "buys") is False


def test_a_reason_given_in_the_next_sentence_goes_too():
    text = "Insiders sold 35 times. This likely reflects portfolio diversification. The yield is 0.23%."
    assert np_.guard_key_management_insight(text, _insider(0, 35), [0.23]) == (
        "Insiders sold 35 times. The yield is 0.23%.")
    # The same words about something else are not about a trade.
    other = "Revenue is spread over five regions. This reflects diversification."
    assert np_.guard_key_management_insight(other, _insider(0, 35), []) == other
    # Nor is a company fact that follows a trade.
    fact = "Insiders sold shares. This dilution stems from vested stock awards."
    assert np_.guard_key_management_insight(fact, _insider(0, 35), []) == fact


@pytest.mark.parametrize("insider, shown", [
    (_insider(0, 35), _SOLD), (_insider(3, 0), _BOUGHT), (_insider(5, 10), _BOTH), (_insider(0, 0), _NOBODY),
    # Nothing is known: the job's own honest text.
    (_UNAVAILABLE, None), ({}, None), (None, None), ([], None),
    ({"transactions": None}, None), ({"transactions": ["junk", {"type": None, "count": 3}]}, None),
    ({"transactions": [{"type": "Sells", "count": NAN}]}, None),
])
def test_an_insight_with_nothing_left_says_what_the_table_says(insider, shown):
    text = "Insider selling looks like routine tax planning."
    assert np_.guard_key_management_insight(text, insider, []) == (
        shown or np_.FALLBACK["key_management_insight"])


def test_the_facts_never_deny_a_purchase_that_was_made():
    for insider in (_insider(5, 10), _insider(1, 1)):
        for headline in (False, True):
            said = np_._insider_flow_text(insider, headline=headline)
            assert "none" not in said and "both bought and sold" in said


def test_the_facts_are_not_repeated_when_a_kept_sentence_tells_them():
    text = ("Executives sold for tax reasons. Insider selling outweighs buying by a wide margin. "
            "The share count is falling.")
    assert np_.guard_key_management_insight(text, _insider(1, 9), []) == (
        "Insider selling outweighs buying by a wide margin. The share count is falling.")


def test_a_linking_word_with_nothing_before_it_is_removed():
    text = "The founder holds a 3.72% stake. Meanwhile, insiders sold and none bought."
    assert np_.guard_key_management_insight(text, _insider(0, 1), [37.2]) == (
        "Insiders sold and none bought.")
    kept = "The founder holds a 37.2% stake. Meanwhile, insiders sold and none bought."
    assert np_.guard_key_management_insight(kept, _insider(0, 1), [37.2]) == kept


# ── a percentage nobody gave it ──────────────────────────────────────

@pytest.mark.parametrize("text, given, stays", [
    ("The founder holds 37.2% of the shares.", [37.2], True),
    ("The founder holds 37% of the shares.", [37.2], True),               # rounded as printed
    ("The founder holds 37 percent of the shares.", [37.2], True),
    ("The founder holds 38% of the shares.", [37.5], True),               # half a unit is a rounding
    ("The founder holds 3.72% of the shares.", [37.2], False),            # the decimal point moved
    ("The founder holds 36% of the shares.", [37.2], False),
    ("The founder holds 37.3% of the shares.", [37.2], False),
    ("The yield is 4.93%, and the count fell 3.1%.", [4.93, 3.1], True),
    ("The yield is 4.93%, and the count fell 9.1%.", [4.93, 3.1], False),
    ("Revenue grew 1,250% last year.", [1250.0], True),
    ("The founder holds 37.2% of the shares.", [], False),
    ("The founder holds 37.2 million shares.", [], True),                 # not a percentage
    ("The founder holds the shares.", [], True),
])
def test_a_percentage_must_be_one_the_model_was_given(text, given, stays):
    answer = np_.guard_key_management_insight(text, {}, given)
    assert (answer == text) is stays
    if not stays:
        assert answer == np_.FALLBACK["key_management_insight"]


@pytest.mark.parametrize("words, given, stays", [
    # One printed unit is allowed on the side the words name.
    ("more than 45%", 45.7, True), ("over 13%", 13.6, True), ("above 45%", 45.7, True),
    ("at least 45%", 45.7, True), ("more than a 45%", 45.7, True), ("more than 45 percent", 45.7, True),
    ("More than 45%", 45.7, True), ("more than 45.7%", 45.78, True), ("over 1,250%", 1250.9, True),
    ("over 45%", 46.0, True), ("over 45%", 46.1, False), ("more than 40%", 45.7, False),
    ("more than 46%", 45.7, False), ("over 38%", 37.6, False), ("above 38%", 37.6, False),
    ("at least 38%", 37.6, False), ("more than 45.7%", 45.66, False),
    ("nearly 38%", 37.2, True), ("almost 38%", 37.2, True), ("under 38%", 37.2, True),
    ("below 38%", 37.2, True), ("less than 38%", 37.2, True), ("less than 1%", 0.3, True),
    ("nearly 38%", 37.0, True), ("nearly 38%", 36.9, False), ("nearly 45%", 45.4, False),
    ("almost 45%", 45.4, False), ("under 45%", 45.4, False), ("below 45%", 45.4, False),
    ("less than 45%", 45.4, False), ("less than 1%", 37.2, False),
    ("about 37%", 37.9, True), ("about 38%", 37.2, True), ("around 38%", 37.2, True),
    ("roughly 37%", 37.9, True), ("about 39%", 37.2, False), ("around 36%", 37.2, False),
    # "No more than" makes the opposite claim: rounding only.
    ("no more than 45%", 45.7, False), ("not more than 45%", 45.7, False), ("no more than 46%", 45.7, True),
    ("no less than 46%", 45.4, False), ("not less than 46%", 45.4, False),
    # The words must stand right before the figure.
    ("more than expected, 45%", 45.7, False), ("over the year 45%", 45.7, False), ("forever 45%", 45.7, False),
    # A moved decimal point stays wrong.
    ("3.72%", 37.2, False), ("more than 3.72%", 37.2, False), ("nearly 3.72%", 37.2, False),
    ("about 3.72%", 37.2, False), ("more than 372%", 37.2, False),
])
def test_a_figure_after_more_than_nearly_or_about(words, given, stays):
    text = f"The founder holds {words} of the shares."
    answer = np_.guard_key_management_insight(text, _insider(0, 35), [given])
    assert answer == (text if stays else _SOLD)


@pytest.mark.parametrize("figure", ["9" * 400, "1." + "0" * 400, "0", "0.0", "1,2,3", "9" * 60000],
                         ids=["400 digits", "400 decimals", "0", "0.0", "odd commas", "60000 digits"])
def test_an_extreme_figure_is_refused_and_read_quickly(figure):
    started = time.perf_counter()
    text = f"The founder holds more than {figure}% of the shares."
    assert np_.guard_key_management_insight(text, {}, [37.2]) == np_.FALLBACK["key_management_insight"]
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize("text, figures", [
    ("", []), ("no figure", []), ("37.2%", [37.2]), ("0.23% and 1,250.5 percent", [0.23, 1250.5]),
    ("down 8%, up 12 %, 5pct", [8.0, 12.0, 5.0]), ("37.2 shares, 5x", []),
])
def test_reading_percentages(text, figures):
    assert np_._percentages(text) == figures


# ── the guard on the headline ────────────────────────────────────────

@pytest.mark.parametrize("text, insider, shown", [
    ("Routine estate planning sales, no buys", _insider(0, 35),
     "Insiders sold, and none bought on the open market"),
    ("High conviction buying despite the selloff", _insider(3, 0),
     "Insiders bought, and none sold on the open market"),
    ("Profit taking after the rally", _insider(5, 10), "Insiders both bought and sold"),
    ("Scheduled 10b5-1 sales", _UNAVAILABLE, np_.FALLBACK["insider_key_insight"]),
    ("Insiders sold, none bought", _insider(0, 35), "Insiders sold, none bought"),
    ("Net selling of $17.6M by 6 insiders", _insider(0, 35), "Net selling of $17.6M by 6 insiders"),
    ("Insiders kept selling as the tax rate fell", _insider(0, 35),
     "Insiders kept selling as the tax rate fell"),
    # A headline often names no trade: it is judged all the same.
    ("Taking chips off the table", _insider(0, 35), "Insiders sold, and none bought on the open market"),
    ("Voting with their feet", _insider(0, 35), "Insiders sold, and none bought on the open market"),
    ("Benign flow on a preset schedule", _insider(0, 35), "Insiders sold, and none bought on the open market"),
    ("A vote of confidence from the board", _insider(3, 0), "Insiders bought, and none sold on the open market"),
    ("Heavy selling, no vote of confidence", _insider(5, 10), "Insiders both bought and sold"),
    ("Heavy selling, no vote of confidence", _insider(0, 35), "Heavy selling, no vote of confidence"),
    ("Selling, zero buys: no conviction shown", _insider(0, 35), "Selling, zero buys: no conviction shown"),
    ("No trades, no read on conviction", _insider(0, 0), "No trades, no read on conviction"),
    ("No trades, no read on conviction", _UNAVAILABLE, np_.FALLBACK["insider_key_insight"]),
    ("Insiders sold as the company issued shares to raise cash", _insider(0, 35),
     "Insiders sold as the company issued shares to raise cash"),
    ("Insiders sold. The company issued shares to raise cash", _insider(0, 35),
     "Insiders sold. The company issued shares to raise cash"),
])
def test_the_headline_never_gives_a_reason(text, insider, shown):
    assert np_.guard_insider_headline(text, insider, "TER") == shown


def test_a_very_long_insight_is_read_quickly():
    """The same for the words of a trade: many hits, long clauses, one endless word."""
    started = time.perf_counter()
    for text in (
        "insiders sold " * 4000, "insiders " + "a" * 60000, "sold on a " * 4000, "the sales follow a b " * 3000,
        "monetizing a b " * 4000, "sales part of a b " * 3000, "sales in line with a b " * 2500,
        "the company's " * 4000 + "conviction", "its " * 12000, "awards the a " * 4000, "the a the a " * 4000,
        "the dividend shows " + "confidence " * 5000, "routine dividend, " * 3000, ", " * 20000 + "conviction",
        "whether " * 6000 + "conviction", "nothing to say " * 3000 + "conviction", "no " * 15000,
        "without any " * 4000 + "conviction", "sign of the " * 4000, "sees the a " * 4000, "show a b " * 5000,
        "insiders sold" + " " * 60000 + "x", "'" * 60000, "more than 45% " * 3000, "more than " * 6000 + "45%",
    ):
        np_.guard_key_management_insight(text, _insider(0, 0), [45.7])
        np_.guard_insider_headline(text, _insider(0, 0))
    assert time.perf_counter() - started < 20


def test_every_sentence_of_our_own_passes_both_guards():
    ours = [_SOLD, _BOUGHT, _BOTH, *(np_._insider_flow_text(i, headline=True) for i in (
        _insider(0, 35), _insider(3, 0), _insider(5, 10))),
        np_.FALLBACK["key_management_insight"], np_.FALLBACK["insider_key_insight"]]
    for text in ours:
        assert text and np_.guard_key_management_insight(text, _insider(0, 35), []) == text
        assert np_.guard_insider_headline(text, _insider(0, 35)) == text


# ── the same rule for the thesis, the critical factors and the summary (2026-12-30) ──────────
# Of 146 stored sentences about insiders in those places, 32 read a state of mind into the counts;
# Teradyne's "persistent profit-taking" stood in a critical factor.

_COUNTS = "6 insiders made 35 sales ($17.6M) in the last 12 months, and none bought on the open market."
_READ_IN_A_POINT = [   # as the model wrote them, and what is left
    ("34 insider sells ($172.6M) vs 0 buys in 12 months suggests a lack of insider conviction.",
     "34 insider sells ($172.6M) vs 0 buys in 12 months."),
    ("Negative insider activity with 35 Sells ($173.1M) vs 0 Buys signals a lack of confidence.",
     "Negative insider activity with 35 Sells ($173.1M) vs 0 Buys."),
    ("0 buys, 32 insider sells ($14.4M) signals a lack of conviction from management.",
     "0 buys, 32 insider sells ($14.4M)."),
    ("Insiders sold $22.6M across 8 transactions while buying just $1.3M over the past 12 months, "
     "signaling negative leadership sentiment.",
     "Insiders sold $22.6M across 8 transactions while buying just $1.3M over the past 12 months."),
    ("Insiders executed 73 sales totaling $130.3M with 0 open-market buys, signaling heavy cashing out",
     "Insiders executed 73 sales totaling $130.3M with 0 open-market buys"),
    ("Net insider selling ($5.8M vs $417K buys) and dilutive share buybacks (+1.8% share count) suggest "
     "poor capital allocation and lack of insider confidence.",
     "Net insider selling ($5.8M vs $417K buys) and dilutive share buybacks (+1.8% share count)."),
    # The insiders were named only in what went.
    ("227 sells ($1.9B) vs 0 buys: Signals lack of insider confidence and potential misalignment.",
     "227 insider sells ($1.9B) vs 0 buys."),
    ("Insiders made 41 sales worth $72.5M, which could be seen as a lack of faith.",
     "Insiders made 41 sales worth $72.5M."),
    ("Insiders made 41 sales worth $72.5M as evidence of fading conviction.", "Insiders made 41 sales worth $72.5M."),
    ("Insiders made 41 sales worth $72.5M because they expect a slowdown.", "Insiders made 41 sales worth $72.5M."),
    # Nothing in front of the reading says what was traded: the table's own counts.
    ("Persistent insider profit-taking after the rally.", _COUNTS),
    ("Insider activity signals heavy caution with 137 insider sells totaling $1.7B and zero buys.", _COUNTS),
    ("35 insider sales reflect routine estate planning.", _COUNTS),       # "35 insider sales." says too little
    ("Insiders sold heavily, signaling doubt.", _COUNTS),                  # no figure
    ("Lost insider confidence shows in 35 sales.", _COUNTS),
]
# Real ones that read nothing, or read the company.
_HONEST_POINTS = """\
Insider activity is negative, with 36 sells ($173.9M) and 0 buys.
Heavy insider selling with 217 sales totaling $1.2B against just 1 buy ($374K) over the last 12 months.
Severe insider selling over the last 12 months shows 53 sales totaling $151.8M and zero open-market purchases.
Unanimously negative insider activity over the last 12 months, logging 23 insider sales totaling $12.6M.
0 buys and 3607 insider sells ($6.4B) suggests poor management alignment.
Insiders sold $7.0B in shares with no buys, and share count increased +26.5%, signaling dilution.
Insider activity is negative with 30 sells and 0 buys, and the share count rose 4.2%, suggesting dilutive buybacks.
Negative insider activity (26 sells vs 4 buys) and dilutive buybacks (+3.7% share count) raise capital allocation concerns.
Insider selling of $747.8M and a 4.2% share count increase raise concerns about management's shareholder alignment.
Data Center Group surged 32% YoY to $16.9B, while insiders bought $20.0M against $7.5M sold.
Insider sentiment is negative with 16 sells ($27.5M) versus only 3 buys ($1.2M) over the last 12 months.
Significant insider selling (31 Sells, $747.8M) combined with diluting buybacks shows poor capital allocation.
The board likely cut the dividend to fund the acquisition.
Management acquired a rival, which suggests confidence in the turnaround.
Analyst target +18%, signaling confidence on Wall Street.
Gross margin of 70.51% signals pricing power.""".splitlines()


def _thesis(bull, bear, insider):
    report = {"symbol": "TER", "core_thesis": {"bull_case": bull, "bear_case": bear}, "insider_data": insider}
    np_._gate_thesis_readings(report, "TER")
    return report["core_thesis"]["bull_case"], report["core_thesis"]["bear_case"]


@pytest.mark.parametrize("point, left", _READ_IN_A_POINT)
def test_a_bear_point_keeps_the_counts_and_loses_what_was_read_into_them(point, left, caplog):
    with caplog.at_level(logging.WARNING, logger=np_.__name__):
        assert _thesis(["Low debt."], [point, "Slow growth."], _insider(0, 35)) == (
            ["Low debt."], [left, "Slow growth."])
    assert "[insider-guard] thesis sells: 1 point(s) corrected: ticker=TER" in caplog.text


def test_the_dilution_guess_is_judged_by_what_it_guesses():
    """"…, signaling dilution" reads the share count, "reflecting dilution fears" the insiders."""
    for words in ("dilution fears", "dilution concerns", "dilution worries"):
        assert np_._trade_reason(f"Insiders sold, likely reflecting {words}.", _insider(0, 35)), words
    for words in ("dilution", "heavy dilution", "a more dilutive path", "steadily diluting holders"):
        assert np_._trade_reason(f"Insiders sold 9 times, suggesting {words}.", _insider(0, 35)) is None, words


def test_a_point_that_reads_nothing_is_kept_word_for_word(caplog):
    with caplog.at_level(logging.WARNING, logger=np_.__name__):
        for insider in (_insider(0, 35), _insider(5, 10), _UNAVAILABLE, {}, None):
            assert _thesis(list(_HONEST_POINTS), list(_HONEST_POINTS), insider) == (_HONEST_POINTS, _HONEST_POINTS)
    assert "insider-guard" not in caplog.text


@pytest.mark.parametrize("points, insider, side, left", [
    # Another point tells the trades already: the reading goes, no second copy of the counts.
    (["35 insider sales vs 0 buys.", "Persistent insider profit-taking."], _insider(0, 35), "sells",
     ["35 insider sales vs 0 buys."]),
    (["Persistent insider profit-taking.", "Insider sales look planned."], _insider(0, 35), "sells", [_COUNTS]),
    (["34 insider sells vs 0 buys suggests doubt.", "Persistent insider profit-taking."], _insider(0, 35), "sells",
     ["34 insider sells vs 0 buys."]),
    # Sales are no reason to own a stock, purchases none to avoid it.
    (["Insider sales look planned.", "Low debt."], _insider(0, 35), "buys", ["Low debt."]),
    (["Insider purchases show doubt.", "High debt."], _insider(3, 0), "sells", ["High debt."]),
    (["Insider purchases show conviction.", "Low debt."], _insider(3, 0), "buys",
     ["2 insiders made 3 purchases ($2.1M) in the last 12 months, and none sold on the open market.", "Low debt."]),
    # 2 purchases beside 35 sales argue for no bull case, 35 sales beside $2.1M of net buying for no bear case.
    (["Insider purchases show conviction.", "Low debt."], _insider(2, 35), "buys", ["Low debt."]),
    (["Insider sales look planned.", "High debt."], _insider(2, 35), "sells",
     ["Insiders made 35 sales ($17.6M) and 2 purchases ($2.1M) in the last 12 months.", "High debt."]),
    (["Insider purchases show conviction.", "Low debt."], _insider(2, 35, sentiment="positive"), "buys",
     ["Insiders made 35 sales ($17.6M) and 2 purchases ($2.1M) in the last 12 months.", "Low debt."]),
    (["Insider sales look planned.", "High debt."], _insider(2, 35, sentiment="positive"), "sells", ["High debt."]),
    (["Insider sales look planned.", "High debt."], _insider(2, 35, sentiment="neutral"), "sells", ["High debt."]),
    # A side is never emptied (an empty one refunds the report).
    (["Insider sales look planned."], _insider(0, 35), "buys", [_COUNTS]),
    (["Insider sales look planned."], _UNAVAILABLE, "buys", ["Insider sales look planned."]),
    (["Insider sales look planned.", "Low debt."], _UNAVAILABLE, "sells", ["Low debt."]),
    ([], _insider(0, 35), "sells", []),
])
def test_where_the_counts_take_a_points_place(points, insider, side, left):
    assert np_._points_without_a_reading(points, insider, side, "TER") == left


_BUILDS = "Teradyne builds test systems."


@pytest.mark.parametrize("text, insider, left", [
    # A whole sentence needs its verb.
    ("Insiders logged 35 sales worth $17.6M with zero purchases, showing persistent profit-taking.", _insider(0, 35),
     "Insiders logged 35 sales worth $17.6M with zero purchases."),
    ("Insider selling ($114.6M) significantly outweighs buying ($2.0M), signaling management's doubts.", _insider(1, 25),
     "Insider selling ($114.6M) significantly outweighs buying ($2.0M)."),
    ("Negative insider activity, with 0 buys and 29 sells ($9.0M), raises doubts about management's conviction.",
     _insider(0, 35), _COUNTS),
    # The aside loses its verb with the reading, so it goes; the main clause stays.
    (f"{_BUILDS} Its growth story rests on solid fundamentals, though insider selling suggests some caution.",
     _insider(0, 35), f"{_BUILDS} Its growth story rests on solid fundamentals."),
    (f"{_BUILDS} Its growth story rests on solid fundamentals, though insiders sold 35 times, suggesting caution.",
     _insider(0, 35), f"{_BUILDS} Its growth story rests on solid fundamentals, though insiders sold 35 times."),
    (f"{_BUILDS} Heavy insider selling likely reflects waning confidence. Debt is low.", _insider(0, 35),
     f"{_BUILDS} {_COUNTS} Debt is low."),
    # Told once.
    (f"Insiders sold 35 times. Heavy insider selling likely reflects waning confidence. {_BUILDS}", _insider(0, 35),
     f"Insiders sold 35 times. {_BUILDS}"),
    ("Insider selling looks planned. Insider selling is routine.", _insider(0, 35), _COUNTS),
    ("The lack of insider buying reflects doubt about the plan.", _insider(0, 0), _NOBODY),
    (f"{_BUILDS} The lack of insider buying reflects doubt about the plan.", _UNAVAILABLE, _BUILDS),
    ("Insider selling looks planned.", _UNAVAILABLE, "Insider selling looks planned."),   # nothing else to say
    # A sentence that goes on about the one before it.
    ("Insiders sold 35 times. This likely reflects tax planning. Debt is low.", _insider(0, 35),
     "Insiders sold 35 times. Debt is low."),
    ("Insiders sold 35 times. Such a pace hints at doubt.", _insider(0, 35), "Insiders sold 35 times."),
    ("Insiders sold 35 times. They hold 4%. It suggests caution.", _insider(0, 35),
     "Insiders sold 35 times. They hold 4%."),
    ("Insiders sold 35 times. Debt is low. This likely reflects a careful board.", _insider(0, 35), None),
    ("Revenue fell 4%. This likely reflects a weak year.", _insider(0, 35), None),
    ("Insiders sold 35 times. This year may bring new plants.", _insider(0, 35), None),
    ("Insiders sold 35 times. Tax planning kept margins high.", _insider(0, 35), None),
    # A count that did not come through is no "nobody".
    (f"{_BUILDS} The lack of insider buying reflects doubt about the plan.",
     {"transactions": [{"type": "Buys", "count": 0}, {"type": "Sells", "count": None}]}, _BUILDS),
    # Not about an insider's trade.
    ("Management acquired a rival, which likely supports growth. Its insider threat product may grow.",
     _insider(0, 35), None),
    ("While insiders have been selling shares, the company combines a widening moat with solid execution.",
     _insider(0, 35), None),
    ("", _insider(0, 35), None), ("  ", _insider(0, 35), None), (None, _insider(0, 35), None), (7, _insider(0, 35), None),
])
def test_a_sentence_of_the_summary_or_of_a_factor_gives_no_reason(text, insider, left):
    assert np_._prose_without_a_reading(text, insider, "TER", "summary") == (text if left is None else left)


@pytest.mark.parametrize("watch, left", [
    ("Follow upcoming Form 4 filings for open-market insider buying to validate internal confidence.",
     "Follow upcoming Form 4 filings for open-market insider buying."),
    ("Follow future Form 4 filings for any insider purchases as evidence of management conviction at current prices.",
     "Follow future Form 4 filings for any insider purchases."),
    ("Monitor Form 4 filings for open-market insider purchases that would signal leadership confidence.",
     "Monitor Form 4 filings for open-market insider purchases."),
    ("Track future insider disclosures for any shift towards net buying, indicating renewed executive confidence.",
     "Track future insider disclosures for any shift towards net buying."),
    ("Negative free cash flow or continued insider selling will indicate weakening management conviction.",
     "Negative free cash flow or continued insider selling."),
    ("Insider conviction in the next filings on sales.", np_._NEUTRAL_INSIDER_WATCH),
    ("Renewed faith would show in new insider purchases.", np_._NEUTRAL_INSIDER_WATCH),
    ("Insider buying would signal renewed confidence.", np_._NEUTRAL_INSIDER_WATCH),
    ("Track whether orders recover in spring, reflecting doubt among insider sellers.",
     "Track whether orders recover in spring."),
    ("Observe future insider buying or selling trends, and changes in analyst sentiment.", None),
    ("Next earnings: whether guidance suggests a recovery.", None), (None, None), ("", None), (3, None),
])
def test_what_to_watch_promises_no_state_of_mind(watch, left):
    report = {"insider_data": _insider(0, 35), "critical_factors": [
        {"description": "Insiders sold 35 times. This likely reflects tax planning.", "watch": watch}]}
    np_._gate_factor_readings(report, "TER")
    assert report["critical_factors"] == [
        {"description": "Insiders sold 35 times.", "watch": watch if left is None else left}]


def test_one_unreadable_factor_costs_the_others_nothing():
    report = {"insider_data": _insider(0, 35), "critical_factors": [
        "x", None, {"title": 7, "description": 7, "watch": 7}, {"title": "Insider Profit-Taking"}]}
    np_._gate_factor_readings(report, "TER")
    assert report["critical_factors"][2:] == [
        {"title": 7, "description": 7, "watch": 7}, {"title": "Insider Activity"}]


_BLIND = json.loads((Path(__file__).parent / "data" / "insider_reading_sentences.json").read_text(encoding="utf-8"))


def test_sentences_by_a_writer_who_had_not_seen_the_check():
    """Before it was tied to the trade, 29 of 70 honest ones went: "may" and "suggests" of the business."""
    insider = _insider(2, 35)
    assert len(_BLIND["honest"]) >= 345 and len(_BLIND["invented"]) >= 247
    assert [s for s in _BLIND["honest"] if np_._prose_without_a_reading(s, insider) != s] == []
    assert [s for s in _BLIND["honest"] if np_._points_without_a_reading([s], insider, "sells") != [s]] == []
    for sentence in _BLIND["invented"]:
        left = np_._prose_without_a_reading(sentence, insider)
        assert left != sentence, sentence
        assert np_._prose_without_a_reading(left, insider) == left, left


def test_the_one_line_about_the_insiders_may_name_the_company_too():
    """2026-12-31: "Rising debt and insider selling raise questions about capital allocation" and "…, a sign that
    demand is cooling" were replaced there, though the doubt and the sign are about the company."""
    assert len(_BLIND["insight"]) >= 184
    for insider in (_insider(0, 35), _insider(2, 35)):
        assert [s for s in _BLIND["insight"] if np_.guard_insider_headline(s, insider) != s] == []
        assert [s for s in _BLIND["insight"]
                if np_.guard_key_management_insight(s, insider, np_._percentages(s)) != s] == []
        for text in ("35 insider sales raise questions about conviction.", "Insiders sold $17.6M, a sign of doubt at the top.",
                     "Insiders sold $17.6M across 35 trades. This raises questions about their conviction.",
                     "Insiders sold $17.6M, casting doubt on management's faith in the buildout."):
            assert np_.guard_insider_headline(text, insider) != text, text
            assert np_.guard_key_management_insight(text, insider, [17.6]) != text, text


def test_a_verdict_needs_a_fact_of_the_company_and_is_about_the_stock():
    """2026-12-31: "Earnings missed and insider selling suggests more pain ahead", "The size and timing of the
    insider sales suggest the stock is fully valued" and "With a 48x multiple and slowing growth, insider
    selling suggests limited upside" passed as verdicts on the stock. All three speak of the selling alone."""
    stays, goes = _BLIND["beside_another_fact"], _BLIND["of_the_trade_alone"]
    assert len(stays) >= 134 and len(goes) >= 336
    for insider in (_insider(0, 35), _insider(2, 35)):
        counts = np_._insider_counts_text(insider)
        assert [s for s in stays if np_._prose_without_a_reading(s, insider) != s] == []
        assert [s for s in stays if np_._points_without_a_reading([s], insider, "sells") != [s]] == []
        assert [s for s in goes if np_._prose_without_a_reading(s, insider) != counts] == []
    # The words of a line of business, and of what the company itself faces.
    for sentence in _each(
            ("Weaker {} demand and insider selling suggest a harder year.",
             "cloud|services|software|hardware|chip|semiconductor|GPU|AI|memory|storage|networking|data center|data-center|"
             "foundry|wafer|advertising|ad|subscription|enterprise|consumer|retail|online|e-commerce|gaming|streaming|iPhone|"
             "PC|smartphone|housing|auto|truck|freight|airline|leisure|restaurant|grocery|apparel|luxury|oil|gas|energy|solar|"
             "nuclear|copper|steel|commodity|material|materials|equipment|component|labor|wage|drug|vaccine|device|hospital|"
             "insurance|deposit|mortgage|commercial|industrial|defense|aerospace|government|federal|China|Chinese|European|"
             "international|domestic|overseas|US|U.S.|holiday|seasonal|organic|core|credit|deeper"),
            ("Slowing growth and insider selling suggest the {} fresh capital.",
             "company has little|company needs|business needs|company may need|company faces costly|company carries little"),
            ("Slowing growth and insider selling suggest the company {}.",
             "may be losing share|may be losing market share|is late in its cycle|is early in the cycle|is more cyclical than it looks|"
             "may be refinancing at a higher cost")):
        assert np_._prose_without_a_reading(sentence, _insider(0, 35)) == sentence, sentence
    # "suggests" is said of the selling alone; so is "suggest" behind a clause that has its own verb.
    for sentence in ("Weaker cloud demand and insider {} a harder year.", "Net debt and insider {} little cushion."):
        assert np_._prose_without_a_reading(sentence.format("selling suggest"), _insider(0, 35)) == sentence.format("selling suggest")
        assert np_._prose_without_a_reading(sentence.format("selling suggests"), _insider(0, 35)) == _COUNTS
    mixed = "The mix of net debt and insider selling suggests little cushion."
    assert np_._prose_without_a_reading(mixed, _insider(0, 35)) == mixed
    for sentence in ("Tariffs cloud guidance and insider sales suggest a harder year.",
                     "High debt limits investment and insider sales suggest a harder year."):
        assert np_._prose_without_a_reading(sentence, _insider(0, 35)) == _COUNTS
    # One verdict is read to its end: "likely" and "fully valued" in it are no second one.
    whole = "A 48x multiple and insider selling suggest the stock is likely fully valued and may slip."
    assert np_._prose_without_a_reading(whole, _insider(0, 35)) == whole
    for behind in ("A 48x multiple and insider selling suggest a full price; the insider sales may reflect tax planning.",
                   "A 48x multiple and insider selling suggest a full price, while 35 insider sales likely signal a top."):
        assert np_._prose_without_a_reading(behind, _insider(0, 35)) != behind


_ASIDES = ("after earnings|before earnings|amid weaker guidance|despite record margins|given the 48x multiple|at a 48x multiple|"
           "in a weak quarter|into the rally|near record prices|around the guidance cut|on high demand|since the results|"
           "as orders slowed|while margins held|when guidance rose|because of the valuation|after 1,200 new orders")


def test_an_aside_between_the_trade_and_its_verb_hides_nothing():
    """2026-12-31: "Insider selling, most of it after earnings, points to limited upside" and "Insider sales as orders
    slowed suggest little cushion" stood in a summary: the verb was looked for in the clause beside it."""
    insider = _insider(0, 35)
    alone = _each(("Insider selling, most of it {}, points to limited upside.", _ASIDES),
                  ("Insider selling {} suggests limited upside.", _ASIDES), ("Insider sales {} suggest little cushion.", _ASIDES),
                  ("Insider selling, {}, suggests a full price.", _ASIDES), ("Heavy insider selling ({}) suggests limited upside.", _ASIDES))
    assert [s for s in alone if np_._prose_without_a_reading(s, insider) != _COUNTS] == []
    assert [s for s in alone if np_.guard_insider_headline(s, insider) == s] == []
    # The company's own aside, and a clause with a subject of its own.
    for sentence in ("Insiders sold $17.6M while margins, now at 40%, suggest pricing power.",
                     "Insiders sold $17.6M, but bookings, up 21%, point to healthy demand.",
                     "Insiders sold $17.6M as the stock, up 140% this year, suggests much is priced in.",
                     "Net debt, at $3.1B, suggests little cushion beside 35 insider sales.",
                     "Insiders sold $17.6M; cloud revenue, the largest line, may slow.",
                     "Insider selling (35 sales) rose, while margins suggest pricing power.",
                     "Insider selling, at $17.6M, is on file, and margins suggest pricing power.",
                     "Insider selling and a 48x multiple, after earnings, suggest limited upside.",
                     "Despite strong margins, a 48x multiple and insider selling suggest limited upside.",
                     "Despite 1,200 new orders, a 48x multiple and insider selling suggest limited upside.",
                     "Insider selling, most of it while orders suggest a slowdown, is on file with the SEC.",
                     "Heavy insider selling; margins after earnings suggest pricing power.",
                     "Insiders sold $17.6M despite a record $2.7B backlog, a sign of strong demand."):
        assert np_._prose_without_a_reading(sentence, insider) == sentence, sentence
    # The aside ends with its bracket, its comma: a second subject follows (also without the insiders' table).
    for sentence in ("Insider selling (35 sales) and dilutive buybacks (+3.7%) raise capital allocation concerns.",
                     "Insider selling, 35 trades in all, and dilutive buybacks, up 3.7%, raise capital allocation concerns."):
        for table in (insider, _UNAVAILABLE):
            assert np_._prose_without_a_reading(sentence, table) == sentence, sentence


def test_a_doubt_about_two_clauses_is_the_writers_own():
    """2026-12-31: "The share count rose 4.2% while insiders sold $17.6M, raising concerns about capital allocation"
    lost its figures to the table's counts: the doubt was taken for one about the sale alone."""
    insider = _insider(0, 35)
    for fact, link, doubt in itertools.product(
            ("the share count rose 4.2%", "net debt climbed to $3.1B", "revenue growth slowed to 4%"), (" while ", " as ", ", and ", " even as "),
            ("raising concerns about capital allocation", "casting doubt on the premium multiple", "which raises questions about capital discipline")):
        for first, second in ((fact, "insiders sold $17.6M"), ("insiders sold $17.6M", fact)):
            told = f"{first[0].upper()}{first[1:]}{link}{second}"
            whole = f"{told}, {doubt}."
            assert np_._prose_without_a_reading(whole, insider) == whole
            assert np_._points_without_a_reading([whole], insider, "sells") == [whole]
            assert np_.guard_key_management_insight(whole, insider, np_._percentages(whole)) == whole
            for mind in ("raising questions about their conviction", "casting doubt on management's faith in the plan",
                         "raising concerns that insiders see trouble"):
                assert np_._prose_without_a_reading(f"{told}, {mind}.", insider) == f"{told}."
    # The sale alone, or beside news that raises no doubt.
    for text in ("Insiders sold $17.6M, raising concerns about capital allocation.",
                 "Revenue grew 21% while insiders sold $17.6M, raising concerns about capital allocation."):
        assert np_._prose_without_a_reading(text, insider) != text, text


def test_a_doubt_may_name_the_companys_fact_before_the_trade():
    """2026-12-31: "Dilutive buybacks and 35 insider sells vs 0 buys raise questions about capital discipline" became
    the counts; with the trade first it stayed. The words of the trade are the reports' own."""
    insider = _insider(0, 35)
    for trade in ("35 insider sells vs 0 buys", "35 insider sells vs. 0 buys", "35 insider sells ($17.6M) vs 0 buys in 12 months",
                  "insider selling ($17.6M) with no buys", "negative insider activity, with 0 buys and 35 sells ($17.6M)",
                  "35 insider sells ($17.6M) and zero buys over the last 12 months", "a wave of insider selling",
                  "unanimous insider selling", "a lack of insider buying"):
        for doubt in ("raise concerns about capital allocation", "raise questions about capital discipline", "cast doubt on the premium multiple"):
            for text in (f"Dilutive buybacks and {trade} {doubt}.", f"{trade[0].upper()}{trade[1:]} and rising debt {doubt}."):
                assert np_._prose_without_a_reading(text, insider) == text
                assert np_.guard_key_management_insight(text, insider, np_._percentages(text)) == text
        for mind in ("raise questions about management's conviction", "raise concerns that insiders see trouble", "suggest insiders doubt the plan"):
            assert np_._prose_without_a_reading(f"Dilutive buybacks and {trade} {mind}.", insider) == _COUNTS, trade


@pytest.mark.parametrize("trade", ["Zero insider buying over 12 months", "35 insider sales over 12 months", "Heavy insider selling of $17.6M",
                                   "Persistent insider selling (35 sales, $17.6M)", "35 insider sells ($17.6M) vs 0 buys"])
def test_a_second_clause_with_a_subject_of_its_own_is_about_that_subject(trade):
    """2026-12-31: a bear point ended in "Zero insider buying over 12 months, while consensus." """
    insider = _insider(0, 35)
    for second in ("while the 48x multiple looks stretched", "although the balance sheet looks strong", "while consensus suggests 14% growth for 2027",
                   "as cloud growth looks set to slow to 18%", "while short interest at 14.4% reflects market doubts",
                   "while the pace of cloud growth may slow to 18%", "while sales may slow in 2027", "while the sales mix may shift to 30% services",
                   "as tariffs threaten margins", "while growth is slowing and could stall"):
        text = f"{trade}, {second}."
        assert np_._prose_without_a_reading(text, insider) == text
        assert np_._points_without_a_reading([text], insider, "sells") == [text]
    # A clause about the trade itself or its people reads it, and leaves no loose end.
    for second in () if "vs" in trade else ("while the pace suggests weak conviction", "as the timing suggests doubt", "as the size of the sales suggests a lack of faith",
                   "while the one-way flow looks bearish", "while the insider selling pace looks like an exit",
                   "while leadership seems to brace for a slowdown", "as they appear to doubt the plan", "as orders slowed, suggests weak conviction"):
        text = f"{trade}, {second}."
        assert np_._prose_without_a_reading(text, insider) == _COUNTS, second
        left, = np_._points_without_a_reading([text], insider, "sells")
        assert left in (_COUNTS, f"{trade}.", f"{trade}, as orders slowed."), second


@pytest.mark.parametrize("fact,reading", [
    # "raised", "points", "highlighted", "showed" and "pointed" also open a reading: the cut fell on them.
    ("Insiders sold $17.6M after the company raised guidance", "a sign of weak conviction"),
    ("Insiders sold $17.6M as gross margin slipped 300 basis points", "evidence of fading confidence"),
    ("Insiders logged 35 sales after Q3 results highlighted slower bookings", "a vote of no confidence"),
    ("Insiders sold $17.6M while the share count showed a 4.2% rise", "a clear sign of doubt"),
    ("Insiders sold $17.6M after management pointed to softer demand", "which suggests weak conviction"),
    ("Insiders sold $17.6M in 35 trades", "moves that suggest weak conviction"),
    ("Insiders sold $17.6M in 35 trades", "sales that signal doubt"),
    # The company's own act and the market's mood: whoever is confident, the fact stays.
    ("Insiders sold $17.6M while the company raised its dividend by 8%", "signaling confidence in free cash flow"),
    ("Insiders sold $17.6M while the company raised its dividend by 8%", "a sign of confidence in free cash flow"),
    ("Insiders sold $17.6M, though management raised 2027 guidance to $18B", "signaling confidence in demand"),
    ("Insiders sold $17.6M, but the board authorized a $5B buyback", "reflecting fading confidence"),
    ("Insiders sold $17.6M while the company repurchased $2.1B of stock", "showing confidence is not shared at the top"),
    ("Insiders sold $17.6M while short interest climbed to 14.4%", "signaling skepticism about the growth story"),
])
def test_the_cut_never_falls_inside_a_fact(fact, reading):
    """2026-12-31: "Insiders sold $17.6M after the company." and "… as gross margin slipped 300 basis." """
    insider = _insider(0, 35)
    assert np_._prose_without_a_reading(f"{fact}, {reading}.", insider) == f"{fact}."
    assert np_._points_without_a_reading([f"{fact}, {reading}."], insider, "sells") == [f"{fact}."]


def test_a_word_behind_the_reading_never_ends_the_sentence():
    """It read "A 48x multiple and insider selling suggest downside the filings do." """
    text = "A 48x multiple and insider selling suggest downside the filings do not show."
    assert np_._prose_without_a_reading(text, _insider(0, 35)) == _COUNTS
    assert np_._points_without_a_reading([text], _insider(0, 35), "sells") == ["A 48x multiple and insider selling."]


def test_the_insiders_headline_and_the_sentence_under_it_judge_by_the_same_rule():
    insider = _insider(2, 35)
    kept = ("Insiders sold $17.6M, and a 48x multiple and slowing growth suggest limited upside.",
            "A 48x multiple and insider selling suggest limited upside.")
    gone = ("With a 48x multiple and slowing growth, insider selling suggests limited upside.",
            "Heavy selling at a high price suggests limited upside.")
    for text in kept + gone:
        for left in (np_.guard_insider_headline(text, insider), np_.guard_key_management_insight(text, insider, [17.6])):
            assert (left == text) is (text in kept), text
    # Every word of the headline is about the trades: each part of the subject must be a fact we know.
    for text in ("The reduction and high debt suggest limited upside.", "Recent moves and slowing growth suggest limited upside."):
        assert np_.guard_insider_headline(text, insider) != text


def test_a_verdict_on_the_stock_that_names_the_sales_beside_another_fact_stays():
    """2026-12-31: "Net debt and insider selling suggest little cushion" is about the company. The
    counts stood there instead, in a risk called Balance Sheet; one of 61 real summaries (Teradyne)
    had lost its only word of caution."""
    joined = "Net debt of $3.1B and ongoing insider selling suggest little cushion if orders slip."
    factor = {"title": "Balance Sheet", "description": joined, "watch": "Track net debt."}
    report = {"insider_data": _insider(0, 35), "critical_factors": [dict(factor)]}
    np_._gate_factor_readings(report, "TER")
    assert report["critical_factors"] == [factor]
    guard = np_.guard_key_management_insight
    diluted = "Steady dilution and insider selling suggest outside owners are carrying the cost."
    assert guard(diluted, _insider(0, 35), []) == diluted
    # Not beside a table with no trades, and never for what the people think.
    assert guard(diluted, _UNAVAILABLE, []) != diluted
    assert "doubts" not in guard(
        "Net debt and insider selling suggest management doubts the plan.", _insider(0, 35), [])


@pytest.mark.parametrize("sentence,left", [
    ("Revenue grew 21%, and 35 insider sales point to weak conviction.", "Revenue grew 21%."),
    ("The moat is wide, but heavy insider selling suggests doubts at the top.", "The moat is wide."),
    ("Its net debt fell, yet insider sales point to weak conviction.", "Its net debt fell."),
    ("Six insiders made 35 sales, and none bought on the open market, suggesting weak conviction.",
     "Six insiders made 35 sales, and none bought on the open market."),
    ("There were 35 insider sales, and zero purchases, over the past year, suggesting weak conviction.",
     "There were 35 insider sales, and zero purchases, over the past year."),
    # A list keeps its last item: the words behind it hang on the whole sentence.
    ("The CEO sold $9.0M, the CFO $4.0M, and three directors $4.6M, suggesting weak conviction.",
     "The CEO sold $9.0M, the CFO $4.0M, and three directors $4.6M."),
    ("The balance sheet shows $4B of debt, thin coverage, and 35 insider sales, signaling weak conviction.",
     "The balance sheet shows $4B of debt, thin coverage, and 35 insider sales."),
    ("Six insiders sold 52K shares worth $17.6M, no purchases, signaling weak conviction.",
     "Six insiders sold 52K shares worth $17.6M, no purchases."),
    ("While revenue grew 21%, insiders made 35 sales worth $17.6M, suggesting weak conviction.",
     "While revenue grew 21%, insiders made 35 sales worth $17.6M."),
    # A verb the check does not know is still one: the words behind the comma hang on it.
    ("While revenue grew 21%, six insiders parted with $17.6M of stock, suggesting weak conviction.",
     "While revenue grew 21%, six insiders parted with $17.6M of stock."),
    ("The CEO sold $9.0M, the CFO $4.0M, and three directors $4.6M, a pattern that suggests weak conviction.",
     "The CEO sold $9.0M, the CFO $4.0M, and three directors $4.6M."),
    # The name of the reading goes with it.
    ("Six insiders sold 52K shares, a clear signal of waning confidence.", "Six insiders sold 52K shares."),
    ("Insiders sold $17.6M over the past year, and this may signal weak conviction.",
     "Insiders sold $17.6M over the past year."),
    ("Revenue grew 21%, and the imbalance of 35 insider sales suggests weak conviction.", "Revenue grew 21%."),
    # No verb is left: the counts. (It read "35 insider sales ($17.6M) are.")
    ("35 insider sales ($17.6M) are signaling weak conviction.", _COUNTS),
    ("While revenue grew 21%, 35 insider sales worth $17.6M suggest weak conviction.", _COUNTS),
])
def test_what_is_left_of_a_sentence_keeps_its_fact_and_its_verb(sentence, left):
    """It read "Revenue grew 21%, and 35 insider sales." """
    assert np_._prose_without_a_reading(sentence, _insider(0, 35)) == left


# "…, but insider selling is signaling X": the verb goes with the reading, so the half sentence goes too.
_LOSES_ITS_VERB = _each(
    ("{}", "insider selling is signaling caution at the top|insider selling is now signaling caution at the top|"
           "35 insider sales are signaling weak conviction|insider selling keeps signaling doubt about the outlook|"
           "insider selling serves as a sign of weak conviction|steady insider selling acts as a signal of weak conviction|"
           "35 insider sales serve as evidence of weak conviction|35 insider sales stand as evidence of weak conviction|"
           "35 insider sales can be read as a sign of doubt|insider selling is often seen as a sign of doubt|"
           "insider selling may be viewed as a sign of doubt|insider selling comes across as a sign of weak conviction|"
           "insider selling is pointing to weak conviction|insider sales are raising questions about conviction|"
           "insider selling is casting doubt on the plan|insider selling is sending a signal of weak conviction|"
           "insider selling remains a signal of weak conviction|insider sales, at $17.6M, are signaling weak conviction|"
           "insider selling, led by the CEO, is signaling weak conviction"))


@pytest.mark.parametrize("front", [
    "Revenue grew 21%, but", "The moat is wide, but", "Free cash flow is strong, yet", "Margins are holding, and"])
def test_no_half_sentence_is_left_without_its_verb(front):
    """2026-12-31: "Free cash flow is strong, yet insider selling serves." stood in a summary."""
    insider = _insider(0, 35)
    for second in _LOSES_ITS_VERB:
        assert np_._prose_without_a_reading(f"{front} {second}.", insider) == front.rpartition(",")[0] + ".", second


@pytest.mark.parametrize("sentence,left", [
    # The words between "that" and the reading go with it.
    ("Insiders logged 53 sales with no buys, a trend that, if sustained, would signal fading conviction.",
     "Insiders logged 53 sales with no buys."),
    ("Insiders logged 53 sales with no buys, a pattern that, over time, suggests weak conviction.",
     "Insiders logged 53 sales with no buys."),
    ("Insiders logged 53 sales with no buys, an imbalance that, while common, hints at weak conviction.",
     "Insiders logged 53 sales with no buys."),
    ("Insiders made 67 open-market sales worth $74.0M that largely reflect routine diversification.",
     "Insiders made 67 open-market sales worth $74.0M."),
    ("Insiders sold $17.6M in 35 trades, which largely reflects routine estate planning.", "Insiders sold $17.6M in 35 trades."),
    ("Insiders logged 35 sales worth $17.6M over the year, largely reflecting routine diversification.",
     "Insiders logged 35 sales worth $17.6M over the year."),
    ("Insiders made 35 sales worth $17.6M, which in turn suggests weak conviction.", "Insiders made 35 sales worth $17.6M."),
    ("Insiders sold $17.6M in 35 trades, a pace that, if it continues, suggests weak conviction.",
     "Insiders sold $17.6M in 35 trades."),
    ("Insiders sold $17.6M in 35 trades, which, taken together, suggests weak conviction.", "Insiders sold $17.6M in 35 trades."),
    # "that" with a verb of its own is no such link.
    ("Insiders sold stock that is worth $17.6M, signaling weak conviction.", "Insiders sold stock that is worth $17.6M."),
    # An adverb, an open bracket and "Inc." at the cut.
    ("Insiders made 35 sales worth $17.6M, thus signaling weak conviction.", "Insiders made 35 sales worth $17.6M."),
    ("Insiders made 35 sales worth $17.6M, not suggesting much conviction.", "Insiders made 35 sales worth $17.6M."),
    ("Insiders own 1.1% and sold $17.6M only, signaling weak conviction.", "Insiders own 1.1% and sold $17.6M only."),
    ("Insiders sold $17.6M over the last year (35 sales, signaling weak conviction).", "Insiders sold $17.6M over the last year."),
    ("Insiders sold $17.6M of stock in Apple Inc., suggesting weak conviction.", "Insiders sold $17.6M of stock in Apple Inc."),
    # A noun or a time in -ly is no adverb.
    ("Insiders sold $17.6M in 35 trades into the rally signaling weak conviction.", "Insiders sold $17.6M in 35 trades into the rally."),
    ("Insiders logged 35 sales, nearly all in July, signaling weak conviction.", "Insiders logged 35 sales, nearly all in July."),
    # What "that" says of the shares is no link of the reading.
    ("Six insiders sold 52K shares that were vested, signaling weak conviction.", "Six insiders sold 52K shares that were vested."),
    # "and that serves as …" goes with it.
    ("Insiders made 35 sales worth $17.6M, and this serves as evidence of weak conviction.", "Insiders made 35 sales worth $17.6M."),
    ("Insiders made 35 sales worth $17.6M, and that stands as a sign of doubt.", "Insiders made 35 sales worth $17.6M."),
    ("Insiders made 35 sales worth $17.6M, and that remains a sign of weak conviction.", _COUNTS),
    ("Insiders made 35 sales worth $17.6M, and that amounts to a vote of no confidence.", _COUNTS),
    # "since June" is a time, "since demand cooled" a clause.
    ("Insiders made 35 sales worth $17.6M since June, suggesting weak conviction.", "Insiders made 35 sales worth $17.6M since June."),
    ("Growth is solid at 21%, since 35 insider sales suggest weak conviction.", "Growth is solid at 21%."),
    # No verb, though it looks like one.
    ("The 140% run and 35 insider sales in total suggest weak conviction.", _COUNTS),
    ("The stock's 140% run beside 35 insider sales suggests weak conviction.", _COUNTS),
])
def test_what_stands_between_the_fact_and_the_reading_goes_with_it(sentence, left):
    assert np_._prose_without_a_reading(sentence, _insider(0, 35)) == left


_TOLD = "Insiders sold $17.6M in 35 trades and none bought."
_SAYS_MORE_OF_THEM = _each(
    ("{} weak conviction.",
     "The sales suggest|The selling signals|The steady selling signals|The net selling points to|The insider sales show|"
     "The purchases suggest|The trades reflect|The transactions hint at|The imbalance suggests|The pattern signals|"
     "The lack of buying suggests|The absence of any purchases signals|The pace of selling hints at|"
     "The timing of the sales suggests|The sales may also reflect|The sales clearly signal|The buying looks like|"
     "Such selling suggests|These sales likely reflect|This suggests|That pattern reflects|It is a sign of|They signal"),
    ("{} the outlook.",
     "This raises questions about|That casts doubt on|The sales raise doubts about|The imbalance raises concerns about|"
     "Such steady selling raises questions about"))
_SAYS_MORE_OF_THE_COMPANY = _each(
    ("The {} suggests weak demand.",
     "sales decline|sales mix|sales growth of 2%|pace of bookings|pattern of orders|lack of growth|absence of new orders|"
     "flow of orders|buying spree by rivals|selling season|cloud sales trend|activity in cloud|trades desk revenue"),
    ("{}", "The cloud sales suggest healthy demand.|The sales are listed in the filings.|The sales came after a 140% run.|"
           "The stock trades at 48x earnings, which suggests limited upside.|Net debt raises questions about the balance sheet.|"
           "The 48x multiple raises questions about the entry price."))


def test_a_second_sentence_about_the_same_sales_is_judged_too():
    """2026-12-31: "… 35 trades and none bought. The sales suggest weak conviction." stood in a summary and in a
    bear point: only "this", "these" and "such" were taken to speak of the trade before them."""
    insider = _insider(0, 35)
    for second in _SAYS_MORE_OF_THEM:
        text = f"{_TOLD} {second}"
        assert np_._prose_without_a_reading(text, insider) == _TOLD, second
        assert np_._points_without_a_reading([text], insider, "sells") in ([_TOLD], [_COUNTS]), second
        assert second not in np_.guard_key_management_insight(text, insider, [17.6]), second
        # "None bought." between the two tells the same trade.
        apart = f"Insiders sold $17.6M in 35 trades. None bought. {second}"
        assert np_._prose_without_a_reading(apart, insider) == apart[:-len(second) - 1], second
        # Behind a sentence about something else nobody knows whose sales they are.
        other = f"{_TOLD} Revenue grew 21%. {second}"
        assert np_._prose_without_a_reading(other, insider) == other or "insider" in second, second
    for second in _SAYS_MORE_OF_THE_COMPANY:
        text = f"{_TOLD} {second}"
        assert np_._prose_without_a_reading(text, insider) == text, second
        assert np_._points_without_a_reading([text], insider, "sells") == [text], second


@pytest.mark.parametrize("point,left", [
    ("Insiders sold $17.6M in 35 trades. This suggests weak conviction.", "Insiders sold $17.6M in 35 trades."),
    ("Insiders sold $17.6M in 35 trades. Such steady selling signals doubt.", "Insiders sold $17.6M in 35 trades."),
    ("Insiders sold $17.6M in 35 trades, and this signals doubt.", "Insiders sold $17.6M in 35 trades."),
    ("Insiders sold $17.6M in 35 trades; the imbalance signals doubt.", "Insiders sold $17.6M in 35 trades."),
    ("Insiders sold $17.6M in 35 trades. The steady selling may also reflect doubt.", "Insiders sold $17.6M in 35 trades."),
    # A second topic is no loose end, and a verb of its own keeps a sentence.
    ("Free cash flow fell 12%. Insider selling suggests doubt.", "Free cash flow fell 12%. Insider selling."),
    ("Insiders sold $17.6M in 35 trades. They were open market sales, signaling doubt.",
     "Insiders sold $17.6M in 35 trades. They were open market sales."),
])
def test_a_bear_point_does_not_end_on_a_loose_this(point, left):
    """It read "Insiders sold $17.6M in 35 trades. This." """
    assert np_._points_without_a_reading([point], _insider(0, 35), "sells") == [left]


@pytest.mark.parametrize("text", [
    "Monitor Form 4 filings for insider buying signals after the next earnings report.",
    "Track insider buying signals, Q3 guidance, and the next Fed decision.",
    "Look for the first sign of insider buying after the August earnings report.",
    "Follow future Form 4 filings for open-market insider purchases or a sign that equity compensation dilution "
    "begins to decelerate.",
])
def test_what_to_watch_may_name_the_signal_it_waits_for(text):
    report = {"insider_data": _insider(0, 35), "critical_factors": [
        {"title": "X", "description": "Debt is low.", "watch": text}]}
    np_._gate_factor_readings(report, "TER")
    assert report["critical_factors"][0]["watch"] == text


def test_a_mood_is_the_traders_only_where_the_clause_is_about_them():
    """"… while the shares fell 30%, on fears of a slowdown": the market's fears, two commas behind a trade."""
    insider = _insider(0, 35)
    for sentence in _each(
            ("Insiders sold $17.6M while the shares fell 30%, {} fears of a slowdown.", "on|in|amid|under|with|by|from"),
            ("Insiders sold $17.6M while short interest rose to 14.4%, a sign of skepticism {}.",
             "among hedge funds|across the sector|from analysts|toward chip makers")):
        assert np_._insider_reading(sentence, insider) is None, sentence
    for sentence in _each(
            ("Insiders sold $17.6M, {} fears of a slowdown.", "on|in|under|with|by|from"),
            ("Insiders sold $17.6M while orders slipped, a show of skepticism {}.",
             "among executives|among the top executives|from the CEO|at the top"),
            ("Insiders sold $17.6M, {}.",
             "apparently convinced the shares had run too far|a sign they doubt the rally|moves that likely anticipated the guide"),
            ("With insiders selling $17.6M, {} at the top looks thin.", "confidence|conviction|faith")):
        assert np_._insider_reading(sentence, insider) is not None, sentence
    flagged = "Insider selling is a red flag that management expects a downturn."
    assert np_._prose_without_a_reading(flagged, insider) == _COUNTS


@pytest.mark.parametrize("sentence,left", [
    ("Insiders made 2 purchases worth $2.0M, but 35 sales worth $17.6M, signaling weak conviction.",
     "Insiders made 2 purchases worth $2.0M, but 35 sales worth $17.6M."),
    ("Two insider purchases ($2.0M) stand against 35 insider sales ($17.6M), and that imbalance suggests weak conviction.",
     "Two insider purchases ($2.0M) stand against 35 insider sales ($17.6M)."),
    # No verb is left for the second side: the table's counts.
    ("Insiders made 2 purchases worth $2.0M, but 35 sales worth $17.6M suggest weak conviction.", None),
    ("Insiders made 2 purchases worth $2.0M, while 35 sales worth $17.6M suggest weak conviction.", None),
    ("Insiders made 35 sales worth $17.6M, though 2 purchases worth $2.0M hint at confidence.", None),
    ("Insiders made 2 purchases worth $2.0M, but 35 sales worth $17.6M serve as a sign of weak conviction.", None),
    ("Insiders made 2 purchases worth $2.0M, and 35 sales worth $17.6M are read as signaling weak conviction.", None),
    ("Insiders made 35 sales worth $17.6M, though 2 purchases worth $2.0M can be read as a sign of confidence.", None),
    ("Insiders made 2 purchases worth $2.0M, but 35 sales worth $17.6M serve, together, as a sign of weak conviction.", None),
])
def test_a_sentence_never_loses_one_of_two_sides(sentence, left):
    """The $17.6M of sales went with the reading, and "2 purchases worth $2.0M" was all it said."""
    insider = _insider(2, 35)
    assert np_._prose_without_a_reading(sentence, insider) == (left or np_._insider_counts_text(insider))


def test_a_card_about_the_insiders_still_says_something_about_them():
    """A risk called "Insider Selling" was left with "Results are strong." """
    text = "Results are strong, but 35 insider sales against zero purchases signal weak conviction."
    counts = np_._insider_counts_text(_insider(0, 35))
    for title, left in (("Insider Selling", f"Results are strong. {counts}"),
                        ("Balance Sheet", "Results are strong.")):
        report = {"insider_data": _insider(0, 35), "critical_factors": [
            {"title": title, "description": text, "watch": "Track net debt."}]}
        np_._gate_factor_readings(report, "TER")
        assert report["critical_factors"][0]["description"] == left


# Words that only count where they speak of the trade. Each is one entry of a list in the check.
_SAID_OF_THE_TRADE = _each(
    # a clause that hangs on the trade
    ("Insiders sold 35 times, {} a lack of conviction.",
     "which|it|they|their|who|whose|to|for|in|on|under|per|by|from|without|because|due to|owing to|driven by|tied to|"
     "linked to|related to|out of|at|ahead of|part of|proof of|proof that|evidence of|signs of|as part of|as proof of"),
    ("Insiders sold 35 times, {} a lack of conviction.",
     "signals|signaling|signalling|signaled|suggests|suggesting|suggested|reflects|hints|shows|shown|points to|appears|"
     "seems|looks|reads|speaks|betrays|conveys|confirms|reveals|highlights|expresses|means|indicates|indicating|"
     "indicated|raises|makes|validates|proves|proving|demonstrates|underscores|underlines|comes from|implies|imply|"
     "implied|implying|stems from|stem from|stemming from|came from|made|doubting|fearing|expecting|taking|cashing|"
     "locking|hedging|betting on|believing in|hoping for|anticipating|worrying over|bracing for|lacking|losing|seeing|"
     "sensing|heading for|endorsing|may be|might be|could be|would be|should be|can be|will be|is|are|was|were|has|"
     "have|had|do show|does show|did show"),
    ("Insiders sold 35 times, {} looks like a lack of conviction.", "this|that|these|those|such|this clearly|that also"),
    ("Insiders sold 35 times, {} for lack of conviction.",
     "no doubt|also|even|just|only|rather|not|hardly|perhaps|maybe|still|thus|hence|most|more|largely|not even just|"
     "unsure|sure|uncertain|certain|unconvinced|convinced|unimpressed|impressed|unwilling|willing|confident|wary|cautious|"
     "nervous|uneasy|worried|optimistic|pessimistic|bullish|bearish|gloomy|skeptical|fearful|pleased|spooked|alarmed|"
     "encouraged|eager|keen|reluctant|mindful|content|happy|ready|braced|prompted|motivated"),
    ("Insiders sold 35 times, wary {} a lack of conviction.",
     "of|about|over|that|on|by|with|to|for|in|at|as|given|after|enough of|and in|or in"),
    ("Insiders sold 35 times, a clear {} of weak conviction.",
     "sign|signal|vote|mark|hint|show|gesture|indication|move|pattern|step|reflection|hedge|bet|warning|endorsement|"
     "verdict|statement|message|response|reaction|silence|trend|decision|choice|reminder|display|imbalance|cause|reason|"
     "sale|selling|trade|trading|transaction|disposal|activity|flow|exit|exodus|spree|wave|streak|pace|matter|function|"
     "product|result|case|question"),
    ("Insiders sold 35 times and {} weak conviction.", "imply|signal|show|convey"),
    ("Insiders bought 3 times, and the added {} is a vote of confidence.", "stake|holding"),
    ("Insiders sold 35 times, a move {} a lack of conviction.",
     "of|that shows|which shows|to show|in|for|on|by|from|rather of|driven by|tied to|linked to|related to|meant for|"
     "designed for|likely from|with|against"),
    ("Insiders sold 35 times, {} sign of weak conviction.",
     "a|an odd|the|one|no|another|clear|further|fresh|a very clear|as a clear|as the one"),
    ("Insiders sold 35 times, {}, for lack of conviction.", "a clear pattern|the usual selling|a quiet message"),
    ("Insiders sold 35 times, {}.", "a lack of conviction|a loss of faith|the absence of real conviction"),
    ("Insiders sold 35 times, and the {} is likely planned.",
     "selling|buying|heavy selling|usual buying|very steady selling"),
    ("Insiders sold 35 times, a {} that hints at weak orders.", "move|sign|pattern|trade"),
    ("Insiders sold 35 times, {} for lack of conviction.",
     "a loss of faith|a clear pattern|a lack of buying|the absence of any purchases|a stake reduction|an ownership cut|"
     "a share increase|a holding cut|the share reduction"),
    ("Insiders sold 35 times, with {} in sight.",
     "conviction|confidence|faith|belief|no conviction|little real conviction"),
    # a clause with nothing of its own passes it on
    ("Insiders sold 35 times ({}), for lack of conviction.", "$52M|12mo|a|even|also|just|then|now|notably|$5.2M a yr"),
    ("Insiders sold 35 times {} a weak quarter, for lack of conviction.", "amid|despite|alongside"),
    ("Insider sales and weak orders {} a lack of conviction.",
     "both show|together show|suggest|signal|reflect|indicate|imply|hint at|point to"),
    ("Insiders sold 35 times while {} little, signaling weak conviction.",
     "buying|purchasing|acquiring|trimming|selling|unloading|offloading|dumping|shedding"),
    # a count is a trade without the word "insider"
    ("The insider filings are in: {} sells, for lack of conviction.",
     "35|1,200|no|zero|one|two|three|net|heavy|steady|persistent"),
    ("The insider filings are in: 35 {}, for lack of conviction.",
     "buy|buys|sell|sells|sales|selling|buying|purchase|purchases|open-market buys|open market buys|share sales|stock sales"),
    ("The finance officer and two others {}, for lack of conviction.",
     "reduced their stakes|trimmed their holdings|cut their position|added to their stake"),
    # their mind, wherever it stands
    ("Insiders sold 35 times while orders slip, and {} doubts look deeper.",
     "their|insiders'|insider's|insiders\u2019|executives'|executive's|management's|management\u2019s|leadership's|leaders'"),
    ("Insiders sold 35 times while orders slip, and their {} looks lower.",
     "worry|worries|doubt|doubts|confidence|conviction|faith|belief|trust|fear|fears|enthusiasm|optimism|pessimism|caution|"
     "mood|sentiment|appetite|wariness|nerve|nerves|nervousness|unease|uneasiness|skepticism|gloom|reluctance|own mood|"
     "usual mood|own usual mood"),
    # said of nobody else
    ("{} came up in a weak quarter, while insiders sold 35 times.",
     "Skin in the game|Voting with their feet|A 10b5-1 plan|Profit-taking|Profit taking|Estate planning|"
     "Money off the table|Chips off the table|Personal reasons|Tax planning|Tax-planning"),
    # the clause in front waits for its subject
    ("{}, insiders sold 35 times.",
     "Fearing a slowdown|Spooked by weak orders|Unsurprisingly|Lacking conviction|With confidence in doubt"),
    ("Orders fell; {}, insiders sold 35 times.", "fearing a slowdown|unsurprisingly"),
    ("Insiders sold 35 times; {} planned.", "this looks|that looks|it looks|such a pace looks|these likely were|they look"),
    # a mood
    ("Insiders, {}, sold 35 times.",
     "fearful of a slowdown|with some fear|with fears|anticipating a miss|who anticipate a miss|which anticipates a miss|"
     "bracing for a miss|braced for a miss|who brace for a miss|wary of a miss|with wariness|nervous over orders|"
     "with nervousness|uneasy over orders|with uneasiness|gloomy over orders|with gloom|skeptical of the plan|"
     "with skepticism|spooked by orders|pleased with the price|who are reluctant holders|with reluctance|betraying gloom|"
     "to betray gloom|endorsing the plan|unsurprisingly|to no surprise|unimpressed|impressed|with cold feet|"
     "on brighter days|hedging against a miss|in a hedge against a miss|who find it too expensive|who find it too rich|"
     "with waning appetite|with fading appetite|with little appetite|with strong appetite|with healthy appetite|"
     "with growing appetite|with weak appetite|with shrinking appetite|who are not holding their breath|"
     "heading for the door|heading for the exits|who head for the exit|as part of a new savings plan|"
     "as part of their program|as part of their programs"),
    ("Insiders {} cautious and sold 35 times.",
     "have grown|has turned|had become|have now grown|have grown more|have clearly turned very"),
)
# A company, a market or a price beside the trade: the hedge is theirs.
_OF_THEIR_OWN = (
    "competitors|company debt|cash flow|hedge funds|better margins|headwinds|lackluster demand|losses|providers|"
    "content costs|certain customers|happy customers|eager buyers|nervous lenders|cautious consumers|ready-mix volumes|"
    "implant volumes|sensor demand|makers of chips|market share|takeover talk|readers|speakers|provisions|commodity costs|"
    "comparable traffic|compensation costs|expectations|indicators|appearances|supply|assembly|Italy|July|"
    "the product mix|part shortages|"
    "results|decisions on rates|messages from regulators|trends in ads|steps toward approval|hopes for a deal|"
    "fears of recession|worries over rates|doubts about demand|headcount|headline inflation|this segment|that market|"
    "these headwinds|those contracts|such weakness|most customers|more rivals|only one plant|likely delays|the stock|"
    "a slowdown|the cloud unit|its largest customer|one large customer|no rival|another rival|further cuts|fresh supply|"
    "the CEO's plan|analysts|investors|consumer confidence|investor optimism|market sentiment|shareholder faith")
_SAID_OF_THE_COMPANY = _each(
    *((f"Insiders sold 35 times{link}{{}} {says}.", _OF_THEIR_OWN)
      for link in (", while ", ", and ", "; ", ", as ", " but ", " after ", ", though ")
      for says in ("may slow", "likely fell", "looks stretched", "suggests a weak year", "points to a reset")),
    *((f"{{}} {says}{link}insiders sold 35 times.", _OF_THEIR_OWN)
      for link in (", while ", ", and ", "; ") for says in ("may slow", "appears weak", "hints at a reset")),
    ("Insiders sold 35 times while orders slip, and {} doubts look deeper.", "lenders'|customers'|the market's"),
    # another subject before the word, or between it and the trade
    ("A buyback plan {} the float sits beside 5 insider purchases.", "designed to shrink|meant to cut|aimed to lower"),
    ("35 insider sales sit beside a valuation {} looks stretched.", "that|which"),
    ("35 insider sales sit beside a rival {} could cut prices.", "that|which|who"),
    ("Orders grew 9%, {} strong demand, and insiders sold 35 times.",
     "likely reflecting|suggesting|pointing to|probably on|perhaps on"),
    ("Insiders sold 35 times{}.",
     "; debt is low; this likely reflects a careful board|; in a likely recession, orders fall|"
     " and lenders suggest a weak year| and bond prices reflect weak confidence"),
    ("35 insider sales while buybacks {} a strong year.", "suggest|signal|both suggest"),
    ("35 insider sales and lenders {} terms.", "likely tighten|probably tighten|may tighten"),
    ("{}, and insiders sold 35 times.",
     "Fearing a slowdown, customers cut orders|Orders are down, their confidence is low|"
     "Customers cut orders, their doubts look deep"),
    ("This likely shows weak orders{} insiders sold 35 times.", ";| \u2014|:"),
    ("Orders from {} customers in the nine western states of the union outpaced the 35 insider sales.",
     "wary|nervous|skeptical"),
    # sales that are the company's
    ("Insiders sold 35 times while {} looks likely.", "zero sales growth|no sales volume|no sales volumes"),
    ("Insiders sold 35 times while {} per store look stretched.", "$500 sales|$1,500 sales|1.5 sales|x3 sales"),
    ("Insiders sold 35 times, and the added {} likely fell.", "selling costs|selling pressure|selling prices|"
     "selling price|selling expenses|selling expense|selling cost|buying power"),
    # what it may do to the price
    ("Insider selling {} on the shares.", "may weigh|might weigh|could weigh|would weigh|could still weigh|may press|"
                                          "could drag|may put pressure|could add weight"),
    ("Insider selling could {} the shares.",
     "add to the swings of|put a lid on|hurt|push|depress|limit|cap|lead to a fall in|cause a fall in|draw attention to|trigger a fall in"),
    ("Insider selling may {} next year.", "continue|resume|rise|fall|slow|increase|follow the price|matter less|change"),
    ("35 insider sales meet {} skepticism.", "market|investor"),
)


# What is left of the sentence once the reading is cut off, for each word it may start with or end on.
_CUT_AT = _each(
    ("Insiders sold stock 35 times, {} weak conviction.",
     "signaling|suggesting|indicating|showing|reflecting|implying|pointing to|hinting at|raising|confirming|validating|"
     "proving|demonstrating|revealing|underscoring|underlining|highlighting|expressing|meaning|driven by|due to"),
    ("Insiders sold stock 35 times {} weak conviction.",
     "which signals|that signals|and signals|to signal|which will signal|which would signal|which could signal|"
     "which may signal|that might signal|and can signal|which implies|which proves|which means"),
    ("Insiders sold stock 35 times because {}.", "they have lost faith|executives doubt the plan"),
    ("Insiders sold stock 35 times, which could be {} as weak conviction.", "seen|viewed|taken|read"),
    ("Insiders sold stock 35 times as {} of weak conviction.",
     "evidence|proof|a sign|a clear sign|a signal|an indication|a show|a vote|an early indication"),
    ("Insiders sold stock 35 times {} signaling weak conviction.",
     "and|but|while|with|as|to|for|or|which|that|also|further|clearly|strongly|even|and even|, but clearly"),
)
# The aside loses its only verb with the reading; the main clause stands alone.
_ASIDE = _each(("Growth is solid, {} insider selling suggests some doubt.",
                "though|although|while|whereas|since|even though"))
_VERBS = ("sold|bought|logged|made|recorded|completed|executed|show|shows|showed|total|totals|totaled|is|are|was|were|has|"
          "have|had|outweigh|outnumber|outpace|outpaced|exceed|exceeded|dominate|dumped|unloaded|reached|rose|fell|grew|"
          "increased|expanded|diluted|stand|stands|remain|remains|came|come|comes|continue|continues|continued|run|runs")


def test_the_cut_leaves_a_whole_sentence():
    insider = _insider(0, 35)
    for sentence in _CUT_AT:
        assert np_._prose_without_a_reading(sentence, insider) == "Insiders sold stock 35 times.", sentence
    for sentence in _ASIDE:
        assert np_._prose_without_a_reading(sentence, insider) == "Growth is solid.", sentence
    for verb in _VERBS.split("|"):
        told = f"The 35 insider sales {verb} a yearly figure"
        assert np_._prose_without_a_reading(f"{told}, signaling weak conviction.", insider) == f"{told}.", verb
    # Without a verb it is no sentence: the counts take its place. A point of the thesis needs none.
    bare = "The 35 insider sales over a full year"
    assert np_._prose_without_a_reading(f"{bare}, signaling weak conviction.", insider) == _COUNTS
    assert np_._points_without_a_reading([f"{bare}, signaling weak conviction."], insider, "sells") == [f"{bare}."]
    assert np_._prose_without_a_reading("Even so, though insider selling suggests doubt.", insider) == _COUNTS
    assert np_._prose_without_a_reading(
        "Debt is low while growth is solid, though insider selling suggests doubt.", insider) == (
        "Debt is low while growth is solid.")
    # The longest part that reads nothing stays; one without a figure gives way to the counts.
    raised = "Insiders made 35 stock sales, raising the yearly total to $17.6M"
    assert np_._prose_without_a_reading(f"{raised}, signaling doubt.", insider) == f"{raised}."
    assert np_._points_without_a_reading([f"{raised}, signaling doubt."], insider, "sells") == [f"{raised}."]
    for bare in ("Heavy insider selling over the past year signals doubt.",
                 "Insiders have sold their shares all year, signaling doubt."):
        assert np_._points_without_a_reading([bare], insider, "sells") == [_COUNTS]
        assert np_._prose_without_a_reading(bare, insider) == _COUNTS
    # A cut that still reads the trade is cut further, or not used; five words are the least.
    assert np_._prose_without_a_reading(
        "Insiders sold stock 35 times, reflecting doubt and signaling weak conviction.", insider) == "Insiders sold stock 35 times."
    assert np_._points_without_a_reading(["35 insider sells signal doubt."], insider, "sells") == [_COUNTS]


_TITLES_THAT_ANSWER = _each(
    ("{} Insider Confidence", "Loss of|Lost|Losing|Lack of|Lacking|No|Low|Weak|Weakening|Fading|Waning|Eroding|Shaken|High|"
                              "Strong|Growing|Rising|Falling"),
    ("Insider Confidence {}", "Reversal|Deficit|Crisis|Collapse"),
    ("Insider Activity {} Doubt", "Signals|Shows|Suggests|Reveals|Raises"),
    ("Insider Sentiment {} Doubt", "Signals|Shows|Suggests|Reveals|Raises"),
    ("No Insider {}", "Conviction|Trust|Optimism|Appetite"),
    ("Insider {}", "Cashing Out|Profit-Taking|Selling Reflects Caution"),
)
_TITLES_THAT_NAME = [
    "Insider Confidence", "Insider Conviction & Alignment", "Insider Selling", "Insider Selling & Leadership Confidence",
    "Management Confidence & Insider Selling", "Strong Insider Ownership & Conviction", "Insider Stake Shows Confidence",
    "Insider Holdings Show Confidence", "High Insider Alignment, High Confidence", "Insider Activity", "Low Debt",
    "Owners Among Insiders Show Confidence",
    "Weak Consumer Confidence", "Competition", "High Insider Selling", "Rising Insider Sales", "No Insider Buying",
    "Strong Insider Buying", "", None, 7,
]


def test_a_factor_title_names_the_topic_not_the_answer(caplog):
    def title(text):
        report = {"insider_data": _insider(0, 35), "critical_factors": [{"title": text, "description": "Debt is low."}]}
        np_._gate_factor_readings(report, "TER")
        return report["critical_factors"][0]["title"]
    with caplog.at_level(logging.WARNING, logger=np_.__name__):
        assert [t for t in _TITLES_THAT_NAME if title(t) != t] == []
    assert "insider-guard" not in caplog.text
    assert [t for t in _TITLES_THAT_ANSWER if title(t) != "Insider Activity"] == []


def test_each_word_counts_beside_a_trade_and_only_there():
    insider = _insider(0, 35)
    assert [s for s in _SAID_OF_THE_TRADE if np_._insider_reading(s, insider) is None] == []
    assert [s for s in _SAID_OF_THE_COMPANY if np_._insider_reading(s, insider) is not None] == []


def test_a_model_stuck_in_a_loop_costs_no_time():
    insider = _insider(2, 35)
    started = time.perf_counter()
    for unit in ("and ", ", ", "\u2019", "'", "a ", "a-", "insiders sold ", "insiders sold 3 times, ", "which signals a ",
                 "their own confidence ", "part of a ", "slowly ", "Insiders sold 3 times. They ", "x that ", "35 sales ",
                 "suggest risk ", "likely ", ", but sales", "suggesting dilution ", "signal ", "thus ", ", that"):
        for size in (3900, 60000):
            text = f"Insiders sold 35 times, {unit * (size // len(unit))} for lack of conviction."
            np_._prose_without_a_reading(text, insider)
            np_._points_without_a_reading([text], insider, "sells")
            np_._told_without_the_reading(text, insider, "watch")
    assert time.perf_counter() - started < 20
    assert np_._insider_reading("Insiders sold 35 times" + " " * 3950 + "for lack of conviction.", insider)
    assert np_._insider_reading("Insiders sold 35 times" + " " * 3960 + "for lack of conviction.", insider) is None


def _trades(*rows):
    return {"transactions": [dict(zip(("type", "count", "people", "value"), row)) for row in rows]}


class _Counted:
    """A pattern that counts the searches made with it, and the characters they were given."""

    def __init__(self, pattern):
        self.pattern, self.calls, self.chars = pattern, 0, 0

    def search(self, text, start=0, end=None):
        end = len(text) if end is None else end
        self.calls, self.chars = self.calls + 1, self.chars + end - start
        return self.pattern.search(text, start, end)


def test_a_verdict_is_read_once_however_long_the_model_goes_on(monkeypatch):
    """Every "suggest" of such a text walked to both of its ends: 2.8 s for one field."""
    insider = _insider(0, 35)
    ahead, back = _Counted(np_._SPEAKS_OF_THE_PEOPLE_RE), _Counted(np_._FULL_SENTENCE_RE)
    with monkeypatch.context() as patched:
        patched.setattr(np_, "_SPEAKS_OF_THE_PEOPLE_RE", ahead)
        patched.setattr(np_, "_FULL_SENTENCE_RE", back)
        text = "Insider selling suggest risk, " + "suggest risk, " * 250
        np_._trade_reason_hit(text, insider, lambda hit: hit.start() > len(text))   # nobody's: no verdict asked
        assert (ahead.calls, back.calls) == (0, 0)
        kept = [np_._joint_verdict_end(text, hit, list(np_._CLAUSE_END_RE.finditer(text)), insider)
                for hit in np_._TRADE_REASON_RE.finditer(text)]
        assert len(kept) > 200 and not any(kept)
        assert ahead.chars <= len(kept) * 15 * (np_._JOINT_REACH + 1)
        assert back.calls <= len(kept) * np_._JOINT_REACH
        # Without a comma: a few hundred characters in front of each verb, not all of them.
        ahead.chars, trades = 0, _Counted(np_._INSIDER_TRADE_RE)
        patched.setattr(np_, "_INSIDER_TRADE_RE", trades)
        text = "Insider selling " + "suggest limited upside " * 170
        kept = [np_._joint_verdict_end(text, hit, list(np_._CLAUSE_END_RE.finditer(text)), insider)
                for hit in np_._TRADE_REASON_RE.finditer(text)]
        assert len(kept) > 150 and not any(kept)
        assert 0 < trades.chars <= len(kept) * 2 * np_._JOINT_CHARS
        assert 0 < ahead.chars <= len(kept) * 2 * np_._JOINT_CHARS
    for unit in ("may, ", "looks, ", "suggest risk, ", "may slow, ", "suggest a full price and ", "debt and ", "48x ",
                 "size of the insider ", "during the ", "that "):
        text = f"A 48x multiple and insider selling suggest {unit * (3800 // len(unit))}. Insiders fear a slump."
        started = time.process_time()
        np_._prose_without_a_reading(text, insider)
        np_._points_without_a_reading([text], insider, "sells")
        assert time.process_time() - started < 1, unit


@pytest.mark.parametrize("insider, text", [
    (_insider(0, 35), _COUNTS),
    (_insider(5, 10), "Insiders made 10 sales ($17.6M) and 5 purchases ($2.1M) in the last 12 months."),
    (_trades(("Sells", 1, 1, "$5.8M")), "1 insider made 1 sale ($5.8M) in the last 12 months, and none bought on the open market."),
    (_trades(("Buys", 1, None, "$5.8M")), "Insiders made 1 purchase ($5.8M) in the last 12 months, and none sold on the open market."),
    (_trades(("sells", 3607, 1200, "~$6.4B")), "1,200 insiders made 3,607 sales (about $6.4B) in the last 12 months, and none bought on the open market."),
    (_trades(("Sells", 4.0, True, "N/A")), "Insiders made 4 sales in the last 12 months, and none bought on the open market."),
    (_trades(("Sells", 4, 0, None)), "Insiders made 4 sales in the last 12 months, and none bought on the open market."),
    (_trades(("Sells", 4, -2, "$0")), "Insiders made 4 sales ($0) in the last 12 months, and none bought on the open market."),
    (_trades(("Sells", NAN, 2, "$1")), ""), (_trades(("Sells", None, 2, "$1")), ""), (_trades(("Sells", -3, 2, "$1")), ""),
    (_trades(("Sells", 0, 0, "$0"), ("Buys", 0, 0, "$0")), ""), (_trades(("Gifts", 9, 2, "$1")), ""),
    (_UNAVAILABLE, ""), ({**_insider(0, 35), "unavailable": True}, ""), ({}, ""), (None, ""), ([], ""),
    ({"transactions": None}, ""), ({"transactions": ["junk", None]}, ""),
])
def test_the_counts_in_words(insider, text):
    assert np_._insider_counts_text(insider) == text
    if text:
        for guard in (np_.guard_key_management_insight(text, insider, []), np_._prose_without_a_reading(text, insider),
                      *np_._points_without_a_reading([text], insider, "sells")):
            assert guard == text, "our own words are no reading"


@pytest.mark.parametrize("report", [
    {}, {"core_thesis": None, "critical_factors": None}, {"core_thesis": [], "critical_factors": ["x", None, 3, {}]},
    {"core_thesis": {"bull_case": None, "bear_case": [None, 3]}, "critical_factors": [{"description": None}]},
    {"core_thesis": {"bear_case": "Insider sales look planned."}, "critical_factors": {"a": 1}, "insider_data": "x"},
    {"core_thesis": {}, "critical_factors": 5},
])
def test_an_odd_report_passes_both_gates_unharmed(report):
    before = copy.deepcopy(report)
    np_._gate_thesis_readings(report, "X")
    np_._gate_factor_readings(report, "X")
    assert report == before


# ── both guards on the real jobs ─────────────────────────────────────

class _Gemini:
    """A model that writes the wrong sentences again."""

    async def create_narrative_cache(self, system_instruction, evidence, ttl_minutes=None):
        return None

    async def delete_cache(self, handle):
        return None

    async def generate_text(self, prompt, system_instruction=None, thinking_budget=None):
        if '"Insider & Management" section' in prompt:
            # 27.6% stands in the style brief as an example of how to write a figure.
            return {"text": f"{_TER_INSIGHT} The founder owns 27.6% of the shares."}
        if "shown next to the insider score" in prompt:
            return {"text": "Executives cash out under 10b5-1 plans"}
        if "Explain WHY the stock moved" in prompt:
            return {"text": _TSLA_TEXT}
        return {"text": "Plain text."}


@pytest.mark.asyncio
@pytest.mark.parametrize("persona_key", PERSONA_KEYS)
async def test_a_generated_report_shows_no_motive_no_invented_percent_and_no_denied_news(persona_key):
    persona = get_persona_config(persona_key)
    out = _collected(_teslas_67_lines(), persona=persona_key)
    report = _report(out)
    report["price_action"] = copy.deepcopy({**_TSLA, "current_price": 440.0, "prices": [390.0, 440.0]})
    evidence = f"{C.build_financial_context(out)}\nDividend yield: 0.23%"
    assert np_._percentages(np_._style_block(persona)).count(27.6) == 1
    jobs = np_.build_narrative_jobs(persona, evidence, report)
    await np_.run_narrative_jobs(jobs, _Gemini(), persona, evidence=evidence)
    assert report["key_management"]["ownership_insight"] == (
        f"{_SOLD} {_TER_INSIGHT.split('. ', 1)[1]}")
    assert report["_scoring_inputs"]["insider"]["key_insight"] == (
        "Insiders sold, and none bought on the open market")
    assert report["price_action"]["narrative"] == _TSLA_FACTS


class _Reader:
    """A model that reads the trades wherever insiders come up. ``answers`` False: its JSON is unusable."""

    def __init__(self, answers=True):
        self.answers = answers

    async def generate_json(self, prompt, **_):
        if not self.answers:
            return {"text": "not JSON"}
        if '"critical_factors"' in prompt:
            return {"text": json.dumps({"critical_factors": [
                {"title": "Insider Cashing Out", "severity": "high",
                 "description": "Insiders logged 10 sales in a year, showing persistent profit-taking.",
                 "watch": "Follow new Form 4 filings for insider purchases as evidence of management conviction."},
                {"title": "Free Cash Flow", "severity": "low", "description": "FCF fell 4%.", "watch": "The next 10-Q."},
            ]})}
        return {"text": json.dumps({
            "bull_case": ["Net cash of $29B.", "Margins may widen."],
            "bear_case": ["10 insider sells vs 0 buys signals a lack of confidence.", "Deliveries fell 9%."]})}


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", [True, False])
async def test_the_summary_the_thesis_and_the_factors_of_a_report_read_no_trade(answers, monkeypatch):
    monkeypatch.setattr(np_, "score_coverage_note", lambda *_: "The score covers 7 of 9 sections.")
    persona = BUFFETT
    out = _collected(_teslas_67_lines(), persona=persona.key)
    report = _report(out)
    evidence = C.build_financial_context(out)
    job, = [j for j in np_.build_narrative_jobs(persona, evidence, report) if j.label == "executive_summary_text"]
    summary = "Tesla builds cars. Heavy insider selling likely reflects waning confidence. Debt is low."
    counts = np_._insider_counts_text(report["insider_data"])
    assert counts.startswith("4 insiders made 10 sales (")
    assert job.postprocess(summary) == (
        f"Tesla builds cars. {counts} Debt is low. The score covers 7 of 9 sections.")
    # The answer itself, or, when it cannot be read, what the report held before it.
    report["core_thesis"] = {"bull_case": ["Net cash of $29B.", "Margins may widen."],
                             "bear_case": ["10 insider sells vs 0 buys, signaling doubt.", "Deliveries fell 9%."]}
    report["critical_factors"] = [
        {"title": "Insider Cashing Out", "severity": "high",
         "description": "Insiders logged 10 sales in a year, reflecting doubt.",
         "watch": "Follow new Form 4 filings for insider purchases to signal faith."},
        {"title": "Free Cash Flow", "severity": "low", "description": "FCF fell 4%.", "watch": "The next 10-Q."}]
    await np_.synthesize_core_thesis(report, persona, _Reader(answers), evidence)
    await np_.synthesize_critical_factors(report, persona, _Reader(answers), evidence)
    assert report["core_thesis"] == {
        "bull_case": ["Net cash of $29B.", "Margins may widen."],
        "bear_case": ["10 insider sells vs 0 buys.", "Deliveries fell 9%."]}
    assert report["critical_factors"] == [
        {"title": "Insider Activity", "severity": "high", "description": "Insiders logged 10 sales in a year.",
         "watch": "Follow new Form 4 filings for insider purchases."},
        {"title": "Free Cash Flow", "severity": "low", "description": "FCF fell 4%.", "watch": "The next 10-Q."}]
