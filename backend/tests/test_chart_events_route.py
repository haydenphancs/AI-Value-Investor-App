"""`GET /stocks/{t}/chart-events` — the chart's earnings "E" markers (2026-12-21 deep check).

Before: `FMPClient.get_historical_earnings_dates` swallowed every failure into ``[]``, so a
429 / 5xx / FMP error body answered 200 ``{"earnings_dates": []}`` and the app cached that for
24 h (`CacheTTL.events`) — the markers vanished for the day. The existing typed-body test only
reached the error branch by making `get_fmp_client` itself raise, so it never ran the swallow.

These tests drive the REAL integration method with a fake `_make_request`, so the swallow
path is exercised. Category 1 (pure) — no network, no Supabase.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.api.v1.endpoints import stocks
from app.integrations.fmp import FMPClient, FMPRateLimitException, FMPUnavailableException
from app.services import chart_events_service

_APIERROR_KEYS = {"error_code", "message", "user_message"}


class _FakeFMP(FMPClient):
    """The real FMPClient methods over a scripted `_make_request` (no HTTP client built)."""

    def __init__(self, answer=None, exc: BaseException | None = None, delay: float = 0.0):
        self._answer = answer
        self._exc = exc
        self._delay = delay
        self.calls = 0

    async def _make_request(self, path, params=None, **_kw):  # type: ignore[override]
        assert path == "earnings"
        self.calls += 1
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._exc is not None:
            raise self._exc
        return self._answer


@pytest.fixture(autouse=True)
def _fresh_cache():
    chart_events_service.clear_cache()
    yield
    chart_events_service.clear_cache()


def _use(monkeypatch, fake):
    monkeypatch.setattr(stocks, "get_fmp_client", lambda: fake)


# ── the integration method ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_default_still_degrades_but_raise_errors_raises_every_failure():
    for exc in (FMPRateLimitException("429"), FMPUnavailableException("503"), RuntimeError("x")):
        assert await _FakeFMP(exc=exc).get_historical_earnings_dates("KG") == []
        with pytest.raises(type(exc)):
            await _FakeFMP(exc=exc).get_historical_earnings_dates("KG", raise_errors=True)
    # An FMP error body on a 200 is not "no earnings".
    body = {"Error Message": "Limit Reach"}
    assert await _FakeFMP(answer=body).get_historical_earnings_dates("KG") == []
    with pytest.raises(Exception):
        await _FakeFMP(answer=body).get_historical_earnings_dates("KG", raise_errors=True)


@pytest.mark.asyncio
async def test_dates_are_normalised_validated_deduped_and_filtered_by_symbol():
    rows = [
        {"symbol": "KG", "date": "2026-08-28"},
        {"symbol": "KG", "date": "2026-08-28 00:00:00"},   # same day, stamped
        {"symbol": "kg", "date": "2026-11-30"},
        {"symbol": "", "date": "2027-02-26"},              # blank symbol kept
        {"symbol": "OTHER", "date": "2026-05-01"},         # another ticker dropped
        {"symbol": "KG", "date": "N/A"},                   # not a date
        {"symbol": "KG", "date": "2026-13-45"},            # not a calendar date
        {"symbol": "KG", "date": None},
        {"symbol": "KG", "date": 20260101},                # wrong type
        {"symbol": None, "date": "2025-11-30"},            # null symbol kept
        "garbage",
        None,
    ]
    got = await _FakeFMP(answer=rows).get_historical_earnings_dates("KG", raise_errors=True)
    assert got == ["2027-02-26", "2026-11-30", "2026-08-28", "2025-11-30"]


# ── the route ─────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("exc,code", [
    (FMPRateLimitException("429 Too Many Requests"), "FMP_RATE_LIMITED"),
    (FMPUnavailableException("503"), "FMP_UNAVAILABLE"),
])
async def test_an_fmp_failure_is_a_typed_error_never_200_with_no_dates(monkeypatch, exc, code):
    _use(monkeypatch, _FakeFMP(exc=exc))
    resp = await stocks.get_chart_events("kg")
    assert not isinstance(resp, dict), f"a failed read answered 200: {resp}"
    body = json.loads(resp.body)
    assert resp.status_code >= 400
    assert _APIERROR_KEYS <= set(body), body
    assert body["error_code"] == code, body
    assert body["details"]["ticker"] == "KG"


@pytest.mark.asyncio
async def test_an_error_body_on_a_200_is_a_typed_error_too(monkeypatch):
    _use(monkeypatch, _FakeFMP(answer={"Error Message": "Limit Reach"}))
    resp = await stocks.get_chart_events("KG")
    assert not isinstance(resp, dict), resp
    assert resp.status_code >= 400
    assert _APIERROR_KEYS <= set(json.loads(resp.body))


@pytest.mark.asyncio
async def test_a_good_read_answers_and_is_cached(monkeypatch):
    fake = _FakeFMP(answer=[{"symbol": "KG", "date": "2026-08-28"}])
    _use(monkeypatch, fake)
    first = await stocks.get_chart_events("KG")
    second = await stocks.get_chart_events(" kg ")
    assert first == {"earnings_dates": ["2026-08-28"], "dividend_dates": []}
    assert second == first
    assert fake.calls == 1, "the second open must be a server cache hit"
    # Callers own their list: mutating one answer never changes the cache.
    first["earnings_dates"].append("1999-01-01")
    assert (await stocks.get_chart_events("KG"))["earnings_dates"] == ["2026-08-28"]


@pytest.mark.asyncio
async def test_a_failed_read_is_never_cached(monkeypatch):
    failing = _FakeFMP(exc=FMPRateLimitException("429"))
    _use(monkeypatch, failing)
    await stocks.get_chart_events("KG")
    # Same client object recovers: the next read must go out, not replay a cached [].
    failing._exc = None
    failing._answer = [{"symbol": "KG", "date": "2026-11-30"}]
    assert (await stocks.get_chart_events("KG"))["earnings_dates"] == ["2026-11-30"]
    assert failing.calls == 2


@pytest.mark.asyncio
async def test_a_real_empty_answer_is_an_answer(monkeypatch):
    fake = _FakeFMP(answer=[])
    _use(monkeypatch, fake)
    assert await stocks.get_chart_events("NEWIPO") == {"earnings_dates": [], "dividend_dates": []}
    await stocks.get_chart_events("NEWIPO")
    assert fake.calls == 1


@pytest.mark.asyncio
async def test_concurrent_opens_share_one_read(monkeypatch):
    fake = _FakeFMP(answer=[{"symbol": "KG", "date": "2026-08-28"}], delay=0.05)
    _use(monkeypatch, fake)
    results = await asyncio.gather(*(stocks.get_chart_events("KG") for _ in range(8)))
    assert fake.calls == 1
    assert all(r["earnings_dates"] == ["2026-08-28"] for r in results)


@pytest.mark.asyncio
async def test_concurrent_opens_all_fail_typed_when_the_shared_read_fails(monkeypatch):
    fake = _FakeFMP(exc=FMPRateLimitException("429"), delay=0.05)
    _use(monkeypatch, fake)
    results = await asyncio.gather(*(stocks.get_chart_events("KG") for _ in range(4)))
    assert fake.calls == 1
    for r in results:
        assert not isinstance(r, dict)
        assert json.loads(r.body)["error_code"] == "FMP_RATE_LIMITED"


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["   ", "A" * 40, "../etc", "KG;DROP"])
async def test_a_junk_ticker_is_refused_before_any_fmp_call(monkeypatch, bad):
    from fastapi import HTTPException

    fake = _FakeFMP(answer=[])
    _use(monkeypatch, fake)
    with pytest.raises(HTTPException) as info:
        await stocks.get_chart_events(bad)
    assert info.value.status_code == 422
    assert fake.calls == 0


def test_the_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(chart_events_service, "CHART_EVENTS_MAX_ENTRIES", 3)
    fake = _FakeFMP(answer=[])

    async def run():
        for sym in ("A", "B", "C", "D", "E"):
            await chart_events_service.get_earnings_dates(fake, sym)

    asyncio.run(run())
    assert len(chart_events_service._cache) == 3
    assert {k[1] for k in chart_events_service._cache} == {"C", "D", "E"}
