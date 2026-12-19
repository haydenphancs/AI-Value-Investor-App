"""A stock split never fires a price-level alert; its rules move with it (2026-12-19).

With a last reading of 300, a "below 150" rule and a 3-for-1 split, the next price is 100: the rule
fired and a one-shot rule was switched off. The rule and the evidence it reads are in
`app/services/price_alert_splits.py`.

Hermetic: the quotes, the price series, the ledger and the clock are all in memory.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import app.services.price_alert_service as svc_mod
import app.services.price_alert_splits as sp
from app.services.notification_kinds import KIND_PRICE_ALERT, KIND_PRICE_ALERT_SPLIT
from app.services.price_alert_service import PriceAlertService

THU, FRI = date(2026, 12, 17), date(2026, 12, 18)
THU_CLOSE_UTC = "2026-12-18T00:59:00+00:00"      # 19:59 ET on Thursday, the last reading

# FMP, measured 2026-12-19: (date, close as traded, close on today's share count).
MEASURED = {
    "DCX": (1 / 5, [("2026-12-15", .1889, .9445), ("2026-12-16", .1431, .7155),
                    ("2026-12-17", .1204, .602), ("2026-12-18", .6013, .6013)]),
    # ZYN and WFF: FMP divided every close before 12-17 twice.
    "ZYN": (1 / 12, [("2026-12-15", .02090278, 3.01), ("2026-12-16", .01854167, 2.67),
                     ("2026-12-17", .215, 2.58), ("2026-12-18", 2.54, 2.54)]),
    "WFF": (1 / 10, [("2026-12-15", .00533, .533), ("2026-12-16", .00521, .521),
                     ("2026-12-17", .052, .52), ("2026-12-18", .696, .696)]),
    "COOT": (1 / 80, [("2026-12-15", .026875, 2.15), ("2026-12-16", .01975, 1.58),
                      ("2026-12-17", .0113, .904), ("2026-12-18", 1.14, 1.14)]),
}


def _series(*closes, m=1.0, last=THU):
    """Sessions ending on ``last``, traded at ``closes``, restated for a split of ``m``."""
    days, d = [], last
    while len(days) < len(closes):
        if d.weekday() < 5:
            days.append(d.isoformat())
        d -= timedelta(days=1)
    return [(day, c, c / m) for day, c in zip(reversed(days), closes)]


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    sp._reset_for_tests()
    monkeypatch.setattr(svc_mod, "session_trading_date", lambda now=None: FRI)
    yield
    sp._reset_for_tests()


# ── the decision ────────────────────────────────────────────────────────────────────────


def _judge(last, price, prev, bars, seen=THU, session=FRI):
    return sp.judge(last=last, price=price, previous_close=prev, bars=bars,
                    seen_on=seen, session=session)


@pytest.mark.parametrize("symbol", MEASURED)
@pytest.mark.parametrize("with_today", [True, False])
@pytest.mark.parametrize("prev_known", [True, False])
def test_the_four_measured_splits_give_their_exact_ratio(symbol, with_today, prev_known):
    ratio, bars = MEASURED[symbol]
    (_, traded, restated), (_, price, _) = bars[-2], bars[-1]
    got = _judge(traded, price, restated if prev_known else None, bars if with_today else bars[:-1])
    assert (got.kind, got.since) == (sp.SPLIT, "2026-12-17")
    assert got.multiplier == pytest.approx(ratio, rel=1e-9)


@pytest.mark.parametrize("m", [3, 2, 10, 1.5, 1.25, 1 / 10, 1 / 2, 1 / 80])
@pytest.mark.parametrize("day_move", [-0.12, 0.0, 0.08])
def test_the_quote_alone_finds_the_split_before_the_series_are_restated(m, day_move):
    old = 300.0
    got = _judge(old, old / m * (1 + day_move), old / m, _series(310, 305, old))
    assert got.kind == sp.SPLIT and got.multiplier == pytest.approx(m)


def test_a_reading_from_days_before_the_split_is_converted_once():
    _, bars = MEASURED["ZYN"]
    got = _judge(.2225, 2.54, 2.58, bars, seen=date(2026, 12, 15))
    assert got.kind == sp.SPLIT and got.multiplier == pytest.approx(1 / 12)


@pytest.mark.parametrize("why, last, price, prev, bars, seen", [
    ("overnight crash", 300, 100, 300, _series(305, 302, 300), THU),
    ("overnight jump", 10, 22, 10, _series(9, 10, 10), THU),
    # COOT really fell 81% on 12-15, three sessions before its split.
    ("measured crash", .1404, .0269, .1404, _series(.16, .15, .1404), THU),
    ("after-hours crash, then more", 60, 50, 100, _series(101, 99, 100), THU),
    ("a crash over sessions that were missed", 300, 100, 101, _series(300, 298, 101, 101),
     date(2026, 12, 15)),
    ("a move days after a split", 180, 150, 178, _series(300, 300, 300, m=3, last=date(2026, 12, 11))
     + [("2026-12-14", 120, 120), ("2026-12-15", 150, 150), ("2026-12-16", 170, 170),
        ("2026-12-17", 178, 178)], THU),
    ("a spin-off: the share count stands", 100, 78, 79.8, _series(101, 100, 100, m=1.252967), THU),
    ("an after-hours fade back, inside the day's range", 114, 96, 100, _series(101, 99, 100), THU),
    ("the quote agrees and the series hold no common session", 300, 100, 300, [], THU),
    ("a split the price has not followed yet", .12, .127, .602, MEASURED["DCX"][1][:3], THU),
])
def test_a_real_move_is_real(why, last, price, prev, bars, seen):
    assert _judge(last, price, prev, bars, seen=seen).kind == sp.REAL, why


@pytest.mark.parametrize("why, last, price, prev, bars", [
    ("no previous close and nothing restated", 300, 100, None, _series(305, 302, 300)),
    ("no series rows", 300, 100, 100, []),
    ("half restated: no trace of the split but the jump", .215, 2.5, 2.58, _series(3, 2.7, 2.58)),
    ("a ratio that is no split, not in the series yet", 100, 79, 78, _series(101, 99, 100)),
    ("slipped back to the old share count", .6, .121, .602, MEASURED["DCX"][1]),
])
def test_what_cannot_be_told_is_held(why, last, price, prev, bars):
    assert _judge(last, price, prev, bars).kind == sp.HOLD, why


def test_pre_market_after_a_crash_is_not_a_split():
    """Monday 05:00: the quote still measures from Thursday's 100, the newest bar is Friday's 50."""
    bars = _series(101, 99, 100, 50, last=FRI)
    assert _judge(50, 62, 100, bars, seen=FRI, session=date(2026, 12, 21)).kind == sp.REAL


def test_a_reading_older_than_the_split_is_on_the_old_count_whatever_its_price():
    """150 on Monday, 300 on Thursday, then 3-for-1: 150 is nearer to 100 than to 300."""
    got = _judge(150, 101, 100, _series(150, 190, 250, 300, m=3), seen=date(2026, 12, 14))
    assert got.kind == sp.SPLIT and got.multiplier == 3


def test_an_unnamed_ratio_waits_for_the_series_instead_of_converting_by_rounded_cents():
    """1-for-150 is past the ratios the classifier names."""
    old = 1.95 / 150
    assert _judge(old, 1.9, 1.95, _series(.014, .0135, old)).kind == sp.HOLD
    got = _judge(old, 1.9, 1.95, _series(.014, .0135, old, m=1 / 150))
    assert got.kind == sp.SPLIT and got.multiplier == pytest.approx(1 / 150)


def test_an_unconfirmed_jump_settles_after_two_more_sessions():
    bars = _series(100, 100, 100, 99, last=THU)
    assert _judge(50, 100, None, bars, seen=date(2026, 12, 15)).kind == sp.REAL
    assert _judge(50, 100, None, bars, seen=date(2026, 12, 16)).kind == sp.HOLD


def test_an_ordinary_reading_is_never_checked():
    assert not sp.could_be_a_split(100, 99, 101)
    assert not sp.could_be_a_split(100, 86, 99)
    assert not sp.could_be_a_split(60, 61, 100)         # trades far from its close, quietly
    assert not sp.could_be_a_split(100, 101, None)
    assert sp.could_be_a_split(300, 100, None) and sp.could_be_a_split(1, 10, None)
    assert sp.could_be_a_split(100, 86, 80) and sp.could_be_a_split(10, 13, 20)


def test_converted_lines_and_names():
    assert sp.convert_price(150, 3) == 50 and sp.convert_price(100, 3) == 33.33
    assert sp.convert_price(5, .1) == 50 and sp.convert_price(.5, 3) == .166667
    assert sp.convert_price(1.0, 100) == .01 and sp.convert_price(1e-5, 10) == 1e-6
    assert [sp.split_name(m) for m in (3.0, 1.5, .1, 1 / 12, 1 / 80, 1 / 84.9)] == [
        "3-for-1", "3-for-2", "1-for-10 reverse", "1-for-12 reverse", "1-for-80 reverse", None]


# ── the loop ────────────────────────────────────────────────────────────────────────────


class _DB:
    """`price_alerts` with its UNIQUE (user, ticker, kind, threshold), and the ledger."""

    def __init__(self, *rules):
        self.rules, self.ledger, self.fail = {r["id"]: dict(r) for r in rules}, set(), False

    def table(self, name):
        return _Q(self, name)


class _Q:
    def __init__(self, db, name):
        self.db, self.name, self.patch, self.eqs = db, name, None, {}

    def select(self, *_):
        return self

    def limit(self, _):
        return self

    def update(self, patch):
        self.patch = patch
        return self

    def eq(self, col, val):
        self.eqs[col] = val
        return self

    def execute(self):
        if self.name != "price_alerts":
            return SimpleNamespace(data=[1] if (self.eqs["user_id"], self.eqs["dedup_key"])
                                   in self.db.ledger else [])
        if self.db.fail:
            raise RuntimeError("database down")
        hit = [r for r in self.db.rules.values() if all(r.get(k) == v for k, v in self.eqs.items())]
        for row in hit:
            new = {**row, **self.patch}
            same = lambda r: (r["user_id"], r["ticker"], r["kind"], r["threshold"])
            if any(o is not row and same(o) == same(new) for o in self.db.rules.values()):
                raise RuntimeError("duplicate key value violates unique constraint")
            row.update(self.patch)
        return SimpleNamespace(data=hit)


class _Dispatcher:
    def __init__(self, db, verdict="ok"):
        self.db, self.verdict, self.sent = db, verdict, []

    async def notify_users(self, users, *, kind, title, body, dedup_key, route, outcomes=None):
        user, = users
        if self.verdict != "ok":
            outcomes[user] = self.verdict
            return 0
        if (user, dedup_key) in self.db.ledger:
            outcomes[user] = "duplicate"
            return 0
        self.db.ledger.add((user, dedup_key))
        self.sent.append((user, kind, title, body, route))
        outcomes[user] = "sent"
        return 1


class _Prices:
    def __init__(self, quote, single=None):
        self.quote, self.single, self.singles = quote, single or {}, 0

    async def get_quotes_list(self, _tickers):
        return [self.quote]

    async def get_quote(self, _symbol):
        self.singles += 1
        return self.single


class _Series:
    def __init__(self, bars):
        self.bars, self.calls = bars, 0

    async def get_daily_basis_or_none(self, *_):
        self.calls += 1
        if isinstance(self.bars, Exception):
            raise self.bars
        return self.bars


def _rule(i=1, **over):
    return {"id": f"r{i}", "user_id": "u1", "ticker": "SPLT", "asset_type": "stock",
            "kind": "price_below", "threshold": 150.0, "repeat_mode": "once", "armed": True,
            "last_price": 300.0, "trigger_count": 0, "is_active": True,
            "updated_at": THU_CLOSE_UTC, **over}


@pytest.fixture
def world(monkeypatch):
    async def _none_delisted(*_a, **_k):
        return {}
    monkeypatch.setattr(svc_mod, "get_delisted_many", _none_delisted)
    monkeypatch.setattr(svc_mod, "peek_delisted", lambda _t: None)

    def _make(rules, price, prev, bars, *, verdict="ok", single=None):
        db = _DB(*rules)
        w = SimpleNamespace(db=db, push=_Dispatcher(db, verdict), series=_Series(bars))
        w.svc = object.__new__(PriceAlertService)
        w.svc.supabase = db
        w.svc.price = _Prices({"symbol": rules[0]["ticker"], "price": price,
                               "previousClose": prev}, single)
        monkeypatch.setattr(svc_mod, "get_push_dispatch_service", lambda: w.push)
        monkeypatch.setattr(sp, "corporate_actions_source", lambda: w.series)
        monkeypatch.setattr(PriceAlertService, "_active_universe",
                            lambda self, *a: [rules[0]["ticker"]])
        monkeypatch.setattr(PriceAlertService, "_active_rules", lambda self, _t: [
            dict(r) for r in db.rules.values() if r["is_active"]])
        return w

    return _make


FORWARD = _series(310, 305, 300, m=3)


@pytest.mark.asyncio
@pytest.mark.parametrize("repeat", ["once", "daily"])
async def test_a_forward_split_moves_the_rule_and_never_fires_it(world, repeat):
    w = world([_rule(repeat_mode=repeat)], 100.0, 100.0, FORWARD)
    stats = await w.svc.evaluate_once()
    assert (stats["fired"], stats["converted"]) == (0, 1)
    rule = w.db.rules["r1"]
    assert (rule["threshold"], rule["last_price"]) == (50.0, 100.0)
    assert rule["is_active"] and rule["armed"] and rule["trigger_count"] == 0
    (user, kind, title, body, route), = w.push.sent
    assert (user, kind, title) == ("u1", KIND_PRICE_ALERT_SPLIT, "SPLT split 3-for-1")
    assert body == "Your alert moved from below $150.00 to below $50.00."
    assert (route["ticker"], route["asset_type"], route["route"]) == ("SPLT", "stock", "ticker")

    # The moved rule is live: quiet on the next cycles, and it fires at its new line.
    assert (await w.svc.evaluate_once())["fired"] == 0 and len(w.push.sent) == 1
    w.svc.price.quote["price"] = 49.0
    w.db.rules["r1"]["last_price"] = 52.0
    assert (await w.svc.evaluate_once())["fired"] == 1
    assert w.push.sent[-1][1:3] == (KIND_PRICE_ALERT, "SPLT is below $50.00")


@pytest.mark.asyncio
async def test_a_reverse_split_moves_the_rule_and_never_fires_it(world):
    w = world([_rule(kind="price_above", threshold=.5, last_price=.215)], 2.54, 2.58,
              MEASURED["ZYN"][1])
    stats = await w.svc.evaluate_once()
    assert (stats["fired"], stats["converted"]) == (0, 1)
    assert w.db.rules["r1"]["threshold"] == 6.0
    assert w.db.rules["r1"]["last_price"] == pytest.approx(2.58)
    assert w.push.sent[0][2:4] == ("SPLT split 1-for-12 reverse",
                                   "Your alert moved from above $0.50 to above $6.00.")


@pytest.mark.asyncio
async def test_rules_the_split_would_not_have_fired_move_too_under_one_notice(world):
    w = world([_rule(1), _rule(2, kind="price_above", threshold=400.0, armed=False),
               _rule(3, user_id="u2", threshold=60.0),
               _rule(4, kind="percent_move", threshold=5.0)], 100.0, 100.0, FORWARD)
    assert (await w.svc.evaluate_once())["converted"] == 3
    assert [w.db.rules[f"r{i}"]["threshold"] for i in (1, 2, 3, 4)] == [50.0, 133.33, 20.0, 5.0]
    assert w.db.rules["r2"]["armed"] is False
    assert [(s[0], s[3]) for s in w.push.sent] == [
        ("u1", "Your 2 alerts moved with it: below $150.00 is now $50.00; "
               "above $400.00 is now $133.33."),
        ("u2", "Your alert moved from below $60.00 to below $20.00.")]
    assert w.series.calls == 1


@pytest.mark.asyncio
async def test_a_genuine_crossing_still_fires(world):
    w = world([_rule()], 100.0, 300.0, _series(305, 302, 300))
    assert (await w.svc.evaluate_once())["fired"] == 1
    assert w.push.sent[0][1] == KIND_PRICE_ALERT
    assert w.db.rules["r1"]["is_active"] is False and w.db.rules["r1"]["threshold"] == 150.0


@pytest.mark.asyncio
async def test_an_ordinary_crossing_costs_no_extra_call(world):
    w = world([_rule(threshold=299.0)], 298.0, 300.0, FORWARD)
    assert (await w.svc.evaluate_once())["fired"] == 1
    assert w.series.calls == 0 and w.svc.price.singles == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("bars, prev", [
    (RuntimeError("429"), 100.0), (None, 100.0), (None, None), (RuntimeError("down"), 300.0)])
async def test_an_outage_holds_and_changes_nothing(world, bars, prev):
    w = world([_rule()], 100.0, prev, bars)
    before = dict(w.db.rules["r1"])
    for _ in range(3):
        stats = await w.svc.evaluate_once()
        assert (stats["fired"], stats["held"], stats["converted"]) == (0, 1, 0)
    assert w.db.rules["r1"] == before and w.push.sent == []
    assert w.series.calls == 1 and w.svc.price.singles <= 1       # remembered, not asked each minute

    sp._reset_for_tests()                                          # the outage ends
    w.series.bars = FORWARD
    assert (await w.svc.evaluate_once())["converted"] == 1


@pytest.mark.asyncio
async def test_a_crash_is_not_held_forever_by_a_dead_history_endpoint(world, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(sp.time, "monotonic", lambda: clock[0])
    w = world([_rule()], 100.0, 300.0, None)
    assert (await w.svc.evaluate_once())["held"] == 1
    clock[0] += sp._QUOTE_ALONE_AFTER_SECONDS + 1
    assert (await w.svc.evaluate_once())["fired"] == 1

    # A split never gets that pass: its previous close is not the last reading.
    sp._reset_for_tests()
    w = world([_rule()], 100.0, 100.0, None)
    await w.svc.evaluate_once()
    clock[0] += 10 * sp._QUOTE_ALONE_AFTER_SECONDS
    assert (await w.svc.evaluate_once())["held"] == 1


@pytest.mark.asyncio
async def test_a_missing_previous_close_is_asked_once_from_the_single_quote(world):
    w = world([_rule()], 100.0, None, _series(305, 302, 300),
              single={"price": 101.0, "previousClose": 300.0})
    assert (await w.svc.evaluate_once())["fired"] == 1 and w.svc.price.singles == 1
    # On another share count than the batch price it says nothing.
    w = world([_rule()], 100.0, None, _series(305, 302, 300),
              single={"price": 303.0, "previousClose": 300.0})
    assert (await w.svc.evaluate_once())["held"] == 1


@pytest.mark.asyncio
async def test_a_slow_history_read_holds_and_answers_the_next_cycle(world, monkeypatch):
    monkeypatch.setattr(sp, "_READ_BUDGET_SECONDS", 0.01)
    w = world([_rule()], 100.0, 100.0, FORWARD)
    gate, real = asyncio.Event(), w.series.get_daily_basis_or_none

    async def slow(*a):
        await gate.wait()
        return await real(*a)
    w.series.get_daily_basis_or_none = slow
    assert (await w.svc.evaluate_once())["held"] == 1
    gate.set()
    await asyncio.sleep(0.02)
    assert (await w.svc.evaluate_once())["converted"] == 1 and w.series.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict, converted", [
    ("preference_off", 1), ("cap_reached", 1), ("claimed", 1), ("claim_failed", 0), ("error", 0)])
async def test_a_notice_that_was_not_recorded_holds_the_conversion(world, verdict, converted):
    w = world([_rule()], 100.0, 100.0, FORWARD, verdict=verdict)
    assert (await w.svc.evaluate_once())["converted"] == converted
    assert w.db.rules["r1"]["threshold"] == (50.0 if converted else 150.0)
    w.push.verdict = "ok"
    await w.svc.evaluate_once()
    assert w.db.rules["r1"]["threshold"] == 50.0


@pytest.mark.asyncio
async def test_a_lost_conversion_is_made_again_with_one_notice(world):
    w = world([_rule()], 100.0, 100.0, FORWARD)
    w.db.fail = True
    stats = await w.svc.evaluate_once()
    assert (stats["fired"], stats["converted"]) == (0, 0)
    w.db.fail = False
    assert (await w.svc.evaluate_once())["converted"] == 1
    assert w.db.rules["r1"]["threshold"] == 50.0 and len(w.push.sent) == 1


@pytest.mark.asyncio
async def test_a_second_instance_never_converts_twice(world, monkeypatch):
    w = world([_rule()], 100.0, 100.0, FORWARD)
    stale = [dict(w.db.rules["r1"])]
    await w.svc.evaluate_once()
    monkeypatch.setattr(PriceAlertService, "_active_rules", lambda self, _t: stale)
    assert (await w.svc.evaluate_once())["converted"] == 0
    assert w.db.rules["r1"]["threshold"] == 50.0 and len(w.push.sent) == 1


@pytest.mark.asyncio
async def test_a_rule_already_at_the_new_line_does_not_block_the_conversion(world):
    w = world([_rule(1), _rule(2, threshold=50.0, is_active=False)], 100.0, 100.0, FORWARD)
    assert (await w.svc.evaluate_once())["converted"] == 1
    assert w.db.rules["r1"]["threshold"] == pytest.approx(50.0, rel=1e-5)


@pytest.mark.asyncio
async def test_a_cycle_with_no_price_leaves_the_readings_date_alone(world):
    """`updated_at` dates the last reading; moving it with nothing read would hide a split."""
    w = world([_rule()], None, None, FORWARD)
    before = dict(w.db.rules["r1"])
    await w.svc.evaluate_once()
    assert w.db.rules["r1"] == before


@pytest.mark.asyncio
async def test_a_coin_is_never_checked_for_a_split(world):
    w = world([_rule(ticker="BTCUSD")], 100.0, 100.0, FORWARD)
    assert (await w.svc.evaluate_once())["fired"] == 1 and w.series.calls == 0


@pytest.mark.parametrize("raw, want", [
    (THU_CLOSE_UTC, THU), ("2026-12-18T14:00:00Z", FRI), ("2027-01-05T00:00:00+00:00", FRI),
    (None, FRI), ("junk", FRI)])
def test_the_day_of_the_last_reading(raw, want):
    assert sp.read_on({"updated_at": raw}, FRI) == want


@pytest.mark.asyncio
async def test_the_daily_basis_read_joins_by_date_and_tells_failure_from_empty(monkeypatch):
    from app.services import corporate_actions_service as ca
    rows = {"full": [{"date": "2026-12-18", "close": 100}, {"date": "2026-12-17", "close": 100},
                     {"date": "2026-12-16", "close": "bad"}],
            "raw": [{"date": "2026-12-17", "adjClose": 300}, {"date": "2026-12-18", "adjClose": 100},
                    {"date": "2026-12-15", "adjClose": 290}]}

    async def _full(*_a):
        return rows["full"]

    async def _raw(*_a):
        return rows["raw"]
    monkeypatch.setattr(ca, "get_fmp_client", lambda: SimpleNamespace(
        get_historical_prices=_full, get_historical_prices_non_split_adjusted=_raw))
    read = ca.CorporateActionsService().get_daily_basis_or_none
    assert await read("splt", "2026-12-01", "2026-12-18") == [
        ("2026-12-17", 300.0, 100.0), ("2026-12-18", 100.0, 100.0)]
    rows["raw"] = []
    assert await read("SPLT", "2026-12-01", "2026-12-18") is None
    assert await read("BTCUSD", "2026-12-01", "2026-12-18") == []


# ── small splits: checked only when a rule is about to fire, and never held ─────────────

# FMP, measured 2026-12-19: Tootsie Roll's 3% and Landmark Bancorp's 5% stock dividends.
DIVIDENDS = {
    "TR": (1.03, "2026-03-04", [("2026-03-02", 42.97, 41.72), ("2026-03-03", 42.05, 40.83),
                                ("2026-03-04", 43.2, 41.94), ("2026-03-05", 41.39, 41.39)]),
    "LARK": (1.05, "2026-12-01", [("2026-11-27", 31.92, 30.4), ("2026-11-30", 32.15, 30.62),
                                  ("2026-12-01", 32.36, 30.82), ("2026-12-02", 30.7, 30.7)]),
}
OLD = "2026-01-05T15:00:00+00:00"
FRI_0400_UTC = "2026-12-18T09:00:00+00:00"       # 04:00 ET on the split's own day


def _small(last, price, bars, seen=THU, made=date(2026, 1, 5), session=FRI):
    return sp.small_split(last=last, price=price, bars=bars, seen_on=seen, created_on=made,
                          session=session)


@pytest.mark.parametrize("symbol", DIVIDENDS)
@pytest.mark.parametrize("with_today", [True, False])
def test_the_two_measured_stock_dividends_are_found_exactly(symbol, with_today):
    ratio, day, bars = DIVIDENDS[symbol]
    first_new = date.fromisoformat(bars[-1][0])
    got = _small(bars[-2][1], bars[-1][1], bars if with_today else bars[:-1],
                 seen=date.fromisoformat(day), session=first_new)
    assert (got.kind, got.multiplier, got.since) == (sp.SPLIT, ratio, day)


@pytest.mark.parametrize("percent", sp._STOCK_DIVIDENDS)
def test_every_stock_dividend_is_named_through_cents_rounding(percent):
    m = 1 + percent / 100
    bars = [(d, t, round(r, 2)) for d, t, r in _series(21.37, 20.11, 20.83, m=m)]
    assert _small(20.83, round(20.83 / m, 2), bars).multiplier == m


@pytest.mark.parametrize("why, last, price, bars, over", [
    ("no split", 102, 97, _series(101, 103, 102), {}),
    ("no history", 102, 97, [], {}),
    ("only today's close", 102, 97, _series(102, m=1.05, last=FRI), {}),
    ("a spin-off", 102, 98, _series(101, 103, 102, m=1.0433), {}),
    ("a spin-off close to 25%", 102, 85, _series(101, 103, 102, m=1.252967), {}),
    ("cents rounding on a penny stock", .31, .29, [("2026-12-16", .3, .3),
                                                   ("2026-12-17", .31, .307)], {}),
    ("the price has not switched yet", 102, 101, _series(101, 103, 102, m=1.05), {}),
    ("the move goes the other way", 102, 107, _series(101, 103, 102, m=1.05), {}),
    ("read after the split", 102, 97, _series(101, 102, m=1.05, last=date(2026, 12, 15))
     + _series(97, 98, last=THU), {}),
    ("the rule was made after the split", 102, 97, _series(101, 103, 102, m=1.05), {"made": FRI}),
    ("read on the day, on the new count", 97.2, 92.5, _series(101, 103, 102, m=1.05),
     {"seen": FRI}),
])
def test_what_is_not_a_confirmed_small_split_is_left_to_fire(why, last, price, bars, over):
    assert _small(last, price, bars, **over) is None, why


def test_cents_rounding_averages_out_over_the_closes_before_the_split():
    traded = [3.93, 4.05, 3.99, 4.11, 4.02, 3.95, 4.07, 4.01, 4.09, 3.93]
    bars = [(d, t, round(r, 2)) for d, t, r in _series(*traded, m=1.05)]
    assert abs(bars[-1][1] / bars[-1][2] / 1.05 - 1) > sp._STOCK_DIVIDEND_TOLERANCE
    assert _small(3.93, 3.74, bars).multiplier == 1.05


def test_closes_fmp_divided_twice_do_not_blur_the_ratio():
    (d1, t1, r1), (d2, t2, r2), newest = _series(101, 103, 102, m=1.05)
    bars = [(d1, t1 * 1.05, r1), (d2, t2 * 1.05, r2), newest]
    assert _small(102, 97, bars).multiplier == 1.05


def test_a_reading_on_the_split_day_is_the_old_close_only_when_it_sits_on_it():
    bars = _series(101, 103, 102, m=1.05)
    assert _small(102, 97.1, bars, seen=FRI).why == sp.SAME_DAY
    assert _small(102, 97.1, bars, seen=THU).why == "small_split"


def test_a_big_split_hidden_by_a_big_day_is_found_too():
    # 5-for-4 on a day up 8%: -13.6%, inside the band `judge` leaves alone.
    assert not sp.could_be_a_split(100.0, 86.4, 100.0)
    assert _small(100, 86.4, _series(101, 102, 100, m=1.25)).multiplier == 1.25


def test_a_reverse_split_hidden_by_a_fall_is_found_too():
    # 2-for-3 reverse on a day down 13%: +30%, inside the band `judge` leaves alone.
    assert not sp.could_be_a_split(10.0, 13.0, 10.0) and sp.moved_enough(10.0, 13.0)
    assert _small(10.0, 13.0, _series(10.1, 10.2, 10.0, m=2 / 3)).multiplier == pytest.approx(2 / 3)


def test_titles():
    assert [sp.split_title("X", m) for m in (3.0, .1, 1.25, 1.05, 1.075, 1.125, 1.71)] == [
        "X split 3-for-1", "X split 1-for-10 reverse", "X split 5-for-4",
        "X paid a 5% stock dividend", "X paid a 7.5% stock dividend",
        "X paid a 12.5% stock dividend", "X had a stock split"]


def _near_rule(i=1, **over):
    return _rule(i, **{"threshold": 100.0, "last_price": 102.0, "created_at": OLD, **over})


FIVE = _series(101, 103, 102, m=1.05)


@pytest.mark.asyncio
@pytest.mark.parametrize("read_at", [THU_CLOSE_UTC, FRI_0400_UTC])
@pytest.mark.parametrize("repeat", ["once", "daily"])
async def test_a_small_split_moves_every_rule_on_the_ticker_and_fires_none(world, repeat, read_at):
    w = world([_near_rule(repeat_mode=repeat, updated_at=read_at),
               _near_rule(2, kind="price_above", threshold=120.0, armed=False, updated_at=read_at),
               _near_rule(3, user_id="u2", threshold=60.0, updated_at=read_at)], 97.0, 102.0, FIVE)
    stats = await w.svc.evaluate_once()
    assert (stats["fired"], stats["converted"], stats["held"]) == (0, 3, 0)
    assert [w.db.rules[f"r{i}"]["threshold"] for i in (1, 2, 3)] == [95.24, 114.29, 57.14]
    assert w.db.rules["r1"]["last_price"] == pytest.approx(97.142857)
    assert w.db.rules["r1"]["is_active"] and w.db.rules["r2"]["armed"] is False
    assert [(s[0], s[1], s[2]) for s in w.push.sent] == [
        (u, KIND_PRICE_ALERT_SPLIT, "SPLT paid a 5% stock dividend") for u in ("u1", "u2")]
    # The moved line is live.
    assert (await w.svc.evaluate_once())["fired"] == 0
    w.svc.price.quote["price"] = 95.0
    assert (await w.svc.evaluate_once())["fired"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("bars", [None, [], RuntimeError("FMP down"), _series(101, 103, 102)])
async def test_an_unconfirmed_small_drop_fires_in_the_same_cycle(world, bars):
    w = world([_near_rule()], 97.0, 102.0, bars)
    stats = await w.svc.evaluate_once()
    assert (stats["fired"], stats["held"], stats["converted"]) == (1, 0, 0)
    assert w.push.sent[0][1] == KIND_PRICE_ALERT and w.series.calls == 1


@pytest.mark.asyncio
async def test_a_slow_read_never_delays_the_alert_to_the_next_cycle(world, monkeypatch):
    w = world([_near_rule()], 97.0, 102.0, FIVE)
    monkeypatch.setattr(svc_mod, "SMALL_READ_SECONDS", 0.02)
    gate = asyncio.Event()

    async def slow(*_a):
        await gate.wait()
        return FIVE
    monkeypatch.setattr(w.series, "get_daily_basis_or_none", slow)
    assert (await asyncio.wait_for(w.svc.evaluate_once(), 2))["fired"] == 1
    gate.set()
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_broken_check_fires_as_usual(world, monkeypatch):
    w = world([_near_rule()], 97.0, 102.0, FIVE)
    monkeypatch.setattr(svc_mod, "small_split", lambda **_k: 1 / 0)
    assert (await w.svc.evaluate_once())["fired"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("rules, price", [
    ([_near_rule()], 101.0),                                        # nothing fires
    ([_near_rule(last_price=100.4)], 99.9),                         # a move under 1%
    ([_near_rule(kind="price_above", threshold=105.0)], 110.0),     # a rise no split explains
    ([_near_rule(armed=False)], 97.0),                              # latched
    ([_near_rule(last_price=None)], 97.0),                          # the first reading
    ([_near_rule(kind="percent_move", threshold=1.0)], 97.0),
    ([_near_rule(ticker="BTCUSD", asset_type="crypto")], 97.0),
])
async def test_the_small_check_costs_nothing_unless_a_price_rule_is_about_to_fire(
        world, rules, price):
    w = world(rules, price, 102.0, FIVE)
    await w.svc.evaluate_once()
    assert w.series.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", ["ok", "preference_off"])
async def test_a_price_that_slips_back_to_the_old_count_never_converts_twice(world, verdict):
    w = world([_near_rule(updated_at=FRI_0400_UTC, repeat_mode="daily")], 97.0, 102.0, FIVE,
              verdict=verdict)
    assert (await w.svc.evaluate_once())["converted"] == 1
    w.db.rules["r1"].update(last_price=102.0, updated_at=FRI_0400_UTC)
    w.svc.price.quote["price"] = 95.0
    assert (await w.svc.evaluate_once())["converted"] == 0
    assert w.db.rules["r1"]["threshold"] == 95.24


@pytest.mark.asyncio
async def test_after_a_restart_the_ledger_stops_the_second_conversion(world):
    w = world([_near_rule(updated_at=FRI_0400_UTC, threshold=95.24)], 95.0, 102.0, FIVE)
    w.db.ledger.add(("u1", "pa-split:SPLT:2026-12-17:1.05"))
    stats = await w.svc.evaluate_once()
    assert (stats["converted"], stats["fired"]) == (0, 1)


@pytest.mark.asyncio
async def test_an_unreadable_ledger_never_converts_on_a_guess(world, monkeypatch):
    w = world([_near_rule(updated_at=FRI_0400_UTC)], 97.0, 102.0, FIVE)
    monkeypatch.setattr(PriceAlertService, "_was_claimed", lambda self, *_a: None)
    assert (await w.svc.evaluate_once())["converted"] == 0


@pytest.mark.asyncio
async def test_a_rule_made_after_the_split_fires_while_the_old_one_moves(world):
    w = world([_near_rule(1), _near_rule(2, user_id="u2", created_at=FRI_0400_UTC)],
              97.0, 102.0, FIVE)
    stats = await w.svc.evaluate_once()
    assert (stats["converted"], stats["fired"]) == (1, 1)
    assert w.db.rules["r2"]["threshold"] == 100.0


@pytest.mark.asyncio
async def test_a_real_fall_on_the_split_day_still_fires_one_cycle_later(world):
    w = world([_near_rule()], 92.0, 102.0, FIVE)           # -5% more than the split explains
    assert (await w.svc.evaluate_once())["converted"] == 1
    assert (await w.svc.evaluate_once())["fired"] == 1


@pytest.mark.asyncio
async def test_rules_read_on_different_days_share_one_notice(world):
    w = world([_near_rule(1, updated_at=THU_CLOSE_UTC),
               _near_rule(2, threshold=80.0, updated_at=FRI_0400_UTC)], 97.0, 102.0, FIVE)
    assert (await w.svc.evaluate_once())["converted"] == 2
    (_, _, _, body, _), = w.push.sent
    assert body == ("Your 2 alerts moved with it: below $100.00 is now $95.24; "
                    "below $80.00 is now $76.19.")
