"""`POST /billing/verify` — the trust boundary for every in-app purchase, finally INVOKED.

WHY THIS FILE EXISTS
--------------------
`verify_purchase` in `app/api/v1/endpoints/billing.py` is the only door through which an
Apple-signed StoreKit transaction becomes a tier or a credit balance. Until this file it was
covered exclusively by `inspect.getsource()` STRING assertions — `test_iap_entitlement.py`
checks that the text "except PurchaseBoundToAnotherAccount" sits above "except IAPError",
`test_credit_pack_purchase.py` that "except PurchaseAccountMismatch" sits above its parent.
No test ever CALLED the handler.

Found by mutation. With those substrings left intact, every one of these survived the suite:

  * `status_code=503` → `status_code=200` on the `AppStoreNotConfigured` arm, so a
    misconfigured verifier answers a real purchase with a 200 carrying no entitlement;
  * `result.get("credits_granted", 0)` → `result.get("credits_granted", 1200)`, so every
    subscription replay tells the client it just added 1,200 credits;
  * `tier=result["winning_tier"]` → `tier=result["tier"]`, so a Pro receipt replayed by a Max
    subscriber renders as a demotion — the exact bug the `winning_tier` key exists to prevent;
  * `message=str(e)` on the verification-failed arm, handing Apple's rejection reason back to
    whoever is forging receipts;
  * swapping the two 409 codes, which tells iOS to `finish()` a transaction nobody was credited
    for — deleting a purchase the user paid for, with no redelivery left to repair it.

A source scan proves the words are there; it cannot prove what they DO. Everything below calls
the handler with a stubbed verifier and a stubbed `IAPService` and asserts on the RESPONSE —
status code, error code, action, the field mapping, and which arm a subclass actually lands in.

No network: `billing.py` binds `verify_signed_transaction` and `get_iap_service` with
MODULE-LEVEL imports, so the binding the handler resolves at call time is `billing.<name>` and
that is what gets patched. An autouse fixture makes any path that reaches the real ones fail
loudly instead of reaching Apple or Supabase.
"""
from __future__ import annotations

import asyncio
import json

import uuid

import pytest
from appstoreserverlibrary.signed_data_verifier import VerificationException, VerificationStatus
from fastapi.testclient import TestClient

from app.api.error_response import ErrorCode
from app.api.v1.endpoints import billing
from app.dependencies import get_current_user, get_current_user_id
from app.integrations import app_store
from app.integrations.app_store import AppStoreNotConfigured, AppStoreVerificationFailed
from app.schemas.subscription import VerifyPurchaseRequest, VerifyPurchaseResponse
from app.services.iap_service import (
    IAPError,
    PurchaseAccountMismatch,
    PurchaseBoundToAnotherAccount,
    PurchaseOwnerDeleted,
    PurchaseRevoked,
    SandboxPurchaseLimit,
    UnknownProduct,
)

_USER_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_USER = {"id": _USER_ID, "tier": "free", "email": "buyer@example.com"}
# `VerifyPurchaseRequest.signed_transaction` has `min_length=32`. The blob is opaque here —
# the stubbed verifier decides what it "contains", which is the whole point of the design
# (nothing the client asserts about the purchase is ever read).
_SIGNED = "eyJhbGciOiJFUzI1NiJ9." + "x" * 48

# What the stubbed verifier hands back: the dict shape `verify_signed_transaction` documents.
_VERIFIED = {
    "productId": "com.phan.caydex.pro.monthly",
    "transactionId": "2000000123456789",
    "originalTransactionId": "2000000123456789",
    "environment": "Sandbox",
}

# The two summary shapes `apply_verified_transaction` returns, copied from `iap_service.py`.
_SUBSCRIPTION_RESULT = {
    "tier": "pro",              # THIS transaction's tier …
    "winning_tier": "premium",  # … which is NOT the user's winning tier (they also hold Max)
    "status": "active",
    "original_transaction_id": "2000000123456789",
    "current_period_end": "2026-10-10T00:00:00+00:00",
    "was_replay": True,
    "was_stale": False,
}
_CREDIT_PACK_RESULT = {
    "kind": "credit_pack",
    "tier": "pro",
    "winning_tier": "pro",
    "status": "granted",
    "current_period_end": None,
    "was_replay": False,
    "credits_granted": 250,
    "credits_spendable": 1450,   # deliberately ≠ credits_granted, so a swapped key is visible
    "original_transaction_id": "2000000987654321",
}


class _FakeIAPService:
    """Stands in for `IAPService`. Records what the handler passed it and either returns
    `result` or raises `raises`, so each exception arm can be driven directly."""

    def __init__(self, result=None, raises=None):
        self._result = result
        self._raises = raises
        self.calls: list[tuple[str, dict]] = []

    def apply_verified_transaction(self, user_id, payload):
        self.calls.append((user_id, payload))
        if self._raises is not None:
            raise self._raises
        return dict(self._result)


class _FakeVerifier:
    """Stands in for `verify_signed_transaction`. Records the blob it was handed."""

    def __init__(self, payload=None, raises=None):
        self._payload = payload if payload is not None else dict(_VERIFIED)
        self._raises = raises
        self.calls: list[str] = []

    def __call__(self, signed_transaction):
        self.calls.append(signed_transaction)
        if self._raises is not None:
            raise self._raises
        return dict(self._payload)


def _unreachable(*_a, **_k):
    raise AssertionError(
        "verify_purchase reached a collaborator this test did not stub — the real App Store "
        "verifier or the real IAPService, both of which need Apple / Supabase"
    )


@pytest.fixture(autouse=True)
def _nothing_real_is_reachable(monkeypatch):
    """Both collaborators are pointed at a loud failure before every test, so an incomplete
    stub cannot fall through to `IAPService()` (which opens a Supabase client) or to the
    App Store verifier. Patched on `billing`, not on the source modules — see the module
    docstring for why that is the only binding that matters."""
    monkeypatch.setattr(billing, "verify_signed_transaction", _unreachable)
    monkeypatch.setattr(billing, "get_iap_service", _unreachable)


def _call(monkeypatch, *, verifier=None, service=None, user=None):
    """Invoke the handler the way FastAPI would, with its dependencies already resolved.

    `asyncio.run`, never `get_event_loop().run_until_complete` — the latter reads the
    process-wide loop policy and breaks under test reordering."""
    verifier = verifier if verifier is not None else _FakeVerifier()
    service = service if service is not None else _FakeIAPService(result=_SUBSCRIPTION_RESULT)
    monkeypatch.setattr(billing, "verify_signed_transaction", verifier)
    monkeypatch.setattr(billing, "get_iap_service", lambda: service)
    return asyncio.run(
        billing.verify_purchase(
            request=VerifyPurchaseRequest(signed_transaction=_SIGNED),
            user=dict(user if user is not None else _USER),
        )
    )


def _error(resp):
    """An error arm returns a `JSONResponse`; success returns the Pydantic model. Decode the
    former, and make a grant on an error test fail with a readable message."""
    assert not isinstance(resp, VerifyPurchaseResponse), (
        f"expected an error response, got a granted entitlement: {resp!r}"
    )
    return resp.status_code, json.loads(resp.body)


# ── 1. The happy path, and what the response is built FROM ──────────────────

def test_a_verified_subscription_is_granted_from_the_verified_payload(monkeypatch):
    """The docstring's promise: "Nothing the client asserts about what it bought is used."
    The service must receive the VERIFIED dict, not the blob the client sent, and it must be
    keyed on the dependency-resolved user id — the two inputs a forged receipt would love to
    control."""
    verifier, service = _FakeVerifier(), _FakeIAPService(result=_SUBSCRIPTION_RESULT)
    resp = _call(monkeypatch, verifier=verifier, service=service)

    assert isinstance(resp, VerifyPurchaseResponse)
    assert verifier.calls == [_SIGNED]
    assert service.calls == [(_USER_ID, _VERIFIED)], (
        "apply_verified_transaction must be handed the payload Apple's chain verified, "
        "under the caller's own id"
    )


def test_tier_is_the_winning_tier_not_this_transactions_tier(monkeypatch):
    """`VerifyPurchaseResponse.tier` is documented as the WINNING tier across all the user's
    subscriptions "so a Pro receipt replayed by a Max subscriber doesn't appear to demote
    them". `result["tier"]` is right there in the same dict and would compile — this is the
    mutation the string scans cannot see."""
    resp = _call(monkeypatch, service=_FakeIAPService(result=_SUBSCRIPTION_RESULT))
    assert resp.tier == "premium", "a Pro receipt replayed by a Max subscriber rendered as Pro"


def test_the_subscription_fields_map_one_to_one(monkeypatch):
    resp = _call(monkeypatch, service=_FakeIAPService(result=_SUBSCRIPTION_RESULT))
    assert resp.status == "active"
    assert resp.current_period_end == "2026-10-10T00:00:00+00:00"
    assert resp.was_replay is True


def test_the_subscription_path_defaults_the_pack_fields(monkeypatch):
    """The subscription summary carries no `kind` / `credits_*` keys. The handler's defaults
    are what an already-shipped iOS build decodes, so they are contract: "subscription", 0,
    None. A replay that reports credits it did not add is the specific lie the 0 prevents."""
    resp = _call(monkeypatch, service=_FakeIAPService(result=_SUBSCRIPTION_RESULT))
    assert resp.kind == "subscription"
    assert resp.credits_granted == 0
    assert resp.credits_spendable is None


def test_a_credit_pack_maps_its_own_fields(monkeypatch):
    """Each pack field from its OWN key. `credits_granted` and `credits_spendable` are given
    distinct values so a swap or a copy is visible."""
    resp = _call(monkeypatch, service=_FakeIAPService(result=_CREDIT_PACK_RESULT))
    assert resp.kind == "credit_pack"
    assert resp.credits_granted == 250
    assert resp.credits_spendable == 1450
    assert resp.tier == "pro"
    assert resp.status == "granted"
    assert resp.current_period_end is None
    assert resp.was_replay is False


def test_the_response_tracks_the_service_not_a_constant(monkeypatch):
    """Anti-vacuity. A handler gutted to `return VerifyPurchaseResponse(tier="premium",
    status="active")` would satisfy several assertions above one at a time. Two different
    service answers must produce two different responses."""
    a = _call(monkeypatch, service=_FakeIAPService(
        result={**_SUBSCRIPTION_RESULT, "winning_tier": "pro", "status": "expired"}
    ))
    b = _call(monkeypatch, service=_FakeIAPService(
        result={**_SUBSCRIPTION_RESULT, "winning_tier": "premium", "status": "active"}
    ))
    assert (a.tier, a.status) == ("pro", "expired")
    assert (b.tier, b.status) == ("premium", "active")


# ── 2. Verification arms — nothing may be applied past a failed check ────────

def test_a_misconfigured_verifier_is_a_retryable_503_and_applies_nothing(monkeypatch):
    """OUR fault, not a bad receipt: 503 so StoreKit keeps the transaction unfinished and
    redelivers once the operator fixes it. `SYSTEM_BUSY` defaults to 409, so the explicit
    `status_code=503` is load-bearing — dropping it turns a transient outage into a code the
    client treats as terminal."""
    service = _FakeIAPService(result=_SUBSCRIPTION_RESULT)
    status, body = _error(_call(
        monkeypatch,
        verifier=_FakeVerifier(raises=AppStoreNotConfigured("APP_STORE_BUNDLE_ID unset")),
        service=service,
    ))
    assert status == 503
    assert body["error_code"] == ErrorCode.SYSTEM_BUSY.value
    assert body["action"] == "retry_later"
    assert service.calls == [], "an unverified transaction reached apply_verified_transaction"


def test_the_503_arms_do_not_reuse_the_analysis_engine_copy(monkeypatch):
    """`SYSTEM_BUSY`'s registered user_message is about the report engine being at capacity.
    A purchase must not be answered with that — both 503 arms pass their own copy, and a
    dropped `user_message=` kwarg would silently fall back to the wrong sentence."""
    _, not_configured = _error(_call(
        monkeypatch, verifier=_FakeVerifier(raises=AppStoreNotConfigured("x")),
    ))
    _, apply_failed = _error(_call(
        monkeypatch, service=_FakeIAPService(raises=IAPError("supabase insert failed")),
    ))
    for body in (not_configured, apply_failed):
        assert "analysis engine" not in body["user_message"].lower()
        assert "purchase" in body["user_message"].lower()


def test_a_rejected_signature_is_a_terminal_400_that_does_not_echo_the_reason(monkeypatch):
    """Hostile or corrupt input. The reason is an oracle: "an error that explains why it
    rejected you is an oracle for forging one that passes". It goes to the log, never the
    body — in ANY field."""
    reason = "leaf certificate not chained to Apple Root CA G3; expected env Sandbox"
    service = _FakeIAPService(result=_SUBSCRIPTION_RESULT)
    status, body = _error(_call(
        monkeypatch,
        verifier=_FakeVerifier(raises=AppStoreVerificationFailed(reason)),
        service=service,
    ))
    assert status == 400
    assert body["error_code"] == ErrorCode.INVALID_INPUT.value
    assert reason not in json.dumps(body), "Apple's rejection reason leaked to the client"
    assert "Root CA" not in json.dumps(body)
    assert service.calls == [], "a transaction that failed Apple's check was still applied"


def test_an_unrelated_verifier_fault_is_not_turned_into_a_grant(monkeypatch):
    """Only the two typed App Store exceptions are handled. Anything else is a programming
    error and must surface as one (the app-level handler makes it a 500) — never be absorbed
    into a success, and never reach the entitlement step."""
    service = _FakeIAPService(result=_SUBSCRIPTION_RESULT)
    with pytest.raises(RuntimeError):
        _call(
            monkeypatch,
            verifier=_FakeVerifier(raises=RuntimeError("ocsp socket closed")),
            service=service,
        )
    assert service.calls == []


# ── 2b. Apple's OCSP responder unreachable — "try again", never "forged" ──────
#
# 2026-12-21 (iap-verify finding 1). Apple's library raises RETRYABLE_VERIFICATION_FAILURE
# when its certificate-revocation request fails (network error, timeout, non-200). The
# integration wrapped it like every other refusal, so during an Apple outage every buyer got
# 400 "we couldn't verify that purchase — contact support" at WARNING (no alert). These run
# the REAL `app_store.verify_signed_transaction`; only the library object is stubbed, so the
# classification under test is the integration's own, end to end through the handler.

class _RaisingLibraryVerifier:
    """Apple's `SignedDataVerifier`, reduced to the one call the integration makes."""

    def __init__(self, status):
        self._status = status
        self.calls = 0

    def verify_and_decode_signed_transaction(self, _blob):
        self.calls += 1
        raise VerificationException(self._status)


def _real_integration_raising(monkeypatch, status):
    """Point the REAL verifier at a library verifier raising `status`. Returns the library
    stub and a list that records every attempt to build the sibling-environment verifiers."""
    lib, siblings_built = _RaisingLibraryVerifier(status), []

    def _siblings():
        siblings_built.append(True)
        return {}

    monkeypatch.setattr(app_store, "get_verifier", lambda: lib)
    monkeypatch.setattr(app_store, "_get_sibling_verifiers", _siblings)
    return lib, siblings_built


def test_an_apple_ocsp_outage_is_a_retryable_503_not_a_rejected_receipt(monkeypatch, caplog):
    lib, siblings_built = _real_integration_raising(
        monkeypatch, VerificationStatus.RETRYABLE_VERIFICATION_FAILURE)
    service = _FakeIAPService(result=_SUBSCRIPTION_RESULT)
    with caplog.at_level("WARNING"):
        status, body = _error(_call(
            monkeypatch, verifier=app_store.verify_signed_transaction, service=service))

    assert status == 503
    assert body["error_code"] == ErrorCode.SYSTEM_BUSY.value
    assert body["action"] == "retry_later"
    assert "contact support" not in body["user_message"].lower()
    assert "purchase" in body["user_message"].lower()
    assert service.calls == [], "an unverified transaction reached apply_verified_transaction"
    assert lib.calls == 1
    assert siblings_built == [], "an OCSP outage must never be retried in the sibling environment"
    # ERROR (Sentry's event level), with the greppable marker — and never the JWS itself.
    marked = [r for r in caplog.records if "Apple OCSP unreachable" in r.getMessage()]
    assert marked and all(r.levelname == "ERROR" for r in marked), [
        (r.levelname, r.getMessage()) for r in caplog.records]
    assert _SIGNED not in caplog.text


@pytest.mark.parametrize(
    "refusal",
    [s for s in VerificationStatus if s.name not in {"OK", "RETRYABLE_VERIFICATION_FAILURE"}],
    ids=lambda s: s.name,
)
def test_every_other_library_refusal_stays_a_terminal_400(monkeypatch, caplog, refusal):
    """The twin. Collapse the new arm into the 400 one and the test above fails; widen it to
    every `VerificationException` and these fail — a forged receipt must never be told to
    "try again shortly"."""
    _real_integration_raising(monkeypatch, refusal)
    service = _FakeIAPService(result=_SUBSCRIPTION_RESULT)
    with caplog.at_level("WARNING"):
        status, body = _error(_call(
            monkeypatch, verifier=app_store.verify_signed_transaction, service=service))

    assert status == 400
    assert body["error_code"] == ErrorCode.INVALID_INPUT.value
    assert service.calls == []
    assert "Apple OCSP unreachable" not in caplog.text


def test_an_outage_is_still_an_app_store_not_configured_for_every_existing_caller():
    """Why the class subclasses `AppStoreNotConfigured`: the verify route and BOTH webhook
    sites already answer that one 503, so a caller that has never heard of the outage class
    can still not turn it into a 400. And it must never be an `AppStoreVerificationFailed`."""
    assert issubclass(app_store.AppStoreVerificationUnavailable, AppStoreNotConfigured)
    assert not issubclass(app_store.AppStoreVerificationUnavailable, AppStoreVerificationFailed)


# ── 3. Entitlement arms — each lands on its own code, status and action ──────

@pytest.mark.parametrize(
    "exc, status, code, action",
    [
        (PurchaseRevoked("refunded 2026-09-01"), 409, ErrorCode.PURCHASE_REVOKED, "contact_support"),
        # No action (None): iOS answers it with `.goBack` (never charged, nothing for support to
        # put right) and the action vocabulary has no go-back value — like TICKER_DELISTED.
        (SandboxPurchaseLimit("plus already granted in Sandbox this month", product_id="com.phan.caydex.credits.plus",
                              resets_at="2027-01-01T05:00:00+00:00"),
         409, ErrorCode.SANDBOX_PURCHASE_LIMIT, None),
        (UnknownProduct("no credit_packs row"), 400, ErrorCode.INVALID_INPUT, None),
        (PurchaseAccountMismatch("appAccountToken names bbbb"), 409, ErrorCode.PURCHASE_ACCOUNT_MISMATCH, "sign_in"),
        (PurchaseOwnerDeleted("appAccountToken names a deleted account"), 409, ErrorCode.PURCHASE_OWNER_DELETED, "contact_support"),
        (PurchaseBoundToAnotherAccount("owned by bbbb"), 409, ErrorCode.PURCHASE_ALREADY_LINKED, "contact_support"),
        (IAPError("supabase insert failed"), 503, ErrorCode.SYSTEM_BUSY, "retry_later"),
    ],
    ids=["revoked", "sandbox_limit", "unknown_product", "account_mismatch", "owner_deleted",
         "bound_to_another", "generic"],
)
def test_each_entitlement_failure_lands_on_its_own_arm(monkeypatch, exc, status, code, action):
    """The status is what StoreKit reads (5xx = retry, 4xx = stop) and the code + action is
    what the iOS client reads (finish the transaction, or keep it, or sign in). Every row here
    is a distinct client behaviour, and a wrong number on any of them either loops a purchase
    forever or deletes one."""
    got_status, body = _error(_call(monkeypatch, service=_FakeIAPService(raises=exc)))
    assert got_status == status
    assert body["error_code"] == code.value
    assert body["action"] == action


def test_revoked_carries_the_finishable_marker(monkeypatch):
    """`details.transaction == "revoked"` is the flag the client keys `finish()` on. Values
    must stay flat scalars — iOS `AnyCodable` decodes String/Int/Double/Bool only."""
    _, body = _error(_call(monkeypatch, service=_FakeIAPService(raises=PurchaseRevoked("refunded"))))
    assert body["details"] == {"transaction": "revoked"}


def test_unknown_product_names_the_verified_product_id(monkeypatch):
    """"A REAL purchase we can't price" — the message must say WHICH product so support can
    map it, and it must come from the VERIFIED payload."""
    _, body = _error(_call(
        monkeypatch,
        verifier=_FakeVerifier(payload={**_VERIFIED, "productId": "com.phan.caydex.pack.mystery"}),
        service=_FakeIAPService(raises=UnknownProduct("no credit_packs row")),
    ))
    assert "com.phan.caydex.pack.mystery" in body["message"]


def test_unknown_product_survives_an_empty_verified_payload(monkeypatch):
    """The degrade path's EMPTY branch: a verifier that returns `{}` (no productId at all)
    still has to produce the 400, not an AttributeError/KeyError from formatting the message.
    `payload.get('productId')` is the difference."""
    status, body = _error(_call(
        monkeypatch,
        verifier=_FakeVerifier(payload={}),
        service=_FakeIAPService(raises=UnknownProduct("transaction has no productId")),
    ))
    assert status == 400
    assert body["error_code"] == ErrorCode.INVALID_INPUT.value


# ── 4. The subclass ordering, EXERCISED rather than grepped ──────────────────
#
# `PurchaseAccountMismatch` subclasses `PurchaseBoundToAnotherAccount`, and both subclass
# `IAPError`. Python takes the first matching `except`, so the order of the arms decides which
# code a real exception gets. The existing tests check the ORDER OF THE TEXT; these check
# where an instance actually lands, which is the only thing the client ever sees.

def test_the_hierarchy_this_file_relies_on_still_holds():
    """If someone flattens `PurchaseAccountMismatch` out from under its parent, the ordering
    tests below stop testing an ordering at all (any order would pass). Pin the premise."""
    assert issubclass(PurchaseAccountMismatch, PurchaseBoundToAnotherAccount)
    assert issubclass(PurchaseBoundToAnotherAccount, IAPError)
    assert issubclass(PurchaseRevoked, IAPError)
    assert issubclass(UnknownProduct, IAPError)
    assert issubclass(PurchaseOwnerDeleted, PurchaseAccountMismatch)
    # The Sandbox monthly cap (migration 224): an IAPError, so its arm must precede the generic
    # one; a sibling of the account / product refusals, so their arms can never swallow it.
    assert issubclass(SandboxPurchaseLimit, IAPError)
    for other in (UnknownProduct, PurchaseRevoked, PurchaseBoundToAnotherAccount):
        assert not issubclass(SandboxPurchaseLimit, other)
        assert not issubclass(other, SandboxPurchaseLimit)


def test_a_mismatch_lands_on_its_own_arm_not_the_parents(monkeypatch):
    """🔴 The money assertion. PURCHASE_ALREADY_LINKED tells iOS to `finish()` the transaction.
    On a mismatch NOBODY was credited, so finishing deletes a purchase the user paid for with
    no redelivery left to repair it. A parent arm placed first — or the two codes swapped —
    produces exactly that, with every source substring still present."""
    _, body = _error(_call(
        monkeypatch, service=_FakeIAPService(raises=PurchaseAccountMismatch("token names bbbb")),
    ))
    assert body["error_code"] == ErrorCode.PURCHASE_ACCOUNT_MISMATCH.value
    assert body["error_code"] != ErrorCode.PURCHASE_ALREADY_LINKED.value
    assert body["action"] == "sign_in", "the purchase is intact; signing in as the buyer claims it"


def test_the_parent_still_lands_on_already_linked(monkeypatch):
    """The other half of the swap: the parent must NOT be pulled onto the mismatch arm (which
    would tell a user whose purchase was already credited elsewhere to keep redelivering it),
    and must not fall through to the retryable 503 either."""
    status, body = _error(_call(
        monkeypatch, service=_FakeIAPService(raises=PurchaseBoundToAnotherAccount("owned by bbbb")),
    ))
    assert body["error_code"] == ErrorCode.PURCHASE_ALREADY_LINKED.value
    assert body["error_code"] != ErrorCode.PURCHASE_ACCOUNT_MISMATCH.value
    assert status == 409 and status < 500, "a 5xx here re-opens the redelivery-forever loop"


def test_a_deleted_owner_lands_on_its_own_arm_not_the_mismatch(monkeypatch):
    """`PurchaseOwnerDeleted` subclasses `PurchaseAccountMismatch`, whose copy says "sign in with
    that account" — impossible when that account was deleted, and repeated on every launch. Its
    arm must sit FIRST; the parent's arm placed first swallows it and the user goes on looking
    for an account that no longer exists."""
    status, body = _error(_call(
        monkeypatch, service=_FakeIAPService(raises=PurchaseOwnerDeleted("deleted account")),
    ))
    assert status == 409, "terminal: a deleted account can never sign in and claim it"
    assert body["error_code"] == ErrorCode.PURCHASE_OWNER_DELETED.value
    assert body["error_code"] not in {ErrorCode.PURCHASE_ACCOUNT_MISMATCH.value,
                                      ErrorCode.PURCHASE_ALREADY_LINKED.value}
    copy = body["user_message"]
    assert "deleted" in copy and "Subscriptions" in copy, copy
    assert "sign in" not in copy.lower(), "no sign-in can claim a deleted account's purchase"


def test_a_deleted_owner_pack_gets_pack_copy(monkeypatch):
    """A credit pack never renews, so the code's default — product-neutral, but its cancel advice
    ("If it's a subscription, cancel it in Settings > ... Subscriptions") is a subscription's —
    gives way to pack copy that names the credits and sends no one to the Subscriptions screen."""
    pack = {**_VERIFIED, "productId": "com.phan.caydex.credits.plus"}
    _, body = _error(_call(
        monkeypatch, verifier=_FakeVerifier(payload=pack),
        service=_FakeIAPService(raises=PurchaseOwnerDeleted("deleted account")),
    ))
    assert body["error_code"] == ErrorCode.PURCHASE_OWNER_DELETED.value
    assert "deleted" in body["user_message"] and "credits" in body["user_message"]
    assert "Subscriptions" not in body["user_message"]
    assert "future charges" not in body["user_message"]


def test_already_linked_says_credits_for_a_pack_and_subscription_for_a_subscription(monkeypatch):
    """iOS shows PURCHASE_ALREADY_LINKED's `user_message` verbatim, and the code's default reads
    "This subscription is already linked …" — wrong for a credit pack recorded against another
    account (a pack with no token, first verified there)."""
    pack = {**_VERIFIED, "productId": "com.phan.caydex.credits.mega"}
    _, pack_body = _error(_call(
        monkeypatch, verifier=_FakeVerifier(payload=pack),
        service=_FakeIAPService(raises=PurchaseBoundToAnotherAccount("owned by bbbb")),
    ))
    _, sub_body = _error(_call(
        monkeypatch, service=_FakeIAPService(raises=PurchaseBoundToAnotherAccount("owned by bbbb")),
    ))
    assert pack_body["error_code"] == sub_body["error_code"] == ErrorCode.PURCHASE_ALREADY_LINKED.value
    assert "subscription" not in pack_body["user_message"].lower()
    assert "credits" in pack_body["user_message"].lower()
    assert "subscription" in sub_body["user_message"].lower(), "the subscription copy must not move"


def test_a_sandbox_limit_is_terminal_finishable_and_says_what_happened(monkeypatch):
    """Migration 224: a second Sandbox purchase of one pack in an ET month. If its arm is
    removed or moved below the generic `IAPError` one, it becomes a 503 "reopen the app shortly"
    and StoreKit redelivers it every launch until next month, when it is granted after all."""
    status, body = _error(_call(monkeypatch, service=_FakeIAPService(raises=SandboxPurchaseLimit(
        "already granted", product_id="com.phan.caydex.credits.mega",
        resets_at="2027-01-01T05:00:00+00:00"))))
    assert status == 409
    assert body["error_code"] == "SANDBOX_PURCHASE_LIMIT"      # the literal iOS keys on
    assert body["user_message"] == (
        "Test purchases add credits once per credit pack each month. This test purchase "
        "wasn't added, and TestFlight purchases are never charged."
    )
    assert body["details"] == {"transaction": "sandbox_limit",
                               "product_id": "com.phan.caydex.credits.mega",
                               "resets_at": "2027-01-01T05:00:00+00:00"}
    assert _USER_ID not in json.dumps(body), "the body must not echo the account id"


def test_revoked_does_not_fall_to_the_retryable_arm(monkeypatch):
    """`PurchaseRevoked` is an `IAPError`. If its arm is removed or moved below the generic
    one, a refunded purchase becomes a 503 "reopen the app shortly" — redelivered on every
    launch, forever, against a condition that can never clear."""
    status, body = _error(_call(monkeypatch, service=_FakeIAPService(raises=PurchaseRevoked("refunded"))))
    assert body["error_code"] != ErrorCode.SYSTEM_BUSY.value
    assert status != 503


# ── 5. Garbage falls CLOSED ───────────────────────────────────────────────────

@pytest.mark.parametrize("missing", ["winning_tier", "status"])
def test_a_service_result_without_a_tier_or_status_is_not_defaulted_into_a_grant(monkeypatch, missing):
    """The three pack fields are `.get`-defaulted on purpose; these two are hard-indexed on
    purpose. A summary that cannot say what tier was granted is a service bug and must
    surface as one — `result.get("winning_tier", "premium")` would grant Max to everyone the
    service half-answered, and `.get(..., "free")` would render a paid purchase as a
    demotion. Either way the caller must see an error, not a 200."""
    result = {k: v for k, v in _SUBSCRIPTION_RESULT.items() if k != missing}
    try:
        resp = _call(monkeypatch, service=_FakeIAPService(result=result))
    except Exception as e:  # noqa: BLE001 — a propagated error IS the app-level 500
        # Today this is the KeyError from the hard index. Any other propagated exception
        # is still "the caller saw an error" — except an AssertionError, which is this
        # file's own `_unreachable` and means the harness, not the subject, misfired.
        assert not isinstance(e, AssertionError), e
        return
    # A handler that catches the gap itself must still answer with an ERROR, never a grant.
    assert not isinstance(resp, VerifyPurchaseResponse), (
        f"a summary missing {missing!r} was defaulted into a granted entitlement: {resp!r}"
    )
    assert resp.status_code >= 400


def test_an_unrelated_service_fault_propagates_instead_of_granting(monkeypatch):
    """Only `IAPError` and its subclasses are handled. A foreign exception from the
    entitlement step is a programming error; it must neither become a 200 nor be quietly
    relabelled as a retryable outage."""
    with pytest.raises(RuntimeError):
        _call(monkeypatch, service=_FakeIAPService(raises=RuntimeError("attribute typo")))


# ── 6. Every error arm honours the iOS `APIErrorResponse` contract ────────────

_EVERY_ERROR_ARM = [
    # (raised by the verifier, raised by the service) — exactly one of the two per row
    pytest.param(AppStoreNotConfigured("x"), None, id="not_configured"),
    pytest.param(AppStoreVerificationFailed("x"), None, id="verification_failed"),
    pytest.param(None, PurchaseRevoked("x"), id="revoked"),
    pytest.param(None, SandboxPurchaseLimit("x", product_id="p", resets_at="2027-01-01T05:00:00+00:00"),
                 id="sandbox_limit"),
    pytest.param(None, SandboxPurchaseLimit("x", product_id="p", resets_at=None), id="sandbox_limit_no_reset"),
    pytest.param(None, UnknownProduct("x"), id="unknown_product"),
    pytest.param(None, PurchaseAccountMismatch("x"), id="account_mismatch"),
    pytest.param(None, PurchaseOwnerDeleted("x"), id="owner_deleted"),
    pytest.param(None, PurchaseBoundToAnotherAccount("x"), id="bound_to_another"),
    pytest.param(None, IAPError("x"), id="generic"),
]


@pytest.mark.parametrize("verify_exc, apply_exc", _EVERY_ERROR_ARM)
def test_every_error_arm_matches_the_api_error_response_shape(monkeypatch, verify_exc, apply_exc):
    """Invariant #3: the iOS decoder needs every one of these keys or it cannot render an
    actionable error, and `details` values must be flat scalars (`AnyCodable` yields "" for
    anything nested). Every arm, one shape."""
    status, body = _error(_call(
        monkeypatch,
        verifier=_FakeVerifier(raises=verify_exc),
        service=_FakeIAPService(result=_SUBSCRIPTION_RESULT, raises=apply_exc),
    ))

    assert 400 <= status < 600
    assert {"error_code", "message", "user_message", "action", "details"} <= body.keys()
    assert body["error_code"] in {c.value for c in ErrorCode}
    assert body["user_message"].strip(), "an empty user_message renders as a blank alert"
    assert all(
        isinstance(v, (str, int, float, bool, type(None))) for v in body["details"].values()
    ), f"nested value in details: {body['details']!r}"


def test_a_failed_entitlement_names_the_transaction(monkeypatch, caplog):
    """IAP audit F22: the 503's ERROR named only the user, so the purchase it was about could not
    be found from the line. It now names the transaction, its original, the product and env."""
    with caplog.at_level("ERROR", logger="app.api.v1.endpoints.billing"):
        status, _ = _error(_call(monkeypatch,
                                 service=_FakeIAPService(raises=IAPError("supabase insert failed"))))
    assert status == 503
    lines = [r.getMessage() for r in caplog.records if "IAP entitlement failed" in r.getMessage()]
    assert len(lines) == 1
    for part in ("txn=2000000123456789", "original=2000000123456789",
                 "product=com.phan.caydex.pro.monthly", "env=Sandbox"):
        assert part in lines[0], (part, lines[0])


# ── 7. The per-account ceiling (2026-12-21, iap-verify finding 2) — on the wire ──────────
#
# Nothing limited `POST /verify`: one valid JWS replayed in a loop answered 200 `was_replay`
# every time, while each call held a worker thread through Apple's chain check and several
# Supabase round trips. The limiter is a DECORATOR dependency, which a direct handler call
# (everything above) never runs, so these go through the real ASGI stack.

_VERIFY_ROUTE = "/api/v1/billing/verify"


@pytest.fixture
def wire(monkeypatch):
    """`TestClient(app)` WITHOUT the context manager (the lifespan's startup jobs reach
    Supabase). The bearer IS the user id: both auth dependencies are overridden to read it, so
    the token-keyed limiter sees a different caller per header. Returns the client, the
    verifier stub and the service stub."""
    from fastapi import Depends, Header

    from app.main import app

    def _user_id(authorization: str = Header(...)) -> str:
        return authorization.removeprefix("Bearer ").strip()

    def _user(user_id: str = Depends(get_current_user_id)) -> dict:
        return {"id": user_id, "tier": "free"}

    monkeypatch.setitem(app.dependency_overrides, get_current_user_id, _user_id)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, _user)
    verifier, service = _FakeVerifier(), _FakeIAPService(result=_SUBSCRIPTION_RESULT)
    monkeypatch.setattr(billing, "verify_signed_transaction", verifier)
    monkeypatch.setattr(billing, "get_iap_service", lambda: service)
    return TestClient(app), verifier, service


def _verify_as(client, user_id):
    return client.post(
        _VERIFY_ROUTE, json={"signed_transaction": _SIGNED},
        headers={"Authorization": f"Bearer {user_id}"},
    )


def test_the_31st_verify_in_a_minute_is_refused_before_any_work(wire):
    client, verifier, service = wire
    buyer, other = f"u-{uuid.uuid4()}", f"u-{uuid.uuid4()}"   # fresh windows every run
    assert (billing._VERIFY_MAX_PER_WINDOW, billing._VERIFY_WINDOW_SECONDS) == (30, 60)

    for i in range(billing._VERIFY_MAX_PER_WINDOW):
        r = _verify_as(client, buyer)
        assert r.status_code == 200, (i, r.text)
    assert len(service.calls) == len(verifier.calls) == 30

    r = _verify_as(client, buyer)
    assert r.status_code == 429, r.text
    assert r.headers.get("retry-after") == "60"
    body = r.json()
    # The APIErrorResponse shape (invariant 3), not FastAPI's bare {"detail": ...}.
    assert {"error_code", "message", "user_message", "action", "details"} <= body.keys(), body
    assert body["error_code"] == ErrorCode.SYSTEM_BUSY.value
    assert body["action"] == "retry_later"
    assert "contact support" not in body["user_message"].lower()
    assert len(verifier.calls) == 30, "the refused call still ran Apple's chain check"
    assert len(service.calls) == 30, "the refused call still reached apply_verified_transaction"

    # Another account keeps its own window.
    r = _verify_as(client, other)
    assert r.status_code == 200, r.text
    assert service.calls[-1][0] == other


def test_the_limiter_is_token_keyed_and_attached_ahead_of_the_handler():
    """A decorator dependency resolves BEFORE `get_current_user`'s `users` read, and a
    `UserIdRateLimitChecker` keys on the token's id (no read, never the forgeable IP). The
    webhook must not get it: a per-user limiter there could refuse Apple."""
    from fastapi.routing import APIRoute

    from app.dependencies import UserIdRateLimitChecker
    from app.main import app

    def _limiters(path):
        (route,) = [r for r in app.routes
                    if isinstance(r, APIRoute) and r.path == path and "POST" in r.methods]
        return [d.dependency for d in route.dependencies
                if isinstance(d.dependency, UserIdRateLimitChecker)]

    (limiter,) = _limiters(_VERIFY_ROUTE)
    assert (limiter.bucket, limiter.max_requests, limiter.window_seconds) == (
        "billing_verify", 30, 60)
    assert _limiters("/api/v1/billing/app-store-notifications") == []
