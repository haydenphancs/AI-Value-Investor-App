"""The Holdings / Market widget always shows the session's Insight title (2026-12-08).

Owner: "i need the widget always show the insight title" — "Every sentiment (Recommended)";
"and it's industry increase or decrease depends on the ticker" — "Crypto market line
(Recommended)".

TestFlight 2026-12-08: SOL −4.08% read "No clear catalyst in today's news." while the Updates
Insights card for SOLUSD, same session, read "Solana sees mixed signals from network activity
and security concerns" under a NEUTRAL pill. The strict gate (`detect_news_lean`, step 4)
refuses Neutral. The widget now passes `always_title=True`; Ask Cay AI keeps the strict gate.

A coin has no industry, so its group line is Bitcoin's own 24 h move from the Home pulse
tile's shared cache ("Bitcoin fell 2.1%; SOL moved with it."), never for Bitcoin itself.
Hermetic: quotes, context, cards and the Bitcoin tile are stubbed.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from app.services import widget_movers_service as wm
from app.services.daily_move_attribution import (
    CARD_TITLE_TAGS,
    NEWS_LEAN_TAGS,
    CauseKind,
    NewsLean,
    attribute,
    detect_news_lean,
)
from app.services.widget_movers_service import (
    WidgetMoversService,
    _crypto_group_change,
    _crypto_group_for,
    _MarketContext,
    rank_movers,
)

WED = date(2026, 12, 8)
SOL_TITLE = "Solana sees mixed signals from network activity and security concerns"


def _sol_card(sentiment="Neutral", headline=SOL_TITLE, generated_at="2026-12-08T13:48:00Z",
              move=None):
    card = {"scope": "SOLUSD", "headline": headline, "sentiment": sentiment,
            "generated_at": generated_at, "ai_generated": True, "bullets": ["a"]}
    if move is not None:
        card["move"] = {"kind": move[0], "direction": move[1]}
    return card


def _btc_tile(change=-2.1, known=True, symbol="BTCUSD"):
    return SimpleNamespace(symbol=symbol, change_percent=change, change_known=known)


def _ranked(sol=-4.08, btc=None):
    rows = [{"ticker": "SOLUSD", "change_percent": sol, "price": 132.0},
            {"ticker": "CRM", "change_percent": 1.51, "price": 330.0,
             "change_session": WED.isoformat()}]
    if btc is not None:
        rows.append({"ticker": "BTCUSD", "change_percent": btc, "price": 90000.0})
    return rank_movers(rows, basis="abs_change")


def _payload(monkeypatch, *, cards, btc_change=-2.1, ranked=None):
    monkeypatch.setattr(wm, "session_trading_date", lambda now=None: WED)
    monkeypatch.setattr(wm, "_et_calendar_day", lambda: WED)
    monkeypatch.setattr(wm, "session_label", lambda now=None: "Open")
    ctx = _MarketContext(news_available=True, crypto_group_change=btc_change)
    return WidgetMoversService()._payload(
        mode="portfolio", ranked=ranked or _ranked(), cards=cards, ctx=ctx,
        basket=None, holdings_count=12,
    )


# ── the screenshot ──────────────────────────────────────────────────────────────


def test_the_sol_tile_shows_the_neutral_insight_title_and_the_bitcoin_line(monkeypatch):
    head = _payload(monkeypatch, cards={"SOLUSD": _sol_card()}).headline_mover
    assert head.ticker == "SOLUSD"
    assert head.cause.kind == "company_news"
    assert head.cause.tag == "Neutral News"
    assert head.cause.detail == SOL_TITLE + "."
    assert head.cause.note == "Bitcoin fell 2.1%."
    assert head.context.industry_name == "Bitcoin"
    assert head.context.industry_change_percent == -2.1
    assert head.cause_card is True
    assert "No clear catalyst" not in head.cause.detail


@pytest.mark.parametrize("sentiment,tag", [("Bearish", "Bearish News"),
                                           ("Bullish", "Bullish News"),
                                           ("Neutral", "Neutral News"),
                                           ("Mixed", "News")])
def test_every_sentiment_is_the_title_with_its_own_badge(monkeypatch, sentiment, tag):
    head = _payload(monkeypatch, cards={"SOLUSD": _sol_card(sentiment)}).headline_mover
    assert head.cause.kind == "company_news" and head.cause.tag == tag
    assert head.cause.detail == SOL_TITLE + "."


def test_bitcoin_the_other_way_says_so(monkeypatch):
    head = _payload(monkeypatch, cards={"SOLUSD": _sol_card()}, btc_change=1.5).headline_mover
    assert head.cause.note == "Bitcoin rose 1.5%; SOL went the other way."


def test_bitcoin_in_line_says_the_coin_moved_with_it_by_its_drawn_name(monkeypatch):
    head = _payload(monkeypatch, cards={"SOLUSD": _sol_card()}, btc_change=-3.9).headline_mover
    assert head.cause.note == "Bitcoin fell 3.9%; SOL moved with it."


def test_no_card_with_bitcoin_in_line_is_a_group_cause(monkeypatch):
    head = _payload(monkeypatch, cards={"SOLUSD": None}, btc_change=-3.9).headline_mover
    assert head.cause.kind == "sector", head.cause
    assert "Bitcoin" in head.cause.detail and "SOLUSD" not in head.cause.detail


def test_an_unknown_bitcoin_move_draws_no_group_line(monkeypatch):
    head = _payload(monkeypatch, cards={"SOLUSD": _sol_card()}, btc_change=None).headline_mover
    assert head.cause.detail == SOL_TITLE + "."
    assert head.cause.note is None
    assert head.context.industry_name is None


def test_bitcoin_never_gets_a_line_about_itself(monkeypatch):
    out = _payload(monkeypatch, cards={"SOLUSD": None}, btc_change=-6.0,
                   ranked=_ranked(sol=-1.0, btc=-6.0))
    btc = out.headline_mover
    assert btc.ticker == "BTCUSD"
    assert btc.context.industry_name is None
    assert "Bitcoin fell" not in btc.cause.detail


# ── the kept gates ──────────────────────────────────────────────────────────────


def test_a_no_cause_move_card_is_never_the_title(monkeypatch):
    card = _sol_card(headline="No news yet explains Solana's move", move=("none", "down"))
    head = _payload(monkeypatch, cards={"SOLUSD": card}).headline_mover
    assert head.cause.kind != "company_news"
    assert "No news yet" not in head.cause.detail


def test_a_card_from_another_day_is_not_todays_title(monkeypatch):
    head = _payload(monkeypatch, cards={"SOLUSD": _sol_card(
        generated_at="2026-12-07T13:48:00Z")}).headline_mover
    assert head.cause.kind != "company_news"
    assert SOL_TITLE not in head.cause.detail


def test_a_non_ai_card_is_not_a_title(monkeypatch):
    card = {**_sol_card(), "ai_generated": False}
    head = _payload(monkeypatch, cards={"SOLUSD": card}).headline_mover
    assert SOL_TITLE not in head.cause.detail


# ── the pure gate: widget vs chat ───────────────────────────────────────────────


def _lean(sentiment="Neutral", headline=SOL_TITLE, move_kind=None, move_direction=None):
    return NewsLean(headline=headline, sentiment=sentiment, subject_terms=("SOLUSD", "Solana"),
                    generated_at="2026-12-08T13:48:00Z", rolling=True, day=WED,
                    move_kind=move_kind, move_direction=move_direction)


def test_the_strict_default_still_refuses_neutral_for_chat():
    hit, leaned = detect_news_lean("SOLUSD", -4.08, None, WED, _lean())
    assert hit is None and leaned is None
    a = attribute(ticker="SOLUSD", change_percent=-4.08, today=WED, news_lean=_lean(),
                  had_news=True)
    assert a.kind == CauseKind.NONE


def test_always_title_keeps_leaned_only_when_the_sentiment_agrees():
    hit, leaned = detect_news_lean("SOLUSD", -4.08, None, WED, _lean(), always_title=True)
    assert hit is not None and hit.tag == "Neutral News" and leaned is None
    hit, leaned = detect_news_lean("SOLUSD", -4.08, None, WED, _lean("Bearish"), always_title=True)
    assert leaned == "bearish"
    hit, leaned = detect_news_lean("SOLUSD", -4.08, None, WED, _lean("Bullish"), always_title=True)
    assert hit.tag == "Bullish News" and leaned is None


def test_always_title_withholds_a_market_card_the_index_contradicts():
    lean = _lean("Bearish", headline="Solana moves with the broader market on rate fears",
                 move_kind="market", move_direction="down")
    hit, leaned = detect_news_lean("SOLUSD", -4.08, None, WED, lean,
                                   market_change=1.2, always_title=True)
    assert hit is None and leaned == "bearish"


def test_a_flat_move_is_never_titled():
    hit, _ = detect_news_lean("SOLUSD", 0.001, None, WED, _lean(), always_title=True)
    assert hit is None


def test_the_chat_tags_are_unchanged():
    assert NEWS_LEAN_TAGS == {"bearish": "Bearish News", "bullish": "Bullish News"}
    assert CARD_TITLE_TAGS["neutral"] == "Neutral News"


# ── the Bitcoin tile reader ─────────────────────────────────────────────────────


@pytest.mark.parametrize("tile,want", [
    (None, None),
    (_btc_tile(-2.1), -2.1),
    (_btc_tile(0.0, known=False), None),               # an unknown move travels as 0.0
    (_btc_tile(-2.1, symbol="ETHUSD"), None),
    (_btc_tile(float("nan")), None),
    (_btc_tile(None), None),
    (SimpleNamespace(), None),
])
def test_the_bitcoin_change_is_read_only_when_measured(tile, want):
    assert _crypto_group_change(tile) == want


@pytest.mark.parametrize("raw,want", [("SOLUSD", "SOL"), ("BTCUSD", "BTC"), ("USD", "USD"),
                                      ("AAPL", "AAPL"), ("", "")])
def test_the_display_ticker_matches_ios(raw, want):
    assert wm._display_ticker(raw) == want


def test_bitcoin_is_never_its_own_group():
    assert _crypto_group_for("BTCUSD", -2.0) == (None, None)
    assert _crypto_group_for("btcusd", -2.0) == (None, None)
    assert _crypto_group_for("SOLUSD", None) == (None, None)
    assert _crypto_group_for("SOLUSD", -2.0) == ("Bitcoin", -2.0)


# ── the portfolio build reads the shared tile only when a non-BTC coin is drawn ─


def _service(monkeypatch, ranked, tile_result):
    monkeypatch.setattr(wm, "session_trading_date", lambda now=None: WED)
    monkeypatch.setattr(wm, "_et_calendar_day", lambda: WED)
    monkeypatch.setattr(wm, "session_label", lambda now=None: "Open")
    monkeypatch.setattr(wm, "session_phase", lambda now=None: "regular")
    monkeypatch.setattr(wm, "_utc_now", lambda: datetime(2026, 12, 8, 16, tzinfo=timezone.utc))
    svc = WidgetMoversService()
    calls = []
    spy = {"SPY": {"symbol": "SPY", "price": 650.0, "changePercentage": -0.3,
                   "changeSession": WED.isoformat()}}

    async def _rank_and_read(tickers, **kwargs):
        return list(ranked), {"SOLUSD": _sol_card()}, True, dict(spy)

    async def _market_context(tickers, index_rows, session_date):
        return _MarketContext(news_available=True).for_tickers({}, session_date, index_rows)

    async def _empty(*a, **k):
        return {}

    async def _none(*a, **k):
        return None

    async def _tile():
        calls.append(1)
        if isinstance(tile_result, BaseException):
            raise tile_result
        return tile_result

    monkeypatch.setattr(svc, "_rank_and_read", _rank_and_read)
    monkeypatch.setattr(svc, "_market_context", _market_context)
    monkeypatch.setattr(svc, "_sectors", _empty)
    monkeypatch.setattr(svc, "_head_grades", _none)
    monkeypatch.setattr(svc, "_crypto_tile", _tile)
    return svc, calls


@pytest.mark.asyncio
async def test_the_portfolio_build_draws_the_bitcoin_line(monkeypatch):
    svc, calls = _service(monkeypatch, _ranked(), _btc_tile(-2.1))
    out = await svc._build_portfolio("u1", ["SOLUSD", "CRM"])
    assert calls == [1]
    head = out.headline_mover
    assert head.cause.detail == SOL_TITLE + "." and head.cause.tag == "Neutral News"
    assert head.cause.note == "Bitcoin fell 2.1%."


@pytest.mark.asyncio
async def test_a_failed_bitcoin_read_costs_only_the_line(monkeypatch, caplog):
    svc, calls = _service(monkeypatch, _ranked(), RuntimeError("pulse down"))
    out = await svc._build_portfolio("u1", ["SOLUSD", "CRM"])
    head = out.headline_mover
    assert head.cause.detail == SOL_TITLE + "." and head.cause.note is None
    assert any("Bitcoin tile read failed" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_no_coin_on_the_tile_means_no_bitcoin_read(monkeypatch):
    stocks = rank_movers([{"ticker": "CRM", "change_percent": 1.51, "price": 330.0,
                           "change_session": WED.isoformat()}], basis="abs_change")
    svc, calls = _service(monkeypatch, stocks, _btc_tile())
    await svc._build_portfolio("u1", ["CRM"])
    assert calls == []


@pytest.mark.asyncio
async def test_a_held_bitcoin_is_the_group_figure_with_no_extra_read(monkeypatch):
    svc, calls = _service(monkeypatch, _ranked(sol=-4.08, btc=-3.0), _btc_tile(-9.9))
    out = await svc._build_portfolio("u1", ["SOLUSD", "CRM", "BTCUSD"])
    assert calls == []
    sol = next(m for m in [out.headline_mover, *out.top_losers, *out.runners_up]
               if m and m.ticker == "SOLUSD")
    assert sol.context.industry_change_percent == -3.0
