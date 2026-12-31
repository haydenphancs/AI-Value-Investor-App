"""
Deep Research Endpoints — aligned with Swift frontend API layer.

Endpoints (matching iOS APIEndpoint enum):
  POST   /research/generate                    → trigger report generation
  GET    /research/reports/{report_id}/status   → poll progress
  GET    /research/reports/{report_id}          → fetch completed report
  GET    /research/reports                      → list user's reports
  POST   /research/reports/{report_id}/rate     → rate a report
  DELETE /research/reports/{report_id}          → soft-delete
  GET    /research/personas                     → list active personas

iOS sends camelCase via .convertToSnakeCase encoder → backend receives snake_case.
Backend returns snake_case → iOS decodes via .convertFromSnakeCase decoder.
"""

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import Response
from supabase import Client
from typing import Annotated, Any, Awaitable, Callable, Dict, List, Optional, Tuple
import asyncio
import functools
import json
import logging
import time
import uuid
import weakref

from app.log_redaction import redact_secrets
from app.api.error_response import (
    ErrorCode,
    error_body_from_exception,
    make_error_body,
    make_error_response,
    ticker_delisted_error,
)
from app.database import get_supabase
from app.core.security import rate_limiter
from app.dependencies import (
    get_current_user,
    get_current_user_id,
    StandardRateLimit,
    UserIdRateLimitChecker,
)
from app.schemas.research import (
    GenerateResearchRequest,
    ResearchGenerationResponse,
    ResearchStatusResponse,
    ResearchReportDetail,
    ResearchReportListItem,
    RateReportRequest,
    TrendingAnalysisResponse,
)
from app.config import settings
from app.core.client_app_version import capture_client_app_version
from app.services.agents.persona_config import PERSONA_KEYS
from app.services.agents.ticker_report_data_collector import (
    patch_wall_street_consensus_live,
)
from app.services.credit_service import (
    refund_did_not_happen,
    ChargeRef,
    CreditService,
    CreditServiceUnavailable,
    charge_off_loop,
    report_charge_ref,
    settle_detached,
    settle_off_loop,
)
from app.services.entitlements import congress_holders_unlocked, normalize_tier
from app.services.listing_status_service import PAID_DOOR_WAIT, get_delisted_for_symbols
from app.services.notification_inbox_service import InvalidCursor, parse_cursor
from app.services.pdf_report_service import is_current_pdf_path
from app.services.report_congress_gate import gate_report_congress
from app.services.report_display_patches import apply_display_patches
from app.services.report_old_app_patches import hide_unknown_yield_capital_allocation
from app.services.report_degradation import DegradedReportError
from app.services.research_reconciliation_service import (
    REFUND_OUTCOME_COLUMN,
    claim_and_mark_failed,
    note_refund_outcome_column_missing,
    note_refund_outcome_column_present,
    record_refund_outcome,
    refund_confirmed_from_label,
    refund_outcome_column_available,
    refund_report_charge,
)
from app.services.ticker_report_cache import (
    current_close_cycle_start,
    patch_legacy_price_action,
)
from app.utils.supabase_async import sb_exec
from app.utils.supabase_errors import is_unknown_column_error

logger = logging.getLogger(__name__)

# Statuses whose credits are still owed back if the row leaves the pipeline. Mirrors
# `research_reconciliation_service._CLAIMABLE_STATUSES` — kept as its own name because the two
# answer different questions (that one is "can the sweep claim this?", this one is "does
# deleting this owe a refund?") and coupling them would tie a UI action to a sweeper detail.
_REFUNDABLE_ON_DELETE = ("pending", "processing", "failed")


def _outcome_name(refunded) -> str:
    """Label for a `refund_ledgered` result in a log line, whatever shape it arrived in."""
    if refunded is None:
        return "rpc_failed"
    return refunded.get("outcome", "unknown") if isinstance(refunded, dict) else "legacy_int"

# 🔒 ACCOUNT-ONLY. Every route on this router requires a real account.
#
# FMP's signed Order Form grants End-User Display Rights — Exhibit A's *Access-Restricted
# External Display* — so their market data may be shown only "through the Licensee's
# authenticated platform". Public External Display was declined (2026-09-04).
#
# Declared on the ROUTER so a route added tomorrow is authenticated by default; the per-route
# form relies on the author remembering, and the failure mode is a silent 200 with real prices.
router = APIRouter(dependencies=[Depends(get_current_user_id)])

# Strong references to in-flight report workers. See the `create_task` call in
# `generate_research_report` for why this is not optional.
_RESEARCH_TASKS: set["asyncio.Task"] = set()

_TASK_NAME = "research:"


def _reports_being_made() -> set[str]:
    """The ids of the reports a worker of this process is making right now."""
    return {t.get_name().removeprefix(_TASK_NAME) for t in _RESEARCH_TASKS if not t.done()}


# One lock per (user, ticker, analyst) while a request holds or waits for it: a weak map, so an
# idle pair costs nothing (`whale_service.whale_write_lock`).
_PAIR_LOCKS: "weakref.WeakValueDictionary[Tuple[str, str, str], asyncio.Lock]" = (
    weakref.WeakValueDictionary())


def _one_start_per_pair(route):
    """Let one user's requests for the same ticker and analyst through one after the other.

    "You already have this report" is read from stored rows, and a request stores its row only
    after the charge and a company lookup. Two taps that arrived together (both had waited for
    one token refresh) each found no row: 40 credits and no question for one report.
    """
    @functools.wraps(route)
    async def in_turn(request: GenerateResearchRequest, user: dict, *args, **kwargs):
        pair = (str(user["id"]), request.stock_id.upper(), request.investor_persona)
        lock = _PAIR_LOCKS.get(pair)
        if lock is None:
            lock = _PAIR_LOCKS[pair] = asyncio.Lock()
        async with lock:
            return await route(request, user, *args, **kwargs)

    return in_turn


# ── Trigger Endpoint ─────────────────────────────────────────────────────────


@router.post("/generate", response_model=ResearchGenerationResponse)
@_one_start_per_pair
async def generate_research_report(
    request: GenerateResearchRequest,
    user: dict = Depends(get_current_user),  # account-only: AI generation costs real money
    supabase: Client = Depends(get_supabase),
    _rate_limit=StandardRateLimit,
):
    """
    Trigger deep research report generation.
    Validates credits + persona, inserts a 'pending' DB row,
    launches an async background task, and returns immediately.
    A CONFIRMED delisting answers 409 `TICKER_DELISTED` before the cap read and any charge.
    """
    # Validate persona exists BEFORE charging — a bad persona key is
    # caller error and should never burn credits.
    #
    # Source of truth is the hardcoded PERSONA_KEYS registry — the same
    # set the research agent dispatches on. Don't gate on agent_personas
    # DB rows: that table is decorative metadata for the iOS persona
    # picker, can be empty in fresh environments, and /personas already
    # serves a hardcoded fallback when it is. Gating /generate on a DB
    # row that /personas papers over would silently break the whole
    # feature whenever the table is unseeded or grants drift.
    if request.investor_persona not in PERSONA_KEYS:
        return make_error_response(
            ErrorCode.INVALID_PERSONA,
            message=f"Unknown persona key: {request.investor_persona!r}",
            details={"persona": request.investor_persona},
        )

    # ── DELISTED (owner, 2026-11-13: "approve phase 2 too"): a NEW report on a confirmed
    #    delisting is refused BEFORE the per-user cap read and the precharge. This door charges
    #    on a cross-user reuse too, so the refusal covers reuse hits as well; reports the user
    #    already has are opened through /research/reports/{id} and stay free. A ticker that
    #    traded in the latest session costs nothing here; anything the check cannot decide
    #    within PAID_DOOR_WAIT is logged and proceeds exactly as before (fail open).
    delisted_ticker = request.stock_id.strip().upper()
    listing = (await get_delisted_for_symbols(
        [delisted_ticker], wait=PAID_DOOR_WAIT, purpose="POST /research/generate",
    )).get(delisted_ticker)
    if listing is not None:
        logger.info(
            "Research %s/%s refused before any charge for user=%s — a confirmed delisting (%s, %s)",
            delisted_ticker, request.investor_persona, user.get("id"), listing.exchange,
            listing.delisted_date.isoformat(),
        )
        return ticker_delisted_error(
            ticker=delisted_ticker, delisted_date=listing.delisted_date,
            exchange=listing.exchange, purpose="report",
        )

    # ── Per-user concurrency cap (pre-charge: a caller error like the persona
    #    check above, so it must NOT burn credits). At most
    #    MAX_CONCURRENT_REPORTS_PER_USER reports may be in flight
    #    (pending/processing) within the current close cycle — e.g. 4 personas
    #    on one ticker, or 1 persona on 4 tickers. The persona-neutral FMP
    #    collection cache (_INFLIGHT, keyed by ticker) keeps a same-ticker
    #    fan-out to ONE fetch, so this only bounds the count. Returns 409 (NOT
    #    429 — iOS swallows 429 bodies) so the cap user_message is surfaced.
    cap = settings.MAX_CONCURRENT_REPORTS_PER_USER
    cycle_start = current_close_cycle_start().isoformat()
    inflight = await sb_exec(
        supabase.table("research_reports")
        .select("id", count="exact")
        .eq("user_id", user["id"])
        .in_("status", ["pending", "processing"])
        .gte("created_at", cycle_start)
    )
    inflight_count = inflight.count or 0
    if inflight_count >= cap:
        return make_error_response(
            ErrorCode.TOO_MANY_CONCURRENT_REPORTS,
            status_code=409,
            user_message=(
                f"You can run up to {cap} analyses at once — "
                f"wait for one to finish, then try again."
            ),
            message=f"user {user['id']} has {inflight_count} reports in flight (cap {cap})",
            details={"in_flight": inflight_count, "max": cap},
        )

    # ── Global admission backstop (fast-fail under overload). Beyond the
    #    per-user cap above, bound the TOTAL reports in flight across ALL users
    #    in this close cycle so a multi-user burst can't pile unbounded agent
    #    runs onto the single event loop (protects request latency + RAM). Like
    #    the per-user cap this is pre-charge (no credits burned on rejection)
    #    and returns 409 (NOT 429) so the SYSTEM_BUSY user_message reaches iOS.
    #    The real pacing is the agent-run semaphore in research_service; this
    #    just sheds load past a safe backlog instead of accepting it.
    global_cap = settings.MAX_GLOBAL_INFLIGHT_REPORTS
    if global_cap > 0:
        global_inflight = await sb_exec(
            supabase.table("research_reports")
            .select("id", count="exact")
            .in_("status", ["pending", "processing"])
            .gte("created_at", cycle_start)
        )
        global_count = global_inflight.count or 0
        if global_count >= global_cap:
            return make_error_response(
                ErrorCode.SYSTEM_BUSY,
                status_code=409,
                message=(
                    f"global in-flight {global_count} >= cap {global_cap}"
                ),
                details={"in_flight": global_count, "max": global_cap},
            )

    # ── The same report again: ask first. The price of a second copy is unchanged; what was
    #    missing is telling the buyer that it would be a copy.
    if request.ask_if_repeat:
        from app.services.research_service import ResearchService

        repeat = await ResearchService().own_report_a_run_would_repeat(
            user["id"], request.stock_id, request.investor_persona,
            being_made=_reports_being_made())
        if repeat:
            logger.info(
                "Research %s/%s asked again by user=%s: a new run would repeat report %s (%s) — "
                "nothing charged, the app asks", request.stock_id, request.investor_persona,
                user["id"], repeat["id"], repeat["status"],
            )
            return ResearchGenerationResponse(
                report_id=repeat["id"], status=repeat["status"], estimated_seconds=None,
                is_repeat=True,
            )

    # Atomic credit charge via the unified gate (report cost =
    # CreditService.DEEP_RESEARCH_COST): reset-if-due + atomic check-and-debit + ledger,
    # one round-trip (migration 101). NULL → INSUFFICIENT_CREDITS (no row mutated, no
    # race window) → 402.
    credit_service = CreditService()
    ticker = request.stock_id.upper()

    # The report id is minted BEFORE the charge, because the charge is named by it.
    #
    # `report_charge_ref(ticker, new_report_id)` (`TICKER:{report_id}`) names exactly ONE
    # debit, and every refund site rebuilds it from the row (`refund_report_charge`). That
    # is what makes a replayed refund converge (`already_refunded`) instead of pairing with
    # an EARLIER report's debit on the same ticker — the bare ticker this used to charge
    # with did exactly that, so the compensation below, the insert-failure refund and the
    # sweep could each pay out a second time from a sibling. It is also the only thing
    # that lets the insert-failure claim below name the row THIS call tried to create; see
    # the comment on that claim. `research_reports.id` is `uuid DEFAULT gen_random_uuid()`,
    # so supplying it is a no-op for every other path.
    new_report_id = str(uuid.uuid4())
    charge_ref = report_charge_ref(ticker, new_report_id)

    # Every caller here holds an account now, so the credit charge is unconditional.
    #
    # This replaced a guest branch that claimed against `guest_report_budget` (migration 106),
    # keyed on `identity_key(user, x_guest_id)` — a UUID5 of a header the CLIENT supplies. A
    # caller rotating `X-Guest-Id` got a fresh monthly allowance on every request, so the single
    # most expensive operation in the product (~17 Gemini + ~20 FMP calls) was effectively
    # unmetered, with no per-IP limit behind it. Requiring an account replaces that with the
    # credit system, which is FK-bound to a real `public.users` row and cannot be rotated.
    #
    # A free account is seeded 50 credits against a 20-credit report, so a signed-up user gets
    # 2/month where a guest previously got 1.
    #
    # Off the loop: `precharge` is a sync Supabase RPC (CLAUDE.md invariant #6). The lambda
    # keeps the literal call — the reason-coverage scanner reads it. `charge_off_loop` also
    # refunds a charge that lands after a deploy cancelled this wait (no row exists yet, so
    # nothing else ever could).
    def _hand_back_abandoned_charge(balance, exc):
        if exc is None and balance is None:
            return None                                   # insufficient: nothing debited
        if exc is None:
            return credit_service.refund_ledgered(
                user["id"], CreditService.DEEP_RESEARCH_COST,
                reason="report_refund", ref_id=charge_ref,
            )
        return credit_service.refund_ledgered(
            user["id"], CreditService.DEEP_RESEARCH_COST,
            reason="report_precharge_unconfirmed", ref_id=charge_ref, quiet_no_match=True,
        )

    try:
        new_remaining = await charge_off_loop(
            lambda: credit_service.precharge(
                user["id"], CreditService.DEEP_RESEARCH_COST,
                reason="report_charge", ref_id=charge_ref,
            ),
            on_abandoned=_hand_back_abandoned_charge,
            what=f"report_charge {charge_ref}",
        )
    except CreditServiceUnavailable:
        # Transient Supabase/RPC failure — retryable SYSTEM_BUSY (409), never
        # INSUFFICIENT_CREDITS: a DB blip must not tell a paying user they're broke.
        #
        # ⚠️ A transport failure is NOT proof the debit did not commit (a 520 is "the edge
        # could not parse what the origin said"), and there is no row yet for the sweep to
        # find — so a committed-but-lost charge used to cost the user 20 credits for good.
        # Compensate NOW on the same unique ref, as chat does: `refunded` if the debit
        # landed, a quiet `no_matching_debit` if it never did. Safe ONLY because the ref
        # names this one debit: on the old shared ticker ref this refund would have reversed
        # an earlier DELIVERED report's debit and minted 20 credits.
        await settle_off_loop(
            lambda: credit_service.refund_ledgered(
                user["id"], CreditService.DEEP_RESEARCH_COST,
                reason="report_precharge_unconfirmed", ref_id=charge_ref,
                quiet_no_match=True,
            ),
            what=f"report_precharge_unconfirmed {charge_ref}",
        )
        return make_error_response(
            ErrorCode.SYSTEM_BUSY,
            status_code=409,
            message="spend_credits RPC unavailable (transient)",
            details={"user_id": user["id"], "step": "credit_charge",
                     "charge_ref": str(charge_ref)},
        )
    if new_remaining is None:
        return make_error_response(
            ErrorCode.INSUFFICIENT_CREDITS,
            message=(
                f"User has fewer than {CreditService.DEEP_RESEARCH_COST} "
                f"credits remaining"
            ),
            details={
                "user_id": user["id"],
                "required": CreditService.DEEP_RESEARCH_COST,
            },
        )

    # From here until the worker owns the report, THIS frame owns the 20-credit charge: any
    # exit that does not hand it to the worker (or refund it in the insert-failure branch)
    # must give it back. `charge_owned` flips False at exactly those two hand-offs.
    charge_owned = True
    try:
        # Resolve company name + industry from FMP (non-blocking best-effort).
        # Industry is surfaced on the Reports list card ("TSLA • Automotive").
        company_name = ticker
        industry: Optional[str] = None
        try:
            from app.integrations.fmp import get_fmp_client
            fmp = get_fmp_client()
            profile = await fmp.get_company_profile(ticker)
            if profile:
                company_name = profile.get("companyName", ticker)
                industry = profile.get("industry") or profile.get("sector")
        except Exception as e:
            # Cosmetic only (the card's name + industry); the report itself re-fetches.
            logger.warning(
                "research generate: profile lookup failed for %s (%s: %s) — inserting with "
                "the ticker as the name", ticker, type(e).__name__, e,
            )

        # Insert pending report row. credits_charged stamps how much we
        # debited so a future tier change can't lose track of historical
        # billing; is_refunded starts False and is flipped by
        # _run_research_task on failure. The id is the one the charge is named by.
        report_data = {
            "id": new_report_id,
            "user_id": user["id"],
            "ticker": ticker,
            "company_name": company_name,
            "industry": industry,
            "investor_persona": request.investor_persona,
            "status": "pending",
            "progress": 0,
            "current_step": "Initializing research...",
            "credits_charged": CreditService.DEEP_RESEARCH_COST,
            "is_refunded": False,
        }

        try:
            result = await sb_exec(supabase.table("research_reports").insert(report_data))
            insert_ok = bool(result.data)
        except Exception as e:
            # supabase-py raises APIError on a non-2xx insert (RLS / constraint / PostgREST blip)
            # instead of returning empty .data — treat "insert raised" IDENTICALLY to "no rows" so
            # the refund backstop below fires (otherwise the precharge leaks with no research_reports
            # row for the reconciliation sweep to recover, and the raw exception breaks the contract).
            logger.error(
                "research_reports insert raised for %s: %s: %s",
                ticker, type(e).__name__, e, exc_info=True,
            )
            result = None
            insert_ok = False
        if not insert_ok:
            # DB insert failed AFTER we charged credits — refund so the user isn't out the
            # charged credits for a row that never existed.
            #
            # ⚠️ "the row never existed" IS NOT SAFE TO ASSUME, and assuming it double-refunded.
            # `insert` raising says nothing about whether Postgres committed: a Cloudflare edge 520
            # or a read timeout after the commit lands here with the row PRESENT (status='pending',
            # is_refunded=False, credits_charged=20) — which matches every filter the reconciliation
            # sweep uses. The sweep then wins its own per-row claim, knows nothing about this
            # refund, and issues a SECOND one.
            #
            # So arm the SAME at-most-once guard the sweep uses before refunding. If a row did
            # commit, this claim wins it (is_refunded=True) and the sweep can never touch it; if no
            # row exists the claim matches nothing and we refund directly, as before. Either branch
            # refunds exactly once.
            #
            # ⚠️ THE CLAIM MUST NAME THIS ROW BY ID. It used to select on
            # (user_id, ticker, investor_persona, is_refunded=False, status∈pending/processing,
            # created_at >= cycle_start) — which has no way to distinguish the row this call tried
            # to create from any OTHER live report the same user already has for the same
            # (ticker, persona). Nothing forbids that: the client caps only the NUMBER of
            # concurrent generations (4) and there is no uniqueness constraint, so tapping Generate
            # twice for ORCL/Quality — or the Retry path, which regenerates the same pair — leaves
            # two in-flight rows. A failed second insert then claimed the FIRST, HEALTHY row:
            # marked it failed + is_refunded, so its worker's conditional completion write became a
            # no-op and the report was silently dropped. And because the refund below pays exactly
            # one DEEP_RESEARCH_COST regardless of how many rows the UPDATE matched, a two-row match
            # returned 20 of the 40 charged. Net: 40 spent, 20 back, zero reports.
            def _claim_orphan():
                return (
                    supabase.table("research_reports")
                    .update({"status": "failed", "is_refunded": True})
                    .eq("id", new_report_id)
                    .eq("user_id", user["id"])
                    .eq("is_refunded", False)
                    .in_("status", ["pending", "processing"])
                    .execute()
                )

            try:
                orphan = await asyncio.to_thread(_claim_orphan)
                claimed_orphan = bool(getattr(orphan, "data", None))
            except Exception as e:
                # The claim RAISED, so the row's state is unknown: no row (the insert never
                # committed — the likeliest case), a row this claim DID claim before its reply
                # was lost, or a committed row it did not. Refund NOW in all three: deferring
                # to the sweep leaks in the first two (no row to sweep; a claimed row the sweep
                # skips forever). Safe because the ref is per-report: if the sweep later claims
                # a committed row and refunds it too, that refund answers already_refunded.
                logger.warning(
                    "research_reports orphan claim failed for %s (user=%s, report=%s): %s: %s "
                    "— refunding now; a later sweep refund of the same charge converges",
                    ticker, user["id"], new_report_id, type(e).__name__, e,
                )
                claimed_orphan = False
            if claimed_orphan:
                logger.warning(
                    "research_reports insert reported failure for %s (user=%s) but a row HAD "
                    "committed — claimed it for refund so the reconciliation sweep cannot refund "
                    "it a second time",
                    ticker, user["id"],
                )

            # If the best-effort refund ALSO fails we log a greppable REFUND LEAK marker with
            # everything a human needs to correct it manually (mirrors claim_and_mark_failed's).
            # Plain per-report ref, never the legacy fallback: charged in THIS request.
            # `settle_off_loop` finishes it even if this wait is cancelled, so the frame stops
            # owning the charge before awaiting.
            def _refund_and_stamp():
                outcome = credit_service.refund_ledgered(
                    user["id"], CreditService.DEEP_RESEARCH_COST,
                    reason="report_refund", ref_id=charge_ref,
                )
                # What the refund DID (migration 195), in the refund's own worker thread and
                # after EVERY refund here, not only a claimed orphan: with no committed row the
                # UPDATE matches nothing, but a claim that committed with its reply lost reads
                # `claimed_orphan=False` too — skipping it would leave that card "Refund
                # pending" for good. Best-effort; never raises.
                record_refund_outcome(supabase, new_report_id, outcome, user_id=user["id"])
                return outcome

            charge_owned = False
            refunded = await settle_off_loop(
                _refund_and_stamp, what=f"report_refund {charge_ref}",
            )
            # `None` is a transport fault; a business no-op arrives as an outcome. Both leave the
            # user charged, so both belong on this line — checking only `is None` missed the
            # no-op entirely, which is the case migration 142 exists to surface.
            if refund_did_not_happen(refunded):
                logger.error(
                    "REFUND LEAK: charged %s credits to user=%s for %s (ref_id=%s) but the "
                    "research_reports insert AND the refund both failed (outcome=%s) — no row "
                    "for the reconciliation sweep to catch; manual credit correction needed",
                    CreditService.DEEP_RESEARCH_COST, user["id"], ticker, charge_ref,
                    _outcome_name(refunded),
                )
            return make_error_response(
                ErrorCode.REPORT_GENERATION_FAILED,
                message="Failed to insert research_reports row",
                details={"ticker": ticker, "step": "db_insert"},
            )

        report = result.data[0]

        # Launch the worker. The handle is RETAINED in a module-level set until the task
        # finishes: `asyncio.create_task` keeps only a WEAK reference, so an untracked
        # task can be garbage-collected mid-execution — the documented CPython caveat that
        # `main.py` calls out for the lifespan loops and that `stocks.py` already solves
        # this exact way for the pre-warm. It matters more here than anywhere else in the
        # app: this task owns a report the user has ALREADY been charged 20 credits for,
        # and if it vanishes before `_on_started` stamps `processing_started_at` the row
        # sits `pending` with a NULL start time, which the reconciliation sweep will not
        # touch until `RECON_QUEUE_ABANDONED_THRESHOLD_SECONDS` (~3.2h) has passed.
        task = asyncio.create_task(
            _run_research_task(
                report["id"], ticker, request.investor_persona, user["id"]
            ),
            name=f"{_TASK_NAME}{report['id']}",
        )
        _RESEARCH_TASKS.add(task)
        charge_owned = False  # the worker (and the sweep behind it) owns the charge now
        task.add_done_callback(_RESEARCH_TASKS.discard)

        return ResearchGenerationResponse(
            report_id=report["id"],
            status="pending",
            estimated_seconds=90,
            poll_url=f"/api/v1/research/reports/{report['id']}/status",
        )
    except BaseException as e:
        # An exit between the charge and a hand-off. Safe even if the insert committed: the
        # sweep's later refund of that row answers already_refunded on the per-report ref.
        if charge_owned:
            def _hand_back():
                return credit_service.refund_ledgered(
                    user["id"], CreditService.DEEP_RESEARCH_COST,
                    reason="report_refund", ref_id=charge_ref,
                )

            if isinstance(e, Exception):
                logger.error(
                    "research generate: %s after charging user=%s for %s (%s) — handing the "
                    "charge back", type(e).__name__, user["id"], ticker, charge_ref,
                )
                refunded = await settle_off_loop(_hand_back, what=f"report_refund {charge_ref}")
                if refund_did_not_happen(refunded):
                    logger.error(
                        "REFUND LEAK: user=%s charged %s credits for %s (ref_id=%s); the "
                        "request failed before its report row was handed to a worker and the "
                        "refund did not happen (outcome=%s) — manual credit correction needed",
                        user["id"], CreditService.DEEP_RESEARCH_COST, ticker, charge_ref,
                        _outcome_name(refunded),
                    )
            else:
                # Cancelled (a deploy's graceful-shutdown deadline) — this frame cannot
                # await, so the refund runs detached and the lifespan drains it.
                logger.warning(
                    "research generate: cancelled after charging user=%s for %s (%s) — "
                    "refunding detached", user["id"], ticker, charge_ref,
                )
                settle_detached(_hand_back, what=f"report_refund {charge_ref}")
        raise


# ── Status Polling ───────────────────────────────────────────────────────────


@router.get("/reports/{report_id}/status", response_model=ResearchStatusResponse)
async def get_research_status(
    report_id: str,
    user: dict = Depends(get_current_user),  # account-only: AI generation costs real money
    supabase: Client = Depends(get_supabase),
):
    """Poll report generation status (frontend calls every ~3s).

    `error_message` may be either a plain string (legacy rows) or a
    JSON-encoded structured error blob written by `_run_research_task`.
    We split it into `error_code` + a human `error_message` here so iOS
    sees a stable contract even though the DB column is a single TEXT.
    """
    result = supabase.table("research_reports").select(
        "id, status, progress, current_step, error_message, estimated_time_remaining"
    ).eq("id", report_id).eq("user_id", user["id"]).maybe_single().execute()

    if not result or not result.data:
        raise HTTPException(status_code=404, detail="Report not found")

    raw_error = result.data.get("error_message")
    error_code, human_error = _split_structured_error(raw_error)

    return ResearchStatusResponse(
        report_id=result.data["id"],
        status=result.data["status"],
        progress=result.data.get("progress", 0),
        current_step=result.data.get("current_step"),
        error_message=human_error,
        error_code=error_code,
        estimated_time_remaining=result.data.get("estimated_time_remaining"),
    )


def _split_structured_error(
    raw: Optional[str],
) -> Tuple[Optional[str], Optional[str]]:
    """Decode `error_message` into (error_code, human_message).

    Phase 3 stores failures as JSON like
    `{"error_code": "...", "user_message": "..."}` so iOS gets a
    machine-readable code without needing a new DB column. Legacy rows
    that pre-date this change are plain strings — we pass them through
    as `(None, raw)` so the iOS UI keeps showing whatever was recorded.
    """
    if not raw:
        return None, None
    if not isinstance(raw, str):
        return None, redact_secrets(raw)
    stripped = raw.strip()
    # A plain-string row is served VERBATIM to the phone. Every writer redacts now, but
    # rows written before that did not, and this is the last hop before the client.
    if not stripped.startswith("{"):
        return None, redact_secrets(raw)
    try:
        parsed = json.loads(stripped)
    except (json.JSONDecodeError, ValueError):
        return None, redact_secrets(raw)
    if not isinstance(parsed, dict):
        return None, redact_secrets(raw)
    code = parsed.get("error_code")
    msg = (
        parsed.get("user_message")
        or parsed.get("message")
        or raw
    )
    return (
        code if isinstance(code, str) else None,
        redact_secrets(msg if isinstance(msg, str) else raw),
    )


# ── Full Report Retrieval ────────────────────────────────────────────────────


@router.get("/reports/{report_id}", response_model=ResearchReportDetail)
async def get_research_report(
    report_id: str,
    user: dict = Depends(get_current_user),  # account-only: AI generation costs real money
    supabase: Client = Depends(get_supabase),
):
    """Fetch the full research report. RLS enforced via user_id check."""
    result = supabase.table("research_reports").select("*").eq(
        "id", report_id
    ).eq("user_id", user["id"]).maybe_single().execute()

    if not result or not result.data:
        raise HTTPException(status_code=404, detail="Report not found")

    row = result.data
    # Inject stock_id = ticker so iOS ResearchReportDetail.stockId resolves.
    row["stock_id"] = row["ticker"]
    # And guarantee company_name. The insert path defaults it to the ticker
    # (`generate_research` above), but the column is nullable and rows written by any other
    # path — a backfill, a migration, a manual fix — need not carry it. Swift declares
    # `companyName: String` NON-optional, so a null is a decode failure on the screen the user
    # just paid 20 credits to reach. Both fields are `str` (required) on the response model, so
    # a miss here surfaces as our own 500 rather than as a crash on a device we cannot see.
    row["company_name"] = row.get("company_name") or row["ticker"]

    return row


# ── Ticker Report Data for completed research ────────────────────────────────


@router.get("/reports/{report_id}/ticker-report")
async def get_research_ticker_report(
    report_id: str,
    user: dict = Depends(get_current_user),  # account-only: AI generation costs real money
    supabase: Client = Depends(get_supabase),
    # Records X-App-Version: a plan without Congress on an app before 1.06 gets no Hidden
    # Market Signals card (`report_congress_gate`, `REPORT_CONGRESS_LOCK_MIN_APP_VERSION`).
    _app_version: None = Depends(capture_client_app_version),
):
    """
    Get the full TickerReportResponse data from a completed research report.
    This endpoint returns the same JSON shape as GET /stocks/{ticker}/report,
    enabling the iOS app to display it in TickerReportView.

    Errors return the structured `APIErrorResponse` shape so iOS can
    distinguish "still generating" (REPORT_NOT_READY → poll again)
    from "doesn't exist" (REPORT_NOT_FOUND).
    """
    # Off the event loop: the Supabase SDK is sync (CLAUDE.md invariant 6). Same query, same
    # answers; a raised read still propagates exactly as before.
    result = await sb_exec(
        supabase.table("research_reports").select(
            "id, status, ticker, ticker_report_data"
        ).eq("id", report_id).eq("user_id", user["id"]).maybe_single()
    )

    if not result or not result.data:
        return make_error_response(
            ErrorCode.REPORT_NOT_FOUND,
            message=f"No research_reports row for id={report_id}",
            details={"report_id": report_id},
        )

    if result.data["status"] != "completed":
        return make_error_response(
            ErrorCode.REPORT_NOT_READY,
            message=f"Report status={result.data['status']!r}",
            details={
                "report_id": report_id,
                "status": result.data["status"],
            },
        )

    ticker_report = result.data.get("ticker_report_data")
    if not ticker_report:
        return make_error_response(
            ErrorCode.DATA_INCOMPLETE,
            message="ticker_report_data column was empty for completed report",
            details={"report_id": report_id, "step": "db_lookup"},
        )

    # Overlay live Wall Street Consensus so saved reports match what
    # `/stocks/{ticker}/analyst-analysis` and `/stocks/{ticker}/holders`
    # are showing right now. Best-effort: silently no-ops on FMP /
    # service failure.
    ticker = result.data.get("ticker") or ""
    if ticker:
        ticker_report = await patch_wall_street_consensus_live(
            ticker_report, ticker,
        )
    # Before 1.05 a capital block whose yields are unknown is not sent (the app would print its
    # placeholders as "Fair" / "Low" beside 0.00%), as the report door does
    # (`ticker_report._for_caller`). A copy only when it changes something (2026-12-24).
    ticker_report = hide_unknown_yield_capital_allocation(ticker_report)
    # The read-time display patches, as the report door (`ticker_report._for_caller`) and the
    # PDF (`build_context`) apply them: one stored report, one set of segment names and factor
    # severities on every surface. A copy; the stored row is never touched.
    payload = apply_display_patches(patch_legacy_price_action(ticker_report))

    # Type-check what we are about to serve, but DO NOT withhold it.
    #
    # This is the user's own paid report and the DEEP pipeline never validated it
    # before storing, so a drift here is our bug, not theirs. Answering
    # DATA_INCOMPLETE would be actively harmful: iOS lists that code among the three
    # "the report genuinely isn't there" outcomes it is allowed to fall through on,
    # and the fall-through is the BILLABLE regeneration — so a schema regression would
    # quietly re-charge 20 credits every time an affected report was opened. Log it
    # loudly instead (this is the only signal that deep-path output has drifted) and
    # serve the payload, exactly as before.
    _validation_probe(payload, ticker, report_id)
    if not isinstance(payload, dict):
        # Only a dict can be gated (and decoded): a corrupt row is answered like an empty one.
        logger.error(
            "STORED REPORT NOT AN OBJECT: report_id=%s ticker=%s ticker_report_data is a %s "
            "for user=%s", report_id, ticker, type(payload).__name__, user["id"],
        )
        return make_error_response(
            ErrorCode.DATA_INCOMPLETE,
            message="ticker_report_data is not a JSON object",
            details={"report_id": report_id, "step": "db_lookup"},
        )
    # The caller's CURRENT plan decides the Congress block (owner 2026-12-21, "Gate it like
    # Holders"): the row keeps the full report, this copy is the caller's. The app draws it, so
    # `for_app`: before 1.06 a locked copy carries no Hidden Market Signals card at all.
    return gate_report_congress(payload, user.get("tier"), user_id=user["id"], for_app=True)


def _validation_probe(payload: Any, ticker: str, report_id: str) -> None:
    """Log (never raise, never withhold) when a stored report no longer matches the
    response contract. Pure observability for the one path that serves raw JSONB."""
    try:
        from pydantic import ValidationError

        from app.schemas.ticker_report import TickerReportResponse

        try:
            TickerReportResponse(**payload)
        except ValidationError as ve:
            logger.error(
                "STORED REPORT SCHEMA DRIFT: report_id=%s ticker=%s has %d field(s) that "
                "no longer satisfy TickerReportResponse — iOS decodes this shape "
                "all-or-nothing, so the report screen will fail to render: %s",
                report_id, ticker, ve.error_count(), ve,
            )
    except Exception as e:   # the probe must never affect the response
        logger.debug(
            "validation probe skipped for %s: %s: %s", report_id, type(e).__name__, e,
        )


# ── Detailed-Analysis PDF ────────────────────────────────────────────────────
#
# One stored file per report, rendered by ONE leader at a time (`_pdf_single_flight`) in the
# shared two-thread render pool (`pdf_report_service._render_executor`), at the current
# `PDF_RENDER_VERSION` (`stored_pdf_path`); a file at an older version's key is re-rendered on
# its next open. A plan without Congress gets a copy rendered on request, never stored.

# Per-user ceilings on the two PDF answers that can start a render. Both answer the API error
# contract (a SYSTEM_BUSY body with `Retry-After`), never FastAPI's bare `{"detail": "..."}`.
# iOS reads any 429 as "wait a minute" (`APIError.rateLimited`) and never regenerates on it.
_PDF_RATE_WINDOW_SECONDS = 60
_PDF_REGENERATE_MAX_PER_WINDOW = 6
_PDF_LOCKED_RENDER_MAX_PER_WINDOW = 12
_PDF_RATE_USER_MESSAGE = (
    "You've asked for this PDF many times in a row. Please wait a minute and try again."
)


def _pdf_rate_limited(route: str, user_id: Any, max_requests: int, window_seconds: int) -> HTTPException:
    logger.warning(
        "Report PDF %s rate-limited for user=%s (more than %d in %d s) — answering 429",
        route, user_id, max_requests, window_seconds,
    )
    return HTTPException(
        status_code=429,
        detail=make_error_body(
            ErrorCode.SYSTEM_BUSY,
            message=f"Too many report PDF requests ({route})",
            user_message=_PDF_RATE_USER_MESSAGE,
            details={"route": route},
        ),
        headers={"Retry-After": str(window_seconds)},
    )


class _PdfRegenerateRateLimit(UserIdRateLimitChecker):
    """`POST .../pdf/regenerate` renders and uploads a FULL PDF on every call that is not
    joined to one in flight: at most `_PDF_REGENERATE_MAX_PER_WINDOW` per user per window."""

    async def __call__(  # type: ignore[override]
        self,
        user_id: str = Depends(get_current_user_id),
    ) -> None:
        try:
            await super().__call__(user_id=user_id)
        except HTTPException as e:
            if e.status_code != 429:
                raise
            raise _pdf_rate_limited(
                "regenerate", user_id, self.max_requests, self.window_seconds,
            ) from e


class _LockedPdfRenderRateLimit:
    """`GET .../pdf` renders a plan WITHOUT Congress its copy on request (never stored): at most
    `_PDF_LOCKED_RENDER_MAX_PER_WINDOW` per user per window. A plan with Congress is served its
    stored file and never counted. Reads the same `get_current_user` the route does (FastAPI
    resolves it once per request)."""

    def __init__(self, bucket: str, max_requests: int, window_seconds: int):
        self.bucket = bucket
        self.max_requests = max_requests
        self.window_seconds = window_seconds

    async def __call__(self, user: dict = Depends(get_current_user)) -> None:
        if congress_holders_unlocked(user.get("tier")):
            return
        key = f"{self.bucket}:{user['id']}"
        if not rate_limiter.is_allowed(key, self.max_requests, self.window_seconds):
            raise _pdf_rate_limited(
                "locked_render", user["id"], self.max_requests, self.window_seconds,
            )


_PDF_REGENERATE_RATE_LIMIT = _PdfRegenerateRateLimit(
    "report_pdf_regenerate", _PDF_REGENERATE_MAX_PER_WINDOW, _PDF_RATE_WINDOW_SECONDS,
)
_PDF_LOCKED_RENDER_RATE_LIMIT = _LockedPdfRenderRateLimit(
    "report_pdf_locked_render", _PDF_LOCKED_RENDER_MAX_PER_WINDOW, _PDF_RATE_WINDOW_SECONDS,
)


# Postgres `invalid_text_representation`: what PostgREST answers for a non-uuid `id` filter.
_PG_INVALID_TEXT = "22P02"


def _canonical_report_id(report_id: Any) -> Any:
    """The URL's report id in the one spelling the server issues (`str(uuid.uuid4())`: lower
    case, hyphenated). Postgres matches a uuid in any casing, but the stored key
    (`stored_pdf_path`), the stale check and the single-flight key compare STRINGS: an
    upper-case request for a lower-case report read as stale and re-rendered on every open.
    Anything that does not parse is returned as given (the row read then names no row)."""
    if not isinstance(report_id, str):
        return report_id
    try:
        return str(uuid.UUID(report_id))
    except ValueError:
        return report_id


def _typed_pdf_errors(step: str) -> Callable:
    """An unexpected exception in a PDF route — a Supabase read that raised (the SDK's
    APIError, a dropped connection) — answers the API error contract instead of the generic
    `{"detail": ...}` 500: SYSTEM_BUSY (409, retry later) in the PDF's own words. Never
    DATA_INCOMPLETE: the app regenerates on that, and a database blip must not start a render.
    An HTTPException (a rate limit) and cancellation pass through unchanged."""

    def wrap(route: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        @functools.wraps(route)
        async def typed(*args: Any, **kwargs: Any) -> Any:
            try:
                return await route(*args, **kwargs)
            except HTTPException:
                raise
            except Exception as e:
                report_id = kwargs.get("report_id", args[0] if args else None)
                user = kwargs.get("user")
                user_id = user.get("id") if isinstance(user, dict) else None
                if getattr(e, "code", None) == _PG_INVALID_TEXT:
                    # The id is not a uuid (`research_reports.id` is one): it names no row.
                    # Not SYSTEM_BUSY — a retry of the same id can never succeed.
                    logger.warning(
                        "Report PDF route: step=%s report_id=%r user=%s is not a uuid (%s) — "
                        "answering REPORT_NOT_FOUND",
                        step, str(report_id)[:64], user_id, _PG_INVALID_TEXT,
                    )
                    return make_error_response(
                        ErrorCode.REPORT_NOT_FOUND,
                        message="report id is not a uuid",
                        details={"report_id": str(report_id)[:64]},
                    )
                logger.error(
                    "Report PDF route failed: step=%s report_id=%s user=%s: %s: %s",
                    step, report_id, user_id, type(e).__name__, e, exc_info=True,
                )
                return make_error_response(
                    ErrorCode.SYSTEM_BUSY,
                    message=f"{step} failed: {type(e).__name__}",
                    user_message=_PDF_UNAVAILABLE_MESSAGE,
                    details={"report_id": str(report_id), "step": step},
                )

        return typed

    return wrap


@router.get("/reports/{report_id}/pdf")
@_typed_pdf_errors("pdf_get")
async def get_research_report_pdf(
    report_id: str,
    user: dict = Depends(get_current_user),  # account-only: AI generation costs real money
    supabase: Client = Depends(get_supabase),
    _locked_render_rate: None = Depends(_PDF_LOCKED_RENDER_RATE_LIMIT),
):
    """Stream the detailed-analysis PDF for a completed report.

    Ownership is re-checked per request (the bucket is private and served only
    through this proxy). Returns the structured error contract so iOS can tell
    "still preparing" (REPORT_NOT_READY) from "doesn't exist" (REPORT_NOT_FOUND).
    A soft-deleted report keeps its row and its stored PDF, so its status is checked here:
    Share must never send the PDF of a report the user deleted (2026-12-20).

    A plan WITHOUT Congress is answered before the stored file is even looked at: its copy is
    rendered on request (`_locked_report_pdf`), so it needs a COMPLETED report, never a stored
    PDF. Asking it for one answered REPORT_NOT_READY on a pending or failed PDF, and the app then
    POSTed /pdf/regenerate — rendering and storing the FULL PDF for a plan that never gets it.

    A plan WITH Congress gets its stored file. One stored under any key but the current
    `PDF_RENDER_VERSION`'s (the unversioned version-1 key: every file stored before the
    2026-12-22 deploy, and a guest's file relocated at a claim) is re-rendered first, through
    the report's single-flight, and the NEW bytes are served; if that render fails, or outlasts
    `_STALE_RERENDER_WAIT_SECONDS`, the stored file is served as it is (logged) — never an
    error while a file exists. A stale file that can no longer be downloaded because the
    render this open stopped waiting for has just replaced it (it removes the previous file)
    is followed to the file the row now names.
    """
    report_id = _canonical_report_id(report_id)
    # Off the event loop: the Supabase SDK is sync.
    result = await sb_exec(
        supabase.table("research_reports").select(
            "id, status, pdf_path, pdf_status"
        ).eq("id", report_id).eq("user_id", user["id"]).maybe_single()
    )

    if not result or not result.data:
        return make_error_response(
            ErrorCode.REPORT_NOT_FOUND,
            message=f"No research_reports row for id={report_id}",
            details={"report_id": report_id},
        )

    row = result.data
    if row.get("status") == "deleted":
        return make_error_response(
            ErrorCode.REPORT_NOT_FOUND,
            message=f"research_reports row id={report_id} is deleted",
            details={"report_id": report_id},
        )

    if not congress_holders_unlocked(user.get("tier")):
        # The stored PDF was rendered ONCE, from the FULL report (member names and ranges): a
        # plan without Congress never receives it (owner 2026-12-21, "Gate it like Holders").
        # Its copy is rendered on request from the gated report and never stored, so the
        # stored file stays whole for an upgrade and a plan change applies on the next open.
        # It needs only a COMPLETED report — never the stored file's `pdf_status`/`pdf_path`.
        if row.get("status") != "completed":
            return make_error_response(
                ErrorCode.REPORT_NOT_READY,
                message=f"Report status={row.get('status')!r}",
                details={"report_id": report_id, "status": row.get("status")},
            )
        return await _locked_report_pdf(report_id, user, supabase)

    if row.get("pdf_status") != "ready" or not row.get("pdf_path"):
        return make_error_response(
            ErrorCode.REPORT_NOT_READY,
            message=f"PDF status={row.get('pdf_status')!r}",
            details={"report_id": report_id, "pdf_status": row.get("pdf_status")},
        )

    path = row["pdf_path"]
    stale = not is_current_pdf_path(path, user["id"], report_id)
    if stale:
        fresh = await _rerender_stale_pdf(report_id, user["id"], path, supabase)
        if fresh is not None:
            return _pdf_response(report_id, fresh)

    try:
        pdf_bytes = await asyncio.to_thread(
            supabase.storage.from_("research-pdfs").download, path
        )
    except Exception as e:
        # A stale file: the re-render this open stopped waiting for may have stored the current
        # file and removed this one between the row read above and this download.
        newer = await _newer_stored_pdf_path(supabase, report_id, user["id"], path, e) if stale else None
        pdf_bytes = None
        if newer is not None:
            path = newer
            try:
                pdf_bytes = await asyncio.to_thread(
                    supabase.storage.from_("research-pdfs").download, path
                )
            except Exception as e2:
                e = e2
                logger.warning(
                    "PDF download of the row's newer file failed for report_id=%s user=%s "
                    "path=%s: %s: %s", report_id, user["id"], path, type(e2).__name__, e2,
                )
        if pdf_bytes is None:
            logger.error(
                "PDF download failed for report_id=%s user=%s path=%s: %s: %s",
                report_id, user["id"], path, type(e).__name__, e,
            )
            # DATA_INCOMPLETE on purpose: the app regenerates once on it, which re-stores the file.
            return make_error_response(
                ErrorCode.DATA_INCOMPLETE,
                message="Stored PDF could not be retrieved",
                user_message=_PDF_UNAVAILABLE_MESSAGE,
                details={"report_id": report_id, "step": "pdf_download"},
            )
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        # An empty (or non-bytes) object would reach the app as a 200 it shows as a blank
        # viewer with no error. Answered like a failed download, so the app's one regenerate
        # re-stores the file (the upload upserts the same key).
        logger.error(
            "PDF download for report_id=%s user=%s path=%s returned no PDF bytes (%s, %s)",
            report_id, user["id"], path, type(pdf_bytes).__name__,
            len(pdf_bytes) if isinstance(pdf_bytes, (bytes, bytearray)) else "n/a",
        )
        return make_error_response(
            ErrorCode.DATA_INCOMPLETE,
            message="Stored PDF is empty",
            user_message=_PDF_UNAVAILABLE_MESSAGE,
            details={"report_id": report_id, "step": "pdf_download"},
        )

    return _pdf_response(report_id, pdf_bytes)


async def _newer_stored_pdf_path(
    supabase: Client, report_id: str, user_id: str, path: str, failure: BaseException,
) -> Optional[str]:
    """The file the row names NOW, when the stale file ``path`` could not be downloaded and
    the row has moved on: a re-render (this open's, which outlived its wait, or another) stored
    the current file and removed ``path`` between the GET's row read and its download. None —
    the caller answers its failed download — when the row still names ``path``, is no longer a
    ready live row of this user's, or cannot be read (logged)."""
    try:
        result = await sb_exec(
            supabase.table("research_reports").select("status, pdf_status, pdf_path")
            .eq("id", report_id).eq("user_id", user_id).maybe_single()
        )
        row = result.data if result else None
    except Exception as e:
        logger.warning(
            "Report PDF: re-reading the row of report_id=%s user=%s after its stale file %s "
            "could not be downloaded (%s: %s) failed: %s: %s",
            report_id, user_id, path, type(failure).__name__, failure, type(e).__name__, e,
        )
        return None
    if (not isinstance(row, dict) or row.get("status") == "deleted"
            or row.get("pdf_status") != "ready"):
        return None
    newer = row.get("pdf_path")
    if not isinstance(newer, str) or not newer or newer == path:
        return None
    logger.warning(
        "Report PDF: the stale file %s of report_id=%s user=%s could not be downloaded (%s: %s) "
        "and the row now names %s (a re-render replaced it meanwhile) — serving that file",
        path, report_id, user_id, type(failure).__name__, failure, newer,
    )
    return newer


# How long a paid open waits for its stale file's re-render (queued behind at most two renders
# in the shared pool) before it serves the stored file instead. Well under the app's 60 s
# timeout for GET /pdf (`APIEndpoint.getResearchReportPDF`); the render goes on (shielded) and
# the next open gets the new file.
_STALE_RERENDER_WAIT_SECONDS = 20.0
# A stale re-render that FAILED is not tried again for the same report and user for this long:
# a failure that repeats (an output bug on an old report shape, a Storage refusal) would
# otherwise run a full doomed render — one of the pool's two threads — on every open before
# the stored file is served. Process-local and bounded.
_STALE_RERENDER_BACKOFF_SECONDS = 600.0
_STALE_RERENDER_FAILED_MAX = 1024
_STALE_RERENDER_FAILED: Dict[Tuple[str, str], float] = {}


def _stale_rerender_backing_off(key: Tuple[str, str]) -> bool:
    failed_at = _STALE_RERENDER_FAILED.get(key)
    if failed_at is None:
        return False
    if time.monotonic() - failed_at < _STALE_RERENDER_BACKOFF_SECONDS:
        return True
    _STALE_RERENDER_FAILED.pop(key, None)
    return False


def _note_stale_rerender_failed(key: Tuple[str, str]) -> None:
    now = time.monotonic()
    _STALE_RERENDER_FAILED.pop(key, None)
    _STALE_RERENDER_FAILED[key] = now          # newest last (insertion order)
    if len(_STALE_RERENDER_FAILED) > _STALE_RERENDER_FAILED_MAX:
        for old in [k for k, t in _STALE_RERENDER_FAILED.items()
                    if now - t >= _STALE_RERENDER_BACKOFF_SECONDS]:
            _STALE_RERENDER_FAILED.pop(old, None)
        while len(_STALE_RERENDER_FAILED) > _STALE_RERENDER_FAILED_MAX:
            _STALE_RERENDER_FAILED.pop(next(iter(_STALE_RERENDER_FAILED)))


async def _rerender_stale_pdf(
    report_id: str, user_id: str, stale_path: Any, supabase: Client,
) -> Optional[bytes]:
    """The NEW bytes of a stored PDF whose key is not the current render version's, rendered
    and stored through the report's single-flight (a concurrent open, regenerate or eager
    render joins the same one). None — the caller then serves the stored file as it is — when:

    * the stored key is not this report's object (`is_report_pdf_object`): the row is the only
      handle on it, and a new render would overwrite the row's `pdf_path`;
    * a re-render for this report and user failed in the last
      `_STALE_RERENDER_BACKOFF_SECONDS` (no doomed render on every open);
    * it fails or gives no PDF bytes, or is still running after `_STALE_RERENDER_WAIT_SECONDS`
      (it goes on).

    The leader is HELD, as the locked open holds its own: a render that ends in the very loop
    turn the wait runs out has already left the single-flight map, and `wait_for` drops what its
    waiter received, so its outcome is read from the held task — a finished render is served,
    never counted as a failure."""
    from app.services.pdf_report_service import is_report_pdf_object

    if not is_report_pdf_object(stale_path, report_id):
        logger.warning(
            "Report PDF: the stored file %r of report_id=%s user=%s is not this report's object "
            "— not re-rendered (the row keeps its only handle on it); serving it as it is",
            stale_path, report_id, user_id,
        )
        return None
    backoff_key = (report_id, user_id)
    if _stale_rerender_backing_off(backoff_key):
        logger.info(
            "Report PDF: re-rendering the stale file %s of report_id=%s user=%s failed less "
            "than %.0f s ago — serving the stored file without trying again",
            stale_path, report_id, user_id, _STALE_RERENDER_BACKOFF_SECONDS,
        )
        return None
    flight_key = (report_id, f"stored:{user_id}")

    leader = _pdf_flight_leader(
        flight_key, lambda: _store_report_pdf(report_id, user_id, supabase, stale_only=True),
    )
    try:
        try:
            fresh = await asyncio.wait_for(
                _pdf_single_flight(flight_key, None, leader=leader),
                timeout=_STALE_RERENDER_WAIT_SECONDS,
            )
        except asyncio.TimeoutError:
            if not leader.done():
                logger.warning(
                    "Report PDF: the re-render of the stale file %s for report_id=%s user=%s is "
                    "still running after %.0f s — serving the stored file (the render goes on; "
                    "the next open gets the new one)",
                    stale_path, report_id, user_id, _STALE_RERENDER_WAIT_SECONDS,
                )
                return None
            # Ended by now: in the loop turn the wait ran out, or by raising a TimeoutError of
            # its own (an upload's) — either way its outcome is the held task's.
            fresh = _finished_stale_render(leader, report_id, user_id)
    except asyncio.CancelledError:
        logger.warning(
            "Report PDF: the open of report_id=%s user=%s was cancelled while its stale file "
            "%s was re-rendered (the render itself goes on)", report_id, user_id, stale_path,
        )
        raise
    except Exception as e:
        if not isinstance(e, _PdfRenderCancelled):
            _note_stale_rerender_failed(backoff_key)
        logger.warning(
            "Report PDF: re-rendering the stale file %s failed for report_id=%s user=%s "
            "(%s: %s) — serving the stored file as it is",
            stale_path, report_id, user_id, type(e).__name__, e,
        )
        return None
    if not isinstance(fresh, (bytes, bytearray)) or not fresh:
        # Never a blank 200: a re-render with no PDF bytes is a failed one (backoff); the
        # caller's guarded download of the stored file answers instead.
        _note_stale_rerender_failed(backoff_key)
        logger.error(
            "Report PDF: re-rendering the stale file %s for report_id=%s user=%s gave no PDF "
            "bytes (%s) — serving the stored file as it is",
            stale_path, report_id, user_id, type(fresh).__name__,
        )
        return None
    logger.info(
        "Report PDF: stale file %s re-rendered for report_id=%s user=%s (%d bytes)",
        stale_path, report_id, user_id, len(fresh),
    )
    return fresh


def _finished_stale_render(leader: "asyncio.Task[bytes]", report_id: str, user_id: Any) -> Any:
    """The outcome of a stale re-render that had ended when its open's wait ran out, read from
    the held task: its bytes, its own exception, or `_PdfRenderCancelled` for a cancelled one."""
    if leader.cancelled():
        raise _PdfRenderCancelled(f"the stored render of report_id={report_id} was cancelled")
    exc = leader.exception()
    if exc is not None:
        raise exc
    logger.info(
        "Report PDF: the stale re-render of report_id=%s user=%s ended as its open's %.0f s "
        "wait ran out — served its file, not the stale one",
        report_id, user_id, _STALE_RERENDER_WAIT_SECONDS,
    )
    return leader.result()


def _pdf_response(report_id: str, pdf_bytes: bytes) -> Response:
    return Response(
        # bytes(): Starlette renders only bytes / memoryview (a bytearray would raise).
        content=bytes(pdf_bytes),
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="caydex_{report_id}.pdf"'},
    )


# The PDF's own failure copy. DATA_INCOMPLETE's registered sentence ("We couldn't gather enough
# data for this ticker to produce a full report.") is about a REPORT, and the report is on screen.
_PDF_UNAVAILABLE_MESSAGE = (
    "We couldn't prepare the PDF of this report right now. Please try again in a moment."
)

# The locked render's in-flight bound (2026-12-22; it began as the Congress lock's stopgap, which
# counted OPENS). It counts RENDERS, one slot per report and plan (the single-flight key): a locked
# open stops waiting after `_LOCKED_RENDER_WAIT_SECONDS` while its render goes on in the shared
# two-thread pool, holding its report, so a count of opens would let the queue grow behind opens
# that gave up. At most `_LOCKED_PDF_MAX_IN_FLIGHT` locked renders run or wait in this process (two
# render, four wait), at most `_LOCKED_PDF_MAX_IN_FLIGHT_PER_USER` of them one account's, so one
# account cannot hold every slot. An open that would take a new slot past either bound answers
# SYSTEM_BUSY at once, before its report is read; an open of a report and plan that already holds
# one (its render in flight, or another open about to start it) shares that slot and is never
# refused, nor is one served the retry memo. A slot is held until its render has ended AND no open
# of it is left, whichever is last (an open that stopped waiting does not free it).
_LOCKED_PDF_MAX_IN_FLIGHT = 6
_LOCKED_PDF_MAX_IN_FLIGHT_PER_USER = 2
# (report_id, "locked:<plan>") → the account whose report holds the slot.
_LOCKED_PDF_SLOTS: Dict[Tuple[str, str], str] = {}
# How many opens of that key are still running (reading, starting or waiting on its render).
_LOCKED_PDF_SLOT_OPENS: Dict[Tuple[str, str], int] = {}


# How long a locked plan's open waits for its on-request render. A render queued behind others
# in the shared two-thread pool (the stale re-renders right after a deploy) could outlast the
# app's 60 s timeout for GET /pdf (`APIEndpoint.getResearchReportPDF`), which the app shows as a
# network failure. Past this wait the open answers SYSTEM_BUSY (409) in the PDF's own words: the
# app shows that sentence with Retry (`AppError.apiError` → `.retry`) and never regenerates on
# it, which DATA_INCOMPLETE would do (and regenerate is refused for a locked plan). The render
# goes on (the single-flight leader is shielded).
_LOCKED_RENDER_WAIT_SECONDS = 45.0
# The bytes of a render whose open stopped waiting are kept for that user's retry: process-local,
# never in Storage, keyed (report_id, normalized plan, user_id) — never served to another user or
# another plan — for at most this long, at most this many at once (oldest dropped first). Only a
# render some open gave up on is kept, and only when it succeeded: every other open renders, so a
# plan change still applies on the next open.
_LOCKED_PDF_KEEP_SECONDS = 120.0
_LOCKED_PDF_KEEP_MAX = 8
_LOCKED_PDF_KEPT: Dict[Tuple[str, str, str], Tuple[float, bytes]] = {}


class _LockedRenderFailed(Exception):
    """A locked plan's on-request render failed: it raised a TimeoutError of its OWN (typed
    apart so a TimeoutError reaching `_locked_report_pdf` can only be its open's wait running
    out), it failed or was cancelled as that wait ran out, or it produced no PDF bytes."""


def _kept_locked_pdf(key: Tuple[str, str, str]) -> Optional[bytes]:
    """The bytes kept for this (report_id, plan, user_id), or None (none, or older than
    `_LOCKED_PDF_KEEP_SECONDS`: dropped)."""
    entry = _LOCKED_PDF_KEPT.get(key)
    if entry is None:
        return None
    kept_at, pdf_bytes = entry
    if time.monotonic() - kept_at < _LOCKED_PDF_KEEP_SECONDS:
        return pdf_bytes
    _LOCKED_PDF_KEPT.pop(key, None)
    return None


def _remember_locked_pdf(key: Tuple[str, str, str], pdf_bytes: bytes) -> None:
    now = time.monotonic()
    for old in [k for k, (kept_at, _b) in _LOCKED_PDF_KEPT.items()
                if now - kept_at >= _LOCKED_PDF_KEEP_SECONDS]:
        _LOCKED_PDF_KEPT.pop(old, None)
    _LOCKED_PDF_KEPT.pop(key, None)
    _LOCKED_PDF_KEPT[key] = (now, pdf_bytes)          # newest last (insertion order)
    while len(_LOCKED_PDF_KEPT) > _LOCKED_PDF_KEEP_MAX:
        dropped = next(iter(_LOCKED_PDF_KEPT))
        _LOCKED_PDF_KEPT.pop(dropped, None)
        logger.info(
            "Locked PDF: the bytes kept for report_id=%s plan=%s user=%s were dropped "
            "(more than %d kept)", dropped[0], dropped[1], dropped[2], _LOCKED_PDF_KEEP_MAX,
        )


def _keep_locked_pdf_for_retry(key: Tuple[str, str, str], task: "asyncio.Task[bytes]") -> None:
    """Done-callback on a locked render whose open stopped waiting: keep its bytes for that
    user's retry. A failed or cancelled render, or one that produced no bytes, keeps nothing
    (the retry renders again). Never raises (it runs on the event loop)."""
    report_id, tier, user_id = key
    if task.cancelled():
        logger.warning(
            "Locked PDF: the render of report_id=%s plan=%s user=%s was cancelled after its "
            "open stopped waiting — nothing kept; the retry renders again",
            report_id, tier, user_id,
        )
        return
    exc = task.exception()
    if exc is not None:
        logger.warning(
            "Locked PDF: the render of report_id=%s plan=%s user=%s failed after its open "
            "stopped waiting (%s: %s) — nothing kept; the retry renders again",
            report_id, tier, user_id, type(exc).__name__, exc,
        )
        return
    pdf_bytes = task.result()
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        logger.error(
            "Locked PDF: the render of report_id=%s plan=%s user=%s produced no PDF bytes (%s) "
            "— nothing kept", report_id, tier, user_id, type(pdf_bytes).__name__,
        )
        return
    _remember_locked_pdf(key, bytes(pdf_bytes))
    logger.info(
        "Locked PDF: the render of report_id=%s plan=%s user=%s finished after its open stopped "
        "waiting — %d bytes kept %.0f s for the retry (process memory only, never stored)",
        report_id, tier, user_id, len(pdf_bytes), _LOCKED_PDF_KEEP_SECONDS,
    )


def _locked_render_outlived_its_wait(
    leader: "asyncio.Task[bytes]", keep_key: Tuple[str, str, str], report_id: str, user_id: Any,
) -> None:
    """The open's wait for its locked render ran out while the render (``leader``, the very
    task the open waited on — never one re-read from `_PDF_RENDERS`, which drops a task the
    moment it ends) still runs: it goes on, and its bytes are kept for this user's retry when
    it succeeds (logged). The open then answers SYSTEM_BUSY."""
    leader.add_done_callback(functools.partial(_keep_locked_pdf_for_retry, keep_key))
    logger.warning(
        "Locked PDF: the on-request render of report_id=%s user=%s is still running after "
        "%.0f s — answering SYSTEM_BUSY (the render goes on; a finished PDF is kept %.0f s for "
        "the retry)",
        report_id, user_id, _LOCKED_RENDER_WAIT_SECONDS, _LOCKED_PDF_KEEP_SECONDS,
    )


def _finished_locked_render(
    leader: "asyncio.Task[bytes]", report_id: str, user_id: Any,
) -> Any:
    """The outcome of a locked render that ended in the very loop turn its open's wait ran out
    (`wait_for` then cancels its waiter and drops what the waiter received). Read from the held
    task, so the open answers exactly what it would have answered a moment earlier: the bytes,
    or `_LockedRenderFailed` for a failed or cancelled render (DATA_INCOMPLETE)."""
    if leader.cancelled():
        raise _LockedRenderFailed(f"the locked render of report_id={report_id} was cancelled")
    exc = leader.exception()
    if exc is not None:
        raise _LockedRenderFailed(f"{type(exc).__name__}: {exc}") from exc
    logger.info(
        "Locked PDF: the render of report_id=%s user=%s ended as its open's %.0f s wait ran "
        "out — answered with its outcome, not SYSTEM_BUSY",
        report_id, user_id, _LOCKED_RENDER_WAIT_SECONDS,
    )
    return leader.result()


def _enter_locked_slot(key: Tuple[str, str], report_id: str, user_id: Any) -> Optional[Response]:
    """This open holds ``key``'s slot and None is returned: the slot its report and plan already
    hold (never refused), else a new one. A new one past `_LOCKED_PDF_MAX_IN_FLIGHT` or the
    account's `_LOCKED_PDF_MAX_IN_FLIGHT_PER_USER` is refused: SYSTEM_BUSY, logged with the ids.
    Synchronous: no other open can interleave between the check and the claim."""
    uid = str(user_id)
    if key not in _LOCKED_PDF_SLOTS:
        total = len(_LOCKED_PDF_SLOTS)
        mine = sum(1 for owner in _LOCKED_PDF_SLOTS.values() if owner == uid)
        if total >= _LOCKED_PDF_MAX_IN_FLIGHT or mine >= _LOCKED_PDF_MAX_IN_FLIGHT_PER_USER:
            logger.warning(
                "Locked PDF refused, %d locked renders already in flight (cap %d), %d of them "
                "this account's (cap %d): report_id=%s user=%s answered SYSTEM_BUSY",
                total, _LOCKED_PDF_MAX_IN_FLIGHT, mine, _LOCKED_PDF_MAX_IN_FLIGHT_PER_USER,
                report_id, uid,
            )
            return make_error_response(
                ErrorCode.SYSTEM_BUSY,
                message=(f"{total} locked PDF renders in flight (cap {_LOCKED_PDF_MAX_IN_FLIGHT}), "
                         f"{mine} of this account's (cap {_LOCKED_PDF_MAX_IN_FLIGHT_PER_USER})"),
                user_message=_PDF_UNAVAILABLE_MESSAGE,
                details={"report_id": report_id, "step": "locked_pdf"},
            )
        _LOCKED_PDF_SLOTS[key] = uid
    _LOCKED_PDF_SLOT_OPENS[key] = _LOCKED_PDF_SLOT_OPENS.get(key, 0) + 1
    return None


def _leave_locked_slot(key: Tuple[str, str]) -> None:
    """An open of ``key`` ended (an answer, an error, a cancellation). Never raises; leaving a
    slot no open held is an ERROR and changes nothing else."""
    opens = _LOCKED_PDF_SLOT_OPENS.get(key, 0)
    if opens <= 0:
        logger.error(
            "Locked PDF: an open of report_id=%s (%s) left a slot no open held", key[0], key[1],
        )
    if opens > 1:
        _LOCKED_PDF_SLOT_OPENS[key] = opens - 1
    else:
        _LOCKED_PDF_SLOT_OPENS.pop(key, None)
    _free_locked_slot_if_idle(key)


def _free_locked_slot_if_idle(key: Tuple[str, str], _task: Any = None) -> None:
    """Free ``key``'s slot once no open of it is left and no render of it runs (whichever ends
    last calls this; also a render's done-callback, so it never raises)."""
    if _LOCKED_PDF_SLOT_OPENS.get(key, 0) > 0:
        return
    task = _PDF_RENDERS.get(key)
    if task is not None and not task.done():
        return
    _LOCKED_PDF_SLOTS.pop(key, None)


async def _locked_report_pdf(report_id: str, user: dict, supabase: Client) -> Response:
    """The PDF of the caller's own report, for a plan WITHOUT Congress: rendered on request from
    the report gated on that plan (`gate_report_congress`) and never stored. Only reached after
    the route's own checks (the caller's row, not deleted, the report completed — never the
    stored PDF's status). Errors answer the route's contract: a missing report body or a failed
    render is DATA_INCOMPLETE, as a failed download of the stored file is, with the PDF's own
    `_PDF_UNAVAILABLE_MESSAGE` for the user.

    An open that would take a new render slot past `_LOCKED_PDF_MAX_IN_FLIGHT` (or its account's
    `_LOCKED_PDF_MAX_IN_FLIGHT_PER_USER`) answers SYSTEM_BUSY with the same sentence, before its
    report is read; every open of the same report and plan shares one slot. The wait for the render is bounded (`_LOCKED_RENDER_WAIT_SECONDS`): past it
    the open answers SYSTEM_BUSY and the render goes on; its bytes are kept briefly for this
    user's retry (`_LOCKED_PDF_KEPT`), which is then served at once."""
    tier = normalize_tier(user.get("tier"))
    keep_key = (report_id, tier, str(user["id"]))
    kept = _kept_locked_pdf(keep_key)
    if kept is not None:
        logger.info(
            "Locked PDF for report_id=%s user=%s served from the retry memo (%d bytes, rendered "
            "after an earlier open stopped waiting; not stored)",
            report_id, user["id"], len(kept),
        )
        return _pdf_response(report_id, kept)
    flight_key = (report_id, f"locked:{tier}")
    busy = _enter_locked_slot(flight_key, report_id, user["id"])
    if busy is not None:
        return busy
    try:
        try:
            row = await sb_exec(
                supabase.table("research_reports").select(
                    "ticker_report_data, fair_value_estimate"
                ).eq("id", report_id).eq("user_id", user["id"]).maybe_single()
            )
            data = (row.data if row else None) or {}
            report = data.get("ticker_report_data")
            if not isinstance(report, dict) or not report:
                logger.error(
                    "Locked PDF: report_id=%s user=%s has no usable ticker_report_data (%s)",
                    report_id, user["id"], type(report).__name__,
                )
                return make_error_response(
                    ErrorCode.DATA_INCOMPLETE,
                    message="ticker_report_data missing for the locked PDF",
                    user_message=_PDF_UNAVAILABLE_MESSAGE,
                    details={"report_id": report_id, "step": "locked_pdf"},
                )
            from app.services.pdf_report_service import render_report_pdf

            gated = gate_report_congress(report, user.get("tier"), user_id=user["id"])

            async def _render() -> bytes:
                pdf_bytes = await render_report_pdf(gated, data.get("fair_value_estimate"))
                return pdf_bytes

            # Concurrent opens of the same report on the same plan share ONE render: the gated
            # copy depends only on the report and the normalized plan. The open HOLDS the task
            # it waits on, so its outcome is still in hand when the wait runs out as it ends.
            leader = _pdf_flight_leader(flight_key, _render)
            # The slot is freed when this render has ended and no open of it is left, whichever
            # is last: a render that goes on after its opens stopped waiting still holds it.
            leader.add_done_callback(functools.partial(_free_locked_slot_if_idle, flight_key))

            async def _join() -> bytes:
                try:
                    return await _pdf_single_flight(flight_key, _render, leader=leader)
                except asyncio.TimeoutError as e:
                    # The RENDER's own TimeoutError: a failed render (DATA_INCOMPLETE below).
                    # The wait running out cancels this frame instead, and only that reaches
                    # the `except asyncio.TimeoutError` below as one.
                    raise _LockedRenderFailed(f"{type(e).__name__}: {e}") from e

            try:
                pdf_bytes = await asyncio.wait_for(_join(), timeout=_LOCKED_RENDER_WAIT_SECONDS)
            except asyncio.TimeoutError:
                if not leader.done():
                    _locked_render_outlived_its_wait(leader, keep_key, report_id, user["id"])
                    # SYSTEM_BUSY, never DATA_INCOMPLETE: the app shows this sentence with
                    # Retry and does not regenerate (refused for a locked plan anyway).
                    return make_error_response(
                        ErrorCode.SYSTEM_BUSY,
                        message=f"Locked PDF render still running after "
                                f"{_LOCKED_RENDER_WAIT_SECONDS:.0f} s",
                        user_message=_PDF_UNAVAILABLE_MESSAGE,
                        details={"report_id": report_id, "step": "locked_render_wait"},
                    )
                # It ended in the loop turn the wait ran out: `wait_for` dropped the outcome,
                # the held task still has it — never SYSTEM_BUSY plus a second render on the
                # retry.
                pdf_bytes = _finished_locked_render(leader, report_id, user["id"])
            if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
                # Never a 200 the app shows as a blank viewer: a failed render (logged below).
                raise _LockedRenderFailed(
                    f"the render produced no PDF bytes ({type(pdf_bytes).__name__})"
                )
        except Exception as e:
            logger.error(
                "Locked PDF render failed for report_id=%s user=%s: %s: %s",
                report_id, user["id"], type(e).__name__, e, exc_info=True,
            )
            return make_error_response(
                ErrorCode.DATA_INCOMPLETE,
                message="The PDF could not be rendered",
                user_message=_PDF_UNAVAILABLE_MESSAGE,
                details={"report_id": report_id, "step": "locked_pdf"},
            )
    finally:
        _leave_locked_slot(flight_key)
    logger.info(
        "Locked PDF rendered on request for report_id=%s user=%s (%d bytes, not stored)",
        report_id, user["id"], len(pdf_bytes),
    )
    return _pdf_response(report_id, pdf_bytes)


@router.post("/reports/{report_id}/pdf/regenerate")
@_typed_pdf_errors("pdf_regenerate")
async def regenerate_research_report_pdf(
    report_id: str,
    user: dict = Depends(get_current_user),  # account-only: AI generation costs real money
    supabase: Client = Depends(get_supabase),
    _rate: None = Depends(_PDF_REGENERATE_RATE_LIMIT),
):
    """Generate (or re-generate) the PDF inline. Backfills reports created
    before the PDF feature and recovers pdf_status='failed'. Returns the
    resulting {pdf_status}. Joins a render already in flight for the report
    (`_pdf_single_flight`); rate-limited per user (`_PDF_REGENERATE_RATE_LIMIT`)."""
    report_id = _canonical_report_id(report_id)
    result = await sb_exec(
        supabase.table("research_reports").select(
            "id, status"
        ).eq("id", report_id).eq("user_id", user["id"]).maybe_single()
    )

    if not result or not result.data:
        return make_error_response(
            ErrorCode.REPORT_NOT_FOUND,
            message=f"No research_reports row for id={report_id}",
            details={"report_id": report_id},
        )
    if result.data["status"] == "deleted":
        # Gone, not "still preparing": a deleted report's PDF is never made again.
        return make_error_response(
            ErrorCode.REPORT_NOT_FOUND,
            message=f"research_reports row id={report_id} is deleted",
            details={"report_id": report_id},
        )
    if result.data["status"] != "completed":
        return make_error_response(
            ErrorCode.REPORT_NOT_READY,
            message=f"Report status={result.data['status']!r}",
            details={"report_id": report_id, "status": result.data["status"]},
        )
    if not congress_holders_unlocked(user.get("tier")):
        # A plan without Congress is never served the stored (full) PDF: GET /pdf renders its
        # copy on request (`_locked_report_pdf`). The app POSTs here once when that render fails
        # (ReportPDFViewModel reads DATA_INCOMPLETE as "not built yet"), and a full render +
        # upload would spend a render slot on a file this plan is never given. Answer the
        # PDF's own failure sentence instead, with nothing rendered or stored.
        logger.warning(
            "PDF regenerate refused for a locked plan: report_id=%s user=%s tier=%r "
            "(its PDF is rendered on request, nothing to regenerate)",
            report_id, user["id"], user.get("tier"),
        )
        return make_error_response(
            ErrorCode.DATA_INCOMPLETE,
            message="Locked plan: its PDF is rendered on request, nothing to regenerate",
            user_message=_PDF_UNAVAILABLE_MESSAGE,
            details={"report_id": report_id, "step": "locked_pdf"},
        )

    outcome = await _generate_report_pdf(report_id, user["id"])
    if outcome == "ready":
        return {"report_id": report_id, "pdf_status": "ready"}
    if outcome == "gone":
        return make_error_response(
            ErrorCode.REPORT_NOT_FOUND,
            message=f"research_reports row id={report_id} went away during the PDF render",
            details={"report_id": report_id},
        )
    if outcome == "failed":
        return make_error_response(
            ErrorCode.DATA_INCOMPLETE,
            message="PDF generation did not complete",
            user_message=_PDF_UNAVAILABLE_MESSAGE,
            details={"report_id": report_id, "step": "pdf_render"},
        )

    # Any other outcome: what the row says now.
    row = await sb_exec(
        supabase.table("research_reports").select("pdf_status").eq(
            "id", report_id
        ).eq("user_id", user["id"]).maybe_single()
    )
    status = ((row.data if row else None) or {}).get("pdf_status", "failed")
    if status != "ready":
        return make_error_response(
            ErrorCode.DATA_INCOMPLETE,
            message="PDF generation did not complete",
            user_message=_PDF_UNAVAILABLE_MESSAGE,
            details={"report_id": report_id, "pdf_status": status},
        )
    return {"report_id": report_id, "pdf_status": status}


# ── List User Reports ────────────────────────────────────────────────────────

# The list's columns. Hoisted so the refund_outcome-aware select below can append to it; the
# string itself is unchanged (`test_research_list_timeout_contract` pins part of it).
_REPORT_LIST_COLUMNS = (
    "id, ticker, company_name, industry, investor_persona, status, title, "
    "executive_summary, overall_score, fair_value_estimate, progress, "
    "current_step, created_at, processing_started_at, completed_at, user_rating, "
    "is_refunded, credits_charged, pdf_status"
)


# `response_model`: the wire shape IS the schema. Without it the schema's pins (the
# `processing_started_at` clock, the `[Refunded]` chip fields) guarded a model the
# handler never applied — the rows went out as raw dicts (F12-10). Safe: every column
# the select names is declared below, and every non-Optional field is DB NOT NULL, so
# no row can fail validation and 500 the list.
@router.get("/reports", response_model=List[ResearchReportListItem])
async def get_my_reports(
    # `ge=1`, not just `le=100`: `?limit=0` returned an empty list, which the Reports
    # tab renders as its first-run "No analyses yet · Generate your first analysis"
    # zero state — to a user who owns twenty paid reports — and a negative value
    # reached PostgREST as `LIMIT -1` and surfaced as an unhandled 500.
    limit: int = Query(20, ge=1, le=100),
    # `Annotated` with a plain None default, so a direct call reads None and not a `Query` object.
    before: Annotated[Optional[str], Query(max_length=128)] = None,
    user: dict = Depends(get_current_user),  # account-only: AI generation costs real money
    supabase: Client = Depends(get_supabase),
):
    """Get current user's research reports (lightweight list), newest first.

    `before` is the page after: the caller sends the `created_at` and `id` of the last row it
    holds, as `<created_at>|<id>`, and gets the rows older than that one. Without it the list
    stopped at the newest `limit` rows, so an account with more than 50 could never open its
    oldest reports again (2026-12-27). The body stays a bare array for the apps already
    installed; a page shorter than `limit` is the last one.

    A KEYSET, not an offset: a report added or deleted between two reads would make an offset
    page repeat a row or skip one. Both halves of the sort key travel, so rows that share a
    timestamp are neither lost nor repeated at a page's edge. A value this route cannot read is
    400, never page 1 again: that page would be appended below the rows already on screen.

    `industry` and `current_step` are surfaced so the iOS Reports tab
    card can render the industry subtitle and the live progress text
    while a report is in-flight.

    `refund_confirmed` (migration 195) says whether the refund behind `is_refunded` LANDED;
    `is_refunded` stays the claim flag (iOS's Retry gate depends on that meaning). The column
    is selected only while it is known to exist: an old database answers the base select and
    `refund_confirmed` is null on every row, so the list never 500s across the
    code-before-migration window. Off the event loop — iOS polls this every few seconds.
    """
    cursor = None
    if before is not None:
        try:
            cursor = parse_cursor(before)
            if cursor[1] is None:
                raise InvalidCursor("no report id in the cursor")
        except InvalidCursor as e:
            return make_error_response(
                ErrorCode.INVALID_INPUT,
                message=f"Invalid reports cursor: {e}",
                user_message="We couldn't load your older analyses. Pull to refresh.",
            )

    def _query(columns: str):
        query = supabase.table("research_reports").select(columns).eq(
            "user_id", user["id"]
        ).neq(
            "status", "deleted"
        )
        if cursor:
            stamp, last_id = cursor
            query = query.or_(
                f"created_at.lt.{stamp},and(created_at.eq.{stamp},id.lt.{last_id})"
            )
        return query.order(
            "created_at", desc=True
        ).order(
            # `created_at` is not unique, and a page edge inside a tie needs one fixed order.
            "id", desc=True
        ).limit(limit)

    with_outcome = refund_outcome_column_available()
    try:
        result = await sb_exec(_query(
            _REPORT_LIST_COLUMNS + (f", {REFUND_OUTCOME_COLUMN}" if with_outcome else "")
        ))
    except Exception as e:
        if not (with_outcome and is_unknown_column_error(e)):
            raise
        # 195 not applied yet (or PostgREST's schema cache has not caught up): latch it and
        # answer from the base columns — one extra query, once per re-check window.
        note_refund_outcome_column_missing("reports list")
        with_outcome = False
        result = await sb_exec(_query(_REPORT_LIST_COLUMNS))
    else:
        if with_outcome:
            note_refund_outcome_column_present()

    # Inject stock_id on each row for iOS compatibility
    items = []
    for row in result.data or []:
        row["stock_id"] = row["ticker"]
        # The raw label never goes on the wire: it is a server vocabulary, not a contract.
        label = row.pop(REFUND_OUTCOME_COLUMN, None)
        row["refund_confirmed"] = refund_confirmed_from_label(
            label, is_refunded=bool(row.get("is_refunded")), column_known=with_outcome,
        )
        items.append(row)

    return items


# ── Rate Report ──────────────────────────────────────────────────────────────


@router.post("/reports/{report_id}/rate")
async def rate_report(
    report_id: str,
    request: RateReportRequest,
    user: dict = Depends(get_current_user),  # account-only: AI generation costs real money
    supabase: Client = Depends(get_supabase),
):
    """Rate a research report (1-5 stars with optional feedback).

    Reports 404 when the UPDATE matches nothing. It used to answer
    "Report rated successfully" unconditionally, so rating a report that had been
    deleted moments earlier — the Reports list reloads every few seconds while anything
    is in flight — or one belonging to a previous signed-in identity looked
    like it worked and simply did not persist. Silent no-ops on a user-initiated
    mutation are exactly what the client cannot detect.
    """
    update = {"user_rating": request.rating}
    if request.feedback:
        update["user_feedback"] = request.feedback

    result = supabase.table("research_reports").update(update).eq(
        "id", report_id
    ).eq("user_id", user["id"]).execute()

    if not getattr(result, "data", None):
        return make_error_response(
            ErrorCode.REPORT_NOT_FOUND,
            message=f"No research_reports row for id={report_id} owned by this user",
            details={"report_id": report_id},
        )

    return {"message": "Report rated successfully"}


# ── Delete Report ────────────────────────────────────────────────────────────

#: SYSTEM_BUSY's own text is about the analysis engine, and no analysis is asked for here.
_REPORT_DELETE_FAILED = "We couldn't delete this report right now. Please try again in a moment."


@router.delete("/reports/{report_id}")
async def delete_report(
    report_id: str,
    intent: Annotated[Optional[str], Query(
        description=(
            "'retry' when the client is deleting in order to regenerate. A completed report "
            "then answers 409 REPORT_ALREADY_COMPLETED instead of being soft-deleted — the "
            "client should reload and show it."
        ),
    )] = None,
    user: dict = Depends(get_current_user),  # account-only: AI generation costs real money
    supabase: Client = Depends(get_supabase),
):
    """Soft-delete a research report, refunding it if it was still in flight.

    ⚠️ THE REFUND IS NOT OPTIONAL HERE, because 'deleted' is a TERMINAL state no other
    mechanism can reach. `_CLAIMABLE_STATUSES` is ("pending", "processing", "failed"), so the
    moment this sets 'deleted' the reconciliation sweep and `claim_and_mark_failed` both stop
    seeing the row — and the 20 credits charged at generation time can never be returned by
    anything, ever.

    That was reachable on the ORDINARY path, not just on a worker death: iOS lets a user
    select and delete a still-generating card (selection is gated only on `backendId != nil`,
    unlike tap and retry which gate on status). The worker then finishes normally and hits the
    conditional completion write, whose filter `.in_("status", ["pending", "processing"])` no
    longer matches — it logs a warning and returns WITHOUT raising, so no except fires and no
    refund happens. On a free account that is 40% of the monthly allocation, silently.

    The claim below is the SAME compare-and-set the sweep uses (`is_refunded=False` + a
    claimable status), so this and `claim_and_mark_failed` can race safely: exactly one of them
    wins the row and exactly one refund is issued.

    The whole body runs in ONE worker thread (`_delete_report_sync`): the CAS, the peek, the
    refund (which may retry a transient fault) and the soft-delete are sync Supabase round
    trips, and on the single uvicorn worker each one used to stall every in-flight request.
    """
    return await asyncio.to_thread(_delete_report_sync, report_id, intent, user, supabase)


def _delete_report_sync(report_id: str, intent: Optional[str], user: dict, supabase: Client):
    """`delete_report`'s body. SYNC — runs in a worker thread (see the handler)."""
    # Atomically: mark deleted AND claim the refund, but only for a row that is still in
    # flight, was actually charged, and has not already been refunded.
    try:
        claimed = (
            supabase.table("research_reports")
            .update({"status": "deleted", "is_refunded": True})
            .eq("id", report_id)
            .eq("user_id", user["id"])
            .eq("is_refunded", False)
            .in_("status", _REFUNDABLE_ON_DELETE)
            .gt("credits_charged", 0)
            .execute()
        )
    except Exception as e:
        # NEVER fall through to the plain soft-delete from here. A raised CAS proves
        # nothing about the row — the UPDATE may have committed (a 520 on the reply) or
        # not run at all — and the soft-delete below would write `status='deleted'`
        # WITHOUT the refund: 'deleted' is outside every claimable set, so those 20
        # credits were unreachable forever, and iOS's Retry then charged 20 more.
        # One re-read decides: committed → issue the refund now (the RPC answers
        # `already_refunded` if an earlier winner reversed it, so this cannot double-pay);
        # anything else → 409 SYSTEM_BUSY with the row untouched, which both iOS paths
        # already turn into "put the card back, try again" and never a regenerate.
        logger.error(
            "delete_report: refund claim RAISED for report=%s user=%s: %s: %s",
            report_id, user["id"], type(e).__name__, e,
        )
        return _settle_raised_delete_claim(supabase, user, report_id)

    row = (getattr(claimed, "data", None) or [None])[0]
    if row:
        amount = int(row.get("credits_charged") or 0)
        # The ref MUST match the one the CHARGE used, or `refund_credits` cannot find the
        # debit's recorded granted/purchased split and falls back to granted-first — which
        # converts permanent purchased credits into expiring ones. Since 2026-10-12 that is
        # the per-report `report_charge_ref`, rebuilt from the row; this site WON the CAS, so
        # it alone may fall back to the bare ticker a pre-2026-10-12 row was charged under
        # (`refund_report_charge`). Same rule `claim_and_mark_failed` follows.
        ticker = (row.get("ticker") or "").upper() or None
        refunded, ref_used = refund_report_charge(
            CreditService().refund_ledgered, user["id"], amount,
            ticker=ticker, report_id=row.get("id") or report_id,
            reason="report_refund_deleted", allow_legacy_ref=True,
        )
        if refund_did_not_happen(refunded):
            logger.error(
                "REFUND LEAK: user=%s deleted in-flight report=%s (%s, ref_id=%s) charged %s "
                "credits; the row is now 'deleted' and unreachable by the sweep, and the "
                "refund did not happen (outcome=%s) — manual credit correction needed",
                user["id"], report_id, ticker, ref_used, amount,
                _outcome_name(refunded),
            )
        else:
            logger.info(
                "Refunded %s credits for deleted in-flight report %s (user %s)",
                refunded.get("refunded", amount) if isinstance(refunded, dict) else amount,
                report_id, user["id"],
            )
        # What the refund DID (migration 195) — same worker thread, after the CAS, never in
        # it. Retryable only when the fault was on the per-report ChargeRef.
        record_refund_outcome(
            supabase, report_id, refunded, user_id=user["id"],
            replayable=isinstance(ref_used, ChargeRef),
        )
        # The CAS returns the row AFTER the update, so the prior status is not known
        # here — only that it was one of `_REFUNDABLE_ON_DELETE`. The outcome is the
        # REAL one: this used to say "refunded" after the leak branch too.
        return {"message": "Report deleted successfully",
                "outcome": "refund_failed" if refund_did_not_happen(refunded) else "refunded"}

    # Terminal (ready), already refunded, or not ours — plain soft-delete, so deleting a
    # finished report keeps working exactly as before. EXCEPT under retry intent: iOS's
    # Retry is delete-then-generate, and its local "failed" verdict can be stale (a
    # client clock that outran the server's queue window, a report that completed
    # after the card flipped). Deleting a COMPLETED row here is unrefundable by
    # construction, and the generate that follows charges again — 40 credits for one
    # report the user never saw. Refused with a code the client turns into a reload.
    status_before: Optional[str] = None
    peek_row: dict = {}
    try:
        peek = (
            supabase.table("research_reports")
            .select("status, is_refunded, credits_charged")
            .eq("id", report_id)
            .eq("user_id", user["id"])
            .limit(1)
            .execute()
        )
        peek_rows = list(getattr(peek, "data", None) or [])
        peek_row = dict(peek_rows[0] or {}) if peek_rows else {}
        status_before = peek_row.get("status")
    except Exception as e:  # noqa: BLE001
        # The peek is NOT advisory any more: without it the soft-delete below cannot
        # tell a finished report from a charged one whose CAS lost a race, and under
        # retry intent it is the refusal's only evidence. Fail closed and retryable.
        logger.warning(
            "delete_report: status peek failed for report=%s (%s: %s) — refusing to delete",
            report_id, type(e).__name__, e,
        )
        return make_error_response(
            ErrorCode.SYSTEM_BUSY,
            message=f"report {report_id}: status peek failed ({type(e).__name__})",
            user_message=_REPORT_DELETE_FAILED,
            details={"report_id": report_id, "step": "delete_peek"},
        )
    if (
        status_before in _REFUNDABLE_ON_DELETE
        and not bool(peek_row.get("is_refunded"))
        and int(peek_row.get("credits_charged") or 0) > 0
    ):
        # The CAS ran and matched nothing, yet the row reads as a charged, unrefunded,
        # claimable report — a status flip between the two statements. Soft-deleting it
        # would strand the charge; let the client retry and win the CAS next time.
        logger.error(
            "delete_report: CAS matched nothing but report=%s user=%s still reads %s/"
            "unrefunded/charged — refusing the plain soft-delete", report_id, user["id"],
            status_before,
        )
        return make_error_response(
            ErrorCode.SYSTEM_BUSY,
            message=f"report {report_id} is still {status_before} and charged; retry the delete",
            user_message=_REPORT_DELETE_FAILED,
            details={"report_id": report_id, "step": "delete_claim_race"},
        )
    if (intent or "").strip().lower() == "retry" and status_before == "completed":
        logger.info(
            "delete_report: refusing retry-delete of COMPLETED report=%s user=%s",
            report_id, user["id"],
        )
        return make_error_response(
            ErrorCode.REPORT_ALREADY_COMPLETED,
            message=f"report {report_id} is completed; a retry-delete would forfeit it",
            details={"report_id": report_id, "status": "completed"},
        )
    supabase.table("research_reports").update({
        "status": "deleted"
    }).eq("id", report_id).eq("user_id", user["id"]).execute()
    logger.info(
        "delete_report: soft-deleted report=%s user=%s status_before=%s intent=%s",
        report_id, user["id"], status_before, intent,
    )
    return {"message": "Report deleted successfully", "outcome": "soft_deleted",
            "status_before": status_before}


def _settle_raised_delete_claim(supabase: Client, user: dict, report_id: str):
    """What a DELETE answers when its refund compare-and-set RAISED.

    One re-read of the row. `deleted` + `is_refunded=True` means the UPDATE committed and
    only the reply was lost — the refund that write promised is issued now (a REFUND LEAK
    line if that fails, so it is never silent). Any other state — still in flight, the
    read itself failing — is answered 409 SYSTEM_BUSY with the row untouched: the CAS is
    convergent, so the client's retry either wins it or finds the row already terminal.

    That same state is ALSO what an earlier, successful DELETE leaves behind (a re-tap after a
    lost reply), so this re-read cannot prove it owns the CAS. It refunds on the per-report
    ref ONLY (`allow_legacy_ref=False`): when the earlier DELETE already paid, the replay
    answers `already_refunded`. The bare-ticker fallback here would pair with a sibling report's
    debit and mint 20 credits. SYNC — runs inside `_delete_report_sync`'s worker thread.
    """
    try:
        again = (
            supabase.table("research_reports")
            .select("id, status, is_refunded, credits_charged, ticker")
            .eq("id", report_id)
            .eq("user_id", user["id"])
            .limit(1)
            .execute()
        )
        rows = list(getattr(again, "data", None) or [])
    except Exception as e:  # noqa: BLE001
        logger.error(
            "delete_report: re-read after a raised claim failed for report=%s user=%s: %s: %s",
            report_id, user["id"], type(e).__name__, e,
        )
        rows = []
    row = dict(rows[0] or {}) if rows else {}
    if row.get("status") == "deleted" and bool(row.get("is_refunded")):
        amount = int(row.get("credits_charged") or 0)
        ticker = (row.get("ticker") or "").upper() or None
        refunded, ref_used = refund_report_charge(
            CreditService().refund_ledgered, user["id"], amount,
            ticker=ticker, report_id=row.get("id") or report_id,
            reason="report_refund_deleted", allow_legacy_ref=False,
        )
        if refund_did_not_happen(refunded):
            logger.error(
                "REFUND LEAK: user=%s deleted in-flight report=%s (%s, ref_id=%s) charged %s "
                "credits; the claim committed but its reply was lost and the refund did not "
                "happen (outcome=%s) — manual credit correction needed",
                user["id"], report_id, ticker, ref_used, amount, _outcome_name(refunded),
            )
        else:
            logger.warning(
                "delete_report: claim for report=%s committed despite a raised reply — "
                "refunded %s credits on re-read (user %s)", report_id, amount, user["id"],
            )
        # Same stamp as the CAS winner's. This re-read may be replaying an EARLIER delete's
        # settled refund: `record_refund_outcome` never lets an unconfirmed label overwrite a
        # confirmed one, so a replay that cannot prove the refund leaves "refunded" standing.
        record_refund_outcome(
            supabase, report_id, refunded, user_id=user["id"],
            replayable=isinstance(ref_used, ChargeRef),
        )
        return {"message": "Report deleted successfully",
                "outcome": "refund_failed" if refund_did_not_happen(refunded) else "refunded"}
    return make_error_response(
        ErrorCode.SYSTEM_BUSY,
        message=f"report {report_id}: refund claim failed transiently; nothing was deleted",
        user_message=_REPORT_DELETE_FAILED,
        details={"report_id": report_id, "step": "delete_claim"},
    )


# ── List Personas ────────────────────────────────────────────────────────────

# The order the persona row renders in — Research's "Analysis Persona" cards, the Reports
# filter chips and Settings → Default Analyst all follow the served list.
#
# ⚠️ Pinned HERE, in code, because the database cannot hold it. `agent_personas` has no ordering
# column and `get_personas` used to carry no ORDER BY, so the list came back in Postgres HEAP
# order — and an UPDATE writes the new row version at the end of the heap. Migration 155's
# Growth Hunter rename did exactly that on 2026-08-29: Growth Hunter silently moved from third
# to LAST (measured: buffett, wood, ackman, burry, lynch), with nobody having asked for it. Any
# future UPDATE to any persona row would have reshuffled the screen again.
#
# Keep `_FALLBACK_PERSONAS` below and iOS `AnalysisPersona.allCases` in this same order — the
# iOS list is what paints before this response lands, so a mismatch makes the cards visibly
# jump. `tests/test_persona_display_order.py` fails the build if any of the three drift.
_PERSONA_DISPLAY_ORDER: Tuple[str, ...] = (
    "warren_buffett",   # The Quality Compounder
    "peter_lynch",      # The Growth Hunter — second, right after Quality (developer, 2026-09-23)
    "cathie_wood",      # The Disruption Seeker
    "bill_ackman",      # The Activist Concentrator
    "michael_burry",    # The Deep Value Skeptic
)


def _in_display_order(personas: List[dict]) -> List[dict]:
    """`personas` sorted into `_PERSONA_DISPLAY_ORDER`.

    A key the order does not know (a persona seeded before this constant is updated) goes
    AFTER every known one, ordered by name and then key — deterministic, rather than wherever
    Postgres happened to put its row. `sorted` is stable, so exact duplicates keep their
    relative order. Missing or null `key`/`name` fields sort as unknown / empty rather than
    raising: this runs on every Research-tab load, and a malformed row must not 500 the list.
    """
    rank = {key: i for i, key in enumerate(_PERSONA_DISPLAY_ORDER)}
    unknown = len(rank)
    return sorted(
        personas,
        key=lambda p: (
            rank.get(p.get("key"), unknown),
            str(p.get("name") or ""),
            str(p.get("key") or ""),
        ),
    )


# Hardcoded fallback that mirrors the iOS AnalysisPersona.allCases keys, in
# `_PERSONA_DISPLAY_ORDER` (warren_buffett / peter_lynch / cathie_wood / bill_ackman /
# michael_burry).
# Returned when the agent_personas Supabase query fails so the iOS app keeps working
# instead of falling back to its own offline defaults. Field names are
# snake_case to match the iOS BackendPersona CodingKeys.
#
# The copy (name / tagline / description) must equal migration 187's rows and the iOS
# `AnalysisPersona` fallbacks (ResearchModels.swift), and must make no suitability claim
# ("Ideal for conservative investors", "Safe") and echo no investor's catchphrase.
# tests/test_persona_display_parity.py pins all three.
_FALLBACK_PERSONAS: List[dict] = [
    {
        "id": "fallback-warren_buffett",
        "key": "warren_buffett",
        "name": "The Quality Compounder",
        "tagline": "Durable, Long-term Value",
        "description": (
            "Focuses on fundamental value, durable moats, consistent earnings, "
            "and long-term competitive advantages, and asks for a margin of "
            "safety on price."
        ),
        "icon_name": "building.columns.fill",
        "accent_color": "3B82F6",
        "is_active": True,
    },
    {
        "id": "fallback-peter_lynch",
        "key": "peter_lynch",
        "name": "The Growth Hunter",
        "tagline": "Growth at a Reasonable Price",
        "description": (
            "Looks for growth at a reasonable price (GARP), weighing earnings "
            "growth against valuation, with a focus on understandable businesses."
        ),
        "icon_name": "chart.line.uptrend.xyaxis",
        "accent_color": "06B6D4",
        "is_active": True,
    },
    {
        "id": "fallback-cathie_wood",
        "key": "cathie_wood",
        "name": "The Disruption Seeker",
        "tagline": "Disruptive Innovation",
        "description": (
            "Emphasizes disruptive innovation, emerging technologies, and "
            "high-growth potential companies that could reshape industries."
        ),
        "icon_name": "bolt.fill",
        "accent_color": "A855F7",
        "is_active": True,
    },
    {
        "id": "fallback-bill_ackman",
        "key": "bill_ackman",
        "name": "The Activist Concentrator",
        "tagline": "Activist Value",
        "description": (
            "Takes concentrated positions in high-quality businesses, uses "
            "activist strategies to unlock value, and focuses on companies "
            "with durable competitive advantages."
        ),
        "icon_name": "megaphone.fill",
        "accent_color": "F97316",
        "is_active": True,
    },
    {
        "id": "fallback-michael_burry",
        "key": "michael_burry",
        "name": "The Deep Value Skeptic",
        "tagline": "Contrarian Deep Value",
        "description": (
            "A contrarian skeptic who hunts deeply undervalued, out-of-favor "
            "companies with a large margin of safety, scrutinizes the balance "
            "sheet for hidden risk, and is wary of hype, crowded trades, and "
            "expensive darlings."
        ),
        "icon_name": "magnifyingglass",
        "accent_color": "DC2626",
        "is_active": True,
    },
]


@router.get("/personas")
async def get_personas(
    supabase: Client = Depends(get_supabase),
):
    """Get all active investor personas (signed-in callers only).

    Not public: this router carries `Depends(get_current_user_id)` (the account-only wall,
    auth.md §1a), so a signed-out call answers 401 AUTH_REQUIRED before reaching here.

    Resilient to DB failures: if the Supabase query throws (missing
    column, RLS deny, network blip), the endpoint logs the underlying
    error verbatim and returns the static fallback list so the iOS app
    keeps rendering valid persona keys instead of seeing a 500.

    The SELECT lists only the 8 columns iOS actually consumes (matches
    BackendPersona Decodable in ResearchModels.swift). Don't add
    columns here unless iOS reads them — every extra column widens the
    "column does not exist" failure surface on production.
    """
    try:
        result = supabase.table("agent_personas").select(
            "id, key, name, tagline, description, "
            "icon_name, accent_color, is_active"
        ).eq("is_active", True).execute()

        if result.data:
            return _in_display_order(result.data)

        # Table reachable but empty — log + serve fallback so iOS still
        # gets the five core personas. Common when production DB hasn't
        # been seeded yet.
        logger.warning(
            "agent_personas query returned no active rows — serving "
            "hardcoded fallback list. Seed the table to make this go away."
        )
        return _in_display_order(_FALLBACK_PERSONAS)

    except Exception as e:
        # Verbose logging so Railway logs show the real cause (missing
        # column, RLS, etc.) rather than a generic 500.
        logger.error(
            f"agent_personas query failed: {type(e).__name__}: {e} — "
            f"serving hardcoded fallback list",
            exc_info=True,
        )
        return _in_display_order(_FALLBACK_PERSONAS)


# ── Trending Analyses ────────────────────────────────────────────────────────


@router.get("/trending", response_model=List[TrendingAnalysisResponse])
async def get_trending_analyses():
    """
    Get trending sectors based on recent research activity.
    Aggregates the last 30 days of completed reports, grouped by sector.
    Returns the top sectors with their most-researched companies.
    Public endpoint — no auth required.
    """
    from app.services.trending_service import TrendingService

    service = TrendingService()
    themes = await service.get_trending()

    # Strip internal `raw_count` field before returning
    return [
        {k: v for k, v in theme.items() if k != "raw_count"}
        for theme in themes
    ]


# ── Background Task ──────────────────────────────────────────────────────────


class _PdfRowGone(Exception):
    """The report's row is gone (deleted, or no longer this user's) — its PDF is never stored,
    and an object already uploaded for it is removed."""


class _PdfDataMissing(Exception):
    """The report's row holds no usable `ticker_report_data` to render."""


class _PdfRenderCancelled(Exception):
    """The render a caller was WAITING on was cancelled (in practice: process shutdown) while
    the caller itself was not. A failure of the render, never the caller's own cancellation:
    the caller serves the stored file, answers "failed" or answers the PDF's error contract."""


# Per-report single-flight for PDF renders: (report_id, variant) → the leader task. Variant
# "stored:<user_id>" = render + upload + row write of the stored (FULL) file — the eager render
# after a report completes, POST /pdf/regenerate and GET /pdf's stale re-render all go through
# it; "locked:<plan>" = a plan without Congress's on-request copy (never stored). Process-local:
# correct under ONE uvicorn worker (tests/test_deploy_command_parity.py).
_PDF_RENDERS: Dict[Tuple[str, str], "asyncio.Task[bytes]"] = {}


def _pdf_flight_leader(
    key: Tuple[str, str], start: Callable[[], Awaitable[bytes]],
) -> "asyncio.Task[bytes]":
    """The leader task of ``key``'s single-flight: the one in flight on this loop, else a new
    one started from ``start``. Synchronous, so a caller can hold the very task it waits on."""
    loop = asyncio.get_running_loop()
    task = _PDF_RENDERS.get(key)
    if task is None or task.done() or task.get_loop() is not loop:
        task = loop.create_task(start(), name=f"report-pdf:{key[0]}:{key[1]}")
        _PDF_RENDERS[key] = task
        task.add_done_callback(functools.partial(_pdf_render_settled, key))
    else:
        logger.info(
            "Report PDF: joining the in-flight %s render of report_id=%s", key[1], key[0],
        )
    return task


async def _pdf_single_flight(
    key: Tuple[str, str], start: Optional[Callable[[], Awaitable[bytes]]],
    *, leader: Optional["asyncio.Task[bytes]"] = None,
) -> bytes:
    """ONE render per ``key`` at a time. The leader is its own task (`create_task`, never a
    caller's frame), so a caller that is cancelled or times out only stops waiting: the render
    goes on for everyone else. Every caller awaits it through `asyncio.shield` and gets the
    same bytes or the same exception. The entry leaves the map when the task ends, so nothing
    is cached: the next call after a failure renders again.

    ``leader``: the task `_pdf_flight_leader(key, start)` already gave the caller, awaited as
    it is (the locked open and the stale re-render, which must still hold it after their own
    wait ran out); ``start`` may then be None.

    `asyncio.CancelledError` reaches a caller only when THAT caller was cancelled
    (`Task.cancelling()`). A cancelled LEADER reaches every caller still waiting as
    `_PdfRenderCancelled`: a failed render, never a cancellation it did not ask for (an
    un-cancelled request re-raising CancelledError ends as a bare ASGI 500)."""
    if leader is not None:
        task = leader
    elif start is not None:
        task = _pdf_flight_leader(key, start)
    else:
        raise ValueError(f"_pdf_single_flight({key}) needs a leader or a start")
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        caller = asyncio.current_task()
        if caller is None or caller.cancelling() or not task.cancelled():
            raise
        logger.warning(
            "Report PDF: the %s render of report_id=%s was cancelled under a caller that was "
            "not — answered as a failed render", key[1], key[0],
        )
        raise _PdfRenderCancelled(
            f"the {key[1]} render of report_id={key[0]} was cancelled"
        ) from None


def _pdf_render_settled(key: Tuple[str, str], task: "asyncio.Task[bytes]") -> None:
    if _PDF_RENDERS.get(key) is task:
        del _PDF_RENDERS[key]
    if task.cancelled():
        logger.warning(
            "Report PDF: the %s render of report_id=%s was cancelled", key[1], key[0],
        )
        return
    # Retrieved so a leader whose callers all stopped waiting is never reported as "Task
    # exception was never retrieved": the leader logged it at its step, each caller on receipt.
    task.exception()


async def _mark_pdf_failed(supabase: Client, report_id: str, user_id: str, step: str) -> None:
    try:
        await sb_exec(
            supabase.table("research_reports").update({"pdf_status": "failed"})
            .eq("id", report_id).eq("user_id", user_id)
        )
    except Exception as e:
        logger.error(
            "Report PDF: could not record pdf_status='failed' for report_id=%s user=%s after "
            "step=%s (%s: %s) — it stays 'pending'; GET answers REPORT_NOT_READY and the app's "
            "regenerate renders it again",
            report_id, user_id, step, type(e).__name__, e,
        )


async def _store_report_pdf(
    report_id: str, user_id: str, supabase: Client, *, stale_only: bool = False,
) -> bytes:
    """THE stored render of one report, run ONLY as the leader of
    `_pdf_single_flight((report_id, "stored:<user_id>"), …)`: read the row, render the FULL
    report at the current `PDF_RENDER_VERSION`, upload, write the row, remove the previous file.
    Returns the new bytes.

    ``stale_only`` (GET's stale re-render): a row that already holds the CURRENT version's file
    — an earlier render stored it after this open read the stale row — is served by
    downloading that file, never rendered a second time (a failed download renders).

    * Every Supabase call off the event loop (`sb_exec` / `asyncio.to_thread`), every write
      conditional on (id, user_id).
    * A row that is not 'ready' is marked 'pending' first; a failure then records 'failed'.
      A row that IS ready (a stale file being re-rendered) keeps 'ready' and its old file on a
      failure, so GET keeps serving it.
    * The row write matching nothing (the report or the account was deleted mid-render) removes
      the object just uploaded (best-effort, logged) and raises `_PdfRowGone`.
    * After a successful write, the previous file (the key the row named) is removed when it is
      this report's object (`is_report_pdf_object`, any owner prefix: the row proves it is
      this report's, and a guest-era key outside the account's deletion prefix would otherwise
      lose its only handle). A previous file that is NOT removed while outside
      `reports/<user_id>/` is logged at ERROR with its full key, for removal by hand.
    * Cancelled (shutdown): logged and re-raised with NO write — the row stays 'pending', so
      GET answers REPORT_NOT_READY and the app's one regenerate renders it again."""
    from datetime import datetime, timezone

    from app.services.pdf_report_service import (
        generate_and_store_pdf,
        is_removable_pdf_path,
        remove_stored_pdf,
    )

    step = "read_row"
    # None until the row is read: a failed read writes nothing (the row may hold a good file).
    was_ready: Optional[bool] = None
    try:
        result = await sb_exec(
            supabase.table("research_reports").select(
                "status, pdf_status, pdf_path, ticker_report_data, fair_value_estimate"
            ).eq("id", report_id).eq("user_id", user_id).maybe_single()
        )
        row = result.data if result else None
        if not isinstance(row, dict) or row.get("status") == "deleted":
            raise _PdfRowGone(f"no live research_reports row id={report_id} for user={user_id}")
        old_path = row.get("pdf_path")
        was_ready = row.get("pdf_status") == "ready" and bool(old_path)
        if stale_only and was_ready and is_current_pdf_path(old_path, user_id, report_id):
            step = "download_current"
            try:
                current = await asyncio.to_thread(
                    supabase.storage.from_("research-pdfs").download, old_path
                )
            except Exception as e:
                logger.warning(
                    "Report PDF: report_id=%s user=%s already holds the current file %s but its "
                    "download failed (%s: %s) — rendering it again",
                    report_id, user_id, old_path, type(e).__name__, e,
                )
            else:
                if isinstance(current, (bytes, bytearray)) and current:
                    logger.info(
                        "Report PDF: report_id=%s user=%s was re-rendered by an earlier render "
                        "(%s) — serving that file, no second render",
                        report_id, user_id, old_path,
                    )
                    return bytes(current)
                # An empty (or non-bytes) object is no PDF: never served as a blank 200. The
                # render below re-stores it (the upload upserts the same key).
                logger.warning(
                    "Report PDF: report_id=%s user=%s already holds the current file %s but it "
                    "downloaded with no PDF bytes (%s) — rendering it again",
                    report_id, user_id, old_path, type(current).__name__,
                )
        if not was_ready:
            step = "mark_pending"
            await sb_exec(
                supabase.table("research_reports").update({"pdf_status": "pending"})
                .eq("id", report_id).eq("user_id", user_id)
            )
        data = row.get("ticker_report_data")
        if not isinstance(data, dict) or not data:
            raise _PdfDataMissing(f"no usable ticker_report_data ({type(data).__name__})")

        step = "render_upload"
        stored = await generate_and_store_pdf(
            report_id, data, row.get("fair_value_estimate"), user_id, supabase=supabase,
        )

        step = "write_row"
        written = await sb_exec(
            supabase.table("research_reports").update({
                "pdf_path": stored.path,
                "pdf_status": "ready",
                "pdf_generated_at": datetime.now(timezone.utc).isoformat(),
            }).eq("id", report_id).eq("user_id", user_id)
        )
        if not (written.data if written is not None else None):
            step = "row_gone_cleanup"
            await remove_stored_pdf(
                supabase, stored.path, user_id=user_id, report_id=report_id, step=step,
            )
            raise _PdfRowGone(
                f"research_reports row id={report_id} user={user_id} went away during the render"
            )

        if isinstance(old_path, str) and old_path and old_path != stored.path:
            removed = await remove_stored_pdf(
                supabase, old_path, user_id=user_id, report_id=report_id,
                step="previous_file_cleanup", named_by_row=True,
            )
            if not removed and not is_removable_pdf_path(old_path, user_id, report_id):
                logger.error(
                    "Report PDF: the previous file %r of report_id=%s user=%s is OUTSIDE the "
                    "account's deletion prefix reports/%s/ and was not removed — the row now "
                    "names %s, so this log line is its only handle: remove it by hand",
                    old_path, report_id, user_id, user_id, stored.path,
                )
        logger.info(
            "Detailed-analysis PDF ready for report_id=%s user=%s → %s (was %s)",
            report_id, user_id, stored.path, old_path,
        )
        return stored.content
    except asyncio.CancelledError:
        logger.warning(
            "Report PDF render cancelled at step=%s for report_id=%s user=%s — nothing written: %s",
            step, report_id, user_id,
            "pdf_status stays 'ready' and the stored file is served as it is" if was_ready
            else "pdf_status stays 'pending', so the next open answers REPORT_NOT_READY and "
                 "the app's regenerate renders it again" if was_ready is False
            else "the row was never read",
        )
        raise
    except _PdfRowGone as e:
        logger.warning(
            "Report PDF not stored at step=%s for report_id=%s user=%s: %s",
            step, report_id, user_id, e,
        )
        raise
    except Exception as e:
        logger.error(
            "Report PDF render failed at step=%s for report_id=%s user=%s (report unaffected; "
            "%s): %s: %s",
            step, report_id, user_id,
            "the stored file stays as it is" if was_ready
            else "recording pdf_status='failed'" if was_ready is False
            else "the row was never read, nothing written",
            type(e).__name__, e, exc_info=not isinstance(e, _PdfDataMissing),
        )
        if was_ready is False:
            await _mark_pdf_failed(supabase, report_id, user_id, step)
        raise


async def _generate_report_pdf(report_id: str, user_id: str) -> str:
    """Render + store the report's detailed-analysis PDF (after a report completes, and for
    POST .../pdf/regenerate), through the report's single-flight: a render already in flight
    for it is joined, never duplicated. Best-effort: never raises (the report is already
    'completed' and must not be rolled back) — answers "ready", "failed" (logged; the row says
    'failed', or keeps its older file; a cancelled render leaves it 'pending') or "gone" (the
    row went away). Cancellation of THIS caller is logged and re-raised; the render itself goes
    on. A cancelled RENDER under a caller that was not cancelled is "failed"
    (`_PdfRenderCancelled`), never a CancelledError the caller did not ask for."""
    from app.database import get_supabase

    try:
        await _pdf_single_flight(
            (report_id, f"stored:{user_id}"),
            lambda: _store_report_pdf(report_id, user_id, get_supabase()),
        )
    except asyncio.CancelledError:
        logger.warning(
            "PDF generation for report_id=%s user=%s: the caller was cancelled while waiting "
            "(the render, if it had started, goes on)", report_id, user_id,
        )
        raise
    except _PdfRowGone as e:
        logger.warning(
            "PDF generation for report_id=%s user=%s: nothing stored, the report row went "
            "away (%s)", report_id, user_id, e,
        )
        return "gone"
    except Exception as e:
        logger.warning(
            "PDF generation failed for report_id=%s user=%s (report unaffected): %s: %s",
            report_id, user_id, type(e).__name__, e,
        )
        return "failed"
    return "ready"

async def _run_research_task(
    report_id: str, ticker: str, persona_key: str, user_id: str
):
    """
    Async background task: runs the full multi-agent research pipeline.

    On failure: marks the report 'failed', persists a structured error
    blob, refunds the credits charged in /generate, and flips
    `is_refunded` so iOS renders the "[Refunded]" chip — all through ONE
    claim (`claim_and_mark_failed`); an uncharged row whose claim matched
    nothing is marked failed by `_fail_unclaimed_row`.
    """
    try:
        from app.services.research_service import ReportAbandonedError, ResearchService

        service = ResearchService()
        delivered = await service.generate_report(report_id, ticker, persona_key, user_id)

        # Eagerly render the detailed-analysis PDF now that the report is
        # 'completed'. Isolated + best-effort: _generate_report_pdf swallows
        # all its own errors, so a PDF failure never reaches the outer except
        # below (which would wrongly mark the report failed + refund credits).
        # Only for a DELIVERED row: a result dropped because the row was already
        # reconciled or deleted used to get `pdf_status` stamped onto it anyway.
        if delivered:
            await _generate_report_pdf(report_id, user_id)
        else:
            logger.info(
                "Research task for %s (%s/%s) produced no delivery — skipping the PDF",
                report_id, ticker, persona_key,
            )
    except ReportAbandonedError as e:
        # The row was deleted while queued; the DELETE already refunded it. Nothing to
        # mark, nothing to refund, nothing for Sentry — the service logged it at info.
        logger.info("Research task for %s abandoned: %s", report_id, e)
    except Exception as e:
        # Include the exception type so future debugging shows e.g.
        # "KeyError: profile" instead of just "profile" — the type is
        # what tells you whether it's an FMP miss, a JSON parse, etc.
        # A degraded report is handled, not unexpected: its cause logged its own ERROR, and
        # it is refunded below (the same rule as `generate_report`; change both together).
        degraded_report = isinstance(e, DegradedReportError)
        logger.log(
            logging.WARNING if degraded_report else logging.ERROR,
            "Research task failed for %s (%s/%s): %s: %s",
            report_id, ticker, persona_key, type(e).__name__, e,
            exc_info=not degraded_report,
        )
        # Build a structured error blob (error_code, user_message,
        # underlying, etc.) and stash it as JSON in error_message.
        # `_split_structured_error` in the status endpoint unpacks it.
        body = error_body_from_exception(
            e,
            ticker=ticker,
            persona=persona_key,
            step="research_task",
            extra_details={"report_id": report_id},
        )
        # Mark failed + refund through the shared claim-then-refund primitive.
        # ONE atomic compare-and-set on `is_refunded` flips the row to 'failed' AND
        # decides the refund, so this worker path and the reconciliation sweep can
        # never double-refund the same report — and 'failed' is never visible before
        # the refund was claimed (`generate_report` no longer pre-stamps it).
        claimed = await claim_and_mark_failed(report_id, body)
        if not claimed:
            # The claim matched nothing (or raised and its re-read found nothing claimed).
            # Since generate_report stopped pre-stamping 'failed', an UNCHARGED row (the CAS
            # filters credits_charged > 0) would otherwise sit 'processing' forever — so one
            # off-loop re-read decides whether this worker must still mark it failed.
            await asyncio.to_thread(_fail_unclaimed_row, report_id, body)


def _fail_unclaimed_row(report_id: str, body: Dict[str, Any]) -> None:
    """After a refund claim that did not land: mark an UNCHARGED stranded row failed.

    SYNC (runs in a worker thread). Never raises. Three cases, decided by one read:
      * terminal (completed / failed / deleted) — someone else settled it; nothing to do;
      * still in flight and CHARGED — the claim did not land (it raised, or lost a race);
        writing 'failed' here would show 'failed' with no refund behind it, so it is left
        for the reconciliation sweep, which marks it failed AND refunds in one claim;
      * still in flight and UNCHARGED — nothing is owed, so a guarded 'failed' stamp is all
        that is missing.
    """
    from app.database import get_supabase

    supabase = get_supabase()
    try:
        res = (
            supabase.table("research_reports")
            .select("status, is_refunded, credits_charged")
            .eq("id", report_id)
            .limit(1)
            .execute()
        )
        rows = list(getattr(res, "data", None) or [])
    except Exception as e:
        logger.warning(
            "report %s: re-read after an unclaimed failure failed (%s: %s) — the "
            "reconciliation sweep decides a charged row; an uncharged one may stay in flight",
            report_id, type(e).__name__, e,
        )
        return
    row = dict(rows[0] or {}) if rows else {}
    if row.get("status") not in ("pending", "processing"):
        return
    if int(row.get("credits_charged") or 0) > 0:
        logger.warning(
            "report %s: worker failed but its refund claim did not land — left for the "
            "reconciliation sweep, which marks it failed and refunds in one claim", report_id,
        )
        return
    try:
        (
            supabase.table("research_reports")
            .update({
                "status": "failed",
                "progress": 0,
                "error_message": redact_secrets(json.dumps(body)),
            })
            .eq("id", report_id)
            .in_("status", ["pending", "processing"])
            .lte("credits_charged", 0)
            .execute()
        )
        logger.info("report %s: uncharged and unclaimed — marked failed", report_id)
    except Exception as e:
        logger.error(
            "report %s: could not mark an uncharged failed report failed (%s: %s) — it stays "
            "in flight", report_id, type(e).__name__, e, exc_info=True,
        )
