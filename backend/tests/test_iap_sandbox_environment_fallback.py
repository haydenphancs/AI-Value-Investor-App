"""App Review buys in SANDBOX against the build submitted for PRODUCTION.

Apple's `SignedDataVerifier` is constructed for exactly one environment and hard-rejects a
payload whose `environment` field differs:

    if decoded_transaction_info.environment != self._environment:
        raise VerificationException(VerificationStatus.INVALID_ENVIRONMENT)

So a server running the launch setting `IAP_ENVIRONMENT=Production` used to answer HTTP 400 to
every purchase a reviewer made, and the submission would be rejected for "in-app purchase
doesn't work". It never reproduces for the developer, because their own sandbox testing runs
against a backend set to Sandbox — the mismatch only exists in the one configuration nobody
tests: production server, sandbox purchase.

The fix accepts the sibling environment, and these tests pin the two halves of it:

* it ACCEPTS a correctly-signed payload from the sibling environment, and
* it still REJECTS everything else — bad signature, untrusted chain, wrong bundle id — and
  never cross-accepts a LOCAL environment, where signature verification is skipped entirely.

The second half is the one that matters. A fallback that retried on any failure would turn
"try the other environment" into "try until something says yes".

No network, no Apple, no Supabase — the verifiers are stubbed at the library boundary.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from appstoreserverlibrary.signed_data_verifier import (
    VerificationException,
    VerificationStatus,
)

from app.integrations import app_store


_TXN = {"transactionId": "2000000000000001", "productId": "com.phan.caydex.pro.monthly"}


class _StubVerifier:
    """Models the real library: chain/signature first, then bundle id, then environment."""

    def __init__(self, environment: str, calls: list):
        self._environment = environment
        self._calls = calls

    def _check(self, blob):
        self._calls.append(self._environment)
        if blob.get("forged"):
            # `_decode_signed_object` rejects before any environment comparison.
            raise VerificationException(VerificationStatus.VERIFICATION_FAILURE)
        if blob.get("bundle_mismatch"):
            raise VerificationException(VerificationStatus.INVALID_APP_IDENTIFIER)
        if blob.get("environment") != self._environment:
            raise VerificationException(VerificationStatus.INVALID_ENVIRONMENT)
        return dict(_TXN, environment=blob["environment"])

    def verify_and_decode_signed_transaction(self, blob):
        return self._check(blob)

    def verify_and_decode_notification(self, blob):
        return self._check(blob)


@pytest.fixture
def wired(monkeypatch):
    """Configured for PRODUCTION with a SANDBOX sibling available."""
    calls: list = []
    primary = _StubVerifier("Production", calls)
    siblings = {"SANDBOX": _StubVerifier("Sandbox", calls)}

    monkeypatch.setattr(app_store, "get_verifier", lambda: primary)
    monkeypatch.setattr(app_store, "_get_sibling_verifiers", lambda: siblings)
    monkeypatch.setattr(app_store, "_resolve_environment", lambda: (None, "PRODUCTION"))
    return calls


# ── The bug this fixes ────────────────────────────────────────────────────────

def test_sandbox_payload_is_accepted_while_configured_for_production(wired):
    """THE App Review case. Without the fallback this raised and the reviewer saw a 400."""
    out = app_store._verify_with_environment_fallback(
        "verify_and_decode_signed_transaction", {"environment": "Sandbox"}
    )
    assert out["transactionId"] == _TXN["transactionId"]
    assert wired == ["Production", "Sandbox"], "should try the configured env first"


def test_production_payload_still_takes_the_primary_verifier(wired):
    """The normal path must not pay for the fallback: one call, no sibling consulted."""
    app_store._verify_with_environment_fallback(
        "verify_and_decode_signed_transaction", {"environment": "Production"}
    )
    assert wired == ["Production"]


def test_notifications_get_the_same_treatment(wired):
    """Server notifications carry the same environment field, so a Sandbox notification
    against a Production server would otherwise be dropped — and dropped notifications are
    how a refunded user keeps their tier."""
    out = app_store._verify_with_environment_fallback(
        "verify_and_decode_notification", {"environment": "Sandbox"}
    )
    assert out["transactionId"] == _TXN["transactionId"]


# ── The half that must NOT weaken ─────────────────────────────────────────────

def test_a_forged_payload_is_rejected_by_every_verifier(wired):
    """The fallback must not become 'ask around until someone says yes'. A signature failure
    fails identically in both environments."""
    with pytest.raises(VerificationException) as ei:
        app_store._verify_with_environment_fallback(
            "verify_and_decode_signed_transaction",
            {"environment": "Sandbox", "forged": True},
        )
    assert ei.value.status is VerificationStatus.VERIFICATION_FAILURE
    assert wired == ["Production"], "a signature failure must not be retried at all"


def test_wrong_bundle_id_is_not_retried(wired):
    """INVALID_APP_IDENTIFIER means the receipt is for a different app. Retrying it in
    another environment would be meaningless and would mask the real reason."""
    with pytest.raises(VerificationException) as ei:
        app_store._verify_with_environment_fallback(
            "verify_and_decode_signed_transaction",
            {"environment": "Production", "bundle_mismatch": True},
        )
    assert ei.value.status is VerificationStatus.INVALID_APP_IDENTIFIER
    assert wired == ["Production"]


def test_only_the_environment_status_is_treated_as_retryable():
    """Pins the predicate itself, so a future edit can't widen it to `any VerificationException`."""
    assert app_store._is_environment_mismatch(
        VerificationException(VerificationStatus.INVALID_ENVIRONMENT)
    )
    for status in VerificationStatus:
        if status is VerificationStatus.INVALID_ENVIRONMENT:
            continue
        assert not app_store._is_environment_mismatch(VerificationException(status)), (
            f"{status.name} must stay fatal"
        )
    assert not app_store._is_environment_mismatch(ValueError("unrelated"))


# ── NOTIFICATIONS: the fallback above never actually fired on this path ───────
#
# `_StubVerifier` checks bundle id, then environment — which is how the library treats
# TRANSACTIONS. Notifications go through `_verify_notification`, which is materially
# different, and modelling it wrongly is why `test_notifications_get_the_same_treatment`
# passed while every real sandbox notification was rejected 400. (Same failure mode the
# `_to_dict` docstring records: "survived 35 IAP tests because they all feed plain dicts,
# never a real library model.")
#
# Verified against appstoreserverlibrary 1.x, SignedDataVerifier._verify_notification:
#
#     if bundle_id != self._bundle_id or (
#         self._environment == Environment.PRODUCTION and app_apple_id != self._app_apple_id
#     ):
#         raise VerificationException(VerificationStatus.INVALID_APP_IDENTIFIER)
#     if environment != self._environment:
#         raise VerificationException(VerificationStatus.INVALID_ENVIRONMENT)
#
# Apple omits `data.appAppleId` in Sandbox, so a Sandbox notification hitting a PRODUCTION
# verifier raises INVALID_APP_IDENTIFIER and never reaches the environment comparison.

_APP_APPLE_ID = 6740000001


class _NotificationVerifier:
    """Faithful port of `SignedDataVerifier._verify_notification`, order included."""

    def __init__(self, environment: str, calls: list):
        self._environment = environment
        self._bundle_id = "com.phan.caydex"
        self._app_apple_id = _APP_APPLE_ID
        self._calls = calls

    def verify_and_decode_notification(self, blob):
        self._calls.append(self._environment)
        if blob.get("forged"):
            raise VerificationException(VerificationStatus.VERIFICATION_FAILURE)

        bundle_id = blob.get("bundleId", "com.phan.caydex")
        # Apple does not send appAppleId in Sandbox.
        app_apple_id = _APP_APPLE_ID if blob.get("environment") == "Production" else None

        if bundle_id != self._bundle_id or (
            self._environment == "Production" and app_apple_id != self._app_apple_id
        ):
            raise VerificationException(VerificationStatus.INVALID_APP_IDENTIFIER)
        if blob.get("environment") != self._environment:
            raise VerificationException(VerificationStatus.INVALID_ENVIRONMENT)
        return dict(_TXN, environment=blob["environment"], notificationType="DID_RENEW")


@pytest.fixture
def notif_wired(monkeypatch):
    calls: list = []
    monkeypatch.setattr(app_store, "get_verifier", lambda: _NotificationVerifier("Production", calls))
    monkeypatch.setattr(
        app_store, "_get_sibling_verifiers",
        lambda: {"SANDBOX": _NotificationVerifier("Sandbox", calls)},
    )
    monkeypatch.setattr(app_store, "_resolve_environment", lambda: (None, "PRODUCTION"))
    return calls


def test_a_sandbox_notification_is_accepted_against_a_production_server(notif_wired):
    """THE bug. Every sandbox notification used to 400 — and it surfaces the moment you set
    the Server Notifications URL in App Store Connect, where it reads as a wrong URL."""
    out = app_store._verify_with_environment_fallback(
        "verify_and_decode_notification", {"environment": "Sandbox"}
    )
    assert out["notificationType"] == "DID_RENEW"
    assert notif_wired == ["Production", "Sandbox"], "configured env must be tried first"


def test_a_production_notification_still_takes_the_primary_verifier(notif_wired):
    app_store._verify_with_environment_fallback(
        "verify_and_decode_notification", {"environment": "Production"}
    )
    assert notif_wired == ["Production"]


def test_a_notification_for_a_DIFFERENT_APP_is_still_rejected(notif_wired):
    """The bundle id is what the retry must not weaken. The sibling verifier re-runs the
    identical `bundle_id != self._bundle_id` test — only the appAppleId comparison is
    skipped, exactly as the library itself skips it outside Production."""
    with pytest.raises(VerificationException) as ei:
        app_store._verify_with_environment_fallback(
            "verify_and_decode_notification",
            {"environment": "Sandbox", "bundleId": "com.someone.else"},
        )
    assert ei.value.status is VerificationStatus.INVALID_APP_IDENTIFIER
    assert notif_wired == ["Production", "Sandbox"], "retried, and rejected by both"


def test_a_forged_notification_is_never_retried(notif_wired):
    with pytest.raises(VerificationException) as ei:
        app_store._verify_with_environment_fallback(
            "verify_and_decode_notification",
            {"environment": "Sandbox", "forged": True},
        )
    assert ei.value.status is VerificationStatus.VERIFICATION_FAILURE
    assert notif_wired == ["Production"]


def test_the_widened_status_is_scoped_to_notifications_only():
    """On a TRANSACTION there is no appAppleId comparison, so INVALID_APP_IDENTIFIER means a
    genuine bundle-id mismatch — a different app — and must stay fatal."""
    exc = VerificationException(VerificationStatus.INVALID_APP_IDENTIFIER)

    assert app_store._is_environment_mismatch(exc, "verify_and_decode_notification")
    assert not app_store._is_environment_mismatch(exc, "verify_and_decode_signed_transaction")
    assert not app_store._is_environment_mismatch(exc), "the default must stay strict"

    # And nothing else widens, on either path.
    for status in VerificationStatus:
        if status.name in {"INVALID_ENVIRONMENT", "INVALID_APP_IDENTIFIER"}:
            continue
        assert not app_store._is_environment_mismatch(
            VerificationException(status), "verify_and_decode_notification"
        ), f"{status.name} must stay fatal even on the notification path"


def test_a_transaction_with_a_bundle_mismatch_is_still_not_retried(wired):
    """Belt and braces on the scoping, through the real entry point rather than the predicate."""
    with pytest.raises(VerificationException) as ei:
        app_store._verify_with_environment_fallback(
            "verify_and_decode_signed_transaction",
            {"environment": "Sandbox", "bundle_mismatch": True},
        )
    assert ei.value.status is VerificationStatus.INVALID_APP_IDENTIFIER
    assert wired == ["Production"], "must not consult the sibling"


# ── Local environments are never cross-accepted ───────────────────────────────

@pytest.mark.parametrize("env_name", ["XCODE", "LOCALTESTING"])
def test_local_environments_have_no_siblings(env_name):
    """Xcode / LocalTesting SKIP signature verification. Cross-accepting one from a real
    environment would accept forged, unsigned purchases — the exact hole that making
    IAP_ENVIRONMENT default to Production was meant to close."""
    assert app_store._sibling_environments(env_name) == []


def test_real_environments_are_siblings_of_each_other():
    assert [n for _, n in app_store._sibling_environments("PRODUCTION")] == ["SANDBOX"]
    assert [n for _, n in app_store._sibling_environments("SANDBOX")] == ["PRODUCTION"]


def test_no_local_environment_is_ever_offered_as_a_sibling():
    """Belt and braces: whatever the configured environment, a signature-skipping one must
    never appear in the fallback set."""
    for env_name in ["PRODUCTION", "SANDBOX", "XCODE", "LOCALTESTING"]:
        names = {n for _, n in app_store._sibling_environments(env_name)}
        assert not (names & app_store._LOCAL_ENVIRONMENTS)


# ── Apple's OCSP responder unreachable (2026-12-21, iap-verify finding 1) ─────────────
#
# The library raises RETRYABLE_VERIFICATION_FAILURE when its revocation check cannot reach
# Apple. That is "try again", never "forged" — and never a reason to ask the OTHER
# environment either (`_is_environment_mismatch` above stays strict). Each verifier keeps its
# own 15-minute chain cache, so the SIBLING can hit the outage while the primary's warm cache
# does not: an App Review Sandbox purchase on a Production server then answered 400 "contact
# support" (the primary's environment mismatch) for what was only an outage.

class _OcspVerifier:
    """Blob = the environment the payload was signed for. `outage=True` models a cold chain
    cache whose OCSP request fails; otherwise the environment check runs as the library's."""

    def __init__(self, environment: str, calls: list, *, outage=False, refusal=None):
        self._environment, self._calls = environment, calls
        self._outage, self._refusal = outage, refusal

    def _check(self, blob, kind):
        self._calls.append(self._environment)
        if self._outage:
            raise VerificationException(VerificationStatus.RETRYABLE_VERIFICATION_FAILURE)
        if self._refusal is not None:
            raise VerificationException(self._refusal)
        if blob != self._environment:
            # A Sandbox notification on a Production verifier trips the appAppleId check
            # first (see `_NotificationVerifier`); a transaction reaches the environment one.
            raise VerificationException(
                VerificationStatus.INVALID_APP_IDENTIFIER if kind == "notification"
                else VerificationStatus.INVALID_ENVIRONMENT)
        # A model-like object: `_to_dict` flattens an object's fields (a bare dict reads empty).
        if kind == "notification":
            return SimpleNamespace(notificationType="DID_RENEW", environment=blob)
        return SimpleNamespace(**_TXN, environment=blob)

    def verify_and_decode_signed_transaction(self, blob):
        return self._check(blob, "transaction")

    def verify_and_decode_notification(self, blob):
        return self._check(blob, "notification")


def _ocsp_wired(monkeypatch, *, primary, sibling):
    calls: list = []
    p = _OcspVerifier("Production", calls, **primary)
    s = _OcspVerifier("Sandbox", calls, **sibling)
    monkeypatch.setattr(app_store, "get_verifier", lambda: p)
    monkeypatch.setattr(app_store, "_get_sibling_verifiers", lambda: {"SANDBOX": s})
    monkeypatch.setattr(app_store, "_resolve_environment", lambda: (None, "PRODUCTION"))
    return calls


def test_a_primary_outage_is_never_retried_in_the_sibling_environment(monkeypatch):
    calls = _ocsp_wired(monkeypatch, primary={"outage": True}, sibling={})
    with pytest.raises(app_store.AppStoreVerificationUnavailable):
        app_store.verify_signed_transaction("Sandbox")
    assert calls == ["Production"], "an outage must not be retried against the sibling"


def test_an_outage_on_the_sibling_is_a_retry_not_the_primarys_mismatch(monkeypatch):
    """THE App Review case during an Apple outage: Production says "wrong environment" (its
    chain cache warm), the Sandbox sibling cannot reach OCSP. Answering the primary's
    mismatch is a 400 telling a reviewer whose purchase is fine to contact support."""
    calls = _ocsp_wired(monkeypatch, primary={}, sibling={"outage": True})
    with pytest.raises(app_store.AppStoreVerificationUnavailable):
        app_store.verify_signed_transaction("Sandbox")
    assert calls == ["Production", "Sandbox"]


def test_a_sibling_outage_on_a_notification_is_a_retry_too(monkeypatch):
    calls = _ocsp_wired(monkeypatch, primary={}, sibling={"outage": True})
    with pytest.raises(app_store.AppStoreVerificationUnavailable):
        app_store.verify_notification("Sandbox")
    assert calls == ["Production", "Sandbox"]


@pytest.mark.parametrize("refusal", [VerificationStatus.VERIFICATION_FAILURE,
                                     VerificationStatus.INVALID_CERTIFICATE,
                                     VerificationStatus.INVALID_ENVIRONMENT],
                         ids=lambda s: s.name)
def test_a_sibling_that_REFUSES_still_ends_in_a_rejection(monkeypatch, refusal):
    """The twin: only the outage status changes the answer. A sibling that genuinely refuses
    leaves the primary's mismatch standing — a 400, never a "try again" for a bad payload."""
    _ocsp_wired(monkeypatch, primary={}, sibling={"refusal": refusal})
    with pytest.raises(app_store.AppStoreVerificationFailed) as ei:
        app_store.verify_signed_transaction("Sandbox")
    assert not isinstance(ei.value, app_store.AppStoreNotConfigured)
    assert "INVALID_ENVIRONMENT" in str(ei.value), "the PRIMARY's mismatch is the answer"


def test_the_sibling_fallback_still_accepts_when_nobody_is_down(monkeypatch):
    """Control: the outage bookkeeping must not disturb the ordinary acceptance."""
    calls = _ocsp_wired(monkeypatch, primary={}, sibling={})
    assert app_store.verify_signed_transaction("Sandbox")["transactionId"] == _TXN["transactionId"]
    assert calls == ["Production", "Sandbox"]
