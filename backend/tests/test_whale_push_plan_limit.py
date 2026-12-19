"""A push never names an investor the reader's plan hides from their feed.

Owner, 2026-12-19: "Stop those alerts". Follows are truncated on read, never deleted, so a
downgraded account still had rows for investors the Whales feed no longer shows, and its phone
was still told about every one of them. The push audience now applies the feed's own rule.
"""

import random

import pytest

from app.services import entitlements as ent
from app.services import notification_kinds as nk
from app.services import whale_service as ws
from test_push_active_portfolio_audience import _Db, _held, _svc

GATES = "w05"
WHALES = [{"id": f"w{i:02d}", "name": "Bill Gates" if f"w{i:02d}" == GATES else f"Fund {i}"}
          for i in range(1, 15)]


def _db(tiers, follows):
    """`follows`: {user: how many of w01, w02, … they follow, or an explicit list}."""
    rows = [{"user_id": u, "whale_id": w} for u, n in follows.items()
            for w in (n if isinstance(n, list) else [x["id"] for x in WHALES[:n]])]
    return _Db(follows=rows, users=[{"id": u, "tier": t} for u, t in tiers.items()], whales=WHALES)


def test_a_downgrade_to_free_is_told_about_the_free_investor_only():
    db = _db({"f": "free", "p": "pro"}, {"f": 8, "p": 8})
    assert _svc(db)._read_whale_followers("w01") == ["p"]
    assert sorted(_svc(db)._read_whale_followers(GATES)) == ["f", "p"]


def test_a_free_account_with_one_follow_keeps_it_whoever_it_is():
    assert _svc(_db({"f": "free"}, {"f": ["w09"]}))._read_whale_followers("w09") == ["f"]


@pytest.mark.parametrize("count, whale, told", [
    (10, "w10", True), (11, "w10", True), (11, "w11", False), (14, GATES, True),
])
def test_pro_is_told_about_its_first_ten_and_max_about_all(count, whale, told):
    db = _db({"p": "pro", "m": "premium"}, {"p": count, "m": count})
    got = _svc(db)._read_whale_followers(whale)
    assert "m" in got and ("p" in got) is told


@pytest.mark.parametrize("tier", [None, "", "gold"])
def test_an_unknown_plan_or_a_missing_row_reads_as_free(tier):
    assert _svc(_db({"x": tier}, {"x": 3}))._read_whale_followers("w01") == []
    assert _svc(_db({}, {"x": 3}))._read_whale_followers("w01") == []


def test_ids_in_another_case_are_the_same_ids():
    db = _db({"u1": "pro"}, {"u1": [w["id"].upper() for w in WHALES[:11]]})
    assert _svc(db)._read_whale_followers("W01") == ["u1"]
    assert _svc(db)._read_whale_followers("W11") == []


@pytest.mark.parametrize("table", ["users", "whales", "whale_follows"])
def test_a_failed_read_raises_and_never_guesses_a_plan(table):
    """The whale phase holds its cursor on this, so the filing is read again."""
    db = _db({"f": "free"}, {"f": 8})
    db.fail.add(table)
    with pytest.raises(ValueError, match=table):
        _svc(db)._read_whale_followers("w01")


def test_max_accounts_cost_one_plan_read_and_no_more():
    db = _db({"m": "premium"}, {"m": 14})
    _svc(db)._read_whale_followers("w14")
    assert [r["table"] for r in db.reads] == ["whale_follows", "users"]


def test_six_hundred_readers_are_read_in_batches_and_all_judged():
    users = [f"u{i:04d}" for i in range(600)]
    db = _db({u: ("free" if i % 2 else "pro") for i, u in enumerate(users)}, {u: 3 for u in users})
    assert sorted(_svc(db)._read_whale_followers("w01")) == users[::2]
    assert all(len(v) <= 200 for r in db.reads for op, _, v in r["filters"] if op == "in")


def test_an_alert_held_overnight_is_dropped_after_a_downgrade_and_kept_after_an_upgrade():
    rows = [_held(u, u, nk.KIND_CONGRESS_TRADE, {"ticker": "NVDA", "whale_id": "w01"})
            for u in ("down", "up")]
    found = _svc(_db({"down": "free", "up": "pro"}, {"down": 8, "up": 8}))._audience_at_wake(rows)
    assert set(found.lost) == {("down", "down")} and not found.unread


def test_a_plan_read_that_fails_at_the_wake_makes_the_alert_wait():
    db = _db({"p": "pro"}, {"p": 3})
    db.fail.add("users")
    found = _svc(db)._audience_at_wake(
        [_held("p", "k", nk.KIND_WHALE_13F, {"ticker": "NVDA", "whale_id": "w01"})])
    assert found.unread == {("p", "k")} and not found.lost


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["free", "pro", "premium", None])
async def test_the_push_rule_and_the_feed_hide_the_same_investors(monkeypatch, tier):
    """Drives the real feed: the follows it reads trade groups for ARE the ones pushed."""
    rng = random.Random(7)
    for n in (0, 1, 2, 9, 10, 11, 14):
        ids = [w["id"] for w in rng.sample(WHALES, n)]
        asked = []

        class _Query:
            def __init__(self, table):
                self.table = table

            def __getattr__(self, _name):
                return lambda *a, **k: self

            def in_(self, col, values):
                if col == "whale_id":
                    asked.append(sorted(str(v) for v in values))
                return self

            def execute(self):
                from types import SimpleNamespace
                rows = [{"whale_id": i} for i in ids] if self.table == "whale_follows" else []
                return SimpleNamespace(data=rows, count=0)

        class _Sb:
            def table(self, name):
                return _Query(name)

        monkeypatch.setattr(ws, "free_tier_whale_id", lambda sb: GATES)
        await ws.WhaleService._build_activity_feed(
            object.__new__(ws.WhaleService), _Sb(), f"t:{tier}:{n}", "u", tier)
        want = sorted(ent.covered_whale_follows(ids, tier, GATES))
        assert (asked[0] if asked else []) == want, (tier, n)
