"""Tracking and Whales: four points of the app check of 2026-12-27.

T1  Portfolio Insights said "the rated stocks now show higher margins" in a week when nothing had
    changed at the companies: Intel's amount had been cleared. The Insight now names the reason,
    and it speaks about the companies only when their own ratings moved the point.
T3  "NVDA, CRWV this week" stood over a sale almost two weeks old, by "Teter Timothy S.", whose
    title read "officer: EVP, General Counsel and Sec".
T4  "Exited: V, MA, UNH" was the whole line of a filing that closed sixteen positions.
T6  "0.10% → 0.00%" and "New positions: …" on a politician's filing. Members disclose trades,
    never what they hold, so both were guesses.

Inline fakes only: no network, no Supabase.
Run: cd backend && ./venv/bin/python -m pytest tests/test_app_check_2026_12_28_tracking.py -q
"""
from __future__ import annotations

import asyncio
import dataclasses
import itertools
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.schemas.portfolio_digest import (
    SECTION_SNAPSHOTS,
    TREND_DOWN,
    TREND_UP,
    DigestBodyResponse,
    DigestRowResponse,
    DigestSectionResponse,
)
from app.schemas.tracking import TrackingFeedResponse
from app.schemas.whale import WhaleProfileResponse, WhaleTradeResponse
from app.services import _whale_13f_diff as diff13f
from app.services import portfolio_digest_facts as f
from app.services import portfolio_digest_sentences as s
from app.services import portfolio_digest_service as digest
from app.services import tracking_service as ts
from app.services import whale_service as ws
from app.services._insider_common import _display_name, normalize_insider_name
from app.services._whale_common import names_line
from app.services._whale_congress import build_congress_book
from app.services.agents.portfolio_boundary import PORTFOLIO_DIGEST_DISCLAIMER
from app.services.tracking_congress_gate import gate_congress_trades
from app.services.tracking_service import TrackingService
from app.services.whale_service import WhaleService
from app.utils.market_hours import ET


# ── T1: Portfolio Insights names the reason ──────────────────────────────────────────────


_SATURDAY = datetime(2026, 12, 26, 10, 0, tzinfo=ET)      # covers Dec 21-25
_ABOUT_THE_COMPANIES = "On average, the rated stocks"     # how every meaning starts
_MARGINS = s.MEANINGS[("profitability", TREND_UP)]
_INTEL_CLEARED = "INTC no longer has an amount in this portfolio; it was rated Low on Profitability."


def _read(weights, held=(), **points):
    """The five Snapshot points of a portfolio, `weights` = ticker → its share of the value.
    `points` gives one point's ratings (0 = not rated on it); all the others are Moderate (3)."""
    axes = []
    for key, _ in f.SNAPSHOT_AXES:
        rows = [(t, w, points.get(key, {}).get(t, 3)) for t, w in weights.items()]
        total = sum(w for _, w, r in rows if r)
        score = round(sum(w * r for _, w, r in rows) / total, 2) if total else None
        axes.append({
            "key": key, "level": 0 if score is None else int(score + 0.5), "score": score,
            "pending": 0,
            "holdings": [{"ticker": t, "weight_pct": w, "rating": r, "pending": False}
                         for t, w, r in rows]})
    return f.read_snapshot({"axes": axes, "radar_rated_value_pct": 100.0,
                            "considered_value_pct": 100.0}, [*weights, *held])


def _facts(then, now):
    """The digest facts of `now`, compared with the summary saved a week earlier (`then`, None
    for the first summary there is)."""
    baseline = then and f.parse_stored(json.loads(json.dumps(f.stored_snapshot(then))), "2026-W51")
    holdings = [SimpleNamespace(ticker=t, status="scored", weight=10.0) for t in now.held]
    return f.build_facts(
        SimpleNamespace(holdings=holdings, holdings_count=len(holdings)),
        week=f.covered_week(_SATURDAY), today=_SATURDAY.date(), entered_tickers=now.held,
        moves=[], reasons={}, snapshot=now, baseline=baseline)


def _shown(facts, picks):
    """The Snapshot part of the summary, when the model picks the sentences `picks`."""
    body = digest._assemble(facts, s.build_catalogue(facts), {f.FIELD_INSIGHT: list(picks)},
                            _SATURDAY)
    return next(x for x in body.sections if x.key == SECTION_SNAPSHOTS)


def _own_choice(facts):
    """The text code picks by itself, for a week when the model's answer cannot be used."""
    return _shown(facts, s.default_pick(s.build_catalogue(facts))).text


def _offered(facts, *kinds):
    """The sentences of these kinds that the model may pick, as it reads them."""
    return [x for x in s.build_catalogue(facts) if x.kind in kinds]


def _ids(facts, *kinds):
    return [x.id for x in _offered(facts, *kinds)]


def _every_pick(facts):
    """Every answer the model can give: up to `MAX_PICKS` sentences, in any order."""
    ids = [x.id for x in s.build_catalogue(facts)]
    return [p for n in range(s.MAX_PICKS + 1) for p in itertools.permutations(ids, n)]


def _point(facts, key="profitability"):
    return next(c for c in facts.changes if c.key == key)


def _intel_cleared():
    """The owner's week: every rating as before, Intel's 22% gone. Profitability rose by itself."""
    return _facts(
        _read({"NVDA": 40.0, "AAPL": 38.0, "INTC": 22.0},
              profitability={"NVDA": 4, "AAPL": 3, "INTC": 1}),
        _read({"NVDA": 51.3, "AAPL": 48.7}, profitability={"NVDA": 4, "AAPL": 3}))


def test_a_cleared_amount_is_the_reason_whatever_the_model_picks():
    facts = _intel_cleared()
    assert (_point(facts).state, _point(facts).then_level, _point(facts).now_level) == (TREND_UP, 3, 4)
    assert [x.text for x in _offered(facts, s.KIND_DRIVER, s.KIND_MEANING)] == [_INTEL_CLEARED]
    about_the_move = set(_ids(facts, s.KIND_CHANGE, s.KIND_DRIVER))
    for picks in _every_pick(facts):
        card = _shown(facts, picks)
        assert _ABOUT_THE_COMPANIES not in card.text, picks
        assert (_INTEL_CLEARED in card.text) is bool(about_the_move & set(picks)), picks
        assert card.ai_label == (f.AI_LABEL if card.text else None)      # never over nothing
        assert [(r.label, r.trend) for r in card.rows][0] == ("Profitability", TREND_UP)
        assert len(card.rows) == 5
    assert _own_choice(facts) == _INTEL_CLEARED


@pytest.mark.parametrize("then, now, kind, reason", [
    pytest.param(
        _read({"NVDA": 100.0}), _read({"NVDA": 50.0, "MSFT": 50.0}, profitability={"MSFT": 5}),
        f.DRIVER_ADDED,
        "MSFT, which had no amount in the last summary, is rated High on Profitability.",
        id="an amount typed in"),
    pytest.param(
        _read({"NVDA": 50.0, "AAPL": 50.0}, profitability={"AAPL": 0}),
        _read({"NVDA": 50.0, "AAPL": 50.0}, profitability={"AAPL": 5}),
        f.DRIVER_NOW_COUNTS, "AAPL now counts on Profitability, rated High.",
        id="a first rating"),
    pytest.param(
        _read({"NVDA": 50.0, "AAPL": 50.0}, profitability={"AAPL": 1}),
        _read({"NVDA": 50.0, "AAPL": 50.0}, profitability={"AAPL": 0}),
        f.DRIVER_NO_LONGER_COUNTS,
        "AAPL no longer counts on Profitability; it was rated Low.", id="a rating gone"),
    pytest.param(
        _read({"NVDA": 30.0, "AAPL": 70.0}, profitability={"NVDA": 5, "AAPL": 2}),
        _read({"NVDA": 70.0, "AAPL": 30.0}, profitability={"NVDA": 5, "AAPL": 2}),
        f.DRIVER_WEIGHT,
        "NVDA now makes up a larger share of the largest holdings' value; it is rated High on "
        "Profitability.", id="amounts changed"),
])
def test_a_change_of_the_portfolio_is_never_told_as_one_of_the_companies(then, now, kind, reason):
    facts = _facts(then, now)
    assert _point(facts).state == TREND_UP and _point(facts).drivers[0].kind == kind
    offered = [x.text for x in _offered(facts, s.KIND_DRIVER, s.KIND_MEANING)]
    assert offered[0] == reason and not any(_ABOUT_THE_COMPANIES in text for text in offered)
    assert _shown(facts, _ids(facts, s.KIND_CHANGE)).text == reason
    assert not any(_ABOUT_THE_COMPANIES in _shown(facts, p).text for p in _every_pick(facts))


def test_a_company_whose_rating_moved_is_named_and_then_what_the_move_means():
    before = {"NVDA": 60.0, "AAPL": 40.0}
    facts = _facts(_read(before), _read(before, profitability={"NVDA": 5}))
    company = "NVDA's Profitability rating moved from Moderate to High."
    (change,), (driver,), (meaning,) = (
        _ids(facts, s.KIND_CHANGE), _ids(facts, s.KIND_DRIVER), _ids(facts, s.KIND_MEANING))
    for picks in ([change], [meaning], [meaning, change], [change, driver], [meaning, driver, change]):
        assert _shown(facts, picks).text == f"{company} {_MARGINS}", picks
    assert _shown(facts, [driver]).text == company


@pytest.mark.parametrize("weight_now, companies_did_it", [(50.0, True), (45.0, False)])
def test_the_companies_must_have_done_at_least_half_of_the_move(weight_now, companies_did_it):
    """AAPL goes from 3 to 4 and MSFT, rated 4 both times, grows from 5% to about half: the point
    moves by 0.95, of which AAPL's own rating did 0.50 or 0.45."""
    facts = _facts(
        _read({"AAPL": 95.0, "MSFT": 5.0}, profitability={"AAPL": 3, "MSFT": 4}),
        _read({"AAPL": weight_now, "MSFT": 100.0 - weight_now},
              profitability={"AAPL": 4, "MSFT": 4}))
    (driver,) = _point(facts).drivers
    assert (driver.kind, driver.ticker) == (
        (f.DRIVER_RATING, "AAPL") if companies_did_it else (f.DRIVER_WEIGHT, "MSFT"))
    shown = _shown(facts, _ids(facts, s.KIND_CHANGE)).text
    if companies_did_it:
        assert shown == f"AAPL's Profitability rating moved from Moderate to Solid. {_MARGINS}"
    else:
        assert "MSFT" in shown and "AAPL" not in shown and _MARGINS not in shown


def test_an_amount_cut_to_almost_nothing_does_not_hide_behind_a_small_rating_change():
    """Intel cut from 22% to 2% did most of this move. Until 2026-12-31 the summary named Johnson
    & Johnson, whose rating moved a little: a true reason, not the main one."""
    facts = _facts(
        _read({"NVDA": 40.0, "AAPL": 33.0, "JNJ": 5.0, "INTC": 22.0},
              profitability={"NVDA": 4, "INTC": 1}),
        _read({"NVDA": 50.0, "AAPL": 42.0, "JNJ": 6.0, "INTC": 2.0},
              profitability={"NVDA": 4, "JNJ": 4, "INTC": 1}))
    assert [d.ticker for d in _point(facts).drivers] == ["INTC"]
    for picks in _every_pick(facts):
        text = _shown(facts, picks).text
        assert _ABOUT_THE_COMPANIES not in text and "JNJ's Profitability rating" not in text


def test_a_weak_holding_that_grew_is_the_reason_and_not_a_small_downgrade_beside_it():
    facts = _facts(
        _read({"NVDA": 50.0, "AAPL": 42.0, "JNJ": 6.0, "INTC": 2.0},
              profitability={"NVDA": 4, "JNJ": 3, "INTC": 1}),
        _read({"NVDA": 30.0, "AAPL": 26.0, "JNJ": 4.0, "INTC": 40.0},
              profitability={"NVDA": 4, "JNJ": 2, "INTC": 1}))
    assert [(d.ticker, d.larger) for d in _point(facts).drivers] == [("INTC", True)]


def test_a_new_amount_is_the_reason_although_it_shrinks_every_other_share():
    """NVDA was added with half of the value: Intel's share went from 40% to 20% only for that."""
    facts = _facts(
        _read({"AAPL": 60.0, "INTC": 40.0}, profitability={"AAPL": 5, "INTC": 1}),
        _read({"AAPL": 30.0, "INTC": 20.0, "NVDA": 50.0},
              profitability={"AAPL": 5, "INTC": 1, "NVDA": 4}))
    assert [(d.kind, d.ticker) for d in _point(facts).drivers] == [(f.DRIVER_ADDED, "NVDA")]


def test_the_largest_single_effect_leads_even_when_the_amounts_together_did_more():
    """AAPL's own rating did 0.35 of the 0.8; two amounts that grew did 0.21 each."""
    facts = _facts(
        _read({"AAPL": 50.0, "MSFT": 5.0, "KO": 5.0, "INTC": 40.0},
              profitability={"AAPL": 3, "MSFT": 4, "KO": 4, "INTC": 1}),
        _read({"AAPL": 35.0, "MSFT": 17.5, "KO": 17.5, "INTC": 30.0},
              profitability={"AAPL": 4, "MSFT": 4, "KO": 4, "INTC": 1}))
    assert [(d.kind, d.ticker) for d in _point(facts).drivers] == [(f.DRIVER_RATING, "AAPL")]


def test_companies_that_did_half_of_the_move_together_are_named_before_one_larger_amount():
    """Three ratings did 0.2 each, Intel's smaller share 0.3."""
    facts = _facts(
        _read({"AAPL": 15.0, "MSFT": 15.0, "KO": 15.0, "NVDA": 35.0, "INTC": 20.0},
              profitability={"AAPL": 3, "MSFT": 3, "KO": 3, "NVDA": 3, "INTC": 1}),
        _read({"AAPL": 20.0, "MSFT": 20.0, "KO": 20.0, "NVDA": 38.0, "INTC": 2.0},
              profitability={"AAPL": 4, "MSFT": 4, "KO": 4, "NVDA": 3, "INTC": 1}))
    point = _point(facts)
    assert point.by_companies and {d.kind for d in point.drivers} == {f.DRIVER_RATING}


def test_shares_that_only_drift_are_never_the_reason_beside_a_rating_that_moved():
    facts = _facts(
        _read({"NVDA": 50.0, "INTC": 20.3, "AAPL": 29.7},
              profitability={"NVDA": 4, "INTC": 1, "AAPL": 4}),
        _read({"NVDA": 50.0, "INTC": 20.0, "AAPL": 30.0},
              profitability={"NVDA": 5, "INTC": 1, "AAPL": 4}))
    assert [(d.kind, d.ticker) for d in _point(facts).drivers] == [(f.DRIVER_RATING, "NVDA")]


def test_whatever_is_picked_a_meaning_has_its_company_and_the_card_stays_short():
    """Three points moved by three companies, one by a cleared amount."""
    weights = {"NVDA": 40.0, "AAPL": 40.0, "INTC": 20.0}
    facts = _facts(
        _read(weights, health={"NVDA": 4, "AAPL": 4, "INTC": 1}),
        _read({"NVDA": 50.0, "AAPL": 50.0}, profitability={"NVDA": 5}, growth={"AAPL": 5},
              price={"NVDA": 1}, health={"NVDA": 4, "AAPL": 4}))
    assert [c.state for c in facts.changes][:4] == [TREND_UP, TREND_UP, TREND_DOWN, TREND_UP]
    texts = [x.text for x in s.build_catalogue(facts)]
    changes = _ids(facts, s.KIND_CHANGE)
    for picks in _every_pick(facts):
        text = _shown(facts, picks).text
        assert sum(t in text for t in texts) <= s.MAX_PICKS, picks
        for (axis, _), meaning in s.MEANINGS.items():
            if meaning in text:
                company = f"'s {f.SNAPSHOT_LABELS[axis]} rating moved from "
                assert 0 < text.find(company) < text.find(meaning), picks
    # Three moves: three companies, and no room for what each of them means.
    assert _shown(facts, changes[:3]).text == (
        "NVDA's Profitability rating moved from Moderate to High. "
        "AAPL's Growth rating moved from Moderate to High. "
        "NVDA's Price rating moved from Moderate to Low.")
    assert _shown(facts, changes[:2]).text == (
        "NVDA's Profitability rating moved from Moderate to High. "
        f"{_MARGINS} AAPL's Growth rating moved from Moderate to High.")


def test_one_cause_behind_two_points_is_said_once():
    low = {"NVDA": 4, "AAPL": 3, "INTC": 1}
    then = _read({"NVDA": 40.0, "AAPL": 38.0, "INTC": 22.0}, profitability=low, growth=low)
    now = {"NVDA": 51.3, "AAPL": 48.7}
    facts = _facts(then, _read(now, profitability=low, growth=low))
    assert _shown(facts, _ids(facts, s.KIND_CHANGE)).text == _INTEL_CLEARED
    # The second point has a cause of its own to tell.
    facts = _facts(then, _read(now, profitability=low, growth={"NVDA": 5, "AAPL": 3}))
    assert _shown(facts, _ids(facts, s.KIND_CHANGE)).text == (
        f"{_INTEL_CLEARED} NVDA's Growth rating moved from Solid to High.")


def test_a_move_with_no_reason_to_name_is_left_to_its_row():
    facts = _intel_cleared()
    others = facts.changes[1:]
    # No driver found, and one the advice scan refuses (a ticker this portfolio never held).
    for drivers in ((), (f.Driver(f.DRIVER_RATING, "ZZZZ", 3, 4),)):
        bare = dataclasses.replace(
            facts, changes=(f.AxisChange("profitability", TREND_UP, 4, 3, drivers), *others))
        for picks in (_ids(bare, s.KIND_CHANGE), _ids(bare, s.KIND_MEANING)):
            card = _shown(bare, picks)
            assert (card.text, card.ai_label, len(card.rows)) == ("", None, 5)


def _saved(text):
    """A summary saved before the fix, as every read path serves it (`_with_current_copy`). Its
    one row: Profitability, Moderate → Solid."""
    section = DigestSectionResponse(
        key=SECTION_SNAPSHOTS, title="Snapshot ratings", status="ok", text=text,
        ai_label=f.AI_LABEL,
        rows=[DigestRowResponse(label="Profitability", value="Moderate → Solid", detail="Up",
                                trend=TREND_UP)])
    body = DigestBodyResponse(
        headline="", holdings_count=2, generated_at="2026-12-26T15:00:00+00:00",
        disclaimer=PORTFOLIO_DIGEST_DISCLAIMER, sections=[section])
    served = digest._with_current_copy(body)
    assert digest._with_current_copy(served) is served            # nothing left to change
    assert served.sections[0].rows == section.rows
    return served.sections[0].text, served.sections[0].ai_label


@pytest.mark.parametrize("axis, trend", list(s.MEANINGS))
def test_a_saved_summary_keeps_a_meaning_only_beside_its_company(axis, trend):
    meaning, label = s.MEANINGS[(axis, trend)], f.SNAPSHOT_LABELS[axis]
    other = "Growth" if label != "Growth" else "Price"
    company = f"NVDA's {label} rating moved from Moderate to Solid."
    stranger = f"NVDA's {other} rating moved from Moderate to Solid."
    assert _saved(meaning) == ("", None)
    assert _saved(f"{company} {meaning}") == (f"{company} {meaning}", f.AI_LABEL)
    assert _saved(f"{meaning} {company}") == (f"{meaning} {company}", f.AI_LABEL)
    assert _saved(f"{stranger} {meaning}") == (stranger, f.AI_LABEL)


def test_a_saved_summary_no_longer_says_a_cleared_holding_left():
    was = "INTC, no longer in the portfolio, was rated Low on Profitability."
    moved = "The Profitability rating moved up from Moderate to Solid."
    for text in (was, f"{moved} {was}", f"{was} {_MARGINS}", f"{moved} {was} {_MARGINS}"):
        assert _saved(text) == (_INTEL_CLEARED, f.AI_LABEL)
    assert _saved("MSFT, added since the last summary, is rated High on Growth.") == (
        "MSFT, which had no amount in the last summary, is rated High on Growth.", f.AI_LABEL)


@pytest.mark.parametrize("line", [
    s.FIRST_SUMMARY_TEXT, s.NO_POINTS_TEXT, s.NOTHING_CHANGED_TEXT, s.UNKNOWN_TEXT,
    s.NO_BASELINE_TEXT, "The Growth and Price ratings stayed at the same level.",
    "No holding is rated on Growth now; it was Soft in the last summary.",
    "AAPL now counts on Growth, rated Solid.",
    # A move that has no row of its own is still told in words.
    "The Growth rating moved up from Moderate to Solid.",
])
def test_the_other_lines_of_a_saved_summary_stay_as_they_were(line):
    assert _saved(line) == (line, f.AI_LABEL)


def test_the_lines_of_a_week_without_a_move_are_the_same_as_before():
    same = _read({"NVDA": 60.0, "AAPL": 40.0})
    assert _own_choice(_facts(None, same)) == s.FIRST_SUMMARY_TEXT
    assert _own_choice(_facts(same, same)) == s.NOTHING_CHANGED_TEXT
    gone = _facts(same, _read({"NVDA": 60.0, "AAPL": 40.0}, profitability={"NVDA": 0, "AAPL": 0}))
    not_rated = "No holding is rated on Profitability now; it was Moderate in the last summary."
    assert _shown(gone, _ids(gone, s.KIND_CHANGE)).text == _own_choice(gone) == not_rated


def test_codes_own_choice_is_a_move_it_can_explain():
    """Profitability is no longer rated at all; Growth rose because Intel's amount was cleared."""
    facts = _facts(
        _read({"NVDA": 78.0, "INTC": 22.0}, growth={"NVDA": 4, "INTC": 1}),
        _read({"NVDA": 100.0}, profitability={"NVDA": 0}, growth={"NVDA": 4}))
    assert [c.state for c in facts.changes][:2] == [f.STATE_NOT_RATED, TREND_UP]
    assert _own_choice(facts) == (
        "INTC no longer has an amount in this portfolio; it was rated Low on Growth.")


# ── T3: the alert cards say how far back they look, and who traded ───────────────────────


def _day(days_ago):
    return (datetime.now() - timedelta(days=days_ago)).strftime("%Y-%m-%d")


def _form4(days_ago=2, **over):
    return {
        "transactionDate": _day(days_ago), "transactionType": "S-Sale",
        "securityName": "Common Stock", "securitiesTransacted": 10_000, "price": 100.0,
        "reportingName": "Teter Timothy S.",
        "typeOfOwner": "officer: EVP, General Counsel and Sec", **over}


def _insider_cards(*rows, **by_ticker):
    """The cards for NVDA's `rows`, or for the rows of the tickers named, newest line first. The
    feed hands out no more lines than it is asked for, and is asked once per ticker."""
    feeds = by_ticker or {"NVDA": rows}
    asked = []

    async def feed(ticker, limit=100):
        asked.append(ticker)
        return list(feeds[ticker])[:limit]

    ts._insider_cache.clear()
    svc = TrackingService()
    svc.fmp = SimpleNamespace(get_insider_trading=feed)
    try:
        cards = asyncio.run(svc._get_insider_transaction_alerts(list(feeds)))
    finally:
        ts._insider_cache.clear()
    assert sorted(asked) == sorted(feeds)
    return cards


def _analyst_cards(monkeypatch, *days_ago):
    monkeypatch.setattr(ts, "analyst_section_available", lambda: True)    # switched off today
    svc = TrackingService()
    svc.fmp = SimpleNamespace(get_grades=AsyncMock(return_value=[
        {"publishedDate": _day(n), "gradingCompany": f"Firm {i}", "action": "upgrade",
         "previousGrade": "Neutral", "newGrade": "Buy"} for i, n in enumerate(days_ago)]))
    svc.price = SimpleNamespace(get_quote=AsyncMock(return_value={}))
    return asyncio.run(svc._get_analyst_rating_alerts(["CRM"]))


class _Table:
    """A PostgREST read: `eq` and `in_` filter, `range` pages, the rest (a write too) does nothing."""

    def __init__(self, rows):
        self.rows, self.window = list(rows), None

    def select(self, *_, **__):
        return self

    order = gte = or_ = upsert = select

    def eq(self, column, value):
        return self.in_(column, [value])

    def in_(self, column, values):
        wanted = {str(v) for v in values}
        self.rows = [r for r in self.rows if str(r.get(column)) in wanted]
        return self

    def limit(self, n):
        return self.range(0, n - 1)

    def range(self, start, end):
        self.window = (start, end + 1)
        return self

    def execute(self):
        return SimpleNamespace(data=self.rows[slice(*self.window)] if self.window else self.rows)


class _DB:
    def __init__(self, **tables):
        self.tables = tables

    def table(self, name):
        return _Table(self.tables.get(name, []))


def _whale_row(ticker, action, amount, amount_range, whale):
    now = datetime.now(timezone.utc)
    return {
        "id": f"{whale}-{ticker}-{action}", "ticker": ticker, "company_name": ticker,
        "action": action, "amount": amount, "amount_range": amount_range,
        "date": _day(2), "disclosure_date": _day(2) if amount_range else None,
        "created_at": now.isoformat(), "whale_id": whale, "trade_group_id": f"g-{whale}",
        "whales": {"name": whale, "avatar_url": None, "firm_name": None},
        "whale_trade_groups": None}


def _whale_cards(monkeypatch):
    monkeypatch.setattr(ts, "get_supabase", lambda: _DB(whale_trades=[
        _whale_row("CRM", "BOUGHT", 2_000_000_000.0, None, "Citadel"),
        _whale_row("NVDA", "BOUGHT", 8_000.5, "$1,001 - $15,000", "Orla Brightwater"),
        _whale_row("TSLA", "SOLD", 8_000.5, "$1,001 - $15,000", "Orla Brightwater")]))
    return asyncio.run(TrackingService()._get_whale_trade_alerts(["CRM", "NVDA", "TSLA"]))


_LARGEST_ONLY = " (largest trade per company)"


def _days_said(card, after=""):
    """The number in the card's own words, which end in `after`."""
    words = r"in the last (\d+) days" + re.escape(after)
    return int(re.fullmatch(words, card.time_window_label).group(1))


def test_the_insider_card_looks_back_exactly_as_far_as_it_says():
    (card,) = _insider_cards(_form4())
    days = _days_said(card, _LARGEST_ONLY)
    assert _insider_cards(_form4(days - 1)) and not _insider_cards(_form4(days + 1))
    assert card.description == (
        f"NVDA in the last {days} days (largest trade per company) — totaling $1.0M.")


def test_the_insider_card_says_that_one_trade_per_company_is_counted():
    """Coinbase: four sales by three people, $4.1M in all. The figure is the largest one, one
    person's whole day ($2.0M), and the words say so."""
    coin = [_form4(2, reportingName="Doe Jane", securitiesTransacted=6_000),
            _form4(3, securitiesTransacted=12_000), _form4(3, securitiesTransacted=8_000),
            _form4(9), _form4(9, reportingName="Roe Ann", securitiesTransacted=5_000)]
    (card,) = _insider_cards(COIN=coin, NVDA=[_form4(4, securitiesTransacted=7_000)])
    assert [(i.ticker, i.insider_name, i.raw_amount) for i in card.insider_transaction_items] == [
        ("COIN", "Timothy S. Teter", 2_000_000.0), ("NVDA", "Timothy S. Teter", 700_000.0)]
    assert card.total_amount == "$2.7M"
    assert card.time_window_label.endswith(_LARGEST_ONLY)
    assert card.description == f"COIN, NVDA {card.time_window_label} — totaling $2.7M."


def test_a_purchase_and_a_sale_of_one_company_are_one_trade_on_one_card():
    """The larger of the two, whichever way it went: never both cards for one company."""
    bought = dict(transactionType="P-Purchase", reportingName="Doe Jane")
    (card,) = _insider_cards(_form4(2), _form4(3, securitiesTransacted=20_000, **bought))
    assert (card.title, card.total_amount) == ("Insider Bought", "$2.0M")
    (card,) = _insider_cards(_form4(2), _form4(3, securitiesTransacted=2_000, **bought))
    assert (card.title, card.total_amount) == ("Insider Sold", "$1.0M")


def test_a_busy_company_is_read_past_its_first_thirty_lines():
    """CoreWeave's insiders filed 131 lines in two weeks: the thirty newest reached back one day."""
    small = [_form4(1, securitiesTransacted=10, reportingName=f"Seller N{i}") for i in range(131)]
    large = _form4(6, securitiesTransacted=90_000)
    for place in (0, 29, 30, 99):
        (card,) = _insider_cards(*small[:place], large, *small[place:])
        assert card.total_amount == "$9.0M"


def test_the_app_puts_the_same_words_around_the_window():
    """The app writes the card's sentence itself, from `time_window_label` and the rows."""
    swift = Path(__file__).resolve().parents[2] / "frontend/ios/ios/Models/TrackingModels.swift"
    template = re.search(r'case \.insiderTransaction\(let data\):\s+return "(.+ totaling .+)"\n',
                         swift.read_text(encoding="utf-8")).group(1)
    (card,) = _insider_cards(_form4())
    for said, by in ((r"\(AppAlert.joinTickers(data.tickers))", "NVDA"),
                     (r"\(data.timeWindowLabel)", card.time_window_label),
                     (r"\(data.totalAmount)", card.total_amount)):
        assert template.count(said) == 1
        template = template.replace(said, by)
    assert template == card.description


def test_the_analyst_card_looks_back_exactly_as_far_as_it_says(monkeypatch):
    (card,) = _analyst_cards(monkeypatch, 2, 3)
    days = _days_said(card)
    assert card.description == f"2 rating changes on CRM in the last {days} days."
    assert _analyst_cards(monkeypatch, days - 1) and not _analyst_cards(monkeypatch, days + 1)


def test_the_whale_card_speaks_of_the_filings_never_of_a_span_of_days(monkeypatch):
    bought, sold = _whale_cards(monkeypatch)
    assert {c.time_window_label for c in (bought, sold)} == {"in recent filings"}
    assert bought.description.startswith("CRM, NVDA in recent filings — totaling $2.00B")
    assert sold.description == "TSLA in recent filings — totaling $1K – $15K."


def test_no_card_says_this_week(monkeypatch):
    cards = [*_insider_cards(_form4()), *_insider_cards(_form4(transactionType="P-Purchase")),
             *_analyst_cards(monkeypatch, 2), *_whale_cards(monkeypatch)]
    assert [c.title for c in cards] == [
        "Insider Sold", "Insider Bought", "Analyst Ratings", "Whales Bought", "Whales Sold"]
    assert not any("week" in c.model_dump_json().lower() for c in cards)


def test_a_plan_without_congress_reads_the_same_window(monkeypatch):
    bought, sold = _whale_cards(monkeypatch)
    unlabelled = bought.model_copy(update={"time_window_label": None})
    for card in (bought, unlabelled):
        feed = TrackingFeedResponse(alerts=[card, sold])
        (kept,) = gate_congress_trades(feed, "free").alerts
        assert kept.description == "CRM in recent filings — totaling $2.00B."


@pytest.mark.parametrize("filed, shown", [
    ("Teter Timothy S.", "Timothy S. Teter"), ("TAN HOCK E", "Hock E. Tan"),
    ("BlackRock Portfolio Management LLC", "BlackRock Portfolio Management LLC"),
    ("MAGNETAR FINANCIAL LLC", "Magnetar Financial LLC"),
    ("", "Insider"), ("   ", "Insider"), (None, "Insider"), (7, "Insider"),
    (float("nan"), "Insider"), (["Teter"], "Insider"),
])
def test_the_insiders_name_reads_as_on_the_holders_tab(filed, shown):
    (card,) = _insider_cards(_form4(reportingName=filed))
    assert card.insider_transaction_items[0].insider_name == shown


@pytest.mark.parametrize("filed, shown", [
    # A surname of several words, filed first: the little word in front belongs to it.
    ("St John Frank A", "Frank A. St John"), ("ST. JOHN FRANK A", "Frank A. St John"),
    ("Di Sibio Carmine", "Carmine Di Sibio"), ("de Cardenas Alberto", "Alberto De Cardenas"),
    ("DE BOCK ALEXANDER", "Alexander De Bock"), ("DE GEUS AART", "Aart De Geus"),
    ("de Masi Niccolo", "Niccolo De Masi"), ("DE QUEVEDO HECTOR GARCIA", "Hector Garcia De Quevedo"),
    ("van Kralingen Bridget A", "Bridget A. Van Kralingen"), ("van Issum Gregor", "Gregor Van Issum"),
    ("Van Saun Bruce", "Bruce Van Saun"), ("VAN DER BERG ALICE", "Alice Van Der Berg"),
    ("VAN DEN BERG JAN WILLEM", "Jan Willem Van Den Berg"), ("VANDER MEER ANNA L", "Anna L. Vander Meer"),
    ("DEL NERO JONATHAN M.", "Jonathan M. Del Nero"), ("DELLA VALLE DIEGO", "Diego Della Valle"),
    ("VON ARX DOLPH W", "Dolph W. Von Arx"), ("EL MANSY YOUSSEF A", "Youssef A. El Mansy"),
    ("DU PONT PIERRE S", "Pierre S. Du Pont"), ("DA SILVA ANA", "Ana Da Silva"),
    ("DOS SANTOS JOSE JR", "Jose Dos Santos Jr."), ("DER KINDEREN PIET", "Piet Der Kinderen"),
    ("DEN HARTOG CAREL", "Carel Den Hartog"), ("MAC GREGOR IAN", "Ian Mac Gregor"),
    ("O' Doherty Philip", "Philip O' Doherty"), ("D' AMICO JOHN", "John D' Amico"),
    # "la", "las" and "los" only after another of them.
    ("de la Parra Zavala Alberto", "Zavala Alberto De La Parra"),
    ("de los Heros Ugarte Jose", "Ugarte Jose De Los Heros"),
    ("DE LAS CASAS MARIA", "Maria De Las Casas"), ("LA THANH KIM", "Thanh Kim La"),
    # Right before, and still: "Le" is a whole surname, and so is a little word when no first
    # name would be left behind it. One filed at the END comes back in front of its surname.
    ("LE DUY LOAN T", "Duy Loan T. Le"), ("DU JAMES", "James Du"), ("DU JAMES X", "James X. Du"),
    ("MAC JOHN A JR", "John A. Mac Jr."), ("Van Saun, Bruce", "Bruce Van Saun"),
    ("DOKKUM JAN VAN", "Jan Van Dokkum"), ("HEUVELEN JOHN VAN", "John Van Heuvelen"),
    ("Bulho Matheus De A G Viera", "Matheus De A. G. Viera Bulho"),
    ("TOPETE XAVIER GARCIA DE QUEVEDO", "Xavier Garcia De Quevedo Topete"),
    ("Dor Nir", "Nir Dor"), ("Das Ranju", "Ranju Das"), ("Low Check Kian", "Check Kian Low"),
    ("VANDERBILT ANNA", "Anna Vanderbilt"), ("STEADMAN DAVID RA", "David Ra Steadman"),
])
def test_a_surname_of_several_words_stays_in_one_piece(filed, shown):
    assert _display_name(filed) == shown
    assert _display_name(f"  {filed.replace(' ', '   ')} ") == shown


@pytest.mark.parametrize("filed, shown", [
    ("BOEING CO", "Boeing Co"), ("FORD MOTOR CO", "Ford Motor Co"), ("VOLKSWAGEN AG", "Volkswagen AG"),
    ("Volkswagen AG", "Volkswagen AG"), ("ELI LILLY & Co", "ELI LILLY & Co"),
    ("Ayar Third Investment Co", "Ayar Third Investment Co"),
    ("UNITED PARCEL SERVICE GENERAL SERVICES CO.", "United Parcel Service General Services Co."),
    ("GRUPO MEXICO SA DE CV /FI", "Grupo Mexico SA De CV"), ("GRUPO MEXICO SA DE CV", "Grupo Mexico SA De CV"),
    ("CANADA PENSION PLAN INVESTMENT BOARD", "Canada Pension Plan Investment Board"),
    ("BANCO SANTANDER SA", "Banco Santander SA"), ("ALLIANZ SE", "Allianz SE"),
    ("KONINKLIJKE PHILIPS NV", "Koninklijke Philips NV"), ("MERCK KGAA", "Merck KGAA"),
    # The words the list knew already.
    ("Grupo Mexico, S.A.B. de C.V.", "Grupo Mexico, S.A.B. de C.V."),
    ("FiveT Capital Holding AG", "FiveT Capital Holding AG"), ("SK ecoplant Co., Ltd.", "SK ecoplant Co., Ltd."),
    # Only the LAST word is a legal form: a surname comes first.
    ("CO JOHN", "John Co"), ("Co, John", "John Co"), ("SA RICARDO M", "Ricardo M. Sa"),
    ("SE YOUNG HO", "Young Ho Se"), ("BOARD ANN", "Ann Board"), ("COE JOHN", "John Coe"),
])
def test_a_company_keeps_the_order_it_was_filed_in(filed, shown):
    assert _display_name(filed) == shown
    assert _display_name(f"  {filed.replace(' ', '   ')} ") == shown


@pytest.mark.parametrize("filed, shown", [
    ("BALL JAMES R /TX/", "James R. Ball"), ("COWAN DAVID J/CA", "David J. Cowan"),
    ("KEOUGH DONALD R /NY", "Donald R. Keough"), ("MADONNA JON C/", "Jon C. Madonna"),
    ("ST JOHN FRANK A /DE/", "Frank A. St John"), ("GATES WILLIAM H III /WA/", "William H. Gates III"),
    ("AMERICAN TOWER CORP /MA/", "American Tower Corp"), ("TOYOTA MOTOR CORP/", "Toyota Motor Corp"),
    ("ADVENT INTERNATIONAL CORP/MA", "Advent International Corp"), ("BOEING CO /DE/", "Boeing Co"),
    ("BANK OF MONTREAL /CAN/", "Bank Of Montreal"),
    # No tag: a legal form, a word, a tag that is not at the end, a name that is nothing else.
    ("Novo Holdings A/S", "Novo Holdings A/S"), ("Growth Fund II/Asia", "Growth Fund II/Asia"),
    ("AMERICAN TOWER CORP /MA/ TRUST", "American Tower Corp /Ma/ Trust"), ("/TX/", "/tx/"),
])
def test_the_registers_state_tag_is_no_part_of_a_name(filed, shown):
    assert _display_name(filed) == shown


def test_a_ceo_named_on_the_signals_page_reads_the_same():
    """That page reads people only, so it calls the inner helper."""
    for filed, shown in (("ST JOHN FRANK A", "Frank A. St John"), ("COWAN DAVID J/CA", "David J. Cowan")):
        assert normalize_insider_name(filed) == shown


def test_a_name_of_any_length_is_read_at_once():
    for odd in ("DE " * 60_000, "DE LA " * 30_000 + "CRUZ ANA", "/" * 120_000, "CO " * 60_000 + "X",
                "CO" + "&" * 120_000 + "X", "A" + " " * 120_000 + "/TX/", "St John " + "Q " * 60_000):
        started = time.perf_counter()
        assert _display_name(odd).strip()
        assert time.perf_counter() - started < 5.0          # a slow pattern needs minutes


@pytest.mark.parametrize("filed, shown", [
    ("officer: EVP, General Counsel and Sec", "EVP, General Counsel and Sec"),
    ("director, officer: President and CEO", "Director, President and CEO"),
    ("10 percent owner", "10 percent owner"), ("director", "Director"), ("CFO", "CFO"),
    # No role was filed: "Insider", never an officer we made up.
    ("", "Insider"), ("  ", "Insider"), (None, "Insider"), (7, "Insider"), ({"a": 1}, "Insider"),
])
def test_the_insiders_title_drops_fmps_tag_and_is_never_invented(filed, shown):
    (card,) = _insider_cards(_form4(typeOfOwner=filed))
    assert card.insider_transaction_items[0].insider_title == shown


def test_one_person_spelled_two_ways_on_one_day_is_one_sale():
    """Two $60K lines are one $120K decision; apart, each falls under the $100K the card asks for."""
    half = dict(securitiesTransacted=600, price=100.0)
    (card,) = _insider_cards(_form4(**half), _form4(reportingName="TETER TIMOTHY S", **half))
    (item,) = card.insider_transaction_items
    assert (item.insider_name, item.raw_amount) == ("Timothy S. Teter", 120_000.0)
    # Two people stay two people.
    assert not _insider_cards(_form4(**half), _form4(reportingName="Doe Jane", **half))


# ── T4: a filing's line says how many names it leaves out ────────────────────────────────


_QUARTER_END = "2026-09-30"
W = "11111111-1111-4111-8111-111111111111"
G = "aaaaaaaa-aaaa-4aaa-8aaa-000000000001"
_BOUGHT_LINE = "Bought $3.5B across 12 positions"
_SOLD_LINE = "Sold $9.1B across 17 positions"


def _row13f(symbol, shares, price):
    return {"symbol": symbol, "shares": shares, "value": shares * price, "sharesType": "SH",
            "putCallShare": ""}


def _filing(new=0, closed=0, grown=0):
    """A real diff of two quarters: `new` positions opened and `closed` ones gone, the largest
    first (N00, N01, … / C00, C01, …), `grown` ones doubled, and one that did not change."""
    kept = [_row13f("KEEP", 1_000, 10)]
    now = kept + [_row13f(f"N{i:02d}", 1_000, 500 - i) for i in range(new)]
    was = kept + [_row13f(f"C{i:02d}", 1_000, 500 - i) for i in range(closed)]
    now += [_row13f(f"G{i:02d}", 2_000, 300 - i) for i in range(grown)]
    was += [_row13f(f"G{i:02d}", 1_000, 300 - i) for i in range(grown)]
    return diff13f.diff_13f_quarters(now, was, _QUARTER_END, sum(r["value"] for r in now), None, None)


@pytest.mark.parametrize("n, names", [
    (1, "{0}00"), (2, "{0}00 and {0}01"), (3, "{0}00, {0}01 and {0}02"),
    (4, "{0}00, {0}01, {0}02 and 1 more"), (16, "{0}00, {0}01, {0}02 and 13 more"),
    (75, "{0}00, {0}01, {0}02 and 72 more"),            # more than the fifty trades stored
])
def test_a_new_filing_counts_the_names_it_does_not_spell_out(n, names):
    assert _filing(closed=n)["insights"][-1] == "Exited: " + names.format("C")
    assert _filing(new=n)["insights"][-1] == "New positions: " + names.format("N")
    both = _filing(new=n, closed=n)["insights"]
    assert both[2:] == ["New positions: " + names.format("N"), "Exited: " + names.format("C")]


def _trade(ticker, kind, amount, **over):
    """One stored row of a 13F."""
    return WhaleTradeResponse(**{**dict(
        id=f"{ticker}-{kind}-{amount}", ticker=ticker, company_name=ticker,
        action="BOUGHT" if kind in ("New", "Increased") else "SOLD", trade_type=kind,
        amount=amount, previous_allocation=1.25, new_allocation=0.5, date=_QUARTER_END), **over})


def _group(trade_count, *insights, **over):
    return {"id": G, "whale_id": W, "date": _QUARTER_END, "trade_count": trade_count,
            "net_action": "SOLD", "net_amount": 5.6e9, "summary": "Mostly selling",
            "insights": list(insights), **over}


def _assembled(group, trades, card=False):
    return WhaleService()._assemble_group_response("g", group, trades, card=card)


def _lines(group, trades):
    """The lines as the card and the filing's own page show them: always the same."""
    card, page = (_assembled(group, list(trades), card=c).insights for c in (True, False))
    assert card == page
    return page


@pytest.mark.parametrize("n", [1, 2, 3, 4, 16])
@pytest.mark.parametrize("grown", [0, 44, 60])            # 50 stored rows are all of it, or a part
def test_a_new_filings_own_lines_are_shown_as_they_were_written(n, grown):
    """Three exits of 66 trades: the line names every one of them, so it must not read as
    "Largest exits: …", which says that there were more."""
    filing = _filing(new=n, closed=n, grown=grown)
    rows = [_trade(t["ticker"], t["trade_type"], t["amount"]) for t in filing["trades"]]
    assert filing["trade_count"] == 2 * n + grown and len(rows) == min(50, 2 * n + grown)
    lines = filing["insights"]
    assert [line.partition(":")[0] for line in lines[-2:]] == ["New positions", "Exited"]
    assert _lines(_group(filing["trade_count"], *lines), rows) == lines


def test_a_line_without_names_or_with_a_name_twice():
    assert names_line("Exited", iter(["V", "MA", "V", "MA"])) == "Exited: V and MA"
    assert names_line("Exited", ["V", "V"]) == "Exited: V"
    assert names_line("Exited", []) == "Exited: "              # the builder never asks for it


def _of_kind(kind, *named, n=0):
    """Rows of one kind, the named ones the largest, then `n` smaller ones."""
    tickers = [*named, *(f"{kind[0]}{i:02d}" for i in range(n))]
    return [_trade(t, kind, 9e8 - i * 1e6) for i, t in enumerate(tickers)]


def _berkshire():
    """Berkshire, first quarter of 2026: 29 trades, all stored, 16 of them exits."""
    return (_of_kind("New", "DAL", "GOOG", "M") + _of_kind("Closed", "V", "MA", "UNH", n=13)
            + _of_kind("Increased", n=4) + _of_kind("Decreased", n=6))


def test_a_filing_stored_before_the_fix_counts_its_exits_from_its_own_rows():
    trades = _berkshire()
    assert len(trades) == 29
    group = _group(29, _BOUGHT_LINE, _SOLD_LINE, "New positions: DAL, GOOG, M", "Exited: V, MA, UNH")
    expected = [_BOUGHT_LINE, _SOLD_LINE, "New positions: DAL, GOOG and M",
                "Exited: V, MA, UNH and 13 more"]
    assert _lines(group, trades) == expected
    assert _lines(group, trades[::-1]) == expected                       # whatever the row order
    assert _lines({**group, "insights": expected}, trades) == expected   # and once is enough
    assert group["insights"][-1] == "Exited: V, MA, UNH"                 # the stored row is not touched


def _point72(rows_closed=7):
    """2,448 trades, of which the fifty largest are stored."""
    return (_of_kind("New", "CLS", "BKNG", "NET", n=4)
            + _of_kind("Closed", "V", "VST", "FLEX", n=4)[:rows_closed]
            + _of_kind("Increased", n=36 + 7 - rows_closed))


def test_a_filing_with_only_its_largest_trades_stored_never_gives_a_number():
    group = _group(2448, _BOUGHT_LINE, "New positions: CLS, BKNG, NET", "Exited: V, VST, FLEX")
    expected = [_BOUGHT_LINE, "Largest new positions: CLS, BKNG, NET", "Largest exits: V, VST, FLEX"]
    assert len(_point72()) == 50
    assert _lines(group, _point72()) == expected
    assert _lines({**group, "insights": expected}, _point72()) == expected
    # Two exits, or none at all, among the fifty: the names are still the largest.
    for rows in (_point72(rows_closed=2), _point72(rows_closed=0), []):
        assert _lines(group, rows)[-1] == "Largest exits: V, VST, FLEX"


def test_fifty_trades_can_be_a_whole_filing_and_one_more_makes_it_a_part():
    trades = _of_kind("Closed", "V", "MA", "UNH", n=47)
    assert _lines(_group(50, "Exited: V, MA, UNH"), trades) == ["Exited: V, MA, UNH and 47 more"]
    assert _lines(_group(51, "Exited: V, MA, UNH"), trades) == ["Largest exits: V, MA, UNH"]
    # More rows than trades: some are copies, so nothing is counted from them.
    assert _lines(_group(49, "Exited: V, MA, UNH"), trades) == ["Largest exits: V, MA, UNH"]


def test_the_largest_are_only_called_that_when_the_rows_agree():
    line = "Exited: V, MA, UNH"
    assert _lines(_group(400, line), _of_kind("Closed", "AAPL", "V", "MA", "UNH")) == [line]
    # Every row is stored and none is an exit: the names stay, the line is never emptied.
    assert _lines(_group(2, line), _of_kind("New", "KO", "PEP")) == ["Largest exits: V, MA, UNH"]
    # Two of equal size stand in the builder's order, by ticker.
    tied = [_trade(t, "Closed", 5e8) for t in ("UNH", "V", "MA", "ZTS")]
    assert _lines(_group(400, "Exited: MA, UNH, V"), tied) == ["Largest exits: MA, UNH, V"]
    assert _lines(_group(4, "Exited: MA, UNH, V"), tied) == ["Exited: MA, UNH, V and 1 more"]


def test_a_ticker_with_two_rows_is_one_name():
    twice = _of_kind("Closed", "V", "MA", "UNH") + [_trade("V", "Closed", 1.0), _trade("KO", "Closed", 2.0)]
    assert _lines(_group(5, "Exited: V, MA, UNH"), twice) == ["Exited: V, MA, UNH and 1 more"]


@pytest.mark.parametrize("line", [
    "Exited: V", "Exited: V, MA", "New positions: V", "New positions: V, MA",   # never cut
    "Exited: V and MA", "Exited: V, MA and UNH", "New positions: V, MA and UNH",      # complete
    "Exited: V, MA, UNH and 2 more", "New positions: A, B, C and 1 more", "Largest exits: V, MA, UNH",
    "Exited: ", "Exited", "Exited early: V, MA, UNH", "", _BOUGHT_LINE,
    "Heavy buying in V, MA, UNH", "Net accumulating with +$1.2B in new buying",
])
def test_every_other_line_of_a_fund_stays_as_it_is(line):
    for count in (20, 400):
        assert _lines(_group(count, line), _of_kind("Closed", "V", "MA", "UNH", n=17)) == [line]


@pytest.mark.parametrize("insights, shown", [
    (None, []), ([], []), ("Exited: V, MA, UNH", []), ({"Exited": "V, MA, UNH"}, []), (7, []),
    ([None, 3, ["Exited: V, MA, UNH"], "Exited: V, MA, UNH"], ["Exited: V, MA, UNH and 13 more"]),
])
def test_unreadable_lines_cost_only_themselves(insights, shown):
    trades = _of_kind("Closed", "V", "MA", "UNH", n=13)
    assert _lines({**_group(16), "insights": insights}, trades) == shown
    politician = [t.model_copy(update={"amount_range": "$1,001 - $15,000"}) for t in trades]
    assert _lines({**_group(16), "insights": insights}, politician) == []


# ── T6: nothing is guessed about what a politician holds ─────────────────────────────────


_RANGE_LINES = ["Bought $135K – $450K (disclosed range)", "Sold $62K – $230K (disclosed range)"]


def _member_trade(ticker="MTZ", kind="Decreased", **over):
    return _trade(ticker, kind, 32_500.5, **{**dict(
        amount_range="$15,001 - $50,000", disclosure_date="2026-11-20", date="2026-11-02"), **over})


def _member_group(trade_count, *insights, **over):
    return _group(trade_count, *(insights or _RANGE_LINES), **{**dict(
        date="2026-11-20", net_action="BOUGHT", net_amount=146_500.0), **over})


def _no_weights(trades):
    return all((t.previous_allocation, t.new_allocation) == (0.0, 0.0) for t in trades)


def _only_the_direction(trades):
    """No trade says that a position was opened or closed: a purchase or a sale, nothing more."""
    return all(t.trade_type == {"BOUGHT": "Increased", "SOLD": "Decreased"}[t.action] for t in trades)


def test_a_politicians_trade_goes_out_without_the_invented_percentages():
    trades = [_member_trade(), _member_trade("NVDA", "New"), _member_trade("KO", "Closed"),
              _member_trade("AAPL", "Increased")]
    guessed = {"previous_allocation", "new_allocation", "trade_type"}
    before = [t.model_dump(exclude=guessed) for t in trades]
    page = _assembled(_member_group(4), trades)
    assert _no_weights(page.trades)
    # The installed apps fill their "New" and "Closed" tabs from the type: both stay empty.
    assert [(t.ticker, t.action, t.trade_type) for t in page.trades] == [
        ("MTZ", "SOLD", "Decreased"), ("NVDA", "BOUGHT", "Increased"), ("KO", "SOLD", "Decreased"),
        ("AAPL", "BOUGHT", "Increased")]
    # Everything the member disclosed is still there.
    assert [t.model_dump(exclude=guessed) for t in page.trades] == before
    assert (page.net_amount_range, page.disclosure_date, page.transaction_date) == (
        "$135K – $450K", "2026-11-20", "2026-11-02")
    # A number on the wire, never null: the installed apps cannot read a trade without one.
    for row in json.loads(page.model_dump_json())["trades"]:
        assert row["previous_allocation"] == row["new_allocation"] == 0.0
        assert isinstance(row["previous_allocation"], float)


@pytest.mark.parametrize("group, trades", [
    # One row without a bucket and without a date stands among a member's others.
    pytest.param(_member_group(2), [_member_trade(), _member_trade("KO", amount_range=None,
                                                                   disclosure_date=None)], id="bare row"),
    pytest.param(_member_group(2, net_amount=0.0), [_member_trade(), _member_trade("KO")], id="balanced"),
    # Known only by its own line, in today's words and in those from before 2026-12-19.
    *(pytest.param(_member_group(1, line), [_trade("KO", "New", 8_000.5)], id=line[:12])
      for line in (_RANGE_LINES[1], "Net buying of $752K – $3.9M (disclosed range)")),
    pytest.param(_member_group(1, "x", disclosure_date="2026-11-20"), [_trade("KO", "New", 1.0)], id="group date"),
    pytest.param(_member_group(1, "x", net_amount_range="$1K – $15K"), [_trade("KO", "New", 1.0)], id="group range"),
])
def test_a_members_filing_is_recognised_by_any_of_its_own_marks(group, trades):
    for card in (True, False):
        shown = _assembled(group, [t.model_copy() for t in trades], card=card).trades
        assert _no_weights(shown) and _only_the_direction(shown)


def test_no_line_says_what_a_politician_opened_or_closed():
    stored = _member_group(5, *_RANGE_LINES, "New positions: NVDA, KO, V", "Exited: MTZ")
    for trades in ([_member_trade(), _member_trade("NVDA", "New")], []):      # rows, or none stored
        page = _assembled(stored, trades)
        assert page.insights == _RANGE_LINES
        assert page.net_amount_range == "$135K – $450K"
    # A filing whose lines were only those two: the app hides an empty box.
    assert _assembled(_member_group(1, "New positions: NVDA"), [_member_trade()]).insights == []


def test_a_new_politician_filing_is_written_without_those_lines():
    def disclosed(symbol, kind, tx):
        return {"symbol": symbol, "type": kind, "amount": "$15,001 - $50,000", "transactionDate": tx,
                "disclosureDate": "2026-11-20", "link": "L1", "owner": "Self", "assetType": "Stock",
                "assetDescription": f"{symbol} Inc"}

    book = build_congress_book(
        [disclosed("NVDA", "Purchase", "2026-11-02"), disclosed("MSFT", "Purchase", "2026-11-02"),
         disclosed("KO", "Sale (Full)", "2026-11-03")], "2026-12-28")
    (group,) = book.trade_groups
    assert {t["trade_type"] for t in group["trades"]} == {"New", "Closed"}        # known here only
    assert group["insights"] == ["Bought $30K – $100K (disclosed range)",
                                 "Sold $15K – $50K (disclosed range)"]
    assert group["net_amount_range"] == "$30K – $100K"


def _stored_row(trade, **over):
    """A response trade as its `whale_trades` row."""
    return {**trade.model_dump(exclude={"asset_type"}), "whale_id": W, "trade_group_id": G,
            "created_at": "2026-11-21T00:00:00+00:00", **over}


def _every_way(monkeypatch, group, trades, source):
    """One filing through each path that serves it: the profile's newest filing (a snapshot), the
    profile's stored filings, the list of filings and the filing's own page; and the trades the
    profile lists on their own."""
    rows = [_stored_row(t) for t in trades]
    whale = {"id": W, "name": "N", "data_source": source,
             "category": "investors" if source == "13f" else "politicians"}
    monkeypatch.setattr(ws, "get_supabase", lambda: _DB(
        whales=[whale], whale_trade_groups=[group], whale_trades=rows))

    def profile(snapshot):
        monkeypatch.setattr(WhaleService, "_get_or_process_latest",
                            AsyncMock(return_value=(snapshot, "")))
        svc = WhaleService()
        built = asyncio.run(svc._build_whale_profile(W, None))
        assert svc._last_build_degraded is False
        return built

    newest = profile({"trade_groups": [{**group, "id": None, "trades": rows}]})
    history = profile(None)
    (card,) = asyncio.run(WhaleService().get_trade_groups(W))
    page = asyncio.run(WhaleService().get_trade_group_detail(W, G))
    groups = [*newest.recent_trade_groups, *history.recent_trade_groups, card, page]
    assert len(groups) == 4 and all(len(g.trades) == len(trades) for g in groups)
    assert rows == [_stored_row(t) for t in trades]          # what is stored is only read
    return groups, [*newest.recent_trades, *history.recent_trades]


def test_every_way_to_a_politicians_filing_leaves_the_guesses_out(monkeypatch):
    trades = [_member_trade(), _member_trade("NVDA", "New"),
              _member_trade("KO", "Closed", amount_range=None, disclosure_date=None)]
    group = _member_group(3, *_RANGE_LINES, "New positions: NVDA", "Exited: KO")
    groups, loose = _every_way(monkeypatch, group, trades, "congressional_senate")
    assert all(_no_weights(g.trades) and g.insights == _RANGE_LINES for g in groups)
    assert len(loose) == 6 and _no_weights(loose)
    assert all(_only_the_direction(rows) for rows in (loose, *(g.trades for g in groups)))


def test_every_way_to_a_funds_filing_keeps_its_weights_and_counts_its_exits(monkeypatch):
    group = _group(29, _SOLD_LINE, "New positions: DAL, GOOG, M", "Exited: V, MA, UNH")
    groups, loose = _every_way(monkeypatch, group, _berkshire(), "13f")
    for g in groups:
        assert g.insights == [_SOLD_LINE, "New positions: DAL, GOOG and M", "Exited: V, MA, UNH and 13 more"]
        assert (g.net_amount_range, g.disclosure_date) == (None, None)
        assert {t.trade_type for t in g.trades} == {"New", "Increased", "Decreased", "Closed"}
        assert {(t.previous_allocation, t.new_allocation) for t in g.trades} == {(1.25, 0.5)}
    assert {(t.previous_allocation, t.new_allocation) for t in loose} == {(1.25, 0.5)}


def test_a_profile_saved_with_the_old_lines_and_percentages_is_built_again(monkeypatch):
    """The saved profile holds the finished lines, so it is told apart by its shape: 2 is the one
    before this fix."""
    def named(name):
        return WhaleProfileResponse(id=W, name=name, title="", description="", behavior_summary=dict(
            action="", primary_focus="", secondary_action="", secondary_focus=""))

    def served(shape):
        for cache in (ws._whale_profile_cache, ws._whale_profile_inflight, ws._whale_profile_generation):
            cache.clear()
        row = {"whale_id": W, "cached_at": datetime.now(timezone.utc).isoformat(),
               "profile_json": {**named("Saved").model_dump(), "_shape": shape}}
        monkeypatch.setattr(ws, "get_supabase", lambda: _DB(whale_profile_cache=[row]))
        return asyncio.run(WhaleService()._get_whale_profile_ungated(W)).name

    async def build(self, whale_id, user_id):
        self._last_build_degraded = False
        return named("Built")

    monkeypatch.setattr(WhaleService, "_build_whale_profile", build)
    try:
        assert served(2) == "Built"
        assert served(ws.WHALE_PROFILE_SHAPE) == "Saved"
    finally:
        for cache in (ws._whale_profile_cache, ws._whale_profile_inflight, ws._whale_profile_generation):
            cache.clear()
