"""The report routes, wave 2d of the "View Detailed Analysis" PDF deep check (2026-12-22).

1. `GET /research/reports/{id}/ticker-report` reads its row OFF the event loop (`sb_exec`,
   CLAUDE.md invariant 6) with the same answers as before: an AST pin plus a thread check.
2. A locked plan's (Free) on-request PDF render has a BOUNDED wait
   (`research._LOCKED_RENDER_WAIT_SECONDS`, 45 s, under the app's 60 s GET timeout). Past it
   the open answers SYSTEM_BUSY (409) in the PDF's own words with details
   `{report_id, step: "locked_render_wait"}` — never DATA_INCOMPLETE, which makes the app
   regenerate (refused for a locked plan). The app maps SYSTEM_BUSY to `AppError.apiError`
   (`suggestedAction` `.retry`), so it shows `_PDF_UNAVAILABLE_MESSAGE` with Retry and never
   loops. The render goes on; when it succeeds its bytes are kept ~120 s in process memory
   (`research._LOCKED_PDF_KEPT`, ≤ 8, keyed (report_id, normalized plan, user_id)) for that
   user's retry. Only a render some open gave up on is kept; a failed one never is.
3. The CURRENT-path paid download (`pdf_report_service.stored_pdf_path`): one download, no
   render; a failed or empty download is DATA_INCOMPLETE in the PDF's words (step pdf_download).

Round 2 (review W2D-R1..R3, same day):
R1. The locked open HOLDS the render task it waits on (`research._pdf_flight_leader`). A render
    that ends in the loop turn the wait runs out (3.11's `wait_for` then drops the outcome, and
    the task has already left `_PDF_RENDERS`) is answered with its own outcome — the PDF, or
    DATA_INCOMPLETE for a failed / cancelled / byte-less render — never SYSTEM_BUSY with nothing
    kept. A render that returns no PDF bytes IN time is DATA_INCOMPLETE too, never a blank 200.
R2. The stale path never serves an empty object: the leader's download of the already-current
    file with no bytes renders again; a re-render with no bytes is a failed one (backoff).
R3. The locked wait is pinned against the app's REAL GET /pdf timeout, read from
    `APIEndpoint.swift`.

Hermetic: an in-memory Supabase; the locked render is `pdf.render_report_pdf` replaced by a
counting async fake (`_locked_report_pdf` imports it inside the function: patched at the
SOURCE); the stored render (`pdf._render_report_pdf_sync`, `pdf.generate_and_store_pdf`) is
replaced by recorders that must never run on the current path. Every async test is marked.
"""
from __future__ import annotations

import ast
import asyncio
import copy
import json
import logging
import pathlib
import re
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

import pytest
from fastapi.responses import JSONResponse, Response

from app.api.v1.endpoints import research
from app.services import pdf_report_service as pdf

_RESEARCH_SRC = pathlib.Path(research.__file__)
_APP_ENDPOINT_SWIFT = (pathlib.Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
                       / "Core" / "Services" / "APIEndpoint.swift")
_UID = "u-1"
_RID = "r-1"
_FREE = {"id": _UID, "tier": "free"}
_PRO = {"id": _UID, "tier": "pro"}
_COPY = research._PDF_UNAVAILABLE_MESSAGE
_FLIGHT = (_RID, "locked:free")
_KEEP = (_RID, "free", _UID)
_UNSET = object()


# ── an in-memory Supabase ────────────────────────────────────────────────────

class _Res:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, sb: "_Supabase"):
        self.sb, self.cols, self.filters = sb, "*", []

    def select(self, cols):
        self.cols = cols
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def maybe_single(self):
        return self

    def execute(self):
        self.sb.threads.append(threading.current_thread().name)
        self.sb.selects.append(self.cols)
        if self.sb.fail_select is not None:
            raise self.sb.fail_select
        if self.sb.answer is not _UNSET:
            return self.sb.answer
        rows = [r for r in self.sb.rows if all(r.get(k) == v for k, v in self.filters)]
        if not rows:
            return None                              # supabase-py maybe_single: no row → None
        wanted = [c.strip() for c in self.cols.split(",")]
        return _Res({c: copy.deepcopy(rows[0][c]) for c in wanted if c in rows[0]})


class _Supabase:
    """`research_reports` rows (filtered on every `eq`, so two users never see each other's
    row) and the `research-pdfs` objects. `download_answer` replaces a download's result;
    `fail_download` / `fail_select` raise."""

    def __init__(self, rows=(), objects=None):
        self.rows: List[dict] = [dict(r) for r in rows]
        self.objects: Dict[str, Any] = dict(objects or {})
        self.selects: List[str] = []
        self.threads: List[str] = []
        self.downloads: List[str] = []
        self.fail_select: Optional[BaseException] = None
        self.fail_download: Optional[BaseException] = None
        self.download_answer: Any = _UNSET
        self.answer: Any = _UNSET
        self.storage = self

    def table(self, name):
        assert name == "research_reports", name
        return _Query(self)

    def from_(self, bucket):
        assert bucket == "research-pdfs", bucket
        return self

    def download(self, path):
        self.downloads.append(path)
        if self.fail_download is not None:
            raise self.fail_download
        if self.download_answer is not _UNSET:
            return self.download_answer
        if path not in self.objects:
            raise RuntimeError(f"Object not found: {path}")
        return self.objects[path]


def _row(uid: str = _UID, rid: str = _RID, **over) -> dict:
    return {"id": rid, "user_id": uid, "status": "completed", "ticker": "AAPL",
            "ticker_report_data": {"symbol": "AAPL", "company_name": "Apple"},
            "fair_value_estimate": 150.0, "pdf_status": "ready",
            "pdf_path": pdf.stored_pdf_path(uid, rid), **over}


class _LockedRenders:
    """`pdf.render_report_pdf` (the locked plan's on-request render), counted. Each render
    waits on `gate` (when set), then raises the next of `failures` (when any), else returns
    `result` (default `b"%PDF-locked-<n>"`)."""

    def __init__(self, monkeypatch, *, gate: Optional[asyncio.Event] = None,
                 failures: Optional[List[BaseException]] = None, result: Any = _UNSET):
        self.calls = 0
        self.reports: List[dict] = []
        self.gate, self.failures, self.result = gate, list(failures or []), result

        async def _render(report, fair_value):
            self.calls += 1
            n = self.calls
            self.reports.append(copy.deepcopy(report))
            if self.gate is not None:
                await self.gate.wait()
            if self.failures:
                raise self.failures.pop(0)
            if self.result is not _UNSET:
                return self.result
            return b"%PDF-locked-" + str(n).encode()

        monkeypatch.setattr(pdf, "render_report_pdf", _render)


class _StoredRenders:
    """The stored render's two doors, recorded: on the current path neither may run."""

    def __init__(self, monkeypatch):
        self.calls: List[str] = []

        def _sync(*_a, **_k):
            self.calls.append("render_sync")
            raise AssertionError("the stored render ran on the current path")

        async def _store(*_a, **_k):
            self.calls.append("generate_and_store_pdf")
            raise AssertionError("the stored render ran on the current path")

        monkeypatch.setattr(pdf, "_render_report_pdf_sync", _sync)
        monkeypatch.setattr(pdf, "generate_and_store_pdf", _store)


@pytest.fixture(autouse=True)
def _clean():
    research._LOCKED_PDF_KEPT.clear()
    research._STALE_RERENDER_FAILED.clear()
    assert research._PDF_RENDERS == {}
    assert (research._LOCKED_PDF_SLOTS, research._LOCKED_PDF_SLOT_OPENS) == ({}, {})
    yield
    research._LOCKED_PDF_KEPT.clear()
    research._STALE_RERENDER_FAILED.clear()
    # Cleared before the check, so one failing test never cascades into every later setup.
    leftover = dict(research._PDF_RENDERS)
    research._PDF_RENDERS.clear()
    slots = (dict(research._LOCKED_PDF_SLOTS), dict(research._LOCKED_PDF_SLOT_OPENS))
    research._LOCKED_PDF_SLOTS.clear()
    research._LOCKED_PDF_SLOT_OPENS.clear()
    assert leftover == {}, "a render task outlived its test"
    # Every locked render frees the slot its open claimed, however it ended (the bound counts
    # RENDERS, research._LOCKED_PDF_MAX_IN_FLIGHT): one left over would shrink the bound for good.
    assert slots == ({}, {}), f"a locked render slot outlived its test: {slots}"


async def _until(cond, timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "condition never met"
        await asyncio.sleep(0.005)


async def _open(sb: _Supabase, user: dict = _FREE, rid: str = _RID) -> Any:
    # Bounded, so a wait that is never bounded fails the test instead of hanging it.
    return await asyncio.wait_for(
        research.get_research_report_pdf(rid, user=user, supabase=sb), timeout=5.0,
    )


def _body(resp: Any) -> dict:
    assert isinstance(resp, JSONResponse), resp
    body = json.loads(resp.body)
    assert set(body) == {"error_code", "message", "user_message", "action", "details"}, body
    return body


def _assert_busy(resp: Any, rid: str = _RID) -> None:
    body = _body(resp)
    assert resp.status_code == 409 and body["error_code"] == "SYSTEM_BUSY", body
    assert body["user_message"] == _COPY
    assert body["details"] == {"report_id": rid, "step": "locked_render_wait"}


def _assert_pdf(resp: Any, content: bytes, rid: str = _RID) -> None:
    assert isinstance(resp, Response) and not isinstance(resp, JSONResponse), resp
    assert resp.status_code == 200 and resp.body == content
    assert resp.media_type == "application/pdf"
    assert resp.headers["content-disposition"] == f'inline; filename="caydex_{rid}.pdf"'


# ══ task 1: the ticker-report read is off the event loop ═════════════════════

class _BlockingCalls(ast.NodeVisitor):
    """`.execute()` CALLED where the innermost scope is an `async def` (inside a plain
    `def` / `lambda` it is the payload handed to a thread)."""

    def __init__(self):
        self.stack: List[bool] = []
        self.hits: List[int] = []
        self.sb_exec_calls = 0

    def _scope(self, node, is_async):
        self.stack.append(is_async)
        self.generic_visit(node)
        self.stack.pop()

    def visit_FunctionDef(self, n):
        self._scope(n, False)

    def visit_AsyncFunctionDef(self, n):
        self._scope(n, True)

    def visit_Lambda(self, n):
        self._scope(n, False)

    def visit_Call(self, n):
        if self.stack and self.stack[-1]:
            if isinstance(n.func, ast.Attribute) and n.func.attr == "execute":
                self.hits.append(n.lineno)
            if getattr(n.func, "id", None) == "sb_exec":
                self.sb_exec_calls += 1
        self.generic_visit(n)


def _scan_ticker_report_route(source: str) -> _BlockingCalls:
    tree = ast.parse(source)
    [fn] = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)
            and n.name == "get_research_ticker_report"]
    v = _BlockingCalls()
    v.visit(fn)
    return v


def test_the_ticker_report_route_never_executes_on_the_loop():
    v = _scan_ticker_report_route(_RESEARCH_SRC.read_text(encoding="utf-8"))
    assert v.hits == [], f"sync .execute() on the event loop at line(s) {v.hits}"
    assert v.sb_exec_calls == 1, "the row read goes through sb_exec"


def test_the_off_loop_pin_catches_a_sync_read():
    source = _RESEARCH_SRC.read_text(encoding="utf-8")
    anchor = (
        "    result = await sb_exec(\n"
        "        supabase.table(\"research_reports\").select(\n"
        "            \"id, status, ticker, ticker_report_data\"\n"
        "        ).eq(\"id\", report_id).eq(\"user_id\", user[\"id\"]).maybe_single()\n"
        "    )\n"
    )
    assert source.count(anchor) == 1
    mutant = source.replace(anchor, (
        "    result = supabase.table(\"research_reports\").select(\n"
        "        \"id, status, ticker, ticker_report_data\"\n"
        "    ).eq(\"id\", report_id).eq(\"user_id\", user[\"id\"]).maybe_single().execute()\n"
    ))
    v = _scan_ticker_report_route(mutant)
    assert v.hits and v.sb_exec_calls == 0


@pytest.fixture
def report_fakes(monkeypatch):
    async def _ws_live(payload, ticker):
        return payload

    monkeypatch.setattr(research, "patch_wall_street_consensus_live", _ws_live)
    monkeypatch.setattr(research, "_validation_probe", lambda *a, **k: None)


async def _ticker_report(sb: _Supabase, user: dict = _PRO) -> Any:
    return await research.get_research_ticker_report(_RID, user=user, supabase=sb)


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [_PRO, _FREE])
async def test_the_ticker_report_read_runs_in_a_worker_thread(user, report_fakes):
    sb = _Supabase([_row()])
    loop_thread = threading.current_thread().name
    out = await _ticker_report(sb, user)
    assert isinstance(out, dict) and out["symbol"] == "AAPL"
    assert sb.selects == ["id, status, ticker, ticker_report_data"]
    assert sb.threads and loop_thread not in sb.threads, sb.threads


@pytest.mark.asyncio
@pytest.mark.parametrize("rows, answer", [
    ([], _UNSET),                                     # no row → None
    ([_row(uid="u-2")], _UNSET),                      # another user's row is never read
    ([_row()], _Res(None)),                           # a response with no data
    ([_row()], _Res({})),
])
async def test_a_missing_report_is_still_report_not_found(rows, answer, report_fakes):
    sb = _Supabase(rows)
    sb.answer = answer
    body = _body(await _ticker_report(sb))
    assert body["error_code"] == "REPORT_NOT_FOUND" and body["details"] == {"report_id": _RID}


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["processing", "pending", "failed", "deleted", None, "",
                                    "COMPLETED", "completed ", 0])
async def test_an_unfinished_report_is_still_report_not_ready(status, report_fakes):
    resp = await _ticker_report(_Supabase([_row(status=status)]))
    body = _body(resp)
    assert resp.status_code == 409 and body["error_code"] == "REPORT_NOT_READY"
    assert body["details"] == {"report_id": _RID, "status": status}


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [None, {}, [], "", 0])
async def test_an_empty_report_body_is_still_data_incomplete(data, report_fakes):
    body = _body(await _ticker_report(_Supabase([_row(ticker_report_data=data)])))
    assert body["error_code"] == "DATA_INCOMPLETE"
    assert body["details"] == {"report_id": _RID, "step": "db_lookup"}


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [["x"], "a string", 7, -1, 1e17, 10 ** 400, float("nan"),
                                  float("inf"), True])
async def test_a_report_body_that_is_not_an_object_is_still_data_incomplete(data, report_fakes):
    body = _body(await _ticker_report(_Supabase([_row(ticker_report_data=data)])))
    assert body["error_code"] == "DATA_INCOMPLETE"
    assert body["message"] == "ticker_report_data is not a JSON object"


@pytest.mark.asyncio
async def test_a_raised_read_still_propagates_unchanged(report_fakes):
    sb = _Supabase([_row()])
    boom = RuntimeError("PostgREST: connection reset")
    sb.fail_select = boom
    with pytest.raises(RuntimeError) as e:
        await _ticker_report(sb)
    assert e.value is boom


# ══ task 2: a locked plan's render wait is bounded; its retry is served at once ══

@pytest.mark.asyncio
async def test_concurrent_locked_opens_share_one_render_and_keep_nothing(monkeypatch, caplog):
    gate = asyncio.Event()
    renders = _LockedRenders(monkeypatch, gate=gate)
    sb = _Supabase([_row()])
    with caplog.at_level(logging.INFO, logger=research.logger.name):
        opens = [asyncio.create_task(_open(sb)) for _ in range(6)]
        # The leader plus five opens waiting on it.
        await _until(lambda: renders.calls == 1 and sum(
            "joining the in-flight locked:free render" in m for m in caplog.messages) == 5)
    assert not any(t.done() for t in opens)
    gate.set()
    for resp in await asyncio.gather(*opens):
        _assert_pdf(resp, b"%PDF-locked-1")
    assert renders.calls == 1
    assert research._LOCKED_PDF_KEPT == {}, "only a render an open gave up on is kept"


@pytest.mark.asyncio
async def test_a_render_that_outlasts_the_wait_answers_busy_then_the_retry_is_served(
        monkeypatch, caplog):
    monkeypatch.setattr(research, "_LOCKED_RENDER_WAIT_SECONDS", 0.05)
    gate = asyncio.Event()
    renders = _LockedRenders(monkeypatch, gate=gate)
    sb = _Supabase([_row()])
    with caplog.at_level(logging.WARNING, logger=research.logger.name):
        first = await _open(sb)
    _assert_busy(first)
    leader = research._PDF_RENDERS[_FLIGHT]
    assert not leader.done(), "the render goes on after its open stopped waiting"
    assert any("still running" in m and _RID in m and _UID in m for m in caplog.messages)
    assert research._LOCKED_PDF_KEPT == {}
    gate.set()
    await _until(lambda: _KEEP in research._LOCKED_PDF_KEPT)
    selects_before = len(sb.selects)
    retry = await _open(sb)
    _assert_pdf(retry, b"%PDF-locked-1")
    assert renders.calls == 1, "the retry never renders a second time"
    # Served at once: the route's own row read only, no report body read for a render.
    assert sb.selects[selects_before:] == ["id, status, pdf_path, pdf_status"]
    # Kept for the window: a second retry is served too.
    _assert_pdf(await _open(sb), b"%PDF-locked-1")
    assert renders.calls == 1 and sb.downloads == []


@pytest.mark.asyncio
async def test_a_retry_while_the_render_still_runs_joins_it(monkeypatch, caplog):
    monkeypatch.setattr(research, "_LOCKED_RENDER_WAIT_SECONDS", 0.05)
    gate = asyncio.Event()
    renders = _LockedRenders(monkeypatch, gate=gate)
    sb = _Supabase([_row()])

    def _joins() -> int:
        return sum("joining the in-flight locked:free render" in m for m in caplog.messages)

    with caplog.at_level(logging.INFO, logger=research.logger.name):
        _assert_busy(await _open(sb))
        _assert_busy(await _open(sb))                 # still running: joined, never doubled
        assert renders.calls == 1 and _joins() == 1
        monkeypatch.setattr(research, "_LOCKED_RENDER_WAIT_SECONDS", 5.0)
        third = asyncio.create_task(_open(sb))
        await _until(lambda: _joins() == 2)           # the third open is waiting on the leader
    gate.set()
    _assert_pdf(await third, b"%PDF-locked-1")
    assert renders.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError("weasyprint failed"), ValueError("bad html"),
                                     TimeoutError("url fetch timed out")])
async def test_a_failed_render_after_the_wait_is_never_kept(monkeypatch, caplog, failure):
    monkeypatch.setattr(research, "_LOCKED_RENDER_WAIT_SECONDS", 0.05)
    gate = asyncio.Event()
    renders = _LockedRenders(monkeypatch, gate=gate, failures=[failure])
    sb = _Supabase([_row()])
    _assert_busy(await _open(sb))
    with caplog.at_level(logging.WARNING, logger=research.logger.name):
        gate.set()
        await _until(lambda: research._PDF_RENDERS == {})
        await asyncio.sleep(0.01)                     # the keep callback has run
    assert research._LOCKED_PDF_KEPT == {}
    assert any("nothing kept" in m and type(failure).__name__ in m for m in caplog.messages)
    _assert_pdf(await _open(sb), b"%PDF-locked-2")    # the retry renders again
    assert renders.calls == 2


@pytest.mark.asyncio
async def test_a_cancelled_render_after_the_wait_is_never_kept(monkeypatch, caplog):
    monkeypatch.setattr(research, "_LOCKED_RENDER_WAIT_SECONDS", 0.05)
    gate = asyncio.Event()
    _LockedRenders(monkeypatch, gate=gate)
    sb = _Supabase([_row()])
    _assert_busy(await _open(sb))
    with caplog.at_level(logging.WARNING, logger=research.logger.name):
        research._PDF_RENDERS[_FLIGHT].cancel()       # shutdown cancels the render itself
        await _until(lambda: research._PDF_RENDERS == {})
        await asyncio.sleep(0.01)
    assert research._LOCKED_PDF_KEPT == {}
    assert any("cancelled" in m and "nothing kept" in m for m in caplog.messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [b"", None, "a string", 0, bytearray()])
async def test_a_render_with_no_pdf_bytes_is_never_kept(monkeypatch, result):
    monkeypatch.setattr(research, "_LOCKED_RENDER_WAIT_SECONDS", 0.05)
    gate = asyncio.Event()
    _LockedRenders(monkeypatch, gate=gate, result=result)
    sb = _Supabase([_row()])
    _assert_busy(await _open(sb))
    gate.set()
    await _until(lambda: research._PDF_RENDERS == {})
    await asyncio.sleep(0.01)
    assert research._LOCKED_PDF_KEPT == {}


@pytest.mark.asyncio
async def test_the_renders_own_timeout_is_a_failed_render_not_a_busy_wait(monkeypatch):
    """A TimeoutError raised BY the render (WeasyPrint's url fetch, say) is not the open's wait
    running out: DATA_INCOMPLETE as any failed render, nothing kept, no SYSTEM_BUSY."""
    renders = _LockedRenders(monkeypatch, failures=[TimeoutError("fetch timed out")])
    sb = _Supabase([_row()])
    resp = await _open(sb)
    body = _body(resp)
    assert resp.status_code == 502 and body["error_code"] == "DATA_INCOMPLETE"
    assert body["user_message"] == _COPY
    assert body["details"] == {"report_id": _RID, "step": "locked_pdf"}
    assert renders.calls == 1 and research._LOCKED_PDF_KEPT == {}


async def _kept_after_a_timeout(monkeypatch, sb: _Supabase, user: dict = _FREE) -> _LockedRenders:
    monkeypatch.setattr(research, "_LOCKED_RENDER_WAIT_SECONDS", 0.05)
    gate = asyncio.Event()
    renders = _LockedRenders(monkeypatch, gate=gate)
    _assert_busy(await _open(sb, user))
    gate.set()
    await _until(lambda: bool(research._LOCKED_PDF_KEPT))
    renders.gate = None
    return renders


@pytest.mark.asyncio
async def test_the_kept_pdf_is_never_served_to_another_user(monkeypatch):
    # Two rows under one id (impossible in Postgres, where id is the key): the memo still keys
    # on the user, not on the report alone.
    sb = _Supabase([_row(), _row(uid="u-2")])
    renders = await _kept_after_a_timeout(monkeypatch, sb)
    assert set(research._LOCKED_PDF_KEPT) == {_KEEP}
    _assert_pdf(await _open(sb, {"id": "u-2", "tier": "free"}), b"%PDF-locked-2")
    assert renders.calls == 2
    _assert_pdf(await _open(sb), b"%PDF-locked-1")    # the first user's retry is still served
    assert renders.calls == 2


@pytest.mark.asyncio
async def test_a_paid_plan_never_reads_the_kept_locked_pdf(monkeypatch):
    sb = _Supabase([_row()], objects={pdf.stored_pdf_path(_UID, _RID): b"%PDF-stored-full"})
    await _kept_after_a_timeout(monkeypatch, sb)
    stored = _StoredRenders(monkeypatch)
    _assert_pdf(await _open(sb, _PRO), b"%PDF-stored-full")
    assert sb.downloads == [pdf.stored_pdf_path(_UID, _RID)] and stored.calls == []


@pytest.mark.asyncio
async def test_the_kept_pdf_is_never_served_to_another_locked_plan(monkeypatch):
    """Only Free is locked today. Were another plan locked (a future tier), its copy must
    never be the Free copy: the memo keys on the normalized plan."""
    sb = _Supabase([_row()])
    renders = await _kept_after_a_timeout(monkeypatch, sb)
    monkeypatch.setattr(research, "congress_holders_unlocked", lambda tier: False)
    _assert_pdf(await _open(sb, _PRO), b"%PDF-locked-2")
    assert renders.calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", [None, "", "FREE", " free ", "gold", 5, ["pro"]])
async def test_every_spelling_of_the_locked_plan_shares_the_kept_pdf(monkeypatch, tier):
    sb = _Supabase([_row()])
    renders = await _kept_after_a_timeout(monkeypatch, sb)
    _assert_pdf(await _open(sb, {"id": _UID, "tier": tier}), b"%PDF-locked-1")
    assert renders.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("over, code", [
    ({"status": "deleted"}, "REPORT_NOT_FOUND"),
    ({"status": "processing"}, "REPORT_NOT_READY"),
    ({"status": None}, "REPORT_NOT_READY"),
    ({"user_id": "someone-else"}, "REPORT_NOT_FOUND"),
])
async def test_the_kept_pdf_never_skips_the_routes_own_checks(monkeypatch, over, code):
    sb = _Supabase([_row()])
    await _kept_after_a_timeout(monkeypatch, sb)
    sb.rows[0].update(over)
    assert _body(await _open(sb))["error_code"] == code


@pytest.mark.asyncio
async def test_an_expired_kept_pdf_is_rendered_again(monkeypatch):
    sb = _Supabase([_row()])
    renders = await _kept_after_a_timeout(monkeypatch, sb)
    monkeypatch.setattr(research, "_LOCKED_PDF_KEEP_SECONDS", 0.0)
    _assert_pdf(await _open(sb), b"%PDF-locked-2")
    assert renders.calls == 2 and _KEEP not in research._LOCKED_PDF_KEPT


def test_the_memo_keeps_at_most_eight_and_drops_the_oldest():
    keys = [(f"r-{i}", "free", _UID) for i in range(research._LOCKED_PDF_KEEP_MAX + 3)]
    for i, key in enumerate(keys):
        research._remember_locked_pdf(key, b"%PDF-" + str(i).encode())
    assert research._LOCKED_PDF_KEEP_MAX == 8
    assert list(research._LOCKED_PDF_KEPT) == keys[3:]
    assert research._kept_locked_pdf(keys[0]) is None
    assert research._kept_locked_pdf(keys[-1]) == b"%PDF-10"
    # Kept again → newest: the next one in drops the one after it instead.
    research._remember_locked_pdf(keys[3], b"%PDF-again")
    research._remember_locked_pdf(("r-new", "free", _UID), b"%PDF-new")
    assert keys[3] in research._LOCKED_PDF_KEPT and keys[4] not in research._LOCKED_PDF_KEPT
    assert len(research._LOCKED_PDF_KEPT) == 8


def test_the_memo_drops_expired_entries(monkeypatch):
    stale = ("r-old", "free", _UID)
    research._LOCKED_PDF_KEPT[stale] = (time.monotonic() - 121.0, b"%PDF-old")
    assert research._kept_locked_pdf(stale) is None and stale not in research._LOCKED_PDF_KEPT
    research._LOCKED_PDF_KEPT[stale] = (time.monotonic() - 121.0, b"%PDF-old")
    research._remember_locked_pdf(_KEEP, b"%PDF-new")      # a write prunes expired entries
    assert list(research._LOCKED_PDF_KEPT) == [_KEEP]
    assert research._kept_locked_pdf(("r-1", "free", "u-2")) is None
    assert research._kept_locked_pdf(("r-1", "pro", _UID)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome, kept", [
    (b"%PDF-ok", b"%PDF-ok"), (bytearray(b"%PDF-ba"), b"%PDF-ba"),
    (b"", None), (None, None), ("text", None), (0, None),
    (RuntimeError("boom"), None), ("cancel", None),
])
async def test_the_keep_callback_keeps_only_real_pdf_bytes(outcome, kept, caplog):
    fut = asyncio.get_running_loop().create_future()
    if outcome == "cancel":
        fut.cancel()
    elif isinstance(outcome, BaseException):
        fut.set_exception(outcome)
    else:
        fut.set_result(outcome)
    with caplog.at_level(logging.INFO, logger=research.logger.name):
        research._keep_locked_pdf_for_retry(_KEEP, fut)    # never raises
    assert research._kept_locked_pdf(_KEEP) == kept
    assert any(_RID in m and _UID in m for m in caplog.messages)


_APP_PDF_TIMEOUT_RE = r"case \.getResearchReportPDF:\s*\n\s*return (\d+)"


def _app_pdf_timeout(swift: str) -> int:
    m = re.search(_APP_PDF_TIMEOUT_RE, swift)
    assert m, "the PDF download timeout moved (APIEndpoint.getResearchReportPDF)"
    return int(m.group(1))


def _locked_wait_fits(wait: float, app_timeout: int) -> bool:
    # 10 s of room: the route reads two rows before it waits, and the answer must still arrive.
    return 0 < wait <= app_timeout - 10


def test_the_locked_wait_is_under_the_apps_get_timeout():
    """Read from the app itself (`APIEndpoint.getResearchReportPDF`, the same pattern as the
    stale wait's pin): a lowered app timeout must fail here, or the locked open would show up
    as a network error instead of the PDF's own sentence with Retry."""
    swift = _APP_ENDPOINT_SWIFT.read_text(encoding="utf-8")
    timeout = _app_pdf_timeout(swift)
    assert _locked_wait_fits(research._LOCKED_RENDER_WAIT_SECONDS, timeout), (
        research._LOCKED_RENDER_WAIT_SECONDS, timeout)
    assert 60 <= research._LOCKED_PDF_KEEP_SECONDS <= 300


def test_the_timeout_pin_fails_when_the_app_timeout_is_lowered():
    swift = _APP_ENDPOINT_SWIFT.read_text(encoding="utf-8")
    timeout = _app_pdf_timeout(swift)
    assert swift.count("case .getResearchReportPDF:") >= 1
    lowered = re.sub(r"(case \.getResearchReportPDF:\s*\n\s*return )\d+", r"\g<1>45", swift)
    assert _app_pdf_timeout(lowered) == 45 != timeout
    assert not _locked_wait_fits(research._LOCKED_RENDER_WAIT_SECONDS, _app_pdf_timeout(lowered))


def _fn(name: str) -> ast.AST:
    tree = ast.parse(_RESEARCH_SRC.read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


def test_no_new_locked_path_failure_is_swallowed():
    for name in ("_keep_locked_pdf_for_retry", "_locked_render_outlived_its_wait",
                 "_kept_locked_pdf", "_remember_locked_pdf", "_locked_report_pdf",
                 "_finished_locked_render", "_pdf_flight_leader", "_pdf_single_flight",
                 "_rerender_stale_pdf", "_store_report_pdf"):
        for handler in (n for n in ast.walk(_fn(name)) if isinstance(n, ast.ExceptHandler)):
            calls = {getattr(c.func, "attr", getattr(c.func, "id", None))
                     for c in ast.walk(handler) if isinstance(c, ast.Call)}
            raises = any(isinstance(n, ast.Raise) for n in ast.walk(handler))
            assert raises or calls & {"warning", "error", "exception"} or (
                "make_error_response" in calls), (name, handler.lineno)


def test_the_memo_is_never_written_to_storage():
    for name in ("_keep_locked_pdf_for_retry", "_locked_render_outlived_its_wait",
                 "_kept_locked_pdf", "_remember_locked_pdf", "_finished_locked_render"):
        names = {getattr(c.func, "attr", getattr(c.func, "id", None))
                 for c in ast.walk(_fn(name)) if isinstance(c, ast.Call)}
        assert not names & {"upload", "storage", "from_", "table", "sb_exec", "execute"}, name


# ══ task 3: the CURRENT-path paid download ═══════════════════════════════════

@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["pro", "premium", " PRO ", "Premium"])
async def test_a_paid_plan_downloads_its_current_file_once_and_renders_nothing(monkeypatch, tier):
    stored = _StoredRenders(monkeypatch)
    locked = _LockedRenders(monkeypatch)
    path = pdf.stored_pdf_path(_UID, _RID)
    sb = _Supabase([_row()], objects={path: b"%PDF-current"})
    _assert_pdf(await _open(sb, {"id": _UID, "tier": tier}), b"%PDF-current")
    assert sb.downloads == [path]
    assert sb.selects == ["id, status, pdf_path, pdf_status"]
    assert stored.calls == [] and locked.calls == 0
    assert research._STALE_RERENDER_FAILED == {}


@pytest.mark.asyncio
async def test_an_upper_case_id_is_still_the_current_file(monkeypatch):
    rid = str(uuid.uuid4())
    path = pdf.stored_pdf_path(_UID, rid)
    stored = _StoredRenders(monkeypatch)
    sb = _Supabase([_row(rid=rid, pdf_path=path)], objects={path: b"%PDF-current"})
    _assert_pdf(await _open(sb, _PRO, rid=rid.upper()), b"%PDF-current", rid=rid)
    assert sb.downloads == [path] and stored.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [
    RuntimeError("Object not found"), OSError("connection reset"), TimeoutError("read timeout"),
    ConnectionResetError(54, "reset"), ValueError("bad response"),
])
async def test_a_failed_current_download_is_data_incomplete_in_the_pdfs_words(
        monkeypatch, caplog, failure):
    stored = _StoredRenders(monkeypatch)
    sb = _Supabase([_row()])
    sb.fail_download = failure
    with caplog.at_level(logging.ERROR, logger=research.logger.name):
        resp = await _open(sb, _PRO)
    body = _body(resp)
    assert resp.status_code == 502 and body["error_code"] == "DATA_INCOMPLETE"
    assert body["user_message"] == _COPY
    assert body["message"] == "Stored PDF could not be retrieved"
    assert body["details"] == {"report_id": _RID, "step": "pdf_download"}
    assert sb.downloads == [pdf.stored_pdf_path(_UID, _RID)] and stored.calls == []
    assert any("PDF download failed" in m and _RID in m and _UID in m for m in caplog.messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [b"", None, bytearray(), "", 0])
async def test_an_empty_current_object_is_data_incomplete_never_a_blank_pdf(
        monkeypatch, caplog, answer):
    stored = _StoredRenders(monkeypatch)
    sb = _Supabase([_row()])
    sb.download_answer = answer
    with caplog.at_level(logging.ERROR, logger=research.logger.name):
        resp = await _open(sb, _PRO)
    body = _body(resp)
    assert resp.status_code == 502 and body["error_code"] == "DATA_INCOMPLETE"
    assert body["user_message"] == _COPY
    assert body["details"] == {"report_id": _RID, "step": "pdf_download"}
    assert stored.calls == []
    assert any("returned no PDF bytes" in m and _RID in m for m in caplog.messages)


@pytest.mark.asyncio
async def test_a_bytearray_download_is_served_as_its_bytes(monkeypatch):
    """Starlette renders only bytes / memoryview: a bytearray body used to raise."""
    stored = _StoredRenders(monkeypatch)
    sb = _Supabase([_row()])
    sb.download_answer = bytearray(b"%PDF-ba")
    _assert_pdf(await _open(sb, _PRO), b"%PDF-ba")
    assert stored.calls == []


# ══ round 2 (review W2D-R1..R3) ══════════════════════════════════════════════
#
# R1: a locked render that ends in the very loop turn its open's wait runs out. 3.11's
# `wait_for` then cancels its waiter and DROPS what the waiter received, and the leader has
# already left `_PDF_RENDERS`: the open must read the outcome from the task it HOLDS — the
# bytes (200), or a failure (DATA_INCOMPLETE) — never SYSTEM_BUSY with nothing kept and a
# second full render on the retry.

_LOCKED_WAIT = 30.0          # distinct from `_open`'s own 5 s bound, so only it is intercepted
_REAL_WAIT_FOR = asyncio.wait_for


def _the_wait_runs_out_as_the_render_ends(monkeypatch, *, cancel_leader: bool = False) -> None:
    """`asyncio.wait_for`, for the locked wait only: let the render END (and leave the map),
    then answer as a `wait_for` whose timer fired in that same loop turn does — its waiter
    cancelled, whatever the waiter received dropped, TimeoutError."""
    monkeypatch.setattr(research, "_LOCKED_RENDER_WAIT_SECONDS", _LOCKED_WAIT)

    async def _wait_for(aw, timeout):
        if timeout != _LOCKED_WAIT:
            return await _REAL_WAIT_FOR(aw, timeout)
        waiter = asyncio.ensure_future(aw)
        if cancel_leader:
            research._PDF_RENDERS[_FLIGHT].cancel()       # shutdown cancels the render itself
        await _until(lambda: _FLIGHT not in research._PDF_RENDERS)
        waiter.cancel()
        try:
            await waiter
        except (asyncio.CancelledError, Exception) as e:  # dropped, exactly as wait_for drops it
            logging.getLogger(__name__).info("simulated wait_for dropped %s", type(e).__name__)
        raise asyncio.TimeoutError()

    monkeypatch.setattr(asyncio, "wait_for", _wait_for)


@pytest.mark.asyncio
async def test_a_render_ending_as_the_wait_runs_out_is_served_not_busy(monkeypatch, caplog):
    renders = _LockedRenders(monkeypatch)
    _the_wait_runs_out_as_the_render_ends(monkeypatch)
    sb = _Supabase([_row()])
    with caplog.at_level(logging.INFO, logger=research.logger.name):
        resp = await _open(sb)
    _assert_pdf(resp, b"%PDF-locked-1")
    assert renders.calls == 1 and research._LOCKED_PDF_KEPT == {}
    assert any("ended as its open's" in m and _RID in m and _UID in m for m in caplog.messages)
    assert not any("answering SYSTEM_BUSY" in m for m in caplog.messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("failures, result", [
    ([RuntimeError("weasyprint failed")], _UNSET),
    ([TimeoutError("url fetch timed out")], _UNSET),   # the render's OWN timeout
    ([ValueError("bad html")], _UNSET),
    ([], b""), ([], None), ([], "a string"), ([], 0), ([], bytearray()),
])
async def test_a_render_failing_as_the_wait_runs_out_is_data_incomplete(
        monkeypatch, caplog, failures, result):
    renders = _LockedRenders(monkeypatch, failures=failures, result=result)
    _the_wait_runs_out_as_the_render_ends(monkeypatch)
    sb = _Supabase([_row()])
    with caplog.at_level(logging.ERROR, logger=research.logger.name):
        resp = await _open(sb)
    body = _body(resp)
    assert resp.status_code == 502 and body["error_code"] == "DATA_INCOMPLETE"
    assert body["user_message"] == _COPY
    assert body["details"] == {"report_id": _RID, "step": "locked_pdf"}
    assert renders.calls == 1 and research._LOCKED_PDF_KEPT == {}
    assert any("Locked PDF render failed" in m and _RID in m and _UID in m
               for m in caplog.messages)


@pytest.mark.asyncio
async def test_a_render_cancelled_as_the_wait_runs_out_is_data_incomplete(monkeypatch):
    _LockedRenders(monkeypatch, gate=asyncio.Event())
    _the_wait_runs_out_as_the_render_ends(monkeypatch, cancel_leader=True)
    resp = await _open(_Supabase([_row()]))
    body = _body(resp)
    assert body["error_code"] == "DATA_INCOMPLETE"
    assert body["details"] == {"report_id": _RID, "step": "locked_pdf"}
    assert research._LOCKED_PDF_KEPT == {}


@pytest.mark.asyncio
async def test_a_render_ending_at_the_real_deadline_is_served_or_kept_never_lost(monkeypatch):
    """The reviewer's race on the REAL `wait_for`: the render ends 0.5 ms before the wait's
    deadline (before the fix: SYSTEM_BUSY with nothing kept in 48 of 50 runs). Whichever side
    of the deadline each run lands on, the open answers the PDF, or answers SYSTEM_BUSY and
    the PDF is kept for the retry."""
    monkeypatch.setattr(research, "_LOCKED_RENDER_WAIT_SECONDS", 0.03)
    deadline: Dict[str, float] = {}

    async def _wait_for(aw, timeout):
        if timeout == research._LOCKED_RENDER_WAIT_SECONDS:
            deadline["at"] = asyncio.get_running_loop().time() + timeout - 0.0005
        return await _REAL_WAIT_FOR(aw, timeout)

    async def _render(report, fair_value):
        loop = asyncio.get_running_loop()
        ends = loop.create_future()
        loop.call_at(deadline["at"], ends.set_result, None)
        await ends
        return b"%PDF-at-the-deadline"

    monkeypatch.setattr(asyncio, "wait_for", _wait_for)
    monkeypatch.setattr(pdf, "render_report_pdf", _render)
    sb = _Supabase([_row()])
    outcomes: Dict[str, int] = {}
    for _ in range(12):
        research._LOCKED_PDF_KEPT.clear()
        resp = await _open(sb)
        if isinstance(resp, JSONResponse):
            _assert_busy(resp)
            await _until(lambda: _KEEP in research._LOCKED_PDF_KEPT, timeout=2.0)
            assert research._kept_locked_pdf(_KEEP) == b"%PDF-at-the-deadline"
            outcomes["busy_kept"] = outcomes.get("busy_kept", 0) + 1
        else:
            _assert_pdf(resp, b"%PDF-at-the-deadline")
            outcomes["served"] = outcomes.get("served", 0) + 1
        await _until(lambda: research._PDF_RENDERS == {})
    assert sum(outcomes.values()) == 12, outcomes


@pytest.mark.asyncio
async def test_the_open_waits_on_the_task_it_holds_never_a_second_one():
    """`_pdf_single_flight(..., leader=)` awaits the task it is given — even one that already
    ended and left the map (a render with no await ends before its open's waiter first runs):
    `start` never runs again, and nothing new enters the map."""
    loop = asyncio.get_running_loop()
    starts: List[int] = []

    async def _start() -> bytes:
        starts.append(1)
        return b"%PDF-held"

    key = ("r-held", "locked:free")
    leader = research._pdf_flight_leader(key, _start)
    assert research._PDF_RENDERS[key] is leader and leader.get_loop() is loop
    await _until(lambda: research._PDF_RENDERS == {})          # ended and settled
    assert await research._pdf_single_flight(key, _start, leader=leader) == b"%PDF-held"
    assert starts == [1] and research._PDF_RENDERS == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [b"", None, "a string", 0, bytearray(), -1, 1e17, 10 ** 400])
async def test_a_render_with_no_pdf_bytes_in_time_is_data_incomplete_never_blank(
        monkeypatch, caplog, result):
    renders = _LockedRenders(monkeypatch, result=result)
    with caplog.at_level(logging.ERROR, logger=research.logger.name):
        resp = await _open(_Supabase([_row()]))
    body = _body(resp)
    assert resp.status_code == 502 and body["error_code"] == "DATA_INCOMPLETE"
    assert body["user_message"] == _COPY
    assert body["details"] == {"report_id": _RID, "step": "locked_pdf"}
    assert renders.calls == 1 and research._LOCKED_PDF_KEPT == {}
    assert any("no PDF bytes" in m and _RID in m and _UID in m for m in caplog.messages)


@pytest.mark.asyncio
async def test_a_bytearray_locked_render_is_served_as_its_bytes(monkeypatch):
    _LockedRenders(monkeypatch, result=bytearray(b"%PDF-locked-ba"))
    _assert_pdf(await _open(_Supabase([_row()])), b"%PDF-locked-ba")


# R2: the stale path's own download. The route read a STALE key; by the time the leader reads
# the row an earlier render made it CURRENT, and the current object downloads with no bytes.
# That is never a blank 200: the leader renders again (the upload upserts the same key).

_LEGACY = f"reports/{_UID}/{_RID}.pdf"
_CURRENT = pdf.stored_pdf_path(_UID, _RID)


class _StaleQuery:
    def __init__(self, sb: "_StaleSupabase"):
        self.sb, self.cols, self.payload = sb, "*", None

    def select(self, cols):
        self.cols = cols
        return self

    def update(self, payload):
        self.payload = payload
        return self

    def eq(self, key, value):
        return self

    def maybe_single(self):
        return self

    def execute(self):
        if self.payload is not None:
            self.sb.updates.append(dict(self.payload))
            return _Res([{"id": _RID}])
        path = self.sb.reads.pop(0) if len(self.sb.reads) > 1 else self.sb.reads[0]
        row = _row(pdf_path=path)
        self.sb.selects.append(self.cols)
        return _Res({c.strip(): copy.deepcopy(row[c.strip()]) for c in self.cols.split(",")})


class _StaleSupabase:
    """Each row read sees the next of `reads` (the route's, then the leader's; the last
    repeats); `objects` by key."""

    def __init__(self, reads: List[str], objects: Dict[str, Any]):
        self.reads, self.objects = list(reads), dict(objects)
        self.selects: List[str] = []
        self.updates: List[dict] = []
        self.downloads: List[str] = []
        self.storage = self

    def table(self, name):
        assert name == "research_reports", name
        return _StaleQuery(self)

    def from_(self, bucket):
        assert bucket == "research-pdfs", bucket
        return self

    def download(self, path):
        self.downloads.append(path)
        if path not in self.objects:
            raise RuntimeError(f"Object not found: {path}")
        return self.objects[path]


class _StoredRender:
    """`pdf.generate_and_store_pdf` (stores `content` at the current key) and
    `pdf.remove_stored_pdf` (removes the key from `sb.objects`), recorded."""

    def __init__(self, monkeypatch, sb: _StaleSupabase, content: Any = b"%PDF-fresh"):
        self.calls: List[str] = []
        self.removed: List[str] = []

        async def _store(report_id, data, fair_value, user_id, *, supabase):
            self.calls.append(report_id)
            path = pdf.stored_pdf_path(user_id, report_id)
            sb.objects[path] = content
            return pdf.StoredPdf(path, content)

        async def _remove(supabase, path, *, user_id, report_id, step, named_by_row=False):
            self.removed.append(path)
            sb.objects.pop(path, None)
            return True

        monkeypatch.setattr(pdf, "generate_and_store_pdf", _store)
        monkeypatch.setattr(pdf, "remove_stored_pdf", _remove)


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", [b"", None, bytearray(), "", 0])
async def test_an_empty_current_object_on_the_stale_path_is_rendered_again(
        monkeypatch, caplog, empty):
    sb = _StaleSupabase([_LEGACY, _CURRENT], {_LEGACY: b"%PDF-old", _CURRENT: empty})
    render = _StoredRender(monkeypatch, sb)
    with caplog.at_level(logging.WARNING, logger=research.logger.name):
        resp = await _open(sb, _PRO)
    _assert_pdf(resp, b"%PDF-fresh")
    assert render.calls == [_RID], "the empty object is re-stored by one render"
    assert sb.downloads == [_CURRENT], "the leader's one download; the route never downloads"
    assert sb.updates[-1]["pdf_path"] == _CURRENT and sb.updates[-1]["pdf_status"] == "ready"
    assert render.removed == [], "the row's key is the new file's: nothing to remove"
    assert research._STALE_RERENDER_FAILED == {}
    assert any("downloaded with no PDF bytes" in m and _RID in m and _UID in m
               for m in caplog.messages)


@pytest.mark.asyncio
async def test_a_current_object_on_the_stale_path_is_served_without_a_render(monkeypatch):
    sb = _StaleSupabase([_LEGACY, _CURRENT],
                        {_LEGACY: b"%PDF-old", _CURRENT: bytearray(b"%PDF-cur")})
    render = _StoredRender(monkeypatch, sb)
    _assert_pdf(await _open(sb, _PRO), b"%PDF-cur")
    assert render.calls == [] and sb.updates == [] and sb.downloads == [_CURRENT]


@pytest.mark.asyncio
@pytest.mark.parametrize("content", [b"", None, bytearray(), "", 0])
async def test_a_stale_re_render_with_no_pdf_bytes_is_never_a_blank_pdf(
        monkeypatch, caplog, content):
    """The re-render itself gives no bytes: a failed re-render (backoff), and the route's
    guarded download of the key it read answers — here that file was already removed by the
    render's cleanup, so DATA_INCOMPLETE in the PDF's words (the app regenerates once)."""
    sb = _StaleSupabase([_LEGACY], {_LEGACY: b"%PDF-old"})
    render = _StoredRender(monkeypatch, sb, content=content)
    with caplog.at_level(logging.WARNING, logger=research.logger.name):
        resp = await _open(sb, _PRO)
    body = _body(resp)
    assert resp.status_code == 502 and body["error_code"] == "DATA_INCOMPLETE"
    assert body["user_message"] == _COPY
    assert body["details"] == {"report_id": _RID, "step": "pdf_download"}
    assert render.calls == [_RID]
    assert set(research._STALE_RERENDER_FAILED) == {(_RID, _UID)}
    assert any("gave no PDF bytes" in m and _RID in m and _UID in m for m in caplog.messages)


@pytest.mark.asyncio
async def test_a_stale_re_render_with_no_bytes_serves_the_stored_file_when_it_is_still_there(
        monkeypatch):
    sb = _StaleSupabase([_LEGACY], {_LEGACY: b"%PDF-old"})
    render = _StoredRender(monkeypatch, sb, content=b"")

    async def _keep(*_a, **_k):                     # Storage refused the removal
        return False

    monkeypatch.setattr(pdf, "remove_stored_pdf", _keep)
    _assert_pdf(await _open(sb, _PRO), b"%PDF-old")
    assert render.calls == [_RID]
    assert set(research._STALE_RERENDER_FAILED) == {(_RID, _UID)}
