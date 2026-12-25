"""The Signal of Confidence old-app gate (2026-12-24, OLDAPP-SOC-1).

Apps 1.01 to 1.04 never read `summary.yields_known`: for yields that could not be worked out they
draw "Dividend Status: Fair" and a red "Buyback Status: Low" beside "0.00%". For such a caller the
route sends a copy with no data points and no dividend info (those builds hide an empty card) and
keeps `summary` and `degraded`. 1.05 and later, 1.0 (no empty-card guard) and a caller with no
readable version get the answer unchanged — the same object.
"""

from __future__ import annotations

import ast
import inspect
import json
import logging
from pathlib import Path
from typing import Any, List, Optional

import pytest
from fastapi.responses import JSONResponse

from app.api.v1.endpoints import stocks
from app.core.client_app_version import (
    SOC_EMPTY_CARD_GUARD_MIN_APP_VERSION,
    SOC_UNKNOWN_YIELDS_MIN_APP_VERSION,
    _client_app_version,
    capture_client_app_version,
    parse_app_version,
    set_client_app_version,
)
from app.schemas.signal_of_confidence import (
    AnnualDividendSchema,
    DividendInfoSchema,
    SignalOfConfidenceDataPointSchema,
    SignalOfConfidenceResponse,
    SignalOfConfidenceSummarySchema,
)

_BACKEND = Path(__file__).resolve().parents[1]

GATED = ["1.04", "1.03", "1.02", "1.01", "1.1", "1.4.9", " 1.04 ", "1.4"]
NOT_GATED = ["1.05", "1.5", "1.5.0", "1.06", "1.10", "2.0", "1.0", "1.00", "1.0.9",
             None, "", "garbage", "1.04beta", "1.0 (10)", "v1.04", "1.04.1.2", "9" * 40]


def _resp(yields_known: Optional[bool] = False, degraded: Optional[List[str]] = None,
          **over: Any) -> SignalOfConfidenceResponse:
    data = dict(
        symbol="TSMX",
        data_points=[SignalOfConfidenceDataPointSchema(period="Q3 '25"),
                     SignalOfConfidenceDataPointSchema(period="Q4 '25")],
        summary=SignalOfConfidenceSummarySchema(buyback_status="N/A", yields_known=yields_known,
                                                share_count_change=-1.2,
                                                share_count_change_known=True),
        dividend_info=DividendInfoSchema(status="N/A", buyback_status="N/A",
                                         annual_dividends=[AnnualDividendSchema(year="2025",
                                                                                per_share=1.0)]),
        degraded=list(degraded or []),
        reporting_currency="TWD",
    )
    data.update(over)
    return SignalOfConfidenceResponse(**data)


@pytest.fixture
def app_version():
    token = _client_app_version.set(None)
    yield set_client_app_version
    _client_app_version.reset(token)


def test_the_two_minimums_are_the_versions_they_name():
    assert SOC_UNKNOWN_YIELDS_MIN_APP_VERSION == parse_app_version("1.05") == (1, 5, 0)
    assert SOC_EMPTY_CARD_GUARD_MIN_APP_VERSION == parse_app_version("1.01") == (1, 1, 0)


@pytest.mark.parametrize("header", GATED)
def test_an_app_before_one_oh_five_gets_no_series_when_yields_are_unknown(header, app_version):
    app_version(header)
    resp = _resp(degraded=["market_cap"])
    out = stocks._soc_for_old_app(resp, "tsmx")
    assert out is not resp
    assert out.data_points == [] and out.dividend_info is None
    assert out.summary == resp.summary and out.degraded == ["market_cap"]
    assert out.symbol == resp.symbol and out.reporting_currency == resp.reporting_currency
    assert out.model_dump(exclude={"data_points", "dividend_info"}) == \
        resp.model_dump(exclude={"data_points", "dividend_info"})


@pytest.mark.parametrize("header", NOT_GATED)
def test_every_other_caller_gets_the_same_object(header, app_version):
    app_version(header)
    resp = _resp()
    assert stocks._soc_for_old_app(resp, "TSMX") is resp


@pytest.mark.parametrize("known", [True, None])
@pytest.mark.parametrize("header", ["1.04", "1.01"])
def test_known_yields_are_never_gated(known, header, app_version):
    app_version(header)
    resp = _resp(yields_known=known)
    assert stocks._soc_for_old_app(resp, "TSMX") is resp


@pytest.mark.parametrize("answer", [
    {"symbol": "ORCL"},                                   # the SWR test's stub
    JSONResponse(status_code=503, content={"error_code": "FMP_UNAVAILABLE"}),
    None, "x", 5,
])
def test_anything_that_is_not_the_model_passes_as_is(answer, app_version, caplog):
    """Quietly: a failed load answered to an old app is not a fault in the gate."""
    app_version("1.04")
    with caplog.at_level(logging.INFO, logger=stocks.logger.name):
        assert stocks._soc_for_old_app(answer, "TSMX") is answer
    assert "soc-old-app" not in caplog.text


def test_the_shared_tier_one_instance_is_never_changed(app_version):
    app_version("1.04")
    resp = _resp()
    snapshot = resp.model_dump()
    gated = stocks._soc_for_old_app(resp, "TSMX")
    assert gated.data_points == [] and resp.model_dump() == snapshot
    app_version("1.05")
    assert stocks._soc_for_old_app(resp, "TSMX") is resp and len(resp.data_points) == 2


def test_the_gated_body_is_one_every_build_decodes(app_version):
    """An empty required array and a null optional: valid JSON (no NaN), the same schema, and
    exactly the two fields 1.01-1.04 read to hide the card."""
    app_version("1.04")
    body = stocks._soc_for_old_app(_resp(), "TSMX").model_dump(mode="json")
    text = json.dumps(body, allow_nan=False)
    back = json.loads(text)
    assert back["data_points"] == [] and back["dividend_info"] is None
    assert back["summary"]["yields_known"] is False and "degraded" in back
    SignalOfConfidenceResponse.model_validate(back)


def test_the_gate_logs_what_it_hid(app_version, caplog):
    app_version("1.04")
    with caplog.at_level(logging.INFO, logger=stocks.logger.name):
        stocks._soc_for_old_app(_resp(degraded=["market_cap"]), "tsmx")
    assert "[soc-old-app-yields-hidden] ticker=TSMX app=(1, 4, 0) degraded=['market_cap']" in caplog.text
    caplog.clear()
    app_version("1.05")
    with caplog.at_level(logging.INFO, logger=stocks.logger.name):
        stocks._soc_for_old_app(_resp(), "TSMX")
    assert "soc-old-app" not in caplog.text


def test_a_fault_in_the_gate_answers_ungated_and_logs_loudly(app_version, monkeypatch, caplog):
    app_version("1.04")

    def _boom(_minimum):
        raise RuntimeError("version store broke")
    monkeypatch.setattr(stocks, "client_is_older_than", _boom)
    resp = _resp()
    with caplog.at_level(logging.ERROR, logger=stocks.logger.name):
        assert stocks._soc_for_old_app(resp, "TSMX") is resp
    assert "[soc-old-app-gate-failed] ticker=TSMX: RuntimeError: version store broke" in caplog.text


# ── the route ─────────────────────────────────────────────────────────────────────────────────

class _Svc:
    def __init__(self, answer: Any):
        self.answer, self.calls = answer, []

    async def get_signal_of_confidence(self, ticker, *, allow_stale=False):
        self.calls.append((ticker, allow_stale))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


@pytest.mark.asyncio
@pytest.mark.parametrize("header, gated", [("1.04", True), ("1.01", True), ("1.0", False),
                                           ("1.05", False), (None, False)])
async def test_the_route_answers_through_the_gate(monkeypatch, header, gated):
    resp = _resp()
    svc = _Svc(resp)
    monkeypatch.setattr(stocks, "get_signal_of_confidence_service", lambda: svc)
    await capture_client_app_version(header)           # what FastAPI runs for the request
    out = await stocks.get_signal_of_confidence("TSMX")
    assert svc.calls == [("TSMX", header == "1.05")]
    if gated:
        assert out.data_points == [] and out.dividend_info is None and out.summary == resp.summary
    else:
        assert out is resp


@pytest.mark.asyncio
async def test_a_failed_load_is_still_the_typed_error(monkeypatch):
    monkeypatch.setattr(stocks, "get_signal_of_confidence_service",
                        lambda: _Svc(RuntimeError("upstream broke")))
    await capture_client_app_version("1.04")
    out = await stocks.get_signal_of_confidence("TSMX")
    assert isinstance(out, JSONResponse) and out.status_code >= 400
    assert json.loads(out.body)["error_code"], "the typed error body, as before the gate"


def _route_tree() -> ast.AsyncFunctionDef:
    tree = ast.parse(inspect.getsource(stocks))
    return next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)
                and n.name == "get_signal_of_confidence")


def test_the_gate_runs_outside_the_routes_try():
    """Inside the try, a fault in the gate would become a 'couldn't load' error (silent)."""
    route = _route_tree()
    inside = {id(c) for t in ast.walk(route) if isinstance(t, ast.Try) for c in ast.walk(t)}
    calls = [c for c in ast.walk(route) if isinstance(c, ast.Call)
             and getattr(c.func, "id", None) == "_soc_for_old_app"]
    assert len(calls) == 1 and id(calls[0]) not in inside
    last = route.body[-1]
    assert isinstance(last, ast.Return) and last.value is calls[0]


def test_only_the_route_reads_the_gate_never_the_shared_service():
    """The service, its caches, the report collector and chat keep the full answer."""
    for rel in ("app/services/signal_of_confidence_service.py",
                "app/services/chat_financials_tool.py",
                "app/services/agents/ticker_report_data_collector.py",
                "app/services/pdf_report_service.py"):
        src = (_BACKEND / rel).read_text(encoding="utf-8")
        assert "SOC_UNKNOWN_YIELDS_MIN_APP_VERSION" not in src, rel
        assert "_soc_for_old_app" not in src, rel
