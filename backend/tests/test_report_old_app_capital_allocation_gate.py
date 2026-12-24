"""The report's capital-allocation block for apps before 1.05 (2026-12-24, OLDAPP-SOC-1).

A stored block whose `yields_known` is False carries 0.0 placeholder yields and "N/A" verdicts.
Builds before 1.05 print those as measured ("Dividend Yield: None" for a payer, "Fair" / "Low"),
so both app report doors send such a caller the block as None — every shipped build hides it.
Never the PDF, never report chat, never the stored row or a cache entry.
"""

from __future__ import annotations

import ast
import copy
import inspect
import logging
from pathlib import Path
from typing import Any, Dict, Optional

import pytest
from fastapi.responses import JSONResponse, Response

import app.api.v1.endpoints.research as research_ep
import app.api.v1.endpoints.ticker_report as tr
from app.core.client_app_version import (
    _client_app_version,
    capture_client_app_version,
    set_client_app_version,
)
from app.schemas.ticker_report import InsiderDataResponse
from app.services import report_old_app_patches as rop
from app.services.report_old_app_patches import hide_unknown_yield_capital_allocation as hide
from tests.test_report_congress_gate import (  # noqa: F401  (research_fakes is a fixture)
    _FREE,
    _PRO,
    _Supabase,
    _report,
    _research_row,
    research_fakes,
)

_BACKEND = Path(__file__).resolve().parents[1]


def _capital(known: Any = False) -> Dict[str, Any]:
    out = {"buyback_status": "N/A", "dividend_status": "N/A", "dividend_yield": 0.0,
           "buyback_yield": 0.0, "total_yield": 0.0, "share_count_change": -1.0,
           "share_count_change_known": True, "reporting_currency": "TWD"}
    if known != "absent":
        out["yields_known"] = known
    return out


def _with_capital(known: Any = False, **insider_extra: Any) -> Dict[str, Any]:
    insider = {"sentiment": "Neutral", "timeframe": "12 months", "transactions": [],
               "capital_allocation": _capital(known), **insider_extra}
    return _report(insider_data=insider)


@pytest.fixture
def app_version():
    token = _client_app_version.set(None)
    yield set_client_app_version
    _client_app_version.reset(token)


@pytest.mark.parametrize("header", ["1.04", "1.03", "1.01", "1.0", "1.00", "1.4.9"])
def test_an_app_before_one_oh_five_gets_no_block_when_yields_are_unknown(header, app_version):
    """No lower bound: every build decodes the block as optional and hides it when null."""
    app_version(header)
    report = _with_capital(False, insider_flow=[{"month": "2025-11"}])
    frozen = copy.deepcopy(report)
    out = hide(report)
    assert out is not report and out["insider_data"]["capital_allocation"] is None
    assert out["insider_data"]["insider_flow"] is report["insider_data"]["insider_flow"]
    assert {k: v for k, v in out.items() if k != "insider_data"} == \
        {k: v for k, v in report.items() if k != "insider_data"}
    assert report == frozen, "the stored report (or a cache entry) is never changed"


@pytest.mark.parametrize("header", ["1.05", "1.06", "2.0", None, "", "garbage", "1.04beta"])
def test_every_other_caller_gets_the_same_object(header, app_version):
    app_version(header)
    report = _with_capital(False)
    assert hide(report) is report


@pytest.mark.parametrize("known", [True, None, "absent", "false", 0, "False"])
def test_only_an_exact_false_hides_the_block(known, app_version):
    app_version("1.04")
    report = _with_capital(known)
    assert hide(report) is report


@pytest.mark.parametrize("report", [
    None, "x", 7, [], {"symbol": "ZQX"},
    {"insider_data": None}, {"insider_data": "x"}, {"insider_data": {}},
    {"insider_data": {"capital_allocation": None}},
    {"insider_data": {"capital_allocation": ["x"]}},
    {"insider_data": {"capital_allocation": "x"}},
])
def test_any_other_shape_passes_as_is(report, app_version):
    app_version("1.04")
    assert hide(report) is report


def test_the_patched_insider_block_still_decodes(app_version):
    app_version("1.04")
    out = hide(_with_capital(False))
    InsiderDataResponse.model_validate(out["insider_data"])
    assert InsiderDataResponse.model_validate(out["insider_data"]).capital_allocation is None


def test_it_logs_what_it_hid_and_a_fault_answers_the_report_unchanged(app_version, monkeypatch,
                                                                     caplog):
    app_version("1.04")
    with caplog.at_level(logging.INFO, logger=rop.logger.name):
        hide(_with_capital(False))
    assert "[report-old-app-yields-hidden] symbol='ZQX' app=(1, 4, 0)" in caplog.text

    def _boom(_minimum):
        raise RuntimeError("version store broke")
    monkeypatch.setattr(rop, "client_is_older_than", _boom)
    report = _with_capital(False)
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger=rop.logger.name):
        assert hide(report) is report
    assert "[report-old-app-patch-failed] RuntimeError: version store broke" in caplog.text


# ── the direct door (`ticker_report._for_caller`) ────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("user", [_FREE, _PRO])
async def test_the_direct_door_drops_the_block_for_an_old_app(user):
    await capture_client_app_version("1.04")
    report = _with_capital(False)
    out = tr._for_caller(report, user)
    assert out["insider_data"]["capital_allocation"] is None
    await capture_client_app_version("1.05")
    full = tr._for_caller(report, user)
    assert full["insider_data"]["capital_allocation"] == _capital(False)


@pytest.mark.asyncio
async def test_the_direct_door_still_passes_an_error_response():
    await capture_client_app_version("1.04")
    err = JSONResponse(status_code=503, content={"error_code": "X"})
    assert tr._for_caller(err, _PRO) is err


def test_the_direct_door_patches_after_the_display_patches_and_before_the_gate():
    fn = next(n for n in ast.walk(ast.parse(inspect.getsource(tr)))
              if isinstance(n, ast.FunctionDef) and n.name == "_for_caller")
    body = [s for s in fn.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    kinds = []
    for stmt in body:
        if isinstance(stmt, ast.Assign):
            kinds.append(stmt.value.func.id)
        elif isinstance(stmt, ast.If):
            kinds.append("if")
        elif isinstance(stmt, ast.Return):
            kinds.append("return " + stmt.value.func.id)
    assert kinds == ["apply_display_patches", "if", "hide_unknown_yield_capital_allocation",
                     "return gate_report_congress"]


# ── the research door ─────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("user", [_FREE, _PRO])
async def test_the_research_door_drops_the_block_for_an_old_app(user, research_fakes):
    stored = _with_capital(False)
    row = _research_row(stored)
    before = copy.deepcopy(row)
    await capture_client_app_version("1.04")
    resp = await research_ep.get_research_ticker_report("r-1", user=user, supabase=_Supabase(row))
    assert resp["insider_data"]["capital_allocation"] is None
    assert row == before, "the stored row is never changed"


@pytest.mark.asyncio
async def test_the_research_door_answers_a_current_app_with_the_stored_object(research_fakes):
    stored = _with_capital(False)
    await capture_client_app_version("1.05")
    resp = await research_ep.get_research_ticker_report(
        "r-1", user=_PRO, supabase=_Supabase(_research_row(stored)))
    assert resp is stored


def test_the_research_door_patches_before_the_display_patches():
    """`payload = apply_display_patches(...)` stays the LAST assignment before the gate (pinned
    by test_report_pdf_lifecycle_2026_12_21), so the old-app patch goes on `ticker_report`."""
    route = next(n for n in ast.walk(ast.parse(inspect.getsource(research_ep)))
                 if isinstance(n, ast.AsyncFunctionDef) and n.name == "get_research_ticker_report")
    lines = {}
    for node in ast.walk(route):
        if isinstance(node, ast.Assign) and isinstance(node.value, (ast.Call, ast.Await)):
            call = node.value.value if isinstance(node.value, ast.Await) else node.value
            name = getattr(call.func, "id", None)
            if name:
                lines.setdefault(name, []).append((node.lineno, node.targets[0].id))
    hide_at = lines["hide_unknown_yield_capital_allocation"]
    assert [t for _, t in hide_at] == ["ticker_report"]
    assert lines["patch_wall_street_consensus_live"][0][0] < hide_at[0][0] \
        < lines["apply_display_patches"][0][0]


def test_never_the_pdf_or_report_chat():
    for rel in ("app/services/pdf_report_service.py", "app/services/chat_context_resolver.py",
                "app/services/ticker_report_cache.py", "app/services/report_display_patches.py"):
        src = (_BACKEND / rel).read_text(encoding="utf-8")
        assert "hide_unknown_yield_capital_allocation" not in src, rel
        assert "report_old_app_patches" not in src, rel
