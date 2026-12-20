"""
Marketing publisher loop — the web-lifespan half of the marketing engine (design doc §12.2, §12.10).

The MEDIA WORKER (a separate Railway cron service, `marketing/main.py`) makes the day's artefacts
and records one `marketing_posts` row per outlet. THIS loop, running in the web process where the
social secrets live, is the ONLY thing that ever calls a platform (rules/marketing.md §2). Each tick:

1. **Expire** — `approved` / `pending_review` posts outside their run day or the next (ET) close
   `skipped`, and finished runs dated before yesterday close (`run_service`). Always runs.
2. **Retract** — published posts whose deletion the owner CONFIRMED in Telegram are deleted on
   their platform and marked `retracted`. Always runs: a kill switch stops new posts, never a
   takedown the owner asked for.
3. **Reconcile** (MARKETING_ENABLED) — `queued` posts whose outcome is unknown (a timeout after
   sending, a crash between the claim and the call) are checked against the platform: found →
   `published`; absent → resent where that is provably safe (Bluesky), otherwise re-checked on a
   schedule and finally ESCALATED to the owner ("It's live" / "Not posted"). Never a blind retry.
4. **Publish** (MARKETING_ENABLED) — `approved` posts of enabled platforms
   (`outlets.enabled_platforms()`): dry-run decided before any write; freshness, back-off, the
   human-approval guard and the adapter's own validation (`prepare`) before the claim; the X spend
   cap before the claim; then ONE fenced write-ahead claim (approved → queued, attempt charged,
   `metadata.publish.state = sending`) and the platform call.
5. **Telegram** (bot configured) — the review sweep (`review_service`), then the publish feed
   (`publish_feed`: "Posted …" with Retract, retract confirmations, alerts).
6. **Measure** (MARKETING_ENABLED and MARKETING_METRICS_ENABLED) — once per ET day from 06:00 ET,
   the engagement counts of our published posts into `marketing_posts.metrics`
   (`metrics_service.measure_cycle`): Bluesky from the public AppView (free); X BILLED, charged
   before each read and held under the X cap with four posts of headroom at the current post price
   ($0.015 a text post, $0.20 while MARKETING_X_ALLOW_URLS is on, an image post's price plus its upload
   and alt text while MARKETING_X_IMAGES is on — `outlet_x.metrics_headroom_micros`),
   never under DRY_RUN; Upload-Post best-effort.
7. **Reports** (bot configured) — the run-health alert (`digest_service.health_cycle`, two day jobs
   timed from the web's mirror of the worker's MARKETING_RUN_HOUR_ET): the nightly check at the first
   tick at/after the run hour + MARKETING_MAX_RUN_ATTEMPTS, capped at 23, on a posting day (22:00 ET by
   default, `marketing_run_health`), and the next day's final word at the first tick at/after the run hour
   (16:00 ET by default, `marketing_run_health_final`), which reads when that nightly check judged the
   run and speaks only when it left something unsaid or never went out. Then, with
   MARKETING_DIGEST_ENABLED, the weekly digest on Monday from 09:00 ET (`digest_service.digest_cycle`).
   Built from our own ledger only: none of them calls a platform.

Steps 6 and 7 run LAST, so they never delay a post or a review message. Each is a day-keyed job
(`metrics_service.run_day_job` over `notification_jobs.claimed_scheduled_job`): one claimed run at a
time across instances (a deploy overlaps two), recorded done for the ET day only after its work
succeeded, so a failure is retried on a later tick. Each step imports its module when it runs: a
broken module fails that step alone (`_step` logs it), never the publisher's import at boot.

Outcome rules (outlet_base): PUBLISHED → `published`; NOT_SENT (provably never left) → back to
`approved` with a back-off, `failed` after MARKETING_PUBLISH_MAX_ATTEMPTS; REFUSED (a definite 4xx)
→ `failed`; AMBIGUOUS → stays `queued` for reconcile; SUBMITTED (a middleman accepted the job —
Upload-Post) → stays `queued` (state `submitted`) and reconcile polls it. Reconcile ends FOUND →
`published`, FAILED (the platform said so) → `failed` + alert, PENDING → checked again (and polled
past the schedule while still processing, up to 24 h), ABSENT → resent only by an adapter that
proves it safe, otherwise the owner decides. A ledger failure AFTER a platform accepted a
post leaves the row `queued`/`sending` — reconcile finds the post; nothing is ever re-sent on a
guess. Every write is a fenced, merging `run_service.transition_post`.

IMAGE posts (drop 1, contract C9): before `prepare` (pure) the post's picture is resolved from our own
ledger (`outlet_base.load_post_image`) and attached to a COPY of the row (the claim stays fenced on the
row as read): a read that failed skips the post this tick, a picture that can never be right (the
wrong asset, no accepted image_post) refuses it like any guard. The calls the send makes besides the
post itself that X may bill (an X image post: its media upload and its alt text) are journaled together,
in ONE fenced write AFTER the claim and BEFORE the send (`Prepared.pre_send_charges`, Batch 1 — all or
none, so a lost write never leaves half of them journaled); the spend cap is checked for the claim's
reserve plus all of them before the claim, and if that write fails nothing is sent (the row goes back
to `approved`, its reserve refunded).

PRIMARY FIRST (Batch 3, 2026-10-20; D8): an EXTRA post — the day's video on Facebook, LinkedIn or Threads, a
platform's second post of the run (`schemas.is_extra_format`: the (platform, format) pair alone says so, no
stamp) — is not claimed while its platform's primary post of the same run (the picture/text post) is still
`pending_review`, `approved` or `queued` (_PRIMARY_OPEN; queued covers a submitted job, an unknown outcome and an
escalation). One read of that run's posts on that platform, at the extra's turn in the pass, so a primary sent
earlier in the same pass counts as sent; a read that fails holds the extra too (WARNING). A held extra counts as
`retry` (INFO "HELD"), is written nothing, and is looked at again next tick; it still expires with its day. A
REHEARSAL (MARKETING_DRY_RUN, or a rehearsal row) is never held and makes no read: it sends nothing, so there is
no order to keep, and its never-written primary would hold it all day — it is prepared like any post (its guards
run) and its "would publish" line ends with DRY_RUN_EXTRA_NOTE (round-1 fix B3S-3, 2026-10-20). Why:
Upload-Post refuses "similar content within 48 h per account/network" (undocumented beyond that line), and the
two captions are IDENTICAL since news-v26 (until news-v25 they differed only in the disclaimer; owner 2026-11-28:
every caption ends with the one sentence + date) — so the post that risks the refusal must be the second one, never
the day's working picture. The review sends the VIDEO decision first and Approve wakes this loop, so without
the hold the video would usually go first. A primary post never triggers the read. When reconcile ESCALATES a
primary whose run has an approved, live extra on its platform, the "outcome UNKNOWN" alert ends with
ESCALATION_EXTRA_NOTE — the owner's answer is what lets that video go (one read, in reconcile; a read that fails
only leaves the line out).

The loop wakes early on an Approve / confirmed Retract (`publisher_wake`).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

from app.config import settings
from app.schemas.marketing import EXTRA_VIDEO_PLATFORMS, POST_PLATFORMS, is_extra_format
from app.services.marketing import (
    outlet_base,
    outlets,
    post_copy,
    publish_clock,
    publish_feed,
    publisher_wake,
    review_service,
    studio_service,
)
from app.services.marketing.outlet_base import (
    ABSENT,
    AMBIGUOUS,
    FAILED,
    FOUND,
    GAVE_UP,
    MANUAL,
    NOT_SENT,
    PENDING,
    PUBLISHED,
    REFUSED,
    RETRACTED,
    RETRY,
    SUBMITTED,
    Adapter,
    MarketingPublishRefused,
    MediaProblem,
    Outcome,
    Prepared,
    RetractResult,
    backoff_seconds,
    scrub,
)
from app.services.marketing.run_service import (
    POSTS,
    _exec,
    _parse_ts,
    get_marketing_run_service,
    is_fresh,
    month_start_utc,
    run_date_et,
)

logger = logging.getLogger(__name__)

#: Rows each step reads per tick (bounded: the publisher runs on the single uvicorn worker).
PUBLISH_SCAN_LIMIT = 100
RECONCILE_SCAN_LIMIT = 20
RETRACT_SCAN_LIMIT = 10
#: Bluesky-style resends of an ABSENT post after an ambiguous call, at most.
MAX_RESENDS = 3
#: Delete attempts before the owner is told to remove a post by hand.
MAX_RETRACT_ATTEMPTS = 3
RETRACT_BACKOFF_SECONDS = 300
#: Cap on the per-post history kept in `metadata.publish.history`.
HISTORY_MAX = 10

#: A job a middleman still reports as PROCESSING when the schedule runs out keeps being polled (its
#: reads are free) every PENDING_REPOLL, up to PENDING_CEILING after the send, before the owner is
#: asked — "Not posted" on a job that later publishes would record a live post as failed.
PENDING_REPOLL = timedelta(hours=2)
PENDING_CEILING = timedelta(hours=24)

#: A reconcile check that found an ABSENT post it could resend safely, but whose picture's ledger rows
#: could not be read (a non-definite MediaProblem), is NOT counted against the schedule — or the last
#: check would hand a resendable post to the owner, whose only answers are live / not posted. Bounded:
#: at most MAX_RESEND_DEFERRALS such checks per post (counted across the whole schedule, carried in
#: `metadata.publish.reconcile.resend_deferrals`), each at least RESEND_DEFERRAL_RETRY after the last;
#: past that a deferral counts like any check, so a picture that never loads still reaches the owner
#: (with its error), and `is_fresh` still expires the post at the end of its window.
MAX_RESEND_DEFERRALS = 3
RESEND_DEFERRAL_RETRY = timedelta(minutes=10)

#: Batch 3 (D8): while a platform's PRIMARY post of a run is in one of these, an EXTRA post of the same run and
#: platform waits (`_extra_waits`): not decided yet, approved but unsent, or sent with its outcome still open.
#: Published, failed, rejected, skipped (expired) and retracted let the extra go.
_PRIMARY_OPEN = ("pending_review", "approved", "queued")
#: The tail of an EXTRA post's "DRY_RUN: would publish" line. A rehearsal is never held (nothing is sent, so there
#: is no order to keep), so the line itself says that a live pass would hold it (`_extra_waits`).
DRY_RUN_EXTRA_NOTE = " (live: held until its {platform} picture/text post is published or closed)"
#: The line an "outcome UNKNOWN" escalation ends with when its post is a platform's PRIMARY post and the run has an
#: APPROVED, live EXTRA video on that platform (`_escalation_extra_note`): `_extra_waits` holds that video while
#: this post is `queued`, so the owner's answer is what lets it go (round-1 integration of B3S-2, 2026-10-20).
ESCALATION_EXTRA_NOTE = "\nIts {platform} video waits for this answer."

#: In-memory: escalated posts already logged today (one ERROR per post per day, not per tick).
_escalation_logged: Dict[str, str] = {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _meta(post: Dict[str, Any]) -> Dict[str, Any]:
    return post["metadata"] if isinstance(post.get("metadata"), dict) else {}


def _pub(post: Dict[str, Any]) -> Dict[str, Any]:
    pub = _meta(post).get("publish")
    return pub if isinstance(pub, dict) else {}


def _history(post: Dict[str, Any], entry: Dict[str, Any]) -> list:
    hist = _pub(post).get("history")
    hist = list(hist) if isinstance(hist, list) else []
    hist.append(entry)
    return hist[-HISTORY_MAX:]


#: A row is live only when `metadata.dry_run` is exactly False (`create_posts` writes it on every
#: row; a row without it is never sent) — the review bot's rule, shared.
is_rehearsal = review_service.is_rehearsal


def _charge_at(row: Dict[str, Any], op_suffix: str) -> Optional[str]:
    """The time of the row's LAST journal entry whose op ends with `op_suffix` (`_create`, `_read`,
    `_delete`) — what a refund or correction of that charge is dated at, so it lands in the same
    month as the charge it reverses."""
    journal = _meta(row).get("charges")
    if not isinstance(journal, list):
        return None
    for entry in reversed(journal):
        if isinstance(entry, dict) and str(entry.get("op") or "").endswith(op_suffix) and entry.get("at"):
            return str(entry["at"])
    return None


def _alert(kind: str, text: str) -> Dict[str, Any]:
    """Metadata that makes the publish feed send `text` to the owner (once — `alert_notified_at`)."""
    return {"alert_kind": kind, "alert_text": scrub(text), "alert_at": _now().isoformat()}


def _stamp_clock(row: Dict[str, Any], kind: str) -> None:
    """Open the post's campaign's /go EARLY window (`publish_clock`, read by `smart_link.record_hit`):
    link scanners fetch a post's link in the first minutes after it goes out, many with an ordinary
    browser user agent, so taps then are counted apart. Only a LIVE row whose caption carries its OWN
    /go link (`post_copy.carries_go_link`) — a TikTok/Instagram "Link in bio." post, or an X post
    composed without a link, opens nothing. A measurement: any failure is logged and never costs the
    publish."""
    try:
        platform = row.get("platform")
        if platform not in POST_PLATFORMS or is_rehearsal(row):
            return
        if not post_copy.carries_go_link(platform, row.get("caption")):
            return
        if publish_clock.stamp(platform, kind):
            logger.info("marketing publish clock: campaign=%s early window open until %s (%s) post_id=%s",
                        platform, datetime.fromtimestamp(publish_clock.open_until(platform) or 0, timezone.utc)
                        .isoformat(), kind, row.get("id"))
    except Exception as e:
        logger.warning("marketing publish clock: could not stamp post_id=%s (%s: %s) — its /go taps count as "
                       "people", row.get("id"), type(e).__name__, e)


class _Budget:
    """A platform's monthly spend cap for ONE cycle: the month's journaled charges are read once,
    then kept as a running total. A failed read blocks the platform this cycle (fail-closed)."""

    def __init__(self, svc: Any, platform: str, budget_micros: int) -> None:
        self.svc, self.platform, self.budget = svc, platform, int(budget_micros)
        self.spent: Optional[int] = None
        self.unreadable = False

    async def allows(self, micros: int) -> bool:
        if self.budget <= 0:
            return False
        if self.spent is None and not self.unreadable:
            try:
                self.spent = await self.svc.spend_since(self.platform, month_start_utc())
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.unreadable = True
                logger.error("marketing publisher: %s spend could not be read (%s: %s) — %s is paused "
                             "this cycle", self.platform, type(e).__name__, e, self.platform, exc_info=True)
        if self.unreadable or self.spent is None:
            return False
        return self.spent + int(micros) <= self.budget

    def add(self, micros: int) -> None:
        if self.spent is not None:
            self.spent += int(micros)


def _budgets(svc: Any) -> Dict[str, _Budget]:
    from app.services.marketing import outlet_x
    return {"x": _Budget(svc, "x", outlet_x.budget_micros())}


async def _cap_alert(svc: Any, post: Dict[str, Any], budget: _Budget) -> None:
    """Tell the owner ONCE per month that the platform's cap stopped a post (the marker on a post
    row survives restarts)."""
    month = month_start_utc().strftime("%Y-%m")
    marker = f"{budget.platform}_cap_alert_month"
    try:
        if await svc.any_post_with_meta(budget.platform, marker, month):
            return
        text = (f"⚠️ {budget.platform.upper()} monthly cap reached: ${(budget.spent or 0) / 1e6:.3f} of "
                f"${budget.budget / 1e6:.2f} spent in {month}. {budget.platform.upper()} posts are paused "
                f"until next month (raise MARKETING_X_MONTHLY_BUDGET_USD on the web service to resume).")
        await svc.transition_post(str(post["id"]), expect_status="approved", observed=post, retries=1,
                                  meta={marker: month, **_alert("x_budget", text)}, unset=("alert_notified_at",))
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.warning("marketing publisher: cap alert for %s not recorded (%s: %s)", budget.platform,
                       type(e).__name__, e)


# ── step 1: publish ───────────────────────────────────────────────────────────────────────────────


async def _send(adapter: Adapter, post: Dict[str, Any], prepared: Prepared) -> Outcome:
    """`adapter.send` with a bug in OUR code read as AMBIGUOUS (the call may have gone out)."""
    try:
        return await adapter.send(post, prepared)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error("marketing publish: adapter BUG post_id=%s platform=%s key=%s (%s: %s) — left queued "
                     "for reconcile", post.get("id"), post.get("platform"), post.get("idempotency_key"),
                     type(e).__name__, e, exc_info=True)
        return Outcome(AMBIGUOUS, "bug", error=scrub(f"{type(e).__name__}: {e}"))


async def record_outcome(svc: Any, adapter: Adapter, row: Dict[str, Any], outcome: Outcome,
                         *, reserve_micros: int = 0) -> str:
    """Write one send's outcome onto a `queued` row (fenced on queued). Returns the resulting state
    (`published` / `submitted` / `approved` / `failed` / `queued`). Never raises: a ledger failure is logged with
    every id — after a PUBLISHED outcome it is the line someone reconciles by hand from."""
    post_id, platform, key = str(row["id"]), row.get("platform"), row.get("idempotency_key")
    now = _now()
    attempt = int(row.get("attempts") or 0)
    entry = {"attempt": attempt, "kind": outcome.kind, "category": outcome.category, "at": now.isoformat()}
    # The /go early window opens BEFORE the ledger write, so a post that went out but whose write
    # failed still has its scanner taps counted apart. AMBIGUOUS may be live; SUBMITTED goes live
    # seconds later (Upload-Post).
    if outcome.kind in (PUBLISHED, AMBIGUOUS):
        _stamp_clock(row, publish_clock.PUBLISHED)
    elif outcome.kind == SUBMITTED:
        _stamp_clock(row, publish_clock.SUBMITTED)
    try:
        if outcome.kind == PUBLISHED:
            updated = await svc.transition_post(
                post_id, expect_status="queued", observed=row, status="published", retries=1,
                publish={"state": "published", "category": "", "error": None, "history": _history(row, entry),
                         **outcome.publish_meta},
                external_id=outcome.external_id, external_url=outcome.external_url,
                published_at=outcome.published_at or now.isoformat(), last_error=None,
            )
            if updated is None:
                raise RuntimeError("the row was no longer queued")
            logger.info("marketing post PUBLISHED post_id=%s platform=%s key=%s external_id=%s url=%s",
                        post_id, platform, key, outcome.external_id, outcome.external_url)
            return "published"
        if outcome.kind == NOT_SENT:
            charge = None
            if outcome.refund_micros:
                # The adapter knows which of its calls went out (an X image post: the alt text may be
                # billed while the post itself never left) — its correction replaces the default.
                charge = ("refund_not_sent", int(outcome.refund_micros), _charge_at(row, "_create"))
            elif reserve_micros and outcome.category == "transport":
                # It never left: X did not bill it. Dated at the claim's charge (same month).
                charge = ("refund_not_sent", -int(reserve_micros), _charge_at(row, "_create"))
            alert = _alert(outcome.alert, f"{str(platform).upper()} post not sent ({outcome.category}): "
                           f"{outcome.error}") if outcome.alert else {}
            if attempt >= max(int(settings.MARKETING_PUBLISH_MAX_ATTEMPTS), 1):
                updated = await svc.transition_post(
                    post_id, expect_status="queued", observed=row, status="failed", retries=1, charge=charge,
                    publish={"state": "not_sent", "category": outcome.category, "error": outcome.error,
                             "history": _history(row, entry), **outcome.publish_meta},
                    meta=_alert("failed", f"❌ {str(platform).upper()} post FAILED for good after {attempt} "
                                          f"attempts that never reached the platform ({outcome.category}): "
                                          f"{outcome.error}"),
                    unset=("alert_notified_at",), last_error=outcome.error,
                )
                logger.error("marketing post FAILED (not sent, attempts exhausted) post_id=%s platform=%s key=%s: %s",
                             post_id, platform, key, outcome.error)
                return "failed" if updated else "queued"
            retry_at = outcome.retry_at or now + timedelta(seconds=backoff_seconds(attempt))
            await svc.transition_post(
                post_id, expect_status="queued", observed=row, status="approved", retries=1, charge=charge,
                publish={"state": "not_sent", "category": outcome.category, "error": outcome.error,
                         "next_attempt_at": retry_at.isoformat(), "history": _history(row, entry),
                         **outcome.publish_meta},
                meta=alert, unset=("alert_notified_at",) if alert else (), last_error=outcome.error,
            )
            logger.warning("marketing post NOT SENT post_id=%s platform=%s key=%s category=%s attempt=%d — "
                           "retry at %s: %s", post_id, platform, key, outcome.category, attempt,
                           retry_at.isoformat(), outcome.error)
            return "approved"
        if outcome.kind == REFUSED:
            charge = (("refund", int(outcome.refund_micros), _charge_at(row, "_create"))
                      if outcome.refund_micros else None)
            await svc.transition_post(
                post_id, expect_status="queued", observed=row, status="failed", retries=1, charge=charge,
                publish={"state": "refused", "category": outcome.category, "error": outcome.error,
                         "history": _history(row, entry), **outcome.publish_meta},
                meta=_alert(outcome.alert or "failed",
                            f"❌ {str(platform).upper()} refused the post ({outcome.category}): {outcome.error}"),
                unset=("alert_notified_at",), last_error=outcome.error,
            )
            logger.error("marketing post REFUSED post_id=%s platform=%s key=%s category=%s: %s",
                         post_id, platform, key, outcome.category, outcome.error)
            return "failed"
        if outcome.kind == SUBMITTED:
            # A middleman accepted the job: not published until its result says so. Stays queued;
            # reconcile polls the job by our own request id.
            await svc.transition_post(
                post_id, expect_status="queued", observed=row, retries=1,
                publish={"state": "submitted", "category": "", "error": None, "history": _history(row, entry),
                         **outcome.publish_meta},
                last_error=None,
            )
            logger.info("marketing post SUBMITTED post_id=%s platform=%s key=%s — waiting for the platform result",
                        post_id, platform, key)
            return "submitted"
        # AMBIGUOUS — the platform may have it. Stays queued; reconcile decides.
        await svc.transition_post(
            post_id, expect_status="queued", observed=row, retries=1,
            publish={"state": "unknown", "category": outcome.category, "error": outcome.error,
                     "history": _history(row, entry), **outcome.publish_meta},
            last_error=outcome.error,
        )
        logger.warning("marketing post OUTCOME UNKNOWN post_id=%s platform=%s key=%s category=%s — left "
                       "queued for reconcile: %s", post_id, platform, key, outcome.category, outcome.error)
        return "queued"
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if outcome.kind == PUBLISHED:
            logger.error(
                "marketing post PUBLISHED BUT LEDGER WRITE FAILED post_id=%s platform=%s key=%s external_id=%s "
                "external_url=%s: %s: %s — row left queued; reconcile will find it", post_id, platform, key,
                outcome.external_id, outcome.external_url, type(e).__name__, e, exc_info=True)
        else:
            logger.error("marketing post outcome %s NOT RECORDED post_id=%s platform=%s key=%s: %s: %s — row "
                         "left queued for reconcile", outcome.kind, post_id, platform, key, type(e).__name__, e,
                         exc_info=True)
        return "queued"


async def _with_image(post: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[MediaProblem]]:
    """(the row to `prepare`, a problem with its picture). A non-image post is returned as it is. An
    image post gets a COPY with its resolved picture attached (`outlet_base.POST_IMAGE_KEY`) — the
    claim and every write stay fenced on the row as read. A bug in the loader reads as a retryable
    problem (logged with the stack), never as a picture."""
    if post.get("format") != "image":
        return post, None
    try:
        image = await outlet_base.load_post_image(post)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error("marketing publisher: post image loader BUG post_id=%s platform=%s (%s: %s)", post.get("id"),
                     post.get("platform"), type(e).__name__, e, exc_info=True)
        return post, MediaProblem(f"the picture could not be resolved ({type(e).__name__})")
    if isinstance(image, MediaProblem):
        return post, image
    return {**post, outlet_base.POST_IMAGE_KEY: image}, None


async def _pre_send(svc: Any, adapter: Adapter, row: Dict[str, Any], prepared: Prepared,
                    budget: Optional["_Budget"]) -> Optional[Dict[str, Any]]:
    """Journal `prepared.pre_send_charges` (the calls the send makes besides the post that X may bill —
    an X image post's media upload and alt text) in ONE fenced write on the CLAIMED row, before the
    send: the write-ahead of those calls, all or none (two writes could leave half of them journaled,
    and the refund the outcome computes from all of them would then reverse a charge never made).
    Returns the row to send, or None when nothing may be sent — then a failed write puts the row back
    to `approved` (NOT_SENT, the claim's reserve refunded; nothing left this process), and a row no
    longer queued is left to whoever moved it."""
    charges = prepared.pre_send_charges
    ops = "+".join(name for name, _micros in charges)    # for the log lines
    error: Optional[str] = None
    charged: Optional[Dict[str, Any]] = None
    try:
        charged = await svc.transition_post(str(row["id"]), expect_status="queued", observed=row, retries=1,
                                            charges=charges)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
        logger.error("marketing publisher: pre-send charge %s NOT journaled post_id=%s platform=%s key=%s (%s) — "
                     "nothing sent", ops, row.get("id"), row.get("platform"), row.get("idempotency_key"), error,
                     exc_info=True)
    if charged is not None:
        if budget is not None:
            budget.add(prepared.pre_send_micros)
        return charged
    if error is None:
        logger.error("marketing publisher: post_id=%s platform=%s left `queued` before its pre-send charge %s — "
                     "nothing sent", row.get("id"), row.get("platform"), ops)
        return None
    await record_outcome(svc, adapter, row, Outcome(
        NOT_SENT, "ledger", error=scrub(f"the {ops} charge could not be journaled ({error}); nothing was sent"),
        refund_micros=-int(prepared.reserve_micros)), reserve_micros=prepared.reserve_micros)
    return None


async def _extra_waits(svc: Any, post: Dict[str, Any]) -> bool:
    """Must the EXTRA post `post` wait for its platform's primary post (Batch 3, D8 — primary first)? ONE read of
    the run's posts on that platform; True while any OTHER post there that is not itself an extra is still open
    (_PRIMARY_OPEN). A read that fails, or a row that names no run to read by, holds it too (WARNING): the second
    post is the one that may take Upload-Post's similar-content refusal, never the day's working picture.
    Called only for a LIVE extra — a primary post never makes this read, nor does a rehearsal (nothing is sent)."""
    post_id, platform, run_id = post.get("id"), post.get("platform"), post.get("run_id")
    try:
        if not run_id:
            raise ValueError("the post names no run")
        # Bounded by the schema, so no LIMIT that could cut the primary off: one row per format at most
        # (UNIQUE (run_id, platform, format)), read through the run_id index.
        res = await _exec(svc.sb.table(POSTS).select("id,format,status").eq("run_id", str(run_id))
                          .eq("platform", str(platform)), op="publish_extra_siblings", post_id=post_id, run_id=run_id)
        rows = getattr(res, "data", None)
        if not isinstance(rows, list):
            raise ValueError(f"the read answered {type(rows).__name__}, not a list of rows")
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.warning("marketing publisher: post_id=%s platform=%s run_id=%s — its %s picture/text post could not "
                       "be read (%s: %s); held this tick (primary first)", post_id, platform, run_id, platform,
                       type(e).__name__, e)
        return True
    for row in rows:
        if not isinstance(row, dict) or str(row.get("id")) == str(post_id):
            continue
        if not is_extra_format(platform, row.get("format")) and row.get("status") in _PRIMARY_OPEN:
            return True
    return False


async def _refuse(svc: Any, post: Dict[str, Any], err: MarketingPublishRefused) -> None:
    """The adapter's guard refused an approved post: `failed` without a claim or a platform call."""
    text = scrub(err)
    updated = await svc.transition_post(
        str(post["id"]), expect_status="approved", observed=post, status="failed", retries=1,
        publish={"state": "refused", "category": getattr(err, "category", "guard"), "error": text},
        meta=_alert("failed", f"❌ {str(post.get('platform')).upper()} post not published — {text}"),
        unset=("alert_notified_at",), last_error=text,
    )
    logger.error("marketing post REFUSED BY GUARD post_id=%s platform=%s key=%s recorded=%s: %s",
                 post.get("id"), post.get("platform"), post.get("idempotency_key"), updated is not None, text)


async def publish_cycle() -> Dict[str, int]:
    """One publish pass. Returns counters for the tick's log line (and tests)."""
    svc = get_marketing_run_service()
    counters = {"approved_waiting": 0, "published": 0, "submitted": 0, "failed": 0, "skipped": 0,
                "retry": 0, "unknown": 0, "capped": 0}
    platforms = outlets.enabled_platforms()
    if not platforms:
        approved = await svc.list_posts("approved", limit=PUBLISH_SCAN_LIMIT)
        counters["approved_waiting"] = len(approved)
        if approved:
            logger.info("marketing publisher: %d approved post(s) waiting, no platform enabled "
                        "(MARKETING_PUBLISH_PLATFORMS=%r) — nothing sent", len(approved),
                        settings.MARKETING_PUBLISH_PLATFORMS)
        return counters

    # Only rows an enabled adapter can send — and, live, only non-rehearsal rows — are fetched: the
    # filter runs IN the query, before its LIMIT (the starvation lesson, run_service.list_posts).
    dry_switch = bool(settings.MARKETING_DRY_RUN)
    approved = await svc.list_posts("approved", limit=PUBLISH_SCAN_LIMIT, platforms=platforms,
                                    live_only=not dry_switch)
    counters["approved_waiting"] = len(approved)
    now = _now()
    today = run_date_et(now)
    budgets = _budgets(svc)
    alerted = set()
    for post in approved:
        post_id, platform = str(post["id"]), str(post.get("platform"))
        adapter = outlets.adapter_for(platform)
        if adapter is None:
            continue
        if not is_fresh(post, today):
            counters["skipped"] += 1    # the expiry step closes it
            continue
        if post.get("approved_by") == "auto":
            # A human approves every post until the judge round deliberately removes this guard
            # (MARKETING_AUTO_PUBLISH flipped by mistake must not publish unread text).
            logger.warning("marketing publisher: post_id=%s platform=%s was AUTO-approved — not published "
                           "(human approval is required)", post_id, platform)
            counters["skipped"] += 1
            continue
        not_before = _parse_ts(_pub(post).get("next_attempt_at"))
        if not_before is not None and now < not_before:
            counters["retry"] += 1
            continue
        dry = dry_switch or is_rehearsal(post)
        extra = is_extra_format(platform, post.get("format"))
        if extra and not dry and await _extra_waits(svc, post):
            # Batch 3 (D8): the platform's picture/text post of this run goes first; nothing is written. Never in a
            # rehearsal (round-1 fix B3S-3): a dry pass sends nothing, so there is no order to keep — and its primary,
            # never written, would stay `approved` and hold the extra all day, so the rehearsal never prepared it.
            # A rehearsal extra is prepared like any post (its guards run) and its line says that, live, it waits.
            logger.info("marketing publisher: post_id=%s platform=%s format=%s HELD: waits for its %s picture/text "
                        "post", post_id, platform, post.get("format"), platform)
            counters["retry"] += 1
            continue
        if not adapter.available():
            counters["retry"] += 1
            continue
        target, media_problem = await _with_image(post)
        if media_problem is not None and not media_problem.definite:
            # A ledger read that failed: nothing claimed, nothing written — the next tick tries again.
            logger.warning("marketing publisher: post_id=%s platform=%s — its picture could not be resolved "
                           "this tick: %s", post_id, platform, media_problem.error)
            counters["retry"] += 1
            continue
        try:
            if media_problem is not None:
                raise MarketingPublishRefused(f"{platform}: {media_problem.error}", category="media")
            prepared = adapter.prepare(target)
        except MarketingPublishRefused as e:
            if dry:
                logger.info("marketing publisher DRY_RUN: would REFUSE post_id=%s platform=%s: %s",
                            post_id, platform, scrub(e))
                counters["skipped"] += 1
                continue
            try:
                await _refuse(svc, post, e)
            except asyncio.CancelledError:
                raise
            except Exception as err:   # one row's ledger error never stops the rows behind it
                logger.error("marketing publisher: refusal NOT recorded post_id=%s platform=%s (%s: %s)",
                             post_id, platform, type(err).__name__, err, exc_info=True)
            counters["failed"] += 1
            continue
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # A bug in OUR validation for this one row (malformed metadata …): before any claim or
            # platform call, so it is safe to skip — and it must never stop the posts behind it.
            logger.error("marketing publisher: prepare() BUG post_id=%s platform=%s key=%s (%s: %s) — "
                         "skipped this tick", post_id, platform, post.get("idempotency_key"),
                         type(e).__name__, e, exc_info=True)
            counters["skipped"] += 1
            continue
        if dry:
            # Decided BEFORE the claim: a rehearsal touches no row at all.
            logger.info("marketing publisher DRY_RUN: would publish post_id=%s platform=%s key=%s %s%s",
                        post_id, platform, post.get("idempotency_key"), prepared.summary,
                        DRY_RUN_EXTRA_NOTE.format(platform=platform) if extra else "")
            counters["skipped"] += 1
            continue
        budget = budgets.get(platform)
        # The claim's reserve PLUS every pre-send charge (an X image post: the upload and the alt text):
        # all of them are journaled before the send.
        need = int(prepared.reserve_micros) + prepared.pre_send_micros
        if budget is not None and need > 0 and not await budget.allows(need):
            counters["capped"] += 1
            if platform not in alerted and not budget.unreadable:
                alerted.add(platform)
                await _cap_alert(svc, post, budget)
            continue
        attempt = int(post.get("attempts") or 0) + 1
        try:
            claimed = await svc.claim_post(
                post_id, observed=post,
                publish={"attempt": attempt, "started_at": _now().isoformat(), "state": "sending",
                         "text_sha256": prepared.text_sha256, "next_attempt_at": None, "reconcile": None,
                         **prepared.publish_meta},
                charge=(f"{platform}_create", prepared.reserve_micros) if prepared.reserve_micros else None,
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # Nothing was sent. If the claim did land (a lost response), the row is queued/sending and
            # reconcile settles it; either way the rows behind it go on.
            logger.error("marketing publisher: claim FAILED post_id=%s platform=%s key=%s (%s: %s)", post_id,
                         platform, post.get("idempotency_key"), type(e).__name__, e, exc_info=True)
            counters["skipped"] += 1
            continue
        if claimed is None:
            counters["skipped"] += 1    # another tick / container took it, or it changed meanwhile
            continue
        if budget is not None and prepared.reserve_micros:
            budget.add(prepared.reserve_micros)
        if prepared.pre_send_charges:
            charged = await _pre_send(svc, adapter, claimed, prepared, budget)
            if charged is None:
                counters["retry"] += 1
                continue
            claimed = charged
        outcome = await _send(adapter, claimed, prepared)
        state = await record_outcome(svc, adapter, claimed, outcome, reserve_micros=prepared.reserve_micros)
        if outcome.kind == PUBLISHED:
            counters["published"] += 1
        elif state == "submitted":
            counters["submitted"] += 1
        elif state == "failed":
            counters["failed"] += 1
        elif state == "approved":
            counters["retry"] += 1
        else:
            counters["unknown"] += 1
    return counters


# ── step 2: reconcile ──────────────────────────────────────────────────────────────────────────


async def _escalation_extra_note(svc: Any, row: Dict[str, Any]) -> str:
    """ESCALATION_EXTRA_NOTE for an escalated PRIMARY post (`row`) whose run has an APPROVED, live extra video on the
    same platform — the video `_extra_waits` holds while this post is queued (Batch 3, D8) — else "". One read of
    the run's posts on that platform, made only for a primary on a platform that can carry an extra
    (EXTRA_VIDEO_PLATFORMS); an extra still waiting for its review, already sent or closed, or a rehearsal row (never
    held, B3S-3) adds nothing. A read that fails, or answers no list, leaves the note out (WARNING): the escalation
    never waits on it. Never raises but for a cancellation."""
    platform, run_id, post_id = row.get("platform"), row.get("run_id"), row.get("id")
    if platform not in EXTRA_VIDEO_PLATFORMS or is_extra_format(platform, row.get("format")) or not run_id:
        return ""
    try:
        # Bounded by the schema (UNIQUE (run_id, platform, format)), as `_extra_waits`'s read is.
        res = await _exec(svc.sb.table(POSTS).select("id,format,status,metadata").eq("run_id", str(run_id))
                          .eq("platform", str(platform)), op="escalate_extra_siblings", post_id=post_id, run_id=run_id)
        rows = getattr(res, "data", None)
        if not isinstance(rows, list):
            raise ValueError(f"the read answered {type(rows).__name__}, not a list of rows")
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.warning("marketing reconcile: post_id=%s platform=%s run_id=%s — its extra video post could not be "
                       "read (%s: %s); the escalation goes out without saying whether a video waits for it",
                       post_id, platform, run_id, type(e).__name__, e)
        return ""
    for sib in rows:
        if (isinstance(sib, dict) and str(sib.get("id")) != str(post_id)
                and is_extra_format(platform, sib.get("format")) and sib.get("status") == "approved"
                and not is_rehearsal(sib)):
            return ESCALATION_EXTRA_NOTE.format(platform=str(platform).upper())
    return ""


async def _escalate(svc: Any, row: Dict[str, Any], reason: str) -> None:
    platform = str(row.get("platform")).upper()
    url_hint = ""
    if row.get("platform") == "x":
        from app.integrations import x_api
        uid = x_api.user_id_from_access_token()
        url_hint = f"\nCheck the profile: https://x.com/i/user/{uid}" if uid else ""
    text = (f"⚠️ {platform} post — outcome UNKNOWN ({reason}). It may or may not be live.{url_hint}\n"
            f"Tap “It's live” if you can see it, or “Not posted” if it is not there. "
            f"It will NOT be resent automatically.")
    # Batch 3: say when the owner's answer is also what releases the run's approved video on this platform —
    # left out rather than cut by the alert's length cap (`scrub`), never half a line.
    note = await _escalation_extra_note(svc, row)
    if note and len(text) + len(note) <= outlet_base.ERROR_TEXT_MAX:
        text += note
    when = _now().isoformat()
    # `escalated_at` at the TOP of metadata too: the reconcile scan filters it out in the query, so
    # unanswered escalations can never fill its window and starve a new unknown outcome.
    updated = await svc.transition_post(
        str(row["id"]), expect_status="queued", observed=row, retries=1,
        publish={"state": "escalated", "escalated_at": when},
        meta={"escalated_at": when, **_alert("unknown", text)}, unset=("alert_notified_at",),
    )
    logger.error("marketing post ESCALATED to the owner post_id=%s platform=%s key=%s recorded=%s: %s",
                 row.get("id"), row.get("platform"), row.get("idempotency_key"), updated is not None, reason)


async def _log_escalations(svc: Any, today: Any) -> None:
    """One ERROR per escalated post per day while the owner has not answered (not one per tick)."""
    try:
        rows = await svc.list_posts_filtered(status="queued", order="claimed_at", limit=RECONCILE_SCAN_LIMIT,
                                             not_null=("metadata->>escalated_at",))
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.warning("marketing reconcile: escalated posts could not be listed (%s: %s)", type(e).__name__, e)
        return
    for row in rows:
        key = str(row.get("id"))
        if _escalation_logged.get(key) != today.isoformat():
            _escalation_logged[key] = today.isoformat()
            logger.error("marketing post still ESCALATED post_id=%s platform=%s key=%s since %s — waiting for the "
                         "owner's answer in Telegram", key, row.get("platform"), row.get("idempotency_key"),
                         _meta(row).get("escalated_at"))


async def reconcile_cycle() -> Dict[str, int]:
    """Settle `queued` posts whose outcome is unknown. Never resends unless the adapter proves it
    safe (Bluesky: same key, same record, `RecordNotFound` from the account's own PDS). One row's
    failure is logged and never stops the rows behind it."""
    svc = get_marketing_run_service()
    counters = {"checked": 0, "found": 0, "absent": 0, "resent": 0, "escalated": 0, "expired": 0, "waiting": 0}
    rows = await svc.list_posts_filtered(status="queued", order="claimed_at", limit=RECONCILE_SCAN_LIMIT,
                                         null=("metadata->>escalated_at",))
    now = _now()
    today = run_date_et(now)
    await _log_escalations(svc, today)
    budgets = _budgets(svc)
    for row in rows:
        try:
            key = await _reconcile_one(svc, row, now=now, today=today, budgets=budgets)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("marketing reconcile FAILED post_id=%s platform=%s key=%s (%s: %s) — retried next tick",
                         row.get("id"), row.get("platform"), row.get("idempotency_key"), type(e).__name__, e,
                         exc_info=True)
            continue
        for k in (key if isinstance(key, tuple) else (key,)):
            if k:
                counters[k] = counters.get(k, 0) + 1
    return counters


async def _reconcile_one(svc: Any, row: Dict[str, Any], *, now: datetime, today: Any,
                         budgets: Dict[str, "_Budget"]) -> Any:
    """One queued row. Returns the counter key(s) to bump: a str, a tuple (a check made AND its
    result, e.g. ("checked", "found")), or None."""
    adapter = outlets.adapter_for(row.get("platform"))
    if adapter is None:
        return None
    pub = _pub(row)
    if pub.get("state") == "escalated":   # belt and braces behind the query filter
        return None
    after = timedelta(seconds=max(int(settings.MARKETING_PUBLISH_RECONCILE_AFTER_SECONDS), 60))
    # A row with no recorded start (a hand-edited or legacy row) falls back to its last write, so it
    # is still checked — and escalated — instead of sitting queued forever unseen.
    started = (_parse_ts(pub.get("started_at")) or _parse_ts(row.get("claimed_at"))
               or _parse_ts(row.get("updated_at")))
    if started is None:
        await _escalate(svc, row, "the row records no start time")
        return "escalated"
    if now - started < after:
        return None
    rec = pub.get("reconcile") if isinstance(pub.get("reconcile"), dict) else {}
    try:
        n = max(int(rec.get("n") or 0), 0)
    except (TypeError, ValueError):
        n = len(adapter.reconcile_schedule)   # corrupt counter: go straight to the owner
    schedule = adapter.reconcile_schedule
    # Checks whose safe resend waited only on the picture so far (MAX_RESEND_DEFERRALS). A value that
    # is not a plain count reads as spent: the bound never resets on a corrupt record.
    raw_deferrals = rec.get("resend_deferrals")
    deferrals = (raw_deferrals if isinstance(raw_deferrals, int) and not isinstance(raw_deferrals, bool)
                 and raw_deferrals >= 0 else (0 if raw_deferrals is None else MAX_RESEND_DEFERRALS))
    carry = {"resend_deferrals": deferrals} if deferrals else {}
    # Set only by an UNCOUNTED deferral (at most MAX_RESEND_DEFERRALS of them): the check it did not
    # count is made again — after RESEND_DEFERRAL_RETRY, not on the next tick. A stamp in the future
    # (a skewed or hand-edited row) never holds a post back.
    deferred_at = _parse_ts(rec.get("deferred_at"))
    if n >= len(schedule):
        last_result, last_error = rec.get("last_result"), rec.get("error")
        if last_result == PENDING and now - started < PENDING_CEILING:
            last_at = _parse_ts(rec.get("last_at")) or started
            if now < last_at + PENDING_REPOLL:
                return None
            # …and fall through to one more (free) check of the still-processing job.
        elif deferred_at is not None:
            pass   # an uncounted deferred resend: that check is made again (the spacing is below)
        else:
            if last_result == PENDING:
                reason = (f"still processing on the platform's side after {int(PENDING_CEILING.total_seconds() // 3600)} h "
                          f"— it may still go live; {scrub(last_error or '')}")
            else:
                reason = f"{n} checks could not confirm it" + (
                    f"; last check: {last_result} — {scrub(last_error or 'no detail')}" if last_result else "")
            await _escalate(svc, row, reason)
            return "escalated"
    elif now < started + max(timedelta(seconds=schedule[n]), after):
        return None
    if deferred_at is not None and deferred_at <= now < deferred_at + RESEND_DEFERRAL_RETRY:
        return None
    platform = str(row.get("platform"))
    reserve = int(adapter.reconcile_reserve_micros or 0)
    budget = budgets.get(platform)
    if reserve and budget is not None and not await budget.allows(reserve):
        if budget.unreadable:
            # The spend could not be READ this tick (a ledger blip) — not a cap. Wait for the next
            # tick, untouched; only a long outage (past the whole schedule) goes to the owner.
            if now >= started + timedelta(seconds=schedule[-1]):
                await _escalate(svc, row, "the X spend could not be read for the whole check window")
                return "escalated"
            return "waiting"
        reason = ("X checks are switched off (MARKETING_X_MONTHLY_BUDGET_USD is 0)" if budget.budget <= 0
                  else "the monthly X cap blocks the check")
        await _escalate(svc, row, reason)
        return "escalated"
    # Write-ahead the check (and its worst-case cost) BEFORE the call.
    checking = await svc.transition_post(
        str(row["id"]), expect_status="queued", observed=row, retries=0,
        publish={"reconcile": {"n": n + 1, "last_at": now.isoformat(), **carry}},
        charge=(f"{platform}_read", reserve) if reserve else None,
    )
    if checking is None:
        return None
    if reserve and budget is not None:
        budget.add(reserve)
    try:
        result = await adapter.reconcile(checking)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error("marketing reconcile BUG post_id=%s (%s: %s)", row.get("id"), type(e).__name__, e,
                     exc_info=True)
        return ("checked",)
    correction = int(result.cost_micros) - reserve if reserve else int(result.cost_micros)
    charge = ((f"{platform}_read_correction", correction, _charge_at(checking, "_read"))
              if correction else None)
    rec_meta = {"n": n + 1, "last_at": now.isoformat(), "last_result": result.kind, "error": result.error,
                **carry}
    if result.kind == FOUND:
        await svc.transition_post(
            str(row["id"]), expect_status="queued", observed=checking, status="published", retries=1,
            charge=charge, publish={"state": "published", "reconcile": rec_meta, **result.publish_meta},
            external_id=result.external_id, external_url=result.external_url,
            published_at=result.published_at or now.isoformat(), last_error=None,
        )
        logger.info("marketing reconcile FOUND post_id=%s platform=%s key=%s external_id=%s", row.get("id"),
                    platform, row.get("idempotency_key"), result.external_id)
        return ("checked", "found")
    if result.kind == FAILED:
        await svc.transition_post(
            str(row["id"]), expect_status="queued", observed=checking, status="failed", retries=1,
            charge=charge, publish={"state": "failed_on_platform", "reconcile": rec_meta, **result.publish_meta},
            meta=_alert("failed", f"❌ {platform.upper()} did not publish the post: {result.error or 'no reason given'}"),
            unset=("alert_notified_at",), last_error=result.error or "the platform reported a failure",
        )
        logger.error("marketing reconcile FAILED ON PLATFORM post_id=%s platform=%s key=%s: %s", row.get("id"),
                     platform, row.get("idempotency_key"), result.error)
        return ("checked", "failed")
    if result.kind == ABSENT and result.resend_safe and adapter.resend_safe:
        if not is_fresh(checking, today):
            await svc.transition_post(
                str(row["id"]), expect_status="queued", observed=checking, status="skipped", retries=1,
                charge=charge, publish={"state": "absent_expired", "reconcile": rec_meta},
                meta={"skip_reason": "expired", "expired_from": "queued",   # as `expire_stale_posts` records
                      **_alert("expired", f"⏰ {platform.upper()} post not published: its outcome was unknown, "
                                          f"the platform has no copy of it, and its day has passed.")},
                unset=("alert_notified_at",),
                last_error="confirmed absent on the platform after an unknown outcome; expired",
            )
            return ("checked", "expired")
        resends = int(pub.get("resends") or 0) if str(pub.get("resends") or "0").isdigit() else MAX_RESENDS
        can_resend = (settings.MARKETING_ENABLED and not settings.MARKETING_DRY_RUN and not is_rehearsal(checking)
                      and platform in outlets.enabled_platforms() and resends < MAX_RESENDS)
        target, media_problem = (await _with_image(checking)) if can_resend else (checking, None)
        if can_resend and media_problem is not None and not media_problem.definite:
            # The picture's ledger rows could not be read this tick: no resend now. The first
            # MAX_RESEND_DEFERRALS such checks are not counted (`n` stays; the check is made again
            # after RESEND_DEFERRAL_RETRY); past that the schedule goes on, and its end reaches the
            # owner with the picture's error. The read correction is journaled below either way.
            deferrals += 1
            uncounted = deferrals <= MAX_RESEND_DEFERRALS
            rec_meta = {**rec_meta, "resend_deferrals": deferrals,
                        "error": f"resend deferred, the picture could not be read: {media_problem.error}"}
            if uncounted:
                rec_meta.update(n=n, deferred_at=now.isoformat())
                then = f"check not counted, made again in {int(RESEND_DEFERRAL_RETRY.total_seconds() // 60)} min"
            else:
                then = "deferrals spent, the check counts"
            logger.warning("marketing reconcile: post_id=%s platform=%s absent, resend deferred (%d of %d) — its "
                           "picture could not be resolved: %s — %s", row.get("id"), platform, deferrals,
                           MAX_RESEND_DEFERRALS, media_problem.error, then)
            can_resend = False
        if can_resend:
            try:
                if media_problem is not None:
                    raise MarketingPublishRefused(f"{platform}: {media_problem.error}", category="media")
                prepared = adapter.prepare(target)   # reuses the stored key + record
                if prepared.pre_send_charges:
                    # A resend writes ONE fenced row update before its call; a second write-ahead of other
                    # billed calls has no place in it (only X has them, and X is never resent).
                    raise MarketingPublishRefused(f"{platform}: a resend cannot carry a pre-send charge")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if not isinstance(e, MarketingPublishRefused):
                    logger.error("marketing reconcile: prepare() BUG post_id=%s (%s: %s)", row.get("id"),
                                 type(e).__name__, e, exc_info=True)
                await _escalate(svc, checking, f"absent, and the resend could not be prepared: {scrub(e)}")
                return ("checked", "escalated")
            marked = await svc.transition_post(
                str(row["id"]), expect_status="queued", observed=checking, retries=0, charge=charge,
                publish={"state": "sending", "resends": resends + 1, "reconcile": rec_meta,
                         "started_at": _now().isoformat(), **prepared.publish_meta},
            )
            if marked is None:
                return ("checked",)
            outcome = await _send(adapter, marked, prepared)
            await record_outcome(svc, adapter, marked, outcome)
            return ("checked", "resent")
    await svc.transition_post(str(row["id"]), expect_status="queued", observed=checking, retries=1,
                              charge=charge, publish={"reconcile": rec_meta})
    if result.kind == PENDING:
        return ("checked", "pending")
    return ("checked", "absent") if result.kind == ABSENT else ("checked",)


# ── step 3: retract ────────────────────────────────────────────────────────────────────────────

#: A confirmed retract waiting on missing credentials is handed to the owner after this long.
RETRACT_WAIT_FOR_CREDENTIALS = timedelta(hours=1)


async def retract_cycle() -> Dict[str, int]:
    """Delete published posts whose retraction the owner confirmed. Runs whatever MARKETING_ENABLED /
    MARKETING_DRY_RUN say, and never blocked by a spend cap (the cost is still journaled). One row's
    failure is logged and never stops the rows behind it."""
    svc = get_marketing_run_service()
    counters = {"retracted": 0, "retry": 0, "manual": 0, "waiting": 0}
    # `retract_closed_at` marks a request that ended without a delete (gave up / by hand): filtered IN
    # the query, or ten such rows would fill the window forever and starve every new request.
    rows = await svc.list_posts_filtered(status="published", order="updated_at", limit=RETRACT_SCAN_LIMIT,
                                         not_null=("metadata->>retract_requested_at",),
                                         null=("metadata->>retract_closed_at",))
    now = _now()
    for row in rows:
        try:
            key = await _retract_one(svc, row, now=now)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("marketing retract FAILED post_id=%s platform=%s (%s: %s) — retried next tick",
                         row.get("id"), row.get("platform"), type(e).__name__, e, exc_info=True)
            continue
        if key:
            counters[key] = counters.get(key, 0) + 1
    return counters


async def _retract_one(svc: Any, row: Dict[str, Any], *, now: datetime) -> Optional[str]:
    meta = _meta(row)
    retract = meta.get("retract") if isinstance(meta.get("retract"), dict) else {}
    if retract.get("state") in ("done", GAVE_UP, MANUAL):
        return None
    next_at = _parse_ts(retract.get("next_at"))
    if next_at is not None and now < next_at:
        return None
    adapter = outlets.adapter_for(row.get("platform"))
    platform = str(row.get("platform")).upper()
    url = row.get("external_url") or "(no link)"
    if adapter is None or not adapter.retractable:
        await svc.transition_post(
            str(row["id"]), expect_status="published", observed=row, retries=1,
            meta={"retract": {**retract, "state": MANUAL}, "retract_closed_at": now.isoformat(),
                  **_alert("retract_manual", f"🗑 {platform} has no delete API — remove the post by hand: {url}")},
            unset=("alert_notified_at",),
        )
        return "manual"
    if not adapter.configured_for_retract():
        requested = _parse_ts(retract.get("requested_at")) or _parse_ts(meta.get("retract_requested_at"))
        if requested is not None and now - requested >= RETRACT_WAIT_FOR_CREDENTIALS:
            # Credentials removed after the request (a revoked key …): never wait silently forever.
            await svc.transition_post(
                str(row["id"]), expect_status="published", observed=row, retries=1,
                meta={"retract": {**retract, "state": MANUAL, "error": "credentials not set"},
                      "retract_closed_at": now.isoformat(),
                      **_alert("retract_manual", f"🗑 {platform} credentials are not set, so the post could not "
                                                 f"be deleted — remove it by hand: {url}")},
                unset=("alert_notified_at",),
            )
            return "manual"
        logger.warning("marketing retract: post_id=%s platform=%s waits — %s credentials are not set",
                       row.get("id"), row.get("platform"), platform)
        return "waiting"
    try:
        attempts = max(int(retract.get("attempts") or 0), 0) + 1
    except (TypeError, ValueError):
        attempts = MAX_RETRACT_ATTEMPTS
    cost = int(adapter.retract_cost_micros or 0)
    started = await svc.transition_post(
        str(row["id"]), expect_status="published", observed=row, retries=0,
        meta={"retract": {**retract, "attempts": attempts, "state": "deleting", "started_at": now.isoformat()}},
        charge=(f"{row.get('platform')}_delete", cost) if cost else None,
    )
    if started is None:
        return None
    try:
        result = await adapter.retract(started)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error("marketing retract BUG post_id=%s (%s: %s)", row.get("id"), type(e).__name__, e,
                     exc_info=True)
        result = RetractResult(RETRY, error=scrub(f"{type(e).__name__}: {e}"), cost_micros=cost)
    correction = int(result.cost_micros) - cost
    charge = ((f"{row.get('platform')}_delete_correction", correction, _charge_at(started, "_delete"))
              if correction else None)
    base = _meta(started).get("retract") if isinstance(_meta(started).get("retract"), dict) else {}
    if result.kind == RETRACTED:
        done = _now().isoformat()
        await svc.transition_post(
            str(row["id"]), expect_status="published", observed=started, status="retracted", retries=1,
            charge=charge, meta={"retract": {**base, "state": "done", "done_at": done, "error": None},
                                 "retract_done_at": done},
            unset=("retract_notified_at",),
        )
        logger.info("marketing post RETRACTED post_id=%s platform=%s external_id=%s", row.get("id"),
                    row.get("platform"), row.get("external_id"))
        return "retracted"
    if result.kind == RETRY and attempts < MAX_RETRACT_ATTEMPTS:
        await svc.transition_post(
            str(row["id"]), expect_status="published", observed=started, retries=1, charge=charge,
            meta={"retract": {**base, "state": "requested", "error": result.error,
                              "next_at": (now + timedelta(seconds=RETRACT_BACKOFF_SECONDS * attempts)).isoformat()}},
        )
        logger.warning("marketing retract RETRY post_id=%s platform=%s attempt=%d: %s", row.get("id"),
                       row.get("platform"), attempts, result.error)
        return "retry"
    state = MANUAL if result.kind == MANUAL else GAVE_UP
    await svc.transition_post(
        str(row["id"]), expect_status="published", observed=started, retries=1, charge=charge,
        meta={"retract": {**base, "state": state, "error": result.error}, "retract_closed_at": _now().isoformat(),
              **_alert("retract_failed", f"🗑 {platform} post could NOT be deleted ({result.error}). "
                                         f"Remove it by hand: {url}")},
        unset=("alert_notified_at",),
    )
    logger.error("marketing retract GAVE UP post_id=%s platform=%s after %d attempt(s): %s", row.get("id"),
                 row.get("platform"), attempts, result.error)
    return "manual"


# ── the tick and the loop ──────────────────────────────────────────────────────────────────────


async def _step(name: str, coro_fn) -> Optional[Dict[str, int]]:
    """Run one step; a failing step is logged and never stops the next (a dead publisher looks
    exactly like "nothing is ever posted" and has no other symptom)."""
    try:
        return await coro_fn()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error("marketing publisher step %s failed (%s: %s)", name, type(e).__name__, e, exc_info=True)
        return None


async def _expire_step() -> Dict[str, int]:
    """Housekeeping, always on: auto-approved posts back to review (a human approves every post),
    stale posts expired, finished runs closed — each part isolated from the others."""
    svc = get_marketing_run_service()
    today = run_date_et()
    out = {"auto_demoted": 0, "expired": 0, "runs_closed": 0}
    for key, call in (("auto_demoted", lambda: svc.demote_auto_approved()),
                      ("expired", lambda: svc.expire_stale_posts(today)),
                      ("runs_closed", lambda: svc.close_finished_runs(today))):
        try:
            out[key] = await call()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("marketing publisher housekeeping %s failed (%s: %s)", key, type(e).__name__, e,
                         exc_info=True)
    return out


async def _measure_step() -> Dict[str, int]:
    """The measure step (`metrics_service.measure_cycle`). The module is imported and the function
    looked up when the step runs, so a broken module fails this step alone (`_step` logs it, the
    steps after it still run) and never the publisher's import at boot."""
    from app.services.marketing import metrics_service
    return await metrics_service.measure_cycle()


async def _health_step() -> Dict[str, int]:
    """The run-health alert (`digest_service.health_cycle`: the nightly check and the next day's final
    word), imported when it runs, like `_measure_step`."""
    from app.services.marketing import digest_service
    return await digest_service.health_cycle()


async def _digest_step() -> Dict[str, int]:
    """The weekly digest (`digest_service.digest_cycle`), imported when it runs, like `_measure_step`."""
    from app.services.marketing import digest_service
    return await digest_service.digest_cycle()


async def publisher_tick() -> None:
    """One wake of the loop. Order: expire → retract → (publishing on) reconcile → publish →
    (bot configured) review sweep → publish feed → (publishing and metrics on) measure →
    (bot configured) run health → (and the digest switch on) weekly digest. Publishing runs BEFORE
    the Telegram I/O so a slow Telegram never delays a post, and the measure step and the two reports
    run LAST, so they never delay a post or a review message."""
    for name, fn in (("expire", _expire_step), ("retract", retract_cycle)):
        counters = await _step(name, fn)
        if counters and any(counters.values()):
            logger.info("marketing publisher %s: %s", name, counters)
    if settings.MARKETING_ENABLED:
        sending = [("reconcile", reconcile_cycle), ("publish", publish_cycle)]
        if settings.MARKETING_STUDIO_ENABLED:       # stories approved at the weekend whose time has come (migration 222)
            sending.insert(0, ("studio", studio_service.release_cycle))
        for name, fn in sending:
            counters = await _step(name, fn)
            if counters and any(counters.values()):
                logger.info("marketing publisher %s: %s", name, counters)
    bot = review_service.is_configured()
    if bot:
        review = await _step("review", review_service.review_cycle)
        if review and (review.get("pending") or review.get("failed") or review.get("rate_limited")):
            logger.info("marketing review sweep: %s", review)
        feed = await _step("feed", publish_feed.feed_cycle)
        if feed and any(feed.values()):
            logger.info("marketing publish feed: %s", feed)
    late = []
    if settings.MARKETING_ENABLED and settings.MARKETING_METRICS_ENABLED:
        late.append(("measure", _measure_step))     # paid X reads: its own switch
    if bot:
        late.append(("health", _health_step))       # no switch, like the feed's alerts
        if settings.MARKETING_DIGEST_ENABLED:
            late.append(("digest", _digest_step))
    for name, fn in late:
        counters = await _step(name, fn)
        if isinstance(counters, dict) and any(counters.values()):
            logger.info("marketing publisher %s: %s", name, counters)


async def run_marketing_publisher_loop() -> None:
    """Background task registered by `app/main.py` via `_spawn`. Publishing sleeps quietly while
    MARKETING_ENABLED is False (checked every tick); expiry, retracts and the Telegram sweeps run
    regardless. Sleeps `MARKETING_PUBLISHER_INTERVAL_SECONDS`, or less when an Approve / confirmed
    Retract wakes it (`publisher_wake`)."""
    await asyncio.sleep(60)  # stagger past the startup pre-warm burst
    interval = max(int(settings.MARKETING_PUBLISHER_INTERVAL_SECONDS), 30)
    while True:
        try:
            await publisher_tick()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # Every step is isolated by `_step`; this catches a raise BETWEEN them (a gate, a log line).
            # Without it one such raise ends the loop for good: no post, retract or review again.
            logger.error("marketing publisher tick FAILED (%s: %s) — the loop goes on", type(e).__name__, e,
                         exc_info=True)
        await publisher_wake.wait(interval)
