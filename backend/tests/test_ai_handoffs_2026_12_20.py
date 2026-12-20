"""The pieces that join the 2026-12-20 AI fix batches: app text and unloaded figures never enter
the shared brief cache, a merge hands its views to the continuation, a lens that only said "let me
check" gives no answer, tool failures name no vendor, and an unmeasured change is left out.

Hermetic: no network, no Supabase."""

import asyncio
import inspect
import logging
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.api.v1.endpoints import stocks
from app.services import chat_service as cs
from app.utils.market_hours import ET
from app.services import commodity_service as cms
from app.services import index_service as ixs
from app.services.chat_context_resolver import _index_macro_line, _price
from app.services.chat_service import ChatService, _price_level, _upstream_error
from tests.test_ai_context_2026_12_20 import _index
from tests.test_ai_service_2026_12_20 import _PREAMBLE, _drain, _synth


def _svc():
    return ChatService.__new__(ChatService)


@pytest.mark.asyncio
async def test_tab_text_reaches_the_turn_and_bars_the_shared_cache(monkeypatch):
    detail = _index()
    monkeypatch.setattr(ixs, "get_index_service", lambda: type(
        "S", (), {"get_index_detail": lambda self, symbol: asyncio.sleep(0, detail)})())
    out = {}
    text = "TECHNICAL: Signal=Buy, Gauge=0.7\nUser is viewing the Analysis tab"
    block, _, _, cache_safe, _ = await _svc()._resolve_grounding(
        "INDEX", "^GSPC", text, "u1", False, meta_out=out)
    assert "Signal=Buy" in block and cache_safe is False and out == {}
    block, _, _, cache_safe, _ = await _svc()._resolve_grounding("INDEX", "^GSPC", None, "u1", False)
    assert "Signal=Buy" not in block and cache_safe is True


@pytest.mark.asyncio
async def test_a_brief_without_its_figures_bars_the_shared_cache(monkeypatch):
    class _Down:
        async def get_commodity_detail(self, symbol):
            raise RuntimeError("down")
    monkeypatch.setattr(cms, "get_commodity_service", lambda: _Down())
    out = {}
    block, _, _, cache_safe, _ = await _svc()._resolve_grounding(
        "COMMODITY", "GCUSD", None, "u1", False, meta_out=out)
    assert "NOT LOADED" in block and cache_safe is False and out == {}


@pytest.mark.asyncio
async def test_a_merge_hands_its_views_to_the_continuation():
    svc, _ = _synth(lambda sys: [("answer", "Margins rose to 45.6%.")])
    signals, _ = await _drain(svc)
    assert signals["perspectives"].count("Margins rose to 45.6%.") == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("after", [[], [("answer", "\n")]])
async def test_a_lens_that_only_said_let_me_check_gives_no_answer(after):
    tool = {"name": "get_stock_chart_data", "args": {}, "result": {"ok": 1}}
    svc, prompts = _synth(lambda sys: (
        [("answer", _PREAMBLE), ("tool", tool), *after] if "fundamentals" in sys.lower()
        else [("tool", tool), ("answer", "Short but real.")]))
    signals, _ = await _drain(svc)
    assert signals["degraded"] == "partial_specialists"
    assert prompts and _PREAMBLE not in prompts[0] and "Short but real." in prompts[0]


def test_a_failed_read_names_no_vendor_to_the_model_but_is_logged(caplog):
    with caplog.at_level(logging.WARNING):
        out = _upstream_error(RuntimeError("https://financialmodelingprep.com/stable/quote 503"))
    assert out == {"error": "this data could not be loaded right now", "upstream": True}
    assert "RuntimeError" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("day, week", [(True, True), (False, True), (True, False), (False, False)])
async def test_an_unmeasured_news_change_never_reaches_the_model_as_zero(monkeypatch, day, week):
    payload = {"news_articles": 3, "news_articles_change": 0.0, "news_articles_change_7d": 0.0,
               "news_change_known": day, "news_change_7d_known": week}

    class _S:
        async def get_sentiment(self, *a, **k):
            return SimpleNamespace(model_dump=lambda: dict(payload))
    monkeypatch.setattr("app.services.sentiment_service.get_sentiment_service", lambda: _S())
    out = await _svc()._fetch_sentiment_data("AAPL")
    assert ("news_articles_change" in out) is day
    assert ("news_articles_change_7d" in out) is week
    assert not any(k.endswith("_known") for k in out)


@pytest.mark.parametrize("v", [0.5734, 0.045, 0.00001234, 1.0, 104321.5])
def test_the_lead_line_and_the_quote_line_print_one_price(v):
    assert _price(v) == _price_level(v)


@pytest.mark.parametrize("v", [0, 0.0, -1, None, True, float("nan"), float("inf"), "12"])
def test_a_price_that_is_not_one_is_left_out(v):
    assert _price(v) is None


def test_the_economic_card_keeps_both_dated_readings():
    text = ("Inflation (CPI) was 3.7% over 12 months as of November 2026; core inflation was 3.1% "
            "over 12 months as of November 2026. " + "Prices are still rising faster than the 2% goal "
            "the central bank has set. SECOND-READING")
    line = _index_macro_line({"snapshots_data": {"macro_forecast": {"indicators": [
        {"title": "Inflation", "signal": "caution", "description": text}]}}})
    assert "SECOND-READING" in line and "not dated" not in line


def _quote(**over):
    return {"price": 4812.0, "change": 12.0, "changePercentage": 0.25, "name": "X",
            "currency": "USD", "exchange": "NASDAQ", "avgVolume": 10, **over}


@pytest.mark.asyncio
@pytest.mark.parametrize("over, currency, dot_known", [
    ({}, "USD", True), ({"exchange": None}, "USD", True), ({"exchange": " nyse "}, "USD", True),
    ({"exchange": "OTC"}, "USD", True), ({"exchange": "LSE", "currency": "GBp"}, "GBX", False),
    ({"exchange": "LSE", "currency": "USD"}, "USD", False),
    ({"exchange": "TAI", "currency": "TWD"}, "TWD", False),
    ({"exchange": "TSX", "currency": "CAD"}, "CAD", True),      # New York hours
])
async def test_a_foreign_listing_gets_no_us_clock_and_pence_are_not_pounds(
        monkeypatch, over, currency, dot_known):
    svc = _svc()

    class _F:
        async def get_historical_prices(self, *a, **k):
            return []
    svc.fmp = _F()

    class _P:
        async def get_quote(self, *a, **k):
            return _quote(**over)
    monkeypatch.setattr(cs, "price_source", lambda *a, **k: _P())

    async def _live(*a, **k):
        return None
    monkeypatch.setattr(cs, "get_delisted", _live)
    out = await svc._fetch_stock_widget_data("ZZZ")
    assert out["currency"] == currency
    assert (out["is_market_open"] is not None) is dot_known


@pytest.mark.asyncio
@pytest.mark.parametrize("feed, status", [
    ({"articles": [], "fetch_failed": True}, 502),
    ({"articles": []}, 200),
    ({"articles": [], "fetch_failed": False}, 200),
])
async def test_a_stock_news_outage_is_an_error_and_a_quiet_feed_is_not(monkeypatch, feed, status):
    class _N:
        async def get_ticker_news(self, *a, **k):
            return feed
    monkeypatch.setattr("app.services.news_cache_service.get_news_cache_service", lambda: _N())
    out = await stocks.get_stock_news("AAPL", 20)
    assert getattr(out, "status_code", 200) == status


# ── Real answers, 2026-12-20: Bitcoin as a stablecoin, a made-up ticker as an outage ──────────

@pytest.mark.parametrize("raw, want", [
    ("BTCUSD", "BTC"), ("btcusd ", "BTC"), ("BTC", "BTC"), ("SUIUSD", "SUI"), ("TUSD", "TUSD"),
    ("PYUSD", "PYUSD"), ("USD", "USD"), ("USDT", "USDT"), ("FDUSD", "FDUSD"), ("NEWCOINUSD", "NEWCOINUSD"),
])
def test_a_coins_pair_never_becomes_another_token(raw, want):
    from app.services.crypto_service import _bare_coin
    assert _bare_coin(raw) == want


@pytest.mark.asyncio
async def test_the_crypto_build_looks_up_the_bare_coin(monkeypatch):
    from app.services import crypto_service as crs
    seen = []

    class _Stop(Exception):
        pass

    def _facts(self, symbol):
        seen.append(symbol)
        raise _Stop()
    monkeypatch.setattr(crs.CryptoService, "_get_coin_fundamentals", _facts)
    svc = crs.CryptoService.__new__(crs.CryptoService)
    with pytest.raises(_Stop):
        await svc.get_crypto_detail("BTCUSD")
    assert seen == ["BTC"]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, unknown", [({}, True), (None, True), ({"price": 1.0}, False),
                                             (RuntimeError("503"), False)])
async def test_only_an_answered_absence_makes_a_ticker_unknown(monkeypatch, answer, unknown):
    from app.services import chat_financials_tool as cft

    class _P:
        async def get_quote_strict(self, sym):
            if isinstance(answer, Exception):
                raise answer
            return answer
    monkeypatch.setattr(cft, "price_source", lambda *a: _P())
    assert await cft._is_unknown_symbol("ZZZQQ") is unknown


@pytest.mark.asyncio
@pytest.mark.parametrize("unknown", [True, False])
async def test_a_made_up_ticker_is_not_an_outage(monkeypatch, unknown):
    from app.services import chat_financials_tool as cft

    async def _none(sym, names):
        return {}, {n: "failed" for n in names}

    async def _u(sym):
        return unknown
    monkeypatch.setattr(cft, "_gather_sources", _none)
    monkeypatch.setattr(cft, "_is_unknown_symbol", _u)
    out = await cft._build("ZZZQQ", "valuation")
    assert ("upstream" in out) is (not unknown)
    assert ("no listed company" in out["error"]) is unknown and "fetch" not in out["error"]


# ── Second pass, content audit 2026-12-20 ─────────────────────────────────────────────────────

def _freeze_et(monkeypatch, now):
    """Sunday beside Friday's numbers, or a weekday evening beside its own."""
    from app.services import chat_service as cs
    real = cs.last_regular_session

    class _DT(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)
    monkeypatch.setattr(cs, "datetime", _DT)
    monkeypatch.setattr(cs, "last_regular_session", lambda n=None: real(now))


@pytest.mark.parametrize("now, words", [
    (datetime(2026, 12, 20, 14, tzinfo=ET), "Friday, Dec 18, not from today."),     # Sunday
    (datetime(2026, 12, 21, 8, tzinfo=ET), "Friday, Dec 18, not from today."),      # pre-market
    (datetime(2026, 12, 21, 18, tzinfo=ET), "Monday, Dec 21, which has ended."),    # evening
])
def test_a_closed_markets_numbers_name_their_session(monkeypatch, now, words):
    from app.services.chat_service import ChatService
    _freeze_et(monkeypatch, now)
    card = {"widget_type": "stock_chart", "ticker": "MSFT", "current_price": 452.15, "change": 12.95,
            "change_percent": 2.95, "currency": "USD", "is_market_open": False}
    assert words in ChatService._widget_grounding_line(card)
    for other in (True, None):      # live, and a venue whose hours are not known
        assert "regular session of" not in ChatService._widget_grounding_line(
            {**card, "is_market_open": other})


def test_the_quote_the_model_reads_has_a_day_and_no_invented_zero():
    from app.services.agents.chat_tools import _for_the_model
    card = {"ticker": "X", "current_price": 10.0, "volume": 0, "avg_volume": 0, "is_market_open": False}
    out = _for_the_model(card)
    assert "volume" not in out and "avg_volume" not in out and "never say it is zero" in out["volume_note"]
    assert out["session_date"] and card["volume"] == 0      # the card keeps its own numbers
    live = _for_the_model({"current_price": 1.0, "volume": 5, "avg_volume": 4, "is_market_open": True})
    assert live == {"current_price": 1.0, "volume": 5, "avg_volume": 4, "is_market_open": True}
    err = {"error": "x"}
    assert _for_the_model(err) is err


def _mood(**over):
    return {"symbol": "MSFT", "mood_score": 50, "last_24h_mood": "neutral", "mood_score_7d": 50,
            "last_7d_mood": "neutral", "social_mentions": 0.0, "social_mentions_change": 0.0,
            "social_mentions_7d": 0.0, "social_mentions_change_7d": 0.0, "news_articles": 0,
            "news_known": True, "social_mentions_known": True, "social_mentions_7d_known": True,
            "mood_known": True, "mood_7d_known": True, **over}


def test_an_unmeasured_mood_is_never_neutral():
    from app.services.chat_service import _measured_sentiment
    none = _measured_sentiment(_mood(mood_known=False, mood_7d_known=False, news_known=False))
    assert none["available"] is False and none["upstream"] is True and "mood_score" not in none
    quiet = _measured_sentiment(_mood(mood_known=False, mood_7d_known=False))
    assert quiet["available"] is False and "upstream" not in quiet     # answered: nothing there
    half = _measured_sentiment(_mood(mood_known=False, social_mentions_known=False))
    assert "mood_score" not in half and half["mood_score_7d"] == 50
    assert "social_mentions_change" not in half and "social_mentions_change_7d" in half
    full = _measured_sentiment(_mood())
    assert full["mood_score"] == 50 and full["social_mentions"] == 0.0 and "mood_known" not in full


@pytest.mark.parametrize("text, limit, want", [
    ("short", 500, "short"),
    ("It sells things. It made $12.45 billion in sales", 36, "It sells things."),
    ("It made a total of $12.45 billion in sales", 26, "It made a total of..."),
    ("It made 41,000 cars", 12, "It made..."),
    ("Apple Inc. designs phones and more phones", 20, "Apple Inc. designs..."),
])
def test_a_description_is_never_cut_inside_a_figure(text, limit, want):
    from app.services.chat_service import _cut_words
    assert _cut_words(text, limit) == want


def test_a_loaded_commodity_screen_says_what_its_price_is():
    from app.services.chat_context_resolver import ChatContextResolver
    gold = ChatContextResolver._commodity_price_basis("GCUSD")
    assert "share price of the fund GLD" in gold and "not the commodity's own price" in gold


def test_macro_wording_is_one_rule_only_when_answering_first():
    from app.services.agents import chat_tools as ct
    src = inspect.getsource(ct)
    assert "'for <period>', else 'as of <date>'" in src


@pytest.mark.asyncio
async def test_an_index_question_is_not_sent_to_a_tool_without_levels():
    from app.services import chat_profile_tool as cpt
    out = await cpt._fetch("^GSPC", "^GSPC", "INDEX")
    assert "Index levels in points are not in Caydex data" in out["note"]


# ── Second pass, integration and missed-bug audits 2026-12-20 ─────────────────────────────────

@pytest.mark.parametrize("raw, want", [("GBp", "GBX"), (" GBp ", "GBX"), ("GBP", "GBP"),
                                       ("usd", "USD"), (None, None), (5, None)])
def test_the_real_quote_keeps_pence_apart_from_pounds(raw, want):
    """The chat card's own test fed it a raw "GBp" that the price service never sent."""
    from app.services.price_service import PriceService
    from app.services.stock_overview_service import key_stats_currencies
    quote = PriceService._from_profile({"symbol": "VOD.L", "price": 72.5, "currency": raw, "exchange": "LSE"})
    assert quote.get("currency") == want
    trading, statements = key_stats_currencies({"currency": raw}, quote, [{"reportedCurrency": "GBP"}])
    assert trading == want and statements == "GBP"


@pytest.mark.parametrize("q", [
    "How much of my portfolio should be in NVDA?", "What should I do with my NVDA shares?",
    "Is it a good time to get into gold?", "Sell or hold PLTR?", "Hold or fold on INTC?",
    "Put $5k in VOO or bonds?", "Should I put $5,000 into VOO?", "Is KO good for my retirement?",
    "Should I have my money in SPY or QQQ?", "Would it be wise to exit ARKK?",
])
def test_a_question_about_the_users_own_money_keeps_the_advice_note(q):
    from app.services.chat_intent import is_trade_intent
    assert is_trade_intent(q)


@pytest.mark.parametrize("q", [
    "How much of my portfolio is in NVDA?", "What should I do with my watchlist?",
    "Should I put AAPL into the comparison?", "How much money did Apple put into buybacks?",
    "Is Apple good for the environment?", "Did Berkshire move $5B into Alphabet?",
    "What did the company put into R&D?", "Is debt good for a company's growth?",
])
def test_a_plain_fact_question_gets_no_advice_note(q):
    from app.services.chat_intent import is_trade_intent
    assert not is_trade_intent(q)


def test_the_news_tab_never_costs_the_index_its_figures():
    import inspect as _i
    from app.services.chat_context_resolver import ChatContextResolver
    src = _i.getsource(ChatContextResolver._resolve_index)
    assert src.index("_screen_stats(payload)") < src.index("_index_macro_line(payload)")


@pytest.mark.parametrize("screen", ["ETFDetailView", "CryptoDetailView", "IndexDetailView"])
def test_the_deep_analysis_button_always_opens_the_chat(screen):
    from pathlib import Path
    src = (Path(__file__).resolve().parents[2] / f"frontend/ios/ios/Views/Screens/{screen}.swift").read_text()
    at = src.index('firstMessage: "Give me a comprehensive')
    body = "\n".join(l for l in src[at - 120:at + 900].splitlines() if not l.strip().startswith("//"))
    assert "_ = chatViewModel.startNewConversation(" in body and "if seeded" not in body
    assert body.index("showAIChat = true") > body.index("referenceId:")


@pytest.mark.asyncio
@pytest.mark.parametrize("web", [True, False])
async def test_a_web_card_a_lens_read_never_reaches_the_continuation(web):
    tool = {"name": "explain_price_move", "args": {}, "result": {"ok": 1, "web_assisted": web}}
    svc, _ = _synth(lambda sys: [("tool", tool), ("answer", "Reuters says X moved it.")])
    signals, _ = await _drain(svc)
    assert ("perspectives" in signals) is not web
