"""The report's delivery surfaces: the agentic loop, the PDF, the report-chat grounding and the
PDF route (deep check 2026-12-20). Every defect here shipped on a paid report."""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List

import pytest

from app.integrations import gemini
from app.services import chat_context_resolver as ccr
from app.services import pdf_charts
from app.services import pdf_report_service as pdf
from app.services.agents import fmp_tools
from app.services.agents import research_agent as ra
from app.services.agents import ticker_report_data_collector as col
from app.services.agents.persona_config import get_persona_config
from app.services.pdf_report_service import build_context, render_html
from app.utils.display_score import display_score
from app.utils.macro_threat import macro_level_unmeasured


# ── the displayed score: one rule, the iOS one ───────────────────────────────

@pytest.mark.parametrize("raw, shown", [
    (88.5, 89), (80.5, 81), (60.5, 61), (64.5, 65), (32.5, 33), (79.5, 80), (89.5, 90),
    (64.4, 64), (0.0, 0), (0.5, 1), (100.0, 100), (72, 72), (-0.5, -1), (-2.4, -2),
    (0.49999999999999994, 0), (1e300, int(1e300)),
    (None, None), (True, None), ("88.5", None), (float("nan"), None), (float("inf"), None),
])
def test_display_score_rounds_half_away_from_zero_like_ios(raw, shown):
    assert display_score(raw) == shown


def test_the_pdf_number_gauge_and_label_agree_with_the_app():
    ctx = build_context({"quality_score": 64.5, "agent": "buffett"})
    assert ctx["quality_score"] == 65
    assert ">65</text>" in ctx["charts"]["gauge"]
    assert ctx["quality_label"] == "Strong Value Profile"
    assert build_context({"quality_score": 32.5, "agent": "wood"})["quality_label"] \
        == "Weak Growth Profile"
    assert ">89</text>" in build_context({"quality_score": 88.5})["charts"]["gauge"]


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), "n/a", True, [], {}])
def test_an_unusable_score_never_breaks_the_pdf(bad):
    ctx = build_context({"quality_score": bad})
    assert ctx["quality_score"] == 0
    render_html(ctx)


def test_the_gauge_refuses_a_non_finite_value():
    assert pdf_charts.score_gauge(float("nan")) == ""
    assert pdf_charts.score_gauge(float("inf")) == ""
    assert ">100</text>" in pdf_charts.score_gauge(250)


# ── the insider flow chart ───────────────────────────────────────────────────

def _flow(*rows) -> dict:
    return {"insider_data": {"insider_flow": {"flow_data": [
        {"month": f"{i + 1:02d}/2026", "buy_volume": b, "sell_volume": s}
        for i, (b, s) in enumerate(rows)]}}}


def _axis(svg: str) -> List[str]:
    return re.findall(r'text-anchor="end"[^>]*>([^<]*)</text>', svg)


def _bar_heights(svg: str) -> List[float]:
    return [float(h) for h in re.findall(r'<rect [^>]*height="([\d.]+)"', svg)]


def test_the_insider_flow_axis_reads_shares_not_millions():
    svg = build_context(_flow((0.0, 0.0757), (0.0, 0.0613), (0.002, 0)))["charts"]["insider_flow"]
    assert _axis(svg) == ["76K", "0", "76K"]
    assert max(_bar_heights(svg)) == pytest.approx((118 - 24) / 2, abs=0.2)
    assert _axis(build_context(_flow((16.0, 2.0)))["charts"]["insider_flow"]) == ["16M", "0", "16M"]


@pytest.mark.parametrize("rows", [
    [], [(0, 0), (0.0, None)], [(None, None)], [("bad", float("nan"))], [(float("inf"), [])],
])
def test_an_empty_or_malformed_insider_flow_draws_no_chart(rows):
    ctx = build_context(_flow(*rows))
    assert ctx["charts"]["insider_flow"] == ""
    # No activity anywhere: the app's empty state (2026-12-21), never a filler under a table.
    html = render_html(ctx)
    assert "No open-market insider buys or sells in the last 12 months." in html
    assert "No insider-flow data." not in html


def test_one_bad_flow_row_costs_only_itself():
    data = _flow((0.5, 0.0), (float("nan"), "x"))
    data["insider_data"]["insider_flow"]["flow_data"] += [None, "junk", 7]
    assert _axis(build_context(data)["charts"]["insider_flow"]) == ["500K", "0", "500K"]


# ── currency on the statement charts ─────────────────────────────────────────

def _money_report(currency: Any) -> dict:
    return {
        "revenue_engine": {"reporting_currency": currency},
        "growth_chart": {"revenue_annual": [
            {"period": "2023", "value": 2.16e12}, {"period": "2024", "value": 2.89e12},
            {"period": "2025", "value": 3.809e12}]},
        # Two quarters: the app draws the capital chart only over a trend (`hasTrend`). The
        # block carries NO currency of its own here (what a stored report holds): its amounts
        # take the engine's code (tests/test_pdf_wave2c_final_2026_12_21.py pins the block's own).
        "insider_data": {"capital_allocation": {"data_points": [
            {"period": "Q4 '25", "dividend_amount": 100000.0, "buyback_amount": 0.0},
            {"period": "Q1 '26", "dividend_amount": 129700.0, "buyback_amount": 0.0}]}},
    }


def test_a_foreign_filers_charts_carry_its_currency():
    charts = build_context(_money_report("TWD"))["charts"]
    # The app's `yTicks` (2026-12-22): top snapped toward zero, the thirds, the baseline.
    assert _axis(charts["growth"]) == ["TWD 4.3T", "TWD 2.9T", "TWD 1.5T", "TWD 0"]
    # Top = the tallest quarter × 1.15 (`maxBarValue`), each tick in `SignalOfConfidenceFormat`.
    assert _axis(charts["capital_returned"]) == ["TWD 0", "TWD 75B", "TWD 149B"]
    assert "$" not in charts["growth"] + charts["capital_returned"]
    # Right-aligned at x: the widest label (7 px font, ~3.9 px a character) must stay in view.
    xs = [float(x) for x in re.findall(r'<text x="([\d.]+)" [^>]*text-anchor="end"',
                                       charts["capital_returned"])]
    assert min(xs) >= len("TWD 149B") * 3.9


@pytest.mark.parametrize("currency", ["USD", None, "", "dollars", 7, float("nan")])
def test_dollars_and_an_unknown_currency_keep_the_dollar_sign(currency):
    charts = build_context(_money_report(currency))["charts"]
    assert _axis(charts["growth"]) == ["$4.3T", "$2.9T", "$1.5T", "$0"]
    assert 'x="30"' in charts["capital_returned"]          # the old padding, 34 - 4


def test_the_share_charts_never_carry_a_money_prefix():
    data = _money_report("TWD")
    data["insider_data"]["capital_allocation"]["data_points"] = [
        {"period": f"Q{q} '26", "shares_outstanding": 25900.0 + q} for q in (1, 2, 3)]
    svg = build_context(data)["charts"]["shares_trend"]
    assert svg and "TWD" not in svg and "$" not in svg


# ── the price chart starts where the app's does, and marks it ────────────────

def _price_report(prices, event, **extra) -> dict:
    return {"symbol": "INTC", "price_action": {
        "prices": prices, "event": event, "window_label": "Since Oct 29",
        "change_pct": -36.4, **extra}}


def _points(svg: str) -> int:
    return len(re.search(r'fill="none" stroke="[^"]+" stroke-width="2.2"', svg) and
               re.findall(r"[ML][\d.]+,[\d.]+", re.findall(r'<path d="([^"]+)" fill="none"', svg)[0]))


def test_the_price_chart_keeps_three_bars_before_the_event_and_marks_it():
    prices = [100.0 - i for i in range(50)]
    html_ctx = build_context(_price_report(prices, {"index": 15, "tag": "Earnings"}))
    svg = html_ctx["charts"]["sparkline"]
    assert _points(svg) == 50 - 15 + 3
    assert svg.count('fill="#FFFFFF" stroke=') == 1
    cx = float(re.search(r'<circle cx="([\d.]+)"[^>]*fill="#FFFFFF"', svg).group(1))
    assert cx == pytest.approx(4 + 692 * 3 / 37, abs=0.1)
    html = render_html(html_ctx)
    assert "Trailing" not in html and "INTC — Close, Since Oct 29" in html


@pytest.mark.parametrize("event", [
    None, {}, "x", {"index": None}, {"index": True}, {"index": -1}, {"index": 50}, {"index": "3"},
    {"index": float("nan")}, {"index": 10 ** 9},
])
def test_no_usable_event_plots_the_whole_window_unmarked(event):
    svg = build_context(_price_report([100.0 + i for i in range(50)], event))["charts"]["sparkline"]
    assert _points(svg) == 50 and "#FFFFFF" not in svg


def test_a_dropped_price_point_never_moves_the_marker():
    prices: List[Any] = [100.0 + i for i in range(20)]
    prices[12] = None
    svg = build_context(_price_report(prices, {"index": 10}))["charts"]["sparkline"]
    assert "#FFFFFF" not in svg and _points(svg) == 12


def test_an_event_at_either_end_still_draws():
    prices = [1.0, 2.0, 3.0, 4.0, 5.0]
    for index, plotted in ((0, 5), (2, 5), (4, 4)):
        svg = build_context(_price_report(prices, {"index": index}))["charts"]["sparkline"]
        assert _points(svg) == plotted and svg.count("#FFFFFF") == 1, index
    assert build_context(_price_report([5.0], {"index": 0}))["charts"]["sparkline"] == ""
    assert build_context(_price_report([], {"index": 0}))["charts"]["sparkline"] == ""


def test_the_end_dot_takes_the_printed_moves_sign():
    """The lead-in bars can flip first-vs-last against the printed figure (RKLB 2026-12-10)."""
    rising_slice = [50.0, 60.0, 62.0, 64.0, 58.0]
    down = build_context(_price_report(rising_slice, {"index": 3}, change_pct=-9.4))
    assert f'r="3.4" fill="{pdf_charts._RED}"' in down["charts"]["sparkline"]
    unknown = build_context(_price_report(rising_slice, {"index": 3}, change_pct=float("nan")))
    assert f'r="3.4" fill="{pdf_charts._GOOD}"' in unknown["charts"]["sparkline"]


def test_prices_stored_as_rows_survive_one_bad_row():
    rows = [{"close": 10.0}, None, {"close": 12.0}, {"close": 13.0}]
    assert _points(build_context(_price_report(rows, None))["charts"]["sparkline"]) == 3


# ── the owner pill, the macro cards ──────────────────────────────────────────

@pytest.mark.parametrize("pct, pill", [
    (0.1, None), (0.5, None), (0.99, None), (0, None), (-4, None), (None, None), ("x", None),
    (float("nan"), None), (140.0, None), (1.0, "1% owner"), (4.9, "5% owner"), (43.0, "43% owner"),
])
def test_the_owner_pill_starts_at_one_percent(pct, pill):
    ctx = build_context({"key_management": {"top_holders": [
        {"name": "Jane Roe", "title": "x", "ownership": "55.2M", "percent_ownership": pct}]}})
    html = render_html(ctx)
    assert "Jane Roe" in html and "55.2M" in html
    assert (pill in html) if pill else ("% owner" not in html)


def test_every_macro_factor_the_headline_counts_gets_a_card():
    factors: List[Any] = [{"title": f"Factor {i}", "severity": "high", "category": "rates",
                           "trend": "up", "description": "d"} for i in range(6)]
    html = render_html(build_context({"macro_data": {
        "headline": "Macro risk is high (6 active factors)", "risk_factors": factors}}))
    assert html.count('class="risk-card"') == 6 and "Factor 5" in html


def _macro(measured: bool, factors=()) -> dict:
    """`macro_data` as the collector stores it, on its own headline and brief."""
    factors = list(factors)
    return {"overall_threat_level": "low", "risk_factors": factors,
            "headline": col._fallback_macro_headline("low", factors, measured=measured),
            "intelligence_brief": col._fallback_macro_brief("low", factors, measured=measured)}


_CPI = {"title": "CPI", "severity": "low", "trend": "stable", "description": "d",
        "category": "inflation"}


@pytest.mark.asyncio
@pytest.mark.parametrize("macro, shown", [
    (_macro(False), False),
    (_macro(True), True),                        # measured and calm
    (_macro(False, [_CPI]), True),               # one tier down, but a factor was read
    (_macro(True, [_CPI]), True),
    ({**_macro(True), "headline": None}, True),
])
async def test_a_threat_level_nobody_measured_is_not_printed(monkeypatch, macro, shown):
    """"Threat: low" stood above "no macro assessment was made"."""
    before = {**macro}
    html = render_html(build_context({"macro_data": macro}))
    assert ("Threat: low" in html) is shown
    block = await _chat_block(monkeypatch, _small_report(macro_data=macro))
    assert ("overall_threat_level" in block) is shown
    if not shown:
        # The chat keeps the disclosure headline; the PDF prints none (2026-12-21: the app draws
        # no headline) and says it with "Threat: not measured" and the brief instead.
        assert "Macro data unavailable" not in html and "Macro data unavailable" in block
        assert "Threat: not measured" in html and "unknown rather than benign" in html
    assert macro == before


@pytest.mark.parametrize("bad", [None, "x", [], 5, {}, {"headline": 5}, {"headline": ""},
                                 {"headline": "Macro data unavailable", "risk_factors": [_CPI]}])
def test_an_unreadable_macro_block_is_not_called_unmeasured(bad):
    assert macro_level_unmeasured(bad) is False


def test_a_malformed_macro_factor_never_costs_the_pdf():
    html = render_html(build_context({"macro_data": {"risk_factors": [
        None, "x", {"title": "No category", "category": None}, {"title": "Fine", "category": "a_b"}]}}))
    # A category the app does not know prints no name (2026-12-21: the old "a b" was the raw key
    # with "_" replaced, a label the app never shows); the card itself still prints.
    assert html.count('class="risk-card"') == 2 and "Fine" in html
    # (the old `"a b" in html` matched the CSS rule ".topbar .meta b", so it proved nothing)
    fine = html[html.index('Fine'):]
    assert re.match(r"Fine</div>", fine)


# ── data that could not be read says so ──────────────────────────────────────

_CONGRESS = {"num_buyers": 3, "num_sellers": 1, "net_direction": "buy", "period": "Last 12 Months",
             "trades": [{"name": "Member", "date": "2026-11-02", "transaction_type": "Purchase"}]}
_EMPTY_CONGRESS = {"num_buyers": 0, "num_sellers": 0, "net_direction": "balanced", "trades": []}
_SHORT = {"percent_of_float": 2.0, "days_to_cover": 1.5, "change_3m": None, "history": []}
_NOT_LOADED = "Congressional trading data couldn't be loaded for this report."
# The app's words (ReportHiddenMarketSignalsSection, 2026-12-21 parity).
_PARTIAL = "Congressional data may be incomplete."
_PARTIAL_CHAT = "Congressional trading data may be incomplete."
_NO_TRADES = "No congressional trades in the last 12 months."


@pytest.mark.parametrize("hidden, said, unsaid", [
    ({"congress": None, "short_interest": _SHORT, "congress_unavailable": True},
     _NOT_LOADED, _NO_TRADES),
    ({"congress": None, "short_interest": None, "congress_unavailable": True},
     _NOT_LOADED, "No hidden-signal data"),
    ({"congress": _EMPTY_CONGRESS, "short_interest": _SHORT, "congress_unavailable": True},
     _NOT_LOADED, "Buyers"),
    ({"congress": _CONGRESS, "short_interest": _SHORT, "congress_unavailable": True},
     _PARTIAL, _NOT_LOADED),
    ({"congress": _CONGRESS, "short_interest": _SHORT}, "Member", _PARTIAL),
    ({"congress": None, "short_interest": _SHORT}, _NO_TRADES, _NOT_LOADED),
    ({"congress": None, "short_interest": _SHORT, "congress_unavailable": None},
     _NO_TRADES, _NOT_LOADED),
    ({"congress": None, "short_interest": _SHORT, "congress_unavailable": False},
     _NO_TRADES, _NOT_LOADED),
    # Counts with no trade row: the app's EMPTY card, never a strip of buyers over nothing.
    ({"congress": _EMPTY_CONGRESS | {"num_buyers": 2}, "short_interest": _SHORT},
     _NO_TRADES, "Buyers"),
])
def test_the_pdf_never_prints_a_failed_congress_feed_as_no_trades(hidden, said, unsaid):
    html = render_html(build_context({"hidden_market_signals": hidden}))
    assert said in html and unsaid not in html


def _cap(**extra) -> dict:
    return {"buyback_status": "Low", "dividend_status": "Low", "dividend_yield": 0.0,
            "buyback_yield": 0.0, "total_yield": 0.0, "share_count_change": -0.4, **extra}


def test_unknown_yields_print_a_dash_in_the_pdf():
    # The app's strip (2026-12-21): Dividend Yield is its one yield cell ("None" for a measured
    # zero); Buybacks is the newest quarter's SPEND, not a yield ("—" with no quarter, as the
    # app prints it from 2026-12-21 — nothing was measured); Share Count is the measured change.
    def strip(cap):
        html = render_html(build_context({"insider_data": {"capital_allocation": cap}}))
        return dict(re.findall(r'<div class="k">(Dividend Yield|Buybacks[^<]*|Share Count)</div>'
                               r'<div class="v"[^>]*>([^<]*)</div>', html)), html

    # No flag and no points (a stored pre-flag report): the share count is still measured
    # (`isShareCountChangeMeasured(nil)`), so only the yields read "—".
    cells, html = strip(_cap(yields_known=False))
    assert cells == {"Dividend Yield": "—", "Buybacks": "—", "Share Count": "-0.4%"}
    for cap in (_cap(), _cap(yields_known=None), _cap(yields_known=True)):
        assert strip(cap)[0]["Dividend Yield"] == "None"


# ── report chat ──────────────────────────────────────────────────────────────

async def _chat_block(monkeypatch, report: dict, user_tier=None) -> str:
    import app.services.ticker_report_cache as trc

    async def fake_get(_ticker, _persona):
        return report

    monkeypatch.setattr(trc, "get_cached_report", fake_get)
    return await ccr.ChatContextResolver().resolve(
        "TICKER_REPORT", "X|warren_buffett", None, user_tier=user_tier)


def _small_report(**sections) -> dict:
    return {"symbol": "X", "company_name": "X Corp", "agent": "buffett",
            "quality_score": 88.5, "executive_summary_text": "s", **sections}


@pytest.mark.asyncio
async def test_chat_says_the_score_the_app_shows(monkeypatch):
    assert "Overall quality score: 89/100." in await _chat_block(monkeypatch, _small_report())
    for bad in (float("nan"), True, "88", None):
        block = await _chat_block(monkeypatch, _small_report(quality_score=bad))
        assert "Overall quality score" not in block and "/100" not in block


@pytest.mark.parametrize("unit", ["Billions", "Millions", None, "", "Thousands", 7])
def test_segment_figures_are_millions_whatever_the_stored_label_says(unit):
    line = ccr._report_figures_lead({"revenue_engine": {
        "period": "FY 2026", "revenue_unit": unit, "total_revenue": 57399.0,
        "reporting_currency": "USD",
        "segments": [{"name": "Cloud", "current_revenue": 49230.0}]}})[0]
    assert line.startswith("Revenue segments (FY 2026; Millions of USD; ")
    assert "Billions" not in line and "Thousands" not in line


@pytest.mark.asyncio
async def test_no_internal_key_reaches_the_chat_at_any_depth(monkeypatch):
    block = await _chat_block(monkeypatch, _small_report(
        _grounding_free=True, _collected_at="2026-12-20T15:00:00Z", _degraded=None,
        macro_data={"headline": "Rates dominate", "_unmeasured": True,
                    "risk_factors": [{"title": "Rates", "_raw": 5}]},
        extra_section={"_x": "leak", "y": "kept"}))
    assert "kept" in block and "Rates dominate" in block
    for leak in ("_grounding_free", "_collected_at", "_unmeasured", "_raw", "leak"):
        assert leak not in block, leak
    assert not [l for l in block.splitlines() if l.startswith("_")]


def _holders(*rows) -> str:
    lines = [l for l in ccr._report_figures_lead({"key_management": {"top_holders": [
        {"name": n, "title": t, "ownership": o, "percent_ownership": b, "percent_owned": d}
        for n, t, o, b, d in rows]}}) if l.startswith("Top holders")]
    return lines[0] if lines else ""


def test_the_holders_line_never_calls_a_token_stake_an_owner():
    line = _holders(("Shapiro Samuel", "10% Owner", "55.2M", 0.1, 4.864),
                    ("Federman Irwin", "10% Owner", "36K", 0.5, 0.0032),
                    ("Jane Roe", "5%+ Owner", "9.0M", 6.2, 6.1),
                    ("No Percent", "5%+ Owner", "2.0M", None, None))
    assert line.startswith("Top holders, 13D/G filers (")     # a 4.864% holder is no "5%+ owner"
    assert "Shapiro Samuel: 55.2M shares, 4.864% of shares" in line
    assert "Federman" not in line and "10% Owner" not in line and "5%+ Owner)" not in line
    assert "Jane Roe: 9.0M shares, 6.2% beneficial" in line
    assert "No Percent: 2.0M shares" in line             # unknown is not "below the floor"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -3, "x", True, 250.0])
def test_a_malformed_holder_percent_is_never_printed(bad):
    line = _holders(("Jane Roe", "Director", "9.0M", bad, bad))
    assert "Jane Roe (Director): 9.0M shares" in line and "%" not in line.split("): ", 1)[1]


@pytest.mark.asyncio
async def test_chat_is_told_when_the_congress_feed_failed(monkeypatch):
    # A plan that includes Congress (Pro): a locked plan never sees the block at all
    # (tests/test_report_congress_gate.py).
    long_insight = "Short sellers are calm. " * 60
    block = await _chat_block(monkeypatch, _small_report(hidden_market_signals={
        "congress": _EMPTY_CONGRESS, "short_interest": _SHORT, "insight": long_insight,
        "congress_unavailable": True}), user_tier="pro")
    assert _NOT_LOADED in block
    assert "num_buyers" not in block and "congress_unavailable" not in block
    # It leads its section: a long insight must never push it out of the budget.
    assert block.index(_NOT_LOADED) < block.index("Short sellers are calm.")
    block = await _chat_block(monkeypatch, _small_report(hidden_market_signals={
        "congress": _CONGRESS, "congress_unavailable": True}), user_tier="pro")
    # The CHAT grounding's own sentence (chat_context_resolver), not the PDF's card wording.
    assert _PARTIAL_CHAT in block and "num_buyers: 3" in block and _NOT_LOADED not in block
    for flag in (None, False):
        block = await _chat_block(monkeypatch, _small_report(hidden_market_signals={
            "congress": _CONGRESS, "congress_unavailable": flag}), user_tier="pro")
        assert "congress_unavailable" not in block and "incomplete" not in block


@pytest.mark.asyncio
async def test_chat_never_gets_placeholder_yields_or_their_verdicts(monkeypatch):
    unknown = _small_report(insider_data={"capital_allocation": _cap(yields_known=False)})
    block = await _chat_block(monkeypatch, unknown)
    for gone in ("dividend_yield", "buyback_yield", "total_yield", "buyback_status",
                 "dividend_status", "yields_known"):
        assert gone not in block, gone
    assert "Dividend and buyback yields are not available for this report." in block
    assert "share_count_change: -0.4" in block
    assert unknown["insider_data"]["capital_allocation"]["buyback_status"] == "Low"  # not mutated
    for extra in ({}, {"yields_known": None}, {"yields_known": True}):
        block = await _chat_block(monkeypatch, _small_report(
            insider_data={"capital_allocation": _cap(**extra)}))
        assert "buyback_status: Low" in block and "yields_known" not in block
        assert "not available" not in block


@pytest.mark.parametrize("report", [
    None, "x", {}, {"hidden_market_signals": None, "insider_data": []},
    {"hidden_market_signals": "x", "insider_data": {"capital_allocation": "x"}},
    {"hidden_market_signals": {"congress_unavailable": True, "congress": "junk"}},
])
def test_the_unread_data_step_tolerates_any_shape(report):
    out = ccr._with_unread_data_said(report)
    if isinstance(report, dict) and isinstance(report.get("hidden_market_signals"), dict):
        assert out["hidden_market_signals"] == {"congress_note": _NOT_LOADED}
    else:
        assert out == report


# ── the agentic loop survives one transient upstream error ───────────────────

class _FC:
    def __init__(self, name, args):
        self.name, self.args = name, args


class _Part:
    def __init__(self, fc=None, text=None):
        self.function_call, self.text = fc, text


class _Resp:
    def __init__(self, *parts):
        content = type("C", (), {"parts": list(parts)})()
        self.candidates = [type("K", (), {"content": content, "finish_reason": None})()]
        self.usage_metadata = None
        self.text = "".join(p.text for p in parts if p.text) or None


class _Chat:
    def __init__(self, script):
        self.script, self.sent = list(script), []

    async def send_message(self, message):
        self.sent.append(message)
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


class _Gem:
    model_name = "gemini-test"

    def __init__(self, script):
        self.chat, self.fallbacks = _Chat(script), 0

    def create_tool_chat(self, **_kw):
        return self.chat

    async def generate_text(self, **_kw):
        self.fallbacks += 1
        return {"text": "SINGLE PASS"}


class _Out:
    ticker = "AAPL"
    profile = {"companyName": "Apple Inc."}
    signal_of_confidence = None


@pytest.fixture
def fast_gemini(monkeypatch):
    async def _instant(*_a, **_k):
        return None

    monkeypatch.setattr(gemini.asyncio, "sleep", _instant)
    gemini._quota_circuit.reset()
    yield
    gemini._quota_circuit.reset()


def _agent(monkeypatch, script) -> ra.ResearchAgent:
    async def tool(_args):
        return {"data": [1]}

    agent = ra.ResearchAgent.__new__(ra.ResearchAgent)
    agent.gemini, agent.fmp = _Gem(script), object()
    agent.persona = get_persona_config("warren_buffett")
    monkeypatch.setattr(ra, "build_fmp_tool_declarations", lambda: object())
    monkeypatch.setattr(ra, "build_tool_handlers", lambda _fmp, **_kw: {"fetch": tool})
    return agent


def _overloaded():
    from google.genai import errors
    return errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE",
                                              "message": "high demand"}})


def _rate_limited():
    from google.genai import errors
    return errors.ClientError(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                                              "message": "quota"}})


_TOOL = lambda: _Resp(_Part(fc=_FC("fetch", {})))                # noqa: E731
_DONE = lambda: _Resp(_Part(text="FULL TOOL SYNTHESIS"))        # noqa: E731


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [_overloaded, _rate_limited, lambda: RuntimeError("reset")])
@pytest.mark.parametrize("position", [0, 1, 2])
async def test_one_transient_error_keeps_the_tool_research(monkeypatch, fast_gemini, error, position):
    script = [_TOOL(), _TOOL(), _DONE()]
    script.insert(position, error())
    agent = _agent(monkeypatch, script)
    assert await agent._agentic_research(_Out(), "EVIDENCE") == "FULL TOOL SYNTHESIS"
    assert agent.gemini.fallbacks == 0 and len(agent.gemini.chat.sent) == 4
    assert agent.gemini.chat.sent[position] is agent.gemini.chat.sent[position + 1]


@pytest.mark.asyncio
async def test_a_lasting_outage_falls_back_with_a_warning_not_an_error(monkeypatch, fast_gemini, caplog):
    agent = _agent(monkeypatch, [_overloaded() for _ in range(20)])
    with caplog.at_level(logging.WARNING):
        assert await agent._agentic_research(_Out(), "EVIDENCE") == "SINGLE PASS"
    rows = [r for r in caplog.records if "Agentic research failed for AAPL" in r.getMessage()]
    assert [(r.levelno, bool(r.exc_info)) for r in rows] == [(logging.WARNING, False)]


@pytest.mark.asyncio
async def test_a_bug_in_the_loop_still_logs_an_error_with_its_stack(monkeypatch, fast_gemini, caplog):
    agent = _agent(monkeypatch, [KeyError("x"), KeyError("x")])
    with caplog.at_level(logging.WARNING):
        assert await agent._agentic_research(_Out(), "EVIDENCE") == "SINGLE PASS"
    rows = [r for r in caplog.records if "Agentic research failed for AAPL" in r.getMessage()]
    assert [(r.levelno, bool(r.exc_info)) for r in rows] == [(logging.ERROR, True)]


@pytest.mark.asyncio
async def test_a_stalled_turn_is_not_repeated(monkeypatch, fast_gemini):
    """A 90 s stall keeps its own budget (GEMINI_TIMEOUT_MAX_RETRIES, 0 by default)."""
    monkeypatch.setattr(gemini.settings, "GEMINI_TIMEOUT_MAX_RETRIES", 0)
    chat = _Chat([gemini.GeminiTimeoutError("stalled"), _DONE()])
    with pytest.raises(gemini.GeminiTimeoutError):
        await gemini.send_chat_message(chat, "hi", what="probe")
    assert len(chat.sent) == 1


# ── the agent's tools ────────────────────────────────────────────────────────

class _Fmp:
    def __init__(self, rows):
        self.rows = rows

    async def _get(self, *_a, **_k):
        return self.rows

    get_income_statement = get_balance_sheet = get_cash_flow_statement = _get
    get_stock_news = _get


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["fetch_quarterly_financials", "fetch_extended_financials"])
@pytest.mark.parametrize("statement", ["income", "balance_sheet", "cash_flow"])
async def test_every_statement_row_names_its_currency(tool, statement):
    rows = [{"date": "2026-06-30", "reportedCurrency": "TWD", "revenue": 9.9e11, "totalAssets": 1,
             "freeCashFlow": 2}, None, "junk", {"date": "2026-03-31", "revenue": 1}]
    out = await fmp_tools.build_tool_handlers(_Fmp(rows))[tool](
        {"ticker": "TSM", "statement_type": statement})
    assert "error" not in out
    assert [r.get("reportedCurrency") for r in out["data"]] == ["TWD", None]
    assert "reportedCurrency" not in out["data"][1]          # absent stays absent, never invented


@pytest.mark.parametrize("currency", ["USD", "TWD", None])
def test_placeholder_yields_never_reach_the_agent_as_zero(currency):
    from app.schemas.signal_of_confidence import (
        SignalOfConfidenceResponse, SignalOfConfidenceSummarySchema,
    )

    def block(known):
        summary = SignalOfConfidenceSummarySchema(
            dividend_yield=0.0, buyback_yield=0.0, total_yield=0.0, share_count_change=-1.5,
            buyback_status="N/A")
        object.__setattr__(summary, "yields_known", known)
        soc = SignalOfConfidenceResponse(symbol="X", data_points=[], summary=summary)
        return fmp_tools.shareholder_returns_block(soc, currency)

    unknown = block(False)
    assert unknown["trailing_12_months"] == {"share_count_change_pct": -1.5}
    assert "Unknown is not zero" in unknown["yields_note"]
    for known in (None, True):
        measured = block(known)
        assert ("dividend_yield_pct" in measured["trailing_12_months"]) is (currency == "USD")
        assert "Unknown is not zero" not in measured.get("yields_note", "")


def test_both_statement_tools_say_the_currency_may_not_be_dollars():
    said = {d.name: d.description for d in
            fmp_tools.build_fmp_tool_declarations().function_declarations}
    for name in ("fetch_quarterly_financials", "fetch_extended_financials"):
        assert "reportedCurrency" in said[name] and "not always US dollars" in said[name]


@pytest.mark.asyncio
async def test_one_news_row_without_a_date_keeps_the_other_articles():
    rows: List[Any] = [
        {"title": "Good", "publishedDate": "2026-12-18 09:00:00", "text": "t"},
        {"title": "Null date", "publishedDate": None, "text": None},
        {"title": "Odd date", "publishedDate": 20261218, "text": 5}, None, "junk"]
    out = await fmp_tools.build_tool_handlers(_Fmp(rows))["fetch_more_news"]({"ticker": "TSM"})
    assert "error" not in out
    assert [(a["title"], a["date"]) for a in out["articles"]] == [
        ("Good", "2026-12-18"), ("Null date", ""), ("Odd date", "20261218")]


# ── the PDF of a deleted report ──────────────────────────────────────────────

class _Query:
    def __init__(self, row, seen):
        self.row, self.seen = row, seen

    def select(self, columns):
        self.seen.append(columns)
        return self

    def eq(self, *_a):
        return self

    def maybe_single(self):
        return self

    def execute(self):
        wanted = {c.strip() for c in self.seen[-1].split(",")}
        data = {k: v for k, v in self.row.items() if k in wanted} if self.row else None
        return type("R", (), {"data": data})()


class _Supabase:
    def __init__(self, row):
        self.row, self.selects, self.downloads = row, [], []
        self.storage = self

    def table(self, _name):
        return _Query(self.row, self.selects)

    def from_(self, _bucket):
        return self

    def download(self, path):
        self.downloads.append(path)
        return b"%PDF-old"


def _row(**over) -> Dict[str, Any]:
    # The CURRENT render version's key, so a paid open serves the stored file as it is (an older
    # key is re-rendered first: tests/test_report_pdf_lifecycle_2026_12_21.py).
    from app.services.pdf_report_service import stored_pdf_path

    return {"id": "r1", "status": "completed", "pdf_status": "ready",
            "pdf_path": stored_pdf_path("u", "r1"), **over}


@pytest.mark.asyncio
async def test_a_deleted_reports_pdf_is_gone():
    from app.api.v1.endpoints.research import get_research_report_pdf

    sb = _Supabase(_row(status="deleted"))
    res = await get_research_report_pdf("r1", user={"id": "u"}, supabase=sb)
    assert res.status_code == 404 and b"REPORT_NOT_FOUND" in res.body
    assert sb.downloads == []


@pytest.mark.asyncio
async def test_a_live_reports_pdf_still_downloads():
    from app.api.v1.endpoints.research import get_research_report_pdf

    # The STORED file is served to a plan that includes Congress; a locked plan gets a copy
    # rendered on request (tests/test_report_congress_gate.py).
    pro = {"id": "u", "tier": "pro"}
    for over in ({}, {"status": None}):
        res = await get_research_report_pdf("r1", user=pro, supabase=_Supabase(_row(**over)))
        assert res.status_code == 200 and res.body == b"%PDF-old"
    res = await get_research_report_pdf(
        "r1", user=pro, supabase=_Supabase(_row(pdf_status="pending", pdf_path=None)))
    assert b"REPORT_NOT_READY" in res.body
    # A locked plan needs no stored file (2026-12-21): its copy is rendered on request, so a
    # pending one never answers "not ready". This fake holds no report body to render, so it is
    # DATA_INCOMPLETE — and the stored file is never read.
    sb = _Supabase(_row(pdf_status="pending", pdf_path=None))
    res = await get_research_report_pdf("r1", user={"id": "u"}, supabase=sb)
    assert b"DATA_INCOMPLETE" in res.body and sb.downloads == []


@pytest.mark.asyncio
async def test_a_deleted_reports_pdf_is_never_made_again(monkeypatch):
    from app.api.v1.endpoints import research

    made = []

    async def _generate(*a):
        made.append(a)

    monkeypatch.setattr(research, "_generate_report_pdf", _generate)
    res = await research.regenerate_research_report_pdf(
        "r1", user={"id": "u"}, supabase=_Supabase(_row(status="deleted")))
    assert res.status_code == 404 and b"REPORT_NOT_FOUND" in res.body and made == []


def test_every_degraded_part_at_once_still_renders():
    report = {**_small_report(), **_price_report([3.0, 2.0, 1.0, 1.5], {"index": 2}),
              **_money_report("TWD"),
              "hidden_market_signals": {"congress": None, "congress_unavailable": True},
              "macro_data": {"risk_factors": [{"title": "T"}]}}
    report["insider_data"]["capital_allocation"]["yields_known"] = False
    html = render_html(build_context(report))
    assert _NOT_LOADED in html and ">89</text>" in html and "TWD 149B" in html
