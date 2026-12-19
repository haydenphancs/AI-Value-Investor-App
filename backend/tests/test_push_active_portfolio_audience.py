"""Who a notification reaches: the ACTIVE portfolio for ticker alerts, the follow for whale alerts.

Owner, 2026-12-03: "the alert and notification about tickers, they should use the current
tickers of the porfolio. so, if the current portfolio has A,B,C,Y. then alerts for
stickers/crypto/index/etf,.. should for A B C Y only, not the other tickers of the other
portfolio. surely, for Whale, they should do alert or notification for the whale they
followed only." Decisions: no active portfolio → "No ticker alerts"; price alerts → "Always
fire (Recommended)"; quiet hours → "Re-check at send (Recommended)".

Before, every ticker alert went to `watchlist_items` — the master list, the UNION of every
portfolio — so a ticker moved to an inactive portfolio kept alerting. These tests run the real
`PushDispatchService` reads (`_read_watchers` → `_active_holdings`, `_follows_among`,
`_audience_at_wake`) over an in-memory PostgREST fake that applies `eq` / `in_` filters,
orders and clamps pages, and logs every read; the flush tests run the real `flush_deferred`
loop with only the bulk reads and delivery stubbed.
"""

from __future__ import annotations

import asyncio
import inspect
import io
import logging
import re
import tokenize
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from app.services import notification_kinds as nk
from app.services import push_dispatch_service as pds
from app.services.push_dispatch_service import (
    STATE_DEFERRED,
    STATE_FAILED,
    PushDispatchService,
    WatcherLookupFailed,
)
from app.utils.postgrest_paging import PAGE_SIZE

_BACKEND = Path(__file__).resolve().parents[1]


# ── an in-memory PostgREST ───────────────────────────────────────────────────


class _Db:
    """Six tables behind PostgREST: filters applied, pages clamped, every read logged.

    `fail` names tables whose reads raise (a non-transient error, so no retry sleeps);
    `ignore_filters` names tables whose `eq` / `in_` filters are NOT applied — the shape of a
    PostgREST filter that silently did nothing, which must only ever narrow the audience."""

    def __init__(self, *, watch=(), portfolios=(), items=(), follows=(), users=(), whales=()):
        self.tables: Dict[str, List[Dict[str, Any]]] = {
            "watchlist_items": [dict(r) for r in watch],
            "portfolios": [dict(r) for r in portfolios],
            "portfolio_items": [dict(r) for r in items],
            "whale_follows": [dict(r) for r in follows],
            "users": [dict(r) for r in users],
            "whales": [dict(r) for r in whales],
        }
        for name, rows in self.tables.items():
            for i, r in enumerate(rows):
                r.setdefault("id", f"{name[:2]}-{i:06d}")
        self.fail: set = set()
        self.ignore_filters: set = set()
        self.reads: List[Dict[str, Any]] = []

    def table(self, name):
        assert name in self.tables, f"unexpected table {name!r}"
        return _Q(self, name)


class _Q:
    def __init__(self, db: _Db, name: str):
        self.db, self.name = db, name
        self.filters: List[tuple] = []
        self.order_key: Optional[str] = None
        self.rng = (0, PAGE_SIZE - 1)

    def select(self, *_cols):
        return self

    def eq(self, col, value):
        self.filters.append(("eq", col, value))
        return self

    def in_(self, col, values):
        self.filters.append(("in", col, list(values)))
        return self

    def order(self, col, desc=False):
        self.order_key = col
        return self

    def range(self, a, b):
        self.rng = (a, b)
        return self

    def execute(self):
        self.db.reads.append({"table": self.name, "filters": list(self.filters)})
        if self.name in self.db.fail:
            raise ValueError(f"{self.name}: 500 internal")
        rows = list(self.db.tables[self.name])
        if self.name not in self.db.ignore_filters:
            for op, col, value in self.filters:
                if op == "eq":
                    rows = [r for r in rows if r.get(col) == value]
                else:
                    rows = [r for r in rows if r.get(col) in value]
        if self.order_key:
            rows.sort(key=lambda r: str(r.get(self.order_key)))
        a, b = self.rng
        return SimpleNamespace(data=rows[a: min(b, a + PAGE_SIZE - 1) + 1])


def _svc(db: _Db) -> PushDispatchService:
    svc = object.__new__(PushDispatchService)
    svc.supabase = db
    svc._push = None
    return svc


def _world(users_portfolios: Dict[str, List[tuple]]):
    """{user: [(portfolio_name, is_active, [tickers]), …]} → watchlist rows (the union of the
    user's portfolios, as `set_portfolio_tickers` guarantees) + portfolios + items."""
    watch, portfolios, items = [], [], []
    for uid, plist in users_portfolios.items():
        union: List[str] = []
        for name, active, tickers in plist:
            pid = f"p-{uid}-{name}"
            portfolios.append({"id": pid, "user_id": uid, "is_active": active})
            for t in tickers:
                items.append({"portfolio_id": pid, "ticker": t})
                if t.strip().upper() not in [u.strip().upper() for u in union]:
                    union.append(t)
        for t in union:
            watch.append({"user_id": uid, "ticker": t.strip().upper()})
    return watch, portfolios, items


def _db(users_portfolios, **kw) -> _Db:
    watch, portfolios, items = _world(users_portfolios)
    return _Db(watch=watch, portfolios=portfolios, items=items, **kw)


# ── the audience of a ticker alert ───────────────────────────────────────────


def test_only_the_active_portfolio_counts():
    """The owner's case: NVDA sits in another portfolio, not the current one."""
    db = _db({
        "active_holder": [("Real", True, ["NVDA", "AAPL"])],
        "inactive_only": [("Real", True, ["AAPL"]), ("Old", False, ["NVDA"])],
        "both": [("Real", True, ["NVDA"]), ("Old", False, ["NVDA"])],
    })
    assert _svc(db)._read_portfolio_holders("NVDA") == ["active_holder", "both"]


def test_no_active_portfolio_means_no_ticker_alerts():
    """Owner: "No ticker alerts" — a watchlist row alone, or only inactive portfolios."""
    db = _db({"no_flag": [("Real", False, ["NVDA"])]})
    db.tables["watchlist_items"].append({"id": "wl-x", "user_id": "no_groups", "ticker": "NVDA"})
    assert _svc(db)._read_portfolio_holders("NVDA") == []


def test_tickers_are_matched_upper_case_and_trimmed():
    db = _db({"u1": [("Real", True, ["NVDA"])]})
    assert _svc(db)._read_portfolio_holders(" nvda ") == ["u1"]
    watch_reads = [r for r in db.reads if r["table"] == "watchlist_items"]
    assert ("eq", "ticker", "NVDA") in watch_reads[0]["filters"]
    # A stored item that is not canonical is still compared trimmed and upper-cased.
    holdings = _svc(db)._active_holdings(["u1"], ["nvda"])
    assert holdings == {"u1": ["NVDA"]}


def test_a_stored_lower_case_item_is_compared_after_normalising():
    db = _db({"u1": [("Real", True, ["NVDA"])]})
    db.ignore_filters.add("portfolio_items")          # the row comes back whatever it says
    db.tables["portfolio_items"][0]["ticker"] = "nvda "
    assert _svc(db)._active_holdings(["u1"], ["NVDA"]) == {"u1": ["NVDA"]}


def test_a_crypto_pair_is_its_own_symbol():
    """Migration 160 stores the canonical pair; a bare BTC is a different instrument."""
    db = _db({"coin": [("Real", True, ["BTCUSD"])]})
    assert _svc(db)._read_portfolio_holders("btcusd") == ["coin"]
    assert _svc(db)._read_portfolio_holders("BTC") == []


@pytest.mark.parametrize("table", ["portfolios", "portfolio_items", "watchlist_items"])
def test_a_failed_read_raises_and_never_falls_back(table):
    db = _db({"u1": [("Real", True, ["NVDA"])]})
    db.fail.add(table)
    with pytest.raises(ValueError):
        _svc(db)._read_portfolio_holders("NVDA")


@pytest.mark.parametrize("table", ["portfolios", "portfolio_items"])
def test_the_logging_form_answers_nobody_at_error(table, caplog):
    """NEVER the watchlist instead: that is the over-broad audience this replaced."""
    db = _db({"u1": [("Real", True, ["NVDA"])]})
    db.fail.add(table)
    with caplog.at_level(logging.ERROR, logger=pds.logger.name):
        assert _svc(db).portfolio_holders_of("NVDA") == []
    assert any(r.levelno == logging.ERROR and "NVDA" in r.getMessage()
               and "no alerts this cycle" in r.getMessage() for r in caplog.records)


def test_450_candidates_are_read_in_chunks_of_200():
    users = {f"u{i:03d}": [("Real", True, ["NVDA"])] for i in range(450)}
    db = _db(users)
    got = _svc(db)._read_portfolio_holders("NVDA")
    assert len(got) == 450
    portfolio_reads = [r for r in db.reads if r["table"] == "portfolios"]
    sizes = [len(next(v for op, c, v in r["filters"] if c == "user_id")) for r in portfolio_reads]
    assert sizes == [200, 200, 50]
    assert all(("eq", "is_active", True) in r["filters"] for r in portfolio_reads)


def test_a_filter_that_did_not_apply_can_only_narrow():
    """PostgREST answering every row (an unapplied filter) must never widen the audience."""
    db = _db({
        "holder": [("Real", True, ["NVDA"])],
        "stranger": [("Real", True, ["NVDA"]), ("Old", False, ["TSLA"])],
    })
    db.tables["watchlist_items"] = [r for r in db.tables["watchlist_items"]
                                    if r["user_id"] == "holder"]
    db.ignore_filters.update({"portfolios", "portfolio_items"})
    # Only "holder" is a candidate; the fake hands back the stranger's and the inactive rows.
    assert _svc(db)._read_portfolio_holders("NVDA") == ["holder"]
    assert _svc(db)._active_holdings(["holder"], ["NVDA", "TSLA"]) == {"holder": ["NVDA"]}


def test_an_inactive_portfolio_returned_by_an_unapplied_filter_is_dropped():
    """The candidate's OWN inactive portfolio holds the ticker; `is_active` comes back unfiltered."""
    db = _db({"switched": [("Real", True, ["AAPL"]), ("Old", False, ["NVDA"])]})
    db.ignore_filters.update({"portfolios", "portfolio_items"})
    assert _svc(db)._read_portfolio_holders("NVDA") == []
    assert _svc(db)._active_holdings(["switched"], ["NVDA", "AAPL"]) == {"switched": ["AAPL"]}


def test_many_tickers_keep_each_users_own_subset_in_order():
    db = _db({
        "a": [("Real", True, ["CCC", "AAA"])],
        "b": [("Real", True, ["BBB"]), ("Old", False, ["AAA"])],
        "c": [("Real", True, ["ZZZ"])],
    })
    got = _svc(db)._active_holdings(["a", "b", "c", "a", None, ""], ["aaa", "BBB", "CCC", ""])
    assert got == {"a": ["AAA", "CCC"], "b": ["BBB"]}


def test_nothing_to_ask_reads_nothing():
    db = _db({"u1": [("Real", True, ["NVDA"])]})
    assert _svc(db)._active_holdings([], ["NVDA"]) == {}
    assert _svc(db)._active_holdings(["u1"], ["", None]) == {}
    assert db.reads == []


# ── notify_watchers ──────────────────────────────────────────────────────────


def _fanout_recorder(svc):
    sent: List[Dict[str, Any]] = []

    async def _notify_users(users, **kw):
        sent.append({"users": list(users), **kw})
        return len(users)

    svc.notify_users = _notify_users
    return sent


@pytest.mark.asyncio
async def test_notify_watchers_alerts_active_holders_only():
    db = _db({
        "in_real": [("Real", True, ["NVDA"])],
        "in_old": [("Real", True, ["AAPL"]), ("Old", False, ["NVDA"])],
    })
    svc = _svc(db)
    sent = _fanout_recorder(svc)
    n = await svc.notify_watchers(ticker="NVDA", title="NVDA +12.0%", body="b",
                                  dedup_key="move:NVDA:2026-12-03", kind=nk.KIND_TICKER_MOVE)
    assert n == 1 and sent[0]["users"] == ["in_real"]


@pytest.mark.asyncio
async def test_a_failed_narrowing_sends_nothing_and_strict_raises(caplog):
    db = _db({"u1": [("Real", True, ["NVDA"])]})
    db.fail.add("portfolios")
    svc = _svc(db)
    sent = _fanout_recorder(svc)
    kw = dict(ticker="NVDA", title="t", body="b", dedup_key="k", kind=nk.KIND_EARNINGS_RESULT)
    assert await svc.notify_watchers(**kw) == 0
    with pytest.raises(WatcherLookupFailed, match="NVDA"):
        await svc.notify_watchers(**kw, strict=True)
    assert sent == [], "a failed narrowing must never reach the watchlist candidates"


@pytest.mark.asyncio
async def test_unless_claimed_is_asked_about_holders_only():
    db = _db({
        "holder": [("Real", True, ["NVDA"])],
        "elsewhere": [("Real", True, ["AAPL"]), ("Old", False, ["NVDA"])],
    })
    svc = _svc(db)
    asked: List[List[str]] = []
    svc._holders_of = lambda users, keys: (asked.append(list(users)) or set())
    _fanout_recorder(svc)
    await svc.notify_watchers(ticker="NVDA", title="t", body="b", dedup_key="k",
                              kind=nk.KIND_EARNINGS_RESULT, unless_claimed=["k2"])
    assert asked == [["holder"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [nk.KIND_WHALE_13F, nk.KIND_CONGRESS_TRADE, nk.KIND_PRICE_ALERT])
async def test_notify_watchers_refuses_a_kind_with_another_audience(kind, caplog):
    db = _db({"u1": [("Real", True, ["NVDA"])]})
    svc = _svc(db)
    sent = _fanout_recorder(svc)
    with caplog.at_level(logging.ERROR, logger=pds.logger.name):
        n = await svc.notify_watchers(ticker="NVDA", title="t", body="b", dedup_key="k", kind=kind)
    assert n == 0 and sent == [] and db.reads == []
    assert any("refused" in r.getMessage() for r in caplog.records)


# ── whale follows ────────────────────────────────────────────────────────────


def test_followers_of_whale_reads_the_follow_table_only():
    db = _Db(follows=[{"user_id": "f1", "whale_id": "w1"}, {"user_id": "f2", "whale_id": "w2"}])
    assert _svc(db).followers_of_whale("w1") == ["f1"]
    assert {r["table"] for r in db.reads} == {"whale_follows", "users"}


def test_a_failed_follower_read_is_nobody_at_error(caplog):
    db = _Db()
    db.fail.add("whale_follows")
    with caplog.at_level(logging.ERROR, logger=pds.logger.name):
        assert _svc(db).followers_of_whale("w1") == []
    assert any(r.levelno == logging.ERROR and "w1" in r.getMessage() for r in caplog.records)


def test_follows_among_answers_the_pairs_that_still_follow():
    db = _Db(follows=[{"user_id": "u1", "whale_id": "w1"}, {"user_id": "u2", "whale_id": "w2"}])
    got = _svc(db)._follows_among(["u1", "u2", "u3"], ["w1", "w2"])
    assert got == {("u1", "w1"), ("u2", "w2")}
    assert _svc(db)._follows_among([], ["w1"]) == set()


# ── the quiet-hours wake re-check ────────────────────────────────────────────


def _held(uid, key, kind, route, body="B"):
    now_iso = datetime.now(timezone.utc).isoformat()
    return {"user_id": uid, "dedup_key": key, "kind": kind, "attempts": 1,
            "deliver_after": now_iso, "claimed_at": now_iso,
            "title": "T", "body": body, "route": route}


def test_the_wake_recheck_follows_each_kinds_audience():
    db = _db({
        "kept": [("Real", True, ["NVDA"])],
        "switched": [("Real", True, ["AAPL"]), ("Old", False, ["NVDA"])],
    })
    db.tables["whale_follows"] = [{"id": "wf-1", "user_id": "kept", "whale_id": "w1"}]
    rows = [
        _held("kept", "k1", nk.KIND_TICKER_MOVE, {"ticker": "NVDA"}),
        _held("switched", "k2", nk.KIND_TICKER_MOVE, {"ticker": "NVDA"}),
        _held("kept", "k3", nk.KIND_EARNINGS_RESULT, {}),                 # no ticker
        _held("kept", "k4", nk.KIND_WHALE_13F, {"ticker": "NVDA", "whale_id": "w1"}),
        _held("switched", "k5", nk.KIND_CONGRESS_TRADE, {"ticker": "NVDA", "whale_id": "w1"}),
        _held("switched", "k6", nk.KIND_PRICE_ALERT, {"ticker": "NVDA"}),  # explicit: untouched
        _held("kept", "k7", nk.KIND_WHALE_13F, {"ticker": "NVDA"}),        # no investor
        _held("kept", "k8", "kind_removed_from_the_registry", {"ticker": "NVDA"}),
    ]
    found = _svc(db)._audience_at_wake(rows)
    assert found.unread == set() and found.reworded == {}
    assert found.lost == {
        ("switched", "k2"): "ticker no longer in the active portfolio",
        ("kept", "k3"): "no ticker on its route to re-check",
        ("switched", "k5"): "no longer follows this investor, or the plan hides them",
        ("kept", "k7"): "no investor on its route to re-check",
    }


def _flush(svc, rows):
    """`flush_deferred` over `rows`: the real loop and re-check, the bulk reads and APNs stubbed."""
    marks: List[Dict[str, Any]] = []
    delivered: List[str] = []
    svc.bodies = {}
    svc.rewrites = []

    def _mark(uid, key, state, *, error=None, sent=False, only_if_state=None, attempts=None):
        marks.append({"user": uid, "key": key, "state": state, "error": error})

    async def _deliver(recipient, kind, *, dedup_key, body, **_kw):
        delivered.append(dedup_key)
        svc.bodies[dedup_key] = body
        return True

    svc._rewrite_text = lambda uid, key, title, body: svc.rewrites.append((uid, key, body))

    svc.mark_state = _mark
    svc._claim_due = lambda limit: rows
    svc._devices_bulk = lambda ids: {u: [{"token": "t", "environment": "sandbox"}] for u in ids}
    svc.unread_counts_bulk = lambda ids: {}
    svc._preferences_bulk = lambda ids: {u: {} for u in ids}
    svc._category_counts_bulk = lambda ids, category, cutoffs: {}
    svc._deliver = _deliver
    stats = asyncio.run(svc.flush_deferred())
    return stats, marks, delivered


def test_a_held_alert_for_a_ticker_moved_out_overnight_is_not_buzzed():
    db = _db({
        "kept": [("Real", True, ["NVDA"])],
        "switched": [("Real", True, ["AAPL"]), ("Old", False, ["NVDA"])],
    })
    rows = [_held("kept", "k1", nk.KIND_TICKER_MOVE, {"ticker": "NVDA"}),
            _held("switched", "k2", nk.KIND_TICKER_MOVE, {"ticker": "NVDA"})]
    stats, marks, delivered = _flush(_svc(db), rows)
    assert delivered == ["k1"]
    assert stats["suppressed"] == 1 and stats["sent"] == 1
    assert marks == [{"user": "switched", "key": "k2", "state": STATE_FAILED,
                      "error": "suppressed on flush: ticker no longer in the active portfolio"}]


def test_a_failed_recheck_puts_ticker_rows_back_and_still_sends_a_price_alert(caplog):
    db = _db({"u1": [("Real", True, ["NVDA"])]})
    db.fail.add("portfolios")
    rows = [_held("u1", "k1", nk.KIND_TICKER_MOVE, {"ticker": "NVDA"}),
            _held("u1", "k2", nk.KIND_PRICE_ALERT, {"ticker": "NVDA"})]
    with caplog.at_level(logging.ERROR, logger=pds.logger.name):
        stats, marks, delivered = _flush(_svc(db), rows)
    assert delivered == ["k2"], "a price alert the user set always fires"
    assert stats["requeued"] == 1
    assert marks == [{"user": "u1", "key": "k1", "state": STATE_DEFERRED,
                      "error": "audience re-check unread at flush attempt 1 — requeued"}]
    assert any("re-check of active portfolios failed" in r.getMessage() for r in caplog.records)
    # An unjudged hand-out: the user's clock was never looked at, so a night-hold row keeps
    # its one night hold for the next wake (review 2026-12-03).
    assert pds._last_hand_out_unjudged({"last_error": marks[0]["error"]})


def test_a_failed_recheck_on_the_last_attempt_ends_the_row():
    db = _db({"u1": [("Real", True, ["NVDA"])]})
    db.fail.add("portfolio_items")
    row = _held("u1", "k1", nk.KIND_EARNINGS_UPCOMING, {"ticker": "NVDA"})
    row["attempts"] = PushDispatchService.MAX_FLUSH_ATTEMPTS
    stats, marks, delivered = _flush(_svc(db), [row])
    assert delivered == [] and stats["failed"] == 1
    assert marks[0]["state"] == STATE_FAILED and "gave up" in marks[0]["error"]


def test_a_held_whale_alert_after_an_unfollow_is_not_buzzed():
    db = _Db(follows=[{"user_id": "still", "whale_id": "w1"}])
    rows = [_held("still", "k1", nk.KIND_CONGRESS_TRADE, {"ticker": "NVDA", "whale_id": "w1"}),
            _held("gone", "k2", nk.KIND_CONGRESS_TRADE, {"ticker": "NVDA", "whale_id": "w1"})]
    stats, marks, delivered = _flush(_svc(db), rows)
    assert delivered == ["k1"]
    assert marks == [{"user": "gone", "key": "k2", "state": STATE_FAILED,
                      "error": "suppressed on flush: no longer follows this investor, or the plan hides them"}]


def test_the_two_reads_fail_apart():
    """One table's outage must not spend every other row's attempts (review 2026-12-03)."""
    db = _db({"u1": [("Real", True, ["NVDA"])]})
    db.tables["whale_follows"] = [{"id": "wf-1", "user_id": "u1", "whale_id": "w1"}]
    db.fail.add("whale_follows")
    rows = [_held("u1", "k1", nk.KIND_TICKER_MOVE, {"ticker": "NVDA"}),
            _held("u1", "k2", nk.KIND_WHALE_13F, {"ticker": "NVDA", "whale_id": "w1"})]
    stats, marks, delivered = _flush(_svc(db), rows)
    assert delivered == ["k1"]
    assert [m["key"] for m in marks] == ["k2"] and marks[0]["state"] == STATE_DEFERRED

    db = _db({"u1": [("Real", True, ["NVDA"])]})
    db.tables["whale_follows"] = [{"id": "wf-1", "user_id": "u1", "whale_id": "w1"}]
    db.fail.add("portfolio_items")
    found = _svc(db)._audience_at_wake(rows)
    assert found.unread == {("u1", "k1")} and found.lost == {}


def test_a_bug_in_the_recheck_holds_every_audience_row_and_nothing_else(caplog):
    db = _db({"u1": [("Real", True, ["NVDA"])]})
    svc = _svc(db)

    def _boom(rows):
        raise TypeError("bug")

    svc._audience_at_wake = _boom
    rows = [_held("u1", "k1", nk.KIND_TICKER_MOVE, {"ticker": "NVDA"}),
            _held("u1", "k2", nk.KIND_PRICE_ALERT, {"ticker": "NVDA"})]
    with caplog.at_level(logging.ERROR, logger=pds.logger.name):
        stats, marks, delivered = _flush(svc, rows)
    assert delivered == ["k2"]
    assert [(m["key"], m["state"]) for m in marks] == [("k1", STATE_DEFERRED)]
    assert any("audience re-check failed" in r.getMessage() for r in caplog.records)


def test_an_admin_test_row_is_never_rechecked():
    """`POST /admin/notifications/test` addresses the admin by hand: a held test must arrive."""
    db = _Db()                                            # no portfolio, no follow at all
    rows = [_held("admin", f"{pds.ADMIN_TEST_KEY_PREFIX}ticker_move:x", nk.KIND_TICKER_MOVE,
                  {"ticker": "AAPL"}),
            _held("admin", f"{pds.ADMIN_TEST_KEY_PREFIX}congress_trade:x", nk.KIND_CONGRESS_TRADE,
                  {"ticker": "AAPL"})]
    found = _svc(db)._audience_at_wake(rows)
    assert found == pds.WakeAudience() and db.reads == []
    stats, marks, delivered = _flush(_svc(db), rows)
    assert sorted(delivered) == sorted(r["dedup_key"] for r in rows) and marks == []


def test_a_held_whale_body_drops_in_your_portfolio_once_the_ticker_leaves():
    from app.services.notification_senders.smart_money_sender import whale_copy

    # congress_trade: whale_13f ships OFF by default, so its rows would stop at the preference.
    held_body = whale_copy("Fund B", "bought", ["NVDA"], "$5.0M")[1]
    plain = whale_copy("Fund B", "bought", ["NVDA"], "$5.0M", in_portfolio=False)[1]
    db = _db({"kept": [("Real", True, ["NVDA"])],
              "moved": [("Real", True, ["AAPL"]), ("Old", False, ["NVDA"])]})
    db.tables["whale_follows"] = [{"id": "wf-1", "user_id": "kept", "whale_id": "w1"},
                                  {"id": "wf-2", "user_id": "moved", "whale_id": "w1"}]
    route = {"ticker": "NVDA", "whale_id": "w1"}
    rows = [_held("kept", "k1", nk.KIND_CONGRESS_TRADE, route, body=held_body),
            _held("moved", "k2", nk.KIND_CONGRESS_TRADE, route, body=held_body),
            _held("moved", "k3", nk.KIND_CONGRESS_TRADE, route, body=plain)]
    svc = _svc(db)
    stats, marks, delivered = _flush(svc, rows)
    assert sorted(delivered) == ["k1", "k2", "k3"], "a follower still gets the alert"
    assert svc.bodies == {"k1": held_body, "k2": plain, "k3": plain}
    assert svc.rewrites == [("moved", "k2", plain)], "the inbox row is reworded too"


def test_an_unreadable_portfolio_drops_the_claim_but_still_sends_the_whale_alert():
    from app.services.notification_senders.smart_money_sender import whale_copy

    held_body = whale_copy("Fund B", "sold", ["NVDA"], "$5.0M")[1]
    db = _Db(follows=[{"user_id": "u1", "whale_id": "w1"}])
    db.fail.add("portfolios")
    rows = [_held("u1", "k1", nk.KIND_WHALE_13F, {"ticker": "NVDA", "whale_id": "w1"},
                  body=held_body)]
    found = _svc(db)._audience_at_wake(rows)
    assert found.unread == set() and found.lost == {}
    assert found.reworded == {("u1", "k1"): whale_copy("Fund B", "sold", ["NVDA"], "$5.0M",
                                                       in_portfolio=False)[1]}


# ── the registry ─────────────────────────────────────────────────────────────


def test_every_kind_declares_its_audience_and_the_sets_are_pinned():
    assert nk.kinds_with_audience(nk.AUDIENCE_ACTIVE_PORTFOLIO) == {
        "ticker_move", "earnings_upcoming", "earnings_result", "earnings_live", "insider_trade"}
    assert nk.kinds_with_audience(nk.AUDIENCE_WHALE_FOLLOWERS) == {"whale_13f", "congress_trade"}
    assert nk.kinds_with_audience(nk.AUDIENCE_EXPLICIT) == {
        "price_alert", "price_alert_split", "research_complete", "research_failed",
        "profile_match"}
    assert set().union(*(nk.kinds_with_audience(a) for a in nk._VALID_AUDIENCES)) == \
        set(nk.NOTIFICATION_KINDS)
    with pytest.raises(ValueError):
        nk.kinds_with_audience("everyone")


def test_an_audience_is_required_and_validated():
    base = dict(
        key="x", preference_key="notify_x", master_preference_key=None, default_on=True,
        category="app", interruption_level="active", thread_id="t",
        respects_quiet_hours=True, route_kind="ticker", label="X",
    )
    with pytest.raises(TypeError):
        nk.NotificationKind(**base)                     # no default: a new kind must say
    nk.NotificationKind(**base, audience=nk.AUDIENCE_ACTIVE_PORTFOLIO)
    with pytest.raises(ValueError, match="unknown audience"):
        nk.NotificationKind(**base, audience="watchlist")
    with pytest.raises(ValueError, match="route_kind='ticker'"):
        nk.NotificationKind(**{**base, "route_kind": "report"},
                            audience=nk.AUDIENCE_WHALE_FOLLOWERS)


# ── no sender reaches the broad selectors ───────────────────────────────────


def _code(path: Path) -> str:
    """Source without comments or docstrings: prose next to a fix names every token."""
    out = []
    for tok in tokenize.generate_tokens(io.StringIO(path.read_text()).readline):
        if tok.type == tokenize.COMMENT:
            continue
        if tok.type == tokenize.STRING and tok.string.lstrip("rbuRBU").startswith(('"""', "'''")):
            continue
        out.append(tok.string)
    return " ".join(out)


def test_no_sender_names_a_master_watchlist_selector():
    files = sorted((_BACKEND / "app/services/notification_senders").glob("*.py")) + [
        _BACKEND / "app/services/updates_insight_sweeper.py",
        _BACKEND / "app/api/v1/endpoints/admin.py",
    ]
    offenders = [f.name for f in files
                 if re.search(r"\b(watchers_of|watchers_of_any|_read_watchers)\b", _code(f))]
    assert offenders == []
    assert not hasattr(PushDispatchService, "watchers_of")
    assert not hasattr(PushDispatchService, "watchers_of_any")


def test_notify_watchers_reads_the_portfolio_holders():
    src = _code_of(PushDispatchService.notify_watchers)
    assert "self._read_portfolio_holders if strict else self.portfolio_holders_of" in src
    assert "_read_watchers" not in src
    holders = _code_of(PushDispatchService._read_portfolio_holders)
    assert "self._active_holdings(" in holders


def _code_of(fn) -> str:
    return "\n".join(l for l in inspect.getsource(fn).splitlines()
                     if not l.strip().startswith("#"))


# ── the admin preview ────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch):
    from app.api.v1.endpoints import admin as admin_mod

    monkeypatch.setattr(admin_mod, "_authorize_admin", lambda user, token: None)
    return admin_mod


def _preview(admin_mod, svc, monkeypatch, **kw):
    monkeypatch.setattr(pds, "get_push_dispatch_service", lambda: svc)
    svc.resolve_recipients = lambda ids, kind, now: {}
    return asyncio.run(admin_mod.preview_notification(
        x_admin_token="t", user={"id": "admin-1"}, **{"ticker": None, "whale_id": None,
                                                      "limit": 25, **kw}))


def test_the_preview_uses_each_kinds_audience(admin, monkeypatch):
    from fastapi import HTTPException

    db = _db({"holder": [("Real", True, ["NVDA"])],
              "elsewhere": [("Real", True, ["AAPL"]), ("Old", False, ["NVDA"])]})
    db.tables["whale_follows"] = [{"id": "wf-1", "user_id": "fan", "whale_id": "w1"}]
    svc = _svc(db)
    assert _preview(admin, svc, monkeypatch, kind="ticker_move", ticker="NVDA")["audience"] == 1
    assert _preview(admin, svc, monkeypatch, kind="whale_13f", whale_id="w1")["audience"] == 1
    assert _preview(admin, svc, monkeypatch, kind="price_alert")["audience"] == 1  # the caller
    with pytest.raises(HTTPException) as e:
        _preview(admin, svc, monkeypatch, kind="ticker_move")
    assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        _preview(admin, svc, monkeypatch, kind="congress_trade", ticker="NVDA")
    assert e.value.status_code == 400
    db.fail.add("portfolios")
    with pytest.raises(HTTPException) as e:
        _preview(admin, svc, monkeypatch, kind="earnings_result", ticker="NVDA")
    assert e.value.status_code == 503
    db.fail.add("whale_follows")
    with pytest.raises(HTTPException) as e:
        _preview(admin, svc, monkeypatch, kind="whale_13f", whale_id="w1")
    assert e.value.status_code == 503, "a failed follower read is not \"nobody follows\""
