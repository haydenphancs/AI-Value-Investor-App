"""The "View Detailed Analysis" PDF, wave 2c final group (2026-12-21, owner: "make sure the data on
the pdf must match with the report"). Each block pins one critic gap to what the in-app report
draws (the iOS SwiftUI code is the reference), with the outliers that used to slip through:
None, missing keys, wrong types, NaN / inf, 0, negatives, empty lists and one malformed row among
good ones. The degraded output is asserted ("—", a hidden row or no block), never only the happy
path.

Gaps covered (critic ids): thesis-accent-colours, thesis-section-title, topbar-report-date-label,
persona-lens-unknown-tag, engine-catch-all-role, engine-sub-million-amounts,
growth-chart-missing-values-peer-figures, legacy-forecast-table-yoy,
forecast-guidance-visibility-attribution, price-tier-beside-catalyst,
forecast-fundamentals-label-text, G1-G11, val-gap-line-colour, val-13f-axis-labels,
val-none-state-title, val-insight-label, factors-empty-state-sentence, disclaimer-heading,
sources-citation-plural, residual-insight-labels.
"""

from __future__ import annotations

import copy
import re

import pytest

from app.services import pdf_charts as pc
from app.services import pdf_report_service as svc
from app.services import pdf_signals_format as f
from app.services.pdf_report_service import build_context, render_html

NAN, INF = float("nan"), float("inf")
_GAIN, _LOSS, _CAUTION = "#0F7A3D", "#CC1F1F", "#9A6100"
_TEXT_MUTED, _PRIMARY_BLUE = "#5F6875", "#2563EB"


def _section(html: str, start: str, end: str) -> str:
    i = html.index(start)
    j = html.find(end, i + len(start))
    return html[i:j if j >= 0 else len(html)]


def _axis(svg: str) -> list[str]:
    return re.findall(r'text-anchor="end"[^>]*>([^<]*)</text>', svg)


def _visible(html: str) -> str:
    """The printed text: tags, styles and Jinja-free comments removed."""
    html = re.sub(r"<style.*?</style>", "", html, flags=re.S)
    html = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


# ── thesis-accent-colours / thesis-section-title ────────────────────────────────────────────

def test_the_thesis_is_titled_and_coloured_as_the_app():
    """`ReportCoreThesisSection`: "The Core Thesis", the bull side in gain green and the bear side
    in loss red (light hexes) — never the accent blue / dark red of the old PDF."""
    html = render_html(build_context({"core_thesis": {"bull_case": ["A"], "bear_case": ["B"]}}))
    assert '<div class="section-bar">The Core Thesis</div>' in html
    assert "Bull vs Bear" not in _visible(html)
    assert ".bull .thesis-head { color: #0F7A3D; border-color: #0F7A3D; }" in html
    assert ".bear .thesis-head { color: #CC1F1F; border-color: #CC1F1F; }" in html
    assert ".bull li { border-color: #0F7A3D; }" in html and ".bear li { border-color: #CC1F1F; }" in html
    for old in ("#1E40AF; border-color: #1E40AF", "#B91C1C"):
        assert old not in html, old


# ── topbar-report-date-label ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("close, live, want", [
    ("2026-12-18", "Dec 21, 2026", "Previous Close · Dec 18, 2026"),
    (" 2026-12-18 ", None, "Previous Close · Dec 18, 2026"),
    ("2026-02-30", " Dec 21, 2026 ", "Dec 21, 2026"),     # not a day → the stored live date
    ("12/18/2026", None, ""),
    (None, None, ""), (20261218, 5, ""), (True, ["x"], ""), ("", "", ""),
])
def test_the_topbar_reads_the_previous_close_never_a_report_date(close, live, want):
    assert svc._previous_close_label(close, live) == want
    ctx = build_context({"price_close_date": close, "live_date": live})
    assert ctx["close_label"] == want
    topbar = _section(render_html(ctx), '<div class="meta">', "</div>")
    assert "Report Date" not in topbar
    assert f"<b>{want or '—'}</b>" in topbar


# ── persona-lens-unknown-tag ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("agent, name, lens", [
    ("buffett", "Quality Agent", "Value"),
    (" WOOD ", "Disruption Agent", "Growth"),                 # trimmed, case-folded
    ("dalio", "Activist Agent", "Value"),                     # the legacy tag
    ("cathie_wood", "Quality Agent", "Value"),                # a persona KEY is not a tag
    ("Warren Buffett", "Quality Agent", "Value"),             # a pre-rename name
    ("wood" + " " * 61, "Quality Agent", "Value"),            # over 64 code points
    ("", "Quality Agent", "Value"), (None, "Quality Agent", "Value"), (5, "Quality Agent", "Value"),
    ({}, "Quality Agent", "Value"), (["wood"], "Quality Agent", "Value"),
    ({"name": "Cathie Wood"}, "Disruption Agent", "Growth"),
    ({"name": "Nobody"}, "Quality Agent", "Value"),
])
def test_the_agent_and_the_quality_lens_name_one_method(agent, name, lens):
    """`ReportAgentPersona(agentTag:) ?? .buffett`: an unknown tag is the app's display default,
    and the quality label's lens follows the SAME method (never "Value" beside "Disruption")."""
    ctx = build_context({"agent": agent, "quality_score": 70})
    assert ctx["persona_name"] == name
    assert ctx["quality_label"] == f"Strong {lens} Profile"
    assert f"Analysis by <b>{name}</b>" in render_html(ctx)


# ── engine-catch-all-role ───────────────────────────────────────────────────────────────────

def _engine_rows(*segments) -> list[dict]:
    return build_context({"revenue_engine": {"segments": list(segments)}})["revenue_engine"]["segments"]


def test_a_catch_all_row_takes_no_role_and_never_the_core_business():
    rows = _engine_rows(
        {"name": "Unallocated", "current_revenue": 900.0, "previous_revenue": 100.0},
        {"name": "Cloud", "current_revenue": 500.0, "previous_revenue": 400.0},
        {"name": "Interest  Paid and OTHER", "current_revenue": 50.0, "previous_revenue": 10.0},
        {"name": "Hardware", "current_revenue": 300.0, "previous_revenue": 400.0},
        {"name": "Other Products", "current_revenue": 100.0, "previous_revenue": 100.0},
    )
    roles = {r["name"]: r["role"] for r in rows}
    assert roles == {"Unallocated": "", "Cloud": "Rising Segment",
                     "Interest  Paid and OTHER": "", "Hardware": "Headwind",
                     "Other Products": "Diversified"}
    html = render_html(build_context({"revenue_engine": {"segments": [
        {"name": "Unallocated", "current_revenue": 900.0, "previous_revenue": 100.0},
        {"name": "Cloud", "current_revenue": 500.0, "previous_revenue": 500.0}]}}))
    engine = _section(html, "The Revenue Engine", "Fundamentals &amp; Growth")
    # The catch-all's line has no role span; the named row is the Core Business.
    assert re.search(r'<span class="lbl">Unallocated</span>', engine)
    assert ">Core Business</span> Cloud" in engine


@pytest.mark.parametrize("name, want", [
    ("Unallocated", True), (" interest paid  and other ", True), ("Other", True),
    ("Other Products", False), ("Cloud", False), (None, False), (5, False), (True, False),
    ({"x": 1}, False), ("", False),
])
def test_the_catch_all_rule_reads_the_whole_name_only(name, want):
    assert svc._is_catch_all_segment(name) is want


def test_a_lone_catch_all_row_leaves_no_core_business():
    (row,) = _engine_rows({"name": "Unallocated", "current_revenue": 5.0, "previous_revenue": 4.0})
    assert row["role"] == ""


# ── engine-sub-million-amounts ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value, prefix, want", [
    (0.4, "$", "$400K"), (0.12, "$", "$120K"), (0.016, "$", "$16K"), (0.0, "$", "$0"),
    (0.0004, "$", "$400"), (0.9996, "$", "$1M"), (1.0, "$", "$1M"), (999.6, "$", "$1000M"),
    (1500.0, "$", "$1.5B"), (1_000_000.0, "$", "$1.00T"), (None, "$", "—"),
    # iOS prints prefix + CompactNumberFormat's own sign: "$-120K", "TWD -120K".
    (-0.12, "$", "$-120K"), (-0.12, "TWD ", "TWD -120K"), (0.5, "TWD ", "TWD 500K"),
])
def test_engine_amounts_print_as_the_apps_format_millions(value, prefix, want):
    assert svc._fmt_engine_millions(value, prefix) == want


@pytest.mark.parametrize("bad", [NAN, INF, -INF, "x", True, None, {}])
def test_a_bad_engine_amount_never_prints_nan_or_inf(bad):
    rows = _engine_rows({"name": "S", "current_revenue": bad, "previous_revenue": 1.0},
                        {"name": "T", "current_revenue": 0.25, "previous_revenue": 0.2})
    # 2026-12-22 (wave 2d): an amount that is not a number is UNKNOWN, "—" — never "$0".
    assert [r["amount_label"] for r in rows] == ["—", "$250K"]
    text = _visible(render_html(build_context({"revenue_engine": {"segments": [
        {"name": "S", "current_revenue": bad}]}}))).lower()
    assert not re.search(r"\bnan|\binf", text)


# ── growth-chart-missing-values-peer-figures ────────────────────────────────────────────────

def _growth_rows(svg: str, size: str = "6.5") -> list[tuple[str, str]]:
    return re.findall(rf'font-size="{size}" font-weight="700" fill="([^"]+)"[^>]*>([^<]*)</text>', svg)


def test_the_growth_chart_prints_every_periods_value_yoy_and_peer():
    items = [
        {"label": "2020", "value": 366e9, "yoy": None, "sector": None},
        {"label": "2021", "value": 0.0, "yoy": NAN, "sector": 4.0},
        {"label": "2022", "value": 1234.0, "yoy": True, "sector": INF},
        {"label": "2023", "value": -0.004, "yoy": -0.04, "sector": -2.5},
        {"label": "2024", "value": 999.999, "yoy": -12.3, "sector": 0},
        {"label": "2025", "value": 1e12, "yoy": 150.2, "sector": "x"},
        "junk", {"label": "2026", "value": NAN, "yoy": 1.0},          # skipped rows
    ]
    svg = pc.growth_bars_line(items)
    values = re.findall(rf'font-weight="700" fill="{_PRIMARY_BLUE}"[^>]*>([^<]*)</text>', svg)
    assert values == ["366B", "0", "1.2K", "0.00", "1000.00", "1T"]
    assert _growth_rows(svg) == [
        (_TEXT_MUTED, "—"), (_TEXT_MUTED, "—"), (_TEXT_MUTED, "—"),
        (_GAIN, "0.0%"), (_LOSS, "-12.3%"), (_GAIN, "150%"),
    ]
    peers = re.findall(rf'font-size="7" fill="{_TEXT_MUTED}"[^>]*>([^<]*)</text>', svg)
    assert peers == ["—", "4.0%", "—", "-2.5%", "0.0%", "—"]
    for period in ("2020", "2021", "2022", "2023", "2024", "2025"):
        assert f">{period}</text>" in svg
    assert "2026" not in svg and "nan" not in svg.lower() and "inf" not in svg.lower()
    # No YoY figure over the line's points any more: every 6.5px label sits in the YoY row.
    ys = {y for y in re.findall(r'y="([\d.]+)" text-anchor="middle" font-size="6.5"', svg)}
    assert len(ys) == 1


def test_a_long_growth_series_keeps_every_column_in_smaller_type():
    items = [{"label": str(2000 + i), "value": 1e9 * (i + 1), "yoy": 1.0, "sector": None}
             for i in range(24)]
    svg = pc.growth_bars_line(items)
    assert len(_growth_rows(svg, "5.5")) == 24 and not _growth_rows(svg, "6.5")
    assert all(f">{2000 + i}</text>" in svg for i in range(24))


@pytest.mark.parametrize("items", [[], None, [{"label": "x", "value": 1.0}], ["a", "b"],
                                   [{"value": NAN}, {"value": True}]])
def test_under_two_charted_periods_is_no_growth_chart(items):
    assert pc.growth_bars_line(items) == ""


@pytest.mark.parametrize("number, want", [
    (0, "0"), (-0.004, "0.00"), (0.005, "0.01"), (-0.005, "-0.01"), (0.02, "0.02"),
    (999.999, "1000.00"), (1234, "1.2K"), (-1234.5, "-1.2K"), (366e9, "366B"), (1e12, "1T"),
    (True, "—"), ("12", "—"), (None, "—"), (NAN, "—"), (INF, "—"), (10 ** 400, "—"),
])
def test_growth_value_label(number, want):
    assert pc.growth_value_label(number) == want


@pytest.mark.parametrize("value, want", [
    (0, "0"), (1e12, "1T"), (-3.4e9, "-3.4B"), (847e6, "847M"), (9500, "9.5K"), (120_000, "120K"),
    (16_000, "16K"), (999.4, "999"), (True, "—"), (None, "—"), ("1", "—"), (NAN, "—"), (-INF, "—"),
    (10 ** 400, "—"),
])
def test_compact_number(value, want):
    assert pc.compact_number(value) == want


def test_the_growth_legend_uses_the_apps_words():
    pts = [{"period": str(y), "value": 1e9 * (y - 2019), "yoy_change_percent": 10.0,
            "sector_average_yoy": None} for y in (2022, 2023, 2024)]
    html = render_html(build_context({"growth_chart": {"revenue_annual": pts}}))
    legend = _section(html, '<div class="chart-legend"><span class="sw" style="background:#1E40AF"></span>Value',
                      "</div>")
    assert "YoY" in legend and "YoY %" not in legend and "Average" not in legend and "avg" not in legend


# ── legacy-forecast-table-yoy ───────────────────────────────────────────────────────────────

def test_legacy_projection_yoy_is_derived_as_the_app_derives_it():
    rows = [
        {"revenue": 100, "eps": 1},
        {"revenue": 110, "eps": 1.2},
        {"revenue": 121, "eps": -0.5},
        {"revenue": "x", "eps": None},                          # malformed among good ones
        {"revenue": 130, "eps": 0.3},                           # previous figures unusable
        {"revenue": 140, "eps": 0.6, "revenue_yoy_pct": 5.0, "eps_yoy_pct": NAN},
        {"revenue": 0, "eps": 0.6, "revenue_yoy_pct": "7"},
    ]
    before = copy.deepcopy(rows)
    got = svc._legacy_projection_yoy(rows)
    assert got[0] == (None, None)                               # the first row derives nothing
    assert got[1] == (pytest.approx(10.0), pytest.approx(20.0))
    assert got[2] == (pytest.approx(10.0), pytest.approx(-141.6667, rel=1e-4))
    assert got[3] == (None, None)
    assert got[4] == (None, None)                               # prev revenue "x", prev eps None
    assert got[5] == (5.0, pytest.approx(100.0))                # stored wins; NaN stored → derived
    assert got[6][1] == pytest.approx(0.0)
    assert rows == before


def test_a_previous_projection_at_or_below_zero_derives_nothing():
    got = svc._legacy_projection_yoy([{"revenue": 0, "eps": -1.0}, {"revenue": 10, "eps": 0.5},
                                      {"revenue": -5, "eps": 0.0}, {"revenue": 20, "eps": 1.0}])
    # Row 2 reads off a POSITIVE row 1 (a drop below zero is a real -150%); rows 1 and 3 read off
    # a previous figure at or below zero, so nothing is derived there.
    assert got == [(None, None), (None, None), (pytest.approx(-150.0), pytest.approx(-100.0)),
                   (None, None)]


def test_the_legacy_projections_table_shows_the_derived_chips():
    report = {"revenue_forecast": {"cagr": 8.0, "projections": [
        {"period": "2024", "revenue": 100.0, "revenue_label": "$100M", "eps": 1.0,
         "eps_label": "$1.00", "is_forecast": False},
        {"period": "2025", "revenue": 125.0, "revenue_label": "$125M", "eps": 0.8,
         "eps_label": "$0.80", "is_forecast": False},
        "junk",
        {"period": "2026", "revenue": 150.0, "revenue_label": "$150M", "eps": 1.2,
         "eps_label": "$1.20", "is_forecast": True},
    ]}}
    before = copy.deepcopy(report)
    rows = build_context(report)["forecast"]["projections"]
    assert [(r["period"], r["revenue_yoy_text"], r["eps_yoy_text"]) for r in rows] == [
        ("2024", "—", "—"), ("2025", "+25%", "-20%"), ("2026", "+20%", "+50%")]
    assert report == before                                     # the stored rows stay untouched


# ── forecast-guidance-visibility-attribution ────────────────────────────────────────────────

def _forecast(**over) -> dict:
    return {"revenue_forecast": {"cagr": 5.0, "guidance_quote": "We see growth.",
                                 "guidance_speaker": "CFO Jane", "guidance_period": "Q3 2026",
                                 **over}}


@pytest.mark.parametrize("stance, word, ink", [
    ("raised", "RAISED", _GAIN), ("RAISED", "RAISED", _GAIN), ("Maintained", "MAINTAINED", _CAUTION),
    ("lowered", "LOWERED", _LOSS),
])
def test_a_measured_stance_draws_the_apps_company_guidance_block(stance, word, ink):
    html = render_html(build_context(_forecast(management_guidance=stance)))
    block = _section(html, "Company Guidance", "</div>\n")
    assert f'color:{ink};border-color:{ink}">{word}</span>' in block
    callout = _section(html, '<div class="callout">', "</div>")
    assert "“We see growth.”" in callout
    # The app's block prints the quote unsigned (no speaker, no period).
    assert "CFO Jane" not in html and "Q3 2026" not in html
    assert '<div class="k">Guidance</div>' not in html and '<div class="k">Track Record</div>' not in html


@pytest.mark.parametrize("stance", ["unknown", "", None, 5, True, {}, ["raised"], "raised "])
def test_no_measured_stance_draws_no_guidance_block(stance):
    ctx = build_context(_forecast(management_guidance=stance))
    assert ctx["forecast"]["management_guidance"] == "" and ctx["forecast"]["guidance_color"] == ""
    html = render_html(ctx)
    assert "Company Guidance" not in html and "We see growth." not in html


# ── price-tier-beside-catalyst ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("pa, want", [
    ({"tag": "Earnings Beat", "tier": "Unusual"}, ""),
    ({"tag": "Unusual", "tier": "Notable"}, "Unusual"),
    ({"tag": " Extreme "}, "Extreme"),
    ({"tier": "Notable"}, "Notable"),                          # no tag key: the stored tier
    ({"tier": "Notable", "event": {"tag": "Earnings Reaction"}}, ""),
    ({"tier": "Notable", "event": {"tag": "Notable"}}, "Notable"),
    ({"tag": None, "tier": "Notable"}, ""), ({"tag": 5, "tier": "Notable"}, ""),
    ({"tier": "garbage"}, ""), ({"tier": "notable"}, ""), ({"tier": 3}, ""), ({}, ""),
])
def test_the_badge_tier_is_the_apps_badge_word(pa, want):
    assert svc._price_badge_tier(pa) == want


def test_a_catalyst_hides_the_kept_tier_but_keeps_the_band():
    html = render_html(build_context({"price_action": {
        "tag": "Earnings Beat", "tier": "Unusual", "expected_band_pct": 10.2, "sigma_daily_pct": 1.52}}))
    strip = _section(html, "Recent Price Movement", "<!-- ═══")
    assert "Volatility" not in strip and "Unusual" not in strip
    assert "Catalyst" in strip and "Earnings Beat" in strip and "Normal Range" in strip
    # A band with no σ is no strip at all (the app shows the two together).
    html = render_html(build_context({"price_action": {"expected_band_pct": 10.2}}))
    assert "Normal Range" not in html and '<table class="strip">\n    <tr>\n      \n' not in html


# ── forecast-fundamentals-label-text / val-insight-label ────────────────────────────────────

def test_every_insight_is_labelled_insight():
    html = render_html(build_context({
        "overall_assessment": {"text": "Solid."},
        "fundamental_metrics": [{"title": "Profitability", "star_rating": 3, "metrics": []}],
        "revenue_forecast": {"cagr": 5.0, "insight": "Forecast insight.",
                             "beat_summary": "Beat 6 of 8",
                             "earnings_track_record": [{"period": "Q1 '26", "surprise_percent": 3.1,
                                                        "result": "beat"}]},
        "key_management": {"ownership_insight": "Founder-led."},
    }))
    for text in ("Forecast insight.", "Founder-led."):
        assert f"<b>Insight</b> {text}" in html, text
    assert "Overall:" not in html
    track = _section(html, "EPS Track Record", "</div>")
    assert "(Beat/Miss %)" in track and "Beat 6 of 8" in track and "Q1 &#39;26" in track


# The other AI paragraphs the app heads "Insight" (residual-insight-labels): the price narrative
# (`ReportPriceMovementSection`), the engine's analysis note (`analysisNoteSection`), the hidden
# signals' insight (`insightView`, both the card branch and the empty-card branch) and the moat
# durability note — all without a colon, as the app's header is the bare word.

_AI_PARAGRAPHS = {
    "price": ({"price_action": {"narrative": "PRICEMARK moved on earnings."}},
              "PRICEMARK moved on earnings.", "Recent Price Movement", "<!-- ═══ 4."),
    "engine": ({"revenue_engine": {"segments": [{"name": "Cloud", "current_revenue": 10.0,
                                                 "previous_revenue": 8.0}],
                                   "analysis_note": "ENGINEMARK leads."}},
               "ENGINEMARK leads.", "The Revenue Engine", "<!-- ═══ 5."),
    "hidden_card": ({"hidden_market_signals": {"short_interest": {"percent_of_float": 2.0,
                                                                  "days_to_cover": 1.5,
                                                                  "change_3m": None, "history": []},
                                               "insight": "SIGNALMARK is quiet."}},
                    "SIGNALMARK is quiet.", "Hidden Market Signals</div>", "<!-- ═══ 9."),
    "hidden_empty": ({"hidden_market_signals": {"insight": "SIGNALMARK is quiet."}},
                     "SIGNALMARK is quiet.", "Hidden Market Signals</div>", "<!-- ═══ 9."),
    "moat": ({"moat_competition": {"durability_note": "MOATMARK holds."}},
             "MOATMARK holds.", "Industry &amp; Competitive Moat", "<!-- ═══ 10."),
}


@pytest.mark.parametrize("key", sorted(_AI_PARAGRAPHS))
def test_every_ai_paragraph_is_headed_insight_as_in_the_app(key):
    report, text, start, end = _AI_PARAGRAPHS[key]
    sec = _section(render_html(build_context(report)), start, end)
    assert f'<div class="insight"><b>Insight</b> {text}</div>' in sec, key
    assert "Insight:" not in sec and f'<p class="lead">{text}' not in sec


@pytest.mark.parametrize("key", sorted(_AI_PARAGRAPHS))
@pytest.mark.parametrize("bad", [None, "", "   \n ", 5, 0, True, NAN, INF, ["x"], {"t": "x"}])
def test_no_ai_text_is_no_insight_header(key, bad):
    """A missing, blank or wrong-type paragraph is no box at all — never an "Insight" header over
    nothing, never "None" / "5" / "nan" printed as the insight."""
    report = copy.deepcopy(_AI_PARAGRAPHS[key][0])
    _, _, start, end = _AI_PARAGRAPHS[key]
    block = next(iter(report.values()))
    field = {"price": "narrative", "engine": "analysis_note", "hidden_card": "insight",
             "hidden_empty": "insight", "moat": "durability_note"}[key]
    block[field] = bad
    html = render_html(build_context(report))
    sec = _section(html, start, end) if start in html else ""
    assert "<b>Insight</b>" not in sec, (key, bad)
    assert not re.search(r"\bnan\b|\binf\b|\bNone\b|\bTrue\b|\[&#39;x&#39;\]", _visible(sec))


def test_the_ai_paragraph_is_stripped_and_escaped():
    html = render_html(build_context({"price_action": {"narrative": "  <b>Up</b> & away \n"}}))
    assert "<b>Insight</b> &lt;b&gt;Up&lt;/b&gt; &amp; away</div>" in html


def test_no_segments_is_no_engine_insight():
    """The app draws its note inside the segment card only; no segment, no note box."""
    html = render_html(build_context({"revenue_engine": {"segments": ["junk", None],
                                                         "analysis_note": "ENGINEMARK leads."}}))
    sec = _section(html, "The Revenue Engine", "<!-- ═══ 5.")
    assert "Revenue breakdown unavailable" in sec and "ENGINEMARK" not in sec


def test_the_valuation_insight_is_labelled_insight(monkeypatch):
    """`ReportConsensusBar.insightSection`: beside a shown estimate only, under "Insight"."""
    monkeypatch.setattr(svc.settings, "DCF_ENABLED", True)
    report = {"symbol": "EXMP", "price_action": {"current_price": 130.0},
              "wall_street_consensus": {"current_price": 130.0, "dcf_source": "caydex",
                                        "wall_street_insight": "Institutions added.",
                                        "caydex_fair_value": {"symbol": "EXMP", "status": "ok",
                                                              "fair_value": 150.0, "range_low": 120.0,
                                                              "range_high": 180.0, "as_of": "2026-09-25"}}}
    html = render_html(build_context(report))
    assert "<b>Insight</b> Institutions added." in html
    sec = _section(html, "Valuation &amp; Institutions", "Critical Factors to Watch")
    assert "Overall:" not in sec and "Wall Street Insight" not in sec


def test_no_track_record_quarters_is_no_track_record_line():
    html = render_html(build_context({"revenue_forecast": {"cagr": 5.0, "beat_summary": "Beat 6 of 8",
                                                           "earnings_track_record": ["junk", None]}}))
    assert "EPS Track Record" not in html and "Beat 6 of 8" not in html


# ── G1 share-count verdict on the PRINTED value ─────────────────────────────────────────────

@pytest.mark.parametrize("change, want", [
    (2.04, ("+2.0%", f.GREY)), (2.05, ("+2.1% (Diluting)", f.RED)),
    (-2.04, ("-2.0%", f.GREY)), (-2.05, ("-2.1% (Reducing)", f.GREEN)),
    (2.0, ("+2.0%", f.GREY)), (-0.04, ("0.0%", f.GREY)), (0, ("0.0%", f.GREY)),
    (NAN, ("—", f.GREY)), (INF, ("—", f.GREY)), ("x", ("—", f.GREY)), (True, ("—", f.GREY)),
    (None, ("—", f.GREY)), (1e308, ("—", f.GREY)),
])
def test_the_share_count_verdict_reads_the_printed_tenth(change, want):
    (cell,) = [c for c in f.capital_allocation_cells(
        {"share_count_change": change, "share_count_change_known": True}) if c["label"] == "Share Count"]
    assert (cell["value"], cell["color"]) == want


@pytest.mark.parametrize("pct, want", [
    (2.04, 2.0), (2.05, 2.1), (-2.05, -2.1), (-0.04, 0.0), (0, 0.0), (NAN, None), ("x", None),
    (True, None), (INF, None),
])
def test_shown_share_count_change(pct, want):
    got = f.shown_share_count_change(pct)
    assert got == want and (got is None or str(got) != "-0.0")


# ── G2 capital chart axis: the materiality floor ────────────────────────────────────────────

@pytest.mark.parametrize("points, want", [
    # CRWV: a lone $1.47M buyback on a ~$48B company is a sliver under a 120 (million) top.
    ([{"buyback_amount": 1.47, "market_cap": 48_000}], 120.0),
    ([{"dividend_amount": 10, "market_cap": 10_000}, {"buyback_amount": 5, "market_cap": 30_000}], 50.0),
    ([{"dividend_amount": 100}], 115.0),                               # no cap → no floor
    ([{"buyback_amount": 2, "market_cap": NAN}], 2.3),
    ([{"buyback_amount": 2, "market_cap": -5e5}], 2.3),
    ([{"buyback_amount": 2, "market_cap": 0}], 2.3),
    ([], 1.0), (["junk", 5, None], 1.0), ([{"buyback_amount": INF}], 1.0),
    ([{"buyback_amount": -50}], 1.0), ([{"buyback_amount": 0.1}], 1.0),
    ([{"buyback_amount": 1, "market_cap": 1e308}], 2.5e305),
])
def test_the_capital_axis_top(points, want):
    assert svc._capital_axis_top(points) == pytest.approx(want)


def test_a_huge_cap_never_draws_an_infinite_axis():
    cap = {"data_points": [{"period": "Q3", "buyback_amount": 1.0, "market_cap": 1e308},
                           {"period": "Q4", "buyback_amount": 2.0, "market_cap": 1e308}]}
    svg = build_context({"insider_data": {"capital_allocation": cap}})["charts"]["capital_returned"]
    assert svg and "inf" not in svg.lower() and "nan" not in svg.lower()


def test_the_crwv_buyback_draws_a_sliver_not_a_full_bar():
    cap = {"data_points": [{"period": "Q3 '26", "buyback_amount": 0.0, "market_cap": 48_000},
                           {"period": "Q4 '26", "buyback_amount": 1.47, "market_cap": 48_000}]}
    svg = build_context({"insider_data": {"capital_allocation": cap}})["charts"]["capital_returned"]
    assert _axis(svg) == ["$0", "$60M", "$120M"]


# ── G3 the capital card speaks the block's own currency ─────────────────────────────────────

_TWD_CAP = {"reporting_currency": "TWD", "dividend_yield": 1.0, "share_count_change": 0.5,
            "share_count_change_known": True,
            "data_points": [{"period": "Q3 '26", "dividend_amount": 100.0, "buyback_amount": 0.0},
                            {"period": "Q4 '26", "dividend_amount": 120.0, "buyback_amount": 130_000.0}]}


@pytest.mark.parametrize("code, prefix", [("TWD", "TWD "), (" twd ", "TWD "), ("USD", "$"),
                                          (None, "$"), ("", "$"), ("dollars", "$"), (7, "$"),
                                          (NAN, "$")])
def test_the_capital_strip_and_axis_print_the_blocks_currency(code, prefix):
    ctx = build_context({"insider_data": {"capital_allocation": {**_TWD_CAP, "reporting_currency": code}}})
    cells = {c["label"]: c["value"] for c in ctx["insider"]["ca_cells"]}
    assert cells["Buybacks Q4 '26"] == f"{prefix}130B"
    assert _axis(ctx["charts"]["capital_returned"]) == [f"{prefix}0", f"{prefix}75B", f"{prefix}150B"]


# A block with no usable code of its own takes the revenue engine's (the statements' currency,
# the label this chart had before the block carried one): a stored TWD report never prints "$".
@pytest.mark.parametrize("block, engine, prefix", [
    (None, "TWD", "TWD "), ("", "TWD", "TWD "), ("dollars", "TWD", "TWD "), (NAN, "TWD", "TWD "),
    ("USD", "TWD", "$"), ("TWD", "USD", "TWD "), ("TWD", None, "TWD "), (None, None, "$"),
    (None, "junk", "$"), (None, "USD", "$"),
])
def test_a_block_without_its_own_currency_takes_the_engines(block, engine, prefix):
    cap = {k: v for k, v in _TWD_CAP.items() if k != "reporting_currency"}
    if block is not None:
        cap["reporting_currency"] = block
    data = {"insider_data": {"capital_allocation": cap}}
    if engine is not None:
        data["revenue_engine"] = {"reporting_currency": engine}
    ctx = build_context(data)
    cells = {c["label"]: c["value"] for c in ctx["insider"]["ca_cells"]}
    assert cells["Buybacks Q4 '26"] == f"{prefix}130B"
    assert _axis(ctx["charts"]["capital_returned"]) == [f"{prefix}0", f"{prefix}75B", f"{prefix}150B"]


def test_a_zero_buyback_prints_the_currencys_zero():
    cap = {**_TWD_CAP, "data_points": [{"period": "Q4 '26", "buyback_amount": 0.0}]}
    cells = {c["label"]: c["value"] for c in build_context(
        {"insider_data": {"capital_allocation": cap}})["insider"]["ca_cells"]}
    assert cells["Buybacks Q4 '26"] == "TWD 0"


# ── G4 / G5 / G6 Hidden Market Signals ──────────────────────────────────────────────────────

_NO_TRADES = "No congressional trades in the last 12 months."
_SHORT = {"percent_of_float": 2.0, "days_to_cover": 1.5, "change_3m": None, "history": []}


def _hidden(block: dict) -> tuple[dict, str]:
    ctx = build_context({"hidden_market_signals": block})
    html = render_html(ctx)
    return ctx, _section(html, "Hidden Market Signals</div>", "Industry &amp; Competitive Moat")


@pytest.mark.parametrize("trades", [[], None, "x", ["junk", 5, None], {"a": 1}])
def test_counts_with_no_trade_row_are_the_empty_congress_card(trades):
    ctx, sec = _hidden({"congress": {"num_buyers": 3, "num_sellers": 1, "net_direction": "buy",
                                     "period": "Last 6 Months", "trades": trades},
                        "short_interest": _SHORT})
    assert ctx["hidden"]["congress"] is None and ctx["hidden"]["congress_rows"] == []
    assert _NO_TRADES in sec and "Last 12 Months" in sec
    assert "Buyers" not in sec and "Last 6 Months" not in sec


def test_trades_print_under_the_apps_heading_and_their_own_period():
    trade = {"name": "Rep. A", "role": "House", "date": "2026-09-01",
             "amount_range": "$1,001 - $15,000", "transaction_type": "Purchase", "owner": "Spouse"}
    ctx, sec = _hidden({"congress": {"num_buyers": 1, "num_sellers": 0, "period": "Last 6 Months",
                                     "trades": [trade, "junk"]},
                        "congress_unavailable": True})
    assert '<div class="sub-h has-sub">Congressional Trades</div><div class="sub-sub">Last 6 Months</div>' in sec
    assert "Rep. A" in sec and "Congressional data may be incomplete." in sec
    assert "Congressional Trading" not in sec and _NO_TRADES not in sec
    # G6: no short-interest block → no Short Selling card, never a "no data" sentence.
    assert "Short Selling" not in sec and "No short-interest data" not in sec


def test_an_empty_block_is_the_empty_card_never_a_no_data_sentence():
    ctx, sec = _hidden({"insight": "Quiet."})
    assert _NO_TRADES in sec and "Congressional Trades" in sec and "Quiet." in sec
    assert "No hidden-signal data" not in sec and "Short Selling" not in sec


def test_a_locked_plan_never_reads_as_no_trades():
    ctx, sec = _hidden({"congress_locked": True, "short_interest": _SHORT})
    assert "included with Pro and Max" in sec
    assert _NO_TRADES not in sec and "No congressional activity" not in sec


def test_no_capital_block_is_no_capital_card():
    for cap in (None, {}, "x", 5):
        html = render_html(build_context({"insider_data": {
            "sentiment": "neutral", "transactions": [], "capital_allocation": cap}}))
        sec = _section(html, "Insider &amp; Management", "<!-- ═══")
        assert "Capital Allocation" not in sec and "Capital-allocation data unavailable" not in sec
        assert '<td class="col-l" style="width:100%;padding-right:0">' in sec


# ── G7 one quarter is no trend chart ────────────────────────────────────────────────────────

@pytest.mark.parametrize("n, drawn", [(0, False), (1, False), (2, True), (5, True)])
def test_the_capital_charts_need_a_trend(n, drawn):
    points = [{"period": f"Q{i}", "dividend_amount": 10.0, "buyback_amount": 5.0,
               "shares_outstanding": 100.0 + i} for i in range(n)]
    charts = build_context({"insider_data": {"capital_allocation": {"data_points": points,
                                                                    "dividend_yield": 1.0}}})["charts"]
    assert bool(charts["capital_returned"]) is drawn and bool(charts["shares_trend"]) is drawn


# ── G8 a legacy `managers` list is split, never dropped ─────────────────────────────────────

def test_legacy_managers_split_by_the_ten_percent_rule():
    km = {"managers": [{"name": "A", "percent_ownership": 10}, {"name": "B", "percent_ownership": None},
                       {"name": "C", "percent_ownership": "x"}, "junk",
                       {"name": "D", "percent_ownership": 9.99}, {"name": "E", "percent_ownership": NAN},
                       {"name": "F", "percent_ownership": True}, {"name": "G", "percent_ownership": 55.0}]}
    holders, officers = svc._key_management_lists(km)
    assert [h["name"] for h in holders] == ["A", "G"]
    assert [o["name"] for o in officers] == ["B", "C", "D", "E", "F"]
    html = render_html(build_context({"key_management": km}))
    sec = _section(html, "Key Management", "<!-- ═══")
    assert "Top Individual Holders" in sec and "Officers" in sec and ">G" in sec and ">D" in sec


@pytest.mark.parametrize("km, holders, officers", [
    ({"top_holders": [{"name": "H"}], "managers": [{"name": "M", "percent_ownership": 50}]}, ["H"], []),
    ({"officers": [{"name": "O"}, "junk"], "managers": [{"name": "M"}]}, [], ["O"]),
    ({"top_holders": "x", "officers": [], "managers": [{"name": "M", "percent_ownership": 50}]}, ["M"], []),
    ({"managers": "x"}, [], []), ({"managers": [None, 5]}, [], []), ({}, [], []),
])
def test_the_split_lists_win_over_the_legacy_one(km, holders, officers):
    h, o = svc._key_management_lists(km)
    assert [r["name"] for r in h] == holders and [r["name"] for r in o] == officers


def test_one_list_takes_the_full_width_and_no_dash_column():
    html = render_html(build_context({"key_management": {"officers": [{"name": "CEO Person",
                                                                       "title": "CEO"}]}}))
    sec = _section(html, "Key Management", "<!-- ═══")
    assert "Top Individual Holders" not in sec and "Officers" in sec
    assert '<td class="col-l" style="width:100%;padding-right:0">' in sec
    assert '<div class="no-data">—</div>' not in sec
    html = render_html(build_context({"key_management": {"top_holders": [], "officers": []}}))
    assert "Key Management" not in html


# ── G9 competitors ──────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("competitors", [None, [], "x", ["junk"], 5])
def test_no_competitor_is_the_apps_empty_line(competitors):
    html = render_html(build_context({"moat_competition": {"competitors": competitors}}))
    sec = _section(html, "Industry &amp; Competitive Moat", "<!-- ═══")
    assert '<div class="sub-h" style="margin-top:8px">Competitors</div>' in sec
    assert "No competitor data available" in sec


# ── G10 the market-size header ──────────────────────────────────────────────────────────────

_AD = {"industry": "Aerospace & Defense", "concentration": "fragmented", "cagr_5yr": 0.9,
       "current_tam": 342.8, "future_tam": 359.3, "current_year": "2024", "future_year": "2029",
       "tam_scope": "us", "tam_source_label": "US Census AIES", "tam_basis": "measured",
       "tam_year": 2024}


@pytest.mark.parametrize("over, want", [
    ({}, "US - Market Size (TAM)"),
    ({"current_tam": 0, "future_tam": 0}, "Market Size (TAM)"),           # never "US" over "—"
    ({"current_tam": NAN, "future_tam": None}, "Market Size (TAM)"),
    ({"current_tam": True, "future_tam": "x"}, "Market Size (TAM)"),
    ({"current_tam": -5.0, "future_tam": -1.0}, "Market Size (TAM)"),
    ({"current_tam": 0, "future_tam": 5.0}, "US - Market Size (TAM)"),
    ({"market_size_label": " US industry revenue "}, "US industry revenue"),
    ({"market_size_label": "   "}, "US - Market Size (TAM)"),
    ({"market_size_label": 7}, "US - Market Size (TAM)"),
    ({"tam_scope": "GLOBAL"}, "Global - Market Size (TAM)"),
    ({"tam_scope": None}, "Market Size (TAM)"), ({"tam_scope": "eu"}, "Market Size (TAM)"),
    ({"tam_scope": 5}, "Market Size (TAM)"),
    ({"tam_basis": "company_quote", "market_size_label": "X"}, "US - Market Size (TAM)"),
    # A broken global row: never the world's header over the US value.
    ({"market_size_label": "Global chip market", "projection_basis": "global_estimate"},
     "US - Market Size (TAM)"),
])
def test_the_market_size_header_is_the_apps(over, want):
    md = {**_AD, **over}
    assert svc._measured_market_dynamics(md)["market_label"] == want
    sec = _section(render_html(build_context({"moat_competition": {"market_dynamics": md}})),
                   "Industry &amp; Competitive Moat", "<!-- ═══")
    assert want.replace("&", "&amp;") in sec and "Market size" not in sec


@pytest.mark.parametrize("md", [None, "x", 5, [], {}])
def test_no_market_block_is_no_header(md):
    assert svc._measured_market_dynamics(md).get("market_label", "") in ("", "Market Size (TAM)")
    sec = _section(render_html(build_context({"moat_competition": {"market_dynamics": md}})),
                   "Industry &amp; Competitive Moat", "<!-- ═══")
    assert "Market Size" not in sec


# ── G11 the radar needs three pillars ───────────────────────────────────────────────────────

def _dims(n: int) -> list:
    names = ["Brand Power", "Switching Costs", "Network Effect", "Cost Advantage", "Intangible Assets"]
    return [{"name": names[i], "score": 6.0 + i, "peer_score": 5.0} for i in range(n)]


@pytest.mark.parametrize("dims, drawn", [
    (_dims(0), False), (_dims(1), False), (_dims(2), False), (_dims(3), True), (_dims(5), True),
    (_dims(2) + ["junk", None, 5], False),                     # junk rows never make up the three
    ("x", False), (None, False),
])
def test_under_three_pillars_is_the_apps_unavailable_line(dims, drawn):
    html = render_html(build_context({"symbol": "TST", "moat_competition": {"dimensions": dims}}))
    sec = _section(html, "Industry &amp; Competitive Moat", "<!-- ═══")
    assert ("Moat pillar scores unavailable for this report" in sec) is not drawn
    assert ("Moat Dimensions" in sec or "Pillar" in sec or "<svg" in sec) is drawn
    assert "Moat dimensions unavailable." not in sec


# ── val-gap-line-colour ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("gap, word, want", [
    (13.2, "Price 13% above the estimate", ("Price ", "13% above", _LOSS, " the estimate")),
    (-12.6, "Price 13% below the estimate", ("Price ", "13% below", _GAIN, " the estimate")),
    (12.5, "Price 13% above the estimate", ("Price ", "13% above", _LOSS, " the estimate")),
    (-0.5, "Price 1% below the estimate", ("Price ", "1% below", _GAIN, " the estimate")),
    (0.3, "Price in line with the estimate", ("", None, "", "")),
    (None, "", ("", None, "", "")), (13.0, "", ("", None, "", "")),
    (13.0, "garbled", ("", None, "", "")), (NAN, "Price x", ("", None, "", "")),
    (INF, "Price inf% above", ("", None, "", "")),
])
def test_the_gap_words_take_the_apps_ink(gap, word, want):
    assert svc._gap_emphasis(gap, word) == want


@pytest.mark.parametrize("price, words, ink", [(180.0, "20% above", _LOSS), (120.0, "20% below", _GAIN)])
def test_the_rendered_gap_line_colours_only_its_words(price, words, ink, monkeypatch):
    monkeypatch.setattr(svc.settings, "DCF_ENABLED", True)
    report = {"symbol": "EXMP", "price_action": {"current_price": price},
              "wall_street_consensus": {"current_price": price, "dcf_source": "caydex",
                                        "caydex_fair_value": {"symbol": "EXMP", "status": "ok",
                                                              "fair_value": 150.0, "range_low": 120.0,
                                                              "range_high": 180.0, "as_of": "2026-09-25"}}}
    html = render_html(build_context(report))
    assert f'<div class="est-line" style="color:#4B5563">Price <span style="color:{ink}">{words}</span> the estimate (at report time)</div>' in html
    # In line: the whole line neutral, no span.
    report["price_action"]["current_price"] = report["wall_street_consensus"]["current_price"] = 150.2
    html = render_html(build_context(report))
    assert '<div class="est-line" style="color:#4B5563">Price in line with the estimate (at report time)</div>' in html


# ── val-13f-axis-labels ─────────────────────────────────────────────────────────────────────

def _inst(*nets) -> str:
    return pc.institution_net_bars([{"label": f"Q{i}", "net": n} for i, n in enumerate(nets)])


@pytest.mark.parametrize("nets, axis", [
    ((2.5, -0.6, 0.9), ["2.5M", "1.25M", "0", "-1.25M", "-2.5M"]),
    ((1.4, -0.6, 0.9), ["2M", "1M", "0", "-1M", "-2M"]),
    ((0, 0, 0), ["1M", "500K", "0", "-500K", "-1M"]),            # all quiet: a unit axis
    ((NAN, 2.0), ["2M", "1M", "0", "-1M", "-2M"]),               # the NaN quarter is skipped
    ((-3.0,), ["5M", "2.5M", "0", "-2.5M", "-5M"]),
    ((0.0004,), ["500", "250", "0", "-250", "-500"]),
    ((1500.0, -10.0), ["2B", "1B", "0", "-1B", "-2B"]),
])
def test_the_13f_axis_is_the_apps(nets, axis):
    assert _axis(_inst(*nets)) == axis


def test_the_13f_bars_are_signed_and_scaled_on_the_axis():
    svg = _inst(2.5, -0.6, 0.0, 1e-9)
    rects = re.findall(r'<rect [^>]*height="([\d.]+)"[^>]*fill="([^"]+)"', svg)
    assert [c for _, c in rects] == ["#16A34A", "#DC2626", "#16A34A"]     # the zero quarter: no bar
    heights = [float(h) for h, _ in rects]
    assert heights[0] == pytest.approx(41.0) and heights[1] == pytest.approx(41.0 * 0.6 / 2.5, abs=0.1)
    assert heights[2] == 1.5                                     # a non-zero sliver stays visible


@pytest.mark.parametrize("items", [[], None, ["junk"], [{"label": "Q1", "net": NAN}],
                                   [{"label": "Q1", "net": INF}]])
def test_no_finite_quarter_is_no_13f_chart(items):
    assert pc.institution_net_bars(items) == ""


def test_past_eight_quarters_every_second_label_shows():
    svg = _inst(*([1.0] * 10))
    assert re.findall(r'text-anchor="middle"[^>]*>([^<]*)</text>', svg) == ["Q0", "Q2", "Q4", "Q6", "Q8"]
    svg = _inst(*([1.0] * 8))
    assert len(re.findall(r'text-anchor="middle"[^>]*>([^<]*)</text>', svg)) == 8


def test_raw_share_items_and_junk_labels_are_read_safely():
    svg = pc.institution_net_bars(["junk", {"label": 5, "up": 3e6, "down": 1e6},
                                   {"label": "B", "net": True, "up": 0, "down": 2e6}])
    assert _axis(svg) == ["2M", "1M", "0", "-1M", "-2M"]
    assert re.findall(r'text-anchor="middle"[^>]*>([^<]*)</text>', svg) == ["B"]


@pytest.mark.parametrize("value, want", [
    (1500, "1.5B"), (1000, "1B"), (2.5, "2.5M"), (1.25, "1.25M"), (-2.5, "-2.5M"), (0.5, "500K"),
    (0.001, "1K"), (0.0005, "500"), (0, "0"), (-0.0, "0"), (NAN, "0"), (INF, "0"), (None, "0"),
])
def test_volume_axis_label(value, want):
    assert pc.volume_axis_label(value) == want


@pytest.mark.parametrize("value, want", [
    (1, 1.0), (1.4, 2.0), (2.2, 2.5), (2.5, 2.5), (3, 5.0), (6, 10.0), (0.03, 0.05),
    (0, 0.0), (-1, 0.0), (NAN, 0.0), (INF, 0.0), (None, 0.0), (True, 1.0),
])
def test_nice_axis_max(value, want):
    assert pc.nice_axis_max(value) == pytest.approx(want)


def test_the_pdf_draws_the_13f_net_bars_from_the_report():
    report = {"wall_street_consensus": {"hedge_fund_smart_money": {
        "tab": "Institutions",
        "flow_data": [{"month": "Q1\n'26", "buy_volume": 5, "sell_volume": 2, "net_flow": 2.5,
                       "has_activity": True},
                      {"month": "Q2\n'26", "buy_volume": 1, "sell_volume": 2, "net_flow": -0.6},
                      {"month": "Q3\n'26", "buy_volume": 2, "sell_volume": 1, "net_flow": 0.9}],
        "summary": {"total_net_flow": 2.8}}}}
    ctx = build_context(report)
    svg = ctx["charts"]["institution_flow"]
    assert _axis(svg) == ["2.5M", "1.25M", "0", "-1.25M", "-2.5M"]
    assert re.findall(r'fill="(#[0-9A-F]{6})"/>', svg) == [f.GREEN, f.RED, f.GREEN]
    sec = _section(render_html(ctx), "Valuation &amp; Institutions", "Critical Factors to Watch")
    assert "Net Buying" in sec and "Net Selling" in sec


# ── val-none-state-title ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("block, titled", [
    ({"status": "ok", "fair_value": 150.0, "range_low": 120.0, "range_high": 180.0}, True),
    ({"status": "refused", "refusal_reason": "Banks are not modelled."}, True),
    (None, False), ({}, False), ({"status": "garbage"}, False), ("x", False),
])
def test_the_dcf_row_title_shows_only_over_an_estimate(block, titled, monkeypatch):
    monkeypatch.setattr(svc.settings, "DCF_ENABLED", True)
    html = render_html(build_context({"symbol": "EXMP", "price_action": {"current_price": 130.0},
                                      "wall_street_consensus": {"dcf_source": "caydex",
                                                                "caydex_fair_value": block}}))
    sec = _section(html, "Valuation &amp; Institutions", "Critical Factors to Watch")
    assert ("Caydex Fair Value Estimate – DCF Model" in sec) is titled


# ── factors-empty-state-sentence / disclaimer-heading / sources-citation-plural ─────────────

@pytest.mark.parametrize("factors", [None, [], "x", 5, ["junk", None]])
def test_no_factor_prints_no_sentence(factors):
    html = render_html(build_context({"critical_factors": factors}))
    sec = _section(html, "Critical Factors to Watch", '<div class="dh">')
    assert "No critical factors" not in sec and "factor-card" not in sec.split("</div>", 1)[1]


def test_the_disclaimer_heading_is_the_apps():
    html = render_html(build_context({}))
    assert '<div class="dh">Disclaimer</div>' in html and "Important disclaimer" not in html


@pytest.mark.parametrize("sources, hint", [
    ([{"uri": "https://example.com/a", "title": "A"}], "1 citation"),
    ([{"uri": "https://example.com/a"}, {"uri": "https://example.com/b"}], "2 citations"),
    ([{"uri": "https://example.com/a"}, {"uri": "https://example.com/a"}, "junk", {"uri": None}],
     "1 citation"),
])
def test_the_citation_count_is_plural_only_past_one(sources, hint):
    html = render_html(build_context({"price_action": {"sources": sources}}))
    assert f'<span class="hint">{hint}</span>' in html


@pytest.mark.parametrize("sources", [None, [], ["junk"], [{"uri": ""}], 5])
def test_no_citation_is_no_sources_section(sources):
    html = render_html(build_context({"price_action": {"sources": sources}}))
    assert "Sources &amp; References" not in html and "0 citations" not in html


# ── A real render (WeasyPrint + PyMuPDF): the words the reader sees ─────────────────────────

def _weasyprint_available() -> bool:
    try:
        import fitz  # noqa: F401
        from app.utils.weasyprint_loader import load_weasyprint
        load_weasyprint()  # never a bare import: it flips Pillow's truncated-image flag
        return True
    except Exception:  # noqa: BLE001 — a missing native lib only skips the rendered checks
        return False


def _rich_report() -> dict:
    return {
        "symbol": "ORCL", "company_name": "Oracle Corporation", "agent": "wood",
        "quality_score": 72, "price_close_date": "2026-12-18", "live_date": "Dec 21, 2026",
        "core_thesis": {"bull_case": ["Cloud backlog"], "bear_case": ["Leverage"]},
        "price_action": {"current_price": 172.4, "prices": [150.0, 160.0, 172.4],
                         "tag": "Earnings Beat", "tier": "Unusual",
                         "narrative": "Shares rose after the quarter.",
                         "sources": [{"uri": "https://example.com/e", "title": "Earnings"}]},
        "revenue_engine": {"segments": [
            {"name": "Unallocated", "current_revenue": 0.4, "previous_revenue": 0.3},
            {"name": "Cloud", "current_revenue": 0.12, "previous_revenue": 0.1}],
            "analysis_note": "Cloud is the growth line."},
        "revenue_forecast": {"cagr": 8.0, "management_guidance": "RAISED",
                             "guidance_quote": "We expect growth.", "guidance_speaker": "CFO Jane",
                             "insight": "Forecast insight.",
                             "projections": [
                                 {"period": "2024", "revenue": 100.0, "revenue_label": "$100M",
                                  "eps": 1.0, "eps_label": "$1.00", "is_forecast": False},
                                 {"period": "2025", "revenue": 125.0, "revenue_label": "$125M",
                                  "eps": 0.8, "eps_label": "$0.80", "is_forecast": False}]},
        "insider_data": {"capital_allocation": {
            "reporting_currency": "TWD", "share_count_change": 2.04, "share_count_change_known": True,
            "data_points": [{"period": "Q3 '26", "buyback_amount": 0.0},
                            {"period": "Q4 '26", "buyback_amount": 130_000.0}]}},
        "key_management": {"managers": [{"name": "Founder Person", "percent_ownership": 40.0},
                                        {"name": "Officer Person", "percent_ownership": None}]},
        "hidden_market_signals": {"congress": {"num_buyers": 2, "trades": []},
                                  "insight": "Signals are quiet."},
        "moat_competition": {"dimensions": _dims(2), "competitors": [],
                             "durability_note": "Switching costs hold.",
                             "market_dynamics": {**_AD, "current_tam": 0, "future_tam": 0}},
        "critical_factors": [],
    }


@pytest.mark.skipif(not _weasyprint_available(), reason="WeasyPrint / PyMuPDF not available")
def test_a_real_render_prints_the_apps_words():
    import fitz

    from app.services.pdf_report_service import render_pdf_bytes

    report = _rich_report()
    before = copy.deepcopy(report)
    pdf = render_pdf_bytes(render_html(build_context(report)))
    assert report == before
    with fitz.open(stream=pdf, filetype="pdf") as doc:
        text = re.sub(r"\s+", " ", " ".join(page.get_text() for page in doc))
    low = text.lower()            # headings print in capitals (CSS), so compare case-folded
    for want in ("Previous Close · Dec 18, 2026", "Disruption Agent", "Strong Growth Profile",
                 "The Core Thesis", "Unallocated $400K", "Rising Segment Cloud $120K",
                 "Company Guidance RAISED", "“We expect growth.”", "Insight Forecast insight.",
                 "Buybacks Q4 '26 TWD 130B", "Share Count +2.0%", "TWD 0 TWD 75B TWD 150B",
                 "Founder Person", "Officer Person", "Congressional Trades Last 12 Months",
                 "No congressional trades in the last 12 months.",
                 "Moat pillar scores unavailable for this report", "Market Size (TAM) —",
                 "Competitors No competitor data available", "Disclaimer", "1 citation",
                 "Catalyst Earnings Beat", "Insight Shares rose after the quarter.",
                 "Insight Cloud is the growth line.", "Insight Signals are quiet.",
                 "Insight Switching costs hold."):
        assert want.lower() in low, want
    for gone in ("Report Date", "Bull vs Bear", "Important disclaimer", "Overall:", "CFO Jane",
                 "(Diluting)", "Unusual", "Volatility", "$0M", "US - Market Size",
                 "No critical factors", "No hidden-signal data", "Capital-allocation data unavailable",
                 "Core Business Unallocated", "Moat dimensions unavailable", "No short-interest data",
                 "Insight:"):
        assert gone.lower() not in low, gone
    assert not re.search(r"\bnan\b|\binf\b|\bNone\b|\bTrue\b", text)
