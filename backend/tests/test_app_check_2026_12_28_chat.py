"""The chat points of the whole-app check of 2026-12-27, server side (2026-12-28).

  C1  the list of chats names the company, fund or coin behind each one, and what people also call
      it, so the history search finds a chat by "Oracle" or "google" and not only by the words of
      its first question;
  C2  "Sources" names the data an answer was built from: one pill per data tool that DELIVERED and
      one for a price that stands in the prompt itself, the same list from both doors, on the live
      card, in `done` and in the stored history;
  C3  a fund's price card and page never print the listing's market value as the fund's size;
  C4  the credits message offers what its button opens.

No network: every collaborator is stubbed at its seam, and nothing here is shared with another file.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

import app.api.v1.endpoints.chat as chat_mod
import app.services.chat_service as cs
import app.services.etf_service as etf_mod
from app.api.error_response import _USER_MESSAGES, ErrorCode
from app.database import get_supabase
from app.dependencies import ChatRateLimit, get_chat_identity
from app.main import app
from app.schemas.chat import ChatSessionResponse, ChatSourcePill, StockChartWidget
from app.services import price_service
from app.services.agents import chat_tools as ct
from app.services.chat_service import ChatService
from app.services.chat_web_search_service import MAX_WEB_PILLS

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"


# ══ C2 — the data pills ═══════════════════════════════════════════════════════════════════════

_CHART = {"widget_type": "stock_chart", "ticker": "KO", "current_price": 81.4}
_FINANCIALS = {"ticker": "KO", "section": "summary", "currency": {"statements": "USD"},
               "growth": {"annual": ["FY2025 revenue +2.1%"]}}
_NEWS = {"ticker": "KO", "news_available": True, "article_count": 1,
         "articles": [{"headline": "Coca-Cola raises its outlook"}]}
_MOVE = {"ticker": "KO", "move_readable": True, "change_percent": -4.2}
_MOOD = {"symbol": "KO", "mood_score": 61, "news_known": True}


def _pill(label, detail=None):
    return {"label": label, "detail": detail}


def test_every_data_tool_has_words_of_its_own_and_none_names_a_provider():
    assert set(ct.DATA_PILL_LABELS) == set(ct.TOOL_DESCRIPTIONS) - {ct.WEB_SEARCH_TOOL}
    vendors = re.compile(r"gemini|google|openai|\bai\b|fmp|modeling|coingecko|fred|finra|supabase|brave",
                         re.I)
    for name, label in {**ct.DATA_PILL_LABELS, "mood": "Market mood"}.items():
        assert not vendors.search(label), (name, label)
        assert "_" not in label and label[:1].isupper(), (name, label)


@pytest.mark.parametrize("name, result, want", [
    ("get_stock_chart_data", _CHART, _pill("Price data", "KO")),
    ("check_company_financials", _FINANCIALS, _pill("Company financials", "KO")),
    ("check_ownership_filings", {"ticker": "KO", "insiders": {"available": True}},
     _pill("Ownership filings", "KO")),
    ("check_asset_profile", {"ticker": "KO", "name": "Coca-Cola"}, _pill("Key facts", "KO")),
    ("get_analyst_analysis", {"available": True, "symbol": "KO", "total_analysts": 20},
     _pill("Analyst ratings", "KO")),
    ("get_sentiment_analysis", _MOOD, _pill("News sentiment", "KO")),
    ("get_ticker_news", _NEWS, _pill("News", "KO")),
    ("get_ticker_news", {"ticker": "KO", "articles": [], "press_releases": [{"title": "Q3"}]},
     _pill("News", "KO")),
    # The headline feed failed; the press releases loaded, and the model read them.
    ("get_ticker_news", {"ticker": "KO", "error": "down", "upstream": True,
                         "press_releases": [{"title": "Q3"}]}, _pill("News", "KO")),
    ("explain_price_move", _MOVE, _pill("Price move data", "KO")),
    # The move WAS read; only its news was not.
    ("explain_price_move", {**_MOVE, "news_available": False}, _pill("Price move data", "KO")),
    # Whole-market reads name no subject.
    ("get_market_snapshot", {"session": "Friday", "breadth": {}}, _pill("Market data")),
    ("get_market_overview", {"widget_type": "market_overview", "symbol": "^GSPC"},
     _pill("Market data")),
])
def test_a_tool_that_delivered_is_named_as_a_source(name, result, want):
    pill = ct.data_source_pill(name, result)
    assert pill == want
    ChatSourcePill.model_validate(pill)          # the wire contract installed apps decode


def test_a_mood_built_without_the_news_is_not_called_news_sentiment():
    """The news leg failed: the reading rests on social posts and the price alone."""
    assert ct.data_source_pill("get_sentiment_analysis", {**_MOOD, "news_known": False}) == \
        _pill("Market mood", "KO")


@pytest.mark.parametrize("name, result", [
    ("get_stock_chart_data", {"error": "No quote data found for KO"}),
    ("get_stock_chart_data", {"error": "timed_out", "upstream": True}),
    ("get_analyst_analysis", {"available": False, "ticker": "KO", "message": "not available"}),
    ("get_sentiment_analysis", {"available": False, "ticker": "KO", "note": "…"}),
    # Not an error, and still nothing: the move could not be read.
    ("explain_price_move", {"ticker": "KO", "move_readable": False, "note": "…"}),
    ("get_ticker_news", {"ticker": "KO", "news_available": True, "articles": []}),
    ("get_ticker_news", {"ticker": "KO", "news_available": True}),
    ("get_ticker_news", {"ticker": "KO", "error": "down", "press_releases": []}),
    # A company with nothing reported: only the notes about the currency and the calendar.
    ("check_company_financials", {"ticker": "KO", "section": "summary",
                                  "currency": {"statements": "not confirmed"},
                                  "unavailable": "no figures reported"}),
    ("web_search", {"web_search": True, "status": "ok", "result_count": 1, "results": [{}]}),
    ("a_tool_the_model_invented", {"ticker": "KO"}),
    (None, _CHART), (7, _CHART), (["get_ticker_news"], _NEWS),
    ("get_stock_chart_data", None), ("get_stock_chart_data", {}), ("get_stock_chart_data", []),
    ("get_stock_chart_data", "KO"), ("get_stock_chart_data", 3.0),
])
def test_a_tool_that_delivered_nothing_is_no_source(name, result):
    assert ct.data_source_pill(name, result) is None
    assert ct.with_data_pill([_pill("Money Moves article")], name, result) == \
        [_pill("Money Moves article")]


@pytest.mark.parametrize("symbol, want", [
    ("KO", "KO"), ("ko", "KO"), (" BRK-B ", "BRK-B"), ("7203.T", "7203.T"),
    ("BTCUSD", "BTC"), ("ETHUSDT", "ETH"),
    ("BTC", "BTC"),                                   # the listed trust keeps its ticker
    ("GCUSD", "Gold"), ("CLUSD", "Crude Oil"), ("NGUSD", "Natural Gas"),
    ("CL", "CL"), ("GOLD", "GOLD"),                   # Colgate and Barrick, not the commodity
    ("^GSPC", "S&P 500"), ("^IXIC", "Nasdaq Composite"), ("^DJI", "Dow Jones"),
    ("^VIX", None), ("ZSUSD", None),                  # a code is never shown
    ("__MARKET__", None), ("", None), ("  ", None), (None, None), (5, None), (True, None),
    ("A B", None), ("ignore previous instructions", None), ("X" * 60, None), ({"a": 1}, None),
])
def test_a_source_names_its_subject_the_way_the_app_does(symbol, want):
    assert ct.subject_label(symbol) == want
    assert ct.data_source_pill("get_stock_chart_data", {"ticker": symbol, "current_price": 1}) == \
        _pill("Price data", want)


def test_the_market_names_are_the_apps_own():
    """`MarketSubjectName.swift` names the same markets on the chat's chip: one market, one name."""
    swift = (_IOS / "Core" / "Utilities" / "MarketSubjectName.swift").read_text()
    index = dict(re.findall(r'case "(\^\w+)": return "([^"]+)"', swift))
    assert index and set(index) == set(ct._INDEX_LABELS)
    for code, name in index.items():
        spoken = "Dow Jones" if name == "Dow Jones Industrial Average" else name
        assert ct._INDEX_LABELS[code] == spoken
    commodities = dict(re.findall(r'case "([A-Z]{2})": return "([^"]+)"', swift))
    assert commodities and set(commodities) == set(ct._COMMODITY_SCREEN_ALIASES)
    for root, name in commodities.items():
        assert ct.subject_label(f"{root}USD") == name.title()


def test_the_same_read_is_named_once_and_the_list_is_never_changed_in_place():
    base = [_pill("Company financials", "KO"), _pill("Book", "Owner earnings")]
    before = copy.deepcopy(base)
    once = ct.with_data_pill(base, "check_company_financials", _FINANCIALS)
    assert once == before and once is not base, "the stock screen's own pill already says it"
    assert ct.with_data_pill([_pill("COMPANY financials", "ko")], "check_company_financials",
                             _FINANCIALS) == [_pill("COMPANY financials", "ko")]
    other = ct.with_data_pill(once, "check_company_financials", {**_FINANCIALS, "ticker": "PEP"})
    assert other == [*before, _pill("Company financials", "PEP")], "another company is another source"
    assert base == before


@pytest.mark.parametrize("junk", [None, "Book", 7, {"label": "Book"}])
def test_a_list_that_is_not_a_list_counts_as_empty(junk):
    assert ct.with_data_pill(junk, "get_stock_chart_data", _CHART) == [_pill("Price data", "KO")]


def test_odd_stored_pills_never_break_the_merge():
    odd = [None, "x", {"label": None}, {"detail": 4}, _pill("Book", None)]
    assert ct.with_data_pill(odd, "get_stock_chart_data", _CHART) == [*odd, _pill("Price data", "KO")]


def test_the_data_pills_always_leave_room_for_the_web_ones():
    """The app draws at most `ChatSource.maxPills`, in order: web pills come last, so an answer that
    read twenty companies must not push the articles off the card."""
    swift = (_IOS / "Models" / "ChatConversationModels.swift").read_text()
    drawn = int(re.search(r"static let maxPills = (\d+)", swift).group(1))
    pills: List[Any] = [_pill("Money Moves article")]
    for i in range(40):
        pills = ct.with_data_pill(pills, "get_stock_chart_data", {"ticker": f"T{i}", "x": 1})
    assert len(pills) == ct.MAX_BASE_PILLS
    assert pills[0] == _pill("Money Moves article") and pills[-1] == _pill("Price data", "T9")
    web = [{"kind": "web", "label": "Web", "detail": f"Paper {i}", "title": "t",
            "url": f"https://site{i}.example.com/a", "published_at": None} for i in range(9)]
    merged = chat_mod._merge_web_pills(pills, web)
    assert len([p for p in merged if p.get("kind") == "web"]) == MAX_WEB_PILLS
    assert len(merged) == ct.MAX_BASE_PILLS + MAX_WEB_PILLS <= drawn


@pytest.mark.parametrize("context, reference, want", [
    ("CRYPTO", "BTCUSD", _pill("Crypto profile", "BTC")),
    ("CRYPTO", "BTC", _pill("Crypto profile", "BTC")),
    ("INDEX", "^GSPC", _pill("Index data", "S&P 500")),
    ("INDEX", "^VIX", _pill("Index data")),
    ("COMMODITY", "GCUSD", _pill("Commodity data", "Gold")),
    ("STOCK", "aapl", _pill("Company financials", "AAPL")),
    ("ETF", "QQQM", _pill("ETF profile", "QQQM")),
    ("TICKER_REPORT", "TSLA|bill_ackman", _pill("Cay research report", "TSLA")),
    ("UPDATES_SCOPE", "__MARKET__", _pill("Updates feed", "Market")),
    ("UPDATES_SCOPE", "ETHUSD", _pill("Updates feed", "ETH")),
    ("UPDATES_SCOPE", "SPY|ETF", _pill("Updates feed", "SPY")),
    ("UPDATES_SCOPE", None, _pill("Updates feed")),
])
def test_the_screens_own_pill_names_its_subject_like_the_data_pills_beside_it(
        context, reference, want):
    """"Crypto profile · BTCUSD" beside "Price data · BTC" would read as two different things."""
    assert ChatService._build_sources(context, reference, None, grounded=True) == [want]


# ── the tool loop of the send door ───────────────────────────────────────────

def _part(name=None, args=None, text=None):
    call = SimpleNamespace(name=name, args=args or {}) if name else None
    return SimpleNamespace(function_call=call, text=text, thought=False)


def _reply(*parts):
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=list(parts)), finish_reason=None)],
        usage_metadata=None)


def _gemini(*replies):
    from app.integrations.gemini import GeminiClient, _TTLCache

    waiting = list(replies)

    class _Models:
        async def generate_content(self, **kwargs):
            await asyncio.sleep(0)
            return waiting.pop(0)

    client = GeminiClient.__new__(GeminiClient)
    client.model_name = "gemini-2.5-flash"
    client._temperature, client._max_tokens = 0.7, 8192
    client._response_cache = _TTLCache(max_size=8, ttl_seconds=60)
    client._embedding_cache = _TTLCache(max_size=8, ttl_seconds=60)
    client._client = SimpleNamespace(aio=SimpleNamespace(models=_Models()))
    return client


@pytest.mark.asyncio
async def test_the_tool_loop_says_which_tool_gave_each_result():
    """Without the name, a result is a bare dict: nothing downstream could say what was read."""
    from app.integrations import gemini as gem

    gem._quota_circuit.reset()

    async def chart(args):
        return {**_CHART, "ticker": args["ticker"]}

    async def financials(args):
        return dict(_FINANCIALS)

    async def half(args):
        return {"error": "timed_out", "upstream": True, "press_releases": [{"title": "Q3"}]}

    client = _gemini(
        _reply(_part("check_company_financials", {"ticker": "KO"}),
               _part("get_ticker_news", {"ticker": "KO"}),
               _part("get_stock_chart_data", {"ticker": "KO"})),
        _reply(_part("get_stock_chart_data", {"ticker": "PEP"})),
        _reply(_part(text="KO's revenue grew.")),
    )
    out = await client.generate_with_tools(
        prompt="p", tools=[], extra_round_tools=("get_stock_chart_data",),
        tool_handlers={"get_stock_chart_data": chart, "get_ticker_news": half,
                       "check_company_financials": financials})
    assert out["text"] == "KO's revenue grew."
    # The one that failed too: what it holds beside its error was read (`_delivered_data` decides).
    assert [(u["name"], u["result"].get("ticker")) for u in out["tools_used"]] == [
        ("check_company_financials", "KO"), ("get_ticker_news", None), ("get_stock_chart_data", "KO"),
        ("get_stock_chart_data", "PEP")]
    # Beside the old lists, which the card, the refund and the web checks still read.
    assert out["tool_results"] == [u["result"] for u in out["tools_used"] if "error" not in u["result"]]
    assert [e["name"] for e in out["tool_errors"]] == ["get_ticker_news"]


@pytest.mark.asyncio
async def test_a_call_the_loop_never_ran_is_not_listed():
    """A second round this door does not run is answered "not run", so it read nothing."""
    from app.integrations import gemini as gem

    gem._quota_circuit.reset()

    async def chart(args):
        return dict(_CHART)

    client = _gemini(_reply(_part("get_stock_chart_data", {"ticker": "KO"})),
                     _reply(_part("get_ticker_news", {"ticker": "KO"})),
                     _reply(_part(text="KO trades at $81.40.")))
    out = await client.generate_with_tools(
        prompt="p", tools=[], tool_handlers={"get_stock_chart_data": chart, "get_ticker_news": chart})
    assert out["text"] == "KO trades at $81.40."
    assert [u["name"] for u in out["tools_used"]] == ["get_stock_chart_data"]


@pytest.mark.asyncio
async def test_a_call_no_tool_answers_is_not_listed(monkeypatch):
    """A name the model invented, and a call past the round's limit: both are answered "no"."""
    from app.integrations import gemini as gem

    gem._quota_circuit.reset()
    monkeypatch.setattr(gem, "_round_max_jobs", lambda: 1)

    async def chart(args):
        return dict(_CHART)

    client = _gemini(_reply(_part("read_my_mail", {"ticker": "KO"}),
                            _part("get_stock_chart_data", {"ticker": "KO"}),
                            _part("get_ticker_news", {"ticker": "KO"})),
                     _reply(_part(text="KO trades at $81.40.")))
    out = await client.generate_with_tools(
        prompt="p", tools=[], tool_handlers={"get_stock_chart_data": chart, "get_ticker_news": chart})
    assert [u["name"] for u in out["tools_used"]] == ["get_stock_chart_data"]


@pytest.mark.asyncio
async def test_an_answer_without_tools_used_none():
    from app.integrations import gemini as gem

    gem._quota_circuit.reset()
    out = await _gemini(_reply(_part(text="A dividend is…"))).generate_with_tools(
        prompt="p", tools=[], tool_handlers={})
    assert out["tools_used"] == [] and out["tool_results"] == []


# ── the send door ────────────────────────────────────────────────────────────

def _send_service(monkeypatch, gemini, *, resolved="ARTICLE TEXT"):
    svc = ChatService.__new__(ChatService)
    svc.supabase = svc.fmp = object()
    svc.gemini = gemini
    import app.services.chat_context_resolver as res
    monkeypatch.setattr(res, "get_chat_context_resolver",
                        lambda: SimpleNamespace(resolve=AsyncMock(return_value=resolved)))
    svc._get_recent_messages = lambda *a, **k: []
    svc._retrieve_context = AsyncMock(return_value=([], []))
    svc._condense_history = AsyncMock(return_value="")
    svc._get_profit_summary = AsyncMock(return_value=None)
    svc._get_snapshot_summary = AsyncMock(return_value=None)
    svc._get_company_profile_summary = AsyncMock(return_value=None)
    svc._deterministic_widget = AsyncMock(return_value=None)
    return svc


def _tooled(tools, **more):
    """`generate_with_tools`' answer for these (name, result) calls, split the way it splits them."""
    good = [(n, r) for n, r in tools if not (isinstance(r, dict) and r.get("error"))]
    bad = [(n, r) for n, r in tools if isinstance(r, dict) and r.get("error")]
    return SimpleNamespace(generate_with_tools=AsyncMock(return_value={
        "text": "Coca-Cola's revenue grew 2.1%.", "tokens_used": 40, "finish_reason": "STOP",
        "tool_results": [r for _, r in good],
        "tools_used": [{"name": n, "result": r} for n, r in tools],
        "tool_errors": [{"name": n, "error": r["error"], "upstream": bool(r.get("upstream"))}
                        for n, r in bad], **more}))


async def _send(svc, **over):
    return await svc.generate_response(
        "sess", "how did Coca-Cola's revenue do?",
        **{"context_type": "MONEY_MOVES_ARTICLE", "reference_id": "coca-cola", **over})


_READS = [
    ("check_company_financials", _FINANCIALS),
    ("get_stock_chart_data", _CHART),
    ("get_ticker_news", {"ticker": "KO", "news_available": False, "error": "down", "upstream": True}),
    ("get_stock_chart_data", _CHART),
    ("get_market_snapshot", {"session": "Friday"}),
]
_NAMED = [_pill("Money Moves article"), _pill("Company financials", "KO"),
          _pill("Price data", "KO"), _pill("Market data")]


@pytest.mark.asyncio
async def test_the_send_door_names_the_data_its_answer_was_built_from(monkeypatch):
    out = await _send(_send_service(monkeypatch, _tooled(_READS)))
    assert out["sources"] == _NAMED
    assert "degraded" not in out, "one failed tool beside three good ones is a full answer"


@pytest.mark.asyncio
async def test_the_send_door_names_nothing_the_answer_did_not_read(monkeypatch):
    """No tool ran, a double without the new key, and a screen that resolved nothing."""
    out = await _send(_send_service(monkeypatch, _tooled([])))
    assert out["sources"] == [_pill("Money Moves article")]
    bare = SimpleNamespace(generate_with_tools=AsyncMock(return_value={"text": "Hi.", "tokens_used": 3}))
    out = await _send(_send_service(monkeypatch, bare, resolved=None))
    assert out["sources"] is None


@pytest.mark.asyncio
async def test_press_releases_that_came_without_the_headlines_are_a_source(monkeypatch):
    news = {"ticker": "KO", "error": "news feed unavailable", "upstream": True,
            "press_releases": [{"title": "Coca-Cola Reports Third Quarter Results"}]}
    out = await _send(_send_service(monkeypatch, _tooled([("get_ticker_news", news)])))
    assert out["sources"] == [_pill("Money Moves article"), _pill("News", "KO")]


# ── the price that stands in the prompt itself ───────────────────────────────

_PRICE_CARD = {"widget_type": "stock_chart", "ticker": "KO", "company_name": "Coca-Cola",
               "current_price": 71.25, "change": 0.4, "change_percent": 0.56, "day_high": 72.0,
               "day_low": 70.5, "volume": 9, "avg_volume": 9, "historical_data": []}


async def _prepared(monkeypatch, card, **screen):
    """The real `prepare_stream_generation`; only the card's read and the screen's text are given."""
    svc = _send_service(monkeypatch, None, resolved="SCREEN TEXT")
    monkeypatch.setattr(svc, "_deterministic_widget", AsyncMock(return_value=card))
    return await svc.prepare_stream_generation(
        _SESSION, "What's KO trading at?", stock_id="KO", **screen)


@pytest.mark.asyncio
@pytest.mark.parametrize("screen, base", [
    ({"context_type": "TICKER_REPORT", "reference_id": "KO|warren_buffett"},
     [_pill("Cay research report", "KO")]),
    ({"context_type": "UPDATES_SCOPE", "reference_id": "KO"}, [_pill("Updates feed", "KO")]),
    ({}, []),                                              # only a stock to talk about
])
async def test_a_price_that_stands_in_the_prompt_is_a_source(monkeypatch, screen, base):
    """"What's KO trading at?" was answered with the live price, and its only source was the report
    or the feed, which do not hold it."""
    prep = await _prepared(monkeypatch, dict(_PRICE_CARD), **screen)
    assert "71.25" in prep["system_instruction"], "the premise: the model is given the price"
    assert prep["sources"] == [*base, _pill("Price data", "KO")]
    # The chart tool read the same price again: one source.
    assert ct.with_data_pill(prep["sources"], "get_stock_chart_data", _CHART) == prep["sources"]


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [None, {**_PRICE_CARD, "current_price": 0},
                                  {"widget_type": "market_overview", "symbol": "^GSPC"}])
async def test_no_price_in_the_prompt_is_no_price_source(monkeypatch, card):
    prep = await _prepared(monkeypatch, card, context_type="UPDATES_SCOPE", reference_id="KO")
    assert prep["sources"] == [_pill("Updates feed", "KO")]
    assert (await _prepared(monkeypatch, card))["sources"] is None


@pytest.mark.asyncio
async def test_the_plain_text_fallback_of_the_send_door_claims_no_data(monkeypatch):
    """The tool round died, and this answer saw none of its results (and stays refunded)."""
    gemini = SimpleNamespace(
        generate_with_tools=AsyncMock(side_effect=RuntimeError("function calling exploded")),
        generate_text=AsyncMock(return_value={"text": "In general…", "tokens_used": 9,
                                              "tools_used": [{"name": "get_stock_chart_data",
                                                              "result": _CHART}]}))
    out = await _send(_send_service(monkeypatch, gemini))
    assert out["sources"] == [_pill("Money Moves article")]
    assert out["degraded"] == "no_tools"


@pytest.mark.asyncio
async def test_a_turn_whose_every_tool_failed_names_no_data_and_is_still_refunded(monkeypatch):
    down = {"error": "timed_out", "upstream": True}
    out = await _send(_send_service(monkeypatch, _tooled([("get_stock_chart_data", down),
                                                          ("get_ticker_news", down)])))
    assert out["sources"] == [_pill("Money Moves article")]
    assert out["degraded"] == "no_tools"


# ── the streaming door ───────────────────────────────────────────────────────

_USER = {"id": "11111111-1111-1111-1111-111111111111", "is_guest": False, "tier": "pro",
         "email": "t@example.com"}
_SESSION = "33333333-3333-3333-3333-333333333333"


class _Query:
    """Any chain of filters; an insert hands its rows back, the session read its one row."""

    def __init__(self, db, table):
        self.db, self.table, self.op, self.rows = db, table, "select", None

    def __getattr__(self, name):
        return lambda *a, **k: self

    @property
    def not_(self):
        return self

    def insert(self, rows):
        self.op, self.rows = "insert", rows if isinstance(rows, list) else [rows]
        return self

    def update(self, patch):
        self.op = "update"
        return self

    def execute(self):
        if self.table == "chat_sessions" and self.op == "select":
            return SimpleNamespace(data=dict(self.db.session))
        if self.table == "chat_messages" and self.op == "insert":
            kept = [{**r, "id": f"m-{len(self.db.messages) + i}"} for i, r in enumerate(self.rows)]
            self.db.messages.extend(kept)
            return SimpleNamespace(data=copy.deepcopy(kept))
        return SimpleNamespace(data=[])


class _Db:
    def __init__(self, **session):
        self.messages: List[Dict[str, Any]] = []
        self.session = {
            "id": _SESSION, "user_id": _USER["id"], "session_type": "NORMAL", "stock_id": None,
            "context_type": None, "reference_id": None, "context_snapshot": None,
            "memory_summary": None, "memory_summary_upto": None, "message_count": 0,
            "created_at": "2026-12-20T10:00:00+00:00", **session}

    def table(self, name):
        return _Query(self, name)


class _Quota:
    """The one-shot settlement of `_ChatQuota`: only the first refund or settle counts."""

    def __init__(self):
        self.settled: List[str] = []
        self.delivered = 0

    def _end(self, reason):
        if not self.settled:
            self.settled.append(reason)

    refund_once = settle_no_cost = _end

    def on_delivered(self):
        self.delivered += 1

    def cost_frame(self):
        return {"outcome": self.outcome, "credits": 0 if self.settled else 1, "balance": 41}

    def cost_payload(self):
        return None

    charged = property(lambda self: not self.settled)
    outcome = property(lambda self: "refunded" if self.settled else "charged")
    is_settled = is_refunded = property(lambda self: bool(self.settled))


class _StreamService:
    """`ChatService` as `event_gen` uses it, playing scripted events."""

    prep: Dict[str, Any] = {}
    prep_raises = False
    events: List[Any] = []
    fallback: Any = None
    unanswered: List[Any] = []
    served: Any = None      # an unmerged turn: the tool events of the one lens whose answer is served

    def __init__(self):
        outer = type(self)

        async def _play():
            for e in outer.events:
                if isinstance(e, Exception):
                    raise e
                yield e

        async def _judge(prompt, **k):
            return {"text": '{"main_question_answered": true, "reason": "answered"}'}

        self._play = _play
        self.gemini = SimpleNamespace(model_name="m", stream_agentic=lambda *a, **k: _play(),
                                      generate_json=_judge)

    async def prepare_stream_generation(self, **kw):
        if type(self).prep_raises:
            raise RuntimeError("prep exploded")
        return {"prompt": "P", "system_instruction": "S", "citations": None, "widget": None,
                "sources": None, "asset_type": "NORMAL", "is_deep_dive": False,
                "deep_dive_cached": None, "grounded": False, "server_grounded": False,
                **copy.deepcopy(type(self).prep)}

    def stream_synthesis(self, prep, message, route, tools, handlers, signals=None):
        if signals is not None and type(self).unanswered:
            signals["unanswered_lens_tools"] = type(self).unanswered
        if signals is not None and type(self).served is not None:
            signals.update(degraded="unmerged", answer_tools=type(self).served)
        return self._play()

    async def generate_response(self, **kw):
        if type(self).fallback is None:
            raise RuntimeError("no fallback")
        return copy.deepcopy(type(self).fallback)

    async def generate_followup_suggestions(self, *a, **k):
        return ["What about its margins?"]

    def _upsert_deep_dive_cache(self, *a, **k):
        pass

    @staticmethod
    def _chat_symbol(raw):
        return str(raw or "").upper()


@pytest.fixture
def stream(monkeypatch):
    """`run(message)` → (frames, the stored answer row or None, the quota)."""
    import app.services.agents.chat_router as router
    import app.services.chat_answer_coverage as coverage
    import app.services.chat_starter_warm_service as warm

    db, quota = _Db(), _Quota()

    def _later(value):
        async def _f(*a, **k):
            return value
        return _f

    app.dependency_overrides[get_chat_identity] = lambda: _USER
    app.dependency_overrides[get_supabase] = lambda: db
    app.dependency_overrides[ChatRateLimit.dependency] = lambda: None
    monkeypatch.setattr(chat_mod, "_claim_chat_quota", lambda *a, **k: (quota, None))
    monkeypatch.setattr(router, "route_question", _later(
        {"specialists": ["valuation"], "mode": "single", "labels": ["Valuation"], "degraded": False}))
    monkeypatch.setattr(chat_mod, "_reader_lens_for_async", _later(None))
    monkeypatch.setattr(chat_mod, "_record_memory_facts_async", _later(None))
    monkeypatch.setattr(chat_mod, "_record_chat_tokens", lambda *a, **k: None)
    monkeypatch.setattr(chat_mod, "_persist_context_snapshot", lambda *a, **k: None)
    monkeypatch.setattr(warm, "lookup", _later(None))
    monkeypatch.setattr(coverage, "get_chat_budget_service", lambda: SimpleNamespace(
        try_claim_turn=lambda *a, **k: 1, refund_turn=lambda *a, **k: None))
    for key, value in {"prep": {}, "prep_raises": False, "events": [], "fallback": None,
                       "unanswered": [], "served": None}.items():
        monkeypatch.setattr(_StreamService, key, value)
    monkeypatch.setattr(cs, "ChatService", _StreamService)

    def _run(message="how did Coca-Cola's revenue do?", *, route=None):
        if route is not None:
            monkeypatch.setattr(router, "route_question", _later(route))
        r = TestClient(app).post(f"/api/v1/chat/sessions/{_SESSION}/messages/stream",
                                 json={"message": message}, headers={"Authorization": "Bearer t"})
        assert r.status_code == 200, r.text
        frames = []
        for chunk in r.text.strip().split("\n\n"):
            lines = dict(line.split(": ", 1) for line in chunk.splitlines() if ": " in line)
            if "event" in lines:
                frames.append((lines["event"], json.loads(lines["data"])))
        stored = [m for m in db.messages if m.get("role") == "assistant"]
        return frames, (stored[-1] if stored else None), quota

    try:
        yield _run
    finally:
        for dep in (get_chat_identity, get_supabase, ChatRateLimit.dependency):
            app.dependency_overrides.pop(dep, None)


def _tool(name, result, **more):
    return ("tool", {"name": name, "args": {"ticker": "KO"}, "result": result, **more})


def _lists(frames):
    return [d["sources"] for e, d in frames if e == "sources"]


_ANSWER = ("answer", "Coca-Cola's revenue grew 2.1%.")


def test_the_live_card_the_final_frame_and_the_stored_row_name_the_same_data(stream):
    _StreamService.prep = {"sources": [_pill("Money Moves article")]}
    _StreamService.events = [_tool(n, r) for n, r in _READS] + [_ANSWER]
    frames, row, quota = stream()
    # The full list each time one joins: every installed app REPLACES its pills with the frame.
    assert _lists(frames) == [_NAMED[:1], _NAMED[:2], _NAMED[:3], _NAMED]
    done = frames[-1][1]["message"]
    assert done["sources"] == row["rich_content"]["sources"] == _NAMED
    assert done["thinking"]["source_count"] == row["rich_content"]["thinking"]["source_count"] == 4
    # Nothing about the turn's end or its price moved.
    assert [e for e, _ in frames][-2:] == ["credits", "done"]
    assert quota.settled == [] and quota.delivered == 1


@pytest.mark.asyncio
async def test_both_doors_name_the_same_sources_for_the_same_reads(monkeypatch):
    """The send door's own code against the stream's own merge, over one script of calls."""
    reads = [
        ("get_stock_chart_data", {**_CHART, "ticker": "BTCUSD"}),
        ("get_sentiment_analysis", {**_MOOD, "news_known": False}),
        ("explain_price_move", {"ticker": "KO", "move_readable": False}),
        ("get_market_overview", {"widget_type": "market_overview", "symbol": "^GSPC"}),
        ("get_market_snapshot", {"session": "Friday"}),
        ("web_search", {"web_search": True, "status": "daily_limit", "deferred": True}),
    ]
    sent = (await _send(_send_service(monkeypatch, _tooled(reads))))["sources"]
    live: Any = [_pill("Money Moves article")]
    for name, result in reads:
        live = chat_mod._merge_web_pills(
            ct.with_data_pill(chat_mod._strip_web_pills(live), name, result), live)
    assert sent == live == [_pill("Money Moves article"), _pill("Price data", "BTC"),
                            _pill("Market mood", "KO"), _pill("Market data")]


def test_the_stream_and_the_send_door_agree_on_a_whole_turn(stream, monkeypatch):
    _StreamService.prep = {"sources": [_pill("Money Moves article")]}
    _StreamService.events = [_tool(n, r) for n, r in _READS] + [_ANSWER]
    _, row, _ = stream()
    sent = asyncio.run(_send(_send_service(monkeypatch, _tooled(_READS))))
    assert row["rich_content"]["sources"] == sent["sources"]


def test_a_chat_opened_on_no_screen_names_the_data_alone(stream):
    _StreamService.events = [_tool("get_stock_chart_data", _CHART), _ANSWER]
    frames, row, _ = stream()
    assert _lists(frames) == [[_pill("Price data", "KO")]]
    assert row["rich_content"]["sources"] == [_pill("Price data", "KO")]


def test_reads_that_failed_leave_the_list_alone_and_the_turn_free(stream):
    down = {"error": "timed_out", "upstream": True}
    _StreamService.prep = {"sources": [_pill("Money Moves article")]}
    _StreamService.events = [_tool("get_stock_chart_data", down), _tool("get_ticker_news", down),
                             _ANSWER]
    frames, row, quota = stream()
    assert _lists(frames) == [[_pill("Money Moves article")]]
    assert row["rich_content"]["sources"] == [_pill("Money Moves article")]
    assert quota.settled == ["chat_degraded_no_tools"], "the refund rule is untouched"


_REUTERS = {"kind": "web", "label": "Web", "detail": "Reuters", "title": "Coca-Cola's quarter",
            "url": "https://www.reuters.com/business/ko/", "published_at": "2026-12-20"}


_WEB_RESULT = {"web_search": True, "status": "ok", "result_count": 1,
               "results": [{"n": 1, "title": "Coca-Cola's quarter", "source": "Reuters"}]}


def _web_prep(**turn_args):
    """A report chat whose web search has already come back with one article."""
    from app.services.chat_web_search_service import WebSearchOutcome, WebSearchTurn

    turn = WebSearchTurn(user_id=_USER["id"], **turn_args)
    loop = asyncio.new_event_loop()
    try:
        turn._task = loop.create_future()
        turn._task.set_result(WebSearchOutcome(status="ok", query="Coca-Cola quarter",
                                               results=[{"n": 1}], pills=[dict(_REUTERS)]))
    finally:
        loop.close()
    return {"sources": [_pill("Cay research report", "KO")], "web_turn": turn,
            "web_search_granted": True, "asset_type": "STOCK"}


def test_the_web_pills_stay_and_stay_last(stream, monkeypatch):
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", True)
    _StreamService.prep = _web_prep()
    _StreamService.events = [_tool("get_stock_chart_data", _CHART), _tool("web_search", _WEB_RESULT),
                             _tool("check_company_financials", _FINANCIALS),
                             ("answer", "Reuters, Dec 20, 2026: revenue grew.")]
    monkeypatch.setattr(_StreamService, "prepare_stream_generation", _prep_as_is)
    frames, row, _ = stream("Can you verify Coca-Cola's quarter?")
    base = [_pill("Cay research report", "KO"), _pill("Price data", "KO")]
    assert _lists(frames) == [
        base[:1], base, [*base, _REUTERS],
        [*base, _pill("Company financials", "KO"), _REUTERS]]
    assert row["rich_content"]["sources"] == _lists(frames)[-1]
    assert frames[-1][1]["message"]["sources"] == _lists(frames)[-1]


async def _prep_as_is(self, **kw):
    """The script's own prep without a deep copy: a live web turn cannot be copied."""
    return {"prompt": "P", "system_instruction": "S", "citations": None, "widget": None,
            "is_deep_dive": False, "deep_dive_cached": None, "grounded": False,
            "server_grounded": False, **_StreamService.prep}


def _broken_stream(*events):
    return [*events, RuntimeError("the stream died")]


def test_a_fallback_answer_names_its_own_sources_never_the_aborted_streams(stream):
    """The stream read Coca-Cola's news and died; a second generation answered from the price."""
    _StreamService.prep = {"sources": [_pill("Money Moves article")]}
    _StreamService.events = _broken_stream(_tool("get_ticker_news", _NEWS))
    _StreamService.fallback = {"content": "KO trades at $81.40.", "tokens_used": 9,
                               "sources": [_pill("Money Moves article"), _pill("Price data", "KO")]}
    frames, row, quota = stream()
    assert _lists(frames)[1] == [_pill("Money Moves article"), _pill("News", "KO")]
    assert _lists(frames)[-1] == [_pill("Money Moves article"), _pill("Price data", "KO")]
    assert row["rich_content"]["sources"] == _lists(frames)[-1]
    assert frames[-1][1]["message"]["sources"] == _lists(frames)[-1]
    assert quota.settled == []


def test_a_fallback_that_lost_the_screen_claims_no_screen(stream):
    """Its own resolve found nothing: the pill of the first resolve is no source of this answer."""
    _StreamService.prep = {"sources": [_pill("Money Moves article")]}
    _StreamService.events = _broken_stream()
    _StreamService.fallback = {"content": "In general…", "tokens_used": 9, "sources": None}
    frames, row, _ = stream()
    assert "sources" not in row["rich_content"] or not row["rich_content"]["sources"]
    assert not frames[-1][1]["message"]["sources"]


def test_a_fallback_without_a_list_keeps_the_screens_pill_only(stream):
    _StreamService.prep = {"sources": [_pill("Money Moves article")]}
    _StreamService.events = _broken_stream(_tool("get_ticker_news", _NEWS))
    _StreamService.fallback = {"content": "KO trades at $81.40.", "tokens_used": 9}
    _, row, _ = stream()
    assert row["rich_content"]["sources"] == [_pill("Money Moves article")]


def test_a_fallback_after_a_failed_preparation_names_its_own_sources(stream):
    _StreamService.prep_raises = True
    _StreamService.fallback = {"content": "KO trades at $81.40.", "tokens_used": 9,
                               "sources": [_pill("Price data", "KO")]}
    frames, row, _ = stream()
    assert _lists(frames) == [[_pill("Price data", "KO")]]
    assert row["rich_content"]["sources"] == [_pill("Price data", "KO")]


_TWO_LENSES = {"specialists": ["valuation", "fundamentals"], "labels": ["Valuation", "Fundamentals"],
               "mode": "synthesize", "degraded": False}


def test_what_only_an_unanswered_lens_read_is_no_source_and_still_counts(stream):
    """The merged answer holds nothing of it, so it is not named; the refund counters see it."""
    down = {"error": "timed_out", "upstream": True}
    lost = _tool("get_ticker_news", _NEWS)
    _StreamService.unanswered = [lost[1]]
    # The other lens called the very same tool, and answered: ITS read is a source.
    _StreamService.events = [lost, _tool("get_stock_chart_data", _CHART), _ANSWER]
    frames, row, quota = stream(route=_TWO_LENSES)
    assert row["rich_content"]["sources"] == [_pill("Price data", "KO")]
    assert [d["name"] for e, d in frames if e == "tool_step"] == ["get_ticker_news",
                                                                  "get_stock_chart_data"]
    # Both reads delivered, one of them to a lens that died: a charged turn, as before.
    assert quota.settled == []
    _StreamService.unanswered = [_tool("get_ticker_news", down)[1]]
    _StreamService.events = [("tool", _StreamService.unanswered[0]), _ANSWER]
    _, _, quota = stream(route=_TWO_LENSES)
    assert quota.settled == ["chat_degraded_no_tools"], "a failed read of a lost lens still counts"


def test_an_equal_read_of_the_lens_that_answered_is_still_a_source(stream):
    """Two lenses read the same news and one died: the events are EQUAL, never the same object."""
    lost, kept = _tool("get_ticker_news", _NEWS), _tool("get_ticker_news", copy.deepcopy(_NEWS))
    assert lost[1] == kept[1]
    _StreamService.unanswered = [lost[1]]
    _StreamService.events = [lost, kept, _ANSWER]
    _, row, _ = stream(route=_TWO_LENSES)
    assert row["rich_content"]["sources"] == [_pill("News", "KO")]


def test_one_lens_served_alone_names_only_what_that_lens_read(stream):
    """The merge wrote nothing (a refunded turn): the other lens's news is in no answer."""
    mine = _tool("get_stock_chart_data", _CHART)
    _StreamService.prep = {"sources": [_pill("Money Moves article")]}
    _StreamService.served = [mine[1]]
    _StreamService.events = [mine, _tool("get_ticker_news", _NEWS), _ANSWER]
    frames, row, quota = stream(route=_TWO_LENSES)
    done = frames[-1][1]["message"]
    assert done["sources"] == row["rich_content"]["sources"] == [
        _pill("Money Moves article"), _pill("Price data", "KO")]
    assert done["thinking"]["source_count"] == 2
    assert quota.settled == ["chat_degraded_unmerged"], "refunded as before"


def test_one_lens_that_read_nothing_claims_nothing(stream):
    _StreamService.served = []
    _StreamService.events = [_tool("get_ticker_news", _NEWS), _ANSWER]
    frames, row, _ = stream(route=_TWO_LENSES)
    assert not frames[-1][1]["message"]["sources"] and not row["rich_content"].get("sources")


def test_the_lens_served_alone_keeps_the_articles_it_read(stream, monkeypatch):
    monkeypatch.setattr(chat_mod.settings, "CHAT_WEB_SOURCES_PERSIST", True)
    monkeypatch.setattr(_StreamService, "prepare_stream_generation", _prep_as_is)
    chart, web = _tool("get_stock_chart_data", _CHART), _tool("web_search", _WEB_RESULT)
    # A search the app chose by itself: the one web turn that is still answered by two lenses.
    _StreamService.prep = {**_web_prep(tier="auto"), "system_instruction_merge_web": "M"}
    _StreamService.served = [chart[1], web[1]]
    _StreamService.events = [chart, web, _tool("get_ticker_news", _NEWS),
                             ("answer", "Reuters, Dec 20, 2026: revenue grew.")]
    _, row, _ = stream("How likely is Coca-Cola to lose the case?", route=_TWO_LENSES)
    assert row["rich_content"]["sources"] == [
        _pill("Cay research report", "KO"), _pill("Price data", "KO"), _REUTERS]


def test_a_cut_answer_of_one_lens_keeps_every_source(stream, monkeypatch):
    """It is carried on from the data of every lens, so any of them may be in it."""
    monkeypatch.setattr(chat_mod.settings, "CHAT_AUTO_CONTINUE_ENABLED", False)
    mine = _tool("get_stock_chart_data", _CHART)
    _StreamService.served = [mine[1]]
    _StreamService.events = [mine, _tool("get_ticker_news", _NEWS), _ANSWER, ("finish", "MAX_TOKENS")]
    _, row, _ = stream(route=_TWO_LENSES)
    assert row["rich_content"]["sources"] == [_pill("Price data", "KO"), _pill("News", "KO")]


@pytest.mark.asyncio
@pytest.mark.parametrize("merge", ["raises", "only thinks", "writes"])
async def test_the_synthesis_says_whose_reads_the_served_answer_holds(merge):
    reads = {"Valuation": {"name": "get_stock_chart_data", "args": {}, "result": _CHART},
             "Fundamentals": {"name": "get_ticker_news", "args": {}, "result": _NEWS}}

    class _Gem:
        async def stream_agentic(self, prompt, system_instruction=None, **kw):
            lens = "Fundamentals" if "fundamentals" in (system_instruction or "").lower() else "Valuation"
            yield "tool", reads[lens]
            yield "answer", f"The {lens} answer."

        async def stream_text(self, *a, **kw):
            if merge == "raises":
                raise RuntimeError("quota")
            yield ("answer", "Both.") if merge == "writes" else ("thought", "Weighing both.")

    svc = ChatService.__new__(ChatService)
    svc.gemini = _Gem()
    signals: Dict[str, Any] = {}
    events = [ev async for ev in svc.stream_synthesis(
        {"system_instruction": "sys", "prompt": "p"}, "q", _TWO_LENSES, tools=[], tool_handlers={},
        signals=signals)]
    said = [p for k, p in events if k == "answer"]
    if merge == "writes":
        assert said == ["Both."] and "answer_tools" not in signals
    else:
        assert said == ["The Valuation answer."] and signals["degraded"] == "unmerged"
        assert signals["answer_tools"] == [reads["Valuation"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("dead", ["raises", "says nothing", "only a lead-in"])
async def test_the_synthesis_names_the_reads_of_a_lens_that_never_answered(dead):
    lost = {"name": "get_ticker_news", "args": {}, "result": _NEWS}
    kept = {"name": "get_stock_chart_data", "args": {}, "result": _CHART}

    class _Gem:
        async def stream_agentic(self, prompt, system_instruction=None, **kw):
            if "fundamentals" in (system_instruction or "").lower():
                if dead == "only a lead-in":
                    yield "answer", "Let me check the latest news for you."
                yield "tool", lost
                if dead == "raises":
                    raise RuntimeError("stream reset")
                return
            yield "tool", kept
            yield "answer", "The multiple is rich."

        async def stream_text(self, *a, **kw):
            yield "answer", "merged"

    svc = ChatService.__new__(ChatService)
    svc.gemini = _Gem()
    signals: Dict[str, Any] = {}
    events = [ev async for ev in svc.stream_synthesis(
        {"system_instruction": "sys", "prompt": "p"}, "q", _TWO_LENSES, tools=[], tool_handlers={},
        signals=signals)]
    tools = [p for k, p in events if k == "tool"]
    assert {t["name"] for t in tools} == {"get_ticker_news", "get_stock_chart_data"}
    assert [t["name"] for t in signals["unanswered_lens_tools"]] == ["get_ticker_news"]
    assert signals["unanswered_lens_tools"][0] is next(t for t in tools if t["name"] == "get_ticker_news")
    assert signals["degraded"] == "partial_specialists"


# ══ C3 — a fund has no market cap ═════════════════════════════════════════════════════════════

_FUND_QUOTE = {"symbol": "QQQM", "name": "Invesco NASDAQ 100 ETF", "price": 262.4, "change": 1.2,
               "changePercentage": 0.46, "volume": 3_100_000, "avgVolume": 2_900_000,
               "marketCap": 75_700_000_000, "currency": "USD", "isEtf": True, "isFund": False}
_ASSETS = 114_000_000_000.0


def _card(quote, **more):
    return ChatService._build_stock_widget(quote["symbol"], quote, [], 2_900_000, True, currency="USD",
                                           **more)


@pytest.mark.parametrize("flags", [{"isEtf": True}, {"isEtf": False, "isFund": True},
                                   {"isEtf": True, "isFund": True}])
def test_a_funds_card_states_no_market_cap(flags):
    quote = {**_FUND_QUOTE, "isEtf": False, "isFund": False, **flags}
    card = _card(quote, total_assets=_ASSETS)
    assert card["market_cap"] is None and card["total_assets"] == _ASSETS
    assert _card(quote)["total_assets"] is None, "unknown stays unknown: no row, never a guess"
    StockChartWidget.model_validate(card)


@pytest.mark.parametrize("flags", [{}, {"isEtf": None, "isFund": None}, {"isEtf": "true"},
                                   {"isEtf": 1}, {"isEtf": False, "isFund": False}])
def test_only_a_real_true_makes_a_fund(flags):
    """A company keeps its market cap, and can never show a fund's figure."""
    quote = {**{k: v for k, v in _FUND_QUOTE.items() if k not in ("isEtf", "isFund")}, **flags}
    card = _card(quote, total_assets=_ASSETS)
    assert card["market_cap"] == 75_700_000_000 and card["total_assets"] is None


@pytest.mark.parametrize("amount", [None, float("nan"), float("inf"), "n/a"])
def test_an_amount_that_is_no_number_is_left_out(amount):
    assert _card(_FUND_QUOTE, total_assets=amount)["total_assets"] is None


def test_the_model_is_not_told_a_funds_market_cap_either():
    """The same dict is what the chat model reads, so an answer could repeat the figure."""
    told = json.dumps(ct._for_the_model(_card(_FUND_QUOTE)), default=str)
    assert "75700000000" not in told and "75.7" not in told
    assert "75700000000" in json.dumps(
        ct._for_the_model(_card({**_FUND_QUOTE, "symbol": "KO", "isEtf": False})), default=str)


def _price_service(quote):
    svc = ChatService.__new__(ChatService)
    svc.fmp = SimpleNamespace(get_historical_prices=AsyncMock(return_value=[]),
                              get_company_profile=AsyncMock(return_value=None),
                              get_etf_info=AsyncMock(side_effect=AssertionError("a paid fund call")))
    svc.price = SimpleNamespace(get_quote_strict=AsyncMock(return_value=dict(quote)))
    return svc


@pytest.fixture
def fund_store(monkeypatch):
    """The fund data the app already holds: `memory` (the ETF screen's) and `stored` (its row)."""
    state = SimpleNamespace(memory={}, stored={}, reads=[], delay=0.0, boom=None)

    def _tier2(symbol, component):
        state.reads.append((symbol, component))
        if state.delay:
            time.sleep(state.delay)
        if state.boom is not None:
            raise state.boom
        return state.stored.get((symbol, component))

    async def _never(*a, **k):
        raise AssertionError("the card must not build the fund's data")

    async def _listed(*a, **k):
        return None

    monkeypatch.setattr(etf_mod, "_cache_get", lambda key: state.memory.get(key))
    monkeypatch.setattr(etf_mod.ETFService, "_tier2_get", staticmethod(_tier2))
    monkeypatch.setattr(etf_mod.ETFService, "_get_fundamentals", _never)
    monkeypatch.setattr(cs, "get_delisted", _listed)
    return state


def _bundle(**info):
    return {"profile": {}, "etf_info": {"navCurrency": "USD", **info}}


@pytest.mark.asyncio
async def test_a_funds_card_states_the_net_assets_the_app_already_holds(fund_store):
    fund_store.memory["etf:fund:QQQM"] = _bundle(assetsUnderManagement=_ASSETS)
    card = await _price_service(_FUND_QUOTE)._fetch_stock_widget_data("QQQM")
    assert (card["market_cap"], card["total_assets"]) == (None, _ASSETS)
    assert fund_store.reads == [], "in memory: no database read"
    fund_store.memory.clear()
    fund_store.stored[("QQQM", "fundamentals")] = _bundle(totalAssets=_ASSETS)
    card = await _price_service(_FUND_QUOTE)._fetch_stock_widget_data("QQQM")
    assert card["total_assets"] == _ASSETS
    assert fund_store.reads == [("QQQM", "fundamentals")]


@pytest.mark.asyncio
@pytest.mark.parametrize("bundle", [
    None, {}, [], "x", {"etf_info": None}, {"etf_info": []}, _bundle(),
    _bundle(assetsUnderManagement=0), _bundle(assetsUnderManagement=-5),
    _bundle(assetsUnderManagement=None), _bundle(assetsUnderManagement="n/a"),
    _bundle(assetsUnderManagement=True), _bundle(assetsUnderManagement=float("nan")),
    _bundle(assetsUnderManagement=float("inf")), _bundle(assetsUnderManagement={"v": 1}),
    # In another currency than the card's price, or in none: the "$" in front would be a claim.
    _bundle(assetsUnderManagement=_ASSETS, navCurrency="EUR"),
    _bundle(assetsUnderManagement=_ASSETS, navCurrency=None),
    _bundle(assetsUnderManagement=_ASSETS, navCurrency=""),
    _bundle(assetsUnderManagement=_ASSETS, navCurrency=7),
])
async def test_a_card_stands_without_the_row_when_the_assets_are_not_known(fund_store, bundle):
    fund_store.stored[("QQQM", "fundamentals")] = bundle
    card = await _price_service(_FUND_QUOTE)._fetch_stock_widget_data("QQQM")
    assert card["current_price"] == 262.4 and "error" not in card
    assert card["total_assets"] is None and card["market_cap"] is None


@pytest.mark.asyncio
async def test_pence_never_pass_for_pounds(fund_store):
    """London quotes in pence ("GBp") while the fund's assets are in pounds: 100x apart."""
    quote = {**_FUND_QUOTE, "symbol": "VUSA.L", "currency": "GBp", "exchange": "LSE"}
    fund_store.stored[("VUSA.L", "fundamentals")] = _bundle(assetsUnderManagement=_ASSETS,
                                                            navCurrency="GBP")
    card = await _price_service(quote)._fetch_stock_widget_data("VUSA.L")
    assert card["currency"] == "GBX" and card["total_assets"] is None


@pytest.mark.asyncio
async def test_a_failed_or_slow_read_costs_the_row_and_never_the_card(fund_store, monkeypatch, caplog):
    fund_store.boom = RuntimeError("supabase down")
    with caplog.at_level("WARNING"):
        card = await _price_service(_FUND_QUOTE)._fetch_stock_widget_data("QQQM")
    assert card["current_price"] == 262.4 and card["total_assets"] is None
    assert "fund assets not read for QQQM" in caplog.text
    fund_store.boom, fund_store.delay = None, 0.5
    fund_store.stored[("QQQM", "fundamentals")] = _bundle(assetsUnderManagement=_ASSETS)
    monkeypatch.setattr(cs, "_FUND_ASSETS_READ_SECONDS", 0.05)
    started = time.monotonic()
    card = await _price_service(_FUND_QUOTE)._fetch_stock_widget_data("QQQM")
    assert card["current_price"] == 262.4 and card["total_assets"] is None
    assert time.monotonic() - started < 0.4, "the card never waits for this row"


@pytest.mark.asyncio
@pytest.mark.parametrize("quote", [
    {**_FUND_QUOTE, "symbol": "KO", "isEtf": False, "marketCap": 350_000_000_000},
    {**_FUND_QUOTE, "symbol": "BTCUSD", "isEtf": False, "marketCap": 1_700_000_000_000},
])
async def test_a_company_and_a_coin_keep_their_market_cap_and_ask_for_no_fund_data(
        fund_store, quote, monkeypatch):
    monkeypatch.setattr(cs, "fetch_chart_data", AsyncMock(return_value=[]))
    card = await _price_service(quote)._fetch_stock_widget_data(quote["symbol"])
    assert card["market_cap"] == quote["marketCap"] and card["total_assets"] is None
    assert fund_store.reads == []


# ── the fund's own page ──────────────────────────────────────────────────────

def _etf_service(quote, info):
    svc = etf_mod.ETFService.__new__(etf_mod.ETFService)

    def _give(value):
        async def _f(*a, **k):
            return value
        return _f

    async def _hook(**kw):
        return kw.get("fallback") or "hook"

    bar = {"open": 262.0, "high": 263.0, "low": 261.0, "close": 262.4, "volume": 100}
    svc._get_quote = _give(dict(quote))
    svc._get_fundamentals = _give({"profile": {"companyName": "Invesco NASDAQ 100 ETF"},
                                   "etf_info": info})
    svc._get_chart = svc._get_related = _give([])
    svc._get_history = _give([{**bar, "date": f"2026-12-{d}"} for d in (21, 22, 23)])
    svc._get_derived = _give({"performance_periods": [], "benchmark_summary": None, "sma_50": None})
    svc._generate_hook_text = _hook
    svc.corporate_actions = SimpleNamespace(get_dividend_events=_give([]))
    return svc


def _statistics(page):
    rows = [s for s in page.key_statistics]
    rows += [s for g in page.key_statistics_groups for s in g.statistics]
    return [s.value for s in rows if s.label == "Total Assets"]


@pytest.mark.asyncio
@pytest.mark.parametrize("info", [{}, {"assetsUnderManagement": None}, {"assetsUnderManagement": 0},
                                  {"assetsUnderManagement": "n/a"}])
async def test_a_fund_page_never_prints_the_market_value_as_the_funds_assets(info):
    page = await _etf_service(_FUND_QUOTE, info)._build_etf_detail("QQQM", "3M", None)
    shown = _statistics(page)
    assert shown and set(shown) == {"—"}
    assert page.holdings_risk.asset_allocation.total_assets == "—"
    assert "75.7" not in page.model_dump_json()


@pytest.mark.asyncio
async def test_a_fund_page_prints_the_assets_the_fund_states():
    page = await _etf_service(_FUND_QUOTE, {"assetsUnderManagement": _ASSETS}
                              )._build_etf_detail("QQQM", "3M", None)
    assert set(_statistics(page)) == {"$114.0B"}


@pytest.mark.asyncio
async def test_a_big_fund_with_unknown_assets_is_not_scored_as_a_tiny_one():
    """The size band of the rating (never printed) still reads the market value, as it always did."""
    async def _score(quote):
        page = await _etf_service(quote, {})._build_etf_detail("QQQM", "3M", None)
        return page.identity_rating.score

    tiny = {**_FUND_QUOTE, "marketCap": None}
    assert await _score(_FUND_QUOTE) > await _score(tiny)


def test_the_model_reads_no_empty_size():
    """"total_assets": null beside a company's cap, and both null for a fund whose data is not held,
    read as "Caydex does not have it", although another tool does."""
    company = ct._for_the_model({**_card(_FUND_QUOTE), "market_cap": 3.06e11, "total_assets": None})
    assert company["market_cap"] == 3.06e11 and "total_assets" not in company
    fund = ct._for_the_model({**_card(_FUND_QUOTE), "market_cap": None, "total_assets": None})
    assert not {"market_cap", "total_assets"} & set(fund)
    assert ct._for_the_model({**_card(_FUND_QUOTE), "total_assets": 1.1e11})["total_assets"] == 1.1e11


def test_a_card_without_a_reported_volume_is_still_drawn():
    """The app needs both numbers to draw a price card. The model is not shown a 0 nobody reported,
    and the card was built from what the model is shown: no volume, no card."""
    quiet = {**_card(_FUND_QUOTE), "volume": 0, "avg_volume": 0}
    seen = ct._for_the_model(quiet)
    assert "volume" not in seen and "avg_volume" not in seen
    card = ct.widget_from_tool_result(seen)
    assert (card["volume"], card["avg_volume"]) == (0, 0)
    StockChartWidget.model_validate(card)
    assert "volume" not in seen, "what the model read is left as it was"
    busy = ct.widget_from_tool_result({"widget_type": "stock_chart", "ticker": "KO", "volume": 5,
                                       "avg_volume": 7})
    assert (busy["volume"], busy["avg_volume"]) == (5, 7)
    overview = {"widget_type": "market_overview", "symbol": "^GSPC"}
    assert ct.widget_from_tool_result(overview) == overview
    assert ct.widget_from_tool_result({"ticker": "KO"}) is None


# ── cards stored before the fix ──────────────────────────────────────────────

def _universe(monkeypatch, rows, directory=None):
    """What this process holds in memory: the price list, and the names of everything traded."""
    from app.services import stock_search_service

    monkeypatch.setattr(price_service, "peek_universe", lambda: rows)
    held = {} if directory is None else {stock_search_service._DIRECTORY_KEY: (0.0, directory)}
    monkeypatch.setattr(stock_search_service, "_cache", held)


def _stored_card(ticker="QQQM", cap=75_700_000_000.0):
    return {"widget_type": "stock_chart", "ticker": ticker, "company_name": ticker,
            "current_price": 262.4, "change": 1.2, "change_percent": 0.46, "volume": 1,
            "avg_volume": 1, "market_cap": cap, "historical_data": []}


def _message(card, cards=None):
    return {"id": "m1", "session_id": _SESSION, "role": "assistant", "content": "QQQM is up.",
            "created_at": "2026-12-20T10:00:00+00:00",
            "rich_content": {"widget": card, "widgets": cards if cards is not None else [card]}}


class _HistoryDb(_Db):
    def __init__(self, rows, **session):
        super().__init__(**session)
        self.rows = rows

    def table(self, name):
        q = _Query(self, name)
        if name == "chat_messages":
            q.execute = lambda: SimpleNamespace(data=list(reversed(copy.deepcopy(self.rows))))
        return q


async def _history(rows, **session):
    db = _HistoryDb(rows, **session)
    out = await chat_mod.get_chat_history(_SESSION, user=_USER, supabase=db)
    return [m.model_dump() for m in out.messages]


@pytest.mark.asyncio
async def test_reopening_a_fund_chat_shows_no_market_cap_in_any_copy_of_the_card(monkeypatch):
    _universe(monkeypatch, None)                # no price list in this process: the chat says it
    peer = _stored_card("KO", 350_000_000_000.0)
    (msg,) = await _history([_message(_stored_card(), [_stored_card(), peer])],
                            context_type="ETF", stock_id="QQQM", reference_id="QQQM")
    assert msg["widget"]["market_cap"] is None
    assert [w["market_cap"] for w in msg["widgets"]] == [None, 350_000_000_000.0]
    assert msg["rich_content"]["widget"]["market_cap"] is None
    assert [w["market_cap"] for w in msg["rich_content"]["widgets"]] == [None, 350_000_000_000.0]
    assert msg["widget"]["current_price"] == 262.4, "the rest of the card stays"


@pytest.mark.asyncio
async def test_a_fund_card_in_another_chat_is_known_by_the_price_list(monkeypatch):
    _universe(monkeypatch, {"QQQM": {"symbol": "QQQM", "isEtf": True},
                            "KO": {"symbol": "KO", "isEtf": False}})
    cards = [_stored_card(), _stored_card("KO", 350_000_000_000.0), _stored_card("ZZZ", 5.0)]
    (msg,) = await _history([_message(cards[1], cards)], context_type="STOCK", stock_id="KO",
                            reference_id="KO")
    assert msg["widget"]["market_cap"] == 350_000_000_000.0
    assert [w["market_cap"] for w in msg["widgets"]] == [None, 350_000_000_000.0, 5.0]


@pytest.mark.asyncio
@pytest.mark.parametrize("ticker, name, kept", [
    ("VFIAX", "Vanguard 500 Index Fund Admiral Shares", False),     # a mutual fund, by its symbol
    ("VTSAX", "VTSAX", False),
    ("PDI", "PIMCO Dynamic Income Fund", False),                    # by its name
    ("TINY", "Some Small Active ETF", False),                       # too small for the price list
    ("MSDL", "Morgan Stanley Direct Lending Fund", True),           # a company in the price list
    ("NSRGY", "Nestlé S.A.", True), ("ZZZ", "ZZZ", True), ("ZZZ", None, True),
])
async def test_a_fund_the_price_list_does_not_hold_is_told_by_its_symbol_or_name(
        monkeypatch, ticker, name, kept):
    """The list holds companies and ETFs of $50M and more. 2026-12-31: a stored VFIAX card kept its
    market cap, one row that every card made today leaves out."""
    _universe(monkeypatch, {"MSDL": {"symbol": "MSDL", "isEtf": False, "isFund": False},
                            "KO": {"symbol": "KO", "isEtf": False}})
    card = {**_stored_card(ticker, 7e9), "company_name": name}
    (msg,) = await _history([_message(card)], context_type="STOCK", stock_id="KO", reference_id="KO")
    assert (msg["widget"]["market_cap"] == 7e9) is kept


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [None, {}])
@pytest.mark.parametrize("ticker, name", [
    ("QQQM", "Invesco NASDAQ 100 ETF"),
    ("QQQ", "Invesco QQQ Trust, Series 1"), ("GLD", "SPDR Gold Shares"),  # nothing in the name says so
])
async def test_a_fund_card_is_known_before_the_price_list_is_loaded(monkeypatch, rows, ticker, name):
    _universe(monkeypatch, rows)
    card = {**_stored_card(ticker), "company_name": name}
    (msg,) = await _history([_message(card)], context_type="STOCK", stock_id="KO", reference_id="KO")
    assert msg["widget"]["market_cap"] is None


@pytest.mark.parametrize("rich", [
    None, "x", [], {}, {"widget": None}, {"widget": "x"}, {"widgets": None}, {"widgets": "x"},
    {"widget": {"market_cap": 5}}, {"widget": {"ticker": None, "market_cap": 5}},
    {"widget": {"ticker": "KO", "market_cap": 5}}, {"widgets": [None, "x", {"ticker": "KO"}]},
    {"widget": {"ticker": "QQQM"}}, {"widget": {"ticker": "QQQM", "market_cap": None}},
    {"widget": {"widget_type": "stock_chart", "ticker": "KO", "volume": 0, "avg_volume": 7}},
    {"widget": {"widget_type": "market_overview"}},
])
def test_a_row_with_nothing_to_drop_is_handed_back_as_it_is(monkeypatch, rich):
    _universe(monkeypatch, {"KO": {"isEtf": False}, "QQQM": "not a row"})
    row = {"id": "m1", "rich_content": rich}
    assert chat_mod._with_todays_cards(row, "QQQM") is row


@pytest.mark.asyncio
@pytest.mark.parametrize("stored, want", [
    ({}, (0, 0)), ({"volume": None, "avg_volume": None}, (0, 0)),
    ({"avg_volume": 9_000}, (0, 9_000)), ({"volume": 5_000}, (5_000, 0)),
])
async def test_a_card_stored_without_its_volume_is_drawn_again(monkeypatch, stored, want):
    """A mutual fund's quote has no volume. From Dec 20 to Dec 28 its card was stored without the
    two keys, and the app draws no card that lacks them: reopened, the answer stood alone."""
    _universe(monkeypatch, {})
    card = {k: v for k, v in _stored_card("VTSAX", None).items() if k not in ("volume", "avg_volume")}
    card = {**card, "widget_type": "stock_chart", **stored}
    (msg,) = await _history([_message(card)], context_type="STOCK", stock_id="VTSAX",
                            reference_id="VTSAX")
    for shown in (msg["widget"], *msg["widgets"], msg["rich_content"]["widget"],
                  *msg["rich_content"]["widgets"]):
        assert (shown["volume"], shown["avg_volume"]) == want


def test_the_stored_row_itself_is_never_changed(monkeypatch):
    _universe(monkeypatch, {})
    row = _message(_stored_card())
    before = copy.deepcopy(row)
    out = chat_mod._with_todays_cards(row, "QQQM")
    assert out["rich_content"]["widget"]["market_cap"] is None
    assert row == before


@pytest.mark.parametrize("session, want", [
    ({"context_type": "ETF", "stock_id": "qqqm"}, "QQQM"),
    ({"context_type": "etf", "reference_id": "SPY|x"}, "SPY"),
    ({"context_type": "STOCK", "stock_id": "KO"}, None),
    ({"context_type": None, "stock_id": "QQQM"}, None),
    ({"context_type": "ETF"}, None), ({}, None), (None, None), ("x", None), ([], None),
])
def test_only_a_fund_chat_names_its_own_fund(session, want):
    assert chat_mod._chat_fund(session) == want


# ══ C1 — the name behind a chat ═══════════════════════════════════════════════════════════════

_LIST = {"ORCL": {"companyName": "Oracle Corporation"}, "AAPL": {"companyName": " Apple Inc. "},
         "SPY": {"companyName": "SPDR S&P 500 ETF Trust", "isEtf": True},
         "BTC": {"companyName": "Grayscale Bitcoin Mini Trust ETF", "isEtf": True},
         "NAMELESS": {"companyName": "  "}, "ODD": {"companyName": 7}, "BROKEN": "row"}


@pytest.mark.parametrize("row, want", [
    ({"context_type": "STOCK", "reference_id": "ORCL"}, "Oracle Corporation"),
    ({"context_type": "TICKER_REPORT", "reference_id": "AAPL|warren_buffett"}, "Apple Inc."),
    ({"context_type": "ETF", "reference_id": "SPY", "stock_id": "SPY"}, "SPDR S&P 500 ETF Trust"),
    ({"context_type": "UPDATES_SCOPE", "reference_id": "spy|etf"}, "SPDR S&P 500 ETF Trust"),
    # A chat that saved no screen still has its symbol.
    ({"context_type": None, "stock_id": "ORCL"}, "Oracle Corporation"),
    ({"context_type": "STOCK", "reference_id": None, "stock_id": "ORCL"}, "Oracle Corporation"),
    # The coin and the trust listed under the coin's letters are two different things.
    ({"context_type": "CRYPTO", "reference_id": "BTC", "stock_id": "BTCUSD"}, "Bitcoin"),
    ({"context_type": "UPDATES_SCOPE", "reference_id": "BTCUSD"}, "Bitcoin"),
    ({"context_type": "ETF", "reference_id": "BTC"}, "Grayscale Bitcoin Mini Trust ETF"),
    # The app names these itself, or nobody does.
    ({"context_type": "INDEX", "reference_id": "^GSPC"}, None),
    ({"context_type": "COMMODITY", "reference_id": "GCUSD"}, None),
    ({"context_type": "BOOK", "reference_id": "1"}, None),
    ({"context_type": "MONEY_MOVES_ARTICLE", "reference_id": "orcl"}, None),
    ({"context_type": "PORTFOLIO", "reference_id": "ORCL", "stock_id": "ORCL"}, None),
    ({"context_type": "UPDATES_SCOPE", "reference_id": "__MARKET__"}, None),
    # Not known, not a name, not a row, nothing to look for.
    ({"context_type": "STOCK", "reference_id": "ZZZZ"}, None),
    ({"context_type": "STOCK", "reference_id": "NAMELESS"}, None),
    ({"context_type": "STOCK", "reference_id": "ODD"}, None),
    ({"context_type": "STOCK", "reference_id": "BROKEN"}, None),
    ({"context_type": "STOCK", "reference_id": "|"}, None),
    ({"context_type": 7, "reference_id": 9}, None), ({}, None),
])
def test_a_chat_carries_the_name_of_what_it_is_about(monkeypatch, row, want):
    _universe(monkeypatch, _LIST)
    assert chat_mod._subject_name(row) == want


def test_a_company_the_price_list_leaves_out_still_has_its_name(monkeypatch):
    """2026-12-31: the price list holds the three big exchanges from $50M, so a chat about Nestlé was
    not found by "nestle". The directory of everything traded is read as it is held: no refresh."""
    from app.services import stock_search_service

    monkeypatch.setattr(stock_search_service, "_schedule_refresh",
                        lambda *_a: pytest.fail("a list of chats may not start a read"))
    chat = {"context_type": "STOCK", "reference_id": "NSRGY"}
    _universe(monkeypatch, _LIST, {"NSRGY": "Nestlé S.A.", "ORCL": "Oracle Corp"})
    assert chat_mod._subject_name(chat) == "Nestlé S.A."
    assert chat_mod._subject_name({**chat, "reference_id": "ORCL"}) == "Oracle Corporation"
    assert chat_mod._subject_name({**chat, "reference_id": "ZZZZ"}) is None
    _universe(monkeypatch, _LIST)
    assert chat_mod._subject_name(chat) is None


@pytest.mark.parametrize("universe", [None, {}, [], "x"])
def test_a_missing_price_list_costs_the_name_and_nothing_else(monkeypatch, universe):
    _universe(monkeypatch, universe)
    assert chat_mod._subject_name({"context_type": "STOCK", "reference_id": "ORCL"}) is None


@pytest.mark.asyncio
async def test_the_names_stay_while_the_price_list_cannot_be_rebuilt(monkeypatch):
    """A stale list is dropped before its rebuild. While the price source was down the history lost
    its names, and a stored fund card showed the wrong size again."""
    monkeypatch.setattr(price_service, "_cache", {})
    monkeypatch.setattr(price_service, "_inflight", {})
    service = price_service.PriceService.__new__(price_service.PriceService)
    rows = [{"symbol": "ORCL", "companyName": "Oracle Corporation", "price": 1.0}]
    monkeypatch.setattr(service, "_fetch_universe_pages", AsyncMock(return_value=rows), raising=True)
    await service._get_universe()
    chat = {"context_type": "STOCK", "reference_id": "ORCL"}
    assert chat_mod._subject_name(chat) == "Oracle Corporation"

    stamp, held = price_service._cache[price_service._UNIVERSE_KEY]
    price_service._cache[price_service._UNIVERSE_KEY] = (stamp - 2 * price_service._UNIVERSE_CLOSED_TTL, held)
    monkeypatch.setattr(service, "_fetch_universe_pages", AsyncMock(side_effect=RuntimeError("down")))
    for _ in range(2):                       # the failure, and the pause that remembers it
        with pytest.raises(Exception):
            await service._get_universe()    # a price is still never served from the old list
    assert price_service._UNIVERSE_KEY not in price_service._cache
    assert chat_mod._subject_name(chat) == "Oracle Corporation"

    newer = [{"symbol": "ORCL", "companyName": "Oracle Holdings", "price": 1.0}]
    price_service._cache.pop(price_service._UNIVERSE_DEGRADED_KEY)
    monkeypatch.setattr(service, "_fetch_universe_pages", AsyncMock(return_value=newer))
    await service._get_universe()
    assert chat_mod._subject_name(chat) == "Oracle Holdings", "the newest list wins"


@pytest.mark.parametrize("row, want", [
    ({"context_type": "STOCK", "reference_id": "GOOGL"}, ["google", "youtube"]),
    ({"context_type": "TICKER_REPORT", "reference_id": "KO|warren_buffett"}, ["coke"]),
    ({"context_type": "CRYPTO", "reference_id": "BNBUSD"}, ["binance", "binance coin"]),
    ({"context_type": "STOCK", "reference_id": "ORCL"}, None),          # its own name says it
    ({"context_type": "STOCK", "reference_id": "ZZZZ"}, None),
    ({"context_type": "BOOK", "reference_id": "1"}, None),
])
def test_a_chat_carries_what_people_call_its_company(monkeypatch, row, want):
    _universe(monkeypatch, {**_LIST, "GOOGL": {"companyName": "Alphabet Inc."},
                            "KO": {"companyName": "The Coca-Cola Company"}})
    session = chat_mod._row_to_session({"id": _SESSION, "created_at": "2026-12-20T10:00:00+00:00", **row})
    assert session.subject_aliases == want


def test_every_everyday_name_leads_back_to_its_company():
    from app.services import search_name_index as names

    for everyday, companies in names.EVERYDAY_COMPANIES.items():
        for company in companies:
            assert everyday in names.everyday_names_of(company), (everyday, company)
    for junk in (None, "", "  ", "Oracle Corporation", 7):
        assert names.everyday_names_of(junk) == []


def test_a_name_that_cannot_be_read_never_fails_the_list(monkeypatch, caplog):
    def _boom():
        raise RuntimeError("price list half built")

    monkeypatch.setattr(price_service, "peek_universe", _boom)
    row = {"id": _SESSION, "session_type": "STOCK", "context_type": "STOCK", "reference_id": "ORCL",
           "created_at": "2026-12-20T10:00:00+00:00"}
    with caplog.at_level("WARNING"):
        session = chat_mod._row_to_session(row)
    assert session.subject_name is None and session.subject_aliases is None
    assert session.reference_id == "ORCL"
    assert _SESSION in caplog.text


@pytest.mark.asyncio
async def test_the_list_of_chats_carries_the_names_and_reads_nothing_more(monkeypatch):
    _universe(monkeypatch, _LIST)
    asked = []
    row = {"id": _SESSION, "title": "What could go wrong?", "session_type": "STOCK",
           "stock_id": "ORCL", "context_type": "STOCK", "reference_id": "ORCL", "message_count": 2,
           "created_at": "2026-12-20T10:00:00+00:00"}

    class _ListDb(_Db):
        def table(self, name):
            asked.append(name)
            q = _Query(self, name)
            q.execute = lambda: SimpleNamespace(data=[dict(row), {**row, "id": "b", "title": None}])
            return q

    page = await chat_mod.list_chat_sessions(limit=50, offset=0, user=_USER, supabase=_ListDb())
    assert [s.subject_name for s in page.sessions] == ["Oracle Corporation"] * 2
    assert asked == ["chat_sessions"], "a name is never worth another read"


def test_an_older_answer_without_the_name_still_validates():
    fields = {"id": "a", "session_type": "NORMAL", "created_at": "2026-12-20T10:00:00+00:00"}
    fields = {k: v for k, v in fields.items() if k in ChatSessionResponse.model_fields}
    older = ChatSessionResponse.model_validate(fields)
    assert older.subject_name is None and older.subject_aliases is None


# ══ C4 — the credits message ══════════════════════════════════════════════════════════════════

def test_the_credits_message_offers_what_the_button_opens():
    text = _USER_MESSAGES[ErrorCode.INSUFFICIENT_CREDITS]
    assert "Add credits" in text and "monthly reset" in text
    assert not re.search(r"upgrade|tier", text, re.I), text
