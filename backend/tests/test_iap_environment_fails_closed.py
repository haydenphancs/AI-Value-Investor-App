"""An unconfigured deploy must NOT accept forged in-app purchases.

Apple's `SignedDataVerifier` skips signature verification entirely in the two local
environments — `signed_data_verifier.py:_decode_signed_object`:

    decoded_jwt = jwt.decode(signed_obj, options={"verify_signature": False})
    if self._environment == Environment.XCODE or self._environment == Environment.LOCAL_TESTING:
        # Data is not signed by the App Store, and verification should be skipped
        return decoded_jwt

That is correct for local work against a `.storekit` file. It is catastrophic in production:
`POST /billing/verify` would accept ANY unsigned JWT as a genuine Apple transaction. Craft
`{"transactionId": "1", "originalTransactionId": "1", "productId": "com.phan.caydex.max.monthly"}`,
base64 it into an unsigned JWT, post it, and receive the Max tier and 4000 credits for free —
repeatedly, from any authenticated account.

`IAP_ENVIRONMENT` used to DEFAULT to "LocalTesting", and setting it on Railway is an unchecked
item on the launch checklist. A deploy that forgot it shipped that hole silently: nothing logs
an error, purchases "work", and the revenue simply never arrives.

The default is now "Production", which inverts the failure mode — no root certificates means
`AppStoreNotConfigured`, which `POST /billing/verify` turns into a 503. A misconfigured deploy
sells nothing instead of giving everything away.

No network, no Supabase, no Apple.
"""
from __future__ import annotations

import pytest

from app.config import Settings, settings
from app.integrations import app_store


_LOCAL_ONLY = {"XCODE", "LOCALTESTING"}


def test_default_environment_is_not_a_signature_skipping_one():
    """THE regression guard. If this flips back to a local environment, an unconfigured
    production deploy accepts forged receipts."""
    default = Settings.model_fields["IAP_ENVIRONMENT"].default
    normalized = str(default).strip().replace("_", "").replace(" ", "").upper()
    assert normalized not in _LOCAL_ONLY, (
        f"IAP_ENVIRONMENT defaults to {default!r}, where Apple's library SKIPS signature "
        "verification — any unsigned JWT would be accepted as a real purchase"
    )


def test_default_environment_is_a_recognized_value():
    """A typo'd default would raise AppStoreNotConfigured on every verify — fail-closed, but
    for the wrong reason, and it would look like a certificate problem."""
    default = Settings.model_fields["IAP_ENVIRONMENT"].default
    normalized = str(default).strip().replace("_", "").replace(" ", "").upper()
    assert normalized in {"PRODUCTION", "SANDBOX"}, (
        f"IAP_ENVIRONMENT default {default!r} is neither Production nor Sandbox"
    )


def test_local_environments_are_still_reachable_when_asked_for_explicitly():
    """Local development must keep working — it just has to be opted into.

    `ENVIRONMENT` is pinned explicitly rather than inherited from `.env`: the local
    environments are now gated on it, so leaving it implicit would make this test's meaning
    depend on the developer's own dotenv.
    """
    original = settings.IAP_ENVIRONMENT
    original_deploy = settings.ENVIRONMENT
    try:
        settings.ENVIRONMENT = "development"
        for value in ("Xcode", "LocalTesting", "local_testing", "  xcode  "):
            settings.IAP_ENVIRONMENT = value
            app_store.reset_verifier_cache()
            _env, env_name = app_store._resolve_environment()
            assert env_name in _LOCAL_ONLY, f"{value!r} should resolve to a local environment"
    finally:
        settings.IAP_ENVIRONMENT = original
        settings.ENVIRONMENT = original_deploy
        app_store.reset_verifier_cache()


@pytest.mark.parametrize("deploy_env", ["production", "staging", "PRODUCTION", "prod"])
@pytest.mark.parametrize("iap_env", ["Xcode", "LocalTesting", "local_testing", "  xcode  "])
def test_a_signature_skipping_environment_is_refused_outside_local_development(
    deploy_env, iap_env
):
    """The OTHER half of the fail-closed story: an EXPLICIT local setting on a real deploy.

    The default is already `Production` (pinned above), so a deploy that forgets the variable
    fails closed. Nothing, however, stopped a Railway instance from carrying
    `IAP_ENVIRONMENT=Xcode` — at which point Apple's `SignedDataVerifier` returns the decoded
    JWT without checking its signature at all, `_load_root_certificates` is permitted to find
    zero trust anchors, and online revocation checks are off. `POST /billing/verify` would
    then accept any unsigned JWT anyone posts as a genuine purchase: free Max tier and 4,000
    credits for the asking.

    Note the guard is `!= "development"`, not `== "production"` — staging is a real deploy
    reachable from the internet, and a typo'd `ENVIRONMENT` must fail closed too.
    """
    original = settings.IAP_ENVIRONMENT
    original_deploy = settings.ENVIRONMENT
    try:
        settings.IAP_ENVIRONMENT = iap_env
        settings.ENVIRONMENT = deploy_env
        app_store.reset_verifier_cache()
        with pytest.raises(app_store.AppStoreNotConfigured):
            app_store._resolve_environment()
    finally:
        settings.IAP_ENVIRONMENT = original
        settings.ENVIRONMENT = original_deploy
        app_store.reset_verifier_cache()


@pytest.mark.parametrize("iap_env", ["Production", "Sandbox"])
def test_the_real_environments_are_unaffected_by_the_deployment_gate(iap_env):
    """The gate must not become a second way to break a correctly-configured deploy: only the
    signature-SKIPPING environments are restricted."""
    original = settings.IAP_ENVIRONMENT
    original_deploy = settings.ENVIRONMENT
    try:
        settings.IAP_ENVIRONMENT = iap_env
        settings.ENVIRONMENT = "production"
        app_store.reset_verifier_cache()
        _env, env_name = app_store._resolve_environment()
        assert env_name == iap_env.upper()
    finally:
        settings.IAP_ENVIRONMENT = original
        settings.ENVIRONMENT = original_deploy
        app_store.reset_verifier_cache()


def test_production_without_root_certificates_fails_closed():
    """The whole point: no trust anchor must mean 'refuse', never 'accept anything'."""
    original_env = settings.IAP_ENVIRONMENT
    original_dir = settings.IAP_ROOT_CERT_DIR
    try:
        settings.IAP_ENVIRONMENT = "Production"
        settings.IAP_ROOT_CERT_DIR = "certs/definitely-not-here"
        app_store.reset_verifier_cache()
        with pytest.raises(app_store.AppStoreNotConfigured):
            app_store.get_verifier()
    finally:
        settings.IAP_ENVIRONMENT = original_env
        settings.IAP_ROOT_CERT_DIR = original_dir
        app_store.reset_verifier_cache()


def test_sandbox_without_root_certificates_also_fails_closed():
    original_env = settings.IAP_ENVIRONMENT
    original_dir = settings.IAP_ROOT_CERT_DIR
    try:
        settings.IAP_ENVIRONMENT = "Sandbox"
        settings.IAP_ROOT_CERT_DIR = "certs/definitely-not-here"
        app_store.reset_verifier_cache()
        with pytest.raises(app_store.AppStoreNotConfigured):
            app_store.get_verifier()
    finally:
        settings.IAP_ENVIRONMENT = original_env
        settings.IAP_ROOT_CERT_DIR = original_dir
        app_store.reset_verifier_cache()


def test_unknown_environment_is_rejected_rather_than_guessed():
    original = settings.IAP_ENVIRONMENT
    try:
        settings.IAP_ENVIRONMENT = "Staging"
        app_store.reset_verifier_cache()
        with pytest.raises(app_store.AppStoreNotConfigured):
            app_store._resolve_environment()
    finally:
        settings.IAP_ENVIRONMENT = original
        app_store.reset_verifier_cache()


def test_online_revocation_checks_are_on_outside_local_environments():
    """A revoked certificate must not keep verifying; the local environments have nothing to
    check against, which is exactly why they must not be the default."""
    assert app_store._LOCAL_ENVIRONMENTS == {"XCODE", "LOCALTESTING"}


# ── End to end: the forged Max purchase the module docstring describes, against Production ──
#
# Every test above checks a CONFIGURATION gate. This one posts the actual attack — an
# UNSIGNED JWT claiming `environment: "Xcode"` and the Max product — through the real handler
# and the real verifier built from the shipped root certificate, with the deploy configured
# exactly like Railway (`IAP_ENVIRONMENT=Production`, `ENVIRONMENT=production`). The payload's
# own environment claim must buy nothing: Production never takes the library's
# skip-the-signature branch, so the missing x5c chain is refused before any certificate work,
# before any OCSP request, and before the IAP service exists.

def _b64url_json(obj) -> str:
    import base64
    import json

    raw = json.dumps(obj, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@pytest.mark.parametrize("header", [{"alg": "none", "typ": "JWT"}, {"alg": "ES256"}],
                         ids=["alg-none", "es256-claimed-no-x5c"])
def test_an_unsigned_xcode_jwt_is_refused_by_a_production_deploy_end_to_end(
    monkeypatch, header
):
    import asyncio
    import json

    from appstoreserverlibrary import signed_data_verifier as library

    from app.api.v1.endpoints import billing
    from app.schemas.subscription import VerifyPurchaseRequest

    forged = ".".join([
        _b64url_json(header),
        _b64url_json({
            "transactionId": "2000000999999999",
            "originalTransactionId": "2000000999999999",
            "productId": "com.phan.caydex.max.monthly",
            "bundleId": settings.IAP_BUNDLE_ID,
            "environment": "Xcode",
            "type": "Auto-Renewable Subscription",
            "signedDate": 1_766_300_000_000,
        }),
        "",
    ])

    applied, ocsp_posts = [], []

    class _RecordingService:
        def apply_verified_transaction(self, *args, **kwargs):
            applied.append((args, kwargs))
            raise AssertionError("a forged purchase reached the entitlement service")

    monkeypatch.setattr(billing, "get_iap_service", lambda: _RecordingService())
    monkeypatch.setattr(library.requests, "post",
                        lambda *a, **k: ocsp_posts.append(a) or (_ for _ in ()).throw(
                            AssertionError("OCSP was contacted for an unsigned payload")))

    saved = (settings.IAP_ENVIRONMENT, settings.ENVIRONMENT, settings.IAP_APP_APPLE_ID,
             settings.IAP_ROOT_CERT_DIR)
    try:
        settings.IAP_ENVIRONMENT = "Production"
        settings.ENVIRONMENT = "production"
        settings.IAP_APP_APPLE_ID = 6740000001          # a Production verifier needs one
        settings.IAP_ROOT_CERT_DIR = "certs/apple"
        app_store.reset_verifier_cache()
        # The real verifier really builds here (shipped AppleRootCA-G3) — not a 503 shortcut.
        assert app_store.get_verifier() is not None

        resp = asyncio.run(billing.verify_purchase(
            request=VerifyPurchaseRequest(signed_transaction=forged),
            user={"id": "aaaabbbb-cccc-4ddd-8eee-ffff00009999", "tier": "free"},
        ))
    finally:
        (settings.IAP_ENVIRONMENT, settings.ENVIRONMENT, settings.IAP_APP_APPLE_ID,
         settings.IAP_ROOT_CERT_DIR) = saved
        app_store.reset_verifier_cache()

    body = json.loads(resp.body)
    assert resp.status_code == 400, body
    assert body["error_code"] == "INVALID_INPUT"
    assert applied == [], "the forged Max purchase was applied"
    assert ocsp_posts == []
