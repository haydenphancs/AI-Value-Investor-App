"""
Regression for the charge-refund-AND-deliver money bug (capstone review HIGH):

A report can sit queued behind the agent semaphore long enough that its
created_at ages past the 900s reconciliation threshold; the sweep then refunds
it + flips status='failed'. When it finally finishes, ResearchService.generate_report's
completion write MUST NOT revive that already-refunded row to 'completed' (which
would refund the user AND deliver the report). The write is now conditional on
is_refunded=False AND status in (pending,processing); 0 rows matched → drop the
result (no delivery, no cache seed).

We drive generate_report down the shared-cache-HIT path (no agent needed) and
flip the Supabase update's matched-row count.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

import app.services.research_service as rs
from app.services.research_service import ResearchService

_CACHED = {
    "company_name": "Apple Inc.",
    "executive_summary_text": "ok",
    "executive_summary_bullets": [],
    "core_thesis": {"bull_case": [], "bear_case": []},
    "macro_data": {},
    "critical_factors": [],
    "quality_score": 70,
}


def _supabase(matched: bool) -> MagicMock:
    """Chain mock: the conditional completion update resolves to a result whose
    `.data` is non-empty (row matched) or empty (already reconciled)."""
    q = MagicMock()
    for m in ("table", "update", "eq", "in_"):
        getattr(q, m).return_value = q
    q.execute.return_value = MagicMock(data=([{"id": "rid"}] if matched else []))
    return q


def _service(matched: bool, monkeypatch):
    svc = object.__new__(ResearchService)        # skip __init__ (no real clients)
    svc.supabase = _supabase(matched)
    monkeypatch.setattr(svc, "_update_status", lambda *a, **k: None)
    monkeypatch.setattr(svc, "_lookup_shared_cache", AsyncMock(return_value=_CACHED))
    monkeypatch.setattr(rs, "compute_quality_score", lambda persona, data: 70)
    upsert = AsyncMock()
    monkeypatch.setattr(rs, "upsert_cached_report", upsert)

    # The delivery path ends in `_notify_report_ready`, whose FUNCTION-SCOPED
    # `from app.services.push_dispatch_service import get_push_dispatch_service`
    # resolves from the SOURCE module on every call — patch there, not on `rs`.
    # Unstubbed, the real dispatcher read `notification_settings`, `device_tokens`,
    # `notifications` and the ETF lookup straight from Supabase. Those calls were
    # blocked and `_notify_report_ready` swallows everything by design ("a push failure
    # must not turn a delivered report into a failed one"), so the test stayed green
    # while the push it now asserts on never actually ran.
    notify = AsyncMock(return_value=1)
    monkeypatch.setattr(
        "app.services.push_dispatch_service.get_push_dispatch_service",
        lambda: MagicMock(notify_users=notify),
    )
    return svc, upsert, notify


@pytest.mark.asyncio
async def test_completion_dropped_when_already_reconciled(monkeypatch):
    """Reconciled (update matches 0 rows) → NO delivery: upsert_cached_report
    is never called, so the refunded report is not also delivered."""
    svc, upsert, notify = _service(matched=False, monkeypatch=monkeypatch)

    await svc.generate_report("rid", "AAPL", "warren_buffett", "u1")

    upsert.assert_not_called()
    # `_notify_report_ready` sits after the conditional write for exactly this reason:
    # "a refunded report can never notify". Now that the dispatcher is stubbed rather
    # than failing on a blocked socket, that placement is actually observable.
    notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_completion_delivers_when_row_still_live(monkeypatch):
    """Normal case (row still pending/processing, not refunded) → the write
    matches and the report IS delivered (cache seeded)."""
    svc, upsert, notify = _service(matched=True, monkeypatch=monkeypatch)

    await svc.generate_report("rid", "AAPL", "warren_buffett", "u1")

    upsert.assert_awaited_once()
    notify.assert_awaited_once()


# ── Terminal statuses are owned by someone else ──────────────────────────────
#
# `_update_status` was an unconditional `UPDATE ... WHERE id = ?`, so it wrote over
# whatever terminal state a row had reached. Two live resurrections came out of that:
#
#   * the user DELETED an in-flight report (status='deleted', already refunded) and a
#     later worker failure rewrote it to 'failed' — the card reappeared in the Reports
#     list, complete with a Retry button, for a report they had already been refunded;
#   * the reconciliation sweep claimed an orphan ('failed' + is_refunded=True) and the
#     still-running worker's next progress tick wrote 'processing' back over it,
#     making a fully-settled row look live again.


def _status_recorder() -> tuple[MagicMock, dict]:
    seen: dict = {}
    q = MagicMock()
    for m in ("table", "update", "eq"):
        getattr(q, m).return_value = q

    def _in(col, vals):
        seen.setdefault("in_", []).append((col, list(vals)))
        return q

    q.in_.side_effect = _in
    q.execute.return_value = MagicMock(data=[])
    return q, seen


@pytest.mark.parametrize(
    "status,progress",
    [("processing", 5), ("failed", 0), ("completed", 100)],
)
def test_every_status_write_is_scoped_to_an_active_row(status, progress):
    svc = ResearchService.__new__(ResearchService)
    q, seen = _status_recorder()
    svc.supabase = q

    svc._update_status("rid", status, progress, current_step="x")

    assert seen.get("in_"), (
        f"_update_status({status!r}) issued an UNSCOPED update — it can overwrite a "
        "'deleted' row the user already had refunded, or revive one the sweep settled"
    )
    assert ("status", ["pending", "processing"]) in seen["in_"]


def test_status_writes_never_admit_a_terminal_state_to_the_filter():
    """The filter is the guard; widening it to include a terminal status would
    reintroduce the resurrection while leaving this file's other tests green."""
    assert rs._ACTIVE_STATUSES == ["pending", "processing"]
    for terminal in ("completed", "failed", "deleted"):
        assert terminal not in rs._ACTIVE_STATUSES


# ── F08-8: the completion write and every status tick run OFF the event loop ──
#
# `generate_report` used to call `_update_status` (a sync Supabase UPDATE) six times per
# report straight from the coroutine, and the completion UPDATE — carrying the ~200 KB
# report JSONB — the same way. Each one parked the single event loop for a round trip.

import threading


@pytest.mark.asyncio
async def test_status_ticks_and_the_completion_write_leave_the_loop_thread(monkeypatch):
    loop_thread = threading.get_ident()
    threads: dict = {"status": set(), "completion": set()}

    svc = object.__new__(ResearchService)
    q = MagicMock()
    for m in ("table", "update", "eq", "in_"):
        getattr(q, m).return_value = q

    def _execute():
        threads["completion"].add(threading.get_ident())
        return MagicMock(data=[{"id": "rid"}])
    q.execute.side_effect = _execute
    svc.supabase = q

    def _status(*a, **k):
        threads["status"].add(threading.get_ident())
    monkeypatch.setattr(svc, "_update_status", _status)
    monkeypatch.setattr(svc, "_lookup_shared_cache", AsyncMock(return_value=_CACHED))
    monkeypatch.setattr(rs, "compute_quality_score", lambda persona, data: 70)
    monkeypatch.setattr(rs, "upsert_cached_report", AsyncMock())
    monkeypatch.setattr(
        "app.services.push_dispatch_service.get_push_dispatch_service",
        lambda: MagicMock(notify_users=AsyncMock(return_value=1)),
    )

    assert await svc.generate_report("rid", "AAPL", "warren_buffett", "u1") is True
    assert threads["status"], "no status tick was recorded — the harness is broken"
    assert loop_thread not in threads["status"], "a status tick ran ON the event loop"
    assert threads["completion"] and loop_thread not in threads["completion"], (
        "the completion UPDATE ran ON the event loop"
    )


@pytest.mark.asyncio
async def test_the_failure_stamp_leaves_the_loop_thread_too(monkeypatch):
    loop_thread = threading.get_ident()
    seen: list = []
    svc = object.__new__(ResearchService)
    svc.supabase = MagicMock()

    def _status(report_id, status, progress, current_step=None, error_message=None):
        seen.append((status, error_message, threading.get_ident()))
    monkeypatch.setattr(svc, "_update_status", _status)
    monkeypatch.setattr(svc, "_lookup_shared_cache", AsyncMock(side_effect=RuntimeError("db down")))

    with pytest.raises(RuntimeError):
        await svc.generate_report("rid", "AAPL", "warren_buffett", "u1")
    # The failure stamp is error-only since 2026-10-12 (status=None): 'failed' is written by
    # the worker's refund claim, in the same UPDATE. It must still leave the loop thread.
    stamps = [t for st, err, t in seen if err]
    assert stamps and loop_thread not in stamps
    assert not any(st == "failed" for st, _err, _t in seen), "generate_report stamped 'failed'"


# ── the write lands, its reply is lost (2026-12-19) ───────────────────────────

import httpx  # noqa: E402


def _lost_reply(monkeypatch, row):
    """The completion UPDATE raises; `row(sent)` is what the re-read then finds (or raises)."""
    svc, upsert, notify = _service(matched=True, monkeypatch=monkeypatch)
    monkeypatch.setattr("app.utils.supabase_errors.time.sleep", lambda _s: None)
    sent: dict = {}
    q = svc.supabase

    def _update(data):
        sent.update(data)
        w = MagicMock()
        w.eq.return_value = w.in_.return_value = w
        w.execute.side_effect = httpx.ReadTimeout("reply lost")
        return w

    r = MagicMock()
    r.eq.return_value = r.limit.return_value = r

    def _read():
        got = row(sent)
        if isinstance(got, Exception):
            raise got
        return MagicMock(data=got)

    r.execute.side_effect = _read
    q.update = _update
    q.select = lambda *_: r
    return svc, upsert, notify


def _as_postgres(stamp):
    return stamp.replace("+00:00", "+00")


@pytest.mark.asyncio
async def test_a_completion_whose_reply_was_lost_is_still_delivered(monkeypatch):
    svc, upsert, notify = _lost_reply(monkeypatch, lambda sent: [
        {"status": "completed", "is_refunded": False,
         "completed_at": _as_postgres(sent["completed_at"])}])
    assert await svc.generate_report("rid", "AAPL", "warren_buffett", "u1") is True
    upsert.assert_awaited_once()
    notify.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("row", [
    lambda s: [{"status": "processing", "is_refunded": False, "completed_at": None}],
    lambda s: [{"status": "completed", "is_refunded": True, "completed_at": s["completed_at"]}],
    lambda s: [{"status": "failed", "is_refunded": True, "completed_at": None}],
    lambda s: [{"status": "completed", "is_refunded": False,
                "completed_at": "2026-01-01T00:00:00+00:00"}],          # another worker's
    lambda s: [{"status": "completed", "is_refunded": False, "completed_at": "junk"}],
    lambda s: [],
    lambda s: RuntimeError("the re-read failed too"),
])
async def test_any_other_row_raises_the_original_error(monkeypatch, row):
    """The raise is what refunds: it must survive, unchanged, unless the row proves delivery."""
    svc, upsert, notify = _lost_reply(monkeypatch, row)
    with pytest.raises(httpx.ReadTimeout):
        await svc.generate_report("rid", "AAPL", "warren_buffett", "u1")
    upsert.assert_not_called()
    notify.assert_not_awaited()
