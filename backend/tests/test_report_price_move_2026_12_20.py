"""Recent Price Movement (2026-12-20): which event may own the number on the card, and the
facts the prompt needs to tell a cause from a headline that came afterwards. Pure functions."""

from __future__ import annotations

import json
import math
from datetime import date, timedelta

import pytest

from app.schemas.ticker_report import PriceActionResponse
from app.services.agents import ticker_report_data_collector as C

LAST = date(2026, 12, 18)          # a Friday


def _sessions(n, last=LAST):
    out, d = [], last
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def _flat(n, swing=0.01):
    """±`swing` alternating around 100, so sigma is known."""
    return [100.0 * (1 + (swing if i % 2 else 0.0)) for i in range(n)]


def _earn(day, eps=(0.5, 1.0), **kw):
    return {"date": day.isoformat(), "epsActual": eps[0], "epsEstimated": eps[1], **kw}


def _pa(prices, dates=None, *, rows=None, news=None, **kw):
    dates = _sessions(len(prices)) if dates is None else dates
    pa = C._build_price_action(
        prices, prices[-1], [], news or [], dates, earnings_rows=rows or [],
        today=kw.pop("today", LAST), **kw)
    json.dumps(pa, allow_nan=False)            # the collection cache's own rule
    PriceActionResponse.model_validate({**pa, "narrative": "x"})
    return pa


def _news(day, title, text=""):
    return {"publishedDate": f"{day.isoformat()} 09:00:00", "title": title, "text": text}


# ── price#0 / #4: an event may not shrink or flip the move ──────────────────────────

def _before_open_miss():
    prices = _flat(120) + [75.4, 78.0, 80.0, 82.0]
    dates = _sessions(len(prices))
    return prices, dates, dates[120]


def test_a_before_open_miss_and_rebound_keeps_the_fall_on_the_card():
    prices, dates, day = _before_open_miss()
    pa = _pa(prices, dates, rows=[_earn(day)])
    assert pa["change_pct"] < -15 and pa["direction"] == "down"
    assert pa["window_label"].startswith("Last ") and pa["event"] is None
    assert pa["_earnings"]["reaction_pct"] < -20          # still told to the prompt


def test_the_same_holds_when_sigma_is_unknown():
    """Under 30 closes the tier test cannot run; the opposite-reaction rule still does."""
    prices = [100.0] * 15 + [75.4, 78.0, 80.0, 82.0]
    dates = _sessions(len(prices))
    pa = _pa(prices, dates, rows=[_earn(dates[15])])
    assert pa["change_pct"] < 0 and "Earnings" not in pa["tag"]


def test_a_later_unrelated_session_never_qualifies_an_old_event():
    """RKLB: +18% on the report, −1.4% since, and one big day weeks later."""
    prices = _flat(100) + [118.0, 118.5] + [118.0] * 10 + [104.0, 116.0, 117.0, 117.5]
    dates = _sessions(len(prices))
    pa = _pa(prices, dates, rows=[_earn(dates[100], (1.2, 1.0))])
    assert not (pa["window_label"].startswith("Since") and abs(pa["change_pct"]) < 3)


def test_a_big_day_weeks_after_the_event_is_not_the_events_own():
    """A jumpy stock: the report moved it 4%, a +12% day three weeks later was given back."""
    prices = _flat(120, 0.04) + [117.0, 113.0, 108.0, 101.0]
    dates = _sessions(len(prices))
    pa = _pa(prices, dates, rows=[_earn(dates[106], (1.2, 1.0))])
    assert pa["tier"] == "Notable" and pa["window_label"].startswith("Last ")


@pytest.mark.parametrize("reaction,move,opposite", [
    (-24.6, 8.8, True), (18.0, -5.0, True), (-24.6, -8.8, False),
    (-2.0, 20.0, False), (3.0, -20.0, False),     # a shrug is no answer either way
    (None, 20.0, False), (-24.6, 0.0, False),
])
def test_only_a_clear_reaction_can_point_the_other_way(reaction, move, opposite):
    assert C._opposite_reaction(reaction, move) is opposite


def test_an_event_that_really_owns_the_move_still_anchors():
    prices = _flat(120) + [100.5, 80.0, 79.0, 78.0]
    dates = _sessions(len(prices))
    pa = _pa(prices, dates, rows=[_earn(dates[120])])
    assert pa["window_label"].startswith("Since ") and pa["tag"] == "Earnings Miss"
    assert pa["change_pct"] < -20


def test_a_report_the_shares_barely_answered_does_not_name_the_move():
    """TER: 'Earnings Reaction' beside −29.4% after a +1.4% reaction."""
    prices = _flat(120) + [100.5, 101.0, 95.0, 88.0, 80.0, 72.0]
    dates = _sessions(len(prices))
    pa = _pa(prices, dates, rows=[_earn(dates[120], (1.2, 1.0))])
    assert abs(pa["_earnings"]["reaction_pct"]) <= 3
    assert pa["window_label"].startswith("Since ")
    assert pa["tag"] == pa["tier"] != "Typical"
    assert pa["event"]["tag"] == "Earnings Reaction"


# ── price#2 / #3 / #5: the timing facts ─────────────────────────────────────────────

def _fall_then_headline():
    """ENPH: 33% down by Friday, the headline dated Saturday, up 8% after it."""
    prices = _flat(100) + [96.0, 90.0, 84.0, 78.0, 72.0, 67.0] + [68.0, 69.0, 70.0, 71.5, 72.5]
    dates = _sessions(len(prices))
    friday = dates[105]
    assert friday.weekday() == 4
    return prices, dates, friday + timedelta(days=1)


def test_a_headline_carries_the_move_before_and_since_it():
    prices, dates, saturday = _fall_then_headline()
    pa = _pa(prices, dates, news=[_news(saturday, "Federal probe into battery imports")])
    (h,) = pa["_news_headlines"]
    assert h["move_before_pct"] < -30 and h["move_since_pct"] == pytest.approx(8.21, abs=0.01)


def test_a_same_day_reaction_counts_as_since():
    prices = _flat(120) + [80.0, 79.0]
    dates = _sessions(len(prices))
    pa = _pa(prices, dates, news=[_news(dates[120], "SEC investigation opened")])
    (h,) = pa["_news_headlines"]
    assert h["move_since_pct"] == pytest.approx((79.0 - prices[119]) / prices[119] * 100, abs=0.01)


def test_a_headline_from_before_the_window_gets_no_numbers():
    prices = _flat(110) + [70.0, 69.0, 68.0]
    dates = _sessions(len(prices))
    pa = _pa(prices, dates, news=[_news(dates[85], "Analyst upgrade for the shares")])
    assert pa["_news_headlines"], "the headline is listed"
    for h in pa["_news_headlines"]:
        assert h["move_before_pct"] is None and h["move_since_pct"] is None


def test_the_move_since_the_report_is_measured_from_the_close_before_it():
    prices, dates, day = _before_open_miss()
    e = _pa(prices, dates, rows=[_earn(day)])["_earnings"]
    assert e["move_since_pct"] == pytest.approx((82.0 - 101.0) / 101.0 * 100, abs=0.01)
    on_last = _pa(prices, dates, rows=[_earn(dates[-1])])["_earnings"]
    assert on_last["position"] == C.EARNINGS_ON_LAST_BAR
    assert on_last["move_since_pct"] == pytest.approx(2.5)


def test_a_report_after_the_last_bar_has_no_move_since():
    prices, dates, _ = _before_open_miss()
    late = LAST + timedelta(days=1)
    e = _pa(prices, dates, rows=[_earn(late)], today=late)["_earnings"]
    assert e["position"] == C.EARNINGS_AFTER_LAST_BAR and e["move_since_pct"] is None


@pytest.mark.parametrize("tail,expected", [
    ([100.0, 93.0], -7.0), ([100.0, 100.0], 0.0), ([0.0, 50.0], None),
    ([float("nan"), 50.0], None), ([50.0, float("nan")], None), ([1e-9, 1e300], None),
])
def test_pct_between_is_finite_or_none(tail, expected):
    got = C._pct_between(*tail)
    if expected is None:
        assert got is None or math.isfinite(got)
    else:
        assert got == expected


def test_the_last_session_is_kept_before_the_hourly_swap():
    prices = _flat(120) + [101.0, 94.0]
    assert _pa(prices)["_last_session_pct"] == pytest.approx(-6.93, abs=0.01)
    assert _pa([100.0])["_last_session_pct"] is None


def test_every_contract_key_exists_in_both_shapes():
    keys = {"_last_session_pct", "_news_oldest", "_news_truncated"}
    assert keys <= set(_pa(_flat(60))) and keys <= set(C._build_price_action([], 10.0, []))


# ── price#6: a full feed that does not reach the window ─────────────────────────────

def test_a_full_feed_of_fresh_articles_is_flagged_truncated():
    prices = _flat(60) + [70.0]
    rows = [_news(LAST, f"Story {i}") for i in range(C._NEWS_FEED_LIMIT)]
    pa = _pa(prices, news=rows)
    assert (pa["_news_oldest"], pa["_news_truncated"]) == (LAST.isoformat(), True)
    short = _pa(prices, news=rows[:-1])
    assert short["_news_truncated"] is False           # the feed had nothing more to give
    old = _pa(prices, news=rows[:-1] + [_news(date(2026, 1, 5), "Old")])
    assert (old["_news_oldest"], old["_news_truncated"]) == ("2026-01-05", False)


@pytest.mark.parametrize("news", [
    None, [], [None, 3, "x"], [{"title": "no date"}] * 25, [{"publishedDate": 20261218}] * 25,
])
def test_an_undated_or_malformed_feed_is_never_called_truncated(news):
    pa = _pa(_flat(60) + [70.0], news=news)
    assert (pa["_news_oldest"], pa["_news_truncated"]) == (None, False)


def test_the_report_asks_for_twenty_articles():
    assert C._NEWS_FEED_LIMIT == 20


# ── price#7: a keyword in the body is no headline ───────────────────────────────────

def test_a_body_only_match_reaches_the_prompt_but_never_anchors():
    prices = _flat(120) + [100.5, 80.0, 79.0]
    dates = _sessions(len(prices))
    body = [_news(dates[120], "Micron Reports Earnings On Thursday", "a new share buyback")]
    pa = _pa(prices, dates, news=body)
    assert pa["event"] is None and pa["window_label"].startswith("Last ")
    assert pa["_news_headlines"][0]["title_match"] is False
    title = [_news(dates[120], "Micron Announces A Large Share Buyback")]
    pa = _pa(prices, dates, news=title)
    assert pa["event"]["tag"] == "Buyback" and pa["_news_headlines"][0]["title_match"] is True


def test_a_stub_title_lets_its_body_speak():
    (c,) = C._detect_news_catalysts(
        [_news(LAST, "Press release", "agreed to be acquired")], [1.0, 2.0], LAST,
        LAST - timedelta(days=5), [LAST - timedelta(days=1), LAST])
    assert c["title_match"] is True


# ── price#8: a young listing ────────────────────────────────────────────────────────

@pytest.mark.parametrize("n,label", [
    (1, "Last 1 Day"), (2, "Last 1 Day"), (9, "Last 10 Days"), (29, "Last 30 Days"),
    (200, None),
])
def test_the_label_never_spans_more_than_the_listing(n, label):
    got = _pa([100.0 + i for i in range(n)])["window_label"]
    assert got == label if label else got.startswith("Last ")
