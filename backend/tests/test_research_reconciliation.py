"""
Refund safety-net idempotency tests for research_reconciliation_service.

The credit-refund RPC is NOT idempotent (it only clamps `used` to >= 0), so
the at-most-once guarantee lives entirely in the atomic row claim on
`research_reports.is_refunded`. These tests pin that guarantee with a
self-contained fake Supabase (mimics the PostgREST filter chain over an
in-memory row store) and a refund recorder — no network, per testing.py
rules.

Covered:
  - a stuck processing row is claimed once and refunded once
  - a second claim is a no-op (is_refunded guard) — never double-refunds
  - a 'completed' row is never claimed/refunded
  - a 'failed' + is_refunded=False row IS claimed (a legacy row whose pre-2026-10-12 worker
    pre-set status='failed' before re-raising, and the killed-between-mark-and-refund leak)
  - the refund is keyed by the per-report charge ref; only a CAS winner may fall back to the
    legacy bare ticker, and only on `no_matching_debit` (2026-10-12)
  - a claim that RAISED is settled from a re-read in the same shielded body (2026-10-12)
  - the sweep only touches OLD claimable+unrefunded rows
  - worker-except path and a sweep on the SAME row refund exactly once
  - a refund RPC failure leaves the row claimed (under-refund, never double)
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

import app.services.research_reconciliation_service as recon


# ── Fakes ───────────────────────────────────────────────────────────────


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    """Mimics the supabase-py / PostgREST builder: filters fold into one
    WHERE; update applies the SET to matching rows and returns them
    (representation), select returns matching rows."""

    def __init__(self, store):
        self._store = store
        self._op = None
        self._set = None
        self._filters = []
        self._limit = None

    def select(self, *_cols):
        self._op = "select"
        return self

    def update(self, values):
        self._op = "update"
        self._set = values
        return self

    def eq(self, col, val):
        self._filters.append(("eq", col, val))
        return self

    def in_(self, col, vals):
        self._filters.append(("in", col, vals))
        return self

    def gt(self, col, val):
        self._filters.append(("gt", col, val))
        return self

    def lt(self, col, val):
        self._filters.append(("lt", col, val))
        return self

    # Migration 195's refund_outcome stamp and retry pass (2026-10-12) also use these.
    def gte(self, col, val):
        self._filters.append(("gte", col, val))
        return self

    def lte(self, col, val):
        self._filters.append(("lte", col, val))
        return self

    def neq(self, col, val):
        self._filters.append(("neq", col, val))
        return self

    def is_(self, col, val):
        self._filters.append(("is", col, None if val in (None, "null") else val))
        return self

    def or_(self, expr):
        self._filters.append(("or", None, _or_terms(expr)))
        return self

    def order(self, _col, desc=False):
        return self

    def limit(self, n):
        self._limit = n
        return self

    def _match(self, row):
        for kind, col, val in self._filters:
            rv = row.get(col)
            if kind == "eq" and rv != val:
                return False
            if kind == "in" and rv not in val:
                return False
            if kind == "gt" and not (rv is not None and rv > val):
                return False
            if kind == "lt" and not (rv is not None and rv < val):
                return False
            if kind == "gte" and not (rv is not None and rv >= val):
                return False
            if kind == "lte" and not (rv is not None and rv <= val):
                return False
            if kind == "neq" and rv == val:
                return False
            if kind == "is" and rv != val:
                return False
            if kind == "or" and not any(term(row) for term in val):
                return False
        return True

    # Optional fault injection (set on the FakeSupabase): `raise_on(op, set_values)` returns
    # an exception to raise for this statement, or None. `commit_before_raise` applies the
    # UPDATE first and raises afterwards — the "commit, then the reply is lost" shape.
    raise_on = None
    commit_before_raise = False

    def execute(self):
        matched = [r for r in self._store if self._match(r)]
        exc = self.raise_on(self._op, self._set) if self.raise_on else None
        if exc is not None and not (self._op == "update" and self.commit_before_raise):
            raise exc
        if self._op == "update":
            for r in matched:
                r.update(self._set)
            if exc is not None:
                raise exc
            return _Result([dict(r) for r in matched])
        if self._limit is not None:
            matched = matched[: self._limit]
        return _Result([dict(r) for r in matched])


def _or_terms(expr):
    """PostgREST `or=(...)` terms → row predicates, for the shapes the code under test sends
    (`col.is.null`, `col.eq.v`, `col.not.in.(a,b)`). SQL semantics: NULL is never IN or
    NOT IN anything. An unknown shape raises, so a new filter cannot pass by accident."""
    parts, depth, cur = [], 0, ""
    for ch in expr:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    terms = []
    for part in parts:
        col, rest = part.split(".", 1)
        if rest == "is.null":
            terms.append(lambda r, c=col: r.get(c) is None)
        elif rest.startswith("eq."):
            terms.append(lambda r, c=col, v=rest[3:]: r.get(c) == v)
        elif rest.startswith("not.in.(") and rest.endswith(")"):
            vals = set(rest[len("not.in.("):-1].split(","))
            terms.append(lambda r, c=col, v=vals: r.get(c) is not None and r.get(c) not in v)
        else:
            raise AssertionError(f"the fake cannot evaluate or_ term {part!r}")
    return terms


class FakeSupabase:
    def __init__(self, rows, raise_on=None, commit_before_raise=False):
        self._store = rows
        self._raise_on = raise_on
        self._commit_before_raise = commit_before_raise

    def table(self, _name):
        q = _Query(self._store)
        q.raise_on = self._raise_on
        q.commit_before_raise = self._commit_before_raise
        return q


class FakeCreditService:
    DEEP_RESEARCH_COST = 20
    calls = []  # class-level so every instance records to the same log
    ref_ids = []  # recorded separately so the (user, amount) assertions above stay readable
    quiet = []    # the `quiet_no_match` flag of each call, in order (2026-10-12)
    quiet_transport = []   # the `quiet_transport` flag of each call (the retry's re-check)
    raise_on_refund = False
    # migration 142: the real method returns {outcome, refunded, spendable}, or None strictly
    # for a transport fault. Override per-test to exercise the no-op outcomes.
    outcome = {"outcome": "refunded", "refunded": 20, "spendable": 999}
    # Per-ref answers win over `outcome` (the legacy-fallback tests answer differently for
    # the per-report ref and the bare ticker). The SENTINEL `None` value means "transport
    # fault", so presence is tested with `in`, not `.get`.
    outcome_by_ref: dict = {}

    # `quiet_no_match` is REQUIRED in this signature: `refund_report_charge` passes it at every
    # CAS winner, and a fake without it TypeErrors inside `_settle`'s try/except — which reads
    # as a false REFUND LEAK, not as a test bug.
    def refund_ledgered(self, user_id, amount, *, reason=None, ref_id=None, quiet_no_match=False,
                        quiet_transport=False):
        if FakeCreditService.raise_on_refund:
            raise RuntimeError("refund RPC down")
        FakeCreditService.calls.append((user_id, amount))
        FakeCreditService.ref_ids.append(ref_id)
        FakeCreditService.quiet.append(quiet_no_match)
        FakeCreditService.quiet_transport.append(quiet_transport)
        if ref_id in FakeCreditService.outcome_by_ref:
            return FakeCreditService.outcome_by_ref[ref_id]
        return FakeCreditService.outcome


@pytest.fixture(autouse=True)
def _patch_credit_service(monkeypatch):
    FakeCreditService.calls = []
    FakeCreditService.ref_ids = []
    FakeCreditService.quiet = []
    FakeCreditService.quiet_transport = []
    FakeCreditService.raise_on_refund = False
    FakeCreditService.outcome = {
        "outcome": "refunded", "refunded": 20, "spendable": 999}
    FakeCreditService.outcome_by_ref = {}
    monkeypatch.setattr(recon, "CreditService", FakeCreditService)
    yield


@pytest.fixture(autouse=True)
def pushes(monkeypatch):
    """Capture the report-failed push instead of letting it reach the real dispatcher.

    Every winning claim ends in `_notify_report_failed`, whose FUNCTION-SCOPED
    `from app.services.push_dispatch_service import get_push_dispatch_service` resolves
    from the SOURCE module on each call — so that is the binding to patch, not `recon`.

    Unstubbed it read `notification_settings`, `device_tokens`, `notifications` and the
    ETF lookup from the PRODUCTION Supabase project: 64 blocked calls from this file
    alone, every one swallowed by the site's own "never raises" `except Exception`. The
    file's docstring already claimed "no network"; now it is true.

    Recorded rather than merely silenced, so the body invariant is testable: a refund
    that did NOT happen must not tell the user their credits are back.
    """
    sent: list[dict] = []

    class _Dispatcher:
        async def notify_users(self, user_ids, **kw):
            sent.append({"user_ids": list(user_ids), **kw})
            return len(user_ids)

    monkeypatch.setattr(
        "app.services.push_dispatch_service.get_push_dispatch_service",
        lambda: _Dispatcher(),
    )
    return sent


def _row(**over):
    base = {
        "id": "r1",
        "user_id": "u1",
        "ticker": "NVDA",
        "status": "processing",
        "is_refunded": False,
        "credits_charged": 5,
        "created_at": datetime(2026, 6, 16, 0, 0, tzinfo=timezone.utc).isoformat(),
    }
    base.update(over)
    return base


_BLOB = {"error_code": "REPORT_GENERATION_FAILED", "user_message": "x"}


# ── claim_and_mark_failed ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_claim_refunds_processing_row_once():
    rows = [_row()]
    sb = FakeSupabase(rows)

    won = await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb)

    assert won is True
    assert rows[0]["status"] == "failed"
    assert rows[0]["is_refunded"] is True
    assert FakeCreditService.calls == [("u1", 5)]


@pytest.mark.asyncio
async def test_refund_is_keyed_by_ticker_to_match_the_charge():
    """The reconciled refund MUST use the same `ref_id` the charge used — since 2026-10-12
    `research.py` charges with `report_charge_ref(ticker, new_report_id)`, i.e. the
    ticker-keyed `{TICKER}:{report_id}` (before that, the bare ticker). The name is kept:
    SYSTEM_DESIGN_GUIDELINES points at it.

    This stopped being cosmetic at migration 118. `refund_credits` looks the original spend up
    BY (user, ref_id, amount) to learn which credit pool it drained. This call site once passed
    `report_id` ALONE, which matches no charge, so every reconciled failure took the
    granted-first fallback — refunding a report paid for out of PURCHASED credits into the
    GRANTED pool, where `ensure_credit_period` destroys it at the month boundary (App Store
    Guideline 3.1.1). And a per-report ref (not the bare ticker) is what makes a replayed
    refund answer `already_refunded` instead of reversing a SIBLING report's debit.
    """
    rows = [_row(ticker="nvda")]
    sb = FakeSupabase(rows)

    await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb)

    assert FakeCreditService.ref_ids == ["NVDA:r1"], (
        "the refund must be keyed by the per-report charge ref (UPPER-CASED ticker + the row "
        f"id), exactly as research.py charges — got {FakeCreditService.ref_ids}"
    )
    assert "r1" not in FakeCreditService.ref_ids, "report_id alone is not a valid refund key"
    assert "NVDA" not in FakeCreditService.ref_ids, "a refunded new-ref row never falls back"
    # The CAS winner sends it quietly: a no_matching_debit there means a LEGACY row, which
    # the bare-ticker fallback then settles (and logs) itself.
    assert FakeCreditService.quiet == [True]
    from app.services.credit_service import ChargeRef
    assert isinstance(FakeCreditService.ref_ids[0], ChargeRef), (
        "the per-report ref must be a ChargeRef — only a ChargeRef refund is retried on a "
        "transient fault"
    )


@pytest.mark.asyncio
async def test_refund_without_a_ticker_still_refunds():
    """A row missing its ticker must not lose the user their credits — degrade to the
    fallback (which is safe, just not exact) rather than skipping the refund."""
    rows = [_row(ticker=None)]
    sb = FakeSupabase(rows)

    assert await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb) is True
    assert FakeCreditService.calls == [("u1", 5)]
    assert FakeCreditService.ref_ids == [None]


@pytest.mark.asyncio
async def test_second_claim_is_noop_no_double_refund():
    rows = [_row()]
    sb = FakeSupabase(rows)

    assert await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb) is True
    # Second call: row is now is_refunded=True → claim matches nothing.
    assert await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb) is False
    assert FakeCreditService.calls == [("u1", 5)]  # exactly once


@pytest.mark.asyncio
async def test_completed_row_never_refunded():
    rows = [_row(status="completed")]
    sb = FakeSupabase(rows)

    won = await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb)

    assert won is False
    assert rows[0]["status"] == "completed"
    assert FakeCreditService.calls == []


@pytest.mark.asyncio
async def test_failed_unrefunded_row_is_claimed():
    # A legacy row: before 2026-10-12 generate_report stamped status='failed' before
    # re-raising, and the worker's except path must still refund it. Also covers a row
    # stranded in 'failed' + is_refunded=False by a worker killed between mark and refund.
    rows = [_row(status="failed")]
    sb = FakeSupabase(rows)

    won = await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb)

    assert won is True
    assert FakeCreditService.calls == [("u1", 5)]


@pytest.mark.asyncio
async def test_refund_failure_leaves_row_claimed_no_retry():
    # Under-refund is the safe direction: we won the claim (is_refunded=True)
    # so we never retry, biasing away from double-refund.
    rows = [_row()]
    sb = FakeSupabase(rows)
    FakeCreditService.raise_on_refund = True

    won = await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb)

    assert won is True
    assert rows[0]["is_refunded"] is True
    assert FakeCreditService.calls == []  # refund raised, not recorded, not retried


# ── sweep_once ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_sweep_refunds_only_old_claimable_unrefunded_rows():
    now = datetime(2026, 6, 16, 12, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=recon.RECON_STUCK_THRESHOLD_SECONDS + 60)).isoformat()
    recent = (now - timedelta(seconds=60)).isoformat()
    # STARTED-and-hung: processing_started_at older than the stuck threshold.
    started_old = old

    rows = [
        # started running long ago, never finished → refund
        _row(id="old_processing", created_at=old, processing_started_at=started_old),
        # worker died between mark-failed and refund (also started) → refund
        _row(id="old_failed", status="failed", created_at=old,
             processing_started_at=started_old),
        _row(id="recent_processing", created_at=recent),                 # too new
        _row(id="old_completed", status="completed", created_at=old),    # delivered
        _row(id="old_already_refunded", is_refunded=True, created_at=old),  # done
        _row(id="old_zero_charge", credits_charged=0, created_at=old),   # nothing owed
    ]
    sb = FakeSupabase(rows)

    result = await recon.sweep_once(now=now, supabase=sb)

    assert result == {"stuck": 2, "refunded": 2}
    refunded_users = {c for c in FakeCreditService.calls}
    assert refunded_users == {("u1", 5)}  # two rows, both (u1, 5)
    assert len(FakeCreditService.calls) == 2
    by_id = {r["id"]: r for r in rows}
    assert by_id["old_processing"]["is_refunded"] is True
    assert by_id["old_failed"]["is_refunded"] is True
    assert by_id["recent_processing"]["is_refunded"] is False
    assert by_id["old_completed"]["status"] == "completed"


@pytest.mark.asyncio
async def test_sweep_does_not_refund_legitimately_queued_report():
    """REGRESSION (money bug): a report that has NOT started (processing_started_at
    NULL) but whose created_at is past the OLD 900s threshold is still
    legitimately queued behind the agent semaphore — it must NOT be refunded
    until the much longer abandon window. (Before processing_started_at, the
    sweep refunded it, which combined with the completion write to double-resolve.)"""
    now = datetime(2026, 6, 16, 12, 0, tzinfo=timezone.utc)
    # 20 min old, never started — past the 900s stuck threshold but well within
    # the 3600s queue-abandon window.
    queued = (now - timedelta(seconds=1200)).isoformat()
    rows = [_row(id="queued", created_at=queued, processing_started_at=None)]
    sb = FakeSupabase(rows)

    result = await recon.sweep_once(now=now, supabase=sb)

    assert result == {"stuck": 0, "refunded": 0}
    assert rows[0]["is_refunded"] is False          # left alone — still queued
    assert FakeCreditService.calls == []


@pytest.mark.asyncio
async def test_sweep_refunds_never_started_after_abandon_window():
    """A never-started row older than the abandon window IS orphaned (its
    fire-and-forget task died before acquiring a slot, e.g. a redeploy)."""
    now = datetime(2026, 6, 16, 12, 0, tzinfo=timezone.utc)
    abandoned = (
        now - timedelta(seconds=recon.RECON_QUEUE_ABANDONED_THRESHOLD_SECONDS + 60)
    ).isoformat()
    rows = [_row(id="abandoned", created_at=abandoned, processing_started_at=None)]
    sb = FakeSupabase(rows)

    result = await recon.sweep_once(now=now, supabase=sb)

    assert result == {"stuck": 1, "refunded": 1}
    assert rows[0]["is_refunded"] is True
    assert FakeCreditService.calls == [("u1", 5)]


@pytest.mark.asyncio
async def test_sweep_does_not_refund_recently_started_report():
    """A report that STARTED recently (within the stuck threshold) but whose
    created_at is old (long queue wait then started) is still running — not stuck."""
    now = datetime(2026, 6, 16, 12, 0, tzinfo=timezone.utc)
    old_created = (now - timedelta(seconds=2000)).isoformat()       # long queue wait
    just_started = (now - timedelta(seconds=120)).isoformat()       # started 2 min ago
    rows = [_row(id="running", created_at=old_created,
                 processing_started_at=just_started)]
    sb = FakeSupabase(rows)

    result = await recon.sweep_once(now=now, supabase=sb)

    assert result == {"stuck": 0, "refunded": 0}
    assert rows[0]["is_refunded"] is False
    assert FakeCreditService.calls == []


@pytest.mark.asyncio
async def test_worker_except_then_sweep_refunds_exactly_once():
    now = datetime(2026, 6, 16, 12, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=recon.RECON_STUCK_THRESHOLD_SECONDS + 60)).isoformat()
    rows = [_row(id="r1", created_at=old)]
    sb = FakeSupabase(rows)

    # Worker's except path wins the claim first…
    assert await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb) is True
    # …then the sweep runs over the same (now already-refunded) row.
    result = await recon.sweep_once(now=now, supabase=sb)

    assert result == {"stuck": 0, "refunded": 0}  # nothing left to claim
    assert FakeCreditService.calls == [("u1", 5)]  # exactly one refund total


# ── Transient Supabase failure on the sweep's lookup ─────────────────────────
#
# Supabase sits behind Cloudflare; a 520/525 edge page makes postgrest raise
# APIError('JSON could not be generated'). This sweep is the ONLY mechanism that
# refunds credits for reports killed mid-flight, so losing a pass to a blip leaves
# paid-for orphans un-refunded — and it logged at ERROR, opening a Sentry issue for
# an upstream hiccup ("research reconciliation sweep: lookup failed: APIError:
# Error 520:").


def _gateway_error(status: int = 520):
    from postgrest.exceptions import APIError, generate_default_error_message

    class _R:
        status_code = status
        content = b"<!DOCTYPE html><title>520: Web server is returning an unknown error</title>"

    return APIError(generate_default_error_message(_R()))


class _FlakyLookupSupabase(FakeSupabase):
    """Raises a scripted error on the first N `research_reports` SELECTs."""

    def __init__(self, rows, script):
        super().__init__(rows)
        self.script = list(script)
        self.select_calls = 0

    def table(self, name):
        q = super().table(name)
        outer = self

        class _Flaky(type(q)):  # noqa: N801
            def execute(self):
                if self._op == "select":
                    outer.select_calls += 1
                    if outer.script:
                        exc = outer.script.pop(0)
                        if exc is not None:
                            raise exc
                return super().execute()

        q.__class__ = _Flaky
        return q


@pytest.fixture(autouse=True)
def _no_retry_backoff(monkeypatch):
    from app.utils import supabase_errors as se

    async def _instant(*_a, **_k):
        return None

    monkeypatch.setattr(se.asyncio, "sleep", _instant)


@pytest.mark.asyncio
async def test_sweep_retries_a_transient_lookup_then_proceeds():
    now = datetime(2026, 6, 16, 12, 0, tzinfo=timezone.utc)
    old = (now - timedelta(seconds=recon.RECON_STUCK_THRESHOLD_SECONDS + 60)).isoformat()
    # STARTED-and-hung, so it is genuinely claimable (a row with no
    # processing_started_at is still legitimately queued behind the semaphore).
    rows = [_row(id="r1", created_at=old, processing_started_at=old)]
    sb = _FlakyLookupSupabase(rows, [_gateway_error(520), None])

    result = await recon.sweep_once(now=now, supabase=sb)

    assert sb.select_calls >= 2, "the 520 was not retried"
    assert result == {"stuck": 1, "refunded": 1}, "the orphan was not recovered"
    assert FakeCreditService.calls == [("u1", 5)]


@pytest.mark.asyncio
async def test_sweep_warns_rather_than_errors_on_a_persistent_transient(caplog):
    import logging

    now = datetime(2026, 6, 16, 12, 0, tzinfo=timezone.utc)
    sb = _FlakyLookupSupabase([_row()], [_gateway_error(520)] * 10)

    with caplog.at_level(logging.DEBUG, logger=recon.logger.name):
        result = await recon.sweep_once(now=now, supabase=sb)

    assert result == {"stuck": 0, "refunded": 0}  # degrades, never raises
    hits = [r for r in caplog.records if "lookup failed" in r.getMessage()]
    assert hits and all(r.levelno == logging.WARNING for r in hits)


@pytest.mark.asyncio
async def test_sweep_still_errors_with_a_stack_for_a_real_bug(caplog):
    """Negative control: the demotion must stay scoped to transients."""
    import logging

    now = datetime(2026, 6, 16, 12, 0, tzinfo=timezone.utc)
    sb = _FlakyLookupSupabase([_row()], [KeyError("status")])

    with caplog.at_level(logging.DEBUG, logger=recon.logger.name):
        result = await recon.sweep_once(now=now, supabase=sb)

    assert result == {"stuck": 0, "refunded": 0}
    hits = [r for r in caplog.records if "lookup failed" in r.getMessage()]
    assert hits and hits[0].levelno == logging.ERROR
    assert hits[0].exc_info is not None


@pytest.mark.asyncio
async def test_sweep_does_not_retry_a_non_transient_lookup_failure():
    now = datetime(2026, 6, 16, 12, 0, tzinfo=timezone.utc)
    sb = _FlakyLookupSupabase([_row()], [KeyError("status"), None])

    await recon.sweep_once(now=now, supabase=sb)

    assert sb.select_calls == 1


# ── Deleting an in-flight report must refund it ───────────────────────────────────────
#
# 'deleted' is TERMINAL and unreachable by the sweep: `_CLAIMABLE_STATUSES` is
# (pending, processing, failed), so once delete_report sets it, nothing can ever return the
# credits. The iOS list lets a user select and delete a still-generating card (selection is
# gated only on `backendId != nil`, unlike tap and retry which gate on status), and the worker
# then finishes into a conditional write whose status filter no longer matches — it logs and
# returns WITHOUT raising, so no except fires and no refund happens. 20 credits, silently; on a
# free account (50/month) that is 40% of the allocation.


def _delete(rows, report_id="rep-1", user_id="user-1", refunds=None, intent=None,
            raise_on=None, commit_before_raise=False, refund_outcome=999):
    import asyncio
    from app.api.v1.endpoints import research as research_ep

    calls = refunds if refunds is not None else []

    class _Credits:
        # `quiet_no_match` is REQUIRED here: the delete CAS winner passes it through
        # `refund_report_charge`. `refund_outcome` may be a dict keyed by ref_id ("by_ref")
        # for the legacy-fallback tests.
        def refund_ledgered(self, uid, amount, *, reason, ref_id, quiet_no_match=False):
            calls.append({"user_id": uid, "amount": amount, "reason": reason, "ref_id": ref_id,
                          "quiet": quiet_no_match})
            if isinstance(refund_outcome, dict) and "by_ref" in refund_outcome:
                return refund_outcome["by_ref"].get(ref_id)
            return refund_outcome

    original = research_ep.CreditService
    research_ep.CreditService = _Credits
    try:
        return asyncio.run(research_ep.delete_report(
            report_id, intent=intent, user={"id": user_id},
            supabase=FakeSupabase(rows, raise_on=raise_on, commit_before_raise=commit_before_raise),
        )), calls
    finally:
        research_ep.CreditService = original


def test_deleting_an_in_flight_report_refunds_it():
    rows = [{"id": "rep-1", "user_id": "user-1", "status": "processing",
             "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]
    _, calls = _delete(rows)

    assert rows[0]["status"] == "deleted"
    assert rows[0]["is_refunded"] is True, "the refund must be CLAIMED, or the sweep could double it"
    assert len(calls) == 1 and calls[0]["amount"] == 20


@pytest.mark.parametrize("outcome", [
    {"outcome": "partial", "refunded": 1, "requested": 20},
    {"outcome": "no_matching_debit", "refunded": 0},
    None,
])
def test_a_delete_whose_refund_leaked_says_so_in_its_response(outcome, caplog):
    """`{"outcome": "refunded"}` used to be returned after BOTH branches, so a leaked
    refund told the client the money was back while the server logged REFUND LEAK."""
    import logging

    rows = [{"id": "rep-1", "user_id": "user-1", "status": "processing",
             "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]
    with caplog.at_level(logging.ERROR):
        resp, calls = _delete(rows, refund_outcome=outcome)
    # The delete CAS winner may fall back to the legacy bare ticker — on `no_matching_debit`
    # ONLY (2026-10-12): the per-report ref first (quiet), then "AAPL" (loud). Every other
    # outcome is one call on the per-report ref.
    if isinstance(outcome, dict) and outcome.get("outcome") == "no_matching_debit":
        assert [(c["ref_id"], c["quiet"]) for c in calls] == [("AAPL:rep-1", True), ("AAPL", False)]
    else:
        assert [c["ref_id"] for c in calls] == ["AAPL:rep-1"]
    assert resp["outcome"] == "refund_failed", resp
    assert any("REFUND LEAK" in r.getMessage() for r in caplog.records)


def test_the_delete_refund_uses_the_per_report_ref_the_charge_used():
    """`refund_credits` matches the debit on (user_id, ref_id, delta). research.py charges with
    `report_charge_ref(ticker, new_report_id)` (was the bare `request.stock_id.upper()` before
    2026-10-12 — renamed from `..._uses_the_ticker_the_charge_used`), so a lowercase or None
    ref_id finds no split and falls back to granted-first — converting PERMANENT purchased
    credits into expiring ones (3.1.1). The lowercase-ticker normalisation is still exercised."""
    rows = [{"id": "rep-1", "user_id": "user-1", "status": "pending",
             "is_refunded": False, "credits_charged": 20, "ticker": "aapl"}]
    _, calls = _delete(rows)
    assert calls[0]["ref_id"] == "AAPL:rep-1"
    assert len(calls) == 1, "a refunded new-ref row never falls back to the bare ticker"


def test_deleting_a_finished_report_refunds_nothing():
    rows = [{"id": "rep-1", "user_id": "user-1", "status": "ready",
             "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]
    _, calls = _delete(rows)
    assert rows[0]["status"] == "deleted"
    assert calls == [], "a delivered report is not owed a refund"


def test_deleting_an_already_refunded_report_does_not_refund_twice():
    rows = [{"id": "rep-1", "user_id": "user-1", "status": "failed",
             "is_refunded": True, "credits_charged": 20, "ticker": "AAPL"}]
    _, calls = _delete(rows)
    assert rows[0]["status"] == "deleted"
    assert calls == []


def test_deleting_a_zero_charge_report_refunds_nothing():
    """Cache hits and guest-era rows carry credits_charged=0. Refunding 0 would write a
    meaningless ledger row and, worse, could pair with an unrelated debit."""
    rows = [{"id": "rep-1", "user_id": "user-1", "status": "pending",
             "is_refunded": False, "credits_charged": 0, "ticker": "AAPL"}]
    _, calls = _delete(rows)
    assert rows[0]["status"] == "deleted"
    assert calls == []


def test_a_user_cannot_delete_or_refund_another_users_report():
    rows = [{"id": "rep-1", "user_id": "victim", "status": "processing",
             "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]
    _, calls = _delete(rows, user_id="attacker")
    assert rows[0]["status"] == "processing", "another user's report was mutated"
    assert calls == [], "an attacker triggered a refund against someone else's row"


# ── Retry intent must not forfeit a completed report (2026-09-16) ─────────────────────
#
# iOS's Retry is delete-then-generate, and its local "failed" verdict can be stale: a
# client clock that outran the server's queue window, a report that completed after the
# card flipped. Deleting a COMPLETED row is unrefundable by construction, and the generate
# that follows charges again — 40 credits for one report the user never saw.


def test_a_retry_delete_of_a_completed_report_is_refused_and_leaves_the_row_alone():
    rows = [{"id": "rep-1", "user_id": "user-1", "status": "completed",
             "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]
    resp, calls = _delete(rows, intent="retry")
    assert rows[0]["status"] == "completed", "the finished report was forfeited"
    assert calls == []
    import json
    body = json.loads(resp.body)
    assert resp.status_code == 409
    assert body["error_code"] == "REPORT_ALREADY_COMPLETED"
    assert body["action"] == "refresh"
    assert body["details"]["report_id"] == "rep-1"


@pytest.mark.parametrize("status", ["processing", "pending", "failed"])
def test_a_retry_delete_of_an_in_flight_report_still_refunds(status):
    rows = [{"id": "rep-1", "user_id": "user-1", "status": status,
             "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]
    resp, calls = _delete(rows, intent="retry")
    assert rows[0]["status"] == "deleted" and rows[0]["is_refunded"] is True
    assert len(calls) == 1 and calls[0]["amount"] == 20
    assert resp == {"message": "Report deleted successfully", "outcome": "refunded"}


def test_a_plain_delete_of_a_completed_report_still_soft_deletes_it():
    """No intent = the user chose Delete on a finished report; that must keep working."""
    rows = [{"id": "rep-1", "user_id": "user-1", "status": "completed",
             "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]
    resp, calls = _delete(rows)
    assert rows[0]["status"] == "deleted" and calls == []
    assert resp == {"message": "Report deleted successfully", "outcome": "soft_deleted",
                    "status_before": "completed"}


@pytest.mark.parametrize("intent", ["", "RETRY ", "cleanup", None])
def test_only_the_retry_intent_refuses(intent):
    rows = [{"id": "rep-1", "user_id": "user-1", "status": "completed",
             "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]
    _delete(rows, intent=intent)
    expected = "completed" if (intent or "").strip().lower() == "retry" else "deleted"
    assert rows[0]["status"] == expected, intent


# ── A raised refund CAS must never forfeit a charged row (2026-09-17) ─────────────────
#
# The CAS `except` used to set `claimed = None` and FALL THROUGH to the unconditional
# soft-delete. A transient 520 on that one UPDATE (a shape prod hits) soft-deleted a
# processing row with `is_refunded=False`: 'deleted' is outside every claimable set, so
# the 20 credits were unreachable forever, silently — and Retry then charged 20 more.


def _cas_raiser(exc):
    """Raise `exc` for the refund CAS only (the UPDATE whose SET carries is_refunded)."""
    return lambda op, values: exc if (op == "update" and values and "is_refunded" in values) else None


def _body(resp):
    import json
    return json.loads(resp.body)


@pytest.mark.parametrize("intent", [None, "retry"])
def test_a_raising_refund_cas_leaves_the_row_untouched_and_answers_busy(intent):
    from tests.test_supabase_transient_classifier import gateway_error
    rows = [{"id": "rep-1", "user_id": "user-1", "status": "processing",
             "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]
    resp, calls = _delete(rows, intent=intent, raise_on=_cas_raiser(gateway_error(520)))
    assert rows[0]["status"] == "processing" and rows[0]["is_refunded"] is False, \
        "a charged in-flight row was forfeited"
    assert calls == []
    assert resp.status_code == 409 and _body(resp)["error_code"] == "SYSTEM_BUSY"
    assert _body(resp)["details"]["step"] == "delete_claim"
    _says_it_is_about_the_report(resp)


def _says_it_is_about_the_report(resp):
    """2026-12-31: SYSTEM_BUSY's own text said "Our analysis engine is at capacity"."""
    text = _body(resp)["user_message"]
    assert "delete this report" in text and "analysis engine" not in text


def test_a_cas_that_committed_but_lost_its_reply_still_refunds():
    """The re-read sees deleted+is_refunded → this call's UPDATE landed → refund now."""
    rows = [{"id": "rep-1", "user_id": "user-1", "status": "processing",
             "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]
    resp, calls = _delete(rows, raise_on=_cas_raiser(RuntimeError("reply lost")),
                          commit_before_raise=True)
    assert rows[0]["status"] == "deleted" and rows[0]["is_refunded"] is True
    # The per-report ref (2026-10-12), exactly once, and never the legacy bare ticker: this
    # re-read does not own the CAS, so a replay must converge to already_refunded.
    assert len(calls) == 1 and calls[0]["amount"] == 20 and calls[0]["ref_id"] == "AAPL:rep-1"
    assert calls[0]["quiet"] is False
    assert resp == {"message": "Report deleted successfully", "outcome": "refunded"}


def test_a_raising_peek_refuses_to_delete_rather_than_guessing():
    """Without the peek the soft-delete cannot tell a finished report from a charged one,
    and under retry intent the peek is the refusal's only evidence — fail closed."""
    from tests.test_supabase_transient_classifier import gateway_error
    for intent in (None, "retry"):
        rows = [{"id": "rep-1", "user_id": "user-1", "status": "completed",
                 "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]
        resp, calls = _delete(rows, intent=intent,
                              raise_on=lambda op, values: gateway_error(520) if op == "select" else None)
        assert rows[0]["status"] == "completed", intent
        assert calls == []
        assert resp.status_code == 409 and _body(resp)["details"]["step"] == "delete_peek"
        _says_it_is_about_the_report(resp)


def test_a_charged_claimable_row_the_cas_missed_is_not_soft_deleted():
    """The CAS matched nothing yet the peek reads processing/unrefunded/charged (a status
    flip between the two statements): soft-deleting would strand the charge."""
    rows = [{"id": "rep-1", "user_id": "user-1", "status": "pending",
             "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]
    # Make the CAS miss: it filters on status IN _REFUNDABLE_ON_DELETE — model the race by
    # having the CAS see a non-claimable status and the peek see a claimable one.
    class _Flip(FakeSupabase):
        def __init__(self, rows):
            super().__init__(rows); self.n = 0
        def table(self, name):
            q = super().table(name)
            orig = q.execute
            def _exec():
                self.n += 1
                if self.n == 1:               # the CAS: pretend the row was 'completed' for it
                    return type("R", (), {"data": []})()
                return orig()
            q.execute = _exec
            return q
    import asyncio
    from app.api.v1.endpoints import research as research_ep
    calls = []
    class _Credits:
        def refund_ledgered(self, *a, **k):
            calls.append(1); return 999
    original = research_ep.CreditService
    research_ep.CreditService = _Credits
    try:
        resp = asyncio.run(research_ep.delete_report("rep-1", intent=None, user={"id": "user-1"}, supabase=_Flip(rows)))
    finally:
        research_ep.CreditService = original
    assert rows[0]["status"] == "pending" and calls == []
    assert resp.status_code == 409 and _body(resp)["details"]["step"] == "delete_claim_race"
    _says_it_is_about_the_report(resp)


def test_a_retry_delete_of_someone_elses_completed_report_reveals_nothing():
    """The peek is scoped to the caller; another user's completed row reads as absent,
    and the plain soft-delete (also scoped) mutates nothing."""
    rows = [{"id": "rep-1", "user_id": "victim", "status": "completed",
             "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]
    resp, calls = _delete(rows, user_id="attacker", intent="retry")
    assert rows[0]["status"] == "completed"
    assert resp["outcome"] == "soft_deleted" and resp["status_before"] is None


# ── The commit-then-error double refund ───────────────────────────────────────────────


def test_the_insert_failure_path_claims_a_committed_row_before_refunding():
    """`insert` raising does NOT prove Postgres rolled back.

    A Cloudflare edge 520 or a read timeout after the commit reaches the failure branch with
    the row PRESENT and pristine (status='pending', is_refunded=False, credits_charged=20) —
    matching every filter the reconciliation sweep uses. The endpoint refunds; hours later the
    sweep wins its own claim, knows nothing about that refund, and refunds AGAIN. By then
    `refund_credits` finds no un-reversed debit, takes its granted-first fallback bounded only
    by the user's CURRENT `used`, and pays out a second time from unrelated spend.

    Source-scanned because the surrounding endpoint needs the full FastAPI dependency graph,
    while the property is structural: the refund on this path must be preceded by the same
    `is_refunded=False` compare-and-set the sweep uses. `test_claim_is_idempotent...` above
    already proves that flag blocks a second claim.
    """
    import re
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "app/api/v1/endpoints/research.py"
    code = src.read_text(encoding="utf-8")
    code = "\n".join("" if l.strip().startswith("#") else l for l in code.splitlines())

    start = code.index("if not insert_ok:")
    end = code.index("return make_error_response", start)
    branch = code[start:end]

    assert 'refund_ledgered' in branch, "the insert-failure branch no longer refunds"
    claim = branch.index('.eq("is_refunded", False)')
    refund = branch.index("refund_ledgered")
    assert claim < refund, (
        "the insert-failure path refunds WITHOUT first claiming a possibly-committed row — "
        "the reconciliation sweep can then refund the same charge a second time"
    )
    assert '"is_refunded": True' in branch[:refund], "the claim does not set the flag"
    assert '.in_("status", ["pending", "processing"])' in branch[:refund]


@pytest.mark.asyncio
async def test_a_claimed_orphan_is_invisible_to_the_sweep():
    """The other half of the pair: once the endpoint sets is_refunded=True, the sweep's own
    claim must find nothing, so the same charge cannot be refunded twice. Real code, not a
    scan."""
    rows = [_row(is_refunded=True)]
    FakeCreditService.calls.clear()

    won = await recon.claim_and_mark_failed("r1", _BLOB, supabase=FakeSupabase(rows))

    assert won is False, "the sweep re-claimed a row the endpoint had already refunded"
    assert FakeCreditService.calls == [], "a second refund was issued for one charge"


# ── migration 142: the reconciliation site must SEE a refund that moved nothing ────────


@pytest.mark.asyncio
async def test_a_no_op_refund_is_logged_with_the_report_id(caplog, pushes):
    """The site's `except Exception` was dead code — `refund_ledgered` never raises, it catches
    and returns None — so this, the ONLY leak log carrying `report_id` for a manual correction,
    could never fire. The claim (is_refunded=True) is already spent by the time it matters."""
    import logging

    FakeCreditService.outcome = {
        "outcome": "no_matching_debit", "refunded": 0, "spendable": 140}
    sb = FakeSupabase([_row()])
    with caplog.at_level(logging.ERROR):
        await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb)

    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors, "a refund that moved nothing produced no ERROR at the reconciliation site"
    msg = errors[0].getMessage()
    assert "REFUND LEAK" in msg and "r1" in msg, (
        f"the leak line must carry the report_id a human needs to correct it: {msg!r}"
    )
    # And the user must not be TOLD their credits are back when they are not — a false
    # reassurance sends them to a balance that never moved. Only observable now that the
    # push is stubbed rather than dying on a blocked socket.
    assert pushes and "credits" not in pushes[0]["body"].lower(), (
        f"a leaked refund still promised the credits back: {pushes!r}"
    )


@pytest.mark.asyncio
async def test_a_partial_reconciled_refund_is_a_leak_and_promises_nothing(caplog, pushes):
    """Charged 20 at 23:50 ET, one chat turn after midnight resets `used` to 1, the sweep
    claims the row at 00:15 and the RPC moves 1 of 20. `refund_ledgered` now answers
    `outcome: partial`; this site must page and must NOT tell the user their credits are back."""
    import logging

    FakeCreditService.outcome = {
        "outcome": "partial", "refunded": 1, "requested": 20, "spendable": 140}
    sb = FakeSupabase([_row(credits_charged=20)])
    with caplog.at_level(logging.ERROR):
        await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb)

    errors = [r for r in caplog.records if r.levelno >= logging.ERROR
              and r.name.startswith("app.services.research_reconciliation")]
    assert errors and "REFUND LEAK" in errors[0].getMessage() and "r1" in errors[0].getMessage()
    assert pushes and "credits have been returned" not in pushes[0]["body"], (
        f"a 1-of-20 refund still promised the credits back: {pushes!r}"
    )


@pytest.mark.asyncio
async def test_a_successful_reconciled_refund_does_not_log_a_leak(caplog, pushes):
    """The success log used to fire unconditionally — including when the refund did nothing."""
    import logging

    FakeCreditService.outcome = {"outcome": "refunded", "refunded": 5, "spendable": 140}
    sb = FakeSupabase([_row()])
    with caplog.at_level(logging.DEBUG):
        await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb)

    # Scoped to THIS module's logger, not to every ERROR anywhere.
    #
    # `claim_and_mark_failed` now notifies the user that their report failed, which reaches
    # `push_dispatch_service` — and with no APNs configured in tests that legitimately logs an
    # ERROR of its own. A blanket "no errors at all" assertion turned this test into a
    # detector of the push configuration, which is not what it is about.
    recon_errors = [
        r for r in caplog.records
        if r.levelno >= logging.ERROR
        and r.name.startswith("app.services.research_reconciliation")
    ]
    assert not recon_errors, (
        f"a refund that succeeded logged an error: {[r.getMessage() for r in recon_errors]}"
    )
    # Anti-vacuity for the leak assertion above: the successful branch DOES say it.
    assert pushes and "credits have been returned" in pushes[0]["body"], (
        f"a completed refund did not tell the user their credits are back: {pushes!r}"
    )


# ── F24-2: a cancel between the claim and the refund must not leak the refund ─────────
#
# The sweep runs in a lifespan task the shutdown block cancels. A cancel that lands while
# the UPDATE is on the wire cancels only the awaiting coroutine; the executor thread cannot
# be interrupted, so PostgREST commits `is_refunded=True` and, with a plain
# `await asyncio.to_thread(_claim)`, the result was discarded — `CancelledError` is a
# BaseException, so neither the refund nor the REFUND LEAK line ever ran and the one-shot
# claim was spent with nothing to show for it.


class _BlockingSupabase(FakeSupabase):
    """The UPDATE blocks on `gate` (simulating the wire) before applying; the test cancels
    the awaiting task while it is blocked."""

    def __init__(self, rows, gate, started):
        super().__init__(rows)
        self._gate, self._started = gate, started

    def table(self, name):
        q = super().table(name)
        outer = self

        class _Blocking(_Query):
            def execute(inner):
                if inner._op == "update":
                    outer._started.set()
                    outer._gate.wait(timeout=5)
                return _Query.execute(inner)

        b = _Blocking(self._store)
        b.raise_on, b.commit_before_raise = q.raise_on, q.commit_before_raise
        return b


async def _yield(seconds: float) -> None:
    """A REAL yield to the loop. `_no_retry_backoff` (autouse, above) replaces
    `asyncio.sleep` module-wide with a no-op that never suspends, so polling with it would
    spin without ever letting the shielded task or its thread run."""
    loop = asyncio.get_running_loop()
    fut = loop.create_future()
    loop.call_later(seconds, fut.set_result, None)
    await fut


async def _wait_until(pred, *, timeout=5.0):
    import time as _time
    deadline = _time.monotonic() + timeout
    while not pred():
        if _time.monotonic() > deadline:
            return False
        await _yield(0.01)
    return True


@pytest.mark.asyncio
async def test_a_cancel_during_the_claim_still_refunds_exactly_once(caplog):
    import logging
    import threading

    gate, started = threading.Event(), threading.Event()
    rows = [_row(credits_charged=20)]
    sb = _BlockingSupabase(rows, gate, started)

    task = asyncio.create_task(recon.claim_and_mark_failed("r1", _BLOB, supabase=sb))
    assert await _wait_until(started.is_set), "the UPDATE never started"
    with caplog.at_level(logging.INFO):
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        gate.set()                                  # the wire answers AFTER the cancel
        assert await _wait_until(lambda: bool(FakeCreditService.calls)), (
            "the UPDATE committed is_refunded=True but the refund never ran — a silent "
            "REFUND LEAK with no log line"
        )
    assert FakeCreditService.calls == [("u1", 20)]
    assert rows[0]["is_refunded"] is True and rows[0]["status"] == "failed"
    assert any("Refunded 20 credits for failed report r1" in r.getMessage() for r in caplog.records)
    # A second pass — the next process's sweep — must find the row already settled.
    assert await recon.claim_and_mark_failed("r1", _BLOB, supabase=FakeSupabase(rows)) is False
    assert FakeCreditService.calls == [("u1", 20)], "the shielded refund ran twice"


@pytest.mark.asyncio
async def test_a_cancel_during_a_claim_whose_refund_leaks_still_pages(caplog):
    """The shield must carry the REFUND LEAK line too — a leak with no page is the worst
    of the shapes this primitive exists to prevent."""
    import logging
    import threading

    FakeCreditService.outcome = {"outcome": "no_matching_debit", "refunded": 0, "spendable": 1}
    gate, started = threading.Event(), threading.Event()
    sb = _BlockingSupabase([_row(credits_charged=20)], gate, started)
    task = asyncio.create_task(recon.claim_and_mark_failed("r1", _BLOB, supabase=sb))
    assert await _wait_until(started.is_set)
    with caplog.at_level(logging.ERROR):
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        gate.set()
        assert await _wait_until(lambda: any(
            "REFUND LEAK" in r.getMessage() and "r1" in r.getMessage() for r in caplog.records
        )), "the refund that moved nothing produced no REFUND LEAK line after a cancel"


@pytest.mark.asyncio
async def test_a_cancel_before_the_update_ran_refunds_nothing():
    """Anti-over-correction: if the CAS never committed there is nothing to refund, and the
    next sweep must see the row untouched."""
    import threading

    gate, started = threading.Event(), threading.Event()
    rows = [_row(credits_charged=20)]
    sb = _BlockingSupabase(rows, gate, started)
    sb._raise_on = lambda op, _set: RuntimeError("connection reset") if op == "update" else None
    task = asyncio.create_task(recon.claim_and_mark_failed("r1", _BLOB, supabase=sb))
    assert await _wait_until(started.is_set)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.set()
    await _yield(0.1)
    assert FakeCreditService.calls == [], "refunded a row the UPDATE never claimed"
    assert rows[0]["is_refunded"] is False


@pytest.mark.asyncio
async def test_a_no_user_id_row_claimed_under_cancel_does_not_crash_the_thread(caplog):
    import logging
    import threading

    gate, started = threading.Event(), threading.Event()
    rows = [_row(credits_charged=20, user_id=None)]
    sb = _BlockingSupabase(rows, gate, started)
    task = asyncio.create_task(recon.claim_and_mark_failed("r1", _BLOB, supabase=sb))
    assert await _wait_until(started.is_set)
    with caplog.at_level(logging.ERROR):
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        gate.set()
        assert await _wait_until(lambda: any(
            "has no user_id" in r.getMessage() for r in caplog.records))
    assert FakeCreditService.calls == []


def test_the_claim_and_the_refund_share_one_shielded_thread_body():
    """Source pin. The shield is only sufficient because the refund is INSIDE the thread
    body: at interpreter exit `_cancel_all_tasks` cancels the shielded inner task before any
    post-await code runs, and only the executor thread is drained."""
    import inspect
    import re

    src = inspect.getsource(recon.claim_and_mark_failed)
    code = "\n".join(re.sub(r"#.*$", "", ln) for ln in src.splitlines())
    assert "inner = asyncio.ensure_future(asyncio.to_thread(_claim_and_settle))" in code
    assert "await asyncio.shield(inner)" in code
    body_start = code.index("def _claim_and_settle")
    body_end = code.index("asyncio.shield(")
    assert "_settle(" in code[body_start:body_end], "the refund left the thread body"
    settle = code[code.index("def _settle"):body_start]
    assert "refund_ledgered" in settle and "REFUND LEAK" in settle
    assert "except asyncio.CancelledError" in code and "raise" in code


@pytest.mark.asyncio
async def test_an_update_that_raises_after_the_cancel_is_logged_not_lost(caplog):
    """With the inner future shielded, an UPDATE that raises AFTER the cancel would only
    surface as asyncio's "exception was never retrieved" at GC. The cancel arm attaches a
    done-callback that logs it by report id."""
    import logging
    import threading

    gate, started = threading.Event(), threading.Event()
    rows = [_row(credits_charged=20)]
    sb = _BlockingSupabase(rows, gate, started)
    sb._raise_on = lambda op, _set: RuntimeError("connection reset") if op == "update" else None
    task = asyncio.create_task(recon.claim_and_mark_failed("r1", _BLOB, supabase=sb))
    assert await _wait_until(started.is_set)
    with caplog.at_level(logging.INFO):
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        gate.set()
        assert await _wait_until(lambda: any(
            "failed after the cancel" in r.getMessage() and "r1" in r.getMessage()
            and "RuntimeError" in r.getMessage() for r in caplog.records))
    assert FakeCreditService.calls == []


# ── 2026-10-12: per-report refs, the CAS-winner legacy fallback, the raised claim ──────
#
# Deep-door charges are named `{TICKER}:{report_id}` since 2026-10-12; rows charged before
# carry the bare ticker. Only a CAS winner may fall back to it, and only on
# `no_matching_debit` — every other outcome proves (or may prove) the per-report debit exists,
# and falling back there IS the double refund.


@pytest.mark.asyncio
async def test_a_legacy_row_falls_back_to_the_bare_ticker_only_on_no_matching_debit(pushes, caplog):
    import logging

    FakeCreditService.outcome_by_ref = {
        "NVDA:r1": {"outcome": "no_matching_debit", "refunded": 0},
        "NVDA": {"outcome": "refunded", "refunded": 5, "spendable": 60},
    }
    with caplog.at_level(logging.WARNING):
        won = await recon.claim_and_mark_failed("r1", _BLOB, supabase=FakeSupabase([_row()]))
    assert won is True
    assert FakeCreditService.ref_ids == ["NVDA:r1", "NVDA"]
    assert FakeCreditService.quiet == [True, False], "the legacy refund must page on a no-match"
    assert pushes and "credits have been returned" in pushes[0]["body"], pushes
    assert any("legacy ref NVDA" in r.getMessage() and "r1" in r.getMessage()
               for r in caplog.records), "the fallback must be visible so it can be retired"


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [
    {"outcome": "already_refunded", "refunded": 0},
    None,                                           # transport fault — the debit may exist
    {"outcome": "partial", "refunded": 1, "requested": 5},
    {"outcome": "capped_to_zero", "refunded": 0},
    {"outcome": "refunded", "refunded": 5},
])
async def test_an_outcome_other_than_no_matching_debit_never_falls_back(outcome, pushes):
    FakeCreditService.outcome_by_ref = {"NVDA:r1": outcome}
    await recon.claim_and_mark_failed("r1", _BLOB, supabase=FakeSupabase([_row()]))
    assert FakeCreditService.ref_ids == ["NVDA:r1"], (
        f"{outcome!r} fell back to the bare ticker — a possible double refund"
    )


@pytest.mark.asyncio
async def test_a_legacy_fallback_that_also_misses_is_a_loud_leak(caplog, pushes):
    import logging

    FakeCreditService.outcome = {"outcome": "no_matching_debit", "refunded": 0}
    with caplog.at_level(logging.ERROR):
        await recon.claim_and_mark_failed("r1", _BLOB, supabase=FakeSupabase([_row()]))
    assert FakeCreditService.ref_ids == ["NVDA:r1", "NVDA"]
    errors = [r.getMessage() for r in caplog.records
              if r.levelno >= logging.ERROR and "REFUND LEAK" in r.getMessage()]
    assert errors and "r1" in errors[-1] and "ref_id=NVDA" in errors[-1], errors
    assert pushes and "credits" not in pushes[0]["body"].lower()


# ── refund_report_charge, the helper itself ─────────────────────────────────────────


@pytest.mark.parametrize("ticker", [None, "", "   "])
def test_a_ticker_less_row_refunds_without_a_ref_and_never_falls_back(ticker):
    calls = []

    def _refund(uid, amount, *, reason, ref_id=None, quiet_no_match=False):
        calls.append((ref_id, quiet_no_match))
        return {"outcome": "no_matching_debit"}

    out, ref = recon.refund_report_charge(
        _refund, "u1", 20, ticker=ticker, report_id="r1",
        reason="report_refund_reconciled", allow_legacy_ref=True,
    )
    assert calls == [(None, False)] and ref is None
    assert out == {"outcome": "no_matching_debit"}


def test_a_row_without_an_id_refunds_without_a_ref():
    calls = []
    out, ref = recon.refund_report_charge(
        lambda uid, amount, *, reason, ref_id=None, quiet_no_match=False:
            calls.append(ref_id) or {"outcome": "refunded"},
        "u1", 20, ticker="AAPL", report_id=None, reason="report_refund_deleted",
        allow_legacy_ref=True,
    )
    assert calls == [None] and ref is None and out["outcome"] == "refunded"


def test_without_the_cas_the_helper_never_falls_back_and_is_never_quiet():
    calls = []

    def _refund(uid, amount, *, reason, ref_id=None, **kw):
        calls.append((ref_id, kw))
        return {"outcome": "no_matching_debit"}

    out, ref = recon.refund_report_charge(
        _refund, "u1", 20, ticker="aapl", report_id="REP-1",
        reason="report_refund_deleted", allow_legacy_ref=False,
    )
    assert calls == [("AAPL:rep-1", {})] and ref == "AAPL:rep-1"
    assert out["outcome"] == "no_matching_debit"


def test_the_helper_reports_the_ref_its_final_call_used():
    answers = {"AAPL:r1": {"outcome": "no_matching_debit"}, "AAPL": None}
    out, ref = recon.refund_report_charge(
        lambda uid, amount, *, reason, ref_id=None, quiet_no_match=False: answers[ref_id],
        "u1", 20, ticker="AAPL", report_id="r1", reason="report_refund_reconciled",
        allow_legacy_ref=True,
    )
    assert out is None and ref == "AAPL", "a fallback whose transport failed must name the legacy ref"


# ── the raised claim (tri-state) ──────────────────────────────────────────────────


def _claim_raiser(exc):
    return lambda op, values: exc if (op == "update" and values and "is_refunded" in values) else None


@pytest.mark.asyncio
async def test_a_claim_whose_reply_was_lost_still_refunds_on_the_per_report_ref(pushes):
    """The UPDATE committed (failed + is_refunded=True) and only its reply was lost. The sweep
    selects is_refunded=False, so it would never see this row again: before 2026-10-12 this was
    a permanent, silent 20-credit leak. The re-read settles it — per-report ref ONLY."""
    from tests.test_supabase_transient_classifier import gateway_error

    rows = [_row(credits_charged=20)]
    sb = FakeSupabase(rows, raise_on=_claim_raiser(gateway_error(520)), commit_before_raise=True)
    won = await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb)
    assert won is True
    assert rows[0]["status"] == "failed" and rows[0]["is_refunded"] is True
    assert FakeCreditService.ref_ids == ["NVDA:r1"] and FakeCreditService.quiet == [False]
    assert pushes and "credits have been returned" in pushes[0]["body"]


@pytest.mark.asyncio
async def test_a_raised_claim_that_never_committed_refunds_nothing(caplog):
    import logging

    rows = [_row(credits_charged=20)]
    sb = FakeSupabase(rows, raise_on=_claim_raiser(RuntimeError("connection reset")))
    with caplog.at_level(logging.WARNING):
        won = await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb)
    assert won is False
    assert FakeCreditService.calls == [], "refunded a row the claim never claimed"
    assert rows[0]["is_refunded"] is False, "the sweep must still see this row"
    assert any("left for the reconciliation sweep" in r.getMessage() for r in caplog.records)
    # ...and the sweep's next pass then claims and refunds it exactly once.
    assert await recon.claim_and_mark_failed("r1", _BLOB, supabase=FakeSupabase(rows)) is True
    assert FakeCreditService.calls == [("u1", 20)]


@pytest.mark.asyncio
async def test_a_raised_claim_on_a_legacy_row_never_uses_the_legacy_ref(caplog, pushes):
    """This call cannot prove it owns the CAS (a concurrent claimer may have refunded via the
    legacy fallback), so the bare ticker could pair with a sibling's debit: loud leak instead."""
    import logging

    FakeCreditService.outcome = {"outcome": "no_matching_debit", "refunded": 0}
    rows = [_row(credits_charged=20)]
    sb = FakeSupabase(rows, raise_on=_claim_raiser(RuntimeError("reply lost")),
                      commit_before_raise=True)
    with caplog.at_level(logging.ERROR):
        await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb)
    assert FakeCreditService.ref_ids == ["NVDA:r1"], "the legacy fallback ran without the CAS"
    assert any("REFUND LEAK" in r.getMessage() and "r1" in r.getMessage() for r in caplog.records)
    assert pushes and "credits" not in pushes[0]["body"].lower()


@pytest.mark.asyncio
async def test_a_raised_claim_on_a_row_someone_else_settled_converges():
    """Another claimer (the sweep, the insert-failure orphan claim) already refunded: the
    re-read sees failed + is_refunded and replays on the per-report ref, which the RPC answers
    `already_refunded` — nothing moves twice."""
    FakeCreditService.outcome = {"outcome": "already_refunded", "refunded": 0, "spendable": 1}
    rows = [_row(status="failed", is_refunded=True, credits_charged=20)]
    sb = FakeSupabase(rows, raise_on=_claim_raiser(RuntimeError("reply lost")))
    assert await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb) is True
    assert FakeCreditService.ref_ids == ["NVDA:r1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("row_over", [
    {"status": "completed", "is_refunded": False},
    {"status": "deleted", "is_refunded": True},     # the DELETE settled it — its refund
    {"status": "failed", "is_refunded": True, "credits_charged": 0},
])
async def test_a_raised_claim_never_refunds_a_row_it_could_not_have_claimed(row_over):
    rows = [_row(**{"credits_charged": 20, **row_over})]
    sb = FakeSupabase(rows, raise_on=_claim_raiser(RuntimeError("reply lost")))
    assert await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb) is False
    assert FakeCreditService.calls == []


@pytest.mark.asyncio
async def test_a_raised_claim_whose_reread_also_fails_pages_and_refunds_nothing(caplog):
    import logging

    rows = [_row(credits_charged=20)]
    sb = FakeSupabase(rows, raise_on=lambda op, values: RuntimeError(f"{op} down"),
                      commit_before_raise=True)
    with caplog.at_level(logging.ERROR):
        assert await recon.claim_and_mark_failed("r1", _BLOB, supabase=sb) is False
    assert FakeCreditService.calls == []
    assert any("POSSIBLE REFUND LEAK" in r.getMessage() and "r1" in r.getMessage()
               for r in caplog.records)


@pytest.mark.asyncio
async def test_a_raised_claim_settles_inside_the_shield_even_when_cancelled(caplog):
    """The re-read and its refund run in the SAME shielded thread body as the claim, so a
    cancel landing mid-UPDATE (a deploy) still settles a claim whose reply was lost."""
    import logging
    import threading

    gate, started = threading.Event(), threading.Event()
    rows = [_row(credits_charged=20)]
    sb = _BlockingSupabase(rows, gate, started)
    sb._raise_on = _claim_raiser(RuntimeError("reply lost"))
    sb._commit_before_raise = True
    task = asyncio.create_task(recon.claim_and_mark_failed("r1", _BLOB, supabase=sb))
    assert await _wait_until(started.is_set)
    with caplog.at_level(logging.INFO):
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        gate.set()
        assert await _wait_until(lambda: bool(FakeCreditService.calls)), (
            "a claim that committed under a cancel was never refunded"
        )
        assert await _wait_until(lambda: any(
            "failed after the cancel" in r.getMessage() and "settled it" in r.getMessage()
            for r in caplog.records))
    assert FakeCreditService.ref_ids == ["NVDA:r1"]


# ── the delete door ─────────────────────────────────────────────────────────────


def test_a_cas_winning_delete_of_a_legacy_row_refunds_via_the_bare_ticker():
    rows = [{"id": "rep-1", "user_id": "user-1", "status": "processing",
             "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]
    resp, calls = _delete(rows, refund_outcome={"by_ref": {
        "AAPL:rep-1": {"outcome": "no_matching_debit", "refunded": 0},
        "AAPL": {"outcome": "refunded", "refunded": 20, "spendable": 40},
    }})
    assert [(c["ref_id"], c["quiet"]) for c in calls] == [("AAPL:rep-1", True), ("AAPL", False)]
    assert resp == {"message": "Report deleted successfully", "outcome": "refunded"}


def test_the_raised_delete_claim_reread_never_uses_the_legacy_ref(caplog):
    """`deleted + is_refunded` is ALSO what an earlier successful DELETE leaves (a re-tap after
    a lost reply): this path cannot prove it owns the CAS, so the bare ticker — which could pair
    with a sibling report's debit — is never tried. A miss is a loud leak instead."""
    import logging

    rows = [{"id": "rep-1", "user_id": "user-1", "status": "processing",
             "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]
    with caplog.at_level(logging.ERROR):
        resp, calls = _delete(rows, raise_on=_cas_raiser(RuntimeError("reply lost")),
                              commit_before_raise=True,
                              refund_outcome={"outcome": "no_matching_debit", "refunded": 0})
    assert [c["ref_id"] for c in calls] == ["AAPL:rep-1"]
    assert resp["outcome"] == "refund_failed"
    assert any("REFUND LEAK" in r.getMessage() and "rep-1" in r.getMessage() for r in caplog.records)


def test_the_delete_handler_runs_its_round_trips_off_the_loop():
    import threading
    from app.api.v1.endpoints import research as research_ep

    seen = []

    class _Tracking(FakeSupabase):
        def table(self, name):
            seen.append(threading.get_ident())
            return super().table(name)

    rows = [{"id": "rep-1", "user_id": "user-1", "status": "processing",
             "is_refunded": False, "credits_charged": 20, "ticker": "AAPL"}]

    class _Credits:
        def refund_ledgered(self, uid, amount, *, reason, ref_id, quiet_no_match=False):
            seen.append(threading.get_ident())
            return {"outcome": "refunded", "refunded": 20}

    original = research_ep.CreditService
    research_ep.CreditService = _Credits
    try:
        async def _run():
            return threading.get_ident(), await research_ep.delete_report(
                "rep-1", intent=None, user={"id": "user-1"}, supabase=_Tracking(rows))
        loop_thread, resp = asyncio.run(_run())
    finally:
        research_ep.CreditService = original
    assert resp["outcome"] == "refunded"
    assert seen and loop_thread not in seen, "a delete round trip ran on the event loop"


@pytest.mark.parametrize("ticker,report_id", [(None, "r1"), ("", "r1"), ("AAPL", None)])
def test_without_the_claim_a_ref_less_row_is_never_refunded_unpaired(ticker, report_id, caplog):
    """The RPC's no-ref_id path refunds granted-first with NO pairing, so it is not replay-safe:
    only a CAS holder may take it. A non-holder (a re-read after a raised claim) pages instead."""
    import logging

    calls = []
    with caplog.at_level(logging.ERROR):
        out, ref = recon.refund_report_charge(
            lambda *a, **k: calls.append(k) or {"outcome": "refunded"},
            "u1", 20, ticker=ticker, report_id=report_id,
            reason="report_refund_deleted", allow_legacy_ref=False,
        )
    assert calls == [] and out is None and ref is None
    assert any("POSSIBLE REFUND LEAK" in r.getMessage() for r in caplog.records)
