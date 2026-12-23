"""The PDF's Revenue Engine, Fundamentals, Future Forecast and Moat read as the app does (2026-12-21).

Owner: "make sure the data on the pdf must match with the report". Each rule below is a port of
the SwiftUI model the in-app report draws from, so the PDF shows the same numbers, rounding,
labels and empty states:

- Revenue Engine — `ReportRevenueEngineData` / `RevenueSegment` (RevenueEngineModels.swift):
  amounts in the filer's currency, roles, growth words, "No prior-year figure", eliminations.
- Fundamentals — `DeepDiveMetric.displayLabel` / `MetricTrend`; the growth legend's peer word
  (`GrowthSectionData.peerWord`, legacy reports read the Growth card's level).
- Future Forecast — every timeline year (reported years too), "Adj. EPS", the mixed-basis note,
  whole-percent YoY chips (half to even), analysts on forecast years only.
- Moat — `MarketDynamics.formatTAM` ("$2.5B", never "$2B"), the market row whenever a block is
  stored, `MarketConcentration`, `MoatOverallRating` + the driver line, the 5.0 placeholder peer
  printed "—", the durability note as the Insight, no Lifecycle cell.
- Capital allocation — the shares axis in share units; an empty point list is "not measured".

Rendering is HTML only (`render_html`); no PDF engine is needed.
"""
from __future__ import annotations

import copy
import re

import pytest

from app.services.pdf_report_service import (
    _fmt_engine_millions,
    _fmt_industry_growth,
    _fmt_tam,
    _growth_pct,
    _metric_display_label,
    _metric_peer_note,
    _metric_trend_mark,
    _moat_rating,
    _moat_rows,
    _segment_growth,
    _share_count_change_known,
    _yoy_chip,
    build_context,
    render_html,
)


def _section(html: str, start: str, end: str) -> str:
    i = html.index(start)
    return html[i:html.index(end, i + len(start))]


def _text(fragment: str) -> str:
    fragment = re.sub(r"<svg.*?</svg>", " ", fragment, flags=re.S)
    fragment = re.sub(r"\{#.*?#\}", " ", fragment, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment)).strip()


def _engine_html(engine) -> str:
    html = render_html(build_context({"symbol": "TST", "revenue_engine": engine}, None))
    return _section(html, "The Revenue Engine", "<!-- ═══ 5.")


def _moat_html(moat) -> str:
    html = render_html(build_context({"symbol": "TST", "moat_competition": moat}, None))
    return _section(html, "Industry &amp; Competitive Moat", "<!-- ═══ 10.")


def _forecast_html(forecast) -> str:
    html = render_html(build_context({"symbol": "TST", "revenue_forecast": forecast}, None))
    return _section(html, "Future Forecast</div>", "<!-- ═══ 7.")


# ── TAM: the app's `formatTAM`, byte for byte (#23 / #58) ────────────────────────────────────

@pytest.mark.parametrize("billions, want", [
    (2.5, "$2.5B"),            # was "$2B" — the bug
    (0.03, "<$0.1B"),
    (0.05, "$0.1B"),
    (0.1, "$0.1B"),
    (0.3, "$0.3B"),
    (0.8, "$0.8B"),
    (9.94, "$9.9B"),
    (9.95, "$10B"),
    (342.8, "$343B"),
    (999.4, "$999B"),
    (999.5, "$1.0T"),          # the unit is chosen after rounding
    (1500.0, "$1.5T"),
    (0, "—"), (0.0, "—"), (-1.0, "—"), (float("nan"), "—"), (float("inf"), "—"),
    (None, "—"), ("big", "—"), (True, "—"), ([2.5], "—"),
])
def test_tam_reads_as_the_app_formats_it(billions, want):
    assert _fmt_tam(billions) == want


_QUOTE = "We see a $2.5 billion market in 2025 growing to $9.95 billion by 2030."
_COMPANY_QUOTE = {
    "industry": "Space", "concentration": "fragmented", "cagr_5yr": 4.0,
    "current_tam": 2.5, "future_tam": 9.95, "tam_source_label": "Earnings call quote",
    "tam_source_quote": _QUOTE, "tam_basis": "company_quote", "tam_year": 2025,
    "tam_target_year": 2030,
}


def test_a_company_quote_prints_the_apps_sizes_in_every_cell():
    section = _moat_html({"market_dynamics": _COMPANY_QUOTE})
    assert ">$2.5B<" in section and ">$10B<" in section
    assert "$2B" not in section and "$3B" not in section


def test_a_sub_billion_measured_market_is_not_rounded_to_zero():
    md = {"industry": "Niche", "current_tam": 0.3, "tam_basis": "measured", "tam_year": 2024,
          "tam_source_label": "US Census"}
    section = _moat_html({"market_dynamics": md})
    assert ">$0.3B<" in section and "$0B" not in section
    assert "Source: Measured" not in section          # no projection → no "Measured" prefix
    section = _moat_html({"market_dynamics": {**md, "current_tam": 0.01}})
    assert "&lt;$0.1B" in section


def test_the_source_line_names_the_measured_size_as_the_app_would():
    md = {"industry": "A&D", "current_tam": 2.5, "tam_basis": "measured", "tam_year": 2024,
          "tam_source_label": "US Census", "projection_basis": "bls_output",
          "projection_year": 2026, "projection_tam": 3.0, "projection_target_year": 2031,
          "projection_target_tam": 4.0, "projection_source_label": "Projection: BLS"}
    section = _moat_html({"market_dynamics": md})
    assert "Source: Measured $2.5B (2024)" in section
    assert ">$3.0B<" in section and ">$4.0B<" in section


# ── The market row: shown whenever stored, no Lifecycle (#24 / #27) ───────────────────────────

def test_the_row_stays_without_a_tam_with_the_measured_cells():
    md = {"industry": "Banks", "concentration": "oligopoly",
          "concentration_basis": "peer_revenue_share", "current_tam": 0.0, "cagr_5yr": 2.0,
          "lifecycle_phase": "mature"}
    section = _moat_html({"market_dynamics": md})
    text = _text(section)
    assert "Banks" in text                                   # the app's industry line
    assert "Avg/yr" in text and "+2.0%" in text
    assert "Concentration Oligopoly By peer revenue" in text
    # The app's header with no TAM above zero (`tamHeaderLabel`): plain "Market Size (TAM)".
    assert "Market Size (TAM) —" in text
    assert "Source:" not in text


@pytest.mark.parametrize("md", [None, "", "garbage", [], 42, {}])
def test_no_stored_block_draws_no_row(md):
    section = _moat_html({"market_dynamics": md})
    assert "Avg/yr" not in section and "Concentration" not in section


@pytest.mark.parametrize("phase", ["mature", "growth", "", None, 5])
def test_the_pdf_has_no_lifecycle_cell(phase):
    md = {"industry": "A&D", "current_tam": 342.8, "tam_basis": "measured", "tam_year": 2024,
          "lifecycle_phase": phase}
    section = _moat_html({"market_dynamics": md})
    assert "Lifecycle" not in section
    assert "Mature" not in section and "mature" not in section


@pytest.mark.parametrize("rate, want", [
    (0.9, "+0.9%"), (-0.04, "0.0%"), (0.0, "0.0%"), (-3.0, "-3.0%"), (None, "—"),
    (float("nan"), "—"), (float("inf"), "—"), (True, "—"), ([7], "—"), (5000.0, "—"),
])
def test_the_industry_rate_reads_as_the_app_formats_it(rate, want):
    md = {"industry": "X", "current_tam": 10.0, "tam_basis": "measured", "cagr_5yr": rate}
    section = _moat_html({"market_dynamics": md})
    assert f">{want}</div>" in section.split("Avg/yr", 1)[1][:120]


# iOS `formattedGrowth` rounds `(cagr * 10).rounded() / 10` — a tie goes AWAY from zero on the
# same double. Python's round(n, 1) gave 3.25 → "+3.2%" and 0.35 → "+0.3%" beside the app's
# "+3.3%" / "+0.4%" (review 2026-12-21). Values worked by hand from the IEEE doubles.
@pytest.mark.parametrize("rate, want", [
    (3.25, "+3.3%"), (-3.25, "-3.3%"), (0.35, "+0.4%"), (-0.35, "-0.4%"), (2.5, "+2.5%"),
    (3.24, "+3.2%"), (3.26, "+3.3%"), (0.05, "+0.1%"), (-0.05, "-0.1%"), (0.04, "0.0%"),
    (-0.049, "0.0%"), (999.95, "+1000.0%"), (1000.0, "+1000.0%"), (1000.01, "—"),
])
def test_the_industry_rate_rounds_ties_away_from_zero_as_swift(rate, want):
    md = {"industry": "X", "current_tam": 10.0, "tam_basis": "measured", "cagr_5yr": rate}
    section = _moat_html({"market_dynamics": md})
    assert f">{want}</div>" in section.split("Avg/yr", 1)[1][:120]


@pytest.mark.parametrize("raw, want", [
    (3.25, 3.3), (-3.25, -3.3), (0.35, 0.4), (-0.35, -0.4), (-0.04, 0.0), (None, None),
    (float("nan"), None), (float("-inf"), None), ("x", None), (True, None), (-1000.5, None),
])
def test_growth_pct_mirrors_swift_rounded(raw, want):
    got = _growth_pct(raw)
    assert got == want
    if got == 0:
        assert str(got) == "0.0"                                    # never -0.0


def test_fmt_industry_growth_has_no_sign_at_zero():
    assert _fmt_industry_growth(0.0) == "0.0%"
    assert _fmt_industry_growth(-0.0) == "0.0%"
    assert _fmt_industry_growth(None) == "—"
    assert _fmt_industry_growth(12.34) == "+12.3%"


# ── Moat rating, driver line, peer cells (#25 / #26) ─────────────────────────────────────────

def _dims(*rows):
    names = ("Brand Power", "Switching Costs", "Network Effect", "Cost Advantage", "Intangibles")
    return [{"name": names[i], **row} for i, row in enumerate(rows)]


@pytest.mark.parametrize("scores, rating, prefix", [
    ((8.6, 5.0, 4.0), "Wide Moat", "Primary Driver:"),
    ((8.5, 5.0, 4.0), "Wide Moat", "Primary Driver:"),          # the bar is inclusive
    ((8.49, 5.0, 4.0), "Narrow Moat", "Primary Driver:"),
    ((7.0, 5.0, 4.0), "Narrow Moat", "Primary Driver:"),
    ((6.9, 5.0, 4.0), "No Moat", "Strongest pillar:"),
    ((0.0, 0.0, 0.0), "No Moat", ""),                            # nothing to name
])
def test_the_rating_bands_and_the_driver_line(scores, rating, prefix):
    dims = _dims(*({"score": s, "peer_score": 5.0, "source": "deterministic"} for s in scores))
    r = _moat_rating(dims)
    assert r["rating"] == rating and r["driver_prefix"] == prefix
    text = _text(_moat_html({"dimensions": dims}))
    assert rating in text
    if prefix:
        assert f"{prefix} Brand Power ({scores[0]:.1f}/10)" in text
    else:
        assert "Primary Driver" not in text and "Strongest pillar" not in text


def test_estimates_never_grade_the_moat():
    dims = _dims({"score": 9.9, "peer_score": 5.0, "source": "ai_legacy"},
                 {"score": 7.2, "peer_score": 5.0, "source": "deterministic"},
                 {"score": 3.0, "peer_score": 5.0, "source": "deterministic"})
    r = _moat_rating(dims)
    assert (r["rating"], r["driver_name"], r["driver_score"]) == ("Narrow Moat", "Switching Costs", "7.2/10")


@pytest.mark.parametrize("source", ["ai_legacy", "grounded", "something_new"])
def test_no_measured_pillar_reads_not_measured(source):
    dims = _dims(*({"score": 9.0, "peer_score": 6.0, "source": source} for _ in range(3)))
    ctx = build_context({"symbol": "TST", "moat_competition": {"dimensions": dims}}, None)
    assert ctx["moat"]["not_measured"] is True
    text = _text(render_html(ctx))
    assert "Moat Not Measured" in text and "No pillar measured from filings yet" in text
    assert "Peer Avg" not in text and "Wide Moat" not in text and "6.0" not in text


@pytest.mark.parametrize("source", [None, 5, ["deterministic"], "deterministic"])
def test_no_tag_or_a_non_string_tag_is_measured_as_ios_decodes_it(source):
    """`try? decodeIfPresent(String.self)`: a number or list is nil on the app, and nil is the
    pre-tag (measured) report."""
    dims = _dims(*({"score": 8.8, "peer_score": 6.0, "source": source} for _ in range(3)))
    assert _moat_rating(dims)["rating"] == "Wide Moat"


def test_a_tie_names_the_first_pillar_as_swift_max_does():
    dims = _dims({"score": 7.5, "source": "deterministic"}, {"score": 7.5, "source": "deterministic"},
                 {"score": 1.0, "source": "deterministic"})
    assert _moat_rating(dims)["driver_name"] == "Brand Power"


def test_a_non_numeric_measured_score_is_skipped_never_a_crash():
    dims = _dims({"score": float("nan"), "source": "deterministic"},
                 {"score": "9", "source": "deterministic"},
                 {"score": None, "source": "deterministic"},
                 {"score": 7.1, "source": "deterministic"})
    r = _moat_rating(dims)
    # "9" parses as a number in `_num`, as every other PDF figure does.
    assert r["driver_name"] == "Switching Costs" and r["rating"] == "Wide Moat"
    text = _text(_moat_html({"dimensions": dims}))
    assert "nan" not in text.lower()


def test_no_rating_chip_below_a_radar():
    dims = _dims({"score": 9.0, "source": "deterministic"}, {"score": 8.0, "source": "deterministic"})
    ctx = build_context({"symbol": "TST", "moat_competition": {"dimensions": dims}}, None)
    assert ctx["moat"]["rating"] is None
    assert "Wide Moat" not in render_html(ctx)


def test_the_placeholder_peer_prints_a_dash_never_a_measured_average():
    dims = _dims({"score": 8.6, "peer_score": 5.0, "source": "deterministic", "peer_source": "baseline"},
                 {"score": 6.0, "peer_score": 6.5, "source": "deterministic", "peer_source": "industry"},
                 {"score": 4.0, "peer_score": 4.2, "source": "deterministic"})
    section = _moat_html({"dimensions": dims})
    rows = re.findall(r'<tr><td class="name">([^<]+)</td><td class="r">([^<]+)</td>'
                      r'<td class="r muted">([^<]*)</td></tr>', section)
    assert rows == [("Brand Power", "8.6", "—"), ("Switching Costs", "6.0", "6.5"),
                    ("Network Effect", "4.0", "4.2")]
    text = _text(section)
    assert "Peer Avg" in text and "Industry avg" not in text
    assert "— = no peer figure (not measured)" in text
    # The "Not measured" LEGEND item names the hollow peer point the radar draws on the
    # placeholder (wave 2c: pdf_charts.moat_radar now draws it, as the app's peerDots do —
    # tests/test_pdf_charts_wave2c_2026_12_21.py pins the drawing).
    legend = re.search(r'<div class="chart-legend">(.*?)</div>', section, flags=re.S).group(1)
    assert "Not measured" in legend and "Peer Avg" in legend


def test_moat_rows_are_copies_and_survive_bad_numbers():
    dims = [{"name": "A", "score": None, "peer_score": float("nan")},
            {"name": "B", "score": "x", "peer_score": True, "peer_source": 7}]
    rows = _moat_rows(dims, not_measured=False)
    assert [(r["score_label"], r["peer_label"]) for r in rows] == [("—", "—"), ("—", "—")]
    assert "score_label" not in dims[0]
    assert all(r["peer_label"] == "" for r in _moat_rows(dims, not_measured=True))


def test_malformed_dimension_rows_never_crash():
    dims = ["junk", None, 7, {"name": "Brand Power", "score": 8.0, "source": "deterministic"},
            {"name": "Network Effects", "score": 6.0, "source": "deterministic"},
            {"name": "Cost Advantage", "score": 4.0, "source": "deterministic"}]
    section = _moat_html({"dimensions": dims})
    assert "Brand Power" in section and "Cost Advantage" in section
    # One good pillar among junk is below the app's three: its unavailable line, no table.
    one = _moat_html({"dimensions": dims[:4]})
    assert "Moat pillar scores unavailable for this report" in one and "Brand Power" not in one


# ── The moat Insight is the durability note (#22) ────────────────────────────────────────────

def test_the_insight_is_the_durability_note_as_in_the_app():
    moat = {"durability_note": "Its switching costs hold.",
            "competitive_insight": "A separate competitive paragraph."}
    text = _text(_moat_html(moat))
    # The app's header is the bare word "Insight" (no colon), as every AI paragraph's is.
    assert "Insight Its switching costs hold." in text and "Insight:" not in text
    assert "A separate competitive paragraph." not in text


@pytest.mark.parametrize("note", ["", None])
def test_no_durability_note_prints_no_insight(note):
    text = _text(_moat_html({"durability_note": note, "competitive_insight": "Other."}))
    assert "Insight" not in text and "Other." not in text


@pytest.mark.parametrize("moat", [None, [], "garbage", 42])
def test_a_malformed_moat_block_renders_the_section(moat):
    section = _moat_html(moat)
    assert "Moat pillar scores unavailable for this report" in section


# ── Fundamentals: the app's row labels and trend icons (#21) ─────────────────────────────────

@pytest.mark.parametrize("label, want", [
    ("Return on Equity (ROE) (industry avg 22.2%)", "ROE"),
    ("Return on Assets (sector median 4.1%)", "ROA"),
    ("Free Cash Flow (YoY)", "FCF"),
    ("Operating Margin (1.27x industry avg)", "Op. Margin"),
    ("Gross Margin", "Gross Margin"),
    ("  Debt / Equity  ", "Debt / Equity"),
    ("", ""), (None, ""), (7, ""),
])
def test_metric_labels_read_as_the_apps_display_label(label, want):
    assert _metric_display_label(label) == want


def test_the_peer_median_moves_to_its_own_muted_line():
    assert _metric_peer_note("Return on Equity (ROE) (industry avg 22.2%)") == "industry avg 22.2%"
    assert _metric_peer_note("Gross Margin") == ""
    assert _metric_peer_note(None) == ""


@pytest.mark.parametrize("trend, want", [
    ("up", "up"), ("Up", "up"), ("DOWN", "down"), ("flat", "flat"),
    (None, ""), ("", ""), ("sideways", ""), (3, ""),
])
def test_the_trend_icon_maps_as_the_app_does(trend, want):
    assert _metric_trend_mark(trend) == want


def _fund_html(metrics) -> str:
    report = {"symbol": "TST", "fundamental_metrics": [
        {"title": "Profitability", "star_rating": 4, "quality_label": "Strong", "metrics": metrics}]}
    html = render_html(build_context(report, None))
    return _section(html, "Fundamentals &amp; Growth</div>", "<!-- ═══ 6.")


def test_a_card_row_has_no_stray_dot_and_the_app_label():
    section = _fund_html([
        {"label": "Return on Equity (ROE) (industry avg 22.2%)", "value": "30.1%", "trend": "up"},
        {"label": "Net Margin", "value": "12%", "trend": None},
        {"label": "Free Cash Flow (YoY)", "value": "+4%", "trend": "garbage"},
        {"label": "Gross Margin", "value": "40%", "trend": "flat"},
    ])
    text = _text(section)
    assert "·" not in text
    assert "ROE ▲ 30.1%" in text and "industry avg 22.2%" in text
    assert "Net Margin 12%" in text and "FCF +4%" in text and "Gross Margin 40%" in text
    assert "Return on Equity" not in text and "(YoY)" not in text
    # Flat is a DRAWN bar (the app's `minus` is an image), never a text dash before the value:
    # "– 40%" would copy and read as a negative margin (review 2026-12-21).
    assert section.count('class="trend-flat"') == 1
    assert not re.search(r"[–—\-−]\s*(?:<[^>]+>\s*)*40%", re.sub(r"<svg.*?</svg>", "", section,
                                                                 flags=re.S))


def test_a_malformed_metric_never_crashes_the_card():
    section = _fund_html(["junk", None, {"value": "1"}])
    assert "Profitability" in section


def test_the_stored_card_is_never_rewritten():
    report = {"symbol": "TST", "fundamental_metrics": [{"title": "Profitability", "metrics": [
        {"label": "Return on Equity (ROE) (industry avg 22.2%)", "value": "30%", "trend": "up"}]}]}
    before = copy.deepcopy(report)
    build_context(report, None)
    assert report == before


# ── Growth legend: the app's peer word, legacy reports too (#15) ─────────────────────────────

_GROWTH_POINTS = [
    {"period": "2023", "value": 10.0, "yoy_change_percent": 5.0, "sector_average_yoy": 3.0},
    {"period": "2024", "value": 12.0, "yoy_change_percent": 20.0, "sector_average_yoy": 4.0},
]


@pytest.mark.parametrize("levels, card_level, want", [
    ({"revenue_annual": "industry"}, None, "Industry"),
    ({"revenue_annual": "sector"}, "industry", "Sector"),        # per-series level wins
    ({"eps_annual": "industry"}, "industry", "Sector"),           # levels present, not this series
    (None, "industry", "Industry"),                                # legacy: the Growth card's level
    ({}, "industry", "Industry"),                                  # empty dict = no levels
    (None, "sector", "Sector"),
    (None, None, "Sector"),
    ("garbage", "industry", "Industry"),
])
def test_the_growth_legend_word_follows_the_app(levels, card_level, want):
    growth = {"revenue_annual": _GROWTH_POINTS}
    if levels is not None:
        growth["peer_group_levels"] = levels
    cards = [{"title": "Profitability", "peer_group_level": "sector", "metrics": []},
             {"title": "Growth", "peer_group_level": card_level, "metrics": []}]
    ctx = build_context({"symbol": "TST", "growth_chart": growth, "fundamental_metrics": cards}, None)
    assert ctx["growth_peer_word"] == want
    assert f"{want} Average" in render_html(ctx)        # the app's legend (`GrowthChartSheet`)


@pytest.mark.parametrize("cards", [None, "garbage", [None, 7], [{"title": "Growth"}]])
def test_a_legacy_report_without_a_readable_growth_card_says_sector(cards):
    ctx = build_context({"symbol": "TST", "growth_chart": {"revenue_annual": _GROWTH_POINTS},
                         "fundamental_metrics": cards}, None)
    assert ctx["growth_peer_word"] == "Sector"


# ── Revenue Engine (#17) ─────────────────────────────────────────────────────────────────────

def test_a_twd_filer_reads_its_amounts_in_its_own_currency():
    engine = {"total_revenue": 3_570_000.0, "reporting_currency": "TWD", "period": "FY2025",
              "segments": [{"name": "Wafers", "current_revenue": 3_000_000.0, "previous_revenue": 2_000_000.0,
                            "total_revenue": 3_570_000.0},
                           {"name": "Other", "current_revenue": 570_000.0, "previous_revenue": 600_000.0,
                            "total_revenue": 3_570_000.0}]}
    text = _text(_engine_html(engine))
    assert "Total Revenue TWD 3.57T" in text
    assert "Rising Segment Wafers TWD 3.00T" in text and "84% of total" in text
    assert "Hyper-growth (+50.0% YoY)" in text
    # "Other" is a catch-all: the app gives it no role badge (RPTFIN-1, `roleForSegment`).
    assert "% of total · Hyper-growth (+50.0% YoY) Other TWD 570.0B" in text
    assert "Diversified" not in text and "Declining" not in text
    assert "Stable (-5.0% YoY)" in text
    assert "$" not in text


def test_a_lenders_total_is_its_segment_revenue():
    engine = {"total_revenue": 100_000.0, "gross_reported_revenue": 180_000.0,
              "segments": [{"name": "Banking", "current_revenue": 100_000.0, "previous_revenue": 90_000.0}]}
    text = _text(_engine_html(engine))
    assert "Segment Revenue $100.0B" in text and "Total Revenue" not in text


@pytest.mark.parametrize("prev", [0, 0.0, -5.0, None, float("nan"), "x"])
def test_no_prior_year_figure_is_said_never_a_growth_rate(prev):
    engine = {"total_revenue": 500.0, "segments": [
        {"name": "Only", "current_revenue": 500.0, "previous_revenue": prev}]}
    text = _text(_engine_html(engine))
    assert "No prior-year figure" in text and "YoY" not in text and "inf" not in text.lower()
    assert "Core Business Only $500M" in text


def test_growth_words_and_roles_follow_the_app_bands():
    assert _segment_growth(140.0, 100.0)[1] == "Hyper-growth (+40.0% YoY)"
    assert _segment_growth(115.0, 100.0)[1] == "Strong growth (+15.0% YoY)"
    assert _segment_growth(105.0, 100.0)[1:] == ("Growing (+5.0% YoY)", "up")
    assert _segment_growth(95.0, 100.0)[1:] == ("Stable (-5.0% YoY)", "flat")
    assert _segment_growth(80.0, 100.0)[1:] == ("Declining (-20.0% YoY)", "down")
    assert _segment_growth(79.0, 100.0)[1] == "Sharp decline (-21.0% YoY)"
    assert _segment_growth(99.99, 100.0)[1] == "Stable (+0.0% YoY)"     # never "-0.0%"

    engine = {"total_revenue": 1000.0, "segments": [
        {"name": "Big", "current_revenue": 600.0, "previous_revenue": 590.0},
        {"name": "Fast", "current_revenue": 250.0, "previous_revenue": 150.0},
        {"name": "Shrinking", "current_revenue": 150.0, "previous_revenue": 300.0},
    ]}
    ctx = build_context({"revenue_engine": engine}, None)
    assert [s["role"] for s in ctx["revenue_engine"]["segments"]] == [
        "Core Business", "Rising Segment", "Headwind"]


# iOS `roleForSegment`: the top grower is the Rising Segment only ABOVE +10%, the top decliner
# the Headwind only BELOW -5% (strict, on the same `(cur - prev) / prev` double). Neither bar was
# pinned: `g > 0.0` survived the suite (review 2026-12-21).
@pytest.mark.parametrize("cur, want", [
    (108.0, "Diversified"),        # +8%: the fastest grower, still no Rising Segment
    (110.0, "Diversified"),        # exactly +10% is not above it
    (110.5, "Rising Segment"),
    (96.0, "Diversified"),         # -4%: the steepest decline, still no Headwind
    (95.0, "Diversified"),         # exactly -5% is not below it
    (94.5, "Headwind"),
])
def test_the_rising_and_headwind_bars_are_the_apps(cur, want):
    engine = {"total_revenue": 1000.0, "segments": [
        {"name": "Big", "current_revenue": 700.0, "previous_revenue": 700.0},
        {"name": "Moved", "current_revenue": cur, "previous_revenue": 100.0},
    ]}
    ctx = build_context({"revenue_engine": engine}, None)
    assert [s["role"] for s in ctx["revenue_engine"]["segments"]] == ["Core Business", want]
    text = _text(_engine_html(engine))
    for role in ("Rising Segment", "Headwind"):
        assert (role in text) is (role == want)


def test_the_eliminations_line_reads_as_the_app():
    engine = {"total_revenue": 52853.0, "intersegment_eliminations": 17683.0, "segments": [
        {"name": "Client", "current_revenue": 32228.0}, {"name": "Foundry", "current_revenue": 38308.0}]}
    text = _text(_engine_html(engine))
    assert "Intersegment eliminations -$17.7B" in text
    assert "-33% of total · sales between segments, removed in consolidation" in text


@pytest.mark.parametrize("elim", [0, -5.0, None, float("nan"), "x"])
def test_no_positive_eliminations_draws_no_line(elim):
    engine = {"total_revenue": 100.0, "intersegment_eliminations": elim,
              "segments": [{"name": "A", "current_revenue": 100.0}]}
    assert "Intersegment eliminations" not in _engine_html(engine)


@pytest.mark.parametrize("engine", [None, {}, {"segments": []}, "garbage", [], {"segments": ["junk", 7]}])
def test_no_segments_says_what_the_app_says(engine):
    text = _text(_engine_html(engine))
    assert "Revenue breakdown unavailable." in text
    assert "No reliable product or service segment split is reported for this company." in text


def test_malformed_segment_rows_are_skipped_never_a_crash():
    engine = {"total_revenue": 100.0, "segments": [
        "junk", None, {"name": None, "current_revenue": "abc"}, {"name": "Real", "current_revenue": 100.0}]}
    text = _text(_engine_html(engine))
    # 2026-12-22 (wave 2d): an amount that is not a number is UNKNOWN — "—", no share, no rate
    # — never "$0" (the app's decoder refuses such a row; it never shows a measured $0).
    assert "Real $100M" in text and "— — — of total · —" in text and "$0" not in text


@pytest.mark.parametrize("value, want", [
    (57.0, "$57M"), (999.4, "$999M"), (1000.0, "$1.0B"), (57_200.0, "$57.2B"),
    (1_000_000.0, "$1.00T"), (None, "—"),
])
def test_engine_amounts_use_the_apps_format_millions(value, want):
    assert _fmt_engine_millions(value, "$") == want


# ── Future Forecast: every year, as the app's Earnings Timeline (#19) ────────────────────────

def _year(period, forecast, **extra):
    row = {"period": period, "is_forecast": forecast, "revenue": 10.0, "revenue_label": "$10.0B",
           "revenue_yoy_pct": None, "eps": 1.0, "eps_label": "$1.00", "eps_yoy_pct": None}
    row.update(extra)
    return row


def test_reported_years_are_in_the_table_with_their_eps():
    timeline = [
        _year("2024", False, eps_label="$2.10", eps_basis="gaap"),
        _year("2025", False, eps_label="$2.40", eps_basis="gaap", revenue_yoy_pct=12.5, eps_yoy_pct=13.5),
        _year("2026", True, eps_label="$2.70", eps_basis="consensus", revenue_yoy_pct=-0.4,
              eps_yoy_pct=-12.5, eps_analyst_count=9),
        _year("2027", True, eps_basis="consensus"),
    ]
    section = _forecast_html({"annual_timeline": timeline})
    rows = re.findall(r"<tr>\s*<td class=\"name\">(.*?)</tr>", section, flags=re.S)
    cells = [[_text(c) for c in re.findall(r"(?:^|<td[^>]*>)(.*?)</td>", r, flags=re.S)] for r in rows]
    # 2026-12-22 (wave 2d): each forecast value carries its OWN analyst line under it, as the
    # app's popup columns do; the EPS count never stands in for the revenue one.
    assert cells == [
        ["2024", "$10.0B", "—", "$2.10", "—"],
        ["2025", "$10.0B", "+12%", "$2.40", "+14%"],         # half to even, as the app
        ["2026 (est)", "$10.0B n/a", "0%", "$2.70 9 Analysts", "-12%"],
        ["2027 (est)", "$10.0B n/a", "—", "$1.00 n/a", "—"],
    ]
    text = _text(section)
    assert "EPS: reported years are GAAP; forecast years are the analyst consensus, usually adjusted." in text
    assert "Adj. EPS" not in text


def test_an_adjusted_reported_year_heads_the_column_adj_eps():
    timeline = [_year("2025", False, eps_basis="adjusted", eps_gaap_label="$0.90"),
                _year("2026", True, eps_basis="consensus")]
    ctx = build_context({"revenue_forecast": {"annual_timeline": timeline}}, None)
    assert ctx["forecast"]["eps_word"] == "Adj. EPS"
    assert ">Adj. EPS</th>" in render_html(ctx)
    assert ctx["forecast"]["eps_basis_note"] == ""                # no GAAP year


# iOS `mixesEPSBases`: the note needs a "gaap" year AND a "consensus" year (exact strings, as
# the app's Set lookup). GAAP actuals beside a forecast with no basis are not mixed — the
# `{"gaap"} <= eps_bases` mutant survived the suite and printed the note there (review).
@pytest.mark.parametrize("bases", [
    ("gaap", "gaap", None),
    ("consensus", "consensus", "consensus"),
    ("gaap", "gaap", "gaap"),
    (None, None, None),
    ("gaap", "adjusted", "Consensus"),
    ("GAAP", "gaap", "adjusted"),
    (7, "gaap", ["consensus"]),
])
def test_the_basis_note_needs_both_gaap_and_consensus_years(bases):
    timeline = [_year("2024", False, eps_basis=bases[0]), _year("2025", False, eps_basis=bases[1]),
                _year("2026", True, eps_basis=bases[2])]
    ctx = build_context({"revenue_forecast": {"annual_timeline": timeline}}, None)
    assert ctx["forecast"]["eps_basis_note"] == ""
    assert "reported years are GAAP" not in render_html(ctx)


def test_the_basis_note_shows_for_one_gaap_and_one_consensus_year():
    timeline = [_year("2025", False, eps_basis="gaap"), _year("2026", True, eps_basis="consensus")]
    ctx = build_context({"revenue_forecast": {"annual_timeline": timeline}}, None)
    assert ctx["forecast"]["eps_basis_note"].startswith("EPS: reported years are GAAP;")


@pytest.mark.parametrize("gaap", ["", "N/A", None, 7])
def test_adj_eps_needs_a_real_gaap_label(gaap):
    timeline = [_year("2025", False, eps_basis="adjusted", eps_gaap_label=gaap)]
    ctx = build_context({"revenue_forecast": {"annual_timeline": timeline}}, None)
    assert ctx["forecast"]["eps_word"] == "EPS"


@pytest.mark.parametrize("pct, want", [
    (12.5, ("+12%", "up")), (13.5, ("+14%", "up")), (0.49, ("0%", "muted")),
    (-0.5, ("0%", "muted")), (-0.51, ("-1%", "down")), (None, ("—", "muted")),
    (float("nan"), ("—", "muted")), (True, ("—", "muted")), ("x", ("—", "muted")),
])
def test_yoy_chips_round_as_the_app(pct, want):
    assert _yoy_chip(pct) == want


# 2026-12-22 (wave 2d): a stored 0 is the app's "0 Analysts" (a measured count), not "n/a".
@pytest.mark.parametrize("count, want", [(0, "0 Analysts"), (None, "n/a"), ("9", "n/a"),
                                         (True, "n/a"), (2.5, "n/a")])
def test_a_forecast_year_without_an_analyst_count_says_n_a(count, want):
    timeline = [_year("2026", True, eps_analyst_count=count)]
    ctx = build_context({"revenue_forecast": {"annual_timeline": timeline}}, None)
    assert ctx["forecast"]["projections"][0]["eps_analysts_label"] == want


def test_malformed_timeline_rows_are_skipped_and_the_report_untouched():
    forecast = {"annual_timeline": ["junk", None, 7, _year("2025", False), _year("2026", True)]}
    report = {"revenue_forecast": forecast}
    before = copy.deepcopy(report)
    ctx = build_context(report, None)
    assert [p["period"] for p in ctx["forecast"]["projections"]] == ["2025", "2026"]
    assert report == before


@pytest.mark.parametrize("forecast", [None, "garbage", [], {"annual_timeline": None}])
def test_a_malformed_forecast_block_renders(forecast):
    html = render_html(build_context({"revenue_forecast": forecast}, None))
    assert "Future Forecast" in html


@pytest.mark.parametrize("junk", [["junk", 7, None], 5, True, "abc"])
def test_a_junk_timeline_falls_back_to_the_curated_window_in_chart_and_table(junk):
    forecast = {"annual_timeline": junk,
                "projections": [_year("2026", True, revenue=11.0), _year("2027", True, revenue=12.0)]}
    ctx = build_context({"revenue_forecast": forecast}, None)
    assert [p["period"] for p in ctx["forecast"]["projections"]] == ["2026", "2027"]
    labels = re.findall(r">([^<>]+)</text>", ctx["charts"]["earnings_timeline"])
    assert "2026" in labels and "2027" in labels                  # the chart reads the same rows


# ── A scalar where a list belongs never crashes the PDF (review 2026-12-21) ───────────────────
# Every block above iterated `x.get(k) or []`, so an int or a bool there raised TypeError and
# killed the whole PDF. A valid writer never stores one (iOS would refuse the report); the PDF
# degrades to the section's empty state instead.

@pytest.mark.parametrize("bad", [5, True, 2.5, "abc", {"k": 1}])
def test_a_scalar_container_never_crashes_the_pdf(bad):
    report = {
        "symbol": "TST",
        "revenue_engine": {"total_revenue": 100.0, "segments": bad},
        "fundamental_metrics": [{"title": "Profitability", "star_rating": 3, "metrics": bad}],
        "moat_competition": {"dimensions": bad},
        "revenue_forecast": {"annual_timeline": bad, "projections": bad},
        "growth_chart": {"revenue_annual": bad},
    }
    before = copy.deepcopy(report)
    ctx = build_context(report, None)
    html = render_html(ctx)
    assert report == before
    assert "Revenue breakdown unavailable." in html
    assert "Moat pillar scores unavailable for this report" in html
    assert "Profitability" in html
    assert ctx["forecast"]["projections"] == []
    assert ctx["charts"]["earnings_timeline"] == "" and ctx["charts"]["growth"] == ""
    assert ctx["moat"]["dimensions"] == [] and ctx["revenue_engine"]["segments"] == []


# ── Capital allocation: shares axis + an empty point list (#61 / #75) ────────────────────────

def test_the_shares_axis_reads_in_share_units_with_distinct_ticks():
    pts = [{"period": f"Q{i} '25", "shares_outstanding": v}
           for i, v in enumerate([1000.0, 1012.0, 1025.0, 1037.0], 1)]
    ctx = build_context({"insider_data": {"capital_allocation": {"data_points": pts}}}, None)
    labels = re.findall(r">([^<>]+)</text>", ctx["charts"]["shares_trend"])
    assert labels[:3] == ["1.00B", "1.02B", "1.04B"]


@pytest.mark.parametrize("ca, want", [
    ({"data_points": []}, False),                                 # present but empty: not measured
    ({"share_count_change": 0.0}, True),                          # no points key: an older report
    ({"data_points": None}, True),
    ({"data_points": "garbage"}, True),
    ({"data_points": [{"shares_outstanding": 10.0}]}, False),
    ({"data_points": [{"shares_outstanding": 10.0}, {"shares_outstanding": 11.0}]}, True),
    ({"data_points": [{"shares_outstanding": 10.0}, {"shares_outstanding": 0.0}, "x"]}, False),
    ({"data_points": [], "share_count_change_known": True}, True),   # the explicit flag wins
    ({"data_points": [{"shares_outstanding": 1.0}] * 3, "share_count_change_known": False}, False),
    (None, True), ({}, True), ("garbage", True),
])
def test_share_count_known_follows_the_app(ca, want):
    assert _share_count_change_known(ca) is want


# ── The frozen report is never rewritten ──────────────────────────────────────────────────────

def test_build_context_never_mutates_any_owned_block():
    report = {
        "symbol": "TST",
        "revenue_engine": {"total_revenue": 100.0, "segments": [
            {"name": "A", "current_revenue": 60.0, "previous_revenue": 40.0},
            {"name": "B", "current_revenue": 40.0, "previous_revenue": 50.0}]},
        "revenue_forecast": {"annual_timeline": [_year("2025", False), _year("2026", True)],
                             "projections": [_year("2026", True)]},
        "moat_competition": {"market_dynamics": dict(_COMPANY_QUOTE), "durability_note": "N",
                             "dimensions": _dims(*({"score": 8.0, "peer_score": 5.0,
                                                    "source": "deterministic",
                                                    "peer_source": "baseline"} for _ in range(3)))},
        "growth_chart": {"revenue_annual": _GROWTH_POINTS},
        "fundamental_metrics": [{"title": "Growth", "peer_group_level": "industry", "metrics": [
            {"label": "Revenue Growth (industry avg 5%)", "value": "8%", "trend": "up"}]}],
        "insider_data": {"capital_allocation": {"data_points": []}},
    }
    before = copy.deepcopy(report)
    html = render_html(build_context(report, None))
    assert report == before
    assert not re.search(r"\bnan\b|\binf\b", _text(html).lower())


# ── The rendered PDF (WeasyPrint): the flat mark and the moat block's page (review 2026-12-21) ──

def _weasyprint_available() -> bool:
    try:
        import fitz  # noqa: F401
        from app.utils.weasyprint_loader import load_weasyprint
        load_weasyprint()  # never a bare import: it flips Pillow's truncated-image flag
        return True
    except Exception:  # noqa: BLE001 — a missing native lib only skips the rendered checks
        return False


_needs_weasyprint = pytest.mark.skipif(not _weasyprint_available(),
                                       reason="WeasyPrint / PyMuPDF not available")


@_needs_weasyprint
def test_the_rendered_flat_metric_has_no_dash_before_its_value():
    import fitz

    from app.services.pdf_report_service import render_pdf_bytes

    pdf_bytes = render_pdf_bytes(render_html(build_context({"symbol": "TST", "fundamental_metrics": [
        {"title": "Profitability", "star_rating": 4, "metrics": [
            {"label": "Operating Margin", "value": "48.5%", "trend": "flat"},
            {"label": "Net Margin", "value": "21.0%", "trend": "up"}]}]}, None)))
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        text = re.sub(r"\s+", " ", " ".join(page.get_text() for page in doc))
    assert "48.5%" in text and "Op. Margin" in text
    assert not re.search(r"[–—\-−]\s*48\.5%", text)          # never reads as a negative margin


_MOAT_NAMES = ("Brand Power", "Switching Costs", "Network Effect", "Cost Advantage", "Intangibles")


def _paged_moat_report(n_segments: int) -> dict:
    """The moat section pushed down by ``n_segments`` Revenue Engine rows (~34 px each)."""
    return {
        "symbol": "TSM",
        "revenue_engine": {"total_revenue": 1000.0 * n_segments, "segments": [
            {"name": f"Seg {i}", "current_revenue": 1000.0, "previous_revenue": 900.0}
            for i in range(n_segments)]},
        "moat_competition": {"dimensions": [
            {"name": n, "score": s, "peer_score": 5.0, "source": "deterministic",
             "peer_source": "industry"} for n, s in zip(_MOAT_NAMES, (9.0, 8.0, 7.0, 6.0, 5.0))]},
    }


@_needs_weasyprint
def test_the_rating_chip_radar_and_legend_never_split_across_pages():
    """The chip ("Primary Driver: …"), the radar (its SVG labels, left column) and the legend
    ("Peer Avg") land on ONE page wherever the section falls. Measured before the fix: the chip
    ended page 2 with the radar on page 3, and the legend could be orphaned below its radar.
    The sweep (~1,000 px in ~70 px steps) crosses a page boundary, so the check is never vacuous;
    with the `moat-block` wrapper removed it fails (17 segments on 2026-12-21: chip on page 2,
    radar + legend on page 3; mutation-checked by hand)."""
    import fitz

    from app.services.pdf_report_service import render_pdf_bytes

    chip_pages = set()
    for n in range(1, 31, 2):
        pdf_bytes = render_pdf_bytes(render_html(build_context(_paged_moat_report(n), None)))
        chip = legend = None
        radar_pages = set()
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            for pno, page in enumerate(doc):
                words = page.get_text("words")
                for i, w in enumerate(words):
                    nxt = words[i + 1][4] if i + 1 < len(words) else ""
                    if w[4] == "Primary" and nxt == "Driver:":
                        chip = pno
                    elif w[4] == "Peer" and nxt == "Avg":
                        legend = pno
                    elif w[4] == "Intangibles" and w[0] < page.rect.width / 2:
                        radar_pages.add(pno)                         # the radar's own label
        assert chip is not None and legend is not None, n
        assert chip == legend and radar_pages == {legend}, (n, chip, legend, radar_pages)
        chip_pages.add(chip)
    assert len(chip_pages) > 1, "the sweep never crossed a page boundary"
