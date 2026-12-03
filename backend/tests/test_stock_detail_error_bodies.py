"""Stock-detail routes answer every failure with the typed `APIErrorResponse` (2026-12-03).

Overview, overview core, quote, analyst, holders and sentiment used to raise a bare-string
``HTTPException(502, "... service unavailable ...")``. iOS cannot decode that body, so
`APIClient` treated it as `.serverError` and RE-SENT the GET twice, 1 s apart: one cold
`/overview` failure cost up to three full cold builds while every tab of the detail screen
waited on it. A typed body decodes to `.businessError` and is never auto-retried.

Hermetic: handlers are called directly with their service getters monkeypatched on the
binding `stocks.py` uses.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

import app.api.v1.endpoints.stocks as stocks
from app.integrations.fmp import FMPRateLimitException

_STOCKS_PY = Path(__file__).resolve().parents[1] / "app/api/v1/endpoints/stocks.py"
_APIERROR_KEYS = {"error_code", "message", "user_message", "action", "details"}
_USER = {"id": "u-1", "tier": "free"}


class _Raising:
    def __init__(self, exc: BaseException):
        self._exc = exc

    def __getattr__(self, name):
        async def _raise(*_a, **_k):
            raise self._exc
        return _raise


async def _overview(t):
    return await stocks.get_stock_overview(
        t, chart_range="3M", interval=None, extended_hours=False, user=_USER
    )


async def _core(t):
    return await stocks.get_stock_overview_core(
        t, chart_range="3M", interval=None, extended_hours=False
    )


async def _analyst(t):
    return await stocks.get_analyst_analysis(t)


async def _holders(t):
    return await stocks.get_holders(t, user=_USER)


async def _sentiment(t):
    return await stocks.get_sentiment_analysis(t)


# (call, getter bound in stocks.py, step, words of the section in the copy)
_ROUTES = [
    (_overview, "get_stock_overview_service", "overview", "overview"),
    (_core, "get_stock_overview_service", "overview_core", "price"),
    (_analyst, "get_analyst_service", "analyst", "analyst ratings"),
    (_holders, "get_holders_service", "holders", "holders"),
    (_sentiment, "get_sentiment_service", "sentiment", "sentiment"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("call,getter,step,section", _ROUTES)
async def test_an_unexpected_failure_is_typed_with_the_routes_own_copy(
    monkeypatch, call, getter, step, section
):
    monkeypatch.setattr(stocks, getter, lambda: _Raising(RuntimeError("boom in build")))
    resp = await call("orcl")
    body = json.loads(resp.body)
    assert resp.status_code >= 500
    assert _APIERROR_KEYS <= set(body), body
    assert "report" not in body["user_message"].lower(), body["user_message"]
    assert section in body["user_message"], body["user_message"]
    assert body["details"]["step"] == step
    assert body["details"]["ticker"] == "ORCL"


@pytest.mark.asyncio
@pytest.mark.parametrize("call,getter,step,section", _ROUTES)
async def test_a_known_upstream_failure_keeps_its_registered_code(
    monkeypatch, call, getter, step, section
):
    monkeypatch.setattr(
        stocks, getter, lambda: _Raising(FMPRateLimitException("429 on /stable/quote"))
    )
    resp = await call("orcl")
    body = json.loads(resp.body)
    assert body["error_code"] == "FMP_RATE_LIMITED"


@pytest.mark.asyncio
async def test_holders_invalid_symbol_stays_a_typed_400():
    class _Svc:
        async def get_holders_for_tier(self, ticker, tier=None, **_kw):  # the route passes allow_stale=True
            raise ValueError(f"Invalid ticker symbol: {ticker!r}")

    import app.api.v1.endpoints.stocks as s
    orig = s.get_holders_service
    s.get_holders_service = lambda: _Svc()
    try:
        resp = await _holders("@@")
    finally:
        s.get_holders_service = orig
    body = json.loads(resp.body)
    assert resp.status_code == 400
    assert body["error_code"] == "TICKER_NOT_FOUND"


@pytest.mark.asyncio
async def test_holders_stray_value_error_is_not_blamed_on_the_symbol(monkeypatch):
    monkeypatch.setattr(
        stocks, "get_holders_service",
        lambda: _Raising(ValueError("could not convert string to float: 'n/a'")),
    )
    resp = await _holders("orcl")
    body = json.loads(resp.body)
    assert resp.status_code != 400
    assert body["error_code"] != "TICKER_NOT_FOUND"


_HANDLERS = (
    "get_stock_overview", "get_stock_overview_core", "get_stock_quote",
    "get_analyst_analysis", "get_holders", "get_sentiment_analysis",
    # Review 2026-12-03 (finding 8): fired at t0 beside /overview by the parallel detail load.
    "get_stock_details", "get_stock_news", "get_technical_analysis", "get_chart_events",
    "get_technical_analysis_detail",
)


def test_no_detail_handler_raises_a_bare_string_502():
    """Source scan (AST, so comments cannot satisfy it): each handler's catch-all returns
    `_detail_error_response(...)` and raises no `HTTPException(status_code=502, ...)`."""
    tree = ast.parse(_STOCKS_PY.read_text())
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)}
    for name in _HANDLERS:
        fn = funcs[name]
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "HTTPException":
                codes = [k.value.value for k in node.keywords
                         if k.arg == "status_code" and isinstance(k.value, ast.Constant)]
                codes += [a.value for a in node.args[:1] if isinstance(a, ast.Constant)]
                assert not any(isinstance(c, int) and c >= 500 for c in codes), \
                    f"{name}: still raises a bare-string 5xx"
        # The route's OUTER try (a statement of the function body); inner helpers may
        # catch Exception for their own reasons (the quote's per-leg fallbacks).
        outer = [t for t in fn.body if isinstance(t, ast.Try)]
        handlers = [h for t in outer for h in t.handlers
                    if getattr(h.type, "id", "") == "Exception"]
        assert handlers, f"{name}: no `except Exception`"
        for h in handlers:
            last = h.body[-1]
            assert isinstance(last, ast.Return) and isinstance(last.value, ast.Call) \
                and getattr(last.value.func, "id", "") == "_detail_error_response", \
                f"{name}: `except Exception` does not return _detail_error_response(...)"


# ── The five routes the parallel detail load fires at t0 (review 2026-12-03, finding 8) ──

class _Fmp:
    """An FMP double for `/stocks/{ticker}`: every leg answers, so only the code after the
    gather can fail."""

    async def get_company_profile(self, t):
        return {"symbol": t, "companyName": "Oracle", "price": 200.0}

    async def get_shares_float(self, t):
        return {}

    async def get_analyst_estimates(self, t, **_k):
        return []

    async def get_institutional_ownership_summary(self, t):
        return []


async def _details(t):
    return await stocks.get_stock_details(t)


async def _news(t):
    return await stocks.get_stock_news(t, limit=50)


async def _ta(t):
    return await stocks.get_technical_analysis(t)


async def _ta_detail(t):
    return await stocks.get_technical_analysis_detail(t)


async def _chart_events(t):
    return await stocks.get_chart_events(t)


def _break(monkeypatch, which):
    boom = RuntimeError("boom in build")
    if which == "details":
        monkeypatch.setattr(stocks, "get_fmp_client", lambda: _Fmp())

        async def _no_short(t):
            return {}
        monkeypatch.setattr(stocks, "get_short_interest", _no_short)

        def _raise(*_a, **_k):
            raise boom
        monkeypatch.setattr(stocks, "normalize_fmp_response", _raise)
    elif which == "news":
        monkeypatch.setattr("app.services.news_cache_service.get_news_cache_service",
                            lambda: _Raising(boom))
    elif which == "ta":
        monkeypatch.setattr(stocks, "get_technical_analysis_service", lambda: _Raising(boom))
    elif which == "chart_events":
        monkeypatch.setattr(stocks, "get_fmp_client", lambda: _Raising(boom))


_T0_ROUTES = [
    (_details, "details", "stock_detail", "this stock"),
    (_news, "news", "news", "news for this stock"),
    (_ta, "ta", "technical_analysis", "technical analysis"),
    (_ta_detail, "ta", "technical_analysis_detail", "technical analysis"),
    (_chart_events, "chart_events", "chart-events", "chart events"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("call,which,step,section", _T0_ROUTES)
async def test_a_t0_route_answers_an_unexpected_failure_with_a_typed_body(
    monkeypatch, call, which, step, section
):
    _break(monkeypatch, which)
    resp = await call("orcl")
    body = json.loads(resp.body)
    assert resp.status_code >= 500
    assert _APIERROR_KEYS <= set(body), body
    assert section in body["user_message"], body["user_message"]
    assert body["details"]["step"] == step
    assert body["details"]["ticker"] == "ORCL"
