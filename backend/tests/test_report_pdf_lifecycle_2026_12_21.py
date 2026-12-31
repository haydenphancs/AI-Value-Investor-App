"""The stored report PDF's lifecycle (2026-12-21, findings #47 #48 #49 #50 #51 #52 #53 #66 #67 #73).

* #47/#66 — a stored file's key carries `PDF_RENDER_VERSION` (`stored_pdf_path`); a paid open of
  a file at another version re-renders it ONCE, serves the new bytes and removes the old object,
  or serves the stored file when that render fails. The render FINGERPRINT below fails the
  build when the output code changes without a version bump.
* #48 — every render (stored or a locked plan's on-request copy) runs in ONE two-thread pool.
* #67 — one render per report at a time: the eager render, regenerate and GET's stale re-render
  join one leader task (`research._pdf_single_flight`); a cancelled caller never cancels it.
* #49 — every Supabase call on these paths is off the event loop (AST pin).
* #50/#68 — a paid-path PDF failure speaks the PDF's own `_PDF_UNAVAILABLE_MESSAGE`.
* #51 — no swallowed failure; a cancelled render leaves 'pending', which the app recovers.
* #52 — the row write is conditional; an upload for a vanished row is removed; the previous
  file is removed after a new one is stored.
* #53 — a Supabase error on the PDF routes answers a typed error, never a generic 500.
* #73 — the app's two stored-report reads and the PDF apply the same display patches.

Hermetic: an in-memory Supabase (rows + Storage objects), the render step replaced by a counting
fake (`pdf._render_report_pdf_sync`), except where the real build_context / template is the
point. Every async test is marked (pytest-asyncio strict mode).
"""
from __future__ import annotations

import ast
import asyncio
import copy
import hashlib
import json
import logging
import pathlib
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional

import pytest
from fastapi import HTTPException
from fastapi.responses import JSONResponse, Response
from fastapi.testclient import TestClient

import app.database as database
from app.api.v1.endpoints import research
from app.api.v1.endpoints import ticker_report as tr
from app.api.v1.endpoints.users import _purge_research_pdfs
from app.config import settings
from app.core.security import rate_limiter
from app.dependencies import get_current_user, get_current_user_id, get_current_user_or_guest
from app.services import pdf_report_service as pdf

_BACKEND = pathlib.Path(__file__).resolve().parents[1]
_APP = _BACKEND / "app"
_RESEARCH_SRC = _APP / "api" / "v1" / "endpoints" / "research.py"
_TICKER_REPORT_SRC = _APP / "api" / "v1" / "endpoints" / "ticker_report.py"
_PDF_SRC = _APP / "services" / "pdf_report_service.py"

_UID = "u-1"
_PRO = {"id": _UID, "tier": "pro"}
_FREE = {"id": _UID, "tier": "free"}
_LEGACY = f"reports/{_UID}/r-1.pdf"
_COPY = research._PDF_UNAVAILABLE_MESSAGE
_KEY = ("r-1", f"stored:{_UID}")


# ── an in-memory Supabase ─────────────────────────────────────────────────────

class _Res:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db: "_DB"):
        self.db, self.op, self.cols, self.payload = db, "select", "*", None
        self.filters: List[tuple] = []
        self.single = False

    def select(self, cols: str = "*"):
        self.op, self.cols = "select", cols
        return self

    def update(self, payload: dict):
        self.op, self.payload = "update", dict(payload)
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def maybe_single(self):
        self.single = True
        return self

    def execute(self):
        return self.db._execute(self)


class _Bucket:
    def __init__(self, db: "_DB"):
        self.db = db

    def upload(self, path, content, options=None):
        return self.db._storage("upload", path, content)

    def download(self, path):
        return self.db._storage("download", path)

    def remove(self, paths):
        return self.db._storage("remove", paths)

    def list(self, prefix, options=None):
        return self.db._storage("list", prefix, options)


def _same(key, stored, wanted) -> bool:
    if key == "id" and isinstance(stored, str) and isinstance(wanted, str):
        return stored.lower() == wanted.lower()
    return stored == wanted


class _DB:
    """Rows of `research_reports` and the `research-pdfs` objects. `fail[op]` raises on that op
    (select / update / upload / download / remove); `on_upload` runs inside an upload;
    `after_select(cols)` runs after a select has read its rows. `id` matches in any letter case,
    as a Postgres uuid does."""

    def __init__(self, rows=(), objects=None):
        self.rows: Dict[str, dict] = {r["id"]: dict(r) for r in rows}
        self.objects: Dict[str, bytes] = dict(objects or {})
        self.lock = threading.RLock()
        self.log: List[tuple] = []
        self.fail: Dict[str, BaseException] = {}
        self.on_upload = None
        self.after_select = None
        self.storage = self

    def table(self, name):
        assert name == "research_reports", name
        return _Query(self)

    def from_(self, bucket):
        assert bucket == "research-pdfs", bucket
        return _Bucket(self)

    def ops(self, name: str) -> List[tuple]:
        return [entry for entry in self.log if entry[0] == name]

    def _execute(self, q: _Query):
        with self.lock:
            self.log.append((q.op, tuple(q.filters), threading.current_thread().name))
            if q.op in self.fail:
                raise self.fail[q.op]
            match = [r for r in self.rows.values() if all(_same(k, r.get(k), v) for k, v in q.filters)]
            if q.op == "select":
                cols = None if q.cols.strip() == "*" else [c.strip() for c in q.cols.split(",")]
                out = [copy.deepcopy(r) if cols is None else {c: copy.deepcopy(r.get(c)) for c in cols}
                       for r in match]
                if self.after_select is not None:
                    self.after_select(q.cols)
                if q.single:
                    return _Res(out[0]) if out else None   # supabase-py: no row → None
                return _Res(out)
            for r in match:
                r.update(q.payload)
            return _Res([dict(r) for r in match])

    def _storage(self, op, arg, extra=None):
        with self.lock:
            self.log.append((op, arg if not isinstance(arg, list) else tuple(arg),
                             threading.current_thread().name))
            if op in self.fail:
                raise self.fail[op]
            if op == "upload":
                if self.on_upload is not None:
                    self.on_upload(arg)
                self.objects[arg] = bytes(extra)
                return {"Key": arg}
            if op == "download":
                if arg not in self.objects:
                    raise RuntimeError(f"Object not found: {arg}")
                return self.objects[arg]
            if op == "remove":
                return [{"name": p} for p in arg if self.objects.pop(p, None) is not None]
            # list(prefix): the direct children's names, sorted, paged
            prefix = arg.rstrip("/") + "/"
            names = sorted(k[len(prefix):] for k in self.objects if k.startswith(prefix)
                           and "/" not in k[len(prefix):])
            limit = (extra or {}).get("limit", 100)
            offset = (extra or {}).get("offset", 0)
            return [{"name": n} for n in names[offset:offset + limit]]


def _row(**over) -> dict:
    return {"id": "r-1", "user_id": _UID, "status": "completed", "ticker": "AAPL",
            "ticker_report_data": {"symbol": "AAPL"}, "fair_value_estimate": None,
            "pdf_status": "ready", "pdf_path": _LEGACY, **over}


class _Renderer:
    """Replaces the sync render (`pdf._render_report_pdf_sync`, which the pool runs): counts
    calls, records threads and peak concurrency; may wait on a gate, sleep, or fail."""

    def __init__(self, monkeypatch, *, delay: float = 0.0, fail_times: int = 0,
                 gate: Optional[threading.Event] = None, on_render=None):
        self.calls, self.running, self.peak = 0, 0, 0
        self.threads: List[str] = []
        self.data: Dict[int, Any] = {}
        self.lock = threading.Lock()
        self.delay, self.fail_times, self.gate, self.on_render = delay, fail_times, gate, on_render
        monkeypatch.setattr(pdf, "_render_report_pdf_sync", self._render)

    def _render(self, data, fair_value):
        with self.lock:
            self.calls += 1
            n = self.calls
            self.data[n] = copy.deepcopy(data)
            self.running += 1
            self.peak = max(self.peak, self.running)
            self.threads.append(threading.current_thread().name)
        try:
            if self.gate is not None:
                assert self.gate.wait(5), "the render gate never opened"
            if self.delay:
                time.sleep(self.delay)
            if self.on_render is not None:
                self.on_render()
            if n <= self.fail_times:
                raise RuntimeError(f"render #{n} failed")
            return b"%PDF-new-" + str(n).encode()
        finally:
            with self.lock:
                self.running -= 1


@pytest.fixture
def db(monkeypatch):
    """A fresh in-memory Supabase that `get_supabase()` (the eager render's client) returns."""
    store = _DB()
    monkeypatch.setattr(database, "get_supabase", lambda: store)
    rate_limiter.clear()
    research._STALE_RERENDER_FAILED.clear()      # process-local backoff: one test's failure
    assert research._PDF_RENDERS == {}
    yield store
    rate_limiter.clear()
    research._STALE_RERENDER_FAILED.clear()
    assert research._PDF_RENDERS == {}, "a render task outlived its callers"


async def _until(cond, timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "condition never met"
        await asyncio.sleep(0.005)


def _body(resp) -> dict:
    assert isinstance(resp, JSONResponse), resp
    return json.loads(resp.body)


async def _get(db_, user=_PRO):
    return await research.get_research_report_pdf("r-1", user=user, supabase=db_)


async def _regenerate(db_, user=_PRO):
    return await research.regenerate_research_report_pdf("r-1", user=user, supabase=db_)


# ── 1. the versioned key ──────────────────────────────────────────────────────

def test_the_stored_key_is_versioned_and_under_the_users_prefix():
    path = pdf.stored_pdf_path(_UID, "r-1")
    assert path == f"reports/{_UID}/r-1.r{pdf.PDF_RENDER_VERSION}.pdf"
    assert pdf.PDF_RENDER_VERSION >= 2, "version 1 is the unversioned key (files before the 2026-12-22 deploy, claimed guest files)"
    assert path.startswith(f"reports/{_UID}/")
    assert pdf.is_current_pdf_path(path, _UID, "r-1")
    for stale in (_LEGACY, f"reports/{_UID}/r-1.r1.pdf", f"reports/guest/r-1.r2.pdf",
                  f"reports/other/r-1.r{pdf.PDF_RENDER_VERSION}.pdf", "", None, 5, b"x"):
        assert not pdf.is_current_pdf_path(stale, _UID, "r-1"), stale


@pytest.mark.parametrize("path, ok", [
    (_LEGACY, True),
    (f"reports/{_UID}/r-1.r2.pdf", True),
    (f"reports/{_UID}/r-1.r17.pdf", True),
    (f"reports/{_UID}/r-10.pdf", False),          # another report sharing the prefix
    (f"reports/{_UID}/other.pdf", False),
    (f"reports/other-user/r-1.pdf", False),
    (f"reports/{_UID}/../other-user/r-1.pdf", False),
    (f"reports/{_UID}//r-1.pdf", False),
    (f"reports/{_UID}/sub/r-1.pdf", False),
    (f"reports/{_UID}/r-1.txt", False),
    (f"avatars/{_UID}/r-1.pdf", False),
    ("", False), (None, False), (7, False), (["x"], False),
])
def test_only_this_reports_own_object_is_ever_removable(path, ok):
    assert pdf.is_removable_pdf_path(path, _UID, "r-1") is ok


@pytest.mark.parametrize("user_id, report_id", [("", "r-1"), (_UID, ""), (None, "r-1"), ("..", "r-1")])
def test_a_blank_or_odd_identity_removes_nothing(user_id, report_id):
    assert not pdf.is_removable_pdf_path(f"reports/{user_id}/{report_id}.pdf", user_id, report_id)


def test_account_deletion_purges_every_version_of_the_pdf():
    store = _DB(objects={
        _LEGACY: b"v1", pdf.stored_pdf_path(_UID, "r-1"): b"v2",
        pdf.stored_pdf_path(_UID, "r-2"): b"v2b", "reports/someone-else/r-9.r2.pdf": b"keep",
    })
    assert _purge_research_pdfs(store, _UID) is None
    assert store.objects == {"reports/someone-else/r-9.r2.pdf": b"keep"}


# ── 2. ONE bounded render pool (#48) ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_every_render_shares_two_threads_off_the_loop(db, monkeypatch):
    for i in range(6):
        db.rows[f"r-{i}"] = _row(id=f"r-{i}", pdf_status=None, pdf_path=None)
    for i in (6, 7):
        db.rows[f"r-{i}"] = _row(id=f"r-{i}")
    r = _Renderer(monkeypatch, delay=0.05)
    loop_thread = threading.current_thread().name
    outs = await asyncio.gather(
        *(research._generate_report_pdf(f"r-{i}", _UID) for i in range(6)),
        *(research.get_research_report_pdf(f"r-{i}", user=_FREE, supabase=db) for i in (6, 7)),
    )
    assert outs[:6] == ["ready"] * 6
    assert all(isinstance(o, Response) and o.status_code == 200 for o in outs[6:])
    assert r.calls == 8 and r.peak <= 2, (r.calls, r.peak)
    assert all(t.startswith("pdf-render") for t in r.threads), r.threads
    assert loop_thread not in r.threads and len(set(r.threads)) <= 2
    assert pdf._render_executor._max_workers == 2


def test_the_module_has_exactly_one_render_pool():
    tree = ast.parse(_PDF_SRC.read_text(encoding="utf-8"))
    pools = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "id", getattr(n.func, "attr", None)) == "ThreadPoolExecutor"]
    assert len(pools) == 1
    fns = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for name in ("render_report_pdf", "generate_and_store_pdf"):
        called = {getattr(c.func, "id", None) for c in ast.walk(fns[name]) if isinstance(c, ast.Call)}
        assert "_render_in_pool" in called, name
    # Never a render through the default executor (`asyncio.to_thread(render_pdf_bytes, …)`).
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        if getattr(call.func, "attr", None) == "to_thread" and call.args:
            assert getattr(call.args[0], "id", None) not in {
                "render_pdf_bytes", "render_html", "build_context", "_render_report_pdf_sync"}


# ── 3. one render per report (#67) ────────────────────────────────────────────

@pytest.mark.asyncio
async def test_concurrent_opens_regenerates_and_the_eager_render_make_one_render(db, monkeypatch):
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    r = _Renderer(monkeypatch, delay=0.3)
    outs = await asyncio.gather(
        research._generate_report_pdf("r-1", _UID),
        *(_get(db) for _ in range(5)),
        *(_regenerate(db) for _ in range(3)),
    )
    assert r.calls == 1, r.calls
    assert len(db.ops("upload")) == 1
    assert outs[0] == "ready"
    for resp in outs[1:6]:
        assert resp.status_code == 200 and resp.body == b"%PDF-new-1"
    assert outs[6:] == [{"report_id": "r-1", "pdf_status": "ready"}] * 3
    assert db.rows["r-1"]["pdf_path"] == pdf.stored_pdf_path(_UID, "r-1")


@pytest.mark.asyncio
async def test_a_fresh_reports_eager_render_and_regenerates_make_one_render(db, monkeypatch):
    db.rows["r-1"] = _row(pdf_status=None, pdf_path=None)
    r = _Renderer(monkeypatch, delay=0.3)
    outs = await asyncio.gather(research._generate_report_pdf("r-1", _UID),
                                *(_regenerate(db) for _ in range(4)))
    assert r.calls == 1 and outs[0] == "ready"
    assert outs[1:] == [{"report_id": "r-1", "pdf_status": "ready"}] * 4
    assert db.objects == {pdf.stored_pdf_path(_UID, "r-1"): b"%PDF-new-1"}


@pytest.mark.asyncio
async def test_a_cancelled_caller_never_cancels_the_render(db, monkeypatch):
    db.rows["r-1"] = _row(pdf_status=None, pdf_path=None)
    gate = threading.Event()
    r = _Renderer(monkeypatch, gate=gate)
    try:
        starter = asyncio.create_task(research._generate_report_pdf("r-1", _UID))
        await _until(lambda: r.calls == 1)
        joiner = asyncio.create_task(_regenerate(db))
        survivor = asyncio.create_task(research._generate_report_pdf("r-1", _UID))
        await asyncio.sleep(0.1)          # both are waiting on the leader
        starter.cancel()                  # the caller that STARTED the render
        joiner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await starter
        with pytest.raises(asyncio.CancelledError):
            await joiner
        assert not research._PDF_RENDERS[_KEY].done()
    finally:
        gate.set()
    assert await survivor == "ready"
    assert r.calls == 1
    assert db.rows["r-1"]["pdf_status"] == "ready"
    assert db.rows["r-1"]["pdf_path"] == pdf.stored_pdf_path(_UID, "r-1")


@pytest.mark.asyncio
async def test_a_failed_render_reaches_every_caller_and_is_never_kept(db, monkeypatch):
    db.rows["r-1"] = _row(pdf_status=None, pdf_path=None)
    r = _Renderer(monkeypatch, delay=0.2, fail_times=1)
    outs = await asyncio.gather(*(research._generate_report_pdf("r-1", _UID) for _ in range(3)))
    assert outs == ["failed"] * 3 and r.calls == 1
    assert db.rows["r-1"]["pdf_status"] == "failed" and db.objects == {}
    assert research._PDF_RENDERS == {}
    # Nothing cached: the next call renders again.
    assert await research._generate_report_pdf("r-1", _UID) == "ready" and r.calls == 2
    assert db.rows["r-1"]["pdf_status"] == "ready"


@pytest.mark.asyncio
async def test_a_failed_leader_reaches_every_open_as_the_stored_file(db, monkeypatch):
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    r = _Renderer(monkeypatch, delay=0.2, fail_times=1)
    outs = await asyncio.gather(*(_get(db) for _ in range(4)))
    assert r.calls == 1
    assert [o.body for o in outs] == [b"%PDF-old"] * 4


# ── 4. stale files (#47 #66 #52) ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_stale_file_is_rerendered_once_served_new_and_the_old_object_removed(db, monkeypatch):
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    r = _Renderer(monkeypatch)
    resp = await _get(db)
    assert resp.status_code == 200 and resp.body == b"%PDF-new-1"
    current = pdf.stored_pdf_path(_UID, "r-1")
    assert db.rows["r-1"]["pdf_path"] == current and db.rows["r-1"]["pdf_status"] == "ready"
    assert db.objects == {current: b"%PDF-new-1"}, "the v1 object is removed"
    # The row write is conditional on BOTH the id and the owner.
    updates = [filters for op, filters, _t in db.ops("update")]
    assert updates and all(("id", "r-1") in f and ("user_id", _UID) in f for f in updates)
    # The next open serves the stored file: no second render.
    again = await _get(db)
    assert again.body == b"%PDF-new-1" and r.calls == 1
    assert [a for op, a, _t in db.ops("download")] == [current]


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", ["render", "upload", "update"])
async def test_a_failed_rerender_serves_the_stored_file(db, monkeypatch, caplog, fail):
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    r = _Renderer(monkeypatch, fail_times=1 if fail == "render" else 0)
    if fail != "render":
        db.fail[fail] = RuntimeError(f"{fail} refused")
    with caplog.at_level(logging.WARNING):
        resp = await _get(db)
    assert resp.status_code == 200 and resp.body == b"%PDF-old"
    # The row keeps its good (older) file: never marked failed.
    assert db.rows["r-1"]["pdf_status"] == "ready" and db.rows["r-1"]["pdf_path"] == _LEGACY
    assert _LEGACY in db.objects
    assert any("serving the stored file as it is" in m and "r-1" in m for m in caplog.messages)
    assert r.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("odd", [f"reports/{_UID}/../someone/r-1.pdf", f"reports/{_UID}/r-10.pdf",
                                 "elsewhere/r-1.pdf", f"reports/{_UID}/sub/r-1.pdf"])
async def test_a_stored_key_that_is_not_this_reports_object_is_never_overwritten_by_an_open(
        db, monkeypatch, caplog, odd):
    """R2B-C1: the row is the only handle on that object. An open serves it as it is and
    renders nothing, so the row keeps naming it."""
    db.rows["r-1"] = _row(pdf_path=odd)
    db.objects[odd] = b"%PDF-odd"
    r = _Renderer(monkeypatch)
    with caplog.at_level(logging.WARNING):
        resp = await _get(db)
    assert resp.status_code == 200 and resp.body == b"%PDF-odd"
    assert r.calls == 0 and db.rows["r-1"]["pdf_path"] == odd and db.objects[odd] == b"%PDF-odd"
    assert not db.ops("update") and not db.ops("remove")
    assert any("is not this report's object" in m and odd in m for m in caplog.messages)


@pytest.mark.asyncio
async def test_a_regenerate_over_a_foreign_key_leaves_it_and_logs_its_only_handle(
        db, monkeypatch, caplog):
    """A regenerate (the app's recovery) still stores the report's file; the odd object it
    replaced in the row is never deleted, and the row no longer names it, so its full key is
    logged at ERROR for removal by hand."""
    odd = f"reports/{_UID}/../someone/r-1.pdf"
    db.rows["r-1"] = _row(pdf_path=odd)
    db.objects[odd] = b"%PDF-odd"
    _Renderer(monkeypatch)
    with caplog.at_level(logging.WARNING):
        assert await _regenerate(db) == {"report_id": "r-1", "pdf_status": "ready"}
    assert db.rows["r-1"]["pdf_path"] == pdf.stored_pdf_path(_UID, "r-1")
    assert db.objects[odd] == b"%PDF-odd" and not db.ops("remove")
    assert any("cleanup refused" in m for m in caplog.messages)
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any("OUTSIDE the account's deletion prefix" in m and odd in m and "r-1" in m
               for m in errors), errors


@pytest.mark.asyncio
async def test_a_guest_era_key_is_rerendered_and_its_object_removed(db, monkeypatch):
    """47-guest-prefix: the guest claim keeps `reports/<install bucket>/<id>.pdf` when Storage
    refused both its move and its removal. The first paid open stores the new file under the
    account and removes the guest object, so nothing is left outside the deletion prefix."""
    guest = "reports/guest-bucket-123/r-1.pdf"
    db.rows["r-1"] = _row(pdf_path=guest)
    db.objects[guest] = b"%PDF-guest"
    r = _Renderer(monkeypatch)
    resp = await _get(db)
    current = pdf.stored_pdf_path(_UID, "r-1")
    assert resp.body == b"%PDF-new-1" and r.calls == 1
    assert db.rows["r-1"]["pdf_path"] == current
    assert db.objects == {current: b"%PDF-new-1"}, "the guest object is removed"
    # Account deletion now finds every object the account ever had.
    assert _purge_research_pdfs(db, _UID) is None and db.objects == {}


@pytest.mark.asyncio
async def test_a_guest_era_key_that_cannot_be_removed_is_logged_with_its_full_key(
        db, monkeypatch, caplog):
    guest = "reports/guest-bucket-123/r-1.pdf"
    db.rows["r-1"] = _row(pdf_path=guest)
    db.objects[guest] = b"%PDF-guest"
    db.fail["remove"] = RuntimeError("storage 503")
    _Renderer(monkeypatch)
    with caplog.at_level(logging.WARNING):
        resp = await _get(db)
    assert resp.body == b"%PDF-new-1"
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any(guest in m and "remove it by hand" in m and _UID in m for m in errors), errors


@pytest.mark.parametrize("path, ok", [
    ("reports/guest-bucket-123/r-1.pdf", True),
    (f"reports/{_UID}/r-1.r2.pdf", True),
    ("reports/guest-bucket-123/r-10.pdf", False),
    ("reports/guest-bucket-123/../r-1.pdf", False),
    ("reports//r-1.pdf", False),
    ("reports/a/b/r-1.pdf", False),
    ("other/x/r-1.pdf", False),
    ("reports/x/r-1.txt", False),
    (None, False), (3, False),
])
def test_this_reports_object_under_any_owner_prefix(path, ok):
    assert pdf.is_report_pdf_object(path, "r-1") is ok
    assert pdf.is_report_pdf_object(path, "") is False
    assert pdf.is_report_pdf_object(path, None) is False


@pytest.mark.asyncio
async def test_a_failed_cleanup_is_logged_and_never_fails_the_open(db, monkeypatch, caplog):
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    db.fail["remove"] = RuntimeError("storage 503")
    _Renderer(monkeypatch)
    with caplog.at_level(logging.WARNING):
        resp = await _get(db)
    assert resp.body == b"%PDF-new-1" and db.rows["r-1"]["pdf_path"] == pdf.stored_pdf_path(_UID, "r-1")
    assert any("cleanup failed" in m and "previous_file_cleanup" in m for m in caplog.messages)


# ── 5. the row going away mid-render (#52) ────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["deleted", "claimed_by_another_user"])
async def test_an_upload_for_a_row_that_went_away_is_removed(db, monkeypatch, how):
    db.rows["r-1"] = _row(pdf_status=None, pdf_path=None)

    def _away(_path):
        if how == "deleted":
            db.rows.pop("r-1")
        else:
            db.rows["r-1"]["user_id"] = "someone-else"

    db.on_upload = _away
    _Renderer(monkeypatch)
    assert await research._generate_report_pdf("r-1", _UID) == "gone"
    assert db.objects == {}, "the object uploaded for a vanished row is removed"


@pytest.mark.asyncio
async def test_regenerate_answers_not_found_when_the_row_went_away(db, monkeypatch):
    db.rows["r-1"] = _row(pdf_status="failed", pdf_path=None)
    db.on_upload = lambda _p: db.rows.pop("r-1")
    _Renderer(monkeypatch)
    resp = await _regenerate(db)
    assert resp.status_code == 404 and _body(resp)["error_code"] == "REPORT_NOT_FOUND"
    assert db.objects == {}


@pytest.mark.asyncio
async def test_a_deleted_report_is_never_rendered(db, monkeypatch):
    db.rows["r-1"] = _row(status="deleted", pdf_status=None, pdf_path=None)
    r = _Renderer(monkeypatch)
    assert await research._generate_report_pdf("r-1", _UID) == "gone"
    assert r.calls == 0 and not db.ops("update") and db.objects == {}


# ── 6. failures in the PDF's own words, typed (#50 #53) ───────────────────────

@pytest.mark.asyncio
async def test_a_failed_download_speaks_the_pdfs_own_words(db, monkeypatch):
    db.rows["r-1"] = _row(pdf_path=pdf.stored_pdf_path(_UID, "r-1"))   # current, but no object
    r = _Renderer(monkeypatch)
    resp = await _get(db)
    body = _body(resp)
    assert resp.status_code == 502 and body["error_code"] == "DATA_INCOMPLETE"
    assert body["user_message"] == _COPY
    assert body["details"] == {"report_id": "r-1", "step": "pdf_download"}
    assert r.calls == 0
    # The app's one regenerate re-stores it; the next open is served.
    assert await _regenerate(db) == {"report_id": "r-1", "pdf_status": "ready"}
    assert (await _get(db)).body == b"%PDF-new-1"


@pytest.mark.asyncio
async def test_a_failed_regenerate_speaks_the_pdfs_own_words(db, monkeypatch):
    db.rows["r-1"] = _row(pdf_status="failed", pdf_path=None)
    _Renderer(monkeypatch, fail_times=1)
    resp = await _regenerate(db)
    body = _body(resp)
    assert resp.status_code == 502 and body["error_code"] == "DATA_INCOMPLETE"
    assert body["user_message"] == _COPY
    assert body["details"] == {"report_id": "r-1", "step": "pdf_render"}
    assert db.rows["r-1"]["pdf_status"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [None, {}, [], "x", 5])
async def test_a_report_with_no_usable_body_is_failed_never_rendered(db, monkeypatch, data):
    db.rows["r-1"] = _row(pdf_status=None, pdf_path=None, ticker_report_data=data)
    r = _Renderer(monkeypatch)
    assert await research._generate_report_pdf("r-1", _UID) == "failed"
    assert r.calls == 0 and db.rows["r-1"]["pdf_status"] == "failed" and db.objects == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("route, step", [(_get, "pdf_get"), (_regenerate, "pdf_regenerate")])
@pytest.mark.parametrize("user", [_PRO, _FREE])
async def test_a_supabase_error_on_a_pdf_route_is_typed(db, monkeypatch, route, step, user):
    db.rows["r-1"] = _row()
    db.fail["select"] = RuntimeError("PostgREST: connection reset")
    r = _Renderer(monkeypatch)
    resp = await route(db, user)
    body = _body(resp)
    assert resp.status_code == 409 and body["error_code"] == "SYSTEM_BUSY"
    assert body["user_message"] == _COPY
    assert body["details"] == {"report_id": "r-1", "step": step}
    # Never DATA_INCOMPLETE (the app would regenerate on it) and nothing rendered.
    assert r.calls == 0


@pytest.mark.asyncio
async def test_a_failed_row_read_inside_the_render_writes_nothing(db, monkeypatch):
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    db.fail["select"] = RuntimeError("read timeout")
    r = _Renderer(monkeypatch)
    assert await research._generate_report_pdf("r-1", _UID) == "failed"
    assert r.calls == 0 and not db.ops("update")
    assert db.rows["r-1"]["pdf_status"] == "ready", "a row holding a good file is never marked failed"


@pytest.mark.asyncio
async def test_the_typed_route_wrapper_passes_http_exceptions_and_cancellation():
    @research._typed_pdf_errors("x")
    async def _limited(report_id: str, user=None):
        raise HTTPException(status_code=429, detail={"error_code": "SYSTEM_BUSY"})

    @research._typed_pdf_errors("x")
    async def _cancelled(report_id: str, user=None):
        raise asyncio.CancelledError()

    with pytest.raises(HTTPException):
        await _limited("r-1", user=_PRO)
    with pytest.raises(asyncio.CancelledError):
        await _cancelled("r-1", user=_PRO)


# ── 7. cancellation leaves 'pending', and the app recovers (#51) ──────────────

@pytest.mark.asyncio
async def test_a_cancelled_eager_render_is_recovered_by_the_apps_regenerate(db, monkeypatch, caplog):
    db.rows["r-1"] = _row(pdf_status=None, pdf_path=None)
    gate = threading.Event()
    r = _Renderer(monkeypatch, gate=gate)
    try:
        eager = asyncio.create_task(research._generate_report_pdf("r-1", _UID))
        await _until(lambda: r.calls == 1)
        with caplog.at_level(logging.WARNING):
            research._PDF_RENDERS[_KEY].cancel()      # shutdown cancels the render itself
            # The eager caller was not cancelled: a failed render, never a CancelledError.
            assert await eager == "failed"
    finally:
        gate.set()                                     # free the pool thread
    assert any("cancelled at step=render_upload" in m and "r-1" in m for m in caplog.messages)
    assert db.rows["r-1"]["pdf_status"] == "pending" and db.rows["r-1"]["pdf_path"] is None
    # GET: not ready (the app's cue to regenerate once).
    not_ready = await _get(db)
    assert _body(not_ready)["error_code"] == "REPORT_NOT_READY"
    assert await _regenerate(db) == {"report_id": "r-1", "pdf_status": "ready"}
    done = await _get(db)
    assert done.status_code == 200 and done.body.startswith(b"%PDF-new-")


def test_no_pdf_failure_is_swallowed_silently():
    """#51: every `except` on the PDF paths logs or re-raises — no `except …: pass`."""
    tree = ast.parse(_RESEARCH_SRC.read_text(encoding="utf-8"))
    names = {"get_research_report_pdf", "_rerender_stale_pdf", "_locked_report_pdf",
             "regenerate_research_report_pdf", "_typed_pdf_errors", "_pdf_single_flight",
             "_pdf_render_settled", "_mark_pdf_failed", "_store_report_pdf", "_generate_report_pdf",
             "_newer_stored_pdf_path"}
    fns = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
           and n.name in names]
    assert {f.name for f in fns} == names
    for fn in fns:
        for handler in (n for n in ast.walk(fn) if isinstance(n, ast.ExceptHandler)):
            calls = {getattr(c.func, "attr", getattr(c.func, "id", None))
                     for c in ast.walk(handler) if isinstance(c, ast.Call)}
            raises = any(isinstance(n, ast.Raise) for n in ast.walk(handler))
            assert raises or calls & {"warning", "error", "exception"} or "make_error_response" in calls, (
                fn.name, handler.lineno)


# ── 8. rate limits answer the error contract ──────────────────────────────────

@pytest.mark.asyncio
async def test_the_regenerate_limit_answers_a_typed_429():
    rate_limiter.clear()
    try:
        for _ in range(research._PDF_REGENERATE_MAX_PER_WINDOW):
            await research._PDF_REGENERATE_RATE_LIMIT(user_id=_UID)
        with pytest.raises(HTTPException) as e:
            await research._PDF_REGENERATE_RATE_LIMIT(user_id=_UID)
        assert e.value.status_code == 429 and e.value.headers["Retry-After"] == "60"
        assert e.value.detail["error_code"] == "SYSTEM_BUSY"
        assert e.value.detail["user_message"] == research._PDF_RATE_USER_MESSAGE
        # Per user: another account is not throttled.
        await research._PDF_REGENERATE_RATE_LIMIT(user_id="u-2")
    finally:
        rate_limiter.clear()


@pytest.mark.asyncio
async def test_the_locked_render_limit_counts_only_locked_plans():
    rate_limiter.clear()
    try:
        for _ in range(3 * research._PDF_LOCKED_RENDER_MAX_PER_WINDOW):
            await research._PDF_LOCKED_RENDER_RATE_LIMIT(user=_PRO)     # never counted
        for _ in range(research._PDF_LOCKED_RENDER_MAX_PER_WINDOW):
            await research._PDF_LOCKED_RENDER_RATE_LIMIT(user=_FREE)
        with pytest.raises(HTTPException) as e:
            await research._PDF_LOCKED_RENDER_RATE_LIMIT(user=_FREE)
        assert e.value.status_code == 429 and e.value.detail["error_code"] == "SYSTEM_BUSY"
    finally:
        rate_limiter.clear()


@pytest.fixture
def wire(db, monkeypatch):
    from app.main import app

    monkeypatch.setattr(settings, "MIN_SUPPORTED_APP_VERSION", "")
    state: Dict[str, Any] = {"user": _PRO}
    app.dependency_overrides[get_current_user] = lambda: state["user"]
    app.dependency_overrides[get_current_user_or_guest] = lambda: state["user"]
    app.dependency_overrides[get_current_user_id] = lambda: state["user"]["id"]
    # The function the routes' `Depends` holds: research's own binding (the `db` fixture has
    # already replaced `app.database.get_supabase` for the eager render).
    app.dependency_overrides[research.get_supabase] = lambda: db
    try:
        yield TestClient(app), state
    finally:
        for dep in (get_current_user, get_current_user_or_guest, get_current_user_id,
                    research.get_supabase):
            app.dependency_overrides.pop(dep, None)


def test_over_the_wire_the_routes_resolve_and_throttle_with_the_contract(wire, db, monkeypatch):
    client, state = wire
    db.rows["r-1"] = _row(pdf_path=pdf.stored_pdf_path(_UID, "r-1"))
    db.objects[pdf.stored_pdf_path(_UID, "r-1")] = b"%PDF-stored"
    _Renderer(monkeypatch)
    # A paid plan: its stored file, through the typed wrapper, never counted by the locked limit.
    for _ in range(research._PDF_LOCKED_RENDER_MAX_PER_WINDOW + 3):
        r = client.get("/api/v1/research/reports/r-1/pdf")
        assert r.status_code == 200 and r.content == b"%PDF-stored"
    # Regenerate: six, then a typed 429.
    for _ in range(research._PDF_REGENERATE_MAX_PER_WINDOW):
        assert client.post("/api/v1/research/reports/r-1/pdf/regenerate").status_code == 200
    r = client.post("/api/v1/research/reports/r-1/pdf/regenerate")
    assert r.status_code == 429 and r.headers["Retry-After"] == "60"
    assert r.json()["error_code"] == "SYSTEM_BUSY" and r.json()["user_message"]
    # A locked plan: twelve on-request renders, then a typed 429.
    state["user"] = _FREE
    for _ in range(research._PDF_LOCKED_RENDER_MAX_PER_WINDOW):
        assert client.get("/api/v1/research/reports/r-1/pdf").status_code == 200
    r = client.get("/api/v1/research/reports/r-1/pdf")
    assert r.status_code == 429 and r.json()["error_code"] == "SYSTEM_BUSY"


def test_over_the_wire_a_database_error_is_typed_not_a_bare_500(wire, db):
    client, _state = wire
    db.fail["select"] = RuntimeError("PostgREST: connection reset")
    r = client.get("/api/v1/research/reports/r-1/pdf")
    assert r.status_code == 409 and r.json()["error_code"] == "SYSTEM_BUSY"
    assert r.json()["user_message"] == _COPY and "detail" not in r.json()


# ── 9. off the event loop (#49) ───────────────────────────────────────────────

_STORAGE_VERBS = {"upload", "download", "remove", "move", "copy", "list", "create_signed_url"}
_PDF_FUNCTIONS = {
    _RESEARCH_SRC: {"get_research_report_pdf", "_rerender_stale_pdf", "_locked_report_pdf",
                    "regenerate_research_report_pdf", "_mark_pdf_failed", "_store_report_pdf",
                    "_generate_report_pdf", "_newer_stored_pdf_path"},
    _PDF_SRC: {"generate_and_store_pdf", "remove_stored_pdf", "render_report_pdf", "_render_in_pool"},
}


class _BlockingCalls(ast.NodeVisitor):
    """`.execute()` or a Storage verb CALLED where the innermost scope is an `async def` (the
    same call inside a plain `def` / `lambda` is the payload handed to a thread)."""

    def __init__(self):
        self.stack: List[bool] = []
        self.hits: List[int] = []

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
        if (self.stack and self.stack[-1] and isinstance(n.func, ast.Attribute)
                and n.func.attr in _STORAGE_VERBS | {"execute"}):
            self.hits.append(n.lineno)
        self.generic_visit(n)


def _blocking_calls(source: str, names: set) -> Dict[str, List[int]]:
    tree = ast.parse(source)
    found = {}
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name in names:
            v = _BlockingCalls()
            v.visit(fn)
            found[fn.name] = v.hits
    return found


@pytest.mark.parametrize("path", list(_PDF_FUNCTIONS))
def test_every_supabase_call_on_the_pdf_paths_is_off_the_loop(path):
    found = _blocking_calls(path.read_text(encoding="utf-8"), _PDF_FUNCTIONS[path])
    assert set(found) == _PDF_FUNCTIONS[path], "a pinned function was renamed"
    assert {k: v for k, v in found.items() if v} == {}


def test_the_off_loop_guard_catches_a_sync_call():
    source = _RESEARCH_SRC.read_text(encoding="utf-8")
    anchor = '    step = "read_row"\n'
    assert source.count(anchor) == 1
    mutant = source.replace(anchor, anchor + '    supabase.table("research_reports").select("id").execute()\n')
    assert _blocking_calls(mutant, {"_store_report_pdf"})["_store_report_pdf"]
    pdf_source = _PDF_SRC.read_text(encoding="utf-8")
    anchor = "        await asyncio.to_thread(supabase.storage.from_(_BUCKET).remove, [path])\n"
    assert pdf_source.count(anchor) == 1
    mutant = pdf_source.replace(anchor, "        supabase.storage.from_(_BUCKET).remove([path])\n")
    assert _blocking_calls(mutant, {"remove_stored_pdf"})["remove_stored_pdf"]


def test_every_stored_render_goes_through_the_single_flight():
    """`_store_report_pdf` (the stored render) is only ever STARTED by the single-flight:
    referenced inside a lambda handed to `_pdf_single_flight` or `_pdf_flight_leader` (the stale
    re-render holds its leader), never awaited in a caller's frame."""
    tree = ast.parse(_RESEARCH_SRC.read_text(encoding="utf-8"))
    flights = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
               and getattr(n.func, "id", None) in ("_pdf_single_flight", "_pdf_flight_leader")]
    starters = [c for c in flights if len(c.args) > 1 and isinstance(c.args[1], ast.Lambda)
                and getattr(c.args[1].body.func, "id", None) == "_store_report_pdf"]
    assert len(starters) == 2         # `_generate_report_pdf` and `_rerender_stale_pdf`
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "id", None) == "_store_report_pdf"]
    assert len(calls) == len(starters), "a direct call of the stored render"
    fns = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)}
    for name in ("_generate_report_pdf", "_rerender_stale_pdf", "_locked_report_pdf"):
        assert any(isinstance(n, ast.Call) and getattr(n.func, "id", None) == "_pdf_single_flight"
                   for n in ast.walk(fns[name])), name
    # The regenerate route renders only through `_generate_report_pdf`.
    called = {getattr(c.func, "id", None) for c in ast.walk(fns["regenerate_research_report_pdf"])
              if isinstance(c, ast.Call)}
    assert "_generate_report_pdf" in called and "_store_report_pdf" not in called


# ── 10. the same display patches on the app's two reads and the PDF (#73) ────

def _patchable_report() -> dict:
    return {
        "symbol": "TSM",
        "revenue_engine": {
            "total_revenue": 300.0, "revenue_unit": "millions", "period": "FY2025",
            "segments": [
                {"name": "Wafer [member]", "current_revenue": 200.0, "previous_revenue": 150.0},
                {"name": "Other Products", "current_revenue": 100.0, "previous_revenue": 90.0},
            ],
        },
        "critical_factors": [
            {"title": "Export rules", "description": "d", "severity": "High", "watch": "w"},
            {"title": "Capex", "description": "d", "severity": "critical", "watch": "w"},
        ],
    }


@pytest.mark.asyncio
async def test_the_app_and_the_pdf_print_the_same_names_and_severities(monkeypatch):
    stored = _patchable_report()
    snapshot = copy.deepcopy(stored)

    async def _ws_live(payload, ticker):
        return payload

    monkeypatch.setattr(research, "patch_wall_street_consensus_live", _ws_live)
    monkeypatch.setattr(research, "_validation_probe", lambda *a, **k: None)
    store = _DB(rows=[_row(ticker_report_data=stored)])
    app_read = await research.get_research_ticker_report("r-1", user=_PRO, supabase=store)
    door_read = tr._for_caller(stored, _PRO)
    ctx = pdf.build_context(stored, None)

    def _names(report):
        return [s["name"] for s in report["revenue_engine"]["segments"]]

    def _sevs(report):
        return [f["severity"] for f in report["critical_factors"]]

    assert _names(app_read) == _names(door_read) == ["Wafer", "Other Products"]
    assert [s["name"] for s in ctx["revenue_engine"]["segments"]] == ["Wafer", "Other Products"]
    assert _sevs(app_read) == _sevs(door_read) == [f["severity"] for f in ctx["factors"]] == ["high", "low"]
    html = pdf.render_html(ctx)
    assert "Wafer [member]" not in html and "Wafer" in html
    assert stored == snapshot, "the stored report is never patched in place"


def _gate_arg_is_patched(source: str) -> bool:
    tree = ast.parse(source)
    route = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)
                 and n.name == "get_research_ticker_report")
    gate = next(r.value for r in ast.walk(route) if isinstance(r, ast.Return)
                and getattr(getattr(r.value, "func", None), "id", None) == "gate_report_congress")
    target = gate.args[0].id
    assigns = sorted((n for n in ast.walk(route) if isinstance(n, ast.Assign)
                      and any(getattr(t, "id", None) == target for t in n.targets)
                      and n.lineno < gate.lineno), key=lambda n: n.lineno)
    return bool(assigns) and getattr(assigns[-1].value.func, "id", None) == "apply_display_patches"


def _for_caller_is_patched(source: str) -> bool:
    tree = ast.parse(source)
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_for_caller")
    body = [s for s in fn.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    first = body[0]
    return (isinstance(first, ast.Assign) and getattr(first.targets[0], "id", None) == "answer"
            and getattr(first.value.func, "id", None) == "apply_display_patches"
            and getattr(first.value.args[0], "id", None) == "answer")


def _build_context_is_patched(source: str) -> bool:
    tree = ast.parse(source)
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "build_context")
    body = [s for s in fn.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    first = body[0]
    return (isinstance(first, ast.Assign) and getattr(first.targets[0], "id", None) == "data"
            and getattr(first.value.func, "id", None) == "apply_display_patches"
            and getattr(first.value.args[0].func, "id", None) == "strip_caydex_if_disabled")


_PATCH_SITES = [
    (_RESEARCH_SRC, _gate_arg_is_patched,
     "    payload = apply_display_patches(patch_legacy_price_action(ticker_report))\n",
     "    payload = patch_legacy_price_action(ticker_report)\n"),
    (_TICKER_REPORT_SRC, _for_caller_is_patched, "    answer = apply_display_patches(answer)\n", ""),
    (_PDF_SRC, _build_context_is_patched,
     "    data = apply_display_patches(strip_caydex_if_disabled(data or {}))\n",
     "    data = strip_caydex_if_disabled(data or {})\n"),
]


@pytest.mark.parametrize("path, check, anchor, mutant", _PATCH_SITES)
def test_all_three_reads_apply_the_display_patches(path, check, anchor, mutant):
    source = path.read_text(encoding="utf-8")
    assert check(source), path.name
    # Mutation-checked: the same file without the wrap fails the pin.
    assert source.count(anchor) == 1, path.name
    assert not check(source.replace(anchor, mutant)), path.name


# ── 12. second review (2026-12-22) ───────────────────────────────────────────

_USERS_SRC = _APP / "api" / "v1" / "endpoints" / "users.py"


def _delete_account_stubs(monkeypatch, db_, on_rows):
    """`delete_account` driven for real over the in-memory store: the steps that do not touch
    research PDFs are stubbed; `on_rows` runs as the table purge (in its thread)."""
    from types import SimpleNamespace

    from app.api.v1.endpoints import users as users_ep
    from app.services import apple_sign_in_service

    deleted: List[str] = []
    db_.auth = SimpleNamespace(admin=SimpleNamespace(delete_user=deleted.append))
    purges: List[List[str]] = []
    real_purge = users_ep._purge_research_pdfs

    def _purge(sb, uid):
        with db_.lock:
            purges.append(sorted(db_.objects))
        return real_purge(sb, uid)

    async def _no_grant(_sb, _uid):
        return apple_sign_in_service.NO_GRANT

    monkeypatch.setattr(users_ep, "_purge_research_pdfs", _purge)
    monkeypatch.setattr(users_ep, "_purge_avatars", lambda sb, uid: None)
    monkeypatch.setattr(users_ep, "_purge_unlinked_rows", on_rows)
    monkeypatch.setattr(users_ep, "_record_deleted_account", lambda sb, uid: None)
    monkeypatch.setattr(users_ep, "_deletion_reauth_refusal", lambda *a: None)
    monkeypatch.setattr(apple_sign_in_service, "revoke_for_account", _no_grant)
    return users_ep, deleted, purges


@pytest.mark.asyncio
async def test_a_render_racing_account_deletion_leaves_no_pdf(db, monkeypatch):
    """#52, other half: the render uploads AFTER the deletion's first purge listed the prefix
    and writes its row BEFORE the rows are deleted, so its own row-gone cleanup never runs. The
    second purge, after the rows, removes the file."""
    db.rows["r-1"] = _row(pdf_status=None, pdf_path=None)
    gate = threading.Event()
    r = _Renderer(monkeypatch, gate=gate)

    def _rows(_sb, uid):
        gate.set()                                     # step 1 has listed an empty prefix
        end = time.monotonic() + 5
        while (db.rows.get("r-1") or {}).get("pdf_status") != "ready":
            assert time.monotonic() < end, "the render never stored its row"
            time.sleep(0.005)
        with db.lock:
            db.rows = {k: v for k, v in db.rows.items() if v["user_id"] != uid}
        return {}

    users_ep, deleted, purges = _delete_account_stubs(monkeypatch, db, _rows)
    try:
        eager = asyncio.create_task(research._generate_report_pdf("r-1", _UID))
        await _until(lambda: r.calls == 1)             # in the pool, not yet uploaded
        resp = await users_ep.delete_account(user={"id": _UID}, supabase=db, claims={}, reauth=None)
    finally:
        gate.set()
    assert resp == {"deleted": True} and deleted == [_UID]
    assert await eager == "ready", "it stored its row before the rows were deleted"
    assert purges == [[], [pdf.stored_pdf_path(_UID, "r-1")]]
    assert db.objects == {}, "the file stored mid-deletion outlived the account"


@pytest.mark.asyncio
async def test_a_render_that_uploads_after_the_rows_are_gone_removes_its_own_file(db, monkeypatch):
    """The other side of the window: the upload lands after BOTH purges; its row write matches
    nothing, so the render removes its own object."""
    db.rows["r-1"] = _row(pdf_status=None, pdf_path=None)
    gate = threading.Event()
    r = _Renderer(monkeypatch, gate=gate)

    def _rows(_sb, uid):
        with db.lock:
            db.rows = {k: v for k, v in db.rows.items() if v["user_id"] != uid}
        return {}

    users_ep, _deleted, purges = _delete_account_stubs(monkeypatch, db, _rows)
    try:
        eager = asyncio.create_task(research._generate_report_pdf("r-1", _UID))
        await _until(lambda: r.calls == 1)
        assert await users_ep.delete_account(
            user={"id": _UID}, supabase=db, claims={}, reauth=None) == {"deleted": True}
    finally:
        gate.set()
    assert await eager == "gone" and purges == [[], []]
    assert db.objects == {} and [a for op, a, _t in db.ops("upload")]


def _delete_account_pdf_purge_lines(source: str) -> tuple:
    tree = ast.parse(source)
    fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "delete_account")

    def _threaded(name: str) -> List[int]:
        return [n.lineno for n in ast.walk(fn) if isinstance(n, ast.Call)
                and getattr(n.func, "attr", None) == "to_thread" and n.args
                and getattr(n.args[0], "id", None) == name]

    deletes = [n.lineno for n in ast.walk(fn) if isinstance(n, ast.Call)
               and getattr(n.func, "attr", None) == "delete_user"]
    return _threaded("_purge_research_pdfs"), _threaded("_purge_unlinked_rows"), deletes


def _purges_pdfs_after_rows(source: str) -> bool:
    pdfs, rows, deletes = _delete_account_pdf_purge_lines(source)
    return (len(pdfs) == 2 and len(rows) == 1 and len(deletes) == 1
            and pdfs[0] < rows[0] < pdfs[1] < deletes[0])


def test_account_deletion_purges_the_pdfs_again_after_the_rows():
    source = _USERS_SRC.read_text(encoding="utf-8")
    assert _purges_pdfs_after_rows(source)
    anchor = "    late_pdf_error = await asyncio.to_thread(_purge_research_pdfs, supabase, user_id)\n"
    assert source.count(anchor) == 1
    assert not _purges_pdfs_after_rows(source.replace(anchor, "    late_pdf_error = None\n"))


# 47 / R2B-C2: a failing stale re-render is not retried on every open.

@pytest.mark.asyncio
@pytest.mark.parametrize("fail", ["render", "upload"])
async def test_a_failing_stale_rerender_is_not_retried_on_every_open(db, monkeypatch, caplog, fail):
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    r = _Renderer(monkeypatch, fail_times=10_000 if fail == "render" else 0)
    if fail == "upload":
        db.fail["upload"] = RuntimeError("storage quota")
    with caplog.at_level(logging.INFO):
        outs = [await _get(db) for _ in range(20)]
    assert all(o.status_code == 200 and o.body == b"%PDF-old" for o in outs)
    assert r.calls == 1, "one doomed render, then the stored file at once"
    assert any("failed less than" in m and "r-1" in m for m in caplog.messages)
    # Another user's report is not held back by it.
    db.rows["r-2"] = _row(id="r-2", user_id="u-2", pdf_path="reports/u-2/r-2.pdf")
    db.objects["reports/u-2/r-2.pdf"] = b"%PDF-old-2"
    await research.get_research_report_pdf("r-2", user={"id": "u-2", "tier": "pro"}, supabase=db)
    assert r.calls == 2
    # After the window it is tried again (and works once the cause is gone).
    research._STALE_RERENDER_FAILED[("r-1", _UID)] -= research._STALE_RERENDER_BACKOFF_SECONDS + 1
    db.fail.pop("upload", None)
    r.fail_times = 0
    resp = await _get(db)
    assert r.calls == 3 and resp.body == b"%PDF-new-3"
    assert db.rows["r-1"]["pdf_path"] == pdf.stored_pdf_path(_UID, "r-1")


@pytest.mark.asyncio
async def test_the_backoff_never_holds_back_the_apps_regenerate(db, monkeypatch):
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    r = _Renderer(monkeypatch, fail_times=1)
    assert (await _get(db)).body == b"%PDF-old" and r.calls == 1
    assert await _regenerate(db) == {"report_id": "r-1", "pdf_status": "ready"}
    assert r.calls == 2 and (await _get(db)).body == b"%PDF-new-2"


def test_the_backoff_memo_is_bounded(monkeypatch):
    monkeypatch.setattr(research, "_STALE_RERENDER_FAILED_MAX", 5)
    research._STALE_RERENDER_FAILED.clear()
    try:
        for i in range(12):
            research._note_stale_rerender_failed((f"r-{i}", _UID))
        assert list(research._STALE_RERENDER_FAILED) == [(f"r-{i}", _UID) for i in range(7, 12)]
        assert research._stale_rerender_backing_off(("r-11", _UID))
        assert not research._stale_rerender_backing_off(("r-0", _UID))
        # An expired entry is dropped when read.
        research._STALE_RERENDER_FAILED[("r-11", _UID)] -= research._STALE_RERENDER_BACKOFF_SECONDS
        assert not research._stale_rerender_backing_off(("r-11", _UID))
        assert ("r-11", _UID) not in research._STALE_RERENDER_FAILED
    finally:
        research._STALE_RERENDER_FAILED.clear()


# 47 (wait): a slow re-render never holds the open past the app's timeout.

@pytest.mark.asyncio
async def test_a_slow_stale_rerender_serves_the_stored_file_and_finishes_behind(db, monkeypatch, caplog):
    monkeypatch.setattr(research, "_STALE_RERENDER_WAIT_SECONDS", 0.2)
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    gate = threading.Event()
    r = _Renderer(monkeypatch, gate=gate)
    try:
        started = time.monotonic()
        with caplog.at_level(logging.WARNING):
            resp = await _get(db)
        assert resp.status_code == 200 and resp.body == b"%PDF-old"
        assert time.monotonic() - started < 3
        assert any("still running after" in m and "r-1" in m for m in caplog.messages)
        assert not research._PDF_RENDERS[_KEY].done(), "the render goes on"
    finally:
        gate.set()
    await _until(lambda: _KEY not in research._PDF_RENDERS)
    assert db.rows["r-1"]["pdf_path"] == pdf.stored_pdf_path(_UID, "r-1")
    assert research._STALE_RERENDER_FAILED == {}, "a slow render is not a failed one"
    again = await _get(db)
    assert again.body == b"%PDF-new-1" and r.calls == 1


def test_the_stale_wait_stays_under_the_apps_timeout():
    """`APIEndpoint.getResearchReportPDF` times out at 60 s; a stale open must answer well
    before it, with room for the queue in front of the wait and the stored file's download."""
    swift = (_BACKEND.parent / "frontend" / "ios" / "ios" / "Core" / "Services"
             / "APIEndpoint.swift").read_text(encoding="utf-8")
    m = re.search(r"case \.getResearchReportPDF:\s*\n\s*return (\d+)", swift)
    assert m, "the PDF download timeout moved"
    assert 0 < research._STALE_RERENDER_WAIT_SECONDS <= int(m.group(1)) / 2


@pytest.mark.asyncio
async def test_a_render_that_raises_its_own_timeout_is_a_failure(db, monkeypatch, caplog):
    """A TimeoutError raised BY the render (its upload) is a failure (backoff, the stored file),
    never mistaken for the open's own wait running out."""
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    db.fail["upload"] = TimeoutError("upload timed out")
    _Renderer(monkeypatch)
    with caplog.at_level(logging.WARNING):
        resp = await _get(db)
    assert resp.body == b"%PDF-old"
    assert ("r-1", _UID) in research._STALE_RERENDER_FAILED
    assert not any("still running after" in m for m in caplog.messages)
    assert any("serving the stored file as it is" in m for m in caplog.messages)



# Review 2026-12-22 (merge pass): a stale re-render that outlives its open's wait goes on,
# stores the current file and REMOVES the stale one — possibly between the open's row read and
# its download of that stale file. The open follows the row to the new file instead of answering
# DATA_INCOMPLETE (which made the app regenerate: a second full render on a busy pool).

def _replaced_during_the_download(db_, current: bytes = b"%PDF-current") -> List[int]:
    """The GET's download of the stale file finds it already replaced: the row names the
    current file, which exists, and the stale object is gone. Returns the list the re-reads of
    the row are counted in."""
    real = db_._storage
    rereads: List[int] = []
    key = pdf.stored_pdf_path(_UID, "r-1")

    def _storage(op, arg, extra=None):
        if op == "download" and arg == _LEGACY and _LEGACY in db_.objects:
            with db_.lock:
                db_.rows["r-1"]["pdf_path"] = key
                db_.objects[key] = current
                db_.objects.pop(_LEGACY, None)
        return real(op, arg, extra)

    def _after_select(cols: str):
        if cols.replace(" ", "") == "status,pdf_status,pdf_path":
            rereads.append(1)

    db_._storage = _storage
    db_.after_select = _after_select
    return rereads


@pytest.mark.asyncio
async def test_a_stale_file_replaced_during_its_download_is_followed_to_the_new_file(
        db, monkeypatch, caplog):
    monkeypatch.setattr(research, "_STALE_RERENDER_WAIT_SECONDS", 0.05)
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    gate = threading.Event()
    r = _Renderer(monkeypatch, gate=gate)
    rereads = _replaced_during_the_download(db)
    try:
        with caplog.at_level(logging.WARNING):
            resp = await _get(db)
        assert resp.status_code == 200 and resp.body == b"%PDF-current"
        assert rereads == [1], "the row is read once more, never in a loop"
        assert any("row now names" in m and "r-1" in m and _UID in m for m in caplog.messages)
        assert not any("PDF download failed" in m for m in caplog.messages)
        assert research._STALE_RERENDER_FAILED == {}
    finally:
        gate.set()
    await _until(lambda: _KEY not in research._PDF_RENDERS)
    assert r.calls == 1, "never a second render"


@pytest.mark.asyncio
@pytest.mark.parametrize("row_now", ["unchanged", "deleted", "not_ready", "read_fails", "gone"])
async def test_a_stale_file_that_vanished_without_a_newer_one_answers_data_incomplete(
        db, monkeypatch, caplog, row_now):
    """The re-read serves only a READY file of this user's live row that is not the stale key;
    anything else answers the failed download as before (the app's one regenerate)."""
    db.rows["r-1"] = _row()            # stale key, no object behind it
    # A file at the key a moved row would name: served only if the re-read wrongly trusted it.
    db.objects[pdf.stored_pdf_path(_UID, "r-1")] = b"%PDF-must-not-be-served"
    _Renderer(monkeypatch, fail_times=1)     # the re-render fails: the stored file is served
    rereads: List[int] = []
    real = db._execute
    moved = pdf.stored_pdf_path(_UID, "r-1")

    def _execute(q):
        # The row as the re-read finds it, changed BEFORE that read (never after it).
        if q.op == "select" and q.cols.replace(" ", "") == "status,pdf_status,pdf_path":
            rereads.append(1)
            if row_now == "read_fails":
                raise RuntimeError("PostgREST 503")
            if row_now == "deleted":
                db.rows["r-1"].update(status="deleted", pdf_path=moved)
            elif row_now == "not_ready":
                db.rows["r-1"].update(pdf_status="pending", pdf_path=moved)
            elif row_now == "gone":
                db.rows.pop("r-1")
        return real(q)

    db._execute = _execute
    with caplog.at_level(logging.WARNING):
        resp = await _get(db)
    body = _body(resp)
    assert resp.status_code == 502 and body["error_code"] == "DATA_INCOMPLETE"
    assert body["details"] == {"report_id": "r-1", "step": "pdf_download"}
    assert rereads == [1]
    assert any("PDF download failed" in m and _LEGACY in m for m in caplog.messages)
    if row_now == "read_fails":
        assert any("re-reading the row" in m and "PostgREST 503" in m for m in caplog.messages)


@pytest.mark.asyncio
async def test_a_current_files_failed_download_never_reads_the_row_again(db, monkeypatch):
    db.rows["r-1"] = _row(pdf_path=pdf.stored_pdf_path(_UID, "r-1"))   # current, no object
    _Renderer(monkeypatch)
    rereads: List[int] = []
    db.after_select = lambda cols: rereads.append(1) if "pdf_status, pdf_path" in cols and cols.startswith("status") else None
    resp = await _get(db)
    assert resp.status_code == 502 and rereads == []


@pytest.mark.asyncio
async def test_the_rows_newer_file_that_fails_too_answers_data_incomplete(db, monkeypatch, caplog):
    monkeypatch.setattr(research, "_STALE_RERENDER_WAIT_SECONDS", 0.05)
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    gate = threading.Event()
    _Renderer(monkeypatch, gate=gate)
    _replaced_during_the_download(db, current=b"")       # the newer object is empty
    try:
        with caplog.at_level(logging.WARNING):
            resp = await _get(db)
        body = _body(resp)
        assert resp.status_code == 502 and body["details"]["step"] == "pdf_download"
        assert any("returned no PDF bytes" in m and f"r-1.r{pdf.PDF_RENDER_VERSION}.pdf" in m
                   for m in caplog.messages)
    finally:
        gate.set()
    await _until(lambda: _KEY not in research._PDF_RENDERS)


_STALE_WAIT = 30.0
_REAL_WAIT_FOR = asyncio.wait_for


def _the_stale_wait_runs_out_as_the_render_ends(monkeypatch, *, cancel_leader: bool = False):
    """`asyncio.wait_for`, for the stale wait only: let the render END (and leave the map),
    then answer as a `wait_for` whose timer fired in that same loop turn does — its waiter
    cancelled, whatever it received dropped, TimeoutError."""
    monkeypatch.setattr(research, "_STALE_RERENDER_WAIT_SECONDS", _STALE_WAIT)

    async def _wait_for(aw, timeout):
        if timeout != _STALE_WAIT:
            return await _REAL_WAIT_FOR(aw, timeout)
        waiter = asyncio.ensure_future(aw)
        if cancel_leader:
            await _until(lambda: _KEY in research._PDF_RENDERS)
            research._PDF_RENDERS[_KEY].cancel()
        await _until(lambda: _KEY not in research._PDF_RENDERS)
        waiter.cancel()
        try:
            await waiter
        except (asyncio.CancelledError, Exception) as e:   # dropped, as wait_for drops it
            logging.getLogger(__name__).info("simulated wait_for dropped %s", type(e).__name__)
        raise asyncio.TimeoutError()

    monkeypatch.setattr(asyncio, "wait_for", _wait_for)


@pytest.mark.asyncio
async def test_a_stale_rerender_ending_as_the_wait_runs_out_is_served_not_failed(
        db, monkeypatch, caplog):
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    r = _Renderer(monkeypatch)
    _the_stale_wait_runs_out_as_the_render_ends(monkeypatch)
    with caplog.at_level(logging.INFO):
        resp = await _get(db)
    assert resp.status_code == 200 and resp.body == b"%PDF-new-1"
    assert r.calls == 1
    assert research._STALE_RERENDER_FAILED == {}, "a finished render is never a failed one"
    assert any("ended as its open's" in m and "r-1" in m for m in caplog.messages)
    assert not any("PDF download failed" in m for m in caplog.messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["fails", "cancelled"])
async def test_a_stale_rerender_that_ended_badly_as_the_wait_ran_out_serves_the_stored_file(
        db, monkeypatch, caplog, how):
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    if how == "fails":
        _Renderer(monkeypatch, fail_times=1)
        _the_stale_wait_runs_out_as_the_render_ends(monkeypatch)
    else:
        _Renderer(monkeypatch, gate=threading.Event())   # never opens: cancelled while rendering
        _the_stale_wait_runs_out_as_the_render_ends(monkeypatch, cancel_leader=True)
    with caplog.at_level(logging.WARNING):
        resp = await _get(db)
    assert resp.status_code == 200 and resp.body == b"%PDF-old"
    # A failed render backs off; a cancelled one (shutdown) is not the report's failure.
    assert (("r-1", _UID) in research._STALE_RERENDER_FAILED) is (how == "fails")
    assert any("serving the stored file as it is" in m for m in caplog.messages)


# 67: an open that read the stale row just before the leader wrote it renders nothing again.

@pytest.mark.asyncio
async def test_an_open_reaching_the_flight_after_the_leader_finished_renders_nothing(db, monkeypatch):
    current = pdf.stored_pdf_path(_UID, "r-1")
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    r = _Renderer(monkeypatch)

    def _leader_finished(cols: str):
        # The GET has just read the stale row; an earlier render now stores the current file.
        if cols.startswith("id, status, pdf_path"):
            db.after_select = None
            db.rows["r-1"]["pdf_path"] = current
            db.objects[current] = b"%PDF-current"
            db.objects.pop(_LEGACY, None)

    db.after_select = _leader_finished
    resp = await _get(db)
    assert resp.status_code == 200 and resp.body == b"%PDF-current"
    assert r.calls == 0 and not db.ops("upload") and not db.ops("update")


@pytest.mark.asyncio
async def test_a_current_file_that_cannot_be_downloaded_is_rendered_again(db, monkeypatch):
    current = pdf.stored_pdf_path(_UID, "r-1")
    db.rows["r-1"] = _row(pdf_path=current)                    # no object behind it
    r = _Renderer(monkeypatch)
    out = await research._rerender_stale_pdf("r-1", _UID, _LEGACY, db)
    assert out == b"%PDF-new-1" and r.calls == 1 and db.objects == {current: b"%PDF-new-1"}


# 67: a cancelled LEADER reaches callers that were not cancelled as a failure.

@pytest.mark.asyncio
async def test_a_cancelled_render_reaches_waiting_callers_as_a_failure_not_a_cancellation(db, monkeypatch):
    db.rows["r-1"] = _row()
    db.objects[_LEGACY] = b"%PDF-old"
    db.rows["r-2"] = _row(id="r-2", pdf_status=None, pdf_path=None)
    gate = threading.Event()
    r = _Renderer(monkeypatch, gate=gate)
    locked_key = ("r-2", f"locked:{research.normalize_tier('free')}")
    try:
        paid = asyncio.create_task(_get(db))                       # stale re-render: leader
        await _until(lambda: r.calls == 1)
        eager = asyncio.create_task(research._generate_report_pdf("r-1", _UID))   # joins it
        free = asyncio.create_task(
            research.get_research_report_pdf("r-2", user=_FREE, supabase=db))
        await _until(lambda: r.calls == 2)
        await asyncio.sleep(0.05)
        research._PDF_RENDERS[_KEY].cancel()                       # shutdown
        research._PDF_RENDERS[locked_key].cancel()
        paid_resp, eager_out, free_resp = await asyncio.gather(paid, eager, free)
    finally:
        gate.set()
    assert paid_resp.status_code == 200 and paid_resp.body == b"%PDF-old"
    assert eager_out == "failed"
    assert _body(free_resp)["error_code"] == "DATA_INCOMPLETE"
    assert _body(free_resp)["user_message"] == _COPY
    assert research._STALE_RERENDER_FAILED == {}, "a cancelled render is not a failing one"
    assert db.rows["r-1"]["pdf_path"] == _LEGACY


# R2B-C4: one spelling of a report id.

_RID = "6f1c2b3a-4d5e-4f60-8a7b-9c0d1e2f3a4b"


@pytest.mark.parametrize("raw", [_RID, _RID.upper(), "{" + _RID + "}", "urn:uuid:" + _RID,
                                 _RID.replace("-", "")])
def test_a_report_id_is_canonical(raw):
    assert research._canonical_report_id(raw) == _RID


@pytest.mark.parametrize("raw", ["r-1", "", "not-a-uuid", _RID + "0", None, 5])
def test_an_id_that_is_not_a_uuid_is_passed_through(raw):
    assert research._canonical_report_id(raw) == raw


@pytest.mark.asyncio
async def test_any_casing_of_the_id_renders_once_at_the_canonical_key(db, monkeypatch):
    legacy = f"reports/{_UID}/{_RID}.pdf"
    db.rows[_RID] = _row(id=_RID, pdf_path=legacy)
    db.objects[legacy] = b"%PDF-old"
    r = _Renderer(monkeypatch)
    for rid in (_RID.upper(), _RID, _RID.upper(), _RID):
        resp = await research.get_research_report_pdf(rid, user=_PRO, supabase=db)
        assert resp.status_code == 200 and resp.body == b"%PDF-new-1"
    current = pdf.stored_pdf_path(_UID, _RID)
    assert r.calls == 1 and db.rows[_RID]["pdf_path"] == current
    assert db.objects == {current: b"%PDF-new-1"}, "the old file is removed"
    assert await research.regenerate_research_report_pdf(
        _RID.upper(), user=_PRO, supabase=db) == {"report_id": _RID, "pdf_status": "ready"}
    assert db.rows[_RID]["pdf_path"] == current


@pytest.mark.asyncio
@pytest.mark.parametrize("route", [_get, _regenerate])
@pytest.mark.parametrize("user", [_PRO, _FREE])
async def test_a_non_uuid_id_answers_not_found_never_retry(db, monkeypatch, route, user):
    from postgrest.exceptions import APIError

    db.fail["select"] = APIError({"code": "22P02", "message": 'invalid input syntax for type uuid: "r-1"',
                                  "details": None, "hint": None})
    r = _Renderer(monkeypatch)
    resp = await route(db, user)
    body = _body(resp)
    assert resp.status_code == 404 and body["error_code"] == "REPORT_NOT_FOUND"
    assert r.calls == 0


# R2B-C5: a locked plan's copy and the stored (FULL) file never share a render.

@pytest.mark.asyncio
async def test_a_locked_open_never_joins_the_stored_render(db, monkeypatch):
    member = "SECRET MEMBER NAME"
    report = {"symbol": "AAPL", "hidden_market_signals": {
        "congress": {"trades": [{"member": member, "type": "purchase"}], "num_buyers": 1},
        "short_interest": None, "insight": "x"}}
    db.rows["r-1"] = _row(ticker_report_data=report)
    db.objects[_LEGACY] = b"%PDF-old"
    gate = threading.Event()
    r = _Renderer(monkeypatch, gate=gate)
    try:
        paid = asyncio.create_task(_get(db))                        # the stored (FULL) render
        await _until(lambda: r.calls == 1)
        free = asyncio.create_task(_get(db, _FREE))                 # a plan without Congress
        await _until(lambda: r.calls == 2)
    finally:
        gate.set()
    paid_resp, free_resp = await asyncio.gather(paid, free)
    assert r.calls == 2, "the locked open joined the stored render"
    n_paid = int(paid_resp.body.rsplit(b"-", 1)[1])
    n_free = int(free_resp.body.rsplit(b"-", 1)[1])
    assert n_paid != n_free
    assert member in json.dumps(r.data[n_paid])
    assert member not in json.dumps(r.data[n_free])
    assert r.data[n_free]["hidden_market_signals"]["congress_locked"] is True


# R2B-C6: the guest claim's docstring says only a plan with Congress re-renders on open.

def test_the_claim_docstring_names_the_plan_that_re_renders():
    from app.api.v1.endpoints import users as users_ep

    doc = " ".join((users_ep._relocate_claimed_report_pdfs.__doc__ or "").split())
    assert "open on a plan WITH Congress re-renders it" in doc
    assert "a locked plan's open renders on request and leaves it" in doc


# ── 11. the render fingerprint: a change to what a PDF prints needs a version bump ──
#
# Hashed (`_FINGERPRINT_FILES`), each as `ast.dump` with docstrings removed (comments are not in
# the AST; imports ARE kept — swapping where a name comes from changes the output):
#   * pdf_report_service.py WITHOUT the storage names in `_STORE_NAMES` — the render path
#     (`_render_report_pdf_sync`, `_render_in_pool`, `render_report_pdf`) is hashed, and
#     `generate_and_store_pdf` is pinned separately to hand its arguments to the render unchanged;
#   * pdf_charts.py, pdf_signals_format.py, report_display_patches.py;
#   * the modules build_context imports at the top: app/utils/{currency, display_score,
#     grounding_links, macro_threat, peer_wording, period_labels, segment_names}.py and
#     services/dcf_report_gate.py; from services/report_congress_gate.py only the two names the
#     PDF reads (`is_congress_locked`, `CONGRESS_LOCKED_LINE`) — the gate itself shapes only the
#     on-request locked copy, which is never stored;
#   * templates/pdf/report.html with its `{# … #}`, `<!-- … -->` and `/* … */` comments removed.
# NOT hashed: function-level lazy imports in build_context (persona_config, moat_scoring_service,
# revenue_breakdown_service, price_volatility, ticker_report_cache, industry_global_market) —
# large shared modules whose unrelated edits would force needless re-renders. A change there
# that alters what a PDF prints needs a bump by hand.
#
# When this fails: bump `PDF_RENDER_VERSION` and add the printed fingerprint for the NEW
# version below — stored files re-render on their next open. Before any file at the current
# version has been DEPLOYED, re-pinning the CURRENT version's entry is enough (versions 2, 3 and
# 4 have all shipped).

_PINNED_PYTHON = (3, 11)
_PINNED_FINGERPRINTS = {
    # Re-pinned 2026-12-22 (version 2 not yet deployed): `render_pdf_bytes` imports WeasyPrint
    # through `load_weasyprint` (tests/test_weasyprint_loader_2026_12_22.py); the printed output
    # is unchanged.
    2: "ff4ebc138fc22ae7137704773ebd584fa564f49517eb0b52a01e0555953f60c4",
    # Bumped 2026-12-22, after version 2 shipped (91e9d7c2): amounts in two reporting currencies
    # print with no symbol, with the app's note under the Capital Allocation strip and the growth
    # chart's two-currency caption (tests/test_pdf_currency_mixed_2026_12_22.py).
    3: "edc44d0d6a21498cba3e176c20213afe7fb10ea2c5c2cab6eabfb99321c2b97e",
    # 4 (2026-12-22, after version 3 went live): `segment_names` shows a cut name that reads
    # "other" as "Other" (MERGE-1), so a stored report's lone "OTHER [member]" prints "Other",
    # as the app shows it. Version-3 files re-render on their next open.
    4: "6bd5141bb4c370c9a50808457472860fb0f5e3c995746f1480672080c17a3875",
    # 5 (2026-12-28, after version 4 went live): `report_display_patches` halves the "Normal
    # Range" of a report stored with a two-sigma one, and the table of people is headed "Top
    # Individual Holders", as in the app.
    5: "8afaff778f10a0c61a013e4276ce8e83ffdeaee24412e6e90c4b1d9cdabb3c2a",
}

_STORE_NAMES = frozenset({
    "PDF_RENDER_VERSION", "stored_pdf_path", "is_current_pdf_path", "is_report_pdf_object",
    "is_removable_pdf_path", "StoredPdf", "_RENDER_THREADS", "_render_executor",
    "generate_and_store_pdf", "remove_stored_pdf", "_BUCKET", "logger",
})
_SERVICES = _APP / "services"
_UTILS = _APP / "utils"
# name -> (path, names skipped, names kept ONLY — None = every name)
_FINGERPRINT_FILES = {
    "pdf_report_service.py": (_PDF_SRC, _STORE_NAMES, None),
    "pdf_charts.py": (_SERVICES / "pdf_charts.py", frozenset(), None),
    "pdf_signals_format.py": (_SERVICES / "pdf_signals_format.py", frozenset(), None),
    "report_display_patches.py": (_SERVICES / "report_display_patches.py", frozenset(), None),
    "dcf_report_gate.py": (_SERVICES / "dcf_report_gate.py", frozenset(), None),
    "report_congress_gate.py": (_SERVICES / "report_congress_gate.py", frozenset(),
                                frozenset({"is_congress_locked", "CONGRESS_LOCKED_LINE"})),
    **{f"utils/{m}.py": (_UTILS / f"{m}.py", frozenset(), None)
       for m in ("currency", "display_score", "grounding_links", "macro_threat", "peer_wording",
                 "period_labels", "segment_names")},
}
_TEMPLATE = _APP / "templates" / "pdf" / "report.html"


def _top_level_name(stmt: ast.stmt) -> Optional[str]:
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return stmt.name
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
        return stmt.targets[0].id
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        return stmt.target.id
    return None


def _code_part(source: str, skip: frozenset, only: Optional[frozenset]) -> str:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                node.body = body[1:] or [ast.Pass()]
    if only is not None:
        tree.body = [s for s in tree.body if _top_level_name(s) in only]
    else:
        tree.body = [s for s in tree.body if _top_level_name(s) not in skip]
    return ast.dump(tree, include_attributes=False)


def _template_part(text: str) -> str:
    for comment in (r"\{#.*?#\}", r"<!--.*?-->", r"/\*.*?\*/"):
        text = re.sub(comment, "", text, flags=re.S)
    return text


def _render_fingerprint(sources: Dict[str, str], template: str) -> str:
    h = hashlib.sha256()
    for name in sorted(sources):
        _path, skip, only = _FINGERPRINT_FILES[name]
        h.update(name.encode() + b"\0" + _code_part(sources[name], skip, only).encode() + b"\0")
    h.update(b"report.html\0" + _template_part(template).encode())
    return h.hexdigest()


def _current_sources() -> Dict[str, str]:
    return {name: spec[0].read_text(encoding="utf-8") for name, spec in _FINGERPRINT_FILES.items()}


def test_the_render_output_matches_its_pinned_version():
    assert sys.version_info[:2] == _PINNED_PYTHON, (
        f"the fingerprints were pinned under Python {_PINNED_PYTHON} and `ast.dump` differs "
        f"between versions: re-pin the CURRENT version's entry (no bump needed when only the "
        f"interpreter changed)")
    assert pdf.PDF_RENDER_VERSION == max(_PINNED_FINGERPRINTS), \
        "every PDF_RENDER_VERSION needs its fingerprint pinned, and only the newest is current"
    actual = _render_fingerprint(_current_sources(), _TEMPLATE.read_text(encoding="utf-8"))
    assert actual == _PINNED_FINGERPRINTS[pdf.PDF_RENDER_VERSION], (
        f"The PDF's render output code changed: bump PDF_RENDER_VERSION and add the new "
        f"fingerprint {actual!r} for it to _PINNED_FINGERPRINTS (tests/"
        f"test_report_pdf_lifecycle_2026_12_21.py) — stored PDFs then re-render on their next "
        f"open. (Before version {pdf.PDF_RENDER_VERSION} is deployed, re-pinning its entry is "
        f"enough.)")


def test_every_fingerprinted_import_of_build_context_is_hashed():
    """The modules pdf_report_service imports at the TOP from app.utils / the two report gates
    are all in `_FINGERPRINT_FILES` (a new top-level import of output code must be added)."""
    tree = ast.parse(_PDF_SRC.read_text(encoding="utf-8"))
    imported = {n.module for n in tree.body if isinstance(n, ast.ImportFrom) and n.module
                and n.module.startswith(("app.utils.", "app.services."))}
    imported |= {f"app.services.{a.name}" for n in tree.body if isinstance(n, ast.ImportFrom)
                 and n.module == "app.services" for a in n.names}
    hashed = {f"app.services.{pathlib.Path(name).stem}" if not name.startswith("utils/")
              else f"app.utils.{pathlib.Path(name).stem}" for name in _FINGERPRINT_FILES}
    assert imported <= hashed, sorted(imported - hashed)


def test_the_stored_render_hands_its_arguments_to_the_render_unchanged():
    """`generate_and_store_pdf` is skipped by the fingerprint (it uploads); what it renders must
    therefore be exactly its own two arguments, through the hashed `_render_in_pool`."""
    tree = ast.parse(_PDF_SRC.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
              and n.name == "generate_and_store_pdf")
    renders = [c for c in ast.walk(fn) if isinstance(c, ast.Call)
               and getattr(c.func, "id", None) == "_render_in_pool"]
    assert len(renders) == 1
    assert [getattr(a, "id", None) for a in renders[0].args] == [
        "ticker_report_data", "fair_value_estimate"] and not renders[0].keywords
    assigned = {t.id for n in ast.walk(fn) if isinstance(n, (ast.Assign, ast.AugAssign))
                for t in (n.targets if isinstance(n, ast.Assign) else [n.target])
                if isinstance(t, ast.Name)}
    assert not assigned & {"ticker_report_data", "fair_value_estimate"}


def test_the_fingerprint_moves_with_output_code_and_never_with_prose_or_plumbing():
    sources, template = _current_sources(), _TEMPLATE.read_text(encoding="utf-8")
    base = _render_fingerprint(sources, template)

    def _with(name: str, old: str, new: str) -> str:
        changed = dict(sources)
        assert changed[name].count(old) >= 1, (name, old)
        changed[name] = changed[name].replace(old, new, 1)
        return _render_fingerprint(changed, template)

    # Output code moves it.
    assert _with("pdf_report_service.py", "def build_context(", "def build_context_(") != base
    assert _with("pdf_report_service.py", "        data = {}\n", "        data = {'x': 1}\n") != base
    assert _with("pdf_charts.py", "def ", "def _x(): return 1\n\ndef ") != base
    assert _with("report_display_patches.py", '"high", "medium"', '"high", "medium", "low"') != base
    # R2B-C3: an import swap, a shared util, the render path, the PDF's two gate names.
    assert _with("pdf_report_service.py", "from app.utils.display_score import display_score",
                 "from app.utils.display_score_v2 import display_score") != base
    assert _with("utils/segment_names.py", "def ", "def _x(): return 1\n\ndef ") != base
    assert _with("utils/currency.py", "def ", "def _x(): return 1\n\ndef ") != base
    assert _with("dcf_report_gate.py", "def ", "def _x(): return 1\n\ndef ") != base
    assert _with("pdf_report_service.py",
                 "_render_report_pdf_sync, ticker_report_data, fair_value_estimate),",
                 "_render_report_pdf_sync, ticker_report_data, None),") != base
    assert _with("report_congress_gate.py", "Congressional trades are included",
                 "Congress trades are included") != base
    template_line = template.split("\n")[0]
    assert _render_fingerprint(sources, template.replace(template_line, template_line + "<b>x</b>", 1)) != base
    # Prose and storage plumbing do not.
    assert _with("pdf_report_service.py", "def build_context(", "# a comment\ndef build_context(") == base
    assert _with("pdf_report_service.py", "Tolerant of missing fields.", "Tolerant.") == base
    assert _with("pdf_report_service.py", "_RENDER_THREADS = 2", "_RENDER_THREADS = 3") == base
    assert _with("pdf_report_service.py", '"Report PDF cleanup: removed', '"cleanup: removed') == base
    # The congress gate's own logic shapes only the on-request (never stored) copy.
    assert _with("report_congress_gate.py", "def gate_report_congress(",
                 "def _x():\n    return 1\n\n\ndef gate_report_congress(") == base
    # Template comments of all three kinds.
    for opener in ("{#", "<!--", "/*"):
        assert template.count(opener) >= 1, opener
        assert _render_fingerprint(sources, template.replace(opener, opener + " reworded", 1)) == base
