"""
Billing Endpoints
Frontend: GET /billing/plans  (public tier catalog for the paywall)

The current user's subscription lives under /users/me/subscription (auth-only).
This router only exposes the public, guest-safe tier catalog so the paywall
renders for signed-out users too.
"""

from typing import Dict, FrozenSet, List
import time
import asyncio
import logging

from collections import defaultdict
from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.error_response import ErrorCode, make_error_body, make_error_response
from app.config import settings
from app.dependencies import UserIdRateLimitChecker, get_current_user, get_current_user_id
from app.integrations.app_store import (
    AppStoreNotConfigured,
    AppStoreVerificationFailed,
    extract_transaction_from_notification,
    verify_notification,
    verify_signed_transaction,
)
from app.schemas.subscription import (
    CreditPackResponse, CreditPackCatalogResponse,
    PlanResponse, PlanCatalogResponse,
    VerifyPurchaseRequest, VerifyPurchaseResponse,
)
from app.services.iap_service import (
    IAPError,
    PurchaseAccountMismatch,
    PurchaseBoundToAnotherAccount,
    PurchaseOwnerDeleted,
    PurchaseRevoked,
    SandboxPurchaseLimit,
    UnknownProduct,
    get_iap_service,
    is_credit_pack_product,
)
from app.services.subscription_service import SubscriptionService
from app.core.security import trusted_client_ip
from app.core.client_app_version import (
    capture_client_app_version,
    client_is_at_least,
    client_is_older_than,
)
from app.services.entitlements import PORTFOLIO_DIGEST_MIN_APP_VERSION, THEME_LOCK_MIN_APP_VERSION
from app.services.plan_features import KEY_PORTFOLIO_DIGEST, KEY_THEME_COMPANIES

logger = logging.getLogger(__name__)

router = APIRouter()


def _withhold_features(plans: List[dict], keys: FrozenSet[str]) -> List[dict]:
    """A per-request COPY of `plans` without the feature rows named in `keys`.

    `plans` is the service's memoised catalogue, shared by every caller, so neither it nor
    any dict inside it may be edited here: one old app's request would otherwise strip a
    row from every later caller's paywall for the memo's lifetime."""
    return [
        {**p, "features": [f for f in (p.get("features") or []) if f.get("key") not in keys]}
        for p in plans
    ]


def _withheld_feature_keys() -> FrozenSet[str]:
    """The paywall rows this request's app version must not be shown (read from the
    `X-App-Version` that `capture_client_app_version` recorded)."""
    withheld = set()
    if client_is_older_than(THEME_LOCK_MIN_APP_VERSION):
        # Build 1.0 still gets the FULL theme list (`home.get_theme_detail`), so its paywall
        # must not advertise the 5-company limit or sell "every company" as a paid benefit.
        withheld.add(KEY_THEME_COMPANIES)
    if not client_is_at_least(PORTFOLIO_DIGEST_MIN_APP_VERSION):
        # The weekly digest's row (emitted only while PORTFOLIO_DIGEST_ENABLED is on) goes
        # only to an app that can draw the digest card: 1.05 and later. FAIL CLOSED — no
        # header, an unparseable or an over-long one gets no row, unlike the theme gate.
        withheld.add(KEY_PORTFOLIO_DIGEST)
    return frozenset(withheld)


@router.get("/plans", response_model=PlanCatalogResponse)
async def get_plans(
    # Records X-App-Version: an app too old for a feature is not sent its paywall row
    # (`_withheld_feature_keys`). Not an auth dependency — this route stays one of the ten
    # `.public` ones.
    _app_version: None = Depends(capture_client_app_version),
):
    """Public tier catalog (Free / Pro / Max) with live pricing + per-action
    credit costs. No auth — the paywall must render for guests."""
    # OFF THE LOOP. This is one of the ten `.public` routes — no credential, no rate
    # limiter — and the catalogue read is a synchronous Supabase round trip. On the single
    # Railway worker each request suspended the whole process for 92-281 ms, so plain
    # anonymous GETs were an event-loop denial primitive. The service memoises a
    # SUCCESSFUL read for two minutes, so the thread hop is also rare.
    plans = await asyncio.to_thread(SubscriptionService().get_plan_catalog)
    withheld = _withheld_feature_keys()
    if withheld:
        plans = _withhold_features(plans, withheld)
    return PlanCatalogResponse(
        plans=[PlanResponse(**p) for p in plans],
        report_cost=settings.REPORT_CREDIT_COST,
        chat_cost=settings.CHAT_CREDIT_COST,
    )


@router.get("/credit-packs", response_model=CreditPackCatalogResponse)
async def get_credit_packs():
    """Public consumable credit-pack catalog. No auth — same reasoning as `/plans`: the
    Buy Credits screen must render before we know who is looking, and nothing here is
    sensitive (it is the same pricing Apple shows on the storefront).

    Only the CATALOG is public. Buying is `POST /verify`, which is sign-in-required —
    consumables are not restorable by Apple, so credits have to attach to a real account
    or a reinstall loses money the user actually spent."""
    packs = await asyncio.to_thread(SubscriptionService().get_credit_pack_catalog)
    return CreditPackCatalogResponse(
        packs=[CreditPackResponse(**p) for p in packs],
        report_cost=settings.REPORT_CREDIT_COST,
        chat_cost=settings.CHAT_CREDIT_COST,
    )


#: Per-ACCOUNT ceiling on `POST /verify` (2026-12-21, iap-verify finding 2). Every call runs
#: Apple's chain check — on a cold chain cache, two blocking OCSP requests of up to 30 s each —
#: and then several Supabase reads and writes, all on the shared worker-thread pool. Replaying
#: one valid JWS (each answer a 200 `was_replay`) in a loop could starve every other request in
#: the process; nothing limited it. 30 a minute is far above any real client: the launch-time
#: redelivery, `drainUnfinishedTransactions` and a restore submit one call per unfinished
#: transaction. Module constants on purpose, not a Settings knob.
_VERIFY_RATE_BUCKET = "billing_verify"
_VERIFY_MAX_PER_WINDOW = 30
_VERIFY_WINDOW_SECONDS = 60

# The 503 / 429 copy: the transaction is still unfinished on the device, so StoreKit hands it
# back on the next launch and it is applied then. Never "contact support" for a retryable state.
_VERIFY_RETRY_USER_MESSAGE = (
    "We couldn't confirm your purchase just now. It's safe — reopen the app shortly and it "
    "will be applied."
)

# Credit-pack wording for two terminal codes whose defaults (error_response.py) are written with
# a subscription in mind (PURCHASE_OWNER_DELETED's is product-neutral but still points at the
# Subscriptions screen). iOS shows `user_message` verbatim for both.
_PACK_ALREADY_LINKED_COPY = (
    "These credits were already added to a different Caydex account. Sign in with that "
    "account, or contact support if you think this is wrong."
)
_PACK_OWNER_DELETED_COPY = (
    "This purchase belongs to a Caydex account that was deleted, so its credits can't be "
    "added to this account. For a refund, ask Apple or contact support."
)


class _PurchaseVerifyRateLimitChecker(UserIdRateLimitChecker):
    """`UserIdRateLimitChecker` keyed on the TOKEN's user id, answering in the contract shape.

    Token-keyed so it runs before `get_current_user`'s `users` read (a decorator dependency
    resolves first) and so it never adds one; never IP-keyed. The only change from the shared
    class is the 429 BODY: theirs is FastAPI's `{"detail": "..."}`, this is the
    `APIErrorResponse` every other answer of this route uses (CLAUDE.md invariant 3). The
    `Retry-After` header is kept. iOS reads a 429 by status alone (`APIError.rateLimited`)
    and keeps the transaction UNFINISHED, so a throttled purchase is redelivered, never lost.
    """

    async def __call__(  # type: ignore[override]
        self,
        user_id: str = Depends(get_current_user_id),
    ) -> None:
        try:
            await super().__call__(user_id=user_id)
        except HTTPException as e:
            if e.status_code != 429:
                raise
            logger.warning(
                "IAP verify rate-limited for user=%s (more than %d calls in %d s) — answering "
                "429; the transaction stays unfinished on the device",
                user_id, self.max_requests, self.window_seconds,
            )
            raise HTTPException(
                status_code=429,
                detail=make_error_body(
                    ErrorCode.SYSTEM_BUSY,
                    message="Too many purchase verification requests",
                    user_message=_VERIFY_RETRY_USER_MESSAGE,
                ),
                headers=e.headers,
            ) from e


PurchaseVerifyRateLimit = Depends(
    _PurchaseVerifyRateLimitChecker(
        _VERIFY_RATE_BUCKET, _VERIFY_MAX_PER_WINDOW, _VERIFY_WINDOW_SECONDS
    )
)


@router.post(
    "/verify",
    response_model=VerifyPurchaseResponse,
    dependencies=[PurchaseVerifyRateLimit],
)
async def verify_purchase(
    request: VerifyPurchaseRequest,
    user: dict = Depends(get_current_user),
):
    """Verify an Apple-signed StoreKit 2 transaction and apply the entitlement.

    This is the trust boundary for paid access. The client sends the JWS Apple gave it; we
    verify Apple's signature and certificate chain, and only then grant a tier. Nothing the
    client asserts about what it bought is used — the tier comes from the *verified*
    payload's `productId`.

    Idempotent by design. StoreKit replays `Transaction.updates` on every launch, restore
    re-submits, and the webhook can arrive for the same purchase, so this is called far more
    often than a purchase happens. Entitlement is keyed on `originalTransactionId`, and
    credits are granted once per Apple paid period for a subscription (migration 196:
    `subscription_credit_periods`, keyed (original transaction, period end)) and once per
    (environment, transaction id) for a credit pack, never per delivery, so a replay cannot
    mint credits.

    Guests are rejected: entitlement has to attach to a real account, and the shared guest
    id would grant a tier to every signed-out install at once. That rejection is enforced
    entirely by the `get_current_user` dependency — see below.
    """
    # No guest check here, and that is deliberate rather than an omission.
    #
    # `get_current_user` is the STRICT dependency: a missing credential raises AUTH_REQUIRED,
    # an unverifiable one is rejected rather than downgraded to guest (`.claude/rules/auth.md`
    # §4), and a token whose `sub` has no `public.users` row raises AUTH_ACCOUNT_NOT_FOUND. It
    # can only ever return a real account row, and it never stamps `is_guest`.
    #
    # This used to test `user["id"] == GUEST_USER_ID`, which was unconditionally dead — nothing
    # in the backend mints a token for the sentinel. Keeping it invited the opposite mistake:
    # per-install guest ids never equal the sentinel either (migrations 108/110/111), so that
    # comparison is the known-wrong guest test, and leaving one in the money path as a model to
    # copy is worse than having none.
    user_id = user["id"]

    # 1. Verify with Apple's chain. Never trust the client's own description of the purchase.
    try:
        # OFF the event loop. The App Store Server Library builds an X.509 chain and, in
        # Sandbox/Production, makes a blocking OCSP request — on the single uvicorn worker
        # that stalls every other in-flight request for the duration.
        payload = await asyncio.to_thread(
            verify_signed_transaction, request.signed_transaction
        )
    except AppStoreNotConfigured as e:
        # OUR misconfiguration, not a bad receipt — or (its `AppStoreVerificationUnavailable`
        # subclass) Apple's OCSP responder unreachable. 503 so the client retries rather than
        # telling the user their legitimate purchase was invalid. MUST stay ahead of the
        # `AppStoreVerificationFailed` arm below; the two classes are siblings.
        logger.error("IAP verification unavailable for user=%s: %s", user_id, e)
        return make_error_response(
            ErrorCode.SYSTEM_BUSY,
            status_code=503,
            message="Purchase verification is temporarily unavailable",
            user_message=_VERIFY_RETRY_USER_MESSAGE,
        )
    except AppStoreVerificationFailed as e:
        # Hostile or corrupt input. The reason is logged, never returned — an error that
        # explains why it rejected you is an oracle for forging one that passes.
        logger.warning("IAP verification rejected for user=%s: %s", user_id, e)
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            status_code=400,
            message="Transaction could not be verified",
            user_message=(
                "We couldn't verify that purchase with Apple. If you were charged, "
                "contact support and we'll sort it out."
            ),
        )

    # 2. Apply it. `apply_verified_transaction` routes on the VERIFIED payload's productId:
    # a subscription reconciles the tier, a consumable credit pack grants credits exactly
    # once against `credit_purchases (environment, transaction_id)`. Both return the same
    # summary shape, and every error arm below serves both.
    try:
        result = await asyncio.to_thread(
            get_iap_service().apply_verified_transaction, user_id, payload,
        )
    except PurchaseRevoked as e:
        # Apple refunded or cancelled this purchase. TERMINAL and finishable — distinct from
        # the UnknownProduct arm below, which stays unfinished on purpose so a missing
        # `credit_packs` row can self-heal on the next redelivery.
        logger.warning("IAP purchase already revoked for user=%s: %s", user_id, e)
        return make_error_response(
            ErrorCode.PURCHASE_REVOKED,
            message=str(e),
            details={"transaction": "revoked"},
        )
    except SandboxPurchaseLimit as e:
        # A SANDBOX credit pack (TestFlight / App Review, never charged) on this Production
        # server, of a pack this account was already granted in Sandbox this ET month
        # (migration 224). Nothing recorded. TERMINAL and finishable — MUST precede the generic
        # `IAPError` arm below, whose retryable 503 would leave the transaction redelivering
        # until next month, when it would be granted after all.
        logger.warning(
            "IAP: Sandbox credit pack over its monthly cap for user=%s txn=%s product=%s "
            "(resets_at=%s): %s",
            user_id, payload.get("transactionId"), e.product_id, e.resets_at, e,
        )
        # Flat string values only: iOS decodes `details` as [String: AnyCodable].
        details = {"transaction": "sandbox_limit", "product_id": str(e.product_id or "")}
        if isinstance(e.resets_at, str) and e.resets_at:
            details["resets_at"] = e.resets_at
        return make_error_response(
            ErrorCode.SANDBOX_PURCHASE_LIMIT,
            message="Sandbox credit pack already granted to this account this month",
            details=details,
        )

    except UnknownProduct as e:
        # Verified but unmapped: a REAL purchase we can't price. The user paid, so this is
        # ours to fix — loud log, honest message, no silent free tier.
        logger.error("IAP verified but unmapped product for user=%s: %s", user_id, e)
        return make_error_response(
            ErrorCode.INVALID_INPUT,
            status_code=400,
            message=f"Unmapped product: {payload.get('productId')}",
            user_message=(
                "That purchase went through but we couldn't match it to a plan. "
                "Contact support and we'll apply it."
            ),
        )
    except PurchaseOwnerDeleted as e:
        # MUST precede the `PurchaseAccountMismatch` arm below (its parent) and therefore the
        # `PurchaseBoundToAnotherAccount` one. The token names an account that was DELETED:
        # refused for the same reason as a live other account — deletion purged every dedup
        # row, so the token is the only replay barrier — and nothing was recorded. But "sign in
        # with that account" is impossible advice here, so it has its own terminal code.
        product_id = payload.get("productId")
        logger.warning(
            "IAP: user=%s submitted txn=%s product=%s whose appAccountToken names a deleted "
            "account: %s", user_id, payload.get("transactionId"), product_id, e,
        )
        return make_error_response(
            ErrorCode.PURCHASE_OWNER_DELETED,
            message="Transaction belongs to a deleted account",
            # A credit pack has no renewal to cancel: the default copy is product-neutral but
            # still points at Settings > your name > Subscriptions, so a pack gets its own line
            # that names the credits.
            user_message=_PACK_OWNER_DELETED_COPY if is_credit_pack_product(product_id) else None,
        )
    except PurchaseAccountMismatch as e:
        # MUST precede the `PurchaseBoundToAnotherAccount` arm below — it is a subclass, and
        # the money consequence is opposite. Nothing was recorded and nobody was credited, so
        # the client must keep the transaction UNFINISHED: when the buying account signs in,
        # StoreKit redelivers it and the same call grants it. Finishing it here (which
        # PURCHASE_ALREADY_LINKED tells the client to do) would delete a purchase the user paid
        # for, with no redelivery left to repair it.
        logger.warning(
            "IAP: user=%s submitted a transaction whose appAccountToken names another "
            "account: %s", user_id, e,
        )
        return make_error_response(
            ErrorCode.PURCHASE_ACCOUNT_MISMATCH,
            message="Transaction belongs to a different account",
        )
    except PurchaseBoundToAnotherAccount as e:
        # TERMINAL — must precede the generic `IAPError` arm below.
        #
        # Ownership of a transaction never moves, so this condition can never clear. Answering
        # 503 "reopen the app shortly and it will be applied" told StoreKit to retry: the
        # client never calls `Transaction.finish()`, `Transaction.updates` re-delivers on every
        # launch, and the user waits forever for something that cannot happen. 409 is the
        # honest answer and lets the client finish the transaction.
        logger.warning(
            "IAP: user=%s submitted a transaction owned by another account: %s", user_id, e
        )
        return make_error_response(
            ErrorCode.PURCHASE_ALREADY_LINKED,
            message="Transaction is bound to a different account",
            # iOS shows this copy verbatim, and the code's default speaks of a "subscription":
            # wrong for a credit pack recorded against another account (no token, first
            # verified there).
            user_message=(
                _PACK_ALREADY_LINKED_COPY
                if is_credit_pack_product(payload.get("productId")) else None
            ),
        )
    except IAPError as e:
        logger.error(
            "IAP entitlement failed for user=%s txn=%s original=%s product=%s env=%s: %s",
            user_id, payload.get("transactionId"), payload.get("originalTransactionId"),
            payload.get("productId"), payload.get("environment"), e,
        )
        return make_error_response(
            ErrorCode.SYSTEM_BUSY,
            status_code=503,
            message="Could not apply the entitlement",
            user_message=(
                "Your purchase was verified but we couldn't apply it yet. Reopen the app "
                "shortly and it will be applied."
            ),
        )

    return VerifyPurchaseResponse(
        tier=result["winning_tier"],
        status=result["status"],
        current_period_end=result["current_period_end"],
        was_replay=result["was_replay"],
        # Defaulted `.get`s so the subscription path — which does not set them — keeps its
        # exact previous response, and so this line cannot break if a future branch omits one.
        kind=result.get("kind", "subscription"),
        credits_granted=result.get("credits_granted", 0),
        credits_spendable=result.get("credits_spendable"),
    )


#: Per-IP ceiling for the ONE unauthenticated route in the app. Apple's real traffic is a
#: handful of notifications a minute even for a busy product, and it retries a non-2xx over
#: DAYS rather than seconds, so a low ceiling cannot lose a genuine notification: a 429 is
#: simply retried later. Without it, anyone who knows the path can make the backend do
#: unbounded JWS certificate-chain verification — the most CPU-expensive work in the
#: process — on the single uvicorn worker, with no credential at all.
_WEBHOOK_MAX_PER_MINUTE = 120

#: Ceiling on the whole route, across every key — a bound on WORK, not on a caller.
#:
#: ⚠️ It must never be able to reject Apple. A keyless ceiling shares one bucket between
#: Apple and everyone else, so five noisy sources at the per-IP limit would saturate it and
#: every genuine notification would then 429. Apple retries a non-2xx five times over about
#: 6.5 days in production (+1, +12, +24, +48, +72 h after each attempt; Sandbox makes one
#: attempt) and nothing here monitors that budget; `expire_stale_subscriptions` self-heals a
#: lost EXPIRED, but NOTHING recovers a lost REFUND, and a lost REFUND means purchased
#: credits are never clawed back. So the global ceiling applies only to callers who are
#: themselves noisy (`_WEBHOOK_QUIET_CALLER_PER_MINUTE`); a caller sending a handful a
#: minute — which is Apple, even for a busy product — is never turned away by it.
#:
#: ⚠️ The per-IP key comes from `trusted_client_ip`, NOT `request.client.host`. A comment
#: here briefly claimed Railway overwrites `X-Forwarded-For` so `.client.host` was safe;
#: that is wrong and this repo already measured it. uvicorn runs with
#: `--forwarded-allow-ips='*'`, which puts `ProxyHeadersMiddleware` in `always_trust` mode,
#: and in that mode it rewrites `scope["client"]` to the LEFTMOST XFF entry — the part the
#: caller sent. `core/security.trusted_client_ip` takes the RIGHTMOST entry, the one our own
#: edge appended, and its docstring records the incident: every per-IP auth limiter keyed on
#: `.client.host` and none of them ever fired. This was the last per-IP control in the app
#: still on the forgeable value (auth.py uses the helper at ten sites, chat.py at its IP
#: budget). The helper falls back to `.client.host` when there is no XFF, so this is correct
#: under either belief about the edge.
_WEBHOOK_MAX_PER_MINUTE_GLOBAL = 600

#: A caller at or below this rate is exempt from the global ceiling. Apple's real traffic is
#: single-digit notifications a minute.
_WEBHOOK_QUIET_CALLER_PER_MINUTE = 10

#: The HARD backstop, above which nobody is exempt.
#:
#: The quiet-caller exemption alone would be evaded by a DISTRIBUTED flood — a thousand
#: sources at nine a minute each are all "quiet" and would together be unbounded. This
#: ceiling closes that at a level no plausible Apple burst can reach: 25x Apple's per-minute
#: traffic even on a busy day, and far past what one uvicorn worker can JWS-verify anyway.
#: Reaching it means a genuine large-scale attack, where shedding load is the right answer
#: and Apple's multi-day retry is the safety net.
_WEBHOOK_HARD_GLOBAL_PER_MINUTE = 3000

#: How many distinct keys the per-IP map may hold before it is pruned.
_WEBHOOK_MAX_KEYS = 10_000
_WEBHOOK_PRUNE_BATCH = 5_000

_webhook_hits: Dict[str, list] = defaultdict(list)
_webhook_global: list = []


def _webhook_rate_limited(request: Request) -> bool:
    """True when this caller — or the route as a whole — has exceeded its ceiling.

    Keyed on `trusted_client_ip` for the per-caller ceiling — the rightmost
    `X-Forwarded-For` entry, which only our own edge can write — and on nothing at all for
    the global one. The global ceiling is a bound on total WORK, and it deliberately exempts
    quiet callers so it can never be the thing that rejects Apple.
    """
    now = time.monotonic()
    cutoff = now - 60.0
    # Wrapped, because this guard must never be the thing that 500s the webhook: a limiter
    # that can raise turns a flood into an outage, and Apple retries a 500 for days.
    # `trusted_client_ip` itself falls back to `.client.host` and then to a constant.
    try:
        ip = trusted_client_ip(request) or "unknown"
    except Exception:                                    # pragma: no cover - belt and braces
        client = getattr(request, "client", None)
        ip = (getattr(client, "host", None) if client else None) or "unknown"

    # PRUNE BEFORE TOUCHING THIS CALLER'S BUCKET.
    #
    # Doing it after was a self-disabling limiter: `_webhook_hits[ip]` mints an EMPTY list
    # for a first-time caller, the prune selected keys "whose list is empty", so it popped
    # the key it had just created — and `hits.append(now)` then appended to a list no
    # longer in the dict. Past 10,000 keys every bucket was orphaned on arrival, `len(hits)`
    # was permanently 0, and the ceiling never bit again for anyone, for the life of the
    # process. Measured: 10,050 keys, then 2,000 requests from ONE ip → 0 blocked.
    if len(_webhook_hits) > _WEBHOOK_MAX_KEYS:
        stale = [
            k for k, v in _webhook_hits.items()
            if k != ip and (not v or v[-1] <= cutoff)
        ][:_WEBHOOK_PRUNE_BATCH]
        for key in stale:
            _webhook_hits.pop(key, None)
        if len(_webhook_hits) > _WEBHOOK_MAX_KEYS:
            # Every remaining bucket is live (a genuinely distributed flood). Evict the
            # oldest outright rather than let the map grow without bound — the global
            # ceiling below is what protects the CPU in that case, not this map.
            oldest = sorted(
                (k for k in _webhook_hits if k != ip),
                key=lambda k: (_webhook_hits[k][-1] if _webhook_hits[k] else float("-inf")),
            )[:_WEBHOOK_PRUNE_BATCH]
            for key in oldest:
                _webhook_hits.pop(key, None)

    _webhook_global[:] = [t for t in _webhook_global if t > cutoff]

    # The hard backstop reads nothing from `hits`, so it goes ABOVE the bucket mint:
    # `_webhook_hits[ip]` is a defaultdict, and indexing it for a request we are about to
    # reject anyway grew the resident keyspace under a rotated-header flood (measured
    # 600 -> 10,000 keys) for no benefit.
    if len(_webhook_global) >= _WEBHOOK_HARD_GLOBAL_PER_MINUTE:
        return True

    hits = _webhook_hits[ip]
    hits[:] = [t for t in hits if t > cutoff]

    # Per-caller ceiling first — this is the real control, and it is the only one that can
    # reject a caller who is on their own.
    if len(hits) >= _WEBHOOK_MAX_PER_MINUTE:
        return True

    # Global ceiling second, and ONLY against a caller who is themselves noisy. A keyless
    # ceiling would otherwise let a handful of flooding sources starve Apple out of its own
    # webhook — and a dropped REFUND is money that is never clawed back.
    if (
        len(_webhook_global) >= _WEBHOOK_MAX_PER_MINUTE_GLOBAL
        and len(hits) >= _WEBHOOK_QUIET_CALLER_PER_MINUTE
    ):
        return True

    hits.append(now)
    _webhook_global.append(now)
    return False


@router.post("/app-store-notifications")
async def app_store_notifications(
    request: Request,
):
    """App Store Server Notifications V2 webhook.

    Without this, a cancellation, refund, or failed renewal never reaches us and a lapsed
    subscriber keeps their tier indefinitely — the client only ever tells us about
    *purchases*.

    Unauthenticated by necessity (Apple calls it), but not untrusted: the payload is a JWS
    verified against Apple's certificate chain exactly like a client transaction, and the
    inner transaction is verified separately rather than trusted via the envelope.

    Answers 200 once the signature checks out, EXCEPT on a transient failure of ours
    (`IAPError` → 503 so Apple redelivers). Apple retries non-2xx for days, so returning an
    error for something we've decided to ignore (an unmapped product, a transaction we have no
    user for) would just generate retries forever. "No user" must mean the lookup SUCCEEDED
    and found nothing: a failed lookup raises `IAPError`, because answering 200 there drops a
    REFUND permanently. What happened is recorded in `outcome` and the logs.
    """
    # The only route in the app with NO credential, and the work behind it — Apple's JWS
    # certificate-chain verification — is the most CPU-expensive in the process. Rate-limit
    # BEFORE parsing the body, so a flood costs a dict lookup rather than a JSON parse.
    if _webhook_rate_limited(request):
        logger.warning(
            "IAP webhook rate-limited: >%d/min from %s",
            _WEBHOOK_MAX_PER_MINUTE,
            # The address the limiter itself keys on. `request.client.host` is the leftmost
            # X-Forwarded-For entry under `--forwarded-allow-ips='*'`, which the caller chooses.
            trusted_client_ip(request),
        )
        raise HTTPException(status_code=429, detail="Too many requests")

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Malformed body")

    # Shape checks BEFORE any verification. A JSON list, string, number or bool used to reach
    # `(body or {}).get(...)` and a non-string `signedPayload` reached `.strip()` in the worker
    # thread: both raised AttributeError → an unhandled 500 with an ERROR log and a Sentry event
    # per anonymous request. JSON `null` still reads as an empty object ("Missing
    # signedPayload"), and a blank string still goes to the integration's own guard.
    if body is None:
        body = {}
    if not isinstance(body, dict):
        logger.warning("IAP webhook refused a non-object body (%s)", type(body).__name__)
        raise HTTPException(status_code=400, detail="Malformed body")

    signed_payload = body.get("signedPayload")
    if not signed_payload:
        raise HTTPException(status_code=400, detail="Missing signedPayload")
    if not isinstance(signed_payload, str):
        logger.warning(
            "IAP webhook refused a non-string signedPayload (%s)", type(signed_payload).__name__
        )
        raise HTTPException(status_code=400, detail="Malformed body")

    try:
        notification = await asyncio.to_thread(verify_notification, signed_payload)
    except AppStoreNotConfigured as e:
        # 503 is right here: Apple SHOULD retry, because the fault is ours and transient. Also
        # catches `AppStoreVerificationUnavailable` (Apple's OCSP responder unreachable).
        logger.error("IAP webhook verification unavailable: %s", e)
        raise HTTPException(status_code=503, detail="Verification unavailable")
    except AppStoreVerificationFailed as e:
        # 400, not 503 — a payload that fails Apple's own signature check will never verify,
        # so inviting retries is pointless.
        logger.warning("IAP webhook rejected an unverifiable payload: %s", e)
        raise HTTPException(status_code=400, detail="Invalid signature")

    try:
        transaction = await asyncio.to_thread(
            extract_transaction_from_notification, notification
        )
    except AppStoreNotConfigured as e:
        # The inner transaction is verified on its own, so an OCSP outage can strike HERE
        # after the envelope passed (a cold chain cache for its certificates). Without this arm
        # `AppStoreVerificationUnavailable` would escape as an unhandled 500 (and before it
        # existed the outage was a 400, which tells Apple to stop); 503 asks Apple to
        # redeliver, so a REFUND is not lost.
        logger.error(
            "IAP webhook %s uuid=%s: inner transaction verification unavailable: %s",
            notification.get("notificationType"), notification.get("notificationUUID"), e,
        )
        raise HTTPException(status_code=503, detail="Verification unavailable")
    except AppStoreVerificationFailed as e:
        logger.warning("IAP webhook: inner transaction failed verification: %s", e)
        raise HTTPException(status_code=400, detail="Invalid signature")

    try:
        outcome, _user_id = await asyncio.to_thread(
            get_iap_service().apply_notification, notification, transaction,
        )
    except IAPError:
        # Transient (DB) failure — let Apple retry.
        raise HTTPException(status_code=503, detail="Could not apply notification")

    return {"received": True, "outcome": outcome}
