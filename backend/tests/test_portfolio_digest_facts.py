"""Weekly AI portfolio digest — the deterministic FACTS (`portfolio_digest_facts`).

Pure: no network, no Supabase. Covers the covered week (holidays, Good Friday, the Saturday
flip, the ISO year edge), the cache key's hash (never price-derived, cents-exact), the weekly
move math (bars EXACTLY on the anchors, tie-breaking, crypto routing), why each mover moved
(the Updates move card's rules, the week's headlines), the five Snapshot points against the
last summary (owner 2026-12-12: "only keep those two"), and what the facts let reach the model.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.schemas.portfolio_digest import (
    SECTION_EMPTY,
    SECTION_MOVERS,
    SECTION_OK,
    SECTION_UNAVAILABLE,
)
from app.services import portfolio_digest_facts as f
from app.utils.market_hours import ET


def _et(y, m, d, hh=12, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=ET)


# ── covered_week ─────────────────────────────────────────────────────────────────────────


def test_a_saturday_covers_the_week_that_just_ended():
    w = f.covered_week(_et(2026, 12, 12, 10))
    assert (w.monday, w.friday) == (date(2026, 12, 7), date(2026, 12, 11))
    assert w.last_session == date(2026, 12, 11)
    assert w.prev_session == date(2026, 12, 4)
    assert w.label == "2026-W50"
    assert w.flips_at == datetime(2026, 12, 19, 0, 0, tzinfo=ET)


@pytest.mark.parametrize("now", [
    _et(2026, 12, 7, 0, 0),      # Monday midnight
    _et(2026, 12, 9, 15, 30),    # mid-week
    _et(2026, 12, 11, 23, 59),   # Friday one minute before the flip
])
def test_monday_to_friday_still_cover_the_previous_week(now):
    w = f.covered_week(now)
    assert (w.monday, w.friday) == (date(2026, 11, 30), date(2026, 12, 4))
    assert w.flips_at == datetime(2026, 12, 12, 0, 0, tzinfo=ET)


def test_the_flip_is_saturday_midnight_eastern_not_utc():
    # 2026-12-12 03:00 UTC is still Friday 22:00 ET: the previous week stays covered.
    w = f.covered_week(datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc))
    assert w.friday == date(2026, 12, 4)
    # 05:00 UTC is Saturday 00:00 ET: the flip.
    w = f.covered_week(datetime(2026, 12, 12, 5, 0, tzinfo=timezone.utc))
    assert w.friday == date(2026, 12, 11)


def test_a_sunday_covers_the_same_week_as_saturday():
    assert f.covered_week(_et(2026, 12, 13, 18)) == f.covered_week(_et(2026, 12, 12, 1))


def test_good_friday_week_ends_on_thursday():
    # Good Friday 2026-04-03 is a market holiday (market_hours).
    w = f.covered_week(_et(2026, 4, 4, 9))
    assert (w.monday, w.friday) == (date(2026, 3, 30), date(2026, 4, 3))
    assert w.last_session == date(2026, 4, 2)
    assert w.prev_session == date(2026, 3, 27)


def test_the_week_after_good_friday_starts_from_thursdays_close():
    w = f.covered_week(_et(2026, 4, 11, 9))
    assert w.monday == date(2026, 4, 6)
    assert w.prev_session == date(2026, 4, 2)   # not the closed Friday
    assert w.last_session == date(2026, 4, 10)


def test_a_monday_holiday_week_still_anchors_on_the_prior_friday():
    w = f.covered_week(_et(2026, 1, 24, 9))     # MLK Day Monday 2026-01-19
    assert w.monday == date(2026, 1, 19)
    assert w.prev_session == date(2026, 1, 16)
    assert w.last_session == date(2026, 1, 23)


def test_christmas_friday_ends_the_week_on_the_half_day_thursday():
    w = f.covered_week(_et(2026, 12, 26, 9))    # Christmas Friday 2026-12-25 is closed
    assert w.last_session == date(2026, 12, 24)
    assert w.prev_session == date(2026, 12, 18)


def test_thanksgiving_week_keeps_the_half_day_friday():
    w = f.covered_week(_et(2026, 11, 28, 9))
    assert w.last_session == date(2026, 11, 27)   # a half-day IS a trading day


def test_the_iso_label_follows_the_monday_across_the_year_edge():
    w = f.covered_week(_et(2027, 1, 2, 9))
    assert w.monday == date(2026, 12, 28)
    assert w.label == "2026-W53"                    # 2026 has 53 ISO weeks
    assert f.covered_week(_et(2027, 1, 9, 9)).label == "2027-W01"


def test_a_week_with_no_session_has_no_equity_anchor(monkeypatch):
    closed = {date(2026, 12, d) for d in range(7, 12)}
    monkeypatch.setattr(f, "is_trading_day", lambda d: d.weekday() < 5 and d not in closed)
    real_prev = f.previous_trading_day

    def prev(d):
        p = d - timedelta(days=1)
        for _ in range(15):
            if p.weekday() < 5 and p not in closed:
                return p
            p -= timedelta(days=1)
        return real_prev(d)

    monkeypatch.setattr(f, "previous_trading_day", prev)
    w = f.covered_week(_et(2026, 12, 12, 9))
    assert w.last_session is None
    assert f.move_window(f.ROUTE_FMP, w) is None
    assert f.move_window(f.ROUTE_COINGECKO, w) == (date(2026, 12, 4), date(2026, 12, 11))


def test_a_naive_datetime_is_refused():
    with pytest.raises(ValueError):
        f.covered_week(datetime(2026, 12, 12, 9))


# ── entered rows + holdings_hash ─────────────────────────────────────────────────────────

_ROWS = [
    {"ticker": "aapl", "shares": 10, "market_value": None},
    {"ticker": "MSFT", "shares": None, "market_value": 1234.5},
    {"ticker": "NVDA", "shares": None, "market_value": None},     # not entered
    {"ticker": "", "shares": 5, "market_value": None},            # no ticker
    {"ticker": "TLT", "shares": None, "market_value": 0},         # zero amount: not entered
]


def test_entered_rows_mirror_the_insights_predicate():
    # The insights service counts `shares is not None or float(market_value or 0) > 0`.
    insights_rule = [
        r for r in _ROWS
        if r.get("ticker") and (r.get("shares") is not None or float(r.get("market_value") or 0) > 0)
    ]
    assert [r["ticker"] for r in f.entered_rows(_ROWS)] == [r["ticker"].upper() for r in insights_rule]


def test_shares_zero_is_still_entered_like_the_insights_read():
    assert f.is_entered({"ticker": "X", "shares": 0, "market_value": None})


def test_min_holdings_matches_the_insights_service():
    from app.services import portfolio_insights_service as pis

    assert f.MIN_HOLDINGS == pis.MIN_HOLDINGS


def test_the_hash_ignores_prices_and_any_other_field():
    base = f.holdings_hash(f.entered_rows(_ROWS))
    noisy = [dict(r, price=999.0, weight=0.5, sector="Tech", company_name="x") for r in _ROWS]
    assert f.holdings_hash(f.entered_rows(noisy)) == base


def test_the_hash_moves_with_an_amount_to_the_cent_but_not_below_it():
    base = f.holdings_hash(f.entered_rows(_ROWS))
    cent = [dict(r) for r in _ROWS]
    cent[1]["market_value"] = 1234.51
    assert f.holdings_hash(f.entered_rows(cent)) != base
    sub_cent = [dict(r) for r in _ROWS]
    sub_cent[1]["market_value"] = 1234.5004
    assert f.holdings_hash(f.entered_rows(sub_cent)) == base


def test_the_hash_moves_with_shares_and_with_the_row_set():
    base = f.holdings_hash(f.entered_rows(_ROWS))
    more = [dict(r) for r in _ROWS]
    more[0]["shares"] = 11
    assert f.holdings_hash(f.entered_rows(more)) != base
    extra = _ROWS + [{"ticker": "AMZN", "shares": 1, "market_value": None}]
    assert f.holdings_hash(f.entered_rows(extra)) != base


def test_the_hash_is_order_and_case_insensitive():
    shuffled = list(reversed(_ROWS))
    shuffled[-1] = dict(shuffled[-1], ticker="AAPL")
    assert f.holdings_hash(f.entered_rows(shuffled)) == f.holdings_hash(f.entered_rows(_ROWS))


def test_string_numerics_hash_like_their_numbers():
    as_text = [dict(r, shares=None if r["shares"] is None else str(r["shares"]),
                    market_value=None if r["market_value"] is None else str(r["market_value"]))
               for r in _ROWS]
    assert f.holdings_hash(f.entered_rows(as_text)) == f.holdings_hash(f.entered_rows(_ROWS))


def test_a_garbage_value_never_collides_with_a_clean_row():
    a = f.holdings_hash(f.entered_rows([{"ticker": "A", "shares": "abc"}, {"ticker": "B", "shares": 1}]))
    b = f.holdings_hash(f.entered_rows([{"ticker": "A", "shares": 0}, {"ticker": "B", "shares": 1}]))
    assert a != b


def test_the_hash_is_a_sha256_hex():
    h = f.holdings_hash(f.entered_rows(_ROWS))
    assert len(h) == 64 and int(h, 16) >= 0


# ── sanitising ───────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("raw,want", [
    ("aapl", "AAPL"), (" BRK.B ", "BRK.B"), ("BTCUSD", "BTCUSD"), ("^GSPC", None),
    ("", None), (None, None), (42, None), ("AAPL; DROP", None), ("A" * 16, None),
])
def test_clean_ticker(raw, want):
    assert f.clean_ticker(raw) == want




@pytest.mark.parametrize("symbol,route", [
    ("BTCUSD", f.ROUTE_COINGECKO),
    ("BTC", f.ROUTE_FMP),              # the listed ETF, not the coin
    ("AAPL", f.ROUTE_FMP),
    ("^GSPC", f.ROUTE_INVALID),        # not even a symbol we send
    ("GCUSD", f.ROUTE_BLOCKED),        # commodity code: outside the licence
    ("EURUSD", f.ROUTE_BLOCKED),
    ("bad symbol!", f.ROUTE_INVALID),
])
def test_price_route(symbol, route):
    assert f.price_route(symbol) == route


# ── weekly change ────────────────────────────────────────────────────────────────────────


def _bars(*pairs):
    return [{"date": d, "close": c} for d, c in pairs]


def test_the_weekly_change_uses_the_exact_anchor_bars():
    rows = _bars(("2026-12-03", 90.0), ("2026-12-04", 100.0), ("2026-12-10", 108.0),
                 ("2026-12-11", 110.0))
    assert f.weekly_change_from_rows(rows, date(2026, 12, 4), date(2026, 12, 11)) == pytest.approx(10.0)


def test_newest_first_and_dict_shaped_history_read_the_same():
    rows = _bars(("2026-12-11", 110.0), ("2026-12-04", 100.0))
    assert f.weekly_change_from_rows(rows, date(2026, 12, 4), date(2026, 12, 11)) == pytest.approx(10.0)
    assert f.weekly_change_from_rows({"historical": rows}, date(2026, 12, 4),
                                     date(2026, 12, 11)) == pytest.approx(10.0)


@pytest.mark.parametrize("rows", [
    _bars(("2026-12-03", 100.0), ("2026-12-11", 110.0)),   # no bar ON the from-date
    _bars(("2026-12-04", 100.0), ("2026-12-10", 110.0)),   # no bar ON the to-date
    _bars(("2026-12-04", 100.0)),                          # a single bar
    [],
    None,
    _bars(("2026-12-04", 0.0), ("2026-12-11", 110.0)),     # a zero close is no close
    _bars(("2026-12-04", float("nan")), ("2026-12-11", 110.0)),
])
def test_a_missing_anchor_bar_is_no_figure_never_zero(rows):
    assert f.weekly_change_from_rows(rows, date(2026, 12, 4), date(2026, 12, 11)) is None


@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan"), True])
def test_a_non_finite_change_is_no_figure(monkeypatch, bad):
    monkeypatch.setattr(f, "range_change_pct", lambda *a, **k: bad)
    rows = _bars(("2026-12-04", 100.0), ("2026-12-11", 110.0))
    assert f.weekly_change_from_rows(rows, date(2026, 12, 4), date(2026, 12, 11)) is None


def test_a_flat_week_is_a_real_zero():
    rows = _bars(("2026-12-04", 100.0), ("2026-12-11", 100.0))
    assert f.weekly_change_from_rows(rows, date(2026, 12, 4), date(2026, 12, 11)) == 0.0


def test_an_extreme_move_stays_finite_and_exact():
    rows = _bars(("2026-12-04", 0.0001), ("2026-12-11", 50.0))
    pct = f.weekly_change_from_rows(rows, date(2026, 12, 4), date(2026, 12, 11))
    assert pct == pytest.approx(49_999_900.0)


# ── ranking + formatting ─────────────────────────────────────────────────────────────────


def test_movers_rank_by_absolute_move_then_weight_then_ticker():
    moves = [
        f.WeeklyMove("AAA", 2.0, f.SOURCE_FMP),
        f.WeeklyMove("BBB", -5.0, f.SOURCE_FMP),
        f.WeeklyMove("CCC", 5.0, f.SOURCE_FMP),     # ties BBB on |move|; larger weight wins
        f.WeeklyMove("DDD", 2.0, f.SOURCE_FMP),     # ties AAA on |move| AND weight: ticker order
        f.WeeklyMove("EEE", None, reason=f.REASON_NO_BARS),
    ]
    weights = {"AAA": 10.0, "BBB": 10.0, "CCC": 30.0, "DDD": 10.0}
    assert [m.ticker for m in f.rank_movers(moves, weights)] == ["CCC", "BBB", "AAA", "DDD"]


def test_ranking_does_not_depend_on_read_order():
    moves = [f.WeeklyMove(t, 1.0, f.SOURCE_FMP) for t in ("ZZZ", "MMM", "AAA")]
    w = {"ZZZ": 5.0, "MMM": 5.0, "AAA": 5.0}
    assert [m.ticker for m in f.rank_movers(moves, w)] == ["AAA", "MMM", "ZZZ"]
    assert [m.ticker for m in f.rank_movers(list(reversed(moves)), w)] == ["AAA", "MMM", "ZZZ"]


@pytest.mark.parametrize("value,signed,want", [
    (3.25, True, "+3.3%"), (-3.25, True, "-3.3%"), (-0.04, True, "0.0%"), (0.0, True, "0.0%"),
    (31.04, False, "31.0%"), (100.0, False, "100.0%"), (0.05, True, "+0.1%"),
])
def test_fmt_pct_rounds_half_up_and_never_prints_minus_zero(value, signed, want):
    assert f.fmt_pct(value, signed=signed) == want




# ── build_facts: the movers ──────────────────────────────────────────────────────────────

_WEEK = f.covered_week(_et(2026, 12, 12, 10))
_TODAY = date(2026, 12, 12)
_HELD = ["NVDA", "AAPL", "JNJ", "BTCUSD", "GLD"]


def _insights(**over):
    base = dict(
        score=38, zone="red", effective_holdings=4.24, message="Somewhat concentrated",
        sector_count=3, sub_scores=[], sector_allocations=[], marketcap_allocations=[],
        holdings_count=4, total_value=987654.32,
        holdings=[
            SimpleNamespace(ticker="NVDA", status="scored", weight=31.0, sector="Technology",
                            size="Mega Cap", company_name="NVIDIA Corporation"),
            SimpleNamespace(ticker="AAPL", status="scored", weight=29.0, sector="Technology",
                            size="Mega Cap", company_name="Apple Inc."),
            SimpleNamespace(ticker="JNJ", status="scored", weight=25.0, sector="Healthcare",
                            size="Large Cap", company_name="Johnson & Johnson"),
            SimpleNamespace(ticker="BTCUSD", status="scored", weight=15.0, sector=None, size=None),
            SimpleNamespace(ticker="GLD", status="not_entered", weight=None, sector=None, size=None),
        ],
        concentration=SimpleNamespace(
            largest_ticker="NVDA", largest_pct=31.0, top3_pct=85.0, top5_pct=100.0,
            top_sector="Technology", top_sector_pct=60.0,
            top_sector_industries=[SimpleNamespace(name="Semiconductors", percentage=31.0)],
        ),
    )
    base.update(over)
    return SimpleNamespace(**base)


def _moves():
    return [
        f.WeeklyMove("NVDA", -4.31, f.SOURCE_FMP),
        f.WeeklyMove("AAPL", 1.2, f.SOURCE_FMP),
        f.WeeklyMove("JNJ", None, reason=f.REASON_NO_BARS),
        f.WeeklyMove("BTCUSD", 7.5, f.SOURCE_COINGECKO),
    ]


def _article(headline, when, source=None):
    return {"headline": headline, "published_at": when, "source_name": source}


def _reasons():
    return {
        "NVDA": f.MoverReason(card_text="Nvidia slid after a supplier warning"),
        "AAPL": f.MoverReason(articles=[_article("Apple rises on services growth",
                                                 "2026-12-09T15:00:00Z", "Reuters")]),
        "BTCUSD": f.MoverReason(articles=[]),
    }


def _axis(key, level, score, ratings, pending=0):
    return {"key": key, "level": level, "score": score, "pending": pending,
            "holdings": [{"ticker": t, "weight_pct": w, "rating": r, "pending": False}
                         for t, w, r in ratings]}


def _quality(**levels):
    """Five axes over NVDA 50 / AAPL 50; `levels` overrides an axis's (rating NVDA, AAPL)."""
    pairs = dict(profitability=(4, 4), growth=(3, 3), price=(2, 2), health=(4, 4),
                 ownership=(3, 3))
    pairs.update(levels)
    axes = []
    for key, _ in f.SNAPSHOT_AXES:
        a, b = pairs[key]
        rated = [r for r in (a, b) if r]
        score = round(sum(rated) / len(rated), 2) if rated else None
        level = 0 if score is None else int(score + 0.5)
        axes.append(_axis(key, level, score, [("NVDA", 50.0, a), ("AAPL", 50.0, b)]))
    return {"axes": axes, "radar_rated_value_pct": 100.0, "considered_value_pct": 60.0}


def _snap(**levels):
    return f.read_snapshot(_quality(**levels), _HELD)


def _base(week="2026-W49", held=None, **levels):
    read = f.read_snapshot(_quality(**levels), held or _HELD)
    return f.parse_stored(json.loads(json.dumps(f.stored_snapshot(read))), week)


def _facts(**over):
    kw = dict(week=_WEEK, today=_TODAY, entered_tickers=_HELD, moves=_moves(), reasons=_reasons(),
              snapshot=_snap(), baseline=_base())
    kw.update(over)
    insights = kw.pop("insights", _insights())
    return f.build_facts(insights, **kw)


def test_the_payload_never_carries_dollars_shares_a_source_or_a_day():
    blob = json.dumps(_facts().model_payload)
    assert "987654" not in blob and "total_value" not in blob and "shares" not in blob
    assert "Somewhat concentrated" not in blob and "weight" not in blob
    # 2026-12-13 "no need to show sources … no need to show date or time": never sent either.
    assert "Reuters" not in blob and "source_name" not in blob and "published" not in blob
    assert '"day"' not in blob and "Wed" not in blob


def test_the_facts_have_the_two_sections_only():
    facts = _facts()
    assert list(facts.sections) == ["movers", "snapshots"]
    assert all(s.text == "" for s in facts.sections.values())


def test_movers_show_figures_and_name_the_ones_without():
    s = _facts().sections["movers"]
    assert s.status == SECTION_OK
    assert [(r.label, r.value) for r in s.rows] == [("BTCUSD", "+7.5%"), ("NVDA", "-4.3%"),
                                                     ("AAPL", "+1.2%")]
    assert all(r.detail is None for r in s.rows)          # the reason line is `_assemble`'s
    assert s.rows[1].change_pct == pytest.approx(-4.31)
    # Nothing else is said, with a coin among the rows too: not where the reasons come from (owner
    # 2026-12-13: "meaningless"), nor whose closes the coins use (owner 2026-12-31).
    assert s.note == "No weekly figure: JNJ." and s.subtitle is None


@pytest.mark.parametrize("raw, text, sign, word", [
    (0.04996, "+0.1%", 1, "up"),        # rounds to 0.05 on the wire, so it reads +0.1% everywhere
    (-0.04996, "-0.1%", -1, "down"),
    (0.04994, "0.0%", 0, "flat"),       # rounds to 0.0499 on the wire: flat everywhere
    (-0.04994, "0.0%", 0, "flat"),
])
def test_a_mover_row_text_sign_and_direction_come_from_one_number(raw, text, sign, word):
    facts = _facts(moves=[f.WeeklyMove("AAPL", raw, f.SOURCE_FMP)])
    row = facts.sections["movers"].rows[0]
    assert row.value == text
    assert f.rendered_sign(row.change_pct) == sign
    assert f.fmt_pct(row.change_pct, signed=True) == row.value
    payload = facts.model_payload["movers"]
    if sign == 0:
        assert payload == []                # a flat week: no reason to pick, never offered
    else:
        (payload_row,) = payload
        assert payload_row["direction"] == word


def test_movers_when_every_read_failed_are_not_known_not_empty():
    moves = [f.WeeklyMove(t, None, reason=f.REASON_READ_FAILED) for t in ("NVDA", "AAPL")]
    facts = _facts(moves=moves)
    s = facts.sections["movers"]
    assert s.status == SECTION_UNAVAILABLE and s.note.startswith("Not known")
    assert facts.complete is False


def test_movers_with_only_missing_bars_are_empty_and_name_them():
    moves = [f.WeeklyMove(t, None, reason=f.REASON_NO_BARS) for t in ("NVDA", "AAPL")]
    s = _facts(moves=moves).sections["movers"]
    assert s.status == SECTION_EMPTY and "No weekly figure: NVDA, AAPL." in s.note


def test_unchecked_holdings_are_said_to_be_unchecked():
    moves = _moves() + [f.WeeklyMove("ZZZ", None, reason=f.REASON_NOT_CHECKED)]
    s = _facts(moves=moves).sections["movers"]
    assert f"{f.MOVES_MAX_SYMBOLS} largest holdings" in s.note
    assert "ZZZ" not in s.note


def test_only_the_largest_five_moves_are_shown():
    moves = [f.WeeklyMove(f"T{i}", float(i), f.SOURCE_FMP) for i in range(1, 9)]
    s = _facts(moves=moves, reasons={}).sections["movers"]
    assert [r.label for r in s.rows] == ["T8", "T7", "T6", "T5", "T4"]


def test_a_failed_read_is_not_known_and_never_a_missing_figure():
    moves = _moves() + [f.WeeklyMove("GLD", None, reason=f.REASON_READ_FAILED)]
    facts = _facts(moves=moves)
    s = facts.sections["movers"]
    assert s.status == SECTION_OK
    assert "Not known (could not be read just now): GLD." in s.note
    assert "No weekly figure: JNJ." in s.note and "GLD" not in s.note.split("No weekly figure:")[1]
    assert facts.complete is False


def test_missing_bars_alone_keep_the_facts_complete():
    facts = _facts()     # JNJ has no bar on an anchor date: a fact about the week, not an outage
    assert facts.complete is True


# ── why each mover moved ─────────────────────────────────────────────────────────────────

_WIN = f.news_window(f.ROUTE_FMP, _WEEK)


def _card(**over):
    card = {"headline": "Nvidia slid after a supplier warning", "generated_at": "2026-12-09T18:00:00Z",
            "move": {"kind": "company", "direction": "down"}}
    card.update(over)
    return card


def test_the_equity_window_runs_close_to_close_in_eastern_time():
    start, end = _WIN
    assert start == datetime(2026, 12, 4, 16, 0, tzinfo=ET)
    assert end == datetime(2026, 12, 11, 16, 0, tzinfo=ET)
    cstart, cend = f.news_window(f.ROUTE_COINGECKO, _WEEK)
    assert cstart == datetime(2026, 12, 5, tzinfo=timezone.utc)
    assert cend == datetime(2026, 12, 12, tzinfo=timezone.utc)
    assert f.news_window(f.ROUTE_BLOCKED, _WEEK) is None


@pytest.mark.parametrize("over", [{}, {"move": {"kind": "market", "direction": "down"}}])
def test_a_same_direction_move_card_from_the_week_is_the_reason(over):
    assert f.card_reason(_card(**over), sign=-1, window=_WIN) == "Nvidia slid after a supplier warning"


@pytest.mark.parametrize("over, sign", [
    ({"move": {"kind": "none", "direction": "down"}}, -1),        # no cause found
    ({"move": {"kind": "company", "direction": "up"}}, -1),       # the other way
    ({}, 1),                                                      # the week went up
    ({}, 0),                                                      # flat: nothing to explain
    ({"move": None}, -1),                                         # not a move card
    ({"move": "company"}, -1),
    ({"generated_at": "2026-12-04T20:59:00Z"}, -1),                # before the "from" close
    ({"generated_at": "2026-12-11T21:01:00Z"}, -1),                # after the last close
    ({"generated_at": "not a time"}, -1),
    ({"generated_at": None}, -1),
    ({"web_assisted": True}, -1),                                  # Brave-fed: never stored
    ({"web_only": True}, -1),
    ({"headline": "x" * (f.HEADLINE_MAX_CHARS + 1)}, -1),          # never cut
    ({"headline": "  "}, -1),
    ({"headline": None}, -1),
])
def test_an_unusable_card_gives_no_reason(over, sign):
    assert f.card_reason(_card(**over), sign=sign, window=_WIN) is None


def test_a_card_reason_needs_a_window_and_a_mapping():
    assert f.card_reason(_card(), sign=-1, window=None) is None
    assert f.card_reason("card", sign=-1, window=_WIN) is None
    assert f.card_reason(None, sign=-1, window=_WIN) is None


def test_a_naive_card_time_is_read_as_utc():
    assert f.card_reason(_card(generated_at="2026-12-09T18:00:00"), sign=-1, window=_WIN)
    assert f.parse_instant("2026-12-09T18:00:00") == datetime(2026, 12, 9, 18, tzinfo=timezone.utc)


def test_news_items_keep_the_weeks_causal_headlines_newest_first_once_each():
    articles = [
        _article("Older story", "2026-12-04T20:00:00Z"),                     # before the window
        _article("Apple rises on services growth", "2026-12-09T15:00:00Z", "Reuters"),
        _article("Is Apple a buy?", "2026-12-10T15:00:00Z"),                  # a question
        _article("3 stocks to buy now", "2026-12-10T16:00:00Z"),              # a list
        _article("Top dividend stocks this week", "2026-12-10T16:30:00Z"),
        _article("APPLE RISES ON SERVICES GROWTH", "2026-12-10T17:00:00Z"),   # the same headline
        _article("Apple supplier deal", "2026-12-11T15:00:00Z"),
        _article("Later story", "2026-12-12T15:00:00Z"),                      # after the window
        _article("x" * (f.HEADLINE_MAX_CHARS + 1), "2026-12-09T15:00:00Z"),
        _article("Bad time", "yesterday"),
        "junk", None, {"headline": 7, "published_at": "2026-12-09T15:00:00Z"},
    ]
    items = f.news_items(articles, _WIN)
    assert [(i.headline, i.day, i.source) for i in items] == [
        ("Apple supplier deal", date(2026, 12, 11), None),
        ("APPLE RISES ON SERVICES GROWTH", date(2026, 12, 10), None),
    ]
    # The same, read in the other order: still the newest copy.
    again = f.news_items(list(reversed(articles)), _WIN)
    assert [i.headline for i in again] == [i.headline for i in items]


_AD_OR_LIST = [
    # Live INTC / CRM / ACHR headlines, 2026-12-12: law-firm solicitations and stock lists.
    "INVESTOR ALERT: Pomerantz Law Firm Investigates Claims On Behalf of Investors of Salesforce, Inc. - CRM",
    "Intel Corporation (INTC) Investors: Bronstein, Gewirtz & Grossman Files Class Action Lawsuit - "
    "Lead Plaintiff Deadline January 12, 2027",
    "INTC Stockholders Have Rights – If You Lost Money Investing in Intel Corporation Contact Robbins "
    "LLP for Information About Recovering Your Losses",
    "INTC INVESTOR ALERT: Class Expanded to All Intel Securities – Investors with Substantial Losses "
    "Encouraged to Contact Hagens Berman",
    "SHAREHOLDER ALERT: Levi & Korsinsky reminds investors",
    "Kaplan Fox Alerts Investors to a Deadline for a Securities Fraud Class Action Lawsuit Against "
    "Intel Corporation (INTC) on January 12, 2027",
    "Rosen Law Firm Reminds Investors of the Class Action Against Intel",
    "3 Stocks That Can Double in 2027 After Being Cut in Half in 2026",
    "Nasdaq 100 Melts Down as Wall of Worry Builds — Only These 6 Stocks Are Green",
]
_REAL_EVENTS = [
    # The must-pass twins: a real lawsuit, ruling, settlement or offering is a possible cause.
    "Court rules against Intel in patent lawsuit",
    "Judge certifies class action against Meta over privacy",
    "SEC charges former Intel executive with securities fraud",
    "Intel settles shareholder lawsuit for $50 million",
    "Plug Power shares slide after $300 million stock offering",
    "Salesforce Co-Founder Parker Harris Just Cashed Out $25 Million of Stock",
    "Fed holds rates; 2 stock indexes close lower",
    "CoreWeave falls 9% after Nvidia warns on neocloud funding",
]


@pytest.mark.parametrize("headline", _AD_OR_LIST)
def test_a_law_firm_ad_or_a_stock_list_is_never_offered(headline):
    assert f.news_items([_article(headline, "2026-12-09T15:00:00Z")], _WIN) == ()


@pytest.mark.parametrize("headline", _REAL_EVENTS)
def test_a_real_lawsuit_ruling_or_offering_headline_is_offered(headline):
    items = f.news_items([_article(headline, "2026-12-09T15:00:00Z")], _WIN)
    assert [i.headline for i in items] == [headline]


def test_ads_never_take_a_real_headlines_place_under_the_cap():
    ads = [_article(f"{h} {i}", f"2026-12-10T1{i}:00:00Z") for i, h in enumerate(_AD_OR_LIST)]
    real = [_article(f"Intel news {i}", "2026-12-09T15:00:00Z") for i in range(f.NEWS_PER_MOVER)]
    items = f.news_items(ads + real, _WIN)
    assert sorted(i.headline for i in items) == sorted(f"Intel news {i}" for i in range(f.NEWS_PER_MOVER))


def test_news_items_cap_and_bad_input():
    many = [_article(f"Story {i}", f"2026-12-0{8 + i % 3}T1{i % 9}:00:00Z") for i in range(12)]
    assert len(f.news_items(many, _WIN)) == f.NEWS_PER_MOVER
    assert f.news_items(None, _WIN) == () and f.news_items("x", _WIN) == ()
    assert f.news_items(many, None) == ()


def test_a_hostile_headline_is_cleaned_never_cut():
    items = f.news_items([_article("Apple‮  rises\n\ton \x00news", "2026-12-09T15:00:00Z")], _WIN)
    assert [i.headline for i in items] == ["Apple rises on news"]


@pytest.mark.parametrize("n, oldest, reaches", [
    (3, "2026-12-10T15:00:00Z", True),                       # a short page holds everything
    (f.NEWS_READ_LIMIT, "2026-12-10T15:00:00Z", False),      # a full page stopping mid-week
    (f.NEWS_READ_LIMIT, "2026-12-03T15:00:00Z", True),       # a full page reaching back
])
def test_a_full_news_page_must_reach_the_weeks_start_to_say_no_news(n, oldest, reaches):
    articles = [_article("Other", "2026-12-11T20:00:00Z")] * (n - 1) + [_article("Old", oldest)]
    assert f.news_reaches(articles, _WIN) is reaches


def test_the_reason_line_for_each_case():
    item = f.NewsItem("Apple rises", date(2026, 12, 9), "Reuters")
    card = f.ShownMover("M1", "NVDA", -4.3, card_text="Card says why")
    # The card is a SOURCE now (2026-12-13): only a written line shows, never the card as is.
    assert card.detail(None) is None and card.detail("") is None
    assert card.detail("Fell after a supplier warning.") == "Fell after a supplier warning."
    news = f.ShownMover("M2", "AAPL", 1.2, news=(("A1", item),))
    assert news.detail("Rose on services growth.") == "Rose on services growth."
    assert news.detail("") == f.NO_REASON_TEXT              # the model: none of them is a cause
    assert news.detail(None) is None                        # no accepted line: never "no news"
    flat = f.ShownMover("M4", "KO", 0.0, card_text="Card", news=(("A1", item),))
    assert flat.detail("Rose.") is None and flat.detail("") is None
    assert f.ShownMover("M4", "KO", -0.04, news=(("A1", item),)).detail("Fell.") is None
    assert f.ShownMover("M3", "X", 1.0).detail(None) == f.NO_REASON_TEXT
    assert f.ShownMover("M3", "X", 1.0, news_failed=True).detail("") is None
    assert f.ShownMover("M3", "X", 1.0, news_cut=True).detail("") is None
    # The headline is never displayed (owner 2026-12-13): its renderer is gone.
    assert not hasattr(f, "news_text")


def test_the_sector_line_stands_in_only_where_no_written_reason_is_shown():
    item = f.NewsItem("Apple rises", date(2026, 12, 9))
    line = "Technology stocks also rose this week."
    m = f.ShownMover("M1", "AAPL", 1.2, news=(("A1", item),), sector_text=line)
    assert m.detail("Rose on services growth.") == "Rose on services growth."
    assert m.detail("") == line and m.detail(None) == line   # before "No news found"
    assert m.reason_is_ai(None) is False and m.reason_is_ai("") is False   # code's line
    card = f.ShownMover("M2", "NVDA", 2.0, card_text="Card", sector_text=line)
    assert card.detail(None) == line
    for flag in ({"news_failed": True}, {"news_cut": True}):
        assert f.ShownMover("M3", "X", 2.0, sector_text=line, **flag).detail(None) == line
    assert f.ShownMover("M4", "KO", 0.0, sector_text=line).detail(None) is None   # flat


def test_movers_with_a_source_reach_the_model_with_ids_across_movers():
    reasons = {
        "NVDA": f.MoverReason(articles=[
            {**_article("Nvidia falls", "2026-12-09T15:00:00Z", "Reuters"),
             "summary": "Nvidia shares fell after a supplier warned on orders."},
            _article("Nvidia supplier", "2026-12-08T15:00:00Z")]),
        "AAPL": f.MoverReason(articles=[_article("Apple rises", "2026-12-10T15:00:00Z")]),
        "BTCUSD": f.MoverReason(card_text="Bitcoin rallied",
                                card_points=("Spot fund inflows grew.", "Miners held coins.")),
    }
    facts = _facts(reasons=reasons)
    assert [(m.id, m.ticker) for m in facts.movers] == [("M1", "BTCUSD"), ("M2", "NVDA"), ("M3", "AAPL")]
    assert [m.id for m in facts.movers_to_pick] == ["M1", "M2", "M3"]
    payload = facts.model_payload["movers"]
    assert [(p["id"], [n["id"] for n in p["sources"]]) for p in payload] == [
        ("M1", ["U1"]), ("M2", ["A1", "A2"]), ("M3", ["A3"])]
    assert payload[0]["sources"][0] == {"id": "U1", "headline": "Bitcoin rallied",
                                        "detail": "Spot fund inflows grew. Miners held coins."}
    assert payload[1]["sources"][0] == {
        "id": "A1", "headline": "Nvidia falls",
        "snippet": "Nvidia shares fell after a supplier warned on orders."}
    assert [p["sector"] for p in payload] == ["Crypto", "Technology", "Technology"]
    m2 = facts.movers[1]
    assert m2.source_text("A1") == ("Nvidia falls. Nvidia shares fell after a supplier warned on "
                                    "orders.")
    assert m2.source_text("A3") is None and m2.source_text("U1") is None
    assert facts.outlets() == ("Reuters",)


def test_a_flat_mover_needs_no_reason_and_no_read():
    moves = [f.WeeklyMove("NVDA", -4.31, f.SOURCE_FMP), f.WeeklyMove("KO", 0.04, f.SOURCE_FMP)]
    facts = _facts(moves=moves, reasons={"NVDA": f.MoverReason(card_text="Card")})
    ko = next(m for m in facts.movers if m.ticker == "KO")
    assert not ko.news_failed and ko.news == () and ko.detail("") is None
    assert ko.sources() == ()
    assert facts.complete is True                     # nothing unread: KO was never read
    assert [p["ticker"] for p in facts.model_payload["movers"]] == ["NVDA"]


def test_a_mover_with_no_reason_read_is_unknown_never_no_news():
    facts = _facts(reasons={})
    assert all(m.news_failed for m in facts.movers)
    assert all(m.detail("") is None for m in facts.movers)
    assert facts.complete is False


def test_a_failed_news_read_marks_the_facts_incomplete():
    reasons = dict(_reasons(), BTCUSD=f.MoverReason(articles=None))
    facts = _facts(reasons=reasons)
    assert facts.complete is False
    btc = next(m for m in facts.movers if m.ticker == "BTCUSD")
    assert btc.news_failed and btc.detail(None) is None


def test_a_coins_news_window_is_its_utc_days():
    reasons = dict(_reasons(), BTCUSD=f.MoverReason(articles=[
        _article("Bitcoin late Friday ET", "2026-12-12T03:00:00Z"),     # Dec 11 ET, Dec 12 UTC
        _article("Bitcoin Friday", "2026-12-11T15:00:00Z"),
    ]))
    btc = next(m for m in _facts(reasons=reasons).movers if m.ticker == "BTCUSD")
    assert [i.headline for _, i in btc.news] == ["Bitcoin Friday"]


# ── the Snapshot points ──────────────────────────────────────────────────────────────────


def test_read_snapshot_reads_the_five_points_in_order():
    s = _snap()
    assert [a.key for a in s.axes] == [k for k, _ in f.SNAPSHOT_AXES]
    assert [a.level for a in s.axes] == [4, 3, 2, 4, 3]
    assert all(a.complete for a in s.axes)
    assert s.covered_pct == 60.0
    assert s.held == tuple(_HELD)


@pytest.mark.parametrize("bad", [
    {"key": "valuation", "level": 3, "score": 3.0, "holdings": []},
    {"key": "growth", "level": 3, "score": None, "holdings": []},      # a level with no mean
    {"key": "growth", "level": 0, "score": 3.0, "holdings": []},       # a mean with no level
    {"key": "growth", "level": 6, "score": 3.0, "holdings": []},
    {"key": "growth", "level": True, "score": 3.0, "holdings": []},
    {"key": "growth", "level": 3, "score": 9.0, "holdings": []},
    {"key": "growth", "level": 3, "score": float("nan"), "holdings": []},
    "junk",
])
def test_an_unreadable_axis_is_left_out_never_guessed(bad):
    q = _quality()
    q["axes"] = [a for a in q["axes"] if a["key"] != "growth"] + [bad]
    s = f.read_snapshot(q, _HELD)
    assert "growth" not in [a.key for a in s.axes]


def test_no_usable_axes_is_none():
    assert f.read_snapshot(None, _HELD) is None
    assert f.read_snapshot({"axes": "x"}, _HELD) is None
    assert f.read_snapshot({"axes": [{"key": "nope"}]}, _HELD) is None
    assert f.read_snapshot(SimpleNamespace(axes=[]), _HELD) is None


def test_a_pending_or_unread_or_malformed_rating_leaves_only_its_point_incomplete():
    q = _quality()
    q["axes"][0]["pending"] = 1                                          # profitability
    q["axes"][1]["holdings"][0]["pending"] = True                        # growth
    q["axes"][4]["holdings"].append({"ticker": "XOM", "weight_pct": "a lot", "rating": 3})
    s = f.read_snapshot(q, _HELD, unread=[("price", "AAPL"), "junk", ("health", 7)])
    assert {a.key: a.complete for a in s.axes} == {
        "profitability": False, "growth": False, "price": False, "health": True,
        "ownership": False}


def test_the_stored_points_round_trip_through_json():
    s = _snap(growth=(2, 0))
    back = f.parse_stored(json.loads(json.dumps(f.stored_snapshot(s))), "2026-W49")
    assert back.week_label == "2026-W49" and back.monday == date(2026, 11, 30)
    assert {k: (a.level, a.score, a.complete, a.ratings) for k, a in back.axes.items()} == {
        a.key: (a.level, a.score, a.complete, a.ratings) for a in s.axes}
    assert back.held == s.held


@pytest.mark.parametrize("raw, label", [
    ({"v": 2, "held": [], "axes": []}, "2026-W49"),
    ({"held": [], "axes": []}, "2026-W49"),
    ({"v": 1, "held": "NVDA", "axes": []}, "2026-W49"),
    ({"v": 1, "held": [], "axes": {}}, "2026-W49"),
    ("snapshots", "2026-W49"),
    (None, "2026-W49"),
    ({"v": 1, "held": [], "axes": []}, "last week"),
    ({"v": 1, "held": [], "axes": []}, "2026-W99"),
    ({"v": 1, "held": [], "axes": []}, None),
])
def test_an_unreadable_stored_block_is_no_baseline(raw, label):
    assert f.parse_stored(raw, label) is None


def test_a_stored_axis_with_a_bad_holding_row_is_dropped_and_incomplete_stays_incomplete():
    stored = f.stored_snapshot(_snap())
    stored["axes"][0]["holdings"].append(["XOM", 10.0])                  # not a triple
    stored["axes"][1]["complete"] = False
    back = f.parse_stored(stored, "2026-W49")
    assert "profitability" not in back.axes
    assert back.axes["growth"].complete is False


# ── the comparison ───────────────────────────────────────────────────────────────────────


def _states(changes):
    return {c.key: (c.state, c.then_level, c.now_level) for c in changes}


def test_no_baseline_is_the_first_summary():
    changes = f.snapshot_changes(_snap(), None)
    assert {c.state for c in changes} == {f.STATE_FIRST}
    assert f.snapshot_changes(None, _base()) == ()


def test_a_failed_baseline_read_is_never_the_first_summary():
    changes = f.snapshot_changes(_snap(), None, baseline_failed=True)
    assert {c.state for c in changes} == {f.STATE_NO_BASELINE}


def test_levels_moved_and_stayed():
    changes = f.snapshot_changes(_snap(profitability=(4, 4), price=(1, 2)),
                                 _base(profitability=(3, 3), price=(2, 2)))
    assert _states(changes) == {
        "profitability": ("up", 3, 4),
        "growth": ("same", 3, 3),
        "price": ("same", 2, 2),         # 1.5 rounds half up to 2: the LEVEL did not move
        "health": ("same", 4, 4),
        "ownership": ("same", 3, 3),
    }
    down = f.snapshot_changes(_snap(price=(1, 1)), _base(price=(2, 2)))
    assert _states(down)["price"] == ("down", 2, 1)


def test_a_score_move_inside_one_level_is_no_change():
    changes = f.snapshot_changes(_snap(growth=(3, 4)), _base(growth=(3, 3)))   # 3.0 → 3.5 = 4
    assert _states(changes)["growth"] == ("up", 3, 4)
    changes = f.snapshot_changes(_snap(growth=(3, 2)), _base(growth=(3, 3)))   # 3.0 → 2.5 = 3
    assert _states(changes)["growth"] == ("same", 3, 3)


def test_a_point_not_compared_when_either_side_is_incomplete_or_unrated():
    q = _quality()
    q["axes"][0]["pending"] = 1
    now = f.read_snapshot(q, _HELD)
    then = _base(growth=(0, 0))
    stored = f.stored_snapshot(_snap())
    stored["axes"][2]["complete"] = False
    then_price = f.parse_stored(stored, "2026-W49")
    st = _states(f.snapshot_changes(now, then))
    assert st["profitability"][0] == f.STATE_UNKNOWN
    assert st["growth"][0] == f.STATE_NO_EARLIER
    assert _states(f.snapshot_changes(_snap(), then_price))["price"][0] == f.STATE_NO_EARLIER
    st = _states(f.snapshot_changes(_snap(growth=(0, 0)), _base()))
    assert st["growth"] == (f.STATE_NOT_RATED, 3, 0)


def test_a_point_missing_from_the_baseline_has_no_earlier_rating():
    base = _base()
    del base.axes["ownership"]
    assert _states(f.snapshot_changes(_snap(), base))["ownership"][0] == f.STATE_NO_EARLIER


def _weighted(key, ratings, weights):
    """A snapshot whose `key` axis is rated `ratings` (ticker → rating) at `weights`."""
    q = _quality()
    rated = {t: r for t, r in ratings.items() if r}
    num = sum(weights[t] * r for t, r in rated.items())
    den = sum(weights[t] for t in rated)
    score = round(num / den, 2) if den else None
    level = 0 if score is None else int(score + 0.5)
    for i, a in enumerate(q["axes"]):
        if a["key"] == key:
            q["axes"][i] = _axis(key, level, score, [(t, weights[t], r) for t, r in ratings.items()])
    return q


def test_drivers_name_rating_moves_largest_effect_first_at_most_two():
    w = {"NVDA": 40.0, "AAPL": 30.0, "JNJ": 30.0}
    then = f.parse_stored(f.stored_snapshot(f.read_snapshot(
        _weighted("growth", {"NVDA": 2, "AAPL": 2, "JNJ": 2}, w), list(w))), "2026-W49")
    now = f.read_snapshot(_weighted("growth", {"NVDA": 4, "AAPL": 3, "JNJ": 3}, w), list(w))
    (c,) = [c for c in f.snapshot_changes(now, then) if c.key == "growth"]
    assert c.state == "up" and (c.then_level, c.now_level) == (2, 3)
    assert [(d.kind, d.ticker, d.old, d.new) for d in c.drivers] == [
        (f.DRIVER_RATING, "NVDA", 2, 4), (f.DRIVER_RATING, "AAPL", 2, 3)]


def test_a_driver_pushing_the_other_way_is_never_named():
    w = {"NVDA": 60.0, "AAPL": 40.0}
    then = f.parse_stored(f.stored_snapshot(f.read_snapshot(
        _weighted("growth", {"NVDA": 2, "AAPL": 4}, w), list(w))), "2026-W49")
    now = f.read_snapshot(_weighted("growth", {"NVDA": 4, "AAPL": 3}, w), list(w))
    (c,) = [c for c in f.snapshot_changes(now, then) if c.key == "growth"]
    assert c.state == "up"
    assert [d.ticker for d in c.drivers] == ["NVDA"]


def test_added_removed_and_counting_drivers():
    then_w = {"NVDA": 50.0, "INTC": 50.0}
    then = f.parse_stored(f.stored_snapshot(f.read_snapshot(
        _weighted("price", {"NVDA": 2, "INTC": 1}, then_w), ["NVDA", "INTC", "AAPL"])), "2026-W49")
    now_w = {"NVDA": 50.0, "AAPL": 50.0}
    now = f.read_snapshot(_weighted("price", {"NVDA": 2, "AAPL": 4}, now_w), ["NVDA", "AAPL"])
    (c,) = [c for c in f.snapshot_changes(now, then) if c.key == "price"]
    assert c.state == "up" and (c.then_level, c.now_level) == (2, 3)
    kinds = {(d.kind, d.ticker) for d in c.drivers}
    # AAPL was held last time with no price rating counted, INTC is gone from the portfolio.
    assert kinds == {(f.DRIVER_NOW_COUNTS, "AAPL"), (f.DRIVER_REMOVED, "INTC")}
    # The sentence naming INTC passes the advice scan: it was held at the last summary.
    from app.services import portfolio_digest_sentences as sent

    facts = f.build_facts(_insights(), week=_WEEK, today=_TODAY, entered_tickers=["NVDA", "AAPL"],
                          moves=[], reasons={}, snapshot=now, baseline=then)
    assert "INTC" in facts.held
    texts = [x.text for x in sent.build_catalogue(facts)]
    assert "INTC no longer has an amount in this portfolio; it was rated Low on Price." in texts
    assert "AAPL now counts on Price, rated Solid." in texts


def test_a_new_holding_is_added_and_one_still_held_no_longer_counts():
    then_w = {"NVDA": 50.0, "AAPL": 50.0}
    then = f.parse_stored(f.stored_snapshot(f.read_snapshot(
        _weighted("health", {"NVDA": 4, "AAPL": 2}, then_w), ["NVDA", "AAPL"])), "2026-W49")
    now_w = {"NVDA": 50.0, "AAPL": 25.0, "MSFT": 25.0}
    now = f.read_snapshot(_weighted("health", {"NVDA": 4, "AAPL": 0, "MSFT": 5}, now_w),
                          ["NVDA", "AAPL", "MSFT"])
    (c,) = [c for c in f.snapshot_changes(now, then) if c.key == "health"]
    assert c.state == "up" and (c.then_level, c.now_level) == (3, 4)
    assert {(d.kind, d.ticker) for d in c.drivers} == {
        (f.DRIVER_ADDED, "MSFT"), (f.DRIVER_NO_LONGER_COUNTS, "AAPL")}


def test_a_weight_shift_alone_is_named_when_nothing_else_moved():
    then_w = {"NVDA": 30.0, "AAPL": 70.0}
    then = f.parse_stored(f.stored_snapshot(f.read_snapshot(
        _weighted("ownership", {"NVDA": 5, "AAPL": 2}, then_w), ["NVDA", "AAPL"])), "2026-W49")
    now_w = {"NVDA": 70.0, "AAPL": 30.0}
    now = f.read_snapshot(_weighted("ownership", {"NVDA": 5, "AAPL": 2}, now_w), ["NVDA", "AAPL"])
    (c,) = [c for c in f.snapshot_changes(now, then) if c.key == "ownership"]
    assert c.state == "up"
    assert [(d.kind, d.ticker, d.larger) for d in c.drivers] == [(f.DRIVER_WEIGHT, "NVDA", True)]


# ── the snapshots section ────────────────────────────────────────────────────────────────


def test_the_rows_read_from_and_to_with_a_trend():
    s = _facts(snapshot=_snap(profitability=(4, 4), price=(1, 1)),
               baseline=_base(profitability=(3, 3), price=(2, 2))).sections["snapshots"]
    assert s.status == SECTION_OK
    assert [(r.label, r.value, r.detail, r.trend) for r in s.rows] == [
        ("Profitability", "Moderate → Solid", "Up", "up"),
        ("Growth", "Moderate → Moderate", "No change", "same"),
        ("Price", "Soft → Low", "Down", "down"),
        ("Financial Health", "Solid → Solid", "No change", "same"),
        ("Insiders & Ownership", "Moderate → Moderate", "No change", "same"),
    ]
    assert s.subtitle is None and s.note is None       # the app draws the covered week itself


def test_the_note_never_repeats_the_method_or_the_coverage_the_card_above_draws():
    """Owner 2026-12-13 (remove "each point is the value...", "we already have it above"): the
    Snapshots card above the summary draws the coverage and explains the averaging, so the
    note keeps only the week compared with and the not-known states."""
    cases = [
        _facts(snapshot=_snap(profitability=(4, 4)), baseline=_base(profitability=(3, 3))),
        _facts(snapshot=_snap(profitability=(4, 4)), baseline=None),
        _facts(baseline=None, baseline_failed=True),
    ]
    for facts in cases:
        note = facts.sections["snapshots"].note or ""
        for gone in ("Each point", "value-weighted", "Ratings cover", "ETFs, funds and coins",
                     "of the portfolio's value"):
            assert gone not in note, (gone, note)


# ── a SAVED note loses the retired sentences on read-back (owner 2026-12-13: "i still see "Each
# point is the value-weighted average…"?") ─────────────────────────────────────────────────────

_OLD_METHOD = ("Each point is the value-weighted average of the stocks' own Snapshot ratings among the "
               "largest holdings. ETFs, funds and coins have no Snapshot rating.")


def test_the_owners_saved_note_keeps_only_the_week_compared_with():
    old = (_OLD_METHOD + " Ratings cover 58.4% of the portfolio's value. Compared with the summary "
           "for Nov 30 to Dec 4.")
    assert f.current_snapshot_note(old) == "Compared with the summary for Nov 30 to Dec 4."


@pytest.mark.parametrize("cover", ["58.4%", "100.0%", "0.0%", "7.5%", "100%"])
def test_every_coverage_figure_the_old_code_could_print_is_dropped(cover):
    old = f"{_OLD_METHOD} Ratings cover {cover} of the portfolio's value."
    assert f.current_snapshot_note(old) is None


# ── what a section compares (owner 2026-12-18: "why we have compared with the summary for Nov 30
# to Dec 4? i thought it's for 1 week"): only a comparison with an OLDER week says so ─────────


def test_the_movers_never_say_what_they_are_measured_between():
    for week in (f.covered_week(_et(2026, 12, 12, 10)), f.covered_week(_et(2026, 12, 26, 10))):
        s = _facts(week=week).sections["movers"]
        assert s.status == SECTION_OK and s.subtitle is None
        assert "Change from" not in (s.note or "")
    coin = _facts(week=week, moves=[f.WeeklyMove("BTCUSD", 7.5, f.SOURCE_COINGECKO)]).sections["movers"]
    # owner 2026-12-31, of the coins' source and dates: "i don't think we need the line"
    assert coin.status == SECTION_OK and coin.rows and (coin.subtitle, coin.note) == (None, None)


def test_a_movers_section_without_rows_has_no_subtitle_and_never_a_bare_title():
    empty = _facts(moves=[]).sections["movers"]
    assert empty.status == SECTION_EMPTY and empty.subtitle is None and empty.note
    down = _facts(moves=[f.WeeklyMove("AAPL", None, reason=f.REASON_READ_FAILED)]).sections["movers"]
    assert down.status == SECTION_UNAVAILABLE and down.subtitle is None and down.note


@pytest.mark.parametrize("baseline_week, want", [
    ("2026-W49", None),                                      # the week before: nothing to say
    ("2026-W47", "Since the week of Nov 16"),                # a missed week says which one
    ("2025-W50", "Since the week of Dec 8"),
])
def test_the_snapshots_subtitle_names_the_week_it_compares_with(baseline_week, want):
    s = _facts(baseline=_base(baseline_week)).sections["snapshots"]
    assert s.subtitle == want and "Compared with" not in (s.note or "")


def test_the_week_before_is_the_week_before_across_new_year():
    assert f.snapshots_subtitle(date(2026, 12, 28), date(2027, 1, 4)) is None
    assert f.snapshots_subtitle(date(2026, 12, 21), date(2027, 1, 4)) == "Since the week of Dec 21"
    assert f.snapshots_subtitle(None, date(2027, 1, 4)) is None
    assert f.snapshots_subtitle(date(2026, 12, 28), None) == "Since the week of Dec 28"


def test_nothing_compared_has_no_subtitle():
    old = _base("2026-W47")
    for facts in (_facts(baseline=None), _facts(baseline=None, baseline_failed=True),
                  _facts(baseline=old, baseline_failed=True), _facts(baseline=old, snapshot=None),
                  _facts(snapshot=None, snapshot_failed=True)):
        assert facts.sections["snapshots"].subtitle is None
    q = _quality()
    for axis in q["axes"]:
        axis["pending"] = 1                                  # every point still loading
    loading = _facts(baseline=old, snapshot=f.read_snapshot(q, _HELD)).sections["snapshots"]
    assert loading.subtitle is None and "Not known yet" in loading.note


def test_a_rating_that_was_lost_is_still_compared_with_the_last_summary():
    """"Not rated, was Moderate" says what the last summary had, so the section names it even
    when no other point could be read."""
    q = _quality(growth=(0, 0))
    for axis in q["axes"]:
        axis["pending"] = 0 if axis["key"] == "growth" else 1
    s = _facts(baseline=_base("2026-W47"), snapshot=f.read_snapshot(q, _HELD)).sections["snapshots"]
    assert {r.label: r.detail for r in s.rows if r.detail} == {"Growth": "Was Moderate"}
    assert s.subtitle == "Since the week of Nov 16"


def test_a_saved_movers_note_loses_the_retired_sentences():
    coin = "Crypto: CoinGecko daily close, Fri, Dec 4 to Fri, Dec 11 (UTC day)."
    old = "Change from the Fri, Dec 4 close to the Fri, Dec 11 close."
    rest = "Not known (could not be read just now): AAPL. No weekly figure: JNJ."
    for gone in (coin, old, f"{old} {coin}",
                 "Crypto: CoinGecko daily close, Fri, Dec 25 to Fri, Jan 1 (UTC day).",
                 "Change from the Wed, Nov 25 close to the Fri, Dec 4 close."):
        assert f.current_movers_note(gone) is None, gone
        assert f.current_movers_note(f"{gone} {rest}") == rest, gone
    no_session = "The market had no session in the covered week."
    assert f.current_movers_note(f"{no_session} {coin} {rest}") == f"{no_session} {rest}"
    for note in (None, "", rest, "Change from the close.", "Crypto: CoinGecko daily close.", 7):
        assert f.current_movers_note(note) == note


def test_a_saved_compared_note_goes_or_names_an_older_week():
    old, rest = "Compared with the summary for Nov 30 to Dec 4.", "Not known yet: a rating was still loading."
    week = date(2026, 12, 7)
    assert f.current_snapshot_compare(None, old, week) == (None, None)
    assert f.current_snapshot_compare(None, f"{old} {rest}", week) == (None, rest)
    for other in (date(2026, 12, 14), date(2026, 11, 30), None):   # not the week after, or unknown
        assert f.current_snapshot_compare(None, old, other) == ("Since the week of Nov 30", None)
    for sub, note in ((None, None), (None, rest), ("Since the week of Nov 16", old), (None, 7)):
        assert f.current_snapshot_compare(sub, note, week) == (sub, note)


def test_the_not_known_lines_are_kept_as_written():
    tail = ("Compared with the summary for Nov 30 to Dec 4. Not known yet: a rating was still loading "
            "or could not be read just now. Try again later.")
    assert f.current_snapshot_note(f"{_OLD_METHOD} Ratings cover 60.0% of the portfolio's value. {tail}") == tail
    only_method = f"{_OLD_METHOD} The last summary could not be read just now, so nothing is compared. Try again later."
    assert f.current_snapshot_note(only_method) == (
        "The last summary could not be read just now, so nothing is compared. Try again later.")


def test_a_note_without_retired_text_is_returned_as_is():
    for note in ("Compared with the summary for Nov 30 to Dec 4.",
                 "None of the largest holdings has a Snapshot rating to show. ETFs, funds and coins "
                 "have no Snapshot rating.",
                 "Snapshot ratings need at least two holdings with a value.",
                 "Ratings cover most of the portfolio's value.",          # not the code's wording
                 ""):
        assert f.current_snapshot_note(note) is note
    assert f.current_snapshot_note(None) is None
    assert f.current_snapshot_note(7) == 7


def test_every_note_todays_code_writes_passes_through_unchanged():
    q = _quality(growth=(0, 0))
    q["axes"][0]["pending"] = 1
    cases = [_facts(), _facts(baseline=None), _facts(baseline=None, baseline_failed=True),
             _facts(snapshot=f.read_snapshot(q, _HELD)), _facts(snapshot=None, snapshot_failed=True),
             _facts(snapshot=None)]
    for facts in cases:
        note = facts.sections["snapshots"].note
        assert f.current_snapshot_note(note) == note


def test_with_nothing_to_note_the_section_carries_no_note():
    """The first summary (nothing to compare with) and every rating known: no note at all
    (None, never "", so the app draws no empty line)."""
    s = _facts(snapshot=_snap(profitability=(4, 4)), baseline=None).sections["snapshots"]
    assert s.status == SECTION_OK and s.note is None


def test_the_other_row_states():
    q = _quality(growth=(0, 0))
    q["axes"][0]["pending"] = 1
    s = _facts(snapshot=f.read_snapshot(q, _HELD)).sections["snapshots"]
    rows = {r.label: (r.value, r.detail, r.trend) for r in s.rows}
    assert rows["Profitability"] == ("Not known yet", None, None)
    assert rows["Growth"] == ("Not rated", "Was Moderate", None)
    assert "Not known yet" in s.note
    first = _facts(baseline=None).sections["snapshots"]
    assert [(r.value, r.detail) for r in first.rows][0] == ("Solid", None)
    assert first.note is None                        # nothing compared, nothing to note
    failed = _facts(baseline=None, baseline_failed=True)
    rows = {r.label: (r.value, r.detail) for r in failed.sections["snapshots"].rows}
    assert rows["Profitability"] == ("Solid", "Not compared just now")
    assert "could not be read just now" in failed.sections["snapshots"].note
    assert failed.complete is False and failed.baseline is None


def test_a_failed_or_missing_radar_and_an_unrated_portfolio():
    s = _facts(snapshot=None, snapshot_failed=True)
    assert s.sections["snapshots"].status == SECTION_UNAVAILABLE and s.complete is False
    assert s.stored is None
    e = _facts(snapshot=None).sections["snapshots"]
    assert e.status == SECTION_EMPTY and "at least two holdings" in e.note
    none = _facts(snapshot=_snap(**{k: (0, 0) for k, _ in f.SNAPSHOT_AXES})).sections["snapshots"]
    assert none.status == SECTION_EMPTY and "ETFs, funds and coins" in none.note


def test_the_facts_are_complete_only_when_every_read_worked():
    assert _facts().complete is True
    q = _quality()
    q["axes"][3]["pending"] = 2
    assert _facts(snapshot=f.read_snapshot(q, _HELD)).complete is False


def test_held_and_spans_cover_every_name_the_sentences_use():
    facts = _facts()
    assert set(_HELD) <= set(facts.held)
    for word in list(f.SNAPSHOT_LABELS.values()) + list(f.LEVEL_NAMES.values()):
        assert word in facts.spans


def test_the_level_names_are_the_stock_screens():
    import re
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2]
           / "frontend/ios/ios/Models/TickerDetailModels.swift").read_text()
    assert f.LEVEL_NAMES == {5: "High", 4: "Solid", 3: "Moderate", 2: "Soft", 1: "Low"}
    for name in f.LEVEL_NAMES.values():
        assert re.search(rf'case \.\w+: return "{name}"', src), name


# ── ONE holding order for the moves read and the rows ────────────────────────────────────


def _near_tie_insights(largest="MSFT", weights=(("AAPL", 50.0), ("MSFT", 50.0))):
    """AAPL $10,000 and MSFT 25 x $400.20 = $10,005: 49.99 % / 50.01 % — both round to 50.0, so
    the holdings list cannot tell them apart; `concentration.largest_ticker` (unrounded) can."""
    return _insights(
        holdings=[SimpleNamespace(ticker=t, status="scored", weight=w, sector="Technology",
                                  size="Mega Cap") for t, w in weights],
        holdings_count=len(weights),
        concentration=SimpleNamespace(largest_ticker=largest, largest_pct=50.0, top3_pct=100.0,
                                      top5_pct=100.0, top_sector="Technology",
                                      top_sector_pct=100.0, top_sector_industries=[]),
    )


@pytest.mark.parametrize("largest,want", [
    ("AAPL", ["AAPL", "MSFT"]),     # the row agrees with the name order: nothing moves
    ("msft", ["MSFT", "AAPL"]),     # cleaned like every ticker
    ("TSLA", ["AAPL", "MSFT"]),     # not a scored holding: never inserted
    (None, ["AAPL", "MSFT"]),
    ("$$$", ["AAPL", "MSFT"]),      # not a ticker
])
def test_holding_order_only_promotes_a_scored_largest_ticker(largest, want):
    insights = _near_tie_insights(largest=largest)
    assert f.holding_order(insights, f.scored_weights(insights)) == want


def test_holding_order_keeps_the_rest_by_weight_and_without_concentration():
    insights = _near_tie_insights(
        largest="MSFT", weights=(("AAPL", 40.0), ("MSFT", 40.0), ("JNJ", 15.0), ("KO", 5.0)))
    assert f.holding_order(insights, f.scored_weights(insights)) == ["MSFT", "AAPL", "JNJ", "KO"]
    bare = _insights(concentration=None)
    assert f.holding_order(bare, f.scored_weights(bare)) == f.by_weight(f.scored_weights(bare))


def test_the_service_reads_moves_in_the_same_order():
    import re
    from pathlib import Path

    from app.services import portfolio_digest_service as svc

    code = re.sub(r"#[^\n]*", "", Path(svc.__file__).read_text())
    assert "order = facts_mod.holding_order(insights, weights)" in code
    assert "facts_mod.by_weight(" not in code


def test_out_of_range_weights_are_dropped():
    insights = _insights(holdings=[
        SimpleNamespace(ticker="NVDA", status="scored", weight=140.0),
        SimpleNamespace(ticker="AAPL", status="scored", weight=-3.0),
        SimpleNamespace(ticker="JNJ", status="scored", weight=float("nan")),
        SimpleNamespace(ticker="KO", status="scored", weight=40.0),
    ])
    assert f.scored_weights(insights) == {"KO": 40.0}


# ── 2026-12-12 review: no call on a stock is ever shown as a reason ──────────────────────

# A rating, a price target, a valuation verdict, a price prediction, an order: never a reason.
_REFUSED_HEADLINES = [
    "Jefferies upgrades Intel to Buy, sees 40% upside",
    "Intel stock is a strong buy after earnings",
    "Intel price target raised to $40 at Citi",
    "Sell Intel before it is too late",
    "Intel shares will double by 2027",
    "Better Buy: AMD vs. Nvidia",
    "Why Nvidia Stock Is a Buy Right Now",
    "CoreWeave upgraded to Outperform at Mizuho",
    "Plug Power downgraded to Underperform by BofA",
    "Salesforce rated Buy in new coverage at Citi",
    "Morgan Stanley upgrades Intel to Overweight from Equal-Weight",
    "Apple downgraded to Hold at Barclays",
    "Goldman lifts Apple to Buy",
    "Wells Fargo cuts Nike to Underweight",
    "Analyst says CoreWeave could fall 50%",
    "Netflix could rise another 30%",
    "Tesla could skyrocket next year",
    "Nvidia is poised to soar",
    "Is Nvidia undervalued?",
    "Nvidia: Buy, Sell, or Hold?",
    "3 top stocks to buy in December",
    "Buy the dip in Tesla",
    "Add Nvidia on weakness",
    "Avoid Intel, says strategist",
    "Short Tesla, says hedge fund",
    "Load up on Apple",
    "Don't buy Intel yet",
    "Nvidia earnings: buy the stock before the report",
    # 2026-12-12 re-review: a rating kept, started or given with no "to" / "at", a rating named
    # as one, a quant rank, a call as a verdict, a price target, a price to be reached, a
    # cheap / dear verdict, a first-person trade, a law firm's solicitation.
    "Citi reiterates Buy on Nvidia after data-center results",
    "BofA reiterates Underperform on Intel",
    "Citi Maintains Buy Rating on Nvidia",
    "Analyst Reiterates Outperform Rating on Apple",
    "Needham Reiterates Buy on Nvidia",
    "Analyst Maintains Hold Rating on Intel",
    "Analysts reiterate Buy ratings on Nvidia after record quarter",
    "Bank of America initiates Nvidia with Buy rating",
    "Nvidia gets Outperform rating from Bernstein",
    "Nvidia (NVDA) Earns Buy Rating From Analysts",
    "Intel (INTC) is a Zacks Rank #5 (Strong Sell)",
    "Nvidia carries a Zacks Rank #2",
    "AMD: Strong Buy On AI Momentum",
    "This AI Stock Is a Screaming Buy Right Now",
    "Goldman Sachs Says Buy Nvidia",
    "Intel: Time To Sell",
    "3 reasons to sell Intel now",
    "Why I'm loading up on Tesla",
    "Why I’m buying Nvidia",
    "We're buying more Nvidia",
    "Wedbush sets $500 target on Tesla",
    "Nvidia stock could hit $200",
    "Tesla stock to reach $500, says Wedbush",
    "Apple stock looks cheap",
    "Tesla stock is overpriced",
    "Intel Downgraded to Sell at Citi: Time to Exit?",
    "If You Lost Money on Intel, Contact the Rosen Law Firm",
    "Shareholders who lost money in SMCI should contact Bragar Eagel & Squire LLP",
    # Live 2026-12-12 (offered for ACHR, CRWV and INTC before this fix).
    "Jim Cramer Is Bullish on CoreWeave Stock and Bearish on Archer Aviation",
    "Prediction: Archer Aviation Will Crush the S&P 500 in the Second Half of 2028",
    "The CoreWeave panic is overdone. Here's why",
    "Prediction: This AI Stock Will Be a Household Name by 2030",
    "Archer Aviation Will Crush the S&P 500 Next Year",
    "Salesforce: The Sell-Off Has Gone Too Far Again (Rating Upgrade)",
    "Salesforce's sell-off has gone too far",
    "Salesforce: Strong Quarter, Cheap Multiple (Rating Downgrade)",
    "CRM Investors Have Opportunity to Join Salesforce, Inc. Fraud Investigation with SBS Law",
    "Intel's 45% Drop Over 3 Months: Why One Analyst Still Sees 145% Gains Within a Year",
    "Analyst sees 30% upside for Nvidia",
    "ROSEN, SKILLED TRIAL ATTORNEYS, Encourages Intel Corporation Investors to Secure Counsel "
    "Before Important Deadline",
]
# Real causes the filter must let through: a company named Best Buy, an index's members, a deal
# ("to buy", "to sell"), a central bank's "hold", a downgrade naming no rating, a company's own
# outlook, a short seller as a noun, a noun that looks like an order ("Hedge funds", "Cut in").
_SHOWN_HEADLINES = [
    "Best Buy Stock Sinks After Weak Holiday Guidance",
    "Nvidia drags S&P 500 stocks lower after export curbs",
    "Dow 30 stocks rally on rate-cut hopes",
    "Salesforce agrees to buy Informatica for $8 billion",
    "Intel to sell stake in Mobileye",
    "Amazon to buy back $10 billion of stock",
    "Fed cuts rates, signals hold",
    "Fed keeps rates on hold",
    "Morgan Stanley downgrades Intel; shares fall 6%",
    "Apple expects iPhone sales to rise next quarter",
    "Tesla shares fall after Musk says sales will slow",
    "Michael Burry discloses bet against CoreWeave and NVIDIA",
    "Hedge funds trim positions as rates rise",
    "Intel trims jobs in restructuring",
    "Short sellers pile into Tesla",
    "Short interest in GameStop climbs",
    "Exit of CEO weighs on Intel",
    "Cut in rates lifts banks",
    "Shift in demand hits Nike",
    "Buyout talks lift Peloton",
    "Sell-off deepens in chip stocks",
    "Hold-ups at ports hit retailers",
    "Oracle raises full-year outlook",
    "Microsoft raises dividend by 10%",
    "Tesla recalls 200,000 vehicles",
    # 2026-12-12 re-review: an auditor that is an LLP, a company's own loss, a list that states
    # a move AND its cause, a verb that only looks like a rating action.
    "Super Micro shares plunge after Ernst & Young LLP resigns as auditor",
    "Rivian lost money on every vehicle it sold last quarter",
    "Nvidia, AMD among 5 chip stocks hit by new China export curbs",
    "Tesla leads 10 EV stocks lower after tax credit ends",
    "Top AI stocks slide after DeepSeek unveils cheap model",
    "Apple maintains its hold on the smartphone market",
    "Apple gets buy-in from regulators for app store changes",
    "Intel starts selling new chips in Europe",
    "Strong sell-off hits chip stocks",
    "Moody's cuts Intel's credit rating",
    "Intel to hold investor day in March",
    "Nvidia earns record revenue on AI demand",
    "Bitcoin hits record above $100,000",
    "Boeing put on hold by FAA",
    "Shell to sell its stake in Nigerian unit",
    "Nvidia stock falls as China probes antitrust",
    "Merger gets put on hold by regulators",
    "Boeing gets 737 production on hold",
    "Funds loading up on Nvidia ahead of earnings",
    "Bearish bets pile up on Tesla before deliveries",
    "Analysts predict record holiday sales for Amazon",
    "Archer Receives Design Organization Approval from the UAE's Aviation Regulator",
    "Intel Stocks Fall 4.90% in Chip Rout With No Company News Behind It",
    "Moody's credit rating upgrade lifts Ford shares",
    "SEC opens fraud investigation into Super Micro; shares sink",
    "Nvidia sees 20% revenue growth next quarter; shares rise",
    "Intel sees 3% drop in revenue next quarter",
    "Walmart sees 5% rise in quarterly sales",
    "Costco sees 4% gains in comparable sales",
]


@pytest.mark.parametrize("text", _REFUSED_HEADLINES)
def test_a_call_on_a_stock_is_never_a_reason(text):
    assert f.headline_refused(text) is not None, text


@pytest.mark.parametrize("text", _SHOWN_HEADLINES)
def test_a_real_cause_is_never_refused(text):
    assert f.headline_refused(text) is None, (text, f.headline_refused(text))


@pytest.mark.parametrize("value", [None, "", "   ", 3, b"Nvidia rises"])
def test_only_text_can_be_a_reason(value):
    assert f.headline_refused(value) is not None


def test_a_refused_headline_is_never_offered():
    arts = [_article("Morgan Stanley upgrades Apple to Overweight", "2026-12-09T15:00:00Z"),
            _article("Apple rises on services growth", "2026-12-08T15:00:00Z")]
    assert [i.headline for i in f.news_items(arts, _WIN)] == ["Apple rises on services growth"]


def test_a_rating_card_is_never_a_reason():
    assert f.card_reason(_card(headline="Nvidia downgraded to Sell at Citi"), sign=-1,
                         window=_WIN) is None
    assert f.card_reason(_card(), sign=-1, window=_WIN) == "Nvidia slid after a supplier warning"


def _aapl(articles):
    reasons = dict(_reasons(), AAPL=f.MoverReason(articles=articles))
    return next(m for m in _facts(reasons=reasons).movers if m.ticker == "AAPL")


def test_a_withheld_rating_headline_never_reads_as_no_news_found():
    """The downgrade may BE the cause: the row says nothing rather than "No news found"."""
    m = _aapl([_article("Morgan Stanley upgrades Apple to Overweight", "2026-12-09T15:00:00Z")])
    assert m.news == () and m.news_cut is True
    assert m.detail(None) is None and m.detail("") is None
    assert m.reason_is_ai(None) is False and m.reason_is_ai("") is False


def test_a_question_or_an_ad_withholds_nothing():
    m = _aapl([_article("Is Apple a buy now?", "2026-12-09T15:00:00Z"),
               _article("Investor alert: law firm investigates Apple", "2026-12-09T16:00:00Z")])
    assert f.news_withheld([_article("Is Apple a buy now?", "2026-12-09T15:00:00Z")], _WIN) is False
    assert m.news_cut is False and m.detail("") == f.NO_REASON_TEXT


def test_a_rating_headline_outside_the_week_withholds_nothing():
    arts = [_article("Apple downgraded to Sell at Citi", "2026-11-20T15:00:00Z")]
    assert f.news_withheld(arts, _WIN) is False


def test_a_cut_off_read_never_says_none_of_its_headlines_explains_the_move():
    """A full page that stops short of Monday may have missed the cause: "" picks no line."""
    page = [_article(f"Apple story {i}", "2026-12-10T15:00:00Z") for i in range(f.NEWS_READ_LIMIT)]
    m = _aapl(page)
    assert m.news and m.news_cut is True
    assert m.detail("") is None
    assert m.detail("Rose on a services story.") == "Rose on a services story."
    whole = _aapl(page[:3])
    assert whole.news_cut is False and whole.detail("") == f.NO_REASON_TEXT


def test_a_reason_is_ai_only_when_the_line_shown_is_cay_ais():
    """2026-12-12 re-review: the label follows the line SHOWN (`_assemble`), so the facts
    section carries none, and `reason_is_ai` answers per pick."""
    facts = _facts()                                             # NVDA has an Updates card
    assert facts.sections[SECTION_MOVERS].ai_label is None
    by = {m.ticker: m for m in facts.movers}
    assert by["NVDA"].reason_is_ai(None) is False                # a source, never shown as is
    assert by["NVDA"].reason_is_ai("Fell after a supplier warning.") is True
    news = f.ShownMover("M2", "AAPL", -3.0, news=(("A1", f.NewsItem("Apple slid after a recall",
                                                                   date(2026, 12, 9))),))
    assert news.reason_is_ai("Fell after a recall.") is True
    assert news.reason_is_ai("") is False                        # code's "No news found"
    assert news.reason_is_ai(None) is False                      # no accepted line: no line
    assert f.ShownMover("M3", "MSFT", 0.04, card_text="Microsoft rose").reason_is_ai("Rose.") is False


# ── 2026-12-12 review: an earlier summary without points is not the first ────────────────


def test_an_earlier_summary_without_points_is_no_points_never_first():
    changes = f.snapshot_changes(_snap(), None, had_earlier=True)
    assert {c.state for c in changes} == {f.STATE_NO_POINTS}
    facts = _facts(baseline=None, had_earlier=True)
    rows = facts.sections["snapshots"].rows
    assert {r.detail for r in rows} == {"No earlier rating to compare"}
    assert {c.state for c in f.snapshot_changes(_snap(), None)} == {f.STATE_FIRST}


def test_a_failed_baseline_read_wins_over_had_earlier():
    facts = _facts(baseline=None, baseline_failed=True, had_earlier=True)
    assert {c.state for c in facts.changes} == {f.STATE_NO_BASELINE}


def test_a_weight_shift_driver_is_the_largest_one_not_the_first():
    then_w = {"JNJ": 60.0, "NVDA": 10.0, "AAPL": 30.0}
    now_w = {"JNJ": 50.0, "NVDA": 30.0, "AAPL": 20.0}
    ratings = {"JNJ": 2, "NVDA": 5, "AAPL": 2}
    then = f.parse_stored(f.stored_snapshot(f.read_snapshot(
        _weighted("growth", ratings, then_w), list(then_w))), "2026-W49")
    now = f.read_snapshot(_weighted("growth", ratings, now_w), list(now_w))
    (c,) = [c for c in f.snapshot_changes(now, then) if c.key == "growth"]
    assert c.state == "up" and (c.then_level, c.now_level) == (2, 3)
    # JNJ (listed first, largest weight) shifted 0.03 points; NVDA 0.54.
    assert [(d.kind, d.ticker, d.larger) for d in c.drivers] == [(f.DRIVER_WEIGHT, "NVDA", True)]


# ── 2026-12-12 re-review: "No news found" only when every reading of the week was offered ──


def test_a_law_firm_ad_is_its_own_refusal_and_withholds_nothing():
    ad = "If You Lost Money on Intel after shares plunged, Contact the Rosen Law Firm"
    assert f.headline_refused(ad) == "ad"
    assert f.news_withheld([_article(ad, "2026-12-09T15:00:00Z")], _WIN) is False


@pytest.mark.parametrize("headline, withheld", [
    ("Intel Downgraded to Sell at Citi: Time to Exit?", True),       # a call asked as a question
    ("Intel plunges after weak guidance: is the turnaround over?", True),   # a cause asked
    ("Citi reiterates Buy on Intel", True),
    ("Intel price target cut to $20 at BofA", True),
    ("Is Intel a buy now?", False),                                  # an opinion, no event
    ("3 reasons to sell Intel now", False),
    ("Intel stock looks cheap", False),
    ("3 Stocks That Can Double", False),
])
def test_a_refused_headline_withholds_only_when_it_reports_an_event(headline, withheld):
    assert f.headline_refused(headline) is not None
    assert f.news_withheld([_article(headline, "2026-12-09T15:00:00Z")], _WIN) is withheld


def test_news_items_spread_over_the_week_so_an_early_cause_is_offered():
    monday = _article("Intel slides after it delays its new chip", "2026-12-08T15:00:00Z")
    thursday = [_article(f"Intel commentary {i}", f"2026-12-11T1{i}:00:00Z") for i in range(8)]
    items = f.news_items(thursday + [monday], _WIN)
    assert len(items) == f.NEWS_PER_MOVER
    assert "Intel slides after it delays its new chip" in [i.headline for i in items]
    # Still newest first: five Thursday stories (the newest five), then Monday's.
    assert [i.headline for i in items] == [f"Intel commentary {i}" for i in (7, 6, 5, 4, 3)] + [
        "Intel slides after it delays its new chip"]
    whens = [i.day for i in items]
    assert whens == sorted(whens, reverse=True)


def test_news_items_take_each_days_newest_first_round_by_round():
    days = {8: 3, 9: 3, 10: 3}                    # three stories on each of three days
    arts = [_article(f"Story {d}-{k}", f"2026-12-{d:02d}T1{k}:00:00Z")
            for d, n in days.items() for k in range(n)]
    got = [i.headline for i in f.news_items(arts, _WIN)]
    assert sorted(got) == sorted(["Story 10-2", "Story 10-1", "Story 9-2", "Story 9-1",
                                  "Story 8-2", "Story 8-1"])
    assert got == ["Story 10-2", "Story 10-1", "Story 9-2", "Story 9-1", "Story 8-2", "Story 8-1"]


def test_news_left_out_counts_only_a_usable_headline_not_offered():
    six = [_article(f"Apple story {i}", "2026-12-09T15:00:00Z") for i in range(f.NEWS_PER_MOVER)]
    assert f.news_left_out(six, _WIN) is False
    assert f.news_left_out(six + [_article("Apple story extra", "2026-12-08T15:00:00Z")], _WIN) is True
    too_long = _article("Apple " + "x" * f.HEADLINE_MAX_CHARS, "2026-12-09T15:00:00Z")
    assert f.news_left_out([too_long], _WIN) is True
    # Not left out: refused, a repeat, outside the week, no text at all.
    assert f.news_left_out(six + [_article("Is Apple a buy now?", "2026-12-09T15:00:00Z")], _WIN) is False
    assert f.news_left_out(six + [_article("apple STORY 1", "2026-12-09T15:00:00Z")], _WIN) is False
    assert f.news_left_out(six + [_article("Apple old story", "2026-11-20T15:00:00Z")], _WIN) is False
    assert f.news_left_out(six + [_article(None, "2026-12-09T15:00:00Z"),
                                  _article("   ", "2026-12-09T15:00:00Z"),
                                  _article(7, "2026-12-09T15:00:00Z")], _WIN) is False
    assert f.news_left_out(None, _WIN) is False and f.news_left_out(six, None) is False


def test_a_headline_not_offered_never_reads_as_no_news_found():
    seven = [_article(f"Apple story {i}", "2026-12-09T15:00:00Z") for i in range(f.NEWS_PER_MOVER + 1)]
    m = _aapl(seven)
    assert len(m.news) == f.NEWS_PER_MOVER and m.news_cut is True
    assert m.detail("") is None
    long_only = _aapl([_article("Apple " + "x" * f.HEADLINE_MAX_CHARS, "2026-12-09T15:00:00Z")])
    assert long_only.news == () and long_only.news_cut is True and long_only.detail("") is None


def test_card_withheld_only_for_this_moves_own_card():
    refused = "Nvidia slid after Citi cut its rating to Sell"
    assert f.headline_refused(refused) is not None
    assert f.card_withheld(_card(headline=refused), sign=-1, window=_WIN) is True
    assert f.card_withheld(_card(headline="Nvidia " + "x" * f.HEADLINE_MAX_CHARS), sign=-1,
                           window=_WIN) is True
    assert f.card_withheld(_card(), sign=-1, window=_WIN) is False          # shown, not withheld
    # Not this move's card: wrong direction, outside the week, web-fed, not a move, no card.
    assert f.card_withheld(_card(headline=refused), sign=1, window=_WIN) is False
    assert f.card_withheld(_card(headline=refused, generated_at="2026-11-20T18:00:00Z"),
                           sign=-1, window=_WIN) is False
    assert f.card_withheld(_card(headline=refused, web_assisted=True), sign=-1, window=_WIN) is False
    assert f.card_withheld(_card(headline=refused, move={"kind": "none"}), sign=-1,
                           window=_WIN) is False
    assert f.card_withheld(None, sign=-1, window=_WIN) is False
    assert f.card_withheld(_card(headline=refused), sign=-1, window=None) is False
    assert f.card_withheld(_card(headline=refused), sign=0, window=_WIN) is False


def test_a_withheld_card_never_reads_as_no_news_found():
    reasons = dict(_reasons(), AAPL=f.MoverReason(articles=[], card_withheld=True))
    m = next(x for x in _facts(reasons=reasons).movers if x.ticker == "AAPL")
    assert m.news == () and m.news_cut is True and m.detail("") is None and m.detail(None) is None
    news = [_article("Apple rises on services growth", "2026-12-09T15:00:00Z")]
    reasons = dict(_reasons(), AAPL=f.MoverReason(articles=news, card_withheld=True))
    m = next(x for x in _facts(reasons=reasons).movers if x.ticker == "AAPL")
    assert m.news_cut is True and m.detail("") is None
    assert m.detail("Rose on services growth.") == "Rose on services growth."


# ── 2026-12-12 live check: the mover's own move first ───────────────────────────────────


@pytest.mark.parametrize("headline, sign, reports", [
    ("CoreWeave shares tumble after Nvidia warns neoclouds", -1, True),
    ("CoreWeave shares tumble after Nvidia warns neoclouds", 1, False),
    ("Nvidia jumps on record data-center sales", 1, True),
    ("Intel beats estimates but shares fall on weak outlook", -1, True),
    ("Intel beats estimates but shares fall on weak outlook", 1, False),
    ("Stocks fall, then rise into the close", -1, False),          # both ways: neither
    ("Archer receives approval from the UAE regulator", -1, False),
    ("Archer receives approval from the UAE regulator", 1, False),
    ("Nvidia jumps on record data-center sales", 0, False),
])
def test_reports_move_reads_one_direction_only(headline, sign, reports):
    assert f.reports_move(headline, sign) is reports


def test_a_same_direction_move_headline_is_offered_before_newer_commentary():
    # The cause is the OLDEST story of a crowded day: the spread alone never reaches it.
    cause = _article("CoreWeave shares tumble after Nvidia warns neoclouds", "2026-12-09T09:00:00Z")
    chatter = [_article(f"CoreWeave commentary {d}-{k}", f"2026-12-{d:02d}T1{k}:00:00Z")
               for d in (9, 10, 11) for k in range(3)]
    assert "CoreWeave shares tumble after Nvidia warns neoclouds" not in [
        i.headline for i in f.news_items(chatter + [cause], _WIN)]
    down = [i.headline for i in f.news_items(chatter + [cause], _WIN, -1)]
    assert "CoreWeave shares tumble after Nvidia warns neoclouds" in down
    assert len(down) == f.NEWS_PER_MOVER
    whens = [i.day for i in f.news_items(chatter + [cause], _WIN, -1)]
    assert whens == sorted(whens, reverse=True)                      # still newest first
    # For a RISE it is not the mover's move: the spread decides (Thursday to Tuesday first).
    up = [i.headline for i in f.news_items(chatter + [cause], _WIN, 1)]
    assert "CoreWeave shares tumble after Nvidia warns neoclouds" not in up
    assert up == [i.headline for i in f.news_items(chatter + [cause], _WIN)]


def test_the_shown_movers_get_their_own_move_offered_first():
    chatter = [_article(f"Apple commentary {d}-{k}", f"2026-12-{d:02d}T1{k}:00:00Z")
               for d in (9, 10, 11) for k in range(3)]
    cause = _article("Apple shares rise after services revenue record", "2026-12-09T09:00:00Z")
    assert cause["headline"] not in [i.headline for i in f.news_items(chatter + [cause], _WIN)]
    m = _aapl(chatter + [cause])                                    # AAPL rose this week
    assert "Apple shares rise after services revenue record" in [i.headline for _, i in m.news]


# ── 2026-12-13 "Top Movers": written reasons, a summary, sector context ──────────────────


def test_the_section_is_top_movers_and_the_label_is_insight():
    assert f.SECTION_TITLES[SECTION_MOVERS] == "Top Movers"
    assert f.AI_LABEL == "Insight"
    assert not hasattr(f, "MOVERS_AI_LABEL") and not hasattr(f, "INSIGHT_AI_LABEL")
    assert f.ANSWER_FIELDS == ("summary", "insight", "reasons")
    assert _facts().sections[SECTION_MOVERS].title == "Top Movers"


@pytest.mark.parametrize("raw, want", [
    (None, ""), (42, ""), ("", ""), ("x", ""),            # not usable text: nothing
    ("Shares fell\n\ton a\x00 warning.", "Shares fell on a warning."),
])
def test_a_snippet_is_cleaned_text_or_nothing(raw, want):
    assert f.snippet(raw) == want


@pytest.mark.parametrize("raw, outlet, want", [
    # Wire credits, bylines and reporting notes go: the outlet is the credit's, not the news's.
    ("NEW YORK, Dec 9 (Reuters) - Nvidia shares fell after a supplier warning.", "Reuters",
     "Nvidia shares fell after a supplier warning."),
    ("(Reuters) -- Nvidia shares fell after a supplier warning.", None,
     "Nvidia shares fell after a supplier warning."),
    ("By Jane Doe and John Roe | Nvidia shares fell after a supplier warning.", None,
     "Nvidia shares fell after a supplier warning."),
    ("Nvidia fell after a supplier warning. (Reporting by Jane Doe; Editing by Bob Roe)", None,
     "Nvidia fell after a supplier warning."),
    ("Electrek — Tesla recalled cars after a software fault.", "Electrek",
     "Tesla recalled cars after a software fault."),
    # A sentence a headline could not carry, or a question, goes; the rest stays.
    ("Nvidia fell after a supplier warning. Is it a buy now? Analysts set a $90 price target.",
     None, "Nvidia fell after a supplier warning."),
    ("Is Nvidia a buy now?", None, ""),
    # A question a headline could carry is still no fact (the "?" screen on its own).
    ("Nvidia fell after a supplier warning. Will chip demand recover soon?", None,
     "Nvidia fell after a supplier warning."),
    ("Top 5 stocks to buy this week. Nvidia fell after a supplier warning.", None,
     "Nvidia fell after a supplier warning."),
    # Honest twins: an outlet named BY the news stays, a plain sentence stays, case is kept.
    ("Barron's says Nvidia fell after a supplier warning.", "Reuters",
     "Barron's says Nvidia fell after a supplier warning."),
    ("Reuters reported that Nvidia fell.", None, "Reuters reported that Nvidia fell."),
    ("Shares fell on a warning. Margins narrowed.", None, "Shares fell on a warning. Margins narrowed."),
])
def test_a_snippet_loses_credits_and_any_sentence_a_headline_could_not_carry(raw, outlet, want):
    assert f.snippet(raw, outlet) == want


def test_news_candidates_strip_the_articles_own_outlet_from_its_snippet():
    art = {**_article("Tesla recalls cars", "2026-12-09T15:00:00Z", "Electrek"),
           "summary": "Electrek — Tesla recalled cars after a software fault."}
    (item,) = f.news_items([art], _WIN)
    assert item.summary == "Tesla recalled cars after a software fault."


@pytest.mark.parametrize("pct, sign", [
    (0.0, 0), (0.99, 0), (-0.99, 0), (f.SECTOR_CONTEXT_MIN_PCT, 1),
    (-f.SECTOR_CONTEXT_MIN_PCT, -1), (12.0, 1), (-30.0, -1),
])
def test_a_context_group_is_flat_under_the_sector_line_bar(pct, sign):
    assert f.group_sign(pct) == sign


def test_context_directions_name_every_holding_and_group_with_a_figure():
    from app.services import portfolio_digest_writing as w
    moves = [f.WeeklyMove("NVDA", -4.31, f.SOURCE_FMP),
             f.WeeklyMove("JNJ", None, reason=f.REASON_NO_BARS),        # no figure: absent
             f.WeeklyMove("AAPL", 0.004, f.SOURCE_FMP),                  # shown as 0.0 %: flat
             "junk"]
    got = f.context_directions({"SPY": 0.4, "XLK": -2.1, "BTCUSD": 7.5, "ZZZ": 3.0,
                                "XLV": None, "XLE": "x"}, moves)
    assert got == {"NVDA": -1, "AAPL": 0, w.GROUP_MARKET: 0, w.GROUP_PREFIX + "Technology": -1,
                   w.GROUP_CRYPTO: 1}
    assert f.context_directions({}, []) == {}
    # Every sector fund maps to a group key the writing module's patterns know.
    for sector, fund in f.SECTOR_FUNDS.items():
        key = f.context_directions({fund: -3.0}, [])
        assert key == {w.GROUP_PREFIX + sector: -1}
        assert w.GROUP_PREFIX + sector in dict(w._GROUP_PATTERNS), sector
        assert f.group_name(w.GROUP_PREFIX + sector) == f.SECTOR_PLAIN[sector]


def test_group_names_are_the_context_lines_names():
    from app.services import portfolio_digest_writing as w
    assert f.group_name(w.GROUP_MARKET) == f.MARKET_NAME
    assert f.group_name(w.GROUP_CRYPTO) == f.CRYPTO_PROXY_NAME
    assert f.group_name(w.GROUP_PREFIX + "Technology") == "Technology stocks"
    assert f.group_name("NVDA") is None and f.group_name(w.GROUP_PREFIX + "Nope") is None
    assert f.group_name(None) is None


def test_build_facts_carries_the_directions():
    facts = _facts(context={"SPY": -0.5, "XLK": -2.1})
    from app.services import portfolio_digest_writing as w
    assert facts.directions["NVDA"] == -1 and facts.directions["AAPL"] == 1
    assert facts.directions[w.GROUP_MARKET] == 0 and facts.directions["group:Technology"] == -1
    assert "JNJ" not in facts.directions
    assert _facts().directions.get(w.GROUP_MARKET) is None              # no context: no group


def test_a_long_snippet_is_cut_at_a_word_never_mid_word():
    text = ("word " * 200).strip()
    out = f.snippet(text)
    assert out.endswith(" …") and len(out) <= f.SNIPPET_MAX_CHARS + 2
    assert out[:-2].split(" ")[-1] == "word"              # whole words only
    one = "x" * 1000                                       # no space at all: a hard cut
    assert f.snippet(one) == "x" * f.SNIPPET_MAX_CHARS + " …"


def test_news_items_keep_the_snippet_beside_the_headline():
    art = {**_article("Apple rises on services growth", "2026-12-09T15:00:00Z", "Reuters"),
           "summary": "Apple gained after services revenue grew."}
    (item,) = f.news_items([art], _WIN)
    assert item.summary == "Apple gained after services revenue grew." and item.source == "Reuters"


def test_card_points_are_clean_unrefused_and_capped():
    card = {"bullets": ["Orders slowed at a key supplier.", "  ", None, 7,
                        "Analysts cut their price target to $90.",      # refused: a target
                        "Orders slowed at a key supplier.",             # repeated
                        "Margins narrowed.", "Guidance was lowered.", "Costs rose.", "Fifth."]}
    assert f.card_points(card) == ("Orders slowed at a key supplier.", "Margins narrowed.",
                                   "Guidance was lowered.", "Costs rose.")
    assert f.card_points({"bullets": "one string"}) == () and f.card_points(None) == ()
    assert f.card_points({}) == ()


def test_holding_sectors_name_stocks_and_coins_and_skip_the_rest():
    assert f.holding_sectors(_insights()) == {
        "NVDA": "Technology", "AAPL": "Technology", "JNJ": "Healthcare", "BTCUSD": "Crypto"}
    odd = _insights(holdings=[SimpleNamespace(ticker="X", sector="Made Up"),
                              SimpleNamespace(ticker="bad ticker!", sector="Technology"),
                              SimpleNamespace(ticker="Y", sector=7), {"ticker": "Z"}])
    assert f.holding_sectors(odd) == {}
    assert f.holding_sectors(SimpleNamespace(holdings=None)) == {}


def test_the_sector_funds_are_the_fmp_clients_and_every_one_has_plain_words():
    from app.integrations.fmp import FMPClient

    assert f.SECTOR_FUNDS == FMPClient._SECTOR_ETFS
    assert set(f.SECTOR_PLAIN) == set(f.SECTOR_FUNDS)
    for name in f.SECTOR_PLAIN.values():
        assert name.endswith(" stocks") and name[0].isupper()
    assert f.price_route(f.MARKET_FUND) == f.ROUTE_FMP
    assert all(f.price_route(t) == f.ROUTE_FMP for t in f.SECTOR_FUNDS.values())
    assert f.price_route(f.CRYPTO_PROXY) == f.ROUTE_COINGECKO


def test_the_context_symbols_are_the_market_each_sector_once_and_bitcoin_for_other_coins():
    sectors = {"NVDA": "Technology", "AAPL": "Technology", "JNJ": "Healthcare",
               "BTCUSD": "Crypto", "ETHUSD": "Crypto"}
    assert f.context_symbols(["NVDA", "AAPL", "JNJ"], sectors) == ["SPY", "XLK", "XLV"]
    assert f.context_symbols(["BTCUSD"], sectors) == ["SPY"]            # Bitcoin is itself
    assert f.context_symbols(["ETHUSD", "BTCUSD"], sectors) == ["SPY", "BTCUSD"]
    assert f.context_symbols(["GLD"], sectors) == ["SPY"]                # no sector: no fund
    assert f.context_symbols(["XLK"], {"XLK": "Technology"}) == ["SPY"]  # never its own proxy
    assert f.context_symbols([], sectors) == ["SPY"]


@pytest.mark.parametrize("ticker, pct, sector, ctx, want", [
    ("NVDA", -4.3, "Technology", {"XLK": -2.1}, "Technology stocks also fell this week."),
    ("AAPL", 1.2, "Technology", {"XLK": 1.0}, "Technology stocks also rose this week."),  # edge
    ("JNJ", -3.0, "Healthcare", {"XLV": -1.0}, "Healthcare stocks also fell this week."),
    ("AAPL", 1.2, "Technology", {"XLK": 0.99}, None),        # under the threshold
    ("AAPL", 1.2, "Technology", {"XLK": -2.0}, None),        # the other way
    ("AAPL", 1.2, "Technology", {}, None),                   # no figure
    ("AAPL", 1.2, "Technology", {"XLK": float("nan")}, None),
    ("AAPL", 1.2, "Technology", {"XLK": "2.0"}, None),       # not a number
    ("AAPL", 1.2, None, {"XLK": 2.0}, None),                 # no sector
    ("AAPL", 0.04, "Technology", {"XLK": 2.0}, None),        # a flat row (0.0% as shown)
    ("ETHUSD", -6.0, "Crypto", {"BTCUSD": -3.0}, "Bitcoin also fell this week."),
    ("BTCUSD", -6.0, "Crypto", {"BTCUSD": -6.0}, None),      # Bitcoin is never its own proxy
    ("XLK", -2.0, "Technology", {"XLK": -2.0}, None),        # the fund is never its own
    ("NVDA", -4.3, "Technology", None, None),
])
def test_the_sector_line(ticker, pct, sector, ctx, want):
    assert f.sector_line(ticker, pct, sector, ctx) == want


def test_the_context_payload_names_groups_and_holdings_never_weights():
    moves = _moves()
    payload, lines = f.context_payload({"SPY": 0.8, "XLK": -2.1, "BTCUSD": 7.5, "ZZZ": 3.0,
                                        "XLV": None}, moves, f.holding_sectors(_insights()))
    assert payload["groups"] == [
        # 2026-12-13 review: under SECTOR_CONTEXT_MIN_PCT a group is "flat" (was "up" at 0.8 %).
        {"name": f.MARKET_NAME, "direction": "flat", "weekly_change_pct": 0.8},
        {"name": "Technology stocks", "direction": "down", "weekly_change_pct": -2.1},
        {"name": "Bitcoin", "direction": "up", "weekly_change_pct": 7.5},
    ]
    assert payload["holdings"] == [
        {"ticker": "NVDA", "sector": "Technology", "direction": "down"},
        {"ticker": "AAPL", "sector": "Technology", "direction": "up"},
        {"ticker": "BTCUSD", "sector": "Crypto", "direction": "up"},
    ]                                                        # JNJ had no figure
    assert lines == (f"{f.MARKET_NAME} moved little this week.", "Technology stocks fell this week.",
                     "Bitcoin rose this week.", "NVDA is in the Technology sector.",
                     "AAPL is in the Technology sector.")
    assert "weight" not in json.dumps(payload)
    assert f.context_payload({}, [], {}) == ({"groups": [], "holdings": []}, ())


def test_build_facts_carries_the_context_and_the_sector_lines():
    facts = _facts(context={"SPY": -0.5, "XLK": -2.1})
    by = {m.ticker: m for m in facts.movers}
    assert by["NVDA"].sector_text == "Technology stocks also fell this week."
    assert by["AAPL"].sector_text is None                     # it rose: no line
    assert by["BTCUSD"].sector_text is None                   # Bitcoin itself
    assert facts.model_payload["context"]["groups"][1]["name"] == "Technology stocks"
    assert "Technology stocks fell this week." in facts.summary_sources()
    assert "Nvidia slid after a supplier warning" in facts.summary_sources()
    assert facts.complete is True


def test_a_failed_context_read_drops_the_context_and_marks_the_facts_incomplete():
    facts = _facts(context={"XLK": -2.1}, context_failed=True)
    assert all(m.sector_text is None for m in facts.movers)
    assert facts.model_payload["context"] == {"groups": [], "holdings": [
        {"ticker": "NVDA", "sector": "Technology", "direction": "down"},
        {"ticker": "AAPL", "sector": "Technology", "direction": "up"},
        {"ticker": "BTCUSD", "sector": "Crypto", "direction": "up"}]}
    assert facts.complete is False


def test_a_flat_mover_offers_no_source_even_with_a_card_or_news():
    item = f.NewsItem("Microsoft rose on cloud demand", date(2026, 12, 9))
    flat = f.ShownMover("M3", "MSFT", 0.04, card_text="Microsoft rose", card_points=("Cloud grew.",),
                        news=(("A1", item),))
    assert flat.sources() == () and flat.source_text("U1") is None


def test_the_card_source_carries_its_bullets_and_an_article_its_snippet():
    card = f.ShownMover("M2", "NVDA", -5.0, card_text="Nvidia slid after a supplier warning",
                        card_points=("A supplier cut its outlook.", "Chip stocks fell."))
    assert card.sources() == (("U1", "Nvidia slid after a supplier warning. A supplier cut its "
                                     "outlook. Chip stocks fell."),)
    item = f.NewsItem("Apple slid after a recall", date(2026, 12, 9), summary="The recall hit sales.")
    news = f.ShownMover("M1", "AAPL", -3.0, news=(("A1", item),))
    assert news.sources() == (("A1", "Apple slid after a recall. The recall hit sales."),)


def test_a_summary_needs_a_shown_mover_and_then_a_source_or_a_context_figure():
    none_read = {t: f.MoverReason(articles=[]) for t in ("NVDA", "AAPL", "BTCUSD")}
    assert _facts(moves=[], reasons={}, context={"SPY": 2.0}).has_summary_input is False
    no_sources = _facts(reasons=none_read)
    assert no_sources.movers and not no_sources.movers_to_pick
    assert no_sources.has_summary_input is False
    assert _facts(reasons=none_read, context={"XLK": -2.1}).has_summary_input is True
    assert _facts().has_summary_input is True                  # NVDA's card is a source


# ── Round 2 of the 2026-12-13 review: datelines, a withheld snippet event, a held proxy and the
#    names a source uses for a holding ────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw", [
    "NEW YORK, Dec. 9, 2025 /PRNewswire/ -- Acme said orders grew.",
    "TORONTO, Dec. 9, 2025 /CNW/ - Acme said orders grew.",
    "SAN JOSE, Calif., Dec. 9, 2025 (GLOBE NEWSWIRE) -- Acme said orders grew.",
    "--(BUSINESS WIRE)-- Acme said orders grew.",
    "Dec 9 (Reuters) - Acme said orders grew.",
])
def test_a_wire_dateline_is_stripped_from_a_snippet(raw):
    """S6: a press-release dateline carried the wire's name into the snippet."""
    assert f.snippet(raw, None) == "Acme said orders grew."


def test_a_ticker_in_parentheses_is_no_dateline():
    assert f.snippet("Apple (AAPL) said orders grew.", None) == "Apple (AAPL) said orders grew."


def test_a_snippet_sentence_held_back_for_reporting_an_event_counts_as_withheld_news():
    """S2: the dropped "Morgan Stanley downgraded Nvidia …" sentence left "No news found"."""
    raw = "Nvidia fell. Morgan Stanley downgraded Nvidia to sell, citing a $90 price target."
    assert f._screen_snippet(raw, None) == ("Nvidia fell.", True)
    art = {**_article("Nvidia fell on chip worries", "2026-12-09T15:00:00Z"), "summary": raw}
    assert f.news_withheld([art], _WIN) is True
    # A dropped sentence that reports no event (a question, an ad) does not count.
    art_q = {**art, "summary": "Nvidia fell. Is it a buy now?"}
    assert f._screen_snippet(art_q["summary"], None) == ("Nvidia fell.", False)
    assert f.news_withheld([art_q], _WIN) is False
    # Outside the window nothing counts.
    old = {**art, "published_at": "2026-11-01T15:00:00Z"}
    assert f.news_withheld([old], _WIN) is False


def test_a_held_proxy_takes_the_holdings_direction():
    """S5: BTCUSD held beside ETHUSD: Bitcoin's context row said "flat" (−0.2 %) beside a green
    BTCUSD row, and a held proxy the context did not read was never checked."""
    moves = [f.WeeklyMove("BTCUSD", 3.0, f.SOURCE_COINGECKO),
             f.WeeklyMove("ETHUSD", 4.0, f.SOURCE_COINGECKO)]
    assert f._group_signs({"BTCUSD": -0.2}, moves) == [("BTCUSD", -0.2, 1)]
    payload, _ = f.context_payload({"BTCUSD": -0.2}, moves, {"BTCUSD": "Crypto", "ETHUSD": "Crypto"})
    assert payload["groups"] == [{"name": "Bitcoin", "direction": "up", "weekly_change_pct": -0.2}]
    # Not read: the check still knows Bitcoin rose; the payload carries no group (a failed read
    # drops all context).
    assert f._group_signs({}, moves) == []
    assert f._group_signs({}, moves, add_held=True) == [("BTCUSD", 3.0, 1)]
    assert f.context_directions({}, moves)["group:crypto"] == 1
    payload, _ = f.context_payload({}, moves, {"BTCUSD": "Crypto", "ETHUSD": "Crypto"})
    assert payload["groups"] == []
    # An unheld proxy keeps its own figure.
    assert f._group_signs({"BTCUSD": -2.0}, moves[1:]) == [("BTCUSD", -2.0, -1)]


def _named(i, ticker, pct, text, sector="Technology"):
    return f.ShownMover(i, ticker, pct, card_text=text, sector=sector)


@pytest.mark.parametrize("name, ticker, want", [
    ("NVIDIA Corporation", "NVDA", ("NVIDIA",)),
    ("Oracle Corporation", "ORCL", ("Oracle",)),
    ("Salesforce, Inc.", "CRM", ("Salesforce",)),
    ("Exxon Mobil Corporation", "XOM", ("Exxon Mobil", "Exxon")),
    ("Ford Motor Company", "F", ("Ford Motor", "Ford")),
    ("AT&T Inc.", "T", ("AT&T",)),
    ("T-Mobile US, Inc.", "TMUS", ("T-Mobile US", "T-Mobile")),
    ("Alphabet Inc.", "GOOGL", ("Alphabet",)),
    ("Alibaba Group Holding Limited", "BABA", ("Alibaba",)),
    ("The Walt Disney Company", "DIS", ("Walt Disney",)),        # "Walt" alone is generic
    ("Advanced Micro Devices, Inc.", "AMD", ("Advanced Micro Devices",)),
    ("Berkshire Hathaway Inc.", "BRK-B", ("Berkshire Hathaway", "Berkshire")),
    ("Meta Platforms, Inc.", "META", ("Meta Platforms",)),     # "Meta" alone is the ticker
    ("NVDA", "NVDA", ()),                                      # the insights' ticker fallback
    ("", "X", ()), (None, "X", ()),
])
def test_company_aliases(name, ticker, want):
    assert f.company_aliases(name, ticker) == want


def test_holding_names_come_from_the_holdings_company_names():
    ins = _insights()
    ins.holdings.append(SimpleNamespace(ticker="ETHUSD", status="scored", weight=1.0,
                                        sector=None, size=None, company_name="Ethereum USD"))
    ins.holdings.append(SimpleNamespace(ticker="DOGEUSD", status="scored", weight=1.0,
                                        sector=None, size=None, company_name="Dogecoin USD"))
    names = f.holding_names(ins)
    assert names["NVDA"] == ("NVIDIA",) and names["AAPL"] == ("Apple",)
    assert names["JNJ"] == ("Johnson & Johnson", "Johnson")
    # A coin: its curated names only, never the bare symbol ("DOGE" is also an agency).
    assert names["ETHUSD"] == ("Ether", "Ethereum") and names["DOGEUSD"] == ("Dogecoin",)
    assert "BTCUSD" not in names and "GLD" not in names       # Bitcoin is the crypto group


def _named(i, ticker, pct, text="", sector="Technology"):
    return f.ShownMover(i, ticker, pct, card_text=text or None, sector=sector)


def test_a_holdings_name_carries_its_direction():
    """S1: "Nvidia rose …" passed over a red NVDA row; only tickers were checked."""
    shown = [_named("M1", "CRWV", -15.0), _named("M2", "CRM", 4.0), _named("M3", "NVDA", 0.0),
             _named("M4", "ETHUSD", 5.0, sector="Crypto")]
    names = {"CRWV": ("CoreWeave",), "CRM": ("Salesforce",), "NVDA": ("NVIDIA",),
             "ETHUSD": ("Ether", "Ethereum"), "ORCL": ("Oracle",)}
    assert f.holding_aliases(shown, ["CRWV", "CRM", "NVDA", "ETHUSD", "ORCL"], names) == {
        "name:coreweave": -1, "name:salesforce": 1,
        "name:nvidia": 0,                     # a flat stock keeps its name, flat
        "name:ether": 1, "name:ethereum": 1,
    }                                         # ORCL is not shown: no direction


@pytest.mark.parametrize("shown, held, names, want", [
    # Two holdings of one company that moved the same way keep the name (round 3: GOOG and
    # GOOGL both "Alphabet" were dropped, so "Alphabet rose" passed over two red rows).
    ([_named("M1", "GOOGL", -4.0), _named("M2", "GOOG", -4.1)], ["GOOGL", "GOOG"],
     {"GOOGL": ("Alphabet",), "GOOG": ("Alphabet",)}, {"name:alphabet": -1}),
    # … and drop it when they moved apart.
    ([_named("M1", "AAA", -3.0), _named("M2", "BBB", 2.0)], ["AAA", "BBB"],
     {"AAA": ("Acme",), "BBB": ("Acme",)}, {}),
    # A name that spells a held ticker, in any case, is that holding's ("Arm" is ARM's).
    ([_named("M1", "SFTBY", -3.0)], ["SFTBY", "ARM"], {"SFTBY": ("Arm",)}, {}),
    # A sector group's name is never a holding's.
    ([_named("M1", "XLU", -3.0)], ["XLU"], {"XLU": ("Utilities",)}, {}),
    # Another company in a mover's headline is never its name (round 3: "OpenAI", "Supply",
    # "Nevada", "Trump" were taken from headlines).
    ([_named("M1", "AMD", 8.0, "AMD Signs Chip Supply Deal With OpenAI")], ["AMD"],
     {"AMD": ("Advanced Micro Devices",)}, {"name:advanced micro devices": 1}),
    ([_named("M1", "SPY", 2.0, "Stocks Rise as Supply Chain Worries Ease")], ["SPY"], {}, {}),
])
def test_holding_aliases_narrowings(shown, held, names, want):
    assert f.holding_aliases(shown, held, names) == want


def test_the_facts_carry_the_holding_names_as_direction_keys():
    facts = _facts(reasons={"NVDA": f.MoverReason(card_text="Nvidia slid after a supplier warning")})
    assert facts.directions.get("name:nvidia") == -1
    assert facts.names["NVDA"] == ("NVIDIA",)


def test_a_sources_headline_ends_its_sentence():
    """Round 3: the headline and snippet were joined with a bare space, so the headline's last
    word read as the snippet's subject ("… With OpenAI Shares jumped …")."""
    m = f.ShownMover("M1", "AMD", 8.0, news=(("A1", f.NewsItem(
        "AMD Signs Chip Supply Deal With OpenAI", date(2026, 12, 9), "Wire",
        "Shares jumped after the deal.")),))
    assert m.sources() == (("A1", "AMD Signs Chip Supply Deal With OpenAI. Shares jumped after "
                                  "the deal."),)
    card = f.ShownMover("M1", "AMD", 8.0, card_text="AMD rose on a deal",
                        card_points=("Orders grew!", "Chip stocks rose"))
    assert card.sources() == (("U1", "AMD rose on a deal. Orders grew! Chip stocks rose"),)


@pytest.mark.parametrize("raw, want", [
    ("AUSTIN, Texas, Dec. 9, 2026 /PRNewswire/ -- Acme said revenue rose.", "Acme said revenue rose."),
    ("PRINCETON, N.J., Dec. 9, 2026 /PRNewswire/ -- Acme said revenue rose.", "Acme said revenue rose."),
    ("TEL AVIV, Israel, Dec. 9, 2026 /PRNewswire/ -- Acme said revenue rose.", "Acme said revenue rose."),
    ("WASHINGTON, D.C., Dec. 9, 2026 /PRNewswire/ -- Acme said revenue rose.", "Acme said revenue rose."),
    ("NEW YORK, Dec. 9th, 2026 /PRNewswire/ -- Acme said revenue rose.", "Acme said revenue rose."),
    ("MIAMI, FL / ACCESSWIRE / December 9, 2026 / Acme said revenue rose.", "Acme said revenue rose."),
    ("SAN JOSE, Calif., Dec. 9, 2026 (GLOBE NEWSWIRE) -- Acme said revenue rose.", "Acme said revenue rose."),
    ("NEW YORK, Dec 12 (Reuters) - Acme said revenue rose.", "Acme said revenue rose."),
    # A product's name before a parenthesis is no dateline (round 3).
    ("Model 3 (Tesla) - deliveries fell.", "Model 3 (Tesla) - deliveries fell."),
    ("Galaxy 25 (Samsung) - shipments rose.", "Galaxy 25 (Samsung) - shipments rose."),
])
def test_a_dateline_is_cut_and_a_product_lead_kept(raw, want):
    assert f.snippet(raw) == want


@pytest.mark.parametrize("rank", ["has a Zacks Rank #3 (Hold)", "has a Zacks Rank #4 (Sell)",
                                  "carries a Zacks Rank of #1 (Strong Buy)"])
def test_a_standing_rank_is_no_withheld_news(rank):
    """Round 3: the weekly recap's boilerplate rank sentence made every such row "cut", so it
    could never say "No news found"."""
    raw = f"Acme Corp (ACME) closed lower in the latest session. The stock currently {rank}."
    text, withheld = f._screen_snippet(raw, None)
    assert withheld is False and "Zacks" not in text
    # A rating ACTION in the same sentence still counts.
    _, acted = f._screen_snippet("Acme fell. Analysts upgraded the stock, which has a Zacks "
                                 "Rank #3 (Hold).", None)
    assert acted is True


def test_an_ads_event_word_never_counts_as_withheld_news():
    """A law-firm ad that repeats the move ("Intel shares fell, investors are encouraged to
    contact …") is no hidden cause."""
    raw = ("Intel fell on weak guidance. INVESTOR ALERT: Intel shares fell; investors are "
           "encouraged to contact the firm.")
    text, withheld = f._screen_snippet(raw, None)
    assert withheld is False and "encouraged" not in text
    art = {**_article("Intel falls on weak guidance", "2026-12-09T15:00:00Z"), "summary": raw}
    assert f.news_withheld([art], _WIN) is False


# ── 2026-12-13 sweep: each test below pins an answer a surviving mutant changed while every test
# above still passed (found by replaying the suite's own calls through each mutant) ──────────

def test_entered_rows_keep_a_missing_amount_missing_never_nan():
    assert f.entered_rows([{"ticker": "aapl", "shares": 10, "market_value": None},
                           {"ticker": "MSFT", "shares": None, "market_value": 1234.5}]) == [
        {"ticker": "AAPL", "shares": "10.00000000", "market_value": None},
        {"ticker": "MSFT", "shares": None, "market_value": "1234.50"},
    ]


def test_the_hash_moves_with_the_ticker():
    row = {"shares": "10.00000000", "market_value": None}
    assert f.holdings_hash([{"ticker": "AAPL", **row}]) != f.holdings_hash([{"ticker": "MSFT", **row}])


def test_half_up_never_returns_a_signed_zero():
    for raw in (-0.04, -0.0, 0.04):
        got = f._half_up(raw)
        assert got == 0 and not got.is_signed() and str(got) == "0.0"
    assert str(f._half_up(-0.05)) == "-0.1"


def test_sign_reads_both_ways_and_ignores_float_dust():
    assert [f._sign(x) for x in (-1, -1e-8, -1e-10, 0, 1e-10, 1e-8, 1)] == [-1, -1, 0, 0, 0, 1, 1]


def test_a_snippet_cut_at_a_question_still_counts_a_later_rating_action():
    assert f._screen_snippet("Nvidia fell after a supplier warning. Is it a buy now? Analysts set "
                             "a $90 price target.", None) == ("Nvidia fell after a supplier warning.", True)


def test_an_unusable_headline_inside_the_window_is_reported():
    long_one = _article("x" * (f.HEADLINE_MAX_CHARS + 1), "2026-12-09T15:00:00Z")
    ok = _article("Apple supplier deal", "2026-12-11T15:00:00Z")
    assert f._news_candidates([ok, long_one], _WIN)[1] is True
    assert f._news_candidates([ok], _WIN)[1] is False
    assert f._news_candidates([ok, _article("", "2026-12-09T15:00:00Z")], _WIN)[1] is False
    # Any one is enough: a later empty headline never clears it.
    assert f._news_candidates([long_one, _article("", "2026-12-10T15:00:00Z")], _WIN)[1] is True


def test_sentences_skip_an_empty_part():
    assert f._sentences("Nvidia supplier", "") == "Nvidia supplier"
    assert f._sentences("Nvidia supplier", None) == "Nvidia supplier"


def test_group_signs_keep_only_known_context_symbols():
    got = f._group_signs({"SPY": 0.4, "XLK": -2.1, "BTCUSD": 7.5, "ZZZ": 3.0, "XLV": None, "XLE": "x"},
                         _moves(), add_held=True)
    assert got == [("SPY", 0.4, 0), ("XLK", -2.1, -1), ("BTCUSD", 7.5, 1)]


def test_a_holding_with_no_known_sector_is_other_in_the_context():
    payload, _ = f.context_payload({}, [f.WeeklyMove("T1", 1.0, f.SOURCE_FMP)], {})
    assert payload["holdings"] == [{"ticker": "T1", "sector": "Other", "direction": "up"}]


def test_an_unknown_axis_key_is_dropped():
    assert f._axis_from({"key": "valuation", "level": 3, "score": 3.0, "holdings": []}) is None


def test_movers_notes_say_only_what_happened():
    s = _facts().sections["movers"]
    assert "largest holdings" not in s.note                 # nothing was left unchecked
    one = _facts(moves=[f.WeeklyMove("AAPL", 1.2, f.SOURCE_FMP)]).sections["movers"]
    assert "CoinGecko" not in (one.note or "")              # no coin shown
    none = _facts(moves=[]).sections["movers"]
    assert none.status == SECTION_EMPTY and not none.note.startswith("Not known")


def test_snapshot_notes_say_only_what_happened():
    assert _facts().sections["snapshots"].note is None


def test_held_lists_every_holding_once_in_order():
    assert _facts(entered_tickers=["INTC"], baseline=None).held == (
        "INTC", "NVDA", "AAPL", "JNJ", "BTCUSD", "GLD")
    held = _facts().held
    assert len(held) == len(set(held))


def test_holdings_count_comes_from_insights_when_it_is_a_real_count():
    assert _facts(insights=_insights(holdings_count=7)).holdings_count == 7
    weights = len(f.scored_weights(_insights()))
    for bad in (0, -1, True, None, "4"):
        assert _facts(insights=_insights(holdings_count=bad)).holdings_count == weights


def test_the_baseline_is_kept_unless_its_read_failed():
    base = _base()
    assert _facts(baseline=base).baseline == base
    assert _facts(baseline=base, baseline_failed=True).baseline is None


def _ax(score, ratings):
    return f.AxisRead(key="health", level=round(score or 0), score=score, complete=True,
                      ratings=tuple(ratings))


@pytest.mark.parametrize("direction, then_r, now_r", [(-1, 3, 2), (1, 3, 4)])
def test_an_unrated_holding_is_never_a_driver(direction, then_r, now_r):
    then = _ax(float(then_r), [("INTC", 60.0, then_r), ("ETHUSD", 40.0, 0)])
    now = _ax(float(now_r), [("INTC", 60.0, now_r), ("ETHUSD", 40.0, 0)])
    assert f._drivers(now, then, _base(), _snap(), direction) == (
        f.Driver(f.DRIVER_RATING, "INTC", then_r, now_r),)


def test_a_stored_axis_with_no_score_uses_the_weighted_mean_of_its_rated_holdings():
    # Then: INTC rated 4 (the unrated ETHUSD and the zero-weight ZW do not count) = mean 4.
    then = _ax(None, [("INTC", 50.0, 4), ("ETHUSD", 50.0, 0), ("ZW", 0.0, 1)])
    now = _ax(3.5, [("INTC", 50.0, 4), ("NEW", 50.0, 3)])
    # NEW (3) below the old mean (4) pulls the axis down; with zeros counted it would sit above 2.
    assert f._drivers(now, then, _base(), _snap(), -1) == (f.Driver(f.DRIVER_ADDED, "NEW", 0, 3),)
    assert f._drivers(now, then, _base(), _snap(), 1) == ()
    # Nothing rated before: no mean, so nothing is named (and nothing divides by zero).
    assert f._drivers(now, _ax(None, [("ETHUSD", 50.0, 0)]), _base(), _snap(), -1) == ()


# ── 2026-12-13 sweep, fuzz: one odd value at a time in an input the suite already uses ──────

def test_an_odd_portfolio_row_never_counts_as_entered():
    for row in (None, "junk", {"ticker": None, "shares": 10}, {"ticker": "", "shares": 10}):
        assert f.is_entered(row) is False
    assert f.entered_rows(None) == []
    assert f._canon_decimal(-10, 8) == "-10.00000000"
    assert f._canon_decimal(-0.0, 8) == "0.00000000"


def test_the_small_readers_answer_none_or_zero_on_odd_input():
    assert f.rendered_sign(None) == 0
    assert [f._int_in(v, 0, 5) for v in (None, True, "3", 3.0, 3)] == [None, None, None, None, 3]
    assert f._group_signs(None, _moves()) == [] and f.context_directions(None, []) == {}
    payload, _ = f.context_payload({}, ["junk", None] + _moves(), f.holding_sectors(_insights()))
    assert [h["ticker"] for h in payload["holdings"]] == ["NVDA", "AAPL", "BTCUSD"]


def test_insights_without_holdings_still_build_from_the_entered_tickers():
    for ins in (_insights(holdings=None), None):
        assert f.scored_weights(ins) == {} and f.holding_names(ins) == {}
        assert _facts(insights=ins).held == tuple(_HELD)
    odd = _insights(holdings=_insights().holdings + [
        SimpleNamespace(ticker="", status="scored", weight=1.0, sector=None, size=None),
        SimpleNamespace(ticker=None, status="scored", weight=1.0, sector=None, size=None)])
    assert _facts(insights=odd).held == tuple(_HELD)


def test_a_one_letter_ticker_is_held_but_never_a_span():
    facts = _facts(entered_tickers=_HELD + ["F"])
    assert "F" in facts.held and "F" not in facts.spans
    assert all(isinstance(s, str) and len(s) >= 2 for s in facts.spans)


def test_the_news_page_checks_never_break_on_an_odd_page():
    one = [_article("Apple downgraded to Sell at Citi", "2026-12-09T15:00:00Z")]
    for articles, window in ((None, _WIN), ("junk", _WIN), (one, None)):
        assert f.news_withheld(articles, window) is False
        assert f.news_reaches(articles, window) is False
    odd = ["junk", None, {"headline": "Apple downgraded to Sell at Citi", "published_at": None}, {}]
    assert f.news_withheld(odd, _WIN) is False
    full = odd + [_article(f"Apple story {i}", "2026-12-10T15:00:00Z") for i in range(f.NEWS_READ_LIMIT)]
    assert f.news_reaches(full, _WIN) is False          # an odd row never reads as reaching back


def test_a_full_page_of_refused_headlines_that_stops_mid_week_is_cut_not_no_news():
    page = [_article("Is Apple a buy now?", "2026-12-10T15:00:00Z") for _ in range(f.NEWS_READ_LIMIT)]
    assert not f.news_withheld(page, _WIN) and not f.news_left_out(page, _WIN)
    m = _aapl(page)
    assert not m.news and m.news_cut is True and m.detail("") is None


def test_company_aliases_edges():
    assert f.company_aliases("NVIDIA Corporation", None) == ("NVIDIA",)
    assert f.company_aliases("3M", "MMM") == ()                        # two letters: never an alias
    assert f.company_aliases("U.S. Bancorp", "USB") == ("U.S. Bancorp",)  # "U.S." alone never


def test_holding_aliases_skip_odd_entries():
    facts = _facts()
    names = dict(facts.names)
    base = f.holding_aliases(facts.movers, list(facts.held), names)
    assert "name:nvidia" in base
    assert f.holding_aliases(list(facts.movers) + ["junk"], list(facts.held) + [None], names) == base
    assert f.holding_aliases(facts.movers, facts.held, {**names, "NVDA": ("NVIDIA", None)}) == base
    without = f.holding_aliases(facts.movers, facts.held, {**names, "NVDA": None})
    assert "name:nvidia" not in without and without == {k: v for k, v in base.items() if k != "name:nvidia"}


def test_odd_radar_and_stored_rows_are_read_carefully():
    ax = f._axis_from({"key": "profitability", "level": 2, "score": 2.15, "holdings": None})
    assert ax.ratings == () and ax.complete is True
    dup = f._axis_from({"key": "profitability", "level": 4, "score": 4.0, "holdings": [
        {"ticker": "NVDA", "weight_pct": 50.0, "rating": 4},
        {"ticker": "NVDA", "weight_pct": 50.0, "rating": 3}]})
    assert dup.complete is False and dup.ratings == (("NVDA", 50.0, 4),)
    q = _quality()
    assert f.read_snapshot(q, _HELD).covered_pct == 60.0
    for rated, considered in ((100.0, None), (None, 60.0), (-100.0, 60.0), (100.0, -60.0)):
        read = f.read_snapshot({**q, "radar_rated_value_pct": rated,
                                "considered_value_pct": considered}, _HELD)
        assert read.covered_pct is None
    assert f.read_snapshot(q, _HELD + [None, ""]).held == tuple(_HELD)
    stored = json.loads(json.dumps(f.stored_snapshot(_snap())))
    good = f.parse_stored(stored, "2026-W49")
    odd = json.loads(json.dumps(stored))
    odd["axes"] = ["junk", {}, {"key": "growth", "holdings": "junk"}] + odd["axes"]
    odd["held"] = odd["held"] + [None, ""]
    assert good is not None and f.parse_stored(odd, "2026-W49") == good


def test_a_stored_score_with_no_rows_is_still_what_the_change_is_read_against():
    then = _ax(3.0, [])
    now = _ax(3.5, [("INTC", 50.0, 4), ("ORCL", 50.0, 3)])
    assert f._drivers(now, then, _base(), _snap(), 1) == (f.Driver(f.DRIVER_ADDED, "INTC", 0, 4),)
