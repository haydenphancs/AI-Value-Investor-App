"""Sandbox credit packs on a Production server: at most one of each pack per account per ET month.

Finding SEC-5 (billing deep check, 2026-12-21). A Production server must accept SANDBOX
purchases (App Review tests the Production build in Sandbox: `app_store._sibling_environments`),
and Apple never charges one, yet every verified Sandbox credit pack was granted as real,
never-expiring purchased credits with no limit. Owner decision: "Cap 1 per account/month",
refined to "1 of each pack/month (Recommended)". Migration 224 (`add_sandbox_pack_credits`)
holds the cap atomically in SQL; `IAPService.apply_consumable_transaction` decides when to ask
for it; a refusal is a terminal, finishable 409 `SANDBOX_PURCHASE_LIMIT`.

Weighted toward what goes wrong:

* **The gate.** Only a payload whose VERIFIED `environment` is exactly "Sandbox", on a server
  whose `IAP_ENVIRONMENT` normalises (as `app_store._resolve_environment` does) to PRODUCTION.
  A Production purchase, a Sandbox-configured server and a payload without the field keep
  today's `add_purchased_credits` call, byte for byte.
* **The month.** America/New_York (the credit calendar), so 19:00 ET on Dec 31 (midnight UTC)
  is still December. The SQL idiom was run against Postgres 17 on 2026-12-21; the fake's month
  is pinned to what Postgres answered.
* **Never a wrong refusal.** A replay of a granted transaction is still success with nothing
  granted; another account's transaction is still PURCHASE_ALREADY_LINKED.
* **The fallback.** Until 224 is applied (PGRST202 / 42883, read from `.code`, never the text)
  the grant is uncapped with a WARNING; any other failure is a retryable 503, never uncapped.
* **The wire.** 409 in the iOS `APIErrorResponse` shape, flat string `details`, the owner's copy,
  and NO action (iOS answers it with `.goBack`; the vocabulary has no go-back value).
* **The App Review exemption** (`IAP_SANDBOX_PACK_CAP_EXEMPT_USER_IDS`, EMPTY by default). App
  Review buys every pack from ONE shared demo account on each submission, so a listed account's
  Sandbox packs are granted uncapped, each with a WARNING. By account id only, never by
  `comp_tier`; it never reaches a Production pack, a Sandbox-configured server or a refund.
* **Mutants.** Each behaviour check below is run against in-memory mutants of the real code and
  of the migration text, so none of them can pass vacuously.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import logging
import re
import textwrap
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.api.error_response import _DEFAULT_ACTIONS, _DEFAULT_STATUS, _USER_MESSAGES, ErrorCode
from app.api.v1.endpoints import billing
from app.config import settings
from app.integrations import app_store
from app.schemas.subscription import VerifyPurchaseRequest, VerifyPurchaseResponse
from app.services import credit_service as cs
from app.services import iap_service as svc
from test_credit_pack_purchase import (
    _OTHER,
    _PACK_MEGA,
    _PACK_PLUS,
    _USER,
    FakeSupabase,
    _et_month_bounds,
    _notification,
    _pack_txn,
    _PgError,
)

_MIGRATIONS = Path(__file__).resolve().parents[1] / "database" / "migrations"
_MIGRATION = _MIGRATIONS / "224_sandbox_pack_monthly_cap.sql"
_MIGRATION_117 = _MIGRATIONS / "117_purchased_credits_and_packs.sql"

# Mid-December 2026, far from any month edge, so no test depends on the wall clock.
_FIXED = datetime(2026, 12, 15, 17, 0, tzinfo=timezone.utc)
_JAN_RESET = "2027-01-01T05:00:00+00:00"          # ET midnight, Jan 1 2027 (EST = UTC-5)

_COPY = (
    "Test purchases add credits once per credit pack each month. This test purchase wasn't "
    "added, and TestFlight purchases are never charged."
)
_SIGNED = "eyJhbGciOiJFUzI1NiJ9." + "x" * 48
_RPC_PARAMS = [
    "p_transaction_id", "p_user_id", "p_product_id", "p_credits", "p_environment",
    "p_original_transaction_id", "p_price_cents", "p_app_account_token", "p_purchased_at",
]


class _CapFake(FakeSupabase):
    """`FakeSupabase` (which models 117 and 224), plus an RPC that raises instead of answering:
    a function that is not there yet, or an outage."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.raise_on: dict = {}
        self.now = lambda: _FIXED

    def rpc(self, name, params):
        if name in self.raise_on:
            self.rpcs.append((name, params))
            raise self.raise_on[name]
        return super().rpc(name, params)


_SETTING = "IAP_SANDBOX_PACK_CAP_EXEMPT_USER_IDS"


def _install(monkeypatch, server="Production", exempt="") -> _CapFake:
    fake = _CapFake()
    # `apply_consumable_transaction` builds `CreditService()`, whose __init__ calls get_supabase().
    monkeypatch.setattr(cs, "get_supabase", lambda: fake)
    # Explicit: a developer's backend/.env may say Sandbox, or list an exempt account.
    monkeypatch.setattr(settings, "IAP_ENVIRONMENT", server)
    monkeypatch.setattr(settings, _SETTING, exempt)
    return fake


@pytest.fixture
def sb(monkeypatch):
    return _install(monkeypatch)


def _service(fake) -> svc.IAPService:
    s = svc.IAPService.__new__(svc.IAPService)
    s.supabase = fake
    return s


def _sandbox(product=_PACK_PLUS, txn_id="2000000000000101", **extra):
    return _pack_txn(product=product, txn_id=txn_id, environment="Sandbox", **extra)


def _fieldless(txn_id):
    """`_to_dict` drops None values, so a verified payload can lack `environment` entirely."""
    payload = _pack_txn(txn_id=txn_id)
    payload.pop("environment")
    return payload


def _at(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def _ledger(fake) -> tuple:
    return (len(fake.db["credit_purchases"]), fake.purchased_total,
            len(fake.db["credit_transactions"]))


# ── 1. The cap on a Production server ─────────────────────────────────────────────────────

def test_the_first_sandbox_pack_of_the_month_is_granted_and_logged(sb, caplog):
    with caplog.at_level(logging.WARNING, logger="app.services.iap_service"):
        out = _service(sb).apply_verified_transaction(_USER, _sandbox())

    assert out["kind"] == "credit_pack" and out["status"] == "granted"
    assert out["credits_granted"] == 250 and out["was_replay"] is False
    assert sb.rpc_names() == ["add_sandbox_pack_credits"], "a Sandbox pack must ask for the cap"
    row = sb.purchase_row("2000000000000101", "Sandbox")
    assert row is not None and row["user_id"] == _USER and row["product_id"] == _PACK_PLUS
    assert sb.purchased_total == 250

    lines = [r.getMessage() for r in caplog.records
             if r.levelname == "WARNING" and "SANDBOX credit pack GRANTED" in r.getMessage()]
    assert len(lines) == 1, "one WARNING per free Sandbox grant on a Production server"
    assert _USER in lines[0] and "2000000000000101" in lines[0] and _PACK_PLUS in lines[0]


def test_a_second_purchase_of_the_same_pack_that_month_is_refused_and_writes_nothing(sb, caplog):
    service = _service(sb)
    service.apply_verified_transaction(_USER, _sandbox(txn_id="S-1"))
    before = _ledger(sb)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(svc.SandboxPurchaseLimit) as exc:
            service.apply_verified_transaction(_USER, _sandbox(txn_id="S-2"))

    assert exc.value.product_id == _PACK_PLUS
    assert exc.value.resets_at == _JAN_RESET
    assert _ledger(sb) == before, "a refused Sandbox pack wrote a row, a balance or a ledger line"
    assert sb.purchase_row("S-2", "Sandbox") is None
    # Its own class: none of the account / product / refund refusals, each of which the client
    # handles differently.
    assert not isinstance(exc.value, (svc.UnknownProduct, svc.PurchaseRevoked,
                                      svc.PurchaseBoundToAnotherAccount))
    refusals = [r.getMessage() for r in caplog.records
                if r.levelname == "WARNING" and "refusing SANDBOX credit pack" in r.getMessage()]
    assert len(refusals) == 1
    assert _USER in refusals[0] and "S-2" in refusals[0] and _PACK_PLUS in refusals[0]


def test_a_different_pack_in_the_same_month_is_granted(sb):
    """Per PRODUCT, not per account: App Review tests each pack."""
    service = _service(sb)
    service.apply_verified_transaction(_USER, _sandbox(_PACK_PLUS, "S-1"))

    out = service.apply_verified_transaction(_USER, _sandbox(_PACK_MEGA, "S-2"))

    assert out["status"] == "granted" and out["credits_granted"] == 1200
    assert sb.purchased_total == 250 + 1200
    with pytest.raises(svc.SandboxPurchaseLimit):
        service.apply_verified_transaction(_USER, _sandbox(_PACK_MEGA, "S-3"))


def test_another_account_has_its_own_slot(sb):
    service = _service(sb)
    service.apply_verified_transaction(_USER, _sandbox(txn_id="S-1"))
    out = service.apply_verified_transaction(_OTHER, _sandbox(txn_id="S-2"))
    assert out["status"] == "granted"


def test_a_replay_of_a_granted_sandbox_transaction_is_success_never_the_limit(sb):
    """StoreKit redelivers an unfinished transaction on every launch. Its own row is in this
    month's count, so a cap checked BEFORE the replay lookup would answer the limit instead of
    the success that lets the client finish it."""
    service = _service(sb)
    service.apply_verified_transaction(_USER, _sandbox(txn_id="S-1"))
    with pytest.raises(svc.SandboxPurchaseLimit):
        service.apply_verified_transaction(_USER, _sandbox(txn_id="S-2"))

    for _ in range(3):
        out = service.apply_verified_transaction(_USER, _sandbox(txn_id="S-1"))
        assert out["status"] == "duplicate" and out["was_replay"] is True
        assert out["credits_granted"] == 0
    # ...and still a replay next month, never a second grant.
    sb.now = lambda: _at("2027-01-10T12:00:00+00:00")
    out = service.apply_verified_transaction(_USER, _sandbox(txn_id="S-1"))
    assert out["status"] == "duplicate" and out["credits_granted"] == 0
    assert sb.purchased_total == 250


def test_another_accounts_sandbox_transaction_is_still_already_linked_not_the_limit(sb):
    service = _service(sb)
    service.apply_verified_transaction(_USER, _sandbox(txn_id="S-X"))
    with pytest.raises(svc.PurchaseBoundToAnotherAccount) as exc:
        service.apply_verified_transaction(_OTHER, _sandbox(txn_id="S-X"))
    assert not isinstance(exc.value, svc.SandboxPurchaseLimit)
    assert sb.purchased_total == 250


# ── 2. The month is America/New_York ──────────────────────────────────────────────────────

# What Postgres 17 answered on 2026-12-21 for migration 224's expression,
# `date_trunc('month', <t> AT TIME ZONE 'America/New_York') AT TIME ZONE 'America/New_York'`
# (and the same + 1 month), run in a throwaway local cluster. The fake must agree with it.
_POSTGRES_OBSERVED = [
    ("2027-01-01T04:59:59+00:00", "2026-12-01T05:00:00+00:00", "2027-01-01T05:00:00+00:00"),
    ("2027-01-01T05:00:00+00:00", "2027-01-01T05:00:00+00:00", "2027-02-01T05:00:00+00:00"),
    ("2027-07-15T12:00:00+00:00", "2027-07-01T04:00:00+00:00", "2027-08-01T04:00:00+00:00"),
]


@pytest.mark.parametrize("at, start, nxt", _POSTGRES_OBSERVED)
def test_the_fake_month_is_the_month_postgres_computes(at, start, nxt):
    got = _et_month_bounds(_at(at))
    assert (got[0].isoformat(), got[1].isoformat()) == (start, nxt)


@pytest.mark.parametrize(
    "first, second, granted",
    [
        # 23:59 ET on Dec 31, then 00:00 ET on Jan 1: a new month.
        ("2027-01-01T04:59:00+00:00", "2027-01-01T05:00:00+00:00", True),
        # Midnight UTC on Jan 1 is 19:00 ET on Dec 31: still December. A UTC month reopens here.
        ("2026-12-31T23:59:00+00:00", "2027-01-01T00:00:00+00:00", False),
        # 00:00 ET Jan 1 and 23:59:59 ET Jan 31: one month.
        ("2027-01-01T05:00:00+00:00", "2027-02-01T04:59:59+00:00", False),
        ("2027-01-31T23:00:00+00:00", "2027-02-01T05:00:00+00:00", True),
        # Under daylight time the month starts at 04:00 UTC.
        ("2027-03-31T12:00:00+00:00", "2027-04-01T03:59:59+00:00", False),
        ("2027-03-31T12:00:00+00:00", "2027-04-01T04:00:00+00:00", True),
    ],
    ids=["dec31_2359_ET__jan1_0000_ET", "utc_new_year_is_still_december_in_ET",
         "first_to_last_second_of_january", "february_opens_a_slot",
         "march_31_2359_EDT_still_march", "april_opens_at_04_utc"],
)
def test_the_cap_resets_at_et_midnight_on_the_first(sb, first, second, granted):
    service = _service(sb)
    sb.now = lambda: _at(first)
    service.apply_verified_transaction(_USER, _sandbox(txn_id="S-1"))

    sb.now = lambda: _at(second)
    if granted:
        out = service.apply_verified_transaction(_USER, _sandbox(txn_id="S-2"))
        assert out["status"] == "granted" and sb.purchased_total == 500
    else:
        with pytest.raises(svc.SandboxPurchaseLimit) as exc:
            service.apply_verified_transaction(_USER, _sandbox(txn_id="S-2"))
        assert exc.value.resets_at == _et_month_bounds(_at(second))[1].isoformat()
        assert sb.purchased_total == 250


# ── 3. Everything else keeps today's path ─────────────────────────────────────────────────

def _no_sandbox_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if "SANDBOX credit pack" in r.getMessage() or "SANDBOX PACK CAP" in r.getMessage()
            or "Sandbox credit pack" in r.getMessage() or "Sandbox pack cap" in r.getMessage()
            or _SETTING in r.getMessage()]


def test_a_production_pack_takes_the_unchanged_path(sb, caplog):
    service = _service(sb)
    with caplog.at_level(logging.INFO):
        for i in range(3):
            out = service.apply_verified_transaction(_USER, _pack_txn(txn_id=f"P-{i}"))
            assert out["status"] == "granted" and out["credits_granted"] == 250

    assert sb.rpc_names() == ["add_purchased_credits"] * 3
    assert sb.purchased_total == 750
    name, params = sb.rpcs[0]
    assert list(params) == _RPC_PARAMS, "the Production RPC's parameters changed"
    assert params["p_environment"] == "Production"
    assert _no_sandbox_lines(caplog) == []


@pytest.mark.parametrize("server", ["Sandbox", "SANDBOX", " sandbox "])
def test_a_sandbox_configured_server_takes_the_unchanged_path(monkeypatch, server):
    """A staging backend set to Sandbox: every purchase there is Sandbox, and none is capped."""
    fake = _install(monkeypatch, server)
    service = _service(fake)
    for i in range(2):
        out = service.apply_verified_transaction(_USER, _sandbox(txn_id=f"S-{i}"))
        assert out["status"] == "granted"
    assert fake.rpc_names() == ["add_purchased_credits"] * 2
    assert fake.purchased_total == 500


@pytest.mark.parametrize("server", ["Production", "Sandbox"])
def test_a_payload_without_an_environment_takes_the_unchanged_path(monkeypatch, server):
    """The dedup key falls back to `settings.IAP_ENVIRONMENT` when the field is missing. That
    fallback must never read as "Sandbox" for the cap: on a Sandbox server it IS "Sandbox", and
    the purchase must still not be capped."""
    fake = _install(monkeypatch, server)
    service = _service(fake)
    for i in range(2):
        out = service.apply_verified_transaction(_USER, _fieldless(f"N-{i}"))
        assert out["status"] == "granted"
    assert fake.rpc_names() == ["add_purchased_credits"] * 2
    assert fake.purchase_row("N-0", server) is not None, "the dedup key's fallback moved"


@pytest.mark.parametrize("env, capped", [("SANDBOX", True), ("PRODUCTION", False), (None, False)])
def test_a_real_library_payload_reaches_the_gate_as_its_plain_value(sb, env, capped):
    """`verify_signed_transaction` returns `_to_dict(<library model>)`: the enum becomes its
    plain value ("Sandbox"), and an absent environment is dropped, never "None"."""
    from appstoreserverlibrary.models.Environment import Environment
    from appstoreserverlibrary.models.JWSTransactionDecodedPayload import (
        JWSTransactionDecodedPayload,
    )

    payload = app_store._to_dict(JWSTransactionDecodedPayload(
        environment=getattr(Environment, env) if env else None, transactionId="L-1",
        originalTransactionId="L-1", productId=_PACK_PLUS, bundleId=settings.IAP_BUNDLE_ID,
    ))
    _service(sb).apply_verified_transaction(_USER, payload)
    assert sb.rpc_names() == ["add_sandbox_pack_credits" if capped else "add_purchased_credits"]


@pytest.mark.parametrize("raw", ["sandbox", "SANDBOX", "Xcode", "LocalTesting", "", None])
def test_only_the_exact_verified_value_sandbox_is_capped(monkeypatch, raw):
    """Apple's library yields exactly "Sandbox"; anything else is not a Sandbox purchase and
    keeps today's path (a Production server's verifier refuses every other environment)."""
    fake = _install(monkeypatch)
    payload = _pack_txn(txn_id="R-1", environment=raw)
    _service(fake).apply_verified_transaction(_USER, payload)
    assert fake.rpc_names() == ["add_purchased_credits"]


_SPELLINGS = ["Production", "PRODUCTION", " production ", "Pro_duction", "PRO DUCTION",
              "production_", "Sandbox", "sandbox", "Xcode", "Local_Testing", "LocalTesting",
              "", "   ", "prod", "Staging", None]


def _normalisation_violations(apply_fn, monkeypatch) -> list[str]:
    """For each spelling of IAP_ENVIRONMENT: is a Sandbox pack capped exactly when
    `app_store._resolve_environment` reads the setting as PRODUCTION?"""
    problems = []
    for spelling in _SPELLINGS:
        fake = _install(monkeypatch, spelling)
        try:
            expected = app_store._resolve_environment()[1] == "PRODUCTION"
        except app_store.AppStoreNotConfigured:
            expected = False
        types.MethodType(apply_fn, _service(fake))(_USER, _sandbox())
        capped = "add_sandbox_pack_credits" in fake.rpc_names()
        if capped is not expected:
            problems.append(f"IAP_ENVIRONMENT={spelling!r}: capped={capped}, app_store says "
                            f"production={expected}")
    return problems


def test_the_server_setting_is_read_exactly_as_app_store_reads_it(monkeypatch):
    assert _normalisation_violations(svc.IAPService.apply_consumable_transaction, monkeypatch) == []


# ── 4. Before migration 224 is applied, and when it fails ─────────────────────────────────

@pytest.mark.parametrize("code", ["PGRST202", "42883"])
def test_without_migration_224_the_grant_is_uncapped_with_a_warning(sb, caplog, code):
    sb.raise_on["add_sandbox_pack_credits"] = _PgError(
        code, "Could not find the function public.add_sandbox_pack_credits")
    service = _service(sb)

    with caplog.at_level(logging.WARNING, logger="app.services.credit_service"):
        first = service.apply_verified_transaction(_USER, _sandbox(txn_id="S-1"))
        second = service.apply_verified_transaction(_USER, _sandbox(txn_id="S-2"))

    assert first["credits_granted"] == second["credits_granted"] == 250, "today's behaviour"
    assert sb.rpc_names() == ["add_sandbox_pack_credits", "add_purchased_credits"] * 2
    assert sb.rpcs[1][1] == sb.rpcs[0][1], "the fallback must send the very same parameters"
    lines = [r.getMessage() for r in caplog.records
             if r.levelname == "WARNING" and "224_sandbox_pack_monthly_cap.sql" in r.getMessage()]
    assert len(lines) == 2, "one WARNING naming the migration per uncapped grant"
    assert all(_USER in line and _PACK_PLUS in line and code in line for line in lines)


_NOT_MISSING = [
    pytest.param(RuntimeError("connection reset by peer"), id="no_code"),
    pytest.param(_PgError("57014", "canceling statement due to statement timeout"), id="timeout"),
    # The TEXT says missing, the code does not: classified by `.code`, never by message.
    pytest.param(_PgError("XX000", "Could not find the function public.add_sandbox_pack_credits"),
                 id="missing_in_text_only"),
    pytest.param(_PgError("PGRST203", "Could not choose the best candidate function"),
                 id="ambiguous_overload"),
]


def _failure_violations(fake_factory) -> list[str]:
    problems = []
    for param in _NOT_MISSING:
        error = param.values[0]
        fake = fake_factory()
        fake.raise_on["add_sandbox_pack_credits"] = error
        try:
            _service(fake).apply_verified_transaction(_USER, _sandbox())
            problems.append(f"{param.id}: granted")
            continue
        except svc.IAPError as e:
            if type(e) is not svc.IAPError:
                problems.append(f"{param.id}: {type(e).__name__}, not the retryable IAPError")
        if "add_purchased_credits" in fake.rpc_names() or fake.purchased_total:
            problems.append(f"{param.id}: fell back to the UNCAPPED grant")
    return problems


def test_any_other_failure_is_retryable_and_never_uncapped(monkeypatch):
    assert _failure_violations(lambda: _install(monkeypatch)) == []


def test_an_unexpected_answer_from_the_capped_function_is_retryable(sb, monkeypatch):
    monkeypatch.setattr(sb, "_sandbox_cap", lambda params: {"outcome": "surprise"})
    with pytest.raises(svc.IAPError) as exc:
        _service(sb).apply_verified_transaction(_USER, _sandbox())
    assert type(exc.value) is svc.IAPError


def test_the_limit_is_honoured_only_from_the_capped_function(sb, monkeypatch):
    """`sandbox_limit` is TERMINAL (the client finishes the transaction). A Production grant
    that somehow answered it must stay a retryable failure, never a finished purchase."""
    real_rpc = sb.rpc

    def rpc(name, params):
        if name == "add_purchased_credits":
            sb.rpcs.append((name, params))
            data = {"outcome": "sandbox_limit", "product_id": params["p_product_id"]}
            return type("R", (), {"execute": lambda *_a, **_k: type("D", (), {"data": data})()})()
        return real_rpc(name, params)

    monkeypatch.setattr(sb, "rpc", rpc)
    with pytest.raises(svc.IAPError) as exc:
        _service(sb).apply_verified_transaction(_USER, _pack_txn(txn_id="P-1"))
    assert type(exc.value) is svc.IAPError


# ── 5. Refunds stay symmetric ─────────────────────────────────────────────────────────────

def test_a_sandbox_refund_of_a_capped_grant_claws_back_and_keeps_the_slot_used(sb):
    service = _service(sb)
    service.apply_verified_transaction(_USER, _sandbox(txn_id="S-R"))
    assert sb.purchased_total == 250

    outcome, user_id = service.apply_notification(*_notification("REFUND", _sandbox(txn_id="S-R")))

    assert outcome == "credit_pack_revoked" and user_id == _USER
    assert sb.purchased_total == 0
    assert sb.purchase_row("S-R", "Sandbox")["revoked_at"], "the refund missed the Sandbox row"
    # A refund cannot take back credits already spent (139's floor), so a refunded row keeps
    # its slot: buy → spend → refund → buy again must not mint a pack each cycle.
    with pytest.raises(svc.SandboxPurchaseLimit):
        service.apply_verified_transaction(_USER, _sandbox(txn_id="S-R2"))


def test_a_sandbox_refund_before_the_grant_leaves_a_replay_not_a_limit(sb):
    """The webhook's tombstone (a REFUND that beat the grant) is a ('Sandbox', id) row. The
    saved pre-refund JWS re-POSTed must collide with it as a replay (nothing granted), not be
    answered with the cap, and not be granted."""
    service = _service(sb)
    outcome, _u = service.apply_notification(
        *_notification("REFUND", _sandbox(txn_id="S-EARLY", appAccountToken=_USER)))
    assert outcome == "credit_pack_revoked_before_grant"

    out = service.apply_verified_transaction(_USER, _sandbox(txn_id="S-EARLY", appAccountToken=_USER))

    assert out["status"] == "duplicate" and out["credits_granted"] == 0
    assert sb.purchased_total == 0


# ── 6. The wire: billing.verify_purchase ─────────────────────────────────────────────────

def _verify(monkeypatch, service, payload, verify_fn=None):
    monkeypatch.setattr(billing, "verify_signed_transaction", lambda blob: copy.deepcopy(payload))
    monkeypatch.setattr(billing, "get_iap_service", lambda: service)
    return asyncio.run((verify_fn or billing.verify_purchase)(
        request=VerifyPurchaseRequest(signed_transaction=_SIGNED),
        user={"id": _USER, "tier": "free"},
    ))


def _wire_violations(verify_fn, monkeypatch) -> list[str]:
    """The second Sandbox pack of a month, through the endpoint: a 409 SANDBOX_PURCHASE_LIMIT in
    the APIErrorResponse shape, and no grant. The first, and a replay, are 200s."""
    problems = []
    fake = _install(monkeypatch)
    service = _service(fake)
    first = _verify(monkeypatch, service, _sandbox(txn_id="S-1"), verify_fn)
    if not isinstance(first, VerifyPurchaseResponse) or first.credits_granted != 250:
        problems.append(f"first Sandbox pack: {first!r}")
    resp = _verify(monkeypatch, service, _sandbox(txn_id="S-2"), verify_fn)
    if isinstance(resp, VerifyPurchaseResponse):
        return problems + [f"second Sandbox pack answered a grant: {resp!r}"]
    body = json.loads(resp.body)
    if resp.status_code != 409:
        problems.append(f"status {resp.status_code}")
    if set(body) != {"error_code", "message", "user_message", "action", "details"}:
        problems.append(f"keys {sorted(body)}")
    if body.get("error_code") != "SANDBOX_PURCHASE_LIMIT":
        problems.append(f"code {body.get('error_code')}")
    if body.get("user_message") != _COPY:
        problems.append(f"copy {body.get('user_message')!r}")
    if body.get("action") is not None:
        # iOS answers it with `.goBack`; the vocabulary has no go-back value (TICKER_DELISTED).
        problems.append(f"an action {body.get('action')!r}")
    if body.get("details") != {"transaction": "sandbox_limit", "product_id": _PACK_PLUS,
                               "resets_at": _JAN_RESET}:
        problems.append(f"details {body.get('details')!r}")
    if _USER in resp.body.decode():
        problems.append("the body echoes the account id")
    if fake.purchase_row("S-2", "Sandbox") is not None or fake.purchased_total != 250:
        problems.append("the refused purchase was recorded or granted")
    again = _verify(monkeypatch, service, _sandbox(txn_id="S-1"), verify_fn)
    if not isinstance(again, VerifyPurchaseResponse) or again.credits_granted != 0 \
            or not again.was_replay:
        problems.append(f"replay of the granted one: {again!r}")
    return problems


def test_the_second_sandbox_pack_is_a_409_sandbox_purchase_limit_end_to_end(monkeypatch):
    assert _wire_violations(billing.verify_purchase, monkeypatch) == []


def test_production_packs_are_never_limited_end_to_end(monkeypatch):
    fake = _install(monkeypatch)
    service = _service(fake)
    for i in range(3):
        resp = _verify(monkeypatch, service, _pack_txn(txn_id=f"P-{i}"))
        assert isinstance(resp, VerifyPurchaseResponse) and resp.credits_granted == 250
    assert fake.rpc_names() == ["add_purchased_credits"] * 3


def _arm_order_problems(src: str) -> list[str]:
    """Python takes the FIRST matching `except`. Every arm above the limit's must be a class the
    limit is not an instance of, and the limit's own arm must answer SANDBOX_PURCHASE_LIMIT."""
    code = "\n".join(re.sub(r"#.*$", "", line) for line in src.splitlines())
    start = code.index("get_iap_service().apply_verified_transaction")
    arms = re.findall(r"^\s*except\s+(\w+)", code[start:], re.M)
    if "SandboxPurchaseLimit" not in arms:
        return [f"no SandboxPurchaseLimit arm: {arms}"]
    first = next(a for a in arms if issubclass(svc.SandboxPurchaseLimit, getattr(billing, a)))
    problems = [] if first == "SandboxPurchaseLimit" else [f"{first} catches the limit first: {arms}"]
    arm = code[code.index("except SandboxPurchaseLimit"):]
    nxt = re.search(r"^\s*except\s+\w+", arm[1:], re.M)
    arm = arm[:nxt.start() + 1] if nxt else arm
    if "ErrorCode.SANDBOX_PURCHASE_LIMIT" not in arm:
        problems.append("the arm does not answer SANDBOX_PURCHASE_LIMIT")
    if "SYSTEM_BUSY" in arm or "503" in arm:
        problems.append("the arm answers a retryable status")
    return problems


def test_no_earlier_billing_arm_can_swallow_the_limit():
    assert _arm_order_problems(inspect.getsource(billing.verify_purchase)) == []


def _arm_moved_below_the_generic(src: str) -> str:
    start = src.index("    except SandboxPurchaseLimit as e:\n")
    end = src.index("    except UnknownProduct as e:\n")
    arm, rest = src[start:end], src[:start] + src[end:]
    tail = rest.index("    return VerifyPurchaseResponse(")
    return rest[:tail] + arm + rest[tail:]


_ARM_MUTANTS = {
    "moved below the generic IAPError arm": _arm_moved_below_the_generic,
    "a generic arm inserted above it": lambda s: s.replace(
        "    except SandboxPurchaseLimit as e:\n",
        "    except IAPError as e:\n        raise\n    except SandboxPurchaseLimit as e:\n", 1),
    "answers SYSTEM_BUSY": lambda s: s.replace(
        "ErrorCode.SANDBOX_PURCHASE_LIMIT,", "ErrorCode.SYSTEM_BUSY,", 1),
}


@pytest.mark.parametrize("case", sorted(_ARM_MUTANTS))
def test_the_arm_order_check_catches_each_mutant(case):
    real = inspect.getsource(billing.verify_purchase)
    mutated = _ARM_MUTANTS[case](real)
    assert mutated != real
    assert _arm_order_problems(mutated), f"{case} slipped past the arm-order check"


def test_the_error_code_is_a_terminal_409_with_the_owners_copy():
    code = ErrorCode.SANDBOX_PURCHASE_LIMIT
    assert code.value == "SANDBOX_PURCHASE_LIMIT", "iOS keys on this literal"
    assert _DEFAULT_STATUS[code] == 409
    # NO default action (2026-12-21): iOS maps the code to `.goBack` (a Sandbox purchase is never
    # charged, so "contact support" has nothing to put right) and the action vocabulary has no
    # go-back value, so — like TICKER_DELISTED — none. Never a retry either.
    assert code not in _DEFAULT_ACTIONS
    assert _USER_MESSAGES[code] == _COPY


# ── 7. The migration ──────────────────────────────────────────────────────────────────────

_SIG = (r"public\.add_sandbox_pack_credits\(\s*TEXT\s*,\s*UUID\s*,\s*TEXT\s*,\s*INTEGER\s*,"
        r"\s*TEXT\s*,\s*TEXT\s*,\s*INTEGER\s*,\s*UUID\s*,\s*TIMESTAMPTZ\s*\)")
_FN = re.compile(
    r"CREATE\s+OR\s+REPLACE\s+FUNCTION\s+public\.{name}\s*\((?P<args>.*?)\)\s*RETURNS\s+JSONB"
    r"(?P<attrs>.*?)AS\s+\$\$(?P<body>.*?)\$\$\s*;",
    re.S | re.I,
)


def _strip_sql_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", "", sql, flags=re.S)
    return "\n".join(re.sub(r"--.*$", "", line) for line in sql.splitlines())


def _function(sql: str, name: str):
    return re.search(_FN.pattern.replace("{name}", name), _strip_sql_comments(sql), _FN.flags)


def _params(args: str) -> list[tuple[str, str, str]]:
    out = []
    for part in args.split(","):
        name, typ, *default = part.strip().split(None, 2)
        out.append((name.lower(), typ.upper(), re.sub(r"\s+", " ", default[0]).upper()
                    if default else ""))
    return out


def _migration_problems(sql: str) -> list[str]:
    code = _strip_sql_comments(sql)
    fn = _function(sql, "add_sandbox_pack_credits")
    if fn is None:
        return ["no CREATE OR REPLACE FUNCTION public.add_sandbox_pack_credits(...) RETURNS "
                "JSONB ... AS $$ ... $$;"]
    attrs, body = fn.group("attrs"), fn.group("body")
    problems = []

    if not re.search(r"\bSECURITY\s+DEFINER\b", attrs, re.I):
        problems.append("not SECURITY DEFINER")
    if not re.search(r"SET\s+search_path\s*(=|TO)\s*'?public'?\s*,\s*'?pg_temp'?", attrs, re.I):
        problems.append("search_path not pinned to public, pg_temp")
    if not re.search(r"SET\s+row_security\s*(=|TO)\s*'?off'?", attrs, re.I):
        problems.append("row_security not off")
    if not (re.search(r"^\s*BEGIN\s*;", code, re.M | re.I)
            and re.search(r"^\s*COMMIT\s*;", code, re.M | re.I)):
        problems.append("not one transaction")

    for role in ("PUBLIC", "anon", "authenticated"):
        if not re.search(rf"REVOKE\s+ALL\s+ON\s+FUNCTION\s+{_SIG}\s+FROM\s+{role}\s*;", code, re.I):
            problems.append(f"not revoked from {role}")
    if not re.search(rf"GRANT\s+EXECUTE\s+ON\s+FUNCTION\s+{_SIG}\s+TO\s+service_role\s*;", code, re.I):
        problems.append("EXECUTE not granted to service_role")
    if re.search(rf"GRANT\s+[\w\s,]+ON\s+FUNCTION\s+{_SIG}\s+TO\s+[^;]*\b(anon|authenticated|PUBLIC)\b",
                 code, re.I):
        problems.append("granted to a client role")

    lock = re.search(r"pg_advisory_xact_lock\s*\(\s*hashtextextended\s*\((.*?)\)\s*\)", body,
                     re.S | re.I)
    if not lock or "p_user_id" not in lock.group(1) or "p_product_id" not in lock.group(1):
        problems.append("no advisory xact lock per (account, product)")

    if (len(re.findall(r"AT\s+TIME\s+ZONE\s+'America/New_York'", body, re.I)) < 3
            or not re.search(r"date_trunc\(\s*'month'", body, re.I)
            or re.search(r"'UTC'", body, re.I)):
        problems.append("the month is not the America/New_York calendar month")

    if not re.search(r"v_env\s*<>\s*'Sandbox'", body):
        problems.append("a non-Sandbox environment is not handed to add_purchased_credits")
    if len(re.findall(r"RETURN\s+public\.add_purchased_credits\s*\(", body, re.I)) != 3:
        problems.append("not every grant path delegates to add_purchased_credits")

    replay = re.search(r"IF\s+EXISTS\s*\(\s*SELECT\s+1\s+FROM\s+public\.credit_purchases\s+WHERE"
                       r"\s+environment\s*=\s*'Sandbox'\s+AND\s+transaction_id\s*=\s*p_transaction_id",
                       body, re.I)
    count = re.search(r"SELECT\s+count\(\*\)\s+INTO\s+v_used(?P<q>.*?);", body, re.S | re.I)
    if not replay:
        problems.append("no replay lookup on ('Sandbox', transaction_id)")
    if not count:
        problems.append("no monthly count")
    else:
        q = count.group("q")
        for needle in (r"user_id\s*=\s*p_user_id", r"environment\s*=\s*'Sandbox'",
                       r"product_id\s*=\s*p_product_id", r"created_at\s*>=\s*v_month_start"):
            if not re.search(needle, q, re.I):
                problems.append(f"the count does not filter {needle}")
        if re.search(r"revoked_at", q, re.I):
            problems.append("revoked rows (refunds, tombstones) are excluded from the count")
        if replay and replay.start() > count.start():
            problems.append("the replay lookup comes after the count: a replay would be refused")
        if lock and lock.start() > count.start():
            problems.append("the lock is taken after the count")

    limit = re.search(r"IF\s+v_used\s*>=\s*1\s+THEN(?P<b>.*?)END\s+IF\s*;", body, re.S | re.I)
    if not limit:
        problems.append("no 'v_used >= 1' limit branch")
    else:
        b = limit.group("b")
        if re.search(r"\b(INSERT|UPDATE|DELETE|PERFORM)\b|add_purchased_credits", b, re.I):
            problems.append("the limit path writes or grants")
        for key in ("'outcome'", "'sandbox_limit'", "'product_id'", "'resets_at'"):
            if key not in b:
                problems.append(f"the limit answer lacks {key}")
    return problems


def test_the_migration_holds_the_cap():
    assert _MIGRATION.exists()
    assert _migration_problems(_MIGRATION.read_text(encoding="utf-8")) == []


def test_the_capped_function_takes_exactly_add_purchased_credits_parameters():
    """PostgREST matches an RPC by its parameter NAMES. One name off and the call answers
    PGRST202, which the backend reads as "224 not applied" and grants UNCAPPED forever."""
    mine = _function(_MIGRATION.read_text(encoding="utf-8"), "add_sandbox_pack_credits")
    theirs = _function(_MIGRATION_117.read_text(encoding="utf-8"), "add_purchased_credits")
    assert mine and theirs
    assert _params(mine.group("args")) == _params(theirs.group("args"))
    assert [p[0] for p in _params(mine.group("args"))] == _RPC_PARAMS


def test_the_backend_sends_the_capped_function_exactly_its_parameters(sb):
    _service(sb).apply_verified_transaction(_USER, _sandbox())
    name, params = sb.rpcs[0]
    assert name == "add_sandbox_pack_credits"
    assert list(params) == _RPC_PARAMS
    assert params["p_environment"] == "Sandbox" and params["p_product_id"] == _PACK_PLUS


def _sql_once(sql: str, old: str, new: str) -> str:
    assert sql.count(old) == 1, f"mutant anchor not unique: {old!r}"
    return sql.replace(old, new)


_LOCK_LINE = re.compile(r"PERFORM pg_advisory_xact_lock\(.*?\);\n", re.S)
_SQL_MUTANTS = {
    "lock dropped": lambda s: _LOCK_LINE.sub("", s, count=1),
    "not revoked from anon": lambda s: re.sub(r"REVOKE ALL ON FUNCTION [^;]*FROM anon;\n", "", s),
    "not revoked from authenticated": lambda s: re.sub(
        r"REVOKE ALL ON FUNCTION [^;]*FROM authenticated;\n", "", s),
    "granted to authenticated": lambda s: _sql_once(s, ") TO service_role;", ") TO authenticated;"),
    "SECURITY INVOKER": lambda s: _sql_once(s, "SECURITY DEFINER\nSET", "SECURITY INVOKER\nSET"),
    "row_security not off": lambda s: _sql_once(s, "SET row_security = off\n", ""),
    "a UTC month": lambda s: s.replace("AT TIME ZONE 'America/New_York'", "AT TIME ZONE 'UTC'"),
    "revoked rows excluded": lambda s: _sql_once(
        s, "AND created_at >= v_month_start;", "AND created_at >= v_month_start\n"
                                              "       AND revoked_at IS NULL;"),
    "the limit path writes": lambda s: _sql_once(
        s, "        RETURN jsonb_build_object(\n            'outcome',    'sandbox_limit',",
        "        INSERT INTO public.credit_transactions (user_id) VALUES (p_user_id);\n"
        "        RETURN jsonb_build_object(\n            'outcome',    'sandbox_limit',"),
    "two a month": lambda s: _sql_once(s, "IF v_used >= 1 THEN", "IF v_used >= 2 THEN"),
    "every environment capped": lambda s: _sql_once(
        s, "IF v_env <> 'Sandbox'\n", "IF v_env IS NULL\n"),
    "replay lookup dropped": lambda s: re.sub(
        r"    IF EXISTS \(.*?END IF;\n", "", s, count=1, flags=re.S),
    "count not per product": lambda s: _sql_once(s, "       AND product_id = p_product_id\n", ""),
}
_SQL_BENIGN = {
    "a comment naming revoked_at in the count": lambda s: _sql_once(
        s, "AND created_at >= v_month_start;", "AND created_at >= v_month_start; -- revoked_at"),
    "a comment naming a grant to anon": lambda s: s + "\n-- GRANT EXECUTE ON FUNCTION x TO anon;\n",
}


@pytest.mark.parametrize("case", sorted(_SQL_MUTANTS))
def test_the_migration_scan_catches_each_mutant(case):
    real = _MIGRATION.read_text(encoding="utf-8")
    assert _migration_problems(real) == [], "the real migration must pass first"
    mutated = _SQL_MUTANTS[case](real)
    assert mutated != real
    assert _migration_problems(mutated), f"{case} slipped past the migration scan"


@pytest.mark.parametrize("case", sorted(_SQL_BENIGN))
def test_the_migration_scan_ignores_comments(case):
    real = _MIGRATION.read_text(encoding="utf-8")
    mutated = _SQL_BENIGN[case](real)
    assert mutated != real
    assert _migration_problems(mutated) == []


# ── 8. In-memory mutants of the Python: each behaviour check must catch them ──────────────

def _behaviour_violations(apply_fn, monkeypatch) -> list[str]:
    """The gate, run against an `apply_consumable_transaction` implementation."""
    problems = []

    def run(server, payloads):
        fake = _install(monkeypatch, server)
        method = types.MethodType(apply_fn, _service(fake))
        outcomes = []
        for payload in payloads:
            try:
                outcomes.append(method(_USER, payload)["status"])
            except Exception as e:  # noqa: BLE001 — the class IS the observation
                outcomes.append(type(e).__name__)
        return fake, outcomes

    fake, out = run("Production", [_sandbox(txn_id="A"), _sandbox(txn_id="B"),
                                   _sandbox(txn_id="A")])
    if out != ["granted", "SandboxPurchaseLimit", "duplicate"]:
        problems.append(f"Sandbox pack on a Production server: {out}")
    for server, payloads, label in (
        ("Production", [_pack_txn(txn_id="P1"), _pack_txn(txn_id="P2")], "Production pack"),
        ("Sandbox", [_sandbox(txn_id="A"), _sandbox(txn_id="B")], "Sandbox-configured server"),
        ("Production", [_fieldless("N1"), _fieldless("N2")], "no environment, Production server"),
        ("Sandbox", [_fieldless("N1"), _fieldless("N2")], "no environment, Sandbox server"),
    ):
        fake, out = run(server, payloads)
        if out != ["granted", "granted"] or "add_sandbox_pack_credits" in fake.rpc_names():
            problems.append(f"{label}: {out} via {fake.rpc_names()}")
    return problems


def _compiled(fn, replacements, globals_):
    src = textwrap.dedent(inspect.getsource(fn))
    src = src[src.index("def ") if src.lstrip().startswith("def") else src.index("async def"):]
    for old, new in replacements:
        assert src.count(old) == 1, f"mutant anchor not unique: {old!r}"
        src = src.replace(old, new)
    ns = dict(vars(globals_))
    exec(compile(src, f"<mutant of {fn.__qualname__}>", "exec"), ns)  # noqa: S102 — test mutant
    return ns[fn.__name__]


_APPLY = svc.IAPService.apply_consumable_transaction
_GATE = 'payload.get("environment") == "Sandbox" and configured_env == "PRODUCTION"'
_LIMIT_ARM_START = "    except SandboxPackMonthlyLimit as e:\n"
_LIMIT_ARM_END = "        ) from e\n    except Exception as e:\n"
_APPLY_MUTANTS = {
    "the environment branch dropped": [(_GATE, 'configured_env == "PRODUCTION"')],
    "the server check dropped": [(_GATE, 'payload.get("environment") == "Sandbox"')],
    "never capped": [("sandbox_monthly_cap=sandbox_on_production and not cap_exempt,",
                      "sandbox_monthly_cap=False,")],
}


def _limit_arm_dropped(src_fn):
    src = textwrap.dedent(inspect.getsource(src_fn))
    start = src.index(_LIMIT_ARM_START)
    end = src.index(_LIMIT_ARM_END) + len("        ) from e\n")
    return [(src[start:end], "")]


def test_the_real_gate_passes_the_behaviour_check(monkeypatch):
    assert _behaviour_violations(_APPLY, monkeypatch) == []


@pytest.mark.parametrize("case", sorted(_APPLY_MUTANTS) + ["the limit swallowed by the catch-all"])
def test_the_behaviour_check_catches_each_gate_mutant(monkeypatch, case):
    replacements = (_APPLY_MUTANTS[case] if case in _APPLY_MUTANTS
                    else _limit_arm_dropped(_APPLY))
    mutant = _compiled(_APPLY, replacements, svc)
    assert _behaviour_violations(mutant, monkeypatch), f"{case} slipped past the behaviour check"


def test_the_normalisation_check_catches_a_drifted_reading(monkeypatch):
    mutant = _compiled(_APPLY, [(
        '(settings.IAP_ENVIRONMENT or "").strip().replace("_", "").replace(" ", "").upper()',
        '(settings.IAP_ENVIRONMENT or "").strip().upper()')], svc)
    assert _normalisation_violations(mutant, monkeypatch)


_CAPPED = cs.CreditService._grant_sandbox_pack_capped
_CAPPED_MUTANTS = {
    "missing classified by message": [(
        "if code in _MISSING_FUNCTION_CODES:",
        'if code in _MISSING_FUNCTION_CODES or "Could not find" in str(e):')],
    "every failure falls back uncapped": [("if code in _MISSING_FUNCTION_CODES:", "if True:")],
}


@pytest.mark.parametrize("case", sorted(_CAPPED_MUTANTS))
def test_the_failure_check_catches_each_fallback_mutant(monkeypatch, case):
    assert _failure_violations(lambda: _install(monkeypatch)) == []
    mutant = _compiled(_CAPPED, _CAPPED_MUTANTS[case], cs)
    monkeypatch.setattr(cs.CreditService, "_grant_sandbox_pack_capped", mutant)
    assert _failure_violations(lambda: _install(monkeypatch)), f"{case} slipped past"


def test_the_wire_check_catches_a_dropped_billing_arm(monkeypatch):
    src = textwrap.dedent(inspect.getsource(billing.verify_purchase))
    start = src.index("    except SandboxPurchaseLimit as e:\n")
    end = src.index("    except UnknownProduct as e:\n")
    mutant = _compiled(billing.verify_purchase, [(src[start:end], "")], billing)
    assert _wire_violations(mutant, monkeypatch), "a dropped arm slipped past the wire check"


# ── 9. The App Review exemption: IAP_SANDBOX_PACK_CAP_EXEMPT_USER_IDS ─────────────────────
#
# App Review signs in to ONE shared demo account on every submission and is told to buy every
# pack from it (`scripts/asc_review_resubmit.py`), so once 224 is applied a second review in the
# same ET month (a resubmission, the next version) would be refused SANDBOX_PURCHASE_LIMIT.
# Decided 2026-12-21 for the owner: an opt-in list, EMPTY by default (his cap is unchanged until
# he sets it), that switches ONLY the Sandbox cap off, by account id — never by `comp_tier`,
# which TestFlight testers hold too.

_EXEMPT_LINE = "Sandbox pack cap SKIPPED for an exempt account"
_CAPPED_LINE = "capped at one per pack per account per ET month"
_NEAR_MISS = _OTHER[:-1] + "x"           # one character off _OTHER: must exempt nobody
_MALFORMED = f"not-a-uuid,  {_USER.upper()}\t, 12345 ,, {_NEAR_MISS}, "


def _warnings(caplog, needle) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if r.levelname == "WARNING" and needle in r.getMessage()]


def test_the_setting_is_declared_empty_by_default():
    """Unset = "" = the owner's cap for every account. A plain `str`, so no value can fail the
    deploy; it is parsed, and warned about, where it is read."""
    from app.config import Settings

    field = Settings.model_fields[_SETTING]
    assert field.annotation is str and field.default == ""


def test_an_exempt_account_is_granted_every_sandbox_pack_uncapped_with_a_warning(monkeypatch, caplog):
    fake = _install(monkeypatch, exempt=_USER)
    service = _service(fake)

    with caplog.at_level(logging.WARNING, logger="app.services.iap_service"):
        outs = [service.apply_verified_transaction(_USER, _sandbox(txn_id=f"E-{i}"))
                for i in range(3)]

    assert [(o["status"], o["credits_granted"]) for o in outs] == [("granted", 250)] * 3
    assert fake.rpc_names() == ["add_purchased_credits"] * 3, "an exempt account met the cap"
    assert fake.purchased_total == 750
    # Today's uncapped call with the very parameters, recorded as this account's Sandbox rows.
    assert all(list(p) == _RPC_PARAMS and p["p_environment"] == "Sandbox" for _n, p in fake.rpcs)
    assert all(fake.purchase_row(f"E-{i}", "Sandbox")["user_id"] == _USER for i in range(3))

    lines = _warnings(caplog, _EXEMPT_LINE)
    assert len(lines) == 3, "one WARNING per uncapped grant"
    for i, line in enumerate(lines):
        assert _USER in line and f"E-{i}" in line and _PACK_PLUS in line and _SETTING in line
    assert _warnings(caplog, _CAPPED_LINE) == [], "an uncapped grant was logged as a capped one"

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="app.services.iap_service"):
        again = service.apply_verified_transaction(_USER, _sandbox(txn_id="E-0"))
    assert again["status"] == "duplicate" and again["credits_granted"] == 0
    assert _warnings(caplog, _EXEMPT_LINE) == [], "a replay granted nothing and must not say so"
    assert fake.purchased_total == 750


def test_an_unlisted_account_in_the_same_run_is_still_capped(monkeypatch):
    fake = _install(monkeypatch, exempt=_USER)
    service = _service(fake)
    for i in range(2):
        service.apply_verified_transaction(_USER, _sandbox(txn_id=f"E-{i}"))

    assert service.apply_verified_transaction(_OTHER, _sandbox(txn_id="O-1"))["status"] == "granted"
    with pytest.raises(svc.SandboxPurchaseLimit):
        service.apply_verified_transaction(_OTHER, _sandbox(txn_id="O-2"))
    assert fake.rpc_names() == ["add_purchased_credits"] * 2 + ["add_sandbox_pack_credits"] * 2
    assert fake.purchase_row("O-2", "Sandbox") is None


def test_an_exempt_account_never_claims_another_accounts_transaction(monkeypatch):
    """The exemption only lifts the monthly cap. Another account's Sandbox transaction is still
    PURCHASE_ALREADY_LINKED for a listed account, never a grant."""
    fake = _install(monkeypatch, exempt=_OTHER)
    service = _service(fake)
    service.apply_verified_transaction(_USER, _sandbox(txn_id="S-X"))
    with pytest.raises(svc.PurchaseBoundToAnotherAccount) as exc:
        service.apply_verified_transaction(_OTHER, _sandbox(txn_id="S-X"))
    assert not isinstance(exc.value, svc.SandboxPurchaseLimit)
    assert fake.purchased_total == 250 and fake.purchase_row("S-X", "Sandbox")["user_id"] == _USER


def test_the_exempt_accounts_second_pack_is_a_200_end_to_end(monkeypatch):
    fake = _install(monkeypatch, exempt=_USER)
    service = _service(fake)
    for txn in ("S-1", "S-2"):
        resp = _verify(monkeypatch, service, _sandbox(txn_id=txn))
        assert isinstance(resp, VerifyPurchaseResponse) and resp.credits_granted == 250, resp
    assert fake.purchased_total == 500


def test_the_list_is_read_at_call_time_and_exempt_grants_still_count(monkeypatch):
    """Read per call (nothing cached here; on Railway a changed value applies after the restart
    it triggers): emptying the list restores the cap at once, and the packs granted while the
    account was listed are its Sandbox rows for the month, so the cap refuses the next one."""
    fake = _install(monkeypatch, exempt=_USER)
    service = _service(fake)
    for i in range(2):
        service.apply_verified_transaction(_USER, _sandbox(txn_id=f"E-{i}"))

    monkeypatch.setattr(settings, _SETTING, "")
    with pytest.raises(svc.SandboxPurchaseLimit):
        service.apply_verified_transaction(_USER, _sandbox(txn_id="E-2"))

    monkeypatch.setattr(settings, _SETTING, _USER.upper())
    assert service.apply_verified_transaction(_USER, _sandbox(txn_id="E-3"))["status"] == "granted"
    assert fake.purchased_total == 750


def test_a_malformed_list_still_exempts_its_valid_account_and_nobody_else(monkeypatch):
    fake = _install(monkeypatch, exempt=_MALFORMED)
    service = _service(fake)
    for i in range(2):
        out = service.apply_verified_transaction(_USER, _sandbox(txn_id=f"E-{i}"))
        assert out["status"] == "granted"
    service.apply_verified_transaction(_OTHER, _sandbox(txn_id="O-1"))
    with pytest.raises(svc.SandboxPurchaseLimit):
        service.apply_verified_transaction(_OTHER, _sandbox(txn_id="O-2"))


@pytest.mark.parametrize("raw", ["", "   ", ",", " , ,\t", None],
                         ids=["empty", "spaces", "comma", "blank_entries", "none"])
def test_an_empty_or_unset_list_is_todays_cap(monkeypatch, caplog, raw):
    fake = _install(monkeypatch, exempt=raw)
    service = _service(fake)
    with caplog.at_level(logging.DEBUG):
        first = service.apply_verified_transaction(_USER, _sandbox(txn_id="S-1"))
        with pytest.raises(svc.SandboxPurchaseLimit):
            service.apply_verified_transaction(_USER, _sandbox(txn_id="S-2"))
    assert first["status"] == "granted" and fake.purchased_total == 250
    assert fake.rpc_names() == ["add_sandbox_pack_credits"] * 2
    assert [r.getMessage() for r in caplog.records if _SETTING in r.getMessage()] == [], (
        "an empty list must not log anything about itself")


# Every spelling `uuid.UUID` accepts names the SAME account: the list keeps the canonical form,
# the one the buyer's id is compared in, never the entry as typed (review round 5).
_UUID_SPELLINGS = {
    "braces-upper": "{" + _USER.upper() + "}",
    "urn": "urn:uuid:" + _USER,
    "no-hyphens": _USER.replace("-", ""),
    "padded-upper-no-hyphens": "  " + _USER.replace("-", "").upper() + "\t",
}


@pytest.mark.parametrize("case", sorted(_UUID_SPELLINGS))
def test_every_uuid_spelling_names_the_same_account_quietly(monkeypatch, caplog, case):
    monkeypatch.setattr(settings, _SETTING, _UUID_SPELLINGS[case])
    with caplog.at_level(logging.WARNING, logger="app.services.iap_service"):
        assert svc.sandbox_pack_cap_exempt_user_ids() == frozenset({_USER})
    assert _warnings(caplog, _SETTING) == [], "a valid spelling must not be reported as invalid"


def test_a_braced_entry_exempts_the_buyer_end_to_end(monkeypatch):
    fake = _install(monkeypatch, exempt=_UUID_SPELLINGS["braces-upper"])
    service = _service(fake)
    for i in range(2):
        assert service.apply_verified_transaction(_USER, _sandbox(txn_id=f"B-{i}"))["status"] == "granted"
    assert fake.purchased_total == 500


def test_a_list_that_is_not_a_string_exempts_nobody_and_says_so(monkeypatch, caplog):
    monkeypatch.setattr(settings, _SETTING, [_USER])
    with caplog.at_level(logging.WARNING, logger="app.services.iap_service"):
        assert svc.sandbox_pack_cap_exempt_user_ids() == frozenset()
    assert len(_warnings(caplog, _SETTING)) == 1


def test_a_refund_of_an_exempt_grant_is_todays_refund(monkeypatch):
    seen = {}
    for exempt in ("", _USER):
        fake = _install(monkeypatch, exempt=exempt)
        service = _service(fake)
        service.apply_verified_transaction(_USER, _sandbox(txn_id="S-R"))
        start = len(fake.rpcs)
        outcome = service.apply_notification(*_notification("REFUND", _sandbox(txn_id="S-R")))
        seen[exempt] = (outcome, copy.deepcopy(fake.rpcs[start:]), fake.purchased_total,
                        bool(fake.purchase_row("S-R", "Sandbox")["revoked_at"]))
    assert seen[_USER] == seen[""], "the list changed the refund path"
    assert seen[""][0] == ("credit_pack_revoked", _USER) and seen[""][2] == 0 and seen[""][3]


# The parse, and in-memory mutants of it.

def _parse_violations(parse_fn, monkeypatch, caplog) -> list[str]:
    """`_MALFORMED` keeps exactly `_USER` (upper case, padded with spaces and a tab), and ONE
    WARNING names positions 1, 3 and 5 (the blank 4th and the trailing blank are not entries) but
    never an entry's text. Blank and unset lists keep nothing and say nothing."""
    problems = []
    monkeypatch.setattr(settings, _SETTING, _MALFORMED)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="app.services.iap_service"):
        got = parse_fn()
    if got != frozenset({_USER}):
        problems.append(f"parsed {sorted(got)}")
    lines = _warnings(caplog, _SETTING)
    if len(lines) != 1:
        problems.append(f"{len(lines)} WARNINGs: {lines}")
    elif "1, 3, 5 " not in lines[0] or any(t in lines[0] for t in ("not-a-uuid", "12345",
                                                                     _NEAR_MISS, _USER.upper())):
        problems.append(f"WARNING {lines[0]!r}")
    for blank in ("", " , ,\t", None):
        monkeypatch.setattr(settings, _SETTING, blank)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="app.services.iap_service"):
            if parse_fn() != frozenset() or _warnings(caplog, _SETTING):
                problems.append(f"blank list {blank!r}")
    # A non-canonical spelling of a valid UUID is kept in its CANONICAL form, quietly.
    monkeypatch.setattr(settings, _SETTING, "{" + _USER.upper() + "}")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="app.services.iap_service"):
        braced = parse_fn()
    if braced != frozenset({_USER}) or _warnings(caplog, _SETTING):
        problems.append(f"braced entry parsed {sorted(braced)}")
    return problems


_PARSE = svc.sandbox_pack_cap_exempt_user_ids
_PARSE_MUTANTS = {
    "case kept": [("entry = entry.strip().lower()", "entry = entry.strip()"),
                  ("canonical = _uuid_or_none(entry)",
                   "canonical = entry if _uuid_or_none(entry) else None")],
    "blank entries flagged": [("        if not entry:\n            continue\n", "")],
    "one WARNING per entry": [(
        "            invalid.append(position)\n",
        "            invalid.append(position)\n"
        "            logger.warning('IAP: IAP_SANDBOX_PACK_CAP_EXEMPT_USER_IDS entry %s', position)\n")],
    "the entries' text logged": [(
        '", ".join(str(position) for position in invalid),',
        '", ".join(str(position) for position in invalid) + " " + raw,')],
    "raw entry kept": [("exempt.add(canonical)", "exempt.add(entry)")],
}


def test_the_real_parse_passes_the_check(monkeypatch, caplog):
    assert _parse_violations(_PARSE, monkeypatch, caplog) == []


@pytest.mark.parametrize("case", sorted(_PARSE_MUTANTS))
def test_the_parse_check_catches_each_mutant(monkeypatch, caplog, case):
    mutant = _compiled(_PARSE, _PARSE_MUTANTS[case], svc)
    assert _parse_violations(mutant, monkeypatch, caplog), f"{case} slipped past the parse check"


# The gate, and in-memory mutants of it.

def _exemption_violations(apply_fn, monkeypatch, caplog) -> list[str]:
    """The LISTED account (no comp tier) is never capped and each grant says so; an UNLISTED
    TestFlight tester holding a comp tier is capped exactly as before."""
    problems = []
    fake = _install(monkeypatch, exempt=f" {_USER.upper()} ")
    for row in fake.db["users"]:
        if row["id"] == _OTHER:
            row["comp_tier"] = "premium"        # TestFlight testers hold a comp tier too
    method = types.MethodType(apply_fn, _service(fake))

    def run(user, txn):
        try:
            return method(user, _sandbox(txn_id=txn))["status"]
        except Exception as e:  # noqa: BLE001 — the class IS the observation
            return type(e).__name__

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="app.services.iap_service"):
        listed = [run(_USER, f"E-{i}") for i in range(3)]
        tester = [run(_OTHER, f"T-{i}") for i in range(2)]
    if listed != ["granted"] * 3:
        problems.append(f"listed account: {listed}")
    if tester != ["granted", "SandboxPurchaseLimit"]:
        problems.append(f"unlisted tester with a comp tier: {tester}")
    if fake.rpc_names() != ["add_purchased_credits"] * 3 + ["add_sandbox_pack_credits"] * 2:
        problems.append(f"rpcs {fake.rpc_names()}")
    exempt_lines = _warnings(caplog, _EXEMPT_LINE)
    if len(exempt_lines) != 3 or not all(_USER in line for line in exempt_lines):
        problems.append(f"exempt WARNINGs {exempt_lines}")
    capped = _warnings(caplog, _CAPPED_LINE)
    if len(capped) != 1 or _OTHER not in capped[0]:
        problems.append(f"capped-grant WARNINGs {capped}")
    return problems


_EXEMPT_GATE = "_uuid_or_none(user_id) in sandbox_pack_cap_exempt_user_ids()"
_EXEMPTION_MUTANTS = {
    "exempting everyone": [(_EXEMPT_GATE, "True")],
    "exempting by comp_tier": [(_EXEMPT_GATE, 'self.comp_tier(user_id) != "free"')],
    "ignoring the list": [(_EXEMPT_GATE, "False")],
    "the exemption not passed to the grant": [(
        "sandbox_monthly_cap=sandbox_on_production and not cap_exempt,",
        "sandbox_monthly_cap=sandbox_on_production,")],
    "the exemption WARNING dropped": [("if cap_exempt and not was_replay:", "if False:")],
}


def test_the_real_exemption_passes_the_check(monkeypatch, caplog):
    assert _exemption_violations(_APPLY, monkeypatch, caplog) == []


@pytest.mark.parametrize("case", sorted(_EXEMPTION_MUTANTS))
def test_the_exemption_check_catches_each_mutant(monkeypatch, caplog, case):
    mutant = _compiled(_APPLY, _EXEMPTION_MUTANTS[case], svc)
    assert _exemption_violations(mutant, monkeypatch, caplog), f"{case} slipped past"


def _sequence(monkeypatch, apply_fn, server, exempt, payloads):
    fake = _install(monkeypatch, server, exempt=exempt)
    method = types.MethodType(apply_fn, _service(fake))
    outcomes = []
    for payload in payloads:
        try:
            out = method(_USER, copy.deepcopy(payload))
            outcomes.append((out["status"], out["credits_granted"]))
        except Exception as e:  # noqa: BLE001 — the class IS the observation
            outcomes.append(type(e).__name__)
    return outcomes, copy.deepcopy(fake.rpcs), fake.purchased_total


_ELSEWHERE = [
    ("Production", [_pack_txn(txn_id="P-1"), _pack_txn(txn_id="P-2"), _pack_txn(txn_id="P-1")],
     "production packs"),
    ("Sandbox", [_sandbox(txn_id="S-1"), _sandbox(txn_id="S-2"), _sandbox(txn_id="S-1")],
     "Sandbox-configured server"),
    ("Production", [_fieldless("N-1"), _fieldless("N-2")], "no environment field"),
]


def _elsewhere_violations(apply_fn, monkeypatch, caplog) -> list[str]:
    """With the buyer LISTED (beside a malformed entry), everything but a Sandbox pack on a
    Production server is today's, byte for byte: the same outcomes and the same RPCs with the
    same parameters, and the list is never even read (no line about it, not even the
    malformed-entry WARNING)."""
    problems = []
    for server, payloads, label in _ELSEWHERE:
        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            today = _sequence(monkeypatch, apply_fn, server, "", payloads)
            listed = _sequence(monkeypatch, apply_fn, server, f"{_USER}, not-a-uuid", payloads)
        if listed != today:
            problems.append(f"{label}: {listed} != today's {today}")
        if _no_sandbox_lines(caplog):
            problems.append(f"{label}: {_no_sandbox_lines(caplog)}")
    return problems


def test_the_list_never_changes_a_production_pack_or_a_sandbox_configured_server(
    monkeypatch, caplog
):
    assert _elsewhere_violations(_APPLY, monkeypatch, caplog) == []


def test_the_elsewhere_check_catches_a_list_read_outside_the_gate(monkeypatch, caplog):
    mutant = _compiled(_APPLY, [("cap_exempt = sandbox_on_production and (", "cap_exempt = (")],
                       svc)
    assert _elsewhere_violations(mutant, monkeypatch, caplog)
