"""
Structured error responses for the report pipeline.

The iOS `APIErrorResponse` schema (Core/Services/APIClient.swift) already
decodes:
    {error_code, message, user_message, action?, details?}
…on 403/422 paths. Phase 3 extends that contract to 502/503 errors from
the report-generation path so iOS can show a debuggable, actionable
message instead of "Server error (502)".

Public API:
  - `ErrorCode` — enum of every machine-readable code we emit
  - `make_error_response(...)` — build a `JSONResponse` with the
    structured body
  - `classify_exception(exc)` — inspect an exception and return
    `(ErrorCode, http_status)` based on its class + message regex
  - `error_response_from_exception(exc, ...)` — one-line wrapper that
    classifies + builds the response with `details.underlying` carrying
    the truncated underlying error text for production debugging

The classifier looks at exception class names and message keywords —
it does NOT import google.api_core or httpx at module load, so the
helper stays cheap to import and resilient to dependency changes.
"""

from __future__ import annotations

import re

from app.log_redaction import redact_secrets

import logging
from datetime import date
from enum import Enum
from typing import Any, Dict, Optional, Tuple

from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)


# ── Error code registry ───────────────────────────────────────────────


class ErrorCode(str, Enum):
    """Every code iOS may receive. Add new codes here so the iOS
    `userFriendlyError` switch covers them centrally."""

    # ── Input / lookup ────────────────────────────────────────────────
    TICKER_NOT_FOUND = "TICKER_NOT_FOUND"
    INVALID_PERSONA = "INVALID_PERSONA"
    INVALID_INPUT = "INVALID_INPUT"
    # The caller's app version is below `MIN_SUPPORTED_APP_VERSION` (app.core.app_version_gate).
    # Never retryable: only installing the update clears it.
    APP_UPDATE_REQUIRED = "APP_UPDATE_REQUIRED"
    # An Emerging Frontiers theme slug that isn't an active `trending_themes` row
    # (e.g. a card deleted between a dashboard load and the tap).
    THEME_NOT_FOUND = "THEME_NOT_FOUND"
    # A Trillion-Dollar Club Bets slug that is not a published club member right now: the
    # company left the club, was unpublished, or the section is off / hidden for stale
    # membership (GET /home/trillion-club/{slug}).
    TRILLION_CLUB_COMPANY_NOT_FOUND = "TRILLION_CLUB_COMPANY_NOT_FOUND"
    # The ticker is a CONFIRMED delisting (`listing_status_service`: FMP's inactive flag, no
    # trade in the latest session, FMP's delisted-companies row dated on or before today ET,
    # no traded day after it), so a NEW AI report or a NEW price alert is refused — BEFORE any
    # charge on both report doors (owner, 2026-11-13: "approve phase 2 too"). Reports already
    # generated stay free to open; an unknown answer never refuses (fail open). Built with
    # `ticker_delisted_error`, whose per-request `user_message` names the ticker, the exchange
    # and the date. Distinct from TICKER_NOT_FOUND: the symbol exists and its history is real,
    # so "check the spelling" would be false.
    TICKER_DELISTED = "TICKER_DELISTED"

    # ── Upstream services ────────────────────────────────────────────
    FMP_RATE_LIMITED = "FMP_RATE_LIMITED"
    FMP_UNAVAILABLE = "FMP_UNAVAILABLE"
    # A dataset outside the signed FMP Order Form (402 Restricted Endpoint). PERMANENT
    # and contractual — retrying can never fix it, which is why it is not FMP_UNAVAILABLE.
    # In normal operation a user should never see this: the architecture HIDES unlicensed
    # features rather than calling them. Its job is to make an accidental blocked call
    # legible in logs/Sentry instead of arriving mislabelled as an internal 500.
    FMP_NOT_ENTITLED = "FMP_NOT_ENTITLED"
    GEMINI_QUOTA_EXCEEDED = "GEMINI_QUOTA_EXCEEDED"
    GEMINI_UNAVAILABLE = "GEMINI_UNAVAILABLE"
    # CoinGecko is the crypto price/history source (FMP's crypto package is not on the
    # Order Form). Provider-named like the FMP_*/GEMINI_* families, because the client
    # action differs per provider: a CoinGecko outage leaves EQUITY surfaces working.
    COINGECKO_RATE_LIMITED = "COINGECKO_RATE_LIMITED"
    COINGECKO_UNAVAILABLE = "COINGECKO_UNAVAILABLE"

    # ── Data / pipeline ──────────────────────────────────────────────
    DATA_INCOMPLETE = "DATA_INCOMPLETE"
    REPORT_GENERATION_FAILED = "REPORT_GENERATION_FAILED"
    # The user's watchlist row set could not be READ (Supabase/PostgREST blip).
    # Load-bearing: this MUST be distinguishable from "the watchlist is empty".
    # The Assets tab purges portfolio tickers that are absent from the feed, so a
    # read failure laundered into an empty 200 makes the client delete every
    # ticker (and its hand-entered shares) from every portfolio, permanently.
    WATCHLIST_UNAVAILABLE = "WATCHLIST_UNAVAILABLE"
    # The user's synced preference blob could not be READ. Same shape of hazard as
    # WATCHLIST_UNAVAILABLE, and for the same reason it must not be an empty 200:
    # iOS gates its FULL-REPLACE push on "the server state is known", so a read
    # failure served as `{}` opens that gate on a session whose blob was never seen,
    # and the next push overwrites ~20 synced keys with whatever this device holds.
    # On a fresh install that is close to nothing — and it propagates everywhere.
    SETTINGS_UNAVAILABLE = "SETTINGS_UNAVAILABLE"

    # --- Terms of Use acceptance record (POST /users/me/terms-acceptance, migration 218) ----
    # UNKNOWN: the app sent a Terms version this server never published — a stale or hand-built
    # request. Recording it would be false evidence, so it is refused (422, nothing retried).
    # UNAVAILABLE: the write failed (table missing before 218 is applied, or Supabase down) —
    # retryable; the app keeps the acceptance queued and sign-in is never affected.
    TERMS_VERSION_UNKNOWN = "TERMS_VERSION_UNKNOWN"
    TERMS_ACCEPTANCE_UNAVAILABLE = "TERMS_ACCEPTANCE_UNAVAILABLE"

    # --- Weekly portfolio summary schedule record (PUT /portfolios/digest/schedule, migration 220) ---
    # The account's ON/OFF record for the Saturday summary could not be WRITTEN (the table missing
    # before 220 is applied, or Supabase down). Retryable, 503. Its own code, not
    # SETTINGS_UNAVAILABLE: that one's copy says your settings could not be LOADED, and the app
    # shows this one after "Couldn't turn off the weekly summary." The app keeps a failed OFF and
    # resends it on every session heal (foreground, network restore), and re-sends ON on the next
    # heal — so the copy may promise an automatic retry.
    PORTFOLIO_DIGEST_SCHEDULE_UNAVAILABLE = "PORTFOLIO_DIGEST_SCHEDULE_UNAVAILABLE"

    # --- Profile picture upload -------------------------------------------------------
    # Split into three because each maps to a DIFFERENT thing the user can do, and
    # collapsing them would put "try again" in front of a problem retrying cannot fix.
    #   TOO_LARGE / INVALID_IMAGE -> pick a different photo (fix_input)
    #   UPLOAD_FAILED             -> ours, transient, retry (retry_later)
    # The client re-encodes to a 512x512 JPEG before sending, so in practice the first
    # two mean a decode failure or a hand-rolled request, not an ordinary photo.
    # The password the user just typed was REJECTED by the identity provider as unsafe —
    # either too weak for the project's rules, or found in a known breach corpus once leaked-
    # password protection is enabled. GoTrue returns ONE code (`weak_password`) for both, so
    # this code deliberately does not claim to know which: a name asserting "compromised"
    # would be a lie half the time, and the user's action is identical either way.
    #
    # Distinct from AUTH_CREDENTIALS_INVALID, which means "the password you typed does not
    # match". Collapsing them would tell a user setting a NEW password that their EXISTING
    # one was wrong.
    AUTH_PASSWORD_REJECTED = "AUTH_PASSWORD_REJECTED"

    # The two below are about whether a password EXISTS, not whether the one supplied matches.
    # That distinction is the whole reason they are separate from AUTH_CREDENTIALS_INVALID.
    #
    # An Apple/Google account is provisioned by `sign_in_with_id_token` and never has a
    # password written for it, so `auth.users.encrypted_password` is NULL. `/auth/change-password`
    # proves the current password by attempting a real sign-in, which GoTrue rejects as
    # `invalid_credentials` — so those users were told "Your current password is incorrect" about
    # a password that has never existed, and burned one of five per-user attempts per 15 minutes
    # doing it. Reported from TestFlight; the copy was the only thing telling them anything, and
    # it was false.
    #
    # Neither may join `triggersTokenRefresh` and neither may clear a stored credential: the
    # caller is signed in and their session is fine. `fix_input`, not `sign_in` (a circle) and
    # not `retry_later` (the same request fails forever until the account state changes).
    AUTH_PASSWORD_NOT_SET = "AUTH_PASSWORD_NOT_SET"
    # The mirror image, on `/auth/set-password`: the account already has one, so the caller
    # must use change-password (which can prove the current password) instead.
    AUTH_PASSWORD_ALREADY_SET = "AUTH_PASSWORD_ALREADY_SET"

    AVATAR_TOO_LARGE = "AVATAR_TOO_LARGE"
    AVATAR_INVALID_IMAGE = "AVATAR_INVALID_IMAGE"
    AVATAR_UPLOAD_FAILED = "AVATAR_UPLOAD_FAILED"

    # The notification inbox could not be READ. Same reasoning as the two above:
    # an EMPTY inbox and a BROKEN inbox look identical to a user, and "No
    # notifications yet" rendered over a database error is the kind of failure
    # nobody reports because it looks exactly like the intended empty state.
    NOTIFICATIONS_UNAVAILABLE = "NOTIFICATIONS_UNAVAILABLE"

    # Account deletion got PART WAY and stopped. The auth row is deliberately kept so a
    # retry can still reach the rest, which means the account STILL EXISTS — and that is
    # the one thing the user has to be told. Both 500 paths in `delete_account` used to
    # raise a bare-string `HTTPException`, so the carefully-worded detail never reached
    # iOS at all: `validateResponse`'s 5xx arm has no `{"detail": ...}` fallback (only the
    # 4xx arm does), so it threw a generic `.serverError`, which `AppError` renders as a
    # transient "try again" — for an operation that is neither transient nor complete.
    # Distinct from SYSTEM_BUSY because retrying is exactly right here, but the user must
    # not be left believing their data is gone when it is not.
    ACCOUNT_DELETE_INCOMPLETE = "ACCOUNT_DELETE_INCOMPLETE"

    # The caller is at their price-alert quota. Distinct from INVALID_INPUT because
    # the input was fine — the ACCOUNT is full — so the client action is "remove one",
    # not "fix what you typed". Collapsing them would surface a form-validation error
    # on a form with nothing wrong in it.
    PRICE_ALERT_LIMIT_REACHED = "PRICE_ALERT_LIMIT_REACHED"

    # The alert id is not this caller's (or is gone). 404 rather than 403 on purpose:
    # a 403 would CONFIRM the id exists and belongs to someone else, which is an
    # enumeration oracle. "Not found" is true from this caller's perspective either way.
    PRICE_ALERT_NOT_FOUND = "PRICE_ALERT_NOT_FOUND"

    # ── Research-flow specific ───────────────────────────────────────
    REPORT_NOT_FOUND = "REPORT_NOT_FOUND"
    REPORT_NOT_READY = "REPORT_NOT_READY"
    # The whole agent run overran the pipeline ceiling (`ReportPipelineTimeoutError`).
    # Its own code because the bare `TimeoutError` used to fall to the generic
    # `"timeout" in cls` arm → FMP_UNAVAILABLE, pointing the user (and support) at the
    # market-data provider when the run — Gemini rounds AND FMP tool calls together —
    # simply took too long. Refunded by the same path as every other failure.
    REPORT_TIMED_OUT = "REPORT_TIMED_OUT"
    # A DELETE sent with retry intent hit a report that already COMPLETED. Retry on iOS
    # is delete-then-generate, and a delete of a completed row is a plain soft-delete
    # with no refund — so a stale "failed" card (a client clock that outran the server's
    # queue window) turned into 40 credits for one report the user never saw. 409 so the
    # client reloads and shows the finished report instead.
    REPORT_ALREADY_COMPLETED = "REPORT_ALREADY_COMPLETED"
    INSUFFICIENT_CREDITS = "INSUFFICIENT_CREDITS"
    # The caller's plan does not allow tracking THIS whale — a Free account outside its one
    # free slot, or a Pro account already at its limit. Deliberately NOT INSUFFICIENT_CREDITS:
    # that code means "top up", routes iOS to BuyCredits, and buying credits would not let you
    # follow one more investor. This is a PLAN gate and must reach the plan sheet.
    WHALE_FOLLOW_LOCKED = "WHALE_FOLLOW_LOCKED"
    # The whale exists in the roster but its profile could not be built (FMP outage,
    # Supabase blip). Distinct from WHALE_NOT_FOUND: retryable, and the roster row the
    # user tapped is still legitimate.
    WHALE_PROFILE_UNAVAILABLE = "WHALE_PROFILE_UNAVAILABLE"
    WHALE_NOT_FOUND = "WHALE_NOT_FOUND"
    # A Trillion-Dollar Club detail could not be READ (a Supabase blip). Retryable; distinct
    # from TRILLION_CLUB_COMPANY_NOT_FOUND. Without it the generic mapping would have told
    # the user "The report failed to generate" on a screen that generates nothing.
    TRILLION_CLUB_UNAVAILABLE = "TRILLION_CLUB_UNAVAILABLE"
    # An Emerging Frontiers theme page could not be READ (a Supabase blip). Retryable; distinct
    # from THEME_NOT_FOUND. The generic mapping said "The report failed to generate".
    THEME_UNAVAILABLE = "THEME_UNAVAILABLE"
    # A Home signal drill-down (who bought the ticker on a Congressional Buys / Whale
    # Accumulation / CEO Buys card) could not be built — a source failed or came back
    # incomplete. Retryable, and deliberately NOT an empty 200: an empty list reads as
    # "nobody bought it" right beside a card that says four members did.
    SIGNAL_DETAIL_UNAVAILABLE = "SIGNAL_DETAIL_UNAVAILABLE"
    # The Updates news-sentiment timeline could not be READ (Supabase blip, or migration 180
    # not yet applied). Retryable, and deliberately NOT an empty 200: "no scored headlines
    # yet" and "we couldn't reach the log" must stay distinguishable in the logs, and the
    # generic mapping would have said "The report failed to generate".
    SENTIMENT_TREND_UNAVAILABLE = "SENTIMENT_TREND_UNAVAILABLE"
    # A deeper news page (offset > 0) could not be read or extended from the provider's
    # history (`news_cache_service.NewsPageUnavailable`). Retryable, and deliberately NOT an
    # empty 200: an empty page reads as "the end of the feed" and the client stops paging.
    NEWS_UNAVAILABLE = "NEWS_UNAVAILABLE"
    # Terminal, NOT retryable. Ownership of an App Store transaction never moves, so this
    # condition can never clear — which is why it must not share a code with the retryable
    # billing failures. See PurchaseBoundToAnotherAccount in iap_service.py.
    PURCHASE_ALREADY_LINKED = "PURCHASE_ALREADY_LINKED"
    # Distinct from the above, and the distinction is money. PURCHASE_ALREADY_LINKED means we
    # HAVE the transaction recorded against another account — somebody was credited, and the
    # client is right to finish it. PURCHASE_ACCOUNT_MISMATCH means the transaction's
    # `appAccountToken` names a different account and we recorded NOTHING, so NOBODY has been
    # credited. Finishing that one destroys a purchase the user paid for, with no redelivery
    # left to repair it — the client must keep it unfinished until the right account signs in.
    PURCHASE_ACCOUNT_MISMATCH = "PURCHASE_ACCOUNT_MISMATCH"
    # The `appAccountToken` names an account that was DELETED. Refused like the mismatch above
    # (nothing recorded, nobody credited — after a deletion the Apple-signed token is the only
    # replay barrier left), but no sign-in can ever claim it, so "sign in with that account" is
    # impossible advice: its own code and copy. See PurchaseOwnerDeleted in iap_service.py.
    PURCHASE_OWNER_DELETED = "PURCHASE_OWNER_DELETED"
    # Apple refunded or cancelled this purchase. Terminal AND finishable — the third distinct
    # answer to "this purchase isn't grantable". It is separate from PURCHASE_ALREADY_LINKED
    # (someone else was credited) and from INVALID_INPUT (which the client reads as a
    # correctable caller error and never finishes, so a revoked transaction was redelivered on
    # every launch forever). See PurchaseRevoked in iap_service.py.
    PURCHASE_REVOKED = "PURCHASE_REVOKED"
    # A SANDBOX credit pack (TestFlight / App Review, never charged by Apple) on a Production
    # server, of a pack this account was already granted in Sandbox this ET month (owner
    # 2026-12-21: "1 of each pack/month", migration 224). Nothing recorded. Terminal AND
    # finishable like PURCHASE_REVOKED: left unfinished it would redeliver until next month and
    # then be granted. See SandboxPurchaseLimit in iap_service.py.
    SANDBOX_PURCHASE_LIMIT = "SANDBOX_PURCHASE_LIMIT"
    TOO_MANY_CONCURRENT_REPORTS = "TOO_MANY_CONCURRENT_REPORTS"
    # Global overload backstop — distinct from the per-user cap above. The
    # whole service is at capacity, not just this user. 409 (not 429) so iOS
    # surfaces the user_message instead of a generic "wait 60s".
    SYSTEM_BUSY = "SYSTEM_BUSY"

    # ── Chat abuse / cost controls (OWASP LLM10 — denial-of-wallet) ──────────
    # The user message exceeded the friendly length ceiling (400).
    CHAT_MESSAGE_TOO_LONG = "CHAT_MESSAGE_TOO_LONG"
    # The per-user daily chat turn budget is exhausted. 409 (NOT 429) for the same
    # reason as TOO_MANY_CONCURRENT_REPORTS: iOS swallows 429 bodies before decode,
    # so 409 lets the structured user_message surface.
    CHAT_DAILY_LIMIT_REACHED = "CHAT_DAILY_LIMIT_REACHED"
    # A chat turn that needs a NEWER AI data permission than the caller's
    # `X-AI-Consent-Version` (the PORTFOLIO chat: `PORTFOLIO_AI_MIN_CONSENT_VERSION`, v4).
    # 403: the credential is fine, the turn is not allowed WITHOUT the newer consent — never
    # 401 (a refresh cannot help, and the session must stay). Refused BEFORE the charge, so
    # it costs nothing. The cure is on the client: show the consent sheet, then retry.
    AI_CONSENT_REQUIRED = "AI_CONSENT_REQUIRED"
    # A PORTFOLIO chat turn or new portfolio session while `PORTFOLIO_CHAT_ENABLED` is off
    # (owner 2026-12-10: switched off until counsel approves). 403: the credential is fine,
    # the feature is not available — never 401. Refused BEFORE the charge, and no turn of a
    # portfolio chat reaches the model while off (its history may quote holdings). The app
    # offers the chat only when the insights answer's `ask_cay_ai` is true.
    PORTFOLIO_CHAT_UNAVAILABLE = "PORTFOLIO_CHAT_UNAVAILABLE"

    # ── Auth ──────────────────────────────────────────────────────────
    # Sign-in blocked because the address has not been confirmed yet. Distinct from a
    # generic 401 so the client can offer "resend confirmation" instead of implying the
    # password was wrong.
    EMAIL_NOT_CONFIRMED = "EMAIL_NOT_CONFIRMED"

    # The one-time code the user typed (signup confirmation, password reset, set-password) was
    # refused by the identity provider: wrong, expired, or already used. These routes used to
    # raise a bare-string 400 "That code is invalid or has expired" — and raised it for EVERY
    # failure, so a GoTrue outage or 429 told a user holding a perfectly good code that it was
    # wrong, and sent them to burn the 3-per-hour resend budget on a new one (AUTH-BE-05). The
    # outage half is now AUTH_UNAVAILABLE; this code is only ever the user's half.
    #
    # 400, not 401/403: GoTrue answers a bad OTP with 403 `otp_expired`, and forwarding that
    # status would walk iOS into its auth handling for a typo. `fix_input`: the user is looking
    # at the code field. Never in `triggersTokenRefresh`, never clears a credential.
    AUTH_CODE_INVALID = "AUTH_CODE_INVALID"

    # The two below are the failures that happen AFTER `verify_otp` SUCCEEDED — the single-use
    # code is spent, so retrying the same request can only ever read AUTH_CODE_INVALID. They
    # used to be AUTH_UNAVAILABLE (503, retry_later) with only the free-text copy differing, so
    # iOS could not tell "your code is still good, try again" (a verify outage) from "your code
    # is gone" and kept the dead code in the field (BE-AUTH-04, PW-4).
    #
    # `/auth/confirm-email` only. The address IS confirmed by then (the copy always opens "Your
    # email is confirmed"), but the sign-in or the password write after it failed. Action
    # `sign_in` — the one 503/400 that offers it: the user is on the CODE screen, not a sign-in
    # form, so it is not a circle, and signing in is exactly what finishes the job. 503 by
    # default; 400 when the password itself was refused (the copy then names Forgot password).
    AUTH_CONFIRMED_SIGN_IN_FAILED = "AUTH_CONFIRMED_SIGN_IN_FAILED"
    # `/auth/reset-password` and `/auth/set-password` only: the recovery code verified (and is
    # now spent) but the password write failed for a reason that is not the password itself.
    # A REFUSED password stays AUTH_PASSWORD_REJECTED. `fix_input`: the cure is a new code in the
    # field; NOT retry_later, which would resubmit the dead one.
    AUTH_CODE_USED = "AUTH_CODE_USED"
    # `/auth/register` only: the address already has a CONFIRMED account (GoTrue answers that
    # sign-up with a made-up user and sends no email). Said plainly — owner decision 2026-11-26
    # ("if users use the same email, we should let them know right away"), accepting that a
    # sign-up now tells anyone whether an address has a Caydex account; the per-IP and
    # per-address sign-up limits bound how fast anyone can test addresses. 409 Conflict, action
    # `sign_in`: the person is on the sign-up form and signing in is the cure. Never a 401/403
    # (no credential is involved) and never retryable. An address whose account is still
    # UNCONFIRMED is not this: that person gets a new code (the code screen).
    AUTH_EMAIL_ALREADY_REGISTERED = "AUTH_EMAIL_ALREADY_REGISTERED"

    # The in-app email change (POST /auth/change-email, migration 212, audit CC-09). Both are
    # about what the user typed, never the session: 400 + `fix_input`, never 401, never in
    # `triggersTokenRefresh`, never a cleared credential.
    #   AUTH_EMAIL_UNCHANGED  the new address IS the account's current address.
    #   AUTH_EMAIL_REJECTED   the identity provider refused the address itself (invalid). NEVER
    #                         used for "an account already has it": that answer is the ordinary
    #                         "codes sent" 200, so this route cannot tell anyone which addresses
    #                         have accounts.
    # ⚠️ There is deliberately NO "no change is waiting" code for /auth/change-email/confirm: a
    # start aimed at another account's address leaves nothing pending, so that code would answer
    # "is this address registered?" for the price of two junk codes. Nothing pending reads exactly
    # like two refused codes (AUTH_CODE_INVALID).
    AUTH_EMAIL_UNCHANGED = "AUTH_EMAIL_UNCHANGED"
    AUTH_EMAIL_REJECTED = "AUTH_EMAIL_REJECTED"

    # The five below are deliberately DISTINCT rather than one AUTH_FAILED, because iOS must
    # react differently to each and only two of them may destroy a stored credential. Collapsing
    # them is how "tapped Follow while signed out" became "your session expired" — and how a
    # transient identity-store blip could sign a valid user out.
    #
    # No credential was presented at all. The caller is a guest who reached a route that needs an
    # account. NOT a session failure: the client must show "Sign In Required" and must NOT touch
    # the Keychain, because there is nothing wrong with any token it holds.
    AUTH_REQUIRED = "AUTH_REQUIRED"
    # A credential WAS presented and could not be verified (bad signature, expired, malformed,
    # or a refresh token used as an access token). The client should refresh and retry; only if
    # the refresh itself genuinely fails may it drop the credential.
    AUTH_TOKEN_INVALID = "AUTH_TOKEN_INVALID"
    # The token is well-formed and correctly signed but predates the account's last password
    # change (migration 105). The session is over by design — re-authentication is the only path.
    AUTH_SESSION_EXPIRED = "AUTH_SESSION_EXPIRED"
    # Valid token naming an account with no `public.users` row (deleted, or a signup whose
    # trigger never seeded it). Unrecoverable for this credential; the client drops it.
    AUTH_ACCOUNT_NOT_FOUND = "AUTH_ACCOUNT_NOT_FOUND"
    # Authenticated fine, but not permitted (admin allowlist, deleting the guest account).
    # 403, and explicitly NOT an auth error on the client — re-authenticating cannot help, so
    # nothing about the stored session should change.
    AUTH_FORBIDDEN = "AUTH_FORBIDDEN"
    # A permanent action (account deletion) needs FRESH proof of identity — the password, or an
    # Apple/Google sign-in linked to the account (`POST /auth/reauthenticate`) — or a recent sign-in,
    # and the request had neither, or carried a proof that is wrong or expired (SEC-11, 2026-11-26).
    # 403: the credential is fine, the action is not allowed WITHOUT more. NOT an auth error on the
    # client — the session is untouched and must never be cleared over it; the cure is to confirm
    # identity and retry. `fix_input`, not `sign_in`: the confirm step is right there on screen.
    AUTH_REAUTH_REQUIRED = "AUTH_REAUTH_REQUIRED"
    # The identity store could not be READ (Supabase/PostgREST blip). Load-bearing that this is
    # separable from "your token is bad": it is retryable and the client MUST keep its
    # credential. Previously this surfaced as a bare 500 from `get_current_user`, which iOS does
    # not classify as an auth error — so the client kept retrying a request that never resolved.
    AUTH_UNAVAILABLE = "AUTH_UNAVAILABLE"

    # The two below describe CREDENTIALS SUBMITTED IN A REQUEST BODY, not the state of a stored
    # bearer token — which is what every code above is about. That distinction is the whole
    # reason they exist. With no code for "the password you just typed is wrong", `auth.py`
    # raised a bare-string 401, iOS failed to decode it against the contract, fell back to
    # `APIError.unauthorized`, and showed its hardcoded "Your session has expired." So a user
    # mistyping their current password was told their session had ended — and because
    # `.unauthorized` sets `triggersTokenRefresh` while `.changePassword` is excluded from
    # `isAuthEndpoint`, the client also ran a full refresh and REPLAYED the request, spending
    # two of the five per-user attempts on one typo.
    #
    # NEITHER may clear a stored credential and neither may trigger a refresh: nothing is wrong
    # with the caller's session. `triggersTokenRefresh` enumerates AUTH_TOKEN_INVALID and
    # AUTH_SESSION_EXPIRED only, so that falls out automatically — do not add these to it.
    #
    # The email/password or current-password supplied does not match. 401, but the action is
    # `fix_input`, not `sign_in`: on `/auth/login` the user is already looking at the sign-in
    # form, and on `/auth/change-password` they are signed in — "Sign In" is a circle in both.
    AUTH_CREDENTIALS_INVALID = "AUTH_CREDENTIALS_INVALID"
    # An Apple/Google identity token failed verification (bad signature, wrong audience,
    # expired, nonce mismatch). Distinct from the above so the copy can stay honest: there is no
    # password in that flow, and the old fallback told those users to check one.
    AUTH_PROVIDER_FAILED = "AUTH_PROVIDER_FAILED"

    # ── Marketing engine — WORKER-FACING ONLY (design doc §12) ─────────────────
    # Emitted by /api/v1/internal/marketing/*, whose only caller is the media worker
    # (marketing/main.py). iOS never reaches those routes, so the MARKETING_* codes have NO
    # AppError branch on purpose — /list-error-codes will list them as unmapped; that is
    # correct, not drift. They exist so a ledger failure is legible in the worker's log and
    # in Sentry instead of arriving mislabelled as REPORT_GENERATION_FAILED (the classifier's
    # generic default).
    MARKETING_NOT_FOUND = "MARKETING_NOT_FOUND"          # run/asset id unknown — a worker bug
    MARKETING_ASSET_MISSING = "MARKETING_ASSET_MISSING"  # worker said uploaded; bucket says no
    MARKETING_LEDGER_ERROR = "MARKETING_LEDGER_ERROR"    # Supabase/Storage write or read failed
    # create_posts before the run's script was ACCEPTED (or for an outlet the accepted script
    # dropped). 409, not 503: retrying the same request cannot succeed until the writer is done.
    MARKETING_SCRIPT_NOT_READY = "MARKETING_SCRIPT_NOT_READY"
    # A per-run write (kick that would start writer spend, PATCH, asset, posts) on a run the
    # caller does not hold: not `in_progress`, outside the today/yesterday ET window, or a
    # claim gone stale. 409, never retried: the next claim decides what happens to the day.
    MARKETING_RUN_NOT_HELD = "MARKETING_RUN_NOT_HELD"
    # The worker asked for something the contract forbids (a platform/format pair the server
    # does not record, a media post without its media, a stage moving backwards, a status the
    # worker may not set). 422: the same request can never succeed.
    MARKETING_REQUEST_INVALID = "MARKETING_REQUEST_INVALID"
    # create_posts for a class-A script the semantic judge did not check in `enforce` mode
    # (MARKETING_JUDGE_MODE=shadow/off on the web). 409, deterministic for the run: the worker
    # closes the day `skipped` (skip_reason judge_not_enforced) instead of retrying.
    MARKETING_JUDGE_NOT_ENFORCED = "MARKETING_JUDGE_NOT_ENFORCED"
    # create_posts for a Company Weekly TEMPLATE script (classes C/F, drop 2) that fails its
    # re-check: `news_templates.revalidate` no longer composes the stored output from its stored
    # fact sheet (a deploy changed the template, a hand edit), or MARKETING_CONTENT_CLASSES no longer
    # lists its class. 409, deterministic for the run: the worker closes the day `skipped`
    # (skip_reason template_refused) instead of retrying. Worker-only like the rest of this family.
    MARKETING_TEMPLATE_REFUSED = "MARKETING_TEMPLATE_REFUSED"
    # The Telegram review bot (app/integrations/telegram.py, design doc §12.9) failed: flood
    # control, an outage, or a refused request. WEB-SIDE ONLY — raised inside the review sweep
    # and the webhook, which log it and never return it (the webhook answers 200 after its
    # gate), so like the rest of this family it has no AppError branch on purpose. It exists so
    # a Telegram failure classified anywhere is never mislabelled FMP_RATE_LIMITED ("429" in
    # the message) or FMP_UNAVAILABLE ("timeout").
    MARKETING_REVIEW_BOT_UNAVAILABLE = "MARKETING_REVIEW_BOT_UNAVAILABLE"
    # A social platform the marketing PUBLISHER talks to (X, Bluesky, Upload-Post — design doc
    # §12.10) failed or refused. WEB-SIDE ONLY, like the review bot's code: raised inside the
    # publisher loop, which records the outcome on the post row and never returns it to a client,
    # so it has no AppError branch on purpose. It exists so a platform failure classified anywhere
    # is never mislabelled FMP_RATE_LIMITED ("429") or FMP_UNAVAILABLE ("timeout").
    MARKETING_PUBLISHER_UNAVAILABLE = "MARKETING_PUBLISHER_UNAVAILABLE"

    # ── Learn weekly narrator — WORKER-FACING ONLY (plan 2026-10-22, §1.8) ─────
    # Emitted by /api/v1/internal/learn/*, whose only caller is the standalone narrator worker
    # (backend/learn_narrator/). iOS never reaches those routes, so the LEARN_NARRATOR_* codes have
    # NO AppError branch on purpose — /list-error-codes will list them as unmapped; that is correct,
    # not drift (pinned by tests/test_learn_error_codes_walk.py, like marketing's worker-only list).
    # They exist so a ledger or contract failure is legible in the worker's log and in Sentry instead
    # of arriving mislabelled as REPORT_GENERATION_FAILED (the classifier's generic default) or as an
    # FMP outage ("timeout" / "429" in a message). Raised as app/services/learn_weekly/errors.py's
    # classes; 404/409/422 are terminal for the worker's current call, 503 is what it retries.
    LEARN_NARRATOR_NOT_FOUND = "LEARN_NARRATOR_NOT_FOUND"            # job/piece id unknown — a worker bug
    # A heartbeat / upload / complete / fail on a job the caller's claim no longer holds (re-claimed
    # after its lease ran out, cancelled because the piece expired or was rejected, or finished).
    LEARN_NARRATOR_JOB_NOT_HELD = "LEARN_NARRATOR_JOB_NOT_HELD"
    # The request breaks the internal API contract (an undeclared engine, a timing table that does
    # not match the server's split or the seconds-per-word band, a forbidden status). Never retried.
    LEARN_NARRATOR_REQUEST_INVALID = "LEARN_NARRATOR_REQUEST_INVALID"
    # The uploaded narration is not what the job registered (size, type, bytes-per-second band).
    LEARN_NARRATOR_ASSET_MISMATCH = "LEARN_NARRATOR_ASSET_MISMATCH"
    LEARN_NARRATOR_ASSET_MISSING = "LEARN_NARRATOR_ASSET_MISSING"    # worker said uploaded; bucket says no
    LEARN_NARRATOR_LEDGER_ERROR = "LEARN_NARRATOR_LEDGER_ERROR"      # Supabase/Storage failed — retry


# Default user-facing copy per code. Endpoints can override per-call.
_USER_MESSAGES: Dict[ErrorCode, str] = {
    # Versions 1.0-1.04 show this as plain text (a Home banner, an error toast) with no button and
    # no tappable link, so it spells out the steps. Keep it short and free of URLs.
    ErrorCode.APP_UPDATE_REQUIRED: (
        "Caydex has a new version. Open the App Store, search Caydex and tap Update."
    ),
    # Marketing worker API — no human reads these; the strings are for the worker's log.
    ErrorCode.MARKETING_NOT_FOUND: "Marketing run or asset not found.",
    ErrorCode.MARKETING_ASSET_MISSING: (
        "The uploaded object could not be found in the media bucket; re-upload it."
    ),
    ErrorCode.MARKETING_LEDGER_ERROR: "The marketing ledger could not be updated; retry.",
    ErrorCode.MARKETING_SCRIPT_NOT_READY: (
        "The run has no accepted script for that outlet yet; finish the script stage first."
    ),
    ErrorCode.MARKETING_RUN_NOT_HELD: (
        "The run is not held by a live claim; claim the day again before writing to it."
    ),
    ErrorCode.MARKETING_REQUEST_INVALID: (
        "The marketing worker request breaks the internal API contract; it will not succeed on retry."
    ),
    ErrorCode.MARKETING_JUDGE_NOT_ENFORCED: (
        "The day's script was not checked by the compliance judge in enforce mode; no post is recorded."
    ),
    ErrorCode.MARKETING_TEMPLATE_REFUSED: (
        "The day's template post failed its re-check; nothing was recorded."
    ),
    ErrorCode.MARKETING_REVIEW_BOT_UNAVAILABLE: (
        "The Telegram review bot could not reach Telegram; the review sweep retries on its next cycle."
    ),
    ErrorCode.MARKETING_PUBLISHER_UNAVAILABLE: (
        "A social platform could not be reached or refused the post; the publisher records the outcome on the post."
    ),
    # Learn narrator API — no human reads these either; the strings are for the narrator worker's log.
    ErrorCode.LEARN_NARRATOR_NOT_FOUND: "Narration job not found.",
    ErrorCode.LEARN_NARRATOR_JOB_NOT_HELD: (
        "The narration job is not held by this claim any more; stop work on it and claim again."
    ),
    ErrorCode.LEARN_NARRATOR_REQUEST_INVALID: (
        "The narrator request breaks the internal API contract; it will not succeed on retry."
    ),
    ErrorCode.LEARN_NARRATOR_ASSET_MISMATCH: (
        "The uploaded narration does not match what the job registered; it was refused."
    ),
    ErrorCode.LEARN_NARRATOR_ASSET_MISSING: (
        "The uploaded narration could not be found in the media bucket; re-upload it."
    ),
    ErrorCode.LEARN_NARRATOR_LEDGER_ERROR: "The Learn ledger could not be updated; retry.",
    # ONE clause, and neutral about what the email holds. The live email carries a code (for
    # this app) AND a link (for 1.02/1.03, which have no code screen), so "link" was a promise
    # half the users could not keep. Shipped builds also APPEND their own sentence after this
    # one (AuthService.signIn), so anything longer reads twice. "confirm" must stay: the client
    # and test_login_unconfirmed_returns_its_own_error_code both key on it.
    ErrorCode.EMAIL_NOT_CONFIRMED: (
        "Your email isn't confirmed yet. Open the confirmation email we sent you (check spam)."
    ),
    ErrorCode.AUTH_CODE_INVALID: (
        "That code is invalid or has expired. Check the newest email from us, or send a new code."
    ),
    # The fallback only: `/auth/confirm-email` always sends the per-case sentence, and every one
    # of them opens the same way.
    ErrorCode.AUTH_CONFIRMED_SIGN_IN_FAILED: (
        "Your email is confirmed, but we couldn't sign you in just now. Please sign in."
    ),
    ErrorCode.AUTH_CODE_USED: (
        "We couldn't set your new password, and that code has now been used. "
        "Send a new code and try again."
    ),
    ErrorCode.AUTH_EMAIL_ALREADY_REGISTERED: (
        "This email is already in use. Please sign in instead, or use Forgot password on the "
        "sign-in screen. If you signed up with Apple or Google, use that button."
    ),
    ErrorCode.AUTH_EMAIL_UNCHANGED: "That's already the email on your account.",
    ErrorCode.AUTH_EMAIL_REJECTED: "That email address can't be used. Try a different one.",
    ErrorCode.TICKER_NOT_FOUND: (
        "We couldn't find that ticker symbol. Check the spelling and try again."
    ),
    ErrorCode.INVALID_PERSONA: (
        "That investor persona isn't supported."
    ),
    ErrorCode.INVALID_INPUT: (
        "The request was missing or malformed."
    ),
    ErrorCode.THEME_NOT_FOUND: (
        "That theme is no longer available."
    ),
    ErrorCode.TRILLION_CLUB_COMPANY_NOT_FOUND: (
        "That company is no longer in the Trillion-Dollar Club section."
    ),
    # The fallback only: `ticker_delisted_error` always sends a per-request message naming the
    # ticker, exchange and date (and, for a price alert, alert copy instead of report copy).
    ErrorCode.TICKER_DELISTED: (
        "This company is no longer listed, so a new AI report can't be generated. "
        "You haven't been charged."
    ),
    ErrorCode.FMP_RATE_LIMITED: (
        "Market data is rate-limited right now. Please try again in a minute."
    ),
    ErrorCode.FMP_UNAVAILABLE: (
        "Our market data provider is temporarily unavailable. Try again shortly."
    ),
    ErrorCode.FMP_NOT_ENTITLED: (
        "This information isn't available right now."
    ),
    ErrorCode.GEMINI_QUOTA_EXCEEDED: (
        "AI analysis quota exceeded. Please try again in a few minutes."
    ),
    ErrorCode.COINGECKO_RATE_LIMITED: (
        "Crypto data is rate limited right now. Try again in a moment."
    ),
    ErrorCode.COINGECKO_UNAVAILABLE: (
        "Our crypto data provider is temporarily unavailable. Try again shortly."
    ),
    ErrorCode.GEMINI_UNAVAILABLE: (
        "The AI analysis engine is temporarily unavailable. Try again shortly."
    ),
    ErrorCode.DATA_INCOMPLETE: (
        "We couldn't gather enough data for this ticker to produce a full report."
    ),
    ErrorCode.REPORT_GENERATION_FAILED: (
        "The report failed to generate. Please try again."
    ),
    ErrorCode.WATCHLIST_UNAVAILABLE: (
        "We couldn't load your holdings right now. Pull to refresh in a moment."
    ),
    ErrorCode.SETTINGS_UNAVAILABLE: (
        "We couldn't load your settings right now. They'll sync automatically in a moment."
    ),
    ErrorCode.TERMS_VERSION_UNKNOWN: (
        "Please update Caydex to the latest version."
    ),
    ErrorCode.TERMS_ACCEPTANCE_UNAVAILABLE: (
        "We couldn't save that right now. We'll try again automatically."
    ),
    # Read after "Couldn't turn on/off the weekly summary." (AppState.reportMutationFailure).
    ErrorCode.PORTFOLIO_DIGEST_SCHEDULE_UNAVAILABLE: (
        "We couldn't save your weekly summary setting just now. Caydex will try again "
        "automatically."
    ),
    ErrorCode.AUTH_PASSWORD_REJECTED: (
        "That password isn't safe to use. Please choose a different one."
    ),
    ErrorCode.AUTH_PASSWORD_NOT_SET: (
        "This account signs in with Apple or Google, so it doesn't have a password yet. "
        "You can set one from Settings."
    ),
    ErrorCode.AUTH_PASSWORD_ALREADY_SET: (
        "This account already has a password. Use Change Password instead."
    ),
    ErrorCode.AVATAR_TOO_LARGE: (
        "That photo is too large. Try picking a different one."
    ),
    ErrorCode.AVATAR_INVALID_IMAGE: (
        "We couldn't read that photo. Try picking a different one."
    ),
    ErrorCode.AVATAR_UPLOAD_FAILED: (
        "We couldn't save your photo right now. Please try again in a moment."
    ),
    ErrorCode.NOTIFICATIONS_UNAVAILABLE: (
        "We couldn't load your notifications right now. Pull to refresh in a moment."
    ),
    ErrorCode.ACCOUNT_DELETE_INCOMPLETE: (
        "We couldn't finish deleting your account, so it's still here. "
        "Some data may already have been removed. Please try again."
    ),
    ErrorCode.PRICE_ALERT_LIMIT_REACHED: (
        "You've reached your price-alert limit. Remove one to add another."
    ),
    ErrorCode.PRICE_ALERT_NOT_FOUND: (
        "That price alert no longer exists."
    ),
    ErrorCode.REPORT_NOT_FOUND: (
        "That report no longer exists."
    ),
    ErrorCode.REPORT_NOT_READY: (
        "The report is still generating. Try again in a few seconds."
    ),
    # No word about credits: this reaches the failed row BEFORE the refund runs, and a refund
    # that fails would leave this sentence false. The chip and the push state the real outcome.
    ErrorCode.REPORT_TIMED_OUT: (
        "This analysis took too long and was stopped. Please try again."
    ),
    ErrorCode.REPORT_ALREADY_COMPLETED: (
        "This report has already finished. Open it instead of retrying."
    ),
    ErrorCode.INSUFFICIENT_CREDITS: (
        "You don't have enough credits. Upgrade your tier or wait for the monthly reset."
    ),
    # Number-free on purpose: the limit differs per plan, and hardcoding one here is how a
    # marketing string drifts from the table that actually enforces it. The endpoint sends
    # the real numbers in `details`.
    ErrorCode.WHALE_PROFILE_UNAVAILABLE: (
        "We couldn't load this investor right now. Please try again shortly."
    ),
    ErrorCode.THEME_UNAVAILABLE: (
        "We couldn't load this theme right now. Please try again shortly."
    ),
    ErrorCode.TRILLION_CLUB_UNAVAILABLE: (
        "We couldn't load this company's holdings right now. Please try again shortly."
    ),
    ErrorCode.SIGNAL_DETAIL_UNAVAILABLE: (
        "We couldn't load who bought this right now. Please try again shortly."
    ),
    ErrorCode.SENTIMENT_TREND_UNAVAILABLE: (
        "We couldn't load the news sentiment trend right now. Please try again shortly."
    ),
    ErrorCode.NEWS_UNAVAILABLE: (
        "We couldn't load older stories. Try again."
    ),
    ErrorCode.WHALE_NOT_FOUND: (
        "We couldn't find this investor. They may no longer be tracked."
    ),
    ErrorCode.WHALE_FOLLOW_LOCKED: (
        "Your plan doesn't include tracking this investor. Upgrade to follow more."
    ),
    ErrorCode.PURCHASE_ALREADY_LINKED: (
        "This subscription is already linked to a different Caydex account. Sign in with "
        "that account, or contact support if you think this is wrong."
    ),
    ErrorCode.PURCHASE_ACCOUNT_MISMATCH: (
        "This purchase was made from a different Caydex account. Sign in with that account "
        "and it will be applied — nothing has been lost."
    ),
    # Product-neutral: iOS shows it verbatim, and a credit pack can hit this code too (billing.py
    # sends its own pack line when it can tell; this default must be true for either product).
    ErrorCode.PURCHASE_OWNER_DELETED: (
        "This purchase belongs to a Caydex account that was deleted, so it can't be added to "
        "this account. If it's a subscription, cancel it in Settings > your name > "
        "Subscriptions to stop future charges. For a refund, ask Apple or contact support."
    ),
    ErrorCode.PURCHASE_REVOKED: (
        "This purchase was refunded, so its credits weren't added. If you think that's "
        "wrong, contact support and we'll sort it out."
    ),
    ErrorCode.SANDBOX_PURCHASE_LIMIT: (
        "Test purchases add credits once per credit pack each month. This test purchase "
        "wasn't added, and TestFlight purchases are never charged."
    ),
    # Number-free default so the cap value never drifts here; the endpoint
    # overrides user_message with the live cap (e.g. "up to 4 at once").
    ErrorCode.TOO_MANY_CONCURRENT_REPORTS: (
        "You're already running the maximum number of analyses at once. "
        "Wait for one to finish, then try again."
    ),
    ErrorCode.SYSTEM_BUSY: (
        "Our analysis engine is at capacity right now. "
        "Please try again in a moment."
    ),
    ErrorCode.CHAT_MESSAGE_TOO_LONG: (
        "Your message is too long. Please shorten it and try again."
    ),
    ErrorCode.CHAT_DAILY_LIMIT_REACHED: (
        "You've reached today's chat limit. Please try again tomorrow."
    ),
    # Written for a build with no consent sheet for it too (it shows this verbatim).
    ErrorCode.AI_CONSENT_REQUIRED: (
        "To chat about your portfolio, review and accept Caydex's updated AI data permission. "
        "If you don't see it, update the app first."
    ),
    ErrorCode.PORTFOLIO_CHAT_UNAVAILABLE: (
        "Chatting with Cay AI about a portfolio isn't available right now. You can still ask "
        "Cay AI general questions in a new chat."
    ),
    ErrorCode.AUTH_REQUIRED: (
        "Sign in to use this feature."
    ),
    ErrorCode.AUTH_TOKEN_INVALID: (
        "Your session needs to be refreshed. Please sign in again if this keeps happening."
    ),
    ErrorCode.AUTH_SESSION_EXPIRED: (
        "Your password was changed, so this session ended. Please sign in again."
    ),
    ErrorCode.AUTH_ACCOUNT_NOT_FOUND: (
        "We couldn't find your account. Please sign in again."
    ),
    ErrorCode.AUTH_FORBIDDEN: (
        "You don't have access to this."
    ),
    # Written to work on a build that has no "confirm it's you" step too (it shows this verbatim):
    # a fresh sign-in counts as re-authentication for ACCOUNT_DELETE_RECENT_AUTH_SECONDS.
    ErrorCode.AUTH_REAUTH_REQUIRED: (
        "For your security, please confirm it's you before deleting your account. If you "
        "don't see that option, sign out, sign back in, and delete your account within 10 "
        "minutes."
    ),
    ErrorCode.AUTH_UNAVAILABLE: (
        "We couldn't verify your account just now. Please try again in a moment."
    ),
    # Deliberately does NOT say which of the two was wrong — that would be an account-existence
    # oracle on a finance app. Endpoints override this with something more specific when the
    # caller is already authenticated (change-password knows the email is right).
    ErrorCode.AUTH_CREDENTIALS_INVALID: (
        "That email or password doesn't match. Please check and try again."
    ),
    ErrorCode.AUTH_PROVIDER_FAILED: (
        "We couldn't complete that sign-in. Please try again."
    ),
}


# Suggested user action per code (optional, shown as a button label / hint).
_DEFAULT_ACTIONS: Dict[ErrorCode, str] = {
    ErrorCode.APP_UPDATE_REQUIRED: "update_app",
    ErrorCode.EMAIL_NOT_CONFIRMED: "confirm_email",
    # fix_input: the user is looking at the code field; the cure is a different (newer) code.
    # NOT sign_in (they are mid-flow, often signed out by design) and NOT retry_later (the same
    # code is refused forever — the outage case is AUTH_UNAVAILABLE, not this).
    ErrorCode.AUTH_CODE_INVALID: "fix_input",
    # sign_in: the sign-up form's address already has a confirmed account; signing in is the cure.
    ErrorCode.AUTH_EMAIL_ALREADY_REGISTERED: "sign_in",
    # sign_in: the address is confirmed and the code is spent; signing in (with the password the
    # app still holds) is what finishes. The user is on the code screen, so it is not a circle.
    ErrorCode.AUTH_CONFIRMED_SIGN_IN_FAILED: "sign_in",
    # fix_input: the field holds a dead code; the cure is a new one. NOT retry_later.
    ErrorCode.AUTH_CODE_USED: "fix_input",
    ErrorCode.AUTH_EMAIL_UNCHANGED: "fix_input",
    ErrorCode.AUTH_EMAIL_REJECTED: "fix_input",
    ErrorCode.TICKER_NOT_FOUND: "check_symbol",
    ErrorCode.FMP_RATE_LIMITED: "retry_later",
    ErrorCode.FMP_UNAVAILABLE: "retry_later",
    ErrorCode.GEMINI_QUOTA_EXCEEDED: "retry_later",
    ErrorCode.GEMINI_UNAVAILABLE: "retry_later",
    ErrorCode.COINGECKO_RATE_LIMITED: "retry_later",
    ErrorCode.COINGECKO_UNAVAILABLE: "retry_later",
    ErrorCode.REPORT_NOT_READY: "poll_again",
    ErrorCode.REPORT_TIMED_OUT: "retry_later",
    # "refresh", not "retry": retrying is exactly the action that must not happen.
    ErrorCode.REPORT_ALREADY_COMPLETED: "refresh",
    ErrorCode.INSUFFICIENT_CREDITS: "upgrade",
    ErrorCode.WHALE_PROFILE_UNAVAILABLE: "retry",
    ErrorCode.THEME_UNAVAILABLE: "retry",
    ErrorCode.TRILLION_CLUB_UNAVAILABLE: "retry",
    ErrorCode.SIGNAL_DETAIL_UNAVAILABLE: "retry",
    ErrorCode.SENTIMENT_TREND_UNAVAILABLE: "retry_later",
    ErrorCode.NEWS_UNAVAILABLE: "retry",
    ErrorCode.WHALE_FOLLOW_LOCKED: "upgrade",
    # NOT "retry_later": retrying can never succeed, and telling the client to wait is what
    # left StoreKit redelivering the transaction on every launch forever.
    ErrorCode.PURCHASE_ALREADY_LINKED: "contact_support",
    # `sign_in`, NOT `contact_support`: the purchase is intact and un-granted, and signing in
    # as the buying account is the action that claims it.
    ErrorCode.PURCHASE_ACCOUNT_MISMATCH: "sign_in",
    # NOT "sign_in": the buying account is gone, so no sign-in can claim it. NOT "retry_later":
    # retrying can never succeed.
    ErrorCode.PURCHASE_OWNER_DELETED: "contact_support",
    # NOT "retry_later": a refund can never become grantable, and telling the client to wait
    # is exactly what kept the transaction unfinished and redelivering.
    ErrorCode.PURCHASE_REVOKED: "contact_support",
    # SANDBOX_PURCHASE_LIMIT deliberately has NO action, like TICKER_DELISTED below: iOS answers
    # it with `.goBack` (a Sandbox purchase is never charged, so support has nothing to put
    # right), this vocabulary has no go-back value, and NOT "retry" / "retry_later" either —
    # the same test purchase can never be added (a new one of the same pack can, next ET month).
    ErrorCode.TOO_MANY_CONCURRENT_REPORTS: "retry_later",
    ErrorCode.SYSTEM_BUSY: "retry_later",
    ErrorCode.CHAT_MESSAGE_TOO_LONG: "fix_input",
    ErrorCode.CHAT_DAILY_LIMIT_REACHED: "retry_later",
    ErrorCode.WATCHLIST_UNAVAILABLE: "retry_later",
    ErrorCode.SETTINGS_UNAVAILABLE: "retry_later",
    ErrorCode.TERMS_ACCEPTANCE_UNAVAILABLE: "retry_later",
    ErrorCode.PORTFOLIO_DIGEST_SCHEDULE_UNAVAILABLE: "retry_later",
    ErrorCode.NOTIFICATIONS_UNAVAILABLE: "retry_later",
    # fix_input: the user is looking at a form and must type a different password. NOT
    # `sign_in` — they are already signed in (change-password) or mid-registration, and NOT
    # retry_later — the same password will be rejected forever.
    ErrorCode.AUTH_PASSWORD_REJECTED: "fix_input",
    # fix_input for both: the user is looking at a form, and the useful affordance is the OTHER
    # form (set a password / change it), never "sign in" — they already are.
    ErrorCode.AUTH_PASSWORD_NOT_SET: "fix_input",
    ErrorCode.AUTH_PASSWORD_ALREADY_SET: "fix_input",
    # fix_input, NOT retry_later: the photo the user chose is the problem, and retrying
    # the identical bytes produces the identical failure.
    ErrorCode.AVATAR_TOO_LARGE: "fix_input",
    ErrorCode.AVATAR_INVALID_IMAGE: "fix_input",
    # Ours, and transient — the same photo will work on the next attempt.
    ErrorCode.AVATAR_UPLOAD_FAILED: "retry_later",
    # Retrying is the right action AND it is safe: the purge is idempotent and the auth
    # row was kept precisely so a second attempt can reach whatever survived.
    ErrorCode.ACCOUNT_DELETE_INCOMPLETE: "retry_later",
    # NOT retry_later: retrying changes nothing until the user deletes an alert.
    ErrorCode.PRICE_ALERT_LIMIT_REACHED: "fix_input",
    # PRICE_ALERT_NOT_FOUND and TICKER_DELISTED deliberately have NO action, matching
    # THEME_NOT_FOUND and TRILLION_CLUB_COMPANY_NOT_FOUND: there
    # is nothing for the user to do, and "none" is not one of the iOS `ErrorAction`
    # cases — it would decode as an unknown action rather than as no action.
    # `sign_in` maps to iOS `ErrorAction.signIn`, whose button opens SignInView.
    ErrorCode.AUTH_REQUIRED: "sign_in",
    ErrorCode.AUTH_TOKEN_INVALID: "sign_in",
    ErrorCode.AUTH_SESSION_EXPIRED: "sign_in",
    ErrorCode.AUTH_ACCOUNT_NOT_FOUND: "sign_in",
    # Deliberately NOT sign_in: the caller is already signed in, and offering sign-in for a
    # permission wall sends them in a circle.
    ErrorCode.AUTH_FORBIDDEN: "contact_support",
    ErrorCode.AUTH_REAUTH_REQUIRED: "fix_input",
    ErrorCode.AUTH_UNAVAILABLE: "retry_later",
    # Same reasoning as AUTH_FORBIDDEN, different circle: the user is looking at the form they
    # just submitted, so the useful affordance is "correct the field", not "sign in".
    ErrorCode.AUTH_CREDENTIALS_INVALID: "fix_input",
    ErrorCode.AUTH_PROVIDER_FAILED: "retry_later",
}


# Default HTTP status per code (endpoints may override).
_DEFAULT_STATUS: Dict[ErrorCode, int] = {
    ErrorCode.APP_UPDATE_REQUIRED: 403,
    ErrorCode.EMAIL_NOT_CONFIRMED: 403,
    # 400, not GoTrue's own 403: a 401/403 here would reach iOS's auth handling for a typo.
    ErrorCode.AUTH_CODE_INVALID: 400,
    # 409 Conflict: the address is taken. Not 400 (nothing in the form is malformed), not 401/403.
    ErrorCode.AUTH_EMAIL_ALREADY_REGISTERED: 409,
    # 503 by default (ours: the sign-in / write after a good code failed); the route passes 400
    # when the password itself was refused. Never 401: no stored credential is involved.
    ErrorCode.AUTH_CONFIRMED_SIGN_IN_FAILED: 503,
    # 503: ours — the code was good and the write failed. Never 401 (set-password's caller is
    # signed in and their session is fine).
    ErrorCode.AUTH_CODE_USED: 503,
    # 400: what the user typed, or the account's state. Never 401/403 (no credential is wrong).
    ErrorCode.AUTH_EMAIL_UNCHANGED: 400,
    ErrorCode.AUTH_EMAIL_REJECTED: 400,
    ErrorCode.TICKER_NOT_FOUND: 404,
    ErrorCode.INVALID_PERSONA: 400,
    ErrorCode.INVALID_INPUT: 400,
    ErrorCode.THEME_NOT_FOUND: 404,
    ErrorCode.TRILLION_CLUB_COMPANY_NOT_FOUND: 404,
    # 409, not 404/410: the symbol exists and its stored history is real — it is the STATE of
    # the listing that conflicts with the request. A 4xx terminal for the client (never
    # auto-retried, §6.4), and iOS decodes the structured 409 body, so the per-request copy
    # reaches the user. Not 429 (iOS swallows 429 bodies), not 402 (nothing to buy).
    ErrorCode.TICKER_DELISTED: 409,
    ErrorCode.FMP_RATE_LIMITED: 502,
    ErrorCode.FMP_UNAVAILABLE: 502,
    ErrorCode.FMP_NOT_ENTITLED: 409,
    ErrorCode.GEMINI_QUOTA_EXCEEDED: 502,
    ErrorCode.GEMINI_UNAVAILABLE: 502,
    ErrorCode.COINGECKO_RATE_LIMITED: 502,
    ErrorCode.COINGECKO_UNAVAILABLE: 502,
    ErrorCode.DATA_INCOMPLETE: 502,
    ErrorCode.REPORT_GENERATION_FAILED: 502,
    ErrorCode.REPORT_NOT_FOUND: 404,
    ErrorCode.REPORT_NOT_READY: 409,
    ErrorCode.REPORT_TIMED_OUT: 502,
    ErrorCode.REPORT_ALREADY_COMPLETED: 409,
    # 402 Payment Required — the standard "you're out of credits, pay/upgrade" status.
    # Not 401/429: iOS APIClient intercepts those before decoding the body (→ generic
    # "sign in" / "wait 60s"); 402 falls through to the structured-body decode so the
    # credits user_message + action="upgrade" reach the client. Transient charge-RPC
    # failures are SYSTEM_BUSY (409, retryable), NEVER this — a DB blip must not tell a
    # paying user they're broke.
    ErrorCode.INSUFFICIENT_CREDITS: 402,
    # 403, not 402: the credential is fine and nothing needs paying off — the caller simply
    # isn't allowed this action on their plan (auth.md §2). 402 would also send iOS down the
    # top-up route, and no amount of credits unlocks a follow slot.
    ErrorCode.WHALE_PROFILE_UNAVAILABLE: 503,
    ErrorCode.THEME_UNAVAILABLE: 503,
    ErrorCode.TRILLION_CLUB_UNAVAILABLE: 503,
    ErrorCode.SIGNAL_DETAIL_UNAVAILABLE: 503,
    ErrorCode.SENTIMENT_TREND_UNAVAILABLE: 503,
    ErrorCode.NEWS_UNAVAILABLE: 503,
    ErrorCode.WHALE_NOT_FOUND: 404,
    ErrorCode.WHALE_FOLLOW_LOCKED: 403,
    # 409 conflict — a terminal 4xx, so the client finishes the transaction instead of
    # treating it as a transient 5xx and retrying forever.
    ErrorCode.PURCHASE_ALREADY_LINKED: 409,
    # Also 409 and also terminal for THIS account — but the client must NOT finish the
    # transaction, because no account has been credited for it yet. See the ErrorCode comment.
    ErrorCode.PURCHASE_ACCOUNT_MISMATCH: 409,
    # 409: terminal — the token's account was deleted, so the condition can never clear.
    ErrorCode.PURCHASE_OWNER_DELETED: 409,
    # 409 like its two siblings: terminal, and the client SHOULD finish the transaction.
    # Deliberately not 400 — `INVALID_INPUT` reads to the client as a correctable caller
    # error, so a revoked purchase was redelivered on every launch forever.
    ErrorCode.PURCHASE_REVOKED: 409,
    # 409 like PURCHASE_REVOKED: terminal for this transaction, and the client finishes it.
    ErrorCode.SANDBOX_PURCHASE_LIMIT: 409,
    # 409 (NOT 429): iOS APIClient intercepts 429 before decoding the body and
    # shows a generic "wait 60s", discarding our user_message. 409 falls
    # through to the structured-body decode so the cap copy is surfaced.
    ErrorCode.TOO_MANY_CONCURRENT_REPORTS: 409,
    # Same 409 rationale — surface the SYSTEM_BUSY user_message, not a 429
    # generic. Semantically "Too Many Requests" but 429 would be swallowed.
    ErrorCode.SYSTEM_BUSY: 409,
    ErrorCode.CHAT_MESSAGE_TOO_LONG: 400,
    # 409 (NOT 429): iOS swallows 429 bodies before decode; 409 surfaces the copy.
    ErrorCode.CHAT_DAILY_LIMIT_REACHED: 409,
    # 403, never 401: identity is fine; the turn needs a newer AI consent (see the enum).
    ErrorCode.AI_CONSENT_REQUIRED: 403,
    # 403, never 401 or 5xx: identity is fine and nothing is down; the feature is off.
    ErrorCode.PORTFOLIO_CHAT_UNAVAILABLE: 403,
    # 503 Service Unavailable — the datastore is transiently unreadable. NOT 200
    # with an empty list (see the enum comment) and NOT 500: it is retryable and
    # the client must be able to tell "couldn't read" from "you have nothing".
    ErrorCode.WATCHLIST_UNAVAILABLE: 503,
    # Same contract as WATCHLIST_UNAVAILABLE: retryable, and the client must be able
    # to tell "couldn't read your settings" from "you have no settings yet" — the
    # second opens its push gate, the first must not.
    ErrorCode.SETTINGS_UNAVAILABLE: 503,
    # 422: the request names a Terms version that was never published; nothing to retry.
    ErrorCode.TERMS_VERSION_UNKNOWN: 422,
    # 503: retryable write failure; the app keeps the acceptance queued.
    ErrorCode.TERMS_ACCEPTANCE_UNAVAILABLE: 503,
    # 503: retryable write failure; the app keeps a failed OFF and resends it, and heals ON.
    ErrorCode.PORTFOLIO_DIGEST_SCHEDULE_UNAVAILABLE: 503,
    # Retryable, and distinguishable from "you have no notifications yet".
    ErrorCode.NOTIFICATIONS_UNAVAILABLE: 503,
    # 400, not 401/422: the credential situation is fine and the session is untouched — the
    # submitted VALUE is unacceptable. A 401 here would make iOS clear a valid token
    # (auth.md §3) for a user who merely picked a bad new password.
    ErrorCode.AUTH_PASSWORD_REJECTED: 400,
    # 400, not 401: the credential presented is perfectly valid. What is wrong is the ACCOUNT
    # STATE the request assumes. A 401 would send iOS through its refresh-and-retry interceptor
    # for a request that can never succeed on retry.
    ErrorCode.AUTH_PASSWORD_NOT_SET: 400,
    ErrorCode.AUTH_PASSWORD_ALREADY_SET: 400,
    # 413, not 400: the request was well-formed, it was just too big. Distinct from the
    # body-cap middleware's own 413, which fires earlier and on the whole body.
    ErrorCode.AVATAR_TOO_LARGE: 413,
    # 400: the bytes are not a JPEG we will store. A caller error, not ours.
    ErrorCode.AVATAR_INVALID_IMAGE: 400,
    # 503, not 500: Storage or the profile write was unavailable — ours, and retryable.
    ErrorCode.AVATAR_UPLOAD_FAILED: 503,
    # 500, not 503: this is our own partial write, not an upstream being unavailable.
    ErrorCode.ACCOUNT_DELETE_INCOMPLETE: 500,
    # 409, not 400: the request was well-formed and the state is the conflict.
    ErrorCode.PRICE_ALERT_LIMIT_REACHED: 409,
    ErrorCode.PRICE_ALERT_NOT_FOUND: 404,
    # 401 for all four credential failures — NOT 403.
    #
    # FastAPI's `HTTPBearer(auto_error=True)` answers a MISSING or malformed Authorization
    # header with 403 "Not authenticated" (fastapi/security/http.py). That is the defect this
    # block exists to correct: iOS only runs its refresh-and-retry interceptor on 401, so a 403
    # meant the client never even tried to recover — it just surfaced "Access Denied" or, at a
    # silent call site, nothing at all.
    ErrorCode.AUTH_REQUIRED: 401,
    ErrorCode.AUTH_TOKEN_INVALID: 401,
    ErrorCode.AUTH_SESSION_EXPIRED: 401,
    ErrorCode.AUTH_ACCOUNT_NOT_FOUND: 401,
    # 403 is correct HERE and only here: identity is established, authorization is not.
    ErrorCode.AUTH_FORBIDDEN: 403,
    # 403, never 401: a 401 would send iOS through refresh-and-retry for a request a refresh
    # cannot help, and AUTH_SESSION_EXPIRED-style handling could clear a perfectly good session.
    ErrorCode.AUTH_REAUTH_REQUIRED: 403,
    # Same reasoning as WATCHLIST_UNAVAILABLE — retryable, and distinguishable from "your
    # credential is bad" so the client keeps the token instead of signing the user out.
    ErrorCode.AUTH_UNAVAILABLE: 503,
    # 401 for both: the caller is unauthenticated as far as this request is concerned. The
    # status is what iOS keys its interceptor off; the CODE is what stops it being mistaken
    # for a dead session.
    ErrorCode.AUTH_CREDENTIALS_INVALID: 401,
    ErrorCode.AUTH_PROVIDER_FAILED: 401,
    # Marketing worker API. 404/409 are terminal for the worker's current stage (it records
    # the run as failed and the next hourly tick resumes); 503 is what its client retries.
    ErrorCode.MARKETING_NOT_FOUND: 404,
    ErrorCode.MARKETING_ASSET_MISSING: 409,
    ErrorCode.MARKETING_LEDGER_ERROR: 503,
    ErrorCode.MARKETING_SCRIPT_NOT_READY: 409,
    ErrorCode.MARKETING_RUN_NOT_HELD: 409,
    ErrorCode.MARKETING_REQUEST_INVALID: 422,
    ErrorCode.MARKETING_JUDGE_NOT_ENFORCED: 409,
    ErrorCode.MARKETING_TEMPLATE_REFUSED: 409,
    ErrorCode.MARKETING_REVIEW_BOT_UNAVAILABLE: 503,
    ErrorCode.MARKETING_PUBLISHER_UNAVAILABLE: 503,
    # Learn narrator API — the marketing worker's contract: 404/409/422 are terminal for the worker's
    # current call (it records the failure; the next cron run re-claims), 503 is what it retries.
    ErrorCode.LEARN_NARRATOR_NOT_FOUND: 404,
    ErrorCode.LEARN_NARRATOR_JOB_NOT_HELD: 409,
    ErrorCode.LEARN_NARRATOR_REQUEST_INVALID: 422,
    ErrorCode.LEARN_NARRATOR_ASSET_MISMATCH: 409,
    ErrorCode.LEARN_NARRATOR_ASSET_MISSING: 409,
    ErrorCode.LEARN_NARRATOR_LEDGER_ERROR: 503,
}


# ── Builders ──────────────────────────────────────────────────────────


def make_error_response(
    code: ErrorCode,
    *,
    message: str,
    status_code: Optional[int] = None,
    user_message: Optional[str] = None,
    action: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
) -> JSONResponse:
    """Return a `JSONResponse` whose body matches the iOS
    `APIErrorResponse` schema.

    `message` is the developer-facing technical detail (logged + shown
    in dev builds). `user_message` is the end-user copy; defaults
    to the registered `_USER_MESSAGES` entry for the code.
    """
    body = {
        "error_code": code.value,
        "message": (message or "")[:500],
        "user_message": (
            user_message
            if user_message is not None
            else _USER_MESSAGES.get(
                code, "Something went wrong. Please try again."
            )
        ),
        "action": action if action is not None else _DEFAULT_ACTIONS.get(code),
        "details": details or {},
    }
    return JSONResponse(
        status_code=status_code or _DEFAULT_STATUS.get(code, 500),
        content=body,
    )


def make_error_body(
    code: ErrorCode,
    *,
    message: str,
    user_message: Optional[str] = None,
    action: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Same shape as `make_error_response` but returns a plain dict —
    used by background tasks that persist the error into Supabase
    (research_reports.error_message JSON-encoded) instead of returning
    an HTTP response."""
    return {
        "error_code": code.value,
        "message": (message or "")[:500],
        "user_message": (
            user_message
            if user_message is not None
            else _USER_MESSAGES.get(
                code, "Something went wrong. Please try again."
            )
        ),
        "action": action if action is not None else _DEFAULT_ACTIONS.get(code),
        "details": details or {},
    }


# ── TICKER_DELISTED ───────────────────────────────────────────────────

# Locale-free on purpose: `strftime("%b")` follows the process locale, and this copy reaches users.
_MONTH_ABBR = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

# The two doors that refuse a confirmed delisting, and what each tells the user after
# "{T} was delisted from {EXCH} on {date}, ". Closed: a third door gets its own reviewed copy.
_DELISTED_COPY: Dict[str, str] = {
    # Both report doors (POST /research/generate, GET /stocks/{t}/report): refused BEFORE any
    # charge, and a report the user already has stays free to open.
    "report": (
        "so a new AI report can't be generated. You haven't been charged. "
        "Reports you already have stay available."
    ),
    # POST /alerts/price: nothing is created and nothing is charged.
    "price_alert": "so it has no live price to watch.",
}


def format_listing_day(day: date) -> str:
    """'Nov 9, 2026' — FMP's delistedDate is a US Eastern CALENDAR date, printed as it is: no
    time-zone conversion (it is a date, not an instant) and no locale."""
    return f"{_MONTH_ABBR[day.month - 1]} {day.day}, {day.year}"


def ticker_delisted_error(
    *,
    ticker: str,
    delisted_date: date,
    exchange: Optional[str],
    purpose: str,
) -> JSONResponse:
    """The 409 `TICKER_DELISTED` body for a CONFIRMED delisting (`purpose`: "report" or
    "price_alert"), with the per-request copy the owner approved on 2026-11-13:

        "ROKU was delisted from NASDAQ on Nov 9, 2026, so a new AI report can't be generated.
         You haven't been charged. Reports you already have stay available."
        "ROKU was delisted from NASDAQ on Nov 9, 2026, so it has no live price to watch."

    `details` are flat scalars (iOS `AnyCodable` reads String/Int/Double/Bool only): the
    exchange is "" when FMP's row names none, and the copy then drops "from …".
    """
    tail = _DELISTED_COPY.get(purpose)
    if tail is None:
        raise ValueError(f"ticker_delisted_error: unknown purpose {purpose!r}")
    exch = (exchange or "").strip()
    where = f" from {exch}" if exch else ""
    day = format_listing_day(delisted_date)
    refused = "no report generated, nothing charged" if purpose == "report" else "no alert created"
    return make_error_response(
        ErrorCode.TICKER_DELISTED,
        message=(
            f"{ticker} is a confirmed delisting ({exch or 'exchange not named'}, "
            f"{delisted_date.isoformat()}) — {refused}"
        ),
        user_message=f"{ticker} was delisted{where} on {day}, {tail}",
        details={
            "ticker": ticker,
            "delisted_date": delisted_date.isoformat(),
            "delisted_exchange": exch,
            "step": "delisted",
        },
    )


def auth_error(
    code: ErrorCode,
    *,
    message: str,
    user_message: Optional[str] = None,
    status_code: Optional[int] = None,
    details: Optional[Dict[str, Any]] = None,
) -> "HTTPException":
    """An `HTTPException` whose `detail` IS the structured error body.

    Auth rejections have to be raised (they happen inside a dependency, before the handler
    exists to return a response), and a raise normally lands in FastAPI's built-in handler,
    which renders `{"detail": ...}` — outside the `{error_code, message, user_message, action,
    details}` contract that iOS decodes (CLAUDE.md invariant #3).

    So: put the whole body in `detail` as a dict, and let the `HTTPException` handler registered
    in `app/main.py` pass a dict detail through verbatim. Every auth raise site is then one line
    and cannot drift from the contract.

    `WWW-Authenticate: Bearer` is attached to the 401s per RFC 6750.

    Imported here rather than at module top so this module stays cheap to import and free of a
    hard FastAPI dependency for the pure-body helpers above.
    """
    from fastapi import HTTPException  # local: keep module import cost low

    resolved_status = status_code or _DEFAULT_STATUS.get(code, 401)
    headers = {"WWW-Authenticate": "Bearer"} if resolved_status == 401 else None
    return HTTPException(
        status_code=resolved_status,
        detail=make_error_body(
            code, message=message, user_message=user_message, details=details
        ),
        headers=headers,
    )


# ── Classifier ────────────────────────────────────────────────────────


#: app/integrations/sec_edgar.py's exception classes, lower-cased (classify_exception).
_SEC_EDGAR_EXCEPTION_NAMES = frozenset({
    "secexception",
    "secratelimitexception",
    "secunavailableexception",
    "secconfigexception",
})


#: app/services/learn_weekly/errors.py — the module its classes must be DEFINED in to be matched.
_LEARN_ERRORS_MODULE = "app.services.learn_weekly.errors"
#: Its classes by EXACT name → code (status from `_DEFAULT_STATUS`). The bases map to the retryable 503:
#: raised as themselves they mean "the server could not complete it" (errors.py's docstring).
_LEARN_EXCEPTION_CODES: Dict[str, ErrorCode] = {
    "LearnNarratorNotFound": ErrorCode.LEARN_NARRATOR_NOT_FOUND,
    "LearnNarratorJobNotHeld": ErrorCode.LEARN_NARRATOR_JOB_NOT_HELD,
    "LearnNarratorRequestInvalid": ErrorCode.LEARN_NARRATOR_REQUEST_INVALID,
    "LearnNarratorAssetMismatch": ErrorCode.LEARN_NARRATOR_ASSET_MISMATCH,
    "LearnNarratorAssetMissing": ErrorCode.LEARN_NARRATOR_ASSET_MISSING,
    "LearnNarratorLedgerError": ErrorCode.LEARN_NARRATOR_LEDGER_ERROR,
    "LearnNarratorError": ErrorCode.LEARN_NARRATOR_LEDGER_ERROR,
    "LearnWeeklyError": ErrorCode.LEARN_NARRATOR_LEDGER_ERROR,
}


def _learn_exception_code(exc: BaseException) -> Optional[ErrorCode]:
    """The LEARN_NARRATOR_* code of a Learn weekly exception, else None.

    By NAME, like every branch of `classify_exception` (no import of the Learn package here), but along
    the MRO and only for classes defined in `_LEARN_ERRORS_MODULE`: the nearest Learn class in the
    hierarchy decides, so a subclass declared in any other module (`class WriterCapsReached(
    LearnWeeklyError)` in writer.py) gets its parent's code with no branch of its own, and a same-named
    class defined anywhere else is never mistaken for one of ours."""
    for klass in type(exc).__mro__:
        if klass.__module__ == _LEARN_ERRORS_MODULE:
            code = _LEARN_EXCEPTION_CODES.get(klass.__name__)
            if code is not None:
                return code
    return None


def degraded_error_code(reason: Optional[str]) -> ErrorCode:
    """The error code for a degraded report, by why it degraded.

    An unusable answer is not an outage: the model replied, and the very next call usually
    works. Every degrade used to read GEMINI_UNAVAILABLE, so a stray quote in one answer told
    the user the engine was down and put a provider outage that never happened on dashboards.
    """
    from app.services.report_degradation import BAD_ANSWER_REASONS

    if reason in BAD_ANSWER_REASONS:
        return ErrorCode.REPORT_GENERATION_FAILED
    return ErrorCode.GEMINI_UNAVAILABLE


def classify_exception(exc: BaseException) -> Tuple[ErrorCode, int]:
    """Inspect an exception and return (error_code, default http status).

    Detection is class-name + message-keyword based so we don't have to
    import `httpx` or `google.api_core` at module load. False positives
    (e.g. an FMP exception text mentioning "quota" mistakenly mapped to
    Gemini) are acceptable — the underlying message is still preserved
    in `details.underlying` for production debugging.
    """
    cls = type(exc).__name__.lower()
    cls_module = type(exc).__module__.lower()
    msg = str(exc).lower()

    # ── Learn weekly narrator API (app/services/learn_weekly/errors.py) ──────────
    # FIRST, ahead of every heuristic and even the profile check below: these are our own classes,
    # matched exactly along the MRO (`_learn_exception_code`), and their messages carry ids, stages and
    # upstream text — a "timeout" or "429" in one would otherwise be filed as an FMP outage, a
    # "profile" in a ValueError subclass as TICKER_NOT_FOUND, and anything else as
    # REPORT_GENERATION_FAILED, which the narrator worker would read as retryable.
    learn_code = _learn_exception_code(exc)
    if learn_code is not None:
        return learn_code, _DEFAULT_STATUS[learn_code]

    # ── Profile-not-found from collector / service ────────────────────
    if isinstance(exc, ValueError) and "profile" in msg:
        return ErrorCode.TICKER_NOT_FOUND, _DEFAULT_STATUS[ErrorCode.TICKER_NOT_FOUND]

    # ── Marketing ledger (app/services/marketing/run_service) ──────────────────────
    # Matched by NAME ahead of every heuristic below: these are our own classes, their
    # messages mention buckets and paths, and the generic tail would call them
    # REPORT_GENERATION_FAILED. Order matters — the specific subclasses first.
    if "marketingjudgenotenforced" in cls:
        # Ahead of the "marketingjudge" branch below, whose substring it contains.
        return ErrorCode.MARKETING_JUDGE_NOT_ENFORCED, _DEFAULT_STATUS[ErrorCode.MARKETING_JUDGE_NOT_ENFORCED]
    if "marketingassetmismatch" in cls:
        # The object was deleted and the row failed; the registered object is not there.
        return ErrorCode.MARKETING_ASSET_MISSING, _DEFAULT_STATUS[ErrorCode.MARKETING_ASSET_MISSING]
    if "marketingscriptnotready" in cls:
        return ErrorCode.MARKETING_SCRIPT_NOT_READY, _DEFAULT_STATUS[ErrorCode.MARKETING_SCRIPT_NOT_READY]
    if "marketingrunnotheld" in cls:
        return ErrorCode.MARKETING_RUN_NOT_HELD, _DEFAULT_STATUS[ErrorCode.MARKETING_RUN_NOT_HELD]
    if "marketingrequestinvalid" in cls:
        return ErrorCode.MARKETING_REQUEST_INVALID, _DEFAULT_STATUS[ErrorCode.MARKETING_REQUEST_INVALID]
    if "marketingassetmissinginstorage" in cls:
        return ErrorCode.MARKETING_ASSET_MISSING, _DEFAULT_STATUS[ErrorCode.MARKETING_ASSET_MISSING]
    if "marketingrunnotfound" in cls or "marketingassetnotfound" in cls:
        return ErrorCode.MARKETING_NOT_FOUND, _DEFAULT_STATUS[ErrorCode.MARKETING_NOT_FOUND]
    if "marketingtemplaterefused" in cls:
        # run_service.MarketingTemplateRefused (drop 2): a template script that fails its create_posts
        # re-check, or whose class was switched off. Ahead of "marketingrunerror" (its base class's
        # name is not a substring of it, but a future rename could make it one).
        return ErrorCode.MARKETING_TEMPLATE_REFUSED, _DEFAULT_STATUS[ErrorCode.MARKETING_TEMPLATE_REFUSED]
    if ("marketingnewsunavailable" in cls or "newstemplaterefused" in cls
            or (cls == "logorejected" and "marketing" in cls_module)):
        # Company Weekly's adapter / template / logo-header refusals (drop 2). They never cross the
        # API — the template build catches each one and falls down its chain — and are named here for
        # the classifier walk: "the script is not ready" is the honest answer if one ever did.
        return ErrorCode.MARKETING_SCRIPT_NOT_READY, _DEFAULT_STATUS[ErrorCode.MARKETING_SCRIPT_NOT_READY]
    if "marketingrunerror" in cls or (cls == "studioconflict" and "marketing" in cls_module):
        # StudioConflict (migration 222) is the laptop page's own answer; it never crosses the API.
        return ErrorCode.MARKETING_LEDGER_ERROR, _DEFAULT_STATUS[ErrorCode.MARKETING_LEDGER_ERROR]
    if "marketingpublishrefused" in cls:
        # outlet_base.MarketingPublishRefused: a post the publisher's own guard refused before any
        # platform call (a URL on X, two cashtags, over the length) — the same post can never pass.
        return ErrorCode.MARKETING_REQUEST_INVALID, _DEFAULT_STATUS[ErrorCode.MARKETING_REQUEST_INVALID]
    # ── News deep pages (app/services/news_cache_service.NewsPageUnavailable) ──────────
    # By NAME, ahead of the heuristics: its message names a cache read or write, and a
    # "timeout" in it would otherwise be filed as an FMP outage.
    if cls == "newspageunavailable":
        return ErrorCode.NEWS_UNAVAILABLE, _DEFAULT_STATUS[ErrorCode.NEWS_UNAVAILABLE]
    if "marketingjudge" in cls:
        # judge.MarketingJudgeUnavailable: the compliance judge answered with no usable verdict
        # (blocked / cut off / not JSON). A writer failure — the script is simply not ready; its
        # message may say "timeout", which the generic heuristics below would call FMP.
        return ErrorCode.MARKETING_SCRIPT_NOT_READY, _DEFAULT_STATUS[ErrorCode.MARKETING_SCRIPT_NOT_READY]

    # ── Telegram review bot (app/integrations/telegram.py) ────────────────────────
    # By NAME, up here with the other marketing classes and ahead of every heuristic: a 429's
    # message says "HTTP 429" (→ FMP_RATE_LIMITED below) and a timeout's says "timed out", and
    # neither is the market-data provider. A refused request (4xx) is permanent for that
    # request, so it is 502 rather than the retryable 503 — and so is a file too large to send by
    # URL (`TelegramFileTooLargeError`, refused before any request: its size will not shrink). The
    # shared pacer's `TelegramFloodControlActive` (a back-off still in force) stays 503: retry later.
    if cls.startswith("telegram"):
        if "requesterror" in cls or "notconfigured" in cls or "toolarge" in cls:
            return ErrorCode.MARKETING_REVIEW_BOT_UNAVAILABLE, 502
        return (
            ErrorCode.MARKETING_REVIEW_BOT_UNAVAILABLE,
            _DEFAULT_STATUS[ErrorCode.MARKETING_REVIEW_BOT_UNAVAILABLE],
        )

    # ── Marketing publisher platforms (app/integrations/x_api.py, bluesky.py, upload_post.py) ──
    # By NAME for the same reason as Telegram: a 429 or a timeout here is the social platform, not
    # FMP. A refusal (a definite 4xx, a bad credential, a missing setting, exhausted X credits) is
    # permanent for that request → 502; anything transient or of unknown outcome → 503.
    if cls.startswith(("xapi", "bluesky", "uploadpost")):
        if any(word in cls for word in ("refused", "auth", "notconfigured", "forbidden", "credits",
                                        "duplicate", "invalidswap", "expiredtoken", "plan", "quota",
                                        "notconnected", "reauth")):
            return ErrorCode.MARKETING_PUBLISHER_UNAVAILABLE, 502
        return (
            ErrorCode.MARKETING_PUBLISHER_UNAVAILABLE,
            _DEFAULT_STATUS[ErrorCode.MARKETING_PUBLISHER_UNAVAILABLE],
        )

    # ── Brave Search (app/integrations/brave_search.py — Ask Cay AI's web search and the
    # Updates Insights jump search) ──
    # By NAME, ahead of the heuristics: a 429's message says "HTTP 429" (→ FMP_RATE_LIMITED
    # below) and a timeout's says "timed out" (→ FMP_UNAVAILABLE), and neither is the
    # market-data provider. Chat's tool handler turns every Brave failure into a tool result and
    # the jump search into a skipped search, so none should reach a door; if one ever does,
    # chat's own retry-later code is the honest answer (no new ErrorCode, so no new iOS
    # `AppError` branch).
    if cls.startswith("bravesearch"):
        return ErrorCode.GEMINI_UNAVAILABLE, _DEFAULT_STATUS[ErrorCode.GEMINI_UNAVAILABLE]

    # ── Claude (app/integrations/anthropic_client.py — the second provider of the marketing and
    # Learn weekly writer/judge roles) ──
    # By NAME, ahead of the heuristics: a 429 says "status=429" and a timeout's class says
    # "Timeout" (→ FMP_UNAVAILABLE below), and neither is the market-data provider. The router
    # turns every Claude failure into the same call on Gemini, so none should reach a door; if one
    # does, it is the AI engine being unavailable (no new ErrorCode, so no new iOS branch).
    if cls.startswith("claude"):
        return ErrorCode.GEMINI_UNAVAILABLE, _DEFAULT_STATUS[ErrorCode.GEMINI_UNAVAILABLE]

    # ── SEC EDGAR (app/integrations/sec_edgar.py — the buyback check's filing facts) ──
    # By NAME, ahead of the heuristics: a throttle's message says "HTTP 429" (→ FMP_RATE_LIMITED
    # below, whose "try again in a minute" is wrong for a 10-minute circuit) and a timeout's
    # says "timed out". EXACT class names or the "secedgar" prefix only: a bare "sec" prefix
    # would also claim any Security… / Sector… class. The service degrades to FMP's figure,
    # so none should reach a door; if one does, it is a filing-data source being unavailable
    # (no new ErrorCode, so no new iOS `AppError` branch).
    if cls in _SEC_EDGAR_EXCEPTION_NAMES or cls.startswith("secedgar"):
        return ErrorCode.FMP_UNAVAILABLE, _DEFAULT_STATUS[ErrorCode.FMP_UNAVAILABLE]

    # ── Sign in with Apple REST API (app/integrations/apple_id.py — the account-deletion revoke) ──
    # By NAME, ahead of the heuristics: a 429/5xx message says "HTTP 503" and a timeout's says
    # "timed out" (→ FMP_* below), and neither is the market-data provider. The service turns
    # every one into a logged outcome — sign-in and deletion never fail on it — so none should
    # reach a door; if one does, it is our identity provider being unavailable, which the shipped
    # app already maps (`.authUnavailable`, no credential cleared). No new ErrorCode.
    if cls.startswith("appleid"):
        return ErrorCode.AUTH_UNAVAILABLE, _DEFAULT_STATUS[ErrorCode.AUTH_UNAVAILABLE]

    # ── Watchlist datastore unreadable (tracking_service) ─────────────
    # Checked BEFORE the generic heuristics below: a PostgREST read timeout
    # carries "timeout" in its message and would otherwise be mislabelled
    # FMP_UNAVAILABLE, which points the user (and the logs) at the wrong system.
    if "watchlistunavailable" in cls:
        return (
            ErrorCode.WATCHLIST_UNAVAILABLE,
            _DEFAULT_STATUS[ErrorCode.WATCHLIST_UNAVAILABLE],
        )

    # ── Portfolio Insights: the quote feed is down for share-based holdings ──
    # (portfolio_insights_service.PortfolioPricingUnavailableError). By NAME: its message
    # carries no "timeout"/"429" for the heuristics below, and without this it would be a
    # bare 500. It IS the market-data provider being unavailable, so the existing code (and
    # the existing iOS branch) is the honest answer — no new ErrorCode.
    if "portfoliopricingunavailable" in cls:
        return ErrorCode.FMP_UNAVAILABLE, _DEFAULT_STATUS[ErrorCode.FMP_UNAVAILABLE]
    # Its twin for a held FUND (portfolio_insights_service.PortfolioLookThroughUnavailableError,
    # a subclass of the one above, so every catch site of that one catches it too): the
    # fund's composition read is still running or failed, and without it the book is below
    # the minimum. A market-data read that did not finish — FMP_UNAVAILABLE, the app's
    # "Couldn't load · Retry" — never `200 null` ("add another ticker"). Matched by NAME:
    # the subclass's own name does not contain the parent's.
    if "portfoliolookthroughunavailable" in cls:
        return ErrorCode.FMP_UNAVAILABLE, _DEFAULT_STATUS[ErrorCode.FMP_UNAVAILABLE]

    # ── Degraded report (deep path refuses to deliver a Gemini-outage shell) ──
    # Matched by name before the Gemini block below: the exception is raised by our own
    # service layer, so neither its module nor its message contains "google"/"genai", and
    # without this it would fall through to a bare 500 — which on the paid research path
    # means the user sees "Something went wrong" instead of "you have not been charged".
    if "degradedreporterror" in cls:
        code = degraded_error_code(getattr(exc, "reason", None))
        return (code, _DEFAULT_STATUS[code])

    # ── Gemini per-call timeout (app.integrations.gemini.GeminiTimeoutError) ──
    # Matched by NAME, and placed BEFORE both the google/genai module test below and
    # the generic keyword heuristics at the bottom. The class is OURS, so cls_module
    # is "app.integrations.gemini" — it contains neither "google" nor "genai" and so
    # misses the block below. It would then fall all the way to `"timeout" in cls`
    # and answer FMP_UNAVAILABLE, i.e. tell the user "Our market data provider is
    # temporarily unavailable" when it was the AI engine that stalled. Same shape and
    # same reason as the watchlistunavailable / degradedreporterror guards above.
    # The image call's typed failures (`GeminiImageError` and its refused / unavailable
    # subclasses) are ours too, for the same reason: "geminiimageunavailableerror" would
    # otherwise reach the generic "unavailable" heuristics. Only the weekly cover art calls
    # it today and that never reaches a door, but a future caller gets the AI-engine code.
    if "geminitimeout" in cls or "geminiimage" in cls:
        return (
            ErrorCode.GEMINI_UNAVAILABLE,
            _DEFAULT_STATUS[ErrorCode.GEMINI_UNAVAILABLE],
        )
    # The pipeline ceiling (`research_service.ReportPipelineTimeoutError`). Ahead of the
    # generic `"timeout" in cls` heuristic, which would call it an FMP outage.
    if "reportpipelinetimeout" in cls:
        return ErrorCode.REPORT_TIMED_OUT, _DEFAULT_STATUS[ErrorCode.REPORT_TIMED_OUT]

    # ── Gemini / Google generative AI errors ──────────────────────────
    if (
        "google" in cls_module
        or "genai" in cls_module
        or "vertexai" in cls_module
    ):
        if "resourceexhausted" in cls or "quota" in msg or "429" in msg or "rate limit" in msg:
            return ErrorCode.GEMINI_QUOTA_EXCEEDED, _DEFAULT_STATUS[ErrorCode.GEMINI_QUOTA_EXCEEDED]
        return ErrorCode.GEMINI_UNAVAILABLE, _DEFAULT_STATUS[ErrorCode.GEMINI_UNAVAILABLE]

    # ── FMP entitlement refusal ───────────────────────────────────────
    # MUST precede the generic FMP block. `classify_exception` matches on substrings of
    # the class name, and "fmpnotentitledexception" does NOT contain "fmpexception"
    # ("fmp" + "notentitledexception"), so before this branch existed the exception missed
    # every FMP arm, missed the httpx arm (its module is app.integrations.fmp), missed
    # every message heuristic, and fell through to REPORT_GENERATION_FAILED — a 500-class
    # internal error for a permanent contractual condition. Same class of substring miss
    # already recorded for `geminitimeout` / `degradedreporterror`.
    if "fmpnotentitled" in cls:
        return ErrorCode.FMP_NOT_ENTITLED, _DEFAULT_STATUS[ErrorCode.FMP_NOT_ENTITLED]

    # ── CoinGecko typed exceptions (from app.integrations.coingecko) ──
    #
    # Ordered BEFORE the FMP block: `CoinGeckoRateLimitException` contains "ratelimit"
    # and would otherwise need the FMP branch not to claim it first. Range-exceeded maps
    # to DATA_INCOMPLETE, not to UNAVAILABLE — the plan's 2-year window is a permanent
    # fact, and telling a user to "try again shortly" for data that will never exist is
    # the same dishonesty as a fabricated zero.
    if "coingeckorangeexceeded" in cls:
        return ErrorCode.DATA_INCOMPLETE, _DEFAULT_STATUS[ErrorCode.DATA_INCOMPLETE]
    if "coingecko" in cls:
        if "ratelimit" in cls:
            return (
                ErrorCode.COINGECKO_RATE_LIMITED,
                _DEFAULT_STATUS[ErrorCode.COINGECKO_RATE_LIMITED],
            )
        return (
            ErrorCode.COINGECKO_UNAVAILABLE,
            _DEFAULT_STATUS[ErrorCode.COINGECKO_UNAVAILABLE],
        )

    # ── FMP typed exceptions (from app.integrations.fmp) ──────────────
    # `"fmpexception" in cls` is a SUBSTRING test on the class name, and it misses any
    # subclass whose name does not literally contain it: "fmppartialpageexception" is
    # "fmp" + "partialpageexception". That one subclasses FMPUnavailableException (a lost
    # page of a paginated fetch) and used to fall through to REPORT_GENERATION_FAILED, a
    # 500-class code, for a transient upstream page drop. Test the CLASS name prefix too.
    if (
        "fmpauthexception" in cls
        or "fmpratelimitexception" in cls
        or "fmpunavailableexception" in cls
        or "fmpexception" in cls
        or "fmppartialpage" in cls
    ):
        if "ratelimit" in cls:
            return ErrorCode.FMP_RATE_LIMITED, _DEFAULT_STATUS[ErrorCode.FMP_RATE_LIMITED]
        return ErrorCode.FMP_UNAVAILABLE, _DEFAULT_STATUS[ErrorCode.FMP_UNAVAILABLE]

    # ── httpx upstream errors (FMP) ───────────────────────────────────
    if "httpx" in cls_module or "httpstatus" in cls or "httperror" in cls:
        # FMP-specific 429 detection
        if "429" in msg or "rate limit" in msg or "too many requests" in msg:
            return ErrorCode.FMP_RATE_LIMITED, _DEFAULT_STATUS[ErrorCode.FMP_RATE_LIMITED]
        return ErrorCode.FMP_UNAVAILABLE, _DEFAULT_STATUS[ErrorCode.FMP_UNAVAILABLE]

    # ── Generic message-keyword heuristic ─────────────────────────────
    if "quota" in msg or "resource_exhausted" in msg:
        return ErrorCode.GEMINI_QUOTA_EXCEEDED, _DEFAULT_STATUS[ErrorCode.GEMINI_QUOTA_EXCEEDED]
    if "rate limit" in msg or "429" in msg:
        return ErrorCode.FMP_RATE_LIMITED, _DEFAULT_STATUS[ErrorCode.FMP_RATE_LIMITED]
    if "timeout" in cls or "timeout" in msg:
        return ErrorCode.FMP_UNAVAILABLE, _DEFAULT_STATUS[ErrorCode.FMP_UNAVAILABLE]

    return (
        ErrorCode.REPORT_GENERATION_FAILED,
        _DEFAULT_STATUS[ErrorCode.REPORT_GENERATION_FAILED],
    )


#: Error codes that mean "the AI engine failed". Their client-facing `message` /
#: `details.underlying` never carry the exception's own text: a provider error names the vendor
#: and the model ("GeminiQuotaError: Gemini quota circuit open", "models/gemini-2.5-flash is not
#: found…"), and these bodies reach the client verbatim — CLAUDE.md invariant 7 (the agent is
#: "Cay AI by Caydex"; never reveal Gemini/Google/the model). The full text stays in the server
#: log and Sentry, which every door writes before it answers.
_AI_ENGINE_CODES = frozenset({ErrorCode.GEMINI_UNAVAILABLE, ErrorCode.GEMINI_QUOTA_EXCEEDED})
#: Vendor and model names, for the text of every OTHER code (a stray mention in an unrelated
#: exception). `models/gemini-2.5-flash`, `GeminiTimeoutError`, `google.genai`, `Claude…`.
_AI_VENDOR_RE = re.compile(
    r"(?i)(?:models/)?(?:gemini|claude)[\w.\-]*|\b(?:google(?:\.genai)?|genai|vertex ?ai|anthropic|openai)\b"
)


def _ai_engine_summary(exc: BaseException, code: ErrorCode) -> str:
    """A vendor-free description of an AI-engine failure: kind + the HTTP status, if any."""
    cls = type(exc).__name__
    label = "AIEngineError" if _AI_VENDOR_RE.search(cls) or cls in ("ClientError", "ServerError", "APIError") else cls
    if code is ErrorCode.GEMINI_QUOTA_EXCEEDED:
        kind = "quota"
    elif "timeout" in cls.lower():
        kind = "timeout"
    else:
        kind = "unavailable"
    bits = []
    status_code = getattr(exc, "code", None)
    if isinstance(status_code, int) and not isinstance(status_code, bool):
        bits.append(str(status_code))
    status = getattr(exc, "status", None)
    if isinstance(status, str) and re.fullmatch(r"[A-Z_]{1,40}", status):
        bits.append(status)
    return f"{label}: {kind}" + (f" ({' '.join(bits)})" if bits else "")


def client_error_text(exc: BaseException, code: ErrorCode, *, limit: int) -> str:
    """`<Class>: <message>` for a client-facing error field: secrets redacted BEFORE truncating,
    no AI vendor or model name. An AI-engine code gets `_ai_engine_summary` (no upstream text)."""
    if code in _AI_ENGINE_CODES:
        return _ai_engine_summary(exc, code)[:limit]
    text = f"{type(exc).__name__}: {redact_secrets(exc)}"
    return _AI_VENDOR_RE.sub("ai-engine", text)[:limit]


def error_response_from_exception(
    exc: BaseException,
    *,
    ticker: Optional[str] = None,
    persona: Optional[str] = None,
    step: Optional[str] = None,
    extra_details: Optional[Dict[str, Any]] = None,
) -> JSONResponse:
    """Convenience wrapper: classify, build details, return JSONResponse.

    `step` records the pipeline phase that blew up — e.g. "collector",
    "stage_a", "agentic_research", "narratives". Carried in
    `details.step` so production logs and iOS error views can show
    exactly where in the pipeline it failed.
    """
    code, status_code = classify_exception(exc)
    # REDACT BEFORE TRUNCATING. `str(exc)` on an httpx error is
    # "Client error '403 Forbidden' for url 'https://…/search-symbol?query=AAPL&apikey=<key>'"
    # — FMP appends the key to the query string (`fmp.py`), and `_make_request` re-raises
    # the ORIGINAL exception for any status outside the four it types, so the raw object
    # reaches here and both fields below go straight into the client's JSON body (and, in
    # the twin builder, into `research_reports.error_message` in Supabase). The repo's
    # redaction stopped at the log/Sentry boundary. Slicing first would leave a usable key
    # prefix, so the order matters.
    # `client_error_text` also keeps every AI vendor / model name out of both fields
    # (invariant 7): an AI-engine code gets a vendor-free summary, never the provider's text.
    details: Dict[str, Any] = {
        "underlying": client_error_text(exc, code, limit=200),
    }
    if ticker is not None:
        details["ticker"] = ticker
    if persona is not None:
        details["persona"] = persona
    if step is not None:
        details["step"] = step
    if extra_details:
        details.update(extra_details)

    return make_error_response(
        code,
        status_code=status_code,
        message=client_error_text(exc, code, limit=300),
        details=details,
    )


# Codes that represent a KNOWN upstream / lookup failure worth surfacing to the
# user with an actionable message (as opposed to an unexpected internal error,
# which detail endpoints keep mapping to their own generic 502 so we don't
# mislabel it with report-pipeline copy).
_UPSTREAM_CODES = frozenset({
    ErrorCode.COINGECKO_RATE_LIMITED,
    ErrorCode.COINGECKO_UNAVAILABLE,
    ErrorCode.FMP_RATE_LIMITED,
    ErrorCode.FMP_UNAVAILABLE,
    ErrorCode.FMP_NOT_ENTITLED,
    ErrorCode.GEMINI_QUOTA_EXCEEDED,
    ErrorCode.GEMINI_UNAVAILABLE,
    ErrorCode.TICKER_NOT_FOUND,
    # A deeper news page that could not be read (`NewsPageUnavailable`): an expected,
    # retryable failure with its own message, never the generic detail fallback.
    ErrorCode.NEWS_UNAVAILABLE,
})


def news_error_response(exc: BaseException, *, ticker: str, step: str) -> JSONResponse:
    """The typed body for a failed `/{symbol}/news` route (ETF, crypto, index, commodity;
    stocks has its own `_detail_error_response`). Replaces a bare
    `HTTPException(500, "News service unavailable")`, which iOS could only show as a
    generic server error and could not retry by code (invariant #3).

    A classified upstream failure (FMP 429 / outage, NEWS_UNAVAILABLE) keeps its code and
    message and logs a WARNING; anything else logs its stack and answers its classified
    status with a news-specific `user_message` (the classifier's fallback code carries
    report copy).
    """
    known = upstream_error_response(exc, ticker=ticker, step=step)
    if known is not None:
        logger.warning("[news] %s failed for %s (upstream): %s: %s",
                       step, ticker, type(exc).__name__, exc)
        return known
    logger.error("[news] %s failed for %s (unexpected): %s: %s",
                 step, ticker, type(exc).__name__, exc, exc_info=True)
    _code, status_code = classify_exception(exc)
    body = error_body_from_exception(exc, ticker=ticker, step=step)
    body["user_message"] = "We couldn't load the news right now. Please try again."
    return JSONResponse(status_code=status_code, content=body)


def upstream_error_response(
    exc: BaseException,
    *,
    ticker: Optional[str] = None,
    step: Optional[str] = None,
    extra_details: Optional[Dict[str, Any]] = None,
) -> Optional[JSONResponse]:
    """Return a structured `JSONResponse` IFF `exc` classifies as a known
    upstream/lookup failure (FMP rate-limit/unavailable, Gemini, ticker-not-found);
    otherwise return ``None`` so the caller keeps its own generic fallback.

    This lets the detail endpoints (stocks/etfs/crypto/indices/commodities) honor
    the iOS `APIErrorResponse` contract — surfacing e.g. `FMP_RATE_LIMITED` +
    `retry_later` with an actionable message — instead of a bare
    `HTTPException(502, {"detail": ...})` that iOS can only render as a generic
    "Server error". Importing this (from `app.api.error_response`) keeps the
    endpoint layer free of any `app.integrations` import.
    """
    code, _status = classify_exception(exc)
    if code in _UPSTREAM_CODES:
        return error_response_from_exception(
            exc, ticker=ticker, step=step, extra_details=extra_details
        )
    return None


def error_body_from_exception(
    exc: BaseException,
    *,
    ticker: Optional[str] = None,
    persona: Optional[str] = None,
    step: Optional[str] = None,
    extra_details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Like `error_response_from_exception` but returns the dict
    body — used by `_run_research_task` to persist a structured
    error blob into `research_reports.error_message`."""
    code, _status = classify_exception(exc)
    # REDACT BEFORE TRUNCATING. `str(exc)` on an httpx error is
    # "Client error '403 Forbidden' for url 'https://…/search-symbol?query=AAPL&apikey=<key>'"
    # — FMP appends the key to the query string (`fmp.py`), and `_make_request` re-raises
    # the ORIGINAL exception for any status outside the four it types, so the raw object
    # reaches here and both fields below go straight into the client's JSON body (and, in
    # the twin builder, into `research_reports.error_message` in Supabase). The repo's
    # redaction stopped at the log/Sentry boundary. Slicing first would leave a usable key
    # prefix, so the order matters.
    # `client_error_text` also keeps every AI vendor / model name out of both fields
    # (invariant 7): an AI-engine code gets a vendor-free summary, never the provider's text.
    details: Dict[str, Any] = {
        "underlying": client_error_text(exc, code, limit=200),
    }
    if ticker is not None:
        details["ticker"] = ticker
    if persona is not None:
        details["persona"] = persona
    if step is not None:
        details["step"] = step
    if extra_details:
        details.update(extra_details)

    return make_error_body(
        code,
        message=client_error_text(exc, code, limit=300),
        details=details,
    )
