"""Billing / App Store hardening, 2026-12-21 (plans, credits & IAP deep check — group A).

Three things no test had ever run for real:

1. **Forged JWS against the REAL production verifier.** Every IAP test so far stubbed Apple's
   `SignedDataVerifier`, so nothing proved what the shipped one — built from the committed
   AppleRootCA-G3, `IAP_ENVIRONMENT=Production` — does with the classic forgeries: `alg: none`,
   HS256 keyed with Apple's PUBLIC root (algorithm confusion), an x5c chain of the wrong length,
   a self-made chain, Apple's own root replayed as every certificate. Each must be a terminal
   `AppStoreVerificationFailed` (→ 400), refused before any OCSP request (so before any network,
   which also keeps this file hermetic), never offered to the sibling Sandbox verifier, and
   never reaching the IAP service.

2. **Notifications that carry no transaction** (TEST, RENEWAL_EXTENSION / SUMMARY): extracted
   as None, never "verified", and applied as `ignored_no_transaction` without one table read.

3. **A purchase whose appAccountToken names a DELETED account**, end to end through
   `POST /billing/verify` with the REAL `IAPService` (pack AND subscription): refused exactly
   like a live other account — deletion purged every dedup row, so the token is the only replay
   barrier left — but answered with its own terminal 409 `PURCHASE_OWNER_DELETED` instead of
   "sign in with that account". A live other owner keeps `PURCHASE_ACCOUNT_MISMATCH`; a failed
   `users` read is a 503. Nothing is written in any of them.

No network, no Supabase, no Apple: certificates are minted in-process with `cryptography`,
and `requests.post` (the library's only network call, its OCSP check) is a tripwire.
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import hmac
import json
from pathlib import Path
from types import SimpleNamespace

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.api.error_response import ErrorCode
from app.api.v1.endpoints import billing
from app.config import settings
from app.integrations import app_store
from app.schemas.subscription import VerifyPurchaseRequest
from app.services import iap_service as svc

_CERT_DIR = Path(__file__).resolve().parents[1] / "certs" / "apple"
_APPLE_ROOT_DER = (_CERT_DIR / "AppleRootCA-G3.der").read_bytes()
_BUYER = "aaaaaaaa-0000-4000-8000-0000000000aa"


# ── helpers ───────────────────────────────────────────────────────────────────────────────

def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _segment(obj) -> str:
    return _b64url(json.dumps(obj, separators=(",", ":")).encode())


def _x5c(der: bytes) -> str:
    """An x5c entry is STANDARD base64 of the DER (RFC 7515 §4.1.6), not base64url."""
    return base64.b64encode(der).decode()


def _claims() -> dict:
    """What a forger wants: the Max tier, in this app's bundle, claiming Production."""
    return {
        "transactionId": "2000000888888888",
        "originalTransactionId": "2000000888888888",
        "productId": settings.IAP_PRODUCT_MAX_MONTHLY,
        "bundleId": settings.IAP_BUNDLE_ID,
        "environment": "Production",
        "type": "Auto-Renewable Subscription",
        "purchaseDate": 1_766_300_000_000,
        "signedDate": 1_766_300_000_000,
    }


def _cert(cn: str, key, *, issuer_cn: str | None = None, issuer_key=None, ca: bool) -> bytes:
    now = dt.datetime.now(dt.timezone.utc)
    return (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_cn or cn)]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .sign(issuer_key or key, hashes.SHA256())
        .public_bytes(serialization.Encoding.DER)
    )


@pytest.fixture(scope="module")
def forger():
    """A complete, internally valid ES256 chain that impersonates Apple's names — everything a
    forger can make without Apple's private keys."""
    root_key, inter_key, leaf_key = (ec.generate_private_key(ec.SECP256R1()) for _ in range(3))
    root_cn = "Apple Root CA - G3"
    inter_cn = "Apple Worldwide Developer Relations Certification Authority"
    root = _cert(root_cn, root_key, ca=True)
    inter = _cert(inter_cn, inter_key, issuer_cn=root_cn, issuer_key=root_key, ca=True)
    leaf = _cert("Prod ECC Mac App Store and iTunes Store Receipt Signing", leaf_key,
                 issuer_cn=inter_cn, issuer_key=inter_key, ca=False)
    return SimpleNamespace(key=leaf_key, root=_x5c(root), inter=_x5c(inter), leaf=_x5c(leaf))


def _es256(forger, x5c: list[str]) -> str:
    return jwt.encode(_claims(), forger.key, algorithm="ES256", headers={"x5c": x5c})


def _hs256_keyed_with_apple_root() -> str:
    """Algorithm confusion: sign with HMAC using the verifier's own PUBLIC trust anchor as the
    secret. Built by hand — a JWT library refuses to do it, which is rather the point."""
    header = {"alg": "HS256", "typ": "JWT", "x5c": [_x5c(_APPLE_ROOT_DER)] * 3}
    signing_input = f"{_segment(header)}.{_segment(_claims())}"
    sig = hmac.new(_APPLE_ROOT_DER, signing_input.encode(), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url(sig)}"


# (id, builder, the library status that must refuse it)
_FORGERIES = [
    ("alg-none-no-x5c",
     lambda f: f"{_segment({'alg': 'none', 'typ': 'JWT'})}.{_segment(_claims())}.",
     "VERIFICATION_FAILURE"),
    ("alg-none-with-x5c",
     lambda f: f"{_segment({'alg': 'none', 'x5c': [f.leaf, f.inter, f.root]})}."
               f"{_segment(_claims())}.",
     "VERIFICATION_FAILURE"),
    ("hs256-keyed-with-apple-root", lambda f: _hs256_keyed_with_apple_root(),
     "VERIFICATION_FAILURE"),
    ("es256-x5c-length-1", lambda f: _es256(f, [f.leaf]), "INVALID_CHAIN_LENGTH"),
    ("es256-x5c-length-2", lambda f: _es256(f, [f.leaf, f.inter]), "INVALID_CHAIN_LENGTH"),
    ("es256-x5c-length-4", lambda f: _es256(f, [f.leaf, f.inter, f.root, f.root]),
     "INVALID_CHAIN_LENGTH"),
    ("es256-self-made-chain", lambda f: _es256(f, [f.leaf, f.inter, f.root]),
     "VERIFICATION_FAILURE"),
    ("es256-apple-root-as-every-cert", lambda f: _es256(f, [_x5c(_APPLE_ROOT_DER)] * 3),
     "VERIFICATION_FAILURE"),
]


@pytest.fixture
def production(monkeypatch):
    """The REAL verifier, configured like Railway. OCSP and the sibling verifiers are
    tripwires: a forgery must be refused before either."""
    from appstoreserverlibrary import signed_data_verifier as library

    ocsp_posts: list = []
    siblings: list = []

    def _no_ocsp(*args, **kwargs):
        ocsp_posts.append(args)
        raise AssertionError("Apple's OCSP responder was contacted for a forged payload")

    def _no_siblings():
        siblings.append(True)
        return {}

    monkeypatch.setattr(library.requests, "post", _no_ocsp)
    monkeypatch.setattr(app_store, "_get_sibling_verifiers", _no_siblings)
    saved = (settings.IAP_ENVIRONMENT, settings.ENVIRONMENT, settings.IAP_APP_APPLE_ID,
             settings.IAP_ROOT_CERT_DIR)
    try:
        settings.IAP_ENVIRONMENT = "Production"
        settings.ENVIRONMENT = "production"
        settings.IAP_APP_APPLE_ID = 6740000001     # a Production verifier refuses to build without
        settings.IAP_ROOT_CERT_DIR = str(_CERT_DIR)
        app_store.reset_verifier_cache()
        assert app_store.get_verifier() is not None, "the real verifier must build"
        yield SimpleNamespace(ocsp_posts=ocsp_posts, siblings=siblings)
    finally:
        (settings.IAP_ENVIRONMENT, settings.ENVIRONMENT, settings.IAP_APP_APPLE_ID,
         settings.IAP_ROOT_CERT_DIR) = saved
        app_store.reset_verifier_cache()


class _RecordingService:
    def __init__(self):
        self.calls: list = []

    def apply_verified_transaction(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        raise AssertionError("a forged purchase reached the entitlement service")


# ── 1. Forgeries vs the real production verifier ─────────────────────────────────────────

@pytest.mark.parametrize("build, status_name", [(b, s) for _, b, s in _FORGERIES],
                         ids=[i for i, _, _ in _FORGERIES])
def test_a_forged_jws_is_a_terminal_rejection_from_the_real_production_verifier(
    production, forger, monkeypatch, build, status_name
):
    token = build(forger)

    with pytest.raises(app_store.AppStoreVerificationFailed) as ei:
        app_store.verify_signed_transaction(token)
    # A forgery is never "try again later": not the 503 family (which the OCSP-outage class
    # joined on 2026-12-21), and refused by the gate the case targets.
    assert not isinstance(ei.value, app_store.AppStoreNotConfigured)
    assert getattr(getattr(ei.value.__cause__, "status", None), "name", None) == status_name

    # The same token through the handler: 400, and the IAP service never constructed a grant.
    service = _RecordingService()
    monkeypatch.setattr(billing, "get_iap_service", lambda: service)
    resp = asyncio.run(billing.verify_purchase(
        request=VerifyPurchaseRequest(signed_transaction=token),
        user={"id": _BUYER, "tier": "free"},
    ))
    body = json.loads(resp.body)
    assert (resp.status_code, body["error_code"]) == (400, ErrorCode.INVALID_INPUT.value), body
    assert service.calls == []

    assert production.ocsp_posts == [], "a forgery got as far as the revocation check"
    assert production.siblings == [], "a forgery was offered to the sibling environment"


def test_a_forged_notification_is_refused_the_same_way(production, forger):
    """The webhook's envelope goes through `verify_notification`, whose sibling retry is
    WIDER (it also retries INVALID_APP_IDENTIFIER) — a forgery must still never reach it."""
    for build in (lambda f: _hs256_keyed_with_apple_root(),
                  lambda f: _es256(f, [f.leaf, f.inter, f.root])):
        with pytest.raises(app_store.AppStoreVerificationFailed) as ei:
            app_store.verify_notification(build(forger))
        assert not isinstance(ei.value, app_store.AppStoreNotConfigured)
    assert production.ocsp_posts == [] and production.siblings == []


# ── 2. Notifications that carry no transaction ────────────────────────────────────────────

def _library_data(**fields):
    from appstoreserverlibrary.models.Data import Data

    return Data(**fields)


@pytest.mark.parametrize(
    "notification",
    [
        {"notificationType": "TEST", "data": {"bundleId": "com.phan.caydex", "environment": "Sandbox"}},
        {"notificationType": "TEST", "data": SimpleNamespace(bundleId="com.phan.caydex")},
        {"notificationType": "TEST",
         "data": SimpleNamespace(bundleId="com.phan.caydex", signedTransactionInfo=None)},
        {"notificationType": "TEST", "data": {"signedTransactionInfo": ""}},
        {"notificationType": "RENEWAL_EXTENSION", "subtype": "SUMMARY",
         "summary": {"requestIdentifier": "r-1", "succeededCount": 3}},
        {"notificationType": "RENEWAL_EXTENSION", "subtype": "SUMMARY", "data": None},
        {"notificationType": "TEST"},
    ],
    ids=["dict-data", "object-data-no-field", "object-data-none", "empty-string",
         "summary-only", "data-null", "no-data"],
)
def test_a_notification_without_a_transaction_extracts_none_and_verifies_nothing(
    monkeypatch, notification
):
    verified: list = []

    def _never(blob):
        verified.append(blob)
        raise AssertionError("verified a transaction the notification does not carry")

    monkeypatch.setattr(app_store, "verify_signed_transaction", _never)
    assert app_store.extract_transaction_from_notification(notification) is None
    assert verified == []


def test_the_librarys_own_data_model_without_a_transaction_extracts_none(monkeypatch):
    """From the real verifier `data` is Apple's attrs `Data` object (`_to_dict` flattens only
    the top level), not a dict — the `getattr` branch, with every field present and None."""
    monkeypatch.setattr(app_store, "verify_signed_transaction",
                        lambda blob: pytest.fail("nothing to verify"))
    note = {"notificationType": "TEST", "data": _library_data(bundleId="com.phan.caydex")}
    assert app_store.extract_transaction_from_notification(note) is None


class _UntouchableDB:
    def __init__(self):
        self.calls: list = []

    def table(self, name):
        self.calls.append(("table", name))
        raise AssertionError(f"read {name!r} for a notification with no transaction")

    def rpc(self, name, *args, **kwargs):
        self.calls.append(("rpc", name))
        raise AssertionError(f"called {name!r} for a notification with no transaction")


@pytest.mark.parametrize("ntype, subtype",
                         [("TEST", ""), ("RENEWAL_EXTENSION", "SUMMARY"), ("RENEWAL_EXTENSION", "")])
@pytest.mark.parametrize("transaction", [None, {}], ids=["none", "empty"])
def test_apply_notification_ignores_it_without_touching_the_database(ntype, subtype, transaction):
    service = svc.IAPService.__new__(svc.IAPService)
    service.supabase = _UntouchableDB()
    outcome = service.apply_notification(
        {"notificationType": ntype, "subtype": subtype, "signedDate": 1_766_300_000_000},
        transaction,
    )
    assert outcome == ("ignored_no_transaction", None)
    assert service.supabase.calls == []


def test_the_webhook_acknowledges_a_test_notification_with_200(monkeypatch):
    """End to end: Apple's "Request a Test Notification" must answer 2xx, or App Store Connect
    reports the endpoint as failing — and nothing may be read or written for it."""
    note = {"notificationType": "TEST", "notificationUUID": "u-1",
            "data": {"bundleId": "com.phan.caydex", "environment": "Production"}}
    service = svc.IAPService.__new__(svc.IAPService)
    service.supabase = _UntouchableDB()
    monkeypatch.setattr(billing, "verify_notification", lambda blob: dict(note))
    monkeypatch.setattr(billing, "extract_transaction_from_notification",
                        app_store.extract_transaction_from_notification)
    monkeypatch.setattr(billing, "get_iap_service", lambda: service)
    monkeypatch.setattr(billing, "_webhook_rate_limited", lambda request: False)

    class _Req:
        async def json(self):
            return {"signedPayload": "eyJhbGciOiJFUzI1NiJ9.e30.x"}

    out = asyncio.run(billing.app_store_notifications(_Req()))
    assert out == {"received": True, "outcome": "ignored_no_transaction"}
    assert service.supabase.calls == []


# ── 3. A token naming a deleted account — end to end with the REAL IAPService ────────────

_DELETED = "dddddddd-0000-4000-8000-0000000000dd"
_LIVE_OTHER = "eeeeeeee-0000-4000-8000-0000000000ee"
_PACK = "com.phan.caydex.credits.plus"
_SIGNED = "eyJhbGciOiJFUzI1NiJ9." + "s" * 48


class _OwnerQuery:
    def __init__(self, db, name):
        self._db, self._name, self._filters = db, name, {}

    def select(self, *_a):
        return self

    def eq(self, col, val):
        self._filters[col] = val
        return self

    def limit(self, *_a):
        return self

    def execute(self):
        if self._name == "credit_packs":
            rows = [{"product_id": _PACK, "credits": 250, "price_cents": 199,
                     "display_name": "Plus"}]
            return SimpleNamespace(data=[r for r in rows
                                         if r["product_id"] == self._filters.get("product_id")])
        self._db.users_reads.append(self._filters.get("id"))
        if self._db.users_fail:
            raise RuntimeError("APIError 520: could not read users")
        return SimpleNamespace(data=[{"id": u} for u in self._db.users
                                     if u == self._filters.get("id")])


class _OwnerDB:
    """The service-role client, reduced to what a REFUSED purchase may touch: the pack
    catalogue and `users` (ids). Anything else — every write, every RPC — is recorded and
    fails the test."""

    def __init__(self, users=(), users_fail=False):
        self.users, self.users_fail = set(users), users_fail
        self.users_reads: list = []
        self.other: list = []

    def table(self, name):
        if name in {"credit_packs", "users"}:
            return _OwnerQuery(self, name)
        self.other.append(("table", name))
        raise AssertionError(f"touched {name!r} for a purchase that must be refused")

    def rpc(self, name, *args, **kwargs):
        self.other.append(("rpc", name))
        raise AssertionError(f"called {name!r} for a purchase that must be refused")


def _payload(product: str, token: str) -> dict:
    return {
        "transactionId": "2000000777777777",
        "originalTransactionId": "2000000777777777",
        "productId": product,
        "bundleId": settings.IAP_BUNDLE_ID,
        "environment": "Production",
        "purchaseDate": 1_766_300_000_000,
        "expiresDate": 4_102_444_800_000,
        "appAccountToken": token,
    }


@pytest.mark.parametrize(
    "product", [settings.IAP_PRODUCT_PRO_MONTHLY, _PACK], ids=["subscription", "credit_pack"])
@pytest.mark.parametrize(
    "owner, users_fail, status, code, action",
    [
        (_DELETED, False, 409, ErrorCode.PURCHASE_OWNER_DELETED, "contact_support"),
        (_LIVE_OTHER, False, 409, ErrorCode.PURCHASE_ACCOUNT_MISMATCH, "sign_in"),
        (_DELETED, True, 503, ErrorCode.SYSTEM_BUSY, "retry_later"),
    ],
    ids=["deleted_owner", "live_other_owner", "users_lookup_failed"],
)
def test_a_purchase_for_another_account_end_to_end(
    monkeypatch, caplog, product, owner, users_fail, status, code, action
):
    db = _OwnerDB(users={_BUYER, _LIVE_OTHER}, users_fail=users_fail)
    service = svc.IAPService.__new__(svc.IAPService)
    service.supabase = db
    monkeypatch.setattr(billing, "verify_signed_transaction",
                        lambda blob: _payload(product, owner.upper()))   # Apple may vary case
    monkeypatch.setattr(billing, "get_iap_service", lambda: service)

    with caplog.at_level("WARNING"):
        resp = asyncio.run(billing.verify_purchase(
            request=VerifyPurchaseRequest(signed_transaction=_SIGNED),
            user={"id": _BUYER, "tier": "free"},
        ))
    body = json.loads(resp.body)

    assert resp.status_code == status, body
    assert body["error_code"] == code.value
    assert body["action"] == action
    assert db.other == [], f"a refused purchase wrote: {db.other}"
    assert db.users_reads == [owner], "exactly one lookup, by the canonical token"
    assert _SIGNED not in caplog.text

    copy = body["user_message"]
    if code is ErrorCode.PURCHASE_OWNER_DELETED:
        assert "deleted" in copy and "sign in" not in copy.lower()
        if product == _PACK:
            assert "credits" in copy and "Subscriptions" not in copy
        else:
            assert "Settings > your name > Subscriptions" in copy
        assert any(r.levelname == "ERROR" and "no longer exists" in r.getMessage()
                   and "2000000777777777" in r.getMessage() for r in caplog.records)
