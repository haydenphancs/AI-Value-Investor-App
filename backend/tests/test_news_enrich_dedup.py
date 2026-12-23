"""
Concurrent-batch dedup for the PAID news-enrichment path.

`enrich_articles` skips rows already marked `ai_processed`, but that check races:
two users opening the same un-enriched ticker both read `ai_processed=false`
before either writes, so both fire the (expensive) `gemini-2.5-flash` batch for
the SAME article ids. The `_enrich_inflight` dedup collapses concurrent identical
batches onto ONE Gemini call.

These tests exercise the dedup wrapper directly by counting invocations of
`_enrich_articles_uncached` (the method that would call Gemini) — no network, no
Supabase.
"""

from __future__ import annotations

import asyncio

import pytest

from app.services.news_cache_service import NewsCacheService


class _CountingService(NewsCacheService):
    """NewsCacheService with the real dedup wrapper but a counted, no-network
    inner method. Bypasses __init__ so no clients are constructed."""

    def __init__(self, *, fail_times: int = 0, delay: float = 0.02):
        self._enrich_inflight = {}
        self.calls = 0
        self._fail_times = fail_times
        self._delay = delay
        #: The id list each paid call was asked for, in call order.
        self.batches = []

    async def _enrich_articles_uncached(self, ticker, article_ids):
        self.calls += 1
        my_call = self.calls
        self.batches.append(list(article_ids))
        # Hold the batch open long enough for a concurrent caller to join.
        await asyncio.sleep(self._delay)
        if my_call <= self._fail_times:
            raise RuntimeError(f"boom #{my_call}")
        return [{"id": i, "ticker": ticker, "call": my_call} for i in article_ids]


@pytest.mark.asyncio
async def test_concurrent_identical_batches_call_gemini_once():
    svc = _CountingService()
    ids = ["c", "a", "b"]
    r1, r2, r3 = await asyncio.gather(
        svc.enrich_articles("AAPL", ids),
        svc.enrich_articles("AAPL", ids),
        svc.enrich_articles("AAPL", ids),
    )
    # One paid batch for three concurrent identical requests.
    assert svc.calls == 1
    # Every joiner gets the leader's result.
    assert r1 == r2 == r3
    assert r1[0]["call"] == 1


@pytest.mark.asyncio
async def test_id_order_does_not_matter_for_dedup():
    svc = _CountingService()
    # Same set, different order + a duplicate id → same batch → one call.
    r1, r2 = await asyncio.gather(
        svc.enrich_articles("AAPL", ["a", "b", "c"]),
        svc.enrich_articles("AAPL", ["c", "b", "a", "a"]),
    )
    assert svc.calls == 1
    assert r1 == r2


@pytest.mark.asyncio
async def test_different_batches_are_not_deduped():
    svc = _CountingService()
    await asyncio.gather(
        svc.enrich_articles("AAPL", ["a", "b"]),
        svc.enrich_articles("AAPL", ["c", "d"]),   # different ids
        svc.enrich_articles("MSFT", ["a", "b"]),   # different ticker
    )
    assert svc.calls == 3


@pytest.mark.asyncio
async def test_inflight_key_is_released_so_later_calls_rerun():
    svc = _CountingService()
    await svc.enrich_articles("AAPL", ["a", "b"])
    assert svc._enrich_inflight == {}   # cleaned up
    await svc.enrich_articles("AAPL", ["a", "b"])
    # A fresh call after completion must re-run (the batch may have new articles
    # next time); the future must not be cached forever.
    assert svc.calls == 2


@pytest.mark.asyncio
async def test_a_joiner_retries_when_the_leader_fails():
    # Leader raises; the joiner must NOT inherit the leader's exception — it
    # falls through and tries once itself.
    svc = _CountingService(fail_times=1)
    results = await asyncio.gather(
        svc.enrich_articles("AAPL", ["a", "b"]),
        svc.enrich_articles("AAPL", ["a", "b"]),
        return_exceptions=True,
    )
    # First (leader) attempt fails, joiner falls through → a second attempt.
    assert svc.calls == 2
    # At least one caller ends up with a real result rather than the error.
    successes = [r for r in results if not isinstance(r, Exception)]
    assert successes, results
    assert svc._enrich_inflight == {}


@pytest.mark.asyncio
async def test_empty_ids_short_circuit_without_touching_inflight():
    svc = _CountingService()
    assert await svc.enrich_articles("AAPL", []) == []
    assert svc.calls == 0
    assert svc._enrich_inflight == {}


# ── Per-ARTICLE dedup (2026-12-21, finding overlapping-enrich-batches-double-bill) ──
#
# The exact-batch key above misses OVERLAPPING batches: the sweeper's 20-row window and a
# person's 3-row scroll window over the same feed both read `ai_processed = false` and both
# paid for the overlap. Each row is now claimed by one request at a time.


@pytest.mark.asyncio
async def test_overlapping_batches_bill_each_row_once():
    svc = _CountingService(delay=0.05)
    window = asyncio.create_task(svc.enrich_articles("AAPL", ["a", "b", "c"]))
    await asyncio.sleep(0.01)
    tap = await svc.enrich_articles("AAPL", ["b", "c", "d"])
    first = await window
    assert svc.batches == [["a", "b", "c"], ["d"]], "b and c were billed twice"
    # The tap's answer is in ITS request order, b and c from the window's call.
    assert [(r["id"], r["call"]) for r in tap] == [("b", 1), ("c", 1), ("d", 2)]
    assert [r["id"] for r in first] == ["a", "b", "c"]
    assert svc._enrich_row_inflight() == {}


@pytest.mark.asyncio
async def test_a_request_whose_rows_are_all_held_makes_no_call_of_its_own():
    svc = _CountingService(delay=0.05)
    window = asyncio.create_task(svc.enrich_articles("AAPL", [str(i) for i in range(20)]))
    await asyncio.sleep(0.01)
    tap = await svc.enrich_articles("AAPL", ["3"])
    await window
    assert svc.calls == 1
    assert [r["id"] for r in tap] == ["3"]


@pytest.mark.asyncio
async def test_a_waiter_whose_holder_fails_tries_the_row_once_itself():
    svc = _CountingService(fail_times=1, delay=0.05)
    window = asyncio.create_task(svc.enrich_articles("AAPL", ["a", "b", "c"]))
    await asyncio.sleep(0.01)
    tap = await svc.enrich_articles("AAPL", ["b"])
    with pytest.raises(RuntimeError, match="boom #1"):
        await window
    assert svc.batches == [["a", "b", "c"], ["b"]]
    assert [(r["id"], r["call"]) for r in tap] == [("b", 2)]
    assert svc._enrich_row_inflight() == {}


@pytest.mark.asyncio
async def test_a_cancelled_holder_hands_its_waiters_a_normal_error_not_a_cancel():
    svc = _CountingService(delay=0.2)
    window = asyncio.create_task(svc.enrich_articles("AAPL", ["a", "b"]))
    await asyncio.sleep(0.01)
    tap = asyncio.create_task(svc.enrich_articles("AAPL", ["b"]))
    await asyncio.sleep(0.01)
    window.cancel()                     # e.g. the sweeper cancelled on a deploy
    result = await tap                  # never a CancelledError leaking into the waiter
    assert [r["id"] for r in result] == ["b"]
    assert svc.batches == [["a", "b"], ["b"]]
    assert svc._enrich_row_inflight() == {}


class _FailsOnB(_CountingService):
    """Every paid call that includes row "b" fails (a row the model is down for)."""

    async def _enrich_articles_uncached(self, ticker, article_ids):
        self.calls += 1
        my_call = self.calls
        self.batches.append(list(article_ids))
        await asyncio.sleep(self._delay)
        if "b" in article_ids:
            raise RuntimeError(f"boom on b, call #{my_call}")
        return [{"id": i, "ticker": ticker, "call": my_call} for i in article_ids]


@pytest.mark.asyncio
async def test_a_failed_retry_costs_only_that_row_and_never_the_rows_already_held():
    svc = _FailsOnB(delay=0.05)
    window = asyncio.create_task(svc.enrich_articles("AAPL", ["a", "b"]))
    await asyncio.sleep(0.01)
    tap = await svc.enrich_articles("AAPL", ["b", "x"])
    with pytest.raises(RuntimeError, match="call #1"):
        await window
    # x paid once (call 2); b: the window failed, the tap retried it once (call 3), failed.
    assert svc.batches == [["a", "b"], ["x"], ["b"]]
    assert [r["id"] for r in tap] == ["x"], "the tap lost the row it already had"
    assert svc._enrich_row_inflight() == {}


@pytest.mark.asyncio
async def test_a_row_whose_holders_fail_twice_is_left_out_and_logged(caplog):
    svc = _FailsOnB(delay=0.05)
    window = asyncio.create_task(svc.enrich_articles("AAPL", ["a", "b"]))
    await asyncio.sleep(0.01)
    retrier = asyncio.create_task(svc.enrich_articles("AAPL", ["b"]))
    await asyncio.sleep(0.005)
    other = asyncio.create_task(svc.enrich_articles("AAPL", ["b", "y"]))
    results = await asyncio.gather(window, retrier, other, return_exceptions=True)
    assert isinstance(results[0], RuntimeError) and isinstance(results[1], RuntimeError)
    # `other` waited on b twice (window, then the retrier) and both failed: b is left out,
    # y is served, and b was never billed by `other` itself.
    assert [r["id"] for r in results[2]] == ["y"]
    assert sum(1 for batch in svc.batches if "b" in batch) == 2
    assert "left out of this answer" in caplog.text
    assert svc._enrich_row_inflight() == {}


@pytest.mark.asyncio
async def test_duplicate_ids_in_one_request_are_claimed_once():
    svc = _CountingService(delay=0.05)
    window = asyncio.create_task(svc.enrich_articles("AAPL", ["a", "b"]))
    await asyncio.sleep(0.01)
    tap = await svc.enrich_articles("AAPL", ["c", "b", "c"])
    await window
    assert svc.batches == [["a", "b"], ["c"]]
    assert [r["id"] for r in tap] == ["c", "b"]
