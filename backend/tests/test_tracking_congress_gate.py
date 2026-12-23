"""GET /tracking/assets withholds Congress trades below Pro (ENT-1, 2026-12-21).

Owner decision 2026-09-17 (`entitlements.CONGRESS_HOLDERS_UNLOCKED_TIERS`): "Congress is for
the paid plan only (Pro and Max)". The Tracking tab's "Whales Bought / Sold" cards still served
every Congress bucket on a Free watchlist: the member as `lead_whale_name` / `lead_whale_id`, the
STOCK Act range as the item amount, and a card total and sentence that summed it in. The same
account saw Holders > Congress locked. `tracking_congress_gate.gate_congress_trades` now runs on
the way OUT of the route, after every cache layer.

Pinned here:
  * a locked plan (free, None, "", an unknown tier, "max", no tier key) gets no `is_congress`
    item and no member's name or id ANYWHERE in the body; Pro and Max get the build untouched;
  * the feed is cached per user and shared by in-flight joiners, so a plan change inside the TTL
    takes effect on the next request, both ways, and the cached feed is never mutated;
  * an alert left with no item is dropped; a mixed alert keeps its 13F items with the total and
    sentence the BUILDER writes for those items alone (exact, no range dash);
  * the gate sits inside the route's `try` (a failure answers an error, never the ungated feed),
    and every route that serves the feed calls it.

Inline fakes only: no network, Supabase or FMP. The whale cards come from the REAL
`_get_whale_trade_alerts` over a fake `whale_trades` read; the builder stays ungated
(`tests/test_tracking_alert_rollups.py`).
Run: cd backend && ./venv/bin/python -m pytest tests/test_tracking_congress_gate.py -q
"""
from __future__ import annotations

import ast
import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

import app.services.tracking_service as ts
from app.api.v1.endpoints import tracking as tracking_ep
from app.core.security import rate_limiter
from app.dependencies import get_current_user
from app.main import app
from app.schemas.tracking import (
    AlertResponse,
    TrackedAssetResponse,
    TrackingFeedResponse,
    WhaleTradeItemResponse,
)
from app.services.tracking_congress_gate import gate_congress_trades
from app.services.tracking_service import TrackingService

_BACKEND = Path(__file__).resolve().parents[1]

# Distinctive names, so "absent from the body" cannot pass on a substring of something else.
_REP = ("rep-quill-1", "Quill Featherstone")
_SEN = ("sen-orla-2", "Orla Brightwater")
_MEMBER_MARKERS = [_REP[0], _REP[1], _SEN[0], _SEN[1]]
_CITADEL = ("inst-citadel", "Citadel Advisors")
_BRIDGEWATER = ("inst-bridgewater", "Bridgewater Associates")
_EN_DASH = "\u2013"   # the range dash ("$1K – $15K"); the sentence's "—" is an EM dash

_LOCKED_TIERS = [
    "free", "FREE", None, "", "   ", "gold", "max", "pro_plus", 1,
]
_PAID_TIERS = ["pro", "premium", " PRO ", "Premium"]


# ── fakes ────────────────────────────────────────────────────────────────────

class _WhaleTable:
    def __init__(self, rows):
        self._rows = rows

    def select(self, *a, **k): return self
    def eq(self, *a, **k): return self
    def in_(self, *a, **k): return self
    def gte(self, *a, **k): return self
    def order(self, *a, **k): return self
    def limit(self, *a, **k): return self
    def range(self, *a, **k): return self

    def execute(self):
        class _R:
            pass
        r = _R()
        r.data = list(self._rows)
        return r


class _WhaleSupabase:
    def __init__(self, rows):
        self._rows = rows

    def table(self, name):
        return _WhaleTable(self._rows if name == "whale_trades" else [])


def _row(ticker: str, action: str, amount: float, amount_range: Optional[str],
         whale: tuple) -> Dict[str, Any]:
    """A stored `whale_trades` row as PostgREST returns it, news this week."""
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(days=2)).strftime("%Y-%m-%d")
    whale_id, name = whale
    return {
        "id": f"{whale_id}:{ticker}:{action}",
        "ticker": ticker, "company_name": f"{ticker} Corp", "action": action,
        "amount": amount, "amount_range": amount_range,
        "date": recent, "disclosure_date": recent if amount_range else None,
        "created_at": now.isoformat(),
        "whale_id": whale_id, "trade_group_id": f"g-{whale_id}",
        "whales": {"name": name, "avatar_url": None, "firm_name": None},
        "whale_trade_groups": None,
    }


# A Free watchlist of four tickers. CRM carries a 13F buy AND a Congress buy (two items);
# NVDA is a Congress-only buy; AAPL a 13F buy; TSLA a Congress-only SALE (its own card).
_MIXED = [
    _row("CRM", "BOUGHT", 2_000_000_000.0, None, _CITADEL),
    _row("CRM", "BOUGHT", 8_000.0, "$1,001 - $15,000", _REP),
    _row("NVDA", "BOUGHT", 32_500.0, "$15,001 - $50,000", _SEN),
    _row("AAPL", "BOUGHT", 350_000_000.0, None, _BRIDGEWATER),
    _row("TSLA", "SOLD", 75_000.0, "$50,001 - $100,000", _REP),
]
_TICKERS = ["CRM", "NVDA", "AAPL", "TSLA"]

# Two alerts that are not whale cards: they must pass through as the SAME objects.
_EARNINGS = AlertResponse(type="earnings", title="Earnings", description="AAPL reports Thu.",
                          ticker="AAPL")
_INSIDER = AlertResponse(type="insider_transaction", title="Insider Sold",
                         description="AAPL this week — totaling $1.2M.", action="sold",
                         total_amount="$1.2M", time_window_label="this week")


async def _whale_alerts(monkeypatch, rows, tickers) -> List[AlertResponse]:
    """The REAL builder's whale cards over a fake `whale_trades` read."""
    monkeypatch.setattr(ts, "get_supabase", lambda: _WhaleSupabase(rows))
    return await TrackingService()._get_whale_trade_alerts(tickers)


async def _feed(monkeypatch, rows=_MIXED, tickers=_TICKERS) -> TrackingFeedResponse:
    whale = await _whale_alerts(monkeypatch, rows, tickers)
    return TrackingFeedResponse(alerts=[_EARNINGS, *whale, _INSIDER])


class _Build:
    """Stands in for `_build_tracking_feed`: hands out ONE prebuilt feed and caches it the way
    the real build does on success, so later calls are genuine `_feed_cache` hits. A callable
    instance on the class is not a descriptor: it is called as (user_id, generation=...)."""

    def __init__(self, feed: TrackingFeedResponse, *, hold: bool = False):
        self.feed = feed
        self.entries = 0
        self.release = asyncio.Event()
        if not hold:
            self.release.set()

    async def __call__(self, user_id, **kwargs):
        self.entries += 1
        await self.release.wait()
        ts._feed_cache_set(user_id, self.feed, generation=kwargs.get("generation"))
        return self.feed


async def _route(user: dict):
    """The real route handler: real `get_tracking_feed` (cache → join → build), real gate."""
    return await tracking_ep.get_tracking_assets(user=user)


def _items(feed: TrackingFeedResponse) -> List[WhaleTradeItemResponse]:
    return [
        it
        for alert in [*feed.alerts, *feed.recent_earnings_alerts]
        for it in (alert.whale_trade_items or [])
    ]


def _congress_items(feed: TrackingFeedResponse) -> List[WhaleTradeItemResponse]:
    return [it for it in _items(feed) if it.is_congress]


def _assert_no_congress(feed: TrackingFeedResponse) -> None:
    assert isinstance(feed, TrackingFeedResponse), feed
    assert _congress_items(feed) == []
    body = feed.model_dump_json()
    for marker in _MEMBER_MARKERS:
        assert marker not in body, f"{marker!r} reached a locked plan"
    assert _EN_DASH not in body, "a STOCK Act range reached a locked plan"
    for alert in feed.alerts:
        # The Congress-only tickers were named in the cards' sentences before the gate.
        assert "NVDA" not in alert.description and "TSLA" not in alert.description


def _by_title(feed: TrackingFeedResponse) -> Dict[str, AlertResponse]:
    return {a.title: a for a in feed.alerts}


@pytest.fixture(autouse=True)
def _clean_caches():
    ts._feed_cache.clear()
    ts._feed_inflight.clear()
    ts._feed_inflight_generation.clear()
    yield
    ts._feed_cache.clear()
    ts._feed_inflight.clear()
    ts._feed_inflight_generation.clear()


# ── the builder's own output, so the gate is proved against what really ships ──────────

@pytest.mark.asyncio
async def test_the_ungated_build_carries_the_member_which_is_the_leak(monkeypatch):
    """Control: without this, every "absent" assertion below could pass on a fixture that
    never held a Congress item."""
    feed = await _feed(monkeypatch)
    names = {it.lead_whale_name for it in _congress_items(feed)}
    assert names == {_REP[1], _SEN[1]}
    assert set(_by_title(feed)) == {"Earnings", "Whales Bought", "Whales Sold", "Insider Sold"}
    assert _EN_DASH in _by_title(feed)["Whales Bought"].total_amount


# ── through the route: the plan matrix ──────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("tier", _LOCKED_TIERS)
async def test_a_locked_plan_gets_no_congress_item_and_no_member_anywhere(monkeypatch, tier):
    feed = await _feed(monkeypatch)
    monkeypatch.setattr(TrackingService, "_build_tracking_feed", _Build(feed))

    out = await _route({"id": "u-locked", "tier": tier})

    _assert_no_congress(out)
    cards = _by_title(out)
    # TSLA's card held only a Congress sale: dropped, not served empty.
    assert "Whales Sold" not in cards
    bought = cards["Whales Bought"]
    assert [(it.ticker, it.lead_whale_name) for it in bought.whale_trade_items] == [
        ("CRM", _CITADEL[1]), ("AAPL", _BRIDGEWATER[1]),
    ]
    # Everything else is the cached feed's own objects, in the built order.
    assert [a.title for a in out.alerts] == ["Earnings", "Whales Bought", "Insider Sold"]
    assert out.alerts[0] is feed.alerts[0] and out.alerts[-1] is feed.alerts[-1]
    # Still a valid response for the shipped decoder.
    TrackingFeedResponse.model_validate(json.loads(out.model_dump_json()))


@pytest.mark.asyncio
async def test_an_identity_with_no_tier_key_is_locked(monkeypatch):
    feed = await _feed(monkeypatch)
    monkeypatch.setattr(TrackingService, "_build_tracking_feed", _Build(feed))
    _assert_no_congress(await _route({"id": "u-no-key"}))


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", _PAID_TIERS)
async def test_a_paid_plan_gets_the_build_untouched(monkeypatch, tier):
    feed = await _feed(monkeypatch)
    monkeypatch.setattr(TrackingService, "_build_tracking_feed", _Build(feed))

    out = await _route({"id": "u-paid", "tier": tier})

    assert out is feed
    assert {it.lead_whale_name for it in _congress_items(out)} == {_REP[1], _SEN[1]}
    assert "Whales Sold" in _by_title(out)


# ── the caches: a plan change inside the TTL, both ways, and no mutation ─────────

@pytest.mark.asyncio
async def test_free_then_pro_inside_the_ttl_shares_one_unmutated_feed(monkeypatch):
    feed = await _feed(monkeypatch)
    build = _Build(feed)
    monkeypatch.setattr(TrackingService, "_build_tracking_feed", build)
    before = feed.model_dump_json()

    free = await _route({"id": "u-up", "tier": "free"})
    pro = await _route({"id": "u-up", "tier": "pro"})       # upgraded inside the 30 s TTL
    free_again = await _route({"id": "u-up", "tier": "free"})

    assert build.entries == 1, "the later calls must be cache hits on the same feed"
    assert ts._feed_cache_get("u-up") is feed
    _assert_no_congress(free)
    _assert_no_congress(free_again)
    assert pro is feed and len(_congress_items(pro)) == 3
    assert feed.model_dump_json() == before, "the gate mutated the cached feed"


@pytest.mark.asyncio
async def test_pro_then_free_inside_the_ttl_is_never_stuck_on_the_paid_feed(monkeypatch):
    feed = await _feed(monkeypatch)
    build = _Build(feed)
    monkeypatch.setattr(TrackingService, "_build_tracking_feed", build)
    before = feed.model_dump_json()

    pro = await _route({"id": "u-down", "tier": "premium"})
    free = await _route({"id": "u-down", "tier": "free"})   # downgraded inside the TTL
    pro_again = await _route({"id": "u-down", "tier": "premium"})

    assert build.entries == 1
    assert pro is feed and pro_again is feed
    _assert_no_congress(free)
    assert len(_congress_items(pro_again)) == 3
    assert feed.model_dump_json() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("leader, joiner", [("free", "pro"), ("pro", "free")])
async def test_an_in_flight_joiner_is_gated_by_its_own_plan(monkeypatch, leader, joiner):
    """Two clients on one account, one request each, while ONE build runs: both receive the
    leader's object, and each answer follows its own caller's plan."""
    feed = await _feed(monkeypatch)
    build = _Build(feed, hold=True)
    monkeypatch.setattr(TrackingService, "_build_tracking_feed", build)
    before = feed.model_dump_json()

    first = asyncio.create_task(_route({"id": "u-join", "tier": leader}))
    second = asyncio.create_task(_route({"id": "u-join", "tier": joiner}))
    await asyncio.sleep(0)
    assert build.entries == 1, "the second request must join, not build"
    build.release.set()
    out = dict(zip((leader, joiner), await asyncio.gather(first, second)))

    assert out["pro"] is feed and len(_congress_items(out["pro"])) == 3
    _assert_no_congress(out["free"])
    assert feed.model_dump_json() == before


# ── what is withheld, and what the card says afterwards ──────────────────────────

@pytest.mark.asyncio
async def test_a_congress_only_feed_loses_both_cards_and_keeps_the_rest(monkeypatch):
    rows = [
        _row("NVDA", "BOUGHT", 32_500.0, "$15,001 - $50,000", _SEN),
        _row("TSLA", "SOLD", 75_000.0, "$50,001 - $100,000", _REP),
    ]
    feed = await _feed(monkeypatch, rows, ["NVDA", "TSLA"])
    assert {"Whales Bought", "Whales Sold"} <= set(_by_title(feed))   # control

    out = gate_congress_trades(feed, "free", user_id="u-only")

    assert [a.title for a in out.alerts] == ["Earnings", "Insider Sold"]
    _assert_no_congress(out)


# Each scenario: the rows on a Free watchlist, and the 13F rows among them. The gated card must
# equal, field for field, the card the BUILDER writes from the 13F rows alone.
_PARITY = {
    "same_ticker": [
        _row("CRM", "BOUGHT", 2_000_000_000.0, None, _CITADEL),
        _row("CRM", "BOUGHT", 8_000.0, "$1,001 - $15,000", _REP),
    ],
    "mixed": _MIXED,
    # Five 13F tickers under the sentence's four-name cut, behind three Congress buys whose
    # midpoints sort FIRST: the "and N more" tail must be recounted, not inherited.
    "truncated_sentence": [
        _row("AMD", "BOUGHT", 3_000_000.0, "$1,000,001 - $5,000,000", _SEN),
        _row("NVDA", "BOUGHT", 3_000_000.0, "$1,000,001 - $5,000,000", _REP),
        _row("TSLA", "BOUGHT", 750_000.0, "$500,001 - $1,000,000", _SEN),
        _row("KO", "BOUGHT", 40_000.0, None, _CITADEL),
        _row("PEP", "BOUGHT", 30_000.0, None, _CITADEL),
        _row("MCD", "BOUGHT", 20_000.0, None, _BRIDGEWATER),
        _row("WMT", "BOUGHT", 10_000.0, None, _BRIDGEWATER),
        _row("COST", "BOUGHT", 5_000.0, None, _CITADEL),
    ],
    # A sale card: 13F and Congress sales on one ticker plus a Congress-only ticker.
    "sold": [
        _row("CRM", "SOLD", 125_000_000.0, None, _CITADEL),
        _row("CRM", "SOLD", 75_000.0, "$50,001 - $100,000", _REP),
        _row("NVDA", "SOLD", 32_500.0, "$15,001 - $50,000", _SEN),
    ],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", sorted(_PARITY))
async def test_a_mixed_card_keeps_its_13f_items_with_the_builders_exact_total(monkeypatch,
                                                                              scenario):
    rows = _PARITY[scenario]
    tickers = sorted({r["ticker"] for r in rows})
    institutional = [r for r in rows if not r["amount_range"]]

    expected = {a.title: a for a in await _whale_alerts(monkeypatch, institutional, tickers)}
    built = await _feed(monkeypatch, rows, tickers)
    out = gate_congress_trades(built, "free", user_id="u-parity")

    gated = {a.title: a for a in out.alerts if a.type == "whale_trade"}
    assert set(gated) == set(expected)
    for title, card in gated.items():
        assert card.model_dump() == expected[title].model_dump(), title
        assert _EN_DASH not in card.total_amount and _EN_DASH not in card.description
        assert not card.total_amount.startswith("~") and not card.total_amount.endswith("+")
        # Largest first, kept from the build.
        amounts = [it.raw_amount for it in card.whale_trade_items]
        assert amounts == sorted(amounts, reverse=True)
    _assert_no_congress(out)


def test_the_truncated_sentence_is_recounted_from_what_is_left():
    """The tail itself, independent of the builder: five 13F tickers → "and 1 more"."""
    items = [
        WhaleTradeItemResponse(ticker=t, company_name=t, whale_count=1, amount="$1K",
                               raw_amount=float(n), is_congress=congress,
                               lead_whale_name=_REP[1] if congress else _CITADEL[1])
        for t, n, congress in [("AMD", 9e6, True), ("KO", 5e6, False), ("PEP", 4e6, False),
                               ("MCD", 3e6, False), ("WMT", 2e6, False), ("COST", 1e6, False)]
    ]
    card = AlertResponse(type="whale_trade", title="Whales Bought", description="stale",
                         action="bought", total_amount="stale", time_window_label="this week",
                         whale_trade_items=items)
    out = gate_congress_trades(TrackingFeedResponse(alerts=[card]), "free")
    assert out.alerts[0].description == (
        "KO, PEP, MCD, WMT and 1 more this week — totaling $15.0M."
    )
    assert out.alerts[0].total_amount == "$15.0M"


# ── the gate as a unit ──────────────────────────────────────────────────────────

def _congress_item(ticker="NVDA"):
    return WhaleTradeItemResponse(
        ticker=ticker, company_name=ticker, whale_count=1, amount="$1K – $15K",
        raw_amount=8_000.0, raw_amount_low=1_001.0, raw_amount_high=15_000.0,
        is_congress=True, lead_whale_id=_REP[0], lead_whale_name=_REP[1],
    )


def _f13_item(ticker="CRM"):
    return WhaleTradeItemResponse(
        ticker=ticker, company_name=ticker, whale_count=1, amount="$2.00B",
        raw_amount=2e9, raw_amount_low=2e9, raw_amount_high=2e9,
        lead_whale_id=_CITADEL[0], lead_whale_name=_CITADEL[1],
    )


def test_a_feed_with_no_congress_item_is_returned_as_is():
    feed = TrackingFeedResponse(alerts=[
        _EARNINGS,
        AlertResponse(type="whale_trade", title="Whales Bought", description="CRM",
                      whale_trade_items=[_f13_item()]),
    ])
    assert gate_congress_trades(feed, "free") is feed


def test_recent_earnings_alerts_are_gated_too():
    """Same `AlertResponse` shape: a whale card there must not be a side door."""
    card = AlertResponse(type="whale_trade", title="Whales Bought", description="old",
                         time_window_label="this week",
                         whale_trade_items=[_congress_item(), _f13_item()])
    feed = TrackingFeedResponse(recent_earnings_alerts=[card])
    out = gate_congress_trades(feed, None)
    _assert_no_congress(out)
    assert [it.ticker for it in out.recent_earnings_alerts[0].whale_trade_items] == ["CRM"]
    assert len(feed.recent_earnings_alerts[0].whale_trade_items) == 2   # not mutated


def test_every_other_feed_field_rides_through_the_gate_unchanged():
    """The gate rewrites the two alert lists and nothing else. A rebuilt feed would reset each
    other field to its default: `complete` back to True (the app would stop re-asking a feed
    that answered at its time budget), `overnight_enabled` to False, the watchlist rows to []."""
    card = AlertResponse(type="whale_trade", title="Whales Bought", description="old",
                         time_window_label="this week",
                         whale_trade_items=[_congress_item(), _f13_item()])
    feed = TrackingFeedResponse(
        assets=[TrackedAssetResponse(ticker="CRM", company_name="Salesforce", price=310.5)],
        alerts=[card], overnight_enabled=True, complete=False,
    )
    out = gate_congress_trades(feed, "free")
    _assert_no_congress(out)
    assert out is not feed
    assert (out.complete, out.overnight_enabled) == (False, True)
    assert out.assets == feed.assets and out.assets[0].ticker == "CRM"
    # Every field, not a hand-written list: a field added later is carried too.
    rewritten = {"alerts", "recent_earnings_alerts"}
    for field in TrackingFeedResponse.model_fields:
        if field not in rewritten:
            assert getattr(out, field) == getattr(feed, field), field
    assert (feed.complete, len(feed.alerts[0].whale_trade_items)) == (False, 2)  # not mutated


def test_another_alert_type_with_a_congress_item_is_dropped_whole(caplog):
    """No builder puts whale items on another type today; if one does, its sentence cannot be
    restated, so the gate drops the alert (and says so) rather than guess."""
    odd = AlertResponse(type="smart_money", title="Smart money", description="NVDA by a member",
                        whale_trade_items=[_congress_item(), _f13_item()])
    feed = TrackingFeedResponse(alerts=[_EARNINGS, odd])
    with caplog.at_level(logging.WARNING, logger="app.services.tracking_congress_gate"):
        out = gate_congress_trades(feed, "free", user_id="u-odd")
    assert out.alerts == [_EARNINGS]
    assert any("smart_money" in r.getMessage() and "u-odd" in r.getMessage()
               for r in caplog.records if r.levelno == logging.WARNING)


@pytest.mark.parametrize("bad", [None, {}, {"alerts": []}, "feed"])
def test_an_unknown_shape_fails_closed(bad):
    with pytest.raises(TypeError):
        gate_congress_trades(bad, "free")


@pytest.mark.asyncio
async def test_a_gate_failure_answers_an_error_never_the_ungated_feed(monkeypatch):
    feed = await _feed(monkeypatch)
    monkeypatch.setattr(TrackingService, "_build_tracking_feed", _Build(feed))

    def _boom(*_a, **_k):
        raise RuntimeError("gate exploded")

    monkeypatch.setattr(tracking_ep, "gate_congress_trades", _boom)
    out = await _route({"id": "u-boom", "tier": "free"})

    assert isinstance(out, JSONResponse), "the ungated feed (or a raise) escaped the route"
    assert out.status_code >= 500
    body = bytes(out.body).decode()
    for marker in _MEMBER_MARKERS:
        assert marker not in body
    assert set(json.loads(body)) >= {"error_code", "message", "user_message"}


# ── every route that serves the feed applies the gate ───────────────────────────

_FEED_MODELS = {"TrackingFeedResponse", "AlertResponse", "EarningsAlertResponse",
                "WhaleTradeItemResponse"}
_FEED_READS = {"get_tracking_feed", "_build_tracking_feed", "_get_whale_trade_alerts"}


def _call_name(node: Any) -> Optional[str]:
    if isinstance(node, ast.Await):
        node = node.value
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)


def _serves_the_feed(fn: ast.AST) -> bool:
    """A route whose response model names a feed model, or a function reading the feed."""
    for deco in getattr(fn, "decorator_list", []):
        for kw in getattr(deco, "keywords", []):
            if kw.arg == "response_model" and any(
                isinstance(n, ast.Name) and n.id in _FEED_MODELS for n in ast.walk(kw.value)
            ):
                return True
    return any(_call_name(n) in _FEED_READS for n in ast.walk(fn))


def test_every_route_serving_the_feed_returns_it_through_the_gate():
    """AST, so comments and the docstring (which name the gate) cannot satisfy it. A new route
    that serves the feed must be gated and added here; a route that returns the feed any other
    way than `return gate_congress_trades(...)` fails."""
    served = {}
    for path in sorted((_BACKEND / "app" / "api").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and _serves_the_feed(fn):
                served[f"{path.relative_to(_BACKEND)}::{fn.name}"] = fn
    assert set(served) == {"app/api/v1/endpoints/tracking.py::get_tracking_assets"}

    returns = [n for n in ast.walk(served.popitem()[1]) if isinstance(n, ast.Return)]
    names = [_call_name(r.value) for r in returns]
    assert "gate_congress_trades" in names
    assert set(names) <= {"gate_congress_trades", "error_response_from_exception"}, names


# ── over the wire (FastAPI serialises the gated copy against the response model) ──

@pytest.fixture
def client():
    rate_limiter.clear()
    logging.disable(logging.CRITICAL)
    try:
        yield TestClient(app)   # no context manager: the lifespan reaches Supabase
    finally:
        logging.disable(logging.NOTSET)
        app.dependency_overrides.pop(get_current_user, None)
        rate_limiter.clear()


@pytest.mark.parametrize("tier, unlocked", [
    ("free", False), (None, False), ("", False), ("gold", False),
    ("pro", True), ("premium", True),
])
def test_the_wire_body_follows_the_callers_plan(client, monkeypatch, tier, unlocked):
    feed = asyncio.run(_feed(monkeypatch))
    monkeypatch.setattr(TrackingService, "_build_tracking_feed", _Build(feed))
    app.dependency_overrides[get_current_user] = lambda: {"id": "u-wire", "tier": tier}

    r = client.get("/api/v1/tracking/assets")

    assert r.status_code == 200, r.text
    for marker in _MEMBER_MARKERS:
        assert (marker in r.text) is unlocked, marker
    items = [it for a in r.json()["alerts"] for it in (a.get("whale_trade_items") or [])]
    assert any(it["is_congress"] for it in items) is unlocked
    assert [it["ticker"] for it in items if not it["is_congress"]] == ["CRM", "AAPL"]
