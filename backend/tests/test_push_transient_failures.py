"""A passing failure must not end an alert, and must not be written down as something else.

One dropped Supabase reply or one APNs 503 used to be recorded as "this user has no phone",
"already sent" or "badge 1", and each of those is final: the (user_id, dedup_key) pair is spent.
These tests drive the real dispatcher over a small stateful ledger that can fail on demand, so a
row's END STATE is what is asserted, not which helper was called.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from postgrest.exceptions import APIError

import app.services.push_dispatch_service as pds
import app.services.push_service as ps
from app.services.notification_kinds import KIND_PRICE_ALERT, KIND_TICKER_MOVE, get_kind
from app.services.push_dispatch_service import PushDispatchService
from app.services.push_service import PushOutcome, PushService
from app.utils import supabase_errors

DROPPED = httpx.RemoteProtocolError("Server disconnected")
_MOVE = get_kind(KIND_TICKER_MOVE)


@pytest.fixture(autouse=True)
def _no_real_waits(monkeypatch):
    monkeypatch.setattr(supabase_errors.time, "sleep", lambda s: None)
    monkeypatch.setattr(pds.settings, "PUSH_DRY_RUN", False)


class _Ledger:
    """Tables as lists of dicts. `fail(op, table)` may raise before (`"before"`) or after
    (`"after"`: committed, reply lost) the statement runs."""

    def __init__(self):
        self.t = {pds.TABLE: [], "device_tokens": [], "user_settings": []}
        self.fail = lambda op, table: None
        self.lock = threading.RLock()
        self.log = []

    def table(self, name):
        return _Q(self, name)

    def rpc(self, name, params):
        assert name == "claim_due_notifications"
        return _Rpc(self, params)

    def run(self, op, table, commit):
        with self.lock:
            self.log.append((op, table))
            how = self.fail(op, table)
            if how and how[0] == "before":
                raise how[1]
            out = commit()
            if how:
                raise how[1]
            return type("R", (), {"data": out})()

    def row(self, uid, key="k"):
        return next(r for r in self.t[pds.TABLE] if (r["user_id"], r["dedup_key"]) == (uid, key))


class _Rpc:
    def __init__(self, db, params):
        self.db, self.params = db, params

    def execute(self):
        def _commit():
            due = [r for r in self.db.t[pds.TABLE] if r["push_state"] == "deferred"
                   and r.get("deliver_after") and r["deliver_after"] <= self.params["p_now"]]
            for r in due[: self.params["p_limit"]]:
                r["push_state"], r["attempts"] = "pending", r["attempts"] + 1
            return [dict(r) for r in due[: self.params["p_limit"]]]
        return self.db.run("rpc", "claim", _commit)


class _Q:
    def __init__(self, db, name):
        self.db, self.name, self.op, self.payload = db, name, "select", None
        self.where, self.window, self.cap, self.sort = [], None, None, None

    def select(self, *_a, **_k): return self
    def insert(self, row): self.op, self.payload = "insert", row; return self
    def update(self, patch): self.op, self.payload = "update", patch; return self
    def eq(self, c, v): self.where.append(lambda r: r.get(c) == v); return self
    def in_(self, c, vs): self.where.append(lambda r: r.get(c) in set(vs)); return self
    def is_(self, c, _n): self.where.append(lambda r: r.get(c) is None); return self
    def gte(self, c, v): self.where.append(lambda r: (r.get(c) or "") >= v); return self
    def lte(self, c, v): self.where.append(lambda r: r.get(c) is not None and r[c] <= v); return self
    def order(self, c, desc=False): self.sort = self.sort or c; return self
    def range(self, a, b): self.window = (a, b); return self
    def limit(self, n): self.cap = n; return self

    @property
    def not_(self):
        q = self

        class _N:
            def is_(self, c, _n):
                q.where.append(lambda r: r.get(c) is not None)
                return q
        return _N()

    def execute(self):
        rows = self.db.t.setdefault(self.name, [])

        def _commit():
            if self.op == "insert":
                if any((r["user_id"], r["dedup_key"]) ==
                       (self.payload["user_id"], self.payload["dedup_key"]) for r in rows):
                    raise APIError({"code": "23505", "message": "duplicate key value"})
                rows.append({"attempts": 0, "read_at": None, "sent_at": None, "last_error": None,
                             "claimed_at": datetime.now(timezone.utc).isoformat(), **self.payload})
                return [dict(rows[-1])]
            hit = [r for r in rows if all(w(r) for w in self.where)]
            if self.op == "update":
                for r in hit:
                    r.update(self.payload)
                return [dict(r) for r in hit]
            if self.sort:
                hit = sorted(hit, key=lambda r: str(r.get(self.sort)).zfill(20))
            if self.window:
                # PostgREST clamps a page to 1,000 rows whatever is asked.
                hit = hit[self.window[0]: min(self.window[1] + 1, self.window[0] + 1000)]
            return [dict(r) for r in hit[:min(self.cap or 1000, 1000)]]
        return self.db.run(self.op, self.name, _commit)


class _Push:
    enabled = True

    def __init__(self, outcome=None):
        self.calls, self.outcome = [], outcome or (lambda uid: PushOutcome(1, 1))

    async def send_to_user(self, user_id, **kw):
        self.calls.append((user_id, kw))
        return self.outcome(user_id)


def _svc(push=None, users=("u1",)):
    svc = object.__new__(PushDispatchService)
    svc.supabase = db = _Ledger()
    svc._push = push or _Push()
    svc.resolve_route_asset_type = lambda ticker, current: None
    svc._audience_at_wake = lambda rows: pds.WakeAudience()
    for i, u in enumerate(users):
        db.t["device_tokens"].append({"id": i, "user_id": u, "token": f"aa{i:02x}",
                                      "environment": "production", "updated_at": "2026-12-01"})
    return svc, db


def _due(db, *users, attempts=0):
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    for u in users:
        db.t[pds.TABLE].append({
            "id": f"id-{u}", "user_id": u, "dedup_key": "k", "kind": KIND_TICKER_MOVE,
            "category": _MOVE.category, "title": "T", "body": "B", "route": {"ticker": "NVDA"},
            "push_state": "deferred", "deliver_after": past, "claimed_at": past,
            "attempts": attempts, "sent_at": None, "read_at": None, "last_error": None})


async def _send(svc, users=("u1",), **kw):
    return await svc.notify_users(users, kind=KIND_PRICE_ALERT, title="T", body="B",
                                  dedup_key="k", **kw)


def _failing(op, table, times, how="before", exc=DROPPED):
    left = {"n": times}

    def _f(o, t):
        if (o, t) == (op, table) and left["n"] > 0:
            left["n"] -= 1
            return how, exc
    return _f


# ── 11 / 16 / 19: an unread token list is not "no phone" ─────────────────────


@pytest.mark.asyncio
async def test_one_dropped_device_read_is_read_again_and_the_push_goes_out():
    svc, db = _svc()
    db.fail = _failing("select", "device_tokens", 1)
    assert await _send(svc) == 1
    assert db.row("u1")["push_state"] == "sent"


@pytest.mark.asyncio
async def test_an_unreadable_device_list_parks_the_alert_and_the_next_flush_sends_it():
    svc, db = _svc()
    db.fail = _failing("select", "device_tokens", 99)
    outcomes = {}
    assert await _send(svc, outcomes=outcomes) == 0
    row = db.row("u1")
    assert (row["push_state"], row["last_error"]) == ("deferred", pds.DEVICES_UNREAD)
    assert outcomes == {"u1": "claimed"} and svc._push.calls == []
    db.fail = lambda op, t: None
    stats = await svc.flush_deferred()
    assert stats["sent"] == 1 and db.row("u1")["push_state"] == "sent"


@pytest.mark.asyncio
async def test_if_the_park_cannot_be_written_the_row_says_why_never_no_device():
    svc, db = _svc()
    svc._hold_again = lambda *a, **k: False
    db.fail = _failing("select", "device_tokens", 99)
    await _send(svc)
    assert (db.row("u1")["push_state"], db.row("u1")["last_error"]) == ("failed", pds.DEVICES_UNREAD)


@pytest.mark.asyncio
async def test_a_flush_that_cannot_read_devices_requeues_and_is_bounded():
    svc, db = _svc()
    _due(db, "u1")
    db.fail = _failing("select", "device_tokens", 999)
    seen = []
    for _ in range(5):
        stats = await svc.flush_deferred()
        assert stats["no_device"] == 0
        seen.append((stats["requeued"], stats["failed"]))
    assert seen == [(1, 0), (1, 0), (0, 1), (0, 0), (0, 0)]
    row = db.row("u1")
    assert row["push_state"] == "failed" and pds.DEVICES_UNREAD in row["last_error"]


@pytest.mark.asyncio
async def test_a_user_with_no_phone_still_ends_no_device_on_both_paths():
    svc, db = _svc(users=())
    await _send(svc)
    assert db.row("u1")["push_state"] == "no_device"
    _due(db, "u2")
    stats = await svc.flush_deferred()
    assert stats["no_device"] == 1 and db.row("u2")["push_state"] == "no_device"


@pytest.mark.asyncio
async def test_dry_run_wins_over_an_unread_device_list(monkeypatch):
    monkeypatch.setattr(pds.settings, "PUSH_DRY_RUN", True)
    svc, db = _svc()
    db.fail = _failing("select", "device_tokens", 99)
    await _send(svc)
    assert db.row("u1")["push_state"] == "dry_run"


# ── 13 / 18: an unread count is not zero ─────────────────────────────────────


def _counts_fail(op, table):
    return ("before", DROPPED) if (op, table) == ("select", pds.TABLE) else None


@pytest.mark.asyncio
async def test_a_failed_unread_count_sends_no_badge_on_the_landing():
    svc, db = _svc()
    db.fail = _counts_fail
    assert await _send(svc) == 1
    assert svc._push.calls[0][1]["badge"] is None


@pytest.mark.asyncio
async def test_a_failed_unread_count_sends_no_badge_on_the_flush():
    svc, db = _svc()
    _due(db, "u1")
    svc.unread_counts_bulk = lambda ids: {u: None for u in ids}
    assert (await svc.flush_deferred())["sent"] == 1
    assert svc._push.calls[0][1]["badge"] is None


def test_the_unread_read_is_retried_and_only_the_failed_batch_is_unknown(monkeypatch):
    svc, db = _svc()
    db.t[pds.TABLE] = [{"id": 1, "user_id": "u1", "read_at": None, "push_state": "sent"}]
    db.fail = _failing("select", pds.TABLE, 2)
    assert svc.unread_counts_bulk(["u1", "u2"]) == {"u1": 1, "u2": 0}
    monkeypatch.setattr(pds, "_chunks", lambda items, size=200: [[i] for i in items])
    db.fail = _failing("select", pds.TABLE, 3)
    assert svc.unread_counts_bulk(["u2", "u1"]) == {"u2": None, "u1": 1}


# ── 24: one account cannot crowd out, or stall, the others ───────────────────


def test_a_thousand_tokens_on_one_account_leave_the_others_reachable():
    svc, db = _svc(users=())
    db.t["device_tokens"] = [
        {"id": i, "user_id": "hog", "token": f"{i:04x}", "environment": None,
         "updated_at": f"2026-12-01T00:00:{i:05d}"} for i in range(1500)
    ] + [{"id": 9999, "user_id": "victim", "token": "beef", "environment": "production",
          "updated_at": None}]
    out = svc._devices_bulk(["hog", "victim", "nobody"])
    assert out["victim"] == [{"token": "beef", "environment": "production"}]
    assert out["nobody"] == []
    assert [d["token"] for d in out["hog"]] == [f"{i:04x}" for i in range(1499, 1479, -1)]


# ── 17 / 20 / 68: APNs' passing failures ─────────────────────────────────────


def _apns(monkeypatch, answers):
    """`answers` per token: a list of status codes / exceptions / (status, headers)."""
    posts, sleeps, timeouts = [], [], []
    queue = {t: list(a) for t, a in answers.items()}

    class _Client:
        def __init__(self, **kw): timeouts.append(kw["timeout"])
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, url, **kw):
            token = url.rsplit("/", 1)[1]
            posts.append(token)
            a = queue[token].pop(0)
            if isinstance(a, Exception):
                raise a
            code, headers = a if isinstance(a, tuple) else (a, {})
            return httpx.Response(code, headers=headers, json={"reason": f"R{code}"})

    async def _sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(ps.httpx, "AsyncClient", _Client)
    monkeypatch.setattr(ps.asyncio, "sleep", _sleep)
    monkeypatch.setattr(PushService, "enabled", property(lambda self: True))
    svc = object.__new__(PushService)
    svc._provider_jwt = lambda: "jwt"
    svc.pruned = []
    svc._prune_token = svc.pruned.append
    return svc, posts, sleeps, timeouts


def _push_to(svc, *tokens):
    return svc.send_to_user("u1", title="T", body="B", devices=[{"token": t} for t in tokens])


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [
    429, 500, 503, httpx.ConnectError("x"), httpx.ConnectTimeout("x"), httpx.PoolTimeout("x")])
async def test_a_push_apns_did_not_take_is_tried_once_more(monkeypatch, first):
    svc, posts, sleeps, _ = _apns(monkeypatch, {"aa": [first, 200]})
    out = await _push_to(svc, "aa")
    assert (out.attempted, out.accepted, out.failures, out.retryable) == (1, 1, (), False)
    assert len(posts) == 2 and sleeps == [0.5]


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [
    400, 403, 410, 502, httpx.ReadTimeout("x"), httpx.RemoteProtocolError("x"),
    httpx.WriteError("x"), httpx.ReadError("x")])
async def test_a_refusal_or_an_ambiguous_drop_is_never_sent_twice(monkeypatch, first):
    """A read timeout may follow an accepted push, and a second buzz cannot be taken back."""
    svc, posts, _, _ = _apns(monkeypatch, {"aa": [first, 200]})
    out = await _push_to(svc, "aa")
    assert len(posts) == 1 and (out.accepted, out.retryable) == (0, False)
    assert len(out.failures) == 1


@pytest.mark.asyncio
async def test_retryable_needs_every_device_provably_unreached(monkeypatch):
    async def flag(answers):
        svc, *_ = _apns(monkeypatch, answers)
        out = await _push_to(svc, *answers)
        assert out.attempted == len(answers) and len(out.failures) == len(answers) - out.accepted
        return out.retryable

    assert await flag({"aa": [503, 503]}) is True
    assert await flag({"aa": [410], "bb": [503, 503]}) is True      # a dead token is definite
    assert await flag({"aa": [200], "bb": [503, 503]}) is False     # one phone buzzed
    assert await flag({"aa": [httpx.ReadTimeout("x")], "bb": [503, 503]}) is False
    assert await flag({"aa": [503, httpx.ReadTimeout("x")]}) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("header,waited", [
    ("2", 2.0), ("3600", 3.0), ("0", 0.0), ("-5", 0.5), ("nan", 0.5), ("inf", 3.0),
    ("Wed, 21 Oct 2026 07:28:00 GMT", 0.5)])
async def test_retry_after_is_honoured_but_capped(monkeypatch, header, waited):
    svc, _, sleeps, _ = _apns(monkeypatch, {"aa": [(429, {"retry-after": header}), 200]})
    assert (await _push_to(svc, "aa")).accepted == 1
    assert sleeps == [waited]


@pytest.mark.asyncio
async def test_an_unreachable_apns_gives_up_the_connect_early(monkeypatch):
    svc, _, _, timeouts = _apns(monkeypatch, {"aa": [200]})
    await _push_to(svc, "aa")
    assert (timeouts[0].connect, timeouts[0].read) == (3.0, 10.0)


@pytest.mark.asyncio
async def test_the_flush_hands_back_a_push_nobody_got_and_sends_it_next_time():
    answers = iter([PushOutcome(1, 0, ("503",), True), PushOutcome(1, 1)])
    svc, db = _svc(_Push(lambda uid: next(answers)))
    _due(db, "u1")
    first = await svc.flush_deferred()
    assert (first["requeued"], first["failed"]) == (1, 0)
    assert "503" in db.row("u1")["last_error"]
    assert (await svc.flush_deferred())["sent"] == 1


@pytest.mark.asyncio
async def test_a_long_apns_outage_still_ends_the_row():
    svc, db = _svc(_Push(lambda uid: PushOutcome(1, 0, ("503",), True)))
    _due(db, "u1")
    for _ in range(5):
        await svc.flush_deferred()
    assert db.row("u1")["push_state"] == "failed" and len(svc._push.calls) == 3


@pytest.mark.asyncio
async def test_a_real_rejection_stays_terminal_on_the_flush_and_the_landing_never_requeues():
    svc, db = _svc(_Push(lambda uid: PushOutcome(1, 0, ("400",), uid == "u2")), ("u1", "u2"))
    _due(db, "u1")
    assert (await svc.flush_deferred())["failed"] == 1
    await _send(svc, ("u2",))
    assert [db.row(u)["push_state"] for u in ("u1", "u2")] == ["failed", "failed"]


# ── 65: a redeploy between the claim and the send ────────────────────────────


@pytest.mark.asyncio
async def test_a_cancel_during_the_send_parks_the_row_for_the_next_process():
    svc, db = _svc()
    at_apns = asyncio.Event()

    async def _hang(user_id, **kw):
        at_apns.set()
        await asyncio.sleep(60)

    svc._push.send_to_user = _hang
    task = asyncio.ensure_future(_send(svc))
    await at_apns.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    row = db.row("u1")
    assert (row["push_state"], row["last_error"]) == ("deferred", pds.SEND_CANCELLED)
    assert row["deliver_after"] <= datetime.now(timezone.utc).isoformat()
    svc._push = _Push()
    assert (await svc.flush_deferred())["sent"] == 1


async def _cancel_during_claim(svc, db):
    entered, release = threading.Event(), threading.Event()

    def _slow(op, table):
        if op == "insert":
            entered.set()
            release.wait(5)
    db.fail = _slow
    task = asyncio.ensure_future(_send(svc))
    await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_a_cancel_while_the_claim_is_being_written_parks_it_too():
    svc, db = _svc()
    await _cancel_during_claim(svc, db)
    assert db.row("u1")["push_state"] == "deferred" and svc._push.calls == []


@pytest.mark.asyncio
async def test_a_cancel_never_parks_a_row_another_instance_holds():
    """The claim was a duplicate: the `pending` row belongs to a sender that is mid-POST."""
    svc, db = _svc()
    svc.claim_send("u1", "k", kind=KIND_PRICE_ALERT)
    await _cancel_during_claim(svc, db)
    assert db.row("u1")["push_state"] == "pending"


@pytest.mark.asyncio
async def test_a_cancel_after_apns_accepted_leaves_the_row_sent():
    svc, db = _svc()
    svc.claim_send("u1", "k", kind=KIND_PRICE_ALERT)
    svc.mark_state("u1", "k", "sent", sent=True)
    claim = asyncio.get_running_loop().create_future()
    claim.set_result(True)
    await svc._park_cancelled(claim, "u1", "k")
    assert db.row("u1")["push_state"] == "sent"


# ── 66: the flush never loses a batch it cannot hand back ────────────────────


@pytest.mark.asyncio
async def test_a_lost_claim_reply_is_recovered_next_cycle_with_the_attempt_given_back(monkeypatch):
    monkeypatch.setattr(pds, "CLAIM_REPLY_LOST_WAIT_SECONDS", 0.0)
    svc, db = _svc(users=("u1", "u2"))
    _due(db, "u1")
    _due(db, "u2", attempts=2)
    db.fail = _failing("rpc", "claim", 1, "after")
    assert (await svc.flush_deferred())["claimed"] == 0
    assert [db.row(u)["push_state"] for u in ("u1", "u2")] == ["pending", "pending"]
    stats = await svc.flush_deferred()
    assert (stats["claimed"], stats["sent"]) == (2, 2)
    assert [db.row(u)["attempts"] for u in ("u1", "u2")] == [1, 3]
    assert not svc._unreturned


@pytest.mark.asyncio
async def test_a_claim_that_never_committed_changes_nothing():
    svc, db = _svc()
    _due(db, "u1")
    db.fail = _failing("rpc", "claim", 1, "before")
    await svc.flush_deferred()
    assert (db.row("u1")["push_state"], db.row("u1")["attempts"]) == ("deferred", 0)
    assert (await svc.flush_deferred())["sent"] == 1


@pytest.mark.asyncio
async def test_a_row_someone_else_finished_or_took_again_is_not_handed_back(monkeypatch):
    monkeypatch.setattr(pds, "CLAIM_REPLY_LOST_WAIT_SECONDS", 0.0)
    svc, db = _svc(users=("u1", "u2", "u3"))
    _due(db, "u1", "u2", "u3")
    db.fail = _failing("rpc", "claim", 1, "after")
    await svc.flush_deferred()
    db.row("u1")["push_state"] = "sent"      # another instance finished it
    db.row("u2")["attempts"] = 2             # ...and is holding this one on a later hand-out
    stats = await svc.flush_deferred()
    assert stats["claimed"] == 1 and [c[0] for c in svc._push.calls] == ["u3"]
    assert db.row("u2")["push_state"] == "pending"


@pytest.mark.asyncio
async def test_a_failed_pre_read_does_not_stop_the_claim():
    svc, db = _svc()
    _due(db, "u1")
    db.fail = _failing("select", pds.TABLE, 1)
    assert (await svc.flush_deferred())["sent"] == 1


@pytest.mark.asyncio
async def test_the_claim_runs_even_when_the_pre_read_finds_nothing():
    svc, db = _svc()
    await svc.flush_deferred()
    assert ("rpc", "claim") in db.log


@pytest.mark.asyncio
async def test_a_requeue_that_never_lands_is_counted_stranded_and_returned_later():
    """The database went away after the claim: not `requeued`, which the row is not."""
    svc, db = _svc(_Push(lambda uid: PushOutcome(1, 0, ("503",), True)))
    _due(db, "u1")
    db.fail = lambda op, t: ("before", DROPPED) if op == "update" else None
    stats = await svc.flush_deferred()
    assert (stats["stranded"], stats["requeued"], stats["failed"]) == (1, 0, 0)
    assert db.row("u1")["push_state"] == "pending"
    # Still down: the row is kept, not forgotten.
    assert (await svc.flush_deferred())["claimed"] == 0 and svc._unreturned
    db.fail = lambda op, t: None
    svc._push = _Push()
    assert (await svc.flush_deferred())["sent"] == 1
    assert db.row("u1")["attempts"] == 2, "the failed try was spent, so the ceiling still holds"


@pytest.mark.asyncio
async def test_a_row_this_process_claimed_again_is_not_taken_back_after_it_was_sent():
    """The remembered fence equals the new hand-out's `attempts`. With the `sent` stamp lost too,
    the next cycle used to return the delivered row and buzz twice."""
    svc, db = _svc()
    _due(db, "u1")
    db.fail = _failing("rpc", "claim", 1, "before")
    await svc.flush_deferred()
    db.fail = lambda op, t: ("before", DROPPED) if op == "update" else None
    assert (await svc.flush_deferred())["sent"] == 1 and not svc._unreturned
    db.fail = lambda op, t: None
    assert (await svc.flush_deferred())["claimed"] == 0
    assert len(svc._push.calls) == 1


@pytest.mark.asyncio
async def test_a_thousand_unreturned_rows_go_back_in_a_few_writes(monkeypatch):
    monkeypatch.setattr(pds, "CLAIM_REPLY_LOST_WAIT_SECONDS", 0.0)
    users = [f"u{i}" for i in range(1000)]
    svc, db = _svc(users=())
    _due(db, *users[:600])
    _due(db, *users[600:], attempts=1)
    db.fail = _failing("rpc", "claim", 1, "after")
    await svc.flush_deferred()
    assert len(svc._unreturned) == 1000
    db.log.clear()
    svc._return_unreturned()
    assert db.log.count(("update", pds.TABLE)) == 5      # 600 and 400 rows, 200 at a time
    assert not svc._unreturned
    assert {r["push_state"] for r in db.t[pds.TABLE]} == {"deferred"}
    assert [db.row(u)["attempts"] for u in ("u0", "u999")] == [0, 1]


@pytest.mark.asyncio
async def test_a_shutdown_while_rows_go_back_never_reaches_the_claim():
    svc, db = _svc()
    _due(db, "u1")
    entered, release = threading.Event(), threading.Event()
    svc._CLAIM_SETTLE_SECONDS = 0.05

    def _slow():
        entered.set()
        release.wait(5)
    svc._return_unreturned = _slow
    task = asyncio.ensure_future(svc.flush_deferred())
    await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    await asyncio.sleep(0.2)      # the abandoned thread runs on
    assert ("rpc", "claim") not in db.log and db.row("u1")["push_state"] == "deferred"
    svc._return_unreturned = lambda: pytest.fail("the claim's thread must hold the claim alone")
    assert len(svc._claim_due(10)) == 1


@pytest.mark.asyncio
async def test_an_unreadable_audience_that_cannot_be_requeued_is_stranded_too():
    svc, db = _svc()
    _due(db, "u1")
    svc._audience_at_wake = lambda rows: pds.WakeAudience(unread={("u1", "k")})
    db.fail = lambda op, t: ("before", DROPPED) if op == "update" else None
    stats = await svc.flush_deferred()
    assert (stats["stranded"], stats["requeued"]) == (1, 0)


def test_mark_state_retries_and_says_whether_it_landed():
    svc, db = _svc()
    svc.claim_send("u1", "k", kind=KIND_PRICE_ALERT)
    db.fail = _failing("update", pds.TABLE, 2)
    assert svc.mark_state("u1", "k", "sent", sent=True) is True
    assert db.row("u1")["push_state"] == "sent"
    db.fail = _failing("update", pds.TABLE, 99)
    assert svc.mark_state("u1", "k", "failed") is False


# ── 67: a claim that failed is not a duplicate ───────────────────────────────


@pytest.mark.asyncio
async def test_a_dropped_claim_is_retried_and_sent_once():
    for how in ("before", "after"):      # never ran / committed but the reply was lost
        svc, db = _svc()
        db.fail = _failing("insert", pds.TABLE, 1, how)
        outcomes = {}
        assert await _send(svc, outcomes=outcomes) == 1, how
        assert outcomes == {"u1": "sent"} and len(svc._push.calls) == 1
        assert len(db.t[pds.TABLE]) == 1


@pytest.mark.asyncio
async def test_a_retry_that_meets_another_instances_row_does_not_send():
    """Its row is an untouched `pending` one, exactly what ours would look like."""
    svc, db = _svc()
    svc.claim_send("u1", "k", kind=KIND_PRICE_ALERT)
    db.fail = _failing("insert", pds.TABLE, 1)
    outcomes = {}
    assert await _send(svc, outcomes=outcomes) == 0
    assert outcomes == {"u1": "duplicate"} and svc._push.calls == []


def test_a_retried_claim_whose_owner_cannot_be_read_is_not_sent():
    svc, db = _svc()
    tries = iter([("after", DROPPED)])
    db.fail = lambda op, t: (next(tries, None) if op == "insert" else ("before", DROPPED))
    verdict = {}
    assert svc.claim_send("u1", "k", verdict=verdict) is False
    assert verdict == {"outcome": "claim_failed"}


def test_a_permanent_claim_error_is_not_retried():
    svc, db = _svc()
    db.fail = _failing("insert", pds.TABLE, 9, exc=APIError({"code": "PGRST204", "message": "x"}))
    verdict = {}
    assert svc.claim_send("u1", "k", verdict=verdict) is False
    assert verdict == {"outcome": "claim_failed"} and db.log.count(("insert", pds.TABLE)) == 1


@pytest.mark.asyncio
async def test_outcomes_name_every_user_and_claim_failures_counts_the_untold(caplog):
    users = ("ok", "dup", "down", "off", "capped", "nophone", "quiet")
    svc, db = _svc(users=[u for u in users if u != "nophone"])
    svc.claim_send("dup", "k", kind=KIND_PRICE_ALERT)
    blobs = {"off": {"notify_price_alerts": False}}
    svc._preferences_bulk = lambda ids: {u: blobs.get(u, {}) for u in ids}
    svc._category_counts_bulk = lambda ids, c, cut: {u: 999 if u == "capped" else 0 for u in ids}
    plain = svc.decide

    def _decide(r, kind, now):
        if r.user_id == "quiet":
            return pds.Decision("quiet", False, "quiet_hours", deliver_after=now)
        return plain(r, kind, now)
    svc.decide = _decide
    insert = _Q.insert

    class _Down(_Q):
        def insert(self, row):
            if row["user_id"] == "down":
                raise DROPPED
            return insert(self, row)
    db.table = lambda name: _Down(db, name)

    outcomes = {}
    with caplog.at_level("INFO"):
        assert await _send(svc, users, outcomes=outcomes) == 1
    assert outcomes == {"ok": "sent", "dup": "duplicate", "down": "claim_failed",
                        "off": "preference_off", "capped": "cap_reached",
                        "nophone": "claimed", "quiet": "claimed"}
    assert pds.claim_failures(outcomes) == 1
    line = next(m for m in caplog.messages if "kind=price_alert delivered" in m)
    assert "'claim_failed': 1" in line and "'duplicate': 1" in line


@pytest.mark.asyncio
async def test_a_fan_out_that_dies_marks_the_rest_error():
    svc, _ = _svc()

    def _boom(*a):
        raise RuntimeError("bug")
    svc.resolve_recipients = _boom
    outcomes = {}
    assert await _send(svc, ("u1", "u2"), outcomes=outcomes) == 0
    assert outcomes == {"u1": "error", "u2": "error"} and pds.claim_failures(outcomes) == 2


@pytest.mark.asyncio
async def test_notify_watchers_passes_the_outcomes_through():
    svc, db = _svc()
    svc.portfolio_holders_of = lambda t: ["u1"]
    db.fail = _failing("insert", pds.TABLE, 99)
    outcomes = {}
    await svc.notify_watchers(ticker="NVDA", title="T", body="B", dedup_key="k",
                              kind=KIND_TICKER_MOVE, outcomes=outcomes)
    assert outcomes == {"u1": "claim_failed"}


def _watch(svc, users):
    svc._read_portfolio_holders = lambda ticker: list(users)
    return dict(ticker="NVDA", title="T", body="B", dedup_key="k", kind=KIND_TICKER_MOVE,
                now=datetime(2026, 12, 15, 17, tzinfo=timezone.utc))


@pytest.mark.asyncio
async def test_a_strict_fan_out_raises_on_failed_claims_and_a_rerun_tells_only_the_untold():
    """The earnings senders stamp their report done on a plain count."""
    svc, db = _svc(users=("u1", "u2"))
    kw = _watch(svc, ("u1", "u2"))
    seen = {"n": 0}

    def _second_down(op, table):
        if op == "insert":
            seen["n"] += 1
            return ("before", DROPPED) if seen["n"] > 1 else None
    db.fail = _second_down
    with pytest.raises(pds.WatcherLookupFailed, match="1 of 2 claim"):
        await svc.notify_watchers(**kw, strict=True)
    db.fail = lambda op, t: None
    assert await svc.notify_watchers(**kw, strict=True) == 1
    assert [c[0] for c in svc._push.calls] == ["u1", "u2"]
    # Everyone holds the key now: duplicates are not failures.
    assert await svc.notify_watchers(**kw, strict=True) == 0


@pytest.mark.asyncio
async def test_a_holder_with_no_account_never_keeps_a_report_open():
    """An old guest's portfolio has no `public.users` row, so its claim can never be written:
    counted as a failure, that ticker's report would be retried for ever."""
    svc, db = _svc(users=("u1",))
    kw = _watch(svc, ("guest", "u1"))
    fk = APIError({"code": "23503", "message": "violates foreign key constraint"})
    db.fail = _failing("insert", pds.TABLE, 1, exc=fk)
    assert await svc.notify_watchers(**kw, strict=True) == 1
    db.fail = _failing("insert", pds.TABLE, 1, exc=fk)
    outcomes = {}
    await svc.notify_watchers(**kw, outcomes=outcomes)
    assert outcomes == {"guest": "no_account", "u1": "duplicate"}
    assert pds.claim_failures(outcomes) == 0


@pytest.mark.asyncio
async def test_failed_claims_never_raise_without_strict_or_when_the_caller_reads_them():
    svc, db = _svc()
    kw = _watch(svc, ("u1",))
    db.fail = _failing("insert", pds.TABLE, 99)
    assert await svc.notify_watchers(**kw) == 0
    outcomes = {}
    assert await svc.notify_watchers(**kw, strict=True, outcomes=outcomes) == 0
    assert pds.claim_failures(outcomes) == 1


@pytest.mark.asyncio
async def test_an_earnings_send_whose_claims_fail_gives_its_report_back(monkeypatch):
    """Through the real daily-pass sender: the raise its pass leaves the day open on."""
    from app.services.notification_senders import earnings_sender as es

    svc, db = _svc()
    _watch(svc, ("u1",))
    db.fail = _failing("insert", pds.TABLE, 99)
    monkeypatch.setattr(es, "get_push_dispatch_service", lambda: svc)
    with pytest.raises(pds.WatcherLookupFailed):
        await es._dispatch(kind=es.KIND_EARNINGS_RESULT, symbol="NVDA", when="2026-12-15",
                           title="T", body="B")


# ── second review, 2026-12-19 ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_another_instances_hand_out_is_not_taken_back_while_it_is_still_sending():
    """Two instances overlap on a deploy. A's claim RPC fails uncommitted, B claims the same rows
    (the same `attempts`) and is mid-batch when A's next cycle runs."""
    a, db = _svc()
    b, _ = _svc()
    b.supabase = db
    _due(db, "u1")
    db.fail = _failing("rpc", "claim", 1, "before")
    await a.flush_deferred()
    db.fail = lambda op, t: None
    sending, release = asyncio.Event(), asyncio.Event()

    async def _slow(user_id, **kw):
        sending.set()
        await release.wait()
        return PushOutcome(1, 1)

    b._push.send_to_user = _slow
    other = asyncio.create_task(b.flush_deferred())
    await sending.wait()
    again = await a.flush_deferred()
    release.set()
    assert (await other)["sent"] == 1
    assert again["claimed"] == 0 and a._push.calls == []


@pytest.mark.asyncio
async def test_a_landing_claim_that_committed_unheard_is_sent_by_the_flush_not_lost():
    svc, db = _svc()
    tries = iter([("after", DROPPED), ("before", DROPPED), ("before", DROPPED)])
    db.fail = lambda op, t: next(tries, None) if op == "insert" else None
    first, second = {}, {}
    await _send(svc, outcomes=first)
    db.fail = lambda op, t: None
    await _send(svc, outcomes=second)                   # the caller's retry meets its own row
    assert (first, second) == ({"u1": "claim_failed"}, {"u1": "duplicate"})
    assert (await svc.flush_deferred())["sent"] == 1
    assert (await svc.flush_deferred())["claimed"] == 0 and len(svc._push.calls) == 1


def test_a_claim_whose_owner_could_not_be_read_is_kept_for_the_flush():
    svc, db = _svc()
    tries = iter([("after", DROPPED)])
    db.fail = lambda op, t: (next(tries, None) if op == "insert" else ("before", DROPPED))
    assert svc.claim_send("u1", "k") is False
    db.fail = lambda op, t: None
    svc._return_unreturned()
    assert db.row("u1")["push_state"] == "deferred" and db.row("u1")["deliver_after"]


@pytest.mark.asyncio
async def test_a_claim_that_never_landed_leaves_nothing_behind():
    svc, db = _svc()
    db.fail = lambda op, t: ("before", DROPPED) if op == "insert" else None
    await _send(svc)
    db.fail = lambda op, t: None
    assert (await svc.flush_deferred())["claimed"] == 0
    assert db.t[pds.TABLE] == [] and not svc._unreturned


def test_a_parked_row_whose_claim_reply_was_lost_is_left_to_its_own_hour():
    svc, db = _svc()
    db.fail = lambda op, t: ("after", DROPPED) if op == "insert" else ("before", DROPPED)
    later = datetime.now(timezone.utc) + timedelta(hours=8)
    svc.claim_send("u1", "k", push_state="deferred", deliver_after=later)
    assert not svc.__dict__.get("_unreturned")
    assert db.row("u1")["deliver_after"] == later.isoformat()
