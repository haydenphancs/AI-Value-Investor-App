"""THE DOWNGRADE HOLD (owner, 2026-12-21, "Fix it now"; migration 225).

A Max subscriber who downgrades to Pro keeps Max until the Max period ends: the downgrade takes
effect at the renewal. Apple charges that renewal up to 24 h BEFORE the period ends, and its
DID_RENEW moved the lineage's row to Pro at once (198: one row per lineage), so
`reconcile_user_tier` mirrored users.tier = pro straight away. The account that paid for Max got
Pro limits and the PRO badge for its last day, while its credits correctly stayed on the Max
period (196 never cuts a running paid period short).

The fix (`IAPService._downgrade_hold`): users.tier keeps the tier of the paid period in force while
that period ends within 48 h, is not revoked, has no refund in the register, and a lower-tier row
of its OWN lineage that Apple charged as a RENEWAL (`subscriptions.transaction_reason`, 225)
already describes the next period. At the period's end the hourly sweep brings users.tier down
with no Apple delivery (`IAPService._reconcile_ended_holds`). Credits are never touched.

What these pin, beyond the happy path: a refund inside the window drops the tier at once, a
PURCHASE or a NULL reason never holds, Sandbox never holds, another lineage's renewal never holds,
the hold never outlives its period nor starts more than 48 h before its end, the credits are
byte-for-byte what they are with the hold switched off, a database without 225 (or with a stale
schema cache, or a failing probe) records every purchase exactly as today, a failed read raises
rather than guess, and the sweep step counts its failures, never raises and retries.

Each test drives the REAL `IAPService` over the ledger fake of tests/test_iap_entitlement.py,
whose RPCs run the ONE executable model of the credit SQL, plus the sweep's filters
(tests/test_subscription_expiry_sweep.py). No network, no Supabase.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import pytest

from app.config import settings
from app.services import iap_service as svc
from test_iap_entitlement import (
    _MAX, _PRO, _USER, _PgError, _jws, _ms, _row_of, _service, _txn,
    service_clock,  # noqa: F401  (a fixture)
)
from test_subscription_expiry_sweep import _Sweepable, _users_writes

_ZERO = {"scanned": 0, "expired": 0, "users_reconciled": 0, "errors": 0}


@pytest.fixture(autouse=True)
def _production_server(monkeypatch):
    """`_txn` carries no environment, so a row takes the deploy's (`IAP_ENVIRONMENT`), which
    backend/.env may set to Sandbox; and the sweep's windows assume the default grace length."""
    monkeypatch.setattr(settings, "IAP_ENVIRONMENT", "Production")
    monkeypatch.setattr(settings, "IAP_BILLING_GRACE_DAYS", 28)


class _HoldFake(_Sweepable):
    """`_Sweepable` (the ledger fake + the sweep's filters, `down`, `lose_reply`) plus:

    * the model-owned tables rendered BEFORE a query narrows them (`_SweepQ` pages a table
      without rendering it) and 198's `revoke_requested_at` on the credit periods;
    * migration 225 as switches: `reason_column` False = not applied (a read naming the column
      answers 42703, a write naming it PGRST204); `stale_cache` = applied, but PostgREST's schema
      cache has not reloaded (reads work, a write naming it answers PGRST204); `probe_down` = a
      read naming it fails with a transient error;
    * `fail_when(table, op, columns, in_columns)` → a transient error (or the exception it
      returns);
    * `calls`: every executed (table, op, columns, in_columns).
    """

    def __init__(self, *a, reason_column=True, **k):
        super().__init__(*a, **k)
        self.reason_column = reason_column
        self.stale_cache = False
        self.probe_down = False
        self.fail_when = lambda table, op, cols, ins: False
        self.calls: list = []

    def _materialize(self, table):
        super()._materialize(table)
        if table == "subscription_credit_periods":
            for row, period in zip(self.db[table], self.periods.values()):
                at = period.get("revoke_requested_at")
                row["revoke_requested_at"] = at.isoformat() if isinstance(at, datetime) else at

    def table(self, name):
        self._materialize(name)
        q = super().table(name)
        seen = {"cols": "", "ins": []}
        select, in_, execute = q.select, q.in_, q.execute

        def _select(*a, **k):
            seen["cols"] = str(a[0]) if a else "*"
            return select(*a, **k)

        def _in(col, vals):
            seen["ins"].append(col)
            return in_(col, vals)

        def _execute():
            op, cols, ins = q._op, seen["cols"], tuple(seen["ins"])
            self.calls.append((name, op, cols, ins))
            failure = self.fail_when(name, op, cols, ins)
            if isinstance(failure, Exception):
                raise failure
            if failure:
                raise RuntimeError(f"transient: {name} {op} -> 503 Service Unavailable")
            if name == "subscriptions":
                if op == "select" and svc._REASON_COLUMN in cols:
                    if self.probe_down:
                        raise RuntimeError("transient: subscriptions select -> 503")
                    if not self.reason_column:
                        raise _PgError("42703", "column subscriptions.transaction_reason does "
                                                "not exist")
                if (op in ("insert", "update") and svc._REASON_COLUMN in (q._values or {})
                        and (not self.reason_column or self.stale_cache)):
                    raise _PgError("PGRST204", "Could not find the 'transaction_reason' column "
                                               "of 'subscriptions' in the schema cache")
            return execute()

        q.select, q.in_, q.execute = _select, _in, _execute
        return q

    def probes(self) -> list:
        return [c for c in self.calls
                if c[:2] == ("subscriptions", "select") and svc._REASON_COLUMN in c[2]]

    def writes_naming_the_reason(self) -> list:
        return [e for e in self.log if e[:2] in (("insert", "subscriptions"),
                                                 ("update", "subscriptions"))
                and svc._REASON_COLUMN in (e[2] if len(e) > 2 else {})]


def _register_began(sb, at):
    """198 applied and its register recording since `at` (Rules A″ and D read this instant)."""
    sb.register[("Production", "txn-first-ever")] = {
        "otid": "txn-first-ever", "user": None, "tier": None, "period_end": None,
        "revocation_date": None, "applied_at": at, "rev": None, "rr": None, "created": at}


def _note(ntype, at, status=None):
    note = {"notificationType": ntype, "subtype": "", "signedDate": _ms(at)}
    if status is not None:
        note["data"] = {"status": status}
    return note


def _max_purchase(u, em, *, env=None):
    extra = {"environment": env} if env else {}
    return _jws(product=_MAX, txn_id="txn-m", original="txn-g", signed_at=u, expires_in_days=None,
                expiresDate=_ms(em), appAccountToken=_USER, transactionReason="PURCHASE",
                purchaseDate=_ms(u), **extra)


def _downgrade_renewal(em, charged, *, reason="RENEWAL", env=None, txn_id="txn-d"):
    """The Pro renewal of lineage txn-g that Apple charged at `charged`, for the period after
    `em` (one calendar month, as Apple's monthly renewals end)."""
    extra = {}
    if reason is not None:
        extra["transactionReason"] = reason
    if env:
        extra["environment"] = env
    return _txn(product=_PRO, txn_id=txn_id, expires_in_days=None,
                expiresDate=_ms(svc._one_month_after(em)), originalTransactionId="txn-g",
                signedDate=_ms(charged), appAccountToken=_USER, purchaseDate=_ms(charged),
                **extra)


def _max_then_early_downgrade(move, *, sb=None, s=None, s_renewal=None, reason="RENEWAL",
                              relay=False, used=300, max_env=None, renewal_env=None,
                              before_renewal=None):
    """Max bought at `u` (its paid period P runs [u, em], em one calendar month later; `sb.u`),
    300 spent; Apple charged the Pro downgrade's renewal 24 h before em, and it is delivered 20 h
    before em (DID_RENEW, or relayed by the app from `Transaction.updates`), through `s_renewal`
    when given (another process). Returns (sb, s, em)."""
    u = datetime.now(timezone.utc).replace(microsecond=0)
    em = svc._one_month_after(u)
    sb = sb if sb is not None else _HoldFake(schema="lineage")
    sb.u = u
    _register_began(sb, u - timedelta(days=40))
    s = s if s is not None else _service(sb)
    move(sb, u)
    s.apply_verified_transaction(_USER, _max_purchase(u, em, env=max_env))
    if used and sb.model is not None:
        sb.credits["used"] = used
    if before_renewal is not None:
        before_renewal(sb, s)
    charged, delivered = em - timedelta(hours=24), em - timedelta(hours=20)
    move(sb, delivered)
    renewal = _downgrade_renewal(em, charged, reason=reason, env=renewal_env)
    via = s_renewal if s_renewal is not None else s
    if relay:
        via.apply_verified_transaction(_USER, renewal)
    else:
        via.apply_notification(_note("DID_RENEW", delivered, 1), renewal)
    return sb, s, em


def _credits(sb):
    """The credit state, without the model's global ids: balance, the period in force and every
    ledger row's reason and amounts."""
    m = sb.model
    p = m.paid_period or {}
    return (m.total, m.used,
            tuple(p.get(k) for k in ("tier", "otid", "start", "end", "allocation", "carried")),
            [(r["reason"], r["delta"], r["granted_delta"], r["purchased_delta"]) for r in m.ledger])


def _credit_read(sb):
    """What any credit read runs (`ensure_credit_period`)."""
    sb.rpc("ensure_credit_period", {"p_user_id": _USER}).execute()


# ── The fix ──────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("relay", [False, True], ids=["webhook", "client-relay"])
def test_a_downgrades_early_renewal_keeps_the_higher_tier_until_its_period_ends(
        relay, service_clock):
    sb, s, em = _max_then_early_downgrade(service_clock, relay=relay)
    row = _row_of(sb, "txn-g")
    assert (row["tier"], row["status"], row["transaction_reason"]) == ("pro", "active", "RENEWAL")
    assert sb._tier() == "premium", "the account that paid for Max keeps Max for its last day"
    period = sb.model.paid_period
    assert (period["tier"], period["end"]) == ("premium", em) and sb.remaining == 3700
    hold = s.downgrade_hold(_USER)
    assert (hold["tier"], hold["period_end"], hold["original_transaction_id"]) == (
        "premium", em.isoformat(), "txn-g")
    assert s.effective_tier(_USER) == "premium"

    # The Max period ends: no row expires and no notification arrives. The hourly sweep ends it.
    service_clock(sb, em + timedelta(minutes=1))
    assert s.sweep_expired_subscriptions() == {
        "scanned": 0, "expired": 0, "users_reconciled": 1, "errors": 0}
    assert sb._tier() == "pro"
    assert sb.model.paid_period["tier"] == "pro" and sb.remaining == 1200
    assert s.downgrade_hold(_USER) is None

    # Settled: the next pass reads nothing per account and writes nothing.
    writes = len(_users_writes(sb))
    service_clock(sb, em + timedelta(hours=1))
    assert s.sweep_expired_subscriptions() == _ZERO
    assert len(_users_writes(sb)) == writes


def test_a_redelivered_renewal_during_the_hold_keeps_it(service_clock):
    """Apple retries a DID_RENEW, the app relays the same transaction: still Max, the same paid
    period, nothing granted twice."""
    sb, s, em = _max_then_early_downgrade(service_clock)
    ledger, period = len(sb.model.ledger), dict(sb.model.paid_period)
    service_clock(sb, em - timedelta(hours=10))
    charged = em - timedelta(hours=24)
    s.apply_notification(_note("DID_RENEW", em - timedelta(hours=10), 1),
                         _downgrade_renewal(em, charged))
    s.apply_verified_transaction(_USER, _downgrade_renewal(em, charged))
    assert _row_of(sb, "txn-g")["transaction_reason"] == "RENEWAL"
    assert sb._tier() == "premium" and sb.model.paid_period == period
    assert sb.remaining == 3700 and len(sb.model.ledger) == ledger


def test_before_migration_198_nothing_is_held(service_clock):
    """The hold reads the register (198) for a refund; without it, today's behaviour."""
    sb, s, em = _max_then_early_downgrade(service_clock, sb=_HoldFake(schema="legacy"))
    assert sb.db["subscriptions"][0]["tier"] == "pro" and sb._tier() == "pro"
    assert s.downgrade_hold(_USER) is None


# ── Credits: never touched ───────────────────────────────────────────────────────────────────

def _credits_timeline(move, monkeypatch, *, hold, second_lineage=False):
    """The same story with the hold on or forced off: (tier timeline, credit states), a credit
    read at each step."""
    with monkeypatch.context() as mp:
        if not hold:
            mp.setattr(svc.IAPService, "_downgrade_hold", lambda self, *a, **k: None)

        def pro_on_its_own_lineage(sb, s):
            # A second Apple ID pays for Pro on the same account (migration 198, "One
            # allocation"): bought a day into the Max period.
            bought = sb.now + timedelta(days=1)
            move(sb, bought)
            s.apply_verified_transaction(_USER, _jws(
                product=_PRO, txn_id="txn-b1", original="txn-b", signed_at=bought,
                expires_in_days=None, expiresDate=_ms(svc._one_month_after(bought)),
                appAccountToken=_USER, transactionReason="PURCHASE", purchaseDate=_ms(bought)))

        sb, s, em = _max_then_early_downgrade(
            move, before_renewal=pro_on_its_own_lineage if second_lineage else None)
        tiers, states = [sb._tier()], []
        _credit_read(sb)
        states.append(_credits(sb))
        for at in (em - timedelta(hours=10), em + timedelta(minutes=1), em + timedelta(days=2)):
            move(sb, at)
            s.sweep_expired_subscriptions()
            _credit_read(sb)
            tiers.append(sb._tier())
            states.append(_credits(sb))
        return tiers, states


@pytest.mark.parametrize("second_lineage", [False, True], ids=["one-lineage", "two-lineages"])
def test_the_credits_are_exactly_what_they_are_without_the_hold(
        second_lineage, service_clock, monkeypatch):
    held_tiers, held = _credits_timeline(service_clock, monkeypatch, hold=True,
                                         second_lineage=second_lineage)
    plain_tiers, plain = _credits_timeline(service_clock, monkeypatch, hold=False,
                                           second_lineage=second_lineage)
    assert held_tiers == ["premium", "premium", "pro", "pro"]
    assert plain_tiers == ["pro", "pro", "pro", "pro"]
    assert held == plain, "the hold moved the credits"


# ── A refund never keeps the higher tier ──────────────────────────────────────────────────────

@pytest.mark.parametrize("client", [False, True], ids=["webhook", "client-relay"])
def test_a_max_refund_inside_the_window_drops_the_tier_at_once(client, service_clock):
    """The refund is recorded in the register BEFORE any row decision, and its reconcile runs
    BEFORE its keyed clawback revokes the period — so the hold reads the register."""
    sb, s, em = _max_then_early_downgrade(service_clock)
    assert sb._tier() == "premium"
    refunded = em - timedelta(hours=12)
    service_clock(sb, refunded + timedelta(minutes=1))
    refund = dict(_max_purchase(sb.u, em), revocationDate=_ms(refunded),
                  signedDate=_ms(refunded))
    if client:
        s.apply_verified_transaction(_USER, refund)
    else:
        s.apply_notification(_note("REFUND", refunded, 5), refund)
    assert sb._tier() == "pro"
    assert sb.periods[("txn-g", em)]["revoked_at"] is not None, "the Max period is clawed back"
    assert s.downgrade_hold(_USER) is None
    # And the sweep at the period's end has nothing to do.
    service_clock(sb, em + timedelta(minutes=1))
    assert s.sweep_expired_subscriptions()["errors"] == 0 and sb._tier() == "pro"


@pytest.mark.parametrize("stamp", ["revoked_at", "revoke_requested_at"])
def test_a_revoked_period_never_holds(stamp, service_clock):
    """A period the clawback revoked, or one a keyed clawback asked to revoke (198's
    `revoke_paid_period` can answer `still_in_force` and leave only the request)."""
    sb, s, em = _max_then_early_downgrade(service_clock)
    assert s.effective_tier(_USER) == "premium"
    sb.periods[("txn-g", em)][stamp] = em - timedelta(hours=21)
    assert sb.model.paid_period["end"] == em, "still the period in force"
    assert s.effective_tier(_USER) == "pro"
    assert s.downgrade_hold(_USER) is None


def test_a_refund_of_another_period_of_the_lineage_does_not_end_the_hold(service_clock):
    """Only a refund of the period in force counts (the register record whose period ends at
    the period's end); an older month's refund of the same lineage is history."""
    sb, s, em = _max_then_early_downgrade(service_clock)
    sb.register[("Production", "txn-old")] = {
        "otid": "txn-g", "user": _USER, "tier": "premium",
        "period_end": em - timedelta(days=31), "revocation_date": em - timedelta(days=40),
        "applied_at": em - timedelta(days=60), "rev": em - timedelta(days=40), "rr": None,
        "created": em - timedelta(days=60)}
    assert s.effective_tier(_USER) == "premium"
    # A REVERSED refund of the period in force is no refund either.
    rec = next(r for r in sb.register.values() if r.get("period_end") == em)
    rec["rev"], rec["rr"] = em - timedelta(hours=30), em - timedelta(hours=25)
    assert s.effective_tier(_USER) == "premium"
    rec["rr"] = None
    assert s.effective_tier(_USER) == "pro"


# ── Only a downgrade's RENEWAL holds ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("reason", ["PURCHASE", None, "UPGRADE"],
                         ids=["purchase", "no-reason", "unknown-reason"])
def test_only_a_renewal_holds(reason, service_clock, caplog):
    """A lower tier BOUGHT (PURCHASE), a payload without a reason, or a value Apple does not
    document: users.tier follows the row at once, exactly as before 225."""
    with caplog.at_level(logging.WARNING, logger="app.services.iap_service"):
        sb, s, em = _max_then_early_downgrade(service_clock, reason=reason, relay=True)
    row = _row_of(sb, "txn-g")
    assert row["tier"] == "pro", "the row applied (else this test proves nothing)"
    assert row["transaction_reason"] == ("PURCHASE" if reason == "PURCHASE" else None)
    assert sb._tier() == "pro" and s.downgrade_hold(_USER) is None
    if reason == "UPGRADE":
        assert any("unknown transactionReason" in r.getMessage() for r in caplog.records)
    # Nothing past the account's own rows and its comp floor is read for it.
    before = len(sb.calls)
    s.effective_tier(_USER)
    assert {c[0] for c in sb.calls[before:]} == {"subscriptions", "users"}


def test_a_same_tier_renewal_reads_nothing_more(service_clock):
    """Max renewing as Max: the top tier is never held (no read past the rows and the comp
    floor), and the sweep at the old period's end reads no account."""
    u = datetime.now(timezone.utc).replace(microsecond=0)
    em = svc._one_month_after(u)
    sb = _HoldFake(schema="lineage")
    _register_began(sb, u - timedelta(days=40))
    s = _service(sb)
    service_clock(sb, u)
    s.apply_verified_transaction(_USER, _max_purchase(u, em))
    charged = em - timedelta(hours=24)
    service_clock(sb, charged)
    s.apply_notification(_note("DID_RENEW", charged, 1), _txn(
        product=_MAX, txn_id="txn-m2", expires_in_days=None,
        expiresDate=_ms(svc._one_month_after(em)), originalTransactionId="txn-g",
        signedDate=_ms(charged), appAccountToken=_USER, transactionReason="RENEWAL",
        purchaseDate=_ms(charged)))
    before = len(sb.calls)
    assert s.effective_tier(_USER) == "premium"
    assert {c[0] for c in sb.calls[before:]} == {"subscriptions", "users"}
    service_clock(sb, em + timedelta(minutes=1))
    before = len(sb.calls)
    assert s.sweep_expired_subscriptions() == _ZERO
    per_account = [c for c in sb.calls[before:] if c[:2] == ("subscriptions", "select")
                   and c[2] == "*" and not c[3]]
    assert per_account == [] and sb._tier() == "premium"


def test_every_write_stores_its_own_transactions_reason(service_clock):
    """The stored reason always describes the stored transaction: a PURCHASE never inherits the
    RENEWAL it replaced, and a payload without one stores NULL."""
    u = datetime.now(timezone.utc).replace(microsecond=0)
    em = svc._one_month_after(u)
    sb = _HoldFake(schema="lineage")
    _register_began(sb, u - timedelta(days=40))
    s = _service(sb)
    service_clock(sb, u)
    s.apply_verified_transaction(_USER, _max_purchase(u, em))
    assert _row_of(sb, "txn-g")["transaction_reason"] == "PURCHASE"
    charged = em - timedelta(hours=2)
    service_clock(sb, charged)
    s.apply_notification(_note("DID_RENEW", charged, 1), _txn(
        product=_MAX, txn_id="txn-m2", expires_in_days=None,
        expiresDate=_ms(svc._one_month_after(em)), originalTransactionId="txn-g",
        signedDate=_ms(charged), appAccountToken=_USER, transactionReason="renewal ",
        purchaseDate=_ms(charged)))
    assert _row_of(sb, "txn-g")["transaction_reason"] == "RENEWAL"
    e3 = svc._one_month_after(em)
    charged = e3 - timedelta(hours=2)
    service_clock(sb, charged)
    s.apply_notification(_note("DID_RENEW", charged, 1), _txn(
        product=_MAX, txn_id="txn-m3", expires_in_days=None,
        expiresDate=_ms(svc._one_month_after(e3)), originalTransactionId="txn-g",
        signedDate=_ms(charged), appAccountToken=_USER, purchaseDate=_ms(charged)))
    row = _row_of(sb, "txn-g")
    assert row["transaction_id"] == "txn-m3" and row["transaction_reason"] is None


def test_the_reason_parser():
    assert svc._transaction_reason({"transactionReason": "RENEWAL"}) == "RENEWAL"
    assert svc._transaction_reason({"transactionReason": " purchase "}) == "PURCHASE"
    for raw in (None, "", "   "):
        assert svc._transaction_reason({"transactionReason": raw}) is None
    assert svc._transaction_reason({}) is None
    assert svc._transaction_reason({"transactionReason": "UPGRADE"}) is None
    assert svc._transaction_reason({"transactionReason": 7}) is None


# ── The window: never before 48 h, never after the end ────────────────────────────────────────

def test_the_hold_never_outlives_its_period_nor_starts_more_than_48_hours_before_its_end(
        service_clock):
    """The same stored rows, the clock moved across both bounds (the 48 h bound is the same
    `_SUPERSEDED_CHARGE_LEAD` within which a lower-tier renewal is a downgrade's renewal at all)."""
    sb, s, em = _max_then_early_downgrade(service_clock)
    lead = svc._SUPERSEDED_CHARGE_LEAD
    for at, tier in ((em - lead - timedelta(seconds=1), "pro"),
                     (em - lead, "premium"),
                     (em - timedelta(hours=20), "premium"),
                     (em - timedelta(seconds=1), "premium"),
                     (em, "pro"),
                     (em + timedelta(minutes=1), "pro")):
        service_clock(sb, at)
        assert s.effective_tier(_USER) == tier, at - em


def test_any_reconcile_after_the_end_brings_the_tier_down_without_the_sweep(service_clock):
    """A delivery or a verify after the period's end reconciles to the lower tier on its own;
    the sweep then finds users.tier already settled and reads no account."""
    sb, s, em = _max_then_early_downgrade(service_clock)
    service_clock(sb, em + timedelta(seconds=1))
    assert s.reconcile_user_tier(_USER) == "pro" and sb._tier() == "pro"
    assert sb.model.paid_period["tier"] == "pro" and sb.remaining == 1200
    before = len(sb.calls)
    service_clock(sb, em + timedelta(minutes=1))
    assert s.sweep_expired_subscriptions() == _ZERO
    assert not [c for c in sb.calls[before:] if c[0] == "subscriptions" and "user_id" in c[3]]


# ── Sandbox, other lineages, the comp floor ──────────────────────────────────────────────────

def test_sandbox_never_holds(service_clock):
    """TestFlight / App Review: no paid period exists in Sandbox, and no Sandbox row is read as a
    downgrade's renewal — nothing past the account's rows and its comp floor is read."""
    sb, s, em = _max_then_early_downgrade(service_clock, max_env="Sandbox", renewal_env="Sandbox")
    assert not sb.periods, "no paid period in Sandbox"
    assert s.downgrade_hold(_USER) is None
    before = len(sb.calls)
    assert s.effective_tier(_USER) == sb._tier()
    assert {c[0] for c in sb.calls[before:]} == {"subscriptions", "users"}


def test_a_sandbox_renewal_row_never_holds_a_production_period(service_clock):
    sb, s, em = _max_then_early_downgrade(service_clock)
    assert s.effective_tier(_USER) == "premium"
    _row_of(sb, "txn-g")["environment"] = "Sandbox"
    assert s.effective_tier(_USER) == "pro"


def test_another_lineages_renewal_never_holds(service_clock):
    """A second Apple ID's Pro renews (RENEWAL) while this lineage's Max period ends; this
    lineage's own downgrade renewal carried no reason. Only a renewal of the period's OWN lineage
    is the downgrade that replaces it."""
    def pro_renewing_on_its_own_lineage(sb, s):
        renewed = sb.now + timedelta(days=2)
        service_clock(sb, renewed)
        s.apply_verified_transaction(_USER, _jws(
            product=_PRO, txn_id="txn-b2", original="txn-b", signed_at=renewed,
            expires_in_days=None, expiresDate=_ms(svc._one_month_after(renewed)),
            appAccountToken=_USER, transactionReason="RENEWAL", purchaseDate=_ms(renewed)))
        assert _row_of(sb, "txn-b")["transaction_reason"] == "RENEWAL"

    sb, s, em = _max_then_early_downgrade(service_clock, reason=None,
                                          before_renewal=pro_renewing_on_its_own_lineage)
    assert _row_of(sb, "txn-g")["tier"] == "pro"
    assert sb.model.paid_period["otid"] == "txn-g" and sb.model.paid_period["end"] == em
    assert sb._tier() == "pro" and s.downgrade_hold(_USER) is None


def test_a_lower_tier_row_that_does_not_describe_a_later_period_never_holds(service_clock):
    """Only a renewal for the period AFTER the one in force replaces it: a lower-tier row ending
    with it (within `_OLDER_PERIOD_MARGIN`) describes nothing that waits for it."""
    sb, s, em = _max_then_early_downgrade(service_clock)
    assert s.effective_tier(_USER) == "premium"
    _row_of(sb, "txn-g")["current_period_end"] = (em + timedelta(seconds=30)).isoformat()
    assert s.effective_tier(_USER) == "pro"


def test_two_lineages_hold_on_the_periods_own_renewal(service_clock):
    """The account also pays for Pro on a second Apple ID ("One allocation", 198): the Max
    period's own lineage downgrades early, and that is what holds."""
    def pro_on_its_own_lineage(sb, s):
        bought = sb.now + timedelta(days=1)
        service_clock(sb, bought)
        s.apply_verified_transaction(_USER, _jws(
            product=_PRO, txn_id="txn-b1", original="txn-b", signed_at=bought,
            expires_in_days=None, expiresDate=_ms(svc._one_month_after(bought)),
            appAccountToken=_USER, transactionReason="PURCHASE", purchaseDate=_ms(bought)))

    sb, s, em = _max_then_early_downgrade(service_clock, before_renewal=pro_on_its_own_lineage)
    assert sb._tier() == "premium" and s.downgrade_hold(_USER)["original_transaction_id"] == "txn-g"
    service_clock(sb, em + timedelta(minutes=1))
    assert s.sweep_expired_subscriptions()["users_reconciled"] == 1 and sb._tier() == "pro"


@pytest.mark.parametrize("comp, during, after", [
    ("pro", "premium", "pro"),
    ("premium", "premium", "premium"),
])
def test_the_comp_floor_still_floors(comp, during, after, service_clock):
    """max(paid, comp, hold): a comp-Pro account is held at Max and comes back to Pro; a comp-Max
    account is Max throughout, its users.tier never rewritten by the sweep."""
    sb, s, em = _max_then_early_downgrade(service_clock)
    sb.db["users"][0]["comp_tier"] = comp
    s.reconcile_user_tier(_USER)
    assert sb._tier() == during
    writes = len(_users_writes(sb))
    service_clock(sb, em + timedelta(minutes=1))
    result = s.sweep_expired_subscriptions()
    assert sb._tier() == after and result["errors"] == 0
    if comp == "premium":
        assert result == _ZERO and len(_users_writes(sb)) == writes, "an unchanged account is " \
                                                                      "not rewritten"


def test_the_sweep_reads_no_account_whose_lower_row_was_bought_not_renewed(service_clock):
    """A comp-Max account (App Review, testers) that bought Pro: users.tier names the ended Max
    period's tier, but no RENEWAL of its lineage waits, so the sweep reads no account and writes
    nothing (the hold's signature is checked on the batch read)."""
    sb, s, em = _max_then_early_downgrade(service_clock, reason="PURCHASE", relay=True)
    sb.db["users"][0]["comp_tier"] = "premium"
    s.reconcile_user_tier(_USER)
    assert sb._tier() == "premium"
    writes, before = len(_users_writes(sb)), len(sb.calls)
    service_clock(sb, em + timedelta(minutes=1))
    assert s.sweep_expired_subscriptions() == _ZERO
    per_account = [c for c in sb.calls[before:] if c[:2] == ("subscriptions", "select")
                   and c[2] == "*" and not c[3]]
    assert per_account == [] and len(_users_writes(sb)) == writes


# ── The display agrees with the mirrored tier ────────────────────────────────────────────────

def test_the_displayed_subscription_agrees_with_users_tier(service_clock):
    sb, s, em = _max_then_early_downgrade(service_clock)
    rows = [r for r in sb.db["subscriptions"] if r.get("user_id") == _USER]
    assert svc.pick_display_subscription(rows)["tier"] == "pro", "the row, as before"
    shown = svc.pick_display_subscription(rows, hold=s.downgrade_hold(_USER))
    assert (shown["tier"], shown["current_period_end"]) == (sb._tier(), em.isoformat())
    assert shown["status"] == "active" and rows[0]["tier"] == "pro", "a copy; the row untouched"
    service_clock(sb, em + timedelta(minutes=1))
    s.sweep_expired_subscriptions()
    shown = svc.pick_display_subscription(rows, hold=s.downgrade_hold(_USER))
    assert shown["tier"] == sb._tier() == "pro"


def test_a_hold_that_does_not_outrank_the_row_changes_nothing_displayed():
    row = {"tier": "premium", "status": "active", "updated_at": "2026-12-01T00:00:00+00:00",
           "current_period_end": (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()}
    for hold in (None, {}, {"tier": "pro", "period_end": "x"},
                 {"tier": "premium", "period_end": "x"}, {"tier": "bogus", "period_end": "x"}):
        assert svc.pick_display_subscription([row], hold=hold) is row
    assert svc.pick_display_subscription([], hold={"tier": "premium", "period_end": "x"}) is None


# ── Migration 225 applied by hand: before it, during a stale cache, a failing probe ──────────

def test_before_migration_225_every_purchase_is_recorded_and_nothing_is_held(service_clock):
    sb = _HoldFake(schema="lineage", reason_column=False)
    sb, s, em = _max_then_early_downgrade(service_clock, sb=sb)
    row = _row_of(sb, "txn-g")
    assert (row["tier"], row["status"], row["transaction_id"]) == ("pro", "active", "txn-d")
    assert svc._REASON_COLUMN not in row and sb.writes_naming_the_reason() == []
    assert sb._tier() == "pro", "exactly today's behaviour"
    assert len(sb.probes()) == 1, "absent is remembered between writes"
    service_clock(sb, em + timedelta(minutes=1))
    assert s.sweep_expired_subscriptions() == _ZERO


def test_applying_225_takes_effect_without_a_restart(service_clock):
    """The column appears while the process runs: re-probed after `_LINEAGE_REPROBE_SECONDS`, and
    the next write stores the reason."""
    sb = _HoldFake(schema="lineage", reason_column=False)

    def apply_225(sb, s):
        assert s._reason_col is False
        sb.reason_column = True
        s._reason_col_probed_at -= svc._LINEAGE_REPROBE_SECONDS + 1

    sb, s, em = _max_then_early_downgrade(service_clock, sb=sb, before_renewal=apply_225)
    assert _row_of(sb, "txn-g")["transaction_reason"] == "RENEWAL" and sb._tier() == "premium"
    assert s._reason_col is True


def test_a_schema_cache_that_has_not_reloaded_never_fails_a_purchase(service_clock, caplog):
    """225 applied, PostgREST's schema cache not reloaded yet: a write naming the column answers
    PGRST204. It is retried without that column alone (the ordering key and the environment
    stay), and the column is left out until it is probed again."""
    sb = _HoldFake(schema="lineage")
    sb.stale_cache = True
    with caplog.at_level(logging.WARNING, logger="app.services.iap_service"):
        sb, s, em = _max_then_early_downgrade(service_clock, sb=sb)
    row = _row_of(sb, "txn-g")
    assert row["tier"] == "pro" and svc._REASON_COLUMN not in row
    assert row["environment"] == "Production" and row.get("last_event_at") is not None
    assert sb._tier() == "pro", "no reason stored, nothing held: today's behaviour"
    assert s._reason_col is False
    assert sum("retrying without it" in r.getMessage() for r in caplog.records) == 1, \
        "the second write did not name the column again"


@pytest.mark.parametrize("prior_has_it", [False, True])
def test_a_failing_probe_never_blocks_a_write(prior_has_it, service_clock):
    """A transient error on the probe: the write names the column only when the row as read
    carries it (`select("*")` returns every column the table has), and nothing is remembered.

    prior_has_it: the Max was recorded by a process whose probe worked; the renewal reaches a
    FRESH process whose probe fails. Otherwise the probe fails from the first write on."""
    sb = _HoldFake(schema="lineage")
    s = _service(sb)
    if prior_has_it:
        fresh = _service(sb)

        def the_probe_starts_failing(sb, _s):
            sb.probe_down = True

        sb, s, em = _max_then_early_downgrade(service_clock, sb=sb, s=s, s_renewal=fresh,
                                              before_renewal=the_probe_starts_failing)
        assert _row_of(sb, "txn-g")["transaction_reason"] == "RENEWAL"
        assert sb._tier() == "premium", "the hold works through a failing probe"
        assert getattr(fresh, "_reason_col", None) is None, "a transient failure is not cached"
        assert len(sb.probes()) == 2
    else:
        sb.probe_down = True
        sb, s, em = _max_then_early_downgrade(service_clock, sb=sb, s=s)
        row = _row_of(sb, "txn-g")
        assert (row["tier"], row["transaction_id"]) == ("pro", "txn-d"), "both purchases recorded"
        assert svc._REASON_COLUMN not in row and sb.writes_naming_the_reason() == []
        assert sb._tier() == "pro" and getattr(s, "_reason_col", None) is None
        assert len(sb.probes()) == 2, "probed again on the next write"


# ── A failed read raises: never a guess ──────────────────────────────────────────────────────

@pytest.mark.parametrize("table", ["user_credits", "subscription_credit_periods",
                                   "subscription_transactions"])
def test_a_failed_read_inside_the_hold_raises_rather_than_guess(table, service_clock):
    """"No hold" would drop a Max payer for a day, "hold" could keep a refunded one on Max: the
    delivery answers 503 (`IAPError`) and the mirror is left as it was."""
    sb, s, em = _max_then_early_downgrade(service_clock)
    assert sb._tier() == "premium"
    sb._fail.add(table)
    with pytest.raises(svc.IAPError):
        s.effective_tier(_USER)
    with pytest.raises(svc.IAPError):
        s.reconcile_user_tier(_USER)
    assert sb._tier() == "premium"


def test_without_196s_paid_period_column_nothing_is_held(service_clock, caplog):
    sb, s, em = _max_then_early_downgrade(service_clock)
    sb.fail_when = lambda t, op, cols, ins: (
        _PgError("42703", "column user_credits.paid_period_id does not exist")
        if t == "user_credits" and "paid_period_id" in cols else False)
    with caplog.at_level(logging.WARNING, logger="app.services.iap_service"):
        assert s.effective_tier(_USER) == "pro"
    assert any("paid_period_id missing" in r.getMessage() for r in caplog.records)


def test_a_balance_naming_another_accounts_period_never_holds(service_clock, caplog):
    sb, s, em = _max_then_early_downgrade(service_clock)
    sb._materialize("subscription_credit_periods")
    real = sb._materialize

    def foreign(table):
        real(table)
        if table == "subscription_credit_periods":
            for row in sb.db[table]:
                row["user_id"] = "11110000-ffff-4eee-8ddd-ccccbbbbaaaa"

    sb._materialize = foreign
    with caplog.at_level(logging.WARNING, logger="app.services.iap_service"):
        assert s.effective_tier(_USER) == "pro"
    assert any("names period" in r.getMessage() for r in caplog.records)


# ── The sweep step: counted, never raised, retried ───────────────────────────────────────────

_SWEEP_FAILURES = {
    "periods": lambda t, op, cols, ins: t == "subscription_credit_periods",
    "users": lambda t, op, cols, ins: t == "users" and op == "select" and "id" in ins,
    "subscriptions": lambda t, op, cols, ins: (t == "subscriptions" and op == "select"
                                               and "user_id" in ins),
    "account": lambda t, op, cols, ins: (t == "subscriptions" and op == "select" and cols == "*"
                                         and not ins),
    "mirror": lambda t, op, cols, ins: t == "users" and op == "update",
}


@pytest.mark.parametrize("where", sorted(_SWEEP_FAILURES))
def test_a_failure_ending_a_hold_is_counted_and_the_next_pass_retries_it(where, service_clock):
    sb, s, em = _max_then_early_downgrade(service_clock)
    sb.fail_when = _SWEEP_FAILURES[where]
    service_clock(sb, em + timedelta(minutes=1))
    assert s.sweep_expired_subscriptions() == {
        "scanned": 0, "expired": 0, "users_reconciled": 0, "errors": 1}
    assert sb._tier() == "premium"
    sb.fail_when = lambda t, op, cols, ins: False
    service_clock(sb, em + timedelta(hours=1))
    assert s.sweep_expired_subscriptions() == {
        "scanned": 0, "expired": 0, "users_reconciled": 1, "errors": 0}
    assert sb._tier() == "pro" and sb.remaining == 1200


def test_the_sweep_step_never_raises_whatever_the_rows(service_clock, monkeypatch):
    """Malformed rows from the selection, and an unexpected exception from the account's own
    decision, are skipped or counted — never raised into the sweep loop."""
    sb, s, em = _max_then_early_downgrade(service_clock)
    sb._materialize("subscription_credit_periods")
    real = sb._materialize

    def with_junk(table):
        real(table)
        if table == "subscription_credit_periods":
            sb.db[table] += [
                {"id": 900, "user_id": None, "original_transaction_id": None,
                 "period_end": (em - timedelta(hours=1)).isoformat(), "tier": "premium",
                 "revoked_at": None},
                {"id": 901, "user_id": _USER, "original_transaction_id": None,
                 "period_end": (em - timedelta(hours=2)).isoformat(), "tier": "premium",
                 "revoked_at": None}]

    sb._materialize = with_junk
    monkeypatch.setattr(svc.IAPService, "effective_tier",
                        lambda self, uid: (_ for _ in ()).throw(ValueError("boom")))
    service_clock(sb, em + timedelta(minutes=1))
    assert s.sweep_expired_subscriptions() == {
        "scanned": 0, "expired": 0, "users_reconciled": 0, "errors": 1}


def test_the_sweep_leaves_an_account_alone_while_a_renewal_verdict_is_out(service_clock):
    """Like the expiry re-check: an `active` row inside the sweep's own window past its end
    means Apple's verdict is not in yet, and nothing demotes an account that early."""
    def max_on_a_second_lineage_ending_at_the_same_time(sb, s):
        bought = sb.now + timedelta(days=1)
        service_clock(sb, bought)
        s.apply_verified_transaction(_USER, _jws(
            product=_MAX, txn_id="txn-c1", original="txn-c", signed_at=bought,
            expires_in_days=None, appAccountToken=_USER, transactionReason="PURCHASE",
            purchaseDate=_ms(bought),
            expiresDate=_ms(svc._one_month_after(sb.now - timedelta(days=1)) - timedelta(hours=1))))

    sb, s, em = _max_then_early_downgrade(
        service_clock, before_renewal=max_on_a_second_lineage_ending_at_the_same_time)
    assert sb._tier() == "premium"
    service_clock(sb, em + timedelta(minutes=1))
    assert s.sweep_expired_subscriptions() == _ZERO and sb._tier() == "premium"
    service_clock(sb, em + timedelta(hours=26))
    s.sweep_expired_subscriptions()
    assert sb._tier() == "pro"


def test_the_sweep_skips_an_account_this_pass_already_reconciled(service_clock):
    """An account whose row the expiry loop just expired was reconciled there; the hold step and
    the re-check leave it alone (one reconcile per account per pass)."""
    sb, s, em = _max_then_early_downgrade(service_clock)
    reconciles = []
    real = s.reconcile_user_tier
    s.reconcile_user_tier = lambda uid: reconciles.append(uid) or real(uid)
    ended, _, _ = s._reconcile_ended_holds(em + timedelta(minutes=1), skip={_USER}, limit=500)
    assert ended == 0 and reconciles == []
    service_clock(sb, em + timedelta(minutes=1))
    assert s.sweep_expired_subscriptions()["users_reconciled"] == 1 and reconciles == [_USER]
