"""`NewsInsightService.get_cards(strict=True)` (2026-12-12 review of the weekly digest).

`get_cards` answers a FAILED Supabase read as "no card" (`None` per scope) — right for the
Updates tab, which renders its fallback card, wrong for the weekly digest, which would then
read the week's news and state "No news found" while the cause sat in an unread card. A strict
caller gets `InsightCardsUnavailable` instead, whoever led the in-flight read.
"""

from __future__ import annotations

import asyncio
import threading

import pytest

from app.services import news_insight_service as nis


def _svc(select):
    svc = object.__new__(nis.NewsInsightService)       # no Supabase / Gemini client
    svc._cache = {}
    svc._inflight = {}
    svc._select_cards = select
    return svc


def _boom(scopes):
    raise RuntimeError("supabase down")


@pytest.mark.asyncio
async def test_a_failed_read_is_no_card_for_the_updates_tab(caplog):
    out = await _svc(_boom).get_cards(["NVDA", "AAPL"])
    assert out == {"NVDA": None, "AAPL": None}
    assert "Insight cache read failed" in caplog.text


@pytest.mark.asyncio
async def test_a_failed_read_raises_for_a_strict_caller():
    with pytest.raises(nis.InsightCardsUnavailable):
        await _svc(_boom).get_cards(["NVDA"], strict=True)


@pytest.mark.asyncio
async def test_a_strict_read_that_works_answers_the_cards_and_caches_them():
    card = {"headline": "Nvidia slid"}
    calls = []

    def select(scopes):
        calls.append(list(scopes))
        return {"NVDA": card}

    svc = _svc(select)
    assert await svc.get_cards(["NVDA", "AAPL"], strict=True) == {"NVDA": card, "AAPL": None}
    # A Tier-1 hit needs no read, strict or not.
    assert await svc.get_cards(["NVDA"], strict=True) == {"NVDA": card}
    assert calls == [["NVDA", "AAPL"]]


@pytest.mark.asyncio
async def test_a_failed_read_caches_nothing():
    svc = _svc(_boom)
    await svc.get_cards(["NVDA"])
    assert svc._cache == {} and svc._inflight == {}


@pytest.mark.asyncio
async def test_a_strict_joiner_of_a_failed_read_raises_whoever_led_it():
    gate = threading.Event()

    def slow_boom(scopes):
        gate.wait(5)
        raise RuntimeError("supabase down")

    svc = _svc(slow_boom)
    leader = asyncio.ensure_future(svc.get_cards(["NVDA"]))            # the Updates tab
    for _ in range(20):
        await asyncio.sleep(0)
        if svc._inflight:
            break
    joiner = asyncio.ensure_future(svc.get_cards(["NVDA"], strict=True))  # the digest
    await asyncio.sleep(0)
    gate.set()
    assert await leader == {"NVDA": None}
    with pytest.raises(nis.InsightCardsUnavailable):
        await joiner


@pytest.mark.asyncio
async def test_a_strict_joiner_of_a_cancelled_leader_raises_never_reads_no_card():
    gate = threading.Event()

    def slow(scopes):
        gate.wait(5)
        return {"NVDA": {"headline": "late"}}

    svc = _svc(slow)
    leader = asyncio.ensure_future(svc.get_cards(["NVDA"]))
    for _ in range(20):
        await asyncio.sleep(0)
        if svc._inflight:
            break
    joiner = asyncio.ensure_future(svc.get_cards(["NVDA"], strict=True))
    await asyncio.sleep(0)
    leader.cancel()
    with pytest.raises(nis.InsightCardsUnavailable):
        await joiner
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await leader


def test_a_failed_answer_still_reads_as_no_card_to_every_other_caller():
    failed = nis._FailedCardRead()
    assert failed == {} and not failed and failed.get("NVDA") is None
