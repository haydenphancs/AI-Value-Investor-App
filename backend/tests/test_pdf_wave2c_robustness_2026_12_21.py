"""The "View Detailed Analysis" PDF, wave 2c (2026-12-21, owner: "make sure the data on the pdf
must match with the report"): every printed value is type-safe, and the leftovers of the parity
pass print what the in-app report prints.

1. A fuzz over EVERY leaf of two rich sample reports: each replaced with None, "x", True, {}, [],
   NaN, inf and -1e18. `build_context` + `render_html` never raise, and the visible text never
   prints "nan", "inf", "None", "True", "{}", "[]" or "Undefined" (the stored report row is JSON
   the PDF re-reads months later; one bad leaf used to fail the whole download).
2. Macro risk factors in the app's order (severity, then impact; ties stable).
3. No macro headline, even for an unmeasured level (the app draws none).
4. Segment YoY only over a positive prior; sub-$1M amounts as the app's `formatMillions`.
5. The fundamentals card footer in the app's `labelColor`.
6. Signed percents as the app prints them (price move "%+.1f%%" on the raw value; the hero gap a
   whole percent, as its words).
7. The newest buyback with no quarter is "—" (iOS `newestBuybackText` + the PDF cell).
8. The insider context carries no dead keys.
9. Review fixes: a huge JSONB int is never printed (Swift's `Int` is 64-bit) and never fails the
   price line; a NaN / inf / huge price point is skipped, not drawn as "nan"; the unrated footer
   and the Stable trend use the app's textSecondary (#4B5563), read from AppTheme.swift.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path

import pytest

from app.services import pdf_report_service as svc
from app.services import pdf_signals_format as f
from app.services.pdf_report_service import build_context, render_html

# The sample report is taken from the module pytest already collected (rootdir "prepend" import:
# `test_pdf_report_render`), at collection time. A late `from tests.test_pdf_report_render import`
# inside a test loaded a SECOND copy of that module and re-ran its import-time `import weasyprint`
# probe deep into a full run, where pango's dlopen segfaulted the whole process (exit 139).
import test_pdf_report_render as _pdf_render  # noqa: E402

_GAIN, _LOSS, _CAUTION, _ORANGE, _MUTED = "#0F7A3D", "#CC1F1F", "#9A6100", "#C2410C", "#4B5563"


def _rich() -> dict:
    """A report with every section populated (the fuzz walks every leaf of it)."""
    return {
        "symbol": "ORCL", "company_name": "Oracle Corporation", "exchange": "NYSE",
        "sector": "Technology", "live_date": "Dec 18, 2026", "price_close_date": "2026-12-18",
        "agent": "buffett", "quality_score": 72,
        "core_thesis": {"bull_case": ["Cloud backlog", "Margins"], "bear_case": ["Leverage"]},
        "executive_summary_text": "Fair-quality compounder.",
        "price_action": {
            "current_price": 172.4, "prices": [120.0, 130.0, 150.0, 160.0, 165.0, 172.4],
            "change_pct": 14.5, "window_label": "Last 30 Days", "direction": "up",
            "tier": "Unusual", "tag": "Earnings Beat", "expected_band_pct": 10.2,
            "sigma_daily_pct": 1.52, "narrative": "Shares rose after earnings.",
            "event": {"index": 2, "tag": "Earnings Reaction"},
            "sources": [{"title": "Earnings", "uri": "https://example.com/e", "publisher": "Ex"}],
        },
        "wall_street_consensus": {
            "caydex_fair_value": {"status": "ok", "fair_value": 190.0, "range_low": 160.0,
                                  "range_high": 220.0, "as_of": "2026-12-18",
                                  "model_version": "dcf-v2"},
            "wall_street_insight": "",
            "hedge_fund_smart_money": {
                "tab": "Institutions",
                "flow_data": [{"month": "Q2\n'26", "net_flow": 3.0, "buy_volume": 5.0,
                               "sell_volume": 2.0, "has_activity": True},
                              {"month": "Q3\n'26", "net_flow": -1.5, "buy_volume": 1.0,
                               "sell_volume": 2.5, "has_activity": True}],
                "summary": {"total_net_flow": 1.5},
            },
            "hedge_fund_flow_data": [{"month": "02/2026", "buy_volume": 1.0, "sell_volume": 0.5}],
        },
        "revenue_engine": {
            "total_revenue": 57000.0, "period": "FY 2026", "reporting_currency": "USD",
            "revenue_unit": "Millions", "analysis_note": "Cloud leads.",
            "segments": [
                {"name": "Cloud", "current_revenue": 30000.0, "previous_revenue": 24000.0,
                 "total_revenue": 57000.0},
                {"name": "License", "current_revenue": 20000.0, "previous_revenue": 21000.0,
                 "total_revenue": 57000.0},
                {"name": "Hardware", "current_revenue": 7000.0, "previous_revenue": 8000.0,
                 "total_revenue": 57000.0},
            ],
        },
        "fundamental_metrics": [
            {"title": "Profitability", "star_rating": 4, "quality_label": "A Cash Machine",
             "quality_sentiment": "positive", "peer_group_level": "industry",
             "metrics": [{"label": "Operating Margin (sector avg 22.2%)", "value": "30.1%",
                          "trend": "up", "peer_level": "industry"},
                         {"label": "Return on Equity (ROE)", "value": "80%", "trend": "flat"}]},
            {"title": "Growth", "star_rating": 3, "quality_label": "Steady",
             "quality_sentiment": "neutral", "peer_group_level": "sector",
             "metrics": [{"label": "Revenue Growth (YoY)", "value": "8%", "trend": "down"}]},
        ],
        "overall_assessment": {"text": "Solid.", "average_rating": 3.5, "strong_count": 1,
                               "weak_count": 0},
        "growth_chart": {
            "revenue_annual": [
                {"period": "2023", "value": 50000.0, "yoy_change_percent": 5.0,
                 "sector_average_yoy": 4.0},
                {"period": "2024", "value": 53000.0, "yoy_change_percent": 6.0,
                 "sector_average_yoy": 4.5},
                {"period": "2025", "value": 57000.0, "yoy_change_percent": 7.5,
                 "sector_average_yoy": 5.0},
            ],
            "peer_group_levels": {"revenue_annual": "industry"},
        },
        "revenue_forecast": {
            "cagr": 8.2, "cagr_span": "FY2025–FY2028E", "eps_growth": 10.1,
            "eps_growth_span": "FY2025–FY2028E", "management_guidance": "raised",
            "beat_summary": "Beat 6 of 8", "forecast_analyst_count": 25,
            "guidance_quote": "We expect growth.", "guidance_speaker": "CFO",
            "guidance_period": "Q3 2026", "insight": "Forecast insight.",
            "earnings_track_record": [
                {"period": "Q1 '26", "surprise_percent": 3.1, "result": "beat"},
                {"period": "Q2 '26", "surprise_percent": -1.2, "result": "miss"},
                {"period": "Q3 '26", "surprise_percent": 0.0, "result": "met"},
            ],
            "annual_timeline": [
                {"period": "2024", "revenue": 53000.0, "revenue_label": "$53.0B",
                 "eps_label": "$4.50", "eps_basis": "gaap", "is_forecast": False,
                 "revenue_yoy_pct": 6.0, "eps_yoy_pct": 7.0, "period_end": "2024-12-31"},
                {"period": "2025", "revenue": 57000.0, "revenue_label": "$57.0B",
                 "eps_label": "$5.00", "eps_basis": "gaap", "is_forecast": False,
                 "revenue_yoy_pct": 7.5, "eps_yoy_pct": 11.1, "period_end": "2025-12-31"},
                {"period": "2026", "revenue": 62000.0, "revenue_label": "$62.0B",
                 "eps_label": "$5.60", "eps_basis": "consensus", "is_forecast": True,
                 "revenue_yoy_pct": 8.8, "eps_yoy_pct": 12.0, "eps_analyst_count": 20,
                 "period_end": "2026-12-31"},
            ],
            "projections": [
                {"period": "2026", "revenue": 62000.0, "revenue_label": "$62.0B",
                 "eps_label": "$5.60", "is_forecast": True, "revenue_yoy_pct": 8.8},
            ],
        },
        "insider_data": {
            "sentiment": "positive", "timeframe": "Last 12 Months",
            "transactions": [{"type": "Buys", "count": 3, "shares": "120K", "value": "$2.1M"},
                             {"type": "Sells", "count": 5, "shares": "300K", "value": "$5.2M"}],
            "insider_flow": {"flow_data": [
                {"month": "01/2026", "buy_volume": 0.1, "sell_volume": 0.2, "has_activity": True},
                {"month": "02/2026", "buy_volume": 0.0, "sell_volume": 0.3}]},
            "capital_allocation": {
                "dividend_yield": 1.2, "buyback_yield": 2.0, "total_yield": 3.2,
                "share_count_change": -3.1, "yields_known": True,
                "data_points": [
                    {"period": "Q2 '26", "dividend_amount": 900.0, "buyback_amount": 1500.0,
                     "shares_outstanding": 2800.0, "cash_flow_reported": True},
                    {"period": "Q3 '26", "dividend_amount": 920.0, "buyback_amount": 1600.0,
                     "shares_outstanding": 2750.0, "cash_flow_reported": True},
                ],
            },
            "recent_transactions": {"activities": [
                {"name": "Jane Doe", "title": "CFO", "date": "2026-11-02",
                 "change_in_millions": -0.05, "transaction_type": "Informative Sell",
                 "price_at_transaction": 150.0, "price_estimated": False},
                {"name": "John Roe", "title": "Director", "date": "2026-10-15",
                 "change_in_millions": 0.01, "transaction_type": "Informative Buy",
                 "price_at_transaction": 140.0},
            ]},
            "ownership_note": "Insiders own 40%.",
        },
        "key_management": {
            "top_holders": [{"name": "Founder", "title": "Chair", "ownership": "1.2B",
                             "percent_ownership": 40.0, "percent_owned": 40.0,
                             "ownership_value": "$200B"},
                            {"name": "Vanguard", "ownership": "200M", "percent_owned": 7.2}],
            "officers": [{"name": "CEO Person", "title": "CEO", "ownership": "3.2M",
                          "percent_owned": 0.12, "ownership_value": "$500M"}],
            "ownership_insight": "Founder-led.",
        },
        "hidden_market_signals": {
            "congress": {
                "period": "Last 12 Months", "num_buyers": 2, "num_sellers": 1,
                "net_direction": "buy",
                "trades": [
                    {"name": "Rep. A", "role": "House", "date": "2026-09-01",
                     "amount_range": "$1,001 - $15,000", "change_in_millions": 0.008,
                     "transaction_type": "Purchase", "owner": "Spouse",
                     "price_at_transaction": 101.25},
                    {"name": "Sen. B", "role": "Senate", "date": "2026-08-01",
                     "amount_range": "Over $50,000,000", "change_in_millions": -50.0,
                     "transaction_type": "Sale", "owner": "Self"},
                ],
            },
            "short_interest": {
                "percent_of_float": 6.2, "days_to_cover": 2.4, "change_3m": -4.6,
                "history": [{"settlement_date": "2026-09-15", "shares_short": 1.2e7},
                            {"settlement_date": "2026-10-15", "shares_short": 1.1e7},
                            {"settlement_date": "2026-11-15", "shares_short": 1.0e7}],
            },
            "insight": "Signals are mixed.",
        },
        "moat_competition": {
            "industry": "Software",
            "dimensions": [
                {"name": "Switching Costs", "score": 8.6, "peer_score": 6.0,
                 "source": "deterministic", "peer_source": "measured"},
                {"name": "Brand", "score": 6.4, "peer_score": 5.0, "source": "deterministic",
                 "peer_source": "baseline"},
                {"name": "Scale", "score": 7.2, "peer_score": 7.8, "source": "ai_legacy"},
            ],
            "market_dynamics": {
                "industry": "Software Publishers", "current_tam": 343.0, "tam_year": 2024,
                "tam_basis": "measured", "tam_source_label": "Census SAS", "tam_scope": "US",
                "cagr_5yr": 7.25, "cagr_start_year": 2019, "cagr_end_year": 2024,
                "concentration": "oligopoly", "concentration_basis": "revenue_share",
                "market_size_label": "US industry revenue",
            },
            "competitors": [
                {"name": "Microsoft", "ticker": "MSFT", "competitive_score": 8.2,
                 "threat_level": "high", "segment": "Cloud"},
                {"name": "SAP", "ticker": "SAP", "competitive_score": 6.1,
                 "threat_level": "medium"},
            ],
            "competitor_order": "direct",
            "durability_note": "Durable.",
            "competitive_insight": "Competitive.",
        },
        "critical_factors": [{"title": "Backlog", "description": "Watch RPO",
                              "severity": "high", "watch": "RPO growth"},
                             {"title": "Debt", "description": "Leverage", "severity": "Medium"}],
        "macro_data": {
            "overall_threat_level": "elevated", "headline": "Rates dominate.",
            "intelligence_brief": "Higher for longer.", "last_updated": "Dec 18, 2026",
            "risk_factors": [
                {"category": "interest_rates", "title": "Financing costs", "impact": 0.6,
                 "description": "Costlier capex.", "trend": "stable", "severity": "elevated",
                 "sources": [{"title": "Fed holds", "uri": "https://www.federalreserve.gov",
                              "publisher": "Federal Reserve"}]},
                {"category": "supply_chain", "title": "GPU supply", "impact": 0.5,
                 "description": "Allocation risk.", "trend": "improving", "severity": "high"},
                {"category": "tariffs", "title": "Tariffs", "impact": 0.7,
                 "description": "Trade risk.", "trend": "worsening", "severity": "high"},
            ],
        },
        "disclaimer_text": "Educational only. Not investment advice. AI may be inaccurate.",
    }


def _render_sample() -> dict:
    return _pdf_render._sample()


# ── 1. The leaf fuzz ─────────────────────────────────────────────────────────────────────────

_BAD = [None, "x", True, {}, [], float("nan"), float("inf"), -1e18]
_TOKENS = re.compile(r"\bnan\b|\binf\b|\bNone\b|\bTrue\b|\bFalse\b|\{\}|\[\]|Undefined", re.I)


def _paths(node, prefix=()):
    if prefix:
        yield prefix
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _paths(v, prefix + (k,))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _paths(v, prefix + (i,))


def _set(doc, path, value):
    cur = doc
    for k in path[:-1]:
        cur = cur[k]
    cur[path[-1]] = value


def _visible(html: str) -> str:
    """The document's text as a reader sees it: no CSS, no comments, no chart SVG (the charts
    have their own owner and suite), tags turned into line breaks, entities decoded."""
    html = re.sub(r"<svg.*?</svg>", " ", html, flags=re.S)
    html = re.sub(r"<style.*?</style>", " ", html, flags=re.S)
    html = re.sub(r"<!--.*?-->", " ", html, flags=re.S)
    text = re.sub(r"<[^>]+>", "\n", html)
    for ent, ch in (("&#39;", "'"), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
                    ("&#34;", '"'), ("&quot;", '"')):
        text = text.replace(ent, ch)
    return text


def _bad_tokens(text: str) -> list[str]:
    # The app's own word for a measured zero dividend ("Dividend Yield · None") is not a leak.
    text = re.sub(r"Dividend Yield\s*None", "", text)
    return _TOKENS.findall(text)


@pytest.fixture
def dcf_on(monkeypatch):
    # The published-estimate rows print only with the switch on: fuzz them too, whatever the
    # local environment says.
    monkeypatch.setattr(svc.settings, "DCF_ENABLED", True)


@pytest.mark.parametrize("make", [_rich, _render_sample], ids=["rich", "render_sample"])
def test_no_bad_leaf_ever_fails_the_pdf_or_prints_a_python_token(make, dcf_on):
    base = make()
    clean = _visible(render_html(build_context(copy.deepcopy(base))))
    assert _bad_tokens(clean) == []
    crashes, leaks = [], []
    paths = list(_paths(base))
    assert len(paths) > 100            # the walk reached the leaves, not just the top level
    for path in paths:
        for bad in _BAD:
            doc = copy.deepcopy(base)
            _set(doc, path, copy.deepcopy(bad))
            try:
                html = render_html(build_context(doc))
            except Exception as e:              # noqa: BLE001 — every raise is the finding
                crashes.append((path, repr(bad), f"{type(e).__name__}: {e}"))
                continue
            tokens = _bad_tokens(_visible(html))
            if tokens:
                leaks.append((path, repr(bad), sorted(set(tokens))))
    assert crashes == []
    assert leaks == []


def test_the_fuzz_detector_is_not_vacuous():
    # The detector sees a leak when one is there: a raw value in the document's text.
    assert _bad_tokens(_visible("<div>nan</div><div>True</div>")) == ["nan", "True"]
    assert _bad_tokens(_visible("<style>.a{}</style><svg><text>nan</text></svg>")) == []


@pytest.mark.parametrize("v", [10 ** 400, -(10 ** 400)])
def test_a_huge_integer_is_no_number_not_an_overflow(v):
    assert svc._num(v) is None and f._num(v) is None
    assert svc._num(5) == 5.0 and f._num(True) is None


# ── 2 + 3. Macro risk factors: the app's order; no headline ─────────────────────────────────

def test_macro_factors_sort_by_severity_then_impact_and_keep_ties_stable():
    rows = svc._macro_rows([
        {"title": "A", "severity": "low", "impact": 0.9},
        {"title": "B", "severity": "HIGH", "impact": 0.2},
        {"title": "C", "severity": "high", "impact": 0.8},
        {"title": "D", "severity": "critical"},                    # no impact
        {"title": "E", "severity": "high", "impact": "x"},         # not a number: last of its tier
        {"title": "F", "severity": "high", "impact": 0.8},         # tie with C: stored order
        {"title": "G", "severity": "moderate", "impact": 0.99},    # unknown word → low
        "junk", None,
    ])
    assert [r["title"] for r in rows] == ["D", "C", "F", "B", "E", "G", "A"]
    assert [r["severity_color"] for r in rows[:2]] == [_LOSS, _CAUTION]


def test_a_macro_factor_card_is_the_apps_card():
    (r,) = svc._macro_rows([{"title": " Tariffs ", "severity": "severe", "trend": "Worsening",
                             "category": "TARIFFS", "description": 7}])
    assert (r["title"], r["description"]) == ("Tariffs", "")
    assert r["severity_color"] == _ORANGE
    assert (r["trend_label"], r["trend_color"]) == ("Worsening", _LOSS)
    assert r["category_label"] == "Trade & Tariffs"
    (s,) = svc._macro_rows([{"title": "X", "trend": None, "category": "weather"}])
    assert (s["trend_label"], s["trend_color"], s["category_label"]) == ("Stable", _MUTED, "")
    assert s["severity_color"] == _GAIN        # no severity: the app's LOW


def test_macro_source_numbers_follow_the_printed_order():
    ctx = build_context({"macro_data": {"overall_threat_level": "high", "risk_factors": [
        {"title": "Low one", "severity": "low",
         "sources": [{"title": "s1", "uri": "https://a.example/1"}]},
        {"title": "High one", "severity": "high",
         "sources": [{"title": "s2", "uri": "https://b.example/2"}]},
    ]}})
    rows = ctx["macro"]["risk_factors"]
    assert [r["title"] for r in rows] == ["High one", "Low one"]
    assert rows[0]["source_refs"] == [1] and rows[1]["source_refs"] == [2]


def test_the_rendered_risk_cards_carry_no_severity_word():
    html = render_html(build_context(_rich()))
    sec = html[html.index("Macro-Economic"):html.index("Valuation &amp;")]
    cards = sec.split('<div class="risk-card"')[1:]
    assert len(cards) == 3
    titles = [re.search(r'class="rc-title">([^<]*)', c).group(1).strip() for c in cards]
    assert titles == ["Tariffs", "GPU supply", "Financing costs"]   # high 0.7, high 0.5, elevated
    for card in cards:
        assert 'class="badge"' not in card
        assert not re.search(r">\s*(high|elevated|low|severe|critical)\s*<", card, flags=re.I)
    assert "· Trade &amp; Tariffs" in cards[0] and f"color:{_LOSS}" in cards[0]   # Worsening


@pytest.mark.parametrize("macro", [
    {"overall_threat_level": "low", "risk_factors": [],
     "headline": "Macro data unavailable: nothing was read.",
     "intelligence_brief": "The level is unknown rather than benign."},
    {"overall_threat_level": "elevated", "risk_factors": [{"title": "T", "severity": "low"}],
     "headline": "Rates dominate the outlook.", "intelligence_brief": "Brief."},
])
def test_no_macro_headline_is_ever_printed(macro):
    ctx = build_context({"macro_data": macro})
    assert "headline" not in ctx["macro"]
    html = render_html(ctx)
    assert macro["headline"] not in html
    assert f"<b>Insight</b> {macro['intelligence_brief']}" in html


@pytest.mark.parametrize("level, shown", [
    ("elevated", "elevated"), ("HIGH", "high"), ("moderate", "low"), ("  ", ""), (5, ""),
])
def test_the_threat_bar_word_is_the_apps(level, shown):
    ctx = build_context({"macro_data": {"overall_threat_level": level,
                                        "risk_factors": [{"title": "T"}]}})
    assert ctx["macro"]["overall_threat_level"] == shown


# ── 4. Segments: YoY over a positive prior; the share; sub-$1M amounts ──────────────────────

@pytest.mark.parametrize("prev", [0.0, -50.0, None])
def test_a_segment_with_no_positive_prior_has_no_rate(prev):
    rate, text, tone = svc._segment_growth(100.0, prev)
    assert rate is None and "%" not in text


def test_a_sign_inverting_prior_is_never_a_rate():
    # (120 - -100) / -100 = -220 %: a growing segment would print as shrinking.
    rate, text, _ = svc._segment_growth(120.0, -100.0)
    assert rate is None and "-220" not in text


def test_a_denormal_prior_prints_a_dash_not_inf():
    rate, text, tone = svc._segment_growth(100.0, 5e-324)
    assert (rate, text, tone) == (None, "—", "muted")


def _segment(seg: dict, total=None) -> dict:
    engine = {"segments": [seg]}
    if total is not None:
        engine["total_revenue"] = total
    (row,) = build_context({"revenue_engine": engine})["revenue_engine"]["segments"]
    return row


@pytest.mark.parametrize("amount, label", [
    # Under $1M the app goes through CompactNumberFormat (RPT-FIN-5, 2026-12-21 parity).
    (0.4, "$400K"), (0.5, "$500K"), (0.6, "$600K"), (999.6, "$1000M"), (1500.0, "$1.5B"),
])
def test_segment_amounts_print_as_the_apps_format_millions(amount, label):
    row = _segment({"name": "S", "current_revenue": amount, "previous_revenue": amount,
                    "total_revenue": 2000.0})
    assert row["amount_label"] == label


@pytest.mark.parametrize("total, pct_label, bar", [
    (100.0, "250%", 100.0), (0.0, "0%", 0.0), (-5.0, "0%", 0.0),
])
def test_the_segment_share_follows_the_apps_revenue_percentage(total, pct_label, bar):
    row = _segment({"name": "S", "current_revenue": 250.0, "total_revenue": total})
    assert (row["pct_label"], row["bar_pct"]) == (pct_label, bar)


def test_a_segment_share_that_overflows_prints_a_dash():
    row = _segment({"name": "S", "current_revenue": 1e308, "total_revenue": 1e-300})
    assert row["pct_label"] == "—" and 0.0 <= row["bar_pct"] <= 100.0


# ── 5. The fundamentals card footer ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("sentiment, stars, ink", [
    ("negative", 5, _LOSS), ("POSITIVE", 1, _GAIN),
    ("neutral", 5, _GAIN), ("neutral", 4, _GAIN), ("neutral", 3, _CAUTION),
    ("neutral", 2, _LOSS), ("neutral", 1, _LOSS), ("neutral", 6, _LOSS),
    ("neutral", 0, _MUTED), ("neutral", -1, _MUTED), ("neutral", None, _MUTED),
    (None, 4.0, _GAIN), (7, 3, _CAUTION), ("neutral", 3.5, _MUTED), ("neutral", True, _MUTED),
])
def test_the_card_footer_is_the_apps_label_color(sentiment, stars, ink):
    assert svc._card_label_color({"quality_sentiment": sentiment, "star_rating": stars}) == ink


def test_the_rendered_footer_uses_that_colour():
    html = render_html(build_context(_rich()))
    assert f'<div class="mc-foot" style="color:{_GAIN}">A Cash Machine</div>' in html
    assert f'<div class="mc-foot" style="color:{_CAUTION}">Steady</div>' in html


@pytest.mark.parametrize("block, pill", [
    ({"text": "Solid.", "average_rating": 3.46, "strong_count": 2, "weak_count": 1},
     "Avg 3.5★ · 2 strong / 1 weak"),
    ({"text": "Solid.", "average_rating": "x", "strong_count": 2, "weak_count": 1}, ""),
    ({"text": "Solid.", "average_rating": 3.0, "strong_count": None, "weak_count": 1}, ""),
    ({"text": "Solid.", "average_rating": float("nan"), "strong_count": 1, "weak_count": 1}, ""),
    ({"text": "Solid.", "average_rating": 0, "strong_count": 1, "weak_count": 1}, ""),
])
def test_the_overall_pill_never_prints_a_broken_number(block, pill):
    assert svc._overall_assessment(block) == {"text": "Solid.", "pill": pill}


@pytest.mark.parametrize("block", [None, "x", {}, {"text": None}, {"text": "  "}])
def test_no_overall_text_prints_no_overall_block(block):
    assert svc._overall_assessment(block) is None
    ctx = build_context({"overall_assessment": block})
    assert "<b>Overall:</b>" not in render_html(ctx)


# ── 6. Signed percents ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("v, label, ink", [
    (-0.04, "-0.0%", _LOSS), (0.0, "+0.0%", _GAIN), (0.04, "+0.0%", _GAIN),
    (14.46, "+14.5%", _GAIN), (-3.25, "-3.2%", _LOSS), (None, "", ""),
])
def test_the_price_move_is_the_apps_format_percent(v, label, ink):
    assert svc._price_change_label(v) == (label, ink)


@pytest.mark.parametrize("gap, label", [
    (12.5, "+13%"), (-12.5, "-13%"), (0.49, "0%"), (-0.4, "0%"), (0.5, "+1%"), (None, "—"),
])
def test_the_hero_gap_is_the_whole_percent_its_words_state(gap, label):
    assert svc._price_gap_label(gap) == label


def test_the_hero_gap_and_its_words_agree_in_the_render(dcf_on):
    report = _rich()
    report["price_action"]["current_price"] = 213.56          # 190 × 1.124 → +12.4 %
    report["price_action"]["prices"][-1] = 213.56
    html = render_html(build_context(report))
    # 2026-12-22 (wave 2d): the key is the app's gap wording, and "12% above" takes loss ink.
    hero = html[html.index("Price vs the estimate"):][:600]
    assert ">+12%<" in hero and "12.4" not in hero
    assert 'Price <span style="color:#CC1F1F">12% above</span> the estimate' in hero


def test_the_rendered_price_move_keeps_the_raw_sign():
    report = _rich()
    report["price_action"]["change_pct"] = -0.04
    html = render_html(build_context(report))
    assert f'<span class="chart-chg" style="color:{_LOSS}">-0.0%</span>' in html


# ── 7. The newest buyback with no quarter ───────────────────────────────────────────────────

@pytest.mark.parametrize("cap", [
    {"data_points": []}, {}, {"data_points": None}, {"data_points": "x"},
])
def test_no_buyback_quarter_prints_a_dash_not_zero(cap):
    cells = f.capital_allocation_cells(cap)
    assert cells[1]["value"] == "—" and cells[1]["color"] == f.INK


def test_a_measured_zero_buyback_still_prints_zero():
    cells = f.capital_allocation_cells({"data_points": [
        {"period": "Q3", "buyback_amount": 0.0, "cash_flow_reported": True}]})
    assert cells[1]["value"] == "$0"


_SWIFT_MODELS = (Path(__file__).resolve().parents[2]
                 / "frontend/ios/ios/Models/TickerReportModels.swift")


def _strip_swift_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"//[^\n]*", "", src)


def _getter_body(src: str, name: str) -> str:
    """The brace-bounded body of `var <name>: String { … }` in comment-stripped source."""
    start = src.index(f"var {name}: String {{")
    i = src.index("{", start)
    depth = 0
    for j in range(i, len(src)):
        depth += {"{": 1, "}": -1}.get(src[j], 0)
        if depth == 0:
            return src[i:j + 1]
    raise AssertionError(f"unbalanced braces in {name}")


def _buyback_guard_ok(body: str) -> bool:
    flat = re.sub(r"\s+", " ", body)
    guard = flat.find('guard !dataPoints.isEmpty else { return "—" }')
    zero = flat.find('return "$0"')
    return guard != -1 and zero != -1 and guard < zero


def test_ios_newest_buyback_text_says_dash_with_no_quarter():
    body = _getter_body(_strip_swift_comments(_SWIFT_MODELS.read_text()), "newestBuybackText")
    assert _buyback_guard_ok(body)
    # Mutation check, in memory: without the guard (or with it after "$0") the test fails.
    assert not _buyback_guard_ok(body.replace('guard !dataPoints.isEmpty else { return "—" }', ""))
    assert not _buyback_guard_ok(body.replace('return "—" }', 'return "$0" }', 1))
    # And a guard that lives only in a comment is no guard.
    commented = '// guard !dataPoints.isEmpty else { return "—" }\nvar newestBuybackText: String {' \
                ' return "$0" }'
    assert not _buyback_guard_ok(_getter_body(_strip_swift_comments(commented),
                                              "newestBuybackText"))


# ── 8. Typed rows; no dead keys ─────────────────────────────────────────────────────────────

def test_the_insider_context_carries_no_unread_keys():
    ctx = build_context(_rich())
    assert "share_count_known" not in ctx["insider"] and "yields" not in ctx["insider"]
    template = (Path(svc.__file__).resolve().parents[1] / "templates/pdf/report.html").read_text()
    assert "insider.share_count_known" not in template and "insider.yields" not in template


def test_competitor_rows_are_typed_as_the_apps_row():
    rows = svc._competitor_rows([
        {"name": "Microsoft", "ticker": "MSFT", "competitive_score": 8.25, "threat_level": "HIGH",
         "segment": "Cloud"},
        {"name": None, "ticker": 5, "competitive_score": "x", "threat_level": "medium"},
        {"name": "B", "competitive_score": float("inf"), "threat_level": "moderate"},
        "junk", None, 7,
    ])
    assert len(rows) == 3
    assert (rows[0]["score_label"], rows[0]["threat_label"], rows[0]["threat_color"]) == \
        ("8.2", "High", _LOSS)
    assert (rows[1]["name"], rows[1]["ticker"], rows[1]["score_label"]) == ("", "", "—")
    assert (rows[1]["threat_label"], rows[1]["threat_color"]) == ("Low", _GAIN)
    assert (rows[2]["score_label"], rows[2]["threat_label"], rows[2]["threat_color"]) == \
        ("—", "Moderate", _CAUTION)
    assert svc._competitor_rows("x") == [] and svc._competitor_rows(None) == []


@pytest.mark.parametrize("congress, want", [
    ({"num_buyers": 1, "num_sellers": 2, "net_direction": "sell", "period": " 12M "},
     ("Buyer", "1", "Sellers", "2", "Sell", f.RED, "12M")),
    ({"num_buyers": 3.0, "num_sellers": None, "net_direction": "BUY"},
     ("Buyers", "3", "Sellers", "—", "Buy", f.GREY, "")),
    ({"num_buyers": True, "num_sellers": -1, "net_direction": None, "period": 5},
     ("Buyers", "—", "Sellers", "—", "—", f.GREY, "")),
    ("x", ("Buyers", "—", "Sellers", "—", "—", f.GREY, "")),
])
def test_the_congress_strip_is_typed(congress, want):
    s = svc._congress_strip(congress)
    assert (s["buyers_word"], s["buyers_label"], s["sellers_word"], s["sellers_label"],
            s["net_label"], s["net_color"], s["period"]) == want


def test_text_label_and_count_helpers():
    assert svc._text(" a ") == "a" and svc._text(True) == "" and svc._text(float("nan")) == ""
    assert svc._label(2025) == "2025" and svc._label(True) == "" and svc._label(2025.5) == ""
    assert svc._count(3.0) == 3 and svc._count(-1) is None and svc._count(True) is None
    assert svc._count(float("inf")) is None and svc._count("3") is None
    assert svc._swift_capitalized("bUY now") == "Buy Now"


# ── 9. Review fixes: huge ints, bad price points, the app's grey ────────────────────────────

_HUGE = [10 ** 400, -(10 ** 400)]
_LONG_DIGITS = re.compile(r"\d{25,}")          # a Swift Int (64-bit) has at most 19 digits


@pytest.mark.parametrize("make", [_rich, _render_sample], ids=["rich", "render_sample"])
def test_no_huge_integer_leaf_is_printed_or_fails_the_pdf(make, dcf_on):
    base = make()
    assert not _LONG_DIGITS.search(_visible(render_html(build_context(copy.deepcopy(base)))))
    crashes, leaks = [], []
    paths = list(_paths(base))
    assert len(paths) > 100
    for path in paths:
        for big in _HUGE:
            doc = copy.deepcopy(base)
            _set(doc, path, big)
            try:
                html = render_html(build_context(doc))
            except Exception as e:              # noqa: BLE001 — every raise is the finding
                crashes.append((path, f"{type(e).__name__}: {e}"[:120]))
                continue
            if _LONG_DIGITS.search(_visible(html)):
                leaks.append(path)
    assert crashes == []
    assert leaks == []


def test_int_helpers_hold_swifts_64_bit_int():
    top, bottom = 2 ** 63 - 1, -(2 ** 63)
    assert svc._whole(top) == top and svc._whole(bottom) == bottom
    assert svc._whole(top + 1) is None and svc._whole(bottom - 1) is None
    assert svc._whole(10 ** 400) is None and svc._whole(1e300) is None
    assert svc._whole(2.0 ** 63) is None and svc._whole(12.0) == 12
    assert svc._count(10 ** 400) is None and svc._count(7) == 7
    assert svc._label(10 ** 400) == "" and svc._label(-(10 ** 400)) == ""
    assert svc._label(2025) == "2025" and svc._label(" FY2025 ") == "FY2025"


# 2026-12-22 (wave 2d): the app's popup words ("12 Analysts", "1 Analyst"), per column.
@pytest.mark.parametrize("count, label", [
    (12, "12 Analysts"), (12.0, "12 Analysts"), (1, "1 Analyst"), (10 ** 400, "n/a"),
    (12.5, "n/a"), (True, "n/a"), ("12", "n/a"), (None, "n/a"), (float("nan"), "n/a"),
])
def test_a_forecast_years_analysts_are_an_int_the_app_decodes(count, label):
    row = svc._forecast_display_row({"period": "2027", "is_forecast": True,
                                     "eps_analyst_count": count})
    assert row["eps_analysts_label"] == label
    # A reported year has no analysts line at all, whatever is stored.
    assert svc._forecast_display_row({"period": "2025", "is_forecast": False,
                                      "eps_analyst_count": count})["eps_analysts_label"] == ""


def _price_block(prices: list) -> dict:
    return {"prices": prices, "change_pct": 5.0, "window_label": "Last 30 Days",
            "event": {"index": 2}}


def test_a_clean_price_line_keeps_its_event_marker():
    # The non-vacuity twin: five good points draw the line, the event marker and the end dot.
    svg = build_context({"symbol": "X", "price_action": _price_block(
        [120.0, 135.0, 150.0, 160.0, 170.0])})["charts"]["sparkline"]
    assert "<path" in svg and svg.count("<circle") == 2


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), 10 ** 400,
                                 -(10 ** 400), "135", True, None, {"close": 1.0}, [1.0]])
def test_a_bad_price_point_is_skipped_never_drawn(bad):
    ctx = build_context({"symbol": "X", "price_action": _price_block(
        [120.0, bad, 150.0, 160.0, 170.0])})
    svg = ctx["charts"]["sparkline"]
    assert "<path" in svg                       # the line is still drawn from the good points
    assert not re.search(r"nan|inf", svg)
    # A point gone shifts every later position: the end dot only, never a misplaced marker.
    assert svg.count("<circle") == 1
    render_html(ctx)


def test_dict_price_rows_are_typed_the_same_way():
    rows = [{"close": 120.0}, {"close": float("nan")}, {"close": 150.0}, {"close": 160.0},
            {"close": 10 ** 400}]
    svg = build_context({"symbol": "X", "price_action": _price_block(rows)})["charts"]["sparkline"]
    assert "<path" in svg and not re.search(r"nan|inf", svg) and svg.count("<circle") == 1


_THEME = _SWIFT_MODELS.parents[1] / "Theme/AppTheme.swift"
_METRIC_CARD = _SWIFT_MODELS.parents[1] / "Views/Molecules/ReportDeepDiveMetricCard.swift"


def _brace_block(src: str, header: str) -> str:
    """The brace-bounded body that follows `header` in comment-stripped source ("" if absent)."""
    start = src.find(header)
    if start == -1:
        return ""
    i = src.index("{", start)
    depth = 0
    for j in range(i, len(src)):
        depth += {"{": 1, "}": -1}.get(src[j], 0)
        if depth == 0:
            return src[i:j + 1]
    raise AssertionError(f"unbalanced braces after {header}")


def _text_secondary_hex(theme_src: str):
    m = re.search(r'static let textSecondary = Color\(lightHex: "([0-9A-Fa-f]{6})"',
                  _strip_swift_comments(theme_src))
    return "#" + m.group(1).upper() if m else None


def _greys_are_text_secondary(card_src: str, models_src: str) -> bool:
    rating = _brace_block(_strip_swift_comments(card_src), "private var ratingColor: Color")
    trends = _brace_block(_strip_swift_comments(models_src), "enum RiskTrend: String")
    trend_color = _brace_block(trends, "var color: Color")
    return (re.search(r"case \.\.\.0: return AppColors\.textSecondary\b", rating) is not None
            and re.search(r"case \.stable: return AppColors\.textSecondary\b", trend_color)
            is not None)


def test_the_unrated_footer_and_stable_trend_are_the_apps_text_secondary():
    theme, card, models = _THEME.read_text(), _METRIC_CARD.read_text(), _SWIFT_MODELS.read_text()
    assert _text_secondary_hex(theme) == svc._MUTED_INK == _MUTED
    assert _greys_are_text_secondary(card, models)
    # Mutation checks, in memory: a moved token, a commented-out token and a different arm.
    moved = theme.replace('textSecondary = Color(lightHex: "4B5563"',
                          'textSecondary = Color(lightHex: "64748B"')
    assert moved != theme and _text_secondary_hex(moved) != svc._MUTED_INK
    assert _text_secondary_hex('// static let textSecondary = Color(lightHex: "4B5563")') is None
    other_arm = card.replace("case ...0: return AppColors.textSecondary",
                             "case ...0: return AppColors.textMuted")
    assert other_arm != card and not _greys_are_text_secondary(other_arm, models)
    other_trend = models.replace("case .stable: return AppColors.textSecondary",
                                 "case .stable: return AppColors.textMuted")
    assert other_trend != models and not _greys_are_text_secondary(card, other_trend)
    # And the render prints that ink on an unrated card's footer.
    report = _rich()
    card0 = report["fundamental_metrics"][0]
    card0.update({"star_rating": 0, "quality_sentiment": "neutral"})
    html = render_html(build_context(report))
    assert f'<div class="mc-foot" style="color:{_MUTED}">{card0["quality_label"]}</div>' in html


# ── One real render: WeasyPrint draws what the HTML says ────────────────────────────────────

def _weasyprint_ok() -> bool:
    try:
        import fitz  # noqa: F401
        from app.utils.weasyprint_loader import load_weasyprint
        load_weasyprint()  # never a bare import: it flips Pillow's truncated-image flag
        return True
    except Exception:  # noqa: BLE001 — a missing native library is a skip, not a failure
        return False


@pytest.mark.skipif(not _weasyprint_ok(), reason="WeasyPrint / PyMuPDF not available")
def test_a_real_pdf_prints_the_parity_values():
    import fitz

    report = _rich()
    report["price_action"]["change_pct"] = -0.04
    report["insider_data"]["capital_allocation"]["data_points"] = []
    report["macro_data"]["headline"] = "Rates dominate."
    pdf = svc.render_pdf_bytes(render_html(build_context(report)))
    text = " ".join(page.get_text() for page in fitz.open(stream=pdf, filetype="pdf"))
    text = re.sub(r"\s+", " ", text)
    assert "-0.0%" in text
    assert "Rates dominate." not in text
    assert text.index("Tariffs") < text.index("GPU supply") < text.index("Financing costs")
    assert "Net Buy" in text and "Worsening" in text
    assert not re.search(r"\bnan\b|\bNone\b|\bTrue\b", text)
    assert pdf[:5] == b"%PDF-"
