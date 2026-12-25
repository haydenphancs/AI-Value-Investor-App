"""The Health Check old-app gate (2026-12-24, OLDAPP-HC-1).

A Health Check build that lost a data leg or its profile (served from memory for minutes, never
stored) rates only the rows it still has. The app on `main` (it ships as 1.06) labels that rating
partial (`TickerDetailViewModel.healthCheckIsDegraded`); 1.01 to 1.05 never read `degraded` for it
and draw "[2/2] Excellent" as the company's complete rating. For such a caller the route sends a
copy that scores nothing and whose `degraded` also names `rating_withheld`, which those builds read
as an outage: no rating, the tab's retry notice. 1.06 and later, 1.0 (no empty-card guard), a
caller with no readable version, and a build whose rating is whole get the answer unchanged — the
same object.
"""

from __future__ import annotations

import ast
import inspect
import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from fastapi.responses import JSONResponse

from app.api.v1.endpoints import stocks
from app.core.client_app_version import (
    HEALTH_CHECK_EMPTY_CARD_GUARD_MIN_APP_VERSION,
    HEALTH_CHECK_PARTIAL_LABEL_MIN_APP_VERSION,
    _client_app_version,
    capture_client_app_version,
    parse_app_version,
    set_client_app_version,
)
from app.schemas.health_check import HealthCheckMetricSchema, HealthCheckResponse
from app.services import health_check_service

_BACKEND = Path(__file__).resolve().parents[1]
_REPO = _BACKEND.parent
_TDVM = _REPO / "frontend" / "ios" / "ios" / "ViewModels" / "TickerDetailViewModel.swift"

GATED = ["1.05", "1.04", "1.03", "1.02", "1.01", "1.1", "1.5.9", " 1.05 ", "1.5", "1.4"]
NOT_GATED = ["1.06", "1.6", "1.6.0", "1.10", "2.0", "1.0", "1.00", "1.0.9", None, "", "garbage",
             "1.05beta", "1.0 (10)", "v1.05", "1.05.1.2", "9" * 40]

# The reasons the service names (`_build_health_check_full`): a failed leg, the peer lookup, or
# nothing scored. Each leg's loss makes the rating partial; the other two leave it whole.
_SERVICE_LEG_REASONS = ["profile", "ratios", "key_metrics", "balance_sheet", "income"]
PARTIAL = [[leg] for leg in _SERVICE_LEG_REASONS] + [
    ["profile", "benchmarks"], ["income", "no_metrics"], ["ratios", "key_metrics"],
    ["a_reason_added_later"],                       # unknown = partial, as the app reads it
]
WHOLE = [[], ["benchmarks"], ["no_metrics"], ["benchmarks", "no_metrics"], ["cash_flow_row"],
         ["cash_flow_statement_missing"]]

# Every shipped build, 1.01 (04bf44ff) to 1.05 build 19 (2be4b880), reads exactly these five
# `degraded` reasons as "not a failed data leg" (`TickerDetailViewModel.nonDataLegReasons`). With
# nothing scored, any OTHER reason is an outage: no card (1.05 keeps its earlier card from the
# phone), and `FinancialsFailure(section: "Health Check")` puts the section in the retry notice.
_SHIPPED_NON_DATA_LEG_REASONS = frozenset({
    "profile", "benchmarks", "no_metrics", "cash_flow_row", "cash_flow_statement_missing",
})
_NOT_MEANINGFUL = "N/M"   # iOS `HealthCheckMetric.notMeaningfulToken`


def _metric(kind: str, status: str = "positive", value: float = 1.2,
            highlighted_value: Optional[str] = None) -> HealthCheckMetricSchema:
    return HealthCheckMetricSchema(type=kind, value=value, gauge_position=0.6, status=status,
                                   insight_text=f"{kind} reads fine.",
                                   highlighted_value=highlighted_value)


def _resp(degraded: Optional[List[str]] = None, **over: Any) -> HealthCheckResponse:
    data = dict(
        symbol="JOBY",
        overall_rating="excellent",
        passed_count=2,
        total_count=2,
        metrics=[_metric("roe"), _metric("altman_z_score", value=3.4)],
        degraded=list(["profile"] if degraded is None else degraded),
        as_of="2026-12-24T23:10:00Z",
    )
    data.update(over)
    return HealthCheckResponse(**data)


def _shipped_build_reads_an_outage(body: Dict[str, Any]) -> bool:
    """What 1.01-1.05 do with a body: nothing scored AND a failed data leg = an outage."""
    scored = [m for m in body["metrics"] if m.get("highlighted_value") != _NOT_MEANINGFUL]
    failed = [r for r in (body.get("degraded") or []) if r not in _SHIPPED_NON_DATA_LEG_REASONS]
    return not scored and bool(failed)


@pytest.fixture
def app_version():
    token = _client_app_version.set(None)
    yield set_client_app_version
    _client_app_version.reset(token)


def test_the_two_minimums_are_the_versions_they_name():
    assert HEALTH_CHECK_PARTIAL_LABEL_MIN_APP_VERSION == parse_app_version("1.06") == (1, 6, 0)
    assert HEALTH_CHECK_EMPTY_CARD_GUARD_MIN_APP_VERSION == parse_app_version("1.01") == (1, 1, 0)


@pytest.mark.parametrize("degraded", PARTIAL)
@pytest.mark.parametrize("header", GATED)
def test_an_app_before_one_oh_six_gets_no_rating_from_a_partial_build(header, degraded,
                                                                      app_version):
    app_version(header)
    resp = _resp(degraded=degraded)
    out = stocks._health_check_for_old_app(resp, "joby")
    assert out is not resp
    assert out.metrics == [] and out.passed_count == 0 and out.total_count == 0
    assert out.overall_rating == "mix"
    assert out.degraded == degraded + ["rating_withheld"]
    assert out.symbol == resp.symbol and out.as_of == resp.as_of


@pytest.mark.parametrize("header", NOT_GATED)
def test_every_other_caller_gets_the_same_object(header, app_version):
    app_version(header)
    resp = _resp(degraded=["profile"])
    assert stocks._health_check_for_old_app(resp, "JOBY") is resp


@pytest.mark.parametrize("degraded", WHOLE)
@pytest.mark.parametrize("header", ["1.05", "1.01"])
def test_a_whole_rating_is_never_gated(degraded, header, app_version):
    app_version(header)
    resp = _resp(degraded=degraded)
    assert stocks._health_check_for_old_app(resp, "JOBY") is resp


def test_a_fund_build_that_scores_nothing_is_its_own_answer(app_version):
    """A fund's stored ["no_metrics"] build is what a fund IS: never turned into an outage."""
    app_version("1.04")
    fund = _resp(degraded=["no_metrics"], metrics=[], passed_count=0, total_count=0,
                 overall_rating="mix")
    assert stocks._health_check_for_old_app(fund, "SPY") is fund


@pytest.mark.parametrize("answer", [
    {"symbol": "ORCL"},
    JSONResponse(status_code=503, content={"error_code": "FMP_UNAVAILABLE"}),
    None, "x", 5,
])
def test_anything_that_is_not_the_model_passes_as_is(answer, app_version, caplog):
    """Quietly: a failed load answered to an old app is not a fault in the gate."""
    app_version("1.04")
    with caplog.at_level(logging.INFO, logger=stocks.logger.name):
        assert stocks._health_check_for_old_app(answer, "JOBY") is answer
    assert "hc-old-app" not in caplog.text


def test_the_shared_tier_one_instance_is_never_changed(app_version):
    app_version("1.05")
    resp = _resp(degraded=["ratios"])
    snapshot = resp.model_dump()
    gated = stocks._health_check_for_old_app(resp, "JOBY")
    assert gated.metrics == [] and resp.model_dump() == snapshot
    app_version("1.06")
    assert stocks._health_check_for_old_app(resp, "JOBY") is resp and len(resp.metrics) == 2


def test_a_degraded_list_that_is_none_or_holds_a_non_string_never_fails_the_card(app_version):
    """A copy built without validation (model_construct) still answers; at worst ungated."""
    app_version("1.04")
    no_list = HealthCheckResponse.model_construct(**{**_resp().model_dump(), "degraded": None})
    assert stocks._health_check_for_old_app(no_list, "JOBY") is no_list
    odd = HealthCheckResponse.model_construct(**{**_resp().model_dump(), "degraded": [["x"]]})
    assert stocks._health_check_for_old_app(odd, "JOBY") is odd


def test_the_gated_body_is_one_every_build_decodes_as_an_outage(app_version):
    """Valid JSON (no NaN), the same schema, and what 1.01-1.05 read as an outage. Without
    `rating_withheld` a profile-only copy would read as the company's own empty answer: no
    retry, and 1.05 would clear its earlier card."""
    app_version("1.05")
    body = stocks._health_check_for_old_app(_resp(degraded=["profile"]), "JOBY").model_dump(
        mode="json")
    back = json.loads(json.dumps(body, allow_nan=False))
    HealthCheckResponse.model_validate(back)
    assert back["metrics"] == [] and back["total_count"] == 0 and back["passed_count"] == 0
    assert _shipped_build_reads_an_outage(back)
    assert not _shipped_build_reads_an_outage({**back, "degraded": ["profile"]})


@pytest.mark.parametrize("degraded", PARTIAL)
def test_every_partial_copy_reads_as_an_outage_to_every_shipped_build(degraded, app_version):
    app_version("1.01")
    body = stocks._health_check_for_old_app(_resp(degraded=degraded), "JOBY").model_dump(
        mode="json")
    assert _shipped_build_reads_an_outage(body)


@pytest.mark.parametrize("degraded, metrics", [
    (["profile", "no_metrics"], []),
    (["profile"], [_metric("roe", status="neutral", highlighted_value=_NOT_MEANINGFUL)]),
])
def test_a_partial_build_that_scores_nothing_is_still_withheld(degraded, metrics, app_version):
    """Profile lost and nothing left to score: as served, 1.01-1.05 read it as the company's own
    empty answer (no retry; 1.05 clears its earlier card). The copy makes it the outage it is."""
    app_version("1.05")
    resp = _resp(degraded=degraded, metrics=metrics, passed_count=0, total_count=0,
                 overall_rating="mix")
    assert not _shipped_build_reads_an_outage(resp.model_dump(mode="json"))
    out = stocks._health_check_for_old_app(resp, "JOBY")
    assert out is not resp
    body = out.model_dump(mode="json")
    assert body["degraded"] == degraded + [stocks.HC_OLD_APP_WITHHELD_REASON]
    assert body["metrics"] == [] and _shipped_build_reads_an_outage(body)


def test_the_withheld_reason_is_one_no_shipped_build_reads_as_a_company_fact():
    assert stocks.HC_OLD_APP_WITHHELD_REASON not in _SHIPPED_NON_DATA_LEG_REASONS
    assert stocks.HC_OLD_APP_WITHHELD_REASON not in stocks._HC_WHOLE_RATING_REASONS


def test_the_copy_rates_nothing_the_way_the_service_does():
    assert health_check_service._overall_rating(0, 0) == "mix"


def test_the_gate_logs_what_it_withheld(app_version, caplog):
    app_version("1.04")
    with caplog.at_level(logging.INFO, logger=stocks.logger.name):
        stocks._health_check_for_old_app(_resp(degraded=["profile"]), "joby")
    assert ("[hc-old-app-partial-withheld] ticker=JOBY app=(1, 4, 0) degraded=['profile']"
            in caplog.text)
    caplog.clear()
    app_version("1.06")
    with caplog.at_level(logging.INFO, logger=stocks.logger.name):
        stocks._health_check_for_old_app(_resp(), "JOBY")
    assert "hc-old-app" not in caplog.text


def test_a_fault_in_the_gate_answers_ungated_and_logs_loudly(app_version, monkeypatch, caplog):
    app_version("1.04")

    def _boom(_minimum):
        raise RuntimeError("version store broke")
    monkeypatch.setattr(stocks, "client_is_older_than", _boom)
    resp = _resp()
    with caplog.at_level(logging.ERROR, logger=stocks.logger.name):
        assert stocks._health_check_for_old_app(resp, "JOBY") is resp
    assert "[hc-old-app-gate-failed] ticker=JOBY: RuntimeError: version store broke" in caplog.text


# ── the route ─────────────────────────────────────────────────────────────────────────────────

class _Svc:
    def __init__(self, answer: Any):
        self.answer, self.calls = answer, []

    async def get_health_check(self, ticker, *, allow_stale=False):
        self.calls.append((ticker, allow_stale))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


@pytest.mark.asyncio
@pytest.mark.parametrize("header, gated", [("1.05", True), ("1.04", True), ("1.01", True),
                                           ("1.0", False), ("1.06", False), (None, False)])
async def test_the_route_answers_through_the_gate(monkeypatch, header, gated):
    resp = _resp(degraded=["profile"])
    svc = _Svc(resp)
    monkeypatch.setattr(stocks, "get_health_check_service", lambda: svc)
    await capture_client_app_version(header)           # what FastAPI runs for the request
    out = await stocks.get_health_check("joby")
    # The stale-serve choice is the route's, unchanged: 1.05 and later may be served stale.
    assert svc.calls == [("JOBY", header in ("1.05", "1.06"))]
    if gated:
        assert out.metrics == [] and out.total_count == 0
        assert out.degraded == ["profile", "rating_withheld"]
    else:
        assert out is resp


@pytest.mark.asyncio
async def test_a_failed_load_is_still_the_typed_error(monkeypatch):
    monkeypatch.setattr(stocks, "get_health_check_service",
                        lambda: _Svc(RuntimeError("upstream broke")))
    await capture_client_app_version("1.04")
    out = await stocks.get_health_check("JOBY")
    assert isinstance(out, JSONResponse) and out.status_code >= 400
    assert json.loads(out.body)["error_code"], "the typed error body, as before the gate"


def _route_tree() -> ast.AsyncFunctionDef:
    tree = ast.parse(inspect.getsource(stocks))
    return next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)
                and n.name == "get_health_check")


def test_the_gate_runs_outside_the_routes_try():
    """Inside the try, a fault in the gate would become a 'couldn't load' error (silent)."""
    route = _route_tree()
    inside = {id(c) for t in ast.walk(route) if isinstance(t, ast.Try) for c in ast.walk(t)}
    calls = [c for c in ast.walk(route) if isinstance(c, ast.Call)
             and getattr(c.func, "id", None) == "_health_check_for_old_app"]
    assert len(calls) == 1 and id(calls[0]) not in inside
    last = route.body[-1]
    assert isinstance(last, ast.Return) and last.value is calls[0]


def test_only_the_route_reads_the_gate_never_the_shared_services():
    """The service, its caches, the Financial Health snapshot, the report and chat keep the
    full answer: the gate is a response-time view for old apps only. (The report refuses a
    partial build and chat's financials tool labels it; the Overview's Financial Health card
    and chat's summary of it carry no rating for one on any app, at the snapshot's build since
    2026-12-24: `health_snapshot_service.rating_withheld_reasons`.)"""
    for rel in ("app/services/health_check_service.py",
                "app/services/health_snapshot_service.py",
                "app/services/chat_financials_tool.py",
                "app/services/chat_service.py",
                "app/services/agents/ticker_report_data_collector.py",
                "app/services/pdf_report_service.py"):
        src = (_BACKEND / rel).read_text(encoding="utf-8")
        assert "HEALTH_CHECK_PARTIAL_LABEL_MIN_APP_VERSION" not in src, rel
        assert "_health_check_for_old_app" not in src, rel


def test_every_reason_the_service_names_is_classified():
    """A reason added to the service later is partial by default (as the app reads it); one that
    leaves the rating whole must be added to `_HC_WHOLE_RATING_REASONS` on purpose."""
    src = inspect.getsource(health_check_service.HealthCheckService._build_health_check_full)
    appended = set(re.findall(r'degraded\.append\("([a-z_]+)"\)', src))
    legs = set(re.findall(r'\("([a-z_]+)", (?:profile|ratios_list|key_metrics_list|bs_raw|inc_raw)\)',
                          src))
    assert legs == set(_SERVICE_LEG_REASONS), legs
    assert appended == {"benchmarks", "no_metrics"}, appended
    assert appended <= stocks._HC_WHOLE_RATING_REASONS
    assert not legs & stocks._HC_WHOLE_RATING_REASONS


# ── the app half: the server's rule is the app's own "partial" rule ───────────────────────────

def _strip_swift_comments(text: str) -> str:
    """Line comments and /* */ blocks out, string literals kept (a `//` inside one stays)."""
    out, i, n, in_str = [], 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
            continue
        if text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j == -1 else j
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _brace_body(text: str, header: str) -> str:
    start = text.index(header)
    open_at = text.index("{", start)
    depth = 0
    for k in range(open_at, len(text)):
        if text[k] == "{":
            depth += 1
        elif text[k] == "}":
            depth -= 1
            if depth == 0:
                return text[open_at:k + 1]
    raise AssertionError(f"unbalanced braces after {header!r}")


def _ios_source() -> str:
    return _strip_swift_comments(_TDVM.read_text(encoding="utf-8"))


def test_the_whole_reasons_are_the_apps_non_data_reasons_without_profile():
    src = _ios_source()
    m = re.search(r"private static let nonDataLegReasons: Set<String> = \[(.*?)\]", src, re.S)
    assert m, "nonDataLegReasons not found"
    ios = set(re.findall(r'"([^"]+)"', m.group(1)))
    assert "profile" in ios
    assert ios - {"profile"} == stocks._HC_WHOLE_RATING_REASONS
    # The shipped builds' set, which decides how they read the copy, is the same five.
    assert ios == _SHIPPED_NON_DATA_LEG_REASONS


def test_the_app_on_main_labels_exactly_what_the_gate_withholds():
    """`healthCheckIsDegraded` = a failed data leg OR "profile": the gate's partial rule. If the
    app stops labelling, 1.06 would draw a partial rating as whole, and this fails first."""
    body = _brace_body(_ios_source(), "private func fetchHealthCheck(")
    flat = " ".join(body.split())
    assert "let failedLegs = Self.failedDataLegs(dto.degraded)" in flat
    assert ('self.healthCheckIsDegraded = !failedLegs.isEmpty || '
            '(dto.degraded ?? []).contains("profile")') in flat
    helper = _brace_body(_ios_source(), "private static func failedDataLegs(")
    assert "!nonDataLegReasons.contains($0)" in " ".join(helper.split())
