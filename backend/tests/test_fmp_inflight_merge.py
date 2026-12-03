"""FMP in-flight request merging (`FMPClient._make_request` → `_merged_request`).

A cold stock-detail open fired ~89 FMP calls with many byte-identical copies (profile ×13,
historical-price-eod/full ×10 for one ORCL open, 2026-12-03). Identical GETs in flight at the
same moment now share ONE HTTP call. What must hold:

* one upstream call per identical concurrent request, and NO memo across sequential ones;
* every caller gets its OWN copy (callers mutate FMP's answer in place), a lone caller the
  original with no copy cost;
* the licence check runs for every caller before any join;
* a failure reaches every caller, is never kept, and `request_failures` moves per caller;
* a caller that gives up never cancels the request for the others, and nothing hangs —
  not on a cancelled leader, not on `close()`;
* `batch-eod` is never merged; a flight of another event loop is never joined.
"""

from __future__ import annotations

import asyncio
import gc
import logging

import httpx
import pytest

from app.integrations import fmp as fmp_mod
from app.integrations.fmp import (
    FMPClient,
    FMPNotEntitledException,
    FMPUnavailableException,
    _Flight,
    _merge_key,
)


class _FakeImpl:
    """Stands in for `_make_request_impl`: counts calls, optionally waits on a gate."""

    def __init__(self, result=None, *, exc: BaseException | None = None, gated: bool = True):
        self.calls: list[tuple[str, dict]] = []
        self.started = asyncio.Event()
        self.gate = asyncio.Event()
        if not gated:
            self.gate.set()
        self.result = result if result is not None else [{"symbol": "ORCL", "mktCap": 0}]
        self.exc = exc

    async def __call__(self, endpoint, params=None):
        self.calls.append((endpoint, params))
        self.started.set()
        await self.gate.wait()
        if self.exc is not None:
            raise self.exc
        # A fresh decode per HTTP call, like `response.json()`.
        return fmp_mod._clone_json(self.result)


def _client(impl: _FakeImpl) -> FMPClient:
    c = FMPClient()
    c._make_request_impl = impl
    return c


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


# 1 ────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_two_identical_concurrent_calls_make_one_request_and_get_separate_copies():
    impl = _FakeImpl()
    c = _client(impl)

    t1 = asyncio.create_task(c._make_request("profile", {"symbol": "ORCL"}))
    t2 = asyncio.create_task(c._make_request("profile", {"symbol": "ORCL"}))
    await _settle()
    impl.gate.set()
    r1, r2 = await asyncio.gather(t1, t2)

    assert len(impl.calls) == 1
    assert c.merged_requests == 1
    assert r1 == r2
    assert r1 is not r2
    assert r1[0] is not r2[0], "the copy must be deep: callers mutate rows in place"
    r1[0]["mktCap"] = 123
    r1.sort(key=lambda r: r["symbol"])
    assert r2[0]["mktCap"] == 0
    assert c._inflight == {}


# 2 ────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_lone_caller_gets_the_original_with_no_copy(monkeypatch):
    original = [{"symbol": "ORCL"}]

    async def impl(endpoint, params=None):
        return original

    copies = []
    real_clone = fmp_mod._clone_json
    monkeypatch.setattr(fmp_mod, "_clone_json", lambda v: copies.append(v) or real_clone(v))

    c = FMPClient()
    c._make_request_impl = impl
    result = await c._make_request("profile", {"symbol": "ORCL"})

    assert result is original
    assert copies == []
    assert c.merged_requests == 0


@pytest.mark.asyncio
async def test_exactly_one_of_three_callers_holds_the_original():
    original = [{"symbol": "ORCL"}]
    gate = asyncio.Event()

    async def impl(endpoint, params=None):
        await gate.wait()
        return original

    c = FMPClient()
    c._make_request_impl = impl
    tasks = [asyncio.create_task(c._make_request("profile", {"symbol": "ORCL"})) for _ in range(3)]
    await _settle()
    gate.set()
    results = await asyncio.gather(*tasks)

    assert sum(r is original for r in results) == 1
    assert all(r == original for r in results)
    assert len({id(r) for r in results}) == 3


# 3 ────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_key_ignores_param_order_and_apikey_but_not_values():
    assert _merge_key("profile", {"symbol": "ORCL", "limit": 5}) == _merge_key(
        "profile", {"limit": 5, "symbol": "ORCL", "apikey": "secret"}
    )
    assert _merge_key(" profile", {"flag": True}) == _merge_key("profile", {"flag": "true"})
    assert _merge_key("profile", {"symbol": "ORCL"}) != _merge_key("profile", {"symbol": "MSFT"})
    assert _merge_key("profile", {"symbol": "ORCL"}) != _merge_key("income-statement", {"symbol": "ORCL"})
    assert _merge_key("x", {"l": [1, 2]}) != _merge_key("x", {"l": "[1, 2]"}), \
        "a list must be keyed the way httpx sends it (repeated keys), not by its repr"
    assert "secret" not in str(_merge_key("profile", {"apikey": "secret"}))

    impl = _FakeImpl()
    c = _client(impl)
    p1 = {"symbol": "ORCL", "period": "annual"}
    p2 = {"period": "annual", "symbol": "ORCL"}
    p3 = {"period": "quarter", "symbol": "ORCL"}
    tasks = [asyncio.create_task(c._make_request("income-statement", p)) for p in (p1, p2, p3)]
    await _settle()
    impl.gate.set()
    await asyncio.gather(*tasks)

    assert len(impl.calls) == 2, "same params in another order merge; another value does not"
    assert p1 == {"symbol": "ORCL", "period": "annual"}, "the caller's params must not be mutated"
    assert "apikey" not in p2 and "apikey" not in p3
    for _endpoint, sent in impl.calls:
        assert sent is not p1 and sent is not p2 and sent is not p3


# 4 ────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_licence_check_runs_for_every_caller_and_a_refusal_starts_no_flight(monkeypatch):
    seen = []
    real = FMPClient._raise_if_not_entitled

    def spy(endpoint, params=None):
        seen.append((endpoint, dict(params or {})))
        real(endpoint, params)

    monkeypatch.setattr(FMPClient, "_raise_if_not_entitled", staticmethod(spy))
    impl = _FakeImpl()
    c = _client(impl)

    t1 = asyncio.create_task(c._make_request("profile", {"symbol": "ORCL"}))
    t2 = asyncio.create_task(c._make_request("profile", {"symbol": "ORCL"}))
    await _settle()
    impl.gate.set()
    await asyncio.gather(t1, t2)
    assert len(seen) == 2

    with pytest.raises(FMPNotEntitledException):
        await c._make_request("historical-price-eod/full", {"symbol": "^GSPC"})
    assert c._inflight == {}
    assert c._lead_tasks == set()
    assert len(impl.calls) == 1
    assert c.request_failures == 0, "a licence refusal is not upstream flakiness"


# 5 ────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_failure_reaches_every_caller_is_not_kept_and_counts_per_caller():
    impl = _FakeImpl(exc=FMPUnavailableException("FMP returned 503"))
    c = _client(impl)

    t1 = asyncio.create_task(c._make_request("profile", {"symbol": "ORCL"}))
    t2 = asyncio.create_task(c._make_request("profile", {"symbol": "ORCL"}))
    await _settle()
    impl.gate.set()
    results = await asyncio.gather(t1, t2, return_exceptions=True)

    assert all(isinstance(r, FMPUnavailableException) for r in results)
    assert len(impl.calls) == 1
    assert c.request_failures == 2, "callers diff request_failures around their own fetch"
    assert c._inflight == {}

    impl.exc = None
    result = await c._make_request("profile", {"symbol": "ORCL"})
    assert result == impl.result
    assert len(impl.calls) == 2, "a failure is never cached: the next caller asks again"


# 6 ────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_cancelling_the_first_caller_leaves_the_request_running_for_the_joiner(caplog):
    impl = _FakeImpl()
    c = _client(impl)

    first = asyncio.create_task(c._make_request("profile", {"symbol": "ORCL"}))
    await impl.started.wait()
    joiner = asyncio.create_task(c._make_request("profile", {"symbol": "ORCL"}))
    await _settle()

    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    impl.gate.set()

    with caplog.at_level(logging.ERROR, logger="asyncio"):
        assert await joiner == impl.result
        gc.collect()
        await _settle()
    assert len(impl.calls) == 1
    assert "never retrieved" not in caplog.text
    assert c.request_failures == 0, "a cancelled caller is not an upstream failure"


# 7 ────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_when_every_caller_gives_up_the_leader_still_finishes_and_cleans_up(caplog, fails):
    impl = _FakeImpl(exc=FMPUnavailableException("503") if fails else None)
    c = _client(impl)

    tasks = [asyncio.create_task(c._make_request("profile", {"symbol": "ORCL"})) for _ in range(2)]
    await impl.started.wait()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert len(c._lead_tasks) == 1, "the leader outlives every caller"

    impl.gate.set()
    with caplog.at_level(logging.ERROR, logger="asyncio"):
        for _ in range(20):
            if not c._lead_tasks:
                break
            await asyncio.sleep(0)
        gc.collect()
        await _settle()

    assert c._inflight == {}
    assert c._lead_tasks == set()
    assert len(impl.calls) == 1
    assert "never retrieved" not in caplog.text


# 8 ────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_batch_eod_is_never_merged():
    impl = _FakeImpl()
    c = _client(impl)

    tasks = [asyncio.create_task(c._make_request("batch-eod", {"date": "2026-12-02"})) for _ in range(2)]
    await _settle()
    impl.gate.set()
    await asyncio.gather(*tasks)

    assert len(impl.calls) == 2
    assert c.merged_requests == 0
    assert c._inflight == {}


# 9 ────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_flight_left_by_another_event_loop_is_not_joined():
    impl = _FakeImpl(gated=False)
    c = _client(impl)
    other = asyncio.new_event_loop()
    try:
        stale = _Flight(other.create_future())
    finally:
        other.close()
    key = _merge_key("profile", {"symbol": "ORCL"})
    c._inflight[key] = stale

    result = await asyncio.wait_for(c._make_request("profile", {"symbol": "ORCL"}), timeout=2)

    assert result == impl.result
    assert len(impl.calls) == 1
    assert c.merged_requests == 0
    assert c._inflight == {}, "the new flight replaced and then removed the stale one"


# 10 ───────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_caller_arriving_during_the_leaders_backoff_gets_the_retried_answer():
    """Drives the REAL `_make_request_impl` through an httpx MockTransport: 503, backoff, 200."""
    first_answer = asyncio.Event()
    calls = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if len(calls) == 1:
            first_answer.set()
            return httpx.Response(503)
        return httpx.Response(200, json=[{"symbol": "ORCL", "price": 1}])

    c = FMPClient()
    c._RETRY_BASE_DELAY = 0.2
    c._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        leader = asyncio.create_task(c._make_request("profile", {"symbol": "ORCL"}))
        await first_answer.wait()
        await _settle()                    # the leader is now in its backoff sleep
        joiner = asyncio.create_task(c._make_request("profile", {"symbol": "ORCL"}))
        r1, r2 = await asyncio.gather(leader, joiner)
    finally:
        await c.close()

    assert len(calls) == 2, "one 503 and one retry — the joiner sent nothing of its own"
    assert c.merged_requests == 1
    assert r1 == r2 == [{"symbol": "ORCL", "price": 1}]
    assert r1 is not r2


# 11 ───────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_sequential_calls_are_not_memoised():
    impl = _FakeImpl(gated=False)
    c = _client(impl)

    await c._make_request("profile", {"symbol": "ORCL"})
    await c._make_request("profile", {"symbol": "ORCL"})

    assert len(impl.calls) == 2
    assert c.merged_requests == 0


# Hardening ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_close_cancels_leaders_first_and_their_waiters_fail_typed():
    impl = _FakeImpl()
    c = _client(impl)

    t1 = asyncio.create_task(c._make_request("profile", {"symbol": "ORCL"}))
    await impl.started.wait()
    t2 = asyncio.create_task(c._make_request("profile", {"symbol": "ORCL"}))
    await _settle()

    await asyncio.wait_for(c.close(), timeout=2)
    results = await asyncio.wait_for(asyncio.gather(t1, t2, return_exceptions=True), timeout=2)

    assert all(isinstance(r, FMPUnavailableException) for r in results)
    assert c._lead_tasks == set()
    assert c._inflight == {}
    assert c.request_failures == 2


@pytest.mark.asyncio
async def test_a_leader_cancelled_before_its_first_step_does_not_strand_its_waiter():
    """`close()` in the same step a request started: the leader task never enters its body,
    so only its done callback can settle the flight. Without it the waiter hangs and the key
    stays, so every later identical request joins a dead flight."""
    impl = _FakeImpl(gated=False)
    c = _client(impl)

    waiter = asyncio.create_task(c._make_request("profile", {"symbol": "ORCL"}))
    await asyncio.sleep(0)                 # the waiter created the flight and its leader task
    assert len(c._lead_tasks) == 1
    for task in list(c._lead_tasks):
        task.cancel()                      # before the leader ever ran

    with pytest.raises(FMPUnavailableException):
        await asyncio.wait_for(waiter, timeout=2)
    await _settle()
    assert impl.calls == []
    assert c._inflight == {}
    assert c._lead_tasks == set()

    assert await c._make_request("profile", {"symbol": "ORCL"}) == impl.result


@pytest.mark.asyncio
async def test_unencodable_params_fall_back_to_an_unmerged_request(monkeypatch):
    impl = _FakeImpl(gated=False)
    c = _client(impl)

    def boom(endpoint, params):
        raise TypeError("cannot encode")

    monkeypatch.setattr(fmp_mod, "_merge_key", boom)
    result = await c._make_request("profile", {"symbol": "ORCL"})

    assert result == impl.result
    assert len(impl.calls) == 1
    assert c._inflight == {}


@pytest.mark.asyncio
async def test_a_public_method_mutating_its_result_cannot_reach_another_caller():
    """`get_company_profile` normalises the profile IN PLACE (`mktCap` alias). Two concurrent
    calls must each normalise their own copy."""
    impl = _FakeImpl(result=[{"symbol": "ORCL", "marketCap": 5}])
    c = _client(impl)

    t1 = asyncio.create_task(c.get_company_profile("ORCL"))
    t2 = asyncio.create_task(c.get_company_profile("ORCL"))
    await _settle()
    impl.gate.set()
    p1, p2 = await asyncio.gather(t1, t2)

    assert len(impl.calls) == 1
    assert p1 == p2
    assert p1 is not p2
    p1["mktCap"] = -1
    assert p2["mktCap"] == 5
